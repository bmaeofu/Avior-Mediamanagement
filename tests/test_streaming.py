"""HTTP playback through the real login gate, grant store and media index."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pytest

from avior_mediamanagement import app as app_module
from avior_mediamanagement import stream_grants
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
    movie = tmp_path / "library" / "Über den Wolken #1 & 100%.mkv"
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
    return app, movie, Clock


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
    prefix, filename = grant["url"].rsplit("/", 1)
    assert re.fullmatch(STREAM + r"[A-Za-z0-9_-]{43}", prefix)
    assert filename == quote(path.name)
    assert grant["expires_in"] > 0
    return grant["url"]


@pytest.mark.parametrize("role", [ROLE_ADMIN, ROLE_TI, ROLE_RO])
def test_player_can_probe_and_seek_without_a_cookie(playback, role):
    app, movie, _ = playback

    async def scenario(web):
        await login(app, web, role)
        url = await issue(web, movie)
        web.cookies.clear()
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 401
        wrong_name = url.rsplit("/", 1)[0] + "/Other.mkv"
        assert (await web.get(wrong_name)).status_code == 404
        probe = await web.head(url)
        assert probe.status_code == 200
        assert not probe.content
        assert probe.headers["content-length"] == "5"
        assert probe.headers["content-type"] == "video/x-matroska"
        assert probe.headers["accept-ranges"] == "bytes"
        invalid = await web.get(url, headers={"Range": "bytes=12-"})
        assert invalid.status_code == 416
        assert invalid.headers["content-range"] == "bytes */5"
        stream = await web.get(url)
        assert stream.status_code == 200 and stream.content == b"video"
        assert stream.headers["cache-control"] == "no-store"
        assert stream.headers["content-encoding"] == "identity"
        for requested, expected, span in [
            ("0-", b"video", "0-4"), ("3-", b"eo", "3-4"),
            ("1-2", b"id", "1-2"), ("-3", b"deo", "2-4"),
        ]:
            response = await web.get(url, headers={"Range": f"bytes={requested}"})
            assert response.status_code == 206
            assert response.content == expected
            assert response.headers["content-range"] == f"bytes {span}/5"
            assert int(response.headers["content-length"]) == len(expected)

    run(app, scenario)


def test_only_exact_player_requests_bypass_login(playback):
    app, _, _ = playback

    async def scenario(web):
        prefix = STREAM + "a" * 43
        unknown = prefix + "/Film.mkv"
        assert (await web.get(unknown)).status_code == 404
        assert (await web.head(unknown)).status_code == 404
        assert (await web.post(unknown)).status_code == 401
        for path in (STREAM, prefix, prefix[:-1] + "/Film.mkv", prefix + "b/Film.mkv", unknown + "/extra"):
            assert (await web.get(path)).status_code == 401

    run(app, scenario)


@pytest.mark.parametrize("role", [ROLE_RO, ROLE_TI])
def test_only_http_accounts_can_issue_grants(playback, role):
    app, movie, _ = playback

    async def scenario(web):
        await login(app, web, role, "smb")
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403

    run(app, scenario)


@pytest.mark.parametrize("change", ["mode", "deleted", "auth_disabled"])
def test_player_rechecks_access_after_issue(playback, change):
    app, movie, _ = playback

    async def scenario(web):
        await login(app, web)
        url = await issue(web, movie)
        web.cookies.clear()
        if change == "mode":
            app.state.users.set_play_mode(ROLE_TI, "smb")
        elif change == "deleted":
            app.state.users.delete(ROLE_TI)
        else:
            app.state.auth.require_auth = False
            assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 403
        assert (await web.get(url)).status_code == 403

    run(app, scenario)


def test_read_only_account_edits_own_marks_but_not_the_library(playback):
    app, movie, _ = playback

    async def scenario(web):
        await login(app, web, ROLE_RO)
        assert (await web.get("/api/library")).status_code == 200
        path = movie.as_posix()
        marked = await web.post("/api/library/marks/detail", json={"path": path, "rating": 4, "status": "gesehen"})
        assert marked.status_code == 200, marked.text
        detail = await web.get("/api/library/marks/detail", params={"path": path})
        assert detail.json()["rating"] == 4
        for url, body in [
            ("/api/library/move", {"sources": [path], "target_directory": "/x"}),
            ("/api/library/rescan", {}),
        ]:
            assert (await web.post(url, json=body)).status_code == 403, url
        assert (await web.get("/api/library/scrape-discrepancies")).status_code == 403

    run(app, scenario)


def test_window_is_half_open_in_service_timezone_for_issue_and_start(playback):
    app, movie, clock = playback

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

    run(app, scenario)


@pytest.mark.parametrize("hours", [None, 2])
def test_stream_maximum_age_from_issue(playback, monkeypatch, hours):
    app, movie, _ = playback
    now = 0.0
    monkeypatch.setattr(stream_grants, "monotonic", lambda: now)
    if hours is not None:
        service = app.state.timer_service
        settings = service.config.playback.model_validate({"stream_max_hours": hours})
        service.config = service.config.model_copy(update={"playback": settings})

    async def scenario(web):
        nonlocal now
        await login(app, web)
        url = await issue(web, movie)
        token = url.split("/")[-2]
        store = app.state.timer_service.stream_grants
        grant = store.lookup(token, "player")
        now = 30
        grant.begin("player")
        now = (hours or 24) * 3600 - 1
        assert store.lookup(token, "player") is grant
        now += 1
        assert store.lookup(token, "player") is None
        grant.end()

    run(app, scenario)


@pytest.mark.parametrize("idle_minutes", [None, 0, 5, 60])
def test_only_started_sessions_can_seek_after_window_and_expire_when_idle(playback, monkeypatch, idle_minutes):
    app, movie, clock = playback
    if idle_minutes is not None:
        service = app.state.timer_service
        settings = service.config.playback.model_validate({"stream_idle_minutes": idle_minutes})
        service.config = service.config.model_copy(update={"playback": settings})
    now = 0.0
    monkeypatch.setattr(stream_grants, "monotonic", lambda: now)

    async def scenario(web):
        nonlocal now
        await login(app, web)
        url = await issue(web, movie)
        unused = await issue(web, movie)
        assert unused != url
        assert (await web.get(unused, headers={"Range": "bytes=20-"})).status_code == 416
        assert (await web.get(url, headers={"Range": "bytes=0-1"})).content == b"vi"
        clock.instant = clock.instant.replace(hour=21)
        now = 10
        assert (await web.get(unused, headers={"Range": "bytes=1-"})).status_code == 403
        assert (await web.get(url, headers={"Range": "bytes=2-"})).content == b"deo"
        now = 70
        assert (await web.head(unused)).status_code == 404
        assert (await web.get(url, headers={"Range": "bytes=1-"})).content == b"ideo"
        if idle_minutes:
            now += idle_minutes * 60 - 1
            assert (await web.head(url)).status_code == 200
            now += 1
        else:
            now = 24 * 3600 - 1
            assert (await web.get(url, headers={"Range": "bytes=2-"})).content == b"deo"
            now += 1
        assert (await web.get(url, headers={"Range": "bytes=0-"})).status_code == 404

    run(app, scenario)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg needed to generate the AV1 fixture")
def test_av1_mkv_is_delivered_byte_for_byte_without_media_tools(playback, monkeypatch):
    app, movie, _ = playback
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=5:duration=1",
        "-c:v", "libaom-av1", "-cpu-used", "8", str(movie),
    ], check=True, timeout=15)
    app.state.timer_service.last_library = build_index(
        (index_entry(movie, modified=movie.stat().st_mtime),),
        scanned_roots=(str(movie.parent),), root_counts={str(movie.parent): 1},
    )
    monkeypatch.setenv("PATH", "")

    async def scenario(web):
        await login(app, web)
        url = await issue(web, movie)
        web.cookies.clear()
        assert (await web.get(url)).content == movie.read_bytes()
        assert (await web.get(url, headers={"Range": "bytes=-256"})).content == movie.read_bytes()[-256:]

    run(app, scenario)


def test_mp4_bytes_are_unchanged_and_access_is_rechecked_on_seek(playback):
    app, movie, _ = playback
    path = movie.with_suffix(".mp4")
    data = bytes(range(256)) * 1024
    path.write_bytes(data)
    service = app.state.timer_service
    service.last_library = build_index(
        (index_entry(path, modified=path.stat().st_mtime),),
        scanned_roots=(str(path.parent),), root_counts={str(path.parent): 1},
    )

    async def scenario(web):
        await login(app, web)
        url = await issue(web, path)
        response = await web.get(url, headers={"Range": "bytes=65000-200000"})
        assert response.headers["content-type"] == "video/mp4"
        assert response.content == data[65000:200001]
        app.state.users.set_play_mode(ROLE_TI, "smb")
        assert (await web.get(url, headers={"Range": "bytes=1-"})).status_code == 403

    run(app, scenario)


def test_grant_requires_a_scan_and_an_indexed_file(playback):
    app, movie, _ = playback
    unknown = movie.with_name("Not scanned.mkv")
    unknown.write_bytes(b"other video")

    async def scenario(web):
        await login(app, web)
        for path in (unknown.as_posix(), "https://example.invalid/video.mkv"):
            assert (await web.post(TOKEN, json={"path": path})).status_code == 404
        app.state.timer_service.last_library = None
        assert (await web.post(TOKEN, json={"path": movie.as_posix()})).status_code == 409

    run(app, scenario)


@pytest.mark.parametrize("change", ["changed", "deleted"])
def test_stale_index_entries_fail_at_issue_and_at_player_start(playback, change):
    app, movie, _ = playback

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

    run(app, scenario)


def test_pending_playback_requires_a_recognized_pool_recording(playback, tmp_path):
    app, _, _ = playback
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
        response = await web.get(url)
        assert response.status_code == 200
        assert response.headers["content-type"] == "video/mp2t"
        assert response.content == recording.read_bytes()

    run(app, scenario)
