"""Per-series episode numbers, fetched once and cached in SQLite.

Broadcasters often write only a running number into the sidecar ("Episode=6")
and no "S01E02" marker. The running number is not a season/episode pair: for
"Die Heiland" number 7 is S2E1, because season 1 has six episodes.

Guide entries keep their episode title when the source publishes one. An
episode title is the primary lookup key; a missing title falls back to the
running-number order, i.e. the cumulative season lengths of the guide.

Sources are tried in order until one returns episodes:

1. fernsehserien.de  - search + /episodenguide, implemented below
2. serienjunkies.de  - /{slug}/alle-serien-staffeln.html, fallback
3. imdb.com          - episode pages by season through the Jina reader
4. epguides.com      - texts like "S01E02" in a plain list
5. episodecalendar.com - season/episode in JSON-LD or links
6. seriesgraph.com   - season/episode in embedded data
7. Google knowledge panel - [series] Episoden, not scrapeable reliably

The first three sources are implemented; the registry makes adding the others
a local change, and a failed source falls through to the next one. A guide with
only season 0 (no season grouping on the site) is kept if it publishes premiere
dates. Otherwise later sources are tried for real season information. Guides
are cached per series in library-metadata.sqlite until the next refresh.

Series-level IMDb ratings are separate: they are fetched only on demand for
one selected series (never for the whole catalog) and cached in the same
database by ``SeriesRatingCatalog`` below.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from functools import wraps
from html import unescape
from pathlib import Path

_SEARCH = "https://www.fernsehserien.de/suche?suchbegriff={}"
_SITE = "https://www.fernsehserien.de"
_EPISODE_ROW = re.compile(
    r'(?P<tag><a\b[^>]*?\bhref="(?P<href>/[^"]+?/folgen/'
    r'(?:(?P<season>\d+)x)?(?P<episode>\d+)-[^"]*)"[^>]*>)'
    r'(?P<body>.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_ITEMPROP_NAME = re.compile(
    r'<span\b[^>]*\bitemprop=["\']name["\'][^>]*>(?P<title>.*?)</span>',
    re.IGNORECASE | re.DOTALL,
)
_GUIDE_DATE_CELL = re.compile(
    r'<div\b(?=[^>]*\brole=["\']cell["\'])(?![^>]*episodentitel)[^>]*>'
    r'\s*(?:<span\b[^>]*>)?\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*(?=<)',
    re.IGNORECASE,
)
_TAG_TITLE = re.compile(r'\btitle=["\'](?P<title>[^"\']*)["\']', re.IGNORECASE)
_OG_URL = re.compile(
    r'<meta\b[^>]*\bproperty=["\']og:url["\'][^>]*>', re.IGNORECASE
)
_META_CONTENT = re.compile(r'\bcontent=["\']([^"\']+)["\']', re.IGNORECASE)


def slugify(name: str) -> str:
    """The site's URL slug for a series name ("Die Heiland - Wir sind Anwalt")."""
    value = name.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    value = value.replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")


_IMDB_BLOCKED = False
_IMDB_BLOCKED_LOCK = threading.Lock()
_IMDB_BLOCK_MARKERS = (
    "confirm you are human",
    "verify you are human",
    "are you a robot",
    "press and hold to confirm",
)


def _imdb_blocked() -> bool:
    with _IMDB_BLOCKED_LOCK:
        return _IMDB_BLOCKED


def _note_imdb_blocked(text: str) -> None:
    lowered = text.casefold()
    if any(marker in lowered for marker in _IMDB_BLOCK_MARKERS):
        with _IMDB_BLOCKED_LOCK:
            globals()["_IMDB_BLOCKED"] = True


def _get_imdb(url: str, timeout: float) -> str:
    """IMDb fetch that stops being attempted once IMDb human-checks us.

    The bulk prefill otherwise repeats a doomed find/title request (often a
    multi-second timeout) for every name variant of every series; after the
    first human-check page the TVMaze/Cinemeta fallback carries the run.
    """
    if _imdb_blocked():
        raise urllib.error.URLError("IMDb human-check detected; skipping IMDb calls")
    body = _get(url, timeout)
    _note_imdb_blocked(body)
    return body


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
_SJ_SITE = "https://www.serienjunkies.de"
_SJ_EPISODE = re.compile(
    r'<div[^>]*class="[^"]*\bsjf-show-seasons-episode\b[^"]*"[^>]*>',
    re.IGNORECASE,
)
_SJ_CODE = re.compile(
    r'class="[^"]*\bsjf-show-seasons-code\b[^"]*"[^>]*>\s*'
    r'(?P<season>\d+)x(?P<episode>\d+)\s*<',
    re.IGNORECASE,
)
_SJ_DATE = re.compile(
    r'class="[^"]*\bsjf-show-seasons-date\b[^"]*"[^>]*>\s*'
    r'(\d{1,2})\.\s*(\d{1,2}|[a-zä]+)(?:\.\s*|\s+)(\d{4})\s*<',
    re.IGNORECASE,
)
_SJ_TITLE_DE = re.compile(
    r'class="[^"]*\bsjf-show-seasons-title-de\b[^"]*"[^>]*>(?P<body>.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_SJ_TITLE_EN = re.compile(
    r'class="[^"]*\bsjf-show-seasons-title-en\b[^"]*"[^>]*>(?P<body>.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_IMDB_FIND = (
    "https://r.jina.ai/http://www.imdb.com/find/"
    "?q={}&s=tt&ttype=tv"
)
_IMDB_TITLE_LINK = re.compile(
    r'\[(?P<title>[^\]]+)\]\(https?://www\.imdb\.com/title/(?P<id>tt\d+)/',
    re.IGNORECASE,
)
_IMDB_SEASON_LINK = re.compile(
    r'\[(?P<season>\d+)\]\(https?://www\.imdb\.com/title/'
    r'(?P<id>tt\d+)/episodes/\?season=(?P<number>\d+)',
    re.IGNORECASE,
)
_IMDB_EPISODE = re.compile(
    r'^\s*#{2,6}\s*\[S(?P<season>\d+)\.E(?P<episode>\d+)\s*[∙•·]\s*'
    r'(?P<title>.+?)\]\(https?://www\.imdb\.com/title/tt\d+/[^)]*\)',
    re.IGNORECASE | re.MULTILINE,
)


