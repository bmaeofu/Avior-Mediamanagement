"""Accounts, roles and the login gate."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import time
from pathlib import Path

import httpx
import pytest

from avior_mediamanagement import app as app_module
from avior_mediamanagement.library import LibraryIndex, MovieFile
from avior_mediamanagement.app import create_app
from avior_mediamanagement.auth import (
    ROLE_ADMIN,
    ROLE_RO,
    ROLE_TI,
    AuthError,
    UserStore,
    _hash_password,
    within_play_window,
)

from tests.test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

ADMIN_PASSWORD = "startpasswort-1"


def make_app(
    tmp_path: Path,
    *,
    admin_password: str = ADMIN_PASSWORD,
    ready: bool = True,
    extra_env: dict[str, str] | None = None,
):
    """The app under test; `ready` clears the initial-password flag so the role
    tests can reach an API that refuses everything before the first change."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    environment = {"ADMIN_PASSWORD": admin_password}
    if extra_env:
        environment.update(extra_env)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment=environment,
    )
    if ready:
        app.state.users.set_password(
            "admin", admin_password, must_change_password=False
        )
    return app


def run(app, scenario):
    async def wrapper():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                return await scenario(web)

    return asyncio.run(wrapper())


def test_the_bootstrap_admin_must_change_the_initial_password(tmp_path: Path) -> None:
    app = make_app(tmp_path, ready=False)

    async def scenario(web):
        anonymous = await web.get("/api/status")
        login = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        me = await web.get("/api/auth/me")
        return anonymous, login, me

    anonymous, login, me = run(app, scenario)

    assert anonymous.status_code == 401
    assert login.status_code == 200
    assert login.json()["must_change_password"] is True
    assert me.json()["username"] == "admin"
    # The default account is an administrator.
    assert me.json()["role"] == ROLE_ADMIN


@pytest.mark.slow
def test_the_health_endpoint_answers_without_a_session(tmp_path: Path) -> None:
    """The container healthcheck sends no cookie; every other API path is gated."""
    app = make_app(tmp_path)

    async def scenario(web):
        return await web.get("/api/health"), await web.get("/api/status")

    health, status = run(app, scenario)

    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    # The running build is readable without a session, so a deploy can verify
    # the commit the container actually executes.
    assert body["deploy"]
    assert body["deploy_full"].startswith(body["deploy"])
    assert status.status_code == 401


@pytest.mark.slow
def test_a_wrong_password_is_refused(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )

    assert run(app, scenario).status_code == 401


@pytest.mark.slow
def test_changing_the_own_password_clears_the_flag(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        refused = await web.post(
            "/api/auth/password",
            json={"current_password": "falsch-falsch", "new_password": "neues-passwort-1"},
        )
        changed = await web.post(
            "/api/auth/password",
            json={"current_password": ADMIN_PASSWORD, "new_password": "neues-passwort-1"},
        )
        # The change ends every session of the account and hands this browser a
        # fresh cookie, so the page that made the change stays usable.
        status = await web.get("/api/status")
        return refused, changed, status

    refused, changed, status = run(app, scenario)

    assert refused.status_code == 403
    assert changed.status_code == 200
    assert changed.json()["must_change_password"] is False
    assert status.status_code == 200


def test_the_read_only_role_reaches_the_overview_with_its_library_search(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    store: UserStore = app.state.users
    store.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        status = await web.get("/api/status")
        library = await web.get("/api/library?q=x")
        timers = await web.get("/api/timers")
        config = await web.get("/api/config")
        decisions = await web.get("/api/decisions")
        return status, library, timers, config, decisions

    status, library, timers, config, decisions = run(app, scenario)

    assert status.status_code == 200
    # The overview searches the library and plays recordings for every role.
    assert library.status_code == 200
    assert timers.status_code == 200
    # Reading the configuration is allowed for every role; the passwords are not
    # in that answer.
    assert config.status_code == 200
    assert "password" not in config.json()["server"]
    assert decisions.status_code == 403


@pytest.mark.slow
def test_the_read_only_role_views_the_film_database_and_edits_only_own_marks_and_lists(tmp_path: Path) -> None:
    """The proxy passes reads with the read-only mark and refuses all writes but own marks and lists."""
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)
    app.state.users.create("planer", "planer-passwort-1", ROLE_TI, must_change_password=False)

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    app.state.movie_db = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://movie-db:3000"
    )

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        reader_page = await web.get("/movie-db/", headers={"x-user-read-only": "0"})
        rated = await web.put("/movie-db/api/me/movies/5/rating", json={"sterne": 4})
        assert rated.status_code == 204
        reader_data = await web.get("/movie-db/api/me/user-data")
        writes = [
            await web.post("/movie-db/api/collection", json={"tmdb_id": 5}),
            await web.delete("/movie-db/api/collection/5"),
            await web.post("/movie-db/api/collection/5/enrich", json={}),
            await web.post("/movie-db/api/admin/enrich", json={}),
            await web.delete("/movie-db/api/lists/%2e%2e/collection/5"),
        ]
        listed = await web.post("/movie-db/api/lists/3/items", json={"tmdb_id": 5})
        assert listed.status_code == 200
        await web.post("/api/auth/login", json={"username": "planer", "password": "planer-passwort-1"})
        planner_data = await web.get("/movie-db/api/me/user-data")
        return reader_page, reader_data, writes, planner_data

    reader_page, reader_data, writes, planner_data = run(app, scenario)

    assert reader_page.status_code == 200
    assert reader_data.json()["mine"]["5"]["rating"] == 4
    assert [entry.status_code for entry in writes] == [403] * 5
    assert [request.headers["x-user-read-only"] for request in seen] == ["1", "1"]
    assert planner_data.status_code == 200


