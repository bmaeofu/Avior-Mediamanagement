import { ref } from "vue";
import { request } from "../api";
import { t } from "../i18n";
import type {
  LibraryPreset, MediathekPreset, OverviewPreset, PlanningPreset, SeriesPreset, TimersPreset,
} from "../queryJump";
import { errorMessage } from "./formatters";

export interface SearchPresets {
  overview: OverviewPreset;
  library: LibraryPreset;
  series: SeriesPreset;
  planning: PlanningPreset;
  timers: TimersPreset;
  mediathek: MediathekPreset;
  "movie-db": Record<string, string>;
}

// The server sends only recognized criteria. Replace previous filters, rather
// than silently intersecting a new search with a previous one.
const mediaDefaults = {
  query: "", from: "", to: "", genre: null, minMinutes: "", maxMinutes: "",
  yearFrom: "", yearTo: "", minRating: "", maxRating: "", minOwnRating: "",
  maxOwnRating: "", minTmdbRating: "", maxTmdbRating: "", sortDescending: false,
};
const defaults: SearchPresets = {
  overview: { ...mediaDefaults, sortField: "name" },
  library: {
    ...mediaDefaults, contentGenre: null, programType: null, resolution: null,
    audio: null, logStatus: null, markStatus: null, sortField: null,
  },
  series: {
    query: "", minEpisodes: "", maxEpisodes: "", minSeasons: "", maxSeasons: "",
    sortField: "name", sortDescending: false,
  },
  planning: {
    title: "", channel: null, from: "", to: "", type: "all", ruleAction: "all", timerPlan: "all",
  },
  timers: { title: "", channel: null, from: "", to: "", type: "all" },
  mediathek: {
    query: "", channel: null, topic: null, genre: null, type: null, from: "", to: "",
    minMinutes: "", maxMinutes: "", minRating: "", maxRating: "", future: false,
    sortField: "recorded", sortDescending: true,
  },
  "movie-db": {},
};

export function useAiSearch<V extends keyof SearchPresets>(
  view: V,
  apply: (preset: SearchPresets[V]) => void,
) {
  const busy = ref(false);
  const error = ref("");
  const unsupported = ref<string[]>([]);
  let current: AbortController | undefined;

  function cancel(): void {
    current?.abort();
    current = undefined;
    busy.value = false;
  }

  async function submit(input: string): Promise<void> {
    const text = input.trim();
    if (!text || busy.value) return;
    const controller = new AbortController();
    current = controller;
    busy.value = true;
    error.value = "";
    unsupported.value = [];
    try {
      const result = await request<{ filters: Partial<SearchPresets[V]>; unsupported: string[] }>(
        "/api/ai/search",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ view, text }),
          signal: controller.signal,
        },
      );
      if (controller.signal.aborted) return;
      unsupported.value = result.unsupported;
      if (Object.keys(result.filters).length) {
        apply({ ...defaults[view], ...result.filters });
      } else if (!result.unsupported.length) {
        error.value = t("No filters recognized. Try a more specific search.");
      }
    } catch (cause) {
      if (!controller.signal.aborted) error.value = errorMessage(cause);
    } finally {
      if (current === controller) {
        current = undefined;
        busy.value = false;
      }
    }
  }

  return { busy, error, unsupported, submit, cancel };
}
