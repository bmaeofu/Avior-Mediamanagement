from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from avior_mediamanagement.library import build_index, index_entry
from avior_mediamanagement.library_metadata import LibraryMetadataIndex
from avior_mediamanagement.library_metadata_worker import (
    LibraryMetadataWorker,
    read_movie_metadata,
)
from avior_mediamanagement.probe import MediaFacts


def movie(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    return index_entry(path, modified=path.stat().st_mtime)


def process_library(worker: LibraryMetadataWorker, library) -> None:
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())


def scanned_video(root: Path, name: str = "Film"):
    from avior_mediamanagement.library import scan_library

    path = root / f"{name}.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    index = scan_library([root])
    return index, index.by_path[path.as_posix()]


def test_metadata_extraction_reuses_sidecar_year_genre_and_log_parsers(tmp_path) -> None:
    recording = movie(tmp_path / "neutral" / "Film.mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nDate=20.11.2026\nTime=19:38:00\n"
        "Created=19.11.2026 10:11:12\nInfo=Dokumentation\n"
        "Description=Deutschland 2019|Sendungstext\n",
        encoding="utf-8",
    )
    recording.path.with_suffix(".log").write_text(
        "Device: DVB\nEventID: 42\nTimer Name: Film\n"
        "Timer Start: 20.11.2026 19:38:00\nTimer Duration: 00:45:00\n"
        "PID 1: H.264 Video, 1920x1080\nPID 2: AC3 Audio 5.1\n"
        "20:00:00 / 00:45:00\nErrors: 2\nTotal Size: 1 MB (1,000 Bytes)\n",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["recorded_at"] == "2026-11-20T19:38:00"
    assert saved["year"] == 2019
    assert saved["info_line"] == "Dokumentation"
    assert saved["genre"] == "doku"
    assert saved["duration_minutes"] == 45
    assert saved["resolution"] == "1920x1080"
    assert saved["audio"] == "5.1"
    assert saved["errors"] == 2
    assert saved["log_status"] == "current"

def test_metadata_extraction_keeps_series_name_from_txt(tmp_path) -> None:
    series_name = "42 - Die Antwort auf fast alles"
    recording = movie(tmp_path / "42 - Die Antwort auf fast alles - Mikrobiom.mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=42 - Die Antwort auf fast alles\n"
        "Info=Beherrscht uns das Mikrobiom?\n"
        f"Series={series_name}\n",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved.get("series_name") == series_name


def test_metadata_extraction_prefers_title_to_series_field(tmp_path) -> None:
    series_title = "42 - Die Antwort auf fast alles"
    recording = movie(tmp_path / "42 - Folge.mkv")
    recording.path.with_suffix(".txt").write_text(
        f"[0]\nTitle={series_title}\nSeries=42\n",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["series_name"] == series_title
    assert saved["series_name_source"] == "title"


def test_metadata_extraction_falls_back_to_series_when_title_is_missing(tmp_path) -> None:
    recording = movie(tmp_path / "Morden im Norden - Folge.mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nSeries=Morden im Norden\n",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["series_name"] == "Morden im Norden"
    assert saved["series_name_source"] == "series"



def test_recorded_date_uses_created_then_log_fallbacks(tmp_path) -> None:
    created = movie(tmp_path / "Created.mkv")
    created.path.with_suffix(".txt").write_text(
        "[Media]\nCreated=09.11.2026 20:15:04\n", encoding="utf-8"
    )
    created.path.with_suffix(".log").write_text(
        "Channel HD 01.01.2020\n", encoding="utf-8"
    )
    old = movie(tmp_path / "Old.mkv")
    old.path.with_suffix(".log").write_text(
        "ZDFinfo HD 06.12.2023\n\nDokumentation Deutschland 2018\n",
        encoding="utf-8",
    )

    created_data = read_movie_metadata(
        created, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
    )
    old_data = read_movie_metadata(
        old, resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b", audio_window_seconds=25
    )

    assert created_data["recorded_at"] == "2026-11-09T20:15:04"
    assert old_data["recorded_at"] == "2023-12-06"
    assert old_data["year"] == 2018


def test_missing_sidecars_are_completed_as_null_metadata(tmp_path) -> None:
    recording = movie(tmp_path / "neutral" / "No facts.mkv")

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["recorded_at"] is None
    assert saved["year"] is None
    assert saved["info_line"] is None
    assert saved["genre"] is None
    assert saved["duration_minutes"] is None
    assert saved["resolution"] is None
    assert saved["audio"] is None
    assert saved["errors"] is None
    assert saved["log_status"] == "missing"


def test_missing_sidecars_fall_back_to_ffprobe_facts(tmp_path) -> None:
    recording = movie(tmp_path / "neutral" / "No sidecars.mkv")

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
        probe=lambda _path: MediaFacts(1280, 720, 6),
    )

    assert saved["resolution"] == "1280x720"
    assert saved["audio"] == "5.1"
    assert saved["errors"] is None
    assert saved["log_status"] == "missing"


def test_missing_length_and_year_prefer_nfo_over_probe(tmp_path) -> None:
    recording = movie(tmp_path / "neutral" / "No sidecars.mkv")
    recording.path.with_suffix(".nfo").write_text(
        "<movie><premiered>2010-07-16</premiered><runtime>148</runtime></movie>",
        encoding="utf-8",
    )
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=Film\nDuration=00:50:00\n", encoding="utf-8"
    )
    recording.path.with_suffix(".log").write_text(
        "Device: DVB\nEventID: 42\nTimer Name: Film\n"
        "PID 1: H.264 Video, 1920x1080\nPID 2: AC3 Audio Stereo\n"
        "21:30:00 / 01:30:00 (~ 100 MB) Stop\nErrors: 0\nTotal Size: 1 MB (1,000 Bytes)\n",
        encoding="utf-8",
    )
    calls: list[Path] = []

    def probe(path):
        calls.append(path)
        return MediaFacts(1280, 720, 6, duration_seconds=8400)

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
        probe=probe,
    )

    assert saved["year"] == 2010
    assert saved["duration_minutes"] == 148
    assert saved["resolution"] == "1920x1080"
    assert saved["audio"] == "2.0"
    # The probe still runs for the real video runtime; the NFO runtime stays
    # the displayed duration.
    assert saved["video_runtime"] == 140
    assert calls == [recording.path]


def test_missing_length_without_nfo_uses_the_same_single_probe(tmp_path) -> None:
    recording = movie(tmp_path / "neutral" / "No sidecars or nfo.mkv")
    calls: list[Path] = []

    def probe(path):
        calls.append(path)
        return MediaFacts(1280, 720, 2, duration_seconds=5400)

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
        probe=probe,
    )

    assert saved["duration_minutes"] == 90
    assert saved["resolution"] == "1280x720"
    assert saved["audio"] == "2.0"
    assert calls == [recording.path]


