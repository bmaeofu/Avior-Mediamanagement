from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from avior_mediamanagement.library import LibraryIndex, MovieFile, name_keys
from avior_mediamanagement.maintenance import (
    DEFAULT_TOLERANCE,
    PoolRecording,
    PoolPolicy,
    library_candidates,
    move_to_archive,
    pool_identity,
    read_pool_recording,
    scan_pool,
    scan_short,
    tolerance_for,
)


def sidecar(path: Path, duration: str, plot: str, info: str = "Spielfilm USA 1940") -> None:
    path.write_text(
        "[General]\nVersion=1.1\n\n[Media]\nCreated=01.11.2026 20:15:07\nChannel=arte HD (deu)\n\n"
        f"[0]\nId=343\nDate=01.11.2026\nTime=20:15:00\nDuration={duration}\nTitle=Rebecca\n"
        f"Info={info}\nDescription={plot}\n",
        encoding="utf-8",
    )


def pool_recording(folder: Path, stem: str, duration: str, plot: str, size: int = 1000) -> None:
    (folder / f"{stem}.ts").write_bytes(b"\0" * size)
    (folder / f"{stem}.log").write_text("arte HD (deu) 01/11/2026\n", encoding="utf-8")
    (folder / f"{stem}.ts.INFO.log").write_text("info\n", encoding="utf-8")
    sidecar(folder / f"{stem}.txt", duration, plot)


def movie(path: Path, duration: str, plot: str, info: str = "Spielfilm USA 1940") -> MovieFile:
    sidecar(path.with_suffix(".txt"), duration, plot, info)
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


from avior_mediamanagement.probe import MediaFacts

_SAME_FACTS = MediaFacts(1920, 1080, 2)


def probe_files(**facts: object):
    """Ein Probe, der je Dateiname antwortet - None heisst "nicht lesbar"."""
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.probe import MediaFacts

    def probe(path: Path):
        value = facts.get(Path(path).name)
        return value if isinstance(value, MediaFacts) else None

    return probe


def library_log(path: Path, errors: int = 0) -> None:
    """A current-format recording log beside a library file, as Avior-Go writes it."""
    path.with_suffix(".log").write_text(
        "Device: DVBViewer\n"
        "EventID: 1, PDC: 2026\n"
        "Timer Name: Rebecca\n"
        "Timer Start: 01.11.2026 20:15:00\n"
        "Timer Duration: 02:05:00\n"
        "arte HD (deu) 01/11/2026\n"
        "20:13:06 / 00:00:00 (~ 0,00 MB) Start\n"
        "21:00:00 / 00:44:00 (~ 10,00 MB) Stop\n"
        "Total Size: 1,00 GB (1000 Bytes)\n"
        f"Errors: {errors}\n",
        encoding="utf-8",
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


def test_a_name_the_library_already_has_is_a_duplicate(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", PLOT)

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert len(scan.recordings) == 1
    assert [match.recording.title for match in scan.duplicates] == ["Rebecca"]
    assert scan.duplicates[0].library_path.name == "Rebecca.mkv"


def test_runtime_and_plot_do_not_matter(tmp_path: Path) -> None:
    """Avior-Go compares names and the year; the sidecar text is not a criterion."""
    pool = tmp_path / "pool"
    pool.mkdir()
    pool_recording(
        pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "00:44:00", "Ganz anderer Text"
    )

    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))

    assert len(scan.duplicates) == 1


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


def test_move_refuses_a_stem_the_scan_never_saw(tmp_path: Path) -> None:
    """Only what the last scan listed may move - a unique recording included."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:45:00", PLOT)
    scan = scan_folder(pool, tmp_path / "archive", index_with())

    outcome = move_to_archive(scan, ["Gibt es nicht_2026-11-01-20-13-06-arte HD (deu)"])

    assert outcome.moved == ()
    assert outcome.skipped[0][1] == "not in the last scan"
    assert (pool / f"{stem}.ts").exists()


def test_move_accepts_a_recording_the_library_does_not_hold(tmp_path: Path) -> None:
    """The task lists those as unique; the operator may still move them."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:45:00", PLOT)
    scan = scan_folder(pool, tmp_path / "archive", index_with())

    outcome = move_to_archive(scan, [stem])

    assert [item.stem for item in outcome.moved] == [stem]
    assert not (pool / f"{stem}.ts").exists()


def test_move_can_land_in_a_configured_folder_instead_of_the_archive(tmp_path: Path) -> None:
    """The second action of a task moves into a working folder, not the bin."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    scan = scan_folder(pool, pool / "_archive", make_index(tmp_path))
    work = tmp_path / "Manual"

    outcome = move_to_archive(scan, [stem], target=work)

    assert [item.target for item in outcome.moved] == [work]
    assert (work / f"{stem}.ts").exists()
    assert not (pool / f"{stem}.ts").exists()
    assert not (pool / "_archive").exists()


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
    assert outcome.skipped[0][1].startswith("already in the target folder")
    assert (archive / f"{stem}.ts").read_bytes() == b"older"
    assert (pool / f"{stem}.ts").exists()


def test_name_is_built_like_avior_writes_it(tmp_path: Path) -> None:
    """The Info line becomes part of the name only when Avior's list keeps it."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Ein Fall für Zwei_2026-11-01-20-13-06-zdf HD (AC3,deu)"
    pool_recording(pool, stem, "00:45:00", PLOT)
    recording = read_pool_recording(pool, stem)

    kept = pool_identity(recording, PoolPolicy())
    trimmed = pool_identity(recording, PoolPolicy(subtitle_excludes=("Spielfilm",)))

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
    # The bare name belongs to the 1999 film; its sidecar has to say so, or the
    # naming library would read the 1940 production line into it as well.
    older = replace(
        movie(library / "Rebecca.mkv", "02:05:00", PLOT, info="Spielfilm USA 1999"), year=1999
    )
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
    other = replace(
        movie(library / "Rebecca.mkv", "02:05:00", PLOT, info="Spielfilm USA 1999"), year=1999
    )
    index = index_with(other)

    scan = scan_folder(pool, pool / "_archive", index)

    assert scan.matches == ()


