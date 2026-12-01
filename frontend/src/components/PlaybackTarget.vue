<script setup lang="ts">
/// The playback target is a device fact, not a form field: the browser already
/// knows whether it runs on Android, and a Windows click cannot be an intent://.
/// It is chosen automatically and only shown as a small link, so an override
/// stays possible without asking the operator to decide something we can detect.
import { t } from "../i18n";

defineProps<{ targets: string[]; modelValue: string }>();
const emit = defineEmits<{ "update:modelValue": [value: string] }>();

function choose(name: string): void {
  emit("update:modelValue", name);
}
</script>

<template>
  <v-menu v-if="targets.length > 1" location="bottom end">
    <template #activator="{ props }">
      <button type="button" class="target-link" v-bind="props">
        {{ t("Playback") }}: {{ modelValue }}
      </button>
    </template>
    <v-list density="compact">
      <v-list-item
        v-for="name in targets"
        :key="name"
        :title="name"
        :active="name === modelValue"
        @click="choose(name)"
      />
    </v-list>
  </v-menu>
</template>

<style scoped>
.target-link {
  background: none;
  border: none;
  padding: 0;
  font-size: var(--text-xs);
  color: var(--muted);
  cursor: pointer;
  text-decoration: underline dotted;
}
.target-link:hover {
  color: var(--accent);
}
</style>
