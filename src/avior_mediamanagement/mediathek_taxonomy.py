"""Fixed genre and programme-type vocabulary for the Mediathek view.

MediathekViewWeb exposes no genre field. Its items carry a title, broadcaster
topic and description; German public-service descriptions often start with a
metadata clause such as ``Thriller, Deutschland 2020`` and titles end with
``- Spielfilm, USA 2008``. This module defines the operator-facing vocabulary,
maps every value to MVW search terms, and classifies returned rows from those
explicit metadata positions plus the topic tokens.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

GENRES = (
    "Action",
    "Abenteuer",
    "Animation",
    "Biografie",
    "Dokumentarfilm",
    "Drama",
    "Familie",
    "Fantasy",
    "Historie",
    "Horror",
    "Komödie",
    "Kriegsfilm",
    "Krimi",
    "Liebesfilm",
    "Mystery",
    "Satire",
    "Science Fiction",
    "Thriller",
    "Western",
)

TYPES = (
    "Dokumentation",
    "Fernsehfilm",
    "Kinderprogramm",
    "Konzert",
    "Kurzfilm",
    "Magazin",
    "Musiksendung",
    "Nachrichten",
    "Reportage",
    "Serie",
    "Show",
    "Spielfilm",
    "Sport",
    "Theater/Bühne",
    "Unterhaltung",
)

# Raw labels and their targets. One raw label may map to several canonical
# values (``Krimikomödie`` is both Krimi and Komödie; ``Doku-Serie`` is a
# documentary and a series). The raw labels are also the MVW search terms.
_TARGETS: dict[str, tuple[set[str], set[str]]] = {}
_TERMS_BY_TARGET: dict[str, list[str]] = {}
_RAW_LABELS: list[str] = []


def _add(raw: str, *, genres: tuple[str, ...] = (), types: tuple[str, ...] = ()) -> None:
    label = re.sub(r"\s+", " ", raw.strip())
    if not label:
        return
    if label not in _RAW_LABELS:
        _RAW_LABELS.append(label)
    key = _normalize(label)
    entry = _TARGETS.setdefault(key, (set(), set()))
    entry[0].update(genres)
    entry[1].update(types)
    for target in (*genres, *types):
        terms = _TERMS_BY_TARGET.setdefault(target, [])
        if label not in terms:
            terms.append(label)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().casefold())


# Documentary labels belong to both the genre and the programme type so either
# fixed list can be selected.
_DOCUMENTARY = (
    "Dokumentarfilm",
    "Dokumentarfilme",
    "Dokumentarfilmzeit",
    "Dokumentation",
    "Dokumentationen",
    "Doku",
    "Dokus",
    "Dokumentarisch",
    "Dokumentarischer",
    "Doku-Serie",
    "Doku-Serien",
    "Doku-Reihe",
    "Doku-Reihen",
    "Reportage",
    "Reportagen",
    "Doku-Reportage",
    "Dokumentarischer Spielfilm",
)

for _label in _DOCUMENTARY:
    _add(_label, genres=("Dokumentarfilm",), types=("Dokumentation",))
for _label in ("Reportage", "Reportagen", "Doku-Reportage"):
    _add(_label, types=("Reportage",))
_add("Dokumentarischer Spielfilm", genres=("Dokumentarfilm",), types=("Dokumentation", "Spielfilm"))

_add("Action", genres=("Action",))
_add("Actionfilm", genres=("Action",))
_add("Actionfilme", genres=("Action",))
_add("Actionthriller", genres=("Action", "Thriller"))
_add("Actionkomödie", genres=("Action", "Komödie"))

_add("Abenteuer", genres=("Abenteuer",))
_add("Abenteuerfilm", genres=("Abenteuer",))
_add("Abenteuerfilme", genres=("Abenteuer",))

_add("Animation", genres=("Animation",))
_add("Animationen", genres=("Animation",))
_add("Animationsfilm", genres=("Animation",), types=("Spielfilm",))
_add("Animationsfilme", genres=("Animation",), types=("Spielfilm",))
_add("Animationsserie", genres=("Animation",), types=("Serie",))
_add("Animationsserien", genres=("Animation",), types=("Serie",))
_add("Zeichentrick", genres=("Animation",))
_add("Zeichentrickfilm", genres=("Animation",), types=("Spielfilm",))
_add("Zeichentrickfilme", genres=("Animation",), types=("Spielfilm",))
_add("Trickfilm", genres=("Animation",), types=("Spielfilm",))

_add("Biografie", genres=("Biografie",))
_add("Biographie", genres=("Biografie",))
_add("Biografien", genres=("Biografie",))
_add("Biographien", genres=("Biografie",))
_add("Biopic", genres=("Biografie",))
_add("Biopics", genres=("Biografie",))

_add("Drama", genres=("Drama",))
_add("Dramen", genres=("Drama",))
_add("Dramaserie", genres=("Drama",), types=("Serie",))
_add("Dramaserien", genres=("Drama",), types=("Serie",))
_add("Melodram", genres=("Drama",))
_add("Melodramen", genres=("Drama",))
_add("Tragödie", genres=("Drama",))
_add("Tragödien", genres=("Drama",))
_add("Historisches Drama", genres=("Drama", "Historie"))
_add("Historische Dramen", genres=("Drama", "Historie"))

_add("Familie", genres=("Familie",))
_add("Familienfilm", genres=("Familie",), types=("Spielfilm",))
_add("Familienfilme", genres=("Familie",), types=("Spielfilm",))
_add("Familienkomödie", genres=("Familie", "Komödie"), types=("Spielfilm",))
_add("Familienkomödien", genres=("Familie", "Komödie"), types=("Spielfilm",))

_add("Fantasy", genres=("Fantasy",))
_add("Fantasyfilm", genres=("Fantasy",), types=("Spielfilm",))
_add("Fantasyfilme", genres=("Fantasy",), types=("Spielfilm",))
_add("Fantasy-Abenteuer", genres=("Fantasy", "Abenteuer"), types=("Spielfilm",))
_add("Märchen", genres=("Fantasy",))
_add("Märchenfilm", genres=("Fantasy",), types=("Spielfilm",))
_add("Märchenfilme", genres=("Fantasy",), types=("Spielfilm",))

_add("Historie", genres=("Historie",))
_add("Historienfilm", genres=("Historie",), types=("Spielfilm",))
_add("Historienfilme", genres=("Historie",), types=("Spielfilm",))
_add("Historienepos", genres=("Historie",), types=("Spielfilm",))
_add("Historischer Film", genres=("Historie",), types=("Spielfilm",))

_add("Horror", genres=("Horror",))
_add("Horrorfilm", genres=("Horror",), types=("Spielfilm",))
_add("Horrorfilme", genres=("Horror",), types=("Spielfilm",))
_add("Grusel", genres=("Horror",))
_add("Gruselfilm", genres=("Horror",), types=("Spielfilm",))
_add("Gruselthriller", genres=("Horror", "Thriller"))

_add("Komödie", genres=("Komödie",))
_add("Komödien", genres=("Komödie",))
_add("Komoedie", genres=("Komödie",))
_add("Comedy", genres=("Komödie",))
_add("Filmkomödie", genres=("Komödie",), types=("Spielfilm",))
_add("Filmkomödien", genres=("Komödie",), types=("Spielfilm",))
_add("Komödienstadel", genres=("Komödie",), types=("Unterhaltung",))
_add("Krimikomödie", genres=("Krimi", "Komödie"), types=("Spielfilm",))

_add("Kriegsfilm", genres=("Kriegsfilm",), types=("Spielfilm",))
_add("Kriegsfilme", genres=("Kriegsfilm",), types=("Spielfilm",))
_add("Kriegsdrama", genres=("Kriegsfilm", "Drama"))
_add("Antikriegsfilm", genres=("Kriegsfilm",), types=("Spielfilm",))

_add("Krimi", genres=("Krimi",))
_add("Krimis", genres=("Krimi",))
_add("Kriminalfilm", genres=("Krimi",), types=("Spielfilm",))
_add("Kriminalfilme", genres=("Krimi",), types=("Spielfilm",))
_add("Krimireihe", genres=("Krimi",), types=("Serie",))
_add("Krimireihen", genres=("Krimi",), types=("Serie",))
_add("Krimiserie", genres=("Krimi",), types=("Serie",))
_add("Krimiserien", genres=("Krimi",), types=("Serie",))
_add("Kriminalfälle", genres=("Krimi",))
_add("Tatort", genres=("Krimi",), types=("Serie",))

_add("Liebesfilm", genres=("Liebesfilm",), types=("Spielfilm",))
_add("Liebesfilme", genres=("Liebesfilm",), types=("Spielfilm",))
_add("Liebesromanze", genres=("Liebesfilm",), types=("Spielfilm",))
_add("Romanze", genres=("Liebesfilm",))
_add("Romanzen", genres=("Liebesfilm",))
_add("Liebesgeschichte", genres=("Liebesfilm",))
_add("Liebesgeschichten", genres=("Liebesfilm",))
_add("Herzkino", genres=("Liebesfilm",), types=("Spielfilm",))

_add("Mystery", genres=("Mystery",))
_add("Mysteryfilm", genres=("Mystery",), types=("Spielfilm",))
_add("Mysterythriller", genres=("Mystery", "Thriller"))
_add("Mystery-Serie", genres=("Mystery",), types=("Serie",))

_add("Satire", genres=("Satire",))
_add("Satiren", genres=("Satire",))
_add("Politsatire", genres=("Satire",))
_add("Gesellschaftssatire", genres=("Satire",))

_add("Science Fiction", genres=("Science Fiction",))
_add("Science-Fiction", genres=("Science Fiction",))
_add("Sci-Fi", genres=("Science Fiction",))
_add("SciFi", genres=("Science Fiction",))
_add("Science-Fiction-Film", genres=("Science Fiction",), types=("Spielfilm",))
_add("Science-Fiction-Filme", genres=("Science Fiction",), types=("Spielfilm",))
_add("Science-Fiction-Thriller", genres=("Science Fiction", "Thriller"))
_add("Zukunftsfilm", genres=("Science Fiction",), types=("Spielfilm",))
_add("Zukunftsfilm", genres=("Science Fiction",), types=("Spielfilm",))

_add("Thriller", genres=("Thriller",))
_add("Thrillers", genres=("Thriller",))
_add("Thrillerfilm", genres=("Thriller",), types=("Spielfilm",))
_add("Thrillerfilme", genres=("Thriller",), types=("Spielfilm",))
_add("Psychothriller", genres=("Thriller",))
_add("Psychothrillers", genres=("Thriller",))
_add("Krimithriller", genres=("Krimi", "Thriller"))
_add("Verschwörungsthriller", genres=("Thriller",))
_add("Actionthriller", genres=("Action", "Thriller"))

_add("Western", genres=("Western",))
_add("Westernfilm", genres=("Western",), types=("Spielfilm",))
_add("Westernfilme", genres=("Western",), types=("Spielfilm",))
_add("Italowestern", genres=("Western",), types=("Spielfilm",))
_add("Wildwest", genres=("Western",))
_add("Wildwestfilm", genres=("Western",), types=("Spielfilm",))

# Programme types.
_add("Spielfilm", types=("Spielfilm",))
_add("Spielfilme", types=("Spielfilm",))
_add("Spielfilm-Highlights", types=("Spielfilm",))
_add("Spielfilm in 3sat", types=("Spielfilm",))
_add("TV-Spielfilm", types=("Spielfilm",))
_add("Kinofilm", types=("Spielfilm",))
_add("Kinofilme", types=("Spielfilm",))

_add("Fernsehfilm", types=("Fernsehfilm",))
_add("Fernsehfilme", types=("Fernsehfilm",))
_add("Fernsehfilm der Woche", types=("Fernsehfilm",))
_add("TV-Film", types=("Fernsehfilm",))
_add("TV-Filme", types=("Fernsehfilm",))
_add("Fernsehspiel", types=("Fernsehfilm",))
_add("Fernsehspiele", types=("Fernsehfilm",))

_add("Kinderprogramm", types=("Kinderprogramm",))
_add("Kinderprogramme", types=("Kinderprogramm",))
_add("Kinderfilm", genres=("Familie",), types=("Kinderprogramm", "Spielfilm"))
_add("Kinderfilme", genres=("Familie",), types=("Kinderprogramm", "Spielfilm"))
_add("Kinderserie", types=("Kinderprogramm", "Serie"))
_add("Kinderserien", types=("Kinderprogramm", "Serie"))
_add("Kinderkino", types=("Kinderprogramm",))
_add("Kindersendung", types=("Kinderprogramm",))
_add("Kindersendungen", types=("Kinderprogramm",))
_add("Kinder", types=("Kinderprogramm",))

_add("Konzert", types=("Konzert", "Musiksendung"))
_add("Konzerte", types=("Konzert", "Musiksendung"))
_add("Konzertaufnahme", types=("Konzert", "Musiksendung"))
_add("Konzertaufzeichnung", types=("Konzert", "Musiksendung"))
_add("Live-Konzert", types=("Konzert", "Musiksendung"))
_add("Livekonzert", types=("Konzert", "Musiksendung"))

_add("Kurzfilm", types=("Kurzfilm",))
_add("Kurzfilme", types=("Kurzfilm",))
_add("Kurzspielfilm", types=("Kurzfilm", "Spielfilm"))
_add("Kurzspielfilme", types=("Kurzfilm", "Spielfilm"))
_add("Kurzfilmreihe", types=("Kurzfilm", "Reportage"))

_add("Magazin", types=("Magazin",))
_add("Magazine", types=("Magazin",))
_add("Wochenmagazin", types=("Magazin",))
_add("Verbrauchermagazin", types=("Magazin",))
_add("Politikmagazin", types=("Magazin",))
_add("Kulturmagazin", types=("Magazin",))
_add("Reisemagazin", types=("Magazin",))

_add("Musiksendung", types=("Musiksendung",))
_add("Musiksendungen", types=("Musiksendung",))
_add("Musikfilm", types=("Musiksendung", "Spielfilm"))
_add("Musikfilme", types=("Musiksendung", "Spielfilm"))
_add("Musikprogramm", types=("Musiksendung",))
_add("Musikshow", types=("Musiksendung", "Show"))
_add("Musical", types=("Musiksendung", "Unterhaltung"))
_add("Musicals", types=("Musiksendung", "Unterhaltung"))
_add("Oper", types=("Musiksendung", "Theater/Bühne"))
_add("Opern", types=("Musiksendung", "Theater/Bühne"))
_add("Operette", types=("Musiksendung", "Theater/Bühne"))
_add("Operetten", types=("Musiksendung", "Theater/Bühne"))
_add("Musik", types=("Musiksendung",))

_add("Nachrichten", types=("Nachrichten",))
_add("Nachrichtensendung", types=("Nachrichten",))
_add("Nachrichtensendungen", types=("Nachrichten",))
_add("Tagesschau", types=("Nachrichten",))
_add("Tagesthemen", types=("Nachrichten",))
_add("heute journal", types=("Nachrichten",))
_add("ZIB", types=("Nachrichten",))
_add("ZIB 2", types=("Nachrichten",))
_add("News", types=("Nachrichten",))

_add("Serie", types=("Serie",))
_add("Serien", types=("Serie",))
_add("Fernsehserie", types=("Serie",))
_add("Fernsehserien", types=("Serie",))
_add("TV-Serie", types=("Serie",))
_add("TV-Serien", types=("Serie",))

_add("Show", types=("Show",))
_add("Shows", types=("Show",))
_add("Unterhaltungsshow", types=("Show", "Unterhaltung"))
_add("Unterhaltungsshows", types=("Show", "Unterhaltung"))
_add("Talkshow", types=("Show", "Unterhaltung"))
_add("Talkshows", types=("Show", "Unterhaltung"))
_add("Late-Night-Show", types=("Show",))
_add("Late Night", types=("Show",))
_add("Comedy-Show", genres=("Komödie",), types=("Show", "Unterhaltung"))

_add("Sport", types=("Sport",))
_add("Sportsendung", types=("Sport",))
_add("Sportsendungen", types=("Sport",))
_add("Sportübertragung", types=("Sport",))
_add("Sportübertragungen", types=("Sport",))
_add("Fußball", types=("Sport",))
_add("Olympia", types=("Sport",))
_add("Olympische Spiele", types=("Sport",))

_add("Theater", types=("Theater/Bühne",))
_add("Theateraufzeichnung", types=("Theater/Bühne",))
_add("Bühne", types=("Theater/Bühne",))
_add("Bühnenprogramm", types=("Theater/Bühne",))
_add("Bühnenprogramme", types=("Theater/Bühne",))
_add("Bühnenkunst", types=("Theater/Bühne",))
_add("Musiktheater", types=("Theater/Bühne", "Musiksendung"))
_add("Ballett", types=("Theater/Bühne",))
_add("Tanz", types=("Theater/Bühne",))
_add("Kabarett", types=("Theater/Bühne", "Unterhaltung"))

_add("Unterhaltung", types=("Unterhaltung",))
_add("Unterhaltungssendung", types=("Unterhaltung",))
_add("Unterhaltungssendungen", types=("Unterhaltung",))
_add("Unterhaltungsprogramm", types=("Unterhaltung",))

# A compact set of MVW prefilter terms per canonical filter. The full alias map
# above is for classifying returned rows; sending all variants as separate
# queries would be needlessly large.
_SEARCH_TERMS: dict[str, tuple[str, ...]] = {
    "Action": ("Action", "Actionfilm", "Actionthriller"),
    "Abenteuer": ("Abenteuer", "Abenteuerfilm"),
    "Animation": ("Animation", "Animationsfilm", "Zeichentrick", "Zeichentrickfilm"),
    "Biografie": ("Biografie", "Biographie", "Biopic"),
    "Dokumentarfilm": (
        "Dokumentarfilm", "Dokumentarfilme", "Dokumentation", "Dokumentationen",
        "Doku", "Dokus", "Reportage", "Reportagen", "Doku-Serie",
    ),
    "Drama": ("Drama", "Melodram", "Dramaserie"),
    "Familie": ("Familie", "Familienfilm", "Familienkomödie"),
    "Fantasy": ("Fantasy", "Fantasyfilm", "Märchen", "Märchenfilm"),
    "Historie": ("Historie", "Historienfilm", "Historisches Drama"),
    "Horror": ("Horror", "Horrorfilm", "Grusel", "Gruselthriller"),
    "Komödie": ("Komödie", "Komoedie", "Comedy", "Komödienstadel", "Krimikomödie"),
    "Kriegsfilm": ("Kriegsfilm", "Kriegsdrama", "Antikriegsfilm"),
    "Krimi": ("Krimi", "Kriminalfilm", "Krimireihe", "Krimiserie", "Tatort"),
    "Liebesfilm": ("Liebesfilm", "Romanze", "Liebesgeschichte"),
    "Mystery": ("Mystery", "Mysteryfilm", "Mysterythriller"),
    "Satire": ("Satire", "Politsatire", "Gesellschaftssatire"),
    "Science Fiction": ("Science Fiction", "Sci-Fi", "SciFi"),
    "Thriller": ("Thriller", "Psychothriller", "Krimithriller", "Thrillerfilm"),
    "Western": ("Western", "Westernfilm", "Italowestern", "Wildwest"),
    "Dokumentation": (
        "Dokumentation", "Dokumentationen", "Dokumentarfilm", "Dokumentarfilme",
        "Doku", "Dokus", "Reportage", "Reportagen", "Doku-Serie",
    ),
    "Fernsehfilm": (
        "Fernsehfilm", "Fernsehfilme", "Fernsehspiel", "TV-Film",
        "Fernsehfilm der Woche",
    ),
    "Kinderprogramm": (
        "Kinderprogramm", "Kinderfilm", "Kinderfilme", "Kinderserie", "Kinder",
    ),
    "Konzert": ("Konzert", "Konzerte", "Live-Konzert", "Konzertaufzeichnung"),
    "Kurzfilm": ("Kurzfilm", "Kurzfilme", "Kurzspielfilm"),
    "Magazin": ("Magazin", "Magazine", "Wochenmagazin", "Verbrauchermagazin"),
    "Musiksendung": (
        "Musiksendung", "Musikfilm", "Musik", "Konzert", "Oper", "Musical",
    ),
    "Nachrichten": (
        "Nachrichten", "Nachrichtensendung", "Tagesschau", "Tagesthemen",
        "heute journal", "ZIB",
    ),
    "Reportage": ("Reportage", "Reportagen", "Doku-Reportage"),
    "Serie": (
        "Serie", "Serien", "Fernsehserie", "TV-Serie", "Doku-Serie",
        "Krimiserie", "Dramaserie",
    ),
    "Show": (
        "Show", "Shows", "Unterhaltungsshow", "Talkshow", "Late-Night-Show",
        "Comedy-Show",
    ),
    "Spielfilm": (
        "Spielfilm", "Spielfilme", "Spielfilm-Highlights", "Spielfilm in 3sat",
        "TV-Spielfilm", "Kinofilm", "Animationsfilm", "Dokumentarischer Spielfilm",
    ),
    "Sport": ("Sport", "Sportsendung", "Sportübertragung", "Fußball", "Olympia"),
    "Theater/Bühne": (
        "Theater", "Bühne", "Bühnenprogramm", "Musiktheater", "Ballett",
        "Kabarett",
    ),
    "Unterhaltung": (
        "Unterhaltung", "Unterhaltungssendung", "Kabarett", "Show",
    ),
}
_ALIAS_KEYS_BY_LENGTH = sorted(_TARGETS, key=len, reverse=True)
_LEADING_RE = re.compile(
    r"^\s*(?:(?:zwei|drei|mehr)teiliger\s+|neuer\s+|neue\s+|neues\s+)?("
    + "|".join(re.escape(label) for label in _ALIAS_KEYS_BY_LENGTH)
    + r")\b",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"[a-zäöüß0-9]+")
_TOPIC_ALIASES: tuple[tuple[tuple[str, ...], tuple[set[str], set[str]]], ...] = tuple(
    (
        tuple(_TOKEN_RE.findall(key)),
        targets,
    )
    for key, targets in _TARGETS.items()
)
_GENRE_ORDER = {value: index for index, value in enumerate(GENRES)}
_TYPE_ORDER = {value: index for index, value in enumerate(TYPES)}
_GENRE_BY_KEY = {_normalize(value): value for value in GENRES}
_TYPE_BY_KEY = {_normalize(value): value for value in TYPES}
# Bare topic words that MVW sender topics use instead of an explicit genre
# label in a title suffix.
_TOPIC_EXTRA: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "tatort": (("Krimi",), ("Serie",)),
    "heute": ((), ("Nachrichten",)),
}


def filter_options() -> dict[str, list[str]]:
    """Options for the two fixed dropdowns, in display order."""
    return {"genres": list(GENRES), "types": list(TYPES)}


_LIBRARY_CONTENT_GENRE_TYPES: dict[str, tuple[str, ...]] = {
    "Dokumentarfilm": ("Dokumentation",),
    "TV-Film": ("Fernsehfilm",),
    "Musik": ("Musiksendung",),
    "Unterhaltung": ("Unterhaltung",),
    "Sport": ("Sport",),
    "Kinder": ("Kinderprogramm",),
    "Bühne": ("Theater/Bühne",),
}
# Overview also offers library genres represented only as types in MVW.
_GENRE_BY_KEY.update({_normalize(label): label for label in _LIBRARY_CONTENT_GENRE_TYPES})


def classify_library_metadata(
    *,
    title: str = "",
    info_line: str = "",
    content_genres: Iterable[str] = (),
    series: bool = False,
) -> list[str]:
    """Fixed programme types for one recording from its own metadata.

    The EPG info line and a title suffix are the explicit form of a recording
    (``Spielfilm USA 1998``, ``- Fernsehfilm, Deutschland 2024``). Content
    genres are only a fallback when no explicit form exists, and the episode
    marker/series name adds ``Serie``. An unclear recording stays untyped
    instead of being guessed from its filing folder.
    """
    found_genres: set[str] = set()
    found_types: set[str] = set()
    for text in _title_suffixes(title):
        for label in _leading_targets(text):
            _apply((found_genres, found_types), label)
    if info_line:
        for label in _leading_targets(info_line):
            _apply((found_genres, found_types), label)
    if series:
        found_types.add("Serie")
    if not found_types:
        for value in content_genres:
            for target in _LIBRARY_CONTENT_GENRE_TYPES.get(str(value).strip(), ()):
                if _normalize(target) in _TYPE_BY_KEY:
                    found_types.add(target)
    return sorted(found_types, key=lambda value: _TYPE_ORDER.get(value, 999))


def facet_values(value: str | None) -> set[str]:
    """Case-insensitive alternatives for library, series and pending filters."""
    return {part.strip().casefold() for part in (value or "").split("|") if part.strip()}


def _canonical_selection(value: object, labels: Mapping[str, str]) -> str | None:
    selected = []
    for part in str(value or "").split("|"):
        label = labels.get(_normalize(part))
        if label is None:
            return None
        if label not in selected:
            selected.append(label)
    return "|".join(selected)


def canonical_genre(value: object) -> str | None:
    return _canonical_selection(value, _GENRE_BY_KEY)


def canonical_type(value: object) -> str | None:
    return _canonical_selection(value, _TYPE_BY_KEY)


def _genre_targets(genre: str | None) -> list[str]:
    selection = canonical_genre(genre)
    if not selection:
        return []
    return [
        target
        for label in selection.split("|")
        for target in ((label,) if label in _GENRE_ORDER else _LIBRARY_CONTENT_GENRE_TYPES[label])
    ]


def search_terms(
    *,
    genre: str | None = None,
    program_type: str | None = None,
) -> list[str]:
    """MVW query terms for all alternatives in one selected filter.

    When both filters are selected the genre supplies the MVW prefilter and the
    local classification enforces both conditions; MVW's query array has no way
    to express two ANDed OR-groups over one field set. A genre prefilter is
    usually the narrower candidate set.
    """
    targets = _genre_targets(genre)
    if not targets and (types := canonical_type(program_type)):
        targets = types.split("|")
    return list(dict.fromkeys(
        term
        for target in targets
        for term in (_SEARCH_TERMS.get(target) or _TERMS_BY_TARGET.get(target, ()))
    ))


def _apply(
    found: tuple[set[str], set[str]],
    raw_label: str,
) -> None:
    targets = _TARGETS.get(_normalize(raw_label))
    if targets is None:
        return
    found[0].update(targets[0])
    found[1].update(targets[1])


def _leading_targets(text: str) -> list[str]:
    match = _LEADING_RE.match((text or "").lstrip())
    return [match.group(1)] if match else []


def _title_suffixes(title: str) -> list[str]:
    parts = (title or "").split(" - ")
    if len(parts) < 2:
        return []
    # A title such as "Foo - Teil 2 - Spielfilm, USA 2008" carries the
    # metadata in its last segment.
    return [parts[-1].strip()]


def _topic_targets(topic: str) -> list[str]:
    tokens = set(_TOKEN_RE.findall((topic or "").casefold()))
    if not tokens:
        return []
    matched: list[str] = []
    for label_tokens, targets in _TOPIC_ALIASES:
        if not label_tokens or not all(token in tokens for token in label_tokens):
            continue
        matched.extend(targets[0])
        matched.extend(targets[1])
    for token, (genres, types) in _TOPIC_EXTRA.items():
        if token in tokens:
            matched.extend(genres)
            matched.extend(types)
    return matched


def classify_row(row: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Return fixed ``(genres, types)`` for one normalized MVW row."""
    title = str(row.get("title") or row.get("name") or "")
    topic = str(row.get("topic") or "")
    description = str(row.get("description") or "")

    found_genres: set[str] = set()
    found_types: set[str] = set()

    for text in _title_suffixes(title):
        for label in _leading_targets(text):
            _apply((found_genres, found_types), label)
    if description:
        for label in _leading_targets(description):
            _apply((found_genres, found_types), label)
    topic_types: set[str] = set()
    for label in _topic_targets(topic):
        # _topic_targets returns canonical values already; use the reverse maps
        # only to keep the sets direct.
        if label in _GENRE_ORDER:
            found_genres.add(label)
        if label in _TYPE_ORDER:
            topic_types.add(label)
    # A title/description form (for example "Kurzfilm, Deutschland") is
    # authoritative; a broad sender topic such as "Spielfilm" must not add a
    # conflicting type to that row.
    if not found_types:
        found_types.update(topic_types)

    genres = sorted(found_genres, key=lambda genre: _GENRE_ORDER.get(genre, 999))
    types = sorted(found_types, key=lambda value: _TYPE_ORDER.get(value, 999))
    return genres, types


