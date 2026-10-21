import { describe, expect, it } from "vitest";
import { formatServiceTime } from "./time";

describe("service time formatting", () => {
  it("preserves naive DVBMS wall time regardless of browser timezone", () => {
    expect(formatServiceTime("2026-10-21T20:15:00", "America/Los_Angeles")).toBe("21 Oct 2026, 20:15");
  });

  it("converts timezone-aware timestamps into the configured service timezone", () => {
    expect(formatServiceTime("2026-10-21T18:15:00Z", "Europe/Berlin")).toBe("21 Oct 2026, 20:15");
  });
});