def short_recording(folder: Path, stem: str, planned: str, recorded: str) -> None:
    (folder / f"{stem}.ts").write_bytes(b"\0" * 1000)
    (folder / f"{stem}.txt").write_text(
        f"[General]\nVersion=1.1\n\n[Media]\nChannel=arte HD (deu)\n\n[0]\nDuration={planned}\nTitle=X\n",
        encoding="utf-8",
    )
    (folder / f"{stem}.log").write_text(
        "arte HD (deu) 01/11/2026\n"
        "20:13:06 / 00:00:00 (~ 0,00 MB) Start\n"
        f"21:00:00 / {recorded} (~ 10,00 MB) Stop\n",
        encoding="utf-8",
    )


def test_tolerance_grows_with_the_planned_length() -> None:
    bands = [(5, 2), (10, 2), (11, 3), (45, 3), (60, 3), (61, 4), (88, 4), (90, 4), (91, 5), (120, 5), (121, 6), (135, 6)]

    assert [tolerance_for(minutes * 60, DEFAULT_TOLERANCE).minutes for minutes, _ in bands] == [
        expected for _, expected in bands
    ]


def test_recording_shorter_than_its_tolerance_is_flagged(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    short_recording(pool, "Kurz_2026-11-01-20-13-06-arte HD (deu)", "00:45:00", "00:31:00")

    scan = scan_short(pool, tmp_path / "archive")

    assert len(scan.recordings) == 1
    assert [entry.title for entry in scan.too_short] == ["Kurz"]
    assert scan.too_short[0].shortfall_seconds == 14 * 60


def test_a_shortfall_within_the_tolerance_is_kept(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    short_recording(pool, "Fast_2026-11-01-20-13-06-arte HD (deu)", "00:45:00", "00:42:30")

    scan = scan_short(pool, tmp_path / "archive")

    assert scan.too_short == ()
    assert [entry.title for entry in scan.kept] == ["Fast"]


def test_a_recording_without_sidecar_data_is_skipped_not_moved(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    (pool / "Ohne_2026-11-01-20-13-06-arte HD (deu).ts").write_bytes(b"\0" * 10)

    scan = scan_short(pool, tmp_path / "archive")

    assert scan.recordings == ()
    assert scan.skipped[0][1].startswith("no planned duration")


def test_moving_a_short_recording_carries_its_files(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Kurz_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "00:45:00", "00:31:00")
    archive = tmp_path / "archive"
    scan = scan_short(pool, archive)

    outcome = move_to_archive(scan, [stem])

    assert [item.stem for item in outcome.moved] == [stem]
    assert sorted(entry.name for entry in archive.iterdir()) == [f"{stem}.log", f"{stem}.ts", f"{stem}.txt"]


def test_an_ansi_sidecar_finds_the_copy_avior_go_named(tmp_path: Path) -> None:
    """DVBViewer wrote the sidecar in a code page; Avior-Go wrote those bytes on disk.

    Avior-Go never transcodes: it reads the bytes and keeps them, so the library
    file name carries the same bytes even though they are not valid UTF-8. The
    sidecar still decodes cleanly for display ("Büdringhausen"), and a comparison
    that only used the decoded name would miss the copy that exists.
    """
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Henker & Richter (16)_2026-11-08-13-28-00-WDR HD Köln (AC3,deu)"
    short_recording(pool, stem, "00:50:00", "00:46:00")
    # cp1252: "ü" is 0xFC, the byte Avior-Go copies into the file name.
    (pool / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[Media]\nChannel=WDR HD Köln\n\n[0]\n"
        "Duration=00:50:00\nTitle=Henker & Richter (16)\n"
        "Info=Die Daltons von Büdringhausen\nCharset=1\n",
        encoding="cp1252",
    )

    # The library name with the same bytes: invalid UTF-8, so Python reads them
    # as lone surrogates, exactly like the sidecar read without a transcode.
    written = "Henker & Richter (16) - Die Daltons von B\udcfcdringhausen.mkv"
    (tmp_path / "library").mkdir()
    library_movie = replace(
        movie(tmp_path / "library" / "Rebecca.mkv", "00:50:00", PLOT),
        path=Path("/media/tv/KrimiHD") / written,
    )
    # The scanner indexes each file under the key of its name, bytes and all.
    library = LibraryIndex(
        movies=(library_movie,),
        by_canonical_key={},
        scan_errors=(),
        by_name_key={name_keys(Path(written).stem)[0]: (library_movie,)},
    )

    scan = scan_short(pool, tmp_path / "archive", policy=DEFAULT_POLICY, library=library)

    assert [entry.stem for entry in scan.duplicates] == [stem]
    # The row keeps the readable name; only the key follows the bytes.
    assert scan.duplicates[0].name == "Henker & Richter (16) - Die Daltons von Büdringhausen"


def test_the_logged_dupe_path_is_not_used_to_find_the_copy(tmp_path: Path) -> None:
    """Avior-Go's `DupPath` names a comparison that already happened.

    It goes stale as soon as the library file is renamed, so the scan asks the
    current index by name. A recording whose name matches nothing stays unique
    even when an old report points at a file - and that report is still shown as
    the row's verdict.
    """
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = (
        "Heiter bis t\u00f6dlich - Henker & Richter (16)_2026-11-08-13-28-00-"
        "WDR HD K\u00f6ln (AC3,deu)"
    )
    short_recording(pool, stem, "00:50:00", "00:46:00")
    (pool / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[Media]\nChannel=WDR HD K\u00f6ln\n\n[0]\n"
        "Duration=00:50:00\nTitle=Heiter bis t\u00f6dlich - Henker & Richter (16)\n",
        encoding="utf-8",
    )
    library_path = "/media/tv/KrimiHD/Henker & Richter/Henker & Richter (16) - Die Daltons von B\u00fcdringhausen.mkv"
    (pool / f"{stem}.ts.INFO.log").write_text(
        "avior-go info\n"
        "avior-go - Sunday 2026-11-08 22:55:08 +0100 CET\n\n"
        f"OriginalPath: /recording_pool/recording/{stem}.ts\n"
        "Recorded/Length: 46m/50m\n"
        "Audio: STEREO\n"
        "EncodeParams: []\n\n"
        "Module Results:\n"
        "LengthModule: noch nicht - ok: r:46m / l:50m (d:8% / t:20%)\n\n"
        "Dupe Module Results:\n"
        f"DupPath: {library_path}\n"
        "DuplicateLengthCheckModule: no encode - new recording incomplete: "
        "46m recorded vs 50m planned (shortfall 4m > tolerance 3m)\n",
        encoding="utf-8",
    )

    (tmp_path / "library").mkdir()
    library_movie = replace(
        movie(tmp_path / "library" / "Henker & Richter (16).mkv", "00:50:00", PLOT),
        path=Path(library_path),
    )
    # The name this recording builds has no library key; only the old path did.
    library = LibraryIndex(
        movies=(library_movie,),
        by_canonical_key={},
        scan_errors=(),
        by_name_key={},
    )

    scan = scan_short(pool, tmp_path / "archive", policy=DEFAULT_POLICY, library=library)

    assert scan.duplicates == ()
    assert [entry.stem for entry in scan.unique] == [stem]
    # No copy matched, so there is nothing to compare.
    assert scan.unique[0].comparison is None


def test_a_year_suffixed_library_copy_counts_for_a_short_recording(tmp_path: Path) -> None:
    """The planner resolves a year collision through the library index.

    Avior-Go writes "Name (YYYY)" when the bare name belongs to another year, so
    the bare name alone finds nothing. The short pool asks the same question as
    the planner, otherwise a copy the library holds reads as unique.
    """
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "01:30:00")
    (pool / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[Media]\nChannel=arte HD (deu)\n\n[0]\n"
        "Duration=02:05:00\nTitle=Rebecca\nInfo=Spielfilm USA 1940\n",
        encoding="utf-8",
    )

    # `movie()` writes the sidecar next to the file, so the folder has to exist.
    (tmp_path / "library").mkdir()
    library_movie = movie(tmp_path / "library" / "Rebecca (1940).mkv", "02:05:00", PLOT)
    library = LibraryIndex(
        movies=(library_movie,),
        by_canonical_key={},
        scan_errors=(),
        by_name_key={"rebecca1940": (library_movie,)},
    )

    scan = scan_short(pool, tmp_path / "archive", policy=DEFAULT_POLICY, library=library)

    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()


def test_a_short_recording_carries_the_name_avior_writes(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "mareTV kompakt_2026-11-01-20-13-06-3sat HD (AC3,deu)"
    short_recording(pool, stem, "00:45:00", "00:31:00")
    # The sidecar helper of the other tests writes no Info line.
    (pool / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[Media]\nChannel=3sat HD\n\n[0]\n"
        "Duration=00:45:00\nTitle=mareTV kompakt\nInfo=Galiciens Musik\n",
        encoding="utf-8",
    )

    scan = scan_short(pool, tmp_path / "archive")

    assert scan.too_short[0].name == "mareTV kompakt - Galiciens Musik"


def test_pool_audio_layout_comes_from_the_recording_log(tmp_path: Path) -> None:
    """The duplicates list shows the same 5.1/2.0 the library column shows."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    log = pool / f"{stem}.log"
    log.write_text(
        "20:15:00 / 00:00:00 arte HD (deu) running\n"
        "20:15:01 / 00:00:01 (~ 0,62 MB) PID 5356: AC3 Audio 5.1, 48 khz, 448 kbps\n"
        "22:20:00 / 02:05:00 (~ 6000,00 MB) Stop\n",
        encoding="utf-8",
    )

    assert read_pool_recording(pool, stem).audio == "5.1"
    assert read_pool_recording(pool, stem, audio_window_seconds=1).audio == "5.1"

    log.write_text(
        "20:15:00 / 00:00:00 arte HD (deu) running\n"
        "20:15:01 / 00:00:01 (~ 0,62 MB) PID 5356: AC3 Audio Stereo, 48 khz, 384 kbps\n",
        encoding="utf-8",
    )
    assert read_pool_recording(pool, stem).audio == "2.0"


def test_pool_audio_is_unknown_without_a_log(tmp_path: Path) -> None:
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    (pool / f"{stem}.log").unlink()

    assert read_pool_recording(pool, stem).audio is None

def test_a_short_pool_also_reports_what_the_library_already_holds(tmp_path: Path) -> None:
    """A broken file the library owns needs no re-encode - it goes to the bin."""
    pool = tmp_path / "pool"
    pool.mkdir()
    short_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", "01:30:00")
    short_recording(pool, "Fremd_2026-11-01-20-13-06-arte HD (deu)", "00:45:00", "00:20:00")
    library = make_index(tmp_path)

    scan = scan_short(pool, tmp_path / "archive", library=library)

    assert len(scan.too_short) == 2
    assert [entry.stem for entry in scan.duplicates] == ["Rebecca_2026-11-01-20-13-06-arte HD (deu)"]
    assert [entry.stem for entry in scan.unique] == ["Fremd_2026-11-01-20-13-06-arte HD (deu)"]
    # The duplicate is offered for a move, not only the too-short ones.
    assert scan.move_candidate("Rebecca_2026-11-01-20-13-06-arte HD (deu)") is not None

def test_a_pool_copy_that_is_better_is_no_duplicate(tmp_path: Path) -> None:
    """Discarding the better picture would throw away the copy worth keeping."""
    from dataclasses import replace

    from avior_mediamanagement.maintenance import PoolRecording, quality_verdict

    library = make_index(tmp_path)
    library_movie = library.movies[0]
    pool = tmp_path / "pool"
    pool.mkdir()
    short_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", "02:04:00")

    scan = scan_short(pool, tmp_path / "archive", library=library)
    assert [entry.stem for entry in scan.duplicates] == ["Rebecca_2026-11-01-20-13-06-arte HD (deu)"]

    same = PoolRecording(
        stem="x", title="Rebecca", channel="arte", recorded_at=scan.recordings[0].recorded_at,
        files=(), size=1, duration="02:05:00", width=1920, height=1080, audio="5.1",
    )
    worse = replace(same, width=1280, height=720, audio="2.0")

    assert quality_verdict(worse, library_movie) == "worse"
    assert quality_verdict(same, library_movie) in {"equal", "better"}

def test_the_audio_class_decides_without_a_threshold(tmp_path: Path) -> None:
    """Documented rule: audio first, by layout class only - never a count.

    A converted library file reports 5.1 although the broadcast was stereo, so
    the copy's log decides. The picture is equal here: no 20 % anywhere.
    """
    from dataclasses import replace

    from avior_mediamanagement.maintenance import PoolRecording, quality_verdict

    library_movie = replace(
        make_index(tmp_path).movies[0], width=1280, height=720, audio_channels=(6,)
    )
    recording = PoolRecording(
        stem="x", title="Rebecca", channel="arte", recorded_at=datetime(2026, 1, 1),
        files=(), size=1, duration="00:29:00", width=1280, height=720, audio="2.0",
    )

    assert quality_verdict(recording, library_movie) == "worse"
    assert quality_verdict(replace(recording, audio="5.1"), library_movie) == "equal"
    assert quality_verdict(
        replace(recording, audio="5.1"), replace(library_movie, audio_channels=(2,))
    ) == "better"


def test_the_picture_improvement_is_the_threshold_the_documentation_names(tmp_path: Path) -> None:
    """Better needs 20 % more pixels; a drop is worse; the same is equal."""
    from dataclasses import replace

    from avior_mediamanagement.maintenance import PoolRecording, quality_verdict

    library_movie = replace(
        make_index(tmp_path).movies[0], width=1280, height=720, audio_channels=(2,)
    )
    recording = PoolRecording(
        stem="x", title="Rebecca", channel="arte", recorded_at=datetime(2026, 1, 1),
        files=(), size=1, duration="00:29:00", width=1280, height=720, audio="2.0",
    )

    assert quality_verdict(recording, library_movie) == "equal"
    assert quality_verdict(replace(recording, width=1360), library_movie) == "equal"
    assert quality_verdict(replace(recording, width=1536), library_movie) == "better"
    assert quality_verdict(replace(recording, width=1024, height=576), library_movie) == "worse"


def test_a_converted_library_file_is_judged_by_its_log(tmp_path: Path) -> None:
    """The probe must not answer for the copy: the encoder invents channels."""
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.maintenance import PoolRecording, library_copy_verdict
    from avior_mediamanagement.probe import MediaFacts

    library_movie = replace(
        make_index(tmp_path).movies[0], width=1280, height=720, audio_channels=(2,)
    )
    recording = PoolRecording(
        stem="x", title="Rebecca", channel="arte", recorded_at=datetime(2026, 1, 1),
        files=(tmp_path / "x.ts",), size=1, duration="00:29:00",
        width=1280, height=720, audio="2.0",
    )

    def probe(_path):
        # The mkv in the library is an AV1/Opus re-encode: 6 channels, 15:07.
        return MediaFacts(width=1280, height=720, audio_channels=6, duration_seconds=907.0)

    def log_facts(_path):
        # Its log names the broadcast: 720p, AC3 stereo.
        return LogFacts(
            current_format=True, complete=True, errors=0, width=1280, height=720,
            duration_seconds=907.0, multichannel=False, include_hits=(),
        )

    name_only = replace(library_movie, width=None, height=None, audio_channels=())
    # The log decides before the stream is asked: two equal files.
    assert library_copy_verdict(recording, name_only, probe, log_facts=log_facts) == "equal"
    # Without a log the probe is the only witness - and its 5.1 makes the copy
    # the better file, although the encoder invented that layout.
    assert library_copy_verdict(recording, name_only, probe) == "better"


def test_error_counts_alone_never_decide_the_verdict(tmp_path: Path) -> None:
    """The pool's defect count is not quality: no picture or sound fact, no verdict."""
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.maintenance import PoolRecording, library_copy_verdict

    movie = replace(
        make_index(tmp_path).movies[0], width=None, height=None, audio_channels=()
    )
    recording = PoolRecording(
        stem="x",
        title="Rebecca",
        channel="arte",
        recorded_at=datetime(2026, 1, 1),
        files=(),
        size=1,
        duration="00:29:00",
        errors=6,
    )
    existing_log = LogFacts(
        current_format=True,
        complete=True,
        errors=7,
        width=None,
        height=None,
        duration_seconds=None,
        multichannel=None,
        include_hits=(),
    )

    # Six pool errors against seven in the copy, but neither file states a
    # picture or a soundtrack - so neither is the better one.
    assert library_copy_verdict(
        recording, movie, None, log_facts=lambda _path: existing_log
    ) == "equal"


def test_pool_log_errors_do_not_change_the_library_verdict(tmp_path: Path) -> None:
    """The verdict is picture and sound only: error counts are a different question."""
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    with (pool / f"{stem}.log").open("a", encoding="utf-8") as handle:
        handle.write("Errors: 2\n")
    library_movie = replace(
        make_index(tmp_path).movies[0], width=1280, height=720, audio_channels=(2,)
    )
    library = index_with(library_movie)
    library_facts = LogFacts(
        current_format=True,
        complete=True,
        errors=0,
        width=1280,
        height=720,
        duration_seconds=None,
        multichannel=False,
        include_hits=(),
    )

    scan = scan_pool(
        pool,
        tmp_path / "archive",
        library,
        DEFAULT_POLICY,
        probe=lambda _path: MediaFacts(1280, 720, 2),
        log_facts=lambda _path: library_facts,
    )

    # Two pool errors against zero in the copy, same picture and sound: equal.
    assert scan.matches[0].verdict == "equal"
    assert scan.duplicates == scan.matches


def test_a_better_pool_copy_remains_in_library_group(tmp_path: Path) -> None:
    """The group is the name match; the verdict names the copy - 720p stereo here."""
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    library = make_index(tmp_path)
    library_facts = LogFacts(
        current_format=True,
        complete=True,
        errors=3,
        width=1280,
        height=720,
        duration_seconds=None,
        multichannel=False,
        include_hits=(),
    )

    scan = scan_pool(
        pool,
        tmp_path / "archive",
        library,
        DEFAULT_POLICY,
        probe=lambda _path: MediaFacts(1920, 1080, 6),
        log_facts=lambda _path: library_facts,
    )

    assert scan.matches[0].verdict == "worse"
    assert scan.duplicates == scan.matches
    assert scan.unique == ()


def test_more_short_pool_errors_do_not_change_the_library_verdict(tmp_path: Path) -> None:
    from avior_mediamanagement.log_metadata import LogFacts
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "02:04:00")
    with (pool / f"{stem}.log").open("a", encoding="utf-8") as handle:
        handle.write("Errors: 2\n")
    library_movie = replace(
        make_index(tmp_path).movies[0], width=1280, height=720, audio_channels=(2,)
    )
    library_facts = LogFacts(
        current_format=True,
        complete=True,
        errors=0,
        width=1280,
        height=720,
        duration_seconds=None,
        multichannel=False,
        include_hits=(),
    )

    scan = scan_short(
        pool,
        tmp_path / "archive",
        library=index_with(library_movie),
        probe=lambda _path: MediaFacts(1280, 720, 2),
        log_facts=lambda _path: library_facts,
    )

    assert scan.duplicates[0].comparison == "equal"
    assert scan.better_copies == frozenset()

def test_duration_difference_alone_does_not_change_pool_quality(tmp_path: Path) -> None:
    from avior_mediamanagement.maintenance import PoolRecording, quality_verdict

    library_movie = replace(
        make_index(tmp_path).movies[0],
        duration_seconds=60 * 60,
        width=None,
        height=None,
        audio_channels=(),
    )
    recording = PoolRecording(
        stem="x",
        title="X",
        channel="arte",
        recorded_at=datetime(2026, 1, 1),
        files=(),
        size=1,
        duration="00:20:00",
        width=None,
        height=None,
        audio=None,
    )

    verdicts = [
        quality_verdict(recording, library_movie),
        quality_verdict(replace(recording, duration="02:00:00"), library_movie),
    ]

    assert verdicts == ["equal", "equal"]

def test_unprobeable_library_match_still_counts_as_in_library(
    tmp_path: Path,
) -> None:
    """An unreadable media file is still a match in the current library index."""
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "02:04:00")
    library = make_index(tmp_path)
    library_name = library.movies[0].path.name

    scan = scan_short(
        pool,
        tmp_path / "archive",
        library=library,
        probe=probe_files(**{library_name: None, f"{stem}.ts": MediaFacts(1920, 1080, 6)}),
    )

    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()
    assert scan.duplicates[0].comparison == "worse"


def test_a_readable_library_copy_still_makes_the_recording_a_duplicate(
    tmp_path: Path,
) -> None:
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "02:04:00")
    library = make_index(tmp_path)
    same = MediaFacts(1920, 1080, 2)

    scan = scan_short(
        pool,
        tmp_path / "archive",
        library=library,
        probe=probe_files(**{library.movies[0].path.name: same, f"{stem}.ts": same}),
    )

    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()
    assert scan.duplicates[0].comparison == "equal"


