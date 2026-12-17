"""The keys that name a work: the TMDB id of its `.nfo`, else its Avior name.

The row that stores what a person marked lives in `media_marks.py`; this module
only answers "which work is this file", so a mark set on one copy is found again
by every other copy of the same film or episode.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from functools import lru_cache
from .library import duplicate_key, read_text_file, sidecar_fields, sidecar_series_fields
from movie_metadata.avior_naming import name_without_tier
from movie_metadata.episode_identity import work_identity

# "<uniqueid type=\"tmdb\" default=\"true\">852148</uniqueid>" - the scraped id,
# the one identity that survives a remake with the same name.
_TMDB_ID = re.compile(r'<uniqueid[^>]*type="tmdb"[^>]*>(\d+)<', re.IGNORECASE)
_TMDB_TAG = re.compile(r"<tmdbid>(\d+)<", re.IGNORECASE)
_RECORDING_SUFFIX = re.compile(
    r"_(?:\d{4}-)?\d{2}-\d{2}-\d{2}-\d{2}-\d{2}(?:-.+)?$"
)


@lru_cache(maxsize=8192)
def _nfo_tmdb_id(path: str, modified: float) -> str | None:
    try:
        text = read_text_file(Path(path))
        match = _TMDB_ID.search(text) or _TMDB_TAG.search(text)
    except (OSError, UnicodeError, TypeError, ValueError, re.error):
        # The id is optional metadata; a broken sidecar must not fail a search.
        return None
    return match.group(1) if match else None


def nfo_tmdb_id(recording: Path) -> str | None:
    """The TMDB id stored in the scraped `.nfo` beside a recording, if any."""
    nfo = recording.with_suffix(".nfo")
    try:
        modified = nfo.stat().st_mtime
    except OSError:
        return None
    return _nfo_tmdb_id(str(nfo), modified)


def _name_key(value: str, strip_patterns: Sequence[str]) -> str:
    return duplicate_key(name_without_tier(value), strip_patterns)


def mark_candidates(
    recording: Path,
    strip_patterns: Sequence[str] = (),
    *,
    sidecar_title: str | None = None,
    sidecar_series: str | None = None,
    info_line: str | None = None,
    tmdb_id: str | None = None,
    tmdb_known: bool = False,
    sidecar_known: bool = False,
) -> list[str]:
    """Every key this file answers to, best first.

    The scraped TMDB id wins. Otherwise the sidecar's Series field (or Title)
    plus Info is the identity: episode numbers are removed by the shared
    avior-dedup rule, with its keep lists for generic episode names. Then the
    current stem (recording stamp removed) and the raw stem remain as aliases
    for older rows.
    """
    keys: list[str] = []
    tmdb = tmdb_id if tmdb_known else nfo_tmdb_id(recording)
    if tmdb:
        keys.append(f"tmdb:{tmdb}")

    if not sidecar_known and (sidecar_title is None or sidecar_series is None):
        title_from_sidecar, series_from_sidecar, _episode_from_sidecar = sidecar_series_fields(recording)
        if sidecar_title is None:
            sidecar_title = title_from_sidecar
        if sidecar_series is None:
            sidecar_series = series_from_sidecar
    if info_line is None and not sidecar_known:
        _year, sidecar_info, _duration = sidecar_fields(recording)
        info_line = sidecar_info
    if work_name := sidecar_series or sidecar_title:
        source = work_identity(work_name, info_line or "")
        if key := _name_key(source, strip_patterns):
            keys.append(f"name:{key}")

    stem = recording.stem
    if key := _name_key(work_identity(_RECORDING_SUFFIX.sub("", stem)), strip_patterns):
        keys.append(f"name:{key}")
    if key := _name_key(work_identity(stem), strip_patterns):
        candidate = f"name:{key}"
        if candidate not in keys:
            keys.append(candidate)
    return list(dict.fromkeys(keys))
