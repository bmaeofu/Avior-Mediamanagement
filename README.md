# Avior Mediamanagement

FastAPI and Vue/Vuetify service for a media library that fills itself. It reads the complete EPG of an explicit channel whitelist, applies configured film rules, plans the timers of a DVBViewer Media Server or Tvheadend instance, scans the recordings on disk, judges duplicate copies by resolution, length and log, keeps the recording drive tidy, answers questions about all of it in a chat, and manages who may do what - local accounts or single sign-on through an OIDC provider.

Timer creation and reconciliation are automatic. The GUI is for configuration and monitoring; it is not a per-event approval gate. Manual timers and legacy saved-search timers can suppress duplicate additions but are never edited or deleted by this service.

## Deploy with Komodo on UNRAID

1. Clone this repository into the Komodo stack and create the persistent directories through the user share.

   Coming from the earlier name, move the state first - timers, accounts and run
   history live there:

   ```sh
   mv /mnt/user/appdata/dvbviewer_timer /mnt/user/appdata/avior_mediamanagement
   ```


   ```sh
   mkdir -p /mnt/user/appdata/avior_mediamanagement/config /mnt/user/appdata/avior_mediamanagement/state
   cp config.example.yaml /mnt/user/appdata/avior_mediamanagement/config/config.yaml
   chown -R 99:100 /mnt/user/appdata/avior_mediamanagement
   ```

   The container runs as UID/GID `99:100` by default. Set `PUID` and `PGID` in the stack if the appdata share uses different ownership. Do not access or mount `/mnt/disk*`.

2. Set `GIT_TOKEN` in the Komodo stack environment. It is passed to the image build as a build argument to fetch the private `movie_nfo_lib` (`movie-metadata` tag `v1.0.77`); without it the Compose variable interpolation fails immediately. Set `DVBMS_USER` and `DVBMS_PASS` if the Media Server requires authentication, and `LLM_API_KEY` only if the optional classifier is enabled. DVBMS/LLM credentials remain runtime environment secrets. Set `DVBVIEWER_TIMER_PORT` to change the host port (default `10015`).

3. Edit `/mnt/user/appdata/avior_mediamanagement/config/config.yaml` or use the GUI after the first start. Set `server.base_url` to a DVBMS URL reachable from this container. Set `avior_go.mongo_url` to `mongodb://192.168.178.75:27017`, keep `database: "Avior"`, and ensure the container can reach port `27017`. The app reads the `name_exclude` and `sub_exclude` collections directly (field `Name`) on every reconciliation; no Avior API or UI copy is involved. Add exact DVBMS channel IDs to `channels`; populate `film_rules`; confirm `/media/tv` and `/media/transcoded`; and review the quality, timer-cap, padding, recording, timezone, and reconciliation settings. Empty channel/rule lists or an unset Mongo URL disable automatic scheduling.

4. Deploy the stack. The container is named `avior-mediamanagement`; check it with `docker logs avior-mediamanagement` and `docker exec -it avior-mediamanagement sh`. Open `http://<unraid-host>:10015`. The service reconciles on the configured cadence: a restart waits one `timer.reconciliation_interval_seconds` when `state/last-run.json` records an earlier run, and reconciles at once when that file is missing, because the timer state is then unknown. Only the Overview buttons or a `POST` to `/api/reconcile` or `/api/replan` start a cycle on demand; a config save, an exclusion and an inclusion are stored and apply with the next scheduled cycle. The endpoints and their bodies are listed under *Driving the service from the command line*. Review Overview for connection, scanned-root, API, and timer-operation status.

Compose mounts the user share `/mnt/user/media` at `/media` read-only. It mounts configuration at `/config` and SQLite state at `/state`; existing movies, logs, and sidecars are never modified. The application scans configured roots recursively and only considers `.mkv` files.

## Accounts and roles

The service has three roles. The server refuses what a role may not use, and the
GUI hides the tabs that go with it.

| Role | May open |
|---|---|
| `admin` | everything, and is the only role that manages accounts |
| `user_ti` | Overview, Chat, Timer planning, Timers, Filmdatenbank |
| `user_ro` | Overview, Chat |

### The film database tab

**Filmdatenbank** embeds the film database (`vendor/movie-db`, the source tree of
`bmaeofu/movie-db`; vendored because the stack deploy does not fetch submodules -
changes there are copied back to that repository) as a second container of this
stack: `movie-db` serves
`http://movie-db:3000` inside the compose network, this service proxies it under
`/movie-db/` and forwards the signed-in identity as `x-user-id`, `x-user-name`,
`x-user-email` and `x-user-groups`. The film database therefore has no login of
its own and needs no session; a request without those headers is refused.

The proxied client is built on the first `/movie-db` request, not at start: it
loads the TLS certificate store, which costs a quarter of a second on Windows.

**Abspielen** in the film dialog hands the file to the client's player
(`dvbplay://` on the desktop, an SMB intent on Android). Because the dialog runs
inside this application's iframe, the click navigates the **top** window: browsers
refuse to launch an external protocol from a sub-frame. The standalone film
database keeps navigating its own window.

The film database's own data names files as Kodi sees them (`/media/FilmeHD/…`),
while the share is mounted here one level deeper (`/media/tv/FilmeHD/…`); the
container resolves a stored path at the direct place first and then under
`MEDIA_PATH_PREFIX` (default `/media/tv`), which is what makes the posters and
file links of the Kodi entries appear. A movie whose database row has no
`poster_url` gets the Kodi poster beside the recording (`<Name>-poster.jpg`) -
the files are there even when the scrape never stored the URL. The path is written
back on that first view, so the disk is searched once per film. The Kodi root
(`/media`) is removed
before joining: `…/media/tv/media/FilmeHD/…` never existed, and the player
received a path that does not resolve. **Abspielen** hands the *resolved* path to
the client (`dvbplay://192.168.178.75/media/tv/FilmeHD/…`), so the dialog opens
the file that is really on the share.

The stack needs `TMDB_API_KEY` (and optionally `OMDB_API_KEY`) for that container,
and the data directory exists once:

```sh
mkdir -p /mnt/user/appdata/avior_mediamanagement/movie-db
cp -a /mnt/user/appdata/movie-db/filmdatenbank.db* /mnt/user/appdata/avior_mediamanagement/movie-db/
chown -R 99:100 /mnt/user/appdata/avior_mediamanagement/movie-db
```

Everything a person says about a work - seen, wanted, own rating, watch status
and note - lives in **one** store, `state/media-marks.sqlite`: one row per account
and work, keyed by `tmdb:<id>` when the metadata names it and by the Avior name
key otherwise, with an alias table joining the two spellings. The media library
and the film database therefore read and write the same row. Every library row
offers **Seen** and **Wanted** as checkboxes plus **MARKS** for the own rating,
watch status and note; the lists show rating and status as sortable columns. The two files that
held this separately (`library-marks.sqlite` and `movie-user-data.sqlite`) are
read into that table once at the first start and can stay as backups.

`tools/import_movie_db_userdata.py` moves the old rows over: it maps each old user
name to an account by name or by the local part of the provider address, prints
`NICHT ZUGEORDNET` for names it cannot place, and only drops the old tables when
every name was placed:

```sh
python tools/import_movie_db_userdata.py   --films /mnt/user/appdata/avior_mediamanagement/movie-db/filmdatenbank.db   --users /mnt/user/appdata/avior_mediamanagement/state/users.sqlite   --target /mnt/user/appdata/avior_mediamanagement/state/media-marks.sqlite   --apply
```

`--map ALT=KONTO` assigns a name by hand; `--drop` removes the old tables once
nothing is left unassigned, and refuses to run without a
`filmdatenbank.db.pre-import` copy beside the database.

### Single sign-on

Signing in through an OpenID Connect provider is configured entirely through the
environment: `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`,
`OIDC_REDIRECT_URL`, plus `OIDC_SCOPE`, `OIDC_ADMIN_GROUP`, `OIDC_USER_GROUP` and
`OIDC_LOCAL_LOGIN`. The provider decides `admin` or `user`; the finer split
between `user_ti` and `user_ro` stays in this service and is edited under
**Accounts**. `true` for `OIDC_LOCAL_LOGIN` keeps the password login as the way in
when the provider is down.

`docs/authentik.md` walks through the Authentik side - groups
`rc-timercontrol-admins` / `rc-timercontrol-users`, the `groups` scope mapping,
the provider and the redirect URI.

On the first start with an empty state directory one account `admin` is created
with the password `admin`, so accounts can be set up without digging through the
container log. `ADMIN_PASSWORD` in the environment (the Komodo stack variable)
overrides that default:

```
[auth] Erstes Konto 'admin' angelegt (Standard), Startpasswort: admin
```

The header and the login card name the deployed build and the library scan
(`8bdf0baebc · 2026-11-30 13:44`). The deploy id is the image's git commit when
the build received `GIT_SHA` (compose passes it to the image as
`AVIOR_DEPLOY_SHA`); without it the service hashes the package it runs, so the
marker still changes with every code change and never goes stale. The second
value is the `scanned_at` of the library index the views read. A browser that
still shows an older id runs an older page or an older container.

A wrong password is answered with a growing delay (after three attempts) and the
client address is refused for five minutes after ten failures, so the form cannot
be used to guess passwords. The counter is in memory: a restart forgets it.

Every account - the first one included - must replace its initial password at
the first sign-in; until then the account can do nothing else. The default
password is deliberately exempt from the eight-character minimum for that reason. An administrator creates accounts under **Accounts**, sets
the initial password, can reset it later or delete the account; the last
administrator cannot be deleted, and the own account cannot be deleted either.
A reset ends every open session of that account, and changing a password does
the same - the browser that asked receives a fresh cookie, so it stays signed in.

### Forgot the password of the first account

