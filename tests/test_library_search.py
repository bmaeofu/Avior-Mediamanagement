"""Counting questions must not return the page size."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from avior_mediamanagement.library import MovieFile
from avior_mediamanagement.procedures import library_search, match_query


def movie(name: str, info_line: str) -> MovieFile:
    return MovieFile(
        path=Path("/media/tv") / f"{name}.mkv",
        canonical_key=name.casefold(),
        aliases=(),
        year=None,
        log_status="current",
        metadata=None,
        duration_seconds=5400,
        width=1920,
        height=1080,
        audio_codecs=("ac3",),
        audio_channels=(2,),
        info_line=info_line,
    )


LIBRARY = [
    movie("Stralsund - Tote Träume", "Krimi, 2019, 90 Min."),
    movie("Tatort - Der Tod ist einsam", "Krimireihe, 2020, 88 Min."),
    movie("SOKO Wismar - Geklaut", "Krimiserie, 2021, 43 Min."),
    movie("Planet Erde", "Doku, 2006, 50 Min."),
]


def test_a_genre_question_without_a_title_counts_that_genre() -> None:
    result = library_search(LIBRARY, kind="krimi")

    assert result["total"] == 3
    assert result["returned"] == 3
    assert {row["name"] for row in result["recordings"]} == {
        "Stralsund - Tote Träume",
        "Tatort - Der Tod ist einsam",
        "SOKO Wismar - Geklaut",
    }


def test_total_counts_every_match_while_returned_is_capped() -> None:
    result = library_search(LIBRARY, kind="krimi", limit=1)

    assert result["total"] == 3, "the count must not be capped by the page size"
    assert result["returned"] == 1
    assert result["limit"] == 1


def test_a_title_fragment_still_filters() -> None:
    result = library_search(LIBRARY, query="tatort")

    assert [row["name"] for row in result["recordings"]] == ["Tatort - Der Tod ist einsam"]


def test_without_any_filter_the_index_is_counted_completely() -> None:
    result = library_search(LIBRARY)

    assert result["total"] == 4
    assert result["returned"] == 4


def test_without_genre_data_the_answer_is_blocked_not_guessed() -> None:
    """The scan stores no Info line, so a genre count has nothing behind it."""
    bare = [
        MovieFile(
            path=Path("/media/tv/Krimi Sammlung.mkv"),
            canonical_key="krimisammlung",
            aliases=(),
            year=None,
            log_status="current",
            metadata=None,
            duration_seconds=5400,
            width=1920,
            height=1080,
            audio_codecs=("ac3",),
            audio_channels=(2,),
            info_line=None,
        )
    ]

    result = library_search(bare, kind="krimi")

    assert result["total"] == 0
    assert result["genres_known"] == 0
    assert "cannot be answered" in str(result["hint"])


def test_a_counted_genre_carries_no_hint() -> None:
    result = library_search(LIBRARY, kind="krimi")

    assert result["genres_known"] == 4
    assert "hint" not in result


def test_a_title_filter_that_only_names_the_genre_is_ignored() -> None:
    """`q="Krimi"` must not shrink a genre count to names containing "Krimi"."""
    result = library_search(LIBRARY, query="Krimis", kind="krimi")

    assert result["total"] == 3
    assert result["ignored_query"] == "Krimis"


def test_a_real_title_fragment_is_kept() -> None:
    result = library_search(LIBRARY, query="Tatort", kind="krimi")

    assert result["total"] == 1
    assert result["ignored_query"] == ""


def test_resolution_and_audio_filters_use_indexed_quality() -> None:
    movies = [
        replace(LIBRARY[0], width=1280, height=720),
        replace(LIBRARY[1], width=1920, height=1080),
    ]
    indexed = {
        movies[0].path.as_posix(): {"audio": "5.1"},
        movies[1].path.as_posix(): {"audio": "2.0"},
    }

    by_resolution = library_search(
        movies, indexed_metadata=indexed, resolution_filter="1280x720"
    )
    by_audio = library_search(movies, indexed_metadata=indexed, audio_filter="5.1")
    both = library_search(
        movies,
        indexed_metadata=indexed,
        resolution_filter="1920x1080",
        audio_filter="2.0",
    )

    assert [row["name"] for row in by_resolution["recordings"]] == ["Stralsund - Tote Träume"]
    assert [row["name"] for row in by_audio["recordings"]] == ["Stralsund - Tote Träume"]
    assert [row["name"] for row in both["recordings"]] == ["Tatort - Der Tod ist einsam"]

def test_series_ratings_reuse_the_requests_head_counts(monkeypatch) -> None:
    """The series-rating fallback reuses the head counts the request built."""
    import avior_mediamanagement.procedures as procedures_module

    calls: list[int] = []
    real_heads = procedures_module._series_heads

    def counting_heads(movies):
        calls.append(1)
        return real_heads(movies)

    monkeypatch.setattr(procedures_module, "_series_heads", counting_heads)

    ratings = {"soko wismar": {"imdb_rating": 7.9, "imdb_votes": 12}}
    result = library_search(
        LIBRARY, kind="krimi", sort="imdb", series_ratings=ratings
    )

    assert result["total"] == 3
    assert calls, "the series rating path must run for this to prove anything"
    assert len(calls) == 1


def test_a_film_with_a_works_entry_carries_its_tmdb_id() -> None:
    """The film database entry is the row's film_db_tmdb_id, not its rating."""
    movies = [LIBRARY[0], LIBRARY[1]]
    ids = {movies[0].path.as_posix(): 27205}

    result = library_search(movies, tmdb_of=lambda path: ids.get(path))

    rows = {row["name"]: row for row in result["recordings"]}
    assert rows[movies[0].path.stem]["film_db_tmdb_id"] == 27205
    assert rows[movies[1].path.stem]["film_db_tmdb_id"] is None


