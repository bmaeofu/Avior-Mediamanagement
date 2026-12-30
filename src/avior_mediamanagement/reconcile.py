from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Mapping, Sequence

from .dvbms import DvbmsError
from .domain import EpgEvent, TimerOptions, TimerRecord
from .planner import DesiredTimerSet, TimerIntent
from .registry import ManagedTimer, TimerOperation, TimerRegistry, timer_signature
from .library import normalize_title
from .rules import event_info_line_and_year


@dataclass
class ReconcileReport:
    added: int = 0
    edited: int = 0
    deleted: int = 0
    skipped: int = 0
    # Timers inside the freeze window: their slot starts too soon to be touched.
    frozen: int = 0
    conflicts: list[str] = field(default_factory=list)
    # Wall-clock seconds per section, so a slow cycle can be attributed without
    # attaching a profiler to the running container.
    sections: dict[str, float] = field(default_factory=dict)


class _TimerCache:
    """One timer-list snapshot per mutation, not per intent.

    Re-fetching the full ~3 MB list for every intent across ~600 intents would
    take minutes, so this cache reads the list once and re-reads after a write, because that
    is when it can have changed, and reused while nothing is written.
    """

    def __init__(self, client) -> None:
        self._client = client
        self._value: list | None = None
        self._index: "_TimerIndex | None" = None

    async def get(self) -> list:
        if self._value is None:
            self._value = await self._client.get_timers()
            self._index = None
        return self._value

    def index(self) -> "_TimerIndex":
        if self._index is None:
            self._index = _TimerIndex(self._value or ())
        return self._index

    def invalidate(self) -> None:
        self._value = None
        self._index = None


# A broken write endpoint must end the cycle, not repeat the failure for every
# remaining intent: one add costs a DVBMS round trip, so 3000 failing adds keep
# the service busy for a long time without creating a single timer.
_ADD_FAILURE_LIMIT = 8

_COMMIT_ORDER = {"keep": 0, "edit": 0, "add": 1}


def commit_intents(desired: DesiredTimerSet) -> list[TimerIntent]:
    """Return the intents reconciliation will act on, keep and edit first."""
    return [
        item
        for item in desired.intents
        if item.action in _COMMIT_ORDER and item.event is not None
    ]


