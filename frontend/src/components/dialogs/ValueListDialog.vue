<script setup lang="ts">
import { ref, watch } from "vue";
import type { RegexSuggestResult } from "../../api";
import { t, tServer } from "../../i18n";
import { joinRegexAlternatives, literalAlternative, regexAlternatives } from "../../regexValues";

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    ruleId: string;
    values: readonly string[];
    assistLoading?: boolean;
    assistError?: string;
    assistResult?: RegexSuggestResult | null;
  }>(),
  {
    assistLoading: false,
    assistError: "",
    assistResult: null,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
  apply: [values: string[]];
  suggest: [payload: { description: string; pattern: string; examples: { text: string; match: boolean }[] }];
}>();

const valueDraft = ref<string[]>([]);
const newValue = ref("");
const newValueWordStart = ref(true);
const newValueSuffix = ref(true);
const localError = ref("");

const assistDescription = ref("");
const assistExamples = ref<{ text: string; match: boolean }[]>([{ text: "", match: true }]);

watch(
  () => [props.modelValue, props.values] as const,
  ([open, vals]) => {
    if (open) {
      valueDraft.value = [...vals];
      newValue.value = "";
      localError.value = "";
    }
  },
  { immediate: true },
);

function removeValue(index: number): void {
  valueDraft.value = valueDraft.value.filter((_, i) => i !== index);
}

function addValue(): void {
  const alternative = literalAlternative(
    newValue.value,
    newValueWordStart.value,
    newValueSuffix.value,
  );
  if (!alternative) return;
  valueDraft.value = [...valueDraft.value, alternative];
  newValue.value = "";
  localError.value = "";
}

function onSuggest(): void {
  if (!assistDescription.value.trim()) return;
  emit("suggest", {
    description: assistDescription.value,
    pattern: joinRegexAlternatives(valueDraft.value),
    examples: assistExamples.value.filter((entry) => entry.text.trim()),
  });
}

function applySuggestedPattern(): void {
  if (!props.assistResult?.valid) return;
  const parts = regexAlternatives(props.assistResult.pattern);
  if (parts && parts.length) {
    valueDraft.value = parts;
    localError.value = "";
  } else if (props.assistResult.pattern.trim()) {
    valueDraft.value = [props.assistResult.pattern.trim()];
    localError.value = "";
  }
}

