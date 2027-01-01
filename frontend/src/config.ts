import yaml from "js-yaml";

export interface ServerConfig {
  base_url: string;
  username?: string | null;
  password?: string | null;
  authenticated?: boolean;
}

export interface ChannelConfig {
  channel_id: string;
  epg_id: string;
  name: string;
}

export interface RuleCondition {
  field: "title" | "subtitle" | "description" | "content_code" | "channel_id" | "start"
    | "weekday" | "episode_number" | "season";
  operator: "equals" | "contains" | "not_contains" | "begins_with" | "ends_with"
    | "regex" | "at_least" | "at_most";
  value: string;
}

export interface FilmRule {
  id: string;
  decision: "include" | "exclude";
  mode: "all" | "any";
  enabled: boolean;
  conditions: RuleCondition[];
}

export interface AppConfig {
  server: ServerConfig;
  playback?: {
    targets: { name: string; template: string; path_map: Record<string, string> }[];
  };
  avior_go: {
    mongo_url: string | null;
    database: string;
    timeout_seconds: number;
  };
  media: {
    search_paths: string[];
    // Carried through untouched: the form does not edit them, but a save must
    // not drop them.
    series_prefixes?: string[];
    pending_paths?: string[];
    series_banners?: string[];
    log_quality?: { resolution_pattern: string; audio_start_window_seconds: number };
  };
  series?: {
    episode_patterns?: { name: string; pattern: string }[];
    record_missing_episodes?: boolean;
    exclude?: string[];
    episode_prefill_timeout_seconds?: number;
  };
  epg?: { refresh_interval_seconds?: number; title_filter?: string };
  channels: ChannelConfig[];
  film_rules: FilmRule[];
  quality: {
    resolution_min_improvement_percent: number;
    audio_accuracy: "low" | "medium" | "high";
  };
  timer: {
    max_open_timers_per_movie: number;
    pre_minutes: number;
    post_minutes: number;
    recording_folder: string;
    recording_format: 0 | 1 | 2;
    priority: number;
    after_process: string | null;
    reconciliation_interval_seconds: number;
    reconcile_cron?: string | null;
    library_scan_cron?: string | null;
    timezone: string;
  };
  // When ffprobe may open library videos; off means at any time.
  metadata?: {
    probe_window: { enabled: boolean; start: string | null; end: string | null };
  };
  // Housekeeping works on the share, not on /media: the pool folder DVBViewer
  // writes into and the folder a redundant recording is moved to.
  maintenance?: {
    recording_pools?: {
      source?: string;
      archive?: string;
    }[];
  };
}

export const EPISODE_PREFILL_TIMEOUT_MIN = 15;
export const EPISODE_PREFILL_TIMEOUT_MAX = 600;
export const EPISODE_PREFILL_TIMEOUT_DEFAULT = 60;

export function isValidEpisodePrefillTimeout(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= EPISODE_PREFILL_TIMEOUT_MIN &&
    value <= EPISODE_PREFILL_TIMEOUT_MAX
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function sanitizePublicConfig(config: AppConfig): AppConfig {
  const { authenticated: _authenticated, password: _password, ...server } = config.server;
  return JSON.parse(JSON.stringify({ ...config, server })) as AppConfig;
}

export function dumpConfig(config: AppConfig): string {
  return yaml.dump(sanitizePublicConfig(config), {
    // Keep each keyword list on one line so separators stay visible in YAML.
    lineWidth: -1,
    noRefs: true,
    sortKeys: false,
  });
}

export function parseConfigYaml(source: string): AppConfig {
  const parsed: unknown = yaml.load(source);
  if (!isRecord(parsed)) {
    throw new Error("Configuration must be a YAML mapping.");
  }
  const server = requireRecord(parsed.server, "server");
  const quality = requireRecord(parsed.quality, "quality");
  const timer = requireRecord(parsed.timer, "timer");
  for (const key of ["reconcile_cron", "library_scan_cron"]) {
    const value = timer[key];
    if (value == null) continue;
    if (typeof value !== "string") {
      throw new Error(`Configuration section 'timer.${key}' must be a string or null.`);
    }
    timer[key] = value.trim() || null;
  }
  const mediaValue = parsed.media ?? { search_paths: ["/media/tv", "/media/transcoded"] };
  const media = requireRecord(mediaValue, "media");
  if (!Array.isArray(media.search_paths) || media.search_paths.some((path) => typeof path !== "string")) {
    throw new Error("Configuration section 'media.search_paths' must be a list of strings.");
  }
  if (parsed.series !== undefined) {
    const series = requireRecord(parsed.series, "series");
    const timeout = series.episode_prefill_timeout_seconds ?? EPISODE_PREFILL_TIMEOUT_DEFAULT;
    if (!isValidEpisodePrefillTimeout(timeout)) {
      throw new Error(
        "Configuration section 'series.episode_prefill_timeout_seconds' must be an integer between 15 and 600.",
      );
    }
    parsed.series = { ...series, episode_prefill_timeout_seconds: timeout };
  }
  const channels = requireRecordArray(parsed.channels ?? [], "channels");
  const filmRules = requireRecordArray(parsed.film_rules ?? [], "film_rules");
  for (const [index, rule] of filmRules.entries()) {
    requireRecordArray(rule.conditions, `film_rules[${index}].conditions`);
  }
  // LLM settings are deployment environment only; drop any stale YAML block so
  // a GUI save can never write model names or API keys back.
  delete parsed.llm;
  const aviorGo = requireRecord(
    parsed.avior_go ?? { mongo_url: null, database: "Avior", timeout_seconds: 10 },
    "avior_go",
  );
  const mongoUrl = aviorGo.mongo_url ?? null;
  if (mongoUrl !== null && typeof mongoUrl !== "string") {
    throw new Error("Configuration section 'avior_go.mongo_url' must be a string or null.");
  }
  const database = aviorGo.database ?? "Avior";
  if (typeof database !== "string" || !database.trim()) {
    throw new Error("Configuration section 'avior_go.database' must be a non-empty string.");
  }
  const timeoutSeconds = aviorGo.timeout_seconds ?? 10;
  if (typeof timeoutSeconds !== "number" || !Number.isFinite(timeoutSeconds) || timeoutSeconds < 1) {
    throw new Error("Configuration section 'avior_go.timeout_seconds' must be a positive number.");
  }
  const metadata = requireRecord(parsed.metadata ?? {}, "metadata");
  const probeWindow = requireRecord(metadata.probe_window ?? {}, "metadata.probe_window");
  return {
    ...parsed,
    server,
    metadata: {
      ...metadata,
      probe_window: { enabled: false, start: null, end: null, ...probeWindow },
    },
    // Keep every other media key (such as series_prefixes and series_banners)
    // intact across GUI saves.
    media: { ...media, search_paths: media.search_paths as string[] },
    channels,
    film_rules: filmRules,
    quality,
    timer,
    avior_go: {
      mongo_url: mongoUrl as string | null,
      database: database.trim(),
      timeout_seconds: timeoutSeconds,
    },
  } as unknown as AppConfig;
}

function requireRecord(value: unknown, section: string): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error(`Configuration section '${section}' must be a mapping.`);
  }
  return value;
}

function requireRecordArray(value: unknown, section: string): Record<string, unknown>[] {
  if (!Array.isArray(value) || value.some((entry) => !isRecord(entry))) {
    throw new Error(`Configuration section '${section}' must be a list of mappings.`);
  }
  return value;
}
