from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


_DURATION_RE = re.compile(r"Timer Duration:\s*(\d{2}):(\d{2}):(\d{2})")
_RECORDED_LENGTH_RE = re.compile(r"Recorded/Length:\s*(-?\d+)m/(-?\d+)m")
_EVENT_RE = re.compile(r"^\s*EventID:\s*([^,\s]+)(?:,\s*PDC:\s*(\S+))?", re.MULTILINE)
_TIMER_NAME_RE = re.compile(r"^\s*Timer Name:\s*(.+?)\s*$", re.MULTILINE)
_TOTAL_SIZE_RE = re.compile(r"^\s*Total Size:.*?\(([\d,]+) Bytes\)\s*$", re.MULTILINE)
# The current format prints one line per stream ("PID 6110: H.264 Video, 16:9,
# 1280x720"); the older one prints "Video: 16:9 / 1280x720" without a PID. Both
# carry the resolution the config's pattern looks for.
_VIDEO_RE = re.compile(
    r"^.*(?:\bPID\s+\d+:.*\bVideo\b|\bVideo:).*$", re.MULTILINE
)
_AUDIO_RE = re.compile(r"^.*\bPID\s+\d+:.*\bAudio\b.*$", re.MULTILINE)

# The current recording format is identified by its header: named fields, each
# introduced by a word and a colon. One line is not enough - "Timer Name:" alone
# also appears in logs this project must not read - so the whole header counts.
# DVBMS writes it for both the avior-go and the Tvheadend backend.
LOG_FORMAT_MARKERS = (
    "Device:",
    "EventID:",
    "Timer Name:",
    "Timer Start:",
    "Timer Duration:",
)
# Kept for the callers that only look for the name line.
LOG_FORMAT_MARKER = "Timer Name:"
# The trailer of a finished recording. Everything after it belongs to avior-go's
# encoding run, which is why it cannot mark the end of the file - only the end of
# the recording section.
LOG_COMPLETE_MARKER = "Total Size:"
# Counted the way avior-dedup does: every "Errors: <n>" anywhere in the log.
_ERRORS_ANY_RE = re.compile(r"Errors:\s*(\d+)")
# Avior-Go appends its verdict to the log: "Module Results:" (the dupe report is
# one section of it) up to "Encoder Info:". That block repeats the term that
# decided the earlier comparison - "LogMatchModule: … include match (mode
# include): <term>" - so searching it finds every term on every processed file
# and refreshes it forever. The Encoder Info block stays searchable: its
# Parameters line names the encode that produced the file.
_MODULE_REPORT = re.compile(r"(?ms)^Module Results:.*?(?=^Encoder Info:|\Z)")
_ELAPSED_RE = re.compile(r"/\s*(\d+):(\d+):(\d+)")
# The old format states the broadcast window in its header: "20:15..21:45".
_BROADCAST_WINDOW = re.compile(r"\b(\d{1,2}):(\d{2})\s*\.\.\s*(\d{1,2}):(\d{2})\b")


def is_current_log_format(text: str) -> bool:
    """True when the log carries the full named header of the current format."""
    return all(marker in text for marker in LOG_FORMAT_MARKERS)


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


