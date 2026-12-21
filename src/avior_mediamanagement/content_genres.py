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
    # Return the raw strings: a caller may map aliases ("Crime" -> "Krimi")
    # before validation. Canonical filtering happens in canonical_from_raw()
    # and in the LLM answer parser.
    return [str(value) for value in parsed]


def first_for_sort(values: Sequence[str]) -> str | None:
    return next((value for value in values if value in _KNOWN), None)


def genre_options() -> list[str]:
    """Alphabetical canonical vocabulary for the library genre filters."""
    return sorted(CANONICAL_GENRES)
