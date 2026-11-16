"""Bewertung, Watch-Status und Notiz je Konto und Film."""

from __future__ import annotations

from pathlib import Path

from avior_mediamanagement.movie_user_data import MovieUserData


def store(tmp_path: Path) -> MovieUserData:
    return MovieUserData(tmp_path / "movie-user-data.sqlite")


def test_eine_zeile_je_konto_und_film_und_die_spalten_bleiben_unabhaengig(
    tmp_path: Path,
) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 27205, 5)
    marks.set_status("anna", 27205, "gesehen")
    marks.set_note("anna", 27205, "Traum im Traum")

    assert marks.mine("anna") == {
        27205: {"rating": 5, "status": "gesehen", "note": "Traum im Traum"}
    }

    marks.set_status("anna", 27205, "schauen")
    assert marks.mine("anna")[27205] == {
        "rating": 5,
        "status": "schauen",
        "note": "Traum im Traum",
    }
    marks.close()


def test_konten_sind_getrennt(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 27205, 5)
    marks.set_status("ben", 27205, "kein_interesse")

    assert marks.mine("anna") == {27205: {"rating": 5, "status": None, "note": None}}
    assert marks.mine("ben") == {27205: {"rating": None, "status": "kein_interesse", "note": None}}
    marks.close()


def test_der_durchschnitt_ignoriert_filme_ohne_bewertung(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 1, 4)
    marks.set_rating("ben", 1, 5)
    marks.set_status("ben", 2, "gesehen")

    assert marks.ratings() == {1: {"avg": 4.5, "count": 2}}
    marks.close()


def test_eine_geloeschte_notiz_laesst_die_anderen_werte_stehen(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 7, 3)
    marks.set_note("anna", 7, "später")
    marks.delete_note("anna", 7)

    assert marks.mine("anna") == {7: {"rating": 3, "status": None, "note": None}}
    marks.close()


def test_eine_zeile_ohne_jeden_wert_verschwindet(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_note("anna", 9, "nur eine Notiz")
    marks.delete_note("anna", 9)

    assert marks.mine("anna") == {}
    marks.close()


def test_die_id_lookups_der_filter(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_status("anna", 1, "gesehen")
    marks.set_status("anna", 2, "gesehen")
    marks.set_status("anna", 3, "schauen")
    marks.set_status("ben", 4, "gesehen")
    marks.set_rating("anna", 1, 5)
    marks.set_rating("anna", 2, 2)
    marks.set_rating("ben", 5, 4)

    assert marks.status_ids("anna", "gesehen") == [1, 2]
    assert marks.ids_with_other_status("anna", "neu") == [1, 2, 3]
    assert marks.rated_ids("anna", 3) == [1]
    # Bester Schnitt zuerst, dann die Kennung als Reihenfolge für Gleichstand.
    assert marks.ids_by_average() == [1, 5, 2]
    marks.close()
