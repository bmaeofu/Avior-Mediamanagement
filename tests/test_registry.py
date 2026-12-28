from __future__ import annotations
from dataclasses import replace

import json
from datetime import datetime
from pathlib import Path

import pytest

from avior_mediamanagement.domain import TimerRecord
from avior_mediamanagement.registry import TimerOperation, TimerRegistry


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


def test_a_row_whose_timer_moved_is_reclaimed(tmp_path) -> None:
    """DVBMS reassigns the id; the row still names the broadcast, not the id."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    # The timer now carries a new id and a new event identity.
    moved = replace(timer(), timer_id="99", guid="{moved-guid}")

    reclaimed = registry.reclaim_ownership([moved])

    assert reclaimed == [("channel-1|event-1|pdc-1", "41", "99")]
    assert registry.managed_timer_ids_for([moved]) == {"99"}


def test_a_row_is_reclaimed_through_its_aliases(tmp_path) -> None:
    """An earlier identity of the same broadcast still points at it."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|old-event|old-pdc",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", replace(timer(), event_id="old-event", pdc="old-pdc"))
    # A later edit moved the row to the new identity and kept the old one.
    edit = TimerOperation(
        operation_id="op-2",
        event_key="channel-1|new-event|new-pdc",
        movie_key="allesgelogen",
        action="edit",
        payload_json=json.dumps(
            {"event_aliases": [], "replace_event_key": "channel-1|old-event|old-pdc"}
        ),
    )
    registry.record_pending(edit)
    registry.commit_operation("op-2", replace(timer(), timer_id="41"))
    moved = replace(timer(), timer_id="99", event_id="new-event", pdc="new-pdc")

    reclaimed = registry.reclaim_ownership([moved])

    assert reclaimed and reclaimed[0][2] == "99"
    assert registry.managed_timer_ids_for([moved]) == {"99"}


def test_an_ambiguous_candidate_is_not_adopted(tmp_path) -> None:
    """Two live timers answering to the row: a wrong guess would edit a stranger."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    one = replace(timer(), timer_id="99", guid="{a}")
    two = replace(timer(), timer_id="100", guid="{b}")

    conflicts: list[str] = []
    assert registry.reclaim_ownership([one, two], conflicts) == []
    assert conflicts == ["channel-1|event-1|pdc-1: 2 unclaimed live timers match"]


def test_a_live_row_is_left_alone(tmp_path) -> None:
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())

    assert registry.reclaim_ownership([timer()]) == []


def test_a_duplicate_timer_beside_the_live_owner_is_not_adopted(tmp_path) -> None:
    """A second live timer under the row's identity must not steal its assignment."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    duplicate = replace(timer(), timer_id="99", guid="{duplicate-guid}")

    conflicts: list[str] = []
    assert registry.reclaim_ownership([timer(), duplicate], conflicts) == []

    assert conflicts and "duplicate live timer" in conflicts[0]
    managed = registry.load_managed_timers()
    assert managed[0].timer_id == "41"
    assert registry.managed_timer_ids_for([timer(), duplicate]) == {"41", "99"}

def test_an_unowned_timer_with_a_payload_is_adopted_once(tmp_path) -> None:
    """The payload pass restores a row from the add we sent, movie key included."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"movie_key": "allesgelogen", "event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    # The row is gone but our payload still records the broadcast.
    with registry._connect() as connection:
        connection.execute(
            "DELETE FROM managed_timers WHERE event_key = ?", (operation.event_key,)
        )

    conflicts: list[str] = []
    reclaimed = registry.reclaim_ownership([timer()], conflicts)

    assert reclaimed == [(operation.event_key, "", "41")]
    assert conflicts == []
    managed = registry.load_managed_timers()
    assert len(managed) == 1
    assert managed[0].event_key == operation.event_key
    assert managed[0].movie_key == "allesgelogen"
    assert managed[0].timer_id == "41"

def test_two_unowned_timers_for_one_payload_key_are_a_conflict(tmp_path) -> None:
    """Two timers answering to one payload: adopting either would be a guess."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"movie_key": "allesgelogen", "event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    with registry._connect() as connection:
        connection.execute(
            "DELETE FROM managed_timers WHERE event_key = ?", (operation.event_key,)
        )
    other = replace(timer(), timer_id="99", guid="{b}")

    conflicts: list[str] = []
    assert registry.reclaim_ownership([timer(), other], conflicts) == []
    assert conflicts and "2 unclaimed timers" in conflicts[0]
    assert registry.load_managed_timers() == []

