from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from avior_mediamanagement.library_metadata import LibraryMetadataIndex


def row(path: str, video_mtime: float, **fields: object) -> dict[str, object]:
    return {"path": path, "video_mtime": video_mtime, **fields}


def test_metadata_survives_reopen_and_nullable_fields_stay_missing(tmp_path) -> None:
    database = tmp_path / "library-metadata.sqlite"
    index = LibraryMetadataIndex(database)
    index.upsert_batch(
        [
            row(
                "/media/Film.mkv",
                123.5,
                recorded_at="2026-11-20T19:38:00",
                info_line="Dokumentation",
            )
        ]
    )

    reopened = LibraryMetadataIndex(database)
    saved = reopened.get("/media/Film.mkv", 123.5)

    assert saved is not None
    assert saved["recorded_at"] == "2026-11-20T19:38:00"
    assert saved["year"] is None
    assert saved["genre"] is None
    assert saved["info_line"] == "Dokumentation"

def test_existing_metadata_schema_adds_series_name_without_losing_rows(tmp_path) -> None:
    database = tmp_path / "library-metadata.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE library_metadata (
                path TEXT PRIMARY KEY NOT NULL,
                video_mtime REAL NOT NULL,
                recorded_at TEXT,
                year INTEGER,
                genre TEXT,
                info_line TEXT,
                duration_minutes INTEGER,
                resolution TEXT,
                audio TEXT,
                errors INTEGER,
                log_status TEXT
            )
            """
        )
        connection.execute(
            "INSERT INTO library_metadata (path, video_mtime, info_line) VALUES (?, ?, ?)",
            ("/media/Film.mkv", 123.5, "Dokumentation"),
        )

    upgraded = LibraryMetadataIndex(database).get("/media/Film.mkv", 123.5)

    assert upgraded is not None
    assert upgraded["series_name"] is None
    assert upgraded["series_name_source"] is None
    assert upgraded["info_line"] == "Dokumentation"


def test_changed_video_mtime_replaces_the_stale_row(tmp_path) -> None:
    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    index.upsert_batch([row("/media/Film.mkv", 123.5, duration_minutes=42)])

    assert index.get("/media/Film.mkv", 124.0) is None
    index.upsert_batch([row("/media/Film.mkv", 124.0, duration_minutes=51)])

    assert index.get("/media/Film.mkv", 123.5) is None
    assert index.get("/media/Film.mkv", 124.0)["duration_minutes"] == 51


def test_get_many_matches_path_and_current_video_mtime_beyond_sqlite_parameter_limit(
    tmp_path,
) -> None:
    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    saved = [row(f"/media/Film-{number}.mkv", float(number)) for number in range(1100)]
    index.upsert_batch(saved)
    snapshot = [(entry["path"], entry["video_mtime"]) for entry in saved]
    snapshot[0] = (snapshot[0][0], -1.0)

    result = index.get_many(snapshot)

    assert len(result) == 1099
    assert "/media/Film-0.mkv" not in result
    assert "/media/Film-1099.mkv" in result


def test_batch_write_rolls_back_all_rows_on_constraint_failure(tmp_path) -> None:
    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")

    with pytest.raises(sqlite3.IntegrityError):
        index.upsert_batch(
            [
                row("/media/Good.mkv", 123.5, year=2020),
                row(None, 124.0),  # type: ignore[arg-type]
            ]
        )

    assert index.get("/media/Good.mkv", 123.5) is None


def test_remove_missing_deletes_stale_paths(tmp_path) -> None:
    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    index.upsert_batch(
        [row("/media/Keep.mkv", 1.0), row("/media/Remove.mkv", 2.0)]
    )

    assert index.remove_missing(["/media/Keep.mkv"]) == 1
    assert index.get("/media/Keep.mkv", 1.0) is not None
    assert index.get("/media/Remove.mkv", 2.0) is None


def test_update_genres_batch_touches_only_current_rows(tmp_path) -> None:
    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    index.upsert_batch(
        [
            row("/media/Current.mkv", 1.0),
            row("/media/Replaced.mkv", 1.0),
        ]
    )

    index.update_genres_batch(
        [
            row(
                "/media/Current.mkv",
                1.0,
                content_genres='["Krimi"]',
                genre_source="epg",
                genre_checked=0,
            ),
            # The file was replaced after the genre job read it.
            row(
                "/media/Replaced.mkv",
                2.0,
                content_genres='["Drama"]',
                genre_source="epg",
                genre_checked=0,
            ),
            # The file was removed after the genre job read it.
            row(
                "/media/Removed.mkv",
                1.0,
                content_genres='["Dokumentation"]',
                genre_source="epg",
                genre_checked=0,
            ),
        ]
    )

    assert index.get("/media/Current.mkv", 1.0)["content_genres"] == '["Krimi"]'
    assert index.get("/media/Replaced.mkv", 1.0)["content_genres"] is None
    assert index.get("/media/Removed.mkv", 1.0) is None


def test_audio_layouts_map_names_and_series(tmp_path) -> None:
    """The timer rows take the layout from a copy, or from the series' episodes."""
    index = LibraryMetadataIndex(tmp_path / "meta.sqlite")
    index.upsert_batch(
        [
            {
                "path": "/media/tv/SerienHD/Küchen der Welt/Küchen der Welt - A.mkv",
                "video_mtime": 1.0,
                "audio": "2.0",
                "series_name": "Küchen der Welt",
            },
            {
                "path": "/media/tv/SerienHD/Küchen der Welt/Küchen der Welt - B.mkv",
                "video_mtime": 1.0,
                "audio": "2.0",
                "series_name": "Küchen der Welt",
            },
            {
                "path": "/media/tv/FilmeHD/Alles gelogen.mkv",
                "video_mtime": 1.0,
                "audio": "5.1",
                "series_name": "",
            },
        ]
    )

    by_name, by_series = index.audio_layouts()

    assert by_name["allesgelogen"] == "5.1"
    assert by_series["küchenderwelt"] == "2.0"

    # A write invalidates the map, so a new recording is picked up at once.
    index.upsert_batch(
        [{"path": "/media/tv/FilmeHD/Neu.mkv", "video_mtime": 2.0, "audio": "5.0"}]
    )
    by_name, _series = index.audio_layouts()
    assert by_name["neu"] == "5.0"


