from __future__ import annotations

import re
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
