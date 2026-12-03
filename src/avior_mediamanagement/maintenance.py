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

import bisect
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
    normalize_title,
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
# together, so an archive never contains half a recording.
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
    # Normalised sidecar title, without Avior's appended country/year suffix.
    # A library name may carry that suffix ("Title - Irland_"), so the title is
    # the only common prefix the two naming schemes share.
    title_key: str = ""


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
    # The library copy's verdict: better when the copy has the better file.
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
        """Pool recordings with a library match, regardless of quality verdict."""
        return self.matches

    @property
    def unique(self) -> tuple[PoolRecording, ...]:
        """Pool recordings with no match in the current library index."""
        matched = {match.recording.stem for match in self.matches}
        return tuple(
            recording for recording in self.recordings if recording.stem not in matched
        )

    def match_for(self, stem: str) -> PoolMatch | None:
        return next((match for match in self.matches if match.recording.stem == stem), None)

    def move_candidate(self, stem: str) -> PoolRecording | None:
        """The recording a move request names, matched or not.

        The task lists the recordings missing from the library as "unique" as
        well - the operator may move those by hand into the working folder.
        """
        return next((recording for recording in self.recordings if recording.stem == stem), None)


def sidecar_fields(path: Path, *, as_written: bool = False) -> dict[str, str]:
    """The `key=value` lines of a DVBViewer `.txt`, first occurrence wins.

    `as_written` keeps the raw bytes Avior-Go reads (ignoring Unicode decoding); the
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
            # A file the media server still keeps open cannot be read yet.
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
    # A sidecar written in an ANSI code page decodes for display but passes to
    # Avior-Go as raw bytes, and its file names use those bytes. The second name is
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
        title_key=normalize_title(recording.title),
    )


def avior_index(
    movies: Sequence[MovieFile], strip_patterns: Sequence[str]
) -> dict[str, tuple[MovieFile, ...]]:
    """Avior-Go's comparison keys over the library."""
    index: dict[str, list[MovieFile]] = {}
    for movie in movies:
        index.setdefault(duplicate_key(movie.path.name, strip_patterns), []).append(movie)
    return {key: tuple(entries) for key, entries in index.items()}


# A prefix fallback needs a name long enough that it cannot describe half the
# library; short series titles would otherwise pull in every episode.
_PREFIX_KEY_MIN = 10


