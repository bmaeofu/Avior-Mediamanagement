from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from avior_mediamanagement import series_catalog
from avior_mediamanagement.series_catalog import (
    GUIDE_REFRESH_SECONDS,
    EpisodeGuide,
    SeriesEpisodeCatalog,
    SeriesRatingCatalog,
    fetch_imdb,
    fetch_imdb_rating,
    fetch_rating_by_imdb_id,
    rating_title_suggestions,
    find_series_url,
    parse_guide,
    parse_imdb_rating,
    parse_serienjunkies,
    slugify,
)

SAMPLE_GUIDE = """
<a href="/die-heiland/folgen/1x01-in-dubio-pro-reo-1218497" title="1.01 In dubio pro reo"><span itemprop="name">In dubio pro reo</span></a>
<a href="/die-heiland/folgen/1x06-gefahr-im-verzug-1218497" title="1.06 Gefahr im Verzug"><span itemprop="name">Gefahr im Verzug</span></a>
<a href="/die-heiland/folgen/2x01-unter-der-haut-1218498" title="2.01 Unter der Haut"><span itemprop="name">Unter der Haut</span></a>
<a href="/die-heiland/folgen/2x04-tot-oder-lebendig-1218499" title="2.04 Tot oder lebendig"><span itemprop="name">Tot oder lebendig</span></a>
"""


def test_slugify_handles_umlauts_and_dashes() -> None:
    assert slugify("Die Heiland - Wir sind Anwalt") == "die-heiland-wir-sind-anwalt"
    assert slugify("Köln & Leipzig") == "koeln-leipzig"


def test_parse_guide_assigns_running_numbers_and_titles() -> None:
    assert parse_guide(SAMPLE_GUIDE) == [
        {"running": 1, "season": 1, "episode": 1, "title": "In dubio pro reo"},
        {"running": 2, "season": 1, "episode": 6, "title": "Gefahr im Verzug"},
        {"running": 3, "season": 2, "episode": 1, "title": "Unter der Haut"},
        {"running": 4, "season": 2, "episode": 4, "title": "Tot oder lebendig"},
    ]


def test_guide_uses_original_premiere_and_keeps_regular_seasonless_numbers():
    entries = parse_guide("""
    <a href="/tatort/folgen/1-taxi-95653"><span itemprop="name">Taxi nach Leipzig</span>
      <div role="cell"></div></a>
    <a href="/tatort/folgen/1352-helden-1923615" title="57.30 Dann sind wir Helden">
      <div role="cell" itemprop="episodeNumber" content="30"></div>
      <div role="cell"><span itemprop="name">Dann sind wir Helden</span></div>
      <div role="cell" title="ARD Mediathek">27.12.2026</div></a>
    <a href="/tatort/folgen/1359-engelsgesichter-1935500">
      <span itemprop="name">Engelsgesichter</span><div role="cell">05.02.2027</div></a>
    <a href="/tatort/folgen/1360-tba-999"><span itemprop="name">TBA</span>
      <div role="cell">31.02.2027</div></a>
    <a href="/tatort/folgen/1-fahrerflucht-95640"><span itemprop="name">Fahrerflucht</span>
      <div role="cell">19.05.1985</div></a>
    """)
    assert [(e["running"], e["title"], e.get("first_aired")) for e in entries] == [
        (1, "Taxi nach Leipzig", None),
        (1352, "Dann sind wir Helden", "2026-12-27"),
        (1359, "Engelsgesichter", "2027-02-05"),
        (1360, "TBA", None),
    ]
    assert EpisodeGuide.from_entries(entries).lookup(number=1352) == (0, 1352)


def test_numbered_special_does_not_replace_first_regular_episode():
    entries = parse_guide("""
    <a href="/series/folgen/1x01-pilot-1" title="1.01 Pilot"></a>
    <a href="/series/folgen/1-special-2" title="1 Special"></a>
    """)
    assert EpisodeGuide.from_entries(entries).lookup(number=1) == (1, 1)


def test_guide_uses_original_date_instead_of_german_premiere():
    entries = parse_guide("""
    <a href="/suits/folgen/1x01-doppeltes-spiel-1-260039">
      <div role="cell"><span itemprop="name">Doppeltes Spiel (1)</span></div>
      <div role="cell" title="Fox Channel">07.01.2013<span class="episodenliste-schmal"> 23.06.2011</span></div>
      <div role="cell" lang="en" class="episodenliste-2019-episodentitel">Pilot (1)</div>
      <div role="cell" title="USA Network">23.06.2011</div></a>
    """)
    assert entries[0]["first_aired"] == "2011-06-23"


SAMPLE_SERIENJUNKIES = """
<div class="sjf-show-seasons-episode">
  <div class="sjf-show-seasons-code">1x01</div>
  <div class="sjf-show-seasons-date"> 23. Juni 2011 </div>
  <div class="sjf-show-seasons-title-en"><a href="/suits/1x01-pilot.html">Pilot</a></div>
  <div class="sjf-show-seasons-title-de"><a href="/suits/1x01-pilot.html">Doppeltes Spiel</a></div>
</div>
<div class="sjf-show-seasons-episode">
  <div class="sjf-show-seasons-code">1x02</div>
  <div class="sjf-show-seasons-title-en"><a href="/suits/1x02-errors.html">Errors and Omissions</a></div>
  <div class="sjf-show-seasons-title-de"><a href="/suits/1x02-errors.html">Patente und andere Unwägbarkeiten</a></div>
</div>
"""


