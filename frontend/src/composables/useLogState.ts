import { computed, ref, shallowRef, type Ref } from "vue";
import { clearLog, getLog, removeInclude, type LogEntry } from "../api";
import { t } from "../i18n";
import { errorMessage, logLevelColor } from "./formatters";
import type { AppNotifications } from "./useAppNotifications";

export const LOG_PAGE_SIZE = 50;

export interface UseLogStateDeps {
  notifications: AppNotifications;
  activeTab: Ref<string>;
  planSection: Ref<"decisions" | "includes" | "exclusions">;
  decisionFocus: Ref<string | null>;
  revealDecisionRow: () => Promise<void>;
  refreshAll: () => Promise<void>;
}

/**
 * Application Log tab state: level/area/date/query filters, pagination,
 * deep-link navigation (`openLogTarget`), and inline remediation (`fixLogEntry`).
 */
export function useLogState(deps: UseLogStateDeps) {
  const { notifications } = deps;

  /** Sub-tab of the Log page; kept here so the address can restore it. */
  const logSection = ref<"log" | "models">("log");
  const logEntries = shallowRef<LogEntry[]>([]);
  const logTotal = ref(0);
  const logCounts = ref<Record<string, number>>({ error: 0, warning: 0, info: 0 });
  const logLevel = ref<"error" | "warning" | "info" | null>(null);
  const logArea = ref<string | null>(null);
  const logQuery = ref<string>("");
  const logSince = ref<string>("");
  const logUntil = ref<string>("");
  const logPage = ref(0);
  const logLoading = ref(false);
  const logError = ref("");

  const logPageCount = computed(() => Math.max(1, Math.ceil(logTotal.value / LOG_PAGE_SIZE)));

  const logLevelOptions = computed(() => [
    { title: t("Errors"), value: "error" },
    { title: t("Warnings"), value: "warning" },
    { title: t("Infos"), value: "info" },
  ]);

  const filteredLogEntries = computed(() => {
    const q = logQuery.value.trim().toLowerCase();
    if (!q) return logEntries.value;
    return logEntries.value.filter(
      (entry) =>
        entry.message.toLowerCase().includes(q) ||
        entry.area.toLowerCase().includes(q) ||
        (entry.detail ?? "").toLowerCase().includes(q),
    );
  });

  let logSequence = 0;

  async function loadLog(resetPage = false): Promise<void> {
    if (resetPage) logPage.value = 0;
    const sequence = ++logSequence;
    logLoading.value = true;
    logError.value = "";
    try {
      const result = await getLog({
        level: logLevel.value,
        area: logArea.value,
        since: logSince.value || null,
        until: logUntil.value || null,
        limit: LOG_PAGE_SIZE,
        offset: logPage.value * LOG_PAGE_SIZE,
      });
      // A slower earlier answer may not overwrite the current one.
      if (sequence !== logSequence) return;
      logEntries.value = result.entries;
      logTotal.value = result.total;
      logCounts.value = result.counts;
    } catch (error) {
      if (sequence === logSequence) logError.value = errorMessage(error);
    } finally {
      if (sequence === logSequence) logLoading.value = false;
    }
  }

  function clearLogFilters(): void {
    logLevel.value = null;
    logArea.value = null;
    logQuery.value = "";
    logSince.value = "";
    logUntil.value = "";
    void loadLog(true);
  }

  async function onClearLog(): Promise<void> {
    await clearLog();
    await loadLog(true);
  }

  async function fixLogEntry(entry: LogEntry): Promise<void> {
    const query = new URLSearchParams((entry.link ?? "").split("?")[1] ?? "");
    if (query.get("fix") !== "remove-include") return;
    const key = query.get("include_key");
    if (!key) return;
    try {
      await removeInclude(key);
      notifications.confirmAction(t("The include entry is removed; the exclusion stays."));
      await deps.refreshAll();
      await loadLog();
    } catch (error) {
      notifications.confirmAction(errorMessage(error), true);
    }
  }

  function openLogTarget(link: string | null): void {
    if (!link) return;
    const query = new URLSearchParams(link.split("?")[1] ?? "");
    const target = query.get("goto");
    if (target === "decision") {
      deps.activeTab.value = "decisions";
      deps.planSection.value = "decisions";
      deps.decisionFocus.value = `${query.get("channel") ?? ""}|${query.get("event") ?? ""}|${query.get("pdc") ?? ""}`;
      void deps.revealDecisionRow();
      return;
    }
    if (target === "library") deps.activeTab.value = "library";
    if (target === "history") deps.activeTab.value = "history";
  }

  return {
    logSection,
    logEntries,
    filteredLogEntries,
    logTotal,
    logCounts,
    logLevel,
    logArea,
    logQuery,
    logSince,
    logUntil,
    logPage,
    logLoading,
    logError,
    LOG_PAGE_SIZE,
    logPageCount,
    logLevelOptions,
    logLevelColor,
    loadLog,
    clearLogFilters,
    onClearLog,
    fixLogEntry,
    openLogTarget,
  };
}

export type LogState = ReturnType<typeof useLogState>;
