import { computed, ref, shallowRef, watch, type Ref, type ShallowRef } from "vue";
import {
  createLibraryStreamToken,
  getChannels,
  getExclusions,
  getHistory,
  getIncludes,
  getLibraryMetadataProgress,
  getRuns,
  getStatus,
  getTimers,
  loadConfig,
  reconcileNow,
  recordClientLog,
  replan,
} from "../api";
import { type Role, type SessionUser } from "../auth";
import type { MediathekPreset } from "../queryJump";
import { loadBootCache, saveBootCache } from "../bootCache";
import { sanitizePublicConfig, type AppConfig } from "../config";
import { t } from "../i18n";
import type {
  ChannelAvailability,
  ExcludedSeries,
  HistoryEntry,
  IncludeRow,
  RunSummary,
  StatusResponse,
  TimerResponse,
  MetadataIndexProgress,
} from "../types";
import {
  detectedTarget,
  errorMessage,
  formatDate as formatDateWithTz,
  libraryPlayUrlForTarget,
  playUrlForTarget,
} from "./formatters";
import { withinPlayWindow } from "../playWindow";
import { streamPlaybackTarget } from "../streamPlayback";
import {
  formatCalendarDate,
  formatServiceDateOnly,
  formatServiceTimeOnly,
} from "../time";
import type { AppNotifications } from "./useAppNotifications";
import { useAuth } from "./useAuth";
import type { MarksState } from "./useMarks";

export const TAB_ROLES: Record<string, Role[]> = {
  overview: ["admin", "user_ti", "user_ro"],
  chat: ["admin", "user_ti", "user_ro"],
  decisions: ["admin", "user_ti"],
  mediathek: ["admin", "user_ti", "user_ro"],
  timers: ["admin", "user_ti"],
  configuration: ["admin"],
  library: ["admin"],
  "movie-db": ["admin", "user_ti"],
  maintenance: ["admin"],
  history: ["admin"],
  log: ["admin"],
  users: ["admin"],
};

export interface NavTab {
  value: string;
  title: string;
  icon: string;
}

export interface NavGroup {
  value: string;
  /** Empty for a page that stands on its own. */
  title: string;
  tabs: NavTab[];
}

const NAV_GROUPS: readonly { value: string; title: string; tabs: readonly string[] }[] = [
  { value: "overview", title: "", tabs: ["overview"] },
  { value: "media", title: "Media", tabs: ["library", "mediathek", "movie-db"] },
  { value: "recordings", title: "Recordings", tabs: ["decisions", "timers", "history"] },
  { value: "system", title: "System", tabs: ["maintenance", "configuration", "log", "users"] },
  { value: "chat", title: "", tabs: ["chat"] },
];

/** The sidebar groups with the given tabs; a group without any is left out. */
export function navGroupsFor(tabs: readonly NavTab[]): NavGroup[] {
  return NAV_GROUPS.map((group) => ({
    value: group.value,
    title: group.title,
    tabs: group.tabs.flatMap((value) => tabs.filter((tab) => tab.value === value)),
  })).filter((group) => group.tabs.length > 0);
}

export const NAV_TABS: readonly NavTab[] = [
  { value: "overview", title: "Overview", icon: "mdi-view-dashboard-outline" },
  { value: "configuration", title: "Configuration", icon: "mdi-tune-variant" },
  { value: "library", title: "Media Library", icon: "mdi-filmstrip-box-multiple" },
  { value: "movie-db", title: "Film database", icon: "mdi-movie-open-star-outline" },
  { value: "mediathek", title: "Mediathek", icon: "mdi-television" },
  { value: "decisions", title: "Timer planning", icon: "mdi-format-list-checks" },
  { value: "maintenance", title: "Maintenance", icon: "mdi-wrench-outline" },
  { value: "timers", title: "Timers", icon: "mdi-timer-outline" },
  { value: "history", title: "History", icon: "mdi-history" },
  { value: "log", title: "Log", icon: "mdi-alert-decagram-outline" },
  { value: "users", title: "Accounts", icon: "mdi-account-multiple-outline" },
  { value: "chat", title: "Chat", icon: "mdi-chat-question-outline" },
];

