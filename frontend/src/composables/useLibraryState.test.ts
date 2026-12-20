import { beforeEach, describe, expect, it, vi } from "vitest";
import { useLibraryState } from "./useLibraryState";
import * as api from "../api";
import type { SeriesRatingPrefillStatus } from "../types";

vi.mock("../api", () => ({
  getLibrary: vi.fn(),
  getLibraryMetadataProgress: vi.fn(),
  getLibraryMoveTargets: vi.fn(),
  getLibraryMoveUndo: vi.fn(),
  getLibrarySeries: vi.fn(),
  getLibrarySuggestions: vi.fn(),
  fetchSeriesRating: vi.fn(),
  getSeriesRatingSuggestions: vi.fn(),
  getSeriesRatingsPrefill: vi.fn(),
  startSeriesRatingsPrefill: vi.fn(),
  HttpRequestError: class HttpRequestError extends Error {
    status: number;

    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  getSeriesEpisodes: vi.fn(),
  moveLibrary: vi.fn(),
  rescanLibrary: vi.fn(),
  undoLibraryMove: vi.fn(),
}));

vi.mock("../bootCache", () => ({
  loadLibraryCache: vi.fn(),
  saveLibraryCache: vi.fn(),
}));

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
