import { describe, expect, it } from "vitest";
import { canonicalGenreFromBucket } from "./formatters";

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
