<script setup lang="ts">
import { computed } from "vue";
import type { ManualScrapeState } from "../../composables/useManualScrape";
import { t, tn, tServer } from "../../i18n";
import ConfirmDialog from "../ui/ConfirmDialog.vue";
import DataTable from "../ui/DataTable.vue";

const props = defineProps<{ dialog: ManualScrapeState; warning: string | null }>();
const preview = computed(() => props.dialog.preview);
const candidate = computed(() => props.dialog.selectedRow);
const show = computed(() => props.dialog.series ?? (candidate.value?.kind === "series" ? candidate.value : null));
const hitCount = computed(() => {
  const count = props.dialog.rows.length;
  return preview.value?.has_more
    ? t("At least {total} hits", { total: count })
    : tn(count, "{count} hit", "{count} hits");
});
const progress = computed(() => {
  if (props.dialog.pending) return t("Saving NFO…");
  switch (preview.value?.stage) {
    case "details": return t("Loading details…");
    case "score": return t("Calculating library scores…");
    case "chat": return t("Checking matches with AI…");
    default: return t("Searching for matches…");
  }
});
const selection = computed(() => {
  const row = candidate.value;
  if (!row) return "";
  const title = `${row.title} (${row.year ?? "–"})`;
  if (row.kind !== "episode") return title;
  return t("{series}, season {season}, episode {episode}: {title}", {
    series: row.series_title ?? show.value?.title ?? "–", season: row.season ?? "–", episode: row.episode ?? "–", title,
  });
});
</script>

