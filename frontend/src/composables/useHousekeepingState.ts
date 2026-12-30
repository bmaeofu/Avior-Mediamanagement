import { computed, ref, shallowRef, type Ref } from "vue";
import { getPoolReports, movePoolRecordings } from "../api";
import type { AppConfig } from "../config";
import type { PoolEntry, PoolTask, ShortEntry } from "../types";
import { errorMessage, moveTargetName } from "./formatters";

export type PoolView = "all" | "short" | "duplicates" | "unique";
export type PoolSortField =
  | "name"
  | "year"
  | "planned"
  | "recorded"
  | "missing"
  | "tolerance"
  | "audio"
  | "errors"
  | "size"
  | "verdict";

export type ShortRow = ShortEntry & Partial<PoolEntry>;

export interface UseHousekeepingStateDeps {
  config: Ref<AppConfig | null>;
}

const EMPTY_SET: ReadonlySet<string> = new Set();

export function poolKey(task: PoolTask): string {
  return `${task.kind}:${task.source}`;
}

function poolSortValue(entry: PoolEntry | ShortEntry, field: PoolSortField): string | number {
  const short = entry as ShortEntry;
  switch (field) {
    case "year":
      return entry.year ?? -1;
    case "planned":
      return short.planned_seconds ?? -1;
    case "recorded":
      return short.recorded_seconds ?? -1;
    case "missing":
      return short.shortfall_seconds ?? -1;
    case "tolerance":
      return short.tolerance_minutes ?? -1;
    case "audio":
      return (entry.audio ?? "").toLowerCase();
    case "errors":
      return entry.errors ?? -1;
    case "size":
      return entry.size ?? -1;
    case "verdict":
      return (entry.verdict ?? "\uffff").toLowerCase();
    default:
      return (entry.name || entry.title || "").toLowerCase();
  }
}

/**
 * Clean Recording Drive / Housekeeping tab state:
 * - Lazy-loaded `poolReports` (`shallowRef<PoolTask[]>`).
 * - Memoized merged & sorted per-task rows so unrelated state changes do not
 *   re-merge or re-sort pool tables.
 * - Per-task selection stored as `Record<string, Set<string>>` for O(1) `.has()`.
 */
