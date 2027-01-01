<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import CronAssistant from "../components/CronAssistant.vue";
import RuleAssistant from "../components/RuleAssistant.vue";
import {
  EPISODE_PREFILL_TIMEOUT_DEFAULT,
  EPISODE_PREFILL_TIMEOUT_MAX,
  EPISODE_PREFILL_TIMEOUT_MIN,
  isValidEpisodePrefillTimeout,
  type FilmRule,
} from "../config";
import {
  ConfirmDialog,
  DataTable,
  EmptyState,
  PathBadge,
  SectionHeader,
  StatusPill,
  type DataTableColumn,
} from "../components/ui";
import { useAppState } from "../composables/useAppState";
import { useCronPreview } from "../composables/useCronPreview";
import { t, tServer } from "../i18n";
import { regexAlternatives } from "../regexValues";
import type { ChannelAvailability } from "../types";

const { core, config, dialogs } = useAppState();
const timezone = () => config.config.value?.timer.timezone;
const fullRun = useCronPreview(() => config.config.value?.timer.reconcile_cron, timezone);
const libraryScan = useCronPreview(() => config.config.value?.timer.library_scan_cron, timezone);

const probeWindow = computed(() => config.config.value?.metadata?.probe_window);
const probeTimeError = (value: string | null) =>
  probeWindow.value?.enabled && !value ? t("Enter a time.") : "";
const probeWindowInvalid = computed(() =>
  Boolean(probeWindow.value && (probeTimeError(probeWindow.value.start) || probeTimeError(probeWindow.value.end))),
);

const episodePrefillTimeout = computed(
  () =>
    config.config.value?.series?.episode_prefill_timeout_seconds ??
    EPISODE_PREFILL_TIMEOUT_DEFAULT,
);
const episodePrefillTimeoutError = computed(() =>
  config.config.value && !isValidEpisodePrefillTimeout(episodePrefillTimeout.value)
    ? t("Enter a whole number of seconds between 15 and 600.")
    : "",
);

function setEpisodePrefillTimeout(value: string | number | null | undefined): void {
  const draft = config.config.value;
  if (!draft) return;
  const numeric =
    typeof value === "number"
      ? value
      : value == null || value.trim() === ""
        ? Number.NaN
        : Number(value);
  draft.series = {
    ...(draft.series ?? {}),
    episode_prefill_timeout_seconds: numeric,
  };
}

// Read-only fields stay selectable and copyable; mouse and keyboard act alike.
const fieldDefaults = computed(() => {
  const readonly = !config.configEditing.value;
  return {
    VTextField: { readonly },
    VTextarea: { readonly },
    VSelect: { readonly },
  };
});

const CHANNEL_RENDER_CAP = 100;
const channelFilterMode = ref<"selected" | "all" | null>(null);
const channelSearch = ref("");
const showAllChannels = ref(false);
const expandedRuleIndices = ref<Set<number>>(new Set());

watch(
  () => config.configEditing.value,
  (editing) => {
    if (!editing) expandedRuleIndices.value = new Set();
  },
);

function isRuleExpanded(index: number): boolean {
  return expandedRuleIndices.value.has(index);
}

function toggleRuleExpanded(index: number): void {
  const next = new Set(expandedRuleIndices.value);
  if (next.has(index)) {
    next.delete(index);
  } else {
    next.add(index);
  }
  expandedRuleIndices.value = next;
}

function onAddRule(): void {
  config.addRule();
  const count = config.config.value?.film_rules.length ?? 0;
  if (count > 0) {
    const next = new Set(expandedRuleIndices.value);
    next.add(count - 1);
    expandedRuleIndices.value = next;
  }
}

const canSuggestRule = computed(() =>
  core.session.value?.role === "admin" &&
  config.configEditing.value &&
  !config.rawYamlActive.value &&
  !config.saving.value,
);

async function acceptRule(rule: FilmRule): Promise<void> {
  const draft = config.config.value;
  if (!draft || !canSuggestRule.value) return;
  config.ruleSearch.value = "";
  const index = draft.film_rules.push(rule) - 1;
  expandedRuleIndices.value.add(index);
  await nextTick();
  document.querySelector(`[data-rule-id="${CSS.escape(rule.id)}"]`)?.scrollIntoView({ block: "center" });
}

function onDuplicateRule(index: number): void {
  config.duplicateRule(index);
  const next = new Set(expandedRuleIndices.value);
  next.add(index + 1);
  expandedRuleIndices.value = next;
}

watch(channelSearch, () => {
  showAllChannels.value = false;
});

const effectiveChannelMode = computed<"selected" | "all">(() => {
  if (channelFilterMode.value) return channelFilterMode.value;
  return core.uniqueChannels.value.length > 50 && config.allowedChannelIds.value.size > 0
    ? "selected"
    : "all";
});

function setChannelFilterMode(mode: "selected" | "all"): void {
  channelFilterMode.value = mode;
  showAllChannels.value = false;
}

const filteredChannels = computed(() => {
  const query = channelSearch.value.trim().toLowerCase();
  const all = core.uniqueChannels.value;
  if (query) {
    return all.filter(
      (entry) =>
        entry.channel.name.toLowerCase().includes(query) ||
        entry.channel.channel_id.toLowerCase().includes(query),
    );
  }
  if (effectiveChannelMode.value === "selected") {
    const allowed = config.allowedChannelIds.value;
    return all.filter((entry) => allowed.has(entry.channel.channel_id));
  }
  return all;
});

