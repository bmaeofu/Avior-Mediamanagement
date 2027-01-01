from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import httpx

from avior_mediamanagement import scrape_rescrape
from avior_mediamanagement.nfo_lock import NfoLockError, recording_lock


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


def test_episode_prefill_timeout_config_bounds(tmp_path: Path) -> None:
    import yaml

    from avior_mediamanagement.config import ConfigError, load_config

    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    data = yaml.safe_load(example.read_text(encoding="utf-8"))
    assert data["series"]["episode_prefill_timeout_seconds"] == 60


    def load(value):
        data["series"]["episode_prefill_timeout_seconds"] = value
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return load_config(path)

    assert load(15).series.episode_prefill_timeout_seconds == 15
    assert load(600).series.episode_prefill_timeout_seconds == 600
    for invalid in (14, 601):
        with pytest.raises(ConfigError):
            load(invalid)
    data["series"].pop("episode_prefill_timeout_seconds")
    data["series"]["unknown_setting"] = 1
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)
    data["series"].pop("unknown_setting")
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert load_config(path).series.episode_prefill_timeout_seconds == 60


def test_recording_lock_key_regular_file_and_fail_closed(tmp_path: Path, monkeypatch) -> None:
    import hashlib
    import os

    lock_dir = tmp_path / "locks"
    monkeypatch.setenv("AVIOR_NFO_LOCK_DIR", str(lock_dir))
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"video")
    canonical = video.resolve()
    expected = lock_dir / f"{hashlib.sha256(str(canonical).encode()).hexdigest()}.lock"
    with recording_lock(video):
        assert expected.is_file()
        info = os.stat(expected)
    assert expected.is_file()
    assert os.stat(expected).st_ino == info.st_ino

    # A symlink or plain file as the lock directory must fail closed.
    bad = tmp_path / "not-a-dir"
    bad.write_text("x", encoding="utf-8")
    monkeypatch.setenv("AVIOR_NFO_LOCK_DIR", str(bad))
    with pytest.raises(NfoLockError):
        with recording_lock(video):
            pass
    nfo = video.with_suffix(".nfo")
    nfo.write_text("<movie><nfostatus>Check nfo file</nfostatus></movie>", encoding="utf-8")
    before = nfo.read_bytes()
    result = scrape_rescrape.mark_nfo_ok(video)
    assert result["ok"] is False and result["error"]
    assert nfo.read_bytes() == before


