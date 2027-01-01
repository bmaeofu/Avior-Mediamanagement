from __future__ import annotations

from pathlib import Path

import pytest

from avior_mediamanagement.library import (
    name_keys,
    nfo_details,
    nfo_score,
    normalize_title,
    scan_library,
)


def make_recording(root: Path, stem: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{stem}.mkv"
    path.write_bytes(b"mkv")
    return path


def test_scan_indexes_every_mkv_by_file_name(tmp_path: Path) -> None:
    tv = tmp_path / "media" / "tv"
    movie_dir = tv / "FilmeHD" / "FilmeHD7"
    movie = make_recording(movie_dir, "Alles gelogen (2024) - Spielfilm Deutschland 2024")
    make_recording(movie_dir, "Zweiter Film")
    (movie_dir / "ignore.txt").write_bytes(b"not scanned")

    index = scan_library([tv])

    assert index.scanned_roots == (str(tv),)
    assert len(index.movies) == 2
    assert movie in {entry.path for entry in index.movies}
    assert index.scan_errors == ()


def test_scan_indexes_mp4_although_it_is_never_an_acceptable_copy(tmp_path: Path) -> None:
    """Searchable and playable, but the planner compares .mkv only."""
    tv = tmp_path / "media" / "tv"
    movie_dir = tv / "FilmeHD" / "FilmeHD7"
    mkv = make_recording(movie_dir, "Ein Film")
    mp4 = movie_dir / "Ein Film.mp4"
    mp4.write_bytes(b"")

    index = scan_library([tv])

    # Both are indexed; that an .mp4 never stops a recording is checked in the
    # planner tests, against the rule itself rather than a copy of it.
    assert {entry.path for entry in index.movies} == {mkv, mp4}


def test_scan_carries_the_nfo_modification_time_into_the_saved_index(tmp_path: Path) -> None:
    from avior_mediamanagement.library import library_from_payload, library_payload

    root = tmp_path / "media" / "tv"
    video = make_recording(root, "Film")
    nfo = video.with_suffix(".nfo")
    nfo.write_text("<movie><nfostatus>Check nfo file</nfostatus></movie>", encoding="utf-8")

    index = scan_library([root])
    scanned = index.by_path[video.as_posix()]
    assert scanned.nfo_modified == nfo.stat().st_mtime

    restored = library_from_payload(library_payload(index))
    assert restored is not None
    assert restored.by_path[video.as_posix()].nfo_modified == scanned.nfo_modified


def test_an_old_directory_cache_relists_and_reads_the_current_nfo_time(tmp_path: Path) -> None:
    import os

    root = tmp_path / "media" / "tv"
    video = make_recording(root, "Film")
    nfo = video.with_suffix(".nfo")
    nfo.write_text("<movie/>", encoding="utf-8")
    cache: dict[str, dict[str, object]] = {}
    scan_library([root], directory_cache=cache)
    cache[str(root)].pop("nfo_modified")

    newer = nfo.stat().st_mtime + 100
    os.utime(nfo, (newer, newer))
    updated = scan_library([root], directory_cache=cache)

    assert updated.by_path[video.as_posix()].nfo_modified == newer


def test_scan_carries_all_sidecar_metadata_into_the_index(tmp_path: Path) -> None:
    import os

    from avior_mediamanagement.library import library_from_payload, library_payload

    root = tmp_path / "media" / "tv"
    video = make_recording(root, "Film")
    txt = root / "Film.txt"
    log = root / "Film.log"
    older_log = root / "Film.mkv.log"
    nfo = root / "Film.nfo"
    plot = root / "Film.plot.txt"
    poster = root / "Film-poster.jpg"
    for path in (txt, log, older_log, nfo, plot, poster):
        path.write_bytes(b"sidecar")
    newer = log.stat().st_mtime + 10
    os.utime(log, (newer, newer))
    cache: dict[str, dict[str, object]] = {}

    index = scan_library([root], directory_cache=cache)
    scanned = index.by_path[video.as_posix()]

    assert scanned.sidecars_scanned
    assert scanned.txt_modified == txt.stat().st_mtime
    assert scanned.log_modified == newer
    assert scanned.sidecar_signature
    assert scanned.nfo_modified == nfo.stat().st_mtime
    restored = library_from_payload(library_payload(index))
    assert restored is not None
    assert restored.by_path[video.as_posix()].sidecar_signature == scanned.sidecar_signature
    assert restored.by_path[video.as_posix()].sidecars_scanned

    # A sibling that no metadata parser knows (Kodi artwork) still changes the
    # fingerprint; replacing the cached directory forces a fresh listing.
    cache.clear()
    poster.write_bytes(b"new poster")
    newer = poster.stat().st_mtime + 10
    os.utime(poster, (newer, newer))
    next_index = scan_library([root], directory_cache=cache)
    assert next_index.by_path[video.as_posix()].sidecar_signature != scanned.sidecar_signature


def test_an_old_directory_cache_relists_and_reads_the_current_sidecar_time(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    video = make_recording(root, "Film")
    txt = root / "Film.txt"
    txt.write_bytes(b"old")
    cache: dict[str, dict[str, object]] = {}
    scan_library([root], directory_cache=cache)
    cache[str(root)].pop("sidecar_modified")
    older = txt.stat().st_mtime
    import os

    newer = older + 100
    os.utime(txt, (newer, newer))

    updated = scan_library([root], directory_cache=cache)

    assert updated.by_path[video.as_posix()].txt_modified == newer


def test_scan_does_not_open_sidecars(tmp_path: Path) -> None:
    """The walk must stay a name-only pass; sidecars are not read at all."""
    root = tmp_path / "media" / "tv"
    make_recording(root, "Nur der Name")
    # A sidecar that would break the scan if it were read.
    (root / "Nur der Name.log").write_bytes(b"\xff\xfe not utf-8 and not a log")
    (root / "Nur der Name.txt").write_bytes(b"\xff\xfe broken")

    index = scan_library([root])

    assert len(index.movies) == 1
    assert index.scan_errors == ()
    entry = index.movies[0]
    assert entry.log_status == "unknown"
    assert entry.metadata is None
    assert entry.duration_seconds is None


def test_index_has_a_path_lookup(tmp_path: Path) -> None:
    """Claim checks answer from a path map instead of scanning the library."""
    tv = tmp_path / "media" / "tv"
    first = make_recording(tv, "Erster Film")
    second = make_recording(tv, "Zweiter Film")

    index = scan_library([tv])

    assert index.by_path[first.as_posix()].path == first
    assert index.by_path[second.as_posix()].modified == second.stat().st_mtime


def test_name_index_maps_every_key_to_its_recording(tmp_path: Path) -> None:
    root = tmp_path / "media" / "tv"
    movie = make_recording(root, "Interstellar (2014)")

    index = scan_library([root])

    for key in name_keys(movie.stem):
        assert movie in {entry.path for entry in index.by_name_key[key]}


def test_nonexistent_search_root_is_reported(tmp_path: Path) -> None:
    missing = tmp_path / "media" / "absent"

    index = scan_library([missing])

    assert index.movies == ()
    assert any("not accessible" in error for error in index.scan_errors)
    assert index.scanned_roots == ()


def test_scan_reports_a_count_per_root(tmp_path: Path) -> None:
    first = tmp_path / "media" / "tv"
    second = tmp_path / "media" / "transcoded" / "SD"
    make_recording(first, "Eins")
    make_recording(first, "Zwei")
    make_recording(second, "Drei")

    index = scan_library([first, second])

    assert index.root_counts == {str(first): 2, str(second): 1}
    assert len(index.movies) == 3
    assert index.scanned_at is not None

def test_partial_rescan_merge_keeps_other_roots_covered(tmp_path: Path) -> None:
    """A transcoded-only rescan must not make /media/tv look unscanned.

    The merged index keeps the tv recordings from the previous scan, so the
    previous scan's coverage verdict for tv survives the merge; only the
    fresh scan's own errors propagate.
    """
    from avior_mediamanagement.app import _merge_library

    tv = tmp_path / "media" / "tv"
    sd = tmp_path / "media" / "transcoded" / "SD"
    hd = tmp_path / "media" / "transcoded" / "HD720"
    make_recording(tv, "Ein Film")
    make_recording(sd, "SD Film")
    make_recording(hd, "HD Film")
    previous = scan_library([tv, sd, hd])
    fresh = scan_library([sd, hd])

    merged = _merge_library(previous, fresh, [sd, hd])

    assert set(merged.scanned_roots) == {str(tv), str(sd), str(hd)}
    assert len(merged.movies) == 3
    assert merged.scan_errors == ()


def test_name_keys_are_exact_names_only() -> None:
    """Avior-Go and the EPG produce the same name, so the key is the name itself.

    No marker stripping and no year variants: a variant would let a name match a
    recording it does not describe.
    """
    assert name_keys("Morden im Norden (74) - Jäger und Sammler") == (
        normalize_title("Morden im Norden (74) - Jäger und Sammler"),
    )
    assert name_keys("Interstellar") == (normalize_title("Interstellar"),)


def test_configured_series_banner_does_not_hide_an_episode(tmp_path: Path) -> None:
    """A configured banner in the file name must not defeat the EPG name.

    The EPG airs "Morden im Norden (3)" while Avior-Go kept the umbrella brand
    in the file name. Without the alias the recording would be planned again.
    """
    root = tmp_path / "media" / "tv"
    movie = make_recording(
        root, "Heiter bis toedlich - Morden im Norden (3) - Mann am Spiess"
    )

    index = scan_library([root], series_prefixes=("Heiter bis toedlich",))

    assert movie in {entry.path for entry in index.by_name_key["mordenimnorden3mannamspiess"]}


def test_an_unconfigured_banner_is_left_alone(tmp_path: Path) -> None:
    """Only configured banners are removed; nothing is guessed from a dash."""
    root = tmp_path / "media" / "tv"
    make_recording(root, "Heiter bis toedlich - Morden im Norden (3) - Mann am Spiess")

    index = scan_library([root])

    assert "mordenimnorden3mannamspiess" not in index.by_name_key


def test_a_configured_banner_without_an_episode_marker_is_not_reduced(tmp_path: Path) -> None:
    """Stripping a banner without an episode marker would invent a match."""
    root = tmp_path / "media" / "tv"
    make_recording(root, "Der Film - Teil 2")

    index = scan_library([root], series_prefixes=("Der Film",))

    assert "teil2" not in index.by_name_key


def test_one_episode_answers_under_every_name_it_is_stored_as(tmp_path: Path) -> None:
    """Both valid file names of one episode must answer to a timer for either.

    The library holds the same episode bannered and numbered. A timer is built
    from one specific name, and that name has to find both recordings or the
    service would record an episode it already owns.
    """
    root = tmp_path / "media" / "tv"
    bannered = make_recording(root, "Heiter bis tödlich - Morden im Norden - Ausgekocht")
    numbered = make_recording(root, "Morden im Norden (46) - Ausgekocht")

    index = scan_library([root], series_prefixes=("Heiter bis tödlich",))

    # The numbered name is the one a timer is built from, so it must reach both.
    numbered_lookup = {entry.path for entry in index.by_name_key[normalize_title(
        "Morden im Norden (46) - Ausgekocht"
    )]}
    assert numbered_lookup == {bannered, numbered}
    for name in ("Morden im Norden - Ausgekocht", "Heiter bis tödlich - Morden im Norden - Ausgekocht"):
        assert bannered in {entry.path for entry in index.by_name_key[normalize_title(name)]}, name


def test_different_episodes_are_never_merged(tmp_path: Path) -> None:
    """Sharing a series banner must not make two episodes answer for one."""
    root = tmp_path / "media" / "tv"
    make_recording(root, "Heiter bis tödlich - Morden im Norden - Ausgekocht")
    make_recording(root, "Morden im Norden (46) - Anders")

    index = scan_library([root], series_prefixes=("Heiter bis tödlich",))

    assert "mordenimnordenausgekocht" not in index.by_name_key
    assert "mordenimnordenanders" not in index.by_name_key


def test_a_banner_without_a_counterpart_keeps_its_own_name_only(tmp_path: Path) -> None:
    """No marker and no counterpart: the shortened name would be a guess."""
    root = tmp_path / "media" / "tv"
    bannered = make_recording(root, "Heiter bis tödlich - Morden im Norden - Neu")

    index = scan_library([root], series_prefixes=("Heiter bis tödlich",))

    assert "mordenimnordenneu" not in index.by_name_key
    assert bannered in {entry.path for entry in index.by_name_key["heiterbistödlichmordenimnordenneu"]}


def test_irregular_spacing_does_not_split_one_episode_into_two(tmp_path: Path) -> None:
    """Hand-edited names differ in spacing; the episode must still be one."""
    root = tmp_path / "media" / "tv"
    spaced = make_recording(root, "Heiter bis tödlich - Morden im Norden  (46) - Ausgekocht")
    plain = make_recording(root, "Morden im Norden (46) - Ausgekocht")

    index = scan_library([root], series_prefixes=("Heiter bis tödlich",))

    found = {entry.path for entry in index.by_name_key[normalize_title(
        "Morden im Norden (46) - Ausgekocht"
    )]}
    assert found == {spaced, plain}


def test_a_series_banner_counts_in_front_and_behind_the_episode(tmp_path) -> None:
    """The same episode is stored under two name orders on the real library.

    "42 - Die Antwort auf fast alles - Bist Du psychopathisch" and
    "Bist Du psychopathisch - 42 - Die Antwort auf fast alles" differ only in
    where the series title sits, so both must answer to the same name.
    """
    from avior_mediamanagement.library import scan_library

    banners = [r"42\s*-\s*Die\s+Antwort\s+auf\s+fast\s+alles"]
    for name in (
        "Bist Du psychopathisch - 42 - Die Antwort auf fast alles.mkv",
        "42 - Die Antwort auf fast alles - Bist Du psychopathisch.mkv",
    ):
        (tmp_path / name).write_bytes(b"")

    index = scan_library([tmp_path], series_banners=banners)

    found = index.by_name_key.get("bistdupsychopathisch", ())
    assert len(found) == 2
    assert {movie.aliases[0] for movie in index.movies} == {"Bist Du psychopathisch"}


def test_an_unchanged_directory_is_not_listed_again(tmp_path, monkeypatch) -> None:
    """One stat per directory instead of one readdir: that is the scan cost."""
    import os

    import avior_mediamanagement.library as library_module

    root = tmp_path / "tv"
    (root / "FilmeHD").mkdir(parents=True)
    (root / "FilmeHD" / "Alles gelogen.mkv").write_bytes(b"")
    cache: dict[str, dict[str, object]] = {}

    first = library_module.scan_library([root], directory_cache=cache)
    assert len(first.movies) == 1
    assert cache

    calls: list[str] = []
    original = os.scandir

    def counting(path):
        calls.append(str(path))
        return original(path)

    monkeypatch.setattr(library_module.os, "scandir", counting)

    second = library_module.scan_library([root], directory_cache=cache)

    assert len(second.movies) == 1
    assert calls == [], f"unchanged directories were listed again: {calls}"


def test_a_new_file_in_a_changed_directory_is_found(tmp_path) -> None:
    import time

    import avior_mediamanagement.library as library_module

    root = tmp_path / "tv"
    root.mkdir()
    (root / "Alles gelogen.mkv").write_bytes(b"")
    cache: dict[str, dict[str, object]] = {}
    library_module.scan_library([root], directory_cache=cache)

    time.sleep(0.01)
    (root / "Zweiter Film.mkv").write_bytes(b"")
    os_utime = __import__("os").utime
    os_utime(root, None)

    second = library_module.scan_library([root], directory_cache=cache)

    titles = {movie.path.name for movie in second.movies}
    assert titles == {"Alles gelogen.mkv", "Zweiter Film.mkv"}


def test_the_scan_adds_up_the_bytes_per_root(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    (root / "FilmeHD").mkdir(parents=True)
    (root / "FilmeHD" / "Ein Film.mkv").write_bytes(b"x" * 1000)
    (root / "FilmeHD" / "Ein Film.txt").write_bytes(b"y" * 10)

    cache: dict[str, dict[str, object]] = {}
    index = scan_library([root], directory_cache=cache)

    assert index.root_bytes[str(root)] == 1000, "only the recording counts, not the sidecar"
    assert index.root_counts[str(root)] == 1

    # A second scan reads the sizes from the cache instead of the filesystem.
    again = scan_library([root], directory_cache=cache)
    assert again.root_bytes[str(root)] == 1000


def test_directory_cache_expires_after_the_ttl(tmp_path: Path, monkeypatch) -> None:
    """A file rewritten in place keeps the directory mtime; the TTL re-lists.

    NTFS/SMB does not bump the parent directory when a recording is
    overwritten, so the entry is trusted for thirty minutes only.
    """
    root = tmp_path / "tv"
    root.mkdir()
    (root / "Ein Film.mkv").write_bytes(b"x" * 100)

    cache: dict[str, dict[str, object]] = {}
    first = scan_library([root], directory_cache=cache)
    assert first.root_bytes[str(root)] == 100

    # Same directory mtime, new content: only the age of the entry decides.
    (root / "Ein Film.mkv").write_bytes(b"x" * 300)
    assert cache[str(root)]["mtime"] == (root).stat().st_mtime

    import time as time_module

    real_now = time_module.time()
    monkeypatch.setattr(time_module, "time", lambda: real_now + 1801)
    expired = scan_library([root], directory_cache=cache)
    assert expired.root_bytes[str(root)] == 300


def test_an_old_cache_entry_without_sizes_is_listed_again(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    root.mkdir()
    (root / "Ein Film.mkv").write_bytes(b"z" * 2048)

    cache: dict[str, dict[str, object]] = {}
    scan_library([root], directory_cache=cache)
    for entry in cache.values():
        entry.pop("sizes", None)          # an entry written before this change

    index = scan_library([root], directory_cache=cache)

    assert index.root_bytes[str(root)] == 2048


def test_the_year_comes_from_the_sidecar_production_line_first(tmp_path) -> None:
    """The production line wins; an episode title's year is not a release year."""
    from avior_mediamanagement.library import sidecar_year

    def recording(name: str, info: str, description: str, with_txt: bool = True) -> Path:
        video = tmp_path / f"{name}.mkv"
        video.write_bytes(b"")
        if with_txt:
            video.with_suffix(".txt").write_text(
                f"[0]\nTitle={name}\nInfo={info}\nDescription={description}\n",
                encoding="utf-8",
            )
        return video

    from_info = recording("a", "Deutschland 2019, 45 Min.", "Krankenhausserie|Prosa")
    from_description = recording("b", "", "Actionserie, Deutschland 2010|Andreas Marthaler")
    without_year = recording("c", "Ein wahrer Freund", "Dr. Demir arbeitet an seinem Bindungsproblem.")
    without_txt = recording("d", "", "", with_txt=False)
    # The episode title carries a year of its own; the production line does not.
    episode_with_year_in_title = recording(
        "Countdown zum Zweiten Weltkrieg",
        "Höllenfahrt - April bis August 1939",
        "Deutschland 2018|Am 1. Mai 1939 finden in Hamburg Maifeiern statt.",
    )

    assert sidecar_year(from_info) == 2019
    assert sidecar_year(from_description) == 2010
    assert sidecar_year(without_year) is None
    assert sidecar_year(without_txt) is None
    assert sidecar_year(episode_with_year_in_title) == 2018


def test_the_year_comes_from_the_log_when_no_txt_exists(tmp_path) -> None:
    """An older recording keeps only a .log; the naming library reads it."""
    from avior_mediamanagement.library import sidecar_year

    video = tmp_path / "Countdown zum Zweiten Weltkrieg.mkv"
    video.write_bytes(b"")
    video.with_suffix(".log").write_text(
        "ZDFinfo HD 06.12.2023\n\nCountdown zum Zweiten Weltkrieg\n21:45..22:30\n\n"
        "Dokumentation Deutschland 2018\n\nAm 1. Mai 1939 finden Maifeiern statt.\n",
        encoding="utf-8",
    )

    assert sidecar_year(video) == 2018


def test_recording_timestamp_prefers_date_time_to_created(tmp_path) -> None:
    """Date= plus Time= is primary; Created= is a full-timestamp fallback."""
    from avior_mediamanagement.library import sidecar_recorded_at

    def recording(name: str, fields: str, with_txt: bool = True) -> Path:
        video = tmp_path / f"{name}.mkv"
        video.write_bytes(b"")
        if with_txt:
            video.with_suffix(".txt").write_text(f"[0]\n{fields}\n", encoding="utf-8")
        return video

    date_and_time = recording(
        "date-and-time",
        "Date=09.11.2026\nTime=20:15:00\nCreated=09.11.2026 20:15:04",
    )
    date_only = recording("date-only", "Date=02.08.2023")
    only_created = recording("created", "Created=06.10.2026 21:07:07")
    neither = recording("neither", "Title=X")
    without_txt = recording("without-txt", "", with_txt=False)

    assert sidecar_recorded_at(date_and_time) == "2026-11-09T20:15:00"
    assert sidecar_recorded_at(date_only) == "2023-08-02"
    assert sidecar_recorded_at(only_created) == "2026-10-06T21:07:07"
    assert sidecar_recorded_at(neither) is None
    assert sidecar_recorded_at(without_txt) is None

def test_the_log_recording_day_is_read_from_the_header_chunk(tmp_path) -> None:
    """Only the log head is read; the day stands in its first line."""
    from avior_mediamanagement.library import log_recorded_at

    video = tmp_path / "Alter Film.mkv"
    video.write_bytes(b"")
    filler = "x" * 20000
    video.with_suffix(".log").write_text(
        f"arte HD 30.01.2010\n{filler}\nStart Recording\n", encoding="utf-8"
    )

    assert log_recorded_at(video) == "2010-01-30"



def test_the_sidecars_of_a_recording_are_found_and_read(tmp_path: Path) -> None:
    """The siblings of an .mkv: DVBMS info, log, scraper NFO and plot."""
    from avior_mediamanagement.library import read_sidecar, sidecar_kinds

    video = tmp_path / "Ein Film.mkv"
    video.write_bytes(b"")
    (tmp_path / "Ein Film.txt").write_text("Info=X", encoding="utf-8")
    (tmp_path / "Ein Film.log").write_text("Timer Name: X", encoding="utf-8")
    (tmp_path / "Ein Film.plot.txt").write_text("NFO: X", encoding="utf-8")

    assert sidecar_kinds(video) == ["txt", "log", "plot"]
    assert read_sidecar(video, "plot") == "NFO: X"
    # An unknown kind is a programming error; a known one that is missing is a
    # missing file - the endpoint checks the list before it reads.
    with pytest.raises(ValueError):
        read_sidecar(video, "bogus")
    with pytest.raises(FileNotFoundError):
        read_sidecar(video, "nfo")


def test_older_mkv_log_is_used_when_log_is_missing(tmp_path: Path) -> None:
    from avior_mediamanagement.library import (
        log_recorded_at,
        read_sidecar,
        sidecar_kinds,
        sidecar_year,
    )

    video = tmp_path / "Alte Aufnahme.mkv"
    video.write_bytes(b"")
    (tmp_path / "Alte Aufnahme.mkv.log").write_text(
        "arte HD 30.01.2010\n\n1492: Der Kolumbus-Effekt!\n20:15..21:45\n\n"
        "Deutschland 2009\n\n"
        "Die Reise des Kolumbus ver\u00e4ndert die Welt.\n\n20:10:04 Start\n",
        encoding="latin-1",
    )

    assert sidecar_kinds(video) == ["log", "description"]
    assert read_sidecar(video, "log").startswith("arte HD")
    assert "Kolumbus" in read_sidecar(video, "description")
    assert log_recorded_at(video) == "2010-01-30"
    assert sidecar_year(video) == 2009

    # When both exist, the current .log still wins over the older .mkv.log.
    (tmp_path / "Alte Aufnahme.log").write_text("aktuelles Log", encoding="utf-8")
    assert read_sidecar(video, "log") == "aktuelles Log"


def test_log_txt_sidecar_is_used_when_standard_logs_are_missing(tmp_path: Path) -> None:
    from avior_mediamanagement.library import read_sidecar, sidecar_kinds

    video = tmp_path / "Text Log.mkv"
    video.write_bytes(b"")
    (tmp_path / "Text Log.log.txt").write_text("Timer Name: Text Log\n", encoding="utf-8")

    assert sidecar_kinds(video) == ["log"]
    assert read_sidecar(video, "log").replace("\r\n", "\n") == "Timer Name: Text Log\n"

    (tmp_path / "Text Log.log").write_text("aktuelles Log", encoding="utf-8")
    assert read_sidecar(video, "log") == "aktuelles Log"


def test_a_sidecar_read_is_capped(tmp_path: Path) -> None:
    from avior_mediamanagement.library import read_sidecar

    video = tmp_path / "Gross.mkv"
    video.write_bytes(b"")
    (tmp_path / "Gross.log").write_text("x" * 5000, encoding="utf-8")

    assert len(read_sidecar(video, "log", limit=100)) == 100


def test_the_description_comes_from_the_sidecar_and_falls_back_to_the_log(tmp_path) -> None:
    """Old recordings have only their log to tell the story."""
    from avior_mediamanagement.library import read_sidecar, sidecar_kinds

    with_txt = tmp_path / "Mit Text.mkv"
    with_txt.write_bytes(b"")
    (tmp_path / "Mit Text.txt").write_text(
        "[0]\nTitle=X\nInfo=Krimi\n"
        "Description=Krimi, Deutschland 2019|Ein Ermittler kehrt zur\u00fcck.\n",
        encoding="latin-1",
    )

    only_log = tmp_path / "Nur Log.mkv"
    only_log.write_bytes(b"")
    (tmp_path / "Nur Log.log").write_text(
        "arte HD 30.01.2010\n\n1492: Der Kolumbus-Effekt!\n20:15..21:45\n\n"
        "Deutschland 2009\n\n"
        "\"1492\" erz\u00e4hlt die Geschichte von Amerika und Europa und erkl\u00e4rt, "
        "welche Auswirkungen die Begegnung hatte.\n\n20:10:04 Start\n",
        encoding="latin-1",
    )

    assert "description" in sidecar_kinds(with_txt)
    assert read_sidecar(with_txt, "description") == (
        "Krimi, Deutschland 2019\nEin Ermittler kehrt zur\u00fcck."
    )
    # The log is latin-1; the umlauts must survive.
    assert "erz\u00e4hlt die Geschichte" in read_sidecar(only_log, "description")
    assert "20:10:04" not in read_sidecar(only_log, "description")


def test_the_description_separators_become_clean_lines(tmp_path) -> None:
    """"a |b" must not leave a trailing space, and an empty segment keeps its line."""
    from avior_mediamanagement.library import read_sidecar

    video = tmp_path / "Auftauchen.mkv"
    video.write_bytes(b"")
    (tmp_path / "Auftauchen.txt").write_text(
        "[0]\nTitle=X\n"
        "Description=Erotikfilm, Deutschland 2006 |Nadja st\u00fcrmt durchs Leben. |"
        " |Darsteller: |Nadja - Henriette Heinze\n",
        encoding="latin-1",
    )

    assert read_sidecar(video, "description") == (
        "Erotikfilm, Deutschland 2006\n"
        "Nadja st\u00fcrmt durchs Leben.\n"
        "\n"
        "Darsteller:\n"
        "Nadja - Henriette Heinze"
    )


def _quality_app(tmp_path: Path, names: list[str], ages_days: dict[str, int] | None = None):
    """An app whose library index points at real files beside real logs."""
    from dataclasses import replace

    """An app whose library index points at real files beside real logs."""
    from fastapi.testclient import TestClient

    from avior_mediamanagement.app import create_app
    from tests.test_app import FakeAviorDb, write_config
    from avior_mediamanagement.library import LibraryIndex, MovieFile

    header = (
        "Device: Tvheadend:9983 1\n"
        "EventID: 1, PDC: 0x1\n"
        "Timer Name: X\n"
        "Timer Start: 05/09/2024 20:13:00\n"
        "Timer Duration: 01:34:00\n"
    )
    movies = []
    for index, name in enumerate(names):
        video = tmp_path / f"{name}.mkv"
        video.write_bytes(b"")
        # 20, 30, 40 … minutes, so the expected order is known without a log read.
        minutes = 20 + index * 10
        video.with_suffix(".log").write_text(
            header
            + "20:15:38 / 00:00:01 (~ 2 MB) PID 6110: H.264 Video, 16:9, 1280x720, 50 fps\n"
            + f"21:00:00 / {minutes // 60:02d}:{minutes % 60:02d}:00 (~ 9000 MB) Stop\n"
            + "Total Size: 9188,7 MB (9635092684 Bytes)\n",
            encoding="utf-8",
        )
        movies.append(
            MovieFile(
                path=video,
                canonical_key=name.casefold(),
                aliases=(),
                year=None,
                log_status="current",
                metadata=None,
                duration_seconds=None,
                width=None,
                height=None,
                audio_codecs=(),
                audio_channels=(),
                # The file's arrival time, so the computed state "new" has a
                # real witness in these tests.
                modified=video.stat().st_mtime,
            )
        )
    if ages_days:
        import os
        import time as time_module

        for name, days in ages_days.items():
            moment = time_module.time() - days * 86400
            os.utime(tmp_path / f"{name}.mkv", (moment, moment))
            movies = [
                replace(movie, modified=moment) if movie.path.stem == name else movie
                for movie in movies
            ]
    index = LibraryIndex(
        movies=tuple(movies),
        by_canonical_key={movie.canonical_key: (movie,) for movie in movies},
        scan_errors=(),
        by_name_key={movie.canonical_key: (movie,) for movie in movies},
    )
    config = tmp_path / "config.yaml"
    write_config(config)
    app = create_app(
        config,
        tmp_path / "state",
        start_scheduler=False,
        environment={"LLM_API_KEY": ""},
        require_auth=False,
        avior_db=FakeAviorDb(),
        library_scanner=lambda roots, **_kwargs: index,
    )
    app.state.timer_service.last_library = index
    app.state.timer_service.library_metadata_worker.set_library(index)
    return TestClient(app)




def _wait_for_metadata(client) -> None:
    import time

    worker = client.app.state.timer_service.library_metadata_worker
    for _ in range(500):
        if worker.complete:
            return
        time.sleep(0.01)
    raise AssertionError(f"metadata indexing stalled at {worker.progress}")


@pytest.mark.slow
def test_a_quality_sort_orders_the_full_index_after_backfill(tmp_path: Path) -> None:
    """The background index supplies complete lengths before global sorting."""
    client = _quality_app(tmp_path, ["Alpha", "Beta", "Gamma"])

    with client:
        _wait_for_metadata(client)
        ascending = client.get("/api/library", params={"sort": "length"}).json()
        descending = client.get("/api/library", params={"sort": "length-desc"}).json()

    assert ascending["sort_applied"] is True
    assert ascending["sort_limited"] is False
    assert [row["name"] for row in ascending["recordings"]] == ["Alpha", "Beta", "Gamma"]
    assert [row["name"] for row in descending["recordings"]] == ["Gamma", "Beta", "Alpha"]
    assert ascending["recordings"][0]["duration_minutes"] == 20


@pytest.mark.slow
def test_page_size_does_not_limit_global_quality_order(tmp_path: Path) -> None:
    client = _quality_app(tmp_path, [f"Film {index:03d}" for index in range(205)])

    with client:
        _wait_for_metadata(client)
        wide = client.get("/api/library", params={"sort": "length", "limit": 500}).json()
        narrow = client.get("/api/library", params={"sort": "length", "limit": 100}).json()

    assert wide["sort_applied"] is True
    assert wide["sort_limited"] is False
    assert wide["sort_cap"] == 0
    assert len(wide["recordings"]) == 205
    assert narrow["sort_applied"] is True
    assert narrow["sort_limited"] is False
    assert narrow["recordings"][0]["name"] == "Film 000"


@pytest.mark.slow
def test_one_mark_covers_every_copy_of_the_work(tmp_path: Path) -> None:
    """The key drops the quality suffix, so "X" and "X (720p, STEREO)" share it."""
    client = _quality_app(tmp_path, ["Alpha", "Alpha (720p, STEREO)"])
    # A mark belongs to an account, so the client signs in first.
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})

    rows = client.get("/api/library").json()["recordings"]
    keys = {row["name"]: row["mark_key"] for row in rows}

    assert keys["Alpha"] == keys["Alpha (720p, STEREO)"]
    assert keys["Alpha"].startswith("name:")

    saved = client.post(
        "/api/library/marks", json={"path": rows[0]["path"], "watched": True}
    )
    assert saved.status_code == 200, saved.text
    marks = client.get("/api/library/marks").json()["marks"]
    assert marks[keys["Alpha"]] == {"watched": True, "wanted": False}

    # Clearing both marks leaves no row behind.
    client.post(
        "/api/library/marks", json={"path": rows[0]["path"], "watched": False}
    )
    assert client.get("/api/library/marks").json()["marks"] == {}


@pytest.mark.slow
def test_a_scraped_nfo_identifies_the_work_and_joins_the_name(tmp_path: Path) -> None:
    """The TMDB id is the identity; the name key is bound to it as an alias.

    A copy without an .nfo still resolves to the same mark, which is the case in
    every folder except FilmeHD.
    """
    client = _quality_app(tmp_path, ["Beta", "Beta (720p)"] )
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    nfo = tmp_path / "Beta (720p).nfo"
    nfo.write_text(
        '<movie><uniqueid type="tmdb" default="true">852148</uniqueid>'
        "<year>2020</year></movie>",
        encoding="utf-8",
    )

    rows = client.get("/api/library").json()["recordings"]
    keys = {row["name"]: row["mark_key"] for row in rows}
    assert keys["Beta (720p)"] == "tmdb:852148"

    target = next(row for row in rows if row["name"] == "Beta (720p)")
    client.post("/api/library/marks", json={"path": target["path"], "wanted": True})

    # The copy without an .nfo answers to the name key, which is bound to it.
    again = client.get("/api/library").json()["recordings"]
    joined = {row["name"]: row["mark_key"] for row in again}
    assert joined["Beta"] == "tmdb:852148"
    assert client.get("/api/library/marks").json()["marks"] == {
        "tmdb:852148": {"watched": False, "wanted": True}
    }


@pytest.mark.slow
def test_a_series_or_season_mark_writes_every_episode(tmp_path) -> None:
    """A scope mark is a write over the current episodes, not an inherited default."""
    client = _quality_app(
        tmp_path,
        [
            "Morden im Norden S01E01 - Erste Folge",
            "Morden im Norden S01E02 - Zweite Folge",
            "Morden im Norden S02E01 - Dritte Folge",
        ],
    )
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    paths = {
        row["name"]: row["path"] for row in client.get("/api/library").json()["recordings"]
    }

    season = client.post(
        "/api/library/marks/scope",
        json={
            "scope": "season",
            "series": "Morden im Norden",
            "season": 1,
            "status": "gesehen",
            "status_at": "2026-01-15",
            "rating": 4,
        },
    )
    assert season.status_code == 200, season.text
    assert season.json()["updated"] == 2

    def detail(name: str) -> dict:
        return client.get(
            "/api/library/marks/detail", params={"path": paths[name]}
        ).json()

    assert detail("Morden im Norden S01E01 - Erste Folge")["status"] == "gesehen"
    assert detail("Morden im Norden S01E01 - Erste Folge")["status_at"] == "2026-01-15"
    assert detail("Morden im Norden S01E01 - Erste Folge")["rating"] == 4
    assert detail("Morden im Norden S02E01 - Dritte Folge")["status"] is None
    assert detail("Morden im Norden S02E01 - Dritte Folge")["status_at"] is None

    whole = client.post(
        "/api/library/marks/scope",
        json={"scope": "series", "series": "Morden im Norden", "status": "schauen"},
    )
    assert whole.status_code == 200, whole.text
    assert whole.json()["updated"] == 3
    assert detail("Morden im Norden S02E01 - Dritte Folge")["status"] == "schauen"
    # Without an explicit date the store stamps today, replacing the stated one.
    assert detail("Morden im Norden S01E01 - Erste Folge")["status_at"] != "2026-01-15"
    # The scope call states rating and status together; the omitted rating clears.
    assert detail("Morden im Norden S01E01 - Erste Folge")["rating"] is None


@pytest.mark.slow
def test_an_unmarked_recent_recording_is_new_until_the_window_passes(tmp_path) -> None:
    """\"New" is a fact of the collection: arrived within the window, no verdict."""
    client = _quality_app(tmp_path, ["Frisch", "Alt"], ages_days={"Alt": 400})
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})

    rows = client.get("/api/library").json()["recordings"]
    by_name = {row["name"]: row for row in rows}
    assert by_name["Frisch"]["status"] == "neu"
    assert by_name["Alt"]["status"] is None

    # A stated verdict beats the computed state.
    client.post(
        "/api/library/marks/detail",
        json={"path": by_name["Frisch"]["path"], "rating": None, "status": "gesehen", "note": None},
    )
    rows = client.get("/api/library").json()["recordings"]
    assert {row["name"]: row for row in rows}["Frisch"]["status"] == "gesehen"


