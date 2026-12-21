# Media-Library-Genres Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the path-derived Genre filter/column to Mediapfad and add a real multi-value genre per Media Library row, filled from film DB, TMDB, siblings, EPG and an admin LLM job.

**Architecture:** The film DB's raw genres travel through the existing works sync into `works.sqlite`; an admin prefill job writes canonical genres into three new `library_metadata` columns; the library and series endpoints expose them; the UI shows Mediapfad (old value) plus a new sortable Genre column and filter in All/Series/Series Episodes and the Overview's Media Library panel.

**Tech Stack:** FastAPI + SQLite (app), Express + better-sqlite3 (movie-db), Vue 3 + Vuetify + vitest (frontend).

## Global Constraints

- Canonical vocabulary, source order and scope are fixed by `docs/superpowers/specs/2026-12-21-library-genres-design.md`.
- Every new table column is sortable in both directions; missing values last in ascending order (AGENTS.md).
- No LLM call during scan or request handling; the job is admin-only and manual.
- `filmdb`/`tmdb` genres are never overwritten by `sibling`/`llm` fills.
- No writes to sidecars or NFO files.
- Two images are rebuilt at rollout: `avior-mediamanagement` and `movie-db`.

---

### Task 1: Canonical vocabulary module

**Files:**
- Create: `src/avior_mediamanagement/content_genres.py`
- Test: `tests/test_content_genres.py`

**Interfaces:**
- Produces: `CANONICAL_GENRES: tuple[str, ...]`, `canonical_from_raw(raw: Iterable[str]) -> list[str]`, `stored_from_values(values: Sequence[str]) -> str`, `values_from_stored(text: object) -> list[str]`, `first_for_sort(values: Sequence[str]) -> str | None`, `BUCKET_TO_CANONICAL: Mapping[str, str]`.

- [ ] **Step 1: Write the failing tests**

```python
"""The canonical genre vocabulary and its parsers."""

from avior_mediamanagement.content_genres import (
    BUCKET_TO_CANONICAL,
    CANONICAL_GENRES,
    canonical_from_raw,
    first_for_sort,
    stored_from_values,
    values_from_stored,
)


def test_raw_values_map_onto_the_canonical_list() -> None:
    assert canonical_from_raw(["Comedy", "Romance", "Sci-Fi & Fantasy"]) == [
        "Komödie",
        "Liebesfilm",
        "Science Fiction",
        "Fantasy",
    ]


def test_canonical_values_pass_through_and_dedupe_in_order() -> None:
    assert canonical_from_raw(["Drama", "Drama", "Krimi", "Komödie"]) == [
        "Drama",
        "Krimi",
        "Komödie",
    ]


def test_unknown_values_are_dropped() -> None:
    assert canonical_from_raw(["Neuverfilmung", ""]) == []


def test_stored_round_trip_preserves_the_list() -> None:
    values = ["Drama", "Liebesfilm"]
    assert values_from_stored(stored_from_values(values)) == values


def test_values_from_stored_tolerates_garbage() -> None:
    assert values_from_stored(None) == []
    assert values_from_stored("") == []
    assert values_from_stored('["Drama"]') == ["Drama"]


def test_first_for_sort_uses_the_first_canonical_value() -> None:
    assert first_for_sort(["Drama", "Krimi"]) == "Drama"
    assert first_for_sort([]) is None


def test_path_buckets_map_to_clear_genres_only() -> None:
    assert BUCKET_TO_CANONICAL == {
        "krimi": "Krimi",
        "doku": "Dokumentarfilm",
        "musik": "Musik",
        "unterhaltung": "Unterhaltung",
    }
    # "spielfilm" and "serie" name the filing, not the content: no mapping.
    assert "spielfilm" not in BUCKET_TO_CANONICAL
    assert "serie" not in BUCKET_TO_CANONICAL


def test_the_vocabulary_is_the_canonical_list() -> None:
    assert CANONICAL_GENRES == (
        "Drama",
        "Komödie",
        "Liebesfilm",
        "Thriller",
        "Krimi",
        "Action",
        "Abenteuer",
        "Mystery",
        "Historie",
        "Fantasy",
        "Horror",
        "Science Fiction",
        "Kriegsfilm",
        "Western",
        "Musik",
        "Animation",
        "Dokumentarfilm",
        "TV-Film",
        "Familie",
        "Unterhaltung",
        "Sport",
        "Kinder",
        "Bühne",
    )
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_content_genres.py`
Expected: collection error, `No module named 'avior_mediamanagement.content_genres'`.

