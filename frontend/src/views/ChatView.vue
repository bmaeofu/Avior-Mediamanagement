<script setup lang="ts">
import { computed, ref, watch } from "vue";
import ChatMarkdown from "../components/ChatMarkdown.vue";
import ChatResults from "../components/ChatResults.vue";
import PlaybackTarget from "../components/PlaybackTarget.vue";
import {
  ConfirmDialog,
  EmptyState,
  SectionHeader,
  StatusPill,
} from "../components/ui";
import { formatSeconds } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import {
  callResultSummary,
  parsedResult,
  prettyResult,
} from "../composables/useChatState";
import { t, tn, tServer } from "../i18n";
import { toolJumpFor, type QueryJump } from "../queryJump";
import type { ChatMessage } from "../types";

const { core, chat, overview, planning, library, timers } = useAppState();

watch(
  [() => core.session.value?.username, () => core.session.value?.role, core.activeTab],
  () => {
    if (core.activeTab.value === "chat") chat.ensureChatLoaded();
  },
  { immediate: true },
);

const logPanel = ref<HTMLElement>();
let followAnswer = true;
function trackScroll(): void {
  const panel = logPanel.value;
  if (panel) followAnswer = panel.scrollHeight - panel.clientHeight - panel.scrollTop < 48;
}

watch([chat.chatQuestion, chat.chatPreview, chat.chatMessages, chat.chatToolCalls], ([question], [before]) => {
  if (question && question !== before) followAnswer = true;
  const panel = logPanel.value;
  if (followAnswer && panel) panel.scrollTop = panel.scrollHeight;
}, { flush: "post" });

const traces = computed(() => chat.chatToolCalls.value.filter(call => call.name !== "ask_clarification").map(call => {
  const data = parsedResult(call);
  const warnings = Array.isArray(data?.warnings)
    ? data.warnings.filter((item): item is string => typeof item === "string")
    : [];
  if (data?.total_exact === false && !warnings.length) warnings.push(t("Results may be incomplete."));
  return { call, warnings, summary: callResultSummary(call, data) };
}));

function canOpenJump(jump: QueryJump): boolean {
  if (jump.target === "overview" && core.session.value?.role === "user_ro") return false;
  const target = jump.target === "series" ? "library" : jump.target === "planning" ? "decisions" : jump.target;
  return core.visibleTabs.value.some(tab => tab.value === target);
}

function composerEnter(event: KeyboardEvent): void {
  if (event.isComposing || chat.chatSending.value || chat.chatBusy.value) return;
  event.preventDefault();
  void chat.sendChatMessage();
}

interface MessageActions {
  label: string;
  hint: string;
  jump: QueryJump | null;
  handoff: string | null;
  filmDb: Record<string, string> | null;
  filmDbLabel: string;
}

