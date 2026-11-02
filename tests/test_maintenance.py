from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from dvbviewer_timer.library import LibraryIndex, MovieFile
from dvbviewer_timer.maintenance import (
    PoolPolicy,
    move_to_archive,
    pool_identity,
    read_pool_recording,
    scan_pool,
)


def sidecar(path: Path, duration: str, plot: str) -> None:
    path.write_text(
        "[General]\nVersion=1.1\n\n[Media]\nCreated=01.11.2026 20:15:07\nChannel=arte HD (deu)\n\n"
        f"[0]\nId=343\nDate=01.11.2026\nTime=20:15:00\nDuration={duration}\nTitle=Rebecca\n"
        f"Info=Spielfilm USA 1940\nDescription={plot}\n",
        encoding="utf-8",
    )


def pool_recording(folder: Path, stem: str, duration: str, plot: str, size: int = 1000) -> None:
    (folder / f"{stem}.ts").write_bytes(b"\0" * size)
    (folder / f"{stem}.log").write_text("arte HD (deu) 01/11/2026\n", encoding="utf-8")
    (folder / f"{stem}.ts.INFO.log").write_text("info\n", encoding="utf-8")
    sidecar(folder / f"{stem}.txt", duration, plot)


def movie(path: Path, duration: str, plot: str) -> MovieFile:
    sidecar(path.with_suffix(".txt"), duration, plot)
    path.write_bytes(b"\0" * 500)
    return MovieFile(
        path=path,
        canonical_key="rebecca",
        aliases=(),
        year=1940,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )


def index_with(*movies: MovieFile) -> LibraryIndex:
    by_key: dict[str, tuple[MovieFile, ...]] = {}
    for entry in movies:
        by_key[entry.canonical_key] = (*by_key.get(entry.canonical_key, ()), entry)
    return LibraryIndex(
        movies=tuple(movies),
        by_canonical_key=by_key,
        scan_errors=(),
        by_name_key=by_key,
    )


def make_index(tmp_path: Path, duration: str = "02:05:00", plot: str = "Hitchcocks schwärzestes Märchen") -> LibraryIndex:
    library = tmp_path / "library" / "Rebecca.mkv"
    library.parent.mkdir(parents=True, exist_ok=True)
    return index_with(movie(library, duration, plot))


PLOT = "Hitchcocks schwärzestes Märchen"

# Avior's sub_exclude list truncates the Info line at "Spielfilm", which is why
# a film keeps its bare name in the library. The tests pass the same rule.
DEFAULT_POLICY = PoolPolicy(subtitle_excludes=("Spielfilm",))


def scan_folder(folder: Path, archive: Path, index: LibraryIndex, policy: PoolPolicy = DEFAULT_POLICY):
    return scan_pool(folder, archive, index, policy)


