# Avior Mediamanagement

FastAPI and Vue/Vuetify service for automated TV recording and media library management. It reads the complete EPG of an explicit channel whitelist, applies configured film rules, plans timers on a DVBViewer Media Server or Tvheadend instance, scans recordings on disk, compares duplicate copies by resolution, length, and log, cleans the recording drive, answers questions in a chat interface, and manages access through local accounts or OpenID Connect single sign-on.

Timer creation and reconciliation run automatically. The GUI handles configuration and monitoring; manual timers and legacy saved-search timers can suppress duplicate additions, and this service never edits or deletes them.

## Deploy with Komodo on UNRAID

1. Clone this repository into the Komodo stack and create the persistent directories on the user share.

   If you are migrating from the earlier `dvbviewer_timer` directory name, move the existing state directory first because timers, accounts, and run history live there:

   ```sh
   mv /mnt/user/appdata/dvbviewer_timer /mnt/user/appdata/avior_mediamanagement
   ```

   Create the config and state directories, copy the example config, and set ownership:

   ```sh
   mkdir -p /mnt/user/appdata/avior_mediamanagement/config /mnt/user/appdata/avior_mediamanagement/state
   cp config.example.yaml /mnt/user/appdata/avior_mediamanagement/config/config.yaml
   chown -R 99:100 /mnt/user/appdata/avior_mediamanagement
   ```

   The container runs as UID/GID `99:100` by default. Set `PUID` and `PGID` in the stack if the appdata share uses different ownership. Never access or mount `/mnt/disk*`.

2. `TMDB_API_KEY` is required for the film database. `GIT_TOKEN` is optional: the pinned `movie_nfo_lib` repository is public; set a token only for a private fork or to avoid GitHub rate limits during the build. Set `DVBMS_USER` and `DVBMS_PASS` if the Media Server requires authentication. Keep credentials in the runtime environment. Set `DVBVIEWER_TIMER_PORT` to change the host port (default `10015`).

3. Edit `/mnt/user/appdata/avior_mediamanagement/config/config.yaml` or configure the service in the GUI after the first start. Set `server.base_url` to a DVBMS URL accessible from inside the container. Set `avior_go.mongo_url` to `mongodb://192.168.178.75:27017`, keep `database: "Avior"`, and verify the container can connect to port `27017`. On every reconciliation, the service reads the `name_exclude` and `sub_exclude` collections directly (field `Name`). Add exact DVBMS channel IDs to `channels`, populate `film_rules`, confirm `/media/tv` and `/media/transcoded`, and review the quality, timer-cap, padding, recording, timezone, and reconciliation settings. Empty channel or rule lists, or an unset Mongo URL, disable automatic scheduling.

   **Operational configuration:** `/mnt/user/appdata/avior_mediamanagement/config/config.yaml` is the only file to edit for a running installation. The repository copy is a potentially stale snapshot, not a deployment source. After an authorized live change, copy the sanitized configuration back to the repository, excluding credentials and tokens. Provider settings belong in the central LLM service administration interface and playback mode belongs in the user database. Neither requires editing the live YAML.

4. Deploy the stack. The container is named `avior-mediamanagement`; inspect it with `docker logs avior-mediamanagement` and `docker exec -it avior-mediamanagement sh`, then open `http://<unraid-host>:10015`. On restart, the service waits for the next scheduled run. With no `state/last-run.json` and no `timer.reconcile_cron`, the first cycle starts immediately. Use the Overview buttons or `POST /api/reconcile` or `/api/replan` for an immediate cycle. Config saves, exclusions and inclusions take effect on the next cycle. See *Driving the service from the command line* for the HTTP endpoints and request bodies. Check Overview for connection, scanned-root, API, and timer-operation status.

Compose mounts the user share `/mnt/user/media` at `/media` with a read-only base mount; the `tv`, `tv_sd`, and `transcoded` subtrees are mounted writable on top so admins can run library moves (the move endpoints are admin-only). Configuration lives at `/config`, SQLite state at `/state`. Outside those explicit admin moves, existing movies, logs, and sidecars are never modified. The application scans configured roots recursively and considers only `.mkv` files for planning.

The stack also provides MediathekViewWeb on host port `10020`; set `MEDIATHEKVIEWWEB_PORT` to change it. The external HTTPS reverse proxy should target `http://<unraid-host>:10020` for both `/` and `/api/...` - the app emits absolute asset and API paths, so it is not mounted under an Avior path. Its data live under `/mnt/user/appdata/avior_mediamanagement/mediathekviewweb/` (`app-data`, `opensearch`, `valkey`). OpenSearch runs with mmap disabled and Valkey without background saves, so no host kernel settings are needed; the index is rebuilt from the filmliste after a restart. The service runs with the same `PUID`/`PGID` as the other app containers; OpenSearch keeps its image user and joins the `users` group. Small build patches keep the UI reachable while OpenSearch is connecting, provide a UUID fallback on plain HTTP, and suppress the upstream ad-cookie prompt.

OpenSearch uses free-space thresholds instead of disk usage percentages: `50gb` (low), `30gb` (high) and `15gb` (flood stage). These apply to the filesystem reported by the `/mnt/user` mount. Monitor the cache pool separately because `shfs` can report more free space than the pool has.

## Accounts and roles

The service defines three roles. The server enforces permissions on every endpoint, and the GUI omits tabs the active role cannot open.

| Role | May open |
|---|---|
| `admin` | all tabs, and is the only role that manages accounts |
| `user_ti` | Overview, Chat, Mediathek, Timer planning, Timers, Filmdatenbank |
| `user_ro` | Overview, Chat, Mediathek, Filmdatenbank (view, own marks and lists) |

Inside a tab, the GUI also hides what the server refuses: **Run full cycle** in the header appears for `admin` only. In the Overview, `user_ro` can search the library, recording drive and timers, read descriptions, edit its own marks (rating, status, note) and play recordings with the account's playback mode and daily window. It gets no move, exclude, series or AI search controls, and no **Play** in the timer results. In the Filmdatenbank it can browse, search, filter and edit its own marks and lists; the server refuses every other write, and the controls for adding films, completing film data (**Daten ergänzen**), maintenance (**Wartung**) and AI search are hidden. Chat answers offer `user_ro` no jump into that search.

### Navigation and header

The sidebar groups the tabs: Overview | Media (Media Library, Mediathek, Film database, Chat) | Recordings (Timer planning, Timers, History) | System (Maintenance, Configuration, Log, Accounts). It lists only the tabs the role may open and leaves out empty groups. The menu button in the header collapses it to icons, and the browser remembers that choice. Up to 900 px width the sidebar is a drawer: the menu button opens it; choosing a tab, a click beside it, or Escape closes it.

The header stays visible while scrolling. The running commit and Shared Library version appear next to **Avior Mediamanagement** when space permits. Both are also available in the account menu on narrow screens. Click the short commit hash to open it on GitHub when the full commit is known. One field summarizes the connections: "All connected", or the first service that needs attention, errors before warnings. A click lists DVBMS, Avior DB, the last reconciliation, and the sidecar cache; a pending cache does not count as a fault. The account menu also holds language, appearance, the playback target (when more than one exists), and sign-out.

The address names the active tab and its sub-tab (`#timers`, `#timers/caps`), so a reload stays there and the browser's Back button returns to the previous tab; switching only the sub-tab adds no history entry. A tab the role may not open falls back to the Overview, and unsaved configuration changes still ask before leaving. Mediathek and Maintenance keep their filters when you switch tabs; a page reload clears them.

### Media Library tables

Recording Drive rows inherit the canonical genres from the first library copy with the same Avior name; the old bucket mapping remains a fallback when no such copy has genres. In every table a column is only as wide as its heading and content; text columns such as title, path, or reason take the remaining width and wrap, and no value is cut off. The name column of the Media Library (All view) and of the Overview's Media Library and Recording Drive panels stops at its content or 360 px, and the other columns share the rest; their Genre and Type columns wrap between values. When a table would still be wider than the page, it first narrows the horizontal cell padding and shows the sort arrow only on the sorted column, then also wraps chips and buttons, then breaks long words at a syllable, and finally (phones, narrow windows) stacks each row with labelled values while the headings stay as sort buttons. The font size of the cells never changes. The Recorded column keeps the full date but puts the time on a second line. IMDb votes have their own sortable column beside the IMDb score and link. The mark-status column and filter are labelled Status. The Media Library's All view matches the Overview's Media Library panel: same columns in the same order, with Rating and Status before IMDb, and the total number of hits beside the title. These changes keep the wide tables readable. Every filter bar (Overview, Media Library, Mediathek, Timer planning, Timers, Log) combines each from/to pair, such as date, duration, year, or rating, into one range chip: the chosen bounds stay visible on the chip, and a click opens both original controls in a popover with Clear/Done.

### Film database tab

Filmdatenbank embeds the film database (`vendor/movie-db`) as a second container in this stack. The `movie-db` container listens on `http://movie-db:3000` inside the compose network; this service proxies it under `/movie-db/` and forwards the signed-in user via `x-user-id`, `x-user-name`, `x-user-email`, `x-user-groups`, and `x-user-read-only`. Because the film database relies on these headers, it does not maintain its own login or session and refuses requests without them.

The Media Library's All view and the Overview's Media Library panel show a second icon on its own line in the IMDb column for recordings that have a film database entry (the id comes from the works copy in `state/works.sqlite`). Clicking it switches to this tab and prefilters the collection by the recording's title; one more click on the film opens its detail dialog.

The proxy client initializes lazily on the first `/movie-db` request to avoid loading the TLS certificate store at startup (which adds roughly 250 ms on Windows).

Clicking Abspielen in the film dialog launches the client's media player (`dvbplay://` on desktop, an SMB intent on Android). Because the dialog runs inside an iframe, the click navigates the top-level window so browsers allow launching an external protocol. The standalone film database navigates its own window.

The film database stores paths relative to Kodi's mount root (`/media/FilmeHD/...`), while this container mounts the share one level deeper (`/media/tv/FilmeHD/...`). The container checks the stored path directly first and then prepends `MEDIA_PATH_PREFIX` (default `/media/tv`), stripping any leading `/media` before joining so paths never double up as `/media/tv/media/FilmeHD/...`. When a movie row lacks a `poster_url`, the container locates `<Name>-poster.jpg` beside the recording and writes the path back on first view, scanning disk once per film. Abspielen sends the resolved share path (`dvbplay://192.168.178.75/media/tv/FilmeHD/...`) to the client.

The `movie-db` container requires `TMDB_API_KEY` (and optionally `OMDB_API_KEY`). Create its data directory once before the first deploy:

```sh
mkdir -p /mnt/user/appdata/avior_mediamanagement/movie-db
cp -a /mnt/user/appdata/movie-db/filmdatenbank.db* /mnt/user/appdata/avior_mediamanagement/movie-db/
chown -R 99:100 /mnt/user/appdata/avior_mediamanagement/movie-db
```

Personal marks (seen, wanted, rating, watch status, and notes) live in a single database, `state/media-marks.sqlite`. Each row stores one account's data for one work. The key is never the DVBViewer recording name: `tmdb:<id>` wins when the NFO or the film database provides it; otherwise the only reliable identity is the sidecar's Series field plus its Info (episode name), from `.txt` with `.log` as fallback. The shared `movie_metadata.episode_identity` removes episode numbers from that pair using avior-dedup's rule; the `episode_keywords.yaml` keep lists preserve the number where episode names repeat, so different episodes do not collapse. Configured series prefixes, banners and duplicate strip patterns are removed as well. A filename key - with the DVBViewer date/time/channel stamp removed - and the old stamped spelling are kept only as aliases, so a file rename, a deduplication move, an episode-marker change or an older mark row still resolves to the same work. Stamped rows from earlier versions are merged once at startup, field by field, newest non-null value winning: a note in one row survives beside a rating in the other. Both the Media Library and the film database read and write the same rows. Every library row provides Seen and Wanted checkboxes plus a MARKS dialog for rating, watch status, and notes, and the tables display rating and status as sortable columns. The status carries its decision date (`status_at`, a calendar day in `timer.timezone`): every choice of Seen, To watch or No interest stamps the current day, even when the same status is written again; the MARKS dialog shows the day in an editable date field (a manual value wins on save), and the status pill's tooltip names it. Clearing the status clears the date. Rows marked before the column existed are backfilled once from `updated_at` (converted to the local day): that timestamp records the row's last change of any field, so the imported date is an approximation, not a second record of the decision. A row without a status stays without a date. On first start, any legacy `library-marks.sqlite` and `movie-user-data.sqlite` files are imported once and left untouched as backups.

`tools/import_movie_db_userdata.py` migrates older user rows from `filmdatenbank.db`. It matches each legacy username to an account by name or email local part, prints `NICHT ZUGEORDNET` for unmatched names, and drops the old tables only after every name is mapped:

```sh
python tools/import_movie_db_userdata.py   --films /mnt/user/appdata/avior_mediamanagement/movie-db/filmdatenbank.db   --users /mnt/user/appdata/avior_mediamanagement/state/users.sqlite   --target /mnt/user/appdata/avior_mediamanagement/state/media-marks.sqlite   --apply
```

Pass `--map ALT=KONTO` to assign a name manually. Pass `--drop` to remove the old tables once nothing remains unassigned; `--drop` refuses to run unless a `filmdatenbank.db.pre-import` backup exists beside the database.

### Single sign-on

OpenID Connect sign-in is configured through environment variables: `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URL`, `OIDC_SCOPE`, `OIDC_ADMIN_GROUP`, `OIDC_USER_GROUP`, and `OIDC_LOCAL_LOGIN`. The identity provider assigns `admin` or `user`; the finer split between `user_ti` and `user_ro` stays in this service and is edited under Accounts. Setting `OIDC_LOCAL_LOGIN=true` keeps local password sign-in available when the provider is unreachable.

Setting `ADMIN_TOKEN` enables an optional administrator token that signs in without OIDC or local password login. The browser login card shows an admin-token field (`POST /api/auth/token-login`) that sets a normal `HttpOnly` session cookie, and API callers can send `Authorization: Bearer <token>`. Leave `ADMIN_TOKEN` empty to disable token authentication. Rotating or clearing `ADMIN_TOKEN` invalidates every session issued under the old token on restart.

See `docs/authentik.md` for the Authentik setup: the `rc-timercontrol-admins` and `rc-timercontrol-users` groups, the `groups` scope mapping, the provider, and the redirect URI.

On first start with an empty state directory, the service creates an `admin` account with password `admin` so you can sign in immediately. Set `ADMIN_PASSWORD` in the Komodo stack environment to override that initial password:

```
[auth] Erstes Konto 'admin' angelegt (Standard), Startpasswort: admin
```

The account menu and login card label both markers, e.g. `Commit 71259b2 · Bibliothek v1.2.0`. The commit is the tree the image was built from: `git rev-parse HEAD` at build time, written to `/app/.deploy-sha`. The chip shows the same seven characters GitHub uses and links straight to `…/commit/<full sha>`; hovering shows the full SHA. A package hash (no checkout at build) is shown without a link. `GET /api/health` reports `deploy`, `deploy_full`, `deploy_source` and `deploy_mismatch` without a session, so a deploy can be compared against the pushed commit. The second value is the **Shared Library version**: the `movie_nfo_lib` release the image was built with, read from the `pyproject.toml` pin at build time (`/app/.deploy-lib`, e.g. `v1.2.0`). The library's own `__version__` is only a fallback - its tag `v1.0.81` still said `1.0.79` while its `pyproject` declared `1.0.0`, so neither identifies a release. Without a pin, the index's content hash answers, then its scan time. The media library's heading carries the scan time itself (`Letzter Scan: …`). If a browser displays an older value, it is running a cached page or an older container.

Failed logins trigger a growing delay after three wrong passwords and block the client IP for five minutes after ten failures. Because the counter lives in memory, restarting the container resets it.

Every local account, including the initial `admin` account, must change its initial password on first sign-in before accessing anything else. The default `admin` password is exempt from the eight-character minimum for this reason. Administrators create, reset, and delete accounts under Accounts; the service refuses to delete the last administrator or the currently signed-in account. Resetting or changing a password invalidates all existing sessions for that account, while the browser that performed a self-service change receives a fresh session cookie.

### Forgot the password of the first account

If the `admin` account has never signed in (`must_change_password` is still set), `ADMIN_PASSWORD` resets it on the next restart:

