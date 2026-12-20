"""The fallback's automatic model choice: free catalog models in catalog order."""

from __future__ import annotations

import httpx

from avior_mediamanagement import zen_models

BASE = "https://opencode.ai/zen/v1"

CATALOG = {
    "data": [
        {"id": "big-pickle", "type": "chat", "recommended_api": "chat-completions",
         "capabilities": {"tools": {"supported": True}},
         "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
        {"id": "paid", "type": "chat", "recommended_api": "chat-completions",
         "capabilities": {"tools": {"supported": True}},
         "cost": {"text": {"input": {"price": 2}, "output": {"price": 5}}}},
        {"id": "responses-only", "type": "chat", "recommended_api": "responses",
         "capabilities": {"tools": {"supported": True}},
         "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
        {"id": "no-tools", "type": "chat", "recommended_api": "chat-completions",
         "capabilities": {"tools": {"supported": False}},
         "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
        {"id": "hy4-flash-free", "type": "chat", "recommended_api": "chat-completions",
         "capabilities": {"tools": {"supported": True}},
         "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
    ]
}


def test_free_models_keep_catalog_order_and_drop_ineligible(monkeypatch) -> None:
    zen_models._cache.clear()

    def fake_get(url, **_kwargs):
        assert url == BASE + "/models"
        return httpx.Response(200, json=CATALOG, request=httpx.Request("GET", url))

    monkeypatch.setattr(zen_models.httpx, "get", fake_get)

    assert zen_models.fetch_free_models(BASE) == ["big-pickle", "hy4-flash-free"]


def test_an_unreachable_catalog_returns_no_models(monkeypatch) -> None:
    zen_models._cache.clear()

    def fail(url, **_kwargs):
        raise httpx.ConnectError("offline", request=httpx.Request("GET", url))

    monkeypatch.setattr(zen_models.httpx, "get", fail)

    assert zen_models.fetch_free_models(BASE) == []
    # An explicit model survives a catalog outage; auto has no candidate.
    assert zen_models.fallback_candidates(BASE, "hy4-flash-free", []) == [
        "hy4-flash-free"
    ]
    assert zen_models.fallback_candidates(BASE, "auto", []) == []


def test_auto_uses_the_first_free_model_and_keeps_a_successful_one_first() -> None:
    zen_models._cache.clear()
    zen_models._success.clear()
    free = ["big-pickle", "hy4-flash-free"]

    assert zen_models.fallback_candidates(BASE, "auto", free) == free

    zen_models.remember_success(BASE, "hy4-flash-free")
    assert zen_models.remembered_model(BASE) == "hy4-flash-free"
    assert zen_models.fallback_candidates(BASE, "auto", free) == [
        "hy4-flash-free",
        "big-pickle",
    ]
    # A model no longer in the catalog cannot win.
    zen_models.remember_success(BASE, "gone")
    assert zen_models.fallback_candidates(BASE, "auto", free) == free


def test_an_explicit_model_is_always_first_without_sticky_reorder() -> None:
    zen_models._cache.clear()
    zen_models._success.clear()
    zen_models.remember_success(BASE, "big-pickle")
    free = ["big-pickle", "hy4-flash-free"]

    assert zen_models.fallback_candidates(BASE, "hy4-flash-free", free) == [
        "hy4-flash-free",
        "big-pickle",
    ]
