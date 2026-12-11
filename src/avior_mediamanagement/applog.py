"""The application log: what went wrong, how badly, and where to look.

The service already reports a cycle's counters and its last error. What it did not
have is a place that keeps every problem it noticed - a title on both lists, a
root it could not read, a rescan that covered only part of the library. This store
answers three questions: how bad was it (`ERROR`, `WARNING`, `INFO`), when, and
where in the interface the cause sits.

Two copies of the same fact, on purpose:

- `application.log` is the plain line the operator can grep, tail or ship;
- `application-log.sqlite` is the same record with the indexes the Log view needs
  to filter by class and time.

Every occurrence is its own row with its own timestamp - a repeated problem
lists once per cycle it was noticed in, never aggregated into a counter.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

LEVELS = ("error", "warning", "info")

# The plain log rotates at this size; one previous file stays.
MAX_LOG_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class LogEntry:
    entry_id: int
    first_seen_at: str
    last_seen_at: str
    level: str
    area: str
    message: str
    detail: str | None
    link: str | None
    occurrences: int


class ApplicationLog:
    """Problems the service noticed, classified and addressable."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.text_path = self.directory / "application.log"
        self.path = self.directory / "application-log.sqlite"
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_log (
                    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_key TEXT NOT NULL,
                    level TEXT NOT NULL,
                    area TEXT NOT NULL,
                    message TEXT NOT NULL,
                    detail TEXT,
                    link TEXT,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    occurrences INTEGER NOT NULL DEFAULT 1
                );
                -- The view filters by class and a time range, and lists newest first.
                CREATE INDEX IF NOT EXISTS app_log_by_time ON app_log(last_seen_at DESC);
                CREATE INDEX IF NOT EXISTS app_log_by_level_time
                    ON app_log(level, last_seen_at DESC);
                CREATE INDEX IF NOT EXISTS app_log_by_area ON app_log(area);
                """
            )
            # Older databases declared entry_key UNIQUE and aggregated repeated
            # problems into one counted row. Rebuild without the constraint so
            # every occurrence gets its own row from here on.
            schema = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'app_log'"
            ).fetchone()
            if schema and "entry_key TEXT NOT NULL UNIQUE" in schema[0]:
                connection.executescript(
                    """
                    ALTER TABLE app_log RENAME TO app_log_aggregated;
                    CREATE TABLE app_log (
                        entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        entry_key TEXT NOT NULL,
                        level TEXT NOT NULL,
                        area TEXT NOT NULL,
                        message TEXT NOT NULL,
                        detail TEXT,
                        link TEXT,
                        first_seen_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        occurrences INTEGER NOT NULL DEFAULT 1
                    );
                    INSERT INTO app_log (entry_id, entry_key, level, area, message, detail, link, first_seen_at, last_seen_at, occurrences)
                    SELECT entry_id, entry_key, level, area, message, detail, link, first_seen_at, last_seen_at, occurrences FROM app_log_aggregated;
                    DROP TABLE app_log_aggregated;
                    CREATE INDEX IF NOT EXISTS app_log_by_time ON app_log(last_seen_at DESC);
                    CREATE INDEX IF NOT EXISTS app_log_by_level_time ON app_log(level, last_seen_at DESC);
                    CREATE INDEX IF NOT EXISTS app_log_by_area ON app_log(area);
                    """
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    # -- writing ---------------------------------------------------------

    def record(
        self,
        level: str,
        area: str,
        message: str,
        *,
        key: str,
        detail: str | None = None,
        link: str | None = None,
    ) -> None:
        """Store one occurrence; repeated problems stay separate rows."""
        level = level if level in LEVELS else "info"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry_key = f"{level}|{area}|{key}"
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO app_log "
                "(entry_key, level, area, message, detail, link, first_seen_at, last_seen_at, occurrences) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (entry_key, level, area, message, detail, link, now, now),
            )
        self._append_text(now, level, area, message, detail, link)

    def _append_text(
        self, at: str, level: str, area: str, message: str, detail: str | None, link: str | None
    ) -> None:
        line = json.dumps(
            {"at": at, "level": level, "area": area, "message": message, "detail": detail, "link": link},
            ensure_ascii=False,
        )
        try:
            if self.text_path.exists() and self.text_path.stat().st_size > MAX_LOG_BYTES:
                rotated = self.text_path.with_suffix(".log.1")
                rotated.unlink(missing_ok=True)
                self.text_path.rename(rotated)
            with self.text_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            # A log that cannot be written must not take the service down.
            return

    # -- reading ---------------------------------------------------------

    def entries(
        self,
        *,
        level: str | None = None,
        area: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, object]:
        clauses: list[str] = []
        params: list[object] = []
        if level in LEVELS:
            clauses.append("level = ?")
            params.append(level)
        if area:
            clauses.append("area = ?")
            params.append(area)
        if since:
            clauses.append("last_seen_at >= ?")
            params.append(_boundary(since, end=False))
        if until:
            clauses.append("last_seen_at <= ?")
            params.append(_boundary(until, end=True))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        bounded = max(1, min(limit, 500))
        with self._connect() as connection:
            total = connection.execute(
                f"SELECT COUNT(*) AS n FROM app_log{where}", params
            ).fetchone()["n"]
            rows = connection.execute(
                "SELECT * FROM app_log"
                + where
                + " ORDER BY last_seen_at DESC, entry_id DESC LIMIT ? OFFSET ?",
                [*params, bounded, max(0, offset)],
            ).fetchall()
            counts = {
                row["level"]: row["n"]
                for row in connection.execute(
                    "SELECT level, COUNT(*) AS n FROM app_log GROUP BY level"
                ).fetchall()
            }
        return {
            "entries": [_entry(row) for row in rows],
            "total": total,
            "counts": {"error": 0, "warning": 0, "info": 0, **counts},
        }

    def clear(self) -> int:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM app_log")
            return cursor.rowcount


def _boundary(value: str, *, end: bool) -> str:
    """A date means that whole day; a timestamp is used as it is."""
    text = value.strip()
    if len(text) == 10:
        return f"{text}T23:59:59+00:00" if end else f"{text}T00:00:00+00:00"
    return text


def _entry(row: sqlite3.Row) -> dict[str, object]:
    """One row as the view reads it; dicts keep the JSON shape explicit."""
    return {
        "entry_id": row["entry_id"],
        "first_seen_at": row["first_seen_at"],
        "last_seen_at": row["last_seen_at"],
        "level": row["level"],
        "area": row["area"],
        "message": row["message"],
        "detail": row["detail"],
        "link": row["link"],
        "occurrences": row["occurrences"],
    }


def _entry_object(row: sqlite3.Row) -> LogEntry:
    return LogEntry(
        entry_id=row["entry_id"],
        first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"],
        level=row["level"],
        area=row["area"],
        message=row["message"],
        detail=row["detail"],
        link=row["link"],
        occurrences=row["occurrences"],
    )
