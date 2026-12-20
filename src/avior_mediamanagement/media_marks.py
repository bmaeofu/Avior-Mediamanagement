"""One row per account and work: seen, wanted, own rating, watch status, note.

The media library and the film database name the same work differently - a
recording by the Avior name key of its file, a film by its TMDB id - so a row
stores one key and, when it is known, the TMDB id beside it. The alias table
joins the two spellings for an account, so a mark set on a copy that had an
`.nfo` is found again by a copy that has none.

`import_legacy` migrates existing `library-marks.sqlite` (watched/wanted) and
`movie-user-data.sqlite` (rating, status, note) files once into this single
table, leaving one file, one key, and one row per work.
and account.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

# "neu" is a state the collection computes from a film's arrival, not a fact
# an account states - so it stays valid in filters and answers, but it is no
# longer a value the editor accepts or the table keeps.
STATUSES = ("neu", "schauen", "gesehen", "kein_interesse")
SETTABLE_STATUSES = ("schauen", "gesehen", "kein_interesse")

# Optional columns stored alongside the key; rows with all fields empty are deleted.
FIELDS = ("watched", "wanted", "rating", "status", "note")

_KEEP = object()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _date_in(timezone_name: str) -> str:
    """Today's calendar date where the operator lives, as ISO YYYY-MM-DD."""
    return datetime.now(ZoneInfo(timezone_name)).date().isoformat()


