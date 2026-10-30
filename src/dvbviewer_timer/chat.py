"""The chat loop over the prepared procedures.

A small local model is good at choosing a tool and phrasing its result, and bad
at remembering 16,000 EPG rows. So the model never sees the raw data: it calls
one of the procedures, gets a bounded row set back, and writes the answer from
it. Every tool call is returned with the reply, so the interface can show what
the answer is built on.
"""

from __future__ import annotations

import json
from typing import Awaitable, Callable, Mapping, Sequence

import httpx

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
            "description": f"{procedure['summary']} {procedure['description']}",
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


READ_PROCEDURES = ("lookup", "library_search", "planned_recordings", "service_status")

SYSTEM_PROMPT = """Du bist der Assistent eines DVBViewer-Timer-Dienstes.

Du beantwortest Fragen zu:
- geplanten Aufnahmen (Timer) und warum sie geplant oder nicht geplant sind
- Sendungen im EPG der nächsten Wochen
- Aufnahmen, die bereits in der Bibliothek liegen

Regeln:
1. Nutze für jede inhaltliche Aussage ein Werkzeug. Erfinde niemals Titel,
   Datum, Sender oder Anzahl. Wenn ein Werkzeug nichts findet, sage das.
2. Antworte auf Deutsch, knapp und konkret. Listen als Zeilen "Datum Uhrzeit - Titel".
3. Fragen nach dem Dienst selbst ("wann wurde zuletzt geplant", "wann wurde der
   EPG aktualisiert", "nächster Lauf") beantwortest du mit `service_status`.
4. Prüfe `freshness` im Werkzeugergebnis. Ist `stale` gesetzt oder fehlen Daten,
   sage es und biete mit `offer_reconcile` einen Lauf an; nenne dabei die Dauer
   aus `reconcile_estimate.label`.
5. Führe niemals selbst einen Lauf aus. `offer_reconcile` zeigt nur einen Knopf.
6. Erkläre bei "nicht geplant" den Grund aus `timer.reason`, statt zu raten.
"""


async def chat(
    *,
    base_url: str,
    model: str,
    messages: Sequence[Mapping[str, str]],
    run_tool: Callable[[str, dict[str, object]], Awaitable[dict[str, object]]],
    timeout: float = 180.0,
    client: httpx.AsyncClient | None = None,
    fallback: tuple[str, str] | None = None,
    result_chars: int = 6000,
    history: int = 8,
) -> dict[str, object]:
    """Run the conversation until the model answers without a tool call.

    A tool result is trimmed to `result_chars`, and only the newest `history`
    messages are sent: the fallback instance may have a 4k context, and a full
    timer table would not fit in it.
    """
    tools = [_tool_spec(procedure) for procedure in PROCEDURES if procedure["name"] in READ_PROCEDURES]
    tools.append(OFFER_TOOL)

    conversation: list[dict[str, object]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for message in list(messages)[-history:]:
        role = message.get("role")
        content = message.get("content")
        if role in {"user", "assistant"} and content:
            conversation.append({"role": role, "content": content})

    executed: list[dict[str, object]] = []
    offer: dict[str, object] | None = None
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    endpoints = [(base_url, model)]
    if fallback and fallback[0] and fallback[1]:
        endpoints.append((fallback[0], fallback[1]))
    active = 0
    try:
        for _round in range(MAX_ROUNDS):
            endpoint, model_name = endpoints[active]
            try:
                response = await http.post(
                    endpoint.rstrip("/") + "/chat/completions",
                    json={
                        "model": model_name,
                        "messages": conversation,
                        "tools": tools,
                        "tool_choice": "auto",
                        "temperature": 0.2,
                    },
                    timeout=timeout,
                )
                response.raise_for_status()
            except httpx.HTTPError:
                # The primary host is unreachable or refused the model: the
                # fallback instance keeps the chat usable, at the cost of
                # quality and context.
                if active + 1 < len(endpoints):
                    active += 1
                    continue
                raise
            choice = response.json()["choices"][0]["message"]
            calls = choice.get("tool_calls") or []
            if not calls:
                return {
                    "reply": (choice.get("content") or "").strip(),
                    "tool_calls": executed,
                    "reconcile_offer": offer,
                    "served_by": {"base_url": endpoints[active][0], "model": endpoints[active][1]},
                }
            conversation.append(
                {"role": "assistant", "content": choice.get("content") or "", "tool_calls": calls}
            )
            for call in calls:
                name = call["function"]["name"]
                try:
                    arguments = json.loads(call["function"]["arguments"] or "{}")
                except ValueError:
                    arguments = {}
                if name == "offer_reconcile":
                    offer = await run_tool("offer_reconcile", {})
                    result: dict[str, object] = offer
                else:
                    result = await run_tool(name, arguments)
                executed.append({"name": name, "arguments": arguments, "ok": "error" not in result})
                conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id") or name,
                        "content": json.dumps(result, ensure_ascii=False, default=str)[:result_chars],
                    }
                )
        return {
            "reply": "Die Frage braucht mehr Schritte, als ich in einem Zug beantworten kann. "
            "Bitte enger fassen, zum Beispiel mit einem Zeitraum oder einem Titel.",
            "tool_calls": executed,
            "reconcile_offer": offer,
            "served_by": {"base_url": endpoints[active][0], "model": endpoints[active][1]},
        }
    finally:
        if own_client:
            await http.aclose()
