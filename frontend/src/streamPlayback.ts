export function streamPlaybackTarget(relativeUrl: string, origin: string, userAgent: string): string {
  // Validate before URL parsing can normalize traversal segments or strip whitespace.
  const streamPath = /^\/api\/library\/stream\/[A-Za-z0-9_-]{43}\/(?:[\w.~-]|%(?!2f|5c)[0-9a-f]{2})+\.(?:mkv|mp4|ts)$/i;
  if (!streamPath.test(relativeUrl)) {
    throw new Error("Invalid library stream URL.");
  }
  const url = new URL(relativeUrl, origin);
  if (url.origin !== origin || (url.protocol !== "http:" && url.protocol !== "https:")) {
    throw new Error("Invalid library stream URL.");
  }

  if (/android/i.test(userAgent)) {
    return `intent://${url.host}${url.pathname}#Intent;scheme=${url.protocol.slice(0, -1)};type=video/*;package=org.videolan.vlc;end`;
  }
  if (/windows/i.test(userAgent)) {
    return `dvbplayweb://play?url=${encodeURIComponent(url.href)}`;
  }
  throw new Error("HTTP playback requires MPC-HC on Windows or VLC on Android.");
}