@pytest.mark.slow
def test_media_move_targets_are_admin_only(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)

    async def scenario(web):
        anonymous = await web.get("/api/library/move-targets")
        anonymous_undo = await web.get("/api/library/move-undo")
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        reader = await web.get("/api/library/move-targets")
        reader_undo = await web.post("/api/library/move-undo")
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        admin = await web.get("/api/library/move-targets")
        admin_undo = await web.get("/api/library/move-undo")
        return anonymous, anonymous_undo, reader, reader_undo, admin, admin_undo

    anonymous, anonymous_undo, reader, reader_undo, admin, admin_undo = run(app, scenario)

    assert anonymous.status_code == 401
    assert anonymous_undo.status_code == 401
    assert reader.status_code == 403
    assert reader_undo.status_code == 403
    assert admin.status_code == 200
    assert "directories" in admin.json()
    assert admin_undo.status_code == 200
    assert admin_undo.json() == {"available": False, "count": 0}

@pytest.mark.slow
def test_admin_can_move_and_undo_movie_with_sidecars(tmp_path: Path, monkeypatch) -> None:
    app = make_app(tmp_path)
    root = tmp_path / "media" / "tv"
    source = root / "DokHD"
    target = root / "KrimiHD"
    source.mkdir(parents=True)
    target.mkdir()
    movie = source / "Film.mkv"
    movie.write_bytes(b"film")
    movie.with_suffix(".nfo").write_text("metadata", encoding="utf-8")
    monkeypatch.setattr(app_module, "MEDIA_TV_ROOT", root)
    app.state.timer_service.last_library = LibraryIndex(
        movies=(MovieFile(movie, "film", (), 2020, "current", None, None, None, None, (), ()),),
        by_canonical_key={},
        scan_errors=(),
        scanned_roots=(str(root),),
    )

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        moved = await web.post("/api/library/move", json={"sources": [movie.as_posix()], "target_directory": target.as_posix()})
        undo_status = await web.get("/api/library/move-undo")
        undone = await web.post("/api/library/move-undo")
        return moved, undo_status, undone

    moved, undo_status, undone = run(app, scenario)

    assert moved.status_code == 200
    assert moved.json()["moved"]
    assert undo_status.json() == {"available": True, "count": 1}
    assert undone.status_code == 200
    assert movie.read_bytes() == b"film"
    assert movie.with_suffix(".nfo").read_text(encoding="utf-8") == "metadata"
    assert not (target / movie.name).exists()