def library_candidates(
    index: LibraryIndex,
    identity: PoolIdentity,
    by_avior: dict[str, tuple[MovieFile, ...]],
    tiers: dict[str, tuple[MovieFile, ...]],
    ordered_keys: Sequence[str] = (),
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
    if not found and ordered_keys and len(identity.title_key) >= _PREFIX_KEY_MIN:
        # Avior-Go appends a suffix the pool file does not carry ("Title -
        # Irland_", "Title (2_5) - Dänemark_"). The title stays the same work,
        # so a library name that starts with it is the copy.
        start = bisect.bisect_left(ordered_keys, identity.title_key)
        for key in ordered_keys[start:]:
            if not key.startswith(identity.title_key):
                break
            add(index.by_name_key.get(key, ()))
        if found:
            return list(found.values())

    if identity.year is None:
        return list(found.values())

    same_year = [movie for movie in found.values() if movie_year(movie) in (None, identity.year)]
    if same_year:
        return same_year

    # The bare name belongs to a film from another year, so Avior-Go would have
    # written "Name (YYYY)". Mirrors the same second step used by the planner.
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
    probe: Callable[[Path], MediaFacts | None] | None = None,
    log_facts: Callable[[Path], LogFacts | None] | None = None,
) -> PoolScan:
    """Match every recording in the pool against the current library index.

    A name match places a recording in the library group regardless of quality.
    The match includes a separate verdict comparing the pool and library copies.
    The scan is read-only and leaves moves to the operator.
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

    by_avior = avior_index(index.movies, policy.strip_patterns) if policy.strip_patterns else {}
    tiers = quality_tier_index(index.movies, policy.quality_tier_pattern)
    ordered_keys = sorted(index.by_name_key)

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
        for movie in library_candidates(index, identity, by_avior, tiers, ordered_keys):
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
                    verdict=library_copy_verdict(
                        recording,
                        movie,
                        probe,
                        log_facts=log_facts,
                        resolution_min_improvement_percent=(
                            quality.resolution_min_improvement_percent if quality else 20
                        ),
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


# What counts as the recording itself. The pool contains whatever the media server
# wrote; a name-based search for ".ts" missed the .mkv and .mp4 recordings, and
# without a path the row had no play link.
VIDEO_SUFFIXES = frozenset({".ts", ".mkv", ".mp4", ".m2ts", ".mpg", ".mpeg", ".avi", ".mov", ".webm"})


def video_file(files: Iterable[Path]) -> Path | None:
    """The recording among its sidecars, whatever container it uses."""
    return next(
        (entry for entry in files if entry.suffix.casefold() in VIDEO_SUFFIXES),
        None,
    )


def _audio_class(layout: str | None, channels: int = 0) -> str | None:
    """`multichannel`, `stereo` or None - the layout class, never a count."""
    value = (layout or "").strip().casefold()
    if value in {"5.1", "5.0"}:
        return "multichannel"
    if value in {"2.0", "stereo"}:
        return "stereo"
    if channels >= 5:
        return "multichannel"
    if channels == 2:
        return "stereo"
    return None


def quality_verdict(
    recording: PoolRecording,
    movie: MovieFile,
    *,
    resolution_min_improvement_percent: int = 20,
) -> str:
    """Compare picture and audio with a library copy, seen from the pool recording.

    Audio first, and only by layout class: multichannel (5.0 or 5.1) against
    stereo, never a channel count - a re-encode can invent channels that the
    broadcast never had. A difference in the soundtrack ends the comparison.

    Picture: better only when the pixel count improves by
    `resolution_min_improvement_percent`, any drop counts as worse, and the same
    size is equal.

    Recording length is not a quality dimension. Short-pool completeness is
    evaluated separately against the planned slot using minute-based tolerances.
    """
    pool_class = _audio_class(recording.audio)
    copy_class = _audio_class(None, max(movie.audio_channels or (0,)))
    if pool_class and copy_class and pool_class != copy_class:
        return "better" if pool_class == "multichannel" else "worse"

    pool_pixels = (recording.width or 0) * (recording.height or 0)
    copy_pixels = (movie.width or 0) * (movie.height or 0)
    if pool_pixels and copy_pixels:
        threshold = max(0, resolution_min_improvement_percent) / 100
        if pool_pixels >= copy_pixels * (1 + threshold):
            return "better"
        if pool_pixels < copy_pixels:
            return "worse"

    return "equal"


def _pool_copy_verdict(
    recording: PoolRecording | ShortRecording,
    movie: MovieFile,
    probe: Callable[[Path], MediaFacts | None] | None,
    *,
    log_facts: Callable[[Path], LogFacts | None] | None = None,
    resolution_min_improvement_percent: int = 20,
) -> str:
    """Compare picture and audio of the pool recording with the library copy.

    The sidecar supplies the copy's quality only - its log states the layout and
    resolution an indexed entry may lack. Error counts stay out of this
    comparison: they are the pool file's own defect count and a separate
    question from which of the two files is the better one.
    """
    sidecar = log_facts(movie.path) if log_facts is not None else None
    copy_width, copy_height = movie.width, movie.height
    copy_channels = max(movie.audio_channels or (0,))
    pool_width, pool_height, pool_layout = recording.width, recording.height, recording.audio

    if (not (copy_width and copy_height) or not copy_channels) and sidecar is not None:
        copy_width = copy_width or sidecar.width
        copy_height = copy_height or sidecar.height
        copy_channels = copy_channels or (6 if sidecar.multichannel else 2)
    if probe is not None and (not (copy_width and copy_height) or not copy_channels):
        facts = probe(movie.path)
        if facts is not None:
            copy_width = copy_width or facts.width
            copy_height = copy_height or facts.height
            copy_channels = copy_channels or facts.audio_channels
    if probe is not None and not ((copy_width and copy_height) or copy_channels):
        return "better"

    if probe is not None and not ((pool_width and pool_height) or pool_layout):
        video = video_file(recording.files)
        facts = probe(video) if video is not None else None
        if facts is not None:
            pool_width = pool_width or facts.width
            pool_height = pool_height or facts.height
            pool_layout = pool_layout or audio_layout(facts.audio_channels)

    return quality_verdict(
        replace(recording, width=pool_width, height=pool_height, audio=pool_layout),
        replace(
            movie,
            width=copy_width,
            height=copy_height,
            audio_channels=(copy_channels,) if copy_channels else (),
        ),
        resolution_min_improvement_percent=resolution_min_improvement_percent,
    )


# The same comparison read from the library side: the pool's "better" is the
# copy's "worse".
_LIBRARY_VERDICT = {"better": "worse", "worse": "better", "equal": "equal"}


def library_copy_verdict(
    recording: PoolRecording | ShortRecording,
    movie: MovieFile,
    probe: Callable[[Path], MediaFacts | None] | None,
    *,
    log_facts: Callable[[Path], LogFacts | None] | None = None,
    resolution_min_improvement_percent: int = 20,
) -> str:
    """How the library copy compares with the pool recording - the "Existing verdict".

    "better" means the copy is the better file: a multichannel soundtrack where
    the recording has stereo, the higher resolution, or both together; "worse"
    is the reverse case, "equal" when neither side wins. Strictly a property of
    the two files - `lower_quality_action` and `higher_quality_action` say what
    avior-go does with a file and never change which of the two is the better one.
    """
    return _LIBRARY_VERDICT[
        _pool_copy_verdict(
            recording,
            movie,
            probe,
            log_facts=log_facts,
            resolution_min_improvement_percent=resolution_min_improvement_percent,
        )
    ]


def audio_layout(channels: int) -> str | None:
    """The two layouts Avior-Go names in a file name."""
    if channels >= 6:
        return "5.1"
    if channels == 2:
        return "2.0"
    return None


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

    Used by both tasks: a duplicate the library already has, and a recording
    that ran shorter than its slot. ``target`` replaces the archive when the
    operator wants the recording processed elsewhere without discarding it.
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
    # The `Errors:` sum from this recording's own log.
    errors: int | None = None
    # The library copy's verdict: "better" when the copy is the better file,
    # "worse" when this recording is, "equal" when neither wins. Without a copy
    # there is nothing to compare.
    comparison: str | None = None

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
    # has needs no re-encode and belongs in the recycle bin.
    duplicates: tuple[ShortRecording, ...] = ()
    unique: tuple[ShortRecording, ...] = ()
    # One indexed library copy per recording name, regardless of which copy is better.
    library_hits: dict[str, MovieFile] = field(default_factory=dict)
    # Recordings whose picture or sound beats the library copy they match:
    # keeping them is the point, so they are not offered for a move.
    better_copies: frozenset[str] = frozenset()

    @property
    def too_short(self) -> tuple[ShortRecording, ...]:
        return tuple(entry for entry in self.recordings if entry.too_short)

    def library_match_for(self, name: str) -> MovieFile | None:
        """The indexed library copy, whether or not the pool copy is a duplicate."""
        return self.library_hits.get(name)

    def match_for(self, stem: str) -> ShortMatch | None:
        entry = self.move_candidate(stem)
        if entry is None:
            return None
        if entry.too_short:
            return ShortMatch(recording=entry, reason="shorter than the tolerance")
        return ShortMatch(recording=entry, reason="the library already holds this recording")

    def move_candidate(self, stem: str) -> ShortRecording | None:
        """The selected pool recording, unless a better copy is protected.

        An incomplete recording is still recyclable even when its picture is
        better than the library copy; its shortfall is the operator's reason to
        remove it.
        """
        entry = next((item for item in self.recordings if item.stem == stem), None)
        if entry is None:
            return None
        if entry.stem in self.better_copies and not entry.too_short:
            return None
        return entry


def scan_short(
    source: Path,
    archive: Path,
    rules: Sequence[ShortTolerance] = DEFAULT_TOLERANCE,
    policy: PoolPolicy | None = None,
    library: LibraryIndex | None = None,
    quality: QualityConfig | None = None,
    probe: Callable[[Path], MediaFacts | None] | None = None,
    log_facts: Callable[[Path], LogFacts | None] | None = None,
) -> ShortScan:
    """Compare what was recorded with what the sidecar planned.

    Read-only. The accepted shortfall grows with the slot length, so a five
    minute gap matters for a 45 minute episode and not for a 150 minute film.
    Each entry includes the name Avior-Go would write, so the list reads like the
    library will read once the file is converted.
    """
    policy = policy or PoolPolicy()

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
                errors=pool_log_errors(source / f"{stem}.log"),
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
        ordered_keys = sorted(library.by_name_key)
        for recording_index, recording in enumerate(recordings):
            # The copy is answered by the name search over the current index. The
            # `DupPath` in Avior-Go's own report names the file of a comparison
            # that already happened and goes stale as soon as that file is renamed.
            hits = library_candidates(
                library, identities[recording.stem], by_avior, tiers, ordered_keys
            )
            # Group membership depends on the library match, not its verdict.
            threshold = quality.resolution_min_improvement_percent if quality else 20
            verdicts = [
                (
                    movie,
                    library_copy_verdict(
                        recording,
                        movie,
                        probe,
                        log_facts=log_facts,
                        resolution_min_improvement_percent=threshold,
                    ),
                )
                for movie in hits
            ]
            if hits:
                hits_by_name.setdefault(recording.name, hits[0])
            # "worse" is the library copy's verdict, so this recording is the
            # better file and must survive the recycle bin.
            replaced = [movie for movie, verdict in verdicts if verdict == "worse"]
            # Prefer a copy this recording does not beat; if it beats them all,
            # the first one names the comparison.
            decided = next(
                (verdict for _movie, verdict in verdicts if verdict != "worse"), None
            ) or next((verdict for _movie, verdict in verdicts), None)
            if replaced:
                better.add(recording.stem)
            if hits:
                compared = replace(recording, comparison=decided)
                recordings[recording_index] = compared
                duplicates.append(compared)
            else:
                unique.append(recording)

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