def test_quality_facets_offer_indexed_resolutions_and_audio(tmp_path) -> None:
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {"path": "/media/tv/a.mkv", "video_mtime": 1.0, "year": 2010, "resolution": "1280x720", "audio": "2.0"},
            {"path": "/media/tv/b.mkv", "video_mtime": 1.0, "year": 2024, "resolution": "1920x1080", "audio": "5.1"},
            {"path": "/media/tv/c.mkv", "video_mtime": 1.0, "year": 2010, "resolution": "720x576", "audio": "2.0"},
        ]
    )

    assert store.resolutions() == ["1920x1080", "1280x720", "720x576"]
    assert store.audios() == ["5.1", "2.0"]
    assert store.years() == [2010, 2024]


def test_nfo_year_takes_precedence_over_txt_without_meta_year(tmp_path) -> None:
    recording = movie(tmp_path / "Oktoberfest 1900.mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=Oktoberfest 1900 (1/6)\nInfo=Die Vision\n"
        "Description=Opulent erzählt \"Oktoberfest 1900\" den Kampf zweier Bierdynastien.\n",
        encoding="utf-8",
    )
    recording.path.with_suffix(".nfo").write_text(
        "<movie><premiered>2005-09-01</premiered><runtime>47</runtime></movie>",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
        probe=lambda _path: MediaFacts(1280, 720, 6, duration_seconds=8400),
    )

    assert saved["year"] == 2005
    assert saved["duration_minutes"] == 47
    assert saved["nfo_year"] == 2005
    assert saved["txt_year"] is None
    assert saved["nfo_runtime"] == 47
    assert saved["txt_runtime"] is None
    assert saved["nfo_score"] is None


