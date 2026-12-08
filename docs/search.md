# Search syntax

The search fields in the media library and the overview cross-search follow
Everything's syntax wherever the index can evaluate it. The assistant's library tool
accepts the same query string, so a search written in the UI works in chat as well.

Matching is case-insensitive: `wilsberg` and `WILSBERG` find the same rows.

Umlauts match both common keyboard spellings: `ä`/`ae`, `ö`/`oe`, `ü`/`ue`,
`ß`/`ss`. The title `Süßer` is found by `süßer`, `susser` and `suesser`;
`München` by `münchen`, `munchen` and `muenchen`. The same applies to paths
and wildcard terms. This is search only - file identity and duplicate keys
keep their exact spelling.

## Search options

| Syntax | Meaning | Example |
| --- | --- | --- |
| `word` | The recording name contains the fragment. Multiple words must all match. | `in aller freundschaft` |
| `"..."` | The quoted text is one term with spaces in it. | `"in aller freundschaft (1150)"` |
| `a\|b` | Either side matches. Spaces around the bar are allowed. | `wilsberg\|rosenheim`, `wilsberg \| rosenheim` |
| `!term` | The recording must not match the term. | `wilsberg !48` |
| `*` | Matches zero or more characters, excluding path separators. A wildcard pattern matches the whole name. | `Z*`, `*spessart*`, `*Z` |
| `**` | Matches zero or more characters, including path separators. | `path:/media/**/Z*` |
| `?` | Matches one character, excluding path separators. | `?atros*`, `11?0` |
| `*.ext` | The file ends with `.ext` (Everything's shorthand). | `*.mp4` |
| `ext:name` | The file ends with `.name`. Separate multiple extensions with `;` or `\|`. | `ext:mp4`, `ext:jpg;png`, `ext:mp4\|mkv` |
| `path:text` | The full path contains the text. | `path:transcoded`, `path:FilmeHD` |
| `dm:window` | The file changed inside the window. | `dm:7d`, `dm:today`, `dm:2026`, `dm:2026-10`, `dm:2026-10-21` |
| `series:yes` | Matches entries with a configured episode marker, or entries sharing a title head with at least two other library entries. | `series:yes` |

Any field term can be negated: `!ext:mp4` lists every recording that is not an MP4, and
`!path:transcoded wilsberg` lists Wilsberg recordings outside the transcoded folders.
Negating the series filter with `!series:yes` lists entries that lack an episode marker
and do not share a title head with two other entries.

`dm:` accepts these windows:

| Value | Window |
| --- | --- |
| `dm:7d` | the last 7 days (any number of days) |
| `dm:today` | today, local time |
| `dm:2026` | the year 2026 |
| `dm:2026-10` | October 2026 |
| `dm:2026-10-21` | that day |

## Where the options apply

| List | Fields it can evaluate |
| --- | --- |
| Media library, overview cross-search | name, path, extension, file time, `series:yes` |
| Overview cross-search and the Mediathek tab | channel, topic, title, description, duration; no file paths, ratings, marks or `series:yes` |
| Timer list, timer plan | name only (timers do not have a path or a file time) |

A list ignores any field term it cannot evaluate. On the timer lists, `path:`, `ext:`, and
`dm:` have no effect.

The dedicated Mediathek tab uses its own query grammar, documented in the tab's Help dialog. The Overview cross-search sends its text query to the same proxy and shows the matches in a separate, independently sortable group with identical stream buttons. The Avior proxy maps plain terms, `|`, `!`, `channel:`, `topic:`, `title:` and `description:` into MVW queries and reports `path:`, `dm:`, `ext:` and `series:` as unavailable. Terms are combined with AND; `|` means OR; quoted phrases keep spaces. Negations are applied locally to the returned rows; a `*` is forwarded as text and is not the Everything wildcard here. A `503` means the external index is still building. Each result offers `HD`, `SD` and `LQ` browser streams plus `CC` for subtitles when those URLs exist; the Play button opens the best available stream.

## Examples

| Query | Answer |
| --- | --- |
| `in aller freundschaft` | every episode of the series |
| `in aller freundschaft (115*` | the episodes from 1150 on |
| `"in aller freundschaft (1150)"` | that specific episode |
| `wilsberg ext:mkv` | Wilsberg recordings stored as MKV |
| `*.mp4` | every MP4 in the index |
| `ext:mp4\|mkv !in aller` | MP4 and MKV recordings, excluding the series |
| `tatort* !trailer` | Tatort recordings, without trailers |
| `path:transcoded wilsberg` | Wilsberg copies inside the transcoded folders |
| `dm:7d` | everything recorded or changed in the last week |
| `series:yes` | entries with an episode marker, plus entries whose title head occurs at least three times in the indexed library |
| `!series:yes` | entries that satisfy neither series condition |
| `dm:today ext:mkv` | today's MKV files |

Measured on a library of 67,866 recordings: `ext:mp4` matched 693, `ext:mp4|mkv` 68,411,
`wilsberg` 91, `wilsberg ext:mkv` 89, `dm:7d` 840, and `path:transcoded` 1,631.

## What Everything supports that this index omits

`regex:`, `content:`, `size:`, `date:`, `dm:` aliases such as `datemodified:`, grouping
operators, and the `folder:` / `file:` split are not implemented. An unknown `dm:` value is
returned in `ignored_terms`, so an empty result explains why no rows matched.

## Ordering a list

Names, paths, file times, and episode identity come from the scanned snapshot. Genre,
sidecar year and Info line, recorded date and time, duration, resolution, audio layout, log
state, and error counts come from the persistent metadata index. A background worker
populates that index in bounded batches after a full reconciliation with a library scan
(`scan_library=true`) or an explicit Media Library rescan. At startup, the service restores
matching SQLite rows without opening sidecars, leaving missing rows pending until an
allowed scan runs.

While the metadata index is incomplete, metadata-filter counts are marked partial and
metadata-based sorts are provisional. Both the API response and the UI distinguish active
indexing progress from pending work. Because rows are keyed by video-file modification time,
a sidecar-only `.txt` or `.log` edit does not invalidate an existing row.

The server and the UI collate names identically (`Ü` with `U`, `ß` as `ss`), so server-side
pagination and table sorting stay in agreement.
