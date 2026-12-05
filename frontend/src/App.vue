<script setup lang="ts">
import { computed, watch, type Component } from "vue";
import { useTheme as useVuetifyTheme } from "vuetify";
import AuthGate from "./components/AuthGate.vue";
import UserAdmin from "./components/UserAdmin.vue";
import {
  DescriptionDialog,
  RunDetailDialog,
  SidecarDialog,
  ValueListDialog,
} from "./components/dialogs";
import MarkEditorDialog from "./components/dialogs/MarkEditorDialog.vue";
import SeriesMarkDialog from "./components/dialogs/SeriesMarkDialog.vue";
import AppTopbar from "./components/layout/AppTopbar.vue";
import RunBand from "./components/layout/RunBand.vue";
import { ConfirmDialog } from "./components/ui";
import { provideAppState } from "./composables/useAppState";
import { AREA_LABELS } from "./composables/useCoreData";
import { useTheme } from "./composables/useTheme";
import { t, tServer } from "./i18n";
import ChatView from "./views/ChatView.vue";
import ConfigView from "./views/ConfigView.vue";
import HistoryView from "./views/HistoryView.vue";
import HousekeepingView from "./views/HousekeepingView.vue";
import LibraryView from "./views/LibraryView.vue";
import LogView from "./views/LogView.vue";
import MovieDbView from "./views/MovieDbView.vue";
import OverviewView from "./views/OverviewView.vue";
import PlanningView from "./views/PlanningView.vue";
import TimersView from "./views/TimersView.vue";

const { core, config, dialogs, notifications } = provideAppState();
const { resolvedTheme } = useTheme();
const vuetifyTheme = useVuetifyTheme();

watch(
  resolvedTheme,
  (theme) => {
    vuetifyTheme.global.name.value = theme === "dark" ? "aviorDark" : "aviorLight";
  },
  { immediate: true },
);

const TAB_COMPONENTS: Record<string, Component> = {
  overview: OverviewView,
  configuration: ConfigView,
  library: LibraryView,
  "movie-db": MovieDbView,
  clean: HousekeepingView,
  decisions: PlanningView,
  timers: TimersView,
  users: UserAdmin,
  chat: ChatView,
  log: LogView,
  history: HistoryView,
};

const activeTabComponent = computed<Component>(
  () => TAB_COMPONENTS[core.activeTab.value] ?? OverviewView,
);

function onApplyValues(values: string[]): void {
  dialogs.valueDraft.value = values;
  dialogs.applyValues();
}

function onSuggestValues(payload: {
  description: string;
  pattern: string;
  examples: { text: string; match: boolean }[];
}): void {
  dialogs.assistDescription.value = payload.description;
  dialogs.assistExamples.value = payload.examples;
  void dialogs.onSuggestRegex();
}
</script>

