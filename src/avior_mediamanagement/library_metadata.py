"""Persistent metadata parsed from sidecars beside library videos."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Mapping, Sequence
from contextlib import closing
from pathlib import Path


_FIELDS = (
    "recorded_at",
    "year",
    "genre",
    "info_line",
    "series_name",
    "series_name_source",
    "duration_minutes",
    "resolution",
    "audio",
    "errors",
    "log_status",
)
_COLUMNS = ", ".join(_FIELDS)
_PLACEHOLDERS = ", ".join("?" for _ in range(len(_FIELDS) + 2))
_UPSERT = f"""
    INSERT INTO library_metadata (path, video_mtime, {_COLUMNS})
    VALUES ({_PLACEHOLDERS})
    ON CONFLICT(path) DO UPDATE SET
        video_mtime = excluded.video_mtime,
        {", ".join(f"{field} = excluded.{field}" for field in _FIELDS)}
"""


class LibraryMetadataIndex:
    """Store parsed metadata, invalidated by the video file's modification time."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS library_metadata (
                    path TEXT PRIMARY KEY NOT NULL,
                    video_mtime REAL NOT NULL,
                    recorded_at TEXT,
                    year INTEGER,
                    genre TEXT,
                    info_line TEXT,
                    series_name TEXT,
                    series_name_source TEXT,
                    duration_minutes INTEGER,
                    resolution TEXT,
                    audio TEXT,
                    errors INTEGER,
                    log_status TEXT
                )
                """
            )
            columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(library_metadata)")
            }
            if "series_name" not in columns:
                connection.execute("ALTER TABLE library_metadata ADD COLUMN series_name TEXT")
            if "series_name_source" not in columns:
                connection.execute(
                    "ALTER TABLE library_metadata ADD COLUMN series_name_source TEXT"
                )

    def get(self, path: str, video_mtime: float) -> dict[str, object] | None:
        """Return metadata only for the version currently in the library."""
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM library_metadata WHERE path = ?", (path,)
            ).fetchone()
        if row is None or row["video_mtime"] != video_mtime:
            return None
        return dict(row)

    def get_many(
        self, paths: Sequence[tuple[str, float]]
    ) -> dict[str, dict[str, object]]:
        """Load matching metadata in bounded queries, respecting SQLite limits."""
        expected = dict(paths)
        if not expected:
            return {}

        found: dict[str, dict[str, object]] = {}
        keys = tuple(expected)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                placeholders = ", ".join("?" for _ in chunk)
                rows = connection.execute(
                    f"SELECT * FROM library_metadata WHERE path IN ({placeholders})",
                    chunk,
                )
                for row in rows:
                    path = str(row["path"])
                    if row["video_mtime"] == expected[path]:
                        found[path] = dict(row)
        return found

    def upsert_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Atomically persist one completed batch of parsed metadata."""
        values = (
            (row.get("path"), row.get("video_mtime"), *(row.get(field) for field in _FIELDS))
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(_UPSERT, values)

    def remove_missing(self, paths: Collection[str]) -> int:
        """Delete entries outside the current library snapshot."""
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    "CREATE TEMP TABLE current_library_paths (path TEXT PRIMARY KEY)"
                )
                connection.executemany(
                    "INSERT INTO current_library_paths (path) VALUES (?)",
                    ((path,) for path in paths),
                )
                cursor = connection.execute(
                    """
                    DELETE FROM library_metadata
                    WHERE NOT EXISTS (
                        SELECT 1 FROM current_library_paths
                        WHERE current_library_paths.path = library_metadata.path
                    )
                    """
                )
                return cursor.rowcount
