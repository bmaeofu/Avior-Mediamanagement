<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useLocale } from "vuetify";
import { LOCALES, locale, setLocale, t, tServer } from "./i18n";
import { pageWindow } from "./pagination";
import { matchingSuggestions } from "./suggestions";
import { metadataIndexPresentation } from "./metadataIndexPresentation";
import {
  deleteDuplicateTimers,
  deleteExternalTimers,
  excludeByName,
  excludeTimer,
  deleteRedundantExternal,
  getRedundantExternal,
  previewRules,
  suggestRegex,
  purgeUnreportedTimers,
  getChannels,
  loadConfig,
  getDecisions,
  getExclusions,
  getRun,
  runChatReconcile,
  sendChat,
  getHistory,
  getLog,
  clearLog,
  recordClientLog,
  getSeriesEpisodes,
  getRuns,
  getIncludes,
  getChats,
  getChat,
  deleteChat,
  includeBroadcasts,
  removeInclude,
  getStatus,
  getLibrary,
  getLibrarySeries,
  getLibraryMarkDetail,
  getLibrarySidecar,
  getLibrarySidecars,
  getLibrarySuggestions,
  setLibraryMarkDetail,
  rescanLibrary,
  getPoolReports,
  movePoolRecordings,
  getLibraryMoveTargets,
  moveLibrary,
  getLibraryMoveUndo,
  undoLibraryMove,
  getTimers,
  reconcileNow,
  removeExclusion,
  replan,
  saveConfig,
} from "./api";
import {
  dumpConfig,
  parseConfigYaml,
  sanitizePublicConfig,
  type AppConfig,
  type FilmRule,
  type RuleCondition,
} from "./config";
import type { LogEntry } from "./api";
import type {
  ShortEntry,
  ChannelAvailability,
  DecisionResult,
  ExcludedSeries,
  IncludeRow,
  ChatMessage,
  ChatOffer,
  ChatSummary,
  ChatToolCall,
  HistoryEntry,
  RunDetail,
  RunSummary,
  LibraryMark,
  LibraryResponse,
  SeriesCatalogResponse,
  LibraryRow,
  PoolEntry,
  PoolTask,
  SeriesResponse,
  StatusResponse,
  TimerRecord,
  TimerResponse,
} from "./types";
import TimerTable from "./components/TimerTable.vue";
import { matchesQuery } from "./searchQuery";
import { loadBootCache, loadLibraryCache, saveBootCache, saveLibraryCache } from "./bootCache";
import AuthGate from "./components/AuthGate.vue";
import DateField from "./components/DateField.vue";
import PlaybackTarget from "./components/PlaybackTarget.vue";
import SearchHelp from "./components/SearchHelp.vue";
import UserAdmin from "./components/UserAdmin.vue";
import { fetchSession, logout, roleLabel, type Role, type SessionUser } from "./auth";
import { formatServiceTime } from "./time";
import {
  escapeRegex,
  joinRegexAlternatives,
  literalAlternative,
  regexAlternatives,
  regexError,
} from "./regexValues";
import {
  emptyTimerFilters,
  groupOpenTimersByMovie,
  hasTimerFilters,
  matchesTimerFilters,
  programmeMinutes,
  type TimerFilters,
} from "./timerPolicy";

// What each role may open. The server enforces the same split; this list only
// keeps a tab the role cannot use out of reach.
const TAB_ROLES: Record<string, Role[]> = {
  overview: ["admin", "user_ti", "user_ro"],
  chat: ["admin", "user_ti", "user_ro"],
  decisions: ["admin", "user_ti"],
  timers: ["admin", "user_ti"],
  configuration: ["admin"],
  library: ["admin"],
  "movie-db": ["admin", "user_ti"],
  clean: ["admin"],
  history: ["admin"],
  log: ["admin"],
  users: ["admin"],
};

const tabs = [
  { value: "overview", title: "Overview", icon: "mdi-view-dashboard-outline" },
  { value: "configuration", title: "Configuration", icon: "mdi-tune-variant" },
  { value: "library", title: "Media Library", icon: "mdi-filmstrip-box-multiple" },
  { value: "movie-db", title: "Filmdatenbank", icon: "mdi-movie-open-star-outline" },
  { value: "decisions", title: "Timer planning", icon: "mdi-format-list-checks" },
  { value: "clean", title: "Clean Recording drive", icon: "mdi-broom" },
  { value: "timers", title: "Timers", icon: "mdi-timer-outline" },
  { value: "history", title: "History", icon: "mdi-history" },
  { value: "log", title: "Log", icon: "mdi-alert-decagram-outline" },
  { value: "users", title: "Accounts", icon: "mdi-account-multiple-outline" },
  { value: "chat", title: "Chat", icon: "mdi-chat-question-outline" },
];
const activeTab = ref("overview");

// Nobody is known until /api/auth/me answered.
const session = ref<SessionUser | null>(null);
const authReady = ref(false);
const visibleTabs = computed(() =>
  tabs.filter((tab) => (TAB_ROLES[tab.value] ?? ["admin"]).includes(session.value?.role ?? "user_ro")),
);

async function signOut(): Promise<void> {
  await logout();
  if (refreshTimer) clearInterval(refreshTimer);
  if (statusTimer) clearInterval(statusTimer);
  refreshTimer = undefined;
  statusTimer = undefined;
  session.value = null;
  activeTab.value = "overview";
}

async function onSignedIn(user: SessionUser): Promise<void> {
  session.value = user;
  if (!visibleTabs.value.some((tab) => tab.value === activeTab.value)) activeTab.value = "overview";
  startPolling();
  void restoreLastChat();
  await hydrateThenRefresh();
  void hydrateLibraryFromCache();
  void refreshLibraryUndo();
}

// A session that expires under the browser must show the login instead of a
// wall of error messages.
if (typeof window !== "undefined") {
  window.addEventListener("dvb:unauthorized", () => {
    // The session is gone: stop asking with it.
    if (refreshTimer) clearInterval(refreshTimer);
    if (statusTimer) clearInterval(statusTimer);
    refreshTimer = undefined;
    statusTimer = undefined;
    session.value = null;
  });
}

// Application log: what the service noticed, filtered by class and time.
const logEntries = ref<LogEntry[]>([]);
const logTotal = ref(0);
const logCounts = ref<Record<string, number>>({ error: 0, warning: 0, info: 0 });
const logLevel = ref<"error" | "warning" | "info" | null>(null);
const logSince = ref<string>("");
const logUntil = ref<string>("");
const logPage = ref(0);
const logLoading = ref(false);
const logError = ref("");
const LOG_PAGE_SIZE = 50;

async function loadLog(resetPage = false): Promise<void> {
  if (resetPage) logPage.value = 0;
  logLoading.value = true;
  logError.value = "";
  try {
    const result = await getLog({
      level: logLevel.value,
      since: logSince.value || null,
      until: logUntil.value || null,
      limit: LOG_PAGE_SIZE,
      offset: logPage.value * LOG_PAGE_SIZE,
    });
    logEntries.value = result.entries;
    logTotal.value = result.total;
    logCounts.value = result.counts;
  } catch (error) {
    logError.value = error instanceof Error ? error.message : String(error);
  } finally {
    logLoading.value = false;
  }
}

const logPageCount = computed(() => Math.max(1, Math.ceil(logTotal.value / LOG_PAGE_SIZE)));

const logLevelOptions = computed(() => [
  { title: t("Errors"), value: "error" },
  { title: t("Warnings"), value: "warning" },
  { title: t("Infos"), value: "info" },
]);

function clearLogFilters(): void {
  logLevel.value = null;
  logSince.value = "";
  logUntil.value = "";
  void loadLog(true);
}

async function onClearLog(): Promise<void> {
  await clearLog();
  await loadLog(true);
}

function logLevelColor(level: string): string {
  if (level === "error") return "error";
  if (level === "warning") return "warning";
  return "info";
}

// A log entry can carry the fix for its own problem: the include entry of a title
// the exclude list already covers is the one to drop.
async function fixLogEntry(entry: LogEntry): Promise<void> {
  const query = new URLSearchParams((entry.link ?? "").split("?")[1] ?? "");
  if (query.get("fix") !== "remove-include") return;
  const key = query.get("include_key");
  if (!key) return;
  try {
    await removeInclude(key);
    confirmAction(t("The include entry is removed; the exclusion stays."));
    await refreshAll();
    await loadLog();
  } catch (error) {
    confirmAction(errorMessage(error), true);
  }
}

// A log entry names the place it is about; the click opens that row.
function openLogTarget(link: string | null): void {
  if (!link) return;
  const query = new URLSearchParams(link.split("?")[1] ?? "");
  const target = query.get("goto");
  if (target === "decision") {
    activeTab.value = "decisions";
    planSection.value = "decisions";
    decisionFocus.value = `${query.get("channel") ?? ""}|${query.get("event") ?? ""}|${query.get("pdc") ?? ""}`;
    void revealDecisionRow();
    return;
  }
  if (target === "library") activeTab.value = "library";
  if (target === "history") activeTab.value = "history";
}
// The tab is useless without a scan, and an empty list must not read as
// "nothing configured": scan once when the tab is opened.
watch(activeTab, (tab) => {
  if (tab === "log") void loadLog();

  if (tab === "clean" && !poolScanned.value && !poolLoading.value) void scanPools();
});
// Housekeeping: every task is one card in the "Clean Recording drive" tab, so
// another one is a new section next to the pool scan, not a new tab.
const poolReports = ref<PoolTask[]>([]);
// Sub-navigation inside the Timer planning tab.
const planSection = ref<"decisions" | "includes" | "exclusions">("decisions");
// Media Library: all recordings, a series catalog, and series episode detail.
const librarySection = ref<"all" | "series" | "series-episodes">("all");
// One search over the library, the pool and the timers; the groups below the
// overview answer the same question the tabs do, without switching tabs.
const globalQuery = ref("");
const globalLoading = ref(false);
const globalLibrary = ref<LibraryRow[]>([]);
const globalRecordings = ref<LibraryRow[]>([]);
const globalError = ref("");
// The same filters the Media Library offers, applied to the hits of one search.
const globalFrom = ref("");
const globalTo = ref("");
const globalGenre = ref<string | null>(null);
const globalMinMinutes = ref("");
const globalMaxMinutes = ref("");
const globalYearFrom = ref("");
const globalYearTo = ref("");
// The same watch-status filter as the Media Library, over the same works copy.
const globalMarkStatus = ref<string | null>(null);
type GlobalSortField =
  | "name"
  | "episode"
  | "genre"
  | "year"
  | "recorded"
  | "length"
  | "audio"
  | "rating"
  | "status";
const globalSortField = ref<GlobalSortField>("name");
const globalSortDescending = ref(false);

// Match the backend's canonical genres; deriving options from search hits makes
// this filter empty before the first search and on pages without every genre.
const globalGenres = ["doku", "krimi", "musik", "serie", "spielfilm", "unterhaltung"];
const poolScanned = ref(false);
const poolConfigured = computed(
  () => (config.value?.maintenance?.recording_pools?.length ?? 0) > 0,
);
const poolLoading = ref(false);
const poolError = ref("");
// One selection per pool folder, keyed by its source path.
const poolSelection = ref<Record<string, string[]>>({});
// Each card opens on its task's result; the chips switch to other groups.
// One filter per task card: a chip must not change another pool's view.
type PoolView = "all" | "short" | "duplicates" | "unique";
const poolViews = ref<Record<string, PoolView>>({});

/// Short tasks open on shortfalls; duplicate tasks open on library matches.
function poolViewFor(task: PoolTask): PoolView {
  const chosen = poolViews.value[poolKey(task)];
  if (chosen) return chosen;
  if (task.kind === "short") return "short";
  return (task.duplicates ?? []).length ? "duplicates" : "all";
}

function setPoolView(task: PoolTask, view: PoolView): void {
  poolViews.value = { ...poolViews.value, [poolKey(task)]: view };
}
// The row a log entry points at; set when the entry is opened.
const decisionFocus = ref<string | null>(null);
// A list entry the operator wants to remove; the dialog asks first.
const listRemoval = ref<{ kind: "include" | "exclude"; key: string; label: string } | null>(null);
const removingFromList = ref(false);

function askRemoveFromList(kind: "include" | "exclude", key: string | null | undefined, label: string): void {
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
    confirmAction(
      removal.kind === "include"
        ? t("Removed from the include list: {label}", { label: removal.label })
        : t("Removed from the exclude list: {label}", { label: removal.label }),
    );
    await refreshAll();
    void loadLog();
  } catch (error) {
    confirmAction(errorMessage(error), true);
  } finally {
    removingFromList.value = false;
  }
}
const poolMoveTask = ref<PoolTask | null>(null);
// The index the answer is based on. A file encoded after the last walk cannot be
// in it, so "not in the library" needs its timestamp beside it.
const poolLibraryAt = ref<string | null>(null);
const poolLibraryMovies = ref(0);
// Which destination the confirmation dialog is asking about.
const poolMoveMode = ref<"archive" | "move">("archive");
const poolMoving = ref(false);
const poolMoveResult = ref<{ moved: number; freed: number; skipped: string[] } | null>(null);

const dateLocale = computed(() => (locale.value === "de" ? "de-DE" : "en-GB"));
const vuetifyLocale = useLocale();
watch(locale, (value) => { vuetifyLocale.current.value = value; }, { immediate: true });
const status = ref<StatusResponse | null>(null);
const config = ref<AppConfig | null>(null);
const configYaml = ref("");
// Fingerprint of the file the editor loaded; a save sends it back so a stale
// editor cannot overwrite a change made elsewhere.
const configRevision = ref("");
// Editing is opt-in: enabling it reloads the file, so the form never starts
// from a snapshot that may be hours old.
const configEditing = ref(false);
// YAML as it was loaded when edit mode was turned on; the difference is what a
// save would write.
const configBaseline = ref("");
// The switch flips before its handler runs, so dirtiness must not depend on it.
const configChanged = computed(() => configYaml.value !== configBaseline.value);
const configDirty = computed(() => configEditing.value && configChanged.value);
// Leaving the tab or stopping the editor with unsaved changes asks first.
const pendingTab = ref<string | null>(null);
const leaveDialog = ref(false);
const leaveTarget = ref<"tab" | "edit">("tab");
// Deleting a rule is irreversible until the configuration is saved again, so
// it asks first.
// Values editor for a regex that is a plain alternation.
const valueDialog = ref(false);
// Deleting a rule asks first: it is irreversible until the configuration is
// saved again.
const pendingRuleDelete = ref<{ index: number; id: string } | null>(null);
const deleteRuleDialog = ref(false);
const valueDialogRule = ref<FilmRule | null>(null);
const valueDialogCondition = ref<RuleCondition | null>(null);
const valueDraft = ref<string[]>([]);
const newValue = ref("");
const newValueWordStart = ref(true);
const newValueSuffix = ref(true);
// Assisted draft from the configured local model.
const assistDescription = ref("");
const assistExamples = ref<{ text: string; match: boolean }[]>([{ text: "", match: true }]);
const assistResult = ref<{ pattern: string; valid: boolean; error: string | null; examples: any[] } | null>(null);
const assistError = ref("");
const assistLoading = ref(false);

function openValueDialog(rule: FilmRule, condition: RuleCondition) {
  const alternatives = regexAlternatives(String(condition.value ?? ""));
  if (!alternatives) return;
  valueDialogRule.value = rule;
  valueDialogCondition.value = condition;
  valueDraft.value = [...alternatives];
  newValue.value = "";
  assistResult.value = null;
  assistError.value = "";
  valueDialog.value = true;
}

function applyValues() {
  const condition = valueDialogCondition.value;
  if (!condition) return;
  const joined = joinRegexAlternatives(valueDraft.value);
  // An empty value matches every title; the service rejects it, so the editor
  // must not produce it in the first place.
  if (!joined) {
    assistError.value = "At least one value is required; an empty pattern matches every title.";
    return;
  }
  condition.value = joined;
  valueDialog.value = false;
}

function removeValue(index: number) {
  valueDraft.value = valueDraft.value.filter((_, position) => position !== index);
}

function addValue() {
  const alternative = literalAlternative(newValue.value, newValueWordStart.value, newValueSuffix.value);
  if (!alternative) return;
  valueDraft.value = [...valueDraft.value, alternative];
  newValue.value = "";
}

async function onSuggestRegex() {
  assistLoading.value = true;
  assistError.value = "";
  assistResult.value = null;
  try {
    assistResult.value = await suggestRegex({
      description: assistDescription.value,
      pattern: joinRegexAlternatives(valueDraft.value),
      examples: assistExamples.value.filter((entry) => entry.text.trim()),
    });
  } catch (error) {
    assistError.value = errorMessage(error);
  } finally {
    assistLoading.value = false;
  }
}

function applySuggestedPattern() {
  const suggested = assistResult.value;
  if (!suggested) return;
  const alternatives = regexAlternatives(suggested.pattern);
  if (alternatives) {
    valueDraft.value = alternatives;
  } else {
    assistError.value =
      "The proposal is not a plain list of values; apply it as raw text in the condition instead.";
  }
}

const channels = ref<ChannelAvailability[]>([]);
const decisions = ref<DecisionResult[]>([]);
const timers = ref<TimerResponse>({ managed: [], external: [] });
const history = ref<HistoryEntry[]>([]);
const runs = ref<RunSummary[]>([]);
const chatMessages = ref<ChatMessage[]>([]);
const chatInput = ref("");
const chatSending = ref(false);
const chatError = ref("");
const chatToolCalls = ref<ChatToolCall[]>([]);
const chatOffer = ref<ChatOffer | null>(null);
// Which instance answered: with a primary and a fallback host this is the one
// fact an operator wants when an answer looks worse than usual.
// The archived conversation the current thread belongs to; null until the first
// answer creates one.
const chatId = ref<string | null>(null);
const chatArchive = ref<ChatSummary[]>([]);
const chatPicker = ref(false);
const chatPickerLoading = ref(false);
const chatDeleteConfirm = ref(false);
const chatReconciling = ref(false);
// The "how to ask" dialog: the assistant only answers what the prepared queries
// can support, so the operator has to know what those are.
const chatHelp = ref(false);
const chatExamples = computed(() => [
  t("Which 5 feature films with an IMDb rating of 7 or more are still open for me?"),
  t("What gets recorded next week?"),
  t("Do we have Stralsund - Tote Träume?"),
  t("When did the last plan run, and why was Wilsberg not planned?"),
  t("Which episodes of Morden im Norden are missing?"),
]);
function useChatExample(example: string): void {
  chatInput.value = example;
  chatHelp.value = false;
}
const runDetail = ref<RunDetail | null>(null);
const runDialog = ref(false);
const runLoading = ref(false);
const apiErrors = ref<Record<string, string>>({});
const lastUpdated = ref<Record<string, string>>({});
const refreshing = ref(false);
const saving = ref(false);
const reconciling = ref(false);
const saveConfirmation = ref(false);
const successMessage = ref("");
const pathToAdd = ref("");
const configError = ref("");
const channelApiAvailable = ref(false);
let refreshTimer: ReturnType<typeof setInterval> | undefined;
let statusTimer: ReturnType<typeof setInterval> | undefined;

const uniqueChannels = computed(() => {
  const seen = new Set<string>();
  return channels.value.filter(({ channel }) => {
    if (seen.has(channel.channel_id)) return false;
    seen.add(channel.channel_id);
    return true;
  });
});
// A reader may not load the configuration, but the scan names the roots too.
const rootList = computed(() =>
  config.value?.media.search_paths?.length
    ? config.value.media.search_paths
    : (status.value?.scanned_roots ?? []),
);

const scannedRootSet = computed(() => new Set(status.value?.scanned_roots ?? []));

// Ticks every second so the band shows how long the current stage has run.
const nowTick = ref(Date.now());
setInterval(() => { nowTick.value = Date.now(); }, 1000);
const phaseElapsed = computed(() => {
  const since = status.value?.phase_since;
  if (!since) return "";
  const seconds = Math.max(0, (nowTick.value - new Date(since).getTime()) / 1000);
  return seconds < 60 ? `${seconds.toFixed(0)} s` : `${(seconds / 60).toFixed(1)} min`;
});
// The server decides "series" with the configured episode patterns and sends
// it per row, so this filter cannot disagree with the rules.
function matchesTypeFilter(isSeries: boolean, filter: "all" | "series" | "films"): boolean {
  if (filter === "all") return true;
  return filter === "series" ? isSeries : !isSeries;
}

// EPG filters: the decisions list carries every reviewed event, so it is
// narrowed before rendering.
const typeOptions = computed(() => [
  { title: t("All types"), value: "all" },
  { title: t("Series only"), value: "series" },
  { title: t("Films only"), value: "films" },
]);
const DECISION_LIMIT = 200;
const filterChannel = ref<string | null>(null);
const filterTitle = ref<string>("");
const filterFrom = ref<string>("");
const filterTo = ref<string>("");
// Same runtime filter the timer overview uses, on the EPG start and stop.
const filterMinMinutes = ref<string>("");
const filterMaxMinutes = ref<string>("");
const decisionTypeFilter = ref<"all" | "series" | "films">("all");
const filterRuleAction = ref<string>("all");
const filterTimerPlan = ref<string>("all");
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
const selectedDecisionKeys = ref<string[]>([]);
const includes = ref<IncludeRow[]>([]);
const includeNotice = ref("");
// Short confirmation for the row actions. They only store the decision, so the
// click is acknowledged at once and the list changes with the next cycle.
const actionSnackbar = ref(false);
const actionMessage = ref("");
const actionError = ref(false);
function confirmAction(message: string, failed = false) {
  actionMessage.value = message;
  actionError.value = failed;
  actionSnackbar.value = true;
}
const includeError = ref("");

const decisionChannels = computed(() =>
  [...new Set(decisions.value.map((item) => item.event.channel_name || item.event.channel_id))].sort(),
);
// Same shape the timer filter uses: a suggestion is a title or a subtitle, so
// typing an episode name offers it without knowing the title.
const decisionSearchValues = computed(() => {
  const values = new Set<string>();
  for (const item of decisions.value) {
    if (item.event.title) values.add(item.event.title);
    if (item.event.subtitle) values.add(item.event.subtitle);
  }
  return [...values].sort();
});
// The menu opens only while the operator types. Clicking into a filled field
// resumes editing; it must not pop the whole snapshot open again.
const decisionTyping = ref(false);
const decisionSearchSuggestions = computed(() =>
  decisionTyping.value
    ? matchingSuggestions(decisionSearchValues.value, filterTitle.value ?? "")
    : [],
);
function onDecisionText(value: unknown): void {
  // Picking a suggestion sets the model to a listed value; typing does not.
  decisionTyping.value =
    typeof value !== "string" || !decisionSearchValues.value.includes(value);
}
const filteredDecisions = computed(() => {
  const channel = filterChannel.value;
  // EPG titles carry runs of spaces ("Gov't  Mule"); collapse them so a search
  // typed with one space still finds the airing.
  const title = filterTitle.value.trim();
  const from = filterFrom.value;
  const to = filterTo.value;
  return decisions.value.filter((item) => {
    const day = (item.event.start || "").slice(0, 10);
    if (!matchesTypeFilter(item.is_series, decisionTypeFilter.value)) return false;
    if (filterRuleAction.value !== "all" && item.action !== filterRuleAction.value) return false;
    if (filterTimerPlan.value !== "all" && item.timer_action !== filterTimerPlan.value) return false;
    if (channel && (item.event.channel_name || item.event.channel_id) !== channel) return false;
    // Title and subtitle together, like the timer filters: the episode name
    // often lives in the subtitle, so searching only the title missed it.
    const haystack = `${item.event.title} ${item.event.subtitle ?? ""}`.replace(/\s+/g, " ");
    if (title && !matchesQuery(haystack, title)) return false;
    if (from && day < from) return false;
    if (to && day > to) return false;
    const minimum = filterMinMinutes.value.trim();
    const maximum = filterMaxMinutes.value.trim();
    if (minimum || maximum) {
      const minutes = programmeMinutes(item.event.start, item.event.stop);
      if (minutes === null) return false;
      if (minimum && minutes < Number(minimum)) return false;
      if (maximum && minutes > Number(maximum)) return false;
    }
    return true;
  });
});
// The decision list is a table like the others: a column head sorts it, and the
// page size is the operator's choice rather than a fixed cap.
type DecisionSortField = "event" | "channel" | "runtime" | "rule" | "timer" | "reason";
const decisionSortField = ref<DecisionSortField | null>(null);
const decisionSortDescending = ref(false);
const decisionLimit = ref(DECISION_LIMIT);
const decisionPage = ref(0);
const DECISION_PAGE_SIZES = [50, 100, 200, 500];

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


// A log entry links to a decision row. The window mounts its item lazily and the
// table is rendered a tick later, so the row is looked for until it exists - once
// was too early and looked like a dead button.
let decisionFocusTimer: number | undefined;

function decisionKey(item: DecisionResult): string {
  return `${item.event.channel_id}|${item.event.event_id ?? ""}|${item.event.pdc ?? ""}`;
}

async function revealDecisionRow(): Promise<void> {
  const key = decisionFocus.value;
  if (!key) return;
  await nextTick();
  let targetIndex = sortedDecisions.value.findIndex((item) => decisionKey(item) === key);
  if (targetIndex < 0) {
    const target = decisions.value.find((item) => decisionKey(item) === key);
    if (target && filterTitle.value !== target.event.title) {
      filterTitle.value = target.event.title;
      await nextTick();
    }
    targetIndex = sortedDecisions.value.findIndex((item) => decisionKey(item) === key);
  }
  if (targetIndex >= 0) {
    decisionPage.value = Math.floor(targetIndex / decisionLimit.value);
    await nextTick();
  }
  const deadline = Date.now() + 4000;
  const look = () => {
    const row = document.querySelector(`[data-decision="${key}"]`);
    if (row) {
      row.scrollIntoView({ block: "center", behavior: "smooth" });
      row.classList.add("revealed");
      decisionFocus.value = null;
      return;
    }
    if (Date.now() < deadline) decisionFocusTimer = window.setTimeout(look, 80);
  };
  look();
}

// Data can arrive after the jump; the pending key then finds its row.
watch(visibleDecisions, () => {
  if (decisionFocus.value) void revealDecisionRow();
});

// The runtime the EPG announces for a reviewed broadcast.
function decisionRuntime(item: DecisionResult): string {
  const minutes = programmeMinutes(item.event.start, item.event.stop);
  return minutes === null ? "—" : `${minutes} min`;
}
const includableKeys = computed(() =>
  filteredDecisions.value.map((item) => item.movie_key).filter((key): key is string => !!key),
);
const selectedIncludable = computed(() =>
  selectedDecisionKeys.value.filter((key) => includableKeys.value.includes(key)),
);

function toggleDecision(key: string | null) {
  if (!key) return;
  selectedDecisionKeys.value = selectedDecisionKeys.value.includes(key)
    ? selectedDecisionKeys.value.filter((entry) => entry !== key)
    : [...selectedDecisionKeys.value, key];
}

async function onIncludeBroadcast(item: DecisionResult) {
  if (!item.movie_key) return;
  includeError.value = "";
  includeNotice.value = "";
  try {
    await includeBroadcasts([{ key: item.movie_key, label: item.event.title }]);
    confirmAction(`"${item.event.title}" is on the include list; the next scheduled cycle records it.`);
    void refreshAll();
  } catch (error) {
    confirmAction(`Include failed: ${errorMessage(error)}`, true);
  }
}

async function onExcludeBroadcast(item: DecisionResult) {
  const title = item.event.title;
  if (!title) return;
  try {
    const result = await excludeByName(title);
    confirmAction(`"${result.label}" is excluded; the next scheduled cycle applies it.`);
    void refreshAll();
  } catch (error) {
    confirmAction(`Exclude failed: ${errorMessage(error)}`, true);
  }
}

async function onIncludeSelected() {
  includeError.value = "";
  includeNotice.value = "";
  const keys = selectedIncludable.value;
  if (!keys.length) return;
  const items = keys.map((key) => {
    const match = decisions.value.find((item) => item.movie_key === key);
    return { key, label: match ? match.event.title : key };
  });
  try {
    const result = await includeBroadcasts(items);
    selectedDecisionKeys.value = [];
    confirmAction(
      `${result.added} broadcast${result.added === 1 ? "" : "s"} added to the include list; the next scheduled cycle records them.`,
    );
    void refreshAll();
  } catch (error) {
    confirmAction(`Include failed: ${errorMessage(error)}`, true);
  }
}

async function onRemoveInclude(key: string) {
  includeError.value = "";
  includeNotice.value = "";
  try {
    await removeInclude(key);
    await refreshAll();
    includeNotice.value = `Include "${key}" removed.`;
  } catch (error) {
    includeError.value = errorMessage(error);
  }
}

const timerGroups = computed(() => groupOpenTimersByMovie(
  [...timers.value.managed, ...timers.value.external],
  config.value?.timer.max_open_timers_per_movie ?? null,
));

// Both lists are long on a live install, so only one is rendered at a time and
// the rows are paged instead of put in the DOM all at once.
const TIMER_PAGE_SIZE = 50;
const timerList = ref<"managed" | "external" | "caps" | "excluded">("managed");
const exclusions = ref<ExcludedSeries[]>([]);
const exclusionNotice = ref("");
const newExclusionName = ref("");
const addingExclusion = ref(false);

async function onAddExclusionByName() {
  const name = newExclusionName.value.trim();
  if (!name) return;
  addingExclusion.value = true;
  exclusionError.value = "";
  exclusionNotice.value = "";
  try {
    const result = await excludeByName(name);
    newExclusionName.value = "";
    confirmAction(`"${result.label}" is excluded; the next scheduled cycle applies it.`);
    void refreshAll();
  } catch (error) {
    confirmAction(`Exclude failed: ${errorMessage(error)}`, true);
    exclusionError.value = errorMessage(error);
  } finally {
    addingExclusion.value = false;
  }
}
const exclusionError = ref("");
// Managed timers whose journal entry kept no reason: they predate the field and
// nothing explains why they exist.
// A failed timer fetch must not look like an empty timer list.
const timersAvailable = computed(() => !apiErrors.value.timers);
const unreportedCount = computed(
  () =>
    timers.value.managed.filter(
      (timer) => !timer.reason_recorded && timer.ownership === "matched",
    ).length,
);
const confirmPurge = ref(false);
// Foreign timers that would record something the library already holds.
const redundantExternal = ref<{ count: number; examples: any[] } | null>(null);
const checkingRedundant = ref(false);
const deletingRedundant = ref(false);
// A bulk delete of foreign timers cannot be undone from this service.
const deleteRedundantDialog = ref(false);
const deleteExternalDialog = ref(false);
const deletingExternal = ref(false);

async function onCheckRedundant() {
  checkingRedundant.value = true;
  try {
    redundantExternal.value = await getRedundantExternal();
  } catch (error) {
    confirmAction(`Check failed: ${errorMessage(error)}`, true);
  } finally {
    checkingRedundant.value = false;
  }
}

async function onDeleteDuplicates() {
  try {
    const result = await deleteDuplicateTimers();
    const failed = result.failed.length ? `, ${result.failed.length} failed` : "";
    confirmAction(`${result.deleted} duplicate timer(s) removed${failed}.`);
    void refreshAll();
  } catch (error) {
    confirmAction(`Cleanup failed: ${errorMessage(error)}`, true);
  }
}

async function onDeleteAllExternal() {
  deleteExternalDialog.value = false;
  deletingExternal.value = true;
  try {
    const result = await deleteExternalTimers(openExternalAll.value.map((timer) => timer.timer_id));
    const failed = result.failed.length ? `, ${result.failed.length} refused` : "";
    const missing = result.missing ? `, ${result.missing} already gone` : "";
    confirmAction(`${result.deleted} of ${result.requested} external timer(s) deleted${missing}${failed}.`);
    void refreshAll();
  } catch (error) {
    confirmAction(`Delete failed: ${errorMessage(error)}`, true);
  } finally {
    deletingExternal.value = false;
  }
}

async function onDeleteRedundant() {
  deleteRedundantDialog.value = false;
  deletingRedundant.value = true;
  try {
    const result = await deleteRedundantExternal();
    const failed = result.failed.length ? `, ${result.failed.length} failed` : "";
    confirmAction(`${result.deleted} redundant external timer(s) deleted${failed}.`);
    redundantExternal.value = null;
    void refreshAll();
  } catch (error) {
    confirmAction(`Delete failed: ${errorMessage(error)}`, true);
  } finally {
    deletingRedundant.value = false;
  }
}
const purging = ref(false);
const timerPage = ref(0);
// The overview is for timers that are still ahead or running; completed ones
// would only make the lists longer.
const timerTypeFilter = ref<"all" | "series" | "films">("all");
// Free-text fields stay strings; a cleared combobox hands back null.
const timerChannelFilter = ref<string | null>(null);
const timerTextFilter = ref<string>("");
const timerFrom = ref<string>("");
const timerTo = ref<string>("");
const timerMinMinutes = ref<string>("");
const timerMaxMinutes = ref<string>("");
const timerReasonFilter = ref<string>("");
const timerYearFrom = ref<string>("");
const timerYearTo = ref<string>("");
const timerFilters = computed<TimerFilters>(() => ({
  channel: timerChannelFilter.value,
  text: timerTextFilter.value ?? "",
  from: timerFrom.value ?? "",
  to: timerTo.value ?? "",
  minMinutes: timerMinMinutes.value ?? "",
  maxMinutes: timerMaxMinutes.value ?? "",
  reason: timerReasonFilter.value ?? "",
  yearFrom: timerYearFrom.value ?? "",
  yearTo: timerYearTo.value ?? "",
}));
const timerFilterActive = computed(() => hasTimerFilters(timerFilters.value));
const allTimers = computed(() => [...timers.value.managed, ...timers.value.external]);
const timerChannels = computed(() =>
  [...new Set(allTimers.value.map((timer) => timer.channel_name).filter(Boolean))].sort(),
);
// Both fields feed the same search box, so both are offered as suggestions.
const timerTextSuggestions = computed(() => {
  const values = new Set<string>();
  for (const timer of allTimers.value) {
    if (timer.title) values.add(timer.title);
    if (timer.subtitle) values.add(timer.subtitle);
  }
  return [...values].sort().slice(0, 5000);
});
// The timer filter offers the series name on top: "In aller Freundschaft" is what
// an operator types, and the timers carry the episode titles.
const timerSeriesSuggestions = ref<string[]>([]);
let timerSuggestTimer: ReturnType<typeof setTimeout> | null = null;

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

const timerTextSuggestionItems = computed(() => [
  ...timerSeriesSuggestions.value,
  ...timerTextSuggestions.value,
]);

const timerReasons = computed(() =>
  [...new Set(allTimers.value.map((timer) => timer.reason).filter(Boolean))].sort(),
);
function clearTimerFilters() {
  timerChannelFilter.value = emptyTimerFilters.channel;
  timerTextFilter.value = emptyTimerFilters.text;
  timerFrom.value = emptyTimerFilters.from;
  timerTo.value = emptyTimerFilters.to;
  timerMinMinutes.value = emptyTimerFilters.minMinutes;
  timerMaxMinutes.value = emptyTimerFilters.maxMinutes;
  timerReasonFilter.value = emptyTimerFilters.reason;
  timerYearFrom.value = emptyTimerFilters.yearFrom;
  timerYearTo.value = emptyTimerFilters.yearTo;
}
const openManagedAll = computed(() =>
  timers.value.managed.filter(
    (timer) => timer.open && matchesTypeFilter(timer.is_series, timerTypeFilter.value),
  ),
);
const openExternalAll = computed(() =>
  timers.value.external.filter(
    (timer) => timer.open && matchesTypeFilter(timer.is_series, timerTypeFilter.value),
  ),
);
const openManaged = computed(() =>
  openManagedAll.value.filter((timer) => matchesTimerFilters(timer, timerFilters.value)),
);
const openExternal = computed(() =>
  openExternalAll.value.filter((timer) => matchesTimerFilters(timer, timerFilters.value)),
);
const timerBaseCount = computed(() =>
  timerList.value === "external" ? openExternalAll.value.length : openManagedAll.value.length,
);
// Every column of the timer table is sortable, in the timer list and in the
// overview, each with its own order.
type TimerSortField = "programme" | "year" | "audio" | "start" | "channel" | "reason" | "state";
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

function timerState(timer: TimerRecord): string {
  return t(timer.recording ? "Recording" : timer.open ? "Scheduled" : "Completed");
}