def test_an_old_metadata_table_gains_the_rating_columns(tmp_path: Path) -> None:
    """ALTER TABLE needs a commit; without it the worker cannot store ratings."""
    import sqlite3

    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    path = tmp_path / "library-metadata.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE library_metadata (
                path TEXT PRIMARY KEY NOT NULL,
                video_mtime REAL NOT NULL,
                recorded_at TEXT,
                year INTEGER,
                genre TEXT,
                info_line TEXT,
                duration_minutes INTEGER,
                resolution TEXT,
                audio TEXT,
                errors INTEGER,
                log_status TEXT
            )
            """
        )

    LibraryMetadataIndex(path)

    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(library_metadata)")}
    assert {
        "series_name",
        "series_name_source",
        "imdb_rating",
        "imdb_votes",
        "tmdb_rating",
        "tmdb_votes",
        "nfo_scanned",
    } <= columns


def test_the_rating_update_touches_only_the_four_columns(tmp_path: Path) -> None:
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    index = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    index.upsert_batch(
        [
            {
                "path": "/media/tv/Film.mkv",
                "video_mtime": 1.0,
                "year": 1999,
                "genre": "krimi",
                "imdb_rating": 6.0,
                "tmdb_rating": None,
                "nfo_scanned": 0,
            }
        ]
    )
    index.update_ratings_batch(
        [
            {
                "path": "/media/tv/Film.mkv",
                "video_mtime": 1.0,
                "imdb_rating": 5.8,
                "imdb_votes": 68,
                "tmdb_rating": 5.8,
                "tmdb_votes": 4,
            }
        ]
    )

    row = index.get("/media/tv/Film.mkv", 1.0)
    assert row is not None
    assert row["year"] == 1999
    assert row["genre"] == "krimi"
    assert (row["imdb_rating"], row["imdb_votes"]) == (5.8, 68)
    assert (row["tmdb_rating"], row["tmdb_votes"]) == (5.8, 4)
    assert row["nfo_scanned"] == 1
