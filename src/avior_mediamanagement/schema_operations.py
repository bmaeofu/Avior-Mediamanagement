"""Post-migration SQLite schema for guide, timer, run, account, chat and log stores."""

_EVENT_KEY = "TEXT Broadcast identity: channel|event ID|PDC, or channel|normalized title|ISO start if both IDs absent."
_MOVIE_KEY = "TEXT Planner identity for the work or episode, often normalized title with optional :year."
_EVENT_PAYLOAD = (
    "TEXT JSON object: movie_key, reason, channel_id, event_id, pdc, title, subtitle, description, "
    "start/stop (ISO airing times), year (release), event_aliases (prior keys); edits add replace_event_key."
)
_ACTION = "TEXT add, edit (including registry rekey), or delete."
_OPERATION_STATUS = "TEXT pending (awaiting confirmation/recovery), committed (applied), or failed."
_OPERATION_ERROR = "TEXT Optional failure explanation; may contain private diagnostics."
_OPERATION_TIME = "TEXT UTC ISO timestamp of the last journal state change."

TABLES: dict[str, tuple[str, dict[str, str]]] = {
    "epg.sqlite.epg_event": (
        "DVBMS guide snapshot, replaced on refresh. One airing per (channel_id, start, title), not a timer.",
        {
            "channel_id": "TEXT DVBMS channel identifier used for timer planning.",
            "epg_id": "TEXT Programme feed channel identifier, falling back to the channel's EPG ID.",
            "event_id": "TEXT Optional broadcaster event ID, scoped to the channel.",
            "pdc": "TEXT Optional programme delivery control identifier used in timer matching.",
            "start": "TEXT Scheduled start, ISO local time without offset, before recording margins.",
            "stop": "TEXT Scheduled end, ISO local time without offset, before recording margins.",
            "title": "TEXT Joined programme titles; required for inclusion.",
            "subtitle": "TEXT Joined event text, often episode information; may be empty.",
            "description": "TEXT Joined guide descriptions, including any technical tags; may be empty.",
            "content_code": "INTEGER DVB content classification; NULL if absent or unparseable.",
            "technical_tags": "TEXT JSON array of distinct bracketed tags in description order.",
            "channel_name": "TEXT Channel display name at refresh.",
        },
    ),
    "epg.sqlite.epg_meta": (
        "Snapshot metadata written with epg_event, one row per key.",
        {
            "key": "TEXT Primary key; last_refresh identifies the most recent snapshot fetch.",
            "value": "TEXT For last_refresh, ISO fetch timestamp, not an airing time.",
        },
    ),
    "timer-registry.sqlite.managed_timers": (
        "Planner ownership records keyed by event_key, not a live DVBMS inventory. See timer_payloads for airing details.",
        {
            "event_key": _EVENT_KEY,
            "movie_key": _MOVIE_KEY,
            "timer_signature": "TEXT Fallback match: channel ID|normalized timer title|ISO timer start|ISO timer stop.",
            "timer_guid": "TEXT Optional DVBMS timer GUID used for ownership matching.",
            "timer_id": "TEXT Optional DVBMS timer ID; distinct from guide event ID.",
            "event_aliases": "TEXT JSON array of historical event keys retained across edits.",
            "status": "TEXT active (owned) or obsolete (no longer current); not recording activity.",
            "updated_at": "TEXT UTC ISO timestamp of last ownership update.",
        },
    ),
    "timer-registry.sqlite.movie_includes": (
        "Operator planning inclusions, one per work or whole series; not proof of scheduling.",
        {
            "include_key": "TEXT Primary key: movie: plus work identity or series: plus normalized series identity.",
            "label": "TEXT Display title for the movie or series, without an episode marker for series.",
            "created_at": "TEXT UTC ISO timestamp when the inclusion was stored.",
        },
    ),
    "timer-registry.sqlite.series_exclusions": (
        "Operator planning exclusions from a name or timer, one per normalized title.",
        {
            "exclusion_key": "TEXT Primary key: normalized title before episode marker, otherwise full normalized title.",
            "label": "TEXT Human-readable series or standalone title.",
            "created_at": "TEXT UTC ISO timestamp when the exclusion was stored.",
        },
    ),
    "timer-registry.sqlite.timer_payloads": (
        "Latest committed add/edit per event_key, retained independently of journal pruning for display and recovery.",
        {
            "event_key": _EVENT_KEY,
            "payload_json": _EVENT_PAYLOAD,
            "updated_at": "TEXT UTC ISO timestamp of the saved operation.",
        },
    ),
    "timer-registry.sqlite.timer_operations": (
        "Recovery journal, one row per timer operation. Pending entries survive history pruning.",
        {
            "operation_id": "TEXT Primary key, operation UUID in hex; also used in runs.sqlite.run_operations.",
            "event_key": _EVENT_KEY,
            "movie_key": _MOVIE_KEY,
            "action": _ACTION,
            "payload_json": _EVENT_PAYLOAD + " Deletes instead store timer_id and timer_guid.",
            "status": _OPERATION_STATUS,
            "error": _OPERATION_ERROR,
            "updated_at": _OPERATION_TIME,
        },
    ),
    "runs.sqlite.runs": (
        "Service history, one reconciliation cycle or library scan per run_id. Counts are snapshots, not live totals.",
        {
            "run_id": "TEXT Primary key, run UUID in hex; groups run_operations.",
            "started_at": "TEXT UTC ISO start timestamp.",
            "finished_at": "TEXT UTC ISO finish or interruption cleanup timestamp; NULL while running.",
            "status": "TEXT running, ok, configuration-required (setup incomplete), error, or interrupted (unfinished at restart).",
            "trigger": "TEXT Initiating mode: schedule, manual, replan or library-scan.",
            "error": "TEXT Optional failure summary.",
            "error_detail": "TEXT Optional extended diagnostics; may contain sensitive context.",
            "timers_added": "INTEGER Timer additions reported by reconciliation, default zero.",
            "timers_edited": "INTEGER Timer edits reported by reconciliation, default zero.",
            "timers_deleted": "INTEGER Timer deletions reported by reconciliation, default zero.",
            "timers_skipped": "INTEGER Skipped timer decisions, not a failure count; default zero.",
            "sections": "TEXT JSON map of phase to elapsed seconds: channels, epg, scan, classify, timers, plan, commit as available.",
            "conflicts": "TEXT JSON array of reconciliation conflict messages, not operation IDs.",
            "epg_events": "INTEGER Last known guide event count; NULL when not reported.",
            "library_movies": "INTEGER Library movie index count; NULL when not reported.",
            "managed_timers": "INTEGER Registry ownership row count at finish; NULL for older runs or when not reported.",
        },
    ),
    "runs.sqlite.run_operations": (
        "Journal snapshots keyed by (run_id, operation_id). At finish, only the latest 200 operations updated since start qualify.",
        {
            "run_id": "TEXT Parent runs.run_id.",
            "operation_id": "TEXT Copied timer_operations.operation_id; original journal row may have expired.",
            "event_key": _EVENT_KEY,
            "movie_key": _MOVIE_KEY,
            "action": _ACTION,
            "status": _OPERATION_STATUS,
            "error": _OPERATION_ERROR,
            "updated_at": _OPERATION_TIME,
        },
    ),
    "users.sqlite.users": (
        "Private account directory, one local or provider account per username. Credentials and identity attributes are sensitive.",
        {
            "username": "TEXT Primary key, account login name used by sessions.",
            "password": "TEXT Secret salted PBKDF2-SHA256 verifier, not plaintext; random password for provider accounts.",
            "role": "TEXT Application permissions: admin manages accounts, user_ti can plan timers, user_ro watches.",
            "must_change_password": "INTEGER 1 requires password change, 0 does not.",
            "created_at": "TEXT UTC ISO creation timestamp; distinguishes recreated local chat owners.",
            "play_window_start": "TEXT Inclusive service-local daily playback start, HH:MM; default 19:00.",
            "play_window_end": "TEXT Exclusive service-local daily playback cutoff, HH:MM; default 22:30.",
            "play_mode": "TEXT Playback transport: smb (default network share) or http (server stream).",
            "source": "TEXT Identity source: local (migration default) or oidc (external provider).",
            "subject": "TEXT Optional private provider subject used as stable identity.",
            "email": "TEXT Optional private email from identity provider.",
            "groups": "TEXT Optional JSON array of provider group names, distinct from application role.",
            "password_changed_at": "TEXT Optional UTC ISO password age baseline; legacy accounts backfilled at migration.",
        },
    ),
    "users.sqlite.sessions": (
        "Private login sessions, one row per issued token digest; expired rows may remain until checked.",
        {
            "token": "TEXT Primary key, sensitive SHA-256 hex digest of session token, not the bearer token.",
            "username": "TEXT Account reference to users.username.",
            "expires_at": "TEXT UTC ISO timestamp at or after which the session is invalid.",
        },
    ),
    "chats.sqlite.chats": (
        "Private conversation headers, one per thread, retained by owner. Deleting a thread also deletes its messages.",
        {
            "chat_id": "TEXT Primary key shared with chat_messages.",
            "owner": "TEXT Provider identity, local:username:creation-time or anonymous when auth disabled; NULL legacy threads are admin-only.",
            "title": "TEXT Private title derived from the first question, whitespace normalized and length limited.",
            "created_at": "TEXT UTC ISO timestamp of first saved turn.",
            "updated_at": "TEXT Increasing UTC ISO timestamp of last saved turn, also used to detect concurrent updates.",
        },
    ),
    "chats.sqlite.chat_messages": (
        "Private transcript keyed by (chat_id, seq), stored in question/reply pairs. Access follows chats.owner.",
        {
            "chat_id": "TEXT Parent chats.chat_id.",
            "seq": "INTEGER Zero-based message order within thread; earlier messages may have been pruned.",
            "role": "TEXT user (question) or assistant (reply), not an account permission.",
            "content": "TEXT Private message body, potentially including personal data and media paths.",
            "tool_calls": "TEXT Private JSON array of {name, arguments, ok, result}; result is JSON-encoded text. Clarifications omit result and carry question/options in arguments.",
            "served_by": "TEXT Private JSON object with responding endpoint base_url, model and api; empty string when unavailable.",
            "took_seconds": "REAL Assistant turn elapsed seconds; zero for user messages or unknown legacy timing.",
        },
    ),
    "application-log.sqlite.app_log": (
        "Application log, one row per emitted event. Migrated rows may aggregate repeats; entry_key is no longer unique.",
        {
            "entry_id": "INTEGER Auto-increment primary key for the log row.",
            "entry_key": "TEXT Repeatable grouping key: level|area|caller-supplied key.",
            "level": "TEXT Severity: info, warning or error.",
            "area": "TEXT Reporting application subsystem.",
            "message": "TEXT Log summary; may contain private operational information.",
            "detail": "TEXT Optional extended diagnostic text, potentially sensitive.",
            "link": "TEXT Optional related navigation target.",
            "first_seen_at": "TEXT UTC ISO first occurrence timestamp.",
            "last_seen_at": "TEXT UTC ISO latest occurrence timestamp; same as first for new entries.",
            "occurrences": "INTEGER Events represented by this row; one except for legacy aggregates.",
        },
    ),
}