An account that has never been used (`must_change_password` still set) is reset
from `ADMIN_PASSWORD` on the next start, so nothing has to be deleted:

1. Set `ADMIN_PASSWORD` in the Komodo stack environment (any value, `admin` is
   fine for the first sign-in).
2. Restart the container. The log says
   `[auth] Startpasswort von 'admin' aus ADMIN_PASSWORD gesetzt`.
3. Sign in with that password and choose your own.

Once the account has been used, `ADMIN_PASSWORD` changes nothing - the password
in the database is the operator's own. To start over completely, stop the
container, delete `/mnt/user/appdata/avior_mediamanagement/state/users.sqlite` and
start it again: a fresh file creates `admin` with `admin`.

Accounts and sessions live in `/state/users.sqlite`. Passwords are stored as
PBKDF2-SHA256 with a per-user salt; a session is a random token whose SHA-256 is
what the database holds. The cookie is `HttpOnly` and `SameSite=Lax`; it is not
`Secure` because the service speaks plain HTTP inside the LAN.

## Configuration notes

- `server.base_url`: HTTP(S) base URL for DVBViewer Media Server.
- `epg.refresh_interval_seconds`: how often the full EPG is fetched from DVBMS. Default 43200 (12 h), matching DVBMS's own EPG update cycle. Between refreshes the stored snapshot in `/state/epg.sqlite` is used, so a container restart needs no fetch. Events that have already ended are never returned from the store.
- `avior_go.mongo_url`: MongoDB connection URL, e.g. `mongodb://192.168.178.75:27017`. The app reads `Avior.name_exclude`, `Avior.sub_exclude`, `Avior.log_include`, `Avior.log_exclude`, `Avior.duplicate_strip_patterns`, `Avior.lower_quality_action` and `Avior.higher_quality_action` directly each reconciliation; it does not use the Avior HTTP API or a copied UI list. A read failure is reported as `error` and blocks timer mutations, because a guessed exclusion or quality rule could record the wrong thing.
- `avior_go.database`: Avior database name, default `Avior`.
- `avior_go.timeout_seconds`: MongoDB server-selection/connect timeout, default `10`.
- `channels`: explicit whitelist records with `channel_id`, `epg_id`, display `name`, and the optional `resolution` the channel broadcasts in (576, 720, 1080, 1088, 2160). A record also carries the timer settings that belong to the channel: `pre_minutes`/`post_minutes`, `epg_timing` (start and stop by the EPG running status, needs a PDC), `recording_format` (`ts`, `mpeg` or `audio`), and `radio: true` for an audio-only channel, which records format 0 and runs no after-recording task. Unset fields inherit the `timer` block. DVBMS reissues `channel_id` when it re-reads a transponder; a channel that is configured but missing is reported in `unavailable_channels` and skipped instead of stopping the cycle. The API refreshes names but does not add channels to this list automatically.
- `series.episode_patterns`: ordered regexes that decide whether an EPG title carries an episode marker. They feed two things only: the series/film split in the overview, and the episode identity of a recording. Rules cannot test them — a marker is too unreliable to decide a recording, and a title keyword that matches mid-title also hits unrelated programmes (`frühling` in "Ein Jahr auf unserer Erde: Frühling"). A title search names the series, exactly like a DVBViewer search without regex, which is a prefix match; anchor the pattern with `^(?:…)` to get that. The defaults cover `S01E02`, `(2/4)`, `(74)`, `(4402)`, `Staffel 3, Folge 12`, `2x07`, and textual `Folge`/`Episode`/`Kapitel`. They intentionally differ from the `movie_nfo_lib` filename patterns: file names cannot contain `/`, so Avior-Go writes `(2_4)`, while EPG titles use `(2/4)` and long-running daily soaps use five-digit counters. Invalid regexes are rejected at config load.
- `film_rules`: ordered include/exclude rules over supported EPG fields. `weekday` names the airing day in three English letters (`mon` … `sun`), so `regex '^(sat|sun)$'` records a weekly show on the weekend only. The GUI can add rules and conditions; the validated YAML editor exposes all configuration fields.
- `media.genre_keywords`: words this service adds on top of its own lists, mapped to the genre they decide (`doku: ["planet"]`). Only the words named here travel; a word added to the rules file for its own filing stays out until it is listed, and the usual mechanics apply - whole word, series part only. An unknown genre is ignored.
- `media.genre_rules`: optional path to the `config.yaml` of move_transcoded, mounted read-only. Only its decisions and facts are imported: `series_genre_overrides` (hand corrections) and `epg_genre_rules` (the genre words of the broadcaster's Info line). Its `filename_keyword_rules` stay where they belong - in that project they are one signal among several (series directory, EPG, pool presence), here a lone guess with exactly the words the curated built-in lists dropped. The matching stays strict - a rule word must match as a whole word and only against the series part before `" - "`, so an episode title cannot decide the genre and "Tatorte" is not a "Tatort". Curating the lists stays in that file; this service only reads them, and a missing file leaves the built-in rules in place.
- `media.search_paths`: absolute paths under `/media`. An inaccessible or incomplete scan is an error and blocks timer mutations; it is never treated as an empty library.
- `media.series_prefixes`: series banners a broadcaster prepends to a recording name while the EPG omits it, for example `Heiter bis tödlich` in `Heiter bis tödlich - Morden im Norden (3)`. Each entry is a case-insensitive regular expression matched at the start of the name, so spacing variants need one pattern each and metacharacters in a literal banner must be escaped. A recording whose name matches a configured banner is also indexed without it, so the plain EPG name finds it. Only the configured list is stripped, and only when the remainder still carries an episode marker; empty disables the second key.
- `media.series_banners`: series titles that a recording name carries in front of or behind the episode name, for example `42 - Die Antwort auf fast alles - Bist Du psychopathisch` and the same episode stored as `Bist Du psychopathisch - 42 - Die Antwort auf fast alles`. Each entry is a regular expression matched at either end; both recordings then answer to the bare episode name, so the second one counts as the existing copy. Two files that reduce to the same banner-free name confirm that name as an episode identity; a single one is still dropped unless it carries an episode marker.
- `media.quality_tier_pattern`: the suffix Avior-Go appends when it keeps a second, inferior copy - `(720p)`, `(720p, STEREO)`, `(1080p, 5.1)`. The planner strips it from a library file name to find the copy its own tier would have produced, so an airing whose recording already exists at that quality is not recorded again. The default matches `sd`, `hd`, `uhd`, `4k` and `720p`/`1080i` style markers with an optional audio layout; a year or an episode counter in parentheses is never stripped, because those separate different works. The value is compiled case-insensitively; an invalid or empty pattern fails the configuration.
- `media.refresh_known_recordings`: lets the quality policy decide about airings the library already holds, whatever the rules say. A rule names what is wanted; this switch covers what is already there. An airing whose recording fails the policy is recorded again - no usable log, a `log_include` hit from Avior's database, an airing in multichannel where the recording is stereo, or at least `quality.resolution_min_improvement_percent` more pixels - and only while the airing is not worse than the copy: Avior-Go never replaces a better recording with a worse one, so with `lower_quality_action = discard` an inferior airing is refused before a log problem can ask for it, with `keep` it is recorded once per quality level (the table below lists both) - while an acceptable copy stays and produces no plan row at all. An airing without a matching recording is never recorded this way, and neither is a title that airs on three distinct days: a magazine is not a film you refresh. Everything else needs a rule or the Include button. Always on: without it a broken copy of a title no rule mentions would never be recorded again, because no airing of it would reach the comparison.
- `media.new_window_days`: a work is "new" for this many days after it arrived on the share (default 90, 0 disables the state). "New" is computed from the file's arrival time, not stored per account: an unmarked work shows and lists as new until the window passes, and it stops on its own - no inbox anyone has to empty. The three states an account states remain stored facts (`To watch`, `Seen`, `No interest`); the mark editor offers exactly those, and the film database's "New" button clears a verdict instead of writing one. Rows imported with a stored "new" are migrated to absence once, keeping rating and note.
- `media.log_quality`: reads the recording `.log` beside a matched `.mkv`. The format is identified by the `Timer Name:` header line; the log supplies the encoding-error count (every `Errors: <n>` is summed, as avior-dedup does), the video resolution from the `PID ... Video` lines, and the audio layout from the recording start window. The last audio line in that window wins. A named layout decides (`5.1`/`5.0` surround, `stereo`/`2.0` stereo); otherwise the format does: MP2 and MP3 are DVB's two-channel formats and count as stereo, while AC3 without a layout and AAC stay unknown, because either layout is possible. A log with no recognisable audio line is unknown, never stereo. `resolution_pattern` and `audio_start_window_seconds` remain accepted for existing configurations.
  - `resolution_pattern`: regex with one capture group, applied to the `PID ... Video` lines.
  - `audio_start_window_seconds`: only the first N seconds after `Start` decide multichannel vs stereo, and the **last** AC3 audio-state line in that window wins (`AC3 Audio 5.1` → multichannel, `AC3 Audio Stereo` → stereo, `AC3 3/2` → multichannel). This mirrors avior-dedup's `is_multichannel_from_log()` so both tools reach the same verdict for the same file; 629 library recordings were verified identical.
  - The log is the only audio evidence: the service never probes the stream itself.
  - `log_include` and `log_exclude` are searched in the same region: the file's own log, **never** avior-go's report - from the `Module Results:` heading up to `Encoder Info:`, the dupe report and the `LogMatchModule:` line included. That block is a verdict about the file: it repeats the term that decided the previous run, so searching it would find every term on every processed file and refresh it forever. The `Encoder Info:` block *is* searched: its `Parameters:` line names the encode that produced the file (`-af aformat=channel_layouts=stereo`, `-c:v av1_qsv -global_quality:v`, `hevc_nvenc`). Avior-Go runs `LogMatchModule` in `Mode: include` (its own `config.json`): an include match wins over an exclude match and an exclude-only match keeps the file, so the service mirrors that - both lists are read, `include` decides.
- Existing configs must remove the obsolete `quality.duration_tolerance_percent` key; strict validation rejects unknown fields. Short-pool completeness uses the minute-based `maintenance.short_pools[].tolerance` bands instead.
- `timer.max_open_timers_per_movie`: maximum simultaneous active/future timers for a canonical movie. Candidates are spread across service dates before a second airing on one date is selected.
- `timer.all_audio_tracks`: DVBMS records the audio track DVBViewer defined as the first one for that channel — the `(AC3,deu)` in the channel name. Set this to `true` to record every track instead. A film rule can override it per rule with `all_audio_tracks: true`; the value reaches the timer as the `audio` parameter.
- `timer.reconciliation_interval_seconds`: automatic cycles follow the EPG refresh, because the plan cannot change while the snapshot is unchanged. The value is the minimum delay between two cycles and the retry delay after a failed one. Only a manual cycle (the Overview button or `POST /api/reconcile`) runs immediately. A config save, an exclusion and an inclusion are stored and apply with the next scheduled cycle, so no click starts a run of its own.
- `timer.freeze_window_minutes`: no cycle - scheduled or the manual button - edits, repurposes or deletes a timer whose recording starts now or within this many minutes (default 30, 0 turns it off). A late EPG correction arriving that close to the start would wreck the coming recording, so such a timer waits for the next cycle and counts as "frozen" in the report, the log and the status card. Slots that already ended stay deletable; adding a new timer for a slot that has not started stays allowed, because planning it cannot break one.
  A timer that has already started is only deleted once the airing stored with it ended plus this window: the Media Server was seen to report `Recording=0` and a slot that no longer covers the file while it was capturing, and the cleanup then removed the running timer.
  A third witness decides as well: the end of the airing in the plan's own EPG snapshot (`decisions.json`). Even when the stored slot and the media server's timer both say "over", a recording whose broadcast still runs is never deleted - on 30 November a running 3sat recording was cut at 14:15 because its reported slot had ended and the journal entry carried no stop; the snapshot knew 15:31. Every delete path (cycle, finished-timer cleanup, purge) consults this map.
- `timer.schedule_at`: daily start of the automatic cycle in `timer.timezone`, `"22:30"` for example. The cycle reads the EPG first and reconciles the timers afterwards; with the value set the EPG is refreshed in every scheduled cycle, because it is the only one of the day. Nothing runs outside that time except the retry after a failed cycle. Empty keeps the EPG-driven schedule the interval describes.
- Ownership of a timer is proven by its identity, not by its title: the timer's GUID, its id, an event identity this service retired itself (an edit moves the row to the new EPG event and keeps the old one as an alias), or the row's own event key. A signature match is the last resort, and only when it is unique. Without the alias step the leftovers of our own edits - DVBMS can keep a timer under the old event id - were shown and counted as foreign timers: 26 of them on one installation, all created by the service itself.
- `timer.parallel_deletes`: how many obsolete timers are deleted at once. DVBMS rewrites its timer database for every delete, which costs about 0.8 s; four concurrent deletes shorten the cleanup phase to roughly a third. Every delete is still verified against one refreshed timer list afterwards, so an unanswered call stays pending instead of counting as done. `1` restores sequential deletes. Adds and edits always run one at a time: they carry PDC monitoring, where order matters.
- `timer.timezone`: IANA timezone used to interpret DVBMS's local EPG times; initial example is `Europe/Berlin`.
- `llm`: disabled by default. When enabled, configure the model URL, model, minimum confidence, and `LLM_API_KEY`. The LLM sees supplied EPG text only and cannot call timer APIs.
- The Timers view lists only open managed and external entries, one list at a time, with the reason each timer exists and the movie cap. Every list shows the release year of the film or episode the timer carries, and both the timer list and the media library filter it as a range (`Jahr von` / `Jahr bis`); a year sort orders the loaded timers, the library asks the server. Both the timer lists and the EPG decisions can be narrowed to series or to one-off films; a title counts as a series when any configured `series.episode_patterns` entry matches it, or when it appears on at least three distinct days — `SOKO Wismar` or `Terra X` carry no episode marker, yet no film airs twenty times in three weeks. The API reports which rule applied in `series_basis`. Unresolved identities remain explicit and do not receive a guessed cap assignment. EPG decisions distinguish deterministic rules from LLM-derived classifications.
- Existing-film identity is the file name, because Avior-Go derives that name from title and Info line in the first place. The release year refines it for films only: when both sides state a year and they differ, the recording is treated as a different film and the airing is planned. Series are matched by name alone, because their Info line carries the episode name and the year there is the production year, not part of the episode identity. The Info line is not examined separately; `movie_metadata.metadata.extract_txt_metadata()` on the same-stem `.txt` supplies country, year and runtime. A file that cannot be matched by name does not suppress anything.

### Chat

The Chat tab answers questions about planned recordings, the library and the service
itself. It calls the prepared procedures and shows which one produced the answer, so a
reply can be traced instead of trusted.

Every turn is archived in `state/chats.sqlite`, and the tab has three controls:
*New chat* starts an empty thread (the running one stays archived), *Continue chat*
lists the archived conversations so one can be picked up again, and *Delete chat*
removes the open conversation after a confirmation. The archive keeps the newest 100
threads; a title comes from the first question.

The conversation travels with every turn: the client sends the thread it holds,
the service passes the newest `llm.history_messages` (default 30) of it to every
endpoint the turn reaches, so a switch mid-turn keeps what was said. The load
request carries no conversation at all - it is `/api/generate` with an empty
prompt, and the model is stateless, so it cannot displace the running chat.

**How to ask** beside the heading opens the help: what the assistant answers
(recordings, timer plan, EPG, recommendations by IMDb rating without the works
the account marked seen, wanted or not interesting), what it does not do (general
knowledge, guessing a missing rating, changing timers silently), and example
questions. A click on an example puts it into the question field, so the wording
can be adjusted instead of copied by hand.

Before a turn the service asks `/api/ps` on every host: the one that holds the
model answers "ready?" and the fastest wins; a host with a *different* model steps
back, because swapping costs more than asking the other instance; when no host
holds it, the first one is told to load it and gets `llm.chat.load_timeout_seconds`
(default 15; a 3.9 GB quantisation took 13 s).

Context fits by measurement, not by hope: with `qwen3:8b` (5.6 GB) the GPU holds
16384 tokens at 100 % VRAM and drops to 78 % at 32768; the smaller `qwen3:8b-iq3_m`
(3.9 GB) holds 8192 at 100 % and only 87 % at 16384. The cache grows by about
80 KB per token. Above the ceiling Ollama moves part of the model to system RAM
and answers several times slower, which is why the two endpoints carry different
`num_ctx` in `config.example.yaml`.

`llm.chat.ready_timeout_seconds` (default 5) bounds the readiness question
("ready?") that is asked of every host before a turn; the fastest answer wins and
the result is reused for 30 s. `llm.chat.timeout_seconds` (default 30) is the budget for the first attempt
against each host, `llm.chat.slow_timeout_seconds` (default 90) the budget for a
second pass when every host missed the first. Both are sized for reasoning off:
the heaviest question - a hundred films over seven days - is measured at 68 s. A host that holds the model in
memory is tried first, so a cold fallback does not pay the load time for an
answer the primary could give at once. The reply names the instance and the model
that produced it.

The model gets the current date and time in its system prompt. Without it a small
model invented a date range - asked what airs tonight, it searched October 2023 and
answered "nothing". Channel questions are answered by `planned_recordings` with its
`channel` parameter: the service filters, the model only phrases the rows.

The prompt also demands a self-check before the answer leaves: every title, date
and count has to come from the tool result of that turn, the stated count is the
tool's counting field (`total`, `count`, `library_count`), no row may appear
twice, and titles and paths are copied character for character. The last point is
not cosmetic - the search field splits on whitespace, so a typographic dash
pasted from an answer becomes a term of its own and finds nothing (`SOKO Potsdam
– Kalte` returns 0, `SOKO Potsdam - Kalte` returns the recording).

"Which recordings arrived" questions do not depend on the model at all:
`library_search` with `days` returns the finished answer as text in `rendered` -
the count from `total`, one line per recording with its file time, newest first,
titles verbatim. The prompt tells the model to print that block unchanged instead
of rebuilding the list; the same pattern `planned_recordings` already uses. On
top of the prompt the service checks the answer it receives: a line that appears
twice is removed and named, a stated count that differs from the result's only
counting field is appended as a correction, and every path that no tool of the
turn returned is marked as unverified.

Primary and fallback are configured separately, because they are usually different
hosts with different models:

```yaml
llm:
  chat:
    base_url: "http://192.168.178.65:11434"
    model: "llama3.1:8b-instruct-q5_K_M"
    api: openai
    fallback:
      base_url: "http://fallback-host:11434"
      model: "llama3.1:8b-instruct-q3_K_L"
      api: ollama
      num_ctx: 8192
  result_chars: 6000
```

`api: openai` posts to `/chat/completions`, `api: ollama` to the native `/api/chat`. Only
the native API honours `num_ctx` per request — the OpenAI-compatible path silently keeps
the model's own window, verified against Ollama: a 4224-token prompt sent with
`num_ctx: 512` through `/v1` still evaluated 4224 tokens, while `/api` refused it with
"exceeds the available context size (512 tokens)".

Environment (Komodo). The environment wins over the YAML file, so a stack that sets these
needs no `chat` block at all:

| Variable | Default | What it does | Set it to |
|---|---|---|---|
| `OLLAMA_CHAT_BASE_URL` | from YAML | host and port of the chat instance | `http://host:11434` |
| `OLLAMA_CHAT_MODEL` | from YAML | model that calls tools and writes German prose | a tool-calling model, e.g. `qwen3:8b` |
| `OLLAMA_CHAT_API` | `openai` | `ollama` posts to `/api/chat`; only that path honours `num_ctx` | `ollama` |
| `OLLAMA_CHAT_NUM_CTX` | model default | context window of the request, in tokens | `8192`; costs VRAM (qwen3:8b measured: 4k 5.30 GB, 8k 5.63 GB, 16k 6.28 GB) |
| `OLLAMA_CHAT_REASONING_EFFORT` | model default | how long the model may think; `none` = `think: false` | `none` — the same answer in 1.2–3.4 s instead of 12–37 s |
| `OLLAMA_CHAT_THINK` | — | another name for the same switch; `false` maps to `none` | leave unset when `…_REASONING_EFFORT` is set |
| `OLLAMA_CHAT_RESULT_CHARS` | `4000` | how much of one tool result reaches the model | `4000`; the request is trimmed to the window anyway |
| `OLLAMA_CHAT_HISTORY_MESSAGES` | `12` | how many messages of the thread travel with the next turn | `12` |
| `OLLAMA_CHAT_FALLBACK_*` | — | second instance, same names; inherits the reasoning switch when it has none | as needed |
| `OLLAMA_CHAT_TIMEOUT_SECONDS` / `…_SLOW_TIMEOUT_SECONDS` | 30 / 90 | first attempt / retry budget per endpoint | raise for a slow host |

Measured against the running instance: the system prompt costs ~3,000 tokens and the tool
schemas ~1,500, so an 8k window has ~3,700 left for history and one tool result. Thirty
messages plus 6,000 characters needed 9,211 tokens — 112 %, and Ollama truncates silently,
which showed up as the model pairing an episode number with the wrong title. 12 messages
plus 4,000 characters need 6,957 (85 %). Every request is trimmed to the endpoint's
`num_ctx` before it is sent, so these values are an upper bound, not a promise.

Without a `chat` block the classifier's pair answers. If an endpoint fails, the next one
serves the turn, and the reply names it (`served_by`).

Measured on this installation through the real chat loop, three questions, native
`/api/chat`, `num_ctx 8192`:

| Modell | Größe | think | Tool-Aufruf | Antwortzeit |
|---|---|---|---|---|
`qwen3:8b` | 5.2 GB | an | ja | 12–37 s |
`qwen3:8b` | 5.2 GB | **aus** | ja | **1.2–3.4 s** |
`qwen3:8b-iq3_m` | 3.9 GB | aus | ja | 0.9–3.6 s |
`llama3.1:8b-instruct-q3_K_L` | 4.3 GB | — | unzuverlässig im Loop | 1–6 s |
`spark-x2.5-4b-ctx8k-temp0` | 2.6 GB | — | teils XML statt `tool_calls` | 2.5–12 s |
`qwen2.5-coder:*` | 4.4 GB | — | **kein** Tool-Call | 2–7 s |

`reasoning: none` is the single biggest lever: qwen3 answers the same three questions
correctly in 1.2–3.4 s instead of 12–37 s. The shared library switches reasoning off the
same way for its plot comparison (`OLLAMA_REASONING_EFFORT=none` → native `think: false`,
OpenAI-compatible `reasoning_effort: none`). Both paths are implemented; the
OpenAI-compatible one drops the field and retries when a model rejects it with HTTP 400.

Models that write the call as prose or XML cannot drive the procedures: every fact would
be invented. `spark-x2.5-4b-ctx8k-temp0` sometimes returns
`<tool_calls><invoke name=…>` as text, `qwen2.5-coder` returns the JSON as text.

A reconcile is never started by the model: `offer_reconcile` only makes the interface
show a button with the measured duration of the last cycle, and the operator presses it.
`/api/chat/reconcile` refuses without `confirmed=true`.

### Prepared procedures for a chat client

`GET /api/procedures` serves a catalogue of the read-only procedures a language model
may call: `lookup` (one title or series across library, EPG and timers), `library_search`
and `planned_recordings`. Each entry carries its parameter list and the shape of its
result, so a client can be configured from the running service instead of a copy that
goes stale. `docs/procedures.md` explains the same for a human reader, including the
verdict rules (`planned`, `have_it`, `airing_not_planned`, `not_found`).

`recommend_films` answers "which films should I watch": it ranks the library by the
IMDb value the film database scraped and leaves out what the signed-in account
marked seen, to watch or not interesting. The rating arrives with the works list
(`/api/collection/works`, stored in `state/works.sqlite`), so no `.nfo` is read at
question time; a film the film database has no rating for is not guessed - the
answer counts it as unrated.

### Duplicate handling mirrors Avior-Go

The service must not record what Avior-Go would then throw away, so the
"acceptable copy exists" question is answered with Avior-Go's own rules, read
from its MongoDB every cycle.

**Which file counts as the same work.** Avior-Go compares names, not titles: the
extension is dropped, every entry of `Avior.duplicate_strip_patterns` is removed
as a case-insensitive regex, and what remains is reduced to lowercase letters
and digits (`media.DuplicateKeyFor`). "Terra X - Mars" and "Mars" are therefore
the same work. The service applies the same key to the file name it would write,
in addition to its own name index, so a recording stored under a stripped prefix
is still found. An entry that does not compile is skipped; it cannot widen a
match.

**What happens with that duplicate.** The two quality actions describe Avior-Go's
behaviour, and they decide whether a timer is worth creating:

| Situation | Avior-Go | Timer |
|---|---|---|
existing `.log` missing or without the `Timer Name:` header | refresh | **create** |
`Errors:` sum in that log greater than zero | replace | **create** |
log contains an `Avior.log_include` term | replace | **create** |
new airing is better (resolution or audio, or both) | `higher_quality_action` | **create** for `replace` and for `keep` |
new airing is worse, `lower_quality_action = discard` | discards the new file | **none** |
new airing is worse, `lower_quality_action = keep` | keeps it beside the copy | **create**, once per quality level |
quality neither better nor worse, or not comparable | drop the new file | **none** |

`lower_quality_action` accepts `discard` and `keep`;
`higher_quality_action` `keep` and `replace`. A worse recording is never used to
replace the copy — Avior-Go discards it or keeps it as a second, inferior file —
and a better recording is never discarded. Avior-Go defaults to
`lower=discard` and `higher=replace` when a collection is empty; an unknown value
is rejected at load time instead of silently behaving like one of them.

Audio is compared before resolution, and only by layout class: multichannel
(5.0 or 5.1) against stereo, never channel counts. A clear difference in the
soundtrack therefore ends the comparison. A resolution counts as better only when it improves the pixel
count by `quality.resolution_min_improvement_percent`; any drop counts as worse.

Only what is known before the recording is compared: the airing's EPG resolution
and audio tags against the existing recording's log. Avior-Go's own modules run
on the finished file — its audio, its length, its errors — so they cannot and
must not be reproduced here. The service only decides whether Avior-Go receives a
file for the encode queue at all.
A better airing is scheduled individually, so a 720 airing is never recorded just
because another channel is 1080; the reason names what Avior-Go does with the
file — `replaces the existing copy` or `kept beside the existing copy`. It also
states both sides exactly, so the row can be checked without opening anything:
`existing copy is stereo at 1280x720; the airing offers 5.1 at 1920x1080`. An
erroring copy names its count and its quality: `existing copy has 2 error(s)
(stereo at 1280x720)`. Only facts the log, the file metadata and the EPG
actually carry appear — an airing without audio tags is described by its
resolution alone. An airing that already has a timer carries the same reason:
the timer plan and the timer overview name what the recording replaces or keeps
beside, not the fact that a timer exists; without any copy the row says
`new matching movie`.

A worse airing follows `lower_quality_action`. With `discard` it is not
scheduled: Avior-Go would throw the file away, so the timer is wasted. With
`keep` it is scheduled once per quality: Avior-Go keeps the new file beside the
better copy under a tier name that also states the audio layout
(`Alles gelogen (720p, STEREO).mkv`), and that copy then covers every later
airing at 720p stereo, so no further timer is planned for it. A new quality
level is recorded once, and `max_open_timers_per_movie` still caps the plan.

With `lower_quality_action = discard` the best copy settles the question: a
second-tier log problem cannot justify a recording that would be discarded. With
`keep` the other copies are compared too, so a broken tier copy still justifies
one.

The comparison covers every copy of the film, including the ones whose name
carries a quality tier (`FilmeHD1/Little Big Man (720p).mkv` beside
`FilmeHD3/1080/Little Big Man.mkv`). Avior-Go writes that suffix itself when a
kept recording would collide with a better copy, and names the audio layout
after it - `(720p, STEREO)`, `(720p, 5.1)`, `(1080p, 2.0)` - so every form is
stripped. Only
`(sd)`, `(hd)`, `(uhd)`, `(4k)` and `(720p)`, `(1080i)` style markers are
stripped, never a year: a year in parentheses separates two different films.
The suffix must stay in Avior's own duplicate key, because it is what keeps a
second, inferior copy from colliding with the first.

Post-recording encoding, replacement and the `.obsolete` move stay Avior-Go's
job; the service only decides whether an airing is recorded at all.

Operator decisions outrank the rules and are stored in the state database, so they survive restarts:

- **Excluded series** — set from the Excluded view or from any timer row. The series identity is the title without its episode marker, so every episode is covered. An exclusion blocks a broadcast even when a rule would include it and even when it was selected by hand.
- **Included broadcasts** — picked in the timer plan view, filtered by channel, title and date range. An included broadcast is recorded whatever the rules decide, except when its series is excluded. Picking an episode includes the whole series, because one episode stands for every episode; a broadcast without an episode marker is included under its own film identity and does not cover anything else.

The identity gate still runs first: an airing whose EPG Info line carries no release year, or whose `.txt` sidecar does not corroborate title, year and runtime, stays `unresolved` and produces no timer.

### Consolidate a series that lives in two genre folders

`tools/consolidate_series_dirs.py` gathers a series whose recordings sit in more
than one genre folder into the folder that already holds **the most episodes**.
It only renames within the share (`os.rename`): nothing is copied and nothing is
deleted, so the operation cannot lose a file. Sidecars (`<Name>.nfo`, `.txt`,
`.log`, `-poster.jpg`, `-fanart.jpg`, …) travel with their recording; anything not
claimed by a recording stays where it is.

```sh
python tools/consolidate_series_dirs.py                 # dry run: writes the plan only
python tools/consolidate_series_dirs.py --apply         # performs the renames
python tools/consolidate_series_dirs.py --undo <*.undo.json>
```

Safeguards:

- an existing target name is a **conflict**, never overwritten - the file stays where it is,
- every planned rename is written to the undo file **before** it runs; `--undo`
  moves the files back and verifies each one,
- every rename is verified afterwards (target present, source gone, size equal),
- the batch folders `1080`, `failed` and `Re` are never treated as series,
- the protocol (`series-consolidate-*.md`), the full plan (`*.plan.json`) and the
  undo file (`*.undo.json`) land in `state/consolidate/` (override with `--reports`).

### Replace saved-search timers with the rules

`tools/external_timer_audit.py` captures the foreign timers, deletes them and
audits what the rules record instead. Three commands, in this order:

```sh
python tools/external_timer_audit.py snapshot --out external.json
python tools/external_timer_audit.py delete --from external.json --confirm
# wait for a reconciliation, then
python tools/external_timer_audit.py audit --from external.json --csv audit.csv
```

`snapshot` is read-only. It stores every external timer with the EPG event it
belongs to and the decision the service made for it, so the file stays evaluable
once the timers are gone; airings that are no longer in the EPG snapshot are
marked as such.

`delete` removes exactly the ids in the snapshot and writes what happened to
`external.json.deleted.json`. It talks to DVBMS directly because the service
never deletes foreign timers on its own, so it needs `DVBMS_USER` and
`DVBMS_PASS`; the server URL comes from `/api/config`. Without `--confirm` it
only prints the count.

The tool ships in the image (`/app/tools`), so the deletion runs inside the
container and uses the credentials the stack already provides — they never have
to be typed into a shell:

```sh
docker exec avior-mediamanagement python tools/external_timer_audit.py \
    --service http://127.0.0.1:8080 \
    delete --from /state/external-timers.json --confirm
```

`audit` compares the snapshot with the state after a reconciliation. Per airing
it shows whether a timer exists now (`add`/`keep`) or why not (`skip` for a
library copy, `exclude` for a rule, `unresolved` for no rule). The summary groups
by movie and reports three things: movies with uncovered airings, movies whose
covered airings exceed the cap of two, and movies whose covered airings share a
single day. Before the deletion every airing the saved searches covered counts as
covered, which is what makes the difference visible.

## Driving the service from the command line

Every button in the GUI is an HTTP call, so anything the GUI does can be scripted.
The base URL is `http://<unraid-host>:10015`; the running service describes itself at
`GET /docs` (Swagger UI, with *Try it out* for every endpoint) and `GET /openapi.json`.

There is no authentication. The service assumes it is reachable only from the LAN,
next to DVBMS and the media share; do not publish the port.

### Cycles

All cycle endpoints answer with the document the overview renders: `status`,
`last_run_at`, `phase_timings`, `reconciliation_sections`, `timers_added`,
`timers_edited`, `timers_deleted`, `timers_skipped`, `timers_reclaimed` and
`reconciliation_conflicts`.

| Endpoint | Runs | Reads | Writes |
| --- | --- | --- | --- |
| `POST /api/reconcile` | the full cycle | channel list, EPG when the snapshot is stale, library scan | timers, journal, run history |
| `POST /api/replan` | classify, plan and commit | stored EPG snapshot, cached library index, timer list | timers, journal, run history |
| `POST /api/replan?dry_run=true` | classify and plan only | same | nothing; the plan is the answer |
| `POST /api/chat/reconcile?confirmed=true` | the full cycle, for a language model | same as `/api/reconcile` | same |

`POST /api/chat/reconcile` without `confirmed` is refused with `409` and returns the
measured cycle duration and the EPG freshness the caller should have quoted first.

Two switches extend a replan: `refresh_epg=true` fetches the EPG before classifying and
`scan_library=true` rescans the media roots. Neither is needed after a rule change,
because the rules are evaluated against the stored snapshot.

```powershell
# Windows, PowerShell
Invoke-RestMethod -Method Post "http://192.168.178.75:10015/api/replan?dry_run=true"
```

```bash
# Unraid shell: the counters, without the rest of the status document
curl -s -X POST "http://192.168.178.75:10015/api/replan" |
  jq '{timers_added, timers_edited, timers_deleted, timers_skipped}'
```

Measured on the live installation: a full cycle takes 4 to 8 minutes, a replan about
two (classify ~26 s, plan ~40 s, commit ~50 s for roughly 600 writes), a dry run about
a minute. The commit dominates both, because DVBMS rewrites its timer database per
change. Cycles are serialised by one lock, so a second call waits for the running one
instead of interleaving with it. Every cycle, including a dry run, writes a row to the
run history.

### Configuration and lists

| Endpoint | Body | Effect |
| --- | --- | --- |
| `PUT /api/config` | `{"yaml": "<the whole file>", "revision": "<fingerprint from GET>"}` | saves and applies at once, starts no cycle; a stale `revision` is refused with `409` |
| `POST /api/exclusions` | `{"timer_id": "400358"}` | excludes the series of that timer and removes the timer |
| `POST /api/exclusions/name` | `{"label": "NaturNah"}` | excludes a series by name, with no timer to start from |
| `DELETE /api/exclusions/{key}` | - | drops an exclusion |
| `POST /api/includes` | `{"items": [{"key": "...", "label": "..."}]}` | records broadcasts the operator picked; the next cycle plans them |
| `DELETE /api/includes/{key}` | - | drops an include |

### Timer cleanup

These delete timers, so each one exists for a specific mess and nothing else calls it.

| Endpoint | Body | Removes |
| --- | --- | --- |
| `POST /api/timers/purge-unreported` | - | managed timers whose journal kept no reason, then reconciles to recreate what is still wanted |
| `POST /api/timers/delete-duplicates` | - | managed timers that repeat an airing another managed timer covers |
| `POST /api/timers/delete-redundant-external` | - | foreign timers that duplicate a timer this service manages |
| `POST /api/timers/delete-external` | `{"timer_ids": ["..."]}` | the listed foreign timers, after the operator confirmed the count |

`GET /api/timers/redundant-external` lists what the third endpoint would delete, so the
count can be checked before the call.

### Rules, chat and reads

| Endpoint | Body | Answers |
| --- | --- | --- |
| `POST /api/rules/preview` | `{"rules": [...]}` | how many airings each rule matches, using the real engine |
| `POST /api/rules/regex-suggest` | `{"description": "...", "pattern": "", "examples": []}` | a draft regex, compiled and checked against the examples before it is offered |
| `POST /api/chat` | `{"messages": [...], "chat_id": "<optional>"}` | one chat turn over the prepared read-only procedures; without `chat_id` a new archived conversation starts, and the response returns its `chat_id` |
| `GET /api/chats` | - | the archived conversations, newest first |
| `GET /api/chats/{id}` | - | one archived thread with its messages |
| `DELETE /api/chats/{id}` | - | removes one archived conversation |

`GET /api/llm-context` serves the glossary a chat client needs: what *Media-Library*
means (all recordings under `media.search_paths`), what a *managed* timer is, what
each `reason` text says, and which file or service holds which number. The
document lives in `src/avior_mediamanagement/llm_context.md` next to the code it
describes, and a test fails when a tool is missing from it.

The read side - `status`, `channels`, `decisions`, `timers`, `library`, `lookup`,
`planned`, `exclusions`, `includes`, `history`, `runs`, `runs/{id}`, `procedures` - is
`GET` only and mutates nothing, which is why a chat client may call it without
confirmation.

## A query that finds nothing says what it probably meant

Every search compares exactly, so a misspelt name used to come back as a clean
zero — and a zero reads as "the data is not there". Each of these tools now
returns `suggestions` plus a `hint` when nothing matched, ranked on the same keys
the search itself uses, so a suggestion always works when tried:

| Tool | Source of the suggestions |
|---|---|
| `library_search` | the recordings in the index |
| `lookup` | EPG titles, timers and recordings together |
| `planned_recordings` | the open timers |
| `series_episodes` | the series names in library, EPG and timers |
| `include_broadcast` | the titles in the EPG snapshot |

```
"in aller freundchaft"  -> 0 hits, suggestions: ["In aller Freundschaft"]
```

An empty `suggestions` list is the honest answer: the broadcast really is absent.

## What the model actually receives

A tool result used to be cut at a fixed number of characters, which sliced the
JSON in the middle of a row. Asked for the 327 episodes of a series the model got
6000 characters of broken JSON and answered from whatever it could still parse —
which is how a library question came back with guide titles.

The full result goes out when it fits. When it does not, the model receives a
view with as many rows as the budget allows, the counts, `rows_of`, `rows_shown`
and `truncated_for_model: true`. Measured on a live result of 106 060 characters:
30 of 327 rows, 5 720 characters, valid JSON.

## The text files beside a recording

Every recording has siblings: `<name>.txt` (DVBMS's metadata), `<name>.log` (the
recording log), `<name>.nfo` and `<name>.plot.txt` (the scraper's result). The
Media Library shows a **Text** button per row; it opens the ones that exist, and
switching between them costs one request each. A fifth entry, **Description**, is
not a file: it is the plot ("Description=" in the .txt, "|" turned into line
breaks), and for recordings without a sidecar the paragraph the old log carries in
its header.

`GET /api/library/sidecar?path=…&kind=txt|log|nfo|plot|description` answers with the file
itself, capped at 500 kB. The path must be a recording the last scan found -
anything else is refused with 404, so the endpoint cannot be used to read files
outside the library.

## Language

The GUI speaks **English** and **German**. The switch sits in the top bar (`EN` ·
`DE`); the choice is kept in the browser, so the next visit opens in the same
language. A fresh browser starts in whatever `navigator.language` asks for —
German for `de-*`, English otherwise.

Nothing is fetched or configured for this: the English text is the key of a
static map (`frontend/src/i18n.ts`, `frontend/src/i18n.de.ts`). A string that
has no German entry falls back to English, so a new label can never render
empty, and a test keeps the placeholders of both languages identical
(`{count}` in English stays `{count}` in German).

Server-written text — reasons, timer actions, log states — is translated on the
client as well (`tServer`), because the backend cannot know the locale of a
request. Rule ids, channel names and file names stay as they are.

## Buttons and status

Every list offers the same actions with the same look, so an action is never
mistaken for a value:

| Control | Shape | Meaning |
|---|---|---|
| **Play** | filled (tonal), primary, with a play icon | starts the recording |
| **DESC** | outlined, with a text icon | the plot — from the `.txt`, the `.log` header or the EPG |
| **RECINFO** | outlined, with a document icon | the text files beside the recording; the dialog names the file and its full path on top |
| **Files** | outlined, with a document icon | the text files of the existing copy the plan compared against (Timer plan only) |
| **Move** | outlined, with a folder icon | moves the recording, or the whole series folder, to a genre folder; the picker offers the **first level under `/media/tv`** only (`FilmeHD`, `KrimiHD`, …). The series catalog carries the same button on every row: one click moves the series **directory** with all its episodes |
| **Exclude** | outlined, red | removes the timer (Timers only) |
| **Clear filters** | icon only, with a tooltip | resets every field of the bar it sits in |
| `Scheduled` · `Recording` · `Completed` | **chip**, pill-shaped | a state, not an action |

A button appears only when it can do something: Play needs a recording (a timer's
recording only exists once it ran), DESC needs a known plot, RECINFO needs a file
beside the recording.

A row that already sits on a list says so in the place the action would take: an
included broadcast carries "In der Liste" where *Aufnehmen* was, a title on the
exclude list carries the same state where *Ausschließen* was. The other action
stays available, so the row can still move to the other list.

Every list that has a plot behind a row keeps it behind DESC - the candidate
decisions included. A three-line plot under the title made one airing as tall as
five, and the operator reads titles, not summaries.

A timer row names the file Avior-Go will write and, as soon as the library holds
that recording, prints its full path beneath it — the file is visible in the list
instead of only behind DESC. Nothing else in the row is hidden: the plot stays one
click away because it is long, not because the time or the path are.

The timer overview shows the stored timer start in its own **Timer start** column
and a soundtrack for every row in **Audio**: `5.1`, `5.0` or `2.0`. Each value has
a stated origin, named by the cell's tooltip: the airing's EPG when it states one
(few channels do - 3.8 % of the snapshot; Das Erste 15 %, arte 0 %), otherwise the
recording of the same work in the library, otherwise the other episodes of the
series, otherwise stereo is assumed and labelled as such. A dash was the honest
answer before, but it left 96 % of the rows without a statement. **State** is
shown only in the search results, which also list completed timers; the timer
list holds open timers only, so it drops the column and marks the row that is
being recorded with an "Aufnahme" chip next to its title. The reason column shows
the **current plan's** verdict for that airing; only when the airing has left the
EPG snapshot does it fall back to the journal text written when the timer was
created. Every column sorts:
click a header to sort ascending, again to reverse; a row without a value sorts
last in ascending order.

## Cleaning the recording drive

The tab **Clean Recording drive** holds housekeeping tasks that work on the share
and never on `/media`. The first task is *Duplicate recordings in the pool*: it
compares the folder DVBViewer writes failed recordings into against the library
index and moves what the library already holds.

Each task is one card whose heading names the pool folder; the pool and recycle
bin paths sit as chips at the right end of that heading, so they describe the task
without a second block above its table.

```yaml
maintenance:
  recording_pools:
    - source: "/recording_pool/TooManyErrors"
      archive: "/recording_pool/.Recycle.Bin/TooManyErrors"   # default: <source>/_archive
      move_target: "/recording_pool/Manual"                   # default; second button
    - source: "/recording_pool/rec_too_short"
      archive: "/recording_pool/.Recycle.Bin/rec_too_short"
      move_target: "/recording_pool/re_encode"                # default for short pools
```

A selection has two destinations: the recycle bin (the archive above) and the
`move_target`. The second button names that folder; the duplicates list offers the
recordings the library does not hold ("unique") as selectable rows as well, so a
manual pass can take them too.

Every entry is one task in the tab with its own archive; a folder is scanned and
moved independently of the others.

The compose file mounts the share as `/recording_pool:rw` — the only writable
path besides `/config` and `/state`; the media roots stay read-only.

**Pool quality compares picture resolution and audio layout, not recording runtime.**
The short-pool Length check is separate: it compares actual recorded duration with
the planned EPG slot and marks a file too short only when the shortfall exceeds
its configured tolerance. Defaults: 2 minutes for slots up to 10 minutes, 3 up to
60, 4 up to 90, 5 up to 120, and 6 for longer slots.

Current name matches place pool recordings under "Film in the library" regardless
of quality; "Not in the library" contains only recordings without a current
match. "Existing verdict" judges the matched library copy and never changes
group membership.

The verdict is strictly a property of the two files: "better" means the copy is
the better one, "worse" the reverse, "equal" when neither wins. Audio layout
class decides first (multichannel against stereo, never a channel count), then
the picture (20 % more pixels is better, any drop worse). Log error counts are
not part of it - they describe the pool file, not which of the two is the better
one. `lower_quality_action` and `higher_quality_action` decide what Avior-Go
does with a file and never change the verdict.

A move carries every file of the recording — `.ts`, `.log`, `.ts.INFO.log`,
`.txt` — so the archive never holds half a recording. Nothing is deleted and
nothing is overwritten: an existing file in the archive blocks the move instead.
The move re-scans first, so a recording that became unique since the browser
loaded the list cannot be moved by a stale click.

Both actions are read from the index of the last cycle; run one cycle after a
scan if the library changed. `GET /api/maintenance/pools` reports the scan of
every configured pool, `POST /api/maintenance/pools/move` takes `source` and
`stems` and moves them into that pool's archive.

The verdict compares the library copy with the pool recording of the same work
and names the copy: "better" when it is the better file. Audio layout class
comes first, then the picture. The copy is judged by its own `.log`, exactly
like an airing is; only a copy without a readable log is probed. A library file
is a re-encode - an AV1/Opus conversion of an `AC3 Audio Stereo` recording
reports 5.1 channels in the stream, and that encoder-made layout must not decide
a comparison.

The rows offer a play button where a playback target covers the path. The pool
is not under `/media`, so its prefix belongs in the map:

```yaml
playback:
  targets:
    - name: desktop
      template: "dvbplay://{{path}}"
      path_map:
        "/media": '192.168.178.75/media'
        "/recording_pool": '192.168.178.75/recording_pool'
```

## Recordings that ran too short

A second task in the same tab compares what was recorded with what its `.txt`
planned:

```
planned   = Duration=… in the .txt          (from the EPG)
recorded  = last elapsed value in the .log  (what DVBViewer actually wrote)
shortfall = planned - recorded
```

The accepted shortfall grows with the slot, so a five minute gap is fatal for a
45 minute episode and harmless for a two hour film:

```yaml
maintenance:
  short_pools:
    - source: "/recording_pool/NewFileTooShort"
      archive: "/recording_pool/.Recycle.Bin/NewFileTooShort"
      tolerance:
        - { below_minutes: 10, minutes: 2 }    # up to 10 min  -> 2 min
        - { below_minutes: 60, minutes: 3 }    # up to 60 min  -> 3 min
        - { below_minutes: 90, minutes: 4 }    # up to 90 min  -> 4 min
        - { below_minutes: 120, minutes: 5 }   # up to 120 min -> 5 min
        - { minutes: 6 }                       # longer       -> 6 min
```

The bands are inclusive. A recording is moved when `shortfall > tolerance`; one
inside the tolerance stays, and so does one whose `.txt` or `.log` cannot be
read — the task reports those under "could not be measured" instead of guessing.

Shortfall and library presence are independent. A too-short recording with a
library match remains under "Film in the library", with its comparison verdict.

A recording inside the tolerance that beats at least one matching library copy is
not offered for a move: its file is the one the plan keeps. The protection
follows the verdict above and nothing else.

Live first run on `/recording_pool/NewFileTooShort`: 52 recordings, 13 flagged,
39 kept.

The folder name is that module's log line, not this card's verdict.
`DuplicateLengthCheckModule` refuses a new recording with "new file too short for
replacement" when it ran shorter than its planned runtime by more than the
tolerance for that length - the bands above, one comparison, against the slot
only. Nothing is compared with another copy of the film. The module still exists
in Avior-Go but is switched off on the running installation, so new reports no
longer carry that line; the card shows it when an older report has one.

Whether the library already holds the film is a separate question, and the card
asks it separately ("Film in the library" / "Not in the library"). A recording
that entered the folder under the older percentage rule can pass the length check
today; it stays unique when no copy exists.

The summary chips filter the table. Short-recording tasks open on the
`Shorter than planned` filter; duplicate tasks open on the `Film in the library`
filter when matches exist.

## What the library indexes

`.mkv` and `.mp4` under the configured roots. Both are searched, listed and
playable; only `.mkv` counts as an existing acceptable copy when the planner
decides whether an airing is recorded again. An `.mp4` of the same film therefore
shows up in the Media Library without stopping a recording - Avior-Go writes
`.mkv`, and that is the copy the comparison is about.

The Overview's global search also lists `.ts` files from `media.pending_paths`
under **Recording drive**. These stay separate from the indexed library; when a
pending recording's Avior name matches an indexed `.mkv`, its row says **Same
Avior name in library** and shows the existing path. This is a name match only,
not a decision to keep, replace or discard either version; quality policy is a
separate check.

Personal ratings, watch status and notes belong to the persistent Media Library
entries, not temporary recording-drive files.

Recording Drive rows include the audio layout from the recording log: `5.1` or
`2.0`; an unavailable or undecidable layout displays as `—`.

For pending recordings, general `.txt`/`.log` metadata MUST use
`movie_nfo_lib`'s `movie_metadata.metadata.extract_txt_metadata(base_path)`;
`base_path` is the shared stem without a sidecar suffix. MUST NOT duplicate its
field parsing locally. The pending scanner requires `.txt` for Avior's Info
line; the shared extractor supplements a missing year from `.log`. Cache
freshness tracks the `.ts`, `.txt` and `.log` mtimes. App-local log parsing is
reserved for facts the shared extractor does not provide, such as recording
audio/video quality. **RECINFO** displays the raw `.txt` and `.log` files.

Recorded date/time uses `.txt` `Date=` plus `Time=` when both are present. If
`Date=` is absent, `.txt` `Created=` (including its time) is used; older `.log`
headers provide only a date. If neither sidecar provides a date, the field stays
unset.

The Overview's **Added from/to** filters also apply to these recording-drive
rows, using their recorded date from the same sidecar metadata.

Every visible **Year** column sorts ascending on the first click and descending on
the second. Search results sort by year before paging, so the order covers all
matching rows, not just the current page.

## The search field

The Media Library, overview cross-search, timer list, timer plan, and chat search
tools use the documented Everything-compatible syntax. The **Series name**
field selects one series; its suggestions use a typed text fragment.

A filter bar keeps its fields on one line wherever the window is wide enough. The
fields carry the width their content needs — four digits for a year, a date for
`Von`/`Bis`, the rest for a title — and the reset is an icon, so the bar does not
spend a row on a button. Only a bar with more controls than fit wraps, and then
without cutting a label. The timer and decision lists filter in the browser and
support terms, `|`, `!`, quotes, and whole-name `*`/`?` wildcards. `path:`,
`ext:` and `dm:` require file metadata, so those terms are ignored in these
lists.

The Overview cross-search and Media Library filter, count and order matches from
the complete scanned library before pagination. Names and file times come from
the scan snapshot; recorded date/time, genre, sidecar release year and Info
line, duration, resolution, audio layout, log state and errors come from a
metadata index. A background worker enriches it in bounded batches only after a
full reconciliation with a library scan (`scan_library=true`) or an explicit
Media Library rescan. On service startup, matching SQLite rows are restored
without opening sidecars; missing rows remain pending until an allowed scan.
Both views show active progress or pending status. Metadata-filtered totals are
approximate and metadata-based ordering provisional until enrichment finishes.
Metadata rows are keyed by path and video-file mtime, so a change to only a
`.txt` or `.log` sidecar does not refresh indexed metadata.

| Input | Meaning |
|---|---|
| `wilsberg jahre` | every term must match — whitespace separates them |
| `wilsberg\|tatort` | either term (the `\|` is a plain `|`), spaces around it are allowed |
| `!trailer` | not this term |
| `"in aller freund"` | a phrase, spaces and all |
| `Z*` · `*Z*` · `*Z` | a wildcard pattern matches the whole name: starts with Z, contains Z, or ends with Z |
| `ext:mkv` · `ext:mp4\|mkv` · `ext:jpg;png` | the file ends with that extension |
| `*.mp4` | the same question in Everything's shorthand |
| `path:FilmeHD3` | match the full path, not just the file name |
| `path:/media/**/Z*` | `**` can cross path separators |
| `dm:7d` · `dm:today` · `dm:2026` · `dm:2026-10` · `dm:2026-10-31` | changed within that window |

Plain words match anywhere in the name and ignore case. `dm:` is the modification
time the scan stores, the same field the "Added" filter uses; a recording whose
time is unknown never matches a `dm:` term. `docs/search.md` lists every option
with examples, and the question mark beside each search field shows the same list
in the GUI.

This is the supported Everything-compatible subset, not Everything's full
search language. `regex:`, `content:`, `size:`, `date:`, `dm:` alternatives
such as `datemodified:`, and the `folder:` / `file:` split are not implemented.
The size is indexed but not present in the rows a search returns.

### What each field searches

| Field | Searches | Understands |
|---|---|---|
| Media Library · Title or series | file name, with `path:` the full path | all of the above |
| Media Library · Genre / Root / Log status / Added | a separate filter each | — |
| Series · Series name | exact series selector; suggestions match a typed fragment | not a query field |
| Timers · Title, subtitle or series | title and subtitle of every timer | terms, `|`, `!`, quotes, `*`, `?`, `**` |
| Timer plan · Title or subtitle | title and subtitle of every airing | terms, `|`, `!`, quotes, `*`, `?`, `**` |

The three lists that filter in the browser search the text they show; `path:`,
`ext:` and `dm:` have no relevant data there, so they only work in the Media
Library and chat tools.

The **Timer plan · Title or subtitle** field suggests titles and subtitles while
you type: the menu narrows to the matching values (up to 50) and stays closed
when the field is clicked without a keystroke, so an existing filter can be
edited instead of the whole snapshot popping up. An empty field suggests
nothing.

### Examples

Media Library:

| Query | Finds |
|---|---|
| `wilsberg jahre` | every Wilsberg whose name also carries "jahre" |
| `wilsberg\|tatort` | every Wilsberg and every Tatort |
| `!wilsberg dm:7d` | what arrived in the last week, Wilsberg excluded |
| `path:FilmeHD3` | everything stored in that folder |
| `"in aller freund" dm:2026-10` | the series, limited to October's arrivals |

Series:

| Query | Finds |
|---|---|
| `in aller` | the series *In aller Freundschaft* — two terms, both in the name |
| `wilsberg\|tatort` | whichever of the two the name contains |
| `!wilsberg in aller` | series whose name carries both words but not "wilsberg" |

Timers and the timer plan:

| Query | Finds |
|---|---|
| `tatort` | every timer or airing that carries the word |
| `polizeiruf\|tatort` | either of the two |
| `tatort !wiederholung` | Tatort rows without "wiederholung" |
| `"die sendung mit der maus"` | the phrase as one piece |

Chat:

| Question | Call the model makes |
|---|---|
| "welche Spielfilme kamen diese Woche" | `library_search(kind="spielfilm", days=7)` |
| "gibt es Wilsberg-Folgen von letzter Woche" | `library_search(q="wilsberg", days=7)` |
| "läuft heute Tatort" | `lookup(q="tatort")` |

## The Media Library tab

The recording index the last scan built, browsable with the filters the other
lists have: title fragment, genre, root, log status, length, arrival window, release
year (`Jahr von` / `Jahr bis`), page size and paging.

The tab has three subviews: **All** is the recording index, **Series** is the
catalog, and **Series Episodes** keeps the existing per-series view of library
episodes, planned recordings and upcoming airings.

The series **folder** wins over the sidecar when its name begins the file name:
`KrimiHD/Der Bozen-Krimi/Der Bozen-Krimi Zuendstoff.mkv` is one series
"Der Bozen-Krimi" with every film as an episode, although each sidecar Title
names only its own film. A folder that does not begin the file name (`FilmeHD3`
beside `American Beauty.mkv`) stays a batch folder and names nothing.

The catalog shows one row per recorded series **with at least two distinct
episodes**; a work with a single recording is a film and stays out of this list
(its copies in different quality tiers collapse into one episode, so they cannot
count as two). The `.txt Title=` field
is the primary series name, including full titles containing ` - `. If it is
empty, `.txt Series=` is used as a fallback; a conflicting `Series=` value does
not override `Title=`. Without either value, a configured episode marker can
establish the series; an unmarked main title is recognized after it appears in at
least three indexed recordings. A dash alone does not promote a one-off title. A
marker-bearing later segment remains the series identity for a spin-off.

**Series Episodes** matches the name the way the planner does, and the name field
then shows the series it resolved to: asking for “1937 - Das Ende der Unschuld
(1/2)” answers “1937 - Das Ende der Unschuld — 2 episodes”. The `(1/2)` names the
part, not the series. The suggestions in that field prefer the sidecar's series
name over the file head, so a two-part film is offered under its real name and
not under the “1937” before its first dash.

After this change, cached metadata without a series-name source marker is
re-read in the background when its video modification time still matches, so
previously indexed `Series=` values are replaced by `Title=` where available.
New or changed files remain pending until a library scan.
Episode totals count distinct normalized episode titles, not file copies. For an
already recognized series, a terminal four-digit year after the episode title is
excluded from episode identity: `Morden im Norden - Am Abgrund` and `Morden im
Norden - Am Abgrund (2024)` are one episode. A `.txt` description may corroborate
a match, but it is not an exact- or semantic-similarity key; runtime identity is
the recognized series key plus the yearless normalized episode title. Sidecars
are metadata, never separate episodes.

Genre, inclusive release-year, account-specific Mark Status and inclusive
Recorded-date filters combine with AND for one recording. A series appears when
at least one recording matches every active filter. Missing year or recorded
date values do not match an active corresponding range. Displayed season and
episode counts still cover every indexed episode of that series; seasons are
counted only when a configured marker supplies the season number, and an unknown
count displays as `—`. Metadata-backed filtered totals remain approximate until
the background index completes.

The **Series name** field searches the catalog by name (substring, case-insensitive,
600 ms after the last keystroke) - "bozen" finds "Der Bozen-Krimi". The chip beside
the subviews counts the catalog. With a filter applied it reads
"12 of 623 series": the first number is what the filters leave, the second the
catalog size, so the effect of a filter is visible without clearing it.

The Series catalog sorts **Series**, **Seasons**, **Episodes** and **Directory**
across all matching series before paging. Names and paths sort case-insensitively,
counts numerically, and missing values stay last in ascending order. The
**Directory** column names the folder(s) the series lives in: one path normally,
every folder joined with ` · ` when the same series was recorded on channels filed
under different genres (a series spread over `KrimiHD` and `DokHD`). The sort uses
the first folder. The
action column is not sortable, and the catalog keeps its own sort state.

In **All**, every data column can be ordered: click its header to sort ascending,
click again for descending, or pick the field and the arrow in the toolbar. Title
and release year are the fields the *server* can order, so they also decide which
rows a page holds;
genre, recorded, resolution, length, log and errors are read from the file per row
and therefore order what is loaded. The line under the filters says which of the two
is in effect. `total` is always the number of matching recordings, never the page —
the page is what `returned` counts.

The row names the recording, not its path: which copy it is stays one click away in
the DATEIEN dialog, which prints the full path above the text files.

The release year comes from the file name (`(2025)`) or, failing that, the sidecar —
parsed by `movie_nfo_lib` (`extract_txt_metadata`), which owns the field contract for
Recording-Service `.txt` files and falls back to the `.log` of an older recording
when no `.txt` exists. One rule sits on top of it: the production line the library extracts
(`description_meta_line`, e.g. `Deutschland 2018`) decides when it carries the year,
because the `Info=` line holds the episode title — `Höllenfahrt - April bis August
1939` is a 2018 production. It is indexed for every recording, so the year range
filters the whole result set, not only the loaded page. A recording without a year drops out while either year field
is set, and a year sort lists it after the dated rows.

The index is name-only by design, so the columns that need the files are filled
from the recording log of each row on the visible page (one read per file, cached
per file version): resolution, recorded length, the state of the log and the number
of errors it reports. A missing log shows "—", a log with errors shows the count in
red.

| Log state | Meaning |
|---|---|
| `current` | the log carries the named header (`Device:`, `EventID:`, `Timer Name:`, `Timer Start:`, `Timer Duration:`) |
| `outdated` | an older format without that header |
| `missing` | no `.log` beside the recording |

`Total Size:` is not the end of the file: avior-go appends its encoding notes
after it, which is normal. It marks the end of the recording section only.

## The Log tab

Two places carry the same problem record. `state/application.log` is the plain
line an operator can grep, tail or ship; `state/application-log.sqlite` is the
same entry with the indexes the tab needs. Both are written by one call, so they
cannot drift apart.

Every entry has a class, a time, the area it belongs to and a message:

| Class | Meaning | Example |
|---|---|---|
| `ERROR` | the service could not do its job | a library root was not readable, a cycle failed |
| `WARNING` | something needs a decision | a title sits on the include **and** the exclude list |
| `INFO` | worth knowing, nothing to do | a rescan covered only part of the roots |

The same problem is one row: a key of class, area and subject keeps its first
timestamp, updates "last seen" and counts the occurrences. The text file keeps
every line, because that is what a log file is for.

The tab filters by class and by a date range (`Von`/`Bis`), pages the result and
prints the counters of all classes above the list. An entry that is about a row
in the interface carries a link — **Zum Eintrag** switches to that tab, scrolls to
the row and flashes it. The link is also a URL (`/?goto=decision&channel=…`), so a
reloaded page lands in the same place.

Where entries come from, today:

- `lists` — a title on both lists, which the exclusion wins;
- `library` — a scan error, or an index built from fewer roots than configured;
- `cycle` — a failed reconciliation with its message.

## The Series tab

One question the chat used to answer by collecting rows: *what do I have of this
series?* Type the series name and the tab shows three lists built from the same
series key the planner uses:

| List | Source |
|---|---|
| In the library | the recording index, duplicates collapsed with a `copies` count |
| Planned or running | the open DVBMS timers |
| Airing ahead | the last EPG snapshot, with the rule decision and the timer plan |

A file called `Serie - Folge` and an airing called `Serie (716)` land in the same
list. Every library row carries the playback links of the configured targets.

## Play a recording on the client

A browser cannot start a program. It can hand a file to the operating system when
the operator clicks a link whose scheme is registered there:

```yaml
playback:
  targets:
    - name: desktop
      template: "dvbplay://{{path}}"
      path_map: {"/media": "192.168.178.75/media"}
    - name: android
      template: "intent://{{path}}#Intent;scheme=smb;package=org.videolan.vlc;end"
      path_map: {"/media": "192.168.178.75/media"}
```

The desktop form is `dvbplay://<host>/<path>` with forward slashes - the same
shape movie-db emits, so one handler serves both. The handler strips the scheme,
URL-decodes, turns `host/path` into `\\host\path` and starts the file; the
script in `%LOCALAPPDATA%\dvbplay\dvbplay.ps1` is installed by
`GET /api/play-helper.cmd`.

The service builds that link from the path it already knows (`existing` in a plan
row, `path` in a library row) - the model never writes one. On a Windows client,
`GET /api/play-helper.cmd` installs the scheme for the current user without admin
rights: it writes a small PowerShell file and registers `dvbplay://` in
`HKCU\Software\Classes`. A click then starts whatever Windows associates with
`.mkv`, not a fixed player. Android reaches the same goal with an `intent://` URL
if a player registers the scheme.

## Local development and verification

Python 3.12+, Node 24+, npm, and ffprobe are required for a native run. The pinned shared library is private; local installation requires GitHub credentials configured for its clone URL. Docker/Compose passes `GIT_TOKEN` only as a build argument scoped to the install step.

From the repository root:

```sh
python -m pip install -e ".[test]"
python -m pytest -v
cd frontend
npm ci
npm test
npm run build
```

The suite sets `AVIOR_PASSWORD_ITERATIONS=1000` in `tests/conftest.py`: a
password hash costs its iteration count, and the tests create an account in most
of them. A deployment leaves the variable unset and keeps the 200 000 rounds.

`npm run build` writes the production UI into `src/avior_mediamanagement/static/`; that generated directory is ignored by Git. The Docker build compiles the UI and installs it in the Python package automatically.

Build the deployment image with the `GIT_TOKEN` environment variable set for the private shared library:

```sh
GIT_TOKEN=<github-pat> docker compose build
# or, without Compose:
docker build --build-arg GIT_TOKEN=<github-pat> -t avior-mediamanagement .
```

The token is only present inside the single `pip install` layer; the git credential helper entry is removed before the layer is committed. Build arguments are still visible in `docker history` for that layer, so use a `repo`-scoped PAT dedicated to this stack.

The container includes ffprobe from the `ffmpeg` package and serves the app on port `8080` internally. Compose defaults to host port `10015`.

## Safety and troubleshooting

- A `configuration-required` status means allowed HD channels, film rules, or `avior_go.mongo_url` are missing.
- A failed DVBMS request, MongoDB read error, unavailable movie root, ffprobe error, or incomplete scan is shown in the GUI and prevents that reconciliation from mutating timers.
- The History view lists one row per cycle: when it ran, how long it took, its trigger
  (`schedule` or `manual`), how many timers it added, edited and deleted, and how many airings it
  skipped. Opening a run shows the phase timings, the conflicts, the traceback of a failed cycle and
  the timer operations that belong to it. Below it, the durable timer-operation journal lists the
  newest mutations across all runs; payloads are not exposed.
- `GET /api/runs?limit=50` and `GET /api/runs/{run_id}` serve the same data. `state/runs.sqlite` keeps
  the newest 200 cycles; a cycle left `running` by a restart is marked `interrupted` on the next start.
- Timer IDs are refreshed from DVBMS before mutations; only registry-confirmed managed timers may be changed or removed.
- `state/` survives a restart: `decisions.json`, `epg.sqlite`, `timer-registry.sqlite`,
  `runs.sqlite`, `last-run.json`, `library-index.json` and `library-dirs.json`. The first
  is the scan result (66,471 recordings, 27 MB, rebuilt in 1.3 s), so the GUI and the chat
  answer immediately after a restart instead of reporting an empty library until the next
  cycle. The second remembers which names each of the 4,490 directories held, keyed by the
  directory's mtime: an unchanged directory is not listed again, which is where the scan
  spends its time on the shfs mount (one `readdir` costs ~8 ms there).
- Back up `/mnt/user/appdata/avior_mediamanagement/config` and `/mnt/user/appdata/avior_mediamanagement/state` together. Do not back up or modify media through an array-disk path.
- Verify connectivity from the container to the configured `server.base_url`; if the channel list is unavailable, check container DNS/networking and the Media Server's HTTP access settings.
- Verify connectivity from the container to `avior_go.mongo_url` and that `Avior.name_exclude` / `Avior.sub_exclude` exist. A Mongo read failure is shown as `error` and blocks timer mutations.
- Identification is by file name, so a series whose Info line carries no episode name collapses onto its bare title: `Catastrophe (4)` with the Info line `Serie Großbritannien 2016` becomes `Catastrophe (4)`, because `Serie` is a `sub_exclude` term that truncates the rest away. Every later season of that episode number then looks like the same recording. The cause is the exclusion list, not the planner; removing a genre word from `Avior.sub_exclude` changes the name Avior-Go writes and separates the seasons again.
