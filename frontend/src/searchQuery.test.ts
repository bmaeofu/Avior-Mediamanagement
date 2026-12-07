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


  it("matches umlauts written as their ASCII variants", () => {
    expect(matchesQuery("Süßer", "susser")).toBe(true);
    expect(matchesQuery("Straße", "strasse")).toBe(true);
    expect(matchesQuery("München", "muenchen")).toBe(true);
    expect(matchesQuery("Muenchen", "münchen")).toBe(true);
    expect(matchesQuery("Süßer - Film", "süßer*")).toBe(true);
  });

  it("matches wildcards against the whole name like Everything", () => {
    expect(matchesQuery("Zebra - Episode", "Z*")).toBe(true);
    expect(matchesQuery("Der Zebra - Episode", "Z*")).toBe(false);
    expect(matchesQuery("Der Zebra - Episode", "*Zebra*")).toBe(true);
    expect(matchesQuery("Zebra - Episode", "?ebra*")).toBe(true);
    expect(matchesQuery("Zebra - Episode", "?ebra")).toBe(false);
  });

  it("allows whitespace around the Everything OR operator", () => {
    expect(matchesQuery("Wilsberg", "Tatort | Wilsberg")).toBe(true);
    expect(matchesQuery("In aller Freundschaft", "Tatort | Wilsberg")).toBe(false);
  });

  it("ignores search fields unavailable to timer lists", () => {
    expect(matchesQuery("Wilsberg", "Wilsberg path:transcoded")).toBe(true);
    expect(matchesQuery("Wilsberg", "path:transcoded")).toBe(true);
    expect(matchesQuery("Wilsberg", "Wilsberg *.mp4")).toBe(true);
    expect(matchesQuery("Wilsberg", "series:yes")).toBe(true);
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
