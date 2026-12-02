<script setup lang="ts">
import { computed, watch } from "vue";
import type { RedundantExternal } from "../api";
import DateField from "../components/DateField.vue";
import TimerTable from "../components/TimerTable.vue";
import {
  ConfirmDialog,
  DataTable,
  FilterBar,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  type DataTableColumn,
} from "../components/ui";
import { useAppState } from "../composables/useAppState";
import { useRowSelection } from "../composables/useRowSelection";
import { t, tServer } from "../i18n";
import type { TimerMovieGroup } from "../timerPolicy";
import type { TimerRecord } from "../types";

const { core, config, timers, planning, dialogs, notifications } = useAppState();

type RedundantExample = RedundantExternal["examples"][number];

const timezone = computed(
  () => core.status.value?.timezone ?? config.config.value?.timer.timezone ?? "Europe/Berlin",
);

function timerRowKey(timer: TimerRecord): string {
  return timer.guid || timer.timer_id;
}

const activeTimerRows = computed<readonly TimerRecord[]>(() => {
  if (timers.timerList.value === "managed") return timers.openManaged.value;
  if (timers.timerList.value === "external") return timers.openExternal.value;
  return [];
});

const timerSelection = useRowSelection<TimerRecord>(() => activeTimerRows.value, timerRowKey);
const selectedTimer = timerSelection.selectedRow;

watch(
  [() => timers.timerList.value, () => timers.timerTypeFilter.value, () => timers.timerFilters.value],
  () => timerSelection.clear(),
);

const redundantColumns = computed<DataTableColumn<RedundantExample>[]>(() => [
  {
    key: "title",
    label: t("Timer"),
    sortBy: (row) => row.title || null,
  },
  {
    key: "start",
    label: t("Start"),
    nowrap: true,
    sortBy: (row) => {
      const ms = Date.parse(row.start);
      return Number.isFinite(ms) ? ms : null;
    },
  },
  {
    key: "reason",
    label: t("Why it is redundant"),
    sortBy: (row) => tServer(row.reason) || null,
  },
]);

function capStateLabel(group: TimerMovieGroup): string {
  if (!group.identityKnown) return t("Identity unresolved");
  if (group.cap === null) return t("Cap unavailable");
  if (group.openCount > group.cap) return t("Over cap");
  if (group.openCount === group.cap) return t("At cap");
  return t("Within cap");
}

function capTone(group: TimerMovieGroup): "warning" | "error" | "success" {
  if (!group.identityKnown) return "warning";
  if (group.cap !== null && group.openCount > group.cap) return "error";
  return "success";
}

