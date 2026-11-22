import { describe, expect, it } from "vitest";
import { metadataIndexPresentation } from "./metadataIndexPresentation";

describe("metadata index presentation", () => {
  it("marks metadata-filtered counts partial while indexing continues", () => {
    expect(
      metadataIndexPresentation(
        { processed: 120, total: 600, complete: false },
        false,
      ),
    ).toEqual({
      indexing: true,
      countsPartial: true,
      percent: 20,
      processed: 120,
      total: 600,
    });
  });

  it("keeps exact counts while indexing when the query needs no metadata", () => {
    expect(
      metadataIndexPresentation(
        { processed: 120, total: 600, complete: false },
        true,
      ),
    ).toEqual({
      indexing: true,
      countsPartial: false,
      percent: 20,
      processed: 120,
      total: 600,
    });
  });

  it("removes the progress and partial state when indexing completes", () => {
    expect(
      metadataIndexPresentation(
        { processed: 600, total: 600, complete: true },
        true,
      ),
    ).toEqual({
      indexing: false,
      countsPartial: false,
      percent: 100,
      processed: 600,
      total: 600,
    });
  });
});
