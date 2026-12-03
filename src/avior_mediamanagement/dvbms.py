from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx

from .domain import Channel, EpgEvent, TimerOptions, TimerRecord


class DvbmsError(RuntimeError):
    """A Media Server request or response could not be used safely."""


class DvbmsClient:
    def __init__(
        self,
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        *,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        auth = httpx.BasicAuth(username, password) if username and password else None
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=auth,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _get_xml(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        empty_on_success: bool = False,
    ) -> ET.Element:
        """Read one DVBMS endpoint.

        The write endpoints answer HTTP 200 with an empty body when they accept
        the change - verified against 3.3.1.0: six timeradd calls returned no
        body and all six timers appeared in the list. Parsing that body made
        every successful write look like "invalid XML", which also tripped the
        abort-after-eight-failures guard on a healthy server.
        """
        try:
            response = await self._client.get(path, params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise DvbmsError(self._failure(path, exc)) from exc
        if empty_on_success and not response.content.strip():
            # Nothing to parse; the caller verifies the change against the list.
            return ET.Element("empty")
        try:
            return ET.fromstring(response.content)
        except ET.ParseError as exc:
            raise DvbmsError(f"DVBMS returned invalid XML for {path}: {exc!r}") from exc

    def _failure(self, path: str, exc: httpx.HTTPError) -> str:
        """Name what failed, where, and after how long.

        httpx timeout exceptions stringify to an empty string, so
        `ConnectTimeout('')` was all an operator saw - no host, no port, no
        duration. The message now says which of the two failures happened: the
        connection was never established (network, wrong host, server down) or it
        was established and the server stayed silent (server busy, huge answer).
        """
        base = str(self._client.base_url).rstrip("/")
        connect = self._client.timeout.connect
        read = self._client.timeout.read
        kind = type(exc).__name__
        if isinstance(exc, httpx.ConnectTimeout):
            return (
                f"DVBMS request failed for {path}: no connection to {base} within "
                f"{connect}s. The request never reached the server - check the host, "
                f"the port and that this container can reach it."
            )
        if isinstance(exc, httpx.ConnectError):
            return (
                f"DVBMS request failed for {path}: {base} refused or dropped the "
                f"connection ({exc or kind})."
            )
        if isinstance(exc, httpx.ReadTimeout):
            return (
                f"DVBMS request failed for {path}: {base} accepted the connection but "
                f"sent nothing within {read}s."
            )
        return f"DVBMS request failed for {path} at {base}: {kind}: {exc!r}"

    async def get_channels(self, *groups: str) -> list[Channel]:
        """The channels of the named groups, or of every group when none is given.

        The Media Server keeps SD and HD in separate groups: the AC3 group contains
        the SD feeds of the private stations. Reading only "HD" made a whitelist
        entry for such a channel unmatchable: the cycle reported it as unavailable
        and skipped it.
        """
        by_id: dict[str, Channel] = {}
        for group in groups or (None,):
            for channel in await self._get_group(group):
                by_id.setdefault(channel.channel_id, channel)
        return list(by_id.values())

    async def _get_group(self, group: str | None) -> list[Channel]:
        params = {"group": group} if group else None
        root = await self._get_xml("/api/getchannelsxml.html", params)
        channels: list[Channel] = []
        seen_ids: set[str] = set()
        for node in root.findall(".//group/channel"):
            channel_id = node.get("ID", "").strip()
            epg_id = node.get("EPGID", "").strip()
            name = node.get("name", "").strip()
            if not channel_id or not epg_id or not name or channel_id in seen_ids:
                continue
            seen_ids.add(channel_id)
            channels.append(Channel(channel_id=channel_id, epg_id=epg_id, name=name))
        return channels

    async def get_epg(self, channel: Channel) -> list[EpgEvent]:
        root = await self._get_xml(
            "/api/epg.html", {"lvl": "2", "channel": channel.epg_id}
        )
        events: list[EpgEvent] = []
        for node in root.findall("programme"):
            start = self._parse_epg_datetime(node.get("start"))
            stop = self._parse_epg_datetime(node.get("stop"))
            if start is None or stop is None:
                continue
            event_id = self._text(node.find("eventid")) or None
            pdc = self._text(node.find("pdc")) or None
            content_raw = self._text(node.find("content"))
            try:
                content_code = int(content_raw) if content_raw else None
            except ValueError:
                content_code = None
            title = self._join_text(node.findall("./titles/title"))
            if not title:
                continue
            subtitle = self._join_text(node.findall("./events/event"))
            description = self._join_text(node.findall("./descriptions/description"))
            tags = tuple(dict.fromkeys(re.findall(r"\[[^\]]+\]", description)))
            event_channel = node.get("channel", "").strip() or channel.epg_id
            events.append(
                EpgEvent(
                    channel_id=channel.channel_id,
                    epg_id=event_channel,
                    event_id=event_id,
                    pdc=pdc,
                    start=start,
                    stop=stop,
                    title=title,
                    subtitle=subtitle,
                    description=description,
                    content_code=content_code,
                    technical_tags=tags,
                    channel_name=channel.name,
                )
            )
        return events

    async def get_timers(self) -> list[TimerRecord]:
        root = await self._get_xml("/api/timerlist.html", {"utf8": "2"})
        timers: list[TimerRecord] = []
        for node in root.findall("Timer"):
            timer_id = self._text(node.find("ID")) or node.get("IntID", "")
            if not timer_id:
                continue
            channel_node = node.find("Channel")
            raw_channel = channel_node.get("ID", "") if channel_node is not None else ""
            channel_id = raw_channel.split("|", 1)[0]
            date_text = node.get("Date", "")
            start_text = node.get("Start", "")
            if not channel_id or not date_text or not start_text:
                continue
            start = self._parse_timer_datetime(date_text, start_text)
            if start is None:
                continue
            duration = self._parse_int(node.get("Dur"))
            if duration is not None:
                stop = start + timedelta(minutes=duration)
            else:
                end_text = node.get("End", "")
                stop = self._parse_timer_datetime(date_text, end_text)
                if stop is None:
                    continue
                if stop <= start:
                    stop += timedelta(days=1)
            event_id = node.get("EPGEventID") or None
            pdc = node.get("PDC") or None
            guid = self._text(node.find("GUID")) or node.get("ID")
            timers.append(
                TimerRecord(
                    timer_id=timer_id,
                    guid=guid,
                    channel_id=channel_id,
                    event_id=event_id,
                    pdc=pdc,
                    start=start,
                    stop=stop,
                    title=self._text(node.find("Title")) or self._text(node.find("Descr")),
                    source=self._text(node.find("Source")) or None,
                    recording=self._text(node.find("Recording")) == "1",
                )
            )
        return timers

    async def add_timer(self, event: EpgEvent, options: TimerOptions) -> None:
        await self._get_xml(
            "/api/timeradd.html", self._timer_params(event, options), empty_on_success=True
        )

    async def edit_timer(
        self, timer_id: str, event: EpgEvent, options: TimerOptions
    ) -> None:
        params = self._timer_params(event, options)
        params["id"] = timer_id
        await self._get_xml("/api/timeredit.html", params, empty_on_success=True)

    async def delete_timer(self, timer_id: str) -> None:
        await self._get_xml("/api/timerdelete.html", {"id": timer_id}, empty_on_success=True)

    @staticmethod
    def _timer_params(event: EpgEvent, options: TimerOptions) -> dict[str, str]:
        epoch = date(1899, 12, 30)
        # A broadcast that is already on air is recorded from the moment the
        # plan ran; a pre-roll would push the start into the past.
        start_at = event.record_from or event.start
        pre_minutes = 0 if event.record_from else options.pre_minutes
        start_minutes = start_at.hour * 60 + start_at.minute
        stop_minutes = event.stop.hour * 60 + event.stop.minute
        params = {
            "ch": event.channel_id,
            "dor": str((start_at.date() - epoch).days),
            "enable": "1",
            "start": str(start_minutes),
            "stop": str(stop_minutes),
            "pre": str(pre_minutes),
            "post": str(options.post_minutes),
            "title": event.title,
            "encoding": "255",
            "action": "0",
            "endact": "0",
            "prio": str(options.priority),
            "format": str(options.recording_format),
            "folder": options.folder,
            # DVBMS records the track DVBViewer defined as the first one unless
            # this is set; the operator asks for all tracks per rule.
            "audio": "1" if options.all_audio_tracks else "0",
        }
        if options.after_process:
            params["after"] = options.after_process
        if event.pdc:
            params["pdc"] = event.pdc
            if options.epg_timing:
                # Follow the broadcast: correct the times from the EPG and start
                # and stop by its running status.
                params["monitorpdc"] = "1"
                params["monforrec"] = "1"
        if event.event_id:
            params["epgevent"] = event.event_id
        return params

    @staticmethod
    def _text(node: ET.Element | None) -> str:
        return "" if node is None or node.text is None else node.text.strip()

    @classmethod
    def _join_text(cls, nodes: list[ET.Element]) -> str:
        return " ".join(text for node in nodes if (text := cls._text(node)))

    @staticmethod
    def _parse_epg_datetime(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y%m%d%H%M%S")
        except ValueError:
            return None

    @staticmethod
    def _parse_timer_datetime(date_value: str, time_value: str) -> datetime | None:
        try:
            timer_date = datetime.strptime(date_value, "%d.%m.%Y").date()
            timer_time = datetime.strptime(time_value, "%H:%M:%S").time()
            return datetime.combine(timer_date, timer_time)
        except ValueError:
            return None

    @staticmethod
    def _parse_int(value: str | None) -> int | None:
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None
