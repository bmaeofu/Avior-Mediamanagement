from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from avior_mediamanagement.domain import (
    SKIP_AIRING_ENDED,
    SKIP_TIMER_MISSING_ON_AIR,
    Decision,
    EpgEvent,
    TimerRecord,
)
from avior_mediamanagement.library import LibraryIndex, MovieFile, normalize_title
from avior_mediamanagement.log_metadata import LogFacts, RecordingMetadata
from avior_mediamanagement.planner import plan_movie_timers
from avior_mediamanagement.config import EpisodePattern, TimerConfig, QualityConfig
from avior_mediamanagement.rules import canonical_movie_key

NOW = datetime(2026, 10, 20, 12, 0)

GOOD_LOG = LogFacts(
    current_format=True,
    complete=True,
    errors=0,
    width=1280,
    height=720,
    duration_seconds=5280,
    multichannel=False,
    include_hits=(),
)


def reader(facts: LogFacts = GOOD_LOG):
    """Stand-in for the on-disk log reader, so planner tests stay filesystem-free."""
    return lambda movie: facts


def epg_event(day: int, title: str = "Alles gelogen", *, channel_name: str = "ZDF HD (AC3,deu)", tags=()) -> EpgEvent:
    return EpgEvent(
        channel_id=f"channel-{day}",
        epg_id=f"epg-{day}",
        event_id=f"event-{day}",
        pdc=f"pdc-{day}",
        start=datetime(2026, 10, day, 20, 15),
        stop=datetime(2026, 10, day, 21, 45),
        title=title,
        subtitle="Spielfilm Deutschland 2024",
        description="",
        content_code=16,
        technical_tags=tuple(tags),
        channel_name=channel_name,
    )


def decision(event: EpgEvent) -> Decision:
    return Decision(event, canonical_movie_key(event), "include", "rule: feature-film", 1.0)


def unresolved(event: EpgEvent) -> Decision:
    return Decision(event, canonical_movie_key(event), "unresolved", "no rule", None, "unresolved")

def library_movie(
    *,
    errors: int = 0,
    log_status: str = "current",
    width: int | None = 1280,
    height: int | None = 720,
    audio_channels: tuple[int, ...] = (2,),
    duration: float | None = 5280.0,
    year: int | None = 2024,
    info_line: str | None = "Spielfilm Deutschland 2024",
    txt_duration_minutes: int | None = 90,
) -> MovieFile:
    metadata = None
    if log_status == "current":
        metadata = RecordingMetadata(
            event_id="old-event",
            pdc="old-pdc",
            timer_name="Alles gelogen - Familienkomödie",
            timer_duration_seconds=5640,
            recorded_duration_seconds=5280,
            errors=errors,
            total_size_bytes=1234,
            video_log_lines=(),
            audio_log_lines=(),
        )
    return MovieFile(
        path=Path("/media/tv/FilmeHD/Alles gelogen.mkv"),
        canonical_key="allesgelogen",
        aliases=("Alles gelogen",),
        year=year,
        log_status=log_status,
        metadata=metadata,
        duration_seconds=duration,
        width=width,
        height=height,
        audio_codecs=("ac3",) if audio_channels else (),
        audio_channels=audio_channels,
        info_line=info_line,
        txt_duration_minutes=txt_duration_minutes,
    )


def policy(max_open: int = 2) -> TimerConfig:
    return TimerConfig(
        max_open_timers_per_movie=max_open,
        pre_minutes=2,
        post_minutes=2,
        recording_folder="Auto",
        recording_format=2,
        priority=50,
        after_process="avior_transcode",
        reconciliation_interval_seconds=300,
    )


def quality() -> QualityConfig:
    return QualityConfig(
        resolution_min_improvement_percent=20,
        audio_accuracy="medium",
    )


def library(*movies: MovieFile) -> LibraryIndex:
    grouped = {movie.canonical_key: tuple(m for m in movies if m.canonical_key == movie.canonical_key) for movie in movies}
    names: dict[str, list[MovieFile]] = {}
    for movie in movies:
        for key in (movie.canonical_key, *movie.aliases):
            if key:
                names.setdefault(normalize_title(key), []).append(movie)
    return LibraryIndex(
        tuple(movies),
        grouped,
        (),
        by_name_key={key: tuple(values) for key, values in names.items()},
    )


def plan_identity_match(
    event: EpgEvent,
    movie: MovieFile,
    *,
    name_excludes: tuple[str, ...] = (),
    subtitle_excludes: tuple[str, ...] = (),
    log: LogFacts = GOOD_LOG,
):
    return plan_movie_timers(
        [decision(event)],
        library(movie),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        name_excludes=name_excludes,
        subtitle_excludes=subtitle_excludes,
        log_reader=reader(log),
    )

def test_erroring_duplicate_forces_up_to_two_airings_on_distinct_days() -> None:
    events = [decision(epg_event(day)) for day in (21, 22, 23)]

    desired = plan_movie_timers(
        events,
        library(library_movie(errors=2)),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, errors=2)),
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 2
    assert len({intent.event.start.date() for intent in adds if intent.event is not None}) == 2
    assert all("error" in intent.reason.casefold() for intent in adds)


