# Global Library Metadata Index Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a persistent background metadata index so global Media Library filters and sort orders cover the full indexed library without synchronously parsing sidecars per search.

**Architecture:** Keep `library-index.json` as the fast source of file identity, names, filename year and video mtimes. Add a SQLite index for values derived from `.txt`/`.log` or other file metadata; on startup, restore matching metadata rows from SQLite without reading or statting media files. Populate missing/stale rows asynchronously in bounded batches only after a full reconciliation with `scan_library=true` or an explicit Media Library rescan. Query code combines the two indexes before filtering, sorting and paging; the UI distinguishes active enrichment from work pending until an allowed scan.

**Tech Stack:** Python 3.12, SQLite, FastAPI/asyncio, Vue 3/Vuetify, pytest, Vitest.

## Global Constraints

- Video-file mtime is the selected invalidation key; a `.txt` or `.log` change alone does not re-index that row.
- Reuse the repository's existing `.txt`, `.log`, year, duration and genre parsers; do not duplicate parsing rules.
- Ratings and watch status remain per-user lookups through the existing marks/works stores.
- Background sidecar IO must not block FastAPI's event loop or library-search responses.
- Use one long-lived worker task; an in-flight batch finishes before it switches to the newest snapshot, so cancelled `asyncio.to_thread` calls cannot overlap SQLite writes.
- Bulk reads and stale-path cleanup must handle SQLite's parameter limit by chunking or a temporary table.
- Keep missing/unreadable metadata as NULL; one bad sidecar must not abort the backfill.
- At startup, restore metadata rows read-only; sidecar IO is allowed only after a full reconciliation with `scan_library=true` or an explicit Media Library rescan.
- Do not report a metadata-filter count as complete while its required index rows are still pending.
- Test commands run from `C:/repos/DVBviewer_timer`; Python tests use `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest`.

---

### Task 1: Persistent metadata store

**Files:**
- Create: `src/avior_mediamanagement/library_metadata.py`
- Test: `tests/test_library_metadata.py`

**Interfaces:**
- `LibraryMetadataIndex(path: Path)` creates/opens the SQLite store.
- `get(path: str, video_mtime: float) -> dict[str, object] | None` returns one row only when its saved mtime matches the current video mtime.
- `get_many(paths: Sequence[tuple[str, float]]) -> dict[str, dict[str, object]]` bulk-loads metadata matching the supplied path/mtime pairs for API filtering without N individual reads.
- `upsert_batch(rows: Sequence[Mapping[str, object]]) -> None` commits a batch atomically.
- `remove_missing(paths: Collection[str]) -> int` removes records no longer in the live library.

