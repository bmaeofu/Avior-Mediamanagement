<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { getScrapeDiscrepancies, type ScrapeDiscrepancyRow } from "../api";
import { useAppState } from "../composables/useAppState";
import { TYPING_PAUSE_MS } from "../composables/formatters";
import { useDebouncedRef } from "../composables/useDebounce";
import { t } from "../i18n";
import DataTable from "../components/ui/DataTable.vue";
import PathBadge from "../components/ui/PathBadge.vue";
import type { DataTableColumn } from "../components/ui/types";
import HousekeepingView from "./HousekeepingView.vue";
import SectionHeader from "../components/ui/SectionHeader.vue";

const { core } = useAppState();

type MaintenanceSection = "discrepancies" | "clean";

const section = ref<MaintenanceSection>("discrepancies");
const rows = ref<ScrapeDiscrepancyRow[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref<string | null>(null);
const root = ref("");
const rootQuery = useDebouncedRef(() => root.value.trim(), TYPING_PAUSE_MS);
const loaded = ref(false);

const columns = computed<DataTableColumn<ScrapeDiscrepancyRow>[]>(() => [
  { key: "path", label: t("Path"), sortBy: (row) => row.path, minWidth: "260px" },
  { key: "year", label: t("Year"), sortBy: (row) => row.year, numeric: true, width: "84px" },
  { key: "nfo_year", label: t("NFO year"), sortBy: (row) => row.nfo_year, numeric: true, width: "104px" },
  { key: "txt_year", label: t("TXT year"), sortBy: (row) => row.txt_year, numeric: true, width: "104px" },
  { key: "nfo_runtime", label: t("NFO runtime"), sortBy: (row) => row.nfo_runtime, numeric: true, width: "120px" },
  { key: "txt_runtime", label: t("TXT runtime"), sortBy: (row) => row.txt_runtime, numeric: true, width: "120px" },
  { key: "nfo_score", label: t("NFO score"), sortBy: (row) => row.nfo_score, numeric: true, width: "116px" },
  { key: "info_line", label: t("Info"), sortBy: (row) => row.info_line, minWidth: "180px" },
  { key: "tmdb_id", label: t("TMDB ID"), sortBy: (row) => row.tmdb_id, width: "110px" },
  { key: "genre", label: t("Media path"), sortBy: (row) => row.genre, width: "120px" },
  { key: "content_genres", label: t("Genre"), sortBy: (row) => row.content_genres, minWidth: "140px" },
  { key: "resolution", label: t("Resolution"), sortBy: (row) => row.resolution, width: "120px" },
  { key: "log_status", label: t("Log"), sortBy: (row) => row.log_status, width: "100px" },
]);

async function loadDiscrepancies(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    const response = await getScrapeDiscrepancies({
      limit: 500,
      root: rootQuery.value || undefined,
    });
    rows.value = response.rows;
    total.value = response.total;
    loaded.value = true;
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

function selectSection(next: MaintenanceSection): void {
  section.value = next;
}

onMounted(() => void loadDiscrepancies());
watch(rootQuery, () => void loadDiscrepancies());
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
      :help-text="t('Stored differences between .nfo and the shared-library .txt/.log extraction: year difference over 2 years or runtime difference over 15 minutes. Nothing is changed automatically.')"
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
      </div>

      <v-alert v-if="error" type="error" variant="tonal" density="compact">
        {{ error }}
      </v-alert>

      <DataTable
        v-else
        :rows="rows"
        :columns="columns"
        row-key="path"
        :loading="loading"
        :empty-text="t('No scrape discrepancies found.')"
      >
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
  </div>
</template>

<style scoped>
.subtab-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}
</style>
