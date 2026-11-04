import { beforeEach, describe, expect, it } from "vitest";
import { setLocale } from "./i18n";
import { formatServiceTime } from "./time";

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
});
