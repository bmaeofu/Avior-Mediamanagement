import { computed, nextTick, ref, shallowRef, watch } from "vue";
import {
  excludeByName,
  getDecisions,
  includeBroadcasts,
  removeExclusion,
  removeInclude,
} from "../api";
import { t, tn, tServer } from "../i18n";
import { pageWindow } from "../pagination";
import { matchingSuggestions } from "../suggestions";
import { programmeMinutes } from "../timerPolicy";
import type { PlanningPreset } from "../queryJump";
import type { DecisionResult } from "../types";
import {
  decisionKey,
  decisionRuntime,
  errorMessage,
  filterAndCapSuggestions,
  LOCAL_FILTER_DEBOUNCE_MS,
  matchesParsedTerms,
  matchesTypeFilter,
  MAX_SUGGESTIONS,
  parseQuery,
  type ProgrammeTypeFilter,
} from "./formatters";
import type { AppNotifications } from "./useAppNotifications";

export type DecisionSortField = "event" | "channel" | "runtime" | "rule" | "timer" | "reason";

export const DECISION_LIMIT = 200;
export const DECISION_PAGE_SIZES = [50, 100, 200, 500] as const;

export interface UsePlanningStateDeps {
  notifications: AppNotifications;
  loadResource: <T>(key: string, loader: () => Promise<T>, consume: (result: T) => void) => Promise<void>;
  refreshAll: () => Promise<void>;
  loadLog: () => Promise<void>;
}

/**
 * Timer Planning tab state:
 * - Lazy-loaded `decisions` (`shallowRef`), fetched on first visit to the
 *   Planning tab or explicit refresh to avoid a 14 MB boot/poll payload.
 * - Debounced `filterTitle` (180 ms) with `parseQuery()` pre-parsed once per
 *   filter change.
 * - Combobox suggestions capped to <= 50 matching entries to keep dropdowns responsive.
 * - Selection stored as `Set<string>` for O(1) lookups.
 * - Includes & Exclusions CRUD and row-reveal from log deep links.
 */
