"""Bounded in-process counters; no prompts, response text, keys or host URLs."""

import math
from collections import deque
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock

from fastapi import FastAPI, HTTPException, Request

from .auth import ROLE_ADMIN

current_task = ContextVar('llm_task', default='chat')


@dataclass
class _Counters:
    requests: int = 0
    errors: int = 0
    timeouts: int = 0
    fallbacks: int = 0
    tokens: int = 0
    cache_hits: int = 0
    seconds: float = 0
    recent: deque[float] = field(default_factory=lambda: deque(maxlen=256))


_stats: dict[tuple[str, str, str], _Counters] = {}
_lock = Lock()


def record(endpoint: Mapping[str, object], task: str, seconds: float, *, ok: bool = True,
           timeout: bool = False, fallback: bool = False, tokens: int = 0, cached: bool = False) -> None:
    key = (str(endpoint.get('model') or '—'), str(endpoint.get('api') or 'openai'), task)
    with _lock:
        if key not in _stats:
            if len(_stats) >= 256:
                _stats.pop(next(iter(_stats)))
            _stats[key] = _Counters()
        stats = _stats[key]
        if cached:
            stats.cache_hits += 1
            return
        stats.requests += 1
        stats.errors += not ok
        stats.timeouts += timeout
        stats.fallbacks += fallback
        stats.tokens += tokens
        stats.seconds += seconds
        stats.recent.append(seconds)


def snapshot() -> list[dict]:
    with _lock:
        return [
            {
                'model': model, 'api': api, 'task': task, 'requests': stats.requests,
                'errors': stats.errors, 'successes': stats.requests - stats.errors,
                'timeouts': stats.timeouts, 'fallbacks': stats.fallbacks,
                'tokens': stats.tokens or None, 'cache_hits': stats.cache_hits,
                'average_ms': round(1000 * stats.seconds / stats.requests) if stats.requests else None,
                'p95_ms': round(1000 * sorted(stats.recent)[math.ceil(len(stats.recent) * .95) - 1])
                if stats.recent else None,
            }
            for (model, api, task), stats in _stats.items()
        ]


def register_diagnostics(app: FastAPI, service, auth) -> None:
    @app.get('/api/llm/diagnostics')
    async def diagnostics(request: Request):
        user = auth.current_user(request)
        if not user or user.role != ROLE_ADMIN:
            raise HTTPException(403, 'Nur für Administratoren')
        jobs = []
        for task, state in (
            ('genre', service.genre_prefill), ('nfo', service.scrape_recommendation_job),
            ('titles', service.series_rating_prefill), ('episodes', service.series_guide_prefill),
        ):
            if state['running']:
                jobs.append({'task': task, 'total': state['total'], 'done': state['done']})
        return {'metrics': snapshot(), 'jobs': jobs}
