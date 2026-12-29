"""The chat carries the wall clock, because the model has none."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from avior_mediamanagement.chat import (
    chat,
    json_content,
    misplaced_episodes,
    system_prompt,
    tool_content,
    tools_for,
    with_claim_check,
)

BERLIN = ZoneInfo("Europe/Berlin")


def test_the_prompt_names_today_and_forbids_inventing_dates() -> None:
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "Freitag, der 30.10.2026" in prompt
    assert "Erfinde kein Datum" in prompt
    assert "`from` und `to` weg" in prompt
    assert "`planned_recordings`" in prompt


def test_clarification_pauses_required_search_and_keeps_context_for_the_answer():
    choices = ["Nach Ausstrahlung", "Nach Dauer"]
    question = "Wie soll ich die Ergebnisse sortieren?"
    original = "Zeige mir die besten Krimis aus der Mediathek"
    seen = []

    def handler(request):
        payload = json.loads(request.content)
        seen.append(payload["messages"])
        if len(seen) == 1:
            name, args = "ask_clarification", {"question": question, "options": choices}
        elif len(seen) == 2:
            name, args = "mediathek_search", {"genre": "Krimi", "sort": "length-desc"}
        else:
            return httpx.Response(200, json={"choices": [{"message": {"content": "Keine Treffer."}}]})
        call = {"function": {"name": name, "arguments": json.dumps(args)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    calls = []

    async def execute(name, args):
        calls.append(name)
        return {"total": 0, "rows": []}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            settings = dict(endpoints=[{"base_url": "http://local", "model": "m"}],
                            run_tool=execute, client=client, history=2)
            messages = [{"role": "user", "content": original}]
            result = await chat(messages=messages, **settings)
            assert result["reply"] == question and not calls and not result["reconcile_offer"]
            assert result["tool_calls"][0]["arguments"]["options"] == choices
            messages.extend([{"role": "assistant", "content": question, "tool_calls": result["tool_calls"]},
                             {"role": "user", "content": "Nach Dauer"}])
            await chat(messages=messages, **settings)

    asyncio.run(run())
    assert calls == ["mediathek_search"]
    assert seen[1][-3]["content"] == original
    assert all(choice in seen[1][-2]["content"] for choice in choices)
    assert seen[1][-1]["content"] == "Nach Dauer"


def test_explicit_imdb_series_filter_never_uses_personal_stars():
    requests = []

    def handler(request):
        if requests:
            return httpx.Response(200, json={"choices": [{"message": {"content": "Es gibt keine Serien mit eigener Bewertung über 7."}}]})
        args = {"source": "series", "filter": '[{"field":"rating","op":">","value":7}]',
                "select": "name,rating", "sort": "-rating"}
        call = {"function": {"name": "query", "arguments": json.dumps(args)}}
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

    async def execute(name, args):
        requests.append(args)
        return {"rows": [{"name": "Alpha", "imdb_rating": 8.2}], "total": 1}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(
                endpoints=[{"base_url": "http://local", "model": "m"}],
                messages=[{"role": "user", "content": "Welche Serien mit IMDB Bewertung >7 befinden sich in der Medialibrary?"}],
                run_tool=execute, client=client,
            )

    result = asyncio.run(run())
    assert requests == [{"source": "series", "filter": [{"field": "imdb_rating", "op": ">", "value": 7}],
                         "select": "name,imdb_rating,imdb_votes", "sort": "-imdb_rating"}]
    assert result["tool_calls"][0]["arguments"] == requests[0]
    assert "keine Serien" not in result["reply"]
    assert "1" in result["reply"] and "IMDb" in result["reply"]


def test_series_imdb_claim_without_a_lookup_is_not_published():
    events = []

    def handler(request):
        payload = json.loads(request.content)
        if payload.get("stream"):
            return httpx.Response(400, text="stream not supported")
        return httpx.Response(200, json={"choices": [{"message": {"content": "Keine Serien gefunden."}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(
                endpoints=[{"base_url": "http://local", "model": "m"}],
                messages=[{"role": "user", "content": "Serien mit IMDb > 7?"}],
                run_tool=_no_tool, client=client, emit=events.append,
            )

    result = asyncio.run(run())
    assert "Keine Serien" not in str(events) + str(result)
    assert "nicht verifizieren" in result["reply"]


def test_chat_reference_explains_every_query_field_and_native_pages():
    from avior_mediamanagement import chat_catalog, dataquery

    reference = chat_catalog.full_reference()
    for source, fields in dataquery.FIELDS.items():
        chapter = chat_catalog.chapters()[f"query.{source}"]
        for field in fields:
            assert f"{field} (" in chapter and dataquery.HINTS[source][field] in chapter
    assert "series.imdb_rating" in reference
    assert "UI.library" in reference
    topic = "library-metadata.sqlite.library_metadata"
    first = chat_catalog.describe({"topic": topic})
    pages = [chat_catalog.describe({"topic": topic, "page": n}) for n in range(1, first["pages"] + 1)]
    assert "".join(page["reference"] for page in pages).strip() == chat_catalog.chapters()[topic].strip()
    assert "error" in chat_catalog.describe({"topic": "SELECT * FROM users"})
    assert "error" in chat_catalog.describe({"topic": topic, "page": -1})


def test_the_prompt_routes_film_database_and_audio_questions_to_tools() -> None:
    prompt = system_prompt(datetime(2026, 12, 27, 12, 0, tzinfo=BERLIN))

    assert "film_db_search" in prompt
    assert "schauspieler" in prompt
    assert 'audio="5.1"' in prompt or 'audio: "5.1"' in prompt
    assert "content_genre" in prompt
    assert "season_count" in prompt
    assert "guide_seasons" in prompt
    assert "episode_in_season" in prompt
    assert "film_db_search" in {
        entry["function"]["name"] for entry in tools_for(True)
    }
    assert "mediathek_search" in {
        entry["function"]["name"] for entry in tools_for(True)
    }
    assert "Mediathek" in prompt
    assert "niemals mit `library_search`" in prompt
    assert "Rufe `mediathek_search` immer in diesem Zug auf" in prompt
    assert "warum nicht gleich?" in prompt
    assert 'topic: "Spielfilm"' in prompt
    assert '`type: "Spielfilm"`, nicht' in prompt
    assert "max_minutes" in prompt
    assert 'keinen Spielfilm-/Genre-Filter' not in prompt


def test_the_prompt_names_the_tab_instead_of_a_json_key() -> None:
    """The operator was told to look "unter `newest`" - a field he cannot see."""
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "Tab **Media Library**" in prompt
    assert "Umschalter **Series**" in prompt
    assert "Show episodes" in prompt
    assert "newest_recorded" in prompt
    assert "`limit: N`" in prompt
    assert "imdb_rating" in prompt
    assert "nennst du dem Operator nicht" in prompt


def test_the_prompt_defines_the_terms_the_model_has_to_interpret() -> None:
    """The chat has no file access; the words have to be in the prompt."""
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "Media-Library" in prompt
    assert "/media/transcoded/HD720" in prompt
    assert "`in_library: true`" in prompt
    assert "timer_action" in prompt
    assert "GET /api/llm-context" in prompt


def test_the_prompt_requires_a_self_check_before_answering() -> None:
    """A promise in the chat is not enough; the rule has to be in the prompt."""
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "prüfst du deine Antwort Zeile für Zeile" in prompt
    assert "Keine Zeile doppelt, keine angekündigte Zeile fehlt." in prompt
    assert "Zählfeld (`total`, `count`, `library_count`" in prompt
    assert "Gedankenstrich" in prompt
    assert "`rendered`: gib ihn unverändert aus" in prompt


def test_the_prompt_distinguishes_totals_shown_pages_and_incomplete_counts() -> None:
    """Counting, page size, several queries and lower bounds need their own words."""
    prompt = system_prompt(datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN))

    assert "427 Treffer, davon 30 Einträge angezeigt" in prompt
    assert "ordne keine Zahl einer anderen Abfrage zu" in prompt
    assert "mindestens X" in prompt
    assert 'nicht "nur zukünftige"' in prompt
    assert '"ab <Datum>"' in prompt


def test_a_duplicated_line_is_removed_and_reported() -> None:
    reply = "Die neuesten:\n\n- SOKO Potsdam - Kalte Fische\n- SOKO Potsdam - Kalte Fische"

    checked, unknown = with_claim_check(reply, [{"total": 1}])

    body = checked.split("⚠")[0]
    assert body.count("- SOKO Potsdam - Kalte Fische") == 1
    assert "Doppelte Zeile entfernt" in checked
    assert unknown == []


def test_a_wrong_stated_count_is_named() -> None:
    reply = "In den letzten sieben Tagen wurden 15 Krimis hinzugefügt."

    checked, _unknown = with_claim_check(reply, [{"total": 11}])

    assert "total = 11" in checked
    assert "in der Antwort steht 15" in checked


def test_negative_answer_cannot_contradict_positive_results():
    checked, _ = with_claim_check("Es gibt keine Serien.", [{"total": 3}])
    assert "Treffer geliefert" in checked


def test_a_page_size_is_not_the_total() -> None:
    checked, _ = with_claim_check("Insgesamt 30 Treffer.", [{"total": 427, "returned": 30}])
    assert "total = 427" in checked


def test_a_matching_count_is_left_alone() -> None:
    reply = "In den letzten 7 Tagen wurden 11 Krimis hinzugefügt."

    checked, _unknown = with_claim_check(reply, [{"total": 11}])

    assert checked == reply


def test_a_total_with_the_shown_page_count_is_left_alone() -> None:
    """'427 Treffer, davon 30 angezeigt' cites `total` and `returned` - both fit."""
    reply = "427 Treffer, davon 30 Einträge angezeigt."

    checked, _unknown = with_claim_check(
        reply, [{"total": 427, "returned": 30, "limit": 30}]
    )

    assert checked == reply


def test_a_count_of_either_query_in_the_same_turn_is_not_faulted() -> None:
    """With two tool calls the sentence may cite either result's counting field."""
    reply = "Auf ARTE gibt es 11 Treffer, im Rest 427 Angebote."
    results = [{"total": 427, "returned": 30}, {"total": 11, "returned": 11}]

    checked, _unknown = with_claim_check(reply, results)

    assert checked == reply


