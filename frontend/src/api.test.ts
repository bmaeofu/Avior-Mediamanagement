import { afterEach, describe, expect, it, vi } from "vitest";
import { getLibrarySeries, saveConfig } from "./api";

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
});
