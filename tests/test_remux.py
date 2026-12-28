from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from fastapi import HTTPException

from avior_mediamanagement.streaming import StreamManager


@pytest.fixture(scope="module")
def movie(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg tools are required for real remux tests")
    root = tmp_path_factory.mktemp("remux")
    subtitle = root / "dialogue.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:00,700\nHello\n", encoding="utf-8")
    path = root / "private recording.mkv"
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
        "-i", str(subtitle),
        "-map", "0:v", "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "1:a", "-map", "2:s",
        "-c:v:0", "ffv1", "-c:v:1", "mpeg2video", "-c:a:0", "aac", "-c:a:1", "flac",
        "-c:a:2", "ac3", "-c:s", "srt", "-metadata:s:a:0", "language=deu",
        "-metadata:s:a:2", "language=eng", str(path),
    ], check=True, timeout=10)
    return path


def test_remux_preserves_playable_tracks_and_languages(movie):
    async def run():
        manager = StreamManager()
        try:
            response = await manager.response("alice", movie)
            assert response.media_type == "video/mp2t"
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["content-encoding"] == "identity"
            assert response.headers["accept-ranges"] == "none"
            assert response.headers["x-accel-buffering"] == "no"
            return b"".join([part async for part in response.body_iterator])
        finally:
            await manager.close()

    data = asyncio.run(run())
    result = subprocess.run([
        "ffprobe", "-v", "error", "-of", "json", "-show_entries",
        "format=format_name:stream=codec_name:stream_tags=language", "pipe:0",
    ], input=data, capture_output=True, check=True, timeout=5)
    info = json.loads(result.stdout)
    assert info["format"]["format_name"] == "mpegts"
    assert [(s["codec_name"], s.get("tags", {}).get("language")) for s in info["streams"]] == [
        ("mpeg2video", None), ("aac", "deu"), ("ac3", "eng"),
    ]


def test_unreadable_input_is_rejected_before_success(movie, caplog):
    async def run():
        manager = StreamManager(per_user=1)
        try:
            with pytest.raises(HTTPException) as error:
                await manager.response("bob", movie.with_name("secret.mkv"))
            assert error.value.status_code == 422
            assert "secret.mkv" not in str(error.value.detail) + caplog.text
            assert (await manager.response("bob", movie)).status_code == 200
        finally:
            await manager.close()

    asyncio.run(run())


@pytest.fixture
def looping(monkeypatch):
    # Keep a real producer alive and exercise full OS pipes without a large fixture.
    spawn = asyncio.create_subprocess_exec
    children = []

    async def loop_movie(*args, **kwargs):
        if args[0] == "ffmpeg":
            args = (args[0], "-stream_loop", "-1", *args[1:])
        child = await spawn(*args, **kwargs)
        if args[0] == "ffmpeg":
            children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", loop_movie)
    return children


def test_process_limits_abort_and_shutdown(movie, looping):
    async def run():
        manager = StreamManager(per_user=1, total=2)
        try:
            first = await manager.response("alice", movie)
            with pytest.raises(HTTPException) as error:
                await manager.response("alice", movie)
            assert error.value.status_code == 429
            await manager.response("bob", movie)
            with pytest.raises(HTTPException) as error:
                await manager.response("carol", movie)
            assert error.value.status_code == 503
            assert len(looping) == 2 and all(p.returncode is None for p in looping)

            async def disconnected():
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.body":
                    await asyncio.Future()

            await first({"type": "http"}, disconnected, send)
            assert looping[0].returncode is not None
            await manager.response("alice", movie)
        finally:
            await manager.close()
        assert all(p.returncode is not None for p in looping)
        with pytest.raises(HTTPException) as error:
            await manager.response("alice", movie)
        assert error.value.status_code == 503

    asyncio.run(asyncio.wait_for(run(), 10))


def test_cancel_while_sending_headers_reaps_before_iteration(movie, looping):
    async def run():
        manager = StreamManager()
        started = asyncio.Event()

        async def receive():
            await asyncio.Future()

        async def send(message):
            assert message["type"] == "http.response.start"
            started.set()
            await asyncio.Future()

        try:
            response = await manager.response("alice", movie)
            task = asyncio.create_task(response({"type": "http"}, receive, send))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert looping[0].returncode is not None
        finally:
            await manager.close()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_shutdown_during_spawn_does_not_orphan_child(tmp_path, monkeypatch):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def run():
        launched = asyncio.Event()
        release = asyncio.Event()

        async def delayed_spawn(*args, **kwargs):
            child = await spawn(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)
            children.append(child)
            launched.set()
            await release.wait()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
        manager = StreamManager()
        start = asyncio.create_task(manager.response("alice", tmp_path / "movie.mkv"))
        try:
            await launched.wait()
            asyncio.get_running_loop().call_soon(release.set)
            await manager.close()
            assert children[0].returncode is not None
            with pytest.raises(HTTPException) as error:
                await start
            assert error.value.status_code == 503
        finally:
            release.set()
            await manager.close()

    asyncio.run(asyncio.wait_for(run(), 5))


def test_missing_executable_is_a_safe_service_error(tmp_path, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise FileNotFoundError("sensitive path")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unavailable)
    with pytest.raises(HTTPException) as error:
        asyncio.run(StreamManager().response("alice", tmp_path / "movie.mkv"))
    assert error.value.status_code == 503
    assert "sensitive" not in str(error.value.detail)


@pytest.mark.parametrize("stall, expected", [(False, 422), (True, 504)])
def test_no_first_bytes_never_returns_a_stream(movie, monkeypatch, caplog, stall, expected):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def fail_remux(*args, **kwargs):
        if args[0] != "ffmpeg":
            return await spawn(*args, **kwargs)
        script = "import sys,time; sys.stderr.write('sensitive-path'*20000); sys.stderr.flush(); "
        child = await spawn(sys.executable, "-c", script + ("time.sleep(30)" if stall else "sys.exit(1)"), **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_remux)

    async def run():
        manager = StreamManager(start_timeout=1.5)
        try:
            with pytest.raises(HTTPException) as error:
                await manager.response("alice", movie)
            assert error.value.status_code == expected
            assert "sensitive-path" not in str(error.value.detail) + caplog.text
            assert children[0].returncode is not None
        finally:
            await manager.close()

    asyncio.run(run())
