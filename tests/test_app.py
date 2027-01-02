from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml
from avior_mediamanagement.config import LlmConfig

pytestmark = pytest.mark.slow
from avior_mediamanagement.registry import ManagedTimer, TimerOperation, timer_signature
from avior_mediamanagement.avior import AviorMongoError

from avior_mediamanagement.domain import Channel, Decision, EpgEvent, TimerRecord
from avior_mediamanagement.dvbms import DvbmsError
from avior_mediamanagement.library import (
    LibraryIndex,
    MovieFile,
    build_index,
    index_entry,
    normalize_title,
)
from avior_mediamanagement.rules import canonical_movie_key
from avior_mediamanagement.log_metadata import LogFacts, RecordingMetadata
from avior_mediamanagement.app import TimerApplication
from avior_mediamanagement.app import _apply_library_series
from avior_mediamanagement.app import _apply_series_inclusion
from avior_mediamanagement.app import _pending_content_genres
from avior_mediamanagement.app import create_app as _app_factory
from avior_mediamanagement.app import deploy_hash, library_version


def test_the_deploy_marker_comes_from_the_tree_not_the_build_argument(
    monkeypatch,
) -> None:
    """A stale build context must show its real commit, not the pushed one."""
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(
        app_module, "_git_commit", lambda: "0123456789abcdef0123456789abcdef01234567"
    )
    info = app_module.deploy_info({"AVIOR_DEPLOY_SHA": "fedcba9876543210fedcba9876543210fedcba98"})

    assert info["deploy"] == "0123456789"
    assert info["deploy_full"] == "0123456789abcdef0123456789abcdef01234567"
    assert info["deploy_source"] == "git"
    assert info["deploy_mismatch"] is True
    assert info["deploy_env"] == "fedcba9876543210fedcba9876543210fedcba98"


def test_the_deploy_marker_reads_the_baked_commit(tmp_path: Path, monkeypatch) -> None:
    """Without a .git the image's file answers; the build wrote it from the tree."""
    from avior_mediamanagement import app as app_module

    deploy_file = tmp_path / ".deploy-sha"
    deploy_file.write_text("c3105d99b0f00d1234", encoding="utf-8")
    monkeypatch.setattr(app_module, "_git_commit", lambda: None)
    monkeypatch.setattr(app_module, "_DEPLOY_FILES", (deploy_file,))

    assert app_module.deploy_hash({}) == "c3105d99b0"


def test_the_deploy_marker_falls_back_to_the_package_hash(monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_git_commit", lambda: None)
    monkeypatch.setattr(app_module, "_DEPLOY_FILES", ())

    marker = deploy_hash({})

    assert len(marker) == 10
    assert all(character in "0123456789abcdef" for character in marker)


def test_the_library_version_reads_the_built_pin(tmp_path: Path, monkeypatch) -> None:
    """The build writes the pinned release; it wins over a stale __version__."""
    from avior_mediamanagement import app as app_module

    pinned = tmp_path / ".deploy-lib"
    pinned.write_text("v1.0.81", encoding="utf-8")
    monkeypatch.setattr(app_module, "_LIBRARY_FILES", (pinned,))
    monkeypatch.setattr(app_module, "_MOVIE_LIBRARY_VERSION", "1.0.79")
    index = tmp_path / "library-index.json"
    index.write_text('{"version": "4f3a9c1d22", "movies": []}', encoding="utf-8")

    assert library_version(index) == "v1.0.81"


def test_the_library_version_is_the_movie_library_package(tmp_path: Path, monkeypatch) -> None:
    """Without a build pin, the installed movie_nfo_lib's own version answers."""
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LIBRARY_FILES", (tmp_path / "missing-lib",))
    monkeypatch.setattr(app_module, "_MOVIE_LIBRARY_VERSION", "1.0.80")
    index = tmp_path / "library-index.json"
    index.write_text(
        '{"version": "4f3a9c1d22", "scanned_at": "2026-11-30T13:44:05+01:00", "movies": []}',
        encoding="utf-8",
    )

    assert library_version(index) == "1.0.80"
    assert library_version(tmp_path / "missing.json") == "1.0.80"


def test_without_a_package_version_the_index_hash_answers(tmp_path: Path, monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LIBRARY_FILES", (tmp_path / "missing-lib",))
    monkeypatch.setattr(app_module, "_MOVIE_LIBRARY_VERSION", "")
    index = tmp_path / "library-index.json"
    index.write_text(
        '{"version": "4f3a9c1d22", "scanned_at": "2026-11-30T13:44:05+01:00", "movies": []}',
        encoding="utf-8",
    )

    assert library_version(index) == "4f3a9c1d22"
    assert library_version(tmp_path / "missing.json") == ""


def test_an_index_without_a_version_falls_back_to_the_scan_time(tmp_path: Path, monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LIBRARY_FILES", (tmp_path / "missing-lib",))
    monkeypatch.setattr(app_module, "_MOVIE_LIBRARY_VERSION", "")
    index = tmp_path / "library-index.json"
    index.write_text(
        '{"scanned_at": "2026-11-30T13:44:05+01:00", "movies": []}', encoding="utf-8"
    )

    assert library_version(index) == "2026-11-30 13:44"


def app_factory(*args, **kwargs):
    """The app without the login gate; the auth tests switch it on themselves."""
    kwargs.setdefault("require_auth", False)
    return _app_factory(*args, **kwargs)


class FakeDvbms:
    def __init__(self) -> None:
        self.epg_reads = 0
        self.channel = Channel("channel-1", "epg-1", "ZDF HD (AC3,deu)")
        start = datetime.now().replace(second=0, microsecond=0) + timedelta(days=1)
        self.event = EpgEvent(
            channel_id=self.channel.channel_id,
            epg_id=self.channel.epg_id,
            event_id="event-1",
            pdc="pdc-1",
            start=start,
            stop=start + timedelta(minutes=90),
            title="Alles gelogen",
            subtitle="Spielfilm Deutschland 2024",
            description="Eine Familienkomödie.",
            content_code=16,
            technical_tags=("[16:9]",),
            channel_name=self.channel.name,
        )
        self.timers: list[TimerRecord] = []
        self.add_calls = 0
        self.closed = False

    async def get_channels(self, *groups: str):
        # Every group is read; the fake holds one channel and answers for all.
        return [self.channel]

    async def get_epg(self, _channel: Channel):
        self.epg_reads += 1
        return [self.event]

    async def get_timers(self):
        return list(self.timers)

    async def add_timer(self, event: EpgEvent, _options):
        self.add_calls += 1
        self.timers.append(
            TimerRecord(
                timer_id=str(100 + self.add_calls),
                guid=f"{{guid-{self.add_calls}}}",
                channel_id=event.channel_id,
                event_id=event.event_id,
                pdc=event.pdc,
                start=event.start,
                stop=event.stop,
                title=event.title,
                source=None,
                recording=False,
            )
        )

    async def edit_timer(self, timer_id: str, event: EpgEvent, _options):
        self.timers = [
            TimerRecord(
                timer_id=timer_id,
                guid=f"{{guid-{timer_id}}}",
                channel_id=event.channel_id,
                event_id=event.event_id,
                pdc=event.pdc,
                start=event.start,
                stop=event.stop,
                title=event.title,
                source=None,
                recording=False,
            )
            if timer.timer_id == timer_id else timer
            for timer in self.timers
        ]

    async def delete_timer(self, timer_id: str):
        self.timers = [timer for timer in self.timers if timer.timer_id != timer_id]

    async def close(self):
        self.closed = True


class FakeAviorDb:
    def __init__(
        self,
        name_excludes=(),
        subtitle_excludes=(),
        log_includes=(),
        log_excludes=(),
        error: Exception | None = None,
    ) -> None:
        self.name_excludes = tuple(name_excludes)
        self.subtitle_excludes = tuple(subtitle_excludes)
        self.log_includes = tuple(log_includes)
        self.log_excludes = tuple(log_excludes)
        self.error = error
        self.calls = 0
        self.closed = False

    def get_filename_exclusions(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.name_excludes, self.subtitle_excludes

    def get_log_includes(self):
        if self.error:
            raise self.error
        return self.log_includes

    def get_log_excludes(self):
        if self.error:
            raise self.error
        return self.log_excludes

    def get_duplicate_policy(self):
        from avior_mediamanagement.avior import DuplicatePolicy

        if self.error:
            raise self.error
        return getattr(self, "duplicate_policy", None) or DuplicatePolicy()

    def close(self):
        self.closed = True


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


def create_app(*args, **kwargs):
    kwargs.setdefault("avior_db", FakeAviorDb())
    # The tests exercise the endpoints, not the login; the auth tests build their
    # own app with require_auth=True.
    kwargs.setdefault("require_auth", False)
    # The scan is name-only; tests that do not care about the recording log get
    # a healthy one so the quality rules stay out of the way.
    kwargs.setdefault("log_reader", lambda movie: GOOD_LOG)
    return app_factory(*args, **kwargs)


def write_config(
    path: Path, film_rules=None, schedule_at=None, search_paths=None, metadata=None
) -> None:
    data = {
        "server": {"base_url": "http://dvbms:8089"},
        "avior_go": {"mongo_url": "mongodb://192.168.178.75:27017", "database": "Avior"},
        "media": {"search_paths": search_paths or ["/media/tv", "/media/transcoded"]},
        "channels": [{"channel_id": "channel-1", "epg_id": "epg-1", "name": "ZDF HD (AC3,deu)"}],
        "film_rules": film_rules if film_rules is not None else [
            {
                "id": "feature-films",
                "decision": "include",
                "mode": "any",
                "conditions": [
                    {"field": "subtitle", "operator": "contains", "value": "Spielfilm"}
                ],
            }
        ],
        "quality": {
            "resolution_min_improvement_percent": 20,
            "audio_accuracy": "medium",
        },
        "timer": {
            "max_open_timers_per_movie": 2,
            "pre_minutes": 2,
            "post_minutes": 2,
            "recording_folder": "Auto",
            "recording_format": 2,
            "priority": 50,
            "after_process": "avior_transcode",
            "reconciliation_interval_seconds": 300,
            "schedule_at": schedule_at,
        },
        "llm": {"enabled": False},
        "metadata": metadata or {"probe_window": {"enabled": False}},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def empty_library(roots, **_kwargs):
    return LibraryIndex((), {}, (), tuple(str(root) for root in roots))


def test_rescan_reads_the_roots_with_the_default_scanner(tmp_path: Path) -> None:
    """The rescan calls the real scanner: its cache is a plain directory map.

    A stale attribute name here only shows up at runtime, because every other
    test injects a scanner that swallows its arguments.
    """
    media = tmp_path / "media" / "tv"
    media.mkdir(parents=True)
    (media / "Ein Film.mkv").write_bytes(b"\0" * 16)

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                # The roots come with the request, so the test does not need a
                # share below /media - the scanner itself stays the real one.
                return await web.post("/api/library/rescan", json={"roots": [str(media)]})

    result = asyncio.run(run())

    assert result.status_code == 200
    assert result.json()["movies"] == 1


def test_full_library_scan_queues_sidecar_metadata_in_background(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    video = media / "Film.mkv"
    video.write_bytes(b"video")
    video.with_suffix(".txt").write_text(
        "[0]\nDate=20.11.2026\nTime=19:38:00\n"
        "Info=Dokumentation\nDescription=Deutschland 2019|Sendungstext\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)
    service = app.state.timer_service

    async def run() -> None:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                response = await web.post("/api/library/rescan", json={"roots": [str(media)]})
                assert response.status_code == 200
                for _ in range(500):
                    processed, total = service.library_metadata_worker.progress
                    if processed == total == 1:
                        break
                    await asyncio.sleep(0.01)
                else:
                    raise AssertionError(
                        f"metadata indexing stalled at {service.library_metadata_worker.progress}"
                    )

    asyncio.run(run())
    saved = service.library_metadata.get(video.as_posix(), video.stat().st_mtime)

    assert saved is not None
    assert saved["recorded_at"] == "2026-11-20T19:38:00"
    assert saved["year"] == 2019
    assert saved["info_line"] == "Dokumentation"


def test_app_start_keeps_missing_metadata_pending_until_rescan(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    cached_path = media / "Cached.mkv"
    cached_path.write_bytes(b"video")
    cached = index_entry(cached_path, modified=cached_path.stat().st_mtime)
    missing_path = media / "Missing.mkv"
    missing_path.write_bytes(b"video")
    missing = index_entry(missing_path, modified=missing_path.stat().st_mtime)
    library = build_index(
        (cached, missing),
        scanned_roots=(str(media),),
        root_counts={str(media): 2},
    )
    config_path = tmp_path / "config.yaml"
    state_path = tmp_path / "state"
    write_config(config_path)
    initial = create_app(
        config_path,
        state_path,
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    initial_service = initial.state.timer_service
    asyncio.run(initial_service._save_library(library))
    initial_service.library_metadata.upsert_batch(
        [
            {
                "path": cached.path.as_posix(),
                "video_mtime": cached.modified,
                "genre": "saved",
                "series_name": "",
                "series_name_source": "",
            }
        ]
    )

    restarted = create_app(
        config_path,
        state_path,
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = restarted.state.timer_service
    worker = service.library_metadata_worker
    extracted: list[str] = []
    original_extractor = worker.extractor

    def extract(recording):
        extracted.append(recording.path.stem)
        return original_extractor(recording)

    worker.extractor = extract

    async def run() -> None:
        async with restarted.router.lifespan_context(restarted):
            for _ in range(500):
                if worker.pending or worker.complete:
                    break
                await asyncio.sleep(0.01)
            assert worker.pending
            assert extracted == []
            assert worker.rows[cached.path.as_posix()]["genre"] == "saved"
            await service.reconcile_once(scan_library=False)
            assert worker.pending
            assert extracted == []
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=restarted), base_url="http://test"
            ) as web:
                before_rescan = await web.get("/api/library")
                assert before_rescan.json()["metadata_index"]["pending"] is True
                assert before_rescan.json()["metadata_index"]["running"] is False
                response = await web.post("/api/library/rescan", json={"roots": [str(media)]})
                assert response.status_code == 200
            for _ in range(500):
                if worker.complete:
                    break
                await asyncio.sleep(0.01)
            assert worker.complete

    asyncio.run(run())
    assert extracted == ["Missing"]

def test_full_reconciliation_enriches_sidecars(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    video = media / "Film.mkv"
    video.write_bytes(b"video")
    video.with_suffix(".txt").write_text(
        "[0]\nDate=20.11.2026\nTime=19:38:00\nInfo=Dokumentation\n",
        encoding="utf-8",
    )
    recording = index_entry(video, modified=video.stat().st_mtime)
    library = build_index(
        (recording,),
        scanned_roots=(str(media),),
        root_counts={str(media): 1},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    worker = service.library_metadata_worker

    async def run() -> None:
        async with app.router.lifespan_context(app):
            await service.reconcile_once()
            for _ in range(500):
                if worker.complete and worker.progress == (1, 1):
                    break
                await asyncio.sleep(0.01)
            assert worker.complete

    asyncio.run(run())
    saved = service.library_metadata.get(video.as_posix(), video.stat().st_mtime)
    assert saved is not None
    assert saved["recorded_at"] == "2026-11-20T19:38:00"



def test_library_scrape_discrepancies_threshold_and_admin(tmp_path: Path) -> None:
    import json

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        start_scheduler=False,
    )
    service = app.state.timer_service
    rows = [
        # name, nfo_year, txt_year, nfo_runtime, video_runtime, score,
        # status, year_diff, plot_sim, score_type
        ("a", 1903, 1999, 12, 90, 12.5, "Check nfo file (year_difference=3)", 3, 0.8, "base"),
        ("b", 2000, 1999, 90, 90, 10.0, "nfo file ok", None, 0.0, "base"),
        ("c", 2001, 1999, 90, 90, 10.0, "", None, 0.0, "base"),
        ("d", 1903, None, 90, 90, 10.0, "check nfo file (plot is empty or too short)", None, 0.0, "base"),
        ("e", None, 1999, 90, 90, 10.0, "Check nfo file (score=10.00 Threshold 12.0)", None, 0.9, "plot"),
        ("f", 1999, 1999, 90, 60, 8.0, "Check nfo file (runtime)", 0, 0.95, "plot"),
        ("g", 1999, 1999, 90, 80, 8.0, "nfo file ok", None, 0.95, "plot"),
        ("h", 1903, 1999, 12, 90, None, "Check nfo file (year_difference=3)", 3, None, None),
    ]
    service.library_metadata.upsert_batch(
        [
            {
                "path": f"/media/tv/Film {name}.mkv",
                "video_mtime": 1.0,
                "year": nfo_year or txt_year,
                "nfo_year": nfo_year,
                "txt_year": txt_year,
                "nfo_runtime": nfo_runtime,
                "txt_runtime": video_runtime,
                "video_runtime": video_runtime,
                "nfo_score": score,
                "nfo_status": status,
                "year_diff": year_diff,
                "plot_sim_score": plot_sim,
                "nfo_score_type": score_type,
                "info_line": None,
                "nfo_recommendation": {"a": "fits", "d": "mismatch", "h": "fits"}.get(name),
                "tmdb_id": None,
                "genre": None,
                "content_genres": '["Action", "Drama"]' if name == "a" else None,
                "resolution": None,
                "log_status": "current",
            }
            for (
                name,
                nfo_year,
                txt_year,
                nfo_runtime,
                video_runtime,
                score,
                status,
                year_diff,
                plot_sim,
                score_type,
            ) in rows
        ]
    )
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        assert client.get("/api/library/scrape-discrepancies").status_code == 401
        client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        result = client.get("/api/library/scrape-discrepancies").json()
        assert result["total"] == 5
        assert [row["path"] for row in result["rows"]] == [
            "/media/tv/Film a.mkv",
            "/media/tv/Film d.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
            "/media/tv/Film h.mkv",
        ]
        assert result["rows"][0]["nfo_score"] == 12.5
        assert result["rows"][0]["runtime_diff"] == -78
        assert result["rows"][0]["content_genres"] == ["Action", "Drama"]
        assert result["rows"][4]["content_genres"] == []
        for verdict, expected in (("fits", ["a", "h"]), ("mismatch", ["d"]), ("missing", ["e", "f"])):
            filtered = client.get(
                "/api/library/scrape-discrepancies",
                params={"filters": json.dumps({"nfo_recommendation": verdict}), "limit": 1},
            ).json()
            assert filtered["total"] == len(expected)
            assert filtered["rows"][0]["path"] == f"/media/tv/Film {expected[0]}.mkv"
        desc = client.get(
            "/api/library/scrape-discrepancies",
            params={"sort": "nfo_score", "order": "desc"},
        ).json()
        # Missing values sort last in both directions.
        assert [row["path"] for row in desc["rows"]] == [
            "/media/tv/Film a.mkv",
            "/media/tv/Film d.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
            "/media/tv/Film h.mkv",
        ]
        asc = client.get(
            "/api/library/scrape-discrepancies",
            params={"sort": "nfo_score", "order": "asc"},
        ).json()
        assert [row["path"] for row in asc["rows"]] == [
            "/media/tv/Film f.mkv",
            "/media/tv/Film d.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film a.mkv",
            "/media/tv/Film h.mkv",
        ]
        rooted = client.get(
            "/api/library/scrape-discrepancies", params={"root": "/media/tv/Film f"}
        ).json()
        assert rooted["total"] == 1
        assert rooted["rows"][0]["path"] == "/media/tv/Film f.mkv"
        by_title = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"title": "film d"}'},
        ).json()
        assert by_title["total"] == 1
        assert [row["path"] for row in by_title["rows"]] == ["/media/tv/Film d.mkv"]
        directory_only = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"title": "tv"}'},
        ).json()
        assert directory_only["total"] == 0

        filtered = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"nfo_year": "1903"}'},
        ).json()
        assert [row["path"] for row in filtered["rows"]] == [
            "/media/tv/Film a.mkv",
            "/media/tv/Film d.mkv",
            "/media/tv/Film h.mkv",
        ]
        assert "video_runtime" in filtered["rows"][0]
        year_diff = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"year_diff": ">0"}'},
        ).json()
        assert [row["path"] for row in year_diff["rows"]] == [
            "/media/tv/Film a.mkv",
            "/media/tv/Film h.mkv",
        ]
        plot = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"plot_sim_score": ">=0.8"}'},
        ).json()
        assert [row["path"] for row in plot["rows"]] == [
            "/media/tv/Film a.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
        ]
        score_type = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"nfo_score_type": "plot"}'},
        ).json()
        assert [row["path"] for row in score_type["rows"]] == [
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
        ]
        low = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"nfo_score": "<12"}'},
        ).json()
        assert [row["path"] for row in low["rows"]] == [
            "/media/tv/Film d.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
        ]
        runtime = client.get(
            "/api/library/scrape-discrepancies",
            params={"filters": '{"runtime_diff": ">=0"}'},
        ).json()
        assert [row["path"] for row in runtime["rows"]] == [
            "/media/tv/Film d.mkv",
            "/media/tv/Film e.mkv",
            "/media/tv/Film f.mkv",
        ]


