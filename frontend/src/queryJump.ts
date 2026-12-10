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

import type { SeriesCatalogSortField } from "./composables/useLibraryState";
import type { GlobalSortField } from "./composables/useOverviewState";

export interface OverviewPreset {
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
  title: string;
  from: string;
  to: string;
  channel: string | null;
  ruleAction: "all" | string;
  timerPlan: "all" | string;
  type: "all" | "series" | "films";
}

export interface SeriesPreset {
  query: string;
  minEpisodes: string;
  maxEpisodes: string;
  minSeasons: string;
  maxSeasons: string;
  sortField: SeriesCatalogSortField | null;
  sortDescending: boolean;
}

export type QueryJump =
  | { target: "overview"; preset: OverviewPreset; unsupported: string[] }
  | { target: "planning"; preset: PlanningPreset; unsupported: string[] }
  | { target: "series"; preset: SeriesPreset; unsupported: string[] };

export interface QueryCallLike {
  name: string;
  arguments: Record<string, unknown>;
}

export interface QueryJumpOptions {
  /** Channel names the Planning tab offers; a free-form channel does not map. */
  channels?: readonly string[];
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
    if (field === "name" || field === "episodes" || field === "seasons") {
      preset.sortField = field;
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
