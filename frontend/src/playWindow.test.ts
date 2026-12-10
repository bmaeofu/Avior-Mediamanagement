import { describe, expect, it } from "vitest";
import { withinPlayWindow } from "./playWindow";

function at(hour: number, minute = 0): Date {
  return new Date(2026, 11, 10, hour, minute);
}

describe("withinPlayWindow", () => {
  it("uses the default 19:00-22:30 window", () => {
    expect(withinPlayWindow(at(18, 59))).toBe(false);
    expect(withinPlayWindow(at(19, 0))).toBe(true);
    expect(withinPlayWindow(at(22, 29))).toBe(true);
    expect(withinPlayWindow(at(22, 30))).toBe(false);
  });

  it("honours a per-user window", () => {
    expect(withinPlayWindow(at(10, 0), "09:00", "11:00")).toBe(true);
    expect(withinPlayWindow(at(11, 0), "09:00", "11:00")).toBe(false);
    expect(withinPlayWindow(at(20, 0), "09:00", "11:00")).toBe(false);
  });

  it("falls back to the default window for a malformed value", () => {
    expect(withinPlayWindow(at(3, 0), "kaputt", "auch kaputt")).toBe(false);
    expect(withinPlayWindow(at(20, 0), "kaputt", "auch kaputt")).toBe(true);
  });

  it("fails open for an inverted window", () => {
    expect(withinPlayWindow(at(3, 0), "22:30", "19:00")).toBe(true);
  });
});
