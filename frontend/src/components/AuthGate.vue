<script setup lang="ts">
/// Login and the forced password change. Both live in one card because the
/// password form opens straight after login when an administrator sets an
/// initial password; the account stays locked until the user sets a new one.
import { computed, onMounted, ref } from "vue";

import {
  changePassword,
  login,
  loginWithToken,
  passwordProblems,
  type PasswordPolicy,
  type SessionUser,
} from "../auth";
import { commitShort, commitUrl } from "../deploy";
import { useAuth } from "../composables/useAuth";
import { t, tServer } from "../i18n";

const emit = defineEmits<{ signedIn: [user: SessionUser] }>();
const { authConfig: config, loadAuthConfig } = useAuth();
const deployShort = computed(() => commitShort(config.value.deploy ?? "", config.value.deploy_full));
const deployLink = computed(() =>
  commitUrl(config.value.deploy_full, config.value.deploy_source),
);

const username = ref("");
const password = ref("");
const adminToken = ref("");
const showTokenForm = ref(false);
const newPassword = ref("");
const repeat = ref("");
const pending = ref<SessionUser | null>(null);
const busy = ref(false);
const error = ref("");

// Without the password login there is no password to replace: the change form
// would be a dead end, because the value could never open a session.
const changing = computed(() => pending.value !== null && config.value.local_login);
const tokenFormVisible = computed(
  () =>
    Boolean(config.value.token_login) &&
    (showTokenForm.value || (!config.value.oidc_enabled && !config.value.local_login)),
);

// The provider reports a refusal by redirecting back with `?oidc_error=`; the
// text has to survive one reload and disappear from the address bar after that.
function readReturnedError(): string {
  if (typeof window === "undefined") return "";
  const params = new URLSearchParams(window.location.search);
  const raw = params.get("oidc_error");
  if (!raw) return "";
  params.delete("oidc_error");
  const rest = params.toString();
  window.history.replaceState({}, "", window.location.pathname + (rest ? `?${rest}` : ""));
  const known: Record<string, string> = {
    disabled: t("Single sign-on is not enabled."),
    no_group: t("The account is in neither rc-timercontrol-users nor rc-timercontrol-admins. Check the group membership and that the provider sends the groups claim (scope groups)."),
    no_subject: t("The identity provider did not name the account."),
  };
  return known[raw] ?? raw;
}

onMounted(async () => {
  error.value = readReturnedError();
  await loadAuthConfig();
});

/// The rules as one line each, so the operator sees what is wanted before
/// typing - and what is still missing while typing.
function policyHints(policy: PasswordPolicy): string[] {
  const hints = [t("at least {n} characters", { n: policy.min_length })];
  if (policy.require_letter) hints.push(t("a letter"));
  if (policy.require_digit) hints.push(t("a digit"));
  if (policy.require_symbol) hints.push(t("one of these symbols: {symbols}", { symbols: policy.allowed_symbols }));
  return hints;
}

const missingHints = computed(() => {
  const policy = config.value.password;
  return passwordProblems(newPassword.value, policy).map((problem) => {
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
  });
});

const hints = computed(() => policyHints(config.value.password));

function signInWithProvider(): void {
  window.location.href = config.value.oidc_login_url;
}

