<script setup lang="ts">
import { useAppState } from "../composables/useAppState";
import { t, tServer } from "../i18n";

const { library } = useAppState();
</script>

<template>
  <v-dialog v-model="library.libraryMoveOpen.value" max-width="620" persistent>
    <v-card class="move-dialog-card">
      <v-card-title class="move-dialog-title">
        {{ t("Move {name}", { name: library.libraryMove.value?.label ?? "" }) }}
      </v-card-title>
      <v-card-text class="move-dialog-body">
        <p class="move-dialog-lead">
          {{
            library.libraryMove.value?.series
              ? t(
                  "Move this series directory or its indexed episodes and sidecars; other titles remain in place.",
                )
              : t(
                  "Move only this movie and its sidecar files; other titles remain in place.",
                )
          }}
        </p>
        <p v-if="!library.libraryMove.value?.series" class="muted small-note move-dialog-note">
          {{
            t("Selected recordings: {count}", {
              count: library.libraryMove.value?.sources.length ?? 0,
            })
          }}
        </p>
        <p v-else class="muted small-note move-dialog-note">
          {{
            t("All indexed episodes are included, even when the series exceeds the current page.")
          }}
        </p>
        <v-select
          v-model="library.libraryMoveTarget.value"
          :items="library.libraryMoveTargets.value"
          :label="t('Destination directory')"
          :loading="library.libraryMoveLoading.value"
          :disabled="
            library.libraryMoveLoading.value ||
            library.libraryMoveSaving.value ||
            !library.libraryMoveTargets.value.length
          "
          density="compact"
          hide-details="auto"
        />
        <v-alert
          v-if="library.libraryMoveError.value"
          type="error"
          variant="tonal"
          density="compact"
        >
          {{ tServer(library.libraryMoveError.value) }}
        </v-alert>
      </v-card-text>
      <v-card-actions class="move-dialog-actions">
        <v-btn
          variant="outlined"
          rounded="pill"
          :disabled="library.libraryMoveSaving.value"
          @click="library.libraryMoveOpen.value = false"
        >
          {{ t("Cancel") }}
        </v-btn>
        <v-spacer />
        <v-btn
          color="primary"
          variant="flat"
          rounded="pill"
          :loading="library.libraryMoveSaving.value"
          :disabled="library.libraryMoveLoading.value || !library.libraryMoveTarget.value"
          @click="library.applyLibraryMove"
        >
          {{ t("Move") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.move-dialog-card {
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  overflow: hidden;
}

.move-dialog-title {
  padding: 18px 24px 14px;
  border-bottom: 1px solid var(--border-subtle);
  font-size: var(--text-lg);
  font-weight: 650;
  line-height: 1.35;
  white-space: normal;
  color: var(--text-primary);
}

.move-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 24px !important;
}

.move-dialog-lead,
.move-dialog-note {
  margin: 0;
}

.move-dialog-actions {
  padding: 14px 24px 18px;
  border-top: 1px solid var(--border-subtle);
  gap: 10px;
}
</style>
