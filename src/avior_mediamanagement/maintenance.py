"""Housekeeping for the recording pool.

The tasks here never touch the library: they look at what DVBViewer left behind
in a working folder and move the files that are provably redundant into an
archive folder. Moving, not deleting - the operator stays able to undo a move by
hand, and nothing disappears from the share without a trace.

Redundant means what it means for Avior-Go: the name that Avior-Go would have
written for this recording already exists in the library, with the release year
as the only further distinction. Avior-Go compares nothing else - not the
runtime, not the plot - and neither does this module.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .avior_filename import build_avior_output_name
from .config import QualityConfig
from .log_metadata import LogFacts, count_log_errors, multichannel_state
from .library import (
    LibraryIndex,
    MovieFile,
    duplicate_key,
    movie_year,
    name_keys,
    read_text_file,
    read_text_as_written,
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


@dataclass(frozen=True)
class PoolPolicy:
    """Every name rule Avior-Go applies, from the same sources the planner uses."""

    strip_patterns: tuple[str, ...] = ()
    name_excludes: tuple[str, ...] = ()
    subtitle_excludes: tuple[str, ...] = ()
    episode_patterns: tuple[object, ...] = ()
    quality_tier_pattern: str | None = None
    series_prefixes: tuple[str, ...] = ()
    series_banners: tuple[str, ...] = ()
    # Same window the planner reads the audio layout from.
    audio_window_seconds: int = 25
    # The pattern that finds "1280x720" in a recording log.
    resolution_pattern: str = r"\b(\d{3,4}x\d{3,4})\b"


@dataclass(frozen=True)
class PoolIdentity:
    """The name Avior-Go would have written, and the names the library answers to."""

    name: str
    keys: tuple[str, ...]
    strip_keys: tuple[str, ...]
    year: int | None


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
    info_line: str | None = None
    year: int | None = None
    # "5.1" or "2.0" from the recording log; None when the log does not say.
    audio: str | None = None
    # Picture size from the same log; None when it does not say.
    width: int | None = None
    height: int | None = None
    # The Info line as Avior-Go read it: raw bytes, no transcode. A cp1252
    # sidecar yields surrogates here, and those drop out of the comparison key
    # exactly like Go's RuneError drops them.
    raw_info_line: str | None = None
    # The `Errors:` sum of the recording log; None when there is no log. The
    # same number the planner reads from a library copy.
    errors: int | None = None
    # The slot the `.txt` planned and what the `.log` says was recorded, plus the
    # shortfall tolerated for that slot length - the numbers the short pool shows.
    planned_seconds: int | None = None
    recorded_seconds: int | None = None
    tolerance_minutes: int | None = None


@dataclass(frozen=True)
class PoolMatch:
    """A pool recording and the library entry Avior-Go's name rules find for it."""

    recording: PoolRecording
    library_path: Path
    library_size: int
    name: str
    year: int | None
    # Better, equal or worse than the library copy it matched by name.
    verdict: str = "equal"
    # What the library copy actually is, so a name match can be judged.
    library_duration_seconds: float | None = None
    library_width: int | None = None
    library_height: int | None = None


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
        """Name matches whose copy the plan would not replace.

        A pool recording with the better picture is no duplicate: discarding it
        would throw away the copy the operator wants. The same holds when any
        library copy would be replaced - a broken log, encoding errors or a
        `log_include` hit. It is offered under "unique" instead, where a move
        stays a manual decision.
        """
        replaceable = {
            match.recording.stem for match in self.matches if match.verdict == "better"
        }
        return tuple(
            match for match in self.matches if match.recording.stem not in replaceable
        )

    @property
    def unique(self) -> tuple[PoolRecording, ...]:
        matched = {match.recording.stem for match in self.duplicates}
        return tuple(rec for rec in self.recordings if rec.stem not in matched)

    def match_for(self, stem: str) -> PoolMatch | None:
        return next((match for match in self.matches if match.recording.stem == stem), None)

    def move_candidate(self, stem: str) -> PoolRecording | None:
        """The recording a move request names, matched or not.

        The task lists the recordings the library does not hold as "unique" as
        well - the operator may move those by hand into the working folder.
        """
        return next((recording for recording in self.recordings if recording.stem == stem), None)