@pytest.mark.slow
def test_admin_moves_dedicated_series_directory_and_undoes_it(tmp_path: Path, monkeypatch) -> None:
    app = make_app(tmp_path)
    root = tmp_path / "media" / "tv"
    series = root / "SerienHD" / "Wilsberg"
    target = root / "DokHD"
    series.mkdir(parents=True)
    target.mkdir(parents=True)
    episode_one = series / "Season 1" / "Wilsberg (1) - Episode 1.mkv"
    episode_two = series / "Season 1" / "Wilsberg (2) - Episode 2.mkv"
    episode_three = series / "Season 2" / "Wilsberg (3) - Episode 3.mkv"
    episode_one.parent.mkdir(parents=True)
    episode_three.parent.mkdir(parents=True)
    episode_one.write_bytes(b"one")
    episode_two.write_bytes(b"two")
    episode_three.write_bytes(b"three")
    monkeypatch.setattr(app_module, "MEDIA_TV_ROOT", root)
    movies = tuple(
        MovieFile(path, path.stem, (), None, "current", None, None, None, None, (), ())
        for path in (episode_one, episode_two, episode_three)
    )
    app.state.timer_service.last_library = LibraryIndex(movies, {}, (), (str(root),))

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        moved = await web.post("/api/library/move", json={"sources": [episode_one.as_posix(), episode_two.as_posix()], "target_directory": target.as_posix(), "series": True, "series_name": "Wilsberg"})
        moved_path = target / "Wilsberg" / "Season 1" / episode_one.name
        content_after_move = moved_path.read_bytes() if moved_path.exists() else None
        episode_three_moved = (target / "Wilsberg" / "Season 2" / episode_three.name).read_bytes() if (target / "Wilsberg" / "Season 2" / episode_three.name).exists() else None
        undone = await web.post("/api/library/move-undo")
        return moved, undone, content_after_move, episode_three_moved

    moved, undone, content_after_move, episode_three_moved = run(app, scenario)

    assert moved.status_code == 200
    assert moved.json()["moved"][0]["kind"] == "directory"
    assert content_after_move == b"one"
    assert episode_three_moved == b"three"
    assert undone.status_code == 200
    assert episode_one.read_bytes() == b"one"
    assert episode_two.read_bytes() == b"two"
    assert episode_three.read_bytes() == b"three"

@pytest.mark.slow
def test_series_search_syntax_filters_overview_and_media_library(
    tmp_path: Path, monkeypatch
) -> None:
    app = make_app(tmp_path)
    root = tmp_path / "media" / "tv"
    genre = root / "DokHD"
    genre.mkdir(parents=True)
    names = [
        "Wilsberg - Folge eins.mkv",
        "Wilsberg - Folge zwei.mkv",
        "Wilsberg - Folge drei.mkv",
        "Einzelfilm - Teil (12).mkv",
        "Einzelfilm ohne Marker.mkv",
    ]
    movies = []
    for name in names:
        path = genre / name
        path.write_bytes(b"video")
        movies.append(
            MovieFile(
                path=path,
                canonical_key=path.stem.casefold(),
                aliases=(),
                year=None,
                log_status="current",
                metadata=None,
                duration_seconds=None,
                width=None,
                height=None,
                audio_codecs=(),
                audio_channels=(),
            )
        )
    app.state.timer_service.last_library = LibraryIndex(
        tuple(movies), {}, (), (str(root),)
    )

    pending_path = tmp_path / "pending" / "Wilsberg - Folge vier.mkv"
    pending_path.parent.mkdir()
    pending_path.write_bytes(b"pending")
    pending_movie = MovieFile(
        path=pending_path,
        canonical_key=pending_path.stem.casefold(),
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )
    monkeypatch.setattr(
        app.state.timer_service, "pending_movies", lambda: [pending_movie]
    )

    async def scenario(web):
        await web.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
        )
        overview = await web.get(
            "/api/library", params={"q": "series:yes", "pending": "true"}
        )
        library = await web.get("/api/library", params={"q": "series:yes"})
        non_series = await web.get("/api/library", params={"q": "!series:yes"})
        return overview, library, non_series

    overview, library, non_series = run(app, scenario)

    expected = {Path(name).stem for name in names if name != "Einzelfilm ohne Marker.mkv"}
    assert {row["name"] for row in overview.json()["recordings"]} == expected
    assert [row["name"] for row in overview.json()["pending"]] == ["Wilsberg - Folge vier"]
    assert {row["name"] for row in library.json()["recordings"]} == expected
    assert [row["name"] for row in non_series.json()["recordings"]] == ["Einzelfilm ohne Marker"]


