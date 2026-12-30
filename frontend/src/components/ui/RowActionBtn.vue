<script setup lang="ts">
import type { StatusTone } from "./types";

const props = withDefaults(
  defineProps<{
    tone?: StatusTone;
    active?: boolean;
    disabled?: boolean;
    loading?: boolean;
    icon?: string;
    title?: string;
    href?: string;
    target?: string;
  }>(),
  {
    tone: "neutral",
    active: false,
    disabled: false,
    loading: false,
    icon: undefined,
    title: undefined,
    href: undefined,
    target: undefined,
  },
);

const emit = defineEmits<{
  click: [event: MouseEvent];
}>();

function onClick(event: MouseEvent): void {
  if (props.disabled || props.loading) {
    event.preventDefault();
    return;
  }
  emit("click", event);
}
</script>

<template>
  <a
    v-if="href"
    class="row-action-btn"
    :class="[
      `row-action-btn--${tone}`,
      { 'row-action-btn--active': active, 'row-action-btn--disabled': disabled || loading },
    ]"
    :href="disabled || loading ? undefined : href"
    :target="target"
    :rel="target === '_blank' ? 'noopener noreferrer' : undefined"
    :title="title"
    :aria-disabled="disabled || loading || undefined"
    @click="onClick"
  >
    <i v-if="icon" :class="['mdi', icon, 'row-action-btn__icon']" aria-hidden="true" />
    <slot />
  </a>
  <button
    v-else
    type="button"
    class="row-action-btn"
    :class="[
      `row-action-btn--${tone}`,
      { 'row-action-btn--active': active, 'row-action-btn--loading': loading },
    ]"
    :disabled="disabled || loading"
    :title="title"
    :aria-busy="loading || undefined"
    @click="onClick"
  >
    <i
      v-if="loading"
      class="mdi mdi-loading row-action-btn__icon row-action-btn__spin"
      aria-hidden="true"
    />
    <i v-else-if="icon" :class="['mdi', icon, 'row-action-btn__icon']" aria-hidden="true" />
    <slot />
  </button>
</template>

<style scoped>
.row-action-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 28px;
  height: 28px;
  padding: 0 11px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-default, var(--border-strong));
  background: var(--bg-control, var(--surface));
  color: var(--text-primary, var(--ink-secondary));
  font-family: var(--font-sans);
  font-size: var(--text-sm);
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  text-decoration: none;
  cursor: pointer;
  box-shadow: none;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.row-action-btn:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: var(--bg-hover, var(--surface-hover));
  border-color: var(--border-strong);
  color: var(--text-primary, var(--ink));
}

.row-action-btn:focus-visible {
  outline: 2px solid var(--accent, var(--focus));
  outline-offset: 2px;
}

.row-action-btn:disabled,
.row-action-btn--disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.row-action-btn__icon {
  font-size: var(--text-base);
  line-height: 1;
  flex: none;
}

.row-action-btn__spin {
  animation: row-btn-spin 0.8s linear infinite;
}

@keyframes row-btn-spin {
  to {
    transform: rotate(360deg);
  }
}

.row-action-btn--primary {
  border-color: var(--tone-primary-border);
  background: var(--tone-primary-bg);
  color: var(--tone-primary-fg);
}

.row-action-btn--primary:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-primary-fg) 10%, var(--tone-primary-bg));
  border-color: var(--tone-primary-border);
  color: var(--tone-primary-fg);
}

.row-action-btn--success {
  border-color: var(--tone-success-border);
  background: var(--tone-success-bg);
  color: var(--tone-success-fg);
}

.row-action-btn--success:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-success-fg) 10%, var(--tone-success-bg));
  border-color: var(--tone-success-border);
  color: var(--tone-success-fg);
}

.row-action-btn--warning {
  border-color: var(--tone-warning-border);
  background: var(--tone-warning-bg);
  color: var(--tone-warning-fg);
}

.row-action-btn--warning:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-warning-fg) 10%, var(--tone-warning-bg));
  border-color: var(--tone-warning-border);
  color: var(--tone-warning-fg);
}

.row-action-btn--error {
  border-color: var(--tone-error-border);
  background: var(--tone-error-bg);
  color: var(--tone-error-fg);
}

.row-action-btn--error:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-error-fg) 10%, var(--tone-error-bg));
  border-color: var(--tone-error-border);
  color: var(--tone-error-fg);
}

.row-action-btn--info {
  border-color: var(--tone-info-border);
  background: var(--tone-info-bg);
  color: var(--tone-info-fg);
}

.row-action-btn--info:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-info-fg) 10%, var(--tone-info-bg));
  border-color: var(--tone-info-border);
  color: var(--tone-info-fg);
}

.row-action-btn--secondary {
  border-color: var(--tone-secondary-border);
  background: var(--tone-secondary-bg);
  color: var(--tone-secondary-fg);
}

.row-action-btn--secondary:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: color-mix(in srgb, var(--tone-secondary-fg) 10%, var(--tone-secondary-bg));
  border-color: var(--tone-secondary-border);
  color: var(--tone-secondary-fg);
}

.row-action-btn--active {
  background: var(--accent, var(--brand));
  border-color: transparent;
  color: var(--text-inverse, #ffffff);
}

.row-action-btn--active:hover:not(:disabled):not(.row-action-btn--disabled) {
  background: var(--accent-hover, var(--brand));
  border-color: transparent;
  color: var(--text-inverse, #ffffff);
}

.row-action-btn:disabled,
.row-action-btn--disabled {
  border-color: var(--border-subtle);
  background: var(--bg-elevated);
  color: var(--text-muted);
  opacity: 0.56;
  cursor: not-allowed;
}

@media (max-width: 640px) {
  .row-action-btn {
    height: auto;
    min-height: 44px;
  }
}
</style>