<template>
  <div v-if="!core.authReady.value" class="boot-overlay">
    <div class="boot-card boot-card--compact">
      <v-progress-circular indeterminate color="primary" size="28" width="3" />
      <strong>{{ t("Loading the data") }}</strong>
    </div>
  </div>

  <AuthGate
    v-else-if="!core.session.value || core.session.value.must_change_password"
    @signed-in="core.onSignedIn"
  />

  <v-app v-else class="avior-app">
    <v-main class="avior-main">
      <div class="app-frame">
        <AppTopbar />

        <nav class="nav-strip" :aria-label="t('Primary navigation')">
          <div class="nav-strip__inner">
            <v-tabs
              v-model="core.activeTab.value"
              class="section-tabs"
              color="primary"
              slider-color="primary"
              align-tabs="start"
              show-arrows
            >
              <v-tab
                v-for="tab in core.visibleTabs.value"
                :key="tab.value"
                :value="tab.value"
                :prepend-icon="tab.icon"
              >
                {{ t(tab.title) }}
              </v-tab>
            </v-tabs>
          </div>
        </nav>

        <main class="page-main">
          <RunBand />

          <v-alert
            v-if="notifications.problemList.value.length"
            class="message-alert"
            type="warning"
            variant="tonal"
            density="comfortable"
          >
            <div class="alert-title">{{ t("Some service data could not be refreshed.") }}</div>
            <div
              v-for="problem in notifications.problemList.value"
              :key="problem.area"
              class="alert-line"
            >
              <strong>{{ t(AREA_LABELS[problem.area] ?? problem.area) }}:</strong> {{ tServer(problem.message) }}
              <span v-if="core.lastUpdated.value[problem.area]">
                {{ t("Last successful refresh: {when}.", { when: core.formatDate(core.lastUpdated.value[problem.area]) }) }}
              </span>
              <span v-else> {{ t("No successful response yet.") }}</span>
            </div>
          </v-alert>

          <v-snackbar
            v-model="notifications.actionSnackbar.value"
            :color="notifications.actionError.value ? 'error' : 'success'"
            :timeout="notifications.notice.value.timeout"
            location="top"
          >
            {{ notifications.actionMessage.value }}
          </v-snackbar>

          <v-alert
            v-if="config.successMessage.value"
            class="message-alert"
            type="success"
            variant="tonal"
            closable
            @click:close="config.successMessage.value = ''"
          >
            {{ config.successMessage.value }}
          </v-alert>

          <v-alert
            v-if="core.status.value?.last_error"
            type="error"
            variant="tonal"
            class="run-error"
            density="compact"
          >
            <div class="run-error-title">{{ tServer(core.status.value.last_error) }}</div>
            <v-expansion-panels
              v-if="core.status.value.last_error_detail"
              variant="accordion"
              class="error-detail"
            >
              <v-expansion-panel :title="t('Details')" elevation="0">
                <v-expansion-panel-text>
                  <pre class="error-trace">{{ core.status.value.last_error_detail }}</pre>
                </v-expansion-panel-text>
              </v-expansion-panel>
            </v-expansion-panels>
          </v-alert>

          <v-overlay :model-value="core.initialLoading.value" class="boot-overlay" persistent>
            <div class="boot-card">
              <div class="boot-head">
                <v-progress-circular indeterminate color="primary" size="28" width="3" />
                <div class="boot-text">
                  <strong>{{ t("Loading the data") }}</strong>
                  <span class="muted small-note">
                    {{ t("Each line is one area; a failure stays readable here and in the log.") }}
                  </span>
                </div>
              </div>
              <ul class="boot-list">
                <li
                  v-for="area in core.bootAreas.value"
                  :key="area.key"
                  :class="`boot-line-${area.state}`"
                >
                  <v-icon
                    :icon="
                      area.state === 'done'
                        ? 'mdi-check-circle-outline'
                        : area.state === 'error'
                          ? 'mdi-alert-circle-outline'
                          : 'mdi-progress-clock'
                    "
                    size="14"
                  />
                  <span class="boot-area">{{ area.label }}</span>
                  <span class="boot-meta">{{ area.state === "loading" ? "…" : `${area.ms} ms` }}</span>
                  <span v-if="area.error" class="boot-error">{{ tServer(area.error) }}</span>
                </li>
              </ul>
            </div>
          </v-overlay>

          <div class="content-window">
            <component :is="activeTabComponent" />
          </div>

          <footer class="page-footer">
            <span>{{ t("Last refresh: {when}", { when: core.formatDate(core.lastUpdated.value.status) }) }}</span>
            <span>{{ t("Automatic timer policy · Europe/Berlin configurable · media mounted read-only") }}</span>
          </footer>
        </main>
      </div>

      <MarkEditorDialog />
      <SeriesMarkDialog />

      <SidecarDialog
        v-model="dialogs.sidecarOpen.value"
        :path="dialogs.sidecarPath.value"
        :kinds="dialogs.sidecarKinds.value"
        :active-kind="dialogs.sidecarKind.value"
        :text="dialogs.sidecarText.value"
        :loading="dialogs.sidecarLoading.value"
        :error="dialogs.sidecarError.value"
        :library="dialogs.sidecarLibrary.value"
        @select-kind="dialogs.showSidecar"
      />

      <DescriptionDialog
        :model-value="dialogs.timerDescription.value !== null"
        :title="dialogs.timerDescription.value?.title ?? ''"
        :subtitle="dialogs.timerDescription.value?.subtitle ?? ''"
        :text="dialogs.timerDescription.value?.text ?? ''"
        @update:model-value="(open) => { if (!open) dialogs.closeDescription(); }"
      />

      <ValueListDialog
        v-model="dialogs.valueDialog.value"
        :rule-id="dialogs.valueDialogRule.value?.id ?? ''"
        :values="dialogs.valueDraft.value"
        :assist-loading="dialogs.assistLoading.value"
        :assist-error="dialogs.assistError.value"
        :assist-result="dialogs.assistResult.value"
        @apply="onApplyValues"
        @suggest="onSuggestValues"
      />

      <RunDetailDialog
        v-model="dialogs.runDialog.value"
        :run="dialogs.runDetail.value"
        :loading="dialogs.runLoading.value"
        :timezone="config.config.value?.timer.timezone ?? 'Europe/Berlin'"
      />

      <ConfirmDialog
        :model-value="notifications.confirmState.value.open"
        :title="notifications.confirmState.value.title"
        :message="notifications.confirmState.value.message"
        :confirm-label="notifications.confirmState.value.confirmLabel"
        :cancel-label="notifications.confirmState.value.cancelLabel"
        :confirm-color="notifications.confirmState.value.color"
        :persistent="notifications.confirmState.value.persistent"
        :loading="notifications.confirmState.value.loading"
        @update:model-value="(open) => { if (!open) notifications.confirmCancel(); }"
        @confirm="notifications.confirmAccept()"
        @cancel="notifications.confirmCancel()"
      />

      <ConfirmDialog
        v-model="config.leaveDialog.value"
        :title="
          t(
            config.leaveTarget.value === 'edit'
              ? 'Stop editing and discard your changes?'
              : 'Save your changes before leaving?',
          )
        "
        :message="
          t(
            config.leaveTarget.value === 'edit'
              ? 'Turning the editor off reloads the file from disk and drops what you typed.'
              : 'The configuration has unsaved changes. Saving applies them to the file and keeps them; discarding reloads the file and drops what you typed.',
          )
        "
        :cancel-label="t('Stay here')"
        :confirm-label="
          t(config.leaveTarget.value === 'edit' ? 'Save and stop editing' : 'Save and leave')
        "
        :loading="config.saving.value"
        persistent
        @cancel="config.pendingTab.value = null"
        @confirm="config.onLeaveSaving()"
      >
        <template #extra-actions>
          <v-btn
            variant="text"
            color="error"
            :disabled="config.saving.value"
            @click="config.onLeaveDiscarding()"
          >
            {{
              t(
                config.leaveTarget.value === "edit"
                  ? "Discard and stop editing"
                  : "Discard and leave",
              )
            }}
          </v-btn>
        </template>
      </ConfirmDialog>
    </v-main>
  </v-app>
