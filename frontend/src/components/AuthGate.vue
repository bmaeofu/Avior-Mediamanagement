<script setup lang="ts">
/// Login and the forced password change. Both live in one card because the
/// second is only ever reached from the first: an administrator hands out an
/// initial password, and the account is unusable until it is replaced.
import { computed, onMounted, ref } from "vue";

import { changePassword, fetchAuthConfig, login, type AuthConfig, type SessionUser } from "../auth";
import { t } from "../i18n";

const emit = defineEmits<{ signedIn: [user: SessionUser] }>();

const username = ref("");
const password = ref("");
const newPassword = ref("");
const repeat = ref("");
const pending = ref<SessionUser | null>(null);
const busy = ref(false);
const error = ref("");

const changing = computed(() => pending.value !== null);
const config = ref<AuthConfig>({ local_login: true, oidc_enabled: false, oidc_login_url: "/api/auth/oidc/start" });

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
  config.value = await fetchAuthConfig();
});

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
              <h1>{{ t("Timer Control") }}</h1>
              <p class="muted small-note">{{ pending?.username ?? t("Sign in to continue.") }}</p>
            </div>
          </div>

          <v-alert v-if="error" type="error" variant="tonal" density="compact" class="auth-error">{{ error }}</v-alert>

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

          <form v-else class="auth-form" @submit.prevent="submitNewPassword">
            <p class="muted small-note">
              {{ t("This is the initial password. Choose your own before the account is usable.") }}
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
  padding: 22px 24px 24px;
}
.auth-head {
  display: flex;
  gap: 12px;
  align-items: center;
  margin-bottom: 16px;
}
.auth-head h1 {
  font-size: 18px;
  font-weight: 600;
}
.auth-form {
  display: grid;
  gap: 12px;
}
.auth-provider {
  display: grid;
  gap: 8px;
  margin-bottom: 14px;
}
.auth-error {
  margin-bottom: 12px;
}
</style>