const visibleChannels = computed(() =>
  showAllChannels.value || filteredChannels.value.length <= CHANNEL_RENDER_CAP
    ? filteredChannels.value
    : filteredChannels.value.slice(0, CHANNEL_RENDER_CAP),
);

const hiddenChannelCount = computed(() =>
  Math.max(0, filteredChannels.value.length - visibleChannels.value.length),
);

function onChannelToggle(entry: ChannelAvailability, event: Event): void {
  const target = event.target as HTMLInputElement;
  config.setAllowed(entry, target.checked);
}

const contentCodesOpen = ref(false);
const activeContentCodeValue = ref<unknown>(null);

function openContentCodes(value: unknown): void {
  activeContentCodeValue.value = value;
  contentCodesOpen.value = true;
}

interface ContentCodeRow {
  nibble: number;
  code: number;
  hex: string;
  label: string;
}

const contentCodeColumns = computed<DataTableColumn<ContentCodeRow>[]>(() => [
  {
    key: "code",
    label: t("Decimal"),
    numeric: true,
    sortBy: (row) => row.code,
  },
  {
    key: "hex",
    label: t("Hex"),
    nowrap: true,
    sortBy: (row) => row.code,
  },
  {
    key: "label",
    label: t("Genre"),
    grow: true,
    sortBy: (row) => row.label,
  },
]);

function toggleRawYaml(): void {
  if (!config.rawYamlActive.value) {
    config.syncYamlFromConfig();
  }
  config.rawYamlActive.value = !config.rawYamlActive.value;
}

const hasOrphanChannels = computed(() => {
  const configured = config.config.value?.channels ?? [];
  const availableIds = new Set(core.uniqueChannels.value.map((entry) => entry.channel.channel_id));
  return configured.some((item) => !availableIds.has(item.channel_id));
});

function conditionRows(value: unknown): number {
  const text = String(value ?? "");
  if (!text) return 1;
  const lines = text
    .split("\n")
    .reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / 96)), 0);
  return Math.min(12, Math.max(1, lines));
}
</script>

