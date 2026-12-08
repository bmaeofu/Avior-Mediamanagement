# Integrated modules: independence and original parity

Audit date: 2026-12-07. Scope: every module in `src/avior_mediamanagement` that is a port or
integration of code from `avior-go`, `avior-dedup`, `movie_nfo_lib` or `movie-db`, plus the
vendored `vendor/movie-db`.

## 1. What is a port, and where it came from

| Local module | Origin | Local tests |
|---|---|---|
| `avior.py` (`AviorMongoRepository`) | `avior-go` Mongo-backed exclusion/duplicate configuration | `test_avior.py` |
| `avior_filename.py` | `movie_metadata.avior_naming` (shared Go name formation since v1.2.0); origin `avior-go/media/media.go` | `test_avior_filename.py`, `test_avior_go_conformance.py` |
| `library.py` (`duplicate_key`, `normalize_title`, sidecar/year helpers) | Go key from `movie_metadata.avior_naming` (shared since v1.2.0), `.txt` parsing from `movie_metadata.metadata` | `test_library.py`, `test_avior_go_conformance.py`, `test_shared_library_conformance.py` |
| `log_metadata.py` (format detection and assembly only) | `avior-go/media` log format; error/audio facts from `movie_metadata.recording_log` (shared since v1.1.0) | `test_log_metadata.py`, `test_avior_conformance.py` |
| `maintenance.py`, `probe.py`, `media_moves.py` | `avior-go/worker`, `avior-go/tools` | `test_maintenance.py`, `test_media_moves.py` |
| `planner.py` (audio/resolution/length verdicts) | `avior-go/comparator` | `test_planner.py` |
| `rules.py`, `pending.py`, `library_metadata*` | `movie_nfo_lib`: `.txt` parsing, raw text and NFO ratings (`ratings_map`, shared since v1.2.0) | `test_rules.py`, `test_pending.py`, `test_library_metadata*` |
| `works.py`, `media_marks.py`, proxy in `app.py` | `movie-db` (`collection/works`, user data, trusted headers) | `test_works.py`, `test_media_marks.py`, `test_app.py` |
| `vendor/movie-db` | plain copy of `movie-db` | 18 original server test files |

## 2. Independence from external software

There is **no Go runtime** and **no Node runtime for the Python service**. Node 24 builds the
frontend assets; Node 20 runs only the vendored film database container. The following
dependencies are real and must be stated plainly:

| Dependency | Where | Category | Notes |
|---|---|---|---|
| `movie_nfo_lib` (shared library) | `library.py`, `pending.py`, `rules.py`, `library_metadata_worker.py`, `app.py` | allowed exception | Installed from a public Git tag at image build; metadata parsing is delegated, not reimplemented. `GIT_TOKEN` is optional for private forks. |
| DVBMS HTTP/XML | `dvbms.py` | app orchestration | Core timer service integration, mocked in tests. |
| Ollama / OpenAI-compatible HTTP | `chat.py`, `rules.py` | app orchestration | Optional classifier; chat requires an endpoint. |
| Authentik OIDC (Authlib) | `oidc.py`, `auth_service.py` | app orchestration | Optional, disabled without issuer configuration. |
| MongoDB | `avior.py` | optional port | Only when `avior_go.mongo_url` is set; reads fail closed. `avior-go` itself needs it; this app does not require it. |
| `ffprobe` binary | `probe.py` | port | Only external binary invoked by application logic; injected through `ProbeCache`, so tests never call it. |
| `git` binary | `app.py:_git_commit` | build metadata | Runtime call falls back to `.deploy-sha`; the image removes `.git`. |
| `movie-db` HTTP | `app.py` (`MOVIE_DB_URL`) | app orchestration | Optional; supplies the works copy and the embedded film database. |
| `/move_transcoded/config.yaml` | `genres.py` | optional read | Missing or broken file falls back to built-in rules. |