async function submit(): Promise<void> {
  error.value = "";
  busy.value = true;
  try {
    const user = await login(username.value.trim(), password.value);
    if (user.must_change_password) {
      pending.value = user;
      return;
    }
    emit("signedIn", user);
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

async function submitToken(): Promise<void> {
  error.value = "";
  busy.value = true;
  try {
    const user = await loginWithToken(adminToken.value.trim());
    adminToken.value = "";
    emit("signedIn", user);
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}

async function submitNewPassword(): Promise<void> {
  error.value = "";
  if (newPassword.value !== repeat.value) {
    error.value = t("The two passwords are not the same.");
    return;
  }
  busy.value = true;
  try {
    const user = await changePassword(password.value, newPassword.value);
    pending.value = null;
    password.value = "";
    newPassword.value = "";
    repeat.value = "";
    emit("signedIn", { ...user, must_change_password: false });
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : String(caught);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <v-app>
    <v-main>
      <div class="auth-wrap">
        <v-card class="auth-card">
          <div class="auth-head">
            <v-icon icon="mdi-television-play" size="26" />
            <div>
              <h1>{{ t("Avior Mediamanagement") }}</h1>
              <p class="muted small-note">{{ pending?.username ?? t("Sign in to continue.") }}</p>
            </div>
          </div>

          <v-alert v-if="error" type="error" variant="tonal" density="compact" class="auth-error">{{ tServer(error) }}</v-alert>

          <div v-if="!changing && config.oidc_enabled" class="auth-provider">
            <v-btn color="primary" variant="tonal" prepend-icon="mdi-shield-account-outline" @click="signInWithProvider">
              {{ t("Sign in with the identity provider") }}
            </v-btn>
            <p v-if="config.local_login" class="muted small-note">{{ t("or with a local account") }}</p>
          </div>

          <form v-if="!changing && config.local_login" class="auth-form" @submit.prevent="submit">
            <v-text-field
              v-model="username"
              :label="t('Username')"
              autocomplete="username"
              density="compact"
              hide-details
              autofocus
            />
            <v-text-field
              v-model="password"
              type="password"
              :label="t('Password')"
              autocomplete="current-password"
              density="compact"
              hide-details
            />
            <v-btn color="primary" type="submit" :loading="busy" :disabled="!username || !password">
              {{ t("Sign in") }}
            </v-btn>
          </form>

          <div v-if="!changing && config.token_login" class="auth-token">
            <v-btn
              v-if="!tokenFormVisible"
              variant="text"
              size="small"
              prepend-icon="mdi-key-variant"
              @click="showTokenForm = true"
            >
              {{ t("Sign in with admin token") }}
            </v-btn>
            <form v-else class="auth-form" @submit.prevent="submitToken">
              <v-text-field
                v-model="adminToken"
                type="password"
                :label="t('Admin token')"
                autocomplete="off"
                density="compact"
                hide-details
              />
              <v-btn color="primary" type="submit" :loading="busy" :disabled="!adminToken.trim()">
                {{ t("Sign in with admin token") }}
              </v-btn>
            </form>
          </div>

          <!-- Only the forced change of a local password belongs here. Without the
               local login there is nothing to change, and a bare `v-else` would show
               this form on a page that never asked for a password. -->
          <form
            v-else-if="changing"
            class="auth-form"
            @submit.prevent="submitNewPassword"
          >
            <p class="muted small-note">
              {{ t("This is the initial password. Choose your own before the account is usable.") }}
            </p>
            <p class="muted small-note">{{ t("The password needs") }}: {{ hints.join(" · ") }}</p>
            <p v-if="newPassword" class="muted small-note" :class="{ warning: missingHints.length }">
              <template v-if="missingHints.length">{{ t("Missing: {rules}", { rules: missingHints.join(" · ") }) }}</template>
              <template v-else>{{ t("All rules are met.") }}</template>
            </p>
            <v-text-field
              v-model="newPassword"
              type="password"
              :label="t('New password')"
              autocomplete="new-password"
              density="compact"
              hide-details
              autofocus
            />
            <v-text-field
              v-model="repeat"
              type="password"
              :label="t('Repeat the new password')"
              autocomplete="new-password"
              density="compact"
              hide-details
            />
            <v-btn
              color="primary"
              type="submit"
              :loading="busy"
              :disabled="newPassword.length < 8 || newPassword !== repeat"
            >
              {{ t("Save the password") }}
            </v-btn>
          </form>

          <!-- Which code and library the page answers with: a stale tab is
               recognisable against the running container. -->
          <p v-if="config.deploy" class="build-note" :title="config.deploy_full || config.deploy">
            {{ t("Commit") }} <a v-if="deployLink" class="build-link" :href="deployLink" target="_blank" rel="noopener noreferrer">{{ deployShort }}</a><template v-else>{{ deployShort }}</template><template v-if="config.library"> · {{ t("Library") }} {{ config.library }}</template>
          </p>
        </v-card>
      </div>
    </v-main>
  </v-app>
</template>

<style scoped>
.auth-wrap {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 24px;
}
.auth-card {
  width: min(420px, 100%);
  padding: 24px 26px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-subtle, var(--border));
  background: var(--bg-surface, var(--surface));
  box-shadow: var(--shadow-card, var(--shadow-sm));
}
.auth-head {
  display: flex;
  gap: 12px;
  align-items: center;
  margin-bottom: 16px;
}
.auth-head h1 {
  font-size: var(--text-lg);
  font-weight: 600;
  color: var(--text-primary, var(--ink));
}
.auth-form {
  display: grid;
  gap: 12px;
}
.build-note {
  margin: 14px 0 0;
  font-size: var(--text-xs);
  color: var(--text-muted, var(--muted));
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.build-link {
  color: inherit;
  text-decoration: none;
  border-bottom: 1px dotted currentColor;
}
.auth-provider {
  display: grid;
  gap: 8px;
  margin-bottom: 14px;
}
.auth-token {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--border-subtle, var(--border));
  display: grid;
  gap: 8px;
}
.auth-error {
  margin-bottom: 12px;
}
</style>