1. Set `ADMIN_PASSWORD` in the Komodo stack environment (any value works for the first sign-in, including `admin`).
2. Restart the container. The log prints `[auth] Startpasswort von 'admin' aus ADMIN_PASSWORD gesetzt`.
3. Sign in with that password and set a permanent one.

Once the account has been used, `ADMIN_PASSWORD` is ignored. To reset all accounts completely, stop the container, delete `/mnt/user/appdata/avior_mediamanagement/state/users.sqlite`, and start the container again; a fresh database recreates `admin` with password `admin`.

Accounts and sessions are stored in `/state/users.sqlite`. Passwords use PBKDF2-SHA256 with a per-user salt, and sessions store the SHA-256 hash of a random token. Session cookies set `HttpOnly` and `SameSite=Lax`, omitting `Secure` because the service runs over plain HTTP inside the LAN.

## Configuration notes

- `server.base_url`: HTTP(S) base URL for DVBViewer Media Server.
- `epg.refresh_interval_seconds`: interval between full EPG fetches from DVBMS. Default `43200` (12 h), matching DVBMS's own EPG update cycle. Between refreshes, the service reads the stored snapshot in `/state/epg.sqlite` so container restarts do not trigger a fetch. Events that have already ended are never returned from the store.
- `avior_go.mongo_url`: MongoDB connection URL, e.g. `mongodb://192.168.178.75:27017`. On every reconciliation, the app reads `Avior.name_exclude`, `Avior.sub_exclude`, `Avior.log_include`, `Avior.log_exclude`, `Avior.duplicate_strip_patterns`, `Avior.lower_quality_action`, and `Avior.higher_quality_action` directly from MongoDB. A read failure is reported as `error` and blocks timer mutations so the planner never acts on stale or missing exclusions.
- `avior_go.database`: Avior database name, default `Avior`.
- `avior_go.timeout_seconds`: MongoDB server-selection and connect timeout, default `10`.
- `channels`: explicit whitelist records with `channel_id`, `epg_id`, display `name`, and optional broadcast `resolution` (`576`, `720`, `1080`, `1088`, `2160`). Each record can also override per-channel timer settings: `pre_minutes`/`post_minutes`, `epg_timing` (start and stop by EPG running status, requires PDC), `recording_format` (`ts`, `mpeg`, or `audio`), and `radio: true` for audio-only channels (records format `0` and skips after-recording tasks). Unset fields inherit from the `timer` block. Because DVBMS reissues `channel_id` when rescanning a transponder, a configured channel missing from DVBMS is reported in `unavailable_channels` and skipped without aborting the cycle. The API refreshes channel names and never adds channels automatically.
- `series.episode_patterns`: ordered regexes that detect whether an EPG title includes an episode marker. They serve two purposes: the series/film split in Overview and the episode identity of a recording. Film rules cannot test episode patterns because markers are too inconsistent to drive scheduling, and an unanchored title keyword can match unrelated shows (`frühling` in "Ein Jahr auf unserer Erde: Frühling"). Anchor title patterns with `^(?:...)` for prefix matching like a plain DVBViewer search. The defaults match `S01E02`, `(2/4)`, `(74)`, `(4402)`, `Staffel 3, Folge 12`, `2x07`, and textual `Folge`/`Episode`/`Kapitel`. These differ from `movie_nfo_lib` filename patterns because filenames cannot contain `/`: Avior-Go writes `(2_4)` on disk, while EPG titles use `(2/4)` and daily soaps use five-digit counters. Invalid regexes are rejected at config load.
- `film_rules`: ordered include/exclude rules over supported EPG fields. `weekday` uses three-letter English abbreviations (`mon` to `sun`), so `regex '^(sat|sun)$'` restricts a weekly show to weekends. The GUI can add rules and conditions, and the validated YAML editor exposes all configuration fields.
- `media.genre_keywords`: extra keywords mapped to a genre (`doku: ["planet"]`). Only words listed here are active; custom filing words in external rules files stay inactive until added here. Matching uses whole words against the series portion only, and unknown genres are ignored.
- `media.genre_rules`: optional read-only path to `move_transcoded`'s `config.yaml`. The service imports `series_genre_overrides` (manual corrections) and `epg_genre_rules` (broadcaster Info-line genre words), skipping `filename_keyword_rules` because those rely on multiple signals in `move_transcoded`. Rule words match only as whole words in the series part before `" - "`, so an episode title never decides the genre and "Tatorte" does not match "Tatort". Keep curating the lists in `move_transcoded`; a missing file leaves the built-in rules active.
- `media.search_paths`: absolute paths under `/media`. An inaccessible root or incomplete scan raises an error and blocks timer mutations; it is never treated as an empty library.
- `media.series_prefixes`: series banners a broadcaster prepends to a recording filename while the EPG omits them, such as `Heiter bis tödlich` in `Heiter bis tödlich - Morden im Norden (3)`. Each entry is a case-insensitive regex matched at the start of the name, so spacing variants need separate patterns and literal metacharacters must be escaped. Matching recordings are also indexed without the prefix so the plain EPG title finds them, provided the remainder still includes an episode marker. Leave empty to disable the secondary key.
- `media.series_banners`: series titles placed before or after the episode name in a recording filename, such as `42 - Die Antwort auf fast alles - Bist Du psychopathisch` and `Bist Du psychopathisch - 42 - Die Antwort auf fast alles`. Each entry is a regex matched at either end so both filenames map to the bare episode name and count as the same episode. Two files reducing to the same banner-free name confirm that episode identity; a single file still requires an episode marker.
- `media.quality_tier_pattern`: suffix Avior-Go appends when keeping a second copy (`(720p)`, `(720p, STEREO)`, `(1080p, 5.1)`). The planner strips it from library filenames when checking whether a quality tier already exists so matching airings are not re-recorded. The default matches `sd`, `hd`, `uhd`, `4k`, and `720p`/`1080i` markers with an optional audio layout, leaving years and episode counters intact because they distinguish different works. Compiled case-insensitively; an invalid or empty pattern fails config validation.
- `media.refresh_known_recordings`: lets the quality policy evaluate airings that already exist in the library, regardless of film rules. An airing whose existing copy fails the policy (missing usable log, `log_include` hit from Avior's database, stereo copy when the airing is multichannel, or at least `quality.resolution_min_improvement_percent` more pixels) is scheduled again when the quality actions permit it. Avior-Go never replaces a better recording with a worse one: with `lower_quality_action = discard`, a worse airing is skipped before any log issue can request it; with `lower_quality_action = keep`, it is scheduled once per quality level (see the quality-action table below). An acceptable copy stays untouched and produces no plan row. Airings without a library copy are never recorded by this switch, nor are titles airing on three or more distinct days (recurring magazines). Keep this enabled so a broken copy of a title not covered by any rule can still be refreshed.
- `media.new_window_days`: number of days a work is shown as "new" after it is added to the share (default `90`; `0` disables it). The state is computed per query from the recording date in the sidecar (fallback: the file timestamp, which a re-encode moves) and expires automatically. Account marks remain stored in `media-marks.sqlite` (`To watch`, `Seen`, `No interest`); the film database's "New" button clears a verdict. Rows imported with a legacy stored "new" state are migrated to unset while preserving rating and notes.
- `media.log_quality`: reads the recording `.log` beside a matched `.mkv`. The `Timer Name:` header identifies the current log format. Error counts and audio layout come from `movie_metadata.recording_log` (shared with avior-dedup since library v1.1.0), so both services apply the same rule; video resolution is still extracted locally from `PID ... Video` lines. Explicit layouts decide (`5.1`/`5.0` surround, `stereo`/`2.0` stereo); otherwise MP2/MP3/MPEG count as stereo, while AC3 without a layout and AAC stay unknown. A log with no recognizable audio line is unknown, never assumed stereo. `resolution_pattern` and `audio_start_window_seconds` remain accepted for existing configurations.
  - `resolution_pattern`: regex with one capture group applied to `PID ... Video` lines.
  - `audio_start_window_seconds`: only the first N seconds after `Start` determine multichannel versus stereo, and the last audio-state line in that window wins (`AC3 Audio 5.1` and `AC3 3/2` count as multichannel; `AC3 Audio Stereo` counts as stereo). This is the shared `is_multichannel_from_log()` rule, identical for avior-dedup and this service.
  - The log is the sole source of audio layout; the service never probes the stream itself.
  - `log_include` and `log_exclude` are searched only in the file's own recording log. The region from `Module Results:` up to `Encoder Info:` (including the duplicate report and `LogMatchModule:` line) is never searched, because it repeats the term that decided the previous Avior-Go run and would trigger endless refreshes. `Encoder Info:` itself stays searchable because its `Parameters:` line names the encode that produced the file (`-af aformat=channel_layouts=stereo`, `-c:v av1_qsv -global_quality:v`, `hevc_nvenc`). Avior-Go runs `LogMatchModule` in `Mode: include` (in its own `config.json`): an include match wins over an exclude match, and an exclude-only match keeps the file. This service reads both lists and follows the same precedence.
- Remove the obsolete `quality.duration_tolerance_percent` key from existing configs because strict validation rejects unknown fields. Short-pool completeness uses the minute-based `maintenance.short_pools[].tolerance` bands.
- `timer.max_open_timers_per_movie`: maximum simultaneous active or future timers for one canonical movie. Candidates are spread across distinct broadcast dates before a second airing on the same date is chosen.
- `timer.all_audio_tracks`: by default, DVBMS records only the primary audio track defined for the channel (such as `(AC3,deu)` in the channel name). Set `true` to record all audio tracks. Individual film rules can override this with `all_audio_tracks: true`, which sets the `audio` parameter on the timer.
- `timer.recording_format`: the recording format dropdown shows MPEG transport stream (TS), MPEG program stream (MPG) and audio only. DVBViewer receives `2`, `1` and `0` respectively.
- `timer.reconciliation_interval_seconds`: reconciliation compares planned recordings with existing DVBViewer timers. This interval sets the minimum wait between EPG-driven cycles and the retry delay after a failed cycle. It does not set the frequency of cron runs or library scans. The service also checks for finished timers it owns at this interval, but no more than once a minute.
- `timer.freeze_window_minutes`: neither scheduled nor manual cycles edit, repurpose, or delete a timer whose recording starts now or within this window (default `30`; `0` disables it). Protecting imminent timers prevents late EPG shifts from disrupting an active capture; protected timers are reported as "frozen" in the cycle report, log, and status card. Ended slots remain deletable, and adding a new timer stays allowed for a slot that has not started.
  A broadcast that is already on air is never planned anew: every cycle plans ahead of the EPG, so an airing that runs now already has its timer from an earlier cycle (at most a day old) and is kept as `timer already planned; the broadcast is on air`. A running airing without a timer is an anomaly - an earlier cycle failed, or its timer was lost - and is reported as `no timer for a broadcast already on air` instead of starting a recording in the middle of the broadcast. An airing that has ended is skipped as `broadcast has already ended`.
  An already started timer is deleted only after its stored airing end time plus this window has passed (`timer.freeze_window_minutes` doubles as the margin after the end). A timer the media server marks as recording - its timer-list value is `<Recording>-1</Recording>`, not `1` - is never edited or deleted. DVBMS can report `Recording=0` and a shifted slot while still writing the file, so this guard prevents premature deletion.
  The planner also checks the airing end time in its own EPG snapshot (`decisions.json`): even if both the stored slot and DVBMS report a timer as finished, a broadcast that is still airing according to the snapshot is never deleted. Every delete path (reconciliation, finished-timer cleanup, and purge) checks this map.
- `timer.reconcile_cron`: optional full-run schedule. For example, `0 4 * * *` refreshes the EPG, scans the media library and reconciles timers every day at 04:00. When set, this takes precedence over `timer.schedule_at` and the EPG interval, even on first startup. Failed cycles still retry after `timer.reconciliation_interval_seconds`.
- `timer.library_scan_cron`: optional additional library scans without EPG or timer changes. For example, `0 */2 * * *` scans every two hours. Leave blank for no additional scans. If both schedules coincide, the full run scans once. Scans do not run in parallel.
- In **Configuration**, enter five cron fields (minute, hour, day of month, month, day of week). Both schedules use `timer.timezone`. The editor checks each expression and previews its next occurrence. While editing, **In words** in either field turns a description such as "every two hours" or "at 04:00" into a cron expression with the chat model. Only that text goes to the model; the service validates the answer and shows the next three runs before you add it to the draft. Saving reschedules future runs without a restart or an immediate run. Manual starts remain available.
- `timer.schedule_at`: daily start time for the automatic cycle in `timer.timezone` (for example `"22:30"`) when `timer.reconcile_cron` is empty. Leave both empty to use the EPG-driven interval schedule.
- Timer ownership requires a unique match by GUID, ID, current event key, all retired event keys together, or finally the recording signature, in that order. Retired keys cover DVBMS retaining an old event ID after an edit. Unresolved matches and competing claims are reported as conflicts, not edited or deleted. A saved payload can restore a missing registry row only for a single unclaimed timer; it never replaces a live owner with a duplicate.
- For consecutive broadcasts with the same title, the exact EPG identity takes priority over a nearby start. A physical timer is assigned at most once per cycle. If competing plans have no unique winner, the timer stays untouched. Overview and run history show the title, channel, start time and reason for new ownership conflicts when the details are available.
- Before a full reconciliation, the service consolidates duplicate registry entries only when the live timer ID, GUID, current broadcast key and recording data establish a single owner. Identical stored windows can differ from the live window by up to five minutes at each end. Pending changes and conflicting evidence prevent consolidation. The repair changes only registry data, not DVBMS timers. A preview reports conflicts without repairing ownership.
- A verified current broadcast takes precedence over a historical alias on a different verified timer. The service removes that alias from the registry and saved edit history only when the broadcasts are demonstrably separate, accounting for recording padding. A shared retired alias alone does not block two independently verified owners. Actual duplicate DVBMS timers are reported separately with both IDs if still present after reconciliation.
- When several registry rows share one live ID, GUID and recording signature but refer to another channel or lack the current event key, the service checks the current EPG against the saved timer request. It restores the matching broadcast only when title, episode, channel, identifiers and times agree and the displaced requests describe separate airings without live timers.
- Automatic duplicate removal requires two separately confirmed application adds, distinct timer IDs and GUIDs, identical broadcast identity, title and recording window, and one unambiguous owner to retain. The service checks both timers again before deletion. Active, frozen, pending or unverified pairs stay untouched. An `API` source alone does not identify which application created the timer. Old timers without individual creation evidence remain for manual review.
- `timer.parallel_deletes`: number of obsolete timers deleted concurrently. Because DVBMS rewrites its timer database on every delete (~0.8 s each), four parallel deletes cut cleanup time to roughly a third. Every delete is verified against a refreshed timer list afterwards so an unanswered request stays pending. Set `1` for sequential deletes. Adds and edits always run sequentially because they configure PDC monitoring.
- `timer.timezone`: IANA timezone used to interpret DVBMS local EPG times (default `Europe/Berlin`).
- Set `LLM_SERVICE_URL` in the Mediamanagement stack. The central service owns provider settings and credentials. Optional YAML `llm.genre_prompt` and `llm.minimum_confidence` (0–1) remain local application policy.
- The Timers view shows open managed or external timers one list at a time, along with each timer's reason and movie cap. Every list displays the release year, and both the timer list and Media Library support year-range filtering (`Jahr von` / `Jahr bis`); timers sort in the browser while the Media Library sorts on the server. Both timer lists and EPG decisions can filter to series or standalone films. A title counts as a series when it matches `series.episode_patterns` or airs on at least three distinct days (catching unmarked recurring series like `SOKO Wismar` or `Terra X`), and the API reports which rule matched in `series_basis`. Unresolved identities remain explicit without a guessed cap, and EPG decisions distinguish deterministic rules from LLM classifications.
- Existing-film identity is based on the filename, because Avior-Go derives the filename from title and Info line. For films, the release year refines matching: when both sides specify a year and the years differ, the airing is treated as a different film and planned. Series match by name alone because their Info line contains the episode name and a production year that is separate from episode identity. `movie_metadata.metadata.extract_txt_metadata()` reads country, year, and runtime from the matching `.txt` sidecar. A file that does not match by name never suppresses a timer.

### Chat

The Chat tab answers questions about planned recordings, the library, the film database, the Mediathek, and service status. It calls the prepared read-only procedures and shows which procedure produced each answer so every reply is traceable. `mediathek_search` searches the MediathekViewWeb streaming catalogue (not the Media-Library recordings) with every filter of the Mediathek tab: `q` (field prefixes `channel:`, `topic:`, `title:`, `description:`, quoted phrases, `|` OR and `!` exclusions), explicit `channel` and `topic` (for example `topic: "Spielfilm"`, the sender-maintained topic, alongside `Spielfilm-Highlights` and `Spielfilme`), fixed `genre` and `type` values, duration bounds, broadcast-date `from_date`/`to_date`, library IMDb `min_rating`/`max_rating`, `future`, `sort`, `offset` and `limit`. Its `q` is optional so broad Mediathek questions can list the current offers; the prompt forbids answering them with `library_search` and names `Spielfilm` as a valid topic rather than claiming Mediathek cannot filter films. `film_db_search` queries the film database (`/movie-db/api/collection` and `/count` as the signed-in user) with every filter of its collection view: title, free text, actor, director, genre, country, year, TMDB/IMDb/own rating, watch status, media type, runtime, missing fields and sort. `library_search`, `lookup`, `series_episodes` (except by first broadcast) and the `query` library source also cover finished recordings on the recording drive (`media.pending_paths`). Those rows carry `log_status: pending`, shown as **Recording Drive** in the result table; `log_status: pending` as a filter lists only them. Title and recording date come from the `.txt`, audio and resolution from the recording log, and the genre from a library copy or, for a known series, from its library episodes. A colon in a title ("Tatort: Titel") matches file names without one. `library_search` supports every Media Library and Overview filter: media-path bucket (`kind`), canonical genre (`content_genre`), resolution, audio layout (`audio`, e.g. `5.1`/`2.0`), duration, release year, recording dates, IMDb/TMDB/own ratings, log status, mark status (`not_seen` supported), sort, limit and offset. The `query` library source additionally exposes `audio`, `audio_channels` (numeric track count, 6 for 5.1), `resolution`, `content_genres`, `mark_status`, `errors` and `film_db_tmdb_id`, so questions such as "Wieviele Filme sind in 5.1 Audio verfügbar" return filtered counts instead of an unfilterable-field error.

Each account has a private archive in `state/chats.sqlite`. Only administrators can see conversations from before the ownership migration, and administrators do not see other accounts' private conversations. The service keeps the newest 100 threads per owner. **New chat** keeps the old conversation, **Continue chat** opens one of your saved threads, and **Delete chat** asks for confirmation. Changing accounts or roles clears the browser's chat state.

Send a question to see progress, including which tool or fallback model is active. **Stop** cancels the request and **Retry** resubmits the question. A partial reply is a preview, not a saved answer. The final answer includes elapsed time across the complete turn. The server checks tool permissions as well as hiding unavailable actions. Read-only accounts can ask for service status, recordings on the timer schedule, Mediathek results and, when enabled, read-only timer queries. Timer planners and administrators can also query the library and film database. Asking to record a broadcast only proposes an inclusion: the list is unchanged until you confirm it. Only administrators can confirm a full cycle.

Clear questions about the last run, today's recordings, active timers, a quoted title or the estimated number of distinct films can be answered without a model. Try “Zeige mir ungesehene Krimis”, then “Ab IMDb 7”, “Sortiere nach Erscheinungsjahr” and “Spiele den dritten Film ab”. Playback offers require a click and use the account's SMB or HTTP mode. Ordinals refer to the numbered rows in the archived answer, not a later browser sort. Result tables sort the loaded rows; **Show more** re-runs the original read-only filters on current data. Partial counts are labelled. An unsupported country or language filter does not silently change a library search.

The browser sends only the new question and, for follow-ups, the chat ID. The server keeps prior messages, tool results and attribution. It sends at most the number of messages configured in the central service to the model. An update made concurrently in another tab cannot silently overwrite the conversation. When a question explicitly names the Mediathek but the model answers without calling a tool, the service sends the turn back once and requires `mediathek_search` before accepting the reply, preventing a fabricated "nothing available" answer. An endpoint that timed out on the short pass and then answered on the long pass is no longer listed as unused. Gemini is not used as a fallback once another provider has produced tool calls in the same turn, because Gemini rejects foreign `functionCall` parts without its `thought_signature`; the active provider is retried on the long pass instead. Model load requests use `/api/generate` with an empty prompt and no conversation history, so loading a model does not displace an active chat.

The How to ask button beside the heading opens a help panel listing what the assistant can answer (recordings, timer plan, EPG, and IMDb-ranked recommendations excluding works marked seen, wanted, or not interesting), what it does not do (general knowledge, guessing missing ratings, modifying timers without confirmation), and clickable example questions that populate the input field for editing.

The application discovers model capabilities and policy from the LLM service. It sends task data and route identifiers, never provider keys. Hosts are not contacted directly. If discovery fails, local searches, timer rules and direct answers still work; model-dependent requests are unavailable.

The system prompt includes the current date and time so small models do not invent date ranges. Channel-specific questions route through `planned_recordings` with its `channel` parameter: the service filters the data and the model phrases the rows.

The prompt also enforces a pre-reply check: every title, date, and count must come from the current turn's tool output, reported totals must come from the tool's counting field (`total`, `count`, `library_count`), no row may repeat, and titles and paths must be copied verbatim. Preserving exact characters matters because the UI search bar splits on whitespace, turning a typographic en dash pasted from chat into a separate broken term (`SOKO Potsdam - Kalte` matches, while a typographic dash returns 0).

Questions about recently added recordings bypass model formatting: `library_search` with `days` returns a pre-formatted `rendered` block (count from `total`, one line per recording with file time, newest first, verbatim titles) and instructs the model to print it unchanged, matching the pattern used by `planned_recordings`. After the model replies, the service validates the output: duplicate lines are stripped and flagged, a mismatched count is corrected with an appended note, and any path absent from the turn's tool results is marked unverified.

Under an answer whose successful tool call was a filtered list view, the chat renders a jump button that opens the matching view with the same filters: `query` keeps its existing Overview/Planning/Series jump, `library_search` opens the Media Library **All** view with every Media-Library filter, `planned_recordings` opens Timers with title/date/channel and the real **Spielfilm** programme-kind filter (same EPG Info-line classification as the tool), `mediathek_search` opens the Mediathek tab with its query, channel, topic, genre, type, broadcast-date, duration, IMDb, upcoming and sort filters applied, `film_db_search` opens Filmdatenbank with all collection filters in the iframe URL, `series_episodes` keeps its **Show episodes** handoff, and `lookup` opens Overview (or Planning for `scope="epg"`). The film database collection page now reads all filter query parameters (`q`, `text`, `genre`, `land`, `regisseur`, `schauspieler`, `jahr`, ratings, status, type, runtime, `fehlt`, `sort`) from its URL, so the jump shows the full matching list instead of only the truncated chat rows. For series season questions, `series_episodes` now returns `seasons` (`{season, episodes}` counts from the library), `season_count`, `episodes_without_season`, and the cached guide's `guide_seasons`/`guide_episode_count` (with `guide_pending` if the guide is missing or stale; open the series view to request a refresh).

### Central LLM service

Deploy the separate `llm_service` Compose project on the same Unraid host first. Both stacks use the external Docker network `local`. Mediamanagement also keeps its project network for the film database and MediathekViewWeb. The only model setting here is `LLM_SERVICE_URL=http://llm-service:8643`. Do not publish the model service to the Internet.

Manage providers, keys, tasks and technical limits in the service LAN administration interface on HTTP port 10012. Changes apply to new requests; discovery metadata is cached for up to 15 seconds. Copy custom genre prompts and EPG confidence thresholds into local YAML. Keep TMDB, OMDb and Avior-Dedup API settings here. The service handles streaming, protocol translation, key rotation and quotas. Mediamanagement enforces account permissions and retries only unresolved answers on the ordered routes. When the service reports an empty quota (HTTP 429), every Decision job (NFO recommendations and genre prefill) waits and sends the same batch again every 10 seconds instead of asking the next model; the progress shows “Waiting for quota”. The next Decision model answers only when a model is unavailable or leaves an entry unanswered. If a batch gets no quota for two minutes, for example because the daily limit is reached, the job stops with a message, keeps its finished results, and continues with the open entries on the next start. Background jobs use the ordered static steps from `/v1/tasks`, not the interactive model catalog or paid standby. A disabled Decision task leaves the model stage off; genre prefill still uses local evidence. EPG classification uses the EPG task and its combined timeout. Regex generation uses the task’s generation defaults without overriding them.

Measured on the live instance, the system prompt uses ~3,000 tokens and the tool schemas use ~1,500 tokens, leaving ~3,700 tokens in an 8k window for history and one tool result. Thirty messages plus 6,000 characters needed 9,211 tokens (112%), causing Ollama to truncate silently and mispair episode numbers with titles. Twelve messages plus 4,000 characters use 6,957 tokens (85%). Every request is trimmed to a native Ollama endpoint's `num_ctx` before sending, so these limits act as upper bounds. OpenAI-compatible hosted endpoints are never trimmed by a stale Ollama `num_ctx` inherited from an older YAML; they keep their own larger context window and full conversation history.

Regex suggestions require an enabled local Regex task. Examples are not sent to hosted chat if that task is missing.

Measured through the live chat loop (three questions, native `/api/chat`, `num_ctx 8192`):

| Modell | Größe | think | Tool-Aufruf | Antwortzeit |
|---|---|---|---|---|
| `qwen3:8b` | 5.2 GB | an | ja | 12-37 s |
| `qwen3:8b` | 5.2 GB | aus | ja | 1.2-3.4 s |
| `qwen3:8b-iq3_m` | 3.9 GB | aus | ja | 0.9-3.6 s |
| `llama3.1:8b-instruct-q3_K_L` | 4.3 GB | - | unzuverlässig im Loop | 1-6 s |
| `spark-x2.5-4b-ctx8k-temp0` | 2.6 GB | - | teils XML statt `tool_calls` | 2.5-12 s |
| `qwen2.5-coder:*` | 4.4 GB | - | kein Tool-Call | 2-7 s |

Configure reasoning in the central service for the selected model, task or step.

Models that emit tool calls as plain prose or XML cannot drive the procedures (`spark-x2.5-4b-ctx8k-temp0` sometimes writes `<tool_calls><invoke name=...>` as text, and `qwen2.5-coder` prints raw JSON as text).

When different interpretations would change the result, the chat can ask a short question before searching. Choose a suggested answer or type your own clarification. Only the latest open question has active choices, including after reopening the conversation. A selection sends a normal message, not an action. For example, “the last five episodes” may refer to recording order or first broadcast. An explicit correction takes precedence; a recording date is not evidence of a release date.

For the latest episodes, choose first broadcast from the guide, first broadcast among your recordings, recording date or highest episode number in your library. The answer shows one ordered table with the requested number of rows when available. Guide dates are the original release dates reported by the provider, which can precede a TV airing. Future and undated episodes do not count as released. Library matches have playback actions. A missing date never falls back to the recording date. Older guides are refreshed on demand; if the refresh fails, the chat reports that instead of substituting an unrelated list.

For series queries, **IMDb** refers to the cached score for the series (0–10), not the median of your own episode ratings (1–5 stars). “IMDb > 7” excludes both 7.0 and series without a known score. Opening the Series tab from this result applies the same threshold.

**IMDb votes** is a separate count, labelled **Votes** in column headings, filters and sorting. Chat shows it beside the IMDb score for films and series. Asking for the number of IMDb votes after a film or series search keeps the existing filters and order. Overview, Media Library (All and Series), the film database and AI search support inclusive vote ranges and sorting by vote count. A dash means unknown, not zero. Unknown counts are excluded by a vote range. For example, “IMDb over 7.5 and at least 50,000 votes” selects ratings from 7.6 and vote counts from 50,000.

In **Film database → Add data**, admins can fetch missing IMDb votes for already rated films. This uses OMDb, preserves existing scores and known counts, and leaves unavailable counts unknown. After an update the main service synchronizes its local works copy. No library rescan is needed.

For a series IMDb threshold, chat checks that the actual query used the requested comparison and reports the database count, not a model estimate. A failed lookup is not an empty result. If a count contradicts the result or a recording path cannot be verified, chat requests a correction before publishing the answer and withholds an unresolved claim.

Library-enabled chat receives a data dictionary covering the application's SQLite tables, the bundled film database, library and scheduling snapshots, and the search views. Each column has a type and meaning. The dictionary distinguishes storage fields from UI filters and the parameters, operators, groupings, sort orders and limits of the permitted tools. Hosts with a configured native Ollama context window can retrieve chapters with `describe_data` instead of loading the entire dictionary into each request. The dictionary contains definitions only, not account values, stored messages or credentials. It grants no SQL or additional data access.

The model never starts a reconciliation directly: `offer_reconcile` displays a button showing the measured duration of the last cycle, and `/api/chat/reconcile` rejects requests without `confirmed=true`.

### AI search and assistants

**AI search** is an optional input above the regular filters in Overview, Media Library (All and Series), Mediathek, the film database, Timer planning and Timers. Type a description and press Enter or **Apply**. The server checks the model's proposed fields, values, ranges and dates against that view's available controls. A valid search replaces the old filter preset and runs the normal search. Unsupported criteria are listed; an unsupported-only response leaves existing filters unchanged. Editing filters, sorting and paging never require another model request. The film database supports production country; the other views do not. Original language and multilingual audio are not searchable criteria. The normal search syntax remains available without AI.

The model receives a field guide for the selected view and available filter options such as library genres, resolutions and audio layouts, configured channels or film database genres and countries. These are selection values, not the recordings themselves. An invalid reply gets one correction attempt per host with the validation error. An invalid preset is never applied in part.

Select several genres or programme types to match **any** value in that field. Different fields still apply together. For example, “Spielfilme und Fernsehfilme aufgenommen die letzten 7 Tage” matches either type within the seven local calendar days ending today. Relative dates use the configured time zone. “Letzte Woche” means the preceding Monday through Sunday, and “letzten Monat” the previous calendar month. The date fields show the calculated inclusive bounds. The film database filters production years, not recording dates.

In **Timers**, administrators and timer planners can search the current Managed or External list by title or subtitle, channel, start date, duration, production year, programme type and reason. Searches never change timers. The reason is a text filter: “replaces the existing copy” identifies upgrades, while “kept beside the existing copy” can describe either better or worse quality.

The film database ignores case and spacing in actor and director names, so “Leonardo di caprio” finds “Leonardo DiCaprio”. If no partial match exists, a full name of at least eight characters excluding spaces can contain one missing, extra or substituted character, or two adjacent characters in reverse order. The database only accepts a correction that identifies a single name in the collection. This applies to the regular filters as well as AI search.

In the film database, open **Year**, **TMDb**, **IMDb**, **User rating** or **Runtime** to set **From** and **To**. Both limits are inclusive, including the IMDb and TMDb upper limits. Leave either side blank for an open range or set both to the same value for an exact match. User rating filters your own stars and excludes unrated titles. **Clear** removes just that range. AI search and chat links populate the same editable fields; an exact `jahr` link sets both year limits.

The film database treats “Sci Fi”, “Sci-Fi”, “SciFi” and “Science Fiction” as the same genre. Genre and country filters from AI search and links stay visible even when their spelling differs from the available options. Select **All genres** or **All countries** to remove them.

Use **Explain decision** on a selected planning row, **Explain NFO check** on a discrepancy or **Group log entries** on the Log page. The log assistant sends aggregate counts, not raw messages. The library offers rating-based personal recommendations from indexed candidates and optional IMDb title suggestions in the series dialog. Review the data described in the confirmation dialog before sending it to the configured provider. Suggestions never write metadata or change timers. In configuration edit mode, a proposed film rule is checked against the current EPG and added disabled to the draft only after acceptance. Saving the configuration remains a separate action. The regex assistant tests positive and negative examples and respects explicitly configured legacy hosts.

Administrators can open **Log → Model diagnostics** for per-model and task request outcomes, timeouts, fallback attempts, reported tokens, cache hits, average duration and the 95th percentile of the last 256 attempts. Refresh to see running jobs. Counts are in memory since restart, not billing figures. A native Decisions batch counts as one request; internal provider retries are not individually visible. No prompt, response body, account name or credential is stored in these metrics. Chat and native Decisions remain separate; no additional models or global queue are required.

### Prepared procedures for a chat client

`GET /api/procedures` serves the machine-readable catalogue of read-only procedures (`lookup`, `library_search`, `planned_recordings`, and `recommend_films`). Each entry includes its parameters and response schema so clients can read definitions from the running service and stay current. See `docs/procedures.md` for full examples and verdict rules (`planned`, `have_it`, `airing_not_planned`, `not_found`).

The LLM service controls tool use globally and per chat step. A text-only fallback can summarize earlier results but receives no tool definitions and cannot start another lookup. When allowed by both the service and the account, `query` filters, groups and sorts allow-listed fields in Mediamanagement (`src/avior_mediamanagement/dataquery.py`). It cannot execute SQL or code. The row limit is 200.

The chat does not build a second table. A `query` answer offers **"Open in the
overview"** (library and timers) or **"Open in planning"** (EPG decisions), with
the query's conditions applied as that tab's filters, sort included where the
table supports it. Conditions the target cannot express (a title filter, log
status, resolution) are named instead of silently dropped; a grouped answer
offers no jump at all. `library` rows in the query result carry their play
links, so the fifteen rows shown under the answer are playable directly.

Series questions use the same `query` tool with `source: series`: one row per
work from the Series tab's catalogue (`name`, `episodes`, `seasons`, `genre`,
`first_year`, `last_year`, `recorded_from`, `recorded_to`). Such an answer
offers **"Open in the series area"** with the name and the episode/season
bounds applied - the catalogue now filters by those counts too. A
`series_episodes` answer offers **"Show episodes"**, which opens the episodes
view with the series name already filled in. Library rows and `newest_recorded`
carry `season` and `episode_in_season`, and the chat prompt requires naming both
(e.g. "Staffel 6, Episode 4") when quoting an episode; `number` remains the
production/file number, not the episode within the season.

