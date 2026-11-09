# DVBViewer Media Server Timer Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Build a Docker web application that scans all EPG events on configured HD channels, evaluates configurable film and library-quality rules, and automatically reconciles a bounded, redundant set of DVBViewer Media Server timers.

**Architecture:** FastAPI owns configuration, EPG ingestion, movie-library inspection, deterministic/optional LLM classification, timer planning, and timer reconciliation. A Vue 3/Vuetify GUI edits configuration and displays decisions and timer state; it is not an approval gate. SQLite persists the timer ownership registry and reconciliation journal.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, PyYAML, HTTPX, SQLite, ffprobe, Vue 3, Vite, Vuetify, Docker Compose.

## Global Constraints

- Scan `/media/tv` and configured paths under `/media/transcoded` recursively for `.mkv` files; the host bind mount is `/mnt/user/media:/media`, never `/mnt/disk*`.
- Only configured channel IDs are eligible; the initial channel group is `HD`.
- The application does not use or modify DVBViewer saved EPG searches.
- Parse only the current `.log` format; a missing or legacy-format log on a matched `.mkv` triggers a refresh recording.
- A positive error count in a matched movie's current-format `.log` forces a re-record.
- Existing-file quality dimensions are errors, resolution, audio format, and ffprobe duration. Unknown prospective EPG quality is never treated as better.
- Timer creation/edit/deletion is automatic only after reconciliation rules pass; manual timers and legacy search timers are never edited or deleted.
- `max_open_timers_per_movie` is required and limits concurrent/future timers; spread chosen airings across service dates first.
- The GUI reports decisions and uncertainty but does not require per-event approval.
- LLM classification is optional, confidence-gated, and cannot call timer APIs or invent technical metadata.

---

## File map

Create the following files in the currently empty `C:/repos/Avior-Mediamanagement` application tree:

```text
pyproject.toml
config.example.yaml
compose.yaml
Dockerfile
src/avior_mediamanagement/__init__.py
src/avior_mediamanagement/domain.py
src/avior_mediamanagement/config.py
src/avior_mediamanagement/dvbms.py
src/avior_mediamanagement/log_metadata.py
src/avior_mediamanagement/library.py
src/avior_mediamanagement/rules.py
src/avior_mediamanagement/planner.py
src/avior_mediamanagement/registry.py
src/avior_mediamanagement/reconcile.py
src/avior_mediamanagement/app.py
frontend/package.json
frontend/vite.config.ts
frontend/src/main.ts
frontend/src/App.vue
frontend/src/api.ts
frontend/src/types.ts
tests/test_config.py
tests/test_dvbms.py
tests/test_log_metadata.py
tests/test_library.py
tests/test_rules.py
tests/test_planner.py
tests/test_registry.py
tests/test_reconcile.py
tests/test_app.py
README.md
```

`domain.py` owns shared immutable records. `config.py` validates YAML and secret sources. `dvbms.py` owns XML/API transport. `log_metadata.py` and `library.py` own current-log parsing and ffprobe. `rules.py` evaluates deterministic EPG rules and an optional LLM classifier. `planner.py` produces an idempotent desired timer set per canonical movie. `registry.py` stores managed timer ownership and operation intents. `reconcile.py` performs safe add/edit/delete operations. `app.py` exposes FastAPI endpoints and the periodic reconciliation task. Vue renders configuration, scan health, decision reasons, and managed timers.

## Task 1: Configuration and domain model

**Files:** Create `pyproject.toml`, `config.example.yaml`, `src/avior_mediamanagement/domain.py`, `src/avior_mediamanagement/config.py`, and `tests/test_config.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class Channel:
    channel_id: str
    epg_id: str
    name: str

@dataclass(frozen=True)
class EpgEvent:
    channel_id: str
    epg_id: str
    event_id: str | None
    pdc: str | None
    start: datetime
    stop: datetime
    title: str
    subtitle: str
    description: str
    content_code: int | None
    technical_tags: tuple[str, ...]
    channel_name: str

@dataclass(frozen=True)
class Decision:
    event: EpgEvent
    movie_key: str | None
    action: str
    reason: str
    confidence: float | None = None

@dataclass(frozen=True)
class TimerRecord:
    timer_id: str
    guid: str | None
    channel_id: str
    event_id: str | None
    pdc: str | None
    start: datetime
    stop: datetime
    title: str
    source: str | None
    recording: bool

@dataclass(frozen=True)
class TimerOptions:
    pre_minutes: int
    post_minutes: int
    folder: str
    recording_format: int
    priority: int
    after_process: str | None
```

