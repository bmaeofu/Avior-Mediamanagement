from __future__ import annotations

import asyncio
from datetime import datetime
from urllib.parse import parse_qs

import httpx
import pytest

from avior_mediamanagement.domain import Channel, EpgEvent, TimerOptions
from avior_mediamanagement.dvbms import DvbmsClient, DvbmsError


CHANNEL_XML = """<?xml version="1.0" encoding="utf-8"?>
<channels><root name="Astra 19.2 E"><group name="HD">
  <channel nr="0" name="Das Erste HD (AC3,deu)" EPGID="562954315180093" ID="2359890582722193469" />
  <channel nr="1" name="NDR FS HH HD (AC3,deu)" EPGID="562954315573337" ID="2359890608499861593" />
  <channel nr="2" name="NDR FS HH HD (AC3,deu)" EPGID="562954315573337" ID="2359890608499861593" />
</group></root></channels>"""

EPG_XML = """<?xml version="1.0" encoding="utf-8"?>
<epg Ver="1">
  <programme start="20261019053000" stop="20261019090000" channel="562954315180093">
    <eventid>13462</eventid><pdc>643422</pdc><content>16</content>
    <titles><title>ARD-Morgenmagazin</title></titles>
    <events><event>Moderation</event></events>
    <descriptions><description>Past &amp; archived</description></descriptions>
  </programme>
  <programme start="20261021201500" stop="20261021214500" channel="562954315180093">
    <eventid>13560</eventid><pdc>709903</pdc><content>16</content>
    <titles><title>Sommer auf Asphalt</title></titles>
    <events><event>Spielfilm Deutschland 2026</event></events>
    <descriptions><description>Les lives in Hamburg &amp; has a difficult choice.</description></descriptions>
  </programme>
</epg>"""

TIMER_XML = """<?xml version="1.0" encoding="utf-8"?>
<Timers>
  <Timer ID="{GUID-1}" IntID="401" Date="21.10.2026" Start="20:15:00" Dur="90" End="21:45:00" EPGEventID="13560" PDC="709903">
    <Descr>Sommer auf Asphalt - Spielfilm Deutschland 2026</Descr>
    <Title>Sommer auf Asphalt</Title><Subheading>Spielfilm Deutschland 2026</Subheading>
    <Source>Search:*</Source>
    <Channel ID="2359890582722193469|Das Erste HD (AC3,deu)" EPGID="562954315180093" />
    <Recording>0</Recording><ID>401</ID><GUID>{GUID-1}</GUID>
  </Timer>
</Timers>"""


def make_client(response_by_path: dict[str, str]):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = response_by_path[request.url.path]
        return httpx.Response(200, text=body, request=request)

    transport = httpx.MockTransport(handler)
    client = DvbmsClient("http://dvbms:8089", transport=transport)
    return client, seen


def test_get_channels_deduplicates_duplicate_api_rows() -> None:
    client, seen = make_client({"/api/getchannelsxml.html": CHANNEL_XML})

    async def run():
        try:
            channels = await client.get_channels("HD")
        finally:
            await client.close()
        return channels

    channels = asyncio.run(run())

    assert len(channels) == 2
    assert channels[0] == Channel("2359890582722193469", "562954315180093", "Das Erste HD (AC3,deu)")
    assert "group=HD" in str(seen[0].url)


def test_get_epg_requests_full_channel_feed_and_keeps_past_and_future_events() -> None:
    client, seen = make_client({"/api/epg.html": EPG_XML})
    channel = Channel("2359890582722193469", "562954315180093", "Das Erste HD (AC3,deu)")

    async def run():
        try:
            events = await client.get_epg(channel)
        finally:
            await client.close()
        return events

    events = asyncio.run(run())

    params = dict(seen[0].url.params)
    assert params == {"lvl": "2", "channel": "562954315180093"}
    assert len(events) == 2
    assert events[0].start == datetime(2026, 10, 19, 5, 30)
    assert "archived" in events[0].description
    assert events[1] == EpgEvent(
        channel_id="2359890582722193469",
        epg_id="562954315180093",
        event_id="13560",
        pdc="709903",
        start=datetime(2026, 10, 21, 20, 15),
        stop=datetime(2026, 10, 21, 21, 45),
        title="Sommer auf Asphalt",
        subtitle="Spielfilm Deutschland 2026",
        description="Les lives in Hamburg & has a difficult choice.",
        content_code=16,
        technical_tags=(),
        channel_name="Das Erste HD (AC3,deu)",
    )


def test_timer_list_parses_runtime_ids_and_event_identity() -> None:
    client, _ = make_client({"/api/timerlist.html": TIMER_XML})

    async def run():
        try:
            timers = await client.get_timers()
        finally:
            await client.close()
        return timers

    timers = asyncio.run(run())

    assert len(timers) == 1
    assert timers[0].timer_id == "401"
    assert timers[0].guid == "{GUID-1}"
    assert timers[0].channel_id == "2359890582722193469"
    assert timers[0].event_id == "13560"
    assert timers[0].pdc == "709903"
    assert timers[0].source == "Search:*"
    assert timers[0].start == datetime(2026, 10, 21, 20, 15)
    assert timers[0].stop == datetime(2026, 10, 21, 21, 45)


