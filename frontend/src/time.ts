import { locale } from "./i18n";

const ZONE_SUFFIX = /(?:Z|[+-]\d{2}:\d{2})$/i;

// The interface switches language, so its dates do too: "27. Dez. 2014" in German,
// "27 Dec 2014" in English.
const LOCALE_TAGS: Record<string, string> = { de: "de-DE", en: "en-GB" };

function localeTag(): string {
  return LOCALE_TAGS[locale.value] ?? "en-GB";
}

export function formatServiceTime(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(localeTag(), {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: hasTimezone ? timezone : "UTC",
  }).format(date);
}

export function formatServiceTimeOnly(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(localeTag(), {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: hasTimezone ? timezone : "UTC",
  }).format(date);
}
