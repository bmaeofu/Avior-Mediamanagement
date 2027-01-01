import type { ChannelConfig } from "./config";

export interface ScrapeCandidate {
  id: string;
  kind: "movie" | "series" | "episode";
  title: string;
  original_title: string | null;
  year: number | null;
  runtime: number | null;
  plot: string | null;
  countries: string[];
  cast: string[];
  tmdb_id: number | null;
  imdb_id: string | null;
  series_title: string | null;
  season: number | null;
  episode: number | null;
  seasons: number[];
  score: number | null;
  plot_sim_score: number | null;
  fit: number | null;
  reason: string | null;
}

export type ScrapeCandidateRequest = { path: string } & (
  | { op: "search" }
  | { op: "more" | "assess" | "titles"; session: string }
  | { op: "episodes"; session: string; series_id: string; season: number }
  | { op: "suggest"; session: string; series_id: string }
);

export interface ScrapePreview {
  session: string;
  path: string;
  running: boolean;
  stage: "search" | "details" | "score" | "chat" | "done" | "error";
  error: string | null;
  warnings: string[];
  source: "txt" | "log" | "none";
  source_year: number | null;
  recording_title: string | null;
  recording_info: string | null;
  recording_plot: string | null;
  view: "titles" | "episodes";
  suggested_id?: string | null;
  has_more: boolean;
  has_unassessed: boolean;
  candidates: ScrapeCandidate[];
}

export interface StatusResponse {
  status: "not-run" | "running" | "ok" | "error" | "configuration-required" | string;
  avior_go_status: "not-configured" | "checking" | "connected" | "error";
  last_run_at: string | null;
  last_error: string | null;
  last_error_detail: string | null;
  unavailable_channels: string[];
  scan_errors: string[];
  scanned_roots: string[];
  root_counts: Record<string, number>;
  root_bytes: Record<string, number>;
  library_movies: number;
  library_scanned_at: string | null;
  phase: string;
  phase_detail: string;
  phase_since: string | null;
  phase_timings: Record<string, number>;
  epg_refreshed_at: string | null;
  epg_stored_events: number;
  epg_events_seen: number;
  timers_added: number;
  timers_edited: number;
  timers_deleted: number;
  timers_skipped: number;
  timers_frozen: number;
  reconciliation_conflicts: string[];
  server_url?: string;
  timezone?: string;
}

export interface ChannelAvailability {
  channel: ChannelConfig;
  allowed: boolean;
}

export interface EpgEvent {
  channel_id: string;
  epg_id: string;
  event_id: string | null;
  pdc: string | null;
  start: string;
  stop: string;
  title: string;
  subtitle: string;
  description: string;
  content_code: number | null;
  technical_tags: string[];
  channel_name: string;
}

export interface DecisionResult {
  event: EpgEvent;
  movie_key: string | null;
  file_name: string;
  action: string;
  reason: string;
  confidence: number | null;
  origin: string;
  timer_action: string;
  timer_reason: string;
  /** The library copy the plan compared against, if one exists. */
  copy_path?: string | null;
  is_series: boolean;
  /** Programme kind "Spielfilm" from the EPG Info line, server-classified. */
  is_spielfilm?: boolean;
  included: boolean;
  /** The title sits on the exclude list: no action is offered for it. */
  excluded?: boolean;
  /** Keys of the list entries, so the row can remove them again. */
  include_key?: string | null;
  exclude_key?: string | null;
}

export interface TimerRecord {
  timer_id: string;
  /** Release year of the airing, from the EPG or the journal. */
  year?: number | null;
  guid: string | null;
  channel_id: string;
  event_id: string | null;
  pdc: string | null;
  start: string;
  stop: string;
  title: string;
  source: string | null;
  recording: boolean;
  movie_key: string | null;
  file_name: string;
  /** Path of the recording in the library, when it already exists. */
  existing?: string | null;
  /** Playback links for that recording, one per configured target. */
  play?: SeriesPlayLink[];
  open: boolean;
  channel_name: string;
  /** The soundtrack the EPG names ("5.1", "5.0", "2.0"); never null, see `audio_source`. */
  audio?: string | null;
  /** Where the layout came from: the EPG, a library copy, the series, or the stereo default. */
  audio_source?: "epg" | "library" | "series" | "assumed" | null;
  subtitle: string;
  /** The airing's plot, from the snapshot or the journal. */
  description?: string;
  epg_start: string;
  epg_stop: string;
  epg_source: "journal" | "derived" | "timer";
  reason: string;
  reason_recorded: boolean;
  // "unmatched" when no registry entry claims the timer, so its journal entry
  // and reason are unavailable.
  ownership: "matched" | "unmatched";
  is_series: boolean;
  /** Programme kind "Spielfilm" from the EPG Info line, server-classified. */
  is_spielfilm?: boolean;
}

