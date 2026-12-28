<script setup lang="ts">
import { computed } from "vue";
import { DataTable, type DataTableColumn } from "./ui";
import { useAppState } from "../composables/useAppState";
import { t } from "../i18n";
import type { MediathekRow, MediathekSortField } from "../types";

const props = withDefaults(
  defineProps<{
    rows: MediathekRow[];
    sortField: MediathekSortField;
    sortDescending: boolean;
    loading?: boolean;
    activeKey?: string | null;
    emptyText?: string;
  }>(),
  { loading: false, activeKey: null, emptyText: undefined },
);

const emit = defineEmits<{
  (event: "update:sort", field: string): void;
  (event: "row-click", row: MediathekRow): void;
}>();

const { core } = useAppState();

const columns = computed<DataTableColumn<MediathekRow>[]>(() => [
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.channel || null,
    minWidth: "100px",
  },
   { key: "topic", label: t("Topic"), sortBy: (row) => row.topic || null, minWidth: "160px" },
   {
     key: "genres",
     label: t("Genre"),
     sortBy: (row) => (row.genres?.length ? row.genres.join(", ") : null),
     minWidth: "120px",
   },
   {
     key: "types",
     label: t("Type"),
     sortBy: (row) => (row.types?.length ? row.types.join(", ") : null),
     minWidth: "120px",
   },
   { key: "title", label: t("Title"), sortBy: (row) => row.title || null, minWidth: "260px" },
  {
    key: "recorded",
    label: t("Aired"),
    sortBy: (row) => row.recorded_at || null,
    nowrap: true,
  },
  {
    key: "length",
    label: t("Length"),
    sortBy: (row) => row.duration_minutes ?? null,
    numeric: true,
    align: "right",
    nowrap: true,
  },
  {
    key: "imdb",
    label: t("IMDb"),
    sortBy: (row) => row.imdb_rating ?? null,
    numeric: true,
    align: "right",
    nowrap: true,
  },
  { key: "stream", label: t("Play"), sortable: false, align: "right", nowrap: true },
]);

function openStream(url: string | null | undefined): void {
  if (!url) return;
  window.open(url, "_blank", "noopener,noreferrer");
}


function imdbQuery(title: string): string {
  let cleaned = title.trim();
  for (let i = 0; i < 2; i++) cleaned = cleaned.replace(/\s*\([^)]*\)\s*$/, "").trim();
  cleaned = cleaned
    .replace(
      /\s+-\s+[^\n]*?(?:spielfilm|fernsehfilm|thriller|krimi|komödie|komoedie|drama|liebesfilm|abenteuerfilm|animation|dokumentation|doku|horror|western|musical|biografie)\b[^\n]*$/i,
      "",
    )
    .trim();
  return cleaned || title;
}

function formatVotes(votes: number): string {
  return votes >= 1000 ? `${(votes / 1000).toFixed(1).replace(/\.0$/, "")}k` : String(votes);
}
function openInMpc(row: MediathekRow, url: string): void {
  const params = new URLSearchParams({ url });
  if (row.url_cc) params.set("sub", row.url_cc);
  window.location.href = `dvbplayweb://play?${params.toString()}`;
}
</script>

<template>
  <DataTable
    :rows="props.rows"
    :columns="columns"
    row-key="id"
    server-sort
    :sort-key="props.sortField"
    :sort-desc="props.sortDescending"
    :loading="props.loading"
    row-clickable
    :active-key="props.activeKey"
    :empty-text="props.emptyText ?? t('No MediathekViewWeb results.')"
    @update:sort="(field: string) => emit('update:sort', field)"
    @row-click="(row: MediathekRow) => emit('row-click', row)"
  >
     <template #cell-genres="{ row }">
       <span v-if="row.genres?.length">{{ row.genres.join(", ") }}</span>
       <span v-else class="dt-empty-val">-</span>
     </template>
     <template #cell-types="{ row }">
       <span v-if="row.types?.length">{{ row.types.join(", ") }}</span>
       <span v-else class="dt-empty-val">-</span>
     </template>
     <template #cell-recorded="{ row }">
      <template v-if="row.recorded_at">{{ core.formatDate(row.recorded_at) }}</template>
      <span v-else class="dt-empty-val">-</span>
    </template>
    <template #cell-length="{ row }">
      <template v-if="row.duration_minutes">{{ `${row.duration_minutes} min` }}</template>
      <span v-else class="dt-empty-val">-</span>
    </template>
    <template #cell-imdb="{ row }">
      <span class="imdb-cell">
        <template v-if="row.imdb_rating != null">
          <strong>{{ row.imdb_rating.toFixed(1) }}</strong>
          <span v-if="row.imdb_votes" class="imdb-votes">({{ formatVotes(row.imdb_votes) }})</span>
        </template>
        <span v-else class="dt-empty-val">-</span>
        <a
          :href="`https://www.imdb.com/find/?q=${encodeURIComponent(imdbQuery(row.title || row.name))}`"
          target="_blank"
          rel="noopener noreferrer"
          :title="t('Open on IMDb')"
          @click.stop
        ><v-icon size="16">mdi-open-in-new</v-icon></a>
      </span>
    </template>
    <template #cell-stream="{ row }">
      <div class="stream-actions">
        <v-btn
          v-if="row.url_hd"
          class="stream-btn"
          size="x-small"
          variant="tonal"
          :title="t('HD stream')"
          @click.stop="openStream(row.url_hd)"
        >HD</v-btn>
        <v-btn
          v-if="row.url_sd"
          class="stream-btn"
          size="x-small"
          variant="tonal"
          :title="t('SD stream')"
          @click.stop="openStream(row.url_sd)"
        >SD</v-btn>
        <v-btn
          v-if="row.url_lq"
          class="stream-btn"
          size="x-small"
          variant="tonal"
          :title="t('Low quality stream')"
          @click.stop="openStream(row.url_lq)"
        >LQ</v-btn>
        <v-btn
          v-if="row.url_cc"
          class="stream-btn"
          size="x-small"
          variant="tonal"
          :title="t('Subtitles')"
          @click.stop="openStream(row.url_cc)"
        >CC</v-btn>
        <v-menu v-if="row.url_hd || row.url_sd || row.url_lq">
          <template #activator="{ props: menuProps }">
            <v-btn
              v-bind="menuProps"
              class="stream-btn"
              size="x-small"
              variant="tonal"
              :title="t('Play in MPC-HC')"
              @click.stop
            >MPC</v-btn>
          </template>
          <v-list density="compact">
            <v-list-item
              v-if="row.url_hd"
              :title="t('HD stream')"
              @click.stop="openInMpc(row, row.url_hd!)"
            />
            <v-list-item
              v-if="row.url_sd"
              :title="t('SD stream')"
              @click.stop="openInMpc(row, row.url_sd!)"
            />
            <v-list-item
              v-if="row.url_lq"
              :title="t('Low quality stream')"
              @click.stop="openInMpc(row, row.url_lq!)"
            />
          </v-list>
        </v-menu>
      </div>
    </template>
  </DataTable>
</template>

<style scoped>
.stream-actions {
  display: flex;
  justify-content: flex-end;
  gap: 4px;
}
.stream-btn {
  min-width: 34px;
  padding: 0 6px;
  font-size: var(--text-xs);
  letter-spacing: 0.02em;
}
.imdb-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.imdb-votes {
  opacity: 0.75;
  font-size: var(--text-xs);
}
</style>
