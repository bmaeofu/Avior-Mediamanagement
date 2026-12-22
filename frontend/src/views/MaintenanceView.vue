<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import {
  deleteScrapeNfos,
  getScrapeDiscrepancies,
  getScrapeRescrapeJob,
  startScrapeRescrape,
  type ScrapeDiscrepancyRow,
  type ScrapeRescrapeJob,
} from "../api";
import { useAppState } from "../composables/useAppState";
import { TYPING_PAUSE_MS } from "../composables/formatters";
import { useDebouncedRef } from "../composables/useDebounce";
import { t, tServer } from "../i18n";
import DataTable from "../components/ui/DataTable.vue";
import PathBadge from "../components/ui/PathBadge.vue";
import RowActionBtn from "../components/ui/RowActionBtn.vue";
import type { DataTableColumn } from "../components/ui/types";
import HousekeepingView from "./HousekeepingView.vue";
import SectionHeader from "../components/ui/SectionHeader.vue";

const { core, dialogs } = useAppState();

type MaintenanceSection = "discrepancies" | "clean";

const section = ref<MaintenanceSection>("discrepancies");
const rows = ref<ScrapeDiscrepancyRow[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref<string | null>(null);
const root = ref("");
const rootQuery = useDebouncedRef(() => root.value.trim(), TYPING_PAUSE_MS);
const loaded = ref(false);

const filterKeys = [
  "path",
  "year",
  "nfo_year",
  "txt_year",
  "nfo_runtime",
  "video_runtime",
  "nfo_score",
  "info_line",
  "tmdb_id",
  "genre",
  "content_genres",
  "resolution",
  "log_status",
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
const deleteConfirmOpen = ref(false);
const deleting = ref(false);
const actionError = ref<string | null>(null);
const actionMessage = ref<string | null>(null);

const columns = computed<DataTableColumn<ScrapeDiscrepancyRow>[]>(() => [
  { key: "path", label: t("Path"), sortBy: (row) => row.path, minWidth: "260px" },
  { key: "year", label: t("Year"), sortBy: (row) => row.year, numeric: true, width: "84px" },
  { key: "nfo_year", label: t("NFO year"), sortBy: (row) => row.nfo_year, numeric: true, width: "104px" },
  { key: "txt_year", label: t("TXT year"), sortBy: (row) => row.txt_year, numeric: true, width: "104px" },
  { key: "nfo_runtime", label: t("NFO runtime"), sortBy: (row) => row.nfo_runtime, numeric: true, width: "120px" },
  { key: "video_runtime", label: t("Video runtime"), sortBy: (row) => row.video_runtime, numeric: true, width: "120px" },
  { key: "nfo_score", label: t("NFO score"), sortBy: (row) => row.nfo_score, numeric: true, width: "116px" },
  { key: "info_line", label: t("Info"), sortBy: (row) => row.info_line, minWidth: "180px" },
  { key: "tmdb_id", label: t("TMDB ID"), sortBy: (row) => row.tmdb_id, width: "110px" },
  { key: "genre", label: t("Media path"), sortBy: (row) => row.genre, width: "120px" },
  { key: "content_genres", label: t("Genre"), sortBy: (row) => row.content_genres, minWidth: "140px" },
  { key: "resolution", label: t("Resolution"), sortBy: (row) => row.resolution, width: "120px" },
  { key: "log_status", label: t("Log"), sortBy: (row) => row.log_status, width: "100px" },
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

function playTooltip(row: ScrapeDiscrepancyRow | null): string {
  if (!row) return t("Select a row first");
  return core.playUrl(row) ? row.path : t("No playback target is configured");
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

async function pollRescrape(): Promise<void> {
  try {
    const job = await getScrapeRescrapeJob();
    rescrapeJob.value = job;
    if (!job.running) {
      stopRescrapePoll();
      await loadDiscrepancies();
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

function selectSection(next: MaintenanceSection): void {
  section.value = next;
}

onMounted(() => {
  void loadDiscrepancies();
  void pollRescrape();
});
onBeforeUnmount(stopRescrapePoll);
watch(rootQuery, () => void loadDiscrepancies());
watch(filtersQuery, () => void loadDiscrepancies());
watch(
  () => core.activeTab.value,
  (tab) => {
    if (tab === "maintenance" && !loaded.value) void loadDiscrepancies();
  },
);
</script>

<template>
  <div class="view-stack">
    <SectionHeader
      :title="t('Maintenance')"
      :eyebrow="t('Scrape Discrepancies')"
      :help-text="t('Stored differences between .nfo and the shared-library .txt/.log extraction: year difference over 2 years or NFO/video runtime difference over 15 minutes. Nothing is changed automatically.')"
    >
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

    <div class="subtab-bar" role="tablist">
      <button
        type="button"
        role="tab"
        class="segmented-btn"
        :class="{ active: section === 'discrepancies' }"
        :aria-selected="section === 'discrepancies'"
        @click="selectSection('discrepancies')"
      >
        {{ t("Scrape Discrepancies") }}
      </button>
      <button
        type="button"
        role="tab"
        class="segmented-btn"
        :class="{ active: section === 'clean' }"
        :aria-selected="section === 'clean'"
        @click="selectSection('clean')"
      >
        {{ t("Clean recording drive") }}
      </button>
    </div>

    <template v-if="section === 'discrepancies'">
      <div class="filter-bar">
        <v-text-field
          v-model="root"
          class="filter-narrow"
          :label="t('Media path prefix')"
          density="compact"
          hide-details
          clearable
        />
        <span class="dt-subtitle">{{ t("{count} discrepancy(s)", { count: total }) }}</span>
        <span v-if="rescrapeRunning" class="dt-subtitle">
          {{ t("Rescraping {progress}", { progress: rescrapeProgress }) }}
        </span>
      </div>

      <div class="action-bar">
        <RowActionBtn
          tone="primary"
          icon="mdi-play"
          :disabled="!selectedRow || !core.playUrl(selectedRow)"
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
          :disabled="!hasSelection || rescrapeRunning"
          :loading="rescrapeRunning"
          :title="hasSelection ? t('Rescrape selected recordings') : t('Select rows first')"
          @click="startRescrape"
        >
          {{ t("Rescrape selected") }}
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
            <input
              v-model="filters[col.key]"
              class="dt-filter-input"
              type="text"
              :aria-label="t('Filter {column}', { column: col.label })"
              :placeholder="col.label"
            />
          </th>
        </template>
        <template #cell-path="{ row }">
          <PathBadge :path="row.path" />
        </template>
        <template #cell-content_genres="{ row }">
          <template v-if="row.content_genres?.length">
            {{ row.content_genres.join(", ") }}
          </template>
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

    <HousekeepingView v-else />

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
  </div>
</template>

<style scoped>
.subtab-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}

.action-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.delete-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  word-break: break-all;
}
</style>
