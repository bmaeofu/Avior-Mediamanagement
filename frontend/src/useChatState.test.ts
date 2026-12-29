import { ref } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import type { SessionUser } from "./auth";
import { callResultSummary, useChatState } from "./composables/useChatState";
import type { ChatResponse, ChatThread, ChatToolCall, StatusResponse } from "./types";

vi.mock("./api", () => ({
  sendChat: vi.fn(), getChats: vi.fn(), getChat: vi.fn(), deleteChat: vi.fn(),
  includeBroadcasts: vi.fn(), runChatReconcile: vi.fn(),
}));

const answer: ChatResponse = { chat_id: "one", reply: "Final", tool_calls: [], reconcile_offer: null };
const thread: ChatThread = {
  chat_id: "one", title: "First", created_at: "", updated_at: "",
  messages: [{ role: "user", content: "Previous", tool_calls: [] }],
};
const proposal = { key: "epg-1", label: "Wilsberg, 20:15" };
const include: ChatToolCall = {
  name: "include_broadcast", arguments: {}, ok: true,
  result: JSON.stringify({ included: false, proposal }),
};

function setup(role: SessionUser["role"] = "admin") {
  const session = ref<SessionUser | null>({ username: "a", role, must_change_password: false });
  const refreshAll = vi.fn(async () => {});
  return { session, refreshAll, chat: useChatState({ session, refreshAll }) };
}

beforeEach(() => {
  vi.resetAllMocks();
});

