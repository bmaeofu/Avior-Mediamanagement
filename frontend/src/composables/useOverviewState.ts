import { computed, ref, shallowRef, watch, type ShallowRef } from "vue";
import {
  getLibrary,
  getLibraryMetadataProgress,
  getMediathek,
  getMediathekFilters,
} from "../api";
import { t } from "../i18n";
import { metadataIndexPresentation } from "../metadataIndexPresentation";
import type {
  LibraryResponse,
  MetadataIndexProgress,
  LibraryRow,
  MediathekRow,
  MediathekSortField,
  TimerRecord,
  TimerResponse,
} from "../types";
import {
  episodeNumberInName,
  errorMessage,
  matchesParsedTerms,
  resolutionScore,
  parseQuery,
  TYPING_PAUSE_MS,
  AUDIO_FILTER_OPTIONS,
  OWN_RATING_FILTER_OPTIONS,
  RATING_FILTER_OPTIONS,
} from "./formatters";
import type { MarksState } from "./useMarks";
import type { OverviewPreset } from "../queryJump";
import { sortTimerRows, type TimerSortField } from "./useTimersState";

/** A cleared text field emits null, not ""; every filter read goes through here. */
function trimmed(value: string | null | undefined): string {
  return (value ?? "").trim();
}

export type GlobalSortField =
  | "name"
  | "episode"
  | "genre"
  | "content_genre"
  | "program_type"
  | "year"
  | "recorded"
  | "resolution"
  | "length"
  | "audio"
  | "rating"
  | "imdb"
  | "errors"
  | "log"
  | "status";

export const GLOBAL_PAGE_SIZES = [50, 100, 200, 500] as const;

export const GLOBAL_GENRES = [
  "doku",
  "krimi",
  "musik",
  "serie",
  "spielfilm",
  "unterhaltung",
] as const;

const MEDIATHEK_GENRES: Record<string, true> = {
  Action: true,
  Abenteuer: true,
  Animation: true,
  Biografie: true,
  Dokumentarfilm: true,
  Drama: true,
  Familie: true,
  Fantasy: true,
  Historie: true,
  Horror: true,
  Komödie: true,
  Kriegsfilm: true,
  Krimi: true,
  Liebesfilm: true,
  Mystery: true,
  Satire: true,
  "Science Fiction": true,
  Thriller: true,
  Western: true,
};

const CONTENT_GENRE_TO_MEDIATHEK_TYPE: Record<string, string> = {
  "TV-Film": "Fernsehfilm",
  Musik: "Musiksendung",
  Unterhaltung: "Unterhaltung",
  Sport: "Sport",
  Kinder: "Kinderprogramm",
  Bühne: "Theater/Bühne",
};

const GLOBAL_SERVER_SORTED: readonly GlobalSortField[] = [
  "name",
  "episode",
  "genre",
  "content_genre",
  "program_type",
  "year",
  "recorded",
  "resolution",
  "length",
  "audio",
  "imdb",
  "errors",
  "log",
];


export interface UseOverviewStateDeps {
  timers: ShallowRef<TimerResponse>;
  marks?: MarksState;
}

/**
 * Overview tab state: unified Global Search across library, pool recordings,
 * and open timers, with server-backed pagination/sorting and debounced queries.
 */
