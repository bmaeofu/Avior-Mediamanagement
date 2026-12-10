import { describe, expect, it } from "vitest";
import { metadataIndexPresentation } from "./metadataIndexPresentation";

describe("metadata index presentation", () => {
  it("marks metadata-filtered counts partial while indexing continues", () => {
    expect(
      metadataIndexPresentation(
        { processed: 120, total: 600, complete: false, running: true, pending: false },
        false,
      ),
    ).toEqual({
      indexing: true,
      pending: false,
      countsPartial: true,
      percent: 20,
      processed: 120,
      total: 600,
      warming: false,
      warmPercent: 0,
      warmProcessed: 0,
      warmTotal: 0,
    });
  });

  it("keeps exact counts while indexing when the query needs no metadata", () => {
    expect(
      metadataIndexPresentation(
        { processed: 120, total: 600, complete: false, running: true, pending: false },
        true,
      ),
    ).toEqual({
      indexing: true,
      pending: false,
      countsPartial: false,
      percent: 20,
      processed: 120,
      total: 600,
      warming: false,
      warmPercent: 0,
      warmProcessed: 0,
      warmTotal: 0,
    });
  });

  it("shows pending metadata without an active progress bar", () => {
    expect(
      metadataIndexPresentation(
        { processed: 120, total: 600, complete: false, running: false, pending: true },
        false,
      ),
    ).toEqual({
      indexing: false,
      pending: true,
      countsPartial: true,
      percent: 20,
      processed: 120,
      total: 600,
      warming: false,
      warmPercent: 0,
      warmProcessed: 0,
      warmTotal: 0,
    });
  });

  it("removes the progress and partial state when indexing completes", () => {
    expect(
      metadataIndexPresentation(
        { processed: 600, total: 600, complete: true, running: false, pending: false },
        true,
      ),
    ).toEqual({
      indexing: false,
      pending: false,
      countsPartial: false,
      percent: 100,
      processed: 600,
      total: 600,
      warming: false,
      warmPercent: 0,
      warmProcessed: 0,
      warmTotal: 0,
    });
  });

  it("reports the one-time sidecar cache warm pass separately", () => {
    expect(
      metadataIndexPresentation(
        {
          processed: 600,
          total: 600,
          complete: true,
          running: true,
          pending: false,
          warm_processed: 150,
          warm_total: 600,
          sidecar_cache_warmed: false,
        },
        true,
      ),
    ).toEqual({
      indexing: true,
      pending: false,
      countsPartial: false,
      percent: 100,
      processed: 600,
      total: 600,
      warming: true,
      warmPercent: 25,
      warmProcessed: 150,
      warmTotal: 600,
    });
  });
});
