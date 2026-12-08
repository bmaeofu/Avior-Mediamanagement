<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  DataTable,
  FilterBar,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  TablePager,
  type DataTableColumn,
} from "../components/ui";
import { getMediathek, getMediathekChannels, getMediathekTopics } from "../api";
import { errorMessage } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import { useRowSelection } from "../composables/useRowSelection";
import { t } from "../i18n";
import type { MediathekRow } from "../types";

type SortField = "channel" | "topic" | "title" | "recorded" | "length";

const { core } = useAppState();
const PAGE_SIZES = [25, 50, 100, 200];
const TYPING_PAUSE_MS = 500;

const query = ref("");
const channel = ref<string | null>(null);
const topic = ref<string | null>(null);
const minMinutes = ref("");
const maxMinutes = ref("");
const future = ref(false);
const sortField = ref<SortField>("recorded");
const sortDescending = ref(true);
const page = ref(0);
const limit = ref(100);

const rows = ref<MediathekRow[]>([]);
const total = ref(0);
const warnings = ref<string[]>([]);
const error = ref("");
const loading = ref(false);
const channels = ref<string[]>([]);
const topics = ref<string[]>([]);
const helpOpen = ref(false);

let timer: number | undefined;
let sequence = 0;

const selection = useRowSelection<MediathekRow>(() => rows.value, (row) => row.id);
const selected = selection.selectedRow;
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / limit.value)));

const columns = computed<DataTableColumn<MediathekRow>[]>(() => [
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.channel || null,
    minWidth: "100px",
  },
  { key: "topic", label: t("Topic"), sortBy: (row) => row.topic || null, minWidth: "160px" },
  { key: "title", label: t("Title"), sortBy: (row) => row.title || null, minWidth: "260px" },
  {
    key: "recorded",
    label: t("Recorded"),
    sortBy: (row) => row.recorded_at || null,
    nowrap: true,
  },
  {
    key: "length",
    label: t("Length"),
    sortBy: (row) => row.duration_minutes ?? null,
    numeric: true,
    align: "right",
    nowrap: true,
  },
  { key: "stream", label: t("Play"), sortable: false, align: "right", nowrap: true },
]);

const sortOptions = computed(() => [
  { value: "recorded-desc", title: t("Newest first") },
  { value: "recorded", title: t("Oldest first") },
  { value: "title", title: t("Title A-Z") },
  { value: "title-desc", title: t("Title Z-A") },
  { value: "channel", title: t("Channel A-Z") },
  { value: "topic", title: t("Topic A-Z") },
  { value: "length", title: t("Shortest first") },
  { value: "length-desc", title: t("Longest first") },
]);

function effectiveQuery(): string {
  const parts = [query.value.trim()];
  if (channel.value) parts.push(`channel:"${channel.value}"`);
  if (topic.value) parts.push(`topic:"${topic.value}"`);
  return parts.filter(Boolean).join(" ");
}

async function loadTopics(selectedChannel: string | null): Promise<void> {
  try {
    topics.value = (await getMediathekTopics(selectedChannel)).topics;
  } catch (cause) {
    error.value = errorMessage(cause);
    topics.value = [];
  }
}

async function loadOptions(): Promise<void> {
  try {
    channels.value = (await getMediathekChannels()).channels;
    await loadTopics(null);
  } catch (cause) {
    error.value = errorMessage(cause);
  }
}

function search(resetPage = false): void {
  if (resetPage) page.value = 0;
  if (timer !== undefined) window.clearTimeout(timer);
  const current = ++sequence;
  timer = window.setTimeout(async () => {
    if (current !== sequence) return;
    loading.value = true;
    error.value = "";
    warnings.value = [];
    try {
      const result = await getMediathek({
        q: effectiveQuery(),
        sort: sortDescending.value ? `${sortField.value}-desc` : sortField.value,
        limit: limit.value,
        offset: page.value * limit.value,
        minMinutes: minMinutes.value ? Number(minMinutes.value) : null,
        maxMinutes: maxMinutes.value ? Number(maxMinutes.value) : null,
        future: future.value,
      });
      if (current !== sequence) return;
      rows.value = result.rows;
      total.value = result.total;
      warnings.value = result.warnings ?? [];
    } catch (cause) {
      if (current !== sequence) return;
      rows.value = [];
      total.value = 0;
      error.value = errorMessage(cause);
    } finally {
      if (current === sequence) loading.value = false;
    }
  }, TYPING_PAUSE_MS);
}

