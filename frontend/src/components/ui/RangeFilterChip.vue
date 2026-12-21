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

function display(value: RangeValue): string {
  if (value === null || value === "") return "";
  if (props.kind === "date") {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value));
    if (match) return `${match[3]}.${match[2]}.${match[1]}`;
  }
  return String(value);
}

const summary = computed(() => {
  const from = display(props.from);
  const to = display(props.to);
  const unit = props.unit ? ` ${props.unit}` : "";
  if (from && to) return `${from}–${to}${unit}`;
  if (from) return `≥ ${from}${unit}`;
  if (to) return `≤ ${to}${unit}`;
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
  <div class="range-filter-chip">
    <v-menu v-model="open" :close-on-content-click="false" location="bottom start">
      <template #activator="{ props: activator }">
        <v-btn
          v-bind="activator"
          block
          density="compact"
          variant="outlined"
          :color="active ? 'primary' : undefined"
          class="range-chip"
          :aria-label="`${label}: ${summary}`"
        >
          <span class="range-chip-label">{{ label }}</span>
          <span class="range-chip-value">{{ summary }}</span>
        </v-btn>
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
  </div>
</template>

<style scoped>
.range-chip {
  justify-content: space-between;
  gap: 6px;
  text-transform: none;
  letter-spacing: normal;
  min-height: 40px;
}

.range-chip-label,
.range-chip-value {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.range-chip-label {
  color: var(--text-secondary, var(--muted));
}

.range-chip-value {
  font-weight: 600;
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
