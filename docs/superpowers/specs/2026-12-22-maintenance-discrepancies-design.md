# Maintenance Tab and Scrape Discrepancies Design

**Date:** 2026-12-22
**Status:** Approved for implementation (design approved 2026-12-22)

## Goal

Store the `.txt`/`.log`-extracted year and the `.nfo` year separately in `library_metadata`, and add a **Maintenance** tab with two sub-tabs: **Scrape Discrepancies** and **Clean recording drive**. No new columns are added to the Media Library tables.

## Background

`library_metadata_worker.py` already reads both years for every scanned video:
- `sidecar_year` from `sidecar_fields(movie.path)` — backed by `movie_nfo_lib`'s `extract_txt_metadata()` (`.txt`, falling back to `.log`).
- `nfo_year` from `nfo_year_runtime(movie.path)` — `<year>`/`<premiered>` from the `.nfo`.

Today only the collapsed `year = nfo_year or sidecar_year or movie.year` is stored (`library_metadata_worker.py:99`). That precedence is intentional and stays unchanged (an existing `.nfo` is authoritative). For the *Der große Eisenbahnraub 1963* example the `.txt` extraction correctly yields `None` because `1963` is not in `Info=` or the `|`-delimited metadata segment (`movie_nfo_lib/AGENTS.md` §2.2 rule 4).

## Architecture

### 1. Schema and worker

In `src/avior_mediamanagement/library_metadata.py`:
- Add `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime` (`INTEGER`) and `nfo_score` (`REAL`) to `_FIELDS`, to `CREATE TABLE library_metadata`, and to the migration loop (idempotent `ALTER TABLE ... ADD COLUMN` + commit).
- `nfo_score` is the `<nfo_score>` value written into the `.nfo` by `movie_metadata.llm.compare_nfo_with_external`, read via the existing cached `.nfo` reader (`nfo_year_runtime` pattern in `library.py`) — never recomputed with an LLM per request.
- Existing `year` remains the effective display/sort value.

In `src/avior_mediamanagement/library_metadata_worker.py`:
- Add `"nfo_year": nfo_year`, `"txt_year": sidecar_year`, `"nfo_runtime": nfo_runtime`, `"txt_runtime": txt_duration` and `"nfo_score": nfo_score(movie.path)` to the row dict returned by `existing_metadata` (or equivalently named function).
- Keep `"year": nfo_year or sidecar_year or movie.year` and the effective `duration_minutes` precedence unchanged.

No new sidecar reads are added: both years are already computed on the scan path, and `nfo_score` reuses the cached `.nfo` XML already read by `nfo_year_runtime`. Rows whose video mtime has not changed are not re-read.

### 2. Endpoint

`GET /api/library/scrape-discrepancies` — admin-only, reads `library_metadata` directly (no sidecar I/O):

- Query: rows where `(nfo_year IS NOT NULL AND txt_year IS NOT NULL AND ABS(nfo_year - txt_year) > 2)` **OR** `(nfo_runtime IS NOT NULL AND txt_runtime IS NOT NULL AND ABS(nfo_runtime - txt_runtime) > 15)`.
- A missing `txt_year` or `txt_runtime` is *not* a discrepancy (it is the documented result when the EPG has no such metadata). Differences of ±1/±2 years and ±15 minutes are tolerated.
- Parameters: `limit` (default 100, max 500), `offset` (default 0), `sort` (one of `path`, `year`, `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime`, `nfo_score`, `info_line`, `tmdb_id`, `genre`, `resolution`, `log_status`), `order` (`asc`/`desc`), optional `root` prefix filter on `path`.
- Response: `{"rows": [...], "total": int}`, each row carrying `path`, `year`, `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime`, `nfo_score`, `info_line`, `tmdb_id`, `genre`, `content_genres`, `resolution`, `log_status`.
- Sorting rules: numbers numerically, text case-insensitively, missing values last in ascending order. Per-table client sort follows the repository's sortable-column rule.

### 3. Frontend

- `NAV_TABS` (`frontend/src/composables/useCoreData.ts`): replace `{ value: "clean", ... }` with `{ value: "maintenance", title: "Maintenance", icon: "mdi-wrench-outline" }`.
- `App.vue`: map `maintenance: MaintenanceView` instead of `clean: HousekeepingView`. No compatibility alias.
- `useAppState.ts`: `if (tab === "maintenance") housekeeping.ensurePoolsScanned();` — keep pool scan triggered when the Maintenance tab is opened.
- New `frontend/src/views/MaintenanceView.vue`: header `Maintenance` with two sub-tabs (segmented buttons like `LibraryView.vue`):
  1. **Scrape Discrepancies** (default): loads `/api/library/scrape-discrepancies`, shows a sortable table with the response columns, root filter, refresh button, count, and empty state. Read-only — no automatic file writes.
  2. **Clean recording drive**: embeds the existing `HousekeepingView.vue` content/component unchanged.
- `frontend/src/api.ts` + `useLibraryState.ts` (or a dedicated `useMaintenanceState.ts`): typed request + state for the discrepancies endpoint.
- `frontend/src/i18n/locales/de.ts`: `"Maintenance": "Wartung"`, `"Scrape Discrepancies": "Scrape-Abweichungen"`, `"Clean recording drive": "Aufnahmeplatte aufräumen"` (existing), and table headers/copy in German.
- Every table column has a sort accessor in both directions; current direction visible on the header.

### 4. Documentation

`README.md`: document `nfo_year`/`txt_year` storage, the `abs(nfo_year - txt_year) > 2` discrepancy rule, and the Maintenance tab with its two sub-tabs.

## Error Handling

- Missing `.nfo`, missing `.txt`, or `None` in either year → no discrepancy row.
- Migration of an existing `library-metadata.sqlite` adds both columns with `NULL`; no backfill or sidecar re-read required (a metadata refresh populates them).
- Failed discrepancies request shows the existing error alert and keeps the table state; no silent empty result presented as "no discrepancies".
- Admin-only endpoint returns the standard 403 for non-admin users.

## Tests

- `tests/test_library_metadata.py` / `tests/test_library_metadata_worker.py`: migration adds `nfo_year` and `txt_year`; worker stores both while keeping `year` precedence (`nfo_year or sidecar_year or movie.year`).
- `tests/test_app.py`: `GET /api/library/scrape-discrepancies` returns only `abs(nfo_year - txt_year) > 2`, excludes `None` pairs and ±1/±2, respects `root`/sort/pagination, and requires admin.
- Frontend: `npx vue-tsc --noEmit`, `npm run build`, and vitest for any new composable/sort behavior.

## Scope Boundaries

- No change to `movie_nfo_lib` extraction rules or precedence.
- No automatic correction or file writes from Scrape Discrepancies.
- No new columns in Media Library / Overview recording tables.
- No compatibility alias for the old `clean` tab value.