function onSort(key: string): void {
  const field = key as SortField;
  if (sortField.value === field) {
    sortDescending.value = !sortDescending.value;
  } else {
    sortField.value = field;
    sortDescending.value = field === "recorded" || field === "length";
  }
  search(true);
}

function onSortPreset(value: string): void {
  const [field, direction] = value.split("-");
  sortField.value = field as SortField;
  sortDescending.value = direction === "desc";
  search(true);
}

function goToPage(value: number): void {
  page.value = value - 1;
  search();
}

function changeLimit(value: number): void {
  limit.value = value;
  search(true);
}

function reset(): void {
  query.value = "";
  channel.value = null;
  topic.value = null;
  minMinutes.value = "";
  maxMinutes.value = "";
  future.value = false;
  sortField.value = "recorded";
  sortDescending.value = true;
  page.value = 0;
  rows.value = [];
  total.value = 0;
  warnings.value = [];
  error.value = "";
  void loadTopics(null);
}

function openStream(url: string | null | undefined): void {
  if (!url) return;
  window.open(url, "_blank", "noopener,noreferrer");
}

function openBestStream(): void {
  const row = selected.value;
  if (!row) return;
  openStream(row.url_hd || row.url_sd || row.url_lq || row.url_website);
}

watch(channel, async (value) => {
  topic.value = null;
  await loadTopics(value);
  search(true);
});
watch([query, topic, minMinutes, maxMinutes, future], () => search(true));
onMounted(loadOptions);
</script>

