<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onDeactivated, reactive, ref, watch } from "vue";
import {
  deleteScrapeNfos,
  getScrapeAddRatingJob,
  getScrapeDiscrepancies,
  getScrapeRecommendationJob,
  getScrapeRescrapeJob,
  markScrapeNfosOk,
  startScrapeAddRating,
  startScrapeRecommendations,
  startScrapeRescrape,
  type ScrapeDiscrepancyRow,
  type ScrapeRecommendationJob,
  type ScrapeRescrapeJob,
} from "../api";
import { useAppState } from "../composables/useAppState";
import { TYPING_PAUSE_MS } from "../composables/formatters";
import { useDebouncedRef } from "../composables/useDebounce";
import { t, tServer } from "../i18n";
import DataTable from "../components/ui/DataTable.vue";
import PathBadge from "../components/ui/PathBadge.vue";
import ContextAssistant from "../components/ContextAssistant.vue";
import RowActionBtn from "../components/ui/RowActionBtn.vue";
import type { DataTableColumn } from "../components/ui/types";
import HousekeepingView from "./HousekeepingView.vue";
import SectionHeader from "../components/ui/SectionHeader.vue";
import SubTabs from "../components/ui/SubTabs.vue";

const { core, dialogs, config } = useAppState();

type MaintenanceSection = "discrepancies" | "clean";

