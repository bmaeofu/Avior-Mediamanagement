import type Database from "better-sqlite3";

export interface MovieView {
  tmdb_id: number;
  titel: string;
  jahr: number | null;
  medientyp: "film" | "serie";
  genres: string[];
  poster_url: string | null;
  overview: string | null;
  land: string[];
  regisseure: string[];
  autoren: string[];
  cast: { name: string; rolle: string }[];
  tmdb_bewertung: number | null;
  tmdb_stimmen: number | null;
  imdb_bewertung: number | null;
  imdb_stimmen: number | null;
  laufzeit_minuten: number | null;
  imdb_id: string | null;
  source: string;
  added_at: string;
  added_by_name: string;
  avg_rating: number | null;
  rating_count: number;
  my_rating: number | null;
  my_status: "schauen" | "gesehen" | "kein_interesse" | null;
  my_note: string | null;
  my_list_ids: number[];
}

/**
 * Movie-Select ohne Nutzerdaten.
 * `fromSql` ersetzt die Quelle (z. B. `FROM collection c JOIN movies m ON m.tmdb_id = c.tmdb_id LEFT JOIN users u ON u.id = c.added_by`
 * oder `FROM list_items c JOIN movies m ON m.tmdb_id = c.tmdb_id JOIN users u ON u.id = <added_by-Subquery>`),
 * `extraWhere`/`params` steuern Filter, `orderBy` die Sortierung.
 * `seite` begrenzt das Ergebnis (LIMIT/OFFSET); ohne Angabe kommt alles zurück.
 * Bewertung, Watch-Status und Notiz kommen aus der Hauptanwendung und werden
 * dort ergänzt; `my_list_ids` bleibt hier, weil Listen hier liegen.
 */
export function listMovieViews(
  db: Database.Database,
  userId: number,
  fromSql: string,
  extraWhere: string[],
  params: Record<string, unknown>,
  orderBy: string,
  seite?: { limit: number; offset: number },
  localPoster?: (files: string[]) => string | null
): MovieView[] {
  const where = extraWhere.length ? "WHERE " + extraWhere.join(" AND ") : "";
  const grenze = seite ? "LIMIT @limit OFFSET @offset" : "";
  const rows = db
    .prepare(
      `SELECT m.tmdb_id, m.titel, m.jahr, m.medientyp, m.genres, m.poster_url, m.overview,
              m.datei_pfade,
              m.land, m.regisseure, m.autoren, m."cast", m.tmdb_bewertung, m.tmdb_stimmen, m.imdb_bewertung, m.imdb_stimmen,
              m.laufzeit_minuten, json_extract(m.tmdb_json, '$.imdb_id') AS imdb_id, m.source,
              c.added_at, u.name AS added_by_name,
              (SELECT json_group_array(list_id) FROM list_items
               WHERE tmdb_id = m.tmdb_id
                 AND list_id IN (SELECT id FROM lists WHERE owner_id = @userId)) AS my_list_ids
       ${fromSql}
       ${where}
       ORDER BY ${orderBy}
       ${grenze}`
    )
    .all({ userId, ...params, ...(seite ?? {}) }) as any[];

  return rows.map((r) => {
    // Ohne gespeichertes Poster neben der Aufnahme nachsehen: Kodi legt
    // "<Name>-poster.jpg" ab, und das Poster fehlt nur in der Datenbank.
    let dateien: string[] = [];
    if (r.poster_url === null && r.datei_pfade && localPoster) {
      try {
        const gespeichert = JSON.parse(r.datei_pfade) as unknown;
        if (Array.isArray(gespeichert)) dateien = gespeichert.filter((pfad): pfad is string => typeof pfad === "string");
      } catch {
        dateien = [];
      }
    }
    const poster = r.poster_url ?? localPoster?.(dateien) ?? null;
    if (poster !== null && poster !== r.poster_url) {
      // Self-heal once: the file beside the recording is the poster this row
      // was missing, and the next view must not search the disk again.
      db.prepare("UPDATE movies SET poster_url = ? WHERE tmdb_id = ? AND poster_url IS NULL").run(
        poster,
        r.tmdb_id
      );
    }
    const { datei_pfade: _ignored, ...rest } = r;
    return {
    ...rest,
    poster_url: poster,
    genres: JSON.parse(r.genres),
    land: JSON.parse(r.land),
    regisseure: JSON.parse(r.regisseure),
    autoren: JSON.parse(r.autoren),
    cast: JSON.parse(r.cast),
    my_list_ids: r.my_list_ids ? JSON.parse(r.my_list_ids) : [],
    // Die Marken ergänzt der Client aus der Hauptanwendung; bis dahin bleibt der
    // Vertrag der Antwort unverändert.
    my_rating: null,
    my_status: null,
    my_note: null,
    avg_rating: null,
    rating_count: 0,
    };
  });
}
