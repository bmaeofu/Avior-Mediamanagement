"""Was ein Konto über eine Arbeit sagt: gesehen, ansehen, Bewertung, Status, Notiz."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from avior_mediamanagement.media_marks import MediaMarks


def store(tmp_path: Path) -> MediaMarks:
    return MediaMarks(tmp_path / "media-marks.sqlite")


def without_status_at(
    marks: dict[int, dict[str, object]],
) -> dict[int, dict[str, object]]:
    """Drop the `status_at` field mine() grew; the stable fields stay asserted."""
    return {
        tmdb: {field: value for field, value in row.items() if field != "status_at"}
        for tmdb, row in marks.items()
    }


def test_a_film_row_carries_all_fields_of_one_account(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 27205, 5)
    marks.set_status("anna", 27205, "gesehen")
    marks.set_note("anna", 27205, "Traum im Traum")

    assert without_status_at(marks.mine("anna")) == {
        27205: {"rating": 5, "status": "gesehen", "note": "Traum im Traum"}
    }

    marks.set_status("anna", 27205, "schauen")
    assert without_status_at(marks.mine("anna"))[27205] == {
        "rating": 5,
        "status": "schauen",
        "note": "Traum im Traum",
    }
    marks.close()


def test_the_library_mark_and_the_film_share_one_row(tmp_path: Path) -> None:
    """The same work, named by its file and by its TMDB id: one row."""
    marks = store(tmp_path)
    work = marks.resolve("anna", ["tmdb:27205", "name:inception"])
    marks.set("anna", work, ["tmdb:27205", "name:inception"], watched=True)
    marks.set_rating("anna", 27205, 4)

    # The copy without an .nfo answers to the name key, which is bound to it.
    assert marks.resolve("anna", ["name:inception"]) == "tmdb:27205"
    assert marks.all("anna") == {"tmdb:27205": {"watched": True, "wanted": False}}
    assert without_status_at(marks.mine("anna")) == {
        27205: {"rating": 4, "status": None, "note": None}
    }
    marks.close()


def test_accounts_are_separate(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 27205, 5)
    marks.set_status("ben", 27205, "kein_interesse")

    assert without_status_at(marks.mine("anna")) == {
        27205: {"rating": 5, "status": None, "note": None}
    }
    assert without_status_at(marks.mine("ben")) == {
        27205: {"rating": None, "status": "kein_interesse", "note": None}
    }
    marks.close()


def test_mine_hides_status_at_without_status(tmp_path: Path) -> None:
    """A merged legacy row can carry a date without a status; mine() hides it."""
    marks = store(tmp_path)
    marks.set_note("anna", 7, "Randnotiz")
    marks._db.execute(
        "UPDATE media_marks SET status = NULL, status_at = '2026-12-01'"
        " WHERE username = 'anna' AND tmdb_id = 7"
    )
    marks._db.commit()
    assert marks.mine("anna")[7]["status_at"] is None
    marks.close()


def test_the_average_ignores_films_without_a_rating(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 1, 4)
    marks.set_rating("ben", 1, 5)
    marks.set_status("ben", 2, "gesehen")

    assert marks.ratings() == {1: {"avg": 4.5, "count": 2}}
    marks.close()


def test_stored_new_rows_are_cleared_when_a_store_opens(tmp_path: Path) -> None:
    """The old default state is absence now; ratings and notes survive."""
    import sqlite3

    raw = sqlite3.connect(tmp_path / "media-marks.sqlite")
    raw.executescript(
        """
        CREATE TABLE media_marks (
            username TEXT NOT NULL, work_key TEXT NOT NULL, tmdb_id INTEGER,
            rating INTEGER, status TEXT, note TEXT,
            watched INTEGER NOT NULL DEFAULT 0, wanted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (username, work_key)
        );
        """
    )
    raw.executemany(
        "INSERT INTO media_marks VALUES (?,?,?,?,?,?,?,?,?)",
        [
            ("anna", "tmdb:1", 1, None, "neu", None, 0, 0, "x"),
            ("anna", "tmdb:2", 2, 4, "neu", "Tipp", 0, 0, "x"),
            ("anna", "tmdb:3", 3, None, "gesehen", None, 0, 0, "x"),
        ],
    )
    raw.commit()
    raw.close()

    marks = MediaMarks(tmp_path / "media-marks.sqlite")

    assert marks.status_ids("anna", "neu") == []
    assert marks.status_ids("anna", "gesehen") == [3]
    assert marks.statuses_by_tmdb("anna") == {3: "gesehen"}
    assert marks.statuses_by_work_key("anna") == {"tmdb:3": "gesehen"}
    assert marks.ratings_by_work_key("anna") == {"tmdb:2": 4.0}
    detail = marks.detail("anna", "tmdb:2")
    assert detail["rating"] == 4
    assert detail["status"] is None
    assert detail["note"] == "Tipp"
    # The row that carried only "neu" is gone entirely.
    assert marks.detail("anna", "tmdb:1")["rating"] is None


def test_a_row_without_any_value_disappears(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_note("anna", 9, "nur eine Notiz")
    marks.delete_note("anna", 9)

    assert marks.mine("anna") == {}
    # A cleared checkbox pair deletes the row and its bindings.
    marks.set("anna", "tmdb:7", ["tmdb:7", "name:seven"], watched=True)
    marks.set("anna", "tmdb:7", watched=False)
    assert marks.all("anna") == {}
    assert marks.resolve("anna", ["name:seven"]) == "name:seven"
    marks.close()


def test_eine_geloeschte_notiz_laesst_die_anderen_werte_stehen(tmp_path: Path) -> None:
    marks = store(tmp_path)
    marks.set_rating("anna", 7, 3)
    marks.set_note("anna", 7, "später")
    marks.delete_note("anna", 7)

    assert without_status_at(marks.mine("anna")) == {
        7: {"rating": 3, "status": None, "note": None}
    }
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
    assert marks.ids_by_average() == [1, 5, 2]
    marks.close()


def test_the_two_old_files_are_read_once(tmp_path: Path) -> None:
    """Seen/wanted and the film marks end up in one table, keyed by the work."""
    library = sqlite3.connect(tmp_path / "library-marks.sqlite")
    library.executescript(
        """
        CREATE TABLE marks (username TEXT, mark_key TEXT, watched INTEGER, wanted INTEGER,
                            updated_at TEXT, PRIMARY KEY (username, mark_key));
        CREATE TABLE mark_aliases (username TEXT, alias_key TEXT, work_key TEXT,
                                   PRIMARY KEY (username, alias_key));
        """
    )
    library.execute(
        "INSERT INTO marks VALUES ('anna', 'tmdb:27205', 1, 0, '2026-11-01T10:00:00+00:00')"
    )
    library.execute(
        "INSERT INTO marks VALUES ('anna', 'name:irgendwas', 0, 1, '2026-11-01T10:00:00+00:00')"
    )
    library.execute("INSERT INTO mark_aliases VALUES ('anna', 'name:inception', 'tmdb:27205')")
    library.commit()
    library.close()

    films = sqlite3.connect(tmp_path / "movie-user-data.sqlite")
    films.executescript(
        """
        CREATE TABLE movie_user_data (username TEXT, tmdb_id INTEGER, rating INTEGER,
                                      status TEXT, note TEXT, updated_at TEXT,
                                      PRIMARY KEY (username, tmdb_id));
        """
    )
    films.execute("INSERT INTO movie_user_data VALUES ('anna', 27205, 4, 'gesehen', 'Tipp', 'x')")
    films.execute("INSERT INTO movie_user_data VALUES ('ben', 7, 5, NULL, NULL, 'x')")
    films.commit()
    films.close()

    marks = store(tmp_path)
    imported = marks.import_legacy(
        tmp_path / "library-marks.sqlite", tmp_path / "movie-user-data.sqlite"
    )

    assert imported == 4
    assert marks.all("anna") == {
        "tmdb:27205": {"watched": True, "wanted": False},
        "name:irgendwas": {"watched": False, "wanted": True},
    }
    assert without_status_at(marks.mine("anna")) == {
        27205: {"rating": 4, "status": "gesehen", "note": "Tipp"}
    }
    assert without_status_at(marks.mine("ben")) == {
        7: {"rating": 5, "status": None, "note": None}
    }
    assert marks.resolve("anna", ["name:inception"]) == "tmdb:27205"
    # A second start must not import again.
    assert marks.import_legacy(
        tmp_path / "library-marks.sqlite", tmp_path / "movie-user-data.sqlite"
    ) == 0
    marks.close()


def test_resolve_many_uses_alias_bindings_per_account(tmp_path: Path) -> None:
    """The batch resolution honours the alias table of one account only."""
    marks = store(tmp_path)
    marks.edit("anna", "name:alpha", {"status": "gesehen"})
    marks.bind("anna", "name:alpha", ("name:Alpha - Eins 20251201200000",))

    assert marks.resolve_many(
        "anna", [("name:Alpha - Eins 20251201200000",), ("name:beta",)]
    ) == ["name:alpha", "name:beta"]
    assert marks.resolve_many("bert", [("name:Alpha - Eins 20251201200000",)]) == [
        "name:Alpha - Eins 20251201200000"
    ]
    assert marks.statuses_by_work_key("anna") == {"name:alpha": "gesehen"}
    assert marks.statuses_by_work_key("bert") == {}


def test_marks_by_work_key_cover_tmdb_and_name_keys(tmp_path: Path) -> None:
    """Filters read statuses and ratings under both key spellings."""
    marks = store(tmp_path)
    marks.set_status("anna", 5, "gesehen")
    marks.set_rating("anna", 6, 4)
    marks.edit("anna", "name:alpha", {"status": "schauen", "rating": 2})

    assert marks.statuses_by_work_key("anna") == {
        "tmdb:5": "gesehen",
        "name:alpha": "schauen",
    }
    assert marks.ratings_by_work_key("anna") == {
        "tmdb:6": 4.0,
        "name:alpha": 2.0,
    }


def test_ids_with_rating_selects_the_account_and_the_range(tmp_path: Path) -> None:
    from avior_mediamanagement.media_marks import MediaMarks

    marks = MediaMarks(tmp_path / "media-marks.sqlite")
    marks.set_rating("anna", 1, 5)
    marks.set_rating("anna", 2, 3)
    marks.set_rating("anna", 3, 4)
    marks.set_rating("bert", 1, 4)

    assert marks.ids_with_rating("anna", 4, 5) == frozenset({1, 3})
    assert marks.ids_with_rating("anna", 1, 3) == frozenset({2})
    assert marks.ids_with_rating("bert", 4, 5) == frozenset({1})
    assert marks.ids_with_rating("anna", 5, 5) == frozenset({1})


def test_choosing_a_status_stamps_today_and_a_manual_day_wins(
    tmp_path: Path, monkeypatch
) -> None:
    import avior_mediamanagement.media_marks as module

    days = iter(["2026-12-01", "2026-12-02", "2026-12-03"])
    monkeypatch.setattr(module, "_date_in", lambda _zone: next(days))

    marks = store(tmp_path)
    work = "tmdb:27205"
    marks.set_status("anna", 27205, "gesehen")
    assert marks.detail("anna", work)["status_at"] == "2026-12-01"
    assert marks.summaries("anna", [work])[work]["status_at"] == "2026-12-01"

    # Choosing a status always stamps the current day, even for the same value.
    marks.set_status("anna", 27205, "gesehen")
    assert marks.detail("anna", work)["status_at"] == "2026-12-02"

    # The dialog field overrides the automatic day.
    marks.edit("anna", work, {"status": "schauen", "status_at": "2025-03-04"})
    assert marks.detail("anna", work)["status_at"] == "2025-03-04"

    # Clearing the status clears the date too.
    marks.set_status("anna", 27205, None)
    assert marks.detail("anna", work)["status_at"] is None
    marks.close()


def test_an_old_store_gains_the_status_date_column(tmp_path: Path) -> None:
    path = tmp_path / "media-marks.sqlite"
    legacy = sqlite3.connect(path)
    legacy.execute(
        """
        CREATE TABLE media_marks (
            username TEXT NOT NULL,
            work_key TEXT NOT NULL,
            tmdb_id INTEGER,
            rating INTEGER,
            status TEXT,
            note TEXT,
            watched INTEGER NOT NULL DEFAULT 0,
            wanted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (username, work_key)
        )
        """
    )
    legacy.execute(
        "INSERT INTO media_marks (username, work_key, status, updated_at)"
        " VALUES ('anna', 'tmdb:1', 'gesehen', '2026-11-01T10:00:00+00:00')"
    )
    legacy.commit()
    legacy.close()

    marks = MediaMarks(path)
    detail = marks.detail("anna", "tmdb:1")
    assert detail["status"] == "gesehen"
    # Made before the column existed: the row's last change is the only witness.
    assert detail["status_at"] == "2026-11-01"
    # A rating-only row has no status, so it gets no status date.
    legacy = sqlite3.connect(path)
    legacy.execute(
        "INSERT INTO media_marks (username, work_key, rating, updated_at)"
        " VALUES ('anna', 'tmdb:2', 4, '2026-11-02T10:00:00+00:00')"
    )
    legacy.commit()
    legacy.close()
    marks.close()

    reopened = MediaMarks(path)
    assert reopened.detail("anna", "tmdb:2")["status_at"] is None
    reopened.close()


def test_a_recording_stamped_key_merges_into_the_library_work(tmp_path: Path) -> None:
    path = tmp_path / "media-marks.sqlite"
    legacy = sqlite3.connect(path)
    legacy.executescript(
        """
        CREATE TABLE media_marks (
            username TEXT NOT NULL, work_key TEXT NOT NULL, tmdb_id INTEGER,
            rating INTEGER, status TEXT, note TEXT,
            watched INTEGER NOT NULL DEFAULT 0, wanted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL, status_at TEXT,
            PRIMARY KEY (username, work_key)
        );
        CREATE TABLE mark_aliases (
            username TEXT NOT NULL, alias_key TEXT NOT NULL, work_key TEXT NOT NULL,
            PRIMARY KEY (username, alias_key)
        );
        INSERT INTO media_marks
            (username, work_key, status, note, updated_at, status_at)
        VALUES ('anna', 'name:hildegardknefichwillalles202612061054003sathdac3deu',
                'schauen', '1:18 gehts weiter', '2026-12-06T21:42:08+00:00', '2026-12-06');
        INSERT INTO media_marks
            (username, work_key, rating, status, updated_at, status_at)
        VALUES ('anna', 'name:hildegardknefichwillalles',
                4, 'gesehen', '2026-12-07T21:01:11+00:00', '2026-12-07');
        INSERT INTO mark_aliases VALUES
            ('anna', 'name:hildegardknefichwillalles202612061054003sathdac3deu',
             'name:hildegardknefichwillalles202612061054003sathdac3deu');
        """
    )
    legacy.commit()
    legacy.close()

    marks = MediaMarks(path)

    detail = marks.detail("anna", "name:hildegardknefichwillalles")
    assert detail["note"] == "1:18 gehts weiter"
    assert detail["rating"] == 4
    assert detail["status"] == "gesehen"
    rows = sqlite3.connect(path).execute(
        "SELECT work_key FROM media_marks WHERE username = 'anna'"
    ).fetchall()
    assert rows == [("name:hildegardknefichwillalles",)]
    marks.close()
