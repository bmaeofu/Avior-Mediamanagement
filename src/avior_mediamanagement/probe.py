"""What the media file itself says: picture size and audio channels.

The comparison between a pool recording and a library copy asks about quality,
and quality is a property of the file. Sidecars may be stale, missing or written
for a different file, so nothing here reads a log: ffprobe opens the recording
and answers. A file ffprobe cannot read provides no facts and is not a usable copy.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MediaFacts:
    """The two numbers that decide which copy is the better one."""

    width: int | None = None
    height: int | None = None
    audio_channels: int = 0
    duration_seconds: float | None = None

    @property
    def pixels(self) -> int:
        return (self.width or 0) * (self.height or 0)


def audio_layout(channels: int) -> str | None:
    """The display layout for a probed channel count."""
    if channels <= 0:
        return None
    if channels == 1:
        return "1.0"
    if channels == 2:
        return "2.0"
    return "5.1"


def probe_media(path: Path, *, timeout: float = 30.0) -> MediaFacts | None:
    """Ask ffprobe about one file; `None` when it cannot be read."""
    try:
        if path.stat().st_size == 0:
            return None
    except OSError:
        return None
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                str(path),
            ],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return None
    width = height = None
    channels = 0
    duration: float | None = None
    for stream in payload.get("streams") or ():
        if not isinstance(stream, dict):
            continue
        if stream.get("codec_type") == "video" and width is None:
            width = _int(stream.get("width"))
            height = _int(stream.get("height"))
        elif stream.get("codec_type") == "audio":
            channels = max(channels, _int(stream.get("channels")) or 0)
    duration = _float((payload.get("format") or {}).get("duration"))
    return MediaFacts(
        width=width,
        height=height,
        audio_channels=channels,
        duration_seconds=duration,
    )


def _int(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _float(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


class ProbeCache:
    """One probe per file version: the scan asks about the same copy repeatedly."""

    def __init__(self, probe=probe_media) -> None:
        self._probe = probe
        self._known: dict[tuple[str, float], MediaFacts | None] = {}

    def __call__(self, path: Path) -> MediaFacts | None:
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return None
        key = (str(path), stamp)
        if key not in self._known:
            self._known[key] = self._probe(path)
        return self._known[key]