@pytest.mark.slow
def test_the_library_fingerprint_tracks_the_recordings(tmp_path: Path) -> None:
    """Same content, same version; a changed file yields a new one."""
    from dataclasses import replace

    from avior_mediamanagement.library import MovieFile, library_fingerprint

    def entry(name: str, modified: float) -> MovieFile:
        return MovieFile(
            path=Path(f"/media/tv/{name}.mkv"),
            canonical_key=name.casefold(),
            aliases=(),
            year=None,
            log_status="unknown",
            metadata=None,
            duration_seconds=None,
            width=None,
            height=None,
            audio_codecs=(),
            audio_channels=(),
            modified=modified,
        )

    first = entry("A", 1.0)
    stayed = entry("B", 2.0)
    changed = replace(stayed, modified=3.0)

    assert library_fingerprint([first, stayed]) == library_fingerprint([stayed, first])
    assert library_fingerprint([first, stayed]) != library_fingerprint([first, changed])


def test_the_new_filter_lists_only_recent_unclassified_works(tmp_path) -> None:
    """/api/library?mark_status=neu: recent, works-known, no verdict."""
    client = _quality_app(tmp_path, ["Frisch", "Alt", "Sortiert", "Unbekannt"], ages_days={"Alt": 400})
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    service = client.app.state.timer_service
    service.works.replace(
        [
            ((tmp_path / "Frisch.mkv").as_posix(), 101, "Frisch", 7.5, "[]", None),
            ((tmp_path / "Alt.mkv").as_posix(), 102, "Alt", 6.1, "[]", None),
            ((tmp_path / "Sortiert.mkv").as_posix(), 103, "Sortiert", 8.0, "[]", None),
        ]
    )
    marked = client.post(
        "/api/library/marks/detail",
        json={
            "path": (tmp_path / "Sortiert.mkv").as_posix(),
            "rating": None,
            "status": "kein_interesse",
            "note": None,
        },
    )

    assert marked.status_code == 200, marked.text
    answer = client.get("/api/library", params={"mark_status": "neu"}).json()

    assert answer["total"] == 1
    assert [row["name"] for row in answer["recordings"]] == ["Frisch"]


