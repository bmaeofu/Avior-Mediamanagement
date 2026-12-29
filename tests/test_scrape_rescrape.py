from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import httpx

from avior_mediamanagement import scrape_rescrape


@pytest.mark.parametrize("token", [None, "", "  ", "secret"])
def test_selection_authentication_on_submit_and_poll(monkeypatch, token):
    env = {"AVIOR_DEDUP_URL": "http://dedup"}
    if token is not None:
        env["AVIOR_DEDUP_API_TOKEN"] = token
    path = "/media/test.mkv"

    def respond(_transport, request):
        expected = "Bearer secret" if token == "secret" else None
        assert request.headers.get("Authorization") == expected
        if request.method == "POST":
            return httpx.Response(201, json={"job_id": "1"})
        return httpx.Response(200, json={
            "running": False, "total": 1, "done": 1, "ok": 1, "failed": 0,
            "current": None, "error": None, "results": [{"path": path, "ok": True}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    status, = scrape_rescrape.selection_updates(env, "add_rating", [path])
    assert status.ok == 1


def test_unreachable_dedup_never_retries_or_changes_nfo(tmp_path, monkeypatch):
    recording = tmp_path / "Film.mkv"
    nfo = recording.with_suffix(".nfo")
    nfo.write_bytes(b"<movie/>")
    requests = []

    def unavailable(_transport, request):
        requests.append(request.method)
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unavailable)
    env = {"AVIOR_DEDUP_URL": "http://dedup", "AVIOR_DEDUP_API_TOKEN": "secret"}
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        list(scrape_rescrape.selection_updates(env, "rescrape", [recording.as_posix()]))
    assert requests == ["POST"]
    assert nfo.read_bytes() == b"<movie/>"


def test_selection_rejects_results_outside_the_request(monkeypatch):
    def respond(_transport, request):
        if request.method == "POST":
            return httpx.Response(200, json={"job_id": "123"})
        return httpx.Response(200, json={
            "running": False, "total": 1, "done": 1, "ok": 1, "failed": 0,
            "current": None, "error": None,
            "results": [{"ok": True, "path": "/media/other.mkv"}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    env = {"AVIOR_DEDUP_URL": "http://dedup", "AVIOR_DEDUP_API_TOKEN": "secret"}
    with pytest.raises(RuntimeError, match="Ungültige"):
        list(scrape_rescrape.selection_updates(env, "add_rating", ["/media/test.mkv"]))


def test_mark_nfo_ok_writes_lowercase_shared_library_status(tmp_path: Path) -> None:
    recording = tmp_path / "Film.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    nfo.write_text(
        "<movie><title>Film</title><nfostatus>Check nfo file (score=3.5)</nfostatus></movie>",
        encoding="utf-8",
    )

    result = scrape_rescrape.mark_nfo_ok(recording)

    assert result["ok"] is True
    root = ET.parse(nfo).getroot()
    assert root.findtext("nfostatus") == "nfo file ok"
