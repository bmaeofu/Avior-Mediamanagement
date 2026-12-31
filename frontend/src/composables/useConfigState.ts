import { computed, nextTick, ref, watch, type Ref } from "vue";
import { loadConfig, previewRules, saveConfig } from "../api";
import {
  dumpConfig,
  parseConfigYaml,
  sanitizePublicConfig,
  type AppConfig,
  type FilmRule,
} from "../config";
import { t, tServer } from "../i18n";
import type { ChannelAvailability, StatusResponse } from "../types";
import { errorMessage } from "./formatters";
import type { AppNotifications } from "./useAppNotifications";

export const CONDITION_FIELDS = [
  "title",
  "subtitle",
  "description",
  "content_code",
  "channel_id",
  "start",
  "weekday",
  "episode_number",
  "season",
] as const;

export const FIELD_HINTS: Record<string, string> = {
  episode_number: 'the counter inside the marker: "(1042)" gives 1042',
  season: 'the season inside "S29/E01" or "Staffel 3"; empty for a plain "(1042)" counter',
  weekday: "three-letter English day of the airing: mon, tue, wed, thu, fri, sat, sun",
};

export const CONTENT_CATEGORIES: Record<number, string> = {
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

export const CONTENT_CODE_TABLE = Object.entries(CONTENT_CATEGORIES).map(([nibble, label]) => ({
  nibble: Number(nibble),
  code: Number(nibble) * 16,
  hex: `${nibble}0`,
  label,
}));

export function contentCodeHint(value: unknown): string {
  const text = String(value ?? "").trim();
  if (!/^\d{1,3}$/.test(text)) {
    return t("decimal DVB content code, e.g. 16 = 0x10 movie / drama");
  }
  const code = Number(text);
  const category = CONTENT_CATEGORIES[code >> 4];
  const hex = `0x${code.toString(16).toUpperCase().padStart(2, "0")}`;
  return category
    ? `${text} = ${hex} · ${t(category)}`
    : `${text} = ${hex} · ${t("reserved category")}`;
}

export const CONDITION_OPERATORS = [
  "equals",
  "contains",
  "not_contains",
  "begins_with",
  "ends_with",
  "regex",
  "at_least",
  "at_most",
] as const;

export function isTermList(operator: string): boolean {
  return operator === "contains" || operator === "not_contains";
}

export const RULE_DECISIONS = ["include", "exclude"] as const;
export const RULE_MODES = ["any", "all"] as const;

export interface UseConfigStateDeps {
  notifications: AppNotifications;
  activeTab: Ref<string>;
  applyStatus: (next: StatusResponse) => void;
  refreshAll: () => Promise<void>;
}

/**
 * Configuration form & YAML editor state.
 *
 * Performance improvement over App.vue:
 * - Removes the deep watcher that called `dumpConfig()` on every keystroke.
 * - Tracks form mutations with a cheap O(1) boolean flag while editing, and
 *   serializes YAML lazily only when opening the raw YAML view, checking diff
 *   on tab leave / edit-mode exit, or saving.
 */
export function useConfigState(deps: UseConfigStateDeps) {
  const { notifications, activeTab } = deps;

  const config = ref<AppConfig | null>(null);
  const configYaml = ref("");
  const configRevision = ref("");
  const configEditing = ref(false);
  const configToggling = ref(false);
  const configBaseline = ref("");
  const configError = ref("");
  const saving = ref(false);
  const saveConfirmation = ref(false);
  const successMessage = ref("");
  const pathToAdd = ref("");

  // Flip a dirty flag on edit to avoid running dumpConfig() on every keystroke.
  const configMutated = ref(false);
  const rawYamlActive = ref(false);

  // Guard so programmatic reloads don't mark the form dirty.
  let suppressMutationWatch = false;

  watch(
    config,
    () => {
      if (suppressMutationWatch || !configEditing.value) return;
      configMutated.value = true;
    },
    { deep: true },
  );

  function setConfigClean(next: AppConfig): void {
    suppressMutationWatch = true;
    config.value = next;
    configMutated.value = false;
    void nextTick(() => {
      suppressMutationWatch = false;
    });
  }

  /**
   * Lazily serializes `config.value` to `configYaml.value` on demand (when
   * opening raw YAML, entering/exiting edit mode, or saving).
   */
  function syncYamlFromConfig(): string {
    if (!config.value) {
      configYaml.value = "";
      return "";
    }
    const dumped = dumpConfig(config.value);
    configYaml.value = dumped;
    return dumped;
  }

  function hasUnsavedConfigDiff(): boolean {
    if (!configEditing.value) return false;
    if (rawYamlActive.value) {
      return configYaml.value !== configBaseline.value;
    }
    if (!configMutated.value) return false;
    const currentYaml = syncYamlFromConfig();
    return currentYaml !== configBaseline.value;
  }

  const configChanged = computed(() => {
    if (rawYamlActive.value) {
      return configYaml.value !== configBaseline.value;
    }
    return configMutated.value;
  });

  const configDirty = computed(() => configEditing.value && configChanged.value);

  // Leave-with-unsaved-changes dialog state
  const pendingTab = ref<string | null>(null);
  const leaveDialog = ref(false);
  const leaveTarget = ref<"tab" | "edit">("tab");

  // Delete rule confirmation state
  const pendingRuleDelete = ref<{ index: number; id: string } | null>(null);
  const deleteRuleDialog = ref(false);

  // Rule preview & search
  const ruleMatches = ref<Record<number, { matches: number; examples: string[] }>>({});
  const ruleMatchErrors = ref<Record<number, string>>({});
  const previewing = ref(false);
  const ruleSearch = ref("");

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

  async function refreshRuleMatches(): Promise<void> {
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
      notifications.setError("rules", errorMessage(error));
    } finally {
      previewing.value = false;
    }
  }

  // O(1) channel allowlist lookup
  const allowedChannelIds = computed<ReadonlySet<string>>(
    () => new Set(config.value?.channels.map((entry) => entry.channel_id) ?? []),
  );

  // Channel allowlist helpers
  function isAllowed(channel: ChannelAvailability): boolean {
    return allowedChannelIds.value.has(channel.channel.channel_id);
  }

  function setAllowed(channel: ChannelAvailability, selected: boolean | null): void {
    if (!config.value) return;
    const channelId = channel.channel.channel_id;
    const existing = config.value.channels.find((entry) => entry.channel_id === channelId);
    const retained = config.value.channels.filter((entry) => entry.channel_id !== channelId);
    if (selected) retained.push({ ...(existing ?? {}), ...channel.channel });
    config.value.channels = retained;
  }

  async function revealAddedEntry(selector: string, focusInput: boolean): Promise<void> {
    await nextTick();
    if (typeof document === "undefined") return;
    const element = document.querySelector<HTMLElement>(selector);
    if (!element) return;
    element.scrollIntoView({ behavior: "smooth", block: "center" });
    element.classList.add("revealed");
    window.setTimeout(() => element.classList.remove("revealed"), 1800);
    if (focusInput) element.querySelector<HTMLInputElement>("input")?.focus({ preventScroll: true });
  }

  async function addSearchPath(): Promise<void> {
    if (!config.value || !pathToAdd.value.trim()) return;
    const path = pathToAdd.value.trim();
    if (config.value.media.search_paths.includes(path)) {
      configError.value = t("Search path is already configured: {path}", { path });
      return;
    }
    config.value.media.search_paths.push(path);
    pathToAdd.value = "";
    configError.value = "";
    await revealAddedEntry(`[data-path-index="${config.value.media.search_paths.length - 1}"]`, false);
  }

  function removeSearchPath(index: number): void {
    config.value?.media.search_paths.splice(index, 1);
  }

  async function addRule(): Promise<void> {
    if (!config.value) return;
    ruleSearch.value = "";
    const id = `film-rule-${Date.now()}`;
    config.value.film_rules.push({
      id,
      decision: "include",
      mode: "any",
      enabled: false,
      conditions: [{ field: "title", operator: "equals", value: "" }],
    });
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
      const parsed = sanitizePublicConfig(parseConfigYaml(configYaml.value));
      config.value = parsed;
      configMutated.value = configYaml.value !== configBaseline.value;
      configError.value = "";
    } catch (error) {
      configError.value = errorMessage(error);
    }
  }

  async function reloadConfigFromDisk(): Promise<boolean> {
    try {
      const loaded = await loadConfig();
      const sanitized = sanitizePublicConfig(loaded.config);
      setConfigClean(sanitized);
      configRevision.value = loaded.revision;
      const dumped = dumpConfig(sanitized);
      configBaseline.value = dumped;
      configYaml.value = dumped;
      configError.value = "";
      return true;
    } catch (error) {
      configEditing.value = false;
      configError.value = errorMessage(error);
      return false;
    }
  }

  async function onToggleConfigEditing(enabled: boolean | null): Promise<void> {
    if (configToggling.value) return;
    if (enabled) {
      configToggling.value = true;
      try {
        const ok = await reloadConfigFromDisk();
        if (ok) configEditing.value = true;
      } finally {
        configToggling.value = false;
      }
      return;
    }
    if (hasUnsavedConfigDiff()) {
      leaveTarget.value = "edit";
      pendingTab.value = null;
      leaveDialog.value = true;
      return;
    }
    configToggling.value = true;
    try {
      configEditing.value = false;
      await reloadConfigFromDisk();
    } finally {
      configToggling.value = false;
    }
  }

  async function saveConfiguration(): Promise<boolean> {
    saving.value = true;
    configError.value = "";
    successMessage.value = "";
    try {
      // Ensure YAML reflects the latest form edits if the user wasn't editing raw YAML directly.
      const yamlSource = rawYamlActive.value ? configYaml.value : syncYamlFromConfig();
      const parsed = sanitizePublicConfig(parseConfigYaml(yamlSource));
      const dumped = dumpConfig(parsed);
      const result = await saveConfig(dumped, configRevision.value);
      deps.applyStatus(result.status);
      if (result.revision) configRevision.value = result.revision;
      configBaseline.value = dumped;
      configYaml.value = dumped;
      configMutated.value = false;
      await deps.refreshAll();
      successMessage.value = t(
        "Configuration saved. The next scheduled cycle applies it to the timers.",
      );
      return true;
    } catch (error) {
      const message = errorMessage(error);
      configError.value = message.includes("changed since")
        ? t(
            "The configuration file changed since this editor loaded it. Turn edit mode off and on again to reload it; your unsaved changes are then gone.",
          )
        : tServer(message);
      notifications.setError("config", configError.value);
      return false;
    } finally {
      saving.value = false;
      saveConfirmation.value = false;
    }
  }

  async function applyConfig(): Promise<void> {
    if (await saveConfiguration()) {
      configEditing.value = false;
      activeTab.value = "overview";
    }
  }

  // Guard leaving the Configuration tab while dirty
  watch(activeTab, (next, previous) => {
    if (previous !== "configuration" || next === "configuration") return;
    if (!configEditing.value) return;
    if (!hasUnsavedConfigDiff()) {
      configEditing.value = false;
      return;
    }
    pendingTab.value = next;
    leaveTarget.value = "tab";
    activeTab.value = "configuration";
    leaveDialog.value = true;
  });

  function goToPendingTab(): void {
    const target = pendingTab.value;
    pendingTab.value = null;
    leaveDialog.value = false;
    if (target) activeTab.value = target;
  }

  async function onLeaveSaving(): Promise<void> {
    if (await saveConfiguration()) {
      configEditing.value = false;
      goToPendingTab();
    }
  }

  function onLeaveDiscarding(): void {
    configEditing.value = false;
    configMutated.value = false;
    if (leaveTarget.value === "edit") {
      void reloadConfigFromDisk();
    } else {
      void deps.refreshAll();
    }
    goToPendingTab();
  }

  function onConfigHydrated(sanitized: AppConfig): void {
    configMutated.value = false;
    if (!configEditing.value && rawYamlActive.value) {
      configYaml.value = dumpConfig(sanitized);
    }
  }

  return {
    config,
    configYaml,
    configRevision,
    configEditing,
    configToggling,
    configBaseline,
    configChanged,
    configDirty,
    configError,
    rawYamlActive,
    saving,
    saveConfirmation,
    successMessage,
    pathToAdd,
    pendingTab,
    leaveDialog,
    leaveTarget,
    pendingRuleDelete,
    deleteRuleDialog,

    // Constants & hints
    conditionFields: CONDITION_FIELDS,
    fieldHints: FIELD_HINTS,
    contentCategories: CONTENT_CATEGORIES,
    contentCodeTable: CONTENT_CODE_TABLE,
    contentCodeHint,
    conditionOperators: CONDITION_OPERATORS,
    isTermList,
    ruleDecisions: RULE_DECISIONS,
    ruleModes: RULE_MODES,
    timerFormats: computed(() => [
      { value: 2, title: t("MPEG transport stream (TS)") },
      { value: 1, title: t("MPEG program stream (MPG)") },
      { value: 0, title: t("Audio only") },
    ]),

    // Rules preview & search
    ruleMatches,
    ruleMatchErrors,
    previewing,
    ruleSearch,
    visibleRules,
    refreshRuleMatches,

    // Actions
    allowedChannelIds,
    isAllowed,
    setAllowed,
    addSearchPath,
    removeSearchPath,
    addRule,
    askRemoveRule,
    confirmRemoveRule,
    duplicateRule,
    addCondition,
    removeCondition,
    syncYamlFromConfig,
    applyYamlToForm,
    reloadConfigFromDisk,
    onToggleConfigEditing,
    saveConfiguration,
    applyConfig,
    onLeaveSaving,
    onLeaveDiscarding,
    goToPendingTab,
    onConfigHydrated,
  };
}

export type ConfigState = ReturnType<typeof useConfigState>;
