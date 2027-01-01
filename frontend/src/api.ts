import type { AppConfig } from "./config";
import type { LibraryMark, LibraryMarkDetail } from "./types";
import type {
  ChannelAvailability,
  DecisionResult,
  EpisodePrefillStatus,
  ExcludedSeries,
  ChatEvent,
  ChatMessage,
  ChatResponse,
  ChatSummary,
  ChatThread,
  HistoryEntry,
  IncludeRow,
  RunDetail,
  RunSummary,
  ScrapeCandidateRequest,
  ScrapePreview,
  GenresPrefillStatus,
  LibraryResponse,
  MetadataIndexProgress,
  PoolMoveResult,
  MediathekFilterOptions,
  MediathekResponse,
  PoolTask,
  PoolTasks,
  SeriesResponse,
  SeriesCatalogResponse,
  SeriesGuidePrefillStatus,
  SeriesRatingPrefillStatus,
  SeriesRatingResponse,
  SeriesRatingSuggestionsResponse,
  StatusResponse,
  TimerResponse,
} from "./types";

export class HttpRequestError extends Error {
  status?: number;
}

async function fetchResponse(path: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { Accept: "application/json", ...init?.headers },
    });
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(`Cannot reach timer service: ${reason}`);
  }

  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined") {
      // The session expired: dispatch unauthorized so the app opens the login screen.
      window.dispatchEvent(new Event("dvb:unauthorized"));
    }
    let detail = `Request failed (${response.status})`;
    try {
      const body: unknown = await response.json();
      if (typeof body === "object" && body !== null && "detail" in body) {
        const value = body.detail;
        detail = typeof value === "string" ? value : JSON.stringify(value);
      }
    } catch {
      // Keep the HTTP status when the server returned no JSON error body.
    }
    const failure = new HttpRequestError(detail);
    failure.status = response.status;
    throw failure;
  }

  return response;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetchResponse(path, init);
  return response.json() as Promise<T>;
}

export function getStatus(): Promise<StatusResponse> {
  return request("/api/status");
}

export function getChannels(): Promise<ChannelAvailability[]> {
  return request("/api/channels");
}

export function getDecisions(): Promise<DecisionResult[]> {
  return request("/api/decisions");
}

export function getTimers(): Promise<TimerResponse> {
  return request("/api/timers");
}

export interface LogQuery {
  level?: string | null;
  area?: string | null;
  since?: string | null;
  until?: string | null;
  limit?: number;
  offset?: number;
}

export interface LogEntry {
  entry_id: number;
  first_seen_at: string;
  last_seen_at: string;
  level: "error" | "warning" | "info";
  area: string;
  message: string;
  detail: string | null;
  link: string | null;
  occurrences: number;
}

export interface LogResponse {
  entries: LogEntry[];
  total: number;
  counts: Record<string, number>;
}

export function getLog(query: LogQuery = {}): Promise<LogResponse> {
  const params = new URLSearchParams();
  if (query.level) params.set("level", query.level);
  if (query.area) params.set("area", query.area);
  if (query.since) params.set("since", query.since);
  if (query.until) params.set("until", query.until);
  params.set("limit", String(query.limit ?? 100));
  params.set("offset", String(query.offset ?? 0));
  return request(`/api/log?${params.toString()}`);
}

export function recordClientLog(
  level: "error" | "warning" | "info",
  area: string,
  message: string,
  detail?: string | null,
  key?: string,
): Promise<{ recorded: boolean }> {
  return request("/api/log", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ level, area, message, detail: detail ?? null, key: key ?? null }),
  });
}

export function clearLog(): Promise<{ cleared: number }> {
  return request("/api/log", { method: "DELETE" });
}

export function getHistory(): Promise<HistoryEntry[]> {
  return request("/api/history");
}