`recommend_films` answers "which films should I watch" by ranking library recordings using IMDb ratings scraped by the film database, excluding titles the signed-in account marked seen, wanted, or not interesting. Ratings come from the works list (`/api/collection/works`, stored in `state/works.sqlite`), so no `.nfo` file is read at query time. Unrated films are counted under `without_rating` and never guessed.

### Duplicate handling mirrors Avior-Go

To avoid recording files that Avior-Go would discard, the planner evaluates existing copies using Avior-Go's own rules, read from MongoDB on every cycle.

Which file counts as the same work: Avior-Go compares filenames by dropping the extension, removing every entry of `Avior.duplicate_strip_patterns` as a case-insensitive regex, and reducing the remainder to lowercase letters and digits (`media.DuplicateKeyFor`). Under that key, "Terra X - Mars" and "Mars" map to the same work. The planner computes the same key for the filename it would generate in addition to its own name index, so recordings stored under a stripped prefix still match. Invalid regex entries are skipped so they cannot widen matches.

What happens with a duplicate: the two quality actions describe Avior-Go's behavior and determine whether the planner schedules a timer:

| Situation | Avior-Go | Timer |
|---|---|---|
| existing `.log` missing or without the `Timer Name:` header | refresh | create |
| `Errors:` sum in that log greater than zero | replace | create |
| log contains an `Avior.log_include` term | replace | create |
| new airing is better (resolution or audio, or both) | `higher_quality_action` | create for `replace` and for `keep` |
| new airing is worse, `lower_quality_action = discard` | discards the new file | none |
| new airing is worse, `lower_quality_action = keep` | keeps it beside the copy | create, once per quality level |
| quality neither better nor worse, or not comparable | drops the new file | none |

