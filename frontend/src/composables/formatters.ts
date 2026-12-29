import { locale, t } from "../i18n";
import { matchesParsedQuery, parseQuery, type SearchTerm } from "../searchQuery";
import { formatServiceTime } from "../time";
import { programmeMinutes } from "../timerPolicy";
import type { DecisionResult, PoolTask, RunSummary } from "../types";

/**
 * Shared debounce pause for server-backed search and suggestion inputs.
 */
export const TYPING_PAUSE_MS = 500;

/**
 * Shorter debounce pause for local in-memory filter inputs (decisions, timers).
 */
export const LOCAL_FILTER_DEBOUNCE_MS = 180;

/**
 * Maximum number of combobox/autocomplete suggestions offered at once, preventing
 * Vuetify virtual/list freezes on 5,000+ item pools.
 */
export const MAX_SUGGESTIONS = 50;

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function actionColor(action: string): string {
  if (action === "include" || action === "add" || action === "keep" || action === "committed") {
    return "success";
  }
  if (action === "exclude" || action === "skip" || action === "delete") return "secondary";
  if (action === "failed" || action === "unresolved") return "error";
  return "warning";
}

export function logLevelColor(level: string): string {
  if (level === "error") return "error";
  if (level === "warning") return "warning";
  return "info";
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(2)} TB`;
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${Math.round(bytes / 1e6)} MB`;
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`;
  return `${bytes} B`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = Math.round(seconds % 60);
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

export function formatLength(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined || !Number.isFinite(minutes)) return "—";
  return `${minutes} min`;
}

/** One decimal up to a minute, then minutes and seconds. */
export function formatSeconds(value?: number): string {
  if (!value || value < 0) return "";
  if (value < 60) {
    const formatted = locale.value === "de" ? value.toFixed(1).replace(".", ",") : value.toFixed(1);
    return `${formatted} s`;
  }
  const minutes = Math.floor(value / 60);
  const seconds = Math.round(value - minutes * 60);
  return `${minutes} min ${seconds} s`;
}

export function formatDate(value: string | null | undefined, timezone = "Europe/Berlin"): string {
  return value ? formatServiceTime(value, timezone) : t("Not run yet");
}

export function runSeconds(run: { started_at: string; finished_at: string | null }): number | null {
  if (!run.finished_at) return null;
  const seconds = (Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000;
  return Number.isFinite(seconds) ? seconds : null;
}

export function runDuration(run: RunSummary): string {
  const seconds = runSeconds(run);
  if (seconds === null || seconds < 0) return "—";
  return seconds >= 60 ? `${Math.round(seconds / 60)} min` : `${Math.round(seconds)} s`;
}

/** The counter at the end of the series head: "Serie (1153) - Titel" -> 1153. */
export function episodeNumberInName(name: string): number | null {
  const head = name.split(" - ")[0] ?? "";
  const match = head.match(/\(\s*(\d{1,6})\s*\)\s*$/);
  return match ? Number(match[1]) : null;
}

export function resolutionScore(value?: string | null): number {
  const match = (value ?? "").match(/(\d{3,4})x(\d{3,4})/);
  return match ? Number(match[1]) * Number(match[2]) : 0;
}


/** Sidecar filing buckets that have an equivalent canonical content genre. */
const BUCKET_TO_CANONICAL_GENRE: Record<string, string> = {
  krimi: "Krimi",
  doku: "Dokumentarfilm",
  musik: "Musik",
  unterhaltung: "Unterhaltung",
};

/** Canonical genre a pending recording's sidecar bucket can prove. */
export function canonicalGenreFromBucket(
  bucket: string | null | undefined,
): string | null {
  if (!bucket) return null;
  return BUCKET_TO_CANONICAL_GENRE[bucket.trim().toLocaleLowerCase("de-DE")] ?? null;
}

export const AUDIO_FILTER_OPTIONS = ["5.1", "2.0", "1.0"] as const;

export const OWN_RATING_FILTER_OPTIONS: string[] = ["1", "2", "3", "4", "5"];

export const RATING_FILTER_OPTIONS: string[] = Array.from({ length: 101 }, (_, index) =>
  (index / 10).toFixed(1),
);

/** "all" or pipe-separated programme kinds shared by timer and planning presets. */
export type ProgrammeTypeFilter = string;

// Test whole keys without splitting the selection for every row.
const SERIES_TYPE = /(?:^|\|)series(?:\||$)/;
const FILMS_TYPE = /(?:^|\|)films(?:\||$)/;
const SPIELFILM_TYPE = /(?:^|\|)spielfilm(?:\||$)/;

export function matchesTypeFilter(
  isSeries: boolean,
  filter: ProgrammeTypeFilter,
  isSpielfilm = false,
): boolean {
  return filter === "all" ||
    (isSeries ? SERIES_TYPE : FILMS_TYPE).test(filter) ||
    (isSpielfilm && SPIELFILM_TYPE.test(filter));
}

export function decisionKey(item: DecisionResult): string {
  return `${item.event.channel_id}|${item.event.event_id ?? ""}|${item.event.pdc ?? ""}`;
}

export function decisionRuntime(item: DecisionResult): string {
  const minutes = programmeMinutes(item.event.start, item.event.stop);
  return minutes === null ? "—" : `${minutes} min`;
}

export function detectedTarget(names: string[]): string {
  const android = typeof navigator !== "undefined" && /android/i.test(navigator.userAgent);
  if (android && names.includes("android")) return "android";
  if (names.includes("desktop")) return "desktop";
  return names[0] ?? "";
}

export function playUrlForTarget(
  row: { play?: { name: string; url: string }[] },
  target: string,
): string | null {
  const links = row.play ?? [];
  const chosen = links.find((link) => link.name === target) ?? links[0];
  return chosen?.url ?? null;
}

export function libraryPlayUrlForTarget(
  row: { library_play?: { name: string; url: string }[] },
  target: string,
): string | null {
  const links = row.library_play ?? [];
  const chosen = links.find((link) => link.name === target) ?? links[0];
  return chosen?.url ?? null;
}

export function sidecarLabel(kind: string): string {
  const labels: Record<string, string> = {
    txt: "Info",
    log: "Log",
    nfo: "NFO",
    plot: "Scraper",
    description: "Description",
  };
  return t(labels[kind] ?? kind);
}

export function moveTargetName(task: PoolTask): string {
  const target = (task.move_target ?? "").replace(/[\\/]+$/, "");
  return target.split(/[\\/]/).pop() || target;
}

export function dateLocaleTag(): string {
  return locale.value === "de" ? "de-DE" : "en-GB";
}

/**
 * Matches `text` against pre-parsed SearchTerm[] produced by `parseQuery(query)`.
 * Delegates to `matchesParsedQuery` in `searchQuery.ts` so wildcard compilation
 * and matching logic stay in a single place.
 */
export const matchesParsedTerms = matchesParsedQuery;

export { matchesParsedQuery, parseQuery, type SearchTerm };

/**
 * Filters a sorted candidate list by a typed needle and caps the result to at
 * most `limit` items so combobox dropdowns never mount thousands of DOM nodes.
 */
export function filterAndCapSuggestions(
  candidates: readonly string[],
  needle: string,
  limit = MAX_SUGGESTIONS,
): string[] {
  const q = needle.trim().toLowerCase();
  if (!q) return candidates.slice(0, limit);
  const out: string[] = [];
  for (const item of candidates) {
    if (item.toLowerCase().includes(q)) {
      out.push(item);
      if (out.length >= limit) break;
    }
  }
  return out;
}

/** `from–to`, `≥ from` or `≤ to` with the unit; empty when neither bound is set. */
export function rangeSummary(
  from: string | number | null,
  to: string | number | null,
  unit = "",
): string {
  const display = (value: string | number | null): string => {
    const text = String(value ?? "");
    const date = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
    return date ? `${date[3]}.${date[2]}.${date[1]}` : text;
  };
  const lower = display(from);
  const upper = display(to);
  const suffix = unit ? ` ${unit}` : "";
  if (lower && upper) return `${lower}–${upper}${suffix}`;
  if (lower) return `≥ ${lower}${suffix}`;
  return upper ? `≤ ${upper}${suffix}` : "";
}

/** A range-chip bound as the text the browser-side filters store. */
export function filterText(value: string | number | null): string {
  return value === null ? "" : String(value);
}
