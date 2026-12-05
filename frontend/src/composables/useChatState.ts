import { computed, ref, shallowRef } from "vue";
import { deleteChat, getChat, getChats, runChatReconcile, sendChat } from "../api";
import { t, tn } from "../i18n";
import type { ChatMessage, ChatOffer, ChatSummary, ChatToolCall } from "../types";
import { errorMessage } from "./formatters";

export interface UseChatStateDeps {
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

export function callResultSummary(call: ChatToolCall): string {
  const data = parsedResult(call);
  if (!data) return t("unreadable");
  const rows = Array.isArray(data.rows) ? data.rows.length : 0;
  const rowsOf = typeof data.rows_of === "number" ? data.rows_of : 0;
  const suffix = rows && rowsOf > rows ? t(", first {rows} of them", { rows }) : "";
  if (typeof data.total === "number") {
    const returned = typeof data.returned === "number" ? data.returned : null;
    if (returned !== null && returned < Number(data.total)) {
      return `${t("{returned} of {total} hits", { returned, total: data.total })}${suffix}`;
    }
    return `${tn(data.total, "{count} hit", "{count} hits")}${suffix}`;
  }
  if (typeof data.count === "number") return `${tn(data.count, "{count} hit", "{count} hits")}${suffix}`;
  if (typeof data.matches === "number") return `${tn(data.matches, "{count} hit", "{count} hits")}${suffix}`;
  return t("Result");
}

export function answerRecordings(message: ChatMessage): {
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
    // `rows` is the page; `newest_recorded`/`newest`/`oldest` are the ordered
    // views the trimmed result offers. All of them can carry a play link.
    const rows = ["rows", "newest_recorded", "newest", "oldest"].flatMap(
      (key) => {
        const value = data?.[key];
        return Array.isArray(value) ? value : [];
      },
    );
    for (const row of rows) {
      if (!row) continue;
      const entry = row as Record<string, unknown>;
      const links = Array.isArray(entry.play) ? (entry.play as { name: string; url: string }[]) : [];
      if (!links.length) continue;
      const key = links[0].url;
      if (entries.has(key)) continue;
      entries.set(key, {
        key,
        label: String(entry.episode || entry.title || entry.name || t("Recording")),
        number: typeof entry.number === "number" ? entry.number : null,
        play: links,
      });
    }
  }
  return [...entries.values()];
}

export function playLinks(
  call: ChatToolCall,
): { url: string; label: string; platform: string }[] {
  const data = parsedResult(call);
  const rows = ["rows", "newest_recorded", "newest", "oldest"].flatMap(
    (key) => {
      const value = data?.[key];
      return Array.isArray(value) ? value : [];
    },
  );
  const links: { url: string; label: string; platform: string }[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (!row) continue;
    const entry = row as Record<string, unknown>;
    const label = String(entry.episode || entry.title || entry.name || t("Play"));
    const targets = Array.isArray(entry.play) ? entry.play : [];
    for (const target of targets) {
      const item = target as Record<string, unknown>;
      if (typeof item.url === "string" && !seen.has(item.url)) {
        seen.add(item.url);
        links.push({ url: item.url, label, platform: String(item.name || "") });
      }
    }
  }
  return links;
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
  const chatSending = ref(false);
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
          content: result.reply || t("(empty reply)"),
          served_by: result.served_by,
          skipped: result.skipped,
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
          content: t("Run completed in {seconds} seconds.", {
            seconds: result?.took_seconds ?? "?",
          }),
        },
      ];
      void deps.refreshAll();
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

  async function restoreLastChat(): Promise<void> {
    try {
      const [newest] = await getChats();
      if (newest) await continueArchivedChat(newest.chat_id);
    } catch {
      // A missing archive is not an error worth showing; the tab stays empty.
    }
  }

  function ensureChatLoaded(): void {
    if (chatRestored.value) return;
    chatRestored.value = true;
    void restoreLastChat();
  }

  return {
    chatMessages,
    chatInput,
    chatSending,
    chatError,
    chatToolCalls,
    chatOffer,
    chatId,
    chatArchive,
    chatPicker,
    chatPickerLoading,
    chatDeleteConfirm,
    chatReconciling,
    chatRestored,
    chatHelp,
    chatExamples,
    useChatExample,
    sendChatMessage,
    parsedResult,
    callResultSummary,
    answerRecordings,
    playLinks,
    prettyResult,
    startChatReconcile,
    clearChat,
    newChat,
    openChatPicker,
    continueArchivedChat,
    deleteCurrentChat,
    restoreLastChat,
    ensureChatLoaded,
  };
}

export type ChatState = ReturnType<typeof useChatState>;
