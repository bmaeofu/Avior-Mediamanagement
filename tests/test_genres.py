"""Only words that cannot mean anything else in this library."""

from __future__ import annotations

from pathlib import Path

from avior_mediamanagement.genres import classify, directory_genre, library_genre


def test_the_directory_outranks_every_keyword() -> None:
    genre = library_genre(
        Path("/media/tv/DokHD/Das Tatort Geheimnis.mkv"), "Das Tatort Geheimnis"
    )

    assert genre == "doku", "the file is filed as a documentary; the word is not the genre"


def test_an_episode_title_does_not_decide_the_series_genre() -> None:
    """"Kommissar Rex" in an episode must not make the series a crime show."""
    genre = classify("Racko - Ein Hund für alle Fälle (16) - Kommissar Rex")

    assert genre == ""


def test_a_word_inside_another_word_does_not_count() -> None:
    assert classify("Gewalt und Kannibalismus - Tatorte in der Jungsteinzeit") == ""
    assert classify("Das Reichsorchester") == ""


def test_a_real_crime_series_is_recognised() -> None:
    assert classify("Tatort - Der Tod ist einsam") == "krimi"
    assert classify("SOKO Wismar - Geklaut") == "krimi"


def test_the_info_line_beats_the_title() -> None:
    """DVBMS states the genre; the broadcaster knows more than the file name."""
    assert classify("Kommissar Van der Valk", info_line="Krimireihe") == "krimi"
    assert classify("Irgendein Titel", info_line="Dokumentation") == "doku"


def test_a_genre_word_in_the_info_line_only_counts_as_a_word() -> None:
    assert classify("Film", info_line="Dokumentarisches Spiel") == ""


def test_a_direction_inside_the_path_is_found() -> None:
    assert directory_genre(Path("/media/tv/KrimiHD/Tatort/x.mkv")) == "krimi"
    assert directory_genre(Path("/media/transcoded/HD1080/DokHD/x.mkv")) == "doku"
    assert directory_genre(Path("/media/tv/Unsortiert/x.mkv")) == ""
