<script setup lang="ts">
import { t, tServer } from "../i18n";
import type { TimerRecord } from "../types";
import { formatServiceTime, formatServiceTimeOnly } from "../time";
import { timerDurationMinutes } from "../timerPolicy";

const props = withDefaults(
  defineProps<{
    items: TimerRecord[];
    timezone?: string;
    sortField?: "programme" | "year" | "audio" | "start" | "channel" | "reason" | "state" | null;
    sortDescending?: boolean;
    // The timer list only holds open timers, so "Geplant" repeats in every row.
    // The search table also shows completed ones and keeps the column.
    showStatus?: boolean;
  }>(),
  {
    timezone: "Europe/Berlin",
    sortField: null,
    sortDescending: false,
    showStatus: true,
  },
);

const emit = defineEmits<{
  exclude: [timer: TimerRecord];
  text: [timer: TimerRecord];
  desc: [timer: TimerRecord];
  play: [timer: TimerRecord];
  sort: [field: "programme" | "year" | "audio" | "start" | "channel" | "reason" | "state"];
}>();

function formatDate(value: string): string {
  return formatServiceTime(value, props.timezone);
}

const AUDIO_HINTS: Record<string, string> = {
  epg: "Audio stated by the airing's EPG",
  library: "Audio of the existing recording",
  series: "Audio of the other episodes in the library",
  assumed: "Not stated by EPG or library - stereo assumed",
};

function audioHint(timer: TimerRecord): string {
  const key = AUDIO_HINTS[timer.audio_source ?? ""];
  return key ? t(key) : "";
}

function formatSlot(timer: TimerRecord): string {
  const start = formatServiceTimeOnly(timer.epg_start, props.timezone);
  const stop = formatServiceTimeOnly(timer.epg_stop, props.timezone);
  return `${start}–${stop}`;
}

// Only the journal holds the exact EPG slot. Anything else is the stored timer
// window, which includes the padding and may be wider than the programme.
function slotNote(timer: TimerRecord): string {
  return timer.epg_source === "journal" ? "" : t("timer window");
}

// The runtime the EPG announced, in the same window the overview shows.
function runtime(timer: TimerRecord): string {
  const minutes = timerDurationMinutes(timer);
  return minutes === null ? "" : `${minutes} min`;
}

</script>

<template>
  <div v-if="!items.length" class="empty-state">{{ t("No timers in this group.") }}</div>
  <div v-else class="table-scroll">
    <table class="data-table timer-overview">
      <thead>
        <tr>
          <th class="sortable" @click="emit('sort', 'programme')">
            {{ t("Programme") }}
            <v-icon v-if="sortField === 'programme'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th class="sortable" @click="emit('sort', 'year')">
            {{ t("Year") }}
            <v-icon v-if="sortField === 'year'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th class="sortable" @click="emit('sort', 'audio')">
            {{ t("Audio") }}
            <v-icon v-if="sortField === 'audio'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th class="sortable" @click="emit('sort', 'start')">
            {{ t("Timer start") }}
            <v-icon v-if="sortField === 'start'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th class="sortable" @click="emit('sort', 'channel')">
            {{ t("Channel and slot") }}
            <v-icon v-if="sortField === 'channel'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th class="sortable" @click="emit('sort', 'reason')">
            {{ t("Programmed because") }}
            <v-icon v-if="sortField === 'reason'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th v-if="showStatus" class="sortable" @click="emit('sort', 'state')">
            {{ t("State") }}
            <v-icon v-if="sortField === 'state'" :icon="sortDescending ? 'mdi-arrow-down' : 'mdi-arrow-up'" size="14" />
          </th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="timer in items" :key="timer.guid || timer.timer_id">
          <td>
            <strong>{{ timer.title }}</strong>
            <!-- The list without the state column still has to show the one row
                 that is being captured right now. -->
            <v-chip v-if="!showStatus && timer.recording" size="x-small" color="warning" variant="tonal" class="recording-chip">
              {{ t("Recording") }}
            </v-chip>
            <!-- The name Avior-Go will write: it carries the episode title for a
                 series and the Info line for a film, and it is computed for a
                 foreign timer as well. -->
            <span v-if="timer.file_name" class="table-subtitle">{{ timer.file_name }}</span>
            <span v-else-if="timer.subtitle" class="table-subtitle">{{ timer.subtitle }}</span>
            <!-- The full path of the recording that already exists: the reason
                 the row is suppressed, and where the description lives. -->
            <span v-if="timer.existing" class="table-subtitle timer-path">{{ timer.existing }}</span>
            <span class="table-subtitle">{{ timer.movie_key ?? t("Movie identity unresolved") }}</span>
          </td>
          <td>{{ timer.year ?? "—" }}</td>
          <td :title="audioHint(timer)">{{ timer.audio || "—" }}</td>
          <td class="date-cell">{{ formatDate(timer.start) }}</td>
          <td>
            {{ timer.channel_name }}
            <span class="table-subtitle">
              {{ formatSlot(timer) }}
              <template v-if="runtime(timer)"> · {{ runtime(timer) }}</template>
              <template v-if="slotNote(timer)"> · {{ slotNote(timer) }}</template>
            </span>
          </td>

          <td class="reason-cell">{{ tServer(timer.reason) || "—" }}</td>
          <td v-if="showStatus">
            <v-chip size="small" :color="timer.recording ? 'warning' : timer.open ? 'success' : 'secondary'" variant="tonal">
              {{ t(timer.recording ? "Recording" : timer.open ? "Scheduled" : "Completed") }}
            </v-chip>
          </td>
          <td class="row-actions">
            <!-- Same actions and the same look as the library lists: tonal for
                 the one that starts something, outlined for the rest. Only shown
                 when they can do something - the files belong to the recording,
                 the plot to the airing. -->
            <v-btn
              v-if="(timer.play ?? []).length"
              size="x-small"
              variant="tonal"
              color="primary"
              prepend-icon="mdi-play"
              :title="timer.existing || ''"
              @click="emit('play', timer)"
            >
              {{ t("Play") }}</v-btn>
            <v-btn
              v-if="timer.description"
              size="x-small"
              variant="outlined"
              color="primary"
              prepend-icon="mdi-text-box-outline"
              :title="t('Description of this airing')"
              @click="emit('desc', timer)"
            >
              {{ t("DESC") }}</v-btn>
            <v-btn
              v-if="timer.existing"
              size="x-small"
              variant="outlined"
              prepend-icon="mdi-file-document-multiple-outline"
              :title="timer.existing"
              @click="emit('text', timer)"
            >
              {{ t("RECINFO") }}</v-btn>
            <v-btn
              size="x-small"
              variant="outlined"
              color="error"
              prepend-icon="mdi-minus-circle-outline"
              @click="emit('exclude', timer)"
            >
              {{ t("Exclude") }}</v-btn>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.row-actions { white-space: nowrap; }
.recording-chip { margin-left: 8px; }
.reason-cell {
  max-width: 340px;
  white-space: normal;
  overflow-wrap: anywhere;
  font-size: 13px;
}
</style>
