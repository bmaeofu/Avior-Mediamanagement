import { beforeEach, describe, expect, it, vi } from "vitest";
import { useMarks } from "./useMarks";
import * as api from "../api";

vi.mock("../api", () => ({
  setLibraryMark: vi.fn(),
  setLibraryMarkDetail: vi.fn(),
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
