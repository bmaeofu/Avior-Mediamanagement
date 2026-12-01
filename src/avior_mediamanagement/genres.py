"""Genre labels derived from a title, an Info line and the recording's directory.

The library is sorted into KrimiHD, DokHD, FilmeHD, SerienHD and MusikvideosHD, so
the directory is the first and best answer. This module covers the cases it
cannot: an airing that is not recorded yet, and the 1502 recordings that sit
outside those folders.

The keyword tables of `move_transcoded` were the starting point. Their series
lists are hand-curated and useful; their short words are not - "mord", "tote",
"traum" and "planet" turned a Bergdoktor episode into a crime film and a
Traumschiff film into a documentary. Only what survives that test is here. The
rule is 80/20: a word belongs in the list when it cannot mean anything else in
this library, not when it usually means the right thing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping, Sequence

GENRES = ("krimi", "doku", "spielfilm", "serie", "musik", "unterhaltung")

# The directory a recording lives in. This is what move_transcoded decided when
# it filed it, so it outranks every keyword.
_DIRECTORY_GENRES = (
    ("krimi", ("krimi",)),
    ("doku", ("dok",)),
    ("spielfilm", ("film",)),
    ("serie", ("serie",)),
    ("musik", ("musik",)),
    ("unterhaltung", ("unterhaltung",)),
)

# DVBMS states the genre in the Info line of an airing ("Krimireihe", "Doku").
# Checked before the title, because the broadcaster knows more than a file name.
_INFO_LINE_GENRES = (
    ("krimi", ("krimireihe", "krimiserie", "kriminalfilm", "krimi")),
    ("doku", ("dokumentation", "dokumentarfilm", "dokumentarspiel", "reportage")),
    ("musik", ("musiksendung", "konzert", "livekonzert", "oper ", "operngala")),
    ("unterhaltung", ("komödie", "komoedie", "kabarett", "comedy", "quizshow", "talkshow")),
    ("spielfilm", ("spielfilm", "fernsehfilm", "kinofilm", "melodram")),
)

# Series names that identify their genre on their own. Every entry is a proper
# name, never a common word: "kommissar" occurs only in crime series, while "mord"
# occurs in film titles, episode names and song titles.
_TITLE_GENRES = (
    (
        "krimi",
        (
            "tatort",
            "polizeiruf",
            "soko ",
            "kommissar",
            "kommissarin",
            "inspector ",
            "inspektor ",
            "mordkommission",
            "krimiserie",
            "krimireihe",
            "derrick",
            "wilsberg",
            "münsteraner tatort",
        ),
    ),
    (
        "doku",
        (
            "terra x",
            "quarks",
            "nordstory",
            "mit offenen karten",
            "stadt land kunst",
            "leschs kosmos",
            "scobel",
            "planet schule",
            "zu tisch",
            "aktiv und gesund",
            "alpha-centauri",
            "telekolleg",
            "sagenhaft",
            "die glorreichen 10",
            "abenteuer wildnis",
            "wunderschön",
            "die nordreportage",
            "handwerkskunst",
            "campus talks",
            "täterjagd",
        ),
    ),
    (
        "musik",
        (
            "rockpalast",
            "jazztage",
            "jazzwoche",
            "jazzline",
            "philharmon",
            "sinfonie",
            "symphonie",
            "new pop festival",
            "in concert",
            "crossroads",
            "bigband",
            "orchester",
            "last night of the proms",
        ),
    ),
)


def directory_genre(path: Path) -> str:
    """The genre the recording's directory names, or "" when it names none."""
    for part in reversed(path.parent.parts):
        folded = part.casefold()
        for genre, needles in _DIRECTORY_GENRES:
            if any(needle in folded for needle in needles):
                return genre
    return ""


# The names move_transcoded uses for its directories. Their tables are written
# against these, so they are folded onto the labels this service speaks.
_ALIASES = {
    "dok": "doku",
    "doku": "doku",
    "filme": "spielfilm",
    "film": "spielfilm",
    "spielfilm": "spielfilm",
    "serien": "serie",
    "serie": "serie",
    "krimi": "krimi",
    "musik": "musik",
    "unterhaltung": "unterhaltung",
}


def _label(value: object) -> str:
    folded = str(value or "").strip().casefold()
    return _ALIASES.get(folded, "")


