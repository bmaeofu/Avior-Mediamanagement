import { afterEach, describe, expect, it, vi } from "vitest";
import { saveConfig } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("timer service API", () => {
  it("surfaces backend config validation errors to the editor", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "invalid media search path" }), {
        status: 422,
        headers: { "content-type": "application/json" },
      }),
    ));

    await expect(saveConfig("server: {}\n")).rejects.toThrow("invalid media search path");
  });
});
