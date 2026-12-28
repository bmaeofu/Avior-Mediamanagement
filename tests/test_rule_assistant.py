import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from test_app import FakeDvbms, create_app, write_config

from avior_mediamanagement import app as app_module, chat
from avior_mediamanagement.auth_service import AuthService


RULE = {
    "id": "features",
    "decision": "include",
    "conditions": [{"field": "subtitle", "operator": "contains", "value": "Spielfilm"}],
    "enabled": True,
}


@pytest.fixture
def web(tmp_path):
    path = tmp_path / "config.yaml"
    write_config(path)
    dvb = FakeDvbms()
    app = create_app(
        path, tmp_path / "state", client=dvb, start_scheduler=False, require_auth=True,
        environment={
            "ADMIN_TOKEN": "test-admin",
            "LLM_CHAT_BASE_URL": "http://primary.test",
            "LLM_CHAT_MODEL": "primary",
            "LLM_CHAT_API": "ollama",
            "LLM_CHAT_NUM_CTX": "4096",
            "LLM_CHAT_FALLBACK_BASE_URL": "http://backup.test",
            "LLM_CHAT_FALLBACK_MODEL": "backup",
        },
    )
    app.state.timer_service.last_decisions = [{"event": dvb.event}]
    return TestClient(app, headers={"Authorization": "Bearer test-admin"})


@pytest.mark.parametrize("role", ["user_ti", "user_ro"])
def test_only_admins_can_request_proposals(web, monkeypatch, role):
    monkeypatch.setattr(AuthService, "current_user", lambda *_: SimpleNamespace(role=role, source="oidc"))
    model = AsyncMock()
    monkeypatch.setattr(chat, "json_content", model)
    result = web.post("/api/rules/suggest", json={"description": "Include films"})
    assert result.status_code == 403
    model.assert_not_awaited()


def test_invalid_primary_uses_fallback_and_only_preview_enables_the_rule(web, monkeypatch, tmp_path):
    model = AsyncMock(side_effect=["not JSON", f"```json\n{json.dumps(RULE)}\n```"])
    monkeypatch.setattr(chat, "json_content", model)
    path = tmp_path / "config.yaml"
    before = path.read_bytes()
    service = web.app.state.timer_service
    original = service.config.film_rules
    result = web.post("/api/rules/suggest", json={"description": "Include Spielfilme"})
    assert result.status_code == 200, result.text
    proposal = result.json()["rule"]
    assert not proposal["enabled"]
    assert [call.args[0]["model"] for call in model.await_args_list] == ["primary", "backup"]
    assert "Alles gelogen" not in str(model.await_args.args[1])
    preview = web.post("/api/rules/preview", json={"rules": [{**proposal, "enabled": True}]})
    assert preview.json()["rules"] == [{"index": 0, "matches": 1, "examples": ["Alles gelogen"]}]
    assert service.config.film_rules == original
    assert path.read_bytes() == before


@pytest.mark.parametrize("bad", [
    {**RULE, "timer": {"priority": 100}},
    {**RULE, "enabled": "true"},
    {**RULE, "conditions": []},
    {**RULE, "conditions": [{"field": "title", "operator": "regex", "value": "("}]},
    {**RULE, "conditions": [{"field": "title", "operator": "regex", "value": ".*"}]},
    {**RULE, "conditions": [{"field": "start", "operator": "at_least", "value": "2026-01-01"}]},
    {**RULE, "conditions": [{"field": "title", "operator": "not_contains", "value": "| |"}]},
    {**RULE, "conditions": [{"field": "title", "operator": "contains", "value": " "}]},
    {**RULE, "all_audio_tracks": True},
])
def test_invalid_or_uneditable_proposals_are_not_returned(web, monkeypatch, bad):
    monkeypatch.setattr(chat, "json_content", AsyncMock(return_value=json.dumps(bad)))
    result = web.post("/api/rules/suggest", json={"description": "Include films"})
    assert result.status_code == 502
    assert "rule" not in result.json()


def test_native_regex_checks_negative_examples_and_keeps_generation_limits(web, monkeypatch):
    sent = []

    def reply(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "Tatort"}})

    monkeypatch.setattr(app_module, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kwargs),
    ))
    result = web.post("/api/rules/regex-suggest", json={
        "description": "No Tatort", "examples": [{"text": "Tatort", "match": False}],
    })
    assert result.json()["examples"][0]["ok"] is False
    assert sent[0]["options"]["temperature"] == 0.2
    assert sent[0]["options"]["num_ctx"] == 4096
    assert sent[0]["options"]["num_predict"] == 200
    assert sent[0]["keep_alive"] == "15m"
