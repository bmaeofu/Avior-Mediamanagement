# Project Rules

## Working agreement

- Implement exactly what was asked. No own ideas, no adjacent improvements, no
  refactors "while here": propose the idea first, wait for approval, then build.
- Read the documentation that covers the area (README sections, this file,
  `docs/`) **before** implementing. Where the request contradicts it, stop and
  report the contradiction instead of silently choosing one side.
- Document every behaviour change in the same commit: the READMEs describe what
  the code does, so a change without its documentation is an incomplete change.
- Check the real data (files, logs, database rows) before claiming a cause. A
  measured number beats a plausible explanation.

## Avior-Go log matches and the quality actions

`log_include` and `log_exclude` from Avior-Go are searched **only** in the
file's own recording log. The region from `Module Results:` up to
`Encoder Info:` is never searched: it is Avior-Go's verdict about the file and
repeats the term that decided the previous run, so a match there refreshes every
processed file forever. `Encoder Info:` itself stays searchable - its
`Parameters:` line names the encode that produced the file. Avior-Go runs
`LogMatchModule` in `Mode: include` (its own `config.json`): an include match
wins over an exclude match, and an exclude-only match keeps the file.
ErrorReplace, Resolution and Audio decide independently of the exclude list.

What happens to an airing that is worse than the library copy is decided by
`lower_quality_action` / `higher_quality_action`, never by a fixed rule:

- worse + `lower_quality_action = discard` -> no timer (Avior-Go would throw the
  file away)
- worse + `lower_quality_action = keep` -> timer, recorded once per quality level
- better + `higher_quality_action = replace` or `keep` -> timer; the reason names
  which

A sentence that refuses a worse airing "in general" is wrong documentation: the
setting decides.

## The film database lives here

`vendor/movie-db` is a plain copy and the **only** source of the film database:
changes are made in this repository and nowhere else. The external repository
`bmaeofu/movie-db` is retired: nothing is pushed to it or read from it. Its
data sits in `/mnt/user/appdata/avior_mediamanagement/movie-db/`, which compose
mounts; the shared media library is the one external resource, and reusing what
its files and logs already say beats writing new code for it.

## UI: every table column is sortable

Every data table in the GUI must sort by **any** column on a click of its header,
in **both** directions, with the current direction visible on the header.

- No exceptions for "small" or "derived" columns: error counts, tolerances and
  lengths sort the same way as names and years.
- Columns without data to sort on are not columns: the selection checkbox, the
  row-action cell, and a header that only spans an empty cell keep no sorting.
- A new column is added together with its sort accessor; a column without one is
  an incomplete change.
- Each table keeps its own sort state, so sorting one list never reorders another.
- Numbers sort numerically, text case-insensitively, and missing values sort last
  in ascending order.
