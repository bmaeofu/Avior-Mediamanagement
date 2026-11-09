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

from .library import MovieFile
from .maintenance import PoolPolicy, PoolRecording, parse_pool_name, pool_identity, sidecar_fields
from .rules import txt_info_line_and_year

# The listing is cheap, the sidecar reads are not; a minute keeps a recording
# findable while it is still being written.
CACHE_SECONDS = 60.0


@dataclass(frozen=True)
class PendingEntry:
    """One pool file, its modification time and what the sidecar said."""

    modified: float
    movie: MovieFile


class PendingCache:
    """The pool recordings a search may offer, rebuilt at most once a minute.

    A file is re-read only when its modification time changed, so a rebuild costs
    one directory listing plus the sidecars of files that arrived since.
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
                    # A file the media server still holds open cannot be read.
                    continue
                known = self._entries.get(key)
                if known is not None and known.modified == modified:
                    continue
                movie = _pending_movie(path, modified, policy)
                if movie is None:
                    self._entries.pop(key, None)
                else:
                    self._entries[key] = PendingEntry(modified=modified, movie=movie)

        for key in list(self._entries):
            if key not in seen:
                del self._entries[key]

        self._folders = wanted
        self._built_at = time.monotonic()
        return tuple(entry.movie for entry in self._entries.values())

    def invalidate(self) -> None:
        self._built_at = 0.0


def _pending_movie(path: Path, modified: float, policy: PoolPolicy) -> MovieFile | None:
    """One pool file as a searchable entry, or None when it has no sidecar."""
    parsed = parse_pool_name(path.name)
    if parsed is None:
        return None
    title, channel, recorded_at = parsed

    fields = sidecar_fields(path.with_suffix(".txt"))
    if not fields:
        # Without a sidecar there is no Info line, and a name built from the file
        # alone would be DVBViewer's scheme - not what the library will hold.
        return None
    info_line, year = txt_info_line_and_year(
        fields.get("Info", ""), fields.get("Description", "")
    )

    recording = PoolRecording(
        stem=path.name[: -len(".ts")],
        title=title,
        channel=channel,
        recorded_at=recorded_at,
        files=(path,),
        size=0,
        duration=fields.get("Duration"),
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
        duration_seconds=_duration_seconds(fields.get("Duration")),
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        modified=modified,
        # DVBViewer writes a colon as a space, so a name can carry two in a row.
        # The keys ignore whitespace; the list should not show the artifact.
        search_name=" ".join(identity.name.split()) or None,
    )


def _duration_seconds(value: str | None) -> float | None:
    if not value:
        return None
    parts = value.split(":")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    hours, minutes, seconds = (int(part) for part in parts)
    return float(hours * 3600 + minutes * 60 + seconds)


def pending_movies(
    folders: Sequence[str],
    policy: PoolPolicy | None = None,
) -> tuple[MovieFile, ...]:
    """A one-shot build, for callers that do not keep a cache."""
    return PendingCache(seconds=0.0).movies(folders, policy or PoolPolicy())
