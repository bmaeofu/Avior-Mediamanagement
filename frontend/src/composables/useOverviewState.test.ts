import { describe, expect, it, vi } from "vitest";
import { shallowRef } from "vue";
import { getLibrary } from "../api";
import { useOverviewState } from "./useOverviewState";
import type { LibraryResponse, TimerResponse } from "../types";

vi.mock("../api", () => ({
  getLibrary: vi.fn(),
  getLibraryMetadataProgress: vi.fn(),
  getMediathek: vi.fn(),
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
});
