<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  FilterBar,
  RangeFilterChip,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  TablePager,
} from "../components/ui";
import MultiFilterSelect, { multiFilterText } from "../components/ui/MultiFilterSelect.vue";
import MediathekResultsTable from "../components/MediathekResultsTable.vue";
import {
  getMediathek,
  getMediathekChannels,
  getMediathekFilters,
  getMediathekTopics,
} from "../api";
import { activeRange, activeValue, setFilters } from "../composables/activeFilters";
import { errorMessage, RATING_FILTER_OPTIONS } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import { useRowSelection } from "../composables/useRowSelection";
import AiSearch from "../components/AiSearch.vue";
import { t, tServer } from "../i18n";
import type { MediathekPreset } from "../queryJump";
import type { MediathekRow, MediathekSortField } from "../types";


const PAGE_SIZES = [25, 50, 100, 200, 500];
const TYPING_PAUSE_MS = 500;

const { core } = useAppState();
let pendingTopicAfterChannelChange: string | null | undefined;

const query = ref("");
const channel = ref<string | null>(null);
const topic = ref<string | null>(null);
const genre = ref<string | null>(null);
const type = ref<string | null>(null);
const fromDate = ref("");
const toDate = ref("");
const minMinutes = ref("");
const maxMinutes = ref("");
const minRating = ref<string | null>(null);
const maxRating = ref<string | null>(null);
const future = ref(false);
const sortField = ref<MediathekSortField>("recorded");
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
const genres = ref<string[]>([]);
const types = ref<string[]>([]);
const helpOpen = ref(false);

let timer: number | undefined;
let sequence = 0;

const selection = useRowSelection<MediathekRow>(() => rows.value, (row) => row.id);
const selected = selection.selectedRow;
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / limit.value)));

// Clearing a value triggers the search through the watchers below.
const activeFilters = computed(() =>
  setFilters([
    activeValue(t("Channel"), channel),
    activeValue(t("Genre"), genre, { text: multiFilterText }),
    activeRange(t("Aired"), fromDate, toDate),
    activeValue(t("Topic"), topic, { more: true }),
    activeValue(t("Type"), type, { text: multiFilterText, more: true }),
    activeRange(t("Duration"), minMinutes, maxMinutes, { unit: "min", more: true }),
    activeRange(t("IMDb"), minRating, maxRating, { empty: null, after: () => search(true), more: true }),
    activeValue(t("Include upcoming"), future, { empty: false, text: () => t("Yes"), more: true }),
  ]),
);

const sortOptions = computed(() => [
  { value: "recorded-desc", title: t("Newest first") },
  { value: "recorded", title: t("Oldest first") },
  { value: "title", title: t("Title A-Z") },
  { value: "title-desc", title: t("Title Z-A") },
  { value: "channel", title: t("Channel A-Z") },
  { value: "topic", title: t("Topic A-Z") },
  { value: "length", title: t("Shortest first") },
  { value: "length-desc", title: t("Longest first") },
  { value: "imdb-desc", title: t("IMDb best first") },
  { value: "imdb", title: t("IMDb worst first") },
  { value: "genres", title: t("Genre A-Z") },
  { value: "genres-desc", title: t("Genre Z-A") },
  { value: "types", title: t("Type A-Z") },
  { value: "types-desc", title: t("Type Z-A") },
]);

function setDateBound(target: "from" | "to", value: unknown): void {
  const text = value === null || value === undefined ? "" : String(value);
  if (target === "from") fromDate.value = text;
  else toDate.value = text;
}

function setDurationBound(target: "min" | "max", value: unknown): void {
  const text = value === null || value === undefined ? "" : String(value);
  if (target === "min") minMinutes.value = text;
  else maxMinutes.value = text;
}

function setRatingBound(target: "min" | "max", value: string | number | null): void {
  const text = value === null ? null : String(value);
  if (target === "min") minRating.value = text;
  else maxRating.value = text;
  search(true);
}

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
    const [channelResult, filterResult] = await Promise.all([
      getMediathekChannels(),
      getMediathekFilters(),
    ]);
    channels.value = channelResult.channels;
    genres.value = filterResult.genres;
    types.value = filterResult.types;
    await loadTopics(channel.value);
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
        fromDate: fromDate.value || null,
        toDate: toDate.value || null,
        minRating: minRating.value ? Number(minRating.value) : null,
        maxRating: maxRating.value ? Number(maxRating.value) : null,
        future: future.value,
        genre: genre.value,
        type: type.value,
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
  const field = key as MediathekSortField;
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
  sortField.value = field as MediathekSortField;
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
  genre.value = null;
  type.value = null;
  fromDate.value = "";
  toDate.value = "";
  minMinutes.value = "";
  maxMinutes.value = "";
  minRating.value = null;
  maxRating.value = null;
  future.value = false;
  sortField.value = "recorded";
  sortDescending.value = true;
  void loadTopics(null);
  search(true);
}

