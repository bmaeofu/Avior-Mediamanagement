"""Read-only film-rule proposals for the configuration editor."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request
from pydantic import Field

from . import chat
from .auth import ROLE_ADMIN
from .llm_metrics import current_task
from .auth_service import AuthService
from .config import FilmRuleConfig, StrictModel

if TYPE_CHECKING:
    from .app import TimerApplication


class RuleSuggestionRequest(StrictModel):
    description: str = Field(min_length=1, max_length=1500)


_PROMPT = """Return one film rule as a JSON object only. Example:
{"id":"weekend-films","decision":"include","mode":"all","conditions":[{"field":"weekday","operator":"contains","value":"sat|sun"},{"field":"subtitle","operator":"contains","value":"Spielfilm"}]}
Choose a short unique descriptive id. decision: include or exclude. mode: all (AND) or any (OR).
Use 1 to 12 conditions with nonempty string values. Fields: title, subtitle, description,
channel_id (only if an ID was provided), content_code (decimal), weekday (mon through sun),
start (ISO timestamp with UTC offset), episode_number, season. Case-insensitive operators:
equals, contains, not_contains, begins_with, ends_with. Separate alternatives in contains
or not_contains with |. Only for numbers or start: at_least, at_most.
Do not add settings or regular expressions. Preserve the user's search terms and language.
If the request cannot be expressed as one rule, return {} rather than dropping conditions."""


def _proposal(content: str) -> FilmRuleConfig:
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.DOTALL | re.IGNORECASE)
    rule = FilmRuleConfig.model_validate_json(fenced.group(1) if fenced else content, strict=True)
    if not rule.id.strip() or len(rule.id) > 100 or len(rule.conditions) > 12:
        raise ValueError("Invalid rule size")
    if rule.all_audio_tracks is not None:
        raise ValueError("Unsupported editor setting")
    for condition in rule.conditions:
        # Automatic previews must not run arbitrary model-generated regexes over
        # the EPG. The separate regex editor tests operator-supplied examples.
        if condition.operator == "regex":
            raise ValueError("Use the regex editor")
        if condition.operator in {"contains", "not_contains"}:
            if not condition.value.replace("|", "").strip():
                raise ValueError("Empty term list")
        if condition.operator in {"at_least", "at_most"}:
            if condition.field == "start":
                if datetime.fromisoformat(condition.value).tzinfo is None:
                    raise ValueError("Missing time zone")
            elif (
                condition.field not in {"content_code", "season", "episode_number"}
                or not condition.value.isdecimal()
            ):
                raise ValueError("Invalid numeric comparison")
    return rule.model_copy(update={"enabled": False})


def register_rule_assistant(
    app: FastAPI,
    service: TimerApplication,
    auth: AuthService,
    chat_endpoints: Callable[..., list[dict[str, object]]],
) -> None:
    @app.post("/api/rules/suggest")
    async def suggest_rule(request: Request, body: RuleSuggestionRequest):
        user = auth.current_user(request)
        if user is None or user.role != ROLE_ADMIN:
            raise HTTPException(403, "Administrator access required")
        description = body.description.strip()
        if not description:
            raise HTTPException(422, "Describe the film rule first.")
        endpoints = [
            endpoint
            for endpoint in await asyncio.to_thread(chat_endpoints, service.config, for_job=True)
            if endpoint["api"] in {"ollama", "openai"}
        ]
        if not endpoints:
            raise HTTPException(503, "No compatible chat model configured.")
        messages: list[dict[str, object]] = [
            {"role": "system", "content": _PROMPT},
            {"role": "user", "content": description},
        ]
        failure = "No chat model answered. Try again later."
        for endpoint in endpoints:
            token = current_task.set("rules")
            try:
                content = await chat.json_content(endpoint, messages)
            finally:
                current_task.reset(token)
            if not content:
                continue
            try:
                rule = _proposal(content)
            except (ValueError, OverflowError, RecursionError):
                failure = (
                    "No valid film rule returned. Describe one rule without regular expressions."
                )
                continue
            return {"rule": rule.model_dump(mode="json", exclude_none=True)}
        raise HTTPException(502, failure)
