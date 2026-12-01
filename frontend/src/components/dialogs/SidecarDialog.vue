<script setup lang="ts">
import { computed } from "vue";
import { t, tServer } from "../../i18n";
import EmptyState from "../ui/EmptyState.vue";

export interface SidecarLibraryInfo {
  path: string;
  size?: number | null;
  minutes?: number | null;
  resolution?: string | null;
}

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    path: string;
    kinds: readonly string[];
    activeKind: string;
    text: string;
    loading?: boolean;
    error?: string;
    library?: SidecarLibraryInfo | null;
  }>(),
  {
    loading: false,
    error: "",
    library: null,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  "select-kind": [kind: string];
}>();

const fileName = computed(() => props.path.split(/[\\/]/).pop() || props.path);

function sidecarLabel(kind: string): string {
  const labels: Record<string, string> = {
    txt: "Info",
    log: "Log",
    nfo: "NFO",
    plot: "Scraper",
    description: "Description",
  };
  return t(labels[kind] ?? kind);
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="900"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <div class="sidecar-head">
          <div class="sidecar-name">{{ fileName }}</div>
          <div class="sidecar-path">{{ path }}</div>
        </div>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="emit('update:modelValue', false)"
        />
      </v-card-title>

      <v-card-text class="dialog-body">
        <div v-if="library" class="sidecar-library">
          <div class="eyebrow">{{ t("In the library") }}</div>
          <div class="sidecar-path">{{ library.path }}</div>
          <div class="table-subtitle">
            {{ formatBytes(library.size ?? 0) }}
            <template v-if="library.minutes"> · {{ library.minutes }} min</template>
            <template v-if="library.resolution"> · {{ library.resolution }}</template>
          </div>
        </div>

        <v-alert
          v-if="error && !kinds.length && !loading"
          type="error"
          variant="tonal"
          density="compact"
        >
          {{ tServer(error) }}
        </v-alert>

        <EmptyState
          v-else-if="!kinds.length && !loading"
          :message="t('No text file beside this recording.')"
        />

        <EmptyState
          v-else-if="kinds.length && !activeKind && !loading"
          :message="t('This recording carries no description and no text file.')"
        />

        <template v-else>
          <div class="sidecar-kinds-bar">
            <div class="segmented" role="tablist">
              <button
                v-for="kind in kinds"
                :key="kind"
                type="button"
                role="tab"
                :aria-selected="activeKind === kind"
                :class="['segmented-btn', { active: activeKind === kind }]"
                @click="emit('select-kind', kind)"
              >
                {{ sidecarLabel(kind) }}
              </button>
            </div>
          </div>

          <v-alert v-if="error" type="error" variant="tonal" density="compact">
            {{ tServer(error) }}
          </v-alert>
          <div v-else-if="loading && !text" class="empty-state">{{ t("Loading…") }}</div>
          <pre v-else class="sidecar-text">{{ text }}</pre>
        </template>
      </v-card-text>

      <v-card-actions class="dialog-footer">
        <v-spacer />
        <v-btn variant="text" rounded="pill" @click="emit('update:modelValue', false)">
          {{ t("Close") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.dialog-shell {
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}

.dialog-header {
  padding: 18px 24px;
  border-bottom: 1px solid var(--border-subtle);
}

.dialog-body {
  padding: 18px 24px;
  display: grid;
  gap: 14px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.sidecar-kinds-bar {
  display: flex;
  flex-wrap: wrap;
}
</style>
