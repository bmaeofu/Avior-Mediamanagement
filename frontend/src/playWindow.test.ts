import { describe, expect, it } from "vitest";
import { withinPlayWindow } from "./playWindow";

function at(hour: number, minute = 0): Date {
  // Berlin wall time in December, independent of the test runner's zone.
  return new Date(Date.UTC(2026, 11, 10, hour - 1, minute));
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

  it("keeps a valid bound when only one needs a default", () => {
    expect(withinPlayWindow(at(18), "17:00", null)).toBe(true);
    expect(withinPlayWindow(at(20), "24:00", "20:00")).toBe(false);
  });

  it.each([["22:30", "19:00"], ["09:00", "09:00"]])("resets %s–%s to defaults", (start, end) => {
    expect(withinPlayWindow(at(3), start, end)).toBe(false);
    expect(withinPlayWindow(at(19), start, end)).toBe(true);
    expect(withinPlayWindow(at(22, 30), start, end)).toBe(false);
  });

  it("uses the service zone and its daylight saving offset", () => {
    const summer = new Date("2026-07-10T17:00:00Z");
    expect(withinPlayWindow(summer)).toBe(true);
    expect(withinPlayWindow(summer, "19:00", "22:30", "UTC")).toBe(false);
    expect(withinPlayWindow(summer, "13:00", "14:00", "America/New_York")).toBe(true);
    expect(withinPlayWindow(new Date("2026-01-10T17:00:00Z"))).toBe(false);
  });

  it("includes midnight on the next service day", () => {
    expect(withinPlayWindow(new Date("2026-07-10T22:00:00Z"), "00:00", "00:01")).toBe(true);
  });

  it("does not grant playback for an unsupported service zone", () => {
    expect(withinPlayWindow(at(20), "19:00", "22:30", "Unknown/Zone")).toBe(false);
  });
});