async def reconcile_timers(
    client,
    registry: TimerRegistry,
    desired: DesiredTimerSet,
    options: TimerOptions,
    channel_options: Mapping[str, TimerOptions] | None = None,
    *,
    parallel_deletes: int = 1,
    dry_run: bool = False,
    freeze_window_minutes: int = 30,
    protected_until: Mapping[str, datetime] | None = None,
) -> ReconcileReport:
    """Converge the app-owned timers to the current desired event set.

    A timer whose recording starts now or within `freeze_window_minutes` is not
    edited, repurposed or deleted by this pass - a late EPG correction would
   otherwise wreck a recording that is about to run. Adding a new timer stays
    allowed: a slot that has not started cannot be broken by planning it.

    `dry_run` walks the same path but writes neither DVBMS nor the journal, so
    the report answers "what would this config do" before anything changes.
    """
    report = ReconcileReport()

    def mark(name: str, started: float) -> float:
        now = time.perf_counter()
        report.sections[name] = report.sections.get(name, 0.0) + (now - started)
        return now

    clock = time.perf_counter()
    cache = _TimerCache(client)
    live_timers = await cache.get()
    clock = mark("open", clock)
    pending_before = registry.load_pending_operations()
    if dry_run:
        # Recovery commits operations; a preview must not. An unresolved
        # operation therefore counts as blocked for this pass.
        blocked_event_keys = {operation.event_key for operation in pending_before}
    else:
        blocked_event_keys = _recover_pending_operations(registry, live_timers)
    clock = mark("recover", clock)
    assigned_event_keys: set[str] = set()
    blocked_movie_keys = {
        operation.movie_key for operation in pending_before if operation.event_key in blocked_event_keys
    }
    intents = sorted(commit_intents(desired), key=lambda item: _COMMIT_ORDER[item.action])
    pending_adds: list[tuple[TimerOperation, dict[str, object]]] = []
    pending_edits: list[tuple[TimerOperation, dict[str, object], EpgEvent, str]] = []
    edit_event_keys: list[tuple[TimerOperation, str]] = []
    # The registry is read once per pass. Every write below changes it, so the
    # snapshot is dropped then and rebuilt on the next use.
    managed_snapshot: list[ManagedTimer] | None = None

    def managed_timers() -> list[ManagedTimer]:
        nonlocal managed_snapshot
        if managed_snapshot is None:
            managed_snapshot = registry.load_managed_timers()
        return managed_snapshot

    def forget_managed() -> None:
        nonlocal managed_snapshot
        managed_snapshot = None

    ownership = cache.index().owners
    by_id, disputed = ownership.claims(managed_timers())
    disputed_movies = {owner.movie_key for owner in managed_timers() if owner.event_key in disputed}
    for key in sorted(disputed):
        report.conflicts.append(f"ambiguous timer ownership for {key}")
    blocked_event_keys.update(disputed)
    # All edits use the same opening snapshot. Reserve direct matches before
    # considering reuse so neither ordering nor a delayed refresh can assign
    # one physical timer to multiple broadcasts.
    matches = {
        intent.event_key: _timer_for_intent(intent, live_timers, cache.index())
        for intent in intents
    }
    requests: dict[str, set[str]] = {}
    for intent in intents:
        current = matches[intent.event_key]
        if current is not None and (
            intent.action != "add" or intent.timer_id or _slot_key_for(current) == intent.event_key
        ):
            requests.setdefault(current.timer_id, set()).add(intent.event_key)
    direct = set(requests)
    for key, current in matches.items():
        if current is None:
            continue
        if current.timer_id not in direct:
            requests.setdefault(current.timer_id, set()).add(key)
        elif key not in requests[current.timer_id]:
            # A separately planned add matched its neighbour by title.
            matches[key] = None
    assigned_event_keys.update(by_id[tid].event_key for tid in requests if tid in by_id)
    handled: set[str] = set()
    projected_removed: set[str] = set()
    consecutive_add_failures = 0
    last_add_error = ""
    for intent in intents:
        event = intent.event
        if event is None:
            continue
        event_key = intent.event_key
        if event_key in disputed or intent.movie_key in disputed_movies:
            continue
        if event_key in blocked_event_keys:
            report.conflicts.append(f"pending timer operation needs reconciliation for {event.title}")
            blocked_movie_keys.add(intent.movie_key)
            continue

        if event_key in handled:
            continue
        handled.add(event_key)
        current = matches[event_key]
        if current is not None:
            keys = requests[current.timer_id]
            if len(keys) > 1 and _slot_key_for(current) != event_key:
                report.conflicts.append(f"multiple planned airings for timer {current.timer_id}: {event_key}")
                blocked_movie_keys.add(intent.movie_key)
                continue
            owner = by_id.get(current.timer_id)
            if owner is None:
                # An external timer suppresses a duplicate but is never adopted.
                report.skipped += 1
                continue
            if _slot_is_frozen(current, freeze_window_minutes):
                # Its recording starts now or within the window; a change here
                # could wreck what is about to run, so the timer waits.
                report.frozen += 1
                continue
            if (
                _timer_needs_update(current, event, options)
                or owner.event_key != event_key
            ):
                if dry_run:
                    if _slot_key_for(current) != event_key:
                        projected_removed.add(current.timer_id)
                    report.edited += 1
                    assigned_event_keys.add(event_key)
                    continue
                edit = await _submit_timer_edit(
                    client,
                    registry,
                    cache,
                    owner,
                    event,
                    intent.movie_key,
                    options,
                    intent.reason,
                )
                if edit is None:
                    report.conflicts.append(f"could not safely update timer for {event.title}")
                    blocked_movie_keys.add(intent.movie_key)
                else:
                    pending_edits.append(edit)
                    edit_event_keys.append((edit[0], event_key))
            else:
                assigned_event_keys.add(event_key)
                report.skipped += 1
            continue

        # Reuse an obsolete app-owned timer for the same movie before adding a
        # replacement; this avoids a temporary duplicate and preserves the cap.
        owner_and_timer = _reusable_managed_timer(
            intent.movie_key, managed_timers(), cache.index(), assigned_event_keys
        )
        if (
            owner_and_timer is not None
            and not owner_and_timer[1].recording
            and not _slot_is_running(owner_and_timer[1])
            and not _slot_is_frozen(owner_and_timer[1], freeze_window_minutes)
        ):
            owner, existing = owner_and_timer
            assigned_event_keys.add(owner.event_key)
            if dry_run:
                projected_removed.add(existing.timer_id)
                report.edited += 1
                assigned_event_keys.add(event_key)
                continue
            edit = await _submit_timer_edit(
                client,
                registry,
                cache,
                owner,
                event,
                intent.movie_key,
                options,
                intent.reason,
            )
            if edit is None:
                report.conflicts.append(f"could not safely replace timer for {event.title}")
                blocked_movie_keys.add(intent.movie_key)
            else:
                pending_edits.append(edit)
                edit_event_keys.append((edit[0], event_key))
                assigned_event_keys.update((owner.event_key, event_key))
            continue

        # The cached list is fresh: it was loaded at the start of this cycle or
        # reloaded after the last write. Re-reading it here cost one full timer
        # transfer per add, which dominated a cycle with many new episodes.
        baseline = await cache.get()
        # A channel entry may override the timer defaults, and the deciding rule
        # may ask for every audio track.
        base_options = (channel_options or {}).get(event.channel_id, options)
        add_options = (
            base_options
            if intent.all_audio_tracks is None
            else replace(base_options, all_audio_tracks=intent.all_audio_tracks)
        )
        if dry_run:
            report.added += 1
            continue
        operation, payload, delivered, error = await _submit_timer_add(
            client,
            registry,
            event,
            intent.movie_key,
            add_options,
            baseline,
            intent.reason,
        )
        pending_adds.append((operation, payload))
        if delivered:
            consecutive_add_failures = 0
        else:
            consecutive_add_failures += 1
            last_add_error = error
            if consecutive_add_failures >= _ADD_FAILURE_LIMIT:
                cache.invalidate()
                raise DvbmsError(
                    f"DVBMS rejected {consecutive_add_failures} timer additions in a row; "
                    f"this cycle stopped before the remaining intents. Last error: {last_add_error}"
                )

    clock = mark("intent_loop", clock)
    if pending_edits or pending_adds:
        cache.invalidate()
        live_timers = await cache.get()
        forget_managed()
    if pending_edits:
        confirmed_edits = _verify_pending_edits(live_timers, registry, pending_edits)
        for operation, event_key in edit_event_keys:
            if operation.event_key in confirmed_edits:
                report.edited += 1
                assigned_event_keys.add(event_key)
            else:
                report.conflicts.append(f"could not safely update timer for {event_key}")
                blocked_movie_keys.add(operation.movie_key)
    if pending_adds:
        confirmed = _verify_pending_adds(live_timers, registry, pending_adds)
        for operation, _payload in pending_adds:
            if operation.event_key in confirmed:
                report.added += 1
                assigned_event_keys.add(operation.event_key)
            else:
                report.conflicts.append(
                    f"timer add was not confirmed for {operation.event_key}"
                )
                blocked_movie_keys.add(operation.movie_key)

    clock = mark("verify_adds", clock)
    desired_event_keys = {
        intent.event_key for intent in desired.intents if intent.action in {"add", "keep", "edit"}
    }
    payloads = registry.load_operation_payloads()
    obsolete: list[ManagedTimer] = []
    for owner in registry.load_managed_timers():
        if owner.event_key in blocked_event_keys:
            continue
        if owner.event_key in assigned_event_keys or owner.event_key in desired_event_keys:
            continue
        if owner.movie_key in blocked_movie_keys:
            continue
        current = cache.index().find_owner(owner)
        if current is not None and (
            _slot_is_frozen(current, freeze_window_minutes)
            or _still_within_its_airing(
                owner, current, payloads, freeze_window_minutes, protected_until=protected_until
            )
        ):
            report.skipped += 1
            continue
        obsolete.append(owner)
    if obsolete and dry_run:
        report.deleted += len(obsolete)
        projected_removed.update(
            current.timer_id for owner in obsolete if (current := cache.index().find_owner(owner))
        )
    elif obsolete:
        deleted, _failed, conflicts = await _delete_owned_timers(
            client,
            registry,
            obsolete,
            parallel_deletes,
            freeze_window_minutes=freeze_window_minutes,
            payloads=payloads,
            protected_until=protected_until,
        )
        report.deleted += deleted
        report.conflicts.extend(conflicts)
        if deleted:
            cache.invalidate()

    duplicates = verified_duplicates(
        live_timers, registry, freeze_window_minutes, protected_until, projected_removed
    )
    if duplicates and dry_run:
        report.deleted += len(duplicates)
    elif duplicates:
        deleted, _failed = await remove_verified_duplicates(
            client, registry, duplicates, freeze_window_minutes, protected_until,
        )
        report.deleted += deleted

    mark("cleanup", clock)
    return report


