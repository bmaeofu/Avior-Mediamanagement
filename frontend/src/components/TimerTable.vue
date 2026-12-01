<script setup lang="ts">
import { computed } from "vue";
import { t, tServer } from "../i18n";
import { formatServiceTime, formatServiceTimeOnly } from "../time";
import { timerDurationMinutes } from "../timerPolicy";
import type { TimerRecord } from "../types";
import { DataTable, RowActionBtn, StatusPill, type DataTableColumn } from "./ui";

const props = withDefaults(
  defineProps<{
    items: readonly TimerRecord[];
    title?: string;
    timezone?: string;
    paginated?: boolean;
    defaultPageSize?: number;
    emptyText?: string;
    // The timer list contains only open timers, so "Scheduled" would repeat in every row.
    // Callers that also show completed timers keep the column.
    showStatus?: boolean;
  }>(),
  {
    title: undefined,
    timezone: "Europe/Berlin",
    paginated: false,
    defaultPageSize: 50,
    emptyText: undefined,
    showStatus: true,
  },
);

const emit = defineEmits<{
  exclude: [timer: TimerRecord];
  text: [timer: TimerRecord];
  desc: [timer: TimerRecord];
  play: [timer: TimerRecord];
}>();

const AUDIO_HINTS: Record<string, string> = {
  epg: "Audio stated by the airing's EPG",
  library: "Audio of the existing recording",
  series: "Audio of the other episodes in the library",
  assumed: "Not stated by EPG or library - stereo assumed",
};

function audioHint(timer: TimerRecord): string {
  const key = AUDIO_HINTS[timer.audio_source ?? ""];
  return key ? t(key) : "";
}

function formatDate(value: string): string {
  return formatServiceTime(value, props.timezone);
}

function formatSlot(timer: TimerRecord): string {
  const start = formatServiceTimeOnly(timer.epg_start, props.timezone);
  const stop = formatServiceTimeOnly(timer.epg_stop, props.timezone);
  return `${start}–${stop}`;
}

function slotNote(timer: TimerRecord): string {
  return timer.epg_source === "journal" ? "" : t("timer window");
}

function runtime(timer: TimerRecord): string {
  const minutes = timerDurationMinutes(timer);
  return minutes === null ? "" : `${minutes} min`;
}

function stateLabel(timer: TimerRecord): string {
  return t(timer.recording ? "Recording" : timer.open ? "Scheduled" : "Completed");
}

function stateTone(timer: TimerRecord): "warning" | "success" | "secondary" {
  if (timer.recording) return "warning";
  if (timer.open) return "success";
  return "secondary";
}

function rowKey(timer: TimerRecord): string {
  return timer.guid || timer.timer_id;
}

const columns = computed<DataTableColumn<TimerRecord>[]>(() => {
  const cols: DataTableColumn<TimerRecord>[] = [
    {
      key: "programme",
      label: t("Programme"),
      sortBy: (row) => row.title || null,
    },
    {
      key: "year",
      label: t("Year"),
      numeric: true,
      align: "right",
      nowrap: true,
      width: "76px",
      sortBy: (row) => row.year ?? null,
    },
    {
      key: "audio",
      label: t("Audio"),
      nowrap: true,
      width: "76px",
      sortBy: (row) => row.audio || null,
    },
    {
      key: "start",
      label: t("Timer start"),
      nowrap: true,
      sortBy: (row) => {
        const ms = Date.parse(row.start);
        return Number.isFinite(ms) ? ms : null;
      },
    },
    {
      key: "channel",
      label: t("Channel and slot"),
      sortBy: (row) => row.channel_name || null,
    },
    {
      key: "reason",
      label: t("Programmed because"),
      cellClass: "timer-reason-cell",
      sortBy: (row) => tServer(row.reason) || null,
    },
  ];
  if (props.showStatus) {
    cols.push({
      key: "state",
      label: t("State"),
      nowrap: true,
      sortBy: (row) => stateLabel(row),
    });
  }
  return cols;
});
</script>

