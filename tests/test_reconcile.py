from __future__ import annotations

import pytest

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from datetime import datetime

from avior_mediamanagement.domain import Decision, EpgEvent, TimerOptions, TimerRecord
from avior_mediamanagement.planner import DesiredTimerSet, TimerIntent
from avior_mediamanagement.dvbms import DvbmsError
from avior_mediamanagement.registry import ManagedTimer, TimerOperation, TimerRegistry, timer_signature
from avior_mediamanagement.reconcile import (
    TimerOwnerIndex,
    _TimerIndex,
    _timer_for_owner,
    delete_finished_timers,
    reconcile_timers,
)


def event(event_id: str = "event-1", pdc: str = "pdc-1", start: datetime | None = None) -> EpgEvent:
    start = start or datetime(2026, 10, 21, 20, 15)
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id=event_id,
        pdc=pdc,
        start=start,
        stop=start.replace(hour=21, minute=45),
        title="Alles gelogen",
        subtitle="Familienkomödie",
        description="",
        content_code=16,
        technical_tags=(),
        channel_name="ZDF HD (AC3,deu)",
    )


def timer(event_value: EpgEvent, timer_id: str = "41", source: str | None = None) -> TimerRecord:
    return TimerRecord(
        timer_id=timer_id,
        guid=f"{{guid-{timer_id}}}",
        channel_id=event_value.channel_id,
        event_id=event_value.event_id,
        pdc=event_value.pdc,
        start=event_value.start,
        stop=event_value.stop,
        title=event_value.title,
        source=source,
        recording=False,
    )


class StatefulDvbms:
    def __init__(self, timers=()) -> None:
        self.timers = list(timers)
        self.get_calls = 0
        self.add_calls = 0
        self.edit_calls = 0
        self.deleted_ids: list[str] = []

    async def get_timers(self):
        self.get_calls += 1
        return list(self.timers)

    async def add_timer(self, event_value, _options):
        self.add_calls += 1
        self.timers.append(timer(event_value, str(100 + self.add_calls)))

    async def edit_timer(self, timer_id, event_value, _options):
        self.edit_calls += 1
        self.timers = [
            timer(event_value, timer_id, current.source) if current.timer_id == timer_id else current
            for current in self.timers
        ]

    async def delete_timer(self, timer_id):
        self.deleted_ids.append(timer_id)
        self.timers = [current for current in self.timers if current.timer_id != timer_id]


def options() -> TimerOptions:
    return TimerOptions(2, 2, "Auto", 2, 50, "avior_transcode")


def add_intent(event_value: EpgEvent) -> TimerIntent:
    return TimerIntent(
        event_key=f"{event_value.channel_id}|{event_value.event_id}|{event_value.pdc}",
        movie_key="allesgelogen:2024",
        action="add",
        event=event_value,
        timer_id=None,
        reason="rule match",
    )


