/// The daily window in which a Media Library film may be started (per user).

export const DEFAULT_PLAY_WINDOW = { start: "19:00", end: "22:30" } as const;
export const DEFAULT_PLAY_TIMEZONE = "Europe/Berlin";

const clockTime = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

export function playWindowBounds(start?: string | null, end?: string | null) {
  const from = start && clockTime.test(start) ? start : DEFAULT_PLAY_WINDOW.start;
  const until = end && clockTime.test(end) ? end : DEFAULT_PLAY_WINDOW.end;
  return from < until ? { start: from, end: until } : { ...DEFAULT_PLAY_WINDOW };
}

/// Compare zero-padded HH:MM in the service zone, including start but not end.
export function withinPlayWindow(
  now: Date,
  start?: string | null,
  end?: string | null,
  timeZone = DEFAULT_PLAY_TIMEZONE,
): boolean {
  const bounds = playWindowBounds(start, end);
  try {
    const current = new Intl.DateTimeFormat("en-GB", {
      timeZone,
      hourCycle: "h23",
      hour: "2-digit",
      minute: "2-digit",
    }).format(now);
    return current >= bounds.start && current < bounds.end;
  } catch (error) {
    if (error instanceof RangeError) return false;
    throw error;
  }
}
