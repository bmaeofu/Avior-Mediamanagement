import { useEffect, useState } from "react";

/**
 * The language of the host application decides: it stores its choice in
 * localStorage under this key, and the film database runs inside it on the
 * same origin, so the value is readable here. Without a stored choice the
 * browser language applies - the same rule the host uses.
 */
const LOCALE_KEY = "avior-mediamanagement-locale";

export type Locale = "de" | "en";

const listeners = new Set<() => void>();
let current: Locale = readLocale();

function readLocale(): Locale {
  try {
    const stored = localStorage.getItem(LOCALE_KEY);
    if (stored === "de" || stored === "en") return stored;
  } catch {
    /* localStorage may refuse (private mode); the browser language decides. */
  }
  const language = typeof navigator === "undefined" ? "" : navigator.language || "";
  return language.toLowerCase().startsWith("de") ? "de" : "en";
}

function apply(): void {
  if (typeof document !== "undefined") document.documentElement.lang = current;
}

apply();

/**
 * One place for the language, so every component re-renders when it changes -
 * including from the other window: the host writes the same localStorage key,
 * and the storage event reports it into the iframe.
 */
if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key !== LOCALE_KEY) return;
    current = readLocale();
    apply();
    for (const listener of listeners) listener();
  });
}

/** The current language, without subscribing - for formats, not for text. */
export function currentLocale(): Locale {
  return current;
}

/** The current language, as a reactive value. */
export function useLocale(): Locale {
  const [locale, setLocale] = useState(current);
  useEffect(() => {
    const notify = () => setLocale(current);
    listeners.add(notify);
    return () => {
      listeners.delete(notify);
    };
  }, []);
  return locale;
}

/**
 * Translate one text. The German source is the key, so a missing English
 * entry falls back to German instead of breaking the page.
 */
export function t(key: string): string {
  if (current === "de") return key;
  return EN_TEXTS[key] ?? key;
}

