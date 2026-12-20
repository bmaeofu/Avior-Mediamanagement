# Film database link in the IMDb column Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show a second small icon beside the IMDb link in the Media Library All view when the recording has a film-database entry; clicking it switches to the Film database tab with the collection filtered by the recording title.

**Architecture:** `library_search` tags each row with `film_db_tmdb_id` from the existing `works.sqlite` mirror via its `tmdb_of` callback. App-core state carries the requested title plus a nonce; `MovieDbView` turns it into an iframe `src`. The `vendor/movie-db` client reads `?q=<title>` into its existing title filter. No direct detail-dialog deep link.

**Tech Stack:** Python 3.12 / pytest / FastAPI; Vue 3 + TypeScript + Vuetify / vitest / vue-tsc; React client in `vendor/movie-db` (this repository's copy).

## Global Constraints

- Implement exactly the approved spec `docs/superpowers/specs/2026-12-20-film-db-link-design.md`; no direct detail deep link, no new config keys.
- Film database changes only in `vendor/movie-db` inside this repository; the external bmaeofu/movie-db repository is retired.
- Document behaviour changes in README in the same commit (project rule).
- Backend tests: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q <file>`.
- Frontend checks: `cd frontend && npx vitest run <file>`, `npx vue-tsc --noEmit`, `npm run build`.
- Commit only self-authored changes with the eval `commit` namespace (`commit.draft()` → `d.commit(subject, [body])`); push at the end.
- The untracked root file `DVBVIEWER_TIMER_AUDIT_FIXES_PLAN.md` belongs to the user: never add or delete it.

---

### Task 1: Backend film-database identity per library row

**Files:**
- Modify: `src/avior_mediamanagement/procedures.py` (helper near line 2117, row dict near line 2403)
- Modify: `src/avior_mediamanagement/app.py` (library route, lines 4819-4836)
- Test: `tests/test_library_search.py`

**Interfaces:**
- Consumes: `library_search(..., tmdb_of: Callable[[str], int | None] | None)`, `service.works.tmdb_for`.
- Produces: every `recordings` row has `film_db_tmdb_id` (`int` or `None`); no signature changes.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_library_search.py`:

```python
def test_a_film_with_a_works_entry_carries_its_tmdb_id() -> None:
    """The film database entry is the row's film_db_tmdb_id, not its rating."""
    movies = [LIBRARY[0], LIBRARY[1]]
    ids = {movies[0].path.as_posix(): 27205}

    result = library_search(movies, tmdb_of=lambda path: ids.get(path))

    rows = {row["name"]: row for row in result["recordings"]}
    assert rows[movies[0].path.stem]["film_db_tmdb_id"] == 27205
    assert rows[movies[1].path.stem]["film_db_tmdb_id"] is None


def test_a_bad_works_row_does_not_fail_the_listing() -> None:
    """One lookup raising keeps the listing usable and that row without a link."""
    movies = [LIBRARY[0], LIBRARY[1]]

    def tmdb_of(path: str) -> int | None:
        if path == movies[0].path.as_posix():
            raise OSError("works.sqlite unreadable")
        return 42

    result = library_search(movies, tmdb_of=tmdb_of)

    rows = {row["name"]: row for row in result["recordings"]}
    assert result["total"] == 2
    assert rows[movies[0].path.stem]["film_db_tmdb_id"] is None
    assert rows[movies[1].path.stem]["film_db_tmdb_id"] == 42
```

- [ ] **Step 2: Run them to confirm failure**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_search.py -k "works_entry_carries or bad_works_row"`
Expected: FAIL (`KeyError: 'film_db_tmdb_id'`).

- [ ] **Step 3: Add the per-row lookup helper**

In `src/avior_mediamanagement/procedures.py`, immediately after `rating_for` (line 2119):

```python
    def film_db_tmdb_id_for(movie: MovieFile) -> int | None:
        """The film database's TMDB id for this path, None when there is no entry.

        `tmdb_of` reads the works copy of the film database's file list. A
        broken row must not fail the whole listing: it simply has no link.
        """
        if tmdb_of is None:
            return None
        try:
            return tmdb_of(movie.path.as_posix())
        except Exception:  # noqa: BLE001 - one bad works row has no entry
            return None
```

In the row dict (after `"imdb_votes": imdb_votes_for(movie),` at line 2404) add:

```python
                "film_db_tmdb_id": film_db_tmdb_id_for(movie),
```

- [ ] **Step 4: Pass the callback on the library route**

In `src/avior_mediamanagement/app.py` replace the conditional `tmdb_of=` block inside `search(...)` (around line 4829) with:

```python
                    tmdb_of=service.works.tmdb_for,
```

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_search.py`
Expected: PASS (all tests in the file).

- [ ] **Step 6: Commit**

```text
feat(library): tag recordings with their film database TMDB id
```

---

### Task 2: App-core navigation state and iframe helper

**Files:**
- Modify: `frontend/src/composables/useCoreData.ts` (navigation section line ~128, return block line ~631)
- Test: `frontend/src/composables/useCoreData.test.ts` (new)

**Interfaces:**
- Consumes: Vue `ref`, `computed`; existing `activeTab` ref.
- Produces: `movieDbSearch: Ref<{ query: string; nonce: number } | null>`, `openFilmInMovieDb(query: string): void`, pure `movieDbIframeSrc(search)` exported from the module. Task 3 consumes all three.

- [ ] **Step 1: Write the failing test**

Create `frontend/src/composables/useCoreData.test.ts`:

```ts
import { describe, expect, it } from "vitest";
import { movieDbIframeSrc } from "./useCoreData";

describe("movieDbIframeSrc", () => {
  it("opens the plain tab when no film link was used", () => {
    expect(movieDbIframeSrc(null)).toBe("/movie-db/");
  });

  it("encodes the title and keeps the nonce so repeat clicks reload", () => {
    expect(
      movieDbIframeSrc({ query: "Der Pass - Folge 1", nonce: 123 }),
    ).toBe("/movie-db/?q=Der+Pass+-+Folge+1&_=123");
  });
});
```

- [ ] **Step 2: Confirm it fails**

Run: `cd frontend && npx vitest run src/composables/useCoreData.test.ts`
Expected: FAIL on import (`movieDbIframeSrc` is not exported).

- [ ] **Step 3: Add the helper, ref and opener**

Near the top of `useCoreData.ts` (after `NAV_TABS`/`TAB_ROLES`, before `useCoreData`), add:

```ts
export interface MovieDbSearchRequest {
  query: string;
  nonce: number;
}

/** The film database iframe target; the nonce forces a reload on repeat clicks. */
export function movieDbIframeSrc(search: MovieDbSearchRequest | null): string {
  if (search === null) return "/movie-db/";
  const params = new URLSearchParams({ q: search.query, _: String(search.nonce) });
  return `/movie-db/?${params.toString()}`;
}
```

Inside `useCoreData`, after `const activeTab = ref("overview");` add:

```ts
  const movieDbSearch = ref<MovieDbSearchRequest | null>(null);

  function openFilmInMovieDb(query: string): void {
    movieDbSearch.value = { query, nonce: Date.now() };
    activeTab.value = "movie-db";
  }
```

In the return block (line ~632, next to `activeTab`) add:

```ts
    movieDbSearch,
    openFilmInMovieDb,
```

- [ ] **Step 4: Run the test**

Run: `cd frontend && npx vitest run src/composables/useCoreData.test.ts`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```text
feat(ui): app-core state for opening the film database by title
```

---

### Task 3: The icon in the IMDb column and the iframe target

**Files:**
- Modify: `frontend/src/types.ts` (`LibraryRow`, lines 323-358)
- Modify: `frontend/src/views/LibraryView.vue` (script line 32, `#cell-imdb` line 1124)
- Modify: `frontend/src/views/MovieDbView.vue`
- Modify: `frontend/src/i18n/locales/de.ts` (near `"Open on IMDb"` line 655)
- Modify: `README.md` (Film database tab section, line ~47)

**Interfaces:**
- Consumes: `row.film_db_tmdb_id` from Task 1; `core.movieDbSearch`, `core.openFilmInMovieDb`, `movieDbIframeSrc` from Task 2.
- Produces: no new API; the link calls the Task 2 opener with `row.name`.

- [ ] **Step 1: Add the row field and the German label**

In `frontend/src/types.ts` after `"imdb_votes?: number | null;"` add:

```ts
  /** TMDB id of the film database entry for this path; null when there is none. */
  film_db_tmdb_id?: number | null;
```

In `frontend/src/i18n/locales/de.ts` after `"Open on IMDb": "Auf IMDb öffnen",` add:

```ts
  "Open in film database": "In der Filmdatenbank öffnen",
```

- [ ] **Step 2: Add the permission check in LibraryView**

In `src/views/LibraryView.vue`, after `const { core, config, library, marks, dialogs } = useAppState();` add:

```ts
const canOpenMovieDb = computed(() =>
  core.visibleTabs.value.some((tab) => tab.value === "movie-db"),
);
```

- [ ] **Step 3: Add the link beside the IMDb link**

In the `#cell-imdb` template, after the existing `<a ... mdi-open-in-new ...></a>` block (line ~1138), insert:

```vue
                <a
                  v-if="row.film_db_tmdb_id != null && canOpenMovieDb"
                  :href="`/movie-db/?q=${encodeURIComponent(row.name)}`"
                  rel="noopener"
                  :title="t('Open in film database')"
                  @click.stop.prevent="core.openFilmInMovieDb(row.name)"
                ><v-icon size="16">mdi-database-search</v-icon></a>
```

`.imdb-cell` already uses `display: inline-flex; gap: 6px` (line 2250), so the second icon aligns with the first.

- [ ] **Step 4: Bind the iframe target**

Replace `frontend/src/views/MovieDbView.vue` in full:

```vue
<script setup lang="ts">
import { computed } from "vue";
import { useAppState } from "../composables/useAppState";
import { movieDbIframeSrc } from "../composables/useCoreData";
import { t } from "../i18n";

const { core } = useAppState();
const iframeSrc = computed(() => movieDbIframeSrc(core.movieDbSearch.value));
</script>

<template>
  <div class="movie-db-view">
    <!-- Its own application, its frame keeps its look; it speaks through
         the same origin, so no second login exists, localStorage propagates
         host locale changes live, and player clicks navigate window.top. -->
    <iframe
      class="movie-db-frame"
      :key="core.movieDbSearch.value?.nonce ?? 0"
      :src="iframeSrc"
      :title="t('Film database')"
    />
  </div>
</template>

<style scoped>
.movie-db-view {
  width: 100%;
  min-width: 0;
}

.movie-db-frame {
  width: 100%;
  height: calc(100vh - 150px);
  min-height: 480px;
  border: 0;
  border-radius: var(--radius-md);
  display: block;
}
</style>
```

- [ ] **Step 5: Document the behaviour**

In `README.md` after the paragraph beginning "Filmdatenbank embeds the film database" (line 49), add:

```text
The Media Library's All view shows a second icon in its IMDb column for recordings that have a film database entry (the id comes from the works copy in `state/works.sqlite`). Clicking it switches to this tab and prefilters the collection by the recording's title; one more click on the film opens its detail dialog. The icon is hidden for roles without access to the film database.
```

- [ ] **Step 6: Verify frontend**

Run: `cd frontend && npx vitest run && npx vue-tsc --noEmit && npm run build`
Expected: all tests pass, no type errors, build succeeds (the existing chunk-size advisory is acceptable).

- [ ] **Step 7: Commit**

```text
feat(ui): film database link beside the IMDb rating
```

---

### Task 4: movie-db reads the title filter from the URL

**Files:**
- Modify: `vendor/movie-db/client/src/pages/CollectionPage.tsx` (state declarations lines 16, 50)
- Verify: `vendor/movie-db` client build

**Interfaces:**
- Consumes: `?q=<title>` from Task 3's iframe URL, forwarded by the app's `/movie-db/{path:path}` proxy (query passthrough at `app.py:7216`).
- Produces: the existing `q` state is initialised from the URL; all existing filters and detail dialogs are unchanged.

- [ ] **Step 1: Move the search-params hook above the filter state**

In `vendor/movie-db/client/src/pages/CollectionPage.tsx`, the current top of the component has:

```tsx
  const [q, setQ] = useState("");
```

Insert immediately **before** it:

```tsx
  const [searchParams, setSearchParams] = useSearchParams();
```

and replace the `q` line with:

```tsx
  const [q, setQ] = useState(() => searchParams.get("q") ?? "");
```

- [ ] **Step 2: Remove the old duplicate declaration**

Delete the later line (around line 50):

```tsx
  const [searchParams, setSearchParams] = useSearchParams();
```

No other lines change; `fehlt`, filters, pagination, and the detail modal remain as they are.

- [ ] **Step 3: Build the client**

Run: `cd vendor/movie-db && npm run build -w client`
Expected: build succeeds with no TypeScript errors.

- [ ] **Step 4: Commit**

```text
feat(movie-db): accept a title filter from the URL
```

---

### Task 5: Final verification and handoff

**Files:** none (verification only).

- [ ] **Step 1: Backend checks**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_search.py tests/test_app.py -k "works_entry_carries or bad_works_row or library or imdb"`
Expected: PASS; note that the two pre-existing `worker.complete` route failures (`test_library_metadata_filters_and_sorts_across_the_full_index`, `test_library_series_route_filters_sorts_and_pages`) fail on HEAD without these edits and are not caused by this feature.

- [ ] **Step 2: Frontend checks**

Run: `cd frontend && npx vitest run && npx vue-tsc --noEmit && npm run build`
Expected: PASS.

- [ ] **Step 3: Self-review against the spec**

Check: icon appears only with a works entry and permission; repeat clicks reload; read-only role hidden; README updated; both images need a rebuild; no external movie-db repository touched.

- [ ] **Step 4: Push and hand off**

Run: `git push`.
Report to the user: both the app image and the movie-db image must be rebuilt/restarted; live proof = Inception in the All view has the second icon, one click opens Film database filtered to Inception, one more click opens the detail dialog.

---

## Self-review

- Spec coverage: every spec section maps to Tasks 1-5 (backend identity, core state, icon/iframe, movie-db URL, error cases in Task 1/3, tests, README, two-container rebuild).
- Placeholder scan: no TBD/TODO; all code steps contain exact snippets, paths, commands and expected results.
- Type consistency: `film_db_tmdb_id`, `movieDbSearch`, `openFilmInMovieDb`, `movieDbIframeSrc`, `MovieDbSearchRequest` are named identically in producing and consuming tasks.
