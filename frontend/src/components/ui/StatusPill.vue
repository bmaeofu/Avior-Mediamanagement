<script setup lang="ts">
import type { StatusTone } from "./types";

withDefaults(
  defineProps<{
    tone?: StatusTone;
    wrap?: boolean;
    title?: string;
    icon?: string;
  }>(),
  {
    tone: "neutral",
    wrap: false,
    title: undefined,
    icon: undefined,
  },
);
</script>

<template>
  <span
    class="status-pill"
    :class="[`status-pill--${tone}`, { 'status-pill--wrap': wrap }]"
    :title="title"
  >
    <i v-if="icon" :class="['mdi', icon, 'status-pill__icon']" aria-hidden="true" />
    <slot />
  </span>
</template>

<style scoped>
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 26px;
  padding: 3px 11px;
  border-radius: var(--radius-pill);
  font-size: var(--text-sm);
  font-weight: 500;
  line-height: 1.35;
  letter-spacing: 0;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  border: 1px solid transparent;
  vertical-align: middle;
  flex-shrink: 0;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.status-pill--wrap {
  white-space: normal;
  text-align: left;
  border-radius: var(--radius-sm);
  flex-shrink: 1;
}

.status-pill__icon {
  font-size: var(--text-base);
  line-height: 1;
  flex: none;
}

.status-pill--primary {
  background: var(--tone-primary-bg);
  color: var(--tone-primary-fg);
  border-color: var(--tone-primary-border);
}

.status-pill--success {
  background: var(--tone-success-bg);
  color: var(--tone-success-fg);
  border-color: var(--tone-success-border);
}

.status-pill--warning {
  background: var(--tone-warning-bg);
  color: var(--tone-warning-fg);
  border-color: var(--tone-warning-border);
}

.status-pill--error {
  background: var(--tone-error-bg);
  color: var(--tone-error-fg);
  border-color: var(--tone-error-border);
}

.status-pill--info {
  background: var(--tone-info-bg);
  color: var(--tone-info-fg);
  border-color: var(--tone-info-border);
}

.status-pill--secondary {
  background: var(--tone-secondary-bg);
  color: var(--tone-secondary-fg);
  border-color: var(--tone-secondary-border);
}

.status-pill--neutral {
  background: var(--tone-neutral-bg, var(--bg-elevated));
  color: var(--tone-neutral-fg, var(--text-secondary));
  border-color: var(--tone-neutral-border, var(--border-subtle));
}
</style>
