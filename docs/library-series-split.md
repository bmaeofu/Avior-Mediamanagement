# Library series folders: cleanup plan

**Status: applied on 2026-12-05.** The 403 recordings and their sidecars were moved over SMB
inside the `media` user share: 1,273 files in total (403 `.mkv`, 870 `.log`/`.txt`/`.batch.log`),
0 errors, no collisions. Every target folder matches its expected count; the rollback log is
`library-series-split-done.csv`.

Follow-up the same day: the already-separate Agatha series were split too - Poirot 126,
Marple 23, Hjerson 4 and one one-off into `Agatha Christie - Poirot`, `- Marple`, `- Hjerson`,
`- Einzelfilme` (521 files including sidecars; rollback in `agatha-poirot-marple-done.csv`). The
old `Agatha Christie` folder now holds only `.actors` and `log.txt`.

Follow-up on 2026-12-06: the `SOKO` shelf was split by the same method - 1,681 recordings and
their sidecars (5,869 files) into twelve series folders plus one one-off folder, 0 errors and no
collisions (rollback in `soko-split-done.csv`). The old `SOKO` folder now holds only the global
`log.txt`; four orphaned `.batch.log` files without a recording moved to `SOKO Wismar`. Details
and counts below.

Still in the source folders: `Heiter bis tödlich` 20 mkv (Fuchs und Gans, München 7),
`The Killing` 56, `Ägypten` 6 "Ägyptens ..." recordings; `Miss Fishers` and `Es war einmal` are
empty except for a stray `log.txt`. A library rescan is required before the app sees the new
paths. Source: `state/library-index.json`
(69,562 recordings) and `state/library-metadata.sqlite` of the live instance. The method and the
execution steps are in this file; the concrete per-file moves are in `library-series-split.csv`
(403 rows, workspace root, not committed).

## Why a cleanup is needed

The series recognition reads two inputs: the file's folder and the sidecar's `series_name` from
the film database. A folder is only taken as the series when its name ends at a word boundary and
the sidecar does not name a more specific series. That covers "SOKO Köln", "Agatha Christies
Poirot" and "Der Bozen-Krimi: Wer ohne Spuren geht" correctly.

What no rule can decide: a folder that is merely a **shelf**. All of these look identical to the
code:

```
Der Bozen-Krimi: Wer ohne Spuren geht      folder + ":" + episode title   -> one series
Agatha Christie - Mörderische Spiele (19)  folder + " - " + series name   -> another series
Agatha Christie - The Queen of Crime       folder + " - " + film title    -> a single film
```

The plan therefore uses the sidecar names as evidence and moves only where they name **distinct
series**. A shelf folder that mixes such series is split; a folder that holds one series with
episode titles stays untouched.

## Must split (403 files)

| Folder | Files under the folder name | Move to | Files |
|---|---|---|---|
| `/media/tv/KrimiHD/Agatha Christie` | 76 | `Agatha Christie - Mörderische Spiele` (incl. "Die 70er") | 55 |
| | | `Agatha Christie - Kleine Morde` | 11 |
| | | `Agatha Christie - Partners in Crime` | 3 |
| | | `Agatha Christie - Dokumentationen` (one-off docs) | 7 |
| `/media/tv/KrimiHD/Heiter bis tödlich` | 140 | `Heiter bis tödlich - Hauptstadtrevier` | 34 |
| | | `Heiter bis tödlich - Alles Klara` | 28 |
| | | `Heiter bis tödlich - Koslowski & Haferkamp` | 14 |
| | | `Heiter bis tödlich - Fuchs und Gans` | 11 |
| | | `Heiter bis tödlich - München 7` | 11 |
| | | `Heiter bis tödlich - Morden im Norden` | 10 |
| | | `Heiter bis tödlich - Hubert und Staller` | 9 |
| | | `Heiter bis tödlich - Sonstige` (no sidecar name) | 9 |
| | | `Heiter bis tödlich - Akte Ex` | 6 |
| | | `Heiter bis tödlich - Henker & Richter` | 5 |
| | | `Heiter bis tödlich - Nordisch herb`, `- Wenckes Verbrecher`, `- Monaco 110` | 1 each |
| `/media/tv/SerienHD/Es war einmal` | 75 | `Es war einmal ... der Mensch` | 26 |
| | | `Es war einmal ... der Weltraum` | 25 |
| | | `Es war einmal ... das Leben` | 23 |
| | | `Es war einmal - Dokumentationen` | 1 |
| `/media/tv/DokHD/Ägypten` | 51 | `Ägypten - Schatzkammer der Archäologie` | 30 |
| | | `Ägypten - Welt der Pharaonen` | 8 |
| | | `Ägypten - Ägypten von oben` | 4 |
| | | `Ägypten - Einzelfilme` (one-off docs) | 9 |
| `/media/tv/KrimiHD/Miss Fishers` | 59 | `Miss Fishers mysteriöse Mordfälle` | 38 |
| | | `Miss Fishers neue mysteriöse Mordfälle` | 21 |
| `/media/tv/KrimiHD/The Killing` | 56 (of 58) | `The Killing Kind` (a different series, 2 files) | 2 |

