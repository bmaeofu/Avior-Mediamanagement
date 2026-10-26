"""Throwaway: what happens if serie-ard-keywords drops its episode condition?"""
from __future__ import annotations

import json
import re
import urllib.request
from collections import Counter

BASE = "http://192.168.178.75:10015"
SERIE = (
    r"die bergretter|der bergdoktor|doktor ballouz|die eifelpraxis|frühling|der winzerkönig|"
    r"weissensee|diese drombuschs|die kanzlei|marie fängt feuer|kreuzfahrt ins glück|charité|"
    r"das traumschiff|das traumhotel|bettys diagnose|praxis mit meerblick|tierärztin dr\. mertens|"
    r"dr\. nice|inga lindström|der tatortreiniger|grantchester|die heiland"
)
MARKER = re.compile(
    r"(?:^|[\s(\-])[Ss]\d{1,2}[\s_/]?[Ee]\d{1,2}(?:[\s)\-_]|$)"
    r"|\s*\(\s*\d{1,6}\s*[/_]\s*\d{1,6}\s*\)\s*$"
    r"|\s*\(\s*\d{1,6}\s*\)\s*$"
    r"|[Ss]taffel\s*\d+[^)]*[Ff]olge\s*\d+"
    r"|\b\d{1,2}x\d{1,2}\b"
    r"|\b(?:[Ff]olge|[Ee]pisode|[Ee]p\.?|[Kk]apitel)\s+\d+",
    re.IGNORECASE,
)

with urllib.request.urlopen(BASE + "/api/decisions", timeout=300) as response:
    decisions = json.loads(response.read())

rows = [entry for entry in decisions if re.search(SERIE, entry["event"].get("title") or "", re.I)]
with_marker = [e for e in rows if MARKER.search(e["event"]["title"])]
without = [e for e in rows if not MARKER.search(e["event"]["title"])]

print(f"Titel der Regel insgesamt: {len(rows)}")
print(f"  mit Marker:   {len(with_marker)}  actions={Counter(e['action'] for e in with_marker).most_common()}")
print(f"  ohne Marker:  {len(without)}  actions={Counter(e['action'] for e in without).most_common()}")

print("\nohne Marker — was heute passiert:")
for entry in [e for e in without if e["action"] == "unresolved"]:
    print(
        "   " + entry["event"]["start"][:10] + "  "
        + entry["event"]["title"][:52].ljust(52) + " | "
        + (entry["event"].get("subtitle") or "")[:30].ljust(30) + " "
        + entry["action"].ljust(10) + " " + (entry["reason"] or "")[:34]
    )
