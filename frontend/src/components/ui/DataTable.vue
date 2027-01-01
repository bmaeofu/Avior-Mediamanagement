<script setup lang="ts" generic="T extends Record<string, any>">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t } from "../../i18n";
import { usePagination } from "../../composables/usePagination";
import { useTableSort } from "../../composables/useTableSort";
import EmptyState from "./EmptyState.vue";
import TablePager from "./TablePager.vue";
import type { DataTableColumn } from "./types";

const props = withDefaults(
  defineProps<{
    rows: readonly T[];
    columns: readonly DataTableColumn<T>[];
    rowKey: string | ((row: T, index: number) => string | number);
    /** Initial client-side sort key. */
    initialSortKey?: string;
    initialSortDesc?: boolean;
    /** Controlled server-side sort mode. */
    serverSort?: boolean;
    sortKey?: string;
    sortDesc?: boolean;
    /** Optional selection checkbox column (never sortable per AGENTS.md). */
    selectable?: boolean;
    /** Optional second header row for per-column filter inputs. */
    hasFilterRow?: boolean;
    selectedKeys?: ReadonlySet<string | number> | readonly (string | number)[];
    /** Optional right-aligned actions column (never sortable per AGENTS.md). */
    hasActions?: boolean;
    actionsLabel?: string;
    /** Optional client-side pagination. */
    paginated?: boolean;
    defaultPageSize?: number;
    pageSizeOptions?: number[];
    /** Row styling & interactivity. */
    rowClass?: (row: T, index: number) => string | Record<string, boolean> | undefined;
    rowClickable?: boolean;
    /** Active single-selected row key (highlighted with `.dt-row-active`). */
    activeKey?: string | number | null;
    loading?: boolean;
    emptyText?: string;
    emptyIcon?: string;
  }>(),
  {
    initialSortKey: "",
    initialSortDesc: false,
    serverSort: false,
    sortKey: undefined,
    sortDesc: undefined,
    selectable: false,
    hasFilterRow: false,
    selectedKeys: undefined,
    hasActions: false,
    actionsLabel: "",
    paginated: false,
    defaultPageSize: 50,
    pageSizeOptions: () => [25, 50, 100, 200],
    rowClass: undefined,
    rowClickable: false,
    activeKey: undefined,
    loading: false,
    emptyText: undefined,
    emptyIcon: "mdi-inbox-outline",
  },
);

const emit = defineEmits<{
  "update:sort": [key: string, desc: boolean];
  "update:page": [page: number];
  "update:page-size": [size: number];
  "toggle-row": [key: string | number, row: T, checked: boolean];
  "toggle-all": [checked: boolean, visibleKeys: (string | number)[]];
  "row-click": [row: T, event: MouseEvent | KeyboardEvent];
}>();

const sorter = useTableSort<T>(() => props.rows, {
  columns: () => props.columns,
  initialKey: props.initialSortKey,
  initialDesc: props.initialSortDesc,
  serverSort: () => props.serverSort,
  controlledKey: () => props.sortKey,
  controlledDesc: () => props.sortDesc,
  onSortChange: (key, desc) => emit("update:sort", key, desc),
});

const pager = usePagination<T>(sorter.sortedRows, props.defaultPageSize);

const displayedRows = computed<T[]>(() =>
  props.paginated ? pager.pageRows.value : sorter.sortedRows.value,
);

const selectedSet = computed<ReadonlySet<string | number>>(() => {
  if (!props.selectedKeys) return new Set();
  return props.selectedKeys instanceof Set ? props.selectedKeys : new Set(props.selectedKeys);
});

function keyOf(row: T, index: number): string | number {
  if (typeof props.rowKey === "function") return props.rowKey(row, index);
  const raw = row[props.rowKey];
  return raw !== undefined && raw !== null ? String(raw) : index;
}

const visibleKeys = computed<(string | number)[]>(() =>
  displayedRows.value.map((row, idx) => keyOf(row, idx)),
);

const allVisibleSelected = computed(
  () =>
    visibleKeys.value.length > 0 &&
    visibleKeys.value.every((k) => selectedSet.value.has(k)),
);

const someVisibleSelected = computed(
  () =>
    !allVisibleSelected.value &&
    visibleKeys.value.some((k) => selectedSet.value.has(k)),
);

const totalColSpan = computed(
  () => props.columns.length + (props.selectable ? 1 : 0) + (props.hasActions ? 1 : 0) + (hasFiller.value ? 1 : 0),
);

/** Without a text column an empty one takes the spare width, so none is stretched. */
const hasFiller = computed(() => !props.columns.some((col) => col.grow));

const root = ref<HTMLElement | null>(null);
const headerRow = ref<HTMLTableRowElement | null>(null);
let observer: ResizeObserver | null = null;
let headerObserver: ResizeObserver | null = null;
let fittedWidth = 0;