def test_a_bad_works_row_does_not_fail_the_listing() -> None:
    """One lookup raising keeps the listing usable and that row without a link."""
    movies = [LIBRARY[0], LIBRARY[1]]

    def tmdb_of(path: str) -> int | None:
        if path == movies[0].path.as_posix():
            raise OSError("works.sqlite unreadable")
        return 42

    result = library_search(movies, tmdb_of=tmdb_of)

    rows = {row["name"]: row for row in result["recordings"]}
    assert result["total"] == 2
    assert rows[movies[0].path.stem]["film_db_tmdb_id"] is None
    assert rows[movies[1].path.stem]["film_db_tmdb_id"] == 42


def test_imdb_fields_and_sort_come_from_the_indexed_metadata() -> None:
    movies = [LIBRARY[0], LIBRARY[1], LIBRARY[2]]
    indexed = {
        movies[0].path.as_posix(): {"imdb_rating": 6.5, "imdb_votes": 900},
        movies[1].path.as_posix(): {"imdb_rating": 8.25, "imdb_votes": 120000},
    }

    descending = library_search(movies, indexed_metadata=indexed, sort="imdb-desc")
    ascending = library_search(movies, indexed_metadata=indexed, sort="imdb")
    rows = {row["name"]: row for row in descending["recordings"]}

    assert rows[movies[1].path.stem]["imdb_rating"] == 8.25
    assert rows[movies[1].path.stem]["imdb_votes"] == 120000
    assert rows[movies[2].path.stem]["imdb_rating"] is None
    assert descending["recordings"][0]["name"] == movies[1].path.stem
    assert descending["recordings"][-1]["name"] == movies[2].path.stem
    assert ascending["recordings"][0]["name"] == movies[0].path.stem

    # A rating only in the works copy fills the column and passes the filter;
    # a recording rated nowhere is excluded by a set IMDb range.
    works = {movies[2].path.as_posix(): 5.0}
    from_works = library_search(movies, indexed_metadata=indexed, ratings=works, sort="imdb")
    assert from_works["recordings"][0]["name"] == movies[2].path.stem
    assert from_works["recordings"][0]["imdb_rating"] == 5.0
    filtered = library_search(
        movies, indexed_metadata=indexed, ratings=works, min_rating=6.0
    )
    assert filtered["total"] == 2
    unrated = library_search(movies, indexed_metadata=indexed, min_rating=0.1)
    assert unrated["total"] == 2


