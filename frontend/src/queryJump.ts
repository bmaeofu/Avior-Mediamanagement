/**
 * Turn an executed `query` tool call into a working list the operator can act on.
 *
 * A chat answer names a filter and a count; the row actions (Play, marks, file
 * moves) live in tables. The Overview carries the library, the recording drive
 * and the timers with its global filters; the Planning tab carries the EPG
 * decisions. This module maps the query's conditions onto those filters, and
 * reports every condition they cannot express. The caller must not offer the
 * jump when something is left over: a list that silently shows more rows than
 * the question asked is worse than no list.
 *
 * Order (a query's sort) never changes which rows match. A sort the target
 * cannot express is dropped; the table headers sort anyway.
 */

import type { ProgrammeTypeFilter } from "./composables/formatters";
import type { MediathekSortField } from "./types";
import type {
  LibrarySortField,
  SeriesCatalogSortField,
} from "./composables/useLibraryState";
import type { GlobalSortField } from "./composables/useOverviewState";

export interface OverviewPreset {
  contentGenre?: string | null;
  programType?: string | null;
  markStatus?: string | null;
  resolution?: string | null;
  audio?: string | null;
  query: string;
  from: string;
  to: string;
  genre: string | null;
  minMinutes: string;
  maxMinutes: string;
  yearFrom: string;
  yearTo: string;
  minRating: string;
  maxRating: string;
  minOwnRating: string;
  maxOwnRating: string;
  minTmdbRating: string;
  maxTmdbRating: string;
  sortField: GlobalSortField | null;
  sortDescending: boolean;
}

export interface PlanningPreset {
  minMinutes?: string;
  maxMinutes?: string;
  title: string;
  from: string;
  to: string;
  channel: string | null;
  ruleAction: "all" | string;
  timerPlan: "all" | string;
  type: ProgrammeTypeFilter;
}

export interface TimersPreset {
  title: string;
  from: string;
  to: string;
  channel: string | null;
  type: ProgrammeTypeFilter;
  minMinutes?: string;
  maxMinutes?: string;
  yearFrom?: string;
  yearTo?: string;
  reason?: string;
}

export interface MediathekPreset {
  query: string;
  channel: string | null;
  topic: string | null;
  genre: string | null;
  type: string | null;
  from: string;
  to: string;
  minMinutes: string;
  maxMinutes: string;
  minRating: string;
  maxRating: string;
  future: boolean;
  sortField: MediathekSortField;
  sortDescending: boolean;
}

export interface SeriesPreset {
  genre?: string | null;
  contentGenre?: string | null;
  yearFrom?: string;
  yearTo?: string;
  markStatus?: string | null;
  from?: string;
  to?: string;
  minRating?: string;
  maxRating?: string;
  minOwnRating?: string;
  maxOwnRating?: string;
  query: string;
  minEpisodes: string;
  maxEpisodes: string;
  minVotes?: string;
  maxVotes?: string;
  minSeasons: string;
  maxSeasons: string;
  sortField: SeriesCatalogSortField | null;
  sortDescending: boolean;
}

export interface LibraryPreset {
  query: string;
  from: string;
  to: string;
  genre: string | null;
  contentGenre: string | null;
  programType: string | null;
  resolution: string | null;
  audio: string | null;
  logStatus: string | null;
  markStatus: string | null;
  minMinutes: string;
  maxMinutes: string;
  yearFrom: string;
  yearTo: string;
  minRating: string;
  maxRating: string;
  minOwnRating: string;
  maxOwnRating: string;
  minTmdbRating: string;
  maxTmdbRating: string;
  sortField: LibrarySortField | null;
  sortDescending: boolean;
}

export type QueryJump =
  | { target: "overview"; preset: OverviewPreset; unsupported: string[] }
  | { target: "library"; preset: LibraryPreset; unsupported: string[] }
  | { target: "planning"; preset: PlanningPreset; unsupported: string[] }
  | { target: "timers"; preset: TimersPreset; unsupported: string[] }
  | { target: "mediathek"; preset: MediathekPreset; unsupported: string[] }
  | { target: "series"; preset: SeriesPreset; unsupported: string[] };

