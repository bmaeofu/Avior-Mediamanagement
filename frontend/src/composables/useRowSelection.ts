import { computed, ref, type ComputedRef, type Ref } from "vue";

export interface RowSelection<T> {
  selectedKey: Ref<string | null>;
  selectedRow: ComputedRef<T | null>;
  select: (row: T) => void;
  toggle: (row: T) => void;
  clear: () => void;
}

/**
 * Single-row selection backed by a stable string key. Resolving `selectedRow`
 * against the live `rows()` list ensures that a row disappearing after a filter,
 * sort, refresh, or page change immediately clears the active selection.
 */
export function useRowSelection<T>(
  rows: () => readonly T[],
  keyOf: (row: T) => string,
): RowSelection<T> {
  const selectedKey = ref<string | null>(null);

  const selectedRow = computed<T | null>(() => {
    const key = selectedKey.value;
    if (key === null) return null;
    return rows().find((row) => keyOf(row) === key) ?? null;
  });

  function select(row: T): void {
    selectedKey.value = keyOf(row);
  }

  function toggle(row: T): void {
    const key = keyOf(row);
    selectedKey.value = selectedKey.value === key ? null : key;
  }

  function clear(): void {
    selectedKey.value = null;
  }

  return {
    selectedKey,
    selectedRow,
    select,
    toggle,
    clear,
  };
}
