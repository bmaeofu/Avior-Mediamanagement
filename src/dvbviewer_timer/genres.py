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
# name, never a common word: "kommissar" only appears in crime series, "mord"
# appears in film titles, episode names and song titles.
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
    folded_info = f"{info_line} {subtitle}".casefold()
    for genre, needles in _INFO_LINE_GENRES:
        if any(_names(folded_info, needle) for needle in needles):
            return genre
    head = _series_part(title).casefold()
    for genre, needles in _TITLE_GENRES:
        if any(_names(head, needle) for needle in needles):
            return genre
    return ""


def library_genre(path: Path, title: str, *, info_line: str = "") -> str:
    """The directory first, then the title: the filing is the better evidence."""
    return directory_genre(path) or classify(title, info_line=info_line)