<template>
  <div class="config-view view-stack">
    <SectionHeader
      :title="t('Configuration')"
      :eyebrow="t('Automation policy')"
      :help-text="
        t(
          'Edit the channel whitelist, film rules, library roots, quality policy, and timer defaults.',
        )
      "
    >
      <template #actions>
        <StatusPill
          v-if="config.configDirty.value"
          tone="warning"
          icon="mdi-pencil-outline"
        >
          {{ t("Unsaved changes") }}
        </StatusPill>
        <v-btn
          v-if="config.configEditing.value && config.configDirty.value"
          variant="text"
          color="error"
          prepend-icon="mdi-undo"
          :disabled="config.saving.value"
          @click="config.reloadConfigFromDisk"
        >
          {{ t("Discard") }}
        </v-btn>
        <v-btn
          color="primary"
          prepend-icon="mdi-content-save-check-outline"
          :disabled="
            !config.config.value || !config.configEditing.value ||
            (!config.rawYamlActive.value &&
              (Boolean(fullRun.error || libraryScan.error) ||
                probeWindowInvalid ||
                Boolean(episodePrefillTimeoutError)))
          "
          :loading="config.saving.value"
          @click="config.saveConfirmation.value = true"
        >
          {{ t("Save and apply") }}
        </v-btn>
        <v-btn
          variant="outlined"
          prepend-icon="mdi-eye-outline"
          :loading="core.rulePlanMode.value === 'preview'"
          :disabled="core.rulePlanMode.value !== null || config.configDirty.value"
          :title="config.configDirty.value ? t('Save the configuration first') : ''"
          @click="core.runRulePlan(true)"
        >
          {{ t("Preview rule change") }}
        </v-btn>
        <v-btn
          variant="outlined"
          color="primary"
          prepend-icon="mdi-playlist-check"
          :loading="core.rulePlanMode.value === 'apply'"
          :disabled="core.rulePlanMode.value !== null || config.configDirty.value"
          :title="config.configDirty.value ? t('Save the configuration first') : ''"
          @click="core.runRulePlan(false)"
        >
          {{ t("Apply rule change") }}
        </v-btn>
      </template>
    </SectionHeader>

    <v-alert
      v-if="core.rulePlan.value"
      :type="core.rulePlan.value.mode === 'preview' ? 'info' : 'success'"
      variant="tonal"
      density="compact"
      closable
      @click:close="core.rulePlan.value = null"
    >
      <div class="run-error-title">
        {{
          t(
            core.rulePlan.value.mode === "preview"
              ? "Preview of the current rules - nothing was written"
              : "Rules applied",
          )
        }}
      </div>
      <p>
        {{ t("{count} to add,", { count: core.rulePlan.value.result.timers_added }) }}
        {{ t("{count} to update,", { count: core.rulePlan.value.result.timers_edited }) }}
        {{ t("{count} to remove,", { count: core.rulePlan.value.result.timers_deleted }) }}
        {{ t("{count} unchanged.", { count: core.rulePlan.value.result.timers_skipped }) }}
      </p>
      <ul v-if="core.rulePlan.value.result.reconciliation_conflicts.length" class="channel-list">
        <li v-for="conflict in core.rulePlan.value.result.reconciliation_conflicts" :key="conflict">
          {{ conflict }}
        </li>
      </ul>
      <p class="muted">
        {{
          t(
            "EPG snapshot and library were reused: no scan, no EPG fetch, {seconds} s for the commit.",
            { seconds: core.rulePlan.value.result.phase_timings.commit?.toFixed(1) ?? "0.0" },
          )
        }}
      </p>
    </v-alert>

    <v-alert v-if="config.configError.value" type="error" variant="tonal" density="compact">
      {{ tServer(config.configError.value) }}
    </v-alert>
    <v-alert type="info" variant="tonal" density="compact">
      {{
        t(
          "Server credentials remain in environment secrets. A valid save stores the configuration; the next scheduled cycle applies it.",
        )
      }}
    </v-alert>
    <v-alert
      v-if="!config.configEditing.value"
      type="info"
      variant="tonal"
      density="compact"
    >
      {{
        t(
          "Read-only view. Editing is off; turning it on reloads the file from disk, so the form starts from the state that is really there.",
        )
      }}
    </v-alert>

    <div class="config-toolbar">
      <v-switch
        :model-value="config.configEditing.value"
        :loading="config.configToggling.value"
        :disabled="config.configToggling.value"
        :label="t('Edit configuration')"
        color="primary"
        hide-details
        inset
        @update:model-value="config.onToggleConfigEditing"
      />
      <v-btn
        :variant="config.rawYamlActive.value ? 'tonal' : 'outlined'"
        :color="config.rawYamlActive.value ? 'primary' : undefined"
        size="small"
        prepend-icon="mdi-code-braces"
        @click="toggleRawYaml"
      >
        {{ t("Validated YAML") }}
      </v-btn>
    </div>

    <v-defaults-provider v-if="config.config.value" :defaults="fieldDefaults">
    <div
      class="config-layout"
      :class="{
        'config-layout--single': !config.rawYamlActive.value,
      }"
    >
      <div class="config-sections view-stack">
        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Media Server')"
            :eyebrow="t('Connection')"
          >
            <template #actions>
              <v-icon icon="mdi-server-outline" />
            </template>
          </SectionHeader>
          <div class="config-field-grid">
            <v-text-field
              v-model="config.config.value.server.base_url"
              :label="t('Base URL')"
              placeholder="http://dvbms:8089"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.avior_go.mongo_url"
              :label="t('Avior MongoDB URL')"
              placeholder="mongodb://192.168.178.75:27017"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.avior_go.database"
              :label="t('Database')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.avior_go.timeout_seconds"
              type="number"
              min="1"
              max="60"
              :label="t('Connection timeout (s)')"
              density="compact"
              hide-details="auto"
            />
          </div>
          <p class="muted small-note config-card-note">
            {{
              t(
                "Read-only `name_exclude` and `sub_exclude` collections (`Name` field) supply the live filename filters.",
              )
            }}
          </p>
          <div class="credential-note">
            <v-icon icon="mdi-lock-check-outline" size="18" />
            {{
              t(
                config.config.value.server.authenticated
                  ? "Credentials are supplied securely by the service environment."
                  : "No authenticated credentials are configured.",
              )
            }}
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Allowed HD channels')"
            :eyebrow="t('Channel whitelist')"
          >
            <template #actions>
              <StatusPill tone="primary">
                {{ t("{count} selected", { count: config.config.value.channels.length }) }}
              </StatusPill>
            </template>
          </SectionHeader>
          <p class="muted small-note config-card-lead">
            {{ t("Only checked channels are scanned. New DVBMS channels are never added implicitly.") }}
          </p>
          <template v-if="core.uniqueChannels.value.length">
            <div class="channel-filter-bar">
              <div class="channel-mode-toggle" role="group" :aria-label="t('Channel whitelist')">
                <button
                  type="button"
                  class="channel-mode-btn"
                  :class="{
                    'channel-mode-btn--active':
                      !channelSearch.trim() && effectiveChannelMode === 'selected',
                  }"
                  @click="setChannelFilterMode('selected')"
                >
                  {{ t("Selected") }} ({{ config.allowedChannelIds.value.size }})
                </button>
                <button
                  type="button"
                  class="channel-mode-btn"
                  :class="{
                    'channel-mode-btn--active':
                      Boolean(channelSearch.trim()) || effectiveChannelMode === 'all',
                  }"
                  @click="setChannelFilterMode('all')"
                >
                  {{ t("All") }} ({{ core.uniqueChannels.value.length }})
                </button>
              </div>
              <div class="channel-search-wrap">
                <i class="mdi mdi-magnify channel-search-icon" aria-hidden="true" />
                <input
                  v-model="channelSearch"
                  type="search"
                  class="channel-search-input"
                  :placeholder="t('Filter channels...')"
                  :aria-label="t('Filter channels...')"
                />
              </div>
            </div>
            <div v-if="visibleChannels.length" class="channel-grid">
              <label
                v-for="entry in visibleChannels"
                :key="entry.channel.channel_id"
                class="channel-chip"
                :class="{
                  'channel-chip--active': config.allowedChannelIds.value.has(
                    entry.channel.channel_id,
                  ),
                  'channel-chip--disabled': !config.configEditing.value,
                }"
              >
                <input
                  type="checkbox"
                  class="dt-checkbox"
                  :checked="config.allowedChannelIds.value.has(entry.channel.channel_id)"
                  :disabled="!config.configEditing.value"
                  @change="onChannelToggle(entry, $event)"
                />
                <span class="channel-chip-name">{{ entry.channel.name }}</span>
              </label>
            </div>
            <p v-else class="muted small-note channel-empty-note">
              {{ t("No channels match this filter.") }}
            </p>
            <div v-if="hiddenChannelCount > 0" class="channel-list-footer">
              <button
                type="button"
                class="channel-show-all-btn"
                @click="showAllChannels = true"
              >
                {{ t("Show all {count}", { count: filteredChannels.length }) }}
              </button>
            </div>
          </template>
          <v-alert v-else type="warning" variant="tonal" density="compact">
            {{ t("No DVBMS channels are available. Check the service connection.") }}
          </v-alert>
          <div v-if="hasOrphanChannels" class="orphan-channels">
            {{
              t(
                "Configured channel IDs not currently returned by DVBMS are retained until removed or restored.",
              )
            }}
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Recursive search paths')"
            :eyebrow="t('Movie library')"
          >
            <template #actions>
              <v-icon icon="mdi-folder-search-outline" />
            </template>
          </SectionHeader>

          <div class="path-list">
            <div
              v-for="(path, index) in config.config.value.media.search_paths"
              :key="index"
              :data-path-index="index"
              class="path-row"
            >
              <template v-if="config.configEditing.value">
                <v-text-field
                  v-model="config.config.value.media.search_paths[index]"
                  :label="t('Container path')"
                  density="compact"
                  hide-details
                />
                <v-btn
                  icon="mdi-delete-outline"
                  variant="text"
                  color="error"
                  :aria-label="t('Remove search path')"
                  @click="config.removeSearchPath(index)"
                />
              </template>
              <PathBadge v-else :path="path" max-width="100%" class="config-path-badge" />
            </div>
          </div>

          <div class="path-add">
            <v-text-field
              v-model="config.pathToAdd.value"
              :label="t('Add a path under /media')"
              density="compact"
              hide-details
              @keyup.enter="config.configEditing.value && config.addSearchPath()"
            />
            <v-btn
              variant="tonal"
              prepend-icon="mdi-plus"
              :disabled="!config.configEditing.value"
              @click="config.addSearchPath"
            >
              {{ t("Add path") }}
            </v-btn>
          </div>
          <p class="muted small-note config-card-note">
            {{ t("Only .mkv files are inspected. All paths must remain under the read-only /media mount.") }}
          </p>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Automatic episode assignment')"
            :eyebrow="t('Series')"
          >
            <template #actions>
              <v-icon icon="mdi-television-play" />
            </template>
          </SectionHeader>
          <div class="schedule-fields">
            <v-text-field
              :model-value="episodePrefillTimeout"
              type="number"
              :min="EPISODE_PREFILL_TIMEOUT_MIN"
              :max="EPISODE_PREFILL_TIMEOUT_MAX"
              step="1"
              :label="t('Time limit per episode (seconds)')"
              :error-messages="episodePrefillTimeoutError"
              :hint="
                t(
                  'Applies only to new runs. Per episode, the limit covers search, provider resolution and NFO preparation; allowed range 15–600 seconds.',
                )
              "
              persistent-hint
              density="compact"
              hide-details="auto"
              @update:model-value="setEpisodePrefillTimeout"
            />
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Film rules')"
            :eyebrow="t('Film classification')"
          >
            <template #actions>
              <v-btn
                variant="outlined"
                size="small"
                :loading="config.previewing.value"
                @click="config.refreshRuleMatches"
              >
                {{ t("Count matches") }}
              </v-btn>
              <RuleAssistant
                v-if="canSuggestRule && config.config.value"
                :rules="config.config.value.film_rules"
                @accept="acceptRule"
              />
              <v-btn
                variant="tonal"
                size="small"
                prepend-icon="mdi-plus"
                :disabled="!config.configEditing.value"
                @click="onAddRule"
              >
                {{ t("Add rule") }}
              </v-btn>
            </template>
          </SectionHeader>
          <p class="muted small-note config-card-lead">
            {{
              t(
                "Rules run deterministically over EPG fields. New rules start disabled; an optional LLM only classifies unresolved events. “Count matches” runs the rules against the current EPG snapshot, so a condition that never fires is visible before saving.",
              )
            }}
          </p>
          <v-text-field
            v-model="config.ruleSearch.value"
            :readonly="false"
            :label="t('Filter rules by id, decision or value')"
            density="compact"
            hide-details
            clearable
            prepend-inner-icon="mdi-magnify"
            class="rule-search"
          />

          <EmptyState
            v-if="!config.config.value.film_rules.length"
            :message="t('No rules configured. Automatic scheduling remains disabled until a rule is added.')"
            compact
          />

          <div v-else class="rule-list">
            <template v-for="entry in config.visibleRules.value" :key="entry.index">
              <div
                v-if="!config.configEditing.value || !isRuleExpanded(entry.index)"
                :data-rule-id="entry.rule.id"
                class="rule-card rule-card--readonly"
              >
                <div class="rule-read-header">
                  <span class="rule-read-id">{{ entry.rule.id }}</span>
                  <StatusPill :tone="entry.rule.decision === 'include' ? 'success' : 'error'">
                    {{ entry.rule.decision }}
                  </StatusPill>
                  <StatusPill tone="neutral">{{ entry.rule.mode }}</StatusPill>
                  <StatusPill :tone="entry.rule.enabled ? 'primary' : 'neutral'">
                    {{ entry.rule.enabled ? t("Enabled") : t("Disabled") }}
                  </StatusPill>
                  <StatusPill
                    v-if="config.ruleMatches.value[entry.index]"
                    :tone="config.ruleMatches.value[entry.index].matches ? 'success' : 'warning'"
                    :title="config.ruleMatches.value[entry.index].examples.join('\n')"
                  >
                    {{ t("{count} match(es)", { count: config.ruleMatches.value[entry.index].matches }) }}
                  </StatusPill>
                  <StatusPill
                    v-if="config.ruleMatchErrors.value[entry.index]"
                    tone="error"
                    :title="config.ruleMatchErrors.value[entry.index]"
                  >
                    {{ t("invalid") }}
                  </StatusPill>
                  <div v-if="config.configEditing.value" class="rule-read-actions">
                    <button
                      type="button"
                      class="btn btn-sm"
                      @click="toggleRuleExpanded(entry.index)"
                    >
                      <i class="mdi mdi-pencil-outline" aria-hidden="true" />
                      <span>{{ t("Edit") }}</span>
                    </button>
                    <button
                      type="button"
                      class="btn btn-sm btn-ghost"
                      :aria-label="t('Duplicate rule')"
                      :title="t('Duplicate rule')"
                      @click="onDuplicateRule(entry.index)"
                    >
                      <i class="mdi mdi-content-copy" aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      class="btn btn-sm btn-danger-ghost"
                      :aria-label="t('Remove rule')"
                      :title="t('Remove rule')"
                      @click="config.askRemoveRule(entry.index)"
                    >
                      <i class="mdi mdi-delete-outline" aria-hidden="true" />
                    </button>
                  </div>
                </div>
                <div v-if="entry.rule.conditions.length" class="rule-read-conditions">
                  <div
                    v-for="(condition, conditionIndex) in entry.rule.conditions"
                    :key="conditionIndex"
                    class="rule-cond-chip"
                  >
                    <span class="rule-cond-chip__field">{{ condition.field }}</span>
                    <span class="rule-cond-chip__op">{{ condition.operator }}</span>
                    <code class="rule-cond-chip__val">{{ condition.value }}</code>
                    <span
                      v-if="condition.field === 'content_code'"
                      class="rule-cond-chip__hint"
                    >
                      {{ config.contentCodeHint(condition.value) }}
                    </span>
                    <button
                      v-if="condition.field === 'content_code'"
                      type="button"
                      class="rule-cond-help-btn"
                      :aria-label="t('Content code reference')"
                      @click="openContentCodes(condition.value)"
                    >
                      <i class="mdi mdi-help-circle-outline" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              </div>

              <v-card
                v-else
                :data-rule-id="entry.rule.id"
                class="rule-card rule-card--editing"
                elevation="0"
              >
                <div class="rule-heading">
                  <v-text-field
                    v-model="entry.rule.id"
                    :label="t('Rule ID')"
                    density="compact"
                    hide-details
                    class="rule-heading__id"
                  />
                  <v-select
                    v-model="entry.rule.decision"
                    :items="[...config.ruleDecisions]"
                    :label="t('Decision')"
                    density="compact"
                    hide-details
                    class="rule-heading__select"
                  />
                  <v-select
                    v-model="entry.rule.mode"
                    :items="[...config.ruleModes]"
                    :label="t('Match mode')"
                    density="compact"
                    hide-details
                    class="rule-heading__mode"
                  />
                  <div class="rule-heading__controls">
                    <v-switch
                      v-model="entry.rule.enabled"
                      :label="t('Enabled')"
                      color="primary"
                      density="compact"
                      hide-details
                      inset
                      class="rule-heading__switch"
                    />
                    <StatusPill
                      v-if="config.ruleMatches.value[entry.index]"
                      :tone="config.ruleMatches.value[entry.index].matches ? 'success' : 'warning'"
                      :title="config.ruleMatches.value[entry.index].examples.join('\n')"
                    >
                      {{ t("{count} match(es)", { count: config.ruleMatches.value[entry.index].matches }) }}
                    </StatusPill>
                    <StatusPill
                      v-if="config.ruleMatchErrors.value[entry.index]"
                      tone="error"
                      :title="config.ruleMatchErrors.value[entry.index]"
                    >
                      {{ t("invalid") }}
                    </StatusPill>
                    <v-btn
                      variant="tonal"
                      color="primary"
                      size="small"
                      prepend-icon="mdi-check"
                      @click="toggleRuleExpanded(entry.index)"
                    >
                      {{ t("Done") }}
                    </v-btn>
                    <v-btn
                      icon="mdi-content-copy"
                      variant="text"
                      size="small"
                      :aria-label="t('Duplicate rule')"
                      :title="t('Duplicate rule')"
                      @click="onDuplicateRule(entry.index)"
                    />
                    <v-btn
                      icon="mdi-delete-outline"
                      variant="text"
                      size="small"
                      color="error"
                      :aria-label="t('Remove rule')"
                      :title="t('Remove rule')"
                      @click="config.askRemoveRule(entry.index)"
                    />
                  </div>
                </div>

                <div class="condition-list">
                  <div
                    v-for="(condition, conditionIndex) in entry.rule.conditions"
                    :key="conditionIndex"
                    class="condition-row"
                  >
                    <div class="condition-row__top">
                      <v-select
                        v-model="condition.field"
                        :items="[...config.conditionFields]"
                        :label="t('EPG field')"
                        density="compact"
                        hide-details
                        class="condition-row__field"
                      />
                      <v-select
                        v-model="condition.operator"
                        :items="[...config.conditionOperators]"
                        :label="t('Operator')"
                        density="compact"
                        hide-details
                        class="condition-row__operator"
                      />
                      <div class="condition-row__actions">
                        <v-btn
                          v-if="condition.operator === 'regex' && regexAlternatives(String(condition.value ?? ''))"
                          size="small"
                          variant="outlined"
                          prepend-icon="mdi-format-list-bulleted"
                          @click="dialogs.openValueDialog(entry.rule, condition)"
                        >
                          {{ t("Values") }}
                        </v-btn>
                        <v-btn
                          v-if="condition.field === 'content_code'"
                          icon="mdi-help-circle-outline"
                          variant="text"
                          size="small"
                          :aria-label="t('Content code reference')"
                          :title="t('Content code reference')"
                          @click="openContentCodes(condition.value)"
                        />
                        <v-btn
                          icon="mdi-close"
                          variant="text"
                          size="small"
                          color="error"
                          :aria-label="t('Remove condition')"
                          :title="t('Remove condition')"
                          @click="config.removeCondition(entry.rule, conditionIndex)"
                        />
                      </div>
                    </div>

                    <p v-if="config.fieldHints[condition.field]" class="condition-row__field-hint">
                      {{ t(config.fieldHints[condition.field]) }}
                    </p>

                    <v-textarea
                      v-model="condition.value"
                      :label="t('Value')"
                      :class="{
                        'mono-textarea':
                          condition.operator === 'regex' || config.isTermList(condition.operator),
                      }"
                      class="condition-row__value"
                      density="compact"
                      :rows="conditionRows(condition.value)"
                      :hint="
                        condition.field === 'content_code'
                          ? config.contentCodeHint(condition.value)
                          : config.isTermList(condition.operator)
                            ? t('separate terms with |; a match on any term counts')
                            : ''
                      "
                      :persistent-hint="
                        condition.field === 'content_code' || config.isTermList(condition.operator)
                      "
                      :hide-details="
                        condition.field !== 'content_code' && !config.isTermList(condition.operator)
                      "
                    />
                  </div>
                </div>

                <div class="rule-footer">
                  <v-btn
                    variant="outlined"
                    size="small"
                    prepend-icon="mdi-plus"
                    @click="config.addCondition(entry.rule)"
                  >
                    {{ t("Add condition") }}
                  </v-btn>
                </div>
              </v-card>
            </template>
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('Scheduling defaults')"
            :eyebrow="t('Timer policy')"
          >
            <template #actions>
              <v-icon icon="mdi-timer-cog-outline" />
            </template>
          </SectionHeader>
          <div class="config-field-grid">
            <v-text-field
              v-model.number="config.config.value.timer.max_open_timers_per_movie"
              type="number"
              min="1"
              :label="t('Maximum open timers per movie')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.timer.pre_minutes"
              type="number"
              min="0"
              :label="t('Padding before (minutes)')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.timer.post_minutes"
              type="number"
              min="0"
              :label="t('Padding after (minutes)')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.timer.priority"
              type="number"
              min="0"
              max="100"
              :label="t('Timer priority')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.timer.recording_folder"
              :label="t('Recording folder')"
              density="compact"
              hide-details="auto"
            />
            <v-select
              v-model="config.config.value.timer.recording_format"
              :items="config.timerFormats.value"
              :label="t('Recording format')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.timer.after_process"
              class="align-self-start"
              :label="t('After-process command')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.timer.reconciliation_interval_seconds"
              type="number"
              min="30"
              :label="t('Timer reconciliation interval (seconds)')"
              :hint="t('Compares planned recordings with DVBViewer timers. Minimum wait between EPG-driven runs and retry delay after errors. Does not change cron schedules.')"
              persistent-hint
              density="compact"
              hide-details="auto"
            />
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader :level="3" :title="t('Scheduling')" />
          <p class="muted small-note config-card-lead">
            {{ t("Each full run scans the library. If both schedules coincide, the library is scanned only once.") }}
          </p>
          <div class="schedule-fields">
            <v-text-field
              v-model="config.config.value.timer.timezone"
              :label="t('IANA timezone')"
              placeholder="Europe/Berlin"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.timer.reconcile_cron"
              :label="t('Full run (cron)')"
              :hint="fullRun.hint || t('Blank: use schedule_at or the EPG interval.')"
              :error-messages="fullRun.error"
              persistent-hint
              spellcheck="false"
              persistent-placeholder
              density="compact"
            >
              <template v-if="canSuggestRule" #append-inner>
                <CronAssistant
                  :target="t('Full run (cron)')"
                  :timezone="config.config.value.timer.timezone"
                  @accept="config.config.value.timer.reconcile_cron = $event"
                />
              </template>
            </v-text-field>
            <v-text-field
              v-model="config.config.value.timer.library_scan_cron"
              :label="t('Additional library scan (cron)')"
              :hint="libraryScan.hint || t('Blank: no additional scans.')"
              :error-messages="libraryScan.error"
              persistent-hint
              spellcheck="false"
              persistent-placeholder
              density="compact"
            >
              <template v-if="canSuggestRule" #append-inner>
                <CronAssistant
                  :target="t('Additional library scan (cron)')"
                  :timezone="config.config.value.timer.timezone"
                  @accept="config.config.value.timer.library_scan_cron = $event"
                />
              </template>
            </v-text-field>
          </div>
          <p class="muted small-note config-card-note">
            {{ t("Cron: minute, hour, day of month, month, day of week. Example: 0 3 * * * runs daily at 03:00.") }}
          </p>
        </v-card>

        <v-card v-if="probeWindow" class="content-card" elevation="0">
          <SectionHeader :level="3" :title="t('Video analysis (ffprobe)')" />
          <p class="muted small-note config-card-lead">
            {{ t("After a scan, ffprobe briefly opens each new or changed library video once to read its resolution, audio and runtime. This can wake a sleeping disk. Videos already read are not opened again.") }}
          </p>
          <div class="schedule-fields">
            <v-switch
              v-model="probeWindow.enabled"
              :label="t('Only within a time window')"
              :disabled="!config.configEditing.value"
              color="primary"
              density="compact"
              hide-details
              inset
            />
            <v-text-field
              v-model="probeWindow.start"
              type="time"
              :label="t('Window start')"
              :error-messages="probeTimeError(probeWindow.start)"
              persistent-placeholder
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="probeWindow.end"
              type="time"
              :label="t('Window end')"
              :error-messages="probeTimeError(probeWindow.end)"
              persistent-placeholder
              density="compact"
              hide-details="auto"
            />
          </div>
          <p class="muted small-note config-card-note">
            {{ t("Off (recommended): videos may be opened at any time. On: files first read outside the window never get their real runtime compared with the .nfo. An end before the start runs past midnight; equal times mean no restriction. Times use the time zone above.") }}
          </p>
        </v-card>

      </div>

      <v-card v-if="config.rawYamlActive.value" class="content-card yaml-card" elevation="0">
        <SectionHeader
          :level="3"
          :title="t('Validated YAML')"
          :eyebrow="t('Advanced')"
        >
          <template #actions>
            <v-btn
              size="small"
              variant="tonal"
              :disabled="!config.configEditing.value"
              @click="config.applyYamlToForm"
            >
              {{ t("Apply to form") }}
            </v-btn>
          </template>
        </SectionHeader>
        <p class="muted small-note config-card-lead">
          {{
            t(
              "Changes in the form update this document. To edit YAML directly, apply it to the form before saving.",
            )
          }}
        </p>
        <v-textarea
          v-model="config.configYaml.value"
          class="yaml-editor"
          auto-grow
          rows="32"
          spellcheck="false"
          hide-details
          :aria-label="t('Configuration YAML')"
        />
        <v-btn
          block
          color="primary"
          class="yaml-save-btn"
          :disabled="!config.configEditing.value"
          prepend-icon="mdi-content-save-check-outline"
          :loading="config.saving.value"
          @click="config.saveConfirmation.value = true"
        >
          {{ t("Save and apply configuration") }}
        </v-btn>
      </v-card>
    </div>
    </v-defaults-provider>

    <v-skeleton-loader v-else type="article, article" />

    <ConfirmDialog
      v-model="config.saveConfirmation.value"
      :title="t('Save and apply configuration')"
      :message="
        t(
          'Server credentials remain in environment secrets. A valid save stores the configuration; the next scheduled cycle applies it.',
        )
      "
      :confirm-label="t('Save and apply')"
      confirm-color="primary"
      :loading="config.saving.value"
      @confirm="config.applyConfig"
    />

    <ConfirmDialog
      v-model="config.deleteRuleDialog.value"
      :title="t('Remove rule')"
      :message="
        config.pendingRuleDelete.value
          ? `${t('Remove rule')}: ${config.pendingRuleDelete.value.id}`
          : ''
      "
      :confirm-label="t('Remove rule')"
      confirm-color="error"
      @confirm="config.confirmRemoveRule"
    />

    <v-dialog v-model="contentCodesOpen" max-width="560">
      <v-card class="content-code-help" elevation="0">
        <v-card-text class="content-code-help__body">
          <div class="content-code-help__header">
            <p class="eyebrow content-code-help__title">{{ t("DVB CONTENT CODES") }}</p>
            <v-btn
              icon="mdi-close"
              variant="text"
              size="small"
              :aria-label="t('Close')"
              @click="contentCodesOpen = false"
            />
          </div>
          <DataTable
            :rows="config.contentCodeTable"
            :columns="contentCodeColumns"
            row-key="code"
            initial-sort-key="code"
            :row-class="
              (row) =>
                activeContentCodeValue !== null &&
                activeContentCodeValue !== '' &&
                row.nibble === (Number(activeContentCodeValue) >> 4)
                  ? 'content-code-current'
                  : undefined
            "
          >
            <template #cell-hex="{ row }">
              <code>0x{{ row.hex }}</code>
            </template>
            <template #cell-label="{ row }">
              {{ t(row.label) }}
            </template>
          </DataTable>
          <p class="muted small-note content-code-help__note">
            {{
              t(
                "The high nibble names the genre, the low nibble is the broadcaster's sub-genre; broadcasters map it loosely, so only the coarse category is reliable.",
              )
            }}
          </p>
        </v-card-text>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.config-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.config-layout--single {
  grid-template-columns: minmax(0, 1fr);
}

