<script setup lang="ts">
/// The account list, for an administrator only. A new account starts with a
/// password the administrator types; the account has to replace it at the first
/// sign-in, so the administrator never knows a password that stays valid.
import { computed, onMounted, ref } from "vue";

import {
  createUser,
  deleteUser,
  listUsers,
  resetPassword,
  setRole,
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

const roles = computed(() => [
  { title: t("admin"), value: "admin" },
  { title: t("user_ti"), value: "user_ti" },
  { title: t("user_ro"), value: "user_ro" },
]);

function roleLabel(value: string): string {
  return t(value);
}

async function load(): Promise<void> {
  error.value = "";
  try {
    users.value = await listUsers();
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  }
}

function validatePassword(value: string): string {
  return value.length >= 8
    ? ""
    : t("The password needs at least {minimum} characters (currently {count}).", {
        minimum: 8,
        count: value.length,
      });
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
    notice.value = t("{name} is now {role}.", { name: user.username, role: t(role) });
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
            <td class="user-actions">
              <v-btn size="x-small" variant="outlined" @click="resetTarget = user.username">{{ t("Reset password") }}</v-btn>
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
        <span :class="{ warning: password.length > 0 && password.length < 8 }">
          {{ t("{count} of {minimum} characters", { count: password.length, minimum: 8 }) }}
        </span>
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
