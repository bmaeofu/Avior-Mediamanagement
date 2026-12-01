import { describe, expect, it } from "vitest";
import { pageWindow } from "./pagination";

describe("pageWindow", () => {
  it("returns the selected page and its one-based result range", () => {
    expect(pageWindow(["a", "b", "c", "d", "e"], 1, 2)).toEqual({
      rows: ["c", "d"],
      pageIndex: 1,
      pageCount: 3,
      from: 3,
      to: 4,
    });
  });

  it("clamps the requested page after results shrink and handles an empty list", () => {
    expect(pageWindow(["only"], 9, 10)).toEqual({
      rows: ["only"],
      pageIndex: 0,
      pageCount: 1,
      from: 1,
      to: 1,
    });
    expect(pageWindow([], 9, 10)).toEqual({
      rows: [],
      pageIndex: 0,
      pageCount: 1,
      from: 0,
      to: 0,
    });
  });
});
