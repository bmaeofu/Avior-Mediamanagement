from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from movie_metadata import llm
from movie_metadata.llm_provider import ConfiguredEndpoint

from avior_mediamanagement import scrape_rescrape


@pytest.mark.parametrize("operation", ["add_rating_recording", "rescrape_recording"])
@pytest.mark.parametrize("available", ["primary", "secondary", "request-fallback", None])
def test_plot_comparison_uses_only_decision_hosts(tmp_path, monkeypatch, operation, available):
    from types import SimpleNamespace

    video = tmp_path / "Film.mkv"
    video.touch()
    nfo = video.with_suffix(".nfo")
    original = b"<movie><title>Film</title><nfostatus>Check nfo file</nfostatus></movie>"
    nfo.write_bytes(original)
    clients = {}
    for key, model in ((llm.PREFERRED, "primary"), (llm.FALLBACK, "secondary")):
        endpoint = ConfiguredEndpoint(api="decisions", base_url="https://test.invalid", model=model, api_key="test")
        clients[key] = {"endpoint": endpoint, "client": endpoint, "model": model}
    clients[llm.LOCAL_PREFERRED] = {"model": "legacy", "base_url": "http://legacy.invalid"}
    monkeypatch.setattr(llm, "CLIENTS", clients)
    monkeypatch.setattr(llm, "active_client_key", None)
    monkeypatch.setattr(llm, "_active_client_model", None)
    monkeypatch.setattr(llm, "DEEPMODEL", "primary")
    monkeypatch.setenv("LLM_DECISION_INDEPENDENT_QUOTAS", "1")
    monkeypatch.setattr(llm, "check_ollama_instance_and_model", lambda *a, **kw: pytest.fail("legacy host probed"))
    requests = []

    def decide(self, prompt, **kwargs):
        requests.append((self.model, prompt))
        if available == "request-fallback":
            if self.model == "primary" and prompt != "preflight":
                raise RuntimeError("primary quota exhausted")
        elif self.model != available:
            raise RuntimeError("offline")
        message = SimpleNamespace(content="Score: 0.9\\nExplanation: Match")
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    monkeypatch.setattr(ConfiguredEndpoint, "decisions", decide)
    monkeypatch.setattr(scrape_rescrape, "load_movie_genres", lambda _: [])
    monkeypatch.setattr(scrape_rescrape, "clear_marker", lambda _: None)

    def compare(stage):
        content, finish, _, _, model = llm.run_llm("primary", "Compare", stage)
        assert finish == "stop" and "0.9" in content
        assert model == ("secondary" if available == "request-fallback" else available)

    def scrape(*args, **kwargs):
        compare("scrape")
        nfo.write_bytes(original)
        return scrape_rescrape.FileStatus.CREATED

    def rate(path, out, log, cfg):
        assert cfg.nfostatus_reset
        compare("add_rating")

    monkeypatch.setattr(scrape_rescrape, "create_missing_nfo_from_mkv", scrape)
    monkeypatch.setattr(scrape_rescrape, "addrating2xmlfile", rate)
    result = getattr(scrape_rescrape, operation)(video)
    assert result["ok"] is (available is not None)
    assert nfo.read_bytes() == original
    expected = [("primary", "preflight")]
    if available in ("secondary", None):
        expected.append(("secondary", "preflight"))
    if available:
        stages = ["scrape", "add_rating"] if operation == "rescrape_recording" else ["add_rating"]
        for stage in stages:
            if available == "request-fallback":
                expected.extend([("primary", stage), ("secondary", stage)])
            else:
                expected.append((available, stage))
    assert requests == expected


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
        "_decision_preflight",
        lambda: calls.append(("preflight",)),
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
    monkeypatch.setattr(scrape_rescrape, "_decision_preflight", lambda: None)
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
        "_decision_preflight",
        lambda: calls.append(("preflight",)),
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
        ("preflight",),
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
    monkeypatch.setattr(scrape_rescrape, "_decision_preflight", lambda: None)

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