function sortTimerRows(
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

const selectedTimersSorted = computed(() =>
  sortTimerRows([...selectedTimers.value], timerSortField.value, timerSortDescending.value),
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
const timerPageCount = computed(() =>
  Math.max(1, Math.ceil(selectedTimers.value.length / TIMER_PAGE_SIZE)),
);
const timerPageRows = computed(() => {
  const start = Math.min(timerPage.value, timerPageCount.value - 1) * TIMER_PAGE_SIZE;
  return selectedTimersSorted.value.slice(start, start + TIMER_PAGE_SIZE);
});
const timerPageLabel = computed(() => {
  if (!selectedTimers.value.length) return "No entries";
  const first = Math.min(timerPage.value, timerPageCount.value - 1) * TIMER_PAGE_SIZE + 1;
  const last = first + timerPageRows.value.length - 1;
  return `${first}–${last} of ${selectedTimers.value.length}`;
});
const CAP_PAGE_SIZE = 50;
const capPage = ref(0);
const capPageCount = computed(() =>
  Math.max(1, Math.ceil(timerGroups.value.length / CAP_PAGE_SIZE)),
);
// Ordering happens over every group, then the page is cut: sorting the page
// alone would order 50 of 1575 and call it a sort.
const capPageRows = computed(() => {
  const start = Math.min(capPage.value, capPageCount.value - 1) * CAP_PAGE_SIZE;
  return sortedCaps.value.slice(start, start + CAP_PAGE_SIZE);
});
const capPageLabel = computed(() => {
  const first = Math.min(capPage.value, capPageCount.value - 1) * CAP_PAGE_SIZE + 1;
  return `${first}–${first + capPageRows.value.length - 1} of ${timerGroups.value.length}`;
});
watch(capPageCount, (count) => { if (capPage.value >= count) capPage.value = count - 1; });
watch(timerList, () => { timerPage.value = 0; capPage.value = 0; });
watch(timerTypeFilter, () => { timerPage.value = 0; });
watch(timerFilters, () => { timerPage.value = 0; });
watch(decisionTypeFilter, () => { /* filter is reactive through the computed */ });
watch(timerPageCount, (count) => { if (timerPage.value >= count) timerPage.value = count - 1; });
const problemList = computed(() => Object.entries(apiErrors.value).map(([area, message]) => ({ area, message })));
const connectionLabel = computed(() => {
  if (apiErrors.value.channels) return t("Unavailable");
  return channelApiAvailable.value ? t("Connected") : t("Checking");
});
const connectionColor = computed(() => {
  if (apiErrors.value.channels) return "error";
  return channelApiAvailable.value ? "success" : "warning";
});
const aviorLabel = computed(() => {
  switch (status.value?.avior_go_status) {
    case "connected": return t("Connected");
    case "error": return t("Unavailable");
    case "not-configured": return t("Configure");
    default: return t("Checking");
  }
});
const aviorColor = computed(() => {
  if (status.value?.avior_go_status === "connected") return "success";
  if (status.value?.avior_go_status === "error") return "error";
  return "warning";
});
const statusColor = computed(() => {
  switch (status.value?.status) {
    case "ok": return "success";
    case "running": return "info";
    case "error": return "error";
    case "configuration-required": return "warning";
    default: return "secondary";
  }
});
const conditionFields = [
  "title",
  "subtitle",
  "description",
  "content_code",
  "channel_id",
  "start",
  "weekday",
  "episode_number",
  "season",
];
const fieldHints: Record<string, string> = {
  episode_number: 'the counter inside the marker: "(1042)" gives 1042',
  season: 'the season inside "S29/E01" or "Staffel 3"; empty for a plain "(1042)" counter',
  weekday: 'three-letter English day of the airing: mon, tue, wed, thu, fri, sat, sun',
};
// DVB-SI content descriptor: the high nibble names the genre, the low nibble
// the sub-genre the broadcaster chose. Broadcasters map loosely, so only the
// coarse category is worth showing.
const contentCategories: Record<number, string> = {
  1: "movie / drama",
  2: "news / current affairs",
  3: "show / game show",
  4: "sports",
  5: "children's / youth",
  6: "music / ballet / dance",
  7: "arts / culture",
  8: "social / political / economics",
  9: "education / science / factual",
  10: "hobbies / leisure",
};
// One row per category, so the editor can list them without a lookup.
const contentCodeTable = Object.entries(contentCategories).map(([nibble, label]) => ({
  nibble: Number(nibble),
  code: Number(nibble) * 16,
  hex: `${nibble}0`,
  label,
}));

function contentCodeHint(value: unknown): string {
  const text = String(value ?? "").trim();
  if (!/^\d{1,3}$/.test(text)) {
    return 'decimal DVB content code, e.g. 16 = 0x10 movie / drama';
  }
  const code = Number(text);
  const category = contentCategories[code >> 4];
  const hex = `0x${code.toString(16).toUpperCase().padStart(2, "0")}`;
  return category
    ? `${text} = ${hex} · ${category}`
    : `${text} = ${hex} · reserved category`;
}
const conditionOperators = ["equals", "contains", "not_contains", "begins_with", "ends_with", "regex", "at_least", "at_most"];
// contains and not_contains take a list, one term per line.
function isTermList(operator: string): boolean {
  return operator === "contains" || operator === "not_contains";
}
const ruleDecisions = ["include", "exclude"];
const ruleModes = ["any", "all"];
const timerFormats = [0, 1, 2];
// Match counts per rule, keyed by rule index, refreshed on demand.
const ruleMatches = ref<Record<number, { matches: number; examples: string[] }>>({});
const ruleMatchErrors = ref<Record<number, string>>({});
const previewing = ref(false);
const ruleSearch = ref("");

async function refreshRuleMatches() {
  const rules = config.value?.film_rules;
  if (!rules?.length) {
    ruleMatches.value = {};
    ruleMatchErrors.value = {};
    return;
  }
  previewing.value = true;
  try {
    const result = await previewRules(rules);
    const matches: Record<number, { matches: number; examples: string[] }> = {};
    const errors: Record<number, string> = {};
    for (const entry of result.rules) {
      if (entry.error) errors[entry.index] = entry.error;
      else matches[entry.index] = { matches: entry.matches ?? 0, examples: entry.examples ?? [] };
    }
    ruleMatches.value = matches;
    ruleMatchErrors.value = errors;
  } catch (error) {
    apiErrors.value = { ...apiErrors.value, rules: errorMessage(error) };
  } finally {
    previewing.value = false;
  }
}

const visibleRules = computed(() => {
  const search = ruleSearch.value.trim().toLowerCase();
  const rules = config.value?.film_rules ?? [];
  return rules
    .map((rule, index) => ({ rule, index }))
    .filter(({ rule }) => {
      if (!search) return true;
      return (
        rule.id.toLowerCase().includes(search) ||
        rule.decision.includes(search) ||
        rule.conditions.some((condition) => String(condition.value).toLowerCase().includes(search))
      );
    });
});

watch(config, (current) => {
  if (current) configYaml.value = dumpConfig(current);
}, { deep: true });

watch(activeTab, (next, previous) => {
  if (previous !== "configuration" || next === "configuration") return;
  if (!configEditing.value) return;
  if (!configDirty.value) {
    configEditing.value = false;
    return;
  }
  pendingTab.value = next;
  leaveTarget.value = "tab";
  activeTab.value = "configuration"; // hold the tab until the question is answered
  leaveDialog.value = true;
});

async function onLeaveSaving() {
  if (await saveConfiguration()) {
    configEditing.value = false;
    goToPendingTab();
  }
}

function onLeaveDiscarding() {
  configEditing.value = false;
  if (leaveTarget.value === "edit") {
    void reloadConfigFromDisk();
  } else {
    void refreshAll();
  }
  goToPendingTab();
}

function goToPendingTab() {
  const target = pendingTab.value;
  pendingTab.value = null;
  leaveDialog.value = false;
  if (target) activeTab.value = target;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// Areas whose data is being fetched right now. The overview names them while it
// refreshes, so a slow share does not look like a frozen page.
const pendingAreas = ref<string[]>([]);
// Per area: what happened with the last read. The start screen lists it, and a
// failure keeps its message - the first thing an operator needs later.
type ResourceState = { state: "loading" | "done" | "error"; ms?: number; error?: string };
const resourceState = ref<Record<string, ResourceState>>({});
const AREA_LABELS: Record<string, string> = {
  status: "Status",
  channels: "Channels",
  config: "Configuration",
  decisions: "Decisions",
  timers: "Timers",
  history: "Run history",
  runs: "Runs",
  exclusions: "Exclude list",
  includes: "Include list",
};

// What the start screen lists: every area of the first refresh, in the order it
// was asked for, with its state.
const bootAreas = computed(() => {
  const order = ["status", "channels", "config", "timers", "decisions", "history", "runs", "exclusions", "includes"];
  return order
    .filter((key) => resourceState.value[key])
    .map((key) => ({
      key,
      label: t(AREA_LABELS[key] ?? key),
      ...resourceState.value[key],
    }));
});

// A browser reload is not a service start - the backend keeps running and says so
// itself. Only a failed or slow load is worth a line here, so pressing F5 does not
// fill the log with restarts.
async function reportBoot(): Promise<void> {
  const entries = bootAreas.value;
  if (!entries.length) return;
  const failed = entries.filter((area) => area.state === "error");
  const slowest = entries.reduce((worst, area) => Math.max(worst, area.ms ?? 0), 0);
  if (!failed.length && slowest <= 3000) return;
  const message = failed.length
    ? t("Page load with errors")
    : t("Page load took {seconds} s", { seconds: (slowest / 1000).toFixed(1) });
  const detail = entries
    .map((area) => `${area.label} ${area.ms ?? 0} ms${area.error ? ` — ${area.error}` : ""}`)
    .join(" · ");
  await recordClientLog(failed.length ? "error" : "warning", "ui", message, detail, "page-load");
}

const pendingLabel = computed(() =>
  pendingAreas.value
    .map((key) => t(AREA_LABELS[key] ?? key))
    .slice(0, 3)
    .join(", "),
);

async function loadResource<T>(
  key: string,
  loader: () => Promise<T>,
  consume: (result: T) => void,
): Promise<void> {
  if (!pendingAreas.value.includes(key)) {
    pendingAreas.value = [...pendingAreas.value, key];
  }
  const started = performance.now();
  resourceState.value = { ...resourceState.value, [key]: { state: "loading" } };
  try {
    const value = await loader();
    consume(value);
    const nextErrors = { ...apiErrors.value };
    delete nextErrors[key];
    apiErrors.value = nextErrors;
    lastUpdated.value = { ...lastUpdated.value, [key]: new Date().toISOString() };
    resourceState.value = {
      ...resourceState.value,
      [key]: { state: "done", ms: Math.round(performance.now() - started) },
    };
  } catch (error) {
    const message = errorMessage(error);
    resourceState.value = {
      ...resourceState.value,
      [key]: { state: "error", ms: Math.round(performance.now() - started), error: message },
    };
    apiErrors.value = { ...apiErrors.value, [key]: message };
    if (key === "channels") channelApiAvailable.value = false;
  } finally {
    pendingAreas.value = pendingAreas.value.filter((entry) => entry !== key);
  }
}

async function sendChatMessage(): Promise<void> {
  const text = chatInput.value.trim();
  if (!text || chatSending.value) return;
  chatError.value = "";
  chatOffer.value = null;
  chatToolCalls.value = [];
  chatMessages.value = [...chatMessages.value, { role: "user", content: text }];
  chatInput.value = "";
  chatSending.value = true;
  try {
    const result = await sendChat(chatMessages.value, chatId.value);
    chatMessages.value = [
      ...chatMessages.value,
      {
        role: "assistant",
        content: result.reply || "(leere Antwort)",
        served_by: result.served_by,
        took_seconds: result.took_seconds,
        tool_calls: result.tool_calls,
      },
    ];
    if (result.chat_id) chatId.value = result.chat_id;
    chatToolCalls.value = result.tool_calls ?? [];
    chatOffer.value = result.reconcile_offer ?? null;
  } catch (error) {
    chatError.value = errorMessage(error);
  } finally {
    chatSending.value = false;
  }
}

function parsedResult(call: ChatToolCall): Record<string, unknown> | null {
  if (!call.result) return null;
  try {
    const value = JSON.parse(call.result);
    return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

/// One line under the panel title, so the operator sees whether the answer used
/// the whole list or a page of it.
function callResultSummary(call: ChatToolCall): string {
  const data = parsedResult(call);
  if (!data) return "nicht lesbar";
  const rows = Array.isArray(data.rows) ? data.rows.length : 0;
  const rowsOf = typeof data.rows_of === "number" ? data.rows_of : 0;
  const suffix = rows && rowsOf > rows ? `, erste ${rows} davon` : "";
  if (typeof data.total === "number") {
    const returned = typeof data.returned === "number" ? data.returned : null;
    return returned !== null && returned < Number(data.total)
      ? `${returned} von ${data.total} Treffern${suffix}`
      : `${data.total} Treffer${suffix}`;
  }
  if (typeof data.count === "number") return `${data.count} Treffer${suffix}`;
  if (typeof data.matches === "number") return `${data.matches} Treffer${suffix}`;
  return "Ergebnis";
}

/// Links that hand a recording to the operating system: the service builds the
/// URL (scheme plus the client's path), the browser only offers the click.
// The library view: the recording index the last cycle built, with the filters
// the other lists have. The index is name-only, so the page asks for the
// resolution of the rows it shows - one log read per visible row, cached.
// One target for the whole list instead of a chip per row: 320 rows of selects
// would cost more than they explain. The default follows the device, the way the
// movie-db player does it.
const playTargetNames = computed(() =>
  (config.value?.playback?.targets ?? []).map((target) => target.name),
);
const playTarget = ref("");
// The device decides, once: Android gets the intent, everything else the shell
// handler. A choice the operator made by hand survives a configuration reload,
// because the computed names array is a new object on every refresh.
function detectedTarget(names: string[]): string {
  const android = /android/i.test(navigator.userAgent);
  if (android && names.includes("android")) return "android";
  if (names.includes("desktop")) return "desktop";
  return names[0] ?? "";
}

watch(playTargetNames, (names) => {
  if (!names.length) return;
  if (playTarget.value && names.includes(playTarget.value)) return;
  playTarget.value = detectedTarget(names);
}, { immediate: true });

function playUrl(row: { play?: { name: string; url: string }[] }): string | null {
  const links = row.play ?? [];
  const chosen = links.find((link) => link.name === playTarget.value) ?? links[0];
  return chosen?.url ?? null;
}

/// The library copy carries its own links: the pool file and the copy the library
/// holds are two different recordings, and both may be worth listening to.
function libraryPlayUrl(row: { library_play?: { name: string; url: string }[] }): string | null {
  const links = row.library_play ?? [];
  const chosen = links.find((link) => link.name === playTarget.value) ?? links[0];
  return chosen?.url ?? null;
}

function playLibrary(row: { library_play?: { name: string; url: string }[] }): void {
  const url = libraryPlayUrl(row);
  if (url) window.location.href = url;
}

function play(row: { play?: { name: string; url: string }[] }): void {
  const url = playUrl(row);
  if (url) window.location.href = url;
}

// A timer's plot comes from the EPG snapshot or from the journal, not from a file
// - the recording it describes may not exist yet.
const timerDescription = ref<{ title: string; subtitle: string; text: string } | null>(null);

function showEventDescription(item: DecisionResult): void {
  timerDescription.value = {
    title: item.event.title,
    subtitle: item.event.subtitle || "",
    text: item.event.description || "",
  };
}

function showTimerDescription(timer: TimerRecord): void {
  timerDescription.value = {
    title: timer.title,
    subtitle: timer.subtitle || "",
    text: timer.description || "",
  };
}

// The text files beside a recording: DVBMS info, recording log, scraper NFO and
// plot. Read on demand, and only for a recording the index knows.
const sidecarOpen = ref(false);
// The library copy behind a pool row: shown in the dialog instead of a column.
const sidecarLibrary = ref<{ path: string; size?: number | null; minutes?: number | null; resolution?: string | null } | null>(null);
const sidecarPath = ref("");
const sidecarKinds = ref<string[]>([]);
const sidecarKind = ref("");
const sidecarText = ref("");
const sidecarLoading = ref(false);
const sidecarError = ref("");

async function openSidecars(
  path: string,
  preferred?: string,
  library?: { path?: string; size?: number | null; minutes?: number | null; resolution?: string | null } | null,
): Promise<void> {
  sidecarLibrary.value = library?.path
    ? { path: library.path, size: library.size, minutes: library.minutes, resolution: library.resolution }
    : null;
  sidecarOpen.value = true;
  sidecarPath.value = path;
  sidecarKinds.value = [];
  sidecarText.value = "";
  sidecarError.value = "";
  sidecarLoading.value = true;
  try {
    const result = await getLibrarySidecars(path);
    sidecarKinds.value = result.kinds;
    // DESC opens at the plot; RECINFO at the first file beside the recording.
    const start = preferred && result.kinds.includes(preferred) ? preferred : result.kinds[0];
    if (start) await showSidecar(start);
  } catch (error) {
    sidecarError.value = errorMessage(error);
  } finally {
    sidecarLoading.value = false;
  }
}

/// "description" is the plot inside the .txt or .log; the others are files.
function sidecarLabel(kind: string): string {
  const labels: Record<string, string> = {
    txt: "Info",
    log: "Log",
    nfo: "NFO",
    plot: "Scraper",
    description: "Description",
  };
  return labels[kind] ?? kind;
}

async function showSidecar(kind: string): Promise<void> {
  sidecarKind.value = kind;
  sidecarLoading.value = true;
  sidecarError.value = "";
  try {
    sidecarText.value = await getLibrarySidecar(sidecarPath.value, kind);
  } catch (error) {
    sidecarText.value = "";
    sidecarError.value = errorMessage(error);
  } finally {
    sidecarLoading.value = false;
  }
}

const libraryQuery = ref("");
const libraryGenre = ref<string | null>(null);
const libraryRoot = ref<string | null>(null);
const libraryStatus = ref<string | null>(null);
// The watch status of the film a recording belongs to. The server resolves the
// film through its works copy, so this filters every recording, not a page.
const libraryMarkStatus = ref<string | null>(null);
// Length and log-state filters use the persistent metadata index, so they apply
// before pagination just like the title, genre and date filters.
// The arrival window is a date range picked from a calendar; the presets
// ("today", "7 days") only exist in the chat tools now.
const libraryFrom = ref("");
const libraryTo = ref("");
const libraryLengthRange = ref<string | null>(null);
// Release year: read from the file name or the sidecar, so the filter runs in
// the index and not on the visible page.
const libraryYearFrom = ref<string>("");
const libraryYearTo = ref<string>("");
const libraryLengthRanges = computed(() => [
  { title: t("Any length"), value: "" },
  { title: t("up to 30 min"), value: "0-30" },
  { title: t("30 – 60 min"), value: "30-60" },
  { title: t("60 – 90 min"), value: "60-90" },
  { title: t("90 – 120 min"), value: "90-120" },
  { title: t("over 120 min"), value: "120-100000" },
]);
const libraryLogStatuses = computed(() => [
  { title: t("current"), value: "current" },
  { title: t("outdated"), value: "outdated" },
  { title: t("missing"), value: "missing" },
]);
const libraryLimit = ref(100);
const libraryOffset = ref(0);
const libraryResult = ref<LibraryResponse | null>(null);
const libraryMetadataPresentation = computed(() =>
  metadataIndexPresentation(libraryResult.value?.metadata_index, libraryResult.value?.total_exact),
);
// The editor behind the star button: rating, watch status and note of one work,
// read from the same row the list prints.
const markEditor = ref<{
  path: string;
  name: string;
  key: string;
  rating: number | null;
  status: string | null;
  note: string;
  loading: boolean;
  busy: boolean;
  error: string;
} | null>(null);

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

/// Keep the visible rows in step after the editor wrote a work's fields.
function applyWorkFields(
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
  globalLibrary.value = patch(globalLibrary.value);
  globalRecordings.value = patch(globalRecordings.value);
  const series = seriesResult.value;
  if (series) {
    seriesResult.value = { ...series, library: patch(series.library ?? []) };
  }
}

/// The status filter: "any" plus the four values a status can take.
const MARK_STATUS_FILTERS = computed(() => [
  { value: null, title: t("Any status") },
  ...MARK_STATUSES.map((option) => ({ value: option.value, title: t(option.label) })),
]);

/// The status a row carries, in the language of the page.
function statusLabel(value?: string | null): string {
  const option = MARK_STATUSES.find((entry) => entry.value === value);
  return option ? t(option.label) : "—";
}

const MARK_STATUSES: { value: string; label: string }[] = [
  // The column and the filter field already name the concept, so the value
  // stays the bare state - "new", not "Status new". "New" is computed from a
  // work's arrival, so the editor offers the three states an account states;
  // the filter keeps all four.
  { value: "neu", label: "New" },
  { value: "schauen", label: "To watch" },
  { value: "gesehen", label: "Seen" },
  { value: "kein_interesse", label: "No interest" },
];

// What the mark editor accepts: a decision, not a default the collection
// computes anyway.
const MARK_EDITOR_STATUSES = MARK_STATUSES.filter((option) => option.value !== "neu");

async function openMarkEditor(row: {
  path?: string | null;
  name?: string | null;
  title?: string | null;
}): Promise<void> {
  const path = row.path ?? "";
  if (!path) return;
  markEditor.value = {
    path,
    name: row.name ?? row.title ?? path,
    key: "",
    rating: null,
    status: null,
    note: "",
    loading: true,
    busy: false,
    error: "",
  };
  try {
    const detail = await getLibraryMarkDetail(path);
    if (!markEditor.value || markEditor.value.path !== path) return;
    markEditor.value = {
      ...markEditor.value,
      key: detail.key,
      rating: detail.rating,
      status: detail.status,
      note: detail.note ?? "",
      loading: false,
    };
  } catch (error) {
    markEditor.value = { ...markEditor.value, loading: false, error: errorMessage(error) };
  }
}

async function saveMarkEditor(): Promise<void> {
  const editor = markEditor.value;
  if (!editor) return;
  editor.busy = true;
  editor.error = "";
  try {
    const saved = await setLibraryMarkDetail(editor.path, {
      rating: editor.rating,
      status: editor.status,
      note: editor.note.trim() || null,
    });
    applyWorkFields(saved.key, { rating: saved.rating, status: saved.status });
    markEditor.value = null;
  } catch (error) {
    editor.error = errorMessage(error);
  } finally {
    editor.busy = false;
  }
}

async function openLibraryMove(sources: string[], series: boolean, label: string): Promise<void> {
  if (!sources.length || session.value?.role !== "admin") return;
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
    const result = await moveLibrary(move.sources, libraryMoveTarget.value, move.series, move.series ? move.label : undefined);
    await refreshLibraryUndo();
    if (result.errors.length || result.skipped.length) {
      libraryMoveError.value = [...result.errors.map((item) => item.error), ...result.skipped.map((item) => item.reason)].join(" · ");
      const movedPaths = new Set(result.moved.map((item) => String(item.path ?? "")));
      libraryMove.value = { ...move, sources: move.sources.filter((source) => !movedPaths.has(source)) };
      if (result.moved.length) {
        await Promise.all([runGlobalSearch(), loadLibrary(), loadSeriesCatalog(true)]);
        if (move.series) await onLoadSeries();
      }
      return;
    }
    libraryMoveOpen.value = false;
    libraryMove.value = null;
    await Promise.all([runGlobalSearch(), loadLibrary(), loadSeriesCatalog(true)]);
    if (move.series) await onLoadSeries();
  } catch (error) {
    libraryMoveError.value = errorMessage(error);
  } finally {
    libraryMoveSaving.value = false;
  }
}

async function refreshLibraryUndo(): Promise<void> {
  if (session.value?.role !== "admin") {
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

async function undoLastLibraryMove(): Promise<void> {
  if (libraryUndoBusy.value) return;
  libraryUndoBusy.value = true;
  libraryUndoError.value = "";
  try {
    await undoLibraryMove();
    libraryUndoAvailable.value = false;
    libraryUndoCount.value = 0;
    await Promise.all([runGlobalSearch(), loadLibrary()]);
    if (seriesResult.value) await onLoadSeries();
  } catch (error) {
    libraryUndoError.value = errorMessage(error);
  } finally {
    libraryUndoBusy.value = false;
    await refreshLibraryUndo();
  }
}

// Antworten kommen in beliebiger Reihenfolge zurück: "wils" darf die später
// gestartete Suche nach "wilsberg" nicht überschreiben.
let librarySequence = 0;
let libraryLoadedAt = 0;
const libraryLoading = ref(false);
const libraryError = ref("");
// A rescan walks the media roots; the button shows how long it took, and an
// empty search triggers one automatically - once per query, not per keystroke.
const libraryRescanning = ref(false);
const libraryRescanNote = ref("");
const libraryAutoScanned = ref("");
const TRANSCODED_ROOTS = ["/media/transcoded/SD", "/media/transcoded/HD720", "/media/transcoded/HD1080"];

// One place decides which order the server may produce.
function librarySortKey(): string {
  if (librarySortField.value === "year") {
    return librarySortDescending.value ? "year-desc" : "year";
  }
  if (librarySortField.value === "episode") {
    // The counter, not the text: descending by name put "(999)" above "(1153)".
    return librarySortDescending.value ? "episode-desc" : "episode";
  }
  if (librarySortField.value === "title" && librarySortDescending.value) return "name-desc";
  if (librarySortField.value === "genre" || librarySortField.value === "log") {
    const field = librarySortField.value;
    return librarySortDescending.value ? `${field}-desc` : field;
  }
  // These values come from the persistent metadata index; ordering stays
  // provisional until its background backfill completes.
  const quality = ["length", "resolution", "audio", "errors", "recorded"] as const;
  const field = librarySortField.value as string | null;
  if (field && (quality as readonly string[]).includes(field)) {
    return librarySortDescending.value ? `${field}-desc` : field;
  }
  return "name";
}

async function loadLibrary(resetOffset = false): Promise<void> {
  if (resetOffset) libraryOffset.value = 0;
  const sequence = ++librarySequence;
  libraryLoading.value = true;
  libraryError.value = "";
  try {
    const [minText, maxText] = (libraryLengthRange.value ?? "").split("-");
    const minMinutes = minText ? Number.parseInt(minText, 10) : null;
    const maxMinutes = maxText ? Number.parseInt(maxText, 10) : null;
    const result = await getLibrary({
      q: libraryQuery.value.trim(),
      kind: libraryGenre.value,
      root: libraryRoot.value,
      logStatus: libraryStatus.value,
      markStatus: libraryMarkStatus.value,
      // The server order decides which rows are paged in; the column order below
      // decides how they are shown. Title is the one field both can provide.
      sort: librarySortKey(),
      fromDate: libraryFrom.value || null,
      toDate: libraryTo.value || null,
      yearFrom: Number(libraryYearFrom.value) || null,
      yearTo: Number(libraryYearTo.value) || null,
      minMinutes,
      maxMinutes,
      limit: libraryLimit.value,
      offset: libraryOffset.value,
    });
    // Eine neuere Suche hat übernommen - diese Antwort ist überholt.
    if (sequence !== librarySequence) return;
    libraryResult.value = result;
    libraryLoadedAt = Date.now();
    void saveLibraryCache({
      page: result,
      query: libraryQuery.value,
      genre: libraryGenre.value,
      root: libraryRoot.value,
      status: libraryStatus.value,
      from: libraryFrom.value,
      to: libraryTo.value,
      sort: librarySortField.value,
      descending: librarySortDescending.value,
      limit: libraryLimit.value,
    });
    await rescanWhenEmpty(sequence);
  } catch (error) {
    if (sequence !== librarySequence) return;
    libraryError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (sequence === librarySequence) libraryLoading.value = false;
  }
}

// A recording that arrived in the last hours is in the library index only after
// the next scan, so an empty result rescans the folders Avior-Go writes into and
// asks again - once per query, so a typo costs one walk and not one per letter.
async function rescanWhenEmpty(sequence: number): Promise<void> {
  const result = libraryResult.value;
  if (!result || result.total > 0 || (result.pending ?? []).length) return;
  const key = `${libraryQuery.value}|${libraryGenre.value}|${libraryRoot.value}|${libraryStatus.value}`;
  if (libraryAutoScanned.value === key) return;
  libraryAutoScanned.value = key;
  if (await rescanLibraryRoots(TRANSCODED_ROOTS, true) && sequence === librarySequence) {
    libraryResult.value = await getLibrary({
      q: libraryQuery.value.trim(),
      kind: libraryGenre.value,
      root: libraryRoot.value,
      logStatus: libraryStatus.value,
      sort: librarySortField.value === "title" && librarySortDescending.value ? "name-desc" : "name",
      fromDate: libraryFrom.value || null,
      toDate: libraryTo.value || null,
      limit: libraryLimit.value,
      offset: libraryOffset.value,
    });
  }
}

// The first load happens at startup, when the service may still be restarting.
// Opening the tab is the moment the operator expects data, so it retries there.
watch(activeTab, (tab) => {
  if (tab !== "library") return;
  // Die gepufferte Seite steht sofort; nachgeholt wird nur, was alt oder
  // gescheitert ist.
  if (!libraryResult.value || libraryError.value || Date.now() - libraryLoadedAt > 60_000) {
    void loadLibrary();
  }
});


function libraryPage(step: number): void {
  const total = libraryResult.value?.total ?? 0;
  const next = libraryOffset.value + step * libraryLimit.value;
  libraryOffset.value = Math.max(0, Math.min(next, Math.max(0, total - 1)));
  void loadLibrary();
}

// The server orders persistent metadata fields across the full index; while the
// backfill runs, it reports when a derived-field sort is provisional.
type LibrarySortField =
  | "title"
  | "episode"
  | "genre"
  | "recorded"
  | "resolution"
  | "audio"
  | "length"
  | "log"
  | "errors"
  | "rating"
  | "status"
  | "year";

// These fields have a server-side full-result order. Personal marks remain
// local because they are account-specific.
const SERVER_SORTED_FIELDS: LibrarySortField[] = [
  "title",
  "episode",
  "genre",
  "year",
  "length",
  "resolution",
  "audio",
  "log",
  "errors",
  "recorded",
];

/// The counter at the end of the series head: "Serie (1153) - Titel" -> 1153.
/// A season marker without a counter has none; it cannot be compared to one.
function episodeNumberInName(name: string): number | null {
  const head = name.split(" - ")[0] ?? "";
  const match = head.match(/\(\s*(\d{1,6})\s*\)\s*$/);
  return match ? Number(match[1]) : null;
}
const librarySortField = ref<LibrarySortField | null>(null);
const librarySortDescending = ref(false);

// Choosing "Episode" means "newest first"; everything else starts ascending.
watch(librarySortField, (field) => {
  if (!field) return;
  if (field === "episode") librarySortDescending.value = true;
  if (SERVER_SORTED_FIELDS.includes(field)) void loadLibrary(true);
});

/// The title header carries the third order the index can produce: newest
/// episode first. One control instead of a "Sort by" list beside the columns
/// that already sort themselves.
function sortLibraryBy(field: LibrarySortField): void {
  if (field === "title") {
    if (librarySortField.value === "title" && !librarySortDescending.value) {
      librarySortDescending.value = true;
      void loadLibrary(true);
      return;
    }
    if (librarySortField.value === "title" && librarySortDescending.value) {
      librarySortField.value = "episode";
      librarySortDescending.value = true;
      void loadLibrary(true);
      return;
    }
    librarySortField.value = "title";
    librarySortDescending.value = false;
    void loadLibrary(true);
    return;
  }
  if (librarySortField.value === field) {
    librarySortDescending.value = !librarySortDescending.value;
    // The direction is part of the server key, and the field did not change -
    // so the watcher below has nothing to do and this reload is the one.
    if (SERVER_SORTED_FIELDS.includes(field)) void loadLibrary(true);
    return;
  }
  // A different field: the watcher reloads, once.
  librarySortField.value = field;
  librarySortDescending.value = false;
}

function resolutionScore(value?: string | null): number {
  const match = (value ?? "").match(/(\d{3,4})x(\d{3,4})/);
  return match ? Number(match[1]) * Number(match[2]) : 0;
}

const visibleLibraryRows = computed(() => {
  const rows = [...(libraryResult.value?.recordings ?? [])];
  const field = librarySortField.value;
  // The service already ordered all hits by this field; re-sorting the page here
  // would put a different key on rows that were paged by the server's key. A
  // local column (marks) is not part of that order and is sorted below.
  if (libraryResult.value?.sort_applied && field && SERVER_SORTED_FIELDS.includes(field)) {
    return rows;
  }
  if (field) {
    const key = (row: (typeof rows)[number]): string | number => {
      switch (field) {
        case "genre":
          return row.genre ? row.genre.toLowerCase() : "\uffff";
        case "recorded":
          return row.recorded_at || "9999-99-99";
        case "resolution":
          return resolutionScore(row.resolution) || (row.width ?? 0) * (row.height ?? 0);
        case "audio":
          return row.audio || "";
        case "length":
          return row.duration_minutes ?? -1;
        case "log":
          return row.log_status && row.log_status !== "unknown"
            ? row.log_status.toLowerCase()
            : "\uffff";
        case "errors":
          return row.errors ?? -1;
        case "rating":
          return (
            row.rating ??
            (librarySortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
          );
        case "status":
          return (row.status ?? "").toLowerCase();
        case "year":
          // A row without a year sorts behind the dated ones, like the length.
          return row.year ?? -1;
        case "episode": {
          const number = episodeNumberInName(row.name);
          if (number !== null) return number;
          // Without a counter the row belongs behind the episodes in both
          // directions, so the filler depends on the direction.
          return librarySortDescending.value ? -1 : Number.MAX_SAFE_INTEGER;
        }
        default:
          return row.name.toLowerCase();
      }
    };
    rows.sort((left, right) => {
      const a = key(left);
      const b = key(right);
      const order = typeof a === "number" && typeof b === "number"
        ? a - b
        : String(a).localeCompare(String(b), "de");
      return librarySortDescending.value ? -order : order;
    });
    return rows;
  }
  return rows;
});
const librarySortLabel = computed(() => {
  const field = librarySortField.value;
  if (!field) return "";
  const result = libraryResult.value;
  const order = librarySortDescending.value ? "descending" : "ascending";
  const label = SERVER_SORTED_FIELDS.includes(field) ? t(field) : field;
  if (!SERVER_SORTED_FIELDS.includes(field)) {
    return t("Sorted by {field} ({order}) within the loaded rows.", { field: label, order: t(order) });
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
  return t("Sorted by {field} ({order}) within the loaded rows.", { field: label, order: t(order) });
});

const libraryGenres = computed(() => {
  const rows = libraryResult.value?.recordings ?? [];
  return [...new Set(rows.map((row) => row.genre).filter(Boolean))].sort();
});

// The metadata index supplies log facts for full-library filters and ordering.
// Title suggestions still use fragments because the full index is too large to send.
const libraryTitleSuggestions = ref<string[]>([]);
const librarySeriesSuggestions = ref<string[]>([]);
let librarySuggestTimer: ReturnType<typeof setTimeout> | null = null;

/// Typing searches as well as suggests: a field that only reacts to Enter looks
/// broken. The service answers a query over 67,000 names in under a second, and
/// the 300 ms pause keeps a fast typist from flooding it.
function refreshLibrarySuggestions(value: string): void {
  if (librarySuggestTimer) clearTimeout(librarySuggestTimer);
  // The raw text stays in the model, the trimmed one goes to the service:
  // assigning the trimmed value back removed the space just typed.
  const typed = value ?? "";
  const needle = typed.trim();
  if (needle.length < 2) {
    libraryTitleSuggestions.value = [];
    librarySeriesSuggestions.value = [];
    return;
  }
  librarySuggestTimer = setTimeout(() => {
    void getLibrarySuggestions(needle)
      .then((result) => {
        librarySeriesSuggestions.value = result.series ?? [];
        libraryTitleSuggestions.value = result.titles ?? [];
      })
      .catch(() => {
        librarySeriesSuggestions.value = [];
        libraryTitleSuggestions.value = [];
      });
    // The combobox updates its model on selection, not on every keystroke; the
    // search needs the typed text now - untrimmed, so the field keeps what was
    // typed. loadLibrary trims for the request.
    libraryQuery.value = typed;
    void loadLibrary(true);
  }, TYPING_PAUSE_MS);
}

// Series names first: typing "In aller" means the series, not one episode.
const librarySuggestionItems = computed(() => [
  ...librarySeriesSuggestions.value,
  ...libraryTitleSuggestions.value,
]);

const seriesNameSuggestions = ref<string[]>([]);

/// "In aller Freundschaft (1153) - Des Guten zu viel" -> "In aller Freundschaft".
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
let seriesSuggestTimer: ReturnType<typeof setTimeout> | null = null;

function refreshSeriesSuggestions(value: string): void {
  if (seriesSuggestTimer) clearTimeout(seriesSuggestTimer);
  const needle = (value ?? "").trim();
  if (needle.length < 2) {
    seriesNameSuggestions.value = [];
    return;
  }
  seriesSuggestTimer = setTimeout(() => {
    void getLibrarySuggestions(needle, 10)
      .then((result) => {
        // A service that predates the series list still answers titles; the
        // series name is their head, so the completion works either way.
        seriesNameSuggestions.value = result.series?.length
          ? result.series
          : seriesHeads(result.titles ?? []);
      })
      .catch(() => {
        seriesNameSuggestions.value = [];
      });
  }, TYPING_PAUSE_MS);
}

const libraryPageCount = computed(() => {
  const total = libraryResult.value?.total ?? 0;
  return Math.max(1, Math.ceil(total / libraryLimit.value));
});

const libraryPageNumber = computed(() =>
  Math.floor(libraryOffset.value / libraryLimit.value) + 1,
);

function clearLibraryFilters(): void {
  libraryQuery.value = "";
  libraryGenre.value = null;
  libraryRoot.value = null;
  libraryStatus.value = null;
  libraryMarkStatus.value = null;
  libraryFrom.value = "";
  libraryTo.value = "";
  libraryLengthRange.value = null;
  libraryYearFrom.value = "";
  libraryYearTo.value = "";
  librarySortField.value = null;
  librarySortDescending.value = false;
  void loadLibrary(true);
}

const seriesCatalogQuery = ref("");
const seriesCatalogGenre = ref<string | null>(null);
const seriesCatalogYearFrom = ref("");
const seriesCatalogYearTo = ref("");
const seriesCatalogMarkStatus = ref<string | null>(null);
const seriesCatalogFrom = ref("");
const seriesCatalogTo = ref("");
const seriesCatalogLimit = ref(100);
const seriesCatalogOffset = ref(0);
// The row size is not a filter: only a selection changes "X of Y series".
const seriesCatalogFilterActive = computed(() =>
  Boolean(
    seriesCatalogQuery.value.trim()
    || seriesCatalogGenre.value
    || seriesCatalogYearFrom.value
    || seriesCatalogYearTo.value
    || seriesCatalogMarkStatus.value
    || seriesCatalogFrom.value
    || seriesCatalogTo.value,
  ),
);
type SeriesCatalogSortField = "name" | "directory" | "seasons" | "episodes";
const seriesCatalogSortField = ref<SeriesCatalogSortField>("name");
const seriesCatalogSortDescending = ref(false);
const seriesCatalogResult = ref<SeriesCatalogResponse | null>(null);
const seriesCatalogLoading = ref(false);
const seriesCatalogError = ref("");
const seriesCatalogMetadataPresentation = computed(() =>
  metadataIndexPresentation(
    seriesCatalogResult.value?.metadata_index,
    seriesCatalogResult.value?.total_exact,
  ),
);
let seriesCatalogSequence = 0;

const seriesCatalogPageCount = computed(() =>
  Math.max(1, Math.ceil((seriesCatalogResult.value?.total ?? 0) / seriesCatalogLimit.value)),
);
const seriesCatalogPageNumber = computed(() =>
  Math.floor(seriesCatalogOffset.value / seriesCatalogLimit.value) + 1,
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
      q: seriesCatalogQuery.value.trim() || null,
      genre: seriesCatalogGenre.value,
      yearFrom: yearFrom !== null && Number.isFinite(yearFrom) ? yearFrom : null,
      yearTo: yearTo !== null && Number.isFinite(yearTo) ? yearTo : null,
      markStatus: seriesCatalogMarkStatus.value,
      fromDate: seriesCatalogFrom.value || null,
      toDate: seriesCatalogTo.value || null,
      sort: seriesCatalogSortKey(),
      limit: seriesCatalogLimit.value,
      offset: seriesCatalogOffset.value,
    });
    if (sequence !== seriesCatalogSequence) return;
    seriesCatalogResult.value = result;
  } catch (error) {
    if (sequence !== seriesCatalogSequence) return;
    seriesCatalogError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (sequence === seriesCatalogSequence) seriesCatalogLoading.value = false;
  }
}

function onSeriesCatalogFilterChange(): void {
  void loadSeriesCatalog(true);
}

let seriesCatalogQueryTimer: ReturnType<typeof setTimeout> | null = null;
function onSeriesCatalogQuery(): void {
  if (seriesCatalogQueryTimer) clearTimeout(seriesCatalogQueryTimer);
  seriesCatalogQueryTimer = setTimeout(() => {
    void loadSeriesCatalog(true);
  }, TYPING_PAUSE_MS);
}

function clearSeriesCatalogFilters(): void {
  seriesCatalogQuery.value = "";
  seriesCatalogGenre.value = null;
  seriesCatalogYearFrom.value = "";
  seriesCatalogYearTo.value = "";
  seriesCatalogMarkStatus.value = null;
  seriesCatalogFrom.value = "";
  seriesCatalogTo.value = "";
  void loadSeriesCatalog(true);
}

function seriesCatalogPage(step: number): void {
  const total = seriesCatalogResult.value?.total ?? 0;
  const next = seriesCatalogOffset.value + step * seriesCatalogLimit.value;
  seriesCatalogOffset.value = Math.max(0, Math.min(next, Math.max(0, total - 1)));
  void loadSeriesCatalog();
}

function openSeriesEpisodes(name: string): void {
  seriesName.value = name;
  librarySection.value = "series-episodes";
  void onLoadSeries();
}

watch([activeTab, librarySection], ([tab, section]) => {
  if (tab === "library" && section === "series") void loadSeriesCatalog();
});

// The series view answers one question the chat used to answer by collecting
// rows: which episodes of this series exist, which are planned, which air next.
const seriesName = ref("");
const seriesResult = ref<SeriesResponse | null>(null);
const seriesLoading = ref(false);
const seriesError = ref("");
const seriesLimit = ref(500);
// Every data table sorts by any column: one mechanism, one state per table, so
// sorting one list never reorders another. Missing values sort last.
type ListSort = { field: string; descending: boolean };
const listSort = ref<Record<string, ListSort>>({});

function toggleListSort(key: string, field: string): void {
  const current = listSort.value[key];
  listSort.value = {
    ...listSort.value,
    [key]: current?.field === field
      ? { field, descending: !current.descending }
      : { field, descending: false },
  };
}

/// The arrow a header shows, or null while another column of that table sorts.
function listSortIcon(key: string, field: string): string | null {
  const current = listSort.value[key];
  if (!current || current.field !== field) return null;
  return current.descending ? "mdi-arrow-down" : "mdi-arrow-up";
}

/// One table's rows in its current order; the accessor names the column.
function sortedRows<T>(
  key: string,
  rows: readonly T[],
  value: (row: T, field: string) => string | number | null | undefined,
): T[] {
  const order = listSort.value[key];
  if (!order) return [...rows];
  const factor = order.descending ? -1 : 1;
  return [...rows].sort((left, right) => {
    const a = value(left, order.field);
    const b = value(right, order.field);
    const aMissing = a === null || a === undefined || a === "";
    const bMissing = b === null || b === undefined || b === "";
    if (aMissing || bMissing) return aMissing === bMissing ? 0 : aMissing ? 1 : -1;
    if (typeof a === "number" && typeof b === "number") return (a - b) * factor;
    return String(a).localeCompare(String(b), "de") * factor;
  });
}

/// "12,4 s" - one decimal up to a minute, then minutes and seconds.
function formatSeconds(value?: number): string {
  if (!value || value < 0) return "";
  if (value < 60) return `${value.toFixed(1).replace(".", ",")} s`;
  const minutes = Math.floor(value / 60);
  const seconds = Math.round(value - minutes * 60);
  return `${minutes} min ${seconds} s`;
}

function useSuggestion(name: string) {
  seriesName.value = name;
  void onLoadSeries();
}

const sortedSeriesLibrary = computed(() =>
  sortedRows("seriesLibrary", seriesResult.value?.library ?? [], (row, field) => {
    switch (field) {
      case "number": return row.number;
      case "year": return row.year;
      case "recorded": return row.recorded_at;
      case "resolution": return row.resolution ? Number(row.resolution.split("x")[1]) : null;
      case "length": return row.duration_minutes;
      case "rating": return row.rating;
      case "status": return row.status;
      default: return row.episode;
    }
  }),
);

const sortedSeriesPlanned = computed(() =>
  sortedRows("seriesPlanned", seriesResult.value?.planned ?? [], (row, field) => {
    if (field === "channel") return row.channel;
    if (field === "title") return row.title;
    return row.start;
  }),
);

const sortedSeriesAirings = computed(() =>
  sortedRows("seriesAirings", seriesResult.value?.airing ?? [], (row, field) => {
    switch (field) {
      case "channel": return row.channel;
      case "title": return row.title;
      case "rule": return row.rule;
      case "plan": return row.plan;
      default: return row.start;
    }
  }),
);

const sortedIncludes = computed(() =>
  sortedRows("includes", includes.value, (row, field) => {
    switch (field) {
      case "kind": return row.kind;
      case "airings": return row.airings;
      case "next": return row.next_start;
      case "channel": return row.next_channel;
      case "plan": return row.next_plan;
      case "added": return row.created_at;
      default: return row.label;
    }
  }),
);

const sortedExclusions = computed(() =>
  sortedRows("exclusions", exclusions.value, (row, field) =>
    field === "identity" ? row.key : row.label,
  ),
);

const sortedRedundant = computed(() =>
  sortedRows("redundant", redundantExternal.value?.examples ?? [], (row, field) => {
    if (field === "start") return row.start;
    if (field === "reason") return row.reason;
    return row.title;
  }),
);

const sortedCaps = computed(() =>
  sortedRows("caps", timerGroups.value, (row, field) => {
    switch (field) {
      case "open": return row.identityKnown ? row.openCount : -1;
      case "dates": return row.serviceDates.join(", ");
      case "state":
        if (!row.identityKnown) return -1;
        if (row.cap === null) return 1;
        return row.openCount > row.cap ? 3 : row.openCount === row.cap ? 2 : 0;
      default: return row.label;
    }
  }),
);

const sortedPending = computed(() =>
  sortedRows("pending", libraryResult.value?.pending ?? [], (row, field) => {
    if (field === "recorded") return row.recorded_at;
    if (field === "rating") return row.rating;
    if (field === "status") return row.status;
    return row.name;
  }),
);

const sortedLog = computed(() =>
  sortedRows("log", logEntries.value, (row, field) => {
    switch (field) {
      case "level": return row.level;
      case "area": return row.area;
      case "message": return row.message;
      case "count": return row.occurrences;
      default: return row.last_seen_at;
    }
  }),
);

/// Seconds a run took, so the duration column sorts like a number.
function runSeconds(run: { started_at: string; finished_at: string | null }): number | null {
  if (!run.finished_at) return null;
  const seconds = (Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000;
  return Number.isFinite(seconds) ? seconds : null;
}

const sortedRuns = computed(() =>
  sortedRows("runs", runs.value, (row, field) => {
    switch (field) {
      case "duration": return runSeconds(row);
      case "status": return row.status;
      case "trigger": return row.trigger;
      case "added": return row.added;
      case "edited": return row.edited;
      case "deleted": return row.deleted;
      case "skipped": return row.skipped;
      case "managed": return row.managed_timers;
      case "events": return row.epg_events;
      case "library": return row.library_movies;
      default: return row.started_at;
    }
  }),
);

const sortedPhases = computed(() =>
  sortedRows("phases", Object.entries(runDetail.value?.sections ?? {}), (row, field) =>
    field === "seconds" ? row[1] : row[0],
  ),
);

const sortedOperations = computed(() =>
  sortedRows("operations", runDetail.value?.operations ?? [], (row, field) => {
    switch (field) {
      case "outcome": return row.status;
      case "movie": return row.movie_key;
      case "event": return row.event_key;
      default: return row.action;
    }
  }),
);

async function onLoadSeries() {
  const name = seriesName.value.trim();
  if (!name) return;
  seriesLoading.value = true;
  seriesError.value = "";
  try {
    const result = await getSeriesEpisodes(name, seriesLimit.value);
    seriesResult.value = result;
    // The field is a query; the answer knows the series. Show that name instead
    // of the typed episode title - "(1/2)" names the part, not the series.
    if (typeof result.series === "string" && result.series.trim()) {
      seriesName.value = result.series;
    }
  } catch (error) {
    seriesResult.value = null;
    seriesError.value = error instanceof Error ? error.message : String(error);
  } finally {
    seriesLoading.value = false;
  }
}

/// The play links of one answer: every tool it called may have carried rows with
/// a playback URL, and the operator wants them under the answer - not one click
/// deep inside a collapsed panel.
/// The recordings an answer found, one entry per file - not one chip per target.
/// The target is chosen once for the whole conversation; each entry then needs a
/// single "Play".
function answerRecordings(message: ChatMessage): {
  key: string;
  label: string;
  number: number | null;
  play: { name: string; url: string }[];
}[] {
  const entries = new Map<
    string,
    { key: string; label: string; number: number | null; play: { name: string; url: string }[] }
  >();
  for (const call of message.tool_calls ?? []) {
    const data = parsedResult(call);
    const rows = Array.isArray(data?.rows) ? data.rows : [];
    for (const row of rows) {
      if (!row) continue;
      const entry = row as Record<string, unknown>;
      const links = Array.isArray(entry.play) ? (entry.play as { name: string; url: string }[]) : [];
      if (!links.length) continue;
      const key = links[0].url;
      if (entries.has(key)) continue;
      entries.set(key, {
        key,
        label: String(entry.episode || entry.title || entry.name || "Recording"),
        number: typeof entry.number === "number" ? entry.number : null,
        play: links,
      });
    }
  }
  return [...entries.values()];
}

function playLinks(call: ChatToolCall): { url: string; label: string; platform: string }[] {
  const data = parsedResult(call);
  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const links: { url: string; label: string; platform: string }[] = [];
  for (const row of rows) {
    if (!row) continue;
    const entry = row as Record<string, unknown>;
    const label = String(entry.episode || entry.title || entry.name || "Abspielen");
    const targets = Array.isArray(entry.play) ? entry.play : [];
    for (const target of targets) {
      const item = target as Record<string, unknown>;
      if (typeof item.url === "string") {
        links.push({ url: item.url, label, platform: String(item.name || "") });
      }
    }
  }
  return links;
}

function prettyResult(result?: string): string {
  if (!result) return "";
  try {
    return JSON.stringify(JSON.parse(result), null, 2);
  } catch {
    return result;
  }
}

async function startChatReconcile(): Promise<void> {
  chatReconciling.value = true;
  chatError.value = "";
  try {
    const result = (await runChatReconcile()) as { took_seconds?: number };
    chatOffer.value = null;
    chatMessages.value = [
      ...chatMessages.value,
      {
        role: "assistant",
        content: `Lauf abgeschlossen in ${result?.took_seconds ?? "?"} Sekunden.`,
      },
    ];
    void refreshAll();
  } catch (error) {
    chatError.value = errorMessage(error);
  } finally {
    chatReconciling.value = false;
  }
}

function clearChat(): void {
  chatMessages.value = [];
  chatToolCalls.value = [];
  chatOffer.value = null;
  chatError.value = "";
}

/// Starts an empty thread. The running one is already archived - the next
/// answer creates a new entry.
function newChat(): void {
  clearChat();
  chatId.value = null;
  chatDeleteConfirm.value = false;
}

async function openChatPicker(): Promise<void> {
  chatPicker.value = true;
  chatPickerLoading.value = true;
  try {
    chatArchive.value = await getChats();
  } catch (error) {
    chatError.value = errorMessage(error);
  } finally {
    chatPickerLoading.value = false;
  }
}

async function continueArchivedChat(id: string): Promise<void> {
  chatPickerLoading.value = true;
  try {
    const thread = await getChat(id);
    chatMessages.value = thread.messages.map((message) => ({
      role: message.role,
      content: message.content,
      served_by: message.served_by,
      took_seconds: message.took_seconds,
      tool_calls: message.tool_calls,
    }));
    const last = thread.messages[thread.messages.length - 1];
    chatToolCalls.value = last?.tool_calls ?? [];
    chatOffer.value = null;
    chatError.value = "";
    chatId.value = thread.chat_id;
    chatPicker.value = false;
  } catch (error) {
    chatError.value = errorMessage(error);
  } finally {
    chatPickerLoading.value = false;
  }
}

async function deleteCurrentChat(): Promise<void> {
  if (!chatId.value) {
    newChat();
    return;
  }
  try {
    await deleteChat(chatId.value);
    newChat();
  } catch (error) {
    chatError.value = errorMessage(error);
  } finally {
    chatDeleteConfirm.value = false;
  }
}

async function openRun(runId: string): Promise<void> {
  runDialog.value = true;
  runLoading.value = true;
  runDetail.value = null;
  try {
    runDetail.value = await getRun(runId);
  } catch (error) {
    confirmAction(`Could not load the run: ${errorMessage(error)}`, true);
    runDialog.value = false;
  } finally {
    runLoading.value = false;
  }
}

function runDuration(run: RunSummary): string {
  if (!run.finished_at) return "—";
  const seconds = (Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000;
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  return seconds >= 60 ? `${Math.round(seconds / 60)} min` : `${Math.round(seconds)} s`;
}

// The EPG snapshot holds thousands of decisions; the overview does not read
// them, so they load when the planning tab opens instead of on every page load.
async function loadDecisions(): Promise<void> {
  await loadResource("decisions", getDecisions, (value) => {
    decisions.value = value;
  });
}

async function refreshAll(): Promise<void> {
  if (refreshing.value) return;
  refreshing.value = true;
  successMessage.value = "";
  try {
    // Status drives the progress display, so it is fetched on its own and
    // applied as soon as it arrives. Waiting for the slow timer list would make
    // the panel up to ten seconds stale, which is why an active stage looked
    // like a frozen "running".
    const statusTask = loadResource("status", getStatus, (value) => { status.value = value; });
    // A role only loads what its tabs use: the server refuses the rest, and a
    // wall of 403s in the request log looks like a broken page.
    const isAdmin = session.value?.role === "admin";
    const plansTimers = isAdmin || session.value?.role === "user_ti";
    await Promise.all([
      statusTask,
      // The configuration is readable for every role; only editing it needs an
      // administrator, and the tab for that is not shown to anybody else.
      loadResource("channels", getChannels, (value) => {
        channels.value = value;
        channelApiAvailable.value = true;
      }),
      // Skipped while the editor is open: a refresh every two minutes would
      // overwrite what is being typed and move the revision under the user.
      ...(configEditing.value
        ? []
        : [
            loadResource("config", loadConfig, (value) => {
              config.value = sanitizePublicConfig(value.config);
              configRevision.value = value.revision;
              configError.value = "";
            }),
          ]),
      ...(isAdmin
        ? [
            loadResource("history", getHistory, (value) => { history.value = value; }),
            loadResource("runs", getRuns, (value) => { runs.value = value; }),
          ]
        : []),
      loadResource("timers", getTimers, (value) => { timers.value = value; }),
      ...(plansTimers
        ? [
            loadResource("exclusions", getExclusions, (value) => { exclusions.value = value; }),
            loadResource("includes", getIncludes, (value) => { includes.value = value; }),
            loadDecisions(),
          ]
        : []),
    ]);
  } finally {
    refreshing.value = false;
  }
}

async function onExcludeTimer(timer: { timer_id: string }) {
  exclusionError.value = "";
  exclusionNotice.value = "";
  try {
    const result = await excludeTimer(timer.timer_id);
    confirmAction(
      result.timer_was_managed
        ? `"${result.label}" is excluded; the next scheduled cycle removes its timer.`
        : `"${result.label}" is excluded. The manual timer stays, because this service never deletes timers it does not own.`,
    );
    void refreshAll();
  } catch (error) {
    confirmAction(`Exclude failed: ${errorMessage(error)}`, true);
    exclusionError.value = errorMessage(error);
  }
}

async function onPurgeUnreported() {
  purging.value = true;
  exclusionError.value = "";
  exclusionNotice.value = "";
  try {
    const result = await purgeUnreportedTimers();
    confirmPurge.value = false;
    const failed = result.failed ? `, ${result.failed} could not be removed` : "";
    // Reporting both numbers makes a stale overview visible instead of silent.
    confirmAction(
      `${result.deleted} of ${result.candidates} timer(s) deleted${failed}. The next scheduled cycle recreates the airings that are still wanted.`,
      result.failed > 0 || result.deleted < result.candidates,
    );
    void refreshAll();
  } catch (error) {
    confirmAction(`Cleanup failed: ${errorMessage(error)}`, true);
    exclusionError.value = errorMessage(error);
  } finally {
    purging.value = false;
  }
}

async function onRemoveExclusion(key: string) {
  exclusionError.value = "";
  exclusionNotice.value = "";
  try {
    await removeExclusion(key);
    await refreshAll();
    exclusionNotice.value = `Exclusion "${key}" removed. The series may be scheduled again.`;
  } catch (error) {
    exclusionError.value = errorMessage(error);
  }
}

function isAllowed(channel: ChannelAvailability): boolean {
  return config.value?.channels.some((entry) => entry.channel_id === channel.channel.channel_id) ?? false;
}

function setAllowed(channel: ChannelAvailability, selected: boolean | null): void {
  if (!config.value) return;
  const channelId = channel.channel.channel_id;
  const existing = config.value.channels.find((entry) => entry.channel_id === channelId);
  const retained = config.value.channels.filter((entry) => entry.channel_id !== channelId);
  // Keep the settings that belong to the configured entry: the live channel
  // list only knows id, EPG id and name, and would drop resolution, pre-roll,
  // EPG timing and the format.
  if (selected) retained.push({ ...(existing ?? {}), ...channel.channel });
  config.value.channels = retained;
}

async function revealAddedEntry(selector: string, focusInput: boolean): Promise<void> {
  // The new element only exists after the list has re-rendered.
  await nextTick();
  const element = document.querySelector<HTMLElement>(selector);
  if (!element) return;
  element.scrollIntoView({ behavior: "smooth", block: "center" });
  element.classList.add("revealed");
  window.setTimeout(() => element.classList.remove("revealed"), 1800);
  // preventScroll: the smooth scroll above must not be undone by the caret.
  if (focusInput) element.querySelector<HTMLInputElement>("input")?.focus({ preventScroll: true });
}

async function addSearchPath(): Promise<void> {
  if (!config.value || !pathToAdd.value.trim()) return;
  const path = pathToAdd.value.trim();
  if (config.value.media.search_paths.includes(path)) {
    configError.value = `Search path is already configured: ${path}`;
    return;
  }
  config.value.media.search_paths.push(path);
  pathToAdd.value = "";
  configError.value = "";
  // The focus stays in the add field: the operator usually enters several paths.
  await revealAddedEntry(`[data-path-index="${config.value.media.search_paths.length - 1}"]`, false);
}

function removeSearchPath(index: number): void {
  config.value?.media.search_paths.splice(index, 1);
}

async function addRule(): Promise<void> {
  if (!config.value) return;
  // A filter that hides the new rule would look like a lost click.
  ruleSearch.value = "";
  const id = `film-rule-${Date.now()}`;
  config.value.film_rules.push({
    id,
    decision: "include",
    mode: "any",
    enabled: false,
    conditions: [{ field: "title", operator: "equals", value: "" }],
  });
  // The first thing to change is the id, so the caret starts there.
  await revealAddedEntry(`[data-rule-id="${CSS.escape(id)}"]`, true);
}

function askRemoveRule(index: number): void {
  const rule = config.value?.film_rules[index];
  if (!rule) return;
  pendingRuleDelete.value = { index, id: rule.id };
  deleteRuleDialog.value = true;
}

function confirmRemoveRule(): void {
  const pending = pendingRuleDelete.value;
  if (pending) config.value?.film_rules.splice(pending.index, 1);
  pendingRuleDelete.value = null;
  deleteRuleDialog.value = false;
}

function duplicateRule(index: number): void {
  const rule = config.value?.film_rules[index];
  if (!rule) return;
  ruleSearch.value = "";
  config.value?.film_rules.splice(index + 1, 0, {
    ...rule,
    id: `${rule.id}-copy`,
    enabled: false,
    conditions: rule.conditions.map((condition) => ({ ...condition })),
  });
}

function addCondition(rule: FilmRule): void {
  rule.conditions.push({ field: "title", operator: "equals", value: "" });
}

function removeCondition(rule: FilmRule, index: number): void {
  rule.conditions.splice(index, 1);
}

function applyYamlToForm(): void {
  try {
    config.value = sanitizePublicConfig(parseConfigYaml(configYaml.value));
    configError.value = "";
  } catch (error) {
    configError.value = errorMessage(error);
  }
}

async function reloadConfigFromDisk(): Promise<void> {
  try {
    const loaded = await loadConfig();
    config.value = sanitizePublicConfig(loaded.config);
    configRevision.value = loaded.revision;
    configBaseline.value = dumpConfig(config.value);
    configError.value = "";
  } catch (error) {
    configEditing.value = false;
    configError.value = errorMessage(error);
  }
}

async function onToggleConfigEditing(enabled: boolean | null): Promise<void> {
  if (enabled) {
    // Turning editing on reloads the file, so the form starts from what is
    // really on disk.
    await reloadConfigFromDisk();
    return;
  }
  if (configChanged.value) {
    // Stopping the editor would drop what was typed. Hold the switch on and
    // ask, exactly as leaving the tab does. The native toggle already flipped
    // the DOM, so the model has to be written back through a render for the
    // switch to follow; a bare assignment in this tick is batched away.
    configEditing.value = false;
    await nextTick();
    configEditing.value = true;
    leaveTarget.value = "edit";
    pendingTab.value = null;
    leaveDialog.value = true;
    return;
  }
  // Nothing typed: leave the mode and show the file as it is.
  await reloadConfigFromDisk();
}

async function saveConfiguration(): Promise<boolean> {
  saving.value = true;
  configError.value = "";
  successMessage.value = "";
  try {
    const parsed = sanitizePublicConfig(parseConfigYaml(configYaml.value));
    const result = await saveConfig(dumpConfig(parsed), configRevision.value);
    status.value = result.status;
    // The save changed the file: keep the new fingerprint and accept the typed
    // state as the new baseline, or the next save would look stale.
    if (result.revision) configRevision.value = result.revision;
    configBaseline.value = configYaml.value;
    await refreshAll();
    successMessage.value = "Configuration saved. The next scheduled cycle applies it to the timers.";
    return true;
  } catch (error) {
    const message = errorMessage(error);
    configError.value = message.includes("changed since")
      ? "The configuration file changed since this editor loaded it. Turn edit mode off and on again to reload it; your unsaved changes are then gone."
      : message;
    apiErrors.value = { ...apiErrors.value, config: configError.value };
    return false;
  } finally {
    saving.value = false;
    saveConfirmation.value = false;
  }
}

async function applyConfig(): Promise<void> {
  if (await saveConfiguration()) {
    // Leave edit mode before switching tabs; the guard would otherwise read
    // the just-saved form as unsaved work.
    configEditing.value = false;
    activeTab.value = "overview";
  }
}
async function runReconciliation(): Promise<void> {
  reconciling.value = true;
  try {
    status.value = await reconcileNow();
    await refreshAll();
  } catch (error) {
    apiErrors.value = { ...apiErrors.value, status: errorMessage(error) };
  } finally {
    reconciling.value = false;
  }
}

// A rule change touches neither the EPG snapshot nor the library, so the
// replan skips the fetch and the scan. The preview answers what the change
// would do without writing a timer.
const rulePlan = ref<{ mode: "preview" | "apply"; result: StatusResponse } | null>(null);
const rulePlanMode = ref<"preview" | "apply" | null>(null);

async function runRulePlan(dryRun: boolean): Promise<void> {
  const mode = dryRun ? "preview" : "apply";
  rulePlanMode.value = mode;
  rulePlan.value = null;
  try {
    const result = await replan(dryRun);
    rulePlan.value = { mode, result };
    if (!dryRun) {
      status.value = result;
      await refreshAll();
    }
  } catch (error) {
    apiErrors.value = { ...apiErrors.value, status: errorMessage(error) };
  } finally {
    rulePlanMode.value = null;
  }
}

/// Sizes in the unit the operator reads: MB below a gigabyte, else one decimal.
async function scanPools(): Promise<void> {
  poolLoading.value = true;
  poolError.value = "";
  poolMoveResult.value = null;
  try {
    const report = await getPoolReports();
    poolReports.value = report.tasks;
    poolLibraryAt.value = report.library_scanned_at ?? null;
    poolLibraryMovies.value = report.library_movies ?? 0;
    poolSelection.value = {};
    poolScanned.value = true;
  } catch (error) {
    poolError.value = error instanceof Error ? error.message : String(error);
  } finally {
    poolLoading.value = false;
  }
}

function poolKey(task: PoolTask): string {
  return `${task.kind}:${task.source}`;
}

function poolRows(task: PoolTask): string[] {
  // Select-all covers the list on screen: what the chip chose is what moves.
  if (task.kind === "short") {
    // The card lists up to three groups; "select all" covers what is on screen.
    const view = poolViewFor(task);
    if (view === "short") return (task.too_short ?? []).map((entry) => entry.stem);
    if (view === "duplicates") return (task.duplicates ?? []).map((entry) => entry.stem);
    if (view === "unique") return (task.unique ?? []).map((entry) => entry.stem);
    return [
      ...(task.too_short ?? []),
      ...(task.duplicates ?? []),
      ...(task.unique ?? []),
    ].map((entry) => entry.stem);
  }
  if (poolViewFor(task) === "duplicates") {
    return (task.duplicates ?? []).map((entry) => entry.stem);
  }
  if (poolViewFor(task) === "unique") {
    return (task.unique ?? []).map((entry) => entry.stem);
  }
  return [...(task.duplicates ?? []), ...(task.unique ?? [])].map((entry) => entry.stem);
}

/// Housekeeping tables sort like every other table: a column head toggles the
/// order, and each task keeps its own so one card does not move another.
type PoolSortField = "name" | "year" | "planned" | "recorded" | "missing" | "tolerance" | "audio" | "errors" | "size" | "verdict";
const poolSort = ref<Record<string, { field: PoolSortField; descending: boolean }>>({});

function togglePoolSort(key: string, field: PoolSortField): void {
  const current = poolSort.value[key];
  if (current && current.field === field) {
    poolSort.value = { ...poolSort.value, [key]: { field, descending: !current.descending } };
    return;
  }
  poolSort.value = { ...poolSort.value, [key]: { field, descending: false } };
}

function poolSortValue(entry: PoolEntry | ShortEntry, field: PoolSortField): string | number {
  const short = entry as ShortEntry;
  switch (field) {
    case "year":
      return entry.year ?? -1;
    case "planned":
      return short.planned_seconds ?? -1;
    case "recorded":
      return short.recorded_seconds ?? -1;
    case "missing":
      return short.shortfall_seconds ?? -1;
    case "tolerance":
      return short.tolerance_minutes ?? -1;
    case "audio":
      return (entry.audio ?? "").toLowerCase();
    case "errors":
      return entry.errors ?? -1;
    case "size":
      return entry.size ?? -1;
    case "verdict":
      // A row without a comparison sorts last, not first.
      return (entry.verdict ?? "\uffff").toLowerCase();
    default:
      return (entry.name || entry.title || "").toLowerCase();
  }
}

function sortPoolEntries<T extends PoolEntry | ShortEntry>(key: string, entries: T[]): T[] {
  const order = poolSort.value[key];
  if (!order) return entries;
  const factor = order.descending ? -1 : 1;
  return [...entries].sort((left, right) => {
    const a = poolSortValue(left, order.field);
    const b = poolSortValue(right, order.field);
    return a < b ? -factor : a > b ? factor : 0;
  });
}

/// One row per recording in a short pool. A file can be short and a duplicate at
/// the same time; two tables listed it twice, which read as two recordings.
type ShortRow = ShortEntry & Partial<PoolEntry>;

/// The rows of one card: every recording once, filtered by the chosen chip.
function taskRows(task: PoolTask): ShortRow[] {
  const merged = new Map<string, ShortRow>();
  for (const entry of task.too_short ?? []) merged.set(entry.stem, { ...entry });
  for (const entry of task.duplicates ?? []) {
    merged.set(entry.stem, { ...(merged.get(entry.stem) ?? {}), ...entry } as ShortRow);
  }
  for (const entry of task.unique ?? []) {
    if (!merged.has(entry.stem)) merged.set(entry.stem, { ...entry } as ShortRow);
  }
  const view = poolViewFor(task);
  // The groups come from the server lists, not from a field: a row listed as
  // unique still names the library copy it matched, and keying on that would
  // put it into the duplicates view.
  const duplicates = new Set((task.duplicates ?? []).map((entry) => entry.stem));
  const unique = new Set((task.unique ?? []).map((entry) => entry.stem));
  const rows = [...merged.values()].filter((entry) => {
    if (view === "short") return (entry.shortfall_seconds ?? 0) > 0;
    if (view === "duplicates") return duplicates.has(entry.stem);
    if (view === "unique") return unique.has(entry.stem);
    return true;
  });
  const order = poolSort.value[`${poolKey(task)}:${task.kind === "short" ? "short" : "duplicates"}`];
  if (!order) return rows;
  const factor = order.descending ? -1 : 1;
  return rows.sort((left, right) => {
    const a = poolSortValue(left, order.field);
    const b = poolSortValue(right, order.field);
    return a < b ? -factor : a > b ? factor : 0;
  });
}

function poolSorted(task: PoolTask, kind: "short" | "duplicates" | "unique"): (PoolEntry | ShortEntry)[] {
  const key = `${poolKey(task)}:${kind}`;
  if (kind === "short") return sortPoolEntries(key, task.too_short ?? []);
  if (kind === "duplicates") return sortPoolEntries(key, task.duplicates ?? []);
  return sortPoolEntries(key, task.unique ?? []);
}

function poolSelectionFor(task: PoolTask): string[] {
  return poolSelection.value[poolKey(task)] ?? [];
}

function togglePoolStem(task: PoolTask, stem: string): void {
  const key = poolKey(task);
  const current = poolSelection.value[key] ?? [];
  poolSelection.value = {
    ...poolSelection.value,
    [key]: current.includes(stem) ? current.filter((entry) => entry !== stem) : [...current, stem],
  };
}

function toggleAllPool(task: PoolTask): void {
  const key = poolKey(task);
  const rows = poolRows(task);
  const current = poolSelection.value[key] ?? [];
  poolSelection.value = { ...poolSelection.value, [key]: current.length === rows.length ? [] : rows };
}

function poolSelectedSize(task: PoolTask): number {
  const rows = new Map<string, PoolEntry | ShortEntry>();
  const entries = task.kind === "short"
    ? [...(task.too_short ?? []), ...(task.duplicates ?? []), ...(task.unique ?? [])]
    : [...(task.duplicates ?? []), ...(task.unique ?? [])];
  for (const entry of entries) rows.set(entry.stem, entry);
  const selected = new Set(poolSelectionFor(task));
  return [...rows.values()]
    .filter((entry) => selected.has(entry.stem))
    .reduce((sum, entry) => sum + entry.size, 0);
}

// The button names the destination by its last segment: "Manual", "re_encode".
function moveTargetName(task: PoolTask): string {
  const target = (task.move_target ?? "").replace(/[\\/]+$/, "");
  return target.split(/[\\/]/).pop() || target;
}

async function applyPoolMove(task: PoolTask): Promise<void> {
  poolMoving.value = true;
  poolError.value = "";
  try {
    const result = await movePoolRecordings(
      task.kind,
      task.source,
      poolSelectionFor(task),
      poolMoveMode.value,
    );
    poolMoveTask.value = null;
    await scanPools();
    poolMoveResult.value = {
      moved: result.moved.length,
      freed: result.freed,
      skipped: [
        ...result.skipped.map((entry) => `${entry.stem}: ${entry.reason}`),
        ...result.errors.map((entry) => `${entry.stem}: ${entry.error}`),
      ],
    };
  } catch (error) {
    poolError.value = error instanceof Error ? error.message : String(error);
  } finally {
    poolMoving.value = false;
  }
}

function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = Math.round(seconds % 60);
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

const globalTimerHits = computed(() => {
  const needle = globalQuery.value.trim();
  if (!needle) return [] as TimerRecord[];
  const seen = new Set<string>();
  const hits: TimerRecord[] = [];
  for (const timer of [...(timers.value.managed ?? []), ...(timers.value.external ?? [])]) {
    if (!matchesQuery(`${timer.title} ${timer.subtitle ?? ""} ${timer.file_name ?? ""}`, needle)) continue;
    if (seen.has(timer.timer_id)) continue;
    seen.add(timer.timer_id);
    hits.push(timer);
  }
  return hits.sort((left, right) => left.start.localeCompare(right.start)).slice(0, 20);
});

/// How long a pause in typing waits before a request goes out. One value for
/// every field: a search that fires after 250 ms in one place and 300 ms in
/// another reads as inconsistency, and half a second is the pause a typist
/// actually takes between two words.
const TYPING_PAUSE_MS = 500;
let globalTimer: number | undefined;
// Typing fires one request per pause, and the answers arrive in any order: the
// answer to "ext:m" could land after the one for "ext:mp4" and leave an empty
// list under a full query. A newer search wins; the older answer is dropped.
let globalSequence = 0;
// The server answers the filters and pages them; the table shows one page.
// The overview pages like the library does; the operator picks how many rows a
// page carries instead of living with a fixed hundred.
const globalLimit = ref(100);
const GLOBAL_PAGE_SIZES = [50, 100, 200, 500];
const globalPage = ref(0);
const globalTotal = ref(0);
const globalMetadataIndex = ref<LibraryResponse["metadata_index"]>();
const globalTotalExact = ref(true);
const globalMetadataPresentation = computed(() =>
  metadataIndexPresentation(globalMetadataIndex.value, globalTotalExact.value),
);
// Whether the returned order covers every hit (server-ordered) or only the page.
const globalSortApplied = ref(true);
const globalSortLimited = ref(false);

function onGlobalQuery(value: string | null): void {
  // v-model and a second @update:model-value listener compile to the same prop;
  // the explicit one wins and the model never changes. One handler does both.
  globalQuery.value = value ?? "";
  // A new needle is page one. Keeping the old page asked for rows 100+ of an
  // answer that has five: the count said five, the table stayed empty, and the
  // pager was gone because a single page needs none.
  void runGlobalSearch(true);
}


// The metadata index supplies derived fields for the full result; its order is
// provisional only while background enrichment is incomplete.
const GLOBAL_SERVER_SORTED: GlobalSortField[] = [
  "name",
  "episode",
  "genre",
  "year",
  "recorded",
  "length",
  "audio",
];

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
      return row.year ?? (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER);
    case "genre":
      return row.genre ? row.genre.toLowerCase() : "\uffff";
    case "recorded":
      return row.recorded_at ?? "";
    case "length":
      return row.duration_minutes ?? -1;
    case "audio":
      // Rows without a log carry no codec; they sort behind the known ones.
      return (row.audio ?? "").toLowerCase();
    case "rating":
      return (
        row.rating ??
        (globalSortDescending.value ? Number.MIN_SAFE_INTEGER : Number.MAX_SAFE_INTEGER)
      );
    case "status":
      return (row.status ?? "").toLowerCase();
    default:
      return (row.name ?? "").toLowerCase();
  }
}

function globalSort(rows: LibraryRow[]): LibraryRow[] {
  // The service already ordered every hit by the chosen field; ordering the page
  // again would page by one key and display another. A local column (marks) is
  // not in the service's order and stays sorted here.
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
  return t("Sorted by {field} ({order}) within the loaded rows.", { field: t(field), order: t(order) });
});

// The server filtered and paged already; only the order the table offers within
// the page is still local.
const globalLibraryRows = computed(() => globalSort(globalLibrary.value));
const globalRecordingRows = computed(() => globalSort(globalRecordings.value));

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
  if (GLOBAL_SERVER_SORTED.includes(field)) void runGlobalSearch(true);
  // The index can order by name and by the episode counter for every hit, so the
  // server picks the page. The other columns only exist after reading each
  // file's log, so they order what is loaded.
  if (globalServerSort()) void runGlobalSearch(true);
}

// Choosing "Episode" means "newest first", and the order is a server question:
// the list is paged, so the first page must already hold the newest episodes.
watch(globalSortField, (field) => {
  if (field !== "episode") return;
  globalSortDescending.value = true;
  void runGlobalSearch(true);
});

// "0 von 90" tells the operator that a filter - not the index - hides the hits.
function globalFilteredLabel(shown: number, total: number): string {
  return shown === total ? String(shown) : `${shown} / ${total}`;
}

// Every filter is a question to the server, so a change re-reads page one.
function onGlobalFilter(): void {
  void runGlobalSearch(true);
}

function clearGlobalFilters(): void {
  globalFrom.value = "";
  globalTo.value = "";
  globalGenre.value = null;
  globalMinMinutes.value = "";
  globalMaxMinutes.value = "";
  globalYearFrom.value = "";
  globalYearTo.value = "";
  globalMarkStatus.value = null;
  void runGlobalSearch(true);
}

// The date range applies to a timer's start; genre and length do not exist there.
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

// The overview shows the same table as the timer list, with its own order.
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
  sortTimerRows([...globalTimerRows.value], overviewTimerSortField.value, overviewTimerSortDescending.value),
);

const globalHasFilters = computed(
  () =>
    Boolean(globalFrom.value || globalTo.value || globalGenre.value) ||
    Boolean(globalMinMinutes.value.trim() || globalMaxMinutes.value.trim()) ||
    Boolean(globalYearFrom.value.trim() || globalYearTo.value.trim()) ||
    // A status alone is a question too: every film this account has marked.
    Boolean(globalMarkStatus.value),
);

async function runGlobalSearch(resetPage = false): Promise<void> {
  const needle = globalQuery.value.trim();
  globalError.value = "";
  if (resetPage && globalPage.value !== 0) globalPage.value = 0;
  // A date range without a title is a question too ("what arrived in October").
  // Only an empty search without any filter clears the list.
  if (!needle && !globalHasFilters.value) {
    globalSequence += 1;
    globalLibrary.value = [];
    globalRecordings.value = [];
    globalTotal.value = 0;
    globalMetadataIndex.value = undefined;
    globalTotalExact.value = true;
    return;
  }
  if (globalTimer) clearTimeout(globalTimer);
  const sequence = ++globalSequence;
  globalTimer = window.setTimeout(async () => {
    if (sequence !== globalSequence) return;
    globalLoading.value = true;
    try {
      // Filters, ordering and paging use the persistent metadata index; only
      // the bounded page is sent to the browser.
      const result = await getLibrary({
        q: needle,
        sort: globalServerSort(),
        limit: globalLimit.value,
        offset: globalPage.value * globalLimit.value,
        genre: globalGenre.value?.trim() || null,
        fromDate: globalFrom.value || null,
        toDate: globalTo.value || null,
        minMinutes: globalMinMinutes.value.trim() ? Number(globalMinMinutes.value) : null,
        maxMinutes: globalMaxMinutes.value.trim() ? Number(globalMaxMinutes.value) : null,
        yearFrom: globalYearFrom.value.trim() ? Number(globalYearFrom.value) : null,
        yearTo: globalYearTo.value.trim() ? Number(globalYearTo.value) : null,
        markStatus: globalMarkStatus.value,
        pending: true,
      });
      if (sequence !== globalSequence) return;
      globalLibrary.value = result.recordings;
      globalRecordings.value = result.pending ?? [];
      globalTotal.value = result.total;
      globalMetadataIndex.value = result.metadata_index;
      globalTotalExact.value = result.total_exact ?? true;
      globalSortApplied.value = result.sort_applied ?? true;
      globalSortLimited.value = result.sort_limited ?? false;
    } catch (error) {
      if (sequence !== globalSequence) return;
      globalError.value = error instanceof Error ? error.message : String(error);
    } finally {
      if (sequence === globalSequence) globalLoading.value = false;
    }
  }, TYPING_PAUSE_MS);
}

const globalPageCount = computed(() =>
  Math.max(1, Math.ceil(globalTotal.value / globalLimit.value)),
);

function globalGoToPage(page: number): void {
  globalPage.value = Math.max(0, Math.min(page, globalPageCount.value - 1));
  void runGlobalSearch();
}

// The recovery path: every configured root, not just the transcoded folders.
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
    libraryError.value = error instanceof Error ? error.message : String(error);
  } finally {
    libraryRescanning.value = false;
  }
}