const scoreFormats = {
  de: new Intl.NumberFormat("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
  en: new Intl.NumberFormat("en-GB", { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
};
const voteFormats = {
  de: new Intl.NumberFormat("de-DE"),
  en: new Intl.NumberFormat("en-GB"),
};

export function formatImdb(rating: number | null, votes: number | null): string | null {
  if (rating == null && votes == null) return null;
  const score = rating == null ? "–" : scoreFormats[current].format(rating);
  if (votes == null) return `IMDb ${score}`;
  return `IMDb ${score} (${voteFormats[current].format(votes)} ${t(votes === 1 ? "Stimme" : "Stimmen")})`;
}

/** The English entries; German is the source and needs no table. */
const EN_TEXTS: Record<string, string> = {
  "Filmdatenbank": "Film database",
  "Lädt…": "Loading…",
  "Bitte über die Hauptanwendung anmelden.": "Please sign in through the main application.",
  "Sammlung": "Collection",
  "Listen": "Lists",
  "Daten ergänzen": "Add data",
  "Wartung": "Maintenance",
  "Film": "Film",
  "Serie": "Series",
  "Min.": "min",
  "Laufzeit": "Runtime",
  "Durchschnittsbewertung": "Average rating",
  "TMDb": "TMDb",
  "IMDb": "IMDb",
  "TMDB-Bewertung": "TMDb rating",
  "IMDb-Bewertung": "IMDb rating",
  "IMDb-Stimmen": "IMDb votes",
  "Nur fehlende IMDb-Stimmen ergänzen": "Fill in missing IMDb votes only",
  "Ergänze IMDb-Stimmen …": "Filling in IMDb votes…",
  "Aktualisiert": "Updated",
  "Offen": "Remaining",
  "Aktuelle Lücken:": "Current gaps:",
  "Lade Statistik …": "Loading statistics…",
  "Nur diese Filme in der Sammlung anzeigen": "Show only these films in the collection",
  "Ergänze …": "Filling in…",
  "Auswahl ergänzen": "Fill in the selection",
  "Abbrechen": "Cancel",
  "Fehler": "Error",
  "Fertig": "Done",
  "Abgebrochen": "Aborted",
  "Filmen": "films",
  "Abbruch angefordert – der aktuelle Film wird noch beendet.": "Abort requested – the current film will still finish.",
  "Unbekannter Film": "Unknown film",
  "Ergänzt": "Filled in",
  "Weitere": "Load",
  "laden": "more",
  "Fehlt": "Missing",
  "Filter entfernen": "Remove this filter",
  "Meine Listen": "My lists",
  "Neue Liste…": "New list…",
  "Liste anlegen": "Create list",
  "Noch keine Listen angelegt.": "No lists yet.",
  "Umbenennen": "Rename",
  "Löschen": "Delete",
  "Entfernen": "Remove",
  "Liste ist leer – Film im Detail-Modal hinzufügen.": "This list is empty – add a film from the detail view.",
  "Neuer Name:": "New name:",
  "Titel suchen…": "Search title…",
  "Alle Felder durchsuchen…": "Search all fields…",
  "Alle Genres": "All genres",
  "Genre": "Genre",
  "Medientyp": "Media type",
  "Alle Länder": "All countries",
  "Regisseur suchen…": "Search director…",
  "Schauspieler suchen…": "Search actor…",
  "Benutzerwertung": "User rating",
  "Von": "From",
  "Bis": "To",
  "Leeren": "Clear",
  "Bis darf nicht kleiner als Von sein.": "The upper bound cannot be below the lower bound.",
  "Filme & Serien": "Films & series",
  "Filme": "Films",
  "Serien": "Series",
  "Jeder Status": "Any status",
  "Neu": "New",
  "Schauen": "To watch",
  "Gesehen": "Seen",
  "Kein Interesse": "No interest",
  "Zuletzt hinzugefügt": "Recently added",
  "Titel A–Z": "Title A–Z",
  "Neueste zuerst": "Newest first",
  "Beste Bewertung": "Best rating",
  "Beste TMDb-Bewertung": "Best TMDb rating",
  "Beste IMDb-Bewertung": "Best IMDb rating",
  "Meiste IMDb-Stimmen": "Most IMDb votes",
  "Wenigste IMDb-Stimmen": "Fewest IMDb votes",
  "von": "of",
  "angezeigt": "shown",
  "Sortierung": "Sort order",
  "Kürzeste Laufzeit": "Shortest runtime",
  "Längste Laufzeit": "Longest runtime",
  "+ Film hinzufügen": "+ Add film",
  "Alle anzeigen": "Show all",
  "Keine Filme für diese Auswahl.": "No films for this selection.",
  "Lädt …": "Loading…",
  "Film hinzufügen": "Add film",
  "TMDB-Suche": "TMDb search",
  "Manuell anlegen": "Create manually",
  "Titel bei TMDB suchen…": "Search TMDb for a title…",
  "Suche…": "Searching…",
  "Suchen": "Search",
  "Hinzufügen": "Add",
  "Suche fehlgeschlagen": "Search failed",
  "Hinzufügen fehlgeschlagen": "Could not add",
  "Titel *": "Title *",
  "Jahr": "Year",
  "Genres (kommagetrennt, optional)": "Genres (comma-separated, optional)",
  "Land/Länder (kommagetrennt, optional)": "Country/countries (comma-separated, optional)",
  "Regisseure (kommagetrennt, optional)": "Directors (comma-separated, optional)",
  "Autoren (kommagetrennt, optional)": "Writers (comma-separated, optional)",
  "Schauspieler (eine Zeile pro Person: Name|Rolle, optional)": "Cast (one line per person: Name|Role, optional)",
  "Beschreibung (optional)": "Description (optional)",
  "Zur Sammlung hinzufügen": "Add to the collection",
  "Zur Sammlung hinzugefügt.": "Added to the collection.",
  "Schließen": "Close",
  "Jahr muss eine gültige Jahreszahl sein": "The year must be a valid number",
  "Abspielen": "Play",
  "Datei": "File",
  "Besetzung:": "Cast:",
  "Bilder ausblenden (P)": "Hide pictures (P)",
  "Bilder zeigen (P)": "Show pictures (P)",
  "Meine Bewertung:": "My rating:",
  "Sterne": "stars",
  "Bewertung gespeichert.": "Rating saved.",
  "Status:": "Status:",
  "Status gespeichert.": "Status saved.",
  "Statusdatum:": "Status date:",
  "Datum speichern": "Save date",
  "Ungültiges Datum (TT.MM.JJJJ).": "Invalid date (DD.MM.YYYY).",
  "Statusdatum gespeichert.": "Status date saved.",
  "Vervollständige …": "Filling in…",
  "Fehlende Daten nachtragen": "Fill in missing data",
  "Notiz…": "Note…",
  "Notiz speichern": "Save note",
  "Notiz gespeichert.": "Note saved.",
  "Notiz löschen": "Delete note",
  "Notiz gelöscht.": "Note deleted.",
  "In meinen Listen:": "In my lists:",
  "Noch keine Listen – unter „Listen“ anlegen.": "No lists yet – create one under “Lists”.",
  "Aus Liste entfernt.": "Removed from the list.",
  "Zur Liste hinzugefügt.": "Added to the list.",
  "Keine Lücken gefunden.": "No gaps found.",
  "Kodi-Sync": "Kodi sync",
  "Importiert neue Filme aus der Kodi-Datenbank.": "Imports new films from the Kodi database.",
  "Kodi-Abgleich": "Kodi comparison",
  "Findet movie-db-Einträge, die es in Kodi nicht mehr gibt.": "Finds film database entries that no longer exist in Kodi.",
  "Kodi-Poster": "Kodi posters",
  "Übernimmt lokale Poster aus der Kodi-Datenbank.": "Adopts local posters from the Kodi database.",
  "Schauspielerfotos": "Actor photos",
  "Importiert fehlende Schauspielerfotos aus Kodi.": "Imports missing actor photos from Kodi.",
  "Laufzeiten": "Runtimes",
  "Ergänzt fehlende Laufzeiten aus TMDB.": "Fills in missing runtimes from TMDb.",
  "Dubletten prüfen": "Check duplicates",
  "Zeigt Filme, die mehrfach in der Sammlung liegen.": "Shows films that exist more than once in the collection.",
  "Keine Dubletten gefunden.": "No duplicates found.",
  "Alles abgeglichen — keine Abweichungen.": "Everything matches — no differences.",
  "In Kodi nicht mehr vorhanden (löschbar):": "No longer in Kodi (deletable):",
  "Zusammenzuführen (gleicher Film unter anderer TMDB-ID):": "To merge (same film under another TMDb id):",
  "Vorschläge:": "Suggestions:",
  "Mehrdeutig (nicht automatisch übernommen):": "Ambiguous (not adopted automatically):",
  "Keine passenden TMDB-Einträge gefunden.": "No matching TMDb entries found.",
  "Plot": "Plot",
  "Regie": "Director",
  "Quelle:": "Source:",
  "Manuell hinzugefügt": "Added manually",
  "Kodi": "Kodi",
  "TMDB-Neusuche": "TMDb re-match",
  "Sucht für Filme mit erloschener TMDB-ID einen passenden Eintrag über Titel und Jahr.": "Looks for a matching TMDb entry by title and year for films whose TMDb id expired.",
  "In Kodi nicht mehr vorhanden, aber mit Nutzerdaten (nicht automatisch gelöscht):": "No longer in Kodi, but with user data (not deleted automatically):",
  "Bereinigen": "Clean up",
  "Vorschläge anwenden": "Apply suggestions",
  "Nur Namensraum-Fixes": "Namespace fixes only",
  "Laufzeit:": "Runtime:",
  "Ziel:": "Target:",
  "Genres:": "Genres:",
  "Stimme": "vote",
  "Stimmen": "votes",
  "Land:": "Country:",
  "Regie:": "Director:",
  "Autoren:": "Writers:",
  "In Schauspieler-Filter übernehmen": "Use as actor filter",
  "Durchschnitt:": "Average:",
  "Bewertung": "rating",
  "Bewertungen": "ratings",
  "Nur Einträge, deren Nummer stimmt und die nur im falschen Namensraum liegen — ohne ID-Wechsel.": "Only entries whose number matches and are in the wrong namespace — without changing the ID.",
};
