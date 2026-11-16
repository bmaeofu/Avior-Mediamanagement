<script setup lang="ts">
/// The account list, for an administrator only. A new account starts with a
/// password the administrator types; the account has to replace it at the first
/// sign-in, so the administrator never knows a password that stays valid.
import { computed, onMounted, ref } from "vue";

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
  type PasswordPolicy,
  type Role,
  type SessionUser,
} from "../auth";
import { t } from "../i18n";

const props = defineProps<{ self: string }>();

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

const roles = computed(() =>
  (["admin", "user_ti", "user_ro"] as Role[]).map((value) => ({
    title: t(roleLabel(value)),
    value,
  })),
);

async function load(): Promise<void> {
  error.value = "";
  try {
    users.value = await listUsers();
    policy.value = await fetchPasswordPolicy();
    neverExpires.value = policy.value.max_age_days <= 0;
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  }
}

const policyHints = computed(() => {
  const hints = [t("at least {n} characters", { n: policy.value.min_length })];
  if (policy.value.require_letter) hints.push(t("a letter"));
  if (policy.value.require_digit) hints.push(t("a digit"));
  if (policy.value.require_symbol) hints.push(t("one of these symbols: {symbols}", { symbols: policy.value.allowed_symbols }));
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

async function changeRole(user: SessionUser, role: Role): Promise<void> {
  if (role === user.role) return;
  error.value = "";
  notice.value = "";
  try {
    await setRole(user.username, role);
    notice.value = t("{name} is now {role}.", { name: user.username, role: t(roleLabel(role)) });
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
  <div class="user-admin">
    <v-alert v-if="error" type="error" variant="tonal" density="compact" class="run-error">{{ error }}</v-alert>
    <v-alert v-if="notice" type="success" variant="tonal" density="compact" class="run-error">{{ notice }}</v-alert>

    <v-card class="content-card">
      <div class="card-heading">
        <h3>{{ t("Accounts") }}</h3>
        <v-btn variant="text" size="small" prepend-icon="mdi-refresh" :loading="busy" @click="load">{{ t("Reload") }}</v-btn>
      </div>
      <table class="data-table">
        <thead>
          <tr>
            <th>{{ t("Username") }}</th>
            <th>{{ t("Role") }}</th>
            <th>{{ t("Initial password pending") }}</th>
            <th>{{ t("Password expires") }}</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="user in users" :key="user.username">
            <td><strong>{{ user.username }}</strong> <span v-if="user.username === props.self" class="muted">({{ t("you") }})</span></td>
            <td>
              <v-select
                :model-value="user.role"
                :items="roles"
                density="compact"
                hide-details
                variant="plain"
                class="role-select"
                @update:model-value="(value) => value && changeRole(user, value as Role)"
              />
            </td>
            <td>{{ user.must_change_password ? t("yes") : t("no") }}</td>
            <td>{{ expiryLabel(user) }}</td>
            <td class="user-actions">
              <v-btn
                size="x-small"
                variant="outlined"
                :disabled="user.source === 'oidc'"
                :title="user.source === 'oidc' ? t('The identity provider manages this account') : t('Reset password')"
                @click="resetTarget = user.username"
              >
                {{ t("Reset password") }}
              </v-btn>
              <v-btn
                size="x-small"
                variant="text"
                color="error"
                :disabled="user.username === props.self"
                :title="user.username === props.self ? t('The own account cannot be deleted') : t('Delete')"
                @click="pendingDelete = user.username"
              >
                {{ t("Delete") }}
              </v-btn>
            </td>
          </tr>
        </tbody>
      </table>
    </v-card>

    <v-card class="content-card">
      <div class="card-heading">
        <h3>{{ t("Password rules") }}</h3>
        <v-btn variant="text" size="small" :loading="policySaving" @click="savePolicy">{{ t("Save") }}</v-btn>
      </div>
      <v-alert v-if="policyNotice" type="success" variant="tonal" density="compact" class="run-error">{{ policyNotice }}</v-alert>
      <div class="user-form">
        <v-text-field
          v-model.number="policy.min_length"
          type="number"
          min="8"
          max="128"
          :label="t('Minimum length')"
          density="compact"
          hide-details
        />
        <v-checkbox v-model="policy.require_letter" :label="t('A letter')" density="compact" hide-details />
        <v-checkbox v-model="policy.require_digit" :label="t('A digit')" density="compact" hide-details />
        <v-checkbox v-model="policy.require_symbol" :label="t('A special character')" density="compact" hide-details />
      </div>
      <div class="user-form">
        <v-text-field
          v-model="policy.allowed_symbols"
          :label="t('Allowed special characters')"
          density="compact"
          hide-details
          :disabled="!policy.require_symbol"
        />
        <v-checkbox v-model="neverExpires" :label="t('Never expires')" density="compact" hide-details />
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
      <p class="muted small-note">{{ t("Changes apply to the next password that is set. The rules live in the configuration file and are edited only here.") }}</p>
    </v-card>

    <v-card class="content-card">
      <div class="card-heading">
        <h3>{{ t("New account") }}</h3>
      </div>
      <div class="user-form">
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
        <v-btn color="primary" :loading="busy" @click="submitCreate">
          {{ t("Create account") }}
        </v-btn>
      </div>
      <p class="muted small-note">
        {{ t("The account has to replace this password at the first sign-in.") }}
      </p>
      <p class="muted small-note">{{ t("The password needs") }}: {{ policyHints.join(" · ") }}</p>
      <p v-if="password" class="muted small-note" :class="{ warning: describeProblems(password) }">
        <template v-if="describeProblems(password)">{{ t("Missing: {rules}", { rules: describeProblems(password) }) }}</template>
        <template v-else>{{ t("All rules are met.") }}</template>
      </p>
    </v-card>

    <v-dialog :model-value="resetTarget !== null" max-width="420" @update:model-value="(open) => { if (!open) resetTarget = null; }">
      <v-card class="dialog-card">
        <div class="card-heading"><h3>{{ t("Reset the password of {name}", { name: resetTarget ?? "" }) }}</h3></div>
        <v-text-field
          v-model="resetValue"
          type="password"
          :label="t('New initial password')"
          autocomplete="new-password"
          density="compact"
          hide-details
        />
        <div class="dialog-actions">
          <v-btn variant="text" @click="resetTarget = null">{{ t("Cancel") }}</v-btn>
          <v-btn color="primary" :loading="busy" @click="submitReset">
            {{ t("Save") }}
          </v-btn>
        </div>
      </v-card>
    </v-dialog>

    <v-dialog :model-value="pendingDelete !== null" max-width="420" @update:model-value="(open) => { if (!open) pendingDelete = null; }">
      <v-card class="dialog-card">
        <div class="card-heading"><h3>{{ t("Delete the account {name}?", { name: pendingDelete ?? "" }) }}</h3></div>
        <p class="muted small-note">{{ t("The account loses access immediately.") }}</p>
        <div class="dialog-actions">
          <v-btn variant="text" @click="pendingDelete = null">{{ t("Cancel") }}</v-btn>
          <v-btn color="error" :loading="busy" @click="confirmDelete">{{ t("Delete") }}</v-btn>
        </div>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
.user-admin {
  display: grid;
  gap: 14px;
}
.role-select {
  max-width: 170px;
}
.user-actions {
  display: flex;
  gap: 6px;
  justify-content: flex-end;
}
.user-form {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}
.user-form > :deep(.v-field) {
  min-width: 180px;
  flex: 1 1 180px;
}
.dialog-card {
  padding: 16px 18px 18px;
  display: grid;
  gap: 12px;
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
