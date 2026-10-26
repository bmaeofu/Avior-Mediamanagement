"""Throwaway: how does the plan treat a series without episode markers?"""
from __future__ import annotations

import json
import urllib.request
from collections import Counter

BASE = "http://192.168.178.75:10015"


def get(path: str):
    with urllib.request.urlopen(BASE + path, timeout=300) as response:
        return json.loads(response.read())


decisions = get("/api/decisions")
timers = get("/api/timers")
managed = timers["managed"]

for wanted in ("soko wismar", "terra x", "schnittgut"):
    rows = [d for d in decisions if (d["event"].get("title") or "").casefold().startswith(wanted)]
    placed = [t for t in managed if (t["title"] or "").casefold().startswith(wanted)]
    print(f"\n{wanted}: {len(rows)} Ausstrahlungen, {len(placed)} eigene Timer")
    print("  timer_action:", Counter(d.get("timer_action") for d in rows).most_common(4))
    print("  movie_keys:", Counter(d.get("movie_key") for d in rows).most_common(3))
    for row in rows[:5]:
        print(
            "   ",
            row["event"]["start"][:16],
            (row["event"].get("subtitle") or "")[:30].ljust(30),
            "|",
            row.get("timer_action"),
            "|",
            (row.get("timer_reason") or "")[:36],
        )
