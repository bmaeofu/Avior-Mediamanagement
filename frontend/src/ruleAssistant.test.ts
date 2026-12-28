import { afterEach, describe, expect, it, vi } from "vitest";
import { previewProposal, draftRule } from "./ruleAssistant";
import type { FilmRule } from "./config";

const rule: FilmRule = {
  id: "weekends", decision: "include", mode: "all", enabled: false,
  conditions: [{ field: "weekday", operator: "contains", value: "sat|sun" }],
};

afterEach(() => vi.unstubAllGlobals());

describe("film rule assistant", () => {
  it("tests an enabled copy against the EPG but leaves the draft disabled", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ rule }))
      .mockResolvedValueOnce(Response.json({ events: 15, rules: [{ index: 0, matches: 1, examples: ["Tatort"] }] }));
    vi.stubGlobal("fetch", fetch);
    const preview = await previewProposal("Include weekend films");
    expect(fetch.mock.calls.map(([url]) => url)).toEqual(["/api/rules/suggest", "/api/rules/preview"]);
    expect(JSON.parse(fetch.mock.calls[1][1].body).rules).toEqual([{ ...rule, enabled: true }]);
    expect(preview).toEqual({ rule, matches: 1, events: 15, examples: ["Tatort"] });
  });

  it("never offers a draft when the EPG check fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(Response.json({ rule }))
      .mockResolvedValueOnce(Response.json({ events: 10, rules: [{ index: 0, error: "Invalid rule" }] })));
    await expect(previewProposal("Weekend films")).rejects.toThrow("Invalid rule");
  });

  it("avoids collisions even with unsaved edits and never enables a new rule", () => {
    const current = [rule, { ...rule, id: "weekends-2" }];
    expect(draftRule({ ...rule, enabled: true }, current)).toEqual({ ...rule, id: "weekends-3" });
    expect(current.map(({ id }) => id)).toEqual(["weekends", "weekends-2"]);
  });
});
