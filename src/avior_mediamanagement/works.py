"""File paths and the TMDB id of the film they belong to.

The film database owns that mapping - its movies table lists the media files of
every film, as Kodi sees them. This table is a copy of it, refreshed through the
film database's `/api/collection/works`, so a library row carries the film's
identity without reading its `.nfo`: with it come the account's marks, which are
keyed by that id. Both spellings of a path are stored - Kodi's root and the
library root - so whichever view a row comes from finds its film.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Iterable, Mapping, Sequence
from pathlib import Path


class Works:
    """SQLite store for the path-to-film mapping, replaced wholesale on sync."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS work_files (
                path TEXT PRIMARY KEY,
                tmdb_id INTEGER NOT NULL,
                titel TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def tmdb_for(self, path: str) -> int | None:
        row = self._db.execute(
            "SELECT tmdb_id FROM work_files WHERE path = ?", (path,)
        ).fetchone()
        return int(row["tmdb_id"]) if row is not None else None

    def all_ids(self) -> set[int]:
        """Every TMDB id the film database knows - the complement of "new"."""
        rows = self._db.execute("SELECT DISTINCT tmdb_id FROM work_files").fetchall()
        return {int(row["tmdb_id"]) for row in rows}

    def count(self) -> int:
        return int(
            self._db.execute("SELECT COUNT(*) AS n FROM work_files").fetchone()["n"]
        )

    def replace(self, entries: Iterable[tuple[str, int, str]]) -> int:
        """Swap the whole table for the given `(path, tmdb_id, title)` rows.

        The film database is the source; a partial update would let a renamed
        file keep the film it no longer belongs to.
        """
        rows = list(entries)
        now = datetime.now(timezone.utc).isoformat()
        with self._db:
            self._db.execute("DELETE FROM work_files")
            self._db.executemany(
                "INSERT OR IGNORE INTO work_files (path, tmdb_id, titel, updated_at)"
                " VALUES (?, ?, ?, ?)",
                [(path, tmdb_id, title, now) for path, tmdb_id, title in rows],
            )
        return len(rows)


def work_entries(
    works: Sequence[Mapping[str, object]],
    *,
    kodi_roots: Sequence[str],
) -> list[tuple[str, int, str]]:
    """Every path of every film, in Kodi's spelling and in the library's.

    `works` are the film database's rows: `pfade` under Kodi's root (`/media`),
    and the library sees the same files under one of `kodi_roots`.
    """
    entries: list[tuple[str, int, str]] = []
    seen: set[str] = set()
    for work in works:
        tmdb_id = int(work["tmdb_id"])
        title = str(work.get("titel") or "")
        for raw in work.get("pfade") or ():
            path = str(raw)
            spellings = [path]
            for root in kodi_roots:
                mapped = path.replace("/media/", root.rstrip("/") + "/", 1)
                if mapped != path:
                    spellings.append(mapped)
            for spelling in spellings:
                if spelling not in seen:
                    seen.add(spelling)
                    entries.append((spelling, tmdb_id, title))
    return entries