**Vendored `vendor/movie-db` is not independent of external software.** It runs on Node 20 with
Express and the native `better-sqlite3` addon; it calls TMDB and optionally OMDb over HTTP and
can connect to Kodi's MySQL database (`kodiSync.ts`, admin/collection routes). This is the
architecture approved earlier (second container behind the FastAPI proxy). It conflicts with a
literal reading of "all integrated modules completely independent of external software";
making it independent would mean porting the Express API to Python, which was explicitly
rejected in that plan. **Decision needed from the operator** before changing it.

After CRLF normalization, 16 tracked files differ between `vendor/movie-db` and `C:/repos/movie-db`:
integration additions (multi-root media paths, poster lookup, i18n, no-login client, compose
container name). All 18 original server test files are present.

## 3. Shared-library priority, measured

`movie_nfo_lib` owns sidecar metadata parsing; those calls are direct delegations:

- `rules.py:txt_info_line_and_year` → `extract_txt_meta_year_and_countries`; all ten Go year
  vectors match.
- `library.py:sidecar_fields` → `extract_txt_metadata`; the carried-over `Die Löwin` fixture
  yields `(2024, "Spielfilm Deutschland/Estland/Lettland 2024", 100)`.

Four helpers look like shared-library duplicates but have different contracts. `test_shared_library_conformance.py`
pins the measured result on examples:

| Local helper | Shared counterpart | Verdict |
|---|---|---|
| `library.normalize_title` | `text_utils.normalize_title` | Not interchangeable: local mirrors Go's `DuplicateNameKey` (`terraxmars` vs shared `terra x mars`; `ß` preserved). |
| `library.decode_sidecar` | `text_utils.read_text` | Not interchangeable: local returns decoded text with line breaks; shared returns stripped line lists. |
| `library._sidecar_description` | `text_utils.extract_description` | Not interchangeable: local keeps DVBMS `|` fields as paragraphs and the old-log fallback; shared truncates at `[`. |
| `library_metadata_worker.nfo_ratings` | `nfo_xml.get_rating` | Agrees for present ratings (votes decide duplicates); differs for absent ratings (`None` vs `0.0/0`). Missing must stay unknown so filters do not match it. |

Replacing any of these blindly would break Avior-Go parity or the UI contract; the tests record
the divergence and the reason.

## 4. Parity fixes and carried-over tests

Two real divergences from the Go originals were found and fixed in `library.py`:

- `duplicate_key` now strips Avior-Go's trailing quality suffix (`(720p, STEREO)`, `(5.1)`, …)
  exactly as `media.DuplicateKeyFor` does; a `(YYYY)` year suffix is never stripped.
- `normalize_title` uses `str.lower` rather than `casefold`, matching Go's `unicode.ToLower`
  (`Ä Ö Ü ß 2024` → `äöüß2024`). Checked before the change: zero of 69,681 live library names
  and zero stored marks/aliases contain `ß`, so no data migration was needed.

Carried-over test material:

| Test file | Source | Result |
|---|---|---|
| `test_avior_go_conformance.py` | 35 vectors from `media_test.go` and `year_test.go` | 35 passed |
| `test_avior_go_fixtures.py` | 5 byte-identical fixture files from `avior-go/test/identical year same name` (video + siblings), 6 tests | 6 passed |
| `test_shared_library_conformance.py` | measured local vs shared library on concrete examples, 8 tests | 8 passed |
| `test_avior_conformance.py` (existing) | `avior-dedup` scanner on log fixtures | 3 passed |

The original fixture has a trailing space before `.ts` but none before `.txt`/`.log`; the Go
reader builds `stem + ".txt"` from the same name, so both implementations see the same mismatch.
The fixture test asserts that behaviour and normalizes the copy in `tmp_path` for the production
case the Go `realcase_test.go` describes.

`avior-dedup/test-data/dedupe` (1.6 GB, two videos over 700 MB each) was **not** copied:
GitHub rejects single files above 100 MB. Its behaviour is already covered by the optional
`avior-dedup` conformance test and by `movie_nfo_lib`'s own tests in that repository.