function onApply(): void {
  const joined = joinRegexAlternatives(valueDraft.value);
  if (!joined) {
    localError.value = t(
      "At least one value is required; an empty pattern matches every title.",
    );
    return;
  }
  emit("apply", [...valueDraft.value]);
  emit("update:modelValue", false);
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    max-width="740"
    scrollable
    @update:model-value="(val) => emit('update:modelValue', val)"
  >
    <v-card class="dialog-shell">
      <v-card-title class="dialog-header sidecar-title">
        <span class="val-title">{{ t("Values of “{rule}”", { rule: ruleId }) }}</span>
        <v-btn
          icon="mdi-close"
          variant="text"
          size="small"
          :aria-label="t('Close')"
          @click="emit('update:modelValue', false)"
        />
      </v-card-title>
      <v-card-text class="dialog-body">
        <p class="muted small-note val-intro">
          {{
            t(
              "Each entry is one alternative of the pattern. Existing entries are kept verbatim; a new one is escaped, so a literal never becomes a pattern by accident.",
            )
          }}
        </p>

        <div class="value-list">
          <v-chip
            v-for="(alternative, index) in valueDraft"
            :key="`${alternative}-${index}`"
            size="small"
            variant="tonal"
            closable
            @click:close="removeValue(index)"
          >
            {{ alternative }}
          </v-chip>
        </div>

        <div class="filter-grid value-add">
          <v-text-field
            v-model="newValue"
            :label="t('Add value')"
            density="compact"
            hide-details
            class="filter-wide"
            @keyup.enter="addValue"
          />
          <v-switch
            v-model="newValueWordStart"
            :label="t('Word start (\\b)')"
            density="compact"
            hide-details
            inset
          />
          <v-switch
            v-model="newValueSuffix"
            :label="t('Allow suffix (\\w*)')"
            density="compact"
            hide-details
            inset
          />
          <v-btn variant="tonal" rounded="pill" :disabled="!newValue.trim()" @click="addValue">
            {{ t("Add") }}
          </v-btn>
        </div>

        <v-alert
          v-if="localError"
          type="error"
          variant="tonal"
          density="compact"
        >
          {{ localError }}
        </v-alert>

        <v-divider class="val-divider" />

        <div class="val-assist">
          <p class="eyebrow">{{ t("ASSISTED DRAFT") }}</p>
          <p class="muted small-note val-intro">
            {{
              t(
                "Describe what the pattern should match and give one or two examples. A local model drafts the pattern; the service compiles it and checks every example before you apply it.",
              )
            }}
          </p>

          <v-text-field
            v-model="assistDescription"
            :label="t('What should match?')"
            density="compact"
            hide-details
          />

          <div
            v-for="(example, index) in assistExamples"
            :key="index"
            class="filter-grid"
          >
            <v-text-field
              v-model="example.text"
              :label="t('Example title')"
              density="compact"
              hide-details
              class="filter-wide"
            />
            <v-switch
              v-model="example.match"
              :label="t('must match')"
              density="compact"
              hide-details
              inset
            />
          </div>

          <div class="val-assist-actions">
            <v-btn
              variant="text"
              size="small"
              rounded="pill"
              prepend-icon="mdi-plus"
              @click="assistExamples.push({ text: '', match: true })"
            >
              {{ t("Add example") }}
            </v-btn>
            <v-btn
              color="primary"
              variant="tonal"
              size="small"
              rounded="pill"
              :loading="assistLoading"
              :disabled="!assistDescription.trim()"
              @click="onSuggest"
            >
              {{ t("Suggest pattern") }}
            </v-btn>
          </div>

          <v-alert
            v-if="assistError"
            type="error"
            variant="tonal"
            density="compact"
          >
            {{ tServer(assistError) }}
          </v-alert>

          <template v-if="assistResult">
            <v-alert
              :type="assistResult.valid ? 'success' : 'error'"
              variant="tonal"
              density="compact"
            >
              <code>{{ assistResult.pattern }}</code>
              <div v-if="assistResult.error" class="muted small-note">
                {{ tServer(assistResult.error) }}
              </div>
            </v-alert>
            <div
              v-for="(check, index) in assistResult.examples"
              :key="index"
              class="muted small-note"
            >
              {{ t(check.ok ? "ok" : "fail") }} · {{ check.text }} ·
              {{
                t("expected {wanted}, got {actual}", {
                  wanted: t(check.expected ? "match" : "no match"),
                  actual: t(check.actual ? "match" : "no match"),
                })
              }}
            </div>
            <div>
              <v-btn
                size="small"
                color="primary"
                rounded="pill"
                :disabled="!assistResult.valid"
                @click="applySuggestedPattern"
              >
                {{
                  assistResult.examples.some((check) => !check.ok)
                    ? t("Use these values anyway ({count} example(s) fail)", {
                        count: assistResult.examples.filter((check) => !check.ok).length,
                      })
                    : t("Use these values")
                }}
              </v-btn>
            </div>
          </template>
        </div>
      </v-card-text>

      <v-card-actions class="dialog-footer">
        <v-btn variant="text" rounded="pill" @click="emit('update:modelValue', false)">
          {{ t("Cancel") }}
        </v-btn>
        <v-spacer />
        <v-btn color="primary" variant="flat" rounded="pill" @click="onApply">
          {{ t("Apply values") }}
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

.val-title {
  min-width: 0;
  white-space: normal;
  line-height: 1.35;
}

.dialog-body {
  padding: 18px 24px;
  display: grid;
  gap: 14px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.val-intro {
  margin: 0;
}

.val-divider {
  margin: 4px 0;
}

.val-assist {
  display: grid;
  gap: 12px;
}

.val-assist-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