.config-field-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px 14px;
  margin-top: 6px;
}

.schedule-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 17rem), 1fr));
  align-items: start;
  gap: 16px 14px;
}

.config-card-lead {
  margin-bottom: 12px;
}

.config-card-note {
  margin-top: 12px;
}

.path-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 4px;
}

.path-row {
  margin-bottom: 0;
}

.path-add {
  gap: 10px;
  margin-top: 16px;
}

.config-path-badge {
  flex: 1 1 auto;
}

.rule-search {
  margin: 0 0 14px;
  max-width: 440px;
}

.channel-filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.channel-mode-toggle {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  gap: 2px;
}

.channel-mode-btn {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: var(--text-sm);
  font-weight: 500;
  padding: 4px 10px;
  border-radius: calc(var(--radius-sm) - 2px);
  cursor: pointer;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.channel-mode-btn:hover {
  color: var(--text-primary);
}

.channel-mode-btn--active {
  background: var(--tone-primary-bg);
  color: var(--tone-primary-fg);
}

.channel-search-wrap {
  position: relative;
  flex: 1 1 200px;
  max-width: 320px;
  display: flex;
  align-items: center;
}

.channel-search-icon {
  position: absolute;
  left: 9px;
  font-size: var(--text-md);
  color: var(--text-muted);
  pointer-events: none;
}

.channel-search-input {
  width: 100%;
  height: 32px;
  padding: 0 10px 0 30px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-input, var(--border-default));
  background: var(--bg-input, var(--bg-surface));
  color: var(--text-primary);
  font-size: var(--text-sm);
  outline: none;
}