def test_episode_prefill_client_payload_and_skipped_validation(monkeypatch) -> None:
    env = {"AVIOR_DEDUP_URL": "http://dedup", "AVIOR_DEDUP_API_TOKEN": "secret"}
    path = "/media/tv/SerienHD/Alpha/S01E01.mkv"
    payload = {
        "client_job_id": "11111111-1111-1111-1111-111111111111",
        "series_name": "Alpha",
        "timeout_seconds": 60,
        "paths": [path],
        "hints": {path: {"season": 1, "episode": 1}},
    }
    seen = []

    def respond(_transport, request):
        seen.append(request)
        assert request.headers["Authorization"] == "Bearer secret"
        if request.method == "POST":
            assert request.url.path == "/api/selection/episode-prefill/jobs"
            assert json.loads(request.content) == payload
            return httpx.Response(202, json={"client_job_id": payload["client_job_id"]})
        if request.method == "DELETE":
            assert request.url.path.endswith("/" + payload["client_job_id"])
            return httpx.Response(202, json={"client_job_id": payload["client_job_id"]})
        assert request.url.path == f"/api/selection/episode-prefill/jobs/{payload['client_job_id']}"
        return httpx.Response(200, json={
            "client_job_id": payload["client_job_id"], "running": False, "cancelled": False,
            "total": 1, "done": 1, "ok": 0, "skipped": 1, "failed": 0,
            "current": None, "error": None,
            "results": [{
                "path": path, "status": "skipped", "reason": "season_unknown",
                "ok": False, "afterworks": [],
                "extra": "ignored",
            }],
            "pending_afterworks": [],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    scrape_rescrape.submit_episode_prefill(env, payload)
    status = scrape_rescrape.episode_prefill_status(env, payload["client_job_id"], [path])
    assert status["skipped"] == 1 and status["results"][0]["reason"] == "season_unknown"
    scrape_rescrape.cancel_episode_prefill(env, payload["client_job_id"])
    assert [request.method for request in seen] == ["POST", "GET", "DELETE"]
    assert seen[1].extensions["timeout"]["read"] == 15


@pytest.mark.parametrize("change", [
    "done_counts",
    "status_counts",
    "wrong_path",
    "current_outside",
    "invalid_status",
    "incomplete_terminal",
])
def test_episode_prefill_status_rejects_inconsistent_results(monkeypatch, change):
    path = "/media/tv/SerienHD/Alpha/S01E01.mkv"
    payload = {
        "client_job_id": "11111111-1111-1111-1111-111111111111",
        "running": False, "cancelled": False, "total": 1, "done": 1,
        "ok": 0, "skipped": 1, "failed": 0, "current": None, "error": None,
        "results": [{"path": path, "status": "skipped", "reason": "season_unknown",
                     "ok": False, "afterworks": []}],
    }
    if change == "done_counts":
        payload["done"] = 2
    elif change == "status_counts":
        payload["ok"] = 1
    elif change == "wrong_path":
        payload["results"][0]["path"] = "/media/tv/SerienHD/Alpha/Other.mkv"
    elif change == "current_outside":
        payload["current"] = "/media/other.mkv"
    elif change == "invalid_status":
        payload["results"][0]["status"] = "weird"
    elif change == "incomplete_terminal":
        payload["done"] = 0
        payload["skipped"] = 0
        payload["results"] = []

    def respond(_transport, request):
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    with pytest.raises(scrape_rescrape.SelectionError, match="Ungültige"):
        scrape_rescrape.episode_prefill_status(
            {"AVIOR_DEDUP_URL": "http://dedup"}, payload["client_job_id"], [path]
        )


def test_episode_prefill_status_retries_disconnect_and_404_is_confirmed(monkeypatch):
    path = "/media/tv/SerienHD/Alpha/S01E01.mkv"
    calls = []

    def respond(_transport, request):
        calls.append(request.method)
        if len(calls) == 1:
            raise httpx.ReadTimeout("disconnect")
        return httpx.Response(404, json={"detail": "missing"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    monkeypatch.setattr(scrape_rescrape.time, "sleep", lambda _: None)
    with pytest.raises(scrape_rescrape.SelectionError) as error:
        scrape_rescrape.episode_prefill_status(
            {"AVIOR_DEDUP_URL": "http://dedup"}, "11111111-1111-1111-1111-111111111111", [path]
        )
    assert error.value.status_code == 404
    assert calls == ["GET", "GET"]


def test_manual_preview_passes_ambiguous_choices(monkeypatch):
    def respond(_transport, request):
        return httpx.Response(200, json={
            "session": "s1", "path": "/media/test.mkv", "running": False,
            "stage": "done", "error": None, "warnings": [], "source": "none",
            "source_year": None, "recording_title": "Test", "recording_info": None,
            "recording_plot": None, "view": "episodes",
            "suggested_id": None,
            "ambiguous": [
                {"title": "Folge 1", "season": 1, "episode": 1, "source": "tmdb"},
                {"title": "Folge 1", "season": 1, "episode": 2, "source": "omdb"},
            ],
            "has_more": False, "has_unassessed": False, "candidates": [],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    preview = scrape_rescrape.candidate_request(
        {"AVIOR_DEDUP_URL": "http://dedup"}, "GET", session="s1", path="/media/test.mkv"
    )
    assert preview["ambiguous"][1] == {
        "title": "Folge 1", "season": 1, "episode": 2, "source": "omdb",
    }