- [x] Write tests first for new rows, upsert replacing a changed video mtime, persistent reads after reopening the database, NULL metadata, Info-line persistence, batch rollback on failure, and deleting stale paths.
- [x] Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata.py`; confirm the missing store API causes the expected failures.
- [x] Implement the SQLite table and methods with a unique video-path key, `video_mtime`, nullable derived columns including the source `info_line`, and explicit batch transactions.
- [x] Re-run the focused tests; verify all rows survive close/reopen and path replacement does not leave duplicate records.
- [x] Include the persistent store and tests in the final integrated commit through the eval `commit` namespace.

### Task 2: Resumable background enrichment

**Files:**
- Modify: `src/avior_mediamanagement/app.py`
- Create: `src/avior_mediamanagement/library_metadata_worker.py`
- Modify: `src/avior_mediamanagement/library.py` to expose its cached sidecar fields
- Test: `tests/test_library_metadata_worker.py`

**Interfaces:**
- A worker receives the current `LibraryIndex`, `LibraryMetadataIndex`, and a batch size; it extracts the derived fields for one batch at a time.
- The service owns one long-lived worker task, started at lifespan startup. Startup restores matching SQLite rows without sidecar IO; only a full library scan or explicit Media Library rescan queues enrichment. A newer scan replaces the pending snapshot; the active batch finishes before the worker switches to it. Shutdown waits for the active batch and worker to stop.
- A bounded read helper returns recorded date, sidecar-year fallback, source Info line, derived genre, duration, resolution, audio layout, error count and log status for one `MovieFile` using existing parsers.

- [x] Write tests for metadata extraction precedence (`.txt` Date/Time, then Created, then `.log` date), sidecar-year and Info-line extraction, and NULL values when sidecars are absent.
- [x] Write async worker tests showing batches persist before completion, cancellation leaves resumable progress, a restart skips rows with matching video mtime, changed video mtime is reprocessed, and API-loop heartbeat continues while the worker performs blocking reads.
- [x] Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata_worker.py`; verify the tests fail before implementation.
- [x] Restore matching rows from SQLite at startup without sidecar IO; leave missing rows pending. Queue enrichment only after a full scan or explicit rescan. Read/write batches through `asyncio.to_thread`, check video mtime before each read, persist NULL for missing data, and persist the row's checked mtime even when no date is found.
- [x] Do not re-read solely because `.txt`/`.log` mtime changed; document that the video mtime is the approved invalidator.
- [x] On scan replacement, process only paths in the newest snapshot and remove stale index rows after the new path set is committed.
- [x] Run focused worker and app lifecycle tests; verify startup performs no sidecar extraction, while a later full scan/rescan resumes pending rows and refreshes changed video mtimes.
- [x] Include the worker and tests in the final integrated commit through the eval `commit` namespace.

### Task 3: Exact full-library filtering and sorting

**Files:**
- Modify: `src/avior_mediamanagement/app.py`
- Modify: `src/avior_mediamanagement/procedures.py`
- Modify: `tests/test_app.py`
- Modify: `tests/test_library_search.py`

**Interfaces:**
- `GET /api/library` joins each candidate with its current metadata-index row before applying global filters, counts and sort order.
- The API response includes metadata-index progress/completeness and distinguishes partial totals from exact totals.
- `recorded_at`, genre and source Info line, duration, sidecar-year fallback and log-backed sort fields use indexed metadata; filename year, name/path and `dm:` continue to use existing index fields; mark status stays account-specific.

- [x] Add regression tests with more than 500 candidates where a match after the old cap must be counted and returned; add sort tests proving the recorded/duration/genre order is global across pages.
- [x] Add API tests proving a pending metadata index marks counts partial, then exact after completion; preserve filters, name query, mark status and ordinary pagination together.
- [x] Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_search.py tests/test_app.py`; observe the cap-related regression fail before the query change.
- [x] Combine the stored metadata with library candidates before filtering; calculate exact totals and ordered page windows from the full match set. Remove the first-500 metadata-filter cap and old quality-sort cap for fields now fully indexed.
- [x] Re-run the focused backend tests and existing library sorting/filter tests; verify missing values remain last and filter counts include rows beyond 500.
- [x] Include the query integration and tests in the final integrated commit through the eval `commit` namespace.

### Task 4: Search progress, documentation and end-to-end verification

**Files:**
- Modify: `frontend/src/App.vue`
- Modify: `frontend/src/types.ts`
- Modify: `README.md`
- Test: `frontend/src/api.test.ts` or a focused new view-model test if progress mapping requires behavior

**Interfaces:**
- `LibraryResponse` carries metadata indexing progress/completeness.
- The Search everywhere area shows active processed/total progress while enrichment runs and a pending message when a trigger is required; filtered counts stay partial until the index is complete.
- The existing Media Library and Search everywhere filter names continue to say Recorded from/to and use the exact indexed dates.

- [x] Add a focused test for mapping metadata progress and ensuring the UI state differentiates incomplete from complete counts.
- [x] Run `npm test -- src/metadataIndexPresentation.test.ts` from `frontend/`; observe the missing helper before implementation and verify the progress-state assertions pass afterward.
- [x] Add typed response fields and render a compact progress indicator plus partial-count message; do not block filters while indexing runs.
- [x] Update README's global-search section to describe the fields, full-result semantics, progress indication, video-mtime invalidation rule and sidecar-only change limitation.
- [x] Run `npx vue-tsc --noEmit`, `npm test`, and `npm run build` from `frontend/`.
- [x] Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata.py tests/test_library_metadata_worker.py tests/test_library_search.py tests/test_app.py`.
- [x] Commit the UI and documentation through the eval `commit` namespace; push the finished branch with `git push`.

