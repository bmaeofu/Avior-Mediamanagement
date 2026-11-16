"""Per-user marks on library recordings: seen, and still to watch.

One row per account and *work*, not per file: the key is Avior-Go's comparison key
of the name without its quality suffix, so a mark covers every copy of the same
film or episode ("X.mkv" and "X (720p, STEREO).mkv"). Two people browsing the same
library keep their own list. A work whose marks are both cleared loses its row
instead of leaving a pair of zeros behind.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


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
        return {"watched": bool(watched), "wanted": bool(wanted)}

    def close(self) -> None:
        self._db.close()