`lower_quality_action` accepts `discard` and `keep`; `higher_quality_action` accepts `keep` and `replace`. Avior-Go never replaces a better recording with a worse one (it either discards the worse file or keeps it as a second copy), and never discards a better recording. When a collection is empty, Avior-Go defaults to `lower=discard` and `higher=replace`. Unknown values are rejected at load time.

Audio is compared before resolution by layout class (multichannel 5.0/5.1 versus stereo, never raw channel counts), so a clear audio difference decides the comparison immediately. Resolution counts as better only when it increases pixel count by at least `quality.resolution_min_improvement_percent`; any decrease counts as worse.

Only information available before recording is compared: the airing's EPG resolution and audio tags against the existing recording's log. Avior-Go's own post-recording modules inspect the finished file (audio, length, errors), so this service only decides whether to feed a recording into Avior-Go's queue.

Each better airing is evaluated individually, so a 720p airing is never scheduled merely because another channel broadcasts in 1080p. The reason names Avior-Go's action (`replaces the existing copy` or `kept beside the existing copy`) and cites both sides (`existing copy is stereo at 1280x720; the airing offers 5.1 at 1920x1080`). An erroring copy reports its error count and quality (`existing copy has 2 error(s) (stereo at 1280x720)`). Only verified facts from the log, file metadata, and EPG are shown, so an airing without audio tags reports resolution alone. Existing timers display the same quality reason; when no library copy exists, the row says `new matching movie`.

Worse airings follow `lower_quality_action`. With `discard`, the planner skips the airing because Avior-Go would discard the resulting file. With `keep`, the planner schedules it once per quality tier: Avior-Go keeps the second file under a tier suffix that includes the audio layout (`Alles gelogen (720p, STEREO).mkv`), and that copy satisfies subsequent 720p stereo airings. `max_open_timers_per_movie` still caps the total open timers.

With `lower_quality_action = discard`, the best library copy settles the decision, so a log error on a lower-tier copy does not trigger a recording that Avior-Go would discard. With `keep`, all copies are compared so a broken tier copy can still be replaced.

The comparison inspects every copy of the film, including tier-suffixed filenames (`FilmeHD1/Little Big Man (720p).mkv` alongside `FilmeHD3/1080/Little Big Man.mkv`). Because Avior-Go appends tier and audio suffixes like `(720p, STEREO)`, `(720p, 5.1)`, and `(1080p, 2.0)` to avoid collisions, the planner strips `(sd)`, `(hd)`, `(uhd)`, `(4k)`, and `(720p)`/`(1080i)` markers while preserving parenthesized years that distinguish different films. The suffix remains in Avior-Go's own duplicate key to keep distinct quality copies separate on disk.

Post-recording encoding, replacement, and moving old files to `.obsolete` remain Avior-Go's responsibility.

Operator decisions outrank film rules and are stored in the state database so they survive restarts:

- Excluded series: set from the Excluded view or any timer row. The series key strips the episode marker so every episode is excluded. An exclusion blocks a broadcast even when a rule or manual inclusion matches it.
- Included broadcasts: picked in the Timer plan view, filterable by channel, title, and date range. An included broadcast is scheduled unless its series is excluded. Including an episode includes the whole series, while including a broadcast without an episode marker covers only that film identity.

The identity gate runs first: an airing whose EPG Info line lacks a release year, or whose `.txt` sidecar does not corroborate title, year, and runtime, stays `unresolved` and produces no timer.

### Consolidate a series that lives in two genre folders

`tools/consolidate_series_dirs.py` consolidates a series whose recordings are split across multiple genre folders into the folder with the most episodes. It uses `os.rename` within the share without copying or deleting files. Sidecars (`<Name>.nfo`, `.txt`, `.log`, `-poster.jpg`, `-fanart.jpg`) move alongside their recording, while unclaimed files stay in place.

```sh
python tools/consolidate_series_dirs.py                 # dry run: writes the plan only
python tools/consolidate_series_dirs.py --apply         # performs the renames
python tools/consolidate_series_dirs.py --undo <*.undo.json>
```

Safeguards:

- An existing target filename is reported as a conflict and left untouched.
- Every planned rename is written to the undo file before execution; `--undo` moves files back and verifies each one.
- Every rename is verified afterwards (target present, source removed, file size equal).
- The batch folders `1080`, `failed`, and `Re` are never treated as series directories.
- The report (`series-consolidate-*.md`), full plan (`*.plan.json`), and undo file (`*.undo.json`) are written to `state/consolidate/` (override with `--reports`).

### Replace saved-search timers with the rules

`tools/external_timer_audit.py` snapshots external timers, deletes them, and audits what the configured rules schedule in their place. Run the three commands in order:

```sh
python tools/external_timer_audit.py snapshot --out external.json
python tools/external_timer_audit.py delete --from external.json --confirm
# wait for a reconciliation, then
python tools/external_timer_audit.py audit --from external.json --csv audit.csv
```

`snapshot` is read-only. It records each external timer alongside its EPG event and the service's rule decision so the file stays evaluable after the timers are removed, marking airings that are no longer in the EPG snapshot.

`delete` removes only the IDs listed in the snapshot and writes the outcome to `external.json.deleted.json`. Because this service never deletes external timers itself, the tool talks to DVBMS directly using `DVBMS_USER`, `DVBMS_PASS`, and the server URL from `/api/config`. Without `--confirm`, it only prints the count.

Because the tool ships inside the container at `/app/tools`, you can run the deletion inside the container using the stack's existing credentials:

```sh
docker exec avior-mediamanagement python tools/external_timer_audit.py \
    --service http://127.0.0.1:8080 \
    delete --from /state/external-timers.json --confirm
```

`audit` compares the snapshot with the post-reconciliation state. For each airing it reports whether a timer now exists (`add`/`keep`) or why it was skipped (`skip` for an existing library copy, `exclude` for a rule, `unresolved` for no matching rule). The summary groups by movie and reports movies with uncovered airings, movies exceeding the cap of two timers, and movies with multiple timers on a single day.

## Driving the service from the command line

Every action in the GUI maps to an HTTP endpoint, so any workflow can be scripted. The base URL is `http://<unraid-host>:10015`, with interactive OpenAPI docs at `GET /docs` and the schema at `GET /openapi.json`.

Keep the port restricted to the LAN alongside DVBMS and the media share; do not expose it to the public internet.

### Cycles

All cycle endpoints return the status document rendered by Overview: `status`, `last_run_at`, `phase_timings`, `reconciliation_sections`, `timers_added`, `timers_edited`, `timers_deleted`, `timers_skipped`, `timers_reclaimed`, and `reconciliation_conflicts`.

| Endpoint | Runs | Reads | Writes |
| --- | --- | --- | --- |
| `POST /api/reconcile` | full cycle | channel list, EPG if snapshot is stale, library scan | timers, journal, run history |
| `POST /api/replan` | classify, plan, and commit | stored EPG snapshot, cached library index, timer list | timers, journal, run history |
| `POST /api/replan?dry_run=true` | classify and plan only | same | none; returns the computed plan |
| `POST /api/chat/reconcile?confirmed=true` | full cycle for chat clients | same as `/api/reconcile` | same |

Calling `POST /api/chat/reconcile` without `confirmed=true` returns HTTP `409` along with the measured cycle duration and EPG freshness so the caller can confirm with the operator first.

Two query parameters extend `/api/replan`: `refresh_epg=true` fetches the EPG before classifying, and `scan_library=true` rescans the media roots. Neither is required after a rule change because rules evaluate against the stored snapshot.

```powershell
# Windows, PowerShell
Invoke-RestMethod -Method Post "http://192.168.178.75:10015/api/replan?dry_run=true"
```

```bash
# Unraid shell: counters only
curl -s -X POST "http://192.168.178.75:10015/api/replan" |
  jq '{timers_added, timers_edited, timers_deleted, timers_skipped}'
```

Measured on the live installation, a full cycle takes 4 to 8 minutes, a replan takes about 2 minutes (classify ~26 s, plan ~40 s, commit ~50 s for ~600 writes), and a dry run takes about 1 minute. Commit time dominates because DVBMS rewrites its timer database per mutation. A lock serializes cycles so concurrent requests wait in turn. Every cycle, including dry runs, records a row in run history.

### What reads the media array

The array under `media.search_paths` should stay asleep. Only three operations touch it, and the rest runs from the library index, the metadata database, and the persistent sidecar cache (`library-metadata.sqlite`, keyed by path and mtime). The raw-content sidecar cache can be switched off with `SIDECAR_CACHE_ENABLED=false` when host-side global caching (cache pool plus Folder Caching) already keeps sidecars off the array; the extracted metadata index remains active either way. `ffprobe` is the only automatic path that opens a video file from the array. It reads the stream and format information, not the whole video, once per new or changed file in two cases: resolution, audio or length is missing, or the `.nfo` states a runtime to compare with the real one. Unchanged files that are already indexed are not opened again.

To confine that access to a maintenance window, use **Configuration > Video analysis (ffprobe)** or set it in `config.yaml`:

```yaml
metadata:
  probe_window:
    enabled: true
    start: "19:00"   # start and end are required when enabled
    end: "22:30"     # exclusive: exactly 22:30 is outside
```

`enabled: false` is the default and keeps the previous behaviour (probe whenever needed). Times are interpreted in `timer.timezone`. `start == end` disables the restriction (whole day allowed); `start > end` means the window crosses midnight. Outside the window the library row stays pending (no `.mkv` read), and the next scan or view retries inside it. The comparison of the real runtime with the `.nfo` is not retried: a file first read outside the window keeps no real runtime. This gate covers automatic metadata enrichment and the GUI quality fallback; explicit Play/Files and the Clean Drive copy probe are user/one-off actions and are unaffected.

| Operation | EPG | Media Library | Array reads |
| --- | --- | --- | --- |
| Full cycle (`POST /api/reconcile`, scheduled run, chat reconcile) | always refreshed first when `timer.reconcile_cron` or `timer.schedule_at` is set | full walk of the roots, then enrichment of pending rows only | the walk `stat`s every file (unavoidable to detect change; a cold inode cache wakes the disk - keep Folder Caching on for the share); sidecar contents come from the cache unless a file changed; ffprobe once per new or changed file that lacks resolution, audio or length or has an `.nfo` runtime to compare, and only inside `metadata.probe_window` when enabled |
| Apply rule change (`POST /api/replan`, defaults) | stored snapshot | last index | none in practice: planning compares library copies through their cached log facts (content in the DB, only the mtime `stat` touches the share) |
| Rescan Library (GUI button, full or per-root) | - | walk of the selected roots, index replaced/merged | the walk `stat`s; enrichment again only for new/changed/missing rows (sidecars from cache, ffprobe as in the full cycle) |

The walk already stats every directory entry to tell directories apart. It now keeps the mtime of every sibling sidecar in that same pass, without opening sidecar contents or adding an SMB round trip: `.txt` and effective `.log` mtimes for metadata extraction, plus one fingerprint over all siblings (`.nfo`, `.plot.txt`, artwork such as `-poster.jpg`, subtitles). The metadata worker re-reads a recording only when its `.txt` or `.log` changed; a changed `.nfo` refreshes only the NFO-derived fields, while plot/artwork or other sidecar changes update the fingerprint without parsing logs or probing the video. The directory cache grows by one small entry per recording and expires after 30 minutes as before.

Everything else reads no file content from the array: search, filters, sorting, marks and the chat procedures answer from the index and metadata database. The exceptions are explicit user actions - Play and Files open the file or sidecar directly - plus two bounded fallbacks: the Clean Recording Drive pool scan probes a library copy with ffprobe only when neither the index nor its (cached) log states resolution/channels (`ProbeCache`, once per process), and the GUI quality fallback first copies complete values from the metadata cache and probes a displayed row only when both the row and its cached metadata lack quality and the row was never probed. Series Episodes and other views whose rows carry no log fields reuse year, recorded date, length, resolution, audio, log state and errors from the cache instead of reopening sidecars or the video.

### Configuration and lists

| Endpoint | Body | Effect |
| --- | --- | --- |
| `PUT /api/config` | `{"yaml": "<the whole file>", "revision": "<fingerprint from GET>"}` | saves and validates immediately without starting a cycle; rejects a stale `revision` with `409` |
| `POST /api/exclusions` | `{"timer_id": "400358"}` | excludes that timer's series and removes the timer |
| `POST /api/exclusions/name` | `{"label": "NaturNah"}` | excludes a series by name without an existing timer |
| `DELETE /api/exclusions/{key}` | - | removes an exclusion |
| `POST /api/includes` | `{"items": [{"key": "...", "label": "..."}]}` | adds manual broadcasts for the next cycle |
| `DELETE /api/includes/{key}` | - | removes an inclusion |

### Timer cleanup

These endpoints delete timers for specific cleanup cases and are only invoked explicitly:

| Endpoint | Body | Removes |
| --- | --- | --- |
| `POST /api/timers/purge-unreported` | - | managed timers missing a journal reason, then reconciles to recreate wanted timers |
| `POST /api/timers/delete-duplicates` | - | managed timers duplicating an airing already covered by another managed timer |
| `POST /api/timers/delete-redundant-external` | - | external timers duplicating a managed timer |
| `POST /api/timers/delete-external` | `{"timer_ids": ["..."]}` | listed external timers after operator confirmation |

