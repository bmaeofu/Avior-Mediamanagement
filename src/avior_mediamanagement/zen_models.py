"""Free chat models for the configured fallback endpoint.

`LLM_CHAT_FALLBACK_MODEL=auto` is not a model id Opencode Zen knows: the model
must be chosen from the live catalog. Only models that are free, can call tools
and speak OpenAI Chat Completions can answer this app's chat turns.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Mapping

import httpx

_CATALOG_TTL = 600.0
_cache: dict[tuple[str, bytes], tuple[float, list[str]]] = {}
_refresh: dict[str, threading.Lock] = {}
_success: dict[str, str] = {}


def _base_key(base_url: str) -> str:
    return base_url.rstrip("/")


def _free_price(cost: object, direction: str) -> bool:
    """True when one direction of the text price is zero."""
    if not isinstance(cost, Mapping):
        return False
    text = cost.get("text")
    if not isinstance(text, Mapping):
        return False
    entry = text.get(direction)
    if not isinstance(entry, Mapping):
        return False
    return entry.get("price") == 0


def fetch_free_models(
    base_url: str, api_key: str | None = None, timeout: float = 10.0
) -> list[str]:
    """Catalog-ordered ids of free, tool-capable Chat Completions models.

    An unreachable or malformed catalog yields an empty list: the primary chat
    host still works, and an explicitly configured fallback stays usable.
    """
    host = _base_key(base_url)
    key = (host, hashlib.sha256((api_key or "").encode()).digest())
    with _refresh.setdefault(host, threading.Lock()):
        cached = _cache.get(key)
        if cached is not None and time.monotonic() < cached[0]:
            return list(cached[1])
        ids = _load_catalog(host, api_key, timeout)
        _cache[key] = (time.monotonic() + (_CATALOG_TTL if ids else 30), ids)
        return list(ids)


def _load_catalog(key: str, api_key: str | None, timeout: float) -> list[str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(f"{key}/models", headers=headers, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return []

    ids: list[str] = []
    if not isinstance(payload, Mapping):
        return ids
    entries = payload.get("data")
    if not isinstance(entries, list):
        return ids
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("type") != "chat":
            continue
        if entry.get("recommended_api") != "chat-completions":
            continue
        capabilities = entry.get("capabilities")
        if not isinstance(capabilities, Mapping):
            continue
        tools = capabilities.get("tools")
        if not isinstance(tools, Mapping) or tools.get("supported") is not True:
            continue
        cost = entry.get("cost")
        if not _free_price(cost, "input") or not _free_price(cost, "output"):
            continue
        model_id = entry.get("id")
        if isinstance(model_id, str) and model_id:
            ids.append(model_id)

    return ids


def remember_success(base_url: str, model: str) -> None:
    """Remember the model that answered, so `auto` keeps it for later turns."""
    _success[_base_key(base_url)] = model


def remembered_model(base_url: str) -> str | None:
    return _success.get(_base_key(base_url))


def fallback_candidates(
    base_url: str, configured_model: str, free_models: list[str]
) -> list[str]:
    """Models to try, in order: first free for auto, configured model otherwise."""
    if configured_model == "auto":
        candidates = list(free_models)
        remembered = remembered_model(base_url)
        if remembered in candidates:
            candidates.remove(remembered)
            candidates.insert(0, remembered)
        return candidates
    return [configured_model, *(m for m in free_models if m != configured_model)]