function updateHeaderHeight(): void {
  const el = root.value;
  const row = headerRow.value;
  if (!el || !row) return;
  el.style.setProperty("--dt-header-height", `${row.getBoundingClientRect().height}px`);
}

/**
 * Picks the roomiest layout in which the rows fit the page: 0 normal, 1 tight
 * cells, 2 also wraps chips and buttons, 3 also breaks long words at a
 * syllable, 4 stacks each row (see tables.css).
 */
function fit(): void {
  const el = root.value;
  const scroll = el?.querySelector<HTMLElement>(":scope > .dt-scroll");
  if (!el || !scroll || !el.clientWidth) return;
  fittedWidth = el.clientWidth;
  delete el.dataset.roomy;
  for (let level = 0; level <= 4; level += 1) {
    el.dataset.fit = String(level);
    if (scroll.scrollWidth <= scroll.clientWidth) {
      if (level < 4 && props.columns.some((col) => col.growMax)) {
        // Spare width: the text column keeps its content size, the others share it.
        el.dataset.roomy = "";
        if (scroll.scrollWidth > scroll.clientWidth) delete el.dataset.roomy;
      }
      return;
    }
  }
}

onMounted(() => {
  fit();
  updateHeaderHeight();
  observer = new ResizeObserver(() => {
    if (root.value && root.value.clientWidth !== fittedWidth) {
      fit();
      updateHeaderHeight();
    }
  });
  if (root.value) observer.observe(root.value);
  headerObserver = new ResizeObserver(updateHeaderHeight);
  if (headerRow.value) headerObserver.observe(headerRow.value);
  void document.fonts?.ready.then(() => {
    fit();
    updateHeaderHeight();
  });
});
onBeforeUnmount(() => {
  observer?.disconnect();
  headerObserver?.disconnect();
});
watch(
  [displayedRows, () => props.columns],
  () => {
    fit();
    updateHeaderHeight();
  },
  { flush: "post" },
);

function isSortable(col: DataTableColumn<T>): boolean {
  return col.sortable !== false;
}

function sortIconClass(col: DataTableColumn<T>): string {
  if (!sorter.isColumnActive(col)) return "mdi-unfold-more-horizontal";
  return sorter.sortDesc.value ? "mdi-chevron-down" : "mdi-chevron-up";
}

function columnStyle(col: DataTableColumn<T>): Record<string, string> | undefined {
  if (!col.minWidth && !col.growMax) return undefined;
  return {
    ...(col.minWidth ? { minWidth: col.minWidth } : {}),
    ...(col.growMax ? { "--dt-grow-max": col.growMax } : {}),
  };
}

function alignClasses(col: DataTableColumn<T>): Record<string, boolean> {
  const isRight = col.align === "right" || Boolean(col.numeric);
  const isCenter = !isRight && col.align === "center";
  return {
    "dt-align-right": isRight,
    "dt-align-center": isCenter,
    "dt-align-left": !isRight && !isCenter,
  };
}

function cellClasses(col: DataTableColumn<T>): (string | Record<string, boolean> | undefined)[] {
  return [
    col.cellClass,
    alignClasses(col),
    {
      "dt-cell": true,
      "dt-grow": Boolean(col.grow),
      "dt-num": Boolean(col.numeric),
      "dt-nowrap": Boolean(col.nowrap),
      "dt-wrap": Boolean(col.wrap),
    },
  ];
}

function headerClasses(col: DataTableColumn<T>): (string | Record<string, boolean> | undefined)[] {
  return [
    col.headerClass,
    alignClasses(col),
    {
      "dt-grow": Boolean(col.grow),
      "dt-sortable": isSortable(col),
      "dt-sortable--active": sorter.isColumnActive(col),
    },
  ];
}

function onToggleAll(event: Event): void {
  const checked = (event.target as HTMLInputElement).checked;
  emit("toggle-all", checked, visibleKeys.value);
}

function onToggleRow(key: string | number, row: T, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked;
  emit("toggle-row", key, row, checked);
}

function isActiveRow(row: T, index: number): boolean {
  return (
    props.activeKey !== undefined &&
    props.activeKey !== null &&
    keyOf(row, index) === props.activeKey
  );
}

function onPageChange(page: number): void {
  pager.setPage(page);
  emit("update:page", page);
}

function onPageSizeChange(size: number): void {
  pager.setPageSize(size);
  emit("update:page-size", size);
}

function onRowClick(row: T, event: MouseEvent): void {
  if (!props.rowClickable) return;
  const target = event.target as HTMLElement | null;
  if (target?.closest("button, a, input, select, textarea, label")) return;
  emit("row-click", row, event);
}

function onRowKeydown(row: T, event: KeyboardEvent): void {
  if (!props.rowClickable) return;
  // Keys pressed on a control inside the row belong to that control.
  if (event.target !== event.currentTarget) return;
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    emit("row-click", row, event);
  }
}
</script>

