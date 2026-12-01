import type { SortValue } from "../../composables/useTableSort";

export type StatusTone =
  | "primary"
  | "success"
  | "warning"
  | "error"
  | "info"
  | "secondary"
  | "neutral";

export interface DataTableColumn<T = Record<string, unknown>> {
  key: string;
  label: string;
  /** Defaults to true per AGENTS.md: every data column is sortable. */
  sortable?: boolean;
  sortBy?: (row: T) => SortValue;
  defaultDesc?: boolean;
  cycleKeys?: string[];
  align?: "left" | "right" | "center";
  numeric?: boolean;
  nowrap?: boolean;
  width?: string;
  minWidth?: string;
  headerClass?: string;
  cellClass?: string;
}