def test_the_probe_supplies_the_quality_the_index_does_not_hold(tmp_path: Path) -> None:
    """Der Index kennt nur Namen; die Datei sagt, welche Kopie besser ist."""
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "02:04:00")
    library = index_with(
        replace(make_index(tmp_path).movies[0], width=None, height=None, audio_channels=())
    )

    scan = scan_short(
        pool,
        tmp_path / "archive",
        library=library,
        probe=probe_files(
            **{
                library.movies[0].path.name: MediaFacts(1280, 720, 2),
                f"{stem}.ts": MediaFacts(1920, 1080, 6),
            }
        ),
    )

    # Group membership records the library hit; the verdict names the copy.
    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()
    assert scan.duplicates[0].comparison == "worse"
    assert scan.library_match_for(scan.recordings[0].name) == library.movies[0]

def test_a_selected_too_short_better_copy_remains_moveable(tmp_path: Path) -> None:
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2025-11-02-01-38-00-Das Erste HD (AC3,deu)"
    short_recording(pool, stem, "02:14:00", "01:48:00")
    library = index_with(
        replace(make_index(tmp_path).movies[0], width=None, height=None, audio_channels=())
    )

    scan = scan_short(
        pool,
        tmp_path / "archive",
        library=library,
        probe=probe_files(
            **{
                library.movies[0].path.name: MediaFacts(1280, 720, 2),
                f"{stem}.ts": MediaFacts(1920, 1080, 6),
            }
        ),
    )

    assert scan.too_short[0].comparison == "worse"
    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()
    assert scan.better_copies == frozenset({stem})
    outcome = move_to_archive(scan, [stem])
    assert [item.stem for item in outcome.moved] == [stem]
    assert outcome.errors == ()
    assert not (pool / f"{stem}.ts").exists()
    assert (tmp_path / "archive" / f"{stem}.ts").exists()


