# Opencode free-model fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `LLM_CHAT_FALLBACK_MODEL=auto` choose the first free Opencode Zen chat model, and make a configured fallback model rotate to other free models after a failure, using the chat's existing endpoint failover.

**Architecture:** A small `zen_models.py` reads `/models` from the configured fallback base URL, caches a catalog-ordered list of free, tool-capable, chat-completions models, and builds the candidate order (`auto` → first free model first, sticky after success; explicit → configured model first). `app.py` expands the single fallback endpoint into one endpoint per candidate so `chat.py` handles retries without changes.

**Tech Stack:** Python 3.12, FastAPI, httpx, pytest; no frontend changes.

## Global Constraints

- Follow the approved spec `docs/superpowers/specs/2026-12-20-opencode-free-fallback-design.md` exactly.
- No new env vars and no `compose.yaml` changes: all `LLM_CHAT_FALLBACK_*` values are already passed (`compose.yaml:71-82`, `config.py:947-977`).
- Do **not** change `chat.py`; its endpoint failover and `served_by` are reused.
- Sticky reordering applies only when the fallback model is `auto`; an explicit model is always first.
- Test commands: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q <file> -k <expr>`.
- Backend lint: `.venv/Scripts/ruff check src tests --select F,E9 --output-format concise`.
- Commit with the eval `commit` namespace; push at the end. Never touch the untracked root file `DVBVIEWER_TIMER_AUDIT_FIXES_PLAN.md`.

---

### Task 1: Zen free-model catalog module

**Files:**
- Create: `src/avior_mediamanagement/zen_models.py`
- Test: `tests/test_zen_models.py` (new)

**Interfaces:**
- Consumes: `httpx.get`; Zen `/models` JSON (`data[]` with `type`, `capabilities.tools.supported`, `recommended_api`, `cost.text.input/output.price`, `id`).
- Produces: `fetch_free_models(base_url, api_key=None, timeout=10.0) -> list[str]`, `fallback_candidates(base_url, configured_model, free_models) -> list[str]`, `remember_success(base_url, model) -> None`, `remembered_model(base_url) -> str | None`. Tasks 2 consumes all four.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_zen_models.py`:

```python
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
```

- [ ] **Step 2: Confirm they fail**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_zen_models.py`
Expected: FAIL (`ModuleNotFoundError: No module named 'avior_mediamanagement.zen_models'`).

- [ ] **Step 3: Write the module**

Create `src/avior_mediamanagement/zen_models.py`:

```python
"""Free chat models for the configured fallback endpoint.

`LLM_CHAT_FALLBACK_MODEL=auto` is not a model id Opencode Zen knows: the model
must be chosen from the live catalog. Only models that are free, can call tools
and speak OpenAI Chat Completions can answer this app's chat turns.
"""

from __future__ import annotations

import time
from collections.abc import Mapping

import httpx

_CATALOG_TTL = 600.0
_cache: dict[str, tuple[float, list[str]]] = {}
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
    price = entry.get("price")
    return price == 0


def fetch_free_models(
    base_url: str, api_key: str | None = None, timeout: float = 10.0
) -> list[str]:
    """Catalog-ordered ids of free, tool-capable Chat Completions models.

    An unreachable or malformed catalog yields an empty list: the primary chat
    host still works, and an explicitly configured fallback stays usable.
    """
    key = _base_key(base_url)
    cached = _cache.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CATALOG_TTL:
        return list(cached[1])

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

    _cache[key] = (now, list(ids))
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
```

- [ ] **Step 4: Run tests and lint**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_zen_models.py && .venv/Scripts/ruff check src/avior_mediamanagement/zen_models.py tests/test_zen_models.py --select F,E9 --output-format concise`
Expected: 4 passed, ruff clean.

- [ ] **Step 5: Commit**

```text
feat(chat): resolve free Opencode fallback models from the live catalog
```

---

### Task 2: Expand the fallback endpoint and remember the winner

**Files:**
- Modify: `src/avior_mediamanagement/app.py` (module level near other helpers; `_chat_endpoints` around line 6117; `post_chat` around line 6320)
- Test: `tests/test_app.py`

