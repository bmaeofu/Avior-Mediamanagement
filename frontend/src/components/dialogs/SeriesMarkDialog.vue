<script setup lang="ts">
import { useAppState } from "../../composables/useAppState";
import { t, tServer } from "../../i18n";
import DateField from "../DateField.vue";
import { todayInZone } from "../../time";

const { config, marks, library } = useAppState();

/** The local calendar day, the value of the manual status-date field. */
function today(): string {
  return todayInZone(config.config.value?.timer.timezone ?? "Europe/Berlin");
}

/** Choosing a status stamps today; the field below stays editable. */
function chooseStatus(value: string): void {
  const editor = marks.scopeEditor.value;
  if (!editor) return;
  if (editor.status === value) {
    editor.status = null;
    editor.status_at = null;
    return;
  }
  editor.status = value;
  editor.status_at = today();
}

/**
 * Rating and status for a whole series or one season. The write covers the
 * episodes that exist now; an episode recorded later starts unmarked.
 */
async function save(): Promise<void> {
  const editor = marks.scopeEditor.value;
  if (!editor) return;
  const saved = await marks.saveScopeEditor();
  if (!saved) return;
  // The rows show the marks from the API, so both lists are reloaded.
  void library.loadSeriesCatalog(true);
  if (library.seriesResult.value?.series) {
    void library.openSeriesEpisodes(library.seriesResult.value.series);
  }
  void library.loadLibrary();
}
</script>

<template>
  <v-dialog
    :model-value="marks.scopeEditor.value !== null"
    max-width="540"
    scrollable
    @update:model-value="(open) => { if (!open) marks.closeScopeEditor(); }"
  >
    <v-card v-if="marks.scopeEditor.value" class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span class="mark-editor-title">
          {{ t("Rating and status") }} · {{ marks.scopeEditor.value.label }}
        </span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="marks.closeScopeEditor()"
        />
      </v-card-title>

      <v-card-text class="dialog-body">
        <p class="scope-hint">
          {{
            t("Writes the rating and status to every episode of {target}.", {
              target: marks.scopeEditor.value.label,
            })
          }}
        </p>

        <div class="mark-editor">
          <div class="mark-row">
            <span class="mark-label">{{ t("Rating") }}</span>
            <div class="mark-controls">
              <v-btn
                v-for="stars in 5"
                :key="stars"
                size="small"
                variant="text"
                rounded="pill"
                :color="(marks.scopeEditor.value.rating ?? 0) >= stars ? 'primary' : undefined"
                :aria-label="`${stars}`"
                @click="
                  marks.scopeEditor.value.rating =
                    marks.scopeEditor.value.rating === stars ? null : stars
                "
              >
                <v-icon
                  :icon="
                    (marks.scopeEditor.value.rating ?? 0) >= stars
                      ? 'mdi-star'
                      : 'mdi-star-outline'
                  "
                />
              </v-btn>
            </div>
          </div>

          <div class="mark-row">
            <span class="mark-label">{{ t("Mark status") }}</span>
            <div class="mark-controls">
              <v-btn
                v-for="option in marks.MARK_EDITOR_STATUSES"
                :key="option.value"
                size="small"
                rounded="pill"
                :variant="marks.scopeEditor.value.status === option.value ? 'flat' : 'outlined'"
                :color="marks.scopeEditor.value.status === option.value ? 'primary' : undefined"
                @click="chooseStatus(option.value)"
              >
                {{ t(option.label) }}
              </v-btn>
            </div>
          </div>

          <DateField class="mark-status-date"
            v-if="marks.scopeEditor.value.status"
            :model-value="marks.scopeEditor.value.status_at ?? ''"
            :label="t('Status date')"
            @update:model-value="
              (value) => {
                if (marks.scopeEditor.value) marks.scopeEditor.value.status_at = value || null;
              }
            "
          />

          <v-alert
            v-if="marks.scopeEditor.value.error"
            type="error"
            variant="tonal"
            density="compact"
          >
            {{ tServer(marks.scopeEditor.value.error) }}
          </v-alert>
        </div>
      </v-card-text>

      <v-card-actions class="dialog-footer">
        <v-spacer />
        <v-btn variant="text" rounded="pill" @click="marks.closeScopeEditor()">{{ t("Close") }}</v-btn>
        <v-btn
          color="primary"
          variant="flat"
          rounded="pill"
          :loading="marks.scopeEditor.value.busy"
          @click="save()"
        >
          {{ t("Save") }}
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
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.mark-editor-title {
  min-width: 0;
  overflow-wrap: break-word;
  white-space: normal;
  line-height: 1.3;
}

.mark-editor {
  display: grid;
  gap: 16px;
}

.mark-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mark-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mark-label {
  min-width: 96px;
  color: var(--text-secondary);
  font-size: var(--text-sm);
  font-weight: 500;
}

.mark-status-date {
  margin-left: 104px;
  max-width: 220px;
}

.scope-hint {
  margin: 0 0 14px;
  color: var(--text-muted);
  font-size: var(--text-sm);
}
</style>
