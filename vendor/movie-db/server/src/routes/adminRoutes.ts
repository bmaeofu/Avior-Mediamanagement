import { Router } from "express";
import type Database from "better-sqlite3";
import { appendFileSync, mkdirSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { TmdbError, type TmdbClient } from "../tmdb.js";
import type { OmdbClient } from "../omdb.js";
import { asyncHandler, AuthedRequest, requireAdmin } from "../middleware.js";
import { fetchKodiActorPhotos, fetchKodiBestand, fetchKodiPosters, syncKodiMovies, type KodiSyncConfig } from "../kodiSync.js";
import { klassifiziereAbgleich, type KodiBestand } from "../kodiAbgleich.js";
import { sammleVorschlaege, type RematchEintrag, type RematchTreffer } from "../tmdbRematch.js";

/** Titel, die kein echter Filmtitel sind: leer oder der Kodi-Import-Platzhalter. */
function istPlatzhalterTitel(titel: string | null): boolean {
  return !titel?.trim() || titel.trim() === "Unbekannter Titel";
}

const ENRICH_LOG = "/data/logs/enrich.log";function logEnrich(event: Record<string, unknown>): void {
  mkdirSync("/data/logs", { recursive: true });
  appendFileSync(ENRICH_LOG, JSON.stringify({ zeit: new Date().toISOString(), ...event }) + "\n", "utf8");
}

function validImdbId(id: unknown): id is string {
  return typeof id === "string" && /^tt\d+$/.test(id);
}

async function backfillVotes(db: Database.Database, tmdb: TmdbClient, omdb: OmdbClient | undefined, limit: number) {
  const storedId = "CASE WHEN json_valid(tmdb_json) THEN json_extract(tmdb_json, '$.imdb_id') END";
  const rows = db.prepare<[], { tmdb_id: number; imdb_id: string | null; imdb_bewertung: number }>(
    `SELECT tmdb_id, ${storedId} AS imdb_id, imdb_bewertung FROM movies
     WHERE medientyp = 'film' AND imdb_bewertung IS NOT NULL AND imdb_stimmen IS NULL`
  ).all();
  // Recheck identity and eligibility after the network calls without holding a write lock.
  const save = db.prepare(
    `UPDATE movies SET imdb_stimmen = ?
     WHERE tmdb_id = ? AND medientyp = 'film' AND imdb_bewertung = ?
       AND imdb_stimmen IS NULL AND ${storedId} IS ?`
  );
  const failed: { tmdb_id: number; error: string }[] = [];
  let updated = 0;
  let calls = 0;
  for (const row of rows) {
    if (!omdb || calls >= limit) break;
    try {
      let id = row.imdb_id;
      if (!validImdbId(id)) {
        if (row.tmdb_id <= 0) continue;
        id = (await tmdb.details(row.tmdb_id, "film")).imdb_id;
      }
      if (validImdbId(id)) {
        calls++;
        const votes = (await omdb.rating(id))?.stimmen;
        if (votes != null && Number.isSafeInteger(votes) && votes >= 0) {
          updated += save.run(votes, row.tmdb_id, row.imdb_bewertung, row.imdb_id).changes;
        }
      }
    } catch (err) {
      failed.push({ tmdb_id: row.tmdb_id, error: err instanceof Error ? err.message : "unbekannt" });
    }
    await delay(120);
  }
  return { updated, failed, offen: rows.length - updated };
}

export function createAdminRouter(db: Database.Database, tmdb: TmdbClient, omdb?: OmdbClient): Router {
  const router = Router();
  router.use(requireAdmin);

  /** Validiert {alt, neu}-Paare für TMDB-ID-Korrekturen. */
  function validiereFixes(input: unknown): { alt: number; neu: number }[] {
    if (!Array.isArray(input)) return [];
    return input.filter(
      (f): f is { alt: number; neu: number } =>
        f !== null &&
        typeof f === "object" &&
        typeof (f as { alt?: unknown }).alt === "number" &&
        Number.isInteger((f as { alt: number }).alt) &&
        typeof (f as { neu?: unknown }).neu === "number" &&
        Number.isInteger((f as { neu: number }).neu) &&
        (f as { alt: number }).alt > 0 &&
        (f as { neu: number }).neu > 0 &&
        (f as { alt: number }).alt !== (f as { neu: number }).neu
    );
  }

  /**
   * Führt validierte TMDB-ID-Korrekturen aus: verschiebt Nutzerdaten und legt den
   * Eintrag unter der neuen ID an (bzw. führt ihn mit einem bestehenden zusammen).
   */
  function fuehreFixesAus(fixes: { alt: number; neu: number }[]): {
    alt: number;
    neu: number;
    status: string;
    merge?: boolean;
  }[] {
    const copyMovie = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json,
                          land, regisseure, autoren, "cast", tmdb_bewertung, tmdb_stimmen, imdb_bewertung, imdb_stimmen, laufzeit_minuten, source, zuletzt_aktualisiert)
       SELECT @neu, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json,
              land, regisseure, autoren, "cast", tmdb_bewertung, tmdb_stimmen, imdb_bewertung, imdb_stimmen, laufzeit_minuten, source, zuletzt_aktualisiert
       FROM movies WHERE tmdb_id = @alt`
    );
    const exists = db.prepare("SELECT 1 FROM movies WHERE tmdb_id = ?");
    const existsCol = db.prepare("SELECT 1 FROM collection WHERE tmdb_id = ?");
    const mvList = db.prepare(
      "INSERT OR IGNORE INTO list_items (list_id, tmdb_id) SELECT list_id, ? FROM list_items WHERE tmdb_id = ?"
    );
    const delList = db.prepare("DELETE FROM list_items WHERE tmdb_id = ?");
    const mvCol = db.prepare("UPDATE collection SET tmdb_id = ? WHERE tmdb_id = ?");
    const delCol = db.prepare("DELETE FROM collection WHERE tmdb_id = ?");
    const delMovie = db.prepare("DELETE FROM movies WHERE tmdb_id = ?");
    // Beim Merge (Ziel existiert): Platzhalter-Titel des Zieleintrags aus dem alten Eintrag füllen
    const uebernehmeTitel = db.prepare(
      `UPDATE movies SET titel = (SELECT titel FROM movies WHERE tmdb_id = @alt)
       WHERE tmdb_id = @neu AND (TRIM(titel) = '' OR titel = 'Unbekannter Titel')
         AND TRIM((SELECT titel FROM movies WHERE tmdb_id = @alt)) <> ''`
    );

    const results: { alt: number; neu: number; status: string; merge?: boolean }[] = [];
    const apply = db.transaction(() => {
      for (const f of fixes) {
        if (!exists.get(f.alt)) {
          results.push({ alt: f.alt, neu: f.neu, status: "alt_nicht_gefunden" });
          continue;
        }
        const merge = Boolean(exists.get(f.neu));
        if (!merge) copyMovie.run({ neu: f.neu, alt: f.alt });
        else uebernehmeTitel.run({ neu: f.neu, alt: f.alt });

        mvList.run(f.neu, f.alt);
        delList.run(f.alt);

        if (existsCol.get(f.neu)) {
          delCol.run(f.alt);
        } else {
          mvCol.run(f.neu, f.alt);
        }
        delMovie.run(f.alt);
        results.push({ alt: f.alt, neu: f.neu, status: "ok", merge });
      }
    });
    apply();
    return results;
  }

  const updateEnriched = db.prepare(
    `UPDATE movies SET land = ?, regisseure = ?, autoren = ?, "cast" = ?, tmdb_bewertung = ?, tmdb_stimmen = ?,
     imdb_bewertung = ?, imdb_stimmen = ?, laufzeit_minuten = ?, zuletzt_aktualisiert = datetime('now')
     WHERE tmdb_id = ?`
  );

  /**
   * Reichert Bestandsfilme (positive tmdb_id) mit Regisseuren/Autoren/Cast/Ländern an.
   * Ohne force: nur noch nicht angereicherte (land = '[]'); mit ?force=1: alle (überschreibt).
   */
  router.post(
    "/backfill",
    asyncHandler(async (req, res) => {
      const force = req.query.force === "1";
      const omdbLimitRaw = Number(req.query.omdb_limit);
      const omdbLimit = Number.isFinite(omdbLimitRaw) ? omdbLimitRaw : Infinity;
      if (req.query.votes_only === "1") {
        res.json(await backfillVotes(db, tmdb, omdb, omdbLimit));
        return;
      }
      const rows = db
        .prepare(
          force
            ? "SELECT tmdb_id, medientyp, land, imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id > 0"
            : "SELECT tmdb_id, medientyp, land, imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id > 0 AND (land = '[]' OR imdb_bewertung IS NULL)"
        )
        .all() as {
        tmdb_id: number;
        medientyp: "film" | "serie";
        land: string;
        imdb_bewertung: number | null;
        imdb_stimmen: number | null;
      }[];
      const updated: number[] = [];
      const failed: { tmdb_id: number; error: string }[] = [];
      let omdbCalls = 0;
      for (const row of rows) {
        try {
          const m = await tmdb.details(row.tmdb_id, row.medientyp);
          const useOmdb = omdb !== undefined && omdbCalls < omdbLimit;
          const omdbData = useOmdb ? await omdb!.rating(m.imdb_id) : null;
          if (useOmdb) omdbCalls++;
          // Bei erreichtem OMDb-Budget die vorhandenen IMDb-Werte erhalten (nicht überschreiben)
          const imdb_bewertung = omdbData?.bewertung ?? row.imdb_bewertung;
          const imdb_stimmen = omdbData?.stimmen ?? row.imdb_stimmen;
          updateEnriched.run(
            JSON.stringify(m.land),
            JSON.stringify(m.regisseure),
            JSON.stringify(m.autoren),
            JSON.stringify(m.cast),
            m.tmdb_bewertung,
            m.tmdb_stimmen,
            imdb_bewertung,
            imdb_stimmen,
            m.laufzeit_minuten,
            row.tmdb_id
          );
          updated.push(row.tmdb_id);
        } catch (err) {
          failed.push({ tmdb_id: row.tmdb_id, error: err instanceof Error ? err.message : "unbekannt" });
        }
        await new Promise((resolve) => setTimeout(resolve, 120));
      }
      res.json({ updated: updated.length, failed, offen: rows.length - updated.length });
    })
  );
  router.post(
    "/runtime-backfill",
    asyncHandler(async (req, res) => {
      const runtimes = (req.body ?? {}).runtimes;
      if (!Array.isArray(runtimes) || runtimes.length > 20000) {
        res.status(400).json({ error: "runtimes: Array mit maximal 20000 Einträgen erforderlich" });
        return;
      }
      const valid = runtimes.filter(
        (row: unknown): row is { tmdb_id: number; laufzeit_minuten: number } =>
          row !== null &&
          typeof row === "object" &&
          typeof (row as { tmdb_id?: unknown }).tmdb_id === "number" &&
          Number.isInteger((row as { tmdb_id: number }).tmdb_id) &&
          (row as { tmdb_id: number }).tmdb_id > 0 &&
          typeof (row as { laufzeit_minuten?: unknown }).laufzeit_minuten === "number" &&
          Number.isInteger((row as { laufzeit_minuten: number }).laufzeit_minuten) &&
          (row as { laufzeit_minuten: number }).laufzeit_minuten > 0
      );
      const updateRuntime = db.prepare(
        "UPDATE movies SET laufzeit_minuten = ?, zuletzt_aktualisiert = datetime('now') WHERE tmdb_id = ?"
      );
      let updated = 0;
      const apply = db.transaction(() => {
        for (const row of valid) updated += updateRuntime.run(row.laufzeit_minuten, row.tmdb_id).changes;
      });
      apply();
      res.json({ erhalten: runtimes.length, gültig: valid.length, aktualisiert: updated });
    })
  );

  router.post(
    "/runtime-backfill-tmdb",
    asyncHandler(async (_req, res) => {
      const rows = db.prepare(
        "SELECT tmdb_id, medientyp FROM movies WHERE tmdb_id > 0 AND laufzeit_minuten IS NULL"
      ).all() as { tmdb_id: number; medientyp: "film" | "serie" }[];
      const updated: number[] = [];
      const failed: { tmdb_id: number; error: string }[] = [];
      const updateRuntime = db.prepare(
        "UPDATE movies SET laufzeit_minuten = ?, zuletzt_aktualisiert = datetime('now') WHERE tmdb_id = ? AND laufzeit_minuten IS NULL"
      );
      for (const row of rows) {
        try {
          const movie = await tmdb.details(row.tmdb_id, row.medientyp);
          if (movie.laufzeit_minuten !== null) {
            updateRuntime.run(movie.laufzeit_minuten, row.tmdb_id);
            updated.push(row.tmdb_id);
          }
        } catch (err) {
          failed.push({ tmdb_id: row.tmdb_id, error: err instanceof Error ? err.message : "unbekannt" });
        }
        await new Promise((resolve) => setTimeout(resolve, 120));
      }
      res.json({ geprüft: rows.length, aktualisiert: updated.length, ohne_laufzeit: rows.length - updated.length, fehlgeschlagen: failed });
    })
  );
  /**
   * Übernimmt Schauspieler-Fotos (Name → Bildquelle) aus einer externen Quelle (Kodi art-Tabelle).
   * bild: entweder vollständige http(s)-URL oder lokaler Pfad relativ zum gemounteten Medien-Ordner (beginnt mit '/').
   */
  router.post(
    "/actors",
    asyncHandler(async (req, res) => {
      const list = (req.body ?? {}).actors;
      if (!Array.isArray(list) || list.length > 2000) {
        res.status(400).json({ error: "actors: Array (max. 2000 Einträge) erforderlich" });
        return;
      }
      const ok = list.every(
        (a: unknown) =>
          a !== null &&
          typeof a === "object" &&
          typeof (a as any).name === "string" &&
          (a as any).name.trim().length > 0 &&
          typeof (a as any).bild === "string" &&
          ((a as any).bild.startsWith("http") || (a as any).bild.startsWith("/"))
      );
      if (!ok) {
        res.status(400).json({ error: "Jeder Eintrag braucht name (String) und bild (http-URL oder lokaler Pfad)" });
        return;
      }
      const upsert = db.prepare(
        `INSERT INTO actors (name, bild, zuletzt_aktualisiert) VALUES (?, ?, datetime('now'))
         ON CONFLICT(name) DO UPDATE SET bild = excluded.bild, zuletzt_aktualisiert = datetime('now')`
      );
      for (const a of list as { name: string; bild: string }[]) {
        upsert.run(a.name.trim(), a.bild);
      }
      res.json({ imported: list.length });
    })
  );

  /**
   * Übernimmt vollständige Kodi-Filmdatensätze (ohne TMDB-Abruf).
   * body: { movies: [...] }
   */
  router.post(
    "/kodi-import",
    asyncHandler(async (req, res) => {
      const movies = (req.body ?? {}).movies;
      if (!Array.isArray(movies) || movies.length > 500) {
        res.status(400).json({ error: "movies: Array mit maximal 500 Einträgen erforderlich" });
        return;
      }

      interface KodiMovieInput {
        tmdb_id: number;
        titel: string;
        jahr: number | null;
        medientyp: "film" | "serie";
        genres: string[];
        land: string[];
        regisseure: string[];
        autoren: string[];
        cast: { name: string; rolle: string }[];
        overview: string | null;
        poster_url: string | null;
        tmdb_bewertung: number | null;
        tmdb_stimmen: number | null;
        imdb_bewertung: number | null;
        imdb_stimmen: number | null;
        imdb_id: string | null;
        laufzeit_minuten: number | null;
      }

      const isStringArr = (v: unknown): v is string[] =>
        Array.isArray(v) && v.every((x) => typeof x === "string");
      const isCast = (v: unknown): v is { name: string; rolle: string }[] =>
        Array.isArray(v) &&
        v.every(
          (x) =>
            x !== null &&
            typeof x === "object" &&
            typeof (x as { name?: unknown }).name === "string" &&
            typeof (x as { rolle?: unknown }).rolle === "string"
        );
      const isNumOrNull = (v: unknown): v is number | null => v === null || (typeof v === "number" && Number.isFinite(v));
      const isRating = (v: unknown): v is number | null =>
        v === null || (typeof v === "number" && v >= 0 && v <= 10);

      const valid: KodiMovieInput[] = [];
      for (const m of movies) {
        if (m === null || typeof m !== "object") continue;
        const o = m as Record<string, unknown>;
        const tmdb_id = o.tmdb_id;
        const titel = o.titel;
        const medientyp = o.medientyp;
        if (typeof tmdb_id !== "number" || !Number.isInteger(tmdb_id) || tmdb_id <= 0) continue;
        if (typeof titel !== "string" || titel.trim().length === 0) continue;
        if (medientyp !== "film" && medientyp !== "serie") continue;
        if (!isStringArr(o.genres) || !isStringArr(o.land) || !isStringArr(o.regisseure) || !isStringArr(o.autoren)) continue;
        if (!isCast(o.cast)) continue;
        if (o.overview !== null && typeof o.overview !== "string") continue;
        if (o.poster_url !== null && typeof o.poster_url !== "string") continue;
        if (!isRating(o.tmdb_bewertung) || !isRating(o.imdb_bewertung)) continue;
        if (!isNumOrNull(o.tmdb_stimmen) || !isNumOrNull(o.imdb_stimmen)) continue;
        if (o.imdb_id !== null && typeof o.imdb_id !== "string") continue;
        if (o.jahr !== null && (typeof o.jahr !== "number" || !Number.isInteger(o.jahr))) continue;
        if (o.laufzeit_minuten !== null && (typeof o.laufzeit_minuten !== "number" || !Number.isInteger(o.laufzeit_minuten) || o.laufzeit_minuten <= 0)) continue;
        valid.push({
          tmdb_id,
          titel: titel.trim(),
          jahr: o.jahr as number | null,
          medientyp,
          genres: o.genres as string[],
          land: o.land as string[],
          regisseure: o.regisseure as string[],
          autoren: o.autoren as string[],
          cast: o.cast as { name: string; rolle: string }[],
          overview: o.overview as string | null,
          poster_url: o.poster_url as string | null,
          tmdb_bewertung: o.tmdb_bewertung as number | null,
          tmdb_stimmen: o.tmdb_stimmen as number | null,
          imdb_bewertung: o.imdb_bewertung as number | null,
          imdb_stimmen: o.imdb_stimmen as number | null,
          imdb_id: o.imdb_id as string | null,
          laufzeit_minuten: o.laufzeit_minuten as number | null,
        });
      }

      const upsert = db.prepare(
        `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json,
                            land, regisseure, autoren, "cast", tmdb_bewertung, tmdb_stimmen, imdb_bewertung, imdb_stimmen, laufzeit_minuten, source)
         VALUES (@tmdb_id, @titel, @jahr, @medientyp, @genres, @poster_url, @overview, @tmdb_json,
                 @land, @regisseure, @autoren, @cast, @tmdb_bewertung, @tmdb_stimmen, @imdb_bewertung, @imdb_stimmen, @laufzeit_minuten, 'kodi')
         ON CONFLICT(tmdb_id) DO UPDATE SET
           titel = excluded.titel, jahr = excluded.jahr, medientyp = excluded.medientyp,
           genres = excluded.genres, poster_url = excluded.poster_url, overview = excluded.overview,
           tmdb_json = excluded.tmdb_json, land = excluded.land, regisseure = excluded.regisseure,
           autoren = excluded.autoren, "cast" = excluded.cast, tmdb_bewertung = excluded.tmdb_bewertung,
           tmdb_stimmen = excluded.tmdb_stimmen, imdb_bewertung = excluded.imdb_bewertung,
           imdb_stimmen = excluded.imdb_stimmen, laufzeit_minuten = excluded.laufzeit_minuten, zuletzt_aktualisiert = datetime('now')`
      );
      const inCollection = db.prepare("SELECT 1 FROM collection WHERE tmdb_id = ?");
      const addCollection = db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (?, ?)");

      const admin = (req as AuthedRequest).user.id;

      const imported: number[] = [];
      const skipped: number[] = [];
      const apply = db.transaction(() => {
        for (const m of valid) {
          if (inCollection.get(m.tmdb_id)) {
            skipped.push(m.tmdb_id);
            continue;
          }
          upsert.run({
            tmdb_id: m.tmdb_id,
            titel: m.titel,
            jahr: m.jahr,
            medientyp: m.medientyp,
            genres: JSON.stringify(m.genres),
            poster_url: m.poster_url,
            overview: m.overview,
            tmdb_json: JSON.stringify({ imdb_id: m.imdb_id }),
            land: JSON.stringify(m.land),
            regisseure: JSON.stringify(m.regisseure),
            autoren: JSON.stringify(m.autoren),
            cast: JSON.stringify(m.cast),
            tmdb_bewertung: m.tmdb_bewertung,
            tmdb_stimmen: m.tmdb_stimmen,
            imdb_bewertung: m.imdb_bewertung,
            imdb_stimmen: m.imdb_stimmen,
            laufzeit_minuten: m.laufzeit_minuten,
          });
          addCollection.run(m.tmdb_id, admin);
          imported.push(m.tmdb_id);
        }
      });
      apply();
      res.json({ erhalten: movies.length, gültig: valid.length, importiert: imported.length, übersprungen: skipped.length, fehlerhaft: movies.length - valid.length });
    })
  );

  /**
   * Liest alle Kodi-Filme (mit TMDb-ID) direkt aus der Kodi-MySQL und importiert
   * die in movie-db fehlenden Filme vollständig ohne TMDB-Abruf.
   */
  router.post(
    "/kodi-full-sync",
    asyncHandler(async (_req, res) => {
      const kodiCfg: KodiSyncConfig = {
        host: process.env.KODI_DB_HOST ?? "192.168.178.75",
        port: Number(process.env.KODI_DB_PORT ?? 3306),
        database: process.env.KODI_DB_NAME ?? "MyVideos131",
        user: process.env.KODI_DB_USER ?? "root",
        password: process.env.KODI_DB_PASSWORD ?? "kodi-db",
      };
      try {
        const result = await syncKodiMovies(db, kodiCfg);
        res.json(result);
      } catch (err) {
        console.error("Kodi-Sync fehlgeschlagen:", err);
        res.status(502).json({ error: "Kodi-Datenbank nicht erreichbar" });
      }
    })
  );

  /**
   * Ergänzt fehlende Felder aus TMDB/OMDb (ohne vorhandene Kodi-Werte zu überschreiben).
   * ?omdb_limit=N begrenzt OMDb-Aufrufe/Tag.
   */
  /**
   * Meldet Dubletten-Verdachtsfälle: gleiche IMDb-ID (belastbar) sowie gleicher Titel+Jahr (Heuristik).
   */
  router.get(
    "/duplicates",
    asyncHandler(async (_req, res) => {
      const rows = db
        .prepare(
          `SELECT m.tmdb_id, m.titel, m.jahr, m.medientyp, m.source,
                  json_extract(m.tmdb_json, '$.imdb_id') AS imdb_id
           FROM movies m JOIN collection c ON c.tmdb_id = m.tmdb_id
           WHERE m.tmdb_id > 0 ORDER BY m.tmdb_id`
        )
        .all() as {
        tmdb_id: number;
        titel: string;
        jahr: number | null;
        medientyp: string;
        source: string;
        imdb_id: string | null;
      }[];

      const nachImdb = new Map<string, typeof rows>();
      for (const r of rows) {
        if (!r.imdb_id) continue;
        const liste = nachImdb.get(r.imdb_id) ?? [];
        liste.push(r);
        nachImdb.set(r.imdb_id, liste);
      }

      const normalisiere = (s: string): string =>
        s.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "");
      const nachTitel = new Map<string, typeof rows>();
      for (const r of rows) {
        if (!r.jahr || normalisiere(r.titel) === "") continue;
        const key = `${normalisiere(r.titel)}|${r.jahr}`;
        const liste = nachTitel.get(key) ?? [];
        liste.push(r);
        nachTitel.set(key, liste);
      }

      res.json({
        imdb_gruppen: [...nachImdb.entries()]
          .filter(([, liste]) => liste.length > 1)
          .map(([imdb_id, eintraege]) => ({ imdb_id, eintraege })),
        titel_jahr_gruppen: [...nachTitel.values()]
          .filter((liste) => liste.length > 1)
          .map((eintraege) => ({ titel: eintraege[0].titel, jahr: eintraege[0].jahr, eintraege })),
      });
    })
  );

  router.get(
    "/enrich-preview",
    asyncHandler(async (_req, res) => {
      const row = db
        .prepare(
          `SELECT
             COUNT(*) AS gesamt,
             SUM(jahr IS NULL) AS jahr,
             SUM(poster_url IS NULL) AS poster,
             SUM(overview IS NULL) AS overview,
             SUM(land = '[]') AS land,
             SUM(regisseure = '[]') AS regisseure,
             SUM(autoren = '[]') AS autoren,
             SUM("cast" = '[]') AS cast,
             SUM(imdb_bewertung IS NULL) AS imdb_bewertung,
             SUM(laufzeit_minuten IS NULL) AS laufzeit
           FROM movies WHERE tmdb_id > 0`
        )
        .get() as Record<string, number | null>;
      res.json(Object.fromEntries(Object.entries(row).map(([key, value]) => [key, value ?? 0])));
    })
  );

  router.post(
    "/enrich",
    asyncHandler(async (req, res) => {
      let aborted = false;
      res.on("close", () => {
        if (!res.writableEnded) aborted = true;
      });
      const omdbLimitRaw = Number(req.query.omdb_limit);
      const omdbLimit = Number.isFinite(omdbLimitRaw) ? omdbLimitRaw : Infinity;
      const allowedFields = ["jahr", "poster", "overview", "land", "regisseure", "autoren", "cast", "imdb_bewertung", "laufzeit"] as const;
      const requestedFields = Array.isArray(req.body?.fields) ? req.body.fields.filter((field: unknown): field is (typeof allowedFields)[number] => typeof field === "string" && allowedFields.includes(field as (typeof allowedFields)[number])) : [];
      const selectedFields = new Set<(typeof allowedFields)[number]>(requestedFields.length ? requestedFields : [...allowedFields]);
      const rows = db
        .prepare(
          `SELECT tmdb_id, titel, medientyp, jahr, poster_url, overview, land, regisseure, autoren, "cast",
                  tmdb_bewertung, tmdb_stimmen, imdb_bewertung, imdb_stimmen, laufzeit_minuten, tmdb_fehler
           FROM movies WHERE tmdb_id > 0`
        )
        .all()
        .filter((row) => {
          const value = row as {
            titel: string | null; jahr: number | null; poster_url: string | null; overview: string | null; land: string;
            regisseure: string; autoren: string; cast: string; imdb_bewertung: number | null; laufzeit_minuten: number | null;
          };
          return istPlatzhalterTitel(value.titel) || [...selectedFields].some((field) =>
            field === "jahr" ? value.jahr === null :
            field === "poster" ? value.poster_url === null :
            field === "overview" ? value.overview === null :
            field === "land" ? value.land === "[]" :
            field === "regisseure" ? value.regisseure === "[]" :
            field === "autoren" ? value.autoren === "[]" :
            field === "cast" ? value.cast === "[]" :
            field === "imdb_bewertung" ? value.imdb_bewertung === null : value.laufzeit_minuten === null
          );
        }) as {
          tmdb_id: number; titel: string | null; medientyp: "film" | "serie"; jahr: number | null; poster_url: string | null; overview: string | null;
          land: string; regisseure: string; autoren: string; cast: string; tmdb_bewertung: number | null; tmdb_stimmen: number | null;
          imdb_bewertung: number | null; imdb_stimmen: number | null; laufzeit_minuten: number | null;
          tmdb_fehler: string | null;
        }[];
      logEnrich({ event: "start", gesamt: rows.length, felder: [...selectedFields] });

      const update = db.prepare(
        `UPDATE movies SET jahr = ?, poster_url = ?, overview = ?, land = ?, regisseure = ?, autoren = ?, "cast" = ?,
                          tmdb_bewertung = ?, tmdb_stimmen = ?, imdb_bewertung = ?, imdb_stimmen = ?, laufzeit_minuten = ?,
                          titel = ?, zuletzt_aktualisiert = datetime('now')
         WHERE tmdb_id = ?`
      );

      let enriched = 0;
      let omdbCalls = 0;
      const failed: { tmdb_id: number; error: string }[] = [];

      // Fortschritt streamen (NDJSON), damit das User-Script Live-Ausgabe zeigt
      res.setHeader("Content-Type", "application/json; charset=utf-8");
      res.flushHeaders();
      res.write(JSON.stringify({ status: "start", gesamt: rows.length }) + "\n");

      let i = 0;
      for (const row of rows) {
        if (aborted) break;
        i++;
        try {
          const m = await tmdb.details(row.tmdb_id, row.medientyp);

          const jahr = selectedFields.has("jahr") ? row.jahr ?? m.jahr : row.jahr;
          const titel = istPlatzhalterTitel(row.titel) ? m.titel?.trim() || row.titel : row.titel;
          const poster_url = selectedFields.has("poster") ? row.poster_url ?? m.poster_url : row.poster_url;
          const overview = selectedFields.has("overview") ? row.overview ?? m.overview : row.overview;
          const land = selectedFields.has("land") && row.land === "[]" ? JSON.stringify(m.land) : row.land;
          const regisseure = selectedFields.has("regisseure") && row.regisseure === "[]" ? JSON.stringify(m.regisseure) : row.regisseure;
          const autoren = selectedFields.has("autoren") && row.autoren === "[]" ? JSON.stringify(m.autoren) : row.autoren;
          const cast = selectedFields.has("cast") && row.cast === "[]" ? JSON.stringify(m.cast) : row.cast;
          const tmdb_bewertung = row.tmdb_bewertung ?? m.tmdb_bewertung;
          const tmdb_stimmen = row.tmdb_stimmen ?? m.tmdb_stimmen;
          const laufzeit_minuten = selectedFields.has("laufzeit") ? row.laufzeit_minuten ?? m.laufzeit_minuten : row.laufzeit_minuten;

          let imdb_bewertung = row.imdb_bewertung;
          let imdb_stimmen = row.imdb_stimmen;
          if (selectedFields.has("imdb_bewertung") && imdb_bewertung === null && omdb !== undefined && omdbCalls < omdbLimit) {
            const omdbData = await omdb.rating(m.imdb_id);
            omdbCalls++;
            if (omdbData) {
              imdb_bewertung = omdbData.bewertung;
              imdb_stimmen = omdbData.stimmen;
            }
          }

          update.run(
            jahr,
            poster_url,
            overview,
            land,
            regisseure,
            autoren,
            cast,
            tmdb_bewertung,
            tmdb_stimmen,
            imdb_bewertung,
            imdb_stimmen,
            laufzeit_minuten,
            titel,
            row.tmdb_id
          );
          if (row.tmdb_fehler === "404") db.prepare("UPDATE movies SET tmdb_fehler = NULL WHERE tmdb_id = ?").run(row.tmdb_id);
          enriched++;
          logEnrich({ event: "film", position: i, gesamt: rows.length, tmdb_id: row.tmdb_id, titel: row.titel?.trim() || "Unbekannter Titel", ergänzt: enriched });
        } catch (err) {
          const error = err instanceof Error ? err.message : "unbekannt";
          if (err instanceof TmdbError && err.status === 404) {
            db.prepare("UPDATE movies SET tmdb_fehler = '404' WHERE tmdb_id = ?").run(row.tmdb_id);
          }
          failed.push({ tmdb_id: row.tmdb_id, error });
          logEnrich({ event: "error", position: i, tmdb_id: row.tmdb_id, titel: row.titel?.trim() || "Unbekannter Titel", error });
        }
        await new Promise((resolve) => setTimeout(resolve, 120));

        res.write(
          JSON.stringify({
            status: "progress",
            verarbeitet: i,
            gesamt: rows.length,
            ergänzt: enriched,
            aktuell: { tmdb_id: row.tmdb_id, titel: row.titel?.trim() || "Unbekannter Titel" },
            felder: [...selectedFields],
          }) + "\n"
        );
      }
      if (aborted) {
        logEnrich({ event: "aborted", geprüft: i, ergänzt: enriched, fehlgeschlagen: failed.length, omdb_calls: omdbCalls });
        res.end(JSON.stringify({ status: "aborted", geprüft: i, ergänzt: enriched, fehlgeschlagen: failed, omdb_calls: omdbCalls }) + "\n");
        return;
      }
      logEnrich({ event: "done", geprüft: rows.length, ergänzt: enriched, fehlgeschlagen: failed.length, omdb_calls: omdbCalls });
      res.end(JSON.stringify({ status: "done", geprüft: rows.length, ergänzt: enriched, fehlgeschlagen: failed, omdb_calls: omdbCalls }) + "\n");
    })
  );

  /**
   * Korrigiert falsche TMDb-IDs (Reassignment inkl. FK-Tabellen).
   * body: { fixes: [{ alt: number, neu: number }] }
   * Ist `neu` bereits vorhanden, werden die Daten des falschen Eintrags zusammengeführt.
   */
  router.post(
    "/fix-tmdb-ids",
    asyncHandler(async (req, res) => {
      const fixes = (req.body ?? {}).fixes;
      if (!Array.isArray(fixes) || fixes.length > 500) {
        res.status(400).json({ error: "fixes: Array mit max. 500 {alt, neu}-Einträgen erforderlich" });
        return;
      }
      const valid = validiereFixes(fixes);

      res.json({ fixes: fuehreFixesAus(valid) });
    })
  );

  /**
   * Gleicht movie-db-Einträge mit source="kodi" gegen den aktuellen Kodi-Bestand ab.
   * Meldet vorhandene Filme, Merge-Vorschläge (gleiche IMDb-ID, andere TMDB-ID) und Waisen.
   */
  router.get(
    "/kodi-reconcile",
    asyncHandler(async (_req, res) => {
      const kodiCfg: KodiSyncConfig = {
        host: process.env.KODI_DB_HOST ?? "192.168.178.75",
        port: Number(process.env.KODI_DB_PORT ?? 3306),
        database: process.env.KODI_DB_NAME ?? "MyVideos131",
        user: process.env.KODI_DB_USER ?? "root",
        password: process.env.KODI_DB_PASSWORD ?? "kodi-db",
      };

      const eintraege = db
        .prepare(
          `SELECT m.tmdb_id, m.titel, m.jahr,
                  json_extract(m.tmdb_json, '$.imdb_id') AS imdb_id,
                  (EXISTS (SELECT 1 FROM list_items li WHERE li.tmdb_id = m.tmdb_id)) AS nutzerdaten
           FROM movies m JOIN collection c ON c.tmdb_id = m.tmdb_id
           WHERE m.source = 'kodi' AND m.tmdb_id > 0
           ORDER BY m.titel`
        )
        .all() as { tmdb_id: number; titel: string; jahr: number | null; imdb_id: string | null; nutzerdaten: number }[];

      let bestand: KodiBestand;
      try {
        bestand = await fetchKodiBestand(kodiCfg);
      } catch (err) {
        console.error("Kodi-Abgleich fehlgeschlagen:", err);
        res.status(502).json({ error: "Kodi-Datenbank nicht erreichbar" });
        return;
      }

      const bericht = klassifiziereAbgleich(
        eintraege.map((e) => ({ ...e, nutzerdaten: Boolean(e.nutzerdaten) })),
        bestand
      );
      res.json(bericht);
    })
  );

  /**
   * Bereinigt nach dem Abgleich: führt Merges aus und löscht Waisen.
   * Waisen mit Nutzerdaten werden nie gelöscht, sondern zurückgemeldet.
   * body: { merges?: [{ alt, neu }], deletes?: number[] }
   */
  router.post(
    "/kodi-reconcile",
    asyncHandler(async (req, res) => {
      const body = (req.body ?? {}) as { merges?: unknown; deletes?: unknown };
      const merges = validiereFixes(body.merges);
      const deletes = Array.isArray(body.deletes)
        ? body.deletes.filter(
            (id): id is number => typeof id === "number" && Number.isInteger(id) && id > 0
          )
        : [];
      if (deletes.length > 500) {
        res.status(400).json({ error: "deletes: max. 500 Einträge" });
        return;
      }

      const hatNutzerdaten = db.prepare(
        `SELECT (EXISTS (SELECT 1 FROM list_items li WHERE li.tmdb_id = @id)) AS n`
      );
      const delCol = db.prepare("DELETE FROM collection WHERE tmdb_id = ?");
      const delMovie = db.prepare("DELETE FROM movies WHERE tmdb_id = ?");

      const geloescht: number[] = [];
      const uebersprungen: number[] = [];
      const apply = db.transaction(() => {
        for (const id of deletes) {
          const row = hatNutzerdaten.get({ id }) as { n: number } | undefined;
          if (row?.n) {
            uebersprungen.push(id);
            continue;
          }
          const colChanges = delCol.run(id).changes;
          const movieChanges = delMovie.run(id).changes;
          if (colChanges + movieChanges > 0) geloescht.push(id);
        }
      });
      apply();

      res.json({
        merges: fuehreFixesAus(merges),
        geloescht,
        uebersprungen_nutzerdaten: uebersprungen,
      });
    })
  );

  /**
   * Sucht für Filme, deren TMDB-ID nicht mehr existiert (tmdb_fehler = '404'),
   * einen passenden Eintrag über Titel und Jahr — Filme und Serien.
   * Liefert Vorschläge (Namensraum oder neue ID), unklare Fälle und erfolglose.
   */
  const veralteteEintraege = (): RematchEintrag[] =>
    db
      .prepare(
        `SELECT m.tmdb_id, m.titel, m.jahr FROM movies m
         JOIN collection c ON c.tmdb_id = m.tmdb_id
         WHERE m.tmdb_id > 0 AND m.tmdb_fehler = '404' ORDER BY m.titel`
      )
      .all() as RematchEintrag[];

  const rematchBericht = () =>
    sammleVorschlaege(veralteteEintraege(), async (titel) => {
      // TMDB erlaubt ~50 Anfragen/s; ein kurzer Abstand ist unauffällig genug
      await new Promise((resolve) => setTimeout(resolve, 120));
      const gefunden = await tmdb.search(titel);
      return gefunden.map(
        (m): RematchTreffer => ({ id: m.tmdb_id, titel: m.titel, jahr: m.jahr, medientyp: m.medientyp })
      );
    });

  router.get(
    "/tmdb-rematch",
    asyncHandler(async (_req, res) => {
      res.json(await rematchBericht());
    })
  );

  /**
   * Wendet ausgewählte Vorschläge an: gleiche ID → nur der medientyp,
   * andere ID → Umzug inkl. Nutzerdaten. Nur für Einträge mit tmdb_fehler = '404'.
   * body: { vorschlaege: [{ alt, neu, medientyp }] }
   */
  router.post(
    "/tmdb-rematch",
    asyncHandler(async (req, res) => {
      // nur_medientyp: die sichere Teilmenge selbst ermitteln und anwenden
      // (gleiche ID, nur der Namensraum war falsch — kein Kodi-Abgleich nötig)
      const nurMedientyp = (req.body ?? {}).nur_medientyp === true;
      const eingabe = nurMedientyp
        ? (await rematchBericht()).vorschlaege.filter((v) => v.alt === v.neu)
        : (req.body ?? {}).vorschlaege;
      const vorschlaege = Array.isArray(eingabe)
        ? eingabe.filter(
            (v): v is { alt: number; neu: number; medientyp: "film" | "serie" } =>
              v !== null &&
              typeof v === "object" &&
              typeof (v as { alt?: unknown }).alt === "number" &&
              Number.isInteger((v as { alt: number }).alt) &&
              typeof (v as { neu?: unknown }).neu === "number" &&
              Number.isInteger((v as { neu: number }).neu) &&
              ((v as { medientyp?: unknown }).medientyp === "film" || (v as { medientyp?: unknown }).medientyp === "serie")
          )
        : [];
      if (vorschlaege.length > 500) {
        res.status(400).json({ error: "vorschlaege: max. 500 Einträge" });
        return;
      }

      const istVeraltet = db.prepare("SELECT 1 FROM movies WHERE tmdb_id = ? AND tmdb_fehler = '404'");
      const setzeTyp = db.prepare(
        "UPDATE movies SET medientyp = ?, tmdb_fehler = NULL, zuletzt_aktualisiert = datetime('now') WHERE tmdb_id = ?"
      );

      const uebersprungen: number[] = [];
      const typGeaendert: number[] = [];
      const merges: { alt: number; neu: number }[] = [];
      for (const v of vorschlaege) {
        if (!istVeraltet.get(v.alt)) {
          uebersprungen.push(v.alt);
          continue;
        }
        if (v.alt === v.neu) {
          setzeTyp.run(v.medientyp, v.alt);
          typGeaendert.push(v.alt);
        } else {
          merges.push({ alt: v.alt, neu: v.neu });
        }
      }

      const mergeErgebnis = merges.length > 0 ? fuehreFixesAus(merges) : [];
      for (const ergebnis of mergeErgebnis) {
        if (ergebnis.status !== "ok") continue;
        const v = vorschlaege.find((x) => x.alt === ergebnis.alt);
        if (v) setzeTyp.run(v.medientyp, ergebnis.neu);
      }

      res.json({ typ_geaendert: typGeaendert, merges: mergeErgebnis, uebersprungen });
    })
  );

  /**
   * Setzt das Produktionsland (land) für Filme aus externen Metadaten (z. B. .txt/.log).
   * body: { land: [{ tmdb_id: number, land: string[] }] }
   */
  router.post(
    "/set-land",
    asyncHandler(async (req, res) => {
      const items = (req.body ?? {}).land;
      if (!Array.isArray(items) || items.length > 2000) {
        res.status(400).json({ error: "land: Array mit max. 2000 Einträgen erforderlich" });
        return;
      }
      const valid = items.filter(
        (it): it is { tmdb_id: number; land: string[] } =>
          it !== null &&
          typeof it === "object" &&
          typeof (it as { tmdb_id?: unknown }).tmdb_id === "number" &&
          Number.isInteger((it as { tmdb_id: number }).tmdb_id) &&
          (it as { tmdb_id: number }).tmdb_id > 0 &&
          Array.isArray((it as { land?: unknown }).land) &&
          (it as { land: unknown[] }).land.every((x) => typeof x === "string" && x.trim().length > 0)
      );
      const update = db.prepare(
        "UPDATE movies SET land = ?, zuletzt_aktualisiert = datetime('now') WHERE tmdb_id = ?"
      );
      let updated = 0;
      const apply = db.transaction(() => {
        for (const it of valid) {
          const changes = update.run(JSON.stringify(it.land.map((l) => l.trim())), it.tmdb_id).changes;
          if (changes > 0) updated++;
        }
      });
      apply();
      res.json({ erhalten: items.length, gültig: valid.length, aktualisiert: updated });
    })
  );

  /**
   * Synchronisiert lokale Kodi-Poster für alle positiven Einträge. Lokale /media-URLs
   * haben Vorrang; vorhandene TMDB-URLs bleiben Fallback, wenn Kodi kein Poster liefert.
   */
  router.post(
    "/enrich-posters",
    asyncHandler(async (_req, res) => {
      const kodiCfg: KodiSyncConfig = {
        host: process.env.KODI_DB_HOST ?? "192.168.178.75",
        port: Number(process.env.KODI_DB_PORT ?? 3306),
        database: process.env.KODI_DB_NAME ?? "MyVideos131",
        user: process.env.KODI_DB_USER ?? "root",
        password: process.env.KODI_DB_PASSWORD ?? "kodi-db",
      };
      const rows = db
        .prepare("SELECT tmdb_id FROM movies WHERE tmdb_id > 0")
        .all() as { tmdb_id: number }[];

      res.setHeader("Content-Type", "application/json; charset=utf-8");
      res.flushHeaders();
      res.write(JSON.stringify({ status: "start", gesamt: rows.length }) + "\n");

      let posters: Map<number, string>;
      try {
        posters = await fetchKodiPosters(kodiCfg, rows.map((r) => r.tmdb_id));
      } catch (err) {
        console.error("Kodi-Poster-Abruf fehlgeschlagen:", err);
        res.end(JSON.stringify({ status: "done", error: "Kodi-Datenbank nicht erreichbar" }) + "\n");
        return;
      }

      const update = db.prepare(
        "UPDATE movies SET poster_url = ?, zuletzt_aktualisiert = datetime('now') WHERE tmdb_id = ?"
      );
      let updated = 0;
      let i = 0;
      const apply = db.transaction(() => {
        for (const row of rows) {
          i++;
          const url = posters.get(row.tmdb_id);
          if (url && update.run(url, row.tmdb_id).changes > 0) updated++;
          if (i % 50 === 0) {
            res.write(JSON.stringify({ status: "progress", verarbeitet: i, gesamt: rows.length, aktualisiert: updated }) + "\n");
          }
        }
      });
      apply();
      res.end(JSON.stringify({ status: "done", geprüft: rows.length, aktualisiert: updated }) + "\n");
    })
  );

  /**
   * Importiert fehlende Schauspieler-Fotos aus der Kodi-art-Tabelle in die actors-Tabelle.
   */
  router.post(
    "/enrich-actors",
    asyncHandler(async (_req, res) => {
      const kodiCfg: KodiSyncConfig = {
        host: process.env.KODI_DB_HOST ?? "192.168.178.75",
        port: Number(process.env.KODI_DB_PORT ?? 3306),
        database: process.env.KODI_DB_NAME ?? "MyVideos131",
        user: process.env.KODI_DB_USER ?? "root",
        password: process.env.KODI_DB_PASSWORD ?? "kodi-db",
      };

      res.setHeader("Content-Type", "application/json; charset=utf-8");
      res.flushHeaders();
      res.write(JSON.stringify({ status: "start" }) + "\n");

      let photos: { name: string; bild: string }[];
      try {
        photos = await fetchKodiActorPhotos(kodiCfg);
      } catch (err) {
        console.error("Kodi-Actor-Abruf fehlgeschlagen:", err);
        res.end(JSON.stringify({ status: "done", error: "Kodi-Datenbank nicht erreichbar" }) + "\n");
        return;
      }

      // Nur fehlende Namen einfügen (bestehende nicht überschreiben)
      const insert = db.prepare(
        "INSERT OR IGNORE INTO actors (name, bild, zuletzt_aktualisiert) VALUES (?, ?, datetime('now'))"
      );
      let imported = 0;
      let i = 0;
      const apply = db.transaction(() => {
        for (const p of photos) {
          i++;
          if (insert.run(p.name, p.bild).changes > 0) imported++;
          if (i % 500 === 0) {
            res.write(JSON.stringify({ status: "progress", verarbeitet: i, gesamt: photos.length, importiert: imported }) + "\n");
          }
        }
      });
      apply();
      res.end(JSON.stringify({ status: "done", geprüft: photos.length, importiert: imported }) + "\n");
    })
  );

  return router;
}
