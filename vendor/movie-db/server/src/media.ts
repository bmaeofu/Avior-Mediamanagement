import fs from "node:fs";
import path from "node:path";

/**
 * Wo eine gespeicherte Medien-Datei im Container liegt.
 *
 * Kodi schreibt seine Pfade ab seiner eigenen Mount-Wurzel; im Container liegt
 * dieselbe Freigabe oft eine Ebene tiefer (`/media/tv/…`). Darum wird erst der
 * direkte Pfad probiert und dann jeder konfigurierte Präfix.
 */
export function mediaPrefixes(environment: NodeJS.ProcessEnv = process.env): string[] {
  return String(environment.MEDIA_PATH_PREFIX ?? "/media/tv")
    .split(",")
    .map((entry) => entry.trim())
    .filter(Boolean);
}

/** Existierenden Dateipfad für einen `/media/…`-Pfad finden, sonst `null`. */
export function resolveMediaFile(
  mediaDir: string,
  requested: string,
  prefixes: string[]
): string | null {
  /*
   * Zwei Formen kommen an:
   * - "/media/KrimiHD/…" - Kodi schreibt ab seiner eigenen Mount-Wurzel; im
   *   Container liegt dieselbe Datei unter dem Präfix ("/media/tv/KrimiHD/…").
   * - "/KrimiHD/…" - der Poster-Endpunkt liefert den Pfad schon ohne Wurzel.
   * Die Wurzel muss weg, sonst entsteht "/media/tv/media/KrimiHD/…", und der
   * Player bekam einen Pfad, den es nicht gibt.
   */
  const rest = requested.replace(/\\/g, "/").replace(/^\/+/, "").replace(/^media\//, "");
  const candidates = [
    path.join(mediaDir, rest),
    ...prefixes.map((prefix) => path.join(prefix, rest)),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return null;
}
