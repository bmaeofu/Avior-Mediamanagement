<script setup lang="ts">
import { t } from "../../i18n";

withDefaults(
  defineProps<{
    title: string;
    subtitle?: string;
    eyebrow?: string;
    helpText?: string;
    level?: 2 | 3;
  }>(),
  {
    subtitle: undefined,
    eyebrow: undefined,
    helpText: undefined,
    level: 2,
  },
);
</script>

<template>
  <div class="sec-header" :class="level === 3 ? 'sec-header--card' : 'sec-header--page'">
    <div class="sec-header__main">
      <div class="sec-header__line">
        <component :is="level === 3 ? 'h3' : 'h2'" class="sec-header__title">
          <slot name="title">{{ title }}</slot>
          <span v-if="eyebrow" class="eyebrow">{{ eyebrow }}</span>
        </component>

        <slot name="tabs" />

        <v-menu v-if="helpText" location="bottom start" offset="6" :close-on-content-click="false">
          <template #activator="{ props: menuProps }">
            <v-btn
              v-bind="menuProps"
              icon="mdi-information-outline"
              variant="text"
              size="x-small"
              class="info-button"
              :aria-label="t('Info')"
            />
          </template>
          <v-card class="info-card" elevation="0">
            <div class="info-text">{{ helpText }}</div>
          </v-card>
        </v-menu>

        <span v-if="$slots.meta" class="sec-header__meta">
          <slot name="meta" />
        </span>
      </div>
      <p v-if="subtitle" class="muted sec-header__subtitle">{{ subtitle }}</p>
    </div>

    <div v-if="$slots.actions" class="sec-header__actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped>
.sec-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.sec-header--page {
  margin: 0 0 14px;
}

.sec-header--card {
  margin: 0 0 12px;
}

:global(.table-card-header) .sec-header,
:global(.table-card) > .sec-header,
:global(.view-stack) > .sec-header {
  margin: 0;
}

.sec-header__main {
  flex: 1 1 auto;
  min-width: 0;
}

.sec-header__line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}

.sec-header__title {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 2px 8px;
  margin: 0;
  min-width: 0;
  color: var(--text-primary, var(--ink));
}

.sec-header--page .sec-header__title {
  font-size: var(--text-xl);
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.25;
}

.sec-header--card .sec-header__title {
  font-size: var(--text-md);
  font-weight: 650;
  letter-spacing: -0.015em;
  line-height: 1.3;
}

.sec-header__title .eyebrow {
  font-size: inherit;
  font-weight: 400;
  letter-spacing: 0;
  text-transform: none;
  color: var(--text-muted, var(--muted));
}

.sec-header__title .eyebrow::before {
  content: "· ";
}

.sec-header__meta {
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.sec-header__subtitle {
  margin: 4px 0 0;
  color: var(--text-secondary, var(--muted));
}

.sec-header__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
  flex: 0 1 auto;
  min-width: 0;
}

/* A long title wraps inside itself, so the info button keeps its place beside it. */
@media (max-width: 640px) {
  .sec-header__title {
    max-width: calc(100% - 50px);
  }
}

.info-card {
  max-width: min(460px, calc(100vw - 24px));
  padding: 14px 16px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default, var(--border));
  background: var(--bg-surface, var(--surface));
  color: var(--text-primary, var(--ink));
  box-shadow: var(--shadow-popover, var(--shadow-md));
}

.info-text {
  font-size: var(--text-sm);
  line-height: 1.5;
  color: var(--text-secondary, var(--rule));
}
</style>