def _recover_pending_operations(
    registry: TimerRegistry, timers: Sequence[TimerRecord]
) -> set[str]:
    blocked: set[str] = set()
    pending = registry.load_pending_operations()
    claimed = _claimed_slots(registry, timers) if pending else {}
    for operation in pending:
        payload = json.loads(operation.payload_json)
        if operation.action == "delete":
            timer = _timer_for_operation(operation, payload, timers)
            if timer is None:
                registry.commit_operation(operation.operation_id, None)
            else:
                registry.fail_operation(operation.operation_id, "pending deletion still appears in DVBMS timer list")
                blocked.add(operation.event_key)
            continue
        timer = _timer_for_operation(operation, payload, timers, exclude_baseline=True)
        if (
            timer is None
            or (timer.source or "").casefold() not in ("", "api")
            or (_slot_key_for(timer) != operation.event_key and not _matches_window(timer, payload))
            or not _claim_result(claimed, operation, payload, timer)
        ):
            registry.fail_operation(operation.operation_id, "pending timer mutation was not found in DVBMS timer list")
            blocked.add(operation.event_key)
        else:
            registry.commit_operation(operation.operation_id, timer)
    return blocked


def _claimed_slots(registry: TimerRegistry, timers: Sequence[TimerRecord]) -> dict[str, set[str]]:
    index = TimerOwnerIndex(timers)
    claimed: dict[str, set[str]] = {}
    for owner in registry.load_managed_timers():
        timer = index.find(owner)
        if timer is not None:
            claimed.setdefault(timer.timer_id, set()).add(owner.event_key)
        else:
            for hits in index._tiers(owner):
                for candidate in hits:
                    claimed.setdefault(candidate.timer_id, set()).add(owner.event_key)
    return claimed


def _claim_result(
    claimed: dict[str, set[str]], operation: TimerOperation, payload: dict[str, object], timer: TimerRecord
) -> bool:
    """A confirmation can move its own row, never adopt a neighbour's timer."""
    keys = claimed.get(timer.timer_id)
    if keys and keys != {operation.event_key} and (
        operation.action != "edit" or keys != {payload.get("replace_event_key")}
    ):
        return False
    claimed[timer.timer_id] = {operation.event_key}
    return True


async def _submit_timer_add(
    client,
    registry: TimerRegistry,
    event: EpgEvent,
    movie_key: str,
    options: TimerOptions,
    baseline: Sequence[TimerRecord],
    reason: str = "",
) -> tuple[TimerOperation, dict[str, object], bool, str]:
    """Record the intent and send the add, without confirming the result.

    Confirmation needs the refreshed timer list, which costs one full transfer.
    Doing that per add dominated a cycle with many new episodes, so the caller
    submits every add first and confirms them together against one list. The
    journal entry stays pending until then, which is exactly the state a crash
    in between leaves for the next start.
    """
    event_key = _event_key(event)
    payload = _event_payload(event, movie_key, reason)
    payload["pre_minutes"] = options.pre_minutes
    payload["post_minutes"] = options.post_minutes
    # Only a timer with the requested key or window can be confirmed. Keep
    # those identities for crash recovery, not the full list for every add.
    payload["prior_ids"] = [
        timer.timer_id for timer in baseline if timer.channel_id == event.channel_id
        and (_slot_key_for(timer) == event_key or _matches_window(timer, payload))
    ]
    operation = TimerOperation(uuid.uuid4().hex, event_key, movie_key, "add", json.dumps(payload))
    registry.record_pending(operation)
    try:
        await client.add_timer(event, options)
    except Exception as exc:
        # The request may have been applied by DVBMS before the connection failed, so
        # the entry is left for the confirmation pass to resolve. The caller
        # counts consecutive failures to stop a cycle against a dead endpoint.
        registry.fail_operation(operation.operation_id, str(exc))
        return operation, payload, False, str(exc)
    return operation, payload, True, ""


