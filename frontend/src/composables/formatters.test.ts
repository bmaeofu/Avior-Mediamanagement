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
  it("filters Spielfilm by the server-classified programme kind", () => {
    expect(matchesTypeFilter(true, "spielfilm", true)).toBe(true);
    expect(matchesTypeFilter(false, "spielfilm", false)).toBe(false);
    expect(matchesTypeFilter(false, "films", false)).toBe(true);
    expect(matchesTypeFilter(true, "series", true)).toBe(true);
  });
});