export async function sendChat(
  messages: ChatMessage[], chatId?: string | null, onEvent?: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const last = messages[messages.length - 1];
  if (last?.role !== "user") throw new Error("Missing question.");
  const response = await fetchResponse("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: onEvent ? "application/x-ndjson" : "application/json" },
    body: JSON.stringify({ messages: [{ role: "user", content: last.content }], chat_id: chatId || undefined }),
    signal,
  });
  if (!onEvent) return response.json();
  if (!response.body) throw new Error("Empty chat response.");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += value ?? "";
      const lines = buffer.split("\n");
      buffer = done ? "" : (lines.pop() ?? "");
      for (const line of lines) {
        if (!line.trim()) continue;
        const event: ChatEvent = JSON.parse(line);
        if (event.type === "error") throw new Error(event.message);
        if (event.type === "done") return event.result;
        onEvent(event);
      }
      if (done) throw new Error("Chat connection interrupted. Please retry.");
    }
  } finally {
    reader.releaseLock();
  }
}

export function getChats(): Promise<ChatSummary[]> {
  return request("/api/chats");
}

export function getChat(chatId: string): Promise<ChatThread> {
  return request(`/api/chats/${encodeURIComponent(chatId)}`);
}

export function deleteChat(chatId: string): Promise<{ deleted: string }> {
  return request(`/api/chats/${encodeURIComponent(chatId)}`, { method: "DELETE" });
}

export function runChatReconcile(): Promise<unknown> {
  return request("/api/chat/reconcile?confirmed=true", { method: "POST" });
}

export function getRuns(): Promise<RunSummary[]> {
  return request("/api/runs?limit=100");
}

export function getRun(runId: string): Promise<RunDetail> {
  return request(`/api/runs/${encodeURIComponent(runId)}`);
}

export interface LoadedConfig {
  config: AppConfig;
  // Fingerprint of the file the editor loaded; a save sends it back.
  revision: string;
}

export interface LibraryMarksResponse {
  marks: Record<string, LibraryMark>;
}

/// The marks of the signed-in account, keyed by the work's Avior name key.
export function getLibraryMarks(): Promise<LibraryMarksResponse> {
  return request("/api/library/marks");
}

export function setLibraryMark(
  path: string,
  patch: { watched?: boolean; wanted?: boolean },
): Promise<{ key: string; watched: boolean; wanted: boolean }> {
  return request("/api/library/marks", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, ...patch }),
  });
}

/// Rating, watch status and note of one recording, for the editor dialog.
export function getLibraryMarkDetail(path: string): Promise<LibraryMarkDetail> {
  return request(`/api/library/marks/detail?path=${encodeURIComponent(path)}`);
}

export function setLibraryMarkDetail(
  path: string,
  fields: {
    rating: number | null;
    status: string | null;
    note: string | null;
    status_at: string | null;
  },
): Promise<LibraryMarkDetail> {
  return request("/api/library/marks/detail", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, ...fields }),
  });
}

/// Rating and watch status for every episode of a series or of one season.
export function setLibraryMarkScope(
  scope: "series" | "season",
  series: string,
  season: number | null,
  fields: { rating: number | null; status: string | null; status_at: string | null },
): Promise<{ updated: number; episodes: number }> {
  return request("/api/library/marks/scope", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope, series, season, ...fields }),
  });
}

export async function loadConfig(): Promise<LoadedConfig> {
  const response = await fetch("/api/config", { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return {
    config: (await response.json()) as AppConfig,
    revision: response.headers.get("x-config-revision") ?? "",
  };
}

export interface SaveConfigResult {
  saved: boolean;
  reconcile: string;
  revision?: string;
  status: StatusResponse;
}

export function saveConfig(yaml: string, revision?: string): Promise<SaveConfigResult> {
  return request("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ yaml, revision }),
  });
}

export function previewCron(expression: string, timezone: string, signal: AbortSignal) {
  return request<{ next_run: string }>("/api/config/cron-preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expression, timezone }),
    signal,
  });
}

export function suggestCron(description: string, timezone: string) {
  return request<{ expression: string; next_runs: string[] }>("/api/config/cron-suggest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ description, timezone }),
  });
}

export function reconcileNow(): Promise<StatusResponse> {
  return request("/api/reconcile", { method: "POST" });
}

/**
 * Re-run classification and planning against the stored EPG snapshot and the
 * cached library. A rule change needs neither a fetch nor a scan; `dryRun`
 * reports what would change without writing a single timer.
 */