def test_a_count_no_result_of_the_turn_names_is_flagged_without_guessing() -> None:
    """Several totals: a number that fits none is named, but not pinned on one."""
    reply = "Es gibt 15 Sendungen."
    results = [{"total": 427}, {"total": 11}]

    checked, _unknown = with_claim_check(reply, results)

    assert "Kein Werkzeugergebnis dieses Zuges nennt 15" in checked
    assert "total = 427" in checked
    assert "total = 11" in checked


def test_an_inexact_total_is_never_enforced_against_the_answer() -> None:
    """`total_exact: false` makes the count a lower bound, not a verdict."""
    reply = "Mindestens 400 Angebote sind gelistet."
    result = {
        "total": 427,
        "total_exact": False,
        "warnings": ["upstream capped the candidate set"],
    }

    checked, _unknown = with_claim_check(reply, [result])

    assert checked == reply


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

    assert "nicht verifizieren" in result["reply"]
    # The first request is the readiness probe ("ready?") - the real turn is the
    # one that carries a system prompt.
    question = next(payload for payload in seen if payload["messages"][0]["role"] == "system")
    system = question["messages"][0]
    assert system["role"] == "system"
    assert "30.10.2026" in system["content"]
    assert "library-metadata.sqlite.series_imdb_rating" in system["content"]
    assert "UI.movie-db" in system["content"]


def _json_request(monkeypatch, endpoint, handler) -> str:
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
    )
    return asyncio.run(json_content(endpoint, [{"role": "user", "content": "JSON"}]))


def test_json_openai_drops_rejected_reasoning_even_on_the_slow_retry(monkeypatch) -> None:
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://host/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer token"
        body = json.loads(request.content)
        attempts.append((request.extensions["timeout"]["read"], body.pop("reasoning_effort", None)))
        assert body == {
            "model": "chosen",
            "messages": [{"role": "user", "content": "JSON"}],
            "temperature": 0,
        }
        if len(attempts) == 1:
            return httpx.Response(400)
        if len(attempts) == 2:
            raise httpx.ReadTimeout("busy")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"id":1}'}}]})

    endpoint = {
        "api": "openai", "base_url": "https://host/", "model": "chosen", "api_key": "token",
        "num_ctx": 2000, "reasoning": "low", "timeout_seconds": 4, "slow_timeout_seconds": 12,
    }
    assert _json_request(monkeypatch, endpoint, handler) == '{"id":1}'
    assert attempts == [(4, "low"), (4, None), (12, None)]


@pytest.mark.parametrize(
    ("reasoning", "think"), [("none", False), ("enabled", True), ("high", True)]
)
def test_json_ollama_uses_native_context_and_thinking(monkeypatch, reasoning, think) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://local/api/chat"
        assert json.loads(request.content) == {
            "model": "local-model",
            "messages": [{"role": "user", "content": "JSON"}],
            "options": {"temperature": 0, "num_ctx": 8192},
            "think": think,
            "stream": False,
        }
        return httpx.Response(200, json={"message": {"content": '{"titles":["A"]}'}})

    endpoint = {
        "api": "ollama", "base_url": "http://local/v1/", "model": "local-model",
        "num_ctx": 8192, "reasoning": reasoning,
    }
    assert _json_request(monkeypatch, endpoint, handler) == '{"titles":["A"]}'


