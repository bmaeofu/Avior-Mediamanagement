"""Snapshot, delete and audit the external DVBMS timers.

The saved searches in DVBViewer Media Server keep programming timers that this
service never touches. To replace them with the configured rules, the old timers
have to be captured first, then removed, then compared with what the rules
schedule afterwards.

Three steps, one command each:

    python tools/external_timer_audit.py snapshot --out external.json
    python tools/external_timer_audit.py delete --from external.json --confirm
    python tools/external_timer_audit.py audit --from external.json --csv audit.csv

``snapshot`` is read-only and stores every external timer together with the EPG
event and the decision the service made for it, so the file stays evaluable after
the timers are gone.

``delete`` removes exactly the timer ids in the snapshot. It talks to DVBMS
directly, because the service refuses to delete foreign timers by design; the
credentials come from ``DVBMS_USER``/``DVBMS_PASS``. It refuses to run without
``--confirm`` and writes what happened next to the snapshot.

``audit`` compares the snapshot with the state after a reconciliation: for every
saved airing it shows whether a timer exists now, and groups the result per
movie so a rule gap is visible.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

SERVICE = os.environ.get("DVBVIEWER_TIMER_URL", "http://192.168.178.75:10015")
MATCH_WINDOW_MINUTES = 10


def api(path: str) -> Any:
    with urllib.request.urlopen(SERVICE.rstrip("/") + path, timeout=300) as response:
        return json.loads(response.read())


def parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def find_event(timer: dict[str, Any], decisions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The EPG airing a timer belongs to: same channel, start within the padding."""
    start = parse(timer.get("start"))
    if start is None:
        return None
    best: tuple[float, dict[str, Any]] | None = None
    for entry in decisions:
        event = entry.get("event") or {}
        if event.get("channel_id") != timer.get("channel_id"):
            continue
        event_start = parse(event.get("start"))
        if event_start is None:
            continue
        distance = abs((event_start - start).total_seconds()) / 60
        if distance > MATCH_WINDOW_MINUTES:
            continue
        if best is None or distance < best[0]:
            best = (distance, entry)
    return best[1] if best else None


def collect() -> dict[str, Any]:
    timers = api("/api/timers")
    decisions = api("/api/decisions")
    entries = []
    for timer in timers["external"]:
        match = find_event(timer, decisions)
        event = (match or {}).get("event") or {}
        entries.append(
            {
                "timer_id": timer["timer_id"],
                "guid": timer.get("guid"),
                "channel_id": timer["channel_id"],
                "channel_name": timer.get("channel_name"),
                "start": timer["start"],
                "stop": timer["stop"],
                "title": timer["title"],
                "source": timer.get("source"),
                "recording": timer.get("recording"),
                "open": timer.get("open"),
                "file_name": timer.get("file_name"),
                "movie_key": (match or {}).get("movie_key") or timer.get("movie_key"),
                "event": {
                    "event_id": event.get("event_id"),
                    "pdc": event.get("pdc"),
                    "subtitle": event.get("subtitle"),
                    "description": event.get("description"),
                    "content_code": event.get("content_code"),
                    "technical_tags": event.get("technical_tags"),
                },
                "decision": {
                    "action": (match or {}).get("action"),
                    "reason": (match or {}).get("reason"),
                    "origin": (match or {}).get("origin"),
                    "timer_action": (match or {}).get("timer_action"),
                    "timer_reason": (match or {}).get("timer_reason"),
                },
            }
        )
    return {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "service": SERVICE,
        "external_timers": len(entries),
        "timers": entries,
    }


def snapshot(args: argparse.Namespace) -> int:
    data = collect()
    path = Path(args.out)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    without_event = sum(1 for entry in data["timers"] if not entry["event"]["event_id"])
    print(f"{data['external_timers']} external timers written to {path}")
    print(f"{without_event} of them had no matching airing in the current EPG snapshot")
    return 0


