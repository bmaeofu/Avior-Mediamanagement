# DVBViewer Media Server Timer Selection — Design Specification

## Status

Design specification for review. No implementation or timer creation is authorized by this document alone.

## Goal

Replace DVBViewer Media Server's saved EPG searches and automatic timer generation with a configurable Docker application. It scans the full EPG on explicitly allowed channels, applies configured film rules, checks the movie library, and automatically creates timers for events that pass the complete policy. The GUI provides configuration, decisions, and status; it is not a per-event approval gate.

The application must avoid recording a duplicate that already has an acceptable copy. It must schedule a replacement when the existing copy is known to be defective, incomplete, missing current metadata, or when available EPG/channel information establishes a configured quality improvement.

## Verified system interfaces

The configured Media Server is DVBViewer Media Server 3.3.1.0 at `http://192.168.178.103:8089/`.

The following read-only API calls were observed working:

- `GET /api/getchannelsxml.html?group=HD` — channel IDs, EPG IDs, and display names.
- `GET /api/epg.html?lvl=2&channel=…&start=…&end=…` — EPG event data as XML.
- `GET /api/timerlist.html?utf8=2` — current timers.
- Documented timer mutation endpoints: `GET /api/timeredit.html` and `GET /api/timerdelete.html`.

The official API documents `GET /api/timeradd.html`, `/api/timeredit.html`, and `/api/timerdelete.html` for timer changes. The application reconciles its managed timers automatically; it does not write to `searches.xml` or invoke saved-search/auto-recording.

## Configuration

All runtime decisions that depend on the user's installation must be configurable; none of these paths, channels, or film rules may be hidden in code.

Configuration must include:

1. **Media Server connection** — base URL and credentials supplied securely, not committed as plaintext secrets.
2. **Allowed channels** — explicit entries containing the Media Server channel ID, EPG channel ID, and display name. The initial intended group is `HD`; the configured list is the whitelist. Resolve or refresh channel metadata through the API, but do not silently expand the whitelist. Duplicate API rows with the same channel ID are one configured channel.
3. **Film selection rules** — user-maintained rules over available EPG fields, including title, subtitle, description, content/genre, channel, and event time. Rules may identify film categories and/or named films. The exact initial rule entries are configuration data, not copied active searches.
4. **Existing movie search paths** — recursive container paths, initially `/media/tv` and `/media/transcoded`. Each path is configurable; scan `.mkv` files only. A scan failure or inaccessible root must be reported as unknown, never treated as an empty library.
5. **Quality and identity policy** — runtime identity/completeness tolerance, and thresholds for significant expected video/audio improvement. A duplicate is confirmed only when title, Info line, release year, and runtime corroborate; a missing or unrecognized field is `unknown`, not a pass.
6. **LLM settings** — optional, disabled unless configured. Deterministic rules run first. Configure a minimum confidence for LLM-derived classifications; low-confidence or invalid results cannot trigger timers.
7. **Timer defaults and reconciliation** — pre/post padding, recording folder, format, configured IANA timezone (initially `Europe/Berlin` to match the Media Server), reconciliation interval, a required configurable `max_open_timers_per_movie`, and a persistent registry of app-managed timers and their event identities.
8. **Avior MongoDB connection** — MongoDB URL, database name (initially `Avior`), and timeout. The app reads only `name_exclude` and `sub_exclude` (field `Name`) each reconciliation. An unset URL or read error blocks reconciliation; the Avior HTTP API and manually copied UI lists are not used.

The whole `tv` tree and transcode roots are scanned recursively, so nested genre and series folders are covered. Configured roots define scope; adding or removing a root changes which existing movies can suppress or trigger a replacement recording.

## Deployment

The web application and GUI run as a Docker service deployed through Komodo to the local UNRAID server. Mount the media share through the user-share layer (`/mnt/user/media:/media`); never mount or access `/mnt/disk*`. The application uses `/media/tv` and configured paths under `/media/transcoded`. Persist configuration, the managed-timer registry, and state separately from media files; provide server credentials through protected configuration or environment secrets. The build installs `movie-metadata` from the public `movie_nfo_lib` tag pinned in `pyproject.toml`; a build token is optional for private forks. The container needs network access to the configured Avior MongoDB for read-only filename-filter reads.

## EPG scan and candidate generation

