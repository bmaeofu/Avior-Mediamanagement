<script setup lang="ts">
withDefaults(
  defineProps<{
    dense?: boolean;
  }>(),
  {
    dense: false,
  },
);
</script>

<template>
  <div class="filter-bar filter-grid" :class="{ 'filter-bar--dense': dense }">
    <slot />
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
  flex: 2 1 260px;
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
}
</style>
