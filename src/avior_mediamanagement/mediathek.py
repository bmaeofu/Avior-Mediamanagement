"""Allow-listed bridge to the MediathekViewWeb query API.

The browser must not call the container directly: the browser is on HTTPS, the
container speaks HTTP inside the compose network. This module also keeps the
Everything-style terms the Avior search uses separate from the MVW query
grammar, and post-filters exclusions MVW cannot express.
"""

from __future__ import annotations
from collections.abc import Sequence
from datetime import datetime, timezone
import re

from movie_metadata.avior_naming import duplicate_key, name_without_tier
from typing import Any

import httpx

from . import mediathek_taxonomy as taxonomy
from .procedures import _query_terms

ALL_FIELDS = ("channel", "topic", "title", "description")
TAXONOMY_FIELDS = ("topic", "title", "description")
SORT_FIELDS = {
    "name": "title",
    "channel": "channel",
    "topic": "topic",
    "recorded": "timestamp",
    "length": "duration",
}
FIELD_PREFIXES = {
    "channel:": ("channel",),
    "topic:": ("topic",),
    "title:": ("title",),
    "description:": ("description",),
    "desc:": ("description",),
}
IGNORED_PREFIXES = ("path:", "dm:", "ext:", "series:")
# Hard ceiling on how many upstream entries one search may pull in. MVW caps
# a single request at 1000 rows; this is the total budget across all pages
# so a broad query can never load unbounded data into memory.
MAX_CANDIDATES = 10_000


class MediathekError(RuntimeError):
    """The MVW service answered with an error or an unusable body."""


def translate_query(query: str, max_chars: int = 200) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Return MVW queries, local exclusions and terms MVW cannot evaluate."""
    text = (query or "").strip()
    warnings: list[str] = []
    if len(text) > max_chars:
        text = text[:max_chars]
        warnings.append("query truncated")

    queries: list[dict[str, Any]] = []
    excludes: list[str] = []
    for term in _query_terms(text):
        raw = term.strip()
        if not raw or raw == "|":
            continue
        negate = raw.startswith("!")
        body = raw[1:] if negate else raw
        lowered = body.casefold()

        if lowered.startswith(IGNORED_PREFIXES):
            warnings.append(body)
            continue

        field = next(
            (fields for prefix, fields in FIELD_PREFIXES.items() if lowered.startswith(prefix)),
            None,
        )
        if field is not None:
            value = body.split(":", 1)[1].strip()
            if value:
                if negate:
                    excludes.append({"fields": list(field), "query": value.casefold()})
                else:
                    queries.append({"fields": list(field), "query": value})
            continue

        alternatives = [part.strip() for part in body.split("|") if part.strip()]
        if negate and len(alternatives) > 1:
            excludes.append({"fields": list(ALL_FIELDS), "query": alternatives[0].casefold()})
            for value in alternatives[1:]:
                queries.append({"fields": list(ALL_FIELDS), "query": value})
            continue
        if negate:
            excludes.extend(
                {"fields": list(ALL_FIELDS), "query": alternative.casefold()}
                for alternative in alternatives
            )
            continue
        for value in alternatives:
            queries.append({"fields": list(ALL_FIELDS), "query": value})
    return queries, excludes, warnings


def build_mediathek_queries(
    query: str,
    *,
    channel: str | None = None,
    topic: str | None = None,
    genre: str | None = None,
    program_type: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Combine the free-text query with the view's channel and topic filters.

    MVW combines entries in ``queries`` with AND. The channel and topic lists
    of the Mediathek view are exact sender/thema values, so they become
    one-field queries in the same payload as the Everything-style terms.
    """
    queries, excludes, warnings = translate_query(query)
    for field, value in (("channel", channel), ("topic", topic)):
        text = (value or "").strip()
        if not text:
            continue
        entry = {"fields": [field], "query": text}
        if entry not in queries:
            queries.append(entry)
    # MVW combines entries with different field sets with AND and entries
    # sharing a field set with OR. The fixed genre/type aliases therefore form
    # one OR-group over topic/title/description; a selected channel, topic or
    # free-text query stays in its own group and still narrows the result.
    for term in taxonomy.search_terms(genre=genre, program_type=program_type):
        entry = {"fields": list(TAXONOMY_FIELDS), "query": term}
        if entry not in queries:
            queries.append(entry)
    return queries, excludes, warnings


