<script setup lang="ts">
import { ref, useId, watch } from "vue";
import { suggestCron } from "../api";
import { errorMessage } from "../composables/formatters";
import { t } from "../i18n";
import { formatServiceTime } from "../time";

const props = defineProps<{ target: string; timezone: string }>();
const emit = defineEmits<{ accept: [expression: string] }>();
const titleId = useId();
const open = ref(false);
const input = ref<{ focus: () => void } | null>(null);
const description = ref("");
const busy = ref(false);
const error = ref("");
const proposal = ref<{ expression: string; next_runs: string[] } | null>(null);

watch([description, open], () => {
  error.value = "";
  proposal.value = null;
});

async function suggest() {
  const text = description.value.trim();
  if (!text || busy.value) return;
  busy.value = true;
  error.value = "";
  proposal.value = null;
  try {
    const result = await suggestCron(text, props.timezone);
    if (open.value) proposal.value = result;
  } catch (reason) {
    if (open.value) error.value = t(errorMessage(reason));
  } finally {
    busy.value = false;
  }
}

function accept() {
  if (!proposal.value) return;
  emit("accept", proposal.value.expression);
  open.value = false;
  description.value = "";
}
</script>

<template>
  <v-dialog v-model="open" max-width="520" scrollable :aria-labelledby="titleId" @after-enter="input?.focus()">
    <template #activator="{ props: activator }">
      <v-btn
        v-bind="activator"
        variant="tonal"
        size="small"
        prepend-icon="mdi-chat-outline"
        :aria-label="t('Describe schedule in words: {target}', { target })"
        :disabled="busy && !open"
        @mousedown.stop
        @click.stop
      >
        {{ t("In words") }}
      </v-btn>
    </template>
    <v-card>
      <v-card-title :id="titleId" class="text-wrap">{{ target }}</v-card-title>
      <v-card-text class="cron-assistant">
        <v-text-field
          ref="input"
          v-model="description"
          :label="t('When should it run?')"
          :placeholder="t('Every two hours, or at 04:00')"
          :readonly="busy"
          maxlength="300"
          hide-details
          @keydown.enter.prevent="suggest"
        />
        <v-btn
          variant="tonal"
          color="primary"
          :loading="busy"
          :disabled="!description.trim()"
          @click="suggest"
        >
          {{ t("Convert to cron") }}
        </v-btn>
        <v-alert v-if="error" type="error" variant="tonal" density="compact" role="alert">
          {{ error }}
        </v-alert>
        <section v-if="proposal" aria-live="polite">
          <code class="cron-assistant__expression">{{ proposal.expression }}</code>
          <p class="mt-3">{{ t("Next runs ({zone}):", { zone: timezone }) }}</p>
          <ul class="ps-5">
            <li v-for="run in proposal.next_runs" :key="run">{{ formatServiceTime(run, timezone) }}</li>
          </ul>
          <p class="muted small-note mt-3">{{ t("Nothing is saved until you save the configuration.") }}</p>
        </section>
      </v-card-text>
      <v-card-actions class="flex-wrap">
        <v-spacer />
        <v-btn @click="open = false">{{ t("Cancel") }}</v-btn>
        <v-btn :disabled="!proposal" color="primary" variant="flat" @click="accept">
          {{ t("Add to draft") }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.cron-assistant {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 16px;
}

.cron-assistant__expression {
  font-size: var(--text-md);
}
</style>