export function replan(dryRun = false): Promise<StatusResponse> {
  const query = dryRun ? "?dry_run=true" : "";
  return request(`/api/replan${query}`, { method: "POST" });
}

export function getExclusions(): Promise<ExcludedSeries[]> {
  return request("/api/exclusions");
}

export interface ExclusionResult {
  key: string;
  label: string;
  timer_was_managed: boolean;
  status: StatusResponse;
}

export function excludeTimer(timerId: string): Promise<ExclusionResult> {
  return request("/api/exclusions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ timer_id: timerId }),
  });
}

export function removeExclusion(key: string): Promise<{ removed: string }> {
  return request(`/api/exclusions/${encodeURIComponent(key)}`, { method: "DELETE" });
}

export function getIncludes(): Promise<IncludeRow[]> {
  return request("/api/includes");
}

export interface IncludeItem {
  key: string;
  label: string;
}

export function includeBroadcasts(
  items: IncludeItem[],
): Promise<{ added: number; status: StatusResponse }> {
  return request("/api/includes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });
}

export function removeInclude(key: string): Promise<{ removed: string }> {
  return request(`/api/includes/${encodeURIComponent(key)}`, { method: "DELETE" });
}

export interface PurgeResult {
  candidates: number;
  deleted: number;
  failed: number;
  recreated: number;
}

export function purgeUnreportedTimers(): Promise<PurgeResult> {
  return request("/api/timers/purge-unreported", { method: "POST" });
}

export interface RedundantExternal {
  count: number;
  examples: {
    timer_id: string;
    title: string;
    channel_id: string;
    start: string;
    reason: string;
  }[];
}

export function getRedundantExternal(): Promise<RedundantExternal> {
  return request("/api/timers/redundant-external");
}

export function deleteRedundantExternal(): Promise<{ candidates: number; deleted: number; failed: string[] }> {
  return request("/api/timers/delete-redundant-external", { method: "POST" });
}

export function deleteDuplicateTimers(): Promise<{ deleted: number; failed: string[] }> {
  return request("/api/timers/delete-duplicates", { method: "POST" });
}

export function deleteExternalTimers(timerIds: string[]): Promise<{
  requested: number;
  deleted: number;
  missing: number;
  failed: string[];
}> {
  return request("/api/timers/delete-external", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ timer_ids: timerIds }),
  });
}

export function excludeByName(label: string): Promise<{ key: string; label: string }> {
  return request("/api/exclusions/name", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label }),
  });
}

export interface RulePreviewEntry {
  index: number;
  matches?: number;
  examples?: string[];
  error?: string;
}

export interface RegexSuggestResult {
  pattern: string;
  valid: boolean;
  error: string | null;
  examples: { text: string; expected: boolean; actual: boolean; ok: boolean }[];
}

export function suggestRegex(payload: {
  description: string;
  pattern?: string;
  examples?: { text: string; match: boolean }[];
}): Promise<RegexSuggestResult> {
  return request("/api/rules/regex-suggest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function previewRules(rules: unknown[]): Promise<{ events: number; rules: RulePreviewEntry[] }> {
  return request("/api/rules/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rules }),
  });
}

export function getSeriesEpisodes(
  name: string,
  limit = 300,
  offset = 0,
): Promise<SeriesResponse> {
  return request(
    `/api/series-episodes?name=${encodeURIComponent(name)}&limit=${limit}&offset=${offset}`,
  );
}