async function rescanLibraryRoots(roots: string[], automatic: boolean): Promise<boolean> {
  if (libraryRescanning.value) return false;
  libraryRescanning.value = true;
  libraryRescanNote.value = "";
  try {
    const result = await rescanLibrary(roots);
    libraryRescanNote.value = automatic
      ? t("Nothing found — rescanned the transcoded folders: {count} recordings in {seconds} s.", {
          count: result.movies,
          seconds: result.seconds,
        })
      : t("Rescanned {count} roots: {movies} recordings in {seconds} s.", {
          count: result.roots.length,
          movies: result.movies,
          seconds: result.seconds,
        });
    return true;
  } catch (error) {
    libraryError.value = error instanceof Error ? error.message : String(error);
    return false;
  } finally {
    libraryRescanning.value = false;
  }
}

async function rescanLibraryManually(): Promise<void> {
  if (await rescanLibraryRoots([], false)) await loadLibrary(false);
}

function formatBytes(bytes: number): string {
  if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(2)} TB`;
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  // Logs and text files are a few kilobytes; "0 MB" would read like an empty file.
  if (bytes >= 1e6) return `${Math.round(bytes / 1e6)} MB`;
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`;
  return `${bytes} B`;
}

function formatDate(value: string | null | undefined): string {
  return value ? formatServiceTime(value, config.value?.timer.timezone ?? "Europe/Berlin") : "Not run yet";
}

