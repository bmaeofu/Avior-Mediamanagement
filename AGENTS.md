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
