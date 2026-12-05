import { describe, expect, it } from "vitest";
import { queryJumpFor, type QueryCallLike } from "./queryJump";

function call(arguments_: Record<string, unknown>): QueryCallLike {
  return { name: "query", arguments: arguments_ };
}

describe("queryJumpFor", () => {
  it("maps year and genre onto the overview filters", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: JSON.stringify([
          { field: "year", op: "=", value: 2026 },
          { field: "genre", op: "contains", value: "krimi" },
        ]),
      }),
    );
    expect(jump?.target).toBe("overview");
    if (jump?.target !== "overview") return;
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.yearFrom).toBe("2026");
    expect(jump.preset.yearTo).toBe("2026");
    expect(jump.preset.genre).toBe("krimi");
  });

  it("maps duration bounds and a recorded date range", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [
          { field: "duration_minutes", op: ">=", value: 150 },
          { field: "recorded_at", op: ">=", value: "2026-01-01" },
          { field: "recorded_at", op: "<", value: "2026-07-01" },
        ],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.minMinutes).toBe("150");
    expect(jump.preset.from).toBe("2026-01-01");
    expect(jump.preset.to).toBe("2026-06-30");
  });

  it("maps the recording year to dates", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [{ field: "recorded_year", op: "=", value: 2026 }],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.preset.from).toBe("2026-01-01");
    expect(jump.preset.to).toBe("2026-12-31");
  });

  it("reports a title filter instead of showing a superset", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [{ field: "title", op: "contains", value: "Krimi" }],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual(["title"]);
  });

  it("reports fields the overview does not filter", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [
          { field: "log_status", op: "=", value: "outdated" },
          { field: "width", op: "=", value: 1920 },
        ],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual(["log_status", "width"]);
  });

  it("maps a timer start range onto the overview", () => {
    const jump = queryJumpFor(
      call({
        source: "timer",
        filter: [
          { field: "start", op: ">=", value: "2026-12-01T00:00" },
          { field: "start", op: "<=", value: "2026-12-31T23:59" },
        ],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.from).toBe("2026-12-01");
    expect(jump.preset.to).toBe("2026-12-31");
  });

  it("maps an exact timer start as unsupported", () => {
    const jump = queryJumpFor(
      call({
        source: "timer",
        filter: [{ field: "start", op: "=", value: "2026-12-06T20:15" }],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual(["start"]);
  });

  it("maps EPG decisions onto the planning filters", () => {
    const jump = queryJumpFor(
      call({
        source: "epg",
        filter: [
          { field: "channel", op: "=", value: "Das Erste HD" },
          { field: "action", op: "=", value: "include" },
          { field: "is_series", op: "=", value: true },
        ],
      }),
      { channels: ["Das Erste HD", "ZDF HD"] },
    );
    if (jump?.target !== "planning") throw new Error("expected planning");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.channel).toBe("Das Erste HD");
    expect(jump.preset.ruleAction).toBe("include");
    expect(jump.preset.type).toBe("series");
  });

  it("refuses a channel the planning list does not offer", () => {
    const jump = queryJumpFor(
      call({
        source: "epg",
        filter: [{ field: "channel", op: "contains", value: "Erste" }],
      }),
      { channels: ["Das Erste HD"] },
    );
    if (jump?.target !== "planning") throw new Error("expected planning");
    expect(jump.unsupported).toEqual(["channel"]);
  });

  it("maps the sort order and drops an unmappable one", () => {
    const sorted = queryJumpFor(
      call({ source: "library", sort: "duration_minutes desc", limit: 20 }),
    );
    if (sorted?.target !== "overview") throw new Error("expected the overview");
    expect(sorted.preset.sortField).toBe("length");
    expect(sorted.preset.sortDescending).toBe(true);

    const dropped = queryJumpFor(
      call({ source: "library", sort: "path" }),
    );
    if (dropped?.target !== "overview") throw new Error("expected the overview");
    expect(dropped.preset.sortField).toBeNull();
    expect(dropped.unsupported).toEqual([]);
  });

  it("maps the own and the IMDb rating ranges", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [
          { field: "rating", op: ">=", value: 4 },
          { field: "imdb_rating", op: "<=", value: 8 },
        ],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.minOwnRating).toBe("4");
    expect(jump.preset.maxRating).toBe("8");
  });

  it("maps the TMDB rating range onto the overview", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [
          { field: "tmdb_rating", op: ">=", value: 7 },
          { field: "tmdb_rating", op: "<=", value: 9 },
        ],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.minTmdbRating).toBe("7");
    expect(jump.preset.maxTmdbRating).toBe("9");
  });

  it("reports a TMDB rating outside the 0-10 scale", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [{ field: "tmdb_rating", op: ">=", value: 11 }],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual(["tmdb_rating >="]);
  });

  it("reports an own rating outside the 1-5 scale", () => {
    const jump = queryJumpFor(
      call({
        source: "library",
        filter: [{ field: "rating", op: ">=", value: 7 }],
      }),
    );
    if (jump?.target !== "overview") throw new Error("expected the overview");
    expect(jump.unsupported).toEqual(["rating >="]);
  });

  it("maps a series question onto the series area", () => {
    const jump = queryJumpFor(
      call({
        source: "series",
        filter: [
          { field: "episodes", op: ">=", value: 20 },
          { field: "seasons", op: "<=", value: 2 },
        ],
        sort: "episodes desc",
      }),
    );
    if (jump?.target !== "series") throw new Error("expected the series area");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.minEpisodes).toBe("20");
    expect(jump.preset.maxSeasons).toBe("2");
    expect(jump.preset.sortField).toBe("episodes");
    expect(jump.preset.sortDescending).toBe(true);
  });

  it("maps a series query that grouped by its unique name", () => {
    const jump = queryJumpFor(
      call({
        source: "series",
        group_by: "name",
        aggregate: [{ fn: "sum", field: "episodes" }],
        filter: [{ field: "sum_episodes", op: ">", value: 20 }],
        sort: "-sum_episodes",
      }),
    );
    if (jump?.target !== "series") throw new Error("expected the series area");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset.minEpisodes).toBe("21");
    expect(jump.preset.sortField).toBe("episodes");
    expect(jump.preset.sortDescending).toBe(true);
  });

  it("keeps grouped summaries out when they are not a row list", () => {
    expect(
      queryJumpFor(
        call({ source: "series", group_by: "genre", aggregate: [{ fn: "count" }] }),
      ),
    ).toBeNull();
  });

  it("reports series fields the catalogue filters per episode, not per series", () => {
    const jump = queryJumpFor(
      call({
        source: "series",
        filter: [
          { field: "genre", op: "contains", value: "krimi" },
          { field: "first_year", op: ">=", value: 2020 },
        ],
      }),
    );
    if (jump?.target !== "series") throw new Error("expected the series area");
    expect(jump.unsupported).toEqual(["genre", "first_year"]);
  });

  it("offers nothing for grouped answers or foreign tools", () => {
    expect(
      queryJumpFor(call({ source: "library", group_by: "genre" })),
    ).toBeNull();
    expect(
      queryJumpFor({ name: "lookup", arguments: { q: "x" } }),
    ).toBeNull();
    expect(queryJumpFor(call({ source: "unknown" }))).toBeNull();
  });

  it("returns nothing when the filter is not valid JSON", () => {
    expect(
      queryJumpFor(call({ source: "library", filter: "[year >= 2026" })),
    ).toBeNull();
  });
});
