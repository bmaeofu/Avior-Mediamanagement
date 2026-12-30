<script setup lang="ts">
import { computed, watch } from "vue";
import ContextAssistant from "../components/ContextAssistant.vue";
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
  TablePager,
  type DataTableColumn,
  type StatusTone,
} from "../components/ui";
import { activeRange, activeValue, setFilters } from "../composables/activeFilters";
import { actionColor, dateLocaleTag, decisionKey, decisionRuntime, filterText } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import type { DecisionSortField } from "../composables/usePlanningState";
import { useRowSelection } from "../composables/useRowSelection";
import AiSearch from "../components/AiSearch.vue";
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

const decisionSelection = useRowSelection<DecisionResult>(
  () => planning.visibleDecisions.value,
  decisionRowKey,
);
const includeSelection = useRowSelection<IncludeRow>(
  () => core.includes.value,
  (row) => row.key,
);
const exclusionSelection = useRowSelection<ExcludedSeries>(
  () => core.exclusions.value,
  (row) => row.key,
);

function optionTitle(options: { title: string; value: string }[], value: string): string {
  return options.find((option) => option.value === value)?.title ?? value;
}

const activeFilters = computed(() =>
  setFilters([
    activeValue(t("Channel"), planning.filterChannel),
    activeRange(t("Date"), planning.filterFrom, planning.filterTo),
    activeValue(t("Timer plan"), planning.filterTimerPlan, { empty: "all", text: (value) => optionTitle(planning.timerPlanOptions.value, value) }),
    activeRange(t("Duration"), planning.filterMinMinutes, planning.filterMaxMinutes, { unit: "min", more: true }),
    activeValue(t("Type"), planning.decisionTypeFilter, {
      empty: "all",
      text: (value) => value.split("|").map((key) => optionTitle(planning.typeOptions.value, key)).join(", "),
      more: true,
    }),
    activeValue(t("Rule decision"), planning.filterRuleAction, { empty: "all", text: (value) => optionTitle(planning.ruleActionOptions.value, value), more: true }),
  ]),
);

const planSections = computed(() => [
  { value: "decisions" as const, label: t("Candidate decisions") },
  { value: "includes" as const, label: t("Include list") },
  { value: "exclusions" as const, label: t("Exclude list") },
]);

const selectedDecision = decisionSelection.selectedRow;
const selectedInclude = includeSelection.selectedRow;
const selectedExclusion = exclusionSelection.selectedRow;

function onTitleFilter(value: string | null): void {
  planning.filterTitle.value = value ?? "";
  planning.onDecisionText(value);
}

watch(
  () => planning.planSection.value,
  () => {
    decisionSelection.clear();
    includeSelection.clear();
    exclusionSelection.clear();
  },
);
watch(
  [() => planning.decisionPage.value, () => planning.decisionLimit.value],
  () => decisionSelection.clear(),
);

function decisionIncludeTitle(row: DecisionResult | null): string {
  if (!row) return t("Select a row first");
  if (row.included && !row.excluded) return t("Remove from the include list");
  if (row.excluded) return t("Excluded");
  if (!row.movie_key) return t("No canonical identity");
  return t("Include");
}

function decisionExcludeTitle(row: DecisionResult | null): string {
  if (!row) return t("Select a row first");
  if (row.excluded) return t("Remove from the exclude list");
  return t("Exclude");
}

function onDecisionIncludeAction(): void {
  const row = selectedDecision.value;
  if (!row || row.excluded) return;
  if (row.included) {
    planning.askRemoveFromList("include", row.include_key, row.event.title);
  } else if (row.movie_key) {
    void planning.onIncludeBroadcast(row);
  }
}

function onDecisionExcludeAction(): void {
  const row = selectedDecision.value;
  if (!row) return;
  if (row.excluded) {
    planning.askRemoveFromList("exclude", row.exclude_key, row.event.title);
  } else if (row.event.title) {
    void planning.onExcludeBroadcast(row);
  }
}

function originLabel(item: DecisionResult): string {
  if (item.origin === "llm") return t("LLM-derived");
  if (item.origin === "rules") return t("Deterministic rule");
  if (item.origin === "operator") return t("Operator override");
  if (item.origin === "series") return t("Same series as an included episode");
  if (item.origin === "library") return t("Series already in the library");
  return t("Unresolved");
}