<template>
  <v-dialog :model-value="true" :persistent="!!dialog.pending" max-width="1400" scrollable @update:model-value="dialog.close()">
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header manual-header">
        <span>{{ t("Match manually") }}</span>
        <span class="dt-subtitle" aria-live="polite">{{ t("Recording {index} of {total}", { index: dialog.index + 1, total: dialog.total }) }}</span>
      </v-card-title>
      <v-card-text :key="dialog.path" class="dialog-body manual-body">
        <p class="dt-subtitle">{{ dialog.path }}</p>
        <v-alert v-if="warning" type="warning" variant="tonal" density="compact">{{ warning }}</v-alert>
        <div v-if="preview" class="comparison">
          <section>
            <strong>{{ preview.recording_title || dialog.path?.split(/[\\/]/).pop() }}</strong>
            <p class="dt-subtitle">
              <template v-if="preview.source === 'none'">{{ t("No recording description. Searching by file name.") }}</template>
              <template v-else>
                .{{ preview.source }} ·
                {{ preview.source_year ? t("Production year {year} · Search range {from}–{to}", {
                  year: preview.source_year, from: preview.source_year - 4, to: preview.source_year + 4,
                }) : t("No production year. All years included.") }}
              </template>
            </p>
            <p v-if="preview.recording_info">{{ preview.recording_info }}</p>
            <p v-if="preview.recording_plot">{{ preview.recording_plot }}</p>
          </section>
          <section v-if="candidate" :key="candidate.id">
            <strong>{{ selection }}</strong>
            <p class="dt-subtitle provider-ids">
              <span v-if="candidate.tmdb_id">TMDb {{ candidate.tmdb_id }}</span>
              <span v-if="candidate.imdb_id">IMDb {{ candidate.imdb_id }}</span>
            </p>
            <p v-if="candidate.original_title && candidate.original_title !== candidate.title">{{ t("Original title") }}: {{ candidate.original_title }}</p>
            <p v-if="candidate.countries.length">{{ t("Countries") }}: {{ candidate.countries.join(", ") }}</p>
            <p v-if="candidate.cast.length">{{ t("Cast") }}: {{ candidate.cast.join(", ") }}</p>
            <p>{{ t("Plot similarity") }}: {{ candidate.plot_sim_score ?? "–" }}</p>
            <p v-if="candidate.plot">{{ candidate.plot }}</p>
          </section>
          <p v-else-if="dialog.rows.length" class="dt-subtitle">{{ t("Select a match to compare details.") }}</p>
        </div>
        <v-alert v-for="message in preview?.warnings" :key="message" type="warning" variant="tonal" density="compact">
          {{ tServer(message) }}
        </v-alert>
        <v-alert v-if="dialog.error" type="error" variant="tonal" density="compact" role="alert">
          {{ dialog.error }}
          <v-btn v-if="!dialog.pending" variant="text" @click="dialog.request('search')">{{ t("Search again") }}</v-btn>
        </v-alert>
        <div v-if="dialog.loading || dialog.pending" role="status">
          {{ progress }}
          <v-progress-linear indeterminate color="primary" />
        </div>
        <p v-if="dialog.suggestion" class="suggestion-note" role="status">
          {{ t("Suggested from recording title: {selection}", { selection }) }}
        </p>
        <div v-if="show" class="manual-actions">
          <v-btn v-if="dialog.series" variant="text" prepend-icon="mdi-arrow-left" :disabled="!dialog.idle" @click="dialog.request('titles')">
            {{ t("Back") }}
          </v-btn>
          <strong>{{ show.title }}</strong>
          <v-select
            v-if="show.seasons.length" class="season" density="compact" hide-details
            :label="t('Season')" :items="show.seasons" :model-value="dialog.season" :disabled="!dialog.idle"
            @update:model-value="dialog.episodes"
          />
          <span v-else>{{ t("No seasons available.") }}</span>
        </div>
        <p v-if="dialog.series && !dialog.suggestion && preview?.view === 'titles' && dialog.idle" class="dt-subtitle" role="status">
          {{ t("No episode suggestion found. Choose a season.") }}
        </p>
        <p v-if="preview && dialog.idle" class="dt-subtitle" role="status" aria-live="polite">{{ hitCount }}</p>
        <DataTable
          v-if="preview && (dialog.rows.length || dialog.idle)" :key="preview.view"
          :rows="dialog.rows" :columns="dialog.columns" row-key="id" initial-sort-key="score" initial-sort-desc
          :row-clickable="dialog.idle" :active-key="dialog.selectedKey" @row-click="dialog.select"
          :empty-text="preview.view === 'episodes' ? t('No matching episodes in this season.') : t('No matches found.')"
        >
          <template #cell-source="{ row }">{{ dialog.source(row) }}</template>
          <template #cell-kind="{ row }">{{ dialog.kinds[row.kind] }}</template>
          <template #cell-year="{ row }">{{ row.year ?? '–' }}</template>
          <template #cell-fit="{ row }">{{ row.fit ?? '–' }}</template>
          <template #cell-score="{ row }">{{ row.score ?? '–' }}</template>
          <template #cell-plot_sim_score="{ row }">{{ row.plot_sim_score ?? '–' }}</template>
        </DataTable>
        <div v-if="preview?.has_more || preview?.has_unassessed" class="manual-actions">
          <v-btn v-if="preview.has_more" variant="tonal" :disabled="!dialog.idle" @click="dialog.request('more')">{{ t("More matches") }}</v-btn>
          <v-btn v-if="preview.has_unassessed" variant="tonal" :disabled="!dialog.idle" @click="dialog.request('assess')">{{ t("More AI assessments") }}</v-btn>
        </div>
      </v-card-text>
      <v-card-actions class="dialog-footer manual-actions">
        <v-btn variant="text" :disabled="!!dialog.pending" @click="dialog.close()">{{ t("Cancel") }}</v-btn>
        <v-spacer />
        <v-btn variant="text" :disabled="!!dialog.pending" @click="dialog.skip()">{{ t("Skip") }}</v-btn>
        <v-btn color="primary" variant="flat" :disabled="!dialog.canApply" :loading="!!dialog.pending" @click="dialog.confirming = true">
          {{ t("Apply match") }}
        </v-btn>
      </v-card-actions>
    </v-card>
    <ConfirmDialog v-model="dialog.confirming" :title="t('Replace NFO?')" :confirm-label="t('Apply match')" @confirm="dialog.apply">
      <p class="confirm-selection">{{ t("Replace the NFO for {path} with this match?", { path: dialog.path ?? '' }) }}</p>
      <strong class="confirm-selection">{{ selection }}</strong>
    </ConfirmDialog>
  </v-dialog>
</template>

<style scoped>
.manual-header, .manual-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.manual-header {
  justify-content: space-between;
  white-space: normal;
}
.provider-ids {
  display: flex;
  flex-wrap: wrap;
  column-gap: 1em;
}
.manual-body > :not(.dt-root), .confirm-selection {
  overflow-wrap: anywhere;
}
.manual-body > * + * {
  margin-top: 12px;
}
.comparison {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 34ch), 1fr));
  gap: 16px;
}
.comparison section {
  max-height: 24vh;
  overflow: auto;
  white-space: pre-line;
}
.season {
  max-width: 10rem;
  min-width: 8rem;
}
</style>
