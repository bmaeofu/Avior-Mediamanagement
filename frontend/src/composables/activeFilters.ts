import type { Ref } from "vue";
import { rangeSummary } from "./formatters";

/** One set filter, shown as a removable chip below its filter bar. */
export interface ActiveFilter {
  label: string;
  text: string;
  /** The control sits behind "More filters". */
  more: boolean;
  clear: () => void;
}

interface FilterOptions {
  more?: boolean;
  /** Value that means "not set"; ranges default to an empty text. */
  empty?: unknown;
  /** Runs after clearing, for lists that search on the server. */
  after?: () => void;
}

function isSet(value: unknown, empty: unknown): boolean {
  return value !== null && value !== undefined && value !== "" && value !== false && value !== empty;
}

export function activeValue<T>(
  label: string,
  source: Ref<T>,
  options: FilterOptions & { text?: (value: T) => string } = {},
): ActiveFilter | null {
  const { more = false, empty = null, after, text } = options;
  if (!isSet(source.value, empty)) return null;
  return {
    label,
    text: text ? text(source.value) : String(source.value),
    more,
    clear: () => {
      source.value = empty as T;
      after?.();
    },
  };
}

export function activeRange<T>(
  label: string,
  from: Ref<T>,
  to: Ref<T>,
  options: FilterOptions & { unit?: string } = {},
): ActiveFilter | null {
  const { more = false, empty = "", after, unit = "" } = options;
  const text = rangeSummary(
    from.value as string | number | null,
    to.value as string | number | null,
    unit,
  );
  if (!text) return null;
  return {
    label,
    text,
    more,
    clear: () => {
      from.value = empty as T;
      to.value = empty as T;
      after?.();
    },
  };
}

export function setFilters(filters: (ActiveFilter | null)[]): ActiveFilter[] {
  return filters.filter((filter): filter is ActiveFilter => filter !== null);
}
