import type { Locale } from "../../i18n";

/**
 * Exact English server messages mapped to German for `locale === "de"`.
 * Covers planner reasons, timer actions, statuses, triggers, and English API errors.
 */
export const serverDeFromEn: Record<string, string> = {
  "unknown IANA timezone": "Unbekannte IANA-Zeitzone",
  "invalid five-field cron expression": "Ungültiger Cron-Ausdruck. Bitte alle fünf Felder prüfen.",
  "cron expression has no possible run date": "Für diesen Cron-Ausdruck gibt es keinen möglichen Termin.",
  // Planner / timer reasons
  "acceptable existing movie": "passende vorhandene Aufnahme",
  "existing copy quality is unknown": "Qualität der vorhandenen Kopie unbekannt",
  "max_open_timers_per_movie reached": "Maximum offener Timer pro Film erreicht",
  "timer already scheduled": "Timer bereits eingeplant",
  "timer already scheduled; refresh by current EPG identity":
    "Timer bereits eingeplant; Auffrischung über die aktuelle EPG-Identität",
  "new matching movie": "neuer passender Film",
  "no deterministic film rule matched": "keine deterministische Filmregel traf",
  "the plan did not reach this airing": "der Plan reichte nicht bis zu dieser Sendung",
  "series is already in the library; this episode is missing":
    "Serie ist bereits in der Bibliothek; diese Folge fehlt",
  "name excluded by operator": "Name vom Operator ausgeschlossen",
  "selected by operator": "vom Operator ausgewählt",
  "same film, same runtime, same plot": "derselbe Film, dieselbe Laufzeit, dieselbe Beschreibung",
  "not-applicable": "nicht zutreffend",

  // Actions / outcomes / statuses
  add: "hinzufügen",
  keep: "behalten",
  skip: "überspringen",
  delete: "löschen",
  edit: "bearbeiten",
  include: "aufnehmen",
  exclude: "ausschließen",
  unresolved: "ungeklärt",
  committed: "übernommen",
  failed: "fehlgeschlagen",
  pending: "ausstehend",
  running: "läuft",
  error: "Fehler",
  current: "aktuell",
  outdated: "veraltet",
  missing: "fehlt",

  // Run triggers
  schedule: "Zeitplan",
  manual: "manuell",
  replan: "Regeländerung",
  "library-scan": "Bibliotheks-Scan",

  // English HTTP / API errors
  "path is required": "Pfad ist erforderlich",
  "path has no usable identity": "Pfad hat keine verwertbare Kennung",
  "no message": "keine Nachricht",
  "a description is required": "eine Beschreibung ist erforderlich",
  "a series name is required": "ein Serienname ist erforderlich",
  "the name has no usable identity": "der Name hat keine verwertbare Kennung",
  "timer title has no usable series identity": "Timertitel hat keine verwertbare Serienkennung",
  "no library scan yet": "noch kein Bibliotheks-Scan vorhanden",
  "no broadcasts selected": "keine Sendungen ausgewählt",
  "the configuration changed since the editor loaded it; reload before saving":
    "die Konfiguration wurde geändert, seit der Editor sie geladen hat; vor dem Speichern neu laden",
  "Configuration section 'series.episode_prefill_timeout_seconds' must be an integer between 15 and 600.":
    "Konfigurationsabschnitt 'series.episode_prefill_timeout_seconds' muss eine ganze Zahl zwischen 15 und 600 sein.",
};

/**
 * Exact German server messages mapped to English for `locale === "en"`.
 * Covers auth, user management, password policy, library move, movie-db, and log messages.
 */