def test_add_timer_posts_expected_epg_link_and_timer_options() -> None:
    client, seen = make_client({"/api/timeradd.html": "<result>ok</result>"})
    event = EpgEvent(
        channel_id="2359890582722193469",
        epg_id="562954315180093",
        event_id="13560",
        pdc="709903",
        start=datetime(2026, 10, 21, 20, 15),
        stop=datetime(2026, 10, 21, 21, 45),
        title="Sommer auf Asphalt",
        subtitle="Spielfilm Deutschland 2026",
        description="",
        content_code=16,
        technical_tags=(),
    )
    options = TimerOptions(2, 2, "Auto", 2, 50, "avior_transcode")

    async def run():
        try:
            return await client.add_timer(event, options)
        finally:
            await client.close()

    asyncio.run(run())
    params = dict(seen[0].url.params)
    assert seen[0].url.path == "/api/timeradd.html"
    assert params["ch"] == event.channel_id
    assert params["dor"] == str((event.start.date() - datetime(1899, 12, 30).date()).days)
    assert params["title"] == event.title
    assert params["pdc"] == event.pdc
    assert params["epgevent"] == event.event_id
    assert params["pre"] == "2" and params["post"] == "2"
    assert params["folder"] == "Auto"
    assert params["after"] == "avior_transcode"


def test_delete_timer_never_requests_recording_file_deletion() -> None:
    client, seen = make_client({"/api/timerdelete.html": "<result>ok</result>"})

    async def run():
        try:
            await client.delete_timer("401")
        finally:
            await client.close()

    asyncio.run(run())

    params = dict(seen[0].url.params)
    assert params == {"id": "401"}


def test_add_timer_accepts_the_empty_body_dvbms_sends_on_success() -> None:
    """DVBMS 3.3.1.0 answers timeradd with HTTP 200 and no body.

    Six such calls created six timers, so an empty response is success. Parsing
    it raised "invalid XML" and made a healthy server look broken; the reconciler
    then aborted after eight consecutive adds.
    """
    client, seen = make_client({"/api/timeradd.html": "", "/api/timerdelete.html": ""})
    event = EpgEvent(
        channel_id="2359890582722193469",
        epg_id="562954315180093",
        event_id="13560",
        pdc="709903",
        start=datetime(2026, 10, 21, 20, 15),
        stop=datetime(2026, 10, 21, 21, 45),
        title="Sommer auf Asphalt",
        subtitle="Spielfilm Deutschland 2026",
        description="",
        content_code=16,
        technical_tags=(),
    )
    options = TimerOptions(2, 2, "Auto", 2, 50, "avior_transcode")

    async def run():
        try:
            await client.add_timer(event, options)
            await client.delete_timer("401")
        finally:
            await client.close()

    asyncio.run(run())
    assert [request.url.path for request in seen] == [
        "/api/timeradd.html",
        "/api/timerdelete.html",
    ]


def test_a_connect_timeout_names_the_host_and_the_budget() -> None:
    """The operator saw "ConnectTimeout('')" and nothing else."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("", request=request)

    client = DvbmsClient(
        "http://192.168.178.103:8089",
        timeout_seconds=20.0,
        transport=httpx.MockTransport(handler),
    )

    async def run():
        try:
            await client.get_timers()
        finally:
            await client.close()

    with pytest.raises(DvbmsError) as caught:
        asyncio.run(run())

    message = str(caught.value)
    assert "http://192.168.178.103:8089" in message
    assert "20.0s" in message
    assert "never reached the server" in message


def test_a_running_timer_is_recognised_by_its_recording_state() -> None:
    """The Media Server marks a running capture with -1, not 1."""
    xml = """<?xml version="1.0" encoding="utf-8"?>
<Timers>
  <Timer Type="1" ID="{GUID-1}" Date="04.12.2026" Start="18:43:00" Dur="49" End="19:32:00"
         EPGEventID="12024" PDC="156845">
    <Title>Big Dope</Title>
    <Channel ID="2359890544173394850|ZDFinfo HD (AC3,deu)" EPGID="577023706618014626" />
    <Recording>-1</Recording>
    <ID>407875</ID>
    <GUID>{GUID-1}</GUID>
    <RealFilename>\\share\\recording\\Big Dope.ts</RealFilename>
    <Recordstat StartTime="04.12.2026 18:45:20" Duration="931">\\share\\recording\\Big Dope.ts</Recordstat>
  </Timer>
  <Timer Type="1" ID="{GUID-2}" Date="05.12.2026" Start="20:15:00" Dur="45" End="21:00:00">
    <Title>Planned</Title>
    <Channel ID="2359890582722193469|Das Erste HD (AC3,deu)" EPGID="562954315180093" />
    <Recording>0</Recording>
    <ID>407876</ID>
    <GUID>{GUID-2}</GUID>
  </Timer>
</Timers>"""
    client, _seen = make_client({"/api/timerlist.html": xml})

    async def run():
        try:
            return await client.get_timers()
        finally:
            await client.close()

    running, planned = asyncio.run(run())

    assert running.recording is True
    assert planned.recording is False
