from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import yaml

from avior_mediamanagement.app import create_app
from avior_mediamanagement.avior import DuplicatePolicy
from avior_mediamanagement.domain import Channel, EpgEvent, TimerRecord
from avior_mediamanagement.library import LibraryIndex
from avior_mediamanagement.media_marks import MediaMarks
from avior_mediamanagement.reconcile import TimerOwnerIndex, _slot_key_for, _timer_for_owner
from avior_mediamanagement.registry import ManagedTimer, timer_signature


class _FakeAviorDb:
    def get_filename_exclusions(self):
        return (), ()

    def get_log_includes(self):
        return ()

    def get_log_excludes(self):
        return ()

    def get_duplicate_policy(self):
        return DuplicatePolicy()

    def close(self):
        return None


class _FakeDvbms:
    def __init__(self) -> None:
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

    async def get_channels(self, *groups: str):
        return [self.channel]

    async def get_epg(self, _channel: Channel):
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
            if timer.timer_id == timer_id
            else timer
            for timer in self.timers
        ]

    async def delete_timer(self, timer_id: str):
        self.timers = [timer for timer in self.timers if timer.timer_id != timer_id]

    async def close(self):
        return None


def _write_config(path: Path) -> None:
    payload = {
        "server": {"base_url": "http://127.0.0.1:8089"},
        "avior_go": {"mongo_url": "mongodb://127.0.0.1:27017", "database": "Avior"},
        "media": {"search_paths": ["/media/tv", "/media/transcoded"]},
        "channels": [{"channel_id": "channel-1", "epg_id": "epg-1", "name": "ZDF HD (AC3,deu)"}],
        "film_rules": [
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
            "schedule_at": None,
        },
        "llm": {"enabled": False},
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _empty_library(roots, **_kwargs) -> LibraryIndex:
    return LibraryIndex((), {}, (), tuple(str(root) for root in roots))


def test_decisions_json_cache_etag_304_and_invalidation(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=_FakeDvbms(),
        avior_db=_FakeAviorDb(),
        library_scanner=_empty_library,
        start_scheduler=False,
        require_auth=False,
    )
    service = app.state.timer_service

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                first = await web.get("/api/decisions")
                etag1 = first.headers.get("etag")
                cached1 = service._decisions_cache

                not_modified = await web.get(
                    "/api/decisions", headers={"If-None-Match": etag1 or ""}
                )
                second = await web.get("/api/decisions")
                cached2 = service._decisions_cache

                # Mutating exclusions invalidates the cache and changes the ETag.
                await web.post("/api/exclusions/name", json={"label": "Alles gelogen"})
                after_exclude = await web.get("/api/decisions")
                etag2 = after_exclude.headers.get("etag")
                stale_check = await web.get(
                    "/api/decisions", headers={"If-None-Match": etag1 or ""}
                )

                # Deleting exclusion invalidates again.
                await web.delete("/api/exclusions/allesgelogen")
                after_unexclude = await web.get("/api/decisions")
                etag3 = after_unexclude.headers.get("etag")

                # Adding include invalidates.
                movie_key = first.json()[0]["movie_key"]
                await web.post(
                    "/api/includes",
                    json={"items": [{"key": movie_key, "label": "Alles gelogen"}]},
                )
                after_include = await web.get("/api/decisions")
                etag4 = after_include.headers.get("etag")

                # Updating config invalidates.
                cfg_yaml = config_path.read_text(encoding="utf-8") + "\n# comment\n"
                rev_before_cfg = service._decisions_revision
                await web.put("/api/config", json={"yaml": cfg_yaml})
                rev_after_cfg = service._decisions_revision

                return (
                    first,
                    not_modified,
                    second,
                    cached1,
                    cached2,
                    after_exclude,
                    after_unexclude,
                    after_include,
                    stale_check,
                    etag1,
                    etag2,
                    etag3,
                    etag4,
                    rev_before_cfg,
                    rev_after_cfg,
                )

    (
        first,
        not_modified,
        second,
        cached1,
        cached2,
        after_exclude,
        after_unexclude,
        after_include,
        stale_check,
        etag1,
        etag2,
        etag3,
        etag4,
        rev_before_cfg,
        rev_after_cfg,
    ) = asyncio.run(run())

    assert first.status_code == 200
    assert etag1 and etag1.startswith('"') and etag1.endswith('"')
    assert cached1 is not None and isinstance(cached1[1], bytes)
    assert cached2 is cached1
    assert not_modified.status_code == 304
    assert not_modified.headers.get("etag") == etag1
    assert not_modified.content == b""
    assert second.status_code == 200
    assert second.json() == first.json()

    assert after_exclude.status_code == 200
    assert after_exclude.json()[0]["excluded"] is True
    assert etag2 != etag1
    assert stale_check.status_code == 200
    assert stale_check.headers.get("etag") == etag2

    assert after_unexclude.json()[0]["excluded"] is False
    assert etag3 == etag1

    assert after_include.json()[0]["included"] is True
    assert etag4 != etag3

    assert rev_after_cfg > rev_before_cfg


def test_timers_json_cache_etag_304_invalidation_and_single_event_lookup(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    dvbms = _FakeDvbms()
    app = create_app(
        config_path,
        tmp_path / "state",
        client=dvbms,
        avior_db=_FakeAviorDb(),
        library_scanner=_empty_library,
        start_scheduler=False,
        require_auth=False,
    )
    service = app.state.timer_service

    original_event_for_timer = service.event_for_timer
    lookup_calls = 0

    def counting_event_for_timer(timer, lookup):
        nonlocal lookup_calls
        lookup_calls += 1
        return original_event_for_timer(timer, lookup)

    service.event_for_timer = counting_event_for_timer  # type: ignore[method-assign]

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/reconcile")
                first = await web.get("/api/timers")
                calls_after_first = lookup_calls
                etag1 = first.headers.get("etag")
                cached1 = service._timers_response_cache

                not_modified = await web.get(
                    "/api/timers", headers={"If-None-Match": etag1 or ""}
                )
                second = await web.get("/api/timers")
                calls_after_second = lookup_calls

                # forget_timers invalidates the timer response cache.
                service.forget_timers()
                dvbms.timers.append(
                    TimerRecord(
                        timer_id="999",
                        guid="{ext-999}",
                        channel_id=dvbms.channel.channel_id,
                        event_id=None,
                        pdc=None,
                        start=dvbms.event.start + timedelta(hours=4),
                        stop=dvbms.event.stop + timedelta(hours=4),
                        title="Externer Film",
                        source=None,
                        recording=False,
                    )
                )
                after_forget = await web.get(
                    "/api/timers", headers={"If-None-Match": etag1 or ""}
                )
                etag2 = after_forget.headers.get("etag")

                # Include mutation invalidates timers response cache.
                rev_before_include = service._timers_revision
                await web.post(
                    "/api/includes",
                    json={"items": [{"key": "allesgelogen", "label": "Alles gelogen"}]},
                )
                rev_after_include = service._timers_revision

                # Library rescan invalidates timers response cache.
                rev_before_rescan = service._timers_revision
                await web.post("/api/library/rescan", json={"roots": []})
                rev_after_rescan = service._timers_revision

                return (
                    first,
                    not_modified,
                    second,
                    cached1,
                    calls_after_first,
                    calls_after_second,
                    after_forget,
                    etag1,
                    etag2,
                    rev_before_include,
                    rev_after_include,
                    rev_before_rescan,
                    rev_after_rescan,
                )

    (
        first,
        not_modified,
        second,
        cached1,
        calls_after_first,
        calls_after_second,
        after_forget,
        etag1,
        etag2,
        rev_before_include,
        rev_after_include,
        rev_before_rescan,
        rev_after_rescan,
    ) = asyncio.run(run())

    assert first.status_code == 200
    assert len(first.json()["managed"]) == 1
    assert calls_after_first == 1  # Computed once per timer, not twice.
    assert calls_after_second == 1  # Served from response cache.
    assert cached1 is not None and isinstance(cached1[2], bytes)
    assert etag1 and etag1.startswith('"')
    assert not_modified.status_code == 304
    assert not_modified.headers.get("etag") == etag1
    assert second.status_code == 200
    assert second.json() == first.json()

    assert after_forget.status_code == 200
    assert len(after_forget.json()["external"]) == 1
    assert etag2 != etag1
    assert rev_after_include > rev_before_include
    assert rev_after_rescan > rev_before_rescan


def test_timer_owner_index_matches_linear_lookup_parity() -> None:
    base = datetime(2026, 6, 1, 20, 15)
    t_guid = TimerRecord("1", "guid-unique", "ch1", "ev1", "pdc1", base, base + timedelta(hours=1), "A", None, False)
    t_dup_guid_1 = TimerRecord("2", "guid-dup", "ch1", "ev2", "pdc2", base, base + timedelta(hours=1), "B1", None, False)
    t_dup_guid_2 = TimerRecord("3", "guid-dup", "ch1", "ev3", "pdc3", base, base + timedelta(hours=1), "B2", None, False)
    t_slot = TimerRecord("4", "guid-4", "ch1", "ev-slot", "pdc-slot", base, base + timedelta(hours=1), "Slot", None, False)
    t_alias_1 = TimerRecord("5", "guid-5", "ch1", "ev-a1", "pdc-a1", base, base + timedelta(hours=1), "Alias1", None, False)
    t_alias_2 = TimerRecord("6", "guid-6", "ch1", "ev-a2", "pdc-a2", base, base + timedelta(hours=1), "Alias2", None, False)
    t_sig = TimerRecord("7", "guid-7", "ch2", "ev-sig", "pdc-sig", base + timedelta(hours=2), base + timedelta(hours=3), "SigOnly", None, False)
    t_dup_sig_1 = TimerRecord("8", "guid-8", "ch3", "ev-ds1", "pdc-ds1", base, base + timedelta(hours=1), "DupSig", None, False)
    t_dup_sig_2 = TimerRecord("9", "guid-9", "ch3", "ev-ds2", "pdc-ds2", base, base + timedelta(hours=1), "DupSig", None, False)

    timers = [
        t_guid,
        t_dup_guid_1,
        t_dup_guid_2,
        t_slot,
        t_alias_1,
        t_alias_2,
        t_sig,
        t_dup_sig_1,
        t_dup_sig_2,
    ]
    index = TimerOwnerIndex(timers)

    owners = [
        # 1. Unique GUID wins
        ManagedTimer("ek-none", "m", "no-sig", "guid-unique", "999", (), "active"),
        # 2. Ambiguous GUID falls through to unique timer_id
        ManagedTimer("ek-none", "m", "no-sig", "guid-dup", "2", (), "active"),
        # 3. Unique event_key (slot key) wins when guid/id miss
        ManagedTimer(_slot_key_for(t_slot), "m", "no-sig", "missing", "missing", (), "active"),
        # 4. Unique alias match (with duplicate alias strings in tuple)
        ManagedTimer(
            "ek-miss",
            "m",
            "no-sig",
            None,
            None,
            (_slot_key_for(t_alias_1), _slot_key_for(t_alias_1)),
            "active",
        ),
        # 5. Ambiguous aliases across two distinct timers fall through to signature
        ManagedTimer(
            "ek-miss",
            "m",
            timer_signature(t_sig),
            None,
            None,
            (_slot_key_for(t_alias_1), _slot_key_for(t_alias_2)),
            "active",
        ),
        # 6. Unique signature match
        ManagedTimer("ek-miss", "m", timer_signature(t_sig), None, None, (), "active"),
        # 7. Ambiguous signature returns None
        ManagedTimer("ek-miss", "m", timer_signature(t_dup_sig_1), None, None, (), "active"),
        # 8. No match at all
        ManagedTimer("ek-miss", "m", "missing-sig", "no-guid", "no-id", ("no-alias",), "active"),
    ]

    for owner in owners:
        assert index.find(owner) == _timer_for_owner(owner, timers)


def test_media_marks_resolve_many_parity_and_single_query(tmp_path: Path) -> None:
    marks = MediaMarks(tmp_path / "media-marks.sqlite")
    try:
        marks.set(
            "alice",
            "tmdb:100",
            ["tmdb:100", "name:filmone"],
            watched=True,
        )
        marks.set(
            "alice",
            "name:filmtwo",
            ["name:filmtwo"],
            wanted=True,
        )
        marks.set(
            "bob",
            "tmdb:999",
            ["tmdb:999", "name:filmone"],
            watched=True,
        )

        cases = [
            ["tmdb:100", "name:filmone"],
            ["name:filmone"],
            ["tmdb:200", "name:filmtwo"],
            ["tmdb:300", "name:unbound"],
            ["name:unboundonly"],
            [],
        ]
        expected_alice = [marks.resolve("alice", c) for c in cases]
        expected_bob = [marks.resolve("bob", c) for c in cases]

        queries: list[str] = []
        marks._db.set_trace_callback(queries.append)
        try:
            actual_alice = marks.resolve_many("alice", cases)
            alice_query_count = len(queries)
            actual_bob = marks.resolve_many("bob", cases)
        finally:
            marks._db.set_trace_callback(None)

        assert actual_alice == expected_alice
        assert actual_bob == expected_bob
        assert actual_alice[1] == "tmdb:100"
        assert actual_bob[1] == "tmdb:999"
        assert alice_query_count == 1
        assert marks.resolve_many("alice", []) == []
    finally:
        marks.close()


def test_library_quality_sort_calls_with_quality_once(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (media / "Alpha (2022).mkv").write_bytes(b"a")
    (media / "Beta (2023).mkv").write_bytes(b"b")
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)

    app = create_app(
        config_path,
        tmp_path / "state",
        client=_FakeDvbms(),
        start_scheduler=False,
        require_auth=False,
    )
    service = app.state.timer_service
    original_with_quality = service.with_quality
    calls = 0

    def counting_with_quality(result, marks_user=None, *, read_metadata: bool = True):
        nonlocal calls
        calls += 1
        return original_with_quality(result, marks_user, read_metadata=read_metadata)

    service.with_quality = counting_with_quality  # type: ignore[method-assign]

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as web:
                await web.post("/api/library/rescan", json={"roots": [str(media)]})
                return await web.get("/api/library", params={"sort": "length-desc"})

    response = asyncio.run(run())
    assert response.status_code == 200
    assert calls == 1
