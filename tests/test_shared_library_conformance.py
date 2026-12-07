"""Where the shared library owns a function, and where a port must stay.

`movie_nfo_lib` is the single source of truth for .txt/.log metadata and for
text similarity. Four app-local helpers look similar to shared functions but
have different contracts: they are deliberate ports of Avior-Go rules or feed
a different UI contract. These tests pin the measured relationship on concrete
examples so nobody swaps one for the other and silently changes results.
"""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from movie_metadata.nfo_xml import get_rating
from movie_metadata.text_utils import extract_description, normalize_title as shared_normalize_title, read_text as shared_read_text

from avior_mediamanagement.library import (
    _sidecar_description,
    decode_sidecar,
    normalize_title,
    sidecar_fields,
)
from avior_mediamanagement.library_metadata_worker import nfo_ratings
from avior_mediamanagement.rules import txt_info_line_and_year

FIXTURES = Path(__file__).parent / "fixtures" / "avior-go"
POOL_STEM = "Die Löwin_2026-08-03-22-58-00-arte HD (deu)"


def test_duplicate_key_normalization_is_not_the_shared_title_normalizer() -> None:
    """The local key mirrors Go's DuplicateNameKey: no separators, no spaces.

    Delegating to movie_metadata.text_utils.normalize_title would turn
    'terraxmars' into 'terra x mars' and break Avior-Go duplicate matching.
    """
    assert normalize_title("Terra X - Mars") == "terraxmars"
    assert shared_normalize_title("Terra X - Mars") == "terra x mars"
    assert normalize_title("Ä Ö Ü ß 2024") == "äöüß2024"
    assert shared_normalize_title("Ä Ö Ü ß 2024").startswith("ä ö ü")


def test_sidecar_reading_returns_text_not_line_list(tmp_path: Path) -> None:
    """The app needs the original line breaks for log parsing.

    The shared `read_text` returns stripped, non-empty lines for similarity
    work; replacing the local decoder would change every log parser.
    """
    path = tmp_path / "sample.txt"
    path.write_bytes(b"a\r\nb\n")
    assert decode_sidecar(path.read_bytes()) == "a\r\nb\n"
    assert shared_read_text(path) == ["a", "b"]


def test_description_contracts_differ_on_a_real_sidecar(tmp_path: Path) -> None:
    """The app keeps DVBMS '|' fields as paragraphs; the shared helper truncates."""
    stem = "sample"
    shutil.copy2(FIXTURES / f"{POOL_STEM}.txt", tmp_path / f"{stem}.txt")
    (tmp_path / f"{stem}.ts").write_bytes(b"")
    value = _sidecar_description(tmp_path / f"{stem}.ts")
    assert value is not None
    assert value.count("\n") >= 1
    line = (tmp_path / f"{stem}.txt").read_text(encoding="utf-8")
    description = next(l for l in line.splitlines() if l.startswith("Description="))
    shared = extract_description(description)
    assert "|" in shared
    assert shared.split("[", 1)[0] == shared.strip()


def test_nfo_ratings_agree_with_the_shared_reader_on_present_entries(
    tmp_path: Path,
) -> None:
    """Both readers choose the entry with the most votes when names repeat."""
    nfo = tmp_path / "film.nfo"
    nfo.write_text(
        "<movie><ratings>"
        "<rating name='imdb'><value>7.1</value><votes>10</votes></rating>"
        "<rating name='imdb'><value>8.2</value><votes>100</votes></rating>"
        "<rating name='themoviedb'><value>6.5</value><votes>5</votes></rating>"
        "</ratings></movie>",
        encoding="utf-8",
    )
    node = ET.parse(nfo).getroot().find("ratings")
    assert node is not None
    local = nfo_ratings(nfo)
    assert local == {
        "imdb_rating": 8.2,
        "imdb_votes": 100,
        "tmdb_rating": 6.5,
        "tmdb_votes": 5,
    }
    assert get_rating(node, "imdb")[1:] == (8.2, 100)
    assert get_rating(node, "themoviedb")[1:] == (6.5, 5)


def test_missing_nfo_measurement_stays_null_not_zero(tmp_path: Path) -> None:
    """A missing value is unknown, never 0 - filters must not match it."""
    nfo = tmp_path / "film.nfo"
    nfo.write_text("<movie><ratings/></movie>", encoding="utf-8")
    assert nfo_ratings(nfo) == {
        "imdb_rating": None,
        "imdb_votes": None,
        "tmdb_rating": None,
        "tmdb_votes": None,
    }
    node = ET.parse(nfo).getroot().find("ratings")
    assert node is not None
    assert get_rating(node, "imdb")[1:] == (0.0, 0)


@pytest.mark.parametrize(("info", "year"), [("Spielfilm Deutschland 2024", 2024), ("1980er-Jahre", None)])
def test_year_parsing_delegates_to_the_shared_library(info: str, year: int | None) -> None:
    """Direct delegation: no local year parser exists beside the shared one."""
    assert txt_info_line_and_year(info, "")[1] == year


def test_sidecar_fields_delegate_to_the_shared_library(tmp_path: Path) -> None:
    stem = "Die Löwin_2026-08-03-22-58-00-arte HD (deu)"
    for suffix in (" .ts", ".txt", ".log"):
        shutil.copy2(FIXTURES / f"{stem}{suffix}", tmp_path / f"{stem}{suffix.lstrip()}")
    recording = tmp_path / f"{stem}.ts"
    assert sidecar_fields(recording) == (
        2024,
        "Spielfilm Deutschland/Estland/Lettland 2024",
        100,
    )
