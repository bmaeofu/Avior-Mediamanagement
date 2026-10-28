"""TMDB genres for EPG titles.

A rule can test the genre, which is the only way to recognise a documentary when
the broadcaster sends no content descriptor: arte leaves it empty for a large
share of its programmes, and ARD alpha for most of them.

The lookup is deliberately narrow. One search per title, no detail call, and a
genre only when a candidate carries the exact title - a wrong genre would record
the wrong film, which is worse than an unresolved airing.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

# TMDB genre IDs. The search endpoint answers with IDs only; the names below are
# the English labels TMDB uses, so a rule reads the same in every language.
GENRE_NAMES: dict[int, str] = {
    28: "action",
    12: "adventure",
    16: "animation",
    35: "comedy",
    80: "crime",
    99: "documentary",
    18: "drama",
    10751: "family",
    14: "fantasy",
    36: "history",
    27: "horror",
    10402: "music",
    9648: "mystery",
    10749: "romance",
    878: "science fiction",
    10770: "tv movie",
    53: "thriller",
    10752: "war",
    37: "western",
    10759: "action & adventure",
    10762: "kids",
    10763: "news",
    10764: "reality",
    10765: "sci-fi & fantasy",
    10766: "soap",
    10767: "talk",
    10768: "war & politics",
}

GenreFetcher = Callable[[str, int | None], Sequence[int]]


def _normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _search_genre_ids(title: str, year: int | None) -> Sequence[int]:
    """Genre IDs of the candidate whose title equals the airing's title."""
    try:
        from movie_metadata.apis import search_tmdb_by_title
    except Exception:  # noqa: BLE001 - the package is optional at runtime
        return ()
    try:
        candidates = search_tmdb_by_title(title, year)
    except Exception:  # noqa: BLE001 - a failed lookup must never break a cycle
        return ()
    wanted = _normalize(title)
    for candidate in candidates or ():
        name = (candidate.get("title") or candidate.get("name") or "").strip()
        if not name or _normalize(name) != wanted:
            continue
        if year:
            released = (candidate.get("release_date") or candidate.get("first_air_date") or "")[:4]
            if released and released != str(year):
                continue
        return tuple(candidate.get("genre_ids") or ())
    return ()


def genre_names(genre_ids: Sequence[int]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            GENRE_NAMES[genre_id]
            for genre_id in genre_ids
            if genre_id in GENRE_NAMES
        )
    )


class GenreCache:
    """One lookup per movie key, remembered in the state directory.

    A title TMDB does not know is stored as an empty result: without that, every
    cycle would ask again for the same few hundred regional documentaries.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        api_key: str | None,
        fetch: GenreFetcher = _search_genre_ids,
    ) -> None:
        self.path = Path(path)
        self.enabled = bool(api_key)
        self._fetch = fetch
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS genres ("
                "key TEXT PRIMARY KEY, names TEXT NOT NULL, checked_at TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def cached(self, key: str) -> tuple[str, ...] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT names FROM genres WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return tuple(name for name in row[0].split("|") if name)

    def cached_many(self, keys: Sequence[str]) -> dict[str, tuple[str, ...]]:
        """Every remembered answer for these keys, in one connection.

        A full EPG holds four thousand titles; asking one at a time opened four
        thousand connections per cycle.
        """
        found: dict[str, tuple[str, ...]] = {}
        if not keys:
            return found
        with self._connect() as connection:
            for start in range(0, len(keys), 500):
                chunk = list(keys[start : start + 500])
                placeholders = ",".join("?" * len(chunk))
                rows = connection.execute(
                    f"SELECT key, names FROM genres WHERE key IN ({placeholders})", chunk
                )
                for key, names in rows:
                    found[key] = tuple(name for name in names.split("|") if name)
        return found

    def store(self, key: str, names: Sequence[str]) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO genres (key, names, checked_at) VALUES (?, ?, ?)",
                (key, "|".join(names), datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )

    async def genres_for(self, key: str, title: str, year: int | None) -> tuple[str, ...]:
        known = self.cached(key)
        if known is not None:
            return known
        if not self.enabled or not title.strip():
            return ()
        genre_ids = await asyncio.to_thread(self._fetch, title, year)
        names = genre_names(genre_ids)
        self.store(key, names)
        return names

    def count(self) -> int:
        with self._connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM genres").fetchone()[0]
