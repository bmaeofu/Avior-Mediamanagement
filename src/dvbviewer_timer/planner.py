from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable, Mapping, Sequence

from .config import LogQualityConfig, QualityConfig, TimerConfig
from .domain import Decision, EpgEvent, TimerRecord
from .log_metadata import LogFacts
from .library import (
    LibraryIndex,
    MovieFile,
    log_facts,
    movie_year,
    name_keys,
    normalize_title,
    series_episode_title_only,
    with_sidecar_identity,
)
from .avior_filename import build_avior_output_name
from .rules import canonical_movie_key, event_info_line_and_year


@dataclass(frozen=True)
class TimerIntent:
    event_key: str
    movie_key: str
    action: str  # add, keep, skip, unresolved
    event: EpgEvent | None
    timer_id: str | None
    reason: str


@dataclass(frozen=True)
class DesiredTimerSet:
    intents: tuple[TimerIntent, ...]
    decisions: tuple[Decision, ...]


def plan_movie_timers(
    events: Sequence[Decision],
    library: LibraryIndex,
    timers: Sequence[TimerRecord],
    channels: Sequence[object],
    policy: TimerConfig,
    quality: QualityConfig,
    now: datetime,
    managed_timer_ids: set[str] | frozenset[str] = frozenset(),
    *,
    name_excludes: Sequence[str] = (),
    subtitle_excludes: Sequence[str] = (),
    log_quality: LogQualityConfig | None = None,
    log_include: Sequence[str] = (),
    channel_resolutions: Mapping[str, int | None] | None = None,
    log_reader: Callable[[MovieFile], LogFacts | None] | None = None,
) -> DesiredTimerSet:
    """Plan a capped, date-spread set of future timers for included movie events."""
    channel_names = {
        getattr(channel, "channel_id"): getattr(channel, "name", "")
        for channel in channels
    }
    quality_config = log_quality or LogQualityConfig()
    channel_resolutions = channel_resolutions or {}
    if log_reader is None:
        include_terms = tuple(log_include)

        def log_reader(movie: MovieFile) -> LogFacts | None:
            return log_facts(
                movie,
                resolution_pattern=quality_config.resolution_pattern,
                audio_window_seconds=quality_config.audio_start_window_seconds,
                include_terms=include_terms,
            )
    included: dict[str, list[EpgEvent]] = defaultdict(list)
    intents: list[TimerIntent] = []
    decisions: list[Decision] = list(events)

    for decision in events:
        event = decision.event
        if decision.action != "include":
            continue
        if event.start <= now:
            continue
        movie_key = decision.movie_key or canonical_movie_key(event)
        if not movie_key:
            intents.append(TimerIntent("", "", "unresolved", event, None, "missing movie identity"))
            continue
        included[movie_key].append(event)

    for movie_key, movie_events in included.items():
        base_key, event_year = _split_movie_key(movie_key)
        full_name_keys: set[str] = set()
        for event in movie_events:
            info_line, _year = event_info_line_and_year(event)
            if event.title:
                output_name = build_avior_output_name(
                    event.title,
                    info_line or "",
                    name_excludes=name_excludes,
                    subtitle_excludes=subtitle_excludes,
                )
                if output_name:
                    # Avior-Go produced the file name with the same rules, so the
                    # generated name is compared as-is.
                    full_name_keys.update(name_keys(output_name))
                    # A series recorded when the EPG supplied an episode title
                    # but no episode marker sits on disk without the marker.
                    # Names without a marker are never reduced.
                    episode_only = series_episode_title_only(output_name)
                    if episode_only:
                        full_name_keys.update(name_keys(episode_only))
        matches, ambiguity = _matching_movie_copies(
            library, base_key, event_year, full_name_keys
        )
        # Year collision, as avior-go resolves it: when the exact name exists but
        # its release year differs from the airing, avior-go renames the new
        # recording to "Name (YYYY)" and compares again.
        if not matches and full_name_keys:
            year_keys = _year_suffixed_keys(library, full_name_keys, event_year)
            if year_keys:
                matches, ambiguity = _matching_movie_copies(
                    library, base_key, event_year, year_keys
                )
        if ambiguity:
            for event in movie_events:
                intents.append(
                    TimerIntent(
                        _event_key(event), movie_key, "unresolved", event, None,
                        f"ambiguous library identity: {ambiguity}",
                    )
                )
            continue
        # The scan is name-only; the identity gate needs the sidecar fields.
        matches = [with_sidecar_identity(movie) for movie in matches]
        identity_evidence: str | None = None
        if matches:
            identity_confirmed: list[EpgEvent] = []
            identity_note: str | None = None
            for event in movie_events:
                identity_reason = _movie_identity_mismatch(event, matches, event_year, quality)
                if identity_reason:
                    identity_note = identity_note or identity_reason
                else:
                    identity_confirmed.append(event)
            if identity_confirmed:
                movie_events = identity_confirmed
                identity_evidence = "identity confirmed by title, Info line, release year, and runtime"
            else:
                # A file shares the name but nothing ties it to this airing, so
                # the recording is not proven to exist. Plan it as new instead of
                # dropping it: a duplicate is recoverable, a missing recording is
                # not.
                matches = []
                identity_evidence = (
                    "library name matches but identity is unconfirmed "
                    f"({identity_note}); recorded as new"
                )

        (
            force_refresh,
            accepted,
            refresh_reason,
            existing,
            triggering_keys,
        ) = _existing_copies_status(
            matches,
            movie_events,
            channel_resolutions,
            log_reader,
        )
        if identity_evidence and refresh_reason:
            refresh_reason = f"{identity_evidence}; {refresh_reason}"
        if triggering_keys is not None:
            # Only the airings that are actually better than the recording.
            movie_events = [
                event for event in movie_events if _event_key(event) in triggering_keys
            ]
            if not movie_events:
                continue
        if existing is not None and accepted and not force_refresh:
            for event in movie_events:
                reason = f"{identity_evidence}; acceptable existing movie" if identity_evidence else "acceptable existing movie"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason))
            continue
        if existing is not None and not force_refresh:
            for event in movie_events:
                reason = f"{identity_evidence}; existing copy quality is unknown" if identity_evidence else "existing copy quality is unknown"
                intents.append(TimerIntent(_event_key(event), movie_key, "unresolved", event, None, reason))
            continue

        open_timers = [
            timer for timer in timers
            if (timer.recording or timer.start > now)
            and _timer_matches_movie(timer, base_key)
        ]
        matched_timers: dict[str, TimerRecord] = {}
        for event in movie_events:
            key = _event_key(event)
            match = next(
                (
                    timer for timer in open_timers
                    if _timer_event_key(timer) == key or _same_event_signature(timer, event)
                ),
                None,
            )
            if match is not None:
                matched_timers[key] = match
        candidates = [event for event in movie_events if _event_key(event) not in matched_timers]
        matched_timer_ids = {timer.timer_id for timer in matched_timers.values()}
        obsolete_managed_ids = {
            timer.timer_id for timer in open_timers
            if timer.timer_id in managed_timer_ids
            and timer.timer_id not in matched_timer_ids
            and not timer.recording
        }
        slots = max(0, policy.max_open_timers_per_movie - len(open_timers) + len(obsolete_managed_ids))
        selected = _select_spread(candidates, slots, channel_names)
        selected_keys = {_event_key(event) for event in selected}
        for event in selected:
            intents.append(TimerIntent(_event_key(event), movie_key, "add", event, None, refresh_reason or "new matching movie"))
        for event in candidates:
            if _event_key(event) not in selected_keys:
                reason = f"{identity_evidence}; max_open_timers_per_movie reached" if identity_evidence else "max_open_timers_per_movie reached"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason))
        for event in movie_events:
            matched_timer = matched_timers.get(_event_key(event))
            if matched_timer is not None:
                reason = f"{identity_evidence}; timer already scheduled; refresh by current EPG identity" if identity_evidence else "timer already scheduled; refresh by current EPG identity"
                intents.append(TimerIntent(_event_key(event), movie_key, "keep", event, matched_timer.timer_id, reason))

    return DesiredTimerSet(tuple(intents), tuple(decisions))


