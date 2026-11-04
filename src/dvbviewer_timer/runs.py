"""One row per reconciliation cycle, with the timer operations it performed.

The cycle record and the operation journal answer different questions: the
journal says what happened to one timer, the run says how a cycle went - how
long each phase took, what it changed, and why it failed. The GUI lists the
runs and opens one to see the operations behind its counters.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

# Kept cycles. A daily schedule produces one row a day, so this is roughly half
# a year; a five-minute retry loop after a failure stays bounded too.
MAX_RUNS = 200


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    started_at: str
    finished_at: str | None
    status: str
    trigger: str
    error: str | None
    error_detail: str | None
    added: int
    edited: int
    deleted: int
    skipped: int
    sections: dict[str, float]
    conflicts: tuple[str, ...]
    epg_events: int | None
    library_movies: int | None
    # How many timers the registry managed when the cycle ended, so a run can be
    # read against the timer population it produced.
    managed_timers: int | None


@dataclass(frozen=True)
class RunOperation:
    operation_id: str
    event_key: str
    movie_key: str
    action: str
    status: str
    error: str | None
    updated_at: str


class RunHistory:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    error TEXT,
                    error_detail TEXT,
                    timers_added INTEGER NOT NULL DEFAULT 0,
                    timers_edited INTEGER NOT NULL DEFAULT 0,
                    timers_deleted INTEGER NOT NULL DEFAULT 0,
                    timers_skipped INTEGER NOT NULL DEFAULT 0,
                    sections TEXT NOT NULL DEFAULT '{}',
                    conflicts TEXT NOT NULL DEFAULT '[]',
                    epg_events INTEGER,
                    library_movies INTEGER,
                    managed_timers INTEGER
                );
                CREATE TABLE IF NOT EXISTS run_operations (
                    run_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    event_key TEXT NOT NULL,
                    movie_key TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, operation_id)
                );
                CREATE INDEX IF NOT EXISTS run_operations_by_run ON run_operations(run_id);
                -- The history, its paging and its pruning all order by the start.
                CREATE INDEX IF NOT EXISTS runs_by_started ON runs(started_at DESC);
                """
            )
            # runs.sqlite outlives a release: add the column to a database that
            # was written before it existed.
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(runs)").fetchall()
            }
            if "managed_timers" not in columns:
                connection.execute("ALTER TABLE runs ADD COLUMN managed_timers INTEGER")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def start(self, run_id: str, trigger: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO runs(run_id, started_at, status, trigger) VALUES (?, ?, 'running', ?)",
                (run_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), trigger),
            )

    def finish(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None,
        error_detail: str | None,
        added: int,
        edited: int,
        deleted: int,
        skipped: int,
        sections: dict[str, float],
        conflicts: Sequence[str],
        epg_events: int | None,
        library_movies: int | None,
        managed_timers: int | None,
        operations: Sequence[dict[str, object]],
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE runs SET finished_at = ?, status = ?, error = ?, error_detail = ?, "
                "timers_added = ?, timers_edited = ?, timers_deleted = ?, timers_skipped = ?, "
                "sections = ?, conflicts = ?, epg_events = ?, library_movies = ?, "
                "managed_timers = ? WHERE run_id = ?",
                (
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    status,
                    error,
                    error_detail,
                    added,
                    edited,
                    deleted,
                    skipped,
                    json.dumps(sections, ensure_ascii=False, sort_keys=True),
                    json.dumps(list(conflicts), ensure_ascii=False),
                    epg_events,
                    library_movies,
                    managed_timers,
                    run_id,
                ),
            )
            connection.executemany(
                "INSERT OR REPLACE INTO run_operations"
                "(run_id, operation_id, event_key, movie_key, action, status, error, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        str(operation.get("operation_id") or ""),
                        str(operation.get("event_key") or ""),
                        str(operation.get("movie_key") or ""),
                        str(operation.get("action") or ""),
                        str(operation.get("status") or ""),
                        operation.get("error"),
                        str(operation.get("updated_at") or ""),
                    )
                    for operation in operations
                ],
            )
            self._prune(connection)

    def _prune(self, connection: sqlite3.Connection) -> None:
        # rowid breaks the tie: timestamps have second precision, and a burst of
        # runs inside one second would otherwise prune the wrong row.
        connection.execute(
            "DELETE FROM runs WHERE run_id NOT IN "
            "(SELECT run_id FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?)",
            (MAX_RUNS,),
        )
        connection.execute(
            "DELETE FROM run_operations WHERE run_id NOT IN (SELECT run_id FROM runs)"
        )

    def close_running(self) -> int:
        """A restart leaves 'running' rows that belong to no process any more."""
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE runs SET status = 'interrupted', "
                "finished_at = COALESCE(finished_at, ?) WHERE status = 'running'",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
            )
            return cursor.rowcount

    def recent(self, limit: int = 50) -> list[RunRecord]:
        bounded = max(1, min(limit, MAX_RUNS))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [_record(row) for row in rows]

    def operations(self, run_id: str, limit: int = 500) -> list[RunOperation]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM run_operations WHERE run_id = ? "
                "ORDER BY updated_at, operation_id LIMIT ?",
                (run_id, max(1, min(limit, 5000))),
            ).fetchall()
        return [
            RunOperation(
                operation_id=row["operation_id"],
                event_key=row["event_key"],
                movie_key=row["movie_key"],
                action=row["action"],
                status=row["status"],
                error=row["error"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def get(self, run_id: str) -> RunRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return _record(row) if row is not None else None


def _record(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        trigger=row["trigger"],
        error=row["error"],
        error_detail=row["error_detail"],
        added=row["timers_added"],
        edited=row["timers_edited"],
        deleted=row["timers_deleted"],
        skipped=row["timers_skipped"],
        sections=json.loads(row["sections"] or "{}"),
        conflicts=tuple(json.loads(row["conflicts"] or "[]")),
        epg_events=row["epg_events"],
        library_movies=row["library_movies"],
        managed_timers=row["managed_timers"],
    )
