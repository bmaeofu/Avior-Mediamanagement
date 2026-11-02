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

from .avior_filename import build_avior_output_name
from .library import (
    LibraryIndex,
    MovieFile,
    duplicate_key,
    movie_year,
    name_keys,
    read_text_file,
    series_episode_title_only,
    strip_series_banner,
    strip_series_prefix,
)
from .planner import quality_tier_index
from .rules import episode_marker, txt_info_line_and_year

# DVBViewer's naming scheme %event_%year-%date-%time-%station.
POOL_NAME = re.compile(
    r"^(?P<title>.*?)_(?P<stamp>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})-(?P<channel>[^_].*?)\.ts$"
)

# Which files belong to one recording. Everything sharing the stem is moved
# together, so an archive never holds half a recording.
SIDECAR_SUFFIXES = (".log", ".ts.INFO.log", ".txt")

# The plot is what tells two episodes of the same series apart, the runtime what
# tells two cuts apart. Both must agree before a file counts as redundant.
#
# Compared as word sets, not as a prefix: a broadcaster rewrites a description
# between airings, reorders its sentences or leads with another scene, and a
# truncated string comparison would then call the same film a different one.
# Measured on the pairs in the pool: two airings of one film share 100% of their
# words, two episodes of one series 11%.
PLOT_SIMILARITY_THRESHOLD = 0.5

# Below this many shared words the overlap says nothing, whatever the ratio: a
# description of three words matches everything or nothing.
PLOT_MIN_SHARED_TOKENS = 3

_WORD = re.compile(r"\w+", re.UNICODE)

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
    info_line: str | None = None
    year: int | None = None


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
    info_line, year = txt_info_line_and_year(
        fields.get("Info", ""), fields.get("Description", "")
    )
    return PoolRecording(
        stem=stem,
        title=title,
        channel=channel,
        recorded_at=recorded_at,
        files=files,
        size=sum(entry.stat().st_size for entry in files),
        duration=fields.get("Duration"),
        plot=(fields.get("Description") or None),
        info_line=info_line,
        year=year,
    )


def _plot_of(path: Path) -> str | None:
    return sidecar_fields(path).get("Description") or None


def plot_tokens(text: str | None) -> set[str]:
    """The words of a description that carry meaning.

    Short words are dropped - "der", "die", "und" appear in every sentence and
    would make two unrelated episodes look similar.
    """
    if not text:
        return set()
    return {word for word in _WORD.findall(text.casefold()) if len(word) >= 4}


def plot_similarity(left: set[str], right: set[str]) -> float:
    """Share of shared words, 0 when either side has nothing to compare."""
    if len(left) < PLOT_MIN_SHARED_TOKENS or len(right) < PLOT_MIN_SHARED_TOKENS:
        return 0.0
    return len(left & right) / len(left | right)


def _same_plot(left: str | None, right: str | None) -> bool:
    """Same content when the descriptions share most of their words.

    Missing text on either side is *not* a match: the caller keeps such a file.
    """
    return plot_similarity(plot_tokens(left), plot_tokens(right)) >= PLOT_SIMILARITY_THRESHOLD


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


@dataclass(frozen=True)
class PoolPolicy:
    """The rules that decide which library name a pool recording answers to.

    Filled from the same sources the planner uses: Avior's filename exclusions
    and strip patterns, the configured episode markers and the runtime tolerance.
    """

    runtime_tolerance_percent: int = DEFAULT_RUNTIME_TOLERANCE_PERCENT
    strip_patterns: tuple[str, ...] = ()
    name_excludes: tuple[str, ...] = ()
    subtitle_excludes: tuple[str, ...] = ()
    episode_patterns: tuple[object, ...] = ()
    quality_tier_pattern: str | None = None
    # Broadcasters prepend a banner ("Heiter bis tödlich - …") that Avior-Go may
    # drop. The library side answers to the short name through an alias; these
    # let the pool side do the same when its own name carries the banner.
    series_prefixes: tuple[str, ...] = ()
    series_banners: tuple[str, ...] = ()


@dataclass(frozen=True)
class PoolIdentity:
    """The names the library would store this recording under."""

    name: str
    keys: tuple[str, ...]
    strip_keys: tuple[str, ...]
    year: int | None


