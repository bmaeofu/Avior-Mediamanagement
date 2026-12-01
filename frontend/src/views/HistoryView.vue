<script setup lang="ts">
import { computed } from "vue";
import { DataTable, SectionHeader, StatusPill, type DataTableColumn, type StatusTone } from "../components/ui";
import { actionColor, runDuration, runSeconds } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import { t, tServer } from "../i18n";
import type { HistoryEntry, RunSummary } from "../types";

const { core, dialogs } = useAppState();

function statusTone(status: string): StatusTone {
  const s = status.toLowerCase();
  if (s === "ok") return "success";
  if (s === "running" || s === "pending") return "info";
  if (s === "error") return "error";
  return actionColor(s) as StatusTone;
}

const runColumns = computed<DataTableColumn<RunSummary>[]>(() => [
  {
    key: "started",
    label: t("Started"),
    nowrap: true,
    defaultDesc: true,
    sortBy: (row) => row.started_at,
  },
  {
    key: "duration",
    label: t("Duration"),
    numeric: true,
    align: "right",
    nowrap: true,
    defaultDesc: true,
    sortBy: (row) => runSeconds(row),
  },
  {
    key: "status",
    label: t("Status"),
    sortBy: (row) => row.status,
  },
  {
    key: "trigger",
    label: t("Trigger"),
    sortBy: (row) => tServer(row.trigger),
  },
  {
    key: "added",
    label: t("Added"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.added,
  },
  {
    key: "edited",
    label: t("Edited"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.edited,
  },
  {
    key: "deleted",
    label: t("Deleted"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.deleted,
  },
  {
    key: "skipped",
    label: t("Skipped"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.skipped,
  },
  {
    key: "managed",
    label: t("Managed"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.managed_timers,
  },
  {
    key: "events",
    label: t("Events"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.epg_events,
  },
  {
    key: "library",
    label: t("Library"),
    numeric: true,
    align: "right",
    defaultDesc: true,
    sortBy: (row) => row.library_movies,
  },
]);

const historyColumns = computed<DataTableColumn<HistoryEntry>[]>(() => [
  {
    key: "updated",
    label: t("Updated"),
    nowrap: true,
    defaultDesc: true,
    sortBy: (row) => row.updated_at,
  },
  {
    key: "action",
    label: t("Action"),
    nowrap: true,
    sortBy: (row) => row.action,
  },
  {
    key: "status",
    label: t("Outcome"),
    sortBy: (row) => row.status,
  },
  {
    key: "movie",
    label: t("Movie"),
    sortBy: (row) => row.movie_key,
  },
  {
    key: "operation",
    label: t("Operation / event"),
    sortBy: (row) => `${row.operation_id} ${row.event_key}`,
  },
]);
</script>

<template>
  <div class="view-stack history-view">
    <section class="history-section view-stack">
      <SectionHeader
        :title="t('Run history')"
        :eyebrow="t('Reconciliation runs')"
        :help-text="t('One row per cycle. Open a run to see its phase timings, its conflicts and the timer operations it performed.')"
      >
        <template #actions>
          <StatusPill tone="neutral">{{ t("{count} runs", { count: core.runs.value.length }) }}</StatusPill>
        </template>
      </SectionHeader>

      <v-card class="content-card table-card">
        <div class="table-card-header">
          <div class="table-card-title">
            <h3>{{ t("Reconciliation runs") }}</h3>
            <StatusPill tone="neutral">{{ t("{count} runs", { count: core.runs.value.length }) }}</StatusPill>
          </div>
        </div>
        <DataTable
          :rows="core.runs.value"
          :columns="runColumns"
          row-key="run_id"
          initial-sort-key="started"
          :initial-sort-desc="true"
          paginated
          :default-page-size="50"
          row-clickable
          :empty-text="t('No cycle has been recorded yet.')"
          @row-click="(row) => dialogs.openRun(row.run_id)"
        >
          <template #cell-started="{ row }">
            {{ core.formatDate(row.started_at) }}
          </template>
          <template #cell-duration="{ row }">
            <template v-if="(runSeconds(row) ?? -1) >= 0">{{ runDuration(row) }}</template>
            <span v-else class="dt-empty-val">-</span>
          </template>
          <template #cell-status="{ row }">
            <StatusPill :tone="statusTone(row.status)">{{ tServer(row.status) }}</StatusPill>
            <span v-if="row.error" class="table-subtitle error-text">{{ tServer(row.error) }}</span>
          </template>
          <template #cell-trigger="{ row }">
            {{ tServer(row.trigger) }}
          </template>
          <template #cell-added="{ row }">{{ row.added }}</template>
          <template #cell-edited="{ row }">{{ row.edited }}</template>
          <template #cell-deleted="{ row }">{{ row.deleted }}</template>
          <template #cell-skipped="{ row }">{{ row.skipped }}</template>
          <template #cell-managed="{ row }">
            <template v-if="row.managed_timers !== null && row.managed_timers !== undefined">
              {{ row.managed_timers }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>
          <template #cell-events="{ row }">
            <template v-if="row.epg_events !== null && row.epg_events !== undefined">
              {{ row.epg_events }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>
          <template #cell-library="{ row }">
            <template v-if="row.library_movies !== null && row.library_movies !== undefined">
              {{ row.library_movies }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>
        </DataTable>
      </v-card>
    </section>

    <section class="history-section view-stack">
      <SectionHeader
        :title="t('Timer operations')"
        :eyebrow="t('Persistent mutation journal')"
        :help-text="t('The newest entries of the durable journal across all runs. Sensitive payloads are not exposed.')"
      >
        <template #actions>
          <StatusPill tone="neutral">{{ t("{count} entries", { count: core.history.value.length }) }}</StatusPill>
        </template>
      </SectionHeader>

      <v-card class="content-card table-card">
        <div class="table-card-header">
          <div class="table-card-title">
            <h3>{{ t("Persistent mutation journal") }}</h3>
            <StatusPill tone="neutral">{{ t("{count} entries", { count: core.history.value.length }) }}</StatusPill>
          </div>
        </div>
        <DataTable
          :rows="core.history.value"
          :columns="historyColumns"
          row-key="operation_id"
          initial-sort-key="updated"
          :initial-sort-desc="true"
          paginated
          :default-page-size="50"
          :empty-text="t('No timer mutations have been recorded yet.')"
        >
          <template #cell-updated="{ row }">
            {{ core.formatDate(row.updated_at) }}
          </template>
          <template #cell-action="{ row }">
            <StatusPill tone="neutral">{{ tServer(row.action) }}</StatusPill>
          </template>
          <template #cell-status="{ row }">
            <StatusPill :tone="statusTone(row.status)">{{ tServer(row.status) }}</StatusPill>
            <span v-if="row.error" class="table-subtitle error-text">{{ tServer(row.error) }}</span>
          </template>
          <template #cell-movie="{ row }">
            {{ row.movie_key }}
          </template>
          <template #cell-operation="{ row }">
            <span>{{ row.operation_id }}</span>
            <span v-if="row.event_key" class="table-subtitle">{{ row.event_key }}</span>
          </template>
        </DataTable>
      </v-card>
    </section>
  </div>
</template>

<style scoped>
.history-section {
  min-width: 0;
}

.table-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
