# Avior-Go file-name formation

The planner has to know the name Avior-Go will give a recording **before** it exists:
the plan compares an airing with the library by that name, and the pool scans compare a
leftover pool file with the library. A wrong model silently plans a duplicate or claims a
copy is missing. This document is the reference for the rules; the code is a port of them.

Sources of truth:

| Step | Avior-Go (Go) | This app (Python) |
|---|---|---|
| Title and Info from the recorder's `.txt` | `media.File` (`media/media.go`), filled from the job | `txt_info_line_and_year` / the sidecar reader |
| Exclusion cleanup | `media.File.trimName` (`media/media.go:484`) | `clean_avior_name`, `clean_avior_subtitle` in `avior_filename.py` |
| Illegal characters | `tools.RemoveIllegalChars` (`tools/tools.go:38`) | `_remove_illegal_chars` in `avior_filename.py` |
| Assembled name | `media.File.OutName` (`media/media.go:182`) | `build_avior_output_name` |
| Quality suffix | `media.QualitySuffixFor`, `worker.keepBothFor` (`worker/worker.go:763`) | `quality_tier_index` understands the suffix |
| Year on collision | `worker.appendReleaseYear` (`worker/worker.go:937`), `worker.decideDuplicateIdentity` (`worker/worker.go:851`) | `_split_movie_key`, `movie_year`, the year step in `library_candidates` |
| Comparison key | `media.DuplicateNameKey` / `DuplicateKeyFor` (`media/media.go:222`) | `duplicate_key` in `library.py` |

## 1. The base name: Title and Info

```
name = Title
subtitle = Info            # e.g. "Spielfilm Deutschland 2024", "Irland/Frankreich 2023"
```

The app reads the same two lines from the `.txt` a recording carries (`Title=`, `Info=`),
and from the EPG for a planned airing (`event.title`, the Info line built from the event).

## 2. `NameExclude` removes a prefix

For every configured term contained in the name, longest first, everything **up to and
including** that term is cut (`strings.Index` → `name[idx+len(term):]`). The rest of the
name stays. `"Dokumentarfilm im Ersten - Die Nordsee"` becomes `"Die Nordsee"` when that
term is configured.

## 3. `SubExclude` truncates the subtitle

For every configured term contained in the subtitle, longest first, the subtitle is cut
**at the term's position** (`subtitle[:idx]`) — the term and everything after it disappear.
When the cut leaves a trailing `-`, it is removed. Several terms can cut in sequence.

### When a country may end a name

A country at the end is correct when it is **what remains of the Info line after the cuts** —
whether the Info is only the country or starts with it:

```
Title=Leben zwischen Land und Meer
Info=Irland                          -> "… - Irland"   (nothing matches, nothing cut)
Info=Irland Irland/Frankreich 2024   -> "… - Irland"   (see below)
```

The second case, step by step (longest matching term first, every cut keeps the prefix):

```
"Irland Irland/Frankreich 2024"
  term "Frankreich 20" at 14  -> "Irland Irland/"
  term "Irland/"        at 7  -> "Irland"          correct
```

Wrong is only a remainder that is not the intended subtitle — a fragment of a longer Info:

```
Title=Irlands Küsten, Leben zwischen Land und Meer
Info=Irland/Frankreich 2023
  formerly: term "Frankreich 20" at 7 -> "Irland/" -> "Irland_"   (wrong)
  today:    term "Irland/"       at 0 -> ""                        (correct)
```

This is why the live list holds the combined variants (`Irland/`, `Irland 19`, `Irland 20`,
`Irland_`) and never the bare `Irland`: a bare term would also cut the legitimate prefix
case (it matches at index 0 of `Irland Irland/...`) and empty the whole subtitle.

## 4. Illegal characters

| Character | Result |
|---|---|
| `\` `<` `>` `|` | space |
| `:` `?` `*` `"` | removed |
| `/` | `_` |
| leading/trailing spaces | trimmed |