function actionColor(action: string): string {
  if (action === "include" || action === "add" || action === "keep" || action === "committed") return "success";
  if (action === "exclude" || action === "skip" || action === "delete") return "secondary";
  if (action === "failed" || action === "unresolved") return "error";
  return "warning";
}

// The chat is archived on the server, so reopening the page must not look like
// the conversation is gone: the newest thread comes back by itself.
async function restoreLastChat(): Promise<void> {
  try {
    const [newest] = await getChats();
    if (newest) await continueArchivedChat(newest.chat_id);
  } catch {
    // A missing archive is not an error worth showing; the tab stays empty.
  }
}

// The app is unusable until the state is there. A reload uses what the last boot
// answered (IndexedDB) and refreshes behind it, so F5 is instant and does not pull
// the whole service state again.
const initialLoading = ref(true);

async function hydrateThenRefresh(): Promise<void> {
  const cached = await loadBootCache();
  if (cached) {
    if (cached.status) status.value = cached.status as typeof status.value;
    if (cached.channels) channels.value = cached.channels as typeof channels.value;
    if (cached.decisions) decisions.value = cached.decisions as typeof decisions.value;
    if (cached.timers) timers.value = cached.timers as typeof timers.value;
    if (cached.history) history.value = cached.history as typeof history.value;
    if (cached.runs) runs.value = cached.runs as typeof runs.value;
    if (cached.includes) includes.value = cached.includes as typeof includes.value;
    if (cached.exclusions) exclusions.value = cached.exclusions as typeof exclusions.value;
    if (cached.config) {
      config.value = sanitizePublicConfig(cached.config as AppConfig);
    }
    initialLoading.value = false;
  }
  await refreshAll();
  initialLoading.value = false;
  void reportBoot();
  void saveBootCache({
    savedAt: new Date().toISOString(),
    status: status.value,
    channels: channels.value,
    decisions: decisions.value,
    timers: timers.value,
    history: history.value,
    runs: runs.value,
    includes: includes.value,
    exclusions: exclusions.value,
    config: config.value,
  });
}

interface LibraryCache {
  page: LibraryResponse;
  query?: string;
  genre?: string | null;
  root?: string | null;
  status?: string | null;
  from?: string;
  to?: string;
  sort?: LibrarySortField | null;
  descending?: boolean;
  limit?: number;
}

async function hydrateLibraryFromCache(): Promise<void> {
  const cached = await loadLibraryCache<LibraryCache>();
  if (!cached?.page || libraryResult.value) return;
  // Die Filter gehören zum Bild: sonst stünde nach F5 ein leeres Feld über den
  // Zeilen der letzten Suche.
  libraryQuery.value = cached.query ?? "";
  libraryGenre.value = cached.genre ?? null;
  libraryRoot.value = cached.root ?? null;
  libraryStatus.value = cached.status ?? null;
  libraryFrom.value = cached.from ?? "";
  libraryTo.value = cached.to ?? "";
  librarySortField.value = cached.sort ?? null;
  librarySortDescending.value = cached.descending ?? false;
  libraryLimit.value = cached.limit ?? 100;
  libraryResult.value = cached.page;
  libraryLoadedAt = Date.now();
}

function startPolling(): void {
  if (refreshTimer || statusTimer) return;
  // The full refresh pulls the timer list and every decision. Thirty seconds
  // kept DVBMS busy enough to time out on its own timer list, so the heavy
  // resources refresh on a slower clock; the status poll below stays fast.
  refreshTimer = setInterval(() => { void refreshAll(); }, 120_000);
  // Status is cheap and carries the stage. Polling it on its own keeps the
  // progress band current instead of waiting for the slow timer list.
  statusTimer = setInterval(() => {
    void loadResource("status", getStatus, (value) => { status.value = value; });
  }, 3_000);
}

onMounted(async () => {
  // A log entry's link is also a URL: reopening it lands on the same row.
  if (typeof window !== "undefined" && window.location.search.includes("goto=")) {
    openLogTarget(`/?${window.location.search.replace(/^\?/, "")}`);
  }
  session.value = await fetchSession();
  authReady.value = true;
  if (session.value === null) return;
  if (session.value.must_change_password) return;
  startPolling();
  await onSignedIn(session.value);
});

onBeforeUnmount(() => {
  if (refreshTimer) clearInterval(refreshTimer);
  if (statusTimer) clearInterval(statusTimer);
});
</script>

