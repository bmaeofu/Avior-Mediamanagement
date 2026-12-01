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

## Tests: fast suite by default, ask before the full suite

Run the fast suite on every change. Together, the fast Python tests and the
frontend tests finish in under 20 seconds and cover core unit logic, rules,
config, planner, reconcile, search, marks, moves, performance caches, essential
auth checks, and UI logic:

```bash
.venv/bin/python -m pytest -m "not slow" -q
```

```bash
cd frontend && npm test
```

The `slow` marker (`@pytest.mark.slow`, registered in pyproject.toml) tags
broader HTTP app lifecycle, OIDC, multi-cycle integration, and retention tests.
Ask the user whether to run the full suite (or the slow suite alone) when making
larger changes across HTTP endpoints, authentication, multi-cycle
reconciliation, or database migrations:

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python -m pytest -m slow -q
```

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
