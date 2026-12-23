from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from avior_mediamanagement import scrape_rescrape


def test_rescrape_builds_fresh_nfo_and_returns_before_after(tmp_path: Path, monkeypatch) -> None:
    recording = tmp_path / "Neuer Film 2020.mkv"
    recording.write_bytes(b"video")
    nfo = recording.with_suffix(".nfo")
    nfo.write_text(
        "<movie><title>Alter Film</title><year>1900</year>"
        "<uniqueid type=\"tmdb\">999</uniqueid>"
        "<nfostatus>Check nfo file (year_difference=10)</nfostatus></movie>",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "extract_txt_metadata",
        lambda _base: {
            "title": "Neuer Film",
            "year": 2020,
            "description": "Beschreibung aus dem EPG.",
            "info_line": "Spielfilm Deutschland 2020",
        },
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "find_matching_candidate_single_query",
        lambda *args, **kwargs: ({"id": 42, "title": "Neuer Film"}, 15.0),
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "fetch_tmdb_movie_bundle",
        lambda _id: {
            "detail": {
                "title": "Neuer Film",
                "original_title": "New Film",
                "year": "2020",
                "release_date": "2020-01-02",
                "runtime": 90,
                "overview": "Neuer Plot",
            },
            "imdb_id": "tt123",
            "tmdb_rating": 7.5,
            "tmdb_votes": 100,
        },
    )
    monkeypatch.setattr(
        scrape_rescrape,
        "fetch_omdb_imdb_data_with_fallback",
        lambda *args, **kwargs: {},
    )

    def fake_persist(tree, nfo_path, base_path, root, outfile, log_file, cfg):
        ET.ElementTree(root).write(nfo_path, encoding="utf-8", xml_declaration=True)
        return True

    monkeypatch.setattr(scrape_rescrape, "persist_nfo_and_refresh", fake_persist)

    result = scrape_rescrape.rescrape_recording(recording)

    assert result["ok"] is True
    assert result["before"]["tmdb_id"] == "999"
    assert result["before"]["title"] == "Alter Film"
    assert result["after"]["tmdb_id"] == "42"
    assert result["after"]["title"] == "Neuer Film"
    root = ET.parse(nfo).getroot()
    assert root.findtext("title") == "Neuer Film"
    assert root.findtext("year") == "2020"
    assert root.findtext("nfostatus") == "created"
    assert root.findtext("nfostatus") != "Check nfo file (year_difference=10)"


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