export interface QueryCallLike {
  name: string;
  arguments: Record<string, unknown>;
}

export interface QueryJumpOptions {
  /** Channel names the Planning tab offers; a free-form channel does not map. */
  channels?: readonly string[];
  /** Clock used for relative day filters in jump builders (tests pass a fixed date). */
  now?: Date;
}

/** The genre words both the Overview and the query use. */
const GENRES: Record<string, true> = {
  krimi: true,
  spielfilm: true,
  doku: true,
  serie: true,
  musik: true,
  unterhaltung: true,
};

const OVERVIEW_SORTS: Record<string, GlobalSortField> = {
  title: "name",
  genre: "genre",
  year: "year",
  duration_minutes: "length",
  rating: "rating",
  audio_channels: "audio",
  recorded_at: "recorded",
  recorded_year: "recorded",
  modified: "recorded",
  imdb_rating: "imdb",
  errors: "errors",
};

function parseList(value: unknown): unknown[] | null {
  if (value === undefined || value === null) return [];
  if (Array.isArray(value)) return value;
  if (typeof value === "string") {
    const text = value.trim();
    if (!text) return [];
    try {
      const parsed: unknown = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed;
      if (parsed && typeof parsed === "object") return [parsed];
      return null;
    } catch {
      return null;
    }
  }
  if (typeof value === "object") return [value];
  return null;
}

function day(value: unknown): string | null {
  const text = String(value ?? "").trim();
  return /^\d{4}-\d{2}-\d{2}/.test(text) ? text.slice(0, 10) : null;
}

