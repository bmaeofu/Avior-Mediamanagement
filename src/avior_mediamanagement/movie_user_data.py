"""Ratings, watch status and notes for the film database, per account.

The film database keeps the films; these three marks belong to a person and live
here, keyed by this service's account name, so the login of the main application
covers both. One row per account and TMDB id: the same row carries the mark of a
film regardless of how many copies of it the collection holds. A row whose three
values are all cleared is deleted instead of leaving an empty record behind.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

STATUSES = ("neu", "schauen", "gesehen", "kein_interesse")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class MovieUserData:
    """SQLite store for the three marks, keyed by account name and TMDB id."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS movie_user_data (
                username TEXT NOT NULL,
                tmdb_id INTEGER NOT NULL,
                rating INTEGER CHECK (rating BETWEEN 1 AND 5),
                status TEXT CHECK (status IN ('neu', 'schauen', 'gesehen', 'kein_interesse')),
                note TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (username, tmdb_id)
            )
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def mine(self, username: str) -> dict[int, dict[str, object]]:
        """The marks of one account, by TMDB id."""
        rows = self._db.execute(
            "SELECT tmdb_id, rating, status, note FROM movie_user_data WHERE username = ?",
            (username,),
        ).fetchall()
        return {
            int(row["tmdb_id"]): {
                "rating": row["rating"],
                "status": row["status"],
                "note": row["note"],
            }
            for row in rows
        }

    def ratings(self) -> dict[int, dict[str, object]]:
        """The average of every account's rating, by TMDB id."""
        rows = self._db.execute(
            "SELECT tmdb_id, ROUND(AVG(rating), 1) AS avg, COUNT(rating) AS count"
            " FROM movie_user_data WHERE rating IS NOT NULL GROUP BY tmdb_id"
        ).fetchall()
        return {
            int(row["tmdb_id"]): {"avg": row["avg"], "count": int(row["count"])}
            for row in rows
        }

    def status_ids(self, username: str, status: str) -> list[int]:
        """Films one account carries exactly this status for."""
        rows = self._db.execute(
            "SELECT tmdb_id FROM movie_user_data WHERE username = ? AND status = ?"
            " ORDER BY tmdb_id",
            (username, status),
        ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def ids_with_other_status(self, username: str, status: str) -> list[int]:
        """Films one account carries any status but this one for."""
        rows = self._db.execute(
            "SELECT tmdb_id FROM movie_user_data WHERE username = ?"
            " AND status IS NOT NULL AND status <> ? ORDER BY tmdb_id",
            (username, status),
        ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def rated_ids(self, username: str, minimum: int) -> list[int]:
        """Films one account rated with at least this many stars."""
        rows = self._db.execute(
            "SELECT tmdb_id FROM movie_user_data WHERE username = ? AND rating >= ?"
            " ORDER BY tmdb_id",
            (username, minimum),
        ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def ids_by_average(self) -> list[int]:
        """Rated films, best average first - the order the collection shows."""
        rows = self._db.execute(
            "SELECT tmdb_id FROM movie_user_data WHERE rating IS NOT NULL"
            " GROUP BY tmdb_id ORDER BY AVG(rating) DESC, tmdb_id"
        ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def set_rating(self, username: str, tmdb_id: int, sterne: int) -> None:
        self._write(username, tmdb_id, "rating", sterne)

    def set_status(self, username: str, tmdb_id: int, status: str) -> None:
        self._write(username, tmdb_id, "status", status)

    def set_note(self, username: str, tmdb_id: int, text: str) -> None:
        self._write(username, tmdb_id, "note", text)

    def delete_note(self, username: str, tmdb_id: int) -> None:
        self._write(username, tmdb_id, "note", None)

    def _write(
        self, username: str, tmdb_id: int, column: str, value: object
    ) -> None:
        """Write the one column a caller owns; the other two stay untouched."""
        self._db.execute(
            f"INSERT INTO movie_user_data (username, tmdb_id, {column}, updated_at)"
            f" VALUES (?, ?, ?, ?)"
            f" ON CONFLICT(username, tmdb_id) DO UPDATE SET"
            f" {column} = excluded.{column}, updated_at = excluded.updated_at",
            (username, tmdb_id, value, _now()),
        )
        self._db.execute(
            "DELETE FROM movie_user_data WHERE username = ? AND tmdb_id = ?"
            " AND rating IS NULL AND status IS NULL AND note IS NULL",
            (username, tmdb_id),
        )
        self._db.commit()
