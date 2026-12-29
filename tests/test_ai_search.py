import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from avior_mediamanagement import ai_search
from avior_mediamanagement.auth import ROLE_ADMIN, ROLE_RO, ROLE_TI
from avior_mediamanagement.llm_metrics import current_task

NOW = datetime(2026, 12, 28, 0, 15)
HOST = {"api": "ollama", "model": "local", "base_url": "http://llm.test/v1", "service_id": "chat-0"}


def _answers(monkeypatch, *replies):
    responses = iter(replies)
    calls = []

    async def answer(endpoint, messages):
        calls.append((endpoint, messages, current_task.get()))
        return next(responses, None)

    monkeypatch.setattr(ai_search.chat, "json_content", answer)
    return calls


def _client(role, hosts):
    app = FastAPI()
    user = SimpleNamespace(role=role) if role else None
    auth = SimpleNamespace(require_auth=True, current_user=lambda request: user)
    service = SimpleNamespace(config=SimpleNamespace(timer=SimpleNamespace(timezone="Europe/Berlin")))

    def endpoints(config, *, for_job):
        assert for_job
        return hosts

    ai_search.register_ai_search(app, service, auth, endpoints)
    return TestClient(app)


@pytest.mark.parametrize(("role", "view", "status"), [
    (None, "mediathek", 401), (ROLE_RO, "overview", 403), (ROLE_RO, "planning", 403),
    (ROLE_TI, "library", 403), (ROLE_TI, "series", 403), ("other", "mediathek", 403),
    (ROLE_RO, "timers", 403),
    (ROLE_ADMIN, "unknown", 422),
])
def test_restrict_before_inference(monkeypatch, role, view, status):
    calls = _answers(monkeypatch)
    response = _client(role, [HOST]).post("/api/ai/search", json={"view": view, "text": "Krimi"})
    assert response.status_code == status
    assert not calls


@pytest.mark.parametrize(("role", "view", "filters"), [
    (ROLE_RO, "mediathek", {"from": "2028-02-29", "to": "2028-02-29", "future": True, "genre": "Krimi"}),
    (ROLE_TI, "planning", {"timerPlan": "keep", "ruleAction": "include", "minMinutes": 90}),
    (ROLE_TI, "timers", {"channel": "ZDF", "from": "2026-12-29", "to": "2026-12-29", "minMinutes": 91}),
    (ROLE_ADMIN, "timers", {"type": "spielfilm", "yearFrom": 2020, "reason": "replaces the existing copy"}),
    (ROLE_TI, "overview", {"programType": "Spielfilm", "resolution": "1920x1080", "audio": "5.1"}),
    (ROLE_TI, "overview", {"minVotes": 50000, "sortField": "imdb_votes"}),
    (ROLE_ADMIN, "library", {"programType": "Spielfilm", "minRating": 7.6, "minVotes": 50000}),
    (ROLE_TI, "movie-db", {"medientyp": "film", "imdb_min": 7.6, "imdb_stimmen_min": 50000,
                           "imdb_stimmen_max": 4000000, "sort": "imdb_stimmen_absteigend"}),
    (ROLE_TI, "movie-db", {"land": "Deutschland", "medientyp": "film", "jahr": 2001, "imdb_min": 7.5}),
    (ROLE_ADMIN, "movie-db", {"jahr_min": 2000, "jahr_max": 2021, "rating_max": 4,
                              "imdb_min": 7, "imdb_max": 7, "tmdb_max": 0, "runtime_min": 120}),
    (ROLE_ADMIN, "library", {"contentGenre": "Krimi", "markStatus": "not_seen", "minRating": 8, "sortField": "year", "sortDescending": False}),
    (ROLE_ADMIN, "series", {"minSeasons": "2", "minEpisodes": 10, "minOwnRating": 4.5}),
    (ROLE_ADMIN, "series", {"minVotes": 1000, "maxVotes": 2500000, "minRating": 7.1,
                            "sortField": "imdb_votes", "sortDescending": True}),
])
def test_search_view_presets(monkeypatch, role, view, filters):
    reply = {"filters": filters, "unsupported": ["Dolby Atmos"]}
    _answers(monkeypatch, json.dumps(reply))
    result = _client(role, [HOST]).post("/api/ai/search", json={"view": view, "text": "Suche mit Dolby Atmos"})
    assert result.status_code == 200
    expected = {key: value if isinstance(value, bool) else str(value) for key, value in filters.items()}
    assert result.json() == {"filters": expected, "unsupported": ["Dolby Atmos"]}


