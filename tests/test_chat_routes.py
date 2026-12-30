import asyncio
import json

import pytest

from avior_mediamanagement import app as app_module
from avior_mediamanagement.auth import ROLE_RO, ROLE_TI
from tests.test_app import _indexed_movies, _movie_db_app, _run


async def login(web, user):
    response = await web.post('/api/auth/login', json={'username': user, 'password': 'startpasswort-1'})
    assert response.status_code == 200


def question(text, chat_id=None):
    return {'chat_id': chat_id, 'messages': [{'role': 'user', 'content': text}]}


def test_ambiguous_series_order_is_clarified_before_lookup(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    from avior_mediamanagement.series_catalog import EpisodeGuide

    entries = [
        {"season": 0, "episode": n, "running": n, "title": f"Episode {n}", "first_aired": day}
        for n, day in enumerate(["2024-01-01", "2024-01-03", "2024-01-02", "2024-01-04",
                                 "2024-01-05", "2024-01-06", "2099-01-01"], 1)
    ]
    catalogue = app.state.timer_service.series_catalog
    refreshes = []
    monkeypatch.setattr(catalogue, "get", lambda key: EpisodeGuide.from_entries(
        entries if refreshes else [{"season": 0, "episode": 1, "title": "Old"}], needs_refresh=not refreshes
    ))
    monkeypatch.setattr(catalogue, "ensure", lambda key, name: refreshes.append((key, name)) or True)
    monkeypatch.setattr(app.state.timer_service, "pending_movies", lambda: pytest.fail("Pool is not the library"))

    async def model(**kwargs):
        pytest.fail("An explicit ordering must not be reinterpreted")

    monkeypatch.setattr(app_module.chat_module, "chat", model)

    async def scenario(web):
        await login(web, "admin")
        text = "Bitte die 5 letzten Folgen der Serie Tatort anzeigen\nweisst Du was ich meine?"
        reply = (await web.post("/api/chat", json=question(text))).json()
        assert not refreshes
        thread = (await web.get("/api/chats/" + reply["chat_id"])).json()
        options = thread["messages"][-1]["tool_calls"][0]["arguments"]["options"]
        assert any("Aufnahme" in option for option in options)
        assert any("Erstausstrahlung" in option for option in options)
        chosen = next(option for option in options if "Episodenguide" in option)
        answer = (await web.post("/api/chat", json=question(chosen, reply["chat_id"]))).json()
        assert refreshes == [("tatort", "Tatort")]
        call, = answer["tool_calls"]
        assert call["arguments"] == {"name": "Tatort", "order": "first_aired", "limit": 5}
        view = json.loads(call["result"])
        assert [row["number"] for row in view["rows"]] == [6, 5, 4, 2, 3]
        assert "newest_recorded" not in view
        assert all(not row["in_library"] for row in view["rows"])
        assert "Erstausstrahlung" in answer["reply"]
        assert any("Folgennummer" in option for option in options)

    asyncio.run(_run(app, scenario))


def test_history_is_authoritative_and_other_accounts_cannot_access_it(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    app.state.users.create('reader', 'startpasswort-1', ROLE_RO, must_change_password=False)
    received = []

    async def model(**kwargs):
        received.append([m['content'] for m in kwargs['messages']])
        return {'reply': 'Antwort', 'tool_calls': [], 'served_by': {}}

    monkeypatch.setattr(app_module.chat_module, 'chat', model)

    async def scenario(web):
        await login(web, 'admin')
        response = await web.post('/api/chat', json=question('Hallo Welt'))
        chat_id = response.json()['chat_id']
        path = f'/api/chats/{chat_id}'
        await login(web, 'reader')
        assert (await web.get('/api/chats')).json() == []
        assert (await web.get(path)).status_code == 404
        assert (await web.delete(path)).status_code == 404
        assert (await web.post('/api/chat', json=question('fremd', chat_id))).status_code == 404
        assert (await web.post('/api/chat/page', json={'chat_id': chat_id, 'message_index': 1, 'call_index': 0})).status_code == 404
        assert (await web.post('/api/chat/reconcile?confirmed=true')).status_code == 403
        await login(web, 'admin')
        assert (await web.post('/api/chat', json=question('Fortsetzen', chat_id))).status_code == 200
        assert received == [['Hallo Welt'], ['Hallo Welt', 'Antwort', 'Fortsetzen']]
        assert len((await web.get(path)).json()['messages']) == 4
        assert (await web.delete(path)).status_code == 200

    asyncio.run(_run(app, scenario))


def test_streamed_tools_obey_roles_and_reuse_results(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    app.state.users.create('reader', 'startpasswort-1', ROLE_RO, must_change_password=False)
    service = app.state.timer_service
    monkeypatch.setattr(service, 'pending_movies', lambda: pytest.fail('unnecessary pool access'))
    seen = []

    async def model(**kwargs):
        assert 'include_broadcast' not in kwargs['allowed_tools']
        run = kwargs['run_tool']
        for name, args in [('include_broadcast', {}), ('library_search', {}), ('query', {'source': 'library'}), ('offer_reconcile', {})]:
            assert 'error' in await run(name, args)
        first = await run('service_status', {})
        seen.append(first)
        assert first is await run('service_status', {})
        kwargs['emit']({'type': 'delta', 'text': 'Bestätigt'})
        return {'reply': 'Bestätigt', 'tool_calls': [], 'served_by': {}}

    monkeypatch.setattr(app_module.chat_module, 'chat', model)

    async def scenario(web):
        await login(web, 'reader')
        response = await web.post('/api/chat', json=question('Hallo Welt'), headers={'Accept': 'application/x-ndjson'})
        events = [json.loads(line) for line in response.iter_lines() if line]
        assert events[0]['type'] == 'progress'
        assert {'type': 'delta', 'text': 'Bestätigt'} in events
        assert events[-1]['type'] == 'done'
        assert events[-1]['result']['reply'] == 'Bestätigt'
        assert len(seen) == 1

    asyncio.run(_run(app, scenario))


def test_disconnecting_cancels_the_model_turn():
    from avior_mediamanagement.chat_routes import _stream

    async def scenario():
        cancelled = asyncio.Event()

        async def turn(emit):
            emit({'type': 'progress', 'stage': 'model'})
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        stream = _stream(turn).body_iterator
        assert json.loads(await anext(stream))['stage'] == 'model'
        await stream.aclose()
        assert cancelled.is_set()

    asyncio.run(scenario())


def test_direct_chat_needs_no_model_or_catalog(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path)

    def unexpected(*args, **kwargs):
        pytest.fail('A direct answer must not contact a model or scan pending recordings')

    monkeypatch.setattr(app_module.chat_module, 'chat', unexpected)
    monkeypatch.setattr(app.state.timer_service, 'pending_movies', unexpected)

    async def scenario(web):
        await login(web, 'admin')
        for prompt in ('Wann war der letzte Suchlauf?', 'Welche Timer sind aktuell aktiv?'):
            result = await web.post('/api/chat', json=question(prompt))
            assert result.status_code == 200, result.text
            assert result.json()['served_by']['api'] == 'direct'

    asyncio.run(_run(app, scenario))


def test_chat_include_is_only_a_proposal_for_a_timer_planner(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    service = app.state.timer_service
    app.state.users.create('planner', 'startpasswort-1', ROLE_TI, must_change_password=False)
    service.last_decisions = [{'event': service.client.event}]

    async def model(**kwargs):
        result = await kwargs['run_tool']('include_broadcast', {'title': service.client.event.title})
        assert not result['included']
        return {'reply': json.dumps(result['proposal']), 'tool_calls': [], 'served_by': {}}

    monkeypatch.setattr(app_module.chat_module, 'chat', model)

    async def scenario(web):
        await login(web, 'planner')
        before = (await web.get('/api/includes')).json()
        response = await web.post('/api/chat', json=question('Hallo Welt'))
        proposal = json.loads(response.json()['reply'])
        assert (await web.get('/api/includes')).json() == before
        assert (await web.post('/api/chat/reconcile?confirmed=true')).status_code == 403
        assert (await web.post('/api/includes', json={'items': [proposal]})).status_code == 200
        assert (await web.get('/api/includes')).json() != before

    asyncio.run(_run(app, scenario))


def test_chat_paging_replays_only_owned_read_queries(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    calls = []

    async def search(base_url, query, **kwargs):
        calls.append((query, kwargs['offset'], kwargs['limit']))
        return {'rows': [], 'total': 12, 'limit': kwargs['limit'], 'offset': kwargs['offset']}

    async def model(**kwargs):
        return {'reply': 'Archiv', 'served_by': {}, 'tool_calls': [
            {'name': 'mediathek_search', 'ok': True, 'arguments': {'q': 'Serie'}, 'result': '{}'},
            {'name': 'include_broadcast', 'ok': True, 'arguments': {}, 'result': '{}'},
        ]}

    monkeypatch.setattr(app_module, 'search_mediathek', search)
    monkeypatch.setattr(app_module.chat_module, 'chat', model)
    async def scenario(web):
        await login(web, 'admin')
        chat_id = (await web.post('/api/chat', json=question('Hallo Welt'))).json()['chat_id']
        payload = {'chat_id': chat_id, 'message_index': 1, 'call_index': 0, 'offset': 5, 'limit': 5}
        response = await web.post('/api/chat/page', json=payload)
        assert json.loads(response.json()['result'])['total'] == 12
        assert calls == [('Serie', 5, 5)]
        assert (await web.post('/api/chat/page', json={**payload, 'call_index': 1})).status_code == 403
        assert len((await web.get(f'/api/chats/{chat_id}')).json()['messages']) == 2

    asyncio.run(_run(app, scenario))


def test_chat_finds_recordings_still_on_the_recording_drive(tmp_path, monkeypatch):
    app, _ = _movie_db_app(tmp_path, with_chat=monkeypatch)
    service = app.state.timer_service
    pool = tmp_path / "recording_pool"
    pool.mkdir()
    for stamp, day, clock in (
        ("2026-12-27-20-13-01", "27.12.2026", "20:15:00"), ("2026-12-29-02-53-01", "29.12.2026", "02:55:00"),
    ):
        recording = pool / f"Tatort Dann sind wir Helden_{stamp}-Das Erste HD (AC3,deu).ts"
        recording.write_bytes(b"recording")
        recording.with_suffix(".txt").write_text(
            f"[0]\nDate={day}\nTime={clock}\nDuration=01:30:00\nTitle=Tatort: Dann sind wir Helden\n"
            "Info=Spielfilm Deutschland 2026\nDescription=Plot.\n", encoding="utf-8",
        )
        recording.with_suffix(".log").write_text(
            "Das Erste HD (AC3,deu) 27/12/2026\n"
            "20:15:01 / 00:00:01 (~ 0,62 MB) PID 5356: AC3 Audio 5.1, 48 khz, 448 kbps\n", encoding="utf-8",
        )
    _indexed_movies(service, tmp_path, ["Tatort - Alpha", "Tatort - Beta", "Tatort - Gamma"])
    worker = service.library_metadata_worker
    worker.apply_rows([{**row, "content_genres": '["Krimi"]'} for row in list(worker.rows.values())])
    service.config = service.config.model_copy(update={
        "media": service.config.media.model_copy(update={"pending_paths": (str(pool),)}),
    })

    def in_pool(rows):
        return sum("Dann sind wir Helden_" in str(row.get("path")) for row in rows)

    async def model(**kwargs):
        run = kwargs["run_tool"]
        for expected, arguments in (
            (2, {"q": "Tatort: Dann sind wir Helden"}), (2, {"exact_title": "Tatort: Dann sind wir Helden"}),
            (1, {"from_date": "2026-12-27", "to_date": "2026-12-27"}), (2, {"audio": "5.1"}),
            (2, {"q": "Helden", "content_genre": "Krimi"}), (2, {"log_status": "pending"}),
        ):
            result = await run("library_search", arguments)
            assert (in_pool(result["recordings"]), result["total"]) == (expected, expected), arguments
        assert result["recordings"][0]["recorded_at"] == "2026-12-27T20:15:00"
        assert result["recordings"][0]["audio"] == "5.1"
        episodes = await run("series_episodes", {"name": "Tatort", "order": "recorded"})
        assert in_pool(episodes["rows"]) == 1
        assert not episodes["rows"][0]["in_library"]
        for field, op, value in (("title", "contains", "Helden"), ("recorded_at", ">=", "2026-12-27"), ("audio", "=", "5.1")):
            rows = await run("query", {"source": "library", "filter": [{"field": field, "op": op, "value": value}]})
            assert rows["total"] == 2, field
        assert (await run("lookup", {"q": "Tatort: Dann sind wir Helden"}))["total"] == 1
        return {"reply": "OK", "tool_calls": [], "served_by": {}}

    monkeypatch.setattr(app_module.chat_module, "chat", model)

    async def scenario(web):
        await login(web, "admin")
        response = await web.post("/api/chat", json=question("Hallo Welt"))
        assert response.status_code == 200, response.text

    asyncio.run(_run(app, scenario))