def sidecar_fields(path: Path, *, as_written: bool = False) -> dict[str, str]:
    """The `key=value` lines of a DVBViewer `.txt`, first occurrence wins.

    `as_written` keeps the bytes Avior-Go reads instead of the decoded text; the
    name built from those bytes is the one its file names answer to.
    """
    try:
        if not path.is_file():
            return {}
        text = read_text_as_written(path) if as_written else read_text_file(path)
    except OSError:
        return {}
    fields: dict[str, str] = {}
    for line in text.splitlines():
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
    found: list[Path] = []
    for entry in source.iterdir():
        if entry.name != f"{stem}.ts" and not entry.name.startswith(f"{stem}."):
            continue
        try:
            if entry.is_file():
                found.append(entry)
        except OSError:
            # A file the media server still holds open is not a reader's problem.
            continue
    return tuple(sorted(found))


def pool_audio_layout(log_path: Path, window_seconds: int = 25) -> str | None:
    """Return "5.1" or "2.0" from a recording log, None when it does not say."""
    if not log_path.is_file():
        return None
    try:
        text = read_text_file(log_path)
    except OSError:
        return None
    state = multichannel_state(text.splitlines(), max_seconds=window_seconds)
    if state is None:
        return None
    return "5.1" if state else "2.0"


def pool_video_size(log_path: Path, pattern: str) -> tuple[int | None, int | None]:
    """The first "1280x720" in the recording log, None when there is none."""
    if not log_path.is_file():
        return (None, None)
    try:
        text = read_text_file(log_path)
    except OSError:
        return (None, None)
    match = re.search(pattern, text)
    if match is None:
        return (None, None)
    width, height = match.group(1).casefold().split("x", 1)
    try:
        return (int(width), int(height))
    except ValueError:
        return (None, None)


def read_pool_recording(
    source: Path,
    stem: str,
    audio_window_seconds: int = 25,
    resolution_pattern: str = r"\b(\d{3,4}x\d{3,4})\b",
) -> PoolRecording | None:
    parsed = parse_pool_name(f"{stem}.ts")
    if parsed is None:
        return None
    title, channel, recorded_at = parsed
    files = siblings_of(source, stem)
    if not files:
        return None
    fields = sidecar_fields(source / f"{stem}.txt")
    raw_fields = sidecar_fields(source / f"{stem}.txt", as_written=True)
    # The same two lines the planner parses for an airing, so the year means the
    # same thing on both sides.
    info_line, year = txt_info_line_and_year(
        fields.get("Info", ""), fields.get("Description", "")
    )
    raw_info_line, _raw_year = txt_info_line_and_year(
        raw_fields.get("Info", ""), raw_fields.get("Description", "")
    )
    width, height = pool_video_size(source / f"{stem}.log", resolution_pattern)
    planned = planned_seconds(source / f"{stem}.txt")
    return PoolRecording(
        stem=stem,
        title=title,
        channel=channel,
        recorded_at=recorded_at,
        files=files,
        size=sum(entry.stat().st_size for entry in files),
        duration=fields.get("Duration"),
        info_line=info_line,
        year=year,
        audio=pool_audio_layout(source / f"{stem}.log", audio_window_seconds),
        width=width,
        height=height,
        raw_info_line=raw_info_line,
        errors=pool_log_errors(source / f"{stem}.log"),
        planned_seconds=planned or None,
        recorded_seconds=recorded_seconds(source / f"{stem}.log"),
        tolerance_minutes=(
            tolerance_for(planned, DEFAULT_TOLERANCE).minutes if planned else None
        ),
    )


def pool_log_errors(log_path: Path) -> int | None:
    """The `Errors:` sum of a pool recording's log; None when there is no log."""
    if not log_path.is_file():
        return None
    try:
        return count_log_errors(read_text_file(log_path))
    except OSError:
        return None