def test_identical_runtime_and_plot_counts_as_duplicate(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", PLOT)

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert len(scan.recordings) == 1
    assert [match.recording.title for match in scan.duplicates] == ["Rebecca"]
    assert scan.candidates == ()
    assert scan.duplicates[0].library_path.name == "Rebecca.mkv"


def test_same_series_but_other_plot_is_only_a_candidate(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", "Ein anderer Fall")

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert scan.duplicates == ()
    assert len(scan.candidates) == 1
    assert scan.candidates[0].reason == "same runtime, different plot - another episode of the series"


def test_slot_length_within_the_tolerance_is_a_duplicate(tmp_path: Path) -> None:
    """Two airings of one film differ by minutes; the EPG never repeats itself."""
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:12:00", PLOT)

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert len(scan.duplicates) == 1


def test_other_runtime_is_only_a_candidate(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:45:00", PLOT)

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert scan.duplicates == ()
    assert scan.candidates[0].reason == "different runtime - another cut or another airing"


def test_recording_without_library_entry_stays_unique(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Fremdes_2026-11-01-20-13-06-arte HD (deu)", "01:00:00", PLOT)

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert scan.matches == ()
    assert [entry.title for entry in scan.unique] == ["Fremdes"]


def test_missing_pool_folder_is_reported_not_raised(tmp_path: Path) -> None:
    scan = scan_folder(tmp_path / "nope", tmp_path / "archive", make_index(tmp_path))

    assert scan.recordings == ()
    assert "pool folder not available" in scan.errors[0]


def test_move_carries_every_sibling_into_the_archive(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    archive = tmp_path / "archive"
    scan = scan_folder(pool, archive, make_index(tmp_path))

    outcome = move_to_archive(scan, [stem])

    assert [item.stem for item in outcome.moved] == [stem]
    assert sorted(item.name for item in pool.iterdir()) == []
    assert sorted(entry.name for entry in archive.iterdir()) == [
        f"{stem}.log",
        f"{stem}.ts",
        f"{stem}.ts.INFO.log",
        f"{stem}.txt",
    ]
    assert outcome.freed > 0


def test_move_refuses_a_candidate_that_is_not_identical(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:45:00", PLOT)
    scan = scan_folder(pool, tmp_path / "archive", make_index(tmp_path))

    outcome = move_to_archive(scan, [stem])

    assert outcome.moved == ()
    assert outcome.skipped[0][1].startswith("different runtime")
    assert (pool / f"{stem}.ts").exists()


def test_move_never_overwrites_an_archived_recording(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / f"{stem}.ts").write_bytes(b"older")
    scan = scan_folder(pool, archive, make_index(tmp_path))

    outcome = move_to_archive(scan, [stem])

    assert outcome.moved == ()
    assert outcome.skipped[0][1].startswith("already in the archive")
    assert (archive / f"{stem}.ts").read_bytes() == b"older"
    assert (pool / f"{stem}.ts").exists()


def test_move_ignores_unknown_stems(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    scan = scan_folder(pool, tmp_path / "archive", make_index(tmp_path))

    outcome = move_to_archive(scan, ["gibt-es-nicht"])

    assert outcome.moved == ()
    assert outcome.skipped == (("gibt-es-nicht", "not in the last scan"),)


def test_strip_pattern_finds_a_library_name_that_dropped_the_prefix(tmp_path: Path) -> None:
    """Avior-Go compares after stripping, so "Terra X - Mars" matches "Mars.mkv"."""
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Terra X - Mars_2026-11-01-20-13-06-arte HD (deu)", "00:45:00", PLOT)

    library = tmp_path / "library" / "Mars.mkv"
    library.parent.mkdir(parents=True, exist_ok=True)
    mars = MovieFile(
        path=library,
        canonical_key="mars",
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )
    sidecar(library.with_suffix(".txt"), "00:45:00", PLOT)
    library.write_bytes(b"\0" * 500)
    index = index_with(mars)

    without = scan_folder(pool, pool / "_archive", index)
    with_pattern = scan_folder(
        pool,
        pool / "_archive",
        index,
        PoolPolicy(subtitle_excludes=("Spielfilm",), strip_patterns=(r"^Terra X\s*-\s*",)),
    )

    assert without.duplicates == ()
    assert len(with_pattern.duplicates) == 1


def test_name_is_built_like_avior_writes_it(tmp_path: Path) -> None:
    """The Info line becomes part of the name only when Avior's list keeps it."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Ein Fall für Zwei_2026-11-01-20-13-06-zdf HD (AC3,deu)"
    pool_recording(pool, stem, "00:45:00", PLOT)
    recording = read_pool_recording(pool, stem)

    kept = pool_identity(recording, PoolPolicy())
    trimmed = pool_identity(recording, PoolPolicy(subtitle_excludes=("Spielfilm",)))

    # The sidecar's Info line is "Spielfilm USA 1940", so it survives without a
    # list and disappears once Avior's exclusion matches it.
    assert kept.name == "Ein Fall für Zwei - Spielfilm USA 1940"
    assert trimmed.name == "Ein Fall für Zwei"


def test_year_suffix_is_tried_when_the_bare_name_belongs_to_another_year(tmp_path: Path) -> None:
    """Avior writes "Name (YYYY)" once another film owns the bare name."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)

    library = tmp_path / "library"
    library.mkdir(exist_ok=True)
    older = replace(movie(library / "Rebecca.mkv", "02:05:00", PLOT), year=1999)
    newer = replace(
        movie(library / "Rebecca (1940).mkv", "02:05:00", PLOT), canonical_key="rebecca1940"
    )
    index = index_with(older, newer)

    scan = scan_folder(pool, pool / "_archive", index)

    assert len(scan.duplicates) == 1
    assert scan.duplicates[0].library_path.name == "Rebecca (1940).mkv"


def test_a_different_year_is_not_the_same_film(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)

    library = tmp_path / "library"
    library.mkdir(exist_ok=True)
    other = replace(movie(library / "Rebecca.mkv", "02:05:00", PLOT), year=1999)
    index = index_with(other)

    scan = scan_folder(pool, pool / "_archive", index)

    assert scan.matches == ()


def test_reworded_and_reordered_description_still_counts_as_the_same_film(tmp_path: Path) -> None:
    """A broadcaster rewrites its text between airings; the words stay the same."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(
        pool,
        stem,
        "02:05:00",
        "Eine junge Amerikanerin heiratet einen Witwer. Auf Manderley ist seine tote Frau allgegenwärtig.",
    )
    index = make_index(
        tmp_path,
        "02:05:00",
        "Auf Manderley ist seine tote Frau allgegenwärtig. Eine junge Amerikanerin heiratet einen Witwer.",
    )

    scan = scan_folder(pool, pool / "_archive", index)

    assert len(scan.duplicates) == 1


def test_a_partially_rewritten_description_with_another_focus_stays_for_review(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(
        pool,
        stem,
        "02:05:00",
        "In dieser Folge kommt Uwe B. an Bord des Hausboots. Er sucht dringend Hilfe nach einem Unfall.",
    )
    index = make_index(
        tmp_path,
        "02:05:00",
        "In dieser Folge kommt Sabine B. an Bord der Praxis. Ihre Erkrankung nennt sie selbst mysteriös.",
    )

    scan = scan_folder(pool, pool / "_archive", index)

    assert scan.duplicates == ()
    assert len(scan.candidates) == 1


def test_a_banner_in_the_pool_name_is_dropped_like_the_library_did(tmp_path: Path) -> None:
    """The library answers to the short name; the pool name may still carry it."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Heiter bis tödlich - Zwischen den Zeilen (7) - Elvis lebt_2026-11-01-20-13-06-WDR HD (AC3,deu)"
    pool_recording(pool, stem, "00:45:00", PLOT)

    library = tmp_path / "library" / "Zwischen den Zeilen (7) - Elvis lebt.mkv"
    library.parent.mkdir(parents=True, exist_ok=True)
    short = MovieFile(
        path=library,
        canonical_key="zwischendenzeilen7elvislebt",
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )
    sidecar(library.with_suffix(".txt"), "00:45:00", PLOT)
    library.write_bytes(b"\0" * 500)

    without = scan_folder(pool, pool / "_archive", index_with(short))
    with_prefix = scan_folder(
        pool,
        pool / "_archive",
        index_with(short),
        PoolPolicy(
            subtitle_excludes=("Spielfilm",),
            series_prefixes=(r"^heiter\s+bis\s+t[oö]dlich\s*-?\s*",),
        ),
    )

    assert without.duplicates == ()
    assert len(with_prefix.duplicates) == 1