@pytest.mark.slow
def test_short_report_includes_an_existing_copy_on_too_short_rows(tmp_path: Path) -> None:
    from datetime import datetime

    from avior_mediamanagement.maintenance import ShortRecording, ShortScan

    app = make_app(tmp_path)
    pool = tmp_path / "recording_pool" / "rec_too_short"
    pool.mkdir(parents=True)
    video = pool / "Rosemaries Baby_2025-11-02-01-38-00-Das Erste HD (AC3,deu).ts"
    video.write_bytes(b"recording")
    library_path = tmp_path / "media" / "tv" / "FilmeHD" / "FilmeHD1" / "Rosemaries Baby.mkv"
    library_path.parent.mkdir(parents=True)
    library_path.write_bytes(b"library copy")
    entry = ShortRecording(
        stem=video.stem,
        title="Rosemaries Baby",
        name="Rosemaries Baby",
        year=1968,
        channel="Das Erste HD",
        recorded_at=datetime(2025, 11, 2, 1, 38),
        files=(video,),
        size=video.stat().st_size,
        planned_seconds=9000,
        recorded_seconds=7880,
        tolerance_minutes=5,
    )
    copy = MovieFile(
        path=library_path,
        canonical_key="rosemariesbaby",
        aliases=(),
        year=1968,
        log_status="current",
        metadata=None,
        duration_seconds=7800,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )
    scan = ShortScan(
        source=pool,
        archive=tmp_path / "archive",
        recordings=(entry,),
        library_hits={entry.name: copy},
    )

    report = app.state.timer_service.short_report(scan)

    assert report["too_short"][0]["library_path"] == library_path.as_posix()

@pytest.mark.slow
def test_the_reader_sees_the_configuration_without_credentials(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)
    app.state.timer_service  # the service exists; the Mongo URL carries user info

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        return await web.get("/api/config"), await web.put("/api/config", json={"yaml": "server:\n  base_url: x\n"})

    read, write = run(app, scenario)

    assert read.status_code == 200
    body = read.json()
    assert "password" not in body["server"]
    mongo = body["avior_go"]["mongo_url"]
    assert mongo is None or "***" in mongo or "@" not in mongo
    assert write.status_code == 403


@pytest.mark.slow
def test_the_technician_may_plan_but_not_configure(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("technik", "technik-passwort-1", ROLE_TI, must_change_password=False)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "technik", "password": "technik-passwort-1"}
        )
        decisions = await web.get("/api/decisions")
        includes = await web.get("/api/includes")
        config = await web.put("/api/config", json={"yaml": "server:\n  base_url: x\n"})
        users = await web.get("/api/users")
        return decisions, includes, config, users

    decisions, includes, config, users = run(app, scenario)

    assert decisions.status_code == 200
    assert includes.status_code == 200
    assert config.status_code == 403
    assert users.status_code == 403


@pytest.mark.slow
def test_only_an_admin_manages_accounts(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("technik", "technik-passwort-1", ROLE_TI, must_change_password=False)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "technik", "password": "technik-passwort-1"}
        )
        refused = await web.post(
            "/api/users",
            json={"username": "neu", "role": ROLE_RO, "password": "neu-passwort-1"},
        )
        await web.post("/api/auth/logout")
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        created = await web.post(
            "/api/users",
            json={"username": "neu", "role": ROLE_RO, "password": "neu-passwort-1"},
        )
        listed = await web.get("/api/users")
        removed = await web.delete("/api/users/neu")
        return refused, created, listed, removed

    refused, created, listed, removed = run(app, scenario)

    assert refused.status_code == 403
    assert created.status_code == 200
    assert created.json()["user"]["must_change_password"] is True
    assert {user["username"] for user in listed.json()["users"]} == {"admin", "technik", "neu"}
    assert removed.status_code == 200


def test_existing_accounts_keep_their_window_and_start_in_smb_mode(tmp_path: Path) -> None:
    path = tmp_path / "users.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE users (username TEXT PRIMARY KEY, password TEXT, role TEXT,"
            " must_change_password INTEGER, created_at TEXT, play_window_start TEXT,"
            " play_window_end TEXT)"
        )
        db.execute(
            "INSERT INTO users VALUES ('reader', ?, ?, 0, '', '08:00', '10:00')",
            (_hash_password("reader-pass"), ROLE_RO),
        )
    store = UserStore(path)
    reader = store.verify("reader", "reader-pass")
    assert reader is not None
    assert (reader.play_mode, reader.play_window_start, reader.play_window_end) == (
        "smb", "08:00", "10:00"
    )
    store.set_play_mode("reader", "http")
    assert UserStore(path).list()[0].play_mode == "http"
    assert store.set_play_mode("reader", "smb").play_mode == "smb"