def test_json_openai_does_not_send_an_ollama_thinking_switch(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "reasoning_effort" not in body and "think" not in body
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    endpoint = {"base_url": "https://host", "model": "chosen", "reasoning": "enabled"}
    assert _json_request(monkeypatch, endpoint, handler) == "{}"


def test_json_never_posts_to_native_decisions(monkeypatch) -> None:
    endpoint = {"api": "decisions", "base_url": "https://host", "model": "gemini-decision"}
    assert _json_request(monkeypatch, endpoint, lambda _: pytest.fail("unexpected POST")) == ""


@pytest.mark.parametrize(
    ("api", "failure", "budgets"),
    [
        ("openai", "timeout", [3, 10]),
        ("openai", "bad_request", [3, 3]),
        ("ollama", "bad_request", [3]),
        ("openai", "connection", [3]),
        ("openai", "empty_choices", [3]),
        ("openai", "not_json", [3]),
        ("ollama", "non_text", [3]),
    ],
)
def test_json_failure_stops_at_the_endpoint_budget(monkeypatch, api, failure, budgets) -> None:
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.extensions["timeout"]["read"])
        assert len(attempts) <= len(budgets)
        if failure == "timeout":
            raise httpx.ReadTimeout("busy")
        if failure == "connection":
            raise httpx.ConnectError("offline")
        if failure == "bad_request":
            return httpx.Response(400)
        if failure == "empty_choices":
            return httpx.Response(200, json={"choices": []})
        if failure == "not_json":
            return httpx.Response(200, text="unavailable")
        return httpx.Response(200, json={"message": {"content": ["invalid"]}})

    endpoint = {
        "api": api, "base_url": "http://host", "model": "chosen", "reasoning": "none",
        "timeout_seconds": 3, "slow_timeout_seconds": 10,
    }
    assert _json_request(monkeypatch, endpoint, handler) == ""
    assert attempts == budgets


async def _no_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {"error": f"not expected: {name}"}


def test_a_silent_host_is_abandoned_and_the_next_one_answers() -> None:
    """An average answer takes seconds; a host that is silent is busy."""
    import asyncio

    calls: list[str] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if host == "busy":
                calls.append("busy")
                # The read timeout httpcore would raise after the budget.
                raise httpx.ReadTimeout("busy", request=request)
            calls.append("idle")
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    async def run() -> dict[str, object]:
        transport = Transport()
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://busy:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://idle:11434", "model": "m", "api": "ollama"},
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                timeout=0.2,
                slow_timeout=2.0,
            )

    result = asyncio.run(run())

    assert result["reply"] == "hier"
    assert result["served_by"]["base_url"] == "http://idle:11434"
    assert calls[0] == "busy", "der belegte Host wird zuerst versucht"
    assert calls[-1] == "idle"


def test_the_readiness_answer_decides_the_order() -> None:
    """A host that does not answer "ready?" inside the window is tried last."""
    import asyncio

    calls: list[str] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            body = request.content.decode()
            if request.url.path.endswith("/api/ps"):
                # Both hosts have the model in memory, so the probe decides.
                return httpx.Response(200, json={"models": [{"name": "m", "model": "m"}]})
            if "ready?" in body and host == "slow":
                calls.append("probe-slow")
                raise httpx.ReadTimeout("slow", request=request)
            if "ready?" in body:
                calls.append(f"probe-{host}")
                return httpx.Response(200, json={"message": {"content": "ok"}})
            calls.append(f"answer-{host}")
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(transport=Transport()) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://slow:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://fast:11434", "model": "m", "api": "ollama"},
                ],
                preference="fastest",
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                ready_timeout=5.0,
            )

    result = asyncio.run(run())

    assert result["served_by"]["base_url"] == "http://fast:11434"
    assert "answer-slow" not in calls, "der stumme Host wird gar nicht gefragt"


def test_a_host_without_the_model_is_not_asked_first() -> None:
    """A host that would have to load the model pays 13 s before it answers."""
    import asyncio

    calls: list[str] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if request.url.path.endswith("/api/ps"):
                models = [] if host == "cold" else [{"name": "m", "model": "m"}]
                return httpx.Response(200, json={"models": models})
            body = request.content.decode()
            if "ready?" in body:
                calls.append(f"probe-{host}")
                return httpx.Response(200, json={"message": {"content": "ok"}})
            calls.append(f"answer-{host}")
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(transport=Transport()) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://cold:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://warm:11434", "model": "m", "api": "ollama"},
                ],
                preference="fastest",
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
            )

    result = asyncio.run(run())

    assert result["served_by"]["base_url"] == "http://warm:11434"
    assert "probe-cold" not in calls, "ein kalter Host wird nicht mit Fragen geweckt"


def test_a_host_with_another_model_steps_back() -> None:
    """Swapping a loaded model costs more than asking the other instance."""
    import asyncio

    calls: list[str] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if request.url.path.endswith("/api/ps"):
                models = (
                    [{"name": "ein-anderes-modell", "model": "ein-anderes-modell"}]
                    if host == "busy"
                    else [{"name": "m", "model": "m"}]
                )
                return httpx.Response(200, json={"models": models})
            body = request.content.decode()
            if "ready?" in body:
                calls.append(f"probe-{host}")
                return httpx.Response(200, json={"message": {"content": "ok"}})
            calls.append(f"answer-{host}")
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(transport=Transport()) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://busy:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://free:11434", "model": "m", "api": "ollama"},
                ],
                preference="fastest",
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
            )

    result = asyncio.run(run())

    assert result["served_by"]["base_url"] == "http://free:11434"
    assert "probe-busy" not in calls


def test_with_no_model_loaded_the_first_host_is_told_to_load_it() -> None:
    """No host has it: load on the first one, wait, then ask."""
    import asyncio

    calls: list[str] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if request.url.path.endswith("/api/ps"):
                return httpx.Response(200, json={"models": []})
            if request.url.path.endswith("/api/generate"):
                calls.append(f"load-{host}")
                return httpx.Response(200, json={"response": "", "done": True})
            body = request.content.decode()
            if "ready?" in body:
                calls.append(f"probe-{host}")
                return httpx.Response(200, json={"message": {"content": "ok"}})
            calls.append(f"answer-{host}")
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(transport=Transport()) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://first:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://second:11434", "model": "m", "api": "ollama"},
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                load_timeout=15.0,
            )

    result = asyncio.run(run())

    assert result["served_by"]["base_url"] == "http://first:11434"
    assert calls[0] == "load-first", "die primäre Instanz wird mit dem Laden beauftragt"


