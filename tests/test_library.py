from __future__ import annotations

from pathlib import Path

from dvbviewer_timer.library import MediaProbe, MovieFile, MovieIndexCache, ProbeError, scan_library


def probe_stub(_path: Path) -> MediaProbe:
    return MediaProbe(
        duration_seconds=5280.0,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )


def test_scans_nested_movies_and_uses_sidecar_aliases(tmp_path: Path) -> None:
    tv = tmp_path / "media" / "tv"
    movie_dir = tv / "FilmeHD" / "FilmeHD7"
    movie_dir.mkdir(parents=True)
    movie = movie_dir / "Alles gelogen.mkv"
    movie.write_bytes(b"mkv")
    (movie_dir / "Alles gelogen.txt").write_text(
        "[0]\nDate=05.09.2024\nDuration=01:34:00\nTitle=Alles gelogen\nInfo=Familienkomödie\n",
        encoding="utf-8",
    )
    (movie_dir / "Alles gelogen.nfo").write_text(
        "<movie><title>Alles gelogen</title><originaltitle>Alles gelogen</originaltitle><year>2024</year></movie>",
        encoding="utf-8",
    )
    (movie_dir / "Alles gelogen.log").write_text(
        (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (movie_dir / "ignore.mp4").write_bytes(b"not scanned")

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([tv], cache, probe=probe_stub)

    assert index.scanned_roots == (str(tv),)
    assert len(index.movies) == 1
    result = index.movies[0]
    assert result.path == movie
    assert "Alles gelogen" in result.aliases
    assert result.year == 2024
    assert result.log_status == "current"
    # Resolution, audio level and duration come from the current-format log, so
    # ffprobe is not consulted for them. The log records minutes, hence 88m.
    assert result.duration_seconds == 5280.0
    assert result.width == 1280 and result.height == 720
    assert result.audio_channels == (2,)
    assert result.audio_codecs == ()
    assert result.probe_error is None



def test_extracts_avior_title_info_release_year_and_runtime(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    movie = root / "Ach Egon - Spielfilm Deutschland 1961.mkv"
    movie.write_bytes(b"mkv")
    movie.with_suffix(".txt").write_text(
        "[General]\nVersion=1.1\n\n"
        "[Media]\nCreated=30.05.2026 21:51:23\nChannel=SWR BW HD (AC3,deu)\n\n"
        "[0]\nId=8494\nDate=30.05.2026\nTime=21:50:00\n"
        "Duration=01:35:00\nTitle=Ach Egon\nInfo=Spielfilm Deutschland 1961\n"
        "Description=Kinderarzt Dr. Waldemar Weber ist entsetzt.\n\n"
        "[Stats]\nErrors=0\n",
        encoding="utf-8",
    )

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([root], cache, probe=probe_stub)

    result = index.movies[0]
    assert result.canonical_key == "achegon"
    assert result.info_line == "Spielfilm Deutschland 1961"
    assert result.year == 1961
    assert result.txt_duration_minutes == 95



def test_year_collision_suffix_is_removed_from_avior_name_alias(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    movie = root / "Ach Egon (1961) - Spielfilm Deutschland 1961.mkv"
    movie.write_bytes(b"mkv")

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([root], cache, probe=probe_stub)

    assert "Ach Egon - Spielfilm Deutschland 1961" in index.movies[0].aliases

def test_pre_identity_cache_record_is_rebuilt_from_sidecars(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    movie = root / "Cache identity.mkv"
    movie.write_bytes(b"mkv")
    movie.with_suffix(".txt").write_text(
        "[0]\nDuration=01:35:00\nTitle=Ach Egon\nInfo=Spielfilm Deutschland 1961\n",
        encoding="utf-8",
    )
    sidecars = (movie, movie.with_suffix(".log"), movie.with_suffix(".txt"), movie.with_suffix(".nfo"))
    old_fingerprint_parts = []
    for sidecar in sidecars:
        try:
            stat = sidecar.stat()
            old_fingerprint_parts.append(f"{sidecar}:{stat.st_size}:{stat.st_mtime_ns}")
        except FileNotFoundError:
            old_fingerprint_parts.append(f"{sidecar}:missing")
    stale = MovieFile(
        path=movie,
        canonical_key="achegon",
        aliases=("Ach Egon",),
        year=1961,
        log_status="missing",
        metadata=None,
        duration_seconds=5400,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
    )

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        cache.put(movie, "\0".join(old_fingerprint_parts), stale)
        index = scan_library([root], cache, probe=probe_stub)

    assert index.movies[0].info_line == "Spielfilm Deutschland 1961"
    assert index.movies[0].txt_duration_minutes == 95

def test_missing_or_legacy_log_is_marked_for_refresh(tmp_path: Path) -> None:
    root = tmp_path / "media" / "transcoded" / "HD720"
    root.mkdir(parents=True)
    missing = root / "No log.mkv"
    missing.write_bytes(b"mkv")
    legacy = root / "Old log.mkv"
    legacy.write_bytes(b"mkv")
    (root / "Old log.log").write_text(
        "Old Recording Service format\nOriginalPath: old.ts\nRecorded/Length: 88m/94m\n",
        encoding="utf-8",
    )

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([root], cache, probe=probe_stub)

    statuses = {movie.path.name: movie.log_status for movie in index.movies}
    assert statuses == {"No log.mkv": "missing", "Old log.mkv": "outdated"}


def test_movie_probe_cache_invalidates_when_sidecar_changes(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    movie = root / "Cached movie.mkv"
    movie.write_bytes(b"mkv")
    log = root / "Cached movie.log"
    log.write_text("first", encoding="utf-8")
    calls = 0

    def counting_probe(path: Path) -> MediaProbe:
        nonlocal calls
        calls += 1
        return probe_stub(path)

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        scan_library([root], cache, probe=counting_probe)
        scan_library([root], cache, probe=counting_probe)
        assert calls == 1
        log.write_text("second version with changed metadata", encoding="utf-8")
        scan_library([root], cache, probe=counting_probe)

    assert calls == 2

def test_transient_probe_failure_is_not_cached(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    (root / "Movie.mkv").write_bytes(b"mkv")
    calls = 0

    def flaky_probe(path: Path) -> MediaProbe:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProbeError("temporary ffprobe failure")
        return probe_stub(path)

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        first = scan_library([root], cache, probe=flaky_probe)
        second = scan_library([root], cache, probe=flaky_probe)

    assert first.movies[0].probe_error is not None
    assert second.movies[0].probe_error is None
    assert calls == 2


def test_nonexistent_search_root_is_reported(tmp_path: Path) -> None:
    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([tmp_path / "missing"], cache, probe=probe_stub)

    assert index.movies == ()
    assert len(index.scan_errors) == 1
    assert index.scanned_roots == ()


def test_sidecar_lookup_handles_filename_containing_dots(tmp_path: Path) -> None:
    from dvbviewer_timer.library import inspect_movie

    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    # A dot inside the name must not be mistaken for the extension separator.
    movie = root / "Reisen mit Kreta.de - Hotels.mkv"
    movie.write_bytes(b"mkv")
    (root / "Reisen mit Kreta.de - Hotels.log").write_text(
        (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    calls: list[Path] = []
    result = inspect_movie(movie, probe=lambda item: (calls.append(item), probe_stub(item))[1])

    assert result.log_status == "current"
    assert calls == []


def test_sidecar_log_in_cp1252_is_read_not_rejected(tmp_path: Path) -> None:
    """DVBMS writes logs in the Windows ANSI code page on some systems.

    A single umlaut in the header ("BR Süd HD") used to abort the whole scan with
    UnicodeDecodeError, because only OSError was caught.
    """
    from dvbviewer_timer.library import inspect_movie

    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    movie = root / "Biciklo.mkv"
    movie.write_bytes(b"mkv")
    log = (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8")
    log = log.replace("hr-fernsehen HD (AC3,deu)", "BR Süd HD (AC3,deu)")
    (root / "Biciklo.log").write_bytes(log.encode("cp1252"))

    result = inspect_movie(movie, probe=probe_stub)

    assert result.log_status == "current"
    assert result.audio_channels == (2,)


def test_scan_survives_a_file_that_raises(tmp_path: Path) -> None:
    from dvbviewer_timer.library import scan_library

    root = tmp_path / "media" / "tv"
    root.mkdir(parents=True)
    (root / "Gut.mkv").write_bytes(b"mkv")
    (root / "Boese.mkv").write_bytes(b"mkv")

    def probe(item: Path) -> MediaProbe:
        if item.name == "Boese.mkv":
            raise UnicodeDecodeError("utf-8", b"\xfc", 0, 1, "invalid start byte")
        return probe_stub(item)

    with MovieIndexCache(tmp_path / "state.sqlite") as cache:
        index = scan_library([root], cache, probe=probe)

    # The bad file is reported, the good one is still indexed.
    assert len(index.movies) == 1
    assert index.movies[0].path.name == "Gut.mkv"
    assert any("Boese.mkv" in error for error in index.scan_errors)
