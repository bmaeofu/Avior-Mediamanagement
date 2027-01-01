"""Persistent metadata parsed from sidecars beside library videos."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from contextlib import closing
from pathlib import Path

from .content_genres import values_from_stored
from .library import normalize_title


_FIELDS = (
    "recorded_at",
    "year",
    "genre",
    "content_genres",
    "genre_source",
    "genre_checked",
    "info_line",
    "series_name",
    "series_name_source",
    "duration_minutes",
    "resolution",
    "audio",
    "errors",
    "log_status",
    "imdb_rating",
    "imdb_votes",
    "tmdb_rating",
    "tmdb_votes",
    "tmdb_id",
    "tmdb_scanned",
    "txt_title",
    "txt_series",
    "txt_scanned",
    "probe_scanned",
    "year_checked",
    "nfo_scanned",
    "nfo_year",
    "txt_year",
    "nfo_runtime",
    "txt_runtime",
    "video_runtime",
    "video_runtime_scanned",
    "nfo_score",
    "nfo_status",
    "nfo_mtime",
    "txt_mtime",
    "log_mtime",
    "sidecar_signature",
    "sidecar_scanned",
    "year_diff",
    "plot_sim_score",
    "nfo_score_type",
    "manual_work_key",
    "nfo_detail_scanned",
    "nfo_recommendation",
    "nfo_recommendation_key",
    "discrepancy_scanned",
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
        self._audio_cache: tuple[dict[str, str], dict[str, str]] | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS library_genre_llm (
                    series_key TEXT NOT NULL,
                    model TEXT NOT NULL,
                    prompt_version INTEGER NOT NULL,
                    genres TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (series_key, model, prompt_version)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS library_metadata (
                    path TEXT PRIMARY KEY NOT NULL,
                    video_mtime REAL NOT NULL,
                    recorded_at TEXT,
                    year INTEGER,
                    genre TEXT,
                    content_genres TEXT,
                    genre_source TEXT,
                    genre_checked INTEGER DEFAULT 0,
                    info_line TEXT,
                    series_name TEXT,
                    series_name_source TEXT,
                    duration_minutes INTEGER,
                    resolution TEXT,
                    audio TEXT,
                    errors INTEGER,
                    log_status TEXT,
                    imdb_rating REAL,
                    imdb_votes INTEGER,
                    tmdb_rating REAL,
                    tmdb_votes INTEGER,
                    tmdb_id TEXT,
                    tmdb_scanned INTEGER DEFAULT 0,
                    txt_title TEXT,
                    txt_series TEXT,
                    txt_scanned INTEGER DEFAULT 0,
                    probe_scanned INTEGER DEFAULT 0,
                    year_checked INTEGER DEFAULT 0,
                    nfo_scanned INTEGER DEFAULT 0,
                    nfo_year INTEGER,
                    txt_year INTEGER,
                    nfo_runtime INTEGER,
                    txt_runtime INTEGER,
                    video_runtime INTEGER,
                    video_runtime_scanned INTEGER DEFAULT 0,
                    nfo_score REAL,
                    nfo_status TEXT,
                    nfo_mtime REAL,
                    txt_mtime REAL,
                    log_mtime REAL,
                    sidecar_signature TEXT,
                    sidecar_scanned INTEGER DEFAULT 0,
                    year_diff INTEGER,
                    plot_sim_score REAL,
                    nfo_score_type TEXT,
                    manual_work_key TEXT,
                    nfo_detail_scanned INTEGER DEFAULT 0,
                    nfo_recommendation TEXT,
                    nfo_recommendation_key TEXT,
                    discrepancy_scanned INTEGER DEFAULT 0
                )
                """
            )
            columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(library_metadata)")
            }
            for name, kind in (
                ("content_genres", "TEXT"),
                ("genre_source", "TEXT"),
                ("genre_checked", "INTEGER DEFAULT 0"),
                ("series_name", "TEXT"),
                ("series_name_source", "TEXT"),
                ("imdb_rating", "REAL"),
                ("imdb_votes", "INTEGER"),
                ("tmdb_rating", "REAL"),
                ("tmdb_votes", "INTEGER"),
                ("tmdb_id", "TEXT"),
                ("tmdb_scanned", "INTEGER DEFAULT 0"),
                ("txt_title", "TEXT"),
                ("txt_series", "TEXT"),
                ("txt_scanned", "INTEGER DEFAULT 0"),
                ("probe_scanned", "INTEGER DEFAULT 0"),
                ("year_checked", "INTEGER DEFAULT 0"),
                ("nfo_scanned", "INTEGER DEFAULT 0"),
                ("nfo_year", "INTEGER"),
                ("txt_year", "INTEGER"),
                ("nfo_runtime", "INTEGER"),
                ("txt_runtime", "INTEGER"),
                ("video_runtime", "INTEGER"),
                ("video_runtime_scanned", "INTEGER DEFAULT 0"),
                ("nfo_score", "REAL"),
                ("nfo_status", "TEXT"),
                ("nfo_mtime", "REAL"),
                ("txt_mtime", "REAL"),
                ("log_mtime", "REAL"),
                ("sidecar_signature", "TEXT"),
                ("sidecar_scanned", "INTEGER DEFAULT 0"),
                ("year_diff", "INTEGER"),
                ("plot_sim_score", "REAL"),
                ("nfo_score_type", "TEXT"),
                ("manual_work_key", "TEXT"),
                ("nfo_detail_scanned", "INTEGER DEFAULT 0"),
                ("nfo_recommendation", "TEXT"),
                ("nfo_recommendation_key", "TEXT"),
                ("discrepancy_scanned", "INTEGER DEFAULT 0"),
            ):
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE library_metadata ADD COLUMN {name} {kind}"
                    )
            # ALTER TABLE runs inside a transaction; closing the connection
            # without this commit rolls every new column back, and the index
            # then fails to store the ratings while the worker looks stuck.
            connection.commit()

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

    def genres(self) -> list[str]:
        """Every genre the index has parsed - the filter's options.

        A distinct query over the table: the options must not depend on which
        page of the library a request happens to load.
        """
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT DISTINCT genre FROM library_metadata"
                " WHERE genre IS NOT NULL AND genre <> ''"
            ).fetchall()
        return sorted(str(row[0]) for row in rows)

    def scrape_discrepancies(
        self,
        limit: int = 100,
        offset: int = 0,
        sort: str = "path",
        order: str = "asc",
        root: str | None = None,
        filters: Mapping[str, str] | None = None,
    ) -> dict[str, object]:
        """Rows whose `.nfo` asks for a check, with optional stored filters."""
        allowed = {
            "path", "year", "nfo_year", "txt_year", "nfo_runtime", "video_runtime",
            "runtime_diff", "nfo_score", "year_diff", "plot_sim_score",
            "nfo_score_type", "nfo_status", "info_line", "tmdb_id", "genre",
            "content_genres", "resolution", "log_status", "nfo_recommendation",
        }
        filter_columns = allowed | {"title"}
        if sort not in allowed:
            sort = "path"
        direction = "DESC" if order == "desc" else "ASC"
        where = "LOWER(COALESCE(nfo_status, '')) LIKE 'check nfo file%'"
        params: list[object] = []
        if root:
            where += " AND path LIKE ?"
            params.append(root.rstrip("/") + "%")
        text_columns = {
            "path", "info_line", "tmdb_id", "genre", "content_genres",
            "resolution", "log_status", "nfo_status", "nfo_score_type",
            "nfo_recommendation",
        }

        def expression(column: str) -> str:
            if column == "runtime_diff":
                return "(nfo_runtime - video_runtime)"
            return column

        for key, raw in (filters or {}).items():
            if key not in filter_columns:
                continue
            value = str(raw).strip()
            if not value:
                continue
            if key == "title":
                # Match only the file name, not the genre/series directories.
                where += (
                    " AND LOWER(COALESCE(substr(path, length(rtrim(path,"
                    " replace(path, '/', ''))) + 1), '')) LIKE ?"
                )
                params.append(f"%{value.lower()}%")
                continue
            column = expression(key)
            if key == "nfo_recommendation" and value == "missing":
                where += " AND COALESCE(nfo_recommendation, '') NOT IN ('fits', 'mismatch')"
                continue
            if key in text_columns:
                where += f" AND LOWER(COALESCE({column}, '')) LIKE ?"
                params.append(f"%{value.lower()}%")
                continue
            match = re.fullmatch(r"(>=|<=|>|<|=)?\s*(-?\d+(?:[.,]\d+)?)", value)
            if match is None:
                where += f" AND CAST({column} AS TEXT) LIKE ?"
                params.append(f"%{value}%")
                continue
            operator = match.group(1) or "="
            where += f" AND {column} {operator} ?"
            params.append(float(match.group(2).replace(",", ".")))

        if sort in text_columns:
            sort_expr = f"COALESCE({expression(sort)}, '')"
            missing = f"({expression(sort)} IS NULL OR {expression(sort)} = '')"
            order_expr = f"({sort_expr}) COLLATE NOCASE {direction}"
        else:
            sort_expr = expression(sort)
            missing = f"{sort_expr} IS NULL"
            order_expr = f"{sort_expr} {direction}"
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            total = connection.execute(
                f"SELECT COUNT(*) FROM library_metadata WHERE {where}", params
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT path, video_mtime, year, nfo_year, txt_year, nfo_runtime,"
                " video_runtime, (nfo_runtime - video_runtime) AS runtime_diff,"
                " nfo_score, nfo_status, year_diff, plot_sim_score,"
                " nfo_score_type, nfo_recommendation, nfo_recommendation_key,"
                " info_line, tmdb_id, genre,"
                " content_genres, resolution, log_status FROM library_metadata"
                f" WHERE {where}"
                f" ORDER BY {missing} ASC, {order_expr}, path ASC"
                " LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["content_genres"] = values_from_stored(item.get("content_genres"))
            items.append(item)
        return {"rows": items, "total": total}

    def content_genres(self) -> list[str]:
        """Every canonical genre stored for a recording; filter options."""
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT content_genres FROM library_metadata"
                " WHERE content_genres IS NOT NULL AND content_genres <> ''"
            ).fetchall()
        values = {value for row in rows for value in values_from_stored(row[0])}
        return sorted(values, key=str.casefold)

    def resolutions(self) -> list[str]:
        """Every parsed resolution - the filter's options, best picture first."""
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT DISTINCT resolution FROM library_metadata"
                " WHERE resolution IS NOT NULL AND resolution <> ''"
            ).fetchall()

        def pixels(value: str) -> int:
            try:
                width, height = value.casefold().split("x", 1)
                return int(width) * int(height)
            except (TypeError, ValueError):
                return 0

        return sorted((str(row[0]) for row in rows), key=lambda value: (-pixels(value), value))

    def audios(self) -> list[str]:
        """Every parsed audio layout - the filter's options."""
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT DISTINCT audio FROM library_metadata"
                " WHERE audio IS NOT NULL AND audio <> ''"
            ).fetchall()
        order = {"5.1": 0, "2.0": 1, "1.0": 2}
        return sorted(
            (str(row[0]) for row in rows),
            key=lambda value: (order.get(value, 99), value),
        )

    def years(self) -> list[int]:
        """Every parsed release year - the filter's options."""
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                "SELECT DISTINCT year FROM library_metadata WHERE year IS NOT NULL"
            ).fetchall()
        return sorted(int(row[0]) for row in rows)

    def audio_layouts(self) -> tuple[dict[str, str], dict[str, str]]:
        """The best-known audio layout per recording name and per series.

        The timer overview has to state a layout for every planned recording,
        but the EPG names one for only a few channels. The recordings already in
        the library record it in their log: the same work, or other episodes
        of the same series, provide direct evidence. Built once; every write
        invalidates it.
        """
        if self._audio_cache is not None:
            return self._audio_cache
        by_name: dict[str, str] = {}
        heads: dict[str, Counter[str]] = {}
        with closing(sqlite3.connect(self.path)) as connection:
            for path, audio in connection.execute(
                "SELECT path, audio FROM library_metadata "
                "WHERE audio IS NOT NULL AND audio != ''"
            ):
                layout = str(audio)
                stem = Path(str(path)).stem
                by_name.setdefault(normalize_title(stem), layout)
                head = normalize_title(stem.partition(" - ")[0])
                if head:
                    heads.setdefault(head, Counter())[layout] += 1
        by_series = {
            head: counts.most_common(1)[0][0] for head, counts in heads.items()
        }
        self._audio_cache = (by_name, by_series)
        return self._audio_cache

    def upsert_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Atomically persist one completed batch of parsed metadata."""
        self._audio_cache = None
        values = (
            (row.get("path"), row.get("video_mtime"), *(row.get(field) for field in _FIELDS))
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(_UPSERT, values)

    def update_ratings_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill only the NFO ratings of rows whose other fields are current.

        A full re-read parses the log of every recording; the ratings live in a
        small XML file, so this pass costs a fraction of that.
        """
        values = (
            (
                row.get("imdb_rating"),
                row.get("imdb_votes"),
                row.get("tmdb_rating"),
                row.get("tmdb_votes"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET imdb_rating = ?, imdb_votes = ?,"
                    " tmdb_rating = ?, tmdb_votes = ?, nfo_scanned = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def update_tmdb_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill only the TMDB id of rows whose other fields are current.

        The GUI resolves marks from this column instead of reading the `.nfo`
        beside every displayed recording, so the media array stays asleep.
        """
        values = (
            (row.get("tmdb_id"), row.get("path"), row.get("video_mtime"))
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET tmdb_id = ?, tmdb_scanned = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def llm_genres_many(
        self, keys: Sequence[str], model: str, prompt_version: int
    ) -> dict[str, list[str]]:
        """Load verdicts for one provider/version; [] means explicit unknown."""
        if not keys:
            return {}
        found: dict[str, list[str]] = {}
        with closing(sqlite3.connect(self.path)) as connection:
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                placeholders = ", ".join("?" for _ in chunk)
                rows = connection.execute(
                    "SELECT series_key, genres FROM library_genre_llm"
                    f" WHERE series_key IN ({placeholders})"
                    " AND model = ? AND prompt_version = ?",
                    (*chunk, model, prompt_version),
                )
                for key, genres in rows:
                    found[key] = json.loads(genres)
        return found

    def set_llm_genres_batch(
        self, verdicts: Sequence[tuple[str, str, Sequence[str], int]]
    ) -> None:
        """Commit a batch with the provider and version that answered each item."""
        from datetime import datetime, timezone

        if not verdicts:
            return
        now = datetime.now(timezone.utc).isoformat()
        values = (
            (key, model, version, json.dumps(genres, ensure_ascii=False), now)
            for key, model, genres, version in verdicts
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "INSERT OR REPLACE INTO library_genre_llm"
                    " (series_key, model, prompt_version, genres, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    values,
                )

    def update_genres_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill only the genres of rows whose other fields are current."""
        values = (
            (
                row.get("content_genres"),
                row.get("genre_source"),
                row.get("genre_checked"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET content_genres = ?, genre_source = ?,"
                    " genre_checked = ? WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def update_sidecar_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Record the scanned sidecar version without parsing their contents."""
        values = (
            (
                row.get("txt_mtime"),
                row.get("log_mtime"),
                row.get("sidecar_signature"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET txt_mtime = ?, log_mtime = ?,"
                    " sidecar_signature = ?, sidecar_scanned = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )


    def update_discrepancy_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill the stored .nfo comparison values of current rows, once."""
        values = (
            (
                row.get("nfo_year"),
                row.get("txt_year"),
                row.get("nfo_runtime"),
                row.get("txt_runtime"),
                row.get("nfo_score"),
                row.get("nfo_status"),
                row.get("nfo_mtime"),
                row.get("year_diff"),
                row.get("plot_sim_score"),
                row.get("nfo_score_type"),
                row.get("manual_work_key"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET nfo_year = ?, txt_year = ?,"
                    " nfo_runtime = ?, txt_runtime = ?, nfo_score = ?,"
                    " nfo_status = ?, nfo_mtime = ?, year_diff = ?, plot_sim_score = ?,"
                    " nfo_score_type = ?, manual_work_key = ?, discrepancy_scanned = 1,"
                    " nfo_detail_scanned = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def update_recommendations_batch(
        self, rows: Sequence[Mapping[str, object]]
    ) -> None:
        """Store cached LLM recommendations for current rows."""
        values = (
            (
                row.get("nfo_recommendation"),
                row.get("nfo_recommendation_key"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET nfo_recommendation = ?,"
                    " nfo_recommendation_key = ?"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def update_video_runtime_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill the ffprobe runtime of current rows, once."""
        values = (
            (
                row.get("video_runtime"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET video_runtime = ?,"
                    " video_runtime_scanned = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def clear_nfo_fields(self, paths: Collection[str]) -> int:
        """Forget the .nfo-derived values after the file was deleted."""
        if not paths:
            return 0
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                cursor = connection.executemany(
                    "UPDATE library_metadata SET nfo_year = NULL, nfo_runtime = NULL,"
                    " nfo_score = NULL, nfo_status = NULL, nfo_mtime = NULL, year_diff = NULL,"
                    " plot_sim_score = NULL, nfo_score_type = NULL,"
                    " nfo_recommendation = NULL, nfo_recommendation_key = NULL,"
                    " tmdb_id = NULL, manual_work_key = NULL, imdb_rating = NULL,"
                    " imdb_votes = NULL, tmdb_rating = NULL, tmdb_votes = NULL,"
                    " nfo_scanned = 0, nfo_detail_scanned = 0, discrepancy_scanned = 0,"
                    " video_runtime_scanned = 0, year_checked = 0,"
                    " year = txt_year WHERE path = ?",
                    ((path,) for path in paths),
                )
                return cursor.rowcount

    def update_nfo_fields(self, rows: Sequence[Mapping[str, object]]) -> int:
        """Store the values of a freshly rescraped or marked .nfo."""
        values = (
            (
                row.get("nfo_year"),
                row.get("nfo_runtime"),
                row.get("nfo_score"),
                row.get("nfo_status"),
                row.get("nfo_mtime"),
                row.get("year_diff"),
                row.get("plot_sim_score"),
                row.get("nfo_score_type"),
                row.get("manual_work_key"),
                row.get("tmdb_id"),
                row.get("imdb_rating"),
                row.get("imdb_votes"),
                row.get("tmdb_rating"),
                row.get("tmdb_votes"),
                row.get("year"),
                row.get("path"),
                row.get("video_mtime"),
            )
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                cursor = connection.executemany(
                    "UPDATE library_metadata SET nfo_year = ?, nfo_runtime = ?,"
                    " nfo_score = ?, nfo_status = ?, nfo_mtime = ?, year_diff = ?,"
                    " plot_sim_score = ?, nfo_score_type = ?, manual_work_key = ?,"
                    " tmdb_id = ?, tmdb_scanned = 1,"
                    " imdb_rating = ?, imdb_votes = ?, tmdb_rating = ?,"
                    " tmdb_votes = ?, year = ?,"
                    " nfo_recommendation = NULL, nfo_recommendation_key = NULL,"
                    " nfo_scanned = 1, nfo_detail_scanned = 1,"
                    " discrepancy_scanned = 1, year_checked = 1"
                    " WHERE path = ? AND video_mtime = ?",
                    values,
                )
                return cursor.rowcount

    def update_txt_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Fill only the .txt Title/Series of rows whose other fields are current."""
        values = (
            (row.get("txt_title"), row.get("txt_series"), row.get("path"), row.get("video_mtime"))
            for row in rows
        )
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.executemany(
                    "UPDATE library_metadata SET txt_title = ?, txt_series = ?,"
                    " txt_scanned = 1 WHERE path = ? AND video_mtime = ?",
                    values,
                )

    def remove_missing(self, paths: Collection[str]) -> int:
        """Delete entries outside the current library snapshot."""
        self._audio_cache = None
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