@pytest.mark.slow
def test_the_editor_rejects_the_computed_state(tmp_path) -> None:
    """\"New" cannot be stated; the collection says it on its own."""
    client = _quality_app(tmp_path, ["Beta"])
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    row = client.get("/api/library").json()["recordings"][0]

    refused = client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "rating": None, "status": "neu", "note": None},
    )
    assert refused.status_code == 400

    # The film database's "New" button clears a stated verdict instead of
    # storing a value the collection computes anyway.
    client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "rating": None, "status": "gesehen", "note": None},
    )
    put = client.put("/movie-db/api/me/movies/852148/watch-status", json={"status": "neu"})
    assert put.status_code == 204
    mine = client.get("/movie-db/api/me/user-data").json()["mine"]
    assert "852148" not in mine or mine["852148"]["status"] is None


@pytest.mark.slow
def test_rating_status_and_note_are_editable_beside_the_two_checkboxes(
    tmp_path: Path,
) -> None:
    """One row per work: the library writes what the film database reads."""
    client = _quality_app(tmp_path, ["Beta (720p)"])
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    (tmp_path / "Beta (720p).nfo").write_text(
        '<movie><uniqueid type="tmdb" default="true">852148</uniqueid></movie>',
        encoding="utf-8",
    )
    row = client.get("/api/library").json()["recordings"][0]
    assert row["mark_key"] == "tmdb:852148"

    empty = client.get("/api/library/marks/detail", params={"path": row["path"]}).json()
    assert empty == {
        "key": "tmdb:852148",
        "watched": False,
        "wanted": False,
        "rating": None,
        "status": None,
        "note": None,
        "status_at": None,
    }

    saved = client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "rating": 4, "status": "schauen", "note": " Tipp "},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["note"] == "Tipp"

    # The film database answers from the same row.
    mine = client.get("/movie-db/api/me/user-data").json()["mine"]
    entry = mine["852148"]
    assert (entry["rating"], entry["status"], entry["note"]) == (4, "schauen", "Tipp")
    assert len(entry["status_at"]) == 10 and entry["status_at"].count("-") == 2

    # The list itself carries both fields, so its columns need no extra request.
    row = client.get("/api/library").json()["recordings"][0]
    assert (row["rating"], row["status"]) == (4, "schauen")

    cleared = client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "rating": None, "status": None, "note": None},
    )
    assert cleared.json()["rating"] is None
    assert client.get("/movie-db/api/me/user-data").json()["mine"] == {}

    assert client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "rating": 6},
    ).status_code == 400
    assert client.post(
        "/api/library/marks/detail",
        json={"path": row["path"], "status": "egal"},
    ).status_code == 400


