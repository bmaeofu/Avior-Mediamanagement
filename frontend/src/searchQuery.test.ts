import { describe, expect, it } from "vitest";

import { matchesQuery, parseQuery } from "./searchQuery";

describe("search syntax", () => {
  it("requires every term, the way Everything does", () => {
    expect(matchesQuery("Wilsberg - Minus 196°", "wilsberg minus")).toBe(true);
    expect(matchesQuery("Wilsberg - Minus 196°", "wilsberg schutzengel")).toBe(false);
  });

  it("reads | as an alternation and ! as an exclusion", () => {
    expect(matchesQuery("Tatort: Das Nest", "tatort|wilsberg")).toBe(true);
    expect(matchesQuery("Wilsberg - Minus 196°", "!wilsberg")).toBe(false);
    expect(matchesQuery("Tatort: Das Nest", "!wilsberg")).toBe(true);
  });

  it("keeps a quoted phrase in one piece", () => {
    expect(matchesQuery("In aller Freundschaft (334) - Umwege", '"in aller freund"')).toBe(true);
    expect(matchesQuery("In aller Freundschaft (334) - Umwege", '"freund aller"')).toBe(false);
  });

  it("ignores case and surrounding blanks", () => {
    expect(matchesQuery("Wilsberg", "  WILSBERG  ")).toBe(true);
  });

  it("parses nothing out of an empty query, which matches everything", () => {
    expect(parseQuery("   ")).toEqual([]);
    expect(matchesQuery("irgendwas", "")).toBe(true);
  });

  it("treats a lone ! as no term rather than as a match", () => {
    expect(matchesQuery("irgendwas", "!")).toBe(true);
  });
});
