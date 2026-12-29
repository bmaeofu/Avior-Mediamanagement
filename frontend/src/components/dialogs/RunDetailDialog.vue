<script setup lang="ts">
import { computed } from "vue";
import { t, tServer } from "../../i18n";
import { formatServiceTime } from "../../time";
import type { RunDetail, RunOperation } from "../../types";
import DataTable from "../ui/DataTable.vue";
import StatusPill from "../ui/StatusPill.vue";
import type { DataTableColumn, StatusTone } from "../ui/types";

interface PhaseRow {
  phase: string;
  seconds: number;
}

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    run: RunDetail | null;
    loading?: boolean;
    timezone?: string;
  }>(),
  {
    loading: false,
    timezone: "Europe/Berlin",
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
}>();

function statusTone(status: string): StatusTone {
  const s = status.toLowerCase();
  if (s === "ok" || s === "committed" || s === "added") return "success";
  if (s === "error" || s === "failed" || s === "deleted") return "error";
  if (s === "running" || s === "pending") return "info";
  if (s === "edited" || s === "warning") return "warning";
  return "neutral";
}

function formatRunDuration(run: RunDetail): string {
  if (!run.finished_at) return "—";
  const start = Date.parse(run.started_at);
  const end = Date.parse(run.finished_at);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return "—";
  const seconds = (end - start) / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const mins = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  return `${mins}m ${rem}s`;
}

const phaseRows = computed<PhaseRow[]>(() => {
  if (!props.run?.sections) return [];
  return Object.entries(props.run.sections).map(([phase, seconds]) => ({
    phase,
    seconds,
  }));
});

const phaseColumns = computed<DataTableColumn<PhaseRow>[]>(() => [
  { key: "phase", label: t("Phase"), grow: true, sortBy: (r) => r.phase },
  {
    key: "seconds",
    label: t("Seconds"),
    numeric: true,
    sortBy: (r) => r.seconds,
  },
]);

const operationColumns = computed<DataTableColumn<RunOperation>[]>(() => [
  { key: "action", label: t("Action"), sortBy: (r) => r.action },
  { key: "status", label: t("Outcome"), sortBy: (r) => r.status },
  { key: "movie_key", label: t("Movie"), grow: true, sortBy: (r) => r.movie_key },
  { key: "event_key", label: t("Event"), grow: true, sortBy: (r) => r.event_key },
]);
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="920"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span>{{ t("Cycle {id}", { id: run?.run_id.slice(0, 8) ?? "" }) }}</span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="emit('update:modelValue', false)"
        />
      </v-card-title>

      <v-card-text class="dialog-body">
        <div v-if="loading" class="empty-state">{{ t("Loading…") }}</div>
        <div v-else-if="run" class="run-detail-body">
          <div class="run-detail-meta">
            <span>{{ formatServiceTime(run.started_at, timezone) }}</span>
            <span>·</span>
            <span>{{ tServer(run.trigger) }}</span>
            <StatusPill :tone="statusTone(run.status)">{{ tServer(run.status) }}</StatusPill>
          </div>

          <dl class="summary-dl">
            <div class="summary-dl-item">
              <dt>{{ t("Duration") }}</dt>
              <dd>{{ formatRunDuration(run) }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Events") }}</dt>
              <dd>{{ run.epg_events ?? "—" }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Added") }}</dt>
              <dd>{{ run.added }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Edited") }}</dt>
              <dd>{{ run.edited }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Deleted") }}</dt>
              <dd>{{ run.deleted }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Skipped") }}</dt>
              <dd>{{ run.skipped }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Managed timers") }}</dt>
              <dd>{{ run.managed_timers ?? "—" }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Library") }}</dt>
              <dd>{{ run.library_movies ?? "—" }}</dd>
            </div>
            <div class="summary-dl-item">
              <dt>{{ t("Conflicts") }}</dt>
              <dd>{{ run.conflicts.length }}</dd>
            </div>
          </dl>

          <section class="run-detail-section">
            <p class="eyebrow">{{ t("PHASES") }}</p>
            <DataTable
              :rows="phaseRows"
              :columns="phaseColumns"
              row-key="phase"
              initial-sort-key="seconds"
              :initial-sort-desc="true"
              :empty-text="t('No timings recorded.')"
            >
              <template #cell-seconds="{ row }">
                {{ row.seconds.toFixed(2) }}
              </template>
            </DataTable>
          </section>

          <section v-if="run.error" class="run-detail-section">
            <p class="eyebrow">{{ t("ERROR") }}</p>
            <p class="error-text">{{ tServer(run.error) }}</p>
            <pre v-if="run.error_detail" class="run-trace">{{ run.error_detail }}</pre>
          </section>

          <section v-if="run.conflicts.length" class="run-detail-section">
            <p class="eyebrow">{{ t("CONFLICTS") }}</p>
            <ul class="run-conflicts">
              <li v-for="conflict in run.conflicts" :key="conflict">{{ conflict }}</li>
            </ul>
          </section>

          <section class="run-detail-section">
            <p class="eyebrow">
              {{ t("OPERATIONS ({count})", { count: run.operations.length }) }}
            </p>
            <DataTable
              :rows="run.operations"
              :columns="operationColumns"
              row-key="operation_id"
              :paginated="run.operations.length > 50"
              :default-page-size="50"
              :empty-text="t('This cycle changed no timer.')"
            >
              <template #cell-action="{ row }">
                <StatusPill tone="neutral">{{ tServer(row.action) }}</StatusPill>
              </template>
              <template #cell-status="{ row }">
                <StatusPill :tone="statusTone(row.status)">{{ tServer(row.status) }}</StatusPill>
                <span v-if="row.error" class="table-subtitle error-text">{{ tServer(row.error) }}</span>
              </template>
            </DataTable>
          </section>
        </div>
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

.dialog-body {
  padding: 18px 24px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.run-detail-body {
  display: grid;
  gap: 16px;
}

.run-detail-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: var(--text-sm);
  color: var(--text-muted);
}

.run-detail-section {
  display: grid;
  gap: 8px;
}
</style>
