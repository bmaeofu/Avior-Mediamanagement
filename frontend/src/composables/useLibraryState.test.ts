import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { useLibraryState, SERVER_SORTED_LIBRARY_FIELDS } from "./useLibraryState";
import * as api from "../api";
import * as formatters from "./formatters";
import type * as FormattersModule from "./formatters";
import type {
  LibraryResponse,
  SeriesRatingPrefillStatus,
  SeriesResponse,
} from "../types";

vi.mock("../api", () => ({
  getLibrary: vi.fn(),
  getLibraryMetadataProgress: vi.fn(),
  getLibraryMoveTargets: vi.fn(),
  getLibraryMoveUndo: vi.fn(),
  getLibrarySeries: vi.fn(),
  getLibrarySuggestions: vi.fn(),
  getGenresPrefill: vi.fn(),
  startGenresPrefill: vi.fn(),
  fetchSeriesRating: vi.fn(),
  getSeriesRatingSuggestions: vi.fn(),
  getSeriesRatingsPrefill: vi.fn(),
  startSeriesRatingsPrefill: vi.fn(),
  getSeriesGuidesPrefill: vi.fn(),
  startSeriesGuidesPrefill: vi.fn(),
  HttpRequestError: class HttpRequestError extends Error {
    status: number;

    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  getSeriesEpisodes: vi.fn(),
  refreshSeriesGuide: vi.fn(),
  moveLibrary: vi.fn(),
  rescanLibrary: vi.fn(),
  undoLibraryMove: vi.fn(),
}));

vi.mock("../bootCache", () => ({
  loadLibraryCache: vi.fn(),
  saveLibraryCache: vi.fn(),
}));

vi.mock("./formatters", async (importOriginal) => {
  const actual = await importOriginal<typeof FormattersModule>();
  return {
    ...actual,
    resolutionScore: vi.fn(actual.resolutionScore),
  };
});

function libraryResponse(recordings: object[], sortApplied = false): LibraryResponse {
  return {
    query: "",
    kind: "",
    root: "",
    log_status: "",
    sort: "name",
    total: recordings.length,
    returned: recordings.length,
    limit: 500,
    offset: 0,
    sort_applied: sortApplied,
    recordings,
  } as unknown as LibraryResponse;
}

it("genre filter options come from the canonical vocabulary", () => {
  const state = useLibraryState();
  state.libraryResult.value = {
    ...libraryResponse([]),
    content_genres: ["Drama"],
    content_genre_options: ["Action", "Drama", "Krimi"],
  };

  expect(state.libraryContentGenreOptions.value).toEqual([
    "Action",
    "Drama",
    "Krimi",
  ]);
});

function runningStatus(): SeriesRatingPrefillStatus {
  return {
    running: true,
    total: 10,
    done: 3,
    found: 2,
    failed: 0,
    current: "Alpha",
    started_at: 1,
    finished_at: null,
    error: null,
  };
}

describe("useLibraryState series rating prefill", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  it("locks both actions during vote startup and polling, then refreshes the catalog", async () => {
    vi.mocked(api.startSeriesRatingsPrefill).mockResolvedValue({ ...runningStatus(), phase: "votes" });
    vi.mocked(api.getSeriesRatingsPrefill).mockResolvedValue({ ...runningStatus(), running: false, phase: "complete" });

    const state = useLibraryState();
    const starting = state.startSeriesRatingPrefill(true);
    await state.startSeriesRatingPrefill();
    await starting;
    expect(state.seriesRatingPrefill.value?.phase).toBe("votes");
    await state.startSeriesRatingPrefill();
    expect(api.startSeriesRatingsPrefill).toHaveBeenCalledTimes(1);
    expect(api.startSeriesRatingsPrefill).toHaveBeenCalledWith(true);

    await vi.advanceTimersByTimeAsync(5000);
    expect(state.seriesRatingPrefillBusy.value).toBe(false);
    expect(api.getLibrarySeries).toHaveBeenCalledTimes(1);
    state.dispose();
  });

  it("a failed poll stops polling, clears running and shows the error", async () => {
    vi.mocked(api.startSeriesRatingsPrefill).mockResolvedValue(runningStatus());
    vi.mocked(api.getSeriesRatingsPrefill).mockRejectedValue(new Error("Verbindung weg"));

    const state = useLibraryState();
    await state.startSeriesRatingPrefill();
    expect(state.seriesRatingPrefill.value?.running).toBe(true);

    await vi.advanceTimersByTimeAsync(5000);

    expect(state.seriesRatingPrefill.value?.running).toBe(false);
    expect(state.seriesCatalogError.value).not.toBe("");
    // Polling stopped: no further status request after the failed one.
    expect(api.getSeriesRatingsPrefill).toHaveBeenCalledTimes(1);
  });

describe("useLibraryState content genres", () => {
  beforeEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
    vi.mocked(api.getLibrary).mockResolvedValue(libraryResponse([]));
  });

  it("keeps preset alternatives separate from the media path and clears them together", () => {
    const state = useLibraryState();
    state.openLibraryWith({
      query: "", genre: "krimi", contentGenre: "Drama|Krimi", programType: "Spielfilm|Fernsehfilm",
      from: "", to: "", minMinutes: "", maxMinutes: "", yearFrom: "", yearTo: "",
      minRating: "", maxRating: "", minOwnRating: "", maxOwnRating: "",
      minTmdbRating: "", maxTmdbRating: "", sortField: null, sortDescending: false,
      resolution: null, audio: null, logStatus: null, markStatus: null,
    }, false);
    expect(api.getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
      kind: "krimi", contentGenre: "Drama|Krimi", programType: "Spielfilm|Fernsehfilm",
    }));
    state.clearLibraryFilters();
    expect(api.getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
      kind: null, contentGenre: null, programType: null,
    }));
  });

  it("applies a film vote preset, toggles server ordering and clears the range", () => {
    const state = useLibraryState();
    state.openLibraryWith({
      query: "", genre: null, contentGenre: null, programType: null,
      from: "", to: "", minMinutes: "", maxMinutes: "", yearFrom: "", yearTo: "",
      minRating: "", maxRating: "", minOwnRating: "", maxOwnRating: "",
      minTmdbRating: "", maxTmdbRating: "", minVotes: "0", maxVotes: "25000",
      sortField: "imdb_votes", sortDescending: true,
      resolution: null, audio: null, logStatus: null, markStatus: null,
    }, false);
    expect(api.getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
      minVotes: 0, maxVotes: 25000, sort: "imdb_votes-desc",
    }));
    state.sortLibraryBy("imdb_votes");
    expect(api.getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "imdb_votes" }));
    state.clearLibraryFilters();
    expect(api.getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
      minVotes: null, maxVotes: null,
    }));
  });

  it("preserves zero in a vote range, toggles vote ordering and clears both bounds", () => {
    const state = useLibraryState();
    state.openSeriesWith({
      query: "", genre: null, minEpisodes: "", maxEpisodes: "", minSeasons: "", maxSeasons: "",
      minVotes: "0", maxVotes: "25000", sortField: "imdb_votes", sortDescending: true,
    });
    expect(state.seriesCatalogFilterActive.value).toBe(true);
    expect(api.getLibrarySeries).toHaveBeenLastCalledWith(expect.objectContaining({
      imdbVotesFrom: 0, imdbVotesTo: 25000, sort: "imdb_votes-desc",
    }));
    state.sortSeriesCatalog("imdb_votes");
    expect(api.getLibrarySeries).toHaveBeenLastCalledWith(expect.objectContaining({ sort: "imdb_votes" }));
    state.clearSeriesCatalogFilters();
    expect(state.seriesCatalogFilterActive.value).toBe(false);
    expect(api.getLibrarySeries).toHaveBeenLastCalledWith(expect.objectContaining({
      imdbVotesFrom: null, imdbVotesTo: null,
    }));
  });

  it("applies and clears multiple series genres independently of the media path", () => {
    const state = useLibraryState();
    state.openSeriesWith({
      query: "", genre: "serie", contentGenre: "Krimi|Drama",
      minEpisodes: "", maxEpisodes: "", minSeasons: "", maxSeasons: "",
      sortField: null, sortDescending: false,
    });
    expect(api.getLibrarySeries).toHaveBeenLastCalledWith(expect.objectContaining({
      genre: "serie", contentGenre: "Krimi|Drama",
    }));
    state.clearSeriesCatalogFilters();
    expect(api.getLibrarySeries).toHaveBeenLastCalledWith(expect.objectContaining({
      genre: null, contentGenre: null,
    }));
  });

  it("sends the content genre filter separately from the media path", async () => {
    const state = useLibraryState();
    state.libraryGenre.value = "krimi";
    state.libraryContentGenre.value = "Drama";

    await state.loadLibrary();

    expect(api.getLibrary).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: "krimi", contentGenre: "Drama" }),
    );
  });
});

  it("dispose clears the prefill interval", async () => {
    vi.mocked(api.startSeriesRatingsPrefill).mockResolvedValue(runningStatus());
    vi.mocked(api.getSeriesRatingsPrefill).mockResolvedValue(runningStatus());

    const state = useLibraryState();
    await state.startSeriesRatingPrefill();
    state.dispose();

    await vi.advanceTimersByTimeAsync(10_000);

    expect(api.getSeriesRatingsPrefill).not.toHaveBeenCalled();
  });
});