@pytest.mark.parametrize("filters", [
    {"action": "delete"}, {"channel": "ARD"}, {"minMinutes": True}, {"maxMinutes": -1},
    {"from": "2026-02-29"}, {"from": "20260701"}, {"from": "2026-07-01", "to": "2026-06-30"},
    {"minRating": 11}, {"minOwnRating": 0}, {"maxTmdbRating": "NaN"}, {"markStatus": "watched"},
    {"yearFrom": 2026, "yearTo": 2020}, {"sortField": "sql"}, {"sortDescending": "false"},
    {"query": ["not text"]}, {"resolution": "HD"}, {"contentGenre": "Hacking"},
])
def test_reject_invalid_library_filter(monkeypatch, filters):
    _answers(monkeypatch, json.dumps({"filters": filters, "unsupported": []}))
    with pytest.raises(HTTPException) as error:
        asyncio.run(ai_search.parse_search("library", "Test", [HOST], NOW))
    assert error.value.status_code == 502


@pytest.mark.parametrize("filters", [
    {"timerPlan": "add"}, {"type": "delete"}, {"yearFrom": 2021, "yearTo": 2020},
    {"minMinutes": 90, "maxMinutes": 45},
])
def test_timer_search_rejects_planning_fields_and_invalid_ranges(monkeypatch, filters):
    _answers(monkeypatch, json.dumps({"filters": filters, "unsupported": []}))
    with pytest.raises(HTTPException) as error:
        asyncio.run(ai_search.parse_search("timers", "Timer", [HOST], NOW))
    assert error.value.status_code == 502


def test_search_fallback_and_unsupported(monkeypatch):
    fallback = {**HOST, "model": "second", "service_id": "chat-1", "fallback": True}
    calls = _answers(monkeypatch, 'not JSON', 'not JSON', '```json\n{"filters":{"contentGenre":"Krimi"},"unsupported":[]}\n```')
    text = "Mehrsprachige Krimis aus Deutschland mit englischer Tonspur"
    previous = current_task.get()

    async def search():
        result = await ai_search.parse_search("library", text, [HOST, fallback], NOW)
        assert current_task.get() == previous
        return result

    result = asyncio.run(search())
    assert result["filters"] == {"contentGenre": "Krimi"}
    assert set(result["unsupported"]) == {"Mehrsprachigkeit", "Sprache", "Produktionsland"}
    assert [(host, label) for host, _, label in calls] == [(HOST, "search"), (HOST, "search"), (fallback, "search")]
    assert "2026-12-28" in calls[0][1][0]["content"]
    assert calls[0][1][1] == {"role": "user", "content": text}


@pytest.mark.parametrize("reply", [
    {"filters": {"imdb_min": 7, "imdb_max": 6}, "unsupported": []},
    {"filters": {"imdb_stimmen_min": 501, "imdb_stimmen_max": 500}, "unsupported": []},
    {"filters": {"imdb_stimmen_min": -1}, "unsupported": []},
    {"filters": {"rating_max": 6}, "unsupported": []},
    {"filters": {"jahr_min": 2022, "jahr_max": 2021}, "unsupported": []},
    {"filters": {"jahr": 2021, "jahr_min": 2022}, "unsupported": []},
    {"filters": {"jahr": 1887}, "unsupported": []},
    {"filters": {"status": "not_seen"}, "unsupported": []},
    {"filters": {"q": "Test"}, "unsupported": "not a list"},
    {"filters": {"q": "Test"}, "unsupported": [], "action": "open"},
])
def test_bad_movie_db_answer_is_not_applied(monkeypatch, reply):
    _answers(monkeypatch, json.dumps(reply))
    with pytest.raises(HTTPException) as error:
        asyncio.run(ai_search.parse_search("movie-db", "Test", [HOST], NOW))
    assert error.value.status_code == 502


def test_movie_db_country_is_supported_but_language_is_not(monkeypatch):
    _answers(monkeypatch, '{"filters":{"land":"Deutschland"},"unsupported":[]}')
    result = asyncio.run(ai_search.parse_search(
        "movie-db", "Filme aus Deutschland auf Englisch", [HOST], NOW
    ))
    assert result == {"filters": {"land": "Deutschland"}, "unsupported": ["Sprache"]}


