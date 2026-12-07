# Shared Library Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move every `.txt`/`.log`/`.nfo` extraction routine and every Avior-Go naming routine into `movie_nfo_lib`, leaving one implementation and direct imports in `avior-mediamanagement`.

**Architecture:** The shared library gains the existing `log_metadata.py` as `recording_log.py`, a new `avior_naming.py`, and small additions to `metadata.py`/`nfo_xml.py`. `normalize_title` and `QUALITY_TAG_RE` are changed centrally. The consumer keeps only cache and assembly wrappers, adapts its tests to import the library, and pins `v1.1.0`.

**Tech Stack:** Python 3.12, pytest, `movie_metadata` (private Git tag), FastAPI service, vitest/npm for the consumer frontend.

## Global Constraints

- There is **one** `normalize_title` and **one** `strip_quality_tags` in the shared library. No `avior_*` aliases, no local copies.
- `normalize_title` uses Avior-Go `DuplicateNameKey`: lowercase, only Unicode letters/digits, no spaces/underscores; `None → ""` stays for caller compatibility.
- `strip_quality_tags` keeps `(HD)`, `(SD)`, `(UHD)`, `(4K)`, `(720i)`, `(1080p, ac3)`, `(1080p, MULTI)` and additionally recognises `(720p, 5.1)`; `QUALITY_TAG_RE` is extended, not replaced.
- Tests and example media/sibling fixtures stay in `avior-mediamanagement/tests`.
- One coordinated release: library commit(s) → tag `v1.1.0` → consumer pin/removal commit.
- Shared-library commands: `cd C:/repos/movie_nfo_lib && PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q <file>`.
- Consumer commands: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q <file>`.
- Preserve CRLF when editing consumer text files with Python; shared-library files are copied verbatim where stated.

---

## File structure

| File | Responsibility |
|---|---|
| `movie_metadata/text_utils.py` | one title normaliser and one quality-tag regex/stripper |
| `movie_metadata/metadata.py` | owns description, recording date and production-year extraction |
| `movie_metadata/nfo_xml.py` | owns NFO rating lookup with `None` for missing values |
| `movie_metadata/recording_log.py` | complete log parser (`LogFacts`, `RecordingMetadata`, error/duration/audio/video facts) |
| `movie_metadata/avior_naming.py` | duplicate key, output name, tier stripping — Avior-Go parity |
| `tests/` in consumer | unchanged location of all parity and fixture tests; imports shared symbols |
| `src/avior_mediamanagement/library.py`, `planner.py`, `library_metadata_worker.py`, `app.py`, `marks.py`, `procedures.py` | thin wrappers/imports only |
| `pyproject.toml` | pin `v1.1.0` |

---

### Task 1: `normalize_title` in the shared library gets the Avior-Go rule

**Files:**
- Modify: `C:/repos/movie_nfo_lib/movie_metadata/text_utils.py:11-16`
- Test: `C:/repos/movie_nfo_lib/tests/test_text_utils.py:56-66`

**Interfaces:**
- Produces: `normalize_title(title: str | None) -> str` returning only lowercased Unicode letters/digits.

- [ ] **Step 1: Write the failing test**

Replace the assertions in `tests/test_text_utils.py` that concern `normalize_title` with:

```python
def test_normalize_title_uses_avior_go_rule() -> None:
    assert normalize_title("HELLO") == "hello"
    assert normalize_title("  hello, world!  ") == "helloworld"
    assert normalize_title("Terra X - Mars") == "terraxmars"
    assert normalize_title("Ä Ö Ü ß 2024") == "äöüß2024"
    assert normalize_title("") == ""
    assert normalize_title(None) == ""
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd C:/repos/movie_nfo_lib && PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q tests/test_text_utils.py::test_normalize_title_uses_avior_go_rule`
Expected: FAIL on `"  hello, world!  "` (currently `"hello world"`).

- [ ] **Step 3: Implement**

Replace the function body in `movie_metadata/text_utils.py`:

```python
def normalize_title(title: str | None) -> str:
    """Avior-Go DuplicateNameKey: lowercase Unicode letters and digits only.

    Only word characters that are letters or digits survive: spaces,
    punctuation and underscores do not. None returns an empty string.
    """
    if not title:
        return ""
    return "".join(character for character in title.lower() if character.isalnum())
```

- [ ] **Step 4: Run the tests**

Run: `cd C:/repos/movie_nfo_lib && PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q`
Expected: 171 passed (same count: assertions changed, not the test count), 2 warnings.

- [ ] **Step 5: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/text_utils.py tests/test_text_utils.py
git commit -m "feat(text): normalize titles with the Avior-Go duplicate key rule"
```