def test_every_endpoint_receives_the_same_conversation() -> None:
    """A switch mid-turn must not drop what the operator already said."""
    import asyncio

    seen: list[list[dict[str, str]]] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if request.url.path.endswith("/api/ps"):
                models = [] if host == "cold" else [{"name": "m", "model": "m"}]
                return httpx.Response(200, json={"models": models})
            payload = json.loads(request.content)
            if payload["messages"][0]["content"] == "ready?":
                return httpx.Response(200, json={"message": {"content": "ok"}})
            if host == "first":
                raise httpx.ReadTimeout("first", request=request)
            seen.append(payload["messages"])
            return httpx.Response(
                200, json={"message": {"content": "hier", "tool_calls": []}}
            )

    thread = [
        {"role": "user", "content": "Welche Filme kommen morgen?"},
        {"role": "assistant", "content": "Zwei Stück."},
        {"role": "user", "content": "Und übermorgen?"},
    ]

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(transport=Transport()) as client:
            return await chat(
                endpoints=[
                    {"base_url": "http://first:11434", "model": "m", "api": "ollama"},
                    {"base_url": "http://second:11434", "model": "m", "api": "ollama"},
                ],
                messages=thread,
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
            )

    result = asyncio.run(run())

    assert result["served_by"]["base_url"] == "http://second:11434"
    conversation = seen[-1]
    assert conversation[0]["role"] == "system"
    assert [message["content"] for message in conversation[1:]] == [
        "Welche Filme kommen morgen?",
        "Zwei Stück.",
        "Und übermorgen?",
    ]


def test_a_large_tool_result_reaches_the_model_as_valid_json() -> None:
    """A cut in the middle of an object is what made the model invent an answer."""
    result = {
        "series": "In aller Freundschaft",
        "library_count": 327,
        "planned_count": 19,
        "airing_count": 295,
        "library": [
            {
                "number": 1000 + index,
                "episode": f"Folge {index}",
                "copies": 1,
                "path": f"/media/tv/SerienHD/In aller Freundschaft ({1000 + index}) - Folge {index}.mkv",
            }
            for index in range(327)
        ],
        "planned": [],
        "airing": [],
    }

    text = tool_content(result, 6000)
    parsed = json.loads(text)

    assert len(text) <= 6000
    assert parsed["truncated_for_model"] is True
    assert parsed["library_count"] == 327
    assert parsed["rows_of"] == 327
    assert parsed["rows_shown"] == len(parsed["rows"]) + len(parsed["rows_tail"])
    assert parsed["rows_shown"] < 327
    assert parsed["rows"][0]["number"] == 1000
    # "Die neuesten" is a common question, so the end of the list travels too.
    assert parsed["rows_tail"][-1]["number"] == 1326


def test_a_small_tool_result_is_passed_through_unchanged() -> None:
    result = {"series": "X", "library_count": 2, "library": [{"number": 1, "episode": "A"}]}

    assert json.loads(tool_content(result, 6000)) == result


def test_plan_summary_counts_survive_a_tight_tool_budget() -> None:
    result = {
        "prevented_by_acceptable_copy": 2856,
        "prevented_by_acceptable_copy_detail": {
            "an existing copy already matches at 1280x720": 2847,
        },
        "prevented_by_timer_cap": 133,
        "prevented_by_started_airing": 7,
        "added": 256,
        "kept": 1523,
        "decisions": 14355,
        "by_action": {"skip": 3091, "keep": 1523, "add": 256},
        "skipped_by_reason": {"an existing copy already matches at 1280x720": 2847},
        "reasons": {"new matching movie": 1500},
        "freshness": {"stale": True, "reasons": ["the EPG snapshot is old"]},
    }

    parsed = json.loads(tool_content(result, 500))

    assert parsed["prevented_by_acceptable_copy"] == 2856
    assert parsed["prevented_by_acceptable_copy_detail"] == {
        "an existing copy already matches at 1280x720": 2847,
    }
    assert parsed["decisions"] == 14355
    assert parsed["freshness"]["stale"] is True


def test_a_path_no_tool_delivered_is_marked_in_the_answer() -> None:
    """The check has to work on a path the model invented, not only on real ones."""
    result = {
        "library": [
            {"number": 1153, "episode": "Des Guten zu viel",
             "path": "/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1153) - Des Guten zu viel.mkv"}
        ]
    }
    reply = (
        "Neueste: 1153 Des Guten zu viel "
        "(/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1153) - Des Guten zu viel.mkv)\n"
        "und 1152 (/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1152) - Erfunden.mkv)"
    )

    checked, unknown = with_claim_check(reply, [result])

    assert unknown == ["/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1152) - Erfunden.mkv"]
    assert "unbelegt" in checked
    assert "Erfunden.mkv" in checked
    assert checked.startswith(reply)


def test_a_reply_without_paths_is_returned_unchanged() -> None:
    checked, unknown = with_claim_check("Es gibt 320 Episoden.", [{"library": []}])

    assert checked == "Es gibt 320 Episoden."
    assert unknown == []


def test_the_turn_marks_a_path_the_tool_never_returned() -> None:
    """End to end: tool call, answer with one real and one invented path."""
    real = "/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1153) - Des Guten zu viel.mkv"
    invented = "/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft (1152) - Erfunden.mkv"
    rounds = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        rounds["count"] += 1
        if rounds["count"] == 1:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "series_episodes",
                                    "arguments": {"name": "In aller Freundschaft"},
                                }
                            }
                        ],
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": f"Neueste: {real}\nÄltere: {invented}",
                    "tool_calls": [],
                }
            },
        )

    async def run_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
        return {"library_count": 320, "library": [{"number": 1153, "episode": "Des Guten zu viel", "path": real}]}

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[{"base_url": "http://model:11434", "model": "qwen3:8b", "api": "ollama"}],
                messages=[{"role": "user", "content": "Neueste Episode?"}],
                run_tool=run_tool,
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert result["unverified_paths"] == [invented]
    assert "nicht verifizieren" in result["reply"]
    assert invented not in result["reply"]
    # The raw result stays out of the public payload.
    assert all("result_value" not in call for call in result["tool_calls"])


def test_the_newest_entries_are_named_instead_of_the_end_of_the_list() -> None:
    """Unnumbered files sort last, so the tail of the list is not the newest."""
    library = [
        {
            "number": 1000 + index,
            "episode": f"Folge {index}",
            "copies": 1,
            "path": f"/media/tv/SerienHD/In aller Freundschaft/In aller Freundschaft ({1000 + index}) - Folge {index}.mkv",
        }
        for index in range(200)
    ]
    library += [
        {"number": None, "episode": "Ohne Nummer A", "path": "/media/tv/S/a.mkv"},
        {"number": None, "episode": "Ohne Nummer B", "path": "/media/tv/S/b.mkv"},
    ]

    view = json.loads(tool_content({"library_count": 202, "library": library}, 6000))

    assert [row["number"] for row in view["newest"]] == [1199, 1198, 1197, 1196, 1195]
    assert [row["number"] for row in view["oldest"]] == [1000, 1001, 1002, 1003, 1004]
    # The note is the first key, because the model reads the payload top-down.
    assert list(view)[0] == "note"


