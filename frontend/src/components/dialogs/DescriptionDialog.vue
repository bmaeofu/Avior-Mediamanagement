<script setup lang="ts">
import { t } from "../../i18n";

withDefaults(
  defineProps<{
    modelValue: boolean;
    title: string;
    subtitle?: string;
    text: string;
  }>(),
  {
    subtitle: "",
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
}>();
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="760"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span class="desc-title">{{ title }}</span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="emit('update:modelValue', false)"
        />
      </v-card-title>
      <v-card-text class="dialog-body">
        <p v-if="subtitle" class="muted small-note desc-subtitle">{{ subtitle }}</p>
        <pre class="sidecar-text">{{ text }}</pre>
      </v-card-text>
      <v-card-actions class="dialog-footer">
        <v-spacer />
        <v-btn variant="text" rounded="pill" @click="emit('update:modelValue', false)">
          {{ t("Close") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.dialog-shell {
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}

.dialog-header {
  padding: 18px 24px;
  border-bottom: 1px solid var(--border-subtle);
}

.desc-title {
  min-width: 0;
  white-space: normal;
  line-height: 1.35;
}

.dialog-body {
  padding: 18px 24px;
  display: grid;
  gap: 12px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.desc-subtitle {
  margin: 0;
}
</style>
