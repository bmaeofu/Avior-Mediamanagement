"""Migration der Marken aus der Filmdatenbank in den zentralen Speicher."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from avior_mediamanagement.media_marks import MediaMarks

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import import_movie_db_userdata as import_tool  # noqa: E402


def film_database(path: Path, users: list[str]) -> Path:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
                            password_hash TEXT NOT NULL DEFAULT 'x', is_admin INTEGER NOT NULL DEFAULT 0,
                            created_at TEXT NOT NULL DEFAULT '2026-01-01');
        CREATE TABLE movies (tmdb_id INTEGER PRIMARY KEY, titel TEXT NOT NULL, jahr INTEGER,
                             medientyp TEXT NOT NULL DEFAULT 'film', genres TEXT NOT NULL DEFAULT '[]',
                             tmdb_json TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE ratings (user_id INTEGER NOT NULL, tmdb_id INTEGER NOT NULL,
                              sterne INTEGER NOT NULL, updated_at TEXT DEFAULT '2026-01-01',
                              PRIMARY KEY (user_id, tmdb_id));
        CREATE TABLE watch_status (user_id INTEGER NOT NULL, tmdb_id INTEGER NOT NULL,
                                   status TEXT NOT NULL, PRIMARY KEY (user_id, tmdb_id));
        CREATE TABLE notes (user_id INTEGER NOT NULL, tmdb_id INTEGER NOT NULL,
                            text TEXT NOT NULL, updated_at TEXT DEFAULT '2026-01-01',
                            PRIMARY KEY (user_id, tmdb_id));
        CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
                               expires_at INTEGER NOT NULL);
        """
    )
    for name in users:
        connection.execute("INSERT INTO users (name) VALUES (?)", (name,))
    connection.execute("INSERT INTO movies (tmdb_id, titel) VALUES (1, 'Eins')")
    connection.execute("INSERT INTO movies (tmdb_id, titel) VALUES (2, 'Zwei')")
    connection.execute("INSERT INTO ratings (user_id, tmdb_id, sterne) VALUES (1, 1, 5)")
    connection.execute("INSERT INTO watch_status (user_id, tmdb_id, status) VALUES (1, 1, 'gesehen')")
    connection.execute("INSERT INTO notes (user_id, tmdb_id, text) VALUES (1, 1, 'Tipp')")
    if len(users) > 1:
        connection.execute("INSERT INTO ratings (user_id, tmdb_id, sterne) VALUES (2, 2, 3)")
    connection.commit()
    connection.close()
    return path


def accounts(path: Path, rows: list[tuple[str, str | None]]) -> Path:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE users (username TEXT PRIMARY KEY, password TEXT NOT NULL,
                            role TEXT NOT NULL, must_change_password INTEGER NOT NULL DEFAULT 0,
                            created_at TEXT NOT NULL, email TEXT);
        """
    )
    connection.executemany(
        "INSERT INTO users (username, password, role, created_at, email) VALUES (?, 'x', 'user_ro', '2026-01-01', ?)",
        rows,
    )
    connection.commit()
    connection.close()
    return path


def test_ordnet_ueber_kontonamen_und_mailteil_zu(tmp_path: Path, capsys) -> None:
    films = film_database(tmp_path / "filmdatenbank.db", ["Anna", "ben"])
    users = accounts(tmp_path / "users.sqlite", [("Anna", "anna@example.org"), ("Ben", "BEN@example.org")])
    target = tmp_path / "state" / "movie-user-data.sqlite"

    assert import_tool.main(["--films", str(films), "--users", str(users), "--target", str(target), "--apply"]) == 0

    marks = MediaMarks(target)
    anna = marks.mine("Anna")[1]
    assert {field: anna[field] for field in ("rating", "status", "note")} == {
        "rating": 5,
        "status": "gesehen",
        "note": "Tipp",
    }
    assert marks.mine("Ben") == {2: {"rating": 3, "status": None, "note": None, "status_at": None}}
    marks.close()


def test_meldet_nicht_zugeordnete_namen_und_loescht_dann_nichts(tmp_path: Path, capsys) -> None:
    films = film_database(tmp_path / "filmdatenbank.db", ["Anna", "roman"])
    users = accounts(tmp_path / "users.sqlite", [("Anna", None)])
    target = tmp_path / "movie-user-data.sqlite"
    (tmp_path / "filmdatenbank.db.pre-import").write_bytes(films.read_bytes())

    code = import_tool.main(
        ["--films", str(films), "--users", str(users), "--target", str(target), "--apply", "--drop"]
    )

    assert code == 1
    assert "NICHT ZUGEORDNET: roman (1/0/0 Zeilen)" in capsys.readouterr().out
    connection = sqlite3.connect(films)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    connection.close()
    assert "ratings" in tables, "ohne vollständige Zuordnung bleibt die Quelle liegen"


def test_ohne_sicherung_verweigert_drop_die_arbeit(tmp_path: Path) -> None:
    films = film_database(tmp_path / "filmdatenbank.db", ["Anna"])
    users = accounts(tmp_path / "users.sqlite", [("Anna", None)])

    code = import_tool.main(
        [
            "--films", str(films),
            "--users", str(users),
            "--target", str(tmp_path / "movie-user-data.sqlite"),
            "--apply", "--drop",
        ]
    )

    assert code == 2


def test_map_ordnet_einen_alten_namen_einem_konto_zu(tmp_path: Path) -> None:
    films = film_database(tmp_path / "filmdatenbank.db", ["roman"])
    users = accounts(tmp_path / "users.sqlite", [("admin", None)])
    target = tmp_path / "movie-user-data.sqlite"

    code = import_tool.main(
        [
            "--films", str(films),
            "--users", str(users),
            "--target", str(target),
            "--map", "roman=admin",
            "--apply",
        ]
    )

    assert code == 0
    marks = MediaMarks(target)
    admin = marks.mine("admin")[1]
    assert {field: admin[field] for field in ("rating", "status", "note")} == {
        "rating": 5,
        "status": "gesehen",
        "note": "Tipp",
    }
    marks.close()


def test_drop_entfernt_die_alten_tabellen_nach_vollstaendiger_zuordnung(
    tmp_path: Path,
) -> None:
    films = film_database(tmp_path / "filmdatenbank.db", ["Anna"])
    users = accounts(tmp_path / "users.sqlite", [("Anna", None)])
    (tmp_path / "filmdatenbank.db.pre-import").write_bytes(films.read_bytes())

    code = import_tool.main(
        [
            "--films", str(films),
            "--users", str(users),
            "--target", str(tmp_path / "movie-user-data.sqlite"),
            "--apply", "--drop",
        ]
    )

    assert code == 0
    connection = sqlite3.connect(films)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    connection.close()
    assert {"ratings", "watch_status", "notes", "sessions"}.isdisjoint(tables)
    assert "users" in tables
