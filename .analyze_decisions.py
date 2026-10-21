import json
from collections import Counter

d = json.load(open("/tmp/dec.json"))
inc = [x for x in d if x.get("action") == "include"]
unres = [x for x in inc if x.get("timer_action") in (None, "unresolved")]
print("include:", len(inc), "| unresolved:", len(unres))
print("--- Gruende:")
for r, c in Counter(str(x.get("timer_reason"))[:78] for x in unres).most_common(6):
    print(f"  {c:5d}  {r}")
print("--- Beispiele:")
for x in unres[:8]:
    ev = x["event"]
    print(f"  {str(x.get('movie_key'))[:30]:30s} | {ev['title'][:30]:30s} | {ev.get('subtitle','')[:20]}")
