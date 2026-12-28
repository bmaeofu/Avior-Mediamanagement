import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchSession, login, loginWithToken, setPlayMode } from "./auth";

const account = {
  username: "admin",
  role: "admin",
  must_change_password: false,
  deploy: "123abc",
  library: "2026-07-10 12:00",
  source: "local",
};

function respond(body: unknown) {
  const request = vi.fn(async () => Response.json(body));
  vi.stubGlobal("fetch", request);
  return request;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("session playback settings", () => {
  it.each([
    ["session refresh", fetchSession],
    ["password login", () => login("admin", "password")],
    ["token login", () => loginWithToken("token")],
  ] as const)("keeps the account's mode, window and zone on %s", async (_, signIn) => {
    const user = {
      ...account,
      play_mode: "http",
      play_window_start: "06:30",
      play_window_end: "08:45",
      play_timezone: "America/New_York",
    };
    respond({ authenticated: true, ...user });
    expect(await signIn()).toMatchObject(user);
  });

  it("keeps legacy accounts on SMB and normalizes unusable window pairs", async () => {
    respond({ authenticated: true, ...account, play_window_start: "23:00", play_window_end: "07:00" });
    expect(await fetchSession()).toMatchObject({
      play_mode: "smb",
      play_window_start: "19:00",
      play_window_end: "22:30",
      play_timezone: "Europe/Berlin",
    });
  });

  it("does not create a session for an unauthenticated response", async () => {
    respond({ authenticated: false, ...account });
    expect(await fetchSession()).toBeNull();
  });

  it("saves the mode for the selected account and returns the server's user", async () => {
    const user = { ...account, username: "admin+tv", play_mode: "http" };
    const request = respond({ user });
    expect(await setPlayMode(user.username, "http")).toEqual(user);
    expect(request).toHaveBeenCalledWith("/api/users/admin%2Btv/play-mode", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ play_mode: "http" }),
    }));
  });
});
