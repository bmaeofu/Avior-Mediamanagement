import { afterEach, describe, expect, it, vi } from "vitest";
import { sendChat } from "./api";
import type { ChatEvent } from "./types";

describe("interactive chat transport", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends just the new question and decodes split UTF-8 events", async () => {
    const events: ChatEvent[] = [];
    const bytes = new TextEncoder().encode(
      '\n{"type":"delta","text":"Grüße"}\n{"type":"done","result":{"reply":"Grüße"}}\n',
    );
    const fetch = vi.fn(async (_url: string, _options: RequestInit) => new Response(new ReadableStream({
      start(controller) {
        for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
        controller.close();
      },
    }), { headers: { "content-type": "application/x-ndjson" } }));
    vi.stubGlobal("fetch", fetch);
    const answer = await sendChat([
      { role: "assistant", content: "Old answer" },
      { role: "user", content: "Frage" },
    ], "thread", (event) => events.push(event));
    expect(JSON.parse(String(fetch.mock.calls[0][1].body))).toEqual({
      messages: [{ role: "user", content: "Frage" }], chat_id: "thread",
    });
    expect(events[0]).toEqual({ type: "delta", text: "Grüße" });
    expect(answer.reply).toBe("Grüße");
  });

  it("does not present a broken stream as a complete answer", async () => {
    vi.stubGlobal("fetch", async () => new Response('{"type":"delta","text":"partial"}\n'));
    await expect(sendChat([{ role: "user", content: "Hallo" }], null, () => {})).rejects.toThrow();
  });
});