def test_parse_serienjunkies_reads_german_titles() -> None:
    assert parse_serienjunkies(SAMPLE_SERIENJUNKIES) == [
        {"running": 1, "season": 1, "episode": 1, "title": "Doppeltes Spiel", "first_aired": "2011-06-23"},
        {
            "running": 2,
            "season": 1,
            "episode": 2,
            "title": "Patente und andere Unwägbarkeiten",
        },
    ]
    guide = EpisodeGuide.from_entries(
        [
            {"running": 1, "season": 1, "episode": 1, "title": "Doppeltes Spiel (1)"},
        ]
    )
    assert guide.lookup(title="Doppeltes Spiel Teil 1 & 2") == (1, 1)


def test_parse_guide_reads_seasonless_episode_links() -> None:
    html = (
        '<a href="/bloch/folgen/01-schwarzer-staub-79151" '
        'title="0.01 Schwarzer Staub">'
        '<span itemprop="name">Schwarzer Staub</span></a>'
    )
    assert parse_guide(html) == [
        {
            "running": 1,
            "season": 0,
            "episode": 1,
            "title": "Schwarzer Staub",
        }
    ]
    guide = EpisodeGuide.from_entries(
        [
            {"running": 5, "season": 0, "episode": 5, "title": "Fleck auf der Haut"},
        ]
    )
    assert guide.lookup(title="Ein Fleck auf der Haut") == (0, 5)


def test_fetch_imdb_reads_season_pages(monkeypatch) -> None:
    def fake_get(url: str, _timeout: float) -> str:
        if "/find/" in url:
            return "#### [Bloch](https://www.imdb.com/title/tt0889263/?ref_=fn_t_1)"
        if "season=1" in url:
            return """
[1](https://www.imdb.com/title/tt0889263/episodes/?season=1&ref_=ttep)
[2](https://www.imdb.com/title/tt0889263/episodes/?season=2&ref_=ttep)
#### [S1.E1 ∙ Schwarzer Staub](https://www.imdb.com/title/tt0334955/?ref_=ttep_ep_1)

Wed, Sep 4, 2002

#### [S1.E2 ∙ Ein begrabener Hund](https://www.imdb.com/title/tt0337883/?ref_=ttep_ep_2)
"""
        return "#### [S2.E1 ∙ Tausendschönchen](https://www.imdb.com/title/tt0337884/?ref_=ttep_ep_3)"

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    url, guide = fetch_imdb("Bloch", 8.0)
    assert url == "https://www.imdb.com/title/tt0889263/episodes/"
    assert guide == [
        {"running": 1, "season": 1, "episode": 1, "title": "Schwarzer Staub", "first_aired": "2002-09-04"},
        {"running": 2, "season": 1, "episode": 2, "title": "Ein begrabener Hund"},
        {"running": 3, "season": 2, "episode": 1, "title": "Tausendschönchen"},
    ]


def test_fetch_tv_genres_uses_the_exact_match_search(monkeypatch) -> None:
    import json

    from avior_mediamanagement import series_catalog

    monkeypatch.setenv("TMDB_API_KEY", "key")

    def fake_get(url: str, timeout: float) -> str:
        if url.startswith("https://api.themoviedb.org/3/search/tv"):
            return json.dumps(
                {
                    "results": [
                        {
                            "id": 42,
                            "name": "SOKO Leipzig",
                            "original_name": "SOKO Leipzig",
                        }
                    ]
                }
            )
        assert url == "https://api.themoviedb.org/3/tv/42?api_key=key"
        return json.dumps({"genres": [{"name": "Krimi"}, {"name": "Drama"}]})

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    assert series_catalog.fetch_tv_genres("SOKO Leipzig", 5.0) == ["Krimi", "Drama"]
    assert series_catalog.fetch_tv_genres("Andere Serie", 5.0) is None


def test_parse_imdb_rating_reads_rating_and_votes() -> None:
    markdown = """
# Bloch (TV Series 2008–2013)
IMDb RATING
8.6/10
123K votes
"""
    assert parse_imdb_rating(markdown) == (8.6, 123000)
    assert parse_imdb_rating("IMDb RATING\n7,4/10\n12,345 votes") == (7.4, 12345)
    assert parse_imdb_rating('{"ratingValue": 9.1, "ratingCount": 5432}') == (9.1, 5432)
    assert parse_imdb_rating("no rating here") is None