<template>
  <div v-if="!authReady" class="boot-overlay">
    <v-progress-circular indeterminate color="primary" />
    <strong>{{ t("Loading the data") }}</strong>
  </div>
  <AuthGate v-else-if="!session || session.must_change_password" @signed-in="onSignedIn" />
  <v-app v-else>
    <v-main>
      <div class="app-shell">
        <header class="topbar">
          <div class="brand-lockup">
            <div class="brand-mark"><v-icon icon="mdi-television-play" size="24" /></div>
            <div>
              <h1>{{ t("Avior Mediamanagement") }} <span class="eyebrow">{{ t("Recording automation and library") }}</span></h1>
            </div>
          </div>
          <div class="topbar-actions">
            <v-chip :color="connectionColor" variant="tonal" prepend-icon="mdi-lan-connect">{{ t("DVBMS {state}", { state: connectionLabel }) }}</v-chip>
            <v-chip :color="aviorColor" variant="tonal" prepend-icon="mdi-database-cog-outline">{{ t("Avior DB {state}", { state: aviorLabel }) }}</v-chip>
            <v-chip :color="statusColor" variant="tonal" prepend-icon="mdi-circle-medium">{{ t(status?.status ?? "not-run") }}</v-chip>
            <v-btn-toggle
              :model-value="locale"
              density="compact"
              variant="outlined"
              divided
              mandatory
              class="locale-switch"
              @update:model-value="(value) => value && setLocale(value)"
            >
              <v-btn v-for="entry in LOCALES" :key="entry.value" :value="entry.value" size="small" :title="entry.label">
                {{ entry.short }}
              </v-btn>
            </v-btn-toggle>
            <span v-if="session?.deploy" class="build-chip" :title="t('Deploy') + ' · ' + t('Library version')">
              {{ session.deploy }}<template v-if="session.library"> · {{ session.library }}</template>
            </span>
            <v-chip v-if="session" variant="tonal" prepend-icon="mdi-account-circle-outline">
              {{ session.username }} · {{ t(roleLabel(session.role)) }}
            </v-chip>
            <v-btn icon="mdi-logout" variant="text" :title="t('Sign out')" :aria-label="t('Sign out')" @click="signOut" />
            <v-btn icon="mdi-refresh" variant="text" :loading="refreshing" :aria-label="t('Refresh all data')" @click="refreshAll" />
          </div>
        </header>

        <div v-if="status?.status === 'running'" class="run-band">
          <v-progress-linear indeterminate color="primary" height="3" />
          <div class="run-band-body">
            <span class="run-band-stage">{{ t(status?.phase || "starting") }}</span>
            <span v-if="status?.phase_detail" class="run-band-detail">{{ status.phase_detail }}</span>
            <span v-if="status?.phase_since" class="run-band-since">{{ phaseElapsed }}</span>
          </div>
        </div>

        <v-alert v-if="problemList.length" class="message-alert" type="warning" variant="tonal" density="comfortable">
          <div class="alert-title">{{ t("Some service data could not be refreshed.") }}</div>
          <div v-for="problem in problemList" :key="problem.area" class="alert-line">
            <strong>{{ problem.area }}:</strong> {{ problem.message }}
            <span v-if="lastUpdated[problem.area]"> {{ t("Last successful refresh: {when}.", { when: formatDate(lastUpdated[problem.area]) }) }}</span>
            <span v-else> {{ t("No successful response yet.") }}</span>
          </div>
        </v-alert>
        <v-snackbar v-model="actionSnackbar" :color="actionError ? 'error' : 'success'" :timeout="6000" location="top">
          {{ actionMessage }}
        </v-snackbar>

        <v-alert v-if="successMessage" class="message-alert" type="success" variant="tonal" closable @click:close="successMessage = ''">
          {{ successMessage }}
        </v-alert>

        <v-alert v-if="status?.last_error" type="error" variant="tonal" class="run-error" density="compact">
          <div class="run-error-title">{{ status.last_error }}</div>
          <v-expansion-panels v-if="status.last_error_detail" variant="accordion" class="error-detail">
            <v-expansion-panel :title="t('Details')" elevation="0">
              <v-expansion-panel-text>
                <pre class="error-trace">{{ status.last_error_detail }}</pre>
              </v-expansion-panel-text>
            </v-expansion-panel>
          </v-expansion-panels>
        </v-alert>

        <v-alert v-if="session?.role === 'admin' && libraryUndoAvailable" type="info" variant="tonal" density="compact" class="run-error">
          {{ t("The last media move can be undone ({count} items).", { count: libraryUndoCount }) }}
          <v-btn size="small" variant="text" :loading="libraryUndoBusy" @click="undoLastLibraryMove">{{ t("Undo last move") }}</v-btn>
          <span v-if="libraryUndoError" class="error">{{ libraryUndoError }}</span>
        </v-alert>

        <v-overlay :model-value="initialLoading" class="boot-overlay" persistent>
          <div class="boot-card">
            <div class="boot-head">
              <v-progress-circular indeterminate color="primary" size="28" width="3" />
              <div class="boot-text">
              <strong>{{ t("Loading the data") }}</strong>
                <span class="muted small-note">{{ t("Each line is one area; a failure stays readable here and in the log.") }}</span>
              </div>
            </div>
              <ul class="boot-list">
                <li v-for="area in bootAreas" :key="area.key" :class="`boot-line-${area.state}`">
                  <v-icon
                    :icon="area.state === 'done' ? 'mdi-check-circle-outline' : area.state === 'error' ? 'mdi-alert-circle-outline' : 'mdi-progress-clock'"
                    size="14"
                  />
                  <span class="boot-area">{{ area.label }}</span>
                  <span class="boot-meta">{{ area.state === 'loading' ? '…' : `${area.ms} ms` }}</span>
                  <span v-if="area.error" class="boot-error">{{ area.error }}</span>
                </li>
              </ul>
          </div>
        </v-overlay>

        <v-tabs v-model="activeTab" class="section-tabs" color="primary" align-tabs="start" show-arrows>
          <v-tab v-for="tab in visibleTabs" :key="tab.value" :value="tab.value" :prepend-icon="tab.icon">{{ t(tab.title) }}</v-tab>
        </v-tabs>

        <v-window v-model="activeTab" class="content-window">
          <v-window-item value="overview">
            <section class="section-heading">
              <div>
                <div class="heading-line"><h2>{{ t("System overview") }} <span class="eyebrow">{{ t("Automatic selection") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("Monitoring and policy status. Matching events proceed automatically; no per-event approval is required.") }}</div></v-card>
                </v-menu></div>
              </div>
              <div class="heading-actions">
                <!-- What is being read right now sits left of the action it
                     informs: a search, or the areas a refresh is reloading. -->
                <div v-if="globalLoading || pendingAreas.length" class="search-status">
                  <v-progress-circular indeterminate size="12" width="2" color="primary" />
                  <span v-if="globalLoading">{{ t("Searching the library and the recording drive …") }}</span>
                  <span v-else>{{ t("Updating {areas} …", { areas: pendingLabel }) }}</span>
                </div>
                <v-btn
                  color="primary"
                  prepend-icon="mdi-sync"
                  :loading="reconciling"
                  :title="t('Fetches the EPG, scans the library, applies the rules and writes the timers.')"
                  @click="runReconciliation"
                >{{ t("Run full cycle") }}</v-btn>
              </div>
            </section>


            <v-card class="content-card global-search">
              <div class="card-heading">
                <div>
                  <h3>{{ t("Library, recording drive and timers") }} <span class="eyebrow">{{ t("Search everywhere") }}</span></h3>
                </div>
              </div>
              <div class="filter-grid global-filters">
                <!-- The search field shares the line with its filters: a field
                     across the whole card pushed the rows it filters below it. -->
                <v-text-field
                  :model-value="globalQuery"
                  :label="t('Title, series or file name')"
                  class="filter-wide"
                  density="compact"
                  hide-details
                  clearable
                  prepend-inner-icon="mdi-magnify"
                  :loading="globalLoading"
                  @update:model-value="onGlobalQuery"
                />
                <DateField :model-value="globalFrom" :label="t('Recorded from')" class="filter-date" @update:model-value="(value) => { globalFrom = value; onGlobalFilter(); }" />
                <DateField :model-value="globalTo" :label="t('Recorded to')" class="filter-date" @update:model-value="(value) => { globalTo = value; onGlobalFilter(); }" />
                <v-select v-model="globalGenre" :items="globalGenres" :label="t('Genre')" class="filter-genre" density="compact" hide-details clearable @update:model-value="onGlobalFilter" />
                <v-text-field v-model="globalMinMinutes" type="number" min="0" suffix="min" :label="t('Duration from')" class="filter-narrow" density="compact" hide-details @update:model-value="onGlobalFilter" />
                <v-text-field v-model="globalMaxMinutes" type="number" min="0" suffix="min" :label="t('Duration to')" class="filter-narrow" density="compact" hide-details @update:model-value="onGlobalFilter" />
                <v-text-field v-model="globalYearFrom" type="number" min="1888" :label="t('Year from')" class="filter-year" density="compact" hide-details @update:model-value="onGlobalFilter" />
                <v-text-field v-model="globalYearTo" type="number" min="1888" :label="t('Year to')" class="filter-year" density="compact" hide-details @update:model-value="onGlobalFilter" />
                <v-select
                  v-model="globalMarkStatus"
                  class="filter-status"
                  :items="MARK_STATUS_FILTERS"
                  item-title="title"
                  item-value="value"
                  :label="t('Mark status')"
                  density="compact"
                  hide-details
                  clearable
                  @update:model-value="onGlobalFilter"
                />
                <!-- Name and episode counter are the orders the index can produce
                     for every hit; the other columns order what is loaded. -->
                <!-- An icon keeps the whole filter bar on one line: the label cost
                     as much room as two fields. -->
                <v-select
                  v-model.number="globalLimit"
                  class="filter-narrow"
                  :items="GLOBAL_PAGE_SIZES"
                  :label="t('Rows')"
                  density="compact"
                  hide-details
                  @update:model-value="(value) => { globalLimit = value as number; runGlobalSearch(true); }"
                />
                <SearchHelp />
                <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="clearGlobalFilters" />
              </div>

              <v-alert v-if="globalError" type="error" variant="tonal" density="compact" class="run-error">{{ globalError }}</v-alert>

              <template v-if="globalQuery.trim() || globalHasFilters">
                <p class="muted small-note global-sort-note">{{ globalSortLabel }}</p>
                <v-alert
                  v-if="globalMetadataPresentation.indexing || globalMetadataPresentation.pending || globalMetadataPresentation.countsPartial"
                  type="info"
                  variant="tonal"
                  density="compact"
                  class="run-error"
                  role="status"
                  aria-live="polite"
                >
                  <v-progress-linear
                    v-if="globalMetadataPresentation.indexing"
                    :model-value="globalMetadataPresentation.percent"
                    height="3"
                    color="primary"
                    :aria-label="t('Metadata index progress')"
                  />
                  <div v-if="globalMetadataPresentation.indexing">{{ t("Metadata index: {processed} of {total} recordings processed.", { processed: globalMetadataPresentation.processed, total: globalMetadataPresentation.total }) }}</div>
                  <div v-if="globalMetadataPresentation.pending">{{ t("Sidecar metadata will be updated on the next full run or Media Library rescan.") }}</div>
                  <div v-if="globalMetadataPresentation.countsPartial">{{ t("Filtered counts are approximate until metadata indexing completes.") }}</div>
                </v-alert>
                <section class="global-group">
                  <p class="eyebrow">{{ t("MEDIA LIBRARY") }}<span class="muted small-note"> · {{ globalMetadataPresentation.countsPartial ? "~" : "" }}{{ globalTotal }}</span></p>
                  <div v-if="!globalLibraryRows.length" class="muted small-note">{{ t("Nothing there.") }}</div>
                  <div v-else class="table-scroll">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th class="sortable" :title="t('Click to sort by name, again for descending, again for the episode order')" @click="toggleGlobalSort('name')">{{ t("Name") }}<v-icon v-if="globalSortField === 'name'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /><v-icon v-else-if="globalSortField === 'episode'" icon="mdi-sort-numeric-descending" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('genre')">{{ t("Genre") }}<v-icon v-if="globalSortField === 'genre'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('year')">{{ t("Year") }}<v-icon v-if="globalSortField === 'year'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('recorded')">{{ t("Recorded") }}<v-icon v-if="globalSortField === 'recorded'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('length')">{{ t("Length") }}<v-icon v-if="globalSortField === 'length'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('audio')">{{ t("Audio") }}<v-icon v-if="globalSortField === 'audio'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="toggleGlobalSort('rating')">{{ t("Rating") }}<v-icon v-if="globalSortField === 'rating'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th><th class="sortable" @click="toggleGlobalSort('status')">{{ t("Mark status") }}<v-icon v-if="globalSortField === 'status'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="row in globalLibraryRows" :key="row.path">
                          <td><strong>{{ row.name }}</strong><span class="table-subtitle">{{ row.path }}</span></td>
                          <td>{{ row.genre || "—" }}</td>
                          <td>{{ row.year ?? "—" }}</td>
                          <td class="date-cell">{{ row.recorded_at ? formatDate(row.recorded_at) : "—" }}</td>
                          <td>{{ row.duration_minutes ? `${row.duration_minutes} min` : "—" }}</td>
                          <td>{{ row.audio || "—" }}</td>
                          <td>{{ row.rating ?? "—" }}</td>
                        <td>{{ statusLabel(row.status) }}</td>
                          <td>
                            <v-btn v-if="playUrl(row)" size="x-small" variant="tonal" color="primary" prepend-icon="mdi-play" @click="play(row)">{{ t("Play") }}</v-btn>

                            <v-btn
                              size="x-small"
                              variant="outlined"
                              prepend-icon="mdi-file-document-multiple-outline"
                              :title="`Text files beside ${row.path}`"
                              @click="openSidecars(row.path)"
                            >
                              {{ t("RECINFO") }}</v-btn>
                            <v-btn size="x-small" variant="outlined" color="primary" prepend-icon="mdi-text-box-outline" :title="`Description of ${row.name}`" @click="openSidecars(row.path, 'description')">{{ t("DESC") }}</v-btn>
                                                        <v-btn
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-star-outline"
                              :title="t('Rating, status and note')"
                              @click="openMarkEditor(row)"
                            >{{ t("MARKS") }}</v-btn>
                            <v-btn v-if="session?.role === 'admin'" size="x-small" variant="outlined" color="primary" prepend-icon="mdi-folder-move-outline" :title="t('Move movie and sidecars')" @click="openLibraryMove([row.path], false, row.name)">{{ t("Move") }}</v-btn>
                                                      </td>
                                                    </tr>
                                                  </tbody>
                                                </table>
                                              </div>
                                              <div v-if="globalPageCount > 1" class="table-pager global-pager">
                                                <span class="muted small-note">{{ t("Page {page} of {pages}", { page: globalPage + 1, pages: globalPageCount }) }}</span>
                                                <div class="pager-buttons">
                                                  <v-btn size="small" variant="text" :disabled="globalPage === 0" @click="globalGoToPage(globalPage - 1)">{{ t("Previous") }}</v-btn>
                                                  <v-btn size="small" variant="text" :disabled="globalPage >= globalPageCount - 1" @click="globalGoToPage(globalPage + 1)">{{ t("Next") }}</v-btn>
                                                </div>
                                              </div>
                                            </section>
                            
                                            <section class="global-group">
                                              <p class="eyebrow">{{ t("RECORDING DRIVE") }}<span class="muted small-note"> · {{ globalRecordingRows.length }}</span></p>
                                              <div v-if="!globalRecordingRows.length" class="muted small-note">{{ t("Nothing there.") }}</div>
                                              <div v-else class="table-scroll">
                                                <table class="data-table">
                                                  <thead>
                                                    <tr>
                                                      <th class="sortable" :title="t('Click to sort by name, again for descending, again for the episode order')" @click="toggleGlobalSort('name')">{{ t("Name") }}<v-icon v-if="globalSortField === 'name'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /><v-icon v-else-if="globalSortField === 'episode'" icon="mdi-sort-numeric-descending" size="14" /></th>
                                                      <th class="sortable" @click="toggleGlobalSort('genre')">{{ t("Genre") }}<v-icon v-if="globalSortField === 'genre'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                      <th class="sortable" @click="toggleGlobalSort('year')">{{ t("Year") }}<v-icon v-if="globalSortField === 'year'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                      <th class="sortable" @click="toggleGlobalSort('recorded')">{{ t("Recorded") }}<v-icon v-if="globalSortField === 'recorded'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                      <th class="sortable" @click="toggleGlobalSort('length')">{{ t("Length") }}<v-icon v-if="globalSortField === 'length'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                      <th class="sortable" @click="toggleGlobalSort('audio')">{{ t("Audio") }}<v-icon v-if="globalSortField === 'audio'" :icon="globalSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                      <th></th>
                                                    </tr>
                                                  </thead>
                                                  <tbody>
                                                    <tr v-for="row in globalRecordingRows" :key="row.path">
                                                      <td>
                                                        <strong>{{ row.name }}</strong>
                                                        <span class="table-subtitle">{{ row.path }}</span>
                                                        <span v-for="path in row.library_matches ?? []" :key="path" class="table-subtitle">
                                                          {{ t("Same Avior name in library: {path}", { path }) }}
                                                        </span>
                                                      </td>
                                                      <td>{{ row.genre || "—" }}</td>
                                                      <td>{{ row.year ?? "—" }}</td>
                                                      <td class="date-cell">{{ row.recorded_at ? formatDate(row.recorded_at) : "—" }}</td>
                                                      <td>{{ row.duration_minutes ? `${row.duration_minutes} min` : "—" }}</td>
                                                      <td>{{ row.audio || "—" }}</td>
                                                      <td>
                                                        <v-btn v-if="playUrl(row)" size="x-small" variant="tonal" color="primary" prepend-icon="mdi-play" @click="play(row)">{{ t("Play") }}</v-btn>
                                                        <v-btn size="x-small" variant="outlined" color="primary" prepend-icon="mdi-text-box-outline" :title="`Description of ${row.name}`" @click="openSidecars(row.path, 'description')">{{ t("DESC") }}</v-btn>
                                                      </td>
                                                    </tr>
                                                  </tbody>
                                                </table>
                                              </div>
                                            </section>
                            
                                            <section class="global-group">
                                              <p class="eyebrow">{{ t("TIMERS") }}<span class="muted small-note"> · {{ globalTimerRows.length }}</span></p>
                                              <div v-if="!globalTimerRows.length" class="muted small-note">{{ t("Nothing there.") }}</div>
                                              <!-- The same table as the timer list: every column, the reason and
                                                   the row actions, so a search hit can be read and acted on here. -->
                                              <TimerTable
                                                v-else
                                                :items="overviewTimerRows"
                                                :timezone="status?.timezone ?? config?.timer.timezone ?? 'Europe/Berlin'"
                                                :sort-field="overviewTimerSortField"
                                                :sort-descending="overviewTimerSortDescending"
                                                @sort="sortOverviewTimers"
                                                @exclude="onExcludeTimer"
                                                @text="(timer) => timer.existing && openSidecars(timer.existing)"
                                                @desc="showTimerDescription"
                                                @play="play"
                                              />
                                            </section>
                                          </template>
                                        </v-card>
                            
                                        <v-alert
                                          v-if="status?.unavailable_channels?.length"
                                          type="warning"
                                          variant="tonal"
                                          class="run-error"
                                          density="compact"
                                        >
                                          <div class="run-error-title">{{ t("Configured channels are not in the Media Server") }}</div>
                                          <ul class="channel-list">
                                            <li v-for="name in status.unavailable_channels" :key="name">{{ name }}</li>
                                          </ul>
                                        </v-alert>
                            
                                        <div class="metric-grid">
                                          <v-card class="metric-card">
                                            <div class="metric-top"><span>{{ t("Media Server") }}</span><v-icon icon="mdi-server-network" /></div>
                                            <div class="metric-value" :class="`text-${connectionColor}`">{{ connectionLabel }}</div>
                                            <div class="metric-foot">{{ status?.server_url ?? t("URL not configured") }}</div>
                                          </v-card>
                                          <v-card class="metric-card">
                                            <div class="metric-top"><span>{{ t("EPG events reviewed") }}</span><v-icon icon="mdi-calendar-search" /></div>
                                            <div class="metric-value">{{ status?.epg_events_seen ?? 0 }}</div>
                                            <div class="metric-foot">
                                              {{ status?.epg_refreshed_at
                                                 ? t("EPG fetched {when}", { when: new Date(status.epg_refreshed_at).toLocaleString(dateLocale) })
                                                 : t("EPG not fetched yet") }}
                                            </div>
                                          </v-card>
                                          <v-card class="metric-card">
                                            <div class="metric-top"><span>{{ t("Managed timers") }}</span><v-icon icon="mdi-timer-check-outline" /></div>
                                            <div class="metric-value">{{ timers.managed.length }}</div>
                                            <div class="metric-foot">{{ t("{count} external timers left untouched", { count: timers.external.length }) }}</div>
                                          </v-card>
                                          <v-card class="metric-card">
                                            <div class="metric-top"><span>{{ t("Last reconciliation") }}</span><v-icon icon="mdi-clock-outline" /></div>
                                            <div class="metric-value metric-date">{{ formatDate(status?.last_run_at) }}</div>
                                            <div class="metric-foot">{{ status?.last_error ?? "Latest service result" }}</div>
                                          </v-card>
                                        </div>
                            
                                        <div class="overview-grid">
                                          <v-card class="content-card">
                                            <div class="card-heading">
                                              <div><h3>{{ t("Configured movie roots") }} <span class="eyebrow">{{ t("Library") }}</span></h3></div>
                                              <v-chip size="small" :color="status?.scan_errors.length ? 'warning' : 'success'" variant="tonal">
                                                {{ status?.scan_errors.length ? t("Needs attention") : status?.library_scanned_at ? t("{count} recordings", { count: (status?.library_movies ?? 0).toLocaleString(dateLocale) }) : t("Waiting for scan") }}
                                              </v-chip>
                                            </div>
                                            <div v-if="rootList.length" class="root-list">
                                              <div v-for="root in rootList" :key="root" class="root-row">
                                                <span class="root-indicator" :class="scannedRootSet.has(root) ? 'root-ok' : 'root-pending'" />
                                                <span class="root-path">{{ root }}</span>
                                                <span class="root-state">
                                                  <template v-if="scannedRootSet.has(root)">
                                                    {{ t("{count} files", { count: (status?.root_counts?.[root] ?? 0).toLocaleString(dateLocale) }) }}
                                                    <template v-if="status?.root_bytes?.[root]">
                                                      · {{ formatBytes(status.root_bytes[root]) }}
                                                    </template>
                                                  </template>
                                                  <template v-else>{{ t(status?.last_run_at ? "Not scanned yet" : "Not scanned") }}</template>
                                                </span>
                                              </div>
                                            </div>
                                            <div v-else class="empty-state">{{ t("Configure at least one movie root.") }}</div>
                                            <v-alert v-for="error in status?.scan_errors ?? []" :key="error" class="root-error" type="error" variant="tonal" density="compact">{{ error }}</v-alert>
                                          </v-card>
                            
                                          <v-card class="content-card">
                                            <div class="card-heading">
                                              <div><h3>{{ t("Reconciliation result") }} <span class="eyebrow">{{ t("Latest run") }}</span></h3></div>
                                              <v-chip size="small" :color="statusColor" variant="tonal">{{ status?.status ?? "not-run" }}</v-chip>
                                            </div>
                                            <div v-if="status?.status === 'running'" class="phase-live">
                                              <strong>{{ t(status?.phase || "working") }}</strong>
                                              <span v-if="status?.phase_detail"> · {{ status.phase_detail }}</span>
                                            </div>
                                            <div class="run-counts">
                                              <div><strong>{{ status?.timers_added ?? 0 }}</strong><span>{{ t("added") }}</span></div>
                                              <div><strong>{{ status?.timers_edited ?? 0 }}</strong><span>{{ t("edited") }}</span></div>
                                              <div><strong>{{ status?.timers_deleted ?? 0 }}</strong><span>{{ t("removed") }}</span></div>
                                              <div><strong>{{ status?.timers_skipped ?? 0 }}</strong><span>{{ t("skipped") }}</span></div>
                                              <div v-if="(status?.timers_frozen ?? 0) > 0"><strong>{{ status?.timers_frozen }}</strong><span>{{ t("frozen") }}</span></div>
                                            </div>
                                            <v-alert v-for="conflict in status?.reconciliation_conflicts ?? []" :key="conflict" class="root-error" type="warning" variant="tonal" density="compact">{{ conflict }}</v-alert>
                                            <p v-if="!status?.reconciliation_conflicts.length && !status?.last_error" class="muted small-note">{{ t("Managed timers are reconciled against current EPG and library data.") }}</p>
                                            <div v-if="status?.phase_timings && Object.keys(status.phase_timings).length" class="phase-timings">
                                              <span v-for="(seconds, phase) in status.phase_timings" :key="phase" class="phase-item">
                                                {{ phase }} {{ seconds.toFixed(1) }}s
                                              </span>
                                            </div>
                                          </v-card>
                                        </div>
                                      </v-window-item>
                            
                                      <v-window-item value="configuration">
                                        <section class="section-heading">
                                          <div>
                                            <div class="heading-line"><h2>{{ t("Configuration") }} <span class="eyebrow">{{ t("Automation policy") }}</span></h2>
                                            <v-menu location="bottom start" offset="6">
                                              <template #activator="{ props }">
                                                <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                                              </template>
                                              <v-card class="info-card"><div class="info-text">{{ t("Edit the channel whitelist, film rules, library roots, quality policy, and timer defaults.") }}</div></v-card>
                                            </v-menu></div>
                                          </div>
                                          <div class="heading-actions">
                                            <v-btn color="primary" prepend-icon="mdi-content-save-check-outline" :disabled="!config || !configEditing" :loading="saving" @click="saveConfirmation = true">{{ t("Save and apply") }}</v-btn>
                                            <v-btn
                                              variant="outlined"
                                              prepend-icon="mdi-eye-outline"
                                              :loading="rulePlanMode === 'preview'"
                                              :disabled="rulePlanMode !== null || configDirty"
                                              :title="configDirty ? t('Save the configuration first') : ''"
                                              @click="runRulePlan(true)"
                                            >
                                              {{ t("Preview rule change") }}</v-btn>
                                            <v-btn
                                              variant="outlined"
                                              color="primary"
                                              prepend-icon="mdi-playlist-check"
                                              :loading="rulePlanMode === 'apply'"
                                              :disabled="rulePlanMode !== null || configDirty"
                                              :title="configDirty ? t('Save the configuration first') : ''"
                                              @click="runRulePlan(false)"
                                            >
                                              {{ t("Apply rule change") }}</v-btn>
                                          </div>
                                        </section>
                            
                                        <v-alert
                                          v-if="rulePlan"
                                          :type="rulePlan.mode === 'preview' ? 'info' : 'success'"
                                          variant="tonal"
                                          class="run-error"
                                          density="compact"
                                          closable
                                          @click:close="rulePlan = null"
                                        >
                                          <div class="run-error-title">
                                            {{ t(rulePlan.mode === "preview" ? "Preview of the current rules - nothing was written" : "Rules applied") }}
                                          </div>
                                          <p>
                                            {{ t("{count} to add,", { count: rulePlan.result.timers_added }) }}
                                            {{ t("{count} to update,", { count: rulePlan.result.timers_edited }) }}
                                            {{ t("{count} to remove,", { count: rulePlan.result.timers_deleted }) }}
                                            {{ t("{count} unchanged.", { count: rulePlan.result.timers_skipped }) }}
                                          </p>
                                          <ul v-if="rulePlan.result.reconciliation_conflicts.length" class="channel-list">
                                            <li v-for="conflict in rulePlan.result.reconciliation_conflicts" :key="conflict">{{ conflict }}</li>
                                          </ul>
                                          <p class="muted">
                                            {{ t("EPG snapshot and library were reused: no scan, no EPG fetch, {seconds} s for the commit.", { seconds: rulePlan.result.phase_timings.commit?.toFixed(1) ?? "0.0" }) }}
                                          </p>
                                        </v-alert>
                            
                            
                            
                                        <v-alert v-if="configError" class="config-alert" type="error" variant="tonal">{{ configError }}</v-alert>
                                        <v-alert class="config-alert" type="info" variant="tonal" density="compact">
                                          {{ t("Server credentials remain in environment secrets. A valid save stores the configuration; the next scheduled cycle applies it.") }}</v-alert>
                            
                                        <v-alert v-if="!configEditing" class="config-alert" type="info" variant="tonal" density="compact">
                                          {{ t("Read-only view. Editing is off; turning it on reloads the file from disk, so the form starts from the state that is really there.") }}</v-alert>
                                        <v-switch
                                          v-model="configEditing"
                                          :label="t('Edit configuration')"
                                          color="primary"
                                          hide-details
                                          inset
                                          class="edit-toggle"
                                          @update:model-value="onToggleConfigEditing"
                                        />
                            
                                        <div v-if="config" class="config-layout" :class="{ 'config-readonly': !configEditing }">
                                          <div class="config-sections">
                                            <v-card class="content-card">
                                              <div class="card-heading"><div><h3>{{ t("Media Server") }} <span class="eyebrow">{{ t("Connection") }}</span></h3></div><v-icon icon="mdi-server-outline" /></div>
                                              <v-text-field v-model="config.server.base_url" :label="t('Base URL')" :placeholder="t('http://dvbms:8089')" />
                                              <v-text-field v-model="config.avior_go.mongo_url" :label="t('Avior MongoDB URL')" :placeholder="t('mongodb://192.168.178.75:27017')" />
                                              <v-text-field v-model="config.avior_go.database" :label="t('Database')" />
                                              <v-text-field v-model.number="config.avior_go.timeout_seconds" type="number" min="1" max="60" :label="t('Connection timeout (s)')" />
                                              <p class="muted small-note">{{ t("Read-only `name_exclude` and `sub_exclude` collections (`Name` field) supply the live filename filters.") }}</p>
                                              <div class="credential-note"><v-icon icon="mdi-lock-check-outline" size="18" />
                                                {{ t(config.server.authenticated ? "Credentials are supplied securely by the service environment." : "No authenticated credentials are configured.") }}
                                              </div>
                                            </v-card>
                            
                                            <v-card class="content-card">
                                              <div class="card-heading"><div><h3>{{ t("Allowed HD channels") }} <span class="eyebrow">{{ t("Channel whitelist") }}</span></h3></div><v-chip size="small" variant="tonal">{{ config.channels.length }} selected</v-chip></div>
                                              <p class="muted small-note">{{ t("Only checked channels are scanned. New DVBMS channels are never added implicitly.") }}</p>
                                              <div v-if="uniqueChannels.length" class="channel-grid">
                                                <v-checkbox
                                                  v-for="entry in uniqueChannels"
                                                  :key="entry.channel.channel_id"
                                                  :model-value="isAllowed(entry)"
                                                  :label="entry.channel.name"
                                                  color="primary"
                                                  hide-details
                                                  @update:model-value="setAllowed(entry, $event)"
                                                />
                                              </div>
                                              <v-alert v-else type="warning" variant="tonal" density="compact">{{ t("No DVBMS channels are available. Check the service connection.") }}</v-alert>
                                              <div v-if="config.channels.some((item) => !uniqueChannels.some((entry) => entry.channel.channel_id === item.channel_id))" class="orphan-channels">
                                                {{ t("Configured channel IDs not currently returned by DVBMS are retained until removed or restored.") }}</div>
                                            </v-card>
                            
                                            <v-card class="content-card">
                                              <div class="card-heading"><div><h3>{{ t("Recursive search paths") }} <span class="eyebrow">{{ t("Movie library") }}</span></h3></div><v-icon icon="mdi-folder-search-outline" /></div>
                                              <div v-for="(path, index) in config.media.search_paths" :key="index" :data-path-index="index" class="path-row">
                                                <v-text-field v-model="config.media.search_paths[index]" :label="t('Container path')" hide-details />
                                                <v-btn icon="mdi-delete-outline" variant="text" color="error" aria-label="Remove search path" @click="removeSearchPath(index)" />
                                              </div>
                                              <div class="path-add">
                                                <v-text-field v-model="pathToAdd" :label="t('Add a path under /media')" hide-details @keyup.enter="addSearchPath" />
                                                <v-btn variant="tonal" prepend-icon="mdi-plus" @click="addSearchPath">{{ t("Add path") }}</v-btn>
                                              </div>
                                              <p class="muted small-note">{{ t("Only .mkv files are inspected. All paths must remain under the read-only /media mount.") }}</p>
                                            </v-card>
                            
                                            <v-card class="content-card">
                                              <div class="card-heading">
                                                <div><h3>{{ t("Film rules") }} <span class="eyebrow">{{ t("Film classification") }}</span></h3></div>
                                                <div class="rule-actions">
                                                  <v-btn variant="text" size="small" :loading="previewing" @click="refreshRuleMatches">{{ t("Count matches") }}</v-btn>
                                                  <v-btn variant="tonal" size="small" prepend-icon="mdi-plus" @click="addRule">{{ t("Add rule") }}</v-btn>
                                                </div>
                                              </div>
                                              <p class="muted small-note">
                                                {{ t("Rules run deterministically over EPG fields. New rules start disabled; an optional LLM only classifies unresolved events. “Count matches” runs the rules against the current EPG snapshot, so a condition that never fires is visible before saving.") }}</p>
                                              <v-text-field v-model="ruleSearch" :label="t('Filter rules by id, decision or value')" density="compact" hide-details clearable class="rule-search" />
                                              <div v-if="!config.film_rules.length" class="empty-state">{{ t("No rules configured. Automatic scheduling remains disabled until a rule is added.") }}</div>
                                              <v-card v-for="entry in visibleRules" :key="entry.index" :data-rule-id="entry.rule.id" class="rule-card" variant="outlined">
                                                <div class="rule-heading">
                                                  <v-text-field v-model="entry.rule.id" :label="t('Rule ID')" hide-details />
                                                  <v-select v-model="entry.rule.decision" :items="ruleDecisions" :label="t('Decision')" hide-details />
                                                  <v-select v-model="entry.rule.mode" :items="ruleModes" :label="t('Match mode')" hide-details />
                                                  <v-switch v-model="entry.rule.enabled" :label="t('Enabled')" color="primary" hide-details inset />
                                                  <v-chip v-if="ruleMatches[entry.index]" size="small" :color="ruleMatches[entry.index].matches ? 'success' : 'warning'" variant="tonal"
                                                          :title="ruleMatches[entry.index].examples.join('\n')">
                                                    {{ t("{count} match(es)", { count: ruleMatches[entry.index].matches }) }}
                                                  </v-chip>
                                                  <v-chip v-if="ruleMatchErrors[entry.index]" size="small" color="error" variant="tonal" :title="ruleMatchErrors[entry.index]">{{ t("invalid") }}</v-chip>
                                                  <v-btn icon="mdi-content-copy" variant="text" aria-label="Duplicate rule" @click="duplicateRule(entry.index)" />
                                                  <v-btn icon="mdi-delete-outline" variant="text" color="error" aria-label="Remove rule" @click="askRemoveRule(entry.index)" />
                                                </div>
                                                <div v-for="(condition, conditionIndex) in entry.rule.conditions" :key="conditionIndex" class="condition-row">
                                                  <v-select
                                                    v-model="condition.field"
                                                    :items="conditionFields"
                                                    :hint="fieldHints[condition.field] ?? ''"
                                                    :persistent-hint="Boolean(fieldHints[condition.field])"
                                                    :hide-details="!fieldHints[condition.field]"
                                                    :label="t('EPG field')"
                                                  />
                                                  <v-select v-model="condition.operator" :items="conditionOperators" :label="t('Operator')" hide-details />
                                                  <v-textarea
                                                    v-model="condition.value"
                                                    :label="t('Value')"
                                                    rows="1"
                                                    auto-grow
                                                    :hint="condition.field === 'content_code'
                                                      ? contentCodeHint(condition.value)
                                                      : isTermList(condition.operator)
                                                        ? 'separate terms with |; a match on any term counts'
                                                        : ''"
                                                    :persistent-hint="condition.field === 'content_code' || isTermList(condition.operator)"
                                                    :hide-details="condition.field !== 'content_code' && !isTermList(condition.operator)"
                                                  />
                                                  <v-btn
                                                    v-if="condition.operator === 'regex' && regexAlternatives(String(condition.value ?? ''))"
                                                    size="small"
                                                    variant="text"
                                                    prepend-icon="mdi-format-list-bulleted"
                                                    @click="openValueDialog(entry.rule, condition)"
                                                  >{{ t("Values") }}</v-btn>
                                                  <v-menu v-if="condition.field === 'content_code'" location="bottom start">
                                                    <template #activator="{ props }">
                                                      <v-btn
                                                        v-bind="props"
                                                        icon="mdi-help-circle-outline"
                                                        variant="text"
                                                        size="small"
                                                        aria-label="Content code reference"
                                                      />
                                                    </template>
                                                    <v-card class="content-code-help" max-width="380">
                                                      <v-card-text>
                                                        <p class="eyebrow">{{ t("DVB CONTENT CODES") }}</p>
                                                        <table class="data-table">
                                                          <thead><tr><th>{{ t("Decimal") }}</th><th>{{ t("Hex") }}</th><th>{{ t("Genre") }}</th></tr></thead>
                                                          <tbody>
                                                            <tr
                                                              v-for="row in contentCodeTable"
                                                              :key="row.code"
                                                              :class="{ 'content-code-current': row.nibble === (Number(condition.value) >> 4) }"
                                                            >
                                                              <td>{{ row.code }}</td>
                                                              <td>0x{{ row.hex }}</td>
                                                              <td>{{ row.label }}</td>
                                                            </tr>
                                                          </tbody>
                                                        </table>
                                                        <p class="muted small-note">
                                                          {{ t("The high nibble names the genre, the low nibble is the broadcaster's sub-genre; broadcasters map it loosely, so only the coarse category is reliable.") }}</p>
                                                      </v-card-text>
                                                    </v-card>
                                                  </v-menu>
                                                  <v-btn icon="mdi-close" variant="text" aria-label="Remove condition" @click="removeCondition(entry.rule, conditionIndex)" />
                                                </div>
                                                <v-btn variant="text" size="small" prepend-icon="mdi-plus" @click="addCondition(entry.rule)">{{ t("Add condition") }}</v-btn>
                                              </v-card>
                                            </v-card>
                            
                                            <v-card class="content-card">
                                              <div class="card-heading"><div><h3>{{ t("Scheduling defaults") }} <span class="eyebrow">{{ t("Timer policy") }}</span></h3></div><v-icon icon="mdi-timer-cog-outline" /></div>
                                              <div class="field-grid">
                                                <v-text-field v-model.number="config.timer.max_open_timers_per_movie" type="number" min="1" :label="t('Maximum open timers per movie')" />
                                                <v-text-field v-model.number="config.timer.pre_minutes" type="number" min="0" :label="t('Padding before (minutes)')" />
                                                <v-text-field v-model.number="config.timer.post_minutes" type="number" min="0" :label="t('Padding after (minutes)')" />
                                                <v-text-field v-model.number="config.timer.priority" type="number" min="0" max="100" :label="t('Timer priority')" />
                                                <v-text-field v-model="config.timer.recording_folder" :label="t('Recording folder')" />
                                                <v-select v-model="config.timer.recording_format" :items="timerFormats" :label="t('Recording format')" />
                                                <v-text-field v-model="config.timer.after_process" :label="t('After-process command')" />
                                                <v-text-field v-model="config.timer.reconciliation_interval_seconds" type="number" min="30" :label="t('Reconcile interval (seconds)')" />
                                                <v-text-field v-model="config.timer.timezone" :label="t('IANA timezone')" :placeholder="t('Europe/Berlin')" />
                                              </div>
                                            </v-card>
                            
                                            <v-card class="content-card">
                                              <div class="card-heading"><div><h3>{{ t("LLM settings") }} <span class="eyebrow">{{ t("Optional classifier") }}</span></h3></div><v-switch v-model="config.llm.enabled" :label="t('Enabled')" color="primary" hide-details inset /></div>
                                              <div class="field-grid">
                                                <v-text-field v-model="config.llm.base_url" :label="t('OpenAI-compatible base URL')" :disabled="!config.llm.enabled" />
                                                <v-text-field v-model="config.llm.model" :label="t('Model')" :disabled="!config.llm.enabled" />
                                                <v-text-field v-model.number="config.llm.minimum_confidence" type="number" min="0" max="1" step="0.01" :label="t('Minimum confidence')" :disabled="!config.llm.enabled" />
                                              </div>
                                              <p class="muted small-note">{{ t("LLM credentials use the optional LLM_API_KEY environment secret. The classifier cannot mutate timers.") }}</p>
                                            </v-card>
                                          </div>
                            
                                          <v-card class="yaml-card">
                                            <div class="card-heading"><div><h3>{{ t("Validated YAML") }} <span class="eyebrow">{{ t("Advanced") }}</span></h3></div><v-btn size="small" variant="tonal" @click="applyYamlToForm">{{ t("Apply to form") }}</v-btn></div>
                                            <p class="muted small-note">{{ t("Changes in the form update this document. To edit YAML directly, apply it to the form before saving.") }}</p>
                                            <v-textarea v-model="configYaml" class="yaml-editor" auto-grow rows="32" spellcheck="false" aria-label="Configuration YAML" />
                                            <v-btn block color="primary" prepend-icon="mdi-content-save-check-outline" :loading="saving" @click="saveConfirmation = true">{{ t("Save and apply configuration") }}</v-btn>
                                          </v-card>
                                        </div>
                                        <v-skeleton-loader v-else type="article, article" />
                                      </v-window-item>
                            
                                      <v-window-item value="library">
                                        <v-window v-model="librarySection" class="content-window">
                                          <v-window-item value="all">
                                        <section class="section-heading">
                                          <div>
                                            <div class="heading-line"><h2>{{ t("Media Library") }} <span class="eyebrow">{{ t("The recording index") }}</span></h2>
                                            <v-menu location="bottom start" offset="6">
                                              <template #activator="{ props }">
                                                <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                                              </template>
                                              <v-card class="info-card"><div class="info-text">{{ t("Every recording the last scan found under the configured roots. A background metadata index fills in sidecar and log fields for filters, ordering and recorded dates.") }}</div></v-card>
                                            </v-menu></div>
                                          </div>
                                          <div class="library-head-actions">
                                            <v-btn-toggle v-model="librarySection" mandatory divided density="compact" variant="outlined" class="section-switch">
                                              <v-btn value="all" size="small">{{ t("All") }}</v-btn>
                                              <v-btn value="series" size="small">{{ t("Series") }}</v-btn>
                                              <v-btn value="series-episodes" size="small">{{ t("Series Episodes") }}</v-btn>
                                            </v-btn-toggle>
                                            <v-chip variant="tonal">
                                              {{ t("{count} recordings", { count: `${libraryMetadataPresentation.countsPartial ? "~" : ""}${libraryResult?.total ?? 0}` }) }}<template v-if="libraryResult?.scanned_at">
                                                · {{ t("scanned {when}", { when: formatDate(libraryResult.scanned_at) }) }}</template>
                                            </v-chip>
                                            <v-btn
                                              variant="outlined"
                                              color="primary"
                                              prepend-icon="mdi-folder-refresh-outline"
                                              :loading="libraryRescanning"
                                              @click="rescanLibraryManually"
                                            >
                                              {{ t("Rescan library") }}</v-btn>
                                          </div>
                                        </section>
                            
                                        <div v-if="libraryRescanNote" class="rescan-note">
                                          <span class="muted small-note">{{ libraryRescanNote }}</span>
                                          <!-- A partial scan cannot bring back a recording outside those
                                               folders. When a search stays empty, the way out sits next to
                                               the message that announced the shortcut. -->
                                          <v-btn
                                            v-if="!(libraryResult?.total ?? 0)"
                                            size="small"
                                            variant="text"
                                            color="primary"
                                            :loading="libraryRescanning"
                                            @click="rescanWholeLibrary"
                                          >{{ t("Scan the whole library") }}</v-btn>
                                        </div>
                            
                                        <v-card class="content-card decision-filters">
                                          <div class="filter-grid">
                                            <v-combobox
                                              v-model="libraryQuery"
                                              :items="librarySuggestionItems"
                                              :label="t('Title or series')"
                                              density="compact"
                                              hide-details
                                              clearable
                                              hide-no-data
                                              no-filter
                                              class="filter-wide"
                                              :placeholder="t('Freundschaft')"
                                              @update:search="(value) => refreshLibrarySuggestions(value ?? '')"
                                              @keyup.enter="loadLibrary(true)"
                                            />
                                            <v-combobox
                                              v-model="libraryGenre"
                                              :items="libraryGenres"
                                              :label="t('Genre')"
                                              density="compact"
                                              hide-details
                                              clearable
                                            />
                                            <v-select
                                              v-model="libraryRoot"
                                              :items="libraryResult?.roots ?? []"
                                              :label="t('Root')"
                                              density="compact"
                                              hide-details
                                              clearable
                                            />
                                            <v-select
                                              v-model="libraryStatus"
                                              :items="libraryLogStatuses"
                                              :label="t('Log status')"
                                              density="compact"
                                              hide-details
                                              clearable
                                            />
                                            <v-select
                                              v-model="libraryMarkStatus"
                                              class="filter-status"
                                              :items="MARK_STATUS_FILTERS"
                                              item-title="title"
                                              item-value="value"
                                              :label="t('Mark status')"
                                              density="compact"
                                              hide-details
                                              clearable
                                              @update:model-value="loadLibrary(true)"
                                            />
                                            <DateField
                                              :model-value="libraryFrom"
                                              :label="t('Recorded from')"
                                              class="filter-date"
                                              @update:model-value="(value) => { libraryFrom = value; loadLibrary(true); }"
                                            />
                                            <DateField
                                              :model-value="libraryTo"
                                              :label="t('Recorded to')"
                                              class="filter-date"
                                              @update:model-value="(value) => { libraryTo = value; loadLibrary(true); }"
                                            />
                                            <v-text-field
                                              v-model="libraryYearFrom"
                                              class="filter-year"
                                              type="number"
                                              min="1888"
                                              :label="t('Year from')"
                                              density="compact"
                                              hide-details
                                              clearable
                                              @update:model-value="loadLibrary(true)"
                                            />
                                            <v-text-field
                                              v-model="libraryYearTo"
                                              class="filter-year"
                                              type="number"
                                              min="1888"
                                              :label="t('Year to')"
                                              density="compact"
                                              hide-details
                                              clearable
                                              @update:model-value="loadLibrary(true)"
                                            />
                                            <v-select
                                              v-model="libraryLengthRange"
                                              :items="libraryLengthRanges"
                                              :label="t('Length')"
                                              density="compact"
                                              hide-details
                                              @update:model-value="loadLibrary(true)"
                                            />
                                            <v-select
                                              v-model.number="libraryLimit"
                                              class="filter-narrow"
                                              :items="[50, 100, 200, 500]"
                                              :label="t('Rows')"
                                              density="compact"
                                              hide-details
                                            />
                                            <PlaybackTarget v-if="playTargetNames.length" v-model="playTarget" :targets="playTargetNames" />
                                            <v-btn color="primary" :loading="libraryLoading" @click="loadLibrary(true)">{{ t("Search") }}</v-btn>
                                            <SearchHelp />
                                            <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="clearLibraryFilters" />
                                          </div>
                                          <p class="muted small-note">
                                            <template v-if="librarySortLabel">{{ librarySortLabel }} </template>
                                            {{ t("{shown} matching rows on this page. Genre, root, log status, mark status, date, year and length filters apply before pagination.", { shown: visibleLibraryRows.length }) }}
                                          </p>
                                          <v-alert
                                            v-if="libraryMetadataPresentation.indexing || libraryMetadataPresentation.pending || libraryMetadataPresentation.countsPartial"
                                            type="info"
                                            variant="tonal"
                                            density="compact"
                                            class="run-error"
                                            role="status"
                                            aria-live="polite"
                                          >
                                            <v-progress-linear
                                              v-if="libraryMetadataPresentation.indexing"
                                              :model-value="libraryMetadataPresentation.percent"
                                              height="3"
                                              color="primary"
                                              :aria-label="t('Metadata index progress')"
                                            />
                                            <div v-if="libraryMetadataPresentation.indexing">{{ t("Metadata index: {processed} of {total} recordings processed.", { processed: libraryMetadataPresentation.processed, total: libraryMetadataPresentation.total }) }}</div>
                                            <div v-if="libraryMetadataPresentation.pending">{{ t("Sidecar metadata will be updated on the next full run or Media Library rescan.") }}</div>
                                            <div v-if="libraryMetadataPresentation.countsPartial">{{ t("Filtered counts are approximate until metadata indexing completes.") }}</div>
                                          </v-alert>
                                          <v-alert v-if="libraryError" type="warning" variant="tonal" density="compact" class="run-error">
                                            {{ libraryError }}
                                            <v-btn size="small" variant="text" @click="loadLibrary()">{{ t("Retry") }}</v-btn>
                                          </v-alert>
                                        </v-card>
                            
                                        <!-- An empty search is only as good as the index behind it: name the
                                             roots the last scan never covered instead of claiming the data is
                                             missing. -->
                                        <v-alert
                                          v-if="(libraryResult?.missing_roots ?? []).length"
                                          type="warning"
                                          variant="tonal"
                                          density="compact"
                                          class="run-error"
                                        >
                                          <div>
                                            {{ t("The index was built from {covered} of {all} roots; these were not scanned:", {
                                              covered: Math.max(0, (libraryResult?.roots_configured ?? 0) - (libraryResult?.missing_roots?.length ?? 0)),
                                              all: libraryResult?.roots_configured ?? 0,
                                            }) }}
                                          </div>
                                          <div class="table-subtitle">{{ (libraryResult?.missing_roots ?? []).join(" · ") }}</div>
                                          <v-btn size="small" variant="text" color="primary" :loading="libraryRescanning" @click="rescanWholeLibrary">
                                            {{ t("Scan the whole library") }}
                                          </v-btn>
                                        </v-alert>
                                        <v-alert v-else-if="libraryResult?.hint" type="info" variant="tonal" density="compact" class="run-error">
                                          {{ libraryResult.hint }}
                                        </v-alert>
                            
                                        <v-card class="content-card table-card">
                                          <div class="card-heading">
                                            <p class="eyebrow">{{ t("RECORDINGS") }}</p>
                                            <span class="panel-meta">{{ t("Page {page} of {pages}", { page: libraryPageNumber, pages: libraryPageCount }) }}</span>
                                          </div>
                                          <div v-if="libraryLoading && !libraryResult" class="empty-state">{{ t("Loading the index…") }}</div>
                                          <div v-else-if="libraryError" class="empty-state">
                                            {{ t("The list could not be loaded — see the message above.") }}</div>
                                          <div v-else-if="!(libraryResult?.recordings ?? []).length && !(libraryResult?.pending ?? []).length" class="empty-state">
                                            {{ t("No recording matches these filters.") }}</div>
                                          <div v-else-if="!(libraryResult?.recordings ?? []).length" class="pool-hits">
                                            <p class="eyebrow">{{ t("RECORDED, NOT IN THE LIBRARY YET") }}</p>
                                            <p class="muted small-note">
                                              {{ t("These files are still in the recording pool. Avior-Go has not converted them, so the index does not know them — the names shown are the names it will write.") }}
                                            </p>
                                            <div class="table-scroll">
                                              <table class="data-table">
                                                <thead>
                                                  <tr><th class="sortable" @click="toggleListSort('pending', 'title')">{{ t("Title") }}<v-icon v-if="listSortIcon('pending', 'title')" :icon="listSortIcon('pending', 'title') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('pending', 'recorded')">{{ t("Recorded") }}<v-icon v-if="listSortIcon('pending', 'recorded')" :icon="listSortIcon('pending', 'recorded') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('pending', 'rating')">{{ t("Rating") }}<v-icon v-if="listSortIcon('pending', 'rating')" :icon="listSortIcon('pending', 'rating') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('pending', 'status')">{{ t("Mark status") }}<v-icon v-if="listSortIcon('pending', 'status')" :icon="listSortIcon('pending', 'status') ?? ''" size="14" /></th><th></th></tr>
                                                </thead>
                                                <tbody>
                                                  <tr v-for="row in sortedPending" :key="row.path">
                                                    <td>
                                                      <strong>{{ row.name }}</strong>
                                                      <span class="table-subtitle">{{ row.path }}</span>
                                                    </td>
                                                    <td class="date-cell">{{ row.recorded_at ? formatDate(row.recorded_at) : "—" }}</td>
                                                    <td>{{ row.rating ?? "—" }}</td>
                                                    <td>{{ statusLabel(row.status) }}</td>
                                                    <td>
                                                      <v-btn
                                                        v-if="playUrl(row)"
                                                        size="x-small"
                                                        variant="tonal"
                                                        color="primary"
                                                        prepend-icon="mdi-play"
                                                        @click="play(row)"
                                                      >{{ t("Play") }}</v-btn>
                                                      <v-btn
                                size="x-small"
                                variant="outlined"
                                color="primary"
                                prepend-icon="mdi-star-outline"
                                :title="t('Rating, status and note')"
                                @click="openMarkEditor(row)"
                              >{{ t("MARKS") }}</v-btn>
                                                  </td>
                                                </tr>
                                              </tbody>
                                            </table>
                                          </div>
                                        </div>
                                        <div v-else class="table-scroll">
                                          <table class="data-table">
                                            <thead>
                                              <tr>
                                                <th class="sortable" :title="t('Click to sort by name, again for descending, again for the episode order')" @click="sortLibraryBy('title')">
                                                  {{ t("Title") }}<v-icon
                                                    v-if="librarySortField === 'title'"
                                                    :icon="librarySortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'"
                                                    size="14"
                                                  /><v-icon v-else-if="librarySortField === 'episode'" icon="mdi-sort-numeric-descending" size="14" />
                                                </th>
                                                <th class="sortable" @click="sortLibraryBy('genre')">{{ t("Genre") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('year')">{{ t("Year") }}<v-icon v-if="librarySortField === 'year'" :icon="librarySortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                <th class="sortable" @click="sortLibraryBy('recorded')">{{ t("Recorded") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('resolution')">{{ t("Resolution") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('audio')">{{ t("Audio") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('length')">{{ t("Length") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('log')">{{ t("Log") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('errors')">{{ t("Errors") }}</th>
                                                <th class="sortable" @click="sortLibraryBy('rating')">{{ t("Rating") }}<v-icon v-if="librarySortField === 'rating'" :icon="librarySortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th><th class="sortable" @click="sortLibraryBy('status')">{{ t("Mark status") }}<v-icon v-if="librarySortField === 'status'" :icon="librarySortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                                                <th></th>
                                              </tr>
                                            </thead>
                                            <tbody>
                                              <tr v-for="row in visibleLibraryRows" :key="row.path">
                                                <td>{{ row.name }}</td>
                                                <td>{{ row.genre || "—" }}</td>
                                                <td>{{ row.year ?? "—" }}</td>
                                                <td class="date-cell">{{ row.recorded_at ? formatDate(row.recorded_at) : "—" }}</td>
                                                <td>{{ row.resolution || (row.width && row.height ? `${row.width}x${row.height}` : "—") }}</td>
                                                <td>{{ row.audio || "—" }}</td>
                                                <td>{{ row.duration_minutes ? `${row.duration_minutes} min` : "—" }}</td>
                                                <td>{{ tServer(row.log_status) || "—" }}</td>
                                                <td :class="{ 'error-count': (row.errors ?? 0) > 0 }">
                                                  {{ row.errors === null || row.errors === undefined ? "—" : row.errors }}
                                                </td>
                                                <td>{{ row.rating ?? "—" }}</td>
                                                  <td>{{ statusLabel(row.status) }}</td>
                                                <td class="row-actions">
                                                  <div class="library-row-action-buttons">
                                                  <v-btn
                                                    v-if="playUrl(row)"
                                                    size="x-small"
                                                    variant="tonal"
                                                    color="primary"
                                                    prepend-icon="mdi-play"
                                                    class="play-chip"
                                                    :title="row.path"
                                                    @click="play(row)"
                                                  >
                                                    {{ t("Play") }}</v-btn>
                                                  <v-btn
                                                    size="x-small"
                                                    variant="outlined"
                                                    color="primary"
                                                    prepend-icon="mdi-text-box-outline"
                                                    :title="`Description of ${row.name}`"
                                                    @click="openSidecars(row.path, 'description')"
                                                  >
                                                    {{ t("DESC") }}</v-btn>
                                                  <v-btn
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-star-outline"
                              :title="t('Rating, status and note')"
                              @click="openMarkEditor(row)"
                            >{{ t("MARKS") }}</v-btn>
                                                  <v-btn v-if="session?.role === 'admin'" size="x-small" variant="outlined" color="primary" prepend-icon="mdi-folder-move-outline" :title="t('Move movie and sidecars')" @click="openLibraryMove([row.path], false, row.name)">{{ t("Move") }}</v-btn>
                                                  </div>
                                              </td>
                                            </tr>
                                          </tbody>
                                        </table>
                                      </div>
                                      <div class="pager-buttons library-pager">
                                        <v-btn size="small" variant="text" :disabled="libraryOffset === 0" @click="libraryPage(-1)">{{ t("Previous") }}</v-btn>
                                        <v-btn
                                          size="small"
                                          variant="text"
                                          :disabled="libraryOffset + (libraryResult?.limit ?? 0) >= (libraryResult?.total ?? 0)"
                                          @click="libraryPage(1)"
                                        >{{ t("Next") }}</v-btn>
                                      </div>
                                    </v-card>
                        
                                  </v-window-item>
                                      <v-window-item value="series">
                                    <section class="section-heading">
                                      <div>
                                        <div class="heading-line">
                                          <h2>{{ t("Series") }} <span class="eyebrow">{{ t("Recorded series") }}</span></h2>
                                          <v-menu location="bottom start" offset="6">
                                            <template #activator="{ props }">
                                              <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                                            </template>
                                            <v-card class="info-card"><div class="info-text">{{ t("Each recognized series appears once. Episode counts deduplicate year variants; seasons appear only when the recording marker identifies them.") }}</div></v-card>
                                          </v-menu>
                                        </div>
                                      </div>
                                      <div class="library-head-actions">
                                        <v-btn-toggle v-model="librarySection" mandatory divided density="compact" variant="outlined" class="section-switch">
                                          <v-btn value="all" size="small">{{ t("All") }}</v-btn>
                                          <v-btn value="series" size="small">{{ t("Series") }}</v-btn>
                                          <v-btn value="series-episodes" size="small">{{ t("Series Episodes") }}</v-btn>
                                        </v-btn-toggle>
                                        <v-chip v-if="seriesCatalogResult" variant="tonal">
                                          <template v-if="seriesCatalogFilterActive">
                                            {{ t("{filtered} of {total} series", {
                                              filtered: `${seriesCatalogMetadataPresentation.countsPartial ? "~" : ""}${seriesCatalogResult.total}`,
                                              total: seriesCatalogResult.total_all ?? seriesCatalogResult.total,
                                            }) }}
                                          </template>
                                          <template v-else>
                                            {{ t("{count} series", { count: `${seriesCatalogMetadataPresentation.countsPartial ? "~" : ""}${seriesCatalogResult.total}` }) }}
                                          </template>
                                        </v-chip>
                                      </div>
                                    </section>

                                    <v-card class="content-card decision-filters">
                                      <div class="filter-grid">
                                        <!-- The name is typed, so it reloads after the
                                             typing pause instead of per keystroke. -->
                                        <v-text-field
                                          v-model="seriesCatalogQuery"
                                          class="filter-wide"
                                          :label="t('Series name')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          prepend-inner-icon="mdi-magnify"
                                          @update:model-value="onSeriesCatalogQuery"
                                        />
                                        <v-combobox
                                          v-model="seriesCatalogGenre"
                                          :items="libraryGenres"
                                          :label="t('Genre')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          class="filter-select"
                                          @update:model-value="onSeriesCatalogFilterChange"
                                        />
                                        <v-text-field
                                          v-model="seriesCatalogYearFrom"
                                          class="filter-year"
                                          type="number"
                                          min="1888"
                                          :label="t('Year from')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          @update:model-value="onSeriesCatalogFilterChange"
                                        />
                                        <v-text-field
                                          v-model="seriesCatalogYearTo"
                                          class="filter-year"
                                          type="number"
                                          min="1888"
                                          :label="t('Year to')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          @update:model-value="onSeriesCatalogFilterChange"
                                        />
                                        <v-select
                                          v-model="seriesCatalogMarkStatus"
                                          class="filter-status"
                                          :items="MARK_STATUS_FILTERS"
                                          item-title="title"
                                          item-value="value"
                                          :label="t('Mark status')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          @update:model-value="onSeriesCatalogFilterChange"
                                        />
                                        <DateField
                                          :model-value="seriesCatalogFrom"
                                          :label="t('Recorded from')"
                                          class="filter-date"
                                          @update:model-value="(value) => { seriesCatalogFrom = value; onSeriesCatalogFilterChange(); }"
                                        />
                                        <DateField
                                          :model-value="seriesCatalogTo"
                                          :label="t('Recorded to')"
                                          class="filter-date"
                                          @update:model-value="(value) => { seriesCatalogTo = value; onSeriesCatalogFilterChange(); }"
                                        />
                                        <v-select
                                          v-model.number="seriesCatalogLimit"
                                          class="filter-narrow"
                                          :items="[50, 100, 200, 500]"
                                          :label="t('Rows')"
                                          density="compact"
                                          hide-details
                                          @update:model-value="onSeriesCatalogFilterChange"
                                        />
                                        <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="clearSeriesCatalogFilters" />
                                      </div>
                                      <p class="muted small-note">{{ t("Filters select series through matching recordings; season and episode counts cover all recognized recordings.") }}</p>
                                      <v-alert
                                        v-if="seriesCatalogMetadataPresentation.indexing || seriesCatalogMetadataPresentation.pending || seriesCatalogMetadataPresentation.countsPartial"
                                        type="info"
                                        variant="tonal"
                                        density="compact"
                                        class="run-error"
                                        role="status"
                                        aria-live="polite"
                                      >
                                        <v-progress-linear
                                          v-if="seriesCatalogMetadataPresentation.indexing"
                                          :model-value="seriesCatalogMetadataPresentation.percent"
                                          height="3"
                                          color="primary"
                                          :aria-label="t('Metadata index progress')"
                                        />
                                        <div v-if="seriesCatalogMetadataPresentation.indexing">{{ t("Metadata index: {processed} of {total} recordings processed.", { processed: seriesCatalogMetadataPresentation.processed, total: seriesCatalogMetadataPresentation.total }) }}</div>
                                        <div v-if="seriesCatalogMetadataPresentation.pending">{{ t("Sidecar metadata will be updated on the next full run or Media Library rescan.") }}</div>
                                        <div v-if="seriesCatalogMetadataPresentation.countsPartial">{{ t("Filtered counts are approximate until metadata indexing completes.") }}</div>
                                      </v-alert>
                                      <v-alert v-if="seriesCatalogError" type="warning" variant="tonal" density="compact" class="run-error">
                                        {{ seriesCatalogError }}
                                        <v-btn size="small" variant="text" @click="loadSeriesCatalog()">{{ t("Retry") }}</v-btn>
                                      </v-alert>
                                    </v-card>

                                    <v-card class="content-card table-card">
                                      <div class="card-heading">
                                        <h3>{{ t("Series") }}</h3>
                                        <span class="panel-meta">{{ t("Page {page} of {pages}", { page: seriesCatalogPageNumber, pages: seriesCatalogPageCount }) }}</span>
                                      </div>
                                      <v-progress-linear v-if="seriesCatalogLoading && seriesCatalogResult" indeterminate height="3" color="primary" :aria-label="t('Loading the series catalog…')" />
                                      <div v-if="seriesCatalogLoading && !seriesCatalogResult" class="empty-state" role="status" aria-live="polite">{{ t("Loading the series catalog…") }}</div>
                                      <div v-else-if="seriesCatalogError" class="empty-state">{{ t("The list could not be loaded — see the message above.") }}</div>
                                      <div v-else-if="!(seriesCatalogResult?.series ?? []).length" class="empty-state">{{ t("No series matches these filters.") }}</div>
                                      <div v-else class="table-scroll">
                                        <table class="data-table">
                                          <thead>
                                            <tr>
                                              <th class="sortable" scope="col" :aria-sort="seriesCatalogSortField === 'name' ? (seriesCatalogSortDescending ? 'descending' : 'ascending') : 'none'" tabindex="0" @click="sortSeriesCatalog('name')" @keydown.enter.prevent="sortSeriesCatalog('name')" @keydown.space.prevent="sortSeriesCatalog('name')">
                                                {{ t("Series") }}<v-icon v-if="seriesCatalogSortIcon('name')" :icon="seriesCatalogSortIcon('name') ?? ''" size="14" />
                                              </th>
                                              <th class="sortable" scope="col" :aria-sort="seriesCatalogSortField === 'seasons' ? (seriesCatalogSortDescending ? 'descending' : 'ascending') : 'none'" tabindex="0" @click="sortSeriesCatalog('seasons')" @keydown.enter.prevent="sortSeriesCatalog('seasons')" @keydown.space.prevent="sortSeriesCatalog('seasons')">
                                                {{ t("Seasons") }}<v-icon v-if="seriesCatalogSortIcon('seasons')" :icon="seriesCatalogSortIcon('seasons') ?? ''" size="14" />
                                              </th>
                                              <th class="sortable" scope="col" :aria-sort="seriesCatalogSortField === 'episodes' ? (seriesCatalogSortDescending ? 'descending' : 'ascending') : 'none'" tabindex="0" @click="sortSeriesCatalog('episodes')" @keydown.enter.prevent="sortSeriesCatalog('episodes')" @keydown.space.prevent="sortSeriesCatalog('episodes')">
                                                {{ t("Episodes") }}<v-icon v-if="seriesCatalogSortIcon('episodes')" :icon="seriesCatalogSortIcon('episodes') ?? ''" size="14" />
                                              </th>
                                              <th class="sortable" scope="col" :aria-sort="seriesCatalogSortField === 'directory' ? (seriesCatalogSortDescending ? 'descending' : 'ascending') : 'none'" tabindex="0" @click="sortSeriesCatalog('directory')" @keydown.enter.prevent="sortSeriesCatalog('directory')" @keydown.space.prevent="sortSeriesCatalog('directory')">
                                                {{ t("Directory") }}<v-icon v-if="seriesCatalogSortIcon('directory')" :icon="seriesCatalogSortIcon('directory') ?? ''" size="14" />
                                              </th>
                                              <th scope="col"></th>
                                            </tr>
                                          </thead>
                                          <tbody>
                                            <tr v-for="row in seriesCatalogResult?.series ?? []" :key="row.key">
                                              <td>{{ row.name }}</td>
                                              <td>{{ row.seasons ?? "—" }}</td>
                                              <td>{{ row.episodes }}</td>
                                              <td class="path-cell">{{ row.directories?.length ? row.directories.join(" · ") : "—" }}</td>
                                              <td class="row-actions">
                                                <v-btn size="x-small" variant="text" color="primary" prepend-icon="mdi-playlist-play" @click="openSeriesEpisodes(row.name)">{{ t("Show episodes") }}</v-btn>
                                                <!-- Moves the series directory as a whole: the route expands
                                                     the one indexed recording to every episode and keeps
                                                     the folder, instead of scattering single files. -->
                                                <v-btn
                                                  v-if="session?.role === 'admin' && row.path"
                                                  size="x-small"
                                                  variant="text"
                                                  color="primary"
                                                  prepend-icon="mdi-folder-move-outline"
                                                  @click="openLibraryMove(row.path ? [row.path] : [], true, row.name)"
                                                >{{ t("Move") }}</v-btn>
                                              </td>
                                            </tr>
                                          </tbody>
                                        </table>
                                      </div>
                                      <div class="pager-buttons library-pager">
                                        <v-btn size="small" variant="text" :disabled="seriesCatalogOffset === 0" @click="seriesCatalogPage(-1)">{{ t("Previous") }}</v-btn>
                                        <v-btn size="small" variant="text" :disabled="seriesCatalogOffset + (seriesCatalogResult?.limit ?? 0) >= (seriesCatalogResult?.total ?? 0)" @click="seriesCatalogPage(1)">{{ t("Next") }}</v-btn>
                                      </div>
                                    </v-card>
                                  </v-window-item>
                                      <v-window-item value="series-episodes">
                                    <section class="section-heading">
                                      <div>
                                        <div class="heading-line"><h2>{{ t("Series Episodes") }} <span class="eyebrow">{{ t("One series, every episode") }}</span></h2>
                                        <v-menu location="bottom start" offset="6">
                                          <template #activator="{ props }">
                                            <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                                          </template>
                                          <v-card class="info-card"><div class="info-text">{{ t("What the library holds, what a timer records, what airs next — grouped by the same series key the planner uses, so a file called \"Serie - Folge\" and an airing called \"Serie (716)\" land in the same list.") }}</div></v-card>
                                        </v-menu></div>
                                      </div>
                                      <div class="library-head-actions">
                                        <!-- Keep all three Media Library sections reachable from the detail view. -->
                                        <v-btn-toggle v-model="librarySection" mandatory divided density="compact" variant="outlined" class="section-switch">
                                          <v-btn value="all" size="small">{{ t("All") }}</v-btn>
                                          <v-btn value="series" size="small">{{ t("Series") }}</v-btn>
                                          <v-btn value="series-episodes" size="small">{{ t("Series Episodes") }}</v-btn>
                                        </v-btn-toggle>
                                        <v-chip v-if="seriesResult && !seriesResult.reason" variant="tonal">
                                          {{ t("{library} in library · {planned} planned · {airing} airings ahead", { library: seriesResult.library_count || 0, planned: seriesResult.planned_count || 0, airing: seriesResult.airing_count || 0 }) }}
                                        </v-chip>
                                        <v-btn v-if="session?.role === 'admin' && (seriesResult?.library?.length ?? 0) > 0" size="small" variant="outlined" color="primary" prepend-icon="mdi-folder-move-outline" :loading="libraryMoveLoading" @click="openLibraryMove((seriesResult?.library ?? []).map((row) => row.path), true, seriesResult?.series ?? seriesName)">{{ t("Move series") }}</v-btn>
                                      </div>
                                    </section>
                        
                                    <v-card class="content-card decision-filters">
                                      <div class="filter-grid">
                                        <v-combobox
                                          v-model="seriesName"
                                          :items="seriesNameSuggestions"
                                          :label="t('Series name')"
                                          density="compact"
                                          hide-details
                                          clearable
                                          hide-no-data
                                          no-filter
                                          class="filter-wide"
                                          :placeholder="t('In aller Freundschaft')"
                                          @update:search="(value) => refreshSeriesSuggestions(value ?? '')"
                                          @keyup.enter="onLoadSeries"
                                        />
                                        <v-text-field
                                          v-model.number="seriesLimit"
                                          type="number"
                                          min="1"
                                          max="500"
                                          :label="t('Rows per list')"
                                          density="compact"
                                          hide-details
                                        />
                                        <v-btn color="primary" :loading="seriesLoading" :disabled="!seriesName.trim()" @click="onLoadSeries">
                                          {{ t("Show episodes") }}</v-btn>
                                      </div>
                                      <v-alert
                                        v-if="seriesResult?.truncated"
                                        type="warning"
                                        variant="tonal"
                                        density="compact"
                                        class="run-error"
                                      >
                                        {{ seriesResult.hint }}
                                      </v-alert>
                                      <p class="muted small-note">
                                        {{ t("The name is matched the way the planner matches it, ignoring case: the series is the segment that carries the episode number, so a file called \"Serie - Ableger (120) - Folge\" counts for the spin-off, not for \"Serie\". Ask for \"In aller Freundschaft\", not for an episode title. The three lists come from the last cycle's snapshot — a timer created after it shows up once the cycle ran.") }}</p>
                                    </v-card>
                        
                                    <v-alert
                                      v-if="!(config?.playback?.targets ?? []).length"
                                      type="info"
                                      variant="tonal"
                                      density="compact"
                                      class="run-error"
                                    >
                                      {{ t("No playback target is configured, so no \"▶\" button appears next to a recording. Add a `playback.targets` block in the Configuration tab — the first target decides what a click hands to the operating system.") }}</v-alert>
                                    <v-alert v-if="seriesError" type="error" variant="tonal" density="compact" class="run-error">{{ seriesError }}</v-alert>
                                    <v-alert v-if="seriesResult?.reason" type="info" variant="tonal" density="compact" class="run-error">
                                      {{ seriesResult.reason }}
                                    </v-alert>
                                    <v-alert
                                      v-else-if="(seriesResult?.suggestions || []).length"
                                      type="warning"
                                      variant="tonal"
                                      density="compact"
                                      class="run-error"
                                    >
                                      <div>{{ t("No series “{name}” found. Did you mean:", { name: seriesResult?.series ?? "" }) }}</div>
                                      <div class="suggestion-row">
                                        <v-chip
                                          v-for="name in seriesResult?.suggestions || []"
                                          :key="name"
                                          size="small"
                                          variant="tonal"
                                          color="primary"
                                          @click="useSuggestion(name)"
                                        >
                                          {{ name }}
                                        </v-chip>
                                      </div>
                                    </v-alert>
                        
                                    <template v-if="seriesResult && !seriesResult.reason">
                                      <v-card class="content-card table-card">
                                        <div class="card-heading">
                                          <div>
                                            <h3>{{ t("{series} — {count} episodes", { series: seriesResult.series, count: seriesResult.library_count || 0 }) }} <span class="eyebrow">{{ t("In the library") }}</span></h3>
                                            <p class="muted small-note">
                                              {{ t("Nr. = the number from the file name. \"—\" means the file carries none; those rows sort last.") }}</p>
                                          </div>
                                          <PlaybackTarget v-if="playTargetNames.length" v-model="playTarget" :targets="playTargetNames" />
                                        </div>
                                        <div v-if="!(seriesResult.library || []).length" class="empty-state">{{ t("No recording of this series in the index.") }}</div>
                                        <div v-else class="table-scroll">
                                          <table class="data-table">
                                            <thead>
                                              <tr>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'number')">{{ t("Nr.") }}<v-icon v-if="listSortIcon('seriesLibrary', 'number')" :icon="listSortIcon('seriesLibrary', 'number') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'episode')">{{ t("Episode") }}<v-icon v-if="listSortIcon('seriesLibrary', 'episode')" :icon="listSortIcon('seriesLibrary', 'episode') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'year')">{{ t("Year") }}<v-icon v-if="listSortIcon('seriesLibrary', 'year')" :icon="listSortIcon('seriesLibrary', 'year') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'recorded')">{{ t("Recorded") }}<v-icon v-if="listSortIcon('seriesLibrary', 'recorded')" :icon="listSortIcon('seriesLibrary', 'recorded') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'resolution')">{{ t("Resolution") }}<v-icon v-if="listSortIcon('seriesLibrary', 'resolution')" :icon="listSortIcon('seriesLibrary', 'resolution') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'length')">{{ t("Length") }}<v-icon v-if="listSortIcon('seriesLibrary', 'length')" :icon="listSortIcon('seriesLibrary', 'length') ?? ''" size="14" /></th>
                                                <th class="sortable" @click="toggleListSort('seriesLibrary', 'rating')">{{ t("Rating") }}<v-icon v-if="listSortIcon('seriesLibrary', 'rating')" :icon="listSortIcon('seriesLibrary', 'rating') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('seriesLibrary', 'status')">{{ t("Mark status") }}<v-icon v-if="listSortIcon('seriesLibrary', 'status')" :icon="listSortIcon('seriesLibrary', 'status') ?? ''" size="14" /></th>
                                                <th></th>
                                              </tr>
                                            </thead>
                                            <tbody>
                                              <tr v-for="row in sortedSeriesLibrary" :key="row.path">
                                                <td class="series-number">{{ row.number ?? "—" }}</td>
                                                <td>{{ row.episode }}</td>
                                                <td>{{ row.year || "—" }}</td>
                                                <td>{{ row.recorded_at || "—" }}</td>
                                                <td>{{ row.resolution || "—" }}</td>
                                                <td>{{ row.duration_minutes ? `${row.duration_minutes} min` : "—" }}</td>
                                                <td>{{ row.rating ?? "—" }}</td>
                                                <td>{{ statusLabel(row.status) }}</td>
                                                <td class="row-actions">
                                                  <v-btn
                                                    v-if="playUrl(row)"
                                                    size="x-small"
                                                    variant="tonal"
                                                    color="primary"
                                                    prepend-icon="mdi-play"
                                                    class="play-chip"
                                                    :title="row.path"
                                                    @click="play(row)"
                                                  >
                                                    {{ t("Play") }}</v-btn>
                                                  <v-btn
                                                    size="x-small"
                                                    variant="outlined"
                                                    color="primary"
                                                    prepend-icon="mdi-text-box-outline"
                                                    :title="`Description of ${row.path}`"
                                                    @click="openSidecars(row.path, 'description')"
                                                  >
                                                    {{ t("DESC") }}</v-btn>
                                                  <v-btn
                            size="x-small"
                            variant="outlined"
                            color="primary"
                            prepend-icon="mdi-star-outline"
                            :title="t('Rating, status and note')"
                            @click="openMarkEditor(row)"
                          >{{ t("MARKS") }}</v-btn>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </v-card>

              <v-card class="content-card table-card">
                <div class="card-heading">
                  <div>
                    <h3>{{ t("Planned or running — {count}", { count: seriesResult.planned_count || 0 }) }} <span class="eyebrow">{{ t("Recorded by a timer") }}</span></h3>
                  </div>
                </div>
                <div v-if="!(seriesResult.planned || []).length" class="empty-state">{{ t("No timer for this series.") }}</div>
                <div v-else class="table-scroll">
                  <table class="data-table">
                    <thead>
                      <tr>
                        <th class="sortable" @click="toggleListSort('seriesPlanned', 'start')">{{ t("Start") }}<v-icon v-if="listSortIcon('seriesPlanned', 'start')" :icon="listSortIcon('seriesPlanned', 'start') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesPlanned', 'channel')">{{ t("Channel") }}<v-icon v-if="listSortIcon('seriesPlanned', 'channel')" :icon="listSortIcon('seriesPlanned', 'channel') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesPlanned', 'title')">{{ t("Title") }}<v-icon v-if="listSortIcon('seriesPlanned', 'title')" :icon="listSortIcon('seriesPlanned', 'title') ?? ''" size="14" /></th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="row in sortedSeriesPlanned" :key="`${row.start}-${row.channel}-${row.title}`">
                        <td class="date-cell">{{ row.start ? formatDate(row.start) : "—" }}</td>
                        <td>{{ row.channel || "—" }}</td>
                        <td>{{ row.title }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </v-card>

              <v-card class="content-card table-card">
                <div class="card-heading">
                  <div>
                    <h3>{{ t("Airing ahead — {count}", { count: seriesResult.airing_count || 0 }) }} <span class="eyebrow">{{ t("In the guide") }}</span></h3>
                  </div>
                </div>
                <div v-if="!(seriesResult.airing || []).length" class="empty-state">{{ t("No upcoming airing in the snapshot.") }}</div>
                <div v-else class="table-scroll">
                  <table class="data-table">
                    <thead>
                      <tr>
                        <th class="sortable" @click="toggleListSort('seriesAirings', 'start')">{{ t("Start") }}<v-icon v-if="listSortIcon('seriesAirings', 'start')" :icon="listSortIcon('seriesAirings', 'start') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesAirings', 'channel')">{{ t("Channel") }}<v-icon v-if="listSortIcon('seriesAirings', 'channel')" :icon="listSortIcon('seriesAirings', 'channel') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesAirings', 'title')">{{ t("Title") }}<v-icon v-if="listSortIcon('seriesAirings', 'title')" :icon="listSortIcon('seriesAirings', 'title') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesAirings', 'rule')">{{ t("Rule decision") }}<v-icon v-if="listSortIcon('seriesAirings', 'rule')" :icon="listSortIcon('seriesAirings', 'rule') ?? ''" size="14" /></th>
                        <th class="sortable" @click="toggleListSort('seriesAirings', 'plan')">{{ t("Timer plan") }}<v-icon v-if="listSortIcon('seriesAirings', 'plan')" :icon="listSortIcon('seriesAirings', 'plan') ?? ''" size="14" /></th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="row in sortedSeriesAirings" :key="`${row.start}-${row.channel}-${row.title}`">
                        <td class="date-cell">{{ row.start ? formatDate(row.start) : "—" }}</td>
                        <td>{{ row.channel || "—" }}</td>
                        <td>{{ row.title }}</td>
                        <td>
                          <v-chip v-if="row.rule" size="small" :color="actionColor(row.rule)" variant="tonal">{{ row.rule }}</v-chip>
                          <span v-else class="muted">—</span>
                        </td>
                        <td>
                          <v-chip v-if="row.plan" size="small" :color="actionColor(row.plan)" variant="tonal">{{ row.plan }}</v-chip>
                          <span v-else class="muted">—</span>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </v-card>
            </template>
          </v-window-item>
            </v-window>
          </v-window-item>

          <v-window-item value="movie-db">
            <!-- Its own application, its frame keeps its look; it speaks through
                 the same origin, so no second login exists. -->
            <iframe
              v-if="activeTab === 'movie-db'"
              class="movie-db-frame"
              src="/movie-db/"
              title="Filmdatenbank"
            />
          </v-window-item>

          <v-window-item value="clean">
            <section class="section-heading">
              <div>
                <div class="heading-line"><h2>{{ t("Housekeeping") }} <span class="eyebrow">{{ t("Clean recording drive") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("Tasks that tidy the recording pools. Nothing is deleted: every match is moved into its archive folder, so a move can be undone by hand. Each configured folder is one task with its own directory.") }}</div></v-card>
                </v-menu></div>
              </div>
              <v-btn color="primary" prepend-icon="mdi-magnify" :loading="poolLoading" @click="scanPools">{{ t("Scan pools") }}</v-btn>
            </section>

            <v-alert v-if="poolError" type="error" variant="tonal" density="compact" class="message-alert">{{ poolError }}</v-alert>
            <v-alert v-if="poolMoveResult" type="success" variant="tonal" density="compact" class="message-alert" closable @click:close="poolMoveResult = null">
              <div>{{ t("Moved {count} recording(s), {size} free.", { count: poolMoveResult.moved, size: formatBytes(poolMoveResult.freed) }) }}</div>
              <div v-for="line in poolMoveResult.skipped" :key="line" class="table-subtitle">{{ line }}</div>
            </v-alert>

            <div v-if="poolScanned && !poolReports.length" class="empty-state">
              {{ poolConfigured
                ? t("The service reported no pool folder.")
                : t("No pool folder configured. Add maintenance.recording_pools to the configuration.") }}
            </div>

            <v-card v-for="task in poolReports" :key="poolKey(task)" class="content-card">
              <div class="card-heading">
                <!-- The rule the task follows is long, so it lives behind the
                     info button next to the heading instead of a paragraph
                     above every result list. -->
                <div class="heading-line">
                  <h3>
                    {{ task.source }}
                    <span class="eyebrow">
                      {{ task.kind === "short" ? t("Recordings too short in the pool") : t("Duplicate recordings in the pool") }}
                    </span>
                  </h3>
                    <v-menu location="bottom start" offset="6">
                      <template #activator="{ props }">
                        <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this task')" :aria-label="t('About this task')" />
                      </template>
                      <v-card class="info-card"><div class="info-text">{{ task.kind === "short"
                        ? t("The folder name is the module's log line: Avior-Go refuses a new recording with \"new file too short for replacement\" when it ran shorter than its planned runtime by more than the tolerance for that length. Only the slot is compared, never another copy. This card measures each file against the planned duration in its .txt and asks the library separately — whether the film is already there is a second question, and a short recording without a copy stays unique. A file that entered the folder under the old percentage rule may pass this check today, which is why both groups sit in one table.")
                        : t("A recording counts as duplicate when the library already holds the name Avior-Go would write for it: title and subtitle through its exclusion lists, prefixes and banners dropped, the release year as the only further distinction. Nothing else is compared.") }}</div></v-card>
                    </v-menu>
                </div>
                <div class="pool-paths">
                    <v-chip size="small" variant="tonal">{{ t("Library index: {when} · {count} recordings", { when: poolLibraryAt ? formatDate(poolLibraryAt) : t("not built"), count: poolLibraryMovies.toLocaleString(dateLocale) }) }}</v-chip>
                    <v-chip size="small" variant="tonal">{{ t("Pool: {path}", { path: task.source || t("not configured") }) }}</v-chip>
                    <v-chip size="small" variant="tonal">{{ t("Recycle bin: {path}", { path: task.archive || t("not configured") }) }}</v-chip>
                  <!-- The second destination is configured per pool; it belongs
                       next to the folders it competes with. -->
                  <v-chip v-if="task.move_target" size="small" variant="tonal" color="primary">
                    {{ t("Move to: {path}", { path: task.move_target }) }}
                  </v-chip>
                </div>
              </div>

              <v-alert v-if="task.reason" type="info" variant="tonal" density="compact" class="run-error">
                {{ tServer(task.reason) }}
              </v-alert>

              <template v-if="task.ready">
                <div class="pool-summary">
                  <v-chip
                    v-if="task.kind !== 'short'"
                    :color="poolViewFor(task) === 'all' ? 'success' : undefined"
                    variant="tonal"
                    link
                    @click="setPoolView(task, 'all')"
                  >{{ t("{count} recording(s) in the pool", { count: task.recordings ?? 0 }) }}</v-chip>
                  <!-- A short pool counts the same three groups: recordings in the
                       pool, those the library holds, and those it does not. The
                       card shows both tables, so only the duplicate task filters. -->
                  <v-chip
                    v-else
                    :color="poolViewFor(task) === 'all' ? 'success' : undefined"
                    variant="tonal"
                    link
                    @click="setPoolView(task, 'all')"
                  >{{ t("{count} recording(s) in the pool", { count: task.recordings ?? 0 }) }}</v-chip>
                  <v-chip
                    v-if="task.kind === 'short'"
                    :color="poolViewFor(task) === 'short' ? 'success' : undefined"
                    variant="tonal"
                    link
                    @click="setPoolView(task, 'short')"
                  >{{ t("Shorter than planned: {count}", { count: (task.too_short ?? []).length }) }}</v-chip>
                  <v-chip
                    :color="poolViewFor(task) === 'duplicates' ? 'success' : undefined"
                    variant="tonal"
                    link
                    @click="setPoolView(task, 'duplicates')"
                  >{{ t("Film in the library: {count}", { count: (task.duplicates ?? []).length }) }}</v-chip>
                  <v-chip
                    :color="poolViewFor(task) === 'unique' ? 'success' : undefined"
                    variant="tonal"
                    link
                    @click="setPoolView(task, 'unique')"
                  >{{ t("Not in the library: {count}", { count: (task.unique ?? []).length }) }}</v-chip>
                  <v-btn
                    variant="text"
                    size="small"
                    :disabled="!poolRows(task).length"
                    @click="toggleAllPool(task)"
                  >
                    {{ poolSelectionFor(task).length === poolRows(task).length ? t("Select none") : t("Select all") }}
                  </v-btn>
                </div>

                <!-- One table for a short pool: every recording once, its group is a
                     chip filter. A file can be short and a duplicate at the same time;
                     two tables listed it twice and read like two recordings. -->
                <template v-if="task.kind === 'short'">
                  <div v-if="!taskRows(task).length" class="empty-state compact">
                    {{ t("No recording matches this view.") }}</div>
                  <div v-else class="table-scroll">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'name')">{{ t("Name") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'name'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'year')">{{ t("Year") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'year'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'audio')">{{ t("Audio") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'audio'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'planned')">{{ t("Planned") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'planned'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'recorded')">{{ t("Recorded") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'recorded'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'missing')">{{ t("Missing") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'missing'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'tolerance')">{{ t("Tolerance") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'tolerance'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th><th class="sortable" @click="togglePoolSort(`${poolKey(task)}:short`, 'verdict')">{{ t("Existing verdict") }}<v-icon v-if="poolSort[`${poolKey(task)}:short`]?.field === 'verdict'" :icon="poolSort[`${poolKey(task)}:short`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="entry in taskRows(task)" :key="entry.stem">
                          <td>
                            <v-checkbox-btn
                              :model-value="poolSelectionFor(task).includes(entry.stem)"
                              @update:model-value="togglePoolStem(task, entry.stem)"
                            />
                          </td>
                          <td>
                            <strong>{{ entry.name || entry.title }}</strong>
                            <span class="table-subtitle">{{ entry.channel }} · {{ formatDate(entry.recorded_at) }}</span>
                          </td>
                          <td>{{ entry.year ?? "—" }}</td>
                          <td>{{ entry.audio ?? "—" }}</td>
                          <td>{{ formatDuration(entry.planned_seconds) }}</td>
                          <td>{{ formatDuration(entry.recorded_seconds) }}</td>
                          <td>
                            <strong v-if="(entry.shortfall_seconds ?? 0) > 0" class="text-error">{{ formatDuration(entry.shortfall_seconds) }}</strong>
                            <template v-else>—</template>
                          </td>
                          <td>{{ entry.tolerance_minutes ? formatDuration(entry.tolerance_minutes * 60) : "—" }}</td>
                          <td class="verdict-cell" :title="entry.verdict ?? ''">{{ entry.verdict || "—" }}</td>
                          <td>
                            <v-btn
                              v-if="playUrl(entry)"
                              size="x-small"
                              variant="tonal"
                              color="primary"
                              prepend-icon="mdi-play"
                              class="play-chip"
                              :title="`${t('Play new')}: ${entry.path ?? ''}`"
                              @click="play(entry)"
                            >
                              {{ t("Play new") }}</v-btn>
                            <!-- Always present: a missing button looks like a bug, a
                                 disabled one explains that the library holds no copy. -->
                            <v-btn
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-play-box-outline"
                              class="play-chip"
                              :disabled="!libraryPlayUrl(entry)"
                              :title="libraryPlayUrl(entry)
                                ? `${t('Play existing')}: ${entry.library_path ?? ''}`
                                : t('The library holds no copy of this recording')"
                              @click="playLibrary(entry)"
                            >
                              {{ t("Play ex.") }}</v-btn>
                            <v-btn
                              v-if="entry.path"
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-file-document-multiple-outline"
                              class="play-chip"
                              :title="entry.library_path ? `Text files and the library copy of ${entry.title}` : `Text files beside ${entry.title}`"
                              @click="openSidecars(entry.path, undefined, { path: entry.library_path, size: entry.library_size, minutes: entry.library_duration_minutes, resolution: entry.library_resolution })"
                            >
                              {{ t("RECINFO") }}</v-btn>
                            <!-- The library copy carries its own text files; the
                                 dialog above only names it. -->
                            <v-btn
                              v-if="entry.library_path"
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-file-document-multiple-outline"
                              class="play-chip"
                              :title="`Text files beside the library copy: ${entry.library_path}`"
                              @click="openSidecars(entry.library_path ?? '')"
                            >
                              {{ t("RECINFO EX.") }}</v-btn>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </template>

                <!-- Task: recordings the library already holds. One table, the
                     chips switch between the groups - the same shape as the short
                     pool, with the library copy beside the pool file. -->
                <template v-else>
                  <div v-if="!taskRows(task).length" class="empty-state compact">
                    {{ t("No recording matches this view.") }}</div>
                  <div v-else class="table-scroll">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'name')">{{ t("Name") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'name'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'year')">{{ t("Year") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'year'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'audio')">{{ t("Audio") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'audio'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'errors')">{{ t("Errors") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'errors'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'verdict')">{{ t("Existing verdict") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'verdict'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'planned')">{{ t("Planned") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'planned'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'missing')">{{ t("Missing") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'missing'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th class="sortable" @click="togglePoolSort(`${poolKey(task)}:duplicates`, 'tolerance')">{{ t("Tolerance") }}<v-icon v-if="poolSort[`${poolKey(task)}:duplicates`]?.field === 'tolerance'" :icon="poolSort[`${poolKey(task)}:duplicates`].descending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="entry in taskRows(task)" :key="entry.stem">
                          <td>
                            <v-checkbox-btn
                              :model-value="poolSelectionFor(task).includes(entry.stem)"
                              @update:model-value="togglePoolStem(task, entry.stem)"
                            />
                          </td>
                          <td>
                            <strong>{{ entry.name || entry.title }}</strong>
                            <!-- The file itself: two recordings of the same title
                                 are only distinguishable by their name. -->
                            <span class="table-subtitle pool-file">{{ entry.stem }}</span>
                          </td>
                          <td>{{ entry.year ?? "—" }}</td>
                          <td>{{ entry.audio ?? "—" }}</td>
                          <td>{{ entry.errors ?? "—" }}</td>
                          <td>{{ entry.verdict ?? "—" }}</td>
                          <td>{{ formatDuration(entry.planned_seconds) }}</td>
                          <td>
                            <strong v-if="(entry.shortfall_seconds ?? 0) > 0" class="text-error">{{ formatDuration(entry.shortfall_seconds) }}</strong>
                            <template v-else>—</template>
                          </td>
                          <td>{{ entry.tolerance_minutes ? formatDuration(entry.tolerance_minutes * 60) : "—" }}</td>
                          <td>
                            <v-btn
                              v-if="playUrl(entry)"
                              size="x-small"
                              variant="tonal"
                              color="primary"
                              prepend-icon="mdi-play"
                              class="play-chip"
                              :title="`${t('Play new')}: ${entry.path ?? ''}`"
                              @click="play(entry)"
                            >
                              {{ t("Play new") }}</v-btn>
                            <v-btn
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-play-box-outline"
                              class="play-chip"
                              :disabled="!libraryPlayUrl(entry)"
                              :title="libraryPlayUrl(entry)
                                ? `${t('Play existing')}: ${entry.library_path ?? ''}`
                                : t('The library holds no copy of this recording')"
                              @click="playLibrary(entry)"
                            >
                              {{ t("Play ex.") }}</v-btn>
                            <v-btn
                              v-if="entry.path"
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-file-document-multiple-outline"
                              class="play-chip"
                              :title="`Text files beside ${entry.title}`"
                              @click="openSidecars(entry.path)"
                            >
                              {{ t("RECINFO") }}</v-btn>
                            <!-- The library copy carries its own text files and is
                                 read on its own, not as context of the pool file. -->
                            <v-btn
                              v-if="entry.library_path"
                              size="x-small"
                              variant="outlined"
                              color="primary"
                              prepend-icon="mdi-file-document-multiple-outline"
                              class="play-chip"
                              :title="`Text files beside the library copy: ${entry.library_path}`"
                              @click="openSidecars(entry.library_path ?? '')"
                            >
                              {{ t("RECINFO EX.") }}</v-btn>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </template>
                <div v-if="poolSelectionFor(task).length" class="pool-actions">
                  <v-btn
                    v-if="task.move_target"
                    variant="outlined"
                    color="primary"
                    prepend-icon="mdi-folder-move-outline"
                    :disabled="poolMoving"
                    @click="poolMoveTask = task; poolMoveMode = 'move'"
                  >
                    {{ t("Move {count} to {folder}", { count: poolSelectionFor(task).length, folder: moveTargetName(task) }) }}
                  </v-btn>
                  <v-btn
                    variant="outlined"
                    color="error"
                    prepend-icon="mdi-delete-outline"
                    :disabled="poolMoving"
                    @click="poolMoveTask = task; poolMoveMode = 'archive'"
                  >
                    {{ t("Move {count} to the recycle bin", { count: poolSelectionFor(task).length }) }}
                  </v-btn>
                </div>
              </template>
            </v-card>


            <v-dialog :model-value="poolMoveTask !== null" max-width="620" persistent @update:model-value="(value) => { if (!value) poolMoveTask = null; }">
              <v-card class="confirm-card">
                <v-card-title>{{ poolMoveMode === 'move'
                  ? t("Move {count} recording(s) into {folder}?", { count: poolMoveTask ? poolSelectionFor(poolMoveTask).length : 0, folder: poolMoveTask ? moveTargetName(poolMoveTask) : "" })
                  : t("Move {count} recording(s) into the recycle bin?", { count: poolMoveTask ? poolSelectionFor(poolMoveTask).length : 0 }) }}</v-card-title>
                <v-card-text>
                  <p>{{ poolMoveMode === 'move'
                    ? t("The files leave the pool and land in the configured folder with their logs and text files. Nothing is deleted; a move can be undone by hand.")
                    : t("The files leave the pool and land in the recycle bin with their logs and text files. Nothing is deleted; a move can be undone by hand.") }}</p>
                  <p class="muted small-note">{{ poolMoveTask?.source }}</p>
                  <p class="muted small-note">{{ poolMoveMode === 'move' ? poolMoveTask?.move_target : poolMoveTask?.archive }}</p>
                  <p class="muted small-note">{{ t("{size} will be free.", { size: formatBytes(poolMoveTask ? poolSelectedSize(poolMoveTask) : 0) }) }}</p>
                </v-card-text>
                <v-card-actions>
                  <v-btn variant="text" @click="poolMoveTask = null">{{ t("Cancel") }}</v-btn>
                  <v-spacer />
                  <v-btn color="primary" :loading="poolMoving" @click="poolMoveTask && applyPoolMove(poolMoveTask)">
                    {{ poolMoveMode === 'move' ? t("Move to the folder") : t("Move to the recycle bin") }}
                  </v-btn>
                </v-card-actions>
              </v-card>
            </v-dialog>
          </v-window-item>

          <v-window-item value="decisions">
            <v-tabs v-model="planSection" class="section-tabs" color="primary" density="comfortable" align-tabs="start">
              <v-tab value="decisions">{{ t("Candidate decisions") }}</v-tab>
              <v-tab value="includes">{{ t("Include list") }}</v-tab>
              <v-tab value="exclusions">{{ t("Exclude list") }}</v-tab>
            </v-tabs>

            <v-window v-model="planSection" class="content-window">
              <v-window-item value="decisions">
                <section class="section-heading">
                  <div><div class="heading-line"><h2>{{ t("Candidate decisions") }} <span class="eyebrow">{{ t("Complete EPG snapshot") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("Rule explanations and the automatic timer-plan outcome for every reviewed event.") }}</div></v-card>
                </v-menu></div></div>
                  <div class="heading-actions">
                    <!-- The include list is a second count, so it sits beside the
                         first one instead of adding a row under the filters. -->
                    <div v-if="includes.length" class="include-list heading-include">
                      <span class="muted small-note">{{ t("{count} broadcasts on the include list.", { count: includes.length }) }}</span>
                      <v-btn size="small" variant="text" @click="activeTab = 'includes'">{{ t("Open the include list") }}</v-btn>
                    </div>
                    <v-chip variant="tonal">{{ t("{count} events", { count: decisions.length }) }}</v-chip>
                  </div>
                </section>

                <v-card class="content-card decision-filters">
                  <div class="filter-grid">
                    <v-select v-model="filterChannel" :items="decisionChannels" :label="t('Channel')" clearable density="compact" hide-details />
                    <v-combobox v-model="filterTitle" :items="decisionSearchSuggestions" :label="t('Title or subtitle')" clearable density="compact" hide-details hide-no-data class="filter-wide" @update:model-value="onDecisionText" @blur="decisionTyping = false" />
                    <DateField v-model="filterFrom" :label="t('From')" class="filter-date" />
                    <DateField v-model="filterTo" :label="t('To')" class="filter-date" />
                    <v-text-field v-model="filterMinMinutes" type="number" min="0" suffix="min" :label="t('Duration from')" density="compact" hide-details />
                    <v-text-field v-model="filterMaxMinutes" type="number" min="0" suffix="min" :label="t('Duration to')" density="compact" hide-details />
                    <v-select v-model="decisionTypeFilter" :items="typeOptions" item-title="title" item-value="value" :label="t('Type')" density="compact" hide-details />
                    <v-select v-model="filterRuleAction" :items="ruleActionOptions" item-title="title" item-value="value" :label="t('Rule decision')" density="compact" hide-details />
                    <v-select v-model="filterTimerPlan" :items="timerPlanOptions" item-title="title" item-value="value" :label="t('Timer plan')" density="compact" hide-details />
                    <v-select
                      v-model.number="decisionLimit"
                      class="filter-narrow"
                      :items="DECISION_PAGE_SIZES"
                      :label="t('Rows')"
                      density="compact"
                      hide-details
                    />
                    <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="filterChannel = null; filterTitle = ''; filterFrom = ''; filterTo = ''; filterMinMinutes = ''; filterMaxMinutes = ''; decisionTypeFilter = 'all'; filterRuleAction = 'all'; filterTimerPlan = 'all'" />
                  </div>
                  <p class="muted small-note">
                    {{ t("{shown} of {total} events match.", { shown: filteredDecisions.length, total: decisions.length }) }}
                    {{ t("Included broadcasts are recorded on their own, whatever the rules decide.") }}</p>
                  <v-alert v-if="includeError" type="error" variant="tonal" density="compact" class="run-error">{{ includeError }}</v-alert>
                  <v-alert v-if="includeNotice" type="info" variant="tonal" density="compact" class="run-error">{{ includeNotice }}</v-alert>
                </v-card>

                <v-card class="content-card table-card">
                  <!-- The action belongs to the table it acts on, like the timer
                       actions in the timer list heading. -->
                  <div class="card-heading">
                    <p class="eyebrow">{{ t("EPG DECISIONS") }}</p>
                    <v-btn class="filter-action" color="primary" :disabled="!selectedIncludable.length" @click="onIncludeSelected">
                      {{ t("Include {count}", { count: selectedIncludable.length }) }}
                    </v-btn>
                  </div>
                  <div v-if="!filteredDecisions.length" class="empty-state">{{ t("No decisions match these filters.") }}</div>
                  <div v-else class="table-scroll">
                    <table class="data-table">
                      <thead><tr>
                        <th></th>
                        <th class="sortable" @click="sortDecisionsBy('event')">{{ t("Event") }}<v-icon v-if="decisionSortField === 'event'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                        <th class="sortable" @click="sortDecisionsBy('channel')">{{ t("Channel") }}<v-icon v-if="decisionSortField === 'channel'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                        <th class="sortable" @click="sortDecisionsBy('runtime')">{{ t("Runtime") }}<v-icon v-if="decisionSortField === 'runtime'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                        <th class="sortable" @click="sortDecisionsBy('rule')">{{ t("Rule decision") }}<v-icon v-if="decisionSortField === 'rule'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                        <th class="sortable timer-plan-cell" @click="sortDecisionsBy('timer')">{{ t("Timer plan") }}<v-icon v-if="decisionSortField === 'timer'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                        <th class="sortable" @click="sortDecisionsBy('reason')">{{ t("Explanation") }}<v-icon v-if="decisionSortField === 'reason'" :icon="decisionSortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" /></th>
                      </tr></thead>
                      <tbody>
                        <tr
                          v-for="item in visibleDecisions"
                          :key="`${item.event.channel_id}-${item.event.event_id}-${item.event.pdc}-${item.event.start}`"
                          :data-decision="decisionKey(item)"
                        >
                          <td class="select-cell">
                            <!-- Tick and the three row actions share one line: stacked
                                 they made every row three buttons tall. -->
                            <div class="select-row">
                              <v-checkbox-btn
                                :model-value="!!item.movie_key && selectedDecisionKeys.includes(item.movie_key)"
                                :disabled="!item.movie_key"
                                density="compact"
                                @update:model-value="toggleDecision(item.movie_key)"
                              />
                              <!-- A title on both lists shows one state: the
                                   exclusion is what the engine applies, so the
                                   include button would promise nothing. -->
                              <v-btn
                                v-if="item.included && !item.excluded"
                                size="x-small"
                                variant="text"
                                class="list-state"
                                prepend-icon="mdi-check"
                                :title="t('Remove from the include list')"
                                @click="askRemoveFromList('include', item.include_key, item.event.title)"
                              >{{ t("Included") }}</v-btn>
                              <v-btn
                                v-else-if="!item.excluded"
                                size="x-small"
                                variant="text"
                                color="primary"
                                prepend-icon="mdi-plus"
                                :disabled="!item.movie_key"
                                @click="onIncludeBroadcast(item)"
                              >{{ t("Include") }}</v-btn>
                              <!-- A title already on the exclude list says so in
                                   the place the action would sit. -->
                              <v-btn
                                v-if="item.excluded"
                                size="x-small"
                                variant="text"
                                class="list-state"
                                prepend-icon="mdi-check"
                                :title="t('Remove from the exclude list')"
                                @click="askRemoveFromList('exclude', item.exclude_key, item.event.title)"
                              >{{ t("Included") }}</v-btn>
                              <v-btn
                                v-else
                                size="x-small"
                                variant="text"
                                color="error"
                                prepend-icon="mdi-cancel"
                                :disabled="!item.event.title"
                                @click="onExcludeBroadcast(item)"
                              >{{ t("Exclude") }}</v-btn>
                              <v-btn
                                v-if="item.event.description"
                                size="x-small"
                                variant="outlined"
                                color="primary"
                                prepend-icon="mdi-text-box-outline"
                                @click="showEventDescription(item)"
                              >{{ t("DESC") }}</v-btn>
                              <!-- The copy the plan compared against: the same
                                   dialog the library rows open, so the reason
                                   can be checked against the file. -->
                              <v-btn
                                v-if="item.copy_path"
                                size="x-small"
                                variant="outlined"
                                color="primary"
                                prepend-icon="mdi-file-multiple-outline"
                                :title="`${t('Files')}: ${item.copy_path}`"
                                @click="openSidecars(item.copy_path!)"
                              >{{ t("Files") }}</v-btn>
                            </div>
                          </td>
                          <td>
                            <strong>{{ item.event.title }}</strong>
                            <span v-if="item.event.subtitle" class="table-subtitle">{{ item.event.subtitle }}</span>
                            <span class="table-subtitle">{{ formatDate(item.event.start) }}</span>
                          </td>
                          <td>{{ item.event.channel_name || item.event.channel_id }}</td>
                          <td class="runtime-cell">{{ decisionRuntime(item) }}</td>
                          <td class="rule-cell">
                            <div class="rule-line">
                              <v-chip size="small" :color="actionColor(item.action)" variant="tonal">{{ item.action }}</v-chip>
                            </div>
                            <span class="table-subtitle">{{ t(item.origin === "llm" ? "LLM-derived" : item.origin === "rules" ? "Deterministic rule" : item.origin === "operator" ? "Operator override" : item.origin === "series" ? "Same series as an included episode" : item.origin === "library" ? "Series already in the library" : "Unresolved") }}
                              <span v-if='item.origin === "llm" && item.confidence !== null'> · {{ t("Confidence {percent}%", { percent: Math.round(item.confidence * 100) }) }}</span>
                            </span>
                          </td>
                          <td class="timer-plan-cell">
                            <v-chip size="small" :color="actionColor(item.timer_action)" variant="tonal">{{ tServer(item.timer_action) }}</v-chip>
                            <span class="table-subtitle">{{ item.file_name || item.movie_key || t("No canonical identity") }}</span>
                          </td>
                          <td><strong>{{ tServer(item.reason) }}</strong><span class="table-subtitle">{{ tServer(item.timer_reason) }}</span></td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <div v-if="decisionPageCount > 1" class="table-pager">
                    <span class="muted small-note">
                      {{ t("Page {page} of {pages}", { page: decisionWindow.pageIndex + 1, pages: decisionPageCount }) }} ·
                      {{ t("Showing {from}–{to} of {total}", { from: decisionWindow.from, to: decisionWindow.to, total: filteredDecisions.length }) }}
                    </span>
                    <div class="pager-buttons">
                      <v-btn size="small" variant="text" :disabled="decisionWindow.pageIndex === 0" @click="moveDecisionPage(-1)">{{ t("Previous") }}</v-btn>
                      <v-btn size="small" variant="text" :disabled="decisionWindow.pageIndex >= decisionPageCount - 1" @click="moveDecisionPage(1)">{{ t("Next") }}</v-btn>
                    </div>
                  </div>
                </v-card>
              </v-window-item>

              <v-window-item value="includes">
                <section class="section-heading">
                  <div><div class="heading-line"><h2>{{ t("Broadcasts recorded without a rule") }} <span class="eyebrow">{{ t("Include list") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("One row per title, alphabetically. An included broadcast is recorded whatever the rules decide, except when its series is excluded.") }}</div></v-card>
                </v-menu></div></div>
                  <v-chip variant="tonal">{{ t("{count} entries", { count: includes.length }) }}</v-chip>
                </section>
                <v-alert v-if="includeError" type="error" variant="tonal" density="compact" class="run-error">{{ includeError }}</v-alert>
                <v-alert v-if="includeNotice" type="info" variant="tonal" density="compact" class="run-error">{{ includeNotice }}</v-alert>
                <v-card class="content-card table-card">
                  <div v-if="!includes.length" class="empty-state">{{ t("Nothing on the include list. Pick a broadcast in the timer plan view.") }}</div>
                  <div v-else class="table-scroll">
                    <table class="data-table">
                      <thead><tr><th class="sortable" @click="toggleListSort('includes', 'label')">{{ t("Title") }}<v-icon v-if="listSortIcon('includes', 'label')" :icon="listSortIcon('includes', 'label') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'kind')">{{ t("Type") }}<v-icon v-if="listSortIcon('includes', 'kind')" :icon="listSortIcon('includes', 'kind') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'airings')">{{ t("Airings") }}<v-icon v-if="listSortIcon('includes', 'airings')" :icon="listSortIcon('includes', 'airings') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'next')">{{ t("Next") }}<v-icon v-if="listSortIcon('includes', 'next')" :icon="listSortIcon('includes', 'next') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'channel')">{{ t("Channel") }}<v-icon v-if="listSortIcon('includes', 'channel')" :icon="listSortIcon('includes', 'channel') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'plan')">{{ t("Plan") }}<v-icon v-if="listSortIcon('includes', 'plan')" :icon="listSortIcon('includes', 'plan') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('includes', 'added')">{{ t("Added") }}<v-icon v-if="listSortIcon('includes', 'added')" :icon="listSortIcon('includes', 'added') ?? ''" size="14" /></th><th></th></tr></thead>
                      <tbody>
                        <tr v-for="entry in sortedIncludes" :key="entry.key">
                          <td>{{ entry.label }}<span class="table-subtitle">{{ entry.key }}</span></td>
                          <td><v-chip size="small" variant="tonal">{{ entry.kind }}</v-chip></td>
                          <td>{{ entry.airings }}</td>
                          <td class="date-cell">{{ entry.next_start ? formatDate(entry.next_start) : "—" }}</td>
                          <td>{{ entry.next_channel || "—" }}</td>
                          <td>
                            <v-chip v-if="entry.next_plan" size="small" :color="actionColor(entry.next_plan)" variant="tonal">{{ entry.next_plan }}</v-chip>
                            <span v-else class="muted">—</span>
                          </td>
                          <td class="date-cell">{{ formatDate(entry.created_at) }}</td>
                          <td>
                            <v-btn size="small" variant="text" color="error" @click="onRemoveInclude(entry.key)">{{ t("Remove") }}</v-btn>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </v-card>
              </v-window-item>

              <v-window-item value="exclusions">
                    <p class="muted small-note">{{ t("An excluded name is never scheduled, whichever rule would match. A deleted exclusion makes it eligible again on the next cycle.") }}</p>
                    <div class="filter-grid exclusion-add">
                      <v-text-field
                        v-model="newExclusionName"
                        :label="t('Name to exclude')"
                        density="compact"
                        hide-details
                        :placeholder="t('NaturNah')"
                        @keyup.enter="onAddExclusionByName"
                      />
                      <v-btn color="primary" :loading="addingExclusion" :disabled="!newExclusionName.trim()" @click="onAddExclusionByName">
                        {{ t("Exclude") }}</v-btn>
                    </div>
                    <p class="muted small-note">
                      {{ t("A name covers its issues as well: excluding") }}<em>{{ t("NaturNah") }}</em> {{ t("also covers") }}<em>{{ t("NaturNah: Die Robbenwächter") }}</em>{{ t(". The separator after the name is what keeps a different programme starting with the same words untouched.") }}</p>
                    <div v-if="!exclusions.length" class="empty-state">{{ t("No name excluded.") }}</div>
                    <div v-else class="table-scroll">
                      <table class="data-table">
                        <thead><tr><th class="sortable" @click="toggleListSort('exclusions', 'label')">{{ t("Name") }}<v-icon v-if="listSortIcon('exclusions', 'label')" :icon="listSortIcon('exclusions', 'label') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('exclusions', 'identity')">{{ t("Identity") }}<v-icon v-if="listSortIcon('exclusions', 'identity')" :icon="listSortIcon('exclusions', 'identity') ?? ''" size="14" /></th><th></th></tr></thead>
                        <tbody>
                          <tr v-for="entry in sortedExclusions" :key="entry.key">
                            <td><strong>{{ entry.label }}</strong></td>
                            <td class="muted small-note">{{ entry.key }}</td>
                            <td>
                              <v-chip v-if="entry.source === 'config'" size="small" variant="text" prepend-icon="mdi-file-cog-outline">{{ t("from config") }}</v-chip>
                              <v-btn v-else size="small" variant="text" prepend-icon="mdi-close" @click="onRemoveExclusion(entry.key)">{{ t("Remove") }}</v-btn>
                            </td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
              </v-window-item>
            </v-window>
          </v-window-item>


          <v-window-item value="timers">
            <section class="section-heading">
              <div><div class="heading-line"><h2>{{ t("Scheduled timers") }} <span class="eyebrow">{{ t("Live DVBMS timer list") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("Only confirmed app-managed timers are reconciled. Manual and legacy timers remain untouched.") }}</div></v-card>
                </v-menu></div></div>
              <v-chip variant="tonal">{{ t("{managed} managed · {external} external", { managed: timers.managed.length, external: timers.external.length }) }}</v-chip>
            </section>
            <v-card v-if="timerList === 'managed' || timerList === 'external'" class="content-card decision-filters">
              <div class="filter-grid">
                <v-combobox
                  v-model="timerChannelFilter"
                  :items="timerChannels"
                  :label="t('Channel')"
                  clearable
                  density="compact"
                  hide-details
                />
                <v-combobox
                  v-model="timerTextFilter"
                  :items="timerTextSuggestionItems"
                  :label="t('Title, subtitle or series')"
                  clearable
                  density="compact"
                  hide-details
                  class="filter-wide"
                  @update:search="(value) => refreshTimerSuggestions(value ?? '')"
                />
                <DateField v-model="timerFrom" :label="t('From')" class="filter-date" />
                <DateField v-model="timerTo" :label="t('To')" class="filter-date" />
                <v-text-field v-model="timerMinMinutes" type="number" min="0" suffix="min" :label="t('Duration from')" class="filter-narrow" density="compact" hide-details />
                <v-text-field v-model="timerMaxMinutes" type="number" min="0" suffix="min" :label="t('Duration to')" class="filter-narrow" density="compact" hide-details />
                <v-text-field v-model="timerYearFrom" type="number" min="1888" :label="t('Year from')" class="filter-year" density="compact" hide-details clearable />
                <v-text-field v-model="timerYearTo" type="number" min="1888" :label="t('Year to')" class="filter-year" density="compact" hide-details clearable />
                <v-combobox
                  v-model="timerReasonFilter"
                  :items="timerReasons"
                  :label="t('Reason')"
                  clearable
                  density="compact"
                  hide-details
                />
                <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :disabled="!timerFilterActive" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="clearTimerFilters" />
              </div>
              <p class="muted small-note">
                {{ t("{selected} of {total} open timers match.", { selected: selectedTimers.length, total: timerBaseCount }) }}
                <template v-if="timerFilterActive"> {{ t("The switch above shows matching / total.") }}</template>
                {{ t("Channel, title and reason offer the values in use and also accept typed text.") }}</p>
            </v-card>

            <v-card class="content-card table-card">
              <div class="card-heading timer-list-heading">
                <div>
                  <h3>{{ timerListTitle }} <span class="eyebrow">{{ t("Timer overview") }}</span></h3>
                </div>
                <v-select
                  v-model="timerTypeFilter"
                  :items="typeOptions"
                  item-title="title"
                  item-value="value"
                  :label="t('Type')"
                  density="compact"
                  hide-details
                  class="type-filter"
                />
                <v-btn-toggle v-model="timerList" mandatory divided density="comfortable" variant="outlined">
                  <v-btn value="managed">
                    {{ t("Managed · {count}", { count: timersAvailable ? openManaged.length : "?" }) }}<template v-if="timersAvailable && timerFilterActive"> / {{ openManagedAll.length }}</template>
                  </v-btn>
                  <v-btn value="external">
                    {{ t("External · {count}", { count: timersAvailable ? openExternal.length : "?" }) }}<template v-if="timersAvailable && timerFilterActive"> / {{ openExternalAll.length }}</template>
                  </v-btn>
                  <v-btn value="caps">{{ t("Caps · {count}", { count: timersAvailable ? timerGroups.length : "?" }) }}</v-btn>
                </v-btn-toggle>
                <v-btn size="small" variant="text" @click="onDeleteDuplicates">{{ t("Remove duplicate timers") }}</v-btn>
              </div>

              <v-alert v-if="!timersAvailable" type="warning" variant="tonal" density="compact" class="run-error">
                <div class="run-error-title">{{ t("The timer list could not be read") }}</div>
                <div class="muted small-note">{{ apiErrors.timers }}</div>
                <div class="muted small-note">{{ t("The counts above show \"?\" until a refresh succeeds. Reload once the running cycle has finished.") }}</div>
              </v-alert>

              <v-card v-if="timerList === 'external'" class="content-card decision-filters">
                <div class="card-heading">
                  <div>
                    <h3>{{ t("Redundant foreign timers") }} <span class="eyebrow">{{ t("Capacity") }}</span></h3>
                  </div>
                  <v-btn size="small" variant="text" :loading="checkingRedundant" @click="onCheckRedundant">{{ t("Check") }}</v-btn>
                  <v-btn
                    size="small"
                    variant="text"
                    color="error"
                    :loading="deletingExternal"
                    :disabled="!openExternalAll.length"
                    @click="deleteExternalDialog = true"
                  >{{ t("Delete all {count}", { count: openExternalAll.length }) }}</v-btn>
                </div>
                <p class="muted small-note">
                  {{ t("A foreign timer is redundant when a managed timer already records the same broadcast, or when the library holds that recording in a quality that passes the policy.") }}</p>
                <template v-if="redundantExternal">
                  <p v-if="!redundantExternal.count" class="muted small-note">{{ t("No redundant foreign timer found.") }}</p>
                  <template v-else>
                    <p class="muted small-note">
                      <strong>{{ redundantExternal.count }}</strong> {{ t("foreign timer(s) would record something that is already there.") }}</p>
                    <div class="table-scroll">
                      <table class="data-table">
                        <thead><tr><th class="sortable" @click="toggleListSort('redundant', 'title')">{{ t("Timer") }}<v-icon v-if="listSortIcon('redundant', 'title')" :icon="listSortIcon('redundant', 'title') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('redundant', 'start')">{{ t("Start") }}<v-icon v-if="listSortIcon('redundant', 'start')" :icon="listSortIcon('redundant', 'start') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('redundant', 'reason')">{{ t("Why it is redundant") }}<v-icon v-if="listSortIcon('redundant', 'reason')" :icon="listSortIcon('redundant', 'reason') ?? ''" size="14" /></th></tr></thead>
                        <tbody>
                          <tr v-for="entry in sortedRedundant" :key="entry.timer_id">
                            <td>{{ entry.title }}</td>
                            <td class="runtime-cell">{{ formatDate(entry.start) }}</td>
                            <td class="muted small-note">{{ entry.reason }}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                    <v-btn color="warning" variant="tonal" size="small" :loading="deletingRedundant" @click="deleteRedundantDialog = true">
                      {{ t("Delete {count} timer(s)", { count: redundantExternal.count }) }}
                    </v-btn>
                  </template>
                </template>
              </v-card>

              <v-alert v-if="unreportedCount" type="warning" variant="tonal" density="compact" class="run-error">
                <div class="run-error-title">{{ t("{count} managed timer(s) carry no recorded reason", { count: unreportedCount }) }}</div>
                <div class="muted small-note">
                  {{ t("The journal entry for these timers could not be matched: DVBMS reissued their ids, so the stored reason is not found. Deleting and recreating them restores it. The count uses the same lookup as the deletion, so both always agree.") }}</div>
                <v-btn size="small" variant="text" class="purge-button" @click="confirmPurge = true">{{ t("Delete and recreate") }}</v-btn>
              </v-alert>

              <v-dialog v-model="confirmPurge" max-width="460">
                <v-card>
                  <v-card-title>{{ t("Delete {count} timer(s) without a reason?", { count: unreportedCount }) }}</v-card-title>
                  <v-card-text>
                    {{ t("Each managed timer is removed through the journaled delete path. Nothing runs after this click: the next scheduled cycle plans the airings that are still wanted again, this time with their reason.") }}</v-card-text>
                  <v-card-actions>
                    <v-spacer />
                    <v-btn variant="text" @click="confirmPurge = false">{{ t("Cancel") }}</v-btn>
                    <v-btn color="warning" :loading="purging" @click="onPurgeUnreported">{{ t("Delete") }}</v-btn>
                  </v-card-actions>
                </v-card>
              </v-dialog>

              <v-alert v-if="exclusionError" type="error" variant="tonal" density="compact" class="run-error">{{ exclusionError }}</v-alert>
              <v-alert v-if="exclusionNotice" type="info" variant="tonal" density="compact" class="run-error">{{ exclusionNotice }}</v-alert>


              <template v-if="timerList !== 'caps'">
                <TimerTable
                  :items="timerPageRows"
                  :timezone="status?.timezone ?? config?.timer.timezone ?? 'Europe/Berlin'"
                  :sort-field="timerSortField"
                  :sort-descending="timerSortDescending"
                  :show-status="false"
                  @sort="sortTimers"
                  @exclude="onExcludeTimer"
                  @text="(timer) => timer.existing && openSidecars(timer.existing)"
                  @desc="showTimerDescription"
                  @play="play"
                />
                <div v-if="selectedTimers.length > TIMER_PAGE_SIZE" class="table-pager">
                  <span class="muted small-note">{{ timerPageLabel }}</span>
                  <div class="pager-buttons">
                    <v-btn size="small" variant="text" :disabled="timerPage === 0" @click="timerPage--">{{ t("Previous") }}</v-btn>
                    <v-btn size="small" variant="text" :disabled="timerPage >= timerPageCount - 1" @click="timerPage++">{{ t("Next") }}</v-btn>
                  </div>
                </div>
              </template>

              <template v-else>
                <p class="muted small-note">{{ t("Managed and external timers count toward the cap. Date coverage uses DVBMS service dates; unresolved movie identities are shown as unknown.") }}</p>
                <div v-if="!timerGroups.length" class="empty-state">{{ t("No active or future timers.") }}</div>
                <div v-else class="table-scroll">
                  <table class="data-table">
                    <thead><tr><th class="sortable" @click="toggleListSort('caps', 'label')">{{ t("Movie identity") }}<v-icon v-if="listSortIcon('caps', 'label')" :icon="listSortIcon('caps', 'label') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('caps', 'open')">{{ t("Open timers / cap") }}<v-icon v-if="listSortIcon('caps', 'open')" :icon="listSortIcon('caps', 'open') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('caps', 'dates')">{{ t("Service dates") }}<v-icon v-if="listSortIcon('caps', 'dates')" :icon="listSortIcon('caps', 'dates') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('caps', 'state')">{{ t("Policy state") }}<v-icon v-if="listSortIcon('caps', 'state')" :icon="listSortIcon('caps', 'state') ?? ''" size="14" /></th></tr></thead>
                    <tbody>
                      <tr v-for="group in capPageRows" :key="group.id">
                        <td><strong>{{ group.label }}</strong></td>
                        <td>
                          <v-chip size="small" :color="!group.identityKnown ? 'warning' : group.cap !== null && group.openCount > group.cap ? 'error' : 'success'" variant="tonal">
                            {{ group.openCount }} / {{ group.identityKnown ? group.cap ?? "unknown" : "unknown" }}
                          </v-chip>
                        </td>
                        <td>{{ group.serviceDates.join(", ") }}</td>
                        <td>{{ t(!group.identityKnown ? "Identity unresolved" : group.cap === null ? "Cap unavailable" : group.openCount > group.cap ? "Over cap" : group.openCount === group.cap ? "At cap" : "Within cap") }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div v-if="timerGroups.length > CAP_PAGE_SIZE" class="table-pager">
                  <span class="muted small-note">{{ capPageLabel }}</span>
                  <div class="pager-buttons">
                    <v-btn size="small" variant="text" :disabled="capPage === 0" @click="capPage--">{{ t("Previous") }}</v-btn>
                    <v-btn size="small" variant="text" :disabled="capPage >= capPageCount - 1" @click="capPage++">{{ t("Next") }}</v-btn>
                  </div>
                </div>
              </template>
            </v-card>
          </v-window-item>

          

          <v-window-item value="users">
            <section class="section-heading">
              <div>
                <div class="heading-line"><h2>{{ t("Accounts") }} <span class="eyebrow">{{ t("Access and roles") }}</span></h2></div>
              </div>
            </section>
            <UserAdmin :self="session?.username ?? ''" />
          </v-window-item>

          <v-window-item value="chat">
            <section class="section-heading">
              <div><div class="heading-line"><h2>{{ t("Chat") }} <span class="eyebrow">{{ t("Questions for the service") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("Questions about scheduled recordings, the library and the service itself. Every answer rests on one of the prepared queries; which one was used is noted below it. Every conversation is archived.") }}</div></v-card>
                </v-menu></div></div>
              <div class="heading-actions">
                <v-btn variant="outlined" prepend-icon="mdi-help-circle-outline" @click="chatHelp = true">{{ t("How to ask") }}</v-btn>
                <v-btn variant="outlined" prepend-icon="mdi-plus" @click="newChat" :disabled="!chatMessages.length">{{ t("New chat") }}</v-btn>
                <v-btn variant="outlined" prepend-icon="mdi-history" @click="openChatPicker">{{ t("Continue chat") }}</v-btn>
                <v-btn
                  variant="outlined"
                  color="error"
                  prepend-icon="mdi-delete-outline"
                  :disabled="!chatMessages.length"
                  @click="chatDeleteConfirm = true"
                >
                  {{ t("Delete chat") }}</v-btn>
              </div>
            </section>

            <v-dialog v-model="chatPicker" max-width="640">
              <v-card>
                <v-card-title>{{ t("Archived conversations") }}</v-card-title>
                <v-card-text>
                  <div v-if="chatPickerLoading && !chatArchive.length" class="empty-state">{{ t("Loading…") }}</div>
                  <div v-else-if="!chatArchive.length" class="empty-state">{{ t("No conversation archived yet.") }}</div>
                  <v-list v-else density="compact" class="chat-archive">
                    <v-list-item
                      v-for="entry in chatArchive"
                      :key="entry.chat_id"
                      :title="entry.title"
                      :subtitle="`${formatDate(entry.updated_at)} · ${entry.messages} messages`"
                      :active="entry.chat_id === chatId"
                      @click="continueArchivedChat(entry.chat_id)"
                    >
                      <template #append>
                        <v-icon icon="mdi-arrow-right" size="small" />
                      </template>
                    </v-list-item>
                  </v-list>
                </v-card-text>
                <v-card-actions>
                  <v-spacer />
                  <v-btn variant="text" @click="chatPicker = false">{{ t("Close") }}</v-btn>
                </v-card-actions>
              </v-card>
            </v-dialog>

            <v-dialog v-model="chatDeleteConfirm" max-width="480">
              <v-card>
                <v-card-title>{{ t("Delete this conversation?") }}</v-card-title>
                <v-card-text>
                  {{ t("The archived thread is removed from the service. Other conversations stay.") }}</v-card-text>
                <v-card-actions>
                  <v-spacer />
                  <v-btn variant="text" @click="chatDeleteConfirm = false">{{ t("Cancel") }}</v-btn>
                  <v-btn color="error" variant="flat" @click="deleteCurrentChat">{{ t("Delete") }}</v-btn>
                </v-card-actions>
              </v-card>
            </v-dialog>

            <v-dialog v-model="chatHelp" max-width="760" scrollable>
              <v-card>
                <v-card-title>{{ t("How to ask") }}</v-card-title>
                <v-card-text class="chat-help">
                  <p>{{ t("Ask in your own words, one question per turn. The answer is built from this service's data: it names the query it used and never invents a title, a date or a number.") }}</p>

                  <h4>{{ t("What it answers") }}</h4>
                  <ul>
                    <li>{{ t("Recordings: whether a work is in the library, which episodes exist, genre, resolution and your own marks.") }}</li>
                    <li>{{ t("Timer plan: what gets recorded next, why an airing was not planned, how the last cycle went.") }}</li>
                    <li>{{ t("EPG: when something airs and whether the rules include or exclude it.") }}</li>
                    <li>{{ t("Recommendations: films above an IMDb rating, without the ones you marked seen, wanted or not interesting.") }}</li>
                  </ul>

                  <h4>{{ t("What it does not do") }}</h4>
                  <ul>
                    <li>{{ t("General knowledge or the web - only what this service stored.") }}</li>
                    <li>{{ t("A rating it does not have: it says the value is missing instead of guessing one.") }}</li>
                    <li>{{ t("Change timers on its own - a full cycle is only offered, never run silently.") }}</li>
                  </ul>

                  <h4>{{ t("Examples") }}</h4>
                  <p class="muted">{{ t("Click an example to put it into the question field.") }}</p>
                  <div class="chat-help-examples">
                    <v-btn
                      v-for="example in chatExamples"
                      :key="example"
                      size="small"
                      variant="tonal"
                      class="chat-example"
                      @click="useChatExample(example)"
                    >{{ example }}</v-btn>
                  </div>

                  <p class="muted">{{ t("If the data is old, the answer says so and offers a full cycle; nothing is written to the timers without that confirmation.") }}</p>
                </v-card-text>
                <v-card-actions>
                  <v-spacer />
                  <v-btn color="primary" @click="chatHelp = false">{{ t("Close") }}</v-btn>
                </v-card-actions>
              </v-card>
            </v-dialog>

            <v-card class="content-card chat-card">
              <div v-if="playTargetNames.length > 1" class="chat-target">
                <PlaybackTarget v-model="playTarget" :targets="playTargetNames" />
              </div>
              <div v-if="!chatMessages.length" class="empty-state">
                {{ t("Examples: “Which crime dramas get recorded next week?” · “Do we have Stralsund - Tote Träume?” · “When was the last plan?”") }}</div>
              <div v-else class="chat-log">
                <div v-for="(message, index) in chatMessages" :key="index" class="chat-entry">
                  <div :class="['chat-bubble', message.role === 'user' ? 'chat-user' : 'chat-assistant']">
                    {{ message.content }}
                  </div>
                  <!-- Which instance answered belongs to the answer, not to the thread:
                       several endpoints serve the chat, and a footer only ever
                       named the last one. -->
                  <div
                    v-if="message.role === 'assistant' && answerRecordings(message).length"
                    class="chat-recordings"
                  >
                    <div
                      v-for="recording in answerRecordings(message)"
                      :key="recording.key"
                      class="chat-recording"
                    >
                      <span class="chat-recording-title">
                        <span v-if="recording.number !== null" class="chat-recording-number">
                          {{ recording.number }}
                        </span>
                        {{ recording.label }}
                      </span>
                      <v-btn
                        v-if="playUrl(recording)"
                        size="x-small"
                        variant="tonal"
                        color="primary"
                        @click="play(recording)"
                      >
                        {{ t("Play") }}</v-btn>
                    </div>
                  </div>
                  <div v-if="message.served_by?.model || message.took_seconds" class="chat-served-by">
                    <span v-if="message.served_by?.model">
                      {{ t("{model} on {url}", { model: message.served_by.model ?? "", url: message.served_by.base_url ?? "" }) }}
                    </span>
                    <span v-if="message.took_seconds">
                      {{ message.served_by?.model ? " · " : "" }}{{ formatSeconds(message.took_seconds) }}
                    </span>
                  </div>
                </div>
                <div v-if="chatToolCalls.length" class="chat-tools">
                  <span class="muted small-note">{{ t("Basis:") }}</span>
                  <v-chip
                    v-for="call in chatToolCalls"
                    :key="call.name + JSON.stringify(call.arguments)"
                    size="small"
                    variant="tonal"
                    :color="call.ok ? 'success' : 'error'"
                  >
                    {{ call.name }}{{ Object.keys(call.arguments).length ? " · " + Object.values(call.arguments).join(", ") : "" }}
                  </v-chip>
                </div>
                <v-expansion-panels
                  v-if="chatToolCalls.some((call) => call.result)"
                  variant="accordion"
                  class="chat-tool-details"
                >
                  <v-expansion-panel
                    v-for="call in chatToolCalls.filter((entry) => entry.result)"
                    :key="'result-' + call.name + JSON.stringify(call.arguments)"
                    :title="`Ergebnis von ${call.name} — ${callResultSummary(call)}`"
                    elevation="0"
                  >
                    <v-expansion-panel-text>
                      <div v-if="playLinks(call).length" class="chat-tools">
                        <span class="muted small-note">{{ t("Play:") }}</span>
                        <v-chip
                          v-for="link in playLinks(call)"
                          :key="link.url"
                          tag="a"
                          :href="link.url"
                          size="small"
                          variant="tonal"
                          color="primary"
                        >
                          {{ link.label }}<span v-if="link.platform"> · {{ link.platform }}</span>
                        </v-chip>
                      </div>
                      <pre class="error-trace">{{ prettyResult(call.result) }}</pre>
                    </v-expansion-panel-text>
                  </v-expansion-panel>
                </v-expansion-panels>
              </div>

              <v-alert v-if="chatError" type="error" variant="tonal" density="compact" class="run-error">{{ chatError }}</v-alert>

              <v-card v-if="chatOffer" variant="tonal" class="chat-offer">
                <v-card-text>
                  <strong>{{ t("Data is out of date.") }}</strong>
                  <span v-if="chatOffer.freshness?.reasons?.length"> {{ chatOffer.freshness.reasons.join("; ") }}.</span>
                  {{ t("A reconciliation takes {duration}.", { duration: chatOffer.estimate?.label || t("unknown") }) }}
                </v-card-text>
                <v-card-actions>
                  <v-btn color="primary" :loading="chatReconciling" @click="startChatReconcile">
                    {{ t("Run full cycle") }}</v-btn>
                  <v-btn variant="text" @click="chatOffer = null">{{ t("Not now") }}</v-btn>
                </v-card-actions>
              </v-card>

              <div class="chat-input">
                <v-textarea
                  v-model="chatInput"
                  :label="t('Question')"
                  rows="2"
                  auto-grow
                  density="compact"
                  hide-details
                  @keydown.enter.exact.prevent="sendChatMessage"
                />
                <v-btn color="primary" :loading="chatSending" :disabled="!chatInput.trim()" @click="sendChatMessage">
                  {{ t("Send") }}</v-btn>
              </div>
            </v-card>
          </v-window-item>

          <v-window-item value="log">
            <section class="section-heading">
              <div>
                <div class="heading-line"><h2>{{ t("Log") }} <span class="eyebrow">{{ t("What the service noticed") }}</span></h2>
                  <v-menu location="bottom start" offset="6">
                    <template #activator="{ props }">
                      <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                    </template>
                    <v-card class="info-card"><div class="info-text">{{ t("Problems the service classified as ERROR, WARNING or INFO. Every entry names the place it is about: the button jumps to that row. The same lines are written to state/application.log.") }}</div></v-card>
                  </v-menu>
                </div>
              </div>
              <div class="heading-actions">
                <v-chip variant="tonal" color="error">{{ t("{count} errors", { count: logCounts.error ?? 0 }) }}</v-chip>
                <v-chip variant="tonal" color="warning">{{ t("{count} warnings", { count: logCounts.warning ?? 0 }) }}</v-chip>
                <v-chip variant="tonal">{{ t("{count} infos", { count: logCounts.info ?? 0 }) }}</v-chip>
                <v-btn variant="text" :loading="logLoading" @click="loadLog()">{{ t("Refresh") }}</v-btn>
              </div>
            </section>

            <v-card class="content-card decision-filters">
              <div class="filter-grid log-filters">
                <v-select
                  v-model="logLevel"
                  :items="logLevelOptions"
                  :label="t('Class')"
                  density="compact"
                  hide-details
                  clearable
                  @update:model-value="loadLog(true)"
                />
                <DateField :model-value="logSince" :label="t('From')" class="filter-date" @update:model-value="(value) => { logSince = value; loadLog(true); }" />
                <DateField :model-value="logUntil" :label="t('To')" class="filter-date" @update:model-value="(value) => { logUntil = value; loadLog(true); }" />
                <v-btn icon="mdi-filter-remove-outline" variant="text" size="small" :title="t('Clear filters')" :aria-label="t('Clear filters')" @click="clearLogFilters" />
                <v-btn
                  variant="text"
                  color="error"
                  prepend-icon="mdi-delete-sweep-outline"
                  @click="onClearLog"
                >{{ t("Clear the log") }}</v-btn>
              </div>
              <p class="muted small-note">{{ t("The same lines are appended to state/application.log; a repeated problem keeps one row and counts its occurrences.") }}</p>
            </v-card>

            <v-alert v-if="logError" type="error" variant="tonal" density="compact" class="run-error">{{ logError }}</v-alert>

            <v-card class="content-card table-card">
              <div class="card-heading">
                <p class="eyebrow">{{ t("ENTRIES") }}</p>
                <span class="panel-meta">{{ t("{count} entries", { count: logTotal }) }}</span>
              </div>
              <div v-if="!logEntries.length" class="empty-state">{{ t("Nothing logged for this filter.") }}</div>
              <div v-else class="table-scroll">
                <table class="data-table">
                  <thead>
                    <tr><th class="sortable" @click="toggleListSort('log', 'when')">{{ t("When") }}<v-icon v-if="listSortIcon('log', 'when')" :icon="listSortIcon('log', 'when') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('log', 'level')">{{ t("Class") }}<v-icon v-if="listSortIcon('log', 'level')" :icon="listSortIcon('log', 'level') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('log', 'area')">{{ t("Area") }}<v-icon v-if="listSortIcon('log', 'area')" :icon="listSortIcon('log', 'area') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('log', 'message')">{{ t("Message") }}<v-icon v-if="listSortIcon('log', 'message')" :icon="listSortIcon('log', 'message') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('log', 'count')">{{ t("Count") }}<v-icon v-if="listSortIcon('log', 'count')" :icon="listSortIcon('log', 'count') ?? ''" size="14" /></th><th></th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="entry in sortedLog" :key="entry.entry_id">
                      <td class="date-cell">{{ formatDate(entry.last_seen_at) }}</td>
                      <td><v-chip size="small" variant="tonal" :color="logLevelColor(entry.level)">{{ entry.level.toUpperCase() }}</v-chip></td>
                      <td>{{ entry.area }}</td>
                      <td>
                        {{ entry.message }}
                        <span v-if="entry.detail" class="table-subtitle">{{ entry.detail }}</span>
                      </td>
                      <td>{{ entry.occurrences }}</td>
                      <td>
                        <v-btn
                          v-if="entry.link && entry.link.includes('fix=remove-include')"
                          size="x-small"
                          variant="tonal"
                          color="primary"
                          prepend-icon="mdi-wrench-outline"
                          @click="fixLogEntry(entry)"
                        >{{ t("Remove the include entry") }}</v-btn>
                        <v-btn
                          v-if="entry.link"
                          size="x-small"
                          variant="outlined"
                          color="primary"
                          prepend-icon="mdi-arrow-top-right"
                          @click="openLogTarget(entry.link)"
                        >{{ t("Go to the entry") }}</v-btn>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div v-if="logPageCount > 1" class="table-pager">
                <span class="muted small-note">{{ t("Page {page} of {pages}", { page: logPage + 1, pages: logPageCount }) }}</span>
                <div class="pager-buttons">
                  <v-btn size="small" variant="text" :disabled="logPage === 0" @click="logPage--, loadLog()">{{ t("Previous") }}</v-btn>
                  <v-btn size="small" variant="text" :disabled="logPage >= logPageCount - 1" @click="logPage++, loadLog()">{{ t("Next") }}</v-btn>
                </div>
              </div>
            </v-card>
          </v-window-item>

          <v-window-item value="history">
            <section class="section-heading">
              <div><div class="heading-line"><h2>{{ t("Run history") }} <span class="eyebrow">{{ t("Reconciliation runs") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("One row per cycle. Open a run to see its phase timings, its conflicts and the timer operations it performed.") }}</div></v-card>
                </v-menu></div></div>
              <v-chip variant="tonal">{{ t("{count} runs", { count: runs.length }) }}</v-chip>
            </section>
            <v-card class="content-card table-card">
              <div v-if="!runs.length" class="empty-state">{{ t("No cycle has been recorded yet.") }}</div>
              <div v-else class="table-scroll">
                <table class="data-table">
                  <thead><tr><th class="sortable" @click="toggleListSort('runs', 'started')">{{ t("Started") }}<v-icon v-if="listSortIcon('runs', 'started')" :icon="listSortIcon('runs', 'started') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'duration')">{{ t("Duration") }}<v-icon v-if="listSortIcon('runs', 'duration')" :icon="listSortIcon('runs', 'duration') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'status')">{{ t("Status") }}<v-icon v-if="listSortIcon('runs', 'status')" :icon="listSortIcon('runs', 'status') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'trigger')">{{ t("Trigger") }}<v-icon v-if="listSortIcon('runs', 'trigger')" :icon="listSortIcon('runs', 'trigger') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'added')">{{ t("Added") }}<v-icon v-if="listSortIcon('runs', 'added')" :icon="listSortIcon('runs', 'added') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'edited')">{{ t("Edited") }}<v-icon v-if="listSortIcon('runs', 'edited')" :icon="listSortIcon('runs', 'edited') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'deleted')">{{ t("Deleted") }}<v-icon v-if="listSortIcon('runs', 'deleted')" :icon="listSortIcon('runs', 'deleted') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'skipped')">{{ t("Skipped") }}<v-icon v-if="listSortIcon('runs', 'skipped')" :icon="listSortIcon('runs', 'skipped') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'managed')">{{ t("Managed") }}<v-icon v-if="listSortIcon('runs', 'managed')" :icon="listSortIcon('runs', 'managed') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'events')">{{ t("Events") }}<v-icon v-if="listSortIcon('runs', 'events')" :icon="listSortIcon('runs', 'events') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('runs', 'library')">{{ t("Library") }}<v-icon v-if="listSortIcon('runs', 'library')" :icon="listSortIcon('runs', 'library') ?? ''" size="14" /></th></tr></thead>
                  <tbody>
                    <tr v-for="run in sortedRuns" :key="run.run_id" class="clickable-row" @click="openRun(run.run_id)">
                      <td class="date-cell">{{ formatDate(run.started_at) }}</td>
                      <td>{{ runDuration(run) }}</td>
                      <td><v-chip size="small" :color="actionColor(run.status)" variant="tonal">{{ run.status }}</v-chip><span v-if="run.error" class="table-subtitle error-text">{{ run.error }}</span></td>
                      <td>{{ tServer(run.trigger) }}</td>
                      <td>{{ run.added }}</td>
                      <td>{{ run.edited }}</td>
                      <td>{{ run.deleted }}</td>
                      <td>{{ run.skipped }}</td>
                      <td>{{ run.managed_timers ?? "—" }}</td>
                      <td>{{ run.epg_events ?? "—" }}</td>
                      <td>{{ run.library_movies ?? "—" }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </v-card>

            <section class="section-heading">
              <div><div class="heading-line"><h2>{{ t("Timer operations") }} <span class="eyebrow">{{ t("Persistent mutation journal") }}</span></h2>
                <v-menu location="bottom start" offset="6">
                  <template #activator="{ props }">
                    <v-btn v-bind="props" class="info-button" icon="mdi-information-outline" variant="text" size="small" :title="t('About this view')" :aria-label="t('About this view')" />
                  </template>
                  <v-card class="info-card"><div class="info-text">{{ t("The newest entries of the durable journal across all runs. Sensitive payloads are not exposed.") }}</div></v-card>
                </v-menu></div></div>
              <v-chip variant="tonal">{{ t("{count} entries", { count: history.length }) }}</v-chip>
            </section>
            <v-card class="content-card table-card">
              <div v-if="!history.length" class="empty-state">{{ t("No timer mutations have been recorded yet.") }}</div>
              <div v-else class="table-scroll">
                <table class="data-table">
                  <thead><tr><th>{{ t("Updated") }}</th><th>{{ t("Action") }}</th><th>{{ t("Outcome") }}</th><th>{{ t("Movie") }}</th><th>{{ t("Operation / event") }}</th></tr></thead>
                  <tbody>
                    <tr v-for="entry in history" :key="entry.operation_id">
                      <td class="date-cell">{{ formatDate(entry.updated_at) }}</td>
                      <td><v-chip size="small" variant="tonal">{{ entry.action }}</v-chip></td>
                      <td><v-chip size="small" :color="actionColor(entry.status)" variant="tonal">{{ entry.status }}</v-chip><span v-if="entry.error" class="table-subtitle error-text">{{ entry.error }}</span></td>
                      <td>{{ entry.movie_key }}</td>
                      <td><span>{{ entry.operation_id }}</span><span class="table-subtitle">{{ entry.event_key }}</span></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </v-card>
          </v-window-item>
        </v-window>

        <v-dialog :model-value="listRemoval !== null" max-width="640" @update:model-value="(value) => { if (!value) listRemoval = null; }">
              <v-card class="confirm-card">
                <v-card-title>{{ listRemoval?.kind === "include"
                  ? t("Remove {label} from the include list?", { label: listRemoval?.label ?? "" })
                  : t("Remove {label} from the exclude list?", { label: listRemoval?.label ?? "" }) }}</v-card-title>
                <v-card-text>
                  <p>{{ listRemoval?.kind === "include"
                    ? t("The broadcast is no longer recorded on its own; the next cycle applies it.")
                    : t("The name is recorded by the rules again, as far as they allow it.") }}</p>
                </v-card-text>
                <v-card-actions>
                  <v-btn variant="text" @click="listRemoval = null">{{ t("Cancel") }}</v-btn>
                  <v-spacer />
                  <v-btn color="primary" :loading="removingFromList" @click="removeListEntry">{{ t("Remove") }}</v-btn>
                </v-card-actions>
              </v-card>
            </v-dialog>
        <v-dialog :model-value="timerDescription !== null" max-width="760" @update:model-value="timerDescription = null">
          <v-card v-if="timerDescription">
            <v-card-title class="sidecar-title">
              <span>{{ timerDescription.title }}</span>
              <v-btn icon="mdi-close" variant="text" size="small" @click="timerDescription = null" />
            </v-card-title>
            <v-card-text>
              <p v-if="timerDescription.subtitle" class="muted small-note">{{ timerDescription.subtitle }}</p>
              <pre class="sidecar-text">{{ timerDescription.text }}</pre>
            </v-card-text>
          </v-card>
        </v-dialog>

        <!-- Rating, watch status and note of one recording: the three fields that
             are not the two checkboxes of the list. -->
        <v-dialog v-model="libraryMoveOpen" max-width="620" persistent>
          <v-card>
            <v-card-title>{{ t("Move {name}", { name: libraryMove?.label ?? "" }) }}</v-card-title>
            <v-card-text>
              <p>{{ libraryMove?.series ? t("Move this series directory or its indexed episodes and sidecars; other titles remain in place.") : t("Move only this movie and its sidecar files; other titles remain in place.") }}</p>
              <p v-if="!libraryMove?.series" class="muted small-note">{{ t("Selected recordings: {count}", { count: libraryMove?.sources.length ?? 0 }) }}</p>
              <p v-else class="muted small-note">{{ t("All indexed episodes are included, even when the series exceeds the current page.") }}</p>
              <v-select v-model="libraryMoveTarget" :items="libraryMoveTargets" :label="t('Destination directory')" :loading="libraryMoveLoading" :disabled="libraryMoveLoading || libraryMoveSaving || !libraryMoveTargets.length" density="compact" hide-details="auto" />
              <p v-if="libraryMoveError" class="error">{{ libraryMoveError }}</p>
            </v-card-text>
            <v-card-actions>
              <v-btn variant="text" :disabled="libraryMoveSaving" @click="libraryMoveOpen = false">{{ t("Cancel") }}</v-btn>
              <v-spacer />
              <v-btn color="primary" :loading="libraryMoveSaving" :disabled="libraryMoveLoading || !libraryMoveTarget" @click="applyLibraryMove">{{ t("Move") }}</v-btn>
            </v-card-actions>
          </v-card>
        </v-dialog>

        <v-dialog
          :model-value="markEditor !== null"
          max-width="540"
          @update:model-value="(value) => { if (!value) markEditor = null; }"
        >
          <v-card v-if="markEditor">
            <v-card-title class="sidecar-title">
              <span>{{ t("Rating, status and note") }} · {{ markEditor.name }}</span>
              <v-btn icon="mdi-close" variant="text" size="small" @click="markEditor = null" />
            </v-card-title>
            <v-card-text>
              <div class="mark-editor">
                <div class="mark-row">
                  <span class="mark-label">{{ t("Rating") }}</span>
                  <v-btn
                    v-for="stars in 5"
                    :key="stars"
                    size="small"
                    variant="text"
                    :color="(markEditor.rating ?? 0) >= stars ? 'primary' : undefined"
                    :aria-label="`${stars}`"
                    @click="markEditor.rating = markEditor.rating === stars ? null : stars"
                  >
                    <v-icon :icon="(markEditor.rating ?? 0) >= stars ? 'mdi-star' : 'mdi-star-outline'" />
                  </v-btn>
                </div>
                <div class="mark-row">
                  <span class="mark-label">{{ t("Mark status") }}</span>
                  <v-btn
                    v-for="option in MARK_EDITOR_STATUSES"
                    :key="option.value"
                    size="small"
                    :variant="markEditor.status === option.value ? 'flat' : 'outlined'"
                    :color="markEditor.status === option.value ? 'primary' : undefined"
                    @click="markEditor.status = markEditor.status === option.value ? null : option.value"
                  >
                    {{ t(option.label) }}
                  </v-btn>
                </div>
                <v-textarea
                  v-model="markEditor.note"
                  :label="t('Note')"
                  rows="3"
                  density="compact"
                  hide-details
                />
                <p v-if="markEditor.error" class="error">{{ markEditor.error }}</p>
              </div>
            </v-card-text>
            <v-card-actions>
              <v-spacer />
              <v-btn variant="text" @click="markEditor = null">{{ t("Close") }}</v-btn>
              <v-btn color="primary" :loading="markEditor.busy" @click="saveMarkEditor()">{{ t("Save") }}</v-btn>
            </v-card-actions>
          </v-card>
        </v-dialog>

        <v-dialog v-model="sidecarOpen" max-width="900">
              <v-card>
                <v-card-title class="sidecar-title">
                  <div class="sidecar-head">
                    <div class="sidecar-name">{{ sidecarPath.split(/[\\/]/).pop() }}</div>
                    <!-- The full path decides which copy of a title the operator
                         is looking at; the file name alone does not. -->
                    <div class="sidecar-path">{{ sidecarPath }}</div>
                  </div>
                  <v-btn icon="mdi-close" variant="text" size="small" @click="sidecarOpen = false" />
                </v-card-title>
                <v-card-text>
                  <div v-if="sidecarLibrary" class="sidecar-library">
                    <div class="eyebrow">{{ t("In the library") }}</div>
                    <div class="sidecar-path">{{ sidecarLibrary.path }}</div>
                    <div class="table-subtitle">
                      {{ formatBytes(sidecarLibrary.size ?? 0) }}<template v-if="sidecarLibrary.minutes"> · {{ sidecarLibrary.minutes }} min</template><template v-if="sidecarLibrary.resolution"> · {{ sidecarLibrary.resolution }}</template>
                    </div>
                  </div>
                  <div v-if="sidecarError && !sidecarKinds.length && !sidecarLoading">
                    <v-alert type="error" variant="tonal" density="compact">{{ sidecarError }}</v-alert>
                  </div>
                  <div v-else-if="!sidecarKinds.length && !sidecarLoading" class="empty-state">
                    {{ t("No text file beside this recording.") }}</div>
                  <div
                    v-else-if="sidecarKinds.length && !sidecarKind && !sidecarLoading"
                    class="empty-state"
                  >
                    {{ t("This recording carries no description and no text file.") }}</div>
                  <template v-else>
                    <v-btn-toggle v-model="sidecarKind" mandatory density="compact" class="sidecar-kinds">
                      <v-btn
                        v-for="kind in sidecarKinds"
                        :key="kind"
                        :value="kind"
                        size="small"
                        @click="showSidecar(kind)"
                      >
                        {{ sidecarLabel(kind) }}
                      </v-btn>
                    </v-btn-toggle>
                    <v-alert v-if="sidecarError" type="error" variant="tonal" density="compact">
                      {{ sidecarError }}
                    </v-alert>
                    <pre v-else class="sidecar-text">{{ sidecarText }}</pre>
                  </template>
                </v-card-text>
              </v-card>
            </v-dialog>


        <footer class="page-footer">
          <span>{{ t("Last refresh: {when}", { when: formatDate(lastUpdated.status) }) }}</span>
          <span>{{ t("Automatic timer policy · Europe/Berlin configurable · media mounted read-only") }}</span>
        </footer>
      </div>

      <v-dialog v-model="saveConfirmation" max-width="520">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Apply automatic scheduling configuration?") }}</v-card-title>
          <v-card-text>{{ t("Saving validates and persists this policy. No run starts; the next scheduled cycle applies it. Only timers confirmed as app-managed can be edited or removed.") }}</v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn variant="text" @click="saveConfirmation = false">{{ t("Cancel") }}</v-btn>
            <v-btn color="primary" :loading="saving" @click="applyConfig">{{ t("Save and apply") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="runDialog" max-width="900">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Cycle {id}", { id: runDetail?.run_id.slice(0, 8) ?? "" }) }}</v-card-title>
          <v-card-text>
            <div v-if="runLoading" class="empty-state">{{ t("Loading…") }}</div>
            <div v-else-if="runDetail">
              <p class="muted small-note">
                {{ formatDate(runDetail.started_at) }} · {{ runDetail.trigger }} ·
                <v-chip size="small" :color="actionColor(runDetail.status)" variant="tonal">{{ runDetail.status }}</v-chip>
              </p>
              <table class="data-table">
                <tbody>
                  <tr><th>{{ t("Duration") }}</th><td>{{ runDuration(runDetail) }}</td><th>{{ t("Events") }}</th><td>{{ runDetail.epg_events ?? "—" }}</td></tr>
                  <tr><th>{{ t("Added") }}</th><td>{{ runDetail.added }}</td><th>{{ t("Edited") }}</th><td>{{ runDetail.edited }}</td></tr>
                  <tr><th>{{ t("Deleted") }}</th><td>{{ runDetail.deleted }}</td><th>{{ t("Skipped") }}</th><td>{{ runDetail.skipped }}</td></tr>
                  <tr><th>{{ t("Managed timers") }}</th><td>{{ runDetail.managed_timers ?? "—" }}</td><th>{{ t("Library") }}</th><td>{{ runDetail.library_movies ?? "—" }}</td></tr>
                  <tr><th>{{ t("Conflicts") }}</th><td>{{ runDetail.conflicts.length }}</td><th></th><td></td></tr>
                </tbody>
              </table>

              <p class="eyebrow" style="margin-top: 8px">{{ t("PHASES") }}</p>
              <div class="table-scroll">
                <table class="data-table">
                  <thead><tr><th class="sortable" @click="toggleListSort('phases', 'phase')">{{ t("Phase") }}<v-icon v-if="listSortIcon('phases', 'phase')" :icon="listSortIcon('phases', 'phase') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('phases', 'seconds')">{{ t("Seconds") }}<v-icon v-if="listSortIcon('phases', 'seconds')" :icon="listSortIcon('phases', 'seconds') ?? ''" size="14" /></th></tr></thead>
                  <tbody>
                    <tr v-for="[phase, seconds] in sortedPhases" :key="phase">
                      <td>{{ phase }}</td><td>{{ seconds.toFixed(2) }}</td>
                    </tr>
                    <tr v-if="!Object.keys(runDetail.sections).length"><td colspan="2">{{ t("No timings recorded.") }}</td></tr>
                  </tbody>
                </table>
              </div>

              <div v-if="runDetail.error">
                <p class="eyebrow" style="margin-top: 8px">{{ t("ERROR") }}</p>
                <p class="error-text">{{ runDetail.error }}</p>
                <pre v-if="runDetail.error_detail" class="run-trace">{{ runDetail.error_detail }}</pre>
              </div>

              <div v-if="runDetail.conflicts.length">
                <p class="eyebrow" style="margin-top: 8px">{{ t("CONFLICTS") }}</p>
                <ul class="run-conflicts"><li v-for="conflict in runDetail.conflicts" :key="conflict">{{ conflict }}</li></ul>
              </div>

              <p class="eyebrow" style="margin-top: 8px">{{ t("OPERATIONS ({count})", { count: runDetail.operations.length }) }}</p>
              <div class="table-scroll">
                <table class="data-table">
                  <thead><tr><th class="sortable" @click="toggleListSort('operations', 'action')">{{ t("Action") }}<v-icon v-if="listSortIcon('operations', 'action')" :icon="listSortIcon('operations', 'action') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('operations', 'outcome')">{{ t("Outcome") }}<v-icon v-if="listSortIcon('operations', 'outcome')" :icon="listSortIcon('operations', 'outcome') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('operations', 'movie')">{{ t("Movie") }}<v-icon v-if="listSortIcon('operations', 'movie')" :icon="listSortIcon('operations', 'movie') ?? ''" size="14" /></th><th class="sortable" @click="toggleListSort('operations', 'event')">{{ t("Event") }}<v-icon v-if="listSortIcon('operations', 'event')" :icon="listSortIcon('operations', 'event') ?? ''" size="14" /></th></tr></thead>
                  <tbody>
                    <tr v-for="operation in sortedOperations" :key="operation.operation_id">
                      <td><v-chip size="small" variant="tonal">{{ operation.action }}</v-chip></td>
                      <td><v-chip size="small" :color="actionColor(operation.status)" variant="tonal">{{ operation.status }}</v-chip><span v-if="operation.error" class="table-subtitle error-text">{{ operation.error }}</span></td>
                      <td>{{ operation.movie_key }}</td>
                      <td>{{ operation.event_key }}</td>
                    </tr>
                    <tr v-if="!runDetail.operations.length"><td colspan="4">{{ t("This cycle changed no timer.") }}</td></tr>
                  </tbody>
                </table>
              </div>
            </div>
          </v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn variant="text" @click="runDialog = false">{{ t("Close") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="valueDialog" max-width="720">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Values of “{rule}”", { rule: valueDialogRule?.id ?? "" }) }}</v-card-title>
          <v-card-text>
            <p class="muted small-note">
              {{ t("Each entry is one alternative of the pattern. Existing entries are kept verbatim; a new one is escaped, so a literal never becomes a pattern by accident.") }}</p>
            <div class="value-list">
              <v-chip
                v-for="(alternative, index) in valueDraft"
                :key="`${alternative}-${index}`"
                size="small"
                variant="tonal"
                closable
                @click:close="removeValue(index)"
              >{{ alternative }}</v-chip>
            </div>
            <div class="filter-grid value-add">
              <v-text-field v-model="newValue" :label="t('Add value')" density="compact" hide-details @keyup.enter="addValue" />
              <v-switch v-model="newValueWordStart" :label="t('Word start (\\b)')" density="compact" hide-details inset />
              <v-switch v-model="newValueSuffix" :label="t('Allow suffix (\\w*)')" density="compact" hide-details inset />
              <v-btn variant="tonal" :disabled="!newValue.trim()" @click="addValue">{{ t("Add") }}</v-btn>
            </div>
            <v-divider class="my-4" />
            <p class="eyebrow">{{ t("ASSISTED DRAFT") }}</p>
            <p class="muted small-note">
              {{ t("Describe what the pattern should match and give one or two examples. A local model drafts the pattern; the service compiles it and checks every example before you apply it.") }}</p>
            <v-text-field v-model="assistDescription" :label="t('What should match?')" density="compact" hide-details class="mb-2" />
            <div v-for="(example, index) in assistExamples" :key="index" class="filter-grid mb-2">
              <v-text-field v-model="example.text" :label="t('Example title')" density="compact" hide-details />
              <v-switch v-model="example.match" :label="t('must match')" density="compact" hide-details inset />
            </div>
            <v-btn variant="text" size="small" prepend-icon="mdi-plus" @click="assistExamples.push({ text: '', match: true })">{{ t("Add example") }}</v-btn>
            <v-btn color="primary" variant="tonal" size="small" :loading="assistLoading" :disabled="!assistDescription.trim()" @click="onSuggestRegex">{{ t("Suggest pattern") }}</v-btn>
            <v-alert v-if="assistError" type="error" variant="tonal" density="compact" class="mt-2">{{ assistError }}</v-alert>
            <template v-if="assistResult">
              <v-alert :type="assistResult.valid ? 'success' : 'error'" variant="tonal" density="compact" class="mt-2">
                <code>{{ assistResult.pattern }}</code>
                <div v-if="assistResult.error" class="muted small-note">{{ assistResult.error }}</div>
              </v-alert>
              <div v-for="(check, index) in assistResult.examples" :key="index" class="muted small-note">
                {{ t(check.ok ? "ok" : "fail") }} · {{ check.text }} · {{ t("expected {wanted}, got {actual}", { wanted: t(check.expected ? "match" : "no match"), actual: t(check.actual ? "match" : "no match") }) }}
              </div>
              <v-btn
                class="mt-2"
                size="small"
                color="primary"
                :disabled="!assistResult.valid"
                @click="applySuggestedPattern"
              >
                {{ assistResult.examples.some((check) => !check.ok)
                  ? t("Use these values anyway ({count} example(s) fail)", { count: assistResult.examples.filter((check) => !check.ok).length })
                  : t("Use these values") }}
              </v-btn>
            </template>
          </v-card-text>
          <v-card-actions>
            <v-btn variant="text" @click="valueDialog = false">{{ t("Cancel") }}</v-btn>
            <v-spacer />
            <v-btn color="primary" @click="applyValues">{{ t("Apply values") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="deleteExternalDialog" max-width="540">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Delete all {count} external timers?", { count: openExternalAll.length }) }}</v-card-title>
          <v-card-text>
            {{ t("These timers were not created by this service. They come from saved searches or from another client, and DVBMS cannot recreate them. The next reconciliation schedules the airings your rules want as managed timers again.") }}</v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn variant="text" @click="deleteExternalDialog = false">{{ t("Cancel") }}</v-btn>
            <v-btn color="error" :loading="deletingExternal" @click="onDeleteAllExternal">{{ t("Delete timers") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="deleteRedundantDialog" max-width="520">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Delete {count} external timer(s)?", { count: redundantExternal?.count ?? "" }) }}</v-card-title>
          <v-card-text>
            {{ t("These timers were not created by this service — they come from saved searches in DVBMS. They are listed because a managed timer already records the same broadcast, or because the library holds that recording in a quality that passes the policy. Deleting them is not reversible here; DVBMS cannot recreate them.") }}</v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn variant="text" @click="deleteRedundantDialog = false">{{ t("Cancel") }}</v-btn>
            <v-btn color="error" :loading="deletingRedundant" @click="onDeleteRedundant">{{ t("Delete timers") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="deleteRuleDialog" max-width="460">
        <v-card class="confirm-card">
          <v-card-title>{{ t("Delete rule “{rule}”?", { rule: pendingRuleDelete?.id ?? "" }) }}</v-card-title>
          <v-card-text>
            {{ t("The rule is removed from the editor only. The configuration keeps it until you press “Save and apply”, so cancel is enough to keep it.") }}</v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn variant="text" @click="deleteRuleDialog = false; pendingRuleDelete = null">{{ t("Cancel") }}</v-btn>
            <v-btn color="error" @click="confirmRemoveRule">{{ t("Delete rule") }}</v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>

      <v-dialog v-model="leaveDialog" max-width="520" persistent>
        <v-card class="confirm-card">
          <v-card-title>
            {{ t(leaveTarget === "edit" ? "Stop editing and discard your changes?" : "Save your changes before leaving?") }}
          </v-card-title>
          <v-card-text>
            {{
              t(
                leaveTarget === "edit"
                  ? "Turning the editor off reloads the file from disk and drops what you typed."
                  : "The configuration has unsaved changes. Saving applies them to the file and keeps them; discarding reloads the file and drops what you typed.",
              )
            }}
          </v-card-text>
          <v-card-actions>
            <v-btn variant="text" @click="leaveDialog = false; pendingTab = null">{{ t("Stay here") }}</v-btn>
            <v-spacer />
            <v-btn variant="text" color="error" @click="onLeaveDiscarding">
              {{ t(leaveTarget === "edit" ? "Discard and stop editing" : "Discard and leave") }}
            </v-btn>
            <v-btn color="primary" :loading="saving" @click="onLeaveSaving">
              {{ t(leaveTarget === "edit" ? "Save and stop editing" : "Save and leave") }}
            </v-btn>
          </v-card-actions>
        </v-card>
      </v-dialog>
    </v-main>
  </v-app>
</template>


<style>
.chat-card { padding: 16px; display: grid; gap: 12px; }
.chat-log { display: grid; gap: 10px; max-height: 52vh; overflow: auto; padding-right: 4px; }
.chat-bubble { padding: 10px 14px; border-radius: 12px; white-space: pre-wrap; line-height: 1.5; max-width: 78%; }
.chat-user { justify-self: end; background: rgba(0, 0, 0, 0.06); }
.chat-assistant { justify-self: start; background: rgba(46, 125, 90, 0.10); }
.chat-tool-details { margin-top: 8px; }
.chat-tools { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.chat-offer { border: 1px solid var(--border, rgba(0,0,0,.12)); }
.chat-input { display: flex; gap: 12px; align-items: flex-end; }
.chat-help h4 { margin: 14px 0 4px; font-size: 13px; text-transform: uppercase; letter-spacing: .04em; }
.chat-help ul { margin: 0 0 6px 18px; padding: 0; }
.chat-help li { margin: 3px 0; }
.chat-help-examples { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 10px; }
.chat-example { text-transform: none; justify-content: flex-start; }
.path-cell { max-width: 420px; white-space: normal; overflow-wrap: anywhere; font-size: 12px; color: #5b6b66; }
.clickable-row { cursor: pointer; }
.clickable-row:hover { background: rgba(0, 0, 0, 0.035); }
.run-trace { max-height: 220px; overflow: auto; padding: 10px 12px; border-radius: 8px; background: rgba(0, 0, 0, 0.05); font-size: 12px; line-height: 1.45; white-space: pre-wrap; }
.run-conflicts { margin: 0; padding-left: 18px; font-size: 13px; }
:root {
  --bg: #f3f6f3;
  --surface: #ffffff;
  --ink: #1e2d28;
  /* Muted carries every secondary line. 4.8:1 on the shell, so a page-level note
     stays readable where a card's white background is not behind it. */
  --muted: #5f7168;
  --path: #5d6b62;
  --rule: #3d4a43;
  --brand: #176b58;
  --accent: #1f4d3a;
  --border: #e3e9e4;
  --divider: #dfe7e1;
  --focus: #176b58;
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  color: var(--ink);
  background: var(--bg);
  font-synthesis: none;
}
* { box-sizing: border-box; }
body { margin: 0; min-width: 320px; background: var(--bg); caret-color: var(--focus); }
/* The parts nobody draws still belong to the palette: selection, scrollbars and
   the keyboard ring are what a page is assembled from or built with. */
::selection { background: var(--focus); color: #fff; }
.table-scroll { scrollbar-width: thin; scrollbar-color: #c6d4cc transparent; }
.table-scroll::-webkit-scrollbar { height: 10px; width: 10px; }
.table-scroll::-webkit-scrollbar-track { background: transparent; }
.table-scroll::-webkit-scrollbar-thumb {
  background: #c6d4cc; border-radius: 99px; border: 2px solid transparent; background-clip: content-box;
}
.table-scroll::-webkit-scrollbar-thumb:hover { background: #adc0b5; background-clip: content-box; }
a:focus-visible, .v-btn:focus-visible, .clickable-row:focus-visible, .data-table th.sortable:focus-visible {
  outline: 2px solid var(--focus); outline-offset: 2px;
}
.app-shell { max-width: 1500px; margin: 0 auto; padding: 8px clamp(14px, 2.4vw, 30px) 14px; }
.topbar { min-height: 0; display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 8px; }
.brand-lockup, .topbar-actions, .metric-top, .card-heading, .section-heading, .root-row, .path-row, .path-add, .rule-heading, .condition-row, .credential-note { display: flex; align-items: center; }
.brand-lockup { gap: 10px; }
.brand-mark { width: 34px; height: 34px; border-radius: 11px; display: grid; place-items: center; color: white; background: #176b58; box-shadow: 0 6px 16px #176b5825; }
.eyebrow { margin: 0; font-size: 10px; line-height: 1.2; letter-spacing: .13em; font-weight: 800; color: var(--muted); }
h1, h2, h3, p { margin-top: 0; }
h1 { font-size: 20px; line-height: 1.15; margin: 0; font-weight: 760; letter-spacing: -.025em; white-space: nowrap; }
h1 .eyebrow { font-size: 9.5px; letter-spacing: .1em; }
h2 { margin: 0 0 3px; font-size: clamp(19px, 2vw, 24px); font-weight: 740; letter-spacing: -.02em; }
h3 { margin: 0; font-size: 17px; font-weight: 700; letter-spacing: -.015em; }
.topbar-actions { gap: 10px; }
.build-chip { font-size: 11px; color: #8a9a94; font-variant-numeric: tabular-nums; }
/* The editor for rating, status and note: one row per field. */
.mark-editor { display: grid; gap: 14px; }
.mark-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mark-label { min-width: 92px; color: #5b6b65; font-size: 13px; }
/* The module's sentence is long: one line, the rest in the tooltip. */
/* The pool file name: long, but the only unique part of a row. */
.pool-file { display: block; max-width: 46ch; overflow-wrap: anywhere; }
.section-tabs { border-bottom: 1px solid #dfe7e1; margin-bottom: 6px; }
.section-tabs .v-tab.v-btn { height: 44px; min-height: 44px; padding-inline: 10px; font-size: clamp(15px, 1.25vw, 19px); text-transform: none; letter-spacing: 0; }
.section-tabs .v-tab .v-icon { font-size: 20px; }
.section-tabs .v-tab .v-btn__content { text-transform: none; }
.content-window { overflow: visible; }
/* The film database is its own page: the frame fills the area under the tabs. */
.movie-db-frame { width: 100%; height: calc(100vh - 150px); border: 0; display: block; }
.section-heading { justify-content: space-between; gap: 12px; margin: 4px 0 10px; }
/* The label sits on the title line, so a section costs one line instead of two. */
.section-heading h2 { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 9px; }
.heading-line { display: flex; align-items: center; gap: 4px; min-width: 0; }
.heading-line h2 { min-width: 0; }
.info-button { opacity: .55; }
.info-button:hover { opacity: 1; }
.info-card { max-width: 460px; padding: 10px 13px; }
.info-text { font-size: 12.5px; line-height: 1.45; color: var(--rule); }
.section-heading h2 .eyebrow::before { content: "- "; }
/* The label describes the title, so it keeps the title's size and gives up
   only the weight: no capitals, no letter spacing, regular weight. */
.section-heading h2 .eyebrow, .card-heading h3 .eyebrow {
  font-size: inherit; font-weight: 400; letter-spacing: 0; text-transform: none;
}
.card-heading h3 { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; }
.card-heading h3 .eyebrow::before { content: "- "; }
.panel-meta { margin-left: auto; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
/* The text takes the remaining width; the controls stay in one row. */
.section-heading > div:first-child { flex: 1 1 auto; min-width: 0; }
.section-heading > .heading-actions, .section-heading > .library-head-actions { flex: 0 0 auto; flex-wrap: wrap; }
.heading-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; justify-content: flex-end; }
.muted { color: var(--muted); margin-bottom: 0; font-size: 12.5px; line-height: 1.42; }
.metric-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.metric-card, .content-card, .yaml-card { border: 1px solid #e3eae5; background: #fff; }
.metric-card { padding: 11px 13px; min-height: 0; }
.metric-top { justify-content: space-between; color: #60746a; font-size: 12px; font-weight: 650; }
.metric-value { font-size: 21px; font-weight: 750; margin: 6px 0 2px; letter-spacing: -.03em; }
.metric-date { font-size: 14px; letter-spacing: 0; }
.metric-foot { font-size: 11px; color: #7a8981; overflow-wrap: anywhere; }
.overview-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px; }
.content-card { padding: 12px 14px; }
.card-heading { justify-content: space-between; gap: 10px; margin-bottom: 8px; }
.root-list { display: grid; gap: 12px; }
.root-row { gap: 10px; min-width: 0; }
.root-indicator { width: 9px; height: 9px; border-radius: 99px; flex: none; }
.root-ok { background: #218253; box-shadow: 0 0 0 4px #2182531b; }
.root-pending { background: #a9b8b0; }
.root-path { flex: 1; font-size: 13px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; overflow-wrap: anywhere; }
.root-state { font-size: 11px; color: #6b7d73; white-space: nowrap; }
.run-error { margin-bottom: 18px; }
.run-error-title { font-weight: 600; overflow-wrap: anywhere; }
.channel-list { margin: 6px 0 0; padding-left: 20px; font-size: 13px; }
.error-detail { margin-top: 6px; background: transparent; }
.error-trace { margin: 0; font-size: 12px; line-height: 1.45; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--muted, #5b6b60); }
.decision-filters { margin-bottom: 9px; }
/* One row for a whole filter bar: the fields take the width their content
   needs instead of splitting the row into equal columns. */
.filter-grid { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.filter-grid > * { flex: 1 1 126px; min-width: 0; }
/* Four digits need less room than a date, a title or a reason. */
.filter-grid .filter-narrow { flex: 1 1 88px; max-width: 132px; }
/* A year carries four digits and a short label. It must not grow: as a flexible
   column it took a third of the bar for four characters. */
.filter-grid .filter-year { flex: 0 0 96px; max-width: 96px; }
/* A select whose label is a sentence ("Added", "Sort by") needs the room
   its text asks for. */
.filter-grid .filter-select { flex: 1 1 148px; }
/* The mark status names five states; "Mark sta…" was not a label. */
.filter-grid .filter-status { flex: 1 1 150px; max-width: 180px; }
/* A genre name is a word, not an abbreviation: "spielfilm" has to fit beside
   the clear and dropdown icons, so the field gets more room than a number. */
.filter-grid .filter-genre { flex: 1 1 190px; min-width: 190px; max-width: 240px; }
/* A date plus its calendar button: 140px cut "10.11.2026" at the last digit.
   The width is fixed so the value is always readable, never shrunk. */
.filter-grid .filter-date { flex: 0 0 168px; min-width: 168px; max-width: 168px; }
.filter-grid > .v-btn, .filter-grid > .v-btn-toggle, .filter-grid .filter-action { flex: 0 0 auto; }
/* A search field has to show what was typed: twenty characters plus the clear
   button. One column of the grid is too narrow for that, so it takes two. */
.filter-grid .filter-wide { flex: 2 1 250px; min-width: 0; }
/* A button in the grid keeps its label readable: it may wrap and shrink instead
   of being cut off by the column width. */
.filter-grid .v-field-label { font-size: 12px; }
.filter-grid .v-field__append-inner { padding-inline-start: 2px; }
.filter-grid .filter-action { white-space: normal; height: auto; min-height: 40px; min-width: 0; padding: 6px 12px; line-height: 1.2; }
/* The stepper arrows of a number field and the clear button would share the
   same corner; typing is the faster way into a filter anyway. */
.filter-grid input[type="number"]::-webkit-outer-spin-button,
.filter-grid input[type="number"]::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
.filter-grid input[type="number"] { appearance: textfield; -moz-appearance: textfield; }
@media (max-width: 720px) { .filter-grid .filter-wide { flex: 1 1 100%; } }
.include-list { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 8px; }
.heading-include { margin: 0; }
.heading-include .small-note { margin-top: 0; }
.type-filter { max-width: 170px; }
.edit-toggle { margin: 8px 0 4px; }
.config-readonly { pointer-events: none; opacity: 0.7; }
.value-list { display: flex; flex-wrap: wrap; gap: 6px; max-height: 180px; overflow-y: auto; margin-bottom: 12px; }
.value-add { align-items: center; }
.rule-actions { display: flex; gap: 8px; align-items: center; }
.rule-search { margin: 8px 0 12px; max-width: 420px; }
.exclusion-add { margin: 10px 0; max-width: 560px; }
.runtime-cell { white-space: nowrap; font-variant-numeric: tabular-nums; }

.purge-button { margin-top: 4px; }
.timer-list-heading { align-items: center; gap: 8px; flex-wrap: wrap; }
.table-pager { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 6px 0; border-top: 1px solid var(--border, #e3e9e4); margin-top: 4px; }
.pager-buttons { display: flex; gap: 4px; }
.phase-timings { display: flex; flex-wrap: wrap; gap: 6px 14px; margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border, #e3e9e4); }
.phase-item { font-size: 11px; color: #6b7d73; font-variant-numeric: tabular-nums; }
.run-band { margin: 0 0 9px; border-radius: 9px; overflow: hidden; background: #eef6f1; border: 1px solid #cfe3d8; }
.run-band-body { display: flex; align-items: baseline; gap: 10px; padding: 5px 11px; flex-wrap: wrap; }
.run-band-stage { font-size: 12px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase; color: #2f7d57; }
.run-band-detail { font-size: 13px; color: #44614f; }
.run-band-since { margin-left: auto; font-size: 12px; color: #6b7d73; font-variant-numeric: tabular-nums; }
.phase-live { margin: 8px 0 4px; font-size: 13px; color: #2f7d57; }
.phase-live strong { font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; font-size: 11px; }
.root-error { margin-top: 10px; }
.run-counts { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; margin: 4px 0 9px; }
.run-counts div { display: grid; gap: 2px; padding: 7px 8px; border-radius: 9px; background: #f4f7f4; }
.run-counts strong { font-size: 19px; }
.run-counts span { font-size: 11px; color: #718078; }
.small-note { font-size: 12px; margin-top: 4px; }
.message-alert, .config-alert { margin: 0 0 9px; }
.alert-title { font-weight: 750; margin-bottom: 4px; }
.global-search { margin-top: 9px; }
.search-status { display: flex; align-items: center; gap: 7px; font-size: 12px; color: var(--muted); }
/* Boot: nothing is clickable until the state is there. */
.boot-overlay .v-overlay__scrim { background: #f3f6f3; opacity: .78; }
.boot-overlay .v-overlay__content {
  display: flex; align-items: center; justify-content: center; width: 100%; height: 100%;
}
.boot-card { display: grid; gap: 10px; padding: 18px 22px; border-radius: 14px; min-width: 360px;
  background: var(--surface); box-shadow: 0 12px 40px #1e2d2822; border: 1px solid var(--border); }
.boot-head { display: flex; align-items: center; gap: 14px; }
.boot-text { display: grid; gap: 3px; }
.boot-text strong { font-size: 15px; }
.boot-list { list-style: none; margin: 6px 0 0; padding: 0; display: grid; gap: 2px; font-size: 12px; }
.boot-list li { display: flex; align-items: center; gap: 6px; color: var(--muted); }
.boot-list .boot-area { min-width: 110px; color: var(--ink); }
.boot-meta { font-variant-numeric: tabular-nums; }
.boot-error { color: #b3261e; }
.boot-line-done .v-icon { color: #218253; }
.boot-line-error .v-icon { color: #b3261e; }
.global-filters { margin-top: 2px; }
.data-table th.sortable { cursor: pointer; user-select: none; white-space: nowrap; }
.data-table th.sortable:hover { color: var(--accent); }
.global-group { margin-top: 9px; }
.global-pager { margin-top: 4px; padding: 2px 0; }
/* Three filters do not fill a row: the class field stops at a readable
   width instead of growing across the card. */
.log-filters .v-select { max-width: 220px; }
.global-group .eyebrow { margin-bottom: 3px; font-size: 14px; letter-spacing: .04em; }
.global-group .eyebrow .small-note { font-size: 13px; letter-spacing: 0; }
.library-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.rescan-note { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pool-hits { padding: 4px 0 12px; }
.pool-paths { display: flex; flex-wrap: wrap; gap: 6px; margin-left: auto; justify-content: flex-end; }
/* A long folder name may push the chips onto their own line instead of
   overflowing the card. */
.card-heading { flex-wrap: wrap; row-gap: 4px; }
.pool-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px; }
.pool-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 12px; }
.unique-block { margin-top: 10px; }
.unique-block .eyebrow { margin-bottom: 3px; }
.pool-heading { font-size: 15px; font-weight: 700; margin: 22px 0 8px; }
.alert-line { font-size: 12px; margin-top: 3px; overflow-wrap: anywhere; }
.config-layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(350px, .8fr); align-items: start; gap: 10px; }
.config-sections { display: grid; gap: 9px; }
.yaml-card { padding: 13px; position: sticky; top: 10px; }
.yaml-editor textarea { font-family: ui-monospace, SFMono-Regular, Consolas, monospace !important; font-size: 12px !important; line-height: 1.55 !important; }
.credential-note { gap: 9px; color: #597166; font-size: 12px; margin: 2px 0 0; }
.channel-grid { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 3px 12px; }
.orphan-channels { padding: 10px 12px; background: #fff7e8; border-radius: 10px; font-size: 12px; color: #79551d; margin-top: 12px; }
.path-row { gap: 8px; margin-bottom: 5px; }
.path-row .v-input, .condition-row .v-input, .rule-heading .v-input { min-width: 0; }
.path-add { gap: 9px; margin-top: 8px; }
.rule-card { padding: 11px; margin-top: 8px; border-color: #e1e9e3 !important; }
.content-code-help .data-table td { padding: 5px 8px; min-width: 0; }
.content-code-help .data-table th { padding: 6px 8px; }
.content-code-current td { background: #e4f1e7; font-weight: 600; }
.revealed { animation: reveal-entry 1.8s ease-out; }
@keyframes reveal-entry {
  from { background-color: #dcefe0; }
  to { background-color: transparent; }
}
.rule-heading { gap: 9px; align-items: center; }
.rule-heading .v-switch { min-width: 98px; }
.condition-row { gap: 8px; margin: 7px 0 2px; }
.field-grid { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 2px 12px; }
.empty-state { padding: 14px 12px; color: var(--muted); font-size: 12.5px; text-align: center; }
/* An empty result list says so in one line; it must not hold the height of
   a table it replaces. */
.empty-state.compact { padding: 3px 2px 1px; text-align: left; font-size: 12px; }
.table-card { padding: 0; overflow: hidden; }
.table-card > .card-heading { padding: 9px 13px 0; }
/* The label above a result table is read at the size of the column
   headers it introduces, not two points below them. */
.table-card > .card-heading > .eyebrow { font-size: 12px; letter-spacing: .07em; }
.table-scroll { width: 100%; overflow: auto; }
.series-path { font-size: 13px; color: var(--path); word-break: break-all; max-width: 560px; }
.timer-path { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; color: var(--path); }
.series-number { font-variant-numeric: tabular-nums; color: #3d4a43; }
.play-chip { margin: 2px 4px 2px 0; }
.chat-entry { display: flex; flex-direction: column; }
.chat-served-by { font-size: 11px; color: #75837b; margin: -2px 0 8px 4px; }
.suggestion-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.library-pager { display: flex; justify-content: flex-end; gap: 8px; padding: 4px 12px 8px; }
.row-actions { white-space: nowrap; }
 .library-row-action-buttons { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
 .library-row-action-buttons .v-btn { margin: 0; }
.select-cell { white-space: nowrap; }
.select-row { display: flex; align-items: center; gap: 2px; }
/* The state reads as a state, but it is the control that takes the entry off
   the list again. */
.list-state { color: var(--muted) !important; text-transform: none; }
.list-state:hover { color: var(--brand) !important; }
.error-count { color: #b3261e; font-weight: 600; }
.row-actions .v-btn { margin-left: 2px; }
.sidecar-library {
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px solid rgba(0, 0, 0, 0.08);
}
.sidecar-title { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.sidecar-head { min-width: 0; }
.sidecar-name { font-size: 17px; font-weight: 700; letter-spacing: -.01em; }
.sidecar-path { margin-top: 2px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 11.5px; color: var(--path); word-break: break-all; user-select: text; }
.sidecar-kinds { margin-bottom: 10px; flex-wrap: wrap; }
.sidecar-text {
  max-height: 60vh;
  overflow: auto;
  margin: 0;
  padding: 12px;
  background: #f4f7f5;
  border: 1px solid #dfe7e1;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
}
.data-table th.sortable { cursor: pointer; user-select: none; white-space: nowrap; }
.data-table th.sortable:hover { color: #1f4d3a; }
.play-target { max-width: 170px; }
.chat-target { display: flex; justify-content: flex-end; margin-bottom: 8px; }
.chat-recordings { margin: 4px 0 10px 4px; }
.chat-recording { display: flex; align-items: center; gap: 10px; padding: 2px 0; }
.chat-recording-title { font-size: 13px; color: #33413a; }
.chat-recording-number {
  display: inline-block;
  min-width: 40px;
  font-variant-numeric: tabular-nums;
  color: #75837b;
}
.data-table { width: 100%; border-collapse: collapse; font-size: 14px; text-align: left; }
.data-table th { padding: 6px 9px; color: #61746b; background: #f7f9f7; font-size: 12px; letter-spacing: .05em; text-transform: uppercase; white-space: nowrap; }
.data-table td { padding: 5px 9px; border-top: 1px solid #edf1ed; vertical-align: top; min-width: 84px; }
.data-table td:first-child { min-width: 170px; }
/* A date with its time is one string: wrapping it splits day and clock. */
.data-table td.date-cell { white-space: nowrap; }
/* Tick and row actions share the first column: they sit on one line and the
   rule cell keeps only its verdict. */
.select-cell .row-actions { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
.rule-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
/* The timer plan holds a chip plus one canonical name; anything wider was
   pulled in by a long file name and only made the table unreadable. */
.data-table th.timer-plan-cell,
.data-table td.timer-plan-cell { width: 190px; max-width: 190px; }
.data-table td.timer-plan-cell .table-subtitle { overflow-wrap: anywhere; }
.data-table tbody tr:hover { background: #fafcf9; }
.table-subtitle { display: block; color: var(--muted); font-size: 12.5px; line-height: 1.28; margin-top: 1px; overflow-wrap: anywhere; }
.timer-columns { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; align-items: start; }
.cap-summary-card { margin-bottom: 14px; }
.error-text { color: #b42318; }
.page-footer { display: flex; justify-content: space-between; gap: 12px; padding: 8px 4px 0; color: #77847d; font-size: 11px; }
.confirm-card { padding: 9px; }
/* A title names the entry and the list; truncating it hides both. */
.confirm-card .v-card-title { white-space: normal; line-height: 1.3; }
@media (max-width: 1000px) {
  .metric-grid { grid-template-columns: repeat(2, minmax(0,1fr)); }
  .config-layout { grid-template-columns: 1fr; }
  .yaml-card { position: static; }
}
/* Below ~900 px the heading and the top bar run out of room before the phone
   breakpoint: the actions then sit on the title instead of beside it. */
@media (max-width: 900px) {
  .topbar { flex-wrap: wrap; }
  .topbar-actions { flex-wrap: wrap; justify-content: flex-end; }
  .section-heading { align-items: flex-start; flex-direction: column; }
  .heading-actions, .library-head-actions { justify-content: flex-start; }
}

@media (max-width: 720px) {
  .app-shell { padding-top: 8px; }
  /* On a phone the brand keeps its name: the label would force a third line. */
  h1 .eyebrow { display: none; }
  .topbar { align-items: flex-start; }
  .topbar-actions { gap: 3px; flex-wrap: wrap; justify-content: flex-end; }
  .topbar-actions .v-chip { font-size: 10px; }
  .overview-grid, .timer-columns { grid-template-columns: 1fr; }
  .channel-grid, .field-grid { grid-template-columns: 1fr; }
  .rule-heading { display: grid; grid-template-columns: 1fr 1fr; }
  .condition-row { display: grid; grid-template-columns: 1fr 1fr; }
  .path-add { align-items: stretch; flex-direction: column; }
  .page-footer { flex-direction: column; }
}
</style>
