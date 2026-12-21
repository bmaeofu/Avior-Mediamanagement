import { beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale } from "./i18n";
import {
  formatServiceTime,
  formatServiceTimeOnly,
  formatServiceTimeShort,
  todayInZone,
} from "./time";

describe("service time formatting", () => {
  beforeEach(() => setLocale("en"));

  it("preserves naive DVBMS wall time regardless of browser timezone", () => {
    expect(formatServiceTime("2026-10-21T20:15:00", "America/Los_Angeles")).toBe("21 Oct 2026, 20:15");
  });

  it("converts timezone-aware timestamps into the configured service timezone", () => {
    expect(formatServiceTime("2026-10-21T18:15:00Z", "Europe/Berlin")).toBe("21 Oct 2026, 20:15");
  });

  it("writes the date in the interface language", () => {
    setLocale("de");
    expect(formatServiceTime("2026-10-21T20:15:00", "Europe/Berlin")).toBe("21. Okt. 2026, 20:15");
  });

  it("formats time-only values and passes invalid strings through", () => {
    expect(formatServiceTimeOnly("2026-10-21T20:15:00", "Europe/Berlin")).toBe("20:15");
    expect(formatServiceTimeOnly("2026-10-21T18:15:00Z", "Europe/Berlin")).toBe("20:15");
    expect(formatServiceTime("not-a-date", "Europe/Berlin")).toBe("not-a-date");
    expect(formatServiceTimeOnly("not-a-date", "Europe/Berlin")).toBe("not-a-date");
  });

  it("drops the year in the compact table date", () => {
    expect(formatServiceTimeShort("2026-10-21T18:15:00Z", "Europe/Berlin")).toBe("21 Oct, 20:15");
    expect(formatServiceTimeShort("not-a-date", "Europe/Berlin")).toBe("not-a-date");
  });

  it("reuses cached Intl.DateTimeFormat instances for identical locale/zone/mode", () => {
    const spy = vi.spyOn(Intl, "DateTimeFormat");
    // Use a distinct timezone unlikely to be cached by earlier tests.
    formatServiceTime("2026-10-21T18:15:00Z", "Asia/Tokyo");
    formatServiceTime("2026-10-22T18:15:00Z", "Asia/Tokyo");
    formatServiceTime("2026-10-23T18:15:00Z", "Asia/Tokyo");
    expect(spy).toHaveBeenCalledTimes(1);
    spy.mockRestore();
  });

it("uses the service timezone for the calendar day", () => {
  const now = new Date("2026-12-08T23:30:00Z");
  expect(todayInZone("Europe/Berlin", now)).toBe("2026-12-09");
  expect(todayInZone("UTC", now)).toBe("2026-12-08");
});
});
