import { describe, expect, it } from "vitest";
import { SORT_FIELD_LABELS } from "./composables/useLibraryState";
import { de } from "./i18n.de";
import { locale, setLocale, t, tn, tServer } from "./i18n";

const SOURCE_FILES = import.meta.glob(["./**/*.vue", "./**/*.ts"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

const placeholders = (text: string): string[] =>
  [...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();

/**
 * True cognates, brand names, and protocol/domain abbreviations that are
 * identical in English and German and therefore intentionally omitted from `de`.
 */
const COGNATE_ALLOWLIST = new Set([
  "Audio",
  "Auto",
  "Avior",
  "Avior Mediamanagement",
  "Chat",
  "Commit",
  "DE",
  "DESC",
  "DVBMS {state}",
  "Details",
  "EN",
  "EPG",
  "Episode",
  "Filter",
  "Genre",
  "HD",
  "Hex",
  "IMDb",
  "Info",
  "Kodi",
  "Log",
  "MARKS",
  "MPV",
  "NFO",
  "Name",
  "Nr.",
  "OIDC",
  "OK",
  "Operator",
  "Phase",
  "Plan",
  "Pool",
  "RECINFO",
  "RECINFO EX.",
  "Regex",
  "SD",
  "Scraper",
  "Spielfilm",
  "Start",
  "Status",
  "TMDB",
  "Timer",
  "URL",
  "VLC",
  "YAML",
  "ok",
]);

const GERMAN_ONLY_SOURCE_WORDS = [
  /\bFilmdatenbank\b/i,
  /\bPasswort\b/i,
  /\bBenutzername\b/i,
  /\bAnmeldung\b/i,
  /\bErgebnis\b/i,
  /\bTreffer\b/i,
  /\bAbspielen\b/i,
  /\bLauf abgeschlossen\b/i,
  /\bleere Antwort\b/i,
  /\bnicht lesbar\b/i,
];

function isScannedSource(relPath: string): boolean {
  if (relPath.startsWith("./i18n/")) return false;
  if (relPath === "./i18n.ts" || relPath === "./i18n.de.ts") return false;
  if (relPath.endsWith(".test.ts")) return false;
  return true;
}

function unescapeLiteral(raw: string, isVue: boolean): string {
  const unescaped = raw.replace(/\\(["'])/g, "$1").replace(/\\\\/g, "\\");
  return isVue ? unescaped.replace(/&quot;/g, '"') : unescaped;
}

function extractTranslationKeys(): string[] {
  const keys = new Set<string>();
  const tPattern = /\bt\(\s*(["'])((?:\\.|(?!\1).)+)\1/g;
  const tnPattern =
    /\btn\(\s*[^,]+,\s*(["'])((?:\\.|(?!\1).)+)\1\s*,\s*(["'])((?:\\.|(?!\3).)+)\3/g;

  for (const [relPath, source] of Object.entries(SOURCE_FILES)) {
    if (!isScannedSource(relPath)) continue;
    const isVue = relPath.endsWith(".vue");
    for (const match of source.matchAll(tPattern)) {
      keys.add(unescapeLiteral(match[2], isVue));
    }
    for (const match of source.matchAll(tnPattern)) {
      keys.add(unescapeLiteral(match[2], isVue));
      keys.add(unescapeLiteral(match[4], isVue));
    }
  }
  return [...keys].sort();
}

describe("sort field labels", () => {
  it("every sort-field column label has German text or is a cognate", () => {
    for (const label of Object.values(SORT_FIELD_LABELS)) {
      const covered = de[label] !== undefined || COGNATE_ALLOWLIST.has(label);
      expect(covered, `label without German text: ${label}`).toBe(true);
    }
  });
});

describe("translation", () => {
  it("falls back to the English source when no German text exists", () => {
    setLocale("de");
    expect(t("A string nobody translated yet")).toBe("A string nobody translated yet");
  });

  it("switches the same key between both languages", () => {
    setLocale("de");
    expect(t("Cancel")).toBe("Abbrechen");
    expect(t("Film database")).toBe("Filmdatenbank");
    setLocale("en");
    expect(t("Cancel")).toBe("Cancel");
    expect(t("Film database")).toBe("Film database");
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

  it("supports singular and plural forms in both languages via tn()", () => {
    setLocale("en");
    expect(tn(1, "{count} message", "{count} messages")).toBe("1 message");
    expect(tn(3, "{count} message", "{count} messages")).toBe("3 messages");
    setLocale("de");
    expect(tn(1, "{count} message", "{count} messages")).toBe("1 Nachricht");
    expect(tn(3, "{count} message", "{count} messages")).toBe("3 Nachrichten");
  });

  it("starts in the language the browser asks for", () => {
    expect(["en", "de"]).toContain(locale.value);
  });
});

describe("bidirectional tServer()", () => {
  it("translates English planner and API messages into German in de mode", () => {
    setLocale("de");
    expect(tServer("timer already scheduled; refresh by current EPG identity")).toBe(
      "Timer bereits eingeplant; Auffrischung über die aktuelle EPG-Identität",
    );
    expect(tServer("rule doku-keywords-generic matched fields: description")).toBe(
      "Regel doku-keywords-generic traf Felder: description",
    );
    expect(tServer("existing movie log contains 'Drop'")).toBe(
      "vorhandenes Film-Log enthält 'Drop'",
    );
    expect(tServer("an existing copy already matches at 1280x720")).toBe(
      "eine vorhandene Kopie passt bereits in 1280x720",
    );
    expect(tServer("Request failed (502)")).toBe("Anfrage fehlgeschlagen (502)");
    expect(tServer("something nobody knows")).toBe("something nobody knows");
    expect(tServer(null)).toBe("");
  });

  it("translates German backend auth, API, and log messages into English in en mode", () => {
    setLocale("en");
    expect(tServer("Anmeldung erforderlich")).toBe("Sign-in required");
    expect(tServer("Benutzername oder Passwort ist falsch")).toBe("Invalid username or password");
    expect(tServer("Admin-Token ist ungültig")).toBe("Invalid admin token");
    expect(tServer("Zu viele Fehlversuche; bitte später erneut versuchen")).toBe(
      "Too many failed attempts; please try again later",
    );
    expect(tServer("Kein Zugriff für diese Rolle")).toBe("Access denied for this role");
    expect(
      tServer("Die Anmeldung mit Passwort ist abgeschaltet; bitte über den Identitätsanbieter anmelden"),
    ).toBe("Password sign-in is disabled; please sign in through the identity provider");
    expect(tServer("Die Anmeldung mit Admin-Token ist nicht aktiviert")).toBe(
      "Admin token sign-in is not enabled",
    );
    expect(tServer("Das aktuelle Passwort ist falsch")).toBe("Current password is incorrect");
    expect(tServer("Dieses Konto wird über den Identitätsanbieter verwaltet")).toBe(
      "This account is managed by the identity provider",
    );
    expect(tServer("Eine Anmeldung mit Admin-Token hat kein lokales Passwort")).toBe(
      "An admin-token sign-in has no local password",
    );
    expect(tServer("Das Passwort ist abgelaufen oder noch das Startpasswort; bitte zuerst ändern")).toBe(
      "The password has expired or is still the initial password; please change it first",
    );
    expect(
      tServer("Das Passwort braucht mindestens 8 Zeichen, einen Buchstaben, eine Ziffer."),
    ).toBe("The password needs at least 8 characters, a letter, a digit.");
    expect(tServer("Filmdatenbank nicht erreichbar: connection refused")).toBe(
      "Film database unreachable: connection refused",
    );
    expect(tServer("Dienst gestartet")).toBe("Service started");
    expect(tServer("4 Wurzeln · 30 Sender")).toBe("4 roots · 30 channels");
    expect(tServer("timer already scheduled")).toBe("timer already scheduled");
    expect(tServer("something nobody knows")).toBe("something nobody knows");
    setLocale("de");
  });
});

describe("german dictionary integrity", () => {
  it("uses the same placeholders as the English source", () => {
    const mismatched = Object.entries(de)
      .filter(([source, translation]) => placeholders(source).join() !== placeholders(translation).join())
      .map(([source]) => source);

    expect(mismatched).toEqual([]);
  });

  it("never maps a text to itself", () => {
    expect(Object.entries(de).filter(([source, translation]) => source === translation)).toEqual([]);
  });

  it("covers every static t()/tn() key across frontend/src without German-only source keys", () => {
    const extracted = extractTranslationKeys();
    expect(extracted.length).toBeGreaterThan(100);

    const missing = extracted.filter((key) => !(key in de) && !COGNATE_ALLOWLIST.has(key));
    expect(missing).toEqual([]);

    const germanSourceLeaks = extracted.filter((key) =>
      GERMAN_ONLY_SOURCE_WORDS.some((pattern) => pattern.test(key)),
    );
    expect(germanSourceLeaks).toEqual([]);
  });
});
