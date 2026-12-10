import type { MetadataIndexProgress } from "./types";

export interface MetadataIndexPresentation {
  indexing: boolean;
  pending: boolean;
  countsPartial: boolean;
  percent: number;
  processed: number;
  total: number;
  warming: boolean;
  warmPercent: number;
  warmProcessed: number;
  warmTotal: number;
}

export function metadataIndexPresentation(
  progress: MetadataIndexProgress | undefined,
  totalExact: boolean | undefined,
): MetadataIndexPresentation {
  const processed = progress?.processed ?? 0;
  const total = progress?.total ?? 0;
  const warmProcessed = progress?.warm_processed ?? 0;
  const warmTotal = progress?.warm_total ?? 0;
  return {
    indexing: progress?.running ?? false,
    pending: progress?.pending ?? false,
    countsPartial: totalExact === false,
    percent: total > 0 ? Math.min(100, Math.round((processed / total) * 100)) : 0,
    processed,
    total,
    warming: (progress?.running ?? false) && warmTotal > 0 && warmProcessed < warmTotal,
    warmPercent: warmTotal > 0 ? Math.min(100, Math.round((warmProcessed / warmTotal) * 100)) : 0,
    warmProcessed,
    warmTotal,
  };
}