def test_fetch_imdb_rating_uses_exact_title_match(monkeypatch) -> None:
    def fake_get(url: str, _timeout: float) -> str:
        if "/find/" in url:
            return "#### [Bloch](https://www.imdb.com/title/tt0889263/?ref_=fn_t_1)"
        return "IMDb RATING\n8.6/10\n123K votes"

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    assert fetch_imdb_rating("Bloch", 8.0) == {
        "imdb_id": "tt0889263",
        "rating": 8.6,
        "votes": 123000,
        "source_url": "https://www.imdb.com/title/tt0889263/",
    }
    assert fetch_imdb_rating("Unknown Series", 8.0) is None


def test_fetch_imdb_rating_falls_back_to_cinemeta_via_tvmaze(monkeypatch) -> None:
    def fake_get(url: str, _timeout: float) -> str:
        if "api.tvmaze.com/search/shows" in url and "Suits" in url:
            return __import__("json").dumps([
                {"show": {"name": "Suits", "externals": {"imdb": "tt1632701"}}}
            ])
        if "api.tvmaze.com/search/shows" in url:
            return __import__("json").dumps([
                {"show": {"name": "The Block", "externals": {"imdb": "tt0418372"}}}
            ])
        if "v3-cinemeta.strem.io/meta/series/tt1632701" in url:
            return __import__("json").dumps(
                {"meta": {"id": "tt1632701", "name": "Suits", "imdbRating": "8.4"}}
            )
        raise OSError("network blocked")

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    assert fetch_imdb_rating("Suits", 8.0) == {
        "imdb_id": "tt1632701",
        "rating": 8.4,
        "votes": None,
        "source_url": "https://www.imdb.com/title/tt1632701/",
    }
    # "Bloch" only matches TVMaze's "The Block" inexactly, so no rating.
    assert fetch_imdb_rating("Bloch", 8.0) is None


def test_imdb_human_check_short_circuits_later_calls(monkeypatch) -> None:
    import json as _json

    import avior_mediamanagement.series_catalog as catalog_module

    find_calls: list[str] = []

    def fake_get(url: str, _timeout: float) -> str:
        if "imdb.com/find" in url:
            find_calls.append(url)
            return "# Confirm you are human"
        if "api.tvmaze.com/search/shows" in url:
            return _json.dumps([
                {"show": {"name": "Suits", "externals": {"imdb": "tt1632701"}}}
            ])
        if "v3-cinemeta.strem.io/meta/series/tt1632701" in url:
            return _json.dumps({"meta": {"imdbRating": "8.4"}})
        raise OSError("unexpected url")

    monkeypatch.setattr(catalog_module, "_IMDB_BLOCKED", False)
    monkeypatch.setattr(catalog_module, "_get", fake_get)
    first = fetch_imdb_rating("Suits", 8.0)
    second = fetch_imdb_rating("Suits", 8.0)
    assert first is not None and first["rating"] == 8.4
    assert second == first
    assert len(find_calls) == 1


def test_fetch_imdb_rating_uses_omdb_search_then_verified_id(monkeypatch) -> None:
    import json as _json

    monkeypatch.setenv("OMDB_API_KEY", "test-omdb-key")
    calls: list[str] = []

    def fake_get(url: str, _timeout: float) -> str:
        if "omdbapi.com" not in url:
            raise OSError("offline")
        calls.append(url)
        if "s=Suits" in url:
            return json.dumps({"Search": [{"Title": "Suits", "imdbID": "tt1632701"}]})
        assert "i=tt1632701" in url
        return _json.dumps({
            "Response": "True", "Title": "Suits", "imdbID": "tt1632701",
            "imdbRating": "8.4", "imdbVotes": "123,456",
        })

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    assert fetch_imdb_rating("Suits", 8.0) == {
        "imdb_id": "tt1632701",
        "rating": 8.4,
        "votes": 123456,
        "source_url": "https://www.imdb.com/title/tt1632701/",
    }
    assert len(calls) == 2


def test_fetch_imdb_rating_tmdb_resolves_then_omdb_by_id(monkeypatch) -> None:
    import json as _json

    monkeypatch.setenv("OMDB_API_KEY", "test-omdb-key")
    monkeypatch.setenv("TMDB_API_KEY", "test-tmdb-key")

    def fake_get(url: str, _timeout: float) -> str:
        if "omdbapi.com" in url and "t=Der" in url:
            return _json.dumps({"Response": "False", "Error": "Movie not found!"})
        if "omdbapi.com" in url and "s=Der" in url:
            return _json.dumps({"Response": "False", "Error": "Movie not found!"})
        if "api.themoviedb.org/3/search/tv" in url:
            return _json.dumps({"results": [
                {"id": 123, "name": "Pagan Peak", "original_name": "Der Pass"}
            ]})
        if "api.themoviedb.org/3/tv/123/external_ids" in url:
            return _json.dumps({"imdb_id": "tt6905756"})
        if "omdbapi.com" in url and "i=tt6905756" in url:
            return _json.dumps({
                "Response": "True", "imdbID": "tt6905756",
                "imdbRating": "8.0", "imdbVotes": "N/A",
            })
        raise OSError("unexpected url")

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    assert fetch_imdb_rating("Der Pass", 8.0) == {
        "imdb_id": "tt6905756",
        "rating": 8.0,
        "votes": None,
        "source_url": "https://www.imdb.com/title/tt6905756/",
    }