Already separate in the Agatha Christie folder and therefore **not** moved: Poirot 126, Marple 23,
Hjerson 6. Move them into their own folders only if you want the layout tidy.

## No action needed (labels are already correct)

| Folder | Why |
|---|---|
| `/media/tv/KrimiHD/SOKO` (1,681 files) | The sidecars name 12 series plus one crossover special; the folder name labels **0** files. The optional tidiness was applied on 2026-12-06 (see the SOKO section below) — no correctness gain, done for the layout. |
| `/media/tv/SerienHD/Löwenzahn` (491 files) | Already three labels: Löwenzahn 273, Löwenzahn Classics 127, Löwenzähnchen 91. The folder name labels only the main series. |
| `/media/tv/KrimiHD/Kommissar Wisting` (106) | The sidecars name seasons/novels ("Der Atem der Angst", "Der Nachtmann"), not series. The folder is the series — splitting would break it. |
| `/media/tv/DokHD/Gernstl`, `/media/tv/DokHD/Berlin`, most `DokHD` folders | The sidecars are episode titles of one show; a shelf split would create one folder per episode. |
| `/media/tv/KrimiHD/Tatort` (1,043) | One series; "Tatort Antike" and similar are specials. |


## SOKO split (applied 2026-12-06)

The folder was flat: 1,681 recordings (`.mkv`) and 3 sidecar/log files each on average. The
sidecar `Title` names the series; the folder name `SOKO` begins no recording's name. Every
recording moved with its `.mkv`, `.log`, `.txt` and `.batch.log`; target names are the sidecar
titles, so the folder and the app's series label agree.

| Target folder | Recordings | Files |
|---|---:|---:|
| `SOKO Wismar` | 451 | 1,596 |
| `SOKO Stuttgart` | 388 | 1,394 |
| `SOKO Köln` | 178 | 610 |
| `SOKO Wien` | 162 | 546 |
| `SOKO Leipzig` | 142 | 471 |
| `SOKO Potsdam` | 84 | 275 |
| `SOKO München` | 82 | 281 |
| `SOKO Kitzbühel` | 79 | 302 |
| `SOKO Hamburg` | 61 | 203 |
| `SOKO Linz` | 39 | 132 |
| `SOKO 5113` | 13 | 51 |
| `SOKO - Einzelfilme` (the "Der vierte Mann" crossover) | 1 | 4 |
| `SOKOplus Wismar` | 1 | 4 |
| **Total** | **1,681** | **5,869** |

Notes:

- `SOKO 5113` and `SOKO München` stay separate: the sidecars use the old and the new title of the
  same series. Merging them is a naming decision, not a split.
- The crossover special leaves the series catalogue by living in `SOKO - Einzelfilme`, the same
  convention as `Agatha Christie - Einzelfilme`.
- Four `.batch.log` files without a recording (their `.mkv` was removed earlier) moved to
  `SOKO Wismar`; the global `log.txt` stays in the shelf folder.
- Rollback: `soko-split-done.csv` (`source;target`), not committed; the plan is `soko-split.csv`.
- A **library rescan** is required before the app sees the new paths; new recordings written by
  Avior-Go into `SOKO` would recreate the shelf for those files only.

## Execution

1. **Work on the host through the user share**: container paths `/media/tv/...` are
   `/mnt/user/media/tv/...` on the host. Never use `/mnt/disk1`, `/mnt/disk2`, …
2. The app mounts `/media` **read-only**, so it cannot move the files. Move them on the host
   (or with a one-off read-write mount) — the CSV lists `source;target_folder;series;reason` for
   every file.
3. For a safe bulk move: create the target folders first, move file by file, and never overwrite
   (`mv -n`). The plan contains no cross-filesystem targets (same share), so moves are renames.
4. Then **trigger a library scan** (Overview → rescan, or the next cycle). The index and the
   metadata copy are rebuilt; the series catalogue follows.
5. Checks afterwards:
   - Chat: "Bitte liste die 20 neuesten Aufnahmen zu Agatha Christie - Mörderische Spiele" →
     only that series.
   - Media Library → Series: the split series appear separately; the old shelf name disappears
     (it had <2 episodes per work and drops out of the catalogue).
   - Marks and notes survive: they are keyed by work (TMDB id / alias), not by path.

## Caveats

- The plan is a snapshot. After moving and rescanning, rerun the analysis; new recordings can
  recreate a shelf name if Avior-Go writes into the old folder. Check the folder rules of the
  recording side before deciding where new episodes land.
- One-off documentaries are moved into collection folders, not into series. That removes them
  from the series catalogue, which is the intent.
- "Die 70er" is a season branding of "Mörderische Spiele" and goes into its folder; split it
  further only if you consider it a separate series.
