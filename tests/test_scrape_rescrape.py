from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from avior_mediamanagement import scrape_rescrape


def test_rescrape_runs_scraper_then_add_rating_for_single_recording(
    tmp_path: Path, monkeypatch
) -> None:
    recording = tmp_path / "Neuer Film 2020.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    old_xml = (
        "<movie><title>Alter Film</title><year>1900</year>"
        "<uniqueid type=\"tmdb\">999</uniqueid>"
        "<nfostatus>Check nfo file (year_difference=10)</nfostatus></movie>"
    )
    nfo.write_text(old_xml, encoding="utf-8")
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        scrape_rescrape,
        "ensure_llm_preflight",
        lambda model, timeout=None: calls.append(("preflight", model)) or "ok",
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "load_movie_genres",
        lambda source: calls.append(("genres", source)) or ["Spielfilm"],
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "clear_marker",
        lambda base: calls.append(("clear_marker", base)),
    )

    def fake_scrape(mkv_path, outfile, log_file, cfg, movie_genres=None):
        calls.append(
            (
                "scrape",
                mkv_path,
                cfg.use_plot_similarity,
                cfg.delete_scrapefail_marker,
                cfg.low_score_threshold,
                movie_genres,
            )
        )
        assert not Path(mkv_path).with_suffix(".nfo").exists()
        Path(mkv_path).with_suffix(".nfo").write_text(
            "<movie><title>Neuer Film</title><year>2020</year>"
            "<uniqueid type=\"tmdb\">42</uniqueid>"
            "<nfostatus>created</nfostatus></movie>",
            encoding="utf-8",
        )
        return scrape_rescrape.FileStatus.CREATED

    def fake_add_rating(nfo_path, outfile, log_file, cfg):
        calls.append(
            (
                "add_rating",
                nfo_path,
                cfg.use_plot_similarity,
                cfg.delete_scrapefail_marker,
                cfg.low_score_threshold,
            )
        )
        tree = ET.parse(nfo_path)
        ET.SubElement(tree.getroot(), "nfo_score").text = "14.5"
        tree.write(nfo_path, encoding="utf-8", xml_declaration=True)

    monkeypatch.setattr(scrape_rescrape, "create_missing_nfo_from_mkv", fake_scrape)
    monkeypatch.setattr(scrape_rescrape, "addrating2xmlfile", fake_add_rating)

    result = scrape_rescrape.rescrape_recording(recording, low_score_threshold=17.5)

    assert result["ok"] is True
    assert result["before"]["tmdb_id"] == "999"
    assert result["before"]["title"] == "Alter Film"
    assert result["after"]["tmdb_id"] == "42"
    assert result["after"]["title"] == "Neuer Film"
    assert result["after"]["nfo_score"] == 14.5
    assert result["tmdb_id"] == 42
    assert result["title"] == "Neuer Film"
    assert result["year"] == "2020"
    assert [call[0] for call in calls] == [
        "preflight",
        "genres",
        "clear_marker",
        "scrape",
        "add_rating",
    ]
    assert calls[3][2:] == (True, True, 17.5, ["Spielfilm"])
    assert calls[4][2:] == (True, True, 17.5)
    root = ET.parse(nfo).getroot()
    assert root.findtext("title") == "Neuer Film"
    assert root.findtext("year") == "2020"
    assert root.findtext("nfostatus") == "created"


def test_rescrape_restores_old_nfo_when_scraping_fails(
    tmp_path: Path, monkeypatch
) -> None:
    recording = tmp_path / "Film.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    old_xml = "<movie><title>Alt</title><nfostatus>Check nfo file</nfostatus></movie>"
    nfo.write_text(old_xml, encoding="utf-8")
    monkeypatch.setattr(scrape_rescrape, "ensure_llm_preflight", lambda *a, **k: "ok")
    monkeypatch.setattr(scrape_rescrape, "load_movie_genres", lambda _source: [])
    monkeypatch.setattr(scrape_rescrape, "clear_marker", lambda _base: None)
    monkeypatch.setattr(
        scrape_rescrape,
        "create_missing_nfo_from_mkv",
        lambda *a, **k: scrape_rescrape.FileStatus.FAILED,
    )

    result = scrape_rescrape.rescrape_recording(recording)

    assert result["ok"] is False
    assert "scraping failed" in result["error"]
    assert nfo.read_text(encoding="utf-8") == old_xml


def test_add_rating_recording_uses_existing_nfo_without_scraping(
    tmp_path: Path, monkeypatch
) -> None:
    recording = tmp_path / "Film.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    nfo.write_text(
        "<movie><title>Film</title><year>1999</year>"
        "<nfo_score>8.0</nfo_score><nfostatus>Check nfo file</nfostatus></movie>",
        encoding="utf-8",
    )
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        scrape_rescrape,
        "ensure_llm_preflight",
        lambda model, timeout=None: calls.append(("preflight", model)) or "ok",
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "create_missing_nfo_from_mkv",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("scraper called")),
    )

    def fake_add_rating(nfo_path, outfile, log_file, cfg):
        calls.append(
            (
                "add_rating",
                nfo_path,
                cfg.use_plot_similarity,
                cfg.write_plot_comparison_data,
                cfg.print_score,
                cfg.low_score_threshold,
            )
        )
        tree = ET.parse(nfo_path)
        root = tree.getroot()
        root.find("nfo_score").text = "15.0"
        tree.write(nfo_path, encoding="utf-8", xml_declaration=True)

    monkeypatch.setattr(scrape_rescrape, "addrating2xmlfile", fake_add_rating)

    result = scrape_rescrape.add_rating_recording(recording, low_score_threshold=18.5)

    assert result["ok"] is True
    assert result["before"]["nfo_score"] == 8.0
    assert result["after"]["nfo_score"] == 15.0
    assert calls == [
        ("preflight", scrape_rescrape.DEEPMODEL),
        ("add_rating", str(nfo), True, True, False, 18.5),
    ]


def test_add_rating_recording_reports_missing_nfo(tmp_path: Path) -> None:
    result = scrape_rescrape.add_rating_recording(tmp_path / "Film.mkv")

    assert result["ok"] is False
    assert result["error"] == "no .nfo beside the recording"


def test_add_rating_recording_restores_nfo_on_error(tmp_path: Path, monkeypatch) -> None:
    recording = tmp_path / "Film.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    old_xml = "<movie><title>Film</title><nfo_score>8.0</nfo_score></movie>"
    nfo.write_text(old_xml, encoding="utf-8")
    monkeypatch.setattr(scrape_rescrape, "ensure_llm_preflight", lambda *args, **kwargs: "ok")

    def fail_add_rating(nfo_path, outfile, log_file, cfg):
        Path(nfo_path).write_text("<broken", encoding="utf-8")
        raise RuntimeError("add_rating failed")

    monkeypatch.setattr(scrape_rescrape, "addrating2xmlfile", fail_add_rating)

    result = scrape_rescrape.add_rating_recording(recording)

    assert result["ok"] is False
    assert "add_rating failed" in result["error"]
    assert nfo.read_text(encoding="utf-8") == old_xml


def test_mark_nfo_ok_writes_lowercase_shared_library_status(tmp_path: Path) -> None:
    recording = tmp_path / "Film.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    nfo.write_text(
        "<movie><title>Film</title><nfostatus>Check nfo file (score=3.5)</nfostatus></movie>",
        encoding="utf-8",
    )

    result = scrape_rescrape.mark_nfo_ok(recording)

    assert result["ok"] is True
    root = ET.parse(nfo).getroot()
    assert root.findtext("nfostatus") == "nfo file ok"
