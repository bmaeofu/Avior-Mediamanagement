from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

from .domain import EpgEvent, TimerRecord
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
                CREATE TABLE IF NOT EXISTS confirmed_timer_adds (
                    timer_guid TEXT PRIMARY KEY,
                    timer_id TEXT NOT NULL,
                    operation_id TEXT UNIQUE NOT NULL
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
            # cycle and grows to 20,000 rows (100 MB) within a day.
            connection.execute(
                "DELETE FROM timer_operations WHERE status != 'pending' AND operation_id NOT IN ("
                "SELECT operation_id FROM timer_operations ORDER BY updated_at DESC, rowid DESC LIMIT ?"
                ")",
                (self.OPERATION_RETENTION,),
            )
            # Store the newest payload per timer in its own table so journal
            # retention (2000 operations) does not erase timer reasons from the
            # overview, backfilling once from any existing journal rows.
            rewritten = self._migrate_payloads(connection)
        if rewritten and self.path != ":memory:":
            # VACUUM runs outside a transaction; the deleted blobs otherwise
            # stay in the file as free pages.
            vacuum = sqlite3.connect(self.path, timeout=30)
            vacuum.isolation_level = None
            vacuum.execute("VACUUM")
            vacuum.close()

    def _migrate_payloads(self, connection: sqlite3.Connection) -> int:
        """Drop the stored baseline from payloads written by older versions.

        Every add stored the whole timer list (about 260 KB) as
        preexisting_timer_refs, growing the registry to 507 MB so reading the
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
        # Backfill only during migration. Replaying the journal on every open
        # resurrects payloads intentionally retired by deletion or repair.
        connection.execute(
            "INSERT OR IGNORE INTO timer_payloads(event_key, payload_json, updated_at) "
            "SELECT event_key, payload_json, updated_at FROM timer_operations "
            "WHERE rowid IN ("
            "SELECT MAX(rowid) FROM timer_operations "
            "WHERE status = 'committed' AND action IN ('add', 'edit') "
            "GROUP BY event_key"
            ")"
        )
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

        Precompute timer_signature(timer) once per timer outside the owner loop
        to avoid rebuilding ~1.09 million signatures across a 3103-timer list
        and 351 owners (each formatting a title and two datetimes). Both sides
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

    def reclaim_ownership(
        self, timers: Sequence[TimerRecord], conflicts: list[str] | None = None
    ) -> list[tuple[str, str, str]]:
        """Re-point rows whose stored timer is gone onto the live timer it names.

        DVBMS reassigns event ids and PDC values when its EPG updates. An edit
        that follows the new identity can leave the stored timer id behind: the
        timer keeps running, the row keeps an id that no longer exists, the
        overview calls the timer foreign and the next cycle schedules a second
        one for the same broadcast.

        A row is reclaimed only when exactly one live timer answers to its event
        key, one of its aliases or its signature, and no other row claims that
        timer, and no live row still owns that timer's identity. Anything
        ambiguous stays as it is: a wrong adoption would let the planner edit a
        foreign timer. Cases left untouched are appended to `conflicts` when the
        caller passes a list, so it can report them instead of guessing.

        The second pass adopts a timer no row claims at all when the registry
        still has a payload for its event key: that payload is the record of
        the add or edit this service sent, so the timer is ours even though its
        row is gone. Without that pass the planner treats the broadcast as
        unplanned and schedules a second timer for it.
        """
        if not timers:
            return []
        live = {timer.timer_id: timer for timer in timers if timer.timer_id}
        reclaimed: list[tuple[str, str, str]] = []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_key, timer_id, timer_guid, event_aliases, timer_signature FROM managed_timers"
            ).fetchall()
            claimed = {row["timer_id"] for row in rows if row["timer_id"]}
            by_guid: dict[str, list[TimerRecord]] = {}
            for timer in timers:
                if timer.guid and timer.timer_id:
                    by_guid.setdefault(timer.guid, []).append(timer)
            reserved_guids = {row["timer_guid"] for row in rows if row["timer_guid"]}
            # Identities a row with a still-live timer owns, current or
            # historical: another live timer under such an identity is a
            # duplicate airing of a broadcast this service already tracks, not
            # an orphan free for adoption.
            live_keys: set[str] = set()
            for row in rows:
                if row["timer_id"] and row["timer_id"] in live:
                    live_keys.add(row["event_key"])
                    try:
                        live_keys.update(
                            alias for alias in json.loads(row["event_aliases"] or "[]") if alias
                        )
                    except (TypeError, ValueError):
                        pass
            signatures = {
                timer.timer_id: timer_signature(timer) for timer in timers if timer.timer_id
            }
            slots = {timer.timer_id: _slot_key(timer) for timer in timers if timer.timer_id}

            # Match every orphaned row before adopting anything, so a timer that
            # two rows could claim surfaces as a conflict instead of being
            # decided by row order.
            orphan_rows = []
            candidates_by_row: dict[str, list[TimerRecord]] = {}
            for row in rows:
                if row["timer_id"] and row["timer_id"] in live:
                    continue
                wanted = {row["event_key"]}
                try:
                    wanted.update(
                        alias for alias in json.loads(row["event_aliases"] or "[]") if alias
                    )
                except (TypeError, ValueError):
                    pass
                orphan_rows.append(row)
                guid_hits = by_guid.get(row["timer_guid"], ())
                if guid_hits:
                    candidates_by_row[row["event_key"]] = [
                        timer for timer in guid_hits if timer.timer_id not in claimed
                    ] if len(guid_hits) == 1 else []
                    continue
                candidates_by_row[row["event_key"]] = [
                    timer
                    for timer in timers
                    if timer.timer_id
                    and timer.guid not in reserved_guids
                    and timer.timer_id not in claimed
                    and slots[timer.timer_id] not in live_keys
                    and (
                        slots[timer.timer_id] in wanted
                        or (
                            row["timer_signature"]
                            and signatures[timer.timer_id] == row["timer_signature"]
                        )
                    )
                ]
            rows_per_timer: dict[str, list[str]] = {}
            for event_key, candidates in candidates_by_row.items():
                for timer in candidates:
                    rows_per_timer.setdefault(timer.timer_id, []).append(event_key)
            contested = {
                timer_id
                for timer_id, event_keys in rows_per_timer.items()
                if len(event_keys) > 1
            }
            if conflicts is not None:
                for timer_id, event_keys in sorted(rows_per_timer.items()):
                    if len(event_keys) > 1:
                        conflicts.append(
                            f"timer {timer_id} matches several registry rows: "
                            + ", ".join(sorted(event_keys))
                        )
            for row in orphan_rows:
                adoptable = candidates_by_row[row["event_key"]]
                if len(adoptable) > 1:
                    if conflicts is not None:
                        conflicts.append(
                            f"{row['event_key']}: {len(adoptable)} unclaimed live timers match"
                        )
                    continue
                if not adoptable or adoptable[0].timer_id in contested:
                    continue
                timer = adoptable[0]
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
                # The row now owns this timer under its own identity too.
                live_keys.add(row["event_key"])
                reclaimed.append((row["event_key"], row["timer_id"] or "", timer.timer_id))

            # Second pass: a timer with no row at all, but with a payload we
            # wrote. Only a key no live row still owns is actually orphaned, and
            # only when exactly one unclaimed timer answers to the payload: two
            # timers under the same identity are a duplicate airing, and
            # re-pointing a live row at one of them would trade a working
            # assignment for a guess.
            unclaimed = [
                timer for timer in timers if timer.timer_id and timer.timer_id not in claimed
                and timer.guid not in reserved_guids
            ]
            if unclaimed:
                payloads = {
                    row["event_key"]: row["payload_json"]
                    for row in connection.execute(
                        "SELECT event_key, payload_json FROM timer_payloads"
                    )
                }
                timers_by_key: dict[str, list[TimerRecord]] = {}
                for timer in unclaimed:
                    timers_by_key.setdefault(slots[timer.timer_id], []).append(timer)
                now = datetime.now(timezone.utc).isoformat()
                for key, matching in timers_by_key.items():
                    raw = payloads.get(key)
                    if raw is None:
                        continue
                    if key in live_keys:
                        if conflicts is not None:
                            conflicts.append(
                                f"{key}: duplicate live timer beside the assigned one"
                            )
                        continue
                    if key in candidates_by_row:
                        continue
                    if len(matching) != 1:
                        if conflicts is not None:
                            conflicts.append(
                                f"{key}: {len(matching)} unclaimed timers answer to our payload"
                            )
                        continue
                    timer = matching[0]
                    if timer.timer_id in rows_per_timer:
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
                        "event_aliases, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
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

    def prune_duplicate_owners(
        self, timers: Sequence[TimerRecord], events: Sequence[EpgEvent] = ()
    ) -> int:
        """Repair only uncontested registry duplicates, never DVBMS timers."""
        if not timers:
            return 0
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT * FROM managed_timers ORDER BY event_key").fetchall()
            groups: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                if row["timer_id"]:
                    groups.setdefault(row["timer_id"], []).append(row)

            # Check all claims against the original snapshot, including other
            # registry groups and edits still awaiting confirmation.
            aliases: dict[str, list[str]] = {}
            pending_keys: set[str] = set()
            pending_ids: set[str] = set()
            pending_guids: set[str] = set()
            try:
                for row in rows:
                    keys = json.loads(row["event_aliases"])
                    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                        return 0
                    aliases[row["event_key"]] = keys
                for op in connection.execute(
                    "SELECT event_key, payload_json FROM timer_operations WHERE status = 'pending'"
                ):
                    payload = json.loads(op["payload_json"])
                    if not isinstance(payload, dict):
                        return 0
                    pending_keys.add(op["event_key"])
                    pending_keys.update(payload.get("event_aliases", []))
                    pending_keys.add(payload.get("replace_event_key", ""))
                    pending_ids.add(payload.get("timer_id", ""))
                    pending_guids.add(payload.get("timer_guid", ""))
            except (TypeError, ValueError):
                return 0

            snapshot = [(timer, _slot_key(timer), timer_signature(timer)) for timer in timers]
            live_slots = Counter(slot for _, slot, _ in snapshot)
            live_ids = Counter(timer.timer_id for timer in timers)
            live_guids = Counter(timer.guid for timer in timers)
            # A matching journal payload alone does not establish a new key.
            # Require the current EPG as an independent witness for a rekey.
            epg: dict[str, EpgEvent | None] = {}
            if events and any(len(group) > 1 for group in groups.values()):
                for event in events:
                    slot = f"{event.channel_id}|{event.event_id or ''}|{event.pdc or ''}"
                    if slot in live_slots:
                        epg[slot] = None if slot in epg else event
            repaired = 0
            verified: dict[str, TimerRecord] = {}
            current: dict[str, TimerRecord] = {}
            owner_keys = set(aliases)
            referenced = {alias for history in aliases.values() for alias in history}
            for timer, key, signature in snapshot:
                group = groups.get(timer.timer_id)
                if (
                    not timer.guid or not (timer.event_id or timer.pdc)
                    or live_ids[timer.timer_id] != 1 or live_guids[timer.guid] != 1
                    or timer.timer_id in pending_ids or timer.guid in pending_guids or key in pending_keys
                ):
                    continue
                if not group:
                    # An original add/edit payload is the registry's existing
                    # recovery proof when the owner row itself has disappeared.
                    if (
                        key in referenced and key not in owner_keys and live_slots[key] == 1
                        and (timer.source or "").casefold() == "api"
                        and _payload_matches_airing(connection, key, timer)
                    ):
                        current[key] = timer
                    continue
                if any(row["event_key"] in pending_keys for row in group):
                    continue
                keep = next((row for row in group if row["event_key"] == key), None)
                event = epg.get(key)
                if len(group) > 1 and event and (
                    keep is None or live_slots[key] > 1
                    or any(not row["event_key"].startswith(timer.channel_id + "|") for row in group)
                ):
                    if live_slots[key] > 1:
                        # Two live copies cannot establish a winner by slot.
                        # Only an exact current owner and two proven adds can.
                        if live_slots[key] != 2 or keep is None:
                            continue
                        twin = next(t for t, slot, _ in snapshot if slot == key and t is not timer)
                        if (
                            not twin.guid or live_guids[twin.guid] != 1 or live_ids[twin.timer_id] != 1
                            or twin.timer_id in groups or twin.guid in pending_guids or twin.timer_id in pending_ids
                            or (twin.source or "").casefold() != "api" or timer_signature(twin) != signature
                            or any(row["timer_guid"] == twin.guid for row in rows)
                            or not all(connection.execute(
                                "SELECT 1 FROM confirmed_timer_adds WHERE timer_id=? AND timer_guid=?",
                                (item.timer_id, item.guid),
                            ).fetchone() for item in (timer, twin))
                        ):
                            continue
                    if _restore_epg_owner(
                        connection, group, timer, key, signature, event, live_slots,
                        rows, aliases, pending_keys,
                    ):
                        repaired += len(group) - 1
                    continue
                # A lone row may retain a retired key after an EPG edit.
                # Only the exact stored signature can establish that side.
                if keep is None and len(group) == 1 and group[0]["timer_signature"] == signature:
                    keep = group[0]
                if keep is not None and _verified_duplicate_group(group, keep, timer, signature):
                    verified[timer.timer_id] = timer
                    if keep["event_key"] == key and live_slots[key] == 1:
                        current[key] = timer
            for tid, timer in verified.items():
                if live_slots[_slot_key(timer)] != 1:
                    continue
                for row in groups[tid]:
                    owner_key = row["event_key"]
                    stale = set()
                    for alias in aliases[owner_key]:
                        other = current.get(alias)
                        if other is None or other is timer or alias == owner_key:
                            continue
                        if _distinct_broadcasts(connection, timer, other):
                            stale.add(alias)
                    if stale:
                        history = [k for k in aliases[owner_key] if k not in stale]
                        if _save_aliases(connection, owner_key, history, stale):
                            aliases[owner_key] = history
            retired = []
            for timer_id, live in verified.items():
                group = groups[timer_id]
                key = _slot_key(live)
                if len(group) < 2 or live_slots[key] != 1:
                    continue
                keep = next(row for row in group if row["event_key"] == key)
                signature = timer_signature(live)
                stored_keys = {row["event_key"] for row in group}
                keys = stored_keys.union(*(aliases[k] for k in stored_keys))
                if keys & pending_keys or (stored_keys - {key}) & live_slots.keys():
                    continue
                # A retired alias may be a demonstrably separate episode. Do
                # not let it block the repair or attach it to the survivor.
                try:
                    unrelated = _separate_airings(connection, keys, key, live)
                except (TypeError, ValueError):
                    continue
                keys.difference_update(unrelated)
                # A historical name shared by two independently verified
                # owners is not a competing live claim. Keep the history.
                active_keys = {k for k in keys if k in live_slots or k in owner_keys}
                signatures = {row["timer_signature"] for row in group} | {signature}
                if any(
                    other is not live and (
                        other.guid == live.guid or slot in keys or sig in signatures
                    )
                    for other, slot, sig in snapshot
                ):
                    continue
                if any(
                    row["timer_id"] != timer_id and (
                        row["timer_guid"] == live.guid or row["event_key"] in keys
                        or not (active_keys if row["timer_id"] in verified else keys).isdisjoint(
                            aliases[row["event_key"]]
                        )
                        or row["timer_signature"] in signatures
                    )
                    for row in rows
                ):
                    continue

                # A stale confirmation of a different slot isn't another name
                # for this broadcast. Only combine histories of identical rows.
                merged = dict.fromkeys(aliases[key])
                for row in group:
                    if row["timer_signature"] == keep["timer_signature"]:
                        merged[row["event_key"]] = None
                        merged.update(dict.fromkeys(aliases[row["event_key"]]))
                merged.pop(key, None)
                merged.pop("", None)
                now = datetime.now(timezone.utc).isoformat()
                history = [alias for alias in merged if alias in keys]
                if not _merge_owner_payloads(connection, group, keep, history, live, now):
                    continue
                connection.execute(
                    "UPDATE managed_timers SET event_aliases=?, timer_signature=?, updated_at=? "
                    "WHERE event_key=?", (json.dumps(history), signature, now, key),
                )
                retired.extend((slot,) for slot in stored_keys if slot != key)
            # Other groups may still need these EPG windows to prove that
            # their historical aliases are unrelated. Delete only at the end.
            if retired:
                connection.executemany("DELETE FROM managed_timers WHERE event_key=?", retired)
                connection.executemany("DELETE FROM timer_payloads WHERE event_key=?", retired)
        return len(retired) + repaired

    def load_operation_payloads(self) -> dict[str, dict[str, object]]:
        """Newest committed add/edit payload per event key.

        The payload stores the EPG fields and the reason the timer was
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

    def confirmed_adds(self, candidates: Sequence[TimerRecord]) -> set[tuple[str, str]]:
        """Look up only potential twins, not every timer ever created."""
        with self._connect() as connection:
            return {
                (timer.timer_id, timer.guid) for timer in candidates if timer.guid and connection.execute(
                    "SELECT 1 FROM confirmed_timer_adds WHERE timer_id=? AND timer_guid=?",
                    (timer.timer_id, timer.guid),
                ).fetchone()
            }

    def commit_operation(
        self, operation_id: str, timer: TimerRecord | None, *, confirmed_add: bool = False
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            operation = connection.execute(
                "SELECT event_key, movie_key, action, payload_json, status FROM timer_operations WHERE operation_id = ?",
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
                if confirmed_add and operation["action"] == "add" and operation["status"] == "pending" and timer.guid:
                    connection.execute(
                        "INSERT OR IGNORE INTO confirmed_timer_adds(timer_guid, timer_id, operation_id) VALUES (?, ?, ?)",
                        (timer.guid, timer.timer_id, operation_id),
                    )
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


def _verified_duplicate_group(
    group: list[sqlite3.Row], keep: sqlite3.Row, live: TimerRecord, signature: str
) -> bool:
    """Require either one exact signature winner or a small shared EPG shift."""
    title = normalize_title(live.title)
    if not title or not live.channel_id or not keep["movie_key"] or live.stop <= live.start:
        return False
    same_slot = all(row["timer_signature"] == keep["timer_signature"] for row in group)
    if not same_slot and (
        keep["timer_signature"] != signature
        or sum(row["timer_signature"] == signature for row in group) != 1
    ):
        return False
    for row in group:
        if (
            row["status"] != "active" or row["timer_guid"] != live.guid
            or row["movie_key"] != keep["movie_key"]
            or not row["event_key"].startswith(live.channel_id + "|")
        ):
            return False
        try:
            channel, name, start_text, stop_text = row["timer_signature"].split("|")
            start = datetime.fromisoformat(start_text)
            stop = datetime.fromisoformat(stop_text)
            if channel != live.channel_id or name != title or stop <= start:
                return False
            if same_slot and max(abs(start - live.start), abs(stop - live.stop)) > timedelta(minutes=5):
                return False
        except (TypeError, ValueError):
            return False
    return True


def _restore_epg_owner(
    connection: sqlite3.Connection, group: list[sqlite3.Row], timer: TimerRecord, key: str,
    signature: str, event: EpgEvent, live_slots: Counter, rows: list[sqlite3.Row],
    aliases: dict[str, list[str]], pending: set[str],
) -> bool:
    """Replace stale confirmations only when every displaced broadcast is accounted for."""
    if (timer.source or "").casefold() != "api" or not _payload_matches_airing(connection, key, timer):
        return False
    old = {row["event_key"] for row in group} - {key}
    if any(slot in live_slots for slot in old) or any(
        row["timer_id"] != timer.timer_id and (
            row["event_key"] == key or row["timer_guid"] == timer.guid or row["timer_signature"] == signature
        ) for row in rows
    ):
        return False
    movie = group[0]["movie_key"]
    if any(
        row["status"] != "active" or row["movie_key"] != movie or row["timer_guid"] != timer.guid
        or row["timer_signature"] != signature or not pending.isdisjoint(aliases[row["event_key"]])
        for row in group
    ):
        return False
    try:
        separate = _separate_airings(connection, old | {key}, key, timer)
        if not old <= separate:
            return False
        for slot in old | {key}:
            saved = connection.execute(
                "SELECT payload_json FROM timer_payloads WHERE event_key=?", (slot,)
            ).fetchone()
            payload = json.loads(saved["payload_json"])
            if (
                payload["movie_key"] != movie or normalize_title(payload["title"]) != normalize_title(timer.title)
                or f"{payload['channel_id']}|{payload.get('event_id') or ''}|{payload.get('pdc') or ''}" != slot
            ):
                return False
            if slot == key:
                current = payload
        if (
            datetime.fromisoformat(current["start"]) != event.start
            or datetime.fromisoformat(current["stop"]) != event.stop
            or normalize_title(event.title) != normalize_title(timer.title)
            or (current.get("subtitle") or "").strip() != event.subtitle.strip()
        ):
            return False
        history = aliases.get(key, current.get("event_aliases", []))
        if not isinstance(history, list) or not all(isinstance(alias, str) for alias in history):
            return False
        if not pending.isdisjoint(history):
            return False
        separate = _separate_airings(connection, set(history) | {key}, key, timer)
        history = [alias for alias in history if alias and alias != key and alias not in separate]
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    if any(alias in live_slots for alias in history):
        return False
    current["event_aliases"] = history
    current.pop("replace_event_key", None)
    now = datetime.now(timezone.utc).isoformat()
    connection.execute(
        "UPDATE timer_payloads SET payload_json=?, updated_at=? WHERE event_key=?",
        (json.dumps(current), now, key),
    )
    connection.execute(
        "INSERT INTO managed_timers(event_key,movie_key,timer_signature,timer_guid,timer_id,event_aliases,status,updated_at) "
        "VALUES (?,?,?,?,?,?,'active',?) ON CONFLICT(event_key) DO UPDATE SET "
        "event_aliases=excluded.event_aliases, updated_at=excluded.updated_at",
        (key, movie, signature, timer.guid, timer.timer_id, json.dumps(history), now),
    )
    connection.executemany("DELETE FROM managed_timers WHERE event_key=?", [(slot,) for slot in old])
    connection.executemany("DELETE FROM timer_payloads WHERE event_key=?", [(slot,) for slot in old])
    return True


def _payload_matches_airing(connection: sqlite3.Connection, key: str, timer: TimerRecord) -> bool:
    row = connection.execute("SELECT payload_json FROM timer_payloads WHERE event_key=?", (key,)).fetchone()
    if row is None:
        return False
    try:
        payload = json.loads(row["payload_json"])
        return (
            isinstance(payload, dict) and bool(payload.get("movie_key"))
            and payload.get("channel_id") == timer.channel_id
            and payload.get("event_id") == timer.event_id and payload.get("pdc") == timer.pdc
            and isinstance(payload.get("title"), str) and bool(timer.title)
            and normalize_title(payload["title"]) == normalize_title(timer.title)
            and timer.start <= datetime.fromisoformat(payload["start"])
            < datetime.fromisoformat(payload["stop"]) <= timer.stop
        )
    except (KeyError, ValueError, TypeError):
        return False


def _distinct_broadcasts(connection: sqlite3.Connection, first: TimerRecord, second: TimerRecord) -> bool:
    """Padding can overlap on adjacent episodes; trust only EPG windows inside both timers."""
    try:
        if first.stop <= second.start or second.stop <= first.start:
            return True
        windows = []
        for timer in (first, second):
            saved = connection.execute(
                "SELECT payload_json FROM timer_payloads WHERE event_key=?", (_slot_key(timer),)
            ).fetchone()
            if saved is None:
                return False
            payload = json.loads(saved["payload_json"])
            start = datetime.fromisoformat(payload["start"])
            stop = datetime.fromisoformat(payload["stop"])
            if not timer.start <= start < stop <= timer.stop:
                return False
            windows.append((start, stop))
        return windows[0][1] <= windows[1][0] or windows[1][1] <= windows[0][0]
    except (KeyError, TypeError, ValueError):
        return False


def _save_aliases(
    connection: sqlite3.Connection, key: str, history: list[str], stale: set[str]
) -> bool:
    """Recovery must not reintroduce a stale alias via the saved edit payload."""
    saved = connection.execute(
        "SELECT payload_json FROM timer_payloads WHERE event_key=?", (key,)
    ).fetchone()
    now = datetime.now(timezone.utc).isoformat()
    if saved is not None:
        try:
            payload = json.loads(saved["payload_json"])
            if not isinstance(payload, dict):
                return False
            if payload.get("replace_event_key") in stale:
                payload.pop("replace_event_key")
        except (TypeError, ValueError):
            return False
        payload["event_aliases"] = history
        connection.execute(
            "UPDATE timer_payloads SET payload_json=?, updated_at=? WHERE event_key=?",
            (json.dumps(payload), now, key),
        )
    connection.execute(
        "UPDATE managed_timers SET event_aliases=?, updated_at=? WHERE event_key=?",
        (json.dumps(history), now, key),
    )
    return True


def _separate_airings(
    connection: sqlite3.Connection, keys: set[str], key: str, live: TimerRecord
) -> set[str]:
    """Use original EPG windows, not the signature copied to every row by a bad batch."""
    windows = {}
    for candidate in keys:
        row = connection.execute(
            "SELECT payload_json FROM timer_payloads WHERE event_key=?", (candidate,)
        ).fetchone()
        if row is None:
            continue
        payload = json.loads(row["payload_json"])
        if not isinstance(payload, dict):
            raise ValueError("Invalid saved timer payload")
        if payload.get("start") and payload.get("stop"):
            start = datetime.fromisoformat(payload["start"])
            stop = datetime.fromisoformat(payload["stop"])
            if stop <= start:
                raise ValueError("Invalid saved timer window")
            windows[candidate] = (start, stop)
    start, stop = windows.get(key, (live.start, live.stop))
    return {candidate for candidate, (begin, end) in windows.items() if end <= start or begin >= stop}


def _merge_owner_payloads(
    connection: sqlite3.Connection, group: list[sqlite3.Row], keep: sqlite3.Row,
    aliases: list[str], live: TimerRecord, now: str,
) -> bool:
    """Keep the current payload, filling missing details only from the same slot."""
    payloads = {}
    key = keep["event_key"]
    for row in group:
        saved = connection.execute(
            "SELECT payload_json FROM timer_payloads WHERE event_key=?", (row["event_key"],)
        ).fetchone()
        if saved is None:
            continue
        try:
            payload = json.loads(saved["payload_json"])
        except (TypeError, ValueError):
            return False
        if (
            not isinstance(payload, dict)
            or payload.get("movie_key", keep["movie_key"]) != keep["movie_key"]
            or payload.get("channel_id", live.channel_id) != live.channel_id
            or not isinstance(payload.get("title", live.title), str)
            or normalize_title(payload.get("title", live.title)) != normalize_title(live.title)
        ):
            return False
        if row["event_key"] == key or row["event_key"] in aliases:
            payloads[row["event_key"]] = payload
    if not payloads:
        return True
    current = payloads.get(key)
    if current is None:
        current = next(iter(payloads.values()))
        current.pop("replace_event_key", None)
    for payload in payloads.values():
        for field in ("reason", "subtitle", "description", "year"):
            if not current.get(field) and payload.get(field):
                current[field] = payload[field]
    if current.get("replace_event_key") not in aliases:
        current.pop("replace_event_key", None)
    current.update(
        movie_key=keep["movie_key"], event_aliases=aliases,
        channel_id=live.channel_id, event_id=live.event_id, pdc=live.pdc,
    )
    current.setdefault("title", live.title)
    connection.execute(
        "INSERT INTO timer_payloads(event_key, payload_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(event_key) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at",
        (key, json.dumps(current), now),
    )
    return True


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
