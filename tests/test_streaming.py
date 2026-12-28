"""HTTP playback through the real login gate, grant store and media index."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.responses import StreamingResponse

from avior_mediamanagement import app as app_module
from avior_mediamanagement.auth import ROLE_ADMIN, ROLE_RO, ROLE_TI
from avior_mediamanagement.library import build_index, index_entry
from tests.test_auth import ADMIN_PASSWORD, make_app, run
from tests.test_pending import pool_file

TOKEN = "/api/library/stream-token"
STREAM = "/api/library/stream/"


@pytest.fixture
def playback(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    service = app.state.timer_service
    movie = tmp_path / "library" / "Über den Wolken.mkv"
    movie.parent.mkdir()
    movie.write_bytes(b"video")
    root = str(movie.parent)
    service.last_library = build_index(
        (index_entry(movie, modified=movie.stat().st_mtime),),
        scanned_roots=(root,), root_counts={root: 1},
    )

    class Clock(datetime):
        instant = datetime(2026, 7, 1, 17, tzinfo=timezone.utc)  # 19:00 Berlin

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    monkeypatch.setattr(app_module, "datetime", Clock)
    starts = []

    async def response(username, path):
        starts.append((username, Path(path)))
        return StreamingResponse(iter([b"transport stream"]), media_type="video/mp2t")

    monkeypatch.setattr(service.stream_manager, "response", response)
    return app, movie, starts, Clock


async def login(app, web, role=ROLE_TI, mode="http"):
    users = app.state.users
    if role != ROLE_ADMIN:
        users.create(role, ADMIN_PASSWORD, role, must_change_password=False)
    users.set_play_mode(role, mode)
    result = await web.post("/api/auth/login", json={"username": role, "password": ADMIN_PASSWORD})
    assert result.status_code == 200


async def issue(web, path: Path) -> str:
    result = await web.post(TOKEN, json={"path": path.as_posix()})
    assert result.status_code == 200, result.text
    grant = result.json()
    assert re.fullmatch(STREAM + r"[A-Za-z0-9_-]{43}", grant["url"])
    assert grant["expires_in"] > 0
    return grant["url"]


@pytest.mark.parametrize("role", [ROLE_ADMIN, ROLE_TI])
def test_player_can_probe_then_start_once_without_a_cookie(playback, role):
    app, movie, starts, _ = playback

    async def scenario(web):
        await login(app, web, role)
        url = await issue(web, movie)
        web.cookies.clear()
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 401
        probe = await web.head(url)
        assert probe.status_code == 200
        assert not probe.content
        assert (await web.get(url, headers={"Range": "bytes=12-"})).status_code == 416
        assert not starts
        stream = await web.get(url, headers={"Range": "bytes=0-"})
        assert stream.status_code == 200
        assert stream.content == b"transport stream"
        assert (await web.get(url)).status_code == 404
        assert starts == [(role, movie)]

    run(app, scenario)


def test_only_exact_player_requests_bypass_login(playback):
    app, _, starts, _ = playback

    async def scenario(web):
        unknown = STREAM + "a" * 43
        assert (await web.get(unknown)).status_code == 404
        assert (await web.head(unknown)).status_code == 404
        assert (await web.post(unknown)).status_code == 401
        for path in (STREAM, unknown[:-1], unknown + "b", unknown[:-1] + ".", unknown + "/extra"):
            assert (await web.get(path)).status_code == 401
        assert not starts

    run(app, scenario)


@pytest.mark.parametrize(("role", "mode"), [(ROLE_RO, "http"), (ROLE_TI, "smb")])
def test_only_http_accounts_with_library_access_can_issue_grants(playback, role, mode):
    app, movie, starts, _ = playback

    async def scenario(web):
        await login(app, web, role, mode)
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403
        assert not starts

    run(app, scenario)


@pytest.mark.parametrize("change", ["role", "mode", "deleted", "auth_disabled"])
def test_player_rechecks_access_after_issue(playback, change):
    app, movie, starts, _ = playback

    async def scenario(web):
        await login(app, web)
        url = await issue(web, movie)
        web.cookies.clear()
        if change == "role":
            app.state.users.set_role(ROLE_TI, ROLE_RO)
        elif change == "mode":
            app.state.users.set_play_mode(ROLE_TI, "smb")
        elif change == "deleted":
            app.state.users.delete(ROLE_TI)
        else:
            app.state.auth.require_auth = False
            assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403
        assert (await web.get(url)).status_code == 403
        assert not starts

    run(app, scenario)


def test_window_is_half_open_in_service_timezone_for_issue_and_start(playback):
    app, movie, starts, clock = playback

    async def scenario(web):
        await login(app, web)
        app.state.users.set_play_window(ROLE_TI, "19:00", "19:01")
        start = clock.instant
        clock.instant = start.replace(hour=16, minute=59, second=59)
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403
        clock.instant = start
        url = await issue(web, movie)
        clock.instant = start.replace(second=59)
        assert (await web.head(url)).status_code == 200
        clock.instant = start.replace(minute=1)
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403
        web.cookies.clear()
        assert (await web.get(url)).status_code == 403
        assert not starts

    run(app, scenario)


def test_grant_requires_a_scan_and_an_indexed_file(playback):
    app, movie, starts, _ = playback
    unknown = movie.with_name("Not scanned.mkv")
    unknown.write_bytes(b"other video")

    async def scenario(web):
        await login(app, web)
        for path in (unknown.as_posix(), "https://example.invalid/video.mkv"):
            assert (await web.post(TOKEN, json={"path": path})).status_code == 404
        app.state.timer_service.last_library = None
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 409
        assert not starts

    run(app, scenario)


@pytest.mark.parametrize("change", ["changed", "deleted"])
def test_stale_index_entries_fail_at_issue_and_at_player_start(playback, change):
    app, movie, starts, _ = playback

    async def scenario(web):
        await login(app, web)
        url = await issue(web, movie)
        if change == "deleted":
            movie.unlink()
        else:
            modified = movie.stat().st_mtime + 10
            os.utime(movie, (modified, modified))
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 404
        web.cookies.clear()
        assert (await web.head(url)).status_code == 404
        assert (await web.get(url)).status_code == 404
        assert not starts

    run(app, scenario)


def test_pending_playback_requires_a_recognized_pool_recording(playback, tmp_path):
    app, _, starts, _ = playback
    pool = tmp_path / "recording"
    pool.mkdir()
    recording = pool_file(pool, "Sommer auf Asphalt_2026-11-09-20-13-06-Das Erste HD (AC3,deu)")
    unknown = pool / "Ohne Alles_2026-11-01-20-13-06-arte HD (deu).ts"
    unknown.write_bytes(b"no sidecar")
    service = app.state.timer_service
    media = service.config.media.model_copy(update={"pending_paths": (str(pool),)})
    service.config = service.config.model_copy(update={"media": media})

    async def scenario(web):
        await login(app, web)
        assert (await web.post(TOKEN, json={"path": unknown.as_posix()})).status_code == 404
        url = await issue(web, recording)
        web.cookies.clear()
        assert (await web.get(url)).status_code == 200
        assert starts == [(ROLE_TI, recording)]

    run(app, scenario)
