<script setup lang="ts">
import { t } from "../../i18n";

withDefaults(
  defineProps<{
    modelValue: boolean;
    title: string;
    message?: string;
    confirmLabel?: string;
    cancelLabel?: string;
    confirmColor?: string;
    loading?: boolean;
    maxWidth?: number | string;
    persistent?: boolean;
  }>(),
  {
    message: "",
    confirmLabel: undefined,
    cancelLabel: undefined,
    confirmColor: "primary",
    loading: false,
    maxWidth: 520,
    persistent: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  confirm: [];
  cancel: [];
}>();

function close(): void {
  emit("cancel");
  emit("update:modelValue", false);
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    :max-width="maxWidth"
    :persistent="persistent || loading"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="confirm-card">
      <v-card-title>{{ title }}</v-card-title>
      <v-card-text>
        <p v-if="message" class="confirm-message">{{ message }}</p>
        <slot />
      </v-card-text>
      <v-card-actions class="dialog-footer">
        <slot name="leading-actions" />
        <v-spacer />
        <v-btn variant="text" :disabled="loading" @click="close">
          {{ cancelLabel ?? t("Cancel") }}
        </v-btn>
        <slot name="extra-actions" />
        <v-btn :color="confirmColor" variant="flat" :loading="loading" @click="emit('confirm')">
          {{ confirmLabel ?? t("Confirm") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.confirm-message {
  margin: 0;
  font-size: var(--text-base);
  line-height: 1.5;
  color: var(--ink-secondary);
}
</style>