def _broadcast_seconds(text: str) -> int | None:
    """The length the old format states as a window: "20:15..21:45" -> 5400 s."""
    match = _BROADCAST_WINDOW.search(text)
    if match is None:
        return None
    start_hours, start_minutes, end_hours, end_minutes = (
        int(part) for part in match.groups()
    )
    start = start_hours * 60 + start_minutes
    end = end_hours * 60 + end_minutes
    minutes = end - start if end >= start else end + 24 * 60 - start
    return minutes * 60 if 0 < minutes <= 24 * 60 else None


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
    # Matches from Avior-Go's log_exclude list. Reported for the record; in the
    # module's "include" mode they cannot veto an include hit.
    exclude_hits: tuple[str, ...] = ()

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
    exclude_terms: Sequence[str] = (),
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
    # The module report is Avior-Go's verdict about the file, not the file's own
    # log: it repeats the matching term and must never decide the next refresh.
    folded = _MODULE_REPORT.sub("", text).casefold()
    # Both lists are searched in that region. The module runs in "include" mode,
    # so an include term wins over an exclude term; an exclude-only match keeps
    # the file and therefore produces no hit. The exclude list cannot veto here.
    include_hits = tuple(
        term for term in include_terms if term and term.casefold() in folded
    )
    exclude_hits = tuple(
        term for term in exclude_terms if term and term.casefold() in folded
    )
    return LogFacts(
        current_format=current,
        complete=complete,
        errors=count_log_errors(text),
        width=resolution[0] if resolution else None,
        height=resolution[1] if resolution else None,
        duration_seconds=_elapsed_seconds_max(text) or _broadcast_seconds(text),
        multichannel=multichannel,
        include_hits=include_hits,
        exclude_hits=exclude_hits,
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
# Audio layout classification
#
# One implementation for every format the logs carry. The rules are ordered by
# how explicit the evidence is: a named layout wins over a format default, and
# a format that states no layout is unknown rather than a guess.
#
# Ported from avior-dedup's is_multichannel_from_log and extended: MP2 and MPEG
# audio are DVB's two-channel formats, so a bare MP2 line states stereo without
# naming a layout. avior-dedup collapses that case to stereo by returning
# bool(None); here the distinction is explicit.
# ---------------------------------------------------------------------------

_SLASH_TIME_RE = re.compile(r"/\s*(\d+):(\d+):(\d+)")
_PLAIN_TIME_RE = re.compile(r"^\s*(\d+):(\d+):(\d+)\b")

# A line only counts when it names an audio format; channel and programme
# headers mention "AC3" without describing the recording.
_AUDIO_FORMAT = re.compile(r"\b(e-?ac3|ac3|aac|mp2|mp3|mpeg|dts|pcm)\b", re.IGNORECASE)
_EXPLICIT_SURROUND = re.compile(r"\b(?:[5-9]\.[01]|atmos)\b", re.IGNORECASE)
_EXPLICIT_STEREO = re.compile(r"\b(?:[12]\.[01]|stereo)\b", re.IGNORECASE)
_CHANNEL_PAIR = re.compile(
    r"\b(?:e-?ac3|ac3|aac|dts)(?:\s+audio)?\s+(\d)\s*/\s*(\d)\b",
    re.IGNORECASE,
)
# DVB defines these as two-channel formats. "MPEG Audio" is MP2 written out.
_ALWAYS_STEREO = frozenset({"mp2", "mp3", "mpeg"})


def _elapsed_seconds_from_line(line: str, plain_start_seconds: int | None) -> int | None:
    match = _SLASH_TIME_RE.search(line)
    if match:
        hours, minutes, seconds = (int(part) for part in match.groups())
        return hours * 3600 + minutes * 60 + seconds
    match = _PLAIN_TIME_RE.search(line)
    if match is None:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    current = hours * 3600 + minutes * 60 + seconds
    if plain_start_seconds is None:
        return current
    elapsed = current - plain_start_seconds
    return elapsed + 86400 if elapsed < 0 else elapsed


def recording_start_window(lines: Sequence[str], max_seconds: int = 25) -> list[str]:
    """Return the log lines within ``max_seconds`` after "Start"/"Start Recording"."""
    window: list[str] = []
    recording_started = False
    plain_start_seconds: int | None = None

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


def audio_state_from_line(line: str) -> bool | None:
    """Layout of one log line: True surround, False stereo, None not decidable.

    A named layout beats the format default, so "AC3 Audio 5.1" is surround even
    if another marker suggests stereo. A format that never carries a layout is
    decided by the format itself.
    """
    if "audio" not in line.casefold() and not _CHANNEL_PAIR.search(line):
        return None
    format_match = _AUDIO_FORMAT.search(line)
    if format_match is None:
        return None
    if _EXPLICIT_STEREO.search(line):
        return False
    if _EXPLICIT_SURROUND.search(line):
        return True
    pair = _CHANNEL_PAIR.search(line)
    if pair is not None:
        return int(pair.group(1)) + int(pair.group(2)) > 2
    return False if format_match.group(1).casefold() in _ALWAYS_STEREO else None


def multichannel_state(lines: Sequence[str], max_seconds: int = 25) -> bool | None:
    """The log's audio verdict: True surround, False stereo, None unknown.

    Unknown means no line in the log states a layout: a log without audio
    information must not be read as stereo. Detecting that through the
    classifier itself keeps every readable notation in scope, including the
    channel-pair form ("AC3 3/2") which never spells "audio".
    """
    last_in_window: bool | None = None
    for line in recording_start_window(lines, max_seconds=max_seconds):
        state = audio_state_from_line(line)
        if state is not None:
            last_in_window = state
    if last_in_window is not None:
        return last_in_window

    last_anywhere: bool | None = None
    for line in lines:
        state = audio_state_from_line(line)
        if state is not None:
            last_anywhere = state
    return last_anywhere


def is_multichannel_log(lines: Sequence[str], max_seconds: int = 25) -> bool:
    """The plain yes/no verdict used where an unknown must count as stereo."""
    return bool(multichannel_state(lines, max_seconds=max_seconds))
