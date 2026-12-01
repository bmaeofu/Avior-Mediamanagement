<script setup lang="ts">
withDefaults(
  defineProps<{
    path: string;
    label?: string;
    maxWidth?: string;
  }>(),
  {
    label: undefined,
    maxWidth: "100%",
  },
);
</script>

<template>
  <span class="path-badge" :style="{ maxWidth }" :title="path">
    <span v-if="label" class="path-badge__label">{{ label }}</span>
    <code class="path-badge__code">{{ path }}</code>
  </span>
</template>

<style scoped>
.path-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-code, var(--surface-subtle));
  border: 1px solid var(--border-subtle, var(--border));
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  line-height: 1.35;
  color: var(--text-secondary, var(--path));
  vertical-align: middle;
}

.path-badge__label {
  font-family: var(--font-sans);
  font-weight: 600;
  color: var(--text-primary, var(--ink-secondary));
  white-space: nowrap;
  flex: none;
}

.path-badge__code {
  font-family: var(--font-mono);
  font-size: inherit;
  color: inherit;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
  flex: 1 1 auto;
}
</style>
