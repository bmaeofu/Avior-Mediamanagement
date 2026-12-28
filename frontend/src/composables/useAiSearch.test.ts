import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";
import { getLibrary, getLibrarySeries, request, rescanLibrary } from "../api";
import { locale } from "../i18n";
import type { LibraryResponse, TimerRecord } from "../types";
import { useAiSearch } from "./useAiSearch";
import { useAppNotifications } from "./useAppNotifications";
import { useLibraryState } from "./useLibraryState";
import { useTimersState } from "./useTimersState";

vi.mock("../api", () => ({
  request: vi.fn(),
  rescanLibrary: vi.fn(),
  getLibrary: vi.fn(async () => ({ recordings: [], total: 250 })),
  getLibrarySeries: vi.fn(async () => ({ series: [], total: 1 })),
}));
vi.mock("../bootCache", () => ({ saveLibraryCache: vi.fn() }));

afterEach(() => {
  vi.clearAllMocks();
  vi.useRealTimers();
});

describe("AI search", () => {
  it("sets the visible filters and runs one sorted search, without repeating AI for paging or edits", async () => {
    vi.useFakeTimers();
    const library = useLibraryState();
    library.libraryAudio.value = "stereo";
    library.refreshLibrarySuggestions("old title");
    const search = useAiSearch("library", library.openLibraryWith);
    vi.mocked(request).mockResolvedValueOnce({
      filters: { query: "Berlin", minMinutes: "90", sortField: "year", sortDescending: true },
      unsupported: ["subtitles"],
    });
    await search.submit("  Berlin, 90 min  ");
    await nextTick();
    await vi.advanceTimersByTimeAsync(600);
    expect(request).toHaveBeenCalledWith("/api/ai/search", expect.objectContaining({
      method: "POST", body: JSON.stringify({ view: "library", text: "Berlin, 90 min" }),
    }));
    expect(search.unsupported.value).toEqual(["subtitles"]);
    expect(library.libraryAudio.value).toBeNull();
    expect(library.libraryMinMinutes.value).toBe("90");
    expect(getLibrary).toHaveBeenCalledTimes(1);
    expect(getLibrary).toHaveBeenCalledWith(expect.objectContaining({
      q: "Berlin", minMinutes: 90, offset: 0, sort: "year-desc",
    }));
    library.libraryPage(1);
    library.libraryQuery.value = "Hamburg";
    await library.loadLibrary(true);
    expect(getLibrary).toHaveBeenCalledTimes(3);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("does not start a rescan or retry a search with no matching recordings", async () => {
    const library = useLibraryState();
    const search = useAiSearch("library", (preset) => library.openLibraryWith(preset, false));
    vi.mocked(request).mockResolvedValueOnce({ filters: { query: "unknown" }, unsupported: [] });
    vi.mocked(getLibrary).mockResolvedValueOnce({
      recordings: [], total: 0,
    } as unknown as LibraryResponse);
    await search.submit("unknown");
    await nextTick();
    expect(rescanLibrary).not.toHaveBeenCalled();
    expect(getLibrary).toHaveBeenCalledTimes(1);
  });

  it("applies series-specific and personal bounds in the same request", async () => {
    const library = useLibraryState();
    const search = useAiSearch("series", library.openSeriesWith);
    vi.mocked(request).mockResolvedValueOnce({
      filters: { minEpisodes: "8", minOwnRating: "3.5", yearTo: "2020", contentGenre: "Drama" },
      unsupported: [],
    });
    await search.submit("Older dramas");
    expect(library.seriesCatalogUserRatingFrom.value).toBe("3.5");
    expect(getLibrarySeries).toHaveBeenCalledTimes(1);
    expect(getLibrarySeries).toHaveBeenCalledWith(expect.objectContaining({
      minEpisodes: 8, userRatingFrom: 3.5, yearTo: 2020, contentGenre: "Drama",
    }));
  });

  it("replaces external timer criteria in place and keeps chat jumps on managed timers", async () => {
    const timers = useTimersState({
      notifications: useAppNotifications(), config: ref(null), refreshAll: vi.fn(),
    });
    const start = "2026-10-21T20:15:00";
    const stop = "2026-10-21T21:45:00";
    const film: TimerRecord = {
      timer_id: "1", guid: null, channel_id: "1", event_id: null, pdc: null,
      start, stop, epg_start: start, epg_stop: stop, epg_source: "journal",
      title: "Berlin", subtitle: "", year: 2018, channel_name: "ZDF HD",
      source: null, recording: false, movie_key: null, file_name: "", open: true,
      reason: "selected by operator", reason_recorded: true, ownership: "matched", is_series: false,
    };
    const other = { ...film, timer_id: "2", reason: "new matching movie" };
    timers.timers.value = { managed: [], external: [film, other] };
    timers.timerList.value = "external";
    const search = useAiSearch("timers", timers.applyTimerFilters);
    const previousLocale = locale.value;
    try {
      locale.value = "de";
      vi.mocked(request).mockResolvedValueOnce({
        filters: {
          title: "Berlin", channel: "ZDF", type: "films", from: "2026-10-21", to: "2026-10-21",
          minMinutes: "90", maxMinutes: "100", yearFrom: "2018", yearTo: "2020", reason: "Ausgewählt",
        },
        unsupported: [],
      });
      await search.submit("Berlin on ZDF");
      expect(timers.timerList.value).toBe("external");
      expect(timers.timerPageRows.value).toEqual([film]);
      expect(timers.timerFilters.value).toEqual({
        text: "Berlin", channel: "ZDF", from: "2026-10-21", to: "2026-10-21",
        minMinutes: "90", maxMinutes: "100", yearFrom: "2018", yearTo: "2020", reason: "Ausgewählt",
      });
      expect(timers.timerTypeFilter.value).toBe("films");
      timers.timerReasonFilter.value = "matching";
      expect(timers.timerPageRows.value).toEqual([other]);

      timers.timerPage.value = 2;
      vi.mocked(request).mockResolvedValueOnce({ filters: { title: "Berlin" }, unsupported: [] });
      await search.submit("Berlin");
      expect(timers.timerPage.value).toBe(0);
      expect(timers.timerPageRows.value).toEqual([film, other]);
      expect(timers.timerTypeFilter.value).toBe("all");
      expect(timers.timerFilters.value).toEqual({
        text: "Berlin", channel: null, from: "", to: "",
        minMinutes: "", maxMinutes: "", yearFrom: "", yearTo: "", reason: "",
      });
      timers.openWithPreset({ title: "", channel: null, from: "", to: "", type: "all" });
      expect(timers.timerList.value).toBe("managed");
      expect(timers.timerFilterActive.value).toBe(false);
    } finally {
      locale.value = previousLocale;
      timers.dispose();
    }
  });

  it("keeps existing filters for unsupported-only requests and late replies after cancellation", async () => {
    const apply = vi.fn();
    const search = useAiSearch("mediathek", apply);
    vi.mocked(request).mockResolvedValueOnce({ filters: {}, unsupported: ["4K"] });
    await search.submit("4K");
    expect(search.unsupported.value).toEqual(["4K"]);
    const pending = Promise.withResolvers<unknown>();
    vi.mocked(request).mockReturnValueOnce(pending.promise);
    const run = search.submit("Nature");
    await search.submit("Nature");
    search.cancel();
    pending.resolve({ filters: { query: "Nature" }, unsupported: [] });
    await run;
    expect(request).toHaveBeenCalledTimes(2);
    expect(apply).not.toHaveBeenCalled();
  });

  it("passes only iframe filters through without adding library defaults", async () => {
    const apply = vi.fn();
    const search = useAiSearch("movie-db", apply);
    const filters = { schauspieler: "Anna", imdb_min: "7.5" };
    vi.mocked(request).mockResolvedValueOnce({ filters, unsupported: [] });
    await search.submit("Anna, IMDb 7.5+");
    expect(apply).toHaveBeenCalledWith(filters);
  });
});
