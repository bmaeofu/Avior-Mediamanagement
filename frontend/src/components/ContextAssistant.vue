<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { request } from "../api";
import { locale, t } from "../i18n";
import type { EpgEvent, SeriesRatingSuggestion } from "../types";
import { RowActionBtn } from "./ui";

type Kind = "decision" | "nfo" | "log" | "series" | "recommendations";
interface Result {
  text?: string;
  groups?: { area: string; level: string; occurrences: number }[];
  suggestions?: SeriesRatingSuggestion[];
  picks?: { id: number; title: string; year: number | null; genre: string }[];
  empty?: "ratings" | "library" | "candidates" | "evidence";
}

const props = defineProps<{
  kind: Kind;
  recordKey?: string;
  event?: EpgEvent;
  logPage?: { ids: number[]; level: string | null; area: string | null; since: string; until: string; offset: number };
}>();
const emit = defineEmits<{
  suggestions: [rows: SeriesRatingSuggestion[]];
  search: [title: string];
}>();
const labels = computed(() => ({
  decision: t("Explain decision"),
  nfo: t("Explain NFO check"),
  log: t("Group log entries"),
  series: t("Suggest IMDb titles"),
  recommendations: t("Personal recommendations"),
}));
const notice = computed(() => ({
  decision: t("Send the rule and timer reasons for this airing to the configured AI."),
  nfo: t("Send years, running times and scores to the configured AI. File contents stay local."),
  log: t("Send counts by severity and area for the visible entries to the configured AI. No log messages are sent."),
  series: t("Send the series name, genre, years and sample episodes to the configured AI. Review the search results before storing a rating."),
  recommendations: t("Send a sample of your ratings and unrated library titles to the configured AI. Seen and declined titles are excluded from suggestions."),
}));
const disabled = computed(() => {
  if (props.kind === "log") return !props.logPage?.ids.length;
  if (props.kind === "decision") return !props.event;
  return props.kind !== "recommendations" && !props.recordKey;
});
const open = ref(false);
const loading = ref(false);
const failed = ref(false);
const result = ref<Result>();
let controller: AbortController | undefined;

function clear() {
  controller?.abort();
  controller = undefined;
  result.value = undefined;
  failed.value = false;
  loading.value = false;
}
watch(open, (active) => { if (!active) clear(); });
watch(() => JSON.stringify([props.recordKey, props.event?.channel_id, props.event?.start,
  props.event?.event_id, props.event?.pdc, props.logPage]), () => { open.value = false; });
onBeforeUnmount(clear);

async function ask() {
  const active = new AbortController();
  controller = active;
  loading.value = true;
  failed.value = false;
  const event = props.event;
  try {
    const response = await request<Result>("/api/ai/assist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: active.signal,
      body: JSON.stringify({
        kind: props.kind, language: locale.value, key: props.recordKey, log: props.logPage,
        event: event && { channel_id: event.channel_id, event_id: event.event_id, pdc: event.pdc, start: event.start },
      }),
    });
    if (active.signal.aborted) return;
    if (response.suggestions) {
      open.value = false;
      emit("suggestions", response.suggestions);
    } else result.value = response;
  } catch {
    if (!active.signal.aborted) failed.value = true;
  } finally {
    if (!active.signal.aborted) loading.value = false;
  }
}
</script>

<template>
  <RowActionBtn
    icon="mdi-lightbulb-outline"
    :disabled="disabled"
    :title="disabled && kind !== 'log' ? t('Select a row first') : labels[kind]"
    @click="open = true"
  >
    {{ labels[kind] }}
  </RowActionBtn>
  <v-dialog v-model="open" max-width="580" scrollable>
    <v-card>
      <v-card-title class="text-wrap">{{ labels[kind] }}</v-card-title>
      <v-card-text aria-live="polite">
        <p v-if="event" class="mb-2">{{ event.title }}</p>
        <template v-if="!result">
          <p>{{ notice[kind] }}</p>
          <v-alert v-if="failed" type="warning" variant="tonal" class="mt-3">
            {{ t("AI response unavailable. Check the selection and model configuration, then try again.") }}
          </v-alert>
        </template>
        <template v-else>
          <p v-if="result.text" class="text-break">{{ result.text }}</p>
          <v-list v-if="result.groups" density="compact">
            <v-list-item v-for="group in result.groups" :key="`${group.level}:${group.area}`"
              :title="`${group.area} · ${group.level}`">
              <template #append>{{ group.occurrences }}</template>
            </v-list-item>
          </v-list>
          <v-list v-if="result.picks?.length" density="compact">
            <v-list-item v-for="pick in result.picks" :key="pick.id" :title="pick.title"
              :subtitle="[pick.year, pick.genre].filter(Boolean).join(' · ')">
              <template #append>
                <v-btn variant="text" size="small" @click="emit('search', pick.title); open = false">
                  {{ t("Search") }}
                </v-btn>
              </template>
            </v-list-item>
          </v-list>
          <p v-else-if="result.empty === 'ratings'">{{ t("Rate a library title first to get personal recommendations.") }}</p>
          <p v-else-if="result.empty === 'evidence'">{{ t("No comparison data is available for this check.") }}</p>
          <p v-else-if="result.empty || result.picks">{{ t("No suitable library titles found.") }}</p>
          <p v-if="result.text || result.picks?.length" class="filter-note mt-3">
            {{ t("AI suggestion only. Check the source before acting.") }}
          </p>
        </template>
      </v-card-text>
      <v-card-actions>
        <v-spacer />
        <v-btn variant="text" @click="open = false">{{ t("Close") }}</v-btn>
        <v-btn v-if="!result" color="primary" :loading="loading" :disabled="disabled" @click="ask">
          {{ t("Ask AI") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>
