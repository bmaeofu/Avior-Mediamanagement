# Design: all data extraction in the shared library

Date: 2026-12-07. Status: approved by operator; implementation plan follows.

## Goal and constraints

- Every routine that extracts data from `.txt`, `.log` or `.nfo` sidecars, and every Avior-Go
  naming/identity routine, lives in `movie_nfo_lib` (`movie_metadata`). The
  `avior-mediamanagement` service contains **no** second implementation of these functions.
- There is **one** `normalize_title` and **one** `strip_quality_tags` in the shared library.
  `normalize_title` gets the Avior-Go semantics; `strip_quality_tags` keeps its existing
  coverage and is extended by the missing numeric-audio case. No `avior_*` aliases, no local copies.
- Only caching, index/API assembly and injected configuration stay in the consumer.
- Tests and example media/sibling fixtures stay in `avior-mediamanagement/tests` (operator
  decision); they import the shared functions directly.
- One coordinated release: library change + tag `v1.1.0` + consumer pin/removal. Existing
  consumers (`add_rating-ui`, `movie-scraper-ui`) use the same functions and need their
  library tests run before the tag; their expected scores for separator-only title
  differences change because `normalize_title` no longer keeps spaces.
- `movie_nfo_lib/AGENTS.md:66-77` currently marks `QUALITY_TAG_RE` as immutable. That rule is
  updated in the same change: the regex is **extended**, not replaced, so all previously
  covered tags remain covered and `(720p, 5.1)` becomes a valid tag.

## Shared library changes (`C:/repos/movie_nfo_lib`)

1. `movie_metadata/text_utils.py`
   - `normalize_title(title)` becomes Avior-Go `DuplicateNameKey`: lowercase, keep only
     Unicode letters/digits, no spaces or underscores. `None` still returns `""` for caller
     compatibility. Signature and return type unchanged.
   - `QUALITY_TAG_RE` trailing label allows a dot so numeric audio labels match:
     `[a-z0-9 .]+` instead of `[a-z0-9 ]+`. `strip_quality_tags`/`is_quality_tag` keep their
     names, signatures and public behaviour for `(HD)`, `(SD)`, `(UHD)`, `(4K)`, `(720i)`,
     `(1080p, ac3)`, `(1080p, MULTI)`; `(720p, 5.1)` is added.
   - Update `tests/test_text_utils.py` (the `"hello world"` expectation becomes `"helloworld"`)
     and `tests/test_quality_tags.py` (new `(720p, 5.1)` case). Update the AGENTS.md critical
     rule and the function docstrings to describe the current contract.
2. `movie_metadata/metadata.py`
   - Own the production-year override currently in `library._sidecar_fields`: when
     `description_meta_line` ends in `(19|20)\d{2}`, that year wins over a year inside the
     episode title. `extract_txt_metadata` returns the resolved `year`.
   - Add `description_paragraphs(recording_path)` returning the DVBMS `Description=` value split
     on `|` into stripped paragraphs, and `recording_date(recording_path)` returning the ISO date
     from `.txt` (`Created=`) or the old `.log` header. Both derive the base path with
     `os.path.splitext`, as the library's other sidecar readers do.
3. `movie_metadata/nfo_xml.py`
   - Add `ratings_map(path)` returning `{"imdb_rating", "imdb_votes", "tmdb_rating",
     "tmdb_votes"}`; absent ratings stay `None`, never `0.0/0`. Use existing `get_rating`
     internally so vote-based deduplication stays in one place.
4. `movie_metadata/recording_log.py` (new)
   - Move the complete current `src/avior_mediamanagement/log_metadata.py`: `LogFacts`,
     `RecordingMetadata`, `is_current_log_format`, `is_complete_log`, `count_log_errors`,
     `parse_current_log`, `parse_log_facts`, `log_video_resolution`, `audio_state_from_line`,
     `multichannel_state`, `is_multichannel_log`, `recording_start_window`, and the private
     duration/format helpers. The matching is generic and moves with the module;
     `include_terms`/`exclude_terms` stay caller parameters; `LogFacts.include_hits` and
     `exclude_hits` remain their derived results.