export interface TimerResponse {
  managed: TimerRecord[];
  external: TimerRecord[];
}

export interface HistoryEntry {
  operation_id: string;
  event_key: string;
  movie_key: string;
  action: string;
  status: "pending" | "committed" | "failed" | string;
  error: string | null;
  updated_at: string;
}

export interface RunSummary {
  run_id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  trigger: string;
  error: string | null;
  added: number;
  edited: number;
  deleted: number;
  skipped: number;
  epg_events: number | null;
  library_movies: number | null;
  /** Timers the registry owned when the cycle ended; null for older rows. */
  managed_timers: number | null;
}

export interface RunOperation {
  operation_id: string;
  event_key: string;
  movie_key: string;
  action: string;
  status: string;
  error: string | null;
  updated_at: string;
}

export interface RunDetail extends RunSummary {
  error_detail: string | null;
  sections: Record<string, number>;
  conflicts: string[];
  operations: RunOperation[];
}

export interface IncludeRow {
  key: string;
  label: string;
  kind: "movie" | "series" | string;
  created_at: string;
  airings: number;
  upcoming: number;
  next_start: string | null;
  next_channel: string | null;
  next_plan: string | null;
}

export interface ExcludedSeries {
  key: string;
  label: string;
  // "config" entries come from series.exclude and cannot be removed here.
  source?: "config" | "operator";
}

export interface ServedBy {
  base_url?: string;
  model?: string;
  api?: string;
}

/** A configured host that could not answer this turn. */
export interface SkippedHost {
  base_url?: string;
  model?: string;
  reason?: string;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  /** Which instance and model wrote this answer. */
  served_by?: ServedBy;
  /** Hosts that were tried first and failed, with the reason. */
  skipped?: SkippedHost[];
  /** Seconds the model needed for this answer. */
  took_seconds?: number;
  /** What the tools returned for this answer, so its links stay with it. */
  tool_calls?: ChatToolCall[];
}

export interface ChatToolCall {
  name: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  /** The trimmed procedure result, so the answer can be checked against it. */
  result?: string;
}

export interface ChatOffer {
  estimate?: { seconds: number | null; label: string };
  freshness?: { stale: boolean; reasons: string[] };
  note?: string;
}

export type ChatEvent =
  | { type: "progress"; stage: string; model?: string; tool?: string }
  | { type: "tool"; call: ChatToolCall }
  | { type: "delta"; text: string }
  | { type: "done"; result: ChatResponse }
  | { type: "error"; message: string };

export interface ChatResponse {
  reply: string;
  tool_calls: ChatToolCall[];
  reconcile_offer: ChatOffer | null;
  /** The instance and model that produced this answer. */
  served_by?: ServedBy;
  /** Hosts tried before this one that failed, with the reason. */
  skipped?: SkippedHost[];
  /** Seconds the model needed for this answer. */
  took_seconds?: number;
  /** Paths the answer named that no tool result delivered. */
  unverified_paths?: string[];
  /** The archived conversation this turn belongs to. */
  chat_id?: string;
  chat_title?: string;
}

export interface ChatSummary {
  chat_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: number;
}

export interface ArchivedMessage {
  role: "user" | "assistant";
  content: string;
  tool_calls: ChatToolCall[];
  served_by?: ServedBy;
  took_seconds?: number;
}

export interface ChatThread {
  chat_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: ArchivedMessage[];
}

export interface SeriesPlayLink {
  name: string;
  url: string;
}