def test_rating_title_suggestions_from_imdb_tvmaze_and_llm(monkeypatch) -> None:
    def fake_get(url: str, _timeout: float) -> str:
        if "api.tvmaze.com/search/shows" in url:
            return __import__("json").dumps([
                {"show": {"name": "The Block", "externals": {"imdb": "tt0418372"}}},
                {"show": {"name": "Bloch", "externals": {"imdb": "tt0889263"}}},
            ])
        if "v3-cinemeta.strem.io/meta/series/tt0889263" in url:
            return __import__("json").dumps(
                {"meta": {"id": "tt0889263", "name": "Bloch", "imdbRating": "8.6"}}
            )
        if "/find/" in url:
            return ""
        raise OSError("blocked")

    monkeypatch.setattr("avior_mediamanagement.series_catalog._get", fake_get)
    suggestions = rating_title_suggestions("Bloch", 8.0, ["Bloch (2008)"])
    by_source = {item["source"]: item for item in suggestions}
    assert by_source["tvmaze"]["imdb_id"] == "tt0889263"
    assert by_source["tvmaze"]["imdb_rating"] == 8.6
    assert by_source["tvmaze"]["label"] == "Bloch"
    assert all(item["label"] != "The Block" for item in suggestions)
    assert by_source["llm"]["query"] == "Bloch (2008)"
    assert by_source["llm"]["imdb_id"] is None


@pytest.mark.parametrize(("omdb_votes", "expected"), [("12,345", 12345), ("N/A", 987)])
def test_vote_prefill_uses_cached_id_and_preserves_rating(
    tmp_path: Path, monkeypatch, omdb_votes, expected
) -> None:
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    before = catalog.put(
        "show", "Show", imdb_id="tt1234567", rating=7.1, votes=None, source_url="original"
    )
    for key, imdb_id, votes in [
        ("known", "tt7654321", 0), ("unknown", None, None), ("bad", "not-an-id", None)
    ]:
        catalog.put(key, key, imdb_id=imdb_id, rating=8.0, votes=votes, source_url=None)
    calls = []

    def get(url, timeout):
        calls.append(url)
        assert "i=tt1234567" in url
        return json.dumps({
            "Response": "True", "imdbID": "tt1234567",
            "imdbRating": "9.0", "imdbVotes": omdb_votes,
        })

    def imdb(url, timeout):
        calls.append(url)
        assert url.endswith("/title/tt1234567/")
        return "IMDb RATING\n8.0/10\n987 votes"

    monkeypatch.setenv("OMDB_API_KEY", "test")
    monkeypatch.setattr(series_catalog, "_get", get)
    monkeypatch.setattr(series_catalog, "_get_imdb", imdb)
    assert catalog.missing_vote_candidates() == [("show", "Show", "tt1234567")]
    assert catalog.fill_missing_votes("show", "tt1234567")
    assert len(calls) == (2 if omdb_votes == "N/A" else 1)
    assert catalog.get("show") == {**before, "imdb_votes": expected}
    assert catalog.missing_vote_candidates() == []


@pytest.mark.parametrize(("new_id", "new_votes"), [("tt2222222", None), ("tt1111111", 0)])
def test_vote_prefill_does_not_overwrite_concurrent_changes(
    tmp_path: Path, monkeypatch, new_id, new_votes
) -> None:
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    catalog.put("s", "S", imdb_id="tt1111111", rating=7.0, votes=None, source_url=None)

    def lookup(series_id, timeout):
        catalog.put("s", "S", imdb_id=new_id, rating=8.0, votes=new_votes, source_url=None)
        return {"votes": 321}

    monkeypatch.setattr(series_catalog, "_omdb_rating_by_id", lookup)
    assert not catalog.fill_missing_votes("s", "tt1111111")
    assert catalog.get("s")["imdb_votes"] == new_votes
    assert catalog.get("s")["imdb_id"] == new_id


def test_series_rating_catalog_manual_query_and_imdb_id(
    tmp_path: Path, monkeypatch
) -> None:
    seen: list[tuple[str, str]] = []

    def fake_by_name(name: str, _timeout: float):
        seen.append(("name", name))
        return {
            "imdb_id": "tt6905756",
            "rating": 8.0,
            "votes": None,
            "source_url": "https://www.imdb.com/title/tt6905756/",
        }

    def fake_by_id(series_id: str, _timeout: float):
        seen.append(("id", series_id))
        return {
            "imdb_id": series_id,
            "rating": 8.4,
            "votes": None,
            "source_url": f"https://www.imdb.com/title/{series_id}/",
        }

    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.fetch_imdb_rating", fake_by_name
    )
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.fetch_rating_by_imdb_id", fake_by_id
    )
    catalog = SeriesRatingCatalog(tmp_path / "library-metadata.sqlite")
    by_query = catalog.fetch_and_store(
        "der-pass", "Der Pass", query_name="Pagan Peak"
    )
    by_imdb_id = catalog.fetch_and_store(
        "suits", "Suits", imdb_id="tt1632701"
    )
    assert by_query is not None and by_query["imdb_rating"] == 8.0
    assert by_imdb_id is not None and by_imdb_id["imdb_rating"] == 8.4
    assert seen == [("name", "Pagan Peak"), ("id", "tt1632701")]
    assert fetch_rating_by_imdb_id is not None


