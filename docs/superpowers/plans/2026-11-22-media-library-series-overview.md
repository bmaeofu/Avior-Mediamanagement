# Media Library Series Overview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a filtered, sortable catalog of recorded series to the Media Library and let each row open the existing Series Episodes view for that series.

**Architecture:** Add one server-side aggregation over the complete `LibraryIndex`, using the existing series recognition and library metadata/mark semantics. The endpoint filters episode recordings, keeps full series counts, globally sorts and pages the resulting summaries, and reports metadata-index completeness. The Vue view adds independent filters and sort state, then delegates row navigation to the existing Series Episodes loader.

**Tech Stack:** Python 3.12, FastAPI, SQLite-backed library metadata and marks, Vue 3, Vuetify, TypeScript, pytest, Vitest.

## Global Constraints

- Follow `docs/superpowers/specs/2026-11-22-media-library-series-view-design.md`, including the verified `Morden im Norden - Am Abgrund (2024)` case.
- `.txt` descriptions corroborate identity but are not an automatic exact- or semantic-similarity key; runtime identity is the recognized series key plus yearless normalized episode title.
- `.mkv` and `.mp4` index entries are recordings; `.log` and `.txt` files are not separate episodes.
- Apply filters to recordings; include a series if any recording matches all active filters; keep displayed episode/season totals unfiltered.
- Every data column sorts in both directions. Names are case-insensitive, counts numeric, missing values last, and the new table has independent sort state. The action column is not sortable.
- Preserve the existing Media Library tab role policy and the GET access policy of `/api/library`.
- Preserve the pre-existing uncommitted edits in `src/avior_mediamanagement/library.py`; do not edit or commit them.
- Python checks run from `C:/repos/DVBviewer_timer` with `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest`.
- Commit only through the eval `commit` namespace. Push the completed feature branch to its configured upstream.

---

### Task 1: Shared episode identity and series aggregation

**Files:**
- Modify: `src/avior_mediamanagement/procedures.py`
- Test: `tests/test_procedures.py`

**Interfaces:**
- Add `_recognized_series_keys(movies: Sequence[MovieFile], patterns: Sequence[object]) -> frozenset[str]`, using explicit configured episode markers or the existing `_series_heads` / `RECURRING_SERIES` rule for unmarked recurring titles. Do not treat a terminal four-digit year after an episode part as an episode marker.
- Add a shared parser:

```python
def _series_parts(
    title: str,
    patterns: Sequence[object],
    known_series_keys: frozenset[str],
) -> tuple[str, str, str]:
    """Return (series_key, series_label, yearless_episode_title)."""
```

- Use `_series_parts()` from `series_episodes()` and the new catalog, preserving marker-bearing spin-off identity. A title like `Morden im Norden - Am Abgrund (2024)` resolves to the known `Morden im Norden` key and the episode key for `Am Abgrund`.
- Add `library_series` with signature `library_series(movies: Iterable[MovieFile], *, episode_patterns: Sequence[object] = (), indexed_metadata: Mapping[str, Mapping[str, object]] | None = None, mark_status_ids: frozenset[int] | None = None, tmdb_of: Callable[[str], int | None] | None = None, genre_filter: str | None = None, year_from: int | None = None, year_to: int | None = None, from_date: str | None = None, to_date: str | None = None, sort: str = "name", limit: int = 100, offset: int = 0) -> dict[str, object]`.
- Return `{series, total, returned, limit, offset, sort}`; each `series` row has `{key, name, seasons, episodes}`. `seasons` is nullable; `episodes` counts distinct normalized episode identities.
- Share only the per-record year, genre, recorded-date, and mark filter semantics with `library_search`; do not change unrelated query parsing or search behavior.
- Aggregate full counts and filter membership in one pass over the index. Sort all matching series before slicing `offset:offset+limit`; missing seasons remain last in either direction.