1. Fetch the complete EPG currently available from the Media Server for every configured channel, without an application-imposed date window or pagination truncation. Process past and future entries for analysis; only future events can produce timers. Do not depend on DVBViewer search presets.
2. Parse the complete EPG event data returned by the server: channel identity, event ID/PDC when present, start/stop, title(s), subtitle, description, content/genre codes, and any technical tags present.
3. Apply the configured film rules to each event. Preserve the matched rule and source fields as an explanation. Do not assume EPG text is complete, correctly spelled, or consistently categorized.
4. If deterministic rules cannot resolve an event and the optional LLM is enabled, it may classify only the supplied EPG fields and must return structured output with rationale, source evidence, and confidence. The GUI identifies LLM-derived classifications. The result may enter the normal rules pipeline only above the configured confidence threshold. The LLM may not invent technical metadata, change configuration, or call the timer API. If an event remains unresolved, record the reason and do not create a timer.
5. Display each event's match/skip decision, reasons, and any uncertainty in the GUI. Events that pass the complete automated policy proceed to timer creation without per-event approval.

## Existing movie matching and metadata policy

Search configured roots recursively for `.mkv` files. Use `movie_metadata.metadata.extract_txt_metadata()` on same-stem `.txt`/`.log` sidecars; its older `.log` fallback may supply identity fields only, never recording-quality facts. Build the candidate filename by applying the live Avior-Go `name_exclude` and `sub_exclude` lists read directly from MongoDB `Avior` (field `Name`) in avior-go's trimming/sanitization order; an unset Mongo URL or read error blocks reconciliation. A likely duplicate requires corroborating title, Info/metadata line, release year, and runtime within the configured duration tolerance. avior-go output names derive from the cleaned title and Info subtitle as `Name - Subtitle`, with an optional release-year suffix on the name for a year collision. A known year mismatch identifies a distinct release. A filename/title match with missing or conflicting identity fields is indeterminate, shown in the GUI, and cannot trigger an automatic timer.

For recording quality metadata, support **only the current `.log` format** exemplified by the user: channel/date header, source recording path, `Naming Scheme`, `Device`, `EventID`, `PDC`, `Timer Name`, timer timing/options, monitoring and recording events, stream PID/audio/video lines, size summary, and AVIOR-Go information. Do not parse or infer quality from the legacy `.log` format.

If a matched `.mkv` has no `.log`, or its `.log` does not match the current format, mark it as needing a refresh recording. AVIOR-Go remains responsible for processing the new capture and producing the current data structure.

## Duplicate quality decision

Quality checks apply only after the event has been identified as a likely duplicate of an existing `.mkv`.

1. **Errors take precedence:** a positive error count in the existing movie's current-format `.log` marks the event `must re-record` and overrides all other quality comparisons. In a complete, otherwise valid current-format log, an omitted `Errors:` line means no logged errors; a missing, truncated, or malformed log is treated as outdated/unknown.
2. **Missing/outdated log:** mark a matched movie for refresh, as defined above.
3. **Existing file measurements:** inspect the existing `.mkv` for resolution, audio format, and actual duration via ffprobe. Compare duration against the available recording/EPG duration using the configured completeness tolerance.
4. **Prospective quality:** use only technical clues actually present in the EPG and configured channel information to estimate the upcoming capture. EPG metadata cannot establish the resulting file's actual resolution, audio stream, errors, or final duration. Unknown quality is displayed as unknown and cannot satisfy an automatic quality-improvement rule unless that rule explicitly allows it.
5. If no refresh reason or supported quality improvement is found, mark the duplicate as already covered and do not create a timer. Show the match and decision reason in the GUI.

A positive error count on an existing duplicate is an unconditional re-record reason; it is not a general-purpose EPG filter and is not evaluated for events with no existing `.mkv` match.

## Timer reconciliation

On each scheduled reconciliation run and after refreshing the EPG, compute the desired timer set from the latest EPG and current library state. Reconcile it against a fresh `timerlist.html?utf8=2` result; this process must be idempotent.

Group qualifying EPG events by canonical movie identity. Keep no more than `max_open_timers_per_movie` active or future timers for a movie, counting existing timers that can be confidently matched to it, regardless of timer origin. Prefer one qualifying airing on each distinct service date; rank candidates within that constraint by configured quality preference, then earliest start time. If the limit is not filled after covering all available dates, use the next-ranked eligible airings until the limit is reached.

Recompute the desired count after every library scan. A current copy that passes the configured quality policy requires no backup timers unless a forced re-record or configured quality upgrade applies; remove surplus app-managed future timers in that case. If a capture completes with errors or otherwise fails quality checks, its completed timer no longer occupies an open-timer slot, and later eligible airings may fill that slot until a good copy exists or the EPG horizon is exhausted.