@pytest.mark.parametrize("provider", ["imdb", "omdb", "tmdb", "tvmaze", "conflict"])
def test_rating_homonyms_remain_manual(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("OMDB_API_KEY", "key")
    monkeypatch.setenv("TMDB_API_KEY", "key")
    ids = ["tt1111111", "tt2222222"]

    def fake_get(url, timeout):
        if "/find/" in url and provider in {"imdb", "conflict"}:
            return "\n".join(
                f"[Bridge](https://www.imdb.com/title/{i}/)"
                for i in (ids if provider == "imdb" else ids[:1])
            )
        if "omdbapi.com/?s=" in url and provider == "omdb":
            return json.dumps({"Search": [{"Title": "Bridge", "imdbID": i} for i in ids]})
        if "/search/tv?" in url and provider == "tmdb":
            return json.dumps({"results": [
                {"id": n, "name": label, "original_name": "Bridge"}
                for n, label in enumerate(["Brücke", "Pont"], 1)
            ]})
        if "/external_ids" in url:
            return json.dumps({"imdb_id": ids[0 if "/tv/1/" in url else 1]})
        if "/search/shows?" in url and provider in {"tvmaze", "conflict"}:
            return json.dumps([
                {"show": {"name": "Bridge", "externals": {"imdb": i}}}
                for i in (ids if provider == "tvmaze" else ids[1:])
            ])
        if any(i in url for i in ids):
            pytest.fail(f"rated an ambiguous candidate via {url}")
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    with series_catalog.rating_lookup_run():
        assert catalog.fetch_and_store("bridge", "Bridge") is None
        assert catalog.fetch_and_store_with_candidates("bridge", "Bridge") is None
        assert catalog.fetch_and_store_with_titles("bridge", "Bridge", ["Brücke"]) is None
    assert catalog.all() == {}


def test_rating_year_survives_candidate_lookup_and_manual_id(tmp_path, monkeypatch):
    monkeypatch.delenv("OMDB_API_KEY", raising=False)
    monkeypatch.delenv("TMDB_API_KEY", raising=False)

    def fake_get(url, timeout):
        if "/search/shows?q=Bridge" in url:
            return json.dumps([
                {"show": {"name": "Bridge", "premiered": f"{year}-01-01",
                          "externals": {"imdb": i}}}
                for year, i in [(1999, "tt1111111"), (2018, "tt2222222")]
            ])
        if "cinemeta" in url:
            return json.dumps({"meta": {"imdbRating": "8.0"}})
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    assert catalog.fetch_and_store_with_candidates("other", "Bridge (2010)") is None
    assert catalog.fetch_and_store("new", "Bridge (2018)")["imdb_id"] == "tt2222222"
    assert catalog.fetch_and_store("old", "Bridge", imdb_id="tt1111111")["imdb_id"] == "tt1111111"


def test_rating_variants_need_original_title_and_unique_id(tmp_path, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "key")
    monkeypatch.delenv("OMDB_API_KEY", raising=False)
    rated = []

    def fake_get(url, timeout):
        if "/search/tv?" in url and "query=Pagan" in url:
            return json.dumps({"results": [
                {"id": 123, "name": "Pagan Peak", "original_name": "Der Pass"}
            ]})
        if "/tv/123/external_ids" in url:
            return json.dumps({"imdb_id": "tt6905756"})
        if "/search/shows?" in url:
            return json.dumps([{"show": {"name": "Pass", "externals": {"imdb": "tt1111111"}}}])
        if "cinemeta" in url:
            rated.append(url)
            return json.dumps({"meta": {"imdbRating": "8.0"}})
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    assert catalog.fetch_and_store_with_candidates("spin", "Pass: Berlin") is None
    assert catalog.fetch_and_store_with_titles("spin", "Pass: Berlin", ["Pass", "Pagan Peak"]) is None
    assert rated == []
    result = catalog.fetch_and_store_with_titles("der-pass", "Der Pass", ["Pass", "Pagan Peak"])
    assert result["imdb_id"] == "tt6905756"
    assert len(rated) == 1


def test_rating_multiple_verified_llm_titles_stay_manual(tmp_path, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "key")
    monkeypatch.delenv("OMDB_API_KEY", raising=False)

    def fake_get(url, timeout):
        for number, name in enumerate(("Bridge", "Pont"), 1):
            if f"query={name}&" in url:
                return json.dumps({"results": [
                    {"id": number, "name": name, "original_name": "Die Brücke"}
                ]})
            if f"/tv/{number}/external_ids" in url:
                return json.dumps({"imdb_id": f"tt000000{number}"})
        if "cinemeta" in url or "/title/tt" in url:
            pytest.fail("ambiguous aliases must not trigger a rating preview")
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    with series_catalog.rating_lookup_run():
        for titles in (["Bridge", "Pont"], ["Pont", "Bridge"]):
            assert catalog.fetch_and_store_with_titles("bridge", "Die Brücke", titles) is None
    assert catalog.all() == {}


def test_rating_rejects_mismatched_provider_payload(monkeypatch):
    monkeypatch.setenv("OMDB_API_KEY", "key")

    def fake_get(url, timeout):
        if "omdbapi.com" in url:
            return json.dumps({"Response": "True", "Type": "series",
                               "imdbID": "tt2222222", "imdbRating": "8.0"})
        if "cinemeta" in url:
            return json.dumps({"meta": {"id": "tt2222222", "imdbRating": "8.0"}})
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    assert fetch_rating_by_imdb_id("tt1111111", 8.0) is None


def test_rating_episode_titles_distinguish_homonyms(tmp_path, monkeypatch):
    monkeypatch.delenv("OMDB_API_KEY", raising=False)
    monkeypatch.delenv("TMDB_API_KEY", raising=False)

    def fake_get(url, timeout):
        if "/search/shows?" in url:
            return json.dumps([
                {"show": {"id": n, "name": "Bridge", "externals": {"imdb": i}}}
                for n, i in enumerate(["tt1111111", "tt2222222"], 1)
            ])
        if "/shows/1/episodes" in url:
            return json.dumps([{"name": "The Road"}, {"name": "The Sea"}])
        if "/shows/2/episodes" in url:
            return json.dumps([{"name": "Riverside"}, {"name": "A Red House"}])
        if "cinemeta" in url:
            return json.dumps({"meta": {"imdbRating": "8.0"}})
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    catalog = SeriesRatingCatalog(tmp_path / "ratings.sqlite")
    with series_catalog.rating_lookup_run(episode_titles={
        "one": ["Riverside"], "two": ["Riverside", "A Red House"],
    }):
        assert catalog.fetch_and_store("one", "Bridge") is None
        result = catalog.fetch_and_store("two", "Bridge")
        assert result["imdb_id"] == "tt2222222"


def test_rating_lookup_run_deduplicates_hits_misses_and_failures(monkeypatch):
    monkeypatch.delenv("OMDB_API_KEY", raising=False)
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        if "/search/shows?" in url:
            return json.dumps([{"show": {"name": "Bridge", "externals": {"imdb": "tt1111111"}}}])
        if "cinemeta" in url:
            return json.dumps({"meta": {"imdbRating": "8.0"}})
        raise OSError("offline")

    monkeypatch.setattr(series_catalog, "_get", fake_get)
    monkeypatch.setattr(series_catalog, "_IMDB_BLOCKED", False)

    def sample():
        assert fetch_imdb_rating("Bridge", 8.0)["rating"] == 8.0
        assert fetch_imdb_rating("Missing", 8.0) is None

    sample()
    sample()
    baseline = len(calls)
    calls.clear()
    with series_catalog.rating_lookup_run():
        sample()
        sample()
    assert baseline == 12
    assert len(calls) == len(set(calls)) == 6
    assert sum("cinemeta" in url for url in calls) == 1
    with series_catalog.rating_lookup_run():
        sample()
    assert len(calls) == baseline


def test_llm_suggested_titles_batch_parses_results(monkeypatch) -> None:
    import asyncio
    import json as _json

    import avior_mediamanagement.app as app_module

    async def fake_content(_endpoints, _messages):
        return _json.dumps({"results": [
            {"index": 1, "titles": ["Pagan Peak", "Der Pass"]},
            {"index": 2, "titles": []},
            {"index": 9, "titles": ["ignored"]},
        ]})

    monkeypatch.setattr(app_module.chat_module, "json_content", fake_content)
    result = asyncio.run(
        app_module._llm_suggested_titles_batch(
            [{"base_url": "http://llm.test", "model": "m"}],
            ["Der Pass", "Bloch"],
        )
    )
    assert result == {"Der Pass": ["Pagan Peak", "Der Pass"]}


def test_series_rating_catalog_fetches_once_and_caches(
    tmp_path: Path, monkeypatch
) -> None:
    calls: list[str] = []

    def fake_fetch(name: str, _timeout: float):
        calls.append(name)
        return {
            "imdb_id": "tt0889263",
            "rating": 8.6,
            "votes": 123000,
            "source_url": "https://www.imdb.com/title/tt0889263/",
        }

    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.fetch_imdb_rating", fake_fetch
    )
    catalog = SeriesRatingCatalog(tmp_path / "library-metadata.sqlite")
    first = catalog.fetch_and_store("bloch", "Bloch")
    second = catalog.fetch_and_store("bloch", "Bloch")
    assert first == second
    assert first is not None and first["imdb_rating"] == 8.6
    assert calls == ["Bloch"]
    assert catalog.get("bloch") == first
    assert catalog.all() == {"bloch": first}