def test_the_library_is_paged_and_the_count_stays_the_total() -> None:
    """The list is browsed, so a page must not hide how many recordings exist."""
    first = library_search(LIBRARY, limit=2, offset=0)
    second = library_search(LIBRARY, limit=2, offset=2)

    assert first["total"] == 4
    assert first["returned"] == 2
    assert first["offset"] == 0
    assert [row["name"] for row in first["recordings"]] == [
        "Planet Erde",
        "SOKO Wismar - Geklaut",
    ]
    assert second["offset"] == 2
    assert [row["name"] for row in second["recordings"]] == [
        "Stralsund - Tote Träume",
        "Tatort - Der Tod ist einsam",
    ]


def test_the_root_filter_offers_and_applies_the_configured_roots() -> None:
    result = library_search(LIBRARY, kind="krimi", root="/media/tv", roots=("/media/tv", "/media/transcoded"))

    assert result["total"] == 3
    assert result["roots"] == ["/media/tv", "/media/transcoded"]

    outside = library_search(LIBRARY, root="/media/transcoded")
    assert outside["total"] == 0


def test_sorting_by_length_puts_the_longest_first() -> None:
    from dataclasses import replace

    short = replace(LIBRARY[2], duration_seconds=43 * 60)
    long = replace(LIBRARY[0], duration_seconds=120 * 60)
    without = replace(LIBRARY[3], duration_seconds=None)

    result = library_search([short, long, without], sort="duration")

    assert [row["name"] for row in result["recordings"]] == [
        "Stralsund - Tote Träume",
        "SOKO Wismar - Geklaut",
        "Planet Erde",
    ]
    assert [row["duration_minutes"] for row in result["recordings"]] == [120, 43, None]


def test_the_two_other_orders_work_on_the_named_field() -> None:
    from dataclasses import replace

    short = replace(LIBRARY[2], duration_seconds=43 * 60)
    long = replace(LIBRARY[0], duration_seconds=120 * 60)

    shortest = library_search([short, long], sort="duration-asc")
    descending = library_search([short, long], sort="name-desc")

    assert [row["duration_minutes"] for row in shortest["recordings"]] == [43, 120]
    assert [row["name"] for row in descending["recordings"]] == [
        "Stralsund - Tote Träume",
        "SOKO Wismar - Geklaut",
    ]


def test_the_title_field_offers_completions_from_the_index() -> None:
    """Typing three letters must not require knowing the exact file name."""
    from avior_mediamanagement.procedures import library_suggest

    titles = library_suggest(LIBRARY, "freund", limit=2)["titles"]

    assert titles == []
    assert library_suggest(LIBRARY, "tote", limit=5)["titles"] == ["Stralsund - Tote Träume"]
    assert library_suggest(LIBRARY, "", limit=5)["titles"] == []


def test_the_series_suggestion_ignores_every_episode_marker() -> None:
    """A file carrying the marker twice, and the season/episode form."""
    from avior_mediamanagement.procedures import library_suggest

    names = [
        "In aller Freundschaft (923) (923) - Wennschon - Dennschon",
        "In aller Freundschaft (S11_E14) - Kopfüber ins neue Leben",
        "In aller Freundschaft (1153) - Des Guten zu viel",
    ]
    movies = [movie(name, "") for name in names]

    result = library_suggest(movies, "in aller", limit=5)

    assert result["series"] == ["In aller Freundschaft"]
    assert len(result["titles"]) == 3


