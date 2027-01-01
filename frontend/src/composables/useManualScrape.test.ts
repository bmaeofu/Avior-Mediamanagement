import { afterEach, describe, expect, it, vi } from "vitest";
import { useManualScrape } from "./useManualScrape";
import { useTableSort } from "./useTableSort";
import type { ScrapeCandidate } from "../types";

const movie: ScrapeCandidate = {
  id: "film", kind: "movie", title: "A", original_title: null, year: 2020, runtime: 91,
  plot: null, cast: [], countries: [], tmdb_id: 3, imdb_id: null, series_title: null,
  season: null, episode: null, seasons: [], score: 9, plot_sim_score: 0.82, fit: null, reason: null,
};
const preview = {
  session: "s", path: "a.mkv", running: false, stage: "done", view: "titles", candidates: [movie],
  warnings: [], source: "none", source_year: null, has_more: false, has_unassessed: false,
};
const response = (data: unknown) => new Response(JSON.stringify(data));
function setup(rows = [movie]) {
  const fetch = vi.fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(response({ session: "s" }))
    .mockResolvedValueOnce(response({ ...preview, candidates: rows }));
  vi.stubGlobal("fetch", fetch);
  const poll = vi.fn();
  const applied = vi.fn();
  const dialog = useManualScrape(poll, applied);
  return { dialog, fetch, poll, applied };
}
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("ManualScrapeDialog", () => {
  it("sorts equal scores by fit, sorts numbers both ways and keeps missing values last", async () => {
    const { dialog } = setup([movie, { ...movie, id: "b", score: null, plot_sim_score: null },
      { ...movie, id: "c", fit: 0, plot_sim_score: 0 }, { ...movie, id: "d", score: 10, plot_sim_score: 0.95 }]);
    await dialog.open(["a.mkv"]);
    const sort = useTableSort(() => dialog.rows, { columns: () => dialog.columns, initialKey: "score", initialDesc: true });
    const order = () => sort.sortedRows.value.map(row => row.id);
    expect(order()).toEqual(["d", "c", "film", "b"]);
    sort.toggleSort("score");
    expect(order().at(-1)).toBe("b");
    expect(order()[2]).toBe("d");
    expect(dialog.canApply).toBe(false);
    expect(dialog.columns.some(column => column.key === "plot_sim_score" && column.numeric)).toBe(true);
    sort.toggleSort("plot_sim_score");
    expect(order()).toEqual(["c", "film", "d", "b"]);
    sort.toggleSort("plot_sim_score");
    expect(order()).toEqual(["d", "film", "c", "b"]);
  });

  it("suggests the matching episode from the recording title and selects it", async () => {
    const series: ScrapeCandidate = { ...movie, kind: "series", id: "show", seasons: [1, 2] };
    const episode: ScrapeCandidate = {
      ...movie, kind: "episode", id: "ep", series_title: "Show", season: 2, episode: 3,
    };
    const { dialog, fetch } = setup([series]);
    await dialog.open(["a.mkv"]);
    fetch.mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({
        ...preview, view: "episodes", candidates: [episode], suggested_id: "ep",
      }));
    await dialog.select(series);
    expect(JSON.parse(String(fetch.mock.calls[2][1]?.body))).toEqual({
      op: "suggest", path: "a.mkv", session: "s", series_id: "show",
    });
    expect(dialog.suggestion?.id).toBe("ep");
    expect(dialog.selectedRow?.id).toBe("ep");
    expect(dialog.canApply).toBe(true);
    fetch.mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({
        ...preview, view: "episodes", candidates: [episode], suggested_id: null,
      }));
    await dialog.episodes(1);
    expect(JSON.parse(String(fetch.mock.calls[4][1]?.body))).toEqual({
      op: "episodes", path: "a.mkv", session: "s", season: 1, series_id: "show",
    });
    expect(dialog.suggestion).toBeNull();
    expect(dialog.selectedRow).toBeNull();
    fetch.mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({ ...preview, candidates: [movie], suggested_id: null }));
    await dialog.request("titles");
    expect(dialog.rows[0].id).toBe("film");
    expect(dialog.selectedRow).toBeNull();
  });

  it("does not write series and requests only the chosen season when no suggestion matches", async () => {
    const series: ScrapeCandidate = { ...movie, kind: "series", id: "show", seasons: [0, 1] };
    const { dialog, fetch } = setup([series]);
    await dialog.open(["a.mkv"]);
    fetch.mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({ ...preview, candidates: [series], suggested_id: null }));
    await dialog.select(series);
    expect(dialog.canApply).toBe(false);
    expect(dialog.suggestion).toBeNull();
    fetch.mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({ ...preview, view: "episodes", candidates: [], suggested_id: null }))
      .mockResolvedValueOnce(response({ session: "s" })).mockResolvedValueOnce(response(preview));
    await dialog.episodes(0);
    expect(JSON.parse(String(fetch.mock.calls[4][1]?.body))).toEqual({
      op: "episodes", path: "a.mkv", session: "s", season: 0, series_id: "show",
    });
    expect(dialog.selectedRow).toBeNull();
    expect(dialog.series?.id).toBe("show");
    await dialog.request("titles");
    expect(dialog.rows[0].id).toBe("film");
    expect(dialog.selectedRow).toBeNull();
  });

  it("discards a late preview, releases it and keeps a fixed queue when skipping", async () => {
    const { dialog, fetch, applied } = setup();
    const { promise, resolve: finish } = Promise.withResolvers<Response>();
    fetch.mockReset().mockResolvedValueOnce(response({ session: "old" }))
      .mockReturnValueOnce(promise)
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(response({ session: "new" }))
      .mockResolvedValueOnce(response({ ...preview, path: "b.mkv", session: "new", candidates: [] }));
    const queue = ["a.mkv", "b.mkv"];
    const first = dialog.open(queue);
    queue.pop();
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    await dialog.skip();
    finish(response({ ...preview, session: "old" }));
    await first;
    expect(fetch.mock.calls[2][0]).toMatch(/candidates\/old$/);
    expect(fetch.mock.calls[2][1]?.method).toBe("DELETE");
    expect(dialog.path).toBe("b.mkv");
    expect(dialog.rows).toEqual([]);
    expect(applied).not.toHaveBeenCalled();
  });

  it("stops polling an in-progress search on close", async () => {
    vi.useFakeTimers();
    const { dialog, fetch } = setup();
    fetch.mockReset().mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({ ...preview, running: true, stage: "chat" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    await dialog.open(["a.mkv"]);
    dialog.select(movie);
    expect(dialog.canApply).toBe(false);
    dialog.close();
    await vi.advanceTimersByTimeAsync(5000);
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[2][1]?.method).toBe("DELETE");
    expect(dialog.path).toBeUndefined();
  });

  it("keeps a weaker selected identity when loading more results and assessing another batch", async () => {
    const { dialog, fetch } = setup();
    await dialog.open(["a.mkv"]);
    dialog.select(movie);
    for (const op of ["more", "assess"] as const) {
      fetch.mockResolvedValueOnce(response({ session: "s" }))
        .mockResolvedValueOnce(response({ ...preview, candidates: [
          { ...movie, id: "better", score: 99 }, { ...movie, fit: op === "assess" ? 13 : null },
        ] }));
      await dialog.request(op);
      expect(dialog.selectedRow?.id).toBe("film");
      expect(dialog.canApply).toBe(true);
    }
    expect(dialog.selectedRow?.fit).toBe(13);
  });

  it("refuses a response for a different session even if the recording path matches", async () => {
    const { dialog, fetch } = setup();
    fetch.mockReset().mockResolvedValueOnce(response({ session: "s" }))
      .mockResolvedValueOnce(response({ ...preview, session: "wrong" }));
    await dialog.open(["a.mkv"]);
    expect(dialog.error).toBeTruthy();
    expect(dialog.rows).toEqual([]);
  });

  it("submits once despite double click and a lost start response, then advances only on matching status", async () => {
    const { dialog, fetch, poll, applied } = setup();
    await dialog.open(["a.mkv", "b.mkv"]);
    dialog.select(movie);
    dialog.confirming = true;
    fetch.mockRejectedValueOnce(new TypeError("offline"));
    await Promise.all([dialog.apply(), dialog.apply(), dialog.skip()]);
    expect(fetch).toHaveBeenCalledTimes(3);
    const init = fetch.mock.calls[2][1];
    const job_id = new Headers(init?.headers).get("X-Job-Id");
    expect(job_id).toMatch(/^[a-f0-9]{32}$/);
    expect(JSON.parse(String(init?.body))).toEqual({ path: "a.mkv", session: "s", candidate_id: "film" });
    expect(poll).toHaveBeenCalledOnce();
    expect(dialog.path).toBe("a.mkv");
    fetch.mockResolvedValueOnce(response({ session: "next" }))
      .mockResolvedValueOnce(response({ ...preview, path: "b.mkv", session: "next" }));
    await dialog.finish({ job_id, ok: 1, results: [{ path: "a.mkv", ok: true }], error: null });
    expect(applied).toHaveBeenCalledWith("a.mkv", null);
    expect(dialog.path).toBe("b.mkv");
    expect(dialog.canApply).toBe(false);
  });

  it.each(["wrong job", "wrong path", "failed"])('never advances on %s', async mode => {
    const { dialog, fetch, applied } = setup();
    await dialog.open(["a.mkv", "b.mkv"]);
    dialog.select(movie);
    dialog.confirming = true;
    fetch.mockImplementationOnce(async (_, init) => response({ job_id: new Headers(init?.headers).get("X-Job-Id") }));
    await dialog.apply();
    await dialog.finish({ job_id: mode === "wrong job" ? "old" : dialog.pending!.id, ok: mode === "failed" ? 0 : 1,
      results: [{ path: mode === "wrong path" ? "x.mkv" : "a.mkv", ok: mode !== "failed" }], error: null });
    expect(applied).not.toHaveBeenCalled();
    expect(dialog.path).toBe("a.mkv");
    expect(dialog.error).toBeTruthy();
    expect(dialog.canApply).toBe(false);
  });
});
