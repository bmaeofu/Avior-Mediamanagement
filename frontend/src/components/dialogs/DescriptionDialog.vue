<script setup lang="ts">
import { ref, watch } from "vue";
import { getLibrarySidecar, getLibrarySidecars } from "../../api";
import { t, tServer } from "../../i18n";
import { sidecarLabel } from "../../composables/formatters";

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    title: string;
    subtitle?: string;
    text: string;
    path?: string | null;
  }>(),
  {
    subtitle: "",
    path: null,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
}>();

const kinds = ref<string[]>([]);
const activeKind = ref("description");
const fileText = ref("");
const loading = ref(false);
const error = ref("");
const cache = new Map<string, string>();
let request = 0;

watch(
  () => [props.modelValue, props.path] as const,
  async ([open, path]) => {
    const current = ++request;
    kinds.value = [];
    activeKind.value = "description";
    fileText.value = "";
    loading.value = false;
    error.value = "";
    cache.clear();
    if (!open || !path) return;
    try {
      const result = await getLibrarySidecars(path);
      if (current !== request) return;
      kinds.value = result.kinds.filter((kind) => kind === "txt" || kind === "log");
    } catch {
      // The EPG description stays readable when no sidecar is available.
    }
  },
  { immediate: true },
);

async function selectKind(kind: string): Promise<void> {
  activeKind.value = kind;
  if (kind === "description") return;
  const path = props.path;
  if (!path) return;
  const cached = cache.get(kind);
  if (cached !== undefined) {
    fileText.value = cached;
    error.value = "";
    return;
  }
  const current = ++request;
  loading.value = true;
  error.value = "";
  try {
    const text = await getLibrarySidecar(path, kind);
    if (current !== request) return;
    cache.set(kind, text);
    fileText.value = text;
  } catch (cause) {
    if (current !== request) return;
    fileText.value = "";
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    if (current === request) loading.value = false;
  }
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="760"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span class="desc-title">{{ title }}</span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="emit('update:modelValue', false)"
        />
      </v-card-title>
      <v-card-text class="dialog-body">
        <p v-if="subtitle" class="muted small-note desc-subtitle">{{ subtitle }}</p>
        <div v-if="kinds.length" class="desc-tabs">
          <div class="segmented" role="tablist">
            <button
              type="button"
              role="tab"
              :aria-selected="activeKind === 'description'"
              :class="['segmented-btn', { active: activeKind === 'description' }]"
              @click="selectKind('description')"
            >
              {{ t("Desc") }}
            </button>
            <button
              v-for="kind in kinds"
              :key="kind"
              type="button"
              role="tab"
              :aria-selected="activeKind === kind"
              :class="['segmented-btn', { active: activeKind === kind }]"
              @click="selectKind(kind)"
            >
              {{ sidecarLabel(kind) }}
            </button>
          </div>
        </div>
        <template v-if="activeKind === 'description'">
          <pre class="sidecar-text">{{ text }}</pre>
        </template>
        <template v-else>
          <v-alert v-if="error" type="error" variant="tonal" density="compact">
            {{ tServer(error) }}
          </v-alert>
          <div v-else-if="loading && !fileText" class="empty-state">{{ t("Loading…") }}</div>
          <pre v-else class="sidecar-text">{{ fileText }}</pre>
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

.desc-title {
  min-width: 0;
  white-space: normal;
  line-height: 1.35;
}

.dialog-body {
  padding: 18px 24px;
  display: grid;
  gap: 12px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.desc-subtitle {
  margin: 0;
}

.desc-tabs {
  display: flex;
  flex-wrap: wrap;
}
</style>