<template>
  <div v-if="title" class="table-card-header">
    <div class="timer-table-title">
      <h3>{{ title }}</h3>
      <StatusPill tone="neutral">{{ items.length }}</StatusPill>
    </div>
  </div>
  <DataTable
    :rows="items"
    :columns="columns"
    :row-key="rowKey"
    :paginated="paginated"
    :default-page-size="defaultPageSize"
    has-actions
    :empty-text="emptyText ?? t('No timers in this group.')"
  >
    <template #cell-programme="{ row }">
      <div class="dt-title timer-title-row">
        <span>{{ row.title }}</span>
        <StatusPill v-if="!showStatus && row.recording" tone="warning">
          {{ t("Recording") }}
        </StatusPill>
      </div>
      <span v-if="row.file_name" class="dt-subtitle">{{ row.file_name }}</span>
      <span v-else-if="row.subtitle" class="dt-subtitle">{{ row.subtitle }}</span>
      <span v-if="row.existing" class="dt-subtitle timer-path">{{ row.existing }}</span>
      <span class="dt-subtitle">{{ row.movie_key ?? t("Movie identity unresolved") }}</span>
    </template>

    <template #cell-year="{ row }">
      <template v-if="row.year !== null && row.year !== undefined">{{ row.year }}</template>
      <span v-else class="dt-empty-val">-</span>
    </template>

    <template #cell-audio="{ row }">
      <span v-if="row.audio" :title="audioHint(row)">{{ row.audio }}</span>
      <span v-else class="dt-empty-val" :title="audioHint(row)">-</span>
    </template>

    <template #cell-start="{ row }">
      <span class="dt-date">{{ formatDate(row.start) }}</span>
    </template>

    <template #cell-channel="{ row }">
      <div>{{ row.channel_name }}</div>
      <span class="dt-subtitle dt-nowrap">
        {{ formatSlot(row) }}
        <template v-if="runtime(row)"> · {{ runtime(row) }}</template>
        <template v-if="slotNote(row)"> · {{ slotNote(row) }}</template>
      </span>
    </template>

    <template #cell-reason="{ row }">
      <template v-if="tServer(row.reason)">{{ tServer(row.reason) }}</template>
      <span v-else class="dt-empty-val">-</span>
    </template>

    <template #cell-state="{ row }">
      <StatusPill :tone="stateTone(row)">
        {{ stateLabel(row) }}
      </StatusPill>
    </template>

    <template #actions="{ row }">
      <RowActionBtn
        v-if="(row.play ?? []).length"
        tone="primary"
        icon="mdi-play"
        :title="row.existing || ''"
        @click="emit('play', row)"
      >
        {{ t("Play") }}
      </RowActionBtn>
      <RowActionBtn
        v-if="row.description"
        tone="neutral"
        icon="mdi-text-box-outline"
        :title="t('Description of this airing')"
        @click="emit('desc', row)"
      >
        {{ t("DESC") }}
      </RowActionBtn>
      <RowActionBtn
        v-if="row.existing"
        tone="neutral"
        icon="mdi-file-document-multiple-outline"
        :title="row.existing"
        @click="emit('text', row)"
      >
        {{ t("RECINFO") }}
      </RowActionBtn>
      <RowActionBtn
        tone="error"
        icon="mdi-minus-circle-outline"
        @click="emit('exclude', row)"
      >
        {{ t("Exclude") }}
      </RowActionBtn>
    </template>
  </DataTable>
</template>

<style scoped>
.timer-table-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.timer-title-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.timer-path {
  font-family: var(--font-mono);
  color: var(--text-secondary);
  font-size: var(--text-xs);
}

:deep(.timer-reason-cell) {
  max-width: 340px;
  white-space: normal;
  overflow-wrap: anywhere;
  font-size: var(--text-sm);
}
</style>
