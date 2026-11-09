from __future__ import annotations

from datetime import datetime, timedelta

from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.epg_store import EpgStore


def event(start: datetime, title: str = "Testfilm") -> EpgEvent:
    return EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=start,
        stop=start + timedelta(minutes=90),
        title=title,
        subtitle="Spielfilm Deutschland 2024",
        description="Beschreibung\n[16:9] [5.1]",
        content_code=16,
        technical_tags=("[16:9]", "[5.1]"),
        channel_name="Das Erste HD",
    )


def test_store_roundtrips_an_event(tmp_path) -> None:
    store = EpgStore(tmp_path / "epg.sqlite")
    now = datetime(2026, 10, 22, 12, 0)
    store.replace([event(now + timedelta(hours=2))], now)

    stored = store.events(now)

    assert len(stored) == 1
    restored = stored[0]
    assert restored.title == "Testfilm"
    assert restored.content_code == 16
    assert restored.technical_tags == ("[16:9]", "[5.1]")
    assert restored.start == now + timedelta(hours=2)


def test_store_records_the_refresh_timestamp(tmp_path) -> None:
    store = EpgStore(tmp_path / "epg.sqlite")
    now = datetime(2026, 10, 22, 12, 0)

    assert store.last_refresh() is None
    store.replace([event(now + timedelta(hours=1))], now)
    assert store.last_refresh() == now


def test_store_replaces_the_previous_snapshot(tmp_path) -> None:
    store = EpgStore(tmp_path / "epg.sqlite")
    now = datetime(2026, 10, 22, 12, 0)

    store.replace([event(now + timedelta(hours=2), "Alt")], now)
    store.replace([event(now + timedelta(hours=3), "Neu")], now)

    stored = store.events(now)
    assert [e.title for e in stored] == ["Neu"]
    assert store.count() == 1


def test_store_never_returns_events_that_have_ended(tmp_path) -> None:
    """A stale snapshot must not schedule a recording from a past schedule."""
    store = EpgStore(tmp_path / "epg.sqlite")
    refreshed = datetime(2026, 10, 20, 12, 0)
    store.replace(
        [
            event(refreshed + timedelta(hours=1), "Vorbei"),
            event(refreshed + timedelta(days=3), "Zukunft"),
        ],
        refreshed,
    )

    stored = store.events(datetime(2026, 10, 21, 12, 0))

    assert [e.title for e in stored] == ["Zukunft"]


def test_store_can_filter_by_channel(tmp_path) -> None:
    store = EpgStore(tmp_path / "epg.sqlite")
    now = datetime(2026, 10, 22, 12, 0)
    store.replace([event(now + timedelta(hours=2))], now)

    assert store.events(now, channel_ids={"channel-1"})
    assert store.events(now, channel_ids={"other"}) == []
