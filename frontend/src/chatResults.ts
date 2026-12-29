import { parsedResult } from "./composables/useChatState";
import type { ChatToolCall, SeriesPlayLink } from "./types";

type Raw = Record<string, unknown>;
export interface ResultRow {
  ordinal: number;
  title: string;
  path?: string;
  play?: SeriesPlayLink[];
  website?: string;
  stream?: string;
  imdb?: string;
  tmdb?: string;
  fields: Record<string, string | number | boolean | null>;
}

export interface ResultGroup {
  name: string;
  index: number;
  rows: ResultRow[];
  active: ResultRow | null;
  total: number;
  next: number;
  partial: boolean;
  warnings: string[];
  loading: boolean;
  error: string;
  stopped: boolean;
  extra?: ResultGroup;
}

const listKeys = ["rows", "recordings", "timers", "matches", "library", "films"];
const libraryTools = ["library_search", "series_episodes", "recommend_films", "play_recording"];
const pageTools = ["library_search", "series_episodes", "recommend_films", "lookup", "query",
  "mediathek_search", "planned_recordings", "film_db_search"];

function object(value: unknown): value is Raw {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function webLink(value: unknown): string | undefined {
  return typeof value === "string" && /^https?:\/\/[^\s/]+/i.test(value) ? value : undefined;
}

function number(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

function resultRow(raw: Raw, ordinal: number, call: ChatToolCall): ResultRow {
  const title = [raw.episode, raw.title, raw.name].find((item): item is string => typeof item === "string" && !!item.trim()) ?? "";
  const fields: ResultRow["fields"] = {};
  const row: ResultRow = { ordinal, title, fields };
  const library = call.name === "lookup" && object(raw.library) ? raw.library : raw;
  if (libraryTools.includes(call.name) || library !== raw || (call.name === "query" && call.arguments.source === "library")) {
    if (typeof library.path === "string" && library.path.trim()) row.path = library.path;
    if (Array.isArray(library.play)) {
      row.play = library.play.filter((link): link is SeriesPlayLink => object(link) &&
        typeof link.name === "string" && typeof link.url === "string" &&
        /^(?:dvbplay|smb|intent|vlc|https?):\/\//i.test(link.url));
    }
  }
  if (call.name === "mediathek_search") {
    row.website = webLink(raw.url_website);
    row.stream = webLink(raw.url_hd) ?? webLink(raw.url_sd) ?? webLink(raw.url_lq);
  }
  if (typeof raw.imdb_id === "string" && /^tt\d+$/.test(raw.imdb_id)) {
    row.imdb = `https://www.imdb.com/title/${raw.imdb_id}/`;
  } else if (title && (call.name === "film_db_search" || raw.imdb_rating != null)) {
    row.imdb = `https://www.imdb.com/find/?q=${encodeURIComponent(title)}`;
  }
  if (call.name === "film_db_search" && number(raw.tmdb_id)) {
    row.tmdb = `https://www.themoviedb.org/${raw.media_type === "serie" ? "tv" : "movie"}/${raw.tmdb_id}`;
  }
  for (const [key, value] of Object.entries(raw)) {
    if (key === "imdb_votes" && value === null) fields[key] = null;
    if (value == null || value === "" || /^(?:path|play|library_path|url.*|imdb_id|tmdb_id|key)$/.test(key)) continue;
    if (value === title && ["episode", "title", "name"].includes(key)) continue;
    if (typeof value === "number" || typeof value === "boolean" || typeof value === "string") fields[key] = value;
    else if (Array.isArray(value) && value.length && value.every(item => typeof item === "string")) fields[key] = value.join(", ");
  }
  return row;
}

function pageRows(data: Raw): Raw[] | undefined {
  const rows = listKeys.map(key => data[key]).find(Array.isArray);
  return rows?.filter(object);
}

function totalOf(data: Raw) {
  return number(data.total) ?? number(data.count) ?? number(data.library_count);
}

function identity(row: ResultRow) {
  return row.path || row.play?.[0]?.url;
}

export function resultGroups(calls: ChatToolCall[], role: string | undefined): ResultGroup[] {
  const groups: ResultGroup[] = [];
  calls.forEach((call, index) => {
    if (!call.ok || (!pageTools.includes(call.name) && call.name !== "play_recording")) return;
    if (role !== "admin" && role !== "user_ti" && role !== "user_ro") return;
    if (role === "user_ro" && call.name !== "planned_recordings" &&
        call.name !== "mediathek_search" && !(call.name === "query" && call.arguments.source === "timer")) return;
    const data = parsedResult(call);
    if (!data || data.error) return;
    const raw = pageRows(data);
    const offset = number(data.offset) ?? number(call.arguments.offset) ?? 0;
    const rows = (raw ?? []).map((item, i) => resultRow(item, offset + i + 1, call));
    const next = offset + rows.length;
    const total = totalOf(data);
    const group: ResultGroup = {
      name: call.name, index, rows, active: rows[0] ?? null, next,
      total: total ?? offset + (number(data.rows_of) ?? number(data.returned) ?? rows.length),
      partial: data.total_exact === false || (total == null && data.truncated === true),
      warnings: Array.isArray(data.warnings) ? data.warnings.filter(item => typeof item === "string") : [],
      loading: false, error: "", stopped: !pageTools.includes(call.name),
    };
    if (raw) groups.push(group);
    if (!["newest_recorded", "newest", "oldest"].some(key => Array.isArray(data[key]))) return;
    const seen = new Set(rows.map(identity));
    const extra: ResultRow[] = [];
    for (const key of ["newest_recorded", "newest", "oldest"]) {
      const items = data[key];
      if (!Array.isArray(items)) continue;
      for (const item of items) {
        if (!object(item)) continue;
        const row = resultRow(item, extra.length + 1, call);
        const id = identity(row);
        if (!id || seen.has(id)) continue;
        seen.add(id);
        extra.push(row);
      }
    }
    if (extra.length) {
      group.extra = { ...group, name: "additional", rows: extra, active: extra[0], total: extra.length,
        next: extra.length, warnings: [], partial: false, stopped: true };
      groups.push(group.extra);
    }
  });
  return groups;
}

export function canLoadMore(group: ResultGroup) {
  return !group.stopped && group.next < group.total;
}

export function appendPage(group: ResultGroup, call: ChatToolCall): boolean {
  const data = parsedResult(call);
  if (!call.ok || call.name !== group.name || !data || data.error ||
      (data.offset != null && data.offset !== group.next)) return false;
  const raw = pageRows(data);
  if (!raw) return false;
  const page = raw.map((item, i) => resultRow(item, group.next + i + 1, call));
  group.rows.push(...page);
  group.next += page.length;
  group.total = totalOf(data) ?? group.total;
  group.active ??= group.rows[0] ?? null;
  group.stopped = page.length === 0;
  group.partial ||= data.total_exact === false || group.next > group.total || (group.stopped && group.next < group.total);
  if (group.extra) {
    const extra = group.extra;
    const added = new Set(page.map(identity));
    extra.rows = extra.rows.filter(row => !added.has(identity(row)));
    extra.total = extra.rows.length;
    if (extra.active && added.has(identity(extra.active))) extra.active = extra.rows[0] ?? null;
  }
  return true;
}