export function refreshSeriesGuide(
  name: string,
): Promise<{ refreshed: boolean; pending?: boolean; series: string; key: string }> {
  return request("/api/library/series/guide-refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export interface LibraryQuery {
  q?: string;
  kind?: string | null;
  root?: string | null;
  logStatus?: string | null;
  sort?: string;
  days?: number | null;
  limit?: number;
  offset?: number;
  // Include the pool files as well, even when the library has hits.
  pending?: boolean;
  yearFrom?: number | null;
  yearTo?: number | null;
  // Derived metadata is indexed in the background, so filters run over the full
  // library before the server pages the matching rows.
  genre?: string | null;
  contentGenre?: string | null;
  programType?: string | null;
  resolution?: string | null;
  audio?: string | null;
  fromDate?: string | null;
  toDate?: string | null;
  minMinutes?: number | null;
  maxMinutes?: number | null;
  // IMDb rating from the works copy, 0-10; filters every recording of a work.
  minRating?: number | null;
  maxRating?: number | null;
  minVotes?: number | null;
  maxVotes?: number | null;
  // The account's own rating (the BEWERTUNG column), 1-5 stars.
  minMarkRating?: number | null;
  maxMarkRating?: number | null;
  // TheMovieDB rating from the .nfo, 0-10.
  minTmdbRating?: number | null;
  maxTmdbRating?: number | null;
  // The account's watch status of the film a recording belongs to; the server
  // knows the film through the works copy, so this filters every recording.
  markStatus?: string | null;
}

export interface LibrarySeriesQuery {
  q?: string | null;
  genre?: string | null;
  contentGenre?: string | null;
  yearFrom?: number | null;
  yearTo?: number | null;
  markStatus?: string | null;
  fromDate?: string | null;
  toDate?: string | null;
  minEpisodes?: number | null;
  maxEpisodes?: number | null;
  minSeasons?: number | null;
  maxSeasons?: number | null;
  imdbRatingFrom?: number | null;
  imdbRatingTo?: number | null;
  imdbVotesFrom?: number | null;
  imdbVotesTo?: number | null;
  userRatingFrom?: number | null;
  userRatingTo?: number | null;
  sort?: string;
  limit?: number;
  offset?: number;
}

export function getLibrary(query: LibraryQuery = {}): Promise<LibraryResponse> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.kind) params.set("kind", query.kind);
  if (query.root) params.set("root", query.root);
  if (query.logStatus) params.set("log_status", query.logStatus);
  if (query.sort) params.set("sort", query.sort);
  // 0 is a legitimate bound (year 0, "shorter than 0 minutes" tests), so
  // these test for null, like the rating bounds below.
  if (query.days != null) params.set("days", String(query.days));
  if (query.pending) params.set("pending", "true");
  if (query.yearFrom != null) params.set("year_from", String(query.yearFrom));
  if (query.yearTo != null) params.set("year_to", String(query.yearTo));
  if (query.genre) params.set("genre", query.genre);
  if (query.contentGenre) params.set("content_genre", query.contentGenre);
  if (query.programType) params.set("program_type", query.programType);
  if (query.resolution) params.set("resolution", query.resolution);
  if (query.audio) params.set("audio", query.audio);
  if (query.fromDate) params.set("from_date", query.fromDate);
  if (query.toDate) params.set("to_date", query.toDate);
  if (query.minMinutes != null) params.set("min_minutes", String(query.minMinutes));
  if (query.maxMinutes != null) params.set("max_minutes", String(query.maxMinutes));
  // 0 is a legitimate bound here ("rated at most 0"), so test for null.
  if (query.minRating != null) params.set("min_rating", String(query.minRating));
  if (query.maxRating != null) params.set("max_rating", String(query.maxRating));
  if (query.minVotes != null) params.set("min_votes", String(query.minVotes));
  if (query.maxVotes != null) params.set("max_votes", String(query.maxVotes));
  if (query.minMarkRating != null)
    params.set("min_mark_rating", String(query.minMarkRating));
  if (query.maxMarkRating != null)
    params.set("max_mark_rating", String(query.maxMarkRating));
  if (query.minTmdbRating != null)
    params.set("min_tmdb_rating", String(query.minTmdbRating));
  if (query.maxTmdbRating != null)
    params.set("max_tmdb_rating", String(query.maxTmdbRating));
  if (query.markStatus) params.set("mark_status", query.markStatus);
  params.set("limit", String(query.limit ?? 100));
  params.set("offset", String(query.offset ?? 0));
  return request(`/api/library?${params.toString()}`);
}