def test_good_duplicate_suppresses_future_backup_timers() -> None:
    events = [decision(epg_event(day)) for day in (21, 22)]

    desired = plan_movie_timers(
        events,
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]
    assert any(intent.action == "skip" for intent in desired.intents)
    assert any(
        intent.reason == "acceptable existing movie"
        for intent in desired.intents
        if intent.action == "skip"
    )


def test_a_known_film_is_refreshed_when_its_copy_fails_the_policy() -> None:
    """A rule names what is wanted; the library covers what is already there."""
    failing = replace(GOOD_LOG, errors=2)

    desired = plan_movie_timers(
        [unresolved(epg_event(21))],
        library(library_movie(errors=2)),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(failing),
        refresh_known_recordings=True,
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1
    assert "error" in adds[0].reason.casefold()


def test_an_acceptable_copy_keeps_a_known_film_out_of_the_plan() -> None:
    desired = plan_movie_timers(
        [unresolved(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
        refresh_known_recordings=True,
    )

    assert desired.intents == ()


def test_an_unknown_film_stays_unresolved_even_with_the_switch() -> None:
    """No rule and no recording: the airing is not a refresh of anything."""
    desired = plan_movie_timers(
        [unresolved(epg_event(21))],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, errors=2)),
        refresh_known_recordings=True,
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]


def test_a_daily_magazine_is_not_refreshed_by_the_library_switch() -> None:
    """A title that airs on three distinct days is not a one-off film."""
    failing = replace(GOOD_LOG, errors=2)
    events = [unresolved(epg_event(day, title="heute")) for day in (21, 22, 23)]

    desired = plan_movie_timers(
        events,
        library(library_movie(errors=2)),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(failing),
        refresh_known_recordings=True,
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]


def test_without_the_switch_a_failing_copy_is_left_alone() -> None:
    desired = plan_movie_timers(
        [unresolved(epg_event(21))],
        library(library_movie(errors=2)),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, errors=2)),
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]


@pytest.mark.parametrize(
    "identity_update",
    [
        {"info_line": None},
        {"year": None},
        {"txt_duration_minutes": None},
        {"info_line": "Fernsehfilm Deutschland 2024"},
        {"txt_duration_minutes": 120},
    ],
)
def test_a_file_with_the_same_name_is_the_same_recording(identity_update) -> None:
    """The file name is the identity; the Info line is not examined separately.

    Missing metadata on either side says nothing against the match, so the
    airing counts as present instead of being planned again.
    """
    desired = plan_identity_match(epg_event(21), replace(library_movie(), **identity_update))

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_same_title_from_a_different_release_year_is_not_a_duplicate() -> None:
    desired = plan_identity_match(
        epg_event(21),
        library_movie(year=1961, info_line="Spielfilm Deutschland 1961"),
    )

    assert [intent.action for intent in desired.intents] == ["add"]


def test_avior_title_info_filename_without_metadata_is_the_same_recording() -> None:
    event = replace(epg_event(21, title="Ach Egon"), subtitle="Spielfilm Deutschland 1961")
    filename = "Ach Egon - Spielfilm Deutschland 1961"
    existing = replace(
        library_movie(year=None, info_line=None, txt_duration_minutes=None),
        path=Path(f"/media/tv/{filename}.mkv"),
        canonical_key="achegonspielfilmdeutschland1961",
        aliases=(filename,),
    )

    desired = plan_identity_match(event, existing)

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_avior_year_collision_suffix_does_not_hide_incomplete_identity() -> None:
    event = replace(epg_event(21, title="Ach Egon"), subtitle="Spielfilm Deutschland 1961")
    filename = "Ach Egon (1961) - Spielfilm Deutschland 1961"
    existing = replace(
        library_movie(year=None, info_line=None, txt_duration_minutes=None),
        path=Path(f"/media/tv/{filename}.mkv"),
        canonical_key="achegon1961spielfilmdeutschland1961",
        aliases=(filename, "Ach Egon - Spielfilm Deutschland 1961"),
    )

    desired = plan_identity_match(event, existing)

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_configured_avior_exclusions_recreate_existing_filename() -> None:
    event = replace(
        epg_event(21, title="FSK 12 Ach Egon"),
        subtitle="Spielfilm Deutschland 1961 - Trailer",
    )
    existing = replace(
        library_movie(
            year=1961,
            info_line="Spielfilm Deutschland 1961 - Trailer",
            txt_duration_minutes=90,
        ),
        path=Path("/media/tv/Ach Egon - Spielfilm Deutschland 1961.mkv"),
        canonical_key="achegon",
        aliases=("Ach Egon - Spielfilm Deutschland 1961", "Ach Egon"),
    )

    desired = plan_identity_match(
        event,
        existing,
        name_excludes=("FSK 12",),
        subtitle_excludes=("Trailer",),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert desired.intents[0].reason == "acceptable existing movie"
def test_a_1080_channel_refreshes_a_1280x720_recording() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 1080},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert desired.intents[0].reason == (
        "existing copy is stereo at 1280x720; the airing offers 1920x1080;"
        " replaces the existing copy"
    )