export const serverEnFromDe: Record<string, string> = {
  // Auth & sessions
  "Anmeldung erforderlich": "Sign-in required",
  "Admin-Berechtigung erforderlich": "Administrator privileges required",
  "Benutzername oder Passwort ist falsch": "Invalid username or password",
  "Unbekannter Wiedergabemodus.": "Unknown playback mode.",
  "Das LLM-Kontingent ist erschöpft. Bitte später erneut starten.":
    "The LLM quota is exhausted. Please start again later.",
  "Die Zeit muss im Format HH:MM vorliegen.": "Enter the time in HH:MM format.",
  "Der Start des Zeitfensters muss vor dem Ende liegen.": "The play window must start before it ends.",
  "Admin-Token ist ungültig": "Invalid admin token",
  "Zu viele Fehlversuche; bitte später erneut versuchen":
    "Too many failed attempts; please try again later",
  "Kein Zugriff für diese Rolle": "Access denied for this role",
  "Die Anmeldung mit Passwort ist abgeschaltet; bitte über den Identitätsanbieter anmelden":
    "Password sign-in is disabled; please sign in through the identity provider",
  "Die Anmeldung mit Admin-Token ist nicht aktiviert": "Admin token sign-in is not enabled",
  "Das aktuelle Passwort ist falsch": "Current password is incorrect",
  "Dieses Konto wird über den Identitätsanbieter verwaltet":
    "This account is managed by the identity provider",
  "Eine Anmeldung mit Admin-Token hat kein lokales Passwort":
    "An admin-token sign-in has no local password",
  "Das Passwort ist abgelaufen oder noch das Startpasswort; bitte zuerst ändern":
    "The password has expired or is still the initial password; please change it first",
  "Single Sign-on ist nicht aktiviert": "Single sign-on is not enabled",

  // Account & password policy validation
  "Der Benutzername muss 3 bis 32 Zeichen lang sein.":
    "Username must be between 3 and 32 characters long.",
  "Der Benutzername darf nur Buchstaben, Ziffern, Punkt, Strich und Unterstrich enthalten.":
    "Username may only contain letters, digits, dots, hyphens, and underscores.",
  "Der letzte Administrator kann nicht herabgestuft werden.":
    "The last administrator cannot be demoted.",
  "Der letzte Administrator kann nicht gelöscht werden.":
    "The last administrator cannot be deleted.",
  "Die Mindestlänge liegt zwischen 8 und 128": "Minimum length must be between 8 and 128",
  "Der Zeitraum liegt zwischen 0 und 3650 Tagen": "Period must be between 0 and 3650 days",
  "Ohne erlaubte Zeichen kann kein Sonderzeichen verlangt werden":
    "A special character cannot be required without allowed symbols",

  // Library, marks & film database
  "Kein Zugriff auf die Filmdatenbank": "No access to the film database",
  "Filmdatenbank nicht erreichbar": "Film database unreachable",
  "Ungültige Film-ID": "Invalid film ID",
  "Die Bewertung liegt zwischen 1 und 5 Sternen": "Rating must be between 1 and 5 stars",
  "Unbekannter Status": "Unknown status",
  "Die Notiz ist leer": "The note is empty",
  "/media/tv ist nicht als Medienwurzel konfiguriert": "/media/tv is not configured as a media root",
  "Mindestens eine Quelle ist erforderlich": "At least one source is required",
  "Die Medienbibliothek wurde noch nicht eingelesen": "The media library has not been scanned yet",

  // Service logs & hints
  "Dienst gestartet": "Service started",
  "Das Zeitfenster schützt laufende und unmittelbar bevorstehende Aufnahmen.":
    "This time window protects running and imminent recordings.",
  "Eine Suche findet nur, was gescannt wurde. Ein vollständiger Scan holt die fehlenden Ordner nach.":
    "Search only finds what was scanned. A full scan picks up the missing folders.",
  "Der Ausschluss gewinnt, die Sendung wird also nicht aufgenommen. Der Include-Eintrag bewirkt nichts mehr.":
    "The exclusion wins, so the broadcast is not recorded. The include entry has no effect.",
};

interface PatternRule {
  pattern: RegExp;
  replace: string | ((...args: string[]) => string);
}

function translatePasswordPartToEn(part: string): string {
  const trimmed = part.trim();
  const minMatch = trimmed.match(/^mindestens (\d+) Zeichen$/);
  if (minMatch) return `at least ${minMatch[1]} characters`;
  if (trimmed === "einen Buchstaben") return "a letter";
  if (trimmed === "eine Ziffer") return "a digit";
  const symMatch = trimmed.match(/^eines dieser Zeichen: (.+)$/);
  if (symMatch) return `one of these symbols: ${symMatch[1]}`;
  return trimmed;
}

