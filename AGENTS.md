# Project Rules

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
