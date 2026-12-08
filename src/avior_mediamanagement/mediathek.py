"""Allow-listed bridge to the MediathekViewWeb query API.

The browser must not call the container directly: the browser is on HTTPS, the
container speaks HTTP inside the compose network. This module also keeps the
Everything-style terms the Avior search uses separate from the MVW query
grammar, and post-filters exclusions MVW cannot express.
"""

from __future__ import annotations
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import httpx

from .procedures import _query_terms

ALL_FIELDS = ("channel", "topic", "title", "description")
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
                    excludes.append(value.casefold())
                else:
                    queries.append({"fields": list(field), "query": value})
            continue

        alternatives = [part.strip() for part in body.split("|") if part.strip()]
        if negate and len(alternatives) > 1:
            excludes.append(alternatives[0].casefold())
            for value in alternatives[1:]:
                queries.append({"fields": list(ALL_FIELDS), "query": value})
            continue
        if negate:
            excludes.extend(alternative.casefold() for alternative in alternatives)
            continue
        for value in alternatives:
            queries.append({"fields": list(ALL_FIELDS), "query": value})
    return queries, excludes, warnings


def _sort_parts(sort: str) -> tuple[str, str]:
    field, _, direction = sort.partition("-")
    return SORT_FIELDS.get(field, "timestamp"), "desc" if direction == "desc" else "asc"


def normalize_result(payload: dict[str, Any], excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Map an MVW response to the fields the overview table already understands."""
    error = payload.get("err")
    if error:
        raise MediathekError("; ".join(str(part) for part in error))
    result = payload.get("result") or {}
    rows: list[dict[str, Any]] = []
    for item in result.get("results") or []:
        texts = " ".join(
            str(item.get(field) or "") for field in ("channel", "topic", "title", "description")
        ).casefold()
        if any(exclude.casefold() in texts for exclude in excludes):
            continue
        timestamp = item.get("timestamp")
        duration = item.get("duration")
        hd = item.get("url_video_hd")
        sd = item.get("url_video_low")
        rows.append(
            {
                "id": str(item.get("id") or item.get("url_website") or ""),
                "name": str(item.get("title") or item.get("topic") or ""),
                "channel": str(item.get("channel") or ""),
                "topic": str(item.get("topic") or ""),
                "title": str(item.get("title") or ""),
                "description": str(item.get("description") or ""),
                "recorded_at": (
                    datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()
                    if timestamp
                    else None
                ),
                "duration_minutes": (
                    max(1, round(float(duration) / 60)) if duration else None
                ),
                "quality": "HD" if hd else "SD" if sd else "",
                "url": str(hd or item.get("url_video") or sd or item.get("url_website") or ""),
                "url_website": str(item.get("url_website") or ""),
                "url_hd": str(item.get("url_video_hd") or ""),
                "url_sd": str(item.get("url_video") or ""),
                "url_lq": str(item.get("url_video_low") or ""),
                "url_cc": str(item.get("url_subtitle") or ""),
            }
        )
    info = result.get("queryInfo") or {}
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
    transport: httpx.AsyncTransport | None = None,
) -> dict[str, Any]:
    """Query MVW with only allow-listed fields and bounded pagination."""
    queries, excludes, warnings = translate_query(query)
    sort_by, sort_order = _sort_parts(sort)
    payload: dict[str, Any] = {
        "queries": queries,
        "sortBy": sort_by,
        "sortOrder": sort_order,
        "future": future,
        "size": max(1, min(200, int(limit))),
        "offset": max(0, min(100_000, int(offset))),
    }
    if min_minutes is not None:
        payload["duration_min"] = max(0, int(min_minutes)) * 60
    if max_minutes is not None:
        payload["duration_max"] = max(0, int(max_minutes)) * 60

    async with httpx.AsyncClient(
        base_url=base_url, timeout=10.0, trust_env=False, transport=transport
    ) as client:
        response = await client.post("/api/query", json=payload)
    if response.status_code == 503:
        raise MediathekError("MediathekViewWeb is indexing; please retry")
    response.raise_for_status()
    result = normalize_result(response.json(), excludes)
    result.update(
        {
            "warnings": warnings,
            "sort": sort,
            "limit": payload["size"],
            "offset": payload["offset"],
        }
    )
    return result
