import { describe, expect, it } from "vitest";
import { canonicalGenreFromBucket, matchesTypeFilter } from "./formatters";

describe("canonicalGenreFromBucket", () => {
  it("maps only sidecar buckets that have a canonical genre", () => {
    expect(canonicalGenreFromBucket("doku")).toBe("Dokumentarfilm");
    expect(canonicalGenreFromBucket("Krimi")).toBe("Krimi");
    expect(canonicalGenreFromBucket("musik")).toBe("Musik");
    expect(canonicalGenreFromBucket("unterhaltung")).toBe("Unterhaltung");
    expect(canonicalGenreFromBucket("spielfilm")).toBeNull();
    expect(canonicalGenreFromBucket("serie")).toBeNull();
    expect(canonicalGenreFromBucket(null)).toBeNull();
  });
});

describe("matchesTypeFilter", () => {
  it("accepts either selected type without including other films", () => {
    expect(matchesTypeFilter(true, "series|spielfilm", false)).toBe(true);
    expect(matchesTypeFilter(false, "series|spielfilm", true)).toBe(true);
    expect(matchesTypeFilter(false, "series|spielfilm", false)).toBe(false);
    expect(matchesTypeFilter(true, "films|spielfilm", false)).toBe(false);
    expect(matchesTypeFilter(true, "films|spielfilm", true)).toBe(true);
  });

  it("shows all programmes after clearing the type selection", () => {
    expect(matchesTypeFilter(true, "all")).toBe(true);
    expect(matchesTypeFilter(false, "all")).toBe(true);
  });

  it("filters Spielfilm by the server-classified programme kind", () => {
    expect(matchesTypeFilter(true, "spielfilm", true)).toBe(true);
    expect(matchesTypeFilter(false, "spielfilm", false)).toBe(false);
    expect(matchesTypeFilter(false, "films", false)).toBe(true);
    expect(matchesTypeFilter(true, "series", true)).toBe(true);
  });
});