function ruleOriginText(item: DecisionResult): string {
  const base = originLabel(item);
  if (item.origin === "llm" && item.confidence !== null) {
    return `${base} · ${t("Confidence {percent}%", { percent: Math.round(item.confidence * 100) })}`;
  }
  return base;
}

function timerPlanTooltip(item: DecisionResult): string {
  return item.file_name || item.movie_key || t("No canonical identity");
}

function showOriginMeta(item: DecisionResult): boolean {
  const origin = originLabel(item).trim().toLowerCase();
  const action = tServer(item.action).trim().toLowerCase();
  if (item.origin === "llm" && item.confidence !== null) return true;
  return Boolean(origin) && origin !== action;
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
    grow: true,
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
    grow: true,
    sortBy: (row) => tServer(row.reason) || null,
  },
]);

const includeColumns = computed<DataTableColumn<IncludeRow>[]>(() => [
  {
    key: "label",
    label: t("Title"),
    grow: true,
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
    grow: true,
    sortBy: (row) => row.label || null,
  },
  {
    key: "key",
    label: t("Identity"),
    grow: true,
    sortBy: (row) => row.key || null,
  },
]);
</script>

<template>
  <div class="view-stack planning-view">
    <!-- Candidate decisions -->
    <template v-if="planning.planSection.value === 'decisions'">
      <SectionHeader
        :title="t('Timer planning')"
        :help-text="t('Rule explanations and the automatic timer-plan outcome for every reviewed event.')"
      >
        <template #tabs>
          <SubTabs v-model="planning.planSection.value" :items="planSections" :label="t('Planning')" />
        </template>
        <template #actions>
          <div v-if="core.includes.value.length" class="heading-include">
            <span class="muted small-note">
              {{ t("{count} broadcasts on the include list.", { count: core.includes.value.length }) }}
            </span>
            <v-btn size="small" variant="text" rounded="pill" @click="planning.planSection.value = 'includes'">
              {{ t("Open the include list") }}
            </v-btn>
          </div>
        </template>
      </SectionHeader>

      <v-card class="content-card">
        <AiSearch view="planning" :apply="planning.openWithPreset" />
        <FilterBar :active="activeFilters">
          <v-combobox
            :model-value="planning.filterTitle.value || null"
            :items="planning.decisionSearchSuggestions.value"
            :label="t('Title or subtitle')"
            clearable
            density="compact"
            hide-details
            hide-no-data
            class="filter-wide"
            @update:model-value="onTitleFilter"
            @blur="planning.decisionTyping.value = false"
          />
          <v-select
            v-model="planning.filterChannel.value"
            :items="planning.decisionChannels.value"
            :label="t('Channel')"
            clearable
            density="compact"
            hide-details
            class="filter-select"
          />
          <RangeFilterChip
            :label="t('Date')"
            kind="date"
            :from="planning.filterFrom.value"
            :to="planning.filterTo.value"
            @update:from="(value) => { planning.filterFrom.value = filterText(value); }"
            @update:to="(value) => { planning.filterTo.value = filterText(value); }"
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
          <template #more>
            <RangeFilterChip
              :label="t('Duration')"
              kind="number"
              unit="min"
              :min="0"
              :step="1"
              :from="planning.filterMinMinutes.value"
              :to="planning.filterMaxMinutes.value"
              @update:from="(value) => { planning.filterMinMinutes.value = filterText(value); }"
              @update:to="(value) => { planning.filterMaxMinutes.value = filterText(value); }"
            />
            <MultiFilterSelect
              :model-value="planning.decisionTypeFilter.value === 'all' ? null : planning.decisionTypeFilter.value"
              :items="planning.typeOptions.value"
              item-title="title"
              item-value="value"
              :label="t('Type')"
              :placeholder="t('All types')"
              density="compact"
              hide-details
              clearable
              class="filter-select"
              @update:model-value="planning.decisionTypeFilter.value = $event ?? 'all'"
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
          </template>
          <template #actions>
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
          </template>
        </FilterBar>

        <p class="filter-note muted small-note">
          {{
            t("Showing {shown} of {total} EPG broadcasts.", {
              shown: planning.filteredDecisions.value.length.toLocaleString(dateLocaleTag()),
              total: planning.decisions.value.length.toLocaleString(dateLocaleTag()),
            })
          }}
          {{
            t(
              "Click Include on any row to add it to the include list and schedule it even when no rule matches.",
            )
          }}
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
        <div class="table-card-header planning-card-header">
          <div class="planning-header-top">
            <div class="table-card-title">
              <h3>{{ t("EPG decisions") }}</h3>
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

          <p class="table-select-hint">{{ t("Click on row to select") }}</p>

          <div class="table-header-actions">
            <ContextAssistant
              v-if="core.session.value?.role === 'admin' || core.session.value?.role === 'user_ti'"
              kind="decision"
              :event="selectedDecision?.event"
            />
            <RowActionBtn
              :tone="selectedDecision?.included && !selectedDecision?.excluded ? 'success' : 'primary'"
              :icon="selectedDecision?.included && !selectedDecision?.excluded ? 'mdi-check' : 'mdi-plus'"
              :disabled="
                !selectedDecision ||
                selectedDecision.excluded ||
                (!selectedDecision.included && !selectedDecision.movie_key)
              "
              :title="decisionIncludeTitle(selectedDecision)"
              @click="onDecisionIncludeAction"
            >
              {{
                selectedDecision?.included && !selectedDecision?.excluded
                  ? t("Included")
                  : t("Include")
              }}
            </RowActionBtn>

            <RowActionBtn
              :tone="selectedDecision?.excluded ? 'warning' : 'error'"
              :icon="selectedDecision?.excluded ? 'mdi-check' : 'mdi-cancel'"
              :disabled="!selectedDecision || (!selectedDecision.excluded && !selectedDecision.event.title)"
              :title="decisionExcludeTitle(selectedDecision)"
              @click="onDecisionExcludeAction"
            >
              {{ selectedDecision?.excluded ? t("Excluded") : t("Exclude") }}
            </RowActionBtn>

            <RowActionBtn
              tone="neutral"
              icon="mdi-text-box-outline"
              :disabled="
                !selectedDecision ||
                (!selectedDecision.event.description && !selectedDecision.copy_path)
              "
              :title="
                selectedDecision
                  ? selectedDecision.event.description || selectedDecision.copy_path
                    ? t('Description of this airing')
                    : t('No description available')
                  : t('Select a row first')
              "
              @click="selectedDecision && dialogs.showEventDescription(selectedDecision)"
            >
              {{ t("Desc") }}
            </RowActionBtn>

            <RowActionBtn
              tone="neutral"
              icon="mdi-file-document-multiple-outline"
              :disabled="!selectedDecision || !selectedDecision.copy_path"
              :title="
                selectedDecision
                  ? selectedDecision.copy_path
                    ? `${t('Files')}: ${selectedDecision.copy_path}`
                    : t('The library holds no copy of this recording')
                  : t('Select a row first')
              "
              @click="selectedDecision?.copy_path && dialogs.openSidecars(selectedDecision.copy_path)"
            >
              {{ t("Files") }}
            </RowActionBtn>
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
          row-clickable
          :active-key="decisionSelection.selectedKey.value"
          :loading="planning.decisionsLoading.value"
          :empty-text="t('No decisions match these filters.')"
          @update:sort="onDecisionSort"
          @toggle-row="onToggleDecisionRow"
          @toggle-all="onToggleAllVisibleDecisions"
          @row-click="decisionSelection.toggle"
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
            <StatusPill
              :tone="toTone(actionColor(row.action))"
              :title="ruleOriginText(row)"
            >
              {{ tServer(row.action) }}
            </StatusPill>
          </template>

          <template #cell-timer="{ row }">
            <StatusPill
              :tone="toTone(actionColor(row.timer_action))"
              :title="timerPlanTooltip(row)"
            >
              {{ tServer(row.timer_action) }}
            </StatusPill>
          </template>

          <template #cell-reason="{ row }">
            <div class="dt-title">{{ tServer(row.reason) }}</div>
            <span v-if="row.timer_reason" class="dt-subtitle">{{ tServer(row.timer_reason) }}</span>
            <span v-if="showOriginMeta(row)" class="dt-subtitle">{{ ruleOriginText(row) }}</span>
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
        :title="t('Timer planning')"
        :help-text="t('One row per title, alphabetically. An included broadcast is recorded whatever the rules decide, except when its series is excluded.')"
      >
        <template #tabs>
          <SubTabs v-model="planning.planSection.value" :items="planSections" :label="t('Planning')" />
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
        <div class="table-card-header planning-card-header">
          <div class="planning-header-top">
            <div class="table-card-title">
              <h3>{{ t("Include list") }}</h3>
              <StatusPill tone="neutral">
                {{ t("{count} entries", { count: core.includes.value.length }) }}
              </StatusPill>
            </div>
            <div class="table-header-actions">
              <RowActionBtn
                tone="error"
                icon="mdi-close"
                :disabled="!selectedInclude"
                :title="selectedInclude ? t('Remove from the include list') : t('Select a row first')"
                @click="selectedInclude && planning.onRemoveInclude(selectedInclude.key)"
              >
                {{ t("Remove") }}
              </RowActionBtn>
            </div>
          </div>
          <p class="table-select-hint">{{ t("Click on row to select") }}</p>
        </div>
        <DataTable
          :rows="core.includes.value"
          :columns="includeColumns"
          row-key="key"
          initial-sort-key="label"
          row-clickable
          :active-key="includeSelection.selectedKey.value"
          paginated
          :default-page-size="50"
          :empty-text="t('Nothing on the include list. Pick a broadcast in the timer plan view.')"
          @row-click="includeSelection.toggle"
          @update:page="includeSelection.clear"
          @update:page-size="includeSelection.clear"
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
        </DataTable>
      </v-card>
    </template>

    <!-- Exclude list -->
    <template v-else>
      <SectionHeader
        :title="t('Timer planning')"
        :subtitle="t('An excluded name is never scheduled, whichever rule would match. A deleted exclusion makes it eligible again on the next cycle.')"
      >
        <template #tabs>
          <SubTabs v-model="planning.planSection.value" :items="planSections" :label="t('Planning')" />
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
        <div class="table-card-header planning-card-header">
          <div class="planning-header-top">
            <div class="table-card-title">
              <h3>{{ t("Exclude list") }}</h3>
              <StatusPill tone="neutral">
                {{ t("{count} entries", { count: core.exclusions.value.length }) }}
              </StatusPill>
            </div>
            <div class="table-header-actions">
              <RowActionBtn
                tone="error"
                icon="mdi-close"
                :disabled="!selectedExclusion || selectedExclusion.source === 'config'"
                :title="
                  selectedExclusion
                    ? selectedExclusion.source === 'config'
                      ? t('from config')
                      : t('Remove from the exclude list')
                    : t('Select a row first')
                "
                @click="
                  selectedExclusion &&
                  selectedExclusion.source !== 'config' &&
                  planning.onRemoveExclusion(selectedExclusion.key)
                "
              >
                {{ t("Remove") }}
              </RowActionBtn>
            </div>
          </div>
          <p class="table-select-hint">{{ t("Click on row to select") }}</p>
        </div>
        <DataTable
          :rows="core.exclusions.value"
          :columns="exclusionColumns"
          row-key="key"
          initial-sort-key="label"
          row-clickable
          :active-key="exclusionSelection.selectedKey.value"
          paginated
          :default-page-size="50"
          :empty-text="t('No name excluded.')"
          @row-click="exclusionSelection.toggle"
          @update:page="exclusionSelection.clear"
          @update:page-size="exclusionSelection.clear"
        >
          <template #cell-label="{ row }">
            <div class="dt-title exclusion-title-row">
              <span>{{ row.label }}</span>
              <StatusPill
                v-if="row.source === 'config'"
                tone="neutral"
                icon="mdi-file-cog-outline"
              >
                {{ t("from config") }}
              </StatusPill>
            </div>
          </template>

          <template #cell-key="{ row }">
            <span class="muted small-note">{{ row.key }}</span>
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

.planning-card-header {
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
}

.planning-header-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
}

.exclusion-title-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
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
  font-size: var(--text-sm);
  line-height: 1.45;
  color: var(--text-secondary);
}
</style>
