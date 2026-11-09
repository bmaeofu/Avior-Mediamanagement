from __future__ import annotations

import os
from pathlib import Path

from avior_mediamanagement.maintenance import PoolPolicy
from avior_mediamanagement.pending import PendingCache, pending_movies


def pool_file(folder: Path, stem: str, info: str = "Spielfilm Deutschland 2008") -> Path:
    path = folder / f"{stem}.ts"
    path.write_bytes(b"\0" * 100)
    (folder / f"{stem}.txt").write_text(
        "[General]\nVersion=1.1\n\n[Media]\nChannel=arte HD (deu)\n\n"
        f"[0]\nDuration=01:30:00\nTitle=Test\nInfo={info}\nDescription=Ein Film.\n",
        encoding="utf-8",
    )
    (folder / f"{stem}.log").write_text("arte HD (deu) 01/11/2026\n", encoding="utf-8")
    return path


def test_a_pool_file_is_offered_under_the_name_avior_writes(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    folder.mkdir()
    pool_file(folder, "Der Zürich-Krimi  Borcherts Abrechnung_2026-10-31-20-13-06-hr-fernsehen HD (AC3,deu)")

    movies = pending_movies([str(folder)], PoolPolicy())

    assert len(movies) == 1
    movie = movies[0]
    assert movie.search_name == "Der Zürich-Krimi Borcherts Abrechnung - Spielfilm Deutschland 2008"
    assert movie.canonical_key.startswith("derzürichkrimiborchertsabrechnung")
    assert movie.log_status == "pending"
    assert movie.path.suffix == ".ts"



def test_pending_metadata_uses_txt_and_log_and_refreshes_when_log_changes(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    folder.mkdir()
    stem = "Sommer auf Asphalt_2026-11-09-20-13-06-Das Erste HD (AC3,deu)"
    path = folder / f"{stem}.ts"
    path.write_bytes(b"recording")
    path.with_suffix(".txt").write_text(
        "[0]\nDuration=00:45:00\nTitle=Sommer auf Asphalt\nInfo=Film von Alice\n",
        encoding="utf-8",
    )
    log_path = path.with_suffix(".log")
    log_path.write_text(
        "Timer Name: Sommer auf Asphalt - Dokumentation Deutschland 2018\n",
        encoding="utf-8",
    )
    cache = PendingCache()

    first = cache.movies([str(folder)], PoolPolicy())

    assert first[0].year == 2018
    assert first[0].info_line == "Film von Alice"
    assert first[0].duration_seconds == 45 * 60

    log_path.write_text(
        "Timer Name: Sommer auf Asphalt - Dokumentation Deutschland 2019\n",
        encoding="utf-8",
    )
    changed_at = first[0].modified + 5
    os.utime(log_path, (changed_at, changed_at))
    cache.invalidate()

    updated = cache.movies([str(folder)], PoolPolicy())

    assert updated[0].year == 2019

def test_a_file_without_sidecar_is_not_offered(tmp_path: Path) -> None:
    folder = tmp_path / "Manual"
    folder.mkdir()
    (folder / "Ohne Alles_2026-11-01-20-13-06-arte HD (deu).ts").write_bytes(b"\0" * 10)

    assert pending_movies([str(folder)], PoolPolicy()) == ()


def test_info_logs_and_other_suffixes_are_ignored(tmp_path: Path) -> None:
    folder = tmp_path / "debug"
    folder.mkdir()
    pool_file(folder, "Echt_2026-11-01-20-13-06-arte HD (deu)")
    (folder / "Echt_2026-11-01-20-13-06-arte HD (deu).ts.INFO.log").write_text("x", encoding="utf-8")
    (folder / "Echt.mkv").write_bytes(b"\0" * 10)

    movies = pending_movies([str(folder)], PoolPolicy())

    assert [movie.path.name for movie in movies] == ["Echt_2026-11-01-20-13-06-arte HD (deu).ts"]


def test_subfolders_are_scanned(tmp_path: Path) -> None:
    folder = tmp_path / "re_encode"
    (folder / "alt").mkdir(parents=True)
    pool_file(folder / "alt", "Tief_2026-11-01-20-13-06-arte HD (deu)")

    movies = pending_movies([str(folder)], PoolPolicy())

    assert [movie.search_name for movie in movies] == ["Tief - Spielfilm Deutschland 2008"]


def test_the_cache_reuses_an_unchanged_file(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    folder.mkdir()
    pool_file(folder, "Echt_2026-11-01-20-13-06-arte HD (deu)")
    cache = PendingCache()

    first = cache.movies([str(folder)], PoolPolicy())
    second = cache.movies([str(folder)], PoolPolicy())

    assert first[0] is second[0]

    # A new modification time is a new read, and the entry is replaced.
    os.utime(first[0].path, (first[0].modified + 5, first[0].modified + 5))
    cache.invalidate()
    third = cache.movies([str(folder)], PoolPolicy())

    assert third[0] is not first[0]


def test_a_removed_file_leaves_the_list(tmp_path: Path) -> None:
    folder = tmp_path / "recording"
    folder.mkdir()
    path = pool_file(folder, "Echt_2026-11-01-20-13-06-arte HD (deu)")
    cache = PendingCache()
    assert len(cache.movies([str(folder)], PoolPolicy())) == 1

    for suffix in ("", ".txt", ".log"):
        target = path if suffix == "" else path.with_name(path.name[: -len(".ts")] + suffix)
        target.unlink()
    cache.invalidate()

    assert cache.movies([str(folder)], PoolPolicy()) == ()