def _verify_pending_adds(
    refreshed: Sequence[TimerRecord],
    registry: TimerRegistry,
    submitted: Sequence[tuple[TimerOperation, dict[str, object]]],
) -> dict[str, TimerRecord]:
    """Resolve submitted adds against one refreshed timer list."""
    if not submitted:
        return {}
    confirmed: dict[str, TimerRecord] = {}
    claimed = _claimed_slots(registry, refreshed)
    requested = {operation.event_key for operation, _ in submitted}
    for operation, payload in submitted:
        current = _timer_for_operation(operation, payload, refreshed, exclude_baseline=True)
        if (
            current is None
            or (_slot_key_for(current) != operation.event_key and (
                _slot_key_for(current) in requested or not _matches_window(current, payload)
            ))
            or not _claim_result(claimed, operation, payload, current)
        ):
            registry.fail_operation(
                operation.operation_id, "added timer not present in refreshed timer list"
            )
            continue
        registry.commit_operation(
            operation.operation_id, current,
            confirmed_add=(
                (current.source or "").casefold() == "api"
                and _slot_key_for(current) == operation.event_key
                and _matches_window(current, payload)
                and normalize_title(current.title) == normalize_title(str(payload["title"]))
            ),
        )
        confirmed[operation.event_key] = current
    return confirmed


async def _submit_timer_edit(
    client,
    registry: TimerRegistry,
    cache: "_TimerCache",
    owner: ManagedTimer,
    event: EpgEvent,
    movie_key: str,
    options: TimerOptions,
    reason: str = "",
) -> tuple[TimerOperation, dict[str, object], EpgEvent, str] | None:
    """Record and send one edit, without confirming the result.

    Confirmation needs the refreshed timer list, which costs a full transfer.
    The caller submits every edit and confirms them together, the same shape
    the add path uses.
    """
    current = cache.index().find_owner(owner)
    # An edit restarts the timer in DVBMS, which cuts a running recording short.
    if current is None or current.recording or _slot_is_running(current):
        return None
    event_key = _event_key(event)
    payload = _event_payload(event, movie_key, reason)
    payload["pre_minutes"] = options.pre_minutes
    payload["post_minutes"] = options.post_minutes
    payload["replace_event_key"] = owner.event_key
    payload["event_aliases"] = list(dict.fromkeys((*owner.event_aliases, owner.event_key)))
    operation = TimerOperation(uuid.uuid4().hex, event_key, movie_key, "edit", json.dumps(payload))
    registry.record_pending(operation)
    try:
        await client.edit_timer(current.timer_id, event, options)
    except Exception as exc:
        registry.fail_operation(operation.operation_id, str(exc))
    return operation, payload, event, current.timer_id


def _verify_pending_edits(
    refreshed: Sequence[TimerRecord],
    registry: TimerRegistry,
    submitted: Sequence[tuple[TimerOperation, dict[str, object], EpgEvent, str]],
) -> set[str]:
    """Resolve submitted edits against one refreshed timer list."""
    if not submitted:
        return set()
    index = _TimerIndex(refreshed)
    claimed = _claimed_slots(registry, refreshed)
    confirmed: set[str] = set()
    for operation, payload, event, previous_id in submitted:
        current = index.find_by_timer_id(previous_id)
        if current is None:
            current = index.find(event)
        if (
            current is None
            or (_slot_key_for(current) != operation.event_key and not _matches_window(current, payload))
            or not _claim_result(claimed, operation, payload, current)
        ):
            registry.fail_operation(
                operation.operation_id, "edited timer not present in refreshed timer list"
            )
            continue
        registry.commit_operation(operation.operation_id, current)
        confirmed.add(operation.event_key)
    return confirmed


async def _delete_owned_timer(
    client,
    registry: TimerRegistry,
    owner: ManagedTimer,
    payloads: Mapping[str, dict[str, object]] | None = None,
    freeze_window_minutes: int = 30,
    protected_until: Mapping[str, datetime] | None = None,
) -> bool:
    live_timers = await client.get_timers()
    index = TimerOwnerIndex(live_timers)
    _, disputed = index.claims(registry.load_managed_timers())
    if owner.event_key in disputed:
        return False
    current = index.find(owner)
    if current is None:
        _commit_delete(registry, owner)
        return True
    if payloads is None:
        payloads = registry.load_operation_payloads()
    if _still_within_its_airing(
        owner, current, payloads, freeze_window_minutes, protected_until=protected_until
    ):
        return False
    payload = json.dumps({"timer_id": current.timer_id, "timer_guid": current.guid})
    operation = TimerOperation(uuid.uuid4().hex, owner.event_key, owner.movie_key, "delete", payload)
    registry.record_pending(operation)
    try:
        await client.delete_timer(current.timer_id)
    except Exception as exc:
        refreshed = await client.get_timers()
        if _timer_for_owner(owner, refreshed) is not None:
            registry.fail_operation(operation.operation_id, str(exc))
            return False
    refreshed = await client.get_timers()
    if _timer_for_owner(owner, refreshed) is not None:
        registry.fail_operation(operation.operation_id, "deleted timer still present in refreshed timer list")
        return False
    registry.commit_operation(operation.operation_id, None)
    return True


async def delete_finished_timers(
    client,
    registry: TimerRegistry,
    now: datetime,
    parallel_deletes: int = 1,
    freeze_window_minutes: int = 30,
    protected_until: Mapping[str, datetime] | None = None,
) -> int:
    """Remove the service's own timers once their recording window has closed.

    The plan runs once a day, so a timer that ended at noon stayed in DVBViewer
    until the evening cycle: the operator saw timers that could never record
    anything again. A finished timer is never needed for a decision - the film is
    either recorded or missing, and the next plan answers that with a fresh
    timer.
    """
    owners = registry.load_managed_timers()
    if not owners:
        return 0
    live = await client.get_timers()
    finished: list[ManagedTimer] = []
    index = TimerOwnerIndex(live)
    for owner in owners:
        current = index.find(owner)
        if current is None or current.recording:
            continue
        if current.stop > now:
            continue
        finished.append(owner)
    if not finished:
        return 0
    deleted, _failed, _conflicts = await _delete_owned_timers(
        client,
        registry,
        finished,
        parallel_deletes,
        now=now,
        freeze_window_minutes=freeze_window_minutes,
        protected_until=protected_until,
    )
    return deleted