def test_the_turn_reports_how_long_it_took() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"message": {"content": "Fertig.", "tool_calls": []}}
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[{"base_url": "http://model:11434", "model": "m", "api": "ollama"}],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert isinstance(result["took_seconds"], float)
    assert result["took_seconds"] >= 0.0


def test_the_answer_keeps_its_duration_in_the_archive(tmp_path: Path) -> None:
    from avior_mediamanagement.chat_history import ChatHistory

    history = ChatHistory(tmp_path / "chats.sqlite")
    history.save(
        "chat-1",
        [{"role": "user", "content": "Wie lange?"}],
        owner="test",
        reply="So lange.",
        took_seconds=12.5,
    )

    thread = history.get("chat-1", owner="test")

    assert thread is not None
    assert thread.messages[-1].took_seconds == 12.5


def test_a_path_from_the_index_counts_as_evidence() -> None:
    """Episode 334 was named from an earlier turn; the file is real."""
    real = "/media/tv/KrimiHD/In aller Freundschaft/In aller Freundschaft (334) - Umwege.mkv"
    invented = "/media/tv/KrimiHD/In aller Freundschaft/In aller Freundschaft (999) - Erfunden.mkv"
    reply = f"Vorhanden: {real}"

    checked, unknown = with_claim_check(reply, [], lambda path: path == real)

    assert unknown == []
    assert checked == reply

    _checked, unknown = with_claim_check(f"Vorhanden: {invented}", [], lambda path: path == real)

    assert unknown == [invented]


def test_a_number_paired_with_a_foreign_title_is_caught() -> None:
    """The model wrote "(334) - Schadensbegrenzung"; 334 is "Umwege"."""
    result = {
        "library": [
            {"number": 3, "episode": "Schadensbegrenzung",
             "title": "In aller Freundschaft (3) - Schadensbegrenzung"},
            {"number": 334, "episode": "Umwege",
             "title": "In aller Freundschaft (334) - Umwege"},
        ]
    }

    wrong = misplaced_episodes(
        "Die Episode In aller Freundschaft (334) - Schadensbegrenzung ist da.", [result]
    )
    assert [row["number"] for row in wrong] == [334]

    right = misplaced_episodes(
        "Die Episode In aller Freundschaft (334) - Umwege ist da.", [result]
    )
    assert right == []