export function useOverviewState(deps: UseOverviewStateDeps) {
  const { timers } = deps;

  const globalQuery = ref("");
  const globalLoading = ref(false);
  const globalLibrary = shallowRef<LibraryRow[]>([]);
  const globalRecordings = shallowRef<LibraryRow[]>([]);
  const globalMediathek = shallowRef<MediathekRow[]>([]);
  const globalMediathekError = ref("");
  const globalMediathekWarnings = ref<string[]>([]);
  const globalMediathekTotal = ref(0);
  const mediathekSortField = ref<MediathekSortField>("recorded");
  const mediathekSortDescending = ref(true);
  const mediathekPage = ref(0);
  const globalError = ref("");

  // Filters
  const globalFrom = ref("");
  const globalTo = ref("");
  const globalGenre = ref<string | null>(null);
  // Content genre applies to Media Library and, where the Mediathek taxonomy
  // has an equivalent, to the Mediathek section of this Overview.
  const libraryContentGenre = ref<string | null>(null);
  const globalMediathekType = ref<string | null>(null);
  const mediathekTypes = ref<string[]>([]);
  const globalProgramTypes = ref<string[]>([]);
  const globalContentGenres = ref<string[]>([]);
  // The overview filter must offer its options before the first search: one
  // tiny library request carries the canonical list from the app response.
  void getLibrary({ limit: 1 })
    .then((result) => {
      if (result.content_genre_options?.length) {
        globalContentGenres.value = [...result.content_genre_options];
      } else if (result.content_genres?.length) {
        globalContentGenres.value = [...result.content_genres];
      }
      if (result.program_types_options?.length) {
        globalProgramTypes.value = [...result.program_types_options];
      }
    })
    .catch(() => {
      // No options yet: a later search fills the list from its own response.
    });
  void getMediathekFilters()
    .then((result) => {
       mediathekTypes.value = [...result.types];
       if (!globalProgramTypes.value.length) {
         globalProgramTypes.value = [...result.types];
       }
    })
    .catch(() => {
      // The dropdown stays empty; the API remains optional.
    });
  const globalResolution = ref<string | null>(null);
  const globalAudio = ref<string | null>(null);
  const globalResolutions = ref<string[]>([]);
  const globalAudios = ref<string[]>([...AUDIO_FILTER_OPTIONS]);
  const globalYears = ref<string[]>([]);
  const globalMinMinutes = ref("");
  const globalMaxMinutes = ref("");
  const globalYearFrom = ref("");
  const globalYearTo = ref("");
  const globalMinRating = ref("");
  const globalMaxRating = ref("");
  const globalMinOwnRating = ref("");
  const globalMaxOwnRating = ref("");
  const globalMinTmdbRating = ref("");
  const globalMaxTmdbRating = ref("");
  const globalMarkStatus = ref<string | null>(null);

  // Sorting & pagination
  const globalSortField = ref<GlobalSortField>("name");
  const globalSortDescending = ref(false);
  const globalLimit = ref(100);
  const globalPage = ref(0);
  const globalTotal = ref(0);
  const globalMetadataIndex = shallowRef<LibraryResponse["metadata_index"]>(undefined);
  const globalProgress = ref<MetadataIndexProgress | undefined>(undefined);
  const globalTotalExact = ref(true);
  const globalMetadataPresentation = computed(() =>
    metadataIndexPresentation(globalProgress.value ?? globalMetadataIndex.value, globalTotalExact.value),
  );
  const globalSortApplied = ref(true);
  const globalSortLimited = ref(false);

  const globalOffset = computed(() => globalPage.value * globalLimit.value);

  function mediathekServerSort(): string {
    return mediathekSortDescending.value
      ? `${mediathekSortField.value}-desc`
      : mediathekSortField.value;
  }

  const mediathekPageCount = computed(() =>
    Math.max(1, Math.ceil(globalMediathekTotal.value / globalLimit.value)),
  );

  function toggleMediathekSort(field: MediathekSortField): void {
    if (mediathekSortField.value === field) {
      mediathekSortDescending.value = !mediathekSortDescending.value;
    } else {
      mediathekSortField.value = field;
      mediathekSortDescending.value = field === "recorded" || field === "length";
    }
    mediathekPage.value = 0;
    void runGlobalSearch(true);
  }

  function mediathekGoToPage(page: number): void {
    mediathekPage.value = Math.max(0, Math.min(page, mediathekPageCount.value - 1));
    void runGlobalSearch();
  }


  // Canonical backend genres so the filter is populated before the first search
  // and on pages that do not contain every genre.
  const globalGenres = [...GLOBAL_GENRES];


  async function loadQualityFacets(): Promise<void> {
    try {
      const result = await getLibrary({ limit: 1, offset: 0 });
      if (result.resolutions?.length) globalResolutions.value = [...result.resolutions];
      if (result.audios?.length) globalAudios.value = [...result.audios];
      if (result.years?.length) globalYears.value = result.years.map((year) => String(year));
      globalProgress.value = result.metadata_index;
      if (result.metadata_index && !result.metadata_index.complete) {
        startGlobalProgressPoll();
      }
    } catch {
      // The dropdowns simply stay empty until a search populates them.
    }
  }

  function stopGlobalProgressPoll(): void {
    clearInterval(globalProgressTimer);
    globalProgressTimer = undefined;
  }

  function startGlobalProgressPoll(): void {
    stopGlobalProgressPoll();
    globalProgressTimer = setInterval(async () => {
      try {
        const progress = await getLibraryMetadataProgress();
        globalProgress.value = progress;
        globalMetadataIndex.value = progress;
        if (progress.complete) {
          stopGlobalProgressPoll();
          void runGlobalSearch(true);
        }
      } catch {
        // Keep the last known progress; the next tick retries.
      }
    }, 3000);
  }

   const libraryFiltersActive = computed(
     () =>
       Boolean(globalFrom.value || globalTo.value || globalGenre.value) ||
       Boolean(libraryContentGenre.value) ||
       Boolean(globalMediathekType.value) ||
       Boolean(globalResolution.value || globalAudio.value) ||
      Boolean(trimmed(globalMinMinutes.value) || trimmed(globalMaxMinutes.value)) ||
      Boolean(trimmed(globalYearFrom.value) || trimmed(globalYearTo.value)) ||
      Boolean(trimmed(globalMinRating.value) || trimmed(globalMaxRating.value)) ||
      Boolean(trimmed(globalMinOwnRating.value) || trimmed(globalMaxOwnRating.value)) ||
      Boolean(trimmed(globalMinTmdbRating.value) || trimmed(globalMaxTmdbRating.value)) ||
      Boolean(globalMarkStatus.value),
  );

  function mediathekSelection(): { genre: string | null; type: string | null } {
    const value = trimmed(libraryContentGenre.value);
    let genre: string | null = null;
    let derivedType: string | null = null;
    if (value) {
      if (MEDIATHEK_GENRES[value]) {
        genre = value;
      } else if (CONTENT_GENRE_TO_MEDIATHEK_TYPE[value]) {
        derivedType = CONTENT_GENRE_TO_MEDIATHEK_TYPE[value];
      }
    }
    return {
      genre,
      type: trimmed(globalMediathekType.value) || derivedType,
    };
  }

  const mediathekFilterActive = computed(() => {
    const selection = mediathekSelection();
    return Boolean(
      trimmed(globalQuery.value) ||
        selection.genre ||
        selection.type ||
        trimmed(globalMinMinutes.value) ||
        trimmed(globalMaxMinutes.value) ||
        trimmed(globalMinRating.value) ||
        trimmed(globalMaxRating.value) ||
        globalFrom.value ||
        globalTo.value,
    );
  });

  const globalHasFilters = computed(
    () => libraryFiltersActive.value || Boolean(globalMediathekType.value),
  );

  const librarySearchActive = computed(
    () => Boolean(trimmed(globalQuery.value) || libraryFiltersActive.value),
  );

  let globalTimer: ReturnType<typeof setTimeout> | undefined;
  let globalProgressTimer: ReturnType<typeof setInterval> | undefined;
  let globalSequence = 0;

  function globalServerSort(): string | undefined {
    const field = globalSortField.value;
    if (!GLOBAL_SERVER_SORTED.includes(field)) return undefined;
    const base = field === "name" ? "name" : field;
    return globalSortDescending.value ? `${base}-desc` : base;
  }

  function globalSortValue(row: LibraryRow): string | number {
    switch (globalSortField.value) {
      case "episode": {
        const number = episodeNumberInName(row.name ?? "");
        if (number !== null) return number;
        return globalSortDescending.value ? -1 : Number.MAX_SAFE_INTEGER;
      }
      case "year":
        return (
          row.year ??
          (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
        );
       case "genre":
         return row.genre ? row.genre.toLowerCase() : "\uffff";
       case "program_type":
         return row.program_types?.length
           ? row.program_types.join(", ").toLowerCase()
           : "\uffff";
       case "recorded":
        return row.recorded_at ?? "";
      case "resolution": {
        const score = resolutionScore(row.resolution);
        if (score > 0) return score;
        return globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER;
      }
      case "length":
        return row.duration_minutes ?? -1;
      case "audio":
        return (row.audio ?? "").toLowerCase();
      case "rating":
        return (
          row.rating ??
          (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
        );
      case "imdb":
        return (
          row.imdb_rating ??
          (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
        );
      case "errors":
        return (
          row.errors ??
          (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
        );
      case "log":
        return (row.log_status ?? "").toLowerCase();
      case "status":
        return (row.status ?? "").toLowerCase();
      default:
        return (row.name ?? "").toLowerCase();
    }
  }

  function globalSort(rows: LibraryRow[]): LibraryRow[] {
    if (globalSortApplied.value && GLOBAL_SERVER_SORTED.includes(globalSortField.value)) {
      return [...rows];
    }
    const factor = globalSortDescending.value ? -1 : 1;
    return [...rows].sort((left, right) => {
      const a = globalSortValue(left);
      const b = globalSortValue(right);
      return a < b ? -factor : a > b ? factor : 0;
    });
  }

  const globalSortLabel = computed(() => {
    const field = globalSortField.value;
    const order = globalSortDescending.value ? "descending" : "ascending";
    const count = `${globalMetadataPresentation.value.countsPartial ? "~" : ""}${globalTotal.value}`;
    if (!GLOBAL_SERVER_SORTED.includes(field)) {
      return t("Sorted by {field} ({order}) within the loaded rows.", {
        field: t(field),
        order: t(order),
      });
    }
    if (globalSortLimited.value) {
      const metadata = globalMetadataPresentation.value;
      return t(
        "Sorted by {field} ({order}) while metadata indexing is incomplete: {processed} of {total} recordings indexed.",
        { field: t(field), order: t(order), processed: metadata.processed, total: metadata.total },
      );
    }
    if (globalSortApplied.value) {
      return t("Sorted by {field} ({order}) across all {total} hits.", {
        field: t(field),
        order: t(order),
        total: count,
      });
    }
    return t("Sorted by {field} ({order}) within the loaded rows.", {
      field: t(field),
      order: t(order),
    });
  });

  const globalLibraryRows = computed(() => globalSort(globalLibrary.value));
  const globalRecordingRows = computed(() => globalSort(globalRecordings.value));

  // Pre-parse globalQuery once for timer hits
  const globalTimerHits = computed(() => {
    const needle = trimmed(globalQuery.value);
    if (!needle) return [] as TimerRecord[];
    const terms = parseQuery(needle);
    const seen = new Set<string>();
    const hits: TimerRecord[] = [];
    for (const timer of [...(timers.value.managed ?? []), ...(timers.value.external ?? [])]) {
      if (
        !matchesParsedTerms(
          `${timer.title} ${timer.subtitle ?? ""} ${timer.file_name ?? ""}`,
          terms,
        )
      ) {
        continue;
      }
      if (seen.has(timer.timer_id)) continue;
      seen.add(timer.timer_id);
      hits.push(timer);
    }
    return hits.sort((left, right) => left.start.localeCompare(right.start)).slice(0, 20);
  });

  const globalTimerRows = computed(() => {
    const from = globalFrom.value;
    const to = globalTo.value;
    return globalTimerHits.value.filter((timer) => {
      const day = (timer.start ?? "").slice(0, 10);
      if (from && (!day || day < from)) return false;
      if (to && (!day || day > to)) return false;
      return true;
    });
  });

  // Independent sort state for the Overview timer table
  const overviewTimerSortField = ref<TimerSortField | null>(null);
  const overviewTimerSortDescending = ref(false);

  function sortOverviewTimers(field: TimerSortField): void {
    if (overviewTimerSortField.value === field) {
      overviewTimerSortDescending.value = !overviewTimerSortDescending.value;
      return;
    }
    overviewTimerSortField.value = field;
    overviewTimerSortDescending.value = false;
  }

  const overviewTimerRows = computed(() =>
    sortTimerRows(
      [...globalTimerRows.value],
      overviewTimerSortField.value,
      overviewTimerSortDescending.value,
    ),
  );

  async function runGlobalSearch(resetPage = false): Promise<void> {
    const needle = trimmed(globalQuery.value);
    globalError.value = "";
    if (resetPage && globalPage.value !== 0) globalPage.value = 0;
    if (resetPage && mediathekPage.value !== 0) mediathekPage.value = 0;
    if (!needle && !globalHasFilters.value) {
      globalSequence += 1;
      globalLibrary.value = [];
      globalRecordings.value = [];
      globalTotal.value = 0;
      globalMetadataIndex.value = undefined;
      globalTotalExact.value = true;
      globalMediathek.value = [];
      globalMediathekError.value = "";
      globalMediathekWarnings.value = [];
      globalMediathekTotal.value = 0;
      mediathekPage.value = 0;
      return;
    }
    clearTimeout(globalTimer);
    const sequence = ++globalSequence;
    globalTimer = setTimeout(async () => {
      if (sequence !== globalSequence) return;
      globalLoading.value = true;
      const minMinutes = trimmed(globalMinMinutes.value) ? Number(globalMinMinutes.value) : null;
      const maxMinutes = trimmed(globalMaxMinutes.value) ? Number(globalMaxMinutes.value) : null;
      const minRating = trimmed(globalMinRating.value) ? Number(globalMinRating.value) : null;
      const maxRating = trimmed(globalMaxRating.value) ? Number(globalMaxRating.value) : null;
      const libraryActive = Boolean(needle || libraryFiltersActive.value);
      const mediathekActive = mediathekFilterActive.value;
      const mediathekFilter = mediathekSelection();
      const [libraryOutcome, mediathekOutcome] = await Promise.allSettled([
        libraryActive
          ? getLibrary({
              q: needle,
              sort: globalServerSort(),
              limit: globalLimit.value,
              offset: globalPage.value * globalLimit.value,
               genre: globalGenre.value?.trim() || null,
               contentGenre: libraryContentGenre.value || null,
               programType: trimmed(globalMediathekType.value) || null,
               resolution: globalResolution.value,
              audio: globalAudio.value,
              fromDate: globalFrom.value || null,
              toDate: globalTo.value || null,
              minMinutes,
              maxMinutes,
              yearFrom: trimmed(globalYearFrom.value) ? Number(globalYearFrom.value) : null,
              yearTo: trimmed(globalYearTo.value) ? Number(globalYearTo.value) : null,
              minRating,
              maxRating,
              minMarkRating: trimmed(globalMinOwnRating.value)
                ? Number(globalMinOwnRating.value)
                : null,
              maxMarkRating: trimmed(globalMaxOwnRating.value)
                ? Number(globalMaxOwnRating.value)
                : null,
              minTmdbRating: trimmed(globalMinTmdbRating.value)
                ? Number(globalMinTmdbRating.value)
                : null,
              maxTmdbRating: trimmed(globalMaxTmdbRating.value)
                ? Number(globalMaxTmdbRating.value)
                : null,
              markStatus: globalMarkStatus.value,
              pending: true,
            })
          : Promise.resolve(null),
        mediathekActive
          ? getMediathek({
              q: needle,
              sort: mediathekServerSort(),
              limit: globalLimit.value,
              offset: mediathekPage.value * globalLimit.value,
              minMinutes,
              maxMinutes,
              minRating,
              maxRating,
              fromDate: globalFrom.value || null,
              toDate: globalTo.value || null,
              genre: mediathekFilter.genre,
              type: mediathekFilter.type,
            })
          : Promise.resolve(null),
      ]);
      if (sequence !== globalSequence) return;
      if (libraryOutcome.status === "fulfilled" && libraryOutcome.value) {
        const result = libraryOutcome.value;
        globalLibrary.value = result.recordings;
        globalRecordings.value = result.pending ?? [];
        globalTotal.value = result.total;
        globalMetadataIndex.value = result.metadata_index;
        globalTotalExact.value = result.total_exact ?? true;
        globalSortApplied.value = result.sort_applied ?? true;
        if (result.content_genre_options?.length) {
          globalContentGenres.value = [...result.content_genre_options];
        } else if (result.content_genres?.length) {
          globalContentGenres.value = [...result.content_genres];
        }
        if (result.program_types_options?.length) {
          globalProgramTypes.value = [...result.program_types_options];
        }
        if (result.resolutions?.length) globalResolutions.value = [...result.resolutions];
        if (result.audios?.length) globalAudios.value = [...result.audios];
        if (result.years?.length) globalYears.value = result.years.map((year) => String(year));
        globalProgress.value = result.metadata_index;
        if (result.metadata_index && !result.metadata_index.complete) {
          startGlobalProgressPoll();
        } else {
          stopGlobalProgressPoll();
        }
        globalSortLimited.value = result.sort_limited ?? false;
      } else if (libraryOutcome.status === "rejected") {
        globalError.value = errorMessage(libraryOutcome.reason);
      } else if (!libraryActive) {
        globalLibrary.value = [];
        globalRecordings.value = [];
        globalTotal.value = 0;
        globalError.value = "";
      }
      if (mediathekOutcome.status === "fulfilled" && mediathekOutcome.value) {
        globalMediathek.value = mediathekOutcome.value.rows;
        globalMediathekTotal.value = mediathekOutcome.value.total;
        globalMediathekWarnings.value = mediathekOutcome.value.warnings ?? [];
        globalMediathekError.value = "";
      } else {
        globalMediathek.value = [];
        globalMediathekTotal.value = 0;
        globalMediathekWarnings.value = [];
        globalMediathekError.value =
          mediathekActive && mediathekOutcome.status === "rejected"
            ? errorMessage(mediathekOutcome.reason)
            : "";
      }
      if (sequence === globalSequence) globalLoading.value = false;
    }, TYPING_PAUSE_MS);
  }

  function openWithPreset(preset: OverviewPreset): void {
    globalQuery.value = preset.query;
    globalFrom.value = preset.from;
    globalTo.value = preset.to;
    globalGenre.value = preset.genre;
    libraryContentGenre.value = preset.contentGenre ?? null;
    globalMediathekType.value = preset.programType ?? null;
    globalResolution.value = preset.resolution ?? null;
    globalAudio.value = preset.audio ?? null;
    globalMinMinutes.value = preset.minMinutes;
    globalMaxMinutes.value = preset.maxMinutes;
    globalYearFrom.value = preset.yearFrom;
    globalYearTo.value = preset.yearTo;
    globalMinRating.value = preset.minRating;
    globalMaxRating.value = preset.maxRating;
    globalMinOwnRating.value = preset.minOwnRating;
    globalMaxOwnRating.value = preset.maxOwnRating;
    globalMinTmdbRating.value = preset.minTmdbRating;
    globalMaxTmdbRating.value = preset.maxTmdbRating;
    globalMarkStatus.value = preset.markStatus ?? null;
    globalPage.value = 0;
    if (preset.sortField) {
      globalSortField.value = preset.sortField;
      globalSortDescending.value = preset.sortDescending;
    }
    void runGlobalSearch(true);
  }

  function onGlobalQuery(value: string | null): void {
    globalQuery.value = value ?? "";
    void runGlobalSearch(true);
  }

  function onGlobalFilter(): void {
    void runGlobalSearch(true);
  }

  function clearGlobalFilters(): void {
    globalFrom.value = "";
    globalTo.value = "";
    globalGenre.value = null;
    libraryContentGenre.value = null;
    globalMediathekType.value = null;
    globalResolution.value = null;
    globalAudio.value = null;
    globalMinMinutes.value = "";
    globalMaxMinutes.value = "";
    globalYearFrom.value = "";
    globalYearTo.value = "";
    globalMinRating.value = "";
    globalMaxRating.value = "";
    globalMinOwnRating.value = "";
    globalMaxOwnRating.value = "";
    globalMinTmdbRating.value = "";
    globalMaxTmdbRating.value = "";
    globalMarkStatus.value = null;
    void runGlobalSearch(true);
  }

  function patchWorkFields(
    key: string,
    fields: { rating: number | null; status: string | null },
  ): void {
    const patch = (rows: LibraryRow[]): LibraryRow[] =>
      rows.map((row) => (row.mark_key === key ? { ...row, ...fields } : row));
    if (globalLibrary.value.length) globalLibrary.value = patch(globalLibrary.value);
    if (globalRecordings.value.length) globalRecordings.value = patch(globalRecordings.value);
  }

  function toggleGlobalSort(field: GlobalSortField): void {
    if (field === "name") {
      if (globalSortField.value === "name" && !globalSortDescending.value) {
        globalSortDescending.value = true;
        void runGlobalSearch(true);
        return;
      }
      if (globalSortField.value === "name" && globalSortDescending.value) {
        globalSortField.value = "episode";
        globalSortDescending.value = true;
        void runGlobalSearch(true);
        return;
      }
      globalSortField.value = "name";
      globalSortDescending.value = false;
      void runGlobalSearch(true);
      return;
    }
    if (globalSortField.value === field) {
      globalSortDescending.value = !globalSortDescending.value;
    } else {
      globalSortField.value = field;
      globalSortDescending.value = false;
    }
    if (GLOBAL_SERVER_SORTED.includes(field)) {
      void runGlobalSearch(true);
    }
  }

  watch(globalSortField, (field) => {
    if (field !== "episode") return;
    globalSortDescending.value = true;
    void runGlobalSearch(true);
  });

  const globalPageCount = computed(() =>
    Math.max(1, Math.ceil(globalTotal.value / globalLimit.value)),
  );

  function globalGoToPage(page: number): void {
    globalPage.value = Math.max(0, Math.min(page, globalPageCount.value - 1));
    void runGlobalSearch();
  }

  function globalFilteredLabel(shown: number, total: number): string {
    return shown === total ? String(shown) : `${shown} / ${total}`;
  }

  function dispose(): void {
    clearInterval(globalProgressTimer);
    globalProgressTimer = undefined;
    if (globalTimer) {
      clearTimeout(globalTimer);
      globalTimer = undefined;
    }
  }

  return {
    globalQuery,
    globalLoading,
    globalLibrary,
    globalRecordings,
    globalMediathek,
    globalMediathekError,
    globalMediathekWarnings,
    globalMediathekTotal,
    mediathekSortField,
    mediathekSortDescending,
    mediathekPage,
    mediathekPageCount,
    mediathekServerSort,
    toggleMediathekSort,
    mediathekGoToPage,
    globalError,
    globalFrom,
    globalTo,
    globalGenre,
    libraryContentGenre,
     globalMediathekType,
     globalProgramTypes,
     mediathekTypes,
    mediathekFilterActive,
    librarySearchActive,
    globalContentGenres,
    globalResolution,
    globalAudio,
    globalResolutions,
    globalAudios,
    globalYears,
    ownRatingOptions: OWN_RATING_FILTER_OPTIONS,
    ratingOptions: RATING_FILTER_OPTIONS,
    loadQualityFacets,
    globalGenres,
    globalMinMinutes,
    globalMaxMinutes,
    globalYearFrom,
    globalYearTo,
    globalMinRating,
    globalMaxRating,
    globalMinOwnRating,
    globalMaxOwnRating,
    globalMinTmdbRating,
    globalMaxTmdbRating,
    globalMarkStatus,
    globalLimit,
    GLOBAL_PAGE_SIZES,
    globalPage,
    globalOffset,
    globalTotal,
    globalMetadataIndex,
    globalTotalExact,
    globalMetadataPresentation,
    globalPageCount,
    globalSortField,
    globalSortDescending,
    globalSortApplied,
    globalSortLimited,
    globalSortLabel,
    globalLibraryRows,
    globalRecordingRows,
    globalTimerHits,
    globalTimerRows,
    overviewTimerSortField,
    overviewTimerSortDescending,
    sortOverviewTimers,
    overviewTimerRows,
    globalHasFilters,
    openWithPreset,
    onGlobalQuery,
    onGlobalFilter,
    clearGlobalFilters,
    runGlobalSearch,
    toggleGlobalSort,
    globalGoToPage,
    globalFilteredLabel,
    patchWorkFields,
    dispose,
  };
}

export type OverviewState = ReturnType<typeof useOverviewState>;
