from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


_DURATION_RE = re.compile(r"Timer Duration:\s*(\d{2}):(\d{2}):(\d{2})")
_RECORDED_LENGTH_RE = re.compile(r"Recorded/Length:\s*(-?\d+)m/(-?\d+)m")
_EVENT_RE = re.compile(r"^\s*EventID:\s*([^,\s]+)(?:,\s*PDC:\s*(\S+))?", re.MULTILINE)
_TIMER_NAME_RE = re.compile(r"^\s*Timer Name:\s*(.+?)\s*$", re.MULTILINE)
_TOTAL_SIZE_RE = re.compile(r"^\s*Total Size:.*?\(([\d,]+) Bytes\)\s*$", re.MULTILINE)
_VIDEO_RE = re.compile(r"^.*\bPID\s+\d+:.*\bVideo\b.*$", re.MULTILINE)
_AUDIO_RE = re.compile(r"^.*\bPID\s+\d+:.*\bAudio\b.*$", re.MULTILINE)

# The current recording format is identified by this header line. It is written
# by DVBMS for both the avior-go and the Tvheadend backend, so one marker covers
# every log this project has to read.
LOG_FORMAT_MARKER = "Timer Name:"
# A log without this trailer was written while the recording was still running,
# or the process died; either way its contents are not final.
LOG_COMPLETE_MARKER = "Total Size:"
# Counted the way avior-dedup does: every "Errors: <n>" anywhere in the log.
_ERRORS_ANY_RE = re.compile(r"Errors:\s*(\d+)")
_ELAPSED_RE = re.compile(r"/\s*(\d+):(\d+):(\d+)")


def is_current_log_format(text: str) -> bool:
    return LOG_FORMAT_MARKER in text


def is_complete_log(text: str) -> bool:
    return LOG_COMPLETE_MARKER in text


def count_log_errors(text: str) -> int:
    """Sum of every "Errors: <n>" occurrence, as avior-dedup counts them."""
    total = 0
    for match in _ERRORS_ANY_RE.finditer(text):
        try:
            total += int(match.group(1))
        except ValueError:
            continue
    return total


def _elapsed_seconds_max(text: str) -> int | None:
    """Longest elapsed stamp in the log, used when Recorded/Length is absent."""
    longest: int | None = None
    for match in _ELAPSED_RE.finditer(text):
        hours, minutes, seconds = (int(part) for part in match.groups())
        value = hours * 3600 + minutes * 60 + seconds
        if longest is None or value > longest:
            longest = value
    return longest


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
    if not is_current_log_format(text) or not is_complete_log(text):
        return None

    timer_name_match = _TIMER_NAME_RE.search(text)
    timer_duration = _duration_seconds(_DURATION_RE.search(text))
    if timer_name_match is None or timer_duration is None:
        return None

    event_match = _EVENT_RE.search(text)
    recorded_match = _RECORDED_LENGTH_RE.search(text)
    recorded_minutes = int(recorded_match.group(1)) if recorded_match else -1
    total_size_match = _TOTAL_SIZE_RE.search(text)

    return RecordingMetadata(
        event_id=event_match.group(1) if event_match else None,
        pdc=event_match.group(2) if event_match else None,
        timer_name=timer_name_match.group(1).strip(),
        timer_duration_seconds=timer_duration,
        recorded_duration_seconds=(
            recorded_minutes * 60 if recorded_minutes >= 0 else _elapsed_seconds_max(text)
        ),
        errors=count_log_errors(text),
        total_size_bytes=int(total_size_match.group(1).replace(",", "")) if total_size_match else None,
        video_log_lines=tuple(match.group(0).strip() for match in _VIDEO_RE.finditer(text)),
        audio_log_lines=tuple(match.group(0).strip() for match in _AUDIO_RE.finditer(text)),
    )


@dataclass(frozen=True)
class LogFacts:
    """Everything the planner needs from one recording log."""

    current_format: bool
    complete: bool
    errors: int
    width: int | None
    height: int | None
    duration_seconds: int | None
    multichannel: bool | None
    include_hits: tuple[str, ...]

    @property
    def usable(self) -> bool:
        """Only the header line decides the format, as the operator specified.

        ``complete`` is reported for diagnostics but does not itself force a
        refresh; whether a running or truncated log should do so is a separate
        decision that has not been made.
        """
        return self.current_format


def parse_log_facts(
    text: str,
    *,
    resolution_pattern: str,
    audio_window_seconds: int = 25,
    include_terms: Sequence[str] = (),
) -> LogFacts:
    """Read the facts a refresh decision needs from one log."""
    current = is_current_log_format(text)
    complete = is_complete_log(text)
    lines = text.splitlines()

    resolution = log_video_resolution(
        tuple(match.group(0).strip() for match in _VIDEO_RE.finditer(text)),
        resolution_pattern,
    )
    multichannel = multichannel_state(lines, max_seconds=audio_window_seconds)
    folded = text.casefold()
    hits = tuple(
        term for term in include_terms if term and term.casefold() in folded
    )
    return LogFacts(
        current_format=current,
        complete=complete,
        errors=count_log_errors(text),
        width=resolution[0] if resolution else None,
        height=resolution[1] if resolution else None,
        duration_seconds=_elapsed_seconds_max(text),
        multichannel=multichannel,
        include_hits=hits,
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


def multichannel_state(lines: Sequence[str], max_seconds: int = 25) -> bool | None:
    """The log's audio verdict: True multichannel, False stereo, None unknown.

    A log can carry an audio line without any AC3 state (AAC or MP2 only). That
    is unknown, not stereo, and must not justify a refresh.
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
    return last_state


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