_IMDB_DATE = re.compile(
    r"\s*(?:[A-Za-z]+,\s+)?([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})\b"
)
_MONTHS = {
    name: number for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}
_MONTHS.update({"mär": 3, "mai": 5, "okt": 10, "dez": 12})


def _premiere(day: str, month: str, year: str) -> str | None:
    """Parse full guide dates independently of the server locale."""
    number = int(month) if month.isdecimal() else _MONTHS.get(month[:3].lower())
    if not number:
        return None
    try:
        return date(int(year), number, int(day)).isoformat()
    except ValueError:
        return None


def _clean_text(value: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", value)).split())


def episode_title_key(title: str) -> str:
    """Normalized lookup key for an episode title from a file or a guide."""
    value = (
        title.casefold()
        .replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
    )
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", value))


_LEADING_ARTICLE = re.compile(r"^(?:der|die|das|ein|eine|einen|einem|einer|eines)\s+")
_DUPLICATE_SUFFIX = re.compile(r"_\d+$")
_PART_SUFFIX = re.compile(r"\(\s*(?P<part>\d+)\s*_\s*\d+\s*\)\s*$")


def _without_article(key: str) -> str:
    return _LEADING_ARTICLE.sub("", key)


def _title_lookup_keys(title: str) -> list[str]:
    """Normalized title keys, including copy and two-part filename variants."""
    value = title.strip()
    values = [value]
    duplicate_free = _DUPLICATE_SUFFIX.sub("", value).strip()
    if duplicate_free and duplicate_free != value:
        values.append(duplicate_free)
    part = _PART_SUFFIX.search(value)
    if part is not None:
        base = _PART_SUFFIX.sub("", value).strip(" -")
        if base:
            values.append(f"{base} Teil {part.group('part')}")
    keys: list[str] = []
    for candidate in values:
        key = episode_title_key(candidate)
        if key and key not in keys:
            keys.append(key)
    return keys


def parse_generic(html: str) -> list[dict[str, object]]:
    """Season/episode pairs from a plain list (epguides, episodecalendar)."""
    entries: list[dict[str, object]] = []
    seen: set[tuple[int, int]] = set()
    for match in _GENERIC_EPISODE.finditer(html):
        item = (int(match.group("season")), int(match.group("episode")))
        if item in seen:
            continue
        seen.add(item)
        entries.append(
            {
                "season": item[0],
                "episode": item[1],
                "running": len(entries) + 1,
                "title": "",
            }
        )
    return entries


def fetch_fernsehserien(
    name: str, timeout: float
) -> tuple[str, list[dict[str, object]]] | None:
    url = find_series_url(name, timeout)
    if url is None:
        return None
    guide = parse_guide(_get(url + "/episodenguide", timeout))
    return (url, guide) if guide else None


def parse_serienjunkies(html: str) -> list[dict[str, object]]:
    """Episodes from a Serienjunkies season overview page."""
    starts = [match.end() for match in _SJ_EPISODE.finditer(html)]
    entries: list[dict[str, object]] = []
    seen: set[tuple[int, int]] = set()
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(html)
        block = html[start:end]
        code = _SJ_CODE.search(block)
        if code is None:
            continue
        pair = (int(code.group("season")), int(code.group("episode")))
        if pair in seen:
            continue
        seen.add(pair)
        title = ""
        for pattern in (_SJ_TITLE_DE, _SJ_TITLE_EN):
            match = pattern.search(block)
            if match is not None:
                title = _clean_text(match.group("body"))
                if title:
                    break
        entries.append(
            {
                "season": pair[0],
                "episode": pair[1],
                "running": len(entries) + 1,
                "title": title,
            }
        )
        published = _SJ_DATE.search(block)
        if published and (aired := _premiere(*published.groups())):
            entries[-1]["first_aired"] = aired
    return entries


def fetch_serienjunkies(
    name: str, timeout: float
) -> tuple[str, list[dict[str, object]]] | None:
    url = f"{_SJ_SITE}/{slugify(name)}/alle-serien-staffeln.html"
    guide = parse_serienjunkies(_get(url, timeout))
    return (url, guide) if guide else None


def _markdown_text(value: str) -> str:
    value = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", value)
    return _clean_text(value)


def _imdb_series_id(markdown: str, name: str) -> str | None:
    wanted = episode_title_key(name)
    ids = {
        match.group("id") for match in _IMDB_TITLE_LINK.finditer(markdown)
        if wanted and episode_title_key(_markdown_text(match.group("title"))) == wanted
    }
    return next(iter(ids)) if len(ids) == 1 else None


def fetch_imdb(
    name: str, timeout: float
) -> tuple[str, list[dict[str, object]]] | None:
    search = _get(_IMDB_FIND.format(urllib.parse.quote(name)), timeout)
    series_id = _imdb_series_id(search, name)
    if series_id is None:
        return None
    season_base = (
        f"https://r.jina.ai/http://www.imdb.com/title/{series_id}/episodes/?season="
    )
    first = _get(season_base + "1", timeout)
    seasons = sorted(
        {
            int(match.group("number"))
            for match in _IMDB_SEASON_LINK.finditer(first)
            if match.group("id") == series_id
        }
    ) or [1]
    pages: dict[int, str] = {1: first}
    remaining = [season for season in seasons if season != 1]
    if remaining:
        with ThreadPoolExecutor(max_workers=min(6, len(remaining))) as executor:
            for season, page in zip(
                remaining, executor.map(lambda number: _get(season_base + str(number), timeout), remaining)
            ):
                pages[season] = page
    entries: dict[tuple[int, int], dict[str, object]] = {}
    for season in seasons:
        page = pages[season]
        for match in _IMDB_EPISODE.finditer(page):
            if int(match.group("season")) != season:
                continue
            pair = (season, int(match.group("episode")))
            if pair not in entries:
                entry: dict[str, object] = {
                    "season": season, "episode": pair[1],
                    "title": _markdown_text(match.group("title")),
                }
                published = _IMDB_DATE.match(page, match.end())
                if published and (aired := _premiere(published[2], published[1], published[3])):
                    entry["first_aired"] = aired
                entries[pair] = entry
    if not entries:
        return None
    guide = [entries[pair] for pair in sorted(entries)]
    for index, entry in enumerate(guide, 1):
        entry["running"] = index
    return (f"https://www.imdb.com/title/{series_id}/episodes/", guide)


def _parse_vote_count(text: str) -> int | None:
    match = re.search(
        r"(\d+(?:[.,]\d+)?)\s*([KMB])?\s+votes?\b", text, re.IGNORECASE
    )
    if match is None:
        count_match = re.search(r'"ratingCount"\s*:\s*(\d+)', text)
        return int(count_match.group(1)) if count_match else None
    value, suffix = match.group(1), (match.group(2) or "").upper()
    if suffix:
        multiplier = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[suffix]
        return int(round(float(value.replace(",", ".")) * multiplier))
    digits = re.sub(r"[.,](?=\d{3}\b)", "", value)
    digits = digits.replace(".", "").replace(",", "")
    return int(digits) if digits.isdigit() else None


def parse_imdb_rating(markdown: str) -> tuple[float, int | None] | None:
    """Series rating and votes from an IMDb title page (Jina markdown or HTML)."""
    anchor = re.search(r"\bIMDb\s+RATING\b", markdown, re.IGNORECASE)
    segment = markdown[anchor.start():anchor.start() + 600] if anchor else markdown[:2000]
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*/\s*10\b", segment)
    if match is None:
        match = re.search(r'"ratingValue"\s*:\s*(\d+(?:\.\d+)?)', markdown)
        if match is None:
            return None
        rating = float(match.group(1))
        return (rating, _parse_vote_count(markdown)) if 0 < rating <= 10 else None
    try:
        rating = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    if not 0 < rating <= 10:
        return None
    return (rating, _parse_vote_count(segment + markdown[anchor.start() + 600:anchor.start() + 1200]
                                       if anchor else markdown))


@dataclass
class _RatingRun:
    cache: dict
    episodes: Mapping[str, Iterable[str]]


_rating_run: ContextVar[_RatingRun | None] = ContextVar("rating_run", default=None)


@contextmanager
def rating_lookup_run(
    episode_titles: Mapping[str, Iterable[str]] | None = None,
) -> Iterator[None]:
    """Share compact provider results, including misses, for one serial job."""
    token = _rating_run.set(_RatingRun({}, episode_titles or {}))
    try:
        yield
    finally:
        _rating_run.reset(token)


def _once_per_run(fetch):
    @wraps(fetch)
    def lookup(*args, **kwargs):
        run = _rating_run.get()
        if run is None:
            return fetch(*args, **kwargs)
        key = (fetch, args, tuple(kwargs.items()))
        if key not in run.cache:
            run.cache[key] = fetch(*args, **kwargs)
        return run.cache[key]

    return lookup


@dataclass(frozen=True)
class _SeriesHit:
    label: str
    imdb_id: str | None
    year: str = ""
    original: str = ""
    tmdb_id: int | None = None
    maze_id: int | None = None


def _year(value: object) -> str:
    match = re.match(r"(?:19|20)\d{2}\b", str(value))
    return match[0] if match else ""


def _title_and_year(name: str) -> tuple[str, str]:
    match = re.fullmatch(r"(.+?)\s*[\[(]((?:19|20)\d{2})[\])]", name.strip())
    return (match[1], match[2]) if match else (name.strip(), "")


def _tt_id(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"tt\d+", value) else None


def _omdb_rating_from_payload(data: object) -> dict[str, object] | None:
    if not isinstance(data, dict) or data.get("Response") != "True":
        return None
    raw_rating = data.get("imdbRating")
    series_id = data.get("imdbID")
    if raw_rating in (None, "N/A") or not series_id:
        return None
    try:
        rating = float(str(raw_rating).replace(",", "."))
    except ValueError:
        return None
    if not 0 < rating <= 10:
        return None
    votes = None
    raw_votes = str(data.get("imdbVotes") or "").replace(",", "").replace(".", "")
    if raw_votes.isdigit():
        votes = int(raw_votes)
    return {
        "imdb_id": str(series_id),
        "rating": rating,
        "votes": votes,
        "source_url": f"https://www.imdb.com/title/{series_id}/",
    }


def _omdb_get(params: str, timeout: float) -> dict[str, object] | None:
    key = os.getenv("OMDB_API_KEY", "").strip()
    if not key:
        return None
    try:
        data = json.loads(_get(f"https://www.omdbapi.com/?{params}&apikey={key}", timeout))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@_once_per_run
def _omdb_matches(name: str, timeout: float) -> list[_SeriesHit]:
    # The t= endpoint returns one preferred hit even for remakes.
    search = _omdb_get(f"s={urllib.parse.quote(name)}&type=series", timeout)
    entries = search.get("Search") if search else None
    if not isinstance(entries, list):
        return []
    hits = [
        _SeriesHit(str(row["Title"]), _tt_id(row.get("imdbID")), _year(row.get("Year")))
        for row in entries if isinstance(row, dict) and row.get("Title")
        and row.get("Type", "series") == "series"
    ]
    total = str(search.get("totalResults", ""))
    if total.isdigit() and int(total) > len(entries):
        # A partial page cannot establish uniqueness.
        hits.append(_SeriesHit(name, None))
    return hits


def _omdb_rating_by_id(series_id: str, timeout: float) -> dict[str, object] | None:
    data = _omdb_get(f"i={series_id}", timeout)
    if not data or data.get("imdbID") != series_id or data.get("Type", "series") != "series":
        return None
    return _omdb_rating_from_payload(data)


@_once_per_run
def _tmdb_matches(name: str, timeout: float) -> list[_SeriesHit]:
    key = os.getenv("TMDB_API_KEY", "").strip()
    if not key:
        return []
    try:
        data = json.loads(_get(
            "https://api.themoviedb.org/3/search/tv?query="
            + urllib.parse.quote(name) + f"&include_adult=false&api_key={key}",
            timeout,
        ))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return []
    hits = [
        _SeriesHit(
            str(row.get("name") or ""), None, _year(row.get("first_air_date")),
            str(row.get("original_name") or ""), tmdb_id=int(row["id"]),
        )
        for row in data["results"]
        if isinstance(row, dict) and str(row.get("id")).isdigit()
    ]
    if isinstance(data.get("total_pages"), int) and data["total_pages"] > 1:
        hits.append(_SeriesHit(name, None))
    return hits


@_once_per_run
def _tmdb_imdb_id(tmdb_id: int, timeout: float) -> str | None:
    key = os.getenv("TMDB_API_KEY", "").strip()
    try:
        external = json.loads(_get(
            f"https://api.themoviedb.org/3/tv/{tmdb_id}/external_ids?api_key={key}",
            timeout,
        ))
    except (OSError, ValueError):
        return None
    return _tt_id(external.get("imdb_id")) if isinstance(external, dict) else None


def fetch_tv_genres(name: str, timeout: float) -> list[str] | None:
    """TMDB's genre names for a series, by exact TV-search match."""
    key = os.getenv("TMDB_API_KEY", "").strip()
    if not key:
        return None
    title, year = _title_and_year(name)
    ids = {
        hit.tmdb_id for hit in _tmdb_matches(title, timeout)
        if title.casefold() in (hit.label.casefold(), hit.original.casefold())
        and (not year or hit.year == year)
    }
    if len(ids) != 1 or None in ids:
        return None
    tmdb_id = ids.pop()
    try:
        details = json.loads(
            _get(f"https://api.themoviedb.org/3/tv/{tmdb_id}?api_key={key}", timeout)
        )
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None
    entries = details.get("genres") if isinstance(details, dict) else None
    if not isinstance(entries, list):
        return None
    names = [
        str(entry.get("name"))
        for entry in entries
        if isinstance(entry, dict) and entry.get("name")
    ]
    return names or None


@_once_per_run
def _cinemeta_rating(series_id: str, timeout: float) -> dict[str, object] | None:
    """IMDb rating from Cinemeta's meta for a tt id (no vote count there)."""
    try:
        data = json.loads(
            _get(f"https://v3-cinemeta.strem.io/meta/series/{series_id}.json", timeout)
        )
        meta = data.get("meta") if isinstance(data, dict) else None
        if not isinstance(meta, dict) or meta.get("id", series_id) != series_id:
            return None
        if meta.get("type", "series") != "series":
            return None
        rating = float(meta["imdbRating"])
    except (urllib.error.URLError, OSError, TimeoutError, ValueError, KeyError, TypeError):
        return None
    if not 0 < rating <= 10:
        return None
    return {
        "imdb_id": series_id,
        "rating": rating,
        "votes": None,
        "source_url": f"https://www.imdb.com/title/{series_id}/",
    }


@_once_per_run
def _tvmaze_matches(name: str, timeout: float) -> list[_SeriesHit]:
    try:
        results = json.loads(
            _get(
                "https://api.tvmaze.com/search/shows?q="
                + urllib.parse.quote(name),
                timeout,
            )
        )
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return []
    if not isinstance(results, list):
        return []
    matches = []
    for item in results:
        show = item.get("show") if isinstance(item, dict) else None
        if not isinstance(show, dict) or not show.get("name"):
            continue
        external = show.get("externals")
        matches.append(_SeriesHit(
            str(show["name"]),
            _tt_id(external.get("imdb")) if isinstance(external, dict) else None,
            _year(show.get("premiered")),
            maze_id=show.get("id") if isinstance(show.get("id"), int) else None,
        ))
    return matches


@_once_per_run
def _imdb_matches(name: str, timeout: float) -> list[_SeriesHit]:
    try:
        search = _get_imdb(_IMDB_FIND.format(urllib.parse.quote(name)), timeout)
    except (OSError, ValueError):
        return []
    hits = []
    for match in _IMDB_TITLE_LINK.finditer(search):
        title, year = _title_and_year(_markdown_text(match.group("title")))
        if not year:
            suffix = re.match(r"[^)]*\)\s*\(?((?:19|20)\d{2})\b", search[match.end():match.end()+100])
            year = suffix[1] if suffix else ""
        hits.append(_SeriesHit(title, match.group("id"), year))
    return hits


@_once_per_run
def _maze_episode_keys(maze_id: int, timeout: float) -> set[str]:
    try:
        rows = json.loads(_get(f"https://api.tvmaze.com/shows/{maze_id}/episodes", timeout))
    except (OSError, ValueError):
        return set()
    if not isinstance(rows, list):
        return set()
    return {
        episode_title_key(row["name"]) for row in rows
        if isinstance(row, dict) and isinstance(row.get("name"), str)
    }


def _suggestion_match(wanted: str, label: str) -> bool:
    """Close title match for a suggestion: equal, prefix, or mostly shared words."""
    wanted_key = episode_title_key(wanted)
    label_key = episode_title_key(label)
    if not wanted_key or not label_key:
        return False
    if (
        wanted_key == label_key
        or wanted_key.startswith(label_key + " ")
        or label_key.startswith(wanted_key + " ")
    ):
        return True
    wanted_tokens = set(wanted_key.split())
    label_tokens = set(label_key.split())
    if len(wanted_tokens) < 2:
        # A one-word query ("Pass") would otherwise match every title that
        # merely contains the word; exact/prefix matches above are enough.
        return False
    shared = wanted_tokens & label_tokens
    return bool(shared) and len(shared) / min(len(wanted_tokens), len(label_tokens)) >= 0.6


def _name_variants(name: str) -> list[str]:
    """Search-name variants of a series name: full, colon/dash parts, cleaned."""
    cleaned = name.strip()
    values = [cleaned]
    if ":" in cleaned:
        before, after = (part.strip() for part in cleaned.split(":", 1))
        values += [before, after]
    if " - " in cleaned:
        parts = [part.strip() for part in cleaned.split(" - ") if part.strip()]
        if parts:
            values += [parts[0], parts[-1]]
            if len(parts) > 2:
                values.append(" - ".join([parts[0], parts[-1]]))
    without_parens = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip()
    if without_parens:
        values.append(without_parens)
    article = re.sub(r"^(?:der|die|das|ein|eine)\s+", "", cleaned, flags=re.IGNORECASE)
    if article != cleaned:
        values.append(article.strip())
    result: list[str] = []
    for value in values:
        if value and len(value) <= 120 and value.casefold() not in {item.casefold() for item in result}:
            result.append(value)
    return result


@rating_lookup_run()
def rating_title_suggestions(
    name: str,
    timeout: float,
    llm_names: object = (),
) -> list[dict[str, object]]:
    """Manual-lookup candidates when the series name itself finds no IMDb entry.

    Deterministic candidates come from the IMDb find and TVMaze for every
    name variant; ``llm_names`` are chat-model proposals (original/alternate
    titles) resolved the same way. Each candidate carries the ``query`` the
    user can fetch with, its ``label``, a tt id when grounded, and the
    Cinemeta IMDb rating for that tt id when known. Nothing is fetched for
    the series itself here — the user picks a candidate first.
    """
    candidates: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()

    def add(query: str, label: str, imdb_id: str | None, source: str) -> None:
        key = (episode_title_key(query), imdb_id or episode_title_key(label))
        if key in seen or len(candidates) >= 10:
            return
        seen.add(key)
        candidates.append(
            {
                "query": query,
                "label": label,
                "imdb_id": imdb_id,
                "source": source,
                "imdb_rating": None,
                "imdb_votes": None,
            }
        )

    for variant in _name_variants(name):
        for source, fetch in (("imdb", _imdb_matches), ("tvmaze", _tvmaze_matches)):
            for hit in fetch(variant, timeout):
                if _suggestion_match(variant, hit.label):
                    label = f"{hit.label} ({hit.year})" if hit.year else hit.label
                    add(variant, label, hit.imdb_id, source)
    if isinstance(llm_names, (list, tuple)):
        for llm_name in llm_names:
            if not isinstance(llm_name, str) or not llm_name.strip():
                continue
            title = llm_name.strip()[:120]
            ids = {
                hit.imdb_id for hit in _tvmaze_matches(title, timeout)
                if hit.label.casefold() == title.casefold()
            }
            add(title, title, ids.pop() if len(ids) == 1 else None, "llm")

    candidates.sort(
        key=lambda item: (
            0 if episode_title_key(str(item["query"])) == episode_title_key(str(item["label"])) else 1,
            0 if item.get("imdb_id") else 1,
        )
    )
    for candidate in candidates:
        imdb_id = candidate.get("imdb_id")
        if imdb_id:
            rated = _cinemeta_rating(str(imdb_id), timeout)
            if rated is not None:
                candidate["imdb_rating"] = rated["rating"]
                candidate["imdb_votes"] = rated["votes"]
    return candidates


def _imdb_page_rating(series_id: str, timeout: float) -> tuple[float, int | None] | None:
    try:
        page = _get_imdb(
            f"https://r.jina.ai/http://www.imdb.com/title/{series_id}/", timeout
        )
        return parse_imdb_rating(page)
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return None


@_once_per_run
def _fetch_votes_by_imdb_id(series_id: str, timeout: float) -> int | None:
    by_omdb = _omdb_rating_by_id(series_id, timeout)
    if by_omdb is not None and by_omdb["votes"] is not None:
        return int(by_omdb["votes"])
    parsed = _imdb_page_rating(series_id, timeout)
    return parsed[1] if parsed else None


@_once_per_run
def fetch_rating_by_imdb_id(
    series_id: str, timeout: float
) -> dict[str, object] | None:
    """One series' IMDb rating by tt id: OMDB first (when keyed), then the
    IMDb page, then Cinemeta."""
    if not _tt_id(series_id):
        return None
    by_omdb = _omdb_rating_by_id(series_id, timeout)
    if by_omdb is not None:
        return by_omdb
    parsed = _imdb_page_rating(series_id, timeout)
    if parsed is not None:
        rating, votes = parsed
        return {
            "imdb_id": series_id,
            "rating": rating,
            "votes": votes,
            "source_url": f"https://www.imdb.com/title/{series_id}/",
        }
    return _cinemeta_rating(series_id, timeout)


def _resolve_rating_id(
    name: str, timeout: float, variants: Iterable[str], episode_titles: Iterable[str],
) -> str | None:
    """Search terms discover candidates; only the library identity verifies them."""
    title, year = _title_and_year(name)
    wanted = title.casefold()
    if not wanted:
        return None
    years: dict[str, set[str]] = {}
    maze: dict[str, int] = {}
    alternatives: set[str] = set()
    for query in dict.fromkeys([title, *variants]):
        for search in (_omdb_matches, _tmdb_matches, _imdb_matches, _tvmaze_matches):
            for hit in search(query, timeout):
                if year and hit.year and year != hit.year:
                    continue
                labels = (hit.label.casefold(), hit.original.casefold())
                if hit.maze_id and hit.imdb_id:
                    maze[hit.imdb_id] = hit.maze_id
                if wanted not in labels:
                    if query.casefold() in labels and hit.maze_id and hit.imdb_id:
                        if not year or hit.year == year:
                            alternatives.add(hit.imdb_id)
                    continue
                imdb_id = _tmdb_imdb_id(hit.tmdb_id, timeout) if hit.tmdb_id else hit.imdb_id
                if not imdb_id:
                    # An ungrounded homonym or truncated page prevents proof.
                    return None
                years.setdefault(imdb_id, set()).add(hit.year)
            if query == title and year and len(years) == 1:
                series_id = next(iter(years))
                if year in years[series_id]:
                    return series_id
        # A looser search must not erase ambiguity in the original result.
        # If direct lookup failed, compare *all* alternate search terms.
        if query == title and years:
            break

    if len(years) == 1:
        series_id = next(iter(years))
        return series_id if not year or year in years[series_id] else None

    # A translated title can be corroborated by the actual recording titles.
    # Require two distinct non-generic episodes, and compare every homonym.
    possible = set(years) or alternatives
    if not possible or not possible.issubset(maze):
        return None
    local = {
        key for text in episode_titles if (key := episode_title_key(text))
        and not re.fullmatch(r"(?:pilot|(?:episode|folge|teil) ?\d+|\d+)", key)
    }
    if len(local) < 2:
        return None
    verified = []
    for series_id in possible:
        remote = _maze_episode_keys(maze[series_id], timeout)
        if not remote:
            return None
        if len(local.intersection(remote)) >= 2:
            if not year or not years or year in years[series_id]:
                verified.append(series_id)
    return verified[0] if len(verified) == 1 else None


def fetch_imdb_rating(
    name: str,
    timeout: float,
    *,
    variants: Iterable[str] = (),
    episode_titles: Iterable[str] = (),
) -> dict[str, object] | None:
    """Rate only a verified series identity, never a preferred search hit."""
    series_id = _resolve_rating_id(name, timeout, variants, episode_titles)
    return fetch_rating_by_imdb_id(series_id, timeout) if series_id else None


def _has_season_info(entries: list[dict[str, object]]) -> bool:
    for entry in entries:
        try:
            if int(entry["season"]) > 0:
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


# Sources are tried in order until one returns episodes. Each takes
# (name, timeout) and returns (source_url, guide) or None. Adding another site
# is one entry here plus its fetch function; the caller keeps probing.
# Known candidates and their shapes (documented for the next implementation):
#   epguides.com       - /{Name}/, plain "S01E02" text (parse_generic)
#   episodecalendar.com - /en/tv-show/{slug}, JSON-LD, may block bots
#   seriesgraph.com    - embedded data with season/episode fields
#   Google knowledge panel - "[series] Episoden", not reliably scrapeable
SOURCES = (
    ("fernsehserien.de", fetch_fernsehserien),
    ("serienjunkies.de", fetch_serienjunkies),
    ("imdb.com", fetch_imdb),
)

# A cached guide is refreshed on its next view after this interval, so new
# seasons eventually appear without a manual database edit.
GUIDE_REFRESH_SECONDS = 7 * 24 * 60 * 60


def _guide_title(tag: str, body: str) -> str:
    named = _ITEMPROP_NAME.search(body)
    if named is not None:
        title = _clean_text(named.group("title"))
        if title:
            return title
    attribute = _TAG_TITLE.search(tag)
    if attribute is None:
        return ""
    title = _clean_text(attribute.group("title"))
    title = re.sub(r"^\d+(?:[.,]\d+)?(?:\s+|$)", "", title).strip()
    return title


def parse_guide(html: str) -> list[dict[str, object]]:
    """Episodes in running-number order, with their titles when published."""
    entries: list[dict[str, object]] = []
    by_pair: dict[tuple[int, int], dict[str, object]] = {}
    for match in _EPISODE_ROW.finditer(html):
        season = match.group("season")
        pair = (
            int(season) if season is not None else 0,
            int(match.group("episode")),
        )
        body = match.group("body")
        title = _guide_title(match.group("tag"), body)
        if pair in by_pair:
            if not by_pair[pair]["title"] and title:
                by_pair[pair]["title"] = title
            continue
        entry = {
            "season": pair[0],
            "episode": pair[1],
            "running": len(entries) + 1,
            "title": title,
        }
        # The original premiere follows the German one. Domestic shows often
        # only have the German cell. Later specials can reuse regular numbers.
        for cell in _GUIDE_DATE_CELL.finditer(body):
            if aired := _premiere(*cell.groups()):
                entry["first_aired"] = aired
        by_pair[pair] = entry
        entries.append(entry)
    # Seasonless URLs encode absolute numbers, even across gaps. In mixed
    # guides, specials must not overwrite earlier seasons' running numbers.
    if not _has_season_info(entries):
        for entry in entries:
            entry["running"] = entry["episode"]
    return entries


@dataclass(frozen=True)
class EpisodeGuide:
    """A cached guide, resolved by episode title first and running number second."""

    entries: tuple[dict[str, object], ...]
    by_running: Mapping[int, tuple[int, int]]
    by_title: Mapping[str, tuple[tuple[int, int], ...]]
    needs_refresh: bool = False
    fetched_at: float | None = None

    @classmethod
    def from_entries(
        cls,
        raw: object,
        *,
        needs_refresh: bool = False,
        fetched_at: float | None = None,
    ) -> "EpisodeGuide | None":
        if not isinstance(raw, list):
            return None
        entries: list[dict[str, object]] = []
        by_running: dict[int, tuple[int, int]] = {}
        titles: dict[str, list[tuple[int, int]]] = {}
        for index, item in enumerate(raw, 1):
            if not isinstance(item, dict):
                continue
            try:
                season = int(item["season"])
                episode = int(item["episode"])
                running_value = item.get("running")
                running = int(running_value) if running_value is not None else index
            except (KeyError, TypeError, ValueError):
                continue
            entries.append(item)
            pair = (season, episode)
            by_running[running] = pair
            title = item.get("title")
            if isinstance(title, str):
                key = episode_title_key(title)
                if key:
                    bucket = titles.setdefault(key, [])
                    if pair not in bucket:
                        bucket.append(pair)
        if not entries:
            return None
        return cls(
            entries=tuple(entries),
            by_running=by_running,
            by_title={key: tuple(pairs) for key, pairs in titles.items()},
            needs_refresh=needs_refresh,
            fetched_at=fetched_at,
        )

    def lookup(
        self, *, title: str | None = None, number: int | None = None
    ) -> tuple[int, int] | None:
        if title:
            keys = _title_lookup_keys(title)
            for key in keys:
                candidates = self.by_title.get(key)
                if not candidates:
                    continue
                if len(candidates) == 1:
                    return candidates[0]
                if number is not None:
                    running_pair = self.by_running.get(number)
                    if running_pair in candidates:
                        return running_pair
                return candidates[0]
            combined = re.match(
                r"^(?P<base>.+?)\s+teil\s+\d+\s*(?:&|und|bis|/|-)\s*\d+\s*$",
                title.strip(),
                re.IGNORECASE,
            )
            if combined is not None:
                base = episode_title_key(combined.group("base"))
                pairs: list[tuple[int, int]] = []
                if base:
                    for entry in self.entries:
                        raw_title = entry.get("title")
                        if not isinstance(raw_title, str):
                            continue
                        entry_key = episode_title_key(raw_title)
                        if entry_key == base:
                            pass
                        elif entry_key.startswith(base + " "):
                            rest = entry_key[len(base) + 1 :]
                            if not re.fullmatch(r"(?:teil\s*)?\d+", rest):
                                continue
                        else:
                            continue
                        try:
                            pair = (int(entry["season"]), int(entry["episode"]))
                        except (KeyError, TypeError, ValueError):
                            continue
                        if pair not in pairs:
                            pairs.append(pair)
                if len(pairs) == 1:
                    return pairs[0]
            for key in keys:
                article_key = _without_article(key)
                if not article_key:
                    continue
                pairs = []
                for entry in self.entries:
                    raw_title = entry.get("title")
                    if not isinstance(raw_title, str):
                        continue
                    if _without_article(episode_title_key(raw_title)) != article_key:
                        continue
                    try:
                        pair = (int(entry["season"]), int(entry["episode"]))
                    except (KeyError, TypeError, ValueError):
                        continue
                    if pair not in pairs:
                        pairs.append(pair)
                if len(pairs) == 1:
                    return pairs[0]
        if number is not None:
            return self.by_running.get(number)
        return None


class SeriesEpisodeCatalog:
    """Persistent episode-title and running-number guide cache, one row per series."""

    def __init__(self, db_path: Path, timeout: float = 8.0) -> None:
        self.path = Path(db_path)
        self.timeout = timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: set[str] = set()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS series_episode_guide (
                    series_key TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    source_url TEXT,
                    episodes_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    season_checked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(series_episode_guide)"
                ).fetchall()
            }
            if "season_checked" not in columns:
                connection.execute(
                    "ALTER TABLE series_episode_guide "
                    "ADD COLUMN season_checked INTEGER NOT NULL DEFAULT 0"
                )
            connection.commit()

    def get(self, series_key: str) -> EpisodeGuide | None:
        with sqlite3.connect(self.path) as connection:
            row = connection.execute(
                "SELECT episodes_json, season_checked, fetched_at "
                "FROM series_episode_guide WHERE series_key = ?",
                (series_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            raw = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        if not isinstance(raw, list):
            return None
        try:
            fetched_at = float(row[2])
        except (TypeError, ValueError):
            fetched_at = None
        needs_refresh = any(
            not isinstance(item, dict) or "title" not in item or "first_aired" not in item
            for item in raw
        )
        if not needs_refresh and not _has_season_info(raw) and not bool(row[1]):
            needs_refresh = True
        if (
            not needs_refresh
            and fetched_at is not None
            and time.time() - fetched_at >= GUIDE_REFRESH_SECONDS
        ):
            needs_refresh = True
        return EpisodeGuide.from_entries(
            raw, needs_refresh=needs_refresh, fetched_at=fetched_at
        )

    def is_pending(self, series_key: str) -> bool:
        return series_key in self._pending

    def ensure(self, series_key: str, name: str, *, force: bool = False) -> bool:
        """Fetch and store once. Returns True if a fetch was started now.

        `force` skips the cache check for the explicit refresh button; a
        pending fetch is still not started twice.
        """
        if not series_key or not name:
            return False
        existing = self.get(series_key)
        if not force and existing is not None and not existing.needs_refresh:
            return False
        with self._lock:
            if series_key in self._pending:
                return False
            self._pending.add(series_key)
        try:
            selected: tuple[str, list[dict[str, object]]] | None = None
            fallback: tuple[str, list[dict[str, object]]] | None = None
            for _source_name, fetch in SOURCES:
                try:
                    found = fetch(name, self.timeout)
                except (urllib.error.URLError, OSError, TimeoutError, ValueError):
                    continue
                if not found or not found[1]:
                    continue
                if any(item.get("first_aired") for item in found[1]) or _has_season_info(found[1]):
                    selected = found
                    break
                if fallback is None:
                    fallback = found
            found = selected or fallback
            if found is None:
                return False
            url, guide = found
            if (existing and any(item.get("first_aired") for item in existing.entries)
                    and not any(item.get("first_aired") for item in guide)):
                return False
            # Explicit null distinguishes a checked, unknown premiere from a
            # legacy guide that predates date extraction.
            for item in guide:
                item.setdefault("first_aired", None)
            with self._write_lock, sqlite3.connect(self.path) as connection:
                connection.execute(
                    """
                    INSERT INTO series_episode_guide
                        (series_key, name, source_url, episodes_json, fetched_at, season_checked)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(series_key) DO UPDATE SET
                        name = excluded.name,
                        source_url = excluded.source_url,
                        episodes_json = excluded.episodes_json,
                        fetched_at = excluded.fetched_at,
                        season_checked = excluded.season_checked
                    """,
                    (
                        series_key,
                        name,
                        url,
                        json.dumps(guide, ensure_ascii=False),
                        time.time(),
                        1,
                    ),
                )
                connection.commit()
            return True
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return False
        finally:
            with self._lock:
                self._pending.discard(series_key)


class SeriesRatingCatalog:
    """On-demand IMDb rating per series, cached once in the metadata database.

    Only series the user explicitly fetches get a row; the catalog endpoint
    therefore never triggers a network call for the thousands of series the
    user never asked about.
    """

    def __init__(self, db_path: Path, timeout: float = 8.0) -> None:
        self.path = Path(db_path)
        self.timeout = timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS series_imdb_rating (
                    series_key TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL,
                    imdb_id TEXT,
                    rating REAL NOT NULL,
                    votes INTEGER,
                    source_url TEXT,
                    fetched_at REAL NOT NULL
                )
                """
            )
            connection.commit()

    @staticmethod
    def _row_to_dict(row: tuple) -> dict[str, object]:
        return {
            "imdb_id": row[0],
            "imdb_rating": float(row[1]),
            "imdb_votes": int(row[2]) if row[2] is not None else None,
            "source_url": row[3],
            "fetched_at": float(row[4]),
        }

    def get(self, series_key: str) -> dict[str, object] | None:
        if not series_key:
            return None
        with sqlite3.connect(self.path) as connection:
            row = connection.execute(
                "SELECT imdb_id, rating, votes, source_url, fetched_at "
                "FROM series_imdb_rating WHERE series_key = ?",
                (series_key,),
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def all(self) -> dict[str, dict[str, object]]:
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                "SELECT series_key, imdb_id, rating, votes, source_url, fetched_at "
                "FROM series_imdb_rating"
            ).fetchall()
        return {
            str(key): self._row_to_dict((imdb_id, rating, votes, source_url, fetched_at))
            for key, imdb_id, rating, votes, source_url, fetched_at in rows
        }

    def missing_vote_candidates(self) -> list[tuple[str, str, str]]:
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                "SELECT series_key, name, imdb_id FROM series_imdb_rating "
                "WHERE votes IS NULL AND imdb_id IS NOT NULL ORDER BY series_key"
            )
            return [(key, name, imdb_id) for key, name, imdb_id in rows if _tt_id(imdb_id)]

    def fill_missing_votes(self, series_key: str, imdb_id: str) -> bool:
        """Fill only the vote count if the cached identity still matches."""
        if not _tt_id(imdb_id):
            return False
        votes = _fetch_votes_by_imdb_id(imdb_id, self.timeout)
        if votes is None:
            return False
        with self._lock, sqlite3.connect(self.path) as connection:
            updated = connection.execute(
                "UPDATE series_imdb_rating SET votes = ? "
                "WHERE series_key = ? AND imdb_id = ? AND votes IS NULL",
                (votes, series_key, imdb_id),
            )
            return updated.rowcount == 1

    def put(
        self,
        series_key: str,
        name: str,
        *,
        imdb_id: str | None,
        rating: float,
        votes: int | None,
        source_url: str | None,
    ) -> dict[str, object]:
        fetched_at = time.time()
        with self._lock, sqlite3.connect(self.path) as connection:
            connection.execute(
                """
                INSERT INTO series_imdb_rating
                    (series_key, name, imdb_id, rating, votes, source_url, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_key) DO UPDATE SET
                    name = excluded.name,
                    imdb_id = excluded.imdb_id,
                    rating = excluded.rating,
                    votes = excluded.votes,
                    source_url = excluded.source_url,
                    fetched_at = excluded.fetched_at
                """,
                (series_key, name, imdb_id, float(rating), votes, source_url, fetched_at),
            )
            connection.commit()
        return {
            "imdb_id": imdb_id,
            "imdb_rating": float(rating),
            "imdb_votes": votes,
            "source_url": source_url,
            "fetched_at": fetched_at,
        }

    def fetch_and_store(
        self,
        series_key: str,
        name: str,
        query_name: str | None = None,
        imdb_id: str | None = None,
    ) -> dict[str, object] | None:
        """Return the cached rating, or fetch it from IMDb once and cache it.

        ``query_name`` is the manually entered/suggested name to search under
        instead of the series name; ``imdb_id`` (``tt…``) skips the search.
        The result is always cached under the series' own key and name.
        """
        return self._fetch_verified(series_key, name, (), query_name, imdb_id)

    def fetch_and_store_with_candidates(
        self, series_key: str, name: str
    ) -> dict[str, object] | None:
        """Try deterministic variants without previewing or rating suggestions."""
        return self._fetch_verified(series_key, name, _name_variants(name))

    def fetch_and_store_with_titles(
        self, series_key: str, name: str, titles: object
    ) -> dict[str, object] | None:
        """LLM proposals are search terms, never assertions of identity."""
        if not isinstance(titles, (list, tuple)):
            return None
        variants = [title.strip() for title in titles[:4] if isinstance(title, str) and title.strip()]
        if not variants:
            return None
        # The second phase may add evidence, not discard competing first-phase hits.
        return self._fetch_verified(series_key, name, [*_name_variants(name), *variants])

    def _fetch_verified(
        self, series_key: str, name: str, variants: Iterable[str],
        query_name: str | None = None, imdb_id: str | None = None,
    ) -> dict[str, object] | None:
        if not series_key or not name:
            return None
        cached = self.get(series_key)
        if cached is not None:
            return cached
        run = _rating_run.get()
        episodes = run.episodes.get(series_key, ()) if run else ()
        if imdb_id:
            found = fetch_rating_by_imdb_id(imdb_id, self.timeout)
        elif query_name or not (variants or episodes):
            found = fetch_imdb_rating(query_name or name, self.timeout)
        else:
            found = fetch_imdb_rating(
                name, self.timeout, variants=variants, episode_titles=episodes
            )
        return self._store_found(series_key, name, found) if found else None

    def _store_found(
        self, series_key: str, name: str, found: Mapping[str, object]
    ) -> dict[str, object]:
        return self.put(
            series_key,
            name,
            imdb_id=str(found["imdb_id"]) if found.get("imdb_id") else None,
            rating=float(found["rating"]),
            votes=int(found["votes"]) if found.get("votes") is not None else None,
            source_url=str(found["source_url"]) if found.get("source_url") else None,
        )
