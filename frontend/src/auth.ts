/// Accounts and the session cookie the browser carries.

export type Role = "admin" | "user_ti" | "user_ro";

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
  role: Role;
  must_change_password: boolean;
  created_at?: string;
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
  const body = (await answer.json()) as { authenticated?: boolean } & Partial<SessionUser>;
  if (!body.authenticated || !body.username || !body.role) return null;
  return {
    username: body.username,
    role: body.role,
    must_change_password: Boolean(body.must_change_password),
  };
}

export async function login(username: string, password: string): Promise<SessionUser> {
  const body = await request<SessionUser & { authenticated: boolean }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  return {
    username: body.username,
    role: body.role,
    must_change_password: body.must_change_password,
  };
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
  local_login: boolean;
  oidc_enabled: boolean;
  oidc_login_url: string;
}

/// Which ways in the service offers; the login card renders from this.
export async function fetchAuthConfig(): Promise<AuthConfig> {
  const answer = await window.fetch("/api/auth/config", { headers: { Accept: "application/json" } });
  if (!answer.ok) return { local_login: true, oidc_enabled: false, oidc_login_url: "/api/auth/oidc/start" };
  return (await answer.json()) as AuthConfig;
}

export async function setRole(username: string, role: Role): Promise<SessionUser> {
  const body = await request<{ user: SessionUser }>(
    `/api/users/${encodeURIComponent(username)}/role`,
    { method: "POST", body: JSON.stringify({ role }) },
  );
  return body.user;
}