`config.py` defines these validated application settings:

```python
class ServerConfig(BaseModel):
    base_url: str
    username: str | None
    password: SecretStr | None

class MediaConfig(BaseModel):
    search_paths: tuple[str, ...]  # absolute paths under /media only

class ChannelConfig(BaseModel):
    channel_id: str
    epg_id: str
    name: str

class RuleCondition(BaseModel):
    field: Literal["title", "subtitle", "description", "content_code", "channel_id", "start"]
    operator: Literal["equals", "contains", "regex", "at_least", "at_most"]
    value: str

class FilmRuleConfig(BaseModel):
    id: str
    decision: Literal["include", "exclude"]
    mode: Literal["all", "any"]
    conditions: tuple[RuleCondition, ...]
    enabled: bool

class QualityConfig(BaseModel):
    duration_tolerance_percent: int
    resolution_min_improvement_percent: int
    audio_accuracy: Literal["low", "medium", "high"]

class TimerConfig(BaseModel):
    max_open_timers_per_movie: int
    pre_minutes: int
    post_minutes: int
    recording_folder: str
    recording_format: Literal[0, 1, 2]
    priority: int
    after_process: str | None
    reconciliation_interval_seconds: int

class LlmConfig(BaseModel):
    enabled: bool
    base_url: str | None
    model: str | None
    minimum_confidence: float | None
```

- [ ] Add the Python package metadata for Python 3.12 with FastAPI, Pydantic, PyYAML, HTTPX, `uvicorn[standard]`, and pytest as a development test dependency.
- [ ] Write `tests/test_config.py` first. Assert that a valid YAML config loads channel IDs, `/media/tv`, `/media/transcoded`, and `max_open_timers_per_movie`; assert that missing required thresholds, duplicate channel IDs, zero/negative timer caps, and unsafe media roots fail with actionable validation errors.
- [ ] Run `python -m pytest tests/test_config.py -q`; confirm the new imports/functions are missing before implementation.
- [ ] Implement immutable domain records and `load_config(path, environ)` with fail-closed validation. Keep API credentials in environment variables, not the YAML file. Do not provide default film rules or a default timer cap; an empty/unconfigured rule set must schedule nothing.
- [ ] Run `python -m pytest tests/test_config.py -q`; require all validation and fail-closed assertions to pass.

## Task 2: DVBMS channel, EPG, and timer API client

**Files:** Create `src/avior_mediamanagement/dvbms.py` and `tests/test_dvbms.py`.

**Interfaces:**

```python
class DvbmsClient:
    async def get_channels(self, group: str) -> list[Channel]: ...
    async def get_epg(self, channel: Channel) -> list[EpgEvent]: ...
    async def get_timers(self) -> list[TimerRecord]: ...
    async def add_timer(self, event: EpgEvent, options: TimerOptions) -> None: ...
    async def edit_timer(self, timer_id: str, event: EpgEvent, options: TimerOptions) -> None: ...
    async def delete_timer(self, timer_id: str) -> None: ...
```

- [ ] Create XML fixtures based on `getchannelsxml`, `epg`, and `timerlist` responses. Include duplicate channel rows with the same ID, EPG entries before and after the current time, one event with PDC/EventID, one without, a timer with a GUID and a process-local ID, and escaped German text.
- [ ] Test that `get_epg(channel)` requests `/api/epg.html?lvl=2&channel=<epg_id>` without app-imposed start/end limits and parses every programme returned, including past events. Assert correct channel/EPG IDs, Unicode text, event times, and identity.
- [ ] Run `python -m pytest tests/test_dvbms.py -q`; confirm failing parser/client assertions.
- [ ] Implement XML parsing and asynchronous HTTP methods. Fetch the full available EPG per configured channel without a date window, parse all programme entries, and leave past-event filtering to timer planning. Fetch the timer list immediately before edits/deletes. Never send credentials in URL query parameters. Use bounded timeouts and typed errors.
- [ ] Add mutation tests that assert the exact timeradd/edit/delete request parameters are formed but route them only to the fake transport; never mutate the live DVBMS while testing.
- [ ] Run `python -m pytest tests/test_dvbms.py -q` and require all tests to pass.

