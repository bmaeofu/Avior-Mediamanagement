# Film database link in the Media Library IMDb column — design

Date: 2026-12-20
Status: approved architecture (user chose "open tab, prefilter by title")

## Goal

In the Media Library's All view, a recording that has an entry in the film database
shows a second small icon next to the existing external IMDb link. Clicking it
switches to the app's **Film database** tab and opens that tab's collection filtered
by the recording's title, so one more click on the film opens its detail dialog.

## Chosen approach and rejected alternatives

- **Chosen (B):** tab switch + title prefilter. Requires a small change in the
  `vendor/movie-db` client plus the app; the movie-db container must be rebuilt.
- **A (rejected by user):** open the film's detail dialog directly. Needs a deeper
  movie-db change (`?film=<tmdb_id>` → `setDetail`) and rebuild as well.
- **C (rejected):** switch tab only. No movie-db change/rebuild but no link to the
  entry, just to the tab.

Current state (verified):
- `frontend/src/views/LibraryView.vue:1124-1139` renders the IMDb rating and the
  `https://www.imdb.com/find/?q=...` external link.
- `frontend/src/views/MovieDbView.vue:11` is a plain iframe on `/movie-db/`.
- `vendor/movie-db/client/src/pages/CollectionPage.tsx:16,217` has local `q` title
  filter state and sends it to the server-side collection query; only `fehlt`
  is read from the URL (`:50-51`). No existing deep link.
- `vendor/movie-db/client/src/App.tsx:20-35` uses BrowserRouter with basename;
  the app proxies `/movie-db/*` including query parameters
  (`src/avior_mediamanagement/app.py:7192-7225`).
- The film database's file list is mirrored in `state/works.sqlite`; with 22,904
  rows, both Inception recordings in the screenshot match exact paths with
  `tmdb_id=27205`. This mirror is the app's existing source of film-db identity
  and IMDb rating (`README.md:261`, `procedures.py:2117-2119`).

## Architecture and components

### Backend: per-row film-db identity

- `library_search()` gains no new parameter; the existing
  `tmdb_of: Callable[[str], int | None]` callback is used. The library route
  (`app.py:4806-4836`) passes `service.works.tmdb_for` **always** instead of only
  when mark filters are active (mark filters keep working unchanged).
- Row assembly (`procedures.py:2390-2409`) adds
  `"film_db_tmdb_id": <id or None>` from one `tmdb_of(path)` call per returned
  row. A failure of that lookup is caught per row and yields `None`, so a bad
  works row cannot fail the whole listing.
- `LibraryRow` (`frontend/src/types.ts:323-358`) gains
  `film_db_tmdb_id?: number | null`.

### App shell: navigation state

- `useCoreData` gains `movieDbSearch: Ref<{ query: string; nonce: number } | null>`
  and `openFilmInMovieDb(query: string)`: sets
  `{ query, nonce: Date.now() }` and `activeTab.value = "movie-db"`. The nonce
  makes repeated clicks on the same title reload the iframe.
- A pure exported helper `movieDbIframeSrc(search)` builds
  `/movie-db/?q=<encoded query>&_=<nonce>`; the nonce is ignored by movie-db.
- `useAppState` exposes core as it already does; no new context.

### LibraryView: the link

- In the `#cell-imdb` template, after the current IMDb `<a>`, add a link shown
  only when `row.film_db_tmdb_id != null` **and** the caller may see the
  movie-db tab (`core.visibleTabs.value.some((tab) => tab.value === "movie-db")`).
- It looks like the existing icon link: `<v-icon size="16">mdi-database-search</v-icon>`,
  title `t("Open in film database")`, German "In der Filmdatenbank öffnen".
  `:href` points at `/movie-db/?q=<encoded title>` for a real link target;
  `@click.stop.prevent="core.openFilmInMovieDb(row.name)"` does the in-app tab
  switch without navigating away from the SPA. Row selection must not change
  (`@click.stop`).
- Films without a works entry show no second icon; films with an entry but no
  IMDb rating show it (entry, not rating, is the condition).

### MovieDbView / vendor client

- `MovieDbView.vue` uses `useAppState()` and binds the iframe `:src` to
  `movieDbIframeSrc(core.movieDbSearch.value)` plus a `:key` of the nonce so
  each link click remounts the iframe. When no link was used, `src` stays
  `/movie-db/` — existing behaviour unchanged.
- `vendor/movie-db/client/src/pages/CollectionPage.tsx`: initialise the existing
  `q` state from `searchParams.get("q") ?? ""` by moving the `useSearchParams()`
  call above the state declarations. No change to filters, API, or detail modal.
  Changes stay in this repository (the external movie-db repository is retired).

## Data flow

IMDb cell → `core.openFilmInMovieDb(row.name)` → core state + activeTab →
`MovieDbView` iframe `/movie-db/?q=Inception&_<nonce>` → proxy forwards headers
and query → `CollectionPage` `q` state → existing server-side collection filter →
filtered film list. `film_db_tmdb_id` is only the "has entry" flag; the filter
uses the visible title, matching the user's chosen behaviour.

## Error handling / edge cases

- works lookup failure → `None`, no second icon; listing still loads.
- No works entry for path → no icon.
- Read-only role: no movie-db tab in `visibleTabs` → no icon (the tab is also
  forbidden by the proxy with 403).
- Repeated click on the same title → nonce forces iframe reload.
- Same title on several recordings → both links lead to the same filtered list;
  the user picks the intended film (per approved option B).
- Direct navigation to `/movie-db/?q=...` without link → works as normal
  prefiltered tab; no app-side state needed.

## Testing and verification

- Backend `tests/test_library_search.py`: a row with `tmdb_of` returning an id
  carries `film_db_tmdb_id`; a row without a works entry has `None`; a callback
  raising for one path does not fail the search. Use the existing LIBRARY fixture.
- Frontend `frontend/src/composables/useCoreData.test.ts` (new): `movieDbIframeSrc`
  encodes the title and nonce, and returns `/movie-db/` for no search. No
  component-mount dependency (`@vue/test-utils` is not installed).
- Frontend `npx vue-tsc --noEmit` + `npm run build`.
- movie-db `npm run build -w client` in `vendor/movie-db` (no client unit tests).
- Live proof after rebuilding **both** images: Inception in the All view has a
  second icon; clicking it opens Film database showing only Inception; clicking
  the film in that list opens its detail dialog.
- README: document the new icon in the Film database tab section.

## Out of scope

No direct detail-dialog deep link, no changes to film-db rating logic, no new
config keys, no changes to the external movie-db repository.
