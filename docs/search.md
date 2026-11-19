# Search syntax

The search fields of the media library and of the overview cross-search follow
Everything's syntax wherever the index can answer it. The same string is used by
the assistant's library tool, so a query written here works there as well.

Everything is case-insensitive: `wilsberg` and `WILSBERG` find the same rows.

## The options

| Syntax | Meaning | Example |
| --- | --- | --- |
| `word` | The recording name contains the fragment. Several words must **all** match. | `in aller freundschaft` |
| `"..."` | The quoted text is one term with spaces in it. | `"in aller freundschaft (1150)"` |
| `a\|b` | Either side matches. Spaces around the bar are allowed. | `wilsberg\|rosenheim`, `wilsberg \| rosenheim` |
| `!term` | The recording must **not** match the term. | `wilsberg !48` |
| `*` | Matches zero or more characters, but not a path separator. A wildcard pattern matches the whole name. | `Z*`, `*spessart*`, `*Z` |
| `**` | Matches zero or more characters, including path separators. | `path:/media/**/Z*` |
| `?` | Matches exactly one character, but not a path separator. | `?atros*`, `11?0` |
| `*.ext` | The file ends with `.ext` (Everything's shorthand). | `*.mp4` |
| `ext:name` | The file ends with `.name`. Several with `;` or `\|`. | `ext:mp4`, `ext:jpg;png`, `ext:mp4\|mkv` |
| `path:text` | The full path contains the text. | `path:transcoded`, `path:FilmeHD` |
| `dm:window` | The file changed inside the window. | `dm:7d`, `dm:today`, `dm:2026`, `dm:2026-10`, `dm:2026-10-21` |
| `series:yes` | Has a configured episode marker, or shares its title head with at least two other library entries. | `series:yes` |

A field term can be negated like any other: `!ext:mp4` lists everything that is
not an MP4, `!path:transcoded wilsberg` lists the Wilsberg recordings outside the
transcoded folders.
The series filter can be negated too: `!series:yes` lists entries without an episode marker and without three entries sharing that title head.

`dm:` takes

| Value | Window |
| --- | --- |
| `dm:7d` | the last 7 days (any number of days) |
| `dm:today` | today, local time |
| `dm:2026` | the year 2026 |
| `dm:2026-10` | October 2026 |
| `dm:2026-10-21` | that day |

## Where the options apply

| List | Fields it can answer |
| --- | --- |
| Media library, overview cross-search | name, path, extension, file time, `series:yes` |
| Timer list, timer plan | name only (they carry no path and no file time) |

A term the list cannot answer is ignored rather than silently matching
everything: on the timer lists `path:`, `ext:` and `dm:` change nothing.

## Examples

| Query | Answer |
| --- | --- |
| `in aller freundschaft` | every episode of the series |
| `in aller freundschaft (115*` | the episodes from 1150 on |
| `"in aller freundschaft (1150)"` | exactly that episode |
| `wilsberg ext:mkv` | the Wilsberg recordings stored as MKV |
| `*.mp4` | every MP4 in the index |
| `ext:mp4\|mkv !in aller` | MP4 and MKV recordings, except the series |
| `tatort* !trailer` | Tatort recordings, without trailers |
| `path:transcoded wilsberg` | Wilsberg copies inside the transcoded folders |
| `dm:7d` | everything recorded or changed in the last week |
| `series:yes` | Every entry with an episode marker, plus entries whose title head occurs at least three times in the indexed library. |
| `!series:yes` | Entries that satisfy neither series condition. |
| `dm:today ext:mkv` | today's MKV files |

Measured on a library of 67,866 recordings: `ext:mp4` 693, `ext:mp4|mkv` 68,411,
`wilsberg` 91, `wilsberg ext:mkv` 89, `dm:7d` 840, `path:transcoded` 1,631.

## What Everything has and this does not

`regex:`, `content:`, `size:`, `date:`, `dm:` alternatives such as `datemodified:`,
grouping operators, and the `folder:` / `file:` split are not implemented. An unknown `dm:` value is reported
back in the answer (`ignored_terms`), so an empty result says why instead of
looking like "nothing found".

## Ordering a list

Name, year and the episode counter are ordered by the index itself, across every
match. Length, resolution, audio, errors and the recording date are not in the
index: they come from the `.log` beside each file. The service therefore reads
those logs for the match set and pages the real order while the set fits the
window it may read: **at least 200 hits, and as many as the requested row count**
(capped at 1000), because asking for 500 rows is the operator accepting 500 log
reads. Above that it returns the name-ordered page and the table sorts what it
received. The response says which happened (`sort_applied`, `sort_limited`,
`sort_cap`) and the view states it above the table, so a page that is not
globally ordered does not look like one that is.

Names are collated the same way on both sides (`Ü` at `U`, `ß` as `ss`), so the
page the server picks and the order the table shows agree.