def _dedup_api(monkeypatch, action: str, movie: Path) -> None:
    monkeypatch.setenv("AVIOR_DEDUP_URL", "http://dedup:8642/")
    monkeypatch.setenv("AVIOR_DEDUP_API_TOKEN", "test-token")
    path = movie.as_posix()

    def handle_request(_transport, request):
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.method == "POST":
            assert str(request.url) == "http://dedup:8642/api/selection/jobs"
            assert json.loads(request.content) == {"action": action, "paths": [path]}
            return httpx.Response(200, json={"job_id": "42"})
        assert request.method == "GET"
        assert str(request.url) == "http://dedup:8642/api/selection/jobs/42"
        movie.with_suffix(".nfo").write_text("<movie><year>2001</year></movie>", encoding="utf-8")
        return httpx.Response(200, json={
            "running": False, "total": 1, "done": 1, "ok": 1, "failed": 0,
            "current": None, "error": None,
            "results": [{"ok": True, "path": path, "tmdb_id": 42}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_request)


_SCRAPE = "/api/library/scrape-discrepancies"


@pytest.fixture
def manual_scrape(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service
    service.environment = {"AVIOR_DEDUP_URL": "http://dedup/", "AVIOR_DEDUP_API_TOKEN": "token"}
    calls = []
    status = {}
    path, other = _indexed_movies(service, tmp_path, ["Alpha", "Beta"])

    def respond(_transport, request):
        assert request.headers["Authorization"] == "Bearer token"
        data = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, data))
        if "reject" in status:
            return httpx.Response(status["reject"], json={"detail": "http://dedup/private"})
        if request.url.path == "/api/selection/candidates":
            return httpx.Response(202, json={"session": "preview-1"})
        if request.url.path == "/api/selection/candidates/preview-1":
            if request.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={
                "session": "preview-1", "path": path, "running": False, "stage": "done",
                "error": None, "warnings": [], "source": "txt", "source_year": 2020,
                "recording_title": "Alpha", "recording_info": None, "recording_plot": None,
                "view": "titles", "has_more": False, "has_unassessed": False, "candidates": [{
                    "id": "episode:56", "kind": "episode", "title": "Alpha", "original_title": None,
                    "year": 2021, "runtime": 48, "plot": None, "countries": [], "cast": [],
                    "tmdb_id": 55, "imdb_id": None, "series_title": "Alpha", "season": 1,
                    "episode": 2, "seasons": [], "score": 9.0, "plot_sim_score": 0.82,
                    "fit": 74, "reason": "Titel passt.",
                }],
                **status,
            })
        if request.url.path == "/api/selection/jobs":
            return httpx.Response(201, json={"job_id": "remote-1"})
        assert request.url.path == "/api/selection/jobs/remote-1"
        Path(path).with_suffix(".nfo").write_text(
            '<episodedetails><year>2021</year><runtime>48</runtime>'
            '<uniqueid type="tmdb_episode">56</uniqueid><tmdb_series_id>77</tmdb_series_id>'
            '<avior_manual_match>true</avior_manual_match><nfostatus>nfo file ok</nfostatus>'
            '<ratings><rating name="imdb"><value>7.5</value><votes>44</votes></rating></ratings>'
            '</episodedetails>', encoding="utf-8",
        )
        return httpx.Response(200, json={
            "running": False, "total": 1, "done": 1, "ok": 1, "failed": 0,
            "current": None, "error": None, "results": [{"path": path, "ok": True}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        yield client, app, path, other, calls, status


def _manual_preview(client, path):
    response = client.post(_SCRAPE + "/candidates", json={"op": "search", "path": path})
    assert response.status_code == 202
    return response.json()["session"]


def test_manual_scrape_preview_ownership_and_admin(manual_scrape):
    client, app, path, other, calls, status = manual_scrape
    url = _SCRAPE + "/candidates"
    assert client.post(url, json={"op": "search", "path": "/outside"}).status_code == 404
    assert client.post(url, json={"op": "search", "path": path, "url": "bad"}).status_code == 422
    assert not calls
    session = _manual_preview(client, path)
    follow = {"op": "episodes", "series_id": "series:5", "season": 0, "session": session, "path": path}
    assert client.post(url, json=follow).status_code == 202
    assert calls[-1] == ("POST", "/api/selection/candidates", follow)
    preview = client.get(f"{url}/{session}").json()
    assert preview["source_year"] == 2020 and preview["candidates"][0]["plot_sim_score"] == 0.82
    suggest = {"op": "suggest", "series_id": "series:5", "session": session, "path": path}
    assert client.post(url, json=suggest).status_code == 202
    assert calls[-1] == ("POST", "/api/selection/candidates", suggest)
    status["suggested_id"] = "episode:56"
    preview = client.get(f"{url}/{session}").json()
    assert preview["suggested_id"] == "episode:56"
    status.pop("suggested_id")
    assert client.post(url, json={**follow, "season": False}).status_code == 422
    assert client.post(url, json={**follow, "op": "titles"}).status_code == 422
    manual = {"session": session, "candidate_id": "episode:56", "path": path}
    assert client.post(_SCRAPE + "/manual", json={**manual, "tmdb_id": 56}).status_code == 422
    assert client.post(_SCRAPE + "/manual", json={**manual, "path": other}).status_code == 409
    assert client.post(url, json={**follow, "path": other}).status_code == 409
    assert client.get(url + "/unknown").status_code == 410
    for name, role, expected in [("second", "admin", 410), ("reader", "user_ro", 403)]:
        app.state.users.create(name, "passwort-1234", role, must_change_password=False)
        assert client.post("/api/auth/login", json={"username": name, "password": "passwort-1234"}).is_success
        assert client.get(f"{url}/{session}").status_code == expected
        assert client.delete(f"{url}/{session}").status_code == expected
        assert client.post(url, json=follow).status_code == expected
        assert client.post(_SCRAPE + "/manual", json=manual).status_code == expected
    assert len(calls) == 5


@pytest.mark.parametrize("field", ["path", "session"])
def test_manual_scrape_mismatched_response_and_close(manual_scrape, field):
    client, _, path, other, calls, status = manual_scrape
    url = _SCRAPE + "/candidates/" + _manual_preview(client, path)
    status[field] = other
    assert client.get(url).status_code == 502
    status.clear()
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 410
    assert calls[-1][0] == "DELETE"


def test_manual_scrape_preview_does_not_expose_internal_errors(manual_scrape):
    client, _, path, _, _, status = manual_scrape
    url = _SCRAPE + "/candidates/" + _manual_preview(client, path)
    status.update(stage="error", error="GET http://dedup/private", warnings=["Bearer token", "OMDb fehlt"])
    response = client.get(url)
    assert response.status_code == 200 and response.json()["error"]
    assert "http://dedup" not in response.text and "token" not in response.text
    assert "OMDb fehlt" in response.json()["warnings"]


def test_manual_scrape_upstream_error_and_expiry(manual_scrape):
    client, _, path, _, calls, status = manual_scrape
    session = _manual_preview(client, path)
    manual = {"session": session, "candidate_id": "episode:56", "path": path}
    for code in (409, 422, 410):
        status["reject"] = code
        response = client.post(_SCRAPE + "/manual", json=manual)
        assert response.status_code == code
        assert "http://dedup" not in response.text
        assert not client.get(_SCRAPE + "/rescrape").json()["running"]
    assert client.get(_SCRAPE + "/candidates/" + session).status_code == 410
    assert len(calls) == 4


@pytest.mark.parametrize("index_error", [False, True])
def test_manual_scrape_job_refreshes_episode_metadata(manual_scrape, monkeypatch, index_error):
    client, app, path, _, calls, _ = manual_scrape
    service = app.state.timer_service
    session = _manual_preview(client, path)
    manual = {"session": session, "candidate_id": "episode:56", "path": path}
    service.scrape_add_rating_job["running"] = True
    assert client.post(_SCRAPE + "/manual", json=manual).status_code == 409
    service.scrape_add_rating_job["running"] = False
    monkeypatch.setattr(service.works, "tmdb_for", lambda _: 42)
    assert service.mark_keys(path)[0] == "tmdb:42"
    service.media_marks.bind("admin", "tmdb:42", service.mark_keys(path))
    service.library_metadata_worker.apply_rows([{"path": path, "nfo_recommendation": "mismatch"}])
    if index_error:
        def fail(rows):
            raise OSError("db offline")
        monkeypatch.setattr(service.library_metadata, "update_nfo_fields", fail)
    job_id = "a" * 32
    started = client.post(_SCRAPE + "/manual", json=manual, headers={"X-Job-Id": job_id})
    assert started.status_code == 200
    assert started.json()["job_id"] == job_id
    for _ in range(200):
        job = client.get(_SCRAPE + "/rescrape").json()
        if not job["running"]:
            break
        time.sleep(0.01)
    assert job["job_id"] == job_id and job["ok"] == 1 and not job["running"]
    assert job["results"] == [{"path": path, "ok": True}]
    assert client.post(_SCRAPE + "/manual", json=manual).status_code == 410
    assert calls[1:] == [
        ("POST", "/api/selection/jobs", {"action": "manual", "paths": [path],
                                         "session": session, "candidate_id": "episode:56"}),
        ("GET", "/api/selection/jobs/remote-1", None),
    ]
    if index_error:
        assert "NFO gespeichert" in job["error"] and "Index" in job["error"]
        return
    assert job["error"] is None
    assert service.media_marks.resolve("admin", service.mark_keys(path)) == "tmdb_episode:56"
    for row in (service.library_metadata.get(path, Path(path).stat().st_mtime),
                service.library_metadata_worker.rows[path]):
        assert row["nfo_recommendation"] is None
        assert row["manual_work_key"] == "tmdb_episode:56"
        assert row["tmdb_id"] is None
        assert row["nfo_year"] == 2021 and row["nfo_runtime"] == 48
        assert row["imdb_rating"] == 7.5 and row["imdb_votes"] == 44


def test_library_scrape_discrepancies_rescrape_and_delete_nfo(tmp_path: Path, monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    movie_path = tmp_path / "Film.mkv"
    movie_path.write_bytes(b"video")
    nfo_path = movie_path.with_suffix(".nfo")
    nfo_path.write_text(
        "<movie><year>1903</year><runtime>12</runtime></movie>", encoding="utf-8"
    )
    movie = MovieFile(
        path=movie_path,
        canonical_key=normalize_title("Film"),
        aliases=(),
        year=1903,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=movie_path.stat().st_mtime,
    )
    library = build_index(
        (movie,),
        scanned_roots=(str(tmp_path),),
        root_counts={str(tmp_path): 1},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    monkeypatch.setattr(app_module, "MEDIA_TV_ROOT", tmp_path)
    _dedup_api(monkeypatch, "rescrape", movie_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_library = library
    service.library_metadata.upsert_batch(
        [
            {
                "path": movie_path.as_posix(),
                "video_mtime": movie.modified,
                "year": 1903,
                "nfo_year": 1903,
                "txt_year": 1999,
                "nfo_runtime": 12,
                "video_runtime": 90,
                "nfo_score": 12.5,
                "log_status": "current",
            }
        ]
    )
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        started = client.post(
            "/api/library/scrape-discrepancies/rescrape",
            json={"paths": [movie_path.as_posix()]},
        )
        assert started.status_code == 200
        for _ in range(200):
            job = client.get("/api/library/scrape-discrepancies/rescrape").json()
            if not job["running"]:
                break
            time.sleep(0.01)
        assert job["ok"] == 1
        assert job["job_id"] and job["job_id"] == started.json()["job_id"]
        assert job["results"][0]["tmdb_id"] == 42
        assert service.library_metadata.get(movie_path.as_posix(), movie.modified)["nfo_year"] == 2001
        deleted = client.post(
            "/api/library/scrape-discrepancies/delete-nfo",
            json={"paths": [movie_path.as_posix()], "confirm": True},
        )
        assert deleted.status_code == 200
        assert not nfo_path.exists()
        saved = service.library_metadata.get(movie_path.as_posix(), movie.modified)
        assert saved is not None
        assert saved["nfo_year"] is None
        assert saved["nfo_runtime"] is None


def test_library_scrape_discrepancies_add_rating_job(tmp_path: Path, monkeypatch) -> None:
    movie_path = tmp_path / "Film.mkv"
    movie_path.write_bytes(b"video")
    movie_path.with_suffix(".nfo").write_text(
        "<movie><title>Film</title><year>1999</year>"
        "<nfo_score>8.0</nfo_score><nfostatus>Check nfo file</nfostatus></movie>",
        encoding="utf-8",
    )
    movie = MovieFile(
        path=movie_path,
        canonical_key=normalize_title("Film"),
        aliases=(),
        year=1999,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=movie_path.stat().st_mtime,
    )
    library = build_index(
        (movie,),
        scanned_roots=(str(tmp_path),),
        root_counts={str(tmp_path): 1},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    _dedup_api(monkeypatch, "add_rating", movie_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_library = library
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        started = client.post(
            "/api/library/scrape-discrepancies/add-rating",
            json={"paths": [movie_path.as_posix()]},
        )
        assert started.status_code == 200
        for _ in range(200):
            job = client.get("/api/library/scrape-discrepancies/add-rating").json()
            if not job["running"]:
                break
            time.sleep(0.01)
        assert job["ok"] == 1
        assert job["job_id"] and job["job_id"] == started.json()["job_id"]
        assert job["results"][0]["tmdb_id"] == 42


def test_library_scrape_discrepancies_mark_nfo_ok(tmp_path: Path, monkeypatch) -> None:
    import xml.etree.ElementTree as ET

    from avior_mediamanagement import app as app_module

    movie_path = tmp_path / "Film.mkv"
    movie_path.write_bytes(b"video")
    nfo_path = movie_path.with_suffix(".nfo")
    nfo_path.write_text(
        "<movie><title>Film</title><year>1903</year>"
        "<nfo_score>12.5</nfo_score><plot_sim_score>0.8</plot_sim_score>"
        "<year_diff>3</year_diff><nfo_score_type>base</nfo_score_type>"
        "<nfostatus>Check nfo file (year_difference=3)</nfostatus></movie>",
        encoding="utf-8",
    )
    movie = MovieFile(
        path=movie_path,
        canonical_key=normalize_title("Film"),
        aliases=(),
        year=1903,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=movie_path.stat().st_mtime,
    )
    library = build_index(
        (movie,),
        scanned_roots=(str(tmp_path),),
        root_counts={str(tmp_path): 1},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    monkeypatch.setattr(app_module, "MEDIA_TV_ROOT", tmp_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_library = library
    service.library_metadata.upsert_batch(
        [
            {
                "path": movie_path.as_posix(),
                "video_mtime": movie.modified,
                "year": 1903,
                "nfo_year": 1903,
                "nfo_status": "Check nfo file (year_difference=3)",
                "year_diff": 3,
                "plot_sim_score": 0.8,
                "nfo_score": 12.5,
                "nfo_score_type": "base",
                "log_status": "current",
            }
        ]
    )
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        before = client.get("/api/library/scrape-discrepancies").json()
        assert before["total"] == 1
        result = client.post(
            "/api/library/scrape-discrepancies/mark-ok",
            json={"paths": [movie_path.as_posix()]},
        )
        assert result.status_code == 200
        assert result.json()["updated"] == [movie_path.as_posix()]
        assert result.json()["errors"] == []
        root = ET.parse(nfo_path).getroot()
        assert root.findtext("nfostatus") == "nfo file ok"
        saved = service.library_metadata.get(movie_path.as_posix(), movie.modified)
        assert saved is not None
        assert saved["nfo_status"] == "nfo file ok"
        after = client.get("/api/library/scrape-discrepancies").json()
        assert after["total"] == 0


def test_decisions_discrepancy_batch_reads_noul_probabilities(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "answers": {
                    "1__fits": {"type": "noul", "noul": 0.9},
                    "2__fits": {"type": "noul", "noul": 0.2},
                }
            }

    def fake_post(url, json=None, headers=None, timeout=None, **kwargs):
        assert json["questions"]["1__fits"]["type"] == "noul"
        assert json["questions"]["2__fits"]["type"] == "noul"
        assert "XML-Metadatendatei" in json["input_text"]
        assert ".txt/.log" in json["input_text"]
        assert "Metadaten-Teil aus der Beschreibung" in json["input_text"]
        assert "Sidecar" not in json["input_text"]
        return FakeResponse()

    monkeypatch.setattr(httpx, "post", fake_post)
    result = app_module._decisions_discrepancy_batch(
        {"api": "systemone", "typed": True, "base_url": "http://llm-service:8643/v1", "service_id": "fallback", "model": "nemotron"},
        ["Film A", "Film B"],
    )
    assert result == {1: "fits", 2: "mismatch"}


def test_discrepancy_context_contains_facts_not_derived_scores(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    long_description = " ".join(["Beschreibungstext"] * 150)
    monkeypatch.setattr(
        app_module,
        "_genre_sidecar_context",
        lambda _path: {
            "title": "Der Film",
            "info_line": "Spielfilm Deutschland 2019",
            "description_meta_line": "Spielfilm Deutschland 2019",
            "description": long_description,
            "year": 2019,
            "duration": 90,
            "countries": ["Deutschland"],
        },
    )
    monkeypatch.setattr(
        app_module,
        "_genre_nfo_context",
        lambda _path: {
            "title": "Der Film",
            "year": "1903",
            "plot": "Plot aus der NFO.",
            "genres": ["Western"],
        },
    )
    context = app_module._discrepancy_context(
        "/media/tv/FilmeHD/Der Film.mkv",
        {
            "txt_year": 2019,
            "nfo_status": "Check nfo file (year_difference=3)",
            "nfo_score": 14.5,
            "plot_sim_score": 0.8,
            "year_diff": 3,
            "nfo_score_type": "base",
            "nfo_runtime": 90,
            "video_runtime": 88,
        },
    )
    assert "Titel: Der Film" in context
    assert f"Beschreibung: {long_description}" in context
    assert "Info: Spielfilm Deutschland 2019" in context
    assert "EPG:" not in context
    assert "NFO-Plot: Plot aus der NFO." in context
    assert "NFO-Laufzeit: 90 min" in context
    assert "Video-Laufzeit: 88 min" in context
    for derived in (
        "NFO-Status:",
        "NFO-Score:",
        "Plot-Sim:",
        "Year-Diff:",
        "NFO-Score-Typ:",
        "Runtime-Diff:",
    ):
        assert derived not in context


def _recommendation_service(monkeypatch, *titles):
    from types import SimpleNamespace

    import avior_mediamanagement.app as app_module

    monkeypatch.setattr(app_module, "_discrepancy_context", lambda path, _row: path)
    rows = {title: {"path": title, "video_mtime": 1.0} for title in titles}
    applied = []

    def store(updates):
        for update in updates:
            rows[update["path"]].update(update)

    return SimpleNamespace(
        scrape_recommendation_job={"running": True},
        library_metadata=SimpleNamespace(
            scrape_discrepancies=lambda **_kwargs: {"rows": list(rows.values())},
            update_recommendations_batch=store,
        ),
        library_metadata_worker=SimpleNamespace(apply_rows=applied.extend),
        rows=rows,
        applied=applied,
    )


def test_scrape_recommendation_job_caches_results(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, "Film A", "Film B", "Film C")
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://one.test", "model": "first"}
    fallback = {"typed": True, "service_id": "second", "api": "decisions", "base_url": "https://two.test", "model": "second"}
    calls = []

    def answer(endpoint, text, questions, **_kwargs):
        calls.append((endpoint.model, text.splitlines()[1:], list(questions)))
        if endpoint.model == "first":
            return {"1__fits": {"noul": 0.9}, "3__fits": {"noul": 0.2}}
        return {"1__fits": {"noul": 0.1}, "2__fits": {"noul": 0.9}}

    monkeypatch.setattr(app_module.ConfiguredEndpoint, "decisions_batch", answer)
    run = app_module._run_scrape_recommendations
    run(service, [primary, fallback])
    assert calls == [
        ("first", ["1. Film A", "2. Film B", "3. Film C"], ["1__fits", "2__fits", "3__fits"]),
        ("second", ["1. Film B"], ["1__fits"]),
    ]
    assert [row["nfo_recommendation"] for row in service.applied] == [
        "fits", "mismatch", "mismatch",
    ]
    job = service.scrape_recommendation_job
    assert (job["running"], job["found"], job["done"], job["failed"]) == (False, 3, 3, 0)
    calls.clear()
    run(service, [primary, fallback])
    assert calls == []
    assert job["found"] == 3

    # Only B came from the fallback. Removing its protocol must invalidate B alone.
    run(service, [primary, dict(fallback, api="openai")])
    assert calls == [("first", ["1. Film B"], ["1__fits"])]
    assert service.rows["Film B"]["nfo_recommendation"] == "fits"
    calls.clear()
    run(service, [dict(primary, model="replacement")])
    assert calls == [
        ("replacement", ["1. Film A", "2. Film B", "3. Film C"], ["1__fits", "2__fits", "3__fits"]),
    ]


def test_scrape_recommendation_job_retries_missing_but_not_explicit_unknown(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, "A", "B", "C", "D", "E")
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://one.test", "model": "first"}
    fallback = dict(primary, model="second")
    calls = []

    def answer(endpoint, text, questions, **_kwargs):
        calls.append((endpoint.model, text.splitlines()[1:]))
        if endpoint.model == "first":
            return {
                "1__fits": {"noul": "unknown"},
                "2__fits": {"noul": True},
                "3__fits": {"noul": -0.1},
                "4__fits": {"noul": float("nan")},
                "5__fits": {"noul": 1.1},
            }
        return {"2__fits": {"noul": 0.9}}

    monkeypatch.setattr(app_module.ConfiguredEndpoint, "decisions_batch", answer)
    app_module._run_scrape_recommendations(service, [primary, fallback])
    assert calls[1:] == [("second", ["1. B", "2. C", "3. D", "4. E"])]
    job = service.scrape_recommendation_job
    assert (job["done"], job["found"], job["unknown"], job["failed"]) == (5, 1, 1, 3)
    assert [row["path"] for row in service.applied] == ["C"]
    calls.clear()
    app_module._run_scrape_recommendations(service, [primary, fallback])
    assert calls[0] == ("first", ["1. A", "2. B", "3. D", "4. E"])


def test_scrape_recommendation_job_provider_errors_do_not_cache(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, "A")
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://one.test", "model": "first"}
    fallback = dict(primary, model="second")
    calls = []

    def answer(endpoint, text, questions, **_kwargs):
        calls.append(endpoint.model)
        if endpoint.model == "first":
            raise RuntimeError("offline")
        if calls.count("second") == 1:
            raise ValueError("invalid JSON")
        return {"1__fits": {"noul": 0.8}}

    monkeypatch.setattr(app_module.ConfiguredEndpoint, "decisions_batch", answer)
    run = app_module._run_scrape_recommendations
    run(service, [primary, fallback])
    assert calls == ["first", "second"]
    assert service.scrape_recommendation_job["failed"] == 1
    assert service.applied == []
    run(service, [primary, fallback])
    assert calls == ["first", "second", "first", "second"]
    assert service.rows["A"]["nfo_recommendation"] == "fits"
    assert service.scrape_recommendation_job["failed"] == 0


def test_decision_jobs_wait_for_quota_instead_of_using_the_fallback(monkeypatch) -> None:
    from types import SimpleNamespace

    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, "A")
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://one.test", "model": "first"}
    fallback = dict(primary, service_id="second", model="second")
    statuses = [429, 429, 200]
    calls, shown = [], []

    def post(url, json=None, **_kwargs):
        calls.append(json["id"])
        return SimpleNamespace(
            status_code=statuses.pop(0), json=lambda: {"answers": {"1__fits": {"noul": 0.9}}}
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(
        app_module.time, "sleep",
        lambda _seconds: shown.append(service.scrape_recommendation_job["current"]),
    )
    app_module._run_scrape_recommendations(service, [primary, fallback])
    job = service.scrape_recommendation_job
    assert calls == ["first"] * 3
    assert shown == ["Waiting for quota"] * 2
    assert (job["found"], job["failed"], job.get("error")) == (1, 0, None)


def test_scrape_recommendation_job_stops_when_quota_stays_empty(monkeypatch) -> None:
    from types import SimpleNamespace

    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, *(f"Film {n:02}" for n in range(30)))
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://one.test", "model": "first"}
    calls = []

    def post(url, json=None, **_kwargs):
        calls.append(json["id"])
        return SimpleNamespace(
            status_code=200 if len(calls) == 1 else 429,
            json=lambda: {"answers": {key: {"noul": 0.9} for key in json["questions"]}},
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(app_module, "_QUOTA_WAIT_SECONDS", 0)
    app_module._run_scrape_recommendations(service, [primary, dict(primary, service_id="second")])
    job = service.scrape_recommendation_job
    assert calls == ["first", "first"]
    assert (job["running"], job["found"], job["current"]) == (False, 10, None)
    assert "Kontingent" in job["error"]


def test_scrape_recommendation_job_requires_native_decisions(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service = _recommendation_service(monkeypatch, "A")
    calls = []
    monkeypatch.setattr(
        app_module.ConfiguredEndpoint, "decisions_batch",
        lambda *args, **kwargs: calls.append(args),
    )
    app_module._run_scrape_recommendations(
        service,
        [{"api": api, "base_url": "https://one.test", "model": "same"}
         for api in ("openai", "ollama")],
    )
    assert calls == []
    assert "Decisions" in service.scrape_recommendation_job["error"]
    assert service.scrape_recommendation_job["running"] is False


def test_library_metadata_filters_and_sorts_across_the_full_index(tmp_path: Path) -> None:
    movies = tuple(
        MovieFile(
            path=Path(f"/media/tv/Film {number:03d}.mkv"),
            canonical_key=f"film{number}",
            aliases=(),
            year=None,
            log_status="unknown",
            metadata=None,
            duration_seconds=None,
            width=None,
            height=None,
            audio_codecs=(),
            audio_channels=(),
            modified=float(number + 1),
        )
        for number in range(600)
    )
    library = build_index(
        movies,
        scanned_roots=("/media/tv",),
        root_counts={"/media/tv": len(movies)},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.library_metadata.upsert_batch(
        [
            {
                "path": movie.path.as_posix(),
                "video_mtime": movie.modified,
                "recorded_at": (
                    "2026-11-20T19:38:00"
                    if number == 550
                    else "2024-01-01T10:00:00"
                ),
                "year": 1990 + number % 30,
                "genre": "alpha" if number == 599 else "doku",
                "info_line": "Dokumentation",
                "series_name": "",
                "series_name_source": "",
                "duration_minutes": 600 - number,
                "resolution": "1920x1080",
                "audio": "5.1",
                "errors": 0,
                "log_status": "outdated" if number == 599 else "current",
            }
            for number, movie in enumerate(movies)
        ]
    )

    async def run() -> tuple[dict, dict, dict, dict, dict]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": ["/media/tv"]})
                for _ in range(500):
                    if service.library_metadata_worker.complete:
                        break
                    await asyncio.sleep(0.01)
                by_date = await web.get(
                    "/api/library", params={"genre": "doku", "from_date": "2026-11-01"}
                )
                by_length = await web.get(
                    "/api/library", params={"sort": "length", "limit": 1}
                )
                by_genre = await web.get(
                    "/api/library", params={"sort": "genre", "limit": 1}
                )
                by_log = await web.get(
                    "/api/library", params={"sort": "log-desc", "limit": 1}
                )
                by_recorded = await web.get(
                    "/api/library", params={"sort": "recorded-desc", "limit": 1}
                )
                return by_date.json(), by_length.json(), by_genre.json(), by_log.json(), by_recorded.json()

    by_date, by_length, by_genre, by_log, by_recorded = asyncio.run(run())

    assert by_date["total"] == 1
    assert by_date["recordings"][0]["name"] == "Film 550"
    assert by_date["total_exact"] is True
    assert by_length["total"] == 600
    assert by_length["sort_applied"] is True
    assert by_length["recordings"][0]["name"] == "Film 599"
    assert by_length["recordings"][0]["duration_minutes"] == 1
    assert by_log["sort_applied"] is True
    assert by_log["recordings"][0]["name"] == "Film 599"
    assert by_genre["sort_applied"] is True
    assert by_genre["recordings"][0]["name"] == "Film 599"
    assert by_genre["recordings"][0]["genre"] == "alpha"
    assert by_recorded["sort_applied"] is True
    assert by_recorded["recordings"][0]["name"] == "Film 550"
    assert by_recorded["recordings"][0]["recorded_at"] == "2026-11-20T19:38:00"



def test_series_catalog_cache_reuses_base_and_invalidates(tmp_path: Path) -> None:
    movies = tuple(
        MovieFile(
            path=Path(f"/media/tv/{name}.mkv"),
            canonical_key=normalize_title(name),
            aliases=(),
            year=None,
            log_status="unknown",
            metadata=None,
            duration_seconds=None,
            width=None,
            height=None,
            audio_codecs=(),
            audio_channels=(),
            modified=float(index + 1),
        )
        for index, name in enumerate(
            (
                "Alpha - First episode",
                "Alpha - Second episode",
                "Beta - First episode",
                "Beta - Second episode",
            )
        )
    )
    library = build_index(
        movies,
        scanned_roots=("/media/tv",),
        root_counts={"/media/tv": len(movies)},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_library = library
    service.library_metadata_worker._replace_rows(
        {
            movie.path.as_posix(): {
                "path": movie.path.as_posix(),
                "video_mtime": movie.modified,
                "genre": "crime" if movie.path.stem.startswith("Alpha") else "doku",
                "year": 2024,
                "series_name": "",
                "series_name_source": "",
                "recorded_at": "",
            }
            for movie in movies
        }
    )

    first = service.series_catalog_base()
    second = service.series_catalog_base()

    assert first is not None
    assert second is first

    alpha_paths = [
        movie.path.as_posix()
        for movie in movies
        if movie.path.stem.startswith("Alpha")
    ]
    service.library_metadata_worker._merge_rows(
        [{"path": path, "genre": "doku"} for path in alpha_paths]
    )
    changed = service.series_catalog_base()

    assert changed is not None
    assert changed is not first
    alpha_row = next(row for row in changed.rows if row["name"] == "Alpha")
    assert alpha_row["genre"] == "doku"

    replacement = build_index(
        movies,
        scanned_roots=("/media/tv",),
        root_counts={"/media/tv": len(movies)},
    )
    assert replacement is not library
    service.last_library = replacement
    replaced = service.series_catalog_base()

    assert replaced is not None
    assert replaced is not changed


def test_library_series_route_filters_sorts_and_pages(tmp_path: Path) -> None:
    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service

    async def scenario(web):
        login = await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        assert login.status_code == 200
        paths = _indexed_movies(service, tmp_path, [
            "Alpha - First episode", "Alpha - Second episode", "Alpha - Third episode",
            "Beta - First episode", "Beta - Second episode", "Gamma - Only episode",
        ])
        worker = service.library_metadata_worker
        rows = [
            {
                **worker.rows[path],
                "genre": "crime" if index in {0, 3} else "drama",
                "year": 2024 if index in {0, 3} else 2020,
                "recorded_at": (
                    "2026-11-20T20:00:00" if index in {0, 3} else "2025-01-01T20:00:00"
                ),
            }
            for index, path in enumerate(paths)
        ]
        service.library_metadata.upsert_batch(rows)
        worker.apply_rows(rows)
        service.works.replace([
            (paths[0], 11, "Alpha", None, "[]", None),
            (paths[3], 12, "Beta", None, "[]", None),
        ])
        service.media_marks.set_status("admin", 11, "gesehen")

        filtered = await web.get("/api/library/series", params={
            "genre": "crime", "year_from": 2024, "year_to": 2024,
            "mark_status": "gesehen", "from_date": "2026-11-20", "to_date": "2026-11-20",
            "sort": "episodes-desc", "limit": 1,
        })
        assert filtered.status_code == 200, filtered.text
        result = filtered.json()
        assert result["total"] == 1
        series, = result["series"]
        assert (series["key"], series["name"], series["episodes"]) == ("alpha", "Alpha", 3)
        assert series["path"] in paths[:3]
        assert series["directories"] == [tmp_path.as_posix()]
        assert series["directory"] == tmp_path.as_posix()
        assert series["seasons"] is None
        assert result["metadata_index"]["complete"] is True
        assert result["total_exact"] is True
        assert result["genres"] == ["crime", "drama"]
        library_rows = await web.get("/api/library", params={"limit": 1})
        assert library_rows.json()["genres"] == ["crime", "drama"]

        for offset, expected in enumerate([["Beta"], ["Alpha"], []]):
            page = await web.get("/api/library/series", params={
                "sort": "episodes", "limit": 1, "offset": offset,
            })
            assert page.json()["total"] == 2
            assert [row["name"] for row in page.json()["series"]] == expected

        app.state.users.create("reader", "reader-passwort-1", "user_ro", must_change_password=False)
        reader_login = await web.post(
            "/api/auth/login", json={"username": "reader", "password": "reader-passwort-1"}
        )
        assert reader_login.status_code == 200
        assert (await web.get("/api/library/series")).status_code == 200

    asyncio.run(_run(app, scenario))


def test_series_episodes_route_uses_txt_title_before_series_field(tmp_path: Path) -> None:
    series_name = "42 - Die Antwort auf fast alles"
    media = tmp_path / "series"
    media.mkdir()
    movies = []
    for episode in ("Mikrobiom", "Psychopathisch", "Mikroben"):
        path = media / f"{episode}.mkv"
        path.write_bytes(b"video")
        path.with_suffix(".txt").write_text(
            "[0]\nTitle=42 - Die Antwort auf fast alles\n"
            f"Info={episode}\nSeries=42\n",
            encoding="utf-8",
        )
        movies.append(index_entry(path, modified=path.stat().st_mtime))
    library = build_index(
        tuple(movies),
        scanned_roots=(str(media),),
        root_counts={str(media): len(movies)},
    )
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
        require_auth=False,
    )

    async def run() -> tuple[dict, dict]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                rescan = await web.post(
                    "/api/library/rescan", json={"roots": ["/media/tv"]}
                )
                assert rescan.status_code == 200
                worker = app.state.timer_service.library_metadata_worker
                for _ in range(500):
                    if worker.complete:
                        break
                    await asyncio.sleep(0.01)
                assert worker.complete
                catalog = await web.get("/api/library/series")
                detail = await web.get(
                    "/api/series-episodes", params={"name": series_name}
                )
                return catalog.json(), detail.json()

    catalog, detail = asyncio.run(run())

    assert catalog["series"][0]["name"] == series_name
    assert catalog["series"][0]["episodes"] == 3
    assert detail["library_count"] == 3
    assert {row["episode"] for row in detail["library"]} == {
        "Mikrobiom",
        "Psychopathisch",
        "Mikroben",
    }

def test_series_guide_refresh_endpoint_forces_one_series(
    tmp_path: Path, monkeypatch
) -> None:
    app, _seen = _movie_db_app(tmp_path)
    calls: list[tuple[str, str, bool]] = []

    def fake_ensure(key: str, name: str, *, force: bool = False) -> bool:
        calls.append((key, name, force))
        return True

    monkeypatch.setattr(app.state.timer_service.series_catalog, "ensure", fake_ensure)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.post(
            "/api/library/series/guide-refresh", json={"name": "Jenseits der Spree"}
        )

    response = asyncio.run(_run(app, scenario))

    assert response.status_code == 200, response.text
    assert response.json()["refreshed"] is True
    assert calls == [("jenseitsderspree", "Jenseits der Spree", True)]


def test_series_guide_prefill_endpoint_runs_in_background(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    import sqlite3
    import time
    from types import SimpleNamespace

    app, _seen = _movie_db_app(tmp_path)
    service = app.state.timer_service
    calls: list[str] = []

    def fake_ensure(key: str, name: str, *, force: bool = False) -> bool:
        calls.append(name)
        return name != "Gamma"

    monkeypatch.setattr(service.series_catalog, "ensure", fake_ensure)
    with sqlite3.connect(service.series_catalog.path) as connection:
        connection.execute(
            "INSERT INTO series_episode_guide "
            "(series_key, name, source_url, episodes_json, fetched_at, season_checked) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "alpha",
                "Alpha",
                "https://example.test/alpha",
                json.dumps([{"season": 1, "episode": 1, "title": "Pilot", "first_aired": "2021-01-01"}]),
                time.time(),
                1,
            ),
        )
        connection.commit()
    fake_base = SimpleNamespace(
        rows=(
            {"key": "alpha", "name": "Alpha", "episodes": 4},
            {"key": "beta", "name": "Beta", "episodes": 5},
            {"key": "gamma", "name": "Gamma", "episodes": 9},
        )
    )
    monkeypatch.setattr(service, "series_catalog_base", lambda: fake_base)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        started = await web.post("/api/library/series/guides/prefill")
        deadline = time.monotonic() + 15
        status = started
        while time.monotonic() < deadline:
            status = await web.get("/api/library/series/guides/prefill")
            if not status.json()["running"]:
                break
            await asyncio.sleep(0.05)
        return started, status

    started, status = asyncio.run(_run(app, scenario))
    assert started.status_code == 200, started.text
    assert status.json()["total"] == 2
    assert status.json()["done"] == 2
    assert status.json()["found"] == 1
    assert status.json()["failed"] == 1
    assert sorted(calls) == ["Beta", "Gamma"]


def test_metadata_filter_marks_partial_results_until_backfill_finishes(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    video = media / "Film.mkv"
    video.write_bytes(b"video")
    video.with_suffix(".txt").write_text(
        "[0]\nDate=20.11.2026\nTime=19:38:00\n"
        "Info=Dokumentation\nDescription=Deutschland 2019|Sendungstext\n",
        encoding="utf-8",
    )
    movie = index_entry(video, modified=video.stat().st_mtime)
    library = build_index((movie,), scanned_roots=(str(media),), root_counts={str(media): 1})
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: library,
        start_scheduler=False,
    )
    worker = app.state.timer_service.library_metadata_worker
    original_extractor = worker.extractor
    started = threading.Event()
    release = threading.Event()

    def blocked_extractor(recording):
        started.set()
        assert release.wait(2)
        return original_extractor(recording)

    worker.extractor = blocked_extractor

    async def run() -> tuple[dict, dict]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": [str(media)]})
                assert await asyncio.to_thread(started.wait, 1)
                partial_response = await web.get(
                    "/api/library", params={"from_date": "2026-11-01"}
                )
                release.set()
                for _ in range(500):
                    if worker.complete:
                        break
                    await asyncio.sleep(0.01)
                complete_response = await web.get(
                    "/api/library", params={"from_date": "2026-11-01"}
                )
                return partial_response.json(), complete_response.json()

    try:
        partial, complete = asyncio.run(run())
    finally:
        release.set()

    assert partial["metadata_index"]["complete"] is False
    assert partial["total_exact"] is False
    assert complete["metadata_index"]["complete"] is True
    assert complete["total_exact"] is True
    assert complete["total"] == 1


def test_full_scan_automatically_creates_timer_and_exposes_reason(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(dvbms.event, technical_tags=("[16:9]", "[5.1]"))
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                result = await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
                timers = await web.get("/api/timers")
                status = await web.get("/api/status")
        return result, decisions, timers, status

    result, decisions, timers, status = asyncio.run(run())

    assert result.status_code == 200
    assert result.json()["timers_added"] == 1
    assert decisions.status_code == 200
    assert decisions.json()[0]["action"] == "include"
    assert "feature-films" in decisions.json()[0]["reason"]
    assert decisions.json()[0]["origin"] == "rules"
    assert decisions.json()[0]["timer_action"] == "add"
    assert decisions.json()[0]["timer_reason"] == "new matching movie"
    assert status.json()["scanned_roots"] == ["/media/tv", "/media/transcoded"]

    managed = timers.json()["managed"][0]
    assert managed["reason"] == "new matching movie"
    assert managed["subtitle"] == "Spielfilm Deutschland 2024"
    assert managed["channel_name"] == "ZDF HD (AC3,deu)"
    assert managed["audio"] == "5.1"
    assert managed["audio_source"] == "epg"
    assert managed["epg_source"] == "journal"
    assert managed["epg_start"] == dvbms.event.start.isoformat()
    assert managed["epg_stop"] == dvbms.event.stop.isoformat()
    assert datetime.fromisoformat(status.json()["last_run_at"]).utcoffset() is not None
    assert status.json()["avior_go_status"] == "connected"
    assert timers.status_code == 200
    assert len(timers.json()["managed"]) == 1
    assert timers.json()["managed"][0]["movie_key"] == "allesgelogen:2024"
    assert timers.json()["managed"][0]["open"] is True
    assert dvbms.add_calls == 1
    assert dvbms.closed


def test_a_timer_row_shows_the_current_plan_reason(tmp_path: Path) -> None:
    """A stored reason from the creating cycle must not outlive the verdict."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                for entry in app.state.timer_service.last_decisions:
                    if isinstance(entry, dict) and entry.get("timer_reason"):
                        entry["timer_reason"] = "an existing copy already matches at 1280x720"
                timers = await web.get("/api/timers")
        return timers.json()["managed"][0]

    row = asyncio.run(run())

    assert row["reason"] == "an existing copy already matches at 1280x720"


def test_a_timer_row_states_a_layout_when_the_epg_names_none(tmp_path: Path) -> None:
    """The EPG names the layout for a few channels only; the row says stereo."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                timers = await web.get("/api/timers")
        return timers.json()["managed"][0]

    row = asyncio.run(run())

    assert row["audio"] == "2.0"
    assert row["audio_source"] == "assumed"


def test_a_library_copy_names_the_layout_of_a_planned_recording(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                # After the cycle: its library scan prunes metadata of files the
                # (empty) index does not know.
                app.state.timer_service.library_metadata.upsert_batch(
                    [
                        {
                            "path": (
                                "/media/tv/FilmeHD/"
                                "Alles gelogen - Spielfilm Deutschland 2024.mkv"
                            ),
                            "video_mtime": 1.0,
                            "audio": "5.1",
                            "series_name": "",
                        }
                    ]
                )
                timers = await web.get("/api/timers")
        return timers.json()["managed"][0]

    row = asyncio.run(run())

    assert row["audio"] == "5.1"
    assert row["audio_source"] == "library"


def test_reconcile_uses_mongo_exclusions_for_filename_match(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event,
        title="FSK 12 Ach Egon",
        subtitle="Spielfilm Deutschland 2024 - Trailer",
    )
    movie = MovieFile(
        path=Path("/media/tv/Ach Egon - Spielfilm Deutschland 2024.mkv"),
        canonical_key="achegon",
        aliases=("Ach Egon - Spielfilm Deutschland 2024",),
        year=2024,
        log_status="current",
        metadata=RecordingMetadata(
            event_id="old-event",
            pdc="old-pdc",
            timer_name="Ach Egon - Spielfilm Deutschland 2024 - Trailer",
            timer_duration_seconds=5400,
            recorded_duration_seconds=5400,
            errors=0,
            total_size_bytes=1234,
            video_log_lines=(),
            audio_log_lines=(),
        ),
        duration_seconds=5400,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line="Spielfilm Deutschland 2024 - Trailer",
        txt_duration_minutes=90,
    )
    avior = FakeAviorDb(name_excludes=("FSK 12",), subtitle_excludes=("Trailer",))
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=lambda _roots, **_kwargs: LibraryIndex(
            (movie,), {"achegon": (movie,)}, (),
            by_name_key={
                normalize_title(key): (movie,)
                for key in (movie.canonical_key, *movie.aliases) if key
            },
        ),
        avior_db=avior,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                result = await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
        return result, decisions

    result, decisions = asyncio.run(run())

    assert result.json()["timers_added"] == 0
    assert decisions.json()[0]["timer_action"] == "skip"
    assert decisions.json()[0]["timer_reason"] == "acceptable existing movie"
    # The row opens the text files of the copy the plan compared against.
    assert decisions.json()[0]["copy_path"] == "/media/tv/Ach Egon - Spielfilm Deutschland 2024.mkv"
    # Two reads: the start-time check loads the rules before the first cycle, and
    # the cycle reads them again - a pool list opened in between must not judge
    # with the code defaults.
    assert avior.calls == 2
    assert dvbms.add_calls == 0
    assert avior.closed


def test_mongo_exclusion_fetch_failure_blocks_timer_mutations(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    avior = FakeAviorDb(error=AviorMongoError("MongoDB unavailable"))
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        avior_db=avior,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.post("/api/reconcile")

    response = asyncio.run(run())

    assert response.json()["status"] == "error"
    assert "MongoDB unavailable" in response.json()["last_error"]
    assert dvbms.add_calls == 0


def test_missing_mongo_url_blocks_automatic_scheduling(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["avior_go"]["mongo_url"] = None
    config_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.post("/api/reconcile")

    response = asyncio.run(run())

    assert response.json()["status"] == "configuration-required"
    assert response.json()["avior_go_status"] == "not-configured"
    assert "MongoDB URL" in response.json()["last_error"]
    assert dvbms.add_calls == 0


def test_library_scan_error_blocks_all_timer_mutations(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    bad_library = lambda _roots, **_kwargs: LibraryIndex((), {}, ("share unavailable",))
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=bad_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.post("/api/reconcile")

    result = asyncio.run(run())

    assert result.status_code == 200
    assert result.json()["timers_added"] == 0
    assert "share unavailable" in result.json()["scan_errors"]
    assert dvbms.add_calls == 0


def test_config_view_redacts_server_password(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        environment={"DVBMS_USER": "alice", "DVBMS_PASS": "secret-value"},
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.get("/api/config")

    response = asyncio.run(run())

    assert response.status_code == 200
    config = response.json()
    assert config["server"]["username"] == "alice"
    assert "secret-value" not in response.text

def test_history_endpoint_shows_failed_mutation_without_payload(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.registry.record_pending(TimerOperation("op-failed", "event-key", "movie-key", "add", '{"secret":"hidden"}'))
    service.registry.fail_operation("op-failed", "DVBMS timeout")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.get("/api/history")

    response = asyncio.run(run())

    assert response.status_code == 200
    assert response.json()[0]["status"] == "failed"
    assert response.json()[0]["error"] == "DVBMS timeout"
    assert "payload_json" not in response.text
    assert "hidden" not in response.text


def test_channels_endpoint_reports_whitelist_and_invalid_config_is_atomic(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    original = config_path.read_text(encoding="utf-8")
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                channels = await web.get("/api/channels")
                invalid = await web.put("/api/config", json={"yaml": "server: [broken"})
        return channels, invalid

    channels, invalid = asyncio.run(run())

    assert channels.status_code == 200
    assert channels.json()[0]["allowed"] is True
    assert channels.json()[0]["channel"]["channel_id"] == "channel-1"
    assert invalid.status_code == 422
    assert config_path.read_text(encoding="utf-8") == original


def test_public_config_hides_llm_and_config_save_strips_it(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    original = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    original["llm"] = {
        "enabled": True,
        "chat": {"base_url": "https://secret.test/v1", "model": "secret-model", "api_key": "secret-key"},
        "decision": {"api_key": "decision-secret"},
    }
    config_path.write_text(yaml.safe_dump(original, allow_unicode=True), encoding="utf-8")
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment={
            "LLM_CHAT_BASE_URL": "https://env.test/v1",
            "LLM_CHAT_MODEL": "env-model",
            "LLM_CHAT_API_KEY": "env-secret",
        },
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                fetched = await web.get("/api/config")
                body = fetched.json()
                body["server"].pop("authenticated", None)
                body["llm"] = {"chat": {"api_key": "should-not-save"}}
                dumped = yaml.safe_dump(body, allow_unicode=True, sort_keys=False)
                saved = await web.put("/api/config", json={"yaml": dumped})
        return fetched, saved

    fetched, saved = asyncio.run(run())
    assert fetched.status_code == 200
    assert "llm" not in fetched.json()
    assert "env-secret" not in fetched.text
    assert saved.status_code == 200
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert "llm" not in stored
    assert "llm" not in saved.json()["config"]


def test_llm_epg_uses_local_confidence_on_reconcile(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    import avior_mediamanagement.app as app_module

    path = tmp_path / "config.yaml"
    write_config(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["llm"] = {"minimum_confidence": 0.83}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(LlmConfig, "task_steps", lambda self, role: [
        {"timeout_seconds": 120}, {"timeout_seconds": 240},
    ] if role == "epg" else [])
    async def local_classification(event, rules, classifier, *args, **kwargs):
        return await original(event, rules, None, *args, **kwargs)

    original = app_module.classify_event
    classify = AsyncMock(side_effect=local_classification)
    monkeypatch.setattr(app_module, "classify_event", classify)
    app = create_app(path, tmp_path / "state", client=FakeDvbms(), library_scanner=empty_library,
                     start_scheduler=False, environment={"LLM_SERVICE_URL": "http://llm.test"})

    async def run():
        async with app.router.lifespan_context(app):
            await app.state.timer_service.reconcile_once()

    asyncio.run(run())
    assert classify.await_args.args[3] == 0.83
    assert classify.await_args.args[2].timeout_seconds == 360


def test_config_save_preserves_local_llm_policy_without_provider_settings(tmp_path):
    path = tmp_path / "config.yaml"
    write_config(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    policy = {"genre_prompt": "Local {items}", "minimum_confidence": 0.0}
    data["llm"] = {**policy, "api_key": "secret"}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    app = create_app(path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            service = app.state.timer_service
            data.pop("llm")
            await service.update_config(yaml.safe_dump(data))
            assert yaml.safe_load(path.read_text(encoding="utf-8"))["llm"] == policy
            data["llm"] = {"minimum_confidence": 1.0, "service_url": "http://stale"}
            await service.update_config(yaml.safe_dump(data))
            assert yaml.safe_load(path.read_text(encoding="utf-8"))["llm"] == {"minimum_confidence": 1.0}

    asyncio.run(run())


def test_external_matching_timer_counts_toward_movie_cap(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.timers.append(TimerRecord(
        timer_id="manual-1",
        guid="{manual-guid}",
        channel_id=dvbms.event.channel_id,
        event_id=dvbms.event.event_id,
        pdc=dvbms.event.pdc,
        start=dvbms.event.start,
        stop=dvbms.event.stop,
        title=dvbms.event.title,
        source="Manual",
        recording=False,
    ))
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                return await web.get("/api/timers")

    response = asyncio.run(run())

    assert response.status_code == 200
    assert response.json()["managed"] == []
    assert response.json()["external"][0]["movie_key"] == "allesgelogen:2024"
    assert response.json()["external"][0]["open"] is True
    assert response.json()["external"][0]["reason"] == (
        "external timer, not created by this service"
    )
    assert response.json()["external"][0]["channel_name"] == "ZDF HD (AC3,deu)"
    # A foreign timer's padding is unknown, so the stored window is shown as is.
    assert response.json()["external"][0]["epg_source"] == "timer"
    assert response.json()["external"][0]["epg_start"] == dvbms.event.start.isoformat()
    assert dvbms.add_calls == 0


def test_a_managed_timer_without_journal_slot_derives_the_unpadded_time(tmp_path: Path) -> None:
    """The timer stores the padded window, so the EPG slot must be recovered.

    start is event.start - pre and stop is event.stop + post; showing the
    stored window as if it were the broadcast slot widens it by both paddings.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    padded = TimerRecord(
        timer_id="managed-9",
        guid="{managed-guid}",
        channel_id=dvbms.event.channel_id,
        event_id=dvbms.event.event_id,
        pdc=dvbms.event.pdc,
        start=dvbms.event.start - timedelta(minutes=2),
        stop=dvbms.event.stop + timedelta(minutes=2),
        title=dvbms.event.title,
        source="API",
        recording=False,
    )
    dvbms.timers.append(padded)

    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    operation = TimerOperation(
        "seed",
        "channel-1|event-1|pdc-1",
        "allesgelogen:2024",
        "add",
        "{}",
    )
    service.registry.record_pending(operation)
    service.registry.commit_operation("seed", padded)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                return await web.get("/api/timers")

    response = asyncio.run(run())

    entry = response.json()["managed"][0]
    assert entry["epg_source"] == "derived"
    assert entry["epg_start"] == dvbms.event.start.isoformat()
    assert entry["epg_stop"] == dvbms.event.stop.isoformat()
    assert entry["reason"] == "reason not recorded for this timer"


def test_excluding_a_timer_deletes_it_and_blocks_every_rule(tmp_path: Path) -> None:
    """An operator exclusion outranks the rules and removes the managed timer.

    The exclusion is stored before the cycle runs, so the same cycle stops
    planning the series and the cleanup pass deletes the timer it created.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(dvbms.event, title="Morden im Norden (118)", subtitle="Spielfilm Deutschland 2024")
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                first = await web.post("/api/reconcile")
                timers = await web.get("/api/timers")
                timer_id = timers.json()["managed"][0]["timer_id"]
                excluded = await web.post("/api/exclusions", json={"timer_id": timer_id})
                listing = await web.get("/api/exclusions")
                # The request schedules the cycle; run it before reading the list.
                again = await web.post("/api/reconcile")
                after = await web.get("/api/timers")
        return first, excluded, listing, after, again

    first, excluded, listing, after, again = asyncio.run(run())

    assert first.json()["timers_added"] == 1
    assert excluded.status_code == 200
    assert excluded.json()["key"] == "mordenimnorden"
    assert excluded.json()["label"] == "Morden im Norden"
    assert excluded.json()["timer_was_managed"] is True
    assert excluded.json()["cycle"] == "next-scheduled"

    assert listing.json() == [
        {"key": "mordenimnorden", "label": "Morden im Norden", "source": "operator"}
    ]
    assert after.json()["managed"] == []
    assert after.json()["external"] == []
    assert again.json()["timers_added"] == 0


def test_an_excluded_series_stays_out_after_removing_the_exclusion_entry(tmp_path: Path) -> None:
    """Removing the entry re-allows the series; nothing is deleted implicitly."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event, title="Morden im Norden (118)", subtitle="Spielfilm Deutschland 2024"
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.registry.add_series_exclusion("mordenimnorden", "Morden im Norden")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                blocked = await web.post("/api/reconcile")
                removed = await web.delete("/api/exclusions/mordenimnorden")
                allowed = await web.post("/api/reconcile")
        return blocked, removed, allowed

    blocked, removed, allowed = asyncio.run(run())

    assert blocked.json()["timers_added"] == 0
    assert removed.status_code == 200
    assert allowed.json()["timers_added"] == 1


def test_a_root_the_rescan_cannot_read_keeps_its_recordings(tmp_path: Path) -> None:
    """A share that is briefly gone must not empty the library it belongs to."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    archive = tmp_path / "archive"
    transcoded = tmp_path / "transcoded"
    for folder, name in ((archive, "Wilsberg - Tote Hose"), (transcoded, "Tatort - Dunkelfeld")):
        folder.mkdir(parents=True)
        (folder / f"{name}.mkv").write_bytes(b"\0" * 16)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/library/rescan", json={"roots": [str(archive), str(transcoded)]})
                # The archive becomes unreadable between two scans.
                for entry in archive.iterdir():
                    entry.unlink()
                archive.rmdir()
                await web.post("/api/library/rescan", json={"roots": [str(archive), str(transcoded)]})
                return await web.get("/api/library", params={"q": "Wilsberg"})

    assert asyncio.run(run()).json()["total"] == 1
def test_pending_search_marks_a_copy_already_in_the_library(tmp_path: Path) -> None:
    """The recording-drive result names the existing library copy, not a false unique."""
    library = tmp_path / "library"
    library.mkdir()
    title = "Mein Großvater - Der Nazi"
    subtitle = "Schuld und Schweigen in der eigenen Familie"
    existing = library / f"{title} - {subtitle}.mkv"
    existing.write_bytes(b"video")

    pool = tmp_path / "recording_pool" / "re_encode"
    pool.mkdir(parents=True)
    stem = f"{title}_2026-11-08-20-13-09-ARD alpha HD (AC3,deu)"
    (pool / f"{stem}.ts").write_bytes(b"recording")
    (pool / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[0]\nDuration=00:30:00\n"
        f"Title={title}\nInfo={subtitle}\nCharset=255\n",
        encoding="utf-8",
    )

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["media"]["pending_paths"] = [str(pool)]
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": [str(library)]})
                response = await web.get(
                    "/api/library", params={"q": f"{title} {subtitle}", "pending": "true"}
                )
                return response.json()

    result = asyncio.run(run())

    assert result["total"] == 1
    assert result["recordings"][0]["path"] == existing.as_posix()
    assert result["pending"][0]["library_matches"] == [existing.as_posix()]


def test_global_added_date_filter_excludes_old_pending_recordings(tmp_path: Path) -> None:
    pool = tmp_path / "recording_pool" / "recording"
    pool.mkdir(parents=True)
    recordings = (
        ("Old Recording_2024-01-11-23-38-00-arte HD (deu)", "11.01.2024"),
        ("Recent Recording_2026-11-20-19-38-00-arte HD (deu)", "20.11.2026"),
    )
    for stem, recorded_date in recordings:
        (pool / f"{stem}.ts").write_bytes(b"recording")
        title = stem.split("_")[0]
        (pool / f"{stem}.txt").write_text(
            f"[0]\nDate={recorded_date}\nTime=23:38:00\nDuration=00:30:00\n"
            f"Title={title}\nInfo=Documentary\n",
            encoding="utf-8",
        )

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["media"]["pending_paths"] = [str(pool)]
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                response = await web.get(
                    "/api/library",
                    params={
                        "pending": "true",
                        "from_date": "2026-11-15",
                        "to_date": "2026-11-21",
                    },
                )
                return response.json()

    result = asyncio.run(run())

    assert [row["name"] for row in result["pending"]] == ["Recent Recording - Documentary"]


def test_pending_library_match_respects_release_year_suffix(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    name = "Schweres Erbe - Film von Alice"
    other_year = library / f"{name}.mkv"
    other_year.write_bytes(b"old film")
    other_year.with_suffix(".txt").write_text(
        "[0]\nInfo=Film von Alice\nDescription=Dokumentation, Deutschland 2019|Plot.\n",
        encoding="utf-8",
    )
    same_year = library / f"{name} (2024).mkv"
    same_year.write_bytes(b"right film")
    same_year.with_suffix(".txt").write_text(
        "[0]\nInfo=Film von Alice\nDescription=Dokumentation, Deutschland 2024|Plot.\n",
        encoding="utf-8",
    )

    pool = tmp_path / "recording_pool" / "re_encode"
    pool.mkdir(parents=True)
    stem = "Schweres Erbe_2026-11-08-20-13-09-ARD alpha HD (AC3,deu)"
    (pool / f"{stem}.ts").write_bytes(b"recording")
    (pool / f"{stem}.txt").write_text(
        "[0]\nDuration=00:30:00\nTitle=Schweres Erbe\nInfo=Film von Alice\n"
        "Description=Dokumentation, Deutschland 2024|Plot.\n",
        encoding="utf-8",
    )

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["media"]["pending_paths"] = [str(pool)]
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": [str(library)]})
                response = await web.get(
                    "/api/library", params={"q": "Schweres Erbe", "pending": "true"}
                )
                return response.json()

    result = asyncio.run(run())

    assert result["pending"][0]["library_matches"] == [same_year.as_posix()]



def test_pending_recording_siblings_are_read_by_sidecar_api(tmp_path: Path) -> None:
    pool = tmp_path / "recording_pool" / "recording"
    pool.mkdir(parents=True)
    stem = "#unsereKinder_2026-11-10-20-13-06-Das Erste HD (AC3,deu)"
    recording = pool / f"{stem}.ts"
    recording.write_bytes(b"recording")
    txt = "[Media]\nCreated=09.11.2026 20:15:04\nChannel=Das Erste HD (AC3,deu)\n\n[0]\nDate=09.11.2026\nTime=20:15:00\nDuration=00:45:00\nTitle=#unsereKinder\nInfo=Film von Nick Glöckner\nDescription=Test plot.\n"
    log = "Das Erste HD (AC3,deu) 09/11/2026\n20:15:01 / 00:00:01 (~ 0,62 MB) PID 5356: AC3 Audio 5.1, 48 khz, 448 kbps\nrecording log contents\n"
    recording.with_suffix(".txt").write_text(txt, encoding="utf-8")
    recording.with_suffix(".log").write_text(log, encoding="utf-8")

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["media"]["pending_paths"] = [str(pool)]
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                params = {"path": recording.as_posix()}
                kinds = await web.get("/api/library/sidecars", params=params)
                info = await web.get("/api/library/sidecar", params={**params, "kind": "txt"})
                log_text = await web.get("/api/library/sidecar", params={**params, "kind": "log"})
                pending = await web.get(
                    "/api/library", params={"q": "unsereKinder", "pending": "true"}
                )
                return kinds, info, log_text, pending

    kinds, info, log_text, pending = asyncio.run(run())

    assert kinds.status_code == 200
    assert {"txt", "log", "description"}.issubset(kinds.json()["kinds"])
    assert info.text.replace("\r\n", "\n") == txt
    assert log_text.text.replace("\r\n", "\n") == log
    assert pending.status_code == 200
    assert pending.json()["pending"][0]["recorded_at"] == "2026-11-09T20:15:00"
    assert pending.json()["pending"][0]["audio"] == "5.1"


def test_the_decision_list_is_built_once_per_revision(tmp_path: Path) -> None:
    """Sixteen thousand rows are not rebuilt for every page load."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path, tmp_path / "state", client=FakeDvbms(),
        library_scanner=empty_library, start_scheduler=False,
    )
    service = app.state.timer_service

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                first = await web.get("/api/decisions")
                built = service._decisions_cache
                second = await web.get("/api/decisions")
                return first, built, second

    first, built, second = asyncio.run(run())

    assert first.json() == second.json()
    # The cache belongs to the revision the cycle produced.
    assert built is not None
    assert built[0] == service._decisions_revision


def test_a_title_on_both_lists_is_written_as_a_warning_with_a_link(tmp_path: Path) -> None:
    """The operator must be able to jump from the log to the decision row."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(dvbms.event, title="Alles gelogen")
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    # The key carries the kind and the release year; derive it like the service.
    from avior_mediamanagement.rules import canonical_movie_key, include_key as make_include_key

    patterns = service.config.series.episode_patterns
    key, label = make_include_key(
        "Alles gelogen", canonical_movie_key(dvbms.event), patterns
    )
    service.registry.add_movie_include(key, label)
    service.registry.add_series_exclusion("allesgelogen", "Alles gelogen")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                await web.get("/api/decisions")
                return await web.get("/api/log", params={"level": "warning"})

    payload = asyncio.run(run()).json()

    assert payload["total"] == 1
    entry = payload["entries"][0]
    assert entry["level"] == "warning"
    assert entry["area"] == "lists"
    assert "Include" in entry["message"] and "Exclude" in entry["message"]
    assert entry["link"].startswith("/?goto=decision&channel=")
    # The entry carries the click that removes the include entry again.
    assert "fix=remove-include" in entry["link"]
    assert "include_key=" in entry["link"]
    assert "title=Alles+gelogen" in entry["link"]
    assert (tmp_path / "state" / "application.log").is_file()


def test_the_log_filters_by_class_and_time(tmp_path: Path) -> None:
    from avior_mediamanagement.applog import ApplicationLog

    log = ApplicationLog(tmp_path)
    log.record("error", "cycle", "erster", key="a")
    log.record("warning", "lists", "zweiter", key="b")
    log.record("info", "library", "dritter", key="c")
    # Dasselbe Ereignis bleibt eine eigene Zeile pro Auftreten.
    log.record("warning", "lists", "zweiter", key="b")

    everything = log.entries()
    warnings = log.entries(level="warning")

    assert everything["total"] == 4
    assert everything["counts"] == {"error": 1, "warning": 2, "info": 1}
    assert warnings["total"] == 2
    assert all(entry["occurrences"] == 1 for entry in warnings["entries"])
    assert log.entries(since="2099-01-01")["total"] == 0


def test_a_broken_dvbms_read_names_its_cause_and_reaches_the_log(tmp_path: Path) -> None:
    """A 500 without a message cost an hour; the reason belongs in the answer."""
    from avior_mediamanagement.dvbms import DvbmsError

    class BrokenTimers(FakeDvbms):
        async def get_timers(self):
            raise DvbmsError("DVBMS request failed for /api/timerlist.html: no connection")

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path, tmp_path / "state", client=BrokenTimers(),
        library_scanner=empty_library, start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                timers = await web.get("/api/timers")
                return timers, await web.get("/api/log")

    response, log = asyncio.run(run())

    assert response.status_code == 502
    assert "no connection" in response.json()["detail"]
    assert any(entry["area"] == "dvbms" and entry["level"] == "error" for entry in log.json()["entries"])


def test_the_stored_timer_list_is_readable_again(tmp_path: Path) -> None:
    """JSON has no datetimes; a stored String fails on the first comparison."""
    import json as json_module
    from datetime import datetime as dt

    from avior_mediamanagement.app import _record_payload
    from avior_mediamanagement.domain import TimerRecord

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    state = tmp_path / "state"
    state.mkdir(parents=True)
    timer = TimerRecord(
        timer_id="1", guid=None, channel_id="channel-1", event_id="e1", pdc="p1",
        start=dt(2099, 11, 10, 20, 15), stop=dt(2099, 11, 10, 21, 45),
        title="Wilsberg", source=None, recording=False,
    )
    (state / "timers.json").write_text(json_module.dumps([_record_payload(timer)]), encoding="utf-8")

    class DeadDvbms(FakeDvbms):
        async def get_timers(self):
            raise AssertionError("the stored list answers; DVBMS must not be asked")

    app = create_app(
        config_path, state, client=DeadDvbms(),
        library_scanner=empty_library, start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.get("/api/timers")

    response = asyncio.run(run())

    assert response.status_code == 200
    assert response.json()["external"][0]["title"] == "Wilsberg"


def test_a_restart_does_not_read_the_timer_list_again(tmp_path: Path) -> None:
    """The cycle writes the list; a new process answers from what it wrote."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)

    class CountingDvbms(FakeDvbms):
        reads = 0

        async def get_timers(self):
            CountingDvbms.reads += 1
            return await super().get_timers()

    async def cycle() -> None:
        dvbms = CountingDvbms()
        app = create_app(
            config_path, tmp_path / "state", client=dvbms,
            library_scanner=empty_library, start_scheduler=False,
        )
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")

    asyncio.run(cycle())
    reads_after_cycle = CountingDvbms.reads

    async def after_restart():
        app = create_app(
            config_path, tmp_path / "state", client=CountingDvbms(),
            library_scanner=empty_library, start_scheduler=False,
        )
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                return await web.get("/api/timers")

    response = asyncio.run(after_restart())

    assert response.status_code == 200
    # The restart served its own state; the counting client stayed unused.
    assert CountingDvbms.reads == reads_after_cycle


def test_a_restart_answers_from_the_saved_index(tmp_path: Path) -> None:
    """The library is on disk: a new process must not look like an empty scan."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    media = tmp_path / "media"
    media.mkdir()
    (media / "Ein Film.mkv").write_bytes(b"\0" * 16)

    async def scan() -> dict:
        first = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)
        async with first.router.lifespan_context(first):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://test") as web:
                await web.post("/api/library/rescan", json={"roots": [str(media)]})
        return {"roots": [str(media)]}

    asyncio.run(scan())

    restarted = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)
    status = restarted.state.timer_service.status()

    assert status["library_movies"] == 1
    assert list(status["scanned_roots"]) == [str(media)]
    assert status["root_counts"] == {str(media): 1}


def test_the_library_answer_names_roots_the_scan_did_not_cover(tmp_path: Path) -> None:
    """An empty search must not claim the recording does not exist."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    covered = tmp_path / "covered"
    covered.mkdir()
    (covered / "Ein Film.mkv").write_bytes(b"\0" * 16)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/library/rescan", json={"roots": [str(covered)]})
                return await web.get("/api/library", params={"q": "Wilsberg"})

    response = asyncio.run(run()).json()

    assert response["total"] == 0
    # Both configured roots were left out of that scan.
    assert response["roots_configured"] == 2
    assert len(response["missing_roots"]) == 2
    assert "/media/tv" in response["missing_roots"]


def test_a_rescan_of_named_roots_keeps_the_rest_of_the_index(tmp_path: Path) -> None:
    """The quick rescan of the transcoded folders must not drop every other file."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    archive = tmp_path / "archive"
    transcoded = tmp_path / "transcoded"
    for folder, name in ((archive, "Wilsberg - Tote Hose"), (transcoded, "Tatort - Dunkelfeld")):
        folder.mkdir(parents=True)
        (folder / f"{name}.mkv").write_bytes(b"\0" * 16)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/library/rescan", json={"roots": [str(archive), str(transcoded)]})
                await web.post("/api/library/rescan", json={"roots": [str(transcoded)]})
                return await web.get("/api/library", params={"q": "Wilsberg"})

    assert asyncio.run(run()).json()["total"] == 1


def test_the_log_of_a_recording_is_read_once_per_library(tmp_path: Path, monkeypatch) -> None:
    """The background worker reads the log once; API pages use the stored row."""
    from avior_mediamanagement import library_metadata_worker as worker_module

    reads: list[str] = []
    original = worker_module.log_facts_for

    def counting(recording, **kwargs):
        reads.append(str(recording))
        return original(recording, **kwargs)

    monkeypatch.setattr(worker_module, "log_facts_for", counting)

    media = tmp_path / "media"
    media.mkdir()
    video = media / "Ein Film.mkv"
    video.write_bytes(b"\0" * 16)
    # A real recording log: the resolution sits in the stream's video PID line.
    fixture = (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8")
    video.with_suffix(".log").write_text(fixture, encoding="utf-8")

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), start_scheduler=False)
    service = app.state.timer_service

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": [str(media)]})
                for _ in range(500):
                    if service.library_metadata_worker.complete:
                        break
                    await asyncio.sleep(0.01)
                else:
                    raise AssertionError(
                        f"metadata indexing stalled at {service.library_metadata_worker.progress}"
                    )
                first = await web.get("/api/library", params={"q": "Ein Film"})
                second = await web.get("/api/library", params={"q": "Ein Film"})
        return first, second

    first, second = asyncio.run(run())

    assert first.json()["total"] == 1
    assert second.json()["recordings"][0]["resolution"] == "1280x720"
    assert len(reads) == 1


def test_the_search_filters_by_what_only_the_log_knows_and_pages_the_rest() -> None:
    """Airing date and length are checked before the page is cut."""
    from avior_mediamanagement.app import _apply_library_view_filters

    result = {
        "recordings": [
            {"name": "Neu", "genre": "krimi", "recorded_at": "2026-11-10T20:15:00", "duration_minutes": 90},
            {"name": "Kurz", "genre": "doku", "recorded_at": "2026-11-02T20:15:00", "duration_minutes": 20},
            {"name": "Ohne Log", "genre": "krimi", "recorded_at": None, "duration_minutes": None},
        ],
        "total": 3,
        "returned": 3,
    }

    by_date = _apply_library_view_filters(
        dict(result), genre=None, from_date="2026-11-05", to_date=None,
        min_minutes=None, max_minutes=None, limit=100, offset=0,
    )
    by_length = _apply_library_view_filters(
        dict(result), genre=None, from_date=None, to_date=None,
        min_minutes=60, max_minutes=None, limit=100, offset=0,
    )
    paged = _apply_library_view_filters(
        dict(result), genre="krimi", from_date=None, to_date=None,
        min_minutes=None, max_minutes=None, limit=1, offset=1,
    )

    assert [row["name"] for row in by_date["recordings"]] == ["Neu"]
    assert by_date["total"] == 1
    assert [row["name"] for row in by_length["recordings"]] == ["Neu"]
    assert [row["name"] for row in paged["recordings"]] == ["Ohne Log"]
    assert paged["total"] == 2


def test_a_decision_carries_whether_its_title_is_on_the_exclude_list(tmp_path: Path) -> None:
    """The row shows the exclusion state instead of offering the action again."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event, title="Morden im Norden (118)", subtitle="Spielfilm Deutschland 2024"
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.registry.add_series_exclusion("mordenimnorden", "Morden im Norden")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                return await web.get("/api/decisions")

    decisions = asyncio.run(run()).json()

    assert decisions[0]["excluded"] is True


def test_an_excluded_title_is_not_reported_as_included(tmp_path: Path) -> None:
    """`origin == operator` is true for an exclusion too; the list decides."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(dvbms.event, title="Wissen vor acht - Erde")
    app = create_app(
        config_path, tmp_path / "state", client=dvbms,
        library_scanner=empty_library, start_scheduler=False,
    )
    service = app.state.timer_service
    service.registry.add_series_exclusion("wissenvoracht", "Wissen vor acht")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
                return decisions, await web.get("/api/log")

    decisions, log = asyncio.run(run())

    row = decisions.json()[0]
    assert row["excluded"] is True
    assert row["included"] is False
    # Nothing claims a second list, so no warning is recorded either. The start
    # itself writes one INFO line, which is not this test's business.
    warnings = log.json()["entries"]
    assert [entry for entry in warnings if entry["level"] in ("warning", "error")] == []


def test_an_included_broadcast_is_recorded_without_any_rule(tmp_path: Path) -> None:
    """A broadcast the operator picked is recorded even when no rule wants it."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event,
        title="Alles gelogen",
        subtitle="Dokumentation",
        content_code=None,
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                plain = await web.post("/api/reconcile")
                added = await web.post(
                    "/api/includes",
                    json={"items": [{"key": "allesgelogen", "label": "Alles gelogen"}]},
                )
                # The request only schedules the cycle now, so run it here.
                cycle = await web.post("/api/reconcile")
                listing = await web.get("/api/includes")
                decisions = await web.get("/api/decisions")
        return plain, added, cycle, listing, decisions

    plain, added, cycle, listing, decisions = asyncio.run(run())

    assert plain.json()["timers_added"] == 0, "no rule should have matched"
    assert added.status_code == 200
    assert added.json()["added"] == 1
    assert added.json()["cycle"] == "next-scheduled"
    assert cycle.json()["timers_added"] == 1
    entry_row = listing.json()[0]
    assert entry_row["key"] == "movie:allesgelogen", "a one-off is included under its own identity"
    assert entry_row["label"] == "Alles gelogen"
    assert entry_row["kind"] == "movie"
    # The row carries what the view needs: how often it airs and when next.
    assert entry_row["airings"] >= 1
    assert entry_row["next_start"] is not None

    entry = decisions.json()[0]
    assert entry["action"] == "include"
    assert entry["origin"] == "operator"
    assert entry["reason"] == "selected by operator"


def test_an_operator_exclusion_outranks_an_operator_include(tmp_path: Path) -> None:
    """The exclusion is the stronger statement and must win."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event,
        title="Morden im Norden (118)",
        subtitle="Dokumentation",
        content_code=None,
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.registry.add_series_exclusion("mordenimnorden", "Morden im Norden")
    service.registry.add_movie_include("series:mordenimnorden", "Morden im Norden")

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                result = await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
        return result, decisions

    result, decisions = asyncio.run(run())

    assert result.json()["timers_added"] == 0
    assert decisions.json()[0]["action"] == "exclude"
    assert decisions.json()[0]["reason"] == "name excluded by operator"


def test_including_one_episode_covers_the_whole_series(tmp_path: Path) -> None:
    """Picking an episode means the series, not only that broadcast.

    Both episodes are present in the same EPG snapshot; including one of them
    must schedule the other as well.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    first = replace(
        dvbms.event,
        title="Morden im Norden (118)",
        subtitle="Krimiserie Deutschland 2024",
        content_code=None,
    )
    second = replace(
        first,
        title="Morden im Norden (119)",
        event_id="event-2",
        pdc="pdc-2",
        start=first.start + timedelta(days=1),
        stop=first.stop + timedelta(days=1),
    )

    async def two_events(_channel):
        return [first, second]

    dvbms.event = first
    dvbms.get_epg = two_events
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                plain = await web.post("/api/reconcile")
                included = await web.post(
                    "/api/includes",
                    json={
                        "items": [
                            {"key": "mordenimnorden118:2024", "label": "Morden im Norden (118)"}
                        ]
                    },
                )
                cycle = await web.post("/api/reconcile")
                listing = await web.get("/api/includes")
        return plain, included, cycle, listing

    plain, included, cycle, listing = asyncio.run(run())

    assert plain.json()["timers_added"] == 0
    assert included.status_code == 200
    assert included.json()["cycle"] == "next-scheduled"
    series_row = listing.json()[0]
    assert (series_row["key"], series_row["label"]) == ("series:mordenimnorden", "Morden im Norden")
    assert series_row["kind"] == "series"
    # Both episodes of the series are now scheduled.
    assert cycle.json()["timers_added"] == 2


def test_including_a_one_off_does_not_cover_a_different_film(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event, title="Alles gelogen", subtitle="Dokumentation", content_code=None
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post(
                    "/api/includes",
                    json={"items": [{"key": "allesgelogen", "label": "Alles gelogen"}]},
                )
                dvbms.event = replace(dvbms.event, title="Ein anderer Film", event_id="event-9")
                other = await web.post("/api/reconcile")
        return other

    other = asyncio.run(run())

    assert other.json()["timers_added"] == 0


def test_series_flag_is_decided_by_the_server_for_both_lists(tmp_path: Path) -> None:
    """The UI must not re-implement episode detection in another regex engine."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event, title="Morden im Norden (118)", subtitle="Spielfilm Deutschland 2024"
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
                timers = await web.get("/api/timers")
        return decisions, timers

    decisions, timers = asyncio.run(run())

    assert decisions.json()[0]["is_series"] is True
    assert timers.json()["managed"][0]["is_series"] is True
    # "Spielfilm" is a programme kind from the EPG Info line, independent of
    # the episode marker that makes this row a series.
    assert decisions.json()[0]["is_spielfilm"] is True
    assert timers.json()["managed"][0]["is_spielfilm"] is True


def test_cron_preview_and_full_run_override(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    write_config(path, schedule_at="22:30")
    client = FakeDvbms()
    app = create_app(path, tmp_path / "state", client=client, library_scanner=empty_library,
                     start_scheduler=False)
    service = app.state.timer_service

    async def run():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as web:
            preview = await web.post("/api/config/cron-preview", json={
                "expression": "15 4 * * 1-5", "timezone": "Europe/Berlin",
            })
            moment = datetime.fromisoformat(preview.json()["next_run"])
            assert (moment.hour, moment.minute) == (4, 15)
            assert moment.weekday() < 5 and moment.utcoffset() is not None
            for expression, zone in [("61 * * * *", "UTC"), ("* * * * *", "Unknown/Zone")]:
                response = await web.post("/api/config/cron-preview", json={
                    "expression": expression, "timezone": zone,
                })
                assert response.status_code == 422
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            config["timer"].update(reconcile_cron="15 4 * * 1-5", library_scan_cron="0 */2 * * *")
            saved = await web.put("/api/config", json={"yaml": yaml.safe_dump(config)})
            assert saved.status_code == 200
            assert saved.json()["config"]["timer"]["library_scan_cron"] == "0 */2 * * *"
            assert client.epg_reads == 0
            now = datetime(2026, 12, 31, 4, 0, tzinfo=ZoneInfo("Europe/Berlin"))
            assert service.next_run_delay(now) == 900
            service.epg_refreshed_at = datetime.now(ZoneInfo("Europe/Berlin")).replace(tzinfo=None)
            await service.reconcile_once()
            assert client.epg_reads and service.last_library is not None

    asyncio.run(run())


@pytest.mark.parametrize("simultaneous", [True, False])
def test_cron_scheduler_reloads_and_coalesces_scans(tmp_path, monkeypatch, simultaneous):
    from avior_mediamanagement import app as module

    path = tmp_path / "config.yaml"
    write_config(path)
    app = create_app(path, tmp_path / "state", client=FakeDvbms(), library_scanner=empty_library,
                     start_scheduler=False)
    service = app.state.timer_service
    service.last_run_at = datetime.now(ZoneInfo("UTC"))
    calls = []

    async def run():
        finished = asyncio.Event()

        async def full():
            calls.append("full")
            finished.set()

        async def scan():
            calls.append("scan")
            if len(calls) == 1:
                raise OSError("share unavailable")

        def occurrence(expression, zone, now):
            # One scan before the full cycle, or both due at the same instant.
            if expression == "0 * * * *" and not simultaneous:
                return now + timedelta(seconds=1 if calls else 0.01)
            return now + timedelta(seconds=0.04)

        monkeypatch.setattr(module, "next_cron_run", occurrence)
        monkeypatch.setattr(service, "reconcile_once", full)
        monkeypatch.setattr(service, "rescan_library", scan)
        task = asyncio.create_task(service.run_scheduler())
        try:
            await asyncio.sleep(0)
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            config["timer"].update(reconcile_cron="30 * * * *", library_scan_cron="0 * * * *")
            await service.update_config(yaml.safe_dump(config))
            await asyncio.wait_for(finished.wait(), timeout=2)
            assert calls == (["full"] if simultaneous else ["scan", "full"])
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_the_scheduler_waits_for_the_next_epg_refresh(tmp_path: Path) -> None:
    """A cycle follows an EPG refresh instead of repeating an identical plan."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    epg_interval = service.config.epg.refresh_interval_seconds
    retry = service.config.timer.reconciliation_interval_seconds
    now = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)

    service.last_status = "ok"
    service.epg_refreshed_at = now
    assert service.next_run_delay() > epg_interval - 5

    service.epg_refreshed_at = now - timedelta(seconds=epg_interval - 600)
    assert 500 < service.next_run_delay() <= 600

    # A stale snapshot is due now, so the floor decides.
    service.epg_refreshed_at = now - timedelta(seconds=epg_interval + 60)
    assert service.next_run_delay() == retry

    # A failed cycle retries instead of waiting a whole EPG interval.
    service.last_status = "error"
    service.epg_refreshed_at = now
    assert service.next_run_delay() == retry


def test_a_scheduled_cycle_waits_for_its_time(tmp_path: Path) -> None:
    """With a daily time the EPG interval no longer decides when a cycle runs."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path, schedule_at="22:30")
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_status = "ok"
    service.epg_refreshed_at = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)

    delay = service.next_run_delay()

    assert 0 < delay <= 24 * 3600


def test_a_scheduled_cycle_always_refreshes_the_epg(tmp_path: Path) -> None:
    """The one cycle of the day must not reconcile against yesterday's snapshot."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path, schedule_at="22:30")
    client = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=client,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.epg_refreshed_at = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)

    asyncio.run(service.reconcile_once())

    assert client.epg_reads > 0


def test_a_missing_epg_snapshot_uses_the_retry_delay(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    service.last_status = "ok"
    service.epg_refreshed_at = None

    assert service.next_run_delay() == service.config.timer.reconciliation_interval_seconds


def test_purging_removes_managed_timers_without_a_recorded_reason(tmp_path: Path) -> None:
    """Timers created before the journal kept a reason are removed and recreated.

    The point is that no managed timer is left without an explanation, so the
    purge deletes the unexplained ones and the cycle that follows plans the
    airings that are still wanted - this time with their reason.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service

    legacy = TimerRecord(
        timer_id="legacy-1",
        guid="{legacy-guid}",
        channel_id="channel-9",
        event_id="legacy-event",
        pdc="legacy-pdc",
        start=datetime.now() + timedelta(days=3),
        stop=datetime.now() + timedelta(days=3, minutes=45),
        title="Ein alter Timer",
        source="API",
        recording=False,
    )
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                # Seeded after the cycle: a managed timer that no longer matches
                # any airing is otherwise removed as obsolete before we can look
                # at it.
                dvbms.timers.append(legacy)
                operation = TimerOperation(
                    "legacy", "channel-9|legacy-event|legacy-pdc", "altertimer:2020", "add", "{}"
                )
                service.registry.record_pending(operation)
                service.registry.commit_operation("legacy", legacy)
                before = await web.get("/api/timers")
                purged = await web.post("/api/timers/purge-unreported")
                after = await web.get("/api/timers")
        return before, purged, after

    before, purged, after = asyncio.run(run())

    assert any(not t["reason_recorded"] for t in before.json()["managed"])
    assert purged.status_code == 200
    assert purged.json()["deleted"] == 1
    assert all(t["reason_recorded"] for t in after.json()["managed"])
    assert all(t["timer_id"] != "legacy-1" for t in after.json()["managed"] + after.json()["external"])


def _owned(event: EpgEvent, movie_key: str, *, timer_guid: str | None, timer_id: str | None) -> ManagedTimer:
    signature = timer_signature(
        TimerRecord(
            timer_id=timer_id or "0",
            guid=timer_guid,
            channel_id=event.channel_id,
            event_id=event.event_id,
            pdc=event.pdc,
            start=event.start,
            stop=event.stop,
            title=event.title,
            source=None,
            recording=False,
        )
    )
    return ManagedTimer(
        event_key=f"key-{movie_key}",
        movie_key=movie_key,
        timer_signature=signature,
        timer_guid=timer_guid,
        timer_id=timer_id,
        event_aliases=(),
        status="active",
    )


def test_preview_preserves_timer_owners_and_explains_claims_in_status_and_history(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    service = create_app(
        config_path, tmp_path / "state", client=dvbms, library_scanner=empty_library,
        start_scheduler=False,
    ).state.timer_service
    event = dvbms.event
    timer = TimerRecord(
        "412195", "{live}", event.channel_id, event.event_id, event.pdc,
        event.start, event.stop, event.title, None, False,
    )
    orphan = replace(timer, timer_id="55", guid="{other}", event_id="other", title="Andere Sendung")
    dvbms.timers = [timer, orphan]
    for key, saved in (
        ("channel-1|old|old-pdc", timer),
        ("channel-1|event-1|pdc-1", timer),
        ("channel-1|other|pdc-1", replace(orphan, timer_id="42", guid="{old}")),
    ):
        service.registry.record_pending(TimerOperation(
            key, key, saved.title, "add", json.dumps({"movie_key": saved.title}),
        ))
        service.registry.commit_operation(key, saved)
    before = service.registry.load_managed_timers()

    status = asyncio.run(service.reconcile_once(commit=False))

    assert status["status"] == "ok", status
    assert service.registry.load_managed_timers() == before
    assert status["timers_reclaimed"] == 0
    messages = status["reconciliation_conflicts"]
    run = service.run_history.get(service.run_history.recent(1)[0].run_id)
    assert list(run.conflicts) == messages
    message, = messages
    for detail in (
        event.title, dvbms.channel.name, event.start.strftime("%d.%m.%Y %H:%M"),
        "412195", "Mehrere Einträge", "old-pdc", "pdc-1",
    ):
        assert detail in message


def test_duplicate_button_never_deletes_an_unproven_api_timer(tmp_path):
    from fastapi.testclient import TestClient

    app, _ = _movie_db_app(tmp_path, require_auth=False)
    service = app.state.timer_service
    event = service.client.event
    timer = TimerRecord("414848", "{first}", event.channel_id, event.event_id, event.pdc,
                        event.start, event.stop, "ZDFzeit", "API", False)
    twin = replace(timer, timer_id="414849", guid="{second}")
    service.client.timers = [twin, timer]
    key = "channel-1|event-1|pdc-1"
    service.registry.record_pending(TimerOperation("add", key, "zdfzeit", "add", "{}"))
    service.registry.commit_operation("add", timer)
    with TestClient(app) as web:
        response = web.post("/api/timers/delete-duplicates")
        assert response.status_code == 200 and response.json()["deleted"] == 0
        assert service.client.timers == [twin, timer]


def test_real_timer_twins_are_reported_once_with_both_ids(tmp_path):
    from avior_mediamanagement.timer_conflicts import format_timer_conflicts
    from avior_mediamanagement.registry import TimerRegistry

    registry = TimerRegistry(tmp_path / "registry.sqlite")
    event = FakeDvbms().event
    timer = TimerRecord("414848", "{first}", event.channel_id, event.event_id, event.pdc,
                        event.start, event.stop, "ZDFzeit", "API", False)
    twin = replace(timer, timer_id="414849", guid="{second}")
    key = "channel-1|event-1|pdc-1"
    old = "channel-1|old|old"
    for slot in (key, old):
        registry.record_pending(TimerOperation(slot, slot, "zdfzeit", "add", '{"movie_key":"zdfzeit"}'))
        registry.commit_operation(slot, timer)
    assert registry.prune_duplicate_owners([timer, twin]) == 0
    conflicts = [f"ambiguous timer ownership for {slot}" for slot in (key, old)]
    registry.reclaim_ownership([timer, twin], conflicts)
    message, = format_timer_conflicts(conflicts, registry, [timer, twin], [event], {event.channel_id: "ZDF"})
    assert all(text in message for text in ("Doppelte DVBMS-Timer", "414848", "414849", "ZDFzeit", "ZDF"))
    assert len(registry.load_managed_timers()) == 2
    assert not format_timer_conflicts(
        [f"{key}: duplicate live timer beside the assigned one"], registry, [timer], [event], {}
    )


def test_timer_conflicts_distinguish_candidates_planned_airings_and_reclaim(tmp_path: Path) -> None:
    from avior_mediamanagement.timer_conflicts import format_timer_conflicts
    from avior_mediamanagement.registry import TimerRegistry

    dvbms = FakeDvbms()
    event = dvbms.event
    key = "channel-1|event-1|pdc-1"
    other = "channel-1|old|old-pdc"
    timer = TimerRecord(
        "51", "{live}", event.channel_id, event.event_id, event.pdc,
        event.start, event.stop, "Live-Titel", None, False,
    )
    registry = TimerRegistry(tmp_path / "registry.sqlite")
    payload = json.dumps({
        "title": "Alter Titel", "channel_id": event.channel_id, "start": "2026-03-02T18:45:00",
    })
    for k in (key, other):
        registry.record_pending(TimerOperation(k, k, "movie", "add", payload))
        registry.commit_operation(k, replace(timer, timer_id="0", guid=None, title="Alter Titel"))
    raw = [
        f"ambiguous timer ownership for {key}",
        f"multiple planned airings for timer 51: {key}",
        f"timer 51 matches several registry rows: {key}, {other}",
        f"{other}: 2 unclaimed live timers match",
        f"{key}: duplicate live timer beside the assigned one",
        f"{key}: 2 unclaimed timers answer to our payload",
        f"timer add was not confirmed for {key}",
        f"could not safely update timer for {key}",
        "other conflict",
    ]
    messages = format_timer_conflicts(
        raw, registry, [timer, replace(timer, timer_id="52", guid="{second}")],
        [event], {event.channel_id: dvbms.channel.name},
    )
    candidates, planned, duplicate, orphan, payload_match, added, edited, unknown = messages
    assert "Mehrere DVBMS-Timer" in candidates and "51" in candidates and "52" in candidates
    assert "geplante Ausstrahlungen" in planned and event.title in planned and "51" in planned
    assert "Alter Titel" in orphan and "02.03.2026 18:45" in orphan and "2" in orphan
    assert "Doppelte DVBMS-Timer" in duplicate and "Live-Titel" in duplicate
    assert "2" in payload_match and "gespeicherten" in payload_match
    assert event.title in added and "nicht bestätigt" in added
    assert event.title in edited and "aktualisieren" in edited
    assert all(dvbms.channel.name in message for message in messages[:-1])
    assert unknown == "other conflict"
def test_an_owner_is_found_by_signature_when_ids_changed() -> None:
    """DVBMS renumbers timers, so the signature is the only stable link."""
    dvbms = FakeDvbms()
    event = dvbms.event
    timer = TimerRecord(
        timer_id="99",
        guid="{renumbered}",
        channel_id=event.channel_id,
        event_id=event.event_id,
        pdc=event.pdc,
        start=event.start,
        stop=event.stop,
        title=event.title,
        source=None,
        recording=False,
    )
    owner = _owned(event, "allesgelogen:2024", timer_guid="{stale}", timer_id="1")
    service = type("Service", (), {"last_decisions": [{"event": event, "movie_key": "allesgelogen:2024"}]})()

    lookup = TimerApplication.build_timer_lookup(service, [owner])
    assert TimerApplication.movie_key_for_timer(service, timer, [owner], lookup) == "allesgelogen:2024"


def test_two_owners_matching_one_timer_leave_the_movie_key_unknown() -> None:
    dvbms = FakeDvbms()
    event = dvbms.event
    timer = TimerRecord(
        timer_id="99",
        guid="{renumbered}",
        channel_id=event.channel_id,
        event_id=event.event_id,
        pdc=event.pdc,
        start=event.start,
        stop=event.stop,
        title=event.title,
        source=None,
        recording=False,
    )
    first = _owned(event, "allesgelogen:2024", timer_guid="{a}", timer_id="1")
    second = _owned(event, "allesgelogen:2025", timer_guid="{b}", timer_id="2")
    service = type("Service", (), {"last_decisions": []})()

    lookup = TimerApplication.build_timer_lookup(service, [first, second])
    assert TimerApplication.movie_key_for_timer(service, timer, [first, second], lookup) is None


def test_decisions_stay_readable_when_the_cycle_fails_after_classifying(tmp_path: Path) -> None:
    """The classifications are published before the plan phase runs.

    They were published as Decision objects, so a failure in the plan left the
    endpoint failing on every request with "'Decision' object is not
    subscriptable" instead of returning the decisions it already had.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()

    async def broken_timers():
        raise DvbmsError("DVBMS is unavailable")

    dvbms.get_timers = broken_timers
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                return await web.get("/api/decisions")

    decisions = asyncio.run(run())

    assert decisions.status_code == 200
    assert decisions.json()[0]["event"]["title"]
    assert decisions.json()[0]["timer_reason"] == "the plan did not run in this cycle"


def test_the_lookup_reads_decisions_that_are_not_encoded_yet() -> None:
    """During the plan phase last_decisions holds Decision objects.

    They were skipped, so every timer lost its movie identity for the length of
    a cycle - the overview showed "Movie identity unresolved" for all of them.
    """
    dvbms = FakeDvbms()
    event = dvbms.event
    timer = TimerRecord(
        timer_id="99",
        guid="{live}",
        channel_id=event.channel_id,
        event_id=event.event_id,
        pdc=event.pdc,
        start=event.start,
        stop=event.stop,
        title=event.title,
        source=None,
        recording=False,
    )
    decision = Decision(event, "allesgelogen:2024", "include", "rule: feature-film", 1.0)
    service = type("Service", (), {"last_decisions": [decision]})()

    lookup = TimerApplication.build_timer_lookup(service, [])
    found = TimerApplication.movie_key_for_timer(service, timer, [], lookup)

    assert found == "allesgelogen:2024"


def test_the_timer_list_is_not_read_from_dvbms_on_every_request(tmp_path: Path) -> None:
    """The overview reloads on a timer; each read costs DVBMS 4.4 MB.

    The browser alone was enough to saturate the Media Server, whose own timer
    list requests then timed out.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    reads = 0
    original = dvbms.get_timers

    async def counted():
        nonlocal reads
        reads += 1
        return await original()

    dvbms.get_timers = counted
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                for _ in range(3):
                    await web.get("/api/timers")
        return reads

    assert asyncio.run(run()) == 1


def test_the_scheduler_does_not_reconcile_on_startup() -> None:
    """A restart must not turn into an unrequested run against DVBMS.

    The first cycle waits one interval; the GUI and POST /api/reconcile remain
    the manual ways to start one.
    """
    from types import SimpleNamespace

    calls: list[str] = []

    class Fake:
        config = SimpleNamespace(timer=SimpleNamespace(reconcile_cron=None, library_scan_cron=None))
        _schedule_changed = asyncio.Event()
        last_run_at = datetime.now(ZoneInfo("Europe/Berlin"))

        async def reconcile_once(self):
            calls.append("reconciled")
            return {}

        def next_run_delay(self, now) -> float:
            return 0.05

    async def run():
        task = asyncio.create_task(TimerApplication.run_scheduler(Fake()))
        # Nothing may run before the first interval has passed.
        await asyncio.sleep(0)
        before = list(calls)
        for _ in range(200):
            if calls:
                break
            await asyncio.sleep(0.005)
        after = list(calls)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return before, after

    before, after = asyncio.run(run())

    assert before == []
    assert after == ["reconciled"]


def test_the_decisions_survive_a_restart_without_a_new_cycle(tmp_path: Path) -> None:
    """A container update must not blank the candidate list.

    The first cycle waits one interval now, so the last cycle's decisions are
    read back from the state directory instead of starting empty.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    state = tmp_path / "state"

    first = create_app(
        config_path,
        state,
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def reconcile():
        async with first.router.lifespan_context(first):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://test") as web:
                await web.post("/api/reconcile")

    asyncio.run(reconcile())
    assert (state / "decisions.json").is_file()

    restart_client = FakeDvbms()
    reads = 0
    original = restart_client.get_epg

    async def counted(channel):
        nonlocal reads
        reads += 1
        return await original(channel)

    restart_client.get_epg = counted
    second = create_app(
        config_path,
        state,
        client=restart_client,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def read():
        async with second.router.lifespan_context(second):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://test") as web:
                return await web.get("/api/decisions")

    decisions = asyncio.run(read())

    assert decisions.status_code == 200
    assert decisions.json()[0]["event"]["title"] == "Alles gelogen"
    assert reads == 0


def test_one_included_part_records_the_other_parts_of_the_broadcast() -> None:
    """Two parts carry different prose, so only one of them matches a keyword.

    An operator wants the series, not part one, so an unresolved part of an
    included series is recorded too.
    """
    from avior_mediamanagement.config import EpisodePattern

    patterns = (EpisodePattern(name="folge-gesamt", pattern=r"\s*\(\s*\d{1,6}\s*/\s*\d{1,6}\s*\)\s*$"),)
    base = FakeDvbms().event

    def part(title: str, action: str):
        event = replace(base, title=title)
        return Decision(event, canonical_movie_key(event), action, "rule doku-keywords matched", 1.0)

    decisions = [
        part("Unbekanntes Madagaskar (1/2)", "include"),
        part("Unbekanntes Madagaskar (2/2)", "unresolved"),
        part("Ein Film", "unresolved"),
    ]

    result = _apply_series_inclusion(decisions, patterns)

    assert [decision.action for decision in result] == ["include", "include", "unresolved"]
    assert result[1].origin == "series"
    assert "multi-part broadcast" in result[1].reason


def test_a_series_include_never_overrides_an_explicit_exclusion() -> None:
    from avior_mediamanagement.config import EpisodePattern

    patterns = (EpisodePattern(name="folge-gesamt", pattern=r"\s*\(\s*\d{1,6}\s*/\s*\d{1,6}\s*\)\s*$"),)
    base = FakeDvbms().event

    def part(title: str, action: str):
        event = replace(base, title=title)
        return Decision(event, canonical_movie_key(event), action, "rule", 1.0)

    decisions = [
        part("Unbekanntes Madagaskar (1/2)", "include"),
        part("Unbekanntes Madagaskar (2/2)", "exclude"),
    ]

    result = _apply_series_inclusion(decisions, patterns)

    assert [decision.action for decision in result] == ["include", "exclude"]


def test_a_plain_episode_counter_does_not_pull_in_the_whole_series() -> None:
    """Grouping by "(4402)" would schedule three weeks of a daily series.

    Only "(1/2)" marks the parts of one broadcast; a plain counter names
    episodes that are each their own recording.
    """
    from avior_mediamanagement.config import EpisodePattern

    patterns = (
        EpisodePattern(name="folge-gesamt", pattern=r"\s*\(\s*\d{1,6}\s*/\s*\d{1,6}\s*\)\s*$"),
        EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),
    )
    base = FakeDvbms().event

    def part(title: str, action: str):
        event = replace(base, title=title)
        return Decision(event, canonical_movie_key(event), action, "rule", 1.0)

    decisions = [
        part("Dahoam is Dahoam (4401)", "include"),
        part("Dahoam is Dahoam (4402)", "unresolved"),
        part("Unbekanntes Madagaskar (1/2)", "include"),
        part("Unbekanntes Madagaskar (2/2)", "unresolved"),
    ]

    result = _apply_series_inclusion(decisions, patterns)

    assert [decision.action for decision in result] == [
        "include",
        "unresolved",
        "include",
        "include",
    ]


def test_an_episode_of_a_recorded_series_is_included_without_a_rule() -> None:
    """The library already holds the series, so the next episode is wanted."""
    from avior_mediamanagement.config import EpisodePattern
    from avior_mediamanagement.library import LibraryIndex

    patterns = (EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),)
    base = FakeDvbms().event

    def part(title: str):
        event = replace(base, title=title)
        return Decision(event, canonical_movie_key(event), "unresolved", "no rule", None, "unresolved")

    recorded = MovieFile(
        path=Path("/media/tv/KrimiHD/Morden im Norden/Heiter bis tödlich - Morden im Norden (3) - Mann am Spieß.mkv"),
        canonical_key="heiterbistödlichmordenimnorden3mannamspieß",
        aliases=(),
        year=None,
        log_status="missing",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
    )
    library = LibraryIndex(movies=(recorded,), by_canonical_key={}, scan_errors=())

    result = _apply_library_series(
        [part("Morden im Norden (118)"), part("Ein Film ohne Zähler")],
        patterns,
        library,
    )

    assert result[0].action == "include"
    assert result[0].origin == "library"
    assert result[1].action == "unresolved"


def test_a_release_year_does_not_make_a_film_a_series() -> None:
    """Library names end with "(2024)" for the release year, not an episode."""
    from avior_mediamanagement.app import _library_series_keys
    from avior_mediamanagement.library import LibraryIndex

    def movie(name: str) -> MovieFile:
        return MovieFile(
            path=Path("/media/tv/FilmeHD") / name,
            canonical_key=normalize_title(name),
            aliases=(),
            year=None,
            log_status="unknown",
            metadata=None,
            duration_seconds=None,
            width=None,
            height=None,
            audio_codecs=(),
            audio_channels=(),
        )

    library = LibraryIndex(
        movies=(
            movie("Alles gelogen (2024).mkv"),
            movie("Morden im Norden (3) - Mann am Spieß.mkv"),
        ),
        by_canonical_key={},
        scan_errors=(),
    )

    from_episodes, from_folders = _library_series_keys(library, ())

    assert not any("allesgelogen" in key for key in from_episodes)
    assert any(key == "mordenimnorden" for key in from_episodes)
    # One file per folder is a film, not a series worth completing.
    assert not from_folders


def test_a_series_without_a_marker_is_not_completed_automatically() -> None:
    """A folder alone cannot tell a documentary series from a daily magazine.

    "Tracks East" carries its episode in the subtitle, but so does "Hamburg
    Journal" - 773 airings would follow the folder signal in one snapshot. Those
    series are recorded with the Include button, which covers every airing of
    the title.
    """
    from avior_mediamanagement.config import EpisodePattern
    from avior_mediamanagement.library import LibraryIndex

    patterns = (EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),)
    base = FakeDvbms().event

    def decision_for(title: str):
        event = replace(base, title=title, subtitle="Nordkorea - Unterschätzte Macht?")
        return Decision(event, canonical_movie_key(event), "unresolved", "no rule", None, "unresolved")

    def episode(name: str) -> MovieFile:
        return MovieFile(
            path=Path("/media/tv/DokHD/Tracks East") / name,
            canonical_key=normalize_title(name),
            aliases=(),
            year=None,
            log_status="unknown",
            metadata=None,
            duration_seconds=None,
            width=None,
            height=None,
            audio_codecs=(),
            audio_channels=(),
        )

    library = LibraryIndex(
        movies=(
            episode("Tracks East - Die.mkv"),
            episode("Tracks East - Parallelwelten im Krieg.mkv"),
        ),
        by_canonical_key={},
        scan_errors=(),
    )

    result = _apply_library_series(
        [decision_for("Tracks East"), decision_for("Tracks")],
        patterns,
        library,
    )

    assert [decision.action for decision in result] == ["unresolved", "unresolved"]


def test_the_daily_schedule_points_at_the_next_occurrence() -> None:
    from datetime import datetime, time

    from avior_mediamanagement.app import seconds_until

    morning = datetime(2026, 10, 28, 9, 0)
    evening = datetime(2026, 10, 28, 23, 0)

    assert seconds_until(morning, time(22, 30)) == 13.5 * 3600
    assert seconds_until(evening, time(22, 30)) == 23.5 * 3600
    # A moment that has just passed waits for tomorrow, but never below a second.
    assert seconds_until(datetime(2026, 10, 28, 22, 30), time(22, 30)) == 24 * 3600


def test_saving_the_config_does_not_start_a_reconcile(tmp_path: Path) -> None:
    """A save stores the file; the next scheduled cycle applies it."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                saved = await web.put("/api/config", json={"yaml": config_path.read_text(encoding="utf-8")})
                timers = await web.get("/api/timers")
        return saved, timers

    saved, timers = asyncio.run(run())

    assert saved.status_code == 200
    assert saved.json()["saved"] is True
    assert saved.json()["reconcile"] == "next-scheduled"
    assert dvbms.add_calls == 0
    assert timers.json()["managed"] == []


def test_a_state_without_a_recorded_run_reconciles_at_once() -> None:
    """A fresh state directory means the timer state is unknown."""
    from types import SimpleNamespace

    calls: list[str] = []

    class Fake:
        config = SimpleNamespace(timer=SimpleNamespace(reconcile_cron=None, library_scan_cron=None))
        _schedule_changed = asyncio.Event()
        last_run_at = None

        async def reconcile_once(self):
            calls.append("reconciled")
            return {}

        def next_run_delay(self, now) -> float:
            return 30.0

    async def run():
        task = asyncio.create_task(TimerApplication.run_scheduler(Fake()))
        await asyncio.sleep(0.05)
        calls_now = list(calls)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return calls_now

    assert asyncio.run(run()) == ["reconciled"]


def test_the_last_run_survives_a_restart(tmp_path: Path) -> None:
    """The overview must not fall back to "not run yet" after an update."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    state = tmp_path / "state"

    first = create_app(
        config_path,
        state,
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def cycle():
        async with first.router.lifespan_context(first):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://test") as web:
                await web.post("/api/reconcile")

    asyncio.run(cycle())
    assert (state / "last-run.json").is_file()

    second = create_app(
        config_path,
        state,
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def read():
        async with second.router.lifespan_context(second):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://test") as web:
                return await web.get("/api/status")

    payload = asyncio.run(read()).json()

    assert payload["last_run_at"] is not None
    assert payload["status"] != "not-run"
    assert payload["timers_added"] == 1


def test_the_decision_carries_the_name_avior_go_writes(tmp_path: Path) -> None:
    """The plan groups by the recorded name, so the list has to show it.

    A film whose Info line the exclusions remove keeps the bare title; a series
    episode keeps its subtitle and is therefore its own plan unit.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                return await web.get("/api/decisions")

    payload = asyncio.run(run()).json()

    # Without an Avior connection there are no exclusion lists, so the Info line
    # stays part of the name.
    assert payload[0]["file_name"] == "Alles gelogen - Spielfilm Deutschland 2024"


def test_a_foreign_timer_is_reported_when_the_recording_is_good(tmp_path: Path) -> None:
    """Capacity is the reason: a foreign timer for a recorded film is waste.

    Nothing is deleted by the check itself; the endpoint reports the timer and
    its reason.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    recorded = MovieFile(
        path=Path("/media/tv/FilmeHD/Alles gelogen.mkv"),
        canonical_key="allesgelogen",
        aliases=(),
        year=2024,
        log_status="current",
        metadata=None,
        duration_seconds=5280.0,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(6,),
        info_line="Spielfilm Deutschland 2024",
    )
    library = LibraryIndex(
        movies=(recorded,),
        by_canonical_key={"allesgelogen": (recorded,)},
        scan_errors=(),
        by_name_key={"allesgelogen": (recorded,)},
    )
    good_log = LogFacts(
        current_format=True,
        complete=True,
        errors=0,
        width=1920,
        height=1080,
        duration_seconds=5280,
        multichannel=True,
        include_hits=(),
    )
    foreign = TimerRecord(
        timer_id="77",
        guid="{foreign}",
        channel_id=dvbms.event.channel_id,
        event_id=dvbms.event.event_id,
        pdc=dvbms.event.pdc,
        start=dvbms.event.start,
        stop=dvbms.event.stop,
        title=dvbms.event.title,
        source="Search:Alles",
        recording=False,
    )
    dvbms.timers = [foreign]

    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        # The Info line is what avior-go strips from a film name.
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, cache=None, **_kwargs: library,
        log_reader=lambda movie: good_log,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                cycle = await web.post("/api/reconcile")
                status = await web.get("/api/status")
                return await web.get("/api/timers/redundant-external"), cycle, status

    response, cycle, status = asyncio.run(run())
    payload = response.json()

    assert response.status_code == 200, (payload, cycle.json(), status.json().get("last_error"))
    assert payload["count"] >= 1
    assert payload["examples"][0]["timer_id"] == "77"


def test_a_tier_copy_makes_a_foreign_timer_redundant(tmp_path: Path) -> None:
    """The copy Avior-Go kept as "Film (720p, STEREO)" counts as the recording."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    recorded = MovieFile(
        path=Path("/media/tv/FilmeHD1/Alles gelogen (720p, STEREO).mkv"),
        canonical_key="allesgelogen720pstereo",
        aliases=(),
        year=2024,
        log_status="current",
        metadata=None,
        duration_seconds=5280.0,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line="Spielfilm Deutschland 2024",
    )
    library = LibraryIndex(
        movies=(recorded,),
        by_canonical_key={"allesgelogen720pstereo": (recorded,)},
        scan_errors=(),
        # The plain name does not answer: only the tier lookup can find the file.
        by_name_key={},
    )
    good_log = LogFacts(
        current_format=True,
        complete=True,
        errors=0,
        width=1280,
        height=720,
        duration_seconds=5280,
        multichannel=False,
        include_hits=(),
    )
    foreign = TimerRecord(
        timer_id="79",
        guid="{foreign-tier}",
        channel_id=dvbms.event.channel_id,
        event_id=dvbms.event.event_id,
        pdc=dvbms.event.pdc,
        start=dvbms.event.start,
        stop=dvbms.event.stop,
        title=dvbms.event.title,
        source="Search:Alles",
        recording=False,
    )
    dvbms.timers = [foreign]

    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, cache=None, **_kwargs: library,
        log_reader=lambda movie: good_log,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                cycle = await web.post("/api/reconcile")
                status = await web.get("/api/status")
                return await web.get("/api/timers/redundant-external"), cycle, status

    response, cycle, status = asyncio.run(run())
    payload = response.json()

    assert response.status_code == 200, (payload, cycle.json(), status.json().get("last_error"))
    assert payload["count"] >= 1
    assert payload["examples"][0]["timer_id"] == "79"


def test_the_redundancy_check_works_without_an_injected_reader(tmp_path: Path) -> None:
    """Production passes no log reader; the service builds the planner's default.

    Without that fallback the endpoint answered 500 instead of reporting that
    the recording has no usable log.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    recorded = MovieFile(
        path=Path("/media/tv/FilmeHD/Alles gelogen.mkv"),
        canonical_key="allesgelogen",
        aliases=(),
        year=2024,
        log_status="unknown",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        info_line="Spielfilm Deutschland 2024",
    )
    library = LibraryIndex(
        movies=(recorded,),
        by_canonical_key={"allesgelogen": (recorded,)},
        scan_errors=(),
        by_name_key={"allesgelogen": (recorded,)},
    )
    foreign = TimerRecord(
        timer_id="78",
        guid="{foreign-2}",
        channel_id=dvbms.event.channel_id,
        event_id=dvbms.event.event_id,
        pdc=dvbms.event.pdc,
        start=dvbms.event.start,
        stop=dvbms.event.stop,
        title=dvbms.event.title,
        source="Search:Alles",
        recording=False,
    )
    dvbms.timers = [foreign]

    # app_factory, not the test wrapper: the wrapper injects a healthy log
    # reader, and this test is about the service building its own.
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, cache=None, **_kwargs: library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                return await web.get("/api/timers/redundant-external")

    response = asyncio.run(run())

    assert response.status_code == 200, response.json()
    # No .log beside the file, so its quality is unknown and the timer stays.
    assert response.json()["count"] == 0, response.json()["examples"]


def test_a_timer_without_a_matching_airing_still_gets_its_recorded_name() -> None:
    """The episode survives in the journal after the EPG dropped the airing.

    Falling back to the movie key would collapse every episode of a series into
    one cap entry, which is the bug this replaces.
    """
    from avior_mediamanagement.app import _generated_file_name_from_parts

    assert _generated_file_name_from_parts(
        "Abenteuer Wildnis", "Island", (), ()
    ) == "Abenteuer Wildnis - Island"
    # A film keeps its bare title because the Info line is excluded.
    assert _generated_file_name_from_parts(
        "Alles gelogen", "Spielfilm Deutschland 2024", (), ("Spielfilm",)
    ) == "Alles gelogen"


def test_a_foreign_timer_duplicating_a_managed_broadcast_is_redundant(tmp_path: Path) -> None:
    """Two channels of one broadcaster air the same film at the same time.

    The managed timer records it; the foreign one would write the same file
    again. A different programme at the same time must stay.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        log_reader=lambda movie: None,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                created = (await web.get("/api/timers")).json()["managed"]
                original = created[0]
                twin = TimerRecord(
                    timer_id="900",
                    guid="{twin}",
                    channel_id="other-channel",
                    event_id=None,
                    pdc=None,
                    start=datetime.fromisoformat(original["start"]),
                    stop=datetime.fromisoformat(original["stop"]),
                    title=original["title"],
                    source="Search:alt",
                    recording=False,
                )
                stranger = replace(twin, timer_id="901", guid="{stranger}", title="Ein anderer Film")
                dvbms.timers.extend([twin, stranger])
                # The endpoint reads the cached list; a cycle refreshes it.
                await web.post("/api/reconcile")
                return await web.get("/api/timers/redundant-external")

    payload = asyncio.run(run()).json()

    flagged = {entry["timer_id"] for entry in payload["examples"]}
    assert "900" in flagged, payload
    assert "901" not in flagged, payload


def test_one_programme_under_two_names() -> None:
    """A saved-search timer may carry the full name, the managed one the title."""
    from avior_mediamanagement.app import _same_programme

    assert _same_programme(
        "Unzertrennlich nach Verona", "Unzertrennlich nach Verona - Fernsehfilm Deutschland 2018"
    )
    # The length floor keeps short titles from swallowing longer series names.
    assert not _same_programme("Tatort", "Tatortreiniger")
    assert not _same_programme("Krüger aus Almanya", "Ein anderer Film")


def test_one_exclusion_covers_the_issues_of_a_magazine() -> None:
    """"rbb24 Reportage" was excluded once and has a new topic every week.

    The separator is what distinguishes an issue from a different programme that
    merely starts with the same words.
    """
    from avior_mediamanagement.app import _apply_series_exclusion

    excluded = {"rbb24reportage": "rbb24 Reportage", "unserland": "Unser Land"}

    def decision_for(title: str):
        event = replace(FakeDvbms().event, title=title)
        return Decision(event, canonical_movie_key(event), "include", "rule", 1.0)

    same = _apply_series_exclusion(decision_for("rbb24 Reportage: Häusliche Gewalt"), excluded, ())
    other_topic = _apply_series_exclusion(decision_for("NaturNah: Die Robbenwächter"), excluded, ())
    unrelated = _apply_series_exclusion(decision_for("Unser Land in den 60ern (1/4)"), excluded, ())

    assert same.action == "exclude"
    assert other_topic.action == "include", "kein Eintrag fuer NaturNah"
    assert unrelated.action == "include", "Unser Land in den 60ern ist eine andere Sendung"


def test_a_series_can_be_excluded_by_name(tmp_path: Path) -> None:
    """Without a timer to start from: the operator types the name.

    "NaturNah" has a new issue every week, and none of them is a timer when the
    operator notices he does not want the series.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                created = await web.post("/api/exclusions/name", json={"label": "NaturNah"})
                listing = await web.get("/api/exclusions")
                empty = await web.post("/api/exclusions/name", json={"label": "  "})
        return created, listing, empty

    created, listing, empty = asyncio.run(run())

    assert created.status_code == 200, created.json()
    assert created.json() == {"key": "naturnah", "label": "NaturNah"}
    assert listing.json() == [
        {"key": "naturnah", "label": "NaturNah", "source": "operator"}
    ]
    assert empty.status_code == 422


def test_a_configured_exclusion_applies_without_touching_the_registry(tmp_path: Path) -> None:
    """Names in series.exclude survive a lost state directory.

    They are applied like an operator exclusion but never written into the
    registry, so deleting one there is not undone by the configuration.
    """
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["series"] = {
        "exclude": ["Alles gelogen"],
        "episode_patterns": [
            {"name": "folge", "pattern": r"\s*\(\s*\d{1,6}\s*\)\s*$"},
        ],
    }
    config_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    dvbms = FakeDvbms()
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                listing = await web.get("/api/exclusions")
                return await web.get("/api/decisions"), listing

    decisions, listing = asyncio.run(run())

    assert listing.json() == [
        {"key": "allesgelogen", "label": "Alles gelogen", "source": "config"}
    ]
    assert decisions.json()[0]["action"] == "exclude"
    assert "name excluded by operator" in decisions.json()[0]["reason"]


def test_the_rule_editor_gets_match_counts_from_the_real_engine(tmp_path: Path) -> None:
    """A rule that never fires should be visible before it is saved."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                return await web.post(
                    "/api/rules/preview",
                    json={
                        "rules": [
                            {
                                "id": "hits",
                                "decision": "include",
                                "mode": "any",
                                "enabled": True,
                                "conditions": [
                                    {"field": "subtitle", "operator": "contains", "value": "Spielfilm"}
                                ],
                            },
                            {
                                "id": "never",
                                "decision": "include",
                                "mode": "any",
                                "enabled": True,
                                "conditions": [
                                    {"field": "title", "operator": "equals", "value": "Nichts"}
                                ],
                            },
                        ]
                    },
                )

    payload = asyncio.run(run()).json()

    assert payload["events"] >= 1
    assert payload["rules"][0]["matches"] >= 1
    assert payload["rules"][0]["examples"]
    assert payload["rules"][1]["matches"] == 0


def test_a_save_with_a_stale_revision_is_refused(tmp_path: Path) -> None:
    """Two editors, or a hand edit, must not be overwritten silently."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                loaded = await web.get("/api/config")
                revision = loaded.headers.get("x-config-revision")
                body = loaded.json()
                # Response-only field; the GUI strips it before saving.
                body["server"].pop("authenticated", None)
                stale = await web.put(
                    "/api/config", json={"yaml": yaml.safe_dump(body), "revision": "0-0"}
                )
                fresh = await web.put(
                    "/api/config", json={"yaml": yaml.safe_dump(body), "revision": revision}
                )
        return revision, stale, fresh

    revision, stale, fresh = asyncio.run(run())

    assert stale.status_code == 409
    assert "changed since" in stale.json()["detail"]
    assert fresh.status_code == 200, fresh.json()
    assert fresh.json()["saved"] is True
    # The editor needs the new fingerprint, or its next save would look stale.
    assert fresh.json()["revision"] not in (None, "", revision)




def test_a_wrapped_pattern_is_unwrapped() -> None:
    """Models answer with the pattern alone, quoted, as a literal or as a call."""
    from avior_mediamanagement.app import _pattern_candidates

    assert _pattern_candidates("r'\\bdoku\\w*'") == ["\\bdoku\\w*"]
    assert _pattern_candidates("re.compile(r'(?:a|b)')") == ["(?:a|b)"]
    assert _pattern_candidates("`(?:doku|reportage)`") == ["(?:doku|reportage)"]
    assert _pattern_candidates("'doku|reportage'") == ["doku|reportage"]
    assert _pattern_candidates("regex: \\bdoku\\w*") == ["\\bdoku\\w*"]


def test_the_pattern_assistant_uses_the_service_regex_route(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: {
        "regex": [{"id": "legacy", "api": "openai", "model": "qwen"}]
    })
    import json
    import types

    import avior_mediamanagement.app as app_module

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment={"LLM_SERVICE_URL": "http://llm-service:8643"},
    )

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "\\b(wildes madagaskar|artenvielfalt)\\b"}}]},
        )

    class StubClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        async def __aenter__(self):
            return self._client

        async def __aexit__(self, *_exc) -> None:
            await self._client.aclose()

    # The endpoint owns its httpx client, so the stub replaces the module
    # attribute instead of the transport of the app's own test client.
    monkeypatch.setattr(app_module, "httpx", types.SimpleNamespace(AsyncClient=StubClient))

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                return await web.post(
                    "/api/rules/regex-suggest",
                    json={
                        "description": "documentaries about biodiversity",
                        "examples": [
                            {"text": "Wildes Madagaskar", "match": True},
                            {"text": "Tatort: Der Fall", "match": False},
                        ],
                    },
                )

    response = asyncio.run(run())

    assert response.status_code == 200, response.json()
    assert response.json()["pattern"] == "\\b(wildes madagaskar|artenvielfalt)\\b"
    assert sent[0]["model"] == "legacy"
    assert "temperature" not in sent[0] and "max_tokens" not in sent[0]


def test_a_config_save_keeps_the_file_mode_of_the_share(tmp_path: Path) -> None:
    """NamedTemporaryFile writes 0600, which locked the operator out over SMB."""
    import os
    import stat

    import pytest

    if os.name != "posix":
        pytest.skip("POSIX file modes")

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    os.chmod(config_path, 0o640)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            await app.state.timer_service.update_config(config_path.read_text(encoding="utf-8"))

    asyncio.run(run())

    assert stat.S_IMODE(config_path.stat().st_mode) == 0o640


def test_a_moved_programme_shows_the_current_epg_slot_not_the_journal(
    tmp_path: Path,
) -> None:
    """The journal keeps the slot from creation; a moved airing must not show it."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    # A short interval lets each cycle refetch, or the stored snapshot hides
    # the move; the tests age the snapshot explicitly before each reconcile.
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    stored["epg"] = {"refresh_interval_seconds": 60}
    config_path.write_text(yaml.safe_dump(stored, allow_unicode=True), encoding="utf-8")
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                app.state.timer_service.epg_refreshed_at = datetime.now() - timedelta(days=1)
                await web.post("/api/reconcile")
                before = (await web.get("/api/timers")).json()["managed"][0]

                # The broadcaster moves the programme, the next cycle follows.
                moved = replace(
                    dvbms.event,
                    start=dvbms.event.start + timedelta(hours=3),
                    stop=dvbms.event.stop + timedelta(hours=3),
                )
                dvbms.event = moved
                dvbms.timers = [
                    replace(timer, start=moved.start, stop=moved.stop) for timer in dvbms.timers
                ]
                app.state.timer_service.forget_timers()
                app.state.timer_service.epg_refreshed_at = datetime.now() - timedelta(days=1)
                await web.post("/api/reconcile")
                app.state.timer_service.forget_timers()
                after = (await web.get("/api/timers")).json()["managed"][0]
        return before, after, moved

    before, after, moved = asyncio.run(run())

    assert before["epg_start"] == before["start"]
    assert after["epg_start"] == moved.start.isoformat()


def test_a_title_without_a_marker_counts_as_a_series_when_it_repeats(tmp_path: Path) -> None:
    """SOKO Wismar carries no episode marker; three days make it a series."""
    from avior_mediamanagement.app import _recurring_titles

    start = datetime(2026, 11, 1, 20, 15)
    entries = [("SOKO Wismar", start + timedelta(days=day)) for day in range(3)]
    entries += [("Ein Film", start), ("Ein Film", start + timedelta(days=1))]

    recurring = _recurring_titles(entries)

    assert "sokowismar" in recurring
    assert "einfilm" not in recurring

    # Two airings on the same day are one day, not two.
    same_day = [("SOKO Wismar", start), ("SOKO Wismar", start + timedelta(hours=3))]
    assert _recurring_titles(same_day) == set()


def test_a_timer_without_a_reason_is_deleted_even_when_its_id_went_stale(
    tmp_path: Path,
) -> None:
    """The banner counts what the overview calls managed; the purge must find it too."""
    import json
    import sqlite3

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
            # Simulate the old state: no reason in the journal, and an id that
            # DVBMS reissued, so only the signature still identifies the timer.
            database = sqlite3.connect(tmp_path / "state" / "timer-registry.sqlite")
            with database:
                for (event_key,) in database.execute("SELECT event_key FROM timer_payloads"):
                    row = database.execute(
                        "SELECT payload_json FROM timer_payloads WHERE event_key = ?", (event_key,)
                    ).fetchone()
                    payload = json.loads(row[0])
                    payload.pop("reason", None)
                    database.execute(
                        "UPDATE timer_payloads SET payload_json = ? WHERE event_key = ?",
                        (json.dumps(payload), event_key),
                    )
                database.execute("UPDATE managed_timers SET timer_id = 'stale', timer_guid = '{stale}'")
            database.close()
            return await service.purge_timers_without_reason()

    result = asyncio.run(run())

    assert result["candidates"] == 1, result
    assert result["deleted"] == 1, result
    assert dvbms.timers == []


def test_an_operator_include_outranks_a_rule_exclusion(tmp_path: Path) -> None:
    """A general exclusion rule must not block a series the operator selected."""
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        film_rules=[
            {
                "id": "keine-kinder",
                "decision": "exclude",
                "mode": "any",
                "conditions": [{"field": "title", "operator": "contains", "value": "Alles gelogen"}],
            }
        ],
    )
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                plain = await web.post("/api/reconcile")
                await web.post(
                    "/api/includes",
                    json={"items": [{"key": "allesgelogen:2024", "label": "Alles gelogen"}]},
                )
                cycle = await web.post("/api/reconcile")
                decisions = await web.get("/api/decisions")
        return plain, cycle, decisions

    plain, cycle, decisions = asyncio.run(run())

    assert plain.json()["timers_added"] == 0, "the rule excludes it"
    assert cycle.json()["timers_added"] == 1, "the operator include overrides the rule"
    assert decisions.json()[0]["action"] == "include"
    assert decisions.json()[0]["origin"] == "operator"


def test_external_timers_are_deleted_by_the_ids_the_overview_showed(tmp_path: Path) -> None:
    """A count would race with the next cycle; the ids stay the same."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    start = datetime.now().replace(second=0, microsecond=0) + timedelta(days=2)
    dvbms.timers = [
        TimerRecord(
            timer_id="900",
            guid="{foreign}",
            channel_id="channel-1",
            event_id=None,
            pdc=None,
            start=start,
            stop=start + timedelta(minutes=45),
            title="Fremder Timer",
            source="Search:alt",
            recording=False,
        )
    ]

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                gone = await web.post(
                    "/api/timers/delete-external", json={"timer_ids": ["900", "nope"]}
                )
        return gone

    result = asyncio.run(run())

    assert result.status_code == 200, result.json()
    assert result.json()["deleted"] == 1
    assert result.json()["missing"] == 1
    assert dvbms.timers == []


def test_a_channel_entry_overrides_the_timer_defaults() -> None:
    """Pre/post roll, format and EPG timing belong to the channel, not the app."""
    from avior_mediamanagement.app import _channel_timer_options
    from avior_mediamanagement.config import AppConfig
    from avior_mediamanagement.domain import TimerOptions

    base = TimerOptions(
        pre_minutes=2,
        post_minutes=2,
        folder="Auto",
        recording_format=2,
        priority=50,
        after_process="avior_transcode",
    )
    config = AppConfig.model_validate(
        {
            "server": {"base_url": "http://dvbms:8089"},
            "media": {"search_paths": ["/media/tv"]},
            "channels": [
                {"channel_id": "tv", "epg_id": "1", "name": "TV", "pre_minutes": 5},
                {"channel_id": "radio", "epg_id": "2", "name": "Radio", "radio": True},
                {"channel_id": "plain", "epg_id": "3", "name": "Plain"},
            ],
            "film_rules": [],
            "quality": {
                "resolution_min_improvement_percent": 20,
                "audio_accuracy": "medium",
            },
            "timer": {
                "max_open_timers_per_movie": 2,
                "pre_minutes": 2,
                "post_minutes": 2,
                "recording_folder": "Auto",
                "recording_format": 2,
                "priority": 50,
                "after_process": "avior_transcode",
                "reconciliation_interval_seconds": 300,
            },
        }
    )

    options = _channel_timer_options(config, base)

    assert options["tv"].pre_minutes == 5
    assert options["tv"].recording_format == 2
    assert options["radio"].recording_format == 0, "radio records audio only"
    assert options["radio"].after_process is None, "no transcoder for radio"
    assert "plain" not in options, "an entry without overrides keeps the global options"


def test_the_series_endpoint_reads_the_resolution_from_the_log(tmp_path) -> None:
    """The index is name-only; the log beside a recording carries 1920x1080."""
    from avior_mediamanagement.library import log_facts_for

    recording = tmp_path / "In aller Freundschaft (1000) - Ringtausch.mkv"
    recording.write_bytes(b"")
    recording.with_suffix(".log").write_text(
        "Timer Name: In aller Freundschaft (1000) - Ringtausch\n"
        "20:15:38 / 00:00:01 (~ 2,51 MB) PID 6110: H.264 Video, 16:9, 1920x1080, 50 fps\n"
        "Total Size: 9188,7 MB (9635092684 Bytes)\n",
        encoding="utf-8",
    )

    facts = log_facts_for(
        recording, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
    )

    assert facts is not None
    assert (facts.width, facts.height) == (1920, 1080)


def test_a_recording_without_a_log_states_no_resolution(tmp_path) -> None:
    from avior_mediamanagement.library import log_facts_for

    recording = tmp_path / "Ohne Log.mkv"
    recording.write_bytes(b"")

    assert (
        log_facts_for(
            recording, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
        )
        is None
    )


def test_status_answers_while_a_slow_cycle_runs(tmp_path) -> None:
    """The healthcheck must not read "busy" as "dead".

    The scan and the planner used to run inside the event loop; /api/status then
    stopped answering for the length of a cycle, and a healthcheck with a five
    second timeout restarted a container that was working correctly.
    """
    import asyncio
    import time

    import httpx

    from avior_mediamanagement.library import LibraryIndex

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    slow_started = {"at": None}
    # The scan runs in a worker thread; it holds until the test has made its
    # status call, so the test proves the same thing without waiting 1.2 s.
    scanning = threading.Event()
    release = threading.Event()

    def slow_scanner(roots, **kwargs):
        slow_started["at"] = time.perf_counter()
        scanning.set()
        release.wait(timeout=10)
        return LibraryIndex(movies=(), by_canonical_key={}, scan_errors=(), scanned_roots=())

    async def run():
        app = create_app(
            config_path,
            tmp_path / "state",
            client=FakeDvbms(),  # type: ignore[arg-type]
            avior_db=FakeAviorDb(),  # type: ignore[arg-type]
            library_scanner=slow_scanner,
            start_scheduler=False,
            environment={},
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                cycle = asyncio.create_task(web.post("/api/reconcile"))
                # The scan announces itself and then waits; only now is "a cycle
                # runs" true, so the status call is the same experiment.
                await asyncio.to_thread(scanning.wait, 10)
                started = time.perf_counter()
                response = await web.get("/api/status")
                waited = time.perf_counter() - started
                release.set()
                await cycle
                return response.status_code, waited

    status_code, waited = asyncio.run(run())

    assert slow_started["at"] is not None, "the cycle never reached the scanner"
    assert status_code == 200
    # The scan is held open; the status call must not wait for it.
    assert waited < 0.5, f"the status call waited {waited:.2f}s for the scan"


def test_a_library_row_reads_its_facts_from_the_log(tmp_path) -> None:
    """Resolution, length and log state are one read, and each state is named.

    "incomplete" was a wrong name: the library holds finished recordings, so a log
    without its trailer is truncated, not still being written.
    """
    import asyncio


    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), library_scanner=empty_library, start_scheduler=False)  # type: ignore[arg-type]

    def make(name: str, log: str | None) -> Path:
        video = tmp_path / f"{name}.mkv"
        video.write_bytes(b"")
        if log is not None:
            video.with_suffix(".log").write_text(log, encoding="utf-8")
        return video

    header = (
        "Device: Tvheadend:9983 20d48b009f 5\n"
        "EventID: 12700, PDC: 0x2CD0F\n"
        "Timer Name: X\n"
        "Timer Start: 05/09/2024 20:13:00\n"
        "Timer Duration: 01:34:00\n"
    )
    complete = make(
        "complete",
        header
        + "20:15:38 / 00:00:01 (~ 2 MB) PID 6110: H.264 Video, 16:9, 1920x1080, 50 fps\n"
        "21:44:10 / 01:28:33 (~ 9186 MB) Stop\n"
        "Total Size: 9188,7 MB (9635092684 Bytes)\n"
        "avior-go info\nOriginalPath: /recording_pool/recording/X.ts\n",
    )
    complete.with_suffix(".txt").write_text(
        "[0]\nDate=05.09.2024\nTime=20:15:00\n", encoding="utf-8"
    )
    # The header without its marker fields: an old format, as far as this read is
    # concerned.
    truncated = make("truncated", "Timer Name: X\n20:15:38 / 00:00:01 (~ 2 MB) PID 6110: H.264 Video, 16:9, 1280x720, 50 fps\n")
    outdated = make("outdated", "ein alter Text ohne Timer Name\n")
    missing = make("missing", None)

    async def run():
        async with app.router.lifespan_context(app):
            rows = [
                {
                    "name": name,
                    "path": str(path),
                    "recorded_at": "2024-09-05" if name == "complete" else None,
                    "resolution": None,
                    "duration_minutes": None,
                    "log_status": "unknown",
                }
                for name, path in (
                    ("complete", complete),
                    ("truncated", truncated),
                    ("outdated", outdated),
                    ("missing", missing),
                )
            ]
            enriched = app.state.timer_service.with_quality({"recordings": rows})
            return [
                (row["recorded_at"], row["resolution"], row["duration_minutes"], row["log_status"])
                for row in enriched["recordings"]
            ]

    assert asyncio.run(run()) == [
        ("2024-09-05T20:15:00", "1920x1080", 89, "current"),
        (None, "1280x720", None, "outdated"),
        (None, None, None, "outdated"),
        (None, None, None, "missing"),
    ]


def test_cached_quality_prevents_a_probe_for_a_series_row(tmp_path, monkeypatch) -> None:
    """A view with no log fields must reuse cached quality, not open the .mkv."""
    import asyncio

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), library_scanner=empty_library, start_scheduler=False)  # type: ignore[arg-type]
    video = tmp_path / "Sturm kommt auf (2).mkv"
    video.write_bytes(b"")
    mtime = video.stat().st_mtime
    cached = {
        "path": str(video),
        "video_mtime": mtime,
        "year": 2025,
        "duration_minutes": 89,
        "resolution": "1280x720",
        "audio": "5.1",
        "errors": 0,
        "log_status": "current",
        "recorded_at": "2025-11-10T21:59:09",
        "probe_scanned": 0,
    }

    async def run() -> dict[str, object]:
        async with app.router.lifespan_context(app):
            service = app.state.timer_service
            service.library_metadata.upsert_batch([cached])
            service.library_metadata_worker.rows[str(video)] = dict(cached)

            def forbid_probe(*_args: object, **_kwargs: object) -> None:
                raise AssertionError("ffprobe must not run for cached quality")

            monkeypatch.setattr(service, "media_probe", forbid_probe)
            result = service.with_quality(
                {"library": [{"name": "Sturm kommt auf (2)", "path": str(video)}]}
            )
            return result["library"][0]

    row = asyncio.run(run())
    assert row["resolution"] == "1280x720"
    assert row["audio"] == "5.1"
    assert row["duration_minutes"] == 89
    assert row["year"] == 2025
    assert row["errors"] == 0
    assert row["log_status"] == "current"
    assert row["recorded_at"] == "2025-11-10T21:59:09"


def test_probe_window_spans_midnight() -> None:
    from types import SimpleNamespace

    from avior_mediamanagement.app import TimerApplication

    now = datetime.now(ZoneInfo("Europe/Berlin")).replace(tzinfo=None)
    start = (now + timedelta(minutes=2)).time().replace(second=0, microsecond=0)
    end = (now + timedelta(minutes=3)).time().replace(second=0, microsecond=0)
    fake = SimpleNamespace(
        config=SimpleNamespace(
            metadata=SimpleNamespace(
                probe_window=SimpleNamespace(enabled=True, start=start, end=end)
            ),
            timer=SimpleNamespace(timezone="Europe/Berlin"),
        )
    )
    assert TimerApplication.probe_window_allows(fake) is False


def test_probe_window_outside_hours_does_not_open_the_video(tmp_path, monkeypatch) -> None:
    """A manual view outside the configured window must not wake the array."""
    import asyncio

    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        metadata={
            "probe_window": {"enabled": True, "start": "19:00", "end": "22:30"}
        },
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )  # type: ignore[arg-type]
    video = tmp_path / "Sturm kommt auf (3).mkv"
    video.write_bytes(b"")

    async def run() -> dict[str, object]:
        async with app.router.lifespan_context(app):
            service = app.state.timer_service
            monkeypatch.setattr(service, "probe_window_allows", lambda: False)

            def forbid_probe(*_args: object, **_kwargs: object) -> None:
                raise AssertionError("ffprobe must not run outside the probe window")

            monkeypatch.setattr(service, "media_probe", forbid_probe)
            result = service.with_quality(
                {"library": [{"name": "Sturm kommt auf (3)", "path": str(video)}]}
            )
            return result["library"][0]

    row = asyncio.run(run())
    assert row.get("resolution") is None
    assert row.get("audio") is None
    assert row.get("duration_minutes") is None


def test_the_library_row_reports_the_errors_of_its_log(tmp_path) -> None:
    """The planner repeats a recording because its log has errors; show the count."""
    import asyncio


    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(config_path, tmp_path / "state", client=FakeDvbms(), library_scanner=empty_library, start_scheduler=False)  # type: ignore[arg-type]

    def make(name: str, log: str | None) -> Path:
        video = tmp_path / f"{name}.mkv"
        video.write_bytes(b"")
        if log is not None:
            video.with_suffix(".log").write_text(log, encoding="utf-8")
        return video

    header = (
        "Device: Tvheadend:9983 1\nEventID: 1, PDC: 0x1\nTimer Name: X\n"
        "Timer Start: 05/09/2024 20:13:00\nTimer Duration: 01:34:00\n"
    )
    clean = make("clean", header + "20:15:38 / 00:00:01 (~ 2 MB) Errors: 0\nTotal Size: 1\n")
    faulty = make("faulty", header + "20:15:38 / 00:00:01 (~ 2 MB) Errors: 3\nTotal Size: 1\n")
    silent = make("silent", None)

    async def run():
        async with app.router.lifespan_context(app):
            rows = [
                {"name": "clean", "path": str(clean)},
                {"name": "faulty", "path": str(faulty)},
                {"name": "silent", "path": str(silent)},
            ]
            enriched = app.state.timer_service.with_quality({"recordings": rows})
            return [row["errors"] for row in enriched["recordings"]]

    assert asyncio.run(run()) == [0, 3, None]


def test_library_imdb_votes_filter_and_order_library_and_pending_before_paging(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        names = ["Alpha", "Beta", "Gamma", "Delta"]
        paths = _indexed_movies(service, tmp_path, names)
        service.works.replace([
            (path, i, name, 7.0, "[]", votes)
            for i, (path, name, votes) in enumerate(zip(paths, names, [None, 0, 2, 10]), 1)
        ])
        pending = []
        for movie in service.last_library.movies:
            path = movie.path.with_suffix(".ts")
            path.write_bytes(b"recording")
            pending.append(replace(movie, path=path, log_status="pending"))
        monkeypatch.setattr(service, "pending_movies", lambda: tuple(pending))
        response = await web.get("/api/library", params={
            "pending": True, "min_votes": 2, "max_votes": 10,
            "sort": "imdb_votes-desc", "limit": 1,
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["total"] == result["pending_total"] == 2
        for key in ("recordings", "pending"):
            assert [row["imdb_votes"] for row in result[key]] == [10]
        for params in ({"min_votes": -1}, {"max_votes": "0.5"}, {"min_votes": 2, "max_votes": 1}):
            assert (await web.get("/api/library", params=params)).status_code in (400, 422)

    asyncio.run(_run(app, scenario))


def test_pending_filters_include_genre_and_fallback_type_from_library_copy(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        path, = _indexed_movies(service, tmp_path, ["Beta"])
        worker = service.library_metadata_worker
        worker.apply_rows([{**worker.rows[path], "content_genres": '["TV-Film"]'}])
        pool_path = tmp_path / "Beta.ts"
        pool_path.write_bytes(b"recording")
        pending = MovieFile(
            path=pool_path, canonical_key=normalize_title("Beta"), aliases=(), year=2020,
            log_status="pending", metadata=None, duration_seconds=None, width=None,
            height=None, audio_codecs=(), audio_channels=(), modified=pool_path.stat().st_mtime,
        )
        monkeypatch.setattr(service, "pending_movies", lambda: (pending,))
        response = await web.get("/api/library", params={
            "pending": True, "content_genre": "Krimi|TV-Film",
            "program_type": "Spielfilm|Fernsehfilm",
        })
        assert response.status_code == 200, response.text
        row, = response.json()["pending"]
        assert row["path"] == pool_path.as_posix()
        assert row["content_genres"] == ["TV-Film"]
        assert row["program_types"] == ["Fernsehfilm"]

    asyncio.run(_run(app, scenario))


def test_pending_facets_use_enriched_genres_before_date_and_page() -> None:
    from avior_mediamanagement.app import _apply_library_view_filters

    rows = [
        {"name": name, "content_genres": [genre], "program_types": [form], "recorded_at": day}
        for name, genre, form, day in [
            ("Old", "Krimi", "Spielfilm", "2026-12-19"),
            ("Other", "Action", "Spielfilm", "2026-12-20"),
            ("Short", "Drama", "Kurzfilm", "2026-12-20"),
            ("Cinema", "Krimi", "Spielfilm", "2026-12-20"),
            ("TV", "Drama", "Fernsehfilm", "2026-12-21"),
        ]
    ]
    result = _apply_library_view_filters(
        {"recordings": rows}, genre=None, content_genre="Drama|Krimi",
        program_type="Spielfilm|Fernsehfilm", from_date="2026-12-20", to_date="2026-12-21",
        min_minutes=None, max_minutes=None, offset=1, limit=1,
    )
    assert result["total"] == 2
    assert [row["name"] for row in result["recordings"]] == ["TV"]


def test_pending_view_filters_apply_resolution_audio_and_length() -> None:
    from avior_mediamanagement.app import _apply_library_view_filters

    rows = [
        {
            "name": "hd",
            "resolution": "1280x720",
            "audio": "2.0",
            "duration_minutes": 48,
            "recorded_at": "2026-12-01T22:30:00",
        },
        {
            "name": "film",
            "resolution": "1916x1076",
            "audio": "5.1",
            "duration_minutes": 112,
            "recorded_at": "2026-12-02T20:00:00",
        },
    ]

    by_resolution = _apply_library_view_filters(
        {"recordings": [dict(row) for row in rows]},
        genre=None,
        from_date=None,
        to_date=None,
        min_minutes=None,
        max_minutes=None,
        resolution="1916x1076",
        limit=100,
        offset=0,
    )
    by_audio_and_length = _apply_library_view_filters(
        {"recordings": [dict(row) for row in rows]},
        genre=None,
        from_date=None,
        to_date=None,
        min_minutes=100,
        max_minutes=None,
        audio="5.1",
        limit=100,
        offset=0,
    )

    assert [row["name"] for row in by_resolution["recordings"]] == ["film"]
    assert [row["name"] for row in by_audio_and_length["recordings"]] == ["film"]


def test_a_row_with_null_audio_is_enriched_from_the_log(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    video = tmp_path / "surround.mkv"
    video.write_bytes(b"")
    video.with_suffix(".log").write_text(
        "Das Erste HD (AC3,deu) 09/11/2026\n"
        "20:15:01 / 00:00:01 (~ 0,62 MB) PID 5356: AC3 Audio 5.1, 48 khz, 448 kbps\n"
        "20:15:02 / 00:00:10 (~ 5 MB) Errors: 0\n",
        encoding="utf-8",
    )

    async def run():
        async with app.router.lifespan_context(app):
            row = {
                "name": "surround",
                "path": str(video),
                "resolution": "1280x720",
                "duration_minutes": 90,
                "year": 2020,
                "recorded_at": "2026-11-09T20:15",
                "errors": 0,
                "log_status": "current",
                "audio": None,
            }
            enriched = app.state.timer_service.with_quality({"recordings": [row]})
            return enriched["recordings"][0]

    row = asyncio.run(run())
    assert row["audio"] == "5.1"


def test_a_missing_log_falls_back_to_the_probe_for_quality(tmp_path) -> None:
    from avior_mediamanagement.probe import MediaFacts

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    calls: list[Path] = []

    def probe(path):
        calls.append(path)
        return MediaFacts(1280, 720, 6, duration_seconds=8400)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
        media_probe=probe,
    )
    video = tmp_path / "silent.mkv"
    video.write_bytes(b"")
    video.with_suffix(".nfo").write_text(
        "<movie><premiered>2010-07-16</premiered><runtime>148</runtime></movie>",
        encoding="utf-8",
    )

    async def run():
        async with app.router.lifespan_context(app):
            rows = [{"name": "silent", "path": str(video)}]
            enriched = app.state.timer_service.with_quality({"recordings": rows})
            row = enriched["recordings"][0]
            return (
                row["resolution"],
                row["audio"],
                row["log_status"],
                row["errors"],
                row["year"],
                row["duration_minutes"],
            )

    assert asyncio.run(run()) == ("1280x720", "5.1", "missing", None, 2010, 148)
    assert calls == [video]


def test_a_managed_timer_carries_the_plot_of_its_airing(tmp_path) -> None:
    """The overview shows the plot while the airing is in the snapshot."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    dvbms = FakeDvbms()
    dvbms.event = replace(
        dvbms.event,
        description="Wilsberg ermittelt in einem Fall von 196 Grad.",
    )
    app = create_app(config_path, tmp_path / "state", client=dvbms, library_scanner=empty_library, start_scheduler=False)

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as web:
                await web.post("/api/reconcile")
                payload = (await web.get("/api/timers")).json()
                return [timer.get("description") for timer in payload["managed"]]

    descriptions = asyncio.run(run())

    assert descriptions and descriptions[0] == "Wilsberg ermittelt in einem Fall von 196 Grad."

def test_the_avior_status_is_answered_after_a_restart(tmp_path: Path) -> None:
    """The header must not say "checking" until the next cycle, a day later."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    assert service.status()["avior_go_status"] == "checking"

    assert asyncio.run(service.check_avior_connection()) == "connected"
    assert service.status()["avior_go_status"] == "connected"


def test_the_start_check_loads_the_duplicate_rules(tmp_path: Path) -> None:
    """A pool list opened before the first cycle must judge with Avior's rules.

    The start-time check used to read the policy and throw the answer away, so
    `lower_quality_action` stayed at its code default until a cycle ran - and a
    worse pool copy was offered as `worse` although Avior-Go keeps it.
    """
    from avior_mediamanagement.avior import DuplicatePolicy

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    avior = FakeAviorDb()
    avior.duplicate_policy = DuplicatePolicy(
        strip_patterns=(r"\[.*?\]",), lower_quality_action="keep", higher_quality_action="keep"
    )
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=avior,
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    assert service.duplicate_policy.lower_quality_action == "discard"

    assert asyncio.run(service.check_avior_connection()) == "connected"

    assert service.duplicate_policy.lower_quality_action == "keep"
    assert service.duplicate_policy.higher_quality_action == "keep"
    assert service.duplicate_policy.strip_patterns == (r"\[.*?\]",)


def test_an_unreachable_avior_database_is_reported_as_error(tmp_path: Path) -> None:
    from avior_mediamanagement.avior import AviorMongoError

    class BrokenAvior:
        def get_duplicate_policy(self):
            raise AviorMongoError("keine Verbindung")

        def get_filename_exclusions(self):
            raise AviorMongoError("keine Verbindung")

        def get_log_includes(self):
            raise AviorMongoError("keine Verbindung")

        def get_log_excludes(self):
            raise AviorMongoError("keine Verbindung")

        def get_series_exclusions(self):
            return []

        def close(self) -> None:
            return None

    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=BrokenAvior(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service

    assert asyncio.run(service.check_avior_connection()) == "error"


# --- the film database ---------------------------------------------------------


def _movie_db_app(tmp_path: Path, *, require_auth: bool = True, with_chat=None):
    """The app with the login gate, and a film database replaced by a mock."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    environment = {"ADMIN_PASSWORD": "startpasswort-1"}
    if with_chat:
        environment["LLM_SERVICE_URL"] = "http://llm-service:8643"
        with_chat.setattr(LlmConfig, "task_steps", lambda self, role: self.service_config().get(role, []))
        with_chat.setattr(LlmConfig, "service_config", lambda self: {
            "chat": [{"id": "chat-1", "model": "test-model", "api": "openai"}],
            "chat_options": {"allow_queries": True},
        })
    app = _app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        require_auth=require_auth,
        environment=environment,
    )
    app.state.users.set_password("admin", "startpasswort-1", must_change_password=False)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True}, headers={"content-type": "application/json"})

    app.state.movie_db = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://movie-db:3000"
    )
    return app, seen


def test_pending_content_genres_from_matching_library_copy() -> None:
    matches = {"/media/b/movie.mkv": object(), "/media/a/movie.mkv": object()}
    rows = {
        "/media/a/movie.mkv": {},
        "/media/b/movie.mkv": {"content_genres": '["Action", "Krimi"]'},
    }
    assert _pending_content_genres(matches, rows) == ["Action", "Krimi"]
    assert _pending_content_genres({}, rows) == []


def test_series_status_maps_survive_bad_mark_keys() -> None:
    from types import SimpleNamespace

    import avior_mediamanagement.procedures as procedures_module
    from avior_mediamanagement.library_marks import series_status_maps
    from avior_mediamanagement.config import load_config

    def movie(name: str) -> MovieFile:
        return MovieFile(
            path=Path(f"/media/tv/KrimiHD/{name}.mkv"),
            canonical_key="".join(c for c in name.casefold() if c.isalnum()),
            aliases=(),
            year=None,
            log_status="current",
            metadata=None,
            duration_seconds=5400.0,
            width=1280,
            height=720,
            audio_codecs=("ac3",),
            audio_channels=(2,),
            info_line="Krimiserie",
        )

    patterns = load_config("config.example.yaml", {}).series.episode_patterns
    movies = [
        movie("Alpha (S01_E01) - Eins"),
        movie("Alpha (S01_E02) - Zwei"),
    ]
    base = procedures_module.series_catalog_base(movies, patterns, {})
    first_path = movies[0].path.as_posix()

    class FakeMarks:
        def statuses_by_work_key(self, _username):
            return {f"name:{first_path}": "schauen"}

        def ratings_by_work_key(self, _username):
            return {f"name:{first_path}": 8.0}

        def ids_with_any_status(self, _username):
            return []

        def resolve_many(self, _username, candidate_lists):
            return [candidates[0] if candidates else "" for candidates in candidate_lists]

    def mark_keys_many(items):
        # The real batch answers a path it cannot build keys for with an
        # empty list, so one unreadable sidecar keeps the others' statuses.
        return [
            [] if "E02" in str(path) else [f"name:{path}"] for path, _modified in items
        ]

    service = SimpleNamespace(
        media_marks=FakeMarks(), mark_keys_many=mark_keys_many, last_library=None
    )
    status_by_path, series_statuses, series_user_ratings = series_status_maps(
        service, "anna", base, {}
    )
    assert status_by_path[first_path] == "schauen"
    assert status_by_path[movies[1].path.as_posix()] is None
    assert series_statuses[str(base.rows[0]["key"])] == "schauen"
    assert series_user_ratings[str(base.rows[0]["key"])] == 8.0


def test_mark_keys_follow_metadata_revision(tmp_path: Path) -> None:
    """A TMDB id the worker publishes reaches the keys without a restart."""
    media = tmp_path / "media" / "tv"
    media.mkdir(parents=True)
    video = media / "Alpha (S01_E01) - Eins.mkv"
    video.write_bytes(b"\0" * 16)
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = _app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service
    path = video.as_posix()

    assert service.mark_keys(path)[0].startswith("name:")

    # The worker enriched the row and published it: the cache must not keep
    # answering with the name keys it built before the publication.
    service.library_metadata.upsert_batch(
        [
            {
                "path": path,
                "video_mtime": video.stat().st_mtime,
                "tmdb_id": 42,
                "tmdb_scanned": 1,
            }
        ]
    )
    service.library_metadata_worker._merge_rows([{"path": path}])

    assert service.mark_keys(path)[0] == "tmdb:42"


def test_mark_keys_many_opens_one_metadata_query(tmp_path: Path) -> None:
    """Twenty recordings answer through one bounded metadata query, not twenty."""
    media = tmp_path / "media" / "tv"
    media.mkdir(parents=True)
    videos = []
    for episode in range(20):
        video = media / f"Alpha (S01_E{episode:02d}) - Fol{episode}.mkv"
        video.write_bytes(b"\0" * 16)
        videos.append(video)
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = _app_factory(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=empty_library,
        start_scheduler=False,
    )
    service = app.state.timer_service

    real_get_many = service.library_metadata.get_many
    queries: list[int] = []

    def counting_get_many(pairs):
        queries.append(len(pairs))
        return real_get_many(pairs)

    service.library_metadata.get_many = counting_get_many

    keys = service.mark_keys_many(
        [(video.as_posix(), video.stat().st_mtime) for video in videos]
    )
    assert len(keys) == 20
    assert queries == [20]


def test_recommend_films_entries_match_the_works_scan() -> None:
    """The chat's film rows carry the identity one works scan read.

    A movie the works list does not name gets None for both fields, exactly
    as the per-movie queries answered before.
    """
    from avior_mediamanagement.chat_tools import recommend_films_entries

    def movie(index: int) -> MovieFile:
        return MovieFile(
            path=Path(f"/media/tv/FilmeHD/Film {index}.mkv"),
            canonical_key=f"film{index}",
            aliases=(f"Film {index}",),
            year=2000 + index,
            log_status="current",
            metadata=None,
            duration_seconds=5400.0,
            width=1280,
            height=720,
            audio_codecs=("ac3",),
            audio_channels=(2,),
            info_line="Spielfilm",
        )

    movies = [movie(0), movie(1), movie(2)]
    works_by_path = {
        movies[0].path.as_posix(): {"tmdb_id": 100, "imdb_rating": 8.0, "imdb_votes": 70123},
        movies[1].path.as_posix(): {"tmdb_id": 101, "imdb_rating": 7.5},
    }

    entries = recommend_films_entries(movies, works_by_path)

    assert entries == [
        {
            "title": "Film 0",
            "year": 2000,
            "path": movies[0].path.as_posix(),
            "tmdb_id": 100,
            "imdb_rating": 8.0,
            "imdb_votes": 70123,
        },
        {
            "title": "Film 1",
            "year": 2001,
            "path": movies[1].path.as_posix(),
            "tmdb_id": 101,
            "imdb_rating": 7.5,
            "imdb_votes": None,
        },
        {
            "title": "Film 2",
            "year": 2002,
            "path": movies[2].path.as_posix(),
            "tmdb_id": None,
            "imdb_rating": None,
            "imdb_votes": None,
        },
    ]


def test_prefill_rating_candidates_selects_serien_krimi_series_with_four_plus() -> None:
    from types import SimpleNamespace

    from avior_mediamanagement.app import _prefill_rating_candidates

    def base_for(rows):
        return SimpleNamespace(
            rows=tuple(
                {"key": key, "name": name, "episodes": episodes}
                for key, name, episodes, _root in rows
            ),
            members={
                key: tuple(
                    SimpleNamespace(path=f"/media/tv/{root}/{name}/Ep{i}.mkv")
                    for i in range(episodes)
                )
                for key, name, episodes, root in rows
            },
        )

    base = base_for([
        ("alpha", "Alpha", 4, "SerienHD"),
        ("beta", "Beta", 5, "KrimiHD"),
        ("gamma", "Gamma", 3, "SerienHD"),
        ("delta", "Delta", 9, "DokHD"),
    ])
    # A series spanning DokHD and KrimiHD is not a Serien/Krimi series.
    base.members["beta"] = base.members["beta"] + (
        SimpleNamespace(path="/media/tv/DokHD/Beta/Extra.mkv"),
    )
    assert _prefill_rating_candidates(base) == [("alpha", "Alpha")]


def test_rating_prefill_counts_misses_in_each_phase(monkeypatch):
    from types import SimpleNamespace
    import avior_mediamanagement.app as app_module

    state = {}
    progress = []

    def unresolved(key, name, *titles):
        progress.append((state["phase"], state["done"], state["total"], name))
        return None

    async def alternatives(_endpoints, names):
        return {name: [name + " Original"] for name in names}

    monkeypatch.setattr(app_module, "_llm_suggested_titles_batch", alternatives)
    service = SimpleNamespace(
        series_rating_prefill=state,
        series_ratings=SimpleNamespace(
            all=lambda: {"cached": {}},
            fetch_and_store_with_candidates=unresolved,
            fetch_and_store_with_titles=unresolved,
        ),
    )
    app_module._run_series_rating_prefill(
        service, [("cached", "Cached"), ("a", "Alpha"), ("b", "Beta")], [{"model": "test"}]
    )
    assert progress == [
        ("direct", 0, 2, "Alpha"), ("direct", 1, 2, "Beta"),
        ("alternatives", 0, 2, "Alpha"), ("alternatives", 1, 2, "Beta"),
    ]
    assert (state["done"], state["total"], state["failed"], state["found"]) == (2, 2, 2, 0)


def test_series_rating_prefill_endpoint_runs_in_background(
    tmp_path: Path, monkeypatch
) -> None:
    import time
    from types import SimpleNamespace

    app, _seen = _movie_db_app(tmp_path, with_chat=monkeypatch)
    service = app.state.timer_service
    calls: list[str] = []

    def fake_fetch(key: str, name: str):
        calls.append(name)
        if name == "Alpha":
            return {"imdb_rating": 8.0, "imdb_votes": 10, "imdb_id": "tt0000001"}
        return None

    def member(root: str, name: str, index: int):
        return SimpleNamespace(path=f"/media/tv/{root}/{name}/Ep{index}.mkv", episode=f"Ep{index}")

    fake_base = SimpleNamespace(
        rows=(
            {"key": "alpha", "name": "Alpha", "episodes": 4},
            {"key": "beta", "name": "Beta", "episodes": 5},
            {"key": "gamma", "name": "Gamma", "episodes": 9},
        ),
        members={
            "alpha": tuple(member("SerienHD", "Alpha", i) for i in range(4)),
            "beta": tuple(member("KrimiHD", "Beta", i) for i in range(5)),
            "gamma": tuple(member("DokHD", "Gamma", i) for i in range(9)),
        },
    )
    monkeypatch.setattr(service, "series_catalog_base", lambda: fake_base)
    monkeypatch.setattr(
        service.series_ratings, "fetch_and_store_with_candidates", fake_fetch
    )
    title_calls: list[tuple[str, list[str]]] = []

    def fake_with_titles(key: str, name: str, titles):
        title_calls.append((name, list(titles)))
        return {"imdb_rating": 8.0, "imdb_votes": 10, "imdb_id": "tt0000002"}

    async def fake_llm_batch(_endpoints, names):
        return {"Beta": ["Beta Original"]}

    monkeypatch.setattr(
        service.series_ratings, "fetch_and_store_with_titles", fake_with_titles
    )
    monkeypatch.setattr(
        "avior_mediamanagement.app._llm_suggested_titles_batch", fake_llm_batch
    )

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        started = await web.post("/api/library/series/ratings/prefill")
        deadline = time.monotonic() + 15
        status = started
        while time.monotonic() < deadline:
            status = await web.get("/api/library/series/ratings/prefill")
            if not status.json()["running"]:
                break
            await asyncio.sleep(0.1)
        return started, status

    started, status = asyncio.run(_run(app, scenario))
    assert started.status_code == 200, started.text
    assert status.json()["total"] == 2
    assert status.json()["done"] == 2
    assert status.json()["found"] == 2
    assert status.json()["failed"] == 0
    assert calls == ["Alpha", "Beta"]
    assert title_calls == [("Beta", ["Beta Original"])]


def test_series_rating_prefill_votes_only_uses_cache_and_counts_failures(
    tmp_path: Path, monkeypatch
) -> None:
    from avior_mediamanagement import series_catalog

    app, _seen = _movie_db_app(tmp_path)
    service = app.state.timer_service
    for key, votes in [("1", None), ("2", None), ("3", None), ("4", 0), ("5", None)]:
        service.series_ratings.put(
            key, key, imdb_id="tt" + key * 7 if key != "5" else "tt3333333",
            rating=8.0, votes=votes, source_url=None,
        )
    progress = []

    def lookup(series_id, timeout):
        state = service.series_rating_prefill
        progress.append((series_id, state["phase"], state["current"]))
        if series_id == "tt1111111":
            raise RuntimeError("provider failed")
        return {"votes": None if series_id == "tt2222222" else 321}

    monkeypatch.setattr(service, "series_catalog_base", lambda: None)
    monkeypatch.setattr(series_catalog, "_omdb_rating_by_id", lookup)
    monkeypatch.setattr(series_catalog, "_get_imdb", lambda url, timeout: "no votes")
    monkeypatch.setattr(series_catalog, "_get", lambda *args: pytest.fail("unexpected request"))
    path = "/api/library/series/ratings/prefill"

    async def scenario(web):
        denied = await web.post(path, params={"votes_only": "true"})
        assert denied.status_code in (401, 403)
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        started = await web.post(path, params={"votes_only": "true"})
        assert started.status_code == 200, started.text
        for _ in range(100):
            status = (await web.get(path)).json()
            if not status["running"]:
                return status
            await asyncio.sleep(0.05)
        pytest.fail("vote prefill still running")

    status = asyncio.run(_run(app, scenario))
    assert status["phase"] == "complete" and status["error"] is None
    assert status["done"] == status["total"] == 4
    assert status["found"] == status["failed"] == 2
    assert sorted(progress) == [
        ("tt1111111", "votes", "1"), ("tt2222222", "votes", "2"), ("tt3333333", "votes", "3")
    ]
    assert [service.series_ratings.get(str(i))["imdb_votes"] for i in range(1, 6)] == [
        None, None, 321, 0, 321,
    ]


def test_series_rating_endpoint_fetches_once_and_caches(tmp_path: Path, monkeypatch) -> None:
    app, _seen = _movie_db_app(tmp_path)
    calls: list[str] = []

    def fake_fetch(name: str, _timeout: float):
        calls.append(name)
        return {
            "imdb_id": "tt0889263",
            "rating": 8.6,
            "votes": 123000,
            "source_url": "https://www.imdb.com/title/tt0889263/",
        }

    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.fetch_imdb_rating", fake_fetch
    )

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        first = await web.post(
            "/api/library/series/rating", json={"key": "bloch", "name": "Bloch"}
        )
        second = await web.post(
            "/api/library/series/rating", json={"key": "bloch", "name": "Bloch"}
        )
        return first, second

    first, second = asyncio.run(_run(app, scenario))
    assert first.status_code == 200, first.text
    assert first.json()["imdb_rating"] == 8.6
    assert first.json()["imdb_votes"] == 123000
    assert second.json() == first.json()
    assert calls == ["Bloch"]


def test_title_suggestions_retry_invalid_json_only_on_configured_chat_hosts(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    endpoints = [{"model": "one", "api": "openai"}, {"model": "two", "api": "ollama"}]
    monkeypatch.setattr(app_module, "chat_endpoints", lambda config, **kwargs: endpoints)
    calls = []

    async def content(endpoint, messages):
        calls.append(endpoint["model"])
        if endpoint["model"] == "one":
            return "invalid"
        if '"results"' in messages[-1]["content"]:
            return '{"results":[{"index":1,"titles":["Original"]}]}'
        return '{"titles":["Original"]}'

    monkeypatch.setattr(app_module.chat_module, "json_content", content)
    monkeypatch.setattr(app_module.series_catalog_module, "rating_title_suggestions", lambda *_: [])

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        response = await web.get("/api/library/series/rating-suggestions", params={"name": "Serie"})
        assert response.json()["llm_titles"] == ["Original"]
        assert await app_module._llm_suggested_titles_batch(endpoints, ["Serie"]) == {"Serie": ["Original"]}

    asyncio.run(_run(app, scenario))
    assert calls == ["one", "two", "one", "two"]


def test_series_rating_endpoint_manual_query_and_suggestions(
    tmp_path: Path, monkeypatch
) -> None:
    app, _seen = _movie_db_app(tmp_path)
    seen_names: list[str] = []
    seen_suggestion_llm: list[object] = []

    def fake_fetch(name: str, _timeout: float):
        seen_names.append(name)
        return {
            "imdb_id": "tt6905756",
            "rating": 8.0,
            "votes": None,
            "source_url": "https://www.imdb.com/title/tt6905756/",
        }

    def fake_suggestions(name: str, _timeout: float, llm_names=()):
        seen_suggestion_llm.append(list(llm_names))
        return [
            {
                "query": "Pagan Peak",
                "label": "Pagan Peak",
                "imdb_id": "tt6905756",
                "source": "llm",
                "imdb_rating": 8.0,
                "imdb_votes": None,
            }
        ]

    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.fetch_imdb_rating", fake_fetch
    )
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.rating_title_suggestions",
        fake_suggestions,
    )

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        fetched = await web.post(
            "/api/library/series/rating",
            json={"key": "der-pass", "name": "Der Pass", "query_name": "Pagan Peak"},
        )
        suggestions = await web.get(
            "/api/library/series/rating-suggestions", params={"name": "Der Pass"}
        )
        return fetched, suggestions

    fetched, suggestions = asyncio.run(_run(app, scenario))
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["imdb_rating"] == 8.0
    assert seen_names == ["Pagan Peak"]
    assert suggestions.status_code == 200, suggestions.text
    body = suggestions.json()
    assert body["suggestions"][0]["label"] == "Pagan Peak"
    assert body["llm_available"] is False
    assert seen_suggestion_llm == [[]]


def test_the_film_database_api_needs_a_session_and_static_files_do_not(
    tmp_path: Path,
) -> None:
    app, seen = _movie_db_app(tmp_path)

    async def scenario(web):
        api = await web.get("/movie-db/api/collection")
        static = await web.get("/movie-db/index.html")
        return api, static

    api, static = asyncio.run(_run(app, scenario))

    assert api.status_code == 401
    assert static.status_code == 200
    assert [str(request.url) for request in seen] == ["http://movie-db:3000/index.html"]


def test_metadata_progress_endpoint_reports_worker_state(tmp_path: Path) -> None:
    app, _seen = _movie_db_app(tmp_path)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.get("/api/library/metadata-progress")

    progress = asyncio.run(_run(app, scenario))

    assert progress.status_code == 200
    assert progress.json() == {
        "processed": 0,
        "total": 0,
        "complete": True,
        "running": False,
        "pending": False,
        "warm_processed": 0,
        "warm_total": 0,
        "sidecar_cache_warmed": False,
    }


def test_the_play_helper_registers_dvbplayweb_for_mpc_hc() -> None:
    from avior_mediamanagement.app import PLAY_HELPER

    assert "dvbplayweb.ps1" in PLAY_HELPER
    assert "HKCU\\Software\\Classes\\dvbplayweb" in PLAY_HELPER
    assert "'/sub'" in PLAY_HELPER
    assert "Invoke-WebRequest" in PLAY_HELPER

def test_the_play_helper_downloads_as_an_attachment(tmp_path: Path) -> None:
    app, _seen = _movie_db_app(tmp_path)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        response = await web.get("/api/play-helper.cmd")
        assert response.headers["content-disposition"] == 'attachment; filename="play-helper.cmd"'
        assert "dvbplayweb.ps1" in response.text

    asyncio.run(_run(app, scenario))


def test_the_proxy_passes_the_signed_in_account_and_drops_cookies(
    tmp_path: Path,
) -> None:
    app, seen = _movie_db_app(tmp_path)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.get(
            "/movie-db/api/collection?sort=titel",
            headers={"x-user-id": "fremd", "x-user-name": "Fremd"},
        )

    answer = asyncio.run(_run(app, scenario))

    assert answer.status_code == 200
    forwarded = seen[-1]
    assert forwarded.headers["x-user-id"] == "local:admin"
    assert forwarded.headers["x-user-name"] == "admin"
    assert forwarded.headers["x-user-email"] == ""
    # A local administrator administers the stack here, so the film database
    # has to see the admin group even though the provider supplied none.
    assert forwarded.headers["x-user-groups"] == "rc-timercontrol-admins"
    assert "cookie" not in forwarded.headers
    assert forwarded.url.params["sort"] == "titel"


def test_a_planner_account_carries_no_admin_group(tmp_path: Path) -> None:
    app, seen = _movie_db_app(tmp_path)

    async def scenario(web):
        app.state.users.create(
            "planer", "planer-passwort-1", "user_ti", must_change_password=False
        )
        await web.post(
            "/api/auth/login", json={"username": "planer", "password": "planer-passwort-1"}
        )
        return await web.get("/movie-db/api/collection")

    asyncio.run(_run(app, scenario))

    assert seen[-1].headers["x-user-groups"] == ""


def test_the_proxy_translates_the_watch_status_filter_into_ids(tmp_path: Path) -> None:
    app, seen = _movie_db_app(tmp_path)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        service = app.state.timer_service
        service.media_marks.set_status("admin", 11, "gesehen")
        service.media_marks.set_status("admin", 12, "schauen")
        seen_filtered = await web.get("/movie-db/api/collection?status=gesehen")
        seen_new = await web.get("/movie-db/api/collection?status=neu")
        seen_rating = await web.get("/movie-db/api/collection?rating_min=4")
        return seen_filtered, seen_new, seen_rating

    asyncio.run(_run(app, scenario))

    filtered, fresh, rating = seen[-3], seen[-2], seen[-1]
    assert filtered.url.params["ids"] == "11"
    assert "status" not in filtered.url.params
    assert fresh.url.params["exclude_ids"] == "11,12"
    assert "ids" not in fresh.url.params
    assert rating.url.params["ids"] == "-1"


def test_movie_db_proxy_filters_list_and_count_by_personal_stars(tmp_path: Path) -> None:
    app, seen = _movie_db_app(tmp_path)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        marks = app.state.timer_service.media_marks
        for stars in range(1, 6):
            marks.set_rating("admin", 10 + stars, stars)
        marks.set_status("admin", 12, "gesehen")
        marks.set_status("admin", 14, "gesehen")
        marks.set_status("admin", 16, "gesehen")
        marks.set_rating("other", 16, 3)

        for filters, expected in (
            ("rating_max=2", "11,12"),
            ("rating_min=3.5", "14,15"),
            ("rating_min=2&rating_max=4", "12,13,14"),
            ("rating_min=3&rating_max=3", "13"),
            ("rating_min=3.5&rating_max=3.9", "-1"),
            ("status=gesehen&rating_max=3", "12"),
            ("status=neu&rating_min=2&rating_max=4", "13"),
        ):
            for path in ("/api/collection", "/api/collection/count"):
                response = await web.get(f"/movie-db{path}?sort=titel&{filters}")
                assert response.status_code == 200
                assert seen[-1].url.path == path
                assert dict(seen[-1].url.params) == {"sort": "titel", "ids": expected}

    asyncio.run(_run(app, scenario))


def test_chat_mediathek_search_passes_topic_and_filters(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    import avior_mediamanagement.app as app_module

    app, _seen = _movie_db_app(tmp_path, with_chat=monkeypatch)
    captured: dict[str, object] = {}

    async def fake_search(base_url: str, query: str, **kwargs):
        captured.update(base_url=base_url, query=query, **kwargs)
        return {
             "rows": [
                 {
                     "title": "Alt",
                     "channel": "3Sat",
                     "topic": "Spielfilm",
                     "recorded_at": "2026-12-20T20:15:00+00:00",
                     "types": ["Spielfilm"], "genres": [],
                     "duration_minutes": 95,
                     "url_website": "https://example.org/alt",
                 },
                 {
                     "title": "Der Film",
                     "channel": "3Sat",
                     "topic": "Spielfilm",
                     "recorded_at": "2026-12-26T23:15:00+00:00",
                     "types": ["Spielfilm"], "genres": [],
                     "duration_minutes": 95,
                     "imdb_rating": 7.5,
                     "imdb_votes": 100,
                     "url_website": "https://example.org/film",
                 },
             ],
             "total": 2,
             "returned": 2,
             "total_exact": False,
            "warnings": [],
            "sort": kwargs["sort"],
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
        }

    from avior_mediamanagement.mediathek import imdb_title_candidates

    monkeypatch.setattr(app_module, "search_mediathek", fake_search)
    monkeypatch.setattr(
        app.state.timer_service,
        "imdb_ratings_by_title",
        lambda: {key: (7.5, 100) for key in imdb_title_candidates("Der Film")},
    )

    async def fake_chat(**kwargs):
        result = await kwargs["run_tool"](
            "mediathek_search",
            {
                "topic": "Spielfilm",
                "channel": "3Sat",
                "type": "Spielfilm",
                "min_minutes": 80,
                "max_minutes": 120,
                "from_date": "2026-12-27",
                "to_date": "2026-12-31",
                "future": True,
                "sort": "imdb-desc",
                "limit": 5,
            },
        )
        return {"reply": json.dumps(result), "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.post(
            "/api/chat", json={"messages": [{"role": "user", "content": "Spielfilm Mediathek"}]}
        )

    response = asyncio.run(_run(app, scenario))
    assert response.status_code == 200, response.text
    assert captured["topic"] == "Spielfilm"
    assert captured["channel"] == "3Sat"
    assert captured["program_type"] == "Spielfilm"
    assert captured["min_minutes"] == 80
    assert captured["max_minutes"] == 120
    assert captured["future"] is True
    assert captured["sort"] == "recorded-desc"
    assert captured["limit"] == 10_000
    assert captured["offset"] == 0
    body = json.loads(response.json()["reply"])
    assert body["total"] == 1
    assert [row["title"] for row in body["rows"]] == ["Der Film"]
    assert body["rows"][0]["topic"] == "Spielfilm"
    assert body["rows"][0]["types"] == ["Spielfilm"]
    assert (body["returned"], body["limit"], body["total_exact"]) == (1, 5, False)
    assert body["rows"][0]["imdb_rating"] == 7.5


def test_mediathek_facet_alternatives_intersect_before_paging(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path)

    async def search(_base, _query, **kwargs):
        rows = [
            {"title": title, "genres": [genre], "types": [form], "recorded_at": stamp}
            for title, genre, form, stamp in [
                ("Early", "Krimi", "Spielfilm", "2026-12-19T22:59:00+00:00"),
                ("Cinema", "Krimi", "Spielfilm", "2026-12-19T23:00:00+00:00"),
                ("Short", "Drama", "Kurzfilm", "2026-12-20T08:00:00+00:00"),
                ("Other", "Action", "Spielfilm", "2026-12-20T10:00:00+00:00"),
                ("TV", "Drama", "Fernsehfilm", "2026-12-20T22:59:00+00:00"),
                ("Late", "Drama", "Fernsehfilm", "2026-12-20T23:00:00+00:00"),
            ]
        ]
        return {"rows": rows, "total": len(rows), "returned": len(rows)}

    monkeypatch.setattr(app_module, "search_mediathek", search)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        params = {
            "genre": "Krimi|Drama", "type": "Spielfilm|Fernsehfilm",
            "from_date": "2026-12-20", "to_date": "2026-12-20", "sort": "recorded",
            "offset": 1, "limit": 1,
        }
        for genre in ("Krimi|Drama", "Krimi|TV-Film"):
            response = await web.get("/api/mediathek", params={**params, "genre": genre})
            assert response.status_code == 200, response.text
            assert response.json()["total"] == 2
            assert [row["title"] for row in response.json()["rows"]] == ["TV"]
        for field in ("genre", "type"):
            response = await web.get("/api/mediathek", params={field: params[field] + "|Invalid"})
            assert response.status_code == 400

    asyncio.run(_run(app, scenario))


def test_mediathek_days_are_local_in_both_seasons_and_validate_like_chat(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    timestamps = ["2027-01-01T23:10:00+00:00", "2027-07-01T22:10:00+00:00"]

    async def search(_base, _query, **kwargs):
        assert kwargs["future"]
        rows = [
            {"title": stamp, "recorded_at": stamp, "genres": ["Krimi"], "types": ["Spielfilm"]}
            for stamp in timestamps
        ]
        if kwargs["sort"].endswith("-desc"):
            rows.reverse()
        return {"rows": rows, "total": 2, "returned": 2, "total_exact": True}

    monkeypatch.setattr(app_module, "search_mediathek", search)
    errors = []

    async def fake_chat(**kwargs):
        for args in invalid:
            errors.append((await kwargs["run_tool"]("mediathek_search", args))["error"])
        return {"reply": "OK", "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)
    invalid = [{"from_date": "2027-02-29"}, {"from_date": "2027-07-02", "to_date": "2027-07-01"}]

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        for sort in ("recorded", "recorded-desc"):
            for bounds, expected in [
                ({"from_date": "2027-01-02", "to_date": "2027-01-02"}, timestamps[:1]),
                ({"from_date": "2027-07-02"}, timestamps[1:]),
                ({"to_date": "2027-07-01"}, timestamps[:1]),
                ({"from_date": "2027-01-02"}, timestamps if sort == "recorded" else timestamps[::-1]),
            ]:
                response = await web.get("/api/mediathek", params={
                    **bounds, "future": True, "sort": sort, "genre": "Krimi", "type": "Spielfilm",
                })
                assert [row["recorded_at"] for row in response.json()["rows"]] == expected
        await web.post("/api/chat", json={"messages": [{"role": "user", "content": "Mediathek"}]})
        assert len(errors) == len(invalid)
        for args, message in zip(invalid, errors, strict=True):
            response = await web.get("/api/mediathek", params=args)
            assert response.status_code == 400
            assert response.json()["detail"] == message

    asyncio.run(_run(app, scenario))


def test_mediathek_route_filters_recording_date_range(
    tmp_path: Path, monkeypatch
) -> None:
    import avior_mediamanagement.app as app_module

    app, _seen = _movie_db_app(tmp_path)
    captured: dict[str, object] = {}

    async def fake_search(base_url: str, query: str, **kwargs):
        captured.update(kwargs)
        rows = [
            {
                "title": "Alt",
                "channel": "3Sat",
                "topic": "Spielfilm",
                "recorded_at": "2026-12-26T20:15:00+00:00",
                "duration_minutes": 95,
                "url_website": "https://example.org/alt",
            },
            {
                "title": "Neu",
                "channel": "3Sat",
                "topic": "Spielfilm",
                "recorded_at": "2026-12-27T20:15:00+00:00",
                "duration_minutes": 95,
                "url_website": "https://example.org/neu",
            },
        ]
        if kwargs["limit"] < 10_000:
            # An ascending query truncated to the first 5,000 rows only sees
            # old rows; the future/Neu row would be past the cut.
            rows = rows[:1]
        return {
            "rows": rows,
            "total": 2,
            "returned": len(rows),
            "warnings": [],
            "sort": kwargs["sort"],
            "limit": kwargs["limit"],
            "offset": kwargs["offset"],
        }

    monkeypatch.setattr(app_module, "search_mediathek", fake_search)
    monkeypatch.setattr(app.state.timer_service, "imdb_ratings_by_title", lambda: {})

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.get(
            "/api/mediathek",
            params={
                "sort": "recorded",
                "from_date": "2026-12-27",
                "to_date": "2026-12-27",
                "limit": 10,
            },
        )

    response = asyncio.run(_run(app, scenario))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert [row["title"] for row in body["rows"]] == ["Neu"]
    # Date filtering is local: the full candidate set (10,000) must be
    # fetched even when the caller asked for "oldest first" (recorded asc),
    # otherwise future rows beyond the first 5,000 are never seen.
    assert captured["limit"] == 10_000
    assert captured["sort"] == "recorded"


def test_chat_library_search_passes_every_media_library_filter(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    import avior_mediamanagement.app as app_module
    import avior_mediamanagement.procedures as procedures_module

    app, _seen = _movie_db_app(tmp_path, with_chat=monkeypatch)
    captured: dict[str, object] = {}
    original = procedures_module.library_search

    def spy(*args, **kwargs):
        captured.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(procedures_module, "library_search", spy)

    async def fake_chat(**kwargs):
        result = await kwargs["run_tool"](
            "library_search",
            {
                "audio": "5.1",
                "content_genre": "Krimi",
                "program_type": "Dokumentation",
                "resolution": "1920x1080",
                "kind": "krimi",
                "log_status": "current",
                "mark_status": "gesehen",
                "min_mark_rating": 4,
                "max_mark_rating": 5,
                "min_rating": 7,
                "max_rating": 9,
                "min_votes": 50000,
                "max_votes": 100000,
                "min_tmdb_rating": 6,
                "max_tmdb_rating": 8,
                "year_from": 2010,
                "year_to": 2025,
                "from_date": "2026-01-01",
                "to_date": "2026-12-31",
                "min_minutes": 30,
                "max_minutes": 120,
                "sort": "audio-desc",
            },
        )
        return {"reply": json.dumps(result), "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.post(
            "/api/chat", json={"messages": [{"role": "user", "content": "5.1 Krimi"}]}
        )

    response = asyncio.run(_run(app, scenario))
    assert response.status_code == 200, response.text
    assert captured["audio_filter"] == "5.1"
    assert captured["content_genre"] == "Krimi"
    assert captured["program_type"] == "Dokumentation"
    assert captured["resolution_filter"] == "1920x1080"
    assert captured["min_minutes"] == 30
    assert captured["max_minutes"] == 120
    assert captured["min_rating"] == 7
    assert captured["max_rating"] == 9
    assert (captured["min_votes"], captured["max_votes"]) == (50000, 100000)
    assert captured["min_tmdb_rating"] == 6
    assert captured["max_tmdb_rating"] == 8
    assert captured["year_from"] == 2010
    assert captured["year_to"] == 2025
    assert captured["from_date"] == "2026-01-01"
    assert captured["to_date"] == "2026-12-31"
    assert captured["sort"] == "audio-desc"


def _indexed_movies(service, root: Path, names: list[str]) -> list[str]:
    movies = []
    rows = []
    for name in names:
        path = root / f"{name}.mkv"
        path.write_bytes(b"video")
        modified = path.stat().st_mtime
        movies.append(MovieFile(
            path=path, canonical_key=normalize_title(name), aliases=(), year=2020,
            log_status="unknown", metadata=None, duration_seconds=None, width=None,
            height=None, audio_codecs=(), audio_channels=(), modified=modified,
        ))
        rows.append({
            "path": path.as_posix(), "video_mtime": modified, "tmdb_scanned": 1,
            "txt_scanned": 1, "tmdb_id": 42 if name == "Alpha" else None,
            "series_name": name.split(" - ")[0] if " - " in name else None,
        })
    service.last_library = build_index(
        movies, scanned_roots=(str(root),), root_counts={str(root): len(movies)}
    )
    service.library_metadata.upsert_batch(rows)
    service.library_metadata_worker.apply_rows(rows)
    return [row["path"] for row in rows]


def test_library_and_chat_filter_by_resolved_personal_marks(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    service = app.state.timer_service
    chat_results = []

    async def fake_chat(**kwargs):
        chat_results.append(await kwargs["run_tool"]("library_search", {
            "mark_status": "not_seen", "min_mark_rating": 5, "max_mark_rating": 5,
        }))
        return {"reply": "OK", "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        alpha, beta, gamma = _indexed_movies(service, tmp_path, ["Alpha", "Beta", "Gamma"])
        marks = service.media_marks
        assert service.mark_keys(alpha)[0] == "tmdb:42"
        marks.bind("admin", "name:previous", ["tmdb:42"])
        marks.edit("admin", "name:previous", {"status": "gesehen", "rating": 1})
        beta_key = service.mark_keys(beta)[0]
        assert beta_key.startswith("name:")
        marks.edit("admin", beta_key, {"status": "schauen", "rating": 5})
        marks.edit("other", beta_key, {"status": "gesehen", "rating": 1})

        async def matches(**params):
            response = await web.get("/api/library", params=params)
            assert response.status_code == 200, response.text
            return {row["path"]: row["mark_key"] for row in response.json()["recordings"]}

        assert await matches(mark_status="gesehen", max_mark_rating=1) == {alpha: "name:previous"}
        assert await matches(mark_status="schauen", min_mark_rating=5) == {beta: beta_key}
        assert set(await matches(mark_status="not_seen")) == {beta, gamma}
        assert await matches(mark_status="not_seen", min_mark_rating=1) == {beta: beta_key}
        response = await web.post("/api/chat", json={"messages": [{"role": "user", "content": "Filme"}]})
        assert response.status_code == 200, response.text
        assert [row["path"] for row in chat_results[0]["recordings"]] == [beta]

        def unavailable(*_args):
            raise OSError("marks unavailable")

        monkeypatch.setattr(marks, "resolve_many", unavailable)
        failed = await web.get("/api/library", params={"mark_status": "not_seen"})
        assert failed.status_code == 503
        assert "Markierungen" in failed.json()["detail"]

    asyncio.run(_run(app, scenario))


def test_library_series_keeps_episode_status_and_independent_median(tmp_path):
    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        paths = _indexed_movies(service, tmp_path, ["Alpha - Eins", "Alpha - Zwei", "Alpha - Drei"])
        for path, status, rating in zip(paths, ["schauen", "schauen", "gesehen"], [1, None, 4], strict=True):
            service.media_marks.edit("admin", service.mark_keys(path)[0], {"status": status, "rating": rating})
        response = await web.get("/api/library/series", params={
            "mark_status": "not_seen", "user_rating_from": 2.5, "user_rating_to": 2.5,
        })
        assert response.status_code == 200, response.text
        assert [(row["status"], row["user_rating"]) for row in response.json()["series"]] == [
            ("schauen", 2.5)
        ]

    asyncio.run(_run(app, scenario))


def test_chat_film_db_search_uses_filters_marks_and_user_headers(
    tmp_path: Path, monkeypatch
) -> None:
    import json
    import avior_mediamanagement.app as app_module

    app, _seen = _movie_db_app(tmp_path, with_chat=monkeypatch)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/collection/count":
            return httpx.Response(200, json={"count": 1})
        if request.url.path == "/api/collection":
            return httpx.Response(
                200,
                json=[
                    {
                        "tmdb_id": 27205,
                        "titel": "Inception",
                        "jahr": 2010,
                        "medientyp": "film",
                        "genres": ["Action", "Science Fiction"],
                        "land": ["USA", "Großbritannien"],
                        "regisseure": ["Christopher Nolan"],
                        "autoren": ["Christopher Nolan"],
                        "cast": [{"name": "Leonardo DiCaprio", "rolle": "Cobb"}],
                        "laufzeit_minuten": 148,
                        "tmdb_bewertung": 8.4,
                        "imdb_bewertung": 8.8,
                        "imdb_stimmen": 2500000,
                    }
                ],
            )
        return httpx.Response(404)

    app.state.movie_db = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://movie-db:3000"
    )
    service = app.state.timer_service
    service.media_marks.set_status("admin", 27205, "gesehen")
    service.media_marks.set_rating("admin", 27205, 4)

    async def fake_chat(**kwargs):
        result = await kwargs["run_tool"](
            "film_db_search",
            {
                "schauspieler": "Leonardo DiCaprio",
                "imdb_min": 8,
                "imdb_stimmen_min": 50000,
                "imdb_stimmen_max": 3000000,
                "jahr_min": 2009,
                "jahr_max": 2010,
                "status": "gesehen",
                "rating_min": 4,
                "rating_max": 4,
                "medientyp": "film",
                "sort": "imdb_stimmen_absteigend",
                "limit": 10,
            },
        )
        return {"reply": json.dumps(result), "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", fake_chat)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        return await web.post(
            "/api/chat",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": "In welchen Filmen spielt Leonardo DiCaprio mit?",
                    }
                ]
            },
        )

    response = asyncio.run(_run(app, scenario))
    assert response.status_code == 200, response.text
    payload = json.loads(response.json()["reply"])
    assert payload["total"] == 1
    assert payload["rows"][0]["title"] == "Inception"
    assert payload["rows"][0]["my_status"] == "gesehen"
    assert payload["rows"][0]["imdb_votes"] == 2500000
    assert payload["rows"][0]["my_rating"] == 4
    collection = next(
        request for request in seen if request.url.path == "/api/collection"
    )
    params = dict(collection.url.params)
    assert params["schauspieler"] == "Leonardo DiCaprio"
    assert params["imdb_min"] == "8"
    assert params["jahr_min"] == "2009" and params["jahr_max"] == "2010"
    assert "rating_max" not in params
    assert params["medientyp"] == "film"
    assert params["sort"] == "imdb_stimmen_absteigend"
    assert (params["imdb_stimmen_min"], params["imdb_stimmen_max"]) == ("50000", "3000000")
    assert params["limit"] == "10"
    assert params["ids"] == "27205"
    assert "status" not in params
    assert collection.headers["x-user-name"] == "admin"


def test_the_marks_of_the_signed_in_account(tmp_path: Path) -> None:
    app, _seen = _movie_db_app(tmp_path)

    async def scenario(web):
        anonymous = await web.get("/movie-db/api/me/user-data")
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}
        )
        too_many = await web.put(
            "/movie-db/api/me/movies/27205/rating", json={"sterne": 6}
        )
        written = await web.put(
            "/movie-db/api/me/movies/27205/rating", json={"sterne": 4}
        )
        bad_date = await web.put(
            "/movie-db/api/me/movies/27205/watch-status",
            json={"status": "gesehen", "status_at": "06.05.2024"},
        )
        status = await web.put(
            "/movie-db/api/me/movies/27205/watch-status",
            json={"status": "gesehen", "status_at": "2024-05-06"},
        )
        note = await web.put(
            "/movie-db/api/me/movies/27205/note", json={"text": "  Traum im Traum  "}
        )
        data = await web.get("/movie-db/api/me/user-data")
        return anonymous, too_many, written, bad_date, status, note, data

    anonymous, too_many, written, bad_date, status, note, data = asyncio.run(_run(app, scenario))

    assert anonymous.status_code == 401
    assert too_many.status_code == 400
    assert bad_date.status_code == 400
    assert (written.status_code, status.status_code, note.status_code) == (204, 204, 204)
    assert data.json()["mine"] == {
        "27205": {
            "rating": 4,
            "status": "gesehen",
            "status_at": "2024-05-06",
            "note": "Traum im Traum",
        }
    }
    assert data.json()["ratings"] == {"27205": {"avg": 4.0, "count": 1}}


def _run(app, scenario):
    async def wrapper():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                return await scenario(web)

    return wrapper()


def test_new_uses_the_recording_date_not_the_file_mtime() -> None:
    """A May recording stays old although the file was written in October."""
    from avior_mediamanagement.app import _is_new

    now = 1793000000.0  # 2026-10-26, roughly
    old_recording = {"recorded_at": "2026-05-25T18:23:00", "modified": now - 86400}
    fresh_recording = {"recorded_at": "2026-10-25T18:23:00", "modified": now - 400 * 86400}
    without_date = {"modified": now - 86400}
    old_without_date = {"modified": now - 400 * 86400}

    assert _is_new(old_recording, 90, now) is False
    assert _is_new(fresh_recording, 90, now) is True
    # A file without a stated date keeps the old mtime rule.
    assert _is_new(without_date, 90, now) is True
    assert _is_new(old_without_date, 90, now) is False
    assert _is_new(fresh_recording, 0, now) is False


def test_the_tmdb_rating_filter_accepts_only_the_zero_to_ten_scale(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        library_scanner=lambda _roots, **_kwargs: build_index(
            [], scanned_roots=(), root_counts={}
        ),
        start_scheduler=False,
    )

    async def run() -> list[int]:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                statuses = []
                for params in (
                    {"min_tmdb_rating": 11},
                    {"max_tmdb_rating": -1},
                    {"min_tmdb_rating": 9, "max_tmdb_rating": 8},
                ):
                    response = await web.get("/api/library", params=params)
                    statuses.append(response.status_code)
                ok = await web.get("/api/library", params={"min_tmdb_rating": 7})
                statuses.append(ok.status_code)
                return statuses

    assert asyncio.run(run()) == [400, 400, 400, 200]


def test_recommendations_require_native_decisions(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    endpoint = {"base_url": "https://provider.test/v1", "model": "same"}
    for api in ("openai", "ollama", None):
        assert app_module._configured_decision_endpoint({**endpoint, "api": api}) is None
    native = {**endpoint, "api": "decisions", "typed": True, "service_id": "first"}
    identity = app_module._provider_identity(native)
    assert identity == app_module._provider_identity(app_module._configured_decision_endpoint(native))
    for change in ({"api": "openai"}, {"model": "other"}, {"base_url": "https://other.test"}):
        assert identity != app_module._provider_identity({**native, **change})

    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        response = await web.post("/api/library/scrape-discrepancies/recommend")
        assert response.status_code == 503
        assert "Decisions" in response.json()["detail"]
        assert not app.state.timer_service.scrape_recommendation_job["running"]

    asyncio.run(_run(app, scenario))


def test_decision_endpoints_follow_service_order_and_restrict_catalog_jobs(tmp_path, monkeypatch):
    from avior_mediamanagement.app import chat_endpoints, decision_endpoints
    from avior_mediamanagement.config import load_config

    path = tmp_path / "config.yaml"
    write_config(path)
    config = load_config(path, {"LLM_SERVICE_URL": "http://gateway"})
    catalog = {"chat": [
        {"id": name, "model": name, "api": "openai", "fallback": name != "primary"}
        for name in ("primary", "free1", "free2")
    ]}
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: catalog)
    assert [row["model"] for row in chat_endpoints(config)] == ["primary", "free1", "free2"]
    static = [{"id": name, "model": name, "api": "openai", "fallback": name != "primary"}
              for name in ("primary", "backup", "third")]
    tasks = [{"id": "chat", "steps": static}]
    def get_tasks(url, **kwargs):
        assert url == "http://gateway/v1/tasks"
        return httpx.Response(200, request=httpx.Request("GET", url), json={"tasks": tasks})
    monkeypatch.setattr(httpx, "get", get_tasks)
    assert [row["model"] for row in chat_endpoints(config, for_job=True)] == ["primary", "backup", "third"]
    assert decision_endpoints(config) == []
    tasks.append({"id": "decision", "steps": [
        {"id": "d", "api": "systemone", "model": "nemotron", "typed": True},
    ]})
    route, = decision_endpoints(config)
    assert route["base_url"] == "http://gateway/v1" and route["service_id"] == "d"


def test_genre_prefill_refreshes_library_and_series_without_rescan(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path, require_auth=False)
    service = app.state.timer_service

    async def scenario(web):
        paths = _indexed_movies(service, tmp_path, ["Serie - Eins", "Serie - Zwei"])
        before = service.series_catalog_base()
        monkeypatch.setattr(app_module, "grounded_genres", lambda *args, **kwargs: {
            path: (["Drama"], "filmdb") for path in paths
        })
        app_module._run_genre_prefill(service, series_tv_genres={})
        assert not service.genre_prefill.get("error")
        after = service.series_catalog_base()
        assert after is not before
        assert after.rows[0]["content_genres"] == ["Drama"]
        response = await web.get("/api/library", params={"content_genre": "Drama"})
        assert {row["path"] for row in response.json()["recordings"]} == set(paths)

    asyncio.run(_run(app, scenario))


def test_genre_prefill_does_not_follow_replaced_video(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    app, _ = _movie_db_app(tmp_path)
    service = app.state.timer_service
    path, = _indexed_movies(service, tmp_path, ["Alpha"])
    worker = service.library_metadata_worker
    replacement = {"path": path, "video_mtime": worker.rows[path]["video_mtime"] + 1,
                   "content_genres": '["Drama"]'}

    def replace_before_verdict(*args, **kwargs):
        service.library_metadata.upsert_batch([replacement])
        worker.apply_rows([replacement])
        return {path: (["Krimi"], "filmdb")}

    monkeypatch.setattr(app_module, "grounded_genres", replace_before_verdict)
    app_module._run_genre_prefill(service, series_tv_genres={})
    assert not service.genre_prefill.get("error")
    assert worker.rows[path]["content_genres"] == '["Drama"]'
    assert service.library_metadata.get(path, replacement["video_mtime"])["content_genres"] == '["Drama"]'


def test_genre_prefill_writes_grounded_rows(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module
    from types import SimpleNamespace

    written: list[dict[str, object]] = []
    service = SimpleNamespace(
        last_library=SimpleNamespace(movies=[]),
        library_metadata_worker=SimpleNamespace(
            lock=threading.RLock(),
            apply_genre_rows=lambda _updates: None,
            rows={"/media/tv/Film.mkv": {"video_mtime": 1.0}},
        ),
        works=SimpleNamespace(path_genres=lambda: {}),
        series_catalog_base=lambda: None,
        config=SimpleNamespace(series=SimpleNamespace(episode_patterns=())),
        library_metadata=SimpleNamespace(
            update_genres_batch=lambda rows: written.extend(rows)
        ),
        genre_prefill={"running": True, "error": None},
    )
    monkeypatch.setattr(
        app_module,
        "grounded_genres",
        lambda *args, **kwargs: {"/media/tv/Film.mkv": (["Drama"], "filmdb")},
    )

    app_module._run_genre_prefill(service)

    assert written == [
        {
            "path": "/media/tv/Film.mkv",
            "video_mtime": 1.0,
            "content_genres": '["Drama"]',
            "genre_source": "filmdb",
            "genre_checked": 0,
        }
    ]
    assert service.genre_prefill["running"] is False


def test_genre_nfo_context_reads_plot_without_sending_it(tmp_path) -> None:
    import avior_mediamanagement.app as app_module

    nfo = tmp_path / "Film.nfo"
    nfo.write_text(
        "<movie><title>Film</title><year>2024</year>"
        "<plot>Ein  Plot\nText</plot><genre>Drama</genre></movie>",
        encoding="utf-8",
    )
    context = app_module._genre_nfo_context(str(tmp_path / "Film.mkv"))
    assert context["plot"] == "Ein Plot Text"
    assert context["genres"] == ["Drama"]
    assert "NFO-Plot" not in app_module._genre_context_parts(
        str(tmp_path / "Film.mkv"), {}
    )


def test_genre_prompt_template_is_configurable() -> None:
    from avior_mediamanagement.app import _genre_prompt

    text = _genre_prompt("Custom {genres} :: {items}", "1. Film: X")
    assert text.startswith("Custom ")
    assert ":: 1. Film: X" in text
    assert _genre_prompt("No placeholders", "1. Film: X").endswith("1. Film: X")


def _genre_job(tmp_path, monkeypatch, *titles):
    from types import SimpleNamespace
    import avior_mediamanagement.app as app_module
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    monkeypatch.setattr(app_module, "grounded_genres", lambda *args, **kwargs: {})
    movies = [SimpleNamespace(path=tmp_path / f"{title}.mkv") for title in titles]
    written = []
    service = SimpleNamespace(
        last_library=SimpleNamespace(movies=movies),
        library_metadata_worker=SimpleNamespace(
            lock=threading.RLock(),
            apply_genre_rows=written.extend,
            rows={movie.path.as_posix(): {"video_mtime": 1.0} for movie in movies},
        ),
        works=SimpleNamespace(path_genres=lambda: {}),
        series_catalog_base=lambda: None,
        config=SimpleNamespace(
            series=SimpleNamespace(episode_patterns=()),
            llm=SimpleNamespace(genre_prompt="{items}"),
        ),
        library_metadata=LibraryMetadataIndex(tmp_path / "genres.sqlite"),
        genre_prefill={"running": True},
    )
    return service, written


def test_genre_prefill_skips_cached_series_and_film_context(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, "Pilot", "Finale", "Film")
    pilot, finale, film = service.library_metadata_worker.rows
    service.series_catalog_base = lambda: SimpleNamespace(
        rows=[{"key": "show", "name": "Show"}],
        members={"show": [SimpleNamespace(path=pilot), SimpleNamespace(path=finale)]},
    )
    endpoints = [{"api": "openai", "base_url": "https://primary", "model": "m"}]
    txt, nfo, prompts = [], [], []

    async def chat(endpoint, messages):
        prompts.append(messages[1]["content"])
        return '{"1":{"genres":["Drama"]},"2":{"genres":["Krimi"]}}'

    monkeypatch.setattr(app_module.chat_module, "json_content", chat)
    monkeypatch.setattr(app_module, "_genre_sidecar_context", lambda path: txt.append(path) or {})
    monkeypatch.setattr(app_module, "_genre_nfo_context", lambda path: nfo.append(path) or {})
    app_module._run_genre_prefill(service, {}, endpoints)
    assert prompts == ["1. Serie: Show | Episoden: Pilot, Finale\n2. Film: Film"]
    assert txt == nfo == [pilot, film]
    assert [row["content_genres"] for row in written] == ['["Drama"]', '["Drama"]', '["Krimi"]']

    app_module._run_genre_prefill(service, {}, endpoints)
    assert not service.genre_prefill["error"]
    assert written[3:] == written[:3]
    assert len(prompts) == 1
    assert txt == nfo == [pilot, film]


def test_genre_prefill_retries_cached_empty_llm_result(tmp_path, monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, "Ein Film")
    primary = {"api": "openai", "base_url": "https://primary", "model": "m"}
    endpoints = [primary, {**primary, "model": "fallback"}]
    replies = iter(['{"1":{"genres":["unknown"]}}', '{"1":{"genres":["Drama"]}}'])

    async def chat(endpoint, messages):
        assert endpoint == primary
        return next(replies)

    monkeypatch.setattr(app_module.chat_module, "json_content", chat)
    app_module._run_genre_prefill(service, {}, endpoints)
    assert service.genre_prefill["failed"] == 0
    assert written[0]["genre_checked"] == 1
    assert written[0]["content_genres"] == "[]"
    path = written[0]["path"]
    assert service.library_metadata.llm_genres_many(
        [path], app_module._provider_identity(primary), app_module.genre_prompt_version("{items}"),
    ) == {path: []}
    app_module._run_genre_prefill(service, {}, endpoints)
    assert written[1]["content_genres"] == '["Drama"]'


def test_genre_prefill_retries_only_missing_and_caches_actual_provider(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, "A", "B", "C")
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://model", "model": "m"}
    fallback = {"service_id": "second", "api": "ollama", "base_url": "https://model", "model": "m"}
    calls = []

    def decisions(endpoint, text, questions, label):
        calls.append(text)
        return {
            key: {"noul": 0.9 if key.endswith("__g0") else 0.1}
            for key in questions if key != "2__g1" and not key.startswith("3__")
        }

    async def chat(endpoint, messages):
        calls.append(messages[1]["content"])
        return '{"1":{"genres":["Krimi"]},"3":{"genres":["Action"]}}'

    monkeypatch.setattr(app_module, "_decision_api_answers", decisions)
    monkeypatch.setattr(app_module.chat_module, "json_content", chat)
    app_module._run_genre_prefill(service, {}, [primary, fallback])
    assert calls == ["1. Film: A\n2. Film: B\n3. Film: C", "1. Film: B\n2. Film: C"]
    assert service.genre_prefill["failed"] == 1
    assert [row["content_genres"] for row in written] == ['["Drama"]', '["Krimi"]']
    lookup = service.library_metadata.llm_genres_many
    version = app_module.genre_prompt_version("{items}")
    path = written[1]["path"]
    assert lookup([path], app_module._provider_identity(fallback), version) == {path: ["Krimi"]}
    assert lookup([path], app_module._provider_identity(primary), app_module._GENRE_QUESTIONS_REVISION) == {}

    # Successful fallback verdicts stay usable; only C still needs a verdict.
    calls.clear()
    app_module._run_genre_prefill(service, {}, [primary, fallback])
    assert calls == ["1. Film: C"]
    calls.clear()
    service.config.llm.genre_prompt = "new {items}"
    app_module._run_genre_prefill(service, {}, [primary, fallback])
    assert calls == ["1. Film: B"]
    calls.clear()
    app_module._run_genre_prefill(service, {}, [{**primary, "model": "new"}])
    assert calls == ["1. Film: A\n2. Film: B\n3. Film: C"]


def test_genre_prefill_keeps_results_when_quota_stays_empty(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, *(f"Film {n:02}" for n in range(15)))
    primary = {"typed": True, "service_id": "first", "api": "decisions", "base_url": "https://model", "model": "m"}
    calls = []

    def post(url, json=None, **_kwargs):
        calls.append(json["id"])
        return SimpleNamespace(
            status_code=200 if len(calls) == 1 else 429,
            json=lambda: {"answers": {
                key: {"noul": 0.9 if key.endswith("__g0") else 0.1} for key in json["questions"]
            }},
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(app_module, "_QUOTA_WAIT_SECONDS", 0)
    app_module._run_genre_prefill(service, {}, [primary, dict(primary, service_id="second")])
    assert calls == ["first", "first"]
    assert len(written) == 10
    assert (service.genre_prefill["running"], service.genre_prefill["done"]) == (False, 10)
    assert "Kontingent" in service.genre_prefill["error"]


def test_genre_prefill_does_not_reuse_another_chat_protocol(tmp_path, monkeypatch):
    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, "Film")
    primary = {"api": "openai", "base_url": "https://model", "model": "m"}
    fallback = {**primary, "api": "ollama"}
    calls = []

    async def chat(endpoint, messages):
        calls.append(endpoint)
        if len(calls) == 1:
            raise RuntimeError("offline")
        if endpoint == fallback:
            return '{"1":{"genres":["Krimi"]}}'
        return '{"1":{"genres":["Drama"]}}'

    monkeypatch.setattr(app_module.chat_module, "json_content", chat)
    app_module._run_genre_prefill(service, {}, [primary, fallback])
    app_module._run_genre_prefill(service, {}, [primary])
    assert calls == [primary, fallback, primary]
    assert [row["content_genres"] for row in written] == ['["Krimi"]', '["Drama"]']


def test_decisions_genre_batch_distinguishes_negative_from_invalid(monkeypatch):
    import avior_mediamanagement.app as app_module

    def answers(endpoint, text, questions, label):
        return {
            **{key: {"noul": 0.1} for key in questions},
            "2__g0": {"noul": True},
            "3__g0": {"noul": 1.1},
            "4__g0": {},
        }

    monkeypatch.setattr(app_module, "_decision_api_answers", answers)
    assert app_module._decisions_genre_batch(
        {"api": "decisions"}, ["A", "B", "C", "D"]
    ) == {1: []}


def test_decisions_genre_batch_reads_noul_probabilities(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "answers": {
                    "1__g4": {"type": "noul", "noul": 0.9},
                    "1__g0": {"type": "noul", "noul": 0.7},
                    **{
                        f"1__g{i}": {"type": "noul", "noul": 0.1}
                        for i in range(len(app_module.CANONICAL_GENRES)) if i not in (0, 4)
                    },
                }
            }

    captured: dict[str, object] = {}

    def fake_post(url, json=None, headers=None, timeout=None, **kwargs):
        captured.update(url=url, json=json, headers=headers)
        return FakeResponse()

    monkeypatch.setattr(httpx, "post", fake_post)
    result = app_module._decisions_genre_batch(
        {"api": "systemone", "typed": True, "base_url": "http://llm-service:8643/v1", "service_id": "fallback", "model": "nemotron"},
        ["Film: X"],
    )
    assert result == {1: ["Krimi", "Drama"]}
    assert str(captured["url"]).endswith("/v1/decisions")
    assert captured["json"]["id"] == "fallback" and not captured["headers"]
    assert "1__g4" in captured["json"]["questions"]


def test_decision_policy_rejection_stops_genre_and_discrepancy_fallback(monkeypatch):
    import pytest
    from fastapi import HTTPException
    import avior_mediamanagement.app as app_module

    sent = []

    def reject(url, **kwargs):
        sent.append(kwargs["json"]["id"])
        return httpx.Response(422, text="private")

    monkeypatch.setattr(httpx, "post", reject)
    routes = [app_module.ConfiguredEndpoint("decisions", "http://test/v1", name, name, 5)
              for name in ("primary", "backup")]
    with pytest.raises(HTTPException) as genre:
        app_module._llm_genre_batch(app_module._genre_providers(routes, "{items}"), ["Film"], asyncio.run)
    with pytest.raises(HTTPException) as discrepancy:
        app_module._llm_discrepancy_batch(routes, ["Film"])
    assert genre.value.status_code == discrepancy.value.status_code == 422
    assert sent == ["primary", "primary"]


def test_decisions_genre_batch_returns_none_on_http_error(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    class FakeResponse:
        status_code = 400
        text = "bad decision request"

    monkeypatch.setattr(
        httpx, "post", lambda *args, **kwargs: FakeResponse()
    )
    assert (
        app_module._decisions_genre_batch(
            {"api": "systemone", "typed": True, "base_url": "http://llm-service:8643/v1", "service_id": "fallback", "model": "nemotron"},
            ["Film: X"],
        )
        is None
    )


def test_llm_genres_parser_takes_only_canonical_answers() -> None:
    from avior_mediamanagement.app import _parse_llm_genres

    text = (
        '{"1": {"genres": ["Krimi", "Neuverfilmung"], "reason": "Tatort"},'
        ' "2": {"genres": ["unknown"]}}'
    )
    assert _parse_llm_genres(text, 2) == {1: ["Krimi"], 2: []}


def test_llm_genres_parser_reads_result_lists() -> None:
    from avior_mediamanagement.app import _parse_llm_genres

    text = '{"results": [{"index": 1, "genres": ["Drama"]}, {"index": 2, "genres": []}]}'
    assert _parse_llm_genres(text, 2) == {1: ["Drama"]}


def test_genre_prefill_asks_llm_for_unresolved_film(monkeypatch) -> None:
    import avior_mediamanagement.app as app_module
    from pathlib import Path
    from types import SimpleNamespace

    async def fake_chat(endpoints, messages):
        assert "Krimi-Sammlung" in messages[1]["content"]
        assert "Titel: Ein Film" in messages[1]["content"]
        assert "Genre (Info): Krimi" in messages[1]["content"]
        assert "Land: Deutschland" in messages[1]["content"]
        assert "Sender:" not in messages[1]["content"]
        assert "Beschreibung: Ein Krimi über einen Ermittler." in messages[1]["content"]
        assert "NFO-Plot" not in messages[1]["content"]
        return '{"1": {"genres": ["Krimi", "Drama"]}}'

    monkeypatch.setattr(app_module.chat_module, "json_content", fake_chat)
    monkeypatch.setattr(app_module, "grounded_genres", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        app_module,
        "_genre_sidecar_context",
        lambda _path: {
            "title": "Ein Film",
            "genre": "Krimi",
            "countries": ["Deutschland"],
            "year": 2024,
            "channel": "ARD",
            "duration": 90,
            "description": "Ein Krimi über einen Ermittler.",
        },
    )
    monkeypatch.setattr(
        app_module,
        "_genre_nfo_context",
        lambda _path: {"title": "Ein Film", "year": "2024", "plot": "Geheimer NFO-Plot"},
    )
    path = "/media/tv/KrimiHD/Ein Film.mkv"
    written: list[dict[str, object]] = []
    cached: list[tuple[object, ...]] = []
    service = SimpleNamespace(
        last_library=SimpleNamespace(movies=[SimpleNamespace(path=Path(path))]),
        library_metadata_worker=SimpleNamespace(
            lock=threading.RLock(),
            apply_genre_rows=lambda _updates: None,
            rows={path: {"video_mtime": 1.0, "info_line": "Krimiserie"}},
        ),
        works=SimpleNamespace(path_genres=lambda: {}),
        series_catalog_base=lambda: None,
        config=SimpleNamespace(
            series=SimpleNamespace(episode_patterns=()),
            llm=SimpleNamespace(genre_prompt=None),
        ),
        library_metadata=SimpleNamespace(
            llm_genres_many=lambda *args: {},
            set_llm_genres_batch=cached.extend,
            update_genres_batch=lambda rows: written.extend(rows),
        ),
        genre_prefill={"running": True},
    )

    app_module._run_genre_prefill(service, {}, [{"base_url": "x", "model": "m"}])

    assert cached
    assert cached[0][-1] == app_module.genre_prompt_version(app_module.DEFAULT_GENRE_PROMPT)
    assert written == [
        {
            "path": path,
            "video_mtime": 1.0,
            "content_genres": '["Krimi", "Drama"]',
            "genre_source": "llm",
            "genre_checked": 1,
        }
    ]


def test_genre_prefill_does_not_cache_failed_llm_batch(tmp_path, monkeypatch) -> None:
    import avior_mediamanagement.app as app_module

    service, written = _genre_job(tmp_path, monkeypatch, "Film")
    primary = {"api": "openai", "base_url": "https://model", "model": "m"}
    fallback = {**primary, "model": "other"}
    calls = []

    async def chat(endpoint, messages):
        calls.append(endpoint)
        if endpoint == primary:
            return '{"1":{"genres":["Drama"]}'
        return ""

    monkeypatch.setattr(app_module.chat_module, "json_content", chat)
    app_module._run_genre_prefill(service, {}, [primary, fallback])
    assert calls == [primary, fallback]
    assert written == []
    assert service.genre_prefill["running"] is False
    assert service.genre_prefill["failed"] == 1
    for endpoint in calls:
        assert service.library_metadata.llm_genres_many(
            [(tmp_path / "Film.mkv").as_posix()], app_module._provider_identity(endpoint),
            app_module.genre_prompt_version("{items}"),
        ) == {}


# --- automatic episode prefill ------------------------------------------------

_PREFILL_URL = "/api/library/series/episodes/prefill"


def _prefill_app(tmp_path: Path, *, timeout_seconds: int = 60, state_dir: Path | None = None):
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    example = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "config.example.yaml").read_text(encoding="utf-8")
    )
    data["series"] = dict(example["series"])
    data["series"]["episode_prefill_timeout_seconds"] = timeout_seconds
    config_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    state = state_dir or (tmp_path / "state")
    app = _app_factory(
        config_path,
        state,
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        require_auth=True,
        environment={"ADMIN_PASSWORD": "startpasswort-1"},
    )
    app.state.users.set_password("admin", "startpasswort-1", must_change_password=False)
    service = app.state.timer_service
    service.environment = {"AVIOR_DEDUP_URL": "http://dedup/", "AVIOR_DEDUP_API_TOKEN": "token"}
    return app, service


def _prefill_base(rows):
    from types import SimpleNamespace

    return SimpleNamespace(
        rows=tuple({"key": key, "name": name, "episodes": len(members)} for key, name, members in rows),
        members={
            key: tuple(SimpleNamespace(path=path, episode=episode) for path, episode in members)
            for key, name, members in rows
        },
    )


def _episode_status_payload(
    client_job_id: str,
    paths: list[str],
    results: list[dict],
    *,
    running: bool = False,
    cancelled: bool = False,
    error: str | None = None,
    current: str | None = None,
    provider_notices: list[str] | None = None,
):
    applied = sum(1 for result in results if result["status"] == "applied")
    skipped = sum(1 for result in results if result["status"] == "skipped")
    failed = sum(1 for result in results if result["status"] == "failed")
    normalized = [
        {
            "path": result["path"],
            "status": result["status"],
            "reason": result.get("reason"),
            "ok": result["status"] == "applied",
            "afterworks": result.get("afterworks") or [],
        }
        for result in results
    ]
    return {
        "client_job_id": client_job_id,
        "running": running,
        "cancelled": cancelled,
        "total": len(paths),
        "done": len(normalized),
        "ok": applied,
        "skipped": skipped,
        "failed": failed,
        "current": current,
        "error": error,
        "results": normalized,
        "provider_notices": provider_notices or [],
        "pending_afterworks": [],
    }


def _install_prefill_dedup(monkeypatch, handler):
    calls: list[tuple[str, str, dict | None]] = []

    def respond(_transport, request):
        data = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, data))
        return handler(request, data, calls)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    return calls


def _wait_prefill(client, *, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    status = None
    while time.monotonic() < deadline:
        status = client.get(_PREFILL_URL).json()
        if not status["running"]:
            return status
        time.sleep(0.01)
    raise AssertionError(f"prefill still running: {status}")


def test_episode_prefill_candidates_require_recognized_serien_krimi_roots() -> None:
    from types import SimpleNamespace

    from avior_mediamanagement.app import _episode_prefill_candidates

    def base(rows):
        return SimpleNamespace(
            rows=tuple({"key": key, "name": name, "episodes": episodes} for key, name, episodes, _paths in rows),
            members={
                key: tuple(SimpleNamespace(path=path, episode=f"Ep{i}") for i, path in enumerate(paths))
                for key, _name, _episodes, paths in rows
            },
        )

    def paths(root, count=4):
        return [f"/media/tv/{root}/Series/Ep{i}.mkv" for i in range(count)]

    catalog = base([
        ("alpha", "Alpha", 4, paths("SerienHD")),
        ("beta", "Beta", 4, [*paths("KrimiHD", 3), "/media/other/Beta/Ep.mkv"]),
        ("gamma", "Gamma", 4, paths("DokHD")),
        ("delta", "Delta", 4, [*paths("SerienHD", 3), "/media/tv/DokHD/Delta/Ep.mkv"]),
        ("epsilon", "Epsilon", 3, paths("SerienHD", 3)),
        ("zeta", "Zeta", 4, paths("KrimiHD")),
        ("noslash", "NoSlash", 4, ["/mnt/media/SerienHD/NoSlash/Ep.mkv"] * 4),
    ])
    assert _episode_prefill_candidates(catalog) == [("alpha", "Alpha"), ("zeta", "Zeta")]


def test_episode_prefill_status_payload_omits_plan_and_only_saves_changes(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from avior_mediamanagement.episode_prefill import EpisodePrefillRunner

    runner = EpisodePrefillRunner(
        SimpleNamespace(state_dir=tmp_path, environment={}), lambda _paths: None
    )
    paths = [f"/media/tv/SerienHD/Series/Episode {index}.mkv" for index in range(20000)]
    job = {
        "key": "series", "name": "Series", "client_job_id": "job",
        "series_name": "Series", "timeout_seconds": 60,
        "paths": paths, "hints": {}, "local_results": [], "dedup_results": [],
        "state": "polling", "post_attempted": True, "accepted": True,
        "cancel_sent": False, "refreshed_paths": [], "error": None,
        "cancelled": False, "provider_notices": [],
    }
    runner.state.update(
        running=True, phase="running", client_job_id="job", total=len(paths),
        series_jobs=[job],
    )
    status = runner.public_status()
    assert "series_jobs" not in status and "results" not in status
    writes: list[int] = []
    original = runner._save_locked
    runner._save_locked = lambda: writes.append(1) or original()  # type: ignore[method-assign]
    dedup_status = {
        "results": [{"path": paths[0], "status": "skipped", "reason": "season_unknown"}],
        "current": paths[1], "running": True,
    }
    runner._adopt_status(job, dedup_status)
    first = len(writes)
    assert first > 0
    for _ in range(10):
        runner._adopt_status(job, dedup_status)
    assert len(writes) == first


def test_episode_prefill_logs_series_start_each_episode_and_summary(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from avior_mediamanagement.applog import ApplicationLog
    from avior_mediamanagement.episode_prefill import EpisodePrefillRunner

    log = ApplicationLog(tmp_path)
    runner = EpisodePrefillRunner(
        SimpleNamespace(state_dir=tmp_path, environment={}, log=log),
        lambda _paths: None,
    )
    job = {
        "key": "series", "name": "Serie", "client_job_id": "job-1",
        "series_name": "Serie", "timeout_seconds": 60,
        "paths": ["/media/tv/SerienHD/Serie/Folge 1.mkv", "/media/tv/SerienHD/Serie/Folge 2.mkv"],
        "hints": {}, "local_results": [], "dedup_results": [],
        "state": "polling", "post_attempted": True, "accepted": True,
        "cancel_sent": False, "refreshed_paths": [], "error": None,
        "cancelled": False, "provider_notices": [],
    }
    runner.state["series_jobs"] = [job]
    runner._log_series_start(job)
    status = {
        "results": [
            {"path": job["paths"][0], "status": "applied", "reason": None},
            {"path": job["paths"][1], "status": "failed", "reason": "provider_unavailable",
             "warnings": ["OMDb: Anfrage fehlgeschlagen."]},
        ],
        "current": None, "running": False,
    }
    runner._adopt_status(job, status)
    runner._adopt_status(job, status)
    runner._log_series_summary(job, "complete")
    entries = log.entries(area="episode-prefill", limit=20)["entries"]
    messages = [entry["message"] for entry in entries]
    assert len(entries) == 4
    assert any("Serie: Start (2 Folgen)" in line for line in messages)
    assert sum("Folge 1.mkv: ergänzt" in line for line in messages) == 1
    assert sum("Folge 2.mkv: fehlgeschlagen (provider_unavailable)" in line for line in messages) == 1
    assert any("1 ergänzt, 0 übersprungen, 1 fehlgeschlagen" in line for line in messages)
    assert any("OMDb: Anfrage fehlgeschlagen." in str(entry.get("detail") or "") for entry in entries)


def test_episode_prefill_endpoints_require_admin_and_index(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    app, service = _prefill_app(tmp_path)
    with TestClient(app) as client:
        assert client.get(_PREFILL_URL).status_code == 401
        assert client.delete(_PREFILL_URL).status_code == 401
        app.state.users.create("reader", "reader-passwort-1", "user_ro", must_change_password=False)
        assert client.post("/api/auth/login", json={"username": "reader", "password": "reader-passwort-1"}).is_success
        assert client.get(_PREFILL_URL).status_code == 403
        assert client.post(_PREFILL_URL).status_code == 403
        assert client.delete(_PREFILL_URL).status_code == 403
        assert client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"}).is_success
        assert client.post(_PREFILL_URL).status_code == 409
        assert client.get(_PREFILL_URL).json()["total"] == 0


def test_episode_prefill_planning_phase_is_visible_before_build_finishes(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.episode_prefill as prefill

    app, service = _prefill_app(tmp_path)
    base = _prefill_base([])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    entered = threading.Event()
    release = threading.Event()
    real_build = prefill.build_plan

    def slow_build(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(prefill, "build_plan", slow_build)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        started = client.post(_PREFILL_URL)
        assert started.status_code == 200
        assert started.json()["running"] is True and started.json()["phase"] == "planning"
        assert entered.wait(2)
        assert client.get(_PREFILL_URL).json()["phase"] == "planning"
        release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            status = client.get(_PREFILL_URL).json()
            if not status["running"]:
                break
            time.sleep(0.01)
        assert status["running"] is False and status["phase"] == "complete"


def test_episode_prefill_target_selection_hints_payload_and_counts(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module

    app, service = _prefill_app(tmp_path, timeout_seconds=90)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    valid_nfo = (
        '<episodedetails><uniqueid type="tmdb_episode">100</uniqueid>'
        '<tmdb_series_id>5</tmdb_series_id><season>1</season><episode>2</episode>'
        '<nfostatus>Check nfo file</nfostatus></episodedetails>'
    )

    def movie(name: str, nfo: str | None = None) -> Path:
        path = series_dir / name
        path.write_bytes(b"video")
        if nfo is not None:
            path.with_suffix(".nfo").write_text(nfo, encoding="utf-8")
        return path

    missing_nfo = movie("Alpha S01E01.mkv")
    valid = movie("Alpha S01E02.mkv", valid_nfo)
    movie_root = movie("Alpha S01E03.mkv", "<movie><year>2000</year></movie>")
    broken = movie("Alpha S01E04.mkv", "<episodedetails><broken")
    guide_path = movie("Alpha Besonderes.mkv")
    guide_path.with_suffix(".txt").write_text(
        "[0]\nTitle=Das Besondere\nSeries=Alpha\nEpisode=6\n", encoding="utf-8"
    )
    missing_file = series_dir / "Alpha S01E09.mkv"
    guide_data = [
        {"season": 2, "episode": 5, "running": 5, "title": "Das Besondere"},
        {"season": 2, "episode": 6, "running": 6, "title": "Das Besondere"},
    ]
    with sqlite3.connect(service.series_catalog.path) as connection:
        connection.execute(
            "INSERT INTO series_episode_guide "
            "(series_key, name, source_url, episodes_json, fetched_at, season_checked) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("alpha", "Alpha", "https://example.test/alpha", json.dumps(guide_data), time.time(), 1),
        )
        connection.commit()
    members = [
        (valid.as_posix(), "Folge 2"),
        (missing_nfo.as_posix(), "Folge 1"),
        (movie_root.as_posix(), "Folge 3"),
        (broken.as_posix(), "Folge 4"),
        (guide_path.as_posix(), "Das Besondere"),
        (missing_file.as_posix(), "Folge 9"),
    ]
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    refreshed: list[str] = []
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata",
        lambda _service, paths, **kwargs: refreshed.extend(paths),
    )
    broken_before = broken.with_suffix(".nfo").read_bytes()
    valid_before = valid.with_suffix(".nfo").read_bytes()

    def handle(_request, data, calls):
        if _request.method == "POST":
            return httpx.Response(202, json={"client_job_id": data["client_job_id"]})
        # The follow-up GET after acceptance: same object is referenced by calls[0].
        payload = calls[0][2]
        results = [
            {"path": path, "status": "applied", "reason": None}
            for path in payload["paths"]
        ]
        return httpx.Response(
            200,
            json=_episode_status_payload(payload["client_job_id"], payload["paths"], results),
        )

    calls = _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        started = client.post(_PREFILL_URL)
        assert started.status_code == 200, started.text
        status = _wait_prefill(client)
        assert status["running"] is False and status["phase"] == "complete"
        assert status["total"] == 5
        assert status["done"] == 5
        assert status["applied"] == 3 and status["skipped"] == 2 and status["failed"] == 0
        assert status["client_job_id"]
        posts = [call for call in calls if call[0] == "POST"]
        assert len(posts) == 1
        payload = posts[0][2]
        assert payload["series_name"] == "Alpha"
        assert payload["timeout_seconds"] == 90
        assert payload["client_job_id"] == status["client_job_id"]
        assert set(payload["paths"]) == {
            missing_nfo.as_posix(), movie_root.as_posix(), guide_path.as_posix(),
        }
        assert payload["hints"] == {
            missing_nfo.as_posix(): {"season": 1, "episode": 1},
            movie_root.as_posix(): {"season": 1, "episode": 3},
            guide_path.as_posix(): {"season": 2, "episode": 6},
        }
        assert "results" not in status and "series_jobs" not in status
        saved = json.loads((tmp_path / "state" / "episode-prefill.json").read_text(encoding="utf-8"))
        by_path = {item["path"]: item for item in saved["results"]}
        assert by_path[broken.as_posix()]["status"] == "skipped"
        assert by_path[broken.as_posix()]["reason"] == "nfo_not_preservable"
        assert by_path[missing_file.as_posix()]["reason"] == "missing_file"
        assert valid.as_posix() not in by_path
        assert sorted(refreshed) == sorted(payload["paths"])
        assert broken.with_suffix(".nfo").read_bytes() == broken_before
        assert valid.with_suffix(".nfo").read_bytes() == valid_before


def test_episode_prefill_waits_for_scraper_slot_and_cancel_is_immediate(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    app, service = _prefill_app(tmp_path)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    members = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        members.append((path.as_posix(), f"Folge {index}"))
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    calls = _install_prefill_dedup(
        monkeypatch,
        lambda _request, _data, _calls: httpx.Response(500, json={"detail": "unexpected"}),
    )
    service.scrape_rescrape_job["running"] = True
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        started = client.post(_PREFILL_URL)
        assert started.status_code == 200
        assert started.json()["running"] is True and started.json()["phase"] == "planning"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            status = client.get(_PREFILL_URL).json()
            if status["phase"] == "waiting":
                break
            time.sleep(0.01)
        assert status["phase"] == "waiting"
        second = client.post(_PREFILL_URL)
        assert second.status_code == 200 and second.json()["running"] is True
        assert calls == []
        cancelled = client.delete(_PREFILL_URL)
        assert cancelled.status_code == 200
        body = cancelled.json()
        assert body["running"] is False and body["cancelled"] is True and body["phase"] == "cancelled"
        assert calls == []
        deadline = time.monotonic() + 2
        while service.episode_prefill.worker_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not service.episode_prefill.worker_alive()
    assert service.scrape_rescrape_job["running"] is True


def test_episode_prefill_cancel_after_accept_sends_delete_and_blocks_scrapes(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module

    app, service = _prefill_app(tmp_path)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    members = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        members.append((path.as_posix(), f"Folge {index}"))
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata", lambda _service, paths, **kwargs: None
    )
    monkeypatch.setattr(
        app_module, "_known_library_paths", lambda _service, _paths: [Path(members[0][0])]
    )
    state = {"deleted": False, "client_job_id": None, "paths": None}
    delete_calls = []

    def handle(request, data, calls):
        if request.method == "POST":
            state["client_job_id"] = data["client_job_id"]
            state["paths"] = data["paths"]
            return httpx.Response(202, json={"client_job_id": data["client_job_id"]})
        if request.method == "DELETE":
            delete_calls.append(request.url.path)
            state["deleted"] = True
            return httpx.Response(202, json={"client_job_id": state["client_job_id"]})
        if not state["deleted"]:
            return httpx.Response(200, json=_episode_status_payload(
                state["client_job_id"], state["paths"], [], running=True,
                current=state["paths"][0],
            ))
        return httpx.Response(200, json=_episode_status_payload(
            state["client_job_id"], state["paths"],
            [{"path": state["paths"][0], "status": "applied", "reason": None}],
            cancelled=True,
        ))

    calls = _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        started = client.post(_PREFILL_URL)
        assert started.status_code == 200
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = client.get(_PREFILL_URL).json()
            if status["phase"] == "running" and status["current_episode"]:
                break
            time.sleep(0.01)
        assert status["running"] is True and status["current_episode"] == members[0][0]
        blocked = client.post(
            "/api/library/scrape-discrepancies/rescrape", json={"paths": [members[0][0]]}
        )
        assert blocked.status_code == 409
        cancelled = client.delete(_PREFILL_URL)
        assert cancelled.status_code == 200 and cancelled.json()["cancelled"] is True
        final = _wait_prefill(client)
        assert final["running"] is False
        assert final["cancelled"] is True and final["phase"] == "cancelled"
        assert final["applied"] == 1 and final["done"] == 1 and final["total"] == 4
        assert delete_calls == [f"/api/selection/episode-prefill/jobs/{state['client_job_id']}"]
        assert [call[0] for call in calls].count("POST") == 1


def test_episode_prefill_pending_afterwork_survives_restart(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module

    state_dir = tmp_path / "state"
    app, service = _prefill_app(tmp_path, state_dir=state_dir)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    members = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        members.append((path.as_posix(), f"Folge {index}"))
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)

    def fail_refresh(_service, _paths, **kwargs):
        raise OSError("index offline")

    monkeypatch.setattr(app_module, "_refresh_nfo_metadata", fail_refresh)

    def handle(request, data, calls):
        if request.method == "POST":
            return httpx.Response(202, json={"client_job_id": data["client_job_id"]})
        payload = calls[0][2]
        results = [
            {"path": path, "status": "applied", "reason": None}
            for path in payload["paths"]
        ]
        return httpx.Response(
            200, json=_episode_status_payload(payload["client_job_id"], payload["paths"], results)
        )

    _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        assert client.post(_PREFILL_URL).status_code == 200
        status = _wait_prefill(client)
        assert status["applied"] == 4
        assert len(status["pending_afterworks"]) == 4
        assert {item["path"] for item in status["pending_afterworks"]} == {
            path for path, _episode in members
        }
        assert all(item["kind"] == "metadata" and item["attempts"] >= 1 for item in status["pending_afterworks"])
        saved = json.loads((state_dir / "episode-prefill.json").read_text(encoding="utf-8"))
        assert saved["client_job_id"] == status["client_job_id"]
        assert len(saved["pending_afterworks"]) == 4

    second, service2 = _prefill_app(tmp_path, state_dir=state_dir)
    assert service2.episode_prefill.has_blocking_work() is True
    refreshed: list[str] = []
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata",
        lambda _service, paths, **kwargs: refreshed.extend(paths),
    )
    _install_prefill_dedup(
        monkeypatch,
        lambda _request, _data, _calls: (_ for _ in ()).throw(AssertionError("unexpected Dedup call")),
    )
    with TestClient(second) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        status = client.get(_PREFILL_URL).json()
        assert status["pending_afterworks"] == []
        assert status["applied"] == 4
        assert sorted(refreshed) == sorted(path for path, _episode in members)


def test_episode_prefill_reconnects_persisted_dedup_job_without_posting(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module
    from avior_mediamanagement.episode_prefill import default_state

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    paths = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        paths.append(path.as_posix())
    client_job_id = "22222222-2222-2222-2222-222222222222"
    saved = default_state()
    saved.update(
        running=True, phase="running", started_at=time.time(), timeout_seconds=60,
        client_job_id=client_job_id,
        series_jobs=[{
            "key": "alpha", "name": "Alpha", "client_job_id": client_job_id,
            "series_name": "Alpha", "timeout_seconds": 60, "paths": paths,
            "hints": {path: {"season": 1, "episode": index} for index, path in enumerate(paths, 1)},
            "all_paths": paths, "local_results": [], "state": "accepted",
            "post_attempted": True, "accepted": True, "cancel_sent": False,
            "dedup_results": [], "refreshed_paths": [], "error": None,
            "cancelled": False, "provider_notices": [],
        }],
    )
    (state_dir / "episode-prefill.json").write_text(json.dumps(saved), encoding="utf-8")
    app, service = _prefill_app(tmp_path, state_dir=state_dir)
    refreshed: list[str] = []
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata",
        lambda _service, items, **kwargs: refreshed.extend(items),
    )

    def handle(request, data, calls):
        assert request.method == "GET", "an accepted job must be read, never resubmitted"
        results = [
            {"path": path, "status": "applied", "reason": None} for path in paths
        ]
        return httpx.Response(
            200, json=_episode_status_payload(client_job_id, paths, results)
        )

    calls = _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        status = client.get(_PREFILL_URL).json()
        assert status["running"] is False and status["phase"] == "complete"
        assert status["applied"] == 4 and status["skipped"] == 0
        assert sorted(refreshed) == sorted(paths)
        assert [call[0] for call in calls] == ["GET"]


def test_episode_prefill_unknown_dedup_outcome_is_reported_and_blocks_new_run(
    tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from avior_mediamanagement.episode_prefill import default_state

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    paths = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        paths.append(path.as_posix())
    client_job_id = "33333333-3333-3333-3333-333333333333"
    saved = default_state()
    saved.update(
        running=True, phase="running", started_at=time.time(), timeout_seconds=60,
        client_job_id=client_job_id,
        series_jobs=[{
            "key": "alpha", "name": "Alpha", "client_job_id": client_job_id,
            "series_name": "Alpha", "timeout_seconds": 60, "paths": paths,
            "hints": {}, "all_paths": paths, "local_results": [], "state": "accepted",
            "post_attempted": True, "accepted": True, "cancel_sent": False,
            "dedup_results": [], "refreshed_paths": [], "error": None,
            "cancelled": False, "provider_notices": [],
        }],
    )
    (state_dir / "episode-prefill.json").write_text(json.dumps(saved), encoding="utf-8")
    app, service = _prefill_app(tmp_path, state_dir=state_dir)
    error_text = "Dedup restarted before the job finished; outcome is unresolved"

    def handle(request, data, calls):
        assert request.method == "GET", "unknown outcome must not be resubmitted"
        return httpx.Response(200, json=_episode_status_payload(
            client_job_id, paths, [], error=error_text,
        ))

    calls = _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        status = client.get(_PREFILL_URL).json()
        assert status["running"] is False and status["phase"] == "error"
        assert status["error"] == error_text
        started = client.post(_PREFILL_URL)
        assert started.status_code == 409
        assert {call[0] for call in calls} == {"GET"}


def test_episode_prefill_marker_afterwork_is_polled_until_confirmed(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module

    app, service = _prefill_app(tmp_path)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    members = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        members.append((path.as_posix(), f"Folge {index}"))
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata", lambda _service, paths, **kwargs: None
    )
    marker = Path(members[0][0]).with_suffix(".scrapefail").as_posix()
    state = {"done": False, "client_job_id": None, "paths": None}

    def handle(request, data, calls):
        if request.method == "POST":
            state["client_job_id"] = data["client_job_id"]
            state["paths"] = data["paths"]
            return httpx.Response(202, json={"client_job_id": data["client_job_id"]})
        afterworks = []
        if not state["done"]:
            afterworks = [{
                "kind": "marker", "path": marker, "status": "pending", "error": "permission denied",
            }]
        else:
            afterworks = [{"kind": "marker", "path": marker, "status": "done"}]
        results = [
            {"path": path, "status": "applied", "reason": None, "afterworks": afterworks if index == 0 else []}
            for index, path in enumerate(state["paths"])
        ]
        return httpx.Response(200, json=_episode_status_payload(
            state["client_job_id"], state["paths"], results,
        ))

    _install_prefill_dedup(monkeypatch, handle)
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        assert client.post(_PREFILL_URL).status_code == 200
        status = _wait_prefill(client)
        assert len(status["pending_afterworks"]) == 1
        pending = status["pending_afterworks"][0]
        assert pending["kind"] == "marker"
        assert pending["path"] == members[0][0]
        assert pending["attempts"] >= 1
        state["done"] = True
        status = client.get(_PREFILL_URL).json()
        assert status["pending_afterworks"] == []
        assert status["applied"] == 4


def test_episode_prefill_waiting_slot_releases_and_cancel_allows_restart(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    import avior_mediamanagement.app as app_module

    app, service = _prefill_app(tmp_path)
    series_dir = tmp_path / "tv" / "SerienHD" / "Alpha"
    series_dir.mkdir(parents=True)
    members = []
    for index in range(1, 5):
        path = series_dir / f"Alpha S01E0{index}.mkv"
        path.write_bytes(b"video")
        members.append((path.as_posix(), f"Folge {index}"))
    base = _prefill_base([("alpha", "Alpha", members)])
    monkeypatch.setattr(service, "series_catalog_base", lambda: base)
    monkeypatch.setattr(
        app_module, "_refresh_nfo_metadata", lambda _service, paths, **kwargs: None
    )

    def handle(request, data, calls):
        if request.method == "POST":
            return httpx.Response(202, json={"client_job_id": data["client_job_id"]})
        payload = calls[0][2]
        results = [
            {"path": path, "status": "applied", "reason": None} for path in payload["paths"]
        ]
        return httpx.Response(
            200, json=_episode_status_payload(payload["client_job_id"], payload["paths"], results)
        )

    calls = _install_prefill_dedup(monkeypatch, handle)
    service.scrape_rescrape_job["running"] = True
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username": "admin", "password": "startpasswort-1"})
        started = client.post(_PREFILL_URL).json()
        assert started["running"] is True and started["phase"] == "planning"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            current = client.get(_PREFILL_URL).json()
            if current["phase"] == "waiting":
                break
            time.sleep(0.01)
        assert current["phase"] == "waiting"
        assert calls == []
        cancelled = client.delete(_PREFILL_URL).json()
        assert cancelled["running"] is False and cancelled["phase"] == "cancelled"
        service.scrape_rescrape_job["running"] = False
        restarted = client.post(_PREFILL_URL)
        assert restarted.status_code == 200
        final = _wait_prefill(client)
        assert final["applied"] == 4 and final["phase"] == "complete"
        assert [call[0] for call in calls].count("POST") == 1