class GenreRules:
    """The curated tables, either built in or read from move_transcoded."""

    def __init__(
        self,
        *,
        overrides: dict[str, str] | None = None,
        info_line: tuple[tuple[str, tuple[str, ...]], ...] = (),
        source: str | None = None,
    ) -> None:
        self.overrides = overrides or {}
        self.info_line = info_line
        self.source = source

    @classmethod
    def from_file(cls, path: str | Path | None) -> "GenreRules":
        """Read move_transcoded's config.yaml; anything unusable is skipped."""
        if not path:
            return cls()
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError:
            return cls()
        try:
            import yaml  # noqa: PLC0415 - only needed when a rules file exists

            data = yaml.safe_load(raw) or {}
        except Exception:  # noqa: BLE001 - a broken file must not stop the service
            return cls()
        if not isinstance(data, dict):
            return cls()

        overrides: dict[str, str] = {}
        for title, genre in (data.get("series_genre_overrides") or {}).items():
            label = _label(genre)
            if label and str(title).strip():
                overrides[str(title).strip().casefold()] = label

        def tables(key: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
            entries = data.get(key) or {}
            if not isinstance(entries, dict):
                return ()
            built: list[tuple[str, tuple[str, ...]]] = []
            for genre, words in entries.items():
                label = _label(genre)
                if not label or not isinstance(words, (list, tuple)):
                    continue
                needles = tuple(
                    str(word).strip().casefold() for word in words if str(word).strip()
                )
                if needles:
                    built.append((label, needles))
            return tuple(built)

        # Only the decisions and the facts travel: the hand corrections and the
        # genre words of the broadcaster's Info line. The title keyword lists stay
        # in move_transcoded - there they are one signal among several (series
        # directory, EPG, pool presence), here they would be a lone guess, and the
        # words that misfile a Bergdoktor episode are exactly the words the
        # curated built-in lists dropped.
        return cls(
            overrides=overrides,
            info_line=tables("epg_genre_rules"),
            source=str(path),
        )

    def classify(self, title: str, *, info_line: str = "", subtitle: str = "") -> str:
        """Overrides, then Info line, then series name, then the built-ins."""
        head = _series_part(title).casefold()
        if head in self.overrides:
            return self.overrides[head]
        folded_info = f"{info_line} {subtitle}".casefold()
        for genre, needles in (*self.info_line, *_INFO_LINE_GENRES):
            if any(_names(folded_info, needle) for needle in needles):
                return genre
        for genre, needles in (*_EXTRA, *_TITLE_GENRES):
            if any(_names(head, needle) for needle in needles):
                return genre
        return ""


_ACTIVE = GenreRules()
_EXTRA: tuple[tuple[str, tuple[str, ...]], ...] = ()


def configure(
    path: str | Path | None = None,
    keywords: Mapping[str, Sequence[str]] | None = None,
) -> GenreRules:
    """Point the classifier at a rules file and at the operator's own words.

    `keywords` are the entries the operator picked from a rules file: only those
    travel, so a word someone adds there for their own filing does not silently
    change an answer here.
    """
    global _ACTIVE, _EXTRA
    _ACTIVE = GenreRules.from_file(path)
    extra: list[tuple[str, tuple[str, ...]]] = []
    for genre, words in (keywords or {}).items():
        label = _label(genre)
        if not label:
            continue
        needles = tuple(str(word).strip().casefold() for word in words if str(word).strip())
        if needles:
            extra.append((label, needles))
    _EXTRA = tuple(extra)
    return _ACTIVE


def active() -> GenreRules:
    return _ACTIVE


def _names(text: str, needle: str) -> bool:
    """Whole-word match: "Tatorte in der Jungsteinzeit" is not a Tatort."""
    word = needle.strip()
    if not word:
        return False
    pattern = rf"(?<![a-zäöüß0-9]){re.escape(word)}(?![a-zäöüß0-9])"
    return re.search(pattern, text) is not None


def _series_part(title: str) -> str:
    """The part before the first " - ": "SOKO Leipzig - Folge" -> "SOKO Leipzig".

    The library names files "series - episode", so an episode title like
    "Kommissar Rex" must not decide the genre of a children's series.
    """
    head, separator, _rest = title.partition(" - ")
    return head if separator else title


def classify(title: str, *, info_line: str = "", subtitle: str = "") -> str:
    """The genre a title and its Info line name, or "" when they name none."""
    return _ACTIVE.classify(title, info_line=info_line, subtitle=subtitle)


def matches(
    title: str, *, kind: str | None, info_line: str = "", subtitle: str = ""
) -> bool:
    """Whether a title belongs to the requested genre.

    The genre is decided first - Info line, then the series name - and only a
    word the classifier does not know falls back to a plain substring check, so a
    caller can still filter by "thriller" or any other label.
    """
    if not kind:
        return True
    needle = kind.strip().casefold()
    if not needle:
        return True
    if classify(title, info_line=info_line, subtitle=subtitle) == needle:
        return True
    return needle in f"{info_line} {subtitle}".casefold()


def library_genre(path: Path, title: str, *, info_line: str = "") -> str:
    """The directory first, then the title: the filing is the better evidence."""
    return directory_genre(path) or classify(title, info_line=info_line)
