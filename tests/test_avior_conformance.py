"""Guard that the timer service and avior-dedup use the same shared log rule.

Both now call movie_metadata.recording_log; the old MP2 divergence is gone.
The tests still load an avior-dedup checkout when available so drift is caught.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from avior_mediamanagement.log_metadata import (
    audio_state_from_line,
    count_log_errors,
    is_multichannel_log,
)

LIBRARY_CANDIDATES = [
    os.environ.get("AVIOR_DEDUP_SRC"),
    r"C:/repos/Avior-Dedup/src",
    "/repos/Avior-Dedup/src",
]


def _load_library():
    for candidate in LIBRARY_CANDIDATES:
        if candidate and Path(candidate).is_dir() and candidate not in sys.path:
            sys.path.insert(0, candidate)
    try:
        from avior_dedup.dedup.scanner import (  # noqa: PLC0415 - optional import
            _ac3_audio_state_from_line,
            count_errors,
            is_multichannel_from_log,
        )
    except Exception:  # noqa: BLE001 - the checkout is optional
        return None
    return _ac3_audio_state_from_line, count_errors, is_multichannel_from_log


LIBRARY = _load_library()
pytestmark = pytest.mark.skipif(
    LIBRARY is None, reason="avior-dedup checkout not available"
)

LINES = [
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 Audio 5.1, 48 khz, 448 kbps",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 Audio, 48 khz, 384 kbps",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AAC Audio, 48 khz, 192 kbps",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: MP2 Audio, 48 khz, 192 kbps",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 3/2, 48 khz",
    "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 2/0, 48 khz",
    "some unrelated line without audio",
]

FIXTURES = sorted((Path(__file__).parent / "fixtures").glob("*.log"))


def test_audio_state_matches_the_shared_library() -> None:
    """One implementation: no MP2 special case remains."""
    library_state, _count_errors, _is_multi = LIBRARY

    for line in LINES:
        assert audio_state_from_line(line) is library_state(line), line


def test_multichannel_verdict_matches_the_library() -> None:
    _library_state, _count_errors, library_multichannel = LIBRARY

    for fixture in FIXTURES:
        lines = fixture.read_text(encoding="utf-8").splitlines()
        assert is_multichannel_log(lines) == library_multichannel(lines), fixture.name


def test_error_count_matches_the_library() -> None:
    _library_state, library_errors, _is_multi = LIBRARY

    for fixture in FIXTURES:
        text = fixture.read_text(encoding="utf-8")
        assert count_log_errors(text) == library_errors(text.splitlines()), fixture.name
