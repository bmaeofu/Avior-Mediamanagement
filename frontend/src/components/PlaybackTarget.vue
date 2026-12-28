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
  <v-menu v-if="targets.length > 1" location="bottom end" offset="6">
    <template #activator="{ props }">
      <button type="button" class="target-link" v-bind="props">
        <span>{{ t("Playback") }}: {{ modelValue }}</span>
        <i class="mdi mdi-chevron-down target-link__caret" aria-hidden="true" />
      </button>
    </template>
    <v-list density="compact" min-width="150">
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
  display: inline-flex;
  align-items: center;
  gap: 3px;
  background: none;
  border: none;
  padding: 2px 4px;
  border-radius: 6px;
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
  cursor: pointer;
  text-decoration: underline dotted;
  transition: color 0.12s ease, background-color 0.12s ease;
}
.target-link:hover {
  color: var(--accent);
  background: var(--bg-hover);
}
.target-link__caret {
  font-size: var(--text-base);
  line-height: 1;
  color: var(--text-muted, var(--muted));
  text-decoration: none;
}
.target-link:hover .target-link__caret {
  color: var(--accent);
}
</style>
