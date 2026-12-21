"""The canonical genre vocabulary and its parsers."""

from avior_mediamanagement.content_genres import (
    BUCKET_TO_CANONICAL,
    CANONICAL_GENRES,
    canonical_from_raw,
    first_for_sort,
    genre_options,
    stored_from_values,
    values_from_stored,
)


def test_raw_values_map_onto_the_canonical_list() -> None:
    assert canonical_from_raw(["Comedy", "Romance", "Sci-Fi & Fantasy"]) == [
        "Komödie",
        "Liebesfilm",
        "Science Fiction",
        "Fantasy",
    ]


def test_canonical_values_pass_through_and_dedupe_in_order() -> None:
    assert canonical_from_raw(["Drama", "Drama", "Krimi", "Komödie"]) == [
        "Drama",
        "Krimi",
        "Komödie",
    ]


def test_unknown_values_are_dropped() -> None:
    assert canonical_from_raw(["Neuverfilmung", ""]) == []


def test_stored_round_trip_preserves_the_list() -> None:
    values = ["Drama", "Liebesfilm"]
    assert values_from_stored(stored_from_values(values)) == values


def test_values_from_stored_tolerates_garbage() -> None:
    assert values_from_stored(None) == []
    assert values_from_stored("") == []
    assert values_from_stored('["Drama"]') == ["Drama"]


def test_first_for_sort_uses_the_first_canonical_value() -> None:
    assert first_for_sort(["Drama", "Krimi"]) == "Drama"
    assert first_for_sort([]) is None


def test_path_buckets_map_to_clear_genres_only() -> None:
    assert BUCKET_TO_CANONICAL == {
        "krimi": "Krimi",
        "doku": "Dokumentarfilm",
        "musik": "Musik",
        "unterhaltung": "Unterhaltung",
    }
    assert "spielfilm" not in BUCKET_TO_CANONICAL
    assert "serie" not in BUCKET_TO_CANONICAL


def test_the_vocabulary_is_the_canonical_list() -> None:
    assert CANONICAL_GENRES == (
        "Drama",
        "Komödie",
        "Liebesfilm",
        "Thriller",
        "Krimi",
        "Action",
        "Abenteuer",
        "Mystery",
        "Historie",
        "Fantasy",
        "Horror",
        "Science Fiction",
        "Kriegsfilm",
        "Western",
        "Musik",
        "Animation",
        "Dokumentarfilm",
        "TV-Film",
        "Familie",
        "Unterhaltung",
        "Sport",
        "Kinder",
        "Bühne",
    )

def test_genre_options_are_complete_sorted_and_unique() -> None:
    """The filter offers the whole canonical vocabulary, not just stored data."""
    options = genre_options()
    assert options == sorted(CANONICAL_GENRES)
    assert len(options) == 23
    assert len(set(options)) == len(options)
    assert "Science Fiction" in options
    assert "Bühne" in options
