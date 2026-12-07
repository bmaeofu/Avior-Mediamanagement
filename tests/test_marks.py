"""A work has one mark key, whatever the file was called."""

from __future__ import annotations

from pathlib import Path

from avior_mediamanagement.marks import mark_candidates


def test_pool_recording_and_library_copy_share_the_first_key(tmp_path: Path) -> None:
    pool = tmp_path / (
        "Hildegard Knef - Ich will alles_2026-12-06-10-54-00-3Sat HD (AC3,deu).ts"
    )
    library = tmp_path / "Hildegard Knef - Ich will alles.mkv"

    pool_keys = mark_candidates(pool)
    library_keys = mark_candidates(library)

    assert pool_keys[0] == library_keys[0] == "name:hildegardknefichwillalles"
    # The old spelling stays as a secondary key so existing rows are found.
    assert "name:hildegardknefichwillalles202612061054003sathdac3deu" in pool_keys


def test_quality_suffix_and_strip_patterns_do_not_split_the_key(tmp_path: Path) -> None:
    plain = tmp_path / "Watzmann ermittelt (52) - Tödliche Familien.mkv"
    tier = tmp_path / "Watzmann ermittelt (52) - Tödliche Familien (720p, 5.1).mkv"

    assert mark_candidates(plain) == mark_candidates(tier)
    assert mark_candidates(plain, [r"watzmann\s*ermittelt\s*"])[0] == (
        "name:52tödlichefamilien"
    )


def test_sidecar_title_holds_the_key_when_the_filename_changes(tmp_path: Path) -> None:
    sidecar = (
        "[General]\nVersion=1.1\n\n[0]\n"
        "Title=Hildegard Knef - Ich will alles\n"
        "Info=Film von Luzia Schmid\n"
    )
    original = tmp_path / "Hildegard Knef - Ich will alles.mkv"
    renamed = tmp_path / "Hildegard Knef - Ich will alles (Neu).mkv"
    for path in (original, renamed):
        path.write_bytes(b"")
        path.with_suffix(".txt").write_text(sidecar, encoding="utf-8")

    assert mark_candidates(original)[0] == mark_candidates(renamed)[0]
    assert mark_candidates(original)[0] == (
        "name:hildegardknefichwillallesfilmvonluziaschmid"
    )


def test_a_semantic_prefix_removed_by_deduplication_keeps_the_key(tmp_path: Path) -> None:
    """Heiter bis tödlich is a prefix, not part of the work's identity."""
    names = (
        "Heiter bis tödlich Morden im Norden (15) - Ein Sarg für zwei.mkv",
        "Morden im Norden (15) - Ein Sarg für zwei.mkv",
    )
    titles = ("Heiter bis tödlich: Morden im Norden (15)", "Morden im Norden (15)")
    patterns = (r"^heiter\s+bis\s+t[oö]dlich",)
    keys = []
    for name, title in zip(names, titles):
        path = tmp_path / name
        path.write_bytes(b"")
        path.with_suffix(".txt").write_text(
            f"[General]\nVersion=1.1\n\n[0]\nTitle={title}\nInfo=Ein Sarg für zwei\n",
            encoding="utf-8",
        )
        keys.append(mark_candidates(path, patterns)[0])
    assert keys == ["name:mordenimnorden15einsargfürzwei"] * 2


def test_the_series_field_wins_over_an_episode_marker_in_the_title(tmp_path: Path) -> None:
    sidecars = (
        "[General]\nVersion=1.1\n\n[0]\n"
        "Title=Seaside Hotel (S08/E05)\nSeries=Seaside Hotel\nInfo=Die See-Mine\n",
        "[General]\nVersion=1.1\n\n[0]\n"
        "Title=Seaside Hotel\nSeries=Seaside Hotel\nInfo=Die See-Mine\n",
    )
    keys = []
    for index, sidecar in enumerate(sidecars):
        path = tmp_path / f"Seaside Hotel {index}.mkv"
        path.write_bytes(b"")
        path.with_suffix(".txt").write_text(sidecar, encoding="utf-8")
        keys.append(mark_candidates(path)[0])
    assert keys == ["name:seasidehoteldieseemine"] * 2


def test_absolute_episode_of_total_keeps_its_own_identity(tmp_path: Path) -> None:
    """(18_39) is episode 18 of 39, not season 18 episode 39."""
    keys = []
    for index, title in enumerate(("Kommissar Freytag (18_39)", "Kommissar Freytag (18/39)")):
        path = tmp_path / f"Kommissar Freytag {index}.mkv"
        path.write_bytes(b"")
        path.with_suffix(".txt").write_text(
            f"[General]\nVersion=1.1\n\n[0]\nTitle={title}\nInfo=Achtung Reifenstecher!\n",
            encoding="utf-8",
        )
        keys.append(mark_candidates(path)[0])
    assert keys == ["name:kommissarfreytage1839achtungreifenstecher"] * 2


def test_season_episode_is_not_the_absolute_episode_of_total(tmp_path: Path) -> None:
    path = tmp_path / "Kommissar Freytag (S18_E39).mkv"
    path.write_bytes(b"")
    path.with_suffix(".txt").write_text(
        "[General]\nVersion=1.1\n\n[0]\n"
        "Title=Kommissar Freytag (S18_E39)\nInfo=Achtung Reifenstecher!\n",
        encoding="utf-8",
    )
    assert mark_candidates(path)[0] == (
        "name:kommissarfreytags18e39achtungreifenstecher"
    )
