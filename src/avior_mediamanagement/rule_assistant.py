"""Read-only film-rule and schedule proposals for the configuration editor."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request
from pydantic import Field

from . import chat
from .auth import ROLE_ADMIN
from .llm_metrics import current_task
from .auth_service import AuthService
from .config import FilmRuleConfig, StrictModel, next_cron_run

if TYPE_CHECKING:
    from .app import TimerApplication


class RuleSuggestionRequest(StrictModel):
    description: str = Field(min_length=1, max_length=1500)


class CronSuggestionRequest(StrictModel):
    description: str = Field(min_length=1, max_length=300)
    timezone: str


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

_CRON_PROMPT = """Convert the described schedule into one five-field cron expression.
Fields: minute, hour, day of month, month, day of week (0 or 7 is Sunday).
Return a JSON object only. Examples:
"alle zwei Stunden" -> {"cron":"0 */2 * * *"}
"um 04:00 Uhr" -> {"cron":"0 4 * * *"}
"werktags um halb sieben" -> {"cron":"30 6 * * mon-fri"}
Use only numbers, three-letter English month and weekday names, and * , - /.
A time without a day means every day. In German, "halb sieben" is 06:30.
Return {} if the text describes no schedule or one expression cannot express it exactly,
for example every 90 minutes, every second week, or 04:00 and 05:30."""


def _json_text(content: str) -> str:
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.DOTALL | re.IGNORECASE)
    return fenced.group(1) if fenced else content


def _cron_proposal(content: str, timezone_name: str) -> dict[str, object]:
    answer = json.loads(_json_text(content))
    expression = answer.get("cron") if isinstance(answer, dict) else None
    if not isinstance(expression, str):
        raise ValueError("No cron expression")
    expression = " ".join(expression.split())
    runs = [next_cron_run(expression, timezone_name, datetime.now(UTC))]
    while len(runs) < 3:
        runs.append(next_cron_run(expression, timezone_name, runs[-1]))
    return {"expression": expression, "next_runs": [run.isoformat() for run in runs]}


def _proposal(content: str) -> FilmRuleConfig:
    rule = FilmRuleConfig.model_validate_json(_json_text(content), strict=True)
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
    def require_admin(request: Request) -> None:
        user = auth.current_user(request)
        if user is None or user.role != ROLE_ADMIN:
            raise HTTPException(403, "Administrator access required")

    async def propose[T](
        task: str, prompt: str, description: str, parse: Callable[[str], T], invalid: str
    ) -> T:
        """Return the first valid model answer; an invalid one moves on to the next model."""
        endpoints = [
            endpoint
            for endpoint in await asyncio.to_thread(chat_endpoints, service.config, for_job=True)
            if chat.is_chat_endpoint(endpoint)
        ]
        if not endpoints:
            raise HTTPException(503, "No compatible chat model configured.")
        messages: list[dict[str, object]] = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": description},
        ]
        failure = "No chat model answered. Try again later."
        for endpoint in endpoints:
            token = current_task.set(task)
            try:
                content = await chat.json_content(endpoint, messages)
            finally:
                current_task.reset(token)
            if not content:
                continue
            try:
                return parse(content)
            except (ValueError, OverflowError, RecursionError):
                failure = invalid
        raise HTTPException(502, failure)

    @app.post("/api/rules/suggest")
    async def suggest_rule(request: Request, body: RuleSuggestionRequest):
        require_admin(request)
        description = body.description.strip()
        if not description:
            raise HTTPException(422, "Describe the film rule first.")
        rule = await propose(
            "rules", _PROMPT, description, _proposal,
            "No valid film rule returned. Describe one rule without regular expressions.",
        )
        return {"rule": rule.model_dump(mode="json", exclude_none=True)}

    @app.post("/api/config/cron-suggest")
    async def suggest_cron(request: Request, body: CronSuggestionRequest):
        require_admin(request)
        description = body.description.strip()
        if not description:
            raise HTTPException(422, "Describe the schedule first.")
        try:
            next_cron_run("0 0 * * *", body.timezone, datetime.now(UTC))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await propose(
            "cron", _CRON_PROMPT, description,
            lambda content: _cron_proposal(content, body.timezone),
            "This cannot be expressed as one cron schedule. Try a simpler description.",
        )
