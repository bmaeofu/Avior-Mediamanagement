"""The grounded genre fill: film DB, TMDB series, siblings, EPG buckets."""

from pathlib import Path
from types import SimpleNamespace

from avior_mediamanagement.content_genres import stored_from_values
from avior_mediamanagement.library import MovieFile
from avior_mediamanagement.library_genres import grounded_genres

PATTERNS = [
    SimpleNamespace(
        name="sxxexx",
        pattern=r"(?:^|[\s(\-])[Ss]\d{1,2}[\s_/]?[Ee]\d{1,2}(?:[\s)\-_]|$)",
    )
]


def movie(path: str) -> MovieFile:
    return MovieFile(
        path=Path(path),
        canonical_key="".join(c for c in path.casefold() if c.isalnum()),
        aliases=(),
        year=2024,
        log_status="current",
        metadata=None,
        duration_seconds=5400.0,
        width=1280,
        height=720,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line="",
    )


def test_film_genres_win_and_siblings_inherit_only_empty_rows() -> None:
    first = movie("/media/tv/KrimiHD/Tatort (S01_E01) - Mussolini.mkv")
    second = movie("/media/tv/KrimiHD/Tatort (S01_E02) - Blindgang.mkv")
    works_genres = {first.path.as_posix(): '["Crime","Drama"]'}
    metadata_rows = {
        first.path.as_posix(): {"genre": "krimi"},
        second.path.as_posix(): {"genre": "krimi"},
    }
    verdicts = grounded_genres(
        [first, second],
        metadata_rows,
        works_genres,
        {},
        episode_patterns=PATTERNS,
    )
    assert verdicts[first.path.as_posix()] == (["Krimi", "Drama"], "filmdb")
    assert verdicts[second.path.as_posix()] == (["Krimi", "Drama"], "sibling")


def test_high_score_nfo_genres_are_grounded(monkeypatch) -> None:
    import avior_mediamanagement.library_genres as library_genres

    film = movie("/media/tv/FilmeHD/Ein Film.mkv")
    monkeypatch.setattr(library_genres, "nfo_genres", lambda _path: ("Crime", "Drama"))
    verdicts = grounded_genres(
        [film],
        {film.path.as_posix(): {"genre": "krimi", "nfo_score": 12.5}},
        {},
        {},
    )
    assert verdicts[film.path.as_posix()] == (["Krimi", "Drama"], "nfo")


def test_low_score_nfo_genres_are_ignored(monkeypatch) -> None:
    import avior_mediamanagement.library_genres as library_genres

    film = movie("/media/tv/FilmeHD/Ein Film.mkv")
    monkeypatch.setattr(library_genres, "nfo_genres", lambda _path: ("Crime",))
    verdicts = grounded_genres(
        [film],
        {film.path.as_posix(): {"genre": "krimi", "nfo_score": 11.9}},
        {},
        {},
    )
    assert verdicts[film.path.as_posix()] == (["Krimi"], "epg")


def test_sibling_nfo_genres_fill_series_without_llm(monkeypatch) -> None:
    import avior_mediamanagement.library_genres as library_genres

    first = movie("/media/tv/SerienHD/Serie (S01_E01).mkv")
    second = movie("/media/tv/SerienHD/Serie (S01_E02).mkv")
    monkeypatch.setattr(
        library_genres,
        "nfo_genres",
        lambda path: ("Drama", "Thriller") if path == first.path else (),
    )
    verdicts = grounded_genres(
        [first, second],
        {
            first.path.as_posix(): {"genre": "serie", "nfo_score": 13.0},
            second.path.as_posix(): {"genre": "serie"},
        },
        {},
        {},
        episode_patterns=PATTERNS,
    )
    assert verdicts[first.path.as_posix()] == (["Drama", "Thriller"], "nfo")
    assert verdicts[second.path.as_posix()] == (["Drama", "Thriller"], "sibling")


def test_tmdb_series_genres_fill_series_without_film_rows() -> None:
    first = movie("/media/tv/SerienHD/SOKO Leipzig (S01_E01).mkv")
    second = movie("/media/tv/SerienHD/SOKO Leipzig (S01_E02).mkv")
    verdicts = grounded_genres(
        [first, second],
        {m.path.as_posix(): {"genre": "serie"} for m in (first, second)},
        {},
        {"sokoleipzig": ["Krimi", "Drama"]},
        episode_patterns=PATTERNS,
    )
    assert verdicts[first.path.as_posix()] == (["Krimi", "Drama"], "tmdb")
    assert verdicts[second.path.as_posix()] == (["Krimi", "Drama"], "tmdb")


def test_epg_bucket_maps_only_clear_genres() -> None:
    doc = movie("/media/tv/DokHD/Wasser.mkv")
    verdicts = grounded_genres(
        [doc], {doc.path.as_posix(): {"genre": "doku"}}, {}, {}
    )
    assert verdicts[doc.path.as_posix()] == (["Dokumentarfilm"], "epg")

    film = movie("/media/tv/FilmeHD/Ein Film.mkv")
    verdicts = grounded_genres(
        [film], {film.path.as_posix(): {"genre": "spielfilm"}}, {}, {}
    )
    assert verdicts == {}


def test_content_genre_options_come_from_the_whole_index(tmp_path: Path) -> None:
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    index = LibraryMetadataIndex(tmp_path / "meta.sqlite")
    index.upsert_batch(
        [
            {
                "path": "/media/tv/A.mkv",
                "video_mtime": 1.0,
                "content_genres": '["Drama","Krimi"]',
            },
            {
                "path": "/media/tv/B.mkv",
                "video_mtime": 1.0,
                "content_genres": '["Drama"]',
            },
        ]
    )
    assert index.content_genres() == ["Drama", "Krimi"]


def test_llm_genre_cache_batches_by_model_and_version(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    index = LibraryMetadataIndex(tmp_path / "meta.sqlite")
    keys = [f"series-{i}" for i in range(1100)]
    statements = []
    connect = sqlite3.connect

    def traced_connect(path):
        connection = connect(path)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced_connect)
    index.set_llm_genres_batch([
        *((key, "model-a", ["Krimi"], 1) for key in keys),
        (keys[0], "model-b", ["Drama"], 1),
        (keys[0], "model-a", [], 2),
    ])
    assert statements.count("COMMIT") == 1
    assert index.llm_genres_many(keys, "model-a", 1) == {key: ["Krimi"] for key in keys}
    assert sum(sql.startswith("SELECT") for sql in statements) <= 3
    assert index.llm_genres_many(keys[:2], "model-b", 1) == {keys[0]: ["Drama"]}
    assert index.llm_genres_many(keys[:2], "model-a", 2) == {keys[0]: []}
    assert index.llm_genres_many(keys[:2], "model-b", 2) == {}


def test_stored_genres_survive_the_metadata_round_trip(tmp_path: Path) -> None:
    from avior_mediamanagement.library_metadata import LibraryMetadataIndex

    index = LibraryMetadataIndex(tmp_path / "meta.sqlite")
    index.upsert_batch(
        [
            {
                "path": "/media/tv/Film.mkv",
                "video_mtime": 1.0,
                "content_genres": stored_from_values(["Drama"]),
                "genre_source": "filmdb",
                "genre_checked": 1,
            }
        ]
    )
    row = index.get("/media/tv/Film.mkv", 1.0)
    assert row is not None
    assert row["content_genres"] == '["Drama"]'
    assert row["genre_source"] == "filmdb"
    assert row["genre_checked"] == 1
