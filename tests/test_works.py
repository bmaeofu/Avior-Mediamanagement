"""Welche Datei zu welchem Film gehört - die Kopie der Filmdatenbank-Liste."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import httpx
import pytest

from avior_mediamanagement.works import Works, work_entries


def store(tmp_path: Path) -> Works:
    return Works(tmp_path / "works.sqlite")


def test_path_genres_round_trip(tmp_path: Path) -> None:
    """The film's raw genres travel with the works sync, one JSON per path."""
    works = store(tmp_path)
    rows = [
        ("/media/tv/Inception.mkv", 27205, "Inception", 8.8, '["Action","Science Fiction"]'),
        ("/media/tv/Wilder (S01_E01).mkv", 27206, "Wilder", None, "[]"),
    ]
    assert works.replace(rows) == 2
    assert works.path_genres() == {
        "/media/tv/Inception.mkv": '["Action","Science Fiction"]',
        "/media/tv/Wilder (S01_E01).mkv": "[]",
    }
    works.close()


def test_both_spellings_of_a_path_find_their_film(tmp_path: Path) -> None:
    works = store(tmp_path)
    entries = work_entries(
        [
            {
                "tmdb_id": 14,
                "titel": "American Beauty",
                "imdb_bewertung": 8.3,
                "pfade": ["/media/FilmeHD/FilmeHD2/American Beauty.mkv"],
            }
        ],
        kodi_roots=("/media/tv",),
    )

    assert entries == [
        # Kodi-Schreibweise und die der Bibliothek, ein Film.
        (
            "/media/FilmeHD/FilmeHD2/American Beauty.mkv",
            14,
            "American Beauty",
            8.3,
            "[]",
        ),
        (
            "/media/tv/FilmeHD/FilmeHD2/American Beauty.mkv",
            14,
            "American Beauty",
            8.3,
            "[]",
        ),
    ]
    assert works.replace(entries) == 2
    assert works.tmdb_for("/media/tv/FilmeHD/FilmeHD2/American Beauty.mkv") == 14
    assert works.tmdb_for("/media/FilmeHD/FilmeHD2/American Beauty.mkv") == 14
    assert works.imdb_for("/media/tv/FilmeHD/FilmeHD2/American Beauty.mkv") == 8.3
    assert works.tmdb_for("/media/tv/Sonstiges.mkv") is None
    assert works.imdb_for("/media/tv/Sonstiges.mkv") is None
    works.close()


def test_all_ratings_come_from_one_read(tmp_path: Path) -> None:
    """The rating filter needs every path at once, not one query per path."""
    works = store(tmp_path)
    works.replace(
        [
            ("/media/tv/A.mkv", 1, "A", 8.3, "[]"),
            ("/media/tv/B.mkv", 2, "B", None, "[]"),
            ("/media/tv/C.mkv", 3, "C", 6.5, "[]"),
        ]
    )

    assert works.imdb_ratings() == {"/media/tv/A.mkv": 8.3, "/media/tv/C.mkv": 6.5}
    works.close()


def test_an_unrated_film_stays_unrated(tmp_path: Path) -> None:
    """The film database has no rating for some films; guessing one is worse."""
    works = store(tmp_path)
    works.replace([("/media/tv/Ohne Wert.mkv", 99, "Ohne Wert", None, "[]")])

    assert works.imdb_for("/media/tv/Ohne Wert.mkv") is None
    works.close()


def test_an_old_table_gains_the_rating_column(tmp_path: Path) -> None:
    """The synchronisation replaces rows; the schema has to catch up first."""
    import sqlite3

    path = tmp_path / "works.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE work_files (path TEXT PRIMARY KEY, tmdb_id INTEGER NOT NULL,"
            " titel TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO work_files VALUES ('/media/tv/Alt.mkv', 7, 'Alt', 'now')"
        )

    works = Works(path)
    works.replace([("/media/tv/Alt.mkv", 7, "Alt", 7.4, "[]")])

    assert works.imdb_for("/media/tv/Alt.mkv") == 7.4
    works.close()


def test_replace_is_not_observed_half_done(tmp_path: Path) -> None:
    """A concurrent reader never sees the emptied or half-filled table."""
    works = store(tmp_path)
    entries = [
        (f"/media/film{i}.mkv", i, f"Film {i}", None, '["Drama"]')
        for i in range(10)
    ]
    works.replace(entries)

    stop = threading.Event()

    def replacer() -> None:
        for _ in range(50):
            works.replace(entries)
        stop.set()

    thread = threading.Thread(target=replacer)
    thread.start()
    while not stop.is_set():
        assert works.count() == 10
    thread.join()
    assert works.count() == 10
    works.close()


def test_replace_drops_the_old_list(tmp_path: Path) -> None:
    works = store(tmp_path)
    works.replace([("/media/tv/Alt.mkv", 1, "Alt", 6.0, "[]")])
    assert works.count() == 1

    works.replace([("/media/tv/Neu.mkv", 2, "Neu", 7.2, "[]")])

    assert works.count() == 1
    assert works.tmdb_for("/media/tv/Alt.mkv") is None
    assert works.tmdb_for("/media/tv/Neu.mkv") == 2
    works.close()


@pytest.mark.slow
def test_without_a_film_database_the_sync_does_not_start(tmp_path) -> None:
    """An unset MOVIE_DB_URL means this deployment has no second container.

    The old default host name turned every start into a DNS timeout - three
    seconds per test and a stalled boot in production.
    """
    from avior_mediamanagement.app import TimerApplication

    from tests.test_app import FakeDvbms, write_config

    write_config(tmp_path / "config.yaml")
    service = TimerApplication(
        tmp_path / "config.yaml",
        tmp_path / "state",
        client=FakeDvbms(),
        environment={},
    )
    assert service.environment.get("MOVIE_DB_URL") is None

    assert asyncio.run(service.sync_works()) == 0
    assert service.works.count() == 0


@pytest.mark.slow
def test_the_service_pulls_the_list_from_the_film_database(tmp_path: Path) -> None:
    """Der Dienst fragt /api/collection/works und tauscht die Tabelle komplett."""
    from avior_mediamanagement.app import TimerApplication

    handler_called = []

    def handler(request: httpx.Request) -> httpx.Response:
        handler_called.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "works": [
                    {
                        "tmdb_id": 27205,
                        "titel": "Inception",
                        "pfade": ["/media/FilmeHD/Inception.mkv"],
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    from tests.test_app import write_config

    write_config(tmp_path / "config.yaml")
    service = TimerApplication(
        tmp_path / "config.yaml",
        tmp_path / "state",
        environment={
            "MOVIE_DB_URL": "http://movie-db.test:3000",
            "LLM_API_KEY": "",
        },
    )
    original = httpx.AsyncClient
    try:
        httpx.AsyncClient = lambda **kwargs: original(transport=transport, **kwargs)
        imported = asyncio.run(service.sync_works())
    finally:
        httpx.AsyncClient = original

    assert imported == 2  # Kodi- und Bibliotheks-Schreibweise
    assert handler_called == ["/api/collection/works"]
    assert service.works.tmdb_for("/media/tv/FilmeHD/Inception.mkv") == 27205
    service.works.close()