const capColumns = computed<DataTableColumn<TimerMovieGroup>[]>(() => [
  {
    key: "label",
    label: t("Movie identity"),
    sortBy: (row) => row.label || null,
  },
  {
    key: "openCount",
    label: t("Open timers / cap"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.openCount,
  },
  {
    key: "serviceDates",
    label: t("Service dates"),
    sortBy: (row) => row.serviceDates[0] || null,
  },
  {
    key: "state",
    label: t("Policy state"),
    nowrap: true,
    sortBy: (row) => capStateLabel(row),
  },
]);
</script>

<template>
  <div class="view-stack timers-view">
    <SectionHeader
      :title="t('Scheduled timers')"
      :eyebrow="t('Live DVBMS timer list')"
      :help-text="t('Only confirmed app-managed timers are reconciled. Manual and legacy timers remain untouched.')"
    >
      <template #actions>
        <StatusPill tone="neutral">
          {{
            t("{managed} managed · {external} external", {
              managed: timers.timers.value.managed.length,
              external: timers.timers.value.external.length,
            })
          }}
        </StatusPill>
      </template>
    </SectionHeader>

    <v-card
      v-if="timers.timerList.value === 'managed' || timers.timerList.value === 'external'"
      class="content-card"
    >
      <FilterBar>
        <v-combobox
          v-model="timers.timerChannelFilter.value"
          :items="timers.timerChannels.value"
          :label="t('Channel')"
          clearable
          density="compact"
          hide-details
          class="filter-select"
        />
        <v-combobox
          v-model="timers.timerTextFilter.value"
          :items="timers.timerTextSuggestionItems.value"
          :label="t('Title, subtitle or series')"
          clearable
          density="compact"
          hide-details
          class="filter-wide"
          @update:search="(value) => timers.refreshTimerSuggestions(value ?? '')"
        />
        <DateField v-model="timers.timerFrom.value" :label="t('From')" class="filter-date" />
        <DateField v-model="timers.timerTo.value" :label="t('To')" class="filter-date" />
        <v-text-field
          v-model="timers.timerMinMinutes.value"
          type="number"
          min="0"
          suffix="min"
          :label="t('Duration from')"
          class="filter-narrow"
          density="compact"
          hide-details
        />
        <v-text-field
          v-model="timers.timerMaxMinutes.value"
          type="number"
          min="0"
          suffix="min"
          :label="t('Duration to')"
          class="filter-narrow"
          density="compact"
          hide-details
        />
        <v-text-field
          v-model="timers.timerYearFrom.value"
          type="number"
          min="1888"
          :label="t('Year from')"
          class="filter-year"
          density="compact"
          hide-details
          clearable
        />
        <v-text-field
          v-model="timers.timerYearTo.value"
          type="number"
          min="1888"
          :label="t('Year to')"
          class="filter-year"
          density="compact"
          hide-details
          clearable
        />
        <v-combobox
          v-model="timers.timerReasonFilter.value"
          :items="timers.timerReasons.value"
          :label="t('Reason')"
          clearable
          density="compact"
          hide-details
          class="filter-field"
        />
        <div class="filter-actions">
          <v-btn
            icon="mdi-filter-remove-outline"
            variant="text"
            size="small"
            :disabled="!timers.timerFilterActive.value"
            :title="t('Clear filters')"
            :aria-label="t('Clear filters')"
            @click="timers.clearTimerFilters()"
          />
        </div>
      </FilterBar>
      <p class="filter-note muted small-note">
        {{
          t("{selected} of {total} open timers match.", {
            selected: timers.selectedTimers.value.length,
            total: timers.timerBaseCount.value,
          })
        }}
        <template v-if="timers.timerFilterActive.value">
          {{ t("The switch above shows matching / total.") }}
        </template>
        {{ t("Channel, title and reason offer the values in use and also accept typed text.") }}
      </p>
    </v-card>

    <div
      v-if="!timers.timersAvailable.value || timers.unreportedCount.value || planning.exclusionError.value || planning.exclusionNotice.value"
      class="alert-row"
    >
      <v-alert
        v-if="!timers.timersAvailable.value"
        type="warning"
        variant="tonal"
        density="compact"
      >
        <div class="run-error-title">{{ t("The timer list could not be read") }}</div>
        <div class="muted small-note">{{ tServer(notifications.apiErrors.value.timers) }}</div>
        <div class="muted small-note">
          {{ t('The counts above show "?" until a refresh succeeds. Reload once the running cycle has finished.') }}
        </div>
      </v-alert>

      <v-alert
        v-if="timers.unreportedCount.value"
        type="warning"
        variant="tonal"
        density="compact"
      >
        <div class="run-error-title">
          {{ t("{count} managed timer(s) carry no recorded reason", { count: timers.unreportedCount.value }) }}
        </div>
        <div class="muted small-note">
          {{
            t("The journal entry for these timers could not be matched: DVBMS reissued their ids, so the stored reason is not found. Deleting and recreating them restores it. The count uses the same lookup as the deletion, so both always agree.")
          }}
        </div>
        <v-btn size="small" variant="text" rounded="pill" class="purge-button" @click="timers.confirmPurge.value = true">
          {{ t("Delete and recreate") }}
        </v-btn>
      </v-alert>

      <v-alert
        v-if="planning.exclusionError.value"
        type="error"
        variant="tonal"
        density="compact"
      >
        {{ tServer(planning.exclusionError.value) }}
      </v-alert>
      <v-alert
        v-if="planning.exclusionNotice.value"
        type="info"
        variant="tonal"
        density="compact"
      >
        {{ planning.exclusionNotice.value }}
      </v-alert>
    </div>

    <!-- Redundant foreign timers panel -->
    <v-card v-if="timers.timerList.value === 'external'" class="content-card table-card">
      <div class="table-card-header">
        <div class="table-card-title">
          <h3>{{ t("Redundant foreign timers") }}</h3>
          <StatusPill
            v-if="timers.redundantExternal.value"
            :tone="timers.redundantExternal.value.count ? 'warning' : 'success'"
          >
            {{ timers.redundantExternal.value.count }}
          </StatusPill>
        </div>
        <div class="timer-header-controls">
          <v-btn
            size="small"
            variant="text"
            rounded="pill"
            :loading="timers.checkingRedundant.value"
            @click="timers.onCheckRedundant()"
          >
            {{ t("Check") }}
          </v-btn>
          <v-btn
            v-if="timers.redundantExternal.value && timers.redundantExternal.value.count"
            color="warning"
            variant="tonal"
            size="small"
            rounded="pill"
            :loading="timers.deletingRedundant.value"
            @click="timers.deleteRedundantDialog.value = true"
          >
            {{ t("Delete {count} timer(s)", { count: timers.redundantExternal.value.count }) }}
          </v-btn>
          <v-btn
            size="small"
            variant="text"
            rounded="pill"
            color="error"
            :loading="timers.deletingExternal.value"
            :disabled="!timers.openExternalAll.value.length"
            @click="timers.deleteExternalDialog.value = true"
          >
            {{ t("Delete all {count}", { count: timers.openExternalAll.value.length }) }}
          </v-btn>
        </div>
      </div>

      <div class="redundant-note">
        <p class="muted small-note">
          {{
            t("A foreign timer is redundant when a managed timer already records the same broadcast, or when the library holds that recording in a quality that passes the policy.")
          }}
        </p>
        <p v-if="timers.redundantExternal.value && !timers.redundantExternal.value.count" class="muted small-note">
          {{ t("No redundant foreign timer found.") }}
        </p>
        <p v-else-if="timers.redundantExternal.value && timers.redundantExternal.value.count" class="muted small-note">
          <strong>{{ timers.redundantExternal.value.count }}</strong>
          {{ t("foreign timer(s) would record something that is already there.") }}
        </p>
      </div>

      <DataTable
        v-if="timers.redundantExternal.value && timers.redundantExternal.value.count"
        :rows="timers.redundantExternal.value.examples"
        :columns="redundantColumns"
        row-key="timer_id"
        paginated
        :default-page-size="25"
      >
        <template #cell-title="{ row }">
          <div class="dt-title">{{ row.title }}</div>
        </template>
        <template #cell-start="{ row }">
          <span class="dt-date">{{ core.formatDate(row.start) }}</span>
        </template>
        <template #cell-reason="{ row }">
          <span class="muted small-note">{{ tServer(row.reason) }}</span>
        </template>
      </DataTable>
    </v-card>

    <v-card class="content-card table-card">
      <div class="table-card-header timers-card-header">
        <div class="timers-header-top">
          <div class="table-card-title">
            <h3>{{ timers.timerListTitle.value }}</h3>
            <StatusPill tone="neutral">
              {{
                timers.timerList.value === "managed"
                  ? timers.timersAvailable.value
                    ? timers.openManaged.value.length
                    : "?"
                  : timers.timerList.value === "external"
                    ? timers.timersAvailable.value
                      ? timers.openExternal.value.length
                      : "?"
                    : timers.timersAvailable.value
                      ? timers.timerGroups.value.length
                      : "?"
              }}
            </StatusPill>
          </div>

          <div class="timer-header-controls">
            <v-select
              v-model="timers.timerTypeFilter.value"
              :items="planning.typeOptions.value"
              item-title="title"
              item-value="value"
              :label="t('Type')"
              density="compact"
              hide-details
              class="type-filter"
            />

            <div class="segmented" role="tablist" :aria-label="t('Timer overview')">
              <button
                type="button"
                role="tab"
                :aria-selected="timers.timerList.value === 'managed'"
                :class="['segmented-btn', { active: timers.timerList.value === 'managed' }]"
                @click="timers.timerList.value = 'managed'"
              >
                {{
                  t("Managed · {count}", {
                    count: timers.timersAvailable.value ? timers.openManaged.value.length : "?",
                  })
                }}<template v-if="timers.timersAvailable.value && timers.timerFilterActive.value">
                  / {{ timers.openManagedAll.value.length }}</template
                >
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="timers.timerList.value === 'external'"
                :class="['segmented-btn', { active: timers.timerList.value === 'external' }]"
                @click="timers.timerList.value = 'external'"
              >
                {{
                  t("External · {count}", {
                    count: timers.timersAvailable.value ? timers.openExternal.value.length : "?",
                  })
                }}<template v-if="timers.timersAvailable.value && timers.timerFilterActive.value">
                  / {{ timers.openExternalAll.value.length }}</template
                >
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="timers.timerList.value === 'caps'"
                :class="['segmented-btn', { active: timers.timerList.value === 'caps' }]"
                @click="timers.timerList.value = 'caps'"
              >
                {{
                  t("Caps · {count}", {
                    count: timers.timersAvailable.value ? timers.timerGroups.value.length : "?",
                  })
                }}
              </button>
            </div>

            <v-btn size="small" variant="text" rounded="pill" @click="timers.onDeleteDuplicates()">
              {{ t("Remove duplicate timers") }}
            </v-btn>
          </div>
        </div>

        <template v-if="timers.timerList.value === 'managed' || timers.timerList.value === 'external'">
          <p class="table-select-hint">{{ t("Click on row to select") }}</p>
          <div class="table-header-actions">
          <RowActionBtn
            tone="primary"
            icon="mdi-play"
            :disabled="!selectedTimer || !(selectedTimer.play ?? []).length"
            :title="
              selectedTimer
                ? (selectedTimer.play ?? []).length
                  ? selectedTimer.existing || ''
                  : t('No playback target is configured')
                : t('Select a row first')
            "
            @click="selectedTimer && core.play(selectedTimer)"
          >
            {{ t("Play") }}
          </RowActionBtn>
          <RowActionBtn
            tone="neutral"
            icon="mdi-text-box-outline"
            :disabled="!selectedTimer || !selectedTimer.description"
            :title="
              selectedTimer
                ? selectedTimer.description
                  ? t('Description of this airing')
                  : t('No description available')
                : t('Select a row first')
            "
            @click="
              selectedTimer &&
              selectedTimer.description &&
              dialogs.showTimerDescription(selectedTimer)
            "
          >
            {{ t("DESC") }}
          </RowActionBtn>
          <RowActionBtn
            tone="neutral"
            icon="mdi-file-document-multiple-outline"
            :disabled="!selectedTimer || !selectedTimer.existing"
            :title="
              selectedTimer
                ? selectedTimer.existing || t('The library holds no copy of this recording')
                : t('Select a row first')
            "
            @click="selectedTimer && selectedTimer.existing && dialogs.openSidecars(selectedTimer.existing)"
          >
            {{ t("RECINFO") }}
          </RowActionBtn>
          <RowActionBtn
            tone="error"
            icon="mdi-minus-circle-outline"
            :disabled="!selectedTimer"
            :title="selectedTimer ? t('Exclude') : t('Select a row first')"
            @click="selectedTimer && timers.onExcludeTimer(selectedTimer)"
          >
            {{ t("Exclude") }}
          </RowActionBtn>
          </div>
        </template>
      </div>

      <!-- Managed timers (own independent sort state) -->
      <TimerTable
        v-if="timers.timerList.value === 'managed'"
        key="managed-timers"
        :items="timers.openManaged.value"
        :timezone="timezone"
        :show-status="false"
        :active-key="timerSelection.selectedKey.value"
        paginated
        :default-page-size="50"
        @row-click="timerSelection.toggle"
        @update:page="timerSelection.clear"
        @update:page-size="timerSelection.clear"
      />

      <!-- External timers (own independent sort state) -->
      <TimerTable
        v-else-if="timers.timerList.value === 'external'"
        key="external-timers"
        :items="timers.openExternal.value"
        :timezone="timezone"
        :show-status="false"
        :active-key="timerSelection.selectedKey.value"
        paginated
        :default-page-size="50"
        @row-click="timerSelection.toggle"
        @update:page="timerSelection.clear"
        @update:page-size="timerSelection.clear"
      />

      <!-- Per-movie cap and date coverage -->
      <template v-else>
        <div class="cap-note-bar">
          <p class="muted small-note">
            {{
              t("Managed and external timers count toward the cap. Date coverage uses DVBMS service dates; unresolved movie identities are shown as unknown.")
            }}
          </p>
        </div>
        <DataTable
          :rows="timers.timerGroups.value"
          :columns="capColumns"
          row-key="id"
          paginated
          :default-page-size="50"
          :empty-text="t('No active or future timers.')"
        >
          <template #cell-label="{ row }">
            <div class="dt-title">{{ row.label }}</div>
          </template>

          <template #cell-openCount="{ row }">
            <StatusPill :tone="capTone(row)">
              {{ row.openCount }} / {{ row.identityKnown ? row.cap ?? t("unknown") : t("unknown") }}
            </StatusPill>
          </template>

          <template #cell-serviceDates="{ row }">
            <span v-if="row.serviceDates.length" class="dt-date">{{
              row.serviceDates.join(", ")
            }}</span>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-state="{ row }">
            {{ capStateLabel(row) }}
          </template>
        </DataTable>
      </template>
    </v-card>

    <!-- Purge unreported managed timers dialog -->
    <ConfirmDialog
      v-model="timers.confirmPurge.value"
      :title="t('Delete {count} timer(s) without a reason?', { count: timers.unreportedCount.value })"
      :message="t('Each managed timer is removed through the journaled delete path. Nothing runs after this click: the next scheduled cycle plans the airings that are still wanted again, this time with their reason.')"
      :confirm-label="t('Delete')"
      confirm-color="warning"
      :loading="timers.purging.value"
      :max-width="460"
      @confirm="timers.onPurgeUnreported()"
    />

    <!-- Delete all external timers dialog -->
    <ConfirmDialog
      v-model="timers.deleteExternalDialog.value"
      :title="t('Delete all {count} external timers?', { count: timers.openExternalAll.value.length })"
      :message="t('These timers were not created by this service. They come from saved searches or from another client, and DVBMS cannot recreate them. The next reconciliation schedules the airings your rules want as managed timers again.')"
      :confirm-label="t('Delete timers')"
      confirm-color="error"
      :loading="timers.deletingExternal.value"
      :max-width="540"
      @confirm="timers.onDeleteAllExternal()"
    />

    <!-- Delete redundant external timers dialog -->
    <ConfirmDialog
      v-model="timers.deleteRedundantDialog.value"
      :title="t('Delete {count} external timer(s)?', { count: timers.redundantExternal.value?.count ?? '' })"
      :message="t('These timers were not created by this service — they come from saved searches in DVBMS. They are listed because a managed timer already records the same broadcast, or because the library holds that recording in a quality that passes the policy. Deleting them is not reversible here; DVBMS cannot recreate them.')"
      :confirm-label="t('Delete timers')"
      confirm-color="error"
      :loading="timers.deletingRedundant.value"
      :max-width="520"
      @confirm="timers.onDeleteRedundant()"
    />
  </div>
</template>

<style scoped>
.timers-card-header {
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
}

.timers-header-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
}

.table-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.timer-header-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.type-filter {
  width: 155px;
  min-width: 155px;
  flex: 0 0 auto;
}

.redundant-note,
.cap-note-bar {
  padding: 12px 22px;
  display: grid;
  gap: 4px;
  border-bottom: 1px solid var(--border-subtle);
}
</style>
