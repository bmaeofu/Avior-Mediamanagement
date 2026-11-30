# Prepared procedures

A language model cannot search 16,000 EPG rows and 67,000 library files itself, and it
must not try: it would invent titles and dates. The service therefore offers three
fixed procedures. The model chooses the parameters, the service answers from its own
data, and the model phrases the result.

The catalogue is machine-readable at `GET /api/procedures` — a client should read it
from there rather than from a copy that goes stale. This file explains the same thing
for a human reader.

The vocabulary the model needs — what *Media-Library* means, managed versus foreign
timers, every `reason` text, and which file or service holds which number — lives in
[`src/avior_mediamanagement/llm_context.md`](../src/avior_mediamanagement/llm_context.md) and is
served at `GET /api/llm-context`. It sits inside the package on purpose: the image
copies only `src/`, and a test fails when a procedure is missing from it.

Every procedure is read-only. Nothing here creates, edits or deletes a timer.

---

## 1. `lookup` — one title or series across all three sources

```
GET /api/lookup?q=stralsund
```

The procedure merges three sources by title identity: the recordings in the library,
the airings in the EPG snapshot, and the timers DVBMS currently holds. A work that
appears in all three is one entry, not three.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `q` | string | **yes** | — | Title fragment or series name, case-insensitive. `stralsund` finds every Stralsund airing. |
| `scope` | string | no | `all` | `all`, `library`, `epg` or `timer` — which sources to consult. |
| `kind` | string | no | — | Genre. For a recording: the Info line, then its directory (`KrimiHD`, `DokHD`, `FilmeHD`, `SerienHD`, `MusikvideosHD`), then a proper series name (`Tatort`, `Terra X`, `Rockpalast`), then whether the series name recurs three times or more. For an airing, which has no directory: the Info line, the series name, and the genre of the same series in the library - 3032 of 17082 airings carry no genre in their Info line but belong to a series the library already files. |
| `from` | date | no | today | First day for airings and timers (`YYYY-MM-DD`). |
| `to` | date | no | — | Last day for airings and timers. |
| `only_missing` | bool | no | `false` | Keep only works that air but have neither a timer nor a recording. Hides everything already planned or recorded, so an empty list means "nothing is missing", not "no data". |
| `limit` | int | no | 20 | Maximum matches, 1–100. |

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
| `is_series` | whether the title carries an episode marker or airs on several days |
| `library.count` | how many recordings the library holds for it |
| `library.best` | resolution of the best recording, `null` when the log did not state it |
| `library.audio` | channel count of the best recording |
| `library.path` | one example path, for the operator |
| `epg.airings` | matching airings inside the window |
| `epg.next_start` | ISO datetime of the next airing in the window |
| `epg.next_channel` | channel of that airing |
| `epg.rule` | the rule decision: `include`, `exclude`, `unresolved` |
| `timer.planned` | a timer exists for a future airing |
| `timer.next_start` / `channel` | when and where it records |
| `timer.reason` | why the plan schedules it — or why it does not |
| `verdict` | see below |
| `truncated` | more matches existed than `limit` allowed |
| `filtered_out` | matches hidden by `only_missing`; `0` when it was off |
| `hint` | present when `only_missing` emptied the result, and says that nothing is missing |

### The verdict

Computed here, never by the model:

| Verdict | Condition |
|---|---|
| `planned` | a timer exists for a future airing |
| `have_it` | no timer, but the library holds a recording |
| `airing_not_planned` | it airs, but there is neither a timer nor a recording |
| `not_found` | nothing matched in the consulted sources |

Both facts stay in the result, so *"planned, and we already have it at 1280×720"* is
expressible even though the verdict names only one of them. Matches are ordered
`planned`, `airing_not_planned`, `have_it`, `not_found`.

---

## 2. `library_search` — the recordings

```
GET /api/library?q=stralsund
```