describe("interactive chat", () => {
  it("sends a clarification once in its archived conversation without losing a draft", async () => {
    const { chat } = setup();
    const options = ["Nach Aufnahme", "Nach Erstausstrahlung"];
    vi.mocked(api.getChat).mockResolvedValue({
      ...thread, messages: [...thread.messages, {
        role: "assistant", content: "Wie sortieren?",
        tool_calls: [{ name: "ask_clarification", ok: true, arguments: { options } }],
      }],
    });
    vi.mocked(api.sendChat).mockResolvedValue(answer);
    await chat.continueArchivedChat("one", true);
    expect(chat.chatChoices.value).toEqual(options);
    chat.chatInput.value = "Draft";
    await Promise.all([chat.chooseAnswer(options[1]), chat.chooseAnswer(options[0])]);
    expect(api.sendChat).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.sendChat).mock.calls[0].slice(0, 2)).toEqual([
      [{ role: "user", content: options[1] }], "one",
    ]);
    expect(chat.chatInput.value).toBe("Draft");
    expect(chat.chatChoices.value).toEqual([]);
  });

  it("streams a preview, commits the checked answer only, and sends just the next question", async () => {
    const { chat } = setup();
    vi.mocked(api.sendChat).mockResolvedValue(answer);
    chat.chatInput.value = "First";
    const pending = chat.sendChatMessage();
    const emit = vi.mocked(api.sendChat).mock.calls[0][2]!;
    emit({ type: "progress", stage: "tool", tool: "query" });
    expect(chat.chatProgress.value).toContain("query");
    emit({ type: "delta", text: "Pre" });
    emit({ type: "delta", text: "view" });
    expect(chat.chatPreview.value).toBe("Preview");
    await pending;
    expect(chat.chatMessages.value.map(m => m.content)).toEqual(["First", "Final"]);
    chat.chatInput.value = "Second";
    await chat.sendChatMessage();
    expect(vi.mocked(api.sendChat).mock.calls[1].slice(0, 2)).toEqual([[{ role: "user", content: "Second" }], "one"]);
  });

  it("aborts a turn and discards late events and completion even during retry", async () => {
    const { chat } = setup();
    vi.mocked(api.sendChat).mockResolvedValueOnce(answer).mockResolvedValueOnce({ ...answer, reply: "Fresh" });
    chat.chatInput.value = "Question";
    const stale = chat.sendChatMessage();
    const [, , emit, signal] = vi.mocked(api.sendChat).mock.calls[0];
    chat.cancelChat();
    expect(signal?.aborted).toBe(true);
    const current = chat.retryChat();
    emit!({ type: "delta", text: "Late" });
    expect(chat.chatPreview.value).toBe("");
    await Promise.all([stale, current]);
    expect(chat.chatMessages.value.map(m => m.content)).toEqual(["Question", "Fresh"]);
  });

  it("retries a failed turn without overwriting a new draft or shifting archived indexes", async () => {
    const { chat } = setup();
    vi.mocked(api.sendChat).mockRejectedValueOnce(new Error("Offline")).mockResolvedValueOnce(answer);
    chat.chatInput.value = "Question";
    const first = chat.sendChatMessage();
    chat.chatInput.value = "Draft";
    await first;
    expect(chat.chatError.value).toContain("Offline");
    await chat.retryChat();
    expect(chat.chatInput.value).toBe("Draft");
    expect(chat.chatMessages.value.map(m => m.content)).toEqual(["Question", "Final"]);
  });

  it("invalidates an outstanding restore on username change and clears state on role change", async () => {
    const { chat, session } = setup();
    vi.mocked(api.getChats).mockResolvedValue([{ ...thread, messages: 1 }]);
    vi.mocked(api.getChat).mockResolvedValue(thread);
    const stale = chat.restoreLastChat();
    await Promise.resolve();
    session.value!.username = "b";
    await stale;
    expect(chat.chatId.value).toBeNull();
    await chat.restoreLastChat();
    expect(chat.chatId.value).toBe("one");
    await chat.openChatPicker();
    chat.chatInput.value = "Private draft";
    session.value!.role = "user_ro";
    expect(chat.chatArchive.value).toEqual([]);
    expect(chat.chatMessages.value).toEqual([]);
    expect(chat.chatInput.value).toBe("");
    expect(chat.chatPicker.value).toBe(false);
    expect(chat.chatRestored.value).toBe(false);
  });

  it("does not replace a newly started turn with the previous archive", async () => {
    const { chat } = setup();
    vi.mocked(api.getChats).mockResolvedValue([{ ...thread, messages: 1 }]);
    vi.mocked(api.getChat).mockResolvedValue(thread);
    vi.mocked(api.sendChat).mockResolvedValue({ ...answer, chat_id: "fresh" });
    const restore = chat.restoreLastChat();
    chat.chatInput.value = "New";
    await Promise.all([restore, chat.sendChatMessage()]);
    expect(chat.chatId.value).toBe("fresh");
    expect(chat.chatMessages.value[0].content).toBe("New");
  });

  it.each(["admin", "user_ti", "user_ro"] as const)("requires explicit permitted actions for %s", async role => {
    const { chat } = setup(role);
    vi.mocked(api.sendChat).mockResolvedValue({ ...answer, tool_calls: [include], reconcile_offer: {} });
    vi.mocked(api.runChatReconcile).mockResolvedValue({ took_seconds: 2 });
    vi.mocked(api.includeBroadcasts).mockResolvedValue({ added: 1, status: {} as StatusResponse });
    chat.chatInput.value = "Record this";
    await chat.sendChatMessage();
    expect(api.includeBroadcasts).not.toHaveBeenCalled();
    expect(api.runChatReconcile).not.toHaveBeenCalled();
    await chat.confirmInclude(proposal.key);
    await chat.startChatReconcile();
    expect(api.includeBroadcasts).toHaveBeenCalledTimes(role === "user_ro" ? 0 : 1);
    if (role !== "user_ro") expect(api.includeBroadcasts).toHaveBeenCalledWith([proposal]);
    expect(api.runChatReconcile).toHaveBeenCalledTimes(role === "admin" ? 1 : 0);
    expect(chat.chatMessages.value.map(m => m.content)).toEqual(["Record this", "Final"]);
  });

  it("aborts on logout and rejects a late answer with action proposals", async () => {
    const { chat, session } = setup();
    vi.mocked(api.sendChat).mockResolvedValue({ ...answer, tool_calls: [include], reconcile_offer: {} });
    chat.chatInput.value = "Private";
    const pending = chat.sendChatMessage();
    session.value = null;
    await pending;
    expect(vi.mocked(api.sendChat).mock.calls[0][3]?.aborted).toBe(true);
    expect(chat.chatMessages.value).toEqual([]);
    expect(chat.chatIncludes.value).toEqual([]);
    expect(chat.chatOffer.value).toBeNull();
    expect(chat.chatQuestion.value).toBe("");
  });

  it("accepts only live successful proposals and ignores duplicate approvals", async () => {
    const { chat } = setup();
    vi.mocked(api.sendChat).mockResolvedValueOnce({
      ...answer, tool_calls: [{ ...include, ok: false }, { ...include, name: "query" }],
    }).mockResolvedValueOnce({ ...answer, tool_calls: [include] });
    chat.chatInput.value = "First";
    await chat.sendChatMessage();
    await chat.confirmInclude(proposal.key);
    expect(api.includeBroadcasts).not.toHaveBeenCalled();
    chat.chatInput.value = "Second";
    await chat.sendChatMessage();
    vi.mocked(api.includeBroadcasts).mockResolvedValue({ added: 1, status: {} as StatusResponse });
    await Promise.all([chat.confirmInclude(proposal.key), chat.confirmInclude(proposal.key)]);
    await chat.confirmInclude(proposal.key);
    expect(api.includeBroadcasts).toHaveBeenCalledTimes(1);
  });

  it("distinguishes a lower bound from an exact total", () => {
    const summary = (total_exact: boolean) => callResultSummary({ ...include, result: JSON.stringify({ total: 427, returned: 30, total_exact }) });
    expect(summary(false)).toContain("427");
    expect(summary(false)).toContain("30");
    expect(summary(false)).not.toBe(summary(true));
  });
});

