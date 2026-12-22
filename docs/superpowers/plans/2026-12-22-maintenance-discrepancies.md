# Maintenance Tab and Scrape Discrepancies Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime`, and `nfo_score` (from `movie_metadata.llm.compare_nfo_with_external`, persisted as `<nfo_score>` in the `.nfo`) in `library_metadata` and add a Maintenance tab with Scrape Discrepancies (year difference > 2 or runtime difference > 15 min) and Clean recording drive sub-tabs.

**Architecture:** The metadata worker already computes both years; persist them alongside the unchanged effective `year`. A new admin-only endpoint reads `library_metadata` directly (no sidecar I/O). The frontend replaces the `clean` tab with `maintenance`, hosting two sub-tabs.

**Tech Stack:** Python 3.12, FastAPI, SQLite (WAL), Vue 3, Vuetify, TypeScript, vitest, pytest.

## Global Constraints

- `.nfo` remains authoritative for the effective `year`: `nfo_year or sidecar_year or movie.year` (`library_metadata_worker.py:99`). Never change `movie_nfo_lib` extraction rules.
- Discrepancy rule: `(nfo_year and txt_year present and abs(nfo_year - txt_year) > 2)` OR `(nfo_runtime and txt_runtime present and abs(nfo_runtime - txt_runtime) > 15)`. Missing metadata is not a discrepancy.
- Every data table column is sortable in both directions with visible direction; numbers numerically, text case-insensitively, missing last ascending.
- No compatibility alias for the removed `clean` tab value.
- No new columns in Media Library / Overview tables; Scrape Discrepancies is read-only.
- `nfo_score` is the stored `<nfo_score>` written by the shared library's scorer — never recomputed with an LLM per request.

---

### Task 0: Read `<nfo_score>` with the cached `.nfo` reader

**Files:**
- Modify: `src/avior_mediamanagement/library.py`
- Test: `tests/test_library.py` (or the existing `.nfo` reader test file)

- [ ] **Step 1: Add helper next to `nfo_year_runtime`**

```python
def nfo_score(recording: Path) -> float | None:
    """Stored nfo_score from movie_metadata.llm.compare_nfo_with_external."""
    nfo_path = recording.with_suffix(".nfo")
    try:
        modified = nfo_path.stat().st_mtime
    except OSError:
        return None
    return _nfo_score_cached(str(nfo_path), modified)

@lru_cache(maxsize=8192)
def _nfo_score_cached(path: str, modified: float) -> float | None:
    try:
        if _SIDECAR_CACHE is not None:
            raw = _SIDECAR_CACHE.get_or_read(Path(path))
            if raw is None:
                return None
            root = ET.fromstring(raw)
        else:
            root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    text = (root.findtext("nfo_score") or "").strip()
    try:
        return float(text)
    except ValueError:
        return None
```

- [ ] **Step 2: Commit**

`git add src/avior_mediamanagement/library.py && git commit -m "feat(metadata): read stored nfo_score via sidecar cache"`

---

### Task 1: Persist `nfo_year` and `txt_year`

**Files:**
- Modify: `src/avior_mediamanagement/library_metadata.py`
- Modify: `src/avior_mediamanagement/library_metadata_worker.py`
- Modify: `src/avior_mediamanagement/library.py` (Task 0)
- Test: `tests/test_library_metadata_worker.py`

- [ ] **Step 1: Write the failing test**

```python
def test_worker_stores_nfo_and_txt_year_separately(tmp_path):
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex
    from avior_mediamanagement.library_metadata_worker import existing_metadata
    # Create a video with .txt containing "Info=(Test) - Spielfilm USA 1999"
    # and a .nfo containing <year>1903</year>.
    row = existing_metadata(movie, resolution_pattern=..., audio_window_seconds=...)
    assert row["nfo_year"] == 1903
    assert row["txt_year"] == 1999
    assert row["nfo_score"] == 12.0
    assert row["year"] == 1903
    idx = LibraryMetadataIndex(tmp_path / "library-metadata.sqlite")
    idx.upsert([row])
    cols = idx.row_for(row["path"], row["video_mtime"])
    assert cols["nfo_year"] == 1903 and cols["txt_year"] == 1999
```

