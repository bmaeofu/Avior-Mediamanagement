# Global Library Metadata Index Design

## Goal

Index the fields needed by the global Media Library search for the full library, without reading sidecars synchronously on every browser query or restricting metadata filters to an arbitrary first 500 files.

## Current behavior and root cause

`scan_library()` builds a persistent `library-index.json` primarily from filenames, directory names, and video-file mtimes. It reads a release year from the filename, but does not open sidecars. `GET /api/library` enriches only a bounded result page from adjacent `.txt`/`.log` files; this includes a sidecar-year fallback when the filename has no year. When a filter needs those values, the API examines at most 500 candidates; quality sorting separately has a cap. Consequently recorded-date, duration, and some genre queries can report partial totals and cannot sort globally.

## Approved architecture

Add a persistent SQLite metadata index keyed by the normalized library video path. On service startup, restore matching rows from SQLite using the saved library snapshot's paths and video mtimes; startup must not stat video files or read `.txt`/`.log` sidecars. A background worker processes missing or stale rows only after a full reconciliation that includes a library scan (`scan_library=true`) or an explicit Media Library rescan. It reuses existing sidecar, log, and genre readers rather than duplicating their parsing rules. Browser requests continue to use the ordinary library index for name/path/extension/`dm:` matching and filename-derived year, then use the derived metadata index for sidecar year fallback, date, genre, duration, and other log-backed filters and ordering. Account-specific rating and watch status remain queried from the marks/works database; they are not copied into the shared metadata index.

The metadata index stores the derived values required by the global search and table sorters: recorded date, sidecar year fallback, genre, duration, resolution, audio layout, error count, and log status. Filename-derived year remains in the existing library index. A row is complete for a particular video-file mtime even when a value is unavailable; unavailable facts remain NULL and sort/filter as missing. Stale rows for videos no longer in the library are removed after the current library path set is known.

## Background and persistence behavior

- The worker never runs on the request/event-loop path. A library search returns promptly with already-indexed metadata.
- Backfill proceeds in bounded batches and commits each batch. Process restart restores matching saved rows but does not resume sidecar IO; remaining rows are retried only after the next full reconciliation with a library scan or explicit Media Library rescan.
- Newly indexed videos and videos whose **video-file mtime** changed are queued for re-enrichment. This is the operator-approved invalidation rule. Sidecar-only `.txt` or `.log` changes do not invalidate a row until the video mtime changes.
- While rows remain unprocessed, search results must identify the metadata index as incomplete; do not present partial date/genre/duration totals as complete. If work is waiting for a permitted scan trigger, report it as pending rather than active progress. Once backfill finishes, metadata filters, counts, and supported sort orders cover the full matching library rather than the first 500 candidates.
- Missing or unreadable sidecars do not fail the whole job. The worker stores NULL for unavailable values and continues. Database errors are surfaced in service logs and the worker retries only on the next full library scan or explicit rescan.

## UI behavior

Keep the current search fields and meanings. Add a compact metadata status to the global-search area while backfill is incomplete, showing processed and total files. Distinguish active backfill from pending work; pending work is waiting for a full library scan or explicit rescan, and is not shown as a running progress bar. The query result count is marked partial until the worker completes; after completion it is exact. Recorded from/to continue to use the recording date, not the file mtime.

## Data sources

- Recorded date: `.txt` `Date=` plus `Time=`; `.txt` `Created=` fallback; `.log` header date fallback.
- Duration and technical log fields: existing log metadata reader.
- Year: existing filename-derived year, with `.txt`/`.log` fallback when the filename has none.
- Genre: existing directory and sidecar `Info`/genre derivation.
- Filename, path, extension, and `dm:`: existing library index and video mtime.
- Per-user rating/status: existing marks and works stores, resolved at query time.

## Verification

Regression tests must prove a search filter can find a matching row positioned beyond the previous first-500 candidate window, that background indexing does not block the API event loop, that committed batches survive service restart, and that unchanged video mtime avoids re-reading metadata while a changed video mtime refreshes it. Verify missing-sidecar behavior and that account-specific marks remain independent. Run the focused backend tests and the frontend typecheck, tests, and build.