def pool_identity(recording: PoolRecording, policy: PoolPolicy) -> PoolIdentity:
    """Build the name Avior-Go would have written, exactly as the planner does.

    Title and subtitle go through Avior's `trimName` rules: the name exclusion
    list, the subtitle truncation list, the illegal-character cleanup. A series
    recorded without an episode marker sits in the library without one, so the
    reduced name is a second key. Prefixes and banners the broadcaster prepends
    are dropped, and Avior's strip patterns produce the comparison key it uses.
    The release year counts only when the sidecar names one - and never for an
    episode, whose Info line year is the production year.
    """
    def build(title: str, subtitle: str) -> str:
        return build_avior_output_name(
            title,
            subtitle,
            name_excludes=policy.name_excludes,
            subtitle_excludes=policy.subtitle_excludes,
        ) or title

    name = build(recording.title, recording.info_line or "")
    # A sidecar written in an ANSI code page decodes for display but reaches
    # Avior-Go as bytes, and its file names carry those bytes. The second name is
    # byte-faithful, so its key is the one the library entry answers to.
    written = (
        build(recording.title, recording.raw_info_line or "")
        if recording.raw_info_line is not None
        and recording.raw_info_line != (recording.info_line or "")
        else name
    )

    keys = list(name_keys(name))
    for variant in dict.fromkeys((name, written)):
        episode_only = series_episode_title_only(variant)
        if episode_only:
            keys.extend(name_keys(episode_only))
        stripped = strip_series_prefix(variant, policy.series_prefixes)
        if stripped:
            keys.extend(name_keys(stripped))
        for candidate in strip_series_banner(variant, policy.series_banners):
            if candidate:
                keys.extend(name_keys(candidate))
    keys.extend(name_keys(written))

    strip_keys: tuple[str, ...] = ()
    if policy.strip_patterns:
        strip_keys = tuple(
            dict.fromkeys(
                key
                for key in (
                    duplicate_key(variant, policy.strip_patterns)
                    for variant in (name, written)
                )
                if key
            )
        )

    year = recording.year
    if year is not None and episode_marker(name, policy.episode_patterns):
        year = None

    return PoolIdentity(
        name=name,
        keys=tuple(dict.fromkeys(keys)),
        strip_keys=strip_keys,
        year=year,
    )


