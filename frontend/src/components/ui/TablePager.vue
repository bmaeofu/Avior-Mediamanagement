<script setup lang="ts">
import { computed } from "vue";
import { t } from "../../i18n";

const props = withDefaults(
  defineProps<{
    page: number;
    pageSize: number;
    total: number;
    pageSizeOptions?: number[];
    showPageSize?: boolean;
  }>(),
  {
    pageSizeOptions: () => [25, 50, 100, 200],
    showPageSize: true,
  },
);

const emit = defineEmits<{
  "update:page": [page: number];
  "update:pageSize": [size: number];
}>();

const pageCount = computed(() => Math.max(1, Math.ceil(props.total / Math.max(1, props.pageSize))));
const rangeStart = computed(() => (props.total === 0 ? 0 : (props.page - 1) * props.pageSize + 1));
const rangeEnd = computed(() =>
  props.total === 0 ? 0 : Math.min(props.total, props.page * props.pageSize),
);
const canPrev = computed(() => props.page > 1);
const canNext = computed(() => props.page < pageCount.value);

function onSizeChange(event: Event): void {
  const value = Number((event.target as HTMLSelectElement).value);
  if (Number.isFinite(value) && value > 0) {
    emit("update:pageSize", value);
  }
}
</script>

<template>
  <div class="table-pager">
    <span class="pager-range">
      {{ rangeStart }}–{{ rangeEnd }} / {{ total }}
    </span>

    <div class="pager-controls">
      <label v-if="showPageSize && pageSizeOptions.length > 1" class="pager-size">
        <span>{{ t("Rows") }}</span>
        <select
          class="pager-select"
          :value="pageSize"
          :aria-label="t('Rows')"
          @change="onSizeChange"
        >
          <option v-for="opt in pageSizeOptions" :key="opt" :value="opt">{{ opt }}</option>
        </select>
      </label>

      <div class="pager-buttons">
        <button
          type="button"
          class="pager-btn"
          :disabled="!canPrev"
          :aria-label="t('Previous')"
          @click="emit('update:page', page - 1)"
        >
          <i class="mdi mdi-chevron-left" aria-hidden="true" />
          {{ t("Previous") }}
        </button>
        <span class="pager-page">{{ page }} / {{ pageCount }}</span>
        <button
          type="button"
          class="pager-btn"
          :disabled="!canNext"
          :aria-label="t('Next')"
          @click="emit('update:page', page + 1)"
        >
          {{ t("Next") }}
          <i class="mdi mdi-chevron-right" aria-hidden="true" />
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.table-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 14px;
  padding: 12px 22px;
  border-top: 1px solid var(--border-subtle, var(--divider));
  background: var(--bg-surface, var(--surface));
}

.pager-range,
.pager-page {
  font-variant-numeric: tabular-nums;
  color: var(--text-secondary, var(--ink-secondary));
  font-size: var(--text-xs);
  font-weight: 500;
}

.pager-controls {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.pager-size {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
}

.pager-select {
  height: 30px;
  padding: 0 11px;
  border-radius: var(--radius-pill);
  border: 0.5px solid var(--border-default, var(--border-strong));
  background: var(--bg-control, var(--surface));
  color: var(--text-primary, var(--ink));
  font-size: var(--text-xs);
  font-family: var(--font-sans);
  font-variant-numeric: tabular-nums;
  box-shadow: var(--shadow-thumb, var(--shadow-sm));
  cursor: pointer;
}

.pager-select:focus-visible {
  outline: 2px solid var(--accent, var(--focus));
  outline-offset: 2px;
}

.pager-buttons {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.pager-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 30px;
  padding: 0 12px;
  border-radius: var(--radius-pill);
  border: 0.5px solid var(--border-default, var(--border-strong));
  background: var(--bg-control, var(--surface));
  color: var(--text-primary, var(--ink-secondary));
  font-size: var(--text-xs);
  font-weight: 500;
  font-family: var(--font-sans);
  cursor: pointer;
  box-shadow: var(--shadow-thumb, var(--shadow-sm));
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.pager-btn:hover:not(:disabled) {
  background: var(--bg-hover, var(--surface-hover));
  border-color: var(--border-strong);
  color: var(--text-primary, var(--ink));
}

.pager-btn:focus-visible {
  outline: 2px solid var(--accent, var(--focus));
  outline-offset: 2px;
}

.pager-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (max-width: 640px) {
  .table-pager {
    padding: 10px 14px;
    gap: 8px;
  }

  .pager-controls {
    width: 100%;
    justify-content: space-between;
    gap: 8px;
  }

  .pager-btn,
  .pager-select {
    height: 34px;
    min-height: 34px;
  }
}
</style>