def test_an_epg_51_airing_refreshes_a_stereo_recording() -> None:
    event = epg_event(21, tags=("[5.1]",))
    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert desired.intents[0].reason == (
        "existing copy is stereo at 1280x720; the airing offers 5.1; replaces the existing copy"
    )

def test_multiple_good_library_copies_are_one_movie_not_ambiguous() -> None:
    first = library_movie()
    second = replace(first, path=Path("/media/transcoded/HD720/Alles gelogen.mkv"))

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(first, second),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]
    assert any(intent.action == "skip" for intent in desired.intents)


def test_missing_current_log_forces_refresh() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie(log_status="missing")),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert "log" in desired.intents[0].reason.casefold()


def test_past_epg_events_never_create_timers() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(19))],
        library(),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]


def test_existing_open_timer_counts_against_movie_cap() -> None:
    first = epg_event(21)
    existing_timer = TimerRecord(
        timer_id="42",
        guid="{GUID}",
        channel_id=first.channel_id,
        event_id=first.event_id,
        pdc=first.pdc,
        start=first.start,
        stop=first.stop,
        title=first.title,
        source="Search:legacy",
        recording=False,
    )
    desired = plan_movie_timers(
        [decision(first), decision(epg_event(22)), decision(epg_event(23))],
        library(library_movie(errors=1)),
        timers=(existing_timer,),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1
    assert adds[0].event is not None and adds[0].event.start.date() != first.start.date()

@pytest.mark.parametrize("reverse", [False, True])
def test_neighbouring_episodes_reserve_their_exact_timers_before_title_matching(reverse):
    events = [
        replace(epg_event(21), event_id=str(i), pdc=str(100 + i),
                start=datetime(2026, 10, 21, 14, i * 20),
                stop=datetime(2026, 10, 21, 14, i * 20 + 19))
        for i in range(3)
    ]
    timers = [
        TimerRecord(str(i), f"guid-{i}", e.channel_id, e.event_id, e.pdc,
                    e.start, e.stop, e.title, "API", False)
        for i, e in enumerate(events)
    ]
    plan = plan_movie_timers(
        [decision(e) for e in events[:: -1 if reverse else 1]], library(),
        timers=timers, channels=(), policy=policy(3), quality=quality(), now=NOW,
        managed_timer_ids={t.timer_id for t in timers},
    )
    assert {i.event.event_id: i.timer_id for i in plan.intents if i.action == "keep"} == {
        "0": "0", "1": "1", "2": "2",
    }


def test_changed_epg_ids_and_start_keep_matching_timer_for_edit() -> None:
    old = epg_event(21)
    moved = replace(old, event_id="updated-event", pdc="updated-pdc", start=datetime(2026, 10, 21, 20, 45), stop=datetime(2026, 10, 21, 22, 15))
    timer = TimerRecord(
        timer_id="42",
        guid="{GUID}",
        channel_id=old.channel_id,
        event_id=old.event_id,
        pdc=old.pdc,
        start=old.start,
        stop=old.stop,
        title=old.title,
        source="Search:legacy",
        recording=False,
    )

    desired = plan_movie_timers(
        [decision(moved)],
        library(library_movie(errors=1)),
        timers=(timer,),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
    )

    assert not [intent for intent in desired.intents if intent.action == "add"]
    assert any(intent.action == "keep" and intent.timer_id == "42" for intent in desired.intents)

def test_stale_managed_timer_releases_slot_for_changed_epg_airing() -> None:
    stale_event = epg_event(21)
    stale_timer = TimerRecord(
        timer_id="42",
        guid="{GUID}",
        channel_id=stale_event.channel_id,
        event_id="obsolete-event",
        pdc="obsolete-pdc",
        start=stale_event.start,
        stop=stale_event.stop,
        title=stale_event.title,
        source=None,
        recording=False,
    )

    desired = plan_movie_timers(
        [decision(epg_event(23))],
        library(library_movie(errors=1)),
        timers=(stale_timer,),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        managed_timer_ids={"42"},
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1
    assert adds[0].event is not None and adds[0].event.start.date().day == 23


def test_year_collision_appends_the_release_year() -> None:
    """avior-go writes "Name (YYYY)" only when another film owns the bare name."""
    from avior_mediamanagement.planner import _year_suffixed_keys

    assert _year_suffixed_keys({"film"}, None) == set()
    assert _year_suffixed_keys({"film"}, 1999) == {"film1999"}


def test_series_fallback_matches_a_recording_without_the_episode_marker() -> None:
    """A series recorded with an episode title but no marker sits on disk shorter."""
    from avior_mediamanagement.library import (
        index_entry,
        name_keys,
        series_episode_title_only,
    )
    from avior_mediamanagement.planner import _movies_by_name

    index = library(index_entry(Path("/media/tv/KrimiHD/Morden im Norden - Filmriss.mkv")))

    generated = "Morden im Norden (80) - Filmriss"
    keys = set(name_keys(generated))
    shorter = series_episode_title_only(generated)
    assert shorter is not None
    keys.update(name_keys(shorter))

    matches = _movies_by_name(index, generated, keys)
    assert matches and matches[0].path.name == "Morden im Norden - Filmriss.mkv"


def test_an_outdated_log_format_forces_refresh() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, current_format=False)),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert "outdated log" in desired.intents[0].reason


