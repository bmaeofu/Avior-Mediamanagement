"""Recently recorded files that are not in the library yet.

A recording lands as `.ts` in the pool and only becomes a library entry once
Avior-Go converted it and the next cycle scanned the media roots. Until then a
search for the title finds nothing.

This module builds its own small list for the search: the names are the ones
Avior-Go will write, and nothing here enters the index the planner decides on -
a half-recorded file is not an acceptable copy.

The list is kept across rebuilds and keyed by modification time: listing the
folders costs a second, reading 360 sidecars over the share costs 35. Only a file
that changed is read again.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from movie_metadata.metadata import extract_txt_metadata

from .library import MovieFile, sidecar_recorded_at
from .maintenance import PoolPolicy, PoolRecording, parse_pool_name, pool_identity

# The listing is cheap, the sidecar reads are not; a minute keeps a recording
# findable while it is still being written.
CACHE_SECONDS = 60.0


@dataclass(frozen=True)
class PendingEntry:
    """One pool file, its modification time and what the sidecar said."""

    source_version: tuple[float, float | None, float | None]
    movie: MovieFile


class PendingCache:
    """The pool recordings a search may offer, rebuilt at most once a minute.

    A changed `.ts`, `.txt` or `.log` triggers a read through movie_nfo_lib; the
    directory walk and sidecar stat calls are cheap compared with reading logs.
    """

    def __init__(self, seconds: float = CACHE_SECONDS) -> None:
        self._seconds = seconds
        self._built_at = 0.0
        self._folders: tuple[str, ...] = ()
        self._entries: dict[str, PendingEntry] = {}

    def movies(self, folders: Sequence[str], policy: PoolPolicy) -> tuple[MovieFile, ...]:
        wanted = tuple(folders)
        fresh_enough = (
            wanted == self._folders and (time.monotonic() - self._built_at) < self._seconds
        )
        if fresh_enough:
            return tuple(entry.movie for entry in self._entries.values())

        seen: set[str] = set()
        for folder in wanted:
            root = Path(folder)
            if not root.is_dir():
                continue
            try:
                files = sorted(root.rglob("*.ts"))
            except OSError:
                continue
            for path in files:
                if path.name.endswith(".INFO.log"):
                    continue
                key = str(path)
                seen.add(key)
                try:
                    modified = path.stat().st_mtime
                except OSError:
                    # A file the media server still keeps open cannot be read.
                    continue
                source_version = (
                    modified,
                    _sidecar_mtime(path.with_suffix(".txt")),
                    _sidecar_mtime(path.with_suffix(".log")),
                )
                known = self._entries.get(key)
                if known is not None and known.source_version == source_version:
                    continue
                movie = _pending_movie(path, modified, policy)
                if movie is None:
                    self._entries.pop(key, None)
                else:
                    self._entries[key] = PendingEntry(source_version, movie)

        for key in list(self._entries):
            if key not in seen:
                del self._entries[key]

        self._folders = wanted
        self._built_at = time.monotonic()
        return tuple(entry.movie for entry in self._entries.values())

    def invalidate(self) -> None:
        self._built_at = 0.0

def _sidecar_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _metadata_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None



def _pending_movie(path: Path, modified: float, policy: PoolPolicy) -> MovieFile | None:
    """Build a searchable pool row from the shared .txt/.log metadata."""
    parsed = parse_pool_name(path.name)
    if parsed is None:
        return None
    title, channel, recorded_at = parsed

    # Required boundary: do not parse these fields locally. movie_nfo_lib defines
    # .txt/.log metadata semantics; .txt supplies Avior's Info line and the
    # sibling .log supplements a missing year.
    if not path.with_suffix(".txt").is_file():
        return None
    try:
        metadata = extract_txt_metadata(str(path.with_suffix(""))) or {}
    except Exception:  # noqa: BLE001 - unreadable sidecars cannot name the output
        return None
    if not any(metadata.values()):
        return None

    info_line = str(
        metadata.get("info_line") or metadata.get("description_meta_line") or ""
    ).strip() or None
    year = _metadata_int(metadata.get("year"))
    duration_minutes = _metadata_int(metadata.get("duration"))
    recording = PoolRecording(
        stem=path.name[: -len(".ts")],
        title=title,
        channel=channel,
        recorded_at=recorded_at,
        files=(path,),
        size=0,
        duration=None,
        info_line=info_line,
        year=year,
    )
    identity = pool_identity(recording, policy)
    if not identity.keys:
        return None

    return MovieFile(
        path=path,
        canonical_key=identity.keys[0],
        aliases=tuple(identity.keys[1:]),
        year=identity.year,
        # Never "current": this file is not in the library, and the planner does
        # not see it anyway.
        log_status="pending",
        metadata=None,
        duration_seconds=duration_minutes * 60 if duration_minutes is not None else None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=modified,
        info_line=info_line,
        txt_duration_minutes=duration_minutes,
        # DVBViewer writes a colon as a space, so a name can carry two in a row.
        # The keys ignore whitespace; the list should not show the artifact.
        search_name=" ".join(identity.name.split()) or None,
        sidecar_title=str(metadata.get("title") or "").strip() or None,
        recorded_at=sidecar_recorded_at(path) or recorded_at.isoformat(timespec="seconds"),
    )


def pending_movies(
    folders: Sequence[str],
    policy: PoolPolicy | None = None,
) -> tuple[MovieFile, ...]:
    """A one-shot build, for callers that do not keep a cache."""
    return PendingCache(seconds=0.0).movies(folders, policy or PoolPolicy())
