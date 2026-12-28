<script setup lang="ts" generic="V extends keyof SearchPresets">
import { onBeforeUnmount, onDeactivated, ref } from "vue";
import { useAiSearch, type SearchPresets } from "../composables/useAiSearch";
import { t } from "../i18n";
import { RowActionBtn } from "./ui";

const props = defineProps<{ view: V; apply: (preset: SearchPresets[V]) => void }>();
const expanded = ref(false);
const text = ref("");
const { busy, error, unsupported, submit, cancel } = useAiSearch(props.view, props.apply);

function toggle(): void {
  expanded.value = !expanded.value;
  if (!expanded.value) cancel();
}

onBeforeUnmount(cancel);
onDeactivated(cancel);
</script>

<template>
  <div class="ai-search">
    <RowActionBtn
      icon="mdi-text-search"
      :active="expanded"
      :aria-expanded="expanded"
      @click="toggle"
    >
      {{ t("AI search") }}
    </RowActionBtn>
    <template v-if="expanded">
      <v-text-field
        v-model="text"
        class="ai-search__input"
        :label="t('Describe what you want to find')"
        density="compact"
        maxlength="2000"
        hide-details
        autofocus
        :readonly="busy"
        @keydown.enter.prevent="!$event.isComposing && submit(text)"
      />
      <RowActionBtn
        icon="mdi-magnify"
        tone="primary"
        :disabled="!text.trim()"
        :loading="busy"
        @click="submit(text)"
      >
        {{ t("Apply") }}
      </RowActionBtn>
      <v-alert v-if="error" type="error" variant="tonal" density="compact">
        {{ error }}
      </v-alert>
      <v-alert v-if="unsupported.length" type="warning" variant="tonal" density="compact">
        {{ t("Not applied: {criteria}", { criteria: unsupported.join(", ") }) }}
      </v-alert>
    </template>
  </div>
</template>

<style scoped>
.ai-search {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}
.ai-search__input {
  min-width: 0;
  flex: 1 1 18rem;
}
.ai-search .v-alert {
  flex-basis: 100%;
  overflow-wrap: anywhere;
}
</style>
