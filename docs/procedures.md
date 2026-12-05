# Prepared procedures

A language model cannot search 16,000 EPG rows and 67,000 library files on its own, and
attempting to do so leads to invented titles and dates. The service exposes four fixed
procedures: the model chooses the parameters, the service answers from its own data, and
the model phrases the result.

Clients should read the machine-readable catalogue at `GET /api/procedures` so their tool
definitions stay current. This document describes the same endpoints for human readers.

The vocabulary the model relies on (what Media-Library means, managed versus external
timers, every `reason` text, and which file or service stores each number) lives in
[`src/avior_mediamanagement/llm_context.md`](../src/avior_mediamanagement/llm_context.md) and is
served at `GET /api/llm-context`. The file sits inside the package because the container image
copies only `src/`, and the test suite fails if a procedure is missing from it.

Every procedure is read-only. These endpoints do not create, edit, or delete timers.

## 1. `lookup`: one title or series across all three sources

```
GET /api/lookup?q=stralsund
```

This procedure merges three sources by title identity: recordings in the library, airings
in the EPG snapshot, and timers currently scheduled in DVBMS. A work found in all three
sources is returned as a single merged entry.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `q` | string | yes | none | Title fragment or series name, case-insensitive. `stralsund` finds every Stralsund airing. |
| `scope` | string | no | `all` | Which sources to query: `all`, `library`, `epg`, or `timer`. |
| `kind` | string | no | none | Genre filter. For a recording, the service checks the Info line, then its directory (`KrimiHD`, `DokHD`, `FilmeHD`, `SerienHD`, `MusikvideosHD`), then curated series names (`Tatort`, `Terra X`, `Rockpalast`), then whether the series name recurs three or more times. Because an airing does not have a directory, the service checks its Info line, the series name, and the genre of that same series in the library (3,032 of 17,082 airings lack a genre in their Info line yet belong to a series already filed in the library). |
| `from` | date | no | today | First day for airings and timers (`YYYY-MM-DD`). |
| `to` | date | no | none | Last day for airings and timers. |
| `only_missing` | bool | no | `false` | Keep only works that air without a timer or a library recording. Filters out already planned or recorded works, so an empty list means every matching airing is covered. |
| `limit` | int | no | 20 | Maximum matches, 1 to 100. |

### Result

```json
{
  "query": "stralsund",
  "matches": [
    {
      "title": "Stralsund - Tote Träume",
      "key": "stralsundtoteträume",
      "kind": "movie",
      "is_series": false,
      "library": {
        "count": 1,
        "best": "1280x720",
        "audio": 2,
        "path": "/media/tv/FilmeHD1/Stralsund - Tote Träume.mkv"
      },
      "epg": {
        "airings": 1,
        "next_start": "2026-11-16T22:15:00",
        "next_channel": "ZDF HD (AC3,deu)",
        "rule": "include"
      },
      "timer": {
        "planned": false,
        "next_start": null,
        "channel": null,
        "reason": "an existing copy already matches at 1280x720"
      },
      "verdict": "have_it"
    }
  ],
  "truncated": false
}
```

| Field | Meaning |
|---|---|
| `title` | display title of the work |
| `key` | normalised identity, the same key the service and the rules use |
| `kind` | `movie` or `series`, from the EPG title |
| `is_series` | whether the title includes an episode marker or airs on several days |
| `library.count` | number of recordings in the library for this work |
| `library.best` | resolution of the best recording, or `null` when the log did not state it |
| `library.audio` | channel count of the best recording |
| `library.path` | one example path, for the operator |
| `epg.airings` | matching airings inside the window |
| `epg.next_start` | ISO datetime of the next airing in the window |
| `epg.next_channel` | channel of that airing |
| `epg.rule` | rule decision: `include`, `exclude`, or `unresolved` |
| `timer.planned` | whether a timer exists for a future airing |
| `timer.next_start` / `channel` | when and where it records |
| `timer.reason` | why the plan schedules it, or why it skips it |
| `verdict` | summary status (see below) |
| `truncated` | whether more matches existed than `limit` allowed |
| `filtered_out` | matches excluded by `only_missing`; `0` when the filter is off |
| `hint` | present when `only_missing` emptied the result, stating that nothing is missing |

### Verdict

The service computes the verdict before returning the response:

| Verdict | Condition |
|---|---|
| `planned` | a timer exists for a future airing |
| `have_it` | no timer, and the library contains a recording |
| `airing_not_planned` | the work airs, with neither a timer nor a recording |
| `not_found` | nothing matched in the queried sources |

Both `library` and `timer` fields stay in the payload, so a client can still report
*"planned, and already in the library at 1280x720"* even though `verdict` names only one state.
Matches are sorted in the order `planned`, `airing_not_planned`, `have_it`, `not_found`.

## 2. `library_search`: the recordings

```
GET /api/library?q=stralsund
```

Searches the index built by the last cycle: file name, resolution, audio channels, and log
state. A recording added after the last cycle is indexed only after the next cycle runs.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `q` | string | no | none | Title fragment, case-insensitive. Leave empty for no title filter. |
| `kind` | string | no | none | Genre filter on the Info line: `krimi`, `spielfilm`, `doku`. |
| `limit` | int | no | 50 | Maximum recordings returned, 1 to 500. |

### Result

```json
{
  "query": "stralsund",
  "kind": "",
  "total": 1,
  "returned": 1,
  "limit": 50,
  "genres_indexed": 0,
  "scanned_at": "2026-10-29T22:30:00",
  "recordings": [
    {
      "name": "Stralsund - Tote Träume",
      "path": "/media/tv/FilmeHD1/Stralsund - Tote Träume.mkv",
      "width": 1280,
      "height": 720,
      "audio_channels": [2],
      "log_status": "current",
      "duration_minutes": 90
    }
  ]
}
```

`total` counts every matching recording and answers counting questions; `returned` is capped
by `limit`.

`genres_indexed` is the number of recordings whose Info line is known. When the scan has not
read the `.txt` sidecars, `genres_indexed` is `0`, and a `kind` request returns a `hint`
stating that the index cannot answer a genre count. This prevents counting titles that merely
contain the genre word.

`log_status` is `current`, `outdated`, `missing`, or `unknown`; the scanner reads it from the
recording log beside the video file, which is the same log the quality comparison uses.
`scanned_at` is `null` only on a fresh installation before the first scan. The service writes
the index to `state/library-index.json` and reloads it on startup.

## 3. `planned_recordings`: the timers in a window

```
GET /api/planned?from=2026-11-02&to=2026-11-08&kind=krimi
```

Answers which recordings are planned today or next week, along with the planner's metadata.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `from` | date | no | today | First day, `YYYY-MM-DD`. |
| `to` | date | no | `from` + 6 days | Last day. |
| `kind` | string | no | none | Substring of the Info line: `krimi`, `spielfilm`, `doku`. |
| `limit` | int | no | 100 | Maximum timers, 1 to 500. |

### Result

```json
{
  "from": "2026-11-02",
  "to": "2026-11-08",
  "count": 1,
  "truncated": false,
  "timers": [
    {
      "start": "2026-10-31T20:13:00",
      "channel": "ZDF HD (AC3,deu)",
      "title": "Stralsund - Dunkle Tiefen",
      "subtitle": "Krimireihe, Deutschland 2025",
      "runtime_minutes": 90,
      "reason": "new matching movie"
    }
  ]
}
```

`reason` contains the planner's own explanation, so follow-up questions like *"why is that one
not planned?"* can be answered directly from the returned data.

## 4. `recommend_films`: what to watch next

Answers "which films should I watch" from the recordings in the library. The rating comes from
the IMDb score scraped by the film database; the service stores it in its copy of the works
list (`state/works.sqlite`), populated by `/api/collection/works`, so the endpoint does not
read `.nfo` files at query time.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `min_rating` | number | no | `7` | lowest IMDb score (`7` and `7,5` both work) |
| `limit` | integer | no | `5` | at most this many films, 1 to 50 |

### Result

| Key | Meaning |
|---|---|
| `total` | films above the threshold that the account has not settled |
| `excluded_seen` | dropped because the account marked them seen |
| `excluded_wanted` | dropped because they are wanted or marked not interesting |
| `without_rating` | recordings without a rating in the film database |
| `films` | `title`, `year`, `imdb_rating`, `path`, sorted by highest rating first |