async def _delete_owned_timers(
    client,
    registry: TimerRegistry,
    owners: Sequence[ManagedTimer],
    parallel: int = 1,
    *,
    now: datetime | None = None,
    freeze_window_minutes: int = 30,
    payloads: Mapping[str, dict[str, object]] | None = None,
    protected_until: Mapping[str, datetime] | None = None,
) -> tuple[int, list[ManagedTimer], list[str]]:
    """Delete every obsolete timer with two list reads in total.

    Deleting one at a time read the full timer list three times per timer: once
    before, once after the delete and once more when it failed. Seven hundred
    obsolete timers meant two thousand transfers of several megabytes. One
    snapshot before and one after the batch decide the same thing.
    """
    if not owners:
        return 0, [], []
    live = await client.get_timers()
    if payloads is None:
        payloads = registry.load_operation_payloads()
    deleted = 0
    failed: list[ManagedTimer] = []
    conflicts: list[str] = []
    pending: list[tuple[TimerOperation, ManagedTimer, str]] = []
    # A delete DVBMS did not answer is not a failed delete: after a batch of
    # hundreds of writes the server sometimes answers late (ReadTimeout) while
    # it has executed the request. The refreshed list decides, and its answer is
    # remembered for the conflict message.
    unanswered: dict[str, str] = {}
    index = TimerOwnerIndex(live)
    _, disputed = index.claims(registry.load_managed_timers())
    for owner in owners:
        if owner.event_key in disputed:
            failed.append(owner)
            conflicts.append(f"ambiguous timer ownership for {owner.event_key}")
            continue
        current = index.find(owner)
        if current is None:
            _commit_delete(registry, owner)
            deleted += 1
            continue
        if _still_within_its_airing(
            owner, current, payloads, freeze_window_minutes, now, protected_until
        ):
            failed.append(owner)
            conflicts.append(
                "timer is still within its airing: "
                f"{owner.movie_key} (reported slot {current.start:%H:%M}-{current.stop:%H:%M})"
            )
            continue
        payload = json.dumps({"timer_id": current.timer_id, "timer_guid": current.guid})
        operation = TimerOperation(
            uuid.uuid4().hex, owner.event_key, owner.movie_key, "delete", payload
        )
        registry.record_pending(operation)
        pending.append((operation, owner, current.timer_id))

    if pending:
        # DVBMS rewrites its timer database per delete; one call costs ~0.8 s.
        # Deletes are independent of each other and safe to repeat, so a few run
        # at once. The verification below still decides for every one of them.
        limit = asyncio.Semaphore(max(1, parallel))

        async def send(owner: ManagedTimer, timer_id: str) -> None:
            async with limit:
                try:
                    await client.delete_timer(timer_id)
                except Exception as exc:  # noqa: BLE001 - the verification decides
                    unanswered[owner.event_key] = str(exc)

        await asyncio.gather(*(send(owner, timer_id) for _op, owner, timer_id in pending))

    if pending:
        refreshed = await client.get_timers()
        for operation, owner, timer_id in pending:
            if _still_present(owner, timer_id, refreshed):
                error = unanswered.get(
                    owner.event_key, "deleted timer still present in refreshed timer list"
                )
                registry.fail_operation(operation.operation_id, error)
                failed.append(owner)
                conflicts.append(
                    f"could not safely remove obsolete timer for {owner.movie_key}: {error}"
                )
            else:
                registry.commit_operation(operation.operation_id, None)
                deleted += 1
    return deleted, failed, conflicts


def _commit_delete(registry: TimerRegistry, owner: ManagedTimer) -> None:
    operation = TimerOperation(
        uuid.uuid4().hex,
        owner.event_key,
        owner.movie_key,
        "delete",
        json.dumps({"timer_id": owner.timer_id, "timer_guid": owner.timer_guid}),
    )
    registry.record_pending(operation)
    registry.commit_operation(operation.operation_id, None)


def _rekey_without_api(
    registry: TimerRegistry,
    owner: ManagedTimer,
    current: TimerRecord,
    event: EpgEvent,
    movie_key: str,
) -> None:
    event_key = _event_key(event)
    payload = _event_payload(event, movie_key)
    payload["replace_event_key"] = owner.event_key
    payload["event_aliases"] = list(dict.fromkeys((*owner.event_aliases, owner.event_key)))
    operation = TimerOperation(uuid.uuid4().hex, event_key, movie_key, "edit", json.dumps(payload))
    registry.record_pending(operation)
    registry.commit_operation(operation.operation_id, current)


def _timer_for_intent(
    intent: TimerIntent,
    timers: Sequence[TimerRecord],
    index: "_TimerIndex | None" = None,
) -> TimerRecord | None:
    if intent.timer_id:
        exact = (
            index.find_by_timer_id(intent.timer_id)
            if index is not None
            else next((timer for timer in timers if timer.timer_id == intent.timer_id), None)
        )
        if exact is not None:
            return exact
    if intent.event is None:
        return None
    return index.find(intent.event) if index is not None else _timer_for_event(intent.event, timers)