export interface SeriesLibraryRow {
  /** Episode number from the file name; null when the name has none. */
  number: number | null;
  /** Season from the file name or its folder; null when neither names one. */
  season?: number | null;
  /** Episode within that season, from the cached series guide. */
  episode_in_season?: number | null;
  /** Recording date/time from the sidecar, as an ISO date or datetime. */
  recorded_at?: string | null;
  duration_minutes?: number | null;
  /** Year from the .txt sidecar (Info= or the production line); null when absent. */
  year?: number | null;
  episode: string;
  copies: number;
  path: string;
  resolution: string | null;
  /** Avior's name key of the work, shared by every copy of it. */
  mark_key?: string;
  /** The account's own rating of this work, 1-5, or null. */
  rating?: number | null;
  /** The account's watch status of this work; null when it has none. */
  status?: string | null;
  /** When the account set that status; null for marks made before the field. */
  status_at?: string | null;
  play?: SeriesPlayLink[];
}

export interface SeriesPlannedRow {
  start: string | null;
  channel: string | null;
  title: string;
}

export interface SeriesAiringRow extends SeriesPlannedRow {
  rule?: string;
  plan?: string;
}

export interface SeriesResponse {
  series: string;
  key?: string;
  reason?: string;
  /** The episode guide is being fetched in the background; reload to see it. */
  guide_pending?: boolean;
  truncated?: boolean;
  returned?: number;
  suggestions?: string[];
  hint?: string;
  library_count?: number;
  planned_count?: number;
  airing_count?: number;
  library?: SeriesLibraryRow[];
  planned?: SeriesPlannedRow[];
  airing?: SeriesAiringRow[];
}

export interface LibraryRow {
  name: string;
  /** The account's own rating of this work, 1-5, or null. */
  rating?: number | null;
  /** The account's watch status of this work; null when it has none. */
  status?: string | null;
  /** When the account set that status; null for marks made before the field. */
  status_at?: string | null;
  /** Release year from the file name or the sidecar. */
  year?: number | null;
  /** True when the file is still in the pool, not in the library. */
  pending?: boolean;
  /** The filing directory bucket, now labelled "Mediapfad" in the UI. */
  genre: string;
  /** Real genres from the film database / TMDB / EPG / LLM. */
  content_genres?: string[] | null;
  /** Fixed programme types derived from the recording's metadata. */
  program_types?: string[] | null;
  path: string;
  width: number | null;
  height: number | null;
  audio_channels: number[];
  log_status: string;
  duration_minutes: number | null;
  resolution?: string | null;
  /** Recording date/time from the sidecar, as an ISO date or datetime. */
  recorded_at?: string | null;
  /** Errors the recording log reports; null when there is no log. */
  errors?: number | null;
  imdb_rating?: number | null;
  imdb_votes?: number | null;
  /** TMDB id of the film database entry for this path; null when there is none. */
  film_db_tmdb_id?: number | null;
  /** Existing MKV files with the same Avior name as this pending recording. */
  library_matches?: string[];
  /** "5.1" or "2.0" from the log; null when it does not say. */
  audio?: string | null;
  /** Avior's name key of the work, shared by every copy of it. */
  mark_key?: string;
  /** Resolved series name when this recording is a series episode; null for films. */
  series_name?: string | null;
  play?: SeriesPlayLink[];
}

export interface MetadataIndexProgress {
  processed: number;
  total: number;
  complete: boolean;
  running: boolean;
  pending: boolean;
  warm_processed?: number;
  warm_total?: number;
  sidecar_cache_warmed?: boolean;
}

export interface SeriesCatalogRow {
  key: string;
  name: string;
  /** One recording of the series, the source a whole-series move validates. */
  path?: string | null;
  /** Every folder the series' recordings live in (sorted, absolute). */
  directories?: string[];
  /** The folder the series lives in, or the deepest parent its copies share. */
  directory?: string | null;
  seasons: number | null;
  episodes: number;
  /** IMDb series rating (0-10), fetched on demand and cached; null until fetched. */
  imdb_rating?: number | null;
  imdb_votes?: number | null;
  imdb_id?: string | null;
  /** Real genres of the series' episodes. */
  content_genres?: string[] | null;
  /** Account watch status derived from the series' episode works; null when unclassified/no work. */
  status?: string | null;
  /** Median of the account's own episode ratings; null when unrated by the account. */
  user_rating?: number | null;
}