def test_a_log_include_hit_forces_refresh() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, include_hits=("Sender ohne Ton",))),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert "Sender ohne Ton" in desired.intents[0].reason


def test_a_matching_1080_recording_is_not_refreshed() -> None:
    """The resolution rule must not fire when the recording is already 1080."""
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 1080},
        log_reader=reader(replace(GOOD_LOG, width=1920, height=1080)),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_a_multichannel_recording_is_not_refreshed_for_a_51_airing() -> None:
    event = epg_event(21, tags=("[5.1]",))
    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, multichannel=True)),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_a_50_airing_matches_a_51_recording() -> None:
    """Only multichannel against stereo counts: 5.0 does not lose against 5.1."""
    event = epg_event(21, tags=("[5.0]",))
    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(replace(GOOD_LOG, multichannel=True)),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert desired.intents[0].reason == "an existing copy already matches at 1280x720"


def test_a_50_airing_refreshes_a_stereo_recording() -> None:
    event = epg_event(21, tags=("[5.0]",))
    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, multichannel=False)),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert desired.intents[0].reason == (
        "existing copy is stereo at 1280x720; the airing offers 5.0;"
        " replaces the existing copy"
    )


def test_a_51_airing_is_not_ranked_above_a_50_airing() -> None:
    """Equal layout class: the earlier airing wins, not the one with more channels."""
    events = [
        decision(epg_event(21, tags=("[5.0]",))),
        decision(epg_event(22, tags=("[5.1]",))),
    ]
    desired = plan_movie_timers(
        events,
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, multichannel=False)),
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert [intent.event.channel_id for intent in adds] == ["channel-21"]


def test_an_unknown_channel_resolution_never_triggers_the_resolution_rule() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_a_stereo_log_without_a_surround_promise_is_not_refreshed() -> None:
    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, multichannel=False)),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_an_unknown_audio_verdict_does_not_refresh_for_a_51_airing() -> None:
    event = epg_event(21, tags=("[5.1]",))
    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(replace(GOOD_LOG, multichannel=None)),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_only_the_better_airing_is_scheduled_when_one_channel_is_1080() -> None:
    """A 720 airing must never be recorded just because another channel is 1080."""
    events = [decision(epg_event(day)) for day in (21, 22)]

    desired = plan_movie_timers(
        events,
        library(library_movie()),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 1080, "channel-22": 720},
        log_reader=reader(),
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1
    assert adds[0].event is not None
    assert adds[0].event.channel_id == "channel-21"


PATTERNS = (EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),)


def _year_conflict(title: str, path: Path):
    """Plan one airing whose file states a different release year."""
    airing = replace(epg_event(21, title=title), subtitle="Schweres Erbe Deutschland 2024")
    existing = replace(
        library_movie(year=2019, info_line="Deutschland 2019"),
        path=path,
        canonical_key=normalize_title(path.stem),
        aliases=(path.stem,),
    )
    return plan_movie_timers(
        [decision(airing)],
        library(existing),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
        subtitle_excludes=("Deutschland",),
        episode_patterns=PATTERNS,
    )


