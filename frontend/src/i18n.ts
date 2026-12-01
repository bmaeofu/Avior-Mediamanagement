import { ref } from "vue";
import { de } from "./i18n/locales/de";
import { translateServerMessage } from "./i18n/locales/server";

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
 * Locale-aware plural helper: picks `singular` when `count === 1`, `plural`
 * otherwise, and interpolates `{count}` along with any extra params.
 */
export function tn(
  count: number,
  singular: string,
  plural: string,
  params?: Record<string, string | number>,
): string {
  return t(count === 1 ? singular : plural, { count, ...params });
}

/**
 * Translates backend-originated messages bidirectionally into the active locale:
 * German auth/API errors translate to English in `en` mode, and English planner
 * reasons or API errors translate to German in `de` mode. Unknown text passes
 * through unchanged.
 */
export function tServer(text: string | null | undefined): string {
  return translateServerMessage(text, locale.value, de);
}

export { de };
export { serverDeFromEn, serverEnFromDe } from "./i18n/locales/server";
