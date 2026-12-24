from __future__ import annotations

from pathlib import Path

from movie_metadata import moves as media_moves
from movie_metadata.moves import list_directories, move_recordings, save_last_move, undo_last_move


def test_movie_move_moves_only_movie_and_sidecars(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    source = root / "DokHD"
    target = root / "KrimiHD"
    source.mkdir(parents=True)
    target.mkdir()
    movie = source / "Film.mkv"
    movie.write_bytes(b"film")
    movie.with_suffix(".nfo").write_text("metadata", encoding="utf-8")
    other = source / "Other.mkv"
    other.write_bytes(b"other")

    result = move_recordings([movie], target, root=root)

    assert len(result.moved) == 1
    assert (target / movie.name).read_bytes() == b"film"
    assert (target / "Film.nfo").read_text(encoding="utf-8") == "metadata"
    assert other.exists()


def test_series_directory_move_preserves_its_tree(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    source = root / "SerienHD" / "Series"
    target = root / "DokHD"
    (source / "Season 1").mkdir(parents=True)
    target.mkdir()
    (source / "Season 1" / "Episode.mkv").write_bytes(b"episode")
    (source / "series.nfo").write_text("series metadata", encoding="utf-8")

    result = move_recordings([source], target, root=root)

    assert len(result.moved) == 1
    assert (target / "Series" / "Season 1" / "Episode.mkv").read_bytes() == b"episode"
    assert (target / "Series" / "series.nfo").exists()
    assert not source.exists()


def test_last_movie_move_can_be_undone(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    source = root / "DokHD"
    target = root / "KrimiHD"
    source.mkdir(parents=True)
    target.mkdir()
    movie = source / "Film.mkv"
    movie.write_bytes(b"film")
    movie.with_suffix(".nfo").write_text("metadata", encoding="utf-8")
    undo_file = tmp_path / "state" / "last-media-move.json"

    result = move_recordings([movie], target, root=root)
    save_last_move(undo_file, result)
    undone = undo_last_move(undo_file, root=root)

    assert undone.errors == ()
    assert movie.read_bytes() == b"film"
    assert movie.with_suffix(".nfo").read_text(encoding="utf-8") == "metadata"
    assert not (target / movie.name).exists()
    assert not undo_file.exists()


def test_last_series_directory_move_can_be_undone(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    source = root / "SerienHD" / "Series"
    target = root / "DokHD"
    source.mkdir(parents=True)
    target.mkdir()
    episode = source / "Episode.mkv"
    episode.write_bytes(b"episode")
    undo_file = tmp_path / "state" / "last-media-move.json"

    result = move_recordings([source], target, root=root)
    save_last_move(undo_file, result)
    undone = undo_last_move(undo_file, root=root)

    assert undone.errors == ()
    assert episode.read_bytes() == b"episode"
    assert not (target / "Series").exists()
    assert not undo_file.exists()

def test_directory_picker_lists_only_the_first_level(tmp_path: Path) -> None:
    """A nested archive is reachable through its genre folder, not as its own target."""
    root = tmp_path / "tv"
    (root / "DokHD" / "Archive").mkdir(parents=True)
    (root / "KrimiHD").mkdir()
    (root / "Loser Film.mkv").write_bytes(b"film")

    assert list_directories(root) == sorted(
        [(root / "DokHD").as_posix(), (root / "KrimiHD").as_posix()]
    )

def test_genre_root_cannot_be_moved_as_a_unit(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    genre = root / "DokHD"
    target = root / "KrimiHD"
    genre.mkdir(parents=True)
    target.mkdir()
    movie = genre / "Film.mkv"
    movie.write_bytes(b"film")

    result = move_recordings([genre], target, root=root)

    assert result.moved == ()
    assert result.skipped
    assert movie.exists()


def test_undo_refuses_to_overwrite_a_recreated_source(tmp_path: Path) -> None:
    root = tmp_path / "tv"
    source = root / "DokHD"
    target = root / "KrimiHD"
    source.mkdir(parents=True)
    target.mkdir()
    movie = source / "Film.mkv"
    movie.write_bytes(b"original")
    undo_file = tmp_path / "state" / "last-media-move.json"
    result = move_recordings([movie], target, root=root)
    save_last_move(undo_file, result)
    movie.write_bytes(b"newer recording")

    undone = undo_last_move(undo_file, root=root)

    assert undone.errors
    assert movie.read_bytes() == b"newer recording"
    assert (target / movie.name).read_bytes() == b"original"
    assert undo_file.exists()

def test_undo_rolls_back_files_if_a_sidecar_restore_fails(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "tv"
    source = root / "DokHD"
    target = root / "KrimiHD"
    source.mkdir(parents=True)
    target.mkdir()
    movie = source / "Film.mkv"
    sidecar = movie.with_suffix(".nfo")
    movie.write_bytes(b"film")
    sidecar.write_text("metadata", encoding="utf-8")
    undo_file = tmp_path / "state" / "last-media-move.json"
    result = move_recordings([movie], target, root=root)
    save_last_move(undo_file, result)
    original_move = media_moves.safe_move_file

    def fail_sidecar_restore(source_path, target_path, log):
        if (
            Path(source_path).name == sidecar.name
            and Path(source_path).parent.resolve() == target.resolve()
        ):
            return False, "error"
        return original_move(source_path, target_path, log)

    monkeypatch.setattr(media_moves, "safe_move_file", fail_sidecar_restore)

    undone = undo_last_move(undo_file, root=root)

    assert undone.errors
    assert not movie.exists()
    assert (target / movie.name).read_bytes() == b"film"
    assert (target / sidecar.name).read_text(encoding="utf-8") == "metadata"
    assert undo_file.exists()