- [ ] **Step 2: Run it to verify it fails**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata_worker.py -k stores_nfo_and_txt_year`
Expected: FAIL (`KeyError: 'nfo_year'`).

- [ ] **Step 3: Implement**

In `library_metadata.py`: add `"nfo_year"`, `"txt_year"`, `"nfo_runtime"`, `"txt_runtime"`, `"nfo_score"` to `_FIELDS`; add the matching `INTEGER`/`REAL` columns to `CREATE TABLE library_metadata` and to the migration tuple.

In `library_metadata_worker.py`: import `nfo_score` from `.library` alongside `nfo_year_runtime`, and in the returned row dict next to `"year": nfo_year or sidecar_year or movie.year`, add:

```python
        "nfo_year": nfo_year,
        "txt_year": sidecar_year,
        "nfo_runtime": nfo_runtime,
        "txt_runtime": txt_duration,
        "nfo_score": nfo_score(movie.path),
```

- [ ] **Step 4: Run the test**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_metadata_worker.py -k stores_nfo_and_txt_year`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add src/avior_mediamanagement/library_metadata.py src/avior_mediamanagement/library_metadata_worker.py tests/test_library_metadata_worker.py && git commit -m "feat(metadata): store nfo_year and txt_year separately"`

---

### Task 2: Discrepancies query and admin endpoint

**Files:**
- Modify: `src/avior_mediamanagement/library_metadata.py`
- Modify: `src/avior_mediamanagement/app.py`
- Test: `tests/test_app.py`

- [ ] **Step 1: Write the failing test**

```python
def test_library_scrape_discrepancies_threshold_and_admin(client, tmp_path):
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex
    # Insert rows directly into service.library_metadata.path:
    #  (a) nfo=1903 txt=1999 -> included
    #  (b) nfo=2000 txt=1999 -> excluded (diff 1)
    #  (c) nfo=2001 txt=1999 -> excluded (diff 2)
    #  (d) nfo=1903 txt=None -> excluded
    #  (e) nfo=None txt=1999 -> excluded
    #  (f) nfo_runtime=90 txt_runtime=60 -> included (30 min)
    #  (g) nfo_runtime=90 txt_runtime=80 -> excluded (10 min)
    r = client.get("/api/library/scrape-discrepancies")
    assert r.status_code == 200
    assert [row["path"] for row in r.json()["rows"]] == ["a", "f"]
    assert r.json()["total"] == 2
    assert client.get("/api/library/scrape-discrepancies?sort=txt_year&order=desc").status_code == 200
```

- [ ] **Step 2: Run it to verify it fails**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_app.py -k scrape_discrepancies`
Expected: FAIL (404).

- [ ] **Step 3: Implement `LibraryMetadataIndex.scrape_discrepancies`**

```python
    def scrape_discrepancies(
        self,
        limit: int = 100,
        offset: int = 0,
        sort: str = "path",
        order: str = "asc",
        root: str | None = None,
    ) -> dict[str, object]:
        """Rows with year diff > 2 or runtime diff > 15 (all columns must exist)."""
        allowed = {
            "path", "year", "nfo_year", "txt_year", "nfo_runtime", "txt_runtime",
            "nfo_score", "info_line", "tmdb_id", "genre", "content_genres",
            "resolution", "log_status",
        }
        if sort not in allowed:
            sort = "path"
        direction = "DESC" if order == "desc" else "ASC"
        where = (
            "(nfo_year IS NOT NULL AND txt_year IS NOT NULL AND ABS(nfo_year - txt_year) > 2)"
            " OR (nfo_runtime IS NOT NULL AND txt_runtime IS NOT NULL"
            " AND ABS(nfo_runtime - txt_runtime) > 15)"
        )
        params: list[object] = []
        if root:
            where += " AND path LIKE ?"
            params.append(root.rstrip("/") + "/%")
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            total = connection.execute(
                f"SELECT COUNT(*) FROM library_metadata WHERE {where}", params
            ).fetchone()[0]
            expr = f"COALESCE({sort}, '')" if sort in {"path", "info_line", "tmdb_id", "genre", "content_genres", "resolution", "log_status"} else sort
            rows = connection.execute(
                "SELECT path, year, nfo_year, txt_year, nfo_runtime, txt_runtime,"
                " nfo_score, info_line, tmdb_id, genre, content_genres, resolution, log_status"
                f" FROM library_metadata WHERE {where}"
                f" ORDER BY ({expr}) COLLATE NOCASE {direction}, path ASC"
                " LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return {"rows": [dict(r) for r in rows], "total": total}
```

- [ ] **Step 4: Implement endpoint in `app.py` next to `/api/library/genres/prefill`**

```python
    @app.get("/api/library/scrape-discrepancies")
    async def get_library_scrape_discrepancies(
        request: Request,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        sort: str = Query("path"),
        order: str = Query("asc"),
        root: str | None = Query(None),
    ):
        """NFO/TXT year conflicts (> 2 years) from stored metadata, no sidecar I/O."""
        require_library_admin(request)
        return service.library_metadata.scrape_discrepancies(
            limit=limit, offset=offset, sort=sort, order=order, root=root
        )
```