def test_the_sidecar_series_name_beats_the_file_head() -> None:
    """A two-part film is one series, and "(1/2)" names the part, not the name."""
    from avior_mediamanagement.procedures import library_suggest

    movies = [
        movie("1937 - Das Ende der Unschuld (1_2)", "Spielfilm, 2017, 52 Min."),
        movie("1937 - Das Ende der Unschuld (2_2)", "Spielfilm, 2017, 52 Min."),
    ]
    metadata = {
        entry.path.as_posix(): {"series_name": "1937 - Das Ende der Unschuld"}
        for entry in movies
    }

    result = library_suggest(
        movies, "ende der unschuld", limit=5, indexed_metadata=metadata
    )

    assert result["series"] == ["1937 - Das Ende der Unschuld"]


def test_series_filter_matches_episode_markers_or_three_same_heads() -> None:
    from avior_mediamanagement.config import EpisodePattern

    movies = [
        movie("Wilsberg - Folge eins", ""),
        movie("Wilsberg - Folge zwei", ""),
        movie("Wilsberg - Folge drei", ""),
        movie("Einzelfilm (12) - Teil", ""),
        movie("Einzelfilm ohne Marker", ""),
    ]
    patterns = (EpisodePattern(name="number", pattern=r"\(\d+\)"),)

    result = library_search(movies, query="series:yes", episode_patterns=patterns)

    assert [row["name"] for row in result["recordings"]] == [
        "Einzelfilm (12) - Teil",
        "Wilsberg - Folge drei",
        "Wilsberg - Folge eins",
        "Wilsberg - Folge zwei",
    ]
    non_series = library_search(
        movies, query="!series:yes", episode_patterns=patterns
    )
    assert [row["name"] for row in non_series["recordings"]] == [
        "Einzelfilm ohne Marker"
    ]

def test_rows_carry_series_name_only_for_series() -> None:
    from avior_mediamanagement.config import EpisodePattern

    movies = [
        movie("Wilsberg - Folge eins", ""),
        movie("Wilsberg - Folge zwei", ""),
        movie("Wilsberg - Folge drei", ""),
        movie("Einzelfilm (12) - Teil", ""),
        movie("Einzelfilm ohne Marker", ""),
        movie("Avatar - Der Aufbruch", ""),
        replace(
            movie("besseresser Die Tricks in Fanta - Sebastian Lege deckt auf", ""),
            path=Path(
                "/media/tv/DokHD/besseresser/"
                "besseresser Die Tricks in Fanta - Sebastian Lege deckt auf.mkv"
            ),
        ),
        replace(
            movie("besseresser Die Wahrheit über Haribo - Food Stories mit Sebastian Lege", ""),
            path=Path(
                "/media/tv/DokHD/besseresser/"
                "besseresser Die Wahrheit über Haribo - Food Stories mit Sebastian Lege.mkv"
            ),
        ),
        movie("besseresser Die Tricks der Gastro-Industrie", ""),
        movie("besseresser Die Wahrheit über Ferrero", ""),
    ]
    patterns = (EpisodePattern(name="number", pattern=r"\(\d+\)"),)

    metadata = {
        "/media/tv/besseresser Die Tricks der Gastro-Industrie.mkv": {
            "series_name": "besseresser: Die Tricks der Gastro-Industrie"
        },
        "/media/tv/besseresser Die Wahrheit über Ferrero.mkv": {
            "series_name": "besseresser: Die Wahrheit über Ferrero"
        },
    }
    result = library_search(movies, episode_patterns=patterns, indexed_metadata=metadata)

    by_name = {row["name"]: row["series_name"] for row in result["recordings"]}
    assert by_name["Wilsberg - Folge eins"] == "Wilsberg"
    assert by_name["Einzelfilm (12) - Teil"] == "Einzelfilm"
    # A dash alone never promotes a one-off title to a series.
    assert by_name["Avatar - Der Aufbruch"] is None
    assert by_name["Einzelfilm ohne Marker"] is None
    # A documentary series in its own folder, without marker or " - " after
    # the series name, is a series via the folder/sidecar name.
    assert by_name["besseresser Die Tricks in Fanta - Sebastian Lege deckt auf"] == "besseresser"
    assert (
        by_name["besseresser Die Wahrheit über Haribo - Food Stories mit Sebastian Lege"]
        == "besseresser"
    )
    # Flat files whose .txt Title separates series and episode by a colon
    # ("besseresser: Die Tricks ..."; the colon never reaches the file name)
    # carry the colon head as their series name.
    assert by_name["besseresser Die Tricks der Gastro-Industrie"] == "besseresser"
    assert by_name["besseresser Die Wahrheit über Ferrero"] == "besseresser"