5. `movie_metadata/avior_naming.py` (new)
   - Move `duplicate_key`, `clean_avior_name`, `clean_avior_subtitle`,
     `build_avior_output_name`, `name_without_tier` and the quality-suffix regex used by
     `duplicate_key`. Import `normalize_title` and `strip_quality_tags` from `text_utils`;
     do **not** define a second normalizer.

## Consumer changes (`C:/repos/DVBviewer_timer`)

- Delete `src/avior_mediamanagement/log_metadata.py` and remove the local definitions from
  `library.py` (`normalize_title`, `duplicate_key`, `decode_sidecar`, `read_text_file`,
  `_sidecar_description`, `_description_from_log`, sidecar/year/date parsers, quality/year
  regexes), `planner.py` (`name_without_tier`, `_QUALITY_TIER`) and
  `library_metadata_worker.py` (`nfo_ratings`).
- Retain only thin cache/assembly wrappers: `library.sidecar_fields`/`sidecar_year` call
  `movie_metadata.metadata`, `library.log_facts`/`log_facts_for` call `recording_log`,
  `app.py` keeps its injected `LogFactsReader` and API assembly.
- Direct imports: `text_utils.normalize_title`, `avior_naming.duplicate_key`/`build_avior_output_name`/
  `name_without_tier`, `recording_log.LogFacts`/`parse_log_facts` etc., `metadata.extract_txt_metadata`/
  `description_paragraphs`/`recording_date`, `nfo_xml.ratings_map`.
- Pin `movie-metadata` from `v1.0.81` to `v1.1.0` in `pyproject.toml`.
- Tests remain in this repo, adapted to import shared functions:
  `test_avior_go_conformance.py` (35 vectors), `test_avior_go_fixtures.py` (6), 
  `test_shared_library_conformance.py` (8), `test_avior_conformance.py` (3),
  `test_log_metadata.py`, `test_library.py`, `test_planner.py`, `test_maintenance.py`.
- Update `docs/module-conformance.md` and README to state that extraction and naming now
  live exclusively in the shared library.

## Data flow and error handling

- Sidecar path discovery stays in the consumer (`sidecar_path`, `sidecar_kinds`, mtime cache),
  but passes the resolved base path to the shared extractors. A missing or unreadable sidecar
  returns `None`/empty fields, never raises into the scan; the existing fail-closed behaviour
  is preserved.
- `LogFacts` is created by the shared `parse_log_facts` with the same parameters; the
  consumer's include/exclude term lists and audio window remain injected configuration.
- Ratings keep `None` for missing values so server-side filters never match unrated films.
- Avior-Go parity vectors are asserted against the shared implementation after the move.

## Release sequence (single coordinated change)

1. Implement and test the library changes on `movie_nfo_lib/master`; run its full test suite
   and the consumer-side extraction/parity suites using a local `PYTHONPATH` to the library.
2. Commit/push the library change, create tag `v1.1.0` (release bumper opens pin PRs).
3. Commit/push the consumer change (pin + removal + adapted tests) on `main`.
4. Verify `python -m pytest` and `npx vitest`/`npm run build` in the consumer and confirm the
   deployed library version from `/api/health`.

## Acceptance criteria

- No extraction or naming **logic** remains in `avior-mediamanagement/src`; thin cache and
  index/API assembly wrappers that only call `movie_metadata` are allowed.
- All 35 Go vectors, 6 fixture tests, 8 shared-boundary tests and 3 avior-dedup conformance
  tests pass against `movie_metadata` v1.1.0.
- `(720p, 5.1)` is recognised as a quality tag by the shared library; `(HD)`, `(SD)`,
  `(UHD)`, `(4K)`, `(720i)`, `(1080p, ac3)` remain recognised.
- `normalize_title` returns `"terraxmars"` and `"äöüß2024"` in every consumer.
- Full Python suite and frontend checks pass; remaining known pre-existing failures are
  documented as such.