<template>
  <div class="mediathek-view">
    <SectionHeader
      :level="2"
      :title="t('Mediathek search')"
      :subtitle="t('Search MediathekViewWeb through the server')"
    >
      <template #actions>
        <RowActionBtn
          icon="mdi-help-circle-outline"
          :title="t('Search options')"
          @click="helpOpen = true"
        >
          {{ t("Help") }}
        </RowActionBtn>
      </template>
    </SectionHeader>

    <v-card class="content-card" elevation="0">
      <FilterBar>
        <v-text-field
          v-model="query"
          :label="t('Search')"
          density="compact"
          hide-details
          clearable
          class="filter-wide"
          @keyup.enter="search(true)"
        />
        <v-select
          v-model="channel"
          :items="channels"
          :label="t('Channel')"
          density="compact"
          hide-details
          clearable
          class="filter-medium"
        />
        <v-combobox
          v-model="topic"
          :items="topics"
          :label="t('Topic')"
          density="compact"
          hide-details
          clearable
          hide-no-data
          class="filter-medium"
        />
        <v-text-field
          v-model="minMinutes"
          :label="t('Duration from')"
          type="number"
          min="0"
          density="compact"
          hide-details
          class="filter-narrow"
        />
        <v-text-field
          v-model="maxMinutes"
          :label="t('Duration to')"
          type="number"
          min="0"
          density="compact"
          hide-details
          class="filter-narrow"
        />
        <v-select
          :model-value="sortDescending ? `${sortField}-desc` : sortField"
          :items="sortOptions"
          :label="t('Sort')"
          density="compact"
          hide-details
          class="filter-medium"
          @update:model-value="onSortPreset"
        />
        <v-checkbox v-model="future" :label="t('Include upcoming')" density="compact" hide-details />
        <RowActionBtn icon="mdi-magnify" tone="primary" @click="search(true)">
          {{ t("Search") }}
        </RowActionBtn>
        <RowActionBtn icon="mdi-close" @click="reset">{{ t("Reset") }}</RowActionBtn>
      </FilterBar>
    </v-card>

    <v-card class="table-card" elevation="0">
      <div class="table-card-header">
        <SectionHeader :level="3" :title="t('Results')">
          <template #actions>
            <div class="table-header-actions">
              <RowActionBtn
                tone="primary"
                icon="mdi-open-in-new"
                :disabled="!selected"
                :title="selected ? t('Open the best available stream') : t('Select a row first')"
                @click="openBestStream"
              >
                {{ t("Play") }}
              </RowActionBtn>
              <StatusPill tone="neutral">{{ total }}</StatusPill>
            </div>
          </template>
        </SectionHeader>
      </div>
      <v-alert v-if="error" type="warning" density="compact" class="ma-3">{{ error }}</v-alert>
      <v-alert v-if="warnings.length" type="info" density="compact" class="ma-3">
        {{
          t("Some search terms are not available in MediathekViewWeb: {terms}", {
            terms: warnings.join(", "),
          })
        }}
      </v-alert>
      <DataTable
        :rows="rows"
        :columns="columns"
        row-key="id"
        server-sort
        :sort-key="sortField"
        :sort-desc="sortDescending"
        :loading="loading"
        row-clickable
        :active-key="selection.selectedKey.value"
        :empty-text="t('No MediathekViewWeb results.')"
        @update:sort="onSort"
        @row-click="selection.toggle"
      >
        <template #cell-recorded="{ row }">
          <template v-if="row.recorded_at">{{ core.formatDate(row.recorded_at) }}</template>
          <span v-else class="dt-empty-val">-</span>
        </template>
        <template #cell-length="{ row }">
          <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
          <span v-else class="dt-empty-val">-</span>
        </template>
        <template #cell-stream="{ row }">
          <div class="stream-actions">
            <v-btn
              v-if="row.url_hd"
              class="stream-btn"
              size="x-small"
              variant="tonal"
              :title="t('HD stream')"
              @click.stop="openStream(row.url_hd)"
            >HD</v-btn>
            <v-btn
              v-if="row.url_sd"
              class="stream-btn"
              size="x-small"
              variant="tonal"
              :title="t('SD stream')"
              @click.stop="openStream(row.url_sd)"
            >SD</v-btn>
            <v-btn
              v-if="row.url_lq"
              class="stream-btn"
              size="x-small"
              variant="tonal"
              :title="t('Low quality stream')"
              @click.stop="openStream(row.url_lq)"
            >LQ</v-btn>
            <v-btn
              v-if="row.url_cc"
              class="stream-btn"
              size="x-small"
              variant="tonal"
              :title="t('Subtitles')"
              @click.stop="openStream(row.url_cc)"
            >CC</v-btn>
          </div>
        </template>
      </DataTable>
      <TablePager
        v-if="pageCount > 1"
        :page="page + 1"
        :page-size="limit"
        :total="total"
        :page-size-options="[...PAGE_SIZES]"
        @update:page="goToPage"
        @update:page-size="changeLimit"
      />
    </v-card>

    <v-dialog v-model="helpOpen" max-width="760">
      <v-card>
        <v-card-title>{{ t("Mediathek search options") }}</v-card-title>
        <v-card-text>
          <p>
            {{ t("Terms are combined with AND; | means OR. Quote phrases that contain spaces.") }}
          </p>
          <table class="help-table">
            <tbody>
              <tr><th>channel:ARD</th><td>{{ t("Only this channel") }}</td></tr>
              <tr><th>topic:Spielfilm</th><td>{{ t("Only this broadcaster topic") }}</td></tr>
              <tr><th>title:Scholz</th><td>{{ t("Search in the title") }}</td></tr>
              <tr><th>description:Berlin</th><td>{{ t("Search in the description") }}</td></tr>
              <tr><th>!Trailer</th><td>{{ t("Exclude a term locally") }}</td></tr>
              <tr><th>"Die Wahrheit"</th><td>{{ t("Keep spaces in one phrase") }}</td></tr>
              <tr>
                <th>path: / dm: / ext: / series:</th>
                <td>{{ t("Not supported by MediathekViewWeb") }}</td>
              </tr>
            </tbody>
          </table>
          <p>
            {{ t("Duration fields are minutes. Upcoming broadcasts are excluded unless enabled.") }}
          </p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn @click="helpOpen = false">{{ t("Close") }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.mediathek-view {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.filter-wide {
  min-width: 260px;
}
.filter-medium {
  min-width: 150px;
}
.filter-narrow {
  min-width: 110px;
}
.table-card {
  overflow: hidden;
}
.table-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.help-table th,
.help-table td {
  padding: 4px 8px;
  text-align: left;
  vertical-align: top;
}
.help-table th {
  white-space: nowrap;
  font-family: monospace;
}
.stream-actions {
  display: flex;
  justify-content: flex-end;
  gap: 4px;
}
.stream-btn {
  min-width: 34px;
  padding: 0 6px;
  font-size: 11px;
  letter-spacing: 0.02em;
}
</style>

