<script setup lang="ts">
withDefaults(
  defineProps<{
    message: string;
    icon?: string;
    compact?: boolean;
  }>(),
  {
    icon: "mdi-inbox-outline",
    compact: false,
  },
);
</script>

<template>
  <div class="empty-box" :class="{ 'empty-box--compact': compact }">
    <span v-if="icon && !compact" class="empty-box__badge" aria-hidden="true">
      <i :class="['mdi', icon, 'empty-box__icon']" />
    </span>
    <p class="empty-box__message">{{ message }}</p>
    <div v-if="$slots.action" class="empty-box__action">
      <slot name="action" />
    </div>
  </div>
</template>

<style scoped>
.empty-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 40px 24px;
  color: var(--text-muted, var(--muted));
  text-align: center;
}

.empty-box--compact {
  flex-direction: row;
  justify-content: flex-start;
  gap: 8px;
  padding: 10px 6px;
  text-align: left;
}

.empty-box__badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border-radius: var(--radius-pill);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-muted, var(--muted));
}

.empty-box__icon {
  font-size: var(--text-xl);
  line-height: 1;
  opacity: 0.85;
}

.empty-box__message {
  margin: 0;
  max-width: 420px;
  font-size: var(--text-sm);
  line-height: 1.5;
  color: var(--text-muted, var(--muted));
}

.empty-box--compact .empty-box__message {
  max-width: none;
  font-size: var(--text-sm);
}

.empty-box__action {
  margin-top: 4px;
}
</style>
