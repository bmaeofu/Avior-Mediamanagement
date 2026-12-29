import { computed, ref, shallowRef, watch, type Ref } from "vue";
import { deleteChat, getChat, getChats, includeBroadcasts, runChatReconcile, sendChat, type IncludeItem } from "../api";
import type { SessionUser } from "../auth";
import { t, tn } from "../i18n";
import type { ChatMessage, ChatOffer, ChatSummary, ChatToolCall } from "../types";
import { errorMessage } from "./formatters";

export interface UseChatStateDeps {
  session?: Ref<SessionUser | null>;
  refreshAll: () => Promise<void>;
}

export function parsedResult(call: ChatToolCall): Record<string, unknown> | null {
  if (!call.result) return null;
  try {
    const value = JSON.parse(call.result);
    return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

export function callResultSummary(call: ChatToolCall, data = parsedResult(call)): string {
  if (!data) return t("unreadable");
  const rows = Array.isArray(data.rows) ? data.rows.length : 0;
  const rowsOf = typeof data.rows_of === "number" ? data.rows_of : 0;
  const suffix = rows && rowsOf > rows ? t(", first {rows} of them", { rows }) : "";
  if (typeof data.total === "number") {
    const returned = typeof data.returned === "number" ? data.returned : null;
    if (data.total_exact === false) {
      return (returned === null
        ? t("At least {total} hits", { total: data.total })
        : t("{returned} of at least {total} hits", { returned, total: data.total })) + suffix;
    }
    if (returned !== null && returned < Number(data.total)) {
      return `${t("{returned} of {total} hits", { returned, total: data.total })}${suffix}`;
    }
    return `${tn(data.total, "{count} hit", "{count} hits")}${suffix}`;
  }
  if (typeof data.count === "number") return `${tn(data.count, "{count} hit", "{count} hits")}${suffix}`;
  if (typeof data.matches === "number") return `${tn(data.matches, "{count} hit", "{count} hits")}${suffix}`;
  return t("Result");
}

function includeProposals(calls: ChatToolCall[]): IncludeItem[] {
  const items = new Map<string, IncludeItem>();
  for (const call of calls) {
    if (!call.ok || call.name !== "include_broadcast") continue;
    const proposal = parsedResult(call)?.proposal;
    if (!proposal || typeof proposal !== "object") continue;
    const { key, label } = proposal as Partial<IncludeItem>;
    if (typeof key === "string" && key.trim() && typeof label === "string" && label.trim()) {
      items.set(key, { key, label });
    }
  }
  return [...items.values()];
}

export function prettyResult(result?: string): string {
  if (!result) return "";
  try {
    return JSON.stringify(JSON.parse(result), null, 2);
  } catch {
    return result;
  }
}

/**
 * Chat tab state:
 * - Lazy-loaded ONLY when visiting the Chat tab (NOT on boot!).
 * - Manages active thread, archived chat picker, sending prompts, and
 *   confirmed chat-triggered reconciliation.
 */
export function useChatState(deps: UseChatStateDeps) {
  const chatMessages = shallowRef<ChatMessage[]>([]);
  const chatInput = ref("");
  const role = computed(() => deps.session?.value?.role);
  const canInclude = computed(() => role.value === "admin" || role.value === "user_ti");
  const chatSending = ref(false);
  const chatQuestion = ref("");
  const chatPreview = ref("");
  const chatStage = ref("");
  const chatDetail = ref("");
  const chatProgress = computed(() => {
    const stages: Record<string, string> = {
      connecting: t("Connecting…"),
      model: t("Preparing answer…"),
      tool: t("Looking up data…"),
      checking: t("Checking answer…"),
      fallback: t("Trying another model…"),
    };
    return [stages[chatStage.value], chatDetail.value].filter(Boolean).join(" · ");
  });
  const chatIncludes = shallowRef<IncludeItem[]>([]);
  const chatIncluding = ref("");
  const chatNotice = ref("");
  const chatDeleting = ref(false);
  const chatError = ref("");
  const chatToolCalls = shallowRef<ChatToolCall[]>([]);
  const chatOffer = ref<ChatOffer | null>(null);
  const chatId = ref<string | null>(null);
  const chatArchive = shallowRef<ChatSummary[]>([]);
  const chatPicker = ref(false);
  const chatPickerLoading = ref(false);
  const chatDeleteConfirm = ref(false);
  const chatReconciling = ref(false);
  const chatRestored = ref(false);
  const chatHelp = ref(false);

  const chatBusy = computed(() => chatDeleting.value || chatReconciling.value || !!chatIncluding.value);
  const chatExamples = computed(() => {
    const upcoming = t("What gets recorded next week?");
    if (role.value === "user_ro") return [upcoming];
    return [
      t("Which 5 feature films with an IMDb rating of 7 or more are still open for me?"),
      upcoming,
      t("Do we have Stralsund - Tote Träume?"),
      t("When did the last plan run, and why was Wilsberg not planned?"),
      t("Which episodes of Morden im Norden are missing?"),
    ];
  });

  function useChatExample(example: string): void {
    chatInput.value = example;
    chatHelp.value = false;
  }

  // Only the active operation may commit state, even if an aborted fetch
  // already delivered its final chunk or an archive request resolves late.
  let revision = 0;
  let controller: AbortController | undefined;

  function stopPreview(): void {
    controller = undefined;
    chatSending.value = false;
    chatStage.value = "";
    chatDetail.value = "";
    chatPreview.value = "";
  }

  function cancelChat(): void {
    if (!controller) return;
    revision++;
    controller.abort();
    stopPreview();
    chatToolCalls.value = [];
    chatNotice.value = t("Answer stopped.");
  }

  function clearActions(): void {
    chatError.value = "";
    chatNotice.value = "";
    chatOffer.value = null;
    chatIncludes.value = [];
    chatQuestion.value = "";
    chatDeleteConfirm.value = false;
  }

  function newChat(): void {
    revision++;
    cancelChat();
    clearActions();
    chatMessages.value = [];
    chatToolCalls.value = [];
    chatId.value = null;
    chatInput.value = "";
    chatPicker.value = false;
    chatPickerLoading.value = false;
    chatRestored.value = true;
    chatIncluding.value = "";
    chatReconciling.value = false;
    chatDeleting.value = false;
  }

  function resetSession(): void {
    newChat();
    chatArchive.value = [];
    chatRestored.value = false;
    chatHelp.value = false;
  }

  const stopSessionWatch = watch(
    [() => deps.session?.value?.username, () => role.value],
    resetSession,
    { flush: "sync" },
  );

  function dispose(): void {
    stopSessionWatch();
    resetSession();
  }

  async function submit(text: string, preserveDraft: boolean): Promise<void> {
    if (!text || chatSending.value || chatBusy.value || chatPicker.value || !role.value) return;
    const current = ++revision;
    clearActions();
    chatRestored.value = true;
    chatPickerLoading.value = false;
    chatToolCalls.value = [];
    chatQuestion.value = text;
    if (!preserveDraft) chatInput.value = "";
    chatSending.value = true;
    chatStage.value = "connecting";
    controller = new AbortController();
    const question: ChatMessage = { role: "user", content: text };
    try {
      const result = await sendChat([question], chatId.value, (event) => {
        if (current !== revision || !chatSending.value) return;
        if (event.type === "progress") {
          chatStage.value = event.stage;
          chatDetail.value = event.tool || event.model || "";
          if (event.stage === "fallback") chatPreview.value = "";
        } else if (event.type === "delta") {
          chatPreview.value += event.text;
        } else if (event.type === "tool") {
          chatToolCalls.value = [...chatToolCalls.value, event.call];
        }
      }, controller.signal);
      if (current !== revision) return;
      // Only persisted turns count towards message_index for result paging.
      chatMessages.value = [...chatMessages.value, question, {
        role: "assistant",
        content: result.reply || t("(empty reply)"),
        served_by: result.served_by,
        skipped: result.skipped,
        took_seconds: result.took_seconds,
        tool_calls: result.tool_calls,
      }];
      chatQuestion.value = "";
      if (result.chat_id) chatId.value = result.chat_id;
      chatToolCalls.value = result.tool_calls ?? [];
      if (role.value === "admin") chatOffer.value = result.reconcile_offer ?? null;
      if (canInclude.value) chatIncludes.value = includeProposals(chatToolCalls.value);
      if (result.unverified_paths?.length) chatNotice.value = t("Some recording paths could not be verified.");
    } catch (error) {
      if (current !== revision) return;
      chatToolCalls.value = [];
      chatError.value = errorMessage(error);
    } finally {
      if (current === revision) stopPreview();
    }
  }

  const chatChoices = computed(() => {
    const last = chatMessages.value[chatMessages.value.length - 1];
    if (last?.role !== "assistant") return [];
    const options = last.tool_calls?.find(call => call.name === "ask_clarification" && call.ok)?.arguments.options;
    return Array.isArray(options) ? options.filter((option): option is string => typeof option === "string") : [];
  });

  async function chooseAnswer(option: string): Promise<void> {
    if (chatChoices.value.includes(option)) await submit(option, true);
  }

  function sendChatMessage(): Promise<void> {
    return submit(chatInput.value.trim(), false);
  }

  function retryChat(): Promise<void> {
    return submit(chatQuestion.value, true);
  }

  async function confirmInclude(key: string): Promise<void> {
    const proposal = chatIncludes.value.find(item => item.key === key);
    if (!proposal || !canInclude.value || chatBusy.value || chatSending.value) return;
    const current = ++revision;
    chatIncluding.value = key;
    chatError.value = "";
    try {
      const result = await includeBroadcasts([proposal]);
      if (current !== revision) return;
      chatIncludes.value = chatIncludes.value.filter(item => item.key !== key);
      chatNotice.value = result.added
        ? t("Added for the next cycle: {label}", { label: proposal.label })
        : t("Already included: {label}", { label: proposal.label });
      void deps.refreshAll();
    } catch (error) {
      if (current === revision) chatError.value = errorMessage(error);
    } finally {
      if (current === revision) chatIncluding.value = "";
    }
  }

  async function startChatReconcile(): Promise<void> {
    if (role.value !== "admin" || !chatOffer.value || chatBusy.value || chatSending.value) return;
    const current = ++revision;
    chatReconciling.value = true;
    chatError.value = "";
    try {
      const result = (await runChatReconcile()) as { took_seconds?: number };
      if (current !== revision) return;
      chatOffer.value = null;
      chatNotice.value = t("Run completed in {seconds} seconds.", { seconds: result?.took_seconds ?? "?" });
      void deps.refreshAll();
    } catch (error) {
      if (current === revision) chatError.value = errorMessage(error);
    } finally {
      if (current === revision) chatReconciling.value = false;
    }
  }

  async function openChatPicker(): Promise<void> {
    if (chatSending.value || chatBusy.value || !role.value) return;
    const current = ++revision;
    chatPicker.value = true;
    chatPickerLoading.value = true;
    chatArchive.value = [];
    try {
      const archive = await getChats();
      if (current === revision) chatArchive.value = archive;
    } catch (error) {
      if (current !== revision) return;
      chatError.value = errorMessage(error);
      chatPicker.value = false;
    } finally {
      if (current === revision) chatPickerLoading.value = false;
    }
  }

  async function continueArchivedChat(id: string, restoring = false): Promise<void> {
    if (chatSending.value || chatBusy.value || !role.value) return;
    const current = ++revision;
    chatPickerLoading.value = true;
    try {
      const thread = await getChat(id);
      if (current !== revision || (!restoring && !chatPicker.value)) return;
      clearActions();
      if (!restoring) chatInput.value = "";
      chatMessages.value = thread.messages;
      const last = thread.messages[thread.messages.length - 1];
      chatToolCalls.value = last?.tool_calls ?? [];
      chatId.value = thread.chat_id;
      chatPicker.value = false;
    } catch (error) {
      if (current !== revision) return;
      chatError.value = errorMessage(error);
      chatPicker.value = false;
    } finally {
      if (current === revision) chatPickerLoading.value = false;
    }
  }

  async function deleteCurrentChat(): Promise<void> {
    if (!chatId.value || chatSending.value || chatBusy.value) return;
    const current = ++revision;
    chatDeleting.value = true;
    try {
      await deleteChat(chatId.value);
      if (current !== revision) return;
      newChat();
    } catch (error) {
      if (current !== revision) return;
      chatError.value = errorMessage(error);
      chatDeleting.value = false;
      chatDeleteConfirm.value = false;
    }
  }

  async function restoreLastChat(): Promise<void> {
    if (!role.value || chatSending.value || chatBusy.value) return;
    const current = ++revision;
    chatRestored.value = true;
    try {
      const [newest] = await getChats();
      if (current === revision && newest) await continueArchivedChat(newest.chat_id, true);
    } catch (error) {
      if (current === revision) chatError.value = errorMessage(error);
    }
  }

  function ensureChatLoaded(): void {
    if (!chatRestored.value) void restoreLastChat();
  }

  return {
    chatMessages, chatInput, chatSending, chatError, chatToolCalls, chatOffer,
    chatId, chatArchive, chatPicker, chatPickerLoading, chatDeleteConfirm,
    chatReconciling, chatRestored, chatHelp, chatExamples, chatPreview, chatProgress,
    chatQuestion, chatNotice, chatBusy, chatIncludes, chatIncluding, canInclude,
    useChatExample, sendChatMessage, chatChoices, chooseAnswer, retryChat, cancelChat, confirmInclude,
    startChatReconcile, newChat, openChatPicker, continueArchivedChat,
    deleteCurrentChat, restoreLastChat, ensureChatLoaded, dispose,
  };
}
