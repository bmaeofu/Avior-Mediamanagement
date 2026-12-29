import { describe, expect, it, vi } from "vitest";
import { shallowRef } from "vue";
import { getLibrary, getMediathek, getMediathekFilters } from "../api";
import { useOverviewState } from "./useOverviewState";
import type {
  LibraryResponse,
  MediathekFilterOptions,
  MediathekResponse,
  TimerResponse,
} from "../types";

vi.mock("../api", () => ({
  getLibrary: vi.fn(),
  getLibraryMetadataProgress: vi.fn(),
  getMediathek: vi.fn(() =>
    Promise.resolve({ rows: [], total: 0, warnings: [] }),
  ),
  getMediathekFilters: vi.fn(() =>
    Promise.resolve({ genres: [], types: [] }),
  ),
}));

describe("overview genre options", () => {
  it("loads all canonical genres before any search runs", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      content_genre_options: ["Action", "Drama", "Krimi"],
    } as unknown as LibraryResponse);

    const state = useOverviewState({
      timers: shallowRef({} as unknown as TimerResponse),
    });
    await vi.waitFor(() => {
      expect(state.globalContentGenres.value).toEqual([
        "Action",
        "Drama",
        "Krimi",
      ]);
    });
    expect(getLibrary).toHaveBeenCalledWith({ limit: 1 });
  });

  it("searches automatically when only the real Genre filter is set", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [],
      pending: [],
      total: 0,
      content_genre_options: ["Fantasy"],
    } as unknown as LibraryResponse);

    const state = useOverviewState({
      timers: shallowRef({} as unknown as TimerResponse),
    });
    await vi.waitFor(() => {
      expect(getLibrary).toHaveBeenCalledWith({ limit: 1 });
    });
    vi.mocked(getLibrary).mockClear();

    expect(state.globalHasFilters.value).toBe(false);
    state.libraryContentGenre.value = "Fantasy";
    expect(state.globalHasFilters.value).toBe(true);

    state.onGlobalFilter();
    await vi.waitFor(() => {
      expect(getLibrary).toHaveBeenCalledWith(
        expect.objectContaining({ contentGenre: "Fantasy" }),
      );
    });
  });

  it("searches only recordings for a vote-only preset, including zero votes", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [], pending: [], total: 0,
    } as unknown as LibraryResponse);
    vi.mocked(getMediathek).mockClear();
    const state = useOverviewState({ timers: shallowRef({} as TimerResponse) });
    state.openWithPreset({
      query: "", genre: null, from: "", to: "", minMinutes: "", maxMinutes: "", yearFrom: "", yearTo: "",
      minRating: "", maxRating: "", minOwnRating: "", maxOwnRating: "",
      minTmdbRating: "", maxTmdbRating: "", minVotes: "0", maxVotes: "25000",
      sortField: "imdb_votes", sortDescending: true,
    });
    expect(state.librarySearchActive.value).toBe(true);
    expect(state.mediathekFilterActive.value).toBe(false);
    await vi.waitFor(() => {
      expect(getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
        minVotes: 0, maxVotes: 25000, pending: true, sort: "imdb_votes-desc",
      }));
    });
    expect(getMediathek).not.toHaveBeenCalled();
    state.clearGlobalFilters();
    expect(state.globalHasFilters.value).toBe(false);
  });

  it("forwards Overview filters to the Mediathek section", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [],
      pending: [],
      total: 0,
      content_genre_options: ["Krimi"],
    } as unknown as LibraryResponse);
    vi.mocked(getMediathekFilters).mockResolvedValue({
      genres: ["Krimi"],
      types: ["Spielfilm"],
    } as MediathekFilterOptions);
    vi.mocked(getMediathek).mockResolvedValue({
      rows: [],
      total: 0,
      returned: 0,
      warnings: [],
      sort: "recorded-desc",
      limit: 100,
      offset: 0,
    } as MediathekResponse);

    const state = useOverviewState({
      timers: shallowRef({} as unknown as TimerResponse),
    });
    await vi.waitFor(() => {
      expect(getMediathekFilters).toHaveBeenCalled();
    });

    state.libraryContentGenre.value = "Krimi";
    state.globalMediathekType.value = "Spielfilm";
    state.globalFrom.value = "2026-12-01";
    state.globalTo.value = "2026-12-31";
    state.globalMinRating.value = "7";
    expect(state.mediathekFilterActive.value).toBe(true);
    expect(state.librarySearchActive.value).toBe(true);

    state.onGlobalFilter();
    await vi.waitFor(() => {
      expect(getMediathek).toHaveBeenCalledWith(
        expect.objectContaining({
          q: "",
          genre: "Krimi",
          type: "Spielfilm",
          fromDate: "2026-12-01",
          toDate: "2026-12-31",
          minRating: 7,
        }),
      );
    });
    expect(getLibrary).toHaveBeenCalledWith(
      expect.objectContaining({ contentGenre: "Krimi" }),
    );
  });

  it("keeps a library-only genre in the genre group for server-side type mapping", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [],
      pending: [],
      total: 0,
      content_genre_options: ["Musik"],
    } as unknown as LibraryResponse);

    const state = useOverviewState({
      timers: shallowRef({} as unknown as TimerResponse),
    });
    state.libraryContentGenre.value = "Musik";
    expect(state.mediathekFilterActive.value).toBe(true);
    state.onGlobalFilter();
    await vi.waitFor(() => {
      expect(getMediathek).toHaveBeenCalledWith(
        expect.objectContaining({ genre: "Musik", type: null }),
      );
    });
  });

  it("keeps mixed genre alternatives together alongside explicit types in both searches", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [], pending: [], total: 0,
    } as unknown as LibraryResponse);
    vi.mocked(getMediathek).mockClear();
    const state = useOverviewState({ timers: shallowRef({} as TimerResponse) });
    state.openWithPreset({
      query: "", genre: "krimi", contentGenre: "Krimi|Musik", programType: "Spielfilm|Fernsehfilm",
      from: "", to: "", minMinutes: "", maxMinutes: "", yearFrom: "", yearTo: "",
      minRating: "", maxRating: "", minOwnRating: "", maxOwnRating: "",
      minTmdbRating: "", maxTmdbRating: "", sortField: null, sortDescending: false,
    });
    await vi.waitFor(() => {
      expect(getMediathek).toHaveBeenLastCalledWith(expect.objectContaining({
        genre: "Krimi|Musik", type: "Spielfilm|Fernsehfilm",
      }));
    });
    expect(getLibrary).toHaveBeenLastCalledWith(expect.objectContaining({
      genre: "krimi", contentGenre: "Krimi|Musik", programType: "Spielfilm|Fernsehfilm",
    }));
    state.clearGlobalFilters();
    expect(state.globalHasFilters.value).toBe(false);
    expect(state.mediathekFilterActive.value).toBe(false);
  });

  it("filters both the library and the Mediathek when the type filter is set", async () => {
    vi.mocked(getLibrary).mockResolvedValue({
      recordings: [],
      pending: [],
      total: 0,
      content_genre_options: ["Krimi"],
      program_types_options: ["Spielfilm", "Dokumentation"],
    } as unknown as LibraryResponse);
    vi.mocked(getMediathek).mockResolvedValue({
      rows: [],
      total: 0,
      returned: 0,
      warnings: [],
      sort: "recorded-desc",
      limit: 100,
      offset: 0,
    } as MediathekResponse);

    const state = useOverviewState({
      timers: shallowRef({} as unknown as TimerResponse),
    });
    state.globalMediathekType.value = "Spielfilm";
    expect(state.mediathekFilterActive.value).toBe(true);
    expect(state.librarySearchActive.value).toBe(true);
    expect(state.globalHasFilters.value).toBe(true);
    state.onGlobalFilter();
    await vi.waitFor(() => {
      expect(getLibrary).toHaveBeenCalledWith(
        expect.objectContaining({ programType: "Spielfilm" }),
      );
      expect(getMediathek).toHaveBeenCalledWith(
        expect.objectContaining({ type: "Spielfilm" }),
      );
    });
  });
});