- [ ] **Step 3: Implement the module**

```python
"""The canonical genre vocabulary of the Media Library.

The film database names genres as TMDB does, in German and with duplicates
(`Comedy` beside `Komödie`, `Sci-Fi` beside `Science Fiction`). One list
decides what a genre is here: the works sync maps raw values onto it, the
LLM job may only answer with it, and the UI offers it as filter options.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence

CANONICAL_GENRES = (
    "Drama",
    "Komödie",
    "Liebesfilm",
    "Thriller",
    "Krimi",
    "Action",
    "Abenteuer",
    "Mystery",
    "Historie",
    "Fantasy",
    "Horror",
    "Science Fiction",
    "Kriegsfilm",
    "Western",
    "Musik",
    "Animation",
    "Dokumentarfilm",
    "TV-Film",
    "Familie",
    "Unterhaltung",
    "Sport",
    "Kinder",
    "Bühne",
)

# Raw film-database values that fold onto canonical ones. A raw value may
# expand into several genres ("Sci-Fi & Fantasy" is both).
_RAW_TO_CANONICAL: Mapping[str, tuple[str, ...]] = {
    "Drama": ("Drama",),
    "Komödie": ("Komödie",),
    "Liebesfilm": ("Liebesfilm",),
    "Thriller": ("Thriller",),
    "Krimi": ("Krimi",),
    "Krimikomödie": ("Krimi", "Komödie"),
    "Action": ("Action",),
    "Abenteuer": ("Abenteuer",),
    "Mystery": ("Mystery",),
    "Historie": ("Historie",),
    "Fantasy": ("Fantasy",),
    "Horror": ("Horror",),
    "Science Fiction": ("Science Fiction",),
    "Sci-Fi": ("Science Fiction",),
    "Sci-Fi & Fantasy": ("Science Fiction", "Fantasy"),
    "Kriegsfilm": ("Kriegsfilm",),
    "War & Politics": ("Kriegsfilm",),
    "Western": ("Western",),
    "Musik": ("Musik",),
    "Animation": ("Animation",),
    "Dokumentarfilm": ("Dokumentarfilm",),
    "TV-Film": ("TV-Film",),
    "Familie": ("Familie",),
    "Unterhaltung": ("Unterhaltung",),
    "Reality": ("Unterhaltung",),
    "Reality-TV": ("Unterhaltung",),
    "Soap": ("Unterhaltung",),
    "Sport": ("Sport",),
    "Kinder": ("Kinder",),
    "Kids": ("Kinder",),
    "Bühne": ("Bühne",),
    "Theater": ("Bühne",),
    "Comedy": ("Komödie",),
    "Crime": ("Krimi",),
    "Romance": ("Liebesfilm",),
    "Romantik": ("Liebesfilm",),
    "Liebe": ("Liebesfilm",),
    "Herzkino": ("Liebesfilm",),
    "Melodram": ("Drama",),
}

# The old `genre` bucket names a real content genre only for these four;
# "spielfilm" and "serie" name the filing and stay unmapped.
BUCKET_TO_CANONICAL = {
    "krimi": "Krimi",
    "doku": "Dokumentarfilm",
    "musik": "Musik",
    "unterhaltung": "Unterhaltung",
}

_KNOWN = frozenset(CANONICAL_GENRES)


def canonical_from_raw(raw: Iterable[str]) -> list[str]:
    """Raw film-database values as a deduplicated canonical list, in order."""
    values: list[str] = []
    for item in raw:
        for canonical in _RAW_TO_CANONICAL.get(str(item).strip(), ()):
            if canonical in _KNOWN and canonical not in values:
                values.append(canonical)
    return values


def stored_from_values(values: Sequence[str]) -> str:
    return json.dumps(list(values), ensure_ascii=False)


def values_from_stored(text: object) -> list[str]:
    if not isinstance(text, str) or not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(value) for value in parsed if value in _KNOWN]


def first_for_sort(values: Sequence[str]) -> str | None:
    return next((value for value in values if value in _KNOWN), None)
```

