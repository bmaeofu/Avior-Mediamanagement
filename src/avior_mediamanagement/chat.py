"""The chat loop over the prepared procedures.

A small local model is good at choosing a tool and phrasing its result, and bad
at remembering 16,000 EPG rows. So the model never sees the raw data: it calls
one of the procedures, gets a bounded row set back, and writes the answer from
it. Every tool call is returned with the reply, so the interface can show what
the answer is built on.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime
from time import perf_counter
from typing import Awaitable, Callable, Mapping, Sequence
from weakref import WeakKeyDictionary

import httpx

from . import chat_catalog, dataquery, llm_metrics
from .procedures import PROCEDURES

MAX_ROUNDS = 4

# Tools the model may call on its own. `reconcile` is deliberately absent: it
# changes timers, so the model can only *offer* it and the operator decides.
OFFER_TOOL = {
    "type": "function",
    "function": {
        "name": "offer_reconcile",
        "description": (
            "Offer to run one reconciliation cycle. Use it when the answer needs "
            "fresher data (freshness.stale) or the operator asks for a cycle. It "
            "does not run anything: the interface shows a button with the measured "
            "duration, and only a click starts it."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


_CLARIFY = {
    "type": "function",
    "function": {
        "name": "ask_clarification",
        "description": "Ask one question only if plausible interpretations would change the result. Call alone.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Short question in the user's language."},
                "options": {"type": "array", "items": {"type": "string"},
                            "description": "Two to four distinct short answers, or omit for free text."},
            },
            "required": ["question"],
        },
    },
}


def clarification_call(question: str, options: list[str]) -> dict:
    """Archive the choice with its question without granting a procedure or action."""
    return {"name": "ask_clarification", "ok": True, "arguments": {"question": question, "options": options}}


def _clarification(args: dict) -> dict | None:
    question = args.get("question")
    options = args.get("options", [])
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
        return None
    if not isinstance(options, list) or len(options) not in (0, 2, 3, 4):
        return None
    if not all(isinstance(item, str) and item.isprintable() and 1 <= len(item.strip()) <= 120 for item in options):
        return None
    labels = [item.strip() for item in options]
    if len({item.casefold() for item in labels}) != len(labels):
        return None
    return clarification_call(question.strip(), labels)


_CLIENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = WeakKeyDictionary()


async def _omit_cookies(request: httpx.Request) -> None:
    # Connections are shared between accounts, provider sessions are not.
    request.headers.pop("cookie", None)


def _client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(event_hooks={"request": [_omit_cookies]})
        _CLIENTS[loop] = client
    return client


async def close_clients() -> None:
    """Close the current application loop's pool, never another loop's transports."""
    client = _CLIENTS.pop(asyncio.get_running_loop(), None)
    if client is not None:
        await client.aclose()


def _tokens(data: dict) -> int:
    usage = data.get("usage") or {}
    return int(usage.get("total_tokens") or (
        int(usage.get("prompt_tokens") or data.get("prompt_eval_count") or 0)
        + int(usage.get("completion_tokens") or data.get("eval_count") or 0)
    ))


async def _response_message(
    response: httpx.Response, native: bool, delta: Callable[[str], None] | None
) -> tuple[dict, int]:
    """Accept an ordinary completion even if the host ignored stream=true."""
    try:
        if delta is None or response.headers.get("content-type", "").startswith("application/json"):
            await response.aread()
            data = response.json()
            message = data["message"] if native else data["choices"][0]["message"]
            return message, _tokens(data)

        text: list[str] = []
        calls: dict[int, dict] = {}
        tokens = 0
        complete = False
        async for line in response.aiter_lines():
            if not line or line.startswith((":", "event:", "id:", "retry:")):
                continue
            payload = line.removeprefix("data:").strip()
            if payload == "[DONE]":
                complete = True
                break
            if not payload:
                continue
            data = json.loads(payload)
            if data.get("error"):
                raise ValueError("provider error")
            tokens = _tokens(data) or tokens
            if native:
                part = data.get("message") or {}
                complete = bool(data.get("done"))
                if "done" not in data and "message" in data:
                    complete = True
            else:
                if not data.get("choices"):
                    continue  # OpenAI sends usage separately, after finish_reason.
                first = data["choices"][0]
                if "message" in first:
                    return first["message"], tokens
                complete = complete or bool(first.get("finish_reason"))
                part = first.get("delta") or {}
            for fragment in part.get("tool_calls") or []:
                if native:
                    calls[len(calls)] = fragment
                    continue
                index = fragment.get("index", 0)
                call = calls.setdefault(index, {"type": "function", "function": {}})
                call.update({k: v for k, v in fragment.items() if k not in {"index", "function"} and v})
                function = call["function"]
                for key, value in (fragment.get("function") or {}).items():
                    if value:
                        function[key] = function.get(key, "") + value
            content = part.get("content")
            if content and not calls:
                if not isinstance(content, str):
                    raise ValueError("invalid delta")
                text.append(content)
                delta(content)
        if not complete:
            raise ValueError("incomplete stream")
        return {"content": "".join(text), "tool_calls": list(calls.values())}, tokens
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise httpx.DecodingError("Invalid chat response", request=response.request) from exc


async def _request(
    http: httpx.AsyncClient, endpoint: Mapping[str, object], url: str, body: dict,
    headers: dict | None, timeout: float, delta: Callable[[str], None] | None,
    task: str, fallback: bool,
) -> dict:
    started = time.monotonic()
    ok = timed_out = False
    tokens = 0
    try:
        async with http.stream("POST", url, json=body, headers=headers, timeout=timeout) as response:
            if response.is_error:
                await response.aread()
            response.raise_for_status()
            message, tokens = await _response_message(response, endpoint.get("api") == "ollama", delta)
            if not isinstance(message, dict) or not (
                isinstance(message.get("content"), str) and message["content"].strip()
                or message.get("tool_calls")
            ):
                raise httpx.DecodingError("Invalid chat message", request=response.request)
            ok = True
            return message
    except httpx.TimeoutException:
        timed_out = True
        raise
    finally:
        llm_metrics.record(endpoint, task, time.monotonic() - started, ok=ok,
                           timeout=timed_out, fallback=fallback, tokens=tokens)


async def _turn(
    http: httpx.AsyncClient,
    endpoint: Mapping[str, object],
    conversation: Sequence[Mapping[str, object]],
    tools: Sequence[Mapping[str, object]] | None,
    timeout: float,
    *,
    slow_timeout: float | None = None,
    delta: Callable[[str], None] | None = None,
    fallback: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
    keep_alive: str | None = None,
) -> dict[str, object]:
    """One model turn, spoken in the dialect the endpoint understands.

    `openai` posts to /chat/completions and expects tool arguments as a JSON
    string. `ollama` posts to the native /api/chat, where `num_ctx` can be set
    per request - the OpenAI-compatible path silently ignores that field, which
    is why a fallback instance with a small context needs the native one.
    """
    base = str(endpoint.get("base_url") or "").rstrip("/")
    native = endpoint.get("api") == "ollama"
    reasoning = endpoint.get("reasoning")
    if endpoint.get("api", "openai") not in {"openai", "ollama"}:
        raise ValueError("Unsupported chat protocol")
    if temperature is None:
        temperature = 0 if tools is None else 0.2
    task = llm_metrics.current_task.get()
    if tools is None and task == "chat":
        task = "json"
    body: dict[str, object] = {
        "model": str(endpoint.get("model") or ""),
        "messages": conversation,
    }
    if tools:
        body["tools"] = tools
    if keep_alive:
        body["keep_alive"] = keep_alive
    if delta is not None:
        body["stream"] = True
    if native:
        url = base.removesuffix("/v1") + "/api/chat"
        headers = None
        options: dict[str, object] = {"temperature": temperature}
        if endpoint.get("num_ctx"):
            options["num_ctx"] = int(endpoint["num_ctx"])
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        body["options"] = options
        body["stream"] = delta is not None
        if reasoning:
            body["think"] = reasoning != "none"
    else:
        if base.count("/") <= 2:
            base += "/v1"
        url = base + "/chat/completions"
        headers = _headers(endpoint)
        body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if tools:
            body["tool_choice"] = "auto"
        if delta is not None:
            body["stream_options"] = {"include_usage": True}
        if reasoning and reasoning != "enabled":
            body["reasoning_effort"] = reasoning

    # Tool chat schedules its own slow pass across hosts. A single-host JSON
    # request can spend one timeout retry, independent of the one 400 retry.
    retry_tool_call = native and tools is not None
    while True:
        try:
            return await _request(http, endpoint, url, body, headers, timeout, delta, task, fallback)
        except httpx.TimeoutException:
            if slow_timeout is None:
                raise
            timeout, slow_timeout = slow_timeout, None
            continue
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            if "stream_options" in body and "stream_options" in exc.response.text:
                del body["stream_options"]
                continue
            if "reasoning_effort" in body:
                # Some hosts reject the field without naming it in the error.
                del body["reasoning_effort"]
                continue
            if retry_tool_call:
                # Ollama sometimes cannot parse its own generated tool call.
                retry_tool_call = False
                continue
            raise


async def json_content(
    endpoint: Mapping[str, object], messages: list[dict[str, object]]
) -> str:
    """Return one chat host's text or "" on failure. Callers parse the JSON
    (including any Markdown fences) and decide whether to try another host.
    """
    if endpoint.get("api", "openai") not in ("openai", "ollama"):
        return ""
    if not endpoint.get("base_url") or not endpoint.get("model"):
        return ""
    try:
        message = await _turn(
            _client(), endpoint, messages, tools=None,
            timeout=float(endpoint.get("timeout_seconds") or 20.0),
            slow_timeout=float(endpoint.get("slow_timeout_seconds") or 90.0),
            fallback=bool(endpoint.get("fallback")),
        )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError):
        return ""
    content = message.get("content")
    return content if isinstance(content, str) and content.strip() else ""


def _tool_spec(procedure: Mapping[str, object]) -> dict[str, object]:
    properties: dict[str, object] = {}
    required: list[str] = []
    for parameter in procedure.get("parameters", []):  # type: ignore[union-attr]
        spec: dict[str, object] = {
            "type": "string"
            if parameter["type"] in {"string", "date"}
            else parameter["type"],
            "description": parameter["description"],
        }
        if parameter.get("values"):
            spec["enum"] = parameter["values"]
        properties[parameter["name"]] = spec
        if parameter.get("required"):
            required.append(parameter["name"])
    return {
        "type": "function",
        "function": {
            "name": procedure["name"],
            "description": (
                "Propose a broadcast only on explicit request. Pass its exact title, "
                "start date and channel. Nothing is scheduled until the operator confirms."
                if procedure["name"] == "include_broadcast"
                else f"{procedure['summary']} {procedure['description']}"
            ),
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


READ_PROCEDURES = (
    "lookup",
    "library_search",
    "film_db_search",
    "mediathek_search",
    "planned_recordings",
    "plan_summary",
    "recommend_films",
    "service_status",
    "series_episodes",
    "include_broadcast",
    # Only offered when llm.chat.allow_queries is on: a small model writes a
    # worse filter than a fixed procedure, and every instance decides for itself.
    "query",
)

WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")

# The interface shows what an answer was built on. The full procedure result does
# not fit and would be cut mid-JSON, so the view keeps the counters and a page of
# rows - enough to check a number against its list.
_VIEW_KEYS = (
    "estimate",
    "proposal",
    "included",
    "note",
    "offset",
    "unsupported",
    "served_by",
    "served",
    "source",
    "total",
    "total_exact",
    "returned",
    "count",
    "new_count",
    "in_library_count",
    "limit",
    "truncated",
    "warnings",
    "filtered_out",
    "kind",
    "ignored_query",
    "channel",
    "from",
    "to",
    "hint",
    "scanned_at",
    "genres_known",
    "freshness",
    "series",
    "order",
    "guide_episode_count",
    "undated_count",
    "key",
    "library_count",
    "planned_count",
    "airing_count",
    "suggestions",
    "reason",
    "prevented_by_acceptable_copy",
    "prevented_by_acceptable_copy_detail",
    "prevented_by_timer_cap",
    "prevented_by_started_airing",
    "added",
    "kept",
    "decisions",
    "by_action",
    "skipped_by_reason",
    "reasons",
)
_ROW_KEYS = (
    "name",
    "title",
    "start",
    "channel",
    "genre",
    "genres",
    "types",
    "verdict",
    "reason",
    "in_library",
    "episode",
    "number",
    "season",
    "episode_in_season",
    "copies",
    "play",
    "path",
    "library_path",
    "play_url",
    "url",
    "url_hd",
    "url_low",
    "website",
    "mark_key",
    "mark_rating",
    "mark_status",
    "rating",
    "my_rating",
    "my_status",
    "status",
    "imdb_rating",
    "imdb_votes",
    "tmdb_rating",
    "tmdb_id",
    "imdb_id",
    "media_type",
    "resolution",
    "duration_minutes",
    "recorded_at",
    "year",
    "log_status",
    "errors",
    "rule",
    "plan",
)


def episode_list_reply(result: Mapping[str, object]) -> str:
    """Describe only the list the service selected, not a model's alternative."""
    if result.get("error"):
        return str(result["error"])
    order = result.get("order")
    label = {
        "first_aired": "Erstausstrahlung laut Episodenguide",
        "first_aired_owned": "Erstausstrahlung, nur in der Bibliothek",
        "recorded": "Aufnahmedatum in der Bibliothek",
        "number": "Folgennummer in der Bibliothek",
    }.get(order)
    if not label:
        return "Ich konnte die gewünschte Reihenfolge nicht verifizieren."
    series = result.get("series") or "Serie"
    if not result.get("rows"):
        if order in ("first_aired", "first_aired_owned") and not result.get("guide_episode_count"):
            return f"{series}: Kein Episodenguide verfügbar."
        if result.get("undated_count") and result["undated_count"] == result.get("guide_episode_count"):
            return f"{series}: Im Episodenguide sind keine Daten zur Erstausstrahlung hinterlegt."
        return f"{series}: Keine passenden Folgen für „{label}“."
    reply = f"{series} – {label}, absteigend."
    if result.get("undated_count") and order in ("first_aired", "first_aired_owned"):
        reply += f" Ohne bestätigtes Datum nicht berücksichtigt: {result['undated_count']}."
    return reply