Call `GET /api/timers/redundant-external` first to inspect the count and list before running `delete-redundant-external`.

### Rules, chat and reads

| Endpoint | Body | Answers |
| --- | --- | --- |
| `POST /api/rules/preview` | `{"rules": [...]}` | airing match counts per rule using the live engine |
| `POST /api/rules/regex-suggest` | `{"description": "...", "pattern": "", "examples": []}` | draft regex compiled and tested against the examples |
| `POST /api/chat` | `{"messages":[{"role":"user","content":"..."}],"chat_id":"<optional>"}` | one new question; omit the ID to start a thread. With `Accept: application/x-ndjson` the response contains progress, tool and delta events, then a final done or error event. Otherwise the response is one JSON object. |
| `POST /api/chat/page` | `chat_id`, `message_index`, `call_index`, `offset`, `limit` | next page of an authorized, archived list query |
| `POST /api/ai/search` | `view`, `text` | validated filters and unsupported criteria |
| `POST /api/ai/assist` | task and selected record | read-only contextual assistance |
| `POST /api/rules/suggest` | description | disabled draft rule for administrator review |
| `POST /api/config/cron-suggest` | `description`, `timezone` | admin only: validated cron expression and its next three runs; nothing is saved |
| `GET /api/llm/diagnostics` | - | admin-only usage counters and active background jobs |
| `GET /api/chats` | - | archived conversations, newest first |
| `GET /api/chats/{id}` | - | one archived thread with its messages |
| `DELETE /api/chats/{id}` | - | deletes one archived conversation |

`GET /api/llm-context` serves the glossary for chat clients: what *Media-Library* means (all recordings under `media.search_paths`), what a *managed* timer is, what each `reason` text means, and which file or service stores each metric. The source file lives at `src/avior_mediamanagement/llm_context.md`, and the test suite fails if any tool is missing from it.

Read endpoints (`status`, `channels`, `decisions`, `timers`, `library`, `lookup`, `planned`, `exclusions`, `includes`, `history`, `runs`, `runs/{id}`, and `procedures`) are `GET` only and never mutate state, so chat clients can call them without confirmation.

## Suggestions for empty queries

Because searches match exact terms, a misspelled name would return zero rows. When a query finds no matches, each of these tools returns `suggestions` and a `hint` ranked on the same normalized keys used for searching, so every suggestion works when retried:

| Tool | Source of suggestions |
|---|---|
| `library_search` | recordings in the library index |
| `lookup` | EPG titles, timers, and recordings combined |
| `planned_recordings` | open timers |
| `series_episodes` | series names in the library, EPG, and timers |
| `include_broadcast` | titles in the EPG snapshot |