def test_a_correction_round_fixes_the_pairing() -> None:
    """One re-ask with the row in hand, not an endless loop."""
    calls = {"tool": 0, "corrected": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        messages = body.get("messages") or []
        last = messages[-1] if messages else {}
        text = json.dumps(messages, ensure_ascii=False)
        if "Deine Antwort nennt eine Folgennummer" in text:
            calls["corrected"] += 1
            return httpx.Response(200, json={
                "message": {"content": "In aller Freundschaft (334) - Umwege liegt vor.", "tool_calls": []}
            })
        if last.get("role") == "tool":
            calls["tool"] += 1
            return httpx.Response(200, json={
                "message": {"content": "Folge (334) - Schadensbegrenzung liegt vor.", "tool_calls": []}
            })
        return httpx.Response(200, json={
            "message": {"content": "", "tool_calls": [
                {"function": {"name": "series_episodes", "arguments": {"name": "In aller Freundschaft"}}}
            ]}
        })

    async def run_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
        return {"library_count": 1, "library": [{
            "number": 334, "episode": "Umwege",
            "title": "In aller Freundschaft (334) - Umwege",
        }]}

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[{"base_url": "http://model:11434", "model": "m", "api": "ollama"}],
                messages=[{"role": "user", "content": "Bitte Folge 334 abspielen"}],
                run_tool=run_tool,
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert calls == {"tool": 1, "corrected": 1}
    assert result["reply"] == "In aller Freundschaft (334) - Umwege liegt vor."


def test_a_long_thread_is_trimmed_to_the_window_before_the_request() -> None:
    """The window is known, so the request is made to fit instead of truncated."""
    from avior_mediamanagement.chat import fit_conversation

    tools = [{"type": "function", "function": {"name": "t", "description": "y" * 500}}]
    conversation: list[dict[str, object]] = [{"role": "system", "content": "s" * 10630}]
    for index in range(10):
        conversation.append({"role": "user", "content": f"frage {index} " + "x" * 900})
        conversation.append({"role": "assistant", "content": f"antwort {index} " + "y" * 900})
    conversation.append({"role": "user", "content": "bitte episode 334 abspielen"})

    removed = fit_conversation(conversation, tools, 8192)

    used = sum(len(str(message.get("content") or "")) for message in conversation)
    used += len(json.dumps(tools))
    assert removed > 0
    assert used / 3.4 < 8192 * 0.8
    # The system prompt and the newest question survive; a tool message never
    # ends up without the call that produced it.
    assert conversation[0]["role"] == "system"
    assert conversation[-1]["content"] == "bitte episode 334 abspielen"
    roles = [message["role"] for message in conversation]
    assert roles.count("user") == roles.count("assistant") + 1


def test_an_answer_that_ignores_the_asked_number_is_sent_back_once() -> None:
    """Asked for 334 the model answered about episode 3 - internally consistent."""
    calls = {"corrected": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        messages = body.get("messages") or []
        last = messages[-1] if messages else {}
        if "Die Frage betrifft Folge 334" in json.dumps(messages, ensure_ascii=False):
            calls["corrected"] += 1
            return httpx.Response(200, json={"message": {
                "content": "In aller Freundschaft (334) - Umwege liegt vor.", "tool_calls": []}})
        if last.get("role") == "tool":
            return httpx.Response(200, json={"message": {
                "content": "Die Episode Schadensbegrenzung (Folge 3) liegt vor.", "tool_calls": []}})
        return httpx.Response(200, json={"message": {"content": "", "tool_calls": [
            {"function": {"name": "series_episodes", "arguments": {"name": "In aller Freundschaft"}}}]}})

    async def run_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
        return {"library_count": 2, "library": [
            {"number": 3, "episode": "Schadensbegrenzung",
             "title": "In aller Freundschaft (3) - Schadensbegrenzung"},
            {"number": 334, "episode": "Umwege", "title": "In aller Freundschaft (334) - Umwege"},
        ]}

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[{"base_url": "http://model:11434", "model": "m", "api": "ollama"}],
                messages=[{"role": "user", "content": "Bitte episode 334 abspielen"}],
                run_tool=run_tool,
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert calls["corrected"] == 1
    assert "334" in result["reply"]


def test_an_openai_host_gets_the_configured_bearer_token() -> None:
    """Gemini's compatibility API authenticates with a bearer token."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok", "tool_calls": []}}]},
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "https://generativelanguage.example/openai",
                        "model": "gemini-2.5-flash",
                        "api": "openai",
                        "api_key": "test-key",
                    }
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    asyncio.run(run())

    assert seen
    assert all(
        request.headers.get("authorization") == "Bearer test-key" for request in seen
    )


def test_a_host_that_failed_is_named_in_the_answer() -> None:
    """A silent fallback leaves the operator wondering why Gemini never answered."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "broken" in url:
            return httpx.Response(500, text="boom")
        # The fallback answers readiness slower, so the broken host is preferred
        # and its failure is what the answer has to name.
        time.sleep(0.05)
        if url.endswith("/api/ps"):
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        return httpx.Response(
            200, json={"message": {"content": "ok", "tool_calls": []}}
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://broken/v1",
                        "model": "gemini-2.5-flash",
                        "api": "openai",
                        "api_key": "key",
                    },
                    {
                        "base_url": "http://local:11434",
                        "model": "qwen3:8b",
                        "api": "ollama",
                    },
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    result = asyncio.run(run())

    assert result["served_by"]["model"] == "qwen3:8b"
    skipped = result["skipped"]
    assert any(entry["model"] == "gemini-2.5-flash" for entry in skipped)
    assert any("500" in str(entry["reason"]) for entry in skipped)


def test_a_rejected_request_names_the_host_answer() -> None:
    """The host's 400 body names the rejected field; keep it for the operator."""
    from avior_mediamanagement.chat import ChatUnavailable

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"message": "Unknown name reason_effort"}}
        )

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            await chat(
                endpoints=[
                    {
                        "base_url": "https://generativelanguage.example/openai",
                        "model": "gemini-3.5-flash-lite",
                        "api": "openai",
                        "api_key": "key",
                    }
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
                now=datetime(2026, 10, 30, 21, 15, tzinfo=BERLIN),
            )

    with pytest.raises(ChatUnavailable) as caught:
        asyncio.run(run())

    reason = caught.value.attempts[0]["reason"]
    assert "Unknown name reason_effort" in reason


def test_the_query_procedure_is_offered_only_when_enabled() -> None:
    enabled = {entry["function"]["name"] for entry in tools_for(True)}
    disabled = {entry["function"]["name"] for entry in tools_for(False)}
    assert "query" in enabled
    assert "query" not in disabled
    # The fixed procedures are never gated.
    assert "lookup" in enabled and "lookup" in disabled


def test_the_query_tool_description_carries_the_schema() -> None:
    spec = next(
        entry for entry in tools_for(True) if entry["function"]["name"] == "query"
    )
    description = spec["function"]["description"]
    assert "library" in description and "year:number" in description
    assert "recorded_year" in description
    assert "release year" in description
    assert "sum_episodes" in description
    assert "contains" in description
    assert spec["function"]["parameters"]["properties"]["source"]["enum"] == [
        "library",
        "epg",
        "timer",
        "series",
    ]


def test_a_large_query_result_keeps_its_rows_when_trimmed() -> None:
    result = {
        "source": "library",
        "total": 500,
        "returned": 200,
        "limit": 200,
        "truncated": True,
        "rows": [
            {"title": f"Film {index}", "year": 2000 + index, "path": "/media/tv/" + "x" * 80}
            for index in range(200)
        ],
    }
    text = tool_content(result, 2000)
    parsed = json.loads(text)
    assert parsed["truncated_for_model"] is True
    assert parsed["rows_shown"] > 0
    assert parsed["rows"], "a trimmed query result must still carry rows"
    assert parsed["total"] == 500


def _endpoint_tools(monkeypatch, primary_answers, fallback_records):
    """Drive one turn with a failing primary and a recording fallback."""
    import avior_mediamanagement.chat as module

    async def fake_preferred(_http, endpoints, *_args, **_kwargs):
        return list(endpoints)

    monkeypatch.setattr(module, "_preferred", fake_preferred)
    state = {"primary_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "primary":
            index = state["primary_calls"]
            state["primary_calls"] += 1
            if index < len(primary_answers):
                return primary_answers[index]
            return httpx.Response(503, text="down")
        fallback_records.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Antwort vom kleinen Modell"}}]},
        )

    return httpx.MockTransport(handler), state


def test_a_fallback_without_query_never_sees_the_tool(monkeypatch) -> None:
    records: list[dict] = []
    transport, _state = _endpoint_tools(monkeypatch, [], records)

    async def run_tool(_name, _arguments):
        return {"total": 1}

    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://primary/v1",
                        "model": "strong",
                        "api": "openai",
                        "allow_queries": True,
                    },
                    {
                        "base_url": "http://fallback/v1",
                        "model": "small",
                        "api": "openai",
                        "allow_queries": False,
                    },
                ],
                messages=[{"role": "user", "content": "Wie viele Krimis ab 2015?"}],
                run_tool=run_tool,
                client=client,
            )

    result = asyncio.run(run())

    assert result["reply"] == "Antwort vom kleinen Modell"
    assert records, "the fallback must have been asked"
    names = {entry["function"]["name"] for entry in records[0]["tools"]}
    assert "query" not in names
    assert "lookup" in names


def test_a_fallback_keeps_query_when_the_turn_already_used_it(monkeypatch) -> None:
    tool_call = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {
                                    "name": "query",
                                    "arguments": '{"source": "library"}',
                                },
                            }
                        ],
                    }
                }
            ]
        },
    )
    records: list[dict] = []
    transport, state = _endpoint_tools(monkeypatch, [tool_call], records)
    calls: list[tuple[str, dict]] = []

    async def run_tool(name, arguments):
        calls.append((name, arguments))
        return {"source": "library", "total": 2, "returned": 2, "rows": []}

    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://primary/v1",
                        "model": "strong",
                        "api": "openai",
                        "allow_queries": True,
                    },
                    {
                        "base_url": "http://fallback/v1",
                        "model": "small",
                        "api": "openai",
                        "allow_queries": False,
                    },
                ],
                messages=[{"role": "user", "content": "Wie viele?"}],
                run_tool=run_tool,
                client=client,
            )

    result = asyncio.run(run())

    assert state["primary_calls"] == 2
    assert [name for name, _arguments in calls] == ["query"]
    assert result["reply"] == "Antwort vom kleinen Modell"
    names = {entry["function"]["name"] for entry in records[0]["tools"]}
    assert "query" in names, "the conversation already contains a query call"


