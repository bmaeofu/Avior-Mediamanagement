"""The carried-over Avior-Go example files, video and siblings together.

The fixtures are byte-identical copies of `avior-go/test/identical year same
name`. The original pool file carries a trailing space before `.ts` while its
siblings do not; the original Go reader uses `stem + ".txt"` too, so both
implementations see the same (missing) siblings for that raw name. The tests
therefore also exercise a normalized copy, which is the case the Go
`realcase_test.go` vectors describe.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from avior_mediamanagement.library import (
    movie_year,
    sidecar_fields,
    sidecar_kinds,
    sidecar_path,
    sidecar_year,
)

FIXTURES = Path(__file__).parent / "fixtures" / "avior-go"
POOL_STEM = "Die Löwin_2026-08-03-22-58-00-arte HD (deu)"
OLD_STEM = "Die Löwin LogMatchModule 2026-08-08 1023"


def test_raw_fixtures_are_present_with_their_siblings() -> None:
    raw = FIXTURES / f"{POOL_STEM} .ts"
    assert raw.is_file() and raw.stat().st_size == 801
    assert (FIXTURES / f"{POOL_STEM}.txt").is_file()
    assert (FIXTURES / f"{POOL_STEM}.log").is_file()
    old = FIXTURES / "searchpath_existing _videos" / f"{OLD_STEM}.mkv"
    assert old.is_file()
    assert (FIXTURES / "searchpath_existing _videos" / f"{OLD_STEM}.log").is_file()


def test_raw_name_keeps_the_original_sibling_mismatch() -> None:
    """Go builds `stem + ".txt"` from the same name; the space stays there."""
    recording = FIXTURES / f"{POOL_STEM} .ts"
    assert sidecar_path(recording, "txt") == FIXTURES / f"{POOL_STEM} .txt"
    assert not sidecar_path(recording, "txt").exists()
    assert sidecar_kinds(recording) == []


@pytest.fixture
def normalized_recording(tmp_path: Path) -> Path:
    """Same files, one consistent stem - the production naming case."""
    for suffix in (" .ts", ".txt", ".log"):
        source = FIXTURES / f"{POOL_STEM}{suffix}"
        target = tmp_path / f"{POOL_STEM}{suffix.lstrip()}"
        shutil.copy2(source, target)
    return tmp_path / f"{POOL_STEM}.ts"


def test_txt_sibling_supplies_the_release_year(normalized_recording: Path) -> None:
    """realcase_test.go TestRealNewFilmTxt: Info= carries 2024."""
    assert sidecar_kinds(normalized_recording) == ["txt", "log", "description"]
    assert sidecar_fields(normalized_recording) == (
        2024,
        "Spielfilm Deutschland/Estland/Lettland 2024",
        100,
    )
    assert sidecar_year(normalized_recording) == 2024


def test_the_tuner_log_sibling_also_carries_the_release_year(
    normalized_recording: Path,
) -> None:
    """realcase_test.go TestRealNewFilmLog: Timer Name wins over recording time."""
    log = normalized_recording.with_suffix(".log").read_text(encoding="utf-8")
    assert "Timer Name: Die Löwin - Spielfilm Deutschland/Estland/Lettland 2024" in log
    assert "Timer Start: 03/08/2026 22:58:00" in log


def test_old_format_log_fallback_finds_its_year() -> None:
    """realcase_test.go TestRealOldFilmLog: 'Melodram Südafrika/2011'."""
    recording = FIXTURES / "searchpath_existing _videos" / f"{OLD_STEM}.mkv"
    from avior_mediamanagement.library import read_sidecar

    assert "Melodram Südafrika/2011" in read_sidecar(recording, "log")
    assert sidecar_year(recording) == 2011


def test_the_movie_year_uses_the_sidecar_not_the_file_name(
    normalized_recording: Path,
) -> None:
    from avior_mediamanagement.library import MovieFile

    movie = MovieFile(
        path=normalized_recording,
        canonical_key="dielöwin",
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=None,
        width=None,
        height=None,
        audio_codecs=(),
        audio_channels=(),
        probe_error=None,
        modified=normalized_recording.stat().st_mtime,
    )
    assert movie_year(movie) == 2024
