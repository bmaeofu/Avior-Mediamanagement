/// Accounts and the browser session cookie.

import { DEFAULT_PLAY_TIMEZONE, playWindowBounds } from "./playWindow";

export type Role = "admin" | "user_ti" | "user_ro";
export type PlayMode = "smb" | "http";

/// What a role is called on screen. The identifiers stay as they are in the
/// environment, the database and the OIDC groups; only the label is readable.
export const ROLE_LABELS: Record<Role, string> = {
  admin: "Administrator",
  user_ti: "Timer management",
  user_ro: "Read-only user",
};

export function roleLabel(role: string): string {
  return ROLE_LABELS[role as Role] ?? role;
}

export interface SessionUser {
  username: string;
  /** The deployed code's id, e.g. "8bdf0baebc"; empty when unknown. */
  deploy?: string;
  /** The same commit untruncated; what GitHub and git show accept. */
  /** "git", "file" or "env" when the marker is a commit; "content" otherwise. */
  deploy_source?: string;
  deploy_full?: string;
  /** The scan the library views show, e.g. "2026-11-30 13:44". */
  library?: string;
  role: Role;
  must_change_password: boolean;
  created_at?: string;
  source?: string;
  password_changed_at?: string | null;
  /// Days until the password expires; null means it never expires.
  password_expires_in_days?: number | null;
  play_mode?: PlayMode;
  play_window_start?: string;
  play_window_end?: string;
  play_timezone?: string;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body: unknown = await response.json();
      if (typeof body === "object" && body !== null && "detail" in body) {
        const value = body.detail;
        detail = typeof value === "string" ? value : JSON.stringify(value);
      }
    } catch {
      // keep the status
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

/// The current session, or null when nobody is signed in.
export async function fetchSession(): Promise<SessionUser | null> {
  const answer = await fetch("/api/auth/me", { headers: { Accept: "application/json" } });
  if (!answer.ok) return null;
  const body = (await answer.json()) as { authenticated?: boolean } & SessionUser;
  if (!body.authenticated || !body.username || !body.role) return null;
  return sessionUser(body);
}

function sessionUser(body: SessionUser): SessionUser {
  const window = playWindowBounds(body.play_window_start, body.play_window_end);
  return {
    username: body.username,
    role: body.role,
    must_change_password: Boolean(body.must_change_password),
    // The page uses these: the deploy and library marker in the header and the
    // account's origin in the Accounts tab.
    source: body.source,
    deploy: body.deploy,
    deploy_full: body.deploy_full,
    deploy_source: body.deploy_source,
    library: body.library,
    play_mode: body.play_mode === "http" ? "http" : "smb",
    play_window_start: window.start,
    play_window_end: window.end,
    play_timezone: body.play_timezone || DEFAULT_PLAY_TIMEZONE,
  };
}

export async function login(username: string, password: string): Promise<SessionUser> {
  const body = await request<SessionUser & { authenticated: boolean }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  return sessionUser(body);
}

export async function loginWithToken(token: string): Promise<SessionUser> {
  const body = await request<SessionUser & { authenticated: boolean }>("/api/auth/token-login", {
    method: "POST",
    body: JSON.stringify({ token }),
  });
  return sessionUser(body);
}

export async function logout(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST" });
}

export async function changePassword(current: string, next: string): Promise<SessionUser> {
  return request<SessionUser>("/api/auth/password", {
    method: "POST",
    body: JSON.stringify({ current_password: current, new_password: next }),
  });
}

export async function listUsers(): Promise<SessionUser[]> {
  const body = await request<{ users: SessionUser[] }>("/api/users");
  return body.users;
}

export async function createUser(
  username: string,
  role: Role,
  password: string,
): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>("/api/users", {
    method: "POST",
    body: JSON.stringify({ username, role, password }),
  });
  return body.user;
}

export async function deleteUser(username: string): Promise<void> {
  await request<{ removed: string }>(`/api/users/${encodeURIComponent(username)}`, {
    method: "DELETE",
  });
}

export async function resetPassword(username: string, password: string): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>(
    `/api/users/${encodeURIComponent(username)}/password`,
    { method: "POST", body: JSON.stringify({ password }) },
  );
  return body.user;
}


export interface AuthConfig {
  deploy?: string;
  deploy_full?: string;
  deploy_source?: string;
  library?: string;
  local_login: boolean;
  token_login?: boolean;
  oidc_enabled: boolean;
  oidc_login_url: string;
  password: PasswordPolicy;
}

/// Which ways in the service offers; the login card renders from this.
export async function fetchAuthConfig(): Promise<AuthConfig> {
  const answer = await window.fetch("/api/auth/config", { headers: { Accept: "application/json" } });
  if (!answer.ok) {
    return {
      local_login: true,
      token_login: false,
      oidc_enabled: false,
      oidc_login_url: "/api/auth/oidc/start",
      password: DEFAULT_PASSWORD_POLICY,
    };
  }
  return (await answer.json()) as AuthConfig;
}

export async function setRole(username: string, role: Role): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>(
    `/api/users/${encodeURIComponent(username)}/role`,
    { method: "POST", body: JSON.stringify({ role }) },
  );
  return body.user;
}

export async function setPlayMode(username: string, mode: PlayMode): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>(
    `/api/users/${encodeURIComponent(username)}/play-mode`,
    { method: "POST", body: JSON.stringify({ play_mode: mode }) },
  );
  return body.user;
}

export async function setPlayWindow(
  username: string,
  start: string,
  end: string,
): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>(
    `/api/users/${encodeURIComponent(username)}/play-window`,
    { method: "POST", body: JSON.stringify({ play_window_start: start, play_window_end: end }) },
  );
  return body.user;
}

export const DEFAULT_PASSWORD_POLICY: PasswordPolicy = {
  min_length: 8,
  require_letter: true,
  require_digit: false,
  require_symbol: false,
  allowed_symbols: "+-*/",
  max_age_days: 0,
};

export interface PasswordPolicy {
  min_length: number;
  require_letter: boolean;
  require_digit: boolean;
  require_symbol: boolean;
  allowed_symbols: string;
  max_age_days: number;
}

export type PasswordProblem =
  | { kind: "length"; min: number }
  | { kind: "letter" }
  | { kind: "digit" }
  | { kind: "symbol"; symbols: string };

/// The same rules the server applies, so the form can say what is missing
/// before a request is sent.
export function passwordProblems(password: string, policy: PasswordPolicy): PasswordProblem[] {
  const problems: PasswordProblem[] = [];
  if (password.length < policy.min_length) problems.push({ kind: "length", min: policy.min_length });
  if (policy.require_letter && !/[A-Za-zÀ-ÿ]/.test(password)) problems.push({ kind: "letter" });
  if (policy.require_digit && !/[0-9]/.test(password)) problems.push({ kind: "digit" });
  if (policy.require_symbol) {
    const allowed = new Set(policy.allowed_symbols);
    if (![...password].some((character) => allowed.has(character))) {
      problems.push({ kind: "symbol", symbols: policy.allowed_symbols });
    }
  }
  return problems;
}

export async function fetchPasswordPolicy(): Promise<PasswordPolicy> {
  return request<PasswordPolicy>("/api/password-policy");
}

export async function savePasswordPolicy(policy: PasswordPolicy): Promise<PasswordPolicy> {
  return request<PasswordPolicy>("/api/password-policy", {
    method: "PUT",
    body: JSON.stringify(policy),
  });
}
