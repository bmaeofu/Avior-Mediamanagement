from __future__ import annotations

import pytest

from avior_mediamanagement import dataquery

LIBRARY = [
    {
        "title": "Babylon Berlin",
        "path": "/media/tv/Babylon Berlin.mkv",
        "year": 2017,
        "genre": "Krimi",
        "log_status": "ok",
        "width": 1920,
        "height": 1080,
        "audio_channels": 6,
        "duration_minutes": 45,
        "recorded_at": "2026-11-01T20:15",
        "modified": "2026-11-01T21:00",
    },
    {
        "title": "Der Bozen-Krimi",
        "path": "/media/tv/Der Bozen-Krimi.mkv",
        "year": 2021,
        "genre": "Krimi",
        "log_status": "ok",
        "width": 1280,
        "height": 720,
        "audio_channels": 2,
        "duration_minutes": 89,
        "recorded_at": "2026-10-20T20:15",
        "modified": "2026-10-20T21:30",
    },
    {
        "title": "Irlands Kuesten",
        "path": "/media/tv/Irlands Kuesten.mkv",
        "year": None,
        "genre": "Doku",
        "log_status": "ok",
        "width": 1920,
        "height": 1080,
        "audio_channels": 2,
        "duration_minutes": 30,
        "recorded_at": None,
        "modified": "2026-09-01T10:00",
    },
]

EPG = [
    {
        "title": "Tatort",
        "subtitle": "Der Herr des Waldes",
        "channel": "Das Erste HD",
        "start": "2026-12-06T20:15",
        "stop": "2026-12-06T21:45",
        "action": "include",
        "reason": "rule matched",
        "timer_action": "add",
        "timer_reason": "new matching movie",
        "is_series": True,
    },
    {
        "title": "Tatort",
        "subtitle": "Der Herr des Waldes",
        "channel": "Das Erste HD",
        "start": "2026-12-06T20:15",
        "stop": "2026-12-06T21:45",
        "action": "exclude",
        "reason": "",
        "timer_action": "skip",
        "timer_reason": "an existing copy already matches",
        "is_series": True,
    },
]

TIMERS = [
    {
        "title": "Tatort",
        "subtitle": "Der Herr des Waldes",
        "channel": "Das Erste HD",
        "start": "2026-12-06T20:15",
        "stop": "2026-12-06T21:45",
        "runtime_minutes": 90,
        "reason": "new matching movie",
        "status": "managed",
        "in_library": False,
    }
]


def test_filter_combines_conditions_and_counts_before_the_limit() -> None:
    result = dataquery.run_query(
        LIBRARY,
        source="library",
        filters='[{"field": "year", "op": ">=", "value": 2015},'
        ' {"field": "genre", "op": "contains", "value": "krimi"}]',
        limit=1,
    )
    assert result["total"] == 2
    assert result["returned"] == 1
    assert result["truncated"] is True
    assert result["rows"][0]["title"] == "Babylon Berlin"


def test_numbers_compare_numerically() -> None:
    result = dataquery.run_query(
        LIBRARY,
        source="library",
        filters='[{"field": "duration_minutes", "op": "<", "value": "50"}]',
    )
    assert [row["title"] for row in result["rows"]] == [
        "Babylon Berlin",
        "Irlands Kuesten",
    ]


def test_missing_values_never_match_a_comparison() -> None:
    result = dataquery.run_query(
        LIBRARY, source="library", filters='[{"field": "year", "op": "!=", "value": 2017}]'
    )
    assert [row["title"] for row in result["rows"]] == ["Der Bozen-Krimi"]


def test_exists_tests_for_missing_values() -> None:
    absent = dataquery.run_query(
        LIBRARY,
        source="library",
        filters='[{"field": "recorded_at", "op": "exists", "value": false}]',
    )
    assert [row["title"] for row in absent["rows"]] == ["Irlands Kuesten"]
    present = dataquery.run_query(
        LIBRARY, source="library", filters='[{"field": "recorded_at", "op": "exists"}]'
    )
    assert present["total"] == 2


def test_contains_and_text_equality_ignore_case() -> None:
    result = dataquery.run_query(
        LIBRARY, source="library", filters='[{"field": "genre", "op": "=", "value": "KRIMI"}]'
    )
    assert result["total"] == 2


def test_recorded_year_is_a_plain_number() -> None:
    rows = [
        {"recorded_at": "2026-11-01T20:15", "recorded_year": 2026},
        {"recorded_at": "2024-01-05T20:15", "recorded_year": 2024},
        {"recorded_at": None, "recorded_year": None},
    ]
    result = dataquery.run_query(
        rows,
        source="library",
        filters='[{"field": "recorded_year", "op": "=", "value": 2026}]',
    )
    assert [row["recorded_at"] for row in result["rows"]] == ["2026-11-01T20:15"]


