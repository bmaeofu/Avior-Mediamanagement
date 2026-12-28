<script setup lang="ts">
import type { StatusTone } from "./types";

withDefaults(
  defineProps<{
    label: string;
    value?: string | number;
    footnote?: string;
    tone?: StatusTone;
    icon?: string;
    compactValue?: boolean;
  }>(),
  {
    value: "",
    footnote: undefined,
    tone: "neutral",
    icon: undefined,
    compactValue: false,
  },
);
</script>

<template>
  <div class="metric-card kpi-card" :class="`kpi-card--${tone}`">
    <div class="metric-top">
      <span class="kpi-card__label">{{ label }}</span>
      <i v-if="icon" :class="['mdi', icon, 'kpi-card__icon']" aria-hidden="true" />
    </div>
    <div class="metric-value" :class="{ 'metric-date': compactValue }">
      <slot name="value">{{ value }}</slot>
    </div>
    <div v-if="footnote || $slots.footnote" class="metric-foot">
      <slot name="footnote">{{ footnote }}</slot>
    </div>
  </div>
</template>

<style scoped>
.kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 6px;
  padding: 16px 18px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle, var(--border));
  border-top: 2px solid transparent;
  background: var(--bg-surface, var(--surface));
  box-shadow: var(--shadow-card, var(--shadow-sm));
  min-width: 0;
}

.kpi-card--primary {
  border-top-color: var(--accent, var(--brand));
}

.kpi-card--success {
  border-top-color: var(--add, var(--tone-success-fg));
}

.kpi-card--warning {
  border-top-color: var(--change, var(--tone-warning-fg));
}

.kpi-card--error {
  border-top-color: var(--destroy, var(--tone-error-fg));
}

.kpi-card--info {
  border-top-color: var(--tone-info-fg);
}

.kpi-card--secondary {
  border-top-color: var(--tone-secondary-fg);
}

.kpi-card--neutral {
  border-top-color: var(--border-default, var(--border));
}

.metric-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--text-secondary, var(--ink-secondary));
  font-size: var(--text-sm);
  font-weight: 500;
  letter-spacing: 0;
}

.kpi-card__label {
  min-width: 0;
}

.kpi-card__icon {
  font-size: var(--text-md);
  color: var(--text-muted, var(--muted));
  flex-shrink: 0;
}

.metric-value {
  font-size: var(--text-xl);
  font-weight: 650;
  line-height: 1.2;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary, var(--ink));
  margin: 2px 0;
}

.metric-date {
  font-size: var(--text-md);
  font-weight: 600;
  letter-spacing: -0.01em;
}

.metric-foot {
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
  overflow-wrap: anywhere;
  line-height: 1.4;
}
</style>
