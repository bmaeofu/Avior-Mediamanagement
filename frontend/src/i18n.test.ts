import { describe, expect, it } from "vitest";
import { de } from "./i18n.de";
import { locale, setLocale, t, tServer } from "./i18n";

const placeholders = (text: string): string[] =>
  [...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();

describe("translation", () => {
  it("falls back to the English source when no German text exists", () => {
    setLocale("de");
    expect(t("A string nobody translated yet")).toBe("A string nobody translated yet");
  });

  it("switches the same key between both languages", () => {
    setLocale("de");
    expect(t("Cancel")).toBe("Abbrechen");
    setLocale("en");
    expect(t("Cancel")).toBe("Cancel");
    setLocale("de");
  });

  it("keeps the English text unchanged in the English locale", () => {
    setLocale("en");
    expect(t("{count} files", { count: 12 })).toBe("12 files");
  });

  it("fills the placeholders of the translated text", () => {
    setLocale("de");
    expect(t("{count} files", { count: 12 })).toBe("12 Dateien");
    expect(t("Page {page} of {pages}", { page: 2, pages: 9 })).toBe("Seite 2 von 9");
  });

  it("keeps placeholders that have no value", () => {
    setLocale("de");
    expect(t("{count} to add,")).toBe("{count} hinzuzufügen,");
  });

  it("translates server vocabulary and leaves unknown text alone", () => {
    setLocale("de");
    expect(tServer("timer already scheduled; refresh by current EPG identity")).toBe(
      "Timer bereits eingeplant; Auffrischung über die aktuelle EPG-Identität",
    );
    expect(tServer("rule doku-keywords-generic matched fields: description")).toBe(
      "Regel doku-keywords-generic traf Felder: description",
    );
    expect(tServer("something nobody knows")).toBe("something nobody knows");
    expect(tServer(null)).toBe("");
    setLocale("en");
    expect(tServer("timer already scheduled")).toBe("timer already scheduled");
    setLocale("de");
  });

  it("starts in the language the browser asks for", () => {
    expect(["en", "de"]).toContain(locale.value);
  });
});

describe("german dictionary", () => {
  it("uses the same placeholders as the English source", () => {
    const mismatched = Object.entries(de)
      .filter(([source, translation]) => placeholders(source).join() !== placeholders(translation).join())
      .map(([source]) => source);

    expect(mismatched).toEqual([]);
  });

  it("never maps a text to itself", () => {
    expect(Object.entries(de).filter(([source, translation]) => source === translation)).toEqual([]);
  });
});
