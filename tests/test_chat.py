"""The chat carries the wall clock, because the model has none."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from dvbviewer_timer.chat import chat, system_prompt

BERLIN = ZoneInfo("Europe/Berlin")


def test_the_prompt_names_today_and_forbids_inventing_dates() -> None:
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "Freitag, der 30.10.2026" in prompt
    assert "Erfinde kein Datum" in prompt
    assert "`from` und `to` weg" in prompt
    assert "`planned_recordings`" in prompt


def test_the_prompt_defines_the_terms_the_model_has_to_interpret() -> None:
    """The chat has no file access; the words have to be in the prompt."""
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "Media-Library" in prompt
    assert "/media/transcoded/HD720" in prompt
    assert "`in_library: true`" in prompt
    assert "timer_action" in prompt
    assert "GET /api/llm-context" in prompt


def test_the_prompt_uses_the_weekday_of_the_given_moment() -> None:
    prompt = system_prompt(datetime(2026, 11, 2, 8, 0, tzinfo=BERLIN))

    assert "Montag, der 02.11.2026" in prompt


def test_the_chat_sends_the_dated_prompt_to_the_model() -> None:
    """Asked at night, the model must not answer from a season it remembers."""
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "Heute Abend läuft nichts auf ARTE.",
                    "tool_calls": [],
                }
            },
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://model:11434",
                        "model": "qwen3:8b",
                        "api": "ollama",
                    }
                ],
                messages=[{"role": "user", "content": "Läuft heute Abend etwas auf ARTE?"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert result["reply"] == "Heute Abend läuft nichts auf ARTE."
    system = seen[0]["messages"][0]
    assert system["role"] == "system"
    assert "30.10.2026" in system["content"]


async def _no_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {"error": f"not expected: {name}"}
