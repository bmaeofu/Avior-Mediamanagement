<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import ContextAssistant from "../components/ContextAssistant.vue";
import PlaybackTarget from "../components/PlaybackTarget.vue";
import SearchHelp from "../components/SearchHelp.vue";
import MultiFilterSelect, { multiFilterText } from "../components/ui/MultiFilterSelect.vue";
import {
  ConfirmDialog,
  DataTable,
  EmptyState,
  FilterBar,
  PathBadge,
  RangeFilterChip,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  SubTabs,
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { activeRange, activeValue, setFilters } from "../composables/activeFilters";
import { actionColor, dateLocaleTag, resolutionScore } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import { useEpisodePrefill } from "../composables/useEpisodePrefill";
import { useManualScrape } from "../composables/useManualScrape";
import ManualScrapeDialog from "../components/dialogs/ManualScrapeDialog.vue";
import {
  deleteScrapeNfos,
  getScrapeRescrapeJob,
  markScrapeNfosOk,
  startScrapeRescrape,
  type ScrapeRescrapeJob,
} from "../api";
import type { LibrarySortField, SeriesCatalogSortField } from "../composables/useLibraryState";
import { useRowSelection } from "../composables/useRowSelection";
import AiSearch from "../components/AiSearch.vue";
import { t, tServer } from "../i18n";
import type {
  LibraryRow,
  SeriesAiringRow,
  SeriesCatalogRow,
  SeriesLibraryRow,
  SeriesPlannedRow,
  SeriesRatingSuggestion,
} from "../types";
import LibraryMoveDialog from "./LibraryMoveDialog.vue";

const { core, config, library, marks, dialogs } = useAppState();

const canOpenMovieDb = computed(() =>
  core.visibleTabs.value.some((tab) => tab.value === "movie-db"),
);

const LIBRARY_PAGE_SIZES = [50, 100, 200, 500];
const isAdmin = computed(() => core.session.value?.role === "admin");

async function refreshAfterEpisodePrefill(): Promise<void> {
  await Promise.all([
    library.loadSeriesCatalog(),
    library.libraryResult.value ? library.loadLibrary() : Promise.resolve(),
    library.seriesResult.value ? library.onLoadSeries(false) : Promise.resolve(),
  ]);
}

const episodePrefill = useEpisodePrefill({
  isAdmin: () => isAdmin.value,
  onFinished: refreshAfterEpisodePrefill,
});
onBeforeUnmount(() => episodePrefill.dispose());

const episodePrefillPhase = computed(() => {
  const current = episodePrefill.status.value;
  if (!current) return episodePrefill.error.value ? t("Failed") : "";
  if (current.running && (current.cancelled || episodePrefill.cancelRequested.value)) {
    return t("Cancelling after the current episode…");
  }
  switch (current.phase) {
    case "planning":
      return t("Building episode plan");
    case "waiting":
      return t("Waiting for a free scraper");
    case "running":
      return t("Running");
    case "complete":
      return t("Completed");
    case "error":
      return t("Failed");
    case "cancelled":
      return t("Cancelled");
    default:
      return tServer(current.phase);
  }
});

const episodePrefillButtonLabel = computed(() => {
  const current = episodePrefill.status.value;
  if (current?.running) {
    if (current.phase === "planning") return t("Building episode plan");
    if (current.phase === "waiting") return t("Waiting for a free scraper");
    return t("Assigning episodes {done}/{total}", {
      done: current.done,
      total: current.total,
    });
  }
  return t("Complete episode NFOs");
});

const episodePrefillError = computed(
  () => episodePrefill.error.value || episodePrefill.status.value?.error || "",
);

const librarySelection = useRowSelection<LibraryRow>(
  () => library.visibleLibraryRows.value,
  (row) => row.path,
);
const pendingSelection = useRowSelection<LibraryRow>(
  () => library.libraryResult.value?.pending ?? [],
  (row) => row.path,
);
const seriesCatalogSelection = useRowSelection<SeriesCatalogRow>(
  () => library.seriesCatalogResult.value?.series ?? [],
  (row) => row.key,
);
const seriesEpisodeSelection = useRowSelection<SeriesLibraryRow>(
  () => library.seriesResult.value?.library ?? [],
  (row) => row.path,
);

const selectedLibraryRow = librarySelection.selectedRow;
const selectedPendingRow = pendingSelection.selectedRow;
const selectedSeriesCatalogRow = seriesCatalogSelection.selectedRow;
const selectedSeriesEpisodeRow = seriesEpisodeSelection.selectedRow;

const seriesActionError = ref<string | null>(null);
const seriesActionMessage = ref<string | null>(null);
const seriesActionSubmitting = ref<"rescrape" | null>(null);
const seriesRescrapeJob = ref<ScrapeRescrapeJob | null>(null);
const seriesRescrapeRunning = computed(() => Boolean(seriesRescrapeJob.value?.running));
const seriesMarkingOk = ref(false);
const seriesDeleting = ref(false);
const seriesDeletePath = ref<string | null>(null);
const seriesDeleteConfirmOpen = ref(false);
let seriesActionPoll: ReturnType<typeof setTimeout> | undefined;
let seriesActionVersion = 0;
let seriesActive = true;

const seriesManual = useManualScrape(
  () => {
    clearTimeout(seriesActionPoll);
    seriesActionVersion++;
    void pollSeriesRescrape("manual");
  },
  async (path, warning) => {
    seriesActionMessage.value = t("NFO saved for {path}.", { path });
    seriesActionError.value = warning ? tServer(warning) : null;
    await reloadSeriesAfterAction();
  },
);

const seriesActionBusy = computed(
  () =>
    seriesActionSubmitting.value !== null ||
    seriesRescrapeRunning.value ||
    seriesMarkingOk.value ||
    seriesDeleting.value ||
    Boolean(seriesManual.path) ||
    Boolean(seriesManual.pending),
);

function reloadSeriesAfterAction(): Promise<void> {
  return library.seriesName.value?.trim() ? library.onLoadSeries(false) : Promise.resolve();
}

function reportSeriesRescrapeResult(job: ScrapeRescrapeJob): void {
  if (job.error) {
    seriesActionError.value = tServer(job.error);
  } else if (job.failed) {
    const first = job.results.find((result) => !result.ok && result.error);
    const message = t("Avior-Dedup failed to process {count} recording(s).", {
      count: job.failed,
    });
    seriesActionError.value =
      first?.error ? `${message} ${first.path}: ${tServer(first.error)}` : message;
  }
  if (job.ok) {
    seriesActionMessage.value = t("Rescraped {count} NFO file(s).", { count: job.ok });
  }
}

async function pollSeriesRescrape(mode?: "rescrape" | "manual"): Promise<void> {
  const version = seriesActionVersion;
  try {
    const job = await getScrapeRescrapeJob();
    if (!seriesActive || version !== seriesActionVersion) return;
    seriesRescrapeJob.value = job;
    if (mode === "manual") {
      if (!job.running || job.job_id !== seriesManual.pending?.id) {
        await seriesManual.finish(job);
        if (!seriesManual.path && seriesManual.error) seriesActionError.value = seriesManual.error;
        if (seriesActive && version === seriesActionVersion && job.running) {
          void pollSeriesRescrape("rescrape");
        }
        return;
      }
    } else if (!job.running) {
      seriesActionSubmitting.value = null;
      reportSeriesRescrapeResult(job);
      await reloadSeriesAfterAction();
      return;
    }
  } catch (err) {
    if (!seriesActive || version !== seriesActionVersion) return;
    if (mode === "manual") {
      seriesManual.error = t("Connection lost. Checking the job status without submitting again.");
    } else {
      seriesActionError.value = tServer(err instanceof Error ? err.message : String(err));
    }
  }
  if (seriesActive && version === seriesActionVersion) {
    seriesActionPoll = window.setTimeout(() => void pollSeriesRescrape(mode), 1000);
  }
}

async function startSeriesRescrape(): Promise<void> {
  const path = selectedSeriesEpisodeRow.value?.path;
  if (!path || seriesActionBusy.value) return;
  seriesActionError.value = null;
  seriesActionMessage.value = null;
  seriesActionSubmitting.value = "rescrape";
  clearTimeout(seriesActionPoll);
  seriesActionVersion++;
  try {
    seriesRescrapeJob.value = await startScrapeRescrape([path]);
    void pollSeriesRescrape("rescrape");
  } catch (err) {
    seriesActionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    seriesActionSubmitting.value = null;
  }
}

function openSeriesManual(): void {
  const path = selectedSeriesEpisodeRow.value?.path;
  if (!path || seriesActionBusy.value) return;
  seriesActionError.value = null;
  seriesActionMessage.value = null;
  void seriesManual.open([path]);
}

async function markSeriesNfoOk(): Promise<void> {
  const path = selectedSeriesEpisodeRow.value?.path;
  if (!path || seriesActionBusy.value) return;
  seriesActionError.value = null;
  seriesActionMessage.value = null;
  seriesMarkingOk.value = true;
  try {
    const result = await markScrapeNfosOk([path]);
    if (result.errors.length) {
      seriesActionError.value = result.errors
        .map((item) => `${item.path}: ${item.error}`)
        .join("; ");
    } else {
      seriesActionMessage.value = t("{count} NFO file(s) marked ok.", {
        count: result.updated.length,
      });
    }
    await reloadSeriesAfterAction();
  } catch (err) {
    seriesActionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    seriesMarkingOk.value = false;
  }
}

function askSeriesDelete(): void {
  const path = selectedSeriesEpisodeRow.value?.path;
  if (!path || seriesActionBusy.value) return;
  seriesActionError.value = null;
  seriesActionMessage.value = null;
  seriesDeletePath.value = path;
  seriesDeleteConfirmOpen.value = true;
}

async function confirmSeriesDelete(): Promise<void> {
  const path = seriesDeletePath.value;
  if (!path) return;
  seriesDeleting.value = true;
  seriesActionError.value = null;
  seriesActionMessage.value = null;
  try {
    const result = await deleteScrapeNfos([path]);
    seriesDeleteConfirmOpen.value = false;
    seriesDeletePath.value = null;
    if (result.errors.length) {
      seriesActionError.value = result.errors
        .map((item) => `${item.path}: ${item.error}`)
        .join("; ");
    } else {
      seriesActionMessage.value = t("{count} .nfo file(s) deleted.", {
        count: result.deleted.length,
      });
    }
    await reloadSeriesAfterAction();
  } catch (err) {
    seriesActionError.value = tServer(err instanceof Error ? err.message : String(err));
  } finally {
    seriesDeleting.value = false;
  }
}

onBeforeUnmount(() => {
  seriesActive = false;
  clearTimeout(seriesActionPoll);
  seriesManual.close(true);
});

function reviewSeriesTitles(suggestions: SeriesRatingSuggestion[]): void {
  const row = selectedSeriesCatalogRow.value;
  if (!row || !isAdmin.value) return;
  library.openSeriesRatingDialog(row);
  library.seriesRatingSuggestions.value = suggestions;
  if (!suggestions.length) {
    library.seriesRatingError.value = t("No title suggestions found — enter the IMDb title manually.");
  }
}

function searchRecommendation(title: string): void {
  library.libraryQuery.value = title;
  void library.loadLibrary(true);
}

const showingPendingOnly = computed(
  () =>
    !(library.libraryResult.value?.recordings ?? []).length &&
    (library.libraryResult.value?.pending ?? []).length > 0,
);

watch(
  () => library.libraryOffset.value,
  () => librarySelection.clear(),
);
watch(
  () => library.seriesCatalogOffset.value,
  () => seriesCatalogSelection.clear(),
);
watch(
  () => library.librarySection.value,
  () => {
    librarySelection.clear();
    pendingSelection.clear();
    seriesCatalogSelection.clear();
    seriesEpisodeSelection.clear();
  },
);
watch(
  () => library.seriesResult.value,
  () => seriesEpisodeSelection.clear(),
);

function playTooltip(row: { path: string; play?: { name: string; url: string }[] } | null): string {
  if (!row) return t("Select a row first");
  if (core.canPlayLibrary(row)) return row.path;
  return core.httpPlayMode.value ? t("The recording path is missing") : t("No playback target is configured");
}

function markText(value: string | null): string {
  return marks.markStatusFilters.value.find((option) => option.value === value)?.title ?? "";
}

const activeLibraryFilters = computed(() => {
  const after = () => void library.loadLibrary(true);
  return setFilters([
    activeValue(t("Genre"), library.libraryContentGenre, { text: multiFilterText, after }),
    activeValue(t("Status"), library.libraryMarkStatus, { text: markText, after }),
    activeRange(t("Recorded"), library.libraryFrom, library.libraryTo, { after }),
    activeValue(t("Media path"), library.libraryGenre, { more: true, after }),
    activeValue(t("Type"), library.libraryProgramType, { text: multiFilterText, more: true, after }),
    activeValue(t("Resolution"), library.libraryResolution, { more: true, after }),
    activeValue(t("Audio"), library.libraryAudio, { more: true, after }),
    activeRange(t("Duration"), library.libraryMinMinutes, library.libraryMaxMinutes, { unit: "min", more: true, after }),
    activeRange(t("Year"), library.libraryYearFrom, library.libraryYearTo, { more: true, after }),
    activeRange(t("Own rating"), library.libraryMinOwnRating, library.libraryMaxOwnRating, { more: true, after }),
    activeRange(t("IMDb"), library.libraryMinRating, library.libraryMaxRating, { more: true, after }),
    activeRange(t("Votes"), library.libraryMinVotes, library.libraryMaxVotes, { more: true, after }),
    activeRange(t("TMDB"), library.libraryMinTmdbRating, library.libraryMaxTmdbRating, { more: true, after }),
    activeValue(t("Log status"), library.libraryStatus, { text: (value) => tServer(value), more: true, after }),
  ]);
});

const activeSeriesFilters = computed(() => {
  const after = library.onSeriesCatalogFilterChange;
  return setFilters([
    activeValue(t("Genre"), library.seriesCatalogContentGenre, { text: multiFilterText, after }),
    activeValue(t("Status"), library.seriesCatalogMarkStatus, { text: markText, after }),
    activeRange(t("Recorded"), library.seriesCatalogFrom, library.seriesCatalogTo, { after }),
    activeValue(t("Media path"), library.seriesCatalogGenre, { more: true, after }),
    activeRange(t("Year"), library.seriesCatalogYearFrom, library.seriesCatalogYearTo, { more: true, after }),
    activeRange(t("Episodes"), library.seriesCatalogMinEpisodes, library.seriesCatalogMaxEpisodes, { more: true, after }),
    activeRange(t("Seasons"), library.seriesCatalogMinSeasons, library.seriesCatalogMaxSeasons, { more: true, after }),
    activeRange(t("IMDb rating"), library.seriesCatalogImdbRatingFrom, library.seriesCatalogImdbRatingTo, { more: true, after }),
    activeRange(t("Votes"), library.seriesCatalogImdbVotesFrom, library.seriesCatalogImdbVotesTo, { more: true, after }),
    activeRange(t("User rating"), library.seriesCatalogUserRatingFrom, library.seriesCatalogUserRatingTo, { more: true, after }),
  ]);
});

const librarySections = computed(() => [
  { value: "all" as const, label: t("All") },
  { value: "series" as const, label: t("Series") },
  { value: "series-episodes" as const, label: t("Series Episodes") },
]);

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

function logStatusTone(status: string | null | undefined): StatusTone {
  if (status === "current") return "success";
  if (status === "outdated") return "warning";
  if (status === "missing") return "error";
  return "neutral";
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

function nfoStatusLabel(status: SeriesLibraryRow["nfo_status"]): string {
  return status === "missing" ? t("missing") : (status ?? "");
}

function nfoStatusTone(status: SeriesLibraryRow["nfo_status"]): StatusTone {
  switch (status) {
    case "missing":
      return "error";
    case "check":
      return "warning";
    default:
      return "success";
  }
}

// Pending recordings table (client-side independent sort)
const pendingColumns = computed<DataTableColumn<LibraryRow>[]>(() => [
  {
    key: "title",
    label: t("Title"),
    grow: true,
    sortBy: (row) => row.name || null,
  },
  {
    key: "recorded",
    label: t("Recorded"),
    nowrap: true,
    sortBy: (row) => row.recorded_at || null,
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

// Main Media Library table (server-backed sort via library.sortLibraryBy, all 11 columns show sort indicators)
const libraryColumns = computed<DataTableColumn<LibraryRow>[]>(() => [
  {
    key: "title",
    label: t("Title"),
    grow: true,
    growMax: "360px",
    cycleKeys: ["title", "episode"],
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
  { key: "imdb_votes", label: t("Votes"), numeric: true, align: "right", nowrap: true },
  { key: "log", label: t("Log") },
  { key: "errors", label: t("Errors"), numeric: true, align: "right" },
]);

function assignFilter<T>(target: { value: T }, value: unknown): void {
  target.value = (value ?? null) as T;
}

function onLibrarySort(key: string): void {
  const mapped: LibrarySortField = key === "episode" ? "title" : (key as LibrarySortField);
  library.sortLibraryBy(mapped);
}

function onLibraryPageChange(page: number): void {
  const targetOffset = Math.max(0, (page - 1) * library.libraryLimit.value);
  library.libraryOffset.value = targetOffset;
  void library.loadLibrary();
}

function onLibraryPageSizeChange(size: number): void {
  library.libraryLimit.value = size;
  void library.loadLibrary(true);
}

// Series Catalog table (server-backed sort via library.sortSeriesCatalog, all 7 columns sortable)
const seriesCatalogColumns = computed<DataTableColumn<SeriesCatalogRow>[]>(() => [
  {
    key: "name",
    label: t("Series"),
    grow: true,
  },
  {
    key: "content_genre",
    label: t("Genre"),
  },
  {
    key: "seasons",
    label: t("Seasons"),
    numeric: true,
    align: "right",
  },
  {
    key: "episodes",
    label: t("Episodes"),
    numeric: true,
    align: "right",
  },
  {
    key: "user_rating",
    label: t("User rating"),
    numeric: true,
    align: "right",
  },
  {
    key: "status",
    label: t("Status"),
  },
  {
    key: "rating",
    label: t("IMDb rating"),
    numeric: true,
    align: "right",
  },
  {
    key: "imdb_votes",
    label: t("Votes"),
    numeric: true,
    align: "right",
  },
  {
    key: "directory",
    label: t("Directory"),
    grow: true,
  },
]);

function onSeriesCatalogSort(key: string): void {
  library.sortSeriesCatalog(key as SeriesCatalogSortField);
}

function onSeriesCatalogPageChange(page: number): void {
  const targetOffset = Math.max(0, (page - 1) * library.seriesCatalogLimit.value);
  library.seriesCatalogOffset.value = targetOffset;
  void library.loadSeriesCatalog();
}

function onSeriesCatalogPageSizeChange(size: number): void {
  library.seriesCatalogLimit.value = size;
  void library.loadSeriesCatalog(true);
}

// Series episodes: the list is paged server-side, one page of the series.
function onSeriesEpisodePageChange(page: number): void {
  library.seriesOffset.value = Math.max(0, (page - 1) * library.clampedSeriesLimit.value);
  void library.onLoadSeries(false);
}

function onSeriesEpisodePageSizeChange(size: number): void {
  library.seriesLimit.value = size;
  library.seriesOffset.value = 0;
  void library.onLoadSeries();
}

// Series episodes sub-tab tables (each has independent client-side sort state)
const seriesLibraryColumns = computed<DataTableColumn<SeriesLibraryRow>[]>(() => [
  {
    key: "number",
    label: t("Nr."),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.number ?? null,
  },
  {
    key: "season",
    label: t("Season"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) =>
      row.season == null
        ? null
        : [row.season, row.episode_in_season ?? null],
  },
  {
    key: "episode_in_season",
    label: t("Episode in season"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.episode_in_season ?? null,
  },
  {
    key: "episode",
    label: t("Episode"),
    grow: true,
    sortBy: (row) => row.episode || null,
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
    sortBy: (row) => resolutionScore(row.resolution) || null,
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
  {
    key: "nfo_status",
    label: t("NFO status"),
    nowrap: true,
    sortBy: (row) => (row.nfo_status ? nfoStatusLabel(row.nfo_status) : null),
  },
]);

const seriesPlannedColumns = computed<DataTableColumn<SeriesPlannedRow>[]>(() => [
  {
    key: "start",
    label: t("Start"),
    nowrap: true,
    sortBy: (row) => row.start || null,
  },
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.channel || null,
  },
  {
    key: "title",
    label: t("Title"),
    grow: true,
    sortBy: (row) => row.title || null,
  },
]);

const seriesAiringColumns = computed<DataTableColumn<SeriesAiringRow>[]>(() => [
  {
    key: "start",
    label: t("Start"),
    nowrap: true,
    sortBy: (row) => row.start || null,
  },
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.channel || null,
  },
  {
    key: "title",
    label: t("Title"),
    grow: true,
    sortBy: (row) => row.title || null,
  },
  {
    key: "rule",
    label: t("Rule decision"),
    sortBy: (row) => row.rule || null,
  },
  {
    key: "plan",
    label: t("Timer plan"),
    sortBy: (row) => row.plan || null,
  },
]);
</script>

<template>
  <div class="library-view view-stack">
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

    <div v-if="library.librarySection.value === 'all'" class="view-stack">
      <SectionHeader
        :title="t('Media Library')"
        :help-text="
          t(
            'Every recording the last scan found under the configured roots. A background metadata index fills in sidecar and log fields for filters, ordering and recorded dates.',
          )
        "
      >
        <template #tabs>
          <SubTabs v-model="library.librarySection.value" :items="librarySections" :label="t('Library view')" />
        </template>
        <template #actions>
          <span
            v-if="library.libraryResult.value?.scanned_at || core.status.value?.library_scanned_at"
            class="scan-note"
          >
            {{ t("Last scan: {when}", {
              when: core.formatDate(library.libraryResult.value?.scanned_at ?? core.status.value?.library_scanned_at ?? null),
            }) }}
          </span>
          <v-btn
            variant="outlined"
            color="primary"
            prepend-icon="mdi-folder-refresh-outline"
            :loading="library.libraryRescanning.value"
            @click="library.rescanLibraryManually"
          >
            {{ t("Rescan library") }}
          </v-btn>
          <ContextAssistant
            v-if="isAdmin || core.session.value?.role === 'user_ti'"
            kind="recommendations"
            @search="searchRecommendation"
          />
        </template>
      </SectionHeader>

      <v-alert
        v-if="library.libraryRescanNote.value"
        type="info"
        variant="tonal"
        density="compact"
      >
        <div class="alert-row">
          <span>{{ library.libraryRescanNote.value }}</span>
          <v-btn
            v-if="!(library.libraryResult.value?.total ?? 0)"
            size="small"
            variant="outlined"
            color="primary"
            rounded="pill"
            :loading="library.libraryRescanning.value"
            @click="library.rescanWholeLibrary"
          >
            {{ t("Scan the whole library") }}
          </v-btn>
        </div>
      </v-alert>

      <v-card class="content-card" elevation="0">
        <AiSearch view="library" :apply="(preset) => library.openLibraryWith(preset, false)" />
        <FilterBar :active="activeLibraryFilters">
          <v-combobox
            :model-value="library.libraryQuery.value || null"
            @update:model-value="(value: string | null) => (library.libraryQuery.value = value ?? '')"
            :items="library.librarySuggestionItems.value"
            :label="t('Title or series')"
            density="compact"
            hide-details
            clearable
            prepend-inner-icon="mdi-magnify"
            hide-no-data
            no-filter
            class="filter-wide"
            @update:search="(value) => library.refreshLibrarySuggestions(value ?? '')"
            @keyup.enter="library.loadLibrary(true)"
          />
          <MultiFilterSelect
            v-model="library.libraryContentGenre.value"
            :items="library.libraryContentGenreOptions.value"
            :label="t('Genre')"
            class="filter-genre"
            density="compact"
            hide-details
            clearable
            @update:model-value="library.loadLibrary(true)"
          />
          <v-select
            v-model="library.libraryMarkStatus.value"
            class="filter-status"
            :items="marks.markStatusFilters.value"
            item-title="title"
            item-value="value"
            :label="t('Status')"
            density="compact"
            hide-details
            clearable
            @update:model-value="library.loadLibrary(true)"
          />
          <RangeFilterChip
            :label="t('Recorded')"
            kind="date"
            :from="library.libraryFrom.value"
            :to="library.libraryTo.value"
            @update:from="
              (value) => {
                assignFilter(library.libraryFrom, value);
                library.loadLibrary(true);
              }
            "
            @update:to="
              (value) => {
                assignFilter(library.libraryTo, value);
                library.loadLibrary(true);
              }
            "
          />
          <template #more>
            <v-combobox
              v-model="library.libraryGenre.value"
              :items="library.libraryGenres.value"
              :label="t('Media path')"
              class="filter-genre"
              density="compact"
              hide-details
              clearable
              @update:model-value="library.loadLibrary(true)"
            />
            <MultiFilterSelect
              v-model="library.libraryProgramType.value"
              :items="library.libraryProgramTypes.value"
              :label="t('Type')"
              class="filter-genre"
              density="compact"
              hide-details
              clearable
              @update:model-value="library.loadLibrary(true)"
            />
            <v-select
              v-model="library.libraryResolution.value"
              :items="library.libraryResolutions.value"
              :label="t('Resolution')"
              class="filter-genre"
              density="compact"
              hide-details
              clearable
              @update:model-value="library.loadLibrary(true)"
            />
            <v-select
              v-model="library.libraryAudio.value"
              :items="library.libraryAudios.value"
              :label="t('Audio')"
              class="filter-genre"
              density="compact"
              hide-details
              clearable
              @update:model-value="library.loadLibrary(true)"
            />
            <RangeFilterChip
              :label="t('Duration')"
              kind="number"
              unit="min"
              :min="0"
              :step="1"
              :from="library.libraryMinMinutes.value"
              :to="library.libraryMaxMinutes.value"
              @update:from="
                (value) => {
                  assignFilter(library.libraryMinMinutes, value);
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.libraryMaxMinutes, value);
                  library.loadLibrary(true);
                }
              "
            />
            <RangeFilterChip
              :label="t('Year')"
              :items="library.libraryYears.value"
              :from="library.libraryYearFrom.value"
              :to="library.libraryYearTo.value"
              @update:from="
                (value) => {
                  assignFilter(library.libraryYearFrom, value);
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.libraryYearTo, value);
                  library.loadLibrary(true);
                }
              "
            />
            <RangeFilterChip
              :label="t('Own rating')"
              :items="library.ownRatingOptions"
              :from="library.libraryMinOwnRating.value"
              :to="library.libraryMaxOwnRating.value"
              @update:from="
                (value) => {
                  assignFilter(library.libraryMinOwnRating, value);
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.libraryMaxOwnRating, value);
                  library.loadLibrary(true);
                }
              "
            />
            <RangeFilterChip
              :label="t('IMDb')"
              :items="library.ratingOptions"
              :from="library.libraryMinRating.value"
              :to="library.libraryMaxRating.value"
              @update:from="
                (value) => {
                  assignFilter(library.libraryMinRating, value);
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.libraryMaxRating, value);
                  library.loadLibrary(true);
                }
              "
            />
            <RangeFilterChip
              :label="t('Votes')"
              kind="number"
              :min="0"
              :step="1"
              :from="library.libraryMinVotes.value"
              :to="library.libraryMaxVotes.value"
              @update:from="
                (value) => {
                  library.libraryMinVotes.value = String(value ?? '');
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  library.libraryMaxVotes.value = String(value ?? '');
                  library.loadLibrary(true);
                }
              "
            />
            <RangeFilterChip
              :label="t('TMDB')"
              :items="library.ratingOptions"
              :from="library.libraryMinTmdbRating.value"
              :to="library.libraryMaxTmdbRating.value"
              @update:from="
                (value) => {
                  assignFilter(library.libraryMinTmdbRating, value);
                  library.loadLibrary(true);
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.libraryMaxTmdbRating, value);
                  library.loadLibrary(true);
                }
              "
            />
            <v-select
              v-model="library.libraryStatus.value"
              :items="library.libraryLogStatuses.value"
              :label="t('Log status')"
              class="filter-select"
              density="compact"
              hide-details
              clearable
              @update:model-value="library.loadLibrary(true)"
            />
            <v-select
              :model-value="library.libraryLimit.value"
              class="filter-narrow"
              :items="LIBRARY_PAGE_SIZES"
              :label="t('Rows')"
              density="compact"
              hide-details
              @update:model-value="(value) => onLibraryPageSizeChange(Number(value))"
            />
            <PlaybackTarget
              v-if="!core.httpPlayMode.value && core.playTargetNames.value.length"
              v-model="core.playbackTarget.value"
              :targets="core.playTargetNames.value"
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
                @click="library.clearLibraryFilters"
              />
            </div>
          </template>
        </FilterBar>

        <p v-if="library.librarySortLabel.value" class="filter-note">{{ library.librarySortLabel.value }}</p>

        <v-alert
          v-if="
            library.libraryMetadataPresentation.value.indexing ||
            library.libraryMetadataPresentation.value.pending ||
            library.libraryMetadataPresentation.value.countsPartial
          "
          type="info"
          variant="tonal"
          density="compact"
          class="filter-alert"
          role="status"
          aria-live="polite"
        >
          <v-progress-linear
            v-if="library.libraryMetadataPresentation.value.indexing"
            :model-value="library.libraryMetadataPresentation.value.percent"
            height="3"
            color="primary"
            class="mb-1"
            :aria-label="t('Metadata index progress')"
          />
          <div v-if="library.libraryMetadataPresentation.value.indexing">
            {{
              t("Metadata index: {processed} of {total} recordings processed.", {
                processed: library.libraryMetadataPresentation.value.processed,
                total: library.libraryMetadataPresentation.value.total,
              })
            }}
          </div>
          <div v-if="library.libraryMetadataPresentation.value.warming">
            {{
              t("Sidecar cache is being filled: {processed} of {total} recordings.", {
                processed: library.libraryMetadataPresentation.value.warmProcessed,
                total: library.libraryMetadataPresentation.value.warmTotal,
              })
            }}
          </div>
          <div v-if="library.libraryMetadataPresentation.value.pending">
            {{
              t("Sidecar metadata will be updated on the next full run or Media Library rescan.")
            }}
          </div>
          <div v-if="library.libraryMetadataPresentation.value.countsPartial">
            {{ t("Filtered counts are approximate until metadata indexing completes.") }}
          </div>
        </v-alert>

        <v-alert
          v-if="library.libraryError.value"
          type="warning"
          variant="tonal"
          density="compact"
          class="filter-alert"
        >
          <div class="alert-row">
            <span>{{ tServer(library.libraryError.value) }}</span>
            <v-btn size="small" variant="outlined" rounded="pill" @click="library.loadLibrary()">
              {{ t("Retry") }}
            </v-btn>
          </div>
        </v-alert>
      </v-card>

      <v-alert
        v-if="(library.libraryResult.value?.missing_roots ?? []).length"
        type="warning"
        variant="tonal"
        density="compact"
      >
        <div class="alert-row">
          <div class="alert-row__text">
            <div>
              {{
                t("The index was built from {covered} of {all} roots; these were not scanned:", {
                  covered: Math.max(
                    0,
                    (library.libraryResult.value?.roots_configured ?? 0) -
                      (library.libraryResult.value?.missing_roots?.length ?? 0),
                  ),
                  all: library.libraryResult.value?.roots_configured ?? 0,
                })
              }}
            </div>
            <div class="missing-roots-list">
              {{ (library.libraryResult.value?.missing_roots ?? []).join(" · ") }}
            </div>
          </div>
          <v-btn
            size="small"
            variant="outlined"
            color="primary"
            rounded="pill"
            :loading="library.libraryRescanning.value"
            @click="library.rescanWholeLibrary"
          >
            {{ t("Scan the whole library") }}
          </v-btn>
        </div>
      </v-alert>
      <v-alert
        v-else-if="library.libraryResult.value?.hint"
        type="info"
        variant="tonal"
        density="compact"
      >
        {{ tServer(library.libraryResult.value.hint) }}
      </v-alert>

      <v-card class="content-card table-card" elevation="0">
        <div class="table-card-header">
          <SectionHeader
            :level="3"
            :title="t('Recordings')"
            :subtitle="showingPendingOnly ? undefined : t('Click on row to select')"
          >
            <template #actions>
              <div v-if="!showingPendingOnly" class="table-header-actions">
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
                  @click="selectedLibraryRow && dialogs.openSidecars(selectedLibraryRow.path, 'description')"
                >
                  {{ t("Desc") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-star-outline"
                  :disabled="!selectedLibraryRow"
                  :title="selectedLibraryRow ? t('Rating, status and note') : t('Select a row first')"
                  @click="selectedLibraryRow && marks.openMarkEditor(selectedLibraryRow)"
                >
                  {{ t("Marks") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-folder-move-outline"
                  :disabled="!isAdmin || !selectedLibraryRow"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : selectedLibraryRow
                        ? t('Move movie and sidecars')
                        : t('Select a row first')
                  "
                  @click="
                    isAdmin &&
                    selectedLibraryRow &&
                    library.openLibraryMove([selectedLibraryRow.path], false, selectedLibraryRow.name)
                  "
                >
                  {{ t("Move") }}
                </RowActionBtn>
                <RowActionBtn
                  v-if="selectedLibraryRow?.series_name"
                  tone="neutral"
                  icon="mdi-playlist-play"
                  :title="selectedLibraryRow.series_name"
                  @click="
                    selectedLibraryRow?.series_name &&
                    library.openSeriesEpisodes(selectedLibraryRow.series_name)
                  "
                >
                  {{ t("Series info") }}
                </RowActionBtn>
              </div>
              <StatusPill tone="neutral">
                {{
                  library.libraryMetadataPresentation.value.countsPartial ||
                  library.libraryResult.value?.total_exact === false
                    ? "~"
                    : ""
                }}{{ (library.libraryResult.value?.total ?? 0).toLocaleString(dateLocaleTag()) }}
              </StatusPill>
            </template>
          </SectionHeader>
        </div>

        <EmptyState
          v-if="library.libraryLoading.value && !library.libraryResult.value"
          :message="t('Loading the index…')"
          icon="mdi-loading"
        />
        <EmptyState
          v-else-if="library.libraryError.value"
          :message="t('The list could not be loaded — see the message above.')"
          icon="mdi-alert-circle-outline"
        />
        <EmptyState
          v-else-if="
            !(library.libraryResult.value?.recordings ?? []).length &&
            !(library.libraryResult.value?.pending ?? []).length
          "
          :message="t('No recording matches these filters.')"
        />

        <div
          v-else-if="!(library.libraryResult.value?.recordings ?? []).length"
          class="pool-hits"
        >
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Recorded, not in the library yet')"
              :subtitle="
                t(
                  'These files are still in the recording pool. Avior-Go has not converted them, so the index does not know them — the names shown are the names it will write.',
                )
              "
            >
              <template #actions>
                <div class="table-header-actions">
                  <RowActionBtn
                    tone="primary"
                    icon="mdi-play"
                    :disabled="!selectedPendingRow || !core.canPlayLibrary(selectedPendingRow)"
                    :title="playTooltip(selectedPendingRow)"
                    @click="selectedPendingRow && core.playLibraryGuarded(selectedPendingRow)"
                  >
                    {{ t("Play") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-text-box-outline"
                    :disabled="!selectedPendingRow"
                    :title="
                      selectedPendingRow
                        ? t('Description of {name}', { name: selectedPendingRow.name })
                        : t('Select a row first')
                    "
                    @click="selectedPendingRow && dialogs.openSidecars(selectedPendingRow.path, 'description')"
                  >
                    {{ t("Desc") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-outline"
                    :disabled="!selectedPendingRow"
                    :title="selectedPendingRow ? t('Rating, status and note') : t('Select a row first')"
                    @click="selectedPendingRow && marks.openMarkEditor(selectedPendingRow)"
                  >
                    {{ t("Marks") }}
                  </RowActionBtn>
                </div>
                <StatusPill tone="neutral">
                  {{ (library.libraryResult.value?.pending ?? []).length }}
                </StatusPill>
              </template>
            </SectionHeader>
            <p class="table-select-hint">{{ t("Click on row to select") }}</p>
          </div>
          <DataTable
            :rows="library.libraryResult.value?.pending ?? []"
            :columns="pendingColumns"
            row-key="path"
            initial-sort-key="title"
            row-clickable
            :active-key="pendingSelection.selectedKey.value"
            :empty-text="t('No recording matches these filters.')"
            @row-click="pendingSelection.toggle"
          >
            <template #cell-title="{ row }">
              <div class="dt-title">{{ row.name }}</div>
              <span class="dt-subtitle">{{ row.path }}</span>
            </template>
            <template #cell-recorded="{ row }">
              <template v-if="row.recorded_at">{{ core.formatDate(row.recorded_at) }}</template>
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
        </div>

        <template v-else>
          <DataTable
            :rows="library.visibleLibraryRows.value"
            :columns="libraryColumns"
            row-key="path"
            server-sort
            :sort-key="library.librarySortField.value ?? ''"
            :sort-desc="library.librarySortDescending.value"
            :loading="library.libraryLoading.value"
            row-clickable
            :active-key="librarySelection.selectedKey.value"
            :empty-text="t('No recording matches these filters.')"
            @update:sort="onLibrarySort"
            @row-click="librarySelection.toggle"
          >
            <template #header-title>
              <span
                :title="
                  t('Click to sort by name, again for descending, again for the episode order')
                "
              >
                {{ t("Title") }}
                <span v-if="library.librarySortField.value === 'episode'" class="sort-badge">#</span>
              </span>
            </template>
            <template #cell-title="{ row }">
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
            <template #cell-length="{ row }">
              <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
              <span v-else class="dt-empty-val">-</span>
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
                :class="{ 'error-count': (row.errors ?? 0) > 0 }"
              >
                {{ row.errors }}
              </span>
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
            v-if="(library.libraryResult.value?.total ?? 0) > 0"
            :page="library.libraryPageNumber.value"
            :page-size="library.libraryLimit.value"
            :total="library.libraryResult.value?.total ?? 0"
            :page-size-options="LIBRARY_PAGE_SIZES"
            @update:page="onLibraryPageChange"
            @update:page-size="onLibraryPageSizeChange"
          />
        </template>
      </v-card>
    </div>

    <div v-else-if="library.librarySection.value === 'series'" class="view-stack">
      <SectionHeader
        :title="t('Media Library')"
        :help-text="
          t(
            'Each recognized series appears once. Episode counts deduplicate year variants; seasons come from the episode marker, or from a folder named Staffel/Season/S01 when the marker is a bare counter.',
          )
        "
      >
        <template #tabs>
          <SubTabs v-model="library.librarySection.value" :items="librarySections" :label="t('Library view')" />
        </template>
        <template #actions>
          <StatusPill v-if="library.seriesCatalogResult.value" tone="neutral">
            <template v-if="library.seriesCatalogFilterActive.value">
              {{
                t("{filtered} of {total} series", {
                  filtered: `${library.seriesCatalogMetadataPresentation.value.countsPartial ? "~" : ""}${library.seriesCatalogResult.value.total}`,
                  total:
                    library.seriesCatalogResult.value.total_all ??
                    library.seriesCatalogResult.value.total,
                })
              }}
            </template>
            <template v-else>
              {{
                t("{count} series", {
                  count: `${library.seriesCatalogMetadataPresentation.value.countsPartial ? "~" : ""}${library.seriesCatalogResult.value.total}`,
                })
              }}
            </template>
          </StatusPill>
        </template>
      </SectionHeader>

      <v-card
        v-if="isAdmin && episodePrefill.running.value"
        class="content-card episode-prefill-card"
        elevation="0"
        role="status"
        aria-live="polite"
      >
        <div class="episode-prefill-header">
          <div class="episode-prefill-heading">
            <p class="eyebrow">{{ t("Automatic episode assignment") }}</p>
            <p class="episode-prefill-phase">{{ episodePrefillPhase }}</p>
          </div>
          <v-btn
            v-if="episodePrefill.status.value?.running"
            size="small"
            variant="tonal"
            color="error"
            :loading="episodePrefill.cancelling.value"
            :disabled="!episodePrefill.canCancel.value"
            @click="episodePrefill.cancel()"
          >
            {{
              episodePrefill.isCancelling.value
                ? t("Cancelling after the current episode…")
                : t("Cancel assignment")
            }}
          </v-btn>
        </div>
        <v-progress-linear
          v-if="episodePrefill.progress.value !== null || episodePrefill.status.value?.phase === 'planning'"
          :indeterminate="episodePrefill.status.value?.phase === 'planning'"
          :model-value="episodePrefill.progress.value ?? 0"
          color="primary"
          height="6"
          rounded
          class="episode-prefill-progress"
          :aria-label="t('Episode assignment progress')"
        />
        <div class="episode-prefill-stats">
          <span class="episode-prefill-stat">
            <span class="episode-prefill-label">{{ t("Total") }}</span>
            <strong>{{ episodePrefill.status.value?.total ?? 0 }}</strong>
          </span>
          <span class="episode-prefill-stat">
            <span class="episode-prefill-label">{{ t("Done") }}</span>
            <strong>{{ episodePrefill.status.value?.done ?? 0 }}</strong>
          </span>
          <span class="episode-prefill-stat">
            <span class="episode-prefill-label">{{ t("Assigned") }}</span>
            <strong>{{ episodePrefill.status.value?.applied ?? 0 }}</strong>
          </span>
          <span class="episode-prefill-stat">
            <span class="episode-prefill-label">{{ t("Skipped") }}</span>
            <strong>{{ episodePrefill.status.value?.skipped ?? 0 }}</strong>
          </span>
          <span class="episode-prefill-stat">
            <span class="episode-prefill-label">{{ t("Failed") }}</span>
            <strong>{{ episodePrefill.status.value?.failed ?? 0 }}</strong>
          </span>
        </div>
        <div
          v-if="
            episodePrefill.status.value?.current_series ||
            episodePrefill.status.value?.current_episode
          "
          class="episode-prefill-current"
        >
          <p v-if="episodePrefill.status.value?.current_series">
            <span class="episode-prefill-label">{{ t("Current series") }}</span>
            {{ episodePrefill.status.value.current_series }}
          </p>
          <p v-if="episodePrefill.status.value?.current_episode">
            <span class="episode-prefill-label">{{ t("Current episode") }}</span>
            {{ episodePrefill.status.value.current_episode }}
          </p>
        </div>
        <v-alert
          v-if="episodePrefillError"
          type="error"
          variant="tonal"
          density="compact"
          class="episode-prefill-alert"
        >
          {{ tServer(episodePrefillError) }}
        </v-alert>
        <div
          v-if="(episodePrefill.status.value?.pending_afterworks?.length ?? 0) > 0"
          class="episode-prefill-section"
        >
          <p class="episode-prefill-subtitle">{{ t("Pending afterworks") }}</p>
          <ul class="episode-prefill-list">
            <li
              v-for="item in episodePrefill.status.value?.pending_afterworks ?? []"
              :key="`${item.path}-${item.kind}`"
            >
              <span class="episode-prefill-path">{{ item.path }}</span>
              <span v-if="item.kind" class="muted small-note"> · {{ tServer(item.kind) }}</span>
              <span class="muted small-note">
                · {{ t("{count} attempts", { count: item.attempts }) }}
              </span>
              <span v-if="item.error" class="episode-prefill-error">
                · {{ tServer(item.error) }}
              </span>
            </li>
          </ul>
        </div>
        <div
          v-if="(episodePrefill.status.value?.provider_notices?.length ?? 0) > 0"
          class="episode-prefill-section"
        >
          <p class="episode-prefill-subtitle">{{ t("Provider notices") }}</p>
          <ul class="episode-prefill-list">
            <li
              v-for="(notice, index) in episodePrefill.status.value?.provider_notices ?? []"
              :key="`${index}-${notice}`"
            >
              {{ tServer(notice) }}
            </li>
          </ul>
        </div>
      </v-card>

      <v-card class="content-card" elevation="0">
        <AiSearch view="series" :apply="library.openSeriesWith" />
        <FilterBar :active="activeSeriesFilters">
          <v-text-field
            v-model="library.seriesCatalogQuery.value"
            class="filter-wide"
            :label="t('Series name')"
            density="compact"
            hide-details
            clearable
            prepend-inner-icon="mdi-magnify"
            @update:model-value="library.onSeriesCatalogQuery"
          />
          <MultiFilterSelect
            v-model="library.seriesCatalogContentGenre.value"
            :items="library.seriesCatalogResult.value?.content_genre_options ?? []"
            :label="t('Genre')"
            density="compact"
            hide-details
            clearable
            class="filter-genre"
            @update:model-value="library.onSeriesCatalogFilterChange"
          />
          <v-select
            v-model="library.seriesCatalogMarkStatus.value"
            class="filter-status"
            :items="marks.markStatusFilters.value"
            item-title="title"
            item-value="value"
            :label="t('Status')"
            density="compact"
            hide-details
            clearable
            @update:model-value="library.onSeriesCatalogFilterChange"
          />
          <RangeFilterChip
            :label="t('Recorded')"
            kind="date"
            :from="library.seriesCatalogFrom.value"
            :to="library.seriesCatalogTo.value"
            @update:from="
              (value) => {
                assignFilter(library.seriesCatalogFrom, value);
                library.onSeriesCatalogFilterChange();
              }
            "
            @update:to="
              (value) => {
                assignFilter(library.seriesCatalogTo, value);
                library.onSeriesCatalogFilterChange();
              }
            "
          />
          <template #more>
            <v-combobox
              v-model="library.seriesCatalogGenre.value"
              :items="library.seriesCatalogResult.value?.genres ?? []"
              :label="t('Media path')"
              density="compact"
              hide-details
              clearable
              class="filter-genre"
              @update:model-value="library.onSeriesCatalogFilterChange"
            />
            <RangeFilterChip
              :label="t('Year')"
              kind="number"
              :min="1888"
              :step="1"
              :from="library.seriesCatalogYearFrom.value"
              :to="library.seriesCatalogYearTo.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogYearFrom, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogYearTo, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <RangeFilterChip
              :label="t('Episodes')"
              kind="number"
              :min="1"
              :step="1"
              :from="library.seriesCatalogMinEpisodes.value"
              :to="library.seriesCatalogMaxEpisodes.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogMinEpisodes, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogMaxEpisodes, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <RangeFilterChip
              :label="t('Seasons')"
              kind="number"
              :min="1"
              :step="1"
              :from="library.seriesCatalogMinSeasons.value"
              :to="library.seriesCatalogMaxSeasons.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogMinSeasons, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogMaxSeasons, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <RangeFilterChip
              :label="t('IMDb rating')"
              :items="library.ratingOptions"
              :from="library.seriesCatalogImdbRatingFrom.value"
              :to="library.seriesCatalogImdbRatingTo.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogImdbRatingFrom, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogImdbRatingTo, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <RangeFilterChip
              :label="t('Votes')"
              kind="number"
              :min="0"
              :step="1"
              :from="library.seriesCatalogImdbVotesFrom.value"
              :to="library.seriesCatalogImdbVotesTo.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogImdbVotesFrom, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogImdbVotesTo, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <RangeFilterChip
              :label="t('User rating')"
              :items="library.ownRatingOptions"
              :from="library.seriesCatalogUserRatingFrom.value"
              :to="library.seriesCatalogUserRatingTo.value"
              @update:from="
                (value) => {
                  assignFilter(library.seriesCatalogUserRatingFrom, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
              @update:to="
                (value) => {
                  assignFilter(library.seriesCatalogUserRatingTo, value);
                  library.onSeriesCatalogFilterChange();
                }
              "
            />
            <v-select
              :model-value="library.seriesCatalogLimit.value"
              class="filter-narrow"
              :items="LIBRARY_PAGE_SIZES"
              :label="t('Rows')"
              density="compact"
              hide-details
              @update:model-value="(value) => onSeriesCatalogPageSizeChange(Number(value))"
            />
          </template>
          <template #actions>
            <div class="filter-actions">
              <v-btn
                icon="mdi-filter-remove-outline"
                variant="text"
                size="small"
                :title="t('Clear filters')"
                :aria-label="t('Clear filters')"
                @click="library.clearSeriesCatalogFilters"
              />
            </div>
          </template>
        </FilterBar>

        <p class="filter-note">
          {{
            t(
              "Filters select series through matching recordings; season and episode counts cover all recognized recordings.",
            )
          }}
        </p>

        <v-alert
          v-if="
            library.seriesCatalogMetadataPresentation.value.indexing ||
            library.seriesCatalogMetadataPresentation.value.pending ||
            library.seriesCatalogMetadataPresentation.value.countsPartial
          "
          type="info"
          variant="tonal"
          density="compact"
          class="filter-alert"
          role="status"
          aria-live="polite"
        >
          <v-progress-linear
            v-if="library.seriesCatalogMetadataPresentation.value.indexing"
            :model-value="library.seriesCatalogMetadataPresentation.value.percent"
            height="3"
            color="primary"
            class="mb-1"
            :aria-label="t('Metadata index progress')"
          />
          <div v-if="library.seriesCatalogMetadataPresentation.value.indexing">
            {{
              t("Metadata index: {processed} of {total} recordings processed.", {
                processed: library.seriesCatalogMetadataPresentation.value.processed,
                total: library.seriesCatalogMetadataPresentation.value.total,
              })
            }}
          </div>
          <div v-if="library.seriesCatalogMetadataPresentation.value.pending">
            {{
              t("Sidecar metadata will be updated on the next full run or Media Library rescan.")
            }}
          </div>
          <div v-if="library.seriesCatalogMetadataPresentation.value.countsPartial">
            {{ t("Filtered counts are approximate until metadata indexing completes.") }}
          </div>
        </v-alert>

        <v-alert
          v-if="library.seriesCatalogError.value"
          type="warning"
          variant="tonal"
          density="compact"
          class="filter-alert"
        >
          <div class="alert-row">
            <span>{{ tServer(library.seriesCatalogError.value) }}</span>
            <v-btn
              size="small"
              variant="outlined"
              rounded="pill"
              @click="library.loadSeriesCatalog()"
            >
              {{ t("Retry") }}
            </v-btn>
          </div>
        </v-alert>
      </v-card>

      <v-card class="content-card table-card" elevation="0">
        <div class="table-card-header">
          <SectionHeader :level="3" :title="t('Series')" :subtitle="t('Click on row to select')">
            <template #actions>
              <div class="table-header-actions">
                <ContextAssistant
                  v-if="isAdmin"
                  kind="series"
                  :record-key="selectedSeriesCatalogRow?.imdb_rating == null ? selectedSeriesCatalogRow?.key : undefined"
                  @suggestions="reviewSeriesTitles"
                />
                <RowActionBtn
                  tone="primary"
                  icon="mdi-playlist-play"
                  :disabled="!selectedSeriesCatalogRow"
                  :title="selectedSeriesCatalogRow ? selectedSeriesCatalogRow.name : t('Select a row first')"
                  @click="
                    selectedSeriesCatalogRow &&
                    library.openSeriesEpisodes(selectedSeriesCatalogRow.name)
                  "
                >
                  {{ t("Show episodes") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-star-outline"
                  :disabled="!selectedSeriesCatalogRow"
                  :title="
                    selectedSeriesCatalogRow
                      ? t('Rating and status for the whole series')
                      : t('Select a row first')
                  "
                  @click="
                    selectedSeriesCatalogRow &&
                    marks.openScopeEditor({
                      series: selectedSeriesCatalogRow.name,
                      season: null,
                      label: selectedSeriesCatalogRow.name,
                    })
                  "
                >
                  {{ t("Mark series") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-star"
                  :disabled="!isAdmin || !selectedSeriesCatalogRow || selectedSeriesCatalogRow.imdb_rating != null"
                  :loading="selectedSeriesCatalogRow != null && library.seriesRatingPendingKey.value === selectedSeriesCatalogRow.key"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : !selectedSeriesCatalogRow
                        ? t('Select a row first')
                        : selectedSeriesCatalogRow.imdb_rating != null
                          ? t('IMDb rating already fetched')
                          : t('Fetch IMDb rating for this series')
                  "
                  @click="
                    isAdmin &&
                    selectedSeriesCatalogRow &&
                    library.fetchSelectedSeriesRating(selectedSeriesCatalogRow)
                  "
                >
                  {{ t("IMDb rating") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-star-plus-outline"
                  :disabled="!isAdmin || library.seriesRatingPrefillBusy.value"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : t('Prefill IMDb ratings for series with at least 4 episodes in SerienHD/KrimiHD')
                  "
                  @click="isAdmin && library.startSeriesRatingPrefill()"
                >
                  {{
                    library.seriesRatingPrefill.value?.running && library.seriesRatingPrefill.value.phase !== "votes"
                      ? t(library.seriesRatingPrefill.value.phase === "alternatives"
                          ? "Checking alternate titles {done}/{total}"
                          : "Prefilling ratings {done}/{total}", {
                          done: library.seriesRatingPrefill.value.done,
                          total: library.seriesRatingPrefill.value.total,
                        })
                      : t("Prefill series ratings")
                  }}
                </RowActionBtn>
                <RowActionBtn
                  v-if="isAdmin"
                  tone="neutral"
                  icon="mdi-television-play"
                  :disabled="episodePrefill.starting.value"
                  :loading="episodePrefill.starting.value"
                  :title="
                    episodePrefill.status.value?.running
                      ? t('Automatic episode assignment is running')
                      : t('Automatically fill missing season and episode identities in NFOs')
                  "
                  @click="isAdmin && episodePrefill.start()"
                >
                  {{ episodePrefillButtonLabel }}
                </RowActionBtn>
                <RowActionBtn
                  v-if="isAdmin && episodePrefill.status.value?.running"
                  tone="error"
                  icon="mdi-stop-circle-outline"
                  :disabled="!episodePrefill.canCancel.value"
                  :loading="episodePrefill.cancelling.value"
                  :title="
                    episodePrefill.isCancelling.value
                      ? t('Cancelling after the current episode…')
                      : t('Cancel run')
                  "
                  @click="episodePrefill.cancel()"
                >
                  {{ episodePrefill.isCancelling.value ? t("Stopping…") : t("Cancel run") }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-vote-outline"
                  :disabled="!isAdmin || library.seriesRatingPrefillBusy.value"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : t('Fetch missing vote counts for series with cached IMDb ratings')
                  "
                  @click="isAdmin && library.startSeriesRatingPrefill(true)"
                >
                  {{
                    library.seriesRatingPrefill.value?.running && library.seriesRatingPrefill.value.phase === "votes"
                      ? t("Filling IMDb votes {done}/{total}", {
                          done: library.seriesRatingPrefill.value.done,
                          total: library.seriesRatingPrefill.value.total,
                        })
                      : t("Fill missing IMDb votes")
                  }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-format-list-numbered"
                  :disabled="!isAdmin || (library.seriesGuidePrefill.value?.running ?? false)"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : t('Load season and episode info for all series in the background')
                  "
                  @click="isAdmin && library.startSeriesGuidePrefill()"
                >
                  {{
                    library.seriesGuidePrefill.value?.running
                      ? t("Loading episode info {done}/{total}", {
                          done: library.seriesGuidePrefill.value.done,
                          total: library.seriesGuidePrefill.value.total,
                        })
                      : t("Prefill episode info")
                  }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-tag-multiple-outline"
                  :disabled="!isAdmin || (library.genrePrefill.value?.running ?? false)"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : t('Fill real genres for unresolved films and series')
                  "
                  @click="isAdmin && library.startGenrePrefill()"
                >
                  {{
                    library.genrePrefill.value?.running
                      ? t("Prefilling genres {done}/{total}", {
                          done: library.genrePrefill.value.done,
                          total: library.genrePrefill.value.total,
                        }) +
                        (library.genrePrefill.value.current === "Waiting for quota"
                          ? ` · ${t("Waiting for quota")}`
                          : "")
                      : t("Prefill genres")
                  }}
                </RowActionBtn>
                <RowActionBtn
                  tone="neutral"
                  icon="mdi-folder-move-outline"
                  :disabled="!isAdmin || !selectedSeriesCatalogRow?.path"
                  :title="
                    !isAdmin
                      ? t('Admins only')
                      : selectedSeriesCatalogRow?.path
                        ? t('Move series directory')
                        : t('Select a row first')
                  "
                  @click="
                    isAdmin &&
                    selectedSeriesCatalogRow?.path &&
                    library.openLibraryMove(
                      [selectedSeriesCatalogRow.path],
                      true,
                      selectedSeriesCatalogRow.name,
                    )
                  "
                >
                  {{ t("Move") }}
                </RowActionBtn>
              </div>
              <StatusPill tone="neutral">
                {{
                  t("{shown} of {total} series", {
                    shown: library.seriesCatalogResult.value?.returned ?? 0,
                    total: (library.seriesCatalogResult.value?.total ?? 0).toLocaleString(dateLocaleTag()),
                  })
                }}
                ·
                {{
                  t("Page {page} of {pages}", {
                    page: library.seriesCatalogPageNumber.value,
                    pages: library.seriesCatalogPageCount.value,
                  })
                }}
              </StatusPill>
            </template>
          </SectionHeader>
        </div>

        <EmptyState
          v-if="library.seriesCatalogLoading.value && !library.seriesCatalogResult.value"
          :message="t('Loading the series catalog…')"
          icon="mdi-loading"
        />
        <EmptyState
          v-else-if="library.seriesCatalogError.value"
          :message="t('The list could not be loaded — see the message above.')"
          icon="mdi-alert-circle-outline"
        />
        <EmptyState
          v-else-if="!(library.seriesCatalogResult.value?.series ?? []).length"
          :message="t('No series matches these filters.')"
        />

        <template v-else>
          <DataTable
            :rows="library.seriesCatalogResult.value?.series ?? []"
            :columns="seriesCatalogColumns"
            row-key="key"
            server-sort
            :sort-key="library.seriesCatalogSortField.value"
            :sort-desc="library.seriesCatalogSortDescending.value"
            :loading="library.seriesCatalogLoading.value"
            row-clickable
            :active-key="seriesCatalogSelection.selectedKey.value"
            :empty-text="t('No series matches these filters.')"
            @update:sort="onSeriesCatalogSort"
            @row-click="seriesCatalogSelection.toggle"
          >
            <template #cell-name="{ row }">
              <div class="dt-title">{{ row.name }}</div>
            </template>
            <template #cell-content_genre="{ row }">
              <template v-if="row.content_genres?.length">
                {{ row.content_genres.join(", ") }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-seasons="{ row }">
              <template v-if="row.seasons !== null && row.seasons !== undefined">{{ row.seasons }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-episodes="{ row }">
              {{ row.episodes }}
            </template>
            <template #cell-rating="{ row }">
              <strong v-if="row.imdb_rating != null">{{ row.imdb_rating.toFixed(1) }}</strong>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-imdb_votes="{ row }">
              <template v-if="row.imdb_votes != null">{{ row.imdb_votes.toLocaleString(dateLocaleTag()) }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-user_rating="{ row }">
              <template v-if="row.user_rating !== null && row.user_rating !== undefined">
                {{ Number(row.user_rating.toFixed(1)) }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-status="{ row }">
              <StatusPill v-if="row.status" :tone="markStatusTone(row.status)">
                {{ marks.statusLabel(row.status) }}
              </StatusPill>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-directory="{ row }">
              <div v-if="row.directories?.length" class="directory-badges">
                <PathBadge
                  v-for="dir in row.directories"
                  :key="dir"
                  :path="dir"
                  max-width="100%"
                />
              </div>
              <PathBadge v-else-if="row.directory" :path="row.directory" max-width="100%" />
              <span v-else class="dt-empty-val">-</span>
            </template>
          </DataTable>

          <TablePager
            v-if="(library.seriesCatalogResult.value?.total ?? 0) > 0"
            :page="library.seriesCatalogPageNumber.value"
            :page-size="library.seriesCatalogLimit.value"
            :total="library.seriesCatalogResult.value?.total ?? 0"
            :page-size-options="LIBRARY_PAGE_SIZES"
            @update:page="onSeriesCatalogPageChange"
            @update:page-size="onSeriesCatalogPageSizeChange"
          />
        </template>
      </v-card>
    </div>

    <v-dialog v-model="library.seriesRatingDialogOpen.value" max-width="620">
      <v-card>
        <v-card-title>
          {{
            t("No IMDb rating found for “{name}”", {
              name: library.seriesRatingRow.value?.name ?? "",
            })
          }}
        </v-card-title>
        <v-card-text>
          <p class="filter-note">
            {{
              t(
                "Enter the title as listed on IMDb (original title or an alternate title), or load suggestions and pick one. The rating is then stored for this series.",
              )
            }}
          </p>
          <v-text-field
            v-model="library.seriesRatingManualName.value"
            :label="t('Title to search on IMDb')"
            density="compact"
            hide-details
            class="mt-3"
            @keyup.enter="library.fetchSeriesRatingManually()"
          />
          <v-alert
            v-if="library.seriesRatingError.value"
            type="warning"
            variant="tonal"
            density="compact"
            class="filter-alert"
          >
            {{ library.seriesRatingError.value }}
          </v-alert>
          <div class="suggestion-row mt-3">
            <v-btn
              size="small"
              variant="tonal"
              :loading="library.seriesRatingSuggestionsLoading.value"
              @click="library.loadSeriesRatingSuggestions()"
            >
              {{ t("Load suggestions") }}
            </v-btn>
            <v-btn
              size="small"
              color="primary"
              :loading="library.seriesRatingPendingKey.value != null"
              :disabled="!library.seriesRatingManualName.value.trim()"
              @click="library.fetchSeriesRatingManually()"
            >
              {{ t("Fetch with this title") }}
            </v-btn>
          </div>
          <v-list v-if="library.seriesRatingSuggestions.value.length" density="compact" class="mt-3">
            <v-list-item
              v-for="suggestion in library.seriesRatingSuggestions.value"
              :key="`${suggestion.source}-${suggestion.query}-${suggestion.imdb_id ?? ''}`"
              :title="suggestion.label"
              :subtitle="
                [
                  suggestion.query,
                  suggestion.imdb_id ?? undefined,
                  suggestion.imdb_rating != null ? suggestion.imdb_rating.toFixed(1) : undefined,
                  suggestion.source,
                ]
                  .filter(Boolean)
                  .join(' · ')
              "
              @click="library.fetchSeriesRatingManually(suggestion)"
            />
          </v-list>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="library.seriesRatingDialogOpen.value = false">
            {{ t("Close") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <div v-if="library.librarySection.value === 'series-episodes'" class="view-stack">
      <SectionHeader
        :title="t('Media Library')"
        :help-text="
          t(
            'What the library holds, what a timer records, what airs next — grouped by the same series key the planner uses, so a file called &quot;Serie - Folge&quot; and an airing called &quot;Serie (716)&quot; land in the same list.',
          )
        "
      >
        <template #tabs>
          <SubTabs v-model="library.librarySection.value" :items="librarySections" :label="t('Library view')" />
        </template>
        <template #actions>
          <StatusPill
            v-if="library.seriesResult.value && !library.seriesResult.value.reason"
            tone="neutral"
          >
            {{
              t("{library} in library · {planned} planned · {airing} airings ahead", {
                library: library.seriesResult.value.library_count || 0,
                planned: library.seriesResult.value.planned_count || 0,
                airing: library.seriesResult.value.airing_count || 0,
              })
            }}
          </StatusPill>
          <v-btn
            v-if="isAdmin && (library.seriesResult.value?.library?.length ?? 0) > 0"
            size="small"
            variant="outlined"
            color="primary"
            prepend-icon="mdi-folder-move-outline"
            :loading="library.libraryMoveLoading.value"
            @click="
              library.openLibraryMove(
                (library.seriesResult.value?.library ?? []).map((row) => row.path),
                true,
                library.seriesResult.value?.series ?? library.seriesName.value,
              )
            "
          >
            {{ t("Move series") }}
          </v-btn>
        </template>
      </SectionHeader>

      <v-card class="content-card" elevation="0">
        <FilterBar>
          <v-combobox
            v-model="library.seriesName.value"
            :items="library.seriesNameSuggestions.value"
            :label="t('Series name')"
            density="compact"
            hide-details
            clearable
            hide-no-data
            no-filter
            class="filter-wide"
            @update:search="(value) => library.refreshSeriesSuggestions(value ?? '')"
            @keyup.enter="library.onLoadSeries()"
          />
            <v-text-field
              v-model.number="library.seriesLimit.value"
              type="number"
              min="1"
              max="500"
              :label="t('Rows per list')"
              class="filter-narrow"
              density="compact"
              @change="library.seriesLimit.value = library.clampedSeriesLimit.value"
            hide-details
          />
          <div class="filter-actions">
            <v-btn
              color="primary"
              :loading="library.seriesLoading.value"
              :disabled="!library.seriesName.value?.trim()"
              @click="library.onLoadSeries()"
            >
              {{ t("Show episodes") }}
            </v-btn>
            <v-btn
              v-if="isAdmin"
              variant="outlined"
              color="primary"
              :loading="library.seriesGuideRefreshing.value"
              :disabled="!library.seriesName.value?.trim()"
              @click="library.onRefreshSeriesGuide()"
            >
              {{ t("Reload episode overview") }}
            </v-btn>
          </div>
        </FilterBar>

        <v-alert
          v-if="library.seriesResult.value?.truncated"
          type="warning"
          variant="tonal"
          density="compact"
          class="filter-alert"
        >
          {{ tServer(library.seriesResult.value.hint) }}
        </v-alert>

        <p class="filter-note">
          {{
            t(
              'The name is matched the way the planner matches it, ignoring case: the series is the segment that carries the episode number, so a file called "Serie - Ableger (120) - Folge" counts for the spin-off, not for "Serie". Ask for "In aller Freundschaft", not for an episode title. The three lists come from the last cycle\'s snapshot — a timer created after it shows up once the cycle ran.',
            )
          }}
        </p>
      </v-card>

      <v-alert
        v-if="!core.httpPlayMode.value && !(config.config.value?.playback?.targets ?? []).length"
        type="info"
        variant="tonal"
        density="compact"
      >
        {{
          t(
            'No playback target is configured, so no "▶" button appears next to a recording. Add a `playback.targets` block in the Configuration tab — the first target decides what a click hands to the operating system.',
          )
        }}
      </v-alert>

      <v-alert
        v-if="library.seriesError.value"
        type="error"
        variant="tonal"
        density="compact"
      >
        {{ tServer(library.seriesError.value) }}
      </v-alert>

      <v-alert
        v-if="library.seriesResult.value?.reason"
        type="info"
        variant="tonal"
        density="compact"
      >
        {{ tServer(library.seriesResult.value.reason) }}
      </v-alert>

      <v-alert
        v-else-if="(library.seriesResult.value?.suggestions || []).length"
        type="warning"
        variant="tonal"
        density="compact"
      >
        <div>
          {{
            t("No series “{name}” found. Did you mean:", {
              name: library.seriesResult.value?.series ?? "",
            })
          }}
        </div>
        <div class="suggestion-row">
          <v-chip
            v-for="name in library.seriesResult.value?.suggestions || []"
            :key="name"
            size="small"
            variant="tonal"
            color="primary"
            @click="library.useSuggestion(name)"
          >
            {{ name }}
          </v-chip>
        </div>
      </v-alert>

      <template v-if="library.seriesResult.value && !library.seriesResult.value.reason">
        <v-card class="content-card table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="library.seriesResult.value.series"
              :eyebrow="t('In the library')"
              :subtitle="
                t(
                  'Nr. = the number from the file name. &quot;-&quot; means the file carries none; those rows sort last.',
                )
              "
            >
              <template #actions>
                <div class="table-header-actions">
                  <RowActionBtn
                    tone="primary"
                    icon="mdi-play"
                    :disabled="!selectedSeriesEpisodeRow || !core.canPlayLibrary(selectedSeriesEpisodeRow)"
                    :title="playTooltip(selectedSeriesEpisodeRow)"
                    @click="selectedSeriesEpisodeRow && core.playLibraryGuarded(selectedSeriesEpisodeRow)"
                  >
                    {{ t("Play") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-text-box-outline"
                    :disabled="!selectedSeriesEpisodeRow"
                    :title="
                      selectedSeriesEpisodeRow
                        ? t('Description of {name}', { name: selectedSeriesEpisodeRow.path })
                        : t('Select a row first')
                    "
                    @click="
                      selectedSeriesEpisodeRow &&
                      dialogs.openSidecars(selectedSeriesEpisodeRow.path, 'description')
                    "
                  >
                    {{ t("Desc") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-outline"
                    :disabled="!selectedSeriesEpisodeRow"
                    :title="
                      selectedSeriesEpisodeRow
                        ? t('Rating, status and note')
                        : t('Select a row first')
                    "
                    @click="
                      selectedSeriesEpisodeRow &&
                      marks.openMarkEditor({
                        path: selectedSeriesEpisodeRow.path,
                        name: selectedSeriesEpisodeRow.episode,
                      })
                    "
                  >
                    {{ t("Marks") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-plus-outline"
                    :disabled="!selectedSeriesEpisodeRow || selectedSeriesEpisodeRow.season == null"
                    :title="
                      selectedSeriesEpisodeRow && selectedSeriesEpisodeRow.season != null
                        ? t('Rating and status for season {season}', {
                            season: selectedSeriesEpisodeRow.season,
                          })
                        : t('This episode names no season')
                    "
                    @click="
                      selectedSeriesEpisodeRow &&
                      selectedSeriesEpisodeRow.season != null &&
                      library.seriesResult.value &&
                      marks.openScopeEditor({
                        series: library.seriesResult.value.series,
                        season: selectedSeriesEpisodeRow.season,
                        label:
                          library.seriesResult.value.series +
                          ' · ' +
                          t('Season {season}', { season: selectedSeriesEpisodeRow.season }),
                      })
                    "
                  >
                    {{ t("Mark season") }}
                  </RowActionBtn>
                  <RowActionBtn
                    tone="neutral"
                    icon="mdi-star-box-multiple-outline"
                    :disabled="!selectedSeriesEpisodeRow || !library.seriesResult.value"
                    :title="t('Rating and status for the whole series')"
                    @click="
                      selectedSeriesEpisodeRow &&
                      library.seriesResult.value &&
                      marks.openScopeEditor({
                        series: library.seriesResult.value.series,
                        season: null,
                        label: library.seriesResult.value.series,
                      })
                    "
                  >
                    {{ t("Mark series") }}
                  </RowActionBtn>
                  <template v-if="isAdmin">
                    <RowActionBtn
                      tone="primary"
                      icon="mdi-refresh"
                      :disabled="!selectedSeriesEpisodeRow || seriesActionBusy"
                      :loading="seriesActionSubmitting === 'rescrape' || seriesRescrapeRunning"
                      :title="
                        selectedSeriesEpisodeRow
                          ? t('Rescrape selected recordings')
                          : t('Select a row first')
                      "
                      @click="startSeriesRescrape"
                    >
                      {{ t("Rescrape selected") }}
                    </RowActionBtn>
                    <RowActionBtn
                      tone="primary"
                      icon="mdi-magnify"
                      :disabled="!selectedSeriesEpisodeRow || seriesActionBusy"
                      :title="
                        selectedSeriesEpisodeRow
                          ? t('Match manually')
                          : t('Select a row first')
                      "
                      @click="openSeriesManual"
                    >
                      {{ t("Match manually") }}
                    </RowActionBtn>
                    <RowActionBtn
                      tone="success"
                      icon="mdi-check-circle-outline"
                      :disabled="!selectedSeriesEpisodeRow || seriesActionBusy"
                      :loading="seriesMarkingOk"
                      :title="
                        selectedSeriesEpisodeRow
                          ? t('Mark selected NFOs as ok')
                          : t('Select a row first')
                      "
                      @click="markSeriesNfoOk"
                    >
                      {{ t("NFO ok") }}
                    </RowActionBtn>
                    <RowActionBtn
                      tone="error"
                      icon="mdi-delete-outline"
                      :disabled="!selectedSeriesEpisodeRow || seriesActionBusy"
                      :loading="seriesDeleting"
                      :title="
                        selectedSeriesEpisodeRow
                          ? t('Delete the .nfo files of the selected recordings')
                          : t('Select a row first')
                      "
                      @click="askSeriesDelete"
                    >
                      {{ t("Delete .nfo") }}
                    </RowActionBtn>
                  </template>
                </div>
                <StatusPill tone="neutral">
                  {{
                    t("{count} episodes", {
                      count: library.seriesResult.value.library_count || 0,
                    })
                  }}
                </StatusPill>
                <PlaybackTarget
                  v-if="!core.httpPlayMode.value && core.playTargetNames.value.length"
                  v-model="core.playbackTarget.value"
                  :targets="core.playTargetNames.value"
                />
              </template>
            </SectionHeader>
            <p class="table-select-hint">
              <template v-if="library.seriesResult.value?.guide_pending">
                {{ t("Loading episode numbers from the series guide…") }}
              </template>
              <template v-else>{{ t("Click on row to select") }}</template>
            </p>
          </div>

          <v-alert
            v-if="seriesActionError"
            type="error"
            variant="tonal"
            density="compact"
            closable
            @click:close="seriesActionError = null"
          >
            {{ seriesActionError }}
          </v-alert>
          <v-alert
            v-if="seriesActionMessage"
            type="success"
            variant="tonal"
            density="compact"
            closable
            @click:close="seriesActionMessage = null"
          >
            {{ seriesActionMessage }}
          </v-alert>

          <DataTable
            :rows="library.seriesResult.value.library || []"
            :columns="seriesLibraryColumns"
            row-key="path"
            initial-sort-key="number"
            row-clickable
            :active-key="seriesEpisodeSelection.selectedKey.value"
            :empty-text="t('No recording of this series in the index.')"
            @row-click="seriesEpisodeSelection.toggle"
          >
            <template #cell-number="{ row }">
              <template v-if="row.number !== null && row.number !== undefined">{{ row.number }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-season="{ row }">
              <template v-if="row.season !== null && row.season !== undefined">{{ row.season }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-episode_in_season="{ row }">
              <template v-if="row.episode_in_season !== null && row.episode_in_season !== undefined">
                {{ row.episode_in_season }}
              </template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-episode="{ row }">
              <div class="dt-title">{{ row.episode }}</div>
            </template>
            <template #cell-year="{ row }">
              <template v-if="row.year">{{ row.year }}</template>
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
              <template v-if="row.resolution">{{ row.resolution }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-length="{ row }">
              <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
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
            <template #cell-nfo_status="{ row }">
              <StatusPill v-if="row.nfo_status" :tone="nfoStatusTone(row.nfo_status)">
                {{ nfoStatusLabel(row.nfo_status) }}
              </StatusPill>
              <span v-else class="dt-empty-val">-</span>
            </template>
          </DataTable>

          <TablePager
            v-if="(library.seriesResult.value?.library_count ?? 0) > 0"
            :page="library.seriesPageNumber.value"
            :page-size="library.seriesLimit.value"
            :total="library.seriesResult.value?.library_count ?? 0"
            :page-size-options="LIBRARY_PAGE_SIZES"
            @update:page="onSeriesEpisodePageChange"
            @update:page-size="onSeriesEpisodePageSizeChange"
          />
        </v-card>

        <v-card class="content-card table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Planned or running')"
              :eyebrow="t('Recorded by a timer')"
            >
              <template #actions>
                <StatusPill tone="neutral">
                  {{ library.seriesResult.value.planned_count || 0 }}
                </StatusPill>
              </template>
            </SectionHeader>
          </div>
          <DataTable
            :rows="library.seriesResult.value.planned || []"
            :columns="seriesPlannedColumns"
            :row-key="(row) => `${row.start}-${row.channel}-${row.title}`"
            initial-sort-key="start"
            paginated
            :default-page-size="50"
            :empty-text="t('No timer for this series.')"
          >
            <template #cell-start="{ row }">
              <template v-if="row.start">{{ core.formatDate(row.start) }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-channel="{ row }">
              <template v-if="row.channel">{{ row.channel }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-title="{ row }">
              <div class="dt-title">{{ row.title }}</div>
            </template>
          </DataTable>
        </v-card>

        <v-card class="content-card table-card" elevation="0">
          <div class="table-card-header">
            <SectionHeader
              :level="3"
              :title="t('Airing ahead')"
              :eyebrow="t('In the guide')"
            >
              <template #actions>
                <StatusPill tone="neutral">
                  {{ library.seriesResult.value.airing_count || 0 }}
                </StatusPill>
              </template>
            </SectionHeader>
          </div>
          <DataTable
            :rows="library.seriesResult.value.airing || []"
            :columns="seriesAiringColumns"
            :row-key="(row) => `${row.start}-${row.channel}-${row.title}`"
            initial-sort-key="start"
            paginated
            :default-page-size="50"
            :empty-text="t('No upcoming airing in the snapshot.')"
          >
            <template #cell-start="{ row }">
              <template v-if="row.start">{{ core.formatDate(row.start) }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-channel="{ row }">
              <template v-if="row.channel">{{ row.channel }}</template>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-title="{ row }">
              <div class="dt-title">{{ row.title }}</div>
            </template>
            <template #cell-rule="{ row }">
              <StatusPill v-if="row.rule" :tone="toTone(actionColor(row.rule))">
                {{ tServer(row.rule) }}
              </StatusPill>
              <span v-else class="dt-empty-val">-</span>
            </template>
            <template #cell-plan="{ row }">
              <StatusPill v-if="row.plan" :tone="toTone(actionColor(row.plan))">
                {{ tServer(row.plan) }}
              </StatusPill>
              <span v-else class="dt-empty-val">-</span>
            </template>
          </DataTable>
        </v-card>
      </template>
    </div>

    <LibraryMoveDialog />
    <ManualScrapeDialog v-if="seriesManual.path" :dialog="seriesManual" :warning="seriesActionError" />
    <ConfirmDialog
      v-model="seriesDeleteConfirmOpen"
      :title="t('Delete .nfo files?')"
      :confirm-label="t('Delete .nfo')"
      confirm-color="error"
      :loading="seriesDeleting"
      persistent
      @cancel="seriesDeletePath = null"
      @confirm="confirmSeriesDelete"
    >
      <p>
        {{
          t(
            "This deletes the .nfo sidecar of {count} selected recording(s). The video and all other sidecars stay untouched.",
            { count: 1 },
          )
        }}
      </p>
      <p v-if="seriesDeletePath" class="dt-subtitle">{{ seriesDeletePath }}</p>
    </ConfirmDialog>
  </div>
</template>

<style scoped>
.scan-note {
  font-size: var(--text-xs);
  color: var(--muted, #6b7a74);
  white-space: nowrap;
  margin-right: 8px;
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

.filter-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
}

.filter-alert {
  margin-top: 12px;
}

.alert-row__text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.missing-roots-list {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}

.undo-banner__error {
  margin-top: 4px;
  color: var(--tone-error-fg);
  font-weight: 600;
}

.suggestion-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.directory-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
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

.episode-prefill-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.episode-prefill-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.episode-prefill-heading {
  margin: 0;
  min-width: 0;
}

.episode-prefill-phase {
  margin: 2px 0 0;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.episode-prefill-progress {
  margin: 0;
}

.episode-prefill-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  font-size: var(--text-sm);
}

.episode-prefill-stat {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  white-space: nowrap;
}

.episode-prefill-label {
  color: var(--muted, #6b7a74);
  font-size: var(--text-xs);
}

.episode-prefill-current,
.episode-prefill-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  font-size: var(--text-sm);
}

.episode-prefill-current p,
.episode-prefill-subtitle {
  margin: 0;
  overflow-wrap: anywhere;
}

.episode-prefill-subtitle {
  font-weight: 600;
}

.episode-prefill-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: var(--text-sm);
}

.episode-prefill-list li {
  overflow-wrap: anywhere;
}

.episode-prefill-path {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  word-break: break-all;
}

.episode-prefill-error {
  color: var(--tone-error-fg);
}

.episode-prefill-alert {
  margin: 0;
}
</style>
