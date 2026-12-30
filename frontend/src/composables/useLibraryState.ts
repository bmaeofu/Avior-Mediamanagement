import { computed, ref, shallowRef, watch } from "vue";
import {
  getGenresPrefill,
  getLibrary,
  getLibraryMetadataProgress,
  getLibraryMoveTargets,
  getLibraryMoveUndo,
  getLibrarySeries,
  getLibrarySuggestions,
  fetchSeriesRating,
  getSeriesRatingSuggestions,
  getSeriesRatingsPrefill,
  startSeriesRatingsPrefill,
  getSeriesGuidesPrefill,
  startSeriesGuidesPrefill,
  startGenresPrefill,
  HttpRequestError,
  getSeriesEpisodes,
  refreshSeriesGuide,
  moveLibrary,
  rescanLibrary,
  undoLibraryMove,
} from "../api";
import { loadLibraryCache, saveLibraryCache } from "../bootCache";
import { t, tServer } from "../i18n";
import { metadataIndexPresentation } from "../metadataIndexPresentation";
import type { GenresPrefillStatus, LibraryResponse, MetadataIndexProgress, SeriesCatalogResponse, SeriesCatalogRow, SeriesGuidePrefillStatus, SeriesRatingPrefillStatus, SeriesRatingResponse, SeriesRatingSuggestion, SeriesResponse } from "../types";
import {
  AUDIO_FILTER_OPTIONS,
  OWN_RATING_FILTER_OPTIONS,
  RATING_FILTER_OPTIONS,
  episodeNumberInName,
  errorMessage,
  resolutionScore,
  TYPING_PAUSE_MS,
} from "./formatters";
import type { LibraryPreset, SeriesPreset } from "../queryJump";
import type { MarksState } from "./useMarks";

/** A cleared text field emits null, not ""; every filter read goes through here. */
function trimmed(value: string | null | undefined): string {
  return (value ?? "").trim();
}

export type LibrarySection = "all" | "series" | "series-episodes";

export type LibrarySortField =
  | "title"
  | "episode"
  | "genre"
  | "content_genre"
  | "program_type"
  | "recorded"
  | "resolution"
  | "audio"
  | "length"
  | "log"
  | "errors"
  | "rating"
  | "status"
  | "imdb"
  | "imdb_votes"
  | "year";

export type SeriesCatalogSortField =
  | "name"
  | "directory"
  | "seasons"
  | "episodes"
  | "rating"
  | "imdb_votes"
  | "status"
  | "user_rating"
  | "content_genre";

/** The column label each sort field names in the sort-indicator sentence. */
export const SORT_FIELD_LABELS: Record<LibrarySortField, string> = {
  title: "Title",
  episode: "Episode",
  genre: "Media path",
  content_genre: "Genre",
  program_type: "Type",
  recorded: "Recorded",
  resolution: "Resolution",
  audio: "Audio",
  length: "Length",
  log: "Log",
  errors: "Errors",
  rating: "Rating",
  status: "Status",
  imdb: "IMDb",
  imdb_votes: "IMDb votes",
  year: "Year",
};

export const SERVER_SORTED_LIBRARY_FIELDS: readonly LibrarySortField[] = [
  "title",
  "episode",
  "genre",
  "content_genre",
  "program_type",
  "year",
  "length",
  "resolution",
  "audio",
  "log",
  "errors",
  "recorded",
  "imdb",
  "imdb_votes",
];

const TRANSCODED_ROOTS = [
  "/media/transcoded/SD",
  "/media/transcoded/HD720",
  "/media/transcoded/HD1080",
];

interface LibraryCache {
  page: LibraryResponse;
  query?: string;
  genre?: string | null;
  status?: string | null;
  markStatus?: string | null;
  from?: string;
  to?: string;
  minRating?: string;
  maxRating?: string;
  minVotes?: string;
  maxVotes?: string;
  sort?: LibrarySortField | null;
  descending?: boolean;
  limit?: number;
}

/** "In aller Freundschaft (1153) - Des Guten zu viel" -> "In aller Freundschaft". */
function seriesHeads(titles: string[]): string[] {
  const heads = new Set<string>();
  for (const title of titles) {
    const head = title
      .split(" - ")[0]
      .replace(/\s*\(\s*\d{1,6}\s*\)\s*$/, "")
      .trim();
    if (head && head !== title) heads.add(head);
  }
  return [...heads].sort((a, b) => a.localeCompare(b, "de"));
}

export interface UseLibraryStateDeps {
  marks?: MarksState;
  isAdmin?: () => boolean;
  refreshGlobalSearch?: () => Promise<void>;
}

/**
 * Media Library tab state:
 * - "All" view: server-backed search/filter/sort/pagination, pending pool
 *   recordings, metadata index progress, rescan actions, IndexedDB page cache.
 *   BUG FIX: `libraryStatus` and the duration bounds run before sorting, even
 *   when `librarySortField` is active.
 * - "Series" catalog view: filtered series catalog with folder column, search
 *   by series name, filtered count, and whole-series directory moves.
 * - "Series episodes" view: individual series episode index, planned timers,
 *   upcoming airings, autocomplete.
 * - Safe media moves & undo for admin users.
 */
