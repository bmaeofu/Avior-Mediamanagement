<script setup lang="ts">
import { computed, ref } from "vue";
import ModelDiagnostics from "../components/ModelDiagnostics.vue";
import type { LogEntry } from "../api";
import ContextAssistant from "../components/ContextAssistant.vue";
import {
  DataTable,
  FilterBar,
  RangeFilterChip,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  SubTabs,
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { filterText, TYPING_PAUSE_MS } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import { t, tServer } from "../i18n";

const { core, log } = useAppState();
const section = log.logSection;
const sections = computed(() => [
  { value: "log" as const, label: t("Log") },
  { value: "models" as const, label: t("Model diagnostics") },
]);

const logPage = computed(() => ({
  ids: log.filteredLogEntries.value.map((entry) => entry.entry_id),
  level: log.logLevel.value,
  area: log.logArea.value,
  since: log.logSince.value,
  until: log.logUntil.value,
  offset: log.logPage.value * log.LOG_PAGE_SIZE,
}));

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
    grow: true,
    sortBy: (row) => row.message,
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

let areaTimer: ReturnType<typeof setTimeout> | undefined;

function onAreaChange(value: string | null): void {
  log.logArea.value = value?.trim() || null;
  clearTimeout(areaTimer);
  areaTimer = setTimeout(() => void log.loadLog(true), TYPING_PAUSE_MS);
}

function onPageChange(nextPage: number): void {
  log.logPage.value = Math.max(0, nextPage - 1);
  void log.loadLog();
}
</script>

<template>
  <div class="view-stack log-view">
    <ModelDiagnostics v-if="section === 'models' && core.session.value?.role === 'admin'">
      <template #tabs>
        <SubTabs v-model="section" :items="sections" :label="t('Log')" />
      </template>
    </ModelDiagnostics>
    <template v-else>
    <SectionHeader
      :title="t('Log')"
      :eyebrow="t('What the service noticed')"
      :help-text="t('Problems the service classified as ERROR, WARNING or INFO. Every entry names the place it is about: the button jumps to that row. The same lines are written to state/application.log.')"
    >
      <template #tabs>
        <SubTabs v-model="section" :items="sections" :label="t('Log')" />
      </template>
      <template #actions>
        <StatusPill tone="error">{{ t("{count} errors", { count: log.logCounts.value.error ?? 0 }) }}</StatusPill>
        <StatusPill tone="warning">{{ t("{count} warnings", { count: log.logCounts.value.warning ?? 0 }) }}</StatusPill>
        <StatusPill tone="info">{{ t("{count} infos", { count: log.logCounts.value.info ?? 0 }) }}</StatusPill>
        <ContextAssistant v-if="core.session.value" kind="log" :log-page="logPage" />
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
          @update:model-value="onAreaChange"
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
        <RangeFilterChip
          :label="t('Date')"
          kind="date"
          :from="log.logSince.value"
          :to="log.logUntil.value"
          @update:from="(value) => onSinceChange(filterText(value))"
          @update:to="(value) => onUntilChange(filterText(value))"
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
        {{ t("Every occurrence is listed as its own row with its timestamp; the same lines are appended to state/application.log.") }}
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
          <h3>{{ t("Entries") }}</h3>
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
    </template>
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
