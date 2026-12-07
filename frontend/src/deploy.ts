/// The running build's identity, in terms a human can check against GitHub.
///
/// The API already reports the exact commit the image was built from. Show the
/// same seven-character prefix GitHub shows and link it to that commit, so a
/// deploy can be verified without decoding a 40-character hash by eye.

export const REPO_URL = "https://github.com/bmaeofu/Avior-Mediamanagement";

export function commitShort(short: string, full?: string): string {
  return (full || short).slice(0, 7);
}

export function commitUrl(full?: string, source?: string): string | null {
  if (!full || !/^[0-9a-f]{40}$/i.test(full)) return null;
  // "content" is a package hash, not a git commit: no GitHub page exists.
  if (source && source !== "git" && source !== "file") return null;
  return `${REPO_URL}/commit/${full}`;
}