def test_date_equality_compares_the_day() -> None:
    result = dataquery.run_query(
        LIBRARY,
        source="library",
        filters='[{"field": "recorded_at", "op": "=", "value": "2026-11-01"}]',
    )
    assert [row["title"] for row in result["rows"]] == ["Babylon Berlin"]


def test_group_counts_and_averages_per_field() -> None:
    result = dataquery.run_query(
        LIBRARY,
        source="library",
        group_by="genre",
        aggregate='[{"fn": "count"}, {"fn": "avg", "field": "year"}]',
    )
    assert result["total"] == 2
    assert result["rows"][0]["genre"] == "Krimi"
    assert result["rows"][0]["count"] == 2
    # The missing year is skipped, not counted as zero.
    assert result["rows"][0]["avg_year"] == 2019.0
    assert result["rows"][1] == {"genre": "Doku", "count": 1, "avg_year": None}


def test_group_merges_text_case_insensitively_and_sorts_by_count() -> None:
    rows = [
        {"genre": "Krimi"},
        {"genre": "krimi"},
        {"genre": "Doku"},
    ]
    result = dataquery.run_query(rows, source="library", group_by="genre")
    assert result["rows"] == [
        {"genre": "Krimi", "count": 2},
        {"genre": "Doku", "count": 1},
    ]


def test_sort_is_numeric_and_puts_missing_last() -> None:
    result = dataquery.run_query(
        LIBRARY, source="library", sort="year", select="title,year"
    )
    assert [row["title"] for row in result["rows"]] == [
        "Babylon Berlin",
        "Der Bozen-Krimi",
        "Irlands Kuesten",
    ]
    descending = dataquery.run_query(
        LIBRARY, source="library", sort="year desc", select="title,year"
    )
    assert [row["title"] for row in descending["rows"]] == [
        "Der Bozen-Krimi",
        "Babylon Berlin",
        "Irlands Kuesten",
    ]


def test_select_defaults_to_the_compact_set() -> None:
    result = dataquery.run_query(LIBRARY, source="library", filters='[{"field": "genre", "op": "=", "value": "Doku"}]')
    assert set(result["rows"][0]) == set(dataquery.DEFAULT_SELECT["library"])


def test_query_pages_sort_before_projection_and_use_personal_series_fields() -> None:
    rows = [
        {"name": name, "rating": rating, "mark_status": status}
        for name, rating, status in (
            ("B", 3.5, "schauen"), ("A", 5, "schauen"), ("C", 4, "gesehen")
        )
    ]
    page = dataquery.run_query(
        rows, source="series", filters=[{"field": "mark_status", "op": "=", "value": "schauen"}],
        select="name", sort="-rating", offset=1, limit=1,
    )
    assert page["rows"] == [{"name": "B"}]
    assert (page["total"], page["returned"], page["offset"]) == (2, 1, 1)
    groups = dataquery.run_query(rows, source="series", group_by="mark_status", offset=1)
    assert groups["rows"] == [{"mark_status": "gesehen", "count": 1}]


def test_library_imdb_votes_are_numeric_and_projected_beside_scores():
    rows = [{"title": name, "imdb_votes": n} for name, n in (
        ("Unknown", None), ("Two", 2), ("Ten", 10), ("Zero", 0),
    )]
    result = dataquery.run_query(rows, source="library", sort="-imdb_votes", filters=[
        {"field": "imdb_votes", "op": ">=", "value": 0},
    ])
    assert [row["imdb_votes"] for row in result["rows"]] == [10, 2, 0]
    arguments = {"source": "library", "select": "title,imdb_rating,year"}
    dataquery.with_imdb_votes(arguments)
    assert arguments["select"] == "title,imdb_rating,imdb_votes,year"


def test_series_votes_are_numeric_independent_of_rating_and_unknown_is_not_zero():
    rows = [{"name": name, "imdb_votes": count, "imdb_rating": score} for name, count, score in (
        ("A", 7191, 9.3), ("B", 138, 9.1), ("C", None, 9), ("D", 0, 7),
    )]
    result = dataquery.run_query(rows, source="series", sort="-imdb_votes")
    assert [row["imdb_votes"] for row in result["rows"]] == [7191, 138, 0, None]
    result = dataquery.run_query(rows, source="series", sort="imdb_votes", filters=[
        {"field": "imdb_rating", "op": ">", "value": 7},
        {"field": "imdb_votes", "op": ">=", "value": 138},
    ])
    assert [row["name"] for row in result["rows"]] == ["B", "A"]


