import { describe, expect, it } from "vitest";
import { streamPlaybackTarget } from "./streamPlayback";

const token = `Az0_${"b".repeat(38)}-`;
const path = `/api/library/stream/${token}`;
const windows = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)";
const android = "Mozilla/5.0 (Linux; Android 14)";

describe("streamPlaybackTarget", () => {
  it.each(["http", "https"])("passes the %s stream to MPC-HC as one encoded URL", (scheme) => {
    expect(streamPlaybackTarget(path, `${scheme}://media.example:8443`, windows)).toBe(
      `dvbplayweb://play?url=${scheme}%3A%2F%2Fmedia.example%3A8443%2Fapi%2Flibrary%2Fstream%2F${token}`,
    );
  });

  it.each(["http", "https"])("opens VLC with the browser's %s scheme and port", (scheme) => {
    expect(streamPlaybackTarget(path, `${scheme}://media.example:8080`, android)).toBe(
      `intent://media.example:8080${path}#Intent;scheme=${scheme};type=video/mp2t;package=org.videolan.vlc;end`,
    );
  });

  it.each([
    `https://other.example${path}`,
    `//other.example${path}`,
    `/other/..${path}`,
    `/api/library/other/${token}`,
    path.slice(0, -1),
    `${path}x`,
    `${path.slice(0, -1)}+`,
    `${path}/`,
    `${path}?download=1`,
    `${path}#Intent;package=other;end`,
  ])("rejects unexpected grant URL %s without exposing the token", (url) => {
    expect(() => streamPlaybackTarget(url, "https://media.example", android)).toThrow(/^Invalid library stream URL\.$/);
  });

  it("rejects non-web origins", () => {
    expect(() => streamPlaybackTarget(path, "ftp://media.example", windows)).toThrow();
  });

  it("does not send unsupported platforms to the Windows helper", () => {
    expect(() => streamPlaybackTarget(path, "https://media.example", "Mozilla/5.0 (X11; Linux x86_64)"))
      .toThrow(/Windows.*Android/);
  });
});
