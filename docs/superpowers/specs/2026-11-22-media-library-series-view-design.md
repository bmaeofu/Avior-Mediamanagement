# Media Library Series Overview Design

## Goal

Add a series catalog to the Media Library so an operator can find a recorded series, see its known season and episode counts, filter the catalog, and open the existing Series Episodes view with that series selected.

## Current behavior and root cause

The Media Library currently has `All` and `Series` subviews. The `Series` subview is the existing detail view: the operator enters a series name, then sees the library episodes, planned recordings, and upcoming airings. It has no catalog of recorded series.

The library endpoint filters the complete recording index but returns at most 500 recording rows per request. Grouping those pages in the browser would either produce incomplete series totals or require repeated full-library queries. The series catalog therefore needs a server-side aggregation over the complete index, before pagination.

The current `series_episodes()` title splitter also treats any segment ending in `(digits)` as the series segment. For `Morden im Norden - Am Abgrund (2024)`, that can mistake the episode's year suffix for a series marker. The shared title parser must distinguish this form from marker-bearing series names so the approved example groups under `Morden im Norden`.

## Observed sidecar evidence

The two supplied `.txt` files have the same `Title` and `Series` values, and their plot text before the `||` broadcast metadata is exactly identical (430 characters after decoding). Their `Info` values differ: `Deutschland 2023` versus `Spielfilm Deutschland 2024`. This supports treating the files as the same series episode despite the filename suffix. It does not prove which process added `(2024)` to the filename.

Descriptions are corroborating evidence, not an independent episode identity key. The catalog does not automatically merge different episode titles based on exact or semantic description similarity.

## Approved architecture

Keep the feature inside the Media Library. Its subviews become `All`, `Series Episodes` (the current detail view), and `Series` (the new catalog). Do not add a top-level navigation item or change the Media Library role policy.

Add a server-side series-catalog procedure and a `GET /api/library/series` endpoint. The procedure reads the complete indexed library once, shares the existing metadata/filter semantics, aggregates series totals, applies query filters to recordings, globally sorts the resulting series rows, then paginates. It must not build the catalog by fetching pages of `/api/library`.

Use a shared title-splitting helper from both the existing `series_episodes()` procedure and the new catalog, so the detail view and catalog use the same series identity and episode title. Preserve the existing marker-bearing-segment behavior used to distinguish spin-offs. When the main-title prefix resolves to an already recognized series, a terminal four-digit year suffix on the episode part must not override that series identity; compare the episode using a normalized yearless key so metadata variants do not create a second episode.

## Episode identity and counts

- The library's indexed video files (`.mkv` and `.mp4`) are the episode candidates. Adjacent `.log` and `.txt` sidecars are metadata, not additional recordings or episodes.
- An unmarked `Main title - Episode title` is a valid episode when `Main title` resolves to an already recognized series. It needs no season or episode number, and a single recording can add an episode to that known series. A dash alone does not establish an arbitrary new series.
- In `Morden im Norden - Am Abgrund (2024)`, `Morden im Norden` is the recognized series and `Am Abgrund` is the episode. If the index already contains `Am Abgrund` without a year suffix or with a different year suffix, this recording is the same episode, not a second one. The matching description corroborates that identity; descriptions do not merge otherwise different episode-title keys.
- Where an explicit episode marker identifies a later segment as a spin-off title, keep using that segment as the series identity, as the existing Series Episodes view does.
- Group series case-insensitively by the normalized series key and display the readable series label.
- Count unique normalized episode identities, not file copies. Under a recognized series, a terminal four-digit year suffix is ignored for episode matching, so year variants of the same episode do not increase the count.
- Count unique season numbers only when the configured marker provides a season. A series with no known season number returns a missing value and displays `—`.
- Counts are full-library totals. Active filters determine which series rows are included; they do not shrink the Seasons or Episodes values.

## Filters

The catalog has independent filter state from `All` and provides exactly these filters:

- **Genre** — use the existing library genre derivation and matching semantics.
- **Year from / Year to** — use the existing recording release-year value and inclusive range behavior.
- **Mark Status** — use the signed-in account's existing work-level watch status.
- **Recorded from / Recorded to** — use the existing indexed recording date and inclusive range behavior.

Filters combine with AND for an individual recording. A series appears when at least one of its recordings matches every active filter. Missing year or recorded-date values do not match an active corresponding range filter, matching the existing library behavior. The series' displayed counts still include all its indexed episodes, including episodes that do not match the filters.

## API contract

`GET /api/library/series` accepts the filter parameters above plus `limit`, `offset`, and a sort field/direction. The initial sort is series name ascending. Supported sort columns are series name, known season count, and unique episode count; missing season counts sort last. The response includes the paged rows and the total matching series count.

Each row contains the readable series name, a normalized identity key, the known season count (nullable), and the unique episode count. The endpoint follows the existing Media Library authorization policy and uses the existing service snapshot and metadata/marks sources; it performs no sidecar or media-file reads on the request path.

## Frontend behavior

- Rename the existing subview control to **Series Episodes** and keep its current detail content.
- Add the **Series** subview with the four independent filters and a paged table containing **Series**, **Seasons**, and **Episodes**.
- Every data column sorts in both directions. Names sort case-insensitively, counts numerically, and missing values last. The table has its own sort state. The action column is not sortable.
- A row action sets the existing Series Episodes name field to that row's series name, switches to Series Episodes, and invokes the existing loader. It must not create a second detail-loading path.
- Use the existing loading, error, empty-state, and English/German translation patterns.

## Verification

Backend tests cover the provided `Morden im Norden - Am Abgrund (2024)` example against an existing no-year or different-year episode, an unmarked episode added to a known series, a dashed title that does not resolve to a known series, marker-based spin-off grouping, duplicate copies, known and unknown season counts, full counts with active filters, and series inclusion when any one episode matches all filters. Endpoint tests cover query translation, global sorting/pagination, and existing authorization.

Frontend verification covers the new view's filter requests, independent sort state, and row-action navigation to the preselected Series Episodes detail. Run the focused backend tests, frontend typecheck, frontend tests, and frontend build. Smoke-test the actual Media Library surface in a browser when the app is available.

Update the README to describe the new subviews, episode/year parsing, counts, filters, and filter-versus-count semantics.

## Non-goals

- No changes to movie-db, authentication, user data, timer planning, recording scans, or the Media Library's access policy.
- No new series-classification threshold or rule based solely on a title separator. Use existing series recognition; a lone dashed title without a recognized series key is not a series.
- No counting or parsing of `.log` and `.txt` sidecars as episodes.
- No automatic exact or semantic description-based episode matching. Description text is corroborating evidence only; normalized series and yearless episode titles determine identity.
- No changes to the existing Series Episodes response beyond sharing the corrected title-splitting behavior.