def _day_of(value: str, timezone_name: str) -> str | None:
    """The local calendar day of a stored ISO timestamp, for the backfill."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(timezone_name)).date().isoformat()


_RECORDING_STAMP = re.compile(r"\d{14}.*$")


def _unify_key(work_key: str) -> str:
    """The old key of a DVBViewer `.ts` recording, without its date/channel stamp."""
    if work_key.startswith("name:"):
        return "name:" + _RECORDING_STAMP.sub("", work_key[5:])
    return work_key


def work_key_for_tmdb(tmdb_id: int) -> str:
    """The key a film database row uses, so both halves meet on it."""
    return f"tmdb:{int(tmdb_id)}"


class MediaMarks:
    """SQLite store for everything an account says about a work."""

    def __init__(self, path: str | Path, timezone: str = "Europe/Berlin") -> None:
        self.path = Path(path)
        self.timezone = timezone
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS media_marks (
                username TEXT NOT NULL,
                work_key TEXT NOT NULL,
                tmdb_id INTEGER,
                rating INTEGER CHECK (rating BETWEEN 1 AND 5),
                status TEXT CHECK (status IN ('neu', 'schauen', 'gesehen', 'kein_interesse')),
                note TEXT,
                watched INTEGER NOT NULL DEFAULT 0,
                wanted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                status_at TEXT,
                PRIMARY KEY (username, work_key)
            )
            """
        )
        # The mark status date arrived later; an existing database gains the
        # column, and rows marked before it keep NULL ("unknown").
        columns = {
            row[1] for row in self._db.execute("PRAGMA table_info(media_marks)")
        }
        if "status_at" not in columns:
            self._db.execute("ALTER TABLE media_marks ADD COLUMN status_at TEXT")
        self._backfill_status_dates()
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS mark_aliases (
                username TEXT NOT NULL,
                alias_key TEXT NOT NULL,
                work_key TEXT NOT NULL,
                PRIMARY KEY (username, alias_key)
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS media_marks_tmdb ON media_marks(username, tmdb_id)"
        )
        # Stored "neu" rows were the old attempt at a default state. Absence
        # says the same now, so the value is cleared once; a rating or a note
        # on the row survives.
        with self._db:
            self._db.execute("UPDATE media_marks SET status = NULL WHERE status = 'neu'")
            self._db.execute(
                "DELETE FROM media_marks"
                " WHERE rating IS NULL AND status IS NULL AND note IS NULL"
                " AND watched = 0 AND wanted = 0"
            )
        self._db.commit()
        self._unify_recording_keys()

    def _backfill_status_dates(self) -> None:
        """Give pre-existing status rows the day of their last change.

        The column arrived after the statuses, so rows marked earlier carry no
        date. `updated_at` is the only witness; it may also be a later rating
        or note edit, so the date is an approximation, never a second
        timestamp. Rows with a date, and rows without a status, keep theirs.
        """
        rows = self._db.execute(
            "SELECT rowid, updated_at FROM media_marks"
            " WHERE status IS NOT NULL AND status_at IS NULL"
        ).fetchall()
        for rowid, updated_at in rows:
            day = _day_of(str(updated_at), self.timezone)
            if day:
                self._db.execute(
                    "UPDATE media_marks SET status_at = ? WHERE rowid = ?",
                    (day, rowid),
                )

    def _unify_recording_keys(self) -> None:
        """Merge the two spellings a work had before its identity was unified.

        A recording used to be keyed by its whole `.ts` name, including the
        DVBViewer date/time/channel stamp; the encoded copy in the library had
        no stamp. Rows with the same underlying work are merged field by field,
        newest non-null value wins, and every old spelling becomes an alias of
        one row. Nothing is deleted: a note in an older row survives beside a
        newer rating.
        """
        rows = self._db.execute(
            "SELECT username, work_key, tmdb_id, rating, status, note,"
            " watched, wanted, updated_at, status_at FROM media_marks"
        ).fetchall()
        groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
        for row in rows:
            groups.setdefault(
                (str(row["username"]), _unify_key(str(row["work_key"]))), []
            ).append(row)

        changed = False
        for (username, canonical), group in groups.items():
            if len(group) == 1 and group[0]["work_key"] == canonical:
                continue
            ordered = sorted(
                group, key=lambda row: str(row["updated_at"] or ""), reverse=True
            )

            def newest(field: str):
                for row in ordered:
                    if row[field] is not None:
                        return row[field]
                return None

            old_keys = [str(row["work_key"]) for row in group]
            self._db.executemany(
                "DELETE FROM media_marks WHERE username = ? AND work_key = ?",
                [(username, key) for key in old_keys],
            )
            self._db.execute(
                "INSERT INTO media_marks"
                " (username, work_key, tmdb_id, rating, status, note,"
                "  watched, wanted, updated_at, status_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    username,
                    canonical,
                    newest("tmdb_id"),
                    newest("rating"),
                    newest("status"),
                    newest("note"),
                    int(any(row["watched"] for row in group)),
                    int(any(row["wanted"] for row in group)),
                    max(str(row["updated_at"] or "") for row in group),
                    newest("status_at"),
                ),
            )
            for old_key in old_keys:
                if old_key != canonical:
                    self._db.execute(
                        "UPDATE mark_aliases SET work_key = ?"
                        " WHERE username = ? AND work_key = ?",
                        (canonical, username, old_key),
                    )
            for key in dict.fromkeys([*old_keys, canonical]):
                self._db.execute(
                    "INSERT INTO mark_aliases (username, alias_key, work_key)"
                    " VALUES (?, ?, ?)"
                    " ON CONFLICT(username, alias_key) DO UPDATE SET"
                    " work_key = excluded.work_key",
                    (username, key, canonical),
                )
            changed = True
        if changed:
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- keys --------------------------------------------------------------

    def resolve(self, username: str, candidates: Sequence[str]) -> str:
        """The work key a file belongs to: an existing binding wins."""
        with self._lock:
            for candidate in candidates:
                row = self._db.execute(
                    "SELECT work_key FROM mark_aliases WHERE username = ? AND alias_key = ?",
                    (username, candidate),
                ).fetchone()
                if row is not None:
                    return str(row["work_key"])
        return candidates[0] if candidates else ""

    def aliases(self, username: str) -> dict[str, str]:
        """All alias -> work_key bindings for one account in a single query."""
        with self._lock:
            rows = self._db.execute(
                "SELECT alias_key, work_key FROM mark_aliases WHERE username = ?",
                (username,),
            ).fetchall()
        return {str(row["alias_key"]): str(row["work_key"]) for row in rows}

    def resolve_many(
        self, username: str, candidate_lists: Sequence[Sequence[str]]
    ) -> list[str]:
        """Resolve work keys for many recordings in a single SQLite read."""
        if not candidate_lists:
            return []
        bindings = self.aliases(username)
        resolved: list[str] = []
        for candidates in candidate_lists:
            work_key = ""
            for candidate in candidates:
                bound = bindings.get(candidate)
                if bound is not None:
                    work_key = bound
                    break
            if not work_key and candidates:
                work_key = candidates[0]
            resolved.append(work_key)
        return resolved

    def bind(self, username: str, work_key: str, candidates: Sequence[str]) -> None:
        """Remember every key of the file for this work, without stealing one."""
        with self._lock:
            for candidate in candidates:
                self._db.execute(
                    """
                    INSERT INTO mark_aliases (username, alias_key, work_key)
                    VALUES (?, ?, ?)
                    ON CONFLICT(username, alias_key) DO NOTHING
                    """,
                    (username, candidate, work_key),
                )
            self._db.commit()

    # --- reading -----------------------------------------------------------

    def all(self, username: str) -> dict[str, dict[str, bool]]:
        """The two checkboxes of one account, keyed by the work."""
        with self._lock:
            rows = self._db.execute(
                "SELECT work_key, watched, wanted FROM media_marks WHERE username = ?"
                " AND (watched = 1 OR wanted = 1)",
                (username,),
            ).fetchall()
        return {
            str(row["work_key"]): {
                "watched": bool(row["watched"]),
                "wanted": bool(row["wanted"]),
            }
            for row in rows
        }

    def summaries(
        self, username: str, work_keys: Sequence[str]
    ) -> dict[str, dict[str, object]]:
        """Rating and watch status of the listed works, for the rows on screen.

        Only the keys a page shows are read: an account can store statuses for
        thousands of films, and sending all of them would add a megabyte per page.
        """
        wanted = [key for key in dict.fromkeys(work_keys) if key]
        found: dict[str, dict[str, object]] = {}
        with self._lock:
            for start in range(0, len(wanted), 500):
                chunk = wanted[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._db.execute(
                    "SELECT work_key, rating, status, status_at FROM media_marks"
                    " WHERE username = ?"
                    f" AND (rating IS NOT NULL OR status IS NOT NULL)"
                    f" AND work_key IN ({placeholders})",
                    (username, *chunk),
                ).fetchall()
                for row in rows:
                    found[str(row["work_key"])] = {
                        "rating": row["rating"],
                        "status": row["status"],
                        "status_at": row["status_at"] if row["status"] else None,
                    }
        return found

    def watched_keys(self, username: str) -> frozenset[str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT work_key FROM media_marks WHERE username = ? AND watched = 1",
                (username,),
            ).fetchall()
        return frozenset(str(row["work_key"]) for row in rows)

    def wanted_keys(self, username: str) -> frozenset[str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT work_key FROM media_marks WHERE username = ? AND wanted = 1",
                (username,),
            ).fetchall()
        return frozenset(str(row["work_key"]) for row in rows)

    def mine(self, username: str) -> dict[int, dict[str, object]]:
        """Rating, status and note of one account, by TMDB id."""
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id, rating, status, note, status_at FROM media_marks"
                " WHERE username = ? AND tmdb_id IS NOT NULL"
                " AND (rating IS NOT NULL OR status IS NOT NULL OR note IS NOT NULL)",
                (username,),
            ).fetchall()
        return {
            int(row["tmdb_id"]): {
                "rating": row["rating"],
                "status": row["status"],
                "note": row["note"],
                "status_at": row["status_at"] if row["status"] else None,
            }
            for row in rows
        }

    def ratings(self) -> dict[int, dict[str, object]]:
        """The average of every account's rating, by TMDB id."""
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id, ROUND(AVG(rating), 1) AS avg, COUNT(rating) AS count"
                " FROM media_marks WHERE tmdb_id IS NOT NULL AND rating IS NOT NULL"
                " GROUP BY tmdb_id"
            ).fetchall()
        return {
            int(row["tmdb_id"]): {"avg": row["avg"], "count": int(row["count"])}
            for row in rows
        }

    def detail(self, username: str, work_key: str) -> dict[str, object]:
        """Everything one account said about one work, for the editor."""
        with self._lock:
            row = self._db.execute(
                "SELECT watched, wanted, rating, status, note, status_at"
                " FROM media_marks WHERE username = ? AND work_key = ?",
                (username, work_key),
            ).fetchone()
        if row is None:
            return {
                "watched": False,
                "wanted": False,
                "rating": None,
                "status": None,
                "note": None,
                "status_at": None,
            }
        return {
            "watched": bool(row["watched"]),
            "wanted": bool(row["wanted"]),
            "rating": row["rating"],
            "status": row["status"],
            "note": row["note"],
            "status_at": row["status_at"] if row["status"] else None,
        }

    def edit(self, username: str, work_key: str, fields: Mapping[str, object]) -> None:
        """Write the fields a caller names; a value of `None` clears it."""
        unknown = set(fields) - {"rating", "status", "note", "status_at"}
        if unknown:
            raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
        self._update(username, work_key, **fields)

    # --- the id lists the collection filters need --------------------------

    def status_ids(self, username: str, status: str) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id FROM media_marks WHERE username = ? AND status = ?"
                " AND tmdb_id IS NOT NULL ORDER BY tmdb_id",
                (username, status),
            ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def statuses_by_work_key(self, username: str) -> dict[str, str]:
        """Every stated status of one account, keyed by work key, in one read.

        Series episodes are often marked under a ``name:`` work key (no TMDB
        id in the film database), so the series catalog must read statuses
        by work key, not only by TMDB id.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT work_key, status FROM media_marks WHERE username = ?"
                " AND status IS NOT NULL ORDER BY work_key",
                (username,),
            ).fetchall()
        return {str(row["work_key"]): str(row["status"]) for row in rows}

    def ratings_by_work_key(self, username: str) -> dict[str, float]:
        """Every own rating of one account, keyed by work key, in one read."""
        with self._lock:
            rows = self._db.execute(
                "SELECT work_key, rating FROM media_marks WHERE username = ?"
                " AND rating IS NOT NULL ORDER BY work_key",
                (username,),
            ).fetchall()
        return {str(row["work_key"]): float(row["rating"]) for row in rows}

    def statuses_by_tmdb(self, username: str) -> dict[int, str]:
        """Every stated status of one account, keyed by TMDB id, in one read."""
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id, status FROM media_marks WHERE username = ?"
                " AND tmdb_id IS NOT NULL AND status IS NOT NULL ORDER BY tmdb_id",
                (username,),
            ).fetchall()
        return {int(row["tmdb_id"]): str(row["status"]) for row in rows}

    def ids_with_any_status(self, username: str) -> list[int]:
        """TMDB ids the account has classified - everything else may be new."""
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id FROM media_marks WHERE username = ?"
                " AND tmdb_id IS NOT NULL AND status IS NOT NULL",
                (username,),
            ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def ids_with_other_status(self, username: str, status: str) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id FROM media_marks WHERE username = ?"
                " AND tmdb_id IS NOT NULL AND status IS NOT NULL AND status <> ?"
                " ORDER BY tmdb_id",
                (username, status),
            ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def rated_ids(self, username: str, minimum: int) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id FROM media_marks WHERE username = ? AND rating >= ?"
                " AND tmdb_id IS NOT NULL ORDER BY tmdb_id",
                (username, minimum),
            ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    def ids_by_average(self) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT tmdb_id FROM media_marks WHERE tmdb_id IS NOT NULL AND rating IS NOT NULL"
                " GROUP BY tmdb_id ORDER BY AVG(rating) DESC, tmdb_id"
            ).fetchall()
        return [int(row["tmdb_id"]) for row in rows]

    # --- writing -----------------------------------------------------------

    def set(
        self,
        username: str,
        work_key: str,
        candidates: Sequence[str] = (),
        *,
        watched: bool | None = None,
        wanted: bool | None = None,
    ) -> dict[str, bool]:
        """The two checkboxes of the library; `None` keeps the stored value."""
        state = self._update(username, work_key, watched=watched, wanted=wanted)
        if candidates:
            self.bind(username, work_key, candidates)
        return {"watched": state["watched"], "wanted": state["wanted"]}

    def ids_with_rating(
        self, username: str, minimum: float, maximum: float
    ) -> frozenset[int]:
        """TMDB ids whose own rating lies in the range, for the library filter.

        The BEWERTUNG column shows this rating (1-5 stars), not the film
        database's IMDb value; filtering it must use the same number.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT tmdb_id FROM media_marks WHERE username = ?"
                " AND tmdb_id IS NOT NULL AND rating BETWEEN ? AND ?",
                (username, minimum, maximum),
            ).fetchall()
        return frozenset(int(row["tmdb_id"]) for row in rows)

    def set_rating(self, username: str, tmdb_id: int, sterne: int) -> None:
        self._update(username, work_key_for_tmdb(tmdb_id), rating=sterne)

    def set_status(
        self, username: str, tmdb_id: int, status: str | None, status_at: str | None = None
    ) -> None:
        """Set the verdict; an explicit day overrides the automatic stamp."""
        self._update(
            username, work_key_for_tmdb(tmdb_id), status=status, status_at=status_at
        )

    def set_note(self, username: str, tmdb_id: int, text: str) -> None:
        self._update(username, work_key_for_tmdb(tmdb_id), note=text)

    def delete_note(self, username: str, tmdb_id: int) -> None:
        self._update(username, work_key_for_tmdb(tmdb_id), note=None)

    def _update(
        self,
        username: str,
        work_key: str,
        *,
        watched: bool | None = None,
        wanted: bool | None = None,
        rating: object = _KEEP,
        status: object = _KEEP,
        note: object = _KEEP,
        status_at: object = _KEEP,
    ) -> dict[str, object]:
        """Write the fields a caller names; everything else keeps its value."""
        with self._lock:
            row = self._db.execute(
                "SELECT watched, wanted, rating, status, note, status_at FROM media_marks"
                " WHERE username = ? AND work_key = ?",
                (username, work_key),
            ).fetchone()
            current: dict[str, object] = {
                "watched": bool(row["watched"]) if row is not None else False,
                "wanted": bool(row["wanted"]) if row is not None else False,
                "rating": row["rating"] if row is not None else None,
                "status": row["status"] if row is not None else None,
                "note": row["note"] if row is not None else None,
                "status_at": row["status_at"] if row is not None else None,
            }
            if watched is not None:
                current["watched"] = watched
            if wanted is not None:
                current["wanted"] = wanted
            if rating is not _KEEP:
                current["rating"] = rating
            if status is not _KEEP:
                # The date belongs to the decision: choosing a status always
                # stamps the current day, an explicit date (the dialog field)
                # wins, and clearing the status clears the date.
                if status is None:
                    current["status_at"] = None
                elif status_at is not _KEEP and status_at:
                    current["status_at"] = status_at
                else:
                    current["status_at"] = _date_in(self.timezone)
                current["status"] = status
            if note is not _KEEP:
                current["note"] = note

            if not any(current[field] for field in FIELDS):
                self._db.execute(
                    "DELETE FROM media_marks WHERE username = ? AND work_key = ?",
                    (username, work_key),
                )
                self._db.execute(
                    "DELETE FROM mark_aliases WHERE username = ? AND work_key = ?",
                    (username, work_key),
                )
                self._db.commit()
                return current

            tmdb_id = None
            if work_key.startswith("tmdb:"):
                try:
                    tmdb_id = int(work_key.split(":", 1)[1])
                except ValueError:
                    tmdb_id = None
            self._db.execute(
                """
                INSERT INTO media_marks
                    (username, work_key, tmdb_id, rating, status, note,
                     watched, wanted, updated_at, status_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username, work_key) DO UPDATE SET
                    tmdb_id = excluded.tmdb_id,
                    rating = excluded.rating,
                    status = excluded.status,
                    note = excluded.note,
                    watched = excluded.watched,
                    wanted = excluded.wanted,
                    updated_at = excluded.updated_at,
                    status_at = excluded.status_at
                """,
                (
                    username,
                    work_key,
                    tmdb_id,
                    current["rating"],
                    current["status"],
                    current["note"],
                    int(bool(current["watched"])),
                    int(bool(current["wanted"])),
                    _now(),
                    current["status_at"],
                ),
            )
            self._db.commit()
            return current

    # --- the two files this table replaces ---------------------------------

    def import_legacy(self, library_marks: Path, film_marks: Path) -> int:
        """Read the old stores once; returns how many rows came over.

        Does nothing when this table already has a row: the caller may start
        the service again without importing twice.
        """
        with self._lock:
            if self._db.execute("SELECT 1 FROM media_marks LIMIT 1").fetchone() is not None:
                return 0
            imported = 0
            imported += _import_library_marks(self._db, library_marks)
            imported += _import_film_marks(self._db, film_marks)
            # Imported statuses have no date either; their row's updated_at is
            # the old store's witness.
            self._backfill_status_dates()
            self._db.commit()
            return imported


