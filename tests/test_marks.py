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
        "name:tödlichefamilien"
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
    assert keys == ["name:mordenimnordeneinsargfürzwei"] * 2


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


def test_episode_markers_are_removed_from_series_plus_episode_name(tmp_path: Path) -> None:
    titles = (
        "Kommissar Freytag (18_39)",
        "Kommissar Freytag (18/39)",
        "Kommissar Freytag (S18_E39)",
    )
    keys = []
    for index, title in enumerate(titles):
        path = tmp_path / f"Kommissar Freytag {index}.mkv"
        path.write_bytes(b"")
        path.with_suffix(".txt").write_text(
            f"[General]\nVersion=1.1\n\n[0]\nTitle={title}\nInfo=Achtung Reifenstecher!\n",
            encoding="utf-8",
        )
        keys.append(mark_candidates(path)[0])
    assert keys == ["name:kommissarfreytagachtungreifenstecher"] * 3


def test_a_keep_list_series_keeps_its_episode_number(tmp_path: Path) -> None:
    """Smeilingen's episode names repeat; its number is part of the identity."""
    path = tmp_path / "Smeilingen (2_6) - Ein Dorf wie Du und ich.mkv"
    path.write_bytes(b"")
    path.with_suffix(".txt").write_text(
        "[General]\nVersion=1.1\n\n[0]\n"
        "Title=Smeilingen (2_6)\nInfo=Ein Dorf wie Du und ich\n",
        encoding="utf-8",
    )
    assert mark_candidates(path)[0] == (
        "name:smeilingen26eindorfwieduundich"
    )


def test_a_broken_nfo_lookup_cannot_break_a_search(tmp_path: Path, monkeypatch) -> None:
    """A sidecar is optional metadata; a bad one must not 500 the library list."""
    from avior_mediamanagement import marks

    class Broken:
        def search(self, _text: str):
            raise TypeError("bad sidecar")

    monkeypatch.setattr(marks, "_TMDB_ID", Broken())
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"")
    assert marks.mark_candidates(path)[0] == "name:film"


def test_a_scraped_nfo_id_is_the_first_key(tmp_path: Path) -> None:
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"")
    path.with_suffix(".nfo").write_text(
        '<movie><uniqueid type="tmdb">852148</uniqueid></movie>', encoding="utf-8"
    )
    assert mark_candidates(path)[0] == "tmdb:852148"

def test_a_rewritten_nfo_invalidates_the_cached_tmdb_id(tmp_path: Path) -> None:
    import os

    path = tmp_path / "Film.mkv"
    path.write_bytes(b"")
    nfo = path.with_suffix(".nfo")
    nfo.write_text(
        '<movie><uniqueid type="tmdb">852148</uniqueid></movie>', encoding="utf-8"
    )
    assert mark_candidates(path)[0] == "tmdb:852148"

    nfo.write_text(
        '<movie><uniqueid type="tmdb">603692</uniqueid></movie>', encoding="utf-8"
    )
    stamp = nfo.stat().st_mtime + 2
    os.utime(nfo, (stamp, stamp))
    assert mark_candidates(path)[0] == "tmdb:603692"

def test_known_sidecar_values_need_no_file_reads(tmp_path: Path) -> None:
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"")

    keys = mark_candidates(
        path,
        tmdb_id="852148",
        tmdb_known=True,
        sidecar_title="Der Film",
        sidecar_series="Die Serie",
        sidecar_known=True,
        info_line="Krimi",
    )

    assert keys[0] == "tmdb:852148"
    assert any(key.startswith("name:") for key in keys)