def test_play_window_is_half_open_and_normalizes_legacy_bounds(tmp_path: Path) -> None:
    assert within_play_window(time(8), "08:00", "10:00")
    assert within_play_window(time(9, 59, 59), "08:00", "10:00")
    assert not within_play_window(time(10), "08:00", "10:00")
    assert not within_play_window(time(7, 59), "08:00", "10:00")
    path = tmp_path / "users.sqlite"
    store = UserStore(path)
    store.create("reader", "reader-pass", ROLE_RO)
    for start, end, expected in (
        ("", "21:00", ("19:00", "21:00")),
        ("18:00", "24:00", ("18:00", "22:30")),
        ("10:00", "10:00", ("19:00", "22:30")),
        ("23:00", "02:00", ("19:00", "22:30")),
        ("9:00", "21:60", ("19:00", "22:30")),
    ):
        with pytest.raises(AuthError):
            store.set_play_window("reader", start, end)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE users SET play_window_start = ?, play_window_end = ?", (start, end))
        reader = store.get("reader")
        assert reader is not None
        assert (reader.play_window_start, reader.play_window_end) == expected
        assert within_play_window(time.fromisoformat(expected[0]), start, end)
        assert not within_play_window(time.fromisoformat(expected[1]), start, end)
        assert not within_play_window(time(12), start, end)


def test_play_mode_requires_admin_and_reaches_login_and_session(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    for role in (ROLE_RO, ROLE_TI):
        app.state.users.create(role, "reader-pass", role, must_change_password=False)
    app.state.users.set_play_window(ROLE_RO, "08:00", "10:00")

    async def scenario(web):
        for role in (ROLE_RO, ROLE_TI):
            login = await web.post(
                "/api/auth/login", json={"username": role, "password": "reader-pass"}
            )
            assert login.json()["play_mode"] == "smb"
            denied = await web.post(f"/api/users/{role}/play-mode", json={"play_mode": "http"})
            assert denied.status_code == 403
            await web.post("/api/auth/logout")
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        for username, mode in ((ROLE_RO, "HTTP"), ("missing", "http")):
            invalid = await web.post(f"/api/users/{username}/play-mode", json={"play_mode": mode})
            assert invalid.status_code == 422
        updated = await web.post(f"/api/users/{ROLE_RO}/play-mode", json={"play_mode": "http"})
        assert updated.json()["user"]["play_mode"] == "http"
        await web.post("/api/auth/logout")
        login = await web.post(
            "/api/auth/login", json={"username": ROLE_RO, "password": "reader-pass"}
        )
        for response in (login, await web.get("/api/auth/me")):
            session = response.json()
            assert session["play_mode"] == "http"
            assert session["play_window_start"] == "08:00"
            assert session["play_window_end"] == "10:00"
            assert session["play_timezone"] == "Europe/Berlin"

    run(app, scenario)


def test_auth_disabled_does_not_offer_http_playback(tmp_path: Path) -> None:
    from avior_mediamanagement.auth_service import AuthService
    from avior_mediamanagement.oidc import OidcSettings

    store = UserStore(tmp_path / "users.sqlite")
    store.create("reader", "reader-pass", ROLE_RO)
    reader = store.set_play_mode("reader", "http")
    auth = AuthService(
        users=store,
        oidc_settings=OidcSettings.from_environment({}),
        require_auth=False,
        play_timezone_getter=lambda: "Asia/Tokyo",
    )
    payload = auth.user_payload(reader)
    assert payload["play_mode"] == "smb"
    assert payload["play_timezone"] == "Asia/Tokyo"


@pytest.mark.slow
def test_an_admin_sets_the_per_user_play_window(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"}
        )
        refused = await web.post(
            "/api/users/leser/play-window",
            json={"play_window_start": "08:00", "play_window_end": "10:00"},
        )
        await web.post("/api/auth/logout")
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        invalid = await web.post(
            "/api/users/leser/play-window",
            json={"play_window_start": "10:00", "play_window_end": "08:00"},
        )
        updated = await web.post(
            "/api/users/leser/play-window",
            json={"play_window_start": "08:00", "play_window_end": "10:00"},
        )
        await web.post(
            "/api/auth/logout",
        )
        await web.post(
            "/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"}
        )
        me = await web.get("/api/auth/me")
        return refused, invalid, updated, me

    refused, invalid, updated, me = run(app, scenario)

    assert refused.status_code == 403
    assert invalid.status_code == 422
    assert updated.status_code == 200
    assert updated.json()["user"]["play_window_start"] == "08:00"
    assert updated.json()["user"]["play_window_end"] == "10:00"
    assert me.json()["play_window_start"] == "08:00"
    assert me.json()["play_window_end"] == "10:00"


