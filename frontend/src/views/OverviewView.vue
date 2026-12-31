<script setup lang="ts">
import { computed, onMounted, watch } from "vue";
import SearchHelp from "../components/SearchHelp.vue";
import MultiFilterSelect, { multiFilterText } from "../components/ui/MultiFilterSelect.vue";
import MediathekResultsTable from "../components/MediathekResultsTable.vue";
import {
  DataTable,
  EmptyState,
  FilterBar,
  MetricCard,
  RangeFilterChip,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { activeRange, activeValue, setFilters } from "../composables/activeFilters";
import {
  canonicalGenreFromBucket,
  dateLocaleTag,
  formatBytes,
  resolutionScore,
} from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import type { GlobalSortField } from "../composables/useOverviewState";
import { useRowSelection } from "../composables/useRowSelection";
import AiSearch from "../components/AiSearch.vue";
import { t, tServer } from "../i18n";
import { formatServiceTimeOnly } from "../time";
import { timerDurationMinutes } from "../timerPolicy";
import type { LibraryRow, MediathekRow, MediathekSortField, TimerRecord } from "../types";
import LibraryMoveDialog from "./LibraryMoveDialog.vue";

const { core, overview, library, marks, dialogs, timers, config } = useAppState();

const dateLocale = computed(() => dateLocaleTag());
const timezone = computed(
  () => core.status.value?.timezone ?? config.config.value?.timer.timezone ?? "Europe/Berlin",
);
function markText(value: string | null): string {
  return marks.markStatusFilters.value.find((option) => option.value === value)?.title ?? "";
}

const activeFilters = computed(() => {
  const after = overview.onGlobalFilter;
  return setFilters([
    activeValue(t("Genre"), overview.libraryContentGenre, { text: multiFilterText, after }),
    activeValue(t("Status"), overview.globalMarkStatus, { text: markText, after }),
    activeRange(t("Recorded"), overview.globalFrom, overview.globalTo, { after }),
    activeValue(t("Media path"), overview.globalGenre, { more: true, after }),
    activeValue(t("Type"), overview.globalMediathekType, { text: multiFilterText, more: true, after }),
    activeValue(t("Resolution"), overview.globalResolution, { more: true, after }),
    activeValue(t("Audio"), overview.globalAudio, { more: true, after }),
    activeRange(t("Duration"), overview.globalMinMinutes, overview.globalMaxMinutes, { unit: "min", more: true, after }),
    activeRange(t("Year"), overview.globalYearFrom, overview.globalYearTo, { more: true, after }),
    activeRange(t("Own rating"), overview.globalMinOwnRating, overview.globalMaxOwnRating, { more: true, after }),
    activeRange(t("IMDb"), overview.globalMinRating, overview.globalMaxRating, { more: true, after }),
    activeRange(t("IMDb votes"), overview.globalMinVotes, overview.globalMaxVotes, { more: true, after }),
    activeRange(t("TMDB"), overview.globalMinTmdbRating, overview.globalMaxTmdbRating, { more: true, after }),
  ]);
});

const isAdmin = computed(() => core.session.value?.role === "admin");
// user_ro may search, play and edit its own marks; the server refuses the rest here.
const canChange = computed(() => core.session.value?.role !== "user_ro");
const canOpenMovieDb = computed(() =>
  core.visibleTabs.value.some((tab) => tab.value === "movie-db"),
);

function timerRowKey(row: TimerRecord): string {
  return row.guid || row.timer_id;
}

const librarySelection = useRowSelection<LibraryRow>(
  () => overview.globalLibraryRows.value,
  (row) => row.path,
);
const recordingSelection = useRowSelection<LibraryRow>(
  () => overview.globalRecordings.value,
  (row) => row.path,
);
const mediathekSelection = useRowSelection<MediathekRow>(
  () => overview.globalMediathek.value,
  (row) => row.id,
);
const timerSelection = useRowSelection<TimerRecord>(
  () => overview.globalTimerRows.value,
  timerRowKey,
);

const selectedLibraryRow = librarySelection.selectedRow;
const selectedRecordingRow = recordingSelection.selectedRow;
const selectedTimerRow = timerSelection.selectedRow;
watch(
  [() => overview.mediathekPage.value, () => overview.globalLimit.value],
  () => mediathekSelection.clear(),
);

watch(
  [() => overview.globalPage.value, () => overview.globalLimit.value],
  () => librarySelection.clear(),
);

function playTooltip(row: { path: string; play?: { name: string; url: string }[] } | null): string {
  if (!row) return t("Select a row first");
  if (core.canPlayLibrary(row)) return row.path;
  return core.httpPlayMode.value ? t("The recording path is missing") : t("No playback target is configured");
}

function toTone(color: string): StatusTone {
  switch (color) {
    case "primary":
    case "success":
    case "warning":
    case "error":
    case "info":
    case "secondary":
      return color;
    default:
      return "neutral";
  }
}

function markStatusTone(status: string | null | undefined): StatusTone {
  switch (status) {
    case "gesehen":
      return "success";
    case "schauen":
      return "info";
    case "neu":
      return "primary";
    case "kein_interesse":
      return "neutral";
    default:
      return "neutral";
  }
}

function assignFilter<T>(target: { value: T }, value: unknown): void {
  target.value = (value ?? null) as T;
}

function logStatusTone(status: string | null | undefined): StatusTone {
  if (status === "current") return "success";
  if (status === "outdated") return "warning";
  if (status === "missing") return "error";
  return "neutral";
}

// Media Library table (server-backed sort via overview.toggleGlobalSort)
const libraryColumns = computed<DataTableColumn<LibraryRow>[]>(() => [
  {
    key: "name",
    label: t("Name"),
    grow: true,
    growMax: "360px",
    cycleKeys: ["name", "episode"],
  },
  { key: "genre", label: t("Media path") },
  { key: "content_genre", label: t("Genre"), wrap: true },
  { key: "program_type", label: t("Type"), wrap: true },
  { key: "year", label: t("Year"), numeric: true, align: "right" },
  { key: "recorded", label: t("Recorded"), nowrap: true },
  { key: "resolution", label: t("Resolution"), nowrap: true },
  { key: "length", label: t("Length"), numeric: true, align: "right", nowrap: true },
  { key: "audio", label: t("Audio") },
  { key: "rating", label: t("Rating"), numeric: true, align: "right" },
  { key: "status", label: t("Status") },
  { key: "imdb", label: t("IMDb"), numeric: true, align: "right", nowrap: true },
  { key: "imdb_votes", label: t("IMDb votes"), numeric: true, align: "right", nowrap: true },
  { key: "log", label: t("Log") },
  { key: "errors", label: t("Errors"), numeric: true, align: "right", nowrap: true },
]);

function onLibrarySort(key: string): void {
  const mapped: GlobalSortField = key === "episode" ? "name" : (key as GlobalSortField);
  overview.toggleGlobalSort(mapped);
}

// Recording Drive table (fully independent client-side sort state per AGENTS.md)
const recordingColumns = computed<DataTableColumn<LibraryRow>[]>(() => [
  {
    key: "name",
    label: t("Name"),
    grow: true,
    growMax: "360px",
    sortBy: (row) => row.name || null,
  },
  {
    key: "genre",
    label: t("Genre"),
    wrap: true,
    sortBy: (row) =>
      row.content_genres?.[0] ?? canonicalGenreFromBucket(row.genre),
  },
  {
    key: "year",
    label: t("Year"),
    numeric: true,
    align: "right",
    sortBy: (row) => row.year ?? null,
  },
  {
    key: "recorded",
    label: t("Recorded"),
    nowrap: true,
    sortBy: (row) => row.recorded_at || null,
  },
  {
    key: "resolution",
    label: t("Resolution"),
    nowrap: true,
    sortBy: (row) =>
      resolutionScore(row.resolution) ||
      (row.width && row.height ? row.width * row.height : null),
  },
  {
    key: "length",
    label: t("Length"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.duration_minutes ?? null,
  },
  {
    key: "audio",
    label: t("Audio"),
    sortBy: (row) => row.audio || null,
  },
  {
    key: "rating",
    label: t("Rating"),
    numeric: true,
    align: "right",
    sortBy: (row) => row.rating ?? null,
  },
  {
    key: "status",
    label: t("Status"),
    sortBy: (row) => (row.status ? marks.statusLabel(row.status) : null),
  },
]);


// Overview Timers table (independent client-side sort state)
const timerColumns = computed<DataTableColumn<TimerRecord>[]>(() => [
  {
    key: "programme",
    label: t("Programme"),
    grow: true,
    sortBy: (row) => row.title || null,
  },
  {
    key: "year",
    label: t("Year"),
    numeric: true,
    align: "right",
    sortBy: (row) => row.year ?? null,
  },
  {
    key: "start",
    label: t("Timer start"),
    nowrap: true,
    sortBy: (row) => row.start || null,
  },
  {
    key: "channel",
    label: t("Channel and slot"),
    sortBy: (row) => row.channel_name || null,
  },
  {
    key: "reason",
    label: t("Programmed because"),
    grow: true,
    sortBy: (row) => tServer(row.reason) || null,
  },
  {
    key: "state",
    label: t("State"),
    sortBy: (row) => (row.recording ? 0 : row.open ? 1 : 2),
  },
]);

function formatSlot(timer: TimerRecord): string {
  const start = formatServiceTimeOnly(timer.epg_start, timezone.value);
  const stop = formatServiceTimeOnly(timer.epg_stop, timezone.value);
  return `${start}–${stop}`;
}

function slotNote(timer: TimerRecord): string {
  return timer.epg_source === "journal" ? "" : t("timer window");
}

function timerRuntime(timer: TimerRecord): string {
  const minutes = timerDurationMinutes(timer);
  return minutes === null ? "" : `${minutes} min`;
}

const globalPageSizes: number[] = [...overview.GLOBAL_PAGE_SIZES];
const globalGenres: string[] = [...overview.globalGenres];

onMounted(() => {
  void overview.loadQualityFacets();
});

function onGlobalLimitChange(value: number): void {
  overview.globalLimit.value = value;
  void overview.runGlobalSearch(true);
}

function onMediathekSort(field: string): void {
  overview.toggleMediathekSort(field as MediathekSortField);
}
</script>

<template>
  <div class="overview-view view-stack">
    <SectionHeader
      :title="t('System overview')"
      :eyebrow="t('Automatic selection')"
      :help-text="
        t(
          'Monitoring and policy status. Matching events proceed automatically; no per-event approval is required.',
        )
      "
    >
      <template #actions>
        <div
          v-if="overview.globalLoading.value || core.pendingAreas.value.length"
          class="search-status"
        >
          <v-progress-circular indeterminate size="12" width="2" color="primary" />
          <span v-if="overview.globalLoading.value">{{
            t("Searching the library and the recording drive …")
          }}</span>
          <span v-else>{{ t("Updating {areas} …", { areas: core.pendingLabel.value }) }}</span>
        </div>
      </template>
    </SectionHeader>

    <v-alert
      v-if="isAdmin && library.libraryUndoAvailable.value"
      type="info"
      variant="tonal"
      density="compact"
    >
      <div class="alert-row">
        <span>
          {{
            t("The last media move can be undone ({count} items).", {
              count: library.libraryUndoCount.value,
            })
          }}
        </span>
        <v-btn
          size="small"
          variant="outlined"
          color="primary"
          rounded="pill"
          prepend-icon="mdi-undo"
          :loading="library.libraryUndoBusy.value"
          @click="library.undoLastLibraryMove"
        >
          {{ t("Undo last move") }}
        </v-btn>
      </div>
      <div v-if="library.libraryUndoError.value" class="undo-banner__error">
        {{ tServer(library.libraryUndoError.value) }}
      </div>
    </v-alert>

    <v-card class="content-card" elevation="0">
      <SectionHeader
        :level="3"
        :title="t('Library, recording drive and timers')"
        :eyebrow="t('Search everywhere')"
      />

      <AiSearch v-if="canChange" view="overview" :apply="overview.openWithPreset" />
      <FilterBar class="global-filters" :active="activeFilters">
        <v-text-field
          :model-value="overview.globalQuery.value"
          :label="t('Title, series or file name')"
          class="filter-wide"
          density="compact"
          hide-details
          clearable
          prepend-inner-icon="mdi-magnify"
          :loading="overview.globalLoading.value"
          @update:model-value="overview.onGlobalQuery"
        />
        <MultiFilterSelect
          v-model="overview.libraryContentGenre.value"
          :items="overview.globalContentGenres.value"
          :label="t('Genre')"
          class="filter-genre"
          density="compact"
          hide-details
          clearable
          @update:model-value="overview.onGlobalFilter"
        />
        <v-select
          v-model="overview.globalMarkStatus.value"
          class="filter-status"
          :items="marks.markStatusFilters.value"
          item-title="title"
          item-value="value"
          :label="t('Status')"
          density="compact"
          hide-details
          clearable
          @update:model-value="overview.onGlobalFilter"
        />
        <RangeFilterChip
          :label="t('Recorded')"
          kind="date"
          :from="overview.globalFrom.value"
          :to="overview.globalTo.value"
          @update:from="
            (value) => {
              assignFilter(overview.globalFrom, value);
              overview.onGlobalFilter();
            }
          "
          @update:to="
            (value) => {
              assignFilter(overview.globalTo, value);
              overview.onGlobalFilter();
            }
          "
        />
        <template #more>
          <v-select
            v-model="overview.globalGenre.value"
            :items="globalGenres"
            :label="t('Media path')"
            class="filter-genre"
            density="compact"
            hide-details
            clearable
            @update:model-value="overview.onGlobalFilter"
          />
          <MultiFilterSelect
            v-model="overview.globalMediathekType.value"
            :items="overview.globalProgramTypes.value"
            :label="t('Type')"
            class="filter-genre"
            density="compact"
            hide-details
            clearable
            @update:model-value="overview.onGlobalFilter"
          />
          <v-select
            v-model="overview.globalResolution.value"
            :items="overview.globalResolutions.value"
            :label="t('Resolution')"
            class="filter-genre"
            density="compact"
            hide-details
            clearable
            @update:model-value="overview.onGlobalFilter"
          />
          <v-select
            v-model="overview.globalAudio.value"
            :items="overview.globalAudios.value"
            :label="t('Audio')"
            class="filter-genre"
            density="compact"
            hide-details
            clearable
            @update:model-value="overview.onGlobalFilter"
          />
          <RangeFilterChip
            :label="t('Duration')"
            kind="number"
            unit="min"
            :min="0"
            :step="1"
            :from="overview.globalMinMinutes.value"
            :to="overview.globalMaxMinutes.value"
            @update:from="
              (value) => {
                assignFilter(overview.globalMinMinutes, value);
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                assignFilter(overview.globalMaxMinutes, value);
                overview.onGlobalFilter();
              }
            "
          />
          <RangeFilterChip
            :label="t('Year')"
            :items="overview.globalYears.value"
            :from="overview.globalYearFrom.value"
            :to="overview.globalYearTo.value"
            @update:from="
              (value) => {
                assignFilter(overview.globalYearFrom, value);
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                assignFilter(overview.globalYearTo, value);
                overview.onGlobalFilter();
              }
            "
          />
          <RangeFilterChip
            :label="t('Own rating')"
            :items="overview.ownRatingOptions"
            :from="overview.globalMinOwnRating.value"
            :to="overview.globalMaxOwnRating.value"
            @update:from="
              (value) => {
                assignFilter(overview.globalMinOwnRating, value);
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                assignFilter(overview.globalMaxOwnRating, value);
                overview.onGlobalFilter();
              }
            "
          />
          <RangeFilterChip
            :label="t('IMDb')"
            :items="overview.ratingOptions"
            :from="overview.globalMinRating.value"
            :to="overview.globalMaxRating.value"
            @update:from="
              (value) => {
                assignFilter(overview.globalMinRating, value);
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                assignFilter(overview.globalMaxRating, value);
                overview.onGlobalFilter();
              }
            "
          />
          <RangeFilterChip
            :label="t('IMDb votes')"
            kind="number"
            :min="0"
            :step="1"
            :from="overview.globalMinVotes.value"
            :to="overview.globalMaxVotes.value"
            @update:from="
              (value) => {
                overview.globalMinVotes.value = String(value ?? '');
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                overview.globalMaxVotes.value = String(value ?? '');
                overview.onGlobalFilter();
              }
            "
          />
          <RangeFilterChip
            :label="t('TMDB')"
            :items="overview.ratingOptions"
            :from="overview.globalMinTmdbRating.value"
            :to="overview.globalMaxTmdbRating.value"
            @update:from="
              (value) => {
                assignFilter(overview.globalMinTmdbRating, value);
                overview.onGlobalFilter();
              }
            "
            @update:to="
              (value) => {
                assignFilter(overview.globalMaxTmdbRating, value);
                overview.onGlobalFilter();
              }
            "
          />
          <v-select
            :model-value="overview.globalLimit.value"
            class="filter-narrow"
            :items="globalPageSizes"
            :label="t('Rows')"
            density="compact"
            hide-details
            @update:model-value="(value) => onGlobalLimitChange(Number(value))"
          />
        </template>
        <template #actions>
          <div class="filter-actions">
            <SearchHelp />
            <v-btn
              icon="mdi-filter-remove-outline"
              variant="text"
              size="small"
              :title="t('Clear filters')"
              :aria-label="t('Clear filters')"
              @click="overview.clearGlobalFilters"
            />
          </div>
        </template>
      </FilterBar>

      <v-alert
        v-if="overview.globalError.value"
        type="error"
        variant="tonal"
        density="compact"
        class="filter-alert"
      >
        {{ tServer(overview.globalError.value) }}
      </v-alert>

      <div
        v-if="overview.globalQuery.value.trim() || overview.globalHasFilters.value"
        class="global-results view-stack"
      >
        <p class="filter-note">{{ overview.globalSortLabel.value }}</p>

        <v-alert
          v-if="
            overview.globalMetadataPresentation.value.indexing ||
            overview.globalMetadataPresentation.value.pending ||
            overview.globalMetadataPresentation.value.countsPartial
          "
          type="info"
          variant="tonal"
          density="compact"
          role="status"
          aria-live="polite"
        >
          <v-progress-linear
            v-if="overview.globalMetadataPresentation.value.indexing"
            :model-value="overview.globalMetadataPresentation.value.percent"
            height="3"
            color="primary"
            class="mb-1"
            :aria-label="t('Metadata index progress')"
          />
          <div v-if="overview.globalMetadataPresentation.value.indexing">
            {{
              t("Metadata index: {processed} of {total} recordings processed.", {
                processed: overview.globalMetadataPresentation.value.processed,
                total: overview.globalMetadataPresentation.value.total,
              })
            }}
          </div>
          <div v-if="overview.globalMetadataPresentation.value.warming">
            {{
              t("Sidecar cache is being filled: {processed} of {total} recordings.", {
                processed: overview.globalMetadataPresentation.value.warmProcessed,
                total: overview.globalMetadataPresentation.value.warmTotal,
              })
            }}
          </div>
          <div v-if="overview.globalMetadataPresentation.value.pending">
            {{
              t("Sidecar metadata will be updated on the next full run or Media Library rescan.")
            }}
          </div>
          <div v-if="overview.globalMetadataPresentation.value.countsPartial">
            {{ t("Filtered counts are approximate until metadata indexing completes.") }}
          </div>
        </v-alert>

        <v-card v-if="overview.librarySearchActive.value" class="table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Media Library')"
              :subtitle="t('Click on row to select')"
            >
              <template #actions>
                <div class="table-header-actions">
                  <RowActionBtn
                    tone="primary"
                    icon="mdi-play"
                    :disabled="!selectedLibraryRow || !core.canPlayLibrary(selectedLibraryRow)"
                    :title="playTooltip(selectedLibraryRow)"
                    @click="selectedLibraryRow && core.playLibraryGuarded(selectedLibraryRow)"
                  >
                    {{ t("Play") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-text-box-outline"
                    :disabled="!selectedLibraryRow"
                    :title="
                      selectedLibraryRow
                        ? t('Description of {name}', { name: selectedLibraryRow.name })
                        : t('Select a row first')
                    "
                    @click="
                      selectedLibraryRow &&
                      dialogs.openSidecars(selectedLibraryRow.path, 'description')
                    "
                  >
                    {{ t("Desc") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-outline"
                    :disabled="!selectedLibraryRow"
                    :title="
                      selectedLibraryRow ? t('Rating, status and note') : t('Select a row first')
                    "
                    @click="selectedLibraryRow && marks.openMarkEditor(selectedLibraryRow)"
                  >
                    {{ t("Marks") }}
                  </RowActionBtn>
                  <RowActionBtn
                    v-if="canChange"
                    tone="neutral"
                    icon="mdi-folder-move-outline"
                    :disabled="!isAdmin || !selectedLibraryRow"
                    :title="
                      selectedLibraryRow ? t('Move movie and sidecars') : t('Select a row first')
                    "
                    @click="
                      isAdmin &&
                      selectedLibraryRow &&
                      library.openLibraryMove(
                        [selectedLibraryRow.path],
                        false,
                        selectedLibraryRow.name,
                      )
                    "
                  >
                    {{ t("Move") }}
                  </RowActionBtn>
                  <RowActionBtn
                    v-if="canChange && selectedLibraryRow?.series_name"
                    tone="neutral"
                    icon="mdi-playlist-play"
                    :title="selectedLibraryRow.series_name"
                    @click="
                      selectedLibraryRow?.series_name &&
                      (core.activeTab.value = 'library') &&
                      library.openSeriesEpisodes(selectedLibraryRow.series_name)
                    "
                  >
                    {{ t("Series info") }}
                  </RowActionBtn>
                </div>
                <StatusPill tone="neutral">
                  {{ overview.globalMetadataPresentation.value.countsPartial ? "~" : ""
                  }}{{ overview.globalTotal.value }}
                </StatusPill>
              </template>
            </SectionHeader>
          </div>
          <DataTable
            :rows="overview.globalLibraryRows.value"
            :columns="libraryColumns"
            row-key="path"
            server-sort
            :sort-key="overview.globalSortField.value"
            :sort-desc="overview.globalSortDescending.value"
            :loading="overview.globalLoading.value"
            row-clickable
            :active-key="librarySelection.selectedKey.value"
            :empty-text="t('Nothing there.')"
            @update:sort="onLibrarySort"
            @row-click="librarySelection.toggle"
          >
            <template #header-name>
              <span
                :title="
                  t('Click to sort by name, again for descending, again for the episode order')
                "
              >
                {{ t("Name") }}
                <span v-if="overview.globalSortField.value === 'episode'" class="sort-badge"
                  >#</span
                >
              </span>
            </template>
            <template #cell-name="{ row }">
              <div class="dt-title">{{ row.name }}</div>
              <span class="dt-subtitle">{{ row.path }}</span>
            </template>
            <template #cell-genre="{ row }">
              <template v-if="row.genre">{{ row.genre }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-content_genre="{ row }">
              <template v-if="row.content_genres?.length">
                {{ row.content_genres.join(", ") }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-program_type="{ row }">
              <template v-if="row.program_types?.length">
                {{ row.program_types.join(", ") }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-year="{ row }">
              <template v-if="row.year !== null && row.year !== undefined">{{ row.year }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-recorded="{ row }">
              <span v-if="row.recorded_at" class="recorded-stack">
                <span>{{ core.formatRecordedDate(row.recorded_at) }}</span>
                <span class="recorded-time">{{ core.formatRecordedTime(row.recorded_at) }}</span>
              </span>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-resolution="{ row }">
              <template v-if="row.resolution || (row.width && row.height)">
                {{ row.resolution || `${row.width}x${row.height}` }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-length="{ row }">
              <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-audio="{ row }">
              <template v-if="row.audio">{{ row.audio }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-imdb_votes="{ row }">
              <template v-if="row.imdb_votes != null">{{ row.imdb_votes.toLocaleString(dateLocaleTag()) }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-imdb="{ row }">
              <span class="imdb-stack">
                <span class="imdb-cell">
                  <strong v-if="row.imdb_rating != null">{{ row.imdb_rating.toFixed(1) }}</strong>
                  <span v-else class="dt-empty-val">-</span>
                  <a
                    :href="`https://www.imdb.com/find/?q=${encodeURIComponent(row.name)}`"
                    target="_blank"
                    rel="noopener noreferrer"
                    :title="t('Open on IMDb')"
                    @click.stop
                  ><v-icon size="16">mdi-open-in-new</v-icon></a>
                </span>
                <a
                  v-if="row.film_db_tmdb_id != null && canOpenMovieDb"
                  class="imdb-db-link"
                  :href="`/movie-db/?q=${encodeURIComponent(row.name)}`"
                  rel="noopener"
                  :title="t('Open in film database')"
                  @click.stop.prevent="core.openFilmInMovieDb(row.name)"
                ><v-icon size="16">mdi-database-search</v-icon></a>
              </span>
            </template>
            <template #cell-log="{ row }">
              <StatusPill v-if="row.log_status" :tone="logStatusTone(row.log_status)">
                {{ tServer(row.log_status) }}
              </StatusPill>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-errors="{ row }">
              <span
                v-if="row.errors !== null && row.errors !== undefined"
                :class="{ 'error-count': row.errors > 0 }"
              >{{ row.errors }}</span>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-rating="{ row }">
              <template v-if="row.rating !== null && row.rating !== undefined">{{ row.rating }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-status="{ row }">
              <span
                v-if="row.status"
                :title="row.status_at ? `${t('Marked on')} ${core.formatDay(row.status_at)}` : undefined"
              >
                <StatusPill :tone="markStatusTone(row.status)">
                  {{ marks.statusLabel(row.status) }}
                </StatusPill>
              </span>
              <span v-else class="dt-empty-val">-</span>
            </template>
          </DataTable>

          <TablePager
            v-if="overview.globalPageCount.value > 1"
            :page="overview.globalPage.value + 1"
            :page-size="overview.globalLimit.value"
            :total="overview.globalTotal.value"
            :page-size-options="[...overview.GLOBAL_PAGE_SIZES]"
            @update:page="(page) => overview.globalGoToPage(page - 1)"
            @update:page-size="onGlobalLimitChange"
          />
        </v-card>

        <v-card v-if="overview.librarySearchActive.value" class="table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Recording Drive')"
              :subtitle="t('Click on row to select')"
            >
              <template #actions>
                <div class="table-header-actions">
                  <RowActionBtn
                    tone="primary"
                    icon="mdi-play"
                    :disabled="!selectedRecordingRow || !core.canPlayLibrary(selectedRecordingRow)"
                    :title="playTooltip(selectedRecordingRow)"
                    @click="selectedRecordingRow && core.playLibraryGuarded(selectedRecordingRow)"
                  >
                    {{ t("Play") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-text-box-outline"
                    :disabled="!selectedRecordingRow"
                    :title="
                      selectedRecordingRow
                        ? t('Description of {name}', { name: selectedRecordingRow.name })
                        : t('Select a row first')
                    "
                    @click="
                      selectedRecordingRow &&
                      dialogs.openSidecars(selectedRecordingRow.path, 'description')
                    "
                  >
                    {{ t("Desc") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-outline"
                    :disabled="!selectedRecordingRow"
                    :title="
                      selectedRecordingRow ? t('Rating, status and note') : t('Select a row first')
                    "
                    @click="selectedRecordingRow && marks.openMarkEditor(selectedRecordingRow)"
                  >
                    {{ t("Marks") }}
                  </RowActionBtn>
                </div>
                <StatusPill tone="neutral">
                  {{ overview.globalRecordings.value.length }}
                </StatusPill>
              </template>
            </SectionHeader>
          </div>
          <DataTable
            :rows="overview.globalRecordings.value"
            :columns="recordingColumns"
            row-key="path"
            initial-sort-key="name"
            row-clickable
            :active-key="recordingSelection.selectedKey.value"
            :empty-text="t('Nothing there.')"
            @row-click="recordingSelection.toggle"
          >
            <template #cell-name="{ row }">
              <div class="dt-title">{{ row.name }}</div>
              <span class="dt-subtitle">{{ row.path }}</span>
              <span
                v-for="matchPath in row.library_matches ?? []"
                :key="matchPath"
                class="dt-subtitle"
              >
                {{ t("Same Avior name in library: {path}", { path: matchPath }) }}
              </span>
            </template>
            <template #cell-genre="{ row }">
              <template v-if="row.content_genres?.length">
                {{ row.content_genres.join(", ") }}
              </template>
              <template v-else-if="canonicalGenreFromBucket(row.genre)">
                {{ canonicalGenreFromBucket(row.genre) }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-year="{ row }">
              <template v-if="row.year !== null && row.year !== undefined">{{ row.year }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-recorded="{ row }">
              <span v-if="row.recorded_at" class="recorded-stack">
                <span>{{ core.formatRecordedDate(row.recorded_at) }}</span>
                <span class="recorded-time">{{ core.formatRecordedTime(row.recorded_at) }}</span>
              </span>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-resolution="{ row }">
              <template v-if="row.resolution || (row.width && row.height)">
                {{ row.resolution || `${row.width}x${row.height}` }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-length="{ row }">
              <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-audio="{ row }">
              <template v-if="row.audio">{{ row.audio }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-rating="{ row }">
              <template v-if="row.rating !== null && row.rating !== undefined">{{ row.rating }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-status="{ row }">
              <span
                v-if="row.status"
                :title="row.status_at ? `${t('Marked on')} ${core.formatDay(row.status_at)}` : undefined"
              >
                <StatusPill :tone="markStatusTone(row.status)">
                  {{ marks.statusLabel(row.status) }}
                </StatusPill>
              </span>
              <span v-else class="dt-empty-val">-</span>
            </template>
          </DataTable>
        </v-card>


        <v-card v-if="overview.mediathekFilterActive.value" class="table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('MediathekViewWeb')"
              :subtitle="t('Matching broadcasts in the Mediathek')"
            >
              <template #actions>
                <StatusPill tone="neutral">{{ overview.globalMediathekTotal.value }}</StatusPill>
              </template>
            </SectionHeader>
          </div>
          <v-alert
            v-if="overview.globalMediathekError.value"
            type="warning"
            density="compact"
            class="ma-3"
          >
            {{ overview.globalMediathekError.value }}
          </v-alert>
          <v-alert
            v-if="overview.globalMediathekWarnings.value.length"
            type="info"
            density="compact"
            class="ma-3"
          >
            {{
              t("Some search terms are not available in MediathekViewWeb: {terms}", {
                terms: overview.globalMediathekWarnings.value.join(", "),
              })
            }}
          </v-alert>
          <MediathekResultsTable
            :rows="overview.globalMediathek.value"
            :sort-field="overview.mediathekSortField.value"
            :sort-descending="overview.mediathekSortDescending.value"
            :loading="overview.globalLoading.value"
            :active-key="mediathekSelection.selectedKey.value"
            @update:sort="onMediathekSort"
            @row-click="mediathekSelection.toggle"
          />
          <TablePager
            v-if="overview.mediathekPageCount.value > 1"
            :page="overview.mediathekPage.value + 1"
            :page-size="overview.globalLimit.value"
            :total="overview.globalMediathekTotal.value"
            :page-size-options="[...globalPageSizes]"
            @update:page="(page: number) => overview.mediathekGoToPage(page - 1)"
            @update:page-size="onGlobalLimitChange"
          />
        </v-card>


        <v-card v-if="overview.librarySearchActive.value" class="table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Timers')"
              :subtitle="t('Click on row to select')"
            >
              <template #actions>
                <div class="table-header-actions">
                  <RowActionBtn
                    v-if="canChange"
                    tone="primary"
                    icon="mdi-play"
                    :disabled="!selectedTimerRow || !(selectedTimerRow.play ?? []).length"
                    :title="
                      selectedTimerRow
                        ? (selectedTimerRow.play ?? []).length
                          ? selectedTimerRow.existing || ''
                          : t('No playback target is configured')
                        : t('Select a row first')
                    "
                    @click="selectedTimerRow && core.play(selectedTimerRow)"
                  >
                    {{ t("Play") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-text-box-outline"
                    :disabled="
                      !selectedTimerRow ||
                      (!selectedTimerRow.description && !selectedTimerRow.existing)
                    "
                    :title="
                      selectedTimerRow
                        ? selectedTimerRow.description || selectedTimerRow.existing
                          ? t('Description of this airing')
                          : t('No description available')
                        : t('Select a row first')
                    "
                    @click="selectedTimerRow && dialogs.showTimerDescription(selectedTimerRow)"
                  >
                    {{ t("Desc") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-file-document-multiple-outline"
                    :disabled="!selectedTimerRow || !selectedTimerRow.existing"
                    :title="
                      selectedTimerRow
                        ? selectedTimerRow.existing ||
                          t('The library holds no copy of this recording')
                        : t('Select a row first')
                    "
                    @click="
                      selectedTimerRow &&
                      selectedTimerRow.existing &&
                      dialogs.openSidecars(selectedTimerRow.existing)
                    "
                  >
                    {{ t("Files") }}
                  </RowActionBtn>
                  <RowActionBtn
                    v-if="canChange"
                    tone="error"
                    icon="mdi-minus-circle-outline"
                    :disabled="!selectedTimerRow"
                    :title="selectedTimerRow ? t('Exclude') : t('Select a row first')"
                    @click="selectedTimerRow && timers.onExcludeTimer(selectedTimerRow)"
                  >
                    {{ t("Exclude") }}
                  </RowActionBtn>
                </div>
                <StatusPill tone="neutral">
                  {{ overview.globalTimerRows.value.length }}
                </StatusPill>
              </template>
            </SectionHeader>
          </div>
          <DataTable
            :rows="overview.globalTimerRows.value"
            :columns="timerColumns"
            :row-key="timerRowKey"
            initial-sort-key="start"
            row-clickable
            :active-key="timerSelection.selectedKey.value"
            :empty-text="t('Nothing there.')"
            @row-click="timerSelection.toggle"
          >
            <template #cell-programme="{ row }">
              <div class="dt-title">{{ row.title }}</div>
              <span v-if="row.file_name" class="dt-subtitle">{{ row.file_name }}</span>
              <span v-else-if="row.subtitle" class="dt-subtitle">{{ row.subtitle }}</span>
              <span v-if="row.existing" class="dt-subtitle timer-path">{{ row.existing }}</span>
              <span class="dt-subtitle">{{ row.movie_key ?? t("Movie identity unresolved") }}</span>
            </template>
            <template #cell-year="{ row }">
              <template v-if="row.year !== null && row.year !== undefined">{{ row.year }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-start="{ row }">
              {{ core.formatDate(row.start) }}
            </template>
            <template #cell-channel="{ row }">
              {{ row.channel_name }}
              <span class="dt-subtitle">
                {{ formatSlot(row) }}
                <template v-if="timerRuntime(row)"> · {{ timerRuntime(row) }}</template>
                <template v-if="slotNote(row)"> · {{ slotNote(row) }}</template>
              </span>
            </template>
            <template #cell-reason="{ row }">
              <span v-if="tServer(row.reason)" class="reason-cell">{{ tServer(row.reason) }}</span>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-state="{ row }">
              <StatusPill :tone="row.recording ? 'warning' : row.open ? 'success' : 'secondary'">
                {{ t(row.recording ? "Recording" : row.open ? "Scheduled" : "Completed") }}
              </StatusPill>
            </template>
          </DataTable>
        </v-card>
      </div>
    </v-card>

    <v-alert
      v-if="core.status.value?.unavailable_channels?.length"
      type="warning"
      variant="tonal"
      density="compact"
    >
      <div class="run-error-title">{{ t("Configured channels are not in the Media Server") }}</div>
      <ul class="channel-list">
        <li v-for="name in core.status.value.unavailable_channels" :key="name">{{ name }}</li>
      </ul>
    </v-alert>

    <div class="metric-grid">
      <MetricCard
        :label="t('Media Server')"
        icon="mdi-server-network"
        :tone="toTone(core.connectionColor.value)"
        :footnote="core.status.value?.server_url ?? t('URL not configured')"
      >
        <template #value>
          <span :class="`text-${core.connectionColor.value}`">{{
            core.connectionLabel.value
          }}</span>
        </template>
      </MetricCard>

      <MetricCard
        :label="t('EPG events reviewed')"
        icon="mdi-calendar-search"
        tone="info"
        :value="core.status.value?.epg_events_seen ?? 0"
        :footnote="
          core.status.value?.epg_refreshed_at
            ? t('EPG fetched {when}', {
                when: new Date(core.status.value.epg_refreshed_at).toLocaleString(dateLocale),
              })
            : t('EPG not fetched yet')
        "
      />

      <MetricCard
        :label="t('Managed timers')"
        icon="mdi-timer-check-outline"
        tone="primary"
        :value="timers.timers.value.managed.length"
        :footnote="
          t('{count} external timers left untouched', {
            count: timers.timers.value.external.length,
          })
        "
      />

      <MetricCard
        :label="t('Last reconciliation')"
        icon="mdi-clock-outline"
        :tone="toTone(core.statusColor.value)"
        compact-value
        :value="core.formatDate(core.status.value?.last_run_at)"
      >
        <template #footnote>
          <span v-if="core.status.value?.last_error" class="metric-foot-line">{{
            tServer(core.status.value.last_error)
          }}</span>
          <span class="metric-foot-line">{{
            core.status.value?.library_scanned_at
              ? t("Media Library updated {when}", {
                  when: core.formatDate(core.status.value.library_scanned_at),
                })
              : t("Media Library not scanned yet")
          }}</span>
        </template>
      </MetricCard>
    </div>

    <div class="overview-grid">
      <v-card class="content-card overview-card" elevation="0">
        <SectionHeader :level="3" :title="t('Configured movie roots')" :eyebrow="t('Library')">
          <template #actions>
            <StatusPill :tone="core.status.value?.scan_errors.length ? 'warning' : 'success'">
              {{
                core.status.value?.scan_errors.length
                  ? t("Needs attention")
                  : core.status.value?.library_scanned_at
                    ? t("{count} recordings", {
                        count: (core.status.value?.library_movies ?? 0).toLocaleString(dateLocale),
                      })
                    : t("Waiting for scan")
              }}
            </StatusPill>
          </template>
        </SectionHeader>

        <div v-if="core.rootList.value.length" class="root-list">
          <div v-for="root in core.rootList.value" :key="root" class="root-row">
            <span
              class="root-indicator"
              :class="core.scannedRootSet.value.has(root) ? 'root-ok' : 'root-pending'"
            />
            <code class="root-path" :title="root">{{ root }}</code>
            <StatusPill
              :tone="core.scannedRootSet.value.has(root) ? 'success' : 'neutral'"
              class="root-state-pill"
            >
              <template v-if="core.scannedRootSet.value.has(root)">
                <span class="root-state-pill__files">
                  {{
                    t("{count} files", {
                      count: (core.status.value?.root_counts?.[root] ?? 0).toLocaleString(dateLocale),
                    })
                  }}
                </span>
                <span v-if="core.status.value?.root_bytes?.[root]" class="root-state-pill__size">
                  {{ formatBytes(core.status.value.root_bytes[root]) }}
                </span>
              </template>
              <span v-else class="root-state-pill__single">
                {{ t(core.status.value?.last_run_at ? "Not scanned yet" : "Not scanned") }}
              </span>
            </StatusPill>
          </div>
        </div>
        <EmptyState v-else :message="t('Configure at least one movie root.')" compact />

        <v-alert
          v-for="error in core.status.value?.scan_errors ?? []"
          :key="error"
          class="root-error"
          type="error"
          variant="tonal"
          density="compact"
        >
          {{ tServer(error) }}
        </v-alert>
      </v-card>

      <v-card class="content-card overview-card" elevation="0">
        <SectionHeader :level="3" :title="t('Reconciliation result')" :eyebrow="t('Latest run')">
          <template #actions>
            <StatusPill :tone="toTone(core.statusColor.value)">
              {{ t(core.status.value?.status ?? "not-run") }}
            </StatusPill>
          </template>
        </SectionHeader>

        <div v-if="core.status.value?.status === 'running'" class="phase-live">
          <strong>{{ t(core.status.value?.phase || "working") }}</strong>
          <span v-if="core.status.value?.phase_detail">
            · {{ tServer(core.status.value.phase_detail) }}</span
          >
        </div>

        <div class="run-counts">
          <div class="run-count-tile run-count-tile--add">
            <strong>{{ core.status.value?.timers_added ?? 0 }}</strong>
            <span>{{ t("added") }}</span>
          </div>
          <div class="run-count-tile run-count-tile--change">
            <strong>{{ core.status.value?.timers_edited ?? 0 }}</strong>
            <span>{{ t("edited") }}</span>
          </div>
          <div class="run-count-tile run-count-tile--destroy">
            <strong>{{ core.status.value?.timers_deleted ?? 0 }}</strong>
            <span>{{ t("removed") }}</span>
          </div>
          <div class="run-count-tile run-count-tile--skipped">
            <strong>{{ core.status.value?.timers_skipped ?? 0 }}</strong>
            <span>{{ t("skipped") }}</span>
          </div>
          <div
            v-if="(core.status.value?.timers_frozen ?? 0) > 0"
            class="run-count-tile run-count-tile--info"
          >
            <strong>{{ core.status.value?.timers_frozen }}</strong>
            <span>{{ t("frozen") }}</span>
          </div>
        </div>

        <v-alert
          v-for="conflict in core.status.value?.reconciliation_conflicts ?? []"
          :key="conflict"
          class="root-error"
          type="warning"
          variant="tonal"
          density="compact"
        >
          {{ tServer(conflict) }}
        </v-alert>

        <p
          v-if="!core.status.value?.reconciliation_conflicts.length && !core.status.value?.last_error"
          class="muted small-note reconciliation-note"
        >
          {{ t("Managed timers are reconciled against current EPG and library data.") }}
        </p>

        <div
          v-if="
            core.status.value?.phase_timings && Object.keys(core.status.value.phase_timings).length
          "
          class="phase-timings"
        >
          <span
            v-for="(seconds, phase) in core.status.value.phase_timings"
            :key="phase"
            class="phase-item"
          >
            {{ phase }} {{ seconds.toFixed(1) }}s
          </span>
        </div>
      </v-card>
    </div>

    <LibraryMoveDialog />
  </div>
</template>

<style scoped>
.filter-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
}

.imdb-votes {
  opacity: 0.75;
  font-size: var(--text-xs);
}

.imdb-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.recorded-stack {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
}

.recorded-time {
  color: var(--muted, #6b7a74);
  font-size: var(--text-sm);
}

.imdb-stack {
  display: inline-flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
}

.imdb-db-link {
  display: inline-flex;
  align-items: center;
  height: 16px;
}

.filter-alert {
  margin-top: 12px;
}

.global-results {
  margin-top: 12px;
}

.undo-banner__error {
  margin-top: 4px;
  color: var(--tone-error-fg);
  font-weight: 600;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  margin-top: 0;
  align-items: stretch;
}

.overview-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.root-list {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  column-gap: 12px;
  row-gap: 8px;
  margin-top: 4px;
  min-width: 0;
}

.root-row {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: subgrid;
  align-items: center;
  min-width: 0;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
}

.root-path {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  line-height: 1.4;
  color: var(--text-primary);
}

.root-state-pill {
  justify-self: stretch;
  justify-content: space-between;
  gap: 10px;
  min-width: 0;
}

.root-state-pill__files,
.root-state-pill__size {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.root-state-pill__files {
  flex: 1 1 auto;
  text-align: left;
}

.root-state-pill__files:only-child,
.root-state-pill__single {
  width: 100%;
  text-align: center;
}

.root-state-pill__size {
  min-width: calc(7.4ch + 10px);
  padding-left: 10px;
  text-align: right;
  border-left: 1px solid color-mix(in srgb, currentColor 28%, transparent);
}

@media (max-width: 640px) {
  .root-list {
    grid-template-columns: minmax(0, 1fr);
  }

  .root-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 10px;
  }

  .root-path {
    flex: 1 1 160px;
  }

  .root-state-pill {
    margin-left: auto;
  }
}

.run-counts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 10px;
  margin: 4px 0 12px;
}

.run-count-tile {
  display: grid;
  gap: 3px;
  padding: 12px 14px;
  border-radius: var(--radius-sm);
  background: var(--bg-sidebar, var(--surface-subtle));
  border: 1px solid var(--border-subtle, var(--border));
  min-width: 0;
}

.run-count-tile strong {
  font-size: var(--text-xl);
  font-weight: 650;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary, var(--ink));
}

.run-count-tile span {
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
}

.run-count-tile--add strong {
  color: var(--add, var(--tone-success-fg));
}

.run-count-tile--change strong {
  color: var(--change, var(--tone-warning-fg));
}

.run-count-tile--destroy strong {
  color: var(--destroy, var(--tone-error-fg));
}

.run-count-tile--skipped strong {
  color: var(--skipped, var(--text-secondary));
}

.run-count-tile--info strong {
  color: var(--tone-info-fg);
}

.reconciliation-note {
  margin-top: 4px;
  color: var(--text-muted, var(--muted));
}

.root-error {
  margin-top: 12px;
}

@media (max-width: 960px) {
  .overview-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.reason-cell {
  display: inline-block;
  max-width: 340px;
  white-space: normal;
  overflow-wrap: anywhere;
  font-size: var(--text-sm);
}

.sort-badge {
  display: inline-block;
  margin-left: 3px;
  padding: 0 4px;
  border-radius: 4px;
  background: var(--tone-primary-bg);
  color: var(--tone-primary-fg);
  font-size: var(--text-xs);
  font-weight: 700;
}
.metric-foot-line {
  display: block;
}
</style>