</template>

<style scoped>
.avior-app,
.avior-main {
  background: var(--bg-sidebar, var(--bg));
  color: var(--text-primary, var(--ink));
}

.app-frame {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-sidebar, var(--bg));
  overflow-x: clip;
}

.nav-strip {
  min-height: 46px;
  background: var(--bg-canvas, var(--surface));
  border-bottom: 1px solid var(--border-subtle, var(--border));
  max-width: 100%;
  overflow: hidden;
}

.nav-strip__inner {
  max-width: 1520px;
  margin: 0 auto;
  padding: 0 24px;
}

.nav-strip :deep(.section-tabs) {
  border-bottom: 0;
  margin: 0;
}

.nav-strip :deep(.v-slide-group__content) {
  gap: 4px;
}

.nav-strip :deep(.v-tab.v-btn) {
  height: 46px;
  min-height: 46px;
  padding: 0 14px;
  margin: 0;
  font-size: 13.5px;
  font-weight: 500;
  text-transform: none;
  letter-spacing: -0.005em;
  color: var(--text-secondary, var(--ink-secondary));
}

.nav-strip :deep(.v-tab.v-btn:first-child) {
  padding-left: 12px;
}

.nav-strip :deep(.v-tab.v-tab--selected) {
  color: var(--accent, var(--brand));
  font-weight: 600;
}

.nav-strip :deep(.v-tab__slider) {
  height: 2px;
  background: var(--accent, var(--brand));
}

.page-main {
  flex: 1 1 auto;
  width: 100%;
  max-width: 1520px;
  margin: 0 auto;
  padding: 20px 24px 32px;
  min-width: 0;
}

.boot-card--compact {
  display: flex;
  align-items: center;
  gap: 14px;
}

@media (max-width: 720px) {
  .nav-strip__inner {
    padding: 0 14px;
  }

  .page-main {
    padding: 14px 14px 24px;
  }
}

@media (max-width: 480px) {
  .nav-strip :deep(.v-tab.v-btn) {
    padding: 0 10px;
    font-size: 13px;
  }

  .nav-strip :deep(.v-tab.v-btn:first-child) {
    padding-left: 10px;
  }
}
</style>
