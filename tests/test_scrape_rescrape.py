from __future__ import annotations

import json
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


@pytest.mark.parametrize("code", [409, 410, 422, 302, 500])
def test_manual_scrape_provider_errors_are_safe(monkeypatch, code):
    requests = []

    def respond(_transport, request):
        requests.append(request)
        return httpx.Response(code, headers={"location": "http://internal/secret"},
                              json={"detail": "http://internal/secret"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    env = {"AVIOR_DEDUP_URL": "http://dedup", "AVIOR_DEDUP_API_TOKEN": "secret"}
    data = {"op": "search", "path": "/media/test.mkv"}
    with pytest.raises(scrape_rescrape.SelectionError) as error:
        scrape_rescrape.candidate_request(env, "POST", payload=data)
    assert error.value.status_code == (code if code in {409, 410, 422} else 502)
    assert "secret" not in str(error.value)
    request, = requests
    assert request.headers["Authorization"] == "Bearer secret"
    assert request.extensions["timeout"]["read"] == 15
    assert json.loads(request.content) == data


def test_manual_scrape_invalid_session_never_becomes_a_request_url(monkeypatch):
    def respond(_transport, request):
        return httpx.Response(202, json={"session": "../jobs/42"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    with pytest.raises(scrape_rescrape.SelectionError, match="Ungültige"):
        scrape_rescrape.candidate_request(
            {"AVIOR_DEDUP_URL": "http://dedup"}, "POST",
            payload={"op": "search", "path": "/media/test.mkv"},
        )


def test_manual_scrape_poll_after_disconnect_does_not_repeat_write(monkeypatch):
    methods = []
    path = "/media/test.mkv"

    def respond(_transport, request):
        methods.append(request.method)
        if request.method == "POST":
            assert json.loads(request.content) == {
                "action": "manual", "paths": [path], "session": "abc", "candidate_id": "movie:42",
            }
            return httpx.Response(201, json={"job_id": "12"})
        if len(methods) == 2:
            raise httpx.ReadTimeout("internal")
        assert request.url.path == "/api/selection/jobs/12"
        return httpx.Response(200, json={
            "running": False, "total": 1, "done": 1, "ok": 1, "failed": 0,
            "current": None, "error": None, "results": [{"path": path, "ok": True}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    monkeypatch.setattr(scrape_rescrape.time, "sleep", lambda _: None)
    env = {"AVIOR_DEDUP_URL": "http://dedup"}
    job_id = scrape_rescrape.submit_manual(env, path, "abc", "movie:42")
    status, = scrape_rescrape.selection_updates(env, "manual", [path], job_id=job_id)
    assert status.ok == 1
    assert methods == ["POST", "GET", "GET"]


def test_manual_scrape_rejects_mismatched_job_id(monkeypatch):
    def respond(_transport, request):
        return httpx.Response(200, json={
            "job_id": "previous", "running": False, "total": 1, "done": 1, "ok": 1,
            "failed": 0, "current": None, "error": None,
            "results": [{"path": "/media/test.mkv", "ok": True}],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    with pytest.raises(scrape_rescrape.SelectionError, match="Ungültige"):
        list(scrape_rescrape.selection_updates(
            {"AVIOR_DEDUP_URL": "http://dedup"}, "manual", ["/media/test.mkv"], job_id="current"
        ))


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