- [ ] **Step 1: Add failing procedure tests.** In `tests/test_procedures.py`, import `library_series` and add the following regression test:
  ```python
  def test_series_episodes_preserves_known_series_for_episode_year_suffix():
      from avior_mediamanagement.config import load_config

      patterns = load_config("config.example.yaml", {}).series.episode_patterns
      result = series_episodes(
          "Morden im Norden",
          decisions=[],
          timer_rows=[],
          library=[
              recording("Morden im Norden - Am Abgrund (2024)"),
              recording("Morden im Norden - Andere Folge"),
              recording("Morden im Norden - Noch eine Folge"),
          ],
          patterns=patterns,
          today=date(2026, 11, 1),
      )
      assert result["library_count"] == 3
      assert "Am Abgrund" in {row["episode"] for row in result["library"]}
  ```
  - Add `test_library_series_deduplicates_year_variants_for_known_episode`: the two `Am Abgrund` year variants plus one distinct episode produce `episodes == 2`; the detail row for `Am Abgrund` has `copies == 2`.
  - Add `test_library_series_does_not_promote_unrecognized_dashed_title`: a lone `Film - Subtitle` with no recognized series key produces no series row.
  - Add `test_library_series_preserves_marker_based_spinoffs`: a marker-bearing spin-off remains grouped under its own series key.
  - Add `test_library_series_counts_known_seasons_and_leaves_unknown_missing`: repeated season markers count once; a series with no known season returns `None`.
  - Add `test_library_series_filters_membership_but_keeps_full_counts`: a genre/year/mark/date filter can qualify a series through one recording while its displayed `episodes` and `seasons` remain full-library totals.

- [ ] **Step 2: Run the focused tests and verify the regression fails.** Run the new tests `test_series_episodes_preserves_known_series_for_episode_year_suffix`, `test_library_series_deduplicates_year_variants_for_known_episode`, `test_library_series_does_not_promote_unrecognized_dashed_title`, `test_library_series_preserves_marker_based_spinoffs`, `test_library_series_counts_known_seasons_and_leaves_unknown_missing`, and `test_library_series_filters_membership_but_keeps_full_counts` in `tests/test_procedures.py`; the current parser should fail the year-suffix assertion and the catalog procedure should not exist.
- [ ] **Step 3: Implement recognition, parsing, and aggregation.** Reuse `series_key`, `series_label`, `episode_marker`, `season_number`, `name_sort_key`, `_series_heads`, and `RECURRING_SERIES`. Strip the terminal year only from the episode identity in an already recognized series; never use descriptions as runtime identity. Keep counters for distinct episode keys and known season keys separately from the per-record filter match flag.
- [ ] **Step 4: Re-run the focused procedure tests.** Confirm the year variant maps to `Morden im Norden` / `Am Abgrund`, one-off dashed titles are excluded, spin-offs stay separate, matching filters select the series, and counts stay unfiltered.
- [ ] **Step 5: Commit the procedure and tests** through the eval `commit` namespace with subject `feat(library): aggregate recorded series`.

### Task 2: FastAPI series-catalog endpoint

**Files:**
- Modify: `src/avior_mediamanagement/app.py`
- Test: `tests/test_app.py`

**Interfaces:**
- Add `GET /api/library/series` adjacent to `GET /api/library` with query parameters `genre`, `year_from`, `year_to`, `mark_status`, `from_date`, `to_date`, `sort`, `limit`, and `offset`. Supported sort values are `name`, `name-desc`, `seasons`, `seasons-desc`, `episodes`, and `episodes-desc`.
- Invoke `procedures_module.library_series()` via `asyncio.to_thread` while holding the existing metadata-worker lock; pass the current library snapshot, configured episode patterns, indexed metadata, and the current account's work-status IDs.
- Return `{series, total, returned, limit, offset, sort, metadata_index, total_exact}`. Set `total_exact` consistently with `/api/library` when metadata-backed filters run before metadata indexing completes.
- Add GET access for `ROLE_RO` and `ROLE_TI`, matching `/api/library`; admin access continues through the existing policy.

- [ ] **Step 1: Add a failing route test.** In `tests/test_app.py`, add `test_library_series_route_filters_sorts_and_pages` using `create_app`, `FakeDvbms`, a fixed `LibraryIndex`, `httpx.ASGITransport`, and the existing app lifespan. Assert filter parameters produce the expected series rows, sort is global before paging, and the response exposes metadata-index completeness.
- [ ] **Step 2: Run the route test and confirm it fails.** Run only `tests/test_app.py::test_library_series_route_filters_sorts_and_pages`; expect the new route to return 404.
- [ ] **Step 3: Add the route and access rules.** Reuse the `/api/library` validation for `mark_status`, account-specific mark ID resolution, metadata lock, worker progress, and metadata completeness. Do not read `.txt`, `.log`, or media files from the route.
- [ ] **Step 4: Re-run the focused route test.** Confirm the response filters, sorts, pages, preserves full counts, and reports partial metadata totals when applicable.
- [ ] **Step 5: Commit the endpoint and route tests** through the eval `commit` namespace with subject `feat(api): expose series catalog`.

### Task 3: Series catalog API client and Media Library view