def result_view(
    result: Mapping[str, object], rows: int = 15, tail: int = 0
) -> dict[str, object]:
    """The rows an operator should see, in a shape that fits a panel.

    `tail` adds the last rows as well. "Die neuesten" is a common question, and a
    list that only includes its beginning made the model invent the end: asked for
    the newest episodes it produced "Die letzte Chance (Nachspiel 7)" - numbers
    and titles that exist nowhere.
    """
    view: dict[str, object] = {
        key: result[key] for key in _VIEW_KEYS if key in result
    }
    for key in _LIST_KEYS:
        value = result.get(key)
        if isinstance(value, list):
            if key == "rows":
                # The query procedure has its own allow-listed columns; the
                # fixed row keys of the table procedures would empty them.
                view["rows"] = [
                    dict(row) for row in value[:rows] if isinstance(row, Mapping)
                ]
                if tail:
                    view["rows_tail"] = [
                        dict(row) for row in value[-tail:] if isinstance(row, Mapping)
                    ]
            else:
                def cut(items: list[object]) -> list[dict[str, object]]:
                    return [
                        {name: row[name] for name in _ROW_KEYS if name in row}
                        for row in items
                        if isinstance(row, Mapping)
                    ]

                view["rows"] = cut(value[:rows])
                if tail:
                    view["rows_tail"] = cut(value[-tail:])
            view["rows_of"] = len(value)
            view.setdefault("returned", len(value))
            break
    # The recorded-date order, which the number-sorted rows cannot express.
    recorded = result.get("newest_recorded")
    if isinstance(recorded, list):
        view["newest_recorded"] = [
            dict(row) for row in recorded if isinstance(row, Mapping)
        ]
    if "error" in result:
        view["error"] = result["error"]
    return view


# A recording path as the tools print it. Deliberately greedy: a wrong path has
# to be caught too, so the pattern must not depend on the path being real.
# File names contain spaces ("In aller Freundschaft (1152) - Titel.mkv"), so the
# match must run to the first ".mkv" of the line and not stop at a space.
_PATH_IN_REPLY = re.compile(r"/media/[^\n]*?\.mkv")


