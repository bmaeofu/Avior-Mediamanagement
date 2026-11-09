"""The channel parameter does the filtering, not the model."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from avior_mediamanagement.procedures import planned


def timer(start: str, channel: str, title: str) -> dict[str, object]:
    return {
        "start": start,
        "channel_name": channel,
        "channel_id": "id",
        "title": title,
        "subtitle": "",
        "recording": False,
    }


ROWS = [
    timer("2026-10-31T04:15:00", "ARTE HD", "Mit offenen Karten"),
    timer("2026-10-31T18:15:00", "hr-fernsehen HD", "Gartenzeit"),
    timer("2026-10-31T21:45:00", "ARTE HD", "Stadt Land Kunst"),
]


def test_a_channel_only_returns_that_channel() -> None:
    result = planned(
        ROWS,
        start_from=date(2026, 10, 31),
        start_to=date(2026, 10, 31),
        channel="arte",
    )

    assert [row["title"] for row in result["new"] + result["existing"]] == [
        "Mit offenen Karten",
        "Stadt Land Kunst",
    ]
    assert result["channel"] == "arte"


def test_without_a_channel_every_room_is_listed() -> None:
    result = planned(
        ROWS,
        start_from=date(2026, 10, 31),
        start_to=date(2026, 10, 31),
    )

    assert result["count"] == 3


def test_a_channel_that_does_not_exist_returns_nothing() -> None:
    result = planned(
        ROWS,
        start_from=date(2026, 10, 31),
        start_to=date(2026, 10, 31),
        channel="tele 5",
    )

    assert result["count"] == 0
    assert result["new"] + result["existing"] == []


def test_a_title_filter_keeps_the_series_and_drops_the_rest() -> None:
    rows = ROWS + [
        timer("2026-10-31T20:13:00", "WDR HD Köln", "Kommissar Van der Valk - Freiheit in Amsterdam"),
    ]

    result = planned(
        rows,
        start_from=date(2026, 10, 31),
        start_to=date(2026, 10, 31),
        query="van der valk",
    )

    assert [row["title"] for row in result["new"] + result["existing"]] == [
        "Kommissar Van der Valk - Freiheit in Amsterdam"
    ]
    assert result["query"] == "van der valk"


def test_a_genre_that_matches_nothing_is_dropped_not_answered_with_nothing() -> None:
    """Neither the Info line nor the title names a genre, so it cannot filter."""
    rows = [
        {
            **timer("2026-11-24T22:15:00", "WDR HD Köln", "Van der Valk - Freiheit"),
            "subtitle": "Freiheit in Amsterdam",
        }
    ]

    result = planned(
        rows,
        start_from=date(2026, 11, 24),
        start_to=date(2026, 11, 24),
        query="van der valk",
        kind="krimi",
    )

    assert result["count"] == 1
    assert result["kind_ignored"] is True
    assert "dropped" in str(result["hint"])


def test_a_crime_series_is_recognised_by_its_name_without_an_info_line() -> None:
    """The Info line is often empty; "Kommissar" names the genre on its own."""
    rows = [
        {
            **timer(
                "2026-11-24T22:15:00",
                "WDR HD Köln",
                "Kommissar Van der Valk - Freiheit in Amsterdam",
            ),
            "subtitle": "Freiheit in Amsterdam",
        },
        {
            **timer("2026-11-24T20:15:00", "WDR HD Köln", "Terra X"),
            "subtitle": "Dokumentation",
        },
    ]

    result = planned(
        rows,
        start_from=date(2026, 11, 24),
        start_to=date(2026, 11, 24),
        kind="krimi",
    )

    assert [row["title"] for row in result["new"] + result["existing"]] == [
        "Kommissar Van der Valk - Freiheit in Amsterdam"
    ]
    assert "kind_ignored" not in result


def test_a_genre_that_matches_is_kept() -> None:
    rows = [
        {
            **timer("2026-11-24T22:15:00", "WDR HD Köln", "Kommissar Van der Valk"),
            "subtitle": "Krimireihe",
        },
        {
            **timer("2026-11-24T20:15:00", "WDR HD Köln", "Terra X"),
            "subtitle": "Dokumentation",
        },
    ]

    result = planned(
        rows,
        start_from=date(2026, 11, 24),
        start_to=date(2026, 11, 24),
        kind="krimi",
    )

    assert [row["title"] for row in result["new"] + result["existing"]] == ["Kommissar Van der Valk"]
    assert "kind_ignored" not in result


def test_an_airing_takes_the_genre_of_its_recorded_series() -> None:
    """The Info line is often empty; the library already knows the series."""
    rows = [
        {
            **timer("2026-11-24T22:15:00", "WDR HD Köln", "Terra X"),
            "subtitle": "Rätsel der Antike",
        },
        {
            **timer("2026-11-24T20:15:00", "WDR HD Köln", "Löwenzahn"),
            "subtitle": "Der Regenwurm",
        },
    ]

    result = planned(
        rows,
        start_from=date(2026, 11, 24),
        start_to=date(2026, 11, 24),
        kind="doku",
        genres_by_series={"terra x": "doku"},
    )

    assert [row["title"] for row in result["new"] + result["existing"]] == ["Terra X"]
    assert "kind_ignored" not in result


def test_without_the_series_genre_the_filter_still_reports_its_gap() -> None:
    rows = [
        {
            **timer("2026-11-24T22:15:00", "WDR HD Köln", "Rätsel der Antike"),
            "subtitle": "Teil 2",
        }
    ]

    result = planned(
        rows,
        start_from=date(2026, 11, 24),
        start_to=date(2026, 11, 24),
        kind="doku",
        genres_by_series={},
    )

    assert result["count"] == 1
    assert result["kind_ignored"] is True


def test_a_planned_row_says_whether_the_film_is_already_recorded() -> None:
    """"Which of these are new" must come from one call, not from arithmetic."""
    from datetime import datetime

    from avior_mediamanagement.library import MovieFile

    rows = [
        timer("2026-11-01T20:13:00", "BR HD", "Rebecca"),
        timer("2026-11-01T22:13:00", "BR HD", "Ein ganz neuer Film"),
    ]
    movie = MovieFile(
        path=Path("/media/tv/FilmeHD/Rebecca.mkv"),
        canonical_key="rebecca",
        aliases=(),
        year=1940,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line=None,
    )

    result = planned(
        rows,
        start_from=date(2026, 11, 1),
        start_to=date(2026, 11, 1),
        library=[movie],
    )

    by_title = {row["title"]: row for row in result["new"] + result["existing"]}
    assert by_title["Rebecca"]["in_library"] is True
    assert by_title["Rebecca"]["existing"].endswith("Rebecca.mkv")
    assert by_title["Ein ganz neuer Film"]["in_library"] is False
    assert result["in_library_count"] == 1
    assert result["new_count"] == 1
    assert [row["title"] for row in result["new"]] == ["Ein ganz neuer Film"]
    assert [row["title"] for row in result["existing"]] == ["Rebecca"]
