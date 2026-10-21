from __future__ import annotations

from pathlib import Path

from dvbviewer_timer.log_metadata import parse_current_log

CURRENT_LOG = (Path(__file__).parent / "fixtures" / "current_format.log").read_text(encoding="utf-8")



def test_parses_current_log_without_errors_line_as_zero_errors() -> None:
    metadata = parse_current_log(CURRENT_LOG)

    assert metadata is not None
    assert metadata.event_id == "12700"
    assert metadata.pdc == "0x2CD0F"
    assert metadata.timer_name == "Alles gelogen - Familienkomödie"
    assert metadata.timer_duration_seconds == 94 * 60
    assert metadata.errors == 0
    assert len(metadata.video_log_lines) == 1
    assert "H.264 Video" in metadata.video_log_lines[0]
    assert "1280x720" in metadata.video_log_lines[0]
    assert len(metadata.audio_log_lines) == 1
    assert "AC3 Audio Stereo" in metadata.audio_log_lines[0]
    assert metadata.recorded_duration_seconds == 88 * 60


def test_positive_errors_are_parsed_from_current_log() -> None:
    log = CURRENT_LOG.replace("Average Data Rate:", "Errors: 2\nAverage Data Rate:")

    metadata = parse_current_log(log)

    assert metadata is not None
    assert metadata.errors == 2


def test_old_or_incomplete_log_is_not_current_format() -> None:
    old_log = "ZDF HD 05/09/2024\nOriginalPath: old.ts\nRecorded/Length: 88m/94m\n"
    truncated = CURRENT_LOG.split("Total Size:", 1)[0]

    assert parse_current_log(old_log) is None
    assert parse_current_log(truncated) is None