def pool_identity(recording: PoolRecording, policy: PoolPolicy) -> PoolIdentity:
    """Build the name Avior-Go would have written, exactly as the planner does.

    The EPG title alone is not the identity: Avior-Go appends the Info line
    ("Tatort - Borowski") and only keeps it when it says something. A series
    recorded without an episode marker sits in the library without one, so the
    reduced name is a second key. The release year is part of the identity for a
    film and meaningless for an episode - the same rule the planner applies.
    """
    name = build_avior_output_name(
        recording.title,
        recording.info_line or "",
        name_excludes=policy.name_excludes,
        subtitle_excludes=policy.subtitle_excludes,
    ) or recording.title

    keys = list(name_keys(name))
    episode_only = series_episode_title_only(name)
    if episode_only:
        keys.extend(name_keys(episode_only))
    # The pool name can carry a banner the library name dropped, so the reduced
    # name is a key as well - the mirror image of the library-side alias.
    stripped = strip_series_prefix(name, policy.series_prefixes)
    if stripped:
        keys.extend(name_keys(stripped))
    for candidate in strip_series_banner(name, policy.series_banners):
        if candidate:
            keys.extend(name_keys(candidate))

    strip_keys: tuple[str, ...] = ()
    if policy.strip_patterns:
        strip_key = duplicate_key(name, policy.strip_patterns)
        strip_keys = (strip_key,) if strip_key else ()

    year = recording.year
    # A series carries the episode name in its Info line and the production year
    # beside it; that year is not part of the identity.
    if year is not None and episode_marker(name, policy.episode_patterns):
        year = None

    return PoolIdentity(
        name=name,
        keys=tuple(dict.fromkeys(keys)),
        strip_keys=strip_keys,
        year=year,
    )


def library_candidates(
    index: LibraryIndex,
    identity: PoolIdentity,
    by_avior: dict[str, tuple[MovieFile, ...]],
    tiers: dict[str, tuple[MovieFile, ...]],
) -> list[MovieFile]:
    """Every library entry that answers to one of the identity's names."""
    found: dict[str, MovieFile] = {}

    def add(movies: Sequence[MovieFile]) -> None:
        for movie in movies:
            found.setdefault(str(movie.path), movie)

    for key in identity.keys:
        add(index.by_name_key.get(key, ()))
        add(tiers.get(key, ()))
    for key in identity.strip_keys:
        add(by_avior.get(key, ()))

    if identity.year is None:
        return list(found.values())

    same_year = [movie for movie in found.values() if movie_year(movie) in (None, identity.year)]
    if same_year:
        return same_year

    # The bare name belongs to a film from another year, so Avior-Go would have
    # written "Name (YYYY)". Look for that, the same second step the planner takes.
    for key in identity.keys:
        for movie in index.by_name_key.get(f"{key}{identity.year}", ()):
            if movie_year(movie) in (None, identity.year):
                found.setdefault(str(movie.path), movie)
    return [movie for movie in found.values() if movie_year(movie) in (None, identity.year)]


def scan_pool(
    source: Path,
    archive: Path,
    index: LibraryIndex,
    policy: PoolPolicy | None = None,
) -> PoolScan:
    """Match every recording in the pool against the library index.

    Read-only: the scan reports what *could* be moved and why, and leaves the
    decision to the operator.

    The name is formed exactly as the planner forms it - Avior's output name
    from the EPG title and its Info line, with the episode-marker reduction, the
    strip patterns and the release year - and then matched against the library
    index. Runtime and plot decide afterwards whether the recording is really
    the same content.
    """
    policy = policy or PoolPolicy()
    recordings: list[PoolRecording] = []
    matches: list[PoolMatch] = []
    errors: list[str] = []

    if not source.is_dir():
        return PoolScan(source=source, archive=archive, errors=(f"pool folder not available: {source}",))

    try:
        entries = sorted(source.iterdir())
    except OSError as exc:
        return PoolScan(source=source, archive=archive, errors=(f"{source}: {exc}",))

    by_avior = (
        avior_index(index.movies, policy.strip_patterns) if policy.strip_patterns else {}
    )
    tiers = quality_tier_index(index.movies, policy.quality_tier_pattern)

    for entry in entries:
        if not entry.is_file() or not entry.name.endswith(".ts") or entry.name.endswith(".INFO.log"):
            continue
        recording = read_pool_recording(source, entry.name[:-3])
        if recording is None:
            continue
        recordings.append(recording)

        identity = pool_identity(recording, policy)
        found = library_candidates(index, identity, by_avior, tiers)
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
                        policy.runtime_tolerance_percent,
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
