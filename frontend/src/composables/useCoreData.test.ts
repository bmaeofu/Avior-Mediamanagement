import { afterEach, describe, expect, it, vi } from "vitest";
import { ref, shallowRef } from "vue";
import { movieDbIframeSrc, useCoreData, type UseCoreDataDeps } from "./useCoreData";

describe("library playback", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function setup(mode: "smb" | "http") {
    const location = { origin: "https://tv.test", href: "" };
    vi.stubGlobal("window", { location });
    vi.stubGlobal("navigator", { userAgent: "Windows NT 10.0" });
    const showNotice = vi.fn();
    const core = useCoreData({
      config: ref(null), timers: shallowRef({}), notifications: { showNotice },
    } as unknown as UseCoreDataDeps);
    core.session.value = {
      username: "admin", role: "admin", must_change_password: false,
      play_mode: mode, play_timezone: "Europe/Berlin",
    };
    return { core, location, showNotice };
  }

  it("uses the chosen SMB link and never substitutes the pool file for a missing copy", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-01T17:00:00Z"));
    const { core, location } = setup("smb");
    const play = [{ name: "desktop", url: "dvbplay://host/film.mkv" }];
    await core.playLibraryGuarded({ path: "/media/film.mkv", play });
    expect(location.href).toBe(play[0].url);
    expect(core.canPlayExisting({ library_play: play })).toBe(false);
  });

  it("requests only the existing copy over HTTP without SMB links and reports rejection", async () => {
    const { core, location, showNotice } = setup("http");
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Denied" }), { status: 403 }));
    vi.stubGlobal("fetch", fetch);
    const row = { path: "/pool/a.ts", library_path: "/media/a.mkv" };
    expect(core.canPlayLibrary(row)).toBe(true);
    expect(core.canPlayExisting(row)).toBe(true);
    await core.playLibrary(row);
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ path: row.library_path });
    expect(location.href).toBe("");
    expect(showNotice).toHaveBeenCalledWith("Denied", "error");
  });
});

describe("movieDbIframeSrc", () => {
  it("opens the plain tab when no film link was used", () => {
    expect(movieDbIframeSrc(null)).toBe("/movie-db/");
  });

  it("encodes the title and keeps the nonce so repeat clicks reload", () => {
    expect(
      movieDbIframeSrc({ query: "Der Pass - Folge 1", nonce: 123 }),
    ).toBe("/movie-db/?q=Der+Pass+-+Folge+1&_=123");
  });

  it("forwards collection filters from a chat answer", () => {
    expect(
      movieDbIframeSrc({
        filters: { schauspieler: "Michael Caine", imdb_min: "7" },
        nonce: 456,
      }),
    ).toBe(
      "/movie-db/?schauspieler=Michael+Caine&imdb_min=7&_=456",
    );
  });
});