def test_competing_rows_for_one_timer_conflict_in_both_orders(tmp_path) -> None:
    """Two rows answer to one live timer: neither wins, whatever their order."""
    import sqlite3

    drifted = TimerRecord(
        timer_id="99",
        guid="{drifted}",
        channel_id="c1",
        event_id="drift",
        pdc=None,
        start=datetime(2026, 11, 8, 20, 15),
        stop=datetime(2026, 11, 8, 21, 45),
        title="Terra X",
        source=None,
        recording=False,
    )
    for first, second in (("c1|a|", "c1|b|"), ("c1|b|", "c1|a|")):
        path = tmp_path / f"registry-{first.replace('|', '-')}.sqlite"
        registry = TimerRegistry(path)
        with sqlite3.connect(path) as connection:
            for event_key in (first, second):
                connection.execute(
                    "INSERT INTO managed_timers(event_key, movie_key, timer_signature, timer_guid, "
                    "timer_id, event_aliases, status, updated_at) VALUES (?, 'terrax', 'stale', "
                    "'{guid}', '41', '[\"c1|drift|\"]', 'active', '2026-10-27T08:42:16')",
                    (event_key,),
                )

        conflicts: list[str] = []
        assert registry.prune_duplicate_owners([drifted]) == 0
        assert registry.reclaim_ownership([drifted], conflicts) == []
        assert conflicts and "matches several registry rows" in conflicts[0]
        owners = registry.load_managed_timers()
        assert {owner.event_key for owner in owners} == {"c1|a|", "c1|b|"}
        assert all(owner.timer_id == "41" for owner in owners)

def test_a_row_is_reclaimed_by_signature_alone(tmp_path) -> None:
    """Keys drifted completely; only the broadcast identity still matches."""
    registry = TimerRegistry(tmp_path / "timer-state.sqlite")
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen",
        action="add",
        payload_json=json.dumps({"event_aliases": []}),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())
    moved = replace(timer(), timer_id="99", guid="{moved}", event_id="moved", pdc="moved")

    conflicts: list[str] = []
    reclaimed = registry.reclaim_ownership([moved], conflicts)

    assert reclaimed == [("channel-1|event-1|pdc-1", "41", "99")]
    assert conflicts == []
    assert registry.managed_timer_ids_for([moved]) == {"99"}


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


@pytest.mark.slow
def test_operation_journal_is_pruned_on_startup(tmp_path: Path) -> None:
    """The journal is history; unbounded growth reached 100 MB in a day."""
    import sqlite3

    path = tmp_path / "reg.sqlite"
    connection = sqlite3.connect(str(path))
    connection.execute(
        "CREATE TABLE timer_operations (operation_id TEXT PRIMARY KEY, event_key TEXT NOT NULL,"
        " movie_key TEXT NOT NULL, action TEXT NOT NULL, payload_json TEXT NOT NULL,"
        " status TEXT NOT NULL, error TEXT, updated_at TEXT NOT NULL)"
    )
    connection.executemany(
        "INSERT INTO timer_operations VALUES (?,?,?,?,?,?,?,?)",
        [
            (f"op{i}", "k", "m", "add", "{}", "committed", None, f"2026-10-{(i % 28) + 1:02d}T10:00:00")
            for i in range(TimerRegistry.OPERATION_RETENTION + 500)
        ],
    )
    connection.commit()
    connection.close()

    TimerRegistry(path)

    connection = sqlite3.connect(str(path))
    remaining = connection.execute("SELECT COUNT(*) FROM timer_operations").fetchone()[0]
    connection.close()
    assert remaining == TimerRegistry.OPERATION_RETENTION


@pytest.mark.slow
def test_pruning_never_drops_a_pending_operation(tmp_path: Path) -> None:
    """A pending write-ahead entry must survive, or the recovery is lost."""
    import sqlite3

    path = tmp_path / "reg.sqlite"
    # The constructor creates the journal table the raw inserts below need.
    TimerRegistry(path)
    connection = sqlite3.connect(str(path))
    connection.execute(
        "INSERT INTO timer_operations VALUES ('pending-op','k','m','add','{}','pending',NULL,'2000-01-01T00:00:00')"
    )
    connection.executemany(
        "INSERT INTO timer_operations VALUES (?,?,?,?,?,?,?,?)",
        [
            (f"new{i}", "k", "m", "add", "{}", "committed", None, f"2026-10-22T10:{i % 60:02d}:00")
            for i in range(TimerRegistry.OPERATION_RETENTION + 10)
        ],
    )
    connection.commit()
    connection.close()

    TimerRegistry(path)

    connection = sqlite3.connect(str(path))
    pending = connection.execute(
        "SELECT COUNT(*) FROM timer_operations WHERE status = 'pending'"
    ).fetchone()[0]
    connection.close()
    assert pending == 1


