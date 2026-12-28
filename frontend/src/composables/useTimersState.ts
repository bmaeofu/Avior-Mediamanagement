import { computed, ref, shallowRef, watch, type Ref } from "vue";
import {
  deleteDuplicateTimers,
  deleteExternalTimers,
  deleteRedundantExternal,
  excludeTimer,
  getLibrarySuggestions,
  getRedundantExternal,
  purgeUnreportedTimers,
  type RedundantExternal,
} from "../api";
import type { AppConfig } from "../config";
import { locale, t, tServer } from "../i18n";
import {
  emptyTimerFilters,
  groupOpenTimersByMovie,
  hasTimerFilters,
  timerDurationMinutes,
  type TimerFilters,
} from "../timerPolicy";
import type { TimersPreset } from "../queryJump";
import type { TimerRecord, TimerResponse } from "../types";
import {
  errorMessage,
  filterAndCapSuggestions,
  LOCAL_FILTER_DEBOUNCE_MS,
  matchesParsedTerms,
  matchesTypeFilter,
  MAX_SUGGESTIONS,
  parseQuery,
  TYPING_PAUSE_MS,
  type ProgrammeTypeFilter,
  type SearchTerm,
} from "./formatters";
import type { AppNotifications } from "./useAppNotifications";

export type TimerSortField = "programme" | "year" | "audio" | "start" | "channel" | "reason" | "state";

export const TIMER_PAGE_SIZE = 50;
export const CAP_PAGE_SIZE = 50;

export function timerState(timer: TimerRecord): string {
  return t(timer.recording ? "Recording" : timer.open ? "Scheduled" : "Completed");
}

export function sortTimerRows(
  rows: TimerRecord[],
  field: TimerSortField | null,
  descending: boolean,
): TimerRecord[] {
  if (!field) return rows;
  const direction = descending ? -1 : 1;
  const compare = (left: string, right: string) =>
    left.localeCompare(right, locale.value, { sensitivity: "base" }) * direction;
  rows.sort((left, right) => {
    switch (field) {
      case "start":
        return (Date.parse(left.start) - Date.parse(right.start)) * direction;
      case "year":
        return ((left.year ?? -1) - (right.year ?? -1)) * direction;
      case "audio":
        return compare(left.audio ?? "\uffff", right.audio ?? "\uffff");
      case "programme":
        return compare(left.title ?? "", right.title ?? "");
      case "channel":
        return compare(left.channel_name ?? "", right.channel_name ?? "");
      case "reason":
        return compare(tServer(left.reason), tServer(right.reason));
      default:
        return compare(timerState(left), timerState(right));
    }
  });
  return rows;
}