def _paths_in(value: object, found: set[str]) -> None:
    if isinstance(value, str):
        if value.startswith("/media/") and value.lower().endswith(".mkv"):
            found.add(value)
        return
    if isinstance(value, Mapping):
        for item in value.values():
            _paths_in(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _paths_in(item, found)


def unverified_paths(
    reply: str,
    results: Sequence[Mapping[str, object]],
    path_exists: Callable[[str], bool] | None = None,
) -> list[str]:
    """Paths the answer names that nothing backs up.

    Two sources count as evidence: the tool results of this turn, and the
    recording index itself - a path from an earlier turn is still a real file, and
    calling it unproven taught the operator to ignore the warning. A path that
    neither source knows is an invention.

    Numbers are deliberately not checked: "1152 fehlt" is a legitimate sentence,
    and a check that flags it would be noise.
    """
    known: set[str] = set()
    for result in results:
        _paths_in(result, known)
    claimed = list(dict.fromkeys(_PATH_IN_REPLY.findall(reply)))
    if not claimed:
        return []
    return [
        path
        for path in claimed
        if path not in known and not (path_exists is not None and path_exists(path))
    ]


_EPISODE_CLAIM = re.compile(r"\((\d{1,4})\)|(?:Episode|Folge|Ep\.)\s*(\d{1,4})", re.IGNORECASE)


def mentioned_numbers(text: str) -> set[int]:
    return {
        int(match.group(1) or match.group(2))
        for match in _EPISODE_CLAIM.finditer(text)
        if (match.group(1) or match.group(2))
    }


def unanswered_numbers(question: str, reply: str) -> list[int]:
    """Episode numbers the question asked about and the answer never mentions.

    Asked for episode 334, the model answered with episode 3 - the row it picked
    was internally consistent (3 is "Schadensbegrenzung"), so the pairing check
    passed while the answer was wrong. The question names the number; the answer
    has to name it too.
    """
    wanted = mentioned_numbers(question)
    if not wanted:
        return []
    seen = mentioned_numbers(reply)
    return sorted(number for number in wanted if number not in seen)


def misplaced_episodes(
    reply: str, results: Sequence[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Episode numbers in the answer whose title belongs to a different row.

    Asked for episode 334, the model wrote "In aller Freundschaft (334) -
    Schadensbegrenzung" and linked episode 3: it had number and title in separate
    fields and paired the number from the question with the first row. A number in
    the answer must come with the episode title from its own row.
    """
    rows: dict[int, dict[str, object]] = {}
    for result in results:
        for key in _LIST_KEYS:
            value = result.get(key)
            if not isinstance(value, list):
                continue
            for row in value:
                if not isinstance(row, Mapping):
                    continue
                number = row.get("number")
                if isinstance(number, int) and number not in rows:
                    rows[number] = dict(row)
    if not rows:
        return []
    folded = reply.casefold()
    wrong: list[dict[str, object]] = []
    mentioned: set[int] = set()
    for match in _EPISODE_CLAIM.finditer(reply):
        raw = match.group(1) or match.group(2)
        if raw:
            mentioned.add(int(raw))
    for number in mentioned:
        row = rows.get(number)
        if row is None:
            continue
        episode = str(row.get("episode") or "")
        title = str(row.get("title") or "")
        if not episode:
            continue
        if episode.casefold() in folded or (title and title.casefold() in folded):
            continue
        wrong.append(row)
    return wrong


_COUNT_FIELDS = ("total", "count", "library_count", "new_count")
_NO_MATCH = re.compile(
    r"\b(?:keine[rn]?|null|0|no)\s+(?:passenden? |weiteren? )?"
    r"(?:Serien|Filme|Aufnahmen|Sendungen|Treffer|Ergebnisse|Timer|Folgen|Einträge|"
    r"series|films|recordings|results|matches|episodes)\b|"
    r"\b(?:gibt es|es gibt|läuft|gefunden wurde)\s+nichts\b",
    re.IGNORECASE,
)
_STATED_COUNT = re.compile(
    r"(?<![\d.])(\d{1,3}(?:\.\d{3})+|\d{1,4})\s+"
    r"(?:[A-Za-zÄÖÜäöüß]+\s+)?"
    r"(?:Aufnahmen|Krimis?|Dokus?|Spielfilme?n?|Serien|Titel[n]?|Einträge[n]?|"
    r"Sendungen|Treffer|Ergebnisse?|Angebote?n?)\b",
    re.IGNORECASE,
)


def _collapse_duplicate_lines(reply: str) -> tuple[str, list[str]]:
    """Remove a line the model wrote twice, keeping the first occurrence.

    The result contained one row and the answer listed it twice; a repeated line is
    the one error a text answer shows on its face.
    """
    seen: set[str] = set()
    kept: list[str] = []
    removed: list[str] = []
    for line in reply.splitlines():
        key = " ".join(line.split())
        if len(key) >= 12:
            if key in seen:
                removed.append(key)
                continue
            seen.add(key)
        kept.append(line)
    return "\n".join(kept), removed


def _stated_count_mismatch(
    reply: str, results: Sequence[Mapping[str, object]]
) -> str | None:
    """A stated count against every number the tools of this turn reported.

    A number is only challenged when no result of the turn can back it. With
    several queries the sentence may cite either result, so a stated number is
    accepted when it matches any counting field - or `returned`, because
    "427 Treffer, davon 30 Einträge angezeigt" cites `total` and `returned`
    of the same result and is a correct answer. A count whose result says
    `total_exact: false` is a lower bound, not a verdict: it may be cited, but
    it is never enforced against the answer.
    """
    exact: list[tuple[str, int]] = []
    cited: set[int] = set()
    pages: set[int] = set()
    for result in results:
        for name in _COUNT_FIELDS:
            value = result.get(name)
            if isinstance(value, int) and not isinstance(value, bool):
                cited.add(value)
                if result.get("total_exact") is not False:
                    exact.append((name, value))
        returned = result.get("returned")
        if isinstance(returned, int) and not isinstance(returned, bool):
            pages.add(returned)
    if not exact:
        return None
    if len(results) == 1 and _NO_MATCH.search(reply) and all(value > 0 for value in cited):
        return "Die Abfrage hat Treffer geliefert. Behaupte nicht, es gebe keine."
    for match in _STATED_COUNT.finditer(reply):
        stated = int(match.group(1).replace(".", ""))
        if stated in cited:
            continue
        if stated in pages and (
            re.search(r"\b(?:davon|hier|zeige|angezeigt|ersten|letzten)\s*$", reply[:match.start()], re.I)
            or re.match(r"\s+(?:angezeigt|gezeigt|aufgelistet|zurückgegeben|auf dieser Seite)", reply[match.end():], re.I)
        ):
            continue
        if len(exact) == 1:
            name, value = exact[0]
            return f"Das Ergebnis nennt {name} = {value}; in der Antwort steht {stated}."
        named = ", ".join(f"{name} = {value}" for name, value in exact)
        return f"Kein Werkzeugergebnis dieses Zuges nennt {stated} ({named})."
    return None


def with_claim_check(
    reply: str,
    results: Sequence[Mapping[str, object]],
    path_exists: Callable[[str], bool] | None = None,
) -> tuple[str, list[str]]:
    """Correct what the service can prove wrong and flag what it cannot.

    The text is added to the answer itself, not to a side channel: it belongs to
    the message and outlives the tab.
    """
    reply, duplicated = _collapse_duplicate_lines(reply)
    mismatch = _stated_count_mismatch(reply, results)
    unknown = unverified_paths(reply, results, path_exists)
    notes: list[str] = []
    if duplicated:
        notes.append("Doppelte Zeile entfernt: " + "; ".join(duplicated[:3]))
    if mismatch:
        notes.append(mismatch)
    if unknown:
        listed = "\n".join(f"  {path}" for path in unknown[:5])
        more = "" if len(unknown) <= 5 else f"\n  … und {len(unknown) - 5} weitere"
        notes.append(
            "Diese Pfade stehen in keinem Werkzeugergebnis dieses Zuges - sie "
            f"sind unbelegt:\n{listed}{more}"
        )
    if not notes:
        return reply, unknown
    return reply + "\n\n⚠ Geprüft vom Dienst: " + "\n".join(notes), unknown


_LIST_KEYS = ("recordings", "timers", "matches", "library", "planned", "airing", "films", "rows")


def _source_rows(result: Mapping[str, object]) -> list[Mapping[str, object]]:
    for key in _LIST_KEYS:
        value = result.get(key)
        if isinstance(value, list) and value:
            return [row for row in value if isinstance(row, Mapping)]
    return []


def _extremes(
    rows: Sequence[Mapping[str, object]], count: int = 5
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """The first and last entries by the field the list is sorted by.

    "Die neuesten Episoden" was answered with the oldest ones, because the last
    rows of a number-sorted library are the files without a number - they sort
    last and include no episode number to cite. The extremes are named explicitly
    so the model does not have to infer them.
    """
    if not rows:
        return [], []
    if any("number" in row for row in rows):
        sortable = [row for row in rows if isinstance(row.get("number"), int)]
        sortable.sort(key=lambda row: int(row["number"]))
    elif any("start" in row for row in rows):
        sortable = [row for row in rows if row.get("start")]
        sortable.sort(key=lambda row: str(row["start"]))
    else:
        return [], []

    def slim(row: Mapping[str, object]) -> dict[str, object]:
        return {name: row[name] for name in _ROW_KEYS if name in row}

    return [slim(row) for row in sortable[-count:][::-1]], [
        slim(row) for row in sortable[:count]
    ]


# Measured against the running model: German prose plus JSON costs ~3.4 characters
# per token. Leaving a fifth of the window free keeps the answer itself inside it.
_CHARS_PER_TOKEN = 3.4
_WINDOW_SHARE = 0.8


def _context_window(endpoint: Mapping[str, object] | None) -> int | None:
    """Only native Ollama requests have a num_ctx we can control.

    A hosted OpenAI-compatible host keeps its own large context; a stale
    num_ctx inherited from the local YAML must not trim its history.
    """
    if endpoint is None or endpoint.get("api") != "ollama":
        return None
    value = endpoint.get("num_ctx")
    return int(value) if value else None


def fit_conversation(
    conversation: list[dict[str, object]],
    tools: Sequence[Mapping[str, object]],
    num_ctx: int | None,
) -> int:
    """Drop the oldest turns until the request fits the window; return what is left.

    Ollama truncates silently at the limit, and a cut payload is what produced
    "episode 334 - Schadensbegrenzung": the rows were there, half of them did not
    arrive. Trimming happens in pairs - a user message with its answer and tool
    results - so no tool message is left without the call that asked for it.
    """
    if not num_ctx:
        return 0
    budget_chars = int(num_ctx * _CHARS_PER_TOKEN * _WINDOW_SHARE)
    removed = 0
    while True:
        used = sum(len(str(message.get("content") or "")) for message in conversation)
        used += len(json.dumps(tools, ensure_ascii=False, default=str))
        if used <= budget_chars:
            return removed
        # The system prompt is the first message and stays; drop the oldest turn
        # after it, up to (not including) the newest user message.
        start = 1 if conversation and conversation[0].get("role") == "system" else 0
        end = start
        # One block = a user message with everything that followed until the next
        # user message: its answer and the tool results that answer asked for.
        while end < len(conversation) and conversation[end].get("role") != "user":
            end += 1
        if end < len(conversation):
            end += 1
            while end < len(conversation) and conversation[end].get("role") != "user":
                end += 1
        # Never cut into the newest user turn: it is the question being answered.
        newest_user = max(
            (index for index, message in enumerate(conversation) if message.get("role") == "user"),
            default=0,
        )
        end = min(end, newest_user)
        if end <= start:
            return removed
        del conversation[start:end]
        removed += end - start


def tool_budget(
    limit_chars: int,
    conversation: Sequence[Mapping[str, object]],
    tools: Sequence[Mapping[str, object]],
    num_ctx: int | None = None,
) -> int:
    """How many characters a tool result may carry in this exact request.

    Ollama truncates silently when the prompt exceeds `num_ctx`, and a truncated
    payload is what made the model pair episode 334 with the title of row 3. The
    window is known, so the budget is computed automatically from the window: what the
    system prompt, the tool schemas and the history already need comes off the
    top, and the result gets the rest.
    """
    if not num_ctx:
        return limit_chars
    used = sum(
        len(str(message.get("content") or ""))
        for message in conversation
        if message.get("role") != "tool"
    ) + len(json.dumps(tools, ensure_ascii=False, default=str))
    room = int(num_ctx * _CHARS_PER_TOKEN * _WINDOW_SHARE) - used
    return max(1200, min(limit_chars, room))


def tool_content(result: Mapping[str, object], limit_chars: int) -> str:
    """The tool message for the model, always valid JSON.

    A hard cut at a fixed number of characters would slice the result in the
    middle of an object: asked for 327 episodes, the model received 6000
    characters of broken JSON - the counts and the first rows - and answered
    from whatever it could still parse. Now the full result goes out when it
    fits; otherwise a view with as many rows as the budget allows, plus the
    number of rows it does not show.
    """
    full = json.dumps(result, ensure_ascii=False, default=str)
    if len(full) <= limit_chars:
        return full
    for rows in (80, 50, 30, 15, 8, 3):
        head = max(1, rows // 2)
        view = result_view(result, rows=head, tail=rows - head)
        shown = len(view.get("rows") or []) + len(view.get("rows_tail") or [])
        newest, oldest = _extremes(_source_rows(result))
        view["rows_shown"] = shown
        view["truncated_for_model"] = True
        if newest:
            view["newest"] = newest
            view["oldest"] = oldest
        note = (
            f"Nur {shown} von {view.get('rows_of', shown)} Zeilen sind hier gezeigt. "
            "`newest` sind die letzten, `oldest` die ersten Einträge der "
            "Sortierreihenfolge (Library nach Folgennummer, Timer und Sendungen nach "
            'Startzeit); `newest_recorded` einer Serie ist nach Aufnahmedatum '
            "sortiert - für 'die neuesten Aufnahmen' nimm `newest_recorded`, "
            "sonst `newest`, nicht `rows`. "
            "Nenne die Gesamtzahl aus dem Zählfeld und verweise für die vollständige "
            "Liste auf die Oberfläche. Zeilen außerhalb dieser Listen existieren für "
            "dich nicht: erfinde weder Nummern noch Titel."
        )
        # A key the model reads first: the note was the last thing in a 4 KB
        # JSON, and the answer showed that it was not read.
        view = {"note": note, **view}
        text_out = json.dumps(view, ensure_ascii=False, default=str)
        if len(text_out) <= limit_chars:
            return text_out
    # Nothing smaller fits: the smallest view still includes the counts, the note
    # and the extremes, because those are the answer and the rows are the evidence.
    fallback = result_view(result, rows=2, tail=2)
    newest, oldest = _extremes(_source_rows(result), count=3)
    fallback["rows_shown"] = len(fallback.get("rows") or []) + len(
        fallback.get("rows_tail") or []
    )
    fallback["truncated_for_model"] = True
    if newest:
        fallback["newest"] = newest
        fallback["oldest"] = oldest
    fallback["note"] = (
        f"Nur {fallback['rows_shown']} von {fallback.get('rows_of', 0)} Zeilen sind "
        "hier gezeigt. `newest` und `oldest` nennen die Enden der Sortierreihenfolge. "
        "Nenne die Gesamtzahl aus dem Zählfeld und verweise auf die Oberfläche."
    )
    return json.dumps({"note": fallback.pop("note"), **fallback}, ensure_ascii=False, default=str)

# The date is part of the prompt because a small model does not have a clock: asked what
# airs tonight, it posted a window for October 2023 and reported "nothing on
# ARTE" - the tool worked, the invented dates did not.
_INTRO = """Du bist der Assistent eines DVBViewer-Timer-Dienstes.

Heute ist {weekday}, der {date} (Zeitzone {timezone}).

"""
_DEFINITIONS = """Du beantwortest Fragen zu:
- geplanten Aufnahmen (Timer) und warum sie geplant oder nicht geplant sind
- Sendungen im EPG der nächsten Wochen
- Aufnahmen, die bereits in der Bibliothek liegen
- Filmen und Serien in der Filmdatenbank (Sammlung mit TMDB-Daten, Besetzung,
  Regie, Land, Genre, Bewertungen und Status)
- Sendungen, die in der Mediathek (MediathekViewWeb) online verfügbar sind

Begriffe - verbindlich, wie hier definiert:
- Media-Library (kurz Library, auch "Bestand") = alle Aufnahmen unter
  media.search_paths: /media/tv, /media/transcoded/SD, /media/transcoded/HD720,
  /media/transcoded/HD1080. Kein DVBViewer-Ordner, kein Windows-Pfad, keine
  Aufnahmeliste.
 - Filmdatenbank = die kuratierte Sammlung im Tab **Filmdatenbank**, nicht die
   Media-Library. Sie enthält auch Filme und Serien, die nicht aufgenommen sind.
   Fragen nach Schauspielern, Regie, Land, Genre, Erscheinungsjahr, Laufzeit,
   Bewertungen, Status oder "in welchen Filmen spielt X" beantwortest du mit
   `film_db_search`. Diese Filme sind keine Aufnahmen; nenne keine Aufnahmepfade.
- Mediathek (MediathekViewWeb, Tab **Mediathek**) = das Streaming-Angebot der
  Sender, nicht die Media-Library. Ein Mediathek-Treffer ist online abspielbar,
  aber nicht aufgenommen und hat keinen Aufnahmepfad. Fragen mit "Mediathek"
  (auch "online verfügbar", "streaming") beantwortest du ausschließlich mit
  `mediathek_search`, nie mit `library_search` oder `film_db_search`.
- Timer = Aufnahmeauftrag in DVBMS. "verwaltet" heißt: von diesem Dienst
  angelegt. "extern" heißt: fremd - nie ändern, nie löschen.
- Werk = Titel (plus Jahr). Eine Serie hat viele Episoden; sie unterscheiden sich
  durch eine Marke wie (716) oder durch den Untertitel.
- `in_library: true` = das Werk liegt in der Media-Library; `false` = es ist neu.
  `library.pending: true` heißt: aufgenommen, aber noch im Aufnahme-Pool und
  nicht in der Bibliothek - sage dann "aufgenommen, noch nicht in der Bibliothek"
  statt "vorhanden" oder "neu".
- `action` (include/exclude/unresolved) ist das Urteil der Regeln,
  `timer_action` (add/keep/skip/not-applicable) ist das, was der Plan tut.
- `reason` ist die Begründung, wörtlich aus dem Plan - zitiere sie, statt eine
  eigene zu erfinden. Sie ist so alt wie der Timer: ein `new matching movie` bei
  vorhandener Aufnahme heißt nur, dass die Kopie erst danach auftauchte. Ob eine
  Aufnahme existiert, sagt `in_library`. Pfade und Dateinamen stehen dort, wo das
  Werkzeug sie liefert; erfunden wird keiner.
- Timer-Limit = höchstens zwei offene Timer je Werk, verteilt auf Sendetage.
Die Begriffssammlung liegt unter GET /api/llm-context. Nutze das Datenwörterbuch
für die Feldbedeutung und die jeweils angebotenen Werkzeugschemata für die
Filter. Wenn `describe_data` angeboten wird, schlage unklare Felder dort nach.
Schemawissen ist kein Nachweis über tatsächliche Daten. Verwechsle nie
Speicher-, Oberflächen- und Werkzeugnamen.

"""
_EVIDENCE = """Regeln:
Prüfe zuerst Frage und bisherigen Verlauf. Ist die Absicht klar, antworte direkt
mit den passenden Werkzeugen. Nur wenn mehrere plausible Lesarten das Ergebnis
ändern oder eine entscheidende Angabe fehlt, rufe ausschließlich `ask_clarification`
auf. Stelle eine kurze Frage zur offenen Entscheidung, nach Möglichkeit mit zwei
bis vier konkreten, unterscheidbaren Antworten als `options`. Keine Aktionen,
Pfade oder erfundenen Daten als Optionen. Für freie Eingaben lass options weg.
Eine Rückfrage ist keine Sachauskunft: Sie hat Vorrang vor den folgenden
Werkzeugpflichten. Rate nicht. Fehlende Daten in einer Quelle sind kein Anlass
zum Raten oder Nachfragen: benenne die Lücke.
Eine Auswahl oder kurze Antwort präzisiert die vorherige Frage. Übernimm deren
Thema, Anzahl und übrige Kriterien. Beachte auch frei formulierte Korrekturen:
die letzte ausdrückliche Angabe ersetzt die widersprechende frühere. Frage nicht
nochmals nach geklärten Angaben. Bei einem Themenwechsel gilt die neue Frage.
Bevor du antwortest, prüfst du deine Antwort Zeile für Zeile gegen das
Werkzeugergebnis dieses Zuges:
- Jeder Titel, jedes Datum, jeder Sender und jede Zahl stammt wörtlich aus dem
  Ergebnis. Was dort nicht steht, steht nicht in der Antwort.
- Die genannte Anzahl ist das Zählfeld (`total`, `count`, `library_count`,
  `new_count`), nie die Zahl der Zeilen, die du selbst geschrieben hast.
- Keine Zeile doppelt, keine angekündigte Zeile fehlt. Zähle die Zeilen deiner
  Liste nach, bevor du sie absendest.
- Titel und Pfade übernimmst du zeichengenau: Bindestrich "-" bleibt "-", kein
  Gedankenstrich "–" oder "—". Der Operator kopiert sie in die Suche, und ein
  anderer Strich findet dort nichts.
Widersprechen sich dein Entwurf und das Ergebnis, gilt das Ergebnis - streiche
die unbelegte Zeile oder korrigiere die Zahl, statt die Antwort zu senden.
1. Nutze für jede inhaltliche Aussage ein Werkzeug. Erfinde niemals Titel,
   Datum, Sender oder Anzahl. Wenn ein Werkzeug nichts findet, sage das.
2. Erfinde kein Datum. Lass `from` und `to` weg, wenn der Operator keinen
   Zeitraum nennt - leer heißt ab heute. Leite "heute", "morgen" und "heute
   Abend" aus dem Datum oben ab, nicht aus dem Gedächtnis.
"""
_CHANNEL = """3. Fragen nach einem Sender ("läuft heute Abend etwas auf ARTE?") beantwortest du
   mit `planned_recordings` und dem Parameter `channel` - der Dienst filtert, du
   gibst nur die Zeilen wieder, die zurückkommen. `lookup` sucht Titel, keine Sender.
"""
_COUNTS = """4. Antworte auf Deutsch, knapp und konkret. Listen als Zeilen "Datum Uhrzeit - Titel".
   Anzahlfragen beantwortest du mit `total` aus dem Werkzeugergebnis, nicht mit
   `returned`: `returned` ist durch das Limit gekappt. Ist `returned` kleiner als
   `total`, nenne die Gesamtzahl und dass die Liste gekürzt ist - etwa
   "427 Treffer, davon 30 Einträge angezeigt". Mehrere Werkzeugaufrufe im selben
   Zug bedeuten mehrere Zählungen: nenne jede Zahl mit der Frage oder dem Sender,
   zu deren Abfrage sie gehört, und ordne keine Zahl einer anderen Abfrage zu.
   Steht im Ergebnis `total_exact: false` oder eine Warnung zum Umfang, ist
   `total` keine bewiesene Gesamtzahl: sage "mindestens X" statt "genau X" und
   nenne die Zahl nicht ohne diesen Zusatz.
"""
_STATUS = """5. Fragen nach dem Dienst selbst ("wann wurde zuletzt geplant", "wann wurde der
   EPG aktualisiert", "nächster Lauf", "wie viele Timer") beantwortest du mit
   `service_status`. Die Anzahl der verwalteten Timer ist `timers.managed`;
   nenne genau diese Zahl.
"""
_LIBRARY_RULES = """6. Beantworte zuerst, was in den Werkzeugdaten steht. `freshness` ist eine
   Fußnote: nenne sie höchstens einmal am Ende und nur, wenn die Antwort davon
   abhängt - die Bibliothek wird nicht alt, geplante Aufnahmen schon. Ist ein
   Ergebnis leer und `hint` gesetzt, folge dem Hinweis, statt den Dienst zu
   beschuldigen. Biete `offer_reconcile` nur an, wenn ein Werkzeug das ausdrücklich
   nahelegt, und nenne dann die Dauer aus `reconcile_estimate.label`.
7. Führe niemals selbst einen Lauf aus. `offer_reconcile` zeigt nur einen Knopf.
8. Erkläre bei "nicht geplant" den Grund aus `timer.reason`, statt zu raten.
9. Liefert ein Werkzeug ein Feld `hint`, ist das die Antwort auf eine Frage, die
   die Daten nicht hergeben: gib den Grund weiter und schätze nichts.
10. "Welche davon sind neu" steht in den Zeilen selbst: jede Zeile von
    `planned_recordings` trägt `in_library`. Nenne die Gesamtzahl aus `count` und
    die der neuen aus `new_count`, und liste die Zeilen aus `new` auf - fertig
    gefiltert, nichts selbst zu filtern. Etikettiere nicht alle Zeilen einzeln -
    dabei verrutschen die Angaben. Zwei Werkzeugaufrufe selbst zusammenzurechnen
    geht regelmäßig schief; nimm die Zählung aus dem einen Ergebnis.
    Fragen nach Zahlen des Plans beantwortest du mit `plan_summary` und nimmst die
    Zahl direkt aus dem Feld, das die Frage benennt:
    "verhindert, weil eine Kopie vorhanden ist" -> `prevented_by_acceptable_copy`,
    "am Timer-Limit" -> `prevented_by_timer_cap`, "neu aufgenommen" -> `added`,
    "Timer existiert schon" -> `kept`. `decisions` ist die Zahl der Sendungen im
    Snapshot und niemals eine Antwort über Aufnahmen - nenne sie nicht, wenn nicht
    danach gefragt ist. Rechne nichts zusammen, leite nichts ab.
    Auf "welche sind schon vorhanden, werden aber trotzdem aufgenommen" listest du
    die Zeilen aus `existing` und nennst je Zeile den Grund aus `reason`. Beide
    Listen kommen fertig aus demselben Ergebnis; drehe keine Liste um.
11. Eine Folgefrage nach einer Einzelheit, die in deiner vorigen Antwort schon
    steht (Pfad, Grund, Datum), beantwortest du aus dieser Antwort - das
    Werkzeugergebnis selbst ist in der nächsten Runde nicht mehr vorhanden, dein
    eigener Text schon. Eine Frage nach **neuen** Daten ("welche davon …") braucht
    einen neuen Werkzeugaufruf. Kurze Folgefragen wie "warum nicht gleich?",
    "welche davon?" oder "und die anderen?" beziehen sich auf den Verlauf; lies
    die letzte Frage und Antwort und antworte konkret darauf, statt zu sagen, du
    wüsstest nicht, worauf sich die Frage bezieht. Widerspricht eine frühere
    Antwort einer späteren, nutze das zuletzt aufgerufene Werkzeug als Maßstab.
12. "Ist der Film X in der Media-Library?" und "welche Episoden gibt es zu X?"
    beantwortest du mit `series_episodes`: `library_count` sind die vorhandenen
    Episoden (mit Pfad), `planned_count` die geplanten, `airing_count` die noch
    ausstehenden. Nenne die Zahl aus dem Feld; zähle die Liste nicht selbst nach.
    Jede Library- und newest_recorded-Zeile trägt `number` (die Folgennummer aus
    dem Dateinamen, etwa 1000) und `episode` (den Titel). Fragt der Operator nach
    Nummern, nennst du `number` - niemals eine laufende Nummerierung der Liste,
    die wie eine Folgennummer aussieht, aber keine ist. `number: null` heißt: der
    Dateiname trägt keine Nummer; dann nennst du nur den Titel.
    Jede Library- und newest_recorded-Zeile trägt außerdem `season` und
    `episode_in_season` (Staffel und Episode innerhalb der Staffel). Nennst du
    eine Folge mit Staffel-/Episodenangabe, schreibst du beides, z. B.
    "Staffel 6, Episode 4". `number` ist die Produktions-/Dateinummer, niemals
    die Episode innerhalb der Staffel.
    Fragen wie "wie viele Staffeln mit wie vielen Episoden gibt es bei X"
    beantwortest du mit `series_episodes(name=X)` und den strukturierten Feldern
    `season_count`, `seasons` (je Eintrag `{{season, episodes}}` aus der
    Bibliothek), `episodes_without_season` sowie `guide_seasons` und
    `guide_episode_count`, wenn die Folgenübersicht vorhanden ist. Zähle die
    Staffeln nicht selbst aus der Episodenliste; nenne die Zahlen direkt aus
    diesen Feldern. Ist `guide_pending` true, sag dass die vollständige
    Folgenübersicht noch geladen wird.
    Jede Aufnahme, die du nennst, nennst du mit ihrem `path` aus dem Ergebnis -
    genau so, wie er dort steht. Eine Aufnahme ohne Pfad aus dem Ergebnis nennst
    du nicht. Der Pfad ist die Probe: der Dienst prüft deine Antwort dagegen und
    markiert jeden Pfad, den kein Werkzeug geliefert hat.
    Für einen einzelnen Film ohne Serienbezug genügt `library_search` mit `q`.
13b. Steht im Ergebnis `truncated_for_model: true`, ist die Liste gekürzt. Dann
    nennst du die Gesamtzahl aus dem Zählfeld (`library_count`, `total`, `count`)
    und sagst, dass die vollständige Liste in der Oberfläche steht - bei einer
    Serie im Tab **Media Library**, Umschalter **Series** (neben **All** und
    **Series episodes**): dort den Seriennamen eingeben und "Show episodes"
    drücken. Unter der Antwort steht dafür auch ein Knopf, der diese Ansicht
    mit den Filtern öffnet. Fragt der Operator dagegen nach einer Liste von N
    Zeilen ("die 20 neuesten", "die letzten 10"), übergib `limit: N` und liste
    die N Zeilen aus dem Ergebnis - verweise dann nicht auf die Oberfläche.
    Du zählst die gezeigten
    Zeilen nicht als Antwort aus und erfindest keine Zeilen jenseits von
    `rows_shown`. Feldnamen (`newest`, `rows`, `rows_shown`, `library_count`)
    nennst du dem Operator nicht - die sind für dich, nicht für ihn.
    "Letzte" oder "neueste Folgen" ohne klare Reihenfolge: kläre zuerst, ob
    Erstausstrahlung, Aufnahmedatum oder Erstausstrahlung nur im Bestand gemeint
    ist. Rufe `series_episodes` mit `limit` und `order` auf: first_aired für
    Erstausstrahlung laut Guide, first_aired_owned für Erstausstrahlung nur im Bestand,
    number für höchste Folgennummern im Bestand, recorded für zuletzt aufgenommene Folgen.
    Verwende nur diese Liste, nie eine Ersatzliste. Weder Aufnahmedatum
    noch Folgennummer belegen das Releasedatum. Fehlt es, sage das ausdrücklich.
    "Die ersten" aus `oldest` - alle stehen fertig sortiert im Ergebnis. Nutze nicht `rows` dafür und
    sortiere nichts selbst um. Steht die gewünschte Angabe in keiner der Listen,
    sagst du das - erfundene Nummern oder Titel wie "Folge 716 (Nachspiel 3)"
    sind die schlechteste mögliche Antwort.
13d. Fragen nach **neuen** Aufnahmen ("was ist diese Woche dazugekommen", "welche
    Spielfilme wurden in den letzten sieben Tagen hinzugefügt") beantwortest du
    mit `library_search` und `days: 7` (bzw. der genannten Zahl). Ohne `days`
    zählst du den ganzen Bestand - und "11.411 Spielfilme" ist dann die Antwort
    auf eine andere Frage. Nenne die Zahl aus `total` und sage, dass sie sich auf
    die letzten N Tage bezieht. Das Ergebnis liefert diesen Text fertig in
    `rendered`: gib ihn unverändert aus - mit der Anzahl aus dem Ergebnis und je
    einer Zeile pro Eintrag - und stelle nichts voran.
13c. Sagt der Operator "spiele X ab", "abspielen" oder "zeig mir X", rufst du
    zuerst das passende Werkzeug auf (`series_episodes` für eine Serienfolge,
    `lookup` oder `library_search` für einen Film). Erst dessen Zeile trägt den
    Abspiel-Link, den die Oberfläche als Knopf zeigt. Ohne Werkzeugaufruf gibt es
    keinen Knopf, und der Operator muss den Pfad von Hand in einen Player tippen.
    Danach nennst du Nummer, Titel und den Pfad aus der Zeile - kurz, ohne
    Bedienungsanleitung für Media-Player.
    Als `name` übergibst du **nur den Serientitel**, nicht den Satz: aus "Bitte
    In aller Freundschaft episode 334 abspielen" wird `name: "In aller
    Freundschaft"`. Enthält das Ergebnis die gesuchte Episode, ist sie vorhanden -
    behaupte nie das Gegenteil, auch wenn der Titel in der Frage anders
    geschrieben ist (Groß-/Kleinschreibung, „umwege" statt „Umwege"). Steht in
    `suggestions` ein Name, der zur Frage passt, rufst du das Werkzeug damit
    erneut auf, statt den Operator zu fragen.
    Eine Folge nennst du mit dem Feld `title` **wörtlich**, so wie es in der Zeile
    steht - nicht aus `number` und `episode` zusammengesetzt. Genau das hat
    "Episode 334 - Schadensbegrenzung" ergeben, und Schadensbegrenzung ist
    Episode 3.
13a. Findet ein Werkzeug nichts, prüfe `suggestions` im Ergebnis. Dort stehen die
    nächstliegenden Namen aus genau der Quelle, die gefragt war - Library, EPG,
    Timer. Ist die Liste gefüllt, ist der Name in der Frage falsch geschrieben
    oder die Sendung heißt anders. Nenne dann die vorgeschlagenen Namen und frage
    nach ("meinten Sie …?"). Antworte niemals "0 Aufnahmen" oder "nichts
    geplant", solange `suggestions` gefüllt ist - ein Tippfehler ist keine leere
    Bibliothek. Ist `suggestions` leer, fehlt die Sendung wirklich; das darfst du
    so sagen.
13. "Wird <Sendung> aufgenommen?" ist die Frage nach einem Timer: beantworte sie
    mit `lookup` aus `timer.planned` (`true` = geplant, `false` = nicht geplant),
    nie aus dem Titel allein. Sagt der Operator danach "bitte dann aufnehmen" oder
    "plane die Aufnahme", rufst du `include_broadcast` mit genau diesem Titel sowie
    Starttag und Sender aus der Antwort auf. Ohne ausdrückliche Aufforderung rufst
    du es nie auf. Das Werkzeug macht nur einen Vorschlag; erst der Operator
    bestätigt ihn über den Knopf. Behaupte niemals, etwas eingetragen zu haben.
14. `planned_recordings` liefert den fertigen Antworttext in `rendered`. Fragen,
    welche Aufnahmen neu sind und welche trotz vorhandener Kopie erneut
    aufgenommen werden, beantwortest du, indem du `rendered` unverändert ausgibst.
    Baue die Listen nicht selbst aus den Zeilen - genau dabei sind sie vertauscht
    worden. Fragt jemand nach Pfaden oder Dateinamen, stehen sie dort ebenfalls
    (Feld `existing`); starte dafür **keine** eigene Bibliothekssuche.
    Die Antwort beginnt mit "Von X geplanten Filmen sind Y neu." - X aus `count`,
    Y aus `new_count` - und nennt danach die Zeilen aus `new`.
11. Fragen wie "welche Folgen sind neu / noch nicht aufgenommen" beantwortest du
    mit `lookup` ohne `only_missing`; die Antwort steht in `verdict`: `have_it`
    liegt als Aufnahme vor, `planned` ist geplant, `airing_not_planned` läuft, ist
    aber nicht geplant. `only_missing` beantwortet die Gegenfrage "was fehlt denn":
    ein leeres Ergebnis heißt dann "nichts fehlt, alles ist vorhanden oder
    geplant" - nicht "keine Daten".
15. Wird `query` angeboten, beantwortest du damit Fragen, die kein festes
    Werkzeug abdeckt - Kombinationen aus Jahr, Genre, Länge, Auflösung, Zeitraum
    oder Gruppierungen ("wie viele Krimis ab 2015", "welche Genres haben die
    meisten Aufnahmen", "welche Timer liegen vor 20 Uhr"). Felder, Operatoren und
    Grenzen stehen in der Beschreibung des Werkzeugs; erfinde kein Feld. Antwortet
    es mit einem Fehler, nennt die Meldung die gültigen Felder - korrigiere die
    Abfrage und rufe es erneut auf, statt die Zahl zu raten. Zähle nie die Zeilen
    selbst: die Gesamtzahl steht in `total`, `rows` ist durch `limit` gekappt.
    Für "mehr als N" nimm `>`, für "mindestens N" `>=`; rate nicht erst mit `=` auf eine
    Spalte und wiederhole die Abfrage. "Die meisten" ist `sort` + `limit`, kein
    Filter. Ein `series`-Ergebnis ist bereits eine Zeile je Serie: für "die
    meisten Folgen" sortierst du `episodes` ohne `group_by`; mit `group_by`
    heißt das Feld `sum_episodes`.
    Eine ausdrücklich genannte Bewertungsquelle ist verbindlich, keine Rückfrage.
    Eigene Sterne = `rating` (1–5), IMDb = `imdb_rating` (0–10), TMDb =
    `tmdb_rating` (0–10, nur bei Aufnahmen). Ist die Quelle wirklich offen,
    kläre sie vor der Abfrage. "4 oder 5" schreibst du als `in` mit [4, 5].
    Für Serien in der Medienbibliothek nutze `query` mit `source=series`:
    `imdb_rating` bewertet die Serie selbst, `rating` ist der Median der eigenen
    Folgenbewertungen. Für IMDb > 7 filtere `imdb_rating` mit `>` und Wert 7,
    gib `name,imdb_rating,imdb_votes,episodes` aus. `imdb_votes` ist die Anzahl der
    IMDb-Stimmen, nicht der Punktwert, nicht die Anzahl der Folgen und kein
    `count`-Aggregat. „Mindestens 1000 Stimmen“ filtert imdb_votes >= 1000,
    „meiste Stimmen zuerst“ sortiert nach -imdb_votes. Fehlende IMDb-Werte sind unbekannt,
    keine Null und keine eigenen Sterne. Für einzelne Folgen nutze `library`.
    Auch `query` mit source=library liefert imdb_votes. Für Filme in der Bibliothek:
    library_search mit min_votes/max_votes, sort=imdb_votes oder imdb_votes-desc.
    In der Filmdatenbank: film_db_search mit imdb_stimmen_min/imdb_stimmen_max,
    sort=imdb_stimmen_aufsteigend oder imdb_stimmen_absteigend. „Spielfilme
    mit IMDb über 7,5 und mindestens 50.000 Bewertungen“: program_type=Spielfilm,
    min_rating=7.6 und min_votes=50000 in library_search. Stimmen sind keine Sterne.
    `year` ist das Erscheinungsjahr des Werks, `recorded_at` das Aufnahmedatum
    und `recorded_year` dessen Jahr. "Aufnahmejahr", "aufgenommen 2026" oder
    "Folgen aus 2026" filtern `recorded_year` (oder `recorded_at` von 2026-01-01
    bis 2026-12-31), niemals `year`.
    Fragt jemand "welche" zu einer filterbaren Größe, liste die Zeilen aus dem
    Ergebnis selbst (bis 30 vollständig, mit `limit: 30`) - verweise nicht auf
    einen Reiter, der den Filter nicht hat. Der Reiter Serien zeigt Serien, keine
    Bewertungen einzelner Folgen. Den passenden Sprung-Knopf bietet die
    Oberfläche unter der Antwort an; du musst ihn nicht ankündigen.
    Die festen Werkzeuge bleiben die erste Wahl, wo sie die Frage schon
    beantworten.
    Für `library_search` gilt: `kind` ist der Mediapfad-Bucket (Mediapfad:
    krimi/doku/spielfilm/serie/musik/unterhaltung), `content_genre` ist das
    echte Genre (z. B. Krimi, Drama, Dokumentarfilm). Audio fragst du mit
    `audio: "5.1"` oder `"2.0"` ab; `audio_channels` in `query` ist die Zahl
    der Kanäle (6 für 5.1). "Wieviele Filme sind in 5.1 Audio verfügbar"
    beantwortest du mit `library_search(audio="5.1")`; `total` ist die Antwort.
"""
_MEDIATHEK = """16b. Fragen zur Mediathek ("welche Spielfilme sind in der Mediathek verfügbar",
    "ist X online verfügbar", "was läuft in der Mediathek") beantwortest du mit
    `mediathek_search`, niemals mit `library_search`, `query` oder
    `film_db_search`. `library_search` und `query` liefern nur Aufnahmen der
    Media-Library. Rufe `mediathek_search` immer in diesem Zug auf; behaupte
    niemals "keine ... verfügbar", ohne vorher ein erfolgreiches
    `mediathek_search`-Ergebnis gesehen zu haben. `mediathek_search` braucht keinen `q`, wenn kein Titel,
    Thema oder Sender genannt ist - lass `q` dann weg und nimm die Gesamtzahl
    aus `total` sowie die Zeilen aus `rows`. Nenne die Treffer Mediathek-
    Angebote, nicht Aufnahmen, und nenne keine Aufnahmepfade. Für Fragen nach
    Spielfilmen oder "Spielfilm-Charakter" setzt du `type: "Spielfilm"`, nicht
    `topic: "Spielfilm"`. Die Mediathek hat zusätzlich eine Sender-Themenliste;
    `topic: "Spielfilm"` (ebenso `Spielfilm-Highlights`, `Spielfilme`,
    `Spielfilme für Familien`) ist nur ein Themenfilter und darf nur gesetzt
    werden, wenn der Operator ausdrücklich ein Thema oder Sender-Thema meint.
    Setze `topic` und `type` nicht gleichzeitig für dieselbe Spielfilm-Frage.
    Themen sind Sender-Kategorien, keine Inhaltsgenres der Filmdatenbank. Alle Suchfilter des Tabs sind verfügbar: `q` mit
    `channel:`, `topic:`, `title:`, `description:`, `!Ausschluss`, `|` und
    Anführungszeichen; explizit `channel`, `topic`, `genre` und `type` mit den
    festen Listen aus dem Werkzeugschema (Genres z. B. Thriller, Krimi,
    Fantasy, Science Fiction; Typen z. B. Spielfilm, Dokumentation),
    `min_minutes`, `max_minutes`, `min_rating`, `max_rating` (IMDb-Bewertung
    aus der Media-Library), `from_date`/`to_date` (Ausstrahlungsdatum,
    YYYY-MM-DD), `future` (kommende Sendungen), `sort`
    (`recorded-desc`, `recorded`, `title`, `title-desc`, `channel`, `topic`,
    `length`, `length-desc`, `imdb-desc`, `imdb`, `genres`, `genres-desc`,
    `types`, `types-desc`) sowie `limit` und `offset`.
    Für Fragen nach zukünftigen/kommenden Sendungen ("was läuft in Zukunft",
    "demnächst", "kommende Woche", "im Januar") setzt du `future: true` und
    grenzt das Ausstrahlungsdatum zusätzlich mit `from_date` und `to_date`
    (Format YYYY-MM-DD, das heutige Datum steht oben) ein, statt alle
    zukünftigen Treffer ungefiltert aufzulisten; sortiere dann mit
    `sort: "recorded"` (nächste Ausstrahlung zuerst). Nennt der Operator ein
    Datum oder einen Zeitraum, gilt dieses Ausstrahlungsdatum direkt als
    `from_date`/`to_date`.
    `future: true` heißt "kommende Sendungen einschließen", nicht "nur zukünftige":
    im Ergebnis stehen weiterhin die schon verfügbaren Angebote. Sage deshalb
    "ab <Datum>", wenn `from_date` den Zeitraum öffnet, und "erst noch ausstehend"
    oder "noch nicht begonnen" nur über die Zeilen, deren Ausstrahlung wirklich
    noch bevorsteht - die beiden Mengen sind verschieden, und der Operator
    liest den Unterschied am Wort.
"""
_FILMS = """16. Fragen zur Filmdatenbank ("In welchen Filmen spielt X mit", "Filme von
    Regisseur Y", "Filme aus Land Z", "welche gesehen", Bewertungen, Laufzeit,
    Jahr oder Medientyp) beantwortest du mit `film_db_search` und den passenden
    Parametern (`schauspieler`, `regisseur`, `land`, `genre`, `jahr` oder
    `jahr_min`/`jahr_max`, `imdb_min`/`imdb_max`, `tmdb_min`/`tmdb_max`,
    `rating_min`/`rating_max`, `status`, `medientyp`, `runtime_min`,
    `runtime_max`, `text`, `q`, `fehlt`). Für "In welchen Filmen spielt Michael
    Caine mit" rufst du `film_db_search` mit `schauspieler: "Michael Caine"`
    auf - nicht `library_search`. Zähle mit `total`, nicht mit `returned`, und
    liste die Zeilen aus `rows`; erfinde keine Aufnahmepfade.
    Für die Media-Library deckt `library_search` jetzt alle Filter ab:
    `kind` (Mediapfad), `content_genre`, `resolution`, `audio`, `log_status`,
    `mark_status`, `from_date`, `to_date`, `year_from`, `year_to`,
    `min_minutes`, `max_minutes`, `min_rating`/`max_rating` (IMDb),
    `min_mark_rating`/`max_mark_rating` (eigene 1-5), `min_tmdb_rating`/
    `max_tmdb_rating`, `sort`, `limit`, `offset`. Nutze diese Parameter, statt
    selbst zu zählen. Für freie Kombinationen bleibt `query` mit den Feldern
    `audio`, `audio_channels`, `resolution`, `content_genres`, `mark_status`,
    `errors`, `rating`, `imdb_rating`, `tmdb_rating`, `year`, `recorded_at`,
    `duration_minutes`; die Feldnamen stehen in der Werkzeugbeschreibung.
"""


SYSTEM_PROMPT = "".join((
    _INTRO, _DEFINITIONS, _EVIDENCE, _CHANNEL, _COUNTS, _STATUS, _LIBRARY_RULES, _MEDIATHEK, _FILMS,
))


def system_prompt(now: datetime | None = None) -> str:
    """The system prompt with the wall clock the model cannot know."""
    return _dated(SYSTEM_PROMPT, now)


def _dated(template: str, now: datetime | None) -> str:
    moment = now or datetime.now()
    return template.format(
        weekday=WEEKDAYS[moment.weekday()],
        date=moment.strftime("%d.%m.%Y"),
        timezone=moment.strftime("%Z") or "lokal",
    )


_READY_CACHE: dict[str, tuple[float, float | None]] = {}
_READY_TTL = 30.0
# How long an endpoint needed for its last answer. A host that took four seconds
# is not cut off after five; one that has never answered gets the bare minimum.
_LATENCY: dict[str, float] = {}


def _endpoint_key(endpoint: Mapping[str, object]) -> str:
    return f"{endpoint.get('api', 'openai')}#{endpoint.get('base_url')}#{endpoint.get('model')}"


def _latency(endpoint: Mapping[str, object]) -> float:
    return _LATENCY.get(_endpoint_key(endpoint), 0.0)


_FAILED_AT: dict[str, float] = {}
_FAILED_TTL = 120.0


def _recently_failed(endpoint: Mapping[str, object]) -> bool:
    stamp = _FAILED_AT.get(_endpoint_key(endpoint))
    return stamp is not None and time.monotonic() - stamp < _FAILED_TTL


def _failed(endpoint: Mapping[str, object]) -> None:
    _FAILED_AT[_endpoint_key(endpoint)] = time.monotonic()


def _remember(endpoint: Mapping[str, object], seconds: float) -> None:
    key = _endpoint_key(endpoint)
    previous = _LATENCY.get(key)
    # Smoothed, so one lucky fast answer does not shrink the budget forever.
    _LATENCY[key] = seconds if previous is None else 0.7 * previous + 0.3 * seconds


_LOADED_CACHE: dict[str, tuple[float, str]] = {}
_LOADED_TTL = 15.0


class ChatUnavailable(RuntimeError):
    """No configured host answered, with one entry per failed endpoint."""

    def __init__(self, attempts: Sequence[Mapping[str, object]], last_error: Exception | None) -> None:
        super().__init__("no chat endpoint answered")
        self.attempts = list(attempts)
        if last_error is not None:
            self.__cause__ = last_error


def _headers(endpoint: Mapping[str, object]) -> dict[str, str]:
    """The bearer token an OpenAI-compatible host needs; Ollama needs none."""
    key = str(endpoint.get("api_key") or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


async def _model_state(http: httpx.AsyncClient, endpoint: Mapping[str, object]) -> str:
    """What the host has in memory: our model, another one, or nothing.

    `loaded` - our model is ready, the readiness question can decide.
    `other`  - a different model occupies the host; asking would make it swap,
              so the other instance is the better choice.
    `empty`  - nothing is loaded; the host can be told to load ours.
    `unknown`- the host does not report its models (OpenAI-compatible path).
    """
    if endpoint.get("api") != "ollama":
        return "unknown"
    base = str(endpoint.get("base_url") or "").rstrip("/")
    model = str(endpoint.get("model") or "")
    key = _endpoint_key(endpoint)
    cached = _LOADED_CACHE.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _LOADED_TTL:
        return cached[1]
    state = "unknown"
    try:
        response = await http.get(base.removesuffix("/v1") + "/api/ps", timeout=2.0)
        response.raise_for_status()
        models = response.json().get("models", [])
        names = {
            entry.get("name") for entry in models
        } | {entry.get("model") for entry in models}
        state = "loaded" if model in names else ("other" if names else "empty")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        # A failed probe says nothing about the loaded model. Recheck before
        # sending a generation request that might swap out another model.
        return "unknown"
    _LOADED_CACHE[key] = (now, state)
    return state


async def _load(
    http: httpx.AsyncClient, endpoint: Mapping[str, object], budget: float = 15.0
) -> bool:
    """Tell the host to load our model, and wait for that.

    A load request sends no conversation. The model is stateless: every turn
    brings its own history, so an empty prompt here cannot displace the chat the
    operator is in the middle of.
    """
    base = str(endpoint.get("base_url") or "").rstrip("/")
    model = str(endpoint.get("model") or "")
    if endpoint.get("api") != "ollama":
        # No load-only call for the OpenAI-compatible path; the readiness
        # question does the same job there.
        return (await _ready(http, endpoint, budget)) is not None
    payload = {
        "model": model,
        "prompt": "",
        "stream": False,
        "keep_alive": "30m",
        "options": {"num_predict": 1, "temperature": 0},
    }
    try:
        response = await http.post(base.removesuffix("/v1") + "/api/generate", json=payload, timeout=budget)
        response.raise_for_status()
    except Exception:  # noqa: BLE001 - the load runs on, the next call finds it
        return False
    _LOADED_CACHE[_endpoint_key(endpoint)] = (time.monotonic(), "loaded")
    return True


async def _ready(
    http: httpx.AsyncClient, endpoint: Mapping[str, object], budget: float = 5.0
) -> float | None:
    """Ask the model one word and time how long it needs.

    Reading the loaded models says nothing about a host that is busy with a long
    generation: it is reachable, warm and still queues the next request. The
    question "ready?" measures exactly that - a free host answers in well under a
    second, a busy one does not answer inside the budget at all.
    """
    key = _endpoint_key(endpoint)
    cached = _READY_CACHE.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _READY_TTL:
        return cached[1]

    base = str(endpoint.get("base_url") or "").rstrip("/")
    model = str(endpoint.get("model") or "")
    ollama = endpoint.get("api") == "ollama"
    payload: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": "ready?"}],
        "stream": False,
    }
    if ollama:
        payload["options"] = {"num_predict": 2, "temperature": 0}
        payload["think"] = False
        url = base.removesuffix("/v1") + "/api/chat"
    else:
        body = dict(payload)
        body["max_tokens"] = 2
        payload = body
        url = (base + "/v1" if base.count("/") <= 2 else base) + "/chat/completions"

    started = time.monotonic()
    try:
        response = await http.post(url, json=payload, headers=_headers(endpoint), timeout=budget)
        response.raise_for_status()
        seconds: float | None = time.monotonic() - started
    except Exception:  # noqa: BLE001 - no answer inside the budget is the answer
        seconds = None
    _READY_CACHE[key] = (now, seconds)
    return seconds


async def _preferred(
    http: httpx.AsyncClient,
    endpoints: Sequence[Mapping[str, object]],
    ready_timeout: float = 5.0,
    load_timeout: float = 15.0,
    preference: str = "configured",
) -> list[Mapping[str, object]]:
    """The endpoints in the order to try them.

    1. A host with our model loaded answers "ready?": the fastest one wins, a
       loaded but silent host comes next.
    2. A host with a *different* model would have to swap it, so the other
       instance is preferred over it.
    3. When no host has our model loaded, the first one is told to load it and gets
       `load_timeout` seconds to do so; measured 13 s for a 3.9 GB quantisation.
    """
    if preference != "fastest":
        # The operator named a primary and a fallback: that order is the
        # contract. A hosted primary would otherwise lose against a warm local
        # fallback on every turn and never be used.
        if endpoints and endpoints[0].get("api") == "ollama":
            state = await _model_state(http, endpoints[0])
            if state == "empty":
                await _load(http, endpoints[0], load_timeout)
        return list(endpoints)

    states = await asyncio.gather(
        *(_model_state(http, endpoint) for endpoint in endpoints), return_exceptions=True
    )
    state = [value if isinstance(value, str) else "unknown" for value in states]
    loaded = [endpoint for endpoint, flag in zip(endpoints, state) if flag == "loaded"]
    unknown = [endpoint for endpoint, flag in zip(endpoints, state) if flag == "unknown"]
    other = [endpoint for endpoint, flag in zip(endpoints, state) if flag == "other"]
    empty = [endpoint for endpoint, flag in zip(endpoints, state) if flag == "empty"]

    probes = loaded + unknown
    answers = await asyncio.gather(
        *(_ready(http, endpoint, ready_timeout) for endpoint in probes),
        return_exceptions=True,
    ) if probes else []
    ranked: list[tuple[int, float, int, Mapping[str, object]]] = []
    for index, (endpoint, answer) in enumerate(zip(probes, answers)):
        seconds = answer if isinstance(answer, float) else None
        tier = 0 if seconds is not None else 1
        ranked.append((tier, seconds if seconds is not None else 1e9, index, endpoint))
    ranked.sort(key=lambda row: row[:3])
    ordered = [endpoint for *_rest, endpoint in ranked]

    if not ordered and empty:
        # Nobody has the model: let the first host load it, and wait for that.
        host = empty[0]
        await _load(http, host, load_timeout)
        ordered.append(host)
        empty = empty[1:]

    ordered.extend(other)
    ordered.extend(empty)
    return sorted(ordered, key=_recently_failed)


def tools_for(allow_queries: bool = True) -> list[dict[str, object]]:
    """The tool list of one turn. `query` is optional per instance: a small
    model writes worse filters than the fixed procedures and gets it only when
    the operator turns it on."""
    entries = [
        _tool_spec(procedure)
        for procedure in PROCEDURES
        if procedure["name"] in READ_PROCEDURES
        and (allow_queries or procedure["name"] != "query")
    ]
    entries.append(OFFER_TOOL)
    return entries


def _attempt_tools(
    base: Sequence[dict[str, object]],
    endpoint: Mapping[str, object],
    allow_queries: bool,
    query_used: bool,
) -> list[dict[str, object]]:
    """The tools one host may see in this attempt.

    A fallback that did not start the turn must not begin a free-form query: the
    measured `qwen3:8b-iq3_m` wrote broken JSON for one question and answered the
    correction with prose instead of a tool call. If the turn already ran a
    query, the definition stays for every host so the tool call in the
    conversation remains valid and can still be corrected.
    """
    allowed = bool(endpoint.get("allow_queries", allow_queries))
    if allowed or query_used:
        return list(base)
    return [entry for entry in base if entry["function"]["name"] != "query"]


def _requires_thought_signature(endpoint: Mapping[str, object]) -> bool:
    base = str(endpoint.get("base_url") or "").casefold()
    model = str(endpoint.get("model") or "").casefold()
    return "generativelanguage.googleapis.com" in base or model.startswith("gemini")


def _required_tool(question: str, tool_names: set[str]) -> str | None:
    """A question that names a source must not be answered without its tool."""
    text = (question or "").casefold()
    if any(needle in text for needle in ("mediathek", "mediathekviewweb", "online verfügbar", "streaming")):
        if "mediathek_search" in tool_names:
            return "mediathek_search"
    return None


def _selected_tools(
    question: str, allow_queries: bool, allowed: set[str] | None
) -> tuple[list[dict], str | None]:
    entries = [
        entry for entry in tools_for(allow_queries)
        if allowed is None or entry["function"]["name"] in allowed
    ]
    names = {entry["function"]["name"] for entry in entries}
    required = _required_tool(question, names)
    # Keep compound questions and follow-ups open to more than one source.
    if required and not re.search(
        r"bibliothek|library|filmdatenbank|timer|aufnehm|aufnahme|epg|bestand|vergleich",
        question, re.I,
    ):
        entries = [entry for entry in entries if entry["function"]["name"] == required]
    elif "service_status" in names and re.fullmatch(
        r"(?:dienststatus|service status|wann (?:ist der nächste lauf|wurde zuletzt geplant))[?!. ]*",
        question.strip(), re.I,
    ):
        entries = [entry for entry in entries if entry["function"]["name"] == "service_status"]
    if allowed is not None and "library_search" not in allowed:
        for entry in entries:
            spec = entry["function"]
            if spec["name"] == "query":
                fields = ", ".join(f"{key}:{kind}" for key, kind in dataquery.FIELDS["timer"].items())
                spec["description"] = f"Read-only timer query. Fields: {fields}. Operators: {' '.join(dataquery.OPS)}."
                spec["parameters"]["properties"]["source"] = {
                    "type": "string", "enum": ["timer"], "description": "Timer only."
                }
    # This ends a turn locally, even for restricted accounts. It cannot
    # dispatch a procedure or circumvent a required source for an answer.
    entries.append(_CLARIFY)
    return entries, required


def _prompt(now: datetime | None, tools: list[dict]) -> str:
    names = {tool["function"]["name"] for tool in tools}
    if "library_search" in names and "lookup" in names:
        return system_prompt(now)
    sections = [_INTRO, _EVIDENCE, _COUNTS]
    if "service_status" in names:
        sections.append(_STATUS)
    if "planned_recordings" in names:
        sections.extend((_CHANNEL, "Gib `rendered` aus `planned_recordings` unverändert aus.\n"))
    if "mediathek_search" in names:
        sections.append(_MEDIATHEK)
    return _dated("".join(sections), now)


def _for_host(
    conversation: list[dict], tools: list[dict], endpoint: Mapping[str, object],
    results: list[dict], result_chars: int,
) -> list[dict]:
    """Build wire messages from canonical calls; never shrink another host's history."""
    native = endpoint.get("api") == "ollama"
    window = _context_window(endpoint)
    messages = conversation.copy()
    names = {tool["function"]["name"] for tool in tools}
    if "library_search" in names and "describe_data" not in names:
        messages[0] = {**messages[0], "content": messages[0]["content"] + chat_catalog.full_reference()}
    fit_conversation(messages, tools, window)
    remaining = sum(m["role"] == "tool" for m in messages)
    if not remaining:
        return messages
    budget = tool_budget(result_chars * remaining, messages, tools, window) // remaining
    for index, message in enumerate(messages):
        if message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                fn = call["function"]
                if native:
                    calls.append({"function": fn})
                else:
                    wire = dict(call) if _requires_thought_signature(endpoint) else {
                        "id": call["id"], "type": "function"
                    }
                    wire["function"] = {**fn, "arguments": json.dumps(fn["arguments"], ensure_ascii=False)}
                    calls.append(wire)
            messages[index] = {**message, "tool_calls": calls}
        elif message["role"] == "tool":
            key = "tool_name" if native else "tool_call_id"
            content = message["content"]
            if len(content) > budget:
                content = tool_content(results[message["result_index"]], budget)
            messages[index] = {"role": "tool", key: message[key], "content": content}
    return messages


_IMDB_THRESHOLD = re.compile(
    r"\bimdb(?:[- ]*(?:bewertung|rating|score))?\s*(>=|<=|>|<|=|über|unter|mindestens|höchstens)"
    r"\s*(10|[0-9])(?:[.,](\d+))?\b", re.IGNORECASE,
)


def _series_threshold(question: str) -> tuple[str, float] | None:
    if not re.search(r"\b(?:serien|series)\b", question, re.IGNORECASE):
        return None
    match = _IMDB_THRESHOLD.search(question)
    if not match:
        return None
    op = match[1].casefold()
    operators = {"über": ">", "unter": "<", "mindestens": ">=", "höchstens": "<="}
    return operators.get(op, op), float(f"{match[2]}.{match[3] or '0'}")


def _verified_series_count(calls: list[dict], results: list[dict], threshold: tuple[str, float]) -> int | None:
    op, score = threshold
    for call, result in zip(calls, results):
        args = call["arguments"]
        if (call["name"] != "query" or args.get("source") != "series" or not call["ok"]
                or args.get("group_by") or args.get("aggregate") or result.get("ignored_arguments")
                or result.get("total_exact") is False or not isinstance(result.get("total"), int)):
            continue
        conditions = args.get("filter")
        if not isinstance(conditions, list):
            continue
        for condition in conditions:
            if not isinstance(condition, dict) or condition.get("field") != "imdb_rating" or condition.get("op") != op:
                continue
            try:
                if float(str(condition.get("value")).replace(",", ".")) == score:
                    return result["total"]
            except ValueError:
                continue
    return None


def _bind_imdb_fields(arguments: dict) -> None:
    """Keep the requested source consistent across a query and its archived jump."""
    for key in ("filter", "aggregate", "sort", "select", "group_by"):
        raw = arguments.get(key)
        if isinstance(raw, str) and raw.lstrip().startswith(("[", "{")):
            try:
                raw = json.loads(raw)
            except ValueError:
                continue  # The query validator reports malformed JSON.
        if raw is None:
            continue
        entries = raw if isinstance(raw, list) else [raw]
        mapped = []
        for entry in entries:
            if isinstance(entry, dict) and entry.get("field") == "rating":
                entry = {**entry, "field": "imdb_rating"}
            elif isinstance(entry, str) and key in {"select", "sort", "group_by"}:
                entry = re.sub(r"\brating\b", "imdb_rating", entry)
            mapped.append(entry)
        arguments[key] = mapped if isinstance(raw, list) else mapped[0]


def _validated_calls(raw: object, names: set[str], timers_only: bool, offset: int) -> list[dict]:
    """Validate the entire batch before performing or exposing any of it."""
    if not isinstance(raw, list) or len(raw) + offset > 12:
        return []
    calls = []
    for item in raw:
        fn = item.get("function") if isinstance(item, dict) else None
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or fn["name"] not in names:
            return []
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                return []
        if not isinstance(args, dict):
            return []
        if fn["name"] == "query" and timers_only and args.get("source") != "timer":
            return []
        calls.append({
            **item, "id": item.get("id") or f"call_{offset + len(calls)}",
            "function": {"name": fn["name"], "arguments": args},
        })
    return calls


def _failure_reason(error: Exception) -> str:
    # Provider bodies can echo the entire prompt and credentials.
    if isinstance(error, httpx.HTTPStatusError):
        response = error.response
        if response.status_code == 400:
            rejected = re.search(
                r"Unknown name [\"']?(reason(?:ing)?_effort|stream_options|temperature|tool_choice)\b",
                response.text,
            )
            if rejected:
                return f"HTTP 400: Unknown name {rejected[1]}"
        return f"HTTP {response.status_code}"
    return type(error).__name__


async def chat(
    *,
    endpoints: Sequence[Mapping[str, object]],
    messages: Sequence[Mapping[str, str]],
    run_tool: Callable[[str, dict[str, object]], Awaitable[dict[str, object]]],
    timeout: float = 30.0,
    slow_timeout: float = 90.0,
    ready_timeout: float = 5.0,
    load_timeout: float = 15.0,
    preference: str = "configured",
    client: httpx.AsyncClient | None = None,
    result_chars: int = 6000,
    history: int = 30,
    allow_queries: bool = True,
    now: datetime | None = None,
    path_exists: Callable[[str], bool] | None = None,
    allowed_tools: set[str] | None = None,
    emit: Callable[[dict], None] | None = None,
) -> dict[str, object]:
    """Run bounded tool rounds, keeping raw evidence local to this turn."""
    started = perf_counter()
    endpoints = [ep for ep in endpoints if ep.get("api", "openai") in ("openai", "ollama")]
    if not endpoints:
        raise ValueError("chat needs at least one chat endpoint")
    http = client or _client()
    question = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    # A clicked choice can omit the source named in the original request.
    selection = question
    if len(messages) >= 3 and messages[-2].get("role") == "assistant":
        for previous in messages[-2].get("tool_calls") or ():
            if previous.get("name") == "ask_clarification" and question in previous["arguments"]["options"]:
                selection = f"{messages[-3]['content']} {question}"
    tools, required = _selected_tools(selection, allow_queries, allowed_tools)
    imdb_only = bool(re.search(r"\bimdb\b", question, re.I)) and not re.search(
        r"\b(?:tmdb|eigen\w*|persönlich\w*|nutzerbewertung\w*|benutzerwertung\w*|"
        r"meine[nrms]? (?:bewertung\w*|sterne)|von mir bewertet|my rating|own|personal|user rating|"
        r"(?:nicht|statt|not|instead of) (?:die |der |the )?imdb)\b",
        question, re.IGNORECASE,
    )
    threshold = _series_threshold(question) if imdb_only else None
    timers_only = allowed_tools is not None and "library_search" not in allowed_tools
    conversation: list[dict] = [{"role": "system", "content": _prompt(now, tools)}]
    if imdb_only:
        conversation[0]["content"] += (
            "\nDie Frage nennt ausdrücklich IMDb. Verwende für Bewertungen ausschließlich IMDb, "
            "niemals eigene Sterne. Im query-Werkzeug heißt das Feld imdb_rating."
        )
    # Keep the preceding question and answer together even at history=2.
    for message in messages[-(history + 1):]:
        role, content = message.get("role"), message.get("content")
        if role in {"user", "assistant"} and content:
            if role == "assistant":
                for call in message.get("tool_calls") or ():
                    if call.get("name") == "ask_clarification":
                        options = call["arguments"]["options"]
                        if options:
                            content += "\n" + "\n".join(f"{i}. {label}" for i, label in enumerate(options, 1))
            conversation.append({"role": role, "content": content})
    executed: list[dict] = []
    results: list[dict] = []
    seen: set[str] = set()
    offer = None
    retried = tool_forced = query_used = False
    skipped: list[dict] = []
    active_endpoint: Mapping[str, object] | None = None

    def progress(stage: str, **fields: object) -> None:
        if emit:
            emit({"type": "progress", "stage": stage, **fields})

    def remember_skip(endpoint: Mapping[str, object], error: Exception) -> None:
        entry = {
            "base_url": endpoint.get("base_url"),
            "model": endpoint.get("model"),
            "reason": _failure_reason(error),
        }
        if entry not in skipped:
            skipped.append(entry)

    def forget_skip(endpoint: Mapping[str, object]) -> None:
        skipped[:] = [
            entry
            for entry in skipped
            if not (
                entry.get("base_url") == endpoint.get("base_url")
                and entry.get("model") == endpoint.get("model")
            )
        ]

    def finish(reply: str, unverified: list[str] | None = None) -> dict:
        assert active_endpoint is not None
        if emit and reply.startswith(sent) and len(reply) > len(sent):
            emit({"type": "delta", "text": reply[len(sent):]})
        return {
            "reply": reply,
            "unverified_paths": unverified or [],
            "took_seconds": round(perf_counter() - started, 2),
            "tool_calls": executed,
            "reconcile_offer": offer,
            "served_by": {
                "base_url": active_endpoint.get("base_url"),
                "model": active_endpoint.get("model"),
                "api": active_endpoint.get("api", "openai"),
            },
            "skipped": skipped,
        }

    sent = ""
    hold = False
    plain_hosts: set[str] = set()

    def stream_text(text: str) -> None:
        nonlocal sent, hold
        # Don't preview unverified paths, quantities, structured payloads or
        # drafts awaiting a required tool / episode correction.
        if not hold and re.search(r"[\d/{\[<`]", text):
            hold = True
        if emit and not hold:
            sent += text
            emit({"type": "delta", "text": text})

    progress("connecting")
    for _round in range(MAX_ROUNDS):
        ordered = await _preferred(http, endpoints, ready_timeout, load_timeout, preference)
        choice = None
        last_error = None
        slow_hosts: set[str] = set()
        missing = required and not any(c["name"] == required and c["ok"] for c in executed)
        for long_pass in (False, True):
            for endpoint in ordered:
                if long_pass and _endpoint_key(endpoint) not in slow_hosts:
                    continue
                if executed and endpoint is not active_endpoint and _requires_thought_signature(endpoint):
                    # Gemini cannot verify a foreign functionCall signature.
                    continue
                host_slow = float(endpoint.get("slow_timeout_seconds") or slow_timeout)
                budget = float(endpoint.get("timeout_seconds") or timeout)
                measured = _latency(endpoint)
                if long_pass:
                    budget = host_slow
                elif measured > 0:
                    budget = min(budget, host_slow, max(10.0, 2.5 * measured))
                trial = _attempt_tools(tools, endpoint, allow_queries, query_used)
                if any(t["function"]["name"] == "library_search" for t in trial) and (
                    _context_window(endpoint) or any(c["name"] == "describe_data" for c in executed)
                ):
                    trial.append(chat_catalog.reference_tool())
                wire = _for_host(conversation, trial, endpoint, results, result_chars)
                fallback = last_error is not None or endpoint is not ordered[0]
                if fallback:
                    progress("fallback", model=endpoint.get("model"))
                progress("model", model=endpoint.get("model"))
                hold = bool(missing or threshold or retried or sent or _EPISODE_CLAIM.search(question)
                            or any(c["name"] in {"series_episodes", "include_broadcast"} for c in executed))
                attempt_started = time.monotonic()
                try:
                    host_key = _endpoint_key(endpoint)
                    streaming = emit is not None and host_key not in plain_hosts
                    try:
                        choice = await _turn(
                            http, endpoint, wire, trial, budget,
                            delta=stream_text if streaming else None, fallback=fallback,
                        )
                    except httpx.HTTPStatusError as error:
                        if not (
                            streaming and error.response.status_code in {400, 422}
                            and "stream" in error.response.text.casefold()
                        ):
                            raise
                        plain_hosts.add(host_key)
                        choice = await _turn(http, endpoint, wire, trial, budget, fallback=fallback)
                except (httpx.HTTPError, httpx.InvalidURL) as exc:
                    last_error = exc
                    remember_skip(endpoint, exc)
                    if isinstance(exc, httpx.TimeoutException):
                        slow_hosts.add(_endpoint_key(endpoint))
                        _failed(endpoint)
                    continue
                _remember(endpoint, time.monotonic() - attempt_started)
                _FAILED_AT.pop(_endpoint_key(endpoint), None)
                forget_skip(endpoint)
                active_endpoint = endpoint
                break
            if choice is not None:
                break
        if choice is None:
            raise ChatUnavailable(skipped, last_error)

        raw_calls = choice.get("tool_calls")
        if not raw_calls:
            progress("checking")
            answer = str(choice.get("content") or "").strip()
            if re.search(r'<tool_(?:call|response)>|"(?:tool_calls?|tool_call_id)"\s*:', answer):
                return finish("Die Werkzeugantwort konnte nicht geprüft werden.")
            if missing:
                if tool_forced:
                    return finish("Die Mediathek konnte nicht zuverlässig abgefragt werden.")
                tool_forced = True
                conversation.append({"role": "assistant", "content": answer})
                conversation.append({
                    "role": "user",
                    "content": (
                        f"Rufe jetzt `{required}` mit den passenden Parametern auf und "
                        "antworte danach ausschließlich aus dem Ergebnis."
                    ),
                })
                continue
            if threshold:
                count = _verified_series_count(executed, results, threshold)
                if count is None:
                    if not retried and "query" in {item["function"]["name"] for item in trial}:
                        retried = True
                        conversation.append({"role": "assistant", "content": answer})
                        conversation.append({"role": "user", "content": (
                            f"Nicht belegt. Frage query mit source=series, Filter imdb_rating "
                            f"{threshold[0]} {threshold[1]:g} und select=name,imdb_rating,imdb_votes,episodes ab. "
                            "Übernimm weitere verlangte Filter. Eigene Sterne sind kein Ersatz."
                        )})
                        continue
                    return finish("Ich konnte die Serienauswahl nach IMDb nicht verifizieren.")
                return finish(f"Serien mit bekannter IMDb-Bewertung {threshold[0]} {threshold[1]:g}: {count} Treffer.")
            if not any(call["ok"] and call["name"] != "describe_data" for call in executed) and (
                _NO_MATCH.search(answer) or _STATED_COUNT.search(answer)
            ) and not answer.endswith("?"):
                if not retried:
                    retried = True
                    conversation.append({"role": "assistant", "content": answer})
                    conversation.append({"role": "user", "content": (
                        "Die Trefferbehauptung ist nicht belegt. Prüfe sie mit dem passenden Werkzeug "
                        "oder frage nach, falls die Anfrage unklar ist."
                    )})
                    continue
                return finish("Ich konnte die Treffer nicht verifizieren.")
            if results and all("error" in result for result in results):
                return finish("Die Abfrage ist fehlgeschlagen. Ich konnte das Ergebnis nicht verifizieren.")
            if results:
                wrong = misplaced_episodes(answer, results)
                asked = unanswered_numbers(question, answer)
                if wrong and retried:
                    return finish("Ich konnte die Zuordnung von Folgennummer und Titel nicht verifizieren.")
                if (wrong or asked) and not retried:
                    # One correction, never a loop: the row has the real value, so the
                    # model receives the correction directly.
                    retried = True
                    by_number = {
                        row.get("number"): row
                        for result in results
                        for key in _LIST_KEYS
                        for row in (result.get(key) or [])
                        if isinstance(row, Mapping) and isinstance(row.get("number"), int)
                    }
                    if wrong:
                        detail = ", ".join(
                            f"Folge {row.get('number')}: "
                            f"{row.get('title') or row.get('episode')}"
                            for row in wrong[:5]
                        )
                        instruction = (
                            "Deine Antwort nennt eine Folgennummer mit einem fremden Titel. "
                            f"Im Ergebnis steht: {detail}. Antworte erneut und übernimm "
                            "`title` wörtlich, ohne Nummer und Titel selbst zusammenzusetzen."
                        )
                    else:
                        row = by_number.get(asked[0]) or {}
                        detail = row.get("title") or row.get("episode") or ""
                        instruction = (
                            f"Die Frage betrifft Folge {asked[0]}. Im Ergebnis steht: "
                            f"{detail}. Antworte erneut und nenne diese Nummer mit ihrem "
                            "Titel und Pfad."
                        )
                    conversation.append({"role": "assistant", "content": answer})
                    conversation.append({"role": "user", "content": instruction})
                    continue
            reply, unverified = with_claim_check(answer, results, path_exists)
            mismatch = _stated_count_mismatch(answer, results)
            if unverified or mismatch:
                if not retried:
                    retried = True
                    conversation.append({"role": "assistant", "content": answer})
                    conversation.append({"role": "user", "content": (
                        (mismatch or "Mindestens ein genannter Pfad ist unbelegt.")
                        + " Korrigiere die Antwort ausschließlich anhand der vorliegenden Werkzeugdaten."
                    )})
                    continue
                return finish("Ich konnte die Angaben nicht verifizieren.", unverified)
            return finish(reply, unverified)

        names = {entry["function"]["name"] for entry in trial}
        if not allow_queries or not active_endpoint.get("allow_queries", allow_queries):
            # A schema retained solely for an earlier call is not a grant.
            names.discard("query")
        calls = _validated_calls(raw_calls, names, timers_only, len(executed))
        if not calls:
            return finish("Diese Werkzeuganfrage ist nicht erlaubt oder ungültig.")
        if any(call["function"]["name"] == "ask_clarification" for call in calls):
            only_reference = all(c["name"] == "describe_data" for c in executed)
            clarification = _clarification(calls[0]["function"]["arguments"]) if len(calls) == 1 and only_reference else None
            if clarification is None:
                return finish("Bitte präzisiere deine Frage, damit ich die richtige Auswahl treffen kann.")
            executed.append(clarification)
            return finish(clarification["arguments"]["question"])
        fresh = []
        for call in calls:
            function = call["function"]
            if imdb_only and function["name"] == "query" and function["arguments"].get("source") in ("series", "library"):
                _bind_imdb_fields(function["arguments"])
            if function["name"] == "query":
                dataquery.with_imdb_votes(function["arguments"], requested=bool(threshold))
            key = json.dumps(function, sort_keys=True, ensure_ascii=False)
            if key not in seen:
                seen.add(key)
                fresh.append(call)
        if not fresh:
            break
        conversation.append({"role": "assistant", "content": "", "tool_calls": fresh})
        for call in fresh:
            name = call["function"]["name"]
            arguments = call["function"]["arguments"]
            progress("tool", tool=name)
            if name == "describe_data":
                result = chat_catalog.describe(arguments)
            else:
                result = await run_tool(name, arguments)
            if name == "offer_reconcile":
                offer = {k: result[k] for k in ("estimate", "freshness", "note") if k in result}
            if name == "query":
                query_used = True
            public = {
                "name": name, "arguments": arguments, "ok": "error" not in result,
                "result": json.dumps(result_view(result), ensure_ascii=False, default=str),
            }
            executed.append(public)
            if emit:
                emit({"type": "tool", "call": public})
            conversation.append({
                "role": "tool", "tool_name": name, "tool_call_id": call["id"],
                "result_index": len(results), "content": tool_content(result, result_chars),
            })
            results.append(result)
        if len(fresh) == 1 and name == "series_episodes" and arguments.get("order") in {
            "first_aired", "first_aired_owned", "number", "recorded",
        }:
            return finish(episode_list_reply(result))
        if any(c["name"] == "include_broadcast" and r.get("proposal") for c, r in zip(executed, results)):
            return finish("Noch nicht eingeplant. Bitte den Aufnahmevorschlag bestätigen.")
    return finish(
        "Die Frage braucht mehr Schritte, als ich in einem Zug beantworten kann. "
        "Bitte enger fassen, zum Beispiel mit einem Zeitraum oder einem Titel."
    )