def test_a_reason_survives_the_journal_retention(tmp_path) -> None:
    """The newest payload per timer may not live in the prunable journal.

    It did, so every cycle deleted the reason of every timer older than the
    last 2000 operations and the overview reported ever more unexplained
    timers although none of them had changed.
    """

    class ShortRetention(TimerRegistry):
        OPERATION_RETENTION = 2

    path = tmp_path / "timer-state.sqlite"
    registry = ShortRetention(path)
    for index in range(5):
        operation = TimerOperation(
            operation_id=f"op-{index}",
            event_key=f"channel-1|event-{index}|pdc-{index}",
            movie_key=f"film-{index}",
            action="add",
            payload_json=json.dumps({"reason": f"rule {index}"}),
        )
        registry.record_pending(operation)
        registry.commit_operation(
            f"op-{index}",
            replace(timer(), timer_id=str(index), guid="{guid-%d}" % index),
        )

    # Reopening prunes the journal down to two rows.
    reopened = ShortRetention(path)
    payloads = reopened.load_operation_payloads()

    assert set(payloads) == {f"channel-1|event-{index}|pdc-{index}" for index in range(5)}
    assert payloads["channel-1|event-0|pdc-0"]["reason"] == "rule 0"


def test_a_stored_baseline_is_dropped_from_old_payloads(tmp_path) -> None:
    """Every add stored the full timer list as preexisting_timer_refs.

    That made the registry 507 MB and every overview request parse hundreds of
    megabytes. Reopening rewrites the rows once and leaves the reason intact.
    """
    path = tmp_path / "timer-state.sqlite"
    registry = TimerRegistry(path)
    operation = TimerOperation(
        operation_id="op-1",
        event_key="channel-1|event-1|pdc-1",
        movie_key="allesgelogen:2024",
        action="add",
        payload_json=json.dumps(
            {
                "reason": "rule match",
                "preexisting_timer_refs": [{"timer_id": str(i), "timer_guid": None} for i in range(200)],
            }
        ),
    )
    registry.record_pending(operation)
    registry.commit_operation("op-1", timer())

    # Simulate a database written by the previous version.
    with registry._connect() as connection:
        connection.execute(f"PRAGMA user_version = {TimerRegistry.PAYLOAD_VERSION - 1}")

    reopened = TimerRegistry(path)
    payload = reopened.load_operation_payloads()["channel-1|event-1|pdc-1"]

    assert "preexisting_timer_refs" not in payload
    assert payload["reason"] == "rule match"


def test_a_timer_claimed_by_two_rows_keeps_only_the_matching_one(tmp_path) -> None:
    """One DVBMS timer, two event keys: the row with the live signature wins."""
    import sqlite3
    from datetime import datetime

    from avior_mediamanagement.domain import TimerRecord
    from avior_mediamanagement.registry import TimerRegistry

    registry = TimerRegistry(tmp_path / "registry.sqlite")
    start = datetime(2026, 11, 8, 13, 43)
    timer = TimerRecord(
        timer_id="395037",
        guid="{guid}",
        channel_id="c1",
        event_id="e1",
        pdc=None,
        start=start,
        stop=start.replace(hour=14, minute=32),
        title="Terra X",
        source=None,
        recording=False,
    )

    # Both rows point at the same timer, as an earlier confirmation could leave
    # them; only the second signature is the one DVBMS reports today.
    with sqlite3.connect(tmp_path / "registry.sqlite") as connection:
        for event_key, signature in (
            ("c1|old|", "c1|terrax|2026-11-07T07:13:00|2026-11-07T07:57:00"),
            ("c1|e1|", "c1|terrax|2026-11-08T13:43:00|2026-11-08T14:32:00"),
        ):
            connection.execute(
                "INSERT INTO managed_timers(event_key, movie_key, timer_signature, timer_guid, timer_id, "
                "event_aliases, status, updated_at) VALUES (?, 'terrax', ?, '{guid}', '395037', '[]', "
                "'active', '2026-10-27T08:42:16')",
                (event_key, signature),
            )

    assert registry.prune_duplicate_owners([timer]) == 1
    assert [owner.event_key for owner in registry.load_managed_timers()] == ["c1|e1|"]