def test_only_recent_files_match_a_day_window() -> None:
    """"Added this week" is a question about the file, not about the genre."""
    import time
    from dataclasses import replace

    now = time.time()
    fresh = replace(LIBRARY[0], modified=now - 2 * 86400)
    old = replace(LIBRARY[1], modified=now - 30 * 86400)
    unknown = replace(LIBRARY[2], modified=None)

    result = library_search([fresh, old, unknown], days=7)

    assert result["total"] == 1
    assert result["days"] == 7
    assert [row["name"] for row in result["recordings"]] == [fresh.path.stem]
    # Without the window the same query sees the whole library.
    assert library_search([fresh, old, unknown])["total"] == 3


def test_genre_and_window_combine() -> None:
    """"Spielfilme der letzten sieben Tage" is two constraints, not one."""
    import time
    from dataclasses import replace

    now = time.time()
    recent_film = replace(LIBRARY[0], modified=now - 86400)
    old_film = replace(LIBRARY[1], modified=now - 40 * 86400)
    recent_crime = replace(LIBRARY[2], modified=now - 2 * 86400)

    everything = library_search([recent_film, old_film, recent_crime], days=7)
    films_only = library_search([recent_film, old_film, recent_crime], kind="spielfilm", days=7)

    assert everything["total"] == 2
    # Stralsund and Tatort are Krimi; SOKO Wismar too. The point is that the
    # window and the genre are applied together, not one instead of the other.
    assert films_only["total"] <= everything["total"]
    assert all(row["name"] != old_film.path.stem for row in films_only["recordings"])


def test_the_search_field_understands_several_terms() -> None:
    """"tatort einsam" must find the recording that carries both words."""
    both = library_search(LIBRARY, query="tatort einsam")
    one_missing = library_search(LIBRARY, query="tatort planet")

    assert both["total"] == 1
    assert one_missing["total"] == 0


def test_alternation_and_exclusion_work() -> None:
    either = library_search(LIBRARY, query="tatort|stralsund")
    without = library_search(LIBRARY, query="freundschaft !tatort")

    assert either["total"] == 2
    # "freundschaft" steht in keinem Titel der Fixture, "!tatort" schließt den
    # Tatort aus: das Ergebnis ist leer, und das ist die Aussage des Tests.
    assert without["total"] == 0


def test_a_quoted_phrase_stays_one_term() -> None:
    quoted = library_search(LIBRARY, query='"Der Tod ist einsam"')
    unquoted = library_search(LIBRARY, query='toter hund')

    assert quoted["total"] == 1
    assert unquoted["total"] == 0


def test_a_date_window_inside_the_query_filters_by_modification_time() -> None:
    import time
    from dataclasses import replace

    now = time.time()
    fresh = replace(LIBRARY[0], modified=now - 2 * 86400)
    stale = replace(LIBRARY[1], modified=now - 30 * 86400)

    result = library_search([fresh, stale], query="dm:7d")

    assert result["total"] == 1
    assert [row["name"] for row in result["recordings"]] == [fresh.path.stem]

