import { ref, shallowRef } from "vue";
import { getLibrarySidecar, getLibrarySidecars, getRun, suggestRegex, type RegexSuggestResult } from "../api";
import type { FilmRule, RuleCondition } from "../config";
import { t, tServer } from "../i18n";
import { joinRegexAlternatives, literalAlternative, regexAlternatives } from "../regexValues";
import type { DecisionResult, RunDetail, TimerRecord } from "../types";
import { errorMessage, sidecarLabel } from "./formatters";

export interface SidecarLibraryInfo {
  path: string;
  size?: number | null;
  minutes?: number | null;
  resolution?: string | null;
}

export interface DescriptionDialogContent {
  title: string;
  subtitle: string;
  text: string;
  /** Existing library copy whose text sidecars should also be viewable. */
  sidecarPath?: string | null;
}

export interface UseSharedDialogsOptions {
  onError?: (message: string) => void;
}

/**
 * Shared modal dialogs used across multiple tabs:
 * - Sidecar viewer (DVBMS info, log, NFO, scraper plot, description)
 * - Programme / timer description viewer
 * - Regex value-list & AI-assisted pattern editor
 * - Reconciliation run detail viewer
 */
export function useSharedDialogs(options: UseSharedDialogsOptions = {}) {
  // --- Sidecar dialog ---
  const sidecarOpen = ref(false);
  const sidecarLibrary = ref<SidecarLibraryInfo | null>(null);
  const sidecarPath = ref("");
  const sidecarKinds = ref<string[]>([]);
  const sidecarKind = ref("");
  const sidecarText = ref("");
  const sidecarLoading = ref(false);
  const sidecarError = ref("");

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

  async function openSidecar(
    path: string,
    preferred?: string,
    library?: { path?: string; size?: number | null; minutes?: number | null; resolution?: string | null } | null,
  ): Promise<void> {
    sidecarLibrary.value = library?.path
      ? {
          path: library.path,
          size: library.size,
          minutes: library.minutes,
          resolution: library.resolution,
        }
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
      const start = preferred && result.kinds.includes(preferred) ? preferred : result.kinds[0];
      if (start) await showSidecar(start);
    } catch (error) {
      sidecarError.value = errorMessage(error);
    } finally {
      sidecarLoading.value = false;
    }
  }

  // --- Description dialog ---
  const timerDescription = ref<DescriptionDialogContent | null>(null);

  function openDescription(content: DescriptionDialogContent): void {
    timerDescription.value = content;
  }

  function showEventDescription(item: DecisionResult): void {
    timerDescription.value = {
      title: item.event.title,
      subtitle: item.event.subtitle || "",
      text: item.event.description || "",
      sidecarPath: item.copy_path ?? null,
    };
  }

  function showTimerDescription(timer: TimerRecord): void {
    timerDescription.value = {
      title: timer.title,
      subtitle: timer.subtitle || "",
      text: timer.description || "",
      sidecarPath: timer.existing ?? null,
    };
  }

  function closeDescription(): void {
    timerDescription.value = null;
  }

  // --- Value-list / regex-assist dialog ---
  const valueDialog = ref(false);
  const valueDialogRule = ref<FilmRule | null>(null);
  const valueDialogCondition = ref<RuleCondition | null>(null);
  const valueDraft = ref<string[]>([]);
  const newValue = ref("");
  const newValueWordStart = ref(true);
  const newValueSuffix = ref(true);
  const assistDescription = ref("");
  const assistExamples = ref<{ text: string; match: boolean }[]>([{ text: "", match: true }]);
  const assistResult = ref<RegexSuggestResult | null>(null);
  const assistError = ref("");
  const assistLoading = ref(false);

  function openValueList(rule: FilmRule, condition: RuleCondition): void {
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

  function applyValues(): void {
    const condition = valueDialogCondition.value;
    if (!condition) return;
    const joined = joinRegexAlternatives(valueDraft.value);
    if (!joined) {
      assistError.value = t("At least one value is required; an empty pattern matches every title.");
      return;
    }
    condition.value = joined;
    valueDialog.value = false;
  }

  function removeValue(index: number): void {
    valueDraft.value = valueDraft.value.filter((_, position) => position !== index);
  }

  function addValue(): void {
    const alternative = literalAlternative(
      newValue.value,
      newValueWordStart.value,
      newValueSuffix.value,
    );
    if (!alternative) return;
    valueDraft.value = [...valueDraft.value, alternative];
    newValue.value = "";
  }

  async function onSuggestRegex(): Promise<void> {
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

  function applySuggestedPattern(): void {
    const suggested = assistResult.value;
    if (!suggested) return;
    const alternatives = regexAlternatives(suggested.pattern);
    if (alternatives) {
      valueDraft.value = alternatives;
    } else {
      assistError.value = t(
        "The proposal is not a plain list of values; apply it as raw text in the condition instead.",
      );
    }
  }

  // --- Run detail dialog ---
  const runDetail = shallowRef<RunDetail | null>(null);
  const runDialog = ref(false);
  const runLoading = ref(false);

  async function openRunDetail(runId: string): Promise<void> {
    runDialog.value = true;
    runLoading.value = true;
    runDetail.value = null;
    try {
      runDetail.value = await getRun(runId);
    } catch (error) {
      options.onError?.(t("Could not load the run: {error}", { error: tServer(errorMessage(error)) }));
      runDialog.value = false;
    } finally {
      runLoading.value = false;
    }
  }

  return {
    // Sidecar
    sidecarOpen,
    sidecarLibrary,
    sidecarPath,
    sidecarKinds,
    sidecarKind,
    sidecarText,
    sidecarLoading,
    sidecarError,
    openSidecar,
    openSidecars: openSidecar,
    showSidecar,
    sidecarLabel,

    // Description
    timerDescription,
    openDescription,
    showEventDescription,
    showTimerDescription,
    closeDescription,

    // Value list
    valueDialog,
    valueDialogRule,
    valueDialogCondition,
    valueDraft,
    newValue,
    newValueWordStart,
    newValueSuffix,
    assistDescription,
    assistExamples,
    assistResult,
    assistError,
    assistLoading,
    openValueList,
    openValueDialog: openValueList,
    applyValues,
    removeValue,
    addValue,
    onSuggestRegex,
    applySuggestedPattern,

    // Run detail
    runDetail,
    runDialog,
    runLoading,
    openRunDetail,
    openRun: openRunDetail,
  };
}

export type SharedDialogsState = ReturnType<typeof useSharedDialogs>;
