"""The keys that name a work: the TMDB id of its `.nfo`, else its Avior name.

The row that stores what a person marked lives in `media_marks.py`; this module
only answers "which work is this file", so a mark set on one copy is found again
by every other copy of the same film or episode.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from .library import duplicate_key, sidecar_fields, sidecar_series_fields
from movie_metadata.avior_naming import name_without_tier

# "<uniqueid type=\"tmdb\" default=\"true\">852148</uniqueid>" - the scraped id,
# the one identity that survives a remake with the same name.
_RECORDING_SUFFIX = re.compile(
    r"_(?:\d{4}-)?\d{2}-\d{2}-\d{2}-\d{2}-\d{2}(?:-.+)?$"
)
_EPISODE_MARKER = re.compile(
    r"\(?(?:[Ss](?P<s1>\d{1,2})\s*[_/\- ]?\s*[Ee](?P<e1>\d{1,3})"
    r"|(?P<s2>\d{1,2})_(?P<e2>\d{1,3})"
    r"|(?P<s3>\d{1,2})x(?P<e3>\d{1,3))\)?",
    re.IGNORECASE,
)


def nfo_tmdb_id(recording: Path) -> str | None:
    """The TMDB id stored in the scraped `.nfo` beside a recording, if any."""
    nfo = recording.with_suffix(".nfo")
    try:
        text = nfo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _TMDB_ID.search(text) or _TMDB_TAG.search(text)
    return match.group(1) if match else None


def _normalize_markers(value: str) -> str:
    """One spelling for (3_32), 3x32 and (S03_E32): S03E32."""

    def replace(match: re.Match[str]) -> str:
        season = next(match.group(name) for name in ("s1", "s2", "s3") if match.group(name))
        episode = next(match.group(name) for name in ("e1", "e2", "e3") if match.group(name))
        return f"S{int(season):02d}E{int(episode):02d}"

    return _EPISODE_MARKER.sub(replace, value)


def _name_key(value: str, strip_patterns: Sequence[str]) -> str:
    return duplicate_key(name_without_tier(_normalize_markers(value)), strip_patterns)


def mark_candidates(
    recording: Path,
    strip_patterns: Sequence[str] = (),
    *,
    sidecar_title: str | None = None,
    sidecar_series: str | None = None,
    info_line: str | None = None,
) -> list[str]:
    """Every key this file answers to, best first.

    The scraped TMDB id wins. Next comes the sidecar's Series field - the
    episode title lives in Info, so a marker change in Title cannot split the
    work - else Title. Episode marker spellings are normalized to SxxExx.
    Then the current stem (recording stamp removed), and finally the stem as
    it is, so older rows are still found. The alias table joins them all.
    """
    keys: list[str] = []
    tmdb = nfo_tmdb_id(recording)
    if tmdb:
        keys.append(f"tmdb:{tmdb}")

    if sidecar_title is None or sidecar_series is None:
        title_from_sidecar, series_from_sidecar = sidecar_series_fields(recording)
        if sidecar_title is None:
            sidecar_title = title_from_sidecar
        if sidecar_series is None:
            sidecar_series = series_from_sidecar
    if info_line is None:
        _year, sidecar_info, _duration = sidecar_fields(recording)
        info_line = sidecar_info
    if work_name := sidecar_series or sidecar_title:
        source = f"{work_name} {info_line or ''}".strip()
        if key := _name_key(source, strip_patterns):
            keys.append(f"name:{key}")

    stem = recording.stem
    if key := _name_key(_RECORDING_SUFFIX.sub("", stem), strip_patterns):
        keys.append(f"name:{key}")
    if key := _name_key(stem, strip_patterns):
        candidate = f"name:{key}"
        if candidate not in keys:
            keys.append(candidate)
    return list(dict.fromkeys(keys))
