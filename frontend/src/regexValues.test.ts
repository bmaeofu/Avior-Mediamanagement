import { describe, expect, it } from "vitest";
import {
  escapeRegex,
  joinRegexAlternatives,
  literalAlternative,
  regexAlternatives,
  regexError,
} from "./regexValues";

describe("regex alternatives", () => {
  it("splits a wrapped alternation into its branches", () => {
    expect(regexAlternatives("(?:doku|reportage|artenvielfalt)")).toEqual([
      "doku",
      "reportage",
      "artenvielfalt",
    ]);
  });

  it("splits an unwrapped alternation", () => {
    expect(regexAlternatives("die bergretter|tatort")).toEqual(["die bergretter", "tatort"]);
  });

  it("keeps nested groups and escaped pipes as one branch", () => {
    expect(regexAlternatives("(?:musik|(?:jazz|blues)|a\\|b)")).toEqual([
      "musik",
      "(?:jazz|blues)",
      "a\\|b",
    ]);
  });

  it("keeps a character class with a pipe inside", () => {
    expect(regexAlternatives("(?:[a|b]ach|chor)")).toEqual(["[a|b]ach", "chor"]);
  });

  it("refuses a pattern that is not a plain list", () => {
    expect(regexAlternatives("^In aller Freundschaft\\s*\\(")).toBeNull();
    expect(regexAlternatives("(?:a|b")).toBeNull();
    expect(regexAlternatives("(?:a||b)")).toBeNull();
  });

  it("joins back, dropping empty entries and keeping branches verbatim", () => {
    expect(joinRegexAlternatives(["doku", " reportage ", ""])).toBe("(?:doku| reportage )");
    expect(joinRegexAlternatives([])).toBe("");
  });

  it("keeps a branch ending in an escaped space", () => {
    expect(regexAlternatives("(?:foo\\ |bar)")).toEqual(["foo\\ ", "bar"]);
  });

  it("offers no list for a single branch", () => {
    expect(regexAlternatives("doku")).toBeNull();
    expect(regexAlternatives("(?:doku)")).toBeNull();
  });

  it("escapes a literal and offers the optional boundaries", () => {
    expect(escapeRegex("Küchen der Welt (1/2)")).toBe("Küchen der Welt \\(1/2\\)");
    expect(literalAlternative("wunder", true, true)).toBe("\\bwunder\\w*");
    expect(literalAlternative("wunder", false, false)).toBe("wunder");
  });

  it("reports a broken pattern", () => {
    expect(regexError("(?:a|b)")).toBeNull();
    expect(regexError("(?:a|b")).not.toBeNull();
  });
});
