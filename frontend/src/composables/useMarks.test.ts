import { beforeEach, describe, expect, it, vi } from "vitest";
import { useMarks } from "./useMarks";
import * as api from "../api";

vi.mock("../api", () => ({
  setLibraryMark: vi.fn(),
  setLibraryMarkDetail: vi.fn(),
  setLibraryMarkScope: vi.fn(),
  getLibraryMarkDetail: vi.fn(),
  deleteLibraryMark: vi.fn(),
}));

function deferred<T>() {
  const { promise, resolve, reject } = Promise.withResolvers<T>();
  return { promise, resolve, reject };
}

describe("useMarks toggleLibraryMark", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("out-of-order responses keep the latest optimistic state", async () => {
    const row = { path: "/media/tv/Alpha.mkv", mark_key: "name:alpha" };
    const first = deferred<{ key: string; watched: boolean; wanted: boolean }>();
    const second = deferred<{ key: string; watched: boolean; wanted: boolean }>();
    vi.mocked(api.setLibraryMark)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    const state = useMarks();
    const toggleOne = state.toggleLibraryMark(row, "watched");
    // The second toggle flips it back before the first answered.
    const toggleTwo = state.toggleLibraryMark(row, "watched");
    expect(state.marksFor(row.mark_key).watched).toBe(false);

    // The older request answers first: it must not mark it watched.
    first.resolve({ key: row.mark_key, watched: true, wanted: false });
    await toggleOne;
    expect(state.marksFor(row.mark_key).watched).toBe(false);

    second.resolve({ key: row.mark_key, watched: false, wanted: false });
    await toggleTwo;
    expect(state.marksFor(row.mark_key).watched).toBe(false);
  });

  it("saveScopeEditor reports the scope save and calls onScopeSaved once", async () => {
    vi.mocked(api.setLibraryMarkScope).mockResolvedValue({ updated: 6, episodes: 6 });
    const saved: number[] = [];
    const state = useMarks({ onScopeSaved: () => saved.push(1) });

    state.openScopeEditor({ series: "Wilder", season: 2, label: "Wilder S2" });
    state.scopeEditor.value!.rating = 5;
    state.scopeEditor.value!.status = "gesehen";

    await expect(state.saveScopeEditor()).resolves.toBe(true);
    expect(api.setLibraryMarkScope).toHaveBeenCalledWith(
      "season",
      "Wilder",
      2,
      { rating: 5, status: "gesehen", status_at: null },
    );
    expect(saved).toHaveLength(1);
    expect(state.scopeEditor.value).toBeNull();
  });

  it("a failed scope save reports false and never calls onScopeSaved", async () => {
    vi.mocked(api.setLibraryMarkScope).mockRejectedValue(new Error("Konflikt"));
    const saved: number[] = [];
    const state = useMarks({ onScopeSaved: () => saved.push(1) });

    state.openScopeEditor({ series: "Wilder", season: null, label: "Wilder" });

    await expect(state.saveScopeEditor()).resolves.toBe(false);
    expect(saved).toHaveLength(0);
    expect(state.scopeEditor.value?.error).not.toBe("");
  });

  it("a failed older toggle does not roll back a newer one", async () => {
    const row = { path: "/media/tv/Beta.mkv", mark_key: "name:beta" };
    const first = deferred<{ key: string; watched: boolean; wanted: boolean }>();
    const second = deferred<{ key: string; watched: boolean; wanted: boolean }>();
    vi.mocked(api.setLibraryMark)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);

    const errors: string[] = [];
    const state = useMarks({ onError: (message) => errors.push(message) });
    const toggleOne = state.toggleLibraryMark(row, "watched");
    const toggleTwo = state.toggleLibraryMark(row, "watched");
    expect(state.marksFor(row.mark_key).watched).toBe(false);

    first.reject(new Error("Server weg"));
    await toggleOne;
    // The newer toggle still owns the row: no rollback to watched.
    expect(state.marksFor(row.mark_key).watched).toBe(false);
    expect(errors).toHaveLength(1);

    second.resolve({ key: row.mark_key, watched: false, wanted: false });
    await toggleTwo;
    expect(state.marksFor(row.mark_key).watched).toBe(false);
  });
});