`"Irland/"` therefore becomes `"Irland_"` — the trailing underscore is not a naming
convention, it is the sanitised remnant of the cut.

## 5. Assembly

```
OutName = Name
        + (" - " + Subtitle) if Subtitle != ""
        + (" (" + QualitySuffix + ")") if QualitySuffix != ""
```

The extension comes from the Linux-side config (`Local.Ext`, `.mkv`).

## 6. Year suffix — only for a real collision

When duplicate detection finds an existing file with the same normalised name (see §7) but
the descriptions prove **different content**, the new recording is renamed with its release
year in parentheses:

```
Name - Subtitle (YYYY)        # subtitle present
Name (YYYY)                   # no subtitle left
```

Sources for the year, in order: the subtitle, `Info=`, the description's meta segment, the
recorder log's `Timer Name`/meta line. A name that already ends in `(YYYY)` is never
suffixed twice (`media.HasYearSuffix`). Same content → the original name stays.

In the library this is visible, measured 2026-12-02 on 69,462 files: **201** names end in
` (YYYY)`.

### How a collision is decided — same work or a different film

A name collision is only a *candidate*. The identity is settled in this order
(`worker/worker.go`: `findDuplicateYear`, `decideDuplicateIdentity`,
`compareDescriptions`):

1. **Year gate.** Only when `Local.YearAwareDupes` is on and the new name does not
   already end in ` (YYYY)`. The new recording's year comes from the subtitle, then
   `Info=`, then the description's meta segment, then the recorder log; the existing
   copy's year from its file-name suffix first, then its own metadata.
   - Both years known and **equal** → same work, no further identity check; the
     quality modules decide what happens to the duplicate.
2. **Description comparison** — mandatory when the years differ or either is unknown.
   The new recording is not treated as the same work by default.
   - `DescriptionsEquivalent`: both descriptions are normalised (dates and years
     removed, lowercase, only letters/digits and umlauts, whitespace collapsed) and
     compared for **exact equality**. Equal and non-empty → same content, score 1.
   - Otherwise the LLM adapter runs: `AVIOR_LLM_ADAPTER` (a Python script, JSON on
     stdin) returns a score. The threshold is the Avior DB field
     `description_similarity_threshold` (default **0.79**); the result counts as the
     same content only when `score > threshold` (strict).
3. **Missing description** on either side → the job aborts; nothing is moved and no
   suffix is guessed.
4. **Outcome.** Same content → the name stays; the existing file is the duplicate and
   the quality modules run. Different content → the new file is renamed to
   `Name (YYYY)` (`Name - Subtitle (YYYY)` when a subtitle exists) and is then compared
   only with files of that new name. Without a year the job aborts instead of renaming.

This app does not run the LLM: it *predicts* names and matches them. Its identity is
the name plus the release year (`movie_year`: ` (YYYY)` suffix first, then the `.txt`;
a missing year is accepted). That is why the planner looks up the bare name first and
only then the `Name (YYYY)` form — exactly the order the year gate above produces.

## 7. Quality suffix — only when both versions are kept

`worker.keepBothFor` returns true only for the resolution and audio modules, and only when
the matching quality action says "keep": `lower_quality_action = keep` for the discarded
new copy (`DISC`) and `higher_quality_action = keep` for the replaced new copy (`REPL`).
Then the new file is named:

```
Name - Subtitle (720p, STEREO)
```

`QualitySuffixFor` = vertical resolution (`1280x720` → `720p`) + audio label
(`STEREO`, `5.1`, `MULTI`); unknown parts are omitted. Measured: **133** library names
carry such a suffix. The app recognises them through `quality_tier_index` (regex
`(sd|hd|uhd|4k|\d{3,4}[pi])(, label)?` at the end).

## 8. Comparison key: punctuation never matters

