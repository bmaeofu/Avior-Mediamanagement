<script setup lang="ts">
import { t } from "../../i18n";
import RowActionBtn from "./RowActionBtn.vue";

export interface RowOptionItem {
  label: string;
  icon?: string;
  tone?: "default" | "error";
  disabled?: boolean;
  title?: string;
  onClick: () => void;
}

defineProps<{
  items: RowOptionItem[];
  label?: string;
}>();
</script>

<template>
  <v-menu v-if="items.length" location="bottom end" offset="6">
    <template #activator="{ props: menuProps }">
      <RowActionBtn
        tone="neutral"
        icon="mdi-dots-horizontal"
        v-bind="menuProps"
      >
        {{ label ?? t("Options") }}
      </RowActionBtn>
    </template>
    <v-list density="compact" class="row-options-list">
      <v-list-item
        v-for="(item, index) in items"
        :key="index"
        :prepend-icon="item.icon"
        :disabled="item.disabled"
        :title="item.label"
        :class="{ 'row-options-item--error': item.tone === 'error' }"
        @click="item.onClick()"
      />
    </v-list>
  </v-menu>
</template>

<style scoped>
.row-options-list {
  min-width: 168px;
}

.row-options-item--error {
  color: var(--destroy);
}
</style>