class _TimerIndex:
    """Lookup by identity in O(1) without scanning the whole timer list.

    Index channel-scoped identities and candidate titles once per list.
    """

    def __init__(self, timers: Sequence[TimerRecord]) -> None:
        self._timers = timers
        self._by_event_id: dict[tuple[str, str], TimerRecord] = {}
        self._by_pdc: dict[tuple[str, str], TimerRecord] = {}
        # Keyed by channel and day, not by title: find() accepts a prefix, and a
        # title in the key made the lookup miss every entry.
        self._by_title: dict[tuple[str, object], list[TimerRecord]] = {}
        self.owners = TimerOwnerIndex(timers)
        for timer in timers:
            if timer.event_id:
                self._by_event_id.setdefault((timer.channel_id, timer.event_id), timer)
            if timer.pdc:
                self._by_pdc.setdefault((timer.channel_id, timer.pdc), timer)
            self._by_title.setdefault((timer.channel_id, timer.start.date()), []).append(timer)

    def find_by_timer_id(self, timer_id: str) -> TimerRecord | None:
        return self.owners.by_id(timer_id)

    def find_owner(self, owner: ManagedTimer) -> TimerRecord | None:
        return self.owners.find(owner)

    def find(self, event: EpgEvent) -> TimerRecord | None:
        if event.event_id:
            candidate = self._by_event_id.get((event.channel_id, event.event_id))
            if candidate is not None:
                return candidate
        if event.pdc:
            candidate = self._by_pdc.get((event.channel_id, event.pdc))
            if candidate is not None:
                return candidate
        wanted = normalize_title(event.title)
        if not wanted:
            return None
        # The same title airs back to back on documentary channels, so the
        # window alone cannot decide: take the closest start. Returning the
        # first timer inside three hours made the confirmation of a new add
        # register the neighbouring episode's timer.
        best: TimerRecord | None = None
        best_distance = 3 * 60 * 60
        for timer in self._by_title.get((event.channel_id, event.start.date()), ()):
            actual = normalize_title(timer.title)
            if not (actual == wanted or actual.startswith(wanted)):
                continue
            distance = abs((timer.start - event.start).total_seconds())
            if distance <= best_distance:
                best, best_distance = timer, distance
        return best


def _timer_for_event(event: EpgEvent, timers: Sequence[TimerRecord]) -> TimerRecord | None:
    return _TimerIndex(timers).find(event)


def _timer_for_operation(
    operation: TimerOperation,
    payload: dict[str, object],
    timers: Sequence[TimerRecord],
    *,
    exclude_baseline: bool = False,
) -> TimerRecord | None:
    if operation.action == "delete":
        timer_id = payload.get("timer_id")
        timer_guid = payload.get("timer_guid")
        matches = [
            timer for timer in timers
            if (timer_guid and timer.guid == timer_guid) or (timer_id and timer.timer_id == timer_id)
        ]
        return matches[0] if matches else None

    parts = operation.event_key.split("|", 2)
    channel_id = str(payload.get("channel_id") or (parts[0] if parts else ""))
    event_id = payload.get("event_id") or (parts[1] if len(parts) > 1 else "")
    pdc = payload.get("pdc") or (parts[2] if len(parts) > 2 else "")
    title = str(payload.get("title") or "")
    start_text = payload.get("start")
    try:
        start = datetime.fromisoformat(str(start_text)) if start_text else None
    except ValueError:
        start = None
    matches = []
    for timer in timers:
        if timer.channel_id != channel_id:
            continue
        identity_match = bool(event_id and timer.event_id == event_id) or bool(pdc and timer.pdc == pdc)
        signature_match = bool(
            title
            and normalize_title(timer.title).startswith(normalize_title(title))
            and start is not None
            and timer.start.date() == start.date()
            and abs((timer.start - start).total_seconds()) <= 3 * 60 * 60
        )
        if identity_match or signature_match:
            matches.append((timer, abs((timer.start - start).total_seconds()) if start else 0.0))
    if exclude_baseline:
        baseline = {
            (str(item.get("timer_id") or ""), str(item.get("timer_guid") or ""))
            for item in payload.get("preexisting_timer_refs", [])
            if isinstance(item, dict)
        }
        prior_ids = set(payload.get("prior_ids", ()))
        matches = [
            entry for entry in matches if entry[0].timer_id not in prior_ids
            and (entry[0].timer_id, entry[0].guid or "") not in baseline
        ]
    if not matches:
        return None
    # Prefer the exact identity even when a neighbouring airing starts closer.
    def rank(entry):
        timer, distance = entry
        return _slot_key_for(timer) != operation.event_key, distance

    winner = min(matches, key=rank)
    best = rank(winner)
    if sum(rank(entry) == best for entry in matches) != 1:
        return None
    return winner[0]


def _matches_window(timer: TimerRecord, payload: Mapping[str, object]) -> bool:
    """DVBMS can retain old EPG identifiers, but not a neighbour's time slot."""
    if timer.channel_id != payload.get("channel_id"):
        return False
    try:
        start = datetime.fromisoformat(str(payload["start"]))
        stop = datetime.fromisoformat(str(payload["stop"]))
        pre = timedelta(minutes=int(payload.get("pre_minutes", 0)))
        post = timedelta(minutes=int(payload.get("post_minutes", 0)))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return (timer.start, timer.stop) in ((start, stop), (start - pre, stop + post))


def _still_present(
    owner: ManagedTimer, timer_id: str, timers: Sequence[TimerRecord]
) -> bool:
    """Whether the timer that was just deleted is still in the list.

    Only the identity counts. A timer with the same signature records the same
    airing but is a different timer: deleting ours leaves the twin, and
    reporting that twin as "still present" failed the journal entry of a
    deletion that had worked.
    """
    guids = {guid for guid in (owner.timer_guid,) if guid}
    ids = {identifier for identifier in (owner.timer_id, timer_id) if identifier}
    return any(
        (timer.guid and timer.guid in guids) or (timer.timer_id and timer.timer_id in ids)
        for timer in timers
    )


def _slot_key_for(timer: TimerRecord) -> str:
    return f"{timer.channel_id}|{timer.event_id or ''}|{timer.pdc or ''}"


def _slot_is_running(timer: TimerRecord, now: datetime | None = None) -> bool:
    """True while the timer's slot covers this moment.

    The Media Server marks a capturing timer with `<Recording>-1</Recording>`;
    a parser that looked for `1` read every live recording as idle. The slot is
    the second witness: between start and stop a delete would cut a recording
    short, so such a timer waits for the next cycle.
    """
    moment = now or datetime.now().astimezone()
    start, stop = timer.start, timer.stop
    if (start.tzinfo is None) != (moment.tzinfo is None):
        # A naive value cannot be compared with an aware one; compare wall time.
        start, stop = start.replace(tzinfo=None), stop.replace(tzinfo=None)
        moment = moment.replace(tzinfo=None)
    return start <= moment < stop