def test_a_mediathek_question_without_a_tool_call_is_sent_back_once() -> None:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "In der Mediathek sind derzeit keine Fantasy-Filme verfügbar.",
                                "tool_calls": [],
                            }
                        }
                    ]
                },
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call-1",
                                        "type": "function",
                                        "function": {
                                            "name": "mediathek_search",
                                            "arguments": '{"genre": "Fantasy"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "In der Mediathek gibt es 1 Fantasy-Angebot.",
                            "tool_calls": [],
                        }
                    }
                ]
            },
        )

    async def run_tool(name: str, arguments: dict[str, object]) -> dict[str, object]:
        assert name == "mediathek_search"
        assert arguments == {"genre": "Fantasy"}
        return {"total": 1, "rows": [{"title": "Beispiel", "channel": "ARD"}]}

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://model/v1",
                        "model": "small",
                        "api": "openai",
                    }
                ],
                messages=[
                    {
                        "role": "user",
                        "content": "Welche Fantasy Filme befinden sich in der Mediathek",
                    }
                ],
                run_tool=run_tool,
                client=client,
            )

    result = asyncio.run(run())

    assert len(requests) == 3
    assert result["tool_calls"][0]["name"] == "mediathek_search"
    assert "1 Fantasy-Angebot" in result["reply"]


def test_hosted_model_keeps_history_when_stale_ollama_num_ctx_is_configured() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Die sechs Angebote wurden bereits geprüft.",
                            "tool_calls": [],
                        }
                    }
                ]
            },
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://hosted/v1",
                        "model": "nvidia/nemotron",
                        "api": "openai",
                        "num_ctx": 512,
                    }
                ],
                messages=[
                    {
                        "role": "user",
                        "content": "Welche Science Fiction Filme gibt es in der Mediathek",
                    },
                    {
                        "role": "assistant",
                        "content": "In der Mediathek gibt es 6 Science-Fiction-Angebote.",
                    },
                    {"role": "user", "content": "Bitte nochmals prüfen"},
                ],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
            )

    result = asyncio.run(run())

    assert "bereits geprüft" in result["reply"]
    messages = seen[0]["messages"]
    assert [message["role"] for message in messages if message["role"] != "system"] == [
        "user",
        "assistant",
        "user",
    ]
    assert "Science Fiction" in messages[1]["content"]
    assert messages[-1]["content"] == "Bitte nochmals prüfen"


def test_a_host_that_answers_after_a_short_timeout_is_not_listed_as_skipped() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("slow first try", request=request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Fertig.", "tool_calls": []}}]},
        )

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://model/v1",
                        "model": "m",
                        "api": "openai",
                        "timeout_seconds": 1.0,
                        "slow_timeout_seconds": 1.0,
                    }
                ],
                messages=[{"role": "user", "content": "Hallo"}],
                run_tool=lambda name, arguments: _no_tool(name, arguments),
                client=client,
            )

    result = asyncio.run(run())

    assert result["reply"] == "Fertig."
    assert result["skipped"] == []


def test_gemini_is_not_handed_foreign_tool_history_after_a_timeout() -> None:
    primary_calls = 0
    gemini_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal primary_calls, gemini_calls
        if "generativelanguage.googleapis.com" in request.url.host:
            gemini_calls += 1
            return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})
        primary_calls += 1
        if primary_calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call-1",
                                        "type": "function",
                                        "function": {
                                            "name": "mediathek_search",
                                            "arguments": '{"type": "Spielfilm"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if primary_calls == 2:
            raise httpx.ReadTimeout("slow primary", request=request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Antwort vom primären Host.",
                            "tool_calls": [],
                        }
                    }
                ]
            },
        )

    async def run_tool(_name: str, _arguments: dict[str, object]) -> dict[str, object]:
        return {"total": 2, "rows": []}

    async def run() -> dict[str, object]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await chat(
                endpoints=[
                    {
                        "base_url": "http://primary/v1",
                        "model": "nvidia/nemotron",
                        "api": "openai",
                        "timeout_seconds": 1.0,
                        "slow_timeout_seconds": 1.0,
                    },
                    {
                        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                        "model": "gemini-3.5-flash-lite",
                        "api": "openai",
                    },
                ],
                messages=[{"role": "user", "content": "Welche Spielfilme?"}],
                run_tool=run_tool,
                client=client,
            )

    result = asyncio.run(run())

    assert result["reply"] == "Antwort vom primären Host."
    assert primary_calls == 3
    assert gemini_calls == 0
    assert result["skipped"] == []


def test_a_trimmed_series_result_keeps_the_newest_recordings() -> None:
    result = {
        "series": "SOKO 5113",
        "library_count": 400,
        "library": [
            {"episode": f"Folge {index}", "number": index, "path": "/media/tv/x.mkv"}
            for index in range(200)
        ],
        "newest_recorded": [
            {
                "episode": "Der Neue",
                "number": 1,
                "season": 6,
                "episode_in_season": 4,
                "recorded_at": "2026-11-01T20:15:00",
            }
        ],
    }
    parsed = json.loads(tool_content(result, 1500))
    assert parsed["truncated_for_model"] is True
    assert parsed["newest_recorded"][0]["episode"] == "Der Neue"
    assert parsed["newest_recorded"][0]["season"] == 6
    assert parsed["newest_recorded"][0]["episode_in_season"] == 4


@pytest.mark.parametrize("native", [False, True])
def test_stream_assembles_tools_before_dispatch_and_emits_text_immediately(monkeypatch, native):
    import avior_mediamanagement.chat as module

    events, metrics, executions = [], [], []
    monkeypatch.setattr(module.llm_metrics, "record", lambda *a, **kw: metrics.append(kw))

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            def chunk(message, done=False):
                if native:
                    return (json.dumps({"message": message, "done": done, "eval_count": 4}) + "\n").encode()
                data = {"choices": [{"delta": message}], "usage": {"total_tokens": 4}}
                return f"data: {json.dumps(data)}\n\n".encode()

            if not executions:
                if native:
                    yield chunk({"tool_calls": [{"function": {"name": "mediathek_search",
                                                            "arguments": {"q": "Test"}}}]})
                else:
                    yield chunk({"tool_calls": [{"index": 0, "id": "abc", "type": "function",
                                                 "function": {"name": "mediathek_search",
                                                              "arguments": '{"q":'}}]})
                    yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": '"Test"}'}}]})
            else:
                yield chunk({"content": "Ein "})
                assert {"type": "delta", "text": "Ein "} in events
                yield chunk({"content": "Angebot."})
            yield chunk({}, True)
            if not native:
                yield b"data: [DONE]\n\n"

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"models": [{"name": "stream"}]})
        payload = json.loads(request.content)
        assert payload["stream"]
        assert {t["function"]["name"] for t in payload["tools"]} == {"mediathek_search", "ask_clarification"}
        if executions:
            assert payload["messages"][-1]["tool_name" if native else "tool_call_id"] == (
                "mediathek_search" if native else "abc"
            )
        return httpx.Response(200, stream=Stream())

    async def execute(name, args):
        executions.append((name, args))
        return {"total": 1, "rows": [{"title": "Test"}], "private": "omit"}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(
                endpoints=[{"api": "ollama" if native else "openai", "base_url": "http://stream", "model": "stream"}],
                messages=[{"role": "user", "content": "Suche Test in der Mediathek"}],
                run_tool=execute, client=client, emit=events.append,
            )

    result = asyncio.run(run())
    assert result["reply"] == "Ein Angebot."
    assert executions == [("mediathek_search", {"q": "Test"})]
    assert [e["call"] for e in events if e["type"] == "tool"] == result["tool_calls"]
    assert "private" not in str(events)
    assert metrics[-1]["tokens"] == 4


