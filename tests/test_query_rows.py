from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from avior_mediamanagement import procedures
from avior_mediamanagement.config import load_config
from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.library import MovieFile

PATTERNS = load_config("config.example.yaml", {}).series.episode_patterns


def _movie(stem: str, *, modified: float = 1_700_000_000.0) -> MovieFile:
    return MovieFile(
        path=Path(f"/media/tv/{stem}.mkv"),
        canonical_key=stem.casefold(),
        aliases=(),
        year=1999,
        log_status="ok",
        metadata=None,
        duration_seconds=5400.0,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2, 6),
        modified=modified,
    )


def test_library_rows_publish_the_scanned_fields(tmp_path: Path) -> None:
    movie = _movie("Babylon Berlin", modified=1_700_000_000.0)
    metadata = {
        movie.path.as_posix(): {
            "video_mtime": movie.modified,
            "year": 2017,
            "genre": "Krimi",
            "duration_minutes": 45,
            "recorded_at": "2026-11-20T19:38:00",
        }
    }
    rows = procedures.library_query_rows([movie], metadata)
    assert rows == [
        {
            "title": "Babylon Berlin",
            "path": movie.path.as_posix(),
            "year": 2017,
            "genre": "Krimi",
            "content_genres": "",
            "log_status": "ok",
            "width": 1920,
            "height": 1080,
            "resolution": "1920x1080",
            "audio": "5.1",
            "audio_channels": 6,
            "errors": None,
            "duration_minutes": 45,
            "recorded_at": "2026-11-20T19:38:00",
            "recorded_year": 2026,
            "modified": datetime.fromtimestamp(movie.modified).isoformat(timespec="minutes"),
            "imdb_rating": None,
            "tmdb_rating": None,
            "rating": None,
            "mark_status": None,
            "film_db_tmdb_id": None,
        }
    ]


def test_library_rows_prefer_indexed_audio_and_resolution() -> None:
    movie = replace(
        _movie("Ohne Scanqualitaet"),
        width=None,
        height=None,
        audio_channels=(),
    )
    metadata = {
        movie.path.as_posix(): {
            "video_mtime": movie.modified,
            "resolution": "1920x1080",
            "audio": "5.1",
            "log_status": "current",
            "errors": 2,
            "content_genres": '["Krimi"]',
        }
    }

    row = procedures.library_query_rows([movie], metadata)[0]

    assert row["resolution"] == "1920x1080"
    assert (row["width"], row["height"]) == (1920, 1080)
    assert row["audio"] == "5.1"
    assert row["audio_channels"] == 6
    assert row["log_status"] == "current"
    assert row["errors"] == 2
    assert row["content_genres"] == "Krimi"


def test_library_rows_fall_back_to_the_file_fields() -> None:
    movie = _movie("Ohne NFO")
    row = procedures.library_query_rows([movie], {})[0]
    assert row["year"] == 1999
    assert row["duration_minutes"] == 90
    assert row["recorded_at"] is None
    assert row["recorded_year"] is None
    assert row["audio_channels"] == 6


def test_epg_rows_skip_entries_without_an_event() -> None:
    start = datetime(2026, 12, 6, 20, 15)
    event = EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=start,
        stop=start + timedelta(minutes=90),
        title="Tatort",
        subtitle="Der Herr des Waldes",
        description="",
        content_code=16,
        technical_tags=(),
        channel_name="Das Erste HD",
    )
    rows = procedures.epg_query_rows(
        [
            {
                "event": event,
                "action": "include",
                "reason": "rule matched",
                "timer_action": "add",
                "timer_reason": "new matching movie",
                "is_series": True,
            },
            {"event": {"title": "kein Ereignis"}, "action": "include"},
        ]
    )
    assert len(rows) == 1
    assert rows[0]["title"] == "Tatort"
    assert rows[0]["channel"] == "Das Erste HD"
    assert rows[0]["start"] == "2026-12-06T20:15"
    assert rows[0]["timer_action"] == "add"
    assert rows[0]["is_series"] is True


def test_timer_rows_mark_the_library_copy() -> None:
    timers = [
        {
            "title": "Tatort",
            "subtitle": "Der Herr des Waldes",
            "channel_name": "Das Erste HD",
            "start": "2026-12-06T20:15",
            "stop": "2026-12-06T21:45",
            "runtime_minutes": 90,
            "reason": "new matching movie",
            "status": "managed",
        },
        {
            "title": "Unbekannt",
            "channel_id": "channel-2",
            "start": "2026-12-07T20:15",
        },
    ]
    rows = procedures.timer_query_rows(timers, [_movie("Tatort")], None)
    assert rows[0]["in_library"] is True
    assert rows[0]["channel"] == "Das Erste HD"
    assert rows[1]["in_library"] is False
    assert rows[1]["channel"] == "channel-2"
    assert rows[1]["stop"] == ""


def _series_movie(stem: str, modified: float, metadata: dict) -> tuple[MovieFile, dict]:
    movie = MovieFile(
        path=Path(f"/media/tv/Serien/{stem}.mkv"),
        canonical_key=stem.casefold(),
        aliases=(),
        year=None,
        log_status="ok",
        metadata=None,
        duration_seconds=2700.0,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        modified=modified,
    )
    return movie, movie.path.as_posix()


