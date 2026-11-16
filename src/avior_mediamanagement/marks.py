"""Per-user marks on library recordings: seen, and still to watch.

One row per account and *work*, not per file: the key is Avior-Go's comparison key
of the name without its quality suffix, so a mark covers every copy of the same
film or episode ("X.mkv" and "X (720p, STEREO).mkv"). Two people browsing the same
library keep their own list. A work whose marks are both cleared loses its row
instead of leaving a pair of zeros behind.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from .library import duplicate_key
from .planner import name_without_tier

# "<uniqueid type=\"tmdb\" default=\"true\">852148</uniqueid>" - the scraped id,
# the one identity that survives a remake with the same name.
_TMDB_ID = re.compile(r'<uniqueid[^>]*type="tmdb"[^>]*>(\d+)<', re.IGNORECASE)
_TMDB_TAG = re.compile(r"<tmdbid>(\d+)<", re.IGNORECASE)


def nfo_tmdb_id(recording: Path) -> str | None:
    """The TMDB id the scraped `.nfo` beside a recording carries, if any."""
    nfo = recording.with_suffix(".nfo")
    try:
        text = nfo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _TMDB_ID.search(text) or _TMDB_TAG.search(text)
    return match.group(1) if match else None


def mark_candidates(recording: Path, strip_patterns: Sequence[str] = ()) -> list[str]:
    """Every key a recording answers to, best first.

    The scraped TMDB id comes first: it survives a remake that shares the name.
    Without one, Avior's comparison key of the name - quality suffix dropped, strip
    patterns removed - is the identity, and the alias table joins the two.
    """
    keys: list[str] = []
    tmdb = nfo_tmdb_id(recording)
    if tmdb:
        keys.append(f"tmdb:{tmdb}")
    name = duplicate_key(name_without_tier(recording.stem), strip_patterns)
    if name:
        keys.append(f"name:{name}")
    return keys


class LibraryMarks:
    """SQLite store for the marks, keyed by account name and work."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS marks (
                username TEXT NOT NULL,
                mark_key TEXT NOT NULL,
                watched INTEGER NOT NULL DEFAULT 0,
                wanted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (username, mark_key)
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS mark_aliases (
                username TEXT NOT NULL,
                alias_key TEXT NOT NULL,
                work_key TEXT NOT NULL,
                PRIMARY KEY (username, alias_key)
            )
            """
        )
        self._db.commit()

    def resolve(self, username: str, candidates: Sequence[str]) -> str:
        """The work key a file belongs to: an existing binding wins.

        A mark set on a copy that had an `.nfo` is found again by a copy that has
        none, because the name key was bound to the TMDB key when it was set.
        """
        for candidate in candidates:
            row = self._db.execute(
                "SELECT work_key FROM mark_aliases WHERE username = ? AND alias_key = ?",
                (username, candidate),
            ).fetchone()
            if row is not None:
                return str(row[0])
        return candidates[0] if candidates else ""

    def bind(self, username: str, work_key: str, candidates: Sequence[str]) -> None:
        """Remember every key of the file for this work, without stealing one."""
        for candidate in candidates:
            self._db.execute(
                """
                INSERT INTO mark_aliases (username, alias_key, work_key)
                VALUES (?, ?, ?)
                ON CONFLICT(username, alias_key) DO NOTHING
                """,
                (username, candidate, work_key),
            )
        self._db.commit()

    def all(self, username: str) -> dict[str, dict[str, bool]]:
        """Every mark of one account, keyed by the Avior name key of the work."""
        rows = self._db.execute(
            "SELECT mark_key, watched, wanted FROM marks WHERE username = ?", (username,)
        )
        return {
            key: {"watched": bool(watched), "wanted": bool(wanted)}
            for key, watched, wanted in rows
        }

    def watched_keys(self, username: str) -> frozenset[str]:
        rows = self._db.execute(
            "SELECT mark_key FROM marks WHERE username = ? AND watched = 1", (username,)
        )
        return frozenset(key for (key,) in rows)

    def wanted_keys(self, username: str) -> frozenset[str]:
        rows = self._db.execute(
            "SELECT mark_key FROM marks WHERE username = ? AND wanted = 1", (username,)
        )
        return frozenset(key for (key,) in rows)

    def set(
        self,
        username: str,
        mark_key: str,
        candidates: Sequence[str] = (),
        *,
        watched: bool | None = None,
        wanted: bool | None = None,
    ) -> dict[str, bool]:
        """Set the marks a caller names; `None` keeps the stored value."""
        row = self._db.execute(
            "SELECT watched, wanted FROM marks WHERE username = ? AND mark_key = ?",
            (username, mark_key),
        ).fetchone()
        current_watched, current_wanted = row if row is not None else (0, 0)
        if watched is None:
            watched = bool(current_watched)
        if wanted is None:
            wanted = bool(current_wanted)
        if not watched and not wanted:
            self._db.execute(
                "DELETE FROM marks WHERE username = ? AND mark_key = ?",
                (username, mark_key),
            )
            self._db.execute(
                "DELETE FROM mark_aliases WHERE username = ? AND work_key = ?",
                (username, mark_key),
            )
            self._db.commit()
            return {"watched": False, "wanted": False}
        self._db.execute(
            """
            INSERT INTO marks (username, mark_key, watched, wanted, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(username, mark_key) DO UPDATE SET
                watched = excluded.watched,
                wanted = excluded.wanted,
                updated_at = excluded.updated_at
            """,
            (
                username,
                mark_key,
                int(watched),
                int(wanted),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._db.commit()
        if candidates:
            self.bind(username, mark_key, candidates)
        return {"watched": bool(watched), "wanted": bool(wanted)}

    def close(self) -> None:
        self._db.close()
