import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from test_app import FakeDvbms, create_app, write_config

from avior_mediamanagement import app as app_module, chat
from avior_mediamanagement.auth_service import AuthService
from avior_mediamanagement.config import LlmConfig


RULE = {
    "id": "features",
    "decision": "include",
    "conditions": [{"field": "subtitle", "operator": "contains", "value": "Spielfilm"}],
    "enabled": True,
}


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(LlmConfig, "task_steps", lambda self, role: self.service_config().get(role, []))
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: {
        "chat_options": {"allow_queries": True},
        "chat": [
            {"id": "chat-0", "api": "ollama", "model": "primary", "fallback": False},
            {"id": "chat-1", "api": "openai", "model": "backup", "fallback": True},
        ],
    })
    path = tmp_path / "config.yaml"
    write_config(path)
    dvb = FakeDvbms()
    app = create_app(
        path, tmp_path / "state", client=dvb, start_scheduler=False, require_auth=True,
        environment={
            "ADMIN_TOKEN": "test-admin",
            "LLM_SERVICE_URL": "http://llm.test",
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


def test_disabled_regex_does_not_send_examples_to_chat(web, monkeypatch):
    turn = AsyncMock(return_value={"content": "Tatort"})
    monkeypatch.setattr(chat, "_turn", turn)
    result = web.post("/api/rules/regex-suggest", json={"description": "Tatort"})
    assert result.status_code == 503 and "disabled" in result.json()["detail"].lower()
    turn.assert_not_awaited()


@pytest.mark.parametrize("path", ["suggest", "regex-suggest"])
def test_llm_policy_rejection_stops_assistant_fallback(web, monkeypatch, path):
    routes = [{"id": name, "api": "ollama", "model": name} for name in ("local", "backup")]
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: {"chat": routes, "regex": routes})
    sent = []

    def reject(request):
        sent.append(json.loads(request.content)["model"])
        return httpx.Response(422, text="private")

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(reject), **kw))
    result = web.post(f"/api/rules/{path}", json={"description": "Tatort"})
    assert result.status_code == 422 and "private" not in result.text
    assert sent == ["local"]


def test_service_regex_checks_negative_examples_and_uses_task_defaults(web, monkeypatch):
    monkeypatch.setattr(LlmConfig, "service_config", lambda self: {
        "regex": [{"id": "regex-0", "api": "ollama", "model": "qwen"}],
    })
    sent = []

    def reply(request):
        assert str(request.url) == "http://llm.test/v1/chat/completions"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "Tatort"}}]})

    monkeypatch.setattr(app_module, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(reply), **kwargs),
    ))
    result = web.post("/api/rules/regex-suggest", json={
        "description": "No Tatort", "examples": [{"text": "Tatort", "match": False}],
    })
    assert result.json()["examples"][0]["ok"] is False
    assert sent[0]["model"] == "regex-0"
    assert "temperature" not in sent[0] and "max_tokens" not in sent[0]
    assert "options" not in sent[0] and "keep_alive" not in sent[0]


def test_cron_text_becomes_a_checked_expression_without_saving(web, monkeypatch, tmp_path):
    model = AsyncMock(side_effect=['{"cron":"0 25 * * *"}', '```json\n{"cron":"0 */2 * * *"}\n```'])
    monkeypatch.setattr(chat, "json_content", model)
    before = (tmp_path / "config.yaml").read_bytes()
    body = {"description": "alle zwei Stunden", "timezone": "Europe/Berlin"}
    result = web.post("/api/config/cron-suggest", json=body)
    assert result.status_code == 200, result.text
    assert result.json()["expression"] == "0 */2 * * *"
    assert len(set(result.json()["next_runs"])) == 3
    assert (tmp_path / "config.yaml").read_bytes() == before

    monkeypatch.setattr(chat, "json_content", AsyncMock(return_value="{}"))
    assert web.post("/api/config/cron-suggest", json=body).status_code == 502
    assert web.post("/api/config/cron-suggest", json={**body, "timezone": "Nope"}).status_code == 422
    monkeypatch.setattr(AuthService, "current_user", lambda *_: SimpleNamespace(role="user_ti", source="oidc"))
    assert web.post("/api/config/cron-suggest", json=body).status_code == 403
