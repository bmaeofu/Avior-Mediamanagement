<script setup lang="ts">
import { computed, ref } from "vue";
import type { ActiveFilter } from "../../composables/activeFilters";
import { t } from "../../i18n";

/// The default slot holds the search field (`filter-wide`) and the main filters.
/// Filters in the `more` slot open on demand; on a phone the main filters move
/// behind the same button, so only the search field stays visible.
const props = withDefaults(
  defineProps<{
    dense?: boolean;
    active?: readonly ActiveFilter[];
  }>(),
  {
    dense: false,
    active: () => [],
  },
);

const emit = defineEmits<{ clear: [] }>();

const open = ref(false);
const hiddenCount = computed(() => props.active.filter((filter) => filter.more).length);

function counted(label: string, count: number): string {
  return count ? `${label} (${count})` : label;
}
</script>

<template>
  <div class="filter-box">
    <div
      class="filter-bar filter-grid"
      :class="{
        'filter-bar--dense': dense,
        'filter-bar--closed': $slots.more && !open,
      }"
    >
      <slot />
      <v-btn
        v-if="$slots.more"
        class="filter-more-btn"
        size="small"
        prepend-icon="mdi-tune-variant"
        :variant="open || hiddenCount ? 'tonal' : 'outlined'"
        :color="open || hiddenCount ? 'primary' : undefined"
        :aria-expanded="open"
        @click="open = !open"
      >
        <span class="filter-more-btn__wide">{{ counted(t("More filters"), hiddenCount) }}</span>
        <span class="filter-more-btn__phone">{{ counted(t("Filter"), active.length) }}</span>
      </v-btn>
      <slot name="actions" />
    </div>

    <div v-if="$slots.more" v-show="open" class="filter-bar filter-grid filter-bar--more">
      <slot name="more" />
    </div>

    <div v-if="active.length" class="filter-chips">
      <button
        v-for="filter in active"
        :key="filter.label"
        type="button"
        class="filter-chip"
        :title="t('Remove filter {name}', { name: filter.label })"
        :aria-label="t('Remove filter {name}', { name: `${filter.label}: ${filter.text}` })"
        @click="filter.clear()"
      >
        <span>{{ filter.label }}: {{ filter.text }}</span>
        <i class="mdi mdi-close" aria-hidden="true" />
      </button>
      <v-btn size="small" variant="text" rounded="pill" @click="emit('clear')">
        {{ t("Reset all") }}
      </v-btn>
    </div>
  </div>
</template>

<style scoped>
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  color: var(--text-primary, var(--ink));
}

.filter-bar:last-child {
  margin-bottom: 0;
}

.filter-bar--dense {
  gap: 8px;
  margin-bottom: 8px;
}

.filter-bar > :deep(.v-input),
.filter-bar > :deep(.date-field) {
  flex: 1 1 165px;
  min-width: 155px;
  max-width: 100%;
}

.filter-bar > :deep(.filter-wide) {
  flex: 2 1 240px;
  min-width: 220px;
}

.filter-bar > :deep(.filter-genre),
.filter-bar > :deep(.filter-status),
.filter-bar > :deep(.filter-field),
.filter-bar > :deep(.filter-select) {
  flex: 1 1 170px;
  min-width: 155px;
}

.filter-bar > :deep(.filter-date) {
  flex: 0 1 165px;
  min-width: 155px;
}

.filter-bar > :deep(.filter-year),
.filter-bar > :deep(.filter-narrow) {
  flex: 0 1 125px;
  min-width: 112px;
}

.filter-bar > :deep(.range-filter-chip) {
  flex: 1 1 170px;
  min-width: 155px;
}

.filter-bar > :deep(.v-btn),
.filter-bar > :deep(button),
.filter-bar > :deep(.v-btn-toggle),
.filter-bar > :deep(.filter-action),
.filter-bar > :deep(.filter-actions),
.filter-bar > :deep(.search-help-wrap) {
  flex: 0 0 auto;
  min-width: auto;
}

.filter-bar--more {
  padding-top: 14px;
  border-top: 1px solid var(--border-subtle);
}

.filter-more-btn__phone {
  display: none;
}

.filter-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}

.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  min-height: 28px;
  padding: 2px 11px;
  border: 1px solid var(--tone-primary-border);
  border-radius: var(--radius-pill);
  background: var(--tone-primary-bg);
  color: var(--tone-primary-fg);
  font-family: var(--font-sans);
  font-size: var(--text-sm);
  overflow-wrap: anywhere;
  text-align: left;
  cursor: pointer;
}

.filter-chip:hover {
  border-color: var(--accent);
}

.filter-box > :last-child {
  margin-bottom: 0;
}

@media (max-width: 640px) {
  .filter-bar > :deep(.v-input),
  .filter-bar > :deep(.date-field),
  .filter-bar > :deep(.filter-wide),
  .filter-bar > :deep(.filter-genre),
  .filter-bar > :deep(.filter-status),
  .filter-bar > :deep(.filter-field),
  .filter-bar > :deep(.filter-select),
  .filter-bar > :deep(.filter-date),
  .filter-bar > :deep(.range-filter-chip),
  .filter-bar > :deep(.filter-year),
  .filter-bar > :deep(.filter-narrow) {
    flex: 1 1 100%;
    min-width: 0;
  }

  .filter-bar > :deep(.filter-actions) {
    flex: 1 1 100%;
    width: 100%;
    justify-content: flex-end;
  }

  .filter-bar :deep(.v-btn),
  .filter-bar :deep(.filter-action) {
    min-height: 36px;
  }

  .filter-bar--closed > :deep(:not(.filter-wide, .filter-more-btn, .filter-actions)) {
    display: none;
  }

  .filter-more-btn__wide {
    display: none;
  }

  .filter-more-btn__phone {
    display: inline;
  }

  .filter-more-btn ~ :deep(.filter-actions) {
    flex: 1 1 auto;
    width: auto;
  }

  .filter-chip {
    min-height: 34px;
  }
}
</style>