<template>
  <div ref="root" class="dt-root">
    <div v-if="loading" class="dt-loading-bar" role="progressbar" :aria-label="t('Loading…')" />

    <div class="dt-scroll">
      <table class="dt-table">
        <thead>
          <tr ref="headerRow">
            <th v-if="selectable" class="dt-col-select">
              <label class="dt-check">
                <input
                  type="checkbox"
                  class="dt-checkbox"
                  :checked="allVisibleSelected"
                  :indeterminate="someVisibleSelected"
                  :disabled="!displayedRows.length"
                  :aria-label="t('Select all')"
                  @change="onToggleAll"
                />
              </label>
            </th>

            <th
              v-for="col in columns"
              :key="col.key"
              :class="headerClasses(col)"
              :style="columnStyle(col)"
              :aria-sort="sorter.ariaSortFor(col)"
            >
              <button
                v-if="isSortable(col)"
                type="button"
                class="dt-sort-btn"
                @click="sorter.toggleSort(col.key)"
              >
                <slot :name="`header-${col.key}`" :column="col">
                  <span>{{ col.label }}</span>
                </slot>
                <i
                  class="mdi dt-sort-icon"
                  :class="[sortIconClass(col), { 'dt-sort-icon--active': sorter.isColumnActive(col) }]"
                  aria-hidden="true"
                />
              </button>
              <template v-else>
                <slot :name="`header-${col.key}`" :column="col">
                  {{ col.label }}
                </slot>
              </template>
            </th>

            <th v-if="hasFiller" class="dt-filler" aria-hidden="true" />

            <th v-if="hasActions" class="dt-col-actions">
              {{ actionsLabel }}
            </th>
          </tr>
          <tr v-if="hasFilterRow" class="dt-filter-row">
            <th v-if="selectable" class="dt-col-select" />
            <slot name="filter-row" :columns="columns" />
            <th v-if="hasFiller" class="dt-filler" aria-hidden="true" />
            <th v-if="hasActions" class="dt-col-actions" />
          </tr>
        </thead>

        <tbody>
          <template v-if="displayedRows.length">
            <tr
              v-for="(row, index) in displayedRows"
              :key="keyOf(row, index)"
              :class="[
                rowClass ? rowClass(row, index) : undefined,
                {
                  'dt-row-clickable': rowClickable,
                  'dt-row-selected': selectable && selectedSet.has(keyOf(row, index)),
                  'dt-row-active': isActiveRow(row, index),
                },
              ]"
              :aria-selected="activeKey !== undefined ? isActiveRow(row, index) : undefined"
              :tabindex="rowClickable ? 0 : undefined"
              @click="onRowClick(row, $event)"
              @keydown="onRowKeydown(row, $event)"
            >
              <td v-if="selectable" class="dt-col-select">
                <label class="dt-check">
                  <input
                    type="checkbox"
                    class="dt-checkbox"
                    :checked="selectedSet.has(keyOf(row, index))"
                    :aria-label="t('Select')"
                    @change="onToggleRow(keyOf(row, index), row, $event)"
                  />
                </label>
              </td>

              <td
                v-for="col in columns"
                :key="col.key"
                :class="cellClasses(col)"
                :style="columnStyle(col)"
                :data-label="col.label"
              >
                <div class="dt-content" :style="col.maxWidth ? { maxWidth: col.maxWidth } : undefined">
                  <slot
                    :name="`cell-${col.key}`"
                    :row="row"
                    :value="row[col.key]"
                    :index="index"
                  >
                    <span
                      v-if="row[col.key] === undefined || row[col.key] === null || row[col.key] === ''"
                      class="dt-empty-val"
                    >-</span>
                    <template v-else>{{ row[col.key] }}</template>
                  </slot>
                </div>
              </td>

              <td v-if="hasFiller" class="dt-filler" aria-hidden="true" />

              <td v-if="hasActions" class="dt-col-actions">
                <div class="dt-actions">
                  <slot name="actions" :row="row" :index="index" />
                </div>
              </td>
            </tr>
          </template>

          <tr v-else>
            <td :colspan="totalColSpan" class="dt-empty-cell">
              <slot name="empty">
                <EmptyState
                  :message="emptyText ?? t('No entries.')"
                  :icon="emptyIcon"
                  compact
                />
              </slot>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <TablePager
      v-if="paginated && sorter.sortedRows.value.length > 0"
      :page="pager.page.value"
      :page-size="pager.pageSize.value"
      :total="pager.total.value"
      :page-size-options="pageSizeOptions"
      @update:page="onPageChange"
      @update:page-size="onPageSizeChange"
    />
  </div>
</template>

<style scoped>
.dt-root {
  width: 100%;
  min-width: 0;
}
</style>
