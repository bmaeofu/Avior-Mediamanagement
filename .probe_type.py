"""Throwaway: how many days do the borderline 'film' titles cover?"""
from __future__ import annotations

import json
import urllib.request

BASE = "http://192.168.178.75:10015"

with urllib.request.urlopen(BASE + "/api/timers", timeout=300) as response:
    timers = json.loads(response.read())

open_timers = [t for t in timers["managed"] + timers["external"] if t.get("open")]
for wanted in (
    "Vikings - Legendäre Könige",
    "Die verrückte Welt der Amphibien",
    "Naturwunder Hochgebirge",
):
    rows = [t for t in open_timers if t["title"] == wanted]
    days = sorted({t["start"][:10] for t in rows})
    print(f"{wanted[:40]:<40} {len(rows)} Timer, {len(days)} Tage -> {days}")