- [ ] **Step 4: Run the tests**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_content_genres.py`
Expected: **8 passed**.

- [ ] **Step 5: Lint and commit**

Run: `.venv/Scripts/ruff check src/avior_mediamanagement/content_genres.py tests/test_content_genres.py --select F,E9 --output-format concise`
Expected: no findings.
Commit subject: `feat(genres): canonical vocabulary for real library genres`.

---

### Task 2: Film genres through the works sync

**Files:**
- Modify: `vendor/movie-db/server/src/routes/collectionRoutes.ts:395-419`
- Modify: `src/avior_mediamanagement/works.py:31-135`
- Modify: `src/avior_mediamanagement/app.py:1249`
- Test: `tests/test_works.py`

**Interfaces:**
- Consumes: `canonical_from_raw`, `values_from_stored` from Task 1.
- Produces: `Works.path_genres() -> dict[str, str]` (raw JSON per path), `work_entries` rows of shape `(path, tmdb_id, title, imdb_rating, genres_json)`, `Works.replace` accepting those 5-tuples.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_works.py`:

```python
def test_path_genres_round_trip(tmp_path: Path) -> None:
    """The film's raw genres travel with the works sync, one JSON per path."""
    works = store(tmp_path)
    rows = [
        ("/media/tv/Inception.mkv", 27205, "Inception", 8.8, '["Action","Science Fiction"]'),
        ("/media/tv/Wilder (S01_E01).mkv", 27206, "Wilder", None, "[]"),
    ]
    assert works.replace(rows) == 2
    assert works.path_genres() == {
        "/media/tv/Inception.mkv": '["Action","Science Fiction"]',
        "/media/tv/Wilder (S01_E01).mkv": "[]",
    }
    works.close()
```

Change the existing `replace` fixtures in this file from 4-tuples to 5-tuples (append a `genres` JSON string, `'["Drama"]'` for rated films and `"[]"` for the rest).

- [ ] **Step 2: Run it and confirm the failure**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_works.py`
Expected: failures on the new test and the adjusted fixtures.

- [ ] **Step 3: Extend movie-db's works endpoint**

In `collectionRoutes.ts`, extend the SELECT and the mapped row:

```ts
const rows = db
  .prepare(
    `SELECT tmdb_id, titel, jahr, imdb_bewertung, genres, datei_pfade FROM movies
     WHERE datei_pfade IS NOT NULL AND datei_pfade NOT IN ('', '[]')`
  )
  .all() as {
      tmdb_id: number;
      titel: string;
      jahr: number | null;
      imdb_bewertung: number | null;
      genres: string | null;
      datei_pfade: string;
    }[];
res.json({
  works: rows.map((row) => ({
    tmdb_id: row.tmdb_id,
    titel: row.titel,
    jahr: row.jahr,
    imdb_bewertung: row.imdb_bewertung ?? null,
    genres: row.genres ?? "[]",
    pfade: JSON.parse(row.datei_pfade) as string[],
  })),
});
```

- [ ] **Step 4: Extend the app's works store**

In `works.py`:

```python
# In __init__, next to imdb_rating:
if "genres" not in columns:
    self._db.execute("ALTER TABLE work_files ADD COLUMN genres TEXT")

def path_genres(self) -> dict[str, str]:
    """The film's raw genre JSON per path, for the genre fill."""
    with self._lock:
        rows = self._db.execute(
            "SELECT path, genres FROM work_files WHERE genres IS NOT NULL"
        ).fetchall()
    return {str(row["path"]): str(row["genres"]) for row in rows}

def replace(
    self,
    entries: Iterable[tuple[str, int, str, float | None, str]],
) -> int:
    """Swap the whole table for `(path, tmdb_id, title, rating, genres)` rows."""
    rows = list(entries)
    now = datetime.now(timezone.utc).isoformat()
    with self._lock:
        with self._db:
            self._db.execute("DELETE FROM work_files")
            self._db.executemany(
                "INSERT OR IGNORE INTO work_files"
                " (path, tmdb_id, titel, imdb_rating, genres, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (path, tmdb_id, title, rating, genres, now)
                    for path, tmdb_id, title, rating, genres in rows
                ],
            )
    return len(rows)
