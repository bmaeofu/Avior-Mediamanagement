<script setup lang="ts">
/// One chip for a from/to filter pair. The two original controls live in a
/// popover, so a range costs one grid cell instead of two while every value
/// stays visible in the chip and reachable with the keyboard.
import { computed, ref } from "vue";

import DateField from "../DateField.vue";
import { t } from "../../i18n";

type RangeKind = "date" | "number" | "select";
type RangeValue = string | number | null;

const props = withDefaults(
  defineProps<{
    label: string;
    kind?: RangeKind;
    from: RangeValue;
    to: RangeValue;
    items?: (string | number)[];
    min?: number;
    max?: number;
    step?: number;
    unit?: string;
  }>(),
  {
    kind: "select",
    items: () => [],
    min: undefined,
    max: undefined,
    step: undefined,
    unit: "",
  },
);

const emit = defineEmits<{
  "update:from": [value: RangeValue];
  "update:to": [value: RangeValue];
}>();

const open = ref(false);

const active = computed(
  () => (props.from !== null && props.from !== "") || (props.to !== null && props.to !== ""),
);

function dateParts(value: RangeValue): [string, string, string] | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value ?? ""));
  return match ? [match[1], match[2], match[3]] : null;
}

function display(value: RangeValue): string {
  const parts = dateParts(value);
  return parts ? `${parts[2]}.${parts[1]}.${parts[0]}` : String(value ?? "");
}

const fullSummary = computed(() => {
  const from = display(props.from);
  const to = display(props.to);
  const unit = props.unit ? ` ${props.unit}` : "";
  if (from && to) return `${from}–${to}${unit}`;
  if (from) return `≥ ${from}${unit}`;
  if (to) return `≤ ${to}${unit}`;
  return "—";
});

const summary = computed(() => {
  if (props.kind !== "date") return fullSummary.value;
  const from = dateParts(props.from);
  const to = dateParts(props.to);
  const short = (parts: [string, string, string]) => `${parts[2]}.${parts[1]}.`;
  if (from && to) {
    if (from[0] === to[0]) return `${short(from)}–${display(props.to)}`;
    return `${from[2]}.${from[1]}.${from[0].slice(2)}–${to[2]}.${to[1]}.${to[0].slice(2)}`;
  }
  if (from) return `≥ ${display(props.from)}`;
  if (to) return `≤ ${display(props.to)}`;
  return "—";
});

function normalize(value: unknown): RangeValue {
  if (value === null || value === undefined || value === "") return null;
  if (props.kind === "number") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return String(value);
}

function setFrom(value: unknown): void {
  emit("update:from", normalize(value));
}

function setTo(value: unknown): void {
  emit("update:to", normalize(value));
}

function clear(): void {
  emit("update:from", null);
  emit("update:to", null);
  open.value = false;
}
</script>

<template>
  <v-menu v-model="open" :close-on-content-click="false" location="bottom start">
    <template #activator="{ props: activator }">
      <div v-bind="activator" class="range-filter-chip range-chip-anchor">
        <v-text-field
          :model-value="summary"
          :label="label"
          variant="outlined"
          density="compact"
          hide-details
          readonly
          :color="active ? 'primary' : undefined"
          append-inner-icon="mdi-menu-down"
          class="range-chip-field"
          :aria-label="`${label}: ${fullSummary}`"
          :title="`${label}: ${fullSummary}`"
          @keydown.enter.prevent="open = true"
          @keydown.space.prevent="open = true"
        />
      </div>
    </template>
      <v-card class="range-filter-popover" elevation="8">
        <v-card-text class="range-filter-fields">
          <template v-if="kind === 'date'">
            <DateField
              :model-value="from === null ? '' : String(from)"
              :label="t('From')"
              @update:model-value="setFrom"
            />
            <DateField
              :model-value="to === null ? '' : String(to)"
              :label="t('To')"
              @update:model-value="setTo"
            />
          </template>
          <template v-else-if="kind === 'number'">
            <v-text-field
              :model-value="from"
              type="number"
              :min="min"
              :max="max"
              :step="step"
              :suffix="unit || undefined"
              :label="t('From')"
              density="compact"
              hide-details
              clearable
              @update:model-value="setFrom"
            />
            <v-text-field
              :model-value="to"
              type="number"
              :min="min"
              :max="max"
              :step="step"
              :suffix="unit || undefined"
              :label="t('To')"
              density="compact"
              hide-details
              clearable
              @update:model-value="setTo"
            />
          </template>
          <template v-else>
            <v-select
              :model-value="from"
              :items="items"
              :label="t('From')"
              density="compact"
              hide-details
              clearable
              @update:model-value="setFrom"
            />
            <v-select
              :model-value="to"
              :items="items"
              :label="t('To')"
              density="compact"
              hide-details
              clearable
              @update:model-value="setTo"
            />
          </template>
        </v-card-text>
        <v-card-actions class="range-filter-actions">
          <v-btn size="small" variant="text" @click="clear">{{ t("Clear") }}</v-btn>
          <v-btn size="small" color="primary" variant="tonal" @click="open = false">
            {{ t("Done") }}
          </v-btn>
        </v-card-actions>
      </v-card>
  </v-menu>
</template>

<style scoped>
.range-chip-anchor {
  width: 100%;
}

.range-chip-field {
  cursor: pointer;
}

.range-chip-field :deep(.v-field) {
  cursor: pointer;
}

.range-chip-field :deep(input) {
  cursor: pointer;
  text-overflow: ellipsis;
}

.range-filter-popover {
  width: 280px;
  padding: 4px;
}

.range-filter-fields {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.range-filter-actions {
  justify-content: flex-end;
  gap: 8px;
}
</style>