def test_a_worse_pool_copy_is_not_protected_from_the_move(tmp_path: Path) -> None:
    """The library copy being better must not keep the pool file out of the bin.

    lower_quality_action and higher_quality_action decide what avior-go does with
    a file; they never turn an inferior recording into the better one.
    """
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    short_recording(pool, stem, "02:05:00", "02:04:00")
    library = index_with(
        replace(make_index(tmp_path).movies[0], width=None, height=None, audio_channels=())
    )
    facts = {
        library.movies[0].path.name: MediaFacts(1920, 1080, 6),
        f"{stem}.ts": MediaFacts(1280, 720, 2),
    }

    scan = scan_short(pool, tmp_path / "archive", library=library, probe=probe_files(**facts))

    assert [entry.stem for entry in scan.duplicates] == [stem]
    assert scan.unique == ()
    # The copy has the better picture and the better soundtrack.
    assert scan.duplicates[0].comparison == "better"
    assert scan.better_copies == frozenset()
    # Within the tolerance, yet still recyclable: the library holds the better file.
    assert scan.move_candidate(stem) is not None


def test_unprobeable_library_match_stays_in_library_group(
    tmp_path: Path,
) -> None:
    """The long pool uses library presence for grouping, even without quality facts."""
    from avior_mediamanagement.probe import MediaFacts

    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    library = make_index(tmp_path)

    scan = scan_pool(
        pool,
        tmp_path / "archive",
        library,
        DEFAULT_POLICY,
        probe=probe_files(**{library.movies[0].path.name: None, f"{stem}.ts": MediaFacts(1920, 1080, 6)}),
    )

    assert scan.duplicates == scan.matches
    assert scan.unique == ()