```

In `work_entries` (same file), carry the raw JSON through:

```python
raw_genres = work.get("genres")
genres = str(raw_genres) if isinstance(raw_genres, str) and raw_genres else "[]"
...
entries.append((spelling, tmdb_id, title, imdb_rating, genres))
```

Update the return type annotation to the 5-tuple and the docstring accordingly. `app.py:1249` keeps calling `work_entries(...)` and `self.works.replace(rows)` unchanged.

- [ ] **Step 5: Run the tests and build movie-db**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_works.py`
Expected: **all passed** (38 prior + 1 new).
Run: `cd vendor/movie-db && npm run build -w server`
Expected: build success.

- [ ] **Step 6: Commit**

Commit subject: `feat(works): carry the film's genres through the works sync`.

---

### Task 3: Metadata columns and the grounded genre fill

**Files:**
- Modify: `src/avior_mediamanagement/library_metadata.py`
- Create: `src/avior_mediamanagement/library_genres.py`
- Modify: `src/avior_mediamanagement/app.py` (job + endpoints)
- Test: `tests/test_library_genres.py`

**Interfaces:**
- Consumes: `Works.path_genres`, `series_catalog_base`, `canonical_from_raw`, `values_from_stored`, `BUCKET_TO_CANONICAL`.
- Produces: `grounded_genres(movies, metadata_rows, works_genres, series_tv_genres, *, episode_patterns) -> dict[str, tuple[list[str], str]]` in `library_genres.py` (path → canonical values + source); `LibraryMetadataIndex.update_genres_batch(rows)`; app endpoints `POST/GET /api/library/genres/prefill`.

- [ ] **Step 1: Write the failing tests**