def test_a_series_ignores_the_release_year_when_matching() -> None:
    """A series Info line carries the episode name plus a production year.

    That year says nothing about the episode identity, so a recording whose
    metadata states a different year is still the same episode.
    """
    desired = _year_conflict(
        "Morden im Norden (118)",
        Path("/media/tv/Morden im Norden (118) - Schweres Erbe.mkv"),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_a_film_with_a_different_release_year_is_a_different_recording() -> None:
    """For a film the year is part of the identity, so a conflict means new."""
    desired = _year_conflict(
        "Schweres Erbe",
        Path("/media/tv/Schweres Erbe - Deutschland 2019.mkv"),
    )

    assert [intent.action for intent in desired.intents] == ["add"]


def _year_collision_plan(*extra_movies):
    """A 2024 film airing while a 2019 film already owns the bare name."""
    airing = replace(epg_event(21, title="Schweres Erbe"), subtitle="Deutschland 2024")
    taken = replace(
        library_movie(year=2019, info_line="Deutschland 2019"),
        path=Path("/media/tv/Schweres Erbe (2019).mkv"),
        canonical_key="schwereserbe2019",
        aliases=("Schweres Erbe (2019)",),
    )
    return plan_movie_timers(
        [decision(airing)],
        library(taken, *extra_movies),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
        subtitle_excludes=("Deutschland",),
    )


def test_the_year_suffixed_name_is_found_after_the_bare_name_collides() -> None:
    """Step 2: the bare name is taken, so "Name (YYYY)" decides."""
    same_year = replace(
        library_movie(year=2024, info_line="Deutschland 2024"),
        path=Path("/media/tv/Schweres Erbe (2024).mkv"),
        canonical_key="schwereserbe2024",
        aliases=("Schweres Erbe (2024)",),
    )

    desired = _year_collision_plan(same_year)

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_a_year_without_its_own_recording_is_planned() -> None:
    desired = _year_collision_plan()

    assert [intent.action for intent in desired.intents] == ["add"]


def test_an_ended_airing_is_skipped_with_a_reason() -> None:
    """The plan cannot schedule a finished airing; it must say so.

    Without an intent the overview had to guess, and reported the event as
    unresolved although the rule had included it.
    """
    started = replace(epg_event(20), start=datetime(2026, 10, 20, 9, 0), stop=datetime(2026, 10, 20, 10, 30))

    desired = plan_movie_timers(
        [decision(started)],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert [(intent.action, intent.reason) for intent in desired.intents] == [
        ("skip", SKIP_AIRING_ENDED)
    ]


def test_a_running_airing_keeps_the_timer_of_an_earlier_cycle() -> None:
    """Every cycle plans ahead, so a running airing was planned before it started."""
    running = replace(
        epg_event(20), start=datetime(2026, 10, 20, 11, 30), stop=datetime(2026, 10, 20, 13, 0)
    )
    existing = TimerRecord(
        timer_id="77",
        guid="{GUID}",
        channel_id=running.channel_id,
        event_id=running.event_id,
        pdc=running.pdc,
        start=running.start,
        stop=running.stop,
        title=running.title,
        source="Search:avior",
        recording=True,
    )

    desired = plan_movie_timers(
        [decision(running)],
        library(),
        timers=(existing,),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    [intent] = desired.intents
    assert (intent.action, intent.timer_id, intent.reason) == (
        "keep",
        "77",
        "timer already planned; the broadcast is on air",
    )
    assert not [candidate for candidate in desired.intents if candidate.action == "add"]


def test_on_air_episode_cannot_take_the_next_episodes_timer():
    running = replace(epg_event(20), start=datetime(2026, 10, 20, 11, 30), stop=datetime(2026, 10, 20, 13))
    following = replace(running, event_id="next", pdc="next", start=running.stop,
                        stop=datetime(2026, 10, 20, 14))
    upcoming = TimerRecord("41", "guid", following.channel_id, "next", "next", following.start,
                           following.stop, following.title, "API", False)
    plan = plan_movie_timers([decision(running), decision(following)], library(), (upcoming,),
                             (), policy(2), quality(), NOW, managed_timer_ids={"41"})
    assert [(i.action, i.timer_id) for i in plan.intents] == [("skip", None), ("keep", "41")]


def test_a_running_airing_without_a_timer_is_reported_not_planned() -> None:
    """A missing timer is an anomaly; a mid-broadcast recording is no repair."""
    running = replace(
        epg_event(20), start=datetime(2026, 10, 20, 11, 30), stop=datetime(2026, 10, 20, 13, 0)
    )

    desired = plan_movie_timers(
        [decision(running)],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert [(intent.action, intent.reason) for intent in desired.intents] == [
        ("skip", SKIP_TIMER_MISSING_ON_AIR)
    ]


def test_a_worse_airing_is_skipped_when_the_better_one_is_recorded() -> None:
    """Only the triggering airing is scheduled; the others say why they are not."""
    hd = epg_event(21, channel_name="Das Erste HD (AC3,deu)")
    sd = replace(epg_event(22), channel_name="Das Erste (AC3,deu)")

    desired = plan_movie_timers(
        [decision(hd), decision(sd)],
        library(library_movie(width=1280, height=720)),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(LogFacts(
            current_format=True,
            complete=True,
            errors=0,
            width=1280,
            height=720,
            duration_seconds=5280,
            multichannel=False,
            include_hits=(),
        )),
        channel_resolutions={"channel-21": 1080, "channel-22": 576},
    )

    actions = sorted((intent.action, intent.reason) for intent in desired.intents)
    assert (
        "add",
        "existing copy is stereo at 1280x720; the airing offers 1920x1080;"
        " replaces the existing copy",
    ) in actions
    assert ("skip", "another airing of this movie is the better recording") in actions


def test_a_series_without_a_marker_gets_one_cap_per_episode() -> None:
    """The recorded name carries the episode, so the cap has to count it.

    "Küchen der Welt" has no episode counter in the title; the episode lives in
    the Info line and in the file name. Grouped by title alone, the cap of two
    let two of fifteen episodes through and marked the rest as reached.
    """
    first = replace(epg_event(21), title="Küchen der Welt", subtitle="Elsass: Baeckeoffe")
    second = replace(epg_event(22), title="Küchen der Welt", subtitle="Mumbai: Bombay Duck")
    third = replace(epg_event(23), title="Küchen der Welt", subtitle="Taiwan: Cinavu")

    desired = plan_movie_timers(
        [decision(value) for value in (first, second, third)],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    actions = [intent.action for intent in desired.intents]
    assert actions.count("add") == 3, actions
    assert "max_open_timers_per_movie reached" not in [
        intent.reason for intent in desired.intents
    ]


def test_a_film_keeps_one_cap_across_its_airings() -> None:
    """The Info line is removed from the name, so the title stays the unit.

    Both airings state a different Info line for the same release year; with
    sub_exclude the generated name collapses to the title for both, exactly as
    avior-go writes it. A different year stays a different movie, as before.
    """
    first = replace(epg_event(21), subtitle="Spielfilm Deutschland 2024")
    second = replace(epg_event(22), subtitle="Spielfilm Österreich 2024")

    desired = plan_movie_timers(
        [decision(first), decision(second)],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        subtitle_excludes=("Spielfilm",),
        log_reader=reader(),
    )

    actions = [intent.action for intent in desired.intents]
    assert actions.count("add") == 1
    assert actions.count("skip") == 1


@pytest.mark.parametrize("action", ["discard", "replace"])
def test_a_worse_airing_is_not_planned_when_avior_would_discard_it(action: str) -> None:
    """A worse copy cannot replace a better one; a discarded file wastes the timer."""
    from avior_mediamanagement.avior import DuplicatePolicy

    event = epg_event(21)
    desired = plan_movie_timers(
        [decision(event)],
        library(replace(library_movie(), path=Path("/media/tv/Alles gelogen.mkv"))),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 576},
        log_reader=reader(replace(GOOD_LOG, width=1920, height=1080, multichannel=True)),
        duplicate_policy=DuplicatePolicy(lower_quality_action=action),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert "the airing offers" in desired.intents[0].reason
    assert "discarded" in desired.intents[0].reason


def test_a_worse_airing_is_planned_when_avior_keeps_it() -> None:
    """lower_quality_action = keep: the operator wants the file beside the copy."""
    from avior_mediamanagement.avior import DuplicatePolicy

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(replace(library_movie(), path=Path("/media/tv/Alles gelogen.mkv"))),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 576},
        log_reader=reader(replace(GOOD_LOG, width=1920, height=1080, multichannel=True)),
        duplicate_policy=DuplicatePolicy(lower_quality_action="keep"),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert "kept beside the existing copy" in desired.intents[0].reason


def test_a_kept_copy_at_that_quality_stops_the_next_recording() -> None:
    """The kept file covers its own tier, so the next airing is not recorded again."""
    from avior_mediamanagement.avior import DuplicatePolicy

    better = replace(
        library_movie(),
        path=Path("/media/tv/Alles gelogen.mkv"),
        width=1920,
        height=1080,
        audio_channels=(6,),
    )
    kept = replace(
        library_movie(),
        path=Path("/media/tv/FilmeHD1/Alles gelogen (720p, STEREO).mkv"),
        canonical_key="allesgelogen720pstereo",
    )
    facts = {
        "Alles gelogen.mkv": replace(
            GOOD_LOG, width=1920, height=1080, multichannel=True
        ),
        "Alles gelogen (720p, STEREO).mkv": GOOD_LOG,
    }

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(better, kept),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=lambda movie: facts[movie.path.name],
        duplicate_policy=DuplicatePolicy(lower_quality_action="keep"),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert desired.intents[0].reason == "a copy at this quality is already in the library"


def test_a_worse_airing_is_not_planned_even_when_its_log_asks_for_a_refresh() -> None:
    """The log problem cannot be fixed by recording a lower-resolution airing."""
    event = epg_event(21)
    desired = plan_movie_timers(
        [decision(event)],
        library(replace(library_movie(), path=Path("/media/tv/Alles gelogen.mkv"))),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(
            replace(GOOD_LOG, width=1920, height=1080, include_hits=("-tune hq",))
        ),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert "the airing offers" in desired.intents[0].reason


def test_existing_errors_force_a_rerecord_even_for_a_worse_airing() -> None:
    from avior_mediamanagement.avior import DuplicatePolicy

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(replace(library_movie(errors=2), path=Path("/media/tv/Alles gelogen.mkv"))),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 576},
        log_reader=reader(replace(GOOD_LOG, errors=2, width=1920, height=1080, multichannel=True)),
        duplicate_policy=DuplicatePolicy(lower_quality_action="discard"),
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1
    assert adds[0].reason == (
        "existing copy has 2 error(s) (multichannel at 1920x1080)"
    )

def test_a_tier_copy_counts_as_the_existing_recording() -> None:
    """The library keeps one file per tier; an airing must find its own tier."""
    tier = replace(
        library_movie(),
        path=Path("/media/tv/FilmeHD1/Alles gelogen (720p).mkv"),
        canonical_key="allesgelogen720p",
    )
    event = epg_event(21)

    desired = plan_movie_timers(
        [decision(event)],
        library(tier),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]
    assert desired.intents[0].reason == "an existing copy already matches at 1280x720"


def test_a_discarding_avior_stops_at_the_better_copy() -> None:
    """With discard, a second-tier log problem cannot justify a recording."""
    from avior_mediamanagement.avior import DuplicatePolicy

    better = replace(
        library_movie(),
        path=Path("/media/tv/FilmeHD3/1080/Alles gelogen.mkv"),
        width=1920,
        height=1080,
    )
    tier = replace(
        library_movie(),
        path=Path("/media/tv/FilmeHD1/Alles gelogen (720p).mkv"),
        canonical_key="allesgelogen720p",
    )
    facts = {
        "Alles gelogen.mkv": replace(GOOD_LOG, width=1920, height=1080),
        "Alles gelogen (720p).mkv": replace(GOOD_LOG, include_hits=("-tune hq",)),
    }

    def per_copy(movie):
        return facts[movie.path.name]

    for action, expected in (("keep", "add"), ("discard", "skip")):
        desired = plan_movie_timers(
            [decision(epg_event(21))],
            library(better, tier),
            timers=(),
            channels=(),
            policy=policy(1),
            quality=quality(),
            now=NOW,
            channel_resolutions={"channel-21": 720},
            log_reader=per_copy,
            duplicate_policy=DuplicatePolicy(lower_quality_action=action),
        )
        assert [intent.action for intent in desired.intents] == [expected], action


@pytest.mark.parametrize(
    "suffix",
    ["(720p, STEREO)", "(720p, 5.1)", "(1080p, STEREO)", "(1080p, 5.1)", "(720p, 2.0)"],
)
def test_every_kept_copy_form_counts_as_a_tier(suffix: str) -> None:
    """Avior-Go appends the audio layout after the resolution."""
    tier = replace(
        library_movie(),
        path=Path(f"/media/tv/FilmeHD1/Alles gelogen {suffix}.mkv"),
        canonical_key=f"allesgelogen{suffix}",
    )

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(tier),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["skip"], suffix


def test_a_year_in_parentheses_is_still_a_different_film() -> None:
    """Only quality tiers are stripped, never the year that separates two films."""
    other_year = replace(
        library_movie(),
        path=Path("/media/tv/FilmeHD/Alles gelogen (1999).mkv"),
        canonical_key="allesgelogen1999",
    )

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(other_year),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["add"]


def test_a_better_airing_is_planned_for_both_higher_quality_actions() -> None:
    from avior_mediamanagement.avior import DuplicatePolicy

    for action in ("replace", "keep"):
        desired = plan_movie_timers(
            [decision(epg_event(21))],
            library(replace(library_movie(), path=Path("/media/tv/Alles gelogen.mkv"))),
            timers=(),
            channels=(),
            policy=policy(1),
            quality=quality(),
            now=NOW,
            channel_resolutions={"channel-21": 1080},
            log_reader=reader(),
            duplicate_policy=DuplicatePolicy(higher_quality_action=action),
        )

        assert [intent.action for intent in desired.intents] == ["add"], action
        aftermath = (
            "kept beside the existing copy"
            if action == "keep"
            else "replaces the existing copy"
        )
        assert aftermath in desired.intents[0].reason, action


def test_an_equal_recording_suppresses_the_timer_whatever_the_action_says() -> None:
    from avior_mediamanagement.avior import DuplicatePolicy

    desired = plan_movie_timers(
        [decision(epg_event(21))],
        library(replace(library_movie(), path=Path("/media/tv/Alles gelogen.mkv"))),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        channel_resolutions={"channel-21": 720},
        log_reader=reader(),
        duplicate_policy=DuplicatePolicy(
            lower_quality_action="keep", higher_quality_action="keep"
        ),
    )

    assert [intent.action for intent in desired.intents] == ["skip"]


def test_the_strip_patterns_find_a_recording_under_another_name() -> None:
    """Avior-Go compares names after removing its framing prefixes."""
    from avior_mediamanagement.avior import DuplicatePolicy

    event = epg_event(21, title="Terra X - Mars")
    existing = replace(
        library_movie(),
        path=Path("/media/tv/Mars - Spielfilm Deutschland 2024.mkv"),
        canonical_key="marsspielfilmdeutschland2024",
        aliases=("Mars - Spielfilm Deutschland 2024",),
    )

    without_patterns = plan_movie_timers(
        [decision(event)],
        library(existing),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
        duplicate_policy=DuplicatePolicy(strip_patterns=()),
    )
    with_patterns = plan_movie_timers(
        [decision(event)],
        library(existing),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
        duplicate_policy=DuplicatePolicy(strip_patterns=(r"terra\s*x\s*-\s*",)),
    )

    assert [intent.action for intent in without_patterns.intents] == ["add"]
    assert [intent.action for intent in with_patterns.intents] == ["skip"]


def test_a_rule_can_ask_for_every_audio_track() -> None:
    """The global default keeps one track; a rule widens it for its broadcasts."""
    from dataclasses import replace as dataclass_replace

    event = epg_event(21)
    rule_decision = dataclass_replace(decision(event), all_audio_tracks=True)

    desired = plan_movie_timers(
        [rule_decision],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["add"]
    assert desired.intents[0].all_audio_tracks is True

    plain = plan_movie_timers(
        [decision(event)],
        library(),
        timers=(),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )
    assert plain.intents[0].all_audio_tracks is None


def test_an_mp4_copy_does_not_count_as_an_existing_recording() -> None:
    """The library holds .mp4 for searching; only .mkv stops a recording."""
    from avior_mediamanagement.planner import _existing_copies_status

    as_mp4 = replace(library_movie(), path=Path("/media/tv/FilmeHD/Alles gelogen.mp4"))
    event = epg_event(21)

    force, accepted, reason, _best, _keys = _existing_copies_status(
        [as_mp4], [event], {}, reader(), quality()
    )

    assert accepted is False
    assert force is False
    assert reason == "new matching movie"


def test_the_mkv_beside_it_still_counts() -> None:
    from avior_mediamanagement.planner import _existing_copies_status

    as_mp4 = replace(library_movie(), path=Path("/media/tv/FilmeHD/Alles gelogen.mp4"))
    as_mkv = library_movie()
    event = epg_event(21)

    _force, accepted, _reason, _best, _keys = _existing_copies_status(
        [as_mp4, as_mkv], [event], {}, reader(), quality()
    )

    assert accepted is True

def test_a_second_airing_on_the_same_day_does_not_fill_the_spare_slot() -> None:
    """Two airings on one day are the same recording twice, not a backup."""
    morning = replace(
        epg_event(21),
        start=datetime(2026, 10, 21, 14, 0),
        stop=datetime(2026, 10, 21, 15, 30),
    )
    evening = replace(
        epg_event(21),
        event_id="event-late",
        pdc="pdc-late",
        start=datetime(2026, 10, 21, 22, 45),
        stop=datetime(2026, 10, 22, 0, 15),
    )

    desired = plan_movie_timers(
        [decision(morning), decision(evening)],
        library(),
        timers=(),
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        log_reader=reader(),
    )

    adds = [intent for intent in desired.intents if intent.action == "add"]
    assert len(adds) == 1


def test_a_kept_timer_names_the_refresh_reason() -> None:
    """The row says why the recording is worth it, not that a timer exists."""
    event = epg_event(21, tags=("[5.1]",))
    timer = TimerRecord(
        timer_id="timer-21",
        guid=None,
        channel_id=event.channel_id,
        event_id=event.event_id,
        pdc=event.pdc,
        start=event.start,
        stop=event.stop,
        title=event.title,
        source="API",
        recording=False,
    )

    desired = plan_movie_timers(
        [decision(event)],
        library(library_movie()),
        timers=(timer,),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        managed_timer_ids={"timer-21"},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["keep"]
    assert desired.intents[0].copy_path == "/media/tv/FilmeHD/Alles gelogen.mkv"
    assert desired.intents[0].reason == (
        "existing copy is stereo at 1280x720; the airing offers 5.1;"
        " replaces the existing copy"
    )


def test_a_kept_timer_of_a_new_film_names_the_absence_of_a_copy() -> None:
    """Without a recording the reason cannot name a copy it replaces."""
    event = epg_event(21)
    timer = TimerRecord(
        timer_id="timer-21",
        guid=None,
        channel_id=event.channel_id,
        event_id=event.event_id,
        pdc=event.pdc,
        start=event.start,
        stop=event.stop,
        title=event.title,
        source="API",
        recording=False,
    )

    desired = plan_movie_timers(
        [decision(event)],
        library(),
        timers=(timer,),
        channels=(),
        policy=policy(1),
        quality=quality(),
        now=NOW,
        managed_timer_ids={"timer-21"},
        log_reader=reader(),
    )

    assert [intent.action for intent in desired.intents] == ["keep"]
    assert desired.intents[0].copy_path is None
    assert desired.intents[0].reason == "new matching movie"


def test_the_same_broadcast_on_two_channels_keeps_one_timer() -> None:
    """SR and SWR air the same film at the same minute - one recording is enough."""
    first = epg_event(21, channel_name="SR Fernsehen HD (AC3,deu)")
    second = replace(
        epg_event(21, channel_name="SWR BW HD (AC3,deu)"),
        channel_id="channel-sw",
        epg_id="epg-sw",
        event_id="event-sw",
        pdc="pdc-sw",
    )
    timers = (
        TimerRecord(
            timer_id="timer-sr",
            guid=None,
            channel_id=first.channel_id,
            event_id=first.event_id,
            pdc=first.pdc,
            start=first.start,
            stop=first.stop,
            title=first.title,
            source="API",
            recording=False,
        ),
        TimerRecord(
            timer_id="timer-sw",
            guid=None,
            channel_id=second.channel_id,
            event_id=second.event_id,
            pdc=second.pdc,
            start=second.start,
            stop=second.stop,
            title=second.title,
            source="API",
            recording=False,
        ),
    )

    desired = plan_movie_timers(
        [decision(first), decision(second)],
        library(),
        timers=timers,
        channels=(),
        policy=policy(2),
        quality=quality(),
        now=NOW,
        managed_timer_ids={"timer-sr", "timer-sw"},
        log_reader=reader(),
    )

    kept = [intent for intent in desired.intents if intent.action == "keep"]
    skipped = [
        intent
        for intent in desired.intents
        if intent.action == "skip" and "same broadcast" in intent.reason
    ]
    assert len(kept) == 1
    assert len(skipped) == 1
    assert skipped[0].timer_id is None
