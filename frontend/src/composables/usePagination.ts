import { computed, ref, toValue, watch, type ComputedRef, type MaybeRefOrGetter, type Ref } from "vue";

export interface UsePaginationReturn<T> {
  page: Ref<number>;
  pageSize: Ref<number>;
  total: ComputedRef<number>;
  pageCount: ComputedRef<number>;
  rangeStart: ComputedRef<number>;
  rangeEnd: ComputedRef<number>;
  pageRows: ComputedRef<T[]>;
  canPrev: ComputedRef<boolean>;
  canNext: ComputedRef<boolean>;
  prevPage: () => void;
  nextPage: () => void;
  setPage: (next: number) => void;
  setPageSize: (next: number) => void;
}

export function usePagination<T>(
  rows: MaybeRefOrGetter<readonly T[]>,
  defaultPageSize = 50,
): UsePaginationReturn<T> {
  const page = ref(1);
  const pageSize = ref(defaultPageSize);

  const total = computed(() => toValue(rows).length);
  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / Math.max(1, pageSize.value))));

  // Keep page within valid bounds when filters shrink the list or page size grows.
  watch([total, pageSize], () => {
    if (page.value > pageCount.value) page.value = pageCount.value;
    if (page.value < 1) page.value = 1;
  });

  const rangeStart = computed(() => {
    if (total.value === 0) return 0;
    return (page.value - 1) * pageSize.value + 1;
  });

  const rangeEnd = computed(() => {
    if (total.value === 0) return 0;
    return Math.min(total.value, page.value * pageSize.value);
  });

  const pageRows = computed<T[]>(() => {
    const list = toValue(rows);
    if (!list.length) return [];
    const start = (page.value - 1) * pageSize.value;
    return list.slice(start, start + pageSize.value);
  });

  const canPrev = computed(() => page.value > 1);
  const canNext = computed(() => page.value < pageCount.value);

  function setPage(next: number): void {
    page.value = Math.min(pageCount.value, Math.max(1, Math.floor(next)));
  }

  function prevPage(): void {
    if (canPrev.value) page.value -= 1;
  }

  function nextPage(): void {
    if (canNext.value) page.value += 1;
  }

  function setPageSize(next: number): void {
    const valid = Math.max(1, Math.floor(next));
    pageSize.value = valid;
    page.value = 1;
  }

  return {
    page,
    pageSize,
    total,
    pageCount,
    rangeStart,
    rangeEnd,
    pageRows,
    canPrev,
    canNext,
    prevPage,
    nextPage,
    setPage,
    setPageSize,
  };
}