def _slot_is_frozen(timer: TimerRecord, window_minutes: int) -> bool:
    """True when the timer's recording starts now or within the freeze window.

    The planner hands every cycle a fresh picture, and a late correction
    minutes before the start can no longer be undone: the recording would miss
    its beginning. Such a timer waits for the next cycle instead; new timers for
    a slot that has not started are unaffected, because adding cannot break one.
    """
    if window_minutes <= 0:
        return False
    moment = datetime.now().astimezone()
    start, stop = timer.start, timer.stop
    if (start.tzinfo is None) != (moment.tzinfo is None):
        start, stop = start.replace(tzinfo=None), stop.replace(tzinfo=None)
        moment = moment.replace(tzinfo=None)
    # A slot that already ended is history: it stays deletable, exactly as
    # before. Only what still runs or is about to start waits.
    return start <= moment + timedelta(minutes=window_minutes) and stop > moment


def _wall_time(value: datetime) -> datetime:
    """Local wall time, so a naive timer value and an aware clock compare."""
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def _stored_airing_stop(
    event_key: str, payloads: Mapping[str, dict[str, object]]
) -> datetime | None:
    """The end of the airing as it was stored with the timer, if it has one."""
    payload = payloads.get(event_key) or {}
    value = payload.get("stop")
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _may_still_record(
    current: TimerRecord,
    stored_stop: datetime | None,
    freeze_window_minutes: int,
    now: datetime | None = None,
    airing_stop: datetime | None = None,
) -> bool:
    """True while the timer can still be recording - a delete must wait.

    The Media Server's timer list marks a running capture with
    `<Recording>-1</Recording>`; the parser compared with `1` and read every live
    recording as idle, and a cleanup then deleted the running timer. The flag,
    the timer's own slot, the airing stored with the registry row and the plan's
    snapshot are all consulted: nothing is deleted before the latest known end
    plus the freeze window. A slot without any stored end counts as running.
    """
    if current.recording or _slot_is_running(current, now):
        return True
    moment = _wall_time(now or datetime.now().astimezone())
    # A timer that has not started cannot be recording; deleting it is safe.
    if moment < _wall_time(current.start):
        return False
    ends: list[datetime] = []
    if current.stop > current.start:
        ends.append(_wall_time(current.stop))
    if stored_stop is not None:
        ends.append(_wall_time(stored_stop))
    if airing_stop is not None:
        ends.append(_wall_time(airing_stop))
    if not ends:
        return True
    return moment < max(ends) + timedelta(minutes=max(0, freeze_window_minutes))


def _still_within_its_airing(
    owner: ManagedTimer,
    current: TimerRecord,
    payloads: Mapping[str, dict[str, object]],
    freeze_window_minutes: int,
    now: datetime | None = None,
    protected_until: Mapping[str, datetime] | None = None,
) -> bool:
    """The guard for a managed timer, with its stored airing as the witness.

    Three witnesses: the live timer's own slot, the airing stored with the
    registry row, and - when the caller passes it - the airing end from the
    plan's snapshot. The snapshot is independent of both, so a timer the media
    server reports wrongly (short slot, Recording=0) cannot be cut while the
    broadcast still runs.
    """
    return _may_still_record(
        current,
        _stored_airing_stop(owner.event_key, payloads),
        freeze_window_minutes,
        now,
        (protected_until or {}).get(owner.event_key),
    )


def _timer_for_owner(owner: ManagedTimer, timers: Sequence[TimerRecord]) -> TimerRecord | None:
    return TimerOwnerIndex(timers).find(owner)


class TimerOwnerIndex:
    """Resolve each identity tier independently, treating all aliases as one tier."""

    def __init__(self, timers: Sequence[TimerRecord]) -> None:
        self._by_guid: dict[str, list[TimerRecord]] = {}
        self._by_id: dict[str, list[TimerRecord]] = {}
        self._by_slot: dict[str, list[TimerRecord]] = {}
        self._by_signature: dict[str, list[TimerRecord]] = {}
        for timer in timers:
            if timer.guid:
                self._by_guid.setdefault(timer.guid, []).append(timer)
            if timer.timer_id:
                self._by_id.setdefault(timer.timer_id, []).append(timer)
            self._by_slot.setdefault(_slot_key_for(timer), []).append(timer)
            self._by_signature.setdefault(timer_signature(timer), []).append(timer)

    def by_id(self, timer_id: str) -> TimerRecord | None:
        hits = self._by_id.get(timer_id)
        return hits[0] if hits and len(hits) == 1 else None

    def _tiers(self, owner: ManagedTimer):
        yield self._by_guid.get(owner.timer_guid or "", ())
        yield self._by_id.get(owner.timer_id or "", ())
        yield self._by_slot.get(owner.event_key, ())
        if owner.event_aliases:
            yield [timer for key in set(owner.event_aliases) for timer in self._by_slot.get(key, ())]
        yield self._by_signature.get(owner.timer_signature, ())

    def find(self, owner: ManagedTimer) -> TimerRecord | None:
        return next((hits[0] for hits in self._tiers(owner) if len(hits) == 1), None)

    def claims(self, owners: Sequence[ManagedTimer]) -> tuple[dict[str, ManagedTimer], set[str]]:
        claimed: dict[str, ManagedTimer] = {}
        disputed: set[str] = set()
        for owner in owners:
            timer = self.find(owner)
            if timer is None:
                if any(self._tiers(owner)):
                    disputed.add(owner.event_key)
                continue
            previous = claimed.setdefault(timer.timer_id, owner)
            if previous != owner or self.by_id(timer.timer_id) is None:
                disputed.update((previous.event_key, owner.event_key))
        return {key: owner for key, owner in claimed.items() if owner.event_key not in disputed}, disputed


