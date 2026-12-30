<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { request } from "../api";
import { appendPage, canLoadMore, resultGroups, type ResultGroup, type ResultRow } from "../chatResults";
import { useAppState } from "../composables/useAppState";
import { dateLocaleTag } from "../composables/formatters";
import { t } from "../i18n";
import type { ChatMessage, ChatToolCall } from "../types";
import { DataTable, RowActionBtn, SectionHeader, type DataTableColumn } from "./ui";

const props = defineProps<{ message: ChatMessage; messageIndex: number; chatId: string | null }>();
const { core, marks } = useAppState();
const groups = ref<ResultGroup[]>([]);
const canOpenFilmDb = computed(() => core.visibleTabs.value.some(tab => tab.value === "movie-db"));

watch([() => props.message.tool_calls, () => core.session.value?.role, () => props.chatId], ([calls, role]) => {
  groups.value = resultGroups(calls ?? [], role);
}, { immediate: true });

const headings = computed<Record<string, string>>(() => ({
  library_search: t("Media Library"), series_episodes: t("Series Episodes"),
  mediathek_search: t("Mediathek search"), film_db_search: t("Film database"),
  planned_recordings: t("Timers"), recommend_films: t("Recommendations"),
  play_recording: t("Recordings"), additional: t("Other recordings in this answer"),
}));

const labels = computed<Record<string, string>>(() => ({
  year: t("Year"), start: t("Start"), channel: t("Channel"), topic: t("Topic"),
  season: t("Season"), episode_in_season: t("Episode"), number: t("Episode number"),
  first_aired: t("First broadcast"),
  recorded_at: t("Recorded"), duration_minutes: t("Length (min)"), runtime_minutes: t("Length (min)"),
  imdb_rating: t("IMDb"), imdb_votes: t("IMDb votes"), tmdb_rating: t("TMDB"), my_rating: t("Rating"), my_status: t("Status"),
  genre: t("Genre"), genres: t("Genre"), content_genres: t("Genre"), types: t("Type"), media_type: t("Type"),
  log_status: t("Log status"), resolution: t("Resolution"), audio: t("Audio"), errors: t("Errors"), reason: t("Reason"),
  in_library: t("In the library"), episodes: t("Episodes"), seasons: t("Seasons"), count: t("Count"),
  subtitle: t("Subtitle"), directors: t("Directors"), countries: t("Countries"), cast: t("Cast"),
}));

const tables = computed(() => groups.value.map(group => {
  const columns: DataTableColumn<ResultRow>[] = [{ key: "ordinal", label: t("Nr."), numeric: true }];
  if (group.rows.some(row => row.title)) columns.push({ key: "title", label: t("Title"), grow: true });
  const keys = new Set<string>();
  for (const row of group.rows) for (const key of Object.keys(row.fields)) keys.add(key);
  for (const key of keys) {
    const date = key === "recorded_at" || key === "start" || key === "first_aired";
    columns.push({
      key: `field-${key}`,
      label: key === "recorded_at" && group.name === "mediathek_search" ? t("Aired") : labels.value[key] ?? key.replaceAll("_", " "),
      sortBy: row => date && row.fields[key] ? Date.parse(String(row.fields[key])) : row.fields[key],
      nowrap: date,
      numeric: typeof group.rows.find(row => row.fields[key] != null)?.fields[key] === "number",
    });
  }
  return { group, columns, keys };
}));

function display(row: ResultRow, key: string) {
  const value = row.fields[key];
  if (value == null) return "-";
  if (key === "imdb_votes" && typeof value === "number") return value.toLocaleString(dateLocaleTag());
  if (key === "first_aired") return new Date(String(value)).toLocaleDateString(dateLocaleTag(), { timeZone: "UTC" });
  if (key === "recorded_at" || key === "start") return core.formatDate(String(value));
  if (key === "log_status" && value === "pending") return t("Recording Drive");
  if (typeof value === "boolean") return value ? t("yes") : t("no");
  return value;
}

