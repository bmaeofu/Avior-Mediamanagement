"""Throwaway: are 399249 and 399251 both live for the same airing?"""
from __future__ import annotations

import json
import urllib.request

BASE = "http://192.168.178.75:10015"

with urllib.request.urlopen(BASE + "/api/timers", timeout=300) as response:
    timers = json.loads(response.read())

for wanted in ("399249", "399250", "399251"):
    for group in ("managed", "external"):
        for timer in timers[group]:
            if timer["timer_id"] == wanted:
                print(
                    f"{wanted} {group:<9} {timer['start'][:16]}  {timer['title'][:34]:<34} "
                    f"guid={timer.get('guid')} reason={(timer.get('reason') or '')[:34]!r}"
                )