export interface SeriesRatingResponse {
  key: string;
  name: string;
  imdb_rating: number | null;
  imdb_votes: number | null;
  imdb_id: string | null;
  source_url?: string | null;
}

export interface SeriesRatingSuggestion {
  query: string;
  label: string;
  imdb_id: string | null;
  source: string;
  imdb_rating: number | null;
  imdb_votes: number | null;
}

export interface GenresPrefillStatus {
  running: boolean;
  total: number;
  done: number;
  found: number;
  failed: number;
  current: string | null;
  started_at: number | null;
  finished_at: number | null;
  error: string | null;
}

export interface SeriesRatingPrefillStatus {
  phase?: "direct" | "alternatives" | "votes" | "complete" | null;
  running: boolean;
  total: number;
  done: number;
  found: number;
  failed: number;
  current: string | null;
  started_at: number | null;
  finished_at: number | null;
  error: string | null;
}

export type SeriesGuidePrefillStatus = SeriesRatingPrefillStatus;

export type EpisodePrefillPhase = "waiting" | "running" | "complete" | "error" | "cancelled";

export interface EpisodePrefillAfterwork {
  path: string;
  kind: string;
  error: string | null;
  attempts: number;
}

export interface EpisodePrefillResult {
  path: string;
  status: "applied" | "skipped" | "failed" | string;
  reason?: string | null;
  pending_afterworks?: EpisodePrefillAfterwork[];
  error?: string | null;
}

export interface EpisodePrefillStatus {
  running: boolean;
  phase: EpisodePrefillPhase | null;
  total: number;
  done: number;
  applied: number;
  skipped: number;
  failed: number;
  current_series: string | null;
  current_episode: string | null;
  error: string | null;
  started_at: number | null;
  finished_at: number | null;
  cancelled: boolean;
  pending_afterworks: EpisodePrefillAfterwork[];
  provider_notices: string[];
  client_job_id?: string | null;
  results?: EpisodePrefillResult[];
}

export interface SeriesRatingSuggestionsResponse {
  name: string;
  suggestions: SeriesRatingSuggestion[];
  llm_available: boolean;
  llm_titles: string[];
}

export interface SeriesCatalogResponse {
  series: SeriesCatalogRow[];
  total: number;
  /** The catalog size without the per-recording filters. */
  total_all?: number;
  /** Genres the catalog holds; the filter offers exactly these. */
  genres?: string[];
  /** Real content genres present in the index. */
  content_genres?: string[];
  /** All canonical genre values the filter may offer. */
  content_genre_options?: string[];
  returned: number;
  limit: number;
  offset: number;
  sort: string;
  metadata_index?: MetadataIndexProgress;
  total_exact?: boolean;
}

export interface LibraryResponse {
  /** Configured roots the last scan did not cover. */
  missing_roots?: string[];
  /** How many roots the configuration names, so "2 of 4" needs no config. */
  roots_configured?: number;
  query: string;
  kind: string;
  root: string;
  log_status: string;
  /** Genres the index can name; the filter offers these. */
  genres?: string[];
  /** Real content genres present in the index. */
  content_genres?: string[];
  /** All canonical genre values the filter may offer. */
  content_genre_options?: string[];
  /** Fixed programme types derived from the recording metadata. */
  program_types_options?: string[];
  /** Resolutions the index can name; the filter offers these. */
  resolutions?: string[];
  /** Audio layouts the index can name; the filter offers these. */
  audios?: string[];
  /** Release years the index can name; the filter offers these. */
  years?: number[];
  sort: string;
  total: number;
  returned: number;
  limit: number;
  offset: number;
  /** True when the server ordered every hit across all pages. */
  sort_applied?: boolean;
  /** True when the hit set exceeded `sort_cap` and only the page could be ordered. */
  sort_limited?: boolean;
  sort_cap?: number;
  /** Background extraction progress for the complete library snapshot. */
  metadata_index?: MetadataIndexProgress;
  /** False while metadata-dependent filters still have unindexed candidates. */
  total_exact?: boolean;
  genres_known: number;
  // Pool files offered only when the library has no hit.
  pending?: LibraryRow[];
  recordings: LibraryRow[];
  roots: string[];
  log_statuses: string[];
  hint?: string;
  suggestions?: string[];
  scanned_at?: string | null;
  freshness?: Record<string, unknown>;
}