### Task 5: Gate metadata enrichment on full scans or rescans

**Files:**
- Modify: `src/avior_mediamanagement/app.py`
- Modify: `src/avior_mediamanagement/library_metadata_worker.py`
- Modify: `frontend/src/types.ts`, `frontend/src/metadataIndexPresentation.ts`, and `frontend/src/App.vue`
- Modify: `README.md` and `docs/search.md`
- Test: `tests/test_library_metadata_worker.py`, `tests/test_app.py`, and `frontend/src/metadataIndexPresentation.test.ts`

**Interfaces:**
- `LibraryMetadataWorker.restore_library(library: LibraryIndex)` loads only matching rows from `LibraryMetadataIndex`; it does not stat video paths, read sidecars, write rows, or delete stale rows.
- `LibraryMetadataWorker.set_library(library: LibraryIndex)` remains the enrichment trigger; production callers are full reconciliation with `scan_library=true` and explicit Media Library rescan only.
- `metadata_index` exposes whether enrichment is active or pending so the UI does not show a moving progress bar while waiting for an allowed scan.

- [x] **Step 1: Write a failing worker test.** Add `test_restoring_library_waits_for_scan_before_extracting` to `tests/test_library_metadata_worker.py`. Create one video and a worker with an extractor that records calls; queue a restore-only snapshot and start the worker. Assert no extractor call, incomplete progress, and pending state. Then call `set_library`, wait for completion, and assert exactly one extraction.
- [x] **Step 2: Run the worker test and confirm the expected failure.** Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata_worker.py::test_restoring_library_waits_for_scan_before_extracting`; expect failure because restore-only queueing is not implemented.
- [x] **Step 3: Write a failing app lifecycle test.** Add `test_app_start_keeps_missing_metadata_pending_until_rescan` to `tests/test_app.py`. Persist a library snapshot and matching metadata row, recreate the app with that state, instrument the worker extractor, enter lifespan, and assert cached metadata is restored with zero extractor calls. Also assert a non-scan reconciliation leaves missing rows pending until `/api/library/rescan` queues them.
- [x] **Step 4: Run the app lifecycle test and confirm it fails on startup extraction.** Run `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_app.py::test_app_start_keeps_missing_metadata_pending_until_rescan`; expect the old startup queue to process a missing row.
- [x] **Step 5: Implement restore-only worker mode and scan-gated enrichment.** Replace the constructor's startup `set_library(last_library)` call with `restore_library(last_library)`. The worker restores matching SQLite rows and stops before `read_movie_metadata`, `upsert_batch`, or `remove_missing`; full scan and rescan callers continue using `set_library`.
- [x] **Step 6: Expose active and pending state.** Add typed `running` and `pending` fields to `metadata_index`; render progress only while running, and render a waiting-for-full-run-or-rescan message for pending work. Add focused presentation tests for both states and for completion.
- [x] **Step 7: Document the trigger rule.** Update README and `docs/search.md`: startup restores cached SQLite data only; sidecar enrichment runs after a full reconciliation with `scan_library=true` or explicit Media Library rescan; partial results remain labeled until enrichment completes.
- [x] **Step 8: Verify the affected behavior.** Run the two focused Python tests and `npm test -- src/metadataIndexPresentation.test.ts` from `frontend/`; then run `npx vue-tsc --noEmit` and the focused backend metadata/app tests.
- [ ] **Step 9: Commit the implementation and documentation with the eval `commit` namespace, then push the current branch.**