def test_recording_types_and_local_calendar_days(monkeypatch):
    calls = _answers(monkeypatch,
        '{"filters":{"programType":["Spielfilm","invalid"]},"unsupported":[]}',
        '{"filters":{"programType":["Spielfilm","Fernsehfilm"],"from":"2026-12-21"},"unsupported":[]}')
    result = asyncio.run(ai_search.parse_search(
        "library", "Spielfilme und Fernsehfilme aufgenommen die letzten 7 Tage", [HOST], NOW,
        options={"resolution": ["1280x720"]},
    ))
    assert result["filters"] == {"programType": "Spielfilm|Fernsehfilm", "from": "2026-12-22", "to": "2026-12-28"}
    assert "1280x720" in calls[0][1][0]["content"]
    assert "programType" in calls[1][1][-1]["content"]
    assert "invalid" in calls[1][1][-1]["content"]


@pytest.mark.parametrize(("phrase", "start", "end"), [
    ("gestern", "2024-02-29", "2024-02-29"),
    ("letzten 7 Tage", "2024-02-24", "2024-03-01"),
    ("letzte Woche", "2024-02-19", "2024-02-25"),
    ("letzten Monat", "2024-02-01", "2024-02-29"),
    ("nächsten 3 Tage", "2024-03-01", "2024-03-03"),
])
def test_local_ranges_and_genres(monkeypatch, phrase, start, end):
    _answers(monkeypatch, '{"filters":{"contentGenre":["Drama","Krimi","Drama"]},"unsupported":[]}')
    result = asyncio.run(ai_search.parse_search(
        "overview", f"Drama oder Krimi {phrase}", [HOST], datetime(2024, 3, 1)
    ))
    assert result["filters"] == {"contentGenre": "Drama|Krimi", "from": start, "to": end}


@pytest.mark.parametrize(("view", "key", "values"), [
    ("mediathek", "type", ["Fernsehfilm", "Spielfilm"]),
    ("timers", "type", ["series", "spielfilm"]),
    ("planning", "type", ["films", "series"]),
    ("movie-db", "medientyp", ["film", "serie"]),
    ("movie-db", "genre", ["Krimi", "Drama"]),
    ("series", "contentGenre", ["Drama", "Krimi"]),
])
def test_alternatives_preserve_view_options(monkeypatch, view, key, values):
    _answers(monkeypatch, json.dumps({"filters": {key: values}, "unsupported": []}))
    result = asyncio.run(ai_search.parse_search(view, "Test", [HOST], NOW))
    assert result["filters"] == {key: "|".join(values)}


def test_tomorrow_includes_future_broadcasts_but_not_title_words(monkeypatch):
    _answers(monkeypatch, '{"filters":{"channel":"ZDF"},"unsupported":[]}',
             '{"filters":{"query":"Morgen ist auch noch ein Tag"},"unsupported":[]}')
    result = asyncio.run(ai_search.parse_search("mediathek", "ZDF morgen", [HOST], NOW))
    assert result["filters"] == {"channel": "ZDF", "from": "2026-12-29", "to": "2026-12-29", "future": True}
    title = "Morgen ist auch noch ein Tag"
    result = asyncio.run(ai_search.parse_search("library", title, [HOST], NOW))
    assert result["filters"] == {"query": title}


def test_correction_is_bounded_and_never_partially_applied(monkeypatch):
    invalid = '{"filters":{"programType":["Serie","Fake"],"query":"test"},"unsupported":[]}'
    calls = _answers(monkeypatch, invalid, invalid)
    with pytest.raises(HTTPException) as error:
        asyncio.run(ai_search.parse_search("library", "Test", [HOST], NOW))
    assert error.value.status_code == 502
    assert len(calls) == 2


def test_search_rejects_bad_request_and_reports_no_model():
    client = _client(ROLE_ADMIN, [{**HOST, "api": "decisions"}])
    payload = {"view": "library", "text": "Thriller"}
    for invalid in ({"text": "   "}, {"text": "x" * 2001}, {"model": "custom"}):
        assert client.post("/api/ai/search", json=payload | invalid).status_code == 422
    response = client.post("/api/ai/search", json=payload)
    assert response.status_code == 503
    assert "Modell" in response.json()["detail"]