## Task 3: Current log parsing and movie library inspection

**Files:** `src/avior_mediamanagement/log_metadata.py`, `src/avior_mediamanagement/library.py`, `tests/test_log_metadata.py`, and `tests/test_library.py`; use `movie_metadata.metadata.extract_txt_metadata` from the pinned shared `movie_nfo_lib` dependency.

**Interfaces:**

```python
@dataclass(frozen=True)
class RecordingMetadata:
    event_id: str | None
    pdc: str | None
    timer_name: str
    timer_duration_seconds: int | None
    errors: int | None  # zero when a complete valid current-format log omits Errors; None for invalid/incomplete metadata
    video_log_lines: tuple[str, ...]
    audio_log_lines: tuple[str, ...]

@dataclass(frozen=True)
class MovieFile:
    path: Path
    canonical_key: str
    aliases: tuple[str, ...]
    year: int | None
    log_status: str
    metadata: RecordingMetadata | None
    duration_seconds: float | None
    width: int | None
    height: int | None
    audio_codecs: tuple[str, ...]
    audio_channels: tuple[int, ...]
    info_line: str | None
    txt_duration_minutes: int | None  # shared extractor's runtime in minutes
    probe_error: str | None

@dataclass(frozen=True)
class LibraryIndex:
    movies: tuple[MovieFile, ...]
    by_canonical_key: Mapping[str, tuple[MovieFile, ...]]
    scan_errors: tuple[str, ...]

class MovieIndexCache:
    def get(self, path: Path, fingerprint: str) -> MovieFile | None: ...
    def put(self, path: Path, fingerprint: str, movie: MovieFile) -> None: ...

def parse_current_log(text: str) -> RecordingMetadata | None: ...
def inspect_movie(path: Path, ffprobe: str = "ffprobe", timeout_seconds: int = 30) -> MovieFile: ...
def scan_library(roots: Sequence[Path], cache: MovieIndexCache) -> LibraryIndex: ...
```

- [x] Add current-format `.log` fixtures with positive/omitted `Errors:` lines, AVIOR-Go output, an old-format log, and malformed/truncated cases. Current-format logs provide quality facts only; the shared extractor's legacy `.log` fallback is identity-only.
- [x] Test `.txt`/`.nfo` title aliases and shared extraction of `Title`, `Info`, release year, and `Duration` in minutes, including the user's `Ach Egon` sample fields.
- [x] Test recursive nested `.mkv` discovery, sidecars, non-MKV exclusion, inaccessible roots, and avior-go's `Title - Info` filename plus year-collision suffix.
- [x] Test cache invalidation when media or sidecars change, and invalidate pre-identity cache rows when the index format changes.
- [x] Test ffprobe parsing, timeout, subprocess failure, and invalid JSON as unknown/error, never as good quality.
- [x] Run the Python suite; current full result: 71 passed.
- [x] Use the shared extractor for `.txt`/`.log` identity fields, preserve the current-format-only `.log` quality parser, probe media with the specified ffprobe entries, and keep media read-only.
- [x] Persist the movie index under `/state`, fingerprint media plus `.log/.txt/.nfo`, and reparse when a sidecar or index format changes.
- [x] Run focused tests and the full suite.

## Task 4: EPG rules, movie grouping, and backup timer planner

**Files:** Create `src/avior_mediamanagement/rules.py`, `src/avior_mediamanagement/planner.py`, and `tests/test_rules.py`, `tests/test_planner.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class ClassificationResult:
    include: bool | None
    confidence: float
    explanation: str
    source_fields: tuple[str, ...]
    rule_id: str | None = None

class Classifier(Protocol):
    async def classify(self, event: EpgEvent, rules: Sequence[FilmRuleConfig]) -> ClassificationResult: ...

@dataclass(frozen=True)
class TimerIntent:
    event_key: str
    movie_key: str
    action: str  # add, edit, keep, skip, unresolved
    event: EpgEvent | None
    timer_id: str | None
    reason: str

@dataclass(frozen=True)
class DesiredTimerSet:
    intents: tuple[TimerIntent, ...]
    decisions: tuple[Decision, ...]

async def classify_event(event: EpgEvent, rules: Sequence[FilmRuleConfig], llm: Classifier | None, llm_min_confidence: float) -> Decision: ...
def canonical_movie_key(event: EpgEvent) -> str | None: ...
def plan_movie_timers(events: Sequence[Decision], library: LibraryIndex, timers: Sequence[TimerRecord], channels: Sequence[Channel], timer_config: TimerConfig, quality_config: QualityConfig, now: datetime) -> DesiredTimerSet: ...
```

