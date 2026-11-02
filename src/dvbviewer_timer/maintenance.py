"""Housekeeping for the recording pool.

The tasks here never touch the library: they look at what DVBViewer left behind
in a working folder and move the files that are provably redundant into an
archive folder. Moving, not deleting - the operator stays able to undo a move by
hand, and nothing disappears from the share without a trace.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

from .library import LibraryIndex, MovieFile, duplicate_key, normalize_title, read_text_file

# DVBViewer's naming scheme %event_%year-%date-%time-%station.
POOL_NAME = re.compile(
    r"^(?P<title>.*?)_(?P<stamp>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})-(?P<channel>[^_].*?)\.ts$"
)

# Which files belong to one recording. Everything sharing the stem is moved
# together, so an archive never holds half a recording.
SIDECAR_SUFFIXES = (".log", ".ts.INFO.log", ".txt")

# The plot is what tells two episodes of the same series apart, the runtime what
# tells two cuts apart. Both must agree before a file counts as redundant.
PLOT_PREFIX = 60

# Two airings of the same film never carry the same slot length: the EPG says
# 01:30 for one and 01:35 for the next. Only a gap beyond this share of the
# longer runtime counts as a different cut.
DEFAULT_RUNTIME_TOLERANCE_PERCENT = 20


@dataclass(frozen=True)
class PoolRecording:
    """One recording as it lies in the pool folder."""

    stem: str
    title: str
    channel: str
    recorded_at: datetime
    files: tuple[Path, ...]
    size: int
    duration: str | None = None
    plot: str | None = None


def parse_runtime(value: str | None) -> int | None:
    """Seconds of a DVBViewer `HH:MM:SS`, or None when the sidecar has none."""
    if not value:
        return None
    parts = value.strip().split(":")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    hours, minutes, seconds = (int(part) for part in parts)
    return hours * 3600 + minutes * 60 + seconds


@dataclass(frozen=True)
class PoolMatch:
    """A pool recording next to the library entry that already holds it."""

    recording: PoolRecording
    library_path: Path
    library_size: int
    library_duration: str | None
    runtime_close: bool
    same_plot: bool

    @property
    def identical(self) -> bool:
        """Only a recording whose runtime *and* plot both match counts as redundant."""
        return self.runtime_close and self.same_plot

    @property
    def reason(self) -> str:
        if self.identical:
            return "same film, comparable runtime, same plot"
        if self.runtime_close:
            return "same runtime, different plot - another episode of the series"
        return "different runtime - another cut or another airing"


@dataclass(frozen=True)
class PoolScan:
    source: Path
    archive: Path
    recordings: tuple[PoolRecording, ...] = ()
    matches: tuple[PoolMatch, ...] = ()
    errors: tuple[str, ...] = ()
    scanned_at: datetime | None = None

    @property
    def duplicates(self) -> tuple[PoolMatch, ...]:
        return tuple(match for match in self.matches if match.identical)

    @property
    def candidates(self) -> tuple[PoolMatch, ...]:
        """Matches kept in the pool because the evidence is not conclusive."""
        return tuple(match for match in self.matches if not match.identical)

    @property
    def unique(self) -> tuple[PoolRecording, ...]:
        matched = {match.recording.stem for match in self.matches}
        return tuple(rec for rec in self.recordings if rec.stem not in matched)

    def match_for(self, stem: str) -> PoolMatch | None:
        return next((match for match in self.matches if match.recording.stem == stem), None)


def sidecar_fields(path: Path) -> dict[str, str]:
    """The `key=value` lines of a DVBViewer `.txt`, first occurrence wins."""
    if not path.is_file():
        return {}
    fields: dict[str, str] = {}
    for line in read_text_file(path).splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields.setdefault(key.strip(), value.strip())
    return fields


def parse_pool_name(name: str) -> tuple[str, str, datetime] | None:
    match = POOL_NAME.match(name)
    if match is None:
        return None
    try:
        recorded_at = datetime.strptime(match.group("stamp"), "%Y-%m-%d-%H-%M-%S")
    except ValueError:
        return None
    return match.group("title"), match.group("channel"), recorded_at


def siblings_of(source: Path, stem: str) -> tuple[Path, ...]:
    """Every file that belongs to one recording: the .ts and its sidecars."""
    return tuple(
        sorted(
            entry
            for entry in source.iterdir()
            if entry.is_file() and (entry.name == f"{stem}.ts" or entry.name.startswith(f"{stem}."))
        )
    )


def read_pool_recording(source: Path, stem: str) -> PoolRecording | None:
    parsed = parse_pool_name(f"{stem}.ts")
    if parsed is None:
        return None
    title, channel, recorded_at = parsed
    files = siblings_of(source, stem)
    if not files:
        return None
    fields = sidecar_fields(source / f"{stem}.txt")
    return PoolRecording(
        stem=stem,
        title=title,
        channel=channel,
        recorded_at=recorded_at,
        files=files,
        size=sum(entry.stat().st_size for entry in files),
        duration=fields.get("Duration"),
        plot=(fields.get("Description") or None),
    )


def _plot_of(path: Path) -> str | None:
    fields = sidecar_fields(path)
    plot = fields.get("Description")
    return plot[:PLOT_PREFIX] if plot else None


def _same_plot(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return left[:PLOT_PREFIX].casefold() == right[:PLOT_PREFIX].casefold()


def avior_index(movies: Sequence[MovieFile], strip_patterns: Sequence[str]) -> dict[str, tuple[MovieFile, ...]]:
    """Avior-Go's comparison keys over the library.

    The library names are Avior's own, so this is the key the planner uses when
    it decides whether an airing is already recorded. The pool keeps DVBViewer's
    naming scheme, which is why the narrow lookup below runs first.
    """
    index: dict[str, list[MovieFile]] = {}
    for movie in movies:
        index.setdefault(duplicate_key(movie.path.name, strip_patterns), []).append(movie)
    return {key: tuple(entries) for key, entries in index.items()}


def scan_pool(
    source: Path,
    archive: Path,
    index: LibraryIndex,
    runtime_tolerance_percent: int = DEFAULT_RUNTIME_TOLERANCE_PERCENT,
    strip_patterns: Sequence[str] = (),
) -> PoolScan:
    """Match every recording in the pool against the library index.

    Read-only: the scan reports what *could* be moved and why, and leaves the
    decision to the operator.

    The name is matched twice: by the app's own key and - when Avior's strip
    patterns are known - by Avior-Go's comparison key, so a pool file that
    Avior-Go would call a duplicate is found even when its library name dropped
    a prefix. The runtime and plot checks stay the same for both lookups.
    """
    recordings: list[PoolRecording] = []
    matches: list[PoolMatch] = []
    errors: list[str] = []

    if not source.is_dir():
        return PoolScan(source=source, archive=archive, errors=(f"pool folder not available: {source}",))

    try:
        entries = sorted(source.iterdir())
    except OSError as exc:
        return PoolScan(source=source, archive=archive, errors=(f"{source}: {exc}",))

    by_avior = avior_index(index.movies, strip_patterns) if strip_patterns else {}

    for entry in entries:
        if not entry.is_file() or not entry.name.endswith(".ts") or entry.name.endswith(".INFO.log"):
            continue
        recording = read_pool_recording(source, entry.name[:-3])
        if recording is None:
            continue
        recordings.append(recording)

        found = list(index.by_name_key.get(normalize_title(recording.title)) or ())
        if by_avior:
            # Avior-Go compares the name with its strip patterns removed; the
            # same rule finds "Mars" for a pool file called "Terra X - Mars".
            seen = {str(movie.path) for movie in found}
            for movie in by_avior.get(duplicate_key(f"{recording.title}.mkv", strip_patterns), ()):
                if str(movie.path) not in seen:
                    found.append(movie)
        for movie in found:
            library_txt = movie.path.with_suffix(".txt")
            library_fields = sidecar_fields(library_txt)
            matches.append(
                PoolMatch(
                    recording=recording,
                    library_path=movie.path,
                    library_size=_safe_size(movie.path),
                    library_duration=library_fields.get("Duration"),
                    runtime_close=_runtimes_close(
                        parse_runtime(recording.duration),
                        parse_runtime(library_fields.get("Duration")),
                        runtime_tolerance_percent,
                    ),
                    same_plot=_same_plot(recording.plot, _plot_of(library_txt)),
                )
            )

    return PoolScan(
        source=source,
        archive=archive,
        recordings=tuple(recordings),
        matches=tuple(matches),
        errors=tuple(errors),
        scanned_at=datetime.now().astimezone(),
    )


def _runtimes_close(left: int | None, right: int | None, tolerance_percent: int) -> bool:
    """Two slot lengths describe the same film when they differ by less than the tolerance."""
    if not left or not right:
        return False
    longer = max(left, right)
    return abs(left - right) * 100 <= longer * tolerance_percent


def _safe_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


@dataclass(frozen=True)
class MovedRecording:
    stem: str
    files: tuple[str, ...]
    bytes: int
    target: Path


@dataclass(frozen=True)
class MoveOutcome:
    moved: tuple[MovedRecording, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    errors: tuple[tuple[str, str], ...] = ()

    @property
    def freed(self) -> int:
        return sum(item.bytes for item in self.moved)


def move_to_archive(scan: PoolScan, stems: Iterable[str]) -> MoveOutcome:
    """Move the given recordings - all their files - into the archive folder.

    Only recordings that the scan confirmed as identical are moved: the request
    carries stems, not paths, so a stale request can never move a file that has
    since become unique. Nothing is overwritten and nothing is deleted.
    """
    wanted = list(dict.fromkeys(stems))
    moved: list[MovedRecording] = []
    skipped: list[tuple[str, str]] = []
    errors: list[tuple[str, str]] = []

    archive = scan.archive
    if not wanted:
        return MoveOutcome()

    try:
        archive.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return MoveOutcome(errors=((archive.name, f"archive folder not writable: {exc}"),))

    for stem in wanted:
        match = scan.match_for(stem)
        if match is None:
            skipped.append((stem, "not in the last scan"))
            continue
        if not match.identical:
            skipped.append((stem, match.reason))
            continue

        files = match.recording.files
        blocked = [entry.name for entry in files if (archive / entry.name).exists()]
        if blocked:
            skipped.append((stem, f"already in the archive: {', '.join(blocked[:3])}"))
            continue

        moved_files: list[str] = []
        size = match.recording.size
        for entry in files:
            try:
                shutil.move(str(entry), str(archive / entry.name))
            except OSError as exc:
                errors.append((stem, f"{entry.name}: {exc}"))
                break
            moved_files.append(entry.name)
        else:
            moved.append(MovedRecording(stem=stem, files=tuple(moved_files), bytes=size, target=archive))
            continue
        # A partial move is reported, never retried silently: the operator sees
        # exactly which files left the pool.

    return MoveOutcome(moved=tuple(moved), skipped=tuple(skipped), errors=tuple(errors))