export function createLibraryStreamToken(path: string): Promise<{ url: string; expires_in: number }> {
  return request("/api/library/stream-token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
}

export function getGenresPrefill(): Promise<GenresPrefillStatus> {
  return request("/api/library/genres/prefill");
}

export function startGenresPrefill(): Promise<GenresPrefillStatus> {
  return request("/api/library/genres/prefill", { method: "POST" });
}

export function getLibraryMetadataProgress(): Promise<MetadataIndexProgress> {
  return request("/api/library/metadata-progress");
}
export function getMediathek(query: {
  q: string;
  sort?: string;
  limit?: number;
  offset?: number;
  minMinutes?: number | null;
  maxMinutes?: number | null;
  minRating?: number | null;
  maxRating?: number | null;
  fromDate?: string | null;
  toDate?: string | null;
  future?: boolean;
  genre?: string | null;
  type?: string | null;
}): Promise<MediathekResponse> {
  const params = new URLSearchParams();
  params.set("q", query.q);
  params.set("sort", query.sort ?? "recorded-desc");
  params.set("limit", String(query.limit ?? 100));
  params.set("offset", String(query.offset ?? 0));
  if (query.minMinutes != null) params.set("min_minutes", String(query.minMinutes));
  if (query.maxMinutes != null) params.set("max_minutes", String(query.maxMinutes));
  if (query.minRating != null) params.set("min_rating", String(query.minRating));
  if (query.maxRating != null) params.set("max_rating", String(query.maxRating));
  if (query.fromDate) params.set("from_date", query.fromDate);
  if (query.toDate) params.set("to_date", query.toDate);
  if (query.future !== undefined) params.set("future", String(query.future));
  if (query.genre) params.set("genre", query.genre);
  if (query.type) params.set("type", query.type);
  return request(`/api/mediathek?${params.toString()}`);
}

export function getMediathekChannels(): Promise<{ channels: string[] }> {
  return request("/api/mediathek/channels");
}

export function getMediathekFilters(): Promise<MediathekFilterOptions> {
  return request("/api/mediathek/filters");
}

export function getMediathekTopics(channel?: string | null): Promise<{ topics: string[] }> {
  const params = new URLSearchParams();
  if (channel) params.set("channel", channel);
  return request(`/api/mediathek/topics?${params.toString()}`);
}


export function getLibrarySeries(
  query: LibrarySeriesQuery = {},
): Promise<SeriesCatalogResponse> {
  const params = new URLSearchParams();
  if (query.q) params.set("q", query.q);
  if (query.genre) params.set("genre", query.genre);
  if (query.contentGenre) params.set("content_genre", query.contentGenre);
  if (query.yearFrom != null) params.set("year_from", String(query.yearFrom));
  if (query.yearTo != null) params.set("year_to", String(query.yearTo));
  if (query.markStatus) params.set("mark_status", query.markStatus);
  if (query.fromDate) params.set("from_date", query.fromDate);
  if (query.toDate) params.set("to_date", query.toDate);
  if (query.minEpisodes != null) params.set("min_episodes", String(query.minEpisodes));
  if (query.maxEpisodes != null) params.set("max_episodes", String(query.maxEpisodes));
  if (query.minSeasons != null) params.set("min_seasons", String(query.minSeasons));
  if (query.maxSeasons != null) params.set("max_seasons", String(query.maxSeasons));
  if (query.imdbRatingFrom != null) params.set("imdb_rating_from", String(query.imdbRatingFrom));
  if (query.imdbRatingTo != null) params.set("imdb_rating_to", String(query.imdbRatingTo));
  if (query.imdbVotesFrom != null) params.set("imdb_votes_from", String(query.imdbVotesFrom));
  if (query.imdbVotesTo != null) params.set("imdb_votes_to", String(query.imdbVotesTo));
  if (query.userRatingFrom != null) params.set("user_rating_from", String(query.userRatingFrom));
  if (query.userRatingTo != null) params.set("user_rating_to", String(query.userRatingTo));
  if (query.sort) params.set("sort", query.sort);
  params.set("limit", String(query.limit ?? 100));
  params.set("offset", String(query.offset ?? 0));
  return request(`/api/library/series?${params.toString()}`);
}

export function fetchSeriesRating(
  key: string,
  name: string,
  queryName?: string,
  imdbId?: string,
): Promise<SeriesRatingResponse> {
  return request("/api/library/series/rating", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      key,
      name,
      ...(queryName ? { query_name: queryName } : {}),
      ...(imdbId ? { imdb_id: imdbId } : {}),
    }),
  });
}