def _split_movie_key(value: str) -> tuple[str, int | None]:
    base, separator, year = value.rpartition(":")
    if separator and year.isdigit() and len(year) == 4:
        return base, int(year)
    return value, None


def _movie_matches(
    movie: MovieFile,
    title_key: str,
    year: int | None,
    full_name_keys: set[str],
) -> bool:
    names = {normalize_title(movie.canonical_key), *(normalize_title(alias) for alias in movie.aliases)}
    if title_key not in names and not names.intersection(full_name_keys):
        return False
    if year is None:
        return True
    # The release year comes from the file name suffix first, then the .txt
    # metadata, matching how avior-go resolves it for its collision check.
    existing_year = movie_year(movie)
    return existing_year is None or year == existing_year


def _year_suffixed_keys(
    library: LibraryIndex, name_keys_: Iterable[str], event_year: int | None
) -> set[str]:
    """Keys for "Name (YYYY)" when the bare name exists with a different year.

    Mirrors avior-go: the existing recording's release year comes from its file
    name suffix first, otherwise from its .txt metadata. Only a known, different
    year is a collision; an unknown year leaves the generated name untouched.
    """
    if event_year is None:
        return set()
    suffixed: set[str] = set()
    for key in name_keys_:
        existing = library.by_name_key.get(key, ())
        if not existing:
            continue
        for movie in existing:
            existing_year = movie_year(movie)
            if existing_year is not None and existing_year != event_year:
                suffixed.add(f"{key}{event_year}")
                break
    return suffixed