- [x] Test deterministic film rules, EPG fields, LLM confidence gating, and malformed classifier outputs.
- [x] Test matching requires consistent title, Info line, release year, and TXT runtime within the configured tolerance; missing/conflicting identity metadata yields unresolved, while a known different release year is a separate movie.
- [x] Test positive-error/outdated-log refresh, quality evidence, and unknown quality behavior after identity confirmation.
- [x] Test per-movie cap, distinct service dates, external timers, completed attempts, and replacement behavior.
- [x] Run rule/planner tests and the full suite.
- [x] Implement deterministic rules first and keep LLM access restricted to EPG classification evidence; no timer operations or invented quality facts.
- [x] Build canonical movie groups from title and shared Info-line release year; require sidecar corroboration and make ambiguous matches non-schedulable.
- [x] Implement the date-spread backup planner and verify focused and integration tests.

## Task 5: Durable registry and timer reconciliation

**Files:** Create `src/avior_mediamanagement/registry.py`, `src/avior_mediamanagement/reconcile.py`, and `tests/test_registry.py`, `tests/test_reconcile.py`.

**Interfaces:**

```python
@dataclass(frozen=True)
class ManagedTimer:
    event_key: str
    movie_key: str
    timer_signature: str
    timer_guid: str | None
    timer_id: str | None
    event_aliases: tuple[str, ...]
    status: str  # pending, active, obsolete, completed

@dataclass(frozen=True)
class TimerOperation:
    operation_id: str
    event_key: str
    action: str  # add, edit, delete
    payload_json: str
    status: str  # pending, committed, failed

@dataclass(frozen=True)
class ReconcileReport:
    added: int
    edited: int
    deleted: int
    skipped: int
    conflicts: tuple[str, ...]

class TimerRegistry:
    def load_managed_timers(self) -> list[ManagedTimer]: ...
    def record_pending(self, operation: TimerOperation) -> None: ...
    def commit_operation(self, operation_id: str, timer: TimerRecord | None) -> None: ...
    def mark_obsolete(self, event_key: str) -> None: ...

async def reconcile_timers(client: DvbmsClient, registry: TimerRegistry, desired: DesiredTimerSet) -> ReconcileReport: ...
```

- [ ] Write SQLite schema tests for persistent event identity, old EPG ID/PDC aliases, timer signatures, API ID/GUID, operation intent, and reconciliation outcome.
- [ ] Write fake-DVBMS reconciliation tests for unchanged EPG (no second add), shifted start time/event ID (edit owned timer), replaced EPG candidate (add/verify then remove obsolete managed timer), valid `.mkv` appearing (remove surplus managed backups), and server restart with changed numeric timer IDs (rebind from fresh timer list).
- [ ] Assert manual timers and legacy `Source=Search:…` timers are never edited/deleted. An unrelated timer for the exact same current event suppresses a duplicate add but is not adopted for deletion.
- [ ] Test API timeout/partial failure: persist intent before mutation; after restart, inspect live timer list and resume safely without adding a duplicate. If ownership cannot be proven, do not delete.
- [ ] Run `python -m pytest tests/test_registry.py tests/test_reconcile.py -q`; confirm failure before implementing.
- [ ] Implement a persistent SQLite registry under `/state`, an event fingerprint that survives EPG ID/PDC changes, a journaled reconciliation cycle, and safe `timeradd`/`timeredit`/`timerdelete` operations. Always refresh timer IDs from the live list before mutation.
- [ ] Run focused tests; require all idempotency, ownership, and recovery tests to pass.

## Task 6: FastAPI service and Vue GUI