async function more(group: ResultGroup) {
  if (!props.chatId || group.loading || !canLoadMore(group)) return;
  group.loading = true;
  group.error = "";
  try {
    const call = await request<ChatToolCall>("/api/chat/page", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: props.chatId, message_index: props.messageIndex, call_index: group.index,
        offset: group.next, limit: 30 }),
    });
    if (!appendPage(group, call)) group.error = t("Could not load more results. Try again.");
  } catch {
    group.error = t("Could not load more results. Try again.");
  } finally {
    group.loading = false;
  }
}
</script>

<template>
  <template v-for="{ group, columns, keys } in tables" :key="`${chatId}:${messageIndex}:${group.index}:${group.name}`">
    <section v-if="group.name !== 'additional' || group.rows.length" class="chat-results">
      <SectionHeader :level="3" :title="headings[group.name] ?? t('Results')"
        :subtitle="group.rows.length > 1 ? t('Select a row for actions. Sorting applies to loaded rows.') : undefined">
        <template #meta>
          <span aria-live="polite">{{ group.partial
            ? t('Partial results: {loaded} loaded, at least {total} hits', { loaded: group.rows.length, total: group.total })
            : t('{returned} of {total} hits', { returned: group.rows.length, total: group.total }) }}</span>
        </template>
        <template #actions>
          <div v-if="group.active" class="table-header-actions">
            <RowActionBtn v-if="group.active.path || group.active.play?.length" tone="primary" icon="mdi-play"
              :disabled="!core.canPlayLibrary(group.active)"
              :title="core.canPlayLibrary(group.active) ? group.active.title : core.httpPlayMode.value ? t('The recording path is missing') : t('No playback target is configured')"
              @click="group.active && core.playLibraryGuarded(group.active)">{{ t('Play') }}</RowActionBtn>
            <RowActionBtn v-if="group.active.path" icon="mdi-star-outline" :title="t('Rating, status and note')"
              @click="group.active && marks.openMarkEditor(group.active)">{{ t('Marks') }}</RowActionBtn>
            <RowActionBtn v-if="group.active.website" :href="group.active.website" target="_blank" icon="mdi-open-in-new">
              {{ t('Open in the Mediathek') }}
            </RowActionBtn>
            <RowActionBtn v-if="group.active.stream" :href="group.active.stream" target="_blank" icon="mdi-play">
              {{ t('Play') }}
            </RowActionBtn>
            <RowActionBtn v-if="group.name === 'film_db_search' && canOpenFilmDb && group.active.title"
              icon="mdi-movie-outline" :title="t('Open in the film database')"
              @click="group.active && core.openMovieDbWithFilters({ q: group.active.title })">{{ t('Film database') }}</RowActionBtn>
            <RowActionBtn v-if="group.active.imdb" :href="group.active.imdb" target="_blank" icon="mdi-open-in-new">
              {{ t('IMDb') }}
            </RowActionBtn>
            <RowActionBtn v-if="group.active.tmdb" :href="group.active.tmdb" target="_blank" icon="mdi-open-in-new">
              {{ t('TMDB') }}
            </RowActionBtn>
          </div>
        </template>
      </SectionHeader>
      <p v-for="warning in group.warnings" :key="warning" class="muted">{{ warning }}</p>
      <DataTable :rows="group.rows" :columns="columns" :row-key="(row: ResultRow) => row.ordinal"
        :active-key="group.active?.ordinal" row-clickable :empty-text="t('No entries')"
        @row-click="(row: ResultRow) => group.active = row">
        <template v-for="key in keys" :key="key" #[`cell-field-${key}`]="{ row }">{{ display(row, key) }}</template>
      </DataTable>
      <p v-if="group.error" role="alert">{{ group.error }}</p>
      <RowActionBtn v-if="chatId && canLoadMore(group)" class="chat-more" icon="mdi-chevron-down"
        :loading="group.loading" @click="more(group)">{{ group.loading ? t('Loading…') : t('Show more') }}</RowActionBtn>
    </section>
  </template>
</template>

<style scoped>
.chat-results {
  min-width: 0;
  max-width: 100%;
  margin-block-start: 16px;
  white-space: normal;
}
.chat-more {
  margin-block-start: 8px;
}
</style>
