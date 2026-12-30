import { inject, onBeforeUnmount, onMounted, provide, ref, shallowRef, watch, type InjectionKey } from "vue";
import { useLocale } from "vuetify";
import type { AppConfig } from "../config";
import { locale } from "../i18n";
import type { TimerResponse } from "../types";
import { useAppNotifications } from "./useAppNotifications";
import { useChatState } from "./useChatState";
import { useConfigState } from "./useConfigState";
import { useCoreData } from "./useCoreData";
import { useHousekeepingState } from "./useHousekeepingState";
import { useLibraryState } from "./useLibraryState";
import { useLogState } from "./useLogState";
import { useMarks } from "./useMarks";
import { useOverviewState } from "./useOverviewState";
import { usePlanningState } from "./usePlanningState";
import { useSharedDialogs } from "./useSharedDialogs";
import { useDialogFocusReturn } from "./useDialogFocusReturn";
import { useTabRoute } from "./useTabRoute";
import { useTimersState } from "./useTimersState";

/**
 * Composes all domain composables into one typed application state object
 * and connects their cross-domain callbacks.
 */
export function createAppState() {
  const notifications = useAppNotifications();

  let patchWorkFieldsHook:
    | ((key: string, fields: { rating: number | null; status: string | null }) => void)
    | undefined;
  let onScopeSavedHook: (() => void) | undefined;

  const marks = useMarks({
    onError: (msg) => notifications.setError("marks", msg),
    onWorkFieldsSaved: (key, fields) => patchWorkFieldsHook?.(key, fields),
    onScopeSaved: () => onScopeSavedHook?.(),
  });

  const dialogs = useSharedDialogs({
    onError: (msg) => notifications.confirmAction(msg, true),
  });

  let isAdminHook: () => boolean = () => false;
  let refreshGlobalSearchHook: () => Promise<void> = async () => {};

  const library = useLibraryState({
    marks,
    isAdmin: () => isAdminHook(),
    refreshGlobalSearch: () => refreshGlobalSearchHook(),
  });

  // Shared refs created before the composables that read them
  const sharedTimers = shallowRef<TimerResponse>({ managed: [], external: [] });
  const sharedConfig = ref<AppConfig | null>(null);
  const sharedConfigEditing = ref(false);
  const sharedConfigRevision = ref("");
  const sharedConfigError = ref("");

  let onConfigHydratedHook: ((cfg: AppConfig) => void) | undefined;
  let onHydratedHook: (() => void) | undefined;

  const core = useCoreData({
    notifications,
    marks,
    config: sharedConfig,
    configEditing: sharedConfigEditing,
    configRevision: sharedConfigRevision,
    configError: sharedConfigError,
    timers: sharedTimers,
    hydrateLibraryFromCache: () => library.hydrateLibraryFromCache(),
    onConfigHydrated: (cfg) => onConfigHydratedHook?.(cfg),
    onHydrated: () => onHydratedHook?.(),
    onSignedIn: () => {
      void library.refreshLibraryUndo();
    },
  });
  isAdminHook = () => core.session.value?.role === "admin";

  const config = useConfigState({
    notifications,
    activeTab: core.activeTab,
    applyStatus: (next) => {
      core.applyStatusIfChanged(next);
    },
    refreshAll: () => core.refreshAll(),
  });

  // Bind config's reactive refs to the shared refs read by core
  watch(
    () => config.config.value,
    (val) => {
      sharedConfig.value = val;
    },
    { immediate: true },
  );
  watch(sharedConfig, (val) => {
    if (config.config.value !== val) config.config.value = val;
  });
  watch(
    () => config.configEditing.value,
    (val) => {
      sharedConfigEditing.value = val;
    },
    { immediate: true },
  );
  watch(sharedConfigEditing, (val) => {
    if (config.configEditing.value !== val) config.configEditing.value = val;
  });
  watch(
    () => config.configRevision.value,
    (val) => {
      sharedConfigRevision.value = val;
    },
    { immediate: true },
  );
  watch(sharedConfigRevision, (val) => {
    if (config.configRevision.value !== val) config.configRevision.value = val;
  });
  watch(
    () => config.configError.value,
    (val) => {
      sharedConfigError.value = val;
    },
    { immediate: true },
  );
  watch(sharedConfigError, (val) => {
    if (config.configError.value !== val) config.configError.value = val;
  });
  onConfigHydratedHook = config.onConfigHydrated;

  let loadLogHook: () => Promise<void> = async () => {};

  const planning = usePlanningState({
    notifications,
    loadResource: core.loadResource,
    refreshAll: () => core.refreshAll(),
    loadLog: () => loadLogHook(),
  });

  const timers = useTimersState({
    notifications,
    config: config.config,
    refreshAll: () => core.refreshAll(),
    exclusionError: planning.exclusionError,
    exclusionNotice: planning.exclusionNotice,
  });

  // Keep core's timers shallowRef synchronized with timers composable
  watch(sharedTimers, (val) => {
    if (timers.timers.value !== val) timers.timers.value = val;
  });
  watch(
    () => timers.timers.value,
    (val) => {
      if (sharedTimers.value !== val) sharedTimers.value = val;
    },
  );

  const overview = useOverviewState({
    timers: timers.timers,
    marks,
  });
  refreshGlobalSearchHook = () => overview.runGlobalSearch();
  patchWorkFieldsHook = (key, fields) => {
    library.patchWorkFields(key, fields);
    overview.patchWorkFields(key, fields);
  };
  // A saved series/season scope changes every episode's mark; the catalog's
  // Status and User rating columns are derived from those marks.
  onScopeSavedHook = () => {
    if (library.seriesCatalogResult.value) void library.loadSeriesCatalog();
  };

  const housekeeping = useHousekeepingState({
    config: config.config,
  });

  const log = useLogState({
    notifications,
    activeTab: core.activeTab,
    planSection: planning.planSection,
    decisionFocus: planning.decisionFocus,
    revealDecisionRow: () => planning.revealDecisionRow(),
    refreshAll: () => core.refreshAll(),
  });
  loadLogHook = () => log.loadLog();

  const chat = useChatState({
    session: core.session,
    refreshAll: () => core.refreshAll(),
  });

  // Lazy-load tab data ONLY when the user opens each tab (zero wasted boot fetches)
  watch(core.activeTab, (tab) => {
    if (tab === "decisions") planning.ensureDecisionsLoaded();
    if (tab === "library") {
      if (library.librarySection.value === "series") void library.loadSeriesCatalog();
      else library.ensureLibraryLoaded();
    }
    if (tab === "maintenance") housekeeping.ensurePoolsScanned();
    if (tab === "log") void log.loadLog();
    if (tab === "chat") chat.ensureChatLoaded();
  });

  watch(library.librarySection, (section) => {
    if (core.activeTab.value === "library" && section === "series") {
      void library.loadSeriesCatalog();
    }
  });

  function dispose(): void {
    core.stopPolling();
    chat.dispose();
    overview.dispose();
    library.dispose();
    planning.dispose();
    timers.dispose();
  }

  return {
    notifications,
    dialogs,
    marks,
    core,
    overview,
    config,
    library,
    planning,
    housekeeping,
    timers,
    log,
    chat,
    setOnHydrated: (hook: () => void) => {
      onHydratedHook = hook;
    },
    dispose,
  };
}

