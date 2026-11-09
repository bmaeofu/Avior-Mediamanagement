"""Persistent EPG store.

DVBMS refreshes its EPG every twelve hours, so re-fetching all channels on every
reconciliation cycle only costs time without gaining information. The full event
list is stored in SQLite and reused until the configured refresh interval has
elapsed.

SQLite is the only copy: a container restart reads from disk and needs no
network round trip. Events that have already ended are never returned, so a
stored snapshot cannot schedule a recording in the past.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .domain import EpgEvent


class EpgStore:
    """SQLite-backed store for the last fetched EPG snapshot."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS epg_event ("
                "channel_id TEXT NOT NULL, epg_id TEXT NOT NULL, event_id TEXT,"
                "pdc TEXT, start TEXT NOT NULL, stop TEXT NOT NULL,"
                "title TEXT NOT NULL, subtitle TEXT NOT NULL, description TEXT NOT NULL,"
                "content_code INTEGER, technical_tags TEXT NOT NULL,"
                "channel_name TEXT NOT NULL, PRIMARY KEY (channel_id, start, title))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS epg_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            # The snapshot is read by "still ahead" and, optionally, by channel.
            # The primary key starts at channel_id, so a query on `stop` alone
            # could not use it.
            connection.executescript(
                """
                CREATE INDEX IF NOT EXISTS epg_event_by_stop ON epg_event(stop);
                CREATE INDEX IF NOT EXISTS epg_event_by_channel_stop
                    ON epg_event(channel_id, stop);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def last_refresh(self) -> datetime | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM epg_meta WHERE key = 'last_refresh'"
            ).fetchone()
        if row is None:
            return None
        try:
            return datetime.fromisoformat(row["value"])
        except ValueError:
            return None

    def count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS n FROM epg_event").fetchone()
        return int(row["n"]) if row is not None else 0

    def replace(self, events: Sequence[EpgEvent], fetched_at: datetime) -> None:
        """Store a complete snapshot, replacing whatever was there."""
        with self._connect() as connection:
            connection.execute("DELETE FROM epg_event")
            connection.executemany(
                "INSERT OR REPLACE INTO epg_event ("
                "channel_id, epg_id, event_id, pdc, start, stop, title, subtitle,"
                "description, content_code, technical_tags, channel_name"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        event.channel_id,
                        event.epg_id,
                        event.event_id,
                        event.pdc,
                        event.start.isoformat(),
                        event.stop.isoformat(),
                        event.title,
                        event.subtitle,
                        event.description,
                        event.content_code,
                        json.dumps(list(event.technical_tags), ensure_ascii=False),
                        event.channel_name,
                    )
                    for event in events
                ],
            )
            connection.execute(
                "INSERT INTO epg_meta (key, value) VALUES ('last_refresh', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (fetched_at.isoformat(),),
            )

    def events(self, now: datetime, channel_ids: Sequence[str] | None = None) -> list[EpgEvent]:
        """Stored events that have not ended yet.

        A snapshot is only useful for airings that are still ahead; returning
        finished events would let the planner act on a past schedule.
        """
        query = "SELECT * FROM epg_event WHERE stop > ?"
        params: list[object] = [now.isoformat()]
        if channel_ids is not None:
            placeholders = ",".join("?" for _ in channel_ids)
            query += f" AND channel_id IN ({placeholders})"
            params.extend(channel_ids)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [_event_from_row(row) for row in rows]

    def close(self) -> None:
        return None


def _event_from_row(row: sqlite3.Row) -> EpgEvent:
    tags = row["technical_tags"]
    try:
        technical_tags = tuple(json.loads(tags)) if tags else ()
    except (TypeError, ValueError):
        technical_tags = ()
    content_code = row["content_code"]
    return EpgEvent(
        channel_id=row["channel_id"],
        epg_id=row["epg_id"],
        event_id=row["event_id"],
        pdc=row["pdc"],
        start=datetime.fromisoformat(row["start"]),
        stop=datetime.fromisoformat(row["stop"]),
        title=row["title"],
        subtitle=row["subtitle"],
        description=row["description"],
        content_code=int(content_code) if content_code is not None else None,
        technical_tags=technical_tags,
        channel_name=row["channel_name"],
    )