export function useHousekeepingState(deps: UseHousekeepingStateDeps) {
  const poolReports = shallowRef<PoolTask[]>([]);
  const poolScanned = ref(false);
  const poolConfigured = computed(
    () => (deps.config.value?.maintenance?.recording_pools?.length ?? 0) > 0,
  );
  const poolLoading = ref(false);
  const poolError = ref("");
  const poolLibraryAt = ref<string | null>(null);
  const poolLibraryMovies = ref(0);

  // Selection stored as Set<string> per poolKey for O(1) membership checks
  const poolSelection = shallowRef<Record<string, Set<string>>>({});
  const poolViews = ref<Record<string, PoolView>>({});
  const poolSort = ref<Record<string, { field: PoolSortField; descending: boolean }>>({});

  // Move / recycle modal state
  const poolMoveTask = shallowRef<PoolTask | null>(null);
  const poolMoveMode = ref<"archive" | "move">("archive");
  const poolMoving = ref(false);
  const poolMoveResult = ref<{ moved: number; freed: number; skipped: string[] } | null>(null);

  function poolViewFor(task: PoolTask): PoolView {
    const chosen = poolViews.value[poolKey(task)];
    if (chosen) return chosen;
    if (task.kind === "short") return "short";
    return (task.duplicates ?? []).length ? "duplicates" : "all";
  }

  function setPoolView(task: PoolTask, view: PoolView): void {
    poolViews.value = { ...poolViews.value, [poolKey(task)]: view };
  }

  function togglePoolSort(key: string, field: PoolSortField): void {
    const current = poolSort.value[key];
    if (current && current.field === field) {
      poolSort.value = { ...poolSort.value, [key]: { field, descending: !current.descending } };
      return;
    }
    poolSort.value = { ...poolSort.value, [key]: { field, descending: false } };
  }

  // Memoize merged per-task rows whenever `poolReports` changes
  const mergedRowsByTaskKey = computed(() => {
    const map = new Map<string, ShortRow[]>();
    for (const task of poolReports.value) {
      const merged = new Map<string, ShortRow>();
      for (const entry of task.too_short ?? []) {
        merged.set(entry.stem, { ...entry });
      }
      for (const entry of task.duplicates ?? []) {
        merged.set(entry.stem, { ...(merged.get(entry.stem) ?? {}), ...entry } as ShortRow);
      }
      for (const entry of task.unique ?? []) {
        if (!merged.has(entry.stem)) merged.set(entry.stem, { ...entry } as ShortRow);
      }
      map.set(poolKey(task), [...merged.values()]);
    }
    return map;
  });

  // Memoize filtered + sorted visible rows per taskKey
  const visibleRowsByTaskKey = computed(() => {
    const result = new Map<string, ShortRow[]>();
    for (const task of poolReports.value) {
      const key = poolKey(task);
      const all = mergedRowsByTaskKey.value.get(key) ?? [];
      const view = poolViewFor(task);
      const duplicates = new Set((task.duplicates ?? []).map((entry) => entry.stem));
      const unique = new Set((task.unique ?? []).map((entry) => entry.stem));
      const filtered = all.filter((entry) => {
        if (view === "short") return (entry.shortfall_seconds ?? 0) > 0;
        if (view === "duplicates") return duplicates.has(entry.stem);
        if (view === "unique") return unique.has(entry.stem);
        return true;
      });
      const sortKey = `${key}:${task.kind === "short" ? "short" : "duplicates"}`;
      const order = poolSort.value[sortKey];
      if (!order) {
        result.set(key, filtered);
        continue;
      }
      const factor = order.descending ? -1 : 1;
      result.set(
        key,
        [...filtered].sort((left, right) => {
          const a = poolSortValue(left, order.field);
          const b = poolSortValue(right, order.field);
          return a < b ? -factor : a > b ? factor : 0;
        }),
      );
    }
    return result;
  });

  function taskRows(task: PoolTask): ShortRow[] {
    return visibleRowsByTaskKey.value.get(poolKey(task)) ?? [];
  }

  function sortPoolEntries<T extends PoolEntry | ShortEntry>(key: string, entries: T[]): T[] {
    const order = poolSort.value[key];
    if (!order) return entries;
    const factor = order.descending ? -1 : 1;
    return [...entries].sort((left, right) => {
      const a = poolSortValue(left, order.field);
      const b = poolSortValue(right, order.field);
      return a < b ? -factor : a > b ? factor : 0;
    });
  }

  function poolSorted(
    task: PoolTask,
    kind: "short" | "duplicates" | "unique",
  ): (PoolEntry | ShortEntry)[] {
    const key = `${poolKey(task)}:${kind}`;
    if (kind === "short") return sortPoolEntries(key, task.too_short ?? []);
    if (kind === "duplicates") return sortPoolEntries(key, task.duplicates ?? []);
    return sortPoolEntries(key, task.unique ?? []);
  }

  function poolRows(task: PoolTask): string[] {
    if (task.kind === "short") {
      const view = poolViewFor(task);
      if (view === "short") return (task.too_short ?? []).map((entry) => entry.stem);
      if (view === "duplicates") return (task.duplicates ?? []).map((entry) => entry.stem);
      if (view === "unique") return (task.unique ?? []).map((entry) => entry.stem);
      return [
        ...(task.too_short ?? []),
        ...(task.duplicates ?? []),
        ...(task.unique ?? []),
      ].map((entry) => entry.stem);
    }
    const view = poolViewFor(task);
    if (view === "duplicates") return (task.duplicates ?? []).map((entry) => entry.stem);
    if (view === "unique") return (task.unique ?? []).map((entry) => entry.stem);
    return [...(task.duplicates ?? []), ...(task.unique ?? [])].map((entry) => entry.stem);
  }

  function poolSelectionSetFor(task: PoolTask): ReadonlySet<string> {
    return poolSelection.value[poolKey(task)] ?? EMPTY_SET;
  }

  function poolSelectionFor(task: PoolTask): string[] {
    return [...poolSelectionSetFor(task)];
  }

  function isPoolStemSelected(task: PoolTask, stem: string): boolean {
    return poolSelectionSetFor(task).has(stem);
  }

  function togglePoolStem(task: PoolTask, stem: string): void {
    const key = poolKey(task);
    const nextSet = new Set(poolSelection.value[key] ?? EMPTY_SET);
    if (nextSet.has(stem)) nextSet.delete(stem);
    else nextSet.add(stem);
    poolSelection.value = { ...poolSelection.value, [key]: nextSet };
  }

  function toggleAllPool(task: PoolTask): void {
    const key = poolKey(task);
    const rows = poolRows(task);
    const current = poolSelection.value[key] ?? EMPTY_SET;
    const nextSet = current.size === rows.length ? new Set<string>() : new Set(rows);
    poolSelection.value = { ...poolSelection.value, [key]: nextSet };
  }

  function poolSelectedSize(task: PoolTask): number {
    const selected = poolSelectionSetFor(task);
    if (!selected.size) return 0;
    const merged = mergedRowsByTaskKey.value.get(poolKey(task)) ?? [];
    let sum = 0;
    for (const entry of merged) {
      if (selected.has(entry.stem)) sum += entry.size;
    }
    return sum;
  }

  async function scanPools(): Promise<void> {
    poolLoading.value = true;
    poolError.value = "";
    poolMoveResult.value = null;
    try {
      const report = await getPoolReports();
      poolReports.value = report.tasks;
      poolLibraryAt.value = report.library_scanned_at ?? null;
      poolLibraryMovies.value = report.library_movies ?? 0;
      poolSelection.value = {};
      poolScanned.value = true;
    } catch (error) {
      poolError.value = errorMessage(error);
    } finally {
      poolLoading.value = false;
    }
  }

  function ensurePoolsScanned(): void {
    if (!poolScanned.value && !poolLoading.value) {
      void scanPools();
    }
  }

  async function applyPoolMove(task: PoolTask): Promise<void> {
    poolMoving.value = true;
    poolError.value = "";
    try {
      const result = await movePoolRecordings(
        task.kind,
        task.source,
        poolSelectionFor(task),
        poolMoveMode.value,
      );
      poolMoveTask.value = null;
      await scanPools();
      poolMoveResult.value = {
        moved: result.moved.length,
        freed: result.freed,
        skipped: [
          ...result.skipped.map((entry) => `${entry.stem}: ${entry.reason}`),
          ...result.errors.map((entry) => `${entry.stem}: ${entry.error}`),
        ],
      };
    } catch (error) {
      poolError.value = errorMessage(error);
    } finally {
      poolMoving.value = false;
    }
  }

  /** Sub-tab of the Maintenance page; kept here so the address can restore it. */
  const maintenanceSection = ref<"discrepancies" | "clean">("discrepancies");

  return {
    maintenanceSection,
    poolReports,
    poolScanned,
    poolConfigured,
    poolLoading,
    poolError,
    poolLibraryAt,
    poolLibraryMovies,
    poolSelection,
    poolViews,
    poolSort,
    poolMoveTask,
    poolMoveMode,
    poolMoving,
    poolMoveResult,
    poolKey,
    poolViewFor,
    setPoolView,
    togglePoolSort,
    taskRows,
    poolSorted,
    poolRows,
    poolSelectionSetFor,
    poolSelectionFor,
    isPoolStemSelected,
    togglePoolStem,
    toggleAllPool,
    poolSelectedSize,
    moveTargetName,
    scanPools,
    ensurePoolsScanned,
    applyPoolMove,
  };
}

export type HousekeepingState = ReturnType<typeof useHousekeepingState>;
