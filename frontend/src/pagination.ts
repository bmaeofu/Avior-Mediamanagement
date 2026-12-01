export interface PageWindow<T> {
  rows: T[];
  pageIndex: number;
  pageCount: number;
  from: number;
  to: number;
}

export function pageWindow<T>(
  rows: readonly T[],
  requestedPage: number,
  pageSize: number,
): PageWindow<T> {
  const size = Math.max(1, Math.floor(pageSize));
  const pageCount = Math.max(1, Math.ceil(rows.length / size));
  const pageIndex = Math.min(
    Math.max(0, Math.floor(requestedPage)),
    pageCount - 1,
  );
  const start = pageIndex * size;
  const end = Math.min(start + size, rows.length);

  return {
    rows: rows.slice(start, end),
    pageIndex,
    pageCount,
    from: rows.length ? start + 1 : 0,
    to: end,
  };
}
