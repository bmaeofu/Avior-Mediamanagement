import { afterEach, describe, expect, it, vi } from "vitest";
import {
  cancelSeriesEpisodesPrefill,
  getLibrary,
  getLibrarySeries,
  getSeriesEpisodesPrefill,
  saveConfig,
  startSeriesEpisodesPrefill,
} from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("timer service API", () => {
  it("surfaces backend config validation errors to the editor", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "invalid media search path" }), {
        status: 422,
        headers: { "content-type": "application/json" },
      }),
    ));

    await expect(saveConfig("server: {}\n")).rejects.toThrow("invalid media search path");
  });

  it("calls the series episode prefill endpoints with their HTTP methods", async () => {
    const payload = {
      running: false,
      phase: null,
      total: 0,
      done: 0,
      applied: 0,
      skipped: 0,
      failed: 0,
      current_series: null,
      current_episode: null,
      error: null,
      started_at: null,
      finished_at: null,
      cancelled: false,
      pending_afterworks: [],
      provider_notices: [],
    };
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(getSeriesEpisodesPrefill()).resolves.toEqual(payload);
    await expect(startSeriesEpisodesPrefill()).resolves.toEqual(payload);
    await expect(cancelSeriesEpisodesPrefill()).resolves.toEqual(payload);

    expect(fetchMock.mock.calls.map(([path, init]) => [path, init?.method])).toEqual([
      ["/api/library/series/episodes/prefill", undefined],
      ["/api/library/series/episodes/prefill", "POST"],
      ["/api/library/series/episodes/prefill", "DELETE"],
    ]);
  });

  it("serializes the series catalog query and preserves its page metadata", async () => {
    const payload = {
      series: [{ key: "mordenimnorden", name: "Morden im Norden", seasons: 2, episodes: 12 }],
      total: 1,
      returned: 1,
      limit: 10,
      offset: 20,
      sort: "episodes-desc",
      metadata_index: {
        processed: 100,
        total: 100,
        complete: true,
        running: false,
        pending: false,
      },
      total_exact: true,
    };
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(payload), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await getLibrarySeries({
      genre: "crime",
      yearFrom: 2020,
      yearTo: 2024,
      markStatus: "gesehen",
      fromDate: "2026-11-01",
      toDate: "2026-11-30",
      sort: "episodes-desc",
      limit: 10,
      offset: 20,
    });

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/library/series?genre=crime&year_from=2020&year_to=2024&mark_status=gesehen&from_date=2026-11-01&to_date=2026-11-30&sort=episodes-desc&limit=10&offset=20",
      expect.objectContaining({ headers: { Accept: "application/json" } }),
    );
    expect(result).toEqual(payload);
  });

  it("sends the rating range with the library search", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ recordings: [], total: 0 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getLibrary({ minRating: 7, maxRating: 8.5, minVotes: 0, maxVotes: 25000, limit: 50 });

    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toContain("min_rating=7");
    expect(url).toContain("max_rating=8.5");
    expect(url).toContain("min_votes=0");
    expect(url).toContain("max_votes=25000");
  });

  it("sends the account's own rating range", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ recordings: [], total: 0 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getLibrary({ minMarkRating: 4, maxMarkRating: 5 });

    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toContain("min_mark_rating=4");
    expect(url).toContain("max_mark_rating=5");
  });

  it("sends zero-valued day, year and minute bounds", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ recordings: [], total: 0 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getLibrary({ days: 0, yearFrom: 0, yearTo: 0, minMinutes: 0, maxMinutes: 0 });

    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toContain("days=0");
    expect(url).toContain("year_from=0");
    expect(url).toContain("year_to=0");
    expect(url).toContain("min_minutes=0");
    expect(url).toContain("max_minutes=0");
  });

  it("keeps a max rating of zero instead of dropping it", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ recordings: [], total: 0 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getLibrary({ maxRating: 0 });

    expect(String(fetchMock.mock.calls[0][0])).toContain("max_rating=0");
  });
});