const enFromDePatterns: PatternRule[] = [
  {
    pattern: /^Das Passwort braucht (.+)\.$/,
    replace: (_full, list) =>
      `The password needs ${list.split(",").map(translatePasswordPartToEn).join(", ")}.`,
  },
  {
    pattern: /^Das Passwort muss mindestens (\d+) Zeichen haben\.$/,
    replace: "The password must be at least $1 characters long.",
  },
  {
    pattern: /^Filmdatenbank nicht erreichbar: (.+)$/,
    replace: "Film database unreachable: $1",
  },
  {
    pattern: /^Der Identitätsanbieter ist nicht erreichbar: (.+)$/,
    replace: "Identity provider unreachable: $1",
  },
  {
    pattern: /^Konfiguration nicht lesbar: (.+)$/,
    replace: "Configuration unreadable: $1",
  },
  {
    pattern: /^Aufnahme ist nicht im Index: (.+)$/,
    replace: "Recording is not in the index: $1",
  },
  {
    pattern: /^Keine indizierten Episoden für Serie: (.+)$/,
    replace: "No indexed episodes for series: $1",
  },
  {
    pattern: /^Unbekannte Rolle: (.+)$/,
    replace: "Unknown role: $1",
  },
  {
    pattern: /^Den Benutzer (.+) gibt es schon\.$/,
    replace: "User $1 already exists.",
  },
  {
    pattern: /^Unbekannter Benutzer: (.+)$/,
    replace: "Unknown user: $1",
  },
  {
    pattern:
      /^Der Benutzername (.+) gehört einem lokalen Konto\. Bitte im Identitätsanbieter einen anderen Namen verwenden\.$/,
    replace:
      "Username $1 belongs to a local account. Please use a different name in the identity provider.",
  },
  {
    pattern: /^(\d+) abgelaufene Timer entfernt$/,
    replace: "$1 expired timers removed",
  },
  {
    pattern: /^(\d+) Wurzeln · (\d+) Sender$/,
    replace: "$1 roots · $2 channels",
  },
];

const deFromEnPatterns: PatternRule[] = [
  {
    pattern: /^rule (.+?) matched fields: (.+)$/,
    replace: "Regel $1 traf Felder: $2",
  },
  {
    pattern: /^LLM uncertain \((.+?)\): (.+)$/,
    replace: "LLM unsicher ($1): $2",
  },
  {
    pattern: /^LLM(.*?) \((.+?)\) using (.+?): (.+)$/,
    replace: "LLM$1 ($2) über $3: $4",
  },
  {
    pattern: /^same multi-part broadcast as (.+?), which a rule included$/,
    replace: "gleiche Mehrteiler-Sendung wie $1, die eine Regel aufgenommen hat",
  },
  {
    pattern: /^existing movie log contains '(.+)'$/,
    replace: "vorhandenes Film-Log enthält '$1'",
  },
  {
    pattern: /^an existing copy already matches at (.+)$/,
    replace: "eine vorhandene Kopie passt bereits in $1",
  },
  {
    pattern: /^unknown recording: (.+)$/,
    replace: "unbekannte Aufnahme: $1",
  },
  {
    pattern: /^unknown timer: (.+)$/,
    replace: "unbekannter Timer: $1",
  },
  {
    pattern: /^unknown exclusion: (.+)$/,
    replace: "unbekannter Ausschluss: $1",
  },
  {
    pattern: /^unknown include: (.+)$/,
    replace: "unbekannter Include-Eintrag: $1",
  },
  {
    pattern: /^unknown run: (.+)$/,
    replace: "unbekannter Lauf: $1",
  },
  {
    pattern: /^unknown chat: (.+)$/,
    replace: "unbekannter Chat: $1",
  },
  {
    pattern: /^no (.+?) beside this recording$/,
    replace: "keine $1 neben dieser Aufnahme",
  },
  {
    pattern: /^chat model failed: (.+)$/,
    replace: "Chat-Modell fehlgeschlagen: $1",
  },
  {
    pattern: /^no model answered: (.+)$/,
    replace: "kein Modell hat geantwortet: $1",
  },
  {
    pattern: /^Request failed \((\d+)\)$/,
    replace: "Anfrage fehlgeschlagen ($1)",
  },
];

function applyPatterns(text: string, rules: readonly PatternRule[]): string {
  for (const rule of rules) {
    if (rule.pattern.test(text)) {
      return typeof rule.replace === "string"
        ? text.replace(rule.pattern, rule.replace)
        : text.replace(rule.pattern, rule.replace);
    }
  }
  return text;
}

/**
 * Translates backend-originated messages into the active UI locale.
 * Translates German backend errors into English when `target === "en"`, and
 * English planner/API strings into German when `target === "de"`.
 */
export function translateServerMessage(
  text: string | null | undefined,
  target: Locale,
  uiDeFallback?: Record<string, string>,
): string {
  if (!text) return "";
  if (target === "en") {
    const exact = serverEnFromDe[text];
    if (exact) return exact;
    return applyPatterns(text, enFromDePatterns);
  }
  const exact = serverDeFromEn[text] ?? uiDeFallback?.[text];
  if (exact) return exact;
  return applyPatterns(text, deFromEnPatterns);
}