Ensure `Query` is imported from `fastapi` (already used elsewhere in `app.py`).

- [ ] **Step 5: Run the test**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_app.py -k scrape_discrepancies`
Expected: PASS.

- [ ] **Step 6: Commit**

`git add src/avior_mediamanagement/library_metadata.py src/avior_mediamanagement/app.py tests/test_app.py && git commit -m "feat(api): admin scrape discrepancies endpoint"`

---

### Task 3: Maintenance tab with Scrape Discrepancies + Clean recording drive

**Files:**
- Modify: `frontend/src/composables/useCoreData.ts`
- Modify: `frontend/src/App.vue`
- Modify: `frontend/src/composables/useAppState.ts`
- Modify: `frontend/src/api.ts`
- Create: `frontend/src/views/MaintenanceView.vue`
- Modify: `frontend/src/i18n/locales/de.ts`
- Modify: `README.md`

- [ ] **Step 1: API client**

In `frontend/src/api.ts`, append:

```ts
export interface ScrapeDiscrepancyRow {
  path: string;
  year: number | null;
  nfo_year: number | null;
  txt_year: number | null;
  nfo_runtime: number | null;
  txt_runtime: number | null;
  info_line: string | null;
  nfo_score: number | null;
  tmdb_id: string | null;
  genre: string | null;
  content_genres: string | null;
  resolution: string | null;
  log_status: string | null;
}

export interface ScrapeDiscrepanciesResponse {
  rows: ScrapeDiscrepancyRow[];
  total: number;
}

export async function getScrapeDiscrepancies(params: {
  limit?: number;
  offset?: number;
  sort?: string;
  order?: "asc" | "desc";
  root?: string;
}): Promise<ScrapeDiscrepanciesResponse> {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") qs.set(key, String(value));
  }
  return request(`/api/library/scrape-discrepancies?${qs.toString()}`);
}
```

- [ ] **Step 2: Tab cutover**

In `useCoreData.ts` `NAV_TABS`: replace `{ value: "clean", title: "Clean Recording drive", icon: "mdi-broom" }` with `{ value: "maintenance", title: "Maintenance", icon: "mdi-wrench-outline" }`.

In `App.vue`: import `MaintenanceView` instead of `HousekeepingView` and map `maintenance: MaintenanceView` in `TAB_COMPONENTS`.

In `useAppState.ts`: change `if (tab === "clean")` to `if (tab === "maintenance")`.

- [ ] **Step 3: `MaintenanceView.vue`**

Use `SectionHeader` + `DataTable` (or the same table styling as `LibraryView.vue`), two segmented sub-tabs (`Scrape Discrepancies` default, `Clean recording drive`), and `HousekeepingView` embedded in the second. State: `rows`, `total`, `loading`, `error`, `sortField`, `sortDesc`, `root`, `offset`, `limit=100`; `load()` calls `getScrapeDiscrepancies` with current sort/root/pagination and sets `error` on failure without clearing `rows`. Column headers all use `useTableSort` accessors (`path`, `year`, `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime`, `nfo_score`, `info_line`, `tmdb_id`, `genre`, `content_genres`, `resolution`, `log_status`), numeric sorting for `year`/`nfo_year`/`txt_year`/`nfo_runtime`/`txt_runtime`/`nfo_score` and missing-last ascending. No row actions.

- [ ] **Step 4: i18n and README**

In `de.ts` add `"Maintenance": "Wartung"`, `"Scrape Discrepancies": "Scrape-Abweichungen"`, and German labels for new table headers/help text.
In `README.md` document `nfo_year`/`txt_year`, the `> 2` rule, and the Maintenance tab's two sub-tabs.

- [ ] **Step 5: Verify**

Run: `cd frontend && npx vue-tsc --noEmit && npm run build && npx vitest run`
Expected: typecheck clean, build succeeds, all vitest tests pass.

- [ ] **Step 6: Commit**

`git add frontend/src README.md && git commit -m "feat(ui): maintenance tab with scrape discrepancies"`

---

### Task 4: Final verification and push

- [ ] Run the three affected Python test files (`test_library_metadata_worker.py`, `test_app.py -k scrape_discrepancies`) and the frontend checks once after the last edit.
- [ ] Push to `origin/main`; report that both the App image and (for `library_metadata` schema) nothing else needs rebuild.