---

### Task 2: Extend `QUALITY_TAG_RE` for numeric audio labels

**Files:**
- Modify: `C:/repos/movie_nfo_lib/movie_metadata/text_utils.py:160-164`
- Test: `C:/repos/movie_nfo_lib/tests/test_quality_tags.py`
- Modify: `C:/repos/movie_nfo_lib/AGENTS.md:66-77`

**Interfaces:**
- Produces: unchanged `strip_quality_tags(text: str | None) -> str`; `(720p, 5.1)` now stripped.

- [ ] **Step 1: Write the failing test**

Add to the parameter list in `tests/test_quality_tags.py`:

```python
    ("Film (720p, 5.1)", "Film"),
    ("Nur mit Euch! (720p, STEREO)", "Nur mit Euch!"),
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd C:/repos/movie_nfo_lib && PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q tests/test_quality_tags.py`
Expected: FAIL for `Film (720p, 5.1)` (regex does not allow `.`).

- [ ] **Step 3: Implement**

```python
QUALITY_TAG_RE = re.compile(
    r"\s*\((?:sd|hd|uhd|4k|\d{3,4}[pi])(?:\s*,\s*[a-z0-9. ]+)?\)\s*$",
    re.IGNORECASE,
)

_QUALITY_TAG_INNER_RE = re.compile(
    r"(?:sd|hd|uhd|4k|\d{3,4}[pi])(?:\s*,\s*[a-z0-9. ]+)?",
    re.IGNORECASE,
)
```

Update `AGENTS.md` section 2.3: keep the “all consumers share this rule” statement, replace the literal old regex with the new one, and state that numeric audio labels such as `5.1` are part of the tag and that the rule may only be changed in this repository with consumer tests run.

- [ ] **Step 4: Run the tests**

Run: `cd C:/repos/movie_nfo_lib && PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q tests/test_quality_tags.py tests/test_text_utils.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/text_utils.py tests/test_quality_tags.py AGENTS.md
git commit -m "fix(text): recognise numeric audio quality tags"
```

---

### Task 3: `metadata.py` owns description, recording date and the production-year override

**Files:**
- Modify: `C:/repos/movie_nfo_lib/movie_metadata/metadata.py:1404-1490`
- Test: `C:/repos/DVBviewer_timer/tests/test_avior_go_fixtures.py`

**Interfaces:**
- Produces `description_paragraphs(recording_path: str | os.PathLike[str]) -> str | None`,
  `recording_date(recording_path: str | os.PathLike[str]) -> str | None`, and a `year` from
  `extract_txt_metadata` that prefers a trailing year in `description_meta_line`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_avior_go_fixtures.py`:

```python
from movie_metadata.metadata import description_paragraphs, recording_date


def test_shared_library_supplies_description_and_recording_date(normalized_recording: Path) -> None:
    description = description_paragraphs(normalized_recording)
    assert description is not None
    assert "Sanitäterin Helena" in description
    assert "\n" in description
    assert recording_date(normalized_recording) == "2026-08-03T23:00:00"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_avior_go_fixtures.py::test_shared_library_supplies_description_and_recording_date`
Expected: FAIL with `ImportError` (functions do not exist yet).

- [ ] **Step 3: Implement in `metadata.py`**

Add `from datetime import datetime` and these module-level patterns after the existing imports:

```python
_DESCRIPTION_FIELD = re.compile(r"^Description=(.*)$", re.MULTILINE)
_DATE_FIELD = re.compile(r"^Date=(\d{2})\.(\d{2})\.(\d{4})", re.MULTILINE)
_TIME_FIELD = re.compile(r"^Time=(\d{2}):(\d{2})(?::(\d{2}))?", re.MULTILINE)
_CREATED_FIELD = re.compile(
    r"^Created=(\d{2})\.(\d{2})\.(\d{4})(?:[ \t]+(\d{2}):(\d{2})(?::(\d{2}))?)?",
    re.MULTILINE,
)
_PRODUCTION_YEAR_AT_END = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:[,\])]|$)")
_START_LINE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}\s+Start", re.MULTILINE)
```

Add the functions:

```python
def _base_path(recording: str | os.PathLike[str]) -> str:
    return os.path.splitext(os.fspath(recording))[0]