def _matching_movie_copies(
    library: LibraryIndex,
    title_key: str,
    year: int | None,
    full_name_keys: set[str],
) -> tuple[list[MovieFile], str | None]:
    # Look the candidate names up in the prebuilt index instead of testing every
    # recording in the library against every EPG title.
    candidates: dict[str, MovieFile] = {}
    for key in (title_key, *full_name_keys):
        if not key:
            continue
        for movie in library.by_name_key.get(key, ()):
            candidates[str(movie.path)] = movie
    movies = tuple(candidates.values())
    matches = [movie for movie in movies if _movie_matches(movie, title_key, year, full_name_keys)]
    if year is not None:
        matches = [movie for movie in matches if movie.year is None or movie.year == year]
        return matches, None
    known_years = {movie.year for movie in matches if movie.year is not None}
    return (matches, "multiple release years share this title") if len(known_years) > 1 else (matches, None)


def _movie_identity_mismatch(
    event: EpgEvent,
    movies: Sequence[MovieFile],
    event_year: int | None,
    quality: QualityConfig,
) -> str | None:
    info_line, parsed_year = event_info_line_and_year(event)
    info_key = normalize_title(info_line or "")
    if not info_key:
        return "EPG Info line is missing"
    if event_year is None or parsed_year is None:
        return "EPG Info line has no release year"
    if parsed_year != event_year:
        return "EPG release year conflicts with the selected movie identity"
    event_duration = (event.stop - event.start).total_seconds() / 60
    if event_duration <= 0:
        return "EPG runtime is invalid"

    for movie in movies:
        if movie.year is None:
            return "library release year is unknown"
        if movie.year != event_year:
            return "release year differs"
        if not movie.info_line:
            return "library Info line is missing"
        if normalize_title(movie.info_line) != info_key:
            return "Info line differs"
        if movie.txt_duration_minutes is None or movie.txt_duration_minutes <= 0:
            return "library runtime is unknown"
        difference = abs(movie.txt_duration_minutes - event_duration) / event_duration * 100
        if difference > quality.duration_tolerance_percent:
            return f"runtime differs by {difference:.1f}%"
    return None


def _best_movie(movies: Sequence[MovieFile]) -> MovieFile | None:
    if not movies:
        return None
    return max(
        movies,
        key=lambda movie: (
            1 if movie.log_status == "current" and movie.metadata is not None else 0,
            movie.width * movie.height if movie.width and movie.height else 0,
            max(movie.audio_channels, default=0),
            movie.duration_seconds or 0,
        ),
    )


def _epg_promises_surround(event: EpgEvent) -> bool:
    """The EPG advertises 5.0 or 5.1 audio for this airing."""
    channels = _expected_audio_channels(event.technical_tags)
    return channels is not None and channels >= 5


def _channel_is_1080(channel_id: str, resolutions: Mapping[str, int | None]) -> bool:
    return resolutions.get(channel_id) in {1080, 1088}


def _existing_copy_status(
    movie: MovieFile,
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    read_log: Callable[[MovieFile], LogFacts | None],
) -> tuple[bool, bool, str, frozenset[str] | None]:
    """Decide whether one existing recording makes a refresh recording necessary.

    The last two rules are per airing: only an airing that is actually better
    than the recording justifies a new timer. They return the keys of those
    airings so the caller never schedules a worse one.
    """
    facts = read_log(movie)
    if facts is None:
        return True, False, "existing movie has no recording log", None
    if not facts.usable:
        return True, False, "existing movie has an outdated log", None
    if facts.errors > 0:
        return True, False, f"existing movie log reports {facts.errors} error(s)", None
    if facts.include_hits:
        return True, False, f"existing movie log contains {facts.include_hits[0]!r}", None

    triggering: list[str] = []
    resolution_reason: str | None = None
    audio_reason: str | None = None
    for event in events:
        if (
            _channel_is_1080(event.channel_id, channel_resolutions)
            and facts.width == 1280
            and facts.height == 720
        ):
            triggering.append(_event_key(event))
            resolution_reason = "existing movie is 1280x720 while the channel is 1080"
        if _epg_promises_surround(event) and facts.multichannel is False:
            triggering.append(_event_key(event))
            audio_reason = "existing movie is stereo while the EPG offers 5.1"
    if triggering:
        detail = "; ".join(reason for reason in (resolution_reason, audio_reason) if reason)
        return True, False, detail, frozenset(triggering)
    return False, True, "existing movie passes configured quality policy", None