Exclusions come from the account's rows in `media_marks` (the Seen, To watch, and No interest
buttons in the film dialog), keyed by the film's TMDB id. A film with multiple copies in the
library counts once. The service never guesses a missing rating; unrated films are counted
under `without_rating`.

## 5. `query`: the service's own rows, filtered and grouped

Offered only when `llm.chat.allow_queries` is on (`LLM_CHAT_ALLOW_QUERIES`,
default `true`). The fallback host has its own gate
(`llm.chat.fallback.allow_queries`, `LLM_CHAT_FALLBACK_ALLOW_QUERIES`): a host
that only takes over a failed turn must not begin a query. A turn that already
ran one keeps the tool, so the tool call in the conversation stays valid. It is the escape hatch for questions no fixed procedure
answers: combinations of year, genre, duration, resolution, recording date or
groupings such as "which genres have the most recordings".

```json
{"source": "library",
 "filter": [{"field": "genre", "op": "contains", "value": "krimi"},
            {"field": "year", "op": ">=", "value": 2015}],
 "group_by": "year",
 "aggregate": [{"fn": "count"}, {"fn": "avg", "field": "duration_minutes"}],
 "sort": "count desc",
 "limit": 20}
```

The `library` rows carry three different ratings: `rating` (the account's own
1-5 stars, the value the BEWERTUNG column shows), `imdb_rating` (0-10 from the
film database's works copy) and `tmdb_rating` (0-10 from the recording's `.nfo`,
parsed by the metadata index together with the vote counts). A question has to
name which one it means; "Bewertung" alone is the own rating.

The source is `library`, `epg` (the last plan's decisions), `timer` or
`series` (the Series tab's catalogue: one row per work with episodes, seasons,
predominant genre, first/last production year and the recorded range; 4,415
series on the live index cost ~5 s per call, so it is the expensive source); the
fields and their types are published in the tool description and in
`/api/procedures`. Operators are `= != < <= > >= contains in exists`; aggregates
are `count sum avg min max`; `limit` is capped at 200 and `total` always counts
every match. Missing values never match a comparison (`exists` tests for them),
text compares case-insensitively, numbers numerically, dates on the day.
`year` is the work's release year; `recorded_at`/`recorded_year` describe the
recording. "How many crime films recorded in 2026" is an equality on
`recorded_year`, not on `year` - measured, the two differ by a factor of eight
on the live index (1,753 recordings vs 222 productions dated 2026).

Nothing is executed but this interpreter (`src/avior_mediamanagement/dataquery.py`):
no SQL, no code, no file or network access. A wrong field or operator is answered
with the valid list, so the model corrects the query in the same turn.

Measured on the live index: 69,562 rows are built in ~0.5 s and a filtered,
grouped query answers in 0.07-0.12 s.

The chat maps the executed query back onto the working tables
(`frontend/src/queryJump.ts`): `library` and `timer` onto the Overview's global
filters, `epg` onto the Planning tab's filters, `series` onto the Series
catalogue (`q` plus the episode/season bounds `min_episodes`, `max_episodes`,
`min_seasons`, `max_seasons`). Only conditions those tabs can
express are mapped; the rest are listed, and the link is withheld rather than
showing a superset. `library` rows also carry `play` links.

## How a chat client uses this

1. Translate the question into a procedure call, for example *"Welche Krimis aus der
   Stralsund-Serie sind geplant?"* becomes `lookup(q="Stralsund", kind="krimi")`.
2. Read the result without inventing a title, a date, or a count that is absent from it.
3. Phrase the answer; for a plain list, the returned rows already form the answer.

Measured on this installation with `llama3.1:8b-instruct-q5_K_M` and `gemma4:e4b-it-qat`,
routing to the right procedure with the right arguments succeeded in 12 of 12 German
questions, and phrasing a returned table invented zero rows (precision 1.00). Smaller models
tend to drop rows from long lists, so pass the date window and `kind` filters in the request
parameters to keep the result compact.

## Worked example from the live installation

```
GET /api/lookup?q=stralsund

Stralsund - Dunkle Tiefen   verdict planned   timer 2026-10-31T20:13  reason "timer already scheduled; refresh by current EPG identity"
Stralsund - Tote Träume     verdict have_it   library 1280x720          reason "an existing copy already matches at 1280x720"
```

This single response answers what is in the library, what is planned and when, and why an
airing is not planned.