def _iso_recorded_at(day, month, year, hour=None, minute=None, second=None) -> str | None:
    value = f"{year}-{month}-{day}"
    has_time = hour is not None and minute is not None
    if has_time:
        value += f"T{hour}:{minute}:{second or '00'}"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat(timespec="seconds") if has_time else parsed.date().isoformat()


def description_paragraphs(recording: str | os.PathLike[str]) -> str | None:
    """DVBMS Description= as paragraphs; old .log header as fallback."""
    base = _base_path(recording)
    if os.path.exists(base + ".txt"):
        try:
            text = "\n".join(read_text(base + ".txt"))
        except OSError:
            text = ""
        match = _DESCRIPTION_FIELD.search(text)
        if match and match.group(1).strip():
            return "\n".join(part.strip() for part in match.group(1).split("|"))
    log_path = base + ".log"
    if not os.path.exists(log_path):
        return None
    try:
        lines = read_text(log_path)
    except OSError:
        return None
    start = next((i for i, line in enumerate(lines) if _START_LINE.search(line)), len(lines))
    plot = max(lines[:start], key=len, default="")
    return plot if len(plot) >= 40 else None


def recording_date(recording: str | os.PathLike[str]) -> str | None:
    """Recording date from .txt (Date/Time, then Created) or the old .log header."""
    base = _base_path(recording)
    if os.path.exists(base + ".txt"):
        try:
            text = "\n".join(read_text(base + ".txt"))
        except OSError:
            text = ""
        date = _DATE_FIELD.search(text)
        if date is not None:
            clock = _TIME_FIELD.search(text)
            result = _iso_recorded_at(
                *date.groups(), *(clock.groups() if clock is not None else (None, None, None))
            )
            if result is not None:
                return result
        created = _CREATED_FIELD.search(text)
        if created is not None:
            return _iso_recorded_at(*created.groups())
    log_path = base + ".log"
    if not os.path.exists(log_path):
        return None
    try:
        text = "\n".join(read_text(log_path))
    except OSError:
        return None
    match = re.search(r"\b(\d{2})\.(\d{2})\.(\d{4})\b", text.split("Start", 1)[0])
    return f"{match.group(3)}-{match.group(2)}-{match.group(1)}" if match else None
```

In `extract_txt_metadata`, immediately after the call to `extract_txt_meta_year_and_countries`, add:

```python
    if description_meta_line:
        production_year = _PRODUCTION_YEAR_AT_END.search(description_meta_line)
        if production_year is not None:
            meta_year = production_year.group(1)
```

- [ ] **Step 4: Run the tests**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_avior_go_fixtures.py`
Expected: all 7 tests pass (6 existing + the new one).

- [ ] **Step 5: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/metadata.py
git commit -m "feat(metadata): own description, recording date and production year"
cd C:/repos/DVBviewer_timer
git add tests/test_avior_go_fixtures.py
git commit -m "test: assert shared description and recording-date extraction"
```

---

### Task 4: Move the complete log parser into the shared library

**Files:**
- Create: `C:/repos/movie_nfo_lib/movie_metadata/recording_log.py`
- Modify: `C:/repos/DVBviewer_timer/tests/test_log_metadata.py`, `tests/test_avior_conformance.py`

**Interfaces:**
- Produces: `LogFacts`, `RecordingMetadata`, `count_log_errors`, `parse_log_facts`, `parse_current_log`, `is_current_log_format`, `is_complete_log`, `log_video_resolution`, `audio_state_from_line`, `multichannel_state`, `is_multichannel_log`, `recording_start_window`.

- [ ] **Step 1: Copy the module verbatim**

```bash
cp C:/repos/DVBviewer_timer/src/avior_mediamanagement/log_metadata.py C:/repos/movie_nfo_lib/movie_metadata/recording_log.py
```

- [ ] **Step 2: Adapt the consumer tests**

In both test files replace:

```python
from avior_mediamanagement.log_metadata import ...
```

with:

```python
from movie_metadata.recording_log import ...
```

- [ ] **Step 3: Run the tests**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_log_metadata.py tests/test_avior_conformance.py`
Expected: all tests pass against the moved module.

