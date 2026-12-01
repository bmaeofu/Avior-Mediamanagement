from __future__ import annotations

from pathlib import Path

from avior_mediamanagement.config import LogQualityConfig
from avior_mediamanagement.log_metadata import (
    is_multichannel_log,
    log_video_resolution,
    parse_current_log,
    parse_log_facts,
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


TVHEADEND_LOG = (Path(__file__).parent / "fixtures" / "tvheadend_current.log").read_text(encoding="utf-8")


def facts(text: str, include_terms=(), exclude_terms=()):
    return parse_log_facts(
        text,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        include_terms=include_terms,
        exclude_terms=exclude_terms,
    )


def test_tvheadend_log_is_recognised_by_the_timer_name_marker() -> None:
    """The live install writes DVBMS logs; one header line identifies them."""
    parsed = facts(TVHEADEND_LOG)

    assert parsed.current_format is True
    assert parsed.complete is True
    assert parsed.usable is True


def test_tvheadend_log_exposes_quality_facts() -> None:
    parsed = facts(TVHEADEND_LOG)

    assert parsed.errors == 0
    assert (parsed.width, parsed.height) == (1280, 720)
    assert parsed.multichannel is False
    assert parsed.duration_seconds == 47 * 60 + 39


def test_errors_are_summed_wherever_they_appear() -> None:
    """avior-dedup counts every "Errors: <n>", not only a dedicated line."""
    log = TVHEADEND_LOG.replace(
        "Average Data Rate:",
        "02:18:00 Errors: 1 @5889,6 MB\n14:29:00 Errors: 2\nAverage Data Rate:",
    )

    assert facts(log).errors == 3


def test_completeness_is_reported_but_does_not_decide_the_format() -> None:
    """Only the header marker decides the format; completeness is informational."""
    truncated = TVHEADEND_LOG.split("Average Data Rate:", 1)[0]

    parsed = facts(truncated)

    assert parsed.current_format is True
    assert parsed.complete is False
    assert parsed.usable is True


def test_a_log_without_the_header_is_not_the_current_format() -> None:
    old = "ZDF HD 05/09/2024\nOriginalPath: old.ts\nRecorded/Length: 88m/94m\n"

    parsed = facts(old)

    assert parsed.current_format is False
    assert parsed.usable is False


def test_log_include_terms_are_reported_when_present() -> None:
    parsed = facts(
        TVHEADEND_LOG,
        include_terms=("Morden im Norden", "nicht vorhanden"),
    )

    assert parsed.include_hits == ("Morden im Norden",)


AVIOR_PROCESSED_LOG = """WDR HD Köln (AC3,deu) 26/11/2024
Device: Tvheadend:9983 20d48b009f 6
EventID: 2971, PDC: 0xD5D8F
Timer Name: Der Zürich-Krimi: Borchert und der eisige Tod
Timer Start: 26/11/2024 22:13:00
Timer Duration: 01:29:00 (89 min. incl. 2 min. lead time)
22:15:37 / 00:00:03 (~ 4,84 MB) PID 101: H.264 Video, 16:9, 1280x720, 50 fps
22:15:37 / 00:00:03 (~ 4,84 MB) PID 106: AC3 Audio 5.1, 48 khz, 448 kbps
23:43:11 / 01:27:37 (~ 6852,55 MB) Stop
Total Size: 6852,6 MB (7185423920 Bytes)

avior-go info
Module Results:
LengthModule: noch nicht - ok: r:87m / l:85m (d:-2% / t:20%)

Dupe Module Results:
DupPath: \\\\192.168.178.75\\media\\tv\\KrimiHD\\Der Zürich-Krimi Borchert und der eisige Tod.mkv
ErrorReplaceModule: noch nicht - ok
LogMatchModule: allow replacement - include match (mode include): -af aformat=channel_layouts=5.1

Encoder Info:
OutputPath: \\\\192.168.178.75\\media\\tv\\KrimiHD\\Der Zürich-Krimi Borchert und der eisige Tod.mkv
Parameters: -c:v av1_qsv -global_quality:v 26
"""


def test_the_dupe_module_report_is_not_searched_for_include_terms() -> None:
    """The report echoes the term that decided the last comparison.

    Searching it would find every term on every processed file and refresh it
    forever, which is exactly the loop this check exists to prevent.
    """
    parsed = facts(
        AVIOR_PROCESSED_LOG,
        include_terms=("-af aformat=channel_layouts=5.1",),
    )

    assert parsed.include_hits == ()


def test_the_module_results_block_is_not_searched_for_include_terms() -> None:
    """The whole report is a verdict, not evidence - only the source log counts."""
    log = AVIOR_PROCESSED_LOG.replace(
        "LengthModule: noch nicht - ok: r:87m / l:85m (d:-2% / t:20%)",
        "LengthModule: noch nicht - ok: r:87m / l:85m (d:-2% / t:20%) -tune hq",
    )

    parsed = facts(log, include_terms=("-tune hq",))

    assert parsed.include_hits == ()


def test_an_include_term_in_the_recording_section_still_counts() -> None:
    log = AVIOR_PROCESSED_LOG.replace(
        "Timer Duration: 01:29:00",
        "Timer Options: All Audio Tracks=1\nTimer Duration: 01:29:00",
    )

    parsed = facts(log, include_terms=("All Audio Tracks=1",))

    assert parsed.include_hits == ("All Audio Tracks=1",)


def test_an_include_term_in_the_encoder_parameters_still_counts() -> None:
    parsed = facts(
        AVIOR_PROCESSED_LOG,
        include_terms=("-c:v av1_qsv -global_quality:v",),
    )

    assert parsed.include_hits == ("-c:v av1_qsv -global_quality:v",)


def test_an_audio_line_without_ac3_state_is_unknown_not_stereo() -> None:
    """AAC/MP2-only logs say nothing about surround; that must not read as stereo."""
    log = TVHEADEND_LOG.replace(
        "PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps",
        "PID 5316: AAC Audio, 48 khz, 192 kbps",
    )

    parsed = facts(log)

    assert parsed.multichannel is None


def test_mp2_audio_counts_as_stereo() -> None:
    """DVB defines MP2 as a two-channel format, so a bare MP2 line is stereo."""
    log = TVHEADEND_LOG.replace(
        "PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps",
        "PID 5316: MP2 Audio, 48 khz, 192 kbps",
    )

    parsed = facts(log)

    assert parsed.multichannel is False


def test_an_aac_line_stays_unknown() -> None:
    """AAC can carry either layout, so the line alone decides nothing."""
    log = TVHEADEND_LOG.replace(
        "PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps",
        "PID 5316: AAC Audio, 48 khz, 192 kbps",
    )

    parsed = facts(log)

    assert parsed.multichannel is None


def test_a_log_without_any_audio_line_stays_unknown() -> None:
    log = TVHEADEND_LOG.replace(
        "13:41:04 / 00:00:01 (~ 0,55 MB) PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps\n",
        "",
    )

    parsed = facts(log)

    assert parsed.multichannel is None


def test_mpeg_audio_without_a_layout_counts_as_stereo() -> None:
    """Logs write "MPEG Audio" as well; it is the same two-channel format."""
    log = TVHEADEND_LOG.replace(
        "PID 5316: AC3 Audio Stereo, 48 khz, 384 kbps",
        "PID 5316: MPEG Audio, 48 khz, 192 kbps",
    )

    parsed = facts(log)

    assert parsed.multichannel is False


def test_the_old_log_format_states_resolution_and_the_broadcast_window() -> None:
    """The pre-"Timer Name:" format: "Video: 16:9 / 1280x720" and "20:15..21:45"."""
    from avior_mediamanagement.log_metadata import parse_log_facts

    text = (
        "arte HD 30.01.2010\n\n1492: Der Kolumbus-Effekt!\n20:15..21:45\n\n"
        "Deutschland 2009\n\n20:10:04 Start\n"
        "20:10:06 Video: 16:9 / 1280x720 @1,2 MB\n"
        "20:10:06 Audio: AC3 2/0 / 256 kbps / 48 khz @1,2 MB\n"
        "20:10:25 Errors: 1 @29,3 MB\n"
    )

    facts = parse_log_facts(
        text, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
    )

    assert facts.current_format is False
    assert (facts.width, facts.height) == (1280, 720)
    assert facts.duration_seconds == 90 * 60


def test_the_current_format_still_reads_its_own_lines() -> None:
    from avior_mediamanagement.log_metadata import parse_log_facts

    text = (
        "Device: Tvheadend:9983 1\nEventID: 1, PDC: 0x1\nTimer Name: X\n"
        "Timer Start: 05/09/2024 20:13:00\nTimer Duration: 01:34:00\n"
        "20:15:38 / 00:00:01 (~ 2 MB) PID 6110: H.264 Video, 16:9, 1920x1080, 50 fps\n"
        "21:44:10 / 01:28:33 (~ 9186 MB) Stop\nTotal Size: 1\n"
    )

    facts = parse_log_facts(
        text, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
    )

    assert facts.current_format is True
    assert (facts.width, facts.height) == (1920, 1080)
    # The elapsed stamp wins over any window the header might state.
    assert facts.duration_seconds == 1 * 3600 + 28 * 60 + 33


def test_include_wins_when_both_lists_match() -> None:
    """Avior-Go's LogMatchModule runs in "include" mode: include cannot be vetoed."""
    parsed = facts(
        TVHEADEND_LOG,
        include_terms=("AC3 Audio Stereo",),
        exclude_terms=("AC3 Audio Stereo",),
    )

    assert parsed.include_hits == ("AC3 Audio Stereo",)
    assert parsed.exclude_hits == ("AC3 Audio Stereo",)


def test_an_exclude_match_alone_keeps_the_file() -> None:
    parsed = facts(
        TVHEADEND_LOG,
        include_terms=("nicht vorhanden",),
        exclude_terms=("AC3 Audio Stereo",),
    )

    assert parsed.include_hits == ()
    assert parsed.exclude_hits == ("AC3 Audio Stereo",)
