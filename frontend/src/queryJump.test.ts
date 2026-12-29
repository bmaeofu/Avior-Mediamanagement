import { describe, expect, it } from "vitest";
import { queryJumpFor, toolJumpFor, type QueryCallLike } from "./queryJump";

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

  it("keeps a content genre separate from the Overview media path without turning AND into OR", () => {
    const jump = queryJumpFor(call({
      source: "library",
      filter: [
        { field: "genre", op: "=", value: "spielfilm" },
        { field: "content_genres", op: "contains", value: "Krimi" },
        { field: "content_genres", op: "contains", value: "Drama" },
      ],
    }));
    expect(jump).toMatchObject({
      target: "overview",
      preset: { genre: "spielfilm", contentGenre: "Krimi" },
      unsupported: ["content_genres"],
    });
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

  it("carries film vote and strict score thresholds into both library views", () => {
    expect(queryJumpFor(call({
      source: "library", filter: [{field: "imdb_rating", op: ">", value: 7.5},
        {field: "imdb_votes", op: ">=", value: 50000}], sort: "-imdb_votes",
    }))).toMatchObject({target: "overview", unsupported: [], preset: {
      minRating: "7.6", minVotes: "50000", sortField: "imdb_votes", sortDescending: true,
    }});
    expect(toolJumpFor({name: "library_search", arguments: {
      min_votes: 0, max_votes: 50000, sort: "imdb_votes",
    }})).toMatchObject({target: "library", unsupported: [], preset: {
      minVotes: "0", maxVotes: "50000", sortField: "imdb_votes", sortDescending: false,
    }});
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

  it("preserves strict IMDb bounds and personal stars separately in the series catalogue", () => {
    const jump = queryJumpFor(call({
      source: "series", sort: "-imdb_rating",
      filter: [{field: "imdb_rating", op: ">", value: 7}, {field: "rating", op: ">=", value: 3.5}],
    }));
    expect(jump).toMatchObject({
      target: "series", unsupported: [],
      preset: { minRating: "7.1", minOwnRating: "3.5", sortField: "rating", sortDescending: true },
    });
  });

  it("preserves IMDb vote thresholds, order and score as distinct series controls", () => {
    const jump = queryJumpFor(call({
      source: "series", sort: "-imdb_votes",
      filter: [{field: "imdb_votes", op: ">", value: 1000}, {field: "imdb_votes", op: "<", value: 5000},
        {field: "imdb_rating", op: ">", value: 7}],
    }));
    expect(jump).toMatchObject({
      target: "series", unsupported: [],
      preset: { minVotes: "1001", maxVotes: "4999", minRating: "7.1", sortField: "imdb_votes", sortDescending: true },
    });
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

  it("preserves both groups of alternatives in a library_search jump", () => {
    expect(toolJumpFor({
      name: "library_search",
      arguments: {
        kind: "krimi",
        content_genre: "Drama|Thriller",
        program_type: "Spielfilm|Fernsehfilm",
      },
    })).toMatchObject({
      target: "library",
      preset: { genre: "krimi", contentGenre: "Drama|Thriller", programType: "Spielfilm|Fernsehfilm" },
      unsupported: [],
    });
  });

  it("maps library_search filters onto the Media Library view", () => {
    const jump = toolJumpFor({
      name: "library_search",
      arguments: {
        q: "Wilsberg",
        kind: "krimi",
        content_genre: "Krimi",
        resolution: "1920x1080",
        audio: "5.1",
        log_status: "current",
        mark_status: "not_seen",
        from_date: "2026-01-01",
        to_date: "2026-12-31",
        year_from: 2015,
        year_to: 2026,
        min_minutes: 30,
        max_minutes: 120,
        min_rating: 7,
        max_rating: 9,
        min_mark_rating: 4,
        max_mark_rating: 5,
        min_tmdb_rating: 6,
        max_tmdb_rating: 8,
        sort: "audio-desc",
      },
    });
    if (jump?.target !== "library") throw new Error("expected the library view");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset).toMatchObject({
      query: "Wilsberg",
      genre: "krimi",
      contentGenre: "Krimi",
      resolution: "1920x1080",
      audio: "5.1",
      logStatus: "current",
      markStatus: "not_seen",
      from: "2026-01-01",
      to: "2026-12-31",
      yearFrom: "2015",
      yearTo: "2026",
      minMinutes: "30",
      maxMinutes: "120",
      minRating: "7",
      maxRating: "9",
      minOwnRating: "4",
      maxOwnRating: "5",
      minTmdbRating: "6",
      maxTmdbRating: "8",
      sortField: "audio",
      sortDescending: true,
    });
  });

  it("maps planned_recordings onto the timer planning view", () => {
    const jump = toolJumpFor(
      {
        name: "planned_recordings",
        arguments: {
          from: "2026-12-01",
          to: "2026-12-07",
          q: "Tatort",
          channel: "Das Erste",
          kind: "spielfilm",
        },
      },
      { channels: ["Das Erste HD", "ZDF HD"] },
    );
    if (jump?.target !== "timers") throw new Error("expected timers");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset).toMatchObject({
      title: "Tatort",
      from: "2026-12-01",
      to: "2026-12-07",
      channel: "Das Erste HD",
      type: "spielfilm",
    });
  });

  it("maps mediathek_search onto the Mediathek tab filters", () => {
    const jump = toolJumpFor({
      name: "mediathek_search",
      arguments: {
        q: "Dune",
        channel: "3Sat",
        topic: "Spielfilm",
        genre: "Science Fiction",
        type: "Spielfilm",
        from_date: "2026-12-27",
        to_date: "2026-12-31",
        min_minutes: 80,
        max_minutes: 180,
        min_rating: 6,
        max_rating: 9,
        future: true,
        sort: "length-desc",
      },
    });
    if (jump?.target !== "mediathek") throw new Error("expected the Mediathek");
    expect(jump.unsupported).toEqual([]);
    expect(jump.preset).toMatchObject({
      query: "Dune",
      channel: "3Sat",
      topic: "Spielfilm",
      genre: "Science Fiction",
      type: "Spielfilm",
      from: "2026-12-27",
      to: "2026-12-31",
      minMinutes: "80",
      maxMinutes: "180",
      minRating: "6",
      maxRating: "9",
      future: true,
      sortField: "length",
      sortDescending: true,
    });
  });

  it("maps lookup questions onto Overview or Planning", () => {
    const overview = toolJumpFor({
      name: "lookup",
      arguments: { q: "Stralsund", kind: "krimi", from: "2026-01-01" },
    });
    if (overview?.target !== "overview") throw new Error("expected overview");
    expect(overview.preset).toMatchObject({
      query: "Stralsund",
      genre: "krimi",
      from: "2026-01-01",
    });

    const planning = toolJumpFor({
      name: "lookup",
      arguments: { q: "Tatort", scope: "epg", from: "2026-12-01" },
    });
    if (planning?.target !== "planning") throw new Error("expected planning");
    expect(planning.preset).toMatchObject({
      title: "Tatort",
      from: "2026-12-01",
    });
  });

  it("returns nothing when the filter is not valid JSON", () => {
    expect(
      queryJumpFor(call({ source: "library", filter: "[year >= 2026" })),
    ).toBeNull();
  });
});
