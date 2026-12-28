"""Account-scoped conversations, progress delivery and read-only result paging."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import chat, zen_models
from .auth import ROLE_ADMIN, ROLE_RO, User
from .direct_chat import direct_answer


class Question(BaseModel):
    role: Literal['user']
    content: str = Field(min_length=1, max_length=16000)


class ChatRequest(BaseModel):
    messages: list[Question] = Field(min_length=1, max_length=1)
    chat_id: str | None = None


class Page(BaseModel):
    chat_id: str
    message_index: int = Field(ge=0)
    call_index: int = Field(ge=0)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=15, ge=1, le=100)


_PAGEABLE = frozenset({
    'library_search', 'film_db_search', 'mediathek_search', 'planned_recordings',
    'query', 'lookup', 'recommend_films', 'series_episodes',
})


def allowed_chat_tools(user: User | None) -> set[str]:
    if user and user.role == ROLE_RO:
        return {'service_status', 'planned_recordings', 'mediathek_search', 'query'}
    tools = set(chat.READ_PROCEDURES)
    if user is None or user.role == ROLE_ADMIN:
        tools.add('offer_reconcile')
    return tools


def _scope(user: User | None) -> dict:
    # Auth-disabled installations have a separate anonymous archive, never the
    # administrator's legacy conversations. A recreated local account is new.
    if user is None:
        return {'owner': 'anonymous', 'admin': False}
    key = user.identity()
    if user.source == 'local':
        key += ':' + user.created_at
    return {'owner': key, 'admin': user.role == ROLE_ADMIN}


def _turn_tools(dispatch, user, allowed):
    data = {}
    results = {}

    async def run_tool(name: str, arguments: dict) -> dict:
        if name not in allowed or (
            name == 'query' and user and user.role == ROLE_RO and arguments.get('source') != 'timer'
        ):
            return {'error': 'Für dieses Konto ist diese Abfrage nicht erlaubt.'}
        key = (name, json.dumps(arguments, sort_keys=True, ensure_ascii=False))
        if key not in results:
            result = await dispatch(name, arguments, user.username if user else None, user, turn_cache=data)
            if 'error' in result:
                return result
            results[key] = result
        return results[key]

    return run_tool


def _stream(turn):
    async def events():
        queue = asyncio.Queue()

        async def produce():
            try:
                result = await turn(queue.put_nowait)
                queue.put_nowait({'type': 'done', 'result': result})
            except HTTPException as exc:
                queue.put_nowait({'type': 'error', 'message': exc.detail})
            except Exception:
                logging.getLogger(__name__).exception('Chat turn failed')
                queue.put_nowait({'type': 'error', 'message': 'Antwort fehlgeschlagen. Bitte erneut versuchen.'})

        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=10)
                except TimeoutError:
                    yield b'\n'
                    continue
                yield (json.dumps(event, ensure_ascii=False, default=str) + '\n').encode()
                if event['type'] in {'error', 'done'}:
                    break
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(events(), media_type='application/x-ndjson', headers={
        'Cache-Control': 'no-store', 'Content-Encoding': 'identity', 'X-Accel-Buffering': 'no',
    })


def register_chat(app: FastAPI, service, auth, dispatch, chat_endpoints) -> None:
    archive = service.chat_history

    async def load(chat_id, user):
        thread = await asyncio.to_thread(archive.get, chat_id, **_scope(user))
        if thread is None:
            raise HTTPException(404, 'Unterhaltung nicht gefunden.')
        return thread

    @app.post('/api/chat')
    async def post_chat(payload: ChatRequest, request: Request):
        user = auth.current_user(request)
        question = payload.messages[0].content.strip()
        if not question:
            raise HTTPException(422, 'Bitte eine Frage eingeben.')
        thread = await load(payload.chat_id, user) if payload.chat_id else None
        chat_id = thread.chat_id if thread else uuid.uuid4().hex
        config = service.config
        settings = config.llm.chat
        allowed = allowed_chat_tools(user)
        if settings is None or not settings.allow_queries:
            allowed.discard('query')
        tools = _turn_tools(dispatch, user, allowed)
        previous = thread.messages[-config.llm.history_messages:] if thread else ()
        history = [vars(message) for message in previous]
        message = {'role': 'user', 'content': question}

        async def turn(emit=None):
            started = time.perf_counter()
            if emit:
                emit({'type': 'progress', 'stage': 'connecting'})
            now = datetime.now(ZoneInfo(config.timer.timezone))
            result = await direct_answer(question, history, tools, allowed, now)
            if result is None:
                endpoints = [entry for entry in await asyncio.to_thread(chat_endpoints, config)
                             if entry['api'] != 'decisions']
                if not endpoints:
                    raise HTTPException(400, 'Kein Chat-Modell konfiguriert.')
                try:
                    result = await chat.chat(
                        endpoints=endpoints, messages=[*history, message], run_tool=tools,
                        result_chars=config.llm.result_chars, history=config.llm.history_messages,
                        allow_queries='query' in allowed, allowed_tools=allowed, emit=emit, now=now,
                        timeout=settings.timeout_seconds if settings else 30.0,
                        slow_timeout=settings.slow_timeout_seconds if settings else 90.0,
                        preference=settings.preference if settings else 'configured',
                        ready_timeout=settings.ready_timeout_seconds if settings else 5.0,
                        load_timeout=settings.load_timeout_seconds if settings else 15.0,
                        path_exists=service.path_exists,
                    )
                except (chat.ChatUnavailable, httpx.HTTPError) as exc:
                    raise HTTPException(502, 'Kein Chat-Modell hat geantwortet. Bitte erneut versuchen.') from exc
                served = result.get('served_by') or {}
                fallback = settings.fallback if settings else None
                if fallback and fallback.model == 'auto' and served.get('base_url') == fallback.base_url and served.get('model'):
                    zen_models.remember_success(fallback.base_url, served['model'])
            if not str(result.get('reply') or '').strip():
                raise HTTPException(502, 'Leere Antwort. Bitte erneut versuchen.')
            result['took_seconds'] = round(time.perf_counter() - started, 2)
            try:
                title = await asyncio.to_thread(
                    archive.save, chat_id, [message], **_scope(user),
                    expected_updated_at=thread.updated_at if thread else None,
                    reply=result['reply'], tool_calls=result.get('tool_calls') or [],
                    served_by=result.get('served_by') or {}, took_seconds=result['took_seconds'],
                )
            except ValueError as exc:
                raise HTTPException(409, 'Die Unterhaltung wurde geändert. Bitte neu öffnen.') from exc
            result.update(chat_id=chat_id, chat_title=title)
            return result

        if 'application/x-ndjson' in request.headers.get('accept', ''):
            return _stream(turn)
        return await turn()

    @app.post('/api/chat/page')
    async def more_results(payload: Page, request: Request):
        user = auth.current_user(request)
        thread = await load(payload.chat_id, user)
        try:
            call = thread.messages[payload.message_index].tool_calls[payload.call_index]
        except IndexError as exc:
            raise HTTPException(404, 'Ergebnis nicht gefunden.') from exc
        name = call.get('name')
        allowed = allowed_chat_tools(user)
        if name not in _PAGEABLE or name not in allowed or not call.get('ok'):
            raise HTTPException(403, 'Diese Abfrage kann nicht fortgesetzt werden.')
        args = {**call['arguments'], 'limit': payload.limit, 'offset': payload.offset}
        result = await _turn_tools(dispatch, user, allowed)(name, args)
        if 'error' in result:
            raise HTTPException(400, result['error'])
        view = chat.result_view(result, rows=payload.limit)
        return {'name': name, 'ok': True, 'arguments': args, 'result': json.dumps(view, ensure_ascii=False, default=str)}

    @app.get('/api/chats')
    async def get_chats(request: Request, limit: int = 50):
        return await asyncio.to_thread(archive.recent, limit, **_scope(auth.current_user(request)))

    @app.get('/api/chats/{chat_id}')
    async def get_chat(chat_id: str, request: Request):
        return await load(chat_id, auth.current_user(request))

    @app.delete('/api/chats/{chat_id}')
    async def delete_chat(chat_id: str, request: Request):
        if not await asyncio.to_thread(archive.delete, chat_id, **_scope(auth.current_user(request))):
            raise HTTPException(404, 'Unterhaltung nicht gefunden.')
        return {'deleted': chat_id}
