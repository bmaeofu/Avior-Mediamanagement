from __future__ import annotations

from pathlib import Path

from dvbviewer_timer.config import LogQualityConfig
from dvbviewer_timer.log_metadata import (
    is_multichannel_log,
    log_video_resolution,
    parse_current_log,
)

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


def test_log_video_resolution_reads_pid_line() -> None:
    lines = ("20:15:38 / 00:00:01 (~ 2,51 MB) PID 6110: H.264 Video, 16:9, 1280x720, 50 fps",)
    assert log_video_resolution(lines, r"\b(\d{3,4}x\d{3,4})\b") == (1280, 720)
    assert log_video_resolution((), r"\b(\d{3,4}x\d{3,4})\b") is None


def _log_with(start_audio: str, later_audio: str | None = None) -> list[str]:
    lines = [
        "Timer Name: Test",
        "06:38:59 / 00:00:00 (~ 0,00 MB) Start",
        "06:39:01 / 00:00:01 (~ 0,49 MB) PID 5351: H.264 Video, 16:9, 1280x720, 50 fps",
        f"06:39:01 / 00:00:01 (~ 0,49 MB) PID 5356: {start_audio}",
    ]
    if later_audio is not None:
        lines.append(f"06:45:00 / 00:06:00 (~ 500 MB) PID 5356: {later_audio}")
    lines.append("07:06:49 / 00:27:49 (~ 1111 MB) Stop")
    return lines


def test_multichannel_detected_from_start_window() -> None:
    assert is_multichannel_log(_log_with("AC3 Audio 5.1, 48 khz, 448 kbps")) is True
    assert is_multichannel_log(_log_with("AC3 Audio 5.0, 48 khz, 448 kbps")) is True
    assert is_multichannel_log(_log_with("AC3 Audio Stereo, 48 khz, 448 kbps")) is False


def test_multichannel_ignores_later_audio_changes() -> None:
    # Only the start window decides; a later track switch must not flip the verdict.
    assert is_multichannel_log(
        _log_with("AC3 Audio Stereo, 48 khz, 448 kbps", "AC3 Audio 5.1, 48 khz, 448 kbps")
    ) is False
    assert is_multichannel_log(
        _log_with("AC3 Audio 5.1, 48 khz, 448 kbps", "AC3 Audio Stereo, 48 khz, 448 kbps")
    ) is True


def test_multichannel_supports_channel_pair_notation() -> None:
    assert is_multichannel_log(_log_with("AC3 3/2, 48 khz, 448 kbps")) is True
    assert is_multichannel_log(_log_with("AC3 2/0, 48 khz, 192 kbps")) is False


def test_multichannel_falls_back_to_whole_log_without_markers() -> None:
    assert is_multichannel_log(["PID 1: AC3 Audio 5.1, 48 khz, 448 kbps"]) is True
    assert is_multichannel_log(["PID 1: AC3 Audio Stereo, 48 khz, 448 kbps"]) is False