def test_catalog_prefers_guides_with_real_seasons(
    tmp_path: Path, monkeypatch
) -> None:
    seasonless = ("https://seasonless.example/", [{"running": 1, "season": 0, "episode": 1, "title": "Folge"}])
    seasoned = ("https://seasoned.example/", [{"running": 1, "season": 1, "episode": 1, "title": "Folge"}])
    calls: list[str] = []

    def sourceless(_name: str, _timeout: float):
        calls.append("seasonless")
        return seasonless

    def source_real(_name: str, _timeout: float):
        calls.append("seasoned")
        return seasoned

    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.SOURCES",
        (("seasonless", sourceless), ("seasoned", source_real)),
    )
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    assert catalog.ensure("test", "Test") is True
    guide = catalog.get("test")
    assert guide is not None
    assert guide.by_running[1] == (1, 1)
    assert calls == ["seasonless", "seasoned"]


def test_guide_lookup_handles_copy_suffix_and_part_markers() -> None:
    guide = EpisodeGuide.from_entries(
        [
            {"running": 3, "season": 1, "episode": 3, "title": "Der schwarze Turm - Teil 1"},
            {"running": 9, "season": 2, "episode": 3, "title": "Was gut und böse ist - Teil 1"},
            {"running": 10, "season": 2, "episode": 4, "title": "Was gut und böse ist - Teil 2"},
            {"running": 16, "season": 3, "episode": 4, "title": "Ein Spiel zuviel - Teil 2"},
        ]
    )
    assert guide.lookup(title="Ein Spiel zuviel - Teil 2_2") == (3, 4)
    assert guide.lookup(title="Was gut und böse ist (1_2)") == (2, 3)
    assert guide.lookup(title="Was gut und böse ist (2_2)") == (2, 4)
    assert guide.lookup(title="Der schwarze Turm (1_2)") == (1, 3)


