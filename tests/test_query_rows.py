from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from avior_mediamanagement import procedures
from avior_mediamanagement.domain import EpgEvent
from avior_mediamanagement.library import MovieFile


def _movie(stem: str, *, modified: float = 1_700_000_000.0) -> MovieFile:
    return MovieFile(
        path=Path(f"/media/tv/{stem}.mkv"),
        canonical_key=stem.casefold(),
        aliases=(),
        year=1999,
        log_status="ok",
        metadata=None,
        duration_seconds=5400.0,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2, 6),
        modified=modified,
    )


def test_library_rows_publish_the_scanned_fields(tmp_path: Path) -> None:
    movie = _movie("Babylon Berlin", modified=1_700_000_000.0)
    metadata = {
        movie.path.as_posix(): {
            "video_mtime": movie.modified,
            "year": 2017,
            "genre": "Krimi",
            "duration_minutes": 45,
            "recorded_at": "2026-11-20T19:38:00",
        }
    }
    rows = procedures.library_query_rows([movie], metadata)
    assert rows == [
        {
            "title": "Babylon Berlin",
            "path": movie.path.as_posix(),
            "year": 2017,
            "genre": "Krimi",
            "log_status": "ok",
            "width": 1920,
            "height": 1080,
            "audio_channels": 6,
            "duration_minutes": 45,
            "recorded_at": "2026-11-20T19:38:00",
            "modified": datetime.fromtimestamp(movie.modified).isoformat(timespec="minutes"),
        }
    ]


def test_library_rows_fall_back_to_the_file_fields() -> None:
    movie = _movie("Ohne NFO")
    row = procedures.library_query_rows([movie], {})[0]
    assert row["year"] == 1999
    assert row["duration_minutes"] == 90
    assert row["recorded_at"] is None
    assert row["audio_channels"] == 6


def test_epg_rows_skip_entries_without_an_event() -> None:
    start = datetime(2026, 12, 6, 20, 15)
    event = EpgEvent(
        channel_id="channel-1",
        epg_id="epg-1",
        event_id="event-1",
        pdc="pdc-1",
        start=start,
        stop=start + timedelta(minutes=90),
        title="Tatort",
        subtitle="Der Herr des Waldes",
        description="",
        content_code=16,
        technical_tags=(),
        channel_name="Das Erste HD",
    )
    rows = procedures.epg_query_rows(
        [
            {
                "event": event,
                "action": "include",
                "reason": "rule matched",
                "timer_action": "add",
                "timer_reason": "new matching movie",
                "is_series": True,
            },
            {"event": {"title": "kein Ereignis"}, "action": "include"},
        ]
    )
    assert len(rows) == 1
    assert rows[0]["title"] == "Tatort"
    assert rows[0]["channel"] == "Das Erste HD"
    assert rows[0]["start"] == "2026-12-06T20:15"
    assert rows[0]["timer_action"] == "add"
    assert rows[0]["is_series"] is True


def test_timer_rows_mark_the_library_copy() -> None:
    timers = [
        {
            "title": "Tatort",
            "subtitle": "Der Herr des Waldes",
            "channel_name": "Das Erste HD",
            "start": "2026-12-06T20:15",
            "stop": "2026-12-06T21:45",
            "runtime_minutes": 90,
            "reason": "new matching movie",
            "status": "managed",
        },
        {
            "title": "Unbekannt",
            "channel_id": "channel-2",
            "start": "2026-12-07T20:15",
        },
    ]
    rows = procedures.timer_query_rows(timers, [_movie("Tatort")], None)
    assert rows[0]["in_library"] is True
    assert rows[0]["channel"] == "Das Erste HD"
    assert rows[1]["in_library"] is False
    assert rows[1]["channel"] == "channel-2"
    assert rows[1]["stop"] == ""
