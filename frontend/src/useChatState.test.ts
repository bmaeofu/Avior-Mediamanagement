import { describe, expect, it } from "vitest";
import { answerRecordings, playLinks } from "./composables/useChatState";
import type { ChatMessage, ChatToolCall } from "./types";

const call: ChatToolCall = {
  name: "series_episodes",
  ok: true,
  arguments: { name: "SOKO 5113" },
  result: JSON.stringify({
    series: "SOKO 5113",
    library_count: 2,
    rows: [
      { title: "Betrogen", play: [{ name: "desktop", url: "dvbplay://betrogen" }] },
    ],
    newest_recorded: [
      { title: "Der Neue", play: [{ name: "desktop", url: "dvbplay://neue" }] },
      { title: "Betrogen", play: [{ name: "desktop", url: "dvbplay://betrogen" }] },
    ],
  }),
};

const message: ChatMessage = { role: "assistant", content: "", tool_calls: [call] };

describe("the answer's recording list", () => {
  it("includes the recorded-date rows and removes duplicate links", () => {
    expect(answerRecordings(message).map((entry) => entry.label)).toEqual([
      "Betrogen",
      "Der Neue",
    ]);
    expect(playLinks(call).map((link) => link.url)).toEqual([
      "dvbplay://betrogen",
      "dvbplay://neue",
    ]);
  });
});
