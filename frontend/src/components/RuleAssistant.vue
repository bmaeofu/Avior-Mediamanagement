<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { errorMessage } from "../composables/formatters";
import type { FilmRule } from "../config";
import { t } from "../i18n";
import { draftRule, previewProposal } from "../ruleAssistant";
import { StatusPill } from "./ui";

const props = defineProps<{ rules: FilmRule[] }>();
const emit = defineEmits<{ accept: [rule: FilmRule] }>();
const open = ref(false);
const description = ref("");
const busy = ref(false);
const error = ref("");
const preview = ref<Awaited<ReturnType<typeof previewProposal>> | null>(null);
const draft = computed(() => preview.value && draftRule(preview.value.rule, props.rules));

watch([description, open], () => {
  error.value = "";
  preview.value = null;
});

async function suggest() {
  const text = description.value.trim();
  if (!text || busy.value) return;
  busy.value = true;
  error.value = "";
  preview.value = null;
  try {
    const result = await previewProposal(text);
    if (open.value) preview.value = result;
  } catch (reason) {
    error.value = t(errorMessage(reason));
  } finally {
    busy.value = false;
  }
}

function accept() {
  if (!draft.value) return;
  emit("accept", draft.value);
  open.value = false;
  description.value = "";
}
</script>

<template>
  <v-dialog v-model="open" max-width="620" scrollable aria-labelledby="rule-assistant-title">
    <template #activator="{ props: activator }">
      <v-btn
        v-bind="activator"
        variant="outlined"
        size="small"
        prepend-icon="mdi-text-box-search-outline"
        :disabled="busy && !open"
      >
        {{ t("Suggest rule") }}
      </v-btn>
    </template>
    <v-card>
      <v-card-title id="rule-assistant-title">{{ t("Suggest a film rule") }}</v-card-title>
      <v-card-text class="rule-assistant">
        <p class="muted small-note">
          {{ t("Only your description goes to the model. The service checks the rule against the current EPG.") }}
        </p>
        <v-textarea
          v-model="description"
          :label="t('What should the rule include or exclude?')"
          :placeholder="t('Include films with Spielfilm in the subtitle on weekends.')"
          :readonly="busy"
          rows="3"
          maxlength="1500"
          hide-details
        />
        <v-btn
          variant="tonal"
          color="primary"
          :loading="busy"
          :disabled="!description.trim()"
          @click="suggest"
        >
          {{ t("Suggest and check") }}
        </v-btn>
        <v-alert v-if="error" type="error" variant="tonal" density="compact" role="alert">
          {{ error }}
        </v-alert>
        <section v-if="preview && draft" aria-live="polite" class="rule-assistant__result">
          <div class="d-flex align-center flex-wrap ga-2">
            <strong>{{ draft.id }}</strong>
            <StatusPill :tone="draft.decision === 'include' ? 'success' : 'error'">
              {{ draft.decision }}
            </StatusPill>
            <StatusPill tone="neutral">{{ draft.mode }}</StatusPill>
          </div>
          <ul class="ps-5">
            <li v-for="(condition, index) in draft.conditions" :key="index">
              {{ condition.field }} {{ condition.operator }} <code>{{ condition.value }}</code>
            </li>
          </ul>
          <v-alert :type="preview.matches ? 'info' : 'warning'" variant="tonal" density="compact">
            {{ preview.events
              ? t("Matches {matches} of {events} airings when enabled.", { matches: preview.matches, events: preview.events })
              : t("No EPG data available to check this rule.") }}
            <ul v-if="preview.examples.length" class="ps-5">
              <li v-for="(example, index) in preview.examples" :key="index">{{ example }}</li>
            </ul>
          </v-alert>
          <p class="muted small-note">{{ t("The rule starts disabled. Nothing is saved until you save the configuration.") }}</p>
        </section>
      </v-card-text>
      <v-card-actions class="flex-wrap">
        <v-spacer />
        <v-btn @click="open = false">{{ t("Cancel") }}</v-btn>
        <v-btn :disabled="!draft" color="primary" variant="flat" @click="accept">
          {{ t("Add to draft") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.rule-assistant,
.rule-assistant__result {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
  overflow-wrap: anywhere;
}

.rule-assistant__result code {
  white-space: pre-wrap;
}
</style>
