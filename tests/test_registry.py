from __future__ import annotations
from dataclasses import replace

import json
from datetime import datetime

from dvbviewer_timer.domain import TimerRecord
from dvbviewer_timer.registry import TimerOperation, TimerRegistry


def timer() -> TimerRecord:
    return TimerRecord(
        timer_id="41",
        guid="{managed-guid}",
        channel_id="channel-1",
        event_id="event-1",
        pdc="pdc-1",
        start=datetime(2026, 10, 21, 20, 15),
        stop=datetime(2026, 10, 21, 21, 45),
        title="Alles gelogen",
        source=None,
        recording=False,
    )


def test_pending_add_commits_managed_timer_and_survives_restart(tmp_path) -> None:
    path = tmp_path / "timer-state.sqlite"
    registry = TimerRegistry(path)
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen:2024",
        action="add",
        payload_json=json.dumps({"event_aliases": ["old-event"]}),
    )

    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    restored = TimerRegistry(path)

    managed = restored.load_managed_timers()
    assert len(managed) == 1
    assert managed[0].event_key == operation.event_key
    assert managed[0].movie_key == operation.movie_key
    assert managed[0].timer_guid == "{managed-guid}"
    assert managed[0].timer_id == "41"
    assert "old-event" in managed[0].event_aliases
    assert managed[0].status == "active"
    assert restored.load_pending_operations() == []


def test_delete_commit_removes_only_managed_record(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    add = TimerOperation("op-add", "event-key", "movie-key", "add", "{}")
    registry.record_pending(add)
    registry.commit_operation("op-add", timer())
    delete = TimerOperation("op-delete", "event-key", "movie-key", "delete", "{}")
    registry.record_pending(delete)
    registry.commit_operation("op-delete", None)

    assert registry.load_managed_timers() == []
    assert registry.load_pending_operations() == []

def test_edit_commit_rekeys_managed_timer_and_preserves_event_alias(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    add = TimerOperation("op-add", "old-event-key", "movie-key", "add", "{}")
    registry.record_pending(add)
    old_timer = timer()
    registry.commit_operation("op-add", old_timer)

    edit = TimerOperation(
        "op-edit",
        "new-event-key",
        "movie-key",
        "edit",
        json.dumps({"replace_event_key": "old-event-key", "event_aliases": ["old-event-key"]}),
    )
    registry.record_pending(edit)
    registry.commit_operation("op-edit", timer())

    managed = registry.load_managed_timers()
    assert [entry.event_key for entry in managed] == ["new-event-key"]
    assert managed[0].event_aliases == ("old-event-key",)

def test_managed_timer_ids_rebind_by_guid_after_dvbms_restart(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    add = TimerOperation("op-add", "event-key", "movie-key", "add", "{}")
    registry.record_pending(add)
    registry.commit_operation("op-add", timer())
    restarted_timer = replace(timer(), timer_id="99")

    assert registry.managed_timer_ids_for([restarted_timer]) == {"99"}

def test_recent_operations_expose_failure_state_without_payload(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation("op-failed", "event-key", "movie-key", "add", '{"secret":"not-for-ui"}')
    registry.record_pending(operation)
    registry.fail_operation("op-failed", "DVBMS timeout")

    history = registry.load_recent_operations()

    assert len(history) == 1
    assert history[0].operation_id == "op-failed"
    assert history[0].action == "add"
    assert history[0].status == "failed"
    assert history[0].error == "DVBMS timeout"
    assert history[0].updated_at
    assert not hasattr(history[0], "payload_json")
