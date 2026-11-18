"""Move the film database's per-user marks into this service's central store.

The film database keeps the films, the collection and the personal lists; the
watch status, the ratings and the notes belong to a person and are now kept by
this service, one row per account and TMDB id. This script reads the three old
tables, maps each old user name to an account of this service (by account name or
by the local part of the provider's e-mail address) and writes the result into
`media-marks.sqlite` - the one store the service keeps for everything an
account marked.

The old tables are only dropped after the import succeeded, and only when a
`.pre-import` copy of the film database sits next to it - the copy is the way
back. A name that matches no account is reported and never silently deleted.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from avior_mediamanagement.media_marks import MediaMarks, work_key_for_tmdb  # noqa: E402

COLUMN_KEYS = {"rating": "ratings", "status": "status", "note": "notes"}


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--films", required=True, help="path to filmdatenbank.db")
    parser.add_argument("--users", required=True, help="path to this service's users.sqlite")
    parser.add_argument("--target", required=True, help="path to media-marks.sqlite")
    parser.add_argument(
        "--map",
        action="append",
        default=[],
        metavar="ALT=KONTO",
        help="assign one old user name to an account (repeatable)",
    )
    parser.add_argument("--apply", action="store_true", help="write instead of only reporting")
    parser.add_argument(
        "--drop",
        action="store_true",
        help="drop ratings, watch_status, notes and sessions after a complete import",
    )
    return parser.parse_args(argv)


def _accounts(path: Path) -> dict[str, str]:
    """Lower-case key (name and e-mail local part) to account name."""
    accounts: dict[str, str] = {}
    connection = sqlite3.connect(path)
    try:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(users)").fetchall()
        }
        select = "SELECT username" + (", email" if "email" in columns else "") + " FROM users"
        for row in connection.execute(select).fetchall():
            name = str(row[0])
            accounts.setdefault(name.casefold(), name)
            if len(row) > 1 and row[1]:
                local = str(row[1]).split("@", 1)[0].strip()
                if local:
                    accounts.setdefault(local.casefold(), name)
    finally:
        connection.close()
    return accounts


def _old_users(connection: sqlite3.Connection) -> dict[int, str]:
    return {
        int(row[0]): str(row[1])
        for row in connection.execute("SELECT id, name FROM users").fetchall()
    }


def _rows(connection: sqlite3.Connection) -> list[tuple[int, int, str, object]]:
    """(user id, tmdb id, column, value) for every mark in the film database."""
    found: list[tuple[int, int, str, object]] = []
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    if "ratings" in tables:
        for user_id, tmdb_id, sterne in connection.execute(
            "SELECT user_id, tmdb_id, sterne FROM ratings"
        ):
            found.append((int(user_id), int(tmdb_id), "rating", int(sterne)))
    if "watch_status" in tables:
        for user_id, tmdb_id, status in connection.execute(
            "SELECT user_id, tmdb_id, status FROM watch_status"
        ):
            found.append((int(user_id), int(tmdb_id), "status", str(status)))
    if "notes" in tables:
        for user_id, tmdb_id, text in connection.execute(
            "SELECT user_id, tmdb_id, text FROM notes"
        ):
            found.append((int(user_id), int(tmdb_id), "note", str(text)))
    return found


def _merge(
    rows: list[tuple[str, int, str, object]]
) -> dict[tuple[str, int], dict[str, object]]:
    merged: dict[tuple[str, int], dict[str, object]] = defaultdict(
        lambda: {"rating": None, "status": None, "note": None}
    )
    for account, tmdb_id, column, value in rows:
        merged[(account, tmdb_id)][column] = value
    return dict(merged)


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    films = Path(args.films)
    users = Path(args.users)
    target = Path(args.target)
    for path in (films, users):
        if not path.is_file():
            print(f"FEHLT: {path}", file=sys.stderr)
            return 3
    if args.drop and not films.with_name(films.name + ".pre-import").is_file():
        print(
            f"--drop braucht die Sicherung {films.name}.pre-import im selben Ordner",
            file=sys.stderr,
        )
        return 2

    accounts = _accounts(users)
    overrides = {}
    for entry in args.map:
        old, separator, new = entry.partition("=")
        if not separator or not old.strip() or not new.strip():
            print(f"--map erwartet ALT=KONTO, bekommen: {entry}", file=sys.stderr)
            return 3
        account = accounts.get(new.strip().casefold())
        if account is None:
            print(f"FEHLT: kein Konto {new.strip()!r}", file=sys.stderr)
            return 3
        overrides[old.strip().casefold()] = account

    connection = sqlite3.connect(films)
    try:
        old_users = _old_users(connection)
        rows = _rows(connection)
    finally:
        connection.close()

    per_user: dict[str, dict[str, int]] = defaultdict(
        lambda: {"ratings": 0, "status": 0, "notes": 0}
    )
    assigned: list[tuple[str, int, str, object]] = []
    unmatched: dict[str, dict[str, int]] = {}
    for user_id, tmdb_id, column, value in rows:
        name = old_users.get(user_id, f"#{user_id}")
        account = overrides.get(name.casefold()) or accounts.get(name.casefold())
        if account is None:
            counts = unmatched.setdefault(name, {"ratings": 0, "status": 0, "notes": 0})
            counts[COLUMN_KEYS[column]] += 1
            continue
        assigned.append((account, tmdb_id, column, value))
        per_user[account][COLUMN_KEYS[column]] += 1

    merged = _merge(assigned)
    print(f"Filmdatenbank: {films}")
    print(f"Ziel:          {target}")
    for account in sorted(per_user):
        counts = per_user[account]
        print(
            f"  {account}: {counts['ratings']} Bewertungen, {counts['status']} Status,"
            f" {counts['notes']} Notizen"
        )
    for name in sorted(unmatched):
        counts = unmatched[name]
        print(
            f"NICHT ZUGEORDNET: {name} ({counts['ratings']}/{counts['status']}/{counts['notes']} Zeilen)"
        )
    print(f"{len(merged)} Zeilen in {len(per_user)} Konten")

    if not args.apply:
        print("Trockenlauf: nichts geschrieben (--apply fehlt)")
        return 1 if (unmatched and args.drop) else 0

    if merged:
        target.parent.mkdir(parents=True, exist_ok=True)
        # The store owns the schema; this script only fills it. The work key is
        # the same one the film database writes, so both halves meet on it.
        store = MediaMarks(target)
        store.close()
        writer = sqlite3.connect(target)
        try:
            writer.executemany(
                "INSERT INTO media_marks"
                " (username, work_key, tmdb_id, rating, status, note, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, datetime('now'))"
                " ON CONFLICT(username, work_key) DO UPDATE SET"
                " rating = coalesce(excluded.rating, media_marks.rating),"
                " status = coalesce(excluded.status, media_marks.status),"
                " note = coalesce(excluded.note, media_marks.note),"
                " updated_at = excluded.updated_at",
                [
                    (
                        account,
                        work_key_for_tmdb(tmdb_id),
                        tmdb_id,
                        values["rating"],
                        values["status"],
                        values["note"],
                    )
                    for (account, tmdb_id), values in merged.items()
                ],
            )
            writer.commit()
        finally:
            writer.close()
    print(f"Geschrieben: {len(merged)} Zeilen")

    if not args.drop:
        return 0
    if unmatched:
        print(
            "Keine Tabellen gelöscht: nicht zugeordnete Konten würden ihre Daten verlieren",
            file=sys.stderr,
        )
        return 1
    connection = sqlite3.connect(films)
    try:
        for table in ("ratings", "watch_status", "notes", "sessions"):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.commit()
    finally:
        connection.close()
    print("Alte Tabellen entfernt: ratings, watch_status, notes, sessions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