`DuplicateKeyFor` removes the configured strip patterns from the stem and then keeps only
lowercase letters and digits (`DuplicateNameKey`). Spaces, hyphens, underscores, commas and
dots all drop out. `"Terra X - Mars"` and `"Mars"` can match when the strip pattern removes
the framing. The app mirrors this in `duplicate_key` / `normalize_title`.

This is why "strip hyphens and underscores" is never the fix for a missing match: they are
already gone. A mismatch is always a difference in the remaining letters — a suffix that
one side has and the other does not.

## 9. Worked example: the pool file and its library copy

Pool (raw recorder name, no Avior naming yet):

```
Irlands Küsten, Leben zwischen Land und Meer_2026-12-01-08-53-00-arte HD (deu).ts
```

Library (named by Avior-Go, before `Irland` was in `sub_exclude`):

```
Irlands Küsten, Leben zwischen Land und Meer - Irland_.mkv
```

That suffix is not a legitimate country: it is the fragment `Irland/` left by the cut and
sanitised to `Irland_`. At rename time the list had no `Irland/` entry, so the longest match
was `Frankreich 20` at index 7.

With that list the builder reproduces the stored name exactly:

```
build_avior_output_name(
    "Irlands Küsten, Leben zwischen Land und Meer",
    "Irland/Frankreich 2024",        # pool .txt Info=
    subtitle_excludes=list_of_that_time,
) == "Irlands Küsten, Leben zwischen Land und Meer - Irland_"
```

With today's list the same call returns the bare title, because `Irland/` cuts at index 0.
The stored name keeps the old suffix (files are not renamed retroactively), so the pool
comparison does not find it any more.

Measured on the live index and the real pool folder `TooManyErrors`:
`… - Irland_Frankreich 2024` matches nothing (the empty-list failure mode); with the list of
that time all four recordings matched, the Irlands one with verdict `equal`; with today's
list three match and the Irlands file does not. The name comparison fails while the file
exists exactly when the lists the scan used are not the lists the file was named with. The
year difference (2024 in the pool sidecar, 2023 in the library sidecar) never enters the
name: the cut removes it.

## 10. Limits worth knowing

- The name is a function of the **current** exclusion lists. A suffix that remains in a
  file name (`Vorstadtweiber - Österreich_.mkv`) is a naming error from an incomplete list
  at rename time, not a rule: the builder with today's list returns only `Vorstadtweiber`.
  Such files are not renamed retroactively, so the stored names keep the defect.
- Measured 2026-12-03 against the live index: **587** library names end in a suffix whose
  start is a current `sub_exclude` term (`Serie`, `Frankreich_`, `Großbritannien 2020`, ...).
  Every new entry in the list therefore widens the gap between the predicted name of a new
  recording and the stored name of the old copy. Adding `Irland` turned
  `Irlands Küsten, … - Irland_.mkv` into a name the builder no longer predicts (the
  TooManyErrors row lost its `equal` verdict again), so a comparison that relies on the full
  name alone cannot find copies renamed under an older list.
- The year suffix depends on collision detection (an existing same-name file with a
  different description). A film that never collided has no `(YYYY)` in its name even
  though its year is known.
- The quality suffix depends on the two quality actions at rename time. Files written when
  both copies were kept keep the suffix; changing the actions later does not rename them.

## 11. Reproducing a name from the live data

```python
from avior_mediamanagement.avior import AviorMongoRepository
from avior_mediamanagement.avior_filename import build_avior_output_name

repo = AviorMongoRepository("mongodb://192.168.178.75:27017", database="Avior")
name_excludes, subtitle_excludes = repo.get_filename_exclusions()
repo.close()

build_avior_output_name(
    title, info_line,
    name_excludes=name_excludes,
    subtitle_excludes=subtitle_excludes,
)
```

If the result differs from a library stem, compare which exclusion terms match the subtitle
first (§3); the difference is almost always a term that one side of the comparison did not
have when the file was renamed.
