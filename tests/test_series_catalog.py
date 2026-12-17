from __future__ import annotations

from pathlib import Path

from avior_mediamanagement.series_catalog import (
    SeriesEpisodeCatalog,
    find_series_url,
    parse_guide,
    slugify,
)

SAMPLE_GUIDE = """
<a href="/die-heiland/folgen/1x01-in-dubio-pro-reo-1218497" title="1.01">1.01</a>
<a href="/die-heiland/folgen/1x06-gefahr-im-verzug-1218497" title="1.06">1.06</a>
<a href="/die-heiland/folgen/2x01-unter-der-haut-1218498" title="2.01">2.01</a>
<a href="/die-heiland/folgen/2x04-tot-oder-lebendig-1218499" title="2.04">2.04</a>
"""


def test_slugify_handles_umlauts_and_dashes() -> None:
    assert slugify("Die Heiland - Wir sind Anwalt") == "die-heiland-wir-sind-anwalt"
    assert slugify("Köln & Leipzig") == "koeln-leipzig"


def test_parse_guide_assigns_running_numbers() -> None:
    assert parse_guide(SAMPLE_GUIDE) == [
        {"running": 1, "season": 1, "episode": 1},
        {"running": 2, "season": 1, "episode": 6},
        {"running": 3, "season": 2, "episode": 1},
        {"running": 4, "season": 2, "episode": 4},
    ]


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

    assert catalog.get("die-heiland") == {
        1: (1, 1),
        2: (1, 6),
        3: (2, 1),
        4: (2, 4),
    }
    # A second instance (a restart) reads the same row, no network needed.
    again = SeriesEpisodeCatalog(catalog.path)
    assert again.get("die-heiland")[3] == (2, 1)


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