**Files:** Create `src/avior_mediamanagement/app.py`, `avior.py`, `avior_filename.py`, `frontend/package.json`, `frontend/vite.config.ts`, `frontend/src/main.ts`, `frontend/src/App.vue`, `frontend/src/api.ts`, `frontend/src/config.ts`, `frontend/src/time.ts`, `frontend/src/timerPolicy.ts`, `frontend/src/types.ts`, `frontend/src/components/TimerTable.vue`, and backend/frontend tests.

**Interfaces:**

```text
GET  /api/status        -> server/config/last-run and timer counts
GET  /api/channels      -> live HD channel list plus configured state
GET  /api/decisions     -> per-event include/skip/duplicate/quality explanation
GET  /api/timers        -> managed timers and reconciliation status
GET  /api/config        -> current validated config, secrets redacted
PUT  /api/config        -> validate then atomically persist config and re-run reconciliation
GET  /api/history       -> recent timer operation outcomes without payloads
```

- [x] Test FastAPI endpoints against injected fakes, including Mongo exclusion retrieval/failure, exact filename reconstruction, fail-closed duplicate identity, redacted credentials, and recent operation history.
- [x] Implement a FastAPI lifespan task that fetches a complete EPG snapshot for each configured channel immediately and at each reconciliation interval, then computes the desired timer set. Use a single-flight lock; shutdown must cancel and await the task cleanly.
- [x] Implement the GUI with connection status for DVBMS and Avior MongoDB, editable Mongo URL/database/timeout, all existing policy editors, per-movie cap/date coverage, and no per-event approval buttons.
- [x] Add typed frontend API responses and visible refresh/configuration errors; identify LLM-derived decisions separately from deterministic rules.
- [x] Run Python app tests, frontend tests, and `npm run build` from `frontend/`.

## Task 7: Container deployment, operational docs, and end-to-end smoke

**Files:** Create `Dockerfile`, `compose.yaml`, and `README.md`; update the `config.example.yaml` created in Task 1.

- [x] Build a multi-stage image: Node/Vite builds the UI into the Python package's `static/` directory; Python 3.12 runtime installs `movie-metadata` from private tag `v1.0.77` using a BuildKit-only GitHub token secret, plus ffprobe and timezone data, then serves FastAPI on port 8080.
- [x] Configure Compose for Komodo: read-only `/mnt/user/media`, persisted config/state, configurable host port, server/LLM environment secrets, and the `movie_nfo_lib` GitHub token as a BuildKit-only secret. The Avior MongoDB URL is configurable; read failures block timer mutations.
- [x] Document initial setup, HD channel whitelist, film rules, scan roots, quality policy, timer cap/defaults, timezone, DVBMS/MongoDB connectivity, and automatic reconciliation behavior without per-event approval.
- [ ] Run Python tests with `PYTHONPATH="src;C:/repos/movie_nfo_lib" python -m pytest -v`, frontend tests/build, and `docker build --secret id=movie_nfo_lib_token,env=GIT_TOKEN -t avior-mediamanagement .`. Python (88 passed) and frontend (9 passed; build succeeded) checks passed; Docker Desktop startup timed out, the Linux-engine named pipe is absent, and Podman/Buildah are unavailable.
- [x] Run the fake-DVBMS integration smoke with a temporary media tree and current-format positive-error log: verify a capped date-spread timer, changed EPG time/PDC edit, no duplicate add, and an untouched manual timer.
- [x] Start the app in a browser against the fake server; verify scan health, per-movie cap/date coverage, decisions, timer outcomes, and history. Close the browser after inspection.

## Spec coverage checklist

- Full EPG and configured HD channels: Tasks 1–2 and 6.
- Configurable film rules and optional confidence-gated LLM: Tasks 1 and 4.
- Recursive `/media/tv` and `/media/transcoded` `.mkv` inventory, current log only, ffprobe quality: Task 3.
- Error-forced refresh, quality comparison, canonical movie matching, and date-spread per-film cap: Task 4.
- Idempotent add/edit/delete, obsolete timer removal, timer ownership, and preservation of manual/legacy timers: Task 5.
- Automatic GUI/status, Komodo Docker deployment, and no array-disk access: Tasks 6–7.