`tests/test_library_genres.py` (fixtures build on `tests/test_procedures.py`'s `make_recording` helpers; copy the small `MovieFile`/`Sidecar` builders from there if they are not importable):

```python
"""The grounded genre fill: film DB, TMDB series, siblings, EPG buckets."""

from pathlib import Path

from avior_mediamanagement.content_genres import stored_from_values
from avior_mediamanagement.library_genres import grounded_genres


def _movie(path: str, stem: str) -> object:
    from avior_mediamanagement.library import MovieFile

    return MovieFile(path=Path(path), stem=stem, year=2024, modified=1.0)


def test_film_genres_win_and_siblings_inherit_only_empty_rows() -> None:
    movies = [
        _movie("/media/tv/KrimiHD/Tatort (S01_E01) - Mussolini.mkv", "Tatort (S01_E01) - Mussolini"),
        _movie("/media/tv/KrimiHD/Tatort (S01_E02) - Blindgang.mkv", "Tatort (S01_E02) - Blindgang"),
    ]
    works_genres = {
        "/media/tv/KrimiHD/Tatort (S01_E01) - Mussolini.mkv": '["Crime","Drama"]',
    }
    metadata_rows = {
        "/media/tv/KrimiHD/Tatort (S01_E01) - Mussolini.mkv": {"genre": "krimi"},
        "/media/tv/KrimiHD/Tatort (S01_E02) - Blindgang.mkv": {"genre": "krimi"},
    }
    verdicts = grounded_genres(movies, metadata_rows, works_genres, series_tv_genres={})
    first = verdicts["/media/tv/KrimiHD/Tatort (S01_E01) - Mussolini.mkv"]
    second = verdicts["/media/tv/KrimiHD/Tatort (S01_E02) - Blindgang.mkv"]
    assert first == (["Krimi", "Drama"], "filmdb")
    assert second == (["Krimi", "Drama"], "sibling")


def test_tmdb_series_genres_fill_series_without_film_rows() -> None:
    movies = [
        _movie("/media/tv/SerienHD/SOKO Leipzig (S01_E01).mkv", "SOKO Leipzig (S01_E01)"),
        _movie("/media/tv/SerienHD/SOKO Leipzig (S01_E02).mkv", "SOKO Leipzig (S01_E02)"),
    ]
    verdicts = grounded_genres(
        movies,
        {m.path.as_posix(): {"genre": "serie"} for m in movies},
        {},
        series_tv_genres={"soko leipzig": ["Krimi", "Drama"]},
    )
    assert all(value == (["Krimi", "Drama"], "tmdb") for value in verdicts.values())


def test_epg_bucket_maps_only_clear_genres() -> None:
    movies = [_movie("/media/tv/DokHD/Wasser.mkv", "Wasser")]
    verdicts = grounded_genres(
        movies, {"/media/tv/DokHD/Wasser.mkv": {"genre": "doku"}}, {}, {}
    )
    assert verdicts["/media/tv/DokHD/Wasser.mkv"] == (["Dokumentarfilm"], "epg")

    movies = [_movie("/media/tv/FilmeHD/Ein Film.mkv", "Ein Film")]
    verdicts = grounded_genres(
        movies, {"/media/tv/FilmeHD/Ein Film.mkv": {"genre": "spielfilm"}}, {}, {}
    )
    assert verdicts == {}


def test_stored_genres_survive_the_metadata_round_trip(tmp_path: Path) -> None:
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    index = LibraryMetadataIndex(tmp_path / "meta.sqlite")
    index.upsert_batch(
        [
            {
                "path": "/media/tv/Film.mkv",
                "video_mtime": 1.0,
                "content_genres": stored_from_values(["Drama"]),
                "genre_source": "filmdb",
                "genre_checked": 1,
            }
        ]
    )
    row = index.get("/media/tv/Film.mkv", 1.0)
    assert row is not None
    assert row["content_genres"] == '["Drama"]'
    assert row["genre_source"] == "filmdb"
    assert row["genre_checked"] == 1
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_genres.py`
Expected: module and column errors.

- [ ] **Step 3: Add the metadata columns and updater**

In `library_metadata.py`, extend the `CREATE TABLE` column list and the migration tuples:

```python
("content_genres", "TEXT"),
("genre_source", "TEXT"),
("genre_checked", "INTEGER DEFAULT 0"),
```

Add the three names to `_FIELDS` (after `genre`) so `upsert_batch` persists them, and add a partial updater next to `update_tmdb_batch`:

```python
def update_genres_batch(self, rows: Sequence[Mapping[str, object]]) -> None:
    """Fill only the genres of rows whose other fields are current."""
    values = (
        (
            row.get("content_genres"),
            row.get("genre_source"),
            row.get("genre_checked"),
            row.get("path"),
            row.get("video_mtime"),
        )
        for row in rows
    )
    with closing(sqlite3.connect(self.path)) as connection:
        with connection:
            connection.executemany(
                "UPDATE library_metadata SET content_genres = ?, genre_source = ?,"
                " genre_checked = ? WHERE path = ? AND video_mtime = ?",
                values,
            )
```

- [ ] **Step 4: Implement `grounded_genres`**

`library_genres.py` groups the snapshot with `series_catalog_base` and walks the four grounded sources in order:

```python
"""Grounded genre fill for the Media Library, in source order."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from .content_genres import (
    BUCKET_TO_CANONICAL,
    canonical_from_raw,
    values_from_stored,
)
from .procedures import series_catalog_base


def grounded_genres(
    movies: Iterable[object],
    metadata_rows: Mapping[str, Mapping[str, object]],
    works_genres: Mapping[str, str],
    series_tv_genres: Mapping[str, Sequence[str]],
    *,
    episode_patterns: Sequence[object] = (),
) -> dict[str, tuple[list[str], str]]:
    """Canonical genres per path, with the source that decided them.

    Order per recording: film DB, then a clear EPG bucket. Order per series:
    TMDB's series genres, then one grounded episode for its siblings.
    """
    verdicts: dict[str, tuple[list[str], str]] = {}
    for movie in movies:
        path = movie.path.as_posix()
        raw = works_genres.get(path)
        if raw:
            values = canonical_from_raw(values_from_stored(raw))
            if values:
                verdicts[path] = (values, "filmdb")
        row = metadata_rows.get(path) or {}
        bucket = str(row.get("genre") or "").casefold()
        if path not in verdicts and bucket in BUCKET_TO_CANONICAL:
            verdicts[path] = ([BUCKET_TO_CANONICAL[bucket]], "epg")

    catalog = series_catalog_base(movies, episode_patterns, metadata_rows)
    for key, records in catalog.members.items():
        paths = [record.path for record in records]
        values = canonical_from_raw(series_tv_genres.get(key) or ())
        if values:
            for path in paths:
                if path not in verdicts:
                    verdicts[path] = (list(values), "tmdb")
        grounded = next(
            (
                verdicts[path]
                for path in paths
                if verdicts.get(path, (None, None))[1] in {"filmdb", "tmdb"}
            ),
            None,
        )
        if grounded is not None:
            series_values, _source = grounded
            for path in paths:
                if path not in verdicts:
                    verdicts[path] = (list(series_values), "sibling")
    return verdicts
```

The tests define the observable contract; `series_catalog_base` keeps the grouping identical to the Series tab and the chat queries.

- [ ] **Step 5: Wire the admin prefill endpoints in `app.py`**

- `POST /api/library/genres/prefill` (admin only) starts a background task that:
  1. takes `self.last_library`, `self.library_metadata.get_many(...)`, `self.works.path_genres()`;
  2. calls `grounded_genres` for `filmdb`/`epg`/`sibling`;
  3. resolves series TV genres through the existing TMDB search (Task 4) before the sibling pass;
  4. writes `update_genres_batch` rows (`content_genres` as `stored_from_values`, `genre_source`, `genre_checked` only for rows the LLM pass also handled);
  5. queues the unresolved series for the LLM (Task 4).
- `GET /api/library/genres/prefill` reports `running`, `done`, `total`, `last_error` from a service field, following the rating-prefill pattern (`_series_rating_prefill_*`).

- [ ] **Step 6: Run the tests**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_library_genres.py tests/test_library_metadata.py`
Expected: **all passed**.

- [ ] **Step 7: Lint and commit**

Run: `.venv/Scripts/ruff check src tests --select F,E9 --output-format concise`
Commit subject: `feat(library): grounded genre columns and prefill`.

---

### Task 4: TMDB series genres and the LLM pass

**Files:**
- Modify: `src/avior_mediamanagement/series_catalog.py`
- Modify: `src/avior_mediamanagement/app.py`
- Test: `tests/test_series_catalog.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: `chat_endpoints(config)` from `app.py`, `CANONICAL_GENRES` from Task 1, the prefill queue from Task 3.
- Produces: `fetch_tv_genres(name: str, timeout: float) -> list[str] | None` (raw TMDB names via the existing exact TV search plus `/tv/{id}`), the `library_genre_llm` cache table (series key or path), and the LLM batch parser `_parse_llm_genres`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_series_catalog.py`:

```python
def test_fetch_tv_genres_uses_the_exact_match_search(monkeypatch) -> None:
    from avior_mediamanagement import series_catalog

    monkeypatch.setenv("TMDB_API_KEY", "key")

    def fake_get(url: str, timeout: float) -> str:
        import json

        if url.startswith("https://api.themoviedb.org/3/search/tv"):
            return json.dumps(
                {"results": [{"id": 42, "name": "SOKO Leipzig", "original_name": "SOKO Leipzig"}]}
            )
        assert url == "https://api.themoviedb.org/3/tv/42?api_key=key"
        return json.dumps({"genres": [{"name": "Krimi"}, {"name": "Drama"}]})

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    assert series_catalog.fetch_tv_genres("SOKO Leipzig", 5.0) == ["Krimi", "Drama"]
    assert series_catalog.fetch_tv_genres("Unbekannte Serie", 5.0) is None
```

In `tests/test_app.py`, add an LLM parser test next to the rating-LLM ones:

```python
def test_llm_genres_parser_takes_only_canonical_answers() -> None:
    from avior_mediamanagement.app import _parse_llm_genres

    text = '{"1": {"genres": ["Krimi", "Neuverfilmung"], "reason": "Tatort"}, "2": {"genres": ["unknown"]}}'
    assert _parse_llm_genres(text, 2) == {1: ["Krimi"]}
```

- [ ] **Step 2: Confirm both fail**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_series_catalog.py -k tv_genres tests/test_app.py -k llm_genres`
Expected: missing function errors.

- [ ] **Step 3: Implement `fetch_tv_genres`**

In `series_catalog.py`, reuse the exact-match search body of `_tmdb_imdb_id` and add one details call:

```python
def fetch_tv_genres(name: str, timeout: float) -> list[str] | None:
    """TMDB's genre names for a series, by exact TV-search match."""
    key = os.getenv("TMDB_API_KEY", "").strip()
    if not key:
        return None
    tmdb_id = _exact_tv_id(name, key, timeout)
    if tmdb_id is None:
        return None
    try:
        details = json.loads(_get(f"https://api.themoviedb.org/3/tv/{tmdb_id}?api_key={key}", timeout))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None
    entries = details.get("genres") if isinstance(details, dict) else None
    if not isinstance(entries, list):
        return None
    names = [str(entry.get("name")) for entry in entries if isinstance(entry, dict) and entry.get("name")]
    return names or None
```

Extract `_exact_tv_id(name, key, timeout)` from the existing `_tmdb_imdb_id` search loop so both callers share it.

- [ ] **Step 4: Implement the LLM batch in `app.py`**

- Cache table `library_genre_llm (series_key TEXT, model TEXT, prompt_version INTEGER, genres TEXT, created_at TEXT, PRIMARY KEY(series_key, model, prompt_version))` in the metadata store's migration block; the key is a series key or a film path.
- Batch of ten unresolved items per chat call: unresolved series (name plus up to eight episode titles) **and unresolved individual films** (filename plus EPG info line). A KrimiHD folder is filing, not a genre; a crime film can also be Drama or Thriller.
- The system prompt fixes the canonical list, forbids guesses and allows `unknown`.
- `_parse_llm_genres(text, count) -> dict[int, list[str]]` accepts the same lenient shapes as the rating parser, keeps only canonical values, and treats `unknown` as no entry.
- A verdict writes every member row with source `llm`; an `unknown` writes nothing and sets `genre_checked=1` for the series' rows.
- Failures per batch are logged with `log.record("warning", "service", "Genre-LLM ...", key="genre-prefill")` and skipped.

- [ ] **Step 5: Run the tests**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_series_catalog.py -k "tv_genres or rating" tests/test_app.py -k "llm_genres or genres_prefill"`
Expected: **all passed**.

- [ ] **Step 6: Commit**

Commit subject: `feat(genres): TMDB series genres and the LLM fallback pass`.

---

### Task 5: Filters, sorts and endpoints

**Files:**
- Modify: `src/avior_mediamanagement/procedures.py` (`library_search`, `series_catalog_base` consumers)
- Modify: `src/avior_mediamanagement/app.py` (route params)
- Test: `tests/test_procedures.py`, `tests/test_app.py`

**Interfaces:**
- Consumes: `content_genres` and `genre_source` metadata columns from Task 3.
- Produces: route params `content_genre` (All view) and `series_content_genre` (Series/Episodes), row fields `content_genres`/`genre_source`, sorts `content_genre`/`content_genre-desc`, and the filter options endpoint values.

- [ ] **Step 1: Write the failing tests**

In `tests/test_procedures.py`:

```python
def test_library_search_filters_and_sorts_by_content_genre() -> None:
    rows = {
        "/media/tv/FilmeHD/Film A.mkv": {"content_genres": '["Drama"]'},
        "/media/tv/FilmeHD/Film B.mkv": {"content_genres": '["Krimi","Drama"]'},
        "/media/tv/FilmeHD/Film C.mkv": {"content_genres": None},
    }
    result = library_search(
        LIBRARY, rows, content_genre="Krimi", sort="content_genre-desc"
    )
    assert [row["path"] for row in result["recordings"]] == ["/media/tv/FilmeHD/Film B.mkv"]
    result = library_search(LIBRARY, rows, sort="content_genre")
    assert result["recordings"][-1]["path"] == "/media/tv/FilmeHD/Film C.mkv"
```

In `tests/test_app.py`:

```python
def test_library_route_passes_content_genre_and_options() -> None:
    # one recording with ["Drama"], one with none, one page
    answer = await web.get("/api/library?content_genre=Drama&limit=50")
    assert [row["path"] for row in answer.json()["recordings"]] == [drama_path]
    assert "Drama" in answer.json()["content_genres"]
```

- [ ] **Step 2: Confirm the failures**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_procedures.py -k content_genre tests/test_app.py -k content_genre`
Expected: unknown-parameter and sort errors.

- [ ] **Step 3: Implement the backend**

- `library_search(..., content_genre: str | None)` filters on membership in the parsed list; sorting on `content_genre` uses `first_for_sort`, missing values last in ascending order.
- The route reads `content_genre` from the query, passes it down, and returns `content_genres` options (`DISTINCT` parsed from the column) plus each row's `content_genres`/`genre_source`.
- The series catalog endpoint accepts `content_genre`, derives a series' set from its members, and adds `content_genre`/`content_genre-desc` sorts.

- [ ] **Step 4: Run the touched tests**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_procedures.py -k "content_genre or library_search" tests/test_app.py -k "content_genre or library"`
Expected: **all passed**, no new failures beyond the two known `worker.complete` ones.

- [ ] **Step 5: Commit**

Commit subject: `feat(library): filter and sort by content genres`.

---

### Task 6: Frontend labels, columns and filters

**Files:**
- Modify: `frontend/src/types.ts`, `frontend/src/api.ts`, `frontend/src/composables/useLibraryState.ts`, `frontend/src/views/LibraryView.vue`, `frontend/src/views/OverviewView.vue`, `frontend/src/i18n/locales/de.ts`
- Test: `frontend/src/composables/useLibraryState.test.ts`

**Interfaces:**
- Consumes: `content_genres`, `content_genres` options, `content_genre` params and sorts from Task 5.
- Produces: `LibraryRow.content_genres?: string[] | null`, `libraryContentGenre` state, `libraryContentGenres` options, `libraryContentGenreOptions`, sort fields `content_genre`, and the label `"Media path": "Mediapfad"`.

- [ ] **Step 1: Write the failing test**

In `useLibraryState.test.ts`:

```ts
it("sends the content genre filter separately from the media path", async () => {
  const state = useLibraryState();
  state.libraryGenre.value = "krimi";
  state.libraryContentGenre.value = "Drama";
  await state.loadLibrary();
  expect(api.getLibrary).toHaveBeenLastCalledWith(
    expect.objectContaining({ kind: "krimi", contentGenre: "Drama" }),
  );
});
```

Extend the existing sort test to assert `content_genre` sorts by the first value with missing values last.

- [ ] **Step 2: Confirm the failure**

Run: `cd frontend && npx vitest run src/composables/useLibraryState.test.ts`
Expected: missing-state failures.

- [ ] **Step 3: Implement the frontend**

- `types.ts`: add `content_genres?: string[] | null` to `LibraryRow` and `SeriesCatalogRow`.
- `api.ts`: add `contentGenre?: string` to the library and series-catalog params.
- `useLibraryState.ts`: new refs `libraryContentGenre`/`seriesContentGenre`, options from the route answers, cache-key membership, clear-filter and reload wiring, and `content_genre` in `LibrarySortField`/`SeriesCatalogSortField` with `first_for_sort` accessors.
- `LibraryView.vue` and `OverviewView.vue`:
  - the old label becomes `t("Media path")`;
  - new sortable column `t("Genre")` rendering `row.content_genres?.join(", ") || "-"`;
  - new dropdown filter `t("Genre")` beside the media-path filter;
  - the Overview's filter state stays inside the library panel's own state, not the global query.
- `de.ts`: `"Media path": "Mediapfad"`, `"Genre"` keeps its existing translation.

- [ ] **Step 4: Run the checks**

Run: `cd frontend && npx vitest run && npx vue-tsc --noEmit && npm run build`
Expected: all tests pass, typecheck clean, build success.

- [ ] **Step 5: Commit**

Commit subject: `feat(ui): media path label and real genre column/filter`.

---

### Task 7: README and rollout

**Files:**
- Modify: `README.md`

**Interfaces:** none new.

- [ ] **Step 1: Document the behavior**

- New section next to the existing Media Library paragraph: real genres, the four sources in order, the admin job button and endpoint, the canonical list, and that `filmdb`/`tmdb` are never overwritten.
- The filter-bar description renames the old filter to Mediapfad and names the new Genre filter.
- The rollout paragraph names both images (`avior-mediamanagement`, `movie-db`).

- [ ] **Step 2: Final verification**

Run: `PYTHONPATH="src;C:/repos/movie_nfo_lib" .venv/Scripts/python.exe -m pytest -q tests/test_content_genres.py tests/test_library_genres.py tests/test_works.py tests/test_library_metadata.py tests/test_procedures.py -k "content_genre or grounded or genre or library_search" tests/test_app.py -k "genre or content_genre or llm_genres"`
Run: `cd frontend && npx vitest run && npx vue-tsc --noEmit && npm run build`
Expected: all green except the known pre-existing failures already documented on clean HEAD.

- [ ] **Step 3: Commit and push**

Commit subject: `docs(readme): real genres in the Media Library`, then push both images' builds.
