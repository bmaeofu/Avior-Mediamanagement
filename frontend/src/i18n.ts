import { ref } from "vue";
import { de } from "./i18n.de";

export type Locale = "en" | "de";

export const LOCALES: { value: Locale; label: string; short: string }[] = [
  { value: "en", label: "English", short: "EN" },
  { value: "de", label: "Deutsch", short: "DE" },
];

const STORAGE_KEY = "avior-mediamanagement-locale";

function storedLocale(): Locale | null {
  if (typeof localStorage === "undefined") return null;
  const stored = localStorage.getItem(STORAGE_KEY);
  return stored === "de" || stored === "en" ? stored : null;
}

function browserLocale(): Locale {
  const stored = storedLocale();
  if (stored) return stored;
  const language = typeof navigator === "undefined" ? "en" : navigator.language || "en";
  return language.toLowerCase().startsWith("de") ? "de" : "en";
}

export const locale = ref<Locale>(browserLocale());

function applyDocumentLanguage(): void {
  if (typeof document !== "undefined") document.documentElement.lang = locale.value;
}

applyDocumentLanguage();

export function setLocale(next: Locale): void {
  locale.value = next;
  if (typeof localStorage !== "undefined") localStorage.setItem(STORAGE_KEY, next);
  applyDocumentLanguage();
}

/**
 * The English text is the key: a missing German entry falls back to it, so a new
 * string can never render empty.
 */
export function t(text: string, params?: Record<string, string | number>): string {
  const template = locale.value === "de" ? de[text] ?? text : text;
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match: string, key: string) => {
    const value = params[key];
    return value === undefined ? match : String(value);
  });
}

/**
 * Server text: the reason, action and outcome strings the service writes are
 * English sentences. They are translated here, because the backend cannot know
 * the locale of a client. Unknown text passes through unchanged.
 */
export function tServer(text: string | null | undefined): string {
  if (!text) return "";
  if (locale.value !== "de") return text;
  const exact = de[text];
  if (exact) return exact;
  return text
    .replace(/^rule (.+?) matched fields: (.+)$/, "Regel $1 traf Felder: $2")
    .replace(/^LLM uncertain \((.+?)\): (.+)$/, "LLM unsicher ($1): $2")
    .replace(/^LLM(.*?) \((.+?)\) using (.+?): (.+)$/, "LLM$1 ($2) über $3: $4")
    .replace(/^same multi-part broadcast as (.+?), which a rule included$/, "gleiche Mehrteiler-Sendung wie $1, die eine Regel aufgenommen hat");
}