- [ ] **Step 4: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/recording_log.py
git commit -m "feat: move recorder log extraction into the shared library"
cd C:/repos/DVBviewer_timer
git add tests/test_log_metadata.py tests/test_avior_conformance.py
git commit -m "test: import log extraction from the shared library"
```

---

### Task 5: Move Avior-Go naming into the shared library

**Files:**
- Create: `C:/repos/movie_nfo_lib/movie_metadata/avior_naming.py`
- Modify: `C:/repos/DVBviewer_timer/tests/test_avior_go_conformance.py`, `tests/test_avior_filename.py`, `tests/test_shared_library_conformance.py`

**Interfaces:**
- Produces: `duplicate_key(name: str, patterns: Sequence[str] = ()) -> str`,
  `clean_avior_name`, `clean_avior_subtitle`, `build_avior_output_name`, `name_without_tier(name: str) -> str`.

- [ ] **Step 1: Write the failing test**

At the top of `tests/test_avior_go_conformance.py` replace the local imports with:

```python
from movie_metadata.avior_naming import build_avior_output_name, duplicate_key
from movie_metadata.text_utils import normalize_title
```

in `tests/test_avior_filename.py` replace `from avior_mediamanagement.avior_filename import ...` with `from movie_metadata.avior_naming import ...`, and in `tests/test_shared_library_conformance.py` replace `from avior_mediamanagement.library import normalize_title` with the same `text_utils` import. Replace that file's first test (`test_duplicate_key_normalization_is_not_the_shared_title_normalizer`) with:

```python
def test_there_is_one_title_normalizer() -> None:
    assert normalize_title("Terra X - Mars") == "terraxmars"
    assert normalize_title("Ä Ö Ü ß 2024") == "äöüß2024"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_avior_go_conformance.py`
Expected: FAIL with `ModuleNotFoundError: movie_metadata.avior_naming`.

- [ ] **Step 3: Implement `avior_naming.py`**

```python
"""Avior-Go naming and duplicate identity. One implementation, shared by all consumers."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .text_utils import normalize_title

_QUALITY_SUFFIX_KEY = re.compile(
    r"\s+\((?:\d+p|stereo|5\.1)(?:,\s*(?:\d+p|stereo|5\.1))*\)$", re.IGNORECASE
)
_TIER = re.compile(
    r"\s*\((?:sd|hd|uhd|4k|\d{3,4}[pi])(?:\s*,\s*[a-z0-9. ]+)?\)\s*$", re.IGNORECASE
)


def duplicate_key(name: str, patterns: Sequence[str] = ()) -> str:
    """Avior-Go media.DuplicateKeyFor: drop extension and quality suffix, strip patterns, key."""
    stem = name.rsplit(".", 1)[0] if "." in name else name
    stem = _QUALITY_SUFFIX_KEY.sub("", stem)
    for pattern in patterns:
        try:
            stem = re.sub(pattern, "", stem, flags=re.IGNORECASE)
        except re.error:
            continue
    return normalize_title(stem)


def _matching_terms(value: str, terms: Sequence[str]) -> list[str]:
    found = [term for term in terms if term and term in value]
    return sorted(found, key=lambda term: len(term.encode("utf-8")), reverse=True)


def _remove_illegal_chars(value: str) -> str:
    for character in "\\<>|":
        value = value.replace(character, " ")
    for character in ':?*"':
        value = value.replace(character, "")
    return value.replace("/", "_")


def clean_avior_name(name: str, name_excludes: Sequence[str] = ()) -> str:
    cleaned = name
    for term in _matching_terms(cleaned, name_excludes):
        index = cleaned.find(term)
        if index >= 0:
            cleaned = cleaned[index + len(term):].strip(" ")
    return _remove_illegal_chars(cleaned).strip(" ")


def clean_avior_subtitle(subtitle: str, subtitle_excludes: Sequence[str] = ()) -> str:
    cleaned = subtitle
    trimmed = False
    for term in _matching_terms(cleaned, subtitle_excludes):
        index = cleaned.find(term)
        if index >= 0:
            trimmed = True
            cleaned = cleaned[:index].strip(" ")
    if trimmed and cleaned.endswith("-"):
        cleaned = cleaned[:-1]
    return _remove_illegal_chars(cleaned).strip(" ")


def build_avior_output_name(
    name: str,
    subtitle: str,
    *,
    name_excludes: Sequence[str] = (),
    subtitle_excludes: Sequence[str] = (),
) -> str:
    cleaned_name = clean_avior_name(name, name_excludes)
    cleaned_subtitle = clean_avior_subtitle(subtitle, subtitle_excludes)
    if not cleaned_subtitle:
        return cleaned_name
    return f"{cleaned_name} - {cleaned_subtitle}"


def name_without_tier(name: str) -> str:
    """Name without the trailing quality tier, for marks shared across copies."""
    return _TIER.sub("", name).strip()
```

- [ ] **Step 4: Run the tests**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_avior_go_conformance.py tests/test_avior_go_fixtures.py tests/test_avior_filename.py tests/test_shared_library_conformance.py`
Expected: 35 + 7 + 4 + 8 tests pass (all).

- [ ] **Step 5: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/avior_naming.py
git commit -m "feat: move Avior-Go naming rules into the shared library"
cd C:/repos/DVBviewer_timer
git add tests/test_avior_go_conformance.py tests/test_avior_go_fixtures.py tests/test_avior_filename.py tests/test_shared_library_conformance.py
git commit -m "test: import naming rules from the shared library"
```

---

### Task 6: NFO ratings in the shared library

**Files:**
- Modify: `C:/repos/movie_nfo_lib/movie_metadata/nfo_xml.py`
- Modify: `C:/repos/DVBviewer_timer/tests/test_shared_library_conformance.py`, `tests/test_library_metadata_worker.py`

**Interfaces:**
- Produces: `ratings_map(path) -> dict[str, float | int | None]` with keys `imdb_rating`, `imdb_votes`, `tmdb_rating`, `tmdb_votes`.

- [ ] **Step 1: Write the failing test**

In `tests/test_shared_library_conformance.py` add:

```python
from movie_metadata.nfo_xml import ratings_map


def test_shared_nfo_rating_map_keeps_missing_values_null(tmp_path: Path) -> None:
    nfo = tmp_path / "film.nfo"
    nfo.write_text("<movie><ratings/></movie>", encoding="utf-8")
    assert ratings_map(nfo) == {
        "imdb_rating": None,
        "imdb_votes": None,
        "tmdb_rating": None,
        "tmdb_votes": None,
    }
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_shared_library_conformance.py::test_shared_nfo_rating_map_keeps_missing_values_null`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Implement**

```python
def ratings_map(path: str | os.PathLike[str]) -> dict[str, float | int | None]:
    """IMDb and TheMovieDB rating/votes from an NFO; missing values stay None."""
    result: dict[str, float | int | None] = {
        "imdb_rating": None, "imdb_votes": None,
        "tmdb_rating": None, "tmdb_votes": None,
    }
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return result
    ratings_node = root.find("ratings")
    if ratings_node is None:
        return result
    for key, name in (("imdb", "imdb"), ("tmdb", "themoviedb")):
        _element, value, votes = get_rating(ratings_node, name)
        result[f"{key}_rating"] = value or None
        result[f"{key}_votes"] = votes or None
    return result
```

- [ ] **Step 4: Run the tests**

Run: `cd C:/repos/DVBviewer_timer && PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_shared_library_conformance.py tests/test_library_metadata_worker.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
cd C:/repos/movie_nfo_lib
git add movie_metadata/nfo_xml.py
git commit -m "feat(nfo): expose rating map with null for missing values"
cd C:/repos/DVBviewer_timer
git add tests/test_shared_library_conformance.py tests/test_library_metadata_worker.py
git commit -m "test: use the shared NFO rating map"
```

---

### Task 7: Tag the library release

**Files:** none.

**Interfaces:**
- Produces: tag `v1.1.0` on `movie_nfo_lib/master`; the release bumper may open pin PRs.

- [ ] **Step 1: Verify the library is clean and green**

```bash
cd C:/repos/movie_nfo_lib
git status -sb
PYTHONPATH="C:/repos/movie_nfo_lib" C:/repos/DVBviewer_timer/.venv/Scripts/python.exe -m pytest -q
```
Expected: `## master...origin/master`, no diffs, all tests pass.

- [ ] **Step 2: Push and tag**

```bash
cd C:/repos/movie_nfo_lib
git push origin master
git tag v1.1.0
git push origin v1.1.0
```

Expected: tag appears on `origin`. Do not merge any automation PR into the consumer manually in this step.

---

### Task 8: Consumer uses only the shared functions

**Files:**
- Delete: `C:/repos/DVBviewer_timer/src/avior_mediamanagement/log_metadata.py`
- Modify: `library.py`, `planner.py`, `library_metadata_worker.py`, `app.py`, `marks.py`, `procedures.py`, `pyproject.toml`
- Modify: `README.md`, `docs/module-conformance.md`

**Interfaces:**
- Consumes: all shared symbols from Tasks 1-6.
- Produces: no extraction/naming definitions in `src/`.

- [ ] **Step 1: Switch imports before deleting code**

In `app.py` replace `from .log_metadata import LogFacts` with `from movie_metadata.recording_log import LogFacts`; in `maintenance.py` replace `from .log_metadata import ...` with `from movie_metadata.recording_log import ...`; in `library.py` replace `from .log_metadata import ...` with the shared imports and add:

```python
from movie_metadata.avior_naming import duplicate_key, name_without_tier
from movie_metadata.metadata import (
    description_paragraphs,
    extract_txt_metadata,
    recording_date,
)
from movie_metadata.nfo_xml import ratings_map
from movie_metadata.recording_log import LogFacts, RecordingMetadata, parse_log_facts
from movie_metadata.text_utils import normalize_title
```

- [ ] **Step 2: Remove local definitions**

Remove from `library.py`: `normalize_title`, `duplicate_key`, `_QUALITY_SUFFIX_KEY`, `_YEAR_SUFFIX`, `decode_sidecar`, `read_text_file`, `_description_from_log`, `_sidecar_description`, `_sidecar_fields`, `movie_year`, `_sidecar_recorded_at`, `_sidecar_recorded_at` helper regexes, `_log_recorded_at`. Keep `sidecar_path`, `sidecar_kinds`, `read_sidecar`, `sidecar_year`, `sidecar_recorded_at`, `log_recorded_at`, `log_facts`, `log_facts_for` as cache/path wrappers calling `movie_metadata`. The year wrappers become:

```python
@lru_cache(maxsize=8192)
def _sidecar_fields(base: str, modified: float) -> tuple[int | None, str | None, int | None]:
    extracted = extract_txt_metadata(base) or {}
    try:
        year = int(str(extracted.get("year"))) if extracted.get("year") else None
    except ValueError:
        year = None
    try:
        duration = int(str(extracted.get("duration"))) if extracted.get("duration") else None
    except ValueError:
        duration = None
    return year, extracted.get("info_line") or None, duration
```

`sidecar_recorded_at` and `log_recorded_at` keep their mtime cache and call `recording_date(recording)`; `read_sidecar(..., "description")` calls `description_paragraphs(recording)`.
Remove from `planner.py`: `_QUALITY_TIER`, `name_without_tier`.
Remove from `library_metadata_worker.py`: `nfo_ratings`; use `ratings_map`.
Delete `src/avior_mediamanagement/log_metadata.py`.

- [ ] **Step 3: Update the pin**

In `pyproject.toml` change:

```toml
"movie-metadata @ git+https://github.com/bmaeofu/movie_nfo_lib.git@v1.0.81",
```

to:

```toml
"movie-metadata @ git+https://github.com/bmaeofu/movie_nfo_lib.git@v1.1.0",
```

- [ ] **Step 4: Verify no local definitions remain**

```bash
cd C:/repos/DVBviewer_timer
grep -rn "def normalize_title\|def duplicate_key\|def name_without_tier\|def count_log_errors\|def parse_log_facts\|def nfo_ratings\|def _sidecar_description" src/avior_mediamanagement
```
Expected: no output.

- [ ] **Step 5: Run tests and build**

```bash
cd C:/repos/DVBviewer_timer
PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q
cd frontend && npx vue-tsc --noEmit && npx vitest run && npm run build
```
Expected: all previously green tests still pass; the five documented pre-existing failures (three chat-readiness, two metadata-worker timing) may remain.

- [ ] **Step 6: Commit and push**

```bash
cd C:/repos/DVBviewer_timer
git add -A src/avior_mediamanagement pyproject.toml README.md docs/module-conformance.md
git commit -m "refactor: use shared library for all extraction and naming"
git push origin main
```

---

### Task 9: Verify the deployment

**Files:** none.

- [ ] **Step 1: Wait for the Komodo rollout, then check health**

```bash
curl -s https://tc.schieggs.eu/api/health
```
Expected: `library` version `1.1.0` (or the git ref `v1.1.0`) and the current app commit.

- [ ] **Step 2: Smoke check the extracted fields**

In the running UI, open RECINFO for a recording with `.txt` and `.log`; description paragraphs, year, duration and error count must match the values shown before the move. The chat question about a TMDB rating must still work.

---

## Self-review

- Spec coverage: Tasks 1-6 cover every shared-library change; Task 7 the tag; Task 8 the consumer removal and pin; Task 9 deployment verification.
- Placeholder scan: no TBD/TODO; every code-changing step shows the exact code or an exact copy command.
- Type consistency: `normalize_title(str | None) -> str`, `duplicate_key(str, Sequence[str]) -> str`, `ratings_map(path) -> dict[str, float | int | None]`, `description_paragraphs/recording_date(path) -> str | None` are used with the same signatures in Tasks 3-8.