function numberOrNull(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

function matchesTimerFiltersParsed(
  timer: TimerRecord,
  filters: TimerFilters,
  parsedTerms: SearchTerm[],
): boolean {
  const channel = filters.channel?.trim().toLowerCase();
  if (channel && !timer.channel_name.toLowerCase().includes(channel)) return false;

  if (parsedTerms.length) {
    const haystack = `${timer.title} ${timer.subtitle}`.replace(/\s+/g, " ");
    if (!matchesParsedTerms(haystack, parsedTerms)) return false;
  }

  const day = (timer.epg_start || "").slice(0, 10);
  if (filters.from && day < filters.from) return false;
  if (filters.to && day > filters.to) return false;

  const minimum = numberOrNull(filters.minMinutes);
  const maximum = numberOrNull(filters.maxMinutes);
  if (minimum !== null || maximum !== null) {
    const minutes = timerDurationMinutes(timer);
    if (minutes === null) return false;
    if (minimum !== null && minutes < minimum) return false;
    if (maximum !== null && minutes > maximum) return false;
  }

  const yearMinimum = numberOrNull(filters.yearFrom);
  const yearMaximum = numberOrNull(filters.yearTo);
  if (yearMinimum !== null || yearMaximum !== null) {
    const year = timer.year ?? null;
    if (year === null) return false;
    if (yearMinimum !== null && year < yearMinimum) return false;
    if (yearMaximum !== null && year > yearMaximum) return false;
  }

  const reason = filters.reason.trim().toLowerCase();
  if (reason && !(timer.reason || "").toLowerCase().includes(reason)) return false;

  return true;
}

export interface UseTimersStateDeps {
  notifications: AppNotifications;
  config: Ref<AppConfig | null>;
  refreshAll: () => Promise<void>;
  exclusionError?: Ref<string>;
  exclusionNotice?: Ref<string>;
}

/**
 * Timers tab state:
 * - `timers` (`shallowRef<TimerResponse>`)
 * - 180 ms debounced text filter with `parseQuery()` pre-parsed ONCE per change
 * - Capped combobox suggestions (<= 50 items)
 * - Managed / External / Caps / Excluded sub-views + cleanup actions
 */
export function useTimersState(deps: UseTimersStateDeps) {
  const { notifications, config } = deps;

  const timers = shallowRef<TimerResponse>({ managed: [], external: [] });
  const timersAvailable = computed(() => !notifications.apiErrors.value.timers);

  const timerList = ref<"managed" | "external" | "caps" | "excluded">("managed");
  const timerPage = ref(0);
  const capPage = ref(0);

  // Filters
  const timerTypeFilter = ref<ProgrammeTypeFilter>("all");
  const timerChannelFilter = ref<string | null>(null);
  const timerTextFilter = ref<string>("");
  const debouncedTimerText = ref<string>("");
  const timerFrom = ref<string>("");
  const timerTo = ref<string>("");
  const timerMinMinutes = ref<string>("");
  const timerMaxMinutes = ref<string>("");
  const timerReasonFilter = ref<string>("");
  const timerYearFrom = ref<string>("");
  const timerYearTo = ref<string>("");

  let textDebounceTimer: ReturnType<typeof setTimeout> | undefined;
  watch(timerTextFilter, (next) => {
    if (textDebounceTimer) clearTimeout(textDebounceTimer);
    if (!next.trim()) {
      debouncedTimerText.value = "";
      return;
    }
    textDebounceTimer = setTimeout(() => {
      debouncedTimerText.value = next;
    }, LOCAL_FILTER_DEBOUNCE_MS);
  });

  const timerFilters = computed<TimerFilters>(() => ({
    channel: timerChannelFilter.value,
    text: debouncedTimerText.value ?? "",
    from: timerFrom.value ?? "",
    to: timerTo.value ?? "",
    minMinutes: timerMinMinutes.value ?? "",
    maxMinutes: timerMaxMinutes.value ?? "",
    reason: timerReasonFilter.value ?? "",
    yearFrom: timerYearFrom.value ?? "",
    yearTo: timerYearTo.value ?? "",
  }));

  const parsedTimerTerms = computed(() => parseQuery(debouncedTimerText.value.trim()));
  const timerFilterActive = computed(() => hasTimerFilters(timerFilters.value));

  const allTimers = computed(() => [...timers.value.managed, ...timers.value.external]);

  const timerChannels = computed(() =>
    [...new Set(allTimers.value.map((timer) => timer.channel_name).filter(Boolean))].sort(),
  );

  const allTimerTextCandidates = computed(() => {
    const values = new Set<string>();
    for (const timer of allTimers.value) {
      if (timer.title) values.add(timer.title);
      if (timer.subtitle) values.add(timer.subtitle);
    }
    return [...values].sort();
  });

  const timerSeriesSuggestions = ref<string[]>([]);
  let timerSuggestTimer: ReturnType<typeof setTimeout> | undefined;

  function refreshTimerSuggestions(value: string): void {
    if (timerSuggestTimer) clearTimeout(timerSuggestTimer);
    const needle = (value ?? "").trim();
    if (needle.length < 2) {
      timerSeriesSuggestions.value = [];
      return;
    }
    timerSuggestTimer = setTimeout(() => {
      void getLibrarySuggestions(needle, 10)
        .then((result) => {
          timerSeriesSuggestions.value = result.series ?? [];
        })
        .catch(() => {
          timerSeriesSuggestions.value = [];
        });
    }, TYPING_PAUSE_MS);
  }

  // Capped to <= 50 entries total (series suggestions first)
  const timerTextSuggestionItems = computed(() => {
    const series = timerSeriesSuggestions.value;
    const remaining = Math.max(0, MAX_SUGGESTIONS - series.length);
    const local = filterAndCapSuggestions(
      allTimerTextCandidates.value,
      timerTextFilter.value,
      remaining,
    );
    return [...series, ...local];
  });

  const timerReasons = computed(() =>
    [...new Set(allTimers.value.map((timer) => timer.reason).filter(Boolean))].sort(),
  );

  function openWithPreset(preset: TimersPreset): void {
    if (textDebounceTimer) {
      clearTimeout(textDebounceTimer);
      textDebounceTimer = undefined;
    }
    timerList.value = "managed";
    timerChannelFilter.value = preset.channel;
    timerTextFilter.value = preset.title;
    debouncedTimerText.value = preset.title;
    timerFrom.value = preset.from;
    timerTo.value = preset.to;
    timerMinMinutes.value = "";
    timerMaxMinutes.value = "";
    timerReasonFilter.value = "";
    timerYearFrom.value = "";
    timerYearTo.value = "";
    timerTypeFilter.value = preset.type;
    timerPage.value = 0;
    capPage.value = 0;
  }

  function clearTimerFilters(): void {
    timerChannelFilter.value = emptyTimerFilters.channel;
    timerTextFilter.value = emptyTimerFilters.text;
    debouncedTimerText.value = emptyTimerFilters.text;
    timerFrom.value = emptyTimerFilters.from;
    timerTo.value = emptyTimerFilters.to;
    timerMinMinutes.value = emptyTimerFilters.minMinutes;
    timerMaxMinutes.value = emptyTimerFilters.maxMinutes;
    timerReasonFilter.value = emptyTimerFilters.reason;
    timerYearFrom.value = emptyTimerFilters.yearFrom;
    timerYearTo.value = emptyTimerFilters.yearTo;
  }

  const unreportedCount = computed(
    () =>
      timers.value.managed.filter(
        (timer) => !timer.reason_recorded && timer.ownership === "matched",
      ).length,
  );

  const openManagedAll = computed(() =>
    timers.value.managed.filter(
      (timer) =>
        timer.open &&
        matchesTypeFilter(timer.is_series, timerTypeFilter.value, timer.is_spielfilm === true),
    ),
  );

  const openExternalAll = computed(() =>
    timers.value.external.filter(
      (timer) =>
        timer.open &&
        matchesTypeFilter(timer.is_series, timerTypeFilter.value, timer.is_spielfilm === true),
    ),
  );

  const openManaged = computed(() => {
    const filters = timerFilters.value;
    const terms = parsedTimerTerms.value;
    return openManagedAll.value.filter((timer) =>
      matchesTimerFiltersParsed(timer, filters, terms),
    );
  });

  const openExternal = computed(() => {
    const filters = timerFilters.value;
    const terms = parsedTimerTerms.value;
    return openExternalAll.value.filter((timer) =>
      matchesTimerFiltersParsed(timer, filters, terms),
    );
  });

  const timerBaseCount = computed(() =>
    timerList.value === "external" ? openExternalAll.value.length : openManagedAll.value.length,
  );

  const selectedTimers = computed(() =>
    timerList.value === "external" ? openExternal.value : openManaged.value,
  );

  const timerListTitle = computed(() => {
    if (timerList.value === "managed") return t("Application owned");
    if (timerList.value === "external") return t("Read only");
    if (timerList.value === "caps") return t("Per-movie cap and date coverage");
    return t("Excluded series");
  });

  // Sorting & pagination
  const timerSortField = ref<TimerSortField | null>(null);
  const timerSortDescending = ref(false);

  function sortTimers(field: TimerSortField): void {
    if (timerSortField.value === field) {
      timerSortDescending.value = !timerSortDescending.value;
      return;
    }
    timerSortField.value = field;
    timerSortDescending.value = false;
  }

  const selectedTimersSorted = computed(() =>
    sortTimerRows([...selectedTimers.value], timerSortField.value, timerSortDescending.value),
  );

  const timerPageCount = computed(() =>
    Math.max(1, Math.ceil(selectedTimers.value.length / TIMER_PAGE_SIZE)),
  );

  const timerPageRows = computed(() => {
    const start = Math.min(timerPage.value, timerPageCount.value - 1) * TIMER_PAGE_SIZE;
    return selectedTimersSorted.value.slice(start, start + TIMER_PAGE_SIZE);
  });

  const timerPageLabel = computed(() => {
    if (!selectedTimers.value.length) return t("No entries");
    const first = Math.min(timerPage.value, timerPageCount.value - 1) * TIMER_PAGE_SIZE + 1;
    const last = first + timerPageRows.value.length - 1;
    return t("{first}–{last} of {total}", { first, last, total: selectedTimers.value.length });
  });

  // Per-movie cap groups
  const timerGroups = computed(() =>
    groupOpenTimersByMovie(allTimers.value, config.value?.timer.max_open_timers_per_movie ?? null),
  );

  const capPageCount = computed(() =>
    Math.max(1, Math.ceil(timerGroups.value.length / CAP_PAGE_SIZE)),
  );

  watch(capPageCount, (count) => {
    if (capPage.value >= count) capPage.value = count - 1;
  });
  watch(timerList, () => {
    timerPage.value = 0;
    capPage.value = 0;
  });
  watch(timerTypeFilter, () => {
    timerPage.value = 0;
  });
  watch(timerFilters, () => {
    timerPage.value = 0;
  });
  watch(timerPageCount, (count) => {
    if (timerPage.value >= count) timerPage.value = count - 1;
  });

  // Cleanup & exclusion actions
  const confirmPurge = ref(false);
  const purging = ref(false);
  const redundantExternal = shallowRef<RedundantExternal | null>(null);
  const checkingRedundant = ref(false);
  const deletingRedundant = ref(false);
  const deleteRedundantDialog = ref(false);
  const deleteDuplicatesDialog = ref(false);
  const deletingDuplicates = ref(false);
  const deleteExternalDialog = ref(false);
  const deletingExternal = ref(false);

  async function onCheckRedundant(): Promise<void> {
    checkingRedundant.value = true;
    try {
      redundantExternal.value = await getRedundantExternal();
    } catch (error) {
      notifications.confirmAction(
        t("Check failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    } finally {
      checkingRedundant.value = false;
    }
  }

  async function onDeleteDuplicates(): Promise<void> {
    deletingDuplicates.value = true;
    try {
      const result = await deleteDuplicateTimers();
      const failed = result.failed.length
        ? t(", {count} failed", { count: result.failed.length })
        : "";
      notifications.confirmAction(
        t("{count} duplicate timer(s) removed{failed}.", { count: result.deleted, failed }),
      );
      void deps.refreshAll();
    } catch (error) {
      notifications.confirmAction(
        t("Cleanup failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    } finally {
      deletingDuplicates.value = false;
      deleteDuplicatesDialog.value = false;
    }
  }

  async function onDeleteAllExternal(): Promise<void> {
    deleteExternalDialog.value = false;
    deletingExternal.value = true;
    try {
      const result = await deleteExternalTimers(
        openExternalAll.value.map((timer) => timer.timer_id),
      );
      const failed = result.failed.length
        ? t(", {count} refused", { count: result.failed.length })
        : "";
      const missing = result.missing
        ? t(", {count} already gone", { count: result.missing })
        : "";
      notifications.confirmAction(
        t("{deleted} of {requested} external timer(s) deleted{missing}{failed}.", {
          deleted: result.deleted,
          requested: result.requested,
          missing,
          failed,
        }),
      );
      void deps.refreshAll();
    } catch (error) {
      notifications.confirmAction(
        t("Delete failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    } finally {
      deletingExternal.value = false;
    }
  }

  async function onDeleteRedundant(): Promise<void> {
    deleteRedundantDialog.value = false;
    deletingRedundant.value = true;
    try {
      const result = await deleteRedundantExternal();
      const failed = result.failed.length
        ? t(", {count} failed", { count: result.failed.length })
        : "";
      notifications.confirmAction(
        t("{count} redundant external timer(s) deleted{failed}.", {
          count: result.deleted,
          failed,
        }),
      );
      redundantExternal.value = null;
      void deps.refreshAll();
    } catch (error) {
      notifications.confirmAction(
        t("Delete failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    } finally {
      deletingRedundant.value = false;
    }
  }

  async function onExcludeTimer(timer: { timer_id: string }): Promise<void> {
    if (deps.exclusionError) deps.exclusionError.value = "";
    if (deps.exclusionNotice) deps.exclusionNotice.value = "";
    try {
      const result = await excludeTimer(timer.timer_id);
      notifications.confirmAction(
        result.timer_was_managed
          ? t('"{label}" is excluded; the next scheduled cycle removes its timer.', {
              label: result.label,
            })
          : t(
              '"{label}" is excluded. The manual timer stays, because this service never deletes timers it does not own.',
              { label: result.label },
            ),
      );
      void deps.refreshAll();
    } catch (error) {
      const msg = errorMessage(error);
      notifications.confirmAction(t("Exclude failed: {error}", { error: tServer(msg) }), true);
      if (deps.exclusionError) deps.exclusionError.value = msg;
    }
  }

  async function onPurgeUnreported(): Promise<void> {
    purging.value = true;
    if (deps.exclusionError) deps.exclusionError.value = "";
    if (deps.exclusionNotice) deps.exclusionNotice.value = "";
    try {
      const result = await purgeUnreportedTimers();
      confirmPurge.value = false;
      const failed = result.failed
        ? t(", {count} could not be removed", { count: result.failed })
        : "";
      notifications.confirmAction(
        t(
          "{deleted} of {candidates} timer(s) deleted{failed}. The next scheduled cycle recreates the airings that are still wanted.",
          { deleted: result.deleted, candidates: result.candidates, failed },
        ),
        result.failed > 0 || result.deleted < result.candidates,
      );
      void deps.refreshAll();
    } catch (error) {
      const msg = errorMessage(error);
      notifications.confirmAction(t("Cleanup failed: {error}", { error: tServer(msg) }), true);
      if (deps.exclusionError) deps.exclusionError.value = msg;
    } finally {
      purging.value = false;
    }
  }

  function dispose(): void {
    if (textDebounceTimer) {
      clearTimeout(textDebounceTimer);
      textDebounceTimer = undefined;
    }
    if (timerSuggestTimer) {
      clearTimeout(timerSuggestTimer);
      timerSuggestTimer = undefined;
    }
  }

  return {
    timers,
    timersAvailable,
    timerList,
    TIMER_PAGE_SIZE,
    CAP_PAGE_SIZE,
    timerPage,
    capPage,
    timerTypeFilter,
    timerChannelFilter,
    timerTextFilter,
    debouncedTimerText,
    timerFrom,
    timerTo,
    timerMinMinutes,
    timerMaxMinutes,
    timerReasonFilter,
    timerYearFrom,
    timerYearTo,
    timerFilters,
    timerFilterActive,
    allTimers,
    timerChannels,
    timerTextSuggestionItems,
    refreshTimerSuggestions,
    timerReasons,
    openWithPreset,
    clearTimerFilters,
    timerGroups,
    unreportedCount,
    openManagedAll,
    openExternalAll,
    openManaged,
    openExternal,
    timerBaseCount,
    selectedTimers,
    timerListTitle,
    timerSortField,
    timerSortDescending,
    sortTimers,
    sortTimerRows,
    timerState,
    selectedTimersSorted,
    timerPageCount,
    timerPageRows,
    timerPageLabel,
    capPageCount,
    confirmPurge,
    purging,
    redundantExternal,
    checkingRedundant,
    deletingRedundant,
    deleteRedundantDialog,
    deleteDuplicatesDialog,
    deletingDuplicates,
    deleteExternalDialog,
    deletingExternal,
    onCheckRedundant,
    onDeleteDuplicates,
    onDeleteAllExternal,
    onDeleteRedundant,
    onExcludeTimer,
    onPurgeUnreported,
    dispose,
  };
}

export type TimersState = ReturnType<typeof useTimersState>;
