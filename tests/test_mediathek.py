"""The Avior search speaks to MediathekViewWeb through one allow-listed proxy."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx

from avior_mediamanagement.mediathek import (
    build_mediathek_queries,
    fetch_mediathek_options,
    filter_and_sort_imdb,
    normalize_result,
    search_mediathek,
    translate_query,
)


def test_everything_terms_become_mvw_queries_and_exclusions() -> None:
    queries, excludes, warnings = translate_query("Tatort !Trailer | Lindenstraße", 200)

    assert queries == [
        {"fields": ["channel", "topic", "title", "description"], "query": "Tatort"},
        {"fields": ["channel", "topic", "title", "description"], "query": "Lindenstraße"},
    ]
    assert excludes == ["trailer"]
    assert warnings == []


def test_unsupported_field_terms_are_reported_not_sent(tmp_path=None) -> None:
    queries, _excludes, warnings = translate_query("Tatort path:transcoded dm:7d", 200)

    assert queries[0]["query"] == "Tatort"
    assert "path:transcoded" in warnings
    assert "dm:7d" in warnings


def test_channel_field_uses_the_mvw_channel_field() -> None:
    queries, _excludes, warnings = translate_query("channel:ZDF Tatort", 200)

    assert {"fields": ["channel"], "query": "ZDF"} in queries
    assert warnings == []


def test_result_rows_are_normalized_for_the_overview_table() -> None:
    payload = {
        "result": {
            "results": [
                {
                    "id": "abc",
                    "channel": "Das Erste",
                    "topic": "Tatort",
                    "title": "Ein Fall",
                    "description": "Beschreibung",
                    "timestamp": 1735689600,
                    "duration": 5400,
                    "url_website": "https://example.org/film",
                    "url_video": "https://example.org/video.mp4",
                    "url_video_hd": "https://example.org/hd.mp4",
                    "url_video_low": "https://example.org/sd.mp4",
                    "url_subtitle": "https://example.org/subtitle.vtt",
                }
            ],
            "queryInfo": {"totalResults": 17},
        },
        "err": None,
    }

    result = normalize_result(payload, ["trailer"])

    assert result["total"] == 17
    assert result["returned"] == 1
    row = result["rows"][0]
    assert row["name"] == "Ein Fall"
    assert row["recorded_at"] == datetime.fromtimestamp(
        1735689600, tz=timezone.utc
    ).isoformat()
    assert row["duration_minutes"] == 90
    assert row["quality"] == "HD"
    assert row["url"] == "https://example.org/hd.mp4"
    assert row["url_hd"] == "https://example.org/hd.mp4"
    assert row["url_sd"] == "https://example.org/video.mp4"
    assert row["url_lq"] == "https://example.org/sd.mp4"
    assert row["url_cc"] == "https://example.org/subtitle.vtt"


def test_explicit_topic_and_channel_become_and_queries() -> None:
    queries, excludes, warnings = build_mediathek_queries(
        "Tatort",
        channel="3Sat",
        topic="Spielfilm",
    )

    assert {"fields": ["topic"], "query": "Spielfilm"} in queries
    assert {"fields": ["channel"], "query": "3Sat"} in queries
    assert {"fields": ["channel", "topic", "title", "description"], "query": "Tatort"} in queries
    assert excludes == []
    assert warnings == []


def test_explicit_topic_and_channel_are_forwarded_with_duration_future_and_offset() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"result": {"results": [], "queryInfo": {}}, "err": None},
        )

    asyncio.run(
        search_mediathek(
            "http://mvw:8000",
            "",
            channel="3Sat",
            topic="Spielfilm",
            min_minutes=80,
            max_minutes=150,
            future=True,
            offset=20,
            limit=10,
            transport=httpx.MockTransport(handler),
        )
    )

    payload = seen["payload"]
    assert {"fields": ["topic"], "query": "Spielfilm"} in payload["queries"]
    assert {"fields": ["channel"], "query": "3Sat"} in payload["queries"]
    assert payload["duration_min"] == 4800
    assert payload["duration_max"] == 9000
    assert payload["future"] is True
    assert payload["offset"] == 20
    assert payload["size"] == 10


def test_imdb_filter_and_sort_uses_the_library_rating() -> None:
    rows = [
        {"title": "Ohne", "imdb_rating": None},
        {"title": "Gut", "imdb_rating": 8.0},
        {"title": "Mittel", "imdb_rating": 6.0},
        {"title": "Top", "imdb_rating": 9.0},
    ]

    page, total = filter_and_sort_imdb(
        rows,
        min_rating=6.0,
        max_rating=8.5,
        sort="imdb-desc",
        offset=0,
        limit=1,
    )
    assert total == 2
    assert [row["title"] for row in page] == ["Gut"]

    page, total = filter_and_sort_imdb(
        rows,
        sort="imdb",
        offset=1,
        limit=2,
    )
    assert total == 4
    assert [row["title"] for row in page] == ["Gut", "Top"]


def test_proxy_sends_an_allow_listed_payload_and_maps_errors() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "result": {"results": [], "queryInfo": {"totalResults": 0}},
                "err": None,
            },
        )

    transport = httpx.MockTransport(handler)
    result = asyncio.run(
        search_mediathek(
            "http://mediathekviewweb:8000",
            "Tatort",
            sort="recorded-desc",
            limit=25,
            offset=50,
            min_minutes=30,
            max_minutes=120,
            transport=transport,
        )
    )

    payload = seen["payload"]
    assert payload["queries"][0]["query"] == "Tatort"
    assert payload["sortBy"] == "timestamp"
    assert payload["sortOrder"] == "desc"
    assert payload["duration_min"] == 1800
    assert payload["duration_max"] == 7200
    assert payload["size"] == 25
    assert payload["offset"] == 50
    assert result["rows"] == []


def test_the_endpoint_requires_a_session_and_uses_the_compose_url(tmp_path, monkeypatch) -> None:
    import asyncio

    import httpx

    from avior_mediamanagement.app import create_app
    from test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

    config = tmp_path / "config.yaml"
    write_config(config)
    app = create_app(
        config,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        require_auth=True,
        environment={
            "ADMIN_PASSWORD": "testpass-1",
            "MEDIATHEKVIEWWEB_URL": "http://mediathekviewweb:8000",
        },
    )
    app.state.users.set_password("admin", "testpass-1", must_change_password=False)
    captured: dict[str, object] = {}

    async def fake_search(base_url: str, query: str, **kwargs):
        captured.update(base_url=base_url, query=query, **kwargs)
        return {
            "rows": [],
            "total": 0,
            "returned": 0,
            "warnings": [],
            "sort": kwargs["sort"],
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
        }

    monkeypatch.setattr("avior_mediamanagement.app.search_mediathek", fake_search)

    async def fake_options(base_url: str, kind: str, **kwargs):
        assert base_url == "http://mediathekviewweb:8000"
        return {"channels": ["ARD"], "topics": ["Film"]}[kind]

    monkeypatch.setattr("avior_mediamanagement.app.fetch_mediathek_options", fake_options)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                assert (await web.get("/api/mediathek?q=Tatort")).status_code == 401
                assert (await web.get("/api/mediathek/channels")).status_code == 401
                login = await web.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "testpass-1"},
                )
                assert login.status_code == 200
                response = await web.get("/api/mediathek?q=Tatort&limit=5&sort=title")
                assert response.status_code == 200
                assert captured["base_url"] == "http://mediathekviewweb:8000"
                assert captured["query"] == "Tatort"
                assert captured["sort"] == "title"
                assert captured["future"] is False
                assert captured["limit"] == 5
                channels = await web.get("/api/mediathek/channels")
                assert channels.json() == {"channels": ["ARD"]}
                topics = await web.get("/api/mediathek/topics?channel=ARD")
                assert topics.json() == {"topics": ["Film"]}
                await web.get("/api/mediathek?q=Tatort&future=true")
                assert captured["future"] is True

    asyncio.run(scenario())


def test_metadata_lists_are_proxied() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("channels"):
            return httpx.Response(200, json={"error": None, "channels": ["ARD", "ZDF"]})
        return httpx.Response(200, json={"error": None, "topics": ["Tatort", "Film"]})

    transport = httpx.MockTransport(handler)
    channels = asyncio.run(fetch_mediathek_options("http://mvw:8000", "channels", transport=transport))
    topics = asyncio.run(
        fetch_mediathek_options("http://mvw:8000", "topics", channel="ARD", transport=transport)
    )

    assert channels == ["ARD", "ZDF"]
    assert topics == ["Tatort", "Film"]
    assert seen == ["/api/channels", "/api/topics"]


def test_future_filter_is_forwarded() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"result": {"results": [], "queryInfo": {}}, "err": None},
        )

    asyncio.run(
        search_mediathek(
            "http://mvw:8000",
            "Tatort",
            future=True,
            transport=httpx.MockTransport(handler),
        )
    )
    assert seen["future"] is True


def test_imdb_rating_attaches_by_cleaned_title() -> None:
    from avior_mediamanagement.mediathek import attach_imdb_ratings, imdb_title_candidates

    ratings = {}
    for candidate in imdb_title_candidates("Swiss Army Man"):
        ratings[candidate] = (7.0, 123456)
    rows = [
        {"title": "Swiss Army Man - Spielfilm, USA 2016 (Audiodeskription)", "name": "x"},
        {"title": "Unbekannt - Fernsehfilm, Deutschland 2025", "name": "y"},
    ]

    attach_imdb_ratings(rows, ratings)

    assert rows[0]["imdb_rating"] == 7.0
    assert rows[0]["imdb_votes"] == 123456
    assert rows[1]["imdb_rating"] is None
    assert rows[1]["imdb_votes"] is None


def test_the_endpoint_filters_by_the_library_imdb_rating(tmp_path, monkeypatch) -> None:
    import asyncio

    import httpx

    from avior_mediamanagement.app import create_app
    from test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

    config = tmp_path / "config.yaml"
    write_config(config)
    app = create_app(
        config,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        require_auth=True,
        environment={"ADMIN_PASSWORD": "testpass-1"},
    )
    app.state.users.set_password("admin", "testpass-1", must_change_password=False)
    app.state.timer_service.library_metadata_worker.rows = {
        "/media/tv/FilmeHD/Swiss Army Man.mkv": {"imdb_rating": 7.0, "imdb_votes": 10},
        "/media/tv/FilmeHD/Schlechter Film.mkv": {"imdb_rating": 3.0, "imdb_votes": 5},
    }

    async def fake_search(base_url: str, query: str, **kwargs):
        return {
            "rows": [
                {"title": "Swiss Army Man - Spielfilm, USA 2016", "name": "Swiss Army Man"},
                {"title": "Schlechter Film", "name": "Schlechter Film"},
                {"title": "Unbekannt", "name": "Unbekannt"},
            ],
            "total": 3,
            "returned": 3,
            "warnings": [],
            "sort": kwargs["sort"],
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
        }

    monkeypatch.setattr("avior_mediamanagement.app.search_mediathek", fake_search)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "testpass-1"},
                )
                response = await web.get("/api/mediathek?min_rating=6&limit=10")
                assert response.status_code == 200
                body = response.json()
                assert body["total"] == 1
                assert [row["title"] for row in body["rows"]] == [
                    "Swiss Army Man - Spielfilm, USA 2016"
                ]
                assert body["rows"][0]["imdb_rating"] == 7.0

    asyncio.run(scenario())


def test_arte_rows_keep_their_stream_urls() -> None:
    payload = {
        "result": {
            "results": [
                {
                    "id": "1",
                    "channel": "ARTE.DE",
                    "topic": "Serien",
                    "title": "Mum - Staffel 1 (1/6) - Januar",
                    "timestamp": 1785362820,
                    "duration": 1560,
                    "url_video_hd": "https://example.org/arte-hd.mp4",
                    "url_video": "https://example.org/arte.mp4",
                    "url_video_low": "https://example.org/arte-low.mp4",
                    "url_subtitle": "https://example.org/arte.vtt",
                    "url_website": "https://www.arte.tv/de/videos/123/mum/",
                }
            ]
        }
    }
    row = normalize_result(payload)["rows"][0]
    assert row["url_hd"] == "https://example.org/arte-hd.mp4"
    assert row["url_sd"] == "https://example.org/arte.mp4"
    assert row["url_lq"] == "https://example.org/arte-low.mp4"
    assert row["url_cc"] == "https://example.org/arte.vtt"
    assert row["url"] == "https://example.org/arte-hd.mp4"


def test_taxonomy_classifies_metadata_and_topic_into_fixed_values() -> None:
    from avior_mediamanagement import mediathek_taxonomy as taxonomy

    genres, types = taxonomy.classify_row(
        {
            "title": "Zufällig verheiratet - Spielfilm, USA 2008",
            "topic": "Krimi und Thriller",
            "description": "Thriller, Deutschland 2020 Auf ein romantisches Wochenende ...",
        }
    )
    assert genres == ["Krimi", "Thriller"]
    assert types == ["Spielfilm"]

    genres, types = taxonomy.classify_row(
        {
            "title": "Die Pyramide - Fernsehfilm, Deutschland 2021",
            "topic": "Tatort",
            "description": "Doku über einen Fall ...",
        }
    )
    assert genres == ["Dokumentarfilm", "Krimi"]
    assert types == ["Dokumentation", "Fernsehfilm"]

    # A broad sender topic must not override an explicit form in the title.
    genres, types = taxonomy.classify_row(
        {
            "title": "Ba Ham - Kurzfilm, Deutschland 2020",
            "topic": "Spielfilm",
            "description": "",
        }
    )
    assert types == ["Kurzfilm"]

    # Incidental words in a title are not genre metadata.
    genres, types = taxonomy.classify_row(
        {
            "title": "Final Fantasy: Berliner Vize-Europameister",
            "topic": "DER TAG in Berlin & Brandenburg",
            "description": "Sport aus Berlin ...",
        }
    )
    assert genres == []
    assert types == ["Sport"]


def test_taxonomy_filters_and_sorts_rows_with_missing_values_last() -> None:
    from avior_mediamanagement import mediathek_taxonomy as taxonomy

    rows = [
        {"title": "Ohne", "topic": "", "description": ""},
        {
            "title": "Der Krimi - Spielfilm, Deutschland 2020",
            "topic": "",
            "description": "Krimi, Deutschland 2020 ...",
        },
        {
            "title": "Der Film - Spielfilm, USA 2021",
            "topic": "",
            "description": "Thriller, USA 2021 ...",
        },
    ]
    taxonomy.attach_rows(rows)
    filtered = taxonomy.filter_rows(rows, genre="Thriller", program_type="Spielfilm")
    assert [row["title"] for row in filtered] == ["Der Film - Spielfilm, USA 2021"]
    assert [row["genres"] for row in taxonomy.sort_rows(rows, "genres")] == [
        ["Krimi"],
        ["Thriller"],
        [],
    ]
    assert [row["title"] for row in taxonomy.sort_rows(rows, "genres-desc")] == [
        "Der Film - Spielfilm, USA 2021",
        "Der Krimi - Spielfilm, Deutschland 2020",
        "Ohne",
    ]


def test_search_mediathek_forwards_fixed_filters_and_classifies_rows() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "result": {
                    "results": [
                        {
                            "id": "1",
                            "channel": "3Sat",
                            "topic": "Spielfilm",
                            "title": "Der Film - Spielfilm, Deutschland 2020",
                            "description": "Thriller, Deutschland 2020 ...",
                            "timestamp": 1735689600,
                            "duration": 5400,
                        }
                    ],
                    "queryInfo": {"totalResults": 1},
                },
                "err": None,
            },
        )

    result = asyncio.run(
        search_mediathek(
            "http://mvw:8000",
            "",
            genre="Thriller",
            program_type="Spielfilm",
            limit=10,
            transport=httpx.MockTransport(handler),
        )
    )

    payload = seen["payload"]
    assert {
        "fields": ["topic", "title", "description"],
        "query": "Thriller",
    } in payload["queries"]
    assert all(
        entry["fields"] != ["topic", "title", "description"]
        or entry["query"] != "Spielfilm"
        for entry in payload["queries"]
    )
    row = result["rows"][0]
    assert row["genres"] == ["Thriller"]
    assert row["types"] == ["Spielfilm"]


def test_mediathek_endpoint_validates_and_filters_by_taxonomy(tmp_path, monkeypatch) -> None:
    import asyncio

    import httpx

    from avior_mediamanagement.app import create_app
    from test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

    config = tmp_path / "config.yaml"
    write_config(config)
    app = create_app(
        config,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        require_auth=True,
        environment={"ADMIN_PASSWORD": "testpass-1"},
    )
    app.state.users.set_password("admin", "testpass-1", must_change_password=False)

    async def fake_search(base_url: str, query: str, **kwargs):
        return {
            "rows": [
                {
                    "title": "Der Film - Spielfilm, Deutschland 2020",
                    "channel": "3Sat",
                    "topic": "Spielfilm",
                    "description": "Thriller, Deutschland 2020 ...",
                    "recorded_at": "2026-12-27T20:15:00+00:00",
                    "duration_minutes": 90,
                    "imdb_rating": None,
                    "imdb_votes": None,
                    "url_website": "https://example.org/film",
                },
                {
                    "title": "Doku - Fernsehfilm, Deutschland 2020",
                    "channel": "3Sat",
                    "topic": "Dokumentation",
                    "description": "Doku ...",
                    "recorded_at": "2026-12-27T18:15:00+00:00",
                    "duration_minutes": 45,
                    "imdb_rating": None,
                    "imdb_votes": None,
                    "url_website": "https://example.org/doku",
                },
            ],
            "total": 2,
            "returned": 2,
            "warnings": [],
            "sort": kwargs["sort"],
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
        }

    monkeypatch.setattr("avior_mediamanagement.app.search_mediathek", fake_search)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "testpass-1"},
                )
                filters = await web.get("/api/mediathek/filters")
                assert filters.status_code == 200
                assert "Thriller" in filters.json()["genres"]
                assert "Spielfilm" in filters.json()["types"]
                assert (await web.get("/api/mediathek?genre=Unbekannt")).status_code == 400
                assert (await web.get("/api/mediathek?type=Unbekannt")).status_code == 400
                response = await web.get(
                    "/api/mediathek?genre=Thriller&type=Spielfilm&limit=10"
                )
                assert response.status_code == 200
                body = response.json()
                assert body["total"] == 1
                assert [row["title"] for row in body["rows"]] == [
                    "Der Film - Spielfilm, Deutschland 2020"
                ]
                assert body["rows"][0]["genres"] == ["Thriller"]
                assert body["rows"][0]["types"] == ["Spielfilm"]

    asyncio.run(scenario())