def test_catalog_persists_and_reuses_the_mapping(tmp_path: Path) -> None:
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    assert catalog.get("die-heiland") is None

    parsed = parse_guide(SAMPLE_GUIDE)
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            """
            INSERT INTO series_episode_guide
                (series_key, name, source_url, episodes_json, fetched_at)
            VALUES (?, ?, ?, ?, 1)
            """,
            (
                "die-heiland",
                "Die Heiland",
                "https://www.fernsehserien.de/die-heiland/episodenguide",
                __import__("json").dumps(parsed),
            ),
        )
        connection.commit()

    guide = catalog.get("die-heiland")
    assert guide is not None
    assert guide.by_running == {
        1: (1, 1),
        2: (1, 6),
        3: (2, 1),
        4: (2, 4),
    }
    assert guide.lookup(title="tot oder lebendig") == (2, 4)
    assert guide.lookup(number=3) == (2, 1)
    # A second instance (a restart) reads the same row, no network needed.
    again = SeriesEpisodeCatalog(catalog.path)
    assert again.get("die-heiland").lookup(number=3) == (2, 1)


def test_catalog_marks_old_rows_without_titles_for_refresh(tmp_path: Path) -> None:
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            """
            INSERT INTO series_episode_guide
                (series_key, name, source_url, episodes_json, fetched_at)
            VALUES (?, ?, ?, ?, 1)
            """,
            (
                "die-heiland",
                "Die Heiland",
                "https://www.fernsehserien.de/die-heiland/episodenguide",
                __import__("json").dumps(
                    [{"running": 1, "season": 1, "episode": 1}]
                ),
            ),
        )
        connection.commit()

    guide = catalog.get("die-heiland")
    assert guide is not None
    assert guide.needs_refresh is True
    assert guide.lookup(number=1) == (1, 1)


def test_catalog_refreshes_cached_seasonless_guide_once(
    tmp_path: Path, monkeypatch
) -> None:
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            """
            INSERT INTO series_episode_guide
                (series_key, name, source_url, episodes_json, fetched_at)
            VALUES (?, ?, ?, ?, 1)
            """,
            (
                "bloch",
                "Bloch",
                "https://www.fernsehserien.de/bloch/episodenguide",
                __import__("json").dumps(
                    [{"running": 1, "season": 0, "episode": 1, "title": "Schwarzer Staub"}]
                ),
            ),
        )
        connection.commit()

    stale = catalog.get("bloch")
    assert stale is not None and stale.needs_refresh is True

    seasoned = ("https://www.imdb.com/title/tt0889263/episodes/", [
        {"running": 1, "season": 1, "episode": 1, "title": "Schwarzer Staub"}
    ])
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.SOURCES",
        (("imdb.com", lambda _name, _timeout: seasoned),),
    )
    assert catalog.ensure("bloch", "Bloch") is True
    refreshed = catalog.get("bloch")
    assert refreshed is not None
    assert refreshed.needs_refresh is False
    assert refreshed.by_running[1] == (1, 1)


def test_catalog_refreshes_legacy_dates_once_and_keeps_mapping_on_failure(tmp_path, monkeypatch):
    catalog = SeriesEpisodeCatalog(tmp_path / "guide.sqlite")
    entries = [{"season": 1, "episode": 1, "running": 1, "title": "Pilot"}]
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            "INSERT INTO series_episode_guide (series_key, name, episodes_json, fetched_at)"
            " VALUES (?, ?, ?, ?)", ("test", "Test", json.dumps(entries), time.time()),
        )
    assert catalog.get("test").needs_refresh
    monkeypatch.setattr(series_catalog, "SOURCES", (("offline", lambda *_: None),))
    assert not catalog.ensure("test", "Test")
    assert catalog.get("test").lookup(title="Pilot") == (1, 1)
    monkeypatch.setattr(series_catalog, "SOURCES", (("online", lambda *_: ("url", entries)),))
    assert catalog.ensure("test", "Test")
    assert not catalog.get("test").needs_refresh
    assert not catalog.ensure("test", "Test")