def test_worker_stores_nfo_and_txt_years_runtimes_and_score_separately(tmp_path) -> None:
    recording = movie(tmp_path / "Film (1999).mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=Film\nInfo=(Original) - Spielfilm USA 1999\nDuration=90\n"
        "Description=Die Geschichte.\n",
        encoding="utf-8",
    )
    recording.path.with_suffix(".nfo").write_text(
        "<movie><year>1903</year><runtime>12</runtime><nfo_score>12.5</nfo_score>"
        "<nfostatus>Check nfo file (year_difference=3)</nfostatus>"
        "<year_diff>3</year_diff><plot_sim_score>0.8500</plot_sim_score>"
        "<nfo_score_type>plot</nfo_score_type></movie>",
        encoding="utf-8",
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["year"] == 1903
    assert saved["nfo_year"] == 1903
    assert saved["txt_year"] == 1999
    assert saved["nfo_runtime"] == 12
    assert saved["txt_runtime"] == 90
    assert saved["nfo_score"] == 12.5
    assert saved["nfo_status"] == "Check nfo file (year_difference=3)"
    assert saved["year_diff"] == 3
    assert saved["plot_sim_score"] == 0.85
    assert saved["nfo_score_type"] == "plot"
    assert saved["nfo_detail_scanned"] == 1

    assert saved["discrepancy_scanned"] == 1

    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch([saved])
    row = store.get(saved["path"], saved["video_mtime"])
    assert row is not None
    assert row["nfo_year"] == 1903
    assert row["txt_year"] == 1999
    assert row["nfo_runtime"] == 12
    assert row["txt_runtime"] == 90
    assert row["nfo_score"] == 12.5
    assert row["nfo_status"] == "Check nfo file (year_difference=3)"
    assert row["year_diff"] == 3
    assert row["plot_sim_score"] == 0.85
    assert row["nfo_score_type"] == "plot"


def test_changed_nfo_refreshes_discrepancy_without_reindexing_the_video(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    nfo = recording.path.with_suffix(".nfo")
    nfo.write_text(
        "<movie><year>1903</year><runtime>12</runtime><nfo_score>12.5</nfo_score>"
        "<nfostatus>Check nfo file (year_difference=3)</nfostatus>"
        "<year_diff>3</year_diff><plot_sim_score>0.85</plot_sim_score>"
        "<nfo_score_type>plot</nfo_score_type></movie>",
        encoding="utf-8",
    )
    changed = index_entry(
        recording.path,
        modified=recording.modified,
        nfo_modified=nfo.stat().st_mtime,
    )
    library = build_index((changed,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "Film",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "tmdb_scanned": 1,
                "txt_scanned": 1,
                "probe_scanned": 1,
                "year_checked": 1,
                "discrepancy_scanned": 1,
                "nfo_detail_scanned": 1,
                "video_runtime_scanned": 1,
                "log_status": "current",
                "nfo_status": "nfo file ok",
                "nfo_mtime": 1.0,
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {}

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == []
    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["nfo_status"] == "Check nfo file (year_difference=3)"
    assert saved["nfo_mtime"] == nfo.stat().st_mtime
    assert saved["nfo_year"] == 1903
    assert saved["plot_sim_score"] == 0.85
    assert saved["nfo_score_type"] == "plot"
    assert saved["discrepancy_scanned"] == 1
    assert store.scrape_discrepancies()["total"] == 1


def test_worker_backfills_discrepancy_values_for_current_rows(tmp_path) -> None:
    recording = movie(tmp_path / "Film (1999).mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=Film\nInfo=(Original) - Spielfilm USA 1999\nDuration=90\n",
        encoding="utf-8",
    )
    recording.path.with_suffix(".nfo").write_text(
        "<movie><year>1903</year><runtime>12</runtime><nfo_score>12.5</nfo_score>"
        "<nfostatus>Check nfo file (year_difference=3)</nfostatus>"
        "<year_diff>3</year_diff><plot_sim_score>0.85</plot_sim_score>"
        "<nfo_score_type>plot</nfo_score_type></movie>",
        encoding="utf-8",
    )
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    # An enriched row from before the five comparison columns existed.
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "year": 1903,
                "series_name": "Film",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "tmdb_scanned": 1,
                "txt_scanned": 1,
                "probe_scanned": 1,
                "year_checked": 1,
                "resolution": "1280x720",
                "audio": "2.0",
                "duration_minutes": 12,
                "log_status": "current",
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {}

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == []
    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["discrepancy_scanned"] == 1
    assert saved["nfo_year"] == 1903
    assert saved["txt_year"] == 1999
    assert saved["nfo_runtime"] == 12
    assert saved["txt_runtime"] == 90
    assert saved["nfo_score"] == 12.5
    assert saved["nfo_status"] == "Check nfo file (year_difference=3)"
    assert saved["year_diff"] == 3
    assert saved["plot_sim_score"] == 0.85
    assert saved["nfo_score_type"] == "plot"
    assert saved["nfo_detail_scanned"] == 1


def test_worker_backfills_video_runtime_for_nfo_rows(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    recording.path.with_suffix(".nfo").write_text(
        "<movie><year>1903</year><runtime>12</runtime></movie>", encoding="utf-8"
    )
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "year": 1903,
                "series_name": "Film",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "tmdb_scanned": 1,
                "txt_scanned": 1,
                "probe_scanned": 1,
                "year_checked": 1,
                "discrepancy_scanned": 1,
                "nfo_runtime": 12,
                "video_runtime_scanned": 0,
                "log_status": "current",
            }
        ]
    )
    probes: list[Path] = []

    def probe(path: Path) -> MediaFacts:
        probes.append(path)
        return MediaFacts(1920, 1080, 6, duration_seconds=5400)

    worker = LibraryMetadataWorker(store, probe=probe, extractor=lambda _item: {})
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["video_runtime"] == 90
    assert saved["video_runtime_scanned"] == 1
    assert probes == [recording.path]


def test_full_scan_reprocesses_rows_whose_year_is_only_a_title_year(tmp_path) -> None:
    recording = movie(tmp_path / "Oktoberfest 1900.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "Oktoberfest 1900",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "year": 1900,
                "log_status": "current",
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {
            "path": item.path.as_posix(),
            "series_name": "Oktoberfest 1900",
            "series_name_source": "title",
            "year": None,
            "nfo_scanned": 1,
        }

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == ["Oktoberfest 1900"]
    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["year"] is None


def test_set_library_midflight_publishes_only_the_newest_rows(tmp_path) -> None:
    """A snapshot swapped while the initial read runs never lands in rows.

    The initial get_many runs in a thread; a set_library that arrives during
    it must leave worker.rows holding the newest snapshot's paths only.
    """
    old = movie(tmp_path / "Alt.mkv")
    new = movie(tmp_path / "Neu.mkv")
    old_library = build_index((old,))
    new_library = build_index((new,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": old.path.as_posix(),
                "video_mtime": old.modified,
                "series_name": "Alt",
                "series_name_source": "title",
            }
        ]
    )
    gate = threading.Event()
    real_get_many = store.get_many

    def gated_get_many(pairs):
        gate.wait(5)
        return real_get_many(pairs)

    store.get_many = gated_get_many

    worker = LibraryMetadataWorker(store, extractor=lambda _item: {})
    worker.set_library(old_library)

    async def run() -> None:
        worker.start()
        try:
            # The worker is now blocked inside its initial thread read.
            worker.set_library(new_library)
            gate.set()
            for _ in range(500):
                if worker.complete and worker.rows:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError(
                    f"metadata indexing stalled at {worker.progress}"
                )
        finally:
            await worker.stop()

    asyncio.run(run())

    assert set(worker.rows) == {new.path.as_posix()}


def test_worker_commits_batches_without_blocking_and_resumes_after_shutdown(tmp_path) -> None:
    first = movie(tmp_path / "First.mkv")
    second = movie(tmp_path / "Second.mkv")
    third = movie(tmp_path / "Third.mkv")
    library = build_index((first, second, third))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    second_started = threading.Event()
    release_second = threading.Event()

    def extract(recording):
        if recording.path.stem == "Second":
            second_started.set()
            assert release_second.wait(2)
        return {"path": recording.path.as_posix(), "genre": "doku"}

    worker = LibraryMetadataWorker(store, batch_size=1, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            assert await asyncio.to_thread(second_started.wait, 1)
            saved_first = store.get(first.path.as_posix(), first.modified)
            assert saved_first is not None
            assert saved_first["genre"] == "doku"

            heartbeat = asyncio.Event()

            async def pulse() -> None:
                await asyncio.sleep(0)
                heartbeat.set()

            await asyncio.wait_for(pulse(), timeout=0.5)
            assert heartbeat.is_set()

            stopping = asyncio.create_task(worker.stop())
            await asyncio.sleep(0)
            release_second.set()
            await stopping
        finally:
            release_second.set()
            await worker.stop()

    asyncio.run(run())
    assert store.get(first.path.as_posix(), first.modified) is not None
    assert store.get(second.path.as_posix(), second.modified) is not None
    assert store.get(third.path.as_posix(), third.modified) is None

    resumed_calls: list[str] = []

    def extract_resumed(recording):
        resumed_calls.append(recording.path.stem)
        return {"path": recording.path.as_posix(), "genre": "doku"}

    resumed = LibraryMetadataWorker(store, batch_size=1, extractor=extract_resumed)
    resumed.set_library(library)

    async def finish_resume() -> None:
        resumed.start()
        try:
            for _ in range(500):
                if resumed.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {resumed.progress}")
        finally:
            await resumed.stop()

    asyncio.run(finish_resume())
    assert resumed_calls == ["Third"]


def test_new_text_and_log_sidecars_refresh_existing_recording(tmp_path) -> None:
    from avior_mediamanagement.library import scan_library

    root = tmp_path / "tv"
    library, _ = scanned_video(root)
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    calls: list[str] = []

    def extract(item):
        calls.append(item.path.stem)
        return read_movie_metadata(
            item,
            resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
            audio_window_seconds=25,
        )

    process_library(LibraryMetadataWorker(store, extractor=extract), library)
    first = store.get((root / "Film.mkv").as_posix(), (root / "Film.mkv").stat().st_mtime)
    assert first is not None and first["log_status"] == "missing" and len(calls) == 1

    (root / "Film.txt").write_text(
        "[0]\nTitle=Hauptfilm\nInfo=Doku\n"
        "Description=Deutschland 2020|Ein Film über etwas.",
        encoding="utf-8",
    )
    (root / "Film.log").write_text(
        "PID 1: H.264 Video, 1920x1080\nPID 2: AC3 Audio 5.1\n",
        encoding="utf-8",
    )
    changed = scan_library([root])
    process_library(LibraryMetadataWorker(store, extractor=extract), changed)

    saved = store.get((root / "Film.mkv").as_posix(), (root / "Film.mkv").stat().st_mtime)
    assert len(calls) == 2
    assert saved is not None
    assert saved["year"] == 2020
    assert saved["info_line"] == "Doku"
    assert saved["series_name"] == "Hauptfilm"
    assert saved["resolution"] == "1920x1080"
    assert saved["log_status"] != "missing"


def test_plot_and_artwork_changes_update_sidecar_signature_without_reparsing(tmp_path) -> None:
    from avior_mediamanagement.library import scan_library

    root = tmp_path / "tv"
    library, entry = scanned_video(root)
    (root / "Film.log").write_text(
        "Device: DVB\nEventID: 42\nTimer Name: Film\n"
        "Timer Start: 20.11.2026 19:38:00\nTimer Duration: 00:45:00\n"
        "PID 1: H.264 Video, 1920x1080\nPID 2: AC3 Audio 5.1\n"
        "20:00:00 / 00:45:00\nErrors: 0\n",
        encoding="utf-8",
    )
    library = scan_library([root])
    entry = library.by_path[entry.path.as_posix()]
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    calls: list[str] = []

    def extract(item):
        calls.append(item.path.stem)
        return read_movie_metadata(
            item,
            resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
            audio_window_seconds=25,
        )

    process_library(LibraryMetadataWorker(store, extractor=extract), library)
    assert calls == ["Film"]
    first = store.get(entry.path.as_posix(), entry.modified)
    assert first is not None

    (root / "Film.plot.txt").write_text("NFO aus Scraper", encoding="utf-8")
    (root / "Film-poster.jpg").write_bytes(b"poster")
    (root / "Film-fanart.jpg").write_bytes(b"fanart")
    changed = scan_library([root])
    process_library(LibraryMetadataWorker(store, extractor=extract), changed)

    saved = store.get(entry.path.as_posix(), entry.modified)
    assert calls == ["Film"]
    assert saved is not None
    assert saved["sidecar_signature"] != first["sidecar_signature"]
    assert saved["sidecar_scanned"] == 1
    assert saved["nfo_status"] == first["nfo_status"]


@pytest.mark.parametrize("new_sidecar", [False, True])
def test_legacy_sidecar_cache_baselines_existing_but_reads_added_text(tmp_path, new_sidecar):
    from avior_mediamanagement.library import scan_library

    root = tmp_path / "tv"
    path = root / "Film.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    (root / "Film.log").write_text(
        "Device: DVB\nEventID: 42\nTimer Name: Film\n"
        "Timer Start: 20.11.2026 19:38:00\nTimer Duration: 00:45:00\n"
        "PID 1: H.264 Video, 1920x1080\nPID 2: AC3 Audio 5.1\n"
        "20:00:00 / 00:45:00\nErrors: 0\n",
        encoding="utf-8",
    )
    if not new_sidecar:
        (root / "Film.txt").write_text("Title=Alt\nInfo=Doku\n", encoding="utf-8")
    library = scan_library([root])
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    calls: list[str] = []

    def extract(item):
        calls.append(item.path.stem)
        return read_movie_metadata(
            item,
            resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
            audio_window_seconds=25,
        )

    process_library(LibraryMetadataWorker(store, extractor=extract), library)
    old = store.get(path.as_posix(), path.stat().st_mtime)
    assert old is not None
    # Mark the row as an old cache: the new tracking columns are absent.
    old.pop("txt_mtime", None)
    old.pop("log_mtime", None)
    old.pop("sidecar_signature", None)
    old["sidecar_scanned"] = 0
    store.upsert_batch([old])
    calls.clear()
    if new_sidecar:
        (root / "Film.txt").write_text("Title=Neu\nInfo=Bericht\n", encoding="utf-8")
    changed = scan_library([root])
    process_library(LibraryMetadataWorker(store, extractor=extract), changed)

    saved = store.get(path.as_posix(), path.stat().st_mtime)
    assert saved is not None
    assert saved["sidecar_scanned"] == 1
    if new_sidecar:
        assert calls == ["Film"]
        assert saved["info_line"] == "Bericht"
    else:
        assert calls == []
        assert saved["info_line"] == "Doku"


def test_removing_a_sidecar_reprocesses_metadata(tmp_path) -> None:
    from avior_mediamanagement.library import scan_library

    root = tmp_path / "tv"
    path = root / "Film.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    (root / "Film.txt").write_text("Title=Alt\nInfo=Doku\n", encoding="utf-8")
    library = scan_library([root])
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    calls: int = 0

    def extract(item):
        nonlocal calls
        calls += 1
        return read_movie_metadata(
            item,
            resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
            audio_window_seconds=25,
        )

    process_library(LibraryMetadataWorker(store, extractor=extract), library)
    assert calls == 1
    (root / "Film.txt").unlink()
    changed = scan_library([root])
    process_library(LibraryMetadataWorker(store, extractor=extract), changed)

    saved = store.get(path.as_posix(), path.stat().st_mtime)
    assert calls == 2
    assert saved is not None
    assert saved["info_line"] is None


def test_worker_resumes_matching_mtimes_and_reprocesses_changed_video(tmp_path) -> None:
    path = tmp_path / "Film.mkv"
    recording = movie(path)
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    calls: list[float | None] = []

    def extract(item):
        calls.append(item.modified)
        return {"path": item.path.as_posix(), "video_mtime": item.modified, "year": 2020}

    async def process(current_library) -> None:
        worker = LibraryMetadataWorker(store, extractor=extract)
        worker.set_library(current_library)
        worker.start()
        try:
            for _ in range(500):
                if worker.progress[0] == worker.progress[1]:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(process(library))
    assert calls == [recording.modified]

    path.write_bytes(b"new video version")
    new_mtime = recording.modified + 10
    import os

    os.utime(path, (new_mtime, new_mtime))
    changed = index_entry(path, modified=path.stat().st_mtime)
    asyncio.run(process(build_index((changed,))))

    assert calls == [recording.modified, changed.modified]
    assert store.get(path.as_posix(), recording.modified) is None
    assert store.get(path.as_posix(), changed.modified)["year"] == 2020


def test_restored_library_reprocesses_legacy_series_metadata(tmp_path) -> None:
    recording = movie(tmp_path / "42 - Die Antwort auf fast alles - Mikrobiom.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "42",
            }
        ]
    )
    extracted: list[str] = []
    extracted_event = threading.Event()

    def extract(item):
        extracted.append(item.path.stem)
        extracted_event.set()
        return {
            "path": item.path.as_posix(),
            "series_name": "42 - Die Antwort auf fast alles",
            "series_name_source": "title",
        }

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.restore_library(library)

    async def run() -> None:
        worker.start()
        try:
            assert await asyncio.to_thread(extracted_event.wait, 1)
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == [recording.path.stem]
    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["series_name"] == "42 - Die Antwort auf fast alles"
    assert saved["series_name_source"] == "title"