The **Type** filter in Timer planning and Timers includes **Spielfilm**. Its value is computed by the server with `matches_programme_kind` (EPG Info line, then the recorded series' library directory), the same rule `planned_recordings(kind="spielfilm")` uses; it is a programme kind, not a content genre.

```
"in aller freundchaft"  -> 0 hits, suggestions: ["In aller Freundschaft"]
```

An empty `suggestions` list confirms the broadcast is absent.

## Truncating large tool results for the model

When a tool result fits within the character budget, the model receives the full JSON payload. When it exceeds the budget, the service trims the row list cleanly to valid JSON and adds `rows_of`, `rows_shown`, and `truncated_for_model: true` alongside the full counts. Measured on a 106,060-character response (327 rows), the model received 30 rows in 5,720 characters of valid JSON.

## Text files beside a recording

Each recording can have sibling files: `<name>.txt` (DVBMS metadata), `<name>.log` (recording log), `<name>.nfo`, `<name>.plot.txt` (scraper output), and artwork such as `<name>-poster.jpg` or `<name>-fanart.jpg` written by scrapers or Kodi. Older recordings whose log is named `<name>.mkv.log`, or whose log is stored as `<name>.log.txt`, are served as the `log` sidecar when `<name>.log` is missing; the same fallback applies to the Description tab and log metadata reads. The library scan tracks all sibling sidecars by modification time. New or changed `.txt`/`.log` files refresh the extracted metadata on the next scan, `.nfo` changes refresh the NFO fields, and a new or changed `.plot.txt` is detected and served live by the sidecar viewer; click RECINFO in the Media Library to fetch each available text tab on demand. Artwork such as `<name>-poster.jpg` or `<name>-fanart.jpg` is tracked by the scan and used directly by the film database's local poster lookup. A fifth tab, Description, shows the plot extracted from `Description=` in the `.txt` file (with `|` converted to line breaks), falling back to the header paragraph of older `.log` files when no `.txt` exists.

Every **Desc** button uses the same description viewer. When the selected airing or timer has an existing library copy, the viewer also offers the copy's available Info (`txt`) and Log (`log`) sidecars as tabs, including a `<name>.log.txt` log. The buttons remain available for such a row even if the EPG description is empty.

`GET /api/library/sidecar?path=...&kind=txt|log|nfo|plot|description` returns the file contents capped at 500 kB. The `path` must match a recording from the last library scan; any other path returns `404` so the endpoint cannot read arbitrary files.

## Language

The GUI supports English and German via the `EN` / `DE` switch in the account menu. The browser persists the selection across visits; on a first visit, `navigator.language` selects German for `de-*` locales and English otherwise.

Translations live in static maps (`frontend/src/i18n.ts` and `frontend/src/i18n.de.ts`). Any string without a German entry falls back to English so labels never render empty, and a unit test verifies that placeholders match across both languages (`{count}` in English matches `{count}` in German).

Server-generated strings (reasons, timer actions, and log states) are translated on the client through `tServer`, while rule IDs, channel names, and filenames remain untranslated.

## Buttons and status

Every list uses the same control styles so actions are visually distinct from status values:

| Control | Shape | Meaning |
|---|---|---|
| Play | filled (tonal), primary, with a play icon | starts the recording |
| Desc | outlined, with a text icon | shows the plot from the `.txt`, the `.log` header, or the EPG |
| Files | outlined, with a document icon | shows the text files beside the recording, with the filename and full path at the top; in Timer planning and Timers, those of the existing library copy |
| Files ex. | outlined, with a document icon | shows the text files of the library copy that matches a pool recording (Clean Recording Drive only) |
| Move | outlined, with a folder icon | moves the recording or series folder to a first-level genre folder under `/media/tv` (`FilmeHD`, `KrimiHD`, etc.); in the Series catalog, one click moves the series directory with all episodes. The dialog closes as soon as the files are moved; the index rescan then runs in the background, so moved rows can keep showing their old paths until it finishes |
| Exclude | outlined, red | removes the timer and excludes its series (Timers only) |
| Clear filters | icon only, with a tooltip | resets every field in its filter bar |
| `Scheduled` · `Recording` · `Completed` | pill-shaped chip | status indicator |

On Overview search, Media Library, Timer planning, Timers, and Clean Recording Drive, row action buttons sit in each table header with a "Click on row to select" hint. All actions for that table stay visible in the header and render disabled (greyed out) until you click a row to select it; actions that do not apply to the selected row stay disabled (for example Play without a playback target, Desc without a plot, Files without a library copy, or Remove on a config-managed exclusion). Clicking the selected row again clears the selection. The header with these buttons stays in view below the app header while the page scrolls; in Maintenance the action bar does the same. Windows less than 600 px high keep that space for the rows, and in the Media Library the recordings header scrolls away while Recording Drive hits, with their own buttons, are listed below it. On Timer planning and Clean Recording Drive, clicking a row activates the single-item header buttons while the checkboxes continue to control multi-row batch actions. Other lists render a row button only when its target exists.

A row already on a list displays its state in place of the action button: an included broadcast shows "In der Liste" where *Aufnehmen* would sit, and an excluded title shows the same state where *Ausschließen* would sit. The opposite action remains available so you can move the row to the other list.

Plots stay behind the Desc button across every list, including candidate decisions, keeping table rows compact and scannable.

Each timer row displays the filename Avior-Go will write and, once a matching recording exists in the library, prints the full library path directly beneath it.

The timer overview shows the stored timer start in its Timer start column and an audio layout in Audio (`5.1`, `5.0`, or `2.0`). The cell tooltip names the source of each value: the airing's EPG tags when present (3.8% of the snapshot; Das Erste 15%, arte 0%), otherwise an existing library copy of the work, otherwise other episodes of the same series, and otherwise stereo labeled as assumed. The State column is displayed only in search results, which also list completed timers; the main timer list shows open timers only and marks an active capture with an "Aufnahme" chip next to its title. The Reason column shows the current plan's verdict for that airing, falling back to the creation journal text only after the airing leaves the EPG snapshot. Every data column sorts ascending on the first click and descending on the second, with missing values sorted last in ascending order.

Sub-tabs (Media Library, Timer planning, Timers, Maintenance, Log) sit beside the page title, which names the tab and stays the same in every sub-tab. On phones (up to 640 px) they use the full width and wrap their labels, and buttons, sub-tabs, sort headings, and row checkboxes are at least 44 px high for touch. Closing a dialog returns the keyboard focus to the control that opened it. When several service areas fail with the same message, the warning at the top names them together in one line. Chat answers show their Markdown (bold, italic, code, lists, headings, links, and tables with sortable columns); HTML in an answer stays plain text. Each count appears once, beside the table it describes. An empty cell shows `-`, and a nonzero error count is red in every list.

**Remove duplicate timers** asks for confirmation and applies the same checks as automatic duplicate removal. Review unverified pairs in DVBViewer before removing a timer manually.

While **Edit configuration** is off, the configuration fields and the YAML are read-only for mouse and keyboard; their text can still be selected and copied, and the rule search, channel filter, and content-code help keep working.

In a table row, Space and Enter select the row only when the row itself has the focus; on a checkbox, button, or link inside the row they operate that control.

## Maintenance tab

The **Maintenance** tab has two sub-tabs: **Scrape Discrepancies** (default, admin-only) and **Clean recording drive**.

In **Scrape Discrepancies**, use the **Recommendation** dropdown to show matching NFOs, wrongly assigned NFOs or recordings without a recommendation. **All recommendations** clears this filter without changing other filters. Counts cover all matches, not just the first 500 rows. The **Media path prefix** field filters the full path, while **Film title** matches only the recording's file name, not its directory names. The column filter row stays pinned below the table header while the table scrolls.

**Add rating selected** updates existing NFOs. **Rescrape selected** creates new NFOs and then runs Add Rating. Both actions send only the action and selected library paths to Avior-Dedup. Avior-Dedup owns plot options and score thresholds; it uses the same central LLM service for model calls. Save selection settings in Avior-Dedup's Scraper and Add Rating forms. Changes apply to the next job without redeploying Mediamanagement. Remove the obsolete `maintenance.scrape` block from older YAML files before upgrading.

**Move** opens the same destination-directory dialog as the Media Library for the checked recordings. It moves each selected recording and its sidecars through `/api/library/move`; the dialog lists errors or skipped files and leaves those rows selected. Successful moves clear the selection and refresh the discrepancy list. The action is admin-only and uses the configured media share.

In Mediamanagement set `AVIOR_DEDUP_URL` to the server's base URL, e.g. `http://avior-dedup:8642` on a shared Docker network or `http://<server>:10011` via the published port. Both services must see the same recordings at identical `/media` paths. Deploy Avior-Dedup first.

`AVIOR_DEDUP_API_TOKEN` is optional. Leave it unset in both stacks only on a trusted, isolated network: anyone who can reach Avior-Dedup can then start and inspect selection jobs. To require authentication, set the same random secret in both stacks and use a trusted network or HTTPS.

Mediamanagement shows progress and per-file results and refreshes the metadata index for successful recordings. Failed processing leaves the original NFO intact. There is no local fallback or automatic resubmission. If polling loses contact, check the run in Avior-Dedup before starting another job.

Scrape Discrepancies reads `library_metadata` without touching sidecars on page load. The metadata index stores `nfo_year`, `txt_year`, `nfo_runtime`, `txt_runtime`, `video_runtime` (the real video length from ffprobe), `nfo_score`, `nfo_status`, `year_diff`, `plot_sim_score` and `nfo_score_type` from each recording's `.nfo` (through the cached `nfo_details` reader) alongside the effective `year` (`nfo_year or sidecar_year or movie.year`). Existing rows get these values in a one-time backfill pass (`nfo_detail_scanned` / `discrepancy_scanned` / `video_runtime_scanned`); the runtime backfill probes only rows that carry an NFO runtime. A row is listed when its `<nfostatus>` starts with `Check nfo file` (case-insensitive; this covers `plot is empty or too short` and other shared-library check reasons). `Runtime diff` is computed from cached values as `nfo_runtime - video_runtime`, never by probing on list load. The table shows the path, `.txt` year, year diff, plot similarity, NFO score, NFO score type, real video runtime in minutes, runtime diff, NFO status and recommendation, with long paths wrapped instead of cut off; the remaining metadata stays in the API/filter contract. Columns are sortable and filterable (server-side `filters` JSON); numeric fields `year_diff`, `plot_sim_score`, `nfo_score`, `video_runtime`, `runtime_diff`, `nfo_year`, `txt_year` accept operators such as `>2`, `>=0.8` or `<=12` as well as exact values, while `nfo_score_type`, `nfo_status` and `nfo_recommendation` are text filters. The **Recommendations** button starts a background Decisions-API job (`POST /api/library/scrape-discrepancies/recommend`, status via `GET`): batches of ten recordings receive only factual `.nfo` metadata/plot and the `.txt/.log` title, Info, description, year, runtime and country data, plus a short explanation that `NFO-*` fields come from the XML `.nfo` and the other fields from the `.txt/.log` files next to the recording, including what `Beschreibungs-Meta` (metadata segment) and `Beschreibung` (plot text) and the runtime fields mean (derived scores and statuses such as `nfo_score`, `plot_sim_score`, `year_diff`, `nfo_score_type`, `nfo_status` and `runtime_diff` stay in the UI/database and are not sent to the model) and return `fits` (“NFO passt zum .txt und .log”) or `mismatch` (“NFO ist falsch zugeordnet”); results are written and cached per input fingerprint in `library_metadata` after each batch, and the Maintenance table refreshes while the job is running so completed recommendations appear without waiting for the whole run. Selected rows can be marked with **NFO ok** (`POST /api/library/scrape-discrepancies/mark-ok`), which writes `<nfostatus>nfo file ok</nfostatus>` with the shared XML writer, rescraped (`POST /api/library/scrape-discrepancies/rescrape`), updated with **Add rating selected** (`POST /api/library/scrape-discrepancies/add-rating`, status via `GET`), or deleted after confirmation (`POST /api/library/scrape-discrepancies/delete-nfo`). The selected row also offers Play and Desc (sidecar viewer). Endpoint: `GET /api/library/scrape-discrepancies` (admin only; `limit`, `offset`, `sort`, `order`, `root`, `filters`).

The library scan records each `.nfo` modification time with the video. When an `.nfo` changes while the video stays untouched, the background metadata worker refreshes the NFO comparison, rating and identifier fields without re-probing the video. Existing cached rows receive the NFO timestamp once after the update, so the next library scan or rescan aligns them with the NFOs on disk. The list counts library recordings only; an orphan `.nfo` without a corresponding library video is not a row.

### Matching selected recordings manually

**Rescrape selected** retries the checked recordings even after a recent
failure. The `.scrapefail` waiting period applies only to directory runs.
For a specific correction, choose **Match manually**. Review the checked
recordings one at a time. Skip leaves the recording checked; Cancel ends
the queue. Neither action writes an NFO.

Avior-Dedup searches TMDb and OMDb, including TV movies and series. The
production year comes from the recording's `.txt`, or the classic EPG
block in its `.log` only if `.txt` is absent. The search accepts movies
and episodes up to four years earlier or later, including both endpoints.
Unknown years do not exclude matches. Select a series and season to see
episodes; the series premiere year is not a filter. When a series is
selected, Avior-Dedup automatically searches its seasons for an episode
whose title matches the recording's `.txt` `Info=` value or the file name
and preselects that episode. The dialog shows the suggestion and keeps
the **Back** button available if it is wrong; changing the season still
loads the manual episode choice. If no title match is found, the season
selector remains ready for a manual choice.

The dialog shows the number of matches that satisfy the search conditions
and the selected season. While more provider pages remain, this is a lower
bound. The shared library score determines the order. Plot similarity from
the shared library is shown for each candidate without changing that score.
Chat explains the top ten matches, including ties at tenth place, and
breaks score ties only. Load
more results or request more assessments as needed. If a provider or chat
is unavailable, the dialog reports it and keeps the available matches.
You can confirm a low-scoring or unassessed match.

**Apply match** asks for confirmation before replacing the NFO with the
chosen movie or episode and its available ratings. The library index then
refreshes that recording without a full scan. If only the refresh fails,
the NFO is already saved. Do not submit the write again.
The manual preview API accepts `op: "suggest"` with `path`, `session` and
`series_id`; the preview then loads the matching season, returns
`suggested_id` for the preselected episode, or returns the original title
list when no title match is found.

Admin API under `/api/library/scrape-discrepancies`: `POST /candidates`
starts a search or continues a preview; `GET` and `DELETE /candidates/{session}`
read and close it. Previews belong to one user and recording. `POST /manual`
takes `path`, `session` and `candidate_id`. Poll `GET /rescrape` for the
matching `job_id` instead of repeating a write after losing the connection.
Update Avior-Dedup before Mediamanagement. The existing connection settings apply.

## Cleaning the recording drive

The **Clean recording drive** sub-tab of Maintenance groups housekeeping tasks that operate on `/recording_pool` and never touch `/media`. The first task, *Duplicate recordings in the pool*, compares DVBViewer's failed-recording pool against the library index and moves files that already exist in the library.

Each task is a card titled with its pool folder, with the pool and recycle-bin paths displayed as chips at the right end of the header.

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

Selected rows have two destinations: the configured `archive` (recycle bin) and `move_target`. The duplicates list also lets you select recordings absent from the library ("unique") for manual triage.

Each configured entry becomes its own task card with its own archive and scans independently of the others.

Compose mounts the pool share as `/recording_pool:rw`; besides `/config` and `/state`, only the library-move subtrees of `/media` (`tv`, `tv_sd`, `transcoded`) are writable — the rest of `/media` stays read-only.

Pool quality compares picture resolution and audio layout, separate from recording runtime. The short-pool length check runs independently: it compares actual recorded duration against the planned EPG slot and flags a file as too short only when the shortfall exceeds the configured tolerance (defaults: 2 minutes for slots up to 10 minutes, 3 up to 60, 4 up to 90, 5 up to 120, and 6 for longer slots).

Name matches place pool recordings under "Film in the library" regardless of quality, while "Not in the library" lists only recordings without a match. The name the pool recording would receive from Avior-Go (Title + Info, cleaned by the live `name_exclude`/`sub_exclude` lists) is compared with the library name; see `docs/avior-naming.md` for the exact rules. Every pool scan reads those lists from Avior's database, so a term added there takes effect without waiting for a cycle. "Existing verdict" evaluates the matched library copy without changing group membership.

The verdict compares the two files directly: "better" means the library copy is better, "worse" means the pool recording is better, and "equal" means neither wins. Audio layout class decides first (multichannel versus stereo, never channel count), followed by resolution (20% more pixels is better; any drop is worse). Log error counts describe the pool file separately from the quality verdict, and `lower_quality_action` / `higher_quality_action` govern Avior-Go's disposition without altering the verdict.

Moving a recording transfers all companion files together (`.ts`, `.log`, `.ts.INFO.log`, `.txt`) so no partial recording is left behind. Files are never deleted or overwritten; an existing file at the destination blocks the move. Before moving, the backend re-scans the pool so a stale browser selection cannot move a recording that became unique.

Both maintenance views read from the last cycle's library index; run a cycle after library changes to refresh them. `GET /api/maintenance/pools` returns scan results for every configured pool, and `POST /api/maintenance/pools/move` accepts `source` and `stems` to move selected items into that pool's archive.

The verdict evaluates the library copy from its own `.log` file and probes the video stream only when no readable log exists. Because an AV1/Opus re-encode of an `AC3 Audio Stereo` broadcast can report 5.1 channels in its container stream, reading the recording log prevents re-encoded stream metadata from skewing the comparison.

The Clean Recording Drive table header shows `Play new`, `Play ex.`, `Files`, and `Files ex.`; `Play ex.` requires a real library copy and uses the account's library playback mode. `Play new` still uses the configured recording-pool target. Because `/recording_pool` sits outside `/media`, add its prefix to `path_map`:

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

A second task in the same tab compares actual recorded duration against the planned duration in `.txt`:

```
planned   = Duration=... in the .txt        (from the EPG)
recorded  = last elapsed value in the .log  (what DVBViewer actually wrote)
shortfall = planned - recorded
```

The allowed shortfall scales with the planned slot length so a five-minute loss flags a 45-minute episode while passing a two-hour film:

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

Bands are inclusive. A recording is flagged when `shortfall > tolerance`; files within tolerance stay, and files with unreadable `.txt` or `.log` sidecars are listed under "could not be measured".

Shortfall and library presence are independent: a too-short recording with a library match stays under "Film in the library" along with its quality verdict.

A recording within tolerance that beats at least one matching library copy is protected from moving, based strictly on the quality verdict above.

Live first run on `/recording_pool/NewFileTooShort`: 52 recordings, 13 flagged, 39 kept.

The folder name reflects Avior-Go's `DuplicateLengthCheckModule` log line ("new file too short for replacement"), which compares a recording against its own planned slot using the same tolerance bands without comparing against another copy. The module is disabled on the live installation, so new reports omit that line while the card still displays it for older reports.

Library presence is evaluated separately ("Film in the library" versus "Not in the library"). A recording moved to the folder under an older percentage rule can pass the minute-based length check and remain listed as unique if no library copy exists.

The summary chips filter the table. Short-recording tasks open filtered to `Shorter than planned`; duplicate tasks open filtered to `Film in the library` when matches exist.

## What the library indexes

The scanner indexes `.mkv` and `.mp4` files under the configured roots. Both formats are searchable, listed, and playable, while only `.mkv` counts as an existing acceptable copy during timer planning because Avior-Go outputs `.mkv`. An `.mp4` therefore shows up in the Media Library without suppressing a new recording.

The Overview global search and the Media Library's All view filter by three ratings, named after their source. `IMDb ab`/`bis` (0-10) uses the recording's own rating (sidecar `.nfo`, else the film database's works copy, read once per request); a recording without one falls back to its series' cached IMDb rating from the Series catalog, so prefilled series ratings apply in the All view too - only a recording with neither ever fails to match a range. `Eigene Bewertung ab`/`bis` (1-5 stars) uses the account's marks, the same number the BEWERTUNG column shows. `TMDB ab`/`bis` (0-10) filters the TheMovieDB rating from the `.nfo` (`tmdb_rating` in the metadata index); a recording without that value never matches a range. The metadata index parses both NFO ratings (IMDb and TheMovieDB, with votes) and re-reads the existing cache once to fill them. The rating sort itself stays client-side over the loaded rows, as the hint above the table says. The chat answers "which" questions with the rows themselves (up to 30, `limit: 30`) instead of pointing at a tab that has the filter; the jump button under the answer opens the Overview with the same range set.

The Overview global search also lists `.ts` files from `media.pending_paths` under Recording drive. These stay separate from the indexed library; when a pending recording's Avior name matches an indexed `.mkv`, its row displays Same Avior name in library with the existing path. This indicates a name match only and does not trigger any keep, replace, or discard action; quality policy runs separately. Its Genre column maps the sidecar's filing bucket to a canonical genre (`krimi` → Krimi, `doku` → Dokumentarfilm, `musik` → Musik, `unterhaltung` → Unterhaltung). `spielfilm` and `serie` have no canonical equivalent from the sidecar alone and show a dash; the media path is decided later by `move_transcoded`, not by this column.

The Overview global search also shows its MediathekViewWeb section whenever the search query or an applicable Mediathek filter is active. It forwards the query, the Overview content genre (mapped to the Mediathek taxonomy, including library genres such as `TV-Film` and `Musik` that map to Mediathek program types), the Overview **Type** filter, duration bounds, IMDb bounds and the recording-date range to `/api/mediathek`; the results use the same `MediathekResultsTable` columns and sorting as the Mediathek tab. The same **Type** filter is forwarded to `/api/library` as `program_type`, so the Media Library section is filtered with the same fixed programme type. Filters without a Mediathek equivalent (resolution, audio, year, own rating, TMDB, status and media path) affect only the library/recording tables, while the **Type** filter applies to both the Media Library section and the Mediathek section.

The dedicated **Mediathek** tab searches the MediathekViewWeb container through the server-side proxy at `/api/mediathek`; the browser never calls the HTTP container directly. It offers a text query, channel and topic dropdowns (the topic list includes `Spielfilm`, `Spielfilm-Highlights`, `Spielfilme` and `Spielfilme für Familien`), fixed **Genre** and **Type** dropdowns, a range chip pair for the broadcast date (labelled **Ausgestrahlt**, same date picker as the Media Library's **Aufgenommen**), a duration range chip, IMDb rating bounds, an upcoming-broadcast toggle, sort presets, pagination and a Help button listing the supported syntax. The date range filters the broadcast date (`recorded_at`, shown in the **Ausgestrahlt** column) for current and upcoming offers; the Overview global date range uses the same field for its Mediathek section. The fixed lists come from `GET /api/mediathek/filters`: genres are Action, Abenteuer, Animation, Biografie, Dokumentarfilm, Drama, Familie, Fantasy, Historie, Horror, Komödie, Kriegsfilm, Krimi, Liebesfilm, Mystery, Satire, Science Fiction, Thriller and Western; types are Dokumentation, Fernsehfilm, Kinderprogramm, Konzert, Kurzfilm, Magazin, Musiksendung, Nachrichten, Reportage, Serie, Show, Spielfilm, Sport, Theater/Bühne and Unterhaltung. MVW has no genre field, so each selected value is translated into a compact MVW prefilter over topic/title/description, then the server classifies rows from the title's `- Spielfilm, …` / `- Fernsehfilm, …` suffix, the description's leading metadata clause (`Thriller, Deutschland 2020 …`, `Doku …`) and topic tokens, filters locally and paginates. Every row carries `genres` and `types`; the table shows both as sortable columns, missing values sort last. Genre, type, date, IMDb and exclusions run before pagination on at most 10,000 candidates. If that scan is incomplete, `total_exact: false` and a warning identify a partial result. `total` counts matches, `returned` counts rows on this page and `limit` is the page size. Broadcast timestamps travel in UTC; inclusive date bounds use `timer.timezone`. Either bound can be omitted. Including future broadcasts does not exclude past ones, and today's date includes programmes that already started. Results show channel, topic, genre, type, title, broadcast date (**Ausgestrahlt**), length, and browser-stream buttons `HD`, `SD`, `LQ` and `CC` (subtitles) whenever MediathekViewWeb supplies those URLs; the main Play button opens the best available stream. The Overview global search uses the same Mediathek search with its own independently sortable result group and stream buttons; see the paragraph above for forwarded filters. For Spielfilm questions use the **Type** filter `Spielfilm`; the sender topic `Spielfilm` is a separate category and is used only when a topic is requested. The proxy translates plain terms, `|`, `!`, `channel:`, `topic:`, `title:` and `description:` into MVW queries; `path:`, `dm:`, `ext:` and `series:` are reported as unavailable.

Personal ratings, watch status, and notes apply only to persistent Media Library entries, never to temporary recording-drive files. Their Status date is a real calendar picker shown as `DD.MM.YYYY`; choosing a status stamps today in `timer.timezone` (the container's configured local time, currently `Europe/Berlin`), and the field stays editable. The series/season scope dialog carries the same field and writes the same date to every episode it marks. The same date is stored for film-database works: the Filmdatenbank dialog shows and saves it as `TT.MM.JJJJ` against the same account and TMDB key. Service timestamps use the configured timezone and 24-hour time.

Recording Drive rows display the audio layout from the recording log (`5.1` or `2.0`), showing a dash when unavailable or undecidable.

For pending recordings, general `.txt`/`.log` metadata must come from `movie_nfo_lib`'s `movie_metadata.metadata.extract_txt_metadata(base_path)`, where `base_path` is the shared stem without a sidecar suffix. Do not duplicate its field parsing locally. The pending scanner requires `.txt` for Avior's Info line, and the shared extractor fills in a missing year from `.log`. Cache freshness tracks the `.ts`, `.txt`, and `.log` mtimes. App-local log parsing is limited to fields the shared extractor omits, such as audio and video quality. RECINFO displays the raw `.txt` and `.log` files.

Recorded date and time use `.txt` `Date=` plus `Time=` when both exist, falling back to `.txt` `Created=` (with time) if `Date=` is absent, or the date-only header in older `.log` files. If neither sidecar provides a date, the field stays unset.

The Overview Added from/to filters also apply to recording-drive rows using their sidecar recorded date.

Every visible Year column sorts ascending on the first click and descending on the second. Search results sort by year before pagination so the order covers all matching rows.

## Search field

The Media Library, Overview cross-search, timer list, timer plan, and chat search tools use the documented Everything-compatible syntax. The Series name field selects one series using substring suggestions.

The filter bars of Overview, Media Library (All and Series), Mediathek, Timer planning, and Timers show the title field and the main filters; the rest opens below them with **More filters**, which is highlighted while one of the hidden filters is set. On phones (up to 640 px) the main filters move behind the same button, labelled **Filter**, and only the title field stays. Main filters are Genre, Status, and Recorded in Overview and Media Library; Channel, Genre, and Aired in the Mediathek; Channel, Date, and Timer plan in Timer planning; Channel and Timer start in Timers. Every set filter except the title appears below the bar as a chip that removes it on click; the reset icon (a crossed-out filter) clears the whole bar and is the only reset control in every filter bar. There is no search button: every list, including the Log, updates by itself when a filter changes, text fields after a typing pause of at most 500 ms. The Mediathek shows the newest broadcasts when it opens and after a reset. Each from/to pair is one range chip, and bars wrap without truncating labels. The timer and decision lists filter in the browser and support terms, `|`, `!`, quotes, and whole-name `*`/`?` wildcards; because `path:`, `ext:`, and `dm:` require file metadata, those terms are ignored on timer and decision lists.

Overview cross-search and Media Library filter, count, and sort matches across the complete scanned library before pagination. Names and file times come from the scan snapshot, while recorded date/time, genre, sidecar release year and Info line, duration, resolution, audio layout, log state, and error counts come from the persistent metadata index. A background worker populates that index in bounded batches after a full reconciliation with a library scan (`scan_library=true`) or an explicit Media Library rescan. On startup, matching SQLite rows are restored without opening sidecars, leaving missing rows pending until an allowed scan runs. Both views distinguish active progress from pending work. Metadata-filtered totals remain approximate and metadata-based sorts provisional until enrichment finishes. Because metadata rows are keyed by path and video-file mtime, editing only a `.txt` or `.log` sidecar does not invalidate a row. When a recording log is missing or states no resolution/audio layout, only the missing resolution and audio fields are filled from `ffprobe`; a present log stays authoritative and the log state shown stays `missing`.
The Overview cross-search tables show the same sortable resolution column as the Media Library.
Both filter bars also offer Resolution and Audio dropdowns with the values present in the metadata index; they filter before pagination.
When a `.nfo` is present beside the video, it is authoritative: `<year>`/`<premiered>` and `<runtime>` take precedence over `.txt`/`.log` for year and length. For every other case, country and year come from the shared `movie_nfo_lib` routines (`movie_metadata.metadata.extract_txt_metadata()` / `extract_txt_meta_year_and_countries()`), never from a local copy of their parsing rules: `.txt` first, `.log` only when no `.txt` exists, then the file-name year. Country and year are read together in country-before-year order from the `Info=` line (`Info=(The Insider) - Spielfilm USA 1999`), otherwise from the `Description=` segment before the first `|` (`Historienfilm, Tschechien 2017|…`), and only as a tertiary fallback from a trailing `|`-separated segment (`…|Großbritannien, 1998`) when `Info=` has neither. A year in narrative text without a `|` separator (`England 1554.`) is never a release year; genre may come from the same metadata segment. If length is still missing, it comes from the same single `ffprobe` call that fills any missing resolution/audio.
Year and rating bounds are dropdowns too — years present in the index, own rating 1–5 and IMDb/TMDB in 0.1 steps — with no free-text numeric entry.
A year that is only part of the title itself (for example "Oktoberfest 1900") is not treated as the production year.
The metadata progress bar polls the lightweight progress endpoint while indexing runs and reloads the view once it completes.
Resolution, audio and duration bounds also apply to enriched recording-drive rows in the Overview.

| Input | Meaning |
|---|---|
| `wilsberg jahre` | every whitespace-separated term must match |
| `wilsberg\|tatort` | either term (`\|` is a plain `|`); spaces around it are allowed |
| `!trailer` | excludes this term |
| `"in aller freund"` | exact phrase with spaces |
| `Z*` · `*Z*` · `*Z` | wildcard pattern matching the whole name (starts with Z, contains Z, or ends with Z) |
| `ext:mkv` · `ext:mp4\|mkv` · `ext:jpg;png` | file ends with one of these extensions |
| `*.mp4` | Everything shorthand for `ext:mp4` |
| `path:FilmeHD3` | matches anywhere in the full path |
| `path:/media/**/Z*` | `**` matches across path separators |
| `dm:7d` · `dm:today` · `dm:2026` · `dm:2026-10` · `dm:2026-10-31` | modified within that time window |

Plain words match anywhere in the name, case-insensitively. `dm:` checks the modification time recorded by the scan (the same timestamp used by the "Added" filter); recordings without a timestamp never match `dm:`. See `docs/search.md` for the full reference, or click the question mark icon beside any search bar in the GUI.

Unimplemented Everything operators (`regex:`, `content:`, `size:`, `date:`, `dm:` aliases such as `datemodified:`, and `folder:`/`file:`) are omitted. File size is indexed internally and omitted from search result rows.

### What each field searches

| Field | Searches | Understands |
|---|---|---|
| Media Library · Title or series | filename, or full path with `path:` | all supported operators |
| Media Library · Genre / Root / Log status / Added | separate structured filters | none |
| Series · Series name | exact series selector with typed-fragment suggestions | not a query field |
| Timers · Title, subtitle or series | title and subtitle of every timer | terms, `|`, `!`, quotes, `*`, `?`, `**` |
| Timer plan · Title or subtitle | title and subtitle of every airing | terms, `|`, `!`, quotes, `*`, `?`, `**` |

Browser-filtered lists search only the text they display; `path:`, `ext:`, and `dm:` work only in the Media Library and chat tools.

The Timer plan title/subtitle field suggests up to 50 matching titles and subtitles as you type and stays closed when clicked without typing so you can edit an existing filter without covering the table. An empty field shows no suggestions.

### Examples

Media Library:

| Query | Finds |
|---|---|
| `wilsberg jahre` | every Wilsberg whose name also includes "jahre" |
| `wilsberg\|tatort` | every Wilsberg and every Tatort |
| `!wilsberg dm:7d` | recordings added in the last week, excluding Wilsberg |
| `path:FilmeHD3` | every recording stored under that folder |
| `"in aller freund" dm:2026-10` | the series, limited to October additions |

Series:

| Query | Finds |
|---|---|
| `in aller` | *In aller Freundschaft* (both terms in the name) |
| `wilsberg\|tatort` | either series name |
| `!wilsberg in aller` | series containing both words and excluding "wilsberg" |

Timers and timer plan:

| Query | Finds |
|---|---|
| `tatort` | every timer or airing containing the word |
| `polizeiruf\|tatort` | either term |
| `tatort !wiederholung` | Tatort rows excluding "wiederholung" |
| `"die sendung mit der maus"` | exact phrase |

Chat:

| Question | Call the model makes |
|---|---|
| "welche Spielfilme kamen diese Woche" | `library_search(kind="spielfilm", days=7)` |
| "gibt es Wilsberg-Folgen von letzter Woche" | `library_search(q="wilsberg", days=7)` |
| "läuft heute Tatort" | `lookup(q="tatort")` |
| "Wieviele Filme sind in 5.1 Audio verfügbar" | `library_search(audio="5.1")`; `total` is the answer |
| "In welchen Filmen spielt Michael Caine mit" | `film_db_search(schauspieler="Michael Caine")` |
| "Filme aus Deutschland mit IMDb ab 8" | `film_db_search(land="Deutschland", imdb_min=8)` |

## Media Library tab

Genre prefill updates the library and series catalog without a rescan. If a recording changes or disappears during the job, its old result is discarded.

Library, Overview and chat use the signed-in account's work keys and aliases for status and star filters, including recordings without a TMDB ID. Both star bounds are inclusive; unrated works do not match a range. `not_seen` excludes only `gesehen`, so it includes unmarked works. When both `days` and `neu` apply, the recording must fall inside both windows. File modification time substitutes only for a missing recording date.

This tab browses the recording index built by the last scan. Its filter bar offers title fragment, real genre, mark status, and recorded from/to, and under **More filters** media path, programme type, resolution, audio, duration from/to, release year from/to, own rating, IMDb, TMDB, log status, page size, and the playback target. The fixed **Type** filter is shared with the Mediathek: each recording gets `program_types` from the EPG Info line, a title form suffix, the episode marker and, as a fallback, content genres such as `Dokumentarfilm` -> `Dokumentation`; unclear recordings stay untyped instead of being guessed from their filing folder. The old `genre` value is the filing folder (KrimiHD, DokHD, …) and is labelled **Mediapfad**; the new sortable **Genre** column/filter holds real, multi-value genres such as `Drama, Krimi`. A selected genre matches any genre in the row; the dropdown offers all 23 canonical values in alphabetical order, including genres not yet present in the library. The root and the old length dropdown are gone - duration is entered as two numeric bounds like in the Overview; log status remains a Media Library-only filter. Numeric bounds of 0 are sent to the server (a 0-minute or year-0 bound is a real filter, not an unset one). The series-episodes list starts at 100 rows per page; the field accepts 1-500 and a cleared value falls back to 100.

Genres are filled in this order: the film database's `genres` via the works sync, a high-score `.nfo` (`nfo_score >= 12`) with `<genre>` values, TMDB series genres, one grounded episode for its siblings, clear EPG buckets, and finally an admin job (`POST/GET /api/library/genres/prefill`, button in the Series tab). A sibling `.nfo` with `nfo_score >= 12` supplies the series genres, so no LLM call is needed for that series. The job asks the configured Decision task about every still-unresolved entry — series once each, films individually — in batches of ten and caches each verdict per series/path, model and prompt version. The job reads cached verdicts in batches before building sidecar context. Each uncached prompt line carries the filename, `.txt` `Title=`, `Info=` line, genre word from the Info line, country, year, duration, original title, the full `Description=`, description metadata, and the existing `.nfo` title/year/genres when present; series also list up to eight episode titles with their Info lines. `llm.genre_prompt` changes only chat requests and their cache version. Native Decisions uses separately versioned questions. Genre and NFO caches identify the responding endpoint, protocol, model and prompt or question version, including fallback answers. Only missing or invalid entries go to the next compatible provider. Failures are not cached as successful checks. NFO recommendations require a typed decision endpoint (Gemini Decisions or NVIDIA SystemOne); OpenAI and Ollama chat endpoints cannot answer those questions. An explicit unknown NFO verdict is counted separately and retried on the next manual run without recording a match or mismatch. A KrimiHD folder is a filing decision, not a genre: a crime film can also be Drama. Film-database and TMDB verdicts are never overwritten; An explicit `unknown` leaves the genre empty and marks the row checked; the next manual prefill retries it. No LLM call happens during a scan or a normal page load. Both images (`avior-mediamanagement` and `movie-db`) must be rebuilt for the works-sync field.

Manage request, token and daily limits in the central LLM service. Assign keys sharing a quota to the same project. Usage persists across applications in one ledger. Failed batches are not cached as empty answers.

It contains three subviews: All shows the recording index, Series shows the series catalog, and Series Episodes shows the per-series view of library episodes, planned recordings, and upcoming airings.

A series folder overrides the sidecar when its name starts the filename: `KrimiHD/Der Bozen-Krimi/Der Bozen-Krimi Zuendstoff.mkv` belongs to the series "Der Bozen-Krimi" even though each sidecar `Title=` names only the individual film. A folder whose name does not start the filename (`FilmeHD3` beside `American Beauty.mkv`) remains a batch folder.

The Series catalog displays one row per recorded series with at least two distinct episodes; single-recording works are films and stay out of this catalog (multiple quality tiers of the same episode collapse into one). The `.txt` `Title=` field is the primary series name, including full titles containing ` - `. When `Title=` is empty, `.txt` `Series=` serves as fallback; a conflicting `Series=` value never overrides `Title=`. Without either field, a configured episode marker establishes the series, or an unmarked main title is recognized once it occurs in at least three indexed recordings. A dash alone never promotes a one-off title, and a later segment with an episode marker stays the series identity for a spin-off.

Series Episodes matches names using the same rules as the planner and displays the resolved series name: querying `"1937 - Das Ende der Unschuld (1/2)"` resolves to `"1937 - Das Ende der Unschuld (2 episodes)"` because `(1/2)` marks the part. Suggestions prefer the sidecar's series name over the filename prefix so a two-part film is listed under its full name.

Cached metadata lacking a series-name source marker is re-read in the background whenever the video file's modification time still matches, replacing older `Series=` values with `Title=` where available. New or changed files stay pending until the next library scan. Episode totals count distinct episodes by DVBViewer's own `Episode=` field in the cached `.txt`, not by the file-name marker: `Das Geheimnis der Bibel (1/2)` and `(2/2)` carry `Episode=1` and `Episode=2` and count as two episodes even though their Info text is identical. Only when no sidecar number exists does an episode title distinguish episodes; with neither, a bare marker (`Babylon Berlin (29)` vs `(30)`) stands in. A plain year suffix is never an episode. The Series Episodes detail view uses the same identity. For a recognized series, a trailing four-digit year after the episode title is ignored during episode matching, so `Morden im Norden - Am Abgrund` and `Morden im Norden - Am Abgrund (2024)` count as one episode. A `.txt` description can corroborate a match, while runtime identity uses the recognized series key plus the yearless normalized episode title. Sidecars provide metadata and never count as separate episodes.

Genre, inclusive release-year, account-specific Mark Status, and inclusive Recorded-date filters combine with AND per recording. A series is included in the filtered catalog when at least one of its recordings matches every active filter; recordings missing a year or recorded date do not match an active range filter. Displayed season and episode counts still reflect every indexed episode of that series. Seasons are counted from the episode marker when it names one (`S01E02`, `Staffel 3, Folge 12`), otherwise from a folder named `Staffel N`, `Season N` or `S01`; without either, the column shows a dash. A complete filename marker also names the series for grouping: `Wilder (S02_E01)` belongs to `Wilder` even when its sidecar still says `Wilder II`, so roman-numeral season titles do not split one series into several catalog entries. Metadata-backed filtered totals remain approximate until background indexing finishes.

When a broadcaster writes only a running number (`Episode=6`) and no season marker, the Series Episodes detail view resolves the number to a season and an episode within it from an episode guide. An existing episode title is the primary key: titles from the guide are matched ignoring case and punctuation, so `Die Kanzlei (86_91) - Strafstoß` resolves to S7E8 without relying on `(86_91)`. A combined recording ending in `Teil 1 & 2` matches the base title of the single guide entry (`Doppeltes Spiel`). Titles differing only by a leading article (`Ein Fleck auf der Haut` vs `Fleck auf der Haut`) match when the exact title misses. A trailing copy suffix (`_2`) is ignored, and a two-part suffix `(1_2)`/`(2_2)` maps to `Teil 1`/`Teil 2`. Only when no episode title exists (or it does not match) does the view fall back to the cumulative season order from the guide, i.e. season 1 has N episodes, season 2 M, and so on until the running number lands in its season; the sidecar `Episode=` value supplies that running number when the file name has no bare `(N)`. The first view of such a series fetches the guide in the background; the mapping (series name, episode title, season, episode number) is stored once in `library-metadata.sqlite` under `series_episode_guide`, so repeated views within the refresh window make no network call. Guide pages without season groups (`/serie/folgen/01-titel-...`) are kept as a season-0 fallback with the running episode number as their episode-in-season value, but later sources are tried first for real season grouping (Bloch gets IMDb seasons 1-12 via the IMDb fallback). A cached season-0 guide from an earlier run is refreshed once after the source order gains season-bearing sources, then marked as checked so it does not trigger repeated network probes. An episode marker that names both values (`S03_E01`, `Staffel 3, Folge 12`) fills Season and `Folge in Staffel` directly and skips the guide lookup entirely. When a split library name has no own fernsehserien.de slug and the search redirects to a parent series page (for example `Agatha Christie - Kleine Morde` on `Agatha Christie - Mörderische Spiele`), that parent guide is used. For `Die Heiland - Wir sind Anwalt`, running number 7 is S2E1 because season 1 has six episodes; the `Folge in Staffel` column then shows 1. The Season column sorts by season and breaks ties by the episode-in-season number in the same direction.

Sources are probed in order until one returns episodes (`series_catalog.py`, `SOURCES`): fernsehserien.de is tried first, then serienjunkies.de (`/{slug}/alle-serien-staffeln.html`, using its German episode titles), then imdb.com (IMDb season pages read through `r.jina.ai` because IMDb blocks direct HTML requests); epguides.com, episodecalendar.com, seriesgraph.com and the Google knowledge panel remain documented candidates for further fallbacks. A guide with only season 0 (for example Bloch on fernsehserien.de) is kept only as a fallback while later sources are tried for real season grouping. Each source is a `(name, fetch)` entry returning `(url, guide)`; the first complete answer wins and its URL is stored with the guide.

Cached guides expire after seven days (`GUIDE_REFRESH_SECONDS`) and reload in the background on the next view. A guide also reloads when the library contains an episode recorded after the guide was fetched that has no season/episode mapping yet. Administrators can force one series' guide from **Media Library → Series episodes → Staffel/Episoden Info laden** (`POST /api/library/series/guide-refresh` with `{"name": "..."}`). In the **Serien** catalog the same label starts a background prefill for all series (`POST /api/library/series/guides/prefill`, progress at `GET /api/library/series/guides/prefill`): fresh cached guides are skipped, missing or stale ones are fetched with three parallel workers, and the catalog reloads when the run finishes.

In **Media Library → Series episodes**, the sortable **NFO status** column shows `fehlt` when the recording has no `.nfo`, `check` when its `<nfostatus>` starts with `Check nfo file`, and `ok` otherwise. With an episode selected, administrators can start **Rescrape selected**, **Match manually**, **NFO ok** or **Delete .nfo**; these use the same Avior-Dedup actions and job APIs as **Maintenance → Scrape Discrepancies**.

The Series name field filters the catalog by case-insensitive substring (debounced 600 ms after the last keystroke), so `"bozen"` finds `"Der Bozen-Krimi"`. The chip beside the page title shows the catalog count, displaying `"12 of 623 series"` when a filter is active.

The Series catalog sorts Series, Genre, Seasons, Episodes, User rating, Status, IMDb rating, and Directory across all matching series before pagination. The User rating column shows the same median own-episode rating the range filter uses (`-` when the account has not rated any episode of the series). The Status column shows the account's watch status derived from its episode marks: the most frequent stated status (`schauen`, `gesehen`, `kein_interesse`) of the episodes' resolved work keys — including episodes marked under a name key without a TMDB id, as happens when a whole series is marked — or `neu` when the series has film-database works but none is classified yet; series without marks, a work, or an account show `-`. The Mark status filter matches through the same per-episode statuses, so a series marked “To watch” is found by that filter even when its episodes have no TMDB ids. Sorting by Status groups in that status order with unstatused series last. The Mark status dropdowns (Series catalog and All view, which share the options) also offer **Not seen**: the negation of `gesehen`, combinable with the rating ranges — e.g. IMDb from 8.0 plus Not seen lists highly rated series you have not seen yet (unrated/`neu` counts as not seen). Names and paths sort case-insensitively, counts sort numerically, and missing values sort last in ascending order. The Directory column lists the series folder, joining multiple paths with ` · ` when a series spans genre folders (`KrimiHD` and `DokHD`), and sorting by the first folder. Clicking a series row selects it and activates `Show episodes`, `Move`, and (for admins) `IMDb rating` in the table header, and the catalog maintains its own sort state. The filter-independent catalog snapshot is cached and reused across filter, sort, and page requests; a new library scan or metadata row change rebuilds it once.

The IMDb-rating and user-rating ranges in the filter bar are dropdowns like in the other lists (IMDb 0.0–10.0 in 0.1 steps; user rating 1–5 stars, the scale the marks store) and narrow the catalog by the series-level IMDb rating and by the median of the account's own episode ratings respectively; a series without the respective rating never matches an active bound. Rows also carry that median as `user_rating`.

The IMDb rating column is empty until populated on demand: with one series selected, the `IMDb rating` button fetches that series' IMDb rating (and votes when IMDb publishes them) once, caches it per series in `library-metadata.sqlite` (`series_imdb_rating`), and every later listing shows it; the button is then disabled for that series. There is intentionally no general fill for the whole catalog — with thousands of series, a blanket IMDb lookup would be slow and rate-limit prone. Automatic lookup checks the original title and any supplied release year against series results from OMDb, TMDB, IMDb and TVMaze. Title fragments, stripped years and proposed translations are search terms only. When the evidence does not establish one IMDb ID, matching episode titles can disambiguate candidates; otherwise the manual dialog opens. Ratings come from OMDb, IMDb or Cinemeta, never the TMDB vote average. Existing saved ratings are not rewritten.

In **Media Library → Series**, admins can choose **Fill missing IMDb votes** (`POST /api/library/series/ratings/prefill?votes_only=true`). This separate job checks only saved IMDb IDs with missing counts. It tries OMDb and IMDb without searching by name, overwriting scores or replacing known counts. Unavailable counts stay unknown and can be retried later. Viewing or filtering the list never starts this job.

For a bulk fill, the Series header's `Prefill series ratings` button (admins) starts a background job (`POST /api/library/series/ratings/prefill`, progress via `GET` on the same path) that fetches ratings for unrated series with at least 4 episodes located only under `SerienHD`/`KrimiHD`; series spanning other genre roots and already-cached series are skipped, one failure does not stop the run, and the catalog reloads when it finishes. Progress counts every checked series, including misses, first for direct and deterministic searches and then for alternate titles suggested in batches of ten by a configured chat model. The final totals count each series once. Requests are reused within a run, and the bulk job skips suggestion previews. Only the manual dialog previews candidate ratings. Lookups and database writes remain sequential.

When no IMDb entry matches the series name, the button opens a manual-lookup dialog instead of failing: enter the title as listed on IMDb (original or alternate title) and fetch with it, or load suggestions and pick one. Suggestions come from the IMDb find and TVMaze for the name and its variants (colon/dash parts, cleaned forms), plus original/alternate titles proposed by the configured Chat task when one is available; candidates grounded in a tt id show its Cinemeta rating. Picking a suggestion or a typed name fetches that title/tt id and caches the result under the series' own key.

In **Media Library → Series**, admins can also run **Complete episode NFOs** (`POST /api/library/series/episodes/prefill`, status at `GET`, cancel at `DELETE`). It uses the series catalog with at least 4 episodes whose every recognized path is under `SerienHD` or `KrimiHD`; an unrecognized path excludes the whole series. Only episodes whose NFO has no valid explicit episode identity are targeted; valid episode identities remain untouched regardless of their check status or missing ratings. Season/episode hints come from filename markers, sidecars or the cached episode guide; the worker never scans all seasons. Missing NFOs are created, existing parseable NFOs are merged while preserving their content and adding only missing identity and provider ratings; unparseable or conflicting NFOs are skipped as `nfo_not_preservable`. No Chat/LLM or plot similarity is used for automatic writes. The per-episode time limit is `series.episode_prefill_timeout_seconds` in the configuration (default 60, allowed 15–600); it is fixed when a run starts and passed to Avior-Dedup, and a timeout before commit skips the write with `search_timeout`. Progress reports running/waiting, applied/skipped/failed, current series and episode, pending afterworks and provider notices; cancellation during waiting is immediate and otherwise finishes the current episode. Job state, Dedup job ids and pending afterworks are stored under the state directory so a restart reconnects instead of blindly resubmitting. NFO writers coordinate through `/media/tv/.avior-nfo-locks` (overridable with `AVIOR_NFO_LOCK_DIR` for tests); an unavailable lock prevents the write. Failed or skipped episodes remain available for **Maintenance → Scrape discrepancies → Match manually**.

In All, every data column is sortable: click a header to sort ascending, click again for descending, or pick the field and direction in the toolbar. Title and release year sort on the server and determine which rows fill each page; genre, recorded date, resolution, length, log state, and error count come from per-row file metadata and sort the loaded rows. A status line below the filters states which sort scope is active. `total` is always the full count of matching recordings, while `returned` counts the rows on the current page.

Each row displays the recording title; select a row and click Desc in the table header to inspect its description and sidecar text tabs (with the full file path at the top), or use Play, Marks, and Move from the same header. When the selected recording is a series episode, a Series info button appears beside Move — in All and in the Overview's Media Library table — and opens Series Episodes with the resolved series name preselected.

The release year comes from the metadata index: an `.nfo` beside the video wins when it states one, otherwise `movie_nfo_lib`'s `extract_txt_metadata` reads the `.txt` sidecar (falling back to `.log`), and finally the filename (`(2025)`) is used. When the extracted production line (`description_meta_line`, e.g. `Deutschland 2018`) contains a year, it wins over a year inside the episode title (`Höllenfahrt - April bis August 1939` is a 2018 production). Because the year is indexed for every recording, year-range filters apply across the entire result set. Recordings without a year are excluded when either year bound is set and sort after dated rows.

Because the primary index stores filenames only, per-row file columns (resolution, recorded length, log state, and error count) are populated from each visible row's recording log (read once per file version and cached). A missing log displays a dash, and nonzero error counts render in red.

| Log state | Meaning |
|---|---|
| `current` | log contains the named header (`Device:`, `EventID:`, `Timer Name:`, `Timer Start:`, `Timer Duration:`) |
| `outdated` | older format without that header |
| `missing` | no `.log` beside the recording |

`Total Size:` marks the end of the recording section in `.log`; Avior-Go appends its encoding notes after that line.

## Log tab

Operational problems are written simultaneously to two targets in one call so they stay in sync: `state/application.log` (plain text for grep, tail, or log shipping) and `state/application-log.sqlite` (indexed storage backing the Log tab).

Every entry records a severity class, timestamp, area, and message:

| Class | Meaning | Example |
|---|---|---|
| `ERROR` | the service failed to complete an operation | a library root was unreadable, a cycle failed |
| `WARNING` | something requires an operator decision | a title sits on both the include and exclude lists |
| `INFO` | informational status, no action required | a rescan covered only a subset of roots |

In the SQLite store, repeated occurrences of the same `(class, area, subject)` key update a single row's "last seen" timestamp and counter, while `state/application.log` appends every line.

The tab filters by class and date range (`Von`/`Bis`), paginates results, and displays per-class counters above the table. Entries tied to a UI row include a Zum Eintrag link (`/?goto=decision&channel=...`) that switches to the relevant tab, scrolls to the row, and highlights it.

Current log areas:

- `lists`: a title listed on both include and exclude lists (where exclusion wins).
- `library`: a scan error, or an index built from fewer roots than configured.
- `cycle`: a failed reconciliation and its error message.
- `episode-prefill`: start, per-episode result and summary lines for **NFO zu Episoden ergänzen**.

## Series tab

Enter a series name to display three views built from the same series key used by the planner:

| List | Source |
|---|---|
| In the library | recording index, duplicates collapsed with a `copies` count |
| Planned or running | open DVBMS timers |
| Airing ahead | latest EPG snapshot with rule decisions and timer plans |

A recording named `Serie - Folge` and an airing named `Serie (716)` group into the same series view, and each library row includes playback links for the configured targets.

The episode progress card is shown only while a run is active and disappears after completion or cancellation. Starting **NFO zu Episoden ergänzen** returns immediately with the phase **Episodenplan wird erstellt**; the plan is built in the background and the card then moves to waiting/running with the planned counts. The card and the action area provide **Lauf abbrechen** while a run is active. Cancellation stops between provider requests and does not write the current episode. Each run writes an `episode-prefill` start line per series, a result line per episode with status, reason and provider warnings, and a summary line per series to the application log. **Auswahl neu scrapen** and **Manuell zuordnen** also work when the `.nfo` is missing and create it; only **NFO in Ordnung** requires an existing `.nfo`. When `.txt` and `.log` are both missing, **Manuell zuordnen** searches the file name first, then the parent folder and broader title variants, so series episodes can still be selected manually. Automatic episode prefill accepts different localized episode titles from TMDb and OMDb when the same series, season and episode number and matching provider identities confirm the episode; multiple title matches, conflicting episode numbers or conflicting IDs remain skipped.

## Play a recording on the client

Only administrators can change an account's Media Library playback mode in **Accounts**. Existing and new accounts default to **SMB**. The mode and daily start window live in the user database, not YAML. The session reports both bounds and `timer.timezone`; a start is allowed at the opening minute but not at the closing minute. The default is 19:00–22:30. Invalid legacy settings fall back to that window; new settings must use `HH:MM` with the start before the end. Without authentication, HTTP playback is disabled.

### HTTP playback

Windows uses MPC-HC via `dvbplayweb://`; Android uses a VLC intent. The server sends the original MKV, MP4 or TS file without remuxing or transcoding. All embedded audio tracks, subtitles and chapters remain intact. Codec support, including AV1, depends on the player. HTTP byte ranges let the player seek without downloading the whole file. There is no automatic SMB fallback. Media analysis still uses the installed FFmpeg tools.

Any authenticated account with HTTP enabled, including `user_ro`, can request playback via `POST /api/library/stream-token` for a current indexed or pending recording. The relative URL uses the browser's origin, not the DVBMS address. It ends with the original filename so players can display it instead of the access token. The server checks that the name matches the authorized recording. Treat the full URL as a secret. Only `HEAD` and `GET` on the exact stream URL are cookie-free.

Each click on **Play** creates a unique URL. Set `playback.stream_max_hours` in `config.yaml` to a positive whole number of hours (default: `24`). The limit applies to new URLs from the moment they are issued. Seeking and reconnecting never extend it. Expiration blocks further requests without interrupting an ongoing transfer.

An unused grant expires after 60 seconds. The first successful GET must start inside the account's window and binds the session to the player's client address as seen by the service. A proxy may share that address across players. HEAD and invalid ranges do not start or extend playback. The same session can seek and reconnect after the window closes. Each request rechecks account permissions, playback mode and file identity. A service restart invalidates all URLs.

`playback.stream_idle_minutes` defaults to `0` (no inactivity limit). Once playback starts, the same client can resume until the maximum lifetime expires, even if the player closed the connection during a pause. Set a positive whole number of minutes to expire the URL after the last active transfer ends. Use `5` to restore the previous limit.

**Update the Windows helper:** download and run `/api/play-helper.cmd` again, even if MPC-HC is already registered. Older handlers logged the full URL. The replacement leaves the SMB handler intact. Use HTTPS beyond the local host. At the external reverse proxy, disable access logging, request tracing, caching and response buffering for `/api/library/stream/` and exclude the URL from error logs. The application cannot redact logs written by an upstream proxy.

### SMB playback

Browsers cannot launch local executables directly, so the UI links to a custom URL scheme registered on the client OS:

```yaml
playback:
  targets:
    - name: desktop
      template: "dvbplay://{{path}}"
      path_map: {"/media": "192.168.178.75/media"}
    - name: android
      template: "intent://{{path}}#Intent;scheme=smb;type=video/x-matroska;package=org.videolan.vlc;end"
      path_map: {"/media": "192.168.178.75/media"}
```

The desktop URL format is `dvbplay://<host>/<path>` with forward slashes, matching the format emitted by `movie-db` so one handler serves both apps. The handler strips the scheme, URL-decodes the path, converts `host/path` into `\\host\path`, and opens the file using `%LOCALAPPDATA%\dvbplay\dvbplay.ps1` (installed via `GET /api/play-helper.cmd`).

The backend generates playback links directly from known file paths (`existing` on plan rows, `path` on library rows); the LLM never constructs playback URLs. Running `GET /api/play-helper.cmd` on Windows registers `dvbplay://` under `HKCU\Software\Classes` without administrator privileges so clicks open whatever application Windows associates with `.mkv`. Android opens the file through an `intent://` URL when a player such as VLC registers the scheme. VLC's `smb` intent filter also requires a MIME type, so the Android template must carry `type=video/x-matroska`; without it VLC starts at its library and shows the storage-permission warning instead of playing the network share. SMB credentials, if the share is not public, are entered once in VLC.
The same helper also registers `dvbplayweb://` for Mediathek streams: the row's **MPC** button opens the best available stream in MPC-HC and passes the CC subtitle URL, which the handler downloads first and hands over with `/sub`. The browser HD/SD/LQ buttons remain unchanged. Existing `dvbplay.ps1` handlers are preserved; rerunning the helper only adds `dvbplayweb.ps1` and its scheme.

## Local development and verification

Local runs require Python 3.12+, Node 24+, npm, and ffprobe. The pinned shared library is public, so `python -m pip install -e ".[test]"` works without credentials. `GIT_TOKEN` is optional in Docker builds: the Dockerfile uses it only for private forks or higher GitHub rate limits. The audit of the ported modules, their external dependencies, shared-library boundaries and carried-over original tests and fixtures is in `docs/module-conformance.md`.

From the repository root:

```sh
python -m pip install -e ".[test]"
python -m pytest -v
cd frontend
npm ci
npm test
npm run build
```

`tests/conftest.py` sets `AVIOR_PASSWORD_ITERATIONS=1000` to keep the test suite fast while creating test accounts; production deployments leave the variable unset and use 200,000 PBKDF2 iterations.

`npm run build` compiles the production UI into `src/avior_mediamanagement/static/` (ignored by Git). The Docker build compiles the UI and bundles it into the Python package automatically.

Build the deployment image; no token is needed for the public shared library:

```sh
docker compose build
# Optional, for a private fork or a higher rate limit:
GIT_TOKEN=<github-pat> docker compose build
# or, without Compose:
docker build -t avior-mediamanagement .
```

When a token is supplied it exists only during the `pip install` layer, and the git credential helper entry is removed before the layer commits. Because build arguments remain visible in `docker history` for that layer, use a dedicated `repo`-scoped PAT.

The container includes `ffprobe` from the `ffmpeg` package and listens on port `8080` internally (mapped to host port `10015` by default in Compose).

## Safety and troubleshooting

- A `configuration-required` status means allowed HD channels, film rules, or `avior_go.mongo_url` are missing.
- A failed DVBMS request, MongoDB read error, unavailable movie root, ffprobe error, or incomplete scan is surfaced in the GUI and prevents that reconciliation from mutating timers.
- The History view lists one row per cycle: start time, duration, trigger (`schedule` or `manual`), timers added/edited/deleted, and airings skipped. Opening a run displays phase timings, conflicts, failure tracebacks, and associated timer operations. Below it, the durable timer-operation journal lists recent mutations across all runs without exposing raw payloads.
- `GET /api/runs?limit=50` and `GET /api/runs/{run_id}` serve the same data. `state/runs.sqlite` retains the newest 200 cycles, marking any cycle left `running` by a restart as `interrupted` on the next startup.
- Timer IDs are refreshed from DVBMS before mutations; only registry-confirmed managed timers can be modified or deleted.
- `state/` persists across restarts: `decisions.json`, `epg.sqlite`, `timer-registry.sqlite`, `runs.sqlite`, `last-run.json`, `library-index.json`, and `library-dirs.json`. Caching `library-index.json` (66,471 recordings, 27 MB, rebuilt in 1.3 s) lets the GUI and chat answer immediately after a restart. `library-dirs.json` caches directory listings for 4,490 directories keyed by mtime so unchanged directories skip `readdir` on the shfs mount (~8 ms per call). An entry is trusted for 30 minutes even when the directory mtime is unchanged, because a recording rewritten in place does not bump its directory's mtime on NTFS/SMB; expired entries are listed again.
- Back up `/mnt/user/appdata/avior_mediamanagement/config` and `/mnt/user/appdata/avior_mediamanagement/state` together. Never back up or modify media through an array-disk path.
- Verify connectivity from the container to `server.base_url`; if the channel list is unavailable, check container DNS/networking and DVBMS HTTP access settings.
- Verify connectivity from the container to `avior_go.mongo_url` and confirm `Avior.name_exclude` and `Avior.sub_exclude` exist. A Mongo read failure reports `error` and blocks timer mutations.
- Because identification uses the filename, a series whose Info line lacks an episode name collapses to its bare title: `Catastrophe (4)` with Info line `Serie Großbritannien 2016` becomes `Catastrophe (4)` when `Serie` sits in `Avior.sub_exclude` and truncates the remainder, making later seasons with the same episode number collide. Removing the genre word from `Avior.sub_exclude` restores the full filename in Avior-Go and separates the seasons again.
