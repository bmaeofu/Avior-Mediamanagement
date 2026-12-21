import { locale } from "./i18n";

const ZONE_SUFFIX = /(?:Z|[+-]\d{2}:\d{2})$/i;

// The interface switches language, so its dates do too: "27. Dez. 2014" in German,
// "27 Dec 2014" in English.
const LOCALE_TAGS: Record<string, string> = { de: "de-DE", en: "en-GB" };

type FormatMode = "datetime" | "time" | "short";

const formatterCache = new Map<string, Intl.DateTimeFormat>();

function localeTag(): string {
  return LOCALE_TAGS[locale.value] ?? "en-GB";
}

function getFormatter(tag: string, timeZone: string, mode: FormatMode): Intl.DateTimeFormat {
  const key = `${tag}|${timeZone}|${mode}`;
  let formatter = formatterCache.get(key);
  if (!formatter) {
    const options: Intl.DateTimeFormatOptions =
      mode === "datetime"
        ? {
            day: "2-digit",
            month: "short",
            year: "numeric",
            hour: "2-digit",
            minute: "2-digit",
            hourCycle: "h23",
            timeZone,
          }
        : mode === "short"
          ? {
              day: "2-digit",
              month: "short",
              hour: "2-digit",
              minute: "2-digit",
              hourCycle: "h23",
              timeZone,
            }
          : {
              hour: "2-digit",
              minute: "2-digit",
              hourCycle: "h23",
              timeZone,
            };
    formatter = new Intl.DateTimeFormat(tag, options);
    formatterCache.set(key, formatter);
  }
  return formatter;
}

export function formatServiceTime(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  const zone = hasTimezone ? timezone : "UTC";
  return getFormatter(localeTag(), zone, "datetime").format(date);
}

/** "06 Dec, 20:15" — drops the year because the table has a Year column. */
export function formatServiceTimeShort(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  const zone = hasTimezone ? timezone : "UTC";
  return getFormatter(localeTag(), zone, "short").format(date);
}

export function formatServiceTimeOnly(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  const zone = hasTimezone ? timezone : "UTC";
  return getFormatter(localeTag(), zone, "time").format(date);
}

/** A calendar day (`YYYY-MM-DD`) as "6 Dec 2026"; a pure date has no timezone. */
export function formatCalendarDate(value: string): string {
  const date = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(localeTag(), {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

/** The calendar day in the configured service timezone, as `YYYY-MM-DD`. */
export function todayInZone(timeZone: string, now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const part = (kind: string) => parts.find((item) => item.type === kind)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}`;
}