@pytest.mark.parametrize("tool,args", [
    ("include_broadcast", {"title": "X"}), ("query", {"source": "library"}),
    ("offer_reconcile", {}), ("unknown", {}),
])
def test_restricted_tools_are_not_dispatched_or_exposed(tool, args):
    events = []

    def handler(request):
        data = json.loads(request.content)
        assert {t["function"]["name"] for t in data["tools"]} == {"query", "service_status", "ask_clarification"}
        query = next(t["function"] for t in data["tools"] if t["function"]["name"] == "query")
        assert query["parameters"]["properties"]["source"]["enum"] == ["timer"]
        message = {"content": "fake", "tool_calls": [{"function": {"name": tool, "arguments": args}}]}
        return httpx.Response(200, json={"choices": [{"message": message}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(
                endpoints=[{"base_url": "http://restricted", "model": "m"}],
                messages=[{"role": "user", "content": "Bitte prüfen"}],
                run_tool=lambda *_: pytest.fail("unauthorized dispatch"), client=client,
                allowed_tools={"query", "service_status"}, emit=events.append,
            )
    result = asyncio.run(run())
    assert result["tool_calls"] == []
    assert "fake" not in str(events) + str(result)


def test_switched_protocol_keeps_history_and_reports_actual_endpoint(monkeypatch):
    import avior_mediamanagement.chat as module

    hosts = [{"base_url": "http://hosted", "model": "large"},
             {"base_url": "http://local", "model": "small", "api": "ollama", "num_ctx": 512}]
    history = [{"role": "user", "content": "früher"}, {"role": "assistant", "content": "ja"},
               {"role": "user", "content": "aktuell"}]
    async def order(*args):
        return hosts[::-1]
    monkeypatch.setattr(module, "_preferred", order)
    metrics = []
    monkeypatch.setattr(module.llm_metrics, "record", lambda *a, **kw: metrics.append(kw))
    ticks = iter([100.0, 104.0])
    monkeypatch.setattr(module, "perf_counter", lambda: next(ticks))

    def handler(request):
        messages = json.loads(request.content)["messages"]
        if request.url.host == "local":
            assert messages[1] == history[-1]
            if messages[-1]["role"] == "tool":
                assert messages[-1]["tool_name"] == "service_status"
                raise httpx.ReadTimeout("busy")
            return httpx.Response(200, json={"message": {"tool_calls": [
                {"function": {"name": "service_status", "arguments": {}}}
            ]}})
        assert messages[1:4] == history
        call = messages[-2]["tool_calls"][0]
        assert call["id"] == messages[-1]["tool_call_id"]
        assert call["function"]["arguments"] == "{}"
        assert "tool_name" not in messages[-1]
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(endpoints=hosts, messages=history, run_tool=_no_tool, client=client)

    result = asyncio.run(run())
    assert result["served_by"]["model"] == "large"
    assert result["took_seconds"] == 4.0
    assert metrics[1]["timeout"] and metrics[-1]["fallback"]


def test_repeated_calls_do_not_leak_internal_results():
    executions = []
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"function": {"name": "service_status", "arguments": "{}"}}
        ]}}]})

    async def execute(name, args):
        executions.append(name)
        return {"private": "do not return"}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(endpoints=[{"base_url": "http://repeat", "model": "repeat"}],
                              messages=[{"role": "user", "content": "Status?"}],
                              run_tool=execute, client=client)

    result = asyncio.run(run())
    assert executions == ["service_status"]
    assert "private" not in str(result) and "result_value" not in str(result)


def test_proposal_and_first_page_metadata_survive_the_public_view():
    from avior_mediamanagement.chat import result_view

    proposal = {"proposal": {"key": "key", "label": "Titel"}, "included": False, "note": "confirm"}
    assert result_view(proposal) == proposal
    row = {"title": "Title", "mark_key": "id", "rating": 3, "play": "play", "imdb_rating": 6}
    page = result_view({"films": [row] * 19, "offset": 30, "total": 49, "total_exact": False})
    assert page["rows"] == [row] * 15
    assert page["returned"] == page["rows_of"] == 19
    assert page["offset"] == 30 and page["total_exact"] is False


def test_pool_reuses_connections_without_replaying_provider_cookies(monkeypatch):
    from avior_mediamanagement.chat import close_clients

    original = httpx.AsyncClient
    clients = []

    def handler(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, headers={"set-cookie": "session=private"},
                              json={"choices": [{"message": {"content": "ok"}}]})

    def create(**kw):
        clients.append(original(transport=httpx.MockTransport(handler), **kw))
        return clients[-1]

    monkeypatch.setattr(httpx, "AsyncClient", create)

    async def run():
        try:
            for _ in range(2):
                assert await json_content({"base_url": "https://pool", "model": "m"}, []) == "ok"
        finally:
            await close_clients()

    asyncio.run(run())
    asyncio.run(run())
    assert len(clients) == 2 and all(c.is_closed for c in clients)


def test_stream_fallback_hides_unsupported_mediathek_claims():
    events = []
    calls = []

    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload.get("stream", False))
        if payload.get("stream"):
            return httpx.Response(400, text="stream not supported")
        return httpx.Response(200, json={"choices": [{"message": {"content": "999 erfundene Treffer"}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(endpoints=[{"base_url": "http://plain", "model": "plain"}],
                              messages=[{"role": "user", "content": "Mediathek?"}],
                              run_tool=_no_tool, client=client, emit=events.append)

    result = asyncio.run(run())
    assert calls == [True, False, False]
    assert "999" not in str(events) + str(result)
    assert "".join(e["text"] for e in events if e["type"] == "delta") == result["reply"]


def test_query_disabled_at_host_blocks_even_valid_model_request():
    def handler(request):
        data = json.loads(request.content)
        assert not any(t["function"]["name"] == "query" for t in data["tools"])
        return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [
            {"function": {"name": "query", "arguments": '{"source":"timer"}'}}
        ]}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await chat(
                endpoints=[{"base_url": "http://small", "model": "small", "allow_queries": False}],
                messages=[{"role": "user", "content": "Welche Timer?"}],
                run_tool=lambda *_: pytest.fail("disabled query dispatched"), client=client,
            )

    assert asyncio.run(run())["tool_calls"] == []
