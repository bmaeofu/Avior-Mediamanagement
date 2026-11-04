from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from .domain import TimerRecord
from .library import normalize_title


@dataclass(frozen=True)
class ManagedTimer:
    event_key: str
    movie_key: str
    timer_signature: str
    timer_guid: str | None
    timer_id: str | None
    event_aliases: tuple[str, ...]
    status: str


@dataclass(frozen=True)
class TimerOperation:
    operation_id: str
    event_key: str
    movie_key: str
    action: str
    payload_json: str
    status: str = "pending"


@dataclass(frozen=True)
class TimerOperationHistory:
    operation_id: str
    event_key: str
    movie_key: str
    action: str
    status: str
    error: str | None
    updated_at: str


class TimerRegistry:
    """Durable ownership and write-ahead journal for DVBMS timer mutations."""

    # Rows kept in the operations journal. The GUI reads at most 200.
    OPERATION_RETENTION = 2000
    # Payload rows written before this version carry the complete timer list of
    # the cycle as preexisting_timer_refs. They are rewritten once, below.
    PAYLOAD_VERSION = 1

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS managed_timers (
                    event_key TEXT PRIMARY KEY,
                    movie_key TEXT NOT NULL,
                    timer_signature TEXT NOT NULL,
                    timer_guid TEXT,
                    timer_id TEXT,
                    event_aliases TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS movie_includes (
                    include_key TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS series_exclusions (
                    exclusion_key TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS timer_payloads (
                    event_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS timer_operations (
                    operation_id TEXT PRIMARY KEY,
                    event_key TEXT NOT NULL,
                    movie_key TEXT NOT NULL,
                    action TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )
            connection.executescript(
                """
                -- The journal is read newest-first; both lists order by these.
                CREATE INDEX IF NOT EXISTS timer_operations_by_updated
                    ON timer_operations(updated_at DESC);
                CREATE INDEX IF NOT EXISTS movie_includes_by_label ON movie_includes(label);
                CREATE INDEX IF NOT EXISTS series_exclusions_by_label
                    ON series_exclusions(label);
                """
            )
            # The journal is history only: the GUI shows the newest 50 entries.
            # Without a bound the table grows by one row per managed timer per
            # cycle and reached 20,000 rows (100 MB) within a day.
            connection.execute(
                "DELETE FROM timer_operations WHERE status != 'pending' AND operation_id NOT IN ("
                "SELECT operation_id FROM timer_operations ORDER BY updated_at DESC, rowid DESC LIMIT ?"
                ")",
                (self.OPERATION_RETENTION,),
            )
            # The newest payload per timer used to live only in the journal, so
            # the retention above deleted the reason of every timer older than
            # the last 2000 operations: the overview reported more unexplained
            # timers after every cycle. Carry them in their own table, and fill
            # it once from the journal that is still there.
            rewritten = self._shrink_payloads(connection)
            connection.execute(
                "INSERT OR IGNORE INTO timer_payloads(event_key, payload_json, updated_at) "
                "SELECT event_key, payload_json, updated_at FROM timer_operations "
                "WHERE status = 'committed' AND action IN ('add', 'edit') "
                "AND rowid IN ("
                "SELECT MAX(rowid) FROM timer_operations "
                "WHERE status = 'committed' AND action IN ('add', 'edit') "
                "GROUP BY event_key"
                ")"
            )
        if rewritten and self.path != ":memory:":
            # VACUUM runs outside a transaction; the deleted blobs otherwise
            # stay in the file as free pages.
            vacuum = sqlite3.connect(self.path, timeout=30)
            vacuum.isolation_level = None
            vacuum.execute("VACUUM")
            vacuum.close()

    def _shrink_payloads(self, connection: sqlite3.Connection) -> int:
        """Drop the stored baseline from payloads written by older versions.

        Every add stored the whole timer list (about 260 KB) as
        preexisting_timer_refs, so the registry reached 507 MB and reading the
        payloads for the overview parsed hundreds of megabytes per request.
        """
        if connection.execute("PRAGMA user_version").fetchone()[0] >= self.PAYLOAD_VERSION:
            return 0
        rewritten = 0
        for table in ("timer_operations", "timer_payloads"):
            rows = connection.execute(
                f"SELECT rowid AS rid, payload_json FROM {table} "
                "WHERE payload_json LIKE '%preexisting_timer_refs%'"
            ).fetchall()
            updates = []
            for row in rows:
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if payload.pop("preexisting_timer_refs", None) is None:
                    continue
                updates.append((json.dumps(payload), row["rid"]))
            if updates:
                connection.executemany(
                    f"UPDATE {table} SET payload_json = ? WHERE rowid = ?", updates
                )
                rewritten += len(updates)
        connection.execute(f"PRAGMA user_version = {self.PAYLOAD_VERSION}")
        return rewritten

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def load_managed_timers(self) -> list[ManagedTimer]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_key, movie_key, timer_signature, timer_guid, timer_id, event_aliases, status "
                "FROM managed_timers ORDER BY event_key"
            ).fetchall()
        return [
            ManagedTimer(
                event_key=row["event_key"],
                movie_key=row["movie_key"],
                timer_signature=row["timer_signature"],
                timer_guid=row["timer_guid"],
                timer_id=row["timer_id"],
                event_aliases=tuple(json.loads(row["event_aliases"])),
                status=row["status"],
            )
            for row in rows
        ]

    def managed_timer_ids_for(self, timers: Sequence[TimerRecord]) -> set[str]:
        """Map persisted app ownership to the live DVBMS IDs for this process.

        The comparison used to compute timer_signature(timer) inside the owner
        loop, so a 3103-timer list against 351 owners meant 1.09 million
        signature builds -- each formatting a title and two datetimes. The live
        install spent most of the "reading timer list" phase on that. Both sides
        are now prepared once and compared through sets.
        """
        owners = self.load_managed_timers()
        if not owners:
            return set()
        owner_guids = {owner.timer_guid for owner in owners if owner.timer_guid}
        owner_ids = {owner.timer_id for owner in owners if owner.timer_id}
        owner_signatures = {owner.timer_signature for owner in owners if owner.timer_signature}
        # An event identity this service itself retired: an edit moves the row to
        # the new EPG identity and keeps the old one as an alias, but DVBMS can
        # leave the timer under the old identity. Without this the leftovers of
        # our own edits were counted and shown as foreign timers.
        owner_aliases = {
            alias for owner in owners for alias in owner.event_aliases if alias
        }
        # The row's own key: DVBMS reissues the timer id, and a third copy of the
        # same airing can exist under the same event identity.
        owner_keys = {owner.event_key for owner in owners if owner.event_key}
        return {
            timer.timer_id
            for timer in timers
            if (timer.guid and timer.guid in owner_guids)
            or (timer.timer_id and timer.timer_id in owner_ids)
            or timer_signature(timer) in owner_signatures
            or _slot_key(timer) in owner_aliases
            or _slot_key(timer) in owner_keys
        }

    def reclaim_ownership(self, timers: Sequence[TimerRecord]) -> list[tuple[str, str, str]]:
        """Re-point rows whose stored timer is gone onto the live timer it names.

        DVBMS reassigns event ids and PDC values when its EPG updates. An edit
        that follows the new identity can leave the stored timer id behind: the
        timer keeps running, the row keeps an id that no longer exists, the
        overview calls the timer foreign and the next cycle schedules a second
        one for the same broadcast.

        A row is reclaimed only when exactly one live timer answers to its event
        key, one of its aliases or its signature, and no other row holds that
        timer. Anything ambiguous stays as it is - a wrong adoption would let the
        planner edit a timer it does not own.

        The second pass adopts a timer no row claims at all when the registry
        still holds a payload for its event key: that payload is the record of
        the add or edit this service sent, so the timer is ours even though its
        row is gone. Without that pass the planner treats the broadcast as
        unplanned and schedules a second timer for it.
        """
        if not timers:
            return []
        live = {timer.timer_id: timer for timer in timers if timer.timer_id}
        claimed: set[str] = set()
        reclaimed: list[tuple[str, str, str]] = []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_key, timer_id, event_aliases, timer_signature FROM managed_timers"
            ).fetchall()
            claimed = {row["timer_id"] for row in rows if row["timer_id"]}
            for row in rows:
                if row["timer_id"] and row["timer_id"] in live:
                    continue
                wanted = {row["event_key"]}
                try:
                    wanted.update(json.loads(row["event_aliases"] or "[]"))
                except (TypeError, ValueError):
                    pass
                candidates = [
                    timer
                    for timer in timers
                    if timer.timer_id
                    and timer.timer_id not in claimed
                    and (
                        _slot_key(timer) in wanted
                        or (
                            row["timer_signature"]
                            and timer_signature(timer) == row["timer_signature"]
                        )
                    )
                ]
                if len(candidates) != 1:
                    continue
                timer = candidates[0]
                connection.execute(
                    "UPDATE managed_timers SET timer_id = ?, timer_guid = ?, "
                    "timer_signature = ?, updated_at = ? WHERE event_key = ?",
                    (
                        timer.timer_id,
                        timer.guid,
                        timer_signature(timer),
                        datetime.now(timezone.utc).isoformat(),
                        row["event_key"],
                    ),
                )
                claimed.add(timer.timer_id)
                reclaimed.append((row["event_key"], row["timer_id"] or "", timer.timer_id))

            # Second pass: a timer with no row at all, but with a payload we wrote.
            unclaimed = [timer for timer in timers if timer.timer_id and timer.timer_id not in claimed]
            if unclaimed:
                payloads = {
                    row["event_key"]: row["payload_json"]
                    for row in connection.execute(
                        "SELECT event_key, payload_json FROM timer_payloads"
                    )
                }
                now = datetime.now(timezone.utc).isoformat()
                for timer in unclaimed:
                    key = _slot_key(timer)
                    raw = payloads.get(key)
                    if raw is None:
                        continue
                    try:
                        payload = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    movie_key = str(payload.get("movie_key") or "")
                    if not movie_key:
                        continue
                    aliases = list(payload.get("event_aliases") or ())
                    replaced = payload.get("replace_event_key")
                    if replaced:
                        aliases.append(str(replaced))
                    aliases = tuple(dict.fromkeys(alias for alias in aliases if alias and alias != key))
                    connection.execute(
                        "INSERT INTO managed_timers("
                        "event_key, movie_key, timer_signature, timer_guid, timer_id, "
                        "event_aliases, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?) "
                        "ON CONFLICT(event_key) DO UPDATE SET timer_id = excluded.timer_id, "
                        "timer_guid = excluded.timer_guid, timer_signature = excluded.timer_signature, "
                        "movie_key = excluded.movie_key, updated_at = excluded.updated_at",
                        (
                            key,
                            movie_key,
                            timer_signature(timer),
                            timer.guid,
                            timer.timer_id,
                            json.dumps(aliases),
                            now,
                        ),
                    )
                    claimed.add(timer.timer_id)
                    reclaimed.append((key, "", timer.timer_id))
        return reclaimed

    def prune_duplicate_owners(self, timers: Sequence[TimerRecord]) -> int:
        """Drop rows that describe a timer another row already owns.

        An earlier confirmation could match a neighbouring airing and register a
        timer under a second event key, so one DVBMS timer ended up claimed by
        several rows. Only the row whose signature matches the live timer can be
        right; the others keep the timer unreachable and the plan unstable.
        """
        live = {timer.timer_id: timer_signature(timer) for timer in timers}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_key, timer_id, timer_signature, updated_at FROM managed_timers"
            ).fetchall()
            groups: dict[str, list] = {}
            for row in rows:
                if row["timer_id"]:
                    groups.setdefault(row["timer_id"], []).append(row)
            doomed: list[str] = []
            for timer_id, entries in groups.items():
                if len(entries) < 2:
                    continue
                signature = live.get(timer_id)
                keep = next(
                    (entry for entry in entries if entry["timer_signature"] == signature),
                    max(entries, key=lambda entry: entry["updated_at"] or ""),
                )
                doomed.extend(
                    entry["event_key"] for entry in entries if entry["event_key"] != keep["event_key"]
                )
            for event_key in doomed:
                connection.execute("DELETE FROM managed_timers WHERE event_key = ?", (event_key,))
                connection.execute("DELETE FROM timer_payloads WHERE event_key = ?", (event_key,))
        return len(doomed)

    def load_operation_payloads(self) -> dict[str, dict[str, object]]:
        """Newest committed add/edit payload per event key.

        The payload carries the EPG fields and the reason the timer was
        programmed, which is what the timer overview shows for timers that the
        current cycle did not touch.
        """
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_key, payload_json FROM timer_payloads"
            ).fetchall()
        payloads: dict[str, dict[str, object]] = {}
        for row in rows:
            key = row["event_key"]
            if key in payloads:
                continue
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict):
                payloads[key] = payload
        return payloads

    def add_series_exclusion(self, exclusion_key: str, label: str) -> None:
        """Remember that a series must never be recorded, whatever a rule says."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO series_exclusions(exclusion_key, label, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(exclusion_key) DO UPDATE SET label = excluded.label",
                (exclusion_key, label, datetime.now(timezone.utc).isoformat()),
            )

    def remove_series_exclusion(self, exclusion_key: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM series_exclusions WHERE exclusion_key = ?", (exclusion_key,)
            )
            return cursor.rowcount > 0

    def load_series_exclusions(self) -> list[tuple[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT exclusion_key, label FROM series_exclusions ORDER BY label"
            ).fetchall()
        return [(row["exclusion_key"], row["label"]) for row in rows]

    def series_exclusion_keys(self) -> set[str]:
        return {key for key, _label in self.load_series_exclusions()}

    def add_movie_include(self, include_key: str, label: str) -> None:
        """Remember a broadcast the operator wants recorded regardless of rules."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO movie_includes(include_key, label, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(include_key) DO UPDATE SET label = excluded.label",
                (include_key, label, datetime.now(timezone.utc).isoformat()),
            )

    def remove_movie_include(self, include_key: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM movie_includes WHERE include_key = ?", (include_key,)
            )
            return cursor.rowcount > 0

    def load_movie_includes(self) -> list[tuple[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT include_key, label FROM movie_includes ORDER BY label"
            ).fetchall()
        return [(row["include_key"], row["label"]) for row in rows]

    def load_movie_includes_detailed(self) -> list[tuple[str, str, str]]:
        """Key, label and creation time, for the include list view."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT include_key, label, created_at FROM movie_includes ORDER BY label"
            ).fetchall()
        return [(row["include_key"], row["label"], row["created_at"]) for row in rows]

    def movie_include_keys(self) -> set[str]:
        return {key for key, _label in self.load_movie_includes()}

    def load_pending_operations(self) -> list[TimerOperation]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT operation_id, event_key, movie_key, action, payload_json, status "
                "FROM timer_operations WHERE status = 'pending' ORDER BY updated_at"
            ).fetchall()
        return [TimerOperation(**dict(row)) for row in rows]


    def load_recent_operations(self, limit: int = 50) -> list[TimerOperationHistory]:
        bounded_limit = max(1, min(limit, 200))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT operation_id, event_key, movie_key, action, status, error, updated_at "
                "FROM timer_operations ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (bounded_limit,),
            ).fetchall()
        return [TimerOperationHistory(**dict(row)) for row in rows]
    def record_pending(self, operation: TimerOperation) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO timer_operations(operation_id, event_key, movie_key, action, payload_json, status, error, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?) "
                "ON CONFLICT(operation_id) DO UPDATE SET status='pending', error=NULL, updated_at=excluded.updated_at",
                (
                    operation.operation_id,
                    operation.event_key,
                    operation.movie_key,
                    operation.action,
                    operation.payload_json,
                    now,
                ),
            )

    def commit_operation(self, operation_id: str, timer: TimerRecord | None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            operation = connection.execute(
                "SELECT event_key, movie_key, action, payload_json FROM timer_operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise KeyError(f"unknown timer operation: {operation_id}")
            if operation["action"] == "delete":
                connection.execute(
                    "DELETE FROM managed_timers WHERE event_key = ?",
                    (operation["event_key"],),
                )
                connection.execute(
                    "DELETE FROM timer_payloads WHERE event_key = ?",
                    (operation["event_key"],),
                )
            else:
                if timer is None:
                    raise ValueError("add/edit operation cannot commit without a verified timer")
                payload = json.loads(operation["payload_json"])
                aliases = list(payload.get("event_aliases", ()))
                replaced_key = payload.get("replace_event_key")
                if replaced_key and replaced_key != operation["event_key"]:
                    connection.execute("DELETE FROM managed_timers WHERE event_key = ?", (replaced_key,))
                    aliases.append(replaced_key)
                aliases = tuple(dict.fromkeys(aliases))
                signature = timer_signature(timer)
                connection.execute(
                    "INSERT INTO timer_payloads(event_key, payload_json, updated_at) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(event_key) DO UPDATE SET "
                    "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                    (operation["event_key"], operation["payload_json"], now),
                )
                connection.execute(
                    "INSERT INTO managed_timers(event_key, movie_key, timer_signature, timer_guid, timer_id, event_aliases, status, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'active', ?) "
                    "ON CONFLICT(event_key) DO UPDATE SET movie_key=excluded.movie_key, "
                    "timer_signature=excluded.timer_signature, timer_guid=excluded.timer_guid, "
                    "timer_id=excluded.timer_id, event_aliases=excluded.event_aliases, "
                    "status='active', updated_at=excluded.updated_at",
                    (
                        operation["event_key"],
                        operation["movie_key"],
                        signature,
                        timer.guid,
                        timer.timer_id,
                        json.dumps(aliases, ensure_ascii=False),
                        now,
                    ),
                )
            connection.execute(
                "UPDATE timer_operations SET status='committed', error=NULL, updated_at=? WHERE operation_id=?",
                (now, operation_id),
            )

    def fail_operation(self, operation_id: str, error: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE timer_operations SET status='failed', error=?, updated_at=? WHERE operation_id=?",
                (error, datetime.now(timezone.utc).isoformat(), operation_id),
            )

    def mark_obsolete(self, event_key: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE managed_timers SET status='obsolete', updated_at=? WHERE event_key=?",
                (datetime.now(timezone.utc).isoformat(), event_key),
            )


def _slot_key(timer: TimerRecord) -> str:
    """The event identity the registry uses as a key."""
    return f"{timer.channel_id}|{timer.event_id or ''}|{timer.pdc or ''}"


def timer_signature(timer: TimerRecord) -> str:
    return "|".join(
        (
            timer.channel_id,
            normalize_title(timer.title),
            timer.start.isoformat(),
            timer.stop.isoformat(),
        )
    )
