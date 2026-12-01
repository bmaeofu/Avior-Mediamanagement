import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const STORAGE_KEY = "avior-theme";

function readStoredPreference(): ThemePreference {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored === "light" || stored === "dark") {
      return stored;
    }
  } catch {
    // Ignore storage errors in restricted environments.
  }
  return "system";
}

function detectSystemTheme(): ResolvedTheme {
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  return "light";
}

function applyDomTheme(mode: ResolvedTheme) {
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = mode;
  }
}

// Shared singleton state so App.vue, AppTopbar.vue, and any other consumers stay in sync.
const preference = ref<ThemePreference>(readStoredPreference());
const systemTheme = ref<ResolvedTheme>(detectSystemTheme());
const resolvedTheme = computed<ResolvedTheme>(() =>
  preference.value === "system" ? systemTheme.value : preference.value,
);

let mediaQuery: MediaQueryList | null = null;
let mountCount = 0;

function onSystemChange(event: MediaQueryListEvent) {
  systemTheme.value = event.matches ? "dark" : "light";
}

watch(
  resolvedTheme,
  (mode) => {
    applyDomTheme(mode);
  },
  { immediate: true },
);

function setPreference(next: ThemePreference) {
  preference.value = next;
  try {
    if (next === "system") {
      localStorage.removeItem(STORAGE_KEY);
    } else {
      localStorage.setItem(STORAGE_KEY, next);
    }
  } catch {
    // Ignore storage errors in restricted environments.
  }
}

export function useTheme() {
  onMounted(() => {
    mountCount += 1;
    if (mountCount === 1 && typeof window !== "undefined" && typeof window.matchMedia === "function") {
      mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
      systemTheme.value = mediaQuery.matches ? "dark" : "light";
      mediaQuery.addEventListener("change", onSystemChange);
    }
    applyDomTheme(resolvedTheme.value);
  });

  onBeforeUnmount(() => {
    mountCount = Math.max(0, mountCount - 1);
    if (mountCount === 0 && mediaQuery) {
      mediaQuery.removeEventListener("change", onSystemChange);
      mediaQuery = null;
    }
  });

  return {
    preference,
    resolvedTheme,
    setPreference,
  };
}