.channel-search-input:focus {
  border-color: var(--tone-primary-border);
}

.channel-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
  line-height: 1.3;
  cursor: pointer;
  user-select: none;
  min-width: 0;
  transition: border-color 0.12s ease, background-color 0.12s ease;
}

.channel-chip:hover:not(.channel-chip--disabled) {
  border-color: var(--border-default);
  background: var(--bg-elevated);
}

.channel-chip--active {
  background: var(--tone-primary-bg);
  border-color: var(--tone-primary-border);
}

.channel-chip--disabled {
  cursor: default;
}

.channel-chip-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.channel-empty-note {
  margin: 6px 0;
}

.channel-list-footer {
  display: flex;
  justify-content: flex-start;
  margin-top: 10px;
}

.channel-show-all-btn {
  appearance: none;
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
  color: var(--text-primary);
  font-size: var(--text-sm);
  font-weight: 500;
  padding: 5px 12px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.channel-show-all-btn:hover {
  border-color: var(--tone-primary-border);
  color: var(--tone-primary-fg);
}

.rule-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.rule-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px !important;
  margin-top: 0;
  border: 1px solid var(--border-subtle) !important;
  border-radius: var(--radius-md) !important;
  background: var(--bg-surface) !important;
  overflow: visible !important;
}

.rule-card--editing {
  padding: 22px 20px 18px !important;
  gap: 16px;
  border-color: var(--tone-primary-border) !important;
}

