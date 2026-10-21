import type { TimerRecord } from "./types";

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
    if (!timer.movie_key) {
      unresolved.push(timer);
      continue;
    }
    const entries = byMovie.get(timer.movie_key) ?? [];
    entries.push(timer);
    byMovie.set(timer.movie_key, entries);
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