def test_limit_is_bounded() -> None:
    assert dataquery.run_query(LIBRARY, source="library", limit=500)["limit"] == 200
    assert dataquery.run_query(LIBRARY, source="library", limit=0)["limit"] == 1


def test_unknown_field_lists_the_valid_ones() -> None:
    with pytest.raises(dataquery.QueryError) as error:
        dataquery.run_query(
            LIBRARY, source="library", filters='[{"field": "imdb", "op": ">", "value": 7}]'
        )
    assert "unknown field 'imdb'" in str(error.value)
    assert "title:text" in str(error.value)


def test_unknown_source_and_operator_are_explained() -> None:
    with pytest.raises(dataquery.QueryError, match="unknown source 'films'"):
        dataquery.run_query(LIBRARY, source="films")
    with pytest.raises(dataquery.QueryError, match="unknown operator 'like'"):
        dataquery.run_query(
            LIBRARY, source="library", filters='[{"field": "title", "op": "like", "value": "x"}]'
        )


def test_malformed_json_is_explained() -> None:
    with pytest.raises(dataquery.QueryError, match="not valid JSON"):
        dataquery.run_query(LIBRARY, source="library", filters="[year >= 2015")


def test_unknown_column_and_sort_field_name_the_valid_list() -> None:
    with pytest.raises(dataquery.QueryError, match="unknown column 'imdb'"):
        dataquery.run_query(LIBRARY, source="library", select="title,imdb")
    with pytest.raises(dataquery.QueryError, match="cannot sort by 'imdb'"):
        dataquery.run_query(LIBRARY, source="library", sort="imdb")


def test_bool_filter_on_series_flag() -> None:
    result = dataquery.run_query(
        EPG, source="epg", filters='[{"field": "is_series", "op": "=", "value": true}]'
    )
    assert result["total"] == 2


def test_default_order_is_start_for_epg_and_title_for_the_library() -> None:
    epg = dataquery.run_query(EPG, source="epg", select="title,start")
    assert epg["rows"][0]["start"] == "2026-12-06T20:15"
    library = dataquery.run_query(LIBRARY, source="library", select="title")
    assert [row["title"] for row in library["rows"]] == [
        "Babylon Berlin",
        "Der Bozen-Krimi",
        "Irlands Kuesten",
    ]


def test_aggregate_needs_a_number_field() -> None:
    with pytest.raises(dataquery.QueryError, match="needs a number field"):
        dataquery.run_query(
            LIBRARY,
            source="library",
            group_by="genre",
            aggregate='[{"fn": "avg", "field": "title"}]',
        )


def test_library_query_filters_audio_layout_and_canonical_genres() -> None:
    rows = [
        {
            "title": "Surround",
            "audio": "5.1",
            "audio_channels": 6,
            "content_genres": "Krimi, Drama",
            "resolution": "1920x1080",
            "mark_status": "gesehen",
        },
        {
            "title": "Stereo",
            "audio": "2.0",
            "audio_channels": 2,
            "content_genres": "Dokumentarfilm",
            "resolution": "1280x720",
            "mark_status": "neu",
        },
    ]
    surround = dataquery.run_query(
        rows,
        source="library",
        filters='[{"field": "audio", "op": "=", "value": "5.1"}]',
    )
    assert surround["total"] == 1
    assert surround["rows"][0]["title"] == "Surround"

    genre = dataquery.run_query(
        rows,
        source="library",
        filters='[{"field": "content_genres", "op": "contains", "value": "Krimi"}]',
    )
    assert genre["total"] == 1
    assert genre["rows"][0]["title"] == "Surround"

    unseen = dataquery.run_query(
        rows,
        source="library",
        filters='[{"field": "mark_status", "op": "=", "value": "neu"}]',
    )
    assert unseen["total"] == 1
    assert unseen["rows"][0]["title"] == "Stereo"


def test_the_schema_paragraph_names_every_source_and_operator() -> None:
    described = dataquery.describe()
    for source in dataquery.FIELDS:
        assert source in described
    for operator in dataquery.OPS:
        assert operator in described
    assert set(dataquery.FIELDS) == {"library", "epg", "timer", "series"}
    assert "episodes" in dataquery.FIELDS["series"]


def test_an_unknown_field_is_refused_even_when_the_source_is_empty() -> None:
    with pytest.raises(dataquery.QueryError, match="unknown field 'kind'"):
        dataquery.run_query(
            [],
            source="library",
            filters='[{"field": "kind", "op": "contains", "value": "krimi"}]',
        )
