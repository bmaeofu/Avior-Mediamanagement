"""Per-series episode numbers, fetched once and cached in SQLite.

Broadcasters often write only a running number into the sidecar ("Episode=6")
and no "S01E02" marker. The running number is not a season/episode pair: for
"Die Heiland" number 7 is S2E1, because season 1 has six episodes.

Sources are tried in order until one returns episodes:

1. fernsehserien.de  - search + /episodenguide, implemented below
2. serienjunkies.de  - same guide shape, fallback
3. epguides.com      - texts like "S01E02" in a plain list
4. episodecalendar.com - season/episode in JSON-LD or links
5. seriesgraph.com   - season/episode in embedded data
6. Google knowledge panel - [series] Episoden, not scrapeable reliably

Only the first source is implemented so far; the registry makes adding the
others a local change, and a failed source falls through to the next one.
The result is stored once per series in library-metadata.sqlite, so the GUI
never needs a network call after the first view.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path

_SEARCH = "https://www.fernsehserien.de/suche?suchbegriff={}"
_SITE = "https://www.fernsehserien.de"
_EPISODE_LINK = re.compile(
    r'href="(?P<href>/[^"]+?/folgen/(?P<season>\d+)x(?P<episode>\d+)-[^"]*)"',
    re.IGNORECASE,
)
_OG_URL = re.compile(
    r'<meta\b[^>]*\bproperty=["\']og:url["\'][^>]*>', re.IGNORECASE
)
_META_CONTENT = re.compile(r'\bcontent=["\']([^"\']+)["\']', re.IGNORECASE)


def slugify(name: str) -> str:
    """The site's URL slug for a series name ("Die Heiland - Wir sind Anwalt")."""
    value = name.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    value = value.replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")


def _get(url: str, timeout: float) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def find_series_url(name: str, timeout: float = 8.0) -> str | None:
    """The exact series page, preferring a slug match over the first result."""
    try:
        body = _get(_SEARCH.format(urllib.parse.quote(name)), timeout)
    except (urllib.error.URLError, OSError, TimeoutError):
        return None
    slugs = list(
        dict.fromkeys(
            match.group(1).rstrip("/")
            for match in re.finditer(r'href="(/[a-z0-9_-]+/?)"', body, re.IGNORECASE)
            if len(match.group(1)) > 2
        )
    )
    wanted = slugify(name)
    for slug in slugs:
        if slug.lstrip("/") == wanted:
            return _SITE + slug
    # A search for a season-split name can redirect to the parent series page
    # ("Agatha Christie - Kleine Morde" -> "Agatha Christie: Mörderische Spiele").
    tag = _OG_URL.search(body)
    if tag is not None:
        content = _META_CONTENT.search(tag.group(0))
        if content is not None:
            path = urllib.parse.urlparse(content.group(1)).path.strip("/")
            if path and "/" not in path:
                return _SITE + "/" + path
    return None


_GENERIC_EPISODE = re.compile(
    r"\bS(?P<season>\d{1,3})\s*[Ee](?P<episode>\d{1,3})\b"
)


def parse_generic(html: str) -> list[dict[str, int]]:
    """Season/episode pairs from a plain list (epguides, episodecalendar)."""
    entries: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for match in _GENERIC_EPISODE.finditer(html):
        item = (int(match.group("season")), int(match.group("episode")))
        if item in seen:
            continue
        seen.add(item)
        entries.append({"season": item[0], "episode": item[1], "running": len(entries) + 1})
    return entries


def fetch_fernsehserien(name: str, timeout: float) -> tuple[str, list[dict[str, int]]] | None:
    url = find_series_url(name, timeout)
    if url is None:
        return None
    guide = parse_guide(_get(url + "/episodenguide", timeout))
    return (url, guide) if guide else None


# Sources are tried in order until one returns episodes. Each takes
# (name, timeout) and returns (source_url, guide) or None. Adding another site
# is one entry here plus its fetch function; the caller keeps probing.
# Known candidates and their shapes (documented for the next implementation):
#   serienjunkies.de   - /{slug}/episoden/, guide links with s{season}e{episode}
#   epguides.com       - /{Name}/, plain "S01E02" text (parse_generic)
#   episodecalendar.com - /en/tv-show/{slug}, JSON-LD, may block bots
#   seriesgraph.com    - embedded data with season/episode fields
#   Google knowledge panel - "[series] Episoden", not reliably scrapeable
SOURCES = (("fernsehserien.de", fetch_fernsehserien),)


def parse_guide(html: str) -> list[dict[str, int]]:
    """Running-number order of an episodenguide page."""
    entries: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for match in _EPISODE_LINK.finditer(html):
        item = (int(match.group("season")), int(match.group("episode")))
        if item in seen:
            continue
        seen.add(item)
        entries.append({"season": item[0], "episode": item[1], "running": len(entries) + 1})
    return entries


class SeriesEpisodeCatalog:
    """Persistent running-number -> season/episode cache, one row per series."""

    def __init__(self, db_path: Path, timeout: float = 8.0) -> None:
        self.path = Path(db_path)
        self.timeout = timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS series_episode_guide (
                    series_key TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    source_url TEXT,
                    episodes_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            connection.commit()

    def get(self, series_key: str) -> dict[int, tuple[int, int]] | None:
        with sqlite3.connect(self.path) as connection:
            row = connection.execute(
                "SELECT episodes_json FROM series_episode_guide WHERE series_key = ?",
                (series_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            raw = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return {
            int(item["running"]): (int(item["season"]), int(item["episode"]))
            for item in raw
            if isinstance(item, dict)
        }

    def is_pending(self, series_key: str) -> bool:
        return series_key in self._pending

    def ensure(self, series_key: str, name: str) -> bool:
        """Fetch and store once. Returns True if a fetch was started now."""
        if not series_key or not name:
            return False
        if self.get(series_key) is not None:
            return False
        with self._lock:
            if series_key in self._pending:
                return False
            self._pending.add(series_key)
        try:
            found: tuple[str, list[dict[str, int]]] | None = None
            for _source_name, fetch in SOURCES:
                try:
                    found = fetch(name, self.timeout)
                except (urllib.error.URLError, OSError, TimeoutError, ValueError):
                    continue
                if found and found[1]:
                    break
                found = None
            if found is None:
                return False
            url, guide = found
            with sqlite3.connect(self.path) as connection:
                connection.execute(
                    """
                    INSERT INTO series_episode_guide
                        (series_key, name, source_url, episodes_json, fetched_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(series_key) DO UPDATE SET
                        name = excluded.name,
                        source_url = excluded.source_url,
                        episodes_json = excluded.episodes_json,
                        fetched_at = excluded.fetched_at
                    """,
                    (
                        series_key,
                        name,
                        url,
                        json.dumps(guide, ensure_ascii=False),
                        time.time(),
                    ),
                )
                connection.commit()
            return True
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return False
        finally:
            with self._lock:
                self._pending.discard(series_key)