const section = ref<MaintenanceSection>("discrepancies");
const sectionTabs = computed(() => [
  { value: "discrepancies" as const, label: t("Scrape Discrepancies") },
  { value: "clean" as const, label: t("Clean recording drive") },
]);
const rows = ref<ScrapeDiscrepancyRow[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref<string | null>(null);
const root = ref("");
const rootQuery = useDebouncedRef(() => root.value.trim(), TYPING_PAUSE_MS);
const loaded = ref(false);

const filterKeys = [
  "path",
  "year_diff",
  "plot_sim_score",
  "nfo_score",
  "nfo_score_type",
  "runtime_diff",
  "nfo_status",
  "nfo_recommendation",
] as const;
const filters = reactive<Record<string, string>>(
  Object.fromEntries(filterKeys.map((key) => [key, ""])),
);
const filtersQuery = useDebouncedRef(
  () =>
    JSON.stringify(
      Object.fromEntries(
        Object.entries(filters).filter(([, value]) => value.trim().length > 0),
      ),
    ),
  TYPING_PAUSE_MS,
);

const selectedKeys = ref<Set<string>>(new Set());
const activePath = ref<string | null>(null);
const rescrapeJob = ref<ScrapeRescrapeJob | null>(null);
const rescrapePoll = ref<ReturnType<typeof setInterval> | null>(null);
const addRatingJob = ref<ScrapeRescrapeJob | null>(null);
const addRatingPoll = ref<ReturnType<typeof setInterval> | null>(null);
const addRatingDialogOpen = ref(false);
const addRatingThreshold = ref("12");
const addRatingSubmitting = ref(false);
const recommendationJob = ref<ScrapeRecommendationJob | null>(null);
const recommendationPoll = ref<ReturnType<typeof setInterval> | null>(null);
const lastRecommendationFound = ref(-1);
const markingOk = ref(false);
const deleteConfirmOpen = ref(false);
const deleting = ref(false);
const actionError = ref<string | null>(null);
const actionMessage = ref<string | null>(null);

const columns = computed<DataTableColumn<ScrapeDiscrepancyRow>[]>(() => [
  { key: "path", label: t("Path"), grow: true, sortBy: (row) => row.path },
  { key: "year_diff", label: t("Year diff"), sortBy: (row) => row.year_diff, numeric: true },
  { key: "plot_sim_score", label: t("Plot similarity"), sortBy: (row) => row.plot_sim_score, numeric: true },
  { key: "nfo_score", label: t("NFO score"), sortBy: (row) => row.nfo_score, numeric: true },
  { key: "nfo_score_type", label: t("NFO score type"), sortBy: (row) => row.nfo_score_type },
  { key: "runtime_diff", label: t("Runtime diff"), sortBy: (row) => row.runtime_diff, numeric: true },
  { key: "nfo_status", label: t("NFO status"), grow: true, sortBy: (row) => row.nfo_status },
  { key: "nfo_recommendation", label: t("Recommendation"), sortBy: (row) => row.nfo_recommendation },
]);

const selectedRow = computed<ScrapeDiscrepancyRow | null>(
  () => rows.value.find((row) => row.path === activePath.value) ?? null,
);
const selectedPaths = computed(() => [...selectedKeys.value]);
const hasSelection = computed(() => selectedKeys.value.size > 0);
const rescrapeRunning = computed(() => Boolean(rescrapeJob.value?.running));
const rescrapeProgress = computed(() => {
  const job = rescrapeJob.value;
  if (!job) return "";
  return `${job.done}/${job.total}`;
});
const addRatingRunning = computed(() => Boolean(addRatingJob.value?.running));
const addRatingProgress = computed(() => {
  const job = addRatingJob.value;
  if (!job) return "";
  return `${job.done}/${job.total}`;
});
const addRatingThresholdValid = computed(() => {
  const value = Number(addRatingThreshold.value.trim().replace(",", "."));
  return Number.isFinite(value) && value > 0;
});
const recommendationRunning = computed(() => Boolean(recommendationJob.value?.running));
const recommendationProgress = computed(() => {
  const job = recommendationJob.value;
  if (!job) return "";
  return `${job.done}/${job.total}${job.current ? ` · ${job.current}` : ""}`;
});

function playTooltip(row: ScrapeDiscrepancyRow | null): string {
  if (!row) return t("Select a row first");
  if (core.canPlayLibrary(row)) return row.path;
  return core.httpPlayMode.value ? t("The recording path is missing") : t("No playback target is configured");
}

function toggleRow(key: string | number, _row: ScrapeDiscrepancyRow, checked: boolean): void {
  const next = new Set(selectedKeys.value);
  if (checked) next.add(String(key));
  else next.delete(String(key));
  selectedKeys.value = next;
}

function toggleAll(checked: boolean, visibleKeys: (string | number)[]): void {
  const next = new Set(selectedKeys.value);
  for (const key of visibleKeys) {
    if (checked) next.add(String(key));
    else next.delete(String(key));
  }
  selectedKeys.value = next;
}

function onRowClick(row: ScrapeDiscrepancyRow): void {
  activePath.value = activePath.value === row.path ? null : row.path;
}

function playSelected(): void {
  if (selectedRow.value) void core.playLibraryGuarded(selectedRow.value);
}

function openDesc(): void {
  if (selectedRow.value) void dialogs.openSidecars(selectedRow.value.path, "description");
}

function stopRescrapePoll(): void {
  if (rescrapePoll.value !== null) {
    clearInterval(rescrapePoll.value);
    rescrapePoll.value = null;
  }
}

function rescrapeResultSummary(result: ScrapeRescrapeJob["results"][number]): string {
  const before = result.before;
  const after = result.after;
  if (!before || !after) return result.path;
  const name = result.path.split(/[\\/]/).pop() ?? result.path;
  const old = `${before.tmdb_id ?? "-"} / ${before.year ?? "-"} / ${before.nfo_status ?? "-"}`;
  const next = `${after.tmdb_id ?? "-"} / ${after.year ?? "-"} / ${after.nfo_status ?? "-"}`;
  return `${name}: ${old} -> ${next}`;
}

async function pollRescrape(): Promise<void> {
  try {
    const job = await getScrapeRescrapeJob();
    rescrapeJob.value = job;
    if (!job.running) {
      stopRescrapePoll();
      await loadDiscrepancies();
      const compared = job.results.filter((result) => result.ok && result.before && result.after);
      if (compared.length) {
        const summary = compared.slice(0, 3).map(rescrapeResultSummary).join("; ");
        actionMessage.value = t("Rescraped {count} NFO file(s): {summary}", {
          count: compared.length,
          summary,
        });
      }
    }
  } catch (err) {
    stopRescrapePoll();
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  }
}

async function startRescrape(): Promise<void> {
  actionError.value = null;
  actionMessage.value = null;
  if (!selectedPaths.value.length) return;
  try {
    rescrapeJob.value = await startScrapeRescrape(selectedPaths.value);
    stopRescrapePoll();
    rescrapePoll.value = setInterval(() => void pollRescrape(), 1000);
  } catch (err) {
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  }
}

function stopAddRatingPoll(): void {
  if (addRatingPoll.value !== null) {
    clearInterval(addRatingPoll.value);
    addRatingPoll.value = null;
  }
}

async function pollAddRating(): Promise<void> {
  try {
    const job = await getScrapeAddRatingJob();
    addRatingJob.value = job;
    if (!job.running) {
      stopAddRatingPoll();
      await loadDiscrepancies();
      if (job.error) {
        actionError.value = tServer(job.error);
      } else if (job.ok) {
        actionMessage.value = t("{count} NFO file(s) updated by add_rating.", { count: job.ok });
      }
    }
  } catch (err) {
    stopAddRatingPoll();
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  }
}

function openAddRating(): void {
  if (!selectedPaths.value.length) return;
  actionError.value = null;
  actionMessage.value = null;
  const configured = config.config.value?.maintenance?.scrape?.low_score_threshold;
  addRatingThreshold.value = String(configured ?? 12);
  addRatingDialogOpen.value = true;
}

async function confirmAddRating(): Promise<void> {
  if (!selectedPaths.value.length || !addRatingThresholdValid.value) return;
  const threshold = Number(addRatingThreshold.value.trim().replace(",", "."));
  addRatingSubmitting.value = true;
  actionError.value = null;
  actionMessage.value = null;
  try {
    addRatingJob.value = await startScrapeAddRating(selectedPaths.value, threshold);
    addRatingDialogOpen.value = false;
    stopAddRatingPoll();
    addRatingPoll.value = setInterval(() => void pollAddRating(), 1000);
  } catch (err) {
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    addRatingSubmitting.value = false;
  }
}

async function markOkSelected(): Promise<void> {
  actionError.value = null;
  actionMessage.value = null;
  if (!selectedPaths.value.length) return;
  markingOk.value = true;
  try {
    const result = await markScrapeNfosOk(selectedPaths.value);
    if (result.errors.length) {
      actionError.value = result.errors.map((item) => `${item.path}: ${item.error}`).join("; ");
    } else {
      actionMessage.value = t("{count} NFO file(s) marked ok.", { count: result.updated.length });
    }
    selectedKeys.value = new Set();
    activePath.value = null;
    await loadDiscrepancies();
  } catch (err) {
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    markingOk.value = false;
  }
}

function stopRecommendationPoll(): void {
  if (recommendationPoll.value !== null) {
    clearInterval(recommendationPoll.value);
    recommendationPoll.value = null;
  }
  lastRecommendationFound.value = -1;
}

async function pollRecommendations(): Promise<void> {
  try {
    const job = await getScrapeRecommendationJob();
    recommendationJob.value = job;
    if (!job.running) {
      stopRecommendationPoll();
      await loadDiscrepancies();
      if (job.error) actionError.value = tServer(job.error);
      return;
    }
    if (job.found !== lastRecommendationFound.value) {
      lastRecommendationFound.value = job.found;
      await loadDiscrepancies();
    }
  } catch (err) {
    stopRecommendationPoll();
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  }
}

async function startRecommendations(): Promise<void> {
  actionError.value = null;
  actionMessage.value = null;
  try {
    recommendationJob.value = await startScrapeRecommendations();
    stopRecommendationPoll();
    lastRecommendationFound.value = recommendationJob.value.found;
    recommendationPoll.value = setInterval(() => void pollRecommendations(), 2000);
  } catch (err) {
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  }
}

function askDelete(): void {
  if (!selectedPaths.value.length) return;
  actionError.value = null;
  deleteConfirmOpen.value = true;
}

async function confirmDelete(): Promise<void> {
  if (!selectedPaths.value.length) return;
  deleting.value = true;
  actionError.value = null;
  try {
    const result = await deleteScrapeNfos(selectedPaths.value);
    deleteConfirmOpen.value = false;
    selectedKeys.value = new Set();
    activePath.value = null;
    if (result.errors.length) {
      actionError.value = result.errors.map((item) => `${item.path}: ${item.error}`).join("; ");
    } else {
      actionMessage.value = t("{count} .nfo file(s) deleted.", { count: result.deleted.length });
    }
    await loadDiscrepancies();
  } catch (err) {
    actionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    deleting.value = false;
  }
}

async function loadDiscrepancies(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    const parsedFilters = JSON.parse(filtersQuery.value) as Record<string, string>;
    const response = await getScrapeDiscrepancies({
      limit: 500,
      root: rootQuery.value || undefined,
      filters: parsedFilters,
    });
    rows.value = response.rows;
    total.value = response.total;
    loaded.value = true;
    const visible = new Set(response.rows.map((row) => row.path));
    selectedKeys.value = new Set([...selectedKeys.value].filter((key) => visible.has(key)));
    if (activePath.value && !visible.has(activePath.value)) activePath.value = null;
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

// Kept alive between tabs: reload on every visit, poll only while visible.
onActivated(() => {
  void loadDiscrepancies();
  void pollRescrape();
  void pollAddRating();
  void pollRecommendations();
});
function stopPolls(): void {
  stopRescrapePoll();
  stopAddRatingPoll();
  stopRecommendationPoll();
}
onDeactivated(stopPolls);
onBeforeUnmount(stopPolls);
watch(rootQuery, () => void loadDiscrepancies());
watch(filtersQuery, () => void loadDiscrepancies());
</script>

<template>
  <div class="view-stack">
    <SectionHeader
      v-if="section === 'discrepancies'"
      :title="t('Maintenance')"
      :help-text="t('Movies whose .nfo status starts with Check nfo file. The stored checks and the LLM recommendation help decide whether the NFO fits the .txt/.log; nothing changes automatically.')"
    >
      <template #tabs>
        <SubTabs v-model="section" :items="sectionTabs" :label="t('Maintenance')" />
      </template>
      <template #actions>
        <v-btn
          color="primary"
          rounded="pill"
          prepend-icon="mdi-refresh"
          :loading="loading"
          @click="loadDiscrepancies()"
        >
          {{ t("Reload") }}
        </v-btn>
      </template>
    </SectionHeader>

    <template v-if="section === 'discrepancies'">
      <div class="filter-bar">
        <v-text-field
          v-model="root"
          class="filter-field"
          :label="t('Media path prefix')"
          density="compact"
          hide-details
          clearable
        />
        <span class="dt-subtitle">{{ t("{count} discrepancy(s)", { count: total }) }}</span>
        <span v-if="rescrapeRunning" class="dt-subtitle">
          {{ t("Rescraping {progress}", { progress: rescrapeProgress }) }}
        </span>
        <span v-if="addRatingRunning" class="dt-subtitle">
          {{ t("Add rating {progress}", { progress: addRatingProgress }) }}
        </span>
        <span v-if="recommendationRunning" class="dt-subtitle">
          {{ t("Recommendations {progress}", { progress: recommendationProgress }) }}
        </span>
      </div>

      <div class="action-bar">
        <ContextAssistant
          v-if="core.session.value?.role === 'admin'"
          kind="nfo"
          :record-key="selectedRow?.path"
        />
        <RowActionBtn
          tone="primary"
          icon="mdi-play"
          :disabled="!selectedRow || !core.canPlayLibrary(selectedRow)"
          :title="playTooltip(selectedRow)"
          @click="playSelected"
        >
          {{ t("Play") }}
        </RowActionBtn>
        <RowActionBtn
          tone="neutral"
          icon="mdi-text-box-outline"
          :disabled="!selectedRow"
          :title="selectedRow ? t('Description of {name}', { name: selectedRow.path }) : t('Select a row first')"
          @click="openDesc"
        >
          {{ t("Desc") }}
        </RowActionBtn>
        <RowActionBtn
          tone="primary"
          icon="mdi-refresh"
          :disabled="!hasSelection || rescrapeRunning || addRatingRunning"
          :loading="rescrapeRunning"
          :title="hasSelection ? t('Rescrape selected recordings') : t('Select rows first')"
          @click="startRescrape"
        >
          {{ t("Rescrape selected") }}
        </RowActionBtn>
        <RowActionBtn
          tone="info"
          icon="mdi-star-plus-outline"
          :disabled="!hasSelection || rescrapeRunning || addRatingRunning"
          :loading="addRatingRunning"
          :title="hasSelection ? t('Run add_rating for the selected recordings') : t('Select rows first')"
          @click="openAddRating"
        >
          {{ t("Add rating selected") }}
        </RowActionBtn>
        <RowActionBtn
          tone="success"
          icon="mdi-check-circle-outline"
          :disabled="!hasSelection || markingOk"
          :loading="markingOk"
          :title="hasSelection ? t('Mark selected NFOs as ok') : t('Select rows first')"
          @click="markOkSelected"
        >
          {{ t("NFO ok") }}
        </RowActionBtn>
        <RowActionBtn
          tone="info"
          icon="mdi-robot-outline"
          :disabled="recommendationRunning"
          :loading="recommendationRunning"
          :title="t('Ask the Decisions model for a recommendation')"
          @click="startRecommendations"
        >
          {{ t("Recommendations") }}
        </RowActionBtn>
        <RowActionBtn
          tone="error"
          icon="mdi-delete-outline"
          :disabled="!hasSelection || deleting"
          :title="hasSelection ? t('Delete the .nfo files of the selected recordings') : t('Select rows first')"
          @click="askDelete"
        >
          {{ t("Delete .nfo") }}
        </RowActionBtn>
      </div>

      <v-alert v-if="error" type="error" variant="tonal" density="compact">
        {{ error }}
      </v-alert>
      <v-alert v-if="actionError" type="error" variant="tonal" density="compact" closable @click:close="actionError = null">
        {{ actionError }}
      </v-alert>
      <v-alert v-if="actionMessage" type="success" variant="tonal" density="compact" closable @click:close="actionMessage = null">
        {{ actionMessage }}
      </v-alert>

      <DataTable
        v-if="!error"
        :rows="rows"
        :columns="columns"
        row-key="path"
        :loading="loading"
        :empty-text="t('No scrape discrepancies found.')"
        selectable
        has-filter-row
        row-clickable
        :selected-keys="selectedKeys"
        :active-key="activePath"
        @toggle-row="toggleRow"
        @toggle-all="toggleAll"
        @row-click="onRowClick"
      >
        <template #filter-row="{ columns: filterColumns }">
          <th
            v-for="col in filterColumns"
            :key="`filter-${col.key}`"
            :class="{ 'dt-align-right': col.numeric }"
          >
            <select
              v-if="col.key === 'nfo_recommendation'"
              v-model="filters[col.key]"
              class="dt-filter-input recommendation-filter"
              :aria-label="t('Filter {column}', { column: col.label })"
            >
              <option value="">{{ t("All recommendations") }}</option>
              <option value="fits">{{ t("NFO matches .txt and .log") }}</option>
              <option value="mismatch">{{ t("NFO is wrongly assigned") }}</option>
              <option value="missing">{{ t("No recommendation") }}</option>
            </select>
            <input
              v-else
              v-model="filters[col.key]"
              class="dt-filter-input"
              type="text"
              size="1"
              :aria-label="t('Filter {column}', { column: col.label })"
              :placeholder="col.label"
            />
          </th>
        </template>
        <template #cell-path="{ row }">
          <PathBadge :path="row.path" />
        </template>

        <template #cell-nfo_status="{ row }">
          <span v-if="row.nfo_status" :title="row.nfo_status">{{ row.nfo_status }}</span>
          <span v-else class="dt-empty-val">-</span>
        </template>
        <template #cell-nfo_recommendation="{ row }">
          <span v-if="row.nfo_recommendation === 'fits'" class="rec-fit" :title="t('NFO matches .txt and .log')">
            {{ t("NFO matches .txt and .log") }}
          </span>
          <span v-else-if="row.nfo_recommendation === 'mismatch'" class="rec-mismatch" :title="t('NFO is wrongly assigned')">
            {{ t("NFO is wrongly assigned") }}
          </span>
          <span v-else class="dt-empty-val">-</span>
        </template>
      </DataTable>

      <p
        v-if="!error && !loading && loaded && total > rows.length"
        class="dt-subtitle"
      >
        {{ t("Showing the first {count} of {total} discrepancies", { count: rows.length, total }) }}
      </p>
    </template>

    <HousekeepingView v-else>
      <template #tabs>
        <SubTabs v-model="section" :items="sectionTabs" :label="t('Maintenance')" />
      </template>
    </HousekeepingView>

    <v-dialog v-model="deleteConfirmOpen" max-width="640" persistent>
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          {{ t("Delete .nfo files?") }}
        </v-card-title>
        <v-card-text>
          <p>
            {{ t("This deletes the .nfo sidecar of {count} selected recording(s). The video and all other sidecars stay untouched.", { count: selectedPaths.length }) }}
          </p>
          <ul class="delete-list">
            <li v-for="path in selectedPaths.slice(0, 12)" :key="path">{{ path }}</li>
            <li v-if="selectedPaths.length > 12">… {{ t("{count} more", { count: selectedPaths.length - 12 }) }}</li>
          </ul>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" :disabled="deleting" @click="deleteConfirmOpen = false">
            {{ t("Cancel") }}
          </v-btn>
          <v-btn color="error" variant="flat" :loading="deleting" @click="confirmDelete">
            {{ t("Delete .nfo") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-dialog v-model="addRatingDialogOpen" max-width="560" persistent>
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          {{ t("Add rating selected") }}
        </v-card-title>
        <v-card-text>
          <p>
            {{ t("Runs add_rating for {count} selected recording(s) without rescraping their NFOs.", { count: selectedPaths.length }) }}
          </p>
          <v-text-field
            v-model="addRatingThreshold"
            :label="t('Low score threshold')"
            type="number"
            min="0"
            step="0.1"
            density="compact"
            hide-details="auto"
            :hint="t('Passed to add_rating as low_score_threshold.')"
            persistent-hint
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" :disabled="addRatingSubmitting" @click="addRatingDialogOpen = false">
            {{ t("Cancel") }}
          </v-btn>
          <v-btn
            color="primary"
            variant="flat"
            :disabled="!addRatingThresholdValid || addRatingSubmitting"
            :loading="addRatingSubmitting"
            @click="confirmAddRating"
          >
            {{ t("Add rating") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.filter-bar > .filter-field {
  max-width: 320px;
}

@media (min-height: 600px) {
  .action-bar {
    position: sticky;
    top: var(--app-head-h, 54px);
    z-index: 5;
  }
}

.action-bar {
  padding-block: 8px;
  background: var(--bg-sidebar);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.delete-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: var(--text-xs);
  word-break: break-all;
}

.recommendation-filter {
  appearance: auto;
  cursor: pointer;
}

.rec-fit {
  color: var(--tone-success-fg, var(--success));
}

.rec-mismatch {
  color: var(--tone-error-fg, var(--error));
}
</style>
