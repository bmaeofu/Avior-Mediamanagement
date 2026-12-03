from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Channel:
    channel_id: str
    epg_id: str
    name: str


@dataclass(frozen=True)
class EpgEvent:
    channel_id: str
    epg_id: str
    event_id: str | None
    pdc: str | None
    start: datetime
    stop: datetime
    title: str
    subtitle: str
    description: str
    content_code: int | None
    technical_tags: tuple[str, ...]
    channel_name: str = ""


# A broadcast that is over cannot be recorded any more. One that is already on
# air must have a timer from an earlier cycle; without one, the plan reports the
# gap instead of starting a recording in the middle of the broadcast.
SKIP_AIRING_ENDED = "broadcast has already ended"
SKIP_TIMER_MISSING_ON_AIR = "no timer for a broadcast already on air"


@dataclass(frozen=True)
class Decision:
    event: EpgEvent
    movie_key: str | None
    action: str
    reason: str
    confidence: float | None = None
    origin: str = "rules"
    # The rule that decided may ask for a different audio handling than the
    # global default; None keeps the global setting.
    all_audio_tracks: bool | None = None


@dataclass(frozen=True)
class TimerRecord:
    timer_id: str
    guid: str | None
    channel_id: str
    event_id: str | None
    pdc: str | None
    start: datetime
    stop: datetime
    title: str
    source: str | None
    recording: bool


@dataclass(frozen=True)
class TimerOptions:
    pre_minutes: int
    post_minutes: int
    folder: str
    recording_format: int
    priority: int
    after_process: str | None
    # DVBMS records one audio track unless this is set. The operator keeps the
    # first track by default and asks for all tracks per rule.
    all_audio_tracks: bool = False
    # Let DVBMS follow the EPG running status and correct the times from the EPG.
    epg_timing: bool = True