// Every answer keeps its own jump: the tool calls of one turn are not visible
// under the next one, and an answer about a series must stay openable after the
// operator asks something else. The buttons sit under their own answer.
const messageActions = computed<MessageActions[]>(() =>
  chat.chatMessages.value.map((message: ChatMessage) => {
    const empty: MessageActions = {
      label: "",
      hint: "",
      jump: null,
      handoff: null,
      filmDb: null,
      filmDbLabel: "",
    };
    if (message.role !== "assistant") return empty;
    const calls = (message.tool_calls ?? []).filter((call) => call.ok);
    const queryCall = [...calls].reverse().find((call) => call.name === "query");
    const listCall =
      queryCall ??
      [...calls]
        .reverse()
        .find((call) =>
          ["library_search", "planned_recordings", "lookup", "mediathek_search"].includes(
            call.name,
          ),
        );
    const jump = listCall
      ? toolJumpFor(listCall, { channels: planning.decisionChannels.value })
      : null;
    const episodes = [...calls]
      .reverse()
      .find((call) => call.name === "series_episodes" && (!call.arguments.order || call.arguments.order === "inventory"));
    const handoff = episodes && core.visibleTabs.value.some(tab => tab.value === "library")
      ? String(episodes.arguments.name ?? "").trim() || null
      : null;
    const canOpenFilmDb = core.visibleTabs.value.some(
      (tab) => tab.value === "movie-db",
    );
    const filmCall = canOpenFilmDb
      ? [...calls].reverse().find((call) => call.name === "film_db_search")
      : undefined;
    let filmDb: Record<string, string> | null = null;
    if (filmCall) {
      const filters: Record<string, string> = {};
      for (const [key, value] of Object.entries(filmCall.arguments ?? {})) {
        if (key === "limit" || key === "offset" || value == null) continue;
        const text = String(value).trim();
        if (text) filters[key] = text;
      }
      if (Object.keys(filters).length) filmDb = filters;
    }
    let label = "";
    let hint = "";
    if (jump && canOpenJump(jump)) {
      if (jump.unsupported.length) {
        hint = t("Not filterable there: {fields}", {
          fields: jump.unsupported.join(", "),
        });
      } else {
        label =
          jump.target === "overview"
            ? t("Open in the overview")
            : jump.target === "library"
              ? t("Open in the Media Library")
              : jump.target === "series"
                ? t("Open in the series area")
                : jump.target === "timers"
                  ? t("Open in timers")
                  : jump.target === "mediathek"
                    ? t("Open in the Mediathek")
                    : t("Open in planning");
      }
    }
    return {
      label,
      hint,
      jump,
      handoff,
      filmDb,
      filmDbLabel: filmDb ? t("Open in the film database") : "",
    };
  }),
);

function openQueryJump(jump: QueryJump | null): void {
  if (!jump || !canOpenJump(jump)) return;
  if (jump.target === "overview") {
    core.activeTab.value = "overview";
    overview.openWithPreset(jump.preset);
    return;
  }
  if (jump.target === "library") {
    core.activeTab.value = "library";
    library.openLibraryWith(jump.preset);
    return;
  }
  if (jump.target === "series") {
    core.activeTab.value = "library";
    library.openSeriesWith(jump.preset);
    return;
  }
  if (jump.target === "timers") {
    core.activeTab.value = "timers";
    timers.openWithPreset(jump.preset);
    return;
  }
  if (jump.target === "mediathek") {
    core.openMediathekWithPreset(jump.preset);
    return;
  }
  core.activeTab.value = "decisions";
  planning.openWithPreset(jump.preset);
}

function openEpisodeHandoff(name: string | null): void {
  if (!name || !core.visibleTabs.value.some(tab => tab.value === "library")) return;
  core.activeTab.value = "library";
  library.openSeriesEpisodes(name);
}

function openFilmDb(filters: Record<string, string> | null): void {
  if (!filters || !core.visibleTabs.value.some(tab => tab.value === "movie-db")) return;
  core.openMovieDbWithFilters(filters);
}
</script>

