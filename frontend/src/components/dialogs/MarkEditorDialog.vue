<script setup lang="ts">
import { useAppState } from "../../composables/useAppState";
import { t, tServer } from "../../i18n";

const { core, marks } = useAppState();
</script>

<template>
  <v-dialog
    :model-value="marks.markEditor.value !== null"
    max-width="540"
    scrollable
    @update:model-value="(open) => { if (!open) marks.closeMarkEditor(); }"
  >
    <v-card v-if="marks.markEditor.value" class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span class="mark-editor-title">
          {{ t("Rating, status and note") }} · {{ marks.markEditor.value.name }}
        </span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="marks.closeMarkEditor()"
        />
      </v-card-title>

      <v-card-text class="dialog-body">
        <div v-if="marks.markEditor.value.loading" class="mark-editor-loading">
          <v-progress-circular indeterminate color="primary" size="22" width="2" />
          <span>{{ t("Loading…") }}</span>
        </div>

        <div v-else class="mark-editor">
          <div class="mark-row">
            <span class="mark-label">{{ t("Rating") }}</span>
            <div class="mark-controls">
              <v-btn
                v-for="stars in 5"
                :key="stars"
                size="small"
                variant="text"
                rounded="pill"
                :color="(marks.markEditor.value.rating ?? 0) >= stars ? 'primary' : undefined"
                :aria-label="`${stars}`"
                @click="
                  marks.markEditor.value.rating =
                    marks.markEditor.value.rating === stars ? null : stars
                "
              >
                <v-icon
                  :icon="
                    (marks.markEditor.value.rating ?? 0) >= stars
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
                :variant="marks.markEditor.value.status === option.value ? 'flat' : 'outlined'"
                :color="marks.markEditor.value.status === option.value ? 'primary' : undefined"
                @click="
                  marks.markEditor.value.status =
                    marks.markEditor.value.status === option.value ? null : option.value
                "
              >
                {{ t(option.label) }}
              </v-btn>
            </div>
          </div>

          <p
            v-if="marks.markEditor.value.status && marks.markEditor.value.status_at"
            class="mark-status-date"
          >
            {{ t("Marked on") }} {{ core.formatDate(marks.markEditor.value.status_at) }}
          </p>

          <v-textarea
            v-model="marks.markEditor.value.note"
            :label="t('Note')"
            rows="3"
            density="compact"
            hide-details
          />

          <v-alert
            v-if="marks.markEditor.value.error"
            type="error"
            variant="tonal"
            density="compact"
          >
            {{ tServer(marks.markEditor.value.error) }}
          </v-alert>
        </div>
      </v-card-text>

      <v-card-actions class="dialog-footer">
        <v-spacer />
        <v-btn variant="text" rounded="pill" @click="marks.closeMarkEditor()">{{ t("Close") }}</v-btn>
        <v-btn
          color="primary"
          variant="flat"
          rounded="pill"
          :disabled="marks.markEditor.value.loading"
          :loading="marks.markEditor.value.busy"
          @click="marks.saveMarkEditor()"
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

.mark-editor-loading {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 0;
  color: var(--text-secondary);
  font-size: var(--text-sm);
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
  margin: 0 0 8px 104px;
  color: var(--text-secondary);
  font-size: var(--text-sm);
}
</style>
