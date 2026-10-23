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
)
from .avior_filename import build_avior_output_name
from .rules import canonical_movie_key, episode_marker, event_info_line_and_year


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
    episode_patterns: Sequence[object] = (),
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
    # Grouped by (movie identity, recorded episode name). The movie identity
    # stays the title so the Include list, exclusions and the registry keep
    # working; the episode is what the file name carries, and it is the unit the
    # per-movie cap has to count. Without it every episode of a series shared
    # one cap and only two of fifteen were scheduled.
    included: dict[tuple[str, str], list[EpgEvent]] = defaultdict(list)
    intents: list[TimerIntent] = []
    decisions: list[Decision] = list(events)

    for decision in events:
        event = decision.event
        if decision.action != "include":
            continue
        if event.start <= now:
            # A finished or running airing cannot be scheduled any more. It gets
            # an explicit skip so the overview explains it instead of reporting a
            # plan that never reached the event.
            intents.append(
                TimerIntent(
                    _event_key(event),
                    decision.movie_key or canonical_movie_key(event) or "",
                    "skip",
                    event,
                    None,
                    "airing started before this plan",
                )
            )
            continue
        movie_key = decision.movie_key or canonical_movie_key(event)
        if not movie_key:
            intents.append(TimerIntent("", "", "unresolved", event, None, "missing movie identity"))
            continue
        included[(movie_key, _episode_group_key(event, episode_patterns, name_excludes, subtitle_excludes))].append(event)

    for (movie_key, group_key), movie_events in included.items():
        base_key, event_year = _split_movie_key(movie_key)
        # A series carries the episode name in its Info line, and the year there
        # is the production year, not part of the episode identity. Comparing it
        # against the archive would reject correct matches, so series are
        # identified by name alone.
        if any(episode_marker(event.title, episode_patterns) for event in movie_events):
            event_year = None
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
        # Step 1: the name without a year. Avior-Go only appends "(YYYY)" once
        # another film already owns the bare name, so a recorded airing is looked
        # up by the bare name first.
        matches = _movies_by_name(library, base_key, full_name_keys)
        if event_year is not None:
            same_year = [movie for movie in matches if movie_year(movie) in (None, event_year)]
            if same_year:
                matches = same_year
            else:
                # Step 2: the bare name belongs to a film from another year, so
                # this airing would be written as "Name (YYYY)". Look for that.
                suffixed = _year_suffixed_keys(full_name_keys or {base_key}, event_year)
                matches = [
                    movie
                    for movie in _movies_by_name(library, base_key, suffixed)
                    if movie_year(movie) in (None, event_year)
                ]
        # The file name is the identity. The only refinement is the release year
        # of a film, and that comparison already happened while matching: a file
        # with a conflicting year never reaches `matches`. The Info line is not
        # examined separately - for a series it holds the episode name, which is
        # part of the name, and for a film the library already extracted country
        # and year from it.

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
        if triggering_keys is not None:
            # Only the airings that are actually better than the recording.
            better = [event for event in movie_events if _event_key(event) in triggering_keys]
            for event in movie_events:
                if _event_key(event) not in triggering_keys:
                    intents.append(
                        TimerIntent(
                            _event_key(event),
                            movie_key,
                            "skip",
                            event,
                            None,
                            "another airing of this movie is the better recording",
                        )
                    )
            movie_events = better
            if not movie_events:
                continue
        if existing is not None and accepted and not force_refresh:
            for event in movie_events:
                reason = "acceptable existing movie"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason))
            continue
        if existing is not None and not force_refresh:
            for event in movie_events:
                reason = "existing copy quality is unknown"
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
        if group_key:
            # A series episode owns its cap. Counting every timer of the series
            # would let one episode consume the slots of all others; timers of
            # other episodes belong to their own group, and a timer whose airing
            # left the EPG is removed by the cleanup pass instead.
            open_timers = list(matched_timers.values())
            obsolete_managed_ids = set()
        slots = max(0, policy.max_open_timers_per_movie - len(open_timers) + len(obsolete_managed_ids))
        selected = _select_spread(candidates, slots, channel_names)
        selected_keys = {_event_key(event) for event in selected}
        for event in selected:
            intents.append(TimerIntent(_event_key(event), movie_key, "add", event, None, refresh_reason or "new matching movie"))
        for event in candidates:
            if _event_key(event) not in selected_keys:
                reason = "max_open_timers_per_movie reached"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason))
        for event in movie_events:
            matched_timer = matched_timers.get(_event_key(event))
            if matched_timer is not None:
                reason = "timer already scheduled; refresh by current EPG identity"
                intents.append(TimerIntent(_event_key(event), movie_key, "keep", event, matched_timer.timer_id, reason))

    return DesiredTimerSet(tuple(intents), tuple(decisions))


def _episode_group_key(
    event: EpgEvent,
    patterns: Sequence[object],
    name_excludes: Sequence[str],
    subtitle_excludes: Sequence[str],
) -> str:
    """Episode identity inside one movie: the name the recording will carry.

    A title with an episode marker already identifies the episode. Otherwise the
    generated file name decides: it keeps the subtitle for a series
    ("Küchen der Welt - Elsass Baeckeoffe") and drops it for a film, whose Info
    line the exclusion lists remove. An empty key therefore means "the title is
    the whole identity".
    """
    if episode_marker(event.title, patterns) is not None:
        return ""
    info_line, _year = event_info_line_and_year(event)
    generated = build_avior_output_name(
        event.title,
        info_line or "",
        name_excludes=name_excludes,
        subtitle_excludes=subtitle_excludes,
    )
    generated_key = normalize_title(generated)
    return "" if not generated_key or generated_key == normalize_title(event.title) else generated_key


def _split_movie_key(value: str) -> tuple[str, int | None]:
    base, separator, year = value.rpartition(":")
    if separator and year.isdigit() and len(year) == 4:
        return base, int(year)
    return value, None


def _movies_by_name(
    library: LibraryIndex, title_key: str, keys: Iterable[str]
) -> list[MovieFile]:
    """Recordings stored under the given names, year aside."""
    found: dict[str, MovieFile] = {}
    for key in (title_key, *keys):
        if not key:
            continue
        for movie in library.by_name_key.get(key, ()):
            found[str(movie.path)] = movie
    return list(found.values())


def _year_suffixed_keys(keys: Iterable[str], event_year: int | None) -> set[str]:
    """The names Avior-Go writes once another film owns the bare name."""
    if event_year is None:
        return set()
    return {f"{key}{event_year}" for key in keys if key}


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
