"""move_transcoded's tables, read at runtime instead of copied into code."""

from __future__ import annotations

from pathlib import Path

import pytest

from dvbviewer_timer import genres

RULES = """
series_genre_overrides:
  der bergdoktor: serie
  zora kocht's einfach: dok
epg_genre_rules:
  krimi:
    - krimireihe
  dok:
    - reportage
filename_keyword_rules:
  krimi:
    - wilsberg
  dok:
    - quark
"""


@pytest.fixture(autouse=True)
def reset() -> None:
    genres.configure(None)
    yield
    genres.configure(None)


def write(tmp_path: Path, content: str = RULES) -> Path:
    path = tmp_path / "move_transcoded.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def test_a_hand_override_beats_every_keyword(tmp_path: Path) -> None:
    rules = genres.configure(write(tmp_path))

    assert rules.classify("Der Bergdoktor") == "serie"
    assert genres.classify("Der Bergdoktor") == "serie"


def test_the_epg_words_of_the_file_are_used(tmp_path: Path) -> None:
    genres.configure(write(tmp_path))

    assert genres.classify("Irgendein Titel", info_line="Reportage") == "doku"
    assert genres.classify("Irgendein Titel", info_line="Krimireihe") == "krimi"


def test_the_title_keywords_of_the_file_are_not_imported(tmp_path: Path) -> None:
    """They are tuned for filing, where EPG and pool presence sit beside them."""
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "filename_keyword_rules:\n  krimi:\n    - traumschiff\n", encoding="utf-8"
    )
    genres.configure(bad)

    assert genres.classify("Das Traumschiff") == ""


def test_the_built_in_names_still_apply_with_a_rules_file(tmp_path: Path) -> None:
    genres.configure(write(tmp_path))

    assert genres.classify("Quarks & Co - Sendung") == "doku"
    assert genres.classify("Tatort - Der Tod ist einsam") == "krimi"


def test_a_missing_file_leaves_the_built_in_rules(tmp_path: Path) -> None:
    rules = genres.configure(tmp_path / "gibtsnicht.yaml")

    assert rules.source is None
    assert genres.classify("Tatort - Der Tod ist einsam") == "krimi"


def test_a_broken_file_is_ignored_instead_of_raising(tmp_path: Path) -> None:
    rules = genres.configure(write(tmp_path, "krimi: [unclosed"))

    assert rules.source is None
    assert genres.classify("Tatort - Der Tod ist einsam") == "krimi"


def test_the_directory_still_outranks_the_file(tmp_path: Path) -> None:
    genres.configure(write(tmp_path))

    genre = genres.library_genre(Path("/media/tv/DokHD/Quarks.mkv"), "Quarks")

    assert genre == "doku"