export interface LibraryMark {
  watched: boolean;
  wanted: boolean;
}

/// Everything one account said about one work, as the editor shows it.
export interface LibraryMarkDetail extends LibraryMark {
  key: string;
  rating: number | null;
  status: string | null;
  status_at: string | null;
  note: string | null;
}

export interface PoolEntry {
  stem: string;
  title: string;
  channel: string;
  recorded_at: string;
  size: number;
  duration: string | null;
  files?: string[];
  name?: string;
  year?: number | null;
  /** "5.1" or "2.0" from the recording log; null when it does not say. */
  audio?: string | null;
  /** The `Errors:` sum of the pool recording's own log; null without a log. */
  errors?: number | null;
  /** The same sum for the matched library copy; null without a copy or log. */
  library_errors?: number | null;
  /** Slot length from the `.txt`, runtime from the `.log`, and their gap. */
  planned_seconds?: number | null;
  recorded_seconds?: number | null;
  shortfall_seconds?: number | null;
  /**
   * The matched library copy's verdict: "better" when the copy is the better
   * file, "worse" when the pool recording is, "equal" when neither wins.
   */
  verdict?: string | null;
  /** Accepted shortfall for that slot length, in minutes. */
  tolerance_minutes?: number | null;
  library_path?: string;
  library_size?: number;
  /// Play links for the library copy, beside `play` for the pool file.
  library_play?: { name: string; url: string }[];
  /// What the library copy actually is, so a name match can be judged.
  library_duration_minutes?: number | null;
  library_resolution?: string | null;
  // The recording as it lies in the pool, used for the play link.
  path?: string | null;
  play?: SeriesPlayLink[];
}

export interface ShortEntry extends PoolEntry {
  planned_seconds: number;
  /** Already inherited from PoolEntry: `name` is the Avior-Go name. */
  recorded_seconds: number;
  shortfall_seconds: number;
  tolerance_minutes: number;
}

export interface PoolTask {
  kind: "duplicate" | "short";
  configured: boolean;
  ready: boolean;
  source: string;
  archive: string;
  /** Destination folder for the task's second move action (an alternative to the recycle bin). */
  move_target?: string;
  reason?: string | null;
  scanned_at?: string | null;
  recordings?: number;
  duplicates?: PoolEntry[];
  unique?: PoolEntry[];
  too_short?: ShortEntry[];
  skipped?: { stem: string; reason: string }[];
  errors: string[];
}

export interface PoolTasks {
  tasks: PoolTask[];
  /** When the library walk last ran; every name match is answerable only up to it. */
  library_scanned_at?: string | null;
  library_movies?: number;
}

export interface PoolMoveResult {
  moved: { stem: string; files: string[]; bytes: number; target: string }[];
  skipped: { stem: string; reason: string }[];
  errors: { stem: string; error: string }[];
  freed: number;
}
export interface MediathekRow {
  id: string;
  name: string;
  channel: string;
  topic: string;
  title: string;
  description: string;
  recorded_at: string | null;
  duration_minutes: number | null;
  quality: string;
  url: string;
  url_website: string;
  url_hd: string;
  url_sd: string;
  url_lq: string;
  url_cc: string;
  imdb_rating: number | null;
  imdb_votes: number | null;
  genres: string[];
  types: string[];
}

export type MediathekSortField =
  | "channel"
  | "topic"
  | "title"
  | "recorded"
  | "length"
  | "imdb"
  | "genres"
  | "types";

export interface MediathekFilterOptions {
  genres: string[];
  types: string[];
}

export interface MediathekResponse {
  rows: MediathekRow[];
  total: number;
  returned: number;
  warnings: string[];
  sort: string;
  limit: number;
  offset: number;
  query_info?: Record<string, unknown>;
}