def test_restoring_library_waits_for_scan_before_extracting(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {"path": item.path.as_posix(), "genre": "doku"}

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.restore_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.pending:
                    break
                await asyncio.sleep(0.01)
            assert worker.pending
            assert worker.progress == (0, 1)
            assert extracted == []

            worker.set_library(library)
            for _ in range(500):
                if worker.complete:
                    break
                await asyncio.sleep(0.01)
            assert worker.complete
        finally:
            await worker.stop()

    asyncio.run(run())
    assert extracted == ["Film"]



def test_full_scan_reprocesses_cached_rows_missing_quality(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "Film",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "resolution": None,
                "audio": None,
                "log_status": "missing",
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {
            "path": item.path.as_posix(),
            "series_name": "Film",
            "series_name_source": "title",
            "resolution": "1280x720",
            "audio": "5.1",
            "nfo_scanned": 1,
        }

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == ["Film"]
    saved = store.get(recording.path.as_posix(), recording.modified)
    assert saved is not None
    assert saved["resolution"] == "1280x720"
    assert saved["audio"] == "5.1"


def test_extraction_marks_a_failed_probe_as_scanned(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
        probe=lambda _path: None,
    )

    assert saved["probe_scanned"] == 1
    assert saved["resolution"] is None
    assert saved["year_checked"] == 1


def test_a_file_ffprobe_could_not_read_is_not_probed_again(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "Film",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "tmdb_scanned": 1,
                "txt_scanned": 1,
                "probe_scanned": 1,
                "resolution": None,
                "audio": None,
                "log_status": "missing",
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {}

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == []


def test_a_checked_title_year_is_not_reextracted(tmp_path) -> None:
    recording = movie(tmp_path / "Film 2019.mkv")
    library = build_index((recording,))
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    store.upsert_batch(
        [
            {
                "path": recording.path.as_posix(),
                "video_mtime": recording.modified,
                "series_name": "Film 2019",
                "series_name_source": "title",
                "nfo_scanned": 1,
                "tmdb_scanned": 1,
                "txt_scanned": 1,
                "probe_scanned": 1,
                "year_checked": 1,
                "year": 2019,
                "resolution": "1280x720",
                "audio": "2.0",
                "duration_minutes": 90,
                "log_status": "current",
            }
        ]
    )
    extracted: list[str] = []

    def extract(item):
        extracted.append(item.path.stem)
        return {}

    worker = LibraryMetadataWorker(store, extractor=extract)
    worker.set_library(library)

    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())

    assert extracted == []

def test_nfo_ratings_reads_imdb_and_tmdb(tmp_path: Path) -> None:
    from movie_metadata.nfo_xml import ratings_map

    video = tmp_path / "Küss mich, Tiger!.mkv"
    video.write_bytes(b"")
    (tmp_path / "Küss mich, Tiger!.nfo").write_text(
        "<?xml version='1.0' encoding='utf-8'?>\n"
        "<movie><ratings>\n"
        "  <rating name=\"imdb\" max=\"10\" default=\"true\"><value>5.800000</value><votes>68</votes></rating>\n"
        "  <rating name=\"themoviedb\" max=\"10\"><value>5.800000</value><votes>4</votes></rating>\n"
        "</ratings></movie>",
        encoding="utf-8",
    )

    ratings = ratings_map(video.with_suffix(".nfo"))

    assert ratings == {
        "imdb_rating": 5.8,
        "imdb_votes": 68,
        "tmdb_rating": 5.8,
        "tmdb_votes": 4,
    }

def test_metadata_carries_tmdb_id_and_txt_title_series(tmp_path) -> None:
    recording = movie(tmp_path / "Film.mkv")
    recording.path.with_suffix(".txt").write_text(
        "[0]\nTitle=Die Serie - Der Fall\nSeries=Die Serie\nInfo=Krimi\n",
        encoding="utf-8",
    )
    recording.path.with_suffix(".nfo").write_text(
        '<movie><uniqueid type="tmdb">852148</uniqueid></movie>', encoding="utf-8"
    )

    saved = read_movie_metadata(
        recording,
        resolution_pattern=r"\b(\d{3,4}x\d{3,4})\b",
        audio_window_seconds=25,
    )

    assert saved["tmdb_id"] == "852148"
    assert saved["tmdb_scanned"] == 1
    assert saved["txt_title"] == "Die Serie - Der Fall"
    assert saved["txt_series"] == "Die Serie"
    assert saved["txt_scanned"] == 1


def test_a_video_without_an_nfo_has_no_ratings(tmp_path: Path) -> None:
    from movie_metadata.nfo_xml import ratings_map

    video = tmp_path / "Ohne NFO.mkv"
    video.write_bytes(b"")

    assert ratings_map(video.with_suffix(".nfo")) == {
        "imdb_rating": None,
        "imdb_votes": None,
        "tmdb_rating": None,
        "tmdb_votes": None,
    }


def _finish(worker: LibraryMetadataWorker) -> None:
    async def run() -> None:
        worker.start()
        try:
            for _ in range(500):
                if worker.complete and worker.rows:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError(f"metadata indexing stalled at {worker.progress}")
        finally:
            await worker.stop()

    asyncio.run(run())


def test_apply_genre_rows_publishes_only_rows_still_current_after_a_rescan(tmp_path) -> None:
    """A parallel rescan wins over a genre job publishing its results.

    Rows whose file was replaced (new mtime) or removed keep the fresh view;
    the genre job's stale values neither overwrite them nor re-create a
    deleted path.
    """
    import os

    kept = movie(tmp_path / "Behalten.mkv")
    replaced = movie(tmp_path / "Ersetzt.mkv")
    removed = movie(tmp_path / "Weg.mkv")
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    worker = LibraryMetadataWorker(store, extractor=lambda _item: {})
    worker.set_library(build_index((kept, replaced, removed)))
    _finish(worker)

    # A parallel scan: one file rewritten, one deleted, one untouched.
    replaced.path.write_bytes(b"new video")
    os.utime(replaced.path, (1_000_000.0, 1_000_000.0))
    new_replaced = index_entry(replaced.path, modified=1_000_000.0)
    removed.path.unlink()
    worker.set_library(build_index((kept, new_replaced)))
    _finish(worker)

    revision = worker.rows_revision
    worker.apply_genre_rows(
        [
            {
                "path": kept.path.as_posix(),
                "video_mtime": kept.modified,
                "content_genres": '["Krimi"]',
                "genre_source": "epg",
                "genre_checked": 0,
            },
            {
                "path": replaced.path.as_posix(),
                "video_mtime": replaced.modified,
                "content_genres": '["Drama"]',
                "genre_source": "epg",
                "genre_checked": 0,
            },
            {
                "path": removed.path.as_posix(),
                "video_mtime": removed.modified,
                "content_genres": '["Dokumentation"]',
                "genre_source": "epg",
                "genre_checked": 0,
            },
        ]
    )

    assert worker.rows[kept.path.as_posix()]["content_genres"] == '["Krimi"]'
    assert worker.rows[replaced.path.as_posix()].get("content_genres") is None
    assert removed.path.as_posix() not in worker.rows
    assert worker.rows_revision == revision + 1


def test_apply_genre_rows_skips_everything_when_nothing_matches(tmp_path) -> None:
    """A fully stale publication leaves the view and its revision alone."""
    kept = movie(tmp_path / "Aktuell.mkv")
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    worker = LibraryMetadataWorker(store, extractor=lambda _item: {})
    worker.set_library(build_index((kept,)))
    _finish(worker)

    revision = worker.rows_revision
    worker.apply_genre_rows(
        [
            {"path": kept.path.as_posix(), "video_mtime": 42.0, "content_genres": '["Krimi"]'},
            {
                "path": (tmp_path / "Unbekannt.mkv").as_posix(),
                "video_mtime": 1.0,
                "content_genres": '["Drama"]',
            },
        ]
    )

    assert worker.rows[kept.path.as_posix()].get("content_genres") is None
    assert (tmp_path / "Unbekannt.mkv").as_posix() not in worker.rows
    assert worker.rows_revision == revision


def test_apply_genre_rows_never_adds_rows_the_worker_has_not_published(tmp_path) -> None:
    """While a scan is still pending, genre results wait for the worker.

    A queued snapshot does not vouch for paths the worker has not read yet;
    the genre publication must not seed the view itself.
    """
    film = movie(tmp_path / "Film.mkv")
    store = LibraryMetadataIndex(tmp_path / "metadata.sqlite")
    worker = LibraryMetadataWorker(store, extractor=lambda _item: {})
    worker.set_library(build_index((film,)))
    assert worker.rows == {}

    worker.apply_genre_rows(
        [
            {
                "path": film.path.as_posix(),
                "video_mtime": film.modified,
                "content_genres": '["Krimi"]',
                "genre_source": "epg",
                "genre_checked": 0,
            }
        ]
    )

    assert worker.rows == {}