@pytest.mark.slow
def test_the_watch_status_filter_runs_over_the_whole_index(tmp_path: Path) -> None:
    """The film's status comes from the works copy, not from the page's rows."""
    client = _quality_app(tmp_path, ["Alpha", "Beta"])
    client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    service = client.app.state.timer_service
    service.works.replace([((tmp_path / "Beta.mkv").as_posix(), 424242, "Beta", 7.0, "[]", None)])
    service.media_marks.set_status("admin", 424242, "gesehen")

    # Beta is outside the unfiltered first page. Filtering must precede pagination.
    first = client.get("/api/library", params={"limit": 1}).json()
    assert [row["name"] for row in first["recordings"]] == ["Alpha"]
    filtered = client.get("/api/library", params={"mark_status": "gesehen", "limit": 1}).json()
    assert [row["name"] for row in filtered["recordings"]] == ["Beta"]
    assert filtered["total"] == 1

    other = client.get("/api/library", params={"mark_status": "kein_interesse"}).json()
    assert other["recordings"] == []
    # An unknown value is a bad request, not an empty list.
    assert client.get("/api/library", params={"mark_status": "egal"}).status_code == 400


def test_nfo_score_reads_the_value_written_by_the_shared_library(tmp_path: Path) -> None:
    recording = make_recording(tmp_path, "Example (2024)")
    assert nfo_score(recording) is None
    nfo = recording.with_suffix(".nfo")
    nfo.write_text(
        "<movie><year>2010</year><runtime>90</runtime><nfo_score>12.5</nfo_score>"
        "<nfostatus>Check nfo file (year_difference=3)</nfostatus>"
        "<year_diff>3</year_diff><plot_sim_score>0.8000</plot_sim_score>"
        "<nfo_score_type>plot</nfo_score_type></movie>",
        encoding="utf-8",
    )
    assert nfo_score(recording) == 12.5
    details = nfo_details(recording)
    assert details.year == 2010
    assert details.runtime == 90
    assert details.score == 12.5
    assert details.status == "Check nfo file (year_difference=3)"
    assert details.year_diff == 3
    assert details.plot_sim_score == 0.8
    assert details.score_type == "plot"
    nfo.write_text("<movie><nfo_score>invalid</nfo_score></movie>", encoding="utf-8")
    assert nfo_score(recording) is None
