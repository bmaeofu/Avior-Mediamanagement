import asyncio

from avior_mediamanagement import llm_metrics
from avior_mediamanagement.auth import ROLE_TI
from tests.test_app import _movie_db_app, _run


def test_model_diagnostics_exclude_secrets_and_measure_real_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_metrics, '_stats', {})
    app, _ = _movie_db_app(tmp_path, with_chat=True)
    app.state.users.create('planner', 'startpasswort-1', ROLE_TI, must_change_password=False)
    endpoint = {'model': 'sample', 'api': 'openai', 'api_key': 'never-send', 'base_url': 'https://never-send'}
    llm_metrics.record(endpoint, 'chat', 0.1, tokens=12)
    llm_metrics.record(endpoint, 'chat', 0.5, ok=False, timeout=True, fallback=True)
    llm_metrics.record(endpoint, 'chat', 0, cached=True)
    app.state.timer_service.genre_prefill.update(running=True, total=9, done=2, current='never-send')

    async def scenario(web):
        path = '/api/llm/diagnostics'
        assert (await web.get(path)).status_code == 401
        for username, status in [('planner', 403), ('admin', 200)]:
            await web.post('/api/auth/login', json={'username': username, 'password': 'startpasswort-1'})
            response = await web.get(path)
            assert response.status_code == status
        assert 'never-send' not in response.text
        row, = response.json()['metrics']
        assert row['requests'] == 2 and row['errors'] == 1 and row['tokens'] == 12
        assert row['timeouts'] == row['fallbacks'] == row['cache_hits'] == 1
        assert row['average_ms'] == 300 and row['p95_ms'] == 500
        assert {'task': 'genre', 'total': 9, 'done': 2} in response.json()['jobs']

    asyncio.run(_run(app, scenario))