**Interfaces:**
- Consumes: `zen_models.fetch_free_models`, `zen_models.fallback_candidates`, `zen_models.remember_success`; `AppConfig`, `ChatConfig`, `ChatEndpoint` from `config.py`.
- Produces: pure `chat_endpoints(config: AppConfig) -> list[dict[str, object]]` at module level; `_chat_endpoints()` delegates to it. Endpoint dicts keep the existing keys.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_app.py`:

```python
def test_auto_fallback_expands_into_free_model_endpoints(
    tmp_path: Path, monkeypatch
) -> None:
    """auto tries the first catalog model; a remembered winner comes first."""
    import yaml

    from avior_mediamanagement import zen_models
    from avior_mediamanagement.app import chat_endpoints
    from avior_mediamanagement.config import AppConfig

    monkeypatch.setattr(
        zen_models,
        "fetch_free_models",
        lambda base_url, api_key=None, timeout=10.0: ["big-pickle", "hy4-flash-free"],
    )
    zen_models._success.clear()
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["llm"]["chat"] = {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "api": "openai",
        "fallback": {
            "base_url": "https://opencode.ai/zen/v1",
            "model": "auto",
            "api": "openai",
            "api_key": "oc_sk-test",
        },
    }
    config = AppConfig.model_validate(data)

    endpoints = chat_endpoints(config)
    assert [entry["model"] for entry in endpoints] == [
        "gemini-2.5-flash",
        "big-pickle",
        "hy4-flash-free",
    ]
    assert all(
        entry["api_key"] == "oc_sk-test"
        for entry in endpoints[1:]
    )

    zen_models.remember_success("https://opencode.ai/zen/v1", "hy4-flash-free")
    endpoints = chat_endpoints(config)
    assert [entry["model"] for entry in endpoints] == [
        "gemini-2.5-flash",
        "hy4-flash-free",
        "big-pickle",
    ]


def test_an_explicit_fallback_keeps_its_model_first(
    tmp_path: Path, monkeypatch
) -> None:
    """Only auto rotates away from the configured model after a failure."""
    import yaml

    from avior_mediamanagement import zen_models
    from avior_mediamanagement.app import chat_endpoints
    from avior_mediamanagement.config import AppConfig

    monkeypatch.setattr(
        zen_models,
        "fetch_free_models",
        lambda base_url, api_key=None, timeout=10.0: ["big-pickle", "hy4-flash-free"],
    )
    zen_models._success.clear()
    zen_models.remember_success("https://opencode.ai/zen/v1", "big-pickle")
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["llm"]["chat"] = {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
        "api": "openai",
        "fallback": {
            "base_url": "https://opencode.ai/zen/v1",
            "model": "hy4-flash-free",
            "api": "openai",
            "api_key": "oc_sk-test",
        },
    }
    config = AppConfig.model_validate(data)

    assert [entry["model"] for entry in chat_endpoints(config)] == [
        "gemini-2.5-flash",
        "hy4-flash-free",
        "big-pickle",
    ]
```

- [ ] **Step 2: Confirm they fail**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_app.py -k "auto_fallback_expands or explicit_fallback_keeps"`
Expected: FAIL on import (`chat_endpoints` not defined).

- [ ] **Step 3: Extract and expand `chat_endpoints`**

In `app.py`, import the module next to the other imports:

```python
from . import zen_models
```

Add a module-level function (before `create_app`, e.g. next to the other module helpers around line 711) with the body of the old closure:

```python
def chat_endpoints(config: AppConfig) -> list[dict[str, object]]:
    """Configured chat endpoints: primary first, fallback candidates after it."""
    chat_config = config.llm.chat
    endpoints: list[dict[str, object]] = []
    primary = chat_config.primary() if chat_config is not None else None
    if primary is not None:
        endpoints.append(
            {
                "base_url": primary.base_url,
                "model": primary.model,
                "api": primary.api,
                "api_key": primary.api_key,
                "num_ctx": primary.num_ctx,
                "reasoning": primary.reasoning,
                "timeout_seconds": primary.timeout_seconds,
                "slow_timeout_seconds": primary.slow_timeout_seconds,
            }
        )
    elif config.llm.base_url and config.llm.model:
        endpoints.append(
            {"base_url": config.llm.base_url, "model": config.llm.model, "api": "openai"}
        )
    if chat_config is not None and chat_config.fallback is not None:
        fallback = chat_config.fallback
        template = {
            "base_url": fallback.base_url,
            "api": fallback.api,
            "api_key": fallback.api_key,
            "num_ctx": fallback.num_ctx,
            "reasoning": fallback.reasoning,
            "timeout_seconds": fallback.timeout_seconds,
            "slow_timeout_seconds": fallback.slow_timeout_seconds,
            "allow_queries": fallback.allow_queries,
        }
        if fallback.api == "openai":
            free = zen_models.fetch_free_models(
                fallback.base_url, fallback.api_key
            )
            candidates = zen_models.fallback_candidates(
                fallback.base_url, fallback.model, free
            )
            for model in candidates:
                endpoints.append({**template, "model": model})
        else:
            endpoints.append({**template, "model": fallback.model})
    elif config.llm.fallback_base_url and config.llm.fallback_model:
        endpoints.append(
            {
                "base_url": config.llm.fallback_base_url,
                "model": config.llm.fallback_model,
                "api": "openai",
            }
        )
    return endpoints
```

