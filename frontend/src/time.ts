const ZONE_SUFFIX = /(?:Z|[+-]\d{2}:\d{2})$/i;

export function formatServiceTime(value: string, timezone: string): string {
  const hasTimezone = ZONE_SUFFIX.test(value);
  const date = new Date(hasTimezone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-GB", {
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
  return new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: hasTimezone ? timezone : "UTC",
  }).format(date);
}
