"""The persistent sidecar cache: contents survive, mtime invalidates."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from avior_mediamanagement.library import (
    configure_sidecar_cache,
    read_text_file,
    warm_sidecar_cache,
)
from avior_mediamanagement.sidecar_cache import SidecarCache, sidecar_cache_enabled


@pytest.fixture()
def cache(tmp_path: Path):
    store = SidecarCache(tmp_path / "meta.sqlite")
    configure_sidecar_cache(store)
    yield store
    configure_sidecar_cache(None)


def _bump(path: Path) -> None:
    stamp = path.stat().st_mtime + 2
    os.utime(path, (stamp, stamp))


def test_get_or_read_caches_until_the_mtime_changes(tmp_path: Path, cache) -> None:
    target = tmp_path / "Film.txt"
    target.write_text("Version eins", encoding="utf-8")
    stamp = target.stat().st_mtime

    assert cache.get_or_read(target) == b"Version eins"

    target.write_text("Version zwei", encoding="utf-8")
    os.utime(target, (stamp, stamp))
    assert cache.get_or_read(target) == b"Version eins"  # same mtime: cached

    _bump(target)
    assert cache.get_or_read(target) == b"Version zwei"


def test_a_missing_file_has_no_cache_entry(tmp_path: Path, cache) -> None:
    assert cache.get_or_read(tmp_path / "Gibt es nicht.txt") is None


def test_read_text_file_is_served_from_the_cache(tmp_path: Path, cache) -> None:
    target = tmp_path / "Film.log"
    target.write_text("arte HD 30.01.2010\n", encoding="utf-8")
    stamp = target.stat().st_mtime
    assert read_text_file(target).startswith("arte HD")

    target.write_text("geaendert\n", encoding="utf-8")
    os.utime(target, (stamp, stamp))
    assert read_text_file(target).startswith("arte HD")

    _bump(target)
    assert read_text_file(target).startswith("geaendert")


def test_warm_sidecar_cache_stores_the_siblings(tmp_path: Path, cache) -> None:
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"")
    (tmp_path / "Film.txt").write_text("Titel", encoding="utf-8")
    (tmp_path / "Film.nfo").write_text("<movie/>", encoding="utf-8")
    (tmp_path / "Film.plot.txt").write_text("Handlung", encoding="utf-8")
    (tmp_path / "Film.mkv.log").write_text("Altes Log", encoding="utf-8")

    warm_sidecar_cache(video)

    assert cache.get_or_read(tmp_path / "Film.txt") == b"Titel"
    assert cache.get_or_read(tmp_path / "Film.nfo") == b"<movie/>"
    assert cache.get_or_read(tmp_path / "Film.plot.txt") == b"Handlung"
    assert cache.get_or_read(tmp_path / "Film.mkv.log") == b"Altes Log"
    assert cache.get_or_read(tmp_path / "Film.log") is None

def test_the_warm_marker_survives_a_new_cache_instance(tmp_path: Path) -> None:
    db = tmp_path / "meta.sqlite"
    first = SidecarCache(db)
    assert not first.warmed()

    first.mark_warmed()

    assert SidecarCache(db).warmed()

def test_the_shared_extractor_reads_through_the_cache(tmp_path: Path, cache) -> None:
    from movie_metadata.metadata import extract_txt_metadata

    base = tmp_path / "Film"
    base.with_suffix(".txt").write_text("[0]\nTitle=Alter Titel\n", encoding="utf-8")
    stamp = base.with_suffix(".txt").stat().st_mtime
    assert cache.get_or_read(base.with_suffix(".txt")) is not None

    base.with_suffix(".txt").write_text("[0]\nTitle=Neuer Titel\n", encoding="utf-8")
    os.utime(base.with_suffix(".txt"), (stamp, stamp))
    assert extract_txt_metadata(str(base))["title"] == "Alter Titel"

    _bump(base.with_suffix(".txt"))
    assert extract_txt_metadata(str(base))["title"] == "Neuer Titel"

def test_nfo_ratings_are_parsed_from_the_cache(tmp_path: Path, cache) -> None:
    from avior_mediamanagement.library import _nfo_ratings, nfo_ratings

    video = tmp_path / "Film.mkv"
    video.write_bytes(b"")
    nfo = video.with_suffix(".nfo")
    nfo.write_text(
        '<movie><ratings><rating name="imdb"><value>7.5</value><votes>42</votes>'
        "</rating></ratings></movie>",
        encoding="utf-8",
    )
    stamp = nfo.stat().st_mtime
    assert nfo_ratings(video)["imdb_rating"] == 7.5

    nfo.write_text(
        '<movie><ratings><rating name="imdb"><value>5.0</value><votes>9</votes>'
        "</rating></ratings></movie>",
        encoding="utf-8",
    )
    os.utime(nfo, (stamp, stamp))
    _nfo_ratings.cache_clear()
    assert nfo_ratings(video)["imdb_rating"] == 7.5

    _bump(nfo)
    assert nfo_ratings(video)["imdb_rating"] == 5.0


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, True),
        ("true", True),
        ("1", True),
        ("yes", True),
        ("garbage", True),
        ("0", False),
        ("false", False),
        ("no", False),
        ("off", False),
        ("", False),
    ],
)
def test_sidecar_cache_enabled_flag(value, expected) -> None:
    env = {} if value is None else {"SIDECAR_CACHE_ENABLED": value}
    assert sidecar_cache_enabled(env) is expected