def filter_and_sort_imdb(
    rows: Sequence[dict[str, Any]],
    *,
    min_rating: float | None = None,
    max_rating: float | None = None,
    sort: str = "recorded-desc",
    offset: int = 0,
    limit: int = 100,
) -> tuple[list[dict[str, Any]], int]:
    """Filter and sort by the library IMDb rating, then return count and page."""
    selected = list(rows)
    if min_rating is not None or max_rating is not None:
        selected = [
            row
            for row in selected
            if row.get("imdb_rating") is not None
            and (min_rating is None or row["imdb_rating"] >= min_rating)
            and (max_rating is None or row["imdb_rating"] <= max_rating)
        ]
    if sort.partition("-")[0] == "imdb":
        descending = sort.endswith("-desc")
        selected.sort(
            key=lambda row: (
                row.get("imdb_rating") is None,
                -(row["imdb_rating"] or 0.0)
                if descending
                else (row["imdb_rating"] or 0.0),
            )
        )
    start = max(0, int(offset))
    return selected[start : start + max(1, int(limit))], len(selected)


def _sort_parts(sort: str) -> tuple[str, str]:
    field, _, direction = sort.partition("-")
    return SORT_FIELDS.get(field, "timestamp"), "desc" if direction == "desc" else "asc"


_GENRE_SUFFIX = re.compile(
    r"\s+-\s+[^-\n]*?(?:spielfilm|fernsehfilm|thriller|krimi|komödie|komoedie|"
    r"drama|liebesfilm|abenteuerfilm|animation|dokumentation|doku|horror|"
    r"western|musical|biografie)\b[^-\n]*$",
    re.IGNORECASE,
)


def imdb_title_candidates(title: str) -> list[str]:
    """Duplicate keys a Mediathek title may answer to in the library index.

    Mediathek names carry suffixes the Avior file name drops: a trailing
    variant in parentheses ("(Audiodeskription)") and " - Spielfilm, USA
    2016". Each cleaned form is a candidate; the caller tries them in order.
    """
    cleaned = (title or "").strip()
    for _ in range(2):
        cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip()
    without_genre = _GENRE_SUFFIX.sub("", cleaned).strip()
    keys: list[str] = []
    for variant in (title or "", cleaned, without_genre):
        if not variant:
            continue
        key = duplicate_key(name_without_tier(variant), ())
        if key and key not in keys:
            keys.append(key)
    return keys


def attach_imdb_ratings(
    rows: list[dict[str, Any]], ratings_by_key: dict[str, tuple[float, int | None]]
) -> list[dict[str, Any]]:
    """Fill imdb_rating/imdb_votes from the library index where a title matches."""
    for row in rows:
        hit: tuple[float, int | None] | None = None
        for candidate in imdb_title_candidates(str(row.get("title") or row.get("name") or "")):
            if candidate in ratings_by_key:
                hit = ratings_by_key[candidate]
                break
        row["imdb_rating"] = hit[0] if hit else None
        row["imdb_votes"] = hit[1] if hit else None
    return rows


def _excluded(item: dict[str, Any], excludes: Sequence[Any]) -> bool:
    """Apply local negations, honoring the field a ``!term`` was scoped to."""
    for exclude in excludes:
        if isinstance(exclude, dict):
            fields = tuple(exclude.get("fields") or ALL_FIELDS)
            needle = str(exclude.get("query") or "").casefold()
        else:
            fields, needle = ALL_FIELDS, str(exclude).casefold()
        if needle and any(
            needle in str(item.get(field) or "").casefold() for field in fields
        ):
            return True
    return False


def normalize_result(
    payload: dict[str, Any], excludes: Sequence[Any] = ()
) -> dict[str, Any]:
    """Map an MVW response to the fields the overview table already understands."""
    error = payload.get("err")
    if error:
        raise MediathekError("; ".join(str(part) for part in error))
    result = payload.get("result") or {}
    rows: list[dict[str, Any]] = []
    for item in result.get("results") or []:
        if _excluded(item, excludes):
            continue
        timestamp = item.get("timestamp")
        duration = item.get("duration")
        recorded_at: str | None = None
        if timestamp:
            try:
                recorded_at = datetime.fromtimestamp(
                    float(timestamp), tz=timezone.utc
                ).isoformat()
            except (OSError, OverflowError, ValueError):
                # MVW carries a few corrupt pre-1970 / out-of-range timestamps;
                # they must not abort a page (Windows rejects negative epochs).
                recorded_at = None
        channel = str(item.get("channel") or "")
        hd = str(item.get("url_video_hd") or "")
        std = str(item.get("url_video") or "")
        low = str(item.get("url_video_low") or "")
        cc = str(item.get("url_subtitle") or "")
        rows.append(
            {
                "id": str(item.get("id") or item.get("url_website") or ""),
                "name": str(item.get("title") or item.get("topic") or ""),
                "channel": channel,
                "topic": str(item.get("topic") or ""),
                "title": str(item.get("title") or ""),
                "description": str(item.get("description") or ""),
                "recorded_at": recorded_at,
                "duration_minutes": (
                    max(1, round(float(duration) / 60)) if duration else None
                ),
                "quality": "HD" if hd else "SD" if (std or low) else "",
                "url": str(hd or std or low or item.get("url_website") or ""),
                "url_website": str(item.get("url_website") or ""),
                "url_hd": hd,
                "url_sd": std,
                "url_lq": low,
                "url_cc": cc,
                "imdb_rating": None,
                "imdb_votes": None,
            }
        )
    info = result.get("queryInfo") or {}
    taxonomy.attach_rows(rows)
    return {
        "rows": rows,
        "total": int(info.get("totalResults") or 0),
        "returned": len(rows),
        "query_info": info,
    }



