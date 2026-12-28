"""Bounded, process-local MPEG-TS remuxes for already authorized library files."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import json
import logging
from pathlib import Path

import anyio
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send


_LOG = logging.getLogger(__name__)
_CHUNK = 64 * 1024
_IDLE_TIMEOUT = 60.0
_VIDEO = {"h264", "hevc", "mpeg1video", "mpeg2video", "mpeg4", "vc1"}
_AUDIO = {"aac", "aac_latm", "ac3", "eac3", "mp2", "mp3", "dts"}
# Disallow playlists, external protocols and nested network inputs even if a
# file with a library extension contains something other than a recording.
_INPUT = ("-v", "error", "-protocol_whitelist", "file", "-format_whitelist", "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mpegts,mpeg")


def _unsupported() -> HTTPException:
    return HTTPException(422, "Aufnahme kann nicht als MPEG-TS wiedergegeben werden.")


async def _drain(pipe: asyncio.StreamReader) -> int:
    # FFmpeg errors can include the source path and arbitrary input metadata.
    # Measure diagnostics without retaining or forwarding their contents.
    size = 0
    while chunk := await pipe.read(_CHUNK):
        size += len(chunk)
    return size


async def _reap(child: asyncio.subprocess.Process, errors: asyncio.Task[int]) -> None:
    assert child.stdout is not None
    # Process.wait() alone can hang when the asyncio transport paused a full
    # pipe. Keep draining both pipes through termination, including on Windows.
    output = asyncio.create_task(_drain(child.stdout))
    if child.returncode is None:
        with suppress(ProcessLookupError):
            child.terminate()
        try:
            await asyncio.wait_for(child.wait(), 0.5)
        except TimeoutError:
            with suppress(ProcessLookupError):
                child.kill()
    await asyncio.gather(child.wait(), output, errors)
    if errors.result():
        _LOG.warning("Media subprocess exited with status %s (%d stderr bytes)", child.returncode, errors.result())


@asynccontextmanager
async def _process(*args: str) -> AsyncIterator[asyncio.subprocess.Process]:
    # A cancellation during spawn must not lose the handle to a live child.
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=_CHUNK,
    ))
    try:
        child = await asyncio.shield(spawn)
        assert child.stderr is not None
        errors = asyncio.create_task(_drain(child.stderr))
    except asyncio.CancelledError:
        child = await spawn
        assert child.stderr is not None
        await _reap(child, asyncio.create_task(_drain(child.stderr)))
        raise
    try:
        yield child
    finally:
        cleanup = asyncio.create_task(_reap(child, errors))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise


async def _maps(path: Path) -> list[str]:
    async with _process(
        "ffprobe", *_INPUT, "-of", "json", "-show_entries",
        "stream=index,codec_type,codec_name,width,height:stream_disposition=attached_pic",
        "-i", str(path),
    ) as probe:
        assert probe.stdout is not None
        data = bytearray()
        while chunk := await probe.stdout.read(_CHUNK):
            if len(data) + len(chunk) > 1024 * 1024:
                raise _unsupported()
            data.extend(chunk)
        if await probe.wait():
            raise _unsupported()
    try:
        streams = json.loads(data).get("streams", [])
    except ValueError:
        raise _unsupported() from None
    video = None
    audio = []
    for stream in streams:
        codec = stream.get("codec_name")
        if (video is None and stream.get("codec_type") == "video" and codec in _VIDEO
                and stream.get("width") and stream.get("height")
                and not stream.get("disposition", {}).get("attached_pic")):
            video = stream["index"]
        elif stream.get("codec_type") == "audio" and codec in _AUDIO:
            audio.extend(("-map", f"0:{stream['index']}"))
    if video is None:
        raise _unsupported()
    return ["-map", f"0:{video}", *audio]


class _Remux:
    """One task owns both subprocesses sequentially, including all cleanup."""

    def __init__(self, path: Path) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=2)
        self.task = asyncio.create_task(self._pump(path))
        self.task.add_done_callback(self._wake_reader)

    def _wake_reader(self, task: asyncio.Task) -> None:
        if self.queue.empty():
            self.queue.put_nowait(None)

    async def _pump(self, path: Path) -> HTTPException | None:
        try:
            maps = await _maps(path)
            async with _process(
                "ffmpeg", "-hide_banner", "-nostdin", *_INPUT, "-i", str(path),
                *maps, "-c", "copy", "-f", "mpegts", "pipe:1",
            ) as child:
                assert child.stdout is not None
                while True:
                    async with asyncio.timeout(_IDLE_TIMEOUT):
                        chunk = await child.stdout.read(_CHUNK)
                        if not chunk:
                            if await child.wait():
                                return _unsupported()
                            return None
                        # Backpressure also bounds the lifetime of an abandoned
                        # response, even if ASGI never invokes its iterator.
                        await self.queue.put(chunk)
        except HTTPException as error:
            return error
        except TimeoutError:
            return HTTPException(504, "Zeitüberschreitung bei der Wiedergabe.")
        except (OSError, NotImplementedError):
            _LOG.warning("FFmpeg or ffprobe unavailable")
            return HTTPException(503, "FFmpeg ist nicht verfügbar.")

    async def read(self) -> bytes | None:
        if self.task.done() and self.queue.empty():
            return None
        return await self.queue.get()

    async def stop(self) -> None:
        if not self.task.cancelling():
            self.task.cancel()
        # Starlette's disconnect listener cancels an AnyIO scope. Do not let
        # that cancellation interrupt reaping, or propagate into it twice.
        with anyio.CancelScope(shield=True):
            await asyncio.shield(asyncio.gather(self.task, return_exceptions=True))


class _StreamResponse(StreamingResponse):
    def __init__(self, remux: _Remux, first: bytes) -> None:
        self.remux = remux
        super().__init__(self._chunks(first), media_type="video/mp2t", headers={
            "Cache-Control": "no-store", "Content-Encoding": "identity",
            "Accept-Ranges": "none", "X-Accel-Buffering": "no",
        })

    async def _chunks(self, first: bytes) -> AsyncIterator[bytes]:
        try:
            yield first
            while chunk := await self.remux.read():
                yield chunk
        finally:
            await self.remux.stop()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Sending headers can fail before the generator is ever entered.
            await self.remux.stop()


class StreamManager:
    """Single event loop; admission and reservation have no intervening await."""

    def __init__(self, *, per_user: int = 2, total: int = 8, start_timeout: float = 15.0) -> None:
        self._per_user = per_user
        self._total = total
        self._start_timeout = start_timeout
        self._active: dict[_Remux, str] = {}
        self._closed = False

    async def response(self, username: str, path: Path) -> StreamingResponse:
        if self._closed:
            raise HTTPException(503, "Wiedergabe wird beendet.")
        user = username.casefold()
        if sum(owner == user for owner in self._active.values()) >= self._per_user:
            raise HTTPException(429, "Zu viele gleichzeitige Wiedergaben für dieses Konto.")
        if len(self._active) >= self._total:
            raise HTTPException(503, "Alle Wiedergabeplätze sind belegt.")
        remux = _Remux(path)
        self._active[remux] = user
        remux.task.add_done_callback(lambda _: self._active.pop(remux))
        try:
            try:
                async with asyncio.timeout(self._start_timeout):
                    first = await remux.read()
            except TimeoutError:
                raise HTTPException(504, "Zeitüberschreitung beim Start der Wiedergabe.") from None
            if self._closed or remux.task.cancelled():
                raise HTTPException(503, "Wiedergabe wird beendet.")
            if not first:
                raise remux.task.result() or _unsupported()
            return _StreamResponse(remux, first)
        except BaseException:
            await remux.stop()
            raise

    async def close(self) -> None:
        self._closed = True
        await asyncio.gather(*(remux.stop() for remux in self._active))