export function useLibraryState(deps: UseLibraryStateDeps = {}) {
  const librarySection = ref<LibrarySection>("all");

  // --- All Library filters & paging ---
  const libraryQuery = ref("");
  const libraryGenre = ref<string | null>(null);
  const libraryContentGenre = ref<string | null>(null);
  const libraryProgramType = ref<string | null>(null);
  const libraryResolution = ref<string | null>(null);
  const libraryAudio = ref<string | null>(null);
  const libraryStatus = ref<string | null>(null);
  const libraryMarkStatus = ref<string | null>(null);
  const libraryFrom = ref("");
  const libraryTo = ref("");
  const libraryMinMinutes = ref("");
  const libraryMaxMinutes = ref("");
  const libraryYearFrom = ref("");
  const libraryYearTo = ref("");
  const libraryMinRating = ref("");
  const libraryMaxRating = ref("");
  const libraryMinVotes = ref("");
  const libraryMaxVotes = ref("");
  const libraryMinOwnRating = ref("");
  const libraryMaxOwnRating = ref("");
  const libraryMinTmdbRating = ref("");
  const libraryMaxTmdbRating = ref("");
  const libraryLimit = ref(100);
  const libraryOffset = ref(0);
  const libraryResult = shallowRef<LibraryResponse | null>(null);
  const libraryProgress = ref<MetadataIndexProgress | undefined>(undefined);
  const libraryMetadataPresentation = computed(() =>
    metadataIndexPresentation(
      libraryProgress.value ?? libraryResult.value?.metadata_index,
      libraryResult.value?.total_exact,
    ),
  );
  const libraryLoading = ref(false);
  const libraryError = ref("");
  const libraryRescanning = ref(false);
  const libraryRescanNote = ref("");
  const libraryAutoScanned = ref("");

  const librarySortField = ref<LibrarySortField | null>(null);
  const librarySortDescending = ref(false);

  const libraryLogStatuses = computed(() => [
    { title: t("current"), value: "current" },
    { title: t("outdated"), value: "outdated" },
    { title: t("missing"), value: "missing" },
  ]);

  let librarySequence = 0;
  let libraryProgressTimer: ReturnType<typeof setInterval> | undefined;
  let libraryLoadedAt = 0;
  let suppressSortWatch = false;

  function librarySortKey(): string {
    if (librarySortField.value === "year") {
      return librarySortDescending.value ? "year-desc" : "year";
    }
    if (librarySortField.value === "episode") {
      return librarySortDescending.value ? "episode-desc" : "episode";
    }
    if (librarySortField.value === "title" && librarySortDescending.value) return "name-desc";
    if (librarySortField.value === "genre" || librarySortField.value === "log") {
      const field = librarySortField.value;
      return librarySortDescending.value ? `${field}-desc` : field;
    }
    const quality = [
      "length",
      "resolution",
      "audio",
      "errors",
      "recorded",
      "imdb",
      "imdb_votes",
      "program_type",
    ] as const;
    const field = librarySortField.value as string | null;
    if (field && (quality as readonly string[]).includes(field)) {
      return librarySortDescending.value ? `${field}-desc` : field;
    }
    return "name";
  }

  function parsedLengthBounds(): { minMinutes: number | null; maxMinutes: number | null } {
    const minMinutes = trimmed(libraryMinMinutes.value) ? Number(libraryMinMinutes.value) : null;
    const maxMinutes = trimmed(libraryMaxMinutes.value) ? Number(libraryMaxMinutes.value) : null;
    return {
      minMinutes: minMinutes !== null && Number.isFinite(minMinutes) ? minMinutes : null,
      maxMinutes: maxMinutes !== null && Number.isFinite(maxMinutes) ? maxMinutes : null,
    };
  }

  async function rescanLibraryRoots(roots: string[], automatic: boolean): Promise<boolean> {
    if (libraryRescanning.value) return false;
    libraryRescanning.value = true;
    libraryRescanNote.value = "";
    try {
      const result = await rescanLibrary(roots);
      libraryRescanNote.value = automatic
        ? t(
            "Nothing found — rescanned the transcoded folders: {count} recordings in {seconds} s.",
            { count: result.movies, seconds: result.seconds },
          )
        : t("Rescanned {count} roots: {movies} recordings in {seconds} s.", {
            count: result.roots.length,
            movies: result.movies,
            seconds: result.seconds,
          });
      return true;
    } catch (error) {
      libraryError.value = errorMessage(error);
      return false;
    } finally {
      libraryRescanning.value = false;
    }
  }

  async function rescanWhenEmpty(sequence: number): Promise<void> {
    const result = libraryResult.value;
    if (!result || result.total > 0 || (result.pending ?? []).length) return;
    const key = JSON.stringify([
      libraryQuery.value, libraryGenre.value, libraryContentGenre.value, libraryProgramType.value,
      libraryResolution.value, libraryAudio.value, libraryStatus.value, libraryMarkStatus.value,
      libraryMinRating.value, libraryMaxRating.value,
      libraryMinVotes.value, libraryMaxVotes.value,
    ]);
    if (libraryAutoScanned.value === key) return;
    libraryAutoScanned.value = key;
    if ((await rescanLibraryRoots(TRANSCODED_ROOTS, true)) && sequence === librarySequence) {
      const { minMinutes, maxMinutes } = parsedLengthBounds();
      libraryResult.value = await getLibrary({
        q: trimmed(libraryQuery.value),
        kind: libraryGenre.value,
        contentGenre: libraryContentGenre.value,
        programType: libraryProgramType.value,
        resolution: libraryResolution.value,
        audio: libraryAudio.value,
        logStatus: libraryStatus.value,
        markStatus: libraryMarkStatus.value,
        sort: librarySortKey(),
        fromDate: libraryFrom.value || null,
        toDate: libraryTo.value || null,
        yearFrom: Number(libraryYearFrom.value) || null,
        yearTo: Number(libraryYearTo.value) || null,
        minMinutes,
        maxMinutes,
        minRating: trimmed(libraryMinRating.value)
          ? Number(libraryMinRating.value)
          : null,
        maxRating: trimmed(libraryMaxRating.value)
          ? Number(libraryMaxRating.value)
          : null,
        minVotes: trimmed(libraryMinVotes.value) ? Number(libraryMinVotes.value) : null,
        maxVotes: trimmed(libraryMaxVotes.value) ? Number(libraryMaxVotes.value) : null,
        minMarkRating: trimmed(libraryMinOwnRating.value)
          ? Number(libraryMinOwnRating.value)
          : null,
        maxMarkRating: trimmed(libraryMaxOwnRating.value)
          ? Number(libraryMaxOwnRating.value)
          : null,
        minTmdbRating: trimmed(libraryMinTmdbRating.value)
          ? Number(libraryMinTmdbRating.value)
          : null,
        maxTmdbRating: trimmed(libraryMaxTmdbRating.value)
          ? Number(libraryMaxTmdbRating.value)
          : null,
        limit: libraryLimit.value,
        offset: libraryOffset.value,
      });
    }
  }

  /** Title query of the latest request; tells whether a cleared field needs one. */
  let requestedLibraryQuery = "";

  async function loadLibrary(resetOffset = false, autoRescan = true): Promise<void> {
    requestedLibraryQuery = (libraryQuery.value ?? "").trim();
    if (resetOffset) libraryOffset.value = 0;
    const sequence = ++librarySequence;
    libraryLoading.value = true;
    libraryError.value = "";
    try {
      const { minMinutes, maxMinutes } = parsedLengthBounds();
      const result = await getLibrary({
        q: trimmed(libraryQuery.value),
        kind: libraryGenre.value,
        contentGenre: libraryContentGenre.value,
        programType: libraryProgramType.value,
        resolution: libraryResolution.value,
        audio: libraryAudio.value,
        logStatus: libraryStatus.value,
        markStatus: libraryMarkStatus.value,
        sort: librarySortKey(),
        fromDate: libraryFrom.value || null,
        toDate: libraryTo.value || null,
        yearFrom: Number(libraryYearFrom.value) || null,
        yearTo: Number(libraryYearTo.value) || null,
        minMinutes,
        maxMinutes,
        minRating: trimmed(libraryMinRating.value)
          ? Number(libraryMinRating.value)
          : null,
        maxRating: trimmed(libraryMaxRating.value)
          ? Number(libraryMaxRating.value)
          : null,
        minVotes: trimmed(libraryMinVotes.value) ? Number(libraryMinVotes.value) : null,
        maxVotes: trimmed(libraryMaxVotes.value) ? Number(libraryMaxVotes.value) : null,
        minMarkRating: trimmed(libraryMinOwnRating.value)
          ? Number(libraryMinOwnRating.value)
          : null,
        maxMarkRating: trimmed(libraryMaxOwnRating.value)
          ? Number(libraryMaxOwnRating.value)
          : null,
        minTmdbRating: trimmed(libraryMinTmdbRating.value)
          ? Number(libraryMinTmdbRating.value)
          : null,
        maxTmdbRating: trimmed(libraryMaxTmdbRating.value)
          ? Number(libraryMaxTmdbRating.value)
          : null,
        limit: libraryLimit.value,
        offset: libraryOffset.value,
      });
      if (sequence !== librarySequence) return;
      libraryResult.value = result;
      libraryLoadedAt = Date.now();
      void saveLibraryCache({
        page: result,
        query: libraryQuery.value,
        genre: libraryGenre.value,
        status: libraryStatus.value,
        markStatus: libraryMarkStatus.value,
        from: libraryFrom.value,
        to: libraryTo.value,
        minRating: libraryMinRating.value,
        maxRating: libraryMaxRating.value,
        minVotes: libraryMinVotes.value,
        maxVotes: libraryMaxVotes.value,
        sort: librarySortField.value,
        descending: librarySortDescending.value,
        limit: libraryLimit.value,
      });
      if (autoRescan) await rescanWhenEmpty(sequence);
      if (sequence === librarySequence) {
        libraryProgress.value = libraryResult.value?.metadata_index;
        if (libraryProgress.value && !libraryProgress.value.complete) {
          startLibraryProgressPoll();
        } else {
          stopLibraryProgressPoll();
        }
      }
    } catch (error) {
      if (sequence !== librarySequence) return;
      libraryError.value = errorMessage(error);
    } finally {
      if (sequence === librarySequence) libraryLoading.value = false;
    }
  }

  function stopLibraryProgressPoll(): void {
    clearInterval(libraryProgressTimer);
    libraryProgressTimer = undefined;
  }

  function startLibraryProgressPoll(): void {
    stopLibraryProgressPoll();
    libraryProgressTimer = setInterval(async () => {
      try {
        const progress = await getLibraryMetadataProgress();
        libraryProgress.value = progress;
        if (progress.complete) {
          stopLibraryProgressPoll();
          void loadLibrary(false);
        }
      } catch {
        // Keep the last known progress; the next tick retries.
      }
    }, 3000);
  }

  function ensureLibraryLoaded(): void {
    if (!libraryResult.value || libraryError.value || Date.now() - libraryLoadedAt > 60_000) {
      void loadLibrary();
    }
  }

  function libraryPage(step: number): void {
    const total = libraryResult.value?.total ?? 0;
    const next = libraryOffset.value + step * libraryLimit.value;
    libraryOffset.value = Math.max(0, Math.min(next, Math.max(0, total - 1)));
    void loadLibrary();
  }

  watch(librarySortField, (field) => {
    if (suppressSortWatch || !field) return;
    if (field === "episode") librarySortDescending.value = true;
    if (SERVER_SORTED_LIBRARY_FIELDS.includes(field)) void loadLibrary(true);
  }, { flush: "sync" });

  function sortLibraryBy(field: LibrarySortField): void {
    if (field === "title") {
      if (librarySortField.value === "title" && !librarySortDescending.value) {
        // Only the direction changes, so the field watcher does not fire;
        // this click loads on its own. Every other branch assigns the field,
        // and the watcher's load is the one request the click makes.
        librarySortDescending.value = true;
        void loadLibrary(true);
        return;
      }
      if (librarySortField.value === "title" && librarySortDescending.value) {
        librarySortField.value = "episode";
        librarySortDescending.value = true;
        return;
      }
      librarySortDescending.value = false;
      librarySortField.value = "title";
      return;
    }
    if (librarySortField.value === field) {
      librarySortDescending.value = !librarySortDescending.value;
      if (SERVER_SORTED_LIBRARY_FIELDS.includes(field)) void loadLibrary(true);
      return;
    }
    librarySortDescending.value = false;
    librarySortField.value = field;
  }

  /**
   * Filters loaded rows by `libraryStatus` and the duration bounds first, then
   * applies local sort when the server did not already sort globally.
   */
  const visibleLibraryRows = computed(() => {
    const source = libraryResult.value?.recordings ?? [];
    const { minMinutes: min, maxMinutes: max } = parsedLengthBounds();

    const rows = source.filter((row) => {
      if (libraryStatus.value && row.log_status !== libraryStatus.value) return false;
      if (min === null && max === null) return true;
      const minutes = row.duration_minutes;
      if (minutes === null || minutes === undefined) return false;
      if (min !== null && minutes < min) return false;
      if (max !== null && minutes > max) return false;
      return true;
    });

    const field = librarySortField.value;
    if (!field) return rows;
    if (libraryResult.value?.sort_applied && SERVER_SORTED_LIBRARY_FIELDS.includes(field)) {
      return rows;
    }

    // A missing value is null and sorts last in both directions, the same
    // contract the shared table sort enforces.
    const key = (row: (typeof rows)[number]): string | number | null => {
      switch (field) {
        case "genre":
          return row.genre ? row.genre.toLowerCase() : null;
        case "content_genre":
          return row.content_genres?.[0]?.toLowerCase() || null;
        case "recorded":
          return row.recorded_at || null;
        case "resolution":
          return resolutionScore(row.resolution) || (row.width ?? 0) * (row.height ?? 0) || null;
        case "audio":
          return row.audio || null;
        case "length":
          return row.duration_minutes ?? null;
        case "log":
          return row.log_status && row.log_status !== "unknown"
            ? row.log_status.toLowerCase()
            : null;
        case "errors":
          return row.errors ?? null;
        case "rating":
          return row.rating ?? null;
        case "imdb_votes":
          return row.imdb_votes ?? null;
        case "status":
          return (row.status ?? "").toLowerCase() || null;
        case "year":
          return row.year ?? null;
        case "episode":
          return episodeNumberInName(row.name);
        default:
          return row.name.toLowerCase();
      }
    };

    // One key per row, computed once: the comparator runs O(n log n) times.
    const decorated = rows.map((row) => ({ row, sortKey: key(row) }));
    decorated.sort((left, right) => {
      const a = left.sortKey;
      const b = right.sortKey;
      if (a === null || b === null) {
        if (a === b) return 0;
        return a === null ? 1 : -1;
      }
      const order =
        typeof a === "number" && typeof b === "number"
          ? a - b
          : String(a).localeCompare(String(b), "de");
      return librarySortDescending.value ? -order : order;
    });
    return decorated.map((entry) => entry.row);
  });

  const librarySortLabel = computed(() => {
    const field = librarySortField.value;
    if (!field) return "";
    const result = libraryResult.value;
    const order = librarySortDescending.value ? "descending" : "ascending";
    const label = t(SORT_FIELD_LABELS[field]);
    if (!SERVER_SORTED_LIBRARY_FIELDS.includes(field)) {
      return t("Sorted by {field} ({order}) within the loaded rows.", {
        field: label,
        order: t(order),
      });
    }
    if (result?.sort_limited) {
      const metadata = libraryMetadataPresentation.value;
      return t(
        "Sorted by {field} ({order}) while metadata indexing is incomplete: {processed} of {total} recordings indexed.",
        { field: label, order: t(order), processed: metadata.processed, total: metadata.total },
      );
    }
    if (result?.sort_applied) {
      return t("Sorted by {field} ({order}) across all {total} hits.", {
        field: label,
        order: t(order),
        total: `${result.total_exact === false ? "~" : ""}${result.total}`,
      });
    }
    return t("Sorted by {field} ({order}) within the loaded rows.", {
      field: label,
      order: t(order),
    });
  });

  const libraryGenres = computed(() => {
    // Server-side list first: the loaded page's rows may all share one genre.
    const rows = libraryResult.value?.recordings ?? [];
    const fromServer = libraryResult.value?.genres ?? [];
    if (fromServer.length) return [...fromServer];
    return [...new Set(rows.map((row) => row.genre).filter(Boolean))].sort();
  });

  const libraryContentGenres = computed(() =>
    libraryResult.value?.content_genres ?? [],
  );
  const libraryContentGenreOptions = computed(() =>
    libraryResult.value?.content_genre_options ?? [],
  );
  const libraryProgramTypes = computed(() => libraryResult.value?.program_types_options ?? []);
  const libraryResolutions = computed(() => [...(libraryResult.value?.resolutions ?? [])]);

  const libraryAudios = computed(() => {
    const fromServer = libraryResult.value?.audios ?? [];
    return fromServer.length ? [...fromServer] : [...AUDIO_FILTER_OPTIONS];
  });

  const libraryYears = computed(() =>
    (libraryResult.value?.years ?? []).map((year) => String(year)),
  );

  // Autocomplete suggestions (library all)
  const libraryTitleSuggestions = ref<string[]>([]);
  const librarySeriesSuggestions = ref<string[]>([]);
  let librarySuggestTimer: ReturnType<typeof setTimeout> | undefined;

  let librarySuggestSequence = 0;

  function refreshLibrarySuggestions(value: string): void {
    clearTimeout(librarySuggestTimer);
    const typed = value ?? "";
    const needle = typed.trim();
    if (needle.length < 2) {
      librarySuggestSequence += 1; // an in-flight answer may not land now
      libraryTitleSuggestions.value = [];
      librarySeriesSuggestions.value = [];
      librarySuggestTimer = setTimeout(() => {
        if ((libraryQuery.value ?? "").trim() !== requestedLibraryQuery) void loadLibrary(true);
      }, TYPING_PAUSE_MS);
      return;
    }
    librarySuggestTimer = setTimeout(() => {
      const sequence = ++librarySuggestSequence;
      void getLibrarySuggestions(needle)
        .then((result) => {
          // A slower earlier answer may not overwrite the current one.
          if (
            sequence !== librarySuggestSequence ||
            needle !== (libraryQuery.value ?? "").trim()
          ) {
            return;
          }
          librarySeriesSuggestions.value = result.series ?? [];
          libraryTitleSuggestions.value = result.titles ?? [];
        })
        .catch(() => {
          if (sequence !== librarySuggestSequence) return;
          librarySeriesSuggestions.value = [];
          libraryTitleSuggestions.value = [];
        });
      libraryQuery.value = typed;
      void loadLibrary(true);
    }, TYPING_PAUSE_MS);
  }

  const librarySuggestionItems = computed(() => [
    ...librarySeriesSuggestions.value,
    ...libraryTitleSuggestions.value,
  ]);

  const libraryPageCount = computed(() => {
    const total = libraryResult.value?.total ?? 0;
    return Math.max(1, Math.ceil(total / libraryLimit.value));
  });

  const libraryPageNumber = computed(() => Math.floor(libraryOffset.value / libraryLimit.value) + 1);

  function clearLibraryFilters(): void {
    libraryQuery.value = "";
    libraryGenre.value = null;
    libraryContentGenre.value = null;
    libraryProgramType.value = null;
    libraryResolution.value = null;
    libraryAudio.value = null;
    libraryStatus.value = null;
    libraryMarkStatus.value = null;
    libraryFrom.value = "";
    libraryTo.value = "";
    libraryMinMinutes.value = "";
    libraryMaxMinutes.value = "";
    libraryYearFrom.value = "";
    libraryYearTo.value = "";
    libraryMinRating.value = "";
    libraryMaxRating.value = "";
    libraryMinVotes.value = "";
    libraryMaxVotes.value = "";
    libraryMinOwnRating.value = "";
    libraryMaxOwnRating.value = "";
    libraryMinTmdbRating.value = "";
    libraryMaxTmdbRating.value = "";
    suppressSortWatch = true;
    librarySortField.value = null;
    librarySortDescending.value = false;
    suppressSortWatch = false;
    void loadLibrary(true);
  }

  async function rescanWholeLibrary(): Promise<void> {
    if (libraryRescanning.value) return;
    libraryRescanning.value = true;
    libraryRescanNote.value = "";
    try {
      const result = await rescanLibrary();
      libraryRescanNote.value = t("Rescanned every root: {movies} recordings in {seconds} s.", {
        movies: result.movies,
        seconds: result.seconds,
      });
      libraryAutoScanned.value = "";
      await loadLibrary();
    } catch (error) {
      libraryError.value = errorMessage(error);
    } finally {
      libraryRescanning.value = false;
    }
  }

  async function rescanLibraryManually(): Promise<void> {
    if (await rescanLibraryRoots([], false)) await loadLibrary(false);
  }

  async function hydrateLibraryFromCache(): Promise<void> {
    const cached = await loadLibraryCache<LibraryCache>();
    if (!cached?.page || libraryResult.value) return;
    suppressSortWatch = true;
    libraryQuery.value = cached.query ?? "";
    requestedLibraryQuery = libraryQuery.value.trim();
    libraryGenre.value = cached.genre ?? null;
    libraryStatus.value = cached.status ?? null;
    libraryMarkStatus.value = cached.markStatus ?? null;
    libraryFrom.value = cached.from ?? "";
    libraryTo.value = cached.to ?? "";
    libraryMinRating.value = cached.minRating ?? "";
    libraryMaxRating.value = cached.maxRating ?? "";
    libraryMinVotes.value = cached.minVotes ?? "";
    libraryMaxVotes.value = cached.maxVotes ?? "";
    librarySortField.value = cached.sort ?? null;
    librarySortDescending.value = cached.descending ?? false;
    libraryLimit.value = cached.limit ?? 100;
    suppressSortWatch = false;
    libraryResult.value = cached.page;
    libraryLoadedAt = Date.now();
  }

  // --- Series catalog tab ("series") ---
  const seriesCatalogQuery = ref("");
  const seriesCatalogGenre = ref<string | null>(null);
  const seriesCatalogContentGenre = ref<string | null>(null);
  const seriesCatalogYearFrom = ref("");
  const seriesCatalogYearTo = ref("");
  const seriesCatalogMarkStatus = ref<string | null>(null);
  const seriesCatalogFrom = ref("");
  const seriesCatalogTo = ref("");
  const seriesCatalogMinEpisodes = ref("");
  const seriesCatalogMaxEpisodes = ref("");
  const seriesCatalogMinSeasons = ref("");
  const seriesCatalogMaxSeasons = ref("");
  const seriesCatalogImdbRatingFrom = ref("");
  const seriesCatalogImdbRatingTo = ref("");
  const seriesCatalogImdbVotesFrom = ref("");
  const seriesCatalogImdbVotesTo = ref("");
  const seriesCatalogUserRatingFrom = ref("");
  const seriesCatalogUserRatingTo = ref("");
  const seriesCatalogLimit = ref(100);
  const seriesCatalogOffset = ref(0);
  const seriesCatalogFilterActive = computed(() =>
    Boolean(
      trimmed(seriesCatalogQuery.value) ||
        seriesCatalogGenre.value ||
        seriesCatalogContentGenre.value ||
        seriesCatalogYearFrom.value ||
        seriesCatalogYearTo.value ||
        seriesCatalogMarkStatus.value ||
        seriesCatalogFrom.value ||
        seriesCatalogTo.value ||
        seriesCatalogMinEpisodes.value ||
        seriesCatalogMaxEpisodes.value ||
        seriesCatalogMinSeasons.value ||
        seriesCatalogMaxSeasons.value ||
        seriesCatalogImdbRatingFrom.value ||
        seriesCatalogImdbRatingTo.value ||
        seriesCatalogImdbVotesFrom.value ||
        seriesCatalogImdbVotesTo.value ||
        seriesCatalogUserRatingFrom.value ||
        seriesCatalogUserRatingTo.value,
    ),
  );
  const seriesCatalogSortField = ref<SeriesCatalogSortField>("name");
  const seriesCatalogSortDescending = ref(false);
  const seriesCatalogResult = shallowRef<SeriesCatalogResponse | null>(null);
  const seriesRatingPendingKey = ref<string | null>(null);
  const seriesRatingDialogOpen = ref(false);
  const seriesRatingRow = ref<SeriesCatalogRow | null>(null);
  const seriesRatingManualName = ref("");
  const seriesRatingSuggestions = ref<SeriesRatingSuggestion[]>([]);
  const seriesRatingSuggestionsLoading = ref(false);
  const seriesRatingError = ref("");
  const seriesRatingPrefill = ref<SeriesRatingPrefillStatus | null>(null);
  const seriesRatingPrefillStarting = ref(false);
  const seriesRatingPrefillBusy = computed(() =>
    seriesRatingPrefillStarting.value || !!seriesRatingPrefill.value?.running,
  );
  let seriesRatingPrefillTimer: ReturnType<typeof setInterval> | null = null;
  const genrePrefill = ref<GenresPrefillStatus | null>(null);
  let genrePrefillTimer: ReturnType<typeof setInterval> | null = null;
  const seriesGuidePrefill = ref<SeriesGuidePrefillStatus | null>(null);
  let seriesGuidePrefillTimer: ReturnType<typeof setInterval> | null = null;
  const seriesCatalogLoading = ref(false);
  const seriesCatalogError = ref("");
  const seriesCatalogMetadataPresentation = computed(() =>
    metadataIndexPresentation(
      seriesCatalogResult.value?.metadata_index,
      seriesCatalogResult.value?.total_exact,
    ),
  );
  let seriesCatalogSequence = 0;
  let seriesCatalogQueryTimer: ReturnType<typeof setTimeout> | undefined;

  const seriesCatalogPageCount = computed(() =>
    Math.max(1, Math.ceil((seriesCatalogResult.value?.total ?? 0) / seriesCatalogLimit.value)),
  );
  const seriesCatalogPageNumber = computed(
    () => Math.floor(seriesCatalogOffset.value / seriesCatalogLimit.value) + 1,
  );

  function seriesCatalogSortKey(): string {
    return seriesCatalogSortDescending.value
      ? `${seriesCatalogSortField.value}-desc`
      : seriesCatalogSortField.value;
  }

  function seriesCatalogSortIcon(field: SeriesCatalogSortField): string | null {
    if (seriesCatalogSortField.value !== field) return null;
    return seriesCatalogSortDescending.value ? "mdi-arrow-down" : "mdi-arrow-up";
  }

  function sortSeriesCatalog(field: SeriesCatalogSortField): void {
    if (seriesCatalogSortField.value === field) {
      seriesCatalogSortDescending.value = !seriesCatalogSortDescending.value;
    } else {
      seriesCatalogSortField.value = field;
      seriesCatalogSortDescending.value = false;
    }
    void loadSeriesCatalog(true);
  }

  async function loadSeriesCatalog(resetOffset = false): Promise<void> {
    if (resetOffset) seriesCatalogOffset.value = 0;
    const sequence = ++seriesCatalogSequence;
    seriesCatalogLoading.value = true;
    seriesCatalogError.value = "";
    try {
      const yearFrom = seriesCatalogYearFrom.value
        ? Number.parseInt(seriesCatalogYearFrom.value, 10)
        : null;
      const yearTo = seriesCatalogYearTo.value
        ? Number.parseInt(seriesCatalogYearTo.value, 10)
        : null;
      const result = await getLibrarySeries({
        q: trimmed(seriesCatalogQuery.value) || null,
        genre: seriesCatalogGenre.value,
        contentGenre: seriesCatalogContentGenre.value,
        yearFrom: yearFrom !== null && Number.isFinite(yearFrom) ? yearFrom : null,
        yearTo: yearTo !== null && Number.isFinite(yearTo) ? yearTo : null,
        markStatus: seriesCatalogMarkStatus.value,
        fromDate: seriesCatalogFrom.value || null,
        toDate: seriesCatalogTo.value || null,
        minEpisodes: seriesCatalogMinEpisodes.value
          ? Number.parseInt(seriesCatalogMinEpisodes.value, 10)
          : null,
        maxEpisodes: seriesCatalogMaxEpisodes.value
          ? Number.parseInt(seriesCatalogMaxEpisodes.value, 10)
          : null,
        minSeasons: seriesCatalogMinSeasons.value
          ? Number.parseInt(seriesCatalogMinSeasons.value, 10)
          : null,
        maxSeasons: seriesCatalogMaxSeasons.value
          ? Number.parseInt(seriesCatalogMaxSeasons.value, 10)
          : null,
        imdbRatingFrom: seriesCatalogImdbRatingFrom.value
          ? Number.parseFloat(seriesCatalogImdbRatingFrom.value)
          : null,
        imdbRatingTo: seriesCatalogImdbRatingTo.value
          ? Number.parseFloat(seriesCatalogImdbRatingTo.value)
          : null,
        imdbVotesFrom: seriesCatalogImdbVotesFrom.value ? Number(seriesCatalogImdbVotesFrom.value) : null,
        imdbVotesTo: seriesCatalogImdbVotesTo.value ? Number(seriesCatalogImdbVotesTo.value) : null,
        userRatingFrom: seriesCatalogUserRatingFrom.value
          ? Number.parseFloat(seriesCatalogUserRatingFrom.value)
          : null,
        userRatingTo: seriesCatalogUserRatingTo.value
          ? Number.parseFloat(seriesCatalogUserRatingTo.value)
          : null,
        sort: seriesCatalogSortKey(),
        limit: seriesCatalogLimit.value,
        offset: seriesCatalogOffset.value,
      });
      if (sequence !== seriesCatalogSequence) return;
      seriesCatalogResult.value = result;
    } catch (error) {
      if (sequence !== seriesCatalogSequence) return;
      seriesCatalogError.value = errorMessage(error);
    } finally {
      if (sequence === seriesCatalogSequence) seriesCatalogLoading.value = false;
    }
  }

  function applySeriesRatingResult(result: SeriesRatingResponse): void {
    const current = seriesCatalogResult.value;
    if (!current) return;
    seriesCatalogResult.value = {
      ...current,
      series: current.series.map((entry) =>
        entry.key === result.key
          ? {
              ...entry,
              imdb_rating: result.imdb_rating,
              imdb_votes: result.imdb_votes,
              imdb_id: result.imdb_id,
            }
          : entry,
      ),
    };
  }

  function openSeriesRatingDialog(row: SeriesCatalogRow): void {
    seriesRatingRow.value = row;
    seriesRatingManualName.value = row.name;
    seriesRatingSuggestions.value = [];
    seriesRatingError.value = "";
    seriesRatingDialogOpen.value = true;
  }

  async function fetchSelectedSeriesRating(row: SeriesCatalogRow): Promise<void> {
    if (seriesRatingPendingKey.value === row.key) return;
    seriesRatingPendingKey.value = row.key;
    seriesCatalogError.value = "";
    try {
      const result = await fetchSeriesRating(row.key, row.name);
      applySeriesRatingResult(result);
    } catch (error) {
      if (error instanceof HttpRequestError && error.status === 404) {
        openSeriesRatingDialog(row);
      } else {
        seriesCatalogError.value = errorMessage(error);
      }
    } finally {
      seriesRatingPendingKey.value = null;
    }
  }

  function stopSeriesRatingPrefillPolling(): void {
    if (seriesRatingPrefillTimer !== null) {
      clearInterval(seriesRatingPrefillTimer);
      seriesRatingPrefillTimer = null;
    }
  }

  function emptyPrefillStatus(): SeriesRatingPrefillStatus {
    return {
      running: false,
      total: 0,
      done: 0,
      found: 0,
      failed: 0,
      current: null,
      started_at: null,
      finished_at: null,
      error: null,
    };
  }

  async function pollSeriesRatingPrefill(): Promise<void> {
    try {
      const status = await getSeriesRatingsPrefill();
      seriesRatingPrefill.value = status;
      if (!status.running) {
        stopSeriesRatingPrefillPolling();
        void loadSeriesCatalog();
      }
    } catch (error) {
      // A dead poll must not leave the button disabled on "Prefilling…"
      // forever: the state says the run ended, the alert says why.
      seriesRatingPrefill.value = {
        ...(seriesRatingPrefill.value ?? emptyPrefillStatus()),
        running: false,
      };
      seriesCatalogError.value = errorMessage(error);
      stopSeriesRatingPrefillPolling();
    }
  }

  function stopGenrePrefillPolling(): void {
    if (genrePrefillTimer !== null) {
      clearInterval(genrePrefillTimer);
      genrePrefillTimer = null;
    }
  }

  async function pollGenrePrefill(): Promise<void> {
    try {
      const status = await getGenresPrefill();
      genrePrefill.value = status;
      if (!status.running) {
        stopGenrePrefillPolling();
        void loadLibrary();
        await loadSeriesCatalog();
        if (status.error) seriesCatalogError.value = tServer(status.error);
      }
    } catch (error) {
      genrePrefill.value = {
        ...(genrePrefill.value ?? emptyPrefillStatus()),
        running: false,
      } as GenresPrefillStatus;
      seriesCatalogError.value = errorMessage(error);
      stopGenrePrefillPolling();
    }
  }

  async function startGenrePrefill(): Promise<void> {
    if (genrePrefill.value?.running) return;
    seriesCatalogError.value = "";
    try {
      genrePrefill.value = await startGenresPrefill();
      stopGenrePrefillPolling();
      genrePrefillTimer = setInterval(() => void pollGenrePrefill(), 5000);
    } catch (error) {
      seriesCatalogError.value = errorMessage(error);
    }
  }

  function stopSeriesGuidePrefillPolling(): void {
    if (seriesGuidePrefillTimer !== null) {
      clearInterval(seriesGuidePrefillTimer);
      seriesGuidePrefillTimer = null;
    }
  }

  async function pollSeriesGuidePrefill(): Promise<void> {
    try {
      const status = await getSeriesGuidesPrefill();
      seriesGuidePrefill.value = status;
      if (!status.running) {
        stopSeriesGuidePrefillPolling();
        void loadSeriesCatalog();
      }
    } catch (error) {
      seriesGuidePrefill.value = {
        ...(seriesGuidePrefill.value ?? emptyPrefillStatus()),
        running: false,
      };
      seriesCatalogError.value = errorMessage(error);
      stopSeriesGuidePrefillPolling();
    }
  }

  async function startSeriesGuidePrefill(): Promise<void> {
    if (seriesGuidePrefill.value?.running) return;
    seriesCatalogError.value = "";
    try {
      seriesGuidePrefill.value = await startSeriesGuidesPrefill();
      stopSeriesGuidePrefillPolling();
      seriesGuidePrefillTimer = setInterval(() => void pollSeriesGuidePrefill(), 5000);
    } catch (error) {
      seriesCatalogError.value = errorMessage(error);
    }
  }

  async function startSeriesRatingPrefill(votesOnly = false): Promise<void> {
    if (seriesRatingPrefillBusy.value) return;
    seriesRatingPrefillStarting.value = true;
    seriesCatalogError.value = "";
    try {
      seriesRatingPrefill.value = await startSeriesRatingsPrefill(votesOnly);
      stopSeriesRatingPrefillPolling();
      if (seriesRatingPrefill.value.running) {
        seriesRatingPrefillTimer = setInterval(() => void pollSeriesRatingPrefill(), 5000);
      } else {
        void loadSeriesCatalog();
      }
    } catch (error) {
      seriesCatalogError.value = errorMessage(error);
    } finally {
      seriesRatingPrefillStarting.value = false;
    }
  }

  async function loadSeriesRatingSuggestions(): Promise<void> {
    const row = seriesRatingRow.value;
    if (!row || seriesRatingSuggestionsLoading.value) return;
    seriesRatingSuggestionsLoading.value = true;
    seriesRatingError.value = "";
    try {
      const result = await getSeriesRatingSuggestions(row.name);
      seriesRatingSuggestions.value = result.suggestions;
      if (!result.suggestions.length) {
        seriesRatingError.value = t("No title suggestions found — enter the IMDb title manually.");
      }
    } catch (error) {
      seriesRatingError.value = errorMessage(error);
    } finally {
      seriesRatingSuggestionsLoading.value = false;
    }
  }

  async function fetchSeriesRatingManually(suggestion?: SeriesRatingSuggestion): Promise<void> {
    const row = seriesRatingRow.value;
    if (!row || seriesRatingPendingKey.value) return;
    const queryName = suggestion
      ? suggestion.query
      : seriesRatingManualName.value.trim();
    if (!suggestion?.imdb_id && !queryName) {
      seriesRatingError.value = t("Enter a title to search on IMDb.");
      return;
    }
    seriesRatingPendingKey.value = row.key;
    seriesRatingError.value = "";
    try {
      const result = await fetchSeriesRating(
        row.key,
        row.name,
        suggestion?.imdb_id ? undefined : queryName,
        suggestion?.imdb_id ?? undefined,
      );
      applySeriesRatingResult(result);
      seriesRatingDialogOpen.value = false;
    } catch (error) {
      seriesRatingError.value = errorMessage(error);
    } finally {
      seriesRatingPendingKey.value = null;
    }
  }

  function onSeriesCatalogFilterChange(): void {
    void loadSeriesCatalog(true);
  }

  function onSeriesCatalogQuery(): void {
    if (seriesCatalogQueryTimer) clearTimeout(seriesCatalogQueryTimer);
    seriesCatalogQueryTimer = setTimeout(() => {
      void loadSeriesCatalog(true);
    }, TYPING_PAUSE_MS);
  }

  function clearSeriesCatalogFilters(): void {
    seriesCatalogQuery.value = "";
    seriesCatalogGenre.value = null;
    seriesCatalogContentGenre.value = null;
    seriesCatalogYearFrom.value = "";
    seriesCatalogYearTo.value = "";
    seriesCatalogMarkStatus.value = null;
    seriesCatalogFrom.value = "";
    seriesCatalogTo.value = "";
    seriesCatalogMinEpisodes.value = "";
    seriesCatalogMaxEpisodes.value = "";
    seriesCatalogMinSeasons.value = "";
    seriesCatalogMaxSeasons.value = "";
    seriesCatalogImdbRatingFrom.value = "";
    seriesCatalogImdbRatingTo.value = "";
    seriesCatalogImdbVotesFrom.value = "";
    seriesCatalogImdbVotesTo.value = "";
    seriesCatalogUserRatingFrom.value = "";
    seriesCatalogUserRatingTo.value = "";
    void loadSeriesCatalog(true);
  }

  function seriesCatalogPage(step: number): void {
    const total = seriesCatalogResult.value?.total ?? 0;
    const next = seriesCatalogOffset.value + step * seriesCatalogLimit.value;
    seriesCatalogOffset.value = Math.max(0, Math.min(next, Math.max(0, total - 1)));
    void loadSeriesCatalog();
  }

  function openLibraryWith(preset: LibraryPreset, autoRescan = true): void {
    clearTimeout(librarySuggestTimer);
    librarySuggestSequence += 1;
    librarySection.value = "all";
    libraryQuery.value = preset.query;
    libraryFrom.value = preset.from;
    libraryTo.value = preset.to;
    libraryGenre.value = preset.genre;
    libraryContentGenre.value = preset.contentGenre;
    libraryProgramType.value = preset.programType;
    libraryResolution.value = preset.resolution;
    libraryAudio.value = preset.audio;
    libraryStatus.value = preset.logStatus;
    libraryMarkStatus.value = preset.markStatus;
    libraryMinMinutes.value = preset.minMinutes;
    libraryMaxMinutes.value = preset.maxMinutes;
    libraryYearFrom.value = preset.yearFrom;
    libraryYearTo.value = preset.yearTo;
    libraryMinRating.value = preset.minRating;
    libraryMaxRating.value = preset.maxRating;
    libraryMinVotes.value = preset.minVotes ?? "";
    libraryMaxVotes.value = preset.maxVotes ?? "";
    libraryMinOwnRating.value = preset.minOwnRating;
    libraryMaxOwnRating.value = preset.maxOwnRating;
    libraryMinTmdbRating.value = preset.minTmdbRating;
    libraryMaxTmdbRating.value = preset.maxTmdbRating;
    libraryOffset.value = 0;
    suppressSortWatch = true;
    librarySortField.value = preset.sortField;
    librarySortDescending.value = preset.sortDescending;
    suppressSortWatch = false;
    void loadLibrary(true, autoRescan);
  }

  function openSeriesWith(preset: SeriesPreset): void {
    clearTimeout(seriesCatalogQueryTimer);
    librarySection.value = "series";
    seriesCatalogQuery.value = preset.query;
    seriesCatalogGenre.value = preset.genre ?? null;
    seriesCatalogContentGenre.value = preset.contentGenre ?? null;
    seriesCatalogYearFrom.value = preset.yearFrom ?? "";
    seriesCatalogYearTo.value = preset.yearTo ?? "";
    seriesCatalogMarkStatus.value = preset.markStatus ?? null;
    seriesCatalogFrom.value = preset.from ?? "";
    seriesCatalogTo.value = preset.to ?? "";
    seriesCatalogMinEpisodes.value = preset.minEpisodes;
    seriesCatalogMaxEpisodes.value = preset.maxEpisodes;
    seriesCatalogMinSeasons.value = preset.minSeasons;
    seriesCatalogMaxSeasons.value = preset.maxSeasons;
    seriesCatalogImdbRatingFrom.value = preset.minRating ?? "";
    seriesCatalogImdbRatingTo.value = preset.maxRating ?? "";
    seriesCatalogImdbVotesFrom.value = preset.minVotes ?? "";
    seriesCatalogImdbVotesTo.value = preset.maxVotes ?? "";
    seriesCatalogUserRatingFrom.value = preset.minOwnRating ?? "";
    seriesCatalogUserRatingTo.value = preset.maxOwnRating ?? "";
    seriesCatalogOffset.value = 0;
    if (preset.sortField) {
      seriesCatalogSortField.value = preset.sortField;
      seriesCatalogSortDescending.value = preset.sortDescending;
    }
    void loadSeriesCatalog(true);
  }

  function openSeriesEpisodes(name: string): void {
    seriesName.value = name;
    librarySection.value = "series-episodes";
    void onLoadSeries();
  }

  // --- Series episodes tab ("series-episodes") ---
  const seriesName = ref("");
  const seriesResult = shallowRef<SeriesResponse | null>(null);
  const seriesLoading = ref(false);
  const seriesError = ref("");
  const seriesLimit = ref(100);
  const seriesOffset = ref(0);
  /** The page size actually used: a cleared or absurd field cannot break the paging math. */
  const clampedSeriesLimit = computed(() => {
    const parsed = Math.floor(Number(seriesLimit.value));
    if (!Number.isFinite(parsed) || parsed < 1) return 100;
    return Math.min(500, parsed);
  });
  const seriesPageNumber = computed(
    () => Math.floor(seriesOffset.value / clampedSeriesLimit.value) + 1,
  );
  const seriesPageCount = computed(() => {
    const total = seriesResult.value?.library_count ?? 0;
    return Math.max(1, Math.ceil(total / clampedSeriesLimit.value));
  });
  const seriesNameSuggestions = ref<string[]>([]);
  let seriesGuidePolls = 0;
  let seriesGuideRetryTimer: number | null = null;
  let seriesSuggestTimer: ReturnType<typeof setTimeout> | undefined;

  let seriesSuggestSequence = 0;

  function refreshSeriesSuggestions(value: string): void {
    clearTimeout(seriesSuggestTimer);
    const needle = (value ?? "").trim();
    if (needle.length < 2) {
      seriesSuggestSequence += 1; // an in-flight answer may not land now
      seriesNameSuggestions.value = [];
      return;
    }
    seriesSuggestTimer = setTimeout(() => {
      const sequence = ++seriesSuggestSequence;
      void getLibrarySuggestions(needle, 10)
        .then((result) => {
          if (sequence !== seriesSuggestSequence) return;
          seriesNameSuggestions.value = result.series?.length
            ? result.series
            : seriesHeads(result.titles ?? []);
        })
        .catch(() => {
          if (sequence !== seriesSuggestSequence) return;
          seriesNameSuggestions.value = [];
        });
    }, TYPING_PAUSE_MS);
  }

  async function onLoadSeries(resetOffset = true): Promise<void> {
    const name = trimmed(seriesName.value);
    if (!name) return;
    if (resetOffset) {
      seriesOffset.value = 0;
      seriesGuidePolls = 0;
    }
    seriesLoading.value = true;
    seriesError.value = "";
    try {
      const result = await getSeriesEpisodes(
        name,
        clampedSeriesLimit.value,
        seriesOffset.value,
      );
      seriesResult.value = result;
      if (typeof result.series === "string" && result.series.trim()) {
        seriesName.value = result.series;
      }
      // The guide is fetched on first view. Poll a few times so the columns
      // fill by themselves instead of asking the operator to reload.
      if (result.guide_pending && seriesGuidePolls < 5) {
        seriesGuidePolls += 1;
        if (seriesGuideRetryTimer !== null) window.clearTimeout(seriesGuideRetryTimer);
        seriesGuideRetryTimer = window.setTimeout(() => {
          seriesGuideRetryTimer = null;
          if (trimmed(seriesName.value) === name) void onLoadSeries(false);
        }, 3000);
      }
    } catch (error) {
      seriesResult.value = null;
      seriesError.value = errorMessage(error);
    } finally {
      seriesLoading.value = false;
    }
  }

  function useSuggestion(name: string): void {
    seriesName.value = name;
    void onLoadSeries();
  }

  const seriesGuideRefreshing = ref(false);

  async function onRefreshSeriesGuide(): Promise<void> {
    const name = (seriesName.value || seriesResult.value?.series || "").trim();
    if (!name || seriesGuideRefreshing.value) return;
    seriesGuideRefreshing.value = true;
    seriesError.value = "";
    if (seriesGuideRetryTimer !== null) {
      window.clearTimeout(seriesGuideRetryTimer);
      seriesGuideRetryTimer = null;
    }
    seriesGuidePolls = 0;
    try {
      await refreshSeriesGuide(name);
      await onLoadSeries(false);
    } catch (error) {
      seriesError.value = errorMessage(error);
    } finally {
      seriesGuideRefreshing.value = false;
    }
  }

  // --- Safe media moves & undo (admin only) ---
  const libraryMove = ref<{ sources: string[]; series: boolean; label: string } | null>(null);
  const libraryMoveOpen = ref(false);
  const libraryMoveTargets = ref<string[]>([]);
  const libraryMoveTarget = ref("");
  const libraryMoveLoading = ref(false);
  const libraryMoveSaving = ref(false);
  const libraryMoveError = ref("");
  const libraryUndoAvailable = ref(false);
  const libraryUndoCount = ref(0);
  const libraryUndoBusy = ref(false);
  const libraryUndoError = ref("");

  async function refreshLibraryUndo(): Promise<void> {
    if (deps.isAdmin && !deps.isAdmin()) {
      libraryUndoAvailable.value = false;
      libraryUndoCount.value = 0;
      return;
    }
    try {
      const status = await getLibraryMoveUndo();
      libraryUndoAvailable.value = status.available;
      libraryUndoCount.value = status.count;
    } catch {
      libraryUndoAvailable.value = false;
      libraryUndoCount.value = 0;
    }
  }

  async function openLibraryMove(sources: string[], series: boolean, label: string): Promise<void> {
    if (!sources.length) return;
    if (deps.isAdmin && !deps.isAdmin()) return;
    libraryMove.value = { sources, series, label };
    libraryMoveOpen.value = true;
    libraryMoveLoading.value = true;
    libraryMoveError.value = "";
    try {
      libraryMoveTargets.value = await getLibraryMoveTargets();
      libraryMoveTarget.value = "";
    } catch (error) {
      libraryMoveError.value = errorMessage(error);
    } finally {
      libraryMoveLoading.value = false;
    }
  }

  async function applyLibraryMove(): Promise<void> {
    const move = libraryMove.value;
    if (!move || !libraryMoveTarget.value) return;
    libraryMoveSaving.value = true;
    libraryMoveError.value = "";
    try {
      const result = await moveLibrary(
        move.sources,
        libraryMoveTarget.value,
        move.series,
        move.series ? move.label : undefined,
      );
      await refreshLibraryUndo();
      if (result.errors.length || result.skipped.length) {
        libraryMoveError.value = [
          ...result.errors.map((item) => item.error),
          ...result.skipped.map((item) => item.reason),
        ].join(" · ");
        const movedPaths = new Set(result.moved.map((item) => String(item.path ?? "")));
        libraryMove.value = {
          ...move,
          sources: move.sources.filter((source) => !movedPaths.has(source)),
        };
        if (result.moved.length) {
          await Promise.all([
            deps.refreshGlobalSearch?.(),
            loadLibrary(),
            loadSeriesCatalog(true),
          ]);
          if (move.series) await onLoadSeries(false);
        }
        return;
      }
      libraryMoveOpen.value = false;
      libraryMove.value = null;
      await Promise.all([
        deps.refreshGlobalSearch?.(),
        loadLibrary(),
        loadSeriesCatalog(true),
      ]);
      if (move.series) await onLoadSeries(false);
    } catch (error) {
      libraryMoveError.value = errorMessage(error);
    } finally {
      libraryMoveSaving.value = false;
    }
  }

  async function undoLastLibraryMove(): Promise<void> {
    if (libraryUndoBusy.value) return;
    libraryUndoBusy.value = true;
    libraryUndoError.value = "";
    try {
      await undoLibraryMove();
      libraryUndoAvailable.value = false;
      libraryUndoCount.value = 0;
      await Promise.all([
        deps.refreshGlobalSearch?.(),
        loadLibrary(),
        seriesCatalogResult.value ? loadSeriesCatalog() : Promise.resolve(),
      ]);
      if (seriesResult.value) await onLoadSeries(false);
    } catch (error) {
      libraryUndoError.value = errorMessage(error);
    } finally {
      libraryUndoBusy.value = false;
      await refreshLibraryUndo();
    }
  }

  function patchWorkFields(
    key: string,
    fields: { rating: number | null; status: string | null },
  ): void {
    const patch = <T extends { mark_key?: string }>(rows: T[]): T[] =>
      rows.map((row) => (row.mark_key === key ? { ...row, ...fields } : row));
    const result = libraryResult.value;
    if (result) {
      libraryResult.value = {
        ...result,
        recordings: patch(result.recordings ?? []),
        pending: patch(result.pending ?? []),
      };
    }
    const series = seriesResult.value;
    if (series) {
      seriesResult.value = { ...series, library: patch(series.library ?? []) };
    }
  }

  function dispose(): void {
    stopSeriesRatingPrefillPolling();
    stopGenrePrefillPolling();
    stopSeriesGuidePrefillPolling();
    if (seriesGuideRetryTimer !== null) {
      window.clearTimeout(seriesGuideRetryTimer);
      seriesGuideRetryTimer = null;
    }
    clearInterval(libraryProgressTimer);
    libraryProgressTimer = undefined;
    if (librarySuggestTimer) {
      clearTimeout(librarySuggestTimer);
      librarySuggestTimer = undefined;
    }
    if (seriesSuggestTimer) {
      clearTimeout(seriesSuggestTimer);
      seriesSuggestTimer = undefined;
    }
    if (seriesCatalogQueryTimer) {
      clearTimeout(seriesCatalogQueryTimer);
      seriesCatalogQueryTimer = undefined;
    }
  }

  return {
    librarySection,

    // All library
    libraryQuery,
    libraryGenre,
    libraryContentGenre,
    libraryProgramType,
    libraryResolution,
    libraryAudio,
    libraryStatus,
    libraryMarkStatus,
    libraryFrom,
    libraryTo,
    libraryMinMinutes,
    libraryMaxMinutes,
    libraryYearFrom,
    libraryYearTo,
    libraryMinRating,
    libraryMaxRating,
    libraryMinVotes,
    libraryMaxVotes,
    libraryMinOwnRating,
    libraryMaxOwnRating,
    libraryMinTmdbRating,
    libraryMaxTmdbRating,
    libraryLogStatuses,
    libraryLimit,
    libraryOffset,
    libraryResult,
    libraryMetadataPresentation,
    libraryLoading,
    libraryError,
    libraryRescanning,
    libraryRescanNote,
    librarySortField,
    librarySortDescending,
    visibleLibraryRows,
    librarySortLabel,
    libraryGenres,
    libraryContentGenres,
    libraryContentGenreOptions,
    libraryProgramTypes,
    libraryResolutions,
    libraryAudios,
    libraryYears,
    ownRatingOptions: OWN_RATING_FILTER_OPTIONS,
    ratingOptions: RATING_FILTER_OPTIONS,
    librarySuggestionItems,
    refreshLibrarySuggestions,
    libraryPageCount,
    libraryPageNumber,
    libraryPage,
    loadLibrary,
    ensureLibraryLoaded,
    clearLibraryFilters,
    sortLibraryBy,
    rescanWholeLibrary,
    rescanLibraryRoots,
    rescanLibraryManually,
    hydrateLibraryFromCache,

    // Series catalog
    seriesCatalogQuery,
    seriesCatalogGenre,
    seriesCatalogContentGenre,
    seriesCatalogYearFrom,
    seriesCatalogYearTo,
    seriesCatalogMarkStatus,
    seriesCatalogFrom,
    seriesCatalogTo,
    seriesCatalogMinEpisodes,
    seriesCatalogMaxEpisodes,
    seriesCatalogMinSeasons,
    seriesCatalogImdbRatingFrom,
    seriesCatalogImdbRatingTo,
    seriesCatalogImdbVotesFrom,
    seriesCatalogImdbVotesTo,
    seriesCatalogUserRatingFrom,
    seriesCatalogUserRatingTo,
    seriesCatalogMaxSeasons,
    seriesCatalogLimit,
    seriesCatalogOffset,
    seriesCatalogFilterActive,
    seriesCatalogSortField,
    seriesCatalogSortDescending,
    seriesCatalogResult,
    seriesCatalogLoading,
    seriesCatalogError,
    seriesCatalogMetadataPresentation,
    seriesCatalogPageCount,
    seriesCatalogPageNumber,
    seriesCatalogSortKey,
    seriesCatalogSortIcon,
    sortSeriesCatalog,
    loadSeriesCatalog,
    seriesRatingPendingKey,
    fetchSelectedSeriesRating,
    seriesRatingDialogOpen,
    seriesRatingRow,
    seriesRatingManualName,
    seriesRatingSuggestions,
    seriesRatingSuggestionsLoading,
    seriesRatingError,
    seriesRatingPrefill,
    seriesRatingPrefillBusy,
    genrePrefill,
    seriesGuidePrefill,
    startGenrePrefill,
    startSeriesRatingPrefill,
    startSeriesGuidePrefill,
    openSeriesRatingDialog,
    loadSeriesRatingSuggestions,
    fetchSeriesRatingManually,
    onSeriesCatalogFilterChange,
    onSeriesCatalogQuery,
    clearSeriesCatalogFilters,
    openLibraryWith,
    openSeriesWith,
    seriesCatalogPage,
    openSeriesEpisodes,

    // Series episodes
    seriesName,
    seriesResult,
    seriesLoading,
    seriesError,
    seriesLimit,
    clampedSeriesLimit,
    seriesOffset,
    seriesPageNumber,
    seriesPageCount,
    seriesNameSuggestions,
    refreshSeriesSuggestions,
    onLoadSeries,
    useSuggestion,
    seriesGuideRefreshing,
    onRefreshSeriesGuide,

    // Safe media moves & undo
    libraryMove,
    libraryMoveOpen,
    libraryMoveTargets,
    libraryMoveTarget,
    libraryMoveLoading,
    libraryMoveSaving,
    libraryMoveError,
    libraryUndoAvailable,
    libraryUndoCount,
    libraryUndoBusy,
    libraryUndoError,
    openLibraryMove,
    applyLibraryMove,
    refreshLibraryUndo,
    undoLastLibraryMove,

    patchWorkFields,
    dispose,
  };
}

export type LibraryState = ReturnType<typeof useLibraryState>;