async def delete(args: argparse.Namespace) -> int:
    from avior_mediamanagement.dvbms import DvbmsClient

    path = Path(args.source)
    data = json.loads(path.read_text(encoding="utf-8"))
    timers = data["timers"]
    if not args.confirm:
        print(f"refusing to delete {len(timers)} timers without --confirm")
        return 2

    config = api("/api/config")
    base_url = config["server"]["base_url"]
    username = os.environ.get("DVBMS_USER") or config["server"].get("username")
    password = os.environ.get("DVBMS_PASS")
    if not username or not password:
        print("set DVBMS_USER and DVBMS_PASS; the service does not expose the password")
        return 2

    client = DvbmsClient(base_url, username, password)
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    try:
        for timer in timers:
            try:
                await client.delete_timer(timer["timer_id"])
            except Exception as exc:  # noqa: BLE001 - report, keep going
                failed.append({"timer_id": timer["timer_id"], "title": timer["title"], "error": str(exc)})
                continue
            deleted.append(timer["timer_id"])
    finally:
        await client.close()

    result = {
        "deleted_at": datetime.now().isoformat(timespec="seconds"),
        "requested": len(timers),
        "deleted": len(deleted),
        "deleted_ids": deleted,
        "failed": failed,
    }
    Path(f"{path}.deleted.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"deleted {len(deleted)} of {len(timers)}; {len(failed)} failed")
    print(f"result written to {path}.deleted.json")
    return 0 if not failed else 1


def audit(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.source).read_text(encoding="utf-8"))
    decisions = api("/api/decisions")
    managed = api("/api/timers")["managed"]

    covered_airings = {
        (timer["channel_id"], timer["start"]) for timer in managed if timer.get("open")
    }

    rows: list[dict[str, Any]] = []
    for saved in data["timers"]:
        current = find_event(saved, decisions)
        if current is None:
            status = "not in the current EPG snapshot"
            action = None
            reason = None
        else:
            action = current.get("timer_action")
            reason = current.get("timer_reason")
            status = "covered" if action in {"add", "keep"} else f"not covered ({action})"
        rows.append(
            {
                # The planner's identity for the airing, not the one the saved
                # search happened to have: the cap is applied per this key, and a
                # series episode owns its own.
                "movie_key": (current or {}).get("movie_key") or saved.get("movie_key") or "",
                # The cap counts one recording, and Avior-Go's file name carries
                # the episode title, so two airings of the same episode share it.
                "group": (current or {}).get("file_name") or saved.get("file_name") or "",
                "title": saved["title"],
                "subtitle": saved["event"].get("subtitle") or "",
                "start": saved["start"],
                "channel": saved.get("channel_name") or saved["channel_id"],
                "source": saved.get("source") or "",
                "covered": "yes" if status == "covered" else "no",
                "status": status,
                "timer_action": action or "",
                "timer_reason": reason or "",
                "file_name": saved.get("file_name") or "",
            }
        )

    per_movie: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"saved": 0, "covered": 0, "days": set(), "missing": []}
    )
    for row in rows:
        bucket = per_movie[row["group"] or row["movie_key"] or row["title"]]
        bucket["saved"] += 1
        if row["covered"] == "yes":
            bucket["covered"] += 1
            day = parse(row["start"])
            if day is not None:
                bucket["days"].add(day.date())
        else:
            bucket["missing"].append(row)

    print(f"snapshot from {data['captured_at']}: {len(rows)} airings")
    print(f"covered by the current rules: {sum(1 for row in rows if row['covered'] == 'yes')}")
    print()
    print(f"{'recording':<44} {'saved':>5} {'covered':>7} {'days':>5}  missing")
    gaps = 0
    for key, bucket in sorted(per_movie.items(), key=lambda item: -len(item[1]["missing"])):
        if not bucket["missing"]:
            continue
        gaps += 1
        print(
            f"{key[:44]:<44} {bucket['saved']:>5} {bucket['covered']:>7} "
            f"{len(bucket['days']):>5}  {len(bucket['missing'])}"
        )
        for row in bucket["missing"][:4]:
            print(f"    {row['start'][:16]}  {row['channel'][:26]:<26} {row['status'][:34]}")
    over_cap = [key for key, bucket in per_movie.items() if bucket["covered"] > 2]
    single_day = [
        key
        for key, bucket in per_movie.items()
        if bucket["covered"] > 1 and len(bucket["days"]) < bucket["covered"]
    ]
    print()
    print(f"movies with uncovered airings: {gaps} of {len(per_movie)}")
    print(f"movies with more than two covered airings: {len(over_cap)}")
    for key in over_cap[:8]:
        print(f"    {key[:60]}  {per_movie[key]['covered']}")
    print(f"movies whose covered airings share one day: {len(single_day)}")
    for key in single_day[:8]:
        print(f"    {key[:60]}  {per_movie[key]['covered']} airings, {len(per_movie[key]['days'])} day(s)")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(f"per-airing detail written to {args.csv}")
    return 0


def main(argv: list[str]) -> int:
    global SERVICE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", default=SERVICE, help="timer service base URL")
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser("snapshot", help="write every external timer with its EPG data")
    snap.add_argument("--out", default="external-timers.json")
    snap.set_defaults(func=snapshot)

    dele = sub.add_parser("delete", help="delete the timers from a snapshot")
    dele.add_argument("--from", dest="source", required=True)
    dele.add_argument("--confirm", action="store_true")
    dele.set_defaults(func=lambda args: asyncio.run(delete(args)))

    aud = sub.add_parser("audit", help="compare a snapshot with the current plan")
    aud.add_argument("--from", dest="source", required=True)
    aud.add_argument("--csv", default="")
    aud.set_defaults(func=audit)

    args = parser.parse_args(argv)
    SERVICE = args.service
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
