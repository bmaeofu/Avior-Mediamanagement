

def test_name_exclusions_remove_the_matched_prefix_before_sanitizing() -> None:
    from avior_mediamanagement.avior_filename import clean_avior_name
    assert clean_avior_name("FSK 12 Ach Egon", ["FSK", "FSK 12"]) == "Ach Egon"


def test_subtitle_exclusions_cut_the_suffix_and_remove_a_trailing_hyphen() -> None:
    from avior_mediamanagement.avior_filename import clean_avior_subtitle
    assert clean_avior_subtitle("Spielfilm Deutschland 1961 - Trailer", ["Trailer"]) == "Spielfilm Deutschland 1961"


def test_output_name_uses_avior_title_separator_after_subtitle_trimming() -> None:
    from avior_mediamanagement.avior_filename import build_avior_output_name
    assert build_avior_output_name(
        "Ach Egon",
        "Spielfilm Deutschland 1961 - Trailer",
        name_excludes=(),
        subtitle_excludes=("Trailer",),
    ) == "Ach Egon - Spielfilm Deutschland 1961"


def test_illegal_filename_characters_follow_avior_replacements() -> None:
    from avior_mediamanagement.avior_filename import clean_avior_subtitle
    assert clean_avior_subtitle('A/B: C?D*"E|F<G>') == "A_B CDE F G"