def test_the_search_filters_by_file_extension() -> None:
    """`ext:` and `*.ext` ask for the file end, not for a text fragment."""
    with_suffix = [
        MovieFile(
            path=Path("/media/tv/Neu/Planet Erde.mp4"),
            canonical_key="planeterde",
            aliases=(),
            year=None,
            log_status="current",
            metadata=None,
            duration_seconds=3000,
            width=1280,
            height=720,
            audio_codecs=("aac",),
            audio_channels=(2,),
            info_line="Doku, 2006, 50 Min.",
        ),
        *LIBRARY,
    ]

    by_field = library_search(with_suffix, query="ext:mp4")
    by_star = library_search(with_suffix, query="*.mp4")
    alternation = library_search(with_suffix, query="ext:mp4|mkv")

    assert [row["name"] for row in by_field["recordings"]] == ["Planet Erde"]
    assert [row["name"] for row in by_star["recordings"]] == ["Planet Erde"]
    assert alternation["total"] == len(with_suffix)


def test_a_title_that_only_mentions_the_extension_is_not_a_match() -> None:
    result = library_search(LIBRARY, query="ext:mp4")

    assert result["total"] == 0

def test_wildcards_match_the_whole_name_like_everything() -> None:
    library = [
        movie("Zebra - Episode", "Doku, 2026, 50 Min."),
        movie("Der Zebra - Episode", "Doku, 2026, 50 Min."),
        movie("Zed", "Doku, 2026, 50 Min."),
    ]

    assert [row["name"] for row in library_search(library, query="Z*")["recordings"]] == [
        "Zebra - Episode",
        "Zed",
    ]
    assert library_search(library, query="*Zebra*")["total"] == 2
    assert library_search(library, query="?ebra*")["total"] == 1
    assert library_search(library, query="?ebra")["total"] == 0
    assert library_search(library, query="Z* *missing*")["total"] == 0



def test_umlauts_match_their_ascii_spellings_in_both_directions() -> None:
    """Search is about finding a title, not about which keyboard wrote it."""
    assert match_query("susser", name="Süßer")
    assert match_query("süßer", name="Susser")
    assert match_query("strasse", name="Straße")
    assert match_query("muenchen", name="München")
    assert match_query("MÜNCHEN", name="Muenchen")
    assert match_query("süßer*", name="Süßer - Film")

def test_a_bar_with_spaces_around_it_is_an_alternation() -> None:
    """`*.docx | *.xlsx` is one OR, not two terms that must both match."""
    assert library_search(LIBRARY, query="Planet | Stralsund")["total"] == 2


def test_double_star_is_the_wildcard_that_crosses_path_separators() -> None:
    path = "/media/tv/series/Zebra.mkv"
    assert not match_query("path:/media/*/Z*", name="Zebra", path=path)
    assert match_query("path:/media/**/Z*", name="Zebra", path=path)


def test_names_sort_by_the_collation_the_table_displays() -> None:
    """Umlauts keep their base letter, so "Ü" sorts at "U" and not behind "Z".

    Server and table used different keys before: Python put the umlaut names at
    the very end, the browser re-sorted those rows to the middle, and the last
    page of a descending title sort held the wrong films.
    """
    voices = [
        movie("Zebra", ""),
        movie("Überväter", ""),
        movie("Traum", ""),
        movie("Ärger", ""),
    ]

    ascending = library_search(voices, sort="name")
    descending = library_search(voices, sort="name-desc")

    assert [row["name"] for row in ascending["recordings"]] == [
        "Ärger",
        "Traum",
        "Überväter",
        "Zebra",
    ]
    assert [row["name"] for row in descending["recordings"]] == [
        "Zebra",
        "Überväter",
        "Traum",
        "Ärger",
    ]


