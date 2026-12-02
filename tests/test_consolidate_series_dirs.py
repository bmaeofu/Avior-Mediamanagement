"""Konsolidierung: Serienordner landen im Genre-Ordner mit den meisten Folgen."""

from __future__ import annotations

import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import consolidate_series_dirs as tool  # noqa: E402


def fixture(root: Path) -> None:
    files = {
        "DokHD/SerieX/SerieX - Folge eins.mkv": b"eins",
        "DokHD/SerieX/SerieX - Folge eins.nfo": b"eins-nfo",
        "DokHD/SerieX/SerieX - Folge zwei.mkv": b"zwei",
        "KrimiHD/SerieX/SerieX - Folge drei.mkv": b"drei",
        "KrimiHD/SerieX/SerieX - Folge drei-poster.jpg": b"drei-poster",
        "KrimiHD/SerieX/Notiz.txt": b"notiz",
        "SerienHD/SerieY/SerieY - Folge eins.mkv": b"y1",
        "DokHD/1080/a.mkv": b"a",
        "KrimiHD/1080/b.mkv": b"b",
    }
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def test_the_plan_targets_the_folder_with_the_most_episodes(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    fixture(root)

    groups = tool.series_groups(root)
    moves, skipped = tool.plan_moves(root, groups)
    sources = {Path(str(move["source"])).name for move in moves}

    # DokHD hat zwei Folgen, KrimiHD eine: die beiden Dateien der dritten Folge
    # wandern nach DokHD, die fremde Notiz und der Sammelordner bleiben.
    assert sources == {"SerieX - Folge drei.mkv", "SerieX - Folge drei-poster.jpg"}
    assert {entry["series"] for entry in skipped} == {"1080"}
    assert not any("Notiz.txt" in str(move["source"]) for move in moves)


def test_apply_and_undo_restore_the_original_paths(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    reports = tmp_path / "reports"
    fixture(root)
    moves, _ = tool.plan_moves(root, tool.series_groups(root))

    assert tool.apply(reports, moves, root) == 0
    assert (root / "DokHD/SerieX/SerieX - Folge drei.mkv").is_file()
    assert (root / "DokHD/SerieX/SerieX - Folge drei-poster.jpg").is_file()
    assert not (root / "KrimiHD/SerieX/SerieX - Folge drei.mkv").exists()

    undo_file = next(reports.glob("*.undo.json"))
    assert tool.undo(reports, undo_file) == 0
    assert (root / "KrimiHD/SerieX/SerieX - Folge drei.mkv").is_file()
    assert (root / "KrimiHD/SerieX/SerieX - Folge drei-poster.jpg").is_file()
    assert not (root / "DokHD/SerieX/SerieX - Folge drei.mkv").exists()


def test_an_existing_target_is_never_overwritten(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    reports = tmp_path / "reports"
    for name, data in {
        "DokHD/SerieX/SerieX - Folge eins.mkv": b"dokhd",
        "DokHD/SerieX/SerieX - Folge eins.nfo": b"dokhd-nfo",
        "KrimiHD/SerieX/SerieX - Folge eins.mkv": b"krimi",
        "KrimiHD/SerieX/SerieX - Folge eins.nfo": b"krimi-nfo",
        "KrimiHD/SerieX/SerieX - Folge drei.mkv": b"drei",
    }.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    moves, skipped = tool.plan_moves(root, tool.series_groups(root))
    assert tool.apply(reports, moves, root) == 0

    # KrimiHD hat zwei Folgen und ist das Ziel; die gleichnamigen DokHD-Dateien
    # bleiben liegen, statt das Ziel zu ueberschreiben.
    assert (root / "DokHD/SerieX/SerieX - Folge eins.mkv").read_bytes() == b"dokhd"
    assert (root / "KrimiHD/SerieX/SerieX - Folge eins.mkv").read_bytes() == b"krimi"
    assert sum(1 for entry in skipped if entry["reason"] == "Ziel existiert bereits") == 2


def test_a_season_folder_travels_with_its_episodes(tmp_path: Path) -> None:
    """Season folders are part of the series; their files move too, structure kept."""
    root = tmp_path / "tv"
    reports = tmp_path / "reports"
    for name, data in {
        "KrimiHD/SerieX/SerieX - Folge eins.mkv": b"eins",
        "KrimiHD/SerieX/SerieX - Folge zwei.mkv": b"zwei",
        "SerienHD/SerieX/Staffel 1/SerieX - Folge drei.mkv": b"drei",
        "SerienHD/SerieX/Staffel 1/SerieX - Folge drei.nfo": b"drei-nfo",
    }.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    moves, _ = tool.plan_moves(root, tool.series_groups(root))
    assert tool.apply(reports, moves, root) == 0

    # KrimiHD hat zwei Folgen und ist das Ziel; die Staffel bleibt ein Ordner.
    assert (root / "KrimiHD/SerieX/Staffel 1/SerieX - Folge drei.mkv").is_file()
    assert (root / "KrimiHD/SerieX/Staffel 1/SerieX - Folge drei.nfo").is_file()
    assert not (root / "SerienHD/SerieX/Staffel 1/SerieX - Folge drei.mkv").exists()


def test_prune_removes_only_the_empty_source_folders(tmp_path: Path) -> None:
    """rmdir, nie rekursiv: ein nicht leerer Ordner bleibt, Dateien sowieso."""
    root = tmp_path / "tv"
    reports = tmp_path / "reports"
    for name, data in {
        "KrimiHD/SerieX/SerieX - Folge eins.mkv": b"eins",
        "KrimiHD/SerieX/SerieX - Folge zwei.mkv": b"zwei",
        "SerienHD/SerieX/Staffel 1/SerieX - Folge drei.mkv": b"drei",
        "SerienHD/SerieX/Staffel 1/SerieX - Folge drei.nfo": b"nfo",
        "SerienHD/SerieX/Staffel 2/Notiz.txt": b"notiz",
    }.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    moves, _ = tool.plan_moves(root, tool.series_groups(root))
    assert tool.apply(reports, moves, root) == 0
    undo_file = next(reports.glob("*.undo.json"))

    assert tool.prune_empty(reports, [undo_file], root) == 0

    # Staffel 1 wurde geleert und verschwindet; Staffel 2 haelt noch eine Datei
    # und bleibt - geloescht wird nur, was leer ist.
    assert not (root / "SerienHD/SerieX/Staffel 1").exists()
    assert (root / "SerienHD/SerieX/Staffel 2/Notiz.txt").is_file()
    assert (root / "SerienHD/SerieX").is_dir() or (root / "SerienHD/SerieX/Staffel 2").is_dir()