export function startSeriesRatingsPrefill(votesOnly = false): Promise<SeriesRatingPrefillStatus> {
  const query = votesOnly ? "?votes_only=true" : "";
  return request(`/api/library/series/ratings/prefill${query}`, { method: "POST" });
}

export function getSeriesRatingsPrefill(): Promise<SeriesRatingPrefillStatus> {
  return request("/api/library/series/ratings/prefill");
}

export function startSeriesGuidesPrefill(): Promise<SeriesGuidePrefillStatus> {
  return request("/api/library/series/guides/prefill", { method: "POST" });
}

export function getSeriesGuidesPrefill(): Promise<SeriesGuidePrefillStatus> {
  return request("/api/library/series/guides/prefill");
}

const seriesEpisodesPrefillEndpoint = "/api/library/series/episodes/prefill";

export function getSeriesEpisodesPrefill(): Promise<EpisodePrefillStatus> {
  return request(seriesEpisodesPrefillEndpoint);
}

export function startSeriesEpisodesPrefill(): Promise<EpisodePrefillStatus> {
  return request(seriesEpisodesPrefillEndpoint, { method: "POST" });
}

export function cancelSeriesEpisodesPrefill(): Promise<EpisodePrefillStatus | { cancelled: boolean }> {
  return request(seriesEpisodesPrefillEndpoint, { method: "DELETE" });
}

export function getSeriesRatingSuggestions(
  name: string,
): Promise<SeriesRatingSuggestionsResponse> {
  return request(
    `/api/library/series/rating-suggestions?name=${encodeURIComponent(name)}`,
  );
}

export async function getLibraryMoveTargets(): Promise<string[]> {
  const result = await request<{ directories: string[] }>("/api/library/move-targets");
  return result.directories;
}

export function moveLibrary(
  sources: string[],
  targetDirectory: string,
  series = false,
  seriesName?: string,
): Promise<{ moved: Record<string, unknown>[]; skipped: Record<string, string>[]; errors: Record<string, string>[] }> {
  return request("/api/library/move", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources, target_directory: targetDirectory, series, series_name: seriesName }),
  });
}

export function getLibraryMoveUndo(): Promise<{ available: boolean; count: number }> {
  return request("/api/library/move-undo");
}

export function undoLibraryMove(): Promise<{ undone: Record<string, unknown>[] }> {
  return request("/api/library/move-undo", { method: "POST" });
}

export function getLibrarySuggestions(
  q: string,
  limit = 20,
): Promise<{ series: string[]; titles: string[] }> {
  return request(`/api/library/suggest?q=${encodeURIComponent(q)}&limit=${limit}`);
}

export function getLibrarySidecars(path: string): Promise<{ kinds: string[] }> {
  return request(`/api/library/sidecars?path=${encodeURIComponent(path)}`);
}

/// Plain text, not JSON: the answer is the file itself.
export async function getLibrarySidecar(path: string, kind: string): Promise<string> {
  const url = `/api/library/sidecar?path=${encodeURIComponent(path)}&kind=${encodeURIComponent(kind)}`;
  const response = await fetch(url, { headers: { Accept: "text/plain" } });
  if (!response.ok) {
    throw new Error(`Request failed (${response.status})`);
  }
  return response.text();
}

export interface ScrapeNfoSnapshot {
  tmdb_id: string | null;
  title: string | null;
  year: string | null;
  runtime: number | null;
  nfo_score: number | null;
  plot_sim_score: number | null;
  year_diff: number | null;
  nfo_score_type: string | null;
  nfo_status: string | null;
}

export interface ScrapeDiscrepancyRow {
  path: string;
  year: number | null;
  nfo_year: number | null;
  txt_year: number | null;
  nfo_runtime: number | null;
  video_runtime: number | null;
  runtime_diff: number | null;
  nfo_score: number | null;
  year_diff: number | null;
  plot_sim_score: number | null;
  nfo_score_type: string | null;
  nfo_status: string | null;
  nfo_recommendation: "fits" | "mismatch" | null;
  info_line: string | null;
  tmdb_id: string | null;
  genre: string | null;
  content_genres: string[];
  resolution: string | null;
  log_status: string | null;
  play?: { name: string; url: string }[];
}

