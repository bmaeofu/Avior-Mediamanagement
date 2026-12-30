<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { request } from "../api";
import { errorMessage } from "../composables/formatters";
import { t } from "../i18n";
import { DataTable, RowActionBtn, SectionHeader, type DataTableColumn } from "./ui";

interface Metric {
  model: string;
  api: string;
  task: string;
  requests: number;
  successes: number;
  errors: number;
  timeouts: number;
  fallbacks: number;
  tokens: number | null;
  cache_hits: number;
  average_ms: number | null;
  p95_ms: number | null;
}
interface Job { task: string; done: number; total: number }
const data = ref<{ metrics: Metric[]; jobs: Job[] }>({ metrics: [], jobs: [] });
const loading = ref(false);
const error = ref("");
const tasks = computed<Record<string, string>>(() => ({
  chat: t("Chat"), search: t("AI search"), genre: t("Genre"), nfo: t("NFO"),
  titles: t("Title suggestions"), episodes: t("Series Episodes"), regex: t("Regex"),
  rules: t("Film rules"), assist_decision: t("Timer planning"), assist_nfo: t("NFO explanation"),
  assist_series: t("Series"), assist_recommendations: t("Recommendations"), assist_log: t("Log"),
}));
const columns = computed<DataTableColumn<Metric>[]>(() => [
  { key: "model", label: t("Model") },
  { key: "api", label: t("Protocol") },
  { key: "task", label: t("Task"), sortBy: row => tasks.value[row.task] ?? row.task },
  { key: "requests", label: t("Requests"), numeric: true },
  { key: "successes", label: t("Successful"), numeric: true },
  { key: "errors", label: t("Errors"), numeric: true },
  { key: "timeouts", label: t("Timeouts"), numeric: true },
  { key: "fallbacks", label: t("Fallback requests"), numeric: true },
  { key: "average_ms", label: t("Mean (ms)"), numeric: true },
  { key: "p95_ms", label: "P95 (ms)", numeric: true },
  { key: "tokens", label: t("Reported tokens"), numeric: true },
  { key: "cache_hits", label: t("Cache hits"), numeric: true },
]);
async function refresh() {
  loading.value = true;
  error.value = "";
  try {
    data.value = await request("/api/llm/diagnostics");
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    loading.value = false;
  }
}
onMounted(refresh);
</script>

<template>
  <SectionHeader :title="t('Log')"
    :subtitle="t('Since service start. P95 uses the last 256 attempts. Token counts are shown only when reported.')">
    <template #tabs>
      <slot name="tabs" />
    </template>
    <template #actions>
      <RowActionBtn icon="mdi-refresh" :loading="loading" @click="refresh">{{ t("Refresh") }}</RowActionBtn>
    </template>
  </SectionHeader>
  <v-alert v-if="error" type="error" variant="tonal">{{ error }}</v-alert>
  <v-card v-else class="table-card" elevation="0">
    <div v-if="data.jobs.length" class="table-card-header">
      <strong>{{ t("Running jobs") }}</strong>
      <span v-for="job in data.jobs" :key="job.task">{{ tasks[job.task] }} · {{ job.done }}/{{ job.total }}</span>
    </div>
    <DataTable :columns="columns" :rows="data.metrics" :loading="loading"
      :row-key="row => JSON.stringify([row.model, row.api, row.task])"
      :empty-text="t('No model requests recorded yet.')">
      <template #cell-task="{ row }">{{ tasks[row.task] ?? row.task }}</template>
    </DataTable>
  </v-card>
</template>