def _existing_copies_status(
    movies: Sequence[MovieFile],
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    read_log: Callable[[MovieFile], LogFacts | None],
) -> tuple[bool, bool, str, MovieFile | None, frozenset[str] | None]:
    if not movies:
        return False, False, "new matching movie", None, None
    checks = [
        (movie, *_existing_copy_status(movie, events, channel_resolutions, read_log))
        for movie in movies
    ]
    error_match = next((entry for entry in checks if entry[3] and "error" in entry[3]), None)
    forced = error_match or next((entry for entry in checks if entry[1]), None)
    if forced is not None:
        return True, False, forced[3], _best_movie(movies), forced[4]
    acceptable = [movie for movie, _force, accepted, _reason, _keys in checks if accepted]
    if acceptable:
        return False, True, "acceptable existing movie copy", _best_movie(acceptable), None
    return False, False, "existing movie quality is unknown", _best_movie(movies), None


def _expected_resolution(channel_name: str, tags: Sequence[str]) -> tuple[int, int] | None:
    combined = f"{channel_name} {' '.join(tags)}".casefold()
    dimensions = re.search(r"(\d{3,4})\s*x\s*(\d{3,4})", combined)
    if dimensions:
        return int(dimensions.group(1)), int(dimensions.group(2))
    if "uhd" in combined or "4k" in combined:
        return 3840, 2160
    if "1080" in combined or "full hd" in combined:
        return 1920, 1080
    if "hd" in combined:
        return 1280, 720
    return None


def _expected_audio_channels(tags: Sequence[str]) -> int | None:
    combined = " ".join(tags).casefold()
    match = re.search(r"\[(\d+)\.(\d+)\]", combined)
    if match:
        return int(match.group(1)) + int(match.group(2))
    if "stereo" in combined:
        return 2
    return None


def _select_spread(events: Sequence[EpgEvent], limit: int, channel_names: dict[str, str]) -> list[EpgEvent]:
    if limit <= 0:
        return []
    ranked = sorted(events, key=lambda event: (-_quality_rank(event, channel_names), event.start, event.channel_id))
    by_day: dict[object, list[EpgEvent]] = defaultdict(list)
    for event in ranked:
        by_day[event.start.date()].append(event)
    first_per_day = [values[0] for values in by_day.values()]
    first_per_day.sort(key=lambda event: (-_quality_rank(event, channel_names), event.start, event.channel_id))
    selected = first_per_day[:limit]
    if len(selected) < limit:
        selected_keys = {_event_key(event) for event in selected}
        selected.extend(
            event for event in ranked
            if _event_key(event) not in selected_keys and len(selected) < limit
        )
    return selected


def _quality_rank(event: EpgEvent, channel_names: dict[str, str]) -> int:
    channel_name = channel_names.get(event.channel_id, event.channel_name).casefold()
    resolution = _expected_resolution(channel_name, event.technical_tags)
    pixels = resolution[0] * resolution[1] if resolution else 0
    channels = _expected_audio_channels(event.technical_tags) or 0
    return pixels + channels * 100_000


def _event_key(event: EpgEvent) -> str:
    if event.event_id or event.pdc:
        return f"{event.channel_id}|{event.event_id or ''}|{event.pdc or ''}"
    return f"{event.channel_id}|{normalize_title(event.title)}|{event.start.isoformat()}"


def _timer_event_key(timer: TimerRecord) -> str:
    if timer.event_id or timer.pdc:
        return f"{timer.channel_id}|{timer.event_id or ''}|{timer.pdc or ''}"
    return f"{timer.channel_id}|{normalize_title(timer.title)}|{timer.start.isoformat()}"


def _same_event_signature(timer: TimerRecord, event: EpgEvent) -> bool:
    if timer.channel_id != event.channel_id:
        return False
    if normalize_title(timer.title) not in {normalize_title(event.title), normalize_title(event.title + " " + event.subtitle)}:
        if not normalize_title(event.title).startswith(normalize_title(timer.title)):
            return False
    return timer.start.date() == event.start.date() and abs((timer.start - event.start).total_seconds()) <= 3 * 60 * 60


def _timer_matches_movie(timer: TimerRecord, movie_key: str) -> bool:
    title_key, _year = _split_movie_key(movie_key)
    timer_key = normalize_title(timer.title)
    return bool(title_key and (timer_key == title_key or timer_key.startswith(title_key)))
