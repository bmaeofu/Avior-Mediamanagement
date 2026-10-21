from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


_DURATION_RE = re.compile(r"Timer Duration:\s*(\d{2}):(\d{2}):(\d{2})")
_RECORDED_LENGTH_RE = re.compile(r"Recorded/Length:\s*(-?\d+)m/(-?\d+)m")
_ERRORS_RE = re.compile(r"^\s*Errors:\s*(\d+)\s*$", re.MULTILINE)
_EVENT_RE = re.compile(r"^\s*EventID:\s*([^,\s]+)(?:,\s*PDC:\s*(\S+))?", re.MULTILINE)
_TIMER_NAME_RE = re.compile(r"^\s*Timer Name:\s*(.+?)\s*$", re.MULTILINE)
_TOTAL_SIZE_RE = re.compile(r"^\s*Total Size:.*?\(([\d,]+) Bytes\)\s*$", re.MULTILINE)
_VIDEO_RE = re.compile(r"^.*\bPID\s+\d+:.*\bVideo\b.*$", re.MULTILINE)
_AUDIO_RE = re.compile(r"^.*\bPID\s+\d+:.*\bAudio\b.*$", re.MULTILINE)


@dataclass(frozen=True)
class RecordingMetadata:
    event_id: str | None
    pdc: str | None
    timer_name: str
    timer_duration_seconds: int | None
    recorded_duration_seconds: int | None
    errors: int
    total_size_bytes: int | None
    video_log_lines: tuple[str, ...]
    audio_log_lines: tuple[str, ...]


def _duration_seconds(match: re.Match[str] | None) -> int | None:
    if match is None:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def parse_current_log(text: str) -> RecordingMetadata | None:
    """Parse only the current DVBMS/avior-go recording log format.

    A complete current-format log without an explicit Errors line is treated as
    having zero recorded errors, matching the provided current-format sample.
    """
    required_markers = (
        "Naming Scheme:",
        "Device:",
        "Timer Name:",
        "Timer Start:",
        "Timer Duration:",
        "Start Recording",
        "Stop",
        "Average Data Rate:",
        "Total Size:",
        "avior-go info",
        "Recorded/Length:",
    )
    if any(marker not in text for marker in required_markers):
        return None

    timer_name_match = _TIMER_NAME_RE.search(text)
    timer_duration = _duration_seconds(_DURATION_RE.search(text))
    if timer_name_match is None or timer_duration is None:
        return None

    event_match = _EVENT_RE.search(text)
    recorded_match = _RECORDED_LENGTH_RE.search(text)
    recorded_minutes = int(recorded_match.group(1)) if recorded_match else -1
    total_size_match = _TOTAL_SIZE_RE.search(text)
    errors_match = _ERRORS_RE.search(text)

    return RecordingMetadata(
        event_id=event_match.group(1) if event_match else None,
        pdc=event_match.group(2) if event_match else None,
        timer_name=timer_name_match.group(1).strip(),
        timer_duration_seconds=timer_duration,
        recorded_duration_seconds=recorded_minutes * 60 if recorded_minutes >= 0 else None,
        errors=int(errors_match.group(1)) if errors_match else 0,
        total_size_bytes=int(total_size_match.group(1).replace(",", "")) if total_size_match else None,
        video_log_lines=tuple(match.group(0).strip() for match in _VIDEO_RE.finditer(text)),
        audio_log_lines=tuple(match.group(0).strip() for match in _AUDIO_RE.finditer(text)),
    )


def log_video_resolution(
    lines: Sequence[str], pattern: str
) -> tuple[int, int] | None:
    """Return the first width/height found in the recorded PID video lines."""
    for line in lines:
        match = re.search(pattern, line)
        if match is None:
            continue
        width, _, height = match.group(1).partition("x")
        try:
            return int(width), int(height)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Multichannel / stereo classification
#
# Ported from avior-dedup's scanner (is_multichannel_from_log). That
# implementation is proven in production, so the semantics are kept identical:
# only the recording start window decides, and the LAST AC3 audio state line
# within that window wins. The timer project must reach the same verdict as
# avior-dedup, otherwise a refresh recording is planned against a file that
# dedup then treats differently.
# ---------------------------------------------------------------------------

_SLASH_TIME_RE = re.compile(r"/\s*(\d+):(\d+):(\d+)")
_PLAIN_TIME_RE = re.compile(r"^\s*(\d+):(\d+):(\d+)\b")


def _elapsed_seconds_from_line(line: str, plain_start_seconds: int | None) -> int | None:
    match = _SLASH_TIME_RE.search(line)
    if match:
        hours, minutes, seconds = (int(part) for part in match.groups())
        return hours * 3600 + minutes * 60 + seconds

    match = _PLAIN_TIME_RE.search(line)
    if not match:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    current = hours * 3600 + minutes * 60 + seconds
    if plain_start_seconds is None:
        return current
    elapsed = current - plain_start_seconds
    if elapsed < 0:
        elapsed += 86400
    return elapsed


def recording_start_window(lines: Sequence[str], max_seconds: int = 25) -> list[str]:
    """Return the log lines within ``max_seconds`` after "Start"/"Start Recording"."""
    recording_started = False
    plain_start_seconds: int | None = None
    window: list[str] = []

    for line in lines:
        if not recording_started:
            if line.strip().endswith("Start") or "Start Recording" in line:
                recording_started = True
                match = _PLAIN_TIME_RE.search(line)
                if match:
                    hours, minutes, seconds = (int(part) for part in match.groups())
                    plain_start_seconds = hours * 3600 + minutes * 60 + seconds
            continue

        elapsed = _elapsed_seconds_from_line(line, plain_start_seconds)
        if elapsed is None:
            continue
        if elapsed > max_seconds:
            break
        window.append(line)

    return window


def ac3_audio_state(line: str) -> bool | None:
    """Classify one log line: True = multichannel, False = stereo, None = not audio state."""
    lower = line.lower()
    if "ac3" not in lower:
        return None
    if "audio" not in lower and not re.search(r"\bac3\s+\d\s*/\s*\d\b", lower):
        return None
    if "stereo" in lower:
        return False
    if re.search(r"\b([5-9])\.[01]\b", lower):
        return True
    match = re.search(r"\bac3(?:\s+audio)?\s+(\d)\s*/\s*(\d)\b", lower)
    if match:
        return int(match.group(1)) + int(match.group(2)) > 2
    if re.search(r"\b([12])\.[01]\b", lower):
        return False
    return None


def is_multichannel_log(lines: Sequence[str], max_seconds: int = 25) -> bool:
    """Decide multichannel vs stereo from the recording start window.

    The last AC3 audio-state line inside the window is authoritative. When the
    log carries no Start/Stop markers, the whole log is scanned instead.
    """
    last_state: bool | None = None
    for line in recording_start_window(lines, max_seconds=max_seconds):
        state = ac3_audio_state(line)
        if state is not None:
            last_state = state

    if last_state is None:
        for line in lines:
            state = ac3_audio_state(line)
            if state is not None:
                last_state = state

    return bool(last_state)
