import { beforeEach, describe, expect, it } from "vitest";
import request from "supertest";
import type Database from "better-sqlite3";
import { createApp } from "../src/app.js";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createDb } from "../src/db.js";
import type { Express } from "express";
import { TmdbError } from "../src/tmdb.js";
import type { TmdbClient, TmdbMovie } from "../src/tmdb.js";
import { asAdmin, asUser } from "./helpers.js";

const filme: Record<number, TmdbMovie> = {
  27205: { tmdb_id: 27205, titel: "Inception", jahr: 2010, medientyp: "film", genres: ["Action"], poster_url: null, overview: "Traum", land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
  157336: { tmdb_id: 157336, titel: "Interstellar", jahr: 2014, medientyp: "film", genres: ["Science Fiction"], poster_url: null, overview: "Wurmloch", land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
  1399: { tmdb_id: 1399, titel: "Game of Thrones", jahr: 2011, medientyp: "serie", genres: ["Drama"], poster_url: null, overview: "Drachen", land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
  1234: { tmdb_id: 1234, titel: "Neu A", jahr: 2020, medientyp: "film", genres: [], poster_url: null, overview: null, land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
  1235: { tmdb_id: 1235, titel: "Neu B", jahr: 2021, medientyp: "film", genres: [], poster_url: null, overview: null, land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
  1236: { tmdb_id: 1236, titel: "Neu C", jahr: 2022, medientyp: "film", genres: [], poster_url: null, overview: null, land: [], imdb_id: null, tmdb_bewertung: null, tmdb_stimmen: 0, regisseure: [], autoren: [], cast: [] },
};

const fakeTmdb: TmdbClient = {
  search: async () => [],
  details: async (tmdbId: number, medientyp: "film" | "serie") => {
    const f = filme[tmdbId];
    if (!f) throw new Error("unbekannt");
    return { ...f, medientyp };
  },
};

describe("Sammlung", () => {
  let db: Database.Database;
  let app: Express;
  let anna: Record<string, string>;
  let ben: Record<string, string>;

  beforeEach(async () => {
    db = createDb(":memory:");
    app = createApp(db, fakeTmdb);
    anna = asAdmin({ id: "sub-anna", name: "Anna" });
    ben = asUser({ id: "sub-ben", name: "Ben" });
    await request(app).post("/api/collection").set(anna).send({ tmdb_id: 27205, medientyp: "film" });
    await request(app).post("/api/collection").set(anna).send({ tmdb_id: 157336, medientyp: "film" });
    await request(app).post("/api/collection").set(ben).send({ tmdb_id: 1399, medientyp: "serie" });
  });

  it("zeigt das Kodi-Poster, wenn die Datenbank keins hat", async () => {
    const dir = mkdtempSync(join(tmpdir(), "poster-"));
    const ordner = join(dir, "tv", "FilmeHD3");
    mkdirSync(ordner, { recursive: true });
    writeFileSync(join(ordner, "Inception-poster.jpg"), "poster");
    const mitMedien = createApp(db, fakeTmdb, {
      mediaDir: dir,
      mediaPrefixes: [join(dir, "tv")],
    });
    db.prepare("UPDATE movies SET poster_url = NULL, datei_pfade = ? WHERE tmdb_id = 27205").run(
      JSON.stringify(["/media/tv/FilmeHD3/Inception.mkv"])
    );

    const antwort = await request(mitMedien).get("/api/collection").set(anna);
    const inception = antwort.body.find((m: { tmdb_id: number }) => m.tmdb_id === 27205);

    expect(inception.poster_url).toBe("/media/tv/FilmeHD3/Inception-poster.jpg");
    // Der rohe Dateipfad bleibt ein Internum der Antwort.
    expect(inception.datei_pfade).toBeUndefined();
    // Das Poster wird gespeichert: der naechste Aufruf sucht nicht wieder.
    const gespeichert = db
      .prepare("SELECT poster_url FROM movies WHERE tmdb_id = 27205")
      .get() as { poster_url: string };
    expect(gespeichert.poster_url).toBe("/media/tv/FilmeHD3/Inception-poster.jpg");
  });

  it("paginiert mit limit/offset und liefert Gesamtgenre als Facette", async () => {
    // 3 Filme in der Sammlung, sortiert nach Titel: Game of Thrones, Inception, Interstellar
    const ersteSeite = await request(app)
      .get("/api/collection?sort=titel&limit=2&offset=0")
      .set(anna);
    expect(ersteSeite.body.map((m: { titel: string }) => m.titel)).toEqual(["Game of Thrones", "Inception"]);

    const zweiteSeite = await request(app)
      .get("/api/collection?sort=titel&limit=2&offset=2")
      .set(anna);
    expect(zweiteSeite.body.map((m: { titel: string }) => m.titel)).toEqual(["Interstellar"]);

    const ohneGrenze = await request(app).get("/api/collection?sort=titel").set(anna);
    expect(ohneGrenze.body).toHaveLength(3);

    const gesamt = await request(app).get("/api/collection/count?sort=titel").set(anna);
    expect(gesamt.body.count).toBe(3);

    await request(app).post("/api/collection").set(anna).send({ tmdb_id: 1234, medientyp: "film" });
    await request(app).post("/api/collection").set(anna).send({ tmdb_id: 157336, medientyp: "film" });
    const facets = await request(app).get("/api/collection/facets").set(anna);
    expect(facets.body.genres).toEqual(expect.arrayContaining(["Action", "Drama", "Science Fiction"]));
  });

  it("source: default 'user', 'kodi' erlaubt, ungültig → 400", async () => {
    const defaultSrc = await request(app).post("/api/collection").set(anna).send({ tmdb_id: 1234, medientyp: "film" });
    expect(defaultSrc.status).toBe(201);
    const rowUser = db.prepare("SELECT source FROM movies WHERE tmdb_id = 1234").get() as { source: string } | undefined;
    expect(rowUser?.source).toBe("user");
    const kodi = await request(app).post("/api/collection").set(anna).send({ tmdb_id: 1235, medientyp: "film", source: "kodi" });
    expect(kodi.status).toBe(201);
    const rowKodi = db.prepare("SELECT source FROM movies WHERE tmdb_id = 1235").get() as { source: string } | undefined;
    expect(rowKodi?.source).toBe("kodi");
    const bad = await request(app).post("/api/collection").set(anna).send({ tmdb_id: 27205, medientyp: "film", source: "omdb" });
    expect(bad.status).toBe(400);
    const list = (await request(app).get("/api/collection").set(anna)).body as {
      tmdb_id: number;
      source: string;
    }[];
    expect(list.find((m) => m.tmdb_id === 1235)?.source).toBe("kodi");
    expect(list.find((m) => m.tmdb_id === 1234)?.source).toBe("user");
  });

  it("Bewertungs-Override: tmdb/imdb-Bewertung aus dem Body wird übernommen, ungültig → 400", async () => {
    const ok = await request(app)
      .post("/api/collection")
      .set(anna)
      .send({ tmdb_id: 1236, medientyp: "film", source: "kodi", tmdb_bewertung: 7.5, imdb_bewertung: 8.1, imdb_stimmen: 4321 });
    expect(ok.status).toBe(201);
    const row = db.prepare("SELECT tmdb_bewertung, imdb_bewertung, imdb_stimmen, source FROM movies WHERE tmdb_id = 1236").get() as {
      tmdb_bewertung: number | null;
      imdb_bewertung: number | null;
      imdb_stimmen: number | null;
      source: string;
    };
    expect(row.tmdb_bewertung).toBe(7.5);
    expect(row.imdb_bewertung).toBe(8.1);
    expect(row.imdb_stimmen).toBe(4321);
    expect(row.source).toBe("kodi");
    const bad = await request(app)
      .post("/api/collection")
      .set(anna)
      .send({ tmdb_id: 1236, medientyp: "film", imdb_bewertung: 11 });
    expect(bad.status).toBe(400);
    const badVotes = await request(app)
      .post("/api/collection")
      .set(anna)
      .send({ tmdb_id: 1236, medientyp: "film", imdb_stimmen: -5 });
    expect(badVotes.status).toBe(400);
  });

  it("force_ratings aktualisiert Bewertungen bestehender Filme ohne Duplikat", async () => {
    const upd = await request(app)
      .post("/api/collection?force_ratings=1")
      .set(anna)
      .send({ tmdb_id: 27205, medientyp: "film", imdb_bewertung: 9.9, imdb_stimmen: 999 });
    expect(upd.status).toBe(200);
    const row = db.prepare("SELECT imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id = 27205").get() as {
      imdb_bewertung: number | null;
      imdb_stimmen: number | null;
    };
    expect(row.imdb_bewertung).toBe(9.9);
    expect(row.imdb_stimmen).toBe(999);
    const anzahl = db.prepare("SELECT COUNT(*) AS n FROM collection WHERE tmdb_id = 27205").get() as { n: number };
    expect(anzahl.n).toBe(1); // kein Duplikat
  });

  it("fügt einen Film hinzu (erzeugt movies- und collection-Zeile)", async () => {
    const before = db.prepare("SELECT COUNT(*) AS n FROM movies").get() as { n: number };
    expect(before.n).toBe(3);
    const res = await request(app).post("/api/collection").set(anna).send({ tmdb_id: 157336, medientyp: "film" });
    expect(res.status).toBe(200); // bereits vorhanden
    const after = db.prepare("SELECT COUNT(*) AS n FROM movies").get() as { n: number };
    expect(after.n).toBe(3);
  });

  it("validiert tmdb_id und medientyp", async () => {
    const res1 = await request(app).post("/api/collection").set(anna).send({ tmdb_id: "x", medientyp: "film" });
    expect(res1.status).toBe(400);
    const res2 = await request(app).post("/api/collection").set(anna).send({ tmdb_id: 1, medientyp: "doku" });
    expect(res2.status).toBe(400);
  });

  it("listet alle Filme mit leeren Marken und den Listenzuordnungen", async () => {
    const res = await request(app).get("/api/collection").set(anna);
    expect(res.status).toBe(200);
    const inception = res.body.find((m: any) => m.tmdb_id === 27205);
    expect(inception.avg_rating).toBeNull();
    expect(inception.rating_count).toBe(0);
    expect(inception.my_rating).toBeNull();
    expect(inception.my_status).toBeNull();
    expect(inception.my_note).toBeNull();
    expect(inception.added_by_name).toBe("Anna");
    expect(inception.my_list_ids).toEqual([]);
  });

  it("filtert nach Genre und Medientyp", async () => {
    const genre = await request(app).get("/api/collection?genre=Action").set(anna);
    expect(genre.body.map((m: any) => m.tmdb_id)).toEqual([27205]);
    const typ = await request(app).get("/api/collection?medientyp=serie").set(anna);
    expect(typ.body.map((m: any) => m.tmdb_id)).toEqual([1399]);
  });

  it("combines genre and media type alternatives before counting and paging", async () => {
    db.prepare(`UPDATE movies SET genres = '["Sci-Fi & Fantasy","Drama"]' WHERE tmdb_id = 1399`).run();
    const filters = { genre: " Drama |SciFi||Drama", medientyp: "film|serie", sort: "jahr" };
    const list = await request(app).get("/api/collection").query(filters).set(anna).expect(200);
    expect(list.body.map((movie: TmdbMovie) => movie.tmdb_id)).toEqual([157336, 1399]);
    const page = await request(app).get("/api/collection")
      .query({ ...filters, limit: 1, offset: 1 }).set(anna).expect(200);
    expect(page.body.map((movie: TmdbMovie) => movie.tmdb_id)).toEqual([1399]);
    const count = await request(app).get("/api/collection/count").query(filters).set(anna).expect(200);
    expect(count.body.count).toBe(2);
  });

  it.each([
    ["Action|Drama", "film|unknown", [27205]],
    ["unknown|Drama", "serie", [1399]],
    ["Drama", "unknown", []],
    ["Act", "film", []],
    ["%|unknown", "film|serie", []],
  ] as const)("matches exact alternatives for genre=%s and medientyp=%s", async (genre, medientyp, expected) => {
    const filters = { genre, medientyp };
    const list = await request(app).get("/api/collection").query(filters).set(anna).expect(200);
    expect(list.body.map((movie: TmdbMovie) => movie.tmdb_id)).toEqual(expected);
    const count = await request(app).get("/api/collection/count").query(filters).set(anna).expect(200);
    expect(count.body.count).toBe(expected.length);
  });

  it("filtert mit ids und exclude_ids und sortiert nach order_ids", async () => {
    const nur = await request(app).get("/api/collection?ids=27205,157336").set(anna);
    expect(nur.body.map((m: any) => m.tmdb_id).sort()).toEqual([157336, 27205]);
    expect(nur.body.map((m: any) => m.tmdb_id)).toHaveLength(2);

    const ohne = await request(app).get("/api/collection?exclude_ids=27205").set(anna);
    expect(ohne.body.map((m: any) => m.tmdb_id).sort()).toEqual([1399, 157336]);

    const sortiert = await request(app).get("/api/collection?sort=bewertung&order_ids=157336,27205").set(anna);
    expect(sortiert.body.map((m: any) => m.tmdb_id)).toEqual([157336, 27205, 1399]);

    const count = await request(app).get("/api/collection/count?ids=27205,157336").set(anna);
    expect(count.body).toEqual({ count: 2 });
  });

  it.each(["sci Fi", "Sci-Fi", "SciFi", "Science-Fiction", "Science Fiction"])(
    "finds science fiction films from 2021 through 2025 for %s",
    async (genre) => {
      db.prepare(`UPDATE movies SET jahr = 2021, genres = '["Science Fiction"]' WHERE tmdb_id = 27205`).run();
      db.prepare(`UPDATE movies SET jahr = 2025, genres = '["Sci-Fi"]' WHERE tmdb_id = 157336`).run();
      db.prepare(`UPDATE movies SET jahr = 2023, genres = '["Sci-Fi & Fantasy"]' WHERE tmdb_id = 1399`).run();
      const filters = { genre, jahr_min: 2021, jahr_max: 2025, medientyp: "film" };
      const list = await request(app).get("/api/collection").query(filters).set(anna).expect(200);
      const count = await request(app).get("/api/collection/count").query(filters).set(anna).expect(200);
      expect(list.body.map((movie: TmdbMovie) => movie.tmdb_id).sort((a: number, b: number) => a - b))
        .toEqual([27205, 157336]);
      expect(count.body.count).toBe(2);
      const narrower = await request(app).get("/api/collection/count")
        .query({ ...filters, jahr_min: 2022 }).set(anna).expect(200);
      expect(narrower.body.count).toBe(1);
    }
  );

  it("filtert nach Land, Regisseur und Freitext und liefert Facetten", async () => {
    db.prepare(
      `UPDATE movies SET land = '["Deutschland","USA"]', regisseure = '["Christopher Nolan"]',
       autoren = '["Jonathan Nolan"]', "cast" = '[{"name":"Leonardo DiCaprio","rolle":"Cobb"}]' WHERE tmdb_id = 27205`
    ).run();
    const land = await request(app).get("/api/collection?land=Deutschland").set(anna);
    expect(land.body.map((m: any) => m.tmdb_id)).toContain(27205);
    const reg = await request(app).get("/api/collection?regisseur=Nolan").set(anna);
    expect(reg.body.map((m: any) => m.tmdb_id)).toContain(27205);
    const text = await request(app).get("/api/collection?text=DiCaprio").set(anna);
    expect(text.body.map((m: any) => m.tmdb_id)).toContain(27205);
    const negativ = await request(app).get("/api/collection?text=Ganzanders").set(anna);
    expect(negativ.body.map((m: any) => m.tmdb_id)).not.toContain(27205);
    const facets = await request(app).get("/api/collection/facets").set(anna);
    expect(facets.body.laender).toContain("Deutschland");
    expect(facets.body.regisseure).toContain("Christopher Nolan");
    const film = await request(app).get("/api/collection").set(anna);
    const inception = film.body.find((m: any) => m.tmdb_id === 27205);
    expect(inception.land).toEqual(["Deutschland", "USA"]);
    expect(inception.cast).toEqual([{ name: "Leonardo DiCaprio", rolle: "Cobb" }]);
  });

  describe("person filters", () => {
    beforeEach(() => {
      db.prepare(
        `UPDATE movies SET "cast" = '[{"name":"Leonardo DiCaprio","rolle":"Cobb"}]',
         regisseure = '["Christopher Nolan"]' WHERE tmdb_id = 27205`
      ).run();
      db.prepare(
        `UPDATE movies SET "cast" = '[{"name":"Leonardo"},{"name":"DiCaprio"}]',
         regisseure = '["Christopher","Nolan"]' WHERE tmdb_id = 157336`
      ).run();
    });

    it.each([
      { schauspieler: "Leonardo di caprio" },
      { schauspieler: "LEONARDO   DI\tCAPRIO", regisseur: "christophernolan" },
      { schauspieler: "Leonardo DiCarpio" },
      { schauspieler: "Leonardo DiCapro" },
      { schauspieler: "Leonardo DiCapprio" },
      { regisseur: "Christoper Nolan" },
      { regisseur: "Christopher Nolen" },
    ])("matches a single credit for %j", async (query) => {
      const result = await request(app).get("/api/collection").query(query).set(anna).expect(200);
      expect(result.body.map((m: { tmdb_id: number }) => m.tmdb_id)).toEqual([27205]);
    });

    it.each(["Cobb", "Leonardo%Caprio", "Leonardo DiCapri_", "DiCaprlo", "Leonardo DiKarpo"])(
      "does not match roles, wildcards, mistyped surnames or multiple edits: %s",
      async (schauspieler) => {
        const result = await request(app).get("/api/collection").query({ schauspieler }).set(anna).expect(200);
        expect(result.body).toEqual([]);
      }
    );

    it("does not correct short full names", async () => {
      db.prepare(`UPDATE movies SET regisseure = '["Ang Lee"]' WHERE tmdb_id = 1399`).run();
      const result = await request(app).get("/api/collection").query({ regisseur: "Ang Lea" }).set(anna).expect(200);
      expect(result.body).toEqual([]);
    });

    it("prefers literal partial matches and rejects ambiguous corrections even with other filters", async () => {
      db.prepare(`UPDATE movies SET regisseure = '["Christopher Nolen"]' WHERE tmdb_id = 1399`).run();
      const count = async (regisseur: string, jahr?: number) => {
        const result = await request(app).get("/api/collection/count").query({ regisseur, jahr }).set(anna).expect(200);
        return result.body.count;
      };
      expect(await count("Christopher Nol")).toBe(2);
      expect(await count("Christopher Nolan")).toBe(1);
      expect(await count("Christopher Nolan", 2011)).toBe(0);
      expect(await count("Christopher Nolin", 2010)).toBe(0);
    });

    it("counts repeated credits for the same corrected person before pagination", async () => {
      db.prepare(`UPDATE movies SET regisseure = '["Christopher Nolan"]' WHERE tmdb_id = 157336`).run();
      const query = { regisseur: "Christopher Noaln", sort: "titel", offset: 1, limit: 1 };
      const count = await request(app).get("/api/collection/count").query(query).set(anna).expect(200);
      expect(count.body.count).toBe(2);
      const page = await request(app).get("/api/collection").query(query).set(anna).expect(200);
      expect(page.body.map((m: { tmdb_id: number }) => m.tmdb_id)).toEqual([157336]);
    });
  });

  it("filtert nach Jahr und liefert jahre-Facette", async () => {
    const byJahr = await request(app).get("/api/collection?jahr=2010").set(anna);
    expect(byJahr.body.map((m: any) => m.tmdb_id)).toEqual([27205]); // Inception 2010
    const keinJahr = await request(app).get("/api/collection?jahr=1960").set(anna);
    expect(keinJahr.body).toEqual([]);
    const facets = await request(app).get("/api/collection/facets").set(anna);
    expect(facets.body.jahre).toContain(2010);
    expect(facets.body.jahre).toContain(2011); // Game of Thrones
  });

  it("filtert nach Mindestbewertung (TMDb/IMDb)", async () => {
    db.prepare("UPDATE movies SET tmdb_bewertung = 8.1, imdb_bewertung = 8.6 WHERE tmdb_id = 27205").run();
    db.prepare("UPDATE movies SET tmdb_bewertung = 6.4, imdb_bewertung = 6.1 WHERE tmdb_id = 157336").run();
    db.prepare("UPDATE movies SET tmdb_bewertung = 8.3, imdb_bewertung = NULL WHERE tmdb_id = 1399").run();
    const tmdb = await request(app).get("/api/collection?tmdb_min=8").set(anna);
    expect(tmdb.body.map((m: any) => m.tmdb_id).sort()).toEqual([1399, 27205]);
    const imdb = await request(app).get("/api/collection?imdb_min=8").set(anna);
    expect(imdb.body.map((m: any) => m.tmdb_id)).toEqual([27205]);
  });

  it.each<[string, number[]]>([
    ["jahr_min=2010&jahr_max=2010", [27205]],
    ["jahr_min=2014", [157336]],
    ["jahr_max=2010", [27205]],
    ["jahr_min=1888&jahr_max=2100", [27205, 157336]],
    ["jahr_min=2101&jahr_max=1887", [1399, 27205, 157336]],
    ["jahr_min=2010.5&jahr_max=2013.5", [1399, 27205, 157336]],
    ["tmdb_max=5", [27205]],
    ["imdb_max=5", [27205, 157336]],
    ["tmdb_min=6.4&tmdb_max=6.4", [157336]],
    ["imdb_min=4.8&imdb_max=4.8", [27205]],
    ["tmdb_max=0", [27205]],
    ["imdb_max=0", [157336]],
    ["imdb_stimmen_max=0", [157336]],
    ["imdb_stimmen_min=0", [27205, 157336]],
    ["imdb_stimmen_min=12567&imdb_stimmen_max=12567", [27205]],
    ["imdb_stimmen_min=-1&imdb_stimmen_max=1.5", [1399, 27205, 157336]],
    ["jahr_min=&jahr_max=&tmdb_min=&imdb_min=%20&tmdb_max=%20&imdb_max=&runtime_min=&runtime_max=", [1399, 27205, 157336]],
  ])("filtert Sammlung und Trefferzahl mit inklusiven Grenzen: %s", async (query, expected) => {
    db.prepare("UPDATE movies SET tmdb_bewertung = 0, imdb_bewertung = 4.8, imdb_stimmen = 12567 WHERE tmdb_id = 27205").run();
    db.prepare("UPDATE movies SET tmdb_bewertung = 6.4, imdb_bewertung = 0, imdb_stimmen = 0 WHERE tmdb_id = 157336").run();
    db.prepare("UPDATE movies SET jahr = NULL, tmdb_bewertung = NULL, imdb_bewertung = NULL WHERE tmdb_id = 1399").run();

    const list = await request(app).get(`/api/collection?${query}`).set(anna).expect(200);
    const count = await request(app).get(`/api/collection/count?${query}`).set(anna).expect(200);
    expect(list.body.map((m: { tmdb_id: number }) => m.tmdb_id).sort((a: number, b: number) => a - b)).toEqual(expected);
    expect(count.body.count).toBe(expected.length);
  });

  it("count liefert die Trefferzahl mit denselben Filtern", async () => {
    const alle = await request(app).get("/api/collection/count").set(anna);
    expect(alle.body).toEqual({ count: 3 });
    const gefiltert = await request(app).get("/api/collection/count?genre=Action").set(anna);
    expect(gefiltert.body).toEqual({ count: 1 });
  });

  it("filtert nach Schauspieler und liefert schauspieler-Facette", async () => {
    db.prepare(`UPDATE movies SET "cast" = '[{"name":"Leonardo DiCaprio","rolle":"Cobb"}]' WHERE tmdb_id = 27205`).run();
    const gefiltert = await request(app).get("/api/collection?schauspieler=DiCaprio").set(anna);
    expect(gefiltert.body.map((m: any) => m.tmdb_id)).toContain(27205);
    const facets = await request(app).get("/api/collection/facets").set(anna);
    expect(facets.body.schauspieler).toContain("Leonardo DiCaprio");
  });

  it("filtert nach fehlenden Feldern (fehlt=…, ODER-Verknüpfung)", async () => {
    // 27205 vollständig, 157336 ohne Jahr/Plot/Land, 1399 ohne Land
    db.prepare(`UPDATE movies SET land = '["USA"]' WHERE tmdb_id = 27205`).run();
    db.prepare(`UPDATE movies SET jahr = NULL, overview = NULL, land = '[]' WHERE tmdb_id = 157336`).run();

    const jahr = await request(app).get("/api/collection?fehlt=jahr").set(anna);
    expect(jahr.body.map((m: any) => m.tmdb_id).sort()).toEqual([157336]);

    const land = await request(app).get("/api/collection?fehlt=land").set(anna);
    expect(land.body.map((m: any) => m.tmdb_id).sort()).toEqual([1399, 157336]);

    // ODER: mindestens eines der Felder fehlt
    const beides = await request(app).get("/api/collection?fehlt=jahr,land").set(anna);
    expect(beides.body.map((m: any) => m.tmdb_id).sort()).toEqual([1399, 157336]);

    // kombinierbar mit anderen Filtern
    const kombi = await request(app).get("/api/collection?fehlt=jahr&medientyp=film").set(anna);
    expect(kombi.body.map((m: any) => m.tmdb_id).sort()).toEqual([157336]);

    // count nutzt denselben Filter
    const count = await request(app).get("/api/collection/count?fehlt=jahr").set(anna);
    expect(count.body.count).toBe(1);

    // unbekannte Werte werden ignoriert
    const ungueltig = await request(app).get("/api/collection?fehlt=quatsch").set(anna);
    expect(ungueltig.body.map((m: any) => m.tmdb_id).sort()).toEqual([1399, 157336, 27205]);
  });

  it("sortiert nach TMDb- und IMDb-Bewertung", async () => {
    db.prepare("UPDATE movies SET tmdb_bewertung = 6.0, imdb_bewertung = 6.5 WHERE tmdb_id = 27205").run();
    db.prepare("UPDATE movies SET tmdb_bewertung = 8.0, imdb_bewertung = 5.5 WHERE tmdb_id = 157336").run();
    db.prepare("UPDATE movies SET tmdb_bewertung = 7.0, imdb_bewertung = 8.5 WHERE tmdb_id = 1399").run();
    const tmdb = await request(app).get("/api/collection?sort=tmdb_bewertung").set(anna);
    expect(tmdb.body.map((m: any) => m.tmdb_id)).toEqual([157336, 1399, 27205]);
    const imdb = await request(app).get("/api/collection?sort=imdb_bewertung").set(anna);
    expect(imdb.body.map((m: any) => m.tmdb_id)).toEqual([1399, 27205, 157336]);
  });

  it("enrich: unbekannte TMDB-ID meldet 404 statt Ausfall, Serverfehler melden 502", async () => {
    const db2 = createDb(":memory:");
    const anna = asAdmin({ id: "sub-anna", name: "Anna" });
    // Nutzer zuerst anlegen, damit der Sammlungseintrag einen Besitzer hat
    await request(db2App(db2, new TmdbError("TMDB antwortet mit 404", 404))).get("/api/auth/me").set(anna);
    db2.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast")
       VALUES (424242, 'Altlast', 1990, 'film', '[]', NULL, NULL, '{}', '[]', '[]', '[]', '[]')`
    ).run();
    db2.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (424242, 1)").run();

    const weg = await request(db2App(db2, new TmdbError("TMDB antwortet mit 404", 404)))
      .post("/api/collection/424242/enrich")
      .set(anna);
    expect(weg.status).toBe(404);
    expect(weg.body.error).toContain("nicht vorhanden");

    const ausfall = await request(db2App(db2, new TmdbError("TMDB antwortet mit 503", 503)))
      .post("/api/collection/424242/enrich")
      .set(anna);
    expect(ausfall.status).toBe(502);
    expect(ausfall.body.error).toContain("nicht erreichbar");
  });
  it("entfernen: Admin oder Ersteller, sonst 403", async () => {
    const alsBen = await request(app).delete("/api/collection/27205").set(ben);
    expect(alsBen.status).toBe(403);
    const alsErsteller = await request(app).delete("/api/collection/27205").set(anna);
    expect(alsErsteller.status).toBe(204);
    const weg = await request(app).get("/api/collection").set(anna);
    expect(weg.body.map((m: any) => m.tmdb_id)).not.toContain(27205);
  });

  it.each([
    ["aufsteigend", [0, 9, 100, null]],
    ["absteigend", [100, 9, 0, null]],
  ] as const)("sorts IMDb votes numerically with unknowns last: %s", async (direction, expected) => {
    await request(app).post("/api/collection").set(anna).send({ tmdb_id: 1234, medientyp: "film" });
    db.exec("UPDATE movies SET imdb_stimmen = CASE tmdb_id WHEN 27205 THEN 9 WHEN 157336 THEN 100 WHEN 1234 THEN 0 END");
    const list = await request(app).get(`/api/collection?sort=imdb_stimmen_${direction}`).set(anna).expect(200);
    expect(list.body.map((m: { imdb_stimmen: number | null }) => m.imdb_stimmen)).toEqual(expected);
  });

  it("nennt jedem Film seine Dateipfade", async () => {
    // Der Kodi-Sync schreibt die Pfade; hier reicht ein Eintrag ueber die API.
    db.prepare(
      "UPDATE movies SET datei_pfade = ?, imdb_stimmen = 0 WHERE tmdb_id = 27205"
    ).run(JSON.stringify(["/media/tv/FilmeHD/Inception.mkv"]));
    db.prepare("UPDATE movies SET datei_pfade = ? WHERE tmdb_id = 157336").run('["Interstellar.mkv"]');
    const res = await request(app).get("/api/collection/works").set(asUser());
    expect(res.status).toBe(200);
    const works = res.body.works as { tmdb_id: number; titel: string; pfade: string[] }[];
    const inception = works.find((w) => w.tmdb_id === 27205);
    expect(inception).toMatchObject({ imdb_stimmen: 0 });
    expect(works.find((w) => w.tmdb_id === 157336)).toMatchObject({ imdb_stimmen: null });
    expect(inception!.pfade).toEqual(["/media/tv/FilmeHD/Inception.mkv"]);
  });
});

function db2App(db: Database.Database, fehler: unknown): Express {
  const fake: TmdbClient = {
    search: async () => [],
    details: async () => {
      throw fehler;
    },
  };
  return createApp(db, fake);
}

