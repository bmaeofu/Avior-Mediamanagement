<script setup lang="ts">
import { computed } from "vue";
import DateField from "../components/DateField.vue";
import {
  ConfirmDialog,
  DataTable,
  FilterBar,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { actionColor, decisionKey, decisionRuntime } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import type { DecisionSortField } from "../composables/usePlanningState";
import { t, tServer } from "../i18n";
import { programmeMinutes } from "../timerPolicy";
import type { DecisionResult, ExcludedSeries, IncludeRow } from "../types";

const { core, planning, dialogs } = useAppState();

function toTone(color: string): StatusTone {
  if (
    color === "primary" ||
    color === "success" ||
    color === "warning" ||
    color === "error" ||
    color === "info" ||
    color === "secondary"
  ) {
    return color;
  }
  return "neutral";
}

function decisionRowKey(item: DecisionResult): string {
  return `${item.event.channel_id}-${item.event.event_id ?? ""}-${item.event.pdc ?? ""}-${item.event.start}`;
}

function originLabel(item: DecisionResult): string {
  if (item.origin === "llm") return t("LLM-derived");
  if (item.origin === "rules") return t("Deterministic rule");
  if (item.origin === "operator") return t("Operator override");
  if (item.origin === "series") return t("Same series as an included episode");
  if (item.origin === "library") return t("Series already in the library");
  return t("Unresolved");
}

function isRedundantDetail(
  pillText: string | null | undefined,
  detailText: string | null | undefined,
): boolean {
  const a = (pillText ?? "").trim().toLowerCase();
  const b = (detailText ?? "").trim().toLowerCase();
  return !b || (a !== "" && a === b);
}

function showRuleDetail(item: DecisionResult): boolean {
  if (item.origin === "llm" && item.confidence !== null) return true;
  return !isRedundantDetail(tServer(item.action), originLabel(item));
}

function timerPlanDetail(item: DecisionResult): string {
  return item.file_name || item.movie_key || t("No canonical identity");
}

function showTimerDetail(item: DecisionResult): boolean {
  return !isRedundantDetail(tServer(item.timer_action), timerPlanDetail(item));
}

// Map selected movie_keys back to row keys for DataTable checkbox state
const selectedDecisionRowKeys = computed<Set<string>>(() => {
  const keys = planning.selectedDecisionKeys.value;
  if (!keys.size) return new Set();
  const out = new Set<string>();
  for (const item of planning.visibleDecisions.value) {
    if (item.movie_key && keys.has(item.movie_key)) {
      out.add(decisionRowKey(item));
    }
  }
  return out;
});

function onToggleDecisionRow(_key: string | number, row: DecisionResult): void {
  if (!row.movie_key) return;
  planning.toggleDecision(row.movie_key);
}

function onToggleAllVisibleDecisions(checked: boolean, visibleKeys: (string | number)[]): void {
  const visibleSet = new Set(visibleKeys.map(String));
  const next = new Set(planning.selectedDecisionKeys.value);
  for (const item of planning.visibleDecisions.value) {
    if (!item.movie_key) continue;
    if (!visibleSet.has(decisionRowKey(item))) continue;
    if (checked) next.add(item.movie_key);
    else next.delete(item.movie_key);
  }
  planning.selectedDecisionKeys.value = next;
}

function onDecisionSort(key: string): void {
  planning.sortDecisionsBy(key as DecisionSortField);
}

function onDecisionPageUpdate(nextPageOneBased: number): void {
  const delta = nextPageOneBased - 1 - planning.decisionWindow.value.pageIndex;
  if (delta !== 0) planning.moveDecisionPage(delta);
}

function onDecisionPageSizeUpdate(size: number): void {
  planning.decisionLimit.value = size;
}

const decisionColumns = computed<DataTableColumn<DecisionResult>[]>(() => [
  {
    key: "event",
    label: t("Event"),
    sortBy: (row) => row.event.title || null,
  },
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.event.channel_name || row.event.channel_id || null,
  },
  {
    key: "runtime",
    label: t("Runtime"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => programmeMinutes(row.event.start, row.event.stop),
  },
  {
    key: "rule",
    label: t("Rule decision"),
    sortBy: (row) => row.action || null,
  },
  {
    key: "timer",
    label: t("Timer plan"),
    sortBy: (row) => tServer(row.timer_action) || null,
  },
  {
    key: "reason",
    label: t("Explanation"),
    sortBy: (row) => tServer(row.reason) || null,
  },
]);

const includeColumns = computed<DataTableColumn<IncludeRow>[]>(() => [
  {
    key: "label",
    label: t("Title"),
    sortBy: (row) => row.label || null,
  },
  {
    key: "kind",
    label: t("Type"),
    nowrap: true,
    sortBy: (row) => row.kind || null,
  },
  {
    key: "airings",
    label: t("Airings"),
    numeric: true,
    align: "right",
    nowrap: true,
    sortBy: (row) => row.airings,
  },
  {
    key: "next",
    label: t("Next"),
    nowrap: true,
    sortBy: (row) => {
      if (!row.next_start) return null;
      const ms = Date.parse(row.next_start);
      return Number.isFinite(ms) ? ms : null;
    },
  },
  {
    key: "channel",
    label: t("Channel"),
    sortBy: (row) => row.next_channel || null,
  },
  {
    key: "plan",
    label: t("Plan"),
    nowrap: true,
    sortBy: (row) => row.next_plan || null,
  },
  {
    key: "added",
    label: t("Added"),
    nowrap: true,
    sortBy: (row) => {
      const ms = Date.parse(row.created_at);
      return Number.isFinite(ms) ? ms : null;
    },
  },
]);

const exclusionColumns = computed<DataTableColumn<ExcludedSeries>[]>(() => [
  {
    key: "label",
    label: t("Name"),
    sortBy: (row) => row.label || null,
  },
  {
    key: "key",
    label: t("Identity"),
    sortBy: (row) => row.key || null,
  },
]);
</script>

<template>
  <div class="view-stack planning-view">
    <div class="subtab-bar">
      <div class="segmented" role="tablist" :aria-label="t('Planning')">
        <button
          type="button"
          role="tab"
          :aria-selected="planning.planSection.value === 'decisions'"
          :class="['segmented-btn', { active: planning.planSection.value === 'decisions' }]"
          @click="planning.planSection.value = 'decisions'"
        >
          {{ t("Candidate decisions") }}
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="planning.planSection.value === 'includes'"
          :class="['segmented-btn', { active: planning.planSection.value === 'includes' }]"
          @click="planning.planSection.value = 'includes'"
        >
          {{ t("Include list") }}
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="planning.planSection.value === 'exclusions'"
          :class="['segmented-btn', { active: planning.planSection.value === 'exclusions' }]"
          @click="planning.planSection.value = 'exclusions'"
        >
          {{ t("Exclude list") }}
        </button>
      </div>
    </div>

    <!-- Candidate decisions -->
    <template v-if="planning.planSection.value === 'decisions'">
      <SectionHeader
        :title="t('Candidate decisions')"
        :eyebrow="t('Complete EPG snapshot')"
        :help-text="t('Rule explanations and the automatic timer-plan outcome for every reviewed event.')"
      >
        <template #actions>
          <div v-if="core.includes.value.length" class="heading-include">
            <span class="muted small-note">
              {{ t("{count} broadcasts on the include list.", { count: core.includes.value.length }) }}
            </span>
            <v-btn size="small" variant="text" rounded="pill" @click="planning.planSection.value = 'includes'">
              {{ t("Open the include list") }}
            </v-btn>
          </div>
          <StatusPill tone="neutral">
            {{ t("{count} events", { count: planning.decisions.value.length }) }}
          </StatusPill>
        </template>
      </SectionHeader>

      <v-card class="content-card">
        <FilterBar>
          <v-select
            v-model="planning.filterChannel.value"
            :items="planning.decisionChannels.value"
            :label="t('Channel')"
            clearable
            density="compact"
            hide-details
            class="filter-select"
          />
          <v-combobox
            v-model="planning.filterTitle.value"
            :items="planning.decisionSearchSuggestions.value"
            :label="t('Title or subtitle')"
            clearable
            density="compact"
            hide-details
            hide-no-data
            class="filter-wide"
            @update:model-value="planning.onDecisionText"
            @blur="planning.decisionTyping.value = false"
          />
          <DateField v-model="planning.filterFrom.value" :label="t('From')" class="filter-date" />
          <DateField v-model="planning.filterTo.value" :label="t('To')" class="filter-date" />
          <v-text-field
            v-model="planning.filterMinMinutes.value"
            type="number"
            min="0"
            suffix="min"
            :label="t('Duration from')"
            density="compact"
            hide-details
            class="filter-narrow"
          />
          <v-text-field
            v-model="planning.filterMaxMinutes.value"
            type="number"
            min="0"
            suffix="min"
            :label="t('Duration to')"
            density="compact"
            hide-details
            class="filter-narrow"
          />
          <v-select
            v-model="planning.decisionTypeFilter.value"
            :items="planning.typeOptions.value"
            item-title="title"
            item-value="value"
            :label="t('Type')"
            density="compact"
            hide-details
            class="filter-select"
          />
          <v-select
            v-model="planning.filterRuleAction.value"
            :items="planning.ruleActionOptions.value"
            item-title="title"
            item-value="value"
            :label="t('Rule decision')"
            density="compact"
            hide-details
            class="filter-select"
          />
          <v-select
            v-model="planning.filterTimerPlan.value"
            :items="planning.timerPlanOptions.value"
            item-title="title"
            item-value="value"
            :label="t('Timer plan')"
            density="compact"
            hide-details
            class="filter-select"
          />
          <div class="filter-actions">
            <v-btn
              icon="mdi-filter-remove-outline"
              variant="text"
              size="small"
              :title="t('Clear filters')"
              :aria-label="t('Clear filters')"
              @click="planning.clearDecisionFilters()"
            />
          </div>
        </FilterBar>

        <p class="filter-note muted small-note">
          {{
            t("{shown} of {total} events match.", {
              shown: planning.filteredDecisions.value.length,
              total: planning.decisions.value.length,
            })
          }}
          {{ t("Included broadcasts are recorded on their own, whatever the rules decide.") }}
        </p>
      </v-card>

      <div v-if="planning.includeError.value || planning.includeNotice.value" class="alert-row">
        <v-alert v-if="planning.includeError.value" type="error" variant="tonal" density="compact">
          {{ tServer(planning.includeError.value) }}
        </v-alert>
        <v-alert v-if="planning.includeNotice.value" type="info" variant="tonal" density="compact">
          {{ planning.includeNotice.value }}
        </v-alert>
      </div>

      <v-card class="content-card table-card">
        <div class="table-card-header">
          <div class="table-card-title">
            <h3>{{ t("EPG DECISIONS") }}</h3>
            <StatusPill tone="neutral">
              {{ t("{count} events", { count: planning.filteredDecisions.value.length }) }}
            </StatusPill>
          </div>
          <div class="bulk-actions">
            <v-btn
              v-if="planning.selectedDecisionKeys.value.size > 0"
              size="small"
              variant="text"
              rounded="pill"
              @click="planning.clearDecisionSelection()"
            >
              {{ t("Clear selection") }}
            </v-btn>
            <v-btn
              color="primary"
              size="small"
              rounded="pill"
              :disabled="!planning.selectedIncludable.value.length"
              @click="planning.onIncludeSelected()"
            >
              {{ t("Include {count}", { count: planning.selectedIncludable.value.length }) }}
            </v-btn>
          </div>
        </div>

        <DataTable
          :rows="planning.visibleDecisions.value"
          :columns="decisionColumns"
          :row-key="decisionRowKey"
          server-sort
          :sort-key="planning.decisionSortField.value ?? ''"
          :sort-desc="planning.decisionSortDescending.value"
          selectable
          :selected-keys="selectedDecisionRowKeys"
          has-actions
          :loading="planning.decisionsLoading.value"
          :empty-text="t('No decisions match these filters.')"
          @update:sort="onDecisionSort"
          @toggle-row="onToggleDecisionRow"
          @toggle-all="onToggleAllVisibleDecisions"
        >
          <template #cell-event="{ row }">
            <div class="dt-title" :data-decision="decisionKey(row)">{{ row.event.title }}</div>
            <span v-if="row.event.subtitle" class="dt-subtitle">{{ row.event.subtitle }}</span>
            <span class="dt-subtitle dt-nowrap">{{ core.formatDate(row.event.start) }}</span>
          </template>

          <template #cell-channel="{ row }">
            {{ row.event.channel_name || row.event.channel_id }}
          </template>

          <template #cell-runtime="{ row }">
            <template v-if="programmeMinutes(row.event.start, row.event.stop) !== null">
              {{ decisionRuntime(row) }}
            </template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-rule="{ row }">
            <div class="decision-stack">
              <StatusPill :tone="toTone(actionColor(row.action))" :wrap="true">
                {{ tServer(row.action) }}
              </StatusPill>
              <span v-if="showRuleDetail(row)" class="decision-detail">
                {{ originLabel(row) }}
                <span v-if="row.origin === 'llm' && row.confidence !== null">
                  · {{ t("Confidence {percent}%", { percent: Math.round(row.confidence * 100) }) }}
                </span>
              </span>
            </div>
          </template>

          <template #cell-timer="{ row }">
            <div class="decision-stack">
              <StatusPill :tone="toTone(actionColor(row.timer_action))" :wrap="true">
                {{ tServer(row.timer_action) }}
              </StatusPill>
              <span v-if="showTimerDetail(row)" class="decision-detail">
                {{ timerPlanDetail(row) }}
              </span>
            </div>
          </template>

          <template #cell-reason="{ row }">
            <div class="dt-title">{{ tServer(row.reason) }}</div>
            <span v-if="row.timer_reason" class="dt-subtitle">{{ tServer(row.timer_reason) }}</span>
          </template>

          <template #actions="{ row }">
            <RowActionBtn
              v-if="row.included && !row.excluded"
              tone="success"
              icon="mdi-check"
              :title="t('Remove from the include list')"
              @click="planning.askRemoveFromList('include', row.include_key, row.event.title)"
            >
              {{ t("Included") }}
            </RowActionBtn>
            <RowActionBtn
              v-else-if="!row.excluded"
              tone="primary"
              icon="mdi-plus"
              :disabled="!row.movie_key"
              @click="planning.onIncludeBroadcast(row)"
            >
              {{ t("Include") }}
            </RowActionBtn>

            <RowActionBtn
              v-if="row.excluded"
              tone="warning"
              icon="mdi-check"
              :title="t('Remove from the exclude list')"
              @click="planning.askRemoveFromList('exclude', row.exclude_key, row.event.title)"
            >
              {{ t("Excluded") }}
            </RowActionBtn>
            <RowActionBtn
              v-else
              tone="error"
              icon="mdi-cancel"
              :disabled="!row.event.title"
              @click="planning.onExcludeBroadcast(row)"
            >
              {{ t("Exclude") }}
            </RowActionBtn>

            <RowActionBtn
              v-if="row.event.description"
              tone="neutral"
              icon="mdi-text-box-outline"
              @click="dialogs.showEventDescription(row)"
            >
              {{ t("DESC") }}
            </RowActionBtn>

            <RowActionBtn
              v-if="row.copy_path"
              tone="neutral"
              icon="mdi-file-multiple-outline"
              :title="`${t('Files')}: ${row.copy_path}`"
              @click="dialogs.openSidecars(row.copy_path!)"
            >
              {{ t("Files") }}
            </RowActionBtn>
          </template>
        </DataTable>

        <TablePager
          v-if="planning.filteredDecisions.value.length > 0 && (planning.decisionPageCount.value > 1 || planning.filteredDecisions.value.length > planning.DECISION_PAGE_SIZES[0])"
          :page="planning.decisionWindow.value.pageIndex + 1"
          :page-size="planning.decisionLimit.value"
          :total="planning.filteredDecisions.value.length"
          :page-size-options="[...planning.DECISION_PAGE_SIZES]"
          @update:page="onDecisionPageUpdate"
          @update:page-size="onDecisionPageSizeUpdate"
        />
      </v-card>
    </template>

    <!-- Include list -->
    <template v-else-if="planning.planSection.value === 'includes'">
      <SectionHeader
        :title="t('Broadcasts recorded without a rule')"
        :eyebrow="t('Include list')"
        :help-text="t('One row per title, alphabetically. An included broadcast is recorded whatever the rules decide, except when its series is excluded.')"
      >
        <template #actions>
          <StatusPill tone="neutral">
            {{ t("{count} entries", { count: core.includes.value.length }) }}
          </StatusPill>
        </template>
      </SectionHeader>

      <div v-if="planning.includeError.value || planning.includeNotice.value" class="alert-row">
        <v-alert v-if="planning.includeError.value" type="error" variant="tonal" density="compact">
          {{ tServer(planning.includeError.value) }}
        </v-alert>
        <v-alert v-if="planning.includeNotice.value" type="info" variant="tonal" density="compact">
          {{ planning.includeNotice.value }}
        </v-alert>
      </div>

      <v-card class="content-card table-card">
        <div class="table-card-header">
          <div class="table-card-title">
            <h3>{{ t("Include list") }}</h3>
            <StatusPill tone="neutral">
              {{ t("{count} entries", { count: core.includes.value.length }) }}
            </StatusPill>
          </div>
        </div>
        <DataTable
          :rows="core.includes.value"
          :columns="includeColumns"
          row-key="key"
          initial-sort-key="label"
          has-actions
          paginated
          :default-page-size="50"
          :empty-text="t('Nothing on the include list. Pick a broadcast in the timer plan view.')"
        >
          <template #cell-label="{ row }">
            <div class="dt-title">{{ row.label }}</div>
            <span class="dt-subtitle">{{ row.key }}</span>
          </template>

          <template #cell-kind="{ row }">
            <StatusPill tone="neutral">{{ tServer(row.kind) }}</StatusPill>
          </template>

          <template #cell-next="{ row }">
            <span v-if="row.next_start" class="dt-date">{{ core.formatDate(row.next_start) }}</span>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-channel="{ row }">
            <template v-if="row.next_channel">{{ row.next_channel }}</template>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-plan="{ row }">
            <StatusPill v-if="row.next_plan" :tone="toTone(actionColor(row.next_plan))">
              {{ tServer(row.next_plan) }}
            </StatusPill>
            <span v-else class="dt-empty-val">-</span>
          </template>

          <template #cell-added="{ row }">
            <span class="dt-date">{{ core.formatDate(row.created_at) }}</span>
          </template>

          <template #actions="{ row }">
            <RowActionBtn tone="error" icon="mdi-close" @click="planning.onRemoveInclude(row.key)">
              {{ t("Remove") }}
            </RowActionBtn>
          </template>
        </DataTable>
      </v-card>
    </template>

    <!-- Exclude list -->
    <template v-else>
      <SectionHeader
        :title="t('Exclude list')"
        :subtitle="t('An excluded name is never scheduled, whichever rule would match. A deleted exclusion makes it eligible again on the next cycle.')"
      >
        <template #actions>
          <StatusPill tone="neutral">
            {{ t("{count} entries", { count: core.exclusions.value.length }) }}
          </StatusPill>
        </template>
      </SectionHeader>

      <div v-if="planning.exclusionError.value || planning.exclusionNotice.value" class="alert-row">
        <v-alert v-if="planning.exclusionError.value" type="error" variant="tonal" density="compact">
          {{ tServer(planning.exclusionError.value) }}
        </v-alert>
        <v-alert v-if="planning.exclusionNotice.value" type="info" variant="tonal" density="compact">
          {{ planning.exclusionNotice.value }}
        </v-alert>
      </div>

      <v-card class="content-card">
        <FilterBar>
          <v-text-field
            v-model="planning.newExclusionName.value"
            :label="t('Name to exclude')"
            density="compact"
            hide-details
            placeholder="NaturNah"
            class="filter-wide"
            @keyup.enter="planning.onAddExclusionByName()"
          />
          <div class="filter-actions">
            <v-btn
              color="primary"
              rounded="pill"
              :loading="planning.addingExclusion.value"
              :disabled="!planning.newExclusionName.value.trim()"
              @click="planning.onAddExclusionByName()"
            >
              {{ t("Exclude") }}
            </v-btn>
          </div>
        </FilterBar>
        <p class="filter-note muted small-note">
          {{ t("A name covers its issues as well: excluding") }}
          <em>NaturNah</em>
          {{ t("also covers") }}
          <em>NaturNah: Die Robbenwächter</em>{{
            t(". The separator after the name is what keeps a different programme starting with the same words untouched.")
          }}
        </p>
      </v-card>

      <v-card class="content-card table-card">
        <div class="table-card-header">
          <div class="table-card-title">
            <h3>{{ t("Exclude list") }}</h3>
            <StatusPill tone="neutral">
              {{ t("{count} entries", { count: core.exclusions.value.length }) }}
            </StatusPill>
          </div>
        </div>
        <DataTable
          :rows="core.exclusions.value"
          :columns="exclusionColumns"
          row-key="key"
          initial-sort-key="label"
          has-actions
          paginated
          :default-page-size="50"
          :empty-text="t('No name excluded.')"
        >
          <template #cell-label="{ row }">
            <div class="dt-title">{{ row.label }}</div>
          </template>

          <template #cell-key="{ row }">
            <span class="muted small-note">{{ row.key }}</span>
          </template>

          <template #actions="{ row }">
            <StatusPill
              v-if="row.source === 'config'"
              tone="neutral"
              icon="mdi-file-cog-outline"
            >
              {{ t("from config") }}
            </StatusPill>
            <RowActionBtn
              v-else
              tone="error"
              icon="mdi-close"
              @click="planning.onRemoveExclusion(row.key)"
            >
              {{ t("Remove") }}
            </RowActionBtn>
          </template>
        </DataTable>
      </v-card>
    </template>

    <!-- Include / exclude removal confirmation -->
    <ConfirmDialog
      :model-value="planning.listRemoval.value !== null"
      :title="
        planning.listRemoval.value?.kind === 'include'
          ? t('Remove {label} from the include list?', { label: planning.listRemoval.value?.label ?? '' })
          : t('Remove {label} from the exclude list?', { label: planning.listRemoval.value?.label ?? '' })
      "
      :message="
        planning.listRemoval.value?.kind === 'include'
          ? t('The broadcast is no longer recorded on its own; the next cycle applies it.')
          : t('The name is recorded by the rules again, as far as they allow it.')
      "
      :confirm-label="t('Remove')"
      confirm-color="primary"
      :loading="planning.removingFromList.value"
      :max-width="580"
      @update:model-value="(val) => { if (!val) planning.listRemoval.value = null; }"
      @confirm="planning.removeListEntry()"
    />
  </div>
</template>

<style scoped>
.subtab-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
}

.heading-include {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.table-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.bulk-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.decision-stack {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  max-width: 300px;
}

.decision-detail {
  font-size: 12.5px;
  line-height: 1.45;
  color: var(--text-secondary);
}
</style>
