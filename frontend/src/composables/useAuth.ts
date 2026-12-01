import { ref } from "vue";
import {
  DEFAULT_PASSWORD_POLICY,
  fetchAuthConfig,
  fetchSession,
  logout,
  type AuthConfig,
  type SessionUser,
} from "../auth";

const session = ref<SessionUser | null>(null);
const authReady = ref(false);
const authConfig = ref<AuthConfig>({
  local_login: true,
  token_login: false,
  oidc_enabled: false,
  oidc_login_url: "/api/auth/oidc/start",
  password: DEFAULT_PASSWORD_POLICY,
});

/**
 * Shared reactive session and login configuration state used by both
 * `useCoreData` and `AuthGate`.
 */
export function useAuth() {
  async function initSession(): Promise<SessionUser | null> {
    const user = await fetchSession();
    session.value = user;
    authReady.value = true;
    return user;
  }

  async function loadAuthConfig(): Promise<AuthConfig> {
    authConfig.value = await fetchAuthConfig();
    return authConfig.value;
  }

  function setSession(user: SessionUser | null): void {
    session.value = user;
  }

  function clearSession(): void {
    session.value = null;
  }

  async function signOut(): Promise<void> {
    await logout();
    session.value = null;
  }

  return {
    session,
    authReady,
    authConfig,
    initSession,
    loadAuthConfig,
    setSession,
    clearSession,
    signOut,
  };
}

export type AuthState = ReturnType<typeof useAuth>;
