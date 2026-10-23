import { describe, expect, it } from "vitest";
import { groupOpenTimersByMovie } from "./timerPolicy";
import type { TimerRecord } from "./types";

function timer(id: string, movieKey: string | null, start: string, open: boolean): TimerRecord {
  return {
    timer_id: id,
    guid: null,
    channel_id: "1",
    event_id: id,
    pdc: null,
    start,
    stop: start,
    title: "A film",
    source: null,
    recording: false,
    movie_key: movieKey,
    open,
    channel_name: "Das Erste HD (AC3,deu)",
    subtitle: "",
    epg_start: start,
    epg_stop: start,
    epg_source: "journal",
    reason: "rule match",
    reason_recorded: true,
    is_series: false,
  };
}

describe("per-movie timer summary", () => {
  it("counts only open entries and preserves distinct service dates", () => {
    const groups = groupOpenTimersByMovie([
      timer("one", "film:2024", "2026-10-21T20:15:00", true),
      timer("two", "film:2024", "2026-10-22T20:15:00", true),
      timer("closed", "film:2024", "2026-10-20T20:15:00", false),
      timer("unknown", null, "2026-10-23T20:15:00", true),
    ], 2);
    expect(groups).toEqual([
      {
        id: "film:2024",
        label: "film:2024",
        movieKey: "film:2024",
        openCount: 2,
        cap: 2,
        serviceDates: ["2026-10-21", "2026-10-22"],
        identityKnown: true,
      },
      {
        id: "unknown:unknown",
        label: "Identity unresolved · A film",
        movieKey: null,
        openCount: 1,
        cap: null,
        serviceDates: ["2026-10-23"],
        identityKnown: false,
      },
    ]);
  });
});