The configured limit is a cap on simultaneously active/future timer entries, not a lifetime attempt count. A failed completed recording does not consume a permanent slot.

- Identify an event primarily by configured channel ID and EPG event ID/PDC, but retain prior IDs/PDCs as aliases. Because EPG identifiers can change, also match managed events using channel, canonical movie identity/title, service date, and schedule proximity. If multiple matches are plausible, mark the event indeterminate and do not add, edit, or delete timers for it. Any current timer covering a definite event prevents another timer from being added, regardless of its origin.
- Persist the managed event identity, prior identifier aliases, timer signature, and reconciliation outcome. DVBMS timer IDs are valid only for the current server process; refresh the timer list and rebind the current timer record before every edit/delete. Never mutate a timer unless the registry and live timer data prove ownership.
- When the same managed event remains desired but its EPG schedule or timer fields changed, update its timer with `timeredit.html` rather than adding a second timer. If EPG/rule/library changes make a managed event obsolete, delete only that confirmed app-managed timer with `timerdelete.html`.
- For a replacement event, add and verify the current timer before deleting its obsolete managed predecessor, unless an in-place edit of the confirmed managed timer is possible. If API state or ownership is ambiguous, do not delete or add a possible duplicate; report the reconciliation conflict.
- Never delete or edit manual timers, timers from DVBViewer saved searches, or timers belonging to another application. They may suppress a duplicate add for the same EPG event, but are outside this application's deletion scope.

Timer changes are automatic when reconciliation rules determine them; no per-timer confirmation is required. The GUI displays the managed timer set, reconciliation actions, and failures for monitoring.

## Post-recording responsibility

The timer-selection project decides automatically whether a scheduled airing is worth capturing using the existing file and available EPG/channel evidence. It cannot know the new capture's actual errors, final duration, resolution, or audio streams before recording. AVIOR-Go on UMS remains responsible for post-recording/transcoding processing and its existing quality/replacement workflow. This project does not modify AVIOR-Go.

The active `C:\repos\avior-go\config.json` currently enables `ErrorSkip` (threshold 30) and `Resolution` (minimum improvement 20%), while `Length` and `Audio` modules are disabled. The timer project's four required dimensions—errors, resolution, audio format, and ffprobe duration—must therefore be governed by its own explicit quality policy rather than assuming all AVIOR-Go modules are currently active.

## Failure and safety behavior

- API, EPG, configuration, ffprobe, or network-share errors are surfaced in the GUI; missing data is never interpreted as a successful quality check.
- Timer add/edit/delete actions are driven by the reconciliation policy. An LLM may provide classification data but cannot call timer APIs directly.
- Only timers confirmed as app-managed may be edited or deleted. Unknown ownership blocks deletion; manual and legacy search timers remain untouched.
- Existing files and logs are read-only to this application. AVIOR-Go is responsible for creating refreshed output after a recording.
- The scan reports which configured roots were successfully inspected and which were not.

## Acceptance criteria

- The application reads EPG events across all configured HD channel IDs without using saved DVBViewer searches.
- Changing configured channels, film rules, or movie roots changes the scan scope without a code edit.
- EPG match/skip decisions, evidence, and uncertainty are visible in the GUI for monitoring; the GUI is not a per-event timer approval gate.
- Duplicate matching covers nested `.mkv` files under the configured `tv` and transcode roots and exposes ambiguous matches instead of silently deciding.
- Only the specified current `.log` format is used for recording metadata; absent or legacy-format logs on a matched movie trigger a refresh recommendation.
- A positive error count on a matched movie always triggers the re-record recommendation, regardless of its other quality metrics.
- Existing-file resolution, audio format, and ffprobe duration are evaluated independently; unknown prospective EPG quality is not claimed to be better.
- Repeated reconciliation of unchanged EPG data never adds a second timer for the same event. Changed EPG identifiers/schedules update or replace the matching managed timer; the obsolete managed timer is removed only after safe ownership and replacement are confirmed.
- For each canonical movie, the number of active/future timers never exceeds `max_open_timers_per_movie`; available dates are spread before a second airing on the same date is chosen.
- Manual timers and timers from legacy DVBViewer searches are never edited or deleted by this application.
- The service and GUI run in Docker on local UNRAID and are deployable through Komodo, using `/mnt/user/media` mounted at `/media` and never an array-disk path.