export interface ScrapeDiscrepanciesResponse {
  rows: ScrapeDiscrepancyRow[];
  total: number;
}

export function getScrapeDiscrepancies(params: {
  limit?: number;
  offset?: number;
  sort?: string;
  order?: "asc" | "desc";
  root?: string;
  filters?: Record<string, string>;
}): Promise<ScrapeDiscrepanciesResponse> {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (key === "filters") continue;
    if (value !== undefined && value !== "") qs.set(key, String(value));
  }
  if (params.filters && Object.keys(params.filters).length) {
    qs.set("filters", JSON.stringify(params.filters));
  }
  return request(`/api/library/scrape-discrepancies?${qs.toString()}`);
}

export interface ScrapeRescrapeJob {
  job_id: string | null;
  running: boolean;
  total: number;
  done: number;
  ok: number;
  failed: number;
  current: string | null;
  started_at: number | null;
  finished_at: number | null;
  error: string | null;
  results: {
    ok: boolean;
    path: string;
    error?: string;
    tmdb_id?: number;
    title?: string;
    year?: string | null;
    before?: ScrapeNfoSnapshot;
    after?: ScrapeNfoSnapshot;
  }[];
}

const scrapeEndpoint = "/api/library/scrape-discrepancies";

export function requestScrapeCandidates(data: ScrapeCandidateRequest): Promise<{ session: string }> {
  return request(`${scrapeEndpoint}/candidates`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function getScrapeCandidates(session: string): Promise<ScrapePreview> {
  return request(`${scrapeEndpoint}/candidates/${encodeURIComponent(session)}`);
}

export async function discardScrapeCandidates(session: string): Promise<void> {
  await fetchResponse(`${scrapeEndpoint}/candidates/${encodeURIComponent(session)}`, {
    method: "DELETE", keepalive: true,
  });
}

export function startManualScrape(
  path: string, session: string, candidate_id: string, jobId: string,
): Promise<ScrapeRescrapeJob> {
  return request(`${scrapeEndpoint}/manual`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Job-Id": jobId },
    body: JSON.stringify({ path, session, candidate_id }),
  });
}

export function startScrapeRescrape(paths: string[]): Promise<ScrapeRescrapeJob> {
  return request("/api/library/scrape-discrepancies/rescrape", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths }),
  });
}

export function getScrapeRescrapeJob(): Promise<ScrapeRescrapeJob> {
  return request("/api/library/scrape-discrepancies/rescrape");
}

export function startScrapeAddRating(paths: string[]): Promise<ScrapeRescrapeJob> {
  return request("/api/library/scrape-discrepancies/add-rating", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths }),
  });
}

export function getScrapeAddRatingJob(): Promise<ScrapeRescrapeJob> {
  return request("/api/library/scrape-discrepancies/add-rating");
}

export function deleteScrapeNfos(paths: string[]): Promise<{ deleted: string[]; errors: { path: string; error: string }[] }> {
  return request("/api/library/scrape-discrepancies/delete-nfo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths, confirm: true }),
  });
}

export function markScrapeNfosOk(paths: string[]): Promise<{ updated: string[]; errors: { path: string; error: string }[] }> {
  return request("/api/library/scrape-discrepancies/mark-ok", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths }),
  });
}

export interface ScrapeRecommendationJob {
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

export function startScrapeRecommendations(): Promise<ScrapeRecommendationJob> {
  return request("/api/library/scrape-discrepancies/recommend", { method: "POST" });
}

export function getScrapeRecommendationJob(): Promise<ScrapeRecommendationJob> {
  return request("/api/library/scrape-discrepancies/recommend");
}

export function getPoolReports(): Promise<PoolTasks> {
  return request("/api/maintenance/pools");
}

export function movePoolRecordings(
  kind: string,
  source: string,
  stems: string[],
  target: "archive" | "move" = "archive",
): Promise<PoolMoveResult> {
  return request("/api/maintenance/pools/move", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, source, stems, target }),
  });
}

export function rescanLibrary(roots?: string[]): Promise<{ roots: string[]; movies: number; seconds: number }> {
  return request("/api/library/rescan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ roots: roots ?? null }),
  });
}
