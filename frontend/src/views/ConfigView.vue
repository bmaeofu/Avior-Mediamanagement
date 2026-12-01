<script setup lang="ts">
import { computed } from "vue";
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
import { t, tServer } from "../i18n";
import { regexAlternatives } from "../regexValues";

const { core, config, dialogs } = useAppState();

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
    width: "84px",
    sortBy: (row) => row.code,
  },
  {
    key: "hex",
    label: t("Hex"),
    nowrap: true,
    width: "76px",
    sortBy: (row) => row.code,
  },
  {
    key: "label",
    label: t("Genre"),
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
          :disabled="!config.config.value || !config.configEditing.value"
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
        v-model="config.configEditing.value"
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

    <div
      v-if="config.config.value"
      class="config-layout"
      :class="{
        'config-layout--single': !config.rawYamlActive.value,
        'config-readonly': !config.configEditing.value,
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
          <div v-if="core.uniqueChannels.value.length" class="channel-grid">
            <v-checkbox
              v-for="entry in core.uniqueChannels.value"
              :key="entry.channel.channel_id"
              :model-value="config.isAllowed(entry)"
              :label="entry.channel.name"
              color="primary"
              density="compact"
              hide-details
              @update:model-value="config.setAllowed(entry, $event)"
            />
          </div>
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
              @keyup.enter="config.addSearchPath"
            />
            <v-btn variant="tonal" prepend-icon="mdi-plus" @click="config.addSearchPath">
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
              <v-btn
                variant="tonal"
                size="small"
                prepend-icon="mdi-plus"
                @click="config.addRule"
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
            <v-card
              v-for="entry in config.visibleRules.value"
              :key="entry.index"
              :data-rule-id="entry.rule.id"
              class="rule-card"
              elevation="0"
            >
              <div class="rule-heading">
                <v-text-field
                  v-model="entry.rule.id"
                  :label="t('Rule ID')"
                  density="compact"
                  hide-details
                />
                <v-select
                  v-model="entry.rule.decision"
                  :items="[...config.ruleDecisions]"
                  :label="t('Decision')"
                  density="compact"
                  hide-details
                />
                <v-select
                  v-model="entry.rule.mode"
                  :items="[...config.ruleModes]"
                  :label="t('Match mode')"
                  density="compact"
                  hide-details
                />
                <v-switch
                  v-model="entry.rule.enabled"
                  :label="t('Enabled')"
                  color="primary"
                  hide-details
                  inset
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
                  icon="mdi-content-copy"
                  variant="text"
                  size="small"
                  :aria-label="t('Duplicate rule')"
                  @click="config.duplicateRule(entry.index)"
                />
                <v-btn
                  icon="mdi-delete-outline"
                  variant="text"
                  size="small"
                  color="error"
                  :aria-label="t('Remove rule')"
                  @click="config.askRemoveRule(entry.index)"
                />
              </div>

              <div
                v-for="(condition, conditionIndex) in entry.rule.conditions"
                :key="conditionIndex"
                class="condition-row"
              >
                <v-select
                  v-model="condition.field"
                  :items="[...config.conditionFields]"
                  :hint="config.fieldHints[condition.field] ? t(config.fieldHints[condition.field]) : ''"
                  :persistent-hint="Boolean(config.fieldHints[condition.field])"
                  :hide-details="!config.fieldHints[condition.field]"
                  :label="t('EPG field')"
                  density="compact"
                />
                <v-select
                  v-model="condition.operator"
                  :items="[...config.conditionOperators]"
                  :label="t('Operator')"
                  density="compact"
                  hide-details
                />
                <v-textarea
                  v-model="condition.value"
                  :label="t('Value')"
                  :class="{ 'mono-textarea': condition.operator === 'regex' }"
                  density="compact"
                  rows="1"
                  auto-grow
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
                <v-btn
                  v-if="condition.operator === 'regex' && regexAlternatives(String(condition.value ?? ''))"
                  size="small"
                  variant="outlined"
                  prepend-icon="mdi-format-list-bulleted"
                  @click="dialogs.openValueDialog(entry.rule, condition)"
                >
                  {{ t("Values") }}
                </v-btn>
                <v-menu
                  v-if="condition.field === 'content_code'"
                  location="bottom start"
                  offset="6"
                  :close-on-content-click="false"
                >
                  <template #activator="{ props: menuProps }">
                    <v-btn
                      v-bind="menuProps"
                      icon="mdi-help-circle-outline"
                      variant="text"
                      size="small"
                      :aria-label="t('Content code reference')"
                    />
                  </template>
                  <v-card class="content-code-help" min-width="320" max-width="480" elevation="0">
                    <v-card-text class="content-code-help__body">
                      <p class="eyebrow content-code-help__title">{{ t("DVB CONTENT CODES") }}</p>
                      <DataTable
                        :rows="config.contentCodeTable"
                        :columns="contentCodeColumns"
                        row-key="code"
                        initial-sort-key="code"
                        :row-class="
                          (row) =>
                            row.nibble === (Number(condition.value) >> 4)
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
                </v-menu>
                <v-btn
                  icon="mdi-close"
                  variant="text"
                  size="small"
                  :aria-label="t('Remove condition')"
                  @click="config.removeCondition(entry.rule, conditionIndex)"
                />
              </div>

              <div class="rule-footer">
                <v-btn
                  variant="text"
                  size="small"
                  prepend-icon="mdi-plus"
                  @click="config.addCondition(entry.rule)"
                >
                  {{ t("Add condition") }}
                </v-btn>
              </div>
            </v-card>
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
              :items="[...config.timerFormats]"
              :label="t('Recording format')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.timer.after_process"
              :label="t('After-process command')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.timer.reconciliation_interval_seconds"
              type="number"
              min="30"
              :label="t('Reconcile interval (seconds)')"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.timer.timezone"
              :label="t('IANA timezone')"
              placeholder="Europe/Berlin"
              density="compact"
              hide-details="auto"
            />
          </div>
        </v-card>

        <v-card class="content-card" elevation="0">
          <SectionHeader
            :level="3"
            :title="t('LLM settings')"
            :eyebrow="t('Optional classifier')"
          >
            <template #actions>
              <v-switch
                v-model="config.config.value.llm.enabled"
                :label="t('Enabled')"
                color="primary"
                hide-details
                inset
              />
            </template>
          </SectionHeader>
          <div class="config-field-grid">
            <v-text-field
              v-model="config.config.value.llm.base_url"
              :label="t('OpenAI-compatible base URL')"
              :disabled="!config.config.value.llm.enabled"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model="config.config.value.llm.model"
              :label="t('Model')"
              :disabled="!config.config.value.llm.enabled"
              density="compact"
              hide-details="auto"
            />
            <v-text-field
              v-model.number="config.config.value.llm.minimum_confidence"
              type="number"
              min="0"
              max="1"
              step="0.01"
              :label="t('Minimum confidence')"
              :disabled="!config.config.value.llm.enabled"
              density="compact"
              hide-details="auto"
            />
          </div>
          <p class="muted small-note config-card-note">
            {{
              t(
                "LLM credentials use the optional LLM_API_KEY environment secret. The classifier cannot mutate timers.",
              )
            }}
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
            <v-btn size="small" variant="tonal" @click="config.applyYamlToForm">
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
          prepend-icon="mdi-content-save-check-outline"
          :loading="config.saving.value"
          @click="config.saveConfirmation.value = true"
        >
          {{ t("Save and apply configuration") }}
        </v-btn>
      </v-card>
    </div>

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
  gap: 14px;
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
  gap: 10px;
}

.path-row {
  margin-bottom: 0;
}

.path-add {
  gap: 10px;
  margin-top: 12px;
}

.config-path-badge {
  flex: 1 1 auto;
}

.rule-search {
  margin: 0 0 14px;
  max-width: 440px;
}

.rule-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.rule-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px !important;
  margin-top: 0;
  border: 1px solid var(--border-subtle) !important;
  border-radius: var(--radius-md) !important;
  background: var(--bg-surface) !important;
}

.rule-heading {
  gap: 10px;
  flex-wrap: wrap;
}

.condition-row {
  gap: 10px;
  margin: 0;
  align-items: flex-start;
}

.rule-footer {
  display: flex;
  justify-content: flex-start;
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
  max-height: 70vh;
  max-width: min(480px, calc(100vw - 24px));
  overflow-y: auto;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  color: var(--text-primary);
}

.content-code-help__body {
  padding: 16px 18px !important;
}

.content-code-help__title {
  margin-bottom: 10px;
}

.content-code-help__note {
  margin-top: 10px;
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