def test_a_pool_recording_reports_its_own_log_errors(tmp_path: Path) -> None:
    """The row shows why the file is suspect; the planner reads the same number."""
    pool = tmp_path / "pool"
    pool.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    with (pool / f"{stem}.log").open("a", encoding="utf-8") as handle:
        handle.write("Errors: 2\nErrors: 1\n")

    recording = read_pool_recording(pool, stem)

    assert recording is not None
    assert recording.errors == 3


@pytest.mark.slow
def test_the_pool_report_names_the_error_count_of_each_row(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from avior_mediamanagement.app import create_app
    from tests.test_app import FakeAviorDb

    pool = tmp_path / "pool"
    pool.mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    stem = "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    pool_recording(pool, stem, "02:05:00", PLOT)
    with (pool / f"{stem}.log").open("a", encoding="utf-8") as handle:
        handle.write("21:30:00 / 02:04:00 (~ 10,00 MB) Stop\nErrors: 4\n")

    library = make_index(tmp_path)
    library_log(library.movies[0].path)

    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
server:
  base_url: http://dvbms:8089
media:
  search_paths: [/media/tv]
channels: []
film_rules: []
maintenance:
  recording_pools:
  - source: {pool.as_posix()}
    archive: {archive.as_posix()}
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: medium
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  timezone: Europe/Berlin
""",
        encoding="utf-8",
    )
    app = create_app(
        config,
        tmp_path / "state",
        start_scheduler=False,
        environment={"LLM_API_KEY": ""},
        require_auth=False,
        avior_db=FakeAviorDb(subtitle_excludes=("Spielfilm",)),
        library_scanner=lambda roots, **_kwargs: library,
        media_probe=probe_files(
            **{
                library.movies[0].path.name: _SAME_FACTS,
                f"{stem}.ts": _SAME_FACTS,
            }
        ),
    )
    app.state.timer_service.last_library = library
    # The name rules are filled from Avior during a cycle; the scan needs them now.
    app.state.timer_service._filename_exclusions = ((), ("Spielfilm",))

    response = TestClient(app).get("/api/maintenance/pools")

    assert response.status_code == 200, response.text
    task = response.json()["tasks"][0]
    assert [entry["stem"] for entry in task["duplicates"]] == [stem]
    row = task["duplicates"][0]
    assert row["errors"] == 4
    assert row["planned_seconds"] == 7500
    assert row["recorded_seconds"] == 7440
    assert row["shortfall_seconds"] == 60
    assert row["tolerance_minutes"] == 6


@pytest.mark.slow
def test_the_pools_endpoint_answers_for_a_short_pool_with_duplicates(tmp_path: Path) -> None:
    """The report of a short pool names duplicates - and must not 500."""
    from fastapi.testclient import TestClient

    from avior_mediamanagement.app import create_app

    pool = tmp_path / "pool"
    pool.mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    short_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", "01:30:00")
    with (pool / "Rebecca_2026-11-01-20-13-06-arte HD (deu).log").open("a", encoding="utf-8") as handle:
        handle.write("20:13:10 / 00:00:04 (~ 0,10 MB) PID 5356: AC3 Audio Stereo, 48 khz, 448 kb/s\n")

    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
server:
  base_url: http://dvbms:8089
media:
  search_paths: [/media/tv]
channels: []
film_rules: []
maintenance:
  short_pools:
  - source: {pool.as_posix()}
    archive: {archive.as_posix()}
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: medium
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  timezone: Europe/Berlin
""",
        encoding="utf-8",
    )
    library = make_index(tmp_path)
    library_log(library.movies[0].path)
    app = create_app(
        config,
        tmp_path / "state",
        start_scheduler=False,
        environment={"LLM_API_KEY": ""},
        require_auth=False,
        library_scanner=lambda roots, **_kwargs: library,
        media_probe=probe_files(
            **{
                library.movies[0].path.name: _SAME_FACTS,
                "Rebecca_2026-11-01-20-13-06-arte HD (deu).ts": _SAME_FACTS,
            }
        ),
    )
    app.state.timer_service.last_library = library

    response = TestClient(app).get("/api/maintenance/pools")

    assert response.status_code == 200, response.text
    task = response.json()["tasks"][0]
    assert task["kind"] == "short"
    assert [entry["stem"] for entry in task["duplicates"]] == [
        "Rebecca_2026-11-01-20-13-06-arte HD (deu)"
    ]
    # The new recording's own layout, not the library copy's.
    assert task["duplicates"][0]["audio"] == "2.0"

