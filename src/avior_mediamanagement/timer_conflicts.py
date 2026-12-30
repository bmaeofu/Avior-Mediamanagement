"""Describe reconciliation diagnostics for Overview and run history."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Mapping, Sequence

from .domain import EpgEvent, TimerRecord
from .planner import _event_key, _timer_event_key
from .reconcile import TimerOwnerIndex
from .registry import TimerRegistry


_AMBIGUOUS = "ambiguous timer ownership for "
_OPERATION_REASONS = {
    "timer add was not confirmed for ": "DVBMS hat den neuen Timer nicht bestätigt.",
    "could not safely update timer for ": "Der Timer ließ sich nicht sicher aktualisieren.",
    "could not safely replace timer for ": "Der Timer ließ sich nicht sicher ersetzen.",
    "pending timer operation needs reconciliation for ": "Ein früherer Timerauftrag ist noch ungeklärt.",
}


def _reference(key: str) -> str:
    channel, _, identity = key.partition("|")
    event, _, pdc = identity.partition("|")
    return ", ".join(part for part in (
        f"Sender-ID {channel}", f"EPG-ID {event}" if event else "", f"PDC {pdc}" if pdc else "",
    ) if part)


def _time(value: object) -> str:
    try:
        return datetime.fromisoformat(str(value)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return "Sendezeit unbekannt"


def format_timer_conflicts(
    conflicts: Sequence[str],
    registry: TimerRegistry,
    timers: Sequence[TimerRecord],
    events: Sequence[EpgEvent],
    channels: Mapping[str, str],
) -> list[str]:
    """Use only this cycle's snapshots; keep unrecognised diagnostics intact."""
    owners = {owner.event_key: owner for owner in registry.load_managed_timers()}
    index = TimerOwnerIndex(timers)
    slots: dict[str, list[TimerRecord]] = {}
    for timer in timers:
        slots.setdefault(_timer_event_key(timer), []).append(timer)
    # Operations can name either the planned key or just the title. Do not
    # guess which broadcast was intended if several share that title.
    subjects = set()
    for message in conflicts:
        if message.startswith("multiple planned airings for timer "):
            subjects.add(message.partition(": ")[2])
        elif message.startswith((_AMBIGUOUS, *_OPERATION_REASONS)):
            subjects.add(message.partition(" for ")[2])
        else:
            subjects.add(message.rpartition(": ")[0])
    epg: dict[str, list[EpgEvent]] = {}
    for event in events:
        key = _event_key(event)
        if key in subjects:
            epg.setdefault(key, []).append(event)
        if event.title in subjects:
            epg.setdefault(event.title, []).append(event)
    payloads = None

    def label(item: TimerRecord | EpgEvent) -> str:
        channel = channels.get(item.channel_id) or getattr(item, "channel_name", "") or f"Sender {item.channel_id}"
        timer = f", Timer {item.timer_id}" if isinstance(item, TimerRecord) else ""
        return f"{item.title or 'Titel unbekannt'} ({channel}, {item.start:%d.%m.%Y %H:%M}{timer})"

    def describe(key: str, *, planned: bool = False, timer_id: str = "") -> str:
        nonlocal payloads
        if planned and key in epg:
            return "; ".join(map(label, epg[key]))
        if key in slots:
            return "; ".join(map(label, slots[key]))
        if key in epg:
            return "; ".join(map(label, epg[key]))
        if timer_id and (timer := index.by_id(timer_id)):
            return f"{label(timer)}, {_reference(key)}"
        if "|" not in key:
            return key
        if payloads is None:
            payloads = registry.load_operation_payloads()
        payload = payloads.get(key, {})
        owner = owners.get(key)
        signature = owner.timer_signature.rsplit("|", 2) if owner else []
        title = payload.get("title") or (signature[0].partition("|")[2] if signature else "")
        start = payload.get("start") or (signature[1] if len(signature) == 3 else None)
        channel = str(payload.get("channel_id") or key.partition("|")[0])
        name = channels.get(channel) or f"Sender {channel}"
        return f"{title or 'Titel unbekannt'} ({name}, {_time(start)}, {_reference(key)})"

    def for_movie(movie_key: str) -> str:
        items = []
        for owner in owners.values():
            if owner.movie_key == movie_key:
                live = index.find(owner)
                items.append(label(live) if live else describe(owner.event_key))
        return "; ".join(items) or movie_key

    # Combine only reports that identify the very same live timer. Preserve
    # every competing row, including retired event IDs no longer in the EPG.
    grouped: dict[str, dict[str, None]] = {}
    claims: dict[str, str] = {}
    for message in conflicts:
        match = re.fullmatch(r"timer (.+?) matches several registry rows: (.+)", message)
        if match:
            timer_id, keys = match.groups()
            rows = keys.split(", ")
        elif message.startswith(_AMBIGUOUS):
            key = message.removeprefix(_AMBIGUOUS)
            owner = owners.get(key)
            live = index.find(owner) if owner else None
            if not live or index.by_id(live.timer_id) is None:
                continue
            timer_id, rows = live.timer_id, [key]
        else:
            continue
        claims[message] = timer_id
        grouped.setdefault(timer_id, {}).update(dict.fromkeys(rows))

    result = []
    reported_twins: set[str] = set()

    def report_twins(key: str) -> bool:
        candidates = slots.get(key, [])
        if len({item.timer_id for item in candidates}) < 2:
            return False
        if key not in reported_twins:
            reported_twins.add(key)
            result.append(f"Doppelte DVBMS-Timer für dieselbe Ausstrahlung: {describe(key)}. Bitte prüfen.")
        return True

    for message in conflicts:
        if message in claims:
            timer_id = claims[message]
            rows = grouped.pop(timer_id, None)
            if not rows:
                continue
            timer = index.by_id(timer_id)
            if timer and report_twins(_timer_event_key(timer)):
                continue
            subject = label(timer) if timer else f"Timer {timer_id}: {describe(next(iter(rows)))}"
            reason = "Mehrere Einträge beanspruchen denselben Timer" if len(rows) > 1 else "Zuordnung nicht eindeutig"
            result.append(f"{subject}: {reason} ({'; '.join(map(_reference, rows))}).")
        elif message.startswith(_AMBIGUOUS):
            key = message.removeprefix(_AMBIGUOUS)
            owner = owners.get(key)
            hits = next((tier for tier in index._tiers(owner) if tier), ()) if owner else slots.get(key, ())
            if len(hits) > 1:
                result.append(
                    f"{'; '.join(map(label, hits))}: Mehrere DVBMS-Timer passen zu einem Eintrag "
                    f"({_reference(key)})."
                )
            else:
                result.append(f"{describe(key)}: Die Timerzuordnung ist nicht eindeutig.")
        elif match := re.fullmatch(r"multiple planned airings for timer (.+?): (.+)", message):
            timer_id, key = match.groups()
            subject = describe(key, planned=True, timer_id=timer_id)
            result.append(f"{subject}: Mehrere geplante Ausstrahlungen beanspruchen Timer {timer_id}.")
        elif match := re.fullmatch(r"(.+): (\d+) unclaimed (live timers match|timers answer to our payload)", message):
            key, count, source = match.groups()
            target = "zum gespeicherten Timerauftrag" if source.startswith("timers") else "zum Eintrag"
            result.append(f"{describe(key)}: {count} nicht zugeordnete DVBMS-Timer passen {target}.")
        elif message.endswith(": duplicate live timer beside the assigned one"):
            key = message.rsplit(": ", 1)[0]
            if report_twins(key):
                continue
            if key in slots and key not in owners:
                result.append(f"{describe(key)}: Die Sendung ist noch als frühere Zuordnung eines anderen Timers gespeichert. Bitte prüfen.")
        elif match := re.fullmatch(r"timer is still within its airing: (.+) \(reported slot (.+)\)", message):
            movie_key, slot = match.groups()
            result.append(f"{for_movie(movie_key)}: Die Sendung läuft noch (DVBMS-Zeitfenster {slot}).")
        elif match := re.fullmatch(r"could not safely remove obsolete timer for (.+?): (.*)", message, re.DOTALL):
            movie_key, error = match.groups()
            if error == "deleted timer still present in refreshed timer list":
                error = "DVBMS führt ihn nach dem Löschen weiterhin auf."
            result.append(f"{for_movie(movie_key)}: Der Timer ließ sich nicht sicher entfernen: {error}")
        else:
            for prefix, reason in _OPERATION_REASONS.items():
                if message.startswith(prefix):
                    result.append(f"{describe(message.removeprefix(prefix), planned=True)}: {reason}")
                    break
            else:
                result.append(message)
    return result