def avior_index(
    movies: Sequence[MovieFile], strip_patterns: Sequence[str]
) -> dict[str, tuple[MovieFile, ...]]:
    """Avior-Go's comparison keys over the library."""
    index: dict[str, list[MovieFile]] = {}
    for movie in movies:
        index.setdefault(duplicate_key(movie.path.name, strip_patterns), []).append(movie)
    return {key: tuple(entries) for key, entries in index.items()}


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
    # written "Name (YYYY)". The same second step the planner takes.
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
    quality: QualityConfig | None = None,
    log_reader: Callable[[MovieFile], LogFacts | None] | None = None,
    lower_quality_action: str = "discard",
) -> PoolScan:
    """Match every recording in the pool against the library index.

    Read-only: the scan reports what *could* be moved, and leaves the decision
    to the operator. A name that exists in the library makes the pool recording
    redundant - the rule Avior-Go applies when it decides what to keep. With a
    log reader the same criteria as the timer plan apply: a library copy the plan
    would replace does not make the pool file redundant.
    """
    policy = policy or PoolPolicy()
    recordings: list[PoolRecording] = []
    matches: list[PoolMatch] = []
    errors: list[str] = []
    facts: dict[Path, LogFacts | None] = {}

    def read_log(movie: MovieFile) -> LogFacts | None:
        """One log read per library file, however many pool rows hit it."""
        if movie.path not in facts:
            facts[movie.path] = log_reader(movie)
        return facts[movie.path]

    if not source.is_dir():
        return PoolScan(source=source, archive=archive, errors=(f"pool folder not available: {source}",))

    try:
        entries = sorted(source.iterdir())
    except OSError as exc:
        return PoolScan(source=source, archive=archive, errors=(f"{source}: {exc}",))

    by_avior = avior_index(index.movies, policy.strip_patterns) if policy.strip_patterns else {}
    tiers = quality_tier_index(index.movies, policy.quality_tier_pattern)

    for entry in entries:
        if not entry.is_file() or not entry.name.endswith(".ts") or entry.name.endswith(".INFO.log"):
            continue
        recording = read_pool_recording(
            source, entry.name[:-3], policy.audio_window_seconds
        )
        if recording is None:
            continue
        recordings.append(recording)

        identity = pool_identity(recording, policy)
        for movie in library_candidates(index, identity, by_avior, tiers):
            matches.append(
                PoolMatch(
                    recording=recording,
                    library_path=movie.path,
                    library_size=_safe_size(movie.path),
                    name=identity.name,
                    year=identity.year,
                    library_duration_seconds=movie.duration_seconds,
                    library_width=movie.width,
                    library_height=movie.height,
                    verdict=(
                        quality_verdict(
                            recording,
                            movie,
                            resolution_min_improvement_percent=(
                                quality.resolution_min_improvement_percent if quality else 20
                            ),
                        )
                        if log_reader is None
                        else pool_copy_verdict(
                            recording,
                            movie,
                            read_log,
                            resolution_min_improvement_percent=(
                                quality.resolution_min_improvement_percent if quality else 20
                            ),
                            lower_quality_action=lower_quality_action,
                        )
                    ),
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


# What counts as the recording itself. The pool holds whatever the media server
# wrote; a name-based search for ".ts" missed the .mkv and .mp4 recordings, and
# without a path the row had no play link.
VIDEO_SUFFIXES = frozenset({".ts", ".mkv", ".mp4", ".m2ts", ".mpg", ".mpeg", ".avi", ".mov", ".webm"})


def video_file(files: Iterable[Path]) -> Path | None:
    """The recording among its sidecars, whatever container it uses."""
    return next(
        (entry for entry in files if entry.suffix.casefold() in VIDEO_SUFFIXES),
        None,
    )


def quality_verdict(
    recording: PoolRecording,
    movie: MovieFile,
    *,
    resolution_min_improvement_percent: int = 20,
) -> str:
    """Compare picture and audio quality with an existing library copy.

    Recording length is not a quality dimension. Short-pool completeness is
    evaluated separately against the planned slot using minute-based tolerances.
    """
    pool_pixels = (recording.width or 0) * (recording.height or 0)
    movie_pixels = (movie.width or 0) * (movie.height or 0)
    pool_channels = {"5.1": 6, "2.0": 2}.get(recording.audio or "", 0)
    movie_channels = max(movie.audio_channels or (0,))

    if pool_pixels and movie_pixels:
        pool_rank = pool_pixels + pool_channels * 100_000
        movie_rank = movie_pixels + movie_channels * 100_000
        threshold = max(0, resolution_min_improvement_percent) / 100
        if pool_rank >= movie_rank * (1 + threshold):
            return "better"
        if movie_rank >= pool_rank * (1 + threshold):
            return "worse"
    elif pool_channels and movie_channels:
        # No picture size on one side: the audio still says something.
        if pool_channels > movie_channels:
            return "better"
        if pool_channels < movie_channels:
            return "worse"

    return "equal"


def pool_copy_verdict(
    recording: PoolRecording,
    movie: MovieFile,
    read_log: Callable[[MovieFile], LogFacts | None],
    *,
    resolution_min_improvement_percent: int = 20,
    lower_quality_action: str = "discard",
) -> str:
    """The planner's question for a pool recording: would it be kept at all?

    "better" means the pool file would survive Avior-Go's duplicate handling, so
    it is not redundant: a better recording replaces the copy or is kept beside
    it, and a worse one is kept beside it when `lower_quality_action` says
    `keep` - both are encoded. A worse file with `discard` is thrown away, so it
    stays a duplicate whatever the library log says.

    Otherwise the library copy decides: a missing or unusable log, encoding
    errors or a `log_include` hit make the pool file the replacement the plan
    would record.
    """
    facts = read_log(movie)
    verdict = quality_verdict(
        recording,
        _movie_with_log_quality(movie, facts),
        resolution_min_improvement_percent=resolution_min_improvement_percent,
    )
    if verdict == "worse":
        return verdict if lower_quality_action == "discard" else "better"
    if facts is None or not facts.usable or facts.errors > 0 or facts.include_hits:
        return "better"
    return verdict


def _movie_with_log_quality(
    movie: MovieFile, facts: LogFacts | None
) -> MovieFile:
    """Fill the picture and audio a name-only library index does not carry.

    The walk reads names, so `width`, `height` and `audio_channels` stay empty for
    most entries; the recording log beside the file states them. Without this the
    comparison could only ever answer "equal".
    """
    if facts is None:
        return movie
    channels = movie.audio_channels
    if not channels and facts.multichannel is not None:
        channels = (6,) if facts.multichannel else (2,)
    return replace(
        movie,
        width=movie.width or facts.width,
        height=movie.height or facts.height,
        audio_channels=channels,
    )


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


def move_to_archive(
    scan: PoolScan | ShortScan,
    stems: Iterable[str],
    target: Path | None = None,
) -> MoveOutcome:
    """Move the given recordings - all their files - into the archive folder.

    Used by both tasks: a duplicate the library already holds, and a recording
    that ran shorter than its slot. ``target`` replaces the archive when the
    operator wants the recording worked through elsewhere instead of discarded.
    Only stems the scan returned for a move are accepted, so a stale request can
    never move a file that has since become fine. Nothing is overwritten and
    nothing is deleted.
    """
    wanted = list(dict.fromkeys(stems))
    moved: list[MovedRecording] = []
    skipped: list[tuple[str, str]] = []
    errors: list[tuple[str, str]] = []

    if not wanted:
        return MoveOutcome()

    archive = target if target is not None else scan.archive
    try:
        archive.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return MoveOutcome(errors=((archive.name, f"target folder not writable: {exc}"),))

    for stem in wanted:
        recording = scan.move_candidate(stem)
        if recording is None:
            skipped.append((stem, "not in the last scan"))
            continue

        files = recording.files
        blocked = [entry.name for entry in files if (archive / entry.name).exists()]
        if blocked:
            skipped.append((stem, f"already in the target folder: {', '.join(blocked[:3])}"))
            continue

        moved_files: list[str] = []
        size = recording.size
        for entry in files:
            try:
                shutil.move(str(entry), str(archive / entry.name))
            except OSError as exc:
                errors.append((stem, f"{entry.name}: {exc}"))
                break
            moved_files.append(entry.name)
        else:
            moved.append(MovedRecording(stem=stem, files=tuple(moved_files), bytes=size, target=archive))

    return MoveOutcome(moved=tuple(moved), skipped=tuple(skipped), errors=tuple(errors))


# "13:41:21 / 00:48:20 (~ 4279,34 MB) Stop" - the elapsed value is what was recorded.
ELAPSED = re.compile(r"^\s*\d{2}:\d{2}:\d{2} / (\d{2}:\d{2}:\d{2}) ", re.MULTILINE)

# "[0] Duration=00:45:00" - the slot DVBMS planned.
PLANNED = re.compile(r"^Duration=(\d{2}:\d{2}:\d{2})\r?$", re.MULTILINE)

# "DuplicateLengthCheckModule: no encode - new recording incomplete: ..." - the
# verdict that put the file where it is. The pool folder is filled by a script
# that greps this line, so the card shows the same line. The module exists in
# Avior-Go but is switched off on the current installation, so the line only
# appears in reports written before that change.
DUPE_VERDICT = re.compile(r"^DuplicateLengthCheckModule:\s*(.+?)\r?$", re.MULTILINE)

# "ErrorSkipModule: no encode - file has too many errors (count/allowed): 9/8"
# In the "Module Results" block every module that ran states its answer; the
# decision is the last line that says "no encode". Reports written before the
# duplicate-length module existed (or for files that never reached it) carry only
# this block, and the reason is still the most useful word about the file.
MODULE_LINE = re.compile(r"^([A-Za-z0-9]+Module):\s*(.+?)\r?$", re.MULTILINE)


def module_verdict(info_log: Path) -> str | None:
    """The module line that decided where the file went, as Avior-Go wrote it."""
    try:
        if not info_log.is_file():
            return None
        content = read_text_file(info_log)
    except OSError:
        return None
    block = content.split("Module Results:", 1)
    if len(block) < 2:
        return None
    lines = [
        f"{match.group(1)}: {match.group(2)}"
        for match in MODULE_LINE.finditer(block[1])
    ]
    if not lines:
        return None
    decided = [line for line in lines if "no encode" in line.casefold()]
    return decided[-1] if decided else lines[-1]


def info_log_verdict(info_log: Path) -> str | None:
    """The line Avior-Go wrote about this recording, verbatim.

    The pool folder is filled by a script that greps this line, so the card shows
    the same sentence. The wording differs between Avior-Go versions, so nothing
    parses it.

    The `DupPath` in the same block is deliberately not read: it names the copy of
    a comparison that already happened, and that name is outdated as soon as the
    library file is renamed or moved. Which copy exists now is answered by the
    name search, which asks the current index.
    """
    try:
        if not info_log.is_file():
            return None
        content = read_text_file(info_log)
    except OSError:
        # A sidecar we cannot stat or read carries no verdict; it must not take
        # the whole task down with it.
        return None
    match = DUPE_VERDICT.search(content)
    if match is None:
        return None
    value = match.group(1).strip()
    if value.casefold().startswith("no encode - "):
        value = value[len("no encode - ") :].strip()
    return value or None


def hms_seconds(value: str) -> int | None:
    parts = value.split(":")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    hours, minutes, seconds = (int(part) for part in parts)
    return hours * 3600 + minutes * 60 + seconds


def recorded_seconds(log_path: Path) -> int | None:
    """How long the log says the recording ran: its last elapsed value."""
    if not log_path.is_file():
        return None
    matches = ELAPSED.findall(read_text_file(log_path))
    if not matches:
        return None
    return hms_seconds(matches[-1])


def planned_seconds(txt_path: Path) -> int | None:
    """The slot length from the sidecar, which DVBMS took from the EPG."""
    if not txt_path.is_file():
        return None
    match = PLANNED.search(read_text_file(txt_path))
    return hms_seconds(match.group(1)) if match else None


@dataclass(frozen=True)
class ShortTolerance:
    """Accepted shortfall for one band of planned lengths.

    `below_minutes` is exclusive; a rule without it catches everything longer.
    """

    minutes: int
    below_minutes: int | None = None

    def applies(self, planned: int) -> bool:
        # Inclusive: "up to 10 minutes" covers a 10 minute slot, and the last
        # rule without a limit catches everything longer.
        return self.below_minutes is None or planned <= self.below_minutes * 60


DEFAULT_TOLERANCE = (
    ShortTolerance(below_minutes=10, minutes=2),
    ShortTolerance(below_minutes=60, minutes=3),
    ShortTolerance(below_minutes=90, minutes=4),
    ShortTolerance(below_minutes=120, minutes=5),
    ShortTolerance(minutes=6),
)


def tolerance_for(planned: int, rules: Sequence[ShortTolerance]) -> ShortTolerance:
    """The first band whose limit the planned length stays below."""
    ordered = sorted(rules, key=lambda rule: rule.below_minutes or 10**9)
    for rule in ordered:
        if rule.applies(planned):
            return rule
    return ordered[-1]


@dataclass(frozen=True)
class ShortRecording:
    """One recording that ran shorter than its slot."""

    stem: str
    title: str
    # The name Avior-Go will write for this recording; `title` is what DVBViewer
    # put into the file name.
    name: str
    # Release year from the sidecar, when it names one.
    year: int | None
    channel: str
    recorded_at: datetime
    files: tuple[Path, ...]
    size: int
    planned_seconds: int
    recorded_seconds: int
    tolerance_minutes: int
    # Picture and audio as the recording log names them; used to judge whether
    # the library copy is the better one.
    audio: str | None = None
    width: int | None = None
    height: int | None = None
    # The duplicate-length verdict from the .INFO.log, verbatim.
    verdict: str | None = None

    @property
    def shortfall_seconds(self) -> int:
        return self.planned_seconds - self.recorded_seconds

    @property
    def too_short(self) -> bool:
        """Shorter than the slot by more than the tolerated gap.

        The library is not consulted: a recording that stopped early is broken
        whether or not another copy exists, and the pool is where broken files
        are collected. The move goes to the recycle bin, so nothing is lost.
        """
        return self.shortfall_seconds > self.tolerance_minutes * 60

    @property
    def video_path(self) -> Path | None:
        """The recording itself, without the sidecars that share its stem."""
        return video_file(self.files)


@dataclass(frozen=True)
class ShortMatch:
    """The scan result for one recording: a move candidate or a kept file."""

    recording: ShortRecording
    reason: str


@dataclass(frozen=True)
class ShortScan:
    source: Path
    archive: Path
    recordings: tuple[ShortRecording, ...] = ()
    kept: tuple[ShortRecording, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    errors: tuple[str, ...] = ()
    scanned_at: datetime | None = None
    # A short pool is a pool like any other: its recordings are also checked
    # against the library, because a broken file whose film the library already
    # holds needs no re-encode - it belongs in the recycle bin.
    duplicates: tuple[ShortRecording, ...] = ()
    unique: tuple[ShortRecording, ...] = ()
    # The library copy behind a duplicate, per recording name.
    library_hits: dict[str, MovieFile] = field(default_factory=dict)
    # Recordings whose copy is better than what the library holds: keeping them
    # is the point, so they are never offered for a move.
    better_copies: frozenset[str] = frozenset()

    @property
    def too_short(self) -> tuple[ShortRecording, ...]:
        return tuple(entry for entry in self.recordings if entry.too_short)

    def library_match_for(self, name: str) -> MovieFile | None:
        """The library copy that makes this recording redundant, if any."""
        return self.library_hits.get(name)

    def match_for(self, stem: str) -> ShortMatch | None:
        entry = self.move_candidate(stem)
        if entry is None:
            return None
        if entry.too_short:
            return ShortMatch(recording=entry, reason="shorter than the tolerance")
        return ShortMatch(recording=entry, reason="the library already holds this recording")

    def move_candidate(self, stem: str) -> ShortRecording | None:
        """A recording only moves while it is still too short.

        Nothing is kept back here: the tolerance decides, so a file that grew
        since the last scan stays.
        """
        # Every recording in the pool is a possible move target: the operator
        # picks the row, and the folder list shows what is there. What is not
        # offered for a move is a copy that is better than the library's.
        entry = next((item for item in self.recordings if item.stem == stem), None)
        if entry is None:
            return None
        return None if entry.stem in self.better_copies else entry


def scan_short(
    source: Path,
    archive: Path,
    rules: Sequence[ShortTolerance] = DEFAULT_TOLERANCE,
    policy: PoolPolicy | None = None,
    library: LibraryIndex | None = None,
    quality: QualityConfig | None = None,
    log_reader: Callable[[MovieFile], LogFacts | None] | None = None,
    lower_quality_action: str = "discard",
) -> ShortScan:
    """Compare what was recorded with what the sidecar planned.

    Read-only. The accepted shortfall grows with the slot length, so a five
    minute gap matters for a 45 minute episode and not for a 150 minute film.
    Each entry carries the name Avior-Go would write, so the list reads like the
    library will read once the file is converted.
    """
    policy = policy or PoolPolicy()
    facts: dict[Path, LogFacts | None] = {}

    def read_log(movie: MovieFile) -> LogFacts | None:
        """One log read per library file, however many pool rows hit it."""
        if movie.path not in facts:
            facts[movie.path] = log_reader(movie)
        return facts[movie.path]

    if not source.is_dir():
        return ShortScan(source=source, archive=archive, errors=(f"pool folder not available: {source}",))

    try:
        entries = sorted(source.iterdir())
    except OSError as exc:
        return ShortScan(source=source, archive=archive, errors=(f"{source}: {exc}",))

    recordings: list[ShortRecording] = []
    identities: dict[str, PoolIdentity] = {}
    skipped: list[tuple[str, str]] = []

    for entry in entries:
        if not entry.is_file() or not entry.name.endswith(".ts") or entry.name.endswith(".INFO.log"):
            continue
        stem = entry.name[:-3]
        parsed = parse_pool_name(entry.name)
        if parsed is None:
            skipped.append((stem, "unexpected file name"))
            continue
        title, channel, recorded_at = parsed

        planned = planned_seconds(source / f"{stem}.txt")
        actual = recorded_seconds(source / f"{stem}.log")
        if planned is None or actual is None:
            skipped.append((stem, "no planned duration in the .txt or no runtime in the .log"))
            continue
        if planned <= 0:
            skipped.append((stem, "planned duration is zero"))
            continue

        files = siblings_of(source, stem)
        fields = sidecar_fields(source / f"{stem}.txt")
        raw_fields = sidecar_fields(source / f"{stem}.txt", as_written=True)
        info_line, year = txt_info_line_and_year(
            fields.get("Info", ""), fields.get("Description", "")
        )
        raw_info_line, _raw_year = txt_info_line_and_year(
            raw_fields.get("Info", ""), raw_fields.get("Description", "")
        )
        identity = pool_identity(
            PoolRecording(
                stem=stem,
                title=title,
                channel=channel,
                recorded_at=recorded_at,
                files=files,
                size=0,
                duration=fields.get("Duration"),
                info_line=info_line,
                year=year,
                raw_info_line=raw_info_line,
            ),
            policy,
        )
        video_width, video_height = pool_video_size(
            source / f"{stem}.log", policy.resolution_pattern
        )
        identities[stem] = identity
        info_log = source / f"{stem}.ts.INFO.log"
        verdict = info_log_verdict(info_log) or module_verdict(info_log)
        recordings.append(
            ShortRecording(
                stem=stem,
                title=title,
                name=" ".join(identity.name.split()) or title,
                year=identity.year,
                channel=channel,
                recorded_at=recorded_at,
                files=files,
                # The share can refuse a stat; a size of zero is no reason to
                # lose the whole task.
                size=sum(_safe_size(item) for item in files),
                planned_seconds=planned,
                recorded_seconds=actual,
                tolerance_minutes=tolerance_for(planned, rules).minutes,
                audio=pool_audio_layout(source / f"{stem}.log", policy.audio_window_seconds),
                width=video_width,
                height=video_height,
                verdict=verdict,
            )
        )

    duplicates: list[ShortRecording] = []
    unique: list[ShortRecording] = []
    hits_by_name: dict[str, MovieFile] = {}
    better: set[str] = set()
    if library is not None:
        # The planner's question, with the planner's keys: every name the
        # recording can answer to (title, episode-only, prefixes and banners
        # dropped, Avior's strip key), then the same quality verdict. Comparing
        # one key only missed the copies that differ in a prefix, in the series
        # name or in the release year.
        by_avior = avior_index(library.movies, policy.strip_patterns) if policy.strip_patterns else {}
        tiers = quality_tier_index(library.movies, policy.quality_tier_pattern)
        for recording in recordings:
            # The copy is answered by the name search over the current index. The
            # `DupPath` in Avior-Go's own report names the file of a comparison
            # that already happened and goes stale as soon as that file is renamed.
            hits = library_candidates(library, identities[recording.stem], by_avior, tiers)
            # One copy the recording does not beat is enough: the film is here.
            # A copy the plan would replace keeps the recording unique.
            threshold = quality.resolution_min_improvement_percent if quality else 20
            verdicts = [
                (
                    movie,
                    quality_verdict(
                        recording,
                        movie,
                        resolution_min_improvement_percent=threshold,
                    )
                    if log_reader is None
                    else pool_copy_verdict(
                        recording,
                        movie,
                        read_log,
                        resolution_min_improvement_percent=threshold,
                        lower_quality_action=lower_quality_action,
                    ),
                )
                for movie in hits
            ]
            matches = [movie for movie, verdict in verdicts if verdict != "better"]
            replaced = [movie for movie, verdict in verdicts if verdict == "better"]
            if replaced or not matches:
                if hits:
                    # The recording would replace a copy (better picture, broken
                    # log) or is longer than every copy: keeping it is the point,
                    # so it is never offered for a move.
                    better.add(recording.stem)
                unique.append(recording)
            else:
                duplicates.append(recording)
                hits_by_name[recording.name] = matches[0]

    return ShortScan(
        source=source,
        archive=archive,
        recordings=tuple(recordings),
        kept=tuple(entry for entry in recordings if not entry.too_short),
        skipped=tuple(skipped),
        scanned_at=datetime.now().astimezone(),
        duplicates=tuple(duplicates),
        unique=tuple(unique),
        library_hits=hits_by_name,
        better_copies=frozenset(better),
    )
