<script setup lang="ts">
/// The account list, for an administrator only. A new account starts with a
/// password the administrator types; the account has to replace it at the first
/// sign-in, so the administrator never knows a password that stays valid.
import { computed, inject, onMounted, ref } from "vue";

import {
  createUser,
  deleteUser,
  fetchPasswordPolicy,
  listUsers,
  passwordProblems,
  resetPassword,
  roleLabel,
  savePasswordPolicy,
  setRole,
  setPlayMode,
  setPlayWindow,
  type PasswordPolicy,
  type PlayMode,
  type Role,
  type SessionUser,
} from "../auth";
import { APP_STATE_KEY } from "../composables/useAppState";
import { t, tServer } from "../i18n";
import { playWindowBounds } from "../playWindow";
import {
  ConfirmDialog,
  DataTable,
  RowActionBtn,
  SectionHeader,
  StatusPill,
  type DataTableColumn,
  type StatusTone,
} from "./ui";

const props = defineProps<{ self?: string }>();
const appState = inject(APP_STATE_KEY, null);
const currentUsername = computed(
  () => props.self ?? appState?.core.session.value?.username ?? "",
);

const users = ref<SessionUser[]>([]);
const error = ref("");
const notice = ref("");
const busy = ref(false);

const username = ref("");
const role = ref<Role>("user_ro");
const password = ref("");
const resetTarget = ref<string | null>(null);
const resetValue = ref("");
const pendingDelete = ref<string | null>(null);
const policy = ref<PasswordPolicy>({
  min_length: 8,
  require_letter: true,
  require_digit: false,
  require_symbol: false,
  allowed_symbols: "+-*/",
  max_age_days: 0,
});
const policySaving = ref(false);
const policyNotice = ref("");
const neverExpires = ref(true);
const playWindowDrafts = ref<Record<string, { start: string; end: string }>>({});

const roles = computed(() =>
  (["admin", "user_ti", "user_ro"] as Role[]).map((value) => ({
    title: t(roleLabel(value)),
    value,
  })),
);

const playModes = computed(() => [
  { title: "SMB", value: "smb" },
  { title: t("HTTP stream"), value: "http" },
] as const);

function roleTone(value: Role): StatusTone {
  if (value === "admin") return "primary";
  if (value === "user_ti") return "info";
  return "neutral";
}

const accountColumns = computed<DataTableColumn<SessionUser>[]>(() => [
  {
    key: "username",
    label: t("Username"),
    nowrap: true,
    sortBy: (user) => user.username,
  },
  {
    key: "role",
    label: t("Role"),
    minWidth: "180px",
    sortBy: (user) => t(roleLabel(user.role)),
  },
  {
    key: "must_change_password",
    label: t("Initial password pending"),
    nowrap: true,
    sortBy: (user) => (user.must_change_password ? 1 : 0),
  },
  {
    key: "password_expires_in_days",
    label: t("Password expires"),
    numeric: true,
    nowrap: true,
    sortBy: (user) => user.password_expires_in_days ?? null,
  },
  {
    key: "play_mode",
    label: t("Playback mode"),
    minWidth: "160px",
    sortBy: (user) => user.play_mode ?? "smb",
  },
  {
    key: "play_window",
    label: t("Play window"),
    maxWidth: "none",
    sortBy: (user) => user.play_window_start ?? null,
  },
]);

