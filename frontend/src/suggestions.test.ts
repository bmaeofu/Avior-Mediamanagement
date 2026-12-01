import { describe, expect, it } from "vitest";
import { matchingSuggestions } from "./suggestions";

describe("matchingSuggestions", () => {
  it("finds a title behind the alphabet head of a long list", () => {
    const values = [...Array.from({ length: 5000 }, (_, index) => `Alpha ${index}`), "Watzmann ermittelt (20)"];

    expect(matchingSuggestions(values, "watz")).toEqual(["Watzmann ermittelt (20)"]);
  });

  it("offers nothing while the field is empty", () => {
    expect(matchingSuggestions(["Alles gelogen", "Watzmann ermittelt"], "")).toEqual([]);
    expect(matchingSuggestions(["Alles gelogen"], "   ")).toEqual([]);
  });

  it("matches case-insensitively and keeps the order of the list", () => {
    const values = ["Watzmann ermittelt (20)", "Watzmann ermittelt (18)", "Alles gelogen"];

    expect(matchingSuggestions(values, "WATZMANN")).toEqual([
      "Watzmann ermittelt (20)",
      "Watzmann ermittelt (18)",
    ]);
  });

  it("caps the menu so a short fragment does not build a wall of rows", () => {
    const values = Array.from({ length: 200 }, (_, index) => `Watzmann ${index}`);

    expect(matchingSuggestions(values, "watzmann", 50)).toHaveLength(50);
  });

  it("treats regular expression characters as text", () => {
    expect(matchingSuggestions(["[5.1] Stereo", "5.1 Surround"], "5.1")).toEqual([
      "[5.1] Stereo",
      "5.1 Surround",
    ]);
  });
});
