"""Welche Datei zu welchem Film gehört - die Kopie der Filmdatenbank-Liste."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from avior_mediamanagement.works import Works, work_entries


def store(tmp_path: Path) -> Works:
    return Works(tmp_path / "works.sqlite")


def test_both_spellings_of_a_path_find_their_film(tmp_path: Path) -> None:
    works = store(tmp_path)
    entries = work_entries(
        [
            {
                "tmdb_id": 14,
                "titel": "American Beauty",
                "pfade": ["/media/FilmeHD/FilmeHD2/American Beauty.mkv"],
            }
        ],
        kodi_roots=("/media/tv",),
    )

    assert entries == [
        # Kodi-Schreibweise und die der Bibliothek, ein Film.
        ("/media/FilmeHD/FilmeHD2/American Beauty.mkv", 14, "American Beauty"),
        ("/media/tv/FilmeHD/FilmeHD2/American Beauty.mkv", 14, "American Beauty"),
    ]
    assert works.replace(entries) == 2
    assert works.tmdb_for("/media/tv/FilmeHD/FilmeHD2/American Beauty.mkv") == 14
    assert works.tmdb_for("/media/FilmeHD/FilmeHD2/American Beauty.mkv") == 14
    assert works.tmdb_for("/media/tv/Sonstiges.mkv") is None
    works.close()


def test_replace_drops_the_old_list(tmp_path: Path) -> None:
    works = store(tmp_path)
    works.replace([("/media/tv/Alt.mkv", 1, "Alt")])
    assert works.count() == 1

    works.replace([("/media/tv/Neu.mkv", 2, "Neu")])

    assert works.count() == 1
    assert works.tmdb_for("/media/tv/Alt.mkv") is None
    assert works.tmdb_for("/media/tv/Neu.mkv") == 2
    works.close()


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