async function load(): Promise<void> {
  error.value = "";
  busy.value = true;
  try {
    users.value = await listUsers();
    playWindowDrafts.value = Object.fromEntries(
      users.value.map((user) => [
        user.username,
        playWindowBounds(user.play_window_start, user.play_window_end),
      ]),
    );
    policy.value = await fetchPasswordPolicy();
    neverExpires.value = policy.value.max_age_days <= 0;
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

function savePlayWindow(user: SessionUser): void {
  const draft = playWindowDrafts.value[user.username];
  if (!draft) return;
  void savePlayback(
    () => setPlayWindow(user.username, draft.start, draft.end),
    t("Play window saved for {name}.", { name: user.username }),
  );
}

function savePlayMode(user: SessionUser, mode: PlayMode): void {
  if (mode === (user.play_mode ?? "smb")) return;
  void savePlayback(
    () => setPlayMode(user.username, mode),
    t("Playback mode saved for {name}.", { name: user.username }),
  );
}

async function savePlayback(save: () => Promise<SessionUser>, message: string): Promise<void> {
  error.value = "";
  notice.value = "";
  busy.value = true;
  try {
    const updated = await save();
    const row = users.value.find((entry) => entry.username === updated.username);
    if (row) Object.assign(row, updated);
    if (updated.username === currentUsername.value) {
      await appState?.core.initSession();
    }
    notice.value = message;
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

const policyHints = computed(() => {
  const hints = [t("at least {n} characters", { n: policy.value.min_length })];
  if (policy.value.require_letter) hints.push(t("a letter"));
  if (policy.value.require_digit) hints.push(t("a digit"));
  if (policy.value.require_symbol) {
    hints.push(t("one of these symbols: {symbols}", { symbols: policy.value.allowed_symbols }));
  }
  return hints;
});

function describeProblems(value: string): string {
  return passwordProblems(value, policy.value)
    .map((problem) => {
      switch (problem.kind) {
        case "length":
          return t("at least {n} characters", { n: problem.min });
        case "letter":
          return t("a letter");
        case "digit":
          return t("a digit");
        default:
          return t("one of these symbols: {symbols}", { symbols: problem.symbols });
      }
    })
    .join(", ");
}

async function savePolicy(): Promise<void> {
  policyNotice.value = "";
  error.value = "";
  policySaving.value = true;
  try {
    policy.value = await savePasswordPolicy({
      ...policy.value,
      max_age_days: neverExpires.value ? 0 : Math.max(1, Number(policy.value.max_age_days) || 1),
    });
    policyNotice.value = t("The rules apply to the next password that is set.");
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    policySaving.value = false;
  }
}

function expiryLabel(user: SessionUser): string {
  if (user.password_expires_in_days === null || user.password_expires_in_days === undefined) {
    return t("never");
  }
  return t("in {n} days", { n: user.password_expires_in_days });
}

function validatePassword(value: string): string {
  const missing = describeProblems(value);
  return missing ? t("The password needs {rules}.", { rules: missing }) : "";
}

async function submitCreate(): Promise<void> {
  error.value = "";
  notice.value = "";
  if (username.value.trim().length < 3) {
    error.value = t("The username needs at least three characters.");
    return;
  }
  const problem = validatePassword(password.value);
  if (problem) {
    error.value = problem;
    return;
  }
  busy.value = true;
  try {
    await createUser(username.value.trim(), role.value, password.value);
    notice.value = t("Account {name} created. It must replace the initial password at the first sign-in.", {
      name: username.value.trim(),
    });
    username.value = "";
    password.value = "";
    await load();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

async function submitReset(): Promise<void> {
  if (!resetTarget.value) return;
  error.value = "";
  notice.value = "";
  const problem = validatePassword(resetValue.value);
  if (problem) {
    error.value = problem;
    return;
  }
  busy.value = true;
  try {
    await resetPassword(resetTarget.value, resetValue.value);
    notice.value = t("{name} must set a new password at the next sign-in.", {
      name: resetTarget.value,
    });
    resetTarget.value = null;
    resetValue.value = "";
    await load();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

async function changeRole(user: SessionUser, nextRole: Role): Promise<void> {
  if (nextRole === user.role) return;
  error.value = "";
  notice.value = "";
  try {
    await setRole(user.username, nextRole);
    notice.value = t("{name} is now {role}.", { name: user.username, role: t(roleLabel(nextRole)) });
    await load();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
    await load();
  }
}

async function confirmDelete(): Promise<void> {
  if (!pendingDelete.value) return;
  error.value = "";
  notice.value = "";
  busy.value = true;
  try {
    await deleteUser(pendingDelete.value);
    notice.value = t("Account {name} deleted.", { name: pendingDelete.value });
    pendingDelete.value = null;
    await load();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="view-stack user-admin">
    <SectionHeader :title="t('Accounts')">
      <template #actions>
        <v-btn variant="text" size="small" rounded="pill" prepend-icon="mdi-refresh" :loading="busy" @click="load">
          {{ t("Reload") }}
        </v-btn>
      </template>
    </SectionHeader>

    <div v-if="error || notice" class="alert-row">
      <v-alert v-if="error" type="error" variant="tonal" density="compact">{{ tServer(error) }}</v-alert>
      <v-alert v-if="notice" type="success" variant="tonal" density="compact">{{ notice }}</v-alert>
    </div>

    <v-card class="content-card table-card">
      <div class="table-card-header">
        <div class="table-card-title">
          <h3>{{ t("Entries") }}</h3>
          <StatusPill tone="neutral">{{ t("{count} entries", { count: users.length }) }}</StatusPill>
        </div>
      </div>

      <DataTable
        :rows="users"
        :columns="accountColumns"
        row-key="username"
        initial-sort-key="username"
        :loading="busy"
        has-actions
        :empty-text="t('No entries.')"
      >
        <template #cell-username="{ row }">
          <span class="user-name-cell">
            <strong>{{ row.username }}</strong>
            <StatusPill v-if="row.username === currentUsername" tone="info">
              {{ t("you") }}
            </StatusPill>
          </span>
        </template>

        <template #cell-role="{ row }">
          <v-select
            :model-value="row.role"
            :items="roles"
            density="compact"
            hide-details
            variant="plain"
            class="role-select"
            :aria-label="t('Role')"
            @update:model-value="(value) => value && changeRole(row, value as Role)"
          >
            <template #selection="{ item }">
              <StatusPill :tone="roleTone(row.role)">{{ item.title }}</StatusPill>
            </template>
          </v-select>
        </template>

        <template #cell-must_change_password="{ row }">
          <StatusPill :tone="row.must_change_password ? 'warning' : 'success'">
            {{ row.must_change_password ? t("yes") : t("no") }}
          </StatusPill>
        </template>

        <template #cell-password_expires_in_days="{ row }">
          {{ expiryLabel(row) }}
        </template>

        <template #cell-play_mode="{ row }">
          <v-select
            :model-value="row.play_mode ?? 'smb'"
            :items="playModes"
            :disabled="busy"
            density="compact"
            hide-details
            variant="plain"
            :aria-label="t('Playback mode for {name}', { name: row.username })"
            @update:model-value="(value) => value && savePlayMode(row, value)"
          />
        </template>

        <template #cell-play_window="{ row }">
          <span class="play-window-cell">
            <input
              v-if="playWindowDrafts[row.username]"
              v-model="playWindowDrafts[row.username].start"
              type="time"
              :aria-label="t('Play window start')"
            />
            <span aria-hidden="true">–</span>
            <input
              v-if="playWindowDrafts[row.username]"
              v-model="playWindowDrafts[row.username].end"
              type="time"
              :aria-label="t('Play window end')"
            />
            <RowActionBtn icon="mdi-content-save-outline" :disabled="busy" :title="t('Save')" @click="savePlayWindow(row)">
              {{ t("Save") }}
            </RowActionBtn>
          </span>
        </template>

        <template #actions="{ row }">
          <RowActionBtn
            icon="mdi-key-variant"
            :disabled="row.source === 'oidc'"
            :title="row.source === 'oidc' ? t('The identity provider manages this account') : t('Reset password')"
            @click="resetTarget = row.username"
          >
            {{ t("Reset password") }}
          </RowActionBtn>
          <RowActionBtn
            tone="error"
            icon="mdi-delete-outline"
            :disabled="row.username === currentUsername"
            :title="row.username === currentUsername ? t('The own account cannot be deleted') : t('Delete')"
            @click="pendingDelete = row.username"
          >
            {{ t("Delete") }}
          </RowActionBtn>
        </template>
      </DataTable>
    </v-card>

    <v-card class="content-card">
      <div class="card-heading">
        <h3>{{ t("Password rules") }}</h3>
        <v-btn color="primary" variant="tonal" size="small" rounded="pill" :loading="policySaving" @click="savePolicy">
          {{ t("Save") }}
        </v-btn>
      </div>
      <v-alert v-if="policyNotice" type="success" variant="tonal" density="compact" class="policy-alert">
        {{ policyNotice }}
      </v-alert>
      <div class="policy-grid">
        <v-text-field
          v-model.number="policy.min_length"
          type="number"
          min="8"
          max="128"
          :label="t('Minimum length')"
          density="compact"
          hide-details
        />
        <v-text-field
          v-model="policy.allowed_symbols"
          :label="t('Allowed special characters')"
          density="compact"
          hide-details
          :disabled="!policy.require_symbol"
        />
        <v-text-field
          v-model.number="policy.max_age_days"
          type="number"
          min="1"
          max="3650"
          :label="t('Valid for days')"
          density="compact"
          hide-details
          :disabled="neverExpires"
        />
      </div>
      <div class="policy-toggles">
        <v-checkbox v-model="policy.require_letter" :label="t('A letter')" density="compact" hide-details />
        <v-checkbox v-model="policy.require_digit" :label="t('A digit')" density="compact" hide-details />
        <v-checkbox v-model="policy.require_symbol" :label="t('A special character')" density="compact" hide-details />
        <v-checkbox v-model="neverExpires" :label="t('Never expires')" density="compact" hide-details />
      </div>
      <p class="filter-note muted small-note">
        {{ t("Changes apply to the next password that is set. The rules live in the configuration file and are edited only here.") }}
      </p>
    </v-card>

    <v-card class="content-card">
      <div class="card-heading">
        <h3>{{ t("New account") }}</h3>
      </div>
      <div class="create-grid">
        <v-text-field v-model="username" :label="t('Username')" density="compact" hide-details />
        <v-select v-model="role" :items="roles" :label="t('Role')" density="compact" hide-details />
        <v-text-field
          v-model="password"
          type="password"
          :label="t('Initial password')"
          autocomplete="new-password"
          density="compact"
          hide-details
        />
        <v-btn color="primary" rounded="pill" class="create-btn" :loading="busy" @click="submitCreate">
          {{ t("Create account") }}
        </v-btn>
      </div>
      <div class="create-notes">
        <p class="muted small-note">
          {{ t("The account has to replace this password at the first sign-in.") }}
        </p>
        <p class="muted small-note">{{ t("The password needs") }}: {{ policyHints.join(" · ") }}</p>
        <p v-if="password" class="muted small-note" :class="{ 'error-text': describeProblems(password) }">
          <template v-if="describeProblems(password)">{{ t("Missing: {rules}", { rules: describeProblems(password) }) }}</template>
          <template v-else>{{ t("All rules are met.") }}</template>
        </p>
      </div>
    </v-card>

    <v-dialog
      :model-value="resetTarget !== null"
      max-width="460"
      scrollable
      @update:model-value="(open) => { if (!open) resetTarget = null; }"
    >
      <v-card class="dialog-shell">
        <v-card-title class="dialog-header">
          <span>{{ t("Reset the password of {name}", { name: resetTarget ?? "" }) }}</span>
          <v-btn
            icon="mdi-close"
            variant="text"
            size="small"
            :aria-label="t('Close')"
            @click="resetTarget = null"
          />
        </v-card-title>
        <v-card-text class="dialog-body">
          <v-text-field
            v-model="resetValue"
            type="password"
            :label="t('New initial password')"
            autocomplete="new-password"
            density="compact"
            hide-details
          />
        </v-card-text>
        <v-card-actions class="dialog-footer">
          <v-spacer />
          <v-btn variant="text" rounded="pill" @click="resetTarget = null">{{ t("Cancel") }}</v-btn>
          <v-btn color="primary" variant="flat" rounded="pill" :loading="busy" @click="submitReset">
            {{ t("Save") }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <ConfirmDialog
      :model-value="pendingDelete !== null"
      :title="t('Delete the account {name}?', { name: pendingDelete ?? '' })"
      :message="t('The account loses access immediately.')"
      confirm-color="error"
      :confirm-label="t('Delete')"
      :loading="busy"
      :max-width="440"
      @update:model-value="(open) => { if (!open) pendingDelete = null; }"
      @confirm="confirmDelete"
      @cancel="pendingDelete = null"
    />
  </div>
</template>

<style scoped>
.table-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.user-name-cell {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.role-select {
  max-width: 190px;
}

.role-select :deep(.v-field__input) {
  padding-top: 0;
  padding-bottom: 0;
  min-height: 28px;
  align-items: center;
}

.play-window-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.play-window-cell input[type="time"] {
  width: 104px;
}

@media (max-width: 640px) {
  .role-select :deep(.v-field__input),
  .play-window-cell input[type="time"] {
    min-height: 44px;
  }
}

.policy-alert {
  margin-bottom: 14px;
}

.policy-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(170px, 1fr));
  gap: 14px 16px;
  margin-bottom: 12px;
}

.policy-toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 20px;
  align-items: center;
  margin-bottom: 10px;
}

.create-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(170px, 1fr)) auto;
  gap: 14px 16px;
  align-items: center;
  margin-bottom: 12px;
}

.create-btn {
  min-height: 40px;
  padding-inline: 18px;
}

.create-notes {
  display: grid;
  gap: 4px;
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
  white-space: normal;
  line-height: 1.35;
}

.dialog-body {
  padding: 18px 24px;
}

.dialog-footer {
  padding: 14px 24px;
  border-top: 1px solid var(--border-subtle);
  gap: 8px;
}

@media (max-width: 900px) {
  .policy-grid,
  .create-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 600px) {
  .policy-grid,
  .create-grid {
    grid-template-columns: 1fr;
  }
}
</style>