def test_reconciliation_add_is_idempotent_and_does_not_duplicate(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    client = StatefulDvbms()
    event_value = event()
    desired = DesiredTimerSet((add_intent(event_value),), (Decision(event_value, "allesgelogen:2024", "include", "rule", 1.0),))

    first = asyncio.run(reconcile_timers(client, registry, desired, options()))
    second = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert first.added == 1
    assert second.added == 0
    assert client.add_calls == 1
    assert len(client.timers) == 1
    assert len(registry.load_managed_timers()) == 1

def test_pending_add_is_recovered_from_live_timer_list_without_duplicate(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    event_value = event()
    current = timer(event_value, "41")
    pending = TimerOperation(
        "pending-add",
        "channel-1|event-1|pdc-1",
        "allesgelogen:2024",
        "add",
        json.dumps({"event_aliases": []}),
    )
    registry.record_pending(pending)
    client = StatefulDvbms([current])
    desired = DesiredTimerSet((add_intent(event_value),), ())

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert result.added == 0
    assert client.add_calls == 0
    assert len(registry.load_managed_timers()) == 1
    assert registry.load_pending_operations() == []


def test_managed_timer_is_edited_when_epg_identity_and_schedule_change(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    old_event = event()
    old_timer = timer(old_event)
    operation = TimerOperation(
        "seed",
        "channel-1|event-1|pdc-1",
        "allesgelogen:2024",
        "add",
        json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("seed", old_timer)
    client = StatefulDvbms([replace(old_timer, timer_id="88")])
    new_event = event("event-2", "pdc-2", datetime(2026, 10, 21, 20, 45))
    keep = TimerIntent(
        "channel-1|event-2|pdc-2",
        "allesgelogen:2024",
        "keep",
        new_event,
        "88",
        "same event after EPG update",
    )
    desired = DesiredTimerSet((keep,), ())

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert result.edited == 1
    assert result.added == 0
    assert client.edit_calls == 1
    assert client.add_calls == 0
    assert client.timers[0].event_id == "event-2"


def test_obsolete_managed_timer_is_deleted_but_manual_timer_is_preserved(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    managed_event = event()
    managed = timer(managed_event, "41")
    manual = timer(event("manual-event", "manual-pdc", datetime(2026, 10, 22, 20, 15)), "42", "Manual")
    operation = TimerOperation("seed", "channel-1|event-1|pdc-1", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", managed)
    client = StatefulDvbms([managed, manual])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 1
    assert client.deleted_ids == ["41"]
    assert [current.timer_id for current in client.timers] == ["42"]
    assert registry.load_managed_timers() == []


def _managed_timer_with_airing(tmp_path, moment: datetime, live_stop: datetime):
    """One managed timer whose stored airing ends 70 minutes after now."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    live = replace(timer(event()), start=moment - timedelta(minutes=20), stop=live_stop)
    payload = json.dumps(
        {
            "movie_key": "allesgelogen:2024",
            "start": (moment - timedelta(minutes=22)).isoformat(),
            "stop": (moment + timedelta(minutes=70)).isoformat(),
            "reason": "rule match",
        }
    )
    operation = TimerOperation(
        "seed", "channel-1|event-1|pdc-1", "allesgelogen:2024", "add", payload
    )
    registry.record_pending(operation)
    registry.commit_operation("seed", live)
    return registry, live


def test_a_running_timer_is_not_deleted_while_its_airing_runs(tmp_path) -> None:
    """DVBMS shrinks the slot of a running timer; the stored airing decides."""
    moment = datetime.now().replace(second=0, microsecond=0)
    registry, live = _managed_timer_with_airing(
        tmp_path, moment, moment - timedelta(minutes=1)
    )
    client = StatefulDvbms([live])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert client.deleted_ids == []
    assert result.deleted == 0
    assert [owner.event_key for owner in registry.load_managed_timers()] == [
        "channel-1|event-1|pdc-1"
    ]


def test_a_delete_waits_for_the_airing_the_plan_still_knows(tmp_path) -> None:
    """Incident 30 Nov: the server reported a slot that had ended, the plan's
    snapshot knew the broadcast ran until 15:31 - the recording must not be cut."""
    moment = datetime.now().replace(second=0, microsecond=0)
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    live = replace(
        timer(event()),
        start=moment - timedelta(minutes=16),
        stop=moment - timedelta(minutes=31),
    )
    operation = TimerOperation("seed", "channel-1|event-1|pdc-1", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live)
    client = StatefulDvbms([live])
    protected = {"channel-1|event-1|pdc-1": moment + timedelta(minutes=76)}

    result = asyncio.run(
        reconcile_timers(
            client,
            registry,
            DesiredTimerSet((), ()),
            options(),
            protected_until=protected,
        )
    )
    assert client.deleted_ids == []
    assert result.deleted == 0

    deleted = asyncio.run(
        delete_finished_timers(client, registry, moment, protected_until=protected)
    )
    assert deleted == 0
    assert client.deleted_ids == []


def test_finished_timer_cleanup_leaves_a_running_recording(tmp_path) -> None:
    """The housekeeping pass must not trust a slot that ended while recording."""
    moment = datetime.now().replace(second=0, microsecond=0)
    registry, live = _managed_timer_with_airing(
        tmp_path, moment, moment - timedelta(minutes=1)
    )
    client = StatefulDvbms([live])

    deleted = asyncio.run(delete_finished_timers(client, registry, moment))

    assert deleted == 0
    assert client.deleted_ids == []


def test_a_timer_is_deleted_once_its_airing_and_the_window_passed(tmp_path) -> None:
    """No leak: after the stored end plus the window the timer goes."""
    moment = datetime.now().replace(second=0, microsecond=0)
    registry, live = _managed_timer_with_airing(
        tmp_path, moment - timedelta(minutes=200), moment - timedelta(minutes=181)
    )
    client = StatefulDvbms([live])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 1
    assert client.deleted_ids == [live.timer_id]


def test_an_unowned_duplicate_with_an_impossible_slot_is_kept(tmp_path) -> None:
    """The duplicate cleanup also must not trust a slot that cannot be true."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    moment = datetime.now().replace(second=0, microsecond=0)
    start = moment - timedelta(minutes=20)
    managed_event = replace(event(), start=start, stop=start + timedelta(minutes=90))
    managed = timer(managed_event, "41")
    operation = TimerOperation(
        "seed", "channel-1|event-1|pdc-1", "allesgelogen:2024", "add",
        json.dumps({"reason": "rule match"}),
    )
    registry.record_pending(operation)
    registry.commit_operation("seed", managed)
    # An API twin of the same broadcast that reports start == stop.
    twin = replace(
        timer(managed_event, "77", "API"),
        start=start,
        stop=start,
    )
    client = StatefulDvbms([managed, twin])
    keep = TimerIntent(
        "channel-1|event-1|pdc-1", "allesgelogen:2024", "keep", managed_event, "41",
        "already scheduled",
    )

    result = asyncio.run(
        reconcile_timers(client, registry, DesiredTimerSet((keep,), ()), options())
    )

    assert "77" not in client.deleted_ids
    assert result.deleted == 0


def test_the_reason_purge_leaves_a_running_recording(tmp_path) -> None:
    """A manual purge must not stop a recording either."""
    from avior_mediamanagement.reconcile import _delete_owned_timer

    moment = datetime.now().replace(second=0, microsecond=0)
    registry, live = _managed_timer_with_airing(
        tmp_path, moment, moment - timedelta(minutes=1)
    )
    owner = registry.load_managed_timers()[0]
    client = StatefulDvbms([live])

    removed = asyncio.run(_delete_owned_timer(client, registry, owner))

    assert removed is False
    assert client.deleted_ids == []

def test_manual_timer_for_same_event_suppresses_add_without_adoption(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    event_value = event()
    manual = timer(event_value, "55", "Manual")
    client = StatefulDvbms([manual])
    desired = DesiredTimerSet((add_intent(event_value),), ())

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert result.added == 0
    assert client.add_calls == 0
    assert client.timers == [manual]
    assert registry.load_managed_timers() == []

def test_obsolete_timer_is_reused_for_new_airing_of_same_movie(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    old_event = event()
    old_timer = timer(old_event, "41")
    operation = TimerOperation("seed", "channel-1|event-1|pdc-1", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", old_timer)
    client = StatefulDvbms([old_timer])
    replacement = event("event-23", "pdc-23", datetime(2026, 10, 23, 20, 15))
    desired = DesiredTimerSet((add_intent(replacement),), ())

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert result.edited == 1
    assert result.added == 0
    assert client.edit_calls == 1
    assert client.add_calls == 0
    assert len(client.timers) == 1
    assert client.timers[0].event_id == "event-23"
    assert [managed.event_key for managed in registry.load_managed_timers()] == [
        "channel-1|event-23|pdc-23"
    ]


def test_many_adds_confirm_against_one_timer_pull(tmp_path) -> None:
    """Adding N episodes must not cost N timer transfers.

    Confirming an add needs the refreshed timer list. Doing that per add made a
    cycle with new episodes spend minutes in transfers alone, so the adds are
    submitted first and confirmed together.
    """
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    client = StatefulDvbms()
    intents = []
    decisions = []
    for index in range(5):
        airing = replace(
            event(event_id=f"event-{index}", pdc=f"pdc-{index}"),
            title=f"Film {index}",
            start=datetime(2026, 10, 21 + index, 20, 15),
        )
        key = f"film-{index}:2024"
        intents.append(replace(add_intent(airing), movie_key=key))
        decisions.append(Decision(airing, key, "include", "rule", 1.0))

    report = asyncio.run(
        reconcile_timers(client, registry, DesiredTimerSet(tuple(intents), tuple(decisions)), options())
    )

    assert report.added == 5
    assert client.add_calls == 5
    # One pull to open the cycle plus one to confirm the whole batch.
    assert client.get_calls == 2


@pytest.mark.slow
def test_the_registry_is_not_read_once_per_intent(tmp_path) -> None:
    """A cycle reads the managed timers once, not per intent.

    The registry lives on the state volume and every read opens the SQLite
    file. Reading it inside the intent loop made a cycle with hundreds of
    keeps spend its time on I/O that never changed.
    """
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    client = StatefulDvbms()
    intents = []
    decisions = []
    for index in range(20):
        airing = replace(
            event(event_id=f"event-{index}", pdc=f"pdc-{index}"),
            title=f"Film {index}",
            start=datetime(2026, 10, 21, 20, 15) + timedelta(days=index),
        )
        key = f"film-{index}:2024"
        intents.append(replace(add_intent(airing), movie_key=key))
        decisions.append(Decision(airing, key, "include", "rule", 1.0))

    reads = {"count": 0}
    original = registry.load_managed_timers

    def counting_read():
        reads["count"] += 1
        return original()

    registry.load_managed_timers = counting_read  # type: ignore[method-assign]
    asyncio.run(
        reconcile_timers(client, registry, DesiredTimerSet(tuple(intents), tuple(decisions)), options())
    )

    assert client.add_calls == 20
    assert reads["count"] <= 5


def test_a_correctly_padded_timer_is_not_rewritten(tmp_path) -> None:
    """A managed timer that already matches the airing must stay untouched.

    DVBMS records the padded window: the request sends pre/post minutes and the
    timer comes back with them applied. Comparing the raw event times marked
    every timer stale, so each cycle rewrote the whole managed set again -- 341
    edits every run on the live install.
    """
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    airing = event()
    padded = replace(
        timer(airing, "60"),
        start=airing.start - timedelta(minutes=2),
        stop=airing.stop + timedelta(minutes=2),
    )
    operation = TimerOperation(
        "seed",
        "channel-1|event-1|pdc-1",
        "allesgelogen:2024",
        "add",
        json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("seed", padded)

    client = StatefulDvbms([padded])
    intent = replace(add_intent(airing), action="keep")
    desired = DesiredTimerSet(
        (intent,),
        (Decision(airing, "allesgelogen:2024", "include", "rule", 1.0),),
    )

    report = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert report.edited == 0
    assert report.skipped == 1
    assert client.edit_calls == 0


class RejectingAdds(StatefulDvbms):
    """Every timeradd fails the way an empty DVBMS response does."""

    async def add_timer(self, event_value, _options):
        self.add_calls += 1
        raise DvbmsError(
            "DVBMS returned invalid XML for /api/timeradd.html: "
            "ParseError('no element found: line 1, column 0')"
        )


def test_a_dead_add_endpoint_stops_the_cycle(tmp_path):
    """A broken write endpoint must not be retried for every remaining intent."""
    registry = TimerRegistry(tmp_path / "registry.sqlite")
    airings = [event(event_id=f"event-{index}") for index in range(20)]
    intents = tuple(add_intent(value) for value in airings)
    desired = DesiredTimerSet(
        intents,
        tuple(Decision(value, f"film-{index}", "include", "rule", 1.0) for index, value in enumerate(airings)),
    )

    client = RejectingAdds([])

    with pytest.raises(DvbmsError) as error:
        asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert client.add_calls == 8
    assert "rejected 8 timer additions in a row" in str(error.value)


def test_obsolete_timers_are_deleted_with_two_list_reads(tmp_path) -> None:
    """One snapshot before and one after the batch, not three per timer.

    Seven hundred obsolete timers used to cost two thousand transfers of the
    full timer list.
    """
    registry = TimerRegistry(tmp_path / "registry.sqlite")
    airings = [replace(event(event_id=f"event-{index}"), title=f"Film {index}") for index in range(3)]
    client = StatefulDvbms([timer(value, timer_id=str(100 + index)) for index, value in enumerate(airings)])

    for index, value in enumerate(airings):
        operation = TimerOperation(
            operation_id=f"seed-{index}",
            event_key=f"{value.channel_id}|{value.event_id}|{value.pdc}",
            movie_key=f"film-{index}",
            action="add",
            payload_json=json.dumps({"reason": "rule"}),
        )
        registry.record_pending(operation)
        registry.commit_operation(operation.operation_id, timer(value, timer_id=str(100 + index)))

    before = client.get_calls
    report = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert report.deleted == 3
    # One read in reconcile_timers' open phase plus the two of the batch.
    assert client.get_calls - before <= 3
    assert registry.load_managed_timers() == []


def test_the_closest_airing_wins_when_a_title_runs_back_to_back() -> None:
    """Three episodes of one title on one day: the add must not confirm the wrong one.

    Documentary channels air the same series in a block, so a three-hour window
    matched the neighbour. The confirmation then registered that timer and left
    the newly created one unowned, where it looked like a foreign timer.
    """
    from avior_mediamanagement.reconcile import _TimerIndex, _timer_for_operation

    channel = "channel-1"
    title = "Murderous History - Rätsel"
    start = datetime(2026, 10, 26, 12, 45)

    def timer(timer_id: str, minutes: int) -> TimerRecord:
        begin = start + timedelta(minutes=minutes)
        return TimerRecord(
            timer_id=timer_id,
            guid=f"{{guid-{timer_id}}}",
            channel_id=channel,
            event_id=None,
            pdc=None,
            start=begin,
            stop=begin + timedelta(minutes=45),
            title=title,
            source=None,
            recording=False,
        )

    timers = [timer("399249", 0), timer("399250", 45), timer("399251", 90)]
    wanted = EpgEvent(
        channel_id=channel,
        epg_id="epg-1",
        event_id="10552",
        pdc=None,
        start=start + timedelta(minutes=92),
        stop=start + timedelta(minutes=137),
        title=title,
        subtitle="",
        description="",
        content_code=16,
        technical_tags=(),
    )

    assert _TimerIndex(timers).find(wanted).timer_id == "399251"

    operation = TimerOperation("op-1", "channel-1|10552|", "murderoushistory", "add", "{}")
    payload = {"channel_id": channel, "title": title, "start": wanted.start.isoformat()}

    assert _timer_for_operation(operation, payload, timers).timer_id == "399251"


def test_a_delete_that_times_out_but_takes_effect_is_not_a_conflict(tmp_path) -> None:
    """DVBMS answers late after a large batch; the refreshed list decides."""
    import asyncio
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.reconcile import _delete_owned_timers
    from avior_mediamanagement.registry import TimerOperation, TimerRegistry

    registry = TimerRegistry(tmp_path / "state" / "timer-registry.sqlite")
    owner_timer = TimerRecord(
        timer_id="41",
        guid="{g}",
        channel_id="c",
        event_id="e",
        pdc="p",
        start=datetime(2026, 11, 1, 2, 48),
        stop=datetime(2026, 11, 1, 4, 18),
        title="Legendäre Zugabenteuer",
        source="API",
        recording=False,
    )
    registry.record_pending(
        TimerOperation(
            operation_id="op-1",
            event_key="c|e|p",
            movie_key="legendärezugabenteuer",
            action="add",
            payload_json="{}",
        )
    )
    registry.commit_operation("op-1", owner_timer)

    class LateClient:
        def __init__(self) -> None:
            self.deleted = False

        async def get_timers(self):
            # First read sees the timer, the refreshed read finds it gone.
            return [owner_timer] if not self.deleted else []

        async def delete_timer(self, timer_id):
            self.deleted = True
            raise TimeoutError("ReadTimeout('')")

    deleted, failed, conflicts = asyncio.run(
        _delete_owned_timers(
            LateClient(),
            registry,
            registry.load_managed_timers(),
        )
    )

    assert (deleted, failed, conflicts) == (1, [], [])
    assert registry.load_managed_timers() == []


def test_a_delete_that_really_failed_keeps_the_conflict(tmp_path) -> None:
    import asyncio
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.reconcile import _delete_owned_timers
    from avior_mediamanagement.registry import TimerOperation, TimerRegistry

    registry = TimerRegistry(tmp_path / "state" / "timer-registry.sqlite")
    owner_timer = TimerRecord(
        timer_id="41",
        guid="{g}",
        channel_id="c",
        event_id="e",
        pdc="p",
        start=datetime(2026, 11, 1, 2, 48),
        stop=datetime(2026, 11, 1, 4, 18),
        title="Legendäre Zugabenteuer",
        source="API",
        recording=False,
    )
    registry.record_pending(
        TimerOperation(
            operation_id="op-1",
            event_key="c|e|p",
            movie_key="legendärezugabenteuer",
            action="add",
            payload_json="{}",
        )
    )
    registry.commit_operation("op-1", owner_timer)

    class DeadClient:
        async def get_timers(self):
            return [owner_timer]

        async def delete_timer(self, timer_id):
            raise TimeoutError("ReadTimeout('')")

    deleted, failed, conflicts = asyncio.run(
        _delete_owned_timers(DeadClient(), registry, registry.load_managed_timers())
    )

    assert deleted == 0
    assert len(failed) == 1
    assert conflicts and "ReadTimeout" in conflicts[0]
    assert len(registry.load_managed_timers()) == 1


@pytest.mark.slow
def test_deletes_run_in_parallel_when_asked(tmp_path) -> None:
    """DVBMS costs ~0.8 s per delete; four at once cut the cleanup time."""
    import asyncio
    import time
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.reconcile import _delete_owned_timers
    from avior_mediamanagement.registry import TimerOperation, TimerRegistry

    def build(count: int) -> tuple[TimerRegistry, list[TimerRecord]]:
        registry = TimerRegistry(tmp_path / f"state-{count}-{time.time_ns()}" / "timer-registry.sqlite")
        timers = []
        for index in range(count):
            timer = TimerRecord(
                timer_id=str(100 + index),
                guid=f"{{g{index}}}",
                channel_id="c",
                event_id=f"e{index}",
                pdc=f"p{index}",
                start=datetime(2026, 11, 1, 2, 48),
                stop=datetime(2026, 11, 1, 4, 18),
                title=f"Folge {index}",
                source="API",
                recording=False,
            )
            registry.record_pending(
                TimerOperation(
                    operation_id=f"op-{index}",
                    event_key=f"c|e{index}|p{index}",
                    movie_key="serie",
                    action="add",
                    payload_json="{}",
                )
            )
            registry.commit_operation(f"op-{index}", timer)
            timers.append(timer)
        return registry, timers

    class SlowClient:
        def __init__(self) -> None:
            self.gone: set[str] = set()
            self.active = 0
            self.peak = 0

        async def get_timers(self):
            return [timer for timer in timers if timer.timer_id not in self.gone]

        async def delete_timer(self, timer_id):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.05)
            self.gone.add(timer_id)
            self.active -= 1

    timers: list[TimerRecord] = []
    registry, timers = build(8)

    client = SlowClient()
    started = time.perf_counter()
    deleted, failed, conflicts = asyncio.run(
        _delete_owned_timers(client, registry, registry.load_managed_timers(), parallel=4)
    )
    elapsed = time.perf_counter() - started

    assert (deleted, failed, conflicts) == (8, [], [])
    assert client.peak > 1, "deletes did not overlap"
    assert elapsed < 8 * 0.05, f"still sequential: {elapsed:.2f} s"


@pytest.mark.slow
def test_deletes_stay_sequential_with_parallel_one(tmp_path) -> None:
    import asyncio
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.reconcile import _delete_owned_timers
    from avior_mediamanagement.registry import TimerOperation, TimerRegistry

    registry = TimerRegistry(tmp_path / "state" / "timer-registry.sqlite")
    timers = []
    for index in range(4):
        timer = TimerRecord(
            timer_id=str(200 + index),
            guid=f"{{s{index}}}",
            channel_id="c",
            event_id=f"e{index}",
            pdc=f"p{index}",
            start=datetime(2026, 11, 1, 2, 48),
            stop=datetime(2026, 11, 1, 4, 18),
            title=f"Folge {index}",
            source="API",
            recording=False,
        )
        registry.record_pending(
            TimerOperation(
                operation_id=f"op-{index}",
                event_key=f"c|e{index}|p{index}",
                movie_key="serie",
                action="add",
                payload_json="{}",
            )
        )
        registry.commit_operation(f"op-{index}", timer)
        timers.append(timer)

    class SlowClient:
        def __init__(self) -> None:
            self.gone: set[str] = set()
            self.active = 0
            self.peak = 0

        async def get_timers(self):
            return [timer for timer in timers if timer.timer_id not in self.gone]

        async def delete_timer(self, timer_id):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.02)
            self.gone.add(timer_id)
            self.active -= 1

    client = SlowClient()
    deleted, _failed, conflicts = asyncio.run(
        _delete_owned_timers(client, registry, registry.load_managed_timers(), parallel=1)
    )

    assert (deleted, conflicts) == (4, [])
    assert client.peak == 1, "parallel=1 must stay sequential"


def test_a_deleted_timer_is_gone_even_when_a_twin_records_the_same_airing(
    tmp_path,
) -> None:
    """Two timers for one airing: deleting ours must not report a conflict."""
    import asyncio
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.reconcile import _delete_owned_timers
    from avior_mediamanagement.registry import TimerOperation, TimerRegistry

    registry = TimerRegistry(tmp_path / "state" / "timer-registry.sqlite")
    ours = TimerRecord(
        timer_id="401308",
        guid="{ours}",
        channel_id="c",
        event_id="16967",
        pdc="646464",
        start=datetime(2026, 11, 19, 20, 58),
        stop=datetime(2026, 11, 19, 21, 47),
        title="mareTV",
        source="API",
        recording=False,
    )
    # The same airing, recorded by a timer this service did not create.
    twin = TimerRecord(
        timer_id="401307",
        guid="{twin}",
        channel_id="c",
        event_id="16967",
        pdc="646464",
        start=datetime(2026, 11, 19, 20, 58),
        stop=datetime(2026, 11, 19, 21, 47),
        title="mareTV",
        source="API",
        recording=False,
    )
    registry.record_pending(
        TimerOperation(
            operation_id="op-add",
            event_key="c|16967|646464",
            movie_key="maretv",
            action="add",
            payload_json="{}",
        )
    )
    registry.commit_operation("op-add", ours)

    class Client:
        def __init__(self) -> None:
            self.timers = [ours, twin]
            self.deleted: list[str] = []

        async def get_timers(self):
            return list(self.timers)

        async def delete_timer(self, timer_id):
            self.deleted.append(timer_id)
            self.timers = [timer for timer in self.timers if timer.timer_id != timer_id]

    client = Client()
    deleted, failed, conflicts = asyncio.run(
        _delete_owned_timers(client, registry, registry.load_managed_timers(), 1)
    )

    assert client.deleted == ["401308"]
    assert (deleted, failed, conflicts) == (1, [], [])
    assert registry.load_pending_operations() == []


def test_a_timer_inside_its_slot_is_never_deleted(tmp_path) -> None:
    """DVBMS reported the timer as not recording; the slot still protects it."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    running = event("event-now", "pdc-now", now - timedelta(minutes=5))
    live_timer = timer(running, "77")
    live_timer = replace(live_timer, stop=now + timedelta(minutes=40))
    lived = event("event-now", "pdc-now", now - timedelta(minutes=5))
    lived = replace(lived, stop=now + timedelta(minutes=40))

    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-now|pdc-now", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)
    client = StatefulDvbms([live_timer])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 0
    assert client.deleted_ids == []
    assert [current.timer_id for current in client.timers] == ["77"]


def test_a_timer_whose_slot_has_ended_is_deleted(tmp_path) -> None:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    past = event("event-past", "pdc-past", now - timedelta(hours=3))
    past = replace(past, stop=now - timedelta(hours=1))
    old_timer = timer(past, "78")
    old_timer = replace(old_timer, stop=now - timedelta(hours=1))

    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-past|pdc-past", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", old_timer)
    client = StatefulDvbms([old_timer])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 1
    assert client.deleted_ids == ["78"]


def test_an_edit_never_touches_a_timer_inside_its_slot(tmp_path) -> None:
    """An edit restarts the timer; while the slot runs that cuts a recording."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    live_event = event("event-now", "pdc-now", now - timedelta(minutes=5))
    live_event = replace(live_event, stop=now + timedelta(minutes=40))
    live_timer = replace(timer(live_event, "79"), stop=now + timedelta(minutes=40))

    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-now|pdc-now", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)

    later = event("event-later", "pdc-later", now + timedelta(hours=6))
    client = StatefulDvbms([live_timer])
    desired = DesiredTimerSet((add_intent(later),), ())

    asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert client.edit_calls == 0
    assert client.add_calls == 1
    # The running timer is left alone; the new airing gets a timer of its own.
    ids = [current.timer_id for current in client.timers]
    assert ids[0] == "79" and len(ids) == 2

def _soon_and_far_apart(now):
    """A timer that starts inside the window and one that starts much later."""
    from datetime import timezone

    moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    soon = event("event-soon", "pdc-soon", moment + timedelta(minutes=10))
    soon = replace(soon, stop=moment + timedelta(minutes=10, hours=1))
    far = event("event-far", "pdc-far", moment + timedelta(hours=6))
    return soon, far


def test_a_timer_starting_inside_the_window_is_not_edited(tmp_path) -> None:
    """A correction minutes before the start wrecks the coming recording."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    soon, _far = _soon_and_far_apart(now)
    # The EPG moved the airing 5 minutes - normally a reason to rewrite.
    moved = replace(soon, start=soon.start + timedelta(minutes=5))

    live_timer = timer(soon, "80")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-soon|pdc-soon", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)

    client = StatefulDvbms([live_timer])
    desired = DesiredTimerSet((add_intent(moved),), ())

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert client.edit_calls == 0
    assert result.frozen == 1
    assert [current.timer_id for current in client.timers] == ["80"]


def test_a_timer_starting_inside_the_window_is_not_deleted(tmp_path) -> None:
    """An obsolete timer waits for the next cycle once its start is close."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    soon, _far = _soon_and_far_apart(now)

    live_timer = timer(soon, "81")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-soon|pdc-soon", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)
    client = StatefulDvbms([live_timer])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 0
    assert client.deleted_ids == []


def test_a_timer_outside_the_window_is_adjusted_normally(tmp_path) -> None:
    """Everything later than the window follows the plan as before."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    _soon, far = _soon_and_far_apart(now)

    live_timer = timer(far, "82")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-far|pdc-far", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)
    client = StatefulDvbms([live_timer])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert result.deleted == 1
    assert client.deleted_ids == ["82"]


def test_the_freeze_window_can_be_turned_off(tmp_path) -> None:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).astimezone()
    soon, _far = _soon_and_far_apart(now)

    live_timer = timer(soon, "83")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("seed", "channel-1|event-soon|pdc-soon", "allesgelogen:2024", "add", "{}")
    registry.record_pending(operation)
    registry.commit_operation("seed", live_timer)
    client = StatefulDvbms([live_timer])

    result = asyncio.run(
        reconcile_timers(
            client, registry, DesiredTimerSet((), ()), options(), freeze_window_minutes=0
        )
    )

    assert result.deleted == 1


def test_finished_timers_are_deleted_before_the_next_plan(tmp_path) -> None:
    """A timer that ended at noon must not wait for the evening cycle."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    ended = replace(
        event(),
        start=datetime(2027, 10, 21, 13, 58),
        stop=datetime(2027, 10, 21, 15, 32),
    )
    later = replace(
        event(),
        event_id="event-later",
        pdc="pdc-later",
        start=datetime(2027, 10, 22, 20, 15),
        stop=datetime(2027, 10, 22, 21, 45),
    )
    client = StatefulDvbms()
    desired = DesiredTimerSet(
        (add_intent(ended), add_intent(later)),
        (Decision(ended, "allesgelogen:2024", "include", "rule", 1.0),),
    )
    asyncio.run(reconcile_timers(client, registry, desired, options()))
    assert len(client.timers) == 2

    removed = asyncio.run(
        delete_finished_timers(client, registry, datetime(2027, 10, 21, 16, 30))
    )

    assert removed == 1
    assert len(client.timers) == 1
    assert client.timers[0].start == later.start
    assert len(registry.load_managed_timers()) == 1

@pytest.mark.parametrize("delivered", [True, False])
def test_creation_evidence_requires_a_successful_add_and_survives_restart(tmp_path, delivered):
    class Adding(StatefulDvbms):
        async def add_timer(self, airing, opts):
            self.timers.append(timer(airing, "41", "API"))
            if not delivered:
                raise DvbmsError("no response")

    path = tmp_path / "registry.sqlite"
    desired = DesiredTimerSet((add_intent(event()),), ())
    asyncio.run(reconcile_timers(Adding(), TimerRegistry(path), desired, options()))
    assert TimerRegistry(path).confirmed_adds([timer(event())]) == ({("41", "{guid-41}")} if delivered else set())


def test_an_api_source_alone_never_proves_the_second_timer_is_ours(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    event_value = replace(
        event(),
        start=datetime(2027, 10, 21, 20, 15),
        stop=datetime(2027, 10, 21, 21, 45),
    )
    client = StatefulDvbms()
    desired = DesiredTimerSet(
        (add_intent(event_value),),
        (Decision(event_value, "allesgelogen:2024", "include", "rule", 1.0),),
    )
    asyncio.run(reconcile_timers(client, registry, desired, options()))
    assert len(client.timers) == 1

    # DVBMS answered late and holds the same broadcast twice.
    stray = timer(event_value, "999", source="API")
    client.timers.append(stray)

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert len(client.timers) == 2 and not client.deleted_ids
    assert result.deleted == 0


@pytest.mark.parametrize("problem", [None, "manual", "recording", "changed_guid", "other_window",
                                     "pending", "lost_keeper", "frozen", "no_keeper_proof"])
def test_duplicate_cleanup_requires_two_confirmed_adds_and_a_stable_keeper(tmp_path, problem):
    start = datetime.now().replace(second=0, microsecond=0) + timedelta(
        minutes=10 if problem == "frozen" else 1440)
    airing = replace(event(), start=start, stop=start + timedelta(minutes=45))
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    original = replace(timer(airing, "41", "API"), start=start - timedelta(minutes=2),
                       stop=airing.stop + timedelta(minutes=2))
    twin = replace(original, timer_id="42", guid="{other}")
    intent = replace(add_intent(airing), action="keep", timer_id="41")
    for record in (twin, original):
        registry.record_pending(TimerOperation(record.timer_id, intent.event_key, intent.movie_key, "add", "{}"))
        registry.commit_operation(record.timer_id, record, confirmed_add=(
            record is twin or problem != "no_keeper_proof"
        ))
    if problem == "manual":
        twin = replace(twin, source="Manual")
    elif problem == "recording":
        original = replace(original, recording=True)
    elif problem == "changed_guid":
        twin = replace(twin, guid="{changed}")
    elif problem == "other_window":
        twin = replace(twin, stop=twin.stop + timedelta(minutes=30))
    elif problem == "pending":
        registry.record_pending(TimerOperation("pending", intent.event_key, intent.movie_key, "edit", "{}"))

    class Refresh(StatefulDvbms):
        async def get_timers(self):
            if problem == "lost_keeper" and self.get_calls:
                self.timers = [twin]
            return await super().get_timers()

    client = Refresh([twin, original])
    desired = DesiredTimerSet((intent,), ())
    result = asyncio.run(reconcile_timers(client, registry, desired, options(), dry_run=problem=="pending"))
    assert client.deleted_ids == ([] if problem else ["42"])
    assert result.deleted == (0 if problem else 1)
    assert registry.load_managed_timers()[0].timer_id == "41"


def test_a_manual_timer_for_the_same_broadcast_is_left_alone(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    event_value = replace(
        event(),
        start=datetime(2027, 10, 21, 20, 15),
        stop=datetime(2027, 10, 21, 21, 45),
    )
    client = StatefulDvbms()
    desired = DesiredTimerSet(
        (add_intent(event_value),),
        (Decision(event_value, "allesgelogen:2024", "include", "rule", 1.0),),
    )
    asyncio.run(reconcile_timers(client, registry, desired, options()))
    manual = timer(event_value, "manual-1", source=None)
    client.timers.append(manual)

    asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert "manual-1" in [current.timer_id for current in client.timers]

# --- Unique timer ownership (plan section 1) --------------------------------
#
# A managed row may refer to its live timer through a GUID, a timer id, the
# current event key, any historical alias or - last - a unique signature. A
# tier with more than one candidate never decides the match, and no resolution
# picks a candidate by the order of the aliases.

_RETIRED_GUID = "{guid-40}"
_STALE_SIGNATURE = "channel-1|long retired airing|2001-01-01T20:00:00|2001-01-01T21:30:00"
_LATE = datetime(2026, 10, 21, 22, 0)


def _slot(event_id: str, pdc: str) -> str:
    return f"channel-1|{event_id}|{pdc}"


def _live(timer_id: str, event_id: str, pdc: str, start: datetime | None = None) -> TimerRecord:
    return timer(event(event_id=event_id, pdc=pdc, start=start), timer_id)


def _owner(**overrides) -> ManagedTimer:
    base = ManagedTimer(
        event_key=_slot("event-1", "pdc-1"),
        movie_key="allesgelogen:2024",
        timer_signature=timer_signature(timer(event())),
        timer_guid="{guid-41}",
        timer_id="41",
        event_aliases=(),
        status="active",
    )
    return replace(base, **overrides)


def _resolved(timers, owner):
    """The three owner lookups must always agree on the same timer object."""
    direct = _timer_for_owner(owner, timers)
    assert _TimerIndex(timers).find_owner(owner) is direct
    assert TimerOwnerIndex(timers).find(owner) is direct
    return direct


@pytest.mark.parametrize(
    "timers, owner, expected_id",
    [
        # A GUID outranks a slot key that two live timers share.
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("42", "event-1", "pdc-1")],
            _owner(timer_id=None, timer_signature=_STALE_SIGNATURE),
            "41",
            id="guid-beats-ambiguous-slot",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=_RETIRED_GUID,
                timer_id="50",
                event_key=_slot("event-9", "pdc-9"),
                timer_signature=_STALE_SIGNATURE,
            ),
            "50",
            id="timer-id",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=_RETIRED_GUID,
                timer_id="999",
                event_key=_slot("event-2", "pdc-2"),
                timer_signature=_STALE_SIGNATURE,
            ),
            "50",
            id="current-slot-key",
        ),
        # Only one alias matches live; both orders of the alias tuple resolve it.
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-9", "pdc-9"), _slot("event-2", "pdc-2")),
                timer_signature=_STALE_SIGNATURE,
            ),
            "50",
            id="alias-order-one",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-2", "pdc-2"), _slot("event-9", "pdc-9")),
                timer_signature=_STALE_SIGNATURE,
            ),
            "50",
            id="alias-order-two",
        ),
        # An unambiguous signature is the last resort and still resolves.
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-8", "pdc-8"),),
                timer_signature=timer_signature(_live("50", "event-2", "pdc-2", _LATE)),
            ),
            "50",
            id="unique-signature",
        ),
        # Two aliases that hit different timers stay unresolved - in both
        # orders, because a match must never depend on the alias sequence.
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-1", "pdc-1"), _slot("event-2", "pdc-2")),
                timer_signature=_STALE_SIGNATURE,
            ),
            None,
            id="ambiguous-alias-order-one",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-2", "pdc-2"), _slot("event-1", "pdc-1")),
                timer_signature=_STALE_SIGNATURE,
            ),
            None,
            id="ambiguous-alias-order-two",
        ),
        # An ambiguous alias tier falls through to the signature tier.
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                event_aliases=(_slot("event-1", "pdc-1"), _slot("event-2", "pdc-2")),
                timer_signature=timer_signature(_live("50", "event-2", "pdc-2", _LATE)),
            ),
            "50",
            id="ambiguous-alias-rescued-by-signature",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("42", "event-1", "pdc-1")],
            _owner(timer_guid=None, timer_id=None, timer_signature=_STALE_SIGNATURE),
            None,
            id="ambiguous-slot-key",
        ),
        pytest.param(
            [_live("50", "event-2", "pdc-2", _LATE), _live("51", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=None,
                timer_id=None,
                event_key=_slot("event-9", "pdc-9"),
                timer_signature=timer_signature(_live("50", "event-2", "pdc-2", _LATE)),
            ),
            None,
            id="duplicate-signature",
        ),
        pytest.param(
            [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)],
            _owner(
                timer_guid=_RETIRED_GUID,
                timer_id="999",
                event_key=_slot("event-9", "pdc-9"),
                timer_signature=_STALE_SIGNATURE,
            ),
            None,
            id="nothing-matches",
        ),
    ],
)
def test_owner_lookup_resolves_only_unique_identities(timers, owner, expected_id) -> None:
    current = _resolved(timers, owner)
    assert (current.timer_id if current is not None else None) == expected_id