def attach_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill ``genres`` and ``types`` on normalized rows in place."""
    for row in rows:
        genres, types = classify_row(row)
        row["genres"] = genres
        row["types"] = types
    return rows


def filter_rows(
    rows: list[dict[str, Any]],
    *,
    genre: str | None = None,
    program_type: str | None = None,
) -> list[dict[str, Any]]:
    """Match any alternative per field, requiring both fields when selected."""
    genres = set(_genre_targets(genre))
    genre_types = genres.difference(_GENRE_ORDER)
    types = set((canonical_type(program_type) or "").split("|")) if program_type else set()
    return [
        row for row in rows
        if (
            not genre
            or not genres.isdisjoint(row.get("genres") or ())
            or (genre_types and not genre_types.isdisjoint(row.get("types") or ()))
        )
        and (not types or not types.isdisjoint(row.get("types") or ()))
    ]


def sort_rows(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """Sort rows by the joined genre or type label, missing values last."""
    field, _, direction = (sort or "").partition("-")
    if field not in {"genres", "types"}:
        return rows
    descending = direction == "desc"

    def key(row: dict[str, Any]) -> tuple[int, str]:
        values = row.get(field) or []
        if not values:
            return (1, "")
        return (0, ", ".join(str(value) for value in values).casefold())

    present = [row for row in rows if key(row)[0] == 0]
    missing = [row for row in rows if key(row)[0] == 1]
    present.sort(key=key, reverse=descending)
    return present + missing
