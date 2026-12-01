<script setup lang="ts">
import { computed } from "vue";
import type { LogEntry } from "../api";
import DateField from "../components/DateField.vue";
import {
  DataTable,
  FilterBar,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { useAppState } from "../composables/useAppState";
import { t, tServer } from "../i18n";

const { core, log } = useAppState();

function levelRank(level: string): number {
  if (level === "error") return 3;
  if (level === "warning") return 2;
  return 1;
}

function logLevelTone(level: string): StatusTone {
  if (level === "error") return "error";
  if (level === "warning") return "warning";
  return "info";
}

const logColumns = computed<DataTableColumn<LogEntry>[]>(() => [
  {
    key: "when",
    label: t("When"),
    nowrap: true,
    defaultDesc: true,
    sortBy: (row) => row.last_seen_at,
  },
  {
    key: "level",
    label: t("Class"),
    nowrap: true,
    defaultDesc: true,
    sortBy: (row) => levelRank(row.level),
  },
  {
    key: "area",
    label: t("Area"),
    nowrap: true,
    sortBy: (row) => row.area,
  },
  {
    key: "message",
    label: t("Message"),
    sortBy: (row) => row.message,
  },
  {
    key: "count",
    label: t("Count"),
    numeric: true,
    defaultDesc: true,
    sortBy: (row) => row.occurrences,
  },
]);

function onSinceChange(value: string): void {
  log.logSince.value = value;
  void log.loadLog(true);
}

function onUntilChange(value: string): void {
  log.logUntil.value = value;
  void log.loadLog(true);
}

function onAreaChange(value: string | null): void {
  log.logArea.value = value?.trim() || null;
  void log.loadLog(true);
}

function onPageChange(nextPage: number): void {
  log.logPage.value = Math.max(0, nextPage - 1);
  void log.loadLog();
}
</script>

<template>
  <div class="view-stack log-view">
    <SectionHeader
      :title="t('Log')"
      :eyebrow="t('What the service noticed')"
      :help-text="t('Problems the service classified as ERROR, WARNING or INFO. Every entry names the place it is about: the button jumps to that row. The same lines are written to state/application.log.')"
    >
      <template #actions>
        <StatusPill tone="error">{{ t("{count} errors", { count: log.logCounts.value.error ?? 0 }) }}</StatusPill>
        <StatusPill tone="warning">{{ t("{count} warnings", { count: log.logCounts.value.warning ?? 0 }) }}</StatusPill>
        <StatusPill tone="info">{{ t("{count} infos", { count: log.logCounts.value.info ?? 0 }) }}</StatusPill>
        <v-btn
          variant="text"
          size="small"
          rounded="pill"
          prepend-icon="mdi-refresh"
          :loading="log.logLoading.value"
          @click="log.loadLog()"
        >
          {{ t("Refresh") }}
        </v-btn>
      </template>
    </SectionHeader>

    <v-card class="content-card">
      <FilterBar>
        <v-select
          v-model="log.logLevel.value"
          :items="log.logLevelOptions.value"
          :label="t('Class')"
          density="compact"
          hide-details
          clearable
          class="filter-select"
          @update:model-value="log.loadLog(true)"
        />
        <v-text-field
          :model-value="log.logArea.value ?? ''"
          :label="t('Area')"
          density="compact"
          hide-details
          clearable
          class="filter-field"
          @update:model-value="(val) => { log.logArea.value = val?.trim() || null; }"
          @keyup.enter="log.loadLog(true)"
          @click:clear="onAreaChange(null)"
        />
        <v-text-field
          v-model="log.logQuery.value"
          :label="t('Search')"
          prepend-inner-icon="mdi-magnify"
          density="compact"
          hide-details
          clearable
          class="filter-wide"
        />
        <DateField
          :model-value="log.logSince.value"
          :label="t('From')"
          class="filter-date"
          @update:model-value="onSinceChange"
        />
        <DateField
          :model-value="log.logUntil.value"
          :label="t('To')"
          class="filter-date"
          @update:model-value="onUntilChange"
        />
        <div class="filter-actions">
          <v-btn
            icon="mdi-filter-remove-outline"
            variant="text"
            size="small"
            :title="t('Clear filters')"
            :aria-label="t('Clear filters')"
            @click="log.clearLogFilters()"
          />
          <v-btn
            variant="text"
            size="small"
            rounded="pill"
            color="error"
            prepend-icon="mdi-delete-sweep-outline"
            @click="log.onClearLog()"
          >
            {{ t("Clear the log") }}
          </v-btn>
        </div>
      </FilterBar>
      <p class="filter-note muted small-note">
        {{ t("The same lines are appended to state/application.log; a repeated problem keeps one row and counts its occurrences.") }}
      </p>
    </v-card>

    <div v-if="log.logError.value" class="alert-row">
      <v-alert type="error" variant="tonal" density="compact">
        {{ tServer(log.logError.value) }}
      </v-alert>
    </div>

    <v-card class="content-card table-card">
      <div class="table-card-header">
        <div class="table-card-title">
          <h3>{{ t("ENTRIES") }}</h3>
          <StatusPill tone="neutral">{{ t("{count} entries", { count: log.logTotal.value }) }}</StatusPill>
        </div>
      </div>

      <DataTable
        :rows="log.filteredLogEntries.value"
        :columns="logColumns"
        row-key="entry_id"
        initial-sort-key="when"
        :initial-sort-desc="true"
        :loading="log.logLoading.value"
        has-actions
        :empty-text="t('Nothing logged for this filter.')"
      >
        <template #cell-when="{ row }">
          {{ core.formatDate(row.last_seen_at) }}
        </template>
        <template #cell-level="{ row }">
          <StatusPill :tone="logLevelTone(row.level)">{{ row.level.toUpperCase() }}</StatusPill>
        </template>
        <template #cell-area="{ row }">
          {{ row.area }}
        </template>
        <template #cell-message="{ row }">
          <div>{{ tServer(row.message) }}</div>
          <span v-if="row.detail" class="table-subtitle">{{ tServer(row.detail) }}</span>
        </template>
        <template #cell-count="{ row }">
          {{ row.occurrences }}
        </template>
        <template #actions="{ row }">
          <RowActionBtn
            v-if="row.link && row.link.includes('fix=remove-include')"
            tone="primary"
            icon="mdi-wrench-outline"
            @click="log.fixLogEntry(row)"
          >
            {{ t("Remove the include entry") }}
          </RowActionBtn>
          <RowActionBtn
            v-if="row.link"
            tone="info"
            icon="mdi-arrow-top-right"
            @click="log.openLogTarget(row.link)"
          >
            {{ t("Go to the entry") }}
          </RowActionBtn>
        </template>
      </DataTable>

      <TablePager
        v-if="log.logPageCount.value > 1"
        :page="log.logPage.value + 1"
        :page-size="log.LOG_PAGE_SIZE"
        :total="log.logTotal.value"
        :show-page-size="false"
        @update:page="onPageChange"
      />
    </v-card>
  </div>
</template>

<style scoped>
.table-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
</style>