export type AppState = ReturnType<typeof createAppState>;

export const APP_STATE_KEY: InjectionKey<AppState> = Symbol("avior-app-state");

/**
 * Creates, provides, and registers lifecycle hooks (locale sync, auth init,
 * unauthorized listener, and unmount cleanup) for the root App component.
 */
export function provideAppState(): AppState {
  const state = createAppState();
  provide(APP_STATE_KEY, state);

  const route = useTabRoute({
    activeTab: state.core.activeTab,
    visibleTabs: state.core.visibleTabs,
    session: state.core.session,
    sections: {
      library: { current: state.library.librarySection, values: ["all", "series", "series-episodes"] },
      decisions: { current: state.planning.planSection, values: ["decisions", "includes", "exclusions"] },
      timers: { current: state.timers.timerList, values: ["managed", "external", "caps"] },
      maintenance: { current: state.housekeeping.maintenanceSection, values: ["discrepancies", "clean"] },
      log: { current: state.log.logSection, values: ["log", "models"] },
    },
  });
  useDialogFocusReturn();
  state.setOnHydrated(route.start);

  // Keep Vuetify locale synchronized with i18n locale
  const vuetifyLocale = useLocale();
  watch(
    locale,
    (value) => {
      vuetifyLocale.current.value = value;
    },
    { immediate: true },
  );

  const onUnauthorized = () => {
    state.core.handleUnauthorized();
  };

  onMounted(async () => {
    if (typeof window !== "undefined") {
      window.addEventListener("dvb:unauthorized", onUnauthorized);
      if (window.location.search.includes("goto=")) {
        state.log.openLogTarget(`/?${window.location.search.replace(/^\?/, "")}`);
      }
    }
    const user = await state.core.initSession();
    if (!user || user.must_change_password) return;
    await state.core.onSignedIn(user);
  });

  onBeforeUnmount(() => {
    if (typeof window !== "undefined") {
      window.removeEventListener("dvb:unauthorized", onUnauthorized);
    }
    state.dispose();
  });

  return state;
}

/**
 * Injects the shared AppState inside any child view or component.
 */
export function useAppState(): AppState {
  const state = inject(APP_STATE_KEY);
  if (!state) {
    throw new Error("useAppState() was called outside a component with provideAppState().");
  }
  return state;
}
