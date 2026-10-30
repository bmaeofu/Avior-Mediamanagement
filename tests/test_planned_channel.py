"""The channel parameter does the filtering, not the model."""

from __future__ import annotations

from datetime import date

from dvbviewer_timer.procedures import planned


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

    assert [row["title"] for row in result["timers"]] == [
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
    assert result["timers"] == []