<template>
  <div class="view-stack chat-view">
    <SectionHeader
      :title="t('Chat')"
      :help-text="core.session.value?.role === 'user_ro'
        ? t('Ask about scheduled recordings, the Mediathek or service status.')
        : t('Questions about scheduled recordings, the library and the service itself. Every answer rests on one of the prepared queries; which one was used is noted below it. Every conversation is archived.')"
    >
      <template #actions>
        <v-btn
          variant="outlined"
          size="small"
          rounded="pill"
          prepend-icon="mdi-help-circle-outline"
          @click="chat.chatHelp.value = true"
        >
          {{ t("How to ask") }}
        </v-btn>
        <v-btn
          variant="outlined"
          size="small"
          rounded="pill"
          prepend-icon="mdi-plus"
          :disabled="chat.chatBusy.value"
          @click="chat.newChat()"
        >
          {{ t("New chat") }}
        </v-btn>
        <v-btn
          variant="outlined"
          size="small"
          rounded="pill"
          prepend-icon="mdi-history"
          :disabled="chat.chatSending.value || chat.chatBusy.value"
          @click="chat.openChatPicker()"
        >
          {{ t("Continue chat") }}
        </v-btn>
        <v-btn
          variant="outlined"
          size="small"
          rounded="pill"
          color="error"
          prepend-icon="mdi-delete-outline"
          :disabled="!chat.chatId.value || chat.chatSending.value || chat.chatBusy.value"
          @click="chat.chatDeleteConfirm.value = true"
        >
          {{ t("Delete chat") }}
        </v-btn>
      </template>
    </SectionHeader>

    <v-dialog v-model="chat.chatPicker.value" max-width="640" scrollable>
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          <span>{{ t("Archived conversations") }}</span>
          <v-btn
            icon="mdi-close"
            variant="text"
            size="small"
            :aria-label="t('Close')"
            @click="chat.chatPicker.value = false"
          />
        </v-card-title>
        <v-card-text class="dialog-body">
          <EmptyState
            v-if="chat.chatPickerLoading.value && !chat.chatArchive.value.length"
            :message="t('Loading…')"
            icon="mdi-progress-clock"
          />
          <EmptyState
            v-else-if="!chat.chatArchive.value.length"
            :message="t('No conversation archived yet.')"
            icon="mdi-chat-outline"
          />
          <v-list v-else density="compact" class="chat-archive">
            <v-list-item
              v-for="entry in chat.chatArchive.value"
              :key="entry.chat_id"
              :title="entry.title"
              :subtitle="`${core.formatDate(entry.updated_at)} · ${tn(entry.messages, '{count} message', '{count} messages')}`"
              :active="entry.chat_id === chat.chatId.value"
              @click="chat.continueArchivedChat(entry.chat_id)"
            >
              <template #append>
                <v-icon icon="mdi-chevron-right" size="small" />
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-spacer />
          <v-btn variant="text" rounded="pill" @click="chat.chatPicker.value = false">{{ t("Close") }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <ConfirmDialog
      v-model="chat.chatDeleteConfirm.value"
      :title="t('Delete this conversation?')"
      :message="t('The archived thread is removed from the service. Other conversations stay.')"
      confirm-color="error"
      :confirm-label="t('Delete')"
      @confirm="chat.deleteCurrentChat()"
    />

    <v-dialog v-model="chat.chatHelp.value" max-width="760" scrollable>
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          <span>{{ t("How to ask") }}</span>
          <v-btn
            icon="mdi-close"
            variant="text"
            size="small"
            :aria-label="t('Close')"
            @click="chat.chatHelp.value = false"
          />
        </v-card-title>
        <v-card-text class="dialog-body chat-help">
          <p>
            {{
              t(
                "Ask in your own words, one question per turn. The answer is built from this service's data: it names the query it used and never invents a title, a date or a number.",
              )
            }}
          </p>

          <h4>{{ t("What it answers") }}</h4>
          <p v-if="core.session.value?.role === 'user_ro'">
            {{ t("Ask about scheduled recordings, the Mediathek or service status.") }}
          </p>
          <ul v-else>
            <li>
              {{
                t(
                  "Recordings: whether a work is in the library, which episodes exist, genre, resolution and your own marks.",
                )
              }}
            </li>
            <li>
              {{
                t(
                  "Timer plan: what gets recorded next, why an airing was not planned, how the last cycle went.",
                )
              }}
            </li>
            <li>
              {{ t("EPG: when something airs and whether the rules include or exclude it.") }}
            </li>
            <li>
              {{
                t(
                  "Recommendations: films above an IMDb rating, without the ones you marked seen, wanted or not interesting.",
                )
              }}
            </li>
          </ul>

          <h4>{{ t("What it does not do") }}</h4>
          <ul>
            <li>{{ t("General knowledge or the web - only what this service stored.") }}</li>
            <li>
              {{
                t(
                  "A rating it does not have: it says the value is missing instead of guessing one.",
                )
              }}
            </li>
            <li>
              {{
                t(
                  "Change timers on its own - a full cycle is only offered, never run silently.",
                )
              }}
            </li>
          </ul>

          <h4>{{ t("Examples") }}</h4>
          <p class="muted">{{ t("Click an example to put it into the question field.") }}</p>
          <div class="chat-help-examples">
            <v-btn
              v-for="example in chat.chatExamples.value"
              :key="example"
              size="small"
              variant="tonal"
              rounded="pill"
              class="chat-example"
              @click="chat.useChatExample(example)"
            >
              {{ example }}
            </v-btn>
          </div>

          <p v-if="core.session.value?.role === 'admin'" class="muted">
            {{
              t(
                "If the data is old, the answer says so and offers a full cycle; nothing is written to the timers without that confirmation.",
              )
            }}
          </p>
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-spacer />
          <v-btn color="primary" rounded="pill" @click="chat.chatHelp.value = false">{{ t("Close") }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-card class="content-card chat-card">
      <div v-if="core.playTargetNames.value.length > 1" class="chat-target">
        <PlaybackTarget
          v-model="core.playbackTarget.value"
          :targets="core.playTargetNames.value"
        />
      </div>

      <EmptyState
        v-if="!chat.chatMessages.value.length && !chat.chatQuestion.value"
        icon="mdi-chat-question-outline"
        :message="chat.chatExamples.value.join(' · ')"
      />

      <div v-else ref="logPanel" class="chat-log-panel" @scroll.passive="trackScroll">
        <div v-for="(message, index) in chat.chatMessages.value" :key="`${chat.chatId.value}:${index}`" class="chat-entry">
          <div :class="['chat-bubble', message.role === 'user' ? 'chat-user' : 'chat-assistant']">
            <ChatMarkdown v-if="message.role === 'assistant'" :text="message.content" />
            <template v-else>{{ message.content }}</template>
          </div>

          <div
            v-if="index === chat.chatMessages.value.length - 1 && chat.chatChoices.value.length"
            class="chat-choices"
            role="group"
            :aria-label="message.content"
          >
            <v-btn
              v-for="option in chat.chatChoices.value"
              :key="option"
              variant="outlined"
              color="primary"
              rounded="pill"
              size="small"
              :disabled="chat.chatSending.value || chat.chatBusy.value"
              @click="chat.chooseAnswer(option)"
            >{{ option }}</v-btn>
          </div>

          <ChatResults
            v-if="message.role === 'assistant'"
            :message="message"
            :message-index="index"
            :chat-id="chat.chatId.value"
          />

          <div
            v-if="
              message.role === 'assistant' &&
              (messageActions[index].label ||
                messageActions[index].hint ||
                messageActions[index].handoff ||
                messageActions[index].filmDb)
            "
            class="chat-tools chat-jump"
          >
            <v-btn
              v-if="messageActions[index].label"
              size="small"
              variant="outlined"
              rounded="pill"
              prepend-icon="mdi-table-large"
              @click="openQueryJump(messageActions[index].jump)"
            >
              {{ messageActions[index].label }}
            </v-btn>
            <span v-else-if="messageActions[index].hint" class="chat-tools-label">
              {{ messageActions[index].hint }}
            </span>
            <v-btn
              v-if="messageActions[index].handoff"
              size="small"
              variant="outlined"
              rounded="pill"
              prepend-icon="mdi-television-classic"
              @click="openEpisodeHandoff(messageActions[index].handoff)"
            >
              {{ t("Show episodes") }}
            </v-btn>
            <v-btn
              v-if="messageActions[index].filmDb"
              size="small"
              variant="outlined"
              rounded="pill"
              prepend-icon="mdi-movie-open-star-outline"
              @click="openFilmDb(messageActions[index].filmDb)"
            >
              {{ messageActions[index].filmDbLabel }}
            </v-btn>
          </div>

          <div v-if="message.served_by?.model || message.took_seconds" class="chat-served-by">
            <span v-if="message.served_by?.model">
              {{ message.served_by.api === "direct"
                ? t("Direct answer without a model")
                : t("{model} on {url}", { model: message.served_by.model ?? "", url: message.served_by.base_url ?? "" }) }}
            </span>
            <span v-if="message.took_seconds">
              {{ message.served_by?.model ? " · " : "" }}{{ formatSeconds(message.took_seconds) }}
            </span>
          </div>

          <div
            v-for="entry in message.skipped ?? []"
            :key="`${entry.model ?? ''}-${entry.reason ?? ''}`"
            class="chat-skipped"
          >
            {{
              t("Not used: {model} ({reason})", {
                model: entry.model || entry.base_url || "",
                reason: entry.reason || "",
              })
            }}
          </div>
        </div>

        <div v-if="chat.chatQuestion.value" class="chat-bubble chat-user">{{ chat.chatQuestion.value }}</div>
        <ChatResults
          v-if="chat.chatSending.value && chat.chatToolCalls.value.length"
          :message="{ role: 'assistant', content: '', tool_calls: chat.chatToolCalls.value }"
          :message-index="chat.chatMessages.value.length + 1"
          :chat-id="null"
        />
        <div v-if="chat.chatPreview.value" class="chat-bubble chat-assistant">{{ chat.chatPreview.value }}</div>

        <div v-if="traces.length" class="chat-tools">
          <span class="chat-tools-label">{{ t("Basis:") }}</span>
          <template v-for="({ call, warnings, summary }, index) in traces" :key="index">
            <StatusPill :tone="call.ok ? 'success' : 'error'" wrap>
              {{ call.name }} · {{ call.ok ? summary : t("Query failed") }}
            </StatusPill>
            <span v-for="warning in warnings" :key="warning" class="chat-warning">{{ tServer(warning) }}</span>
          </template>
        </div>

        <v-expansion-panels
          v-if="!chat.chatSending.value && traces.some(entry => entry.call.result)"
          variant="accordion"
          class="chat-tool-details"
        >
          <v-expansion-panel
            v-for="({ call, summary }, index) in traces.filter(entry => entry.call.result)"
            :key="index"
            :title="t('Result from {name} — {summary}', { name: call.name, summary })"
            elevation="0"
          >
            <v-expansion-panel-text>
              <pre class="error-trace">{{ JSON.stringify(call.arguments, null, 2) }}</pre>
              <pre class="error-trace">{{ prettyResult(call.result) }}</pre>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>
      </div>

      <div v-if="chat.chatSending.value" role="status" class="chat-status">
        <v-progress-circular indeterminate size="16" width="2" />
        {{ chat.chatProgress.value }}
      </div>
      <div v-if="chat.chatNotice.value" role="status" class="chat-status">
        {{ chat.chatNotice.value }}
      </div>
      <v-alert v-if="chat.chatError.value" type="error" variant="tonal" density="compact">
        {{ tServer(chat.chatError.value) }}
      </v-alert>
      <v-btn
        v-if="chat.chatQuestion.value && !chat.chatSending.value"
        :disabled="chat.chatBusy.value"
        variant="outlined"
        rounded="pill"
        size="small"
        prepend-icon="mdi-refresh"
        @click="chat.retryChat()"
      >
        {{ t("Retry question") }}
      </v-btn>

      <template v-if="chat.canInclude.value">
        <div v-for="proposal in chat.chatIncludes.value" :key="proposal.key" class="chat-include">
          <strong>{{ proposal.label }}</strong>
          <v-btn
            rounded="pill"
            color="primary"
            size="small"
            :loading="chat.chatIncluding.value === proposal.key"
            :disabled="chat.chatBusy.value"
            @click="chat.confirmInclude(proposal.key)"
          >
            {{ t("Include in next cycle") }}
          </v-btn>
        </div>
      </template>

      <v-card v-if="core.session.value?.role === 'admin' && chat.chatOffer.value" variant="tonal" class="chat-offer">
        <v-card-text>
          <strong>{{ t("Data is out of date.") }}</strong>
          <span v-if="chat.chatOffer.value.freshness?.reasons?.length">
            {{ " " + chat.chatOffer.value.freshness.reasons.join("; ") }}.
          </span>
          {{ t("A reconciliation takes {duration}.", { duration: chat.chatOffer.value.estimate?.label || t("unknown") }) }}
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-btn color="primary" rounded="pill" :disabled="chat.chatBusy.value" :loading="chat.chatReconciling.value" @click="chat.startChatReconcile()">
            {{ t("Run full cycle") }}
          </v-btn>
          <v-btn variant="text" rounded="pill" :disabled="chat.chatBusy.value" @click="chat.chatOffer.value = null">{{ t("Not now") }}</v-btn>
        </v-card-actions>
      </v-card>

      <div class="chat-composer">
        <v-textarea
          v-model="chat.chatInput.value"
          :label="t('Question')"
          rows="2"
          max-rows="5"
          auto-grow
          density="compact"
          hide-details
          class="chat-composer-input"
          @keydown.enter.exact="composerEnter"
        />
        <v-btn
          v-if="chat.chatSending.value"
          rounded="pill"
          variant="outlined"
          class="chat-send-btn"
          prepend-icon="mdi-stop"
          @click="chat.cancelChat()"
        >
          {{ t("Stop answer") }}
        </v-btn>
        <v-btn
          v-else
          color="primary"
          rounded="pill"
          class="chat-send-btn"
          prepend-icon="mdi-send"
          :disabled="!chat.chatInput.value.trim() || chat.chatBusy.value"
          @click="chat.sendChatMessage()"
        >
          {{ t("Send") }}
        </v-btn>
      </div>
    </v-card>
  </div>
</template>

<style scoped>
.chat-card {
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
}

.chat-log-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: min(220px, 36dvh);
  max-height: min(58dvh, 780px);
  overflow-y: auto;
  padding: 4px 6px 4px 0;
}

.chat-log-panel > * {
  flex-shrink: 0;
  min-width: 0;
}

.chat-entry {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.chat-choices {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.chat-choices .v-btn {
  max-width: 100%;
  height: auto;
  min-height: 36px;
  padding-block: 6px;
}

.chat-choices :deep(.v-btn__content) {
  white-space: normal;
  overflow-wrap: anywhere;
  min-width: 0;
}

.chat-bubble {
  max-width: min(78%, 760px);
  padding: 11px 16px;
  font-size: var(--text-base);
  line-height: 1.52;
  white-space: pre-wrap;
  overflow-wrap: break-word;
  color: var(--text-primary);
}

.chat-user {
  align-self: flex-end;
  background: var(--accent-soft);
  border: 1px solid var(--accent-border);
  border-radius: 16px 16px 4px 16px;
}

.chat-assistant {
  align-self: flex-start;
  background: var(--bg-sidebar);
  border: 1px solid var(--border-subtle);
  border-radius: 16px 16px 16px 4px;
}

.chat-served-by {
  font-size: var(--text-xs);
  color: var(--text-muted);
  margin: 0 0 2px 4px;
  line-height: 1.4;
}

.chat-skipped {
  font-size: var(--text-xs);
  color: var(--text-muted);
  margin: 0 0 2px 4px;
  line-height: 1.4;
  opacity: 0.85;
}

.chat-status,
.chat-include,
.chat-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  overflow-wrap: anywhere;
}

.chat-status,
.chat-warning {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.chat-include {
  justify-content: space-between;
  padding-block: 8px;
}

.chat-tools-label {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--text-muted);
}

.chat-composer {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  padding-top: 14px;
  border-top: 1px solid var(--border-subtle);
}

.chat-composer-input {
  flex: 1 1 auto;
  min-width: 0;
}

.chat-send-btn {
  flex: 0 0 auto;
  min-height: 40px;
  padding-inline: 18px;
}

.dialog-shell {
  border: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}

.dialog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 24px;
  border-bottom: 1px solid var(--border-subtle);
}

.dialog-body {
  padding: 18px 24px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

.chat-help {
  font-size: var(--text-base);
  line-height: 1.5;
}

.chat-help h4 {
  margin: 14px 0 4px;
  font-size: var(--text-sm);
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--text-secondary);
}

.chat-help ul {
  margin: 0 0 6px 18px;
  padding: 0;
}

.chat-help li {
  margin: 3px 0;
}

.chat-help-examples {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 8px 0 12px;
}

.chat-example {
  height: auto !important;
  min-height: 32px;
  padding-top: 6px;
  padding-bottom: 6px;
  text-transform: none;
  letter-spacing: normal;
  white-space: normal;
  text-align: left;
}

.chat-example :deep(.v-btn__content) {
  white-space: normal;
  text-align: left;
  line-height: 1.35;
}

@media (max-width: 720px) {
  .chat-bubble {
    max-width: 94%;
  }

  .chat-composer {
    flex-direction: column;
    align-items: stretch;
  }

  .chat-send-btn {
    align-self: flex-end;
  }
}
</style>
