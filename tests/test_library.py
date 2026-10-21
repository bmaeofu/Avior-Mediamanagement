from __future__ import annotations

from pathlib import Path

from dvbviewer_timer.library import name_keys, normalize_title, scan_library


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
    (movie_dir / "ignore.mp4").write_bytes(b"not scanned")

    index = scan_library([tv])

    assert index.scanned_roots == (str(tv),)
    assert len(index.movies) == 2
    assert movie in {entry.path for entry in index.movies}
    assert index.scan_errors == ()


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


def test_name_keys_cover_variants_of_the_episode_marker() -> None:
    # Avior-Go writes the marker differently per recording; all must collide.
    assert name_keys("Morden im Norden (74)")[0] == normalize_title("Morden im Norden (74)")
    assert normalize_title("Morden im Norden") in name_keys("Morden im Norden (74)")
    assert normalize_title("Arthur und die Freunde (31/52)") in name_keys(
        "Arthur und die Freunde (31_52)"
    )
    # A trailing release year is also a separate key.
    assert "interstellar" in name_keys("Interstellar (2014)")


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


def test_name_keys_recognise_an_episode_marker_before_the_subtitle() -> None:
    """Avior-Go writes "Serie (74) - Untertitel"; the marker is not at the end."""
    keys = name_keys("Morden im Norden (74) - Jäger und Sammler")

    # Full name, and the same name with the episode marker removed wherever it sits.
    assert normalize_title("Morden im Norden (74) - Jäger und Sammler") in keys
    assert normalize_title("Morden im Norden - Jäger und Sammler") in keys


def test_name_keys_handle_underscore_episode_numbers() -> None:
    keys = name_keys("Arthur und die Freunde (31_52) - Der sagenhafte Gral")

    assert normalize_title("Arthur und die Freunde - Der sagenhafte Gral") in keys
