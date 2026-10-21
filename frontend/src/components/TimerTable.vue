<script setup lang="ts">
import type { TimerRecord } from "../types";
import { formatServiceTime } from "../time";

const props = withDefaults(defineProps<{ items: TimerRecord[]; timezone?: string }>(), {
  timezone: "Europe/Berlin",
});

function formatStart(value: string): string {
  return formatServiceTime(value, props.timezone);
}
</script>

<template>
  <div v-if="!items.length" class="empty-state">No timers in this group.</div>
  <div v-else class="table-scroll">
    <table class="data-table">
      <thead><tr><th>Event</th><th>Start</th><th>State</th></tr></thead>
      <tbody>
        <tr v-for="timer in items" :key="timer.guid || timer.timer_id">
          <td>
            <strong>{{ timer.title }}</strong>
            <span class="table-subtitle">{{ timer.channel_id }} · {{ timer.event_id || timer.pdc || "No EPG identity" }}</span>
            <span class="table-subtitle">{{ timer.movie_key ?? "Movie identity unresolved" }}</span>
          </td>
          <td>{{ formatStart(timer.start) }}</td>
          <td>
            <v-chip size="small" :color="timer.recording ? 'warning' : timer.open ? 'success' : 'secondary'" variant="tonal">
              {{ timer.recording ? "Recording" : timer.open ? "Scheduled" : "Completed" }}
            </v-chip>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