def test_series_rows_carry_the_series_level_facts() -> None:
    first, first_path = _series_movie(
        "SOKO (1)", 1_700_000_000.0, {"year": 2000, "genre": "krimi"}
    )
    second, second_path = _series_movie(
        "SOKO (2)", 1_700_100_000.0, {"year": 2001, "genre": "krimi"}
    )
    single, single_path = _series_movie(
        "Einzelfilm", 1_700_200_000.0, {"year": 2010, "genre": "spielfilm"}
    )
    metadata = {
        first_path: {
            "video_mtime": first.modified,
            "year": 2000,
            "genre": "krimi",
            "recorded_at": "2020-05-01T20:15:00",
        },
        second_path: {
            "video_mtime": second.modified,
            "year": 2001,
            "genre": "krimi",
            "recorded_at": "2022-06-02T20:15:00",
        },
        single_path: {
            "video_mtime": single.modified,
            "year": 2010,
            "genre": "spielfilm",
            "recorded_at": "2023-01-01T20:15:00",
        },
    }
    base = procedures.series_catalog_base([first, second, single], PATTERNS, metadata)
    rows = procedures.series_query_rows(base)
    assert [row["name"] for row in rows] == ["SOKO"]
    assert rows[0]["episodes"] == 2
    assert rows[0]["genre"] == "krimi"
    assert rows[0]["first_year"] == 2000
    assert rows[0]["last_year"] == 2001
    assert rows[0]["recorded_from"] == "2020-05-01"
    assert rows[0]["recorded_to"] == "2022-06-02"


def test_series_catalog_filters_by_episode_count() -> None:
    movies = []
    metadata = {}
    for series, episodes in (("SOKO", 3), ("Kurz", 2)):
        for number in range(1, episodes + 1):
            movie, path = _series_movie(
                f"{series} ({number})", 1_700_000_000.0 + len(movies), {}
            )
            movies.append(movie)
            metadata[path] = {"video_mtime": movie.modified, "genre": "krimi"}
    at_least_three = procedures.library_series(
        movies, episode_patterns=PATTERNS, indexed_metadata=metadata, min_episodes=3
    )
    assert [row["name"] for row in at_least_three["series"]] == ["SOKO"]
    assert at_least_three["total_all"] == 2
    at_most_two = procedures.library_series(
        movies, episode_patterns=PATTERNS, indexed_metadata=metadata, max_episodes=2
    )
    assert [row["name"] for row in at_most_two["series"]] == ["Kurz"]


def test_the_series_source_matches_the_catalog_rows() -> None:
    movies = []
    metadata = {}
    for series in ("SOKO", "Tatort"):
        for number in range(1, 3):
            movie, path = _series_movie(
                f"{series} ({number})", 1_700_000_000.0 + len(movies), {}
            )
            movies.append(movie)
            metadata[path] = {"video_mtime": movie.modified}
    catalog = procedures.library_series(
        movies, episode_patterns=PATTERNS, indexed_metadata=metadata, limit=500
    )
    rows = procedures.series_query_rows(procedures.series_catalog_base(movies, PATTERNS, metadata))
    assert sorted(row["name"] for row in rows) == sorted(
        row["name"] for row in catalog["series"]
    )


def test_library_rows_carry_both_ratings() -> None:
    movie = _movie("Mit Bewertung")
    works = {
        movie.path.as_posix(): {"tmdb_id": 7, "imdb_rating": 8.4},
    }
    row = procedures.library_query_rows(
        [movie], {}, works_by_path=works, ratings_by_path={movie.path.as_posix(): 5}
    )[0]

    assert row["imdb_rating"] == 8.4
    assert row["rating"] == 5


def test_query_rows_use_personal_marks_even_without_a_database_id() -> None:
    film = _movie("Nur Name")
    path = film.path.as_posix()
    row = procedures.library_query_rows(
        [film], {}, statuses_by_path={path: "gesehen"}, ratings_by_path={path: 4}
    )[0]
    assert (row["mark_status"], row["rating"]) == ("gesehen", 4)


def test_film_count_excludes_episodes_and_combines_name_and_database_copies() -> None:
    film = _movie("Film")
    copy = replace(film, path=Path("/media/other/Film.mkv"))
    alternate = _movie("Original title")
    movies = [film, copy, alternate, _movie("SOKO (1)"), _movie("SOKO (2)"), _movie("Other")]
    works = {item.path.as_posix(): {"tmdb_id": 41} for item in (film, alternate)}
    base = procedures.series_catalog_base(movies, PATTERNS, {}, read_sidecars=False)
    assert procedures.count_films(movies, base, works, PATTERNS) == 2


def test_series_rows_keep_personal_values_out_of_the_shared_catalog() -> None:
    movies = [_movie("SOKO (1)"), _movie("SOKO (2)")]
    base = procedures.series_catalog_base(movies, PATTERNS, {}, read_sidecars=False)
    key = base.rows[0]["key"]
    row = procedures.series_query_rows(
        base, statuses={key: "schauen"}, ratings={key: 3.5}
    )[0]
    assert (row["mark_status"], row["rating"]) == ("schauen", 3.5)
    assert procedures.series_query_rows(base)[0]["mark_status"] is None