async def fetch_mediathek_options(
    base_url: str,
    kind: str,
    *,
    channel: str | None = None,
    transport: httpx.AsyncTransport | None = None,
) -> list[str]:
    """Return MVW channels or topics for the filter dropdowns."""
    if kind not in {"channels", "topics"}:
        raise ValueError(f"unsupported MVW option list: {kind}")
    params = {"channel": channel} if channel and kind == "topics" else None
    async with httpx.AsyncClient(
        base_url=base_url, timeout=10.0, trust_env=False, transport=transport
    ) as client:
        response = await client.get(f"/api/{kind}", params=params)
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise MediathekError(str(payload["error"]))
    return [str(value) for value in payload.get(kind) or [] if str(value).strip()]

async def search_mediathek(
    base_url: str,
    query: str,
    *,
    sort: str = "recorded-desc",
    limit: int = 100,
    offset: int = 0,
    min_minutes: float | None = None,
    max_minutes: float | None = None,
    future: bool = False,
    channel: str | None = None,
    topic: str | None = None,
    genre: str | None = None,
    program_type: str | None = None,
    transport: httpx.AsyncTransport | None = None,
) -> dict[str, Any]:
    """Query MVW with only allow-listed fields and bounded pagination.

    MVW caps one page at 1000 rows. When a caller needs the larger candidate
    set used by local filtering, this loops over pages in 1000-row steps.
    """
    queries, excludes, warnings = build_mediathek_queries(
        query,
        channel=channel,
        topic=topic,
        genre=genre,
        program_type=program_type,
    )
    sort_by, sort_order = _sort_parts(sort)
    requested_limit = max(1, min(MAX_CANDIDATES, int(limit)))
    start_offset = max(0, min(100_000, int(offset)))
    payload: dict[str, Any] = {
        "queries": queries,
        "sortBy": sort_by,
        "sortOrder": sort_order,
        "future": future,
    }
    if min_minutes is not None:
        payload["duration_min"] = max(0, int(min_minutes)) * 60
    if max_minutes is not None:
        payload["duration_max"] = max(0, int(max_minutes)) * 60

    # Local negations invalidate upstream paging: MVW's offsets and totals
    # count pre-exclusion rows. With exclusions present the full bounded
    # candidate set is fetched from offset 0 first, the exclusions run over
    # it, and only then is the caller's page cut from the filtered rows.
    if excludes:
        fetch_offset = 0
        remaining = MAX_CANDIDATES
    else:
        fetch_offset = start_offset
        remaining = requested_limit

    rows: list[dict[str, Any]] = []
    total = 0
    query_info: dict[str, Any] = {}
    first = True
    short_page = False
    reached_total = False
    async with httpx.AsyncClient(
        base_url=base_url, timeout=10.0, trust_env=False, transport=transport
    ) as client:
        while remaining > 0:
            page_size = min(1000, remaining)
            page_payload = {**payload, "offset": fetch_offset, "size": page_size}
            response = await client.post("/api/query", json=page_payload)
            if response.status_code == 503:
                raise MediathekError("MediathekViewWeb is indexing; please retry")
            response.raise_for_status()
            body = response.json()
            page = normalize_result(body, excludes)
            if first:
                total = page["total"]
                query_info = page["query_info"]
                first = False
            rows.extend(page["rows"])
            raw_results = ((body.get("result") or {}).get("results")) or []
            raw_count = len(raw_results)
            fetch_offset += raw_count
            if raw_count < page_size or raw_count == 0:
                # The upstream pool is exhausted (a short page is MVW's own
                # end signal, even when the announced total disagrees).
                short_page = True
                break
            remaining -= raw_count
            if total and fetch_offset >= total:
                reached_total = True
                break

    total_exact = True
    if short_page and fetch_offset < total:
        total_exact = False
        warnings.append("result incomplete: upstream delivered fewer entries than announced")
    elif not short_page and not reached_total and (excludes or requested_limit >= MAX_CANDIDATES):
        total_exact = False
        warnings.append(f"result incomplete: candidate set stopped at the {MAX_CANDIDATES:,} entry cap")
    if excludes:
        total = len(rows)
        rows = rows[start_offset : start_offset + requested_limit]
    return {
        "rows": rows,
        "total": total,
        "total_exact": total_exact,
        "returned": len(rows),
        "query_info": query_info,
        "warnings": warnings,
        "sort": sort,
        "limit": requested_limit,
        "offset": start_offset,
    }