function shiftDay(value: string, days: number): string {
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function smallInt(value: unknown, minimum: number): number | null {
  const number = Number(value);
  return Number.isInteger(number) && number >= minimum ? number : null;
}

function bounded(
  op: string,
  value: unknown,
  setMin: (value: number) => void,
  setMax: (value: number) => void,
): boolean {
  const number = smallInt(value, 0);
  if (number === null) return false;
  if (op === "=") {
    setMin(number);
    setMax(number);
  } else if (op === ">=") {
    setMin(number);
  } else if (op === "<=") {
    setMax(number);
  } else if (op === ">") {
    setMin(number + 1);
  } else if (op === "<") {
    setMax(number - 1);
  } else {
    return false;
  }
  return true;
}

function sortEntry(value: unknown): { field: string; descending: boolean } | null {
  if (value && typeof value === "object") {
    const entry = value as Record<string, unknown>;
    const field = String(entry.field ?? "").trim();
    return field ? { field, descending: Boolean(entry.desc) } : null;
  }
  const text = String(value ?? "").trim();
  if (!text) return null;
  if (text.startsWith("-")) return { field: text.slice(1).trim(), descending: true };
  const parts = text.split(/\s+/);
  if (parts.length === 2 && /^(asc|desc)$/i.test(parts[1])) {
    return { field: parts[0], descending: parts[1].toLowerCase() === "desc" };
  }
  return { field: parts[0], descending: false };
}

function firstSort(args: Record<string, unknown>): { field: string; descending: boolean } | null {
  const value = args.sort;
  if (Array.isArray(value)) return value.length ? sortEntry(value[0]) : null;
  if (typeof value === "string") {
    const text = value.trim();
    if (!text) return null;
    // A comma list ("-year, title") is not JSON; only a bracketed text is.
    if (text.startsWith("[")) {
      const parsed = parseList(text);
      return parsed && parsed.length ? sortEntry(parsed[0]) : null;
    }
    return sortEntry(text.split(",")[0]);
  }
  if (value && typeof value === "object") return sortEntry(value);
  return null;
}

function overviewJump(
  args: Record<string, unknown>,
  source: string,
  conditions: unknown[],
): QueryJump {
  const preset: OverviewPreset = {
    query: "",
    from: "",
    to: "",
    genre: null,
    minMinutes: "",
    maxMinutes: "",
    yearFrom: "",
    yearTo: "",
    minRating: "",
    maxRating: "",
    minOwnRating: "",
    maxOwnRating: "",
    minTmdbRating: "",
    maxTmdbRating: "",
    sortField: null,
    sortDescending: false,
  };
  const unsupported: string[] = [];
  let minYear: number | null = null;
  let maxYear: number | null = null;
  let minMinutes: number | null = null;
  let maxMinutes: number | null = null;
  let minRating: number | null = null;
  let maxRating: number | null = null;
  let minOwnRating: number | null = null;
  let maxOwnRating: number | null = null;
  let minTmdbRating: number | null = null;
  let maxTmdbRating: number | null = null;

  for (const raw of conditions) {
    if (!raw || typeof raw !== "object") {
      unsupported.push("filter");
      continue;
    }
    const condition = raw as Record<string, unknown>;
    const field = String(condition.field ?? "").trim();
    const op = String(condition.op ?? "=").trim();
    const value = condition.value;
    if (field === "title") {
      // The Overview's search also matches paths and subtitles; a title filter
      // is not that, so it stays out rather than showing a superset.
      unsupported.push("title");
      continue;
    }
    if (source === "timer") {
      if (field === "start" && (op === ">=" || op === "<=" || op === ">" || op === "<")) {
        const date = day(value);
        if (date === null) {
          unsupported.push("start");
        } else if (op === ">=") {
          preset.from = date;
        } else if (op === "<=") {
          preset.to = date;
        } else if (op === ">") {
          preset.from = shiftDay(date, 1);
        } else {
          preset.to = shiftDay(date, -1);
        }
      } else {
        unsupported.push(field || "filter");
      }
      continue;
    }
    switch (field) {
      case "content_genres": {
        // Query conditions are conjunctive, unlike alternatives in one select.
        const genre = String(value ?? "").trim();
        if (op === "contains" && genre && !genre.includes("|") && !preset.contentGenre) {
          preset.contentGenre = genre;
        } else {
          unsupported.push(field);
        }
        break;
      }
      case "genre": {
        const word = String(value ?? "").trim().toLowerCase();
        if ((op === "contains" || op === "=") && GENRES[word] && !preset.genre) {
          preset.genre = word;
        } else {
          unsupported.push("genre");
        }
        break;
      }
      case "year": {
        const number = smallInt(value, 1888);
        if (!bounded(op, number, (v) => (minYear = v), (v) => (maxYear = v))) {
          unsupported.push(`year ${op}`);
        }
        break;
      }
      case "recorded_at": {
        const date = day(value);
        if (date === null) {
          unsupported.push("recorded_at");
        } else if (op === "=" || op === ">=") {
          preset.from = op === "=" ? date : date;
          if (op === "=") preset.to = date;
        } else if (op === "<=") {
          preset.to = date;
        } else if (op === ">") {
          preset.from = shiftDay(date, 1);
        } else if (op === "<") {
          preset.to = shiftDay(date, -1);
        } else {
          unsupported.push(`recorded_at ${op}`);
        }
        break;
      }
      case "recorded_year": {
        const number = smallInt(value, 1888);
        if (number === null) {
          unsupported.push("recorded_year");
        } else if (op === "=") {
          preset.from = `${number}-01-01`;
          preset.to = `${number}-12-31`;
        } else if (op === ">=") {
          preset.from = `${number}-01-01`;
        } else if (op === "<=") {
          preset.to = `${number}-12-31`;
        } else if (op === ">") {
          preset.from = `${number + 1}-01-01`;
        } else if (op === "<") {
          preset.to = `${number - 1}-12-31`;
        } else {
          unsupported.push(`recorded_year ${op}`);
        }
        break;
      }
      case "duration_minutes":
        if (!bounded(op, value, (v) => (minMinutes = v), (v) => (maxMinutes = v))) {
          unsupported.push(`duration_minutes ${op}`);
        }
        break;
      case "rating": {
        // The account's own 1-5 stars; the Overview input accepts exactly that.
        let low: number | null = minOwnRating;
        let high: number | null = maxOwnRating;
        if (
          !bounded(op, value, (v) => (low = v), (v) => (high = v)) ||
          (low !== null && (low < 1 || low > 5)) ||
          (high !== null && (high < 1 || high > 5))
        ) {
          unsupported.push(`rating ${op}`);
        } else {
          minOwnRating = low;
          maxOwnRating = high;
        }
        break;
      }
      case "imdb_rating": {
        let low: number | null = minRating;
        let high: number | null = maxRating;
        const number = Number(value);
        if (
          !bounded(op, value, (v) => (low = v), (v) => (high = v)) ||
          !Number.isFinite(number) ||
          number < 0 ||
          number > 10
        ) {
          unsupported.push(`imdb_rating ${op}`);
        } else {
          minRating = low;
          maxRating = high;
        }
        break;
      }
      case "tmdb_rating": {
        let low: number | null = minTmdbRating;
        let high: number | null = maxTmdbRating;
        const number = Number(value);
        if (
          !bounded(op, value, (v) => (low = v), (v) => (high = v)) ||
          !Number.isFinite(number) ||
          number < 0 ||
          number > 10
        ) {
          unsupported.push(`tmdb_rating ${op}`);
        } else {
          minTmdbRating = low;
          maxTmdbRating = high;
        }
        break;
      }
      default:
        unsupported.push(field || "filter");
    }
  }

  if (minYear !== null) preset.yearFrom = String(minYear);
  if (maxYear !== null) preset.yearTo = String(maxYear);
  if (minMinutes !== null) preset.minMinutes = String(minMinutes);
  if (maxMinutes !== null) preset.maxMinutes = String(maxMinutes);
  if (minRating !== null) preset.minRating = String(minRating);
  if (maxRating !== null) preset.maxRating = String(maxRating);
  if (minOwnRating !== null) preset.minOwnRating = String(minOwnRating);
  if (maxOwnRating !== null) preset.maxOwnRating = String(maxOwnRating);
  if (minTmdbRating !== null) preset.minTmdbRating = String(minTmdbRating);
  if (maxTmdbRating !== null) preset.maxTmdbRating = String(maxTmdbRating);
  if (preset.yearFrom && preset.yearTo && Number(preset.yearFrom) > Number(preset.yearTo)) {
    unsupported.push("year (empty range)");
  }
  if (preset.from && preset.to && preset.from > preset.to) {
    unsupported.push("date (empty range)");
  }

  const sort = firstSort(args);
  if (sort) {
    const mapped = OVERVIEW_SORTS[sort.field];
    if (mapped) {
      preset.sortField = mapped;
      preset.sortDescending = sort.descending;
    }
  }
  return { target: "overview", preset, unsupported };
}

function seriesJump(
  args: Record<string, unknown>,
  conditions: unknown[],
  counts: Record<string, "episodes" | "seasons">,
): QueryJump {
  const preset: SeriesPreset = {
    query: "",
    minEpisodes: "",
    maxEpisodes: "",
    minSeasons: "",
    maxSeasons: "",
    sortField: null,
    sortDescending: false,
  };
  const unsupported: string[] = [];
  let minEpisodes: number | null = null;
  let maxEpisodes: number | null = null;
  let minSeasons: number | null = null;
  let maxSeasons: number | null = null;

  for (const raw of conditions) {
    if (!raw || typeof raw !== "object") {
      unsupported.push("filter");
      continue;
    }
    const condition = raw as Record<string, unknown>;
    const field = String(condition.field ?? "").trim();
    const op = String(condition.op ?? "=").trim();
    const value = condition.value;
    switch (field) {
      case "name":
        if (op === "contains" || op === "=") {
          preset.query = String(value ?? "").trim();
        } else {
          unsupported.push(`name ${op}`);
        }
        break;
      case "imdb_rating":
      case "rating": {
        const imdb = field === "imdb_rating";
        const score = Number(value);
        if (!Number.isFinite(score) || score < (imdb ? 0 : 1) || score > (imdb ? 10 : 5)
          || (op === ">" && score === 10) || (op === "<" && score === 0)
          || !(["=", ">=", "<="].includes(op) || (imdb && (op === ">" || op === "<")))) {
          unsupported.push(`${field} ${op}`);
          break;
        }
        // IMDb publishes tenths; the catalogue accepts inclusive bounds.
        if (op === ">" || op === ">=" || op === "=") {
          const key = imdb ? "minRating" : "minOwnRating";
          const low = op === ">" ? (Math.floor(score * 10) + 1) / 10 : score;
          preset[key] = String(Math.max(Number(preset[key] || 0), low));
        }
        if (op === "<" || op === "<=" || op === "=") {
          const key = imdb ? "maxRating" : "maxOwnRating";
          const high = op === "<" ? (Math.ceil(score * 10) - 1) / 10 : score;
          preset[key] = String(Math.min(Number(preset[key] || 10), high));
        }
        break;
      }
      case "imdb_votes":
        if ((op === "<" && Number(value) === 0) || !bounded(op, value,
          (v) => (preset.minVotes = String(Math.max(Number(preset.minVotes ?? 0), v))),
          (v) => (preset.maxVotes = String(Math.min(Number(preset.maxVotes ?? Infinity), v))),
        )) unsupported.push(`imdb_votes ${op}`);
        break;
      case "episodes":
        if (!bounded(op, value, (v) => (minEpisodes = v), (v) => (maxEpisodes = v))) {
          unsupported.push(`episodes ${op}`);
        }
        break;
      case "seasons":
        if (!bounded(op, value, (v) => (minSeasons = v), (v) => (maxSeasons = v))) {
          unsupported.push(`seasons ${op}`);
        }
        break;
      default: {
        // A grouped query filters by the aggregate alias (sum_episodes).
        const counted = counts[field];
        if (counted === "episodes") {
          if (!bounded(op, value, (v) => (minEpisodes = v), (v) => (maxEpisodes = v))) {
            unsupported.push(`${field} ${op}`);
          }
          break;
        }
        if (counted === "seasons") {
          if (!bounded(op, value, (v) => (minSeasons = v), (v) => (maxSeasons = v))) {
            unsupported.push(`${field} ${op}`);
          }
          break;
        }
        // genre, first_year/last_year and the recorded range are per-episode
        // filters in the catalogue (a record matches), while the query row is
        // the whole series - mapping them would show a different set.
        unsupported.push(field || "filter");
      }
    }
  }

  const sort = firstSort(args);
  if (sort) {
    const field: string = counts[sort.field] ?? sort.field;
    if (field === "name" || field === "episodes" || field === "seasons" || field === "imdb_rating" || field === "imdb_votes" || field === "rating") {
      preset.sortField = field === "imdb_rating" ? "rating" : field === "rating" ? "user_rating" : field;
      preset.sortDescending = sort.descending;
    }
  }

  if (minEpisodes !== null) preset.minEpisodes = String(minEpisodes);
  if (maxEpisodes !== null) preset.maxEpisodes = String(maxEpisodes);
  if (minSeasons !== null) preset.minSeasons = String(minSeasons);
  if (maxSeasons !== null) preset.maxSeasons = String(maxSeasons);
  if (
    preset.minEpisodes &&
    preset.maxEpisodes &&
    Number(preset.minEpisodes) > Number(preset.maxEpisodes)
  ) {
    unsupported.push("episodes (empty range)");
  }
  if (
    preset.minSeasons &&
    preset.maxSeasons &&
    Number(preset.minSeasons) > Number(preset.maxSeasons)
  ) {
    unsupported.push("seasons (empty range)");
  }

  return { target: "series", preset, unsupported };
}

function planningJump(
  args: Record<string, unknown>,
  conditions: unknown[],
  options: QueryJumpOptions,
): QueryJump {
  const preset: PlanningPreset = {
    title: "",
    from: "",
    to: "",
    channel: null,
    ruleAction: "all",
    timerPlan: "all",
    type: "all",
  };
  const unsupported: string[] = [];
  const channels = options.channels ?? [];

  for (const raw of conditions) {
    if (!raw || typeof raw !== "object") {
      unsupported.push("filter");
      continue;
    }
    const condition = raw as Record<string, unknown>;
    const field = String(condition.field ?? "").trim();
    const op = String(condition.op ?? "=").trim();
    const value = condition.value;
    switch (field) {
      case "title":
        unsupported.push("title");
        break;
      case "start": {
        const date = day(value);
        if (op === "=") {
          // The decision list filters whole days; an exact timestamp would
          // show more airings that day.
          unsupported.push("start =");
        } else if (date === null) {
          unsupported.push("start");
        } else if (op === ">=") {
          preset.from = date;
        } else if (op === "<=") {
          preset.to = date;
        } else if (op === ">") {
          preset.from = shiftDay(date, 1);
        } else if (op === "<") {
          preset.to = shiftDay(date, -1);
        } else {
          unsupported.push(`start ${op}`);
        }
        break;
      }
      case "channel": {
        const name = String(value ?? "").trim();
        if (op === "=" && channels.includes(name)) {
          preset.channel = name;
        } else {
          unsupported.push("channel");
        }
        break;
      }
      case "action":
        if (op === "=" && ["include", "exclude", "unresolved"].includes(String(value))) {
          preset.ruleAction = String(value);
        } else {
          unsupported.push("action");
        }
        break;
      case "timer_action":
        if (
          op === "=" &&
          ["add", "keep", "skip", "not-applicable"].includes(String(value))
        ) {
          preset.timerPlan = String(value);
        } else {
          unsupported.push("timer_action");
        }
        break;
      case "is_series":
        if (op === "=") {
          preset.type = String(value).toLowerCase() === "true" ? "series" : "films";
        } else {
          unsupported.push("is_series");
        }
        break;
      default:
        unsupported.push(field || "filter");
    }
  }

  // The planning table sorts by its own headers; a query order is dropped, it
  // never changes which airings match.
  return { target: "planning", preset, unsupported };
}

function textArg(args: Record<string, unknown>, key: string): string {
  return String(args[key] ?? "").trim();
}

function numericArg(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  if (value === undefined || value === null || value === "") return "";
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return String(value).trim();
}

const LIBRARY_SORTS: Record<string, { field: LibrarySortField; descending: boolean }> = {
  name: { field: "title", descending: false },
  "name-desc": { field: "title", descending: true },
  episode: { field: "episode", descending: false },
  "episode-desc": { field: "episode", descending: true },
  year: { field: "year", descending: false },
  "year-desc": { field: "year", descending: true },
  genre: { field: "genre", descending: false },
  "genre-desc": { field: "genre", descending: true },
  content_genre: { field: "content_genre", descending: false },
  "content_genre-desc": { field: "content_genre", descending: true },
  program_type: { field: "program_type", descending: false },
  "program_type-desc": { field: "program_type", descending: true },
  log: { field: "log", descending: false },
  "log-desc": { field: "log", descending: true },
  length: { field: "length", descending: false },
  "length-desc": { field: "length", descending: true },
  duration: { field: "length", descending: true },
  "duration-asc": { field: "length", descending: false },
  resolution: { field: "resolution", descending: false },
  "resolution-desc": { field: "resolution", descending: true },
  audio: { field: "audio", descending: false },
  "audio-desc": { field: "audio", descending: true },
  errors: { field: "errors", descending: false },
  "errors-desc": { field: "errors", descending: true },
  imdb: { field: "imdb", descending: false },
  "imdb-desc": { field: "imdb", descending: true },
  recorded: { field: "recorded", descending: false },
  "recorded-desc": { field: "recorded", descending: true },
};

function localDay(now: Date, offset = 0): string {
  const value = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset);
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function librarySearchJump(
  args: Record<string, unknown>,
  options: QueryJumpOptions,
): QueryJump {
  const now = options.now ?? new Date();
  const days = smallInt(args.days, 0);
  const fromDate = textArg(args, "from_date");
  const preset: LibraryPreset = {
    query: textArg(args, "exact_title") || textArg(args, "q"),
    from: fromDate || (days !== null && days > 0 ? localDay(now, -days) : ""),
    to: textArg(args, "to_date"),
    genre: textArg(args, "kind") || null,
    contentGenre: textArg(args, "content_genre") || null,
    programType: textArg(args, "program_type") || null,
    resolution: textArg(args, "resolution") || null,
    audio: textArg(args, "audio") || null,
    logStatus: textArg(args, "log_status") || null,
    markStatus: textArg(args, "mark_status") || null,
    minMinutes: numericArg(args, "min_minutes"),
    maxMinutes: numericArg(args, "max_minutes"),
    yearFrom: numericArg(args, "year_from"),
    yearTo: numericArg(args, "year_to"),
    minRating: numericArg(args, "min_rating"),
    maxRating: numericArg(args, "max_rating"),
    minOwnRating: numericArg(args, "min_mark_rating"),
    maxOwnRating: numericArg(args, "max_mark_rating"),
    minTmdbRating: numericArg(args, "min_tmdb_rating"),
    maxTmdbRating: numericArg(args, "max_tmdb_rating"),
    sortField: null,
    sortDescending: false,
  };
  const sort = LIBRARY_SORTS[textArg(args, "sort")];
  if (sort) {
    preset.sortField = sort.field;
    preset.sortDescending = sort.descending;
  }
  return { target: "library", preset, unsupported: [] };
}

const MEDIATHEK_SORTS: Record<string, { field: MediathekSortField; descending: boolean }> = {
  recorded: { field: "recorded", descending: false },
  "recorded-desc": { field: "recorded", descending: true },
  title: { field: "title", descending: false },
  "title-desc": { field: "title", descending: true },
  channel: { field: "channel", descending: false },
  topic: { field: "topic", descending: false },
  length: { field: "length", descending: false },
  "length-desc": { field: "length", descending: true },
  imdb: { field: "imdb", descending: false },
  "imdb-desc": { field: "imdb", descending: true },
  genres: { field: "genres", descending: false },
  "genres-desc": { field: "genres", descending: true },
  types: { field: "types", descending: false },
  "types-desc": { field: "types", descending: true },
};

function mediathekSearchJump(args: Record<string, unknown>): QueryJump {
  const sort = MEDIATHEK_SORTS[textArg(args, "sort")];
  const futureValue = args.future;
  const future =
    typeof futureValue === "string"
      ? futureValue.trim().toLowerCase() === "true" ||
        futureValue.trim().toLowerCase() === "1"
      : futureValue === true;
  const preset: MediathekPreset = {
    query: textArg(args, "q"),
    channel: textArg(args, "channel") || null,
    topic: textArg(args, "topic") || null,
    genre: textArg(args, "genre") || null,
    type: textArg(args, "type") || null,
    from: textArg(args, "from_date"),
    to: textArg(args, "to_date"),
    minMinutes: numericArg(args, "min_minutes"),
    maxMinutes: numericArg(args, "max_minutes"),
    minRating: numericArg(args, "min_rating"),
    maxRating: numericArg(args, "max_rating"),
    future,
    sortField: sort?.field ?? "recorded",
    sortDescending: sort?.descending ?? true,
  };
  return { target: "mediathek", preset, unsupported: [] };
}

function plannedRecordingsJump(
  args: Record<string, unknown>,
  options: QueryJumpOptions,
): QueryJump {
  const now = options.now ?? new Date();
  const from = textArg(args, "from") || localDay(now);
  const to = textArg(args, "to") || shiftDay(from, 6);
  const preset: TimersPreset = {
    title: textArg(args, "q"),
    from,
    to,
    channel: null,
    type: "all",
  };
  const unsupported: string[] = [];
  const rawChannel = textArg(args, "channel");
  if (rawChannel) {
    const channels = options.channels ?? [];
    const exact = channels.find(
      (name) => name.toLowerCase() === rawChannel.toLowerCase(),
    );
    const partial = channels.filter((name) =>
      name.toLowerCase().includes(rawChannel.toLowerCase()),
    );
    if (exact) preset.channel = exact;
    else if (partial.length === 1) preset.channel = partial[0];
    else if (channels.length === 0) preset.channel = rawChannel;
    else unsupported.push("channel");
  }
  const kind = textArg(args, "kind").toLowerCase();
  if (kind === "spielfilm") preset.type = "spielfilm";
  else if (kind) unsupported.push("kind");
  return { target: "timers", preset, unsupported };
}

function lookupJump(args: Record<string, unknown>): QueryJump | null {
  const query = textArg(args, "q");
  if (!query) return null;
  const from = textArg(args, "from");
  const to = textArg(args, "to");
  const onlyMissing = args.only_missing === true || String(args.only_missing ?? "").toLowerCase() === "true";
  const unsupported: string[] = [];
  if (onlyMissing) unsupported.push("only_missing");
  const scope = textArg(args, "scope") || "all";
  if (scope === "epg") {
    return {
      target: "planning",
      preset: {
        title: query,
        from,
        to,
        channel: null,
        ruleAction: "all",
        timerPlan: "all",
        type: "all",
      },
      unsupported,
    };
  }
  const preset: OverviewPreset = {
    query,
    from,
    to,
    genre: null,
    minMinutes: "",
    maxMinutes: "",
    yearFrom: "",
    yearTo: "",
    minRating: "",
    maxRating: "",
    minOwnRating: "",
    maxOwnRating: "",
    minTmdbRating: "",
    maxTmdbRating: "",
    sortField: null,
    sortDescending: false,
  };
  const kind = textArg(args, "kind").toLowerCase();
  if (GENRES[kind]) preset.genre = kind;
  return { target: "overview", preset, unsupported };
}

export function toolJumpFor(
  call: QueryCallLike | null | undefined,
  options: QueryJumpOptions = {},
): QueryJump | null {
  if (!call) return null;
  if (call.name === "query") return queryJumpFor(call, options);
  const args = call.arguments ?? {};
  if (call.name === "library_search") return librarySearchJump(args, options);
  if (call.name === "planned_recordings") return plannedRecordingsJump(args, options);
  if (call.name === "mediathek_search") return mediathekSearchJump(args);
  if (call.name === "lookup") return lookupJump(args);
  return null;
}

export function queryJumpFor(
  call: QueryCallLike | null | undefined,
  options: QueryJumpOptions = {},
): QueryJump | null {
  if (!call || call.name !== "query") return null;
  const args = call.arguments ?? {};
  const groupBy = String(args.group_by ?? "").trim();
  const source = String(args.source ?? "");
  const counts: Record<string, "episodes" | "seasons"> = {};
  if (groupBy) {
    // A grouped answer is a summary, not a row list - except here: the series
    // source already has one row per series, and grouping by the unique name
    // with a sum/max of its episodes is what a small model writes for "more
    // than N episodes". The alias maps back onto the catalogue's counts.
    if (source !== "series" || groupBy !== "name") return null;
    for (const spec of parseList(args.aggregate) ?? []) {
      if (!spec || typeof spec !== "object") continue;
      const aggregate = spec as Record<string, unknown>;
      const fn = String(aggregate.fn ?? "");
      const field = String(aggregate.field ?? "");
      if ((fn === "sum" || fn === "max") && (field === "episodes" || field === "seasons")) {
        counts[`${fn}_${field}`] = field;
      }
    }
  }
  const conditions = parseList(args.filter);
  if (conditions === null) return null;
  if (source === "library" || source === "timer") {
    return overviewJump(args, source, conditions);
  }
  if (source === "epg") {
    return planningJump(args, conditions, options);
  }
  if (source === "series") {
    return seriesJump(args, conditions, counts);
  }
  return null;
}
