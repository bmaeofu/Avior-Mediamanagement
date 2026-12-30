from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Iterable, Mapping, Sequence

from movie_metadata.avior_naming import QUALITY_TIER_PATTERN
from .config import LogQualityConfig, QualityConfig, TimerConfig
from .domain import (
    SKIP_AIRING_ENDED,
    SKIP_TIMER_MISSING_ON_AIR,
    Decision,
    EpgEvent,
    TimerRecord,
)
from .log_metadata import LogFacts
from .library import (
    LibraryIndex,
    MovieFile,
    duplicate_key,
    log_facts,
    movie_year,
    name_keys,
    normalize_title,
    series_episode_title_only,
)
from .avior import DuplicatePolicy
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
    # What the deciding rule asked for; None keeps the global timer setting.
    all_audio_tracks: bool | None = None
    # The recording the plan compared this airing against; the GUI opens its
    # text files from the row, so the operator can read the copy it replaces.
    copy_path: str | None = None


@dataclass(frozen=True)
class DesiredTimerSet:
    intents: tuple[TimerIntent, ...]
    decisions: tuple[Decision, ...]


# Same threshold the overview uses to tell a series from a one-off film: a title
# that airs on three distinct days inside one EPG window is not a film.
RECURRENCE_DAYS = 3


# Two airings that start this close together are the same broadcast on two
# channels, not two programmes. Fifteen minutes covers a station that starts its
# sister channel a few minutes later; a series that airs back to back on one
# channel starts one slot apart, which is why the window stays small.
SAME_BROADCAST_MINUTES = 15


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
    log_exclude: Sequence[str] = (),
    channel_resolutions: Mapping[str, int | None] | None = None,
    log_reader: Callable[[MovieFile], LogFacts | None] | None = None,
    duplicate_policy: DuplicatePolicy | None = None,
    refresh_known_recordings: bool = False,
    quality_tier_pattern: str | None = None,
) -> DesiredTimerSet:
    """Plan a capped, date-spread set of future timers for included movie events.

    With ``refresh_known_recordings`` an airing no rule included still enters
    the comparison when the library already has the film: the same quality comparison decides,
    so a copy that fails the policy is replaced and an acceptable one is left
    alone.
    """
    channel_names = {
        getattr(channel, "channel_id"): getattr(channel, "name", "")
        for channel in channels
    }
    quality_config = log_quality or LogQualityConfig()
    channel_resolutions = channel_resolutions or {}
    quality_tiers = quality_tier_index(library.movies, quality_tier_pattern)
    if duplicate_policy is not None and duplicate_policy.strip_patterns:
        # One pass over the library, so the Avior comparison key is not rebuilt
        # for every airing.
        library = replace(
            library,
            by_duplicate_key=_duplicate_index(library.movies, duplicate_policy.strip_patterns),
        )
    if log_reader is None:
        include_terms = tuple(log_include)
        exclude_terms = tuple(log_exclude)

        def log_reader(movie: MovieFile) -> LogFacts | None:
            return log_facts(
                movie,
                resolution_pattern=quality_config.resolution_pattern,
                audio_window_seconds=quality_config.audio_start_window_seconds,
                include_terms=include_terms,
                exclude_terms=exclude_terms,
            )
    # Grouped by (movie identity, recorded episode name). The movie identity
    # stays the title so the Include list, exclusions and the registry keep
    # working; the episode is what the file name includes, and it is the unit the
    # per-movie cap has to count. Without it every episode of a series shared
    # one cap and only two of fifteen were scheduled.
    included: dict[tuple[str, str], list[EpgEvent]] = defaultdict(list)
    # Airings that joined without a rule. They may replace a failing copy but
    # must never become a recording of their own.
    relaxed_keys: set[str] = set()
    # A film airs a few times in three weeks; a magazine airs daily. Without this
    # guard "heute" and "ZDF-Morgenmagazin" would be refreshed every evening,
    # because the library has them too.
    recurring: set[str] = set()
    if refresh_known_recordings:
        days: dict[str, set[object]] = defaultdict(set)
        for decision in events:
            key = decision.movie_key or canonical_movie_key(decision.event)
            if key:
                days[key].add(decision.event.start.date())
        recurring = {key for key, seen in days.items() if len(seen) >= RECURRENCE_DAYS}
    intents: list[TimerIntent] = []
    decisions: list[Decision] = list(events)

    for decision in events:
        event = decision.event
        movie_key = decision.movie_key or canonical_movie_key(event)
        # An airing no rule mentions still enters the comparison when the library
        # already has the film: the existing copy decides.
        relaxed = (
            refresh_known_recordings
            and decision.action == "unresolved"
            and bool(movie_key)
            and movie_key not in recurring
        )
        if decision.action != "include" and not relaxed:
            continue
        if event.start <= now and event.stop <= now:
            # A finished airing has nothing left to catch. It gets an explicit
            # skip so the overview explains why it was not planned.
            if not relaxed:
                intents.append(
                    TimerIntent(
                        _event_key(event),
                        movie_key or "",
                        "skip",
                        event,
                        None,
                        SKIP_AIRING_ENDED,
                    )
                )
            continue
        if event.start <= now:
            # The cycles plan ahead of the broadcast, so every airing that is on
            # air now was planned by an earlier cycle (at most 24 hours ago) and
            # its timer is recording. A missing timer is an anomaly: an earlier
            # cycle failed or the timer was lost. It is reported, never repaired
            # with a recording that starts mid-broadcast.
            match = next((timer for timer in timers if _timer_event_key(timer) == _event_key(event)), None)
            if match is None:
                match = next((
                    timer for timer in timers
                    if (timer.recording or timer.start <= now < timer.stop)
                    and _same_event_signature(timer, event)
                ), None)
            if match is not None:
                intents.append(
                    TimerIntent(
                        _event_key(event),
                        movie_key or "",
                        "keep",
                        event,
                        match.timer_id,
                        "timer already planned; the broadcast is on air",
                    )
                )
            elif not relaxed:
                intents.append(
                    TimerIntent(
                        _event_key(event),
                        movie_key or "",
                        "skip",
                        event,
                        None,
                        SKIP_TIMER_MISSING_ON_AIR,
                    )
                )
            continue
        if not movie_key:
            intents.append(TimerIntent("", "", "unresolved", event, None, "missing movie identity"))
            continue
        if relaxed:
            relaxed_keys.add(_event_key(event))
        included[(movie_key, _episode_group_key(event, episode_patterns, name_excludes, subtitle_excludes))].append(event)

    # Reserve exact EPG identities across episode groups before allowing the
    # three-hour title fallback. One timer cannot cover a whole series block.
    on_air = {intent.timer_id for intent in intents if intent.timer_id}
    by_day: dict[tuple[str, object], list[EpgEvent]] = defaultdict(list)
    future_keys: set[str] = set()
    for airings in included.values():
        for airing in airings:
            future_keys.add(_event_key(airing))
            by_day[airing.channel_id, airing.start.date()].append(airing)
    matches_by_key: dict[str, list[TimerRecord]] = defaultdict(list)
    for timer in timers:
        if timer.timer_id in on_air or not (timer.recording or timer.start > now):
            continue
        key = _timer_event_key(timer)
        if key in future_keys:
            matches_by_key[key].append(timer)
            continue
        nearest: list[str] = []
        distance = None
        for airing in by_day.get((timer.channel_id, timer.start.date()), ()):
            if not _same_event_signature(timer, airing):
                continue
            delta = abs(timer.start - airing.start)
            if distance is None or delta < distance:
                nearest.clear()
                distance = delta
            if delta == distance:
                nearest.append(_event_key(airing))
        # Equal distances must reach the reconciliation conflict guard together.
        for candidate in nearest:
            matches_by_key[candidate].append(timer)

    for (movie_key, group_key), movie_events in included.items():
        base_key, event_year = _split_movie_key(movie_key)
        # A series puts the episode name in its Info line, and the year there
        # is the production year, not part of the episode identity. Comparing it
        # against the archive would reject correct matches, so series are
        # identified by name alone.
        if any(episode_marker(event.title, episode_patterns) for event in movie_events):
            event_year = None
        full_name_keys: set[str] = set()
        strip_matches: dict[str, MovieFile] = {}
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
                    if duplicate_policy is not None and duplicate_policy.strip_patterns:
                        # Avior-Go compares names after removing its strip
                        # patterns, so "Terra X - Mars" finds a recording named
                        # "Mars". Same rule here, or the planner schedules a
                        # recording Avior-Go would then discard.
                        key = duplicate_key(output_name, duplicate_policy.strip_patterns)
                        for movie in library.by_duplicate_key.get(key, ()):
                            strip_matches[str(movie.path)] = movie
        # Step 1: the name without a year. Avior-Go only appends "(YYYY)" once
        # another film already uses the bare name, so a recorded airing is looked
        # up by the bare name first.
        matches = _movies_by_name(library, base_key, full_name_keys)
        if strip_matches:
            known = {str(movie.path) for movie in matches}
            matches.extend(movie for path, movie in strip_matches.items() if path not in known)
        # The same film in another quality tier counts as an existing copy too,
        # otherwise an airing whose only recording sits in a tier folder looks
        # like a new film.
        tier_matches = quality_tiers.get(base_key, ())
        if tier_matches:
            known = {str(movie.path) for movie in matches}
            matches.extend(movie for movie in tier_matches if str(movie.path) not in known)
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
        # with a conflicting year never enters `matches`. The Info line is not
        # examined separately: for a series it contains the episode name, which is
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
            quality,
            duplicate_policy,
        )
        # POSIX form: the GUI and the sidecar API speak one separator, and a
        # Windows development run must not change the payload.
        copy_path = existing.path.as_posix() if existing is not None else None
        if triggering_keys is not None:
            # Only the airings that are actually better than the recording.
            better = [event for event in movie_events if _event_key(event) in triggering_keys]
            for event in movie_events:
                if _event_key(event) in triggering_keys or _event_key(event) in relaxed_keys:
                    continue
                intents.append(
                    TimerIntent(
                        _event_key(event),
                        movie_key,
                        "skip",
                        event,
                        None,
                        "another airing of this movie is the better recording",
                        copy_path=copy_path,
                    )
                )
            movie_events = better
            if not movie_events:
                continue
        if existing is None:
            # Nothing in the library matches. A rule decided the remaining
            # airings; without one they stay unresolved.
            movie_events = [
                event for event in movie_events if _event_key(event) not in relaxed_keys
            ]
            if not movie_events:
                continue
        if existing is not None and accepted and not force_refresh:
            for event in movie_events:
                if _event_key(event) in relaxed_keys and refresh_reason in {
                    None,
                    "acceptable existing movie",
                }:
                    # Nobody asked for this airing; an acceptable copy explains
                    # itself and does not need a row in the plan. A measured
                    # difference is worth the row, because it says why a refresh
                    # the operator expected did not happen.
                    continue
                reason = refresh_reason or "acceptable existing movie"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason, copy_path=copy_path))
            continue
        if existing is not None and not force_refresh:
            for event in movie_events:
                if _event_key(event) in relaxed_keys:
                    continue
                # A copy that is not acceptable but also not worth replacing:
                # Avior-Go would discard the new recording, so no timer.
                reason = refresh_reason or "existing copy quality is unknown"
                intents.append(TimerIntent(_event_key(event), movie_key, "unresolved", event, None, reason, copy_path=copy_path))
            continue

        open_timers = [
            timer for timer in timers
            if (timer.recording or timer.start > now)
            and _timer_matches_movie(timer, base_key)
        ]
        matched_timers: dict[str, TimerRecord] = {}
        for event in movie_events:
            key = _event_key(event)
            match = min(
                (timer for timer in matches_by_key.get(key, ()) if timer in open_timers),
                key=lambda timer: (_timer_event_key(timer) != key, abs(timer.start - event.start)),
                default=None,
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
            # Each series episode has its own cap. Counting every timer of the series
            # would let one episode consume the slots of all others; timers of
            # other episodes belong to their own group, and a timer whose airing
            # left the EPG is removed by the cleanup pass instead.
            open_timers = list(matched_timers.values())
            obsolete_managed_ids = set()
        slots = max(0, policy.max_open_timers_per_movie - len(open_timers) + len(obsolete_managed_ids))
        selected = _select_spread(candidates, slots, channel_names)
        selected_keys = {_event_key(event) for event in selected}
        for event in selected:
            intents.append(
                TimerIntent(
                    _event_key(event),
                    movie_key,
                    "add",
                    event,
                    None,
                    refresh_reason or "new matching movie",
                    _audio_setting(event, decisions),
                    copy_path=copy_path,
                )
            )
        for event in candidates:
            if _event_key(event) not in selected_keys and _event_key(event) not in relaxed_keys:
                reason = "max_open_timers_per_movie reached"
                intents.append(TimerIntent(_event_key(event), movie_key, "skip", event, None, reason, copy_path=copy_path))

        for event in movie_events:
            matched_timer = matched_timers.get(_event_key(event))
            if matched_timer is not None:
                # The timer already exists, but the row still has to say why the
                # recording is worth it: the same comparison that plans a new
                # timer names the copy it replaces.
                reason = refresh_reason or "new matching movie"
                intents.append(TimerIntent(_event_key(event), movie_key, "keep", event, matched_timer.timer_id, reason, copy_path=copy_path))

    intents = _drop_same_broadcast_copies(
        intents,
        timers,
        managed_timer_ids,
        now,
        channel_names,
        {d.event: d for d in decisions},
        episode_patterns,
        name_excludes,
        subtitle_excludes,
    )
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
    """The names Avior-Go writes once another film uses the bare name."""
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


def _channel_is_1080(channel_id: str, resolutions: Mapping[str, int | None]) -> bool:
    return resolutions.get(channel_id) in {1080, 1088}


def _existing_copy_status(
    movie: MovieFile,
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    read_log: Callable[[MovieFile], LogFacts | None],
    quality: QualityConfig,
    policy: DuplicatePolicy | None = None,
) -> tuple[bool, bool, str, frozenset[str] | None, str | None]:
    """Decide whether one existing recording makes a refresh recording necessary.

    A worse airing is not scheduled when Avior-Go would discard it - the timer
    would only produce a file that is thrown away. With
    ``lower_quality_action = keep`` Avior-Go keeps the new file beside the better
    copy, which is what the operator asked for, so the airing is scheduled; the
    caller stops once a healthy copy at that quality exists, because the kept
    file then already covers every later airing of it.

    Otherwise a broken or outdated log, errors, or a log include hit justify a
    new recording, and a demonstrably better airing does too. Only those keys
    are returned, so the caller never picks a worse one.
    """
    facts = read_log(movie)
    if facts is None:
        return True, False, "existing movie has no recording log", None, None

    if facts.usable and facts.errors > 0:
        return (
            True,
            False,
            f"existing copy has {facts.errors} error(s) "
            f"({_copy_text(facts, movie.audio_channels)})",
            None,
            None,
        )

    verdict, detail, better_keys = _quality_verdict(
        facts, events, channel_resolutions, quality, movie.audio_channels
    )
    if verdict == "worse":
        if policy is not None and policy.lower_quality_action == "keep":
            return True, False, f"{detail}; kept beside the existing copy", None, verdict
        return False, True, f"{detail}; discarded", None, verdict
    if not facts.usable:
        return True, False, "existing movie has an outdated log", None, verdict
    if facts.include_hits:
        return True, False, f"existing movie log contains {facts.include_hits[0]!r}", None, verdict
    if verdict == "better":
        aftermath = (
            "kept beside the existing copy"
            if policy is not None and policy.higher_quality_action == "keep"
            else "replaces the existing copy"
        )
        return True, False, f"{detail}; {aftermath}", frozenset(better_keys), verdict
    if verdict == "unknown":
        # Neither side states its quality, so nothing proves a better recording
        # is possible. Avior-Go's modules answer "noch nicht" there and drop the
        # new file, which leaves the existing copy in place.
        return False, True, "acceptable existing movie", None, verdict
    # Equal: name the copy, so the row says which recording already matches.
    size = f"{facts.width}x{facts.height}" if facts.width and facts.height else "this quality"
    return False, True, f"an existing copy already matches at {size}", None, verdict


def _quality_verdict(
    facts: LogFacts,
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    quality: QualityConfig,
    audio_channels: Sequence[int] = (),
) -> tuple[str, str, list[str]]:
    """Compare the recording with the airings: better, worse, equal or unknown.

    Avior-Go's AudioModule runs before its ResolutionModule, so a decisive audio
    difference wins and the resolution only decides when audio is inconclusive.
    """
    verdict = _audio_verdict(facts, events, channel_resolutions, audio_channels)
    if verdict[0] in {"better", "worse"}:
        return verdict
    resolution = _resolution_verdict(
        facts, events, channel_resolutions, quality, audio_channels
    )
    if resolution[0] in {"better", "worse"}:
        return resolution
    if verdict[0] == "unknown" and resolution[0] == "unknown":
        return verdict
    return resolution


def _audio_text(channels: Sequence[int], multichannel: bool | None) -> str:
    """The recorded layout: the log decides the class, metadata sharpens it.

    The log states surround or stereo; the library index knows the channel
    count, so a 5.1 recording is not mislabelled "multichannel".
    """
    known = max((value for value in channels if value), default=0)
    if multichannel is None:
        if known >= 6:
            return "5.1"
        if known == 5:
            return "5.0"
        if known == 2:
            return "stereo"
        return "audio layout unknown"
    if not multichannel:
        return "stereo"
    if known >= 6:
        return "5.1"
    if known == 5:
        return "5.0"
    return "multichannel"


def _copy_text(facts: LogFacts, audio_channels: Sequence[int] = ()) -> str:
    """One line an operator can check: "stereo at 1280x720"."""
    audio = _audio_text(audio_channels, facts.multichannel)
    if facts.width and facts.height:
        return f"{audio} at {facts.width}x{facts.height}"
    return audio


def _airing_text(event: EpgEvent, channel_resolutions: Mapping[str, int | None]) -> str:
    """What the airing states: only the facts its tags and channel carry."""
    parts: list[str] = []
    channels = _expected_audio_channels(event.technical_tags)
    if channels is not None:
        if channels >= 6:
            parts.append("5.1")
        elif channels == 5:
            parts.append("5.0")
        elif channels <= 2:
            parts.append("stereo")
        else:
            parts.append(f"{channels} channels")
    height = channel_resolutions.get(event.channel_id)
    if height:
        parts.append(f"{int(height * 16 / 9) // 2 * 2}x{height}")
    return " at ".join(parts)


def _aired_pixels(event: EpgEvent, channel_resolutions: Mapping[str, int | None]) -> int:
    return _resolution_pixels(channel_resolutions.get(event.channel_id)) or 0


def _audio_verdict(
    facts: LogFacts,
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    audio_channels: Sequence[int] = (),
) -> tuple[str, str, list[str]]:
    """Compare the layout class only: multichannel (5.0 or 5.1) against stereo.

    Avior-Go's AudioModule asks whether one side is surround and the other is
    not; it does not count channels. So a 5.0 airing is neither better nor worse
    than a 5.1 recording. The reason still names both sides exactly - which
    layout the copy has and which the airing offers, with its resolution.
    """
    if facts.multichannel is None:
        return "unknown", "existing movie audio layout is unknown", []
    copy = _copy_text(facts, audio_channels)
    better: list[str] = []
    aired_events: list[EpgEvent] = []
    surround_events: list[EpgEvent] = []
    for event in events:
        channels = _expected_audio_channels(event.technical_tags)
        if channels is None:
            continue
        aired_events.append(event)
        if channels < 5:
            continue
        surround_events.append(event)
        if not facts.multichannel:
            better.append(_event_key(event))
    if not aired_events:
        return "unknown", "the airing does not state its audio layout", []
    if better:
        shown = max(surround_events, key=lambda event: _aired_pixels(event, channel_resolutions))
        return (
            "better",
            f"existing copy is {copy}; the airing offers "
            f"{_airing_text(shown, channel_resolutions)}",
            better,
        )
    if facts.multichannel and not surround_events:
        shown = max(aired_events, key=lambda event: _aired_pixels(event, channel_resolutions))
        return (
            "worse",
            f"existing copy is {copy}; the airing offers "
            f"{_airing_text(shown, channel_resolutions)}",
            [],
        )
    return "equal", "audio layout matches", []


def _resolution_verdict(
    facts: LogFacts,
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    quality: QualityConfig,
    audio_channels: Sequence[int] = (),
) -> tuple[str, str, list[str]]:
    if not facts.width or not facts.height:
        return "unknown", "existing movie resolution is unknown", []
    existing_pixels = facts.width * facts.height
    copy = _copy_text(facts, audio_channels)
    better: list[str] = []
    best: tuple[int, EpgEvent] | None = None
    for event in events:
        height = channel_resolutions.get(event.channel_id)
        aired = _resolution_pixels(height) if height else None
        if aired is None:
            continue
        if best is None or aired > best[0]:
            best = (aired, event)
        ratio = int(aired / existing_pixels * 100)
        if ratio - 100 >= quality.resolution_min_improvement_percent:
            better.append(_event_key(event))
    if best is None:
        return "unknown", "the airing does not state its resolution", []
    aired_pixels, aired_event = best
    detail = (
        f"existing copy is {copy}; the airing offers "
        f"{_airing_text(aired_event, channel_resolutions)}"
    )
    if better:
        return "better", detail, better
    if aired_pixels < existing_pixels:
        return "worse", detail, []
    return "equal", "resolution matches", []


def _resolution_pixels(height: int | None) -> int | None:
    """Pixels of a broadcast resolution, assuming the usual 16:9 frame."""
    if not height:
        return None
    return int(height * 16 / 9) * height


def _duplicate_index(
    movies: Sequence[MovieFile], strip_patterns: Sequence[str]
) -> dict[str, tuple[MovieFile, ...]]:
    """Avior comparison keys over the library, built once per plan."""
    index: dict[str, list[MovieFile]] = defaultdict(list)
    for movie in movies:
        key = duplicate_key(str(movie.path).replace("\\", "/").rsplit("/", 1)[-1], strip_patterns)
        if key:
            index[key].append(movie)
    return {key: tuple(values) for key, values in index.items()}



def quality_tier_index(
    movies: Sequence[MovieFile], pattern: str | None = None
) -> dict[str, tuple[MovieFile, ...]]:
    """Recordings of the same film that carry a quality tier in their name.

    The library keeps one file per tier ("FilmeHD1/Little Big Man (720p).mkv"
    beside "FilmeHD3/1080/Little Big Man.mkv"). Without this index an airing
    whose only copy sits in a tier folder looks like a new film and is recorded
    again.
    """
    tier = re.compile(pattern or QUALITY_TIER_PATTERN, re.IGNORECASE)
    index: dict[str, list[MovieFile]] = defaultdict(list)
    for movie in movies:
        stem = movie.path.stem
        stripped = tier.sub("", stem)
        if stripped == stem:
            continue
        key = normalize_title(stripped)
        if key:
            index[key].append(movie)
    return {key: tuple(values) for key, values in index.items()}


def _existing_copies_status(
    movies: Sequence[MovieFile],
    events: Sequence[EpgEvent],
    channel_resolutions: Mapping[str, int | None],
    read_log: Callable[[MovieFile], LogFacts | None],
    quality: QualityConfig,
    policy: DuplicatePolicy | None = None,
) -> tuple[bool, bool, str, MovieFile | None, frozenset[str] | None]:
    # Only .mkv is an acceptable existing copy. An .mp4 of the same film is in the
    # library for searching and playing, but it must not stop a recording - the
    # operator's rule, and Avior-Go writes .mkv.
    movies = [movie for movie in movies if movie.path.suffix.casefold() == ".mkv"]
    if not movies:
        return False, False, "new matching movie", None, None
    checks = [
        (
            movie,
            *_existing_copy_status(
                movie, events, channel_resolutions, read_log, quality, policy
            ),
        )
        for movie in movies
    ]
    best = _best_movie(movies)
    best_entry = next(item for item in checks if item[0] is best)
    keeping = policy is not None and policy.lower_quality_action == "keep"
    if best_entry[5] == "worse":
        if not keeping:
            # Avior-Go discards a recording that is lower quality than the copy
            # it compares against, so once the best copy is better than the
            # airing the question is settled. Further versions cannot change it,
            # and looking at them would only let a second-tier log problem
            # schedule a recording that Avior-Go throws away.
            return False, True, best_entry[3], best, None
        # Avior-Go keeps the new file beside the better copy and names it after
        # its quality tier. A healthy copy at the airing's quality therefore
        # already covers it - another timer would only add the same file again,
        # and every later airing of that quality would repeat it.
        if any(entry[5] in {"equal", "unknown"} and not entry[1] for entry in checks):
            return False, True, "a copy at this quality is already in the library", best, None
    error_match = next((entry for entry in checks if entry[3] and "error" in entry[3]), None)
    forced = error_match or next((entry for entry in checks if entry[1]), None)
    if forced is not None:
        return True, False, forced[3], _best_movie(movies), forced[4]
    acceptable = [entry for entry in checks if entry[2]]
    if acceptable:
        # A copy that matches the airing explains the decision better than the
        # best one: "already matches at 1280x720" is clearer than "the 1080p copy is
        # better than what this channel offers", which reads like the only copy.
        matching = [entry for entry in acceptable if entry[5] == "equal"] or acceptable
        best = _best_movie([entry[0] for entry in matching])
        reason = next(
            (entry[3] for entry in matching if entry[0] is best), matching[0][3]
        )
        return False, True, reason, best, None
    # No copy forces a recording, but none is acceptable either: the first
    # reason explains why (a copy Avior-Go would discard, for instance).
    return False, False, checks[0][3], _best_movie(movies), None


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


# The audio layout an EPG tag names: "[5.1]", "[5.0]", "[2.0]".
_AUDIO_LAYOUT = re.compile(r"\[(\d+)\.(\d+)\]")


def epg_audio_layout(tags: Sequence[str]) -> str | None:
    """The soundtrack an airing's EPG tags name, as the interface shows it.

    "5.1", "5.0" and "2.0" are the values DVBMS writes; "stereo" is the word
    some channels use for 2.0. None means the EPG does not state it, and the
    interface shows a dash without guessing.
    """
    combined = " ".join(tags).casefold()
    match = _AUDIO_LAYOUT.search(combined)
    if match is not None:
        return f"{match.group(1)}.{match.group(2)}"
    if "stereo" in combined:
        return "2.0"
    return None


def _expected_audio_channels(tags: Sequence[str]) -> int | None:
    combined = " ".join(tags).casefold()
    match = _AUDIO_LAYOUT.search(combined)
    if match:
        return int(match.group(1)) + int(match.group(2))
    if "stereo" in combined:
        return 2
    return None


def _audio_setting(event: EpgEvent, decisions: Sequence[Decision]) -> bool | None:
    """The audio handling the deciding rule asked for, if any."""
    for decision in decisions:
        if decision.event is event and decision.all_audio_tracks is not None:
            return decision.all_audio_tracks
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
        # A second airing on a day that already has one is the same recording
        # twice: the film is listed twice, and the drive stores a copy
        # Avior-Go discards. The spare slots go to other days only.
        used_days = {event.start.date() for event in selected}
        selected.extend(
            event for event in ranked
            if _event_key(event) not in selected_keys
            and event.start.date() not in used_days
            and len(selected) < limit
        )
    return selected


def _quality_rank(event: EpgEvent, channel_names: dict[str, str]) -> int:
    channel_name = channel_names.get(event.channel_id, event.channel_name).casefold()
    resolution = _expected_resolution(channel_name, event.technical_tags)
    pixels = resolution[0] * resolution[1] if resolution else 0
    # The layout class, not the channel count: 5.0 and 5.1 rank the same, the
    # same rule the refresh decision applies.
    channels = _expected_audio_channels(event.technical_tags)
    layout = 6 if channels is not None and channels >= 5 else 2 if channels else 0
    return pixels + layout * 100_000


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


def _drop_same_broadcast_copies(
    intents: list[TimerIntent],
    timers: Sequence[TimerRecord],
    managed_timer_ids: set[str] | frozenset[str],
    now: datetime,
    channel_names: Mapping[str, str],
    decisions: Mapping[EpgEvent, Decision],
    episode_patterns: Sequence[object],
    name_excludes: Sequence[str],
    subtitle_excludes: Sequence[str],
) -> list[TimerIntent]:
    """One recording per broadcast, even when two channels carry it.

    SR and SWR often air the same film at the same minute, and a station repeats
    itself on a sister channel. The plan grouped those airings by movie and by
    episode name, so each kept its own timer although both record the same
    broadcast. Only airings that start within a quarter of an hour of each other
    count as the same broadcast - a series that airs back to back on one channel
    keeps every episode, and a magazine repeated in the evening stays a second
    airing.

    Operator picks are never dropped, and a timer outside the registry is
    left alone: the service cannot delete it.
    """
    def episode_key(event: EpgEvent) -> str:
        return _episode_group_key(event, episode_patterns, name_excludes, subtitle_excludes)

    by_timer = {timer.timer_id: timer for timer in timers}
    groups: dict[str, list[TimerIntent]] = defaultdict(list)
    for intent in intents:
        if intent.event is None or intent.action not in {"keep", "add"}:
            continue
        if intent.action == "keep" and intent.timer_id not in managed_timer_ids:
            continue
        groups[intent.movie_key].append(intent)

    dropped: dict[str, str] = {}
    for entries in groups.values():
        if len(entries) < 2:
            continue

        def rank(intent: TimerIntent) -> tuple[int, int, int, datetime]:
            event = intent.event
            timer = by_timer.get(intent.timer_id) if intent.timer_id else None
            decision = decisions.get(event)
            operator = decision is not None and decision.origin == "operator"
            running = timer is None or timer.recording or timer.start > now
            return (
                0 if operator else 1,
                0 if running else 1,
                -_quality_rank(event, channel_names),
                event.start,
            )

        entries.sort(key=rank)
        kept: list[EpgEvent] = []
        for intent in entries:
            event = intent.event
            # The same slot on two channels is not automatically the same
            # programme: ZDFinfo and zdf_neo run different "Terra X" episodes at
            # the same minute. The episode name has to agree as well.
            twin = next(
                (
                    other
                    for other in kept
                    if abs((other.start - event.start).total_seconds()) <= SAME_BROADCAST_MINUTES * 60
                    and episode_key(other) == episode_key(event)
                ),
                None,
            )
            if twin is None:
                kept.append(event)
                continue
            channel = twin.channel_name or channel_names.get(twin.channel_id, "")
            dropped[intent.event_key] = (
                f"same broadcast on {channel}" if channel else "same broadcast twice"
            )

    if not dropped:
        return intents
    resolved: list[TimerIntent] = []
    for intent in intents:
        reason = dropped.get(intent.event_key)
        if reason is not None and intent.action in {"keep", "add"}:
            resolved.append(replace(intent, action="skip", timer_id=None, reason=reason))
        else:
            resolved.append(intent)
    return resolved
