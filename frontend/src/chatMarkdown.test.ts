import { describe, expect, it } from "vitest";
import { cellSortValue, parseBlocks, parseInline } from "./chatMarkdown";

describe("chat Markdown", () => {
  it("splits an answer into paragraphs, lists and tables", () => {
    const blocks = parseBlocks(
      "Es fehlen **drei**:\n\n- A\n  - B\n2. C\n\n| Folge | Sender |\n|---|---|\n| 12 | a\\|b |\nEnde",
    );
    expect(blocks).toEqual([
      { type: "paragraph", text: "Es fehlen **drei**:" },
      {
        type: "list",
        items: [
          { depth: 0, number: null, text: "A" },
          { depth: 1, number: null, text: "B" },
          { depth: 0, number: 2, text: "C" },
        ],
      },
      { type: "table", header: ["Folge", "Sender"], rows: [["12", "a|b"]] },
      { type: "paragraph", text: "Ende" },
    ]);
  });

  it("keeps unfinished markers, file names and unsafe links as text", () => {
    expect(parseInline("ein **halber")).toEqual([{ type: "text", text: "ein **halber" }]);
    expect(parseInline("a_b_c 2 * 3 * 4")).toEqual([{ type: "text", text: "a_b_c 2 * 3 * 4" }]);
    expect(parseInline("[x](javascript:alert)")).toEqual([
      { type: "text", text: "[x](javascript:alert)" },
    ]);
    expect(parseInline("`a*b*` *kursiv*").map((part) => part.type)).toEqual(["code", "text", "em"]);
  });

  it("sorts numbers numerically", () => {
    expect(["12", "**7,5**", "1.234", "S01"].map(cellSortValue)).toEqual([12, 7.5, 1234, "S01"]);
  });
});