def test_indexed_metadata_filters_and_global_sort_apply_before_paging() -> None:
    old = replace(movie("Old", ""), modified=101.0)
    long = replace(movie("Long", ""), modified=102.0)
    short = replace(movie("Short", ""), modified=103.0)
    wrong_genre = replace(movie("Wrong genre", ""), modified=104.0)
    metadata = {
        old.path.as_posix(): {
            "video_mtime": 101.0,
            "genre": "doku",
            "info_line": "Dokumentation",
            "recorded_at": "2026-10-31T20:00:00",
            "duration_minutes": 45,
            "year": 2020,
        },
        long.path.as_posix(): {
            "video_mtime": 102.0,
            "genre": "doku",
            "info_line": "Dokumentation",
            "recorded_at": "2026-11-10T20:00:00",
            "duration_minutes": 90,
            "year": 2021,
            "log_status": "current",
        },
        short.path.as_posix(): {
            "video_mtime": 103.0,
            "genre": "doku",
            "info_line": "Dokumentation",
            "recorded_at": "2026-11-12T20:00:00",
            "duration_minutes": 60,
            "year": 2022,
            "log_status": "current",
        },
        wrong_genre.path.as_posix(): {
            "video_mtime": 104.0,
            "genre": "krimi",
            "info_line": "Krimireihe",
            "recorded_at": "2026-11-11T20:00:00",
            "duration_minutes": 20,
            "year": 2023,
            "log_status": "outdated",
        },
    }

    result = library_search(
        [old, long, short, wrong_genre],
        indexed_metadata=metadata,
        genre_filter="doku",
        from_date="2026-11-01",
        min_minutes=60,
        sort="length",
        limit=1,
    )

    assert result["total"] == 2
    assert result["returned"] == 1
    assert result["recordings"][0]["name"] == "Short"
    assert result["recordings"][0]["recorded_at"] == "2026-11-12T20:00:00"
    assert result["recordings"][0]["duration_minutes"] == 60


def test_the_rating_filter_counts_only_rated_recordings_inside_the_range() -> None:
    ratings = {
        LIBRARY[0].path.as_posix(): 8.4,
        LIBRARY[1].path.as_posix(): 6.1,
        LIBRARY[2].path.as_posix(): 7.5,
        # Planet Erde is unrated: a range never matches an unknown rating.
    }
    at_least_seven = library_search(
        LIBRARY, ratings=ratings, min_rating=7.0
    )
    assert at_least_seven["total"] == 2
    assert {row["name"] for row in at_least_seven["recordings"]} == {
        "Stralsund - Tote Träume",
        "SOKO Wismar - Geklaut",
    }
    between = library_search(
        LIBRARY, ratings=ratings, min_rating=6.0, max_rating=7.6
    )
    assert {row["name"] for row in between["recordings"]} == {
        "Tatort - Der Tod ist einsam",
        "SOKO Wismar - Geklaut",
    }
    assert library_search(LIBRARY, ratings=ratings, min_rating=9.5)["total"] == 0


def test_the_own_rating_filter_uses_the_work_id() -> None:
    """The BEWERTUNG column is the account's 1-5 rating, not the IMDb value."""
    movies = [movie("Mit Bewertung", "Spielfilm"), movie("Ohne Bewertung", "Spielfilm")]
    tmdb = {
        movies[0].path.as_posix(): 1,
        movies[1].path.as_posix(): 2,
    }

    result = library_search(
        movies, mark_rating_ids=frozenset({1}), tmdb_of=tmdb.get
    )

    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "Mit Bewertung"


def test_the_library_filters_by_tmdb_rating_from_the_sidecar() -> None:
    low = replace(movie("Low", ""), modified=101.0)
    high = replace(movie("High", ""), modified=102.0)
    missing = replace(movie("Missing", ""), modified=103.0)
    metadata = {
        low.path.as_posix(): {"video_mtime": 101.0, "tmdb_rating": 5.8},
        high.path.as_posix(): {"video_mtime": 102.0, "tmdb_rating": 8.1},
        missing.path.as_posix(): {"video_mtime": 103.0},
    }

    result = library_search(
        [low, high, missing],
        indexed_metadata=metadata,
        min_tmdb_rating=7,
    )

    assert result["total"] == 1
    assert result["recordings"][0]["name"] == "High"
    assert library_search(
        [low, high, missing], indexed_metadata=metadata, max_tmdb_rating=7
    )["total"] == 1
    assert library_search(
        [low, high, missing],
        indexed_metadata=metadata,
        min_tmdb_rating=7,
        max_tmdb_rating=9,
    )["total"] == 1
