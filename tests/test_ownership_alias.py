"""A timer we left behind under a retired identity is still ours."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from avior_mediamanagement.domain import TimerRecord
from avior_mediamanagement.reconcile import _timer_for_owner
from avior_mediamanagement.registry import TimerOperation, TimerRegistry


def timer(timer_id: str, event_id: str, pdc: str, title: str) -> TimerRecord:
    return TimerRecord(
        timer_id=timer_id,
        guid=f"{{{timer_id}}}",
        channel_id="c",
        event_id=event_id,
        pdc=pdc,
        start=datetime(2026, 11, 12, 7, 48),
        stop=datetime(2026, 11, 12, 8, 7),
        title=title,
        source="API",
        recording=False,
    )


def build_registry(path: Path) -> TimerRegistry:
    registry = TimerRegistry(path)
    registry.record_pending(
        TimerOperation(
            operation_id="op-1",
            event_key="c|17075|416217",
            movie_key="loewenzahnclassics",
            action="edit",
            payload_json='{"movie_key": "loewenzahnclassics", "replace_event_key": "c|17000|400000"}',
        )
    )
    registry.commit_operation("op-1", timer("401500", "17075", "416217", "Löwenzahn Classics"))
    return registry


def test_the_retired_identity_still_counts_as_owned(tmp_path: Path) -> None:
    """DVBMS can keep the timer under the old event id after an edit."""
    registry = build_registry(tmp_path / "state" / "timer-registry.sqlite")
    left_behind = timer("401499", "17000", "400000", "Löwenzahn Classics")

    managed = registry.managed_timer_ids_for([left_behind])

    assert managed == {"401499"}


def test_the_retired_identity_resolves_to_its_row(tmp_path: Path) -> None:
    registry = build_registry(tmp_path / "state" / "timer-registry.sqlite")
    owner = registry.load_managed_timers()[0]
    left_behind = timer("401499", "17000", "400000", "Löwenzahn Classics")

    assert _timer_for_owner(owner, [left_behind]) is left_behind


def test_an_unknown_identity_stays_foreign(tmp_path: Path) -> None:
    registry = build_registry(tmp_path / "state" / "timer-registry.sqlite")
    owner = registry.load_managed_timers()[0]
    stranger = timer("401777", "99999", "111111", "Fremder Film")

    assert _timer_for_owner(owner, [stranger]) is None
    assert registry.managed_timer_ids_for([stranger]) == set()


def test_a_timer_under_the_rows_own_identity_is_found(tmp_path: Path) -> None:
    """DVBMS reissued the timer id; the identity still names the row."""
    registry = build_registry(tmp_path / "state" / "timer-registry.sqlite")
    owner = registry.load_managed_timers()[0]
    reissued = timer("401888", "17075", "416217", "Löwenzahn Classics")

    assert _timer_for_owner(owner, [reissued]) is reissued
    assert registry.managed_timer_ids_for([reissued]) == {"401888"}


def test_two_timers_under_one_identity_are_not_guessed(tmp_path: Path) -> None:
    """A duplicate pair must not make find_owner pick one of them."""
    registry = build_registry(tmp_path / "state" / "timer-registry.sqlite")
    owner = registry.load_managed_timers()[0]
    first = timer("401888", "17075", "416217", "Löwenzahn Classics")
    second = timer("401889", "17075", "416217", "Löwenzahn Classics")

    assert _timer_for_owner(owner, [first, second]) is None
    assert registry.managed_timer_ids_for([first, second]) == {"401888", "401889"}