@pytest.mark.slow
def test_a_duplicate_row_carries_play_links_for_both_recordings(tmp_path: Path) -> None:
    """The pool file and the library copy are two recordings; both are playable."""
    from fastapi.testclient import TestClient

    from avior_mediamanagement.app import create_app

    pool = tmp_path / "pool"
    pool.mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    short_recording(pool, "Rebecca_2026-11-01-20-13-06-arte HD (deu)", "02:05:00", "01:30:00")

    (tmp_path / "library").mkdir()
    # The real file has to exist under the configured playback root, so the scan
    # can read its recording log; the path map turns it into a link.
    library_movie = movie(tmp_path / "library" / "Rebecca.mkv", "02:05:00", PLOT)
    library_log(library_movie.path)
    library = index_with(library_movie)

    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
server:
  base_url: http://dvbms:8089
media:
  search_paths: [/media/tv]
playback:
  targets:
  - name: desktop
    template: "dvbplay://{{{{path}}}}"
    path_map:
      "/media": 192.168.178.75/media
      "{tmp_path.as_posix()}": 192.168.178.75/appdata
      "{pool.as_posix()}": 192.168.178.75/recording_pool
channels: []
film_rules: []
maintenance:
  short_pools:
  - source: {pool.as_posix()}
    archive: {archive.as_posix()}
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: medium
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  timezone: Europe/Berlin
""",
        encoding="utf-8",
    )
    app = create_app(
        config,
        tmp_path / "state",
        start_scheduler=False,
        environment={"LLM_API_KEY": ""},
        require_auth=False,
        library_scanner=lambda roots, **_kwargs: library,
        media_probe=probe_files(
            **{
                library_movie.path.name: _SAME_FACTS,
                "Rebecca_2026-11-01-20-13-06-arte HD (deu).ts": _SAME_FACTS,
            }
        ),
    )
    app.state.timer_service.last_library = library

    task = TestClient(app).get("/api/maintenance/pools").json()["tasks"][0]
    duplicate = task["duplicates"][0]

    assert duplicate["library_path"].endswith("Rebecca.mkv")
    assert duplicate["play"], "the pool recording must be playable"
    assert duplicate["library_play"], "the library copy must be playable"
    assert duplicate["play"][0]["url"] != duplicate["library_play"][0]["url"]


@pytest.mark.slow
def test_a_matched_pool_row_is_in_library_group_with_its_verdict(tmp_path: Path) -> None:
    """The library group represents the hit; the row carries its quality verdict."""
    from datetime import datetime

    from avior_mediamanagement.app import create_app
    from avior_mediamanagement.maintenance import PoolMatch, PoolRecording, PoolScan
    from tests.test_app import FakeAviorDb

    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
server:
  base_url: http://dvbms:8089
media:
  search_paths: [/media/tv]
channels: []
film_rules: []
maintenance:
  recording_pools:
  - source: {(tmp_path / "TooManyErrors").as_posix()}
    archive: {(tmp_path / "archive").as_posix()}
quality:
  resolution_min_improvement_percent: 20
  audio_accuracy: medium
timer:
  max_open_timers_per_movie: 2
  pre_minutes: 2
  post_minutes: 2
  timezone: Europe/Berlin
""",
        encoding="utf-8",
    )
    app = create_app(
        config,
        tmp_path / "state",
        start_scheduler=False,
        environment={"LLM_API_KEY": ""},
        require_auth=False,
        avior_db=FakeAviorDb(),
    )
    service = app.state.timer_service

    video = Path(
        "/recording_pool/TooManyErrors/Marie Brand und die Leichen im Keller_"
        "2026-11-10-20-13-07-zdf_neo HD (AC3,deu).ts"
    )
    recording = PoolRecording(
        stem=video.stem,
        title="Marie Brand und die Leichen im Keller",
        channel="zdf_neo HD",
        recorded_at=datetime(2026, 11, 10, 20, 13),
        files=(video,),
        size=1024,
        errors=12,
    )
    elsewhere = PoolRecording(
        stem="Fremdes_2026-11-10-20-13-07-zdf_neo HD (AC3,deu)",
        title="Fremdes",
        channel="zdf_neo HD",
        recorded_at=datetime(2026, 11, 10, 20, 13),
        files=(tmp_path / "Fremdes.ts",),
        size=1024,
    )
    match = PoolMatch(
        recording=recording,
        library_path=Path("/media/tv/FilmeHD/Marie Brand und die Leichen im Keller.mkv"),
        library_size=2048,
        name="Marie Brand und die Leichen im Keller",
        year=2026,
        verdict="better",
        library_duration_seconds=5400,
        library_width=1920,
        library_height=1080,
    )
    scan = PoolScan(
        source=video.parent,
        archive=Path("/recording_pool/.Recycle.Bin/TooManyErrors"),
        recordings=(recording, elsewhere),
        matches=(match,),
    )

    report = service.pool_report(scan)

    matched = report["duplicates"]
    assert len(matched) == 1
    assert matched[0]["stem"] == recording.stem
    assert matched[0]["library_path"] == (
        "/media/tv/FilmeHD/Marie Brand und die Leichen im Keller.mkv"
    )
    assert matched[0]["library_duration_minutes"] == 90
    assert matched[0]["library_resolution"] == "1920x1080"
    assert matched[0]["verdict"] == "better"
    rows = {row["stem"]: row for row in report["unique"]}
    assert set(rows) == {elsewhere.stem}
    assert rows[elsewhere.stem]["library_path"] is None
    assert rows[elsewhere.stem]["verdict"] is None