describe("useLibraryState library sorting", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getLibrary).mockResolvedValue(libraryResponse([]));
  });

  it("every server-sorted field is in the watcher's list", () => {
    expect(SERVER_SORTED_LIBRARY_FIELDS).toContain("title");
    expect(SERVER_SORTED_LIBRARY_FIELDS).toContain("episode");
  });

  it("each title click issues exactly one library request", async () => {
    const state = useLibraryState();

    // First click: field null -> "title", the watcher loads.
    state.sortLibraryBy("title");
    await nextTick();
    await vi.waitFor(() => expect(api.getLibrary).toHaveBeenCalledTimes(1));

    // Second click: only the direction changes, the click loads itself.
    state.sortLibraryBy("title");
    await nextTick();
    await vi.waitFor(() => expect(api.getLibrary).toHaveBeenCalledTimes(2));

    // Third click: field -> "episode", the watcher loads once.
    state.sortLibraryBy("title");
    await nextTick();
    await vi.waitFor(() => expect(api.getLibrary).toHaveBeenCalledTimes(3));
  });

  it("orders known film vote counts numerically before unknowns without a server sort", () => {
    const state = useLibraryState();
    state.librarySortField.value = "imdb_votes";
    state.libraryResult.value = libraryResponse([
      { name: "A", imdb_votes: null }, { name: "B", imdb_votes: 100 },
      { name: "C", imdb_votes: 2 }, { name: "D", imdb_votes: 0 },
    ]);
    expect(state.visibleLibraryRows.value.map(row => row.name)).toEqual(["D", "C", "B", "A"]);
    state.librarySortDescending.value = true;
    expect(state.visibleLibraryRows.value.map(row => row.name)).toEqual(["B", "C", "D", "A"]);
  });

  it("missing length and year values sort last in both directions", () => {
    const state = useLibraryState();
    state.libraryResult.value = libraryResponse([
      { name: "A", log_status: "current", duration_minutes: 90, year: 2020 },
      { name: "B", log_status: "current", duration_minutes: null, year: null },
      { name: "C", log_status: "current", duration_minutes: 45, year: 1999 },
    ]);

    state.librarySortField.value = "length";
    expect(state.visibleLibraryRows.value.map((row) => row.name)).toEqual(["C", "A", "B"]);
    state.librarySortDescending.value = true;
    expect(state.visibleLibraryRows.value.map((row) => row.name)).toEqual(["A", "C", "B"]);

    state.librarySortField.value = "year";
    state.librarySortDescending.value = false;
    expect(state.visibleLibraryRows.value.map((row) => row.name)).toEqual(["C", "A", "B"]);
    state.librarySortDescending.value = true;
    expect(state.visibleLibraryRows.value.map((row) => row.name)).toEqual(["A", "C", "B"]);
  });

  it("ignores a stale suggestion response that arrives late", async () => {
    vi.useFakeTimers();
    type Suggestions = { series: string[]; titles: string[] };
    const first = Promise.withResolvers<Suggestions>();
    const second = Promise.withResolvers<Suggestions>();
    vi.mocked(api.getLibrarySuggestions)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    const state = useLibraryState();
    state.refreshLibrarySuggestions("Soko");
    await vi.advanceTimersByTimeAsync(600);
    state.refreshLibrarySuggestions("Soko Leipzig");
    await vi.advanceTimersByTimeAsync(600);

    // The slower answer for "Soko" lands first; it may not win.
    first.resolve({ titles: ["Soko Alt"], series: ["Soko Alt"] });
    await Promise.resolve();
    second.resolve({ titles: ["Soko Leipzig"], series: [] });
    await vi.waitFor(() =>
      expect(state.librarySuggestionItems.value).toEqual(["Soko Leipzig"]),
    );
  });

  it("refreshing the guide forces the fetch and reloads the series", async () => {
    vi.mocked(api.refreshSeriesGuide).mockResolvedValue({
      refreshed: true,
      pending: false,
      series: "Alpha",
      key: "alpha",
    });
    vi.mocked(api.getSeriesEpisodes).mockResolvedValue({
      series: "Alpha",
      library_count: 0,
      library: [],
    } as unknown as SeriesResponse);
    const state = useLibraryState();
    state.seriesName.value = "Alpha";

    await state.onRefreshSeriesGuide();

    expect(api.refreshSeriesGuide).toHaveBeenCalledWith("Alpha");
    expect(api.getSeriesEpisodes).toHaveBeenCalled();
    expect(state.seriesGuideRefreshing.value).toBe(false);
  });

  it("a cleared seriesLimit falls back to 100 and keeps the page count finite", () => {
    const state = useLibraryState();
    state.seriesResult.value = {
      library_count: 250,
    } as unknown as SeriesResponse;

    state.seriesLimit.value = 500;
    expect(state.clampedSeriesLimit.value).toBe(500);

    // The field cleared: the list keeps a usable page size.
    state.seriesLimit.value = null as unknown as number;
    expect(state.clampedSeriesLimit.value).toBe(100);
    expect(state.seriesPageCount.value).toBe(3);
    expect(Number.isFinite(state.seriesPageNumber.value)).toBe(true);
  });

  it("computes each row's sort key once per sort", () => {
    const rows = Array.from({ length: 100 }, (_unused, index) => ({
      name: `Film ${index}`,
      log_status: "current",
      resolution: index % 2 ? "1920x1080" : "1280x720",
    }));
    const state = useLibraryState();
    state.libraryResult.value = libraryResponse(rows);

    state.librarySortField.value = "resolution";
    expect(state.visibleLibraryRows.value).toHaveLength(100);
    expect(vi.mocked(formatters.resolutionScore)).toHaveBeenCalledTimes(100);
  });
});

describe("useLibraryState genre prefill", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  it("a failed poll clears running and reports the error", async () => {
    vi.mocked(api.startGenresPrefill).mockResolvedValue(runningStatus());
    vi.mocked(api.getGenresPrefill).mockRejectedValue(new Error("Verbindung weg"));

    const state = useLibraryState();
    await state.startGenrePrefill();
    expect(state.genrePrefill.value?.running).toBe(true);

    await vi.advanceTimersByTimeAsync(5000);

    expect(state.genrePrefill.value?.running).toBe(false);
    expect(state.seriesCatalogError.value).not.toBe("");
    expect(api.getGenresPrefill).toHaveBeenCalledTimes(1);
  });
});
