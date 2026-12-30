<script setup lang="ts">
import { computed, watch } from "vue";
import type { RedundantExternal } from "../api";
import AiSearch from "../components/AiSearch.vue";
import TimerTable from "../components/TimerTable.vue";
import MultiFilterSelect from "../components/ui/MultiFilterSelect.vue";
import {
  ConfirmDialog,
  DataTable,
  FilterBar,
  RangeFilterChip,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  SubTabs,
  type DataTableColumn,
} from "../components/ui";
import { activeRange, activeValue, setFilters } from "../composables/activeFilters";
import { filterText } from "../composables/formatters";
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

const activeFilters = computed(() =>
  setFilters([
    activeValue(t("Channel"), timers.timerChannelFilter),
    activeRange(t("Timer start"), timers.timerFrom, timers.timerTo),
    activeRange(t("Duration"), timers.timerMinMinutes, timers.timerMaxMinutes, { unit: "min", more: true }),
    activeRange(t("Year"), timers.timerYearFrom, timers.timerYearTo, { more: true }),
    activeValue(t("Reason"), timers.timerReasonFilter, { more: true }),
  ]),
);

function tabCount(shown: number, all?: number): string {
  if (!timers.timersAvailable.value) return "?";
  return all !== undefined && timers.timerFilterActive.value ? `${shown} / ${all}` : String(shown);
}

const timerTabs = computed(() => [
  {
    value: "managed" as const,
    label: t("Managed · {count}", {
      count: tabCount(timers.openManaged.value.length, timers.openManagedAll.value.length),
    }),
  },
  {
    value: "external" as const,
    label: t("External · {count}", {
      count: tabCount(timers.openExternal.value.length, timers.openExternalAll.value.length),
    }),
  },
  {
    value: "caps" as const,
    label: t("Caps · {count}", { count: tabCount(timers.timerGroups.value.length) }),
  },
]);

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
    grow: true,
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
    grow: true,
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
    grow: true,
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
    grow: true,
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
      :title="t('Timers')"
      :help-text="t('Only confirmed app-managed timers are reconciled. Manual and legacy timers remain untouched.')"
    >
      <template #tabs>
        <SubTabs v-model="timers.timerList.value" :items="timerTabs" :label="t('Timer overview')" />
      </template>
    </SectionHeader>

    <v-card
      v-if="timers.timerList.value === 'managed' || timers.timerList.value === 'external'"
      class="content-card"
    >
      <AiSearch view="timers" :apply="timers.applyTimerFilters" />
      <FilterBar :active="activeFilters">
        <v-combobox
          :model-value="timers.timerTextFilter.value || null"
          @update:model-value="(value: string | null) => (timers.timerTextFilter.value = value ?? '')"
          :items="timers.timerTextSuggestionItems.value"
          :label="t('Title, subtitle or series')"
          clearable
          density="compact"
          hide-details
          class="filter-wide"
          @update:search="(value) => timers.refreshTimerSuggestions(value ?? '')"
        />
        <v-combobox
          v-model="timers.timerChannelFilter.value"
          :items="timers.timerChannels.value"
          :label="t('Channel')"
          clearable
          density="compact"
          hide-details
          class="filter-select"
        />
        <RangeFilterChip
          :label="t('Timer start')"
          kind="date"
          :from="timers.timerFrom.value"
          :to="timers.timerTo.value"
          @update:from="(value) => { timers.timerFrom.value = filterText(value); }"
          @update:to="(value) => { timers.timerTo.value = filterText(value); }"
        />
        <template #more>
          <RangeFilterChip
            :label="t('Duration')"
            kind="number"
            unit="min"
            :min="0"
            :step="1"
            :from="timers.timerMinMinutes.value"
            :to="timers.timerMaxMinutes.value"
            @update:from="(value) => { timers.timerMinMinutes.value = filterText(value); }"
            @update:to="(value) => { timers.timerMaxMinutes.value = filterText(value); }"
          />
          <RangeFilterChip
            :label="t('Year')"
            kind="number"
            :min="1888"
            :step="1"
            :from="timers.timerYearFrom.value"
            :to="timers.timerYearTo.value"
            @update:from="(value) => { timers.timerYearFrom.value = filterText(value); }"
            @update:to="(value) => { timers.timerYearTo.value = filterText(value); }"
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
        </template>
        <template #actions>
          <div class="filter-actions">
            <v-btn
              icon="mdi-filter-remove-outline"
              variant="text"
              size="small"
              :title="t('Clear filters')"
              :aria-label="t('Clear filters')"
              @click="timers.clearTimerFilters()"
            />
          </div>
        </template>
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
            <MultiFilterSelect
              :model-value="timers.timerTypeFilter.value === 'all' ? null : timers.timerTypeFilter.value"
              :items="planning.typeOptions.value"
              item-title="title"
              item-value="value"
              :label="t('Type')"
              :placeholder="t('All types')"
              density="compact"
              hide-details
              clearable
              class="type-filter"
              @update:model-value="timers.timerTypeFilter.value = $event ?? 'all'"
            />

            <v-btn size="small" variant="text" rounded="pill" @click="timers.deleteDuplicatesDialog.value = true">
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
            :disabled="!selectedTimer || (!selectedTimer.description && !selectedTimer.existing)"
            :title="
              selectedTimer
                ? selectedTimer.description || selectedTimer.existing
                  ? t('Description of this airing')
                  : t('No description available')
                : t('Select a row first')
            "
            @click="selectedTimer && dialogs.showTimerDescription(selectedTimer)"
          >
            {{ t("Desc") }}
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
            {{ t("Files") }}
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
            <span v-if="row.serviceDates.length">{{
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

    <!-- Remove duplicate managed timers dialog -->
    <ConfirmDialog
      v-model="timers.deleteDuplicatesDialog.value"
      :title="t('Remove duplicate timers?')"
      :message="t('Managed timers with the same channel, title and times are reduced to one each. Running recordings and external timers stay untouched.')"
      :confirm-label="t('Delete timers')"
      confirm-color="error"
      :loading="timers.deletingDuplicates.value"
      :max-width="520"
      @confirm="timers.onDeleteDuplicates()"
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