def test_an_unreadable_sidecar_is_not_a_reason_to_fail(tmp_path: Path, monkeypatch) -> None:
    """A log the process cannot read carries no verdict - the task still answers."""
    from avior_mediamanagement import maintenance

    info_log = tmp_path / "recording.ts.INFO.log"
    info_log.write_text("Dupe Module Results:\nDuplicateLengthCheckModule: x\n", encoding="utf-8")

    def unreadable(_path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(maintenance, "read_text_file", unreadable)
    assert maintenance.sidecar_fields(info_log) == {}

    # The share can refuse even the stat; that is no reason either.
    monkeypatch.setattr(Path, "is_file", unreadable, raising=False)
    assert maintenance.sidecar_fields(info_log) == {}


def test_a_short_recording_says_which_copy_is_better(tmp_path: Path) -> None:
    """The verdict of a short pool is the comparison, not the module's line."""
    pool = tmp_path / "rec_too_short"
    pool.mkdir()
    stem = "Der Pathologe_2026-11-14-23-08-00-ONE HD (AC3,deu)"
    short_recording(pool, stem, "01:30:00", "00:25:54")
    (pool / f"{stem}.txt").write_text(
        "[General]\n[0]\nDuration=01:30:00\nTitle=Der Pathologe\nInfo=Spielfilm\n",
        encoding="utf-8",
    )
    (pool / f"{stem}.ts.INFO.log").write_text(
        "Module Results:\nLengthModule: noch nicht - ok\n"
        "ErrorSkipModule: no encode - file has too many errors (count/allowed): 9/8\n",
        encoding="utf-8",
    )

    (tmp_path / "library").mkdir()
    library_movie = movie(tmp_path / "library" / "Der Pathologe.mkv", "01:30:00", PLOT)
    library = LibraryIndex(
        movies=(library_movie,),
        by_canonical_key={},
        scan_errors=(),
        by_name_key={"derpathologe": (library_movie,)},
    )

    scan = scan_short(pool, tmp_path / "archive", policy=DEFAULT_POLICY, library=library)

    entry = scan.duplicates[0]
    # Only the comparison is a quality statement; the .INFO.log is not read.
    assert entry.comparison in {"equal", "worse"}
    assert scan.too_short[0].comparison == entry.comparison


def _index_by_name(*stems: str) -> tuple[LibraryIndex, list[MovieFile]]:
    movies = []
    by_name: dict[str, tuple[MovieFile, ...]] = {}
    for stem in stems:
        entry = MovieFile(
            path=Path(f"/media/tv/DokHD/{stem}.mkv"),
            canonical_key=stem.casefold(),
            aliases=(),
            year=None,
            log_status="current",
            metadata=None,
            duration_seconds=None,
            width=1280,
            height=720,
            audio_codecs=("ac3",),
            audio_channels=(2,),
        )
        movies.append(entry)
        key = name_keys(stem)[0]
        by_name[key] = (*by_name.get(key, ()), entry)
    return (
        LibraryIndex(movies=tuple(movies), by_canonical_key=by_name, scan_errors=(), by_name_key=by_name),
        movies,
    )


def test_a_library_suffix_named_after_the_country_is_the_same_recording() -> None:
    """Avior-Go wrote "Title - Irland_"; the pool file carries only the title."""
    recording = PoolRecording(
        stem="Irlands Küsten, Leben zwischen Land und Meer_2026-12-01-08-53-00-arte HD (deu)",
        title="Irlands Küsten, Leben zwischen Land und Meer",
        channel="arte HD (deu)",
        recorded_at=datetime(2026, 12, 1, 8, 53),
        files=("x.ts",),
        size=0,
        errors=246,
        audio="2.0",
        width=1280,
        height=720,
        planned_seconds=5400,
        recorded_seconds=5400,
        info_line="Irland/Frankreich 2024",
        year=2024,
    )
    index, (copy,) = _index_by_name("Irlands Küsten, Leben zwischen Land und Meer - Irland_")

    hits = library_candidates(
        index, pool_identity(recording, DEFAULT_POLICY), {}, {}, sorted(index.by_name_key)
    )

    assert hits == [copy]


def test_the_prefix_fallback_needs_a_name_that_identifies_the_work() -> None:
    recording = PoolRecording(
        stem="Tatort_2026-12-01-20-15-00-ard HD (deu)",
        title="Tatort",
        channel="ard HD (deu)",
        recorded_at=datetime(2026, 12, 1, 20, 15),
        files=("x.ts",),
        size=0,
        errors=0,
        audio="2.0",
        width=1280,
        height=720,
        planned_seconds=5400,
        recorded_seconds=5400,
        info_line="Krimireihe Deutschland 2026",
        year=2026,
    )
    index, _movies = _index_by_name("Tatort Münster - Erster Fall")

    hits = library_candidates(
        index, pool_identity(recording, DEFAULT_POLICY), {}, {}, sorted(index.by_name_key)
    )

    assert hits == []
