<script setup lang="ts" generic="V extends string">
/// The sub-tabs of a page. Every view puts them first, above its page header.
defineProps<{
  modelValue: V;
  items: readonly { value: V; label: string }[];
  label: string;
}>();

const emit = defineEmits<{
  "update:modelValue": [value: V];
}>();
</script>

<template>
  <div class="subtab-bar">
    <div class="segmented" role="tablist" :aria-label="label">
      <button
        v-for="item in items"
        :key="item.value"
        type="button"
        role="tab"
        class="segmented-btn"
        :class="{ active: item.value === modelValue }"
        :aria-selected="item.value === modelValue"
        @click="emit('update:modelValue', item.value)"
      >
        {{ item.label }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.subtab-bar {
  display: flex;
  align-items: center;
  min-width: 0;
}

.subtab-bar .segmented {
  max-width: 100%;
}

@media (max-width: 640px) {
  .subtab-bar,
  .subtab-bar .segmented {
    width: 100%;
  }

  /* Below the title line, so the info button stays beside the title. */
  .subtab-bar {
    order: 1;
  }

  .subtab-bar .segmented {
    border-radius: var(--radius-md);
  }

  .subtab-bar .segmented-btn {
    flex: 1 1 auto;
    min-width: 0;
    padding-inline: 8px;
    white-space: normal;
  }
}
</style>