@pytest.mark.slow
def test_the_last_admin_cannot_be_deleted(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        return await web.delete("/api/users/admin")

    assert run(app, scenario).status_code == 422


@pytest.mark.slow
def test_a_reset_password_must_be_changed_and_ends_the_sessions(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO)

    async def reader():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                login = await web.post(
                    "/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"}
                )
                await asyncio.sleep(0)
                return login.json()["must_change_password"]

    async def admin_reset():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
                reset = await web.post(
                    "/api/users/leser/password", json={"password": "zurueckgesetzt-1"}
                )
                return reset.json()["user"]

    first_login_flag = asyncio.run(reader())
    user = asyncio.run(admin_reset())

    assert first_login_flag is True
    assert user["must_change_password"] is True
    # The old password no longer opens the account, the new one does.
    assert app.state.users.verify("leser", "leser-passwort-1") is None
    assert app.state.users.verify("leser", "zurueckgesetzt-1") is not None


@pytest.mark.slow
def test_the_session_cookie_ends_at_logout(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        before = await web.get("/api/status")
        await web.post("/api/auth/logout")
        after = await web.get("/api/status")
        return before, after

    before, after = run(app, scenario)

    assert before.status_code == 200
    assert after.status_code == 401

@pytest.mark.slow
def test_a_fresh_state_starts_with_admin_admin(tmp_path: Path) -> None:
    """Without ADMIN_PASSWORD the first account is admin/admin and must be changed."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment={},
    )

    async def scenario(web):
        login = await web.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        me = await web.get("/api/auth/me")
        return login, me

    login, me = run(app, scenario)

    assert login.status_code == 200
    assert me.json()["role"] == ROLE_ADMIN
    assert me.json()["must_change_password"] is True

def test_admin_password_recovers_an_account_that_was_never_used(tmp_path: Path) -> None:
    """A forgotten initial password is recoverable without deleting the state."""
    store = UserStore(tmp_path / "users.sqlite")
    assert store.ensure_admin()[1] == "created"

    # Repeating it is harmless: an unused account is simply set again.
    assert store.ensure_admin("admin")[1] == "reset"
    assert store.ensure_admin("neues-start-1")[1] == "reset"
    assert store.verify("admin", "neues-start-1") is not None

    # Once the account has been used, an environment variable no longer wins.
    store.set_password("admin", "eigenes-passwort-1", must_change_password=False)
    assert store.ensure_admin("nochmal-1")[1] == ""
    assert store.verify("admin", "eigenes-passwort-1") is not None


@pytest.mark.slow
def test_an_account_of_the_provider_refuses_a_password_login(tmp_path: Path) -> None:
    """The provider owns these accounts: a password would be a second way in."""
    app = make_app(tmp_path)
    users = app.state.users
    user = users.apply_provider_role("rschiegg", "admin", "sub-rschiegg", email="r@example.org")
    # A hash that already sits in the row (written before the guard) must not
    # open a session either.
    connection = sqlite3.connect(users.path)
    connection.execute(
        "UPDATE users SET password = ? WHERE username = ?",
        (_hash_password("bekanntes-passwort"), "rschiegg"),
    )
    connection.commit()
    connection.close()

    async def scenario(web):
        login = await web.post(
            "/api/auth/login",
            json={"username": "rschiegg", "password": "bekanntes-passwort"},
        )
        return login

    login = run(app, scenario)

    assert user.source == "oidc"
    assert login.status_code == 403
    assert "Identitätsanbieter" in login.json()["detail"]


def test_a_provider_account_gets_no_local_password(tmp_path: Path) -> None:
    users = UserStore(tmp_path / "users.sqlite")
    users.apply_provider_role("rschiegg", "admin", "sub-rschiegg")

    try:
        users.set_password("rschiegg", "fremdes-passwort-1", must_change_password=False)
    except AuthError as exc:
        assert "Identitätsanbieter" in str(exc)
    else:  # pragma: no cover - the guard is the point of this test
        raise AssertionError("set_password accepted a provider account")


def run_from(app, client, scenario):
    """Like `run`, but the app sees a fixed client address."""

    async def wrapper():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=client)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                return await scenario(web)

    return asyncio.run(wrapper())


@pytest.mark.slow
def test_a_known_password_still_works_after_a_few_wrong_ones(
    tmp_path: Path, monkeypatch
) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.01)
    app = make_app(tmp_path)

    async def scenario(web):
        wrong = [
            await web.post("/api/auth/login", json={"username": "admin", "password": "falsch-falsch"})
            for _ in range(3)
        ]
        right = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        return wrong, right

    wrong, right = run_from(app, ("10.1.2.3", 5000), scenario)

    assert [answer.status_code for answer in wrong] == [401, 401, 401]
    assert right.status_code == 200
    assert right.json()["authenticated"] is True


def test_too_many_failures_refuse_even_the_correct_password(
    tmp_path: Path, monkeypatch
) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_LOGIN_MAX_FAILURES", 3)
    app = make_app(tmp_path)

    async def block(web):
        for _ in range(3):
            await web.post(
                "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
            )
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )

    async def elsewhere(web):
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )

    blocked = run_from(app, ("10.9.9.9", 5000), block)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    assert "Fehlversuche" in blocked.json()["detail"]
    # Another address is a separate bucket.
    assert run_from(app, ("10.9.9.10", 5000), elsewhere).status_code == 200


@pytest.mark.slow
def test_a_successful_sign_in_clears_the_failure_count(tmp_path: Path, monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_LOGIN_MAX_FAILURES", 2)
    app = make_app(tmp_path)

    async def scenario(web):
        first = await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )
        good = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        again = await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )
        return first, good, again

    first, good, again = run_from(app, ("10.4.4.4", 5000), scenario)

    assert (first.status_code, good.status_code, again.status_code) == (401, 200, 401)


@pytest.mark.slow
def test_the_served_build_is_reported(tmp_path: Path) -> None:
    """The deploy id and the library scan name what the page answers with."""
    app = make_app(tmp_path)

    async def scenario(web):
        config = await web.get("/api/auth/config")
        anonymous = await web.get("/api/auth/me")
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        signed_in = await web.get("/api/auth/me")
        return config, anonymous, signed_in

    config, anonymous, signed_in = run(app, scenario)

    marker = config.json()["deploy"]
    full = config.json()["deploy_full"]
    assert full.startswith(marker) or marker == full
    assert len(marker) == 10
    assert anonymous.json()["deploy"] == marker
    assert config.json()["deploy_source"] == signed_in.json()["deploy_source"]
    assert config.json()["deploy_source"] in {"git", "file", "env", "content"}
    assert signed_in.json()["deploy"] == marker
    # The library marker is the installed movie library package version, so it
    # is present even before this state directory has seen a scan.
    assert config.json()["library"]
    assert signed_in.json()["library"] == config.json()["library"]


def test_admin_token_login_is_disabled_when_unset(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        config = await web.get("/api/auth/config")
        token_login = await web.post("/api/auth/token-login", json={"token": "anything"})
        bearer = await web.get("/api/users", headers={"Authorization": "Bearer anything"})
        return config, token_login, bearer

    config, token_login, bearer = run(app, scenario)

    assert config.json()["token_login"] is False
    assert token_login.status_code == 403
    assert bearer.status_code == 401


def test_admin_token_signs_in_and_invalidates_on_rotation(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.0)
    app = make_app(
        tmp_path,
        extra_env={
            "OIDC_LOCAL_LOGIN": "false",
            "ADMIN_TOKEN": "super-secret-admin-token",
        },
    )

    async def scenario(web):
        config = await web.get("/api/auth/config")
        wrong = await web.post("/api/auth/token-login", json={"token": "wrong-token"})
        good = await web.post(
            "/api/auth/token-login", json={"token": "super-secret-admin-token"}
        )
        me = await web.get("/api/auth/me")
        users_resp = await web.get("/api/users")
        pw_change = await web.post(
            "/api/auth/password",
            json={"current_password": "x", "new_password": "NewPassword!123"},
        )
        cookie = web.cookies.get("dvb_session")
        return config, wrong, good, me, users_resp, pw_change, cookie

    config, wrong, good, me, users_resp, pw_change, cookie = run(app, scenario)

    assert config.json()["token_login"] is True
    assert config.json()["local_login"] is False
    assert wrong.status_code == 401
    assert good.status_code == 200
    assert good.json()["role"] == ROLE_ADMIN
    assert good.json()["source"] == "token"
    for response in (good, me):
        session = response.json()
        assert session["play_mode"] == "smb"
        assert session["play_window_start"] == "19:00"
        assert session["play_window_end"] == "22:30"
        assert session["play_timezone"] == "Europe/Berlin"
    assert me.json()["authenticated"] is True
    assert me.json()["role"] == ROLE_ADMIN
    assert users_resp.status_code == 200
    assert pw_change.status_code == 403
    assert cookie

    # Rotating ADMIN_TOKEN invalidates sessions opened under the old token.
    rotated_app = make_app(
        tmp_path,
        extra_env={"OIDC_LOCAL_LOGIN": "false", "ADMIN_TOKEN": "rotated-admin-token"},
    )

    async def after_rotation(web):
        web.cookies.set("dvb_session", cookie)
        return await web.get("/api/users")

    assert run(rotated_app, after_rotation).status_code == 401


def test_admin_token_bearer_header_authenticates_api_requests(tmp_path: Path) -> None:
    app = make_app(
        tmp_path,
        extra_env={
            "OIDC_LOCAL_LOGIN": "false",
            "ADMIN_TOKEN": "bearer-secret-token",
        },
    )

    async def scenario(web):
        bad = await web.get("/api/users", headers={"Authorization": "Bearer wrong"})
        ok_users = await web.get(
            "/api/users", headers={"Authorization": "Bearer bearer-secret-token"}
        )
        ok_me = await web.get(
            "/api/auth/me", headers={"Authorization": "Bearer bearer-secret-token"}
        )
        return bad, ok_users, ok_me

    bad, ok_users, ok_me = run(app, scenario)

    assert bad.status_code == 401
    assert ok_users.status_code == 200
    assert ok_me.json()["authenticated"] is True
    assert ok_me.json()["role"] == ROLE_ADMIN
    assert ok_me.json()["source"] == "token"


def test_login_throttle_delays_blocks_clears_and_isolates_clients() -> None:
    from avior_mediamanagement.auth_service import LoginThrottle

    now = [100.0]
    throttle = LoginThrottle(
        window_seconds=60.0,
        free_failures=2,
        delay_seconds=1.25,
        max_failures=3,
        tracked_clients=10,
        clock=lambda: now[0],
    )

    assert throttle.check("10.0.0.1") is None
    assert throttle.record_failure("10.0.0.1") == 0.0
    assert throttle.record_failure("10.0.0.1") == 0.0
    assert throttle.check("10.0.0.1") is None
    assert throttle.record_failure("10.0.0.1") == 1.25

    wait = throttle.check("10.0.0.1")
    assert wait == 60
    assert throttle.check("10.0.0.2") is None

    throttle.clear("10.0.0.1")
    assert throttle.check("10.0.0.1") is None


def test_login_throttle_prunes_expired_and_caps_tracked_clients() -> None:
    from avior_mediamanagement.auth_service import LoginThrottle

    now = [10.0]
    throttle = LoginThrottle(
        window_seconds=30.0,
        free_failures=1,
        delay_seconds=0.5,
        max_failures=1,
        tracked_clients=2,
        clock=lambda: now[0],
    )

    throttle.record_failure("10.0.0.1")
    assert throttle.check("10.0.0.1") == 30

    # Advancing past the window expires the block.
    now[0] = 45.0
    assert throttle.check("10.0.0.1") is None

    # Exceeding tracked_clients drops the oldest tracked address.
    throttle.record_failure("10.0.0.1")
    throttle.record_failure("10.0.0.2")
    throttle.record_failure("10.0.0.3")
    assert throttle.check("10.0.0.1") is None
    assert throttle.check("10.0.0.2") is not None
    assert throttle.check("10.0.0.3") is not None


def test_auth_service_movie_db_user_headers_applies_admin_group(tmp_path: Path) -> None:
    from avior_mediamanagement.auth import User
    from avior_mediamanagement.auth_service import AuthService
    from avior_mediamanagement.oidc import OidcSettings

    service = AuthService(
        users=UserStore(tmp_path / "users.sqlite"),
        oidc_settings=OidcSettings.from_environment({"OIDC_ADMIN_GROUP": "stack-admins"}),
    )

    local_admin = User(username="admin", role=ROLE_ADMIN, must_change_password=False)
    assert service.movie_db_user_headers(local_admin) == {
        "x-user-id": "local:admin",
        "x-user-name": "admin",
        "x-user-email": "",
        "x-user-groups": "stack-admins",
        "x-user-read-only": "0",
    }

    oidc_admin = User(
        username="chef",
        role=ROLE_ADMIN,
        must_change_password=False,
        source="oidc",
        subject="sub-1",
        email="chef@example.org",
        groups=("Stack-Admins", "other"),
    )
    assert service.movie_db_user_headers(oidc_admin)["x-user-groups"] == "Stack-Admins,other"

    planner = User(username="planer", role=ROLE_TI, must_change_password=False, groups=("users",))
    assert service.movie_db_user_headers(planner)["x-user-groups"] == "users"