export function usePlanningState(deps: UsePlanningStateDeps) {
  const { notifications } = deps;

  const planSection = ref<"decisions" | "includes" | "exclusions">("decisions");

  // Lazy-loaded decisions
  const decisions = shallowRef<DecisionResult[]>([]);
  const decisionsLoaded = ref(false);
  const decisionsLoading = ref(false);

  async function loadDecisions(): Promise<void> {
    if (decisionsLoading.value) return;
    decisionsLoading.value = true;
    try {
      await deps.loadResource("decisions", getDecisions, (value) => {
        decisions.value = value;
        decisionsLoaded.value = true;
      });
    } finally {
      decisionsLoading.value = false;
    }
  }

  function ensureDecisionsLoaded(): void {
    if (!decisionsLoaded.value && !decisionsLoading.value) {
      void loadDecisions();
    }
  }

  // Filters
  const typeOptions = computed(() => [
    { title: t("All types"), value: "all" },
    { title: t("Spielfilm"), value: "spielfilm" },
    { title: t("Series only"), value: "series" },
    { title: t("Films only"), value: "films" },
  ]);

  function openWithPreset(preset: PlanningPreset): void {
    filterTitle.value = preset.title;
    debouncedFilterTitle.value = preset.title;
    filterFrom.value = preset.from;
    filterTo.value = preset.to;
    filterMinMinutes.value = preset.minMinutes ?? "";
    filterMaxMinutes.value = preset.maxMinutes ?? "";
    filterChannel.value = preset.channel;
    filterRuleAction.value = preset.ruleAction;
    filterTimerPlan.value = preset.timerPlan;
    decisionTypeFilter.value = preset.type;
    decisionPage.value = 0;
    void loadDecisions();
  }

  const filterChannel = ref<string | null>(null);
  const filterTitle = ref<string>("");
  const debouncedFilterTitle = ref<string>("");
  const filterFrom = ref<string>("");
  const filterTo = ref<string>("");
  const filterMinMinutes = ref<string>("");
  const filterMaxMinutes = ref<string>("");
  const decisionTypeFilter = ref<ProgrammeTypeFilter>("all");
  const filterRuleAction = ref<string>("all");
  const filterTimerPlan = ref<string>("all");

  let filterTitleTimer: ReturnType<typeof setTimeout> | undefined;
  watch(filterTitle, (next) => {
    if (filterTitleTimer) clearTimeout(filterTitleTimer);
    if (!next.trim()) {
      debouncedFilterTitle.value = "";
      return;
    }
    filterTitleTimer = setTimeout(() => {
      debouncedFilterTitle.value = next;
    }, LOCAL_FILTER_DEBOUNCE_MS);
  });

  // Pre-parse the search query ONCE per debounced change
  const parsedTitleTerms = computed(() => parseQuery(debouncedFilterTitle.value.trim()));

  const ruleActionOptions = computed(() => [
    { title: t("Any decision"), value: "all" },
    ...[...new Set(decisions.value.map((item) => item.action))].sort().map((value) => ({
      title: tServer(value),
      value,
    })),
  ]);

  const timerPlanOptions = computed(() => [
    { title: t("Any plan"), value: "all" },
    ...[...new Set(decisions.value.map((item) => item.timer_action))].sort().map((value) => ({
      title: tServer(value),
      value,
    })),
  ]);

  const decisionChannels = computed(() =>
    [...new Set(decisions.value.map((item) => item.event.channel_name || item.event.channel_id))].sort(),
  );

  // Full unique sorted pool (recomputed only when `decisions` array changes)
  const allDecisionSearchCandidates = computed(() => {
    const values = new Set<string>();
    for (const item of decisions.value) {
      if (item.event.title) values.add(item.event.title);
      if (item.event.subtitle) values.add(item.event.subtitle);
    }
    return [...values].sort();
  });

  // Suggest only while the operator types (not when clicking into a filled field).
  const decisionTyping = ref(false);
  const decisionSearchSuggestions = computed(() =>
    decisionTyping.value
      ? matchingSuggestions(allDecisionSearchCandidates.value, filterTitle.value ?? "", MAX_SUGGESTIONS)
      : [],
  );
  function onDecisionText(value: unknown): void {
    decisionTyping.value =
      typeof value !== "string" || !allDecisionSearchCandidates.value.includes(value);
  }

  // Capped to <= 50 matching entries so Vuetify combobox never freezes
  const decisionSearchValues = computed(() =>
    filterAndCapSuggestions(allDecisionSearchCandidates.value, filterTitle.value, MAX_SUGGESTIONS),
  );

  const filteredDecisions = computed(() => {
    const channel = filterChannel.value;
    const terms = parsedTitleTerms.value;
    const hasTerms = terms.length > 0;
    const from = filterFrom.value;
    const to = filterTo.value;
    const minStr = filterMinMinutes.value.trim();
    const maxStr = filterMaxMinutes.value.trim();
    const minNum = minStr ? Number(minStr) : null;
    const maxNum = maxStr ? Number(maxStr) : null;
    const typeFilter = decisionTypeFilter.value;
    const ruleFilter = filterRuleAction.value;
    const planFilter = filterTimerPlan.value;

    return decisions.value.filter((item) => {
      const day = (item.event.start || "").slice(0, 10);
      if (!matchesTypeFilter(item.is_series, typeFilter, item.is_spielfilm === true)) return false;
      if (ruleFilter !== "all" && item.action !== ruleFilter) return false;
      if (planFilter !== "all" && item.timer_action !== planFilter) return false;
      if (channel && (item.event.channel_name || item.event.channel_id) !== channel) return false;
      if (hasTerms) {
        const haystack = `${item.event.title} ${item.event.subtitle ?? ""}`.replace(/\s+/g, " ");
        if (!matchesParsedTerms(haystack, terms)) return false;
      }
      if (from && day < from) return false;
      if (to && day > to) return false;
      if (minNum !== null || maxNum !== null) {
        const minutes = programmeMinutes(item.event.start, item.event.stop);
        if (minutes === null) return false;
        if (minNum !== null && minutes < minNum) return false;
        if (maxNum !== null && minutes > maxNum) return false;
      }
      return true;
    });
  });

  // Sorting & pagination
  const decisionSortField = ref<DecisionSortField | null>(null);
  const decisionSortDescending = ref(false);
  const decisionLimit = ref(DECISION_LIMIT);
  const decisionPage = ref(0);

  function decisionSortValue(item: DecisionResult, field: DecisionSortField): string | number {
    switch (field) {
      case "channel":
        return (item.event.channel_name || item.event.channel_id || "").toLowerCase();
      case "runtime":
        return programmeMinutes(item.event.start, item.event.stop) ?? -1;
      case "rule":
        return (item.action || "").toLowerCase();
      case "timer":
        return (item.timer_action || "").toLowerCase();
      case "reason":
        return (item.reason || "").toLowerCase();
      default:
        return (item.event.title || "").toLowerCase();
    }
  }

  function sortDecisionsBy(field: DecisionSortField): void {
    if (decisionSortField.value === field) {
      decisionSortDescending.value = !decisionSortDescending.value;
      return;
    }
    decisionSortField.value = field;
    decisionSortDescending.value = false;
  }

  const sortedDecisions = computed(() => {
    const rows = [...filteredDecisions.value];
    const field = decisionSortField.value;
    if (!field) return rows;
    const factor = decisionSortDescending.value ? -1 : 1;
    return rows.sort((left, right) => {
      const a = decisionSortValue(left, field);
      const b = decisionSortValue(right, field);
      return a < b ? -factor : a > b ? factor : 0;
    });
  });

  const decisionWindow = computed(() =>
    pageWindow(sortedDecisions.value, decisionPage.value, decisionLimit.value),
  );
  const visibleDecisions = computed(() => decisionWindow.value.rows);
  const decisionPageCount = computed(() => decisionWindow.value.pageCount);

  watch([filteredDecisions, decisionLimit], () => {
    decisionPage.value = 0;
  });

  function moveDecisionPage(step: number): void {
    decisionPage.value = decisionWindow.value.pageIndex + step;
  }

  // Focus & reveal from log deep link
  const decisionFocus = ref<string | null>(null);
  let decisionFocusTimer: ReturnType<typeof setTimeout> | undefined;

  async function revealDecisionRow(): Promise<void> {
    const key = decisionFocus.value;
    if (!key) return;
    ensureDecisionsLoaded();
    await nextTick();
    let targetIndex = sortedDecisions.value.findIndex((item) => decisionKey(item) === key);
    if (targetIndex < 0) {
      const target = decisions.value.find((item) => decisionKey(item) === key);
      if (target && filterTitle.value !== target.event.title) {
        filterTitle.value = target.event.title;
        debouncedFilterTitle.value = target.event.title;
        await nextTick();
      }
      targetIndex = sortedDecisions.value.findIndex((item) => decisionKey(item) === key);
    }
    if (targetIndex >= 0) {
      decisionPage.value = Math.floor(targetIndex / decisionLimit.value);
      await nextTick();
    }
    if (typeof document === "undefined") return;
    const deadline = Date.now() + 4000;
    const look = () => {
      const row = document.querySelector(`[data-decision="${key}"]`);
      if (row) {
        row.scrollIntoView({ block: "center", behavior: "smooth" });
        row.classList.add("revealed");
        decisionFocus.value = null;
        return;
      }
      if (Date.now() < deadline) decisionFocusTimer = setTimeout(look, 80);
    };
    look();
  }

  watch(visibleDecisions, () => {
    if (decisionFocus.value) void revealDecisionRow();
  });

  // Selection stored as Set<string> for O(1) membership checks
  const selectedDecisionKeys = shallowRef<Set<string>>(new Set());

  const includableKeySet = computed(() => {
    const set = new Set<string>();
    for (const item of filteredDecisions.value) {
      if (item.movie_key) set.add(item.movie_key);
    }
    return set;
  });

  const includableKeys = computed(() => [...includableKeySet.value]);

  const selectedIncludable = computed(() => {
    const visible = includableKeySet.value;
    const result: string[] = [];
    for (const key of selectedDecisionKeys.value) {
      if (visible.has(key)) result.push(key);
    }
    return result;
  });

  function isDecisionSelected(key: string | null | undefined): boolean {
    return !!key && selectedDecisionKeys.value.has(key);
  }

  function toggleDecision(key: string | null): void {
    if (!key) return;
    const next = new Set(selectedDecisionKeys.value);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    selectedDecisionKeys.value = next;
  }

  function clearDecisionSelection(): void {
    if (selectedDecisionKeys.value.size > 0) {
      selectedDecisionKeys.value = new Set();
    }
  }

  // Includes & Exclusions CRUD
  const includeNotice = ref("");
  const includeError = ref("");
  const exclusionNotice = ref("");
  const exclusionError = ref("");
  const newExclusionName = ref("");
  const addingExclusion = ref(false);

  const listRemoval = ref<{ kind: "include" | "exclude"; key: string; label: string } | null>(null);
  const removingFromList = ref(false);

  function askRemoveFromList(
    kind: "include" | "exclude",
    key: string | null | undefined,
    label: string,
  ): void {
    if (!key) return;
    listRemoval.value = { kind, key, label };
  }

  async function removeListEntry(): Promise<void> {
    const removal = listRemoval.value;
    if (!removal) return;
    removingFromList.value = true;
    try {
      if (removal.kind === "include") await removeInclude(removal.key);
      else await removeExclusion(removal.key);
      listRemoval.value = null;
      notifications.confirmAction(
        removal.kind === "include"
          ? t("Removed from the include list: {label}", { label: removal.label })
          : t("Removed from the exclude list: {label}", { label: removal.label }),
      );
      await deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
      void deps.loadLog();
    } catch (error) {
      notifications.confirmAction(errorMessage(error), true);
    } finally {
      removingFromList.value = false;
    }
  }

  async function onIncludeBroadcast(item: DecisionResult): Promise<void> {
    if (!item.movie_key) return;
    includeError.value = "";
    includeNotice.value = "";
    try {
      await includeBroadcasts([{ key: item.movie_key, label: item.event.title }]);
      notifications.confirmAction(
        t('"{title}" is on the include list; the next scheduled cycle records it.', {
          title: item.event.title,
        }),
      );
      void deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
    } catch (error) {
      notifications.confirmAction(
        t("Include failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    }
  }

  async function onExcludeBroadcast(item: DecisionResult): Promise<void> {
    const title = item.event.title;
    if (!title) return;
    try {
      const result = await excludeByName(title);
      notifications.confirmAction(
        t('"{label}" is excluded; the next scheduled cycle applies it.', {
          label: result.label,
        }),
      );
      void deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
    } catch (error) {
      notifications.confirmAction(
        t("Exclude failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    }
  }

  async function onIncludeSelected(): Promise<void> {
    includeError.value = "";
    includeNotice.value = "";
    const keys = selectedIncludable.value;
    if (!keys.length) return;
    const byKey = new Map<string, string>();
    for (const item of decisions.value) {
      if (item.movie_key && !byKey.has(item.movie_key)) {
        byKey.set(item.movie_key, item.event.title);
      }
    }
    const items = keys.map((key) => ({ key, label: byKey.get(key) ?? key }));
    try {
      const result = await includeBroadcasts(items);
      clearDecisionSelection();
      notifications.confirmAction(
        tn(
          result.added,
          "{count} broadcast added to the include list; the next scheduled cycle records it.",
          "{count} broadcasts added to the include list; the next scheduled cycle records them.",
        ),
      );
      void deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
    } catch (error) {
      notifications.confirmAction(
        t("Include failed: {error}", { error: tServer(errorMessage(error)) }),
        true,
      );
    }
  }

  async function onRemoveInclude(key: string): Promise<void> {
    includeError.value = "";
    includeNotice.value = "";
    try {
      await removeInclude(key);
      await deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
      includeNotice.value = t('Include "{key}" removed.', { key });
    } catch (error) {
      includeError.value = errorMessage(error);
    }
  }

  async function onAddExclusionByName(): Promise<void> {
    const name = newExclusionName.value.trim();
    if (!name) return;
    addingExclusion.value = true;
    exclusionError.value = "";
    exclusionNotice.value = "";
    try {
      const result = await excludeByName(name);
      newExclusionName.value = "";
      notifications.confirmAction(
        t('"{label}" is excluded; the next scheduled cycle applies it.', {
          label: result.label,
        }),
      );
      void deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
    } catch (error) {
      const msg = errorMessage(error);
      notifications.confirmAction(t("Exclude failed: {error}", { error: tServer(msg) }), true);
      exclusionError.value = msg;
    } finally {
      addingExclusion.value = false;
    }
  }

  async function onRemoveExclusion(key: string): Promise<void> {
    exclusionError.value = "";
    exclusionNotice.value = "";
    try {
      await removeExclusion(key);
      await deps.refreshAll();
      if (decisionsLoaded.value) void loadDecisions();
      exclusionNotice.value = t('Exclusion "{key}" removed. The series may be scheduled again.', {
        key,
      });
    } catch (error) {
      exclusionError.value = errorMessage(error);
    }
  }

  function clearDecisionFilters(): void {
    filterChannel.value = null;
    filterTitle.value = "";
    debouncedFilterTitle.value = "";
    filterFrom.value = "";
    filterTo.value = "";
    filterMinMinutes.value = "";
    filterMaxMinutes.value = "";
    decisionTypeFilter.value = "all";
    filterRuleAction.value = "all";
    filterTimerPlan.value = "all";
  }

  function dispose(): void {
    if (filterTitleTimer) {
      clearTimeout(filterTitleTimer);
      filterTitleTimer = undefined;
    }
    if (decisionFocusTimer) {
      clearTimeout(decisionFocusTimer);
      decisionFocusTimer = undefined;
    }
  }

  return {
    planSection,
    decisions,
    decisionsLoaded,
    decisionsLoading,
    loadDecisions,
    ensureDecisionsLoaded,

    // Filters
    openWithPreset,
    typeOptions,
    filterChannel,
    filterTitle,
    debouncedFilterTitle,
    filterFrom,
    filterTo,
    filterMinMinutes,
    filterMaxMinutes,
    decisionTypeFilter,
    filterRuleAction,
    filterTimerPlan,
    ruleActionOptions,
    timerPlanOptions,
    decisionChannels,
    decisionSearchValues,
    decisionTyping,
    decisionSearchSuggestions,
    onDecisionText,
    clearDecisionFilters,

    // Sorting & pagination
    decisionSortField,
    decisionSortDescending,
    decisionLimit,
    decisionPage,
    decisionWindow,
    decisionPageCount,
    moveDecisionPage,
    DECISION_PAGE_SIZES,
    sortDecisionsBy,
    filteredDecisions,
    sortedDecisions,
    visibleDecisions,
    decisionKey,
    decisionRuntime,

    // Focus
    decisionFocus,
    revealDecisionRow,

    // Selection
    selectedDecisionKeys,
    includableKeys,
    selectedIncludable,
    isDecisionSelected,
    toggleDecision,
    clearDecisionSelection,

    // CRUD
    includeNotice,
    includeError,
    exclusionNotice,
    exclusionError,
    newExclusionName,
    addingExclusion,
    listRemoval,
    removingFromList,
    askRemoveFromList,
    removeListEntry,
    onIncludeBroadcast,
    onExcludeBroadcast,
    onIncludeSelected,
    onRemoveInclude,
    onAddExclusionByName,
    onRemoveExclusion,

    dispose,
  };
}

export type PlanningState = ReturnType<typeof usePlanningState>;
