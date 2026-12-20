# Automatic Opencode free-model fallback for the chat — design

Date: 2026-12-20
Status: architecture approved by the user (including the corrected selection order)

## Goal

The configured primary chat host (a free Google model) stays first. The second
endpoint can use one of Opencode Zen's free models. With
`LLM_CHAT_FALLBACK_MODEL=auto` the app picks the **first** eligible free model
from the live catalog; with any other value the configured model is tried first.
If the first fallback model fails, the next free model is tried automatically,
using the failover already built into `chat.py`.

## User decisions

- Sticky after success: once a model answered, keep it first for later turns.
- Selection order (correction from the user):
  - `auto` → first eligible free model in catalog order is the initial choice.
  - explicit model → that model is always the first attempt; other free catalog
    models are only tried after it fails.
- Only the fallback changes; the primary host and all other chat settings stay.

## Verified facts

- `config.py:505-510,947-977` already builds `llm.chat.fallback` from all
  `LLM_CHAT_FALLBACK_*` env vars; `compose.yaml:71-82` already passes every one
  of them into the app container. No new env var or compose entry is needed.
- `chat.py:1215-1280` already tries endpoints in order (short budget across all,
  then long budget) and moves on after `HTTPError`/`HTTPStatusError` and
  timeouts; `served_by` (`chat.py:1327`) names the endpoint that answered.
- `app.py:6117-6162` builds the endpoint list (primary, then fallback);
  `post_chat` (`app.py:6254-6330`) calls `chat_module.chat` and archives
  `served_by`.
- `GET https://opencode.ai/zen/v1/models` is public and returned 144 models on
  2026-12-20. `auto` is **not** a model id there. Ten models have zero-cost
  text input/output; eight are chat models with tool support and
  `recommended_api: chat-completions`, e.g. `big-pickle` (first in catalog
  order), `hy4-flash-free`, `mimo-v2.6-flash-free`, `deepseek-v4.1-flash-free`,
  `iceman-free`, `nemotron-3.5-lightning-free`,
  `nemotron-3.5-super-vl-free`, `flint-v1.1-free`. Models with
  `recommended_api: responses` are excluded: the chat posts to
  `/chat/completions`.
- `avior-dedup` already reads public Opencode model catalogs for its own LLM
  fallback (`llm_genre.py:36,105-177`); this reuses the pattern, not the code.

## Architecture

### New module `src/avior_mediamanagement/zen_models.py`

- `fetch_free_models(base_url: str, api_key: str | None, timeout: float = 10) -> list[str]`
  - GET `base_url.rstrip("/") + "/models"` with an optional bearer token and a
    short timeout.
  - Keep entries where `type == "chat"`,
    `capabilities.tools.supported is True`,
    `recommended_api == "chat-completions"`, and both
    `cost.text.input.price` and `cost.text.output.price` are `0`.
  - Return ids in **catalog order** (no scoring/re-sorting).
  - Cache per base URL for 600 seconds; a failed or empty fetch returns `[]`.
- `fallback_candidates(base_url, configured_model, free_models, remembered) -> list[str]`
  - `configured_model == "auto"`: candidates = `free_models`; if `remembered`
    is in them, move it to the front (sticky success).
  - any other value: candidates = `[configured_model]` followed by the free
    ids except that model; no sticky reorder (the configured model is the
    contract).
- `remember_success(base_url: str, model: str)` / `remembered_model(base_url: str) -> str | None`
  - process-local dict, no disk state; a restart re-picks the first free model.

### App wiring (no change to `config.py` / `compose.yaml`)

- `_chat_endpoints()` (`app.py:6117`): when the fallback has
  `model == "auto"` (or when an explicit model is configured), call
  `fetch_free_models(fallback.base_url, fallback.api_key)` and expand the
  single fallback entry into one endpoint dict per candidate, all sharing the
  configured `base_url`, `api`, key, timeouts, reasoning and `allow_queries`.
  For `auto`, if the catalog yields nothing, append **no** fallback endpoint
  (the primary still answers). For an explicit model, always keep at least that
  one endpoint even if the catalog is down.
- `post_chat` (`app.py:6254`): after a successful `chat_module.chat`, if the
  fallback is configured with `auto` and `served_by.base_url` equals its base
  URL, call `remember_success(base_url, served_by.model)`.
- No change to `chat.py`: it already handles the retry and reports `served_by`.

### Error handling and edge cases

- Catalog unreachable/empty: `auto` leaves the primary only (no crash);
  explicit model still works exactly as before.
- 429/5xx/timeout from a candidate: `chat.py` moves to the next endpoint;
  every candidate carries the operator's configured timeouts.
- An authenticated `/models` request is optional: Zen's catalog is public;
  the chat-completions request still sends the configured bearer token.
- The example key in the request (`oc_sk...`) is incomplete, so an authenticated
  live chat call cannot be tested from here; catalog selection is testable.
- The first `auto` choice is the catalog's first eligible id, not a quality
  ranking; `sticky` then keeps whatever actually answered.

## Testing

- `tests/test_zen_models.py` (new, mocked httpx responses, no live network):
  - parses a small catalog fixture and returns zero-cost tool/chat-completions
    models in catalog order, skipping priced and `responses`-only models;
  - `auto` candidates start with the first catalog id and move a remembered
    model to the front;
  - explicit model is first and its duplicates are not added even when it is
    itself a free model;
  - an unreachable `/models` yields no free models and an explicit candidate
    list of exactly one.
- `tests/test_app.py`: with a fake fallback ChatConfig (`model="auto"`),
  `_chat_endpoints`/the chat route expands to several endpoints with the same
  base URL and distinct models; a successful `served_by` updates the remembered
  model.
- Existing chat tests (`tests/test_chat.py`) still pass unchanged — no changes
  to `chat.py`.
- `README.md`: document `auto` for `LLM_CHAT_FALLBACK_MODEL`, the first-free
  choice, the failure rotation, and that the existing env vars suffice.

## Out of scope

No change to the primary chat host, no new env vars, no persistence of the
remembered model across restarts, no auto-selection for the legacy
`OLLAMA_MODEL_FALLBACK` pair, no changes to `chat.py` retry logic.