export interface ResourceState {
  state: "loading" | "done" | "error";
  ms?: number;
  error?: string;
}

export interface MovieDbSearchRequest {
  query?: string;
  filters?: Record<string, string>;
  nonce: number;
}

export interface MediathekSearchRequest {
  preset: MediathekPreset;
  nonce: number;
}

/** The film database iframe target; the nonce forces a reload on repeat clicks. */
export function movieDbIframeSrc(search: MovieDbSearchRequest | null): string {
  if (search === null) return "/movie-db/";
  const params = new URLSearchParams(search.filters ?? {});
  if (search.query) params.set("q", search.query);
  params.set("_", String(search.nonce));
  return `/movie-db/?${params.toString()}`;
}

export const AREA_LABELS: Record<string, string> = {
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

export interface UseCoreDataDeps {
  notifications: AppNotifications;
  marks?: MarksState;
  config: Ref<AppConfig | null>;
  configEditing: Ref<boolean>;
  configRevision: Ref<string>;
  configError: Ref<string>;
  timers: ShallowRef<TimerResponse>;
  hydrateLibraryFromCache: () => Promise<void>;
  /** Runs once the cached state is in place, before the first refresh. */
  onHydrated?: () => void;
  onConfigHydrated?: (cfg: AppConfig) => void;
  onSignedIn?: (user: SessionUser) => void;
}

/**
 * Core application state, session/auth lifecycle, boot-cache hydration,
 * quiet status polling, and global reconciliation actions.
 *
 * Key performance invariants:
 * - All large server payloads use shallowRef().
 * - refreshAll() NEVER fetches /api/decisions unconditionally (loaded lazily on
 *   the Planning tab).
 * - The 3s status poll diffs incoming JSON before mutating status.value so idle
 *   polls trigger zero Vue re-renders.
 * - Boot cache hydration runs loadBootCache() and loadLibraryCache() in parallel,
 *   and boot cache saves omit decisions.
 * - All intervals (refresh, status, 1s phase-elapsed clock) are tracked and
 *   cleared by stopPolling().
 */
export function useCoreData(deps: UseCoreDataDeps) {
  const { notifications, config, configEditing, configRevision, configError, timers } = deps;

  // --- Navigation & auth ---
  const activeTab = ref("overview");
  const movieDbSearch = ref<MovieDbSearchRequest | null>(null);
  const mediathekSearch = ref<MediathekSearchRequest | null>(null);

  function openFilmInMovieDb(query: string): void {
    movieDbSearch.value = { query, nonce: Date.now() };
    activeTab.value = "movie-db";
  }

  function openMovieDbWithFilters(filters: Record<string, string>): void {
    movieDbSearch.value = { filters, nonce: Date.now() };
    activeTab.value = "movie-db";
  }

  function openMediathekWithPreset(preset: MediathekPreset): void {
    mediathekSearch.value = { preset, nonce: Date.now() };
    activeTab.value = "mediathek";
  }

  const auth = useAuth();
  const { session, authReady } = auth;

  const deployHash = computed(() => session.value?.deploy ?? "");
  const deployFullHash = computed(() => session.value?.deploy_full ?? session.value?.deploy ?? "");
  const deploySource = computed(() => session.value?.deploy_source ?? "");
  const libraryVersion = computed(() => session.value?.library ?? "");

  const visibleTabs = computed(() =>
    NAV_TABS.filter((tab) =>
      (TAB_ROLES[tab.value] ?? ["admin"]).includes(session.value?.role ?? "user_ro"),
    ),
  );

  // --- Core server payloads (all shallowRef) ---
  const status = shallowRef<StatusResponse | null>(null);
  let lastStatusJson = "";

  const channels = shallowRef<ChannelAvailability[]>([]);
  const includes = shallowRef<IncludeRow[]>([]);
  const exclusions = shallowRef<ExcludedSeries[]>([]);
  const runs = shallowRef<RunSummary[]>([]);
  const history = shallowRef<HistoryEntry[]>([]);

  const lastUpdated = ref<Record<string, string>>({});
  const pendingAreas = ref<string[]>([]);
  const resourceState = ref<Record<string, ResourceState>>({});
  const initialLoading = ref(true);
  const refreshing = ref(false);
  const reconciling = ref(false);
  const channelApiAvailable = ref(false);

  const rulePlan = shallowRef<{ mode: "preview" | "apply"; result: StatusResponse } | null>(null);
  const rulePlanMode = ref<"preview" | "apply" | null>(null);

  // --- Playback target ---
  const playTargetNames = computed(() =>
    (config.value?.playback?.targets ?? []).map((target) => target.name),
  );
  const playbackTarget = ref("");

  watch(
    playTargetNames,
    (names) => {
      if (!names.length) return;
      if (playbackTarget.value && names.includes(playbackTarget.value)) return;
      playbackTarget.value = detectedTarget(names);
    },
    { immediate: true },
  );

  function playUrl(row: { play?: { name: string; url: string }[] }): string | null {
    return playUrlForTarget(row, playbackTarget.value);
  }

  function libraryPlayUrl(row: { library_play?: { name: string; url: string }[] }): string | null {
    return libraryPlayUrlForTarget(row, playbackTarget.value);
  }

  function play(row: { play?: { name: string; url: string }[] }): void {
    const url = playUrl(row);
    if (url && typeof window !== "undefined") window.location.href = url;
  }

  type Recording = { path?: string; play?: { name: string; url: string }[] };
  type Existing = { library_path?: string; library_play?: Recording["play"] };
  const httpPlayMode = computed(() => session.value?.play_mode === "http");

  function canPlayLibrary(row: Recording): boolean {
    return httpPlayMode.value ? Boolean(row.path) : Boolean(playUrl(row));
  }

  function canPlayExisting(row: Existing): boolean {
    return Boolean(row.library_path && (httpPlayMode.value || libraryPlayUrl(row)));
  }

  function insideWindow(): boolean {
    const user = session.value;
    return withinPlayWindow(new Date(), user?.play_window_start, user?.play_window_end, user?.play_timezone);
  }

  async function playLibraryGuarded(row: Recording): Promise<void> {
    // The server checks HTTP starts against the live account and its own clock.
    if (!httpPlayMode.value && !insideWindow()) {
      try {
        await auth.initSession();
      } catch {
        // Keep the cached window if refreshing it fails.
      }
    }
    if (httpPlayMode.value) {
      if (!row.path) return;
      try {
        const { url } = await createLibraryStreamToken(row.path);
        window.location.href = streamPlaybackTarget(url, window.location.origin, navigator.userAgent);
      } catch (error) {
        notifications.showNotice(t(errorMessage(error)), "error");
      }
    } else if (insideWindow()) {
      play(row);
    } else {
      notifications.showNotice(
        t("Playback from the Media Library is only possible between {start} and {end}.", {
          start: session.value?.play_window_start ?? "19:00",
          end: session.value?.play_window_end ?? "22:30",
        }),
        "warning",
      );
    }
  }

  async function playLibrary(row: Existing): Promise<void> {
    if (row.library_path) {
      await playLibraryGuarded({ path: row.library_path, play: row.library_play });
    }
  }

  // --- Derived status / channel / root computeds ---
  const uniqueChannels = computed(() => {
    const seen = new Set<string>();
    return channels.value.filter(({ channel }) => {
      if (seen.has(channel.channel_id)) return false;
      seen.add(channel.channel_id);
      return true;
    });
  });

  const rootList = computed(() =>
    config.value?.media.search_paths?.length
      ? config.value.media.search_paths
      : (status.value?.scanned_roots ?? []),
  );

  const scannedRootSet = computed(() => new Set(status.value?.scanned_roots ?? []));

  const connectionLabel = computed(() => {
    if (notifications.apiErrors.value.channels) return t("Unavailable");
    return channelApiAvailable.value ? t("Connected") : t("Checking");
  });

  /** The first service that needs attention, or null when all are fine. */
  const serviceProblem = computed<{ text: string; tone: "error" | "warning" } | null>(() => {
    const services = [
      { text: t("DVBMS {state}", { state: connectionLabel.value }), tone: connectionColor.value },
      { text: t("Avior DB {state}", { state: aviorLabel.value }), tone: aviorColor.value },
      { text: `${t("Last reconciliation")}: ${t(status.value?.status ?? "not-run")}`, tone: statusColor.value },
    ];
    for (const tone of ["error", "warning"] as const) {
      const found = services.find((service) => service.tone === tone);
      if (found) return { text: found.text, tone };
    }
    return null;
  });

  const connectionColor = computed(() => {
    if (notifications.apiErrors.value.channels) return "error";
    return channelApiAvailable.value ? "success" : "warning";
  });

  const aviorLabel = computed(() => {
    switch (status.value?.avior_go_status) {
      case "connected":
        return t("Connected");
      case "error":
        return t("Unavailable");
      case "not-configured":
        return t("Configure");
      default:
        return t("Checking");
    }
  });

  const aviorColor = computed(() => {
    if (status.value?.avior_go_status === "connected") return "success";
    if (status.value?.avior_go_status === "error") return "error";
    return "warning";
  });

  const statusColor = computed(() => {
    switch (status.value?.status) {
      case "ok":
        return "success";
      case "running":
        return "info";
      case "error":
        return "error";
      case "configuration-required":
        return "warning";
      default:
        return "secondary";
    }
  });

  const metadataProgress = ref<MetadataIndexProgress | undefined>(undefined);

  const cacheLabel = computed(() => {
    const progress = metadataProgress.value;
    if (progress?.sidecar_cache_warmed) return t("Sidecar cache complete");
    const warmProcessed = progress?.warm_processed ?? 0;
    const warmTotal = progress?.warm_total ?? 0;
    if (warmTotal > 0 && warmProcessed < warmTotal) {
      return t("Sidecar cache is being filled: {processed} of {total} recordings.", {
        processed: warmProcessed,
        total: warmTotal,
      });
    }
    return t("Sidecar cache pending");
  });

  const cacheColor = computed(() => {
    const progress = metadataProgress.value;
    if (progress?.sidecar_cache_warmed) return "success";
    const warmProcessed = progress?.warm_processed ?? 0;
    const warmTotal = progress?.warm_total ?? 0;
    if (warmTotal > 0 && warmProcessed < warmTotal) {
      return "warning";
    }
    return "secondary";
  });

  // --- Managed 1s clock for phaseElapsed (only ticks when running) ---
  const nowTick = ref(Date.now());
  const phaseElapsed = computed(() => {
    const since = status.value?.phase_since;
    if (!since) return "";
    const seconds = Math.max(0, (nowTick.value - new Date(since).getTime()) / 1000);
    return seconds < 60 ? `${seconds.toFixed(0)} s` : `${(seconds / 60).toFixed(1)} min`;
  });

  // --- Resource loader & boot diagnostics ---
  const bootAreas = computed(() => {
    const order = ["status", "channels", "config", "timers", "history", "runs", "exclusions", "includes"];
    return order
      .filter((key) => resourceState.value[key])
      .map((key) => ({
        key,
        label: t(AREA_LABELS[key] ?? key),
        ...resourceState.value[key],
      }));
  });

  const pendingLabel = computed(() =>
    pendingAreas.value
      .map((key) => t(AREA_LABELS[key] ?? key))
      .slice(0, 3)
      .join(", "),
  );

  function applyStatusIfChanged(next: StatusResponse): boolean {
    const serialized = JSON.stringify(next);
    if (serialized === lastStatusJson && status.value !== null) {
      return false;
    }
    lastStatusJson = serialized;
    status.value = next;
    return true;
  }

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
      notifications.clearError(key);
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
      notifications.setError(key, message);
      if (key === "channels") channelApiAvailable.value = false;
    } finally {
      pendingAreas.value = pendingAreas.value.filter((entry) => entry !== key);
    }
  }

  /**
   * Quiet 3-second status poll: compares incoming status JSON before mutating
   * status.value and avoids churning pendingAreas / resourceState on idle polls.
   */
  async function pollStatusQuietly(): Promise<void> {
    try {
      const incoming = await getStatus();
      const changed = applyStatusIfChanged(incoming);
      if (notifications.apiErrors.value.status) {
        notifications.clearError("status");
      }
      if (changed) {
        lastUpdated.value = { ...lastUpdated.value, status: new Date().toISOString() };
      }
    } catch (error) {
      notifications.setError("status", errorMessage(error));
    }
    try {
      metadataProgress.value = await getLibraryMetadataProgress();
    } catch {
      // A failed header poll only leaves the previous cache state visible.
    }
  }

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
    try {
      await recordClientLog(failed.length ? "error" : "warning", "ui", message, detail, "page-load");
    } catch {
      // Diagnostic reporting must never break boot.
    }
  }

  /**
   * Refreshes all lightweight core resources for the current role.
   * NEVER fetches /api/decisions unconditionally (that 14 MB payload is loaded
   * lazily by usePlanningState only when the Planning tab is visited).
   */
  async function refreshAll(): Promise<void> {
    if (refreshing.value) return;
    refreshing.value = true;
    try {
      const statusTask = loadResource("status", getStatus, (value) => {
        applyStatusIfChanged(value);
      });
      const isAdmin = session.value?.role === "admin";
      const plansTimers = isAdmin || session.value?.role === "user_ti";
      await Promise.all([
        statusTask,
        loadResource("channels", getChannels, (value) => {
          channels.value = value;
          channelApiAvailable.value = true;
        }),
        ...(configEditing.value
          ? []
          : [
              loadResource("config", loadConfig, (value) => {
                const sanitized = sanitizePublicConfig(value.config);
                config.value = sanitized;
                configRevision.value = value.revision;
                configError.value = "";
                deps.onConfigHydrated?.(sanitized);
              }),
            ]),
        ...(isAdmin
          ? [
              loadResource("history", getHistory, (value) => {
                history.value = value;
              }),
              loadResource("runs", getRuns, (value) => {
                runs.value = value;
              }),
            ]
          : []),
        loadResource("timers", getTimers, (value) => {
          timers.value = value;
        }),
        ...(plansTimers
          ? [
              loadResource("exclusions", getExclusions, (value) => {
                exclusions.value = value;
              }),
              loadResource("includes", getIncludes, (value) => {
                includes.value = value;
              }),
            ]
          : []),
      ]);
    } finally {
      refreshing.value = false;
    }
  }

  // --- Boot cache hydration (parallel boot + library cache, NO decisions saved) ---
  async function hydrateThenRefresh(): Promise<void> {
    const [cached] = await Promise.all([
      loadBootCache(),
      deps.hydrateLibraryFromCache(),
    ]);
    deps.onHydrated?.();
    if (cached) {
      if (cached.status) applyStatusIfChanged(cached.status as StatusResponse);
      if (cached.channels) channels.value = cached.channels as ChannelAvailability[];
      if (cached.timers) timers.value = cached.timers as TimerResponse;
      if (cached.history) history.value = cached.history as HistoryEntry[];
      if (cached.runs) runs.value = cached.runs as RunSummary[];
      if (cached.includes) includes.value = cached.includes as IncludeRow[];
      if (cached.exclusions) exclusions.value = cached.exclusions as ExcludedSeries[];
      if (cached.config) {
        const sanitized = sanitizePublicConfig(cached.config as AppConfig);
        config.value = sanitized;
        deps.onConfigHydrated?.(sanitized);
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
      timers: timers.value,
      history: history.value,
      runs: runs.value,
      includes: includes.value,
      exclusions: exclusions.value,
      config: config.value,
    });
  }

  // --- Service actions ---
  async function runReconciliation(): Promise<void> {
    reconciling.value = true;
    try {
      const next = await reconcileNow();
      applyStatusIfChanged(next);
      await refreshAll();
    } catch (error) {
      notifications.setError("status", errorMessage(error));
    } finally {
      reconciling.value = false;
    }
  }

  async function runRulePlan(dryRun: boolean): Promise<void> {
    const mode = dryRun ? "preview" : "apply";
    rulePlanMode.value = mode;
    rulePlan.value = null;
    try {
      const result = await replan(dryRun);
      rulePlan.value = { mode, result };
      if (!dryRun) {
        applyStatusIfChanged(result);
        await refreshAll();
      }
    } catch (error) {
      notifications.setError("status", errorMessage(error));
    } finally {
      rulePlanMode.value = null;
    }
  }

  function formatDate(value: string | null | undefined): string {
    return formatDateWithTz(value, config.value?.timer.timezone ?? "Europe/Berlin");
  }

  function formatRecordedDate(value: string | null | undefined): string {
    return value ? formatServiceDateOnly(value, config.value?.timer.timezone ?? "Europe/Berlin") : "";
  }

  function formatRecordedTime(value: string | null | undefined): string {
    return value ? formatServiceTimeOnly(value, config.value?.timer.timezone ?? "Europe/Berlin") : "";
  }

  function formatDay(value: string | null | undefined): string {
    return value ? formatCalendarDate(value) : "—";
  }

  // --- Polling lifecycle (zero leaked intervals) ---
  let refreshTimer: ReturnType<typeof setInterval> | undefined;
  let statusTimer: ReturnType<typeof setInterval> | undefined;
  let clockTimer: ReturnType<typeof setInterval> | undefined;

  function startPolling(): void {
    if (!refreshTimer) {
      refreshTimer = setInterval(() => {
        void refreshAll();
      }, 120_000);
    }
    if (!statusTimer) {
      statusTimer = setInterval(() => {
        void pollStatusQuietly();
      }, 3_000);
    }
    if (!clockTimer) {
      clockTimer = setInterval(() => {
        // Only tick when a phase is actively running so idle pages do zero work.
        if (status.value?.phase_since) {
          nowTick.value = Date.now();
        }
      }, 1_000);
    }
  }

  function stopPolling(): void {
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = undefined;
    }
    if (statusTimer) {
      clearInterval(statusTimer);
      statusTimer = undefined;
    }
    if (clockTimer) {
      clearInterval(clockTimer);
      clockTimer = undefined;
    }
  }

  async function signOut(): Promise<void> {
    await auth.signOut();
    stopPolling();
    activeTab.value = "overview";
  }

  async function onSignedIn(user: SessionUser): Promise<void> {
    auth.setSession(user);
    if (!visibleTabs.value.some((tab) => tab.value === activeTab.value)) {
      activeTab.value = "overview";
    }
    startPolling();
    await hydrateThenRefresh();
    deps.onSignedIn?.(user);
  }

  async function initSession(): Promise<SessionUser | null> {
    return auth.initSession();
  }

  function handleUnauthorized(): void {
    stopPolling();
    auth.clearSession();
  }

  return {
    // Tabs & auth
    TAB_ROLES,
    tabs: NAV_TABS,
    activeTab,
    movieDbSearch,
    mediathekSearch,
    openFilmInMovieDb,
    openMovieDbWithFilters,
    openMediathekWithPreset,
    session,
    authReady,
    deployHash,
    deployFullHash,
    deploySource,
    libraryVersion,
    visibleTabs,
    signOut,
    onSignedIn,
    initSession,
    handleUnauthorized,

    // Core data
    status,
    channels,
    includes,
    exclusions,
    runs,
    history,
    playbackTarget,
    playTarget: playbackTarget,
    playTargetNames,
    httpPlayMode,
    canPlayLibrary,
    canPlayExisting,
    playUrl,
    libraryPlayUrl,
    play,
    playLibrary,
    playLibraryGuarded,
    lastUpdated,
    pendingAreas,
    pendingLabel,
    resourceState,
    bootAreas,
    initialLoading,
    refreshing,
    reconciling,
    channelApiAvailable,
    uniqueChannels,
    rootList,
    scannedRootSet,
    connectionLabel,
    connectionColor,
    serviceProblem,
    aviorLabel,
    aviorColor,
    statusColor,
    cacheLabel,
    cacheColor,
    nowTick,
    phaseElapsed,
    rulePlan,
    rulePlanMode,

    // Loaders & actions
    loadResource,
    applyStatusIfChanged,
    pollStatusQuietly,
    refreshAll,
    hydrateThenRefresh,
    reportBoot,
    runReconciliation,
    triggerRun: runReconciliation,
    runRulePlan,
    formatDate,
    formatRecordedDate,
    formatRecordedTime,
    formatDay,
    startPolling,
    stopPolling,
  };
}

export type CoreDataState = ReturnType<typeof useCoreData>;
