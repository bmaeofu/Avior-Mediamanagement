from __future__ import annotations

import re
from datetime import time
from pathlib import Path, PurePosixPath
from typing import Literal, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic import SecretStr


class ConfigError(ValueError):
    """Raised when the application configuration is missing or unsafe."""


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ServerConfig(StrictModel):
    base_url: str
    username: str | None = None
    password: SecretStr | None = None

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        return value.rstrip("/")


class AviorGoConfig(StrictModel):
    mongo_url: str | None = None
    database: str = "Avior"
    timeout_seconds: int = Field(default=10, ge=1, le=60)

    @field_validator("mongo_url")
    @classmethod
    def validate_mongo_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc:
            raise ValueError("mongo_url must be an absolute mongodb:// or mongodb+srv:// URL")
        return value.strip()

    @field_validator("database")
    @classmethod
    def validate_database(cls, value: str) -> str:
        database = value.strip()
        if not database:
            raise ValueError("database must not be empty")
        if any(character in database for character in '/\\."$*<>:|?'):
            raise ValueError("database contains characters that MongoDB does not allow")
        return database


class LogQualityConfig(StrictModel):
    """How to read resolution and audio layout from a DVBMS recording log.

    The log prints one line per stream, e.g.
        PID 5351: H.264 Video, 16:9, 1280x720, 50 fps
        PID 5356: AC3 Audio 5.1, 48 khz, 448 kbps

    Audio classification follows avior-dedup's proven rule set: only the
    recording start window decides multichannel vs stereo, and the last AC3
    audio state line inside that window wins.
    """

    resolution_pattern: str = r"\b(\d{3,4}x\d{3,4})\b"
    audio_start_window_seconds: int = Field(default=25, ge=1)

    @field_validator("resolution_pattern")
    @classmethod
    def validate_resolution_pattern(cls, value: str) -> str:
        try:
            if re.compile(value).groups < 1:
                raise ValueError("pattern must contain at least one capture group")
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return value


