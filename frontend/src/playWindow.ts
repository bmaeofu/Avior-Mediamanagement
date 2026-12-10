/// The daily window in which a Media Library film may be started (per user).

export const DEFAULT_PLAY_WINDOW = { start: "19:00", end: "22:30" } as const;

function toMinutes(value: string | null | undefined): number | null {
  if (!value) return null;
  const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(value);
  if (!match) return null;
  return Number(match[1]) * 60 + Number(match[2]);
}

/**
 * Whether `now` lies inside the play window [start, end).
 * A missing or malformed window never locks anyone out (fail open);
 * the default window applies otherwise.
 */
export function withinPlayWindow(
  now: Date,
  start?: string | null,
  end?: string | null,
): boolean {
  const startMinutes = toMinutes(start) ?? toMinutes(DEFAULT_PLAY_WINDOW.start);
  const endMinutes = toMinutes(end) ?? toMinutes(DEFAULT_PLAY_WINDOW.end);
  if (startMinutes === null || endMinutes === null || startMinutes >= endMinutes) return true;
  const current = now.getHours() * 60 + now.getMinutes();
  return current >= startMinutes && current < endMinutes;
}