Searches the index the last cycle built: file name, resolution, audio channels, log
state. A recording added since the last cycle appears only after it runs.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `q` | string | no | — | Title fragment, case-insensitive. Empty means no title filter. |
| `kind` | string | no | — | Genre filter on the Info line: `krimi`, `spielfilm`, `doku`. |
| `limit` | int | no | 50 | Maximum recordings returned, 1–500. |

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

`total` counts every match and answers a counting question; `returned` is capped by
`limit`. They were called `count` and `total` before, which invited the reading "50 crime
titles" for a page of fifty.

`genres_indexed` is the number of recordings whose Info line is known. It is `0`
whenever the scan has not read the `.txt` sidecars, and then a `kind` request carries a
`hint` saying that a genre count cannot be answered from the index instead of counting
titles that happen to contain the genre word.

`log_status` is `current`, `outdated`, `missing` or `unknown`; it comes from the
recording log beside the file, which is what the quality comparison reads.
`scanned_at` is `null` only on a fresh installation, before the first scan: the index is
written to `state/library-index.json` and restored on the next start.

---

## 3. `planned_recordings` — the timers in a window

```
GET /api/planned?from=2026-11-02&to=2026-11-08&kind=krimi
```

Answers *which recordings are planned today / next week*, with the metadata the plan
carries.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `from` | date | no | today | First day, `YYYY-MM-DD`. |
| `to` | date | no | `from` + 6 days | Last day. |
| `kind` | string | no | — | Substring of the Info line: `krimi`, `spielfilm`, `doku`. |
| `limit` | int | no | 100 | Maximum timers, 1–500. |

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

`reason` is the service's own explanation, so a follow-up *"why is that one not
planned?"* can be answered from the data instead of guessed.

---

## 4. `recommend_films` — what to watch next

Answers "which films should I watch" from the recordings. The rating is the IMDb
value the film database scraped; the service keeps it in its copy of the works
list (`state/works.sqlite`), filled by `/api/collection/works`, so no `.nfo` is
read at question time.

### Parameters

| Name | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `min_rating` | number | no | `7` | lowest IMDb value, `7` and `7,5` both work |
| `limit` | integer | no | `5` | at most this many films, 1–50 |

### Result

| Key | Meaning |
|---|---|
| `total` | films above the threshold the account has not settled |
| `excluded_seen` | dropped because the account marked them seen |
| `excluded_wanted` | dropped because they are wanted or marked not interesting |
| `without_rating` | recordings the film database has no rating for |
| `films` | `title`, `year`, `imdb_rating`, `path`, best rating first |

The exclusion is the account's own row in `media_marks` (the Seen / To watch /
No interest buttons of the film dialog), keyed by the film's TMDB id. A copy of
a film that appears twice in the library counts once. A film without a rating is
never guessed: it is counted under `without_rating`.

## How a chat client uses this

1. Article the question into a call: *"Welche Krimis aus der Stralsund-Serie sind
   geplant?"* → `lookup(q="Stralsund", kind="krimi")`.
2. Read the result. Do not invent a title, a date or a count that is not in it.
3. Phrase the answer; for a plain list, the rows already are the answer.

Measured on this installation with `llama3.1:8b-instruct-q5_K_M` and
`gemma4:e4b-it-qat`: routing to the right procedure with the right arguments was
correct in 12 of 12 German questions, and phrasing a returned table never invented a
row (precision 1.00). The failure mode to watch is omission — the smaller the model,
the more it drops rows from a long list — which is why the window and the kind filters
belong in the request, not in the prompt.

## Worked example from the live installation

```
GET /api/lookup?q=stralsund

Stralsund - Dunkle Tiefen   verdict planned   timer 2026-10-31T20:13  reason "timer already scheduled; refresh by current EPG identity"
Stralsund - Tote Träume     verdict have_it   library 1280x720          reason "an existing copy already matches at 1280x720"
```

That answers all three original questions at once: what we hold, what is planned and
when, and why an airing is not planned.
