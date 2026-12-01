import { assert, describe, expect, it } from "vitest";
import {
  emptyTimerFilters,
  groupOpenTimersByMovie,
  hasTimerFilters,
  matchesTimerFilters,
  programmeMinutes,
  timerDurationMinutes,
} from "./timerPolicy";
import { parseQuery } from "./searchQuery";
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
    file_name: "",
    ownership: "matched",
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

describe("timer overview filters", () => {
  function entry(overrides: Partial<TimerRecord>): TimerRecord {
    return { ...timer("f", "film:2024", "2026-10-21T20:15:00", true), ...overrides };
  }

  const base: TimerRecord = entry({
    title: "Catastrophe (4)",
    subtitle: "Serie Großbritannien 2016",
    channel_name: "ZDF HD (AC3,deu)",
    epg_start: "2026-10-21T20:15:00",
    epg_stop: "2026-10-21T21:45:00",
    reason: "new matching movie",
  });

  it("matches title and subtitle with one free-text search", () => {
    const filters = { ...emptyTimerFilters, text: "großbritannien" };
    expect(matchesTimerFilters(base, filters)).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, text: "catastrophe" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, text: "irgendwas" })).toBe(false);
  });

  it("filters by channel and by the programmed reason as free text", () => {
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, channel: "ZDF HD (AC3,deu)" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, channel: "zdf" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, channel: "Das Erste HD" })).toBe(false);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, reason: "matching" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, reason: "quality" })).toBe(false);
  });

  it("keeps entries inside the chosen service-time range", () => {
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, from: "2026-10-21", to: "2026-10-21" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, from: "2026-10-22" })).toBe(false);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, to: "2026-10-20" })).toBe(false);
  });

  it("measures the duration from the shown programme window", () => {
    expect(timerDurationMinutes(base)).toBe(90);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, minMinutes: "90", maxMinutes: "120" })).toBe(true);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, minMinutes: "100" })).toBe(false);
    expect(matchesTimerFilters(base, { ...emptyTimerFilters, maxMinutes: "60" })).toBe(false);
  });

  it("rejects a timer whose programmed window is unreadable when a duration is set", () => {
    const broken = entry({ epg_start: "", epg_stop: "" });
    expect(timerDurationMinutes(broken)).toBe(null);
    expect(matchesTimerFilters(broken, { ...emptyTimerFilters, minMinutes: "10" })).toBe(false);
    expect(matchesTimerFilters(broken, emptyTimerFilters)).toBe(true);
  });

  it("reports whether anything is filtered", () => {
    expect(hasTimerFilters(emptyTimerFilters)).toBe(false);
    expect(hasTimerFilters({ ...emptyTimerFilters, text: "   " })).toBe(false);
    expect(hasTimerFilters({ ...emptyTimerFilters, minMinutes: "30" })).toBe(true);
  });

  it("accepts pre-parsed search terms for batch filtering", () => {
    const terms = parseQuery("catastrophe !missing");
    expect(matchesTimerFilters(base, emptyTimerFilters, terms)).toBe(true);
    expect(matchesTimerFilters(base, emptyTimerFilters, parseQuery("other"))).toBe(false);
    expect(matchesTimerFilters(base, emptyTimerFilters, [])).toBe(true);
  });
});

describe("programme runtime", () => {
  it("reports whole minutes between the announced start and stop", () => {
    expect(programmeMinutes("2026-10-21T20:15:00", "2026-10-21T21:45:00")).toBe(90);
    expect(programmeMinutes("2026-10-21T20:15:00", "2026-10-21T21:45:30")).toBe(91);
  });

  it("returns null when the window is unreadable or inverted", () => {
    expect(programmeMinutes("", "2026-10-21T21:45:00")).toBe(null);
    expect(programmeMinutes("2026-10-21T21:45:00", "2026-10-21T20:15:00")).toBe(null);
  });
});

describe("per-movie timer cap", () => {
  function entry(id: string, movieKey: string | null, fileName: string): TimerRecord {
    return { ...timer(id, movieKey, "2026-10-21T20:15:00", true), file_name: fileName };
  }

  it("counts the recorded episode, not the series title", () => {
    const groups = groupOpenTimersByMovie(
      [
        entry("a", "abenteuerwildnis", "Abenteuer Wildnis - Island"),
        entry("b", "abenteuerwildnis", "Abenteuer Wildnis - Norwegen"),
        entry("c", "abenteuerwildnis", "Abenteuer Wildnis - Norwegen"),
      ],
      2,
    );

    const byLabel = new Map(groups.map((group) => [group.label, group.openCount]));
    assert.deepEqual([...byLabel.entries()].sort(), [
      ["Abenteuer Wildnis - Island", 1],
      ["Abenteuer Wildnis - Norwegen", 2],
    ]);
  });

  it("falls back to the movie key when the airing is unknown", () => {
    const groups = groupOpenTimersByMovie([entry("a", "abenteuerwildnis", "")], 2);
    assert.deepEqual(groups.map((group) => group.label), ["abenteuerwildnis"]);
  });
});
