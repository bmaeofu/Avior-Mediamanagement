from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

pytestmark = pytest.mark.slow
from fastapi import FastAPI, Request
from fastapi.responses import Response

from avior_mediamanagement.app import TimerApplication
from avior_mediamanagement.dvbms import DvbmsClient
from avior_mediamanagement.library import scan_library
from avior_mediamanagement.log_metadata import LogFacts


class FakeDvbmsServer:
    def __init__(self, events: list[dict[str, str]], timers: list[dict[str, object]]) -> None:
        self.events = events
        self.timers = timers
        self.add_calls = 0
        self.edit_calls = 0
        self.delete_calls = 0
        self.app = FastAPI()
        self.app.add_api_route("/api/getchannelsxml.html", self.channels, methods=["GET"])
        self.app.add_api_route("/api/epg.html", self.epg, methods=["GET"])
        self.app.add_api_route("/api/timerlist.html", self.timer_list, methods=["GET"])
        self.app.add_api_route("/api/timeradd.html", self.add_timer, methods=["GET"])
        self.app.add_api_route("/api/timeredit.html", self.edit_timer, methods=["GET"])
        self.app.add_api_route("/api/timerdelete.html", self.delete_timer, methods=["GET"])

    async def channels(self) -> Response:
        root = ET.Element("channels")
        group = ET.SubElement(root, "group")
        ET.SubElement(group, "channel", {"ID": "1", "EPGID": "101", "name": "ZDF HD (AC3,deu)"})
        return _xml_response(root)

    async def epg(self) -> Response:
        root = ET.Element("epg")
        for event in self.events:
            node = ET.SubElement(root, "programme", {
                "channel": "101",
                "start": event["start"],
                "stop": event["stop"],
            })
            ET.SubElement(node, "eventid").text = event["event_id"]
            ET.SubElement(node, "pdc").text = event["pdc"]
            ET.SubElement(ET.SubElement(node, "titles"), "title").text = "Alles gelogen"
            ET.SubElement(ET.SubElement(node, "events"), "event").text = "Spielfilm Deutschland 2024"
            ET.SubElement(ET.SubElement(node, "descriptions"), "description").text = "Familienkomödie"
            ET.SubElement(node, "content").text = "16"
        return _xml_response(root)

    async def timer_list(self) -> Response:
        root = ET.Element("Timers")
        for timer in self.timers:
            start = timer["start"]
            stop = timer["stop"]
            assert isinstance(start, datetime) and isinstance(stop, datetime)
            node = ET.SubElement(root, "Timer", {
                "IntID": str(timer["timer_id"]),
                "Date": start.strftime("%d.%m.%Y"),
                "Start": start.strftime("%H:%M:%S"),
                "Dur": str(int((stop - start).total_seconds() // 60)),
                "EPGEventID": str(timer["event_id"]),
                "PDC": str(timer["pdc"]),
            })
            ET.SubElement(node, "ID").text = str(timer["timer_id"])
            ET.SubElement(node, "GUID").text = str(timer["guid"])
            ET.SubElement(node, "Channel", {"ID": "1|ZDF HD"})
            ET.SubElement(node, "Title").text = str(timer["title"])
            ET.SubElement(node, "Source").text = str(timer["source"])
            ET.SubElement(node, "Recording").text = "1" if timer["recording"] else "0"
        return _xml_response(root)

    async def add_timer(self, request: Request) -> Response:
        self.add_calls += 1
        self.timers.append(_timer_from_query(request, f"app-{self.add_calls}", f"{{managed-{self.add_calls}}}", "Application"))
        return _xml_response(ET.Element("ok"))

    async def edit_timer(self, request: Request) -> Response:
        self.edit_calls += 1
        timer_id = request.query_params["id"]
        for index, timer in enumerate(self.timers):
            if timer["timer_id"] == timer_id:
                self.timers[index] = _timer_from_query(request, timer_id, str(timer["guid"]), "Application")
                break
        return _xml_response(ET.Element("ok"))

    async def delete_timer(self, request: Request) -> Response:
        self.delete_calls += 1
        timer_id = request.query_params["id"]
        self.timers[:] = [timer for timer in self.timers if timer["timer_id"] != timer_id]
        return _xml_response(ET.Element("ok"))


def _xml_response(root: ET.Element) -> Response:
    return Response(ET.tostring(root, encoding="utf-8"), media_type="application/xml")


def _timer_from_query(request: Request, timer_id: str, guid: str, source: str) -> dict[str, object]:
    params = request.query_params
    service_date = date(1899, 12, 30) + timedelta(days=int(params["dor"]))
    start_minutes = int(params["start"])
    stop_minutes = int(params["stop"])
    start = datetime.combine(service_date, time(start_minutes // 60, start_minutes % 60))
    stop = datetime.combine(service_date, time(stop_minutes // 60, stop_minutes % 60))
    if stop <= start:
        stop += timedelta(days=1)
    return {
        "timer_id": timer_id,
        "guid": guid,
        "event_id": params.get("epgevent", ""),
        "pdc": params.get("pdc", ""),
        "start": start,
        "stop": stop,
        "title": params["title"],
        "source": source,
        "recording": False,
    }


def _epg_event(start: datetime, event_id: str, pdc: str) -> dict[str, str]:
    stop = start + timedelta(minutes=90)
    return {
        "start": start.strftime("%Y%m%d%H%M%S"),
        "stop": stop.strftime("%Y%m%d%H%M%S"),
        "event_id": event_id,
        "pdc": pdc,
    }


class FakeAviorDb:
    def __init__(self, log_includes=(), log_excludes=()):
        self.log_includes = tuple(log_includes)
        self.log_excludes = tuple(log_excludes)

    def get_filename_exclusions(self):
        return (), ()

    def get_log_includes(self):
        return self.log_includes

    def get_log_excludes(self):
        return self.log_excludes

    def get_duplicate_policy(self):
        from avior_mediamanagement.avior import DuplicatePolicy

        return getattr(self, "duplicate_policy", None) or DuplicatePolicy()

    def close(self) -> None:
        pass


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


def _write_config(path: Path) -> None:
    payload = {
        "server": {"base_url": "http://fake-dvbms"},
        "avior_go": {
            "mongo_url": "mongodb://fake-mongo:27017",
            "database": "Avior",
        },
        "media": {"search_paths": ["/media/tv"]},
        "channels": [{"channel_id": "1", "epg_id": "101", "name": "ZDF HD (AC3,deu)"}],
        "film_rules": [{
            "id": "feature-films",
            "decision": "include",
            "mode": "any",
            "conditions": [{"field": "subtitle", "operator": "contains", "value": "Spielfilm"}],
        }],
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
            "timezone": "Europe/Berlin",
        },
        "llm": {"enabled": False},
    }
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")


def test_existing_recording_name_suppresses_timer_and_leaves_manual_timer_alone(tmp_path: Path) -> None:
    now = datetime.now().replace(tzinfo=None)
    first_day = now.date() + timedelta(days=2)
    first_start = datetime.combine(first_day, time(20, 15))
    second_start = first_start + timedelta(days=1)
    third_start = first_start + timedelta(days=2)
    events = [
        _epg_event(first_start, "manual-event", "manual-pdc"),
        _epg_event(second_start, "app-event", "app-pdc"),
        _epg_event(third_start, "later-event", "later-pdc"),
    ]
    manual = {
        "timer_id": "manual-1",
        "guid": "{manual-guid}",
        "event_id": "manual-event",
        "pdc": "manual-pdc",
        "start": first_start,
        "stop": first_start + timedelta(minutes=90),
        "title": "Alles gelogen",
        "source": "Manual",
        "recording": False,
    }
    fake = FakeDvbmsServer(events, [manual.copy()])
    media_root = tmp_path / "media" / "tv"
    media_root.mkdir(parents=True)
    movie = media_root / "Alles gelogen.mkv"
    movie.write_bytes(b"test-media")
    fixture = (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8")
    movie.with_suffix(".log").write_text(fixture + "\nErrors: 1\n", encoding="utf-8")
    movie.with_suffix(".txt").write_text(
        "[0]\nDuration=01:30:00\nTitle=Alles gelogen\nInfo=Spielfilm Deutschland 2024\n",
        encoding="utf-8",
    )

    def scan_temp_media(_roots, **_kwargs):
        return scan_library([media_root])

    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    client = DvbmsClient("http://fake-dvbms", transport=httpx.ASGITransport(app=fake.app))
    service = TimerApplication(
        config_path,
        tmp_path / "state",
        client=client,
        avior_db=FakeAviorDb(),
        library_scanner=scan_temp_media,
        log_reader=lambda movie: GOOD_LOG,
        environment={},
    )

    async def reconcile_twice():
        first = await service.reconcile_once()
        after_first = [dict(timer) for timer in fake.timers]
        fake.events[1] = _epg_event(second_start + timedelta(minutes=45), "app-event-new", "app-pdc-new")
        second = await service.reconcile_once()
        await service.close()
        return first, after_first, second

    first_report, first_timers, second_report = asyncio.run(reconcile_twice())

    assert first_report["status"] == "ok"
    # The library index is name-only: an existing recording suppresses the timer
    # regardless of what its log says about recording errors.
    assert first_report["timers_added"] == 0
    assert len(first_timers) == 1
    assert first_report["epg_events_seen"] == 3
    # A changed EPG identity does not create a new timer for a name that the
    # library already holds, and the manual timer is never touched.
    assert second_report["status"] == "ok"
    assert second_report["timers_added"] == 0
    assert second_report["timers_edited"] == 0
    assert fake.add_calls == 0
    assert fake.edit_calls == 0
    assert fake.delete_calls == 0
    assert next(timer for timer in fake.timers if timer["source"] == "Manual") == manual
    # Nothing was written, so the journal stays empty.
    assert service.registry.load_recent_operations() == []


def test_a_missing_channel_is_reported_and_the_rest_still_runs(tmp_path: Path) -> None:
    """One re-scanned channel must not stop the whole cycle.

    DVBMS hands out a new channel ID when a transponder is re-read, and the
    configured list then points at an ID that no longer exists. Aborting on
    that turned a single stale entry into a total outage.
    """
    media_root = tmp_path / "media" / "tv"
    media_root.mkdir(parents=True)

    def scan_temp_media(_roots, **_kwargs):
        return scan_library([media_root])

    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    payload["channels"].append(
        {"channel_id": "999", "epg_id": "999", "name": "MDR Sachsen HD (AC3,deu)"}
    )
    config_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")

    # One event so the cycle has an EPG snapshot; the channel question is
    # independent of what the event contains.
    now = datetime.now().replace(tzinfo=None)
    start = datetime.combine(now.date() + timedelta(days=1), time(20, 15))
    fake = FakeDvbmsServer([_epg_event(start, "ev-1", "pdc-1")], [])
    client = DvbmsClient("http://fake-dvbms", transport=httpx.ASGITransport(app=fake.app))
    service = TimerApplication(
        config_path,
        tmp_path / "state",
        client=client,
        avior_db=FakeAviorDb(),
        library_scanner=scan_temp_media,
        log_reader=lambda movie: GOOD_LOG,
        environment={},
    )

    status = asyncio.run(service.reconcile_once())
    asyncio.run(service.close())

    assert status["status"] == "ok", status["last_error_detail"] or status["last_error"]
    assert status["unavailable_channels"] == ["MDR Sachsen HD (AC3,deu) (999)"]
