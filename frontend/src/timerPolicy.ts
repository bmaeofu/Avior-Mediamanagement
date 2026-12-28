import { tServer } from "./i18n";
import type { TimerRecord } from "./types";
import { matchesParsedQuery, parseQuery, type SearchTerm } from "./searchQuery";

export interface TimerMovieGroup {
  id: string;
  label: string;
  movieKey: string | null;
  openCount: number;
  cap: number | null;
  serviceDates: string[];
  identityKnown: boolean;
}

export function groupOpenTimersByMovie(timers: TimerRecord[], cap: number | null): TimerMovieGroup[] {
  const byMovie = new Map<string, TimerRecord[]>();
  const unresolved: TimerRecord[] = [];
  for (const timer of timers) {
    if (!timer.open) continue;
    // The cap counts one recording per episode: use the file name Avior-Go
    // writes (which includes the episode) and fall back to the movie key when
    // the airing has left the snapshot.
    const key = timer.file_name || timer.movie_key;
    if (!key) {
      unresolved.push(timer);
      continue;
    }
    const entries = byMovie.get(key) ?? [];
    entries.push(timer);
    byMovie.set(key, entries);
  }

  const groups: TimerMovieGroup[] = [...byMovie].map(([movieKey, entries]) => ({
    id: movieKey,
    label: movieKey,
    movieKey,
    openCount: entries.length,
    cap,
    serviceDates: [...new Set(entries.map((timer) => timer.start.slice(0, 10)).filter(Boolean))].sort(),
    identityKnown: true,
  }));
  for (const timer of unresolved) {
    groups.push({
      id: `unknown:${timer.guid || timer.timer_id}`,
      label: `Identity unresolved · ${timer.title}`,
      movieKey: null,
      openCount: 1,
      cap: null,
      serviceDates: [timer.start.slice(0, 10)],
      identityKnown: false,
    });
  }
  return groups.sort((left, right) => left.label.localeCompare(right.label));
}

export interface TimerFilters {
  channel: string | null;
  text: string;
  from: string;
  to: string;
  minMinutes: string;
  maxMinutes: string;
  reason: string;
  yearFrom: string;
  yearTo: string;
}

export const emptyTimerFilters: TimerFilters = {
  channel: null,
  text: "",
  from: "",
  to: "",
  minMinutes: "",
  maxMinutes: "",
  reason: "",
  yearFrom: "",
  yearTo: "",
};

export function hasTimerFilters(filters: TimerFilters): boolean {
  return (
    !!filters.channel ||
    !!filters.text.trim() ||
    !!filters.from ||
    !!filters.to ||
    !!filters.minMinutes ||
    !!filters.maxMinutes ||
    !!filters.yearFrom ||
    !!filters.yearTo ||
    !!filters.reason.trim()
  );
}

// Use the EPG slot when the journal knows it and the padded timer window
// otherwise, matching the duration shown in the overview.
export function timerDurationMinutes(timer: TimerRecord): number | null {
  return programmeMinutes(timer.epg_start, timer.epg_stop);
}

export function programmeMinutes(start: string, stop: string): number | null {
  const from = Date.parse(start);
  const to = Date.parse(stop);
  if (!Number.isFinite(from) || !Number.isFinite(to) || to < from) return null;
  return Math.round((to - from) / 60000);
}

function numberOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

export function matchesTimerFilters(
  timer: TimerRecord,
  filters: TimerFilters,
  parsedTextTerms?: SearchTerm[],
): boolean {
  // The channel field accepts typed text, so substring matching lets a partial
  // name narrow the list without selecting a dropdown item.
  const channel = filters.channel?.trim().toLowerCase();
  if (channel && !timer.channel_name.toLowerCase().includes(channel)) return false;

  const terms = parsedTextTerms ?? (filters.text.trim() ? parseQuery(filters.text.trim()) : null);
  if (terms && terms.length > 0) {
    // EPG titles carry runs of spaces; collapse them so a single space finds them.
    const haystack = `${timer.title} ${timer.subtitle}`.replace(/\s+/g, " ");
    if (!matchesParsedQuery(haystack, terms)) return false;
  }

  // DVBMS dates are naive local service time, which is what the overview shows.
  const day = (timer.epg_start || "").slice(0, 10);
  if (filters.from && day < filters.from) return false;
  if (filters.to && day > filters.to) return false;

  const minimum = numberOrNull(filters.minMinutes);
  const maximum = numberOrNull(filters.maxMinutes);
  if (minimum !== null || maximum !== null) {
    const minutes = timerDurationMinutes(timer);
    if (minutes === null) return false;
    if (minimum !== null && minutes < minimum) return false;
    if (maximum !== null && minutes > maximum) return false;
  }

  // The release year, from the EPG Info line or the journal. A timer without one
  // cannot answer a year question, so it drops out of the range.
  const yearMinimum = numberOrNull(filters.yearFrom);
  const yearMaximum = numberOrNull(filters.yearTo);
  if (yearMinimum !== null || yearMaximum !== null) {
    const year = timer.year ?? null;
    if (year === null) return false;
    if (yearMinimum !== null && year < yearMinimum) return false;
    if (yearMaximum !== null && year > yearMaximum) return false;
  }

  const reason = filters.reason.trim().toLowerCase();
  return !reason || (timer.reason || "").toLowerCase().includes(reason)
    || tServer(timer.reason).toLowerCase().includes(reason);
}