.rule-card--readonly {
  gap: 10px;
}

.rule-read-header {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.rule-read-actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.rule-read-id {
  font-weight: 600;
  font-size: var(--text-base);
  color: var(--text-primary);
  margin-right: 4px;
}

.rule-read-conditions {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rule-cond-chip {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  font-size: var(--text-sm);
  line-height: 1.4;
}

.rule-cond-chip__field {
  font-family: var(--font-mono);
  font-weight: 600;
  color: var(--text-primary);
}

.rule-cond-chip__op {
  font-family: var(--font-mono);
  color: var(--text-muted);
}

.rule-cond-chip__val {
  font-family: var(--font-mono);
  color: var(--text-primary);
  word-break: break-word;
  white-space: pre-wrap;
}

.rule-cond-chip__hint {
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.rule-cond-help-btn {
  appearance: none;
  border: none;
  background: transparent;
  color: var(--text-muted);
  padding: 0 2px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  font-size: var(--text-md);
  line-height: 1;
}

.rule-cond-help-btn:hover {
  color: var(--text-primary);
}

.rule-heading {
  display: grid;
  grid-template-columns: minmax(180px, 1fr) 136px 124px auto;
  gap: 12px;
  align-items: center;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--border-subtle);
}

.rule-heading__controls {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.rule-heading__switch {
  flex: none;
  margin-right: 4px;
}

.condition-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.condition-row {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin: 0;
  padding: 18px 16px 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-default);
  background: var(--bg-elevated);
}

.condition-row__top {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.condition-row__field {
  flex: 0 1 200px;
  min-width: 150px;
}

.condition-row__operator {
  flex: 0 1 170px;
  min-width: 140px;
}

.condition-row__field-hint {
  margin: -8px 0 0 2px;
  font-size: var(--text-xs);
  line-height: 1.4;
  color: var(--text-muted);
}

.condition-row__actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 40px;
}

.condition-row__value {
  width: 100%;
}

.condition-row__value :deep(textarea.v-field__input) {
  resize: vertical;
  min-height: 42px;
}

.rule-footer {
  display: flex;
  justify-content: flex-start;
}

@media (max-width: 860px) {
  .rule-heading {
    grid-template-columns: minmax(0, 1fr) 136px 124px;
  }

  .rule-heading__controls {
    grid-column: 1 / -1;
    justify-content: flex-end;
  }
}

@media (max-width: 560px) {
  .rule-heading {
    grid-template-columns: minmax(0, 1fr);
  }

  .condition-row__field,
  .condition-row__operator {
    flex: 1 1 140px;
  }
}

.yaml-card {
  padding: 20px 24px !important;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.yaml-save-btn {
  margin-top: 4px;
}

.content-code-help {
  max-height: 80vh;
  overflow-y: auto;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  color: var(--text-primary);
}

.content-code-help__body {
  padding: 16px 18px !important;
}

.content-code-help__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.content-code-help__title {
  margin-bottom: 0;
}

.content-code-help__note {
  margin-top: 10px;
}

@media (max-width: 640px) {
  .channel-mode-btn,
  .channel-search-input,
  .channel-chip,
  .channel-show-all-btn {
    min-height: 44px;
  }
}

@media (max-width: 720px) {
  .config-field-grid {
    grid-template-columns: 1fr;
  }

  .yaml-card {
    padding: 14px 16px !important;
  }

  .rule-card {
    padding: 14px !important;
  }
}
</style>