def _seed_owner(
    tmp_path,
    event_key: str,
    aliases: list[str],
    committed: TimerRecord,
    movie_key: str = "allesgelogen:2024",
    start: datetime | None = None,
    stop: datetime | None = None,
) -> TimerRegistry:
    """One committed registry row whose identity was `committed` at seed time."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    payload = json.dumps(
        {
            "movie_key": movie_key,
            "start": (start or datetime(2026, 1, 1, 20, 15)).isoformat(),
            "stop": (stop or datetime(2026, 1, 1, 21, 45)).isoformat(),
            "reason": "rule match",
            "event_aliases": list(aliases),
        }
    )
    operation = TimerOperation("seed", event_key, movie_key, "add", payload)
    registry.record_pending(operation)
    registry.commit_operation("seed", committed)
    return registry


@pytest.mark.parametrize("reverse", [False, True])
def test_one_live_timer_cannot_be_edited_for_three_airings(tmp_path, reverse):
    events = [event(str(i), str(i), datetime(2032, 1, 1, 14, 10 + i * 20)) for i in range(3)]
    live = timer(events[2])
    intents = [replace(add_intent(e), action="keep", timer_id=live.timer_id) for e in events]
    registry = _seed_owner(tmp_path, intents[2].event_key, [], live)
    client = StatefulDvbms([live])
    result = asyncio.run(reconcile_timers(
        client, registry, DesiredTimerSet(tuple(reversed(intents) if reverse else intents), ()), options()
    ))
    assert client.edit_calls == 1 and client.add_calls == 0 and not client.deleted_ids
    assert client.timers[0].event_id == "2"
    assert [row.event_key for row in registry.load_managed_timers()] == [intents[2].event_key]
    assert len(result.conflicts) == 2


def test_competing_edits_without_an_exact_winner_are_not_sent(tmp_path):
    live = timer(event("old", "old", datetime(2032, 1, 1, 14, 30)))
    registry = _seed_owner(tmp_path, _slot("old", "old"), [], live)
    client = StatefulDvbms([live])
    intents = tuple(replace(add_intent(event(str(i), str(i), datetime(2032, 1, 1, 14, i))),
                            action="keep", timer_id=live.timer_id) for i in (10, 50))
    report = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet(intents, ()), options()))
    assert not client.edit_calls and not client.deleted_ids and not client.add_calls
    assert len(report.conflicts) == 2
    assert registry.load_managed_timers()[0].event_key == _slot("old", "old")


def test_adjacent_add_is_not_suppressed_by_an_already_planned_timer(tmp_path):
    first = event("one", "one", datetime(2032, 1, 1, 14, 30))
    second = event("two", "two", datetime(2032, 1, 1, 15, 0))
    keep = replace(add_intent(first), action="keep", timer_id="41")
    live = timer(first)
    registry = _seed_owner(tmp_path, keep.event_key, [], live)
    client = StatefulDvbms([live])
    desired = DesiredTimerSet((add_intent(second), keep), ())
    asyncio.run(reconcile_timers(client, registry, desired, options()))
    assert client.add_calls == 1 and not client.deleted_ids
    assert {r.event_key: r.timer_id for r in registry.load_managed_timers()} == {
        keep.event_key: "41", add_intent(second).event_key: "101",
    }


def test_failed_edit_cannot_rekey_an_unchanged_neighbour(tmp_path):
    class RejectEdit(StatefulDvbms):
        async def edit_timer(self, timer_id, airing, opts):
            raise DvbmsError("rejected")

    live = timer(event("old", "old", datetime(2032, 1, 1, 14, 30)))
    registry = _seed_owner(tmp_path, _slot("old", "old"), [], live)
    intent = replace(add_intent(event("new", "new", datetime(2032, 1, 1, 15, 0))),
                     action="keep", timer_id="41")
    report = asyncio.run(reconcile_timers(RejectEdit([live]), registry, DesiredTimerSet((intent,), ()), options()))
    assert not report.edited and report.conflicts
    assert registry.load_managed_timers()[0].event_key == _slot("old", "old")


def test_pending_add_cannot_take_another_episodes_timer(tmp_path):
    registry = TimerRegistry(tmp_path / "registry.sqlite")
    first = event("one", "one", datetime(2032, 1, 1, 14, 30))
    second = event("two", "two", datetime(2032, 1, 1, 15, 0))
    for airing in (first, second):
        intent = add_intent(airing)
        registry.record_pending(TimerOperation(
            airing.event_id, intent.event_key, intent.movie_key, "add",
            json.dumps({"title": airing.title, "start": airing.start.isoformat()}),
        ))
    client = StatefulDvbms([timer(second)])
    report = asyncio.run(reconcile_timers(
        client, registry, DesiredTimerSet((add_intent(first), add_intent(second)), ()), options()
    ))
    assert report.conflicts and not client.deleted_ids and not client.add_calls
    assert [r.event_key for r in registry.load_managed_timers()] == [add_intent(second).event_key]


def test_repurposing_a_timer_does_not_delete_the_original_airings_remaining_copy(tmp_path):
    live = timer(event("one", "one", datetime(2032, 1, 1, 14, 30)), source="API")
    registry = _seed_owner(tmp_path, _slot("one", "one"), [], live)
    client = StatefulDvbms([live, replace(live, timer_id="42", guid="other")])
    replacement = add_intent(event("new", "new", datetime(2032, 1, 2, 14, 30)))
    desired = DesiredTimerSet((replacement,), ())
    preview = asyncio.run(reconcile_timers(client, registry, desired, options(), dry_run=True))
    result = asyncio.run(reconcile_timers(client, registry, desired, options()))
    assert preview.edited == result.edited == 1
    assert preview.deleted == result.deleted == 0
    assert not client.deleted_ids


def test_one_successful_add_does_not_confirm_a_failed_neighbour(tmp_path):
    class MissingFirst(StatefulDvbms):
        async def add_timer(self, airing, opts):
            if airing.event_id == "one":
                raise DvbmsError("rejected")
            await super().add_timer(airing, opts)

    registry = TimerRegistry(tmp_path / "registry.sqlite")
    first = event("one", "one", datetime(2032, 1, 1, 14, 30))
    second = event("two", "two", datetime(2032, 1, 1, 15, 0))
    desired = DesiredTimerSet((add_intent(first), add_intent(second)), ())
    result = asyncio.run(reconcile_timers(MissingFirst(), registry, desired, options()))
    assert result.added == 1 and len(result.conflicts) == 1
    assert [r.event_key for r in registry.load_managed_timers()] == [add_intent(second).event_key]


def test_an_ambiguous_alias_owner_is_never_deleted_but_reported(tmp_path) -> None:
    """Two live timers under the historical aliases: no delete, a conflict, and
    the registry row stays for manual resolution."""
    retired = _live("40", "event-9", "pdc-9", datetime(2026, 10, 14, 20, 15))
    registry = _seed_owner(
        tmp_path,
        _slot("event-9", "pdc-9"),
        [_slot("event-1", "pdc-1"), _slot("event-2", "pdc-2")],
        retired,
    )
    client = StatefulDvbms(
        [_live("41", "event-1", "pdc-1"), _live("50", "event-2", "pdc-2", _LATE)]
    )

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert client.deleted_ids == []
    assert result.deleted == 0
    assert result.conflicts == [f"ambiguous timer ownership for {_slot('event-9', 'pdc-9')}"]
    assert len(registry.load_managed_timers()) == 1
    assert len(client.timers) == 2


def test_competing_registry_rows_do_not_delete_the_shared_timer(tmp_path) -> None:
    """Two rows claiming one live timer: the conflict is reported, nothing is
    deleted and both rows survive."""
    shared = _live("41", "event-1", "pdc-1")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    for key in (_slot("event-1", "pdc-1"), _slot("event-2", "pdc-2")):
        operation = TimerOperation(
            "seed" + key,
            key,
            "allesgelogen:2024",
            "add",
            json.dumps(
                {
                    "movie_key": "allesgelogen:2024",
                    "start": datetime(2026, 1, 1, 20, 15).isoformat(),
                    "stop": datetime(2026, 1, 1, 21, 45).isoformat(),
                    "reason": "rule match",
                    "event_aliases": [],
                }
            ),
        )
        registry.record_pending(operation)
        registry.commit_operation("seed" + key, shared)
    client = StatefulDvbms([shared])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert client.deleted_ids == []
    assert result.deleted == 0
    assert sorted(result.conflicts) == [
        f"ambiguous timer ownership for {_slot('event-1', 'pdc-1')}",
        f"ambiguous timer ownership for {_slot('event-2', 'pdc-2')}",
    ]
    assert len(registry.load_managed_timers()) == 2
    assert [current.timer_id for current in client.timers] == ["41"]


def test_competing_registry_rows_do_not_edit_or_replace_the_shared_timer(tmp_path) -> None:
    """The plan still wants the movie recorded, but with two owners on one
    timer the cycle edits and adds nothing instead of guessing."""
    shared = _live("41", "event-1", "pdc-1")
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    for key in (_slot("event-1", "pdc-1"), _slot("event-2", "pdc-2")):
        operation = TimerOperation(
            "seed" + key,
            key,
            "allesgelogen:2024",
            "add",
            json.dumps(
                {
                    "movie_key": "allesgelogen:2024",
                    "start": datetime(2026, 1, 1, 20, 15).isoformat(),
                    "stop": datetime(2026, 1, 1, 21, 45).isoformat(),
                    "reason": "rule match",
                    "event_aliases": [],
                }
            ),
        )
        registry.record_pending(operation)
        registry.commit_operation("seed" + key, shared)
    client = StatefulDvbms([shared])
    desired = DesiredTimerSet(
        (
            TimerIntent(
                event_key=_slot("event-1", "pdc-1"),
                movie_key="allesgelogen:2024",
                action="keep",
                event=event(),
                timer_id=None,
                reason="rule match",
            ),
        ),
        (),
    )

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert client.edit_calls == 0
    assert client.add_calls == 0
    assert client.deleted_ids == []
    assert any("ambiguous timer ownership" in line for line in result.conflicts)
    assert [current.timer_id for current in client.timers] == ["41"]
    assert len(registry.load_managed_timers()) == 2


def test_an_ambiguous_signature_pair_is_never_edited(tmp_path) -> None:
    """Two identical live timers share the owner's signature: no edit, no add,
    the pair stays untouched and the conflict is reported."""
    retired = _live("40", "event-9", "pdc-9")
    registry = _seed_owner(tmp_path, _slot("event-9", "pdc-9"), [], retired)
    client = StatefulDvbms([_live("41", "event-1", "pdc-1"), _live("42", "event-1", "pdc-1")])
    desired = DesiredTimerSet(
        (
            TimerIntent(
                event_key=_slot("event-1", "pdc-1"),
                movie_key="allesgelogen:2024",
                action="keep",
                event=event(),
                timer_id=None,
                reason="rule match",
            ),
        ),
        (),
    )

    result = asyncio.run(reconcile_timers(client, registry, desired, options()))

    assert client.edit_calls == 0
    assert client.add_calls == 0
    assert client.deleted_ids == []
    assert any("ambiguous timer ownership" in line for line in result.conflicts)
    assert sorted(current.timer_id for current in client.timers) == ["41", "42"]
    assert len(registry.load_managed_timers()) == 1


def test_a_running_timer_found_through_an_alias_is_never_deleted(tmp_path) -> None:
    """The owner's key was retired, the alias finds the live timer - and the
    running recording is still protected by the freeze window and its airing."""
    moment = datetime.now().replace(second=0, microsecond=0)
    retired = _live("40", "event-9", "pdc-9", datetime(2026, 10, 14, 20, 15))
    registry = _seed_owner(
        tmp_path,
        _slot("event-9", "pdc-9"),
        [_slot("event-1", "pdc-1")],
        retired,
        start=moment - timedelta(minutes=10),
        stop=moment + timedelta(minutes=90),
    )
    running = replace(
        _live("41", "event-1", "pdc-1"),
        start=moment - timedelta(minutes=5),
        stop=moment + timedelta(minutes=85),
    )
    client = StatefulDvbms([running])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert client.deleted_ids == []
    assert result.deleted == 0
    assert [current.timer_id for current in client.timers] == ["41"]
    assert len(registry.load_managed_timers()) == 1


def test_a_retired_owner_with_one_unique_signature_timer_is_deleted(tmp_path) -> None:
    """Uniqueness still cuts both ways: GUID, id and key are gone, exactly one
    live timer carries the stored signature - that timer is resolved and goes."""
    retired = _live("40", "event-9", "pdc-9")
    registry = _seed_owner(tmp_path, _slot("event-9", "pdc-9"), [], retired)
    client = StatefulDvbms([_live("41", "event-1", "pdc-1")])

    result = asyncio.run(reconcile_timers(client, registry, DesiredTimerSet((), ()), options()))

    assert client.deleted_ids == ["41"]
    assert result.deleted == 1
    assert registry.load_managed_timers() == []
    assert client.timers == []