class MediaConfig(StrictModel):
    search_paths: tuple[str, ...] = ("/media/tv", "/media/transcoded")
    # The genre tables of move_transcoded, mounted read-only. Its series
    # overrides, EPG genre words and filename keywords decide a genre when the
    # directory and the built-in names do not; the file stays the place where the
    # lists are curated. Missing or unreadable buys nothing but a log line.
    genre_rules: str | None = None
    # Words this service adds on top of its own lists, mapped to the genre they
    # decide. Taken word for word from a rules file only when the operator names
    # it here; an unknown genre is ignored.
    genre_keywords: dict[str, tuple[str, ...]] = {}
    log_quality: LogQualityConfig = LogQualityConfig()
    # Folders DVBViewer writes new recordings into. Their .ts files are offered
    # in the Media Library search while the library does not have a hit, named as
    # Avior-Go will name them - but never enter the index the planner decides on.
    pending_paths: tuple[str, ...] = ()
    # Where the film database's file paths live in this container. It stores them
    # as Kodi sees them, rooted at "/media"; the same files sit under these roots
    # here, so both spellings are kept and a library row finds its film either
    # way. Kodi and Avior mount the same share at different paths.
    kodi_path_roots: tuple[str, ...] = ("/media/tv",)
    # A work is "new" for this many days after it was recorded - a state the
    # collection computes from the sidecar date (file mtime only as fallback),
    # which expires on its own. 0 turns the state off.
    new_window_days: int = Field(default=90, ge=0)

    # Series banners that broadcasters prepend and the EPG omits, e.g.
    # "Heiter bis toedlich - Morden im Norden (3)". The planner also tries the
    # name with the matching banner removed, so the recording is not booked
    # again. Empty disables the second key entirely.
    series_prefixes: tuple[str, ...] = ()
    # A series title that a recording name includes either in front of or behind
    # the episode name ("42 - Die Antwort auf fast alles - Bist Du
    # psychopathisch" and the same text reversed name one episode). Each entry
    # is a regular expression matched at either end.
    series_banners: tuple[str, ...] = ()
    # The suffix Avior-Go appends when it keeps a second, inferior copy:
    # "Film (720p)", "Film (720p, STEREO)", "Film (1080p, 5.1)". The planner
    # strips it to find the copy its own tier would have produced. A year in
    # parentheses must stay, because it separates two different films, and an
    # episode counter must stay as well - hence the narrow marker list.
    quality_tier_pattern: str = (
        r"\s*\((?:sd|hd|uhd|4k|\d{3,4}[pi])(?:\s*,\s*[a-z0-9. ]+)?\)\s*$"
    )
    # Let the quality policy decide about airings the library already has,
    # whatever the rules say. A rule names what is wanted; this switch covers
    # what is already there: an airing whose recording fails the policy (no
    # usable log, a log_include hit, a better picture or audio) is recorded
    # again, an acceptable copy stays. Always on: without it a broken copy of a
    # title no rule mentions stays broken, because no airing enters the
    # comparison. Relaxed airings never become recordings of their own and are
    # never counted as series.
    refresh_known_recordings: bool = True

    @field_validator("quality_tier_pattern")
    @classmethod
    def validate_quality_tier_pattern(cls, value: str) -> str:
        pattern = value.strip()
        if not pattern:
            raise ValueError("quality_tier_pattern must not be empty")
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"invalid quality_tier_pattern {pattern!r}: {exc}") from exc
        return pattern

    @field_validator("pending_paths")
    @classmethod
    def clean_pending_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(value.strip().rstrip("/") for value in values if value.strip())

    @field_validator("series_prefixes")
    @classmethod
    def validate_series_prefixes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for value in values:
            # A prefix is a regular expression; only surrounding whitespace is
            # dropped so a trailing "-?\s*" keeps its meaning.
            banner = value.strip()
            if not banner:
                raise ValueError("a series prefix must not be empty")
            try:
                re.compile(banner)
            except re.error as exc:
                raise ValueError(f"invalid series prefix pattern {banner!r}: {exc}") from exc
            cleaned.append(banner)
        if len({banner.casefold() for banner in cleaned}) != len(cleaned):
            raise ValueError("series prefixes must be unique")
        return tuple(cleaned)

    @field_validator("series_banners")
    @classmethod
    def validate_series_banners(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for value in values:
            banner = value.strip()
            if not banner:
                raise ValueError("a series banner must not be empty")
            try:
                re.compile(banner)
            except re.error as exc:
                raise ValueError(f"invalid series banner pattern {banner!r}: {exc}") from exc
            cleaned.append(banner)
        if len({banner.casefold() for banner in cleaned}) != len(cleaned):
            raise ValueError("series banners must be unique")
        return tuple(cleaned)

    @field_validator("search_paths")
    @classmethod
    def validate_search_paths(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if not values:
            raise ValueError("at least one media search path is required")
        for value in values:
            path = PurePosixPath(value)
            if not path.is_absolute() or ".." in path.parts or not path.is_relative_to("/media"):
                raise ValueError(f"media search path must remain under /media: {value}")
        if len(set(values)) != len(values):
            raise ValueError("media search paths must be unique")
        return values


class EpgConfig(StrictModel):
    """How often the full EPG is fetched from the media server.

    DVBMS refreshes its own EPG every twelve hours, so a shorter interval only
    spends time without gaining information.
    """

    refresh_interval_seconds: int = Field(default=12 * 3600, ge=60)
    # Keep only EPG events whose title matches this regex, before any film rule
    # runs. Intended for narrowing a test to one series without rewriting the
    # rule set. Empty means every stored event is classified.
    title_filter: str | None = None

    @field_validator("title_filter")
    @classmethod
    def validate_title_filter(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"epg.title_filter is not a valid regex: {exc}") from exc
        return value


RECORDING_FORMATS = {"ts": 2, "mpeg": 1, "audio": 0}


def _recording_format(value: object) -> object:
    """Accept the DVBMS number and the word that says what it means."""
    if isinstance(value, str):
        word = value.strip().casefold()
        if word in RECORDING_FORMATS:
            return RECORDING_FORMATS[word]
        raise ValueError(
            f"recording format must be ts, mpeg or audio (numbers 2, 1, 0 also work): {value!r}"
        )
    return value


class ChannelConfig(StrictModel):
    channel_id: str
    epg_id: str
    name: str
    # Vertical resolution the channel broadcasts in. The EPG does not include a
    # resolution tag, so this is the only way to know that a 1080 channel
    # exists. Unset means the resolution rule never fires for this channel.
    resolution: int | None = None
    # A radio channel records audio only and runs no after-recording task.
    radio: bool = False
    # Per-channel timer settings; unset inherits the global value.
    pre_minutes: int | None = Field(default=None, ge=0, le=1000)
    post_minutes: int | None = Field(default=None, ge=0, le=1000)
    # Let DVBMS follow the broadcast: start and stop by the EPG running status,
    # and correct the times from the EPG. Needs a PDC value on the airing.
    epg_timing: bool | None = None
    # Overrides the global recording format: ts, mpeg or audio (0/1/2 work too).
    recording_format: Literal[0, 1, 2] | None = None

    @field_validator("recording_format", mode="before")
    @classmethod
    def normalize_format(cls, value: object) -> object:
        return _recording_format(value)

    @field_validator("resolution")
    @classmethod
    def validate_resolution(cls, value: int | None) -> int | None:
        if value is not None and value not in {576, 720, 1080, 1088, 2160}:
            raise ValueError(
                f"channel resolution must be one of 576, 720, 1080, 1088, 2160: {value}"
            )
        return value


class EpisodePattern(StrictModel):
    """One marker that identifies an episode number inside an EPG title."""

    name: str = Field(min_length=1)
    pattern: str

    @field_validator("pattern")
    @classmethod
    def validate_pattern(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return value


class SeriesConfig(StrictModel):
    episode_patterns: tuple[EpisodePattern, ...]
    # Record the episodes of a series the library already has, even when no
    # rule mentions it. On this installation that adds 246 airings over three
    # weeks of EPG, dominated by daily series, so it stays switchable.
    record_missing_episodes: bool = True
    # Series and magazines the operator never wants. Listed here they survive a
    # lost state directory; the Excluded view still shows what the operator
    # added by hand, and both sources apply.
    exclude: tuple[str, ...] = ()

    @field_validator("exclude")
    @classmethod
    def validate_exclude(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("a series exclude entry must not be empty")
        if len({value.casefold() for value in cleaned}) != len(cleaned):
            raise ValueError("series exclude entries must be unique")
        return tuple(cleaned)

    @field_validator("episode_patterns")
    @classmethod
    def validate_patterns(cls, values: tuple[EpisodePattern, ...]) -> tuple[EpisodePattern, ...]:
        if not values:
            raise ValueError("at least one episode pattern is required")
        names = [entry.name for entry in values]
        if len(names) != len(set(names)):
            raise ValueError("duplicate episode pattern name")
        return values


class RuleCondition(StrictModel):
    field: Literal[
        "title",
        "subtitle",
        "description",
        "content_code",
        "channel_id",
        "start",
        "weekday",
        "episode_number",
        "season",
    ]
    operator: Literal[
        "equals",
        "contains",
        "not_contains",
        "begins_with",
        "ends_with",
        "regex",
        "at_least",
        "at_most",
    ]
    value: str

    @model_validator(mode="after")
    def validate_value(self) -> "RuleCondition":
        # An empty value matches everything: "" as a substring is in every
        # title, and "" as a regex matches the empty string. One such condition
        # would turn its rule into "include everything".
        if not self.value.strip():
            raise ValueError("a condition value must not be empty")
        if self.operator == "regex":
            try:
                re.compile(self.value)
            except re.error as exc:
                raise ValueError(f"invalid regex {self.value!r}: {exc}") from exc
        return self


class FilmRuleConfig(StrictModel):
    id: str
    decision: Literal["include", "exclude"]
    mode: Literal["all", "any"] = "any"
    conditions: tuple[RuleCondition, ...]
    enabled: bool = True
    # None keeps the global timer setting; a rule can widen it to every audio
    # track for the broadcasts it matches.
    all_audio_tracks: bool | None = None

    @field_validator("conditions")
    @classmethod
    def require_conditions(cls, value: tuple[RuleCondition, ...]) -> tuple[RuleCondition, ...]:
        if not value:
            raise ValueError("film rules require at least one condition")
        return value


class QualityConfig(StrictModel):
    resolution_min_improvement_percent: int = Field(ge=0, le=100)
    audio_accuracy: Literal["low", "medium", "high"]


class MetadataProbeWindowConfig(StrictModel):
    """When ffprobe may open a video to fill a missing metadata field.

    Sidecar-derived metadata is cached and needs no video access. A missing
    value used to make a view or a manual rescan open the .mkv with ffprobe at
    any hour, waking the array. With `enabled`, that probe only runs between
    start and end in the timer timezone; outside it the row stays pending.
    """

    enabled: bool = False
    start: time | None = None
    end: time | None = None

    @field_validator("start", "end", mode="before")
    @classmethod
    def validate_window_time(cls, value: object) -> object:
        if value is None or isinstance(value, time):
            return value
        if isinstance(value, str):
            parsed = value.strip()
            if not parsed:
                return None
            try:
                return time.fromisoformat(parsed)
            except ValueError as exc:
                raise ValueError(f"metadata.probe_window must be HH:MM, not {value!r}") from exc
        return value

    @model_validator(mode="after")
    def window_complete(self) -> "MetadataProbeWindowConfig":
        if self.enabled and (self.start is None or self.end is None):
            raise ValueError("metadata.probe_window needs start and end when enabled")
        return self


class MetadataConfig(StrictModel):
    probe_window: MetadataProbeWindowConfig = MetadataProbeWindowConfig()


class TimerConfig(StrictModel):
    max_open_timers_per_movie: int = Field(ge=1)
    pre_minutes: int = Field(ge=0, le=1000)
    post_minutes: int = Field(ge=0, le=1000)
    recording_folder: str = "Auto"
    # ts, mpeg or audio (DVBMS numbers 2/1/0 are accepted as well).
    recording_format: Literal[0, 1, 2] = 2

    @field_validator("recording_format", mode="before")
    @classmethod
    def normalize_format(cls, value: object) -> object:
        return _recording_format(value)
    priority: int = Field(default=50, ge=0, le=100)
    after_process: str | None = "avior_transcode"
    # The channel list already names the audio track DVBViewer treats as the
    # first one, so one track is the default. A rule can ask for all tracks.
    all_audio_tracks: bool = False
    # Start and stop the recording by the EPG running status when the airing
    # includes a PDC. A channel can switch it off.
    epg_timing: bool = True
    # Automatic cycles follow the EPG refresh, because the plan cannot change
    # while the EPG snapshot is unchanged. This value is the floor between two
    # cycles and the retry delay after a failed one.
    reconciliation_interval_seconds: int = Field(default=300, ge=30)
    # How many obsolete timers may be deleted at once. DVBMS rewrites its timer
    # database per delete, which costs ~0.8 s; four at a time cut the cleanup
    # from 116 s to about a third without flooding the server. 1 keeps the old
    # sequential behaviour. Adds and edits stay sequential: they carry PDC
    # monitoring, where a wrong order breaks the recording.
    parallel_deletes: int = Field(default=4, ge=1, le=16)
    # No cycle - scheduled or manual - edits, repurposes or deletes a timer
    # whose recording starts now or within this many minutes. A late EPG
    # correction would otherwise wreck a recording that is about to run; the
    # timer waits for the next cycle instead. 0 turns the window off.
    freeze_window_minutes: int = Field(default=30, ge=0)
    # Daily start of the automatic cycle, in `timezone` ("22:30"). Empty keeps
    # the EPG-driven schedule: a cycle waits for the next EPG refresh.
    schedule_at: time | None = None
    timezone: str = "Europe/Berlin"

    @field_validator("schedule_at", mode="before")
    @classmethod
    def validate_schedule_at(cls, value: object) -> object:
        if value is None or isinstance(value, time):
            return value
        if isinstance(value, str):
            parsed = value.strip()
            if not parsed:
                return None
            try:
                return time.fromisoformat(parsed)
            except ValueError as exc:
                raise ValueError(f"schedule_at must be HH:MM, not {value!r}") from exc
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA timezone: {value}") from exc
        return value


class LlmConfig(StrictModel):
    enabled: bool = False
    base_url: str | None = None
    model: str | None = None
    # Second endpoint, used when the first one cannot answer. A local model on
    # another host is often the only thing that still responds when the primary
    # host is busy.
    fallback_base_url: str | None = None
    fallback_model: str | None = None
    minimum_confidence: float | None = Field(default=None, ge=0, le=1)
    # The chat tab needs a model that calls tools and writes German prose;
    # classification only needs a decide-yes-or-no model. `chat` is its own
    # block because primary and fallback often are different hosts with
    # different models - and only the native Ollama API can set the context per
    # request, which a small fallback instance needs.
    chat: "ChatConfig | None" = None
    # Separate model for classification/decision tasks (genre prefill). Falls
    # back to `chat` when unset, so existing deployments keep working.
    decision: "ChatConfig | None" = None
    # Prompt template for the genre decision job. `{genres}` is replaced by
    # the canonical list and `{items}` by the numbered entries.
    genre_prompt: str | None = None
    # Measured against the running instance: the system prompt alone is ~3,000
    # tokens and the tool schemas another ~1,500, so an 8k window had ~3,700 left
    # for history and a tool result. Thirty messages plus 6,000 characters of
    # result overflowed it, and Ollama truncates silently - the model then answers
    # from half a payload ("episode 334 - Schadensbegrenzung").
    result_chars: int = Field(default=4000, ge=500, le=20000)
    # How many messages of a continued conversation travel with the next turn.
    # The whole thread is sent by the client; this bound exists because the
    # context window is finite and a long chat plus a tool result would overflow.
    history_messages: int = Field(default=12, ge=2, le=200)

    @model_validator(mode="after")
    def validate_enabled_settings(self) -> "LlmConfig":
        if self.enabled and (not self.base_url or not self.model or self.minimum_confidence is None):
            raise ValueError("enabled LLM requires base_url, model, and minimum_confidence")
        return self


class ChatEndpoint(StrictModel):
    base_url: str
    model: str
    # "openai" posts to /chat/completions, "ollama" to the native /api/chat.
    # Only the native API honours num_ctx per request.
    api: Literal["openai", "ollama", "decisions"] = "openai"
    # Bearer token for an OpenAI-compatible host (Gemini's compatibility API,
    # a hosted gateway). A local Ollama needs none.
    api_key: str | None = None
    # Budgets of this host; None inherits the chat's. A hosted model answers in
    # seconds, a local one on a long list query may need the full minute.
    timeout_seconds: float | None = Field(default=None, gt=0, le=600)
    slow_timeout_seconds: float | None = Field(default=None, gt=0, le=900)
    # Optional Decisions API rate limits (requests/minute, tokens/minute,
    # requests/day). None uses the free-tier guards in app.py.
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    rpd_limit: int | None = Field(default=None, ge=1)
    # Context window for this request; None keeps the model's own default.
    # Only used with api: ollama.
    num_ctx: int | None = Field(default=None, ge=512, le=131072)
    # How much a reasoning model may think before it answers. "none" sends
    # think: false to the native API and reasoning_effort: none to the
    # OpenAI-compatible one - the shared library does the same for its plot
    # comparison. None keeps the model's default.
    reasoning: Literal["none", "minimal", "low", "medium", "high"] | None = None
    # Whether this host may start a free-form `query`. None inherits the
    # chat's flag. A fallback that did not start the turn must not begin a
    # query: the measured small model wrote broken JSON and answered the
    # correction with prose. Set via LLM_CHAT_FALLBACK_ALLOW_QUERIES.
    allow_queries: bool | None = None


class ChatConfig(StrictModel):
    base_url: str | None = None
    model: str | None = None
    api: Literal["openai", "ollama", "decisions"] = "openai"
    # Bearer token of the primary host; the fallback carries its own.
    api_key: str | None = None
    # Default budgets for a host that names none of its own.
    timeout_seconds: float | None = Field(default=None, gt=0, le=600)
    slow_timeout_seconds: float | None = Field(default=None, gt=0, le=900)
    # "configured" tries the primary first and the fallback only when it fails;
    # "fastest" reorders by readiness, which suits two local instances but
    # starves a hosted primary in favour of a warm local one.
    preference: Literal["configured", "fastest"] = "configured"
    # Whether the chat may run its own filtered/grouped queries over the
    # library, the EPG decisions and the timers (fields are allow-listed). A
    # capable model profits; a small one writes worse filters than a fixed
    # procedure, so every instance decides via LLM_CHAT_ALLOW_QUERIES.
    allow_queries: bool = True
    num_ctx: int | None = Field(default=None, ge=512, le=131072)
    reasoning: Literal["none", "minimal", "low", "medium", "high"] | None = None
    fallback: ChatEndpoint | None = None
    # Optional Decisions API rate limits (requests/minute, tokens/minute,
    # requests/day). None uses the free-tier guards in app.py.
    rpm_limit: int | None = Field(default=None, ge=1)
    tpm_limit: int | None = Field(default=None, ge=1)
    rpd_limit: int | None = Field(default=None, ge=1)
    # The first attempt against each endpoint may take this long. An average
    # answer finishes in under ten seconds; a host that has not answered after
    # thirty is either busy or cold, and the next endpoint is tried. Only when
    # every endpoint missed the short budget does the long one apply - a list of
    # a hundred films legitimately needs a minute.
    # Reasoning is off by design (see `reasoning`), so the largest measured
    # question - a hundred films over seven days - needs about a minute. Ninety
    # seconds covers it with margin; anything above that is a hung host.
    # The readiness question ("ready?") must be answered inside this window. An
    # idle host answers in well under a second; five seconds separates that from
    # a host that is loading a model or busy with another generation.
    ready_timeout_seconds: float = Field(default=5.0, gt=0, le=120)
    # When no host has the model loaded, the first one is told to load it. A 3.9 GB
    # quantisation took 13 s; fifteen leaves room and is still bounded.
    load_timeout_seconds: float = Field(default=15.0, gt=0, le=300)
    timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    slow_timeout_seconds: float = Field(default=90.0, gt=0, le=900)

    @model_validator(mode="after")
    def validate_endpoint(self) -> "ChatConfig":
        if bool(self.base_url) != bool(self.model):
            raise ValueError("chat needs both base_url and model, or neither")
        # A fallback without its own setting uses the chat's: an operator who
        # switches reasoning off means it for every host that answers, and a
        # fallback that silently thinks for 12-105 s is the slowest surprise.
        # The models are frozen, so the value is copied in, not assigned.
        if self.fallback is not None and self.fallback.reasoning is None:
            return self.model_copy(
                update={
                    "fallback": self.fallback.model_copy(update={"reasoning": self.reasoning})
                }
            )
        return self

    def primary(self) -> ChatEndpoint | None:
        if not self.base_url or not self.model:
            return None
        return ChatEndpoint(
            base_url=self.base_url,
            model=self.model,
            api=self.api,
            api_key=self.api_key,
            num_ctx=self.num_ctx,
            reasoning=self.reasoning,
            timeout_seconds=self.timeout_seconds,
            slow_timeout_seconds=self.slow_timeout_seconds,
            rpm_limit=self.rpm_limit,
            tpm_limit=self.tpm_limit,
            rpd_limit=self.rpd_limit,
        )


class PlayTarget(StrictModel):
    """One client platform: a URL template and how the share looks there."""

    name: str = "desktop"
    template: str
    path_map: dict[str, str] = {}

    def url_for(self, container_path: str | None) -> str | None:
        if not container_path:
            return None
        for prefix, target in self.path_map.items():
            if container_path.startswith(prefix):
                mapped = target.rstrip("\\/") + container_path[len(prefix) :]
                break
        else:
            return None
        # A UNC path the desktop understands has backslashes throughout; a URI
        # for an Android intent keeps the forward ones.
        if mapped.startswith("\\\\") or mapped.startswith("\\\\\\\\"):
            mapped = mapped.replace("/", "\\")
        return self.template.replace("{{path}}", mapped)


class PlaybackConfig(StrictModel):
    """How a recording on the share becomes a link the browser can hand to the OS.

    Browsers cannot start a program by themselves, but a click on a link with a
    registered scheme opens one. Every target names its own template and its own
    view of the share - the desktop opens a UNC path, Android hands an intent to
    VLC - and the interface offers all of them, because only the click knows which
    device the operator is on.
    """

    targets: tuple[PlayTarget, ...] = ()

    def urls_for(self, container_path: str | None) -> list[dict[str, str]]:
        links: list[dict[str, str]] = []
        for target in self.targets:
            url = target.url_for(container_path)
            if url:
                links.append({"name": target.name, "url": url})
        return links


class PoolFolder(StrictModel):
    """A working folder DVBViewer leaves recordings in, and its archive."""

    source: str = ""
    archive: str = ""

    @field_validator("source", "archive")
    @classmethod
    def clean_path(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.source)

    @property
    def archive_path(self) -> str:
        """Where a moved recording lands; defaults to a folder inside the pool."""
        if self.archive:
            return self.archive
        return f"{self.source}/_archive" if self.source else ""


def _clean_folder(value: str) -> str:
    return value.strip().rstrip("/")


class RecordingPoolConfig(PoolFolder):
    """The pool whose recordings are matched against the library by name."""

    # Where "move these" puts a recording besides the recycle bin: the folder the
    # operator works through by hand (Avior-Go picks up what it finds there).
    move_target: str = "/recording_pool/Manual"

    @field_validator("move_target")
    @classmethod
    def clean_move_target(cls, value: str) -> str:
        return _clean_folder(value)


class ShortToleranceConfig(StrictModel):
    """Accepted shortfall for one band of planned lengths.

    `below_minutes` is exclusive and may be left out on the last entry, which
    then catches everything longer.
    """

    minutes: int = Field(ge=0)
    below_minutes: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def bands_ascend(self) -> "ShortToleranceConfig":
        return self


class ShortPoolConfig(PoolFolder):
    """A pool whose recordings are checked against the duration in their .txt."""

    # A recording that ran short is worth a second encode, not the bin.
    move_target: str = "/recording_pool/re_encode"

    @field_validator("move_target")
    @classmethod
    def clean_move_target(cls, value: str) -> str:
        return _clean_folder(value)

    # The defaults are the operating rule: the longer the slot, the more slack a
    # recording may lose before it counts as broken.
    tolerance: tuple[ShortToleranceConfig, ...] = (
        ShortToleranceConfig(below_minutes=10, minutes=2),
        ShortToleranceConfig(below_minutes=60, minutes=3),
        ShortToleranceConfig(below_minutes=90, minutes=4),
        ShortToleranceConfig(below_minutes=120, minutes=5),
        ShortToleranceConfig(minutes=6),
    )

    @field_validator("tolerance")
    @classmethod
    def single_catch_all(
        cls, values: tuple[ShortToleranceConfig, ...]
    ) -> tuple[ShortToleranceConfig, ...]:
        if not values:
            raise ValueError("tolerance needs at least one entry")
        if sum(1 for entry in values if entry.below_minutes is None) > 1:
            raise ValueError("only the last tolerance entry may omit below_minutes")
        return values


class ScrapeConfig(StrictModel):
    """Options passed to the single-file scraper and add_rating rescrape."""

    # Lowest accepted nfo score; avior-dedup uses it in both calls.
    low_score_threshold: float = Field(default=12.0, gt=0)


class MaintenanceConfig(StrictModel):
    """Housekeeping tasks. Every pool folder is one task with its own archive."""

    # Rescrape selected passes this threshold to scraper and add_rating.
    scrape: ScrapeConfig = ScrapeConfig()
    # Duplicates: the library already has the name Avior-Go would write.
    recording_pools: tuple[RecordingPoolConfig, ...] = ()
    # Broken recordings: recorded shorter than the slot in the .txt by more than
    # the accepted tolerance.
    short_pools: tuple[ShortPoolConfig, ...] = ()

    @field_validator("recording_pools", "short_pools")
    @classmethod
    def unique_pool_sources(cls, values: tuple[PoolFolder, ...]) -> tuple[PoolFolder, ...]:
        sources = [pool.source for pool in values if pool.configured]
        if len(sources) != len(set(sources)):
            raise ValueError("duplicate pool source")
        return values

    def pool(self, source: str) -> RecordingPoolConfig | None:
        return next((pool for pool in self.recording_pools if pool.source == source), None)

    def short_pool(self, source: str) -> ShortPoolConfig | None:
        return next((pool for pool in self.short_pools if pool.source == source), None)


class PasswordPolicy(StrictModel):
    """What a password has to look like and how long it stays valid.

    The values are part of the configuration, so the operator can change them
    without a rebuild; the Accounts tab is the only editor.
    """

    min_length: int = Field(default=12, ge=8, le=128)
    require_letter: bool = True
    require_digit: bool = True
    require_symbol: bool = True
    # Characters reachable on any keyboard without a modifier hunt.
    allowed_symbols: str = "+-*/=!?.,;:_()[]{}@#%&$"
    # 0 means a password never expires.
    max_age_days: int = Field(default=0, ge=0, le=3650)

    @field_validator("allowed_symbols")
    @classmethod
    def symbols_present_when_required(cls, value: str) -> str:
        cleaned = "".join(dict.fromkeys(value))
        return cleaned


class AuthConfig(StrictModel):
    password: PasswordPolicy = PasswordPolicy()


class AppConfig(StrictModel):
    server: ServerConfig
    playback: PlaybackConfig = PlaybackConfig()
    media: MediaConfig = MediaConfig()
    epg: EpgConfig = EpgConfig()
    channels: tuple[ChannelConfig, ...] = ()
    film_rules: tuple[FilmRuleConfig, ...] = ()
    series: SeriesConfig = SeriesConfig(
        episode_patterns=(
            EpisodePattern(name="sxxexx", pattern=r"(?:^|[\s(\-])[Ss]\d{1,2}[\s_/]?[Ee]\d{1,2}(?:[\s)\-_]|$)"),
            EpisodePattern(name="folge-gesamt", pattern=r"\s*\(\s*\d{1,6}\s*/\s*\d{1,6}\s*\)\s*$"),
            EpisodePattern(name="folge", pattern=r"\s*\(\s*\d{1,6}\s*\)\s*$"),
            EpisodePattern(name="staffel-folge", pattern=r"[Ss]taffel\s*\d+[^)]*[Ff]olge\s*\d+"),
            EpisodePattern(name="nxn", pattern=r"\b\d{1,2}x\d{1,2}\b"),
            EpisodePattern(name="folge-textlich", pattern=r"\b(?:[Ff]olge|[Ee]pisode|[Ee]p\.?|[Kk]apitel)\s+\d+"),
        )
    )
    quality: QualityConfig
    timer: TimerConfig
    metadata: MetadataConfig = MetadataConfig()
    llm: LlmConfig = LlmConfig()
    avior_go: AviorGoConfig = AviorGoConfig()
    maintenance: MaintenanceConfig = MaintenanceConfig()
    auth: AuthConfig = AuthConfig()

    @field_validator("channels")
    @classmethod
    def unique_channel_ids(cls, values: tuple[ChannelConfig, ...]) -> tuple[ChannelConfig, ...]:
        ids = [channel.channel_id for channel in values]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate channel ID")
        return values

    @field_validator("film_rules")
    @classmethod
    def unique_rule_ids(cls, values: tuple[FilmRuleConfig, ...]) -> tuple[FilmRuleConfig, ...]:
        ids = [rule.id for rule in values]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate film rule ID")
        return values


def load_config(path: str | Path, environ: Mapping[str, str] | None = None) -> AppConfig:
    """Load YAML, apply secret environment variables, then validate fail-closed."""
    env = environ or {}
    config_path = Path(path)
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        # The container starts against a bind mount that may be empty on a fresh
        # deployment; a traceback helps nobody there.
        raise ConfigError(
            f"Die Konfiguration fehlt: {config_path}. "
            "Lege sie an, zum Beispiel: "
            f"cp /app/config.example.yaml {config_path}"
        ) from exc
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read config: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("configuration root must be a YAML mapping")

    data = dict(raw)
    server = dict(data.get("server") or {})
    if env.get("DVBMS_USER") is not None:
        server["username"] = env["DVBMS_USER"]
    if env.get("DVBMS_PASS") is not None:
        server["password"] = env["DVBMS_PASS"]
    data["server"] = server

    # LLM endpoints are deployment configuration and come from the process
    # environment only. A stale YAML llm block is ignored on purpose: if it
    # were merged, a missing environment variable would silently fall back to
    # an old model or endpoint. The legacy classifier keeps its own env
    # switches (LLM_ENABLED/LLM_MINIMUM_CONFIDENCE plus OLLAMA_*).
    llm: dict[str, object] = {}
    if env.get("OLLAMA_BASE_URL"):
        llm["base_url"] = env["OLLAMA_BASE_URL"]
    if env.get("OLLAMA_MODEL"):
        llm["model"] = env["OLLAMA_MODEL"]
    if env.get("OLLAMA_BASE_URL_FALLBACK"):
        llm["fallback_base_url"] = env["OLLAMA_BASE_URL_FALLBACK"]
    if env.get("OLLAMA_MODEL_FALLBACK"):
        llm["fallback_model"] = env["OLLAMA_MODEL_FALLBACK"]
    enabled = (env.get("LLM_ENABLED") or "").strip().lower()
    if enabled in {"1", "true", "yes", "on"}:
        llm["enabled"] = True
    elif enabled in {"0", "false", "no", "off"}:
        llm["enabled"] = False
    if value := (env.get("LLM_MINIMUM_CONFIDENCE") or "").strip():
        llm["minimum_confidence"] = value
    # The chat tab needs a model that calls tools and writes German prose; the
    # classifier only decides yes or no. Keeping them apart lets the chat use
    # the better model without changing the classification.
    chat = dict(llm.get("chat") or {})

    def chat_env(name: str) -> str:
        """One namespace for every chat host, hosted or local.

        Provider-neutral because Gemini's OpenAI-compatible endpoint is not an
        Ollama setting, and the operator sets these in the stack environment,
        not in the YAML.
        """
        return (env.get("LLM_CHAT_" + name) or "").strip()

    if value := chat_env("BASE_URL"):
        chat["base_url"] = value
    if value := chat_env("MODEL"):
        chat["model"] = value
    if value := chat_env("API"):
        chat["api"] = value
    # A hosted, OpenAI-compatible host (Gemini's compatibility API) needs a
    # bearer token; the local fallback needs none. One name per value: the key
    # from AI Studio is set in LLM_CHAT_API_KEY like any other chat setting.
    if value := chat_env("API_KEY"):
        chat["api_key"] = value
    if value := chat_env("NUM_CTX"):
        chat["num_ctx"] = value
    if value := chat_env("TIMEOUT_SECONDS"):
        chat["timeout_seconds"] = value
    if value := chat_env("SLOW_TIMEOUT_SECONDS"):
        chat["slow_timeout_seconds"] = value
    if value := chat_env("READY_TIMEOUT_SECONDS"):
        chat["ready_timeout_seconds"] = value
    if value := chat_env("LOAD_TIMEOUT_SECONDS"):
        chat["load_timeout_seconds"] = value
    if value := chat_env("ORDER"):
        chat["preference"] = value
    # Off switches the free-form query procedure off for this instance, so it
    # is only offered to models that can write a structured filter.
    if value := chat_env("ALLOW_QUERIES"):
        chat["allow_queries"] = value
    # "think: false" is what Ollama calls it; both spellings set the same field.
    think = chat_env("THINK").lower()
    if think in {"false", "0", "no", "off"}:
        chat["reasoning"] = "none"
    elif think in {"true", "1", "yes", "on"} and not chat.get("reasoning"):
        chat["reasoning"] = None
    # What one tool result may carry and how much of a thread travels along.
    if value := chat_env("RESULT_CHARS"):
        llm["result_chars"] = value
    if value := chat_env("HISTORY_MESSAGES"):
        llm["history_messages"] = value
    # Same switch the shared library uses for its plot comparison: the chat has
    # its own value, and OLLAMA_REASONING_EFFORT applies to both.
    effort = chat_env("REASONING_EFFORT").lower()
    if effort:
        chat["reasoning"] = effort

    fallback = dict(chat.get("fallback") or {})
    if value := chat_env("FALLBACK_BASE_URL"):
        fallback["base_url"] = value
    if value := chat_env("FALLBACK_MODEL"):
        fallback["model"] = value
    if value := chat_env("FALLBACK_API"):
        fallback["api"] = value
    if value := chat_env("FALLBACK_API_KEY"):
        fallback["api_key"] = value
    if value := chat_env("FALLBACK_NUM_CTX"):
        fallback["num_ctx"] = value
    if value := chat_env("FALLBACK_TIMEOUT_SECONDS"):
        fallback["timeout_seconds"] = value
    if value := chat_env("FALLBACK_SLOW_TIMEOUT_SECONDS"):
        fallback["slow_timeout_seconds"] = value
    # The fallback may take over any turn, but it must not initiate a query of
    # its own: set this to false for a small model, leave the primary alone.
    if value := chat_env("FALLBACK_ALLOW_QUERIES"):
        fallback["allow_queries"] = value
    # The fallback inherits the chat's setting: an operator who switches reasoning
    # off means it for every host that answers, and a fallback that silently
    # thinks for 12-105 s is the slowest possible surprise.
    fallback_think = chat_env("FALLBACK_THINK").lower()
    fallback_effort = "none" if fallback_think in {"false", "0", "no", "off"} else ""
    fallback_effort = (
        chat_env("FALLBACK_REASONING_EFFORT") or fallback_effort or effort or ""
    ).lower()
    if fallback_effort:
        fallback["reasoning"] = fallback_effort
    if fallback:
        chat["fallback"] = fallback
    if chat:
        llm["chat"] = chat

    decision = dict(llm.get("decision") or {})

    def decision_env(name: str) -> str:
        return (env.get("LLM_DECISION_" + name) or "").strip()

    if value := decision_env("BASE_URL"):
        decision["base_url"] = value
    if value := decision_env("MODEL"):
        decision["model"] = value
    if value := decision_env("API"):
        decision["api"] = value
    if value := decision_env("API_KEY"):
        decision["api_key"] = value
    if value := decision_env("NUM_CTX"):
        decision["num_ctx"] = value
    if value := decision_env("TIMEOUT_SECONDS"):
        decision["timeout_seconds"] = value
    if value := decision_env("SLOW_TIMEOUT_SECONDS"):
        decision["slow_timeout_seconds"] = value
    if value := decision_env("RPM"):
        decision["rpm_limit"] = value
    if value := decision_env("TPM"):
        decision["tpm_limit"] = value
    if value := decision_env("RPD"):
        decision["rpd_limit"] = value
    think = decision_env("THINK").lower()
    if think in {"false", "0", "no", "off"}:
        decision["reasoning"] = "none"
    elif think in {"true", "1", "yes", "on"} and not decision.get("reasoning"):
        decision["reasoning"] = None
    effort = decision_env("REASONING_EFFORT").lower()
    if effort:
        decision["reasoning"] = effort

    decision_fallback = dict(decision.get("fallback") or {})
    if value := decision_env("FALLBACK_BASE_URL"):
        decision_fallback["base_url"] = value
    if value := decision_env("FALLBACK_MODEL"):
        decision_fallback["model"] = value
    if value := decision_env("FALLBACK_API"):
        decision_fallback["api"] = value
    if value := decision_env("FALLBACK_API_KEY"):
        decision_fallback["api_key"] = value
    if value := decision_env("FALLBACK_NUM_CTX"):
        decision_fallback["num_ctx"] = value
    if value := decision_env("FALLBACK_TIMEOUT_SECONDS"):
        decision_fallback["timeout_seconds"] = value
    if value := decision_env("FALLBACK_SLOW_TIMEOUT_SECONDS"):
        decision_fallback["slow_timeout_seconds"] = value
    if value := decision_env("FALLBACK_RPM"):
        decision_fallback["rpm_limit"] = value
    if value := decision_env("FALLBACK_TPM"):
        decision_fallback["tpm_limit"] = value
    if value := decision_env("FALLBACK_RPD"):
        decision_fallback["rpd_limit"] = value
    fallback_think = decision_env("FALLBACK_THINK").lower()
    fallback_effort = "none" if fallback_think in {"false", "0", "no", "off"} else ""
    fallback_effort = (
        decision_env("FALLBACK_REASONING_EFFORT") or fallback_effort or effort or ""
    ).lower()
    if fallback_effort:
        decision_fallback["reasoning"] = fallback_effort
    # A decision model configured without an explicit endpoint inherits the
    # chat's host (README: base_url/model fall back to chat). Gemini Decision
    # models live on the dedicated Decisions API, not on the OpenAI-compatible
    # endpoint, so their model name selects that protocol and its default host.
    if decision:
        if not decision.get("api") and str(decision.get("model") or "").startswith(
            "gemini-decision-"
        ):
            decision["api"] = "decisions"
        if not decision.get("base_url"):
            if decision.get("api") == "decisions":
                decision["base_url"] = "https://generativelanguage.googleapis.com/v1beta"
            elif chat.get("base_url"):
                decision["base_url"] = chat["base_url"]
            elif llm.get("base_url"):
                decision["base_url"] = llm["base_url"]
        if not decision.get("model") and chat.get("model"):
            decision["model"] = chat["model"]
        if not decision.get("api_key") and chat.get("api_key"):
            decision["api_key"] = chat["api_key"]
    if decision_fallback:
        if not decision_fallback.get("api") and str(
            decision_fallback.get("model") or ""
        ).startswith("gemini-decision-"):
            decision_fallback["api"] = "decisions"
        if not decision_fallback.get("base_url"):
            if decision_fallback.get("api") == "decisions":
                decision_fallback["base_url"] = (
                    "https://generativelanguage.googleapis.com/v1beta"
                )
            elif decision.get("base_url"):
                decision_fallback["base_url"] = decision["base_url"]
            elif chat.get("base_url"):
                decision_fallback["base_url"] = chat["base_url"]
        if not decision_fallback.get("model") and decision.get("model"):
            decision_fallback["model"] = decision["model"]
        if not decision_fallback.get("api_key"):
            if decision.get("api_key"):
                decision_fallback["api_key"] = decision["api_key"]
            elif chat.get("api_key"):
                decision_fallback["api_key"] = chat["api_key"]
        decision["fallback"] = decision_fallback
    if decision:
        llm["decision"] = decision
    if value := (env.get("LLM_GENRE_PROMPT") or "").strip():
        llm["genre_prompt"] = value
    data["llm"] = llm

    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