function applyPreset(preset: MediathekPreset): void {
  const channelChanged = channel.value !== preset.channel;
  pendingTopicAfterChannelChange = channelChanged ? preset.topic : undefined;
  query.value = preset.query;
  channel.value = preset.channel;
  topic.value = preset.topic;
  genre.value = preset.genre;
  type.value = preset.type;
  fromDate.value = preset.from;
  toDate.value = preset.to;
  minMinutes.value = preset.minMinutes;
  maxMinutes.value = preset.maxMinutes;
  minRating.value = preset.minRating;
  maxRating.value = preset.maxRating;
  future.value = preset.future;
  sortField.value = preset.sortField;
  sortDescending.value = preset.sortDescending;
  page.value = 0;
  if (!channelChanged) search(true);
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

watch(channel, (value) => {
  if (pendingTopicAfterChannelChange !== undefined) {
    topic.value = pendingTopicAfterChannelChange;
    pendingTopicAfterChannelChange = undefined;
  } else {
    topic.value = null;
  }
  // Topic choices are independent of the search. Schedule the channel change
  // in the same debounce window as the other fields in a preset.
  void loadTopics(value);
  search(true);
});
watch(
  [query, topic, genre, type, fromDate, toDate, minMinutes, maxMinutes, future],
  () => search(true),
);
watch(
  () => core.mediathekSearch.value?.nonce,
  () => {
    const request = core.mediathekSearch.value;
    if (request) applyPreset(request.preset);
  },
  { immediate: true },
);
onMounted(() => {
  void loadOptions();
  search();
});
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
      <AiSearch view="mediathek" :apply="applyPreset" />
      <FilterBar :active="activeFilters">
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
        <MultiFilterSelect
          v-model="genre"
          :items="genres"
          :label="t('Genre')"
          density="compact"
          hide-details
          clearable
          class="filter-medium"
        />
        <RangeFilterChip
          :label="t('Aired')"
          kind="date"
          :from="fromDate"
          :to="toDate"
          @update:from="(value) => setDateBound('from', value)"
          @update:to="(value) => setDateBound('to', value)"
        />
        <template #more>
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
          <MultiFilterSelect
            v-model="type"
            :items="types"
            :label="t('Type')"
            density="compact"
            hide-details
            clearable
            class="filter-medium"
          />
          <RangeFilterChip
            :label="t('Duration')"
            kind="number"
            unit="min"
            :min="0"
            :step="1"
            :from="minMinutes"
            :to="maxMinutes"
            @update:from="(value) => setDurationBound('min', value)"
            @update:to="(value) => setDurationBound('max', value)"
          />
          <RangeFilterChip
            :label="t('IMDb')"
            :items="RATING_FILTER_OPTIONS"
            :from="minRating"
            :to="maxRating"
            @update:from="(value) => setRatingBound('min', value)"
            @update:to="(value) => setRatingBound('max', value)"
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
        </template>
        <template #actions>
          <div class="filter-actions">
            <v-btn
              icon="mdi-filter-remove-outline"
              variant="text"
              size="small"
              :title="t('Clear filters')"
              :aria-label="t('Clear filters')"
              @click="reset"
            />
          </div>
        </template>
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
      <v-alert v-if="error" type="warning" density="compact" class="ma-3">{{ tServer(error) }}</v-alert>
      <v-alert v-if="warnings.length" type="info" density="compact" class="ma-3">
        {{
          t("Some search terms are not available in MediathekViewWeb: {terms}", {
            terms: warnings.join(", "),
          })
        }}
      </v-alert>
      <MediathekResultsTable
        v-if="!error || rows.length"
        :rows="rows"
        :sort-field="sortField"
        :sort-descending="sortDescending"
        :loading="loading"
        :active-key="selection.selectedKey.value"
        @update:sort="onSort"
        @row-click="selection.toggle"
      />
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
            {{
              t(
                "Duration fields are minutes. The date filter uses the broadcast date. Upcoming broadcasts are excluded unless enabled.",
              )
            }}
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
</style>

