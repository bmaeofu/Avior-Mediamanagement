"""File paths and the TMDB id of the film they belong to.

The film database stores that mapping: its movies table lists the media files of
every film, as Kodi sees them. This table is a copy of it, refreshed through the
film database's `/api/collection/works`, so a library row includes the film's
identity without reading its `.nfo`: with it come the account's marks, which are
keyed by that id. Both spellings of a path are stored - Kodi's root and the
library root - so whichever view a row comes from finds its film.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from typing import Iterable, Mapping, Sequence
from pathlib import Path

_WorkEntry = tuple[str, int, str, float | None, str, int | None]


class Works:
    """SQLite store for the path-to-film mapping, replaced wholesale on sync."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # One connection serves every thread (requests, the planner, the
        # metadata worker); every access goes through this lock, as in
        # MediaMarks, so a replace() transaction is never observed half done.
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS work_files (
                path TEXT PRIMARY KEY,
                tmdb_id INTEGER NOT NULL,
                titel TEXT NOT NULL,
                imdb_rating REAL,
                imdb_votes INTEGER,
                updated_at TEXT NOT NULL
            )
            """
        )
        columns = {
            str(row[1])
            for row in self._db.execute("PRAGMA table_info(work_files)")
        }
        if "imdb_rating" not in columns:
            self._db.execute("ALTER TABLE work_files ADD COLUMN imdb_rating REAL")
        if "imdb_votes" not in columns:
            self._db.execute("ALTER TABLE work_files ADD COLUMN imdb_votes INTEGER")
        if "genres" not in columns:
            self._db.execute("ALTER TABLE work_files ADD COLUMN genres TEXT")
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def tmdb_for(self, path: str) -> int | None:
        with self._lock:
            row = self._db.execute(
                "SELECT tmdb_id FROM work_files WHERE path = ?", (path,)
            ).fetchone()
            return int(row["tmdb_id"]) if row is not None else None

    def imdb_for(self, path: str) -> float | None:
        """The film's IMDb rating, as the film database scraped it."""
        with self._lock:
            row = self._db.execute(
                "SELECT imdb_rating FROM work_files WHERE path = ?", (path,)
            ).fetchone()
        if row is None or row["imdb_rating"] is None:
            return None
        return float(row["imdb_rating"])

    def path_genres(self) -> dict[str, str]:
        """The film's raw genre JSON per path, for the genre fill."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, genres FROM work_files WHERE genres IS NOT NULL"
            ).fetchall()
        return {str(row["path"]): str(row["genres"]) for row in rows}

    def path_ratings(self) -> dict[str, dict[str, object]]:
        """TMDB id, IMDb rating and vote count per path for chat queries."""
        with self._lock:
            rows = self._db.execute(
                "SELECT path, tmdb_id, imdb_rating, imdb_votes FROM work_files"
            ).fetchall()
        return {
            str(row["path"]): {
                "tmdb_id": int(row["tmdb_id"]),
                "imdb_rating": row["imdb_rating"],
                "imdb_votes": row["imdb_votes"],
            }
            for row in rows
        }

    def imdb_ratings(self) -> dict[str, float]:
        """Every rated path in one read.

        The rating filter needs the rating of every recording; one query per
        path would run 69,000 statements per request. One scan of the small
        works table answers the whole filter.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT path, imdb_rating FROM work_files WHERE imdb_rating IS NOT NULL"
            ).fetchall()
        return {str(row["path"]): float(row["imdb_rating"]) for row in rows}

    def imdb_votes(self) -> dict[str, int]:
        """Known IMDb vote counts per path, including zero."""
        with self._lock:
            return dict(self._db.execute(
                "SELECT path, imdb_votes FROM work_files WHERE imdb_votes IS NOT NULL"
            ))

    def all_ids(self) -> set[int]:
        """Every TMDB id the film database knows - the complement of "new"."""
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT tmdb_id FROM work_files"
            ).fetchall()
            return {int(row["tmdb_id"]) for row in rows}

    def count(self) -> int:
        with self._lock:
            return int(
                self._db.execute("SELECT COUNT(*) AS n FROM work_files").fetchone()["n"]
            )

    def replace(self, entries: Iterable[_WorkEntry]) -> int:
        """Swap the table for `(path, tmdb_id, title, rating, genres, votes)` rows.

        The film database is the source; a partial update would let a renamed
        file keep the film it no longer belongs to.
        """
        rows = list(entries)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._db:
                self._db.execute("DELETE FROM work_files")
                self._db.executemany(
                    "INSERT OR IGNORE INTO work_files"
                    " (path, tmdb_id, titel, imdb_rating, genres, imdb_votes, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ((*row, now) for row in rows),
                )
        return len(rows)


def work_entries(
    works: Sequence[Mapping[str, object]],
    *,
    kodi_roots: Sequence[str],
) -> list[_WorkEntry]:
    """Every path of every film, in Kodi's spelling and in the library's.

    `works` are the film database's rows: `pfade` under Kodi's root (`/media`),
    and the library sees the same files under one of `kodi_roots`. The IMDb
    rating and vote count come along, so recommendations need no second request.
    """
    entries: list[_WorkEntry] = []
    seen: set[str] = set()
    for work in works:
        tmdb_id = int(work["tmdb_id"])
        title = str(work.get("titel") or "")
        raw_genres = work.get("genres")
        genres = str(raw_genres) if isinstance(raw_genres, str) and raw_genres else "[]"
        try:
            raw_rating = work.get("imdb_bewertung")
            imdb_rating = float(raw_rating) if raw_rating is not None else None
        except (TypeError, ValueError):
            imdb_rating = None
        raw_votes = work.get("imdb_stimmen")
        imdb_votes = raw_votes if type(raw_votes) is int and 0 <= raw_votes < 2**63 else None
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
                    entries.append((spelling, tmdb_id, title, imdb_rating, genres, imdb_votes))
    return entries
