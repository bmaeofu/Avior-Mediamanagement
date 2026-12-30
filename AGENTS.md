# Project Rules

## Working agreement

- Implement exactly what was asked. Do not add own ideas, adjacent improvements, or
  refactors "while here": propose the idea first, wait for approval, then build.
- Read the documentation that covers the area (README sections, this file, and
  docs/) before implementing. Where the request contradicts the documentation,
  stop and report the contradiction. Do not silently choose one side.
- Document every behaviour change in the same commit: the READMEs describe what
  the code does, so a change without its documentation is incomplete.
- Check the real data (files, logs, database rows) before claiming a cause. A
  measured number beats a plausible explanation.

## Tests: only what this change needs

Every test run costs the operator time and money. Run the smallest check that
exercises the changed behaviour, and nothing else. This rule overrides any habit
of "running the suite" after a change.

- Changed one payload field, endpoint answer, label, or column? Run the single
  test asserting it:
  `.venv/Scripts/python.exe -m pytest -q tests/<file>.py -k "<test name>"`.
  Not the whole file, not the suite.
- Changed shared logic (planner, reconcile, matching keys, config validation,
  auth)? Run the files that cover that logic. The full suite only when the blast
  radius is genuinely unclear, and then ask first.
- Frontend change? `npx vue-tsc --noEmit` and one `npm run build`, then the
  browser check that fits its size:
  - Small (a text, a label, a single column): open the affected page once for the
    visual proof; no second instance, no repeated screenshots of the same state.
  - Larger (layout, a new view, a shared component, shared styles, a user flow):
    use the project skill `ux-testing-and-visual-verification`
    (`.claude/skills/ux-testing-and-visual-verification/SKILL.md`), limited to
    the affected pages and states. After a fix, repeat only the checks that
    failed or that the fix touches.
  - Where the skill allows wide tables to scroll sideways, this project does not:
    table rows fit the page and nothing is cut off.
- Never re-run a check whose output you already have; never run anything "for
  safety"; never reproduce a failure the user already reported - the report is
  the repro.
- A failing check is the answer: report it instead of broadening the run.

The full suite (including `@pytest.mark.slow`) is for a release or a broad
refactor that touches many areas, not for a normal change.

## Avior-Go log matches and the quality actions

Avior-Go searches `log_include` and `log_exclude` only in the file's own
recording log. It skips the region from `Module Results:` up to `Encoder Info:`,
since that block is Avior-Go's verdict about the file and repeats the term that
decided the previous run; matching there would refresh every processed file
forever. `Encoder Info:` stays searchable: its `Parameters:` line names the
encode that produced the file. Avior-Go runs LogMatchModule in `Mode: include`
(its own config.json): an include match wins over an exclude match, and an
exclude-only match keeps the file. ErrorReplace, Resolution, and Audio decide
independently of the exclude list.

The `lower_quality_action` and `higher_quality_action` settings decide what
happens to an airing whose quality differs from the library copy, never a fixed
rule:

| Airing vs library copy | Setting | Result |
| --- | --- | --- |
| Worse | `lower_quality_action = discard` | No timer (Avior-Go would discard the file) |
| Worse | `lower_quality_action = keep` | Timer, recorded once per quality level |
| Better | `higher_quality_action = replace` or `keep` | Timer; the reason names replace or keep |

A sentence that refuses a worse airing "in general" is wrong documentation: the
setting decides.

## Film database in this repository

vendor/movie-db is a plain copy and the only source of the film database: make
changes in this repository and nowhere else. The external repository
bmaeofu/movie-db is retired, so nothing is pushed to it or read from it. Its
data sits in /mnt/user/appdata/avior_mediamanagement/movie-db/, which compose
mounts; the shared media library is the one external resource, and reusing what
its files and logs already say beats writing new code for it.

## UI: every table column is sortable

Every data table in the GUI must sort by any column on a click of its header, in
both directions, with the current direction visible on the header.

- No exceptions for "small" or "derived" columns: error counts, tolerances, and
  lengths sort the same way as names and years.
- Columns without data to sort on are not data columns: the selection checkbox,
  the row-action cell, and a header that only spans an empty cell keep no
  sorting.
- Add each new column together with its sort accessor; a column without one is
  an incomplete change.
- Each table keeps its own sort state, so sorting one list never reorders
  another.
- Numbers sort numerically, text case-insensitively, and missing values sort
  last in ascending order.
