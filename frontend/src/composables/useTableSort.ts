import { computed, ref, toValue, type ComputedRef, type MaybeRefOrGetter, type Ref } from "vue";

export type SortValue =
  | string
  | number
  | boolean
  | Date
  | null
  | undefined
  | readonly SortValue[];

export interface SortColumnSpec<T> {
  key: string;
  sortable?: boolean;
  sortBy?: (row: T) => SortValue;
  defaultDesc?: boolean;
  /** Optional cycle of sort keys when clicking this column repeatedly (e.g. ["title", "episode"]). */
  cycleKeys?: string[];
}

export interface UseTableSortOptions<T> {
  columns: MaybeRefOrGetter<readonly SortColumnSpec<T>[]>;
  initialKey?: string;
  initialDesc?: boolean;
  /** When true, `sortedRows` does not re-order rows client-side (server handles ordering). */
  serverSort?: MaybeRefOrGetter<boolean>;
  /** Controlled external sort key (for server-side or externally managed sort). */
  controlledKey?: MaybeRefOrGetter<string | undefined>;
  /** Controlled external sort direction. */
  controlledDesc?: MaybeRefOrGetter<boolean | undefined>;
  /** Optional callback fired whenever `toggleSort` changes key or direction. */
  onSortChange?: (key: string, desc: boolean) => void;
}

export interface UseTableSortReturn<T> {
  sortKey: ComputedRef<string>;
  sortDesc: ComputedRef<boolean>;
  sortedRows: ComputedRef<T[]>;
  toggleSort: (key: string) => void;
  setSort: (key: string, desc: boolean) => void;
  isColumnActive: (col: SortColumnSpec<T>) => boolean;
  ariaSortFor: (col: SortColumnSpec<T>) => "ascending" | "descending" | "none" | undefined;
}

export function isMissingSortValue(value: SortValue): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === "number") return Number.isNaN(value);
  if (typeof value === "string") return value.trim() === "";
  if (value instanceof Date) return Number.isNaN(value.getTime());
  return false;
}

/**
 * Compares two sort values according to AGENTS.md:
 * - Missing values (null, undefined, "", NaN, invalid Date) always sort last
 *   in ascending order (and stay last in descending order so blanks never
 *   crowd the top of a sorted table).
 * - Numbers sort numerically.
 * - Dates sort chronologically.
 * - Booleans sort false < true.
 * - Text sorts case-insensitively.
 */
export function compareSortValues(a: SortValue, b: SortValue, desc = false): number {
  const aMissing = isMissingSortValue(a);
  const bMissing = isMissingSortValue(b);
  if (aMissing && bMissing) return 0;
  if (aMissing) return 1;
  if (bMissing) return -1;

  if (Array.isArray(a) && Array.isArray(b)) {
    const length = Math.max(a.length, b.length);
    for (let index = 0; index < length; index += 1) {
      const cmp = compareSortValues(a[index], b[index], desc);
      if (cmp !== 0) return cmp;
    }
    return 0;
  }

  let cmp = 0;
  if (typeof a === "number" && typeof b === "number") {
    cmp = a - b;
  } else if (a instanceof Date && b instanceof Date) {
    cmp = a.getTime() - b.getTime();
  } else if (typeof a === "boolean" && typeof b === "boolean") {
    cmp = Number(a) - Number(b);
  } else {
    cmp = String(a).localeCompare(String(b), undefined, {
      sensitivity: "base",
      numeric: false,
    });
  }

  return desc ? -cmp : cmp;
}

function defaultAccessor<T>(row: T, key: string): SortValue {
  if (row && typeof row === "object" && key in (row as Record<string, unknown>)) {
    const val = (row as Record<string, unknown>)[key];
    if (
      val === null ||
      val === undefined ||
      typeof val === "string" ||
      typeof val === "number" ||
      typeof val === "boolean" ||
      val instanceof Date
    ) {
      return val;
    }
    return String(val);
  }
  return undefined;
}

export function useTableSort<T>(
  rows: MaybeRefOrGetter<readonly T[]>,
  options: UseTableSortOptions<T>,
): UseTableSortReturn<T> {
  const internalKey: Ref<string> = ref(options.initialKey ?? "");
  const internalDesc: Ref<boolean> = ref(options.initialDesc ?? false);

  const sortKey = computed(() => {
    const ext = options.controlledKey !== undefined ? toValue(options.controlledKey) : undefined;
    return ext !== undefined ? ext : internalKey.value;
  });

  const sortDesc = computed(() => {
    const ext = options.controlledDesc !== undefined ? toValue(options.controlledDesc) : undefined;
    return ext !== undefined ? ext : internalDesc.value;
  });

  function findColumn(key: string): SortColumnSpec<T> | undefined {
    const cols = toValue(options.columns);
    return cols.find((c) => c.key === key || c.cycleKeys?.includes(key));
  }

  function setSort(key: string, desc: boolean): void {
    internalKey.value = key;
    internalDesc.value = desc;
    options.onSortChange?.(key, desc);
  }

  function toggleSort(key: string): void {
    const col = findColumn(key);
    if (col && col.sortable === false) return;

    const currentKey = sortKey.value;
    const currentDesc = sortDesc.value;

    if (col?.cycleKeys && col.cycleKeys.length > 1) {
      const cycle = col.cycleKeys;
      const idx = cycle.indexOf(currentKey);
      if (idx === -1) {
        setSort(cycle[0], col.defaultDesc ?? false);
        return;
      }
      if (!currentDesc) {
        setSort(currentKey, true);
        return;
      }
      const nextIdx = (idx + 1) % cycle.length;
      setSort(cycle[nextIdx], false);
      return;
    }

    if (currentKey === key) {
      setSort(key, !currentDesc);
    } else {
      setSort(key, col?.defaultDesc ?? false);
    }
  }

  function isColumnActive(col: SortColumnSpec<T>): boolean {
    if (col.sortable === false) return false;
    if (col.cycleKeys?.length) return col.cycleKeys.includes(sortKey.value);
    return sortKey.value === col.key;
  }

  function ariaSortFor(col: SortColumnSpec<T>): "ascending" | "descending" | "none" | undefined {
    if (col.sortable === false) return undefined;
    if (!isColumnActive(col)) return "none";
    return sortDesc.value ? "descending" : "ascending";
  }

  const sortedRows = computed<T[]>(() => {
    const list = toValue(rows);
    if (!list.length) return [];
    if (toValue(options.serverSort)) return [...list];

    const key = sortKey.value;
    if (!key) return [...list];

    const cols = toValue(options.columns);
    const directCol = cols.find((c) => c.key === key);
    const accessor = directCol?.sortBy ?? ((row: T) => defaultAccessor(row, key));
    const desc = sortDesc.value;

    // Schwartzian transform: evaluate accessor once per row, preserve original
    // index for deterministic tie-breaking.
    const decorated = list.map((row, index) => ({
      row,
      index,
      value: accessor(row),
    }));
    decorated.sort((a, b) => {
      const cmp = compareSortValues(a.value, b.value, desc);
      return cmp !== 0 ? cmp : a.index - b.index;
    });
    return decorated.map((item) => item.row);
  });

  return {
    sortKey,
    sortDesc,
    sortedRows,
    toggleSort,
    setSort,
    isColumnActive,
    ariaSortFor,
  };
}
