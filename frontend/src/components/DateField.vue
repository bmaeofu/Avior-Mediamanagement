<script setup lang="ts">
/// A date field with a real calendar behind it. The native `type="date"` input
/// rendered as plain text in some browsers and offered no picker at all, which is
/// the one thing a date field has to do.
///
/// Opening the calendar with an empty field starts on today: the operator looks
/// for a date near the present, never for one in last year's month.
import { computed, ref } from "vue";

import { locale, t } from "../i18n";
import { useAppState } from "../composables/useAppState";
import { todayInZone } from "../time";

const props = defineProps<{
  modelValue: string;
  label: string;
}>();

// A class written at the call site belongs on the field, so the filter grid can
// size it; the menu wrapper is no grid item.
defineOptions({ inheritAttrs: false });
const emit = defineEmits<{ "update:modelValue": [value: string] }>();

const { config } = useAppState();

function today(): string {
  return todayInZone(config.config.value?.timer.timezone ?? "Europe/Berlin");
}

const open = ref(false);
const focused = ref(false);
const draft = ref(props.modelValue || today());

const display = computed(() => {
  if (!props.modelValue) return "";
  const [year, month, day] = props.modelValue.split("-");
  return year && month && day ? `${day}.${month}.${year}` : props.modelValue;
});

const pickerLocale = computed(() => (locale.value === "de" ? "de" : "en"));

function onOpen(value: boolean): void {
  open.value = value;
  if (value) draft.value = props.modelValue || today();
}

/// Vuetify returns the picked day as an ISO string, a `Date`, or an array for
/// range selections. Normalize every shape to `YYYY-MM-DD`.
function toIsoDate(value: unknown): string {
  if (typeof value === "string") return value.slice(0, 10);
  if (value instanceof Date) {
    const month = String(value.getMonth() + 1).padStart(2, "0");
    const day = String(value.getDate()).padStart(2, "0");
    return `${value.getFullYear()}-${month}-${day}`;
  }
  if (Array.isArray(value) && value.length) return toIsoDate(value[0]);
  return "";
}

function choose(value: unknown): void {
  emit("update:modelValue", toIsoDate(value));
  open.value = false;
}

function pickToday(): void {
  choose(today());
}

function clear(): void {
  choose("");
}
</script>

<template>
  <v-menu :model-value="open" :close-on-content-click="false" location="bottom start" offset="6" @update:model-value="onOpen">
    <template #activator="{ props: activator }">
      <v-text-field
        v-bind="{ ...activator, ...$attrs }"
        class="date-field"
        :model-value="display"
        :label="label"
        :placeholder="focused || open ? t('DD.MM.YYYY') : undefined"
        readonly
        variant="outlined"
        density="compact"
        hide-details
        append-inner-icon="mdi-calendar"
        @focus="focused = true"
        @blur="focused = false"
      />
    </template>
    <v-card class="date-card">
      <!-- Only the handler: `v-model` plus a handler made the picker emit twice
           for one click, and the search ran twice. -->
      <v-date-picker
        :model-value="draft"
        :locale="pickerLocale"
        show-adjacent-months
        hide-header
        color="primary"
        @update:model-value="(value) => choose(value as string)"
      />
      <div class="date-actions">
        <v-btn variant="text" size="small" prepend-icon="mdi-calendar-today" @click="pickToday">{{ t("Today") }}</v-btn>
        <v-btn
          icon="mdi-filter-remove-outline"
          variant="text"
          size="small"
          :title="t('Clear')"
          :aria-label="t('Clear')"
          @click="clear"
        />
      </div>
    </v-card>
  </v-menu>
</template>

<style scoped>
.date-field {
  min-width: 155px;
}

.date-field :deep(.v-field) {
  min-height: 40px;
}

.date-card {
  padding: 8px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  color: var(--text-primary);
  box-shadow: var(--shadow-popover);
}

.date-card :deep(.v-date-picker) {
  background: transparent;
  color: var(--text-primary);
}

.date-actions {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 6px 4px;
  border-top: 1px solid var(--border-subtle);
}
</style>
