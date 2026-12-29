<script lang="ts">
function filterValues(value: string | null): string[] {
  return value ? value.split("|").map((part) => part.trim()).filter(Boolean) : [];
}

export function multiFilterText(value: string | null): string {
  return filterValues(value).join(", ");
}
</script>

<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{ modelValue: string | null }>();
const emit = defineEmits<{ "update:modelValue": [value: string | null] }>();
const selection = computed({
  get: () => filterValues(props.modelValue),
  set: (values: string[] | null) => emit("update:modelValue", values?.join("|") || null),
});
</script>

<template>
  <v-select v-model="selection" multiple chips closable-chips clearable />
</template>