Replace the old closure body (lines 6117-6162) with:

```python
    def _chat_endpoints() -> list[dict[str, object]]:
        """Configured chat endpoints (primary, then fallback); empty if none."""
        return chat_endpoints(service.config)
```

- [ ] **Step 4: Remember a successful auto fallback model**

In `post_chat`, immediately after the `try/except` block that obtains `result` and before the "Every turn is archived" comment, insert:

```python
        if (
            chat_config is not None
            and chat_config.fallback is not None
            and chat_config.fallback.model == "auto"
        ):
            served = result.get("served_by")
            if (
                isinstance(served, Mapping)
                and served.get("base_url") == chat_config.fallback.base_url
                and isinstance(served.get("model"), str)
            ):
                zen_models.remember_success(
                    chat_config.fallback.base_url, served["model"]
                )
```

`Mapping` is already imported in `app.py` (`from typing import ... Mapping ...`).

- [ ] **Step 5: Run tests and lint**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_app.py -k "auto_fallback_expands or explicit_fallback_keeps or chat" && .venv/Scripts/ruff check src/avior_mediamanagement/app.py tests/test_app.py --select F,E9 --output-format concise`
Expected: the two new tests pass; ruff clean. The two known pre-existing `worker.complete` failures are not selected by this `-k`.

- [ ] **Step 6: Commit**

```text
feat(chat): try free fallback models in order and keep the working one
```

---

### Task 3: Documentation, final verification and push

**Files:**
- Modify: `README.md` (chat env table around line 202)
- Verify: `tests/test_zen_models.py`, `tests/test_app.py` selected tests, `tests/test_chat.py`, lint

- [ ] **Step 1: Document `auto`**

Replace the `LLM_CHAT_FALLBACK_MODEL` row of the README chat table with:

```text
| `LLM_CHAT_FALLBACK_MODEL` | unset | model of the second host; `auto` picks the first free tool-capable Chat-Completions model from the host's `/models` catalog | `qwen3:8b-iq3_m`, `auto` for `https://opencode.ai/zen/v1` |
```

Append after that table (before the next section):

```text
With `auto`, the first free model in the catalog answers first; once one answers, it stays first for later turns. With an explicitly configured model, that model is always tried first. When it fails (429, 5xx, timeout), the chat tries the other free models from the catalog in catalog order. A catalog that cannot be reached leaves the primary chat host as the only endpoint; an explicit fallback still works as before.
```

- [ ] **Step 2: Verify the touched behaviour**

Run:

```bash
PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_zen_models.py tests/test_chat.py tests/test_app.py -k "free or fallback or chat"
.venv/Scripts/ruff check src tests --select F,E9 --output-format concise
```

Expected: tests pass (the known pre-existing chat host-ordering failures in `tests/test_chat.py` were verified on clean HEAD earlier and are unrelated); ruff clean.

- [ ] **Step 3: Push**

Run: `git push`.

Report: deploy the app image only (no compose/config change); set the five `LLM_CHAT_FALLBACK_*` values as in the request with the real key; `auto` picks `big-pickle` first from the current catalog.

---

## Self-review

- Spec coverage: catalog filtering/order, `auto` vs explicit order, sticky, failure rotation via existing chat failover, catalog outage, tests, README, no new env vars — all mapped to Tasks 1-3.
- Placeholder scan: no TBD/TODO; all code steps contain complete snippets and exact commands.
- Type consistency: `fetch_free_models`, `fallback_candidates`, `remember_success`, `remembered_model`, `chat_endpoints` are used with identical names/signatures in producing and consuming tasks.