def _read_only(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    connection.row_factory = sqlite3.Row
    return connection


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _import_library_marks(db: sqlite3.Connection, path: Path) -> int:
    """Seen and wanted, keyed by the Avior name or TMDB key, plus their aliases."""
    source = _read_only(path)
    if source is None:
        return 0
    imported = 0
    try:
        if _has_table(source, "marks"):
            for row in source.execute(
                "SELECT username, mark_key, watched, wanted, updated_at FROM marks"
            ).fetchall():
                db.execute(
                    """
                    INSERT INTO media_marks
                        (username, work_key, tmdb_id, watched, wanted, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(username, work_key) DO UPDATE SET
                        watched = max(media_marks.watched, excluded.watched),
                        wanted = max(media_marks.wanted, excluded.wanted),
                        tmdb_id = coalesce(media_marks.tmdb_id, excluded.tmdb_id),
                        updated_at = excluded.updated_at
                    """,
                    (
                        row["username"],
                        row["mark_key"],
                        _tmdb_of(row["mark_key"]),
                        int(row["watched"]),
                        int(row["wanted"]),
                        row["updated_at"] or _now(),
                    ),
                )
                imported += 1
        if _has_table(source, "mark_aliases"):
            db.executemany(
                """
                INSERT INTO mark_aliases (username, alias_key, work_key)
                VALUES (?, ?, ?)
                ON CONFLICT(username, alias_key) DO NOTHING
                """,
                [
                    (row["username"], row["alias_key"], row["work_key"])
                    for row in source.execute(
                        "SELECT username, alias_key, work_key FROM mark_aliases"
                    ).fetchall()
                ],
            )
    finally:
        source.close()
    return imported


def _import_film_marks(db: sqlite3.Connection, path: Path) -> int:
    """Rating, watch status and note, keyed by the TMDB id of the film."""
    source = _read_only(path)
    if source is None:
        return 0
    imported = 0
    try:
        if not _has_table(source, "movie_user_data"):
            return 0
        for row in source.execute(
            "SELECT username, tmdb_id, rating, status, note FROM movie_user_data"
        ).fetchall():
            key = work_key_for_tmdb(row["tmdb_id"])
            db.execute(
                """
                INSERT INTO media_marks
                    (username, work_key, tmdb_id, rating, status, note, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username, work_key) DO UPDATE SET
                    rating = coalesce(excluded.rating, media_marks.rating),
                    status = coalesce(excluded.status, media_marks.status),
                    note = coalesce(excluded.note, media_marks.note),
                    updated_at = excluded.updated_at
                """,
                (
                    row["username"],
                    key,
                    int(row["tmdb_id"]),
                    row["rating"],
                    row["status"],
                    row["note"],
                    _now(),
                ),
            )
            imported += 1
    finally:
        source.close()
    return imported


def _tmdb_of(mark_key: str) -> int | None:
    if not mark_key.startswith("tmdb:"):
        return None
    try:
        return int(mark_key.split(":", 1)[1])
    except ValueError:
        return None