**Files:**
- Modify: `frontend/src/types.ts`
- Modify: `frontend/src/api.ts`
- Modify: `frontend/src/api.test.ts`
- Modify: `frontend/src/App.vue`
- Modify: `frontend/src/i18n.de.ts`

**Interfaces:**
- Add `SeriesCatalogRow` with `key: string`, `name: string`, `seasons: number | null`, and `episodes: number`.
- Add `SeriesCatalogResponse` with `series: SeriesCatalogRow[]`, page fields, `metadata_index?: MetadataIndexProgress`, and `total_exact?: boolean`.
- Add `LibrarySeriesQuery` and `getLibrarySeries(query): Promise<SeriesCatalogResponse>`. Map the camelCase client fields to `genre`, `year_from`, `year_to`, `mark_status`, `from_date`, `to_date`, `sort`, `limit`, and `offset`.
- In `App.vue`, change the existing `librarySection` value from `series` to `series-episodes`; add `series` for the catalog. Keep the three subviews reachable from each other's toggle.

- [ ] **Step 1: Add a failing API-client test.** Extend `frontend/src/api.test.ts` to mock `fetch`, call `getLibrarySeries()` with all filters, a descending numeric sort, `limit`, and `offset`, and assert the resulting request path and returned row shape.
- [ ] **Step 2: Run that Vitest test and verify it fails.** Run `npm test -- src/api.test.ts` from `C:/repos/DVBviewer_timer/frontend`; expect `getLibrarySeries` to be missing.
- [ ] **Step 3: Add response/query types and the API client.** Serialize only supplied filter values; always send `limit` and `offset`, matching `getLibrary()` conventions.
- [ ] **Step 4: Build the new subview in `App.vue`.** Add independent filter refs and a loader for the new endpoint; reset offset when a filter changes; add page controls and a table with Series, Seasons, Episodes, and a non-sortable row-action cell. Header clicks request global server sorting and update the table's own direction arrow. Reuse `MARK_STATUS_FILTERS`, `DateField` with one `:model-value` and one `@update:model-value` handler, and `metadataIndexPresentation` for partial metadata counts.
- [ ] **Step 5: Wire the row action and labels.** The action sets `seriesName`, changes `librarySection` to `series-episodes`, and calls `onLoadSeries()`. Rename the old toggle/heading key to `Series Episodes`; add the German label `Serienfolgen` and the new `Series` label `Serien` in `i18n.de.ts`.
- [ ] **Step 6: Re-run the API-client test and typecheck.** Run `npm test -- src/api.test.ts` and `npx vue-tsc --noEmit` from `frontend/`; confirm the new query and response types compile and serialize correctly.
- [ ] **Step 7: Commit the frontend changes** through the eval `commit` namespace with subject `feat(ui): add Media Library series catalog`.

### Task 4: Documentation and end-to-end verification

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Document the view.** Update the Media Library README section with the three subviews, recognized-series behavior, yearless episode identity, description-as-corroboration rule, full-count/filter-membership semantics, season availability, and sortable columns.
- [ ] **Step 2: Run focused backend regression tests.** Run:

```text
PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_procedures.py::test_series_episodes_preserves_known_series_for_episode_year_suffix tests/test_procedures.py::test_library_series_deduplicates_year_variants_for_known_episode tests/test_procedures.py::test_library_series_does_not_promote_unrecognized_dashed_title tests/test_procedures.py::test_library_series_preserves_marker_based_spinoffs tests/test_procedures.py::test_library_series_counts_known_seasons_and_leaves_unknown_missing tests/test_procedures.py::test_library_series_filters_membership_but_keeps_full_counts tests/test_app.py::test_library_series_route_filters_sorts_and_pages
```

Expected: all selected tests pass.

- [ ] **Step 3: Run frontend checks.** From `C:/repos/DVBviewer_timer/frontend`, run `npx vue-tsc --noEmit`, `npm test`, and `npm run build`.
- [ ] **Step 4: Smoke-test the actual Media Library in a browser.** Open `http://192.168.178.75:10015` in a new browser tab with an authorized admin session. Verify the three subview labels; compare year-suffixed and yearless episode variants; exercise Genre, Year, Mark Status, and Recorded date filters; sort each data column both ways; confirm missing seasons stay last; click an episode action and verify the prefilled Series Episodes detail loads. Do not navigate or mutate a borrowed user tab without authorization.
- [ ] **Step 5: Commit the README update** through the eval `commit` namespace with subject `docs: document Media Library series catalog`; then push the completed branch to its configured upstream. Leave the unrelated `library.py` changes out.
