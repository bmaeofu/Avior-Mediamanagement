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
  /** Text column: takes the width the other columns leave over and wraps.
   *  Every other column is exactly as wide as its heading and content. */
  grow?: boolean;
  /** Widest useful size of a `grow` column; the other columns share the rest. */
  growMax?: string;
  /** Wraps a list of values at every space, so one long list cannot widen the column. */
  wrap?: boolean;
  /** Cap for a content-sized column; longer text wraps (default 22ch). */
  maxWidth?: string;
  /** Only for cells whose control has no width of its own, such as a select. */
  minWidth?: string;
  headerClass?: string;
  cellClass?: string;
}