def _reusable_managed_timer(
    movie_key: str,
    owners: Sequence[ManagedTimer],
    index: "_TimerIndex",
    assigned_event_keys: set[str],
) -> tuple[ManagedTimer, TimerRecord] | None:
    for owner in owners:
        if owner.movie_key != movie_key or owner.event_key in assigned_event_keys:
            continue
        current = index.find_owner(owner)
        if current is not None:
            return owner, current
    return None


def _timer_needs_update(
    timer: TimerRecord, event: EpgEvent, options: TimerOptions
) -> bool:
    """Whether the recorded timer already describes this airing.

    DVBMS stores the padded window: the request sends pre/post minutes, and the
    timer comes back with them already applied. Comparing the raw event times
    marked every timer as stale, so each cycle rewrote the same set again.
    """
    expected_start = event.start - timedelta(minutes=options.pre_minutes)
    expected_stop = event.stop + timedelta(minutes=options.post_minutes)
    return (
        timer.channel_id != event.channel_id
        or timer.event_id != event.event_id
        or timer.pdc != event.pdc
        or timer.start != expected_start
        or timer.stop != expected_stop
        or normalize_title(timer.title) != normalize_title(event.title)
    )


def _event_key(event: EpgEvent) -> str:
    if event.event_id or event.pdc:
        return f"{event.channel_id}|{event.event_id or ''}|{event.pdc or ''}"
    return f"{event.channel_id}|{normalize_title(event.title)}|{event.start.isoformat()}"


def _event_payload(event: EpgEvent, movie_key: str, reason: str = "") -> dict[str, object]:
    return {
        "movie_key": movie_key,
        # Kept in the journal so the timer overview can explain an existing
        # timer long after the cycle that created it.
        "reason": reason,
        "event_aliases": [],
        "channel_id": event.channel_id,
        "event_id": event.event_id,
        "pdc": event.pdc,
        "title": event.title,
        "subtitle": event.subtitle,
        # The plot travels with the timer: months later the airing has left the
        # EPG snapshot, and the overview still has something to show.
        "description": event.description,
        "start": event.start.isoformat(),
        "stop": event.stop.isoformat(),
        # The release year, so a timer whose airing left the snapshot still
        # shows which film it is - two films can share a name.
        "year": event_info_line_and_year(event)[1],
    }


def verified_duplicates(
    live: Sequence[TimerRecord], registry: TimerRegistry, freeze_window_minutes: int,
    protected_until: Mapping[str, datetime] | None = None,
    projected_removed: set[str] | None = None,
) -> dict[str, tuple[TimerRecord, TimerRecord]]:
    """Only a pair of separately confirmed creations with a unique surviving owner."""
    groups: dict[str, list[TimerRecord]] = {}
    for timer in live:
        if timer.event_id or timer.pdc:
            groups.setdefault(_slot_key_for(timer), []).append(timer)
    pairs = {key: items for key, items in groups.items() if len(items) == 2}
    if not pairs:
        return {}
    proof = registry.confirmed_adds([timer for pair in pairs.values() for timer in pair])
    if not proof:
        return {}
    owners = registry.load_managed_timers()
    index = TimerOwnerIndex(live)
    managed, disputed = index.claims(owners)
    protected = {
        timer.timer_id for owner in owners if owner.event_key in disputed
        for hits in index._tiers(owner) for timer in hits
    }
    pending = set()
    for operation in registry.load_pending_operations():
        pending.add(operation.event_key)
        payload = json.loads(operation.payload_json)
        if payload.get("replace_event_key"):
            pending.add(payload["replace_event_key"])
    guids = Counter(timer.guid for timer in live)
    payloads = registry.load_operation_payloads()
    result = {}
    for key, pair in pairs.items():
        if key in pending or timer_signature(pair[0]) != timer_signature(pair[1]):
            continue
        if any(
            not t.guid or guids[t.guid] != 1 or index.by_id(t.timer_id) is None
            or (t.timer_id, t.guid) not in proof or t.timer_id in protected
            or (t.source or "").casefold() != "api" or t.stop <= t.start
            or _slot_is_frozen(t, freeze_window_minutes)
            or _may_still_record(
                t, _stored_airing_stop(key, payloads), freeze_window_minutes,
                airing_stop=(protected_until or {}).get(key),
            )
            for t in pair
        ):
            continue
        keeper, duplicate = pair if pair[0].timer_id in managed else reversed(pair)
        owner = managed.get(keeper.timer_id)
        if (
            owner is None or owner.status != "active" or owner.event_key != key
            or owner.timer_id != keeper.timer_id or owner.timer_guid != keeper.guid
            or duplicate.timer_id in managed or (projected_removed and keeper.timer_id in projected_removed)
        ):
            continue
        result[duplicate.timer_id] = (keeper, duplicate)
    return result


async def remove_verified_duplicates(
    client, registry: TimerRegistry, proposed: dict[str, tuple[TimerRecord, TimerRecord]],
    freeze_window_minutes: int, protected_until: Mapping[str, datetime] | None = None,
) -> tuple[int, list[str]]:
    """Revalidate both IDs and GUIDs before deleting; verify the keeper afterwards."""
    if not proposed:
        return 0, []
    fresh = verified_duplicates(await client.get_timers(), registry, freeze_window_minutes, protected_until)
    attempted = {}
    for timer_id, pair in proposed.items():
        if fresh.get(timer_id) != pair:
            continue
        attempted[timer_id] = pair
        try:
            await client.delete_timer(timer_id)
        except DvbmsError:
            pass  # A timed-out request may still have succeeded.
    if not attempted:
        return 0, []
    refreshed = await client.get_timers()
    final = TimerOwnerIndex(refreshed)
    present = {t.timer_id for t in refreshed}
    failed = [
        timer_id for timer_id, (keeper, _) in attempted.items()
        if timer_id in present or final.by_id(keeper.timer_id) != keeper
    ]
    return len(attempted) - len(failed), failed
