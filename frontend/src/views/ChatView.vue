<script setup lang="ts">
import { computed } from "vue";
import PlaybackTarget from "../components/PlaybackTarget.vue";
import {
  ConfirmDialog,
  EmptyState,
  RowActionBtn,
  SectionHeader,
  StatusPill,
} from "../components/ui";
import { formatSeconds } from "../composables/formatters";
import { useAppState } from "../composables/useAppState";
import {
  answerRecordings,
  callResultSummary,
  playLinks,
  prettyResult,
} from "../composables/useChatState";
import { t, tn, tServer } from "../i18n";
import { toolJumpFor, type QueryJump } from "../queryJump";
import type { ChatMessage } from "../types";

const { core, chat, overview, planning, library, timers } = useAppState();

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
      .find((call) => call.name === "series_episodes");
    const handoff = episodes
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
    const canOpenJump =
      jump?.target !== "overview" || core.session.value?.role !== "user_ro";
    if (jump && canOpenJump) {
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
  if (!jump) return;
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
  if (!name) return;
  core.activeTab.value = "library";
  library.openSeriesEpisodes(name);
}

function openFilmDb(filters: Record<string, string> | null): void {
  if (!filters) return;
  core.openMovieDbWithFilters(filters);
}
</script>

<template>
  <div class="view-stack chat-view">
    <SectionHeader
      :title="t('Chat')"
      :eyebrow="t('Questions for the service')"
      :help-text="t('Questions about scheduled recordings, the library and the service itself. Every answer rests on one of the prepared queries; which one was used is noted below it. Every conversation is archived.')"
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
          :disabled="!chat.chatMessages.value.length"
          @click="chat.newChat()"
        >
          {{ t("New chat") }}
        </v-btn>
        <v-btn
          variant="outlined"
          size="small"
          rounded="pill"
          prepend-icon="mdi-history"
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
          :disabled="!chat.chatMessages.value.length"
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
          <ul>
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

          <p class="muted">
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
        v-if="!chat.chatMessages.value.length"
        icon="mdi-chat-question-outline"
        :message="t('Examples: “Which crime dramas get recorded next week?” · “Do we have Stralsund - Tote Träume?” · “When was the last plan?”')"
      />

      <div v-else class="chat-log-panel">
        <div v-for="(message, index) in chat.chatMessages.value" :key="index" class="chat-entry">
          <div :class="['chat-bubble', message.role === 'user' ? 'chat-user' : 'chat-assistant']">
            {{ message.content }}
          </div>

          <div
            v-if="message.role === 'assistant' && answerRecordings(message).length"
            class="chat-recordings"
          >
            <div
              v-for="recording in answerRecordings(message)"
              :key="recording.key"
              class="chat-recording"
            >
              <span class="chat-recording-title">
                <span v-if="recording.number !== null" class="chat-recording-number">
                  {{ recording.number }}
                </span>
                {{ recording.label }}
              </span>
              <RowActionBtn
                v-if="core.playUrl(recording)"
                tone="primary"
                icon="mdi-play"
                @click="core.play(recording)"
              >
                {{ t("Play") }}
              </RowActionBtn>
            </div>
          </div>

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
              {{ t("{model} on {url}", { model: message.served_by.model ?? "", url: message.served_by.base_url ?? "" }) }}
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

        <div v-if="chat.chatToolCalls.value.length" class="chat-tools">
          <span class="chat-tools-label">{{ t("Basis:") }}</span>
          <StatusPill
            v-for="call in chat.chatToolCalls.value"
            :key="call.name + JSON.stringify(call.arguments)"
            :tone="call.ok ? 'success' : 'error'"
            wrap
          >
            {{ call.name }}{{ Object.keys(call.arguments).length ? " · " + JSON.stringify(call.arguments) : "" }}
          </StatusPill>
        </div>

        <v-expansion-panels
          v-if="chat.chatToolCalls.value.some((call) => call.result)"
          variant="accordion"
          class="chat-tool-details"
        >
          <v-expansion-panel
            v-for="call in chat.chatToolCalls.value.filter((entry) => entry.result)"
            :key="'result-' + call.name + JSON.stringify(call.arguments)"
            :title="t('Result from {name} — {summary}', { name: call.name, summary: callResultSummary(call) })"
            elevation="0"
          >
            <v-expansion-panel-text>
              <div v-if="playLinks(call).length" class="chat-tools chat-play-links">
                <span class="chat-tools-label">{{ t("Play:") }}</span>
                <RowActionBtn
                  v-for="link in playLinks(call)"
                  :key="link.url"
                  :href="link.url"
                  tone="primary"
                  icon="mdi-play"
                >
                  {{ link.label }}<span v-if="link.platform"> · {{ link.platform }}</span>
                </RowActionBtn>
              </div>
              <pre class="error-trace">{{ prettyResult(call.result) }}</pre>
            </v-expansion-panel-text>
          </v-expansion-panel>
        </v-expansion-panels>


      </div>

      <v-alert v-if="chat.chatError.value" type="error" variant="tonal" density="compact">
        {{ tServer(chat.chatError.value) }}
      </v-alert>

      <v-card v-if="chat.chatOffer.value" variant="tonal" class="chat-offer">
        <v-card-text>
          <strong>{{ t("Data is out of date.") }}</strong>
          <span v-if="chat.chatOffer.value.freshness?.reasons?.length">
            {{ " " + chat.chatOffer.value.freshness.reasons.join("; ") }}.
          </span>
          {{ t("A reconciliation takes {duration}.", { duration: chat.chatOffer.value.estimate?.label || t("unknown") }) }}
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-btn color="primary" rounded="pill" :loading="chat.chatReconciling.value" @click="chat.startChatReconcile()">
            {{ t("Run full cycle") }}
          </v-btn>
          <v-btn variant="text" rounded="pill" @click="chat.chatOffer.value = null">{{ t("Not now") }}</v-btn>
        </v-card-actions>
      </v-card>

      <div class="chat-composer">
        <v-textarea
          v-model="chat.chatInput.value"
          :label="t('Question')"
          rows="2"
          auto-grow
          density="compact"
          hide-details
          class="chat-composer-input"
          @keydown.enter.exact.prevent="chat.sendChatMessage()"
        />
        <v-btn
          color="primary"
          rounded="pill"
          class="chat-send-btn"
          prepend-icon="mdi-send"
          :loading="chat.chatSending.value"
          :disabled="!chat.chatInput.value.trim()"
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
  min-height: 240px;
  max-height: clamp(380px, 65vh, 780px);
  overflow-y: auto;
  padding: 4px 6px 4px 0;
}

.chat-entry {
  display: flex;
  flex-direction: column;
  gap: 6px;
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

.chat-recordings {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 2px 0 4px 4px;
}

.chat-recording {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.chat-recording-number {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--text-secondary);
}

.chat-tools-label {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--text-muted);
}

.chat-play-links {
  margin-bottom: 8px;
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