def test_catalog_retains_dated_guide_over_undated_season_mapping(tmp_path, monkeypatch):
    catalog = SeriesEpisodeCatalog(tmp_path / "guide.sqlite")
    dated = [{"season": 0, "episode": 1352, "running": 1352,
              "title": "Dann sind wir Helden", "first_aired": "2026-12-27"}]
    undated = [{"season": 57, "episode": 30, "running": 1, "title": "Dann sind wir Helden"}]
    monkeypatch.setattr(series_catalog, "SOURCES", (
        ("dated", lambda *_: ("first", dated)),
        ("undated", lambda *_: ("second", undated)),
    ))
    assert catalog.ensure("tatort", "Tatort")
    guide = catalog.get("tatort")
    assert guide.lookup(number=1352) == (0, 1352)
    assert guide.entries[0]["first_aired"] == "2026-12-27"
    assert not guide.needs_refresh
    monkeypatch.setattr(series_catalog, "SOURCES", (("undated", lambda *_: ("second", undated)),))
    assert not catalog.ensure("tatort", "Tatort", force=True)
    assert catalog.get("tatort").entries == guide.entries


def test_catalog_does_not_retry_checked_seasonless_guide(
    tmp_path: Path, monkeypatch
) -> None:
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            """
            INSERT INTO series_episode_guide
                (series_key, name, source_url, episodes_json, fetched_at, season_checked)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (
                "seasonless",
                "Seasonless",
                "https://example.test/guide",
                __import__("json").dumps(
                    [{"running": 1, "season": 0, "episode": 1, "title": "Folge", "first_aired": None}]
                ),
                time.time(),
            ),
        )
        connection.commit()
    called: list[str] = []
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.SOURCES",
        (("test", lambda name, _timeout: called.append(name)),),
    )
    guide = catalog.get("seasonless")
    assert guide is not None and guide.needs_refresh is False
    assert catalog.ensure("seasonless", "Seasonless") is False
    assert called == []


def test_catalog_refreshes_guide_after_ttl_and_on_force(
    tmp_path: Path, monkeypatch
) -> None:
    catalog = SeriesEpisodeCatalog(tmp_path / "library-metadata.sqlite")
    entries = [{"running": 1, "season": 1, "episode": 1, "title": "Pilot", "first_aired": None}]
    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            """
            INSERT INTO series_episode_guide
                (series_key, name, source_url, episodes_json, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "pilot",
                "Pilot",
                "https://example.test/guide",
                __import__("json").dumps(entries),
                time.time(),
            ),
        )
        connection.commit()
    called: list[str] = []
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog.SOURCES",
        (
            (
                "test",
                lambda name, _timeout: (
                    called.append(name),
                    ("https://example.test/guide", entries),
                )[1],
            ),
        ),
    )

    fresh = catalog.get("pilot")
    assert fresh is not None and fresh.needs_refresh is False
    assert catalog.ensure("pilot", "Pilot") is False
    assert called == []

    with __import__("sqlite3").connect(catalog.path) as connection:
        connection.execute(
            "UPDATE series_episode_guide SET fetched_at = ? WHERE series_key = ?",
            (time.time() - GUIDE_REFRESH_SECONDS - 1, "pilot"),
        )
        connection.commit()
    stale = catalog.get("pilot")
    assert stale is not None and stale.needs_refresh is True
    assert catalog.ensure("pilot", "Pilot") is True
    assert called == ["Pilot"]
    assert catalog.get("pilot").needs_refresh is False

    assert catalog.ensure("pilot", "Pilot", force=True) is True
    assert called == ["Pilot", "Pilot"]


def test_find_series_url_prefers_exact_slug(monkeypatch) -> None:
    html = """
    <a href="/in-aller-freundschaft">In aller Freundschaft</a>
    <a href="/in-aller-freundschaft-die-jungen-aerzte">Die jungen Ärzte</a>
    """
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog._get", lambda _url, _timeout: html
    )
    assert (
        find_series_url("In aller Freundschaft")
        == "https://www.fernsehserien.de/in-aller-freundschaft"
    )


def test_find_series_url_follows_redirected_parent_page(monkeypatch) -> None:
    html = (
        '<meta property="og:url" '
        'content="https://www.fernsehserien.de/agatha-christie-moerderische-spiele">'
    )
    monkeypatch.setattr(
        "avior_mediamanagement.series_catalog._get", lambda _url, _timeout: html
    )
    assert (
        find_series_url("Agatha Christie - Kleine Morde")
        == "https://www.fernsehserien.de/agatha-christie-moerderische-spiele"
    )
