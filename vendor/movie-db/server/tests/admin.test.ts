import { beforeEach, describe, expect, it, vi } from "vitest";
import request from "supertest";
import type Database from "better-sqlite3";
import { createApp } from "../src/app.js";
import type { Express } from "express";
import { createDb } from "../src/db.js";
import type { OmdbClient } from "../src/omdb.js";
import type { TmdbClient } from "../src/tmdb.js";
import { asAdmin, asUser } from "./helpers.js";

describe("Admin-Backfill", () => {
  let db: Database.Database;
  let app: Express;
  let admin: Record<string, string>;
  let ben: Record<string, string>;
  let enriched: boolean;
  let suchTreffer: Record<string, { tmdb_id: number; titel: string; jahr: number; medientyp: "film" | "serie" }[]> = {};

  const fakeTmdb: TmdbClient = {
    search: async (q: string) =>
      (suchTreffer[q] ?? []).map((t) => ({
        tmdb_id: t.tmdb_id,
        titel: t.titel,
        jahr: t.jahr,
        medientyp: t.medientyp,
        genres: [],
        poster_url: null,
        overview: null,
        land: [],
        regisseure: [],
        autoren: [],
        cast: [],
        imdb_id: null,
        tmdb_bewertung: null,
        tmdb_stimmen: 0,
      })),
    details: async (tmdbId: number, medientyp: "film" | "serie") => ({
      tmdb_id: tmdbId,
      titel: "Testfilm",
      jahr: 2020,
      medientyp,
      genres: ["Action"],
      poster_url: null,
      overview: null,
      land: enriched ? ["Deutschland"] : [],
      regisseure: enriched ? ["Regisseur A"] : [],
      autoren: enriched ? ["Autor A"] : [],
      cast: enriched ? [{ name: "Schauspieler A", rolle: "Rolle A" }] : [],
      imdb_id: enriched ? "tt1234567" : null,
      tmdb_bewertung: enriched ? 7.5 : null,
      tmdb_stimmen: enriched ? 100 : 0,
    }),
  };

  const fakeOmdb: OmdbClient = {
    rating: vi.fn(async (imdbId: string | null) => (imdbId ? { bewertung: 8.2, stimmen: 12345 } : null)),
  };

  beforeEach(async () => {
    enriched = false;
    suchTreffer = {};
    db = createDb(":memory:");
    app = createApp(db, fakeTmdb, { omdb: fakeOmdb });
    admin = asAdmin({ id: "sub-anna", name: "Anna" });
    ben = asUser({ id: "sub-ben", name: "Ben" });
    await request(app).post("/api/collection").set(admin).send({ tmdb_id: 27205, medientyp: "film" });
    await request(app).post("/api/collection/custom").set(admin).send({ titel: "Ohne TMDB", medientyp: "film" });
  });

  it.each(["", "?votes_only=1"])("requires an admin for backfill%s", async (query) => {
    await request(app).post(`/api/admin/backfill${query}`).expect(401);
    await request(app).post(`/api/admin/backfill${query}`).set(ben).expect(403);
  });

  it("fills votes only for rated films without a count, using stored IMDb IDs first", async () => {
    db.exec(`
      UPDATE movies SET imdb_bewertung = 6.5, tmdb_json = '{"imdb_id":"tt1375666"}',
        zuletzt_aktualisiert = '2000-01-01' WHERE tmdb_id = 27205;
      INSERT INTO movies (tmdb_id, titel, medientyp, tmdb_json, imdb_bewertung, imdb_stimmen) VALUES
        (1, 'Known zero', 'film', '{}', 7, 0),
        (2, 'Series', 'serie', '{}', 8, NULL),
        (3, 'Unrated', 'film', '{}', NULL, NULL);
    `);
    const all = db.prepare("SELECT * FROM movies ORDER BY tmdb_id");
    const before = all.all() as { tmdb_id: number; imdb_stimmen: number | null }[];
    const details = vi.fn(fakeTmdb.details);
    const rating = vi.fn(async () => ({ bewertung: 9, stimmen: 0 }));
    const server = createApp(db, { ...fakeTmdb, details }, { omdb: { rating } });
    const url = "/api/admin/backfill?votes_only=1&force=1";
    const result = await request(server).post(url).set(admin).expect(200);
    expect(result.body).toEqual({ updated: 1, failed: [], offen: 0 });
    expect(details).not.toHaveBeenCalled();
    expect(rating).toHaveBeenCalledWith("tt1375666");
    before.find((row) => row.tmdb_id === 27205)!.imdb_stimmen = 0;
    expect(all.all()).toEqual(before);
    expect((await request(server).post(url).set(admin)).body.updated).toBe(0);
    expect(rating).toHaveBeenCalledTimes(1);
  });

  it("uses TMDb details only when needed and leaves unavailable counts open", async () => {
    db.exec("UPDATE movies SET imdb_bewertung = 6.5 WHERE tmdb_id = 27205");
    const rating = vi.fn(async (_id: string | null) => ({ bewertung: 8, stimmen: null }));
    const server = createApp(db, fakeTmdb, { omdb: { rating } });
    const url = "/api/admin/backfill?votes_only=1";
    await request(server).post(url).set(admin).expect(200);
    expect(rating).not.toHaveBeenCalled();
    enriched = true;
    await request(server).post(`${url}&omdb_limit=0`).set(admin).expect(200);
    expect(rating).not.toHaveBeenCalled();
    const result = await request(server).post(url).set(admin).expect(200);
    expect(result.body).toEqual({ updated: 0, failed: [], offen: 1 });
    expect(rating).toHaveBeenCalledWith("tt1234567");
    expect(db.prepare("SELECT imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id = 27205").get())
      .toEqual({ imdb_bewertung: 6.5, imdb_stimmen: null });
  });

  it("does not overwrite votes saved while OMDb was responding", async () => {
    db.exec("UPDATE movies SET imdb_bewertung = 6.5 WHERE tmdb_id = 27205");
    enriched = true;
    const server = createApp(db, fakeTmdb, { omdb: {
      rating: async () => {
        db.exec("UPDATE movies SET imdb_stimmen = 42 WHERE tmdb_id = 27205");
        return { bewertung: 7, stimmen: 100 };
      },
    } });
    const result = await request(server).post("/api/admin/backfill?votes_only=1").set(admin).expect(200);
    expect(result.body.updated).toBe(0);
    expect(db.prepare("SELECT imdb_stimmen FROM movies WHERE tmdb_id = 27205").get()).toEqual({ imdb_stimmen: 42 });
  });

  it("reichert TMDB-Filme an, überspringt Custom-Einträge, idempotent", async () => {
    enriched = true;
    const first = await request(app).post("/api/admin/backfill").set(admin);
    expect(first.status).toBe(200);
    expect(first.body.updated).toBe(1); // nur tmdb 27205, Custom (-1) übersprungen
    const row = db.prepare('SELECT land, regisseure, autoren, "cast", tmdb_bewertung, tmdb_stimmen, imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id = 27205').get() as {
      land: string;
      regisseure: string;
      autoren: string;
      cast: string;
    };
    expect(JSON.parse(row.land)).toEqual(["Deutschland"]);
    expect(JSON.parse(row.regisseure)).toEqual(["Regisseur A"]);
    expect(JSON.parse(row.cast)).toEqual([{ name: "Schauspieler A", rolle: "Rolle A" }]);
    expect(row.tmdb_bewertung).toBe(7.5);
    expect(row.tmdb_stimmen).toBe(100);
    expect(row.imdb_bewertung).toBe(8.2);
    expect(row.imdb_stimmen).toBe(12345);
    const custom = db.prepare("SELECT land FROM movies WHERE tmdb_id < 0").get() as { land: string };
    expect(JSON.parse(custom.land)).toEqual([]);
    const second = await request(app).post("/api/admin/backfill").set(admin);
    expect(second.body.updated).toBe(0); // idempotent
  });

  it("omdb_limit begrenzt die OMDb-Aufrufe und erhält vorhandene IMDb-Werte", async () => {
    enriched = true;
    db.prepare("UPDATE movies SET imdb_bewertung = 6.6, imdb_stimmen = 42 WHERE tmdb_id = 27205").run();
    const res = await request(app).post("/api/admin/backfill?omdb_limit=0").set(admin);
    expect(res.status).toBe(200);
    expect(res.body.updated).toBe(1); // TMDB-Daten werden trotzdem angereichert
    const row = db.prepare('SELECT imdb_bewertung, imdb_stimmen FROM movies WHERE tmdb_id = 27205').get() as {
      imdb_bewertung: number | null;
      imdb_stimmen: number | null;
    };
    expect(row.imdb_bewertung).toBe(6.6); // vorhandene Werte bleiben erhalten
    expect(row.imdb_stimmen).toBe(42);
  });

  it("skip_omdb beim Hinzufügen lässt imdb_bewertung leer", async () => {
    enriched = true;
    const res = await request(app)
      .post("/api/collection?skip_omdb=1")
      .set(admin)
      .send({ tmdb_id: 157336, medientyp: "film" });
    expect(res.status).toBe(201);
    const row = db.prepare('SELECT imdb_bewertung FROM movies WHERE tmdb_id = 157336').get() as { imdb_bewertung: number | null };
    expect(row.imdb_bewertung).toBeNull();
  });

  it("dubletten: meldet gleiche IMDb-ID und gleichen Titel+Jahr, nur für Admins", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast")
       VALUES (?, ?, ?, 'film', '[]', NULL, 'Plot', ?, '[]', '[]', '[]', '[]')`
    );
    const inSammlung = db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (?, 1)");
    einfuegen.run(9001, "Es", 1966, JSON.stringify({ imdb_id: "tt0059153" }));
    einfuegen.run(9002, "Es (Neuscan)", 1966, JSON.stringify({ imdb_id: "tt0059153" }));
    einfuegen.run(9003, "Einzelstück", 2001, JSON.stringify({ imdb_id: "tt9999999" }));
    einfuegen.run(9004, "Doppelter Titel", 2004, JSON.stringify({}));
    einfuegen.run(9005, "Doppelter Titel", 2004, JSON.stringify({}));
    // Restzeilen ohne Sammlungseintrag dürfen nicht als Dublette erscheinen
    einfuegen.run(9006, "Es (Restzeile)", 1966, JSON.stringify({ imdb_id: "tt0059153" }));
    einfuegen.run(9007, "Es (Restzeile 2)", 1966, JSON.stringify({ imdb_id: "tt0059153" }));
    for (const id of [9001, 9002, 9003, 9004, 9005]) inSammlung.run(id);

    expect((await request(app).get("/api/admin/duplicates").set(ben)).status).toBe(403);

    const res = await request(app).get("/api/admin/duplicates").set(admin);
    expect(res.status).toBe(200);
    const imdbGruppe = res.body.imdb_gruppen.find((g: any) => g.imdb_id === "tt0059153");
    expect(imdbGruppe.eintraege.map((e: any) => e.tmdb_id).sort()).toEqual([9001, 9002]);
    expect(res.body.imdb_gruppen.every((g: any) => g.eintraege.length > 1)).toBe(true);
    expect(res.body.imdb_gruppen.every((g: any) => g.eintraege.every((e: any) => e.tmdb_id !== 9006 && e.tmdb_id !== 9007))).toBe(true);

    const titelGruppe = res.body.titel_jahr_gruppen.find((g: any) => g.titel === "Doppelter Titel");
    expect(titelGruppe.jahr).toBe(2004);
    expect(titelGruppe.eintraege.map((e: any) => e.tmdb_id).sort()).toEqual([9004, 9005]);
  });

  it("fix-tmdb-ids: Merge übernimmt Platzhalter-Titel des alten Eintrags", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast")
       VALUES (?, ?, 1966, 'film', '[]', NULL, 'Plot', ?, '[]', '[]', '[]', '[]')`
    );
    einfuegen.run(9101, "Es", JSON.stringify({ imdb_id: "tt0059153" }));
    einfuegen.run(9102, "Unbekannter Titel", JSON.stringify({ imdb_id: "tt0059153" }));
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9101, 1)").run();
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9102, 1)").run();

    const res = await request(app)
      .post("/api/admin/fix-tmdb-ids")
      .set(admin)
      .send({ fixes: [{ alt: 9101, neu: 9102 }] });
    expect(res.status).toBe(200);
    expect(res.body.fixes[0]).toMatchObject({ alt: 9101, neu: 9102, status: "ok", merge: true });

    const ueberlebt = db.prepare("SELECT titel FROM movies WHERE tmdb_id = 9102").get() as { titel: string };
    expect(ueberlebt.titel).toBe("Es");
    expect(db.prepare("SELECT COUNT(*) n FROM movies WHERE tmdb_id = 9101").get()).toEqual({ n: 0 });
  });

  it("fix-tmdb-ids: Merge überschreibt einen vorhandenen echten Titel nicht", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast")
       VALUES (?, ?, 1966, 'film', '[]', NULL, 'Plot', ?, '[]', '[]', '[]', '[]')`
    );
    einfuegen.run(9201, "Alter Titel", JSON.stringify({ imdb_id: "tt111" }));
    einfuegen.run(9202, "Richtiger Titel", JSON.stringify({ imdb_id: "tt111" }));
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9201, 1)").run();
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9202, 1)").run();

    await request(app).post("/api/admin/fix-tmdb-ids").set(admin).send({ fixes: [{ alt: 9201, neu: 9202 }] });
    const ueberlebt = db.prepare("SELECT titel FROM movies WHERE tmdb_id = 9202").get() as { titel: string };
    expect(ueberlebt.titel).toBe("Richtiger Titel");
  });

  it("enrich: ersetzt Platzhaltertitel durch den TMDB-Titel", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json,
                           land, regisseure, autoren, "cast", imdb_bewertung, laufzeit_minuten)
       VALUES (?, ?, 2022, 'film', '[]', 'https://bild', 'Plot', '{}',
               '["Deutschland"]', '["Regie"]', '["Autor"]', '[{"name":"N","rolle":"R"}]', 7.0, 90)`
    );
    einfuegen.run(9100, "Unbekannter Titel");
    einfuegen.run(9101, "Echter Titel");
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9100, 1)").run();
    db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (9101, 1)").run();

    const res = await request(app)
      .post("/api/admin/enrich")
      .set(admin)
      .send({ fields: ["jahr"] })
      .buffer(true)
      .parse((response, callback) => {
        let text = "";
        response.on("data", (chunk: Buffer) => {
          text += chunk.toString();
        });
        response.on("end", () => callback(null, text));
      });
    expect(res.status).toBe(200);

    const platzhalter = db.prepare("SELECT titel FROM movies WHERE tmdb_id = 9100").get() as { titel: string };
    expect(platzhalter.titel).toBe("Testfilm");
    const echt = db.prepare("SELECT titel FROM movies WHERE tmdb_id = 9101").get() as { titel: string };
    expect(echt.titel).toBe("Echter Titel");
  });

  it("actors-Import: UPSERT und Validierung", async () => {
    const ok = await request(app)
      .post("/api/admin/actors")
      .set(admin)
      .send({
        actors: [
          { name: "Leonardo DiCaprio", bild: "https://image.tmdb.org/t/p/original/x.jpg" },
          { name: "Gila von Weitershausen", bild: "/media/FilmeHD7/.actors/Gila_von_Weitershausen.jpg" },
        ],
      });
    expect(ok.status).toBe(200);
    expect(ok.body.imported).toBe(2);
    const bad = await request(app)
      .post("/api/admin/actors")
      .set(admin)
      .send({ actors: [{ name: "X", bild: "javascript:alert(1)" }] });
    expect(bad.status).toBe(400);
    const nochmal = await request(app)
      .post("/api/admin/actors")
      .set(admin)
      .send({ actors: [{ name: "Leonardo DiCaprio", bild: "https://neu" }] });
    expect(nochmal.status).toBe(200);
    const row = db.prepare("SELECT bild FROM actors WHERE name = 'Leonardo DiCaprio'").get() as { bild: string };
    expect(row.bild).toBe("https://neu"); // UPSERT
  });

  it("enrich: normaler Lauf endet mit done und füllt nur gewählte Felder", async () => {
    enriched = true;
    const res = await request(app)
      .post("/api/admin/enrich")
      .set(admin)
      .send({ fields: ["land"] })
      .buffer(true)
      .parse((response, callback) => {
        let text = "";
        response.on("data", (chunk: Buffer) => {
          text += chunk.toString();
        });
        response.on("end", () => callback(null, text));
      });
    expect(res.status).toBe(200);
    const lines = (res.body as string).trim().split("\n").filter(Boolean);
    const last = JSON.parse(lines[lines.length - 1]) as {
      status: string;
      ergänzt: number;
    };
    expect(last.status).toBe("done");
    expect(last.ergänzt).toBe(1);
    const row = db.prepare("SELECT land, overview FROM movies WHERE tmdb_id = 27205").get() as {
      land: string;
      overview: string | null;
    };
    expect(JSON.parse(row.land)).toEqual(["Deutschland"]);
    expect(row.overview).toBeNull(); // Plot war nicht ausgewählt
  });
  it("tmdb-rematch: findet Namensraum- und ID-Vorschläge und wendet sie an", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast", tmdb_fehler)
       VALUES (?, ?, ?, 'film', '[]', NULL, NULL, '{}', '[]', '[]', '[]', '[]', '404')`
    );
    einfuegen.run(900, "Serienfilm", 2000);
    einfuegen.run(901, "Anders Titel", 1998);
    einfuegen.run(902, "Nirgends", 1970);
    for (const id of [900, 901, 902]) db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (?, 1)").run(id);

    suchTreffer = {
      Serienfilm: [{ tmdb_id: 900, titel: "Serienfilm", jahr: 2000, medientyp: "serie" }],
      "Anders Titel": [{ tmdb_id: 5555, titel: "Anders Titel", jahr: 1998, medientyp: "film" }],
      Nirgends: [],
    };

    const bericht = await request(app).get("/api/admin/tmdb-rematch").set(admin);
    expect(bericht.status).toBe(200);
    // nach Titel sortiert: "Anders Titel" vor "Serienfilm"
    expect(bericht.body.vorschlaege).toEqual([
      { alt: 901, neu: 5555, medientyp: "film", titel: "Anders Titel", jahr: 1998, art: "id" },
      { alt: 900, neu: 900, medientyp: "serie", titel: "Serienfilm", jahr: 2000, art: "medientyp" },
    ]);
    expect(bericht.body.nichts.map((n: { tmdb_id: number }) => n.tmdb_id)).toEqual([902]);

    const angewandt = await request(app)
      .post("/api/admin/tmdb-rematch")
      .set(admin)
      .send({ vorschlaege: bericht.body.vorschlaege });
    expect(angewandt.status).toBe(200);
    expect(angewandt.body.typ_geaendert).toEqual([900]);
    expect(angewandt.body.merges).toMatchObject([{ alt: 901, neu: 5555, status: "ok" }]);

    const serie = db.prepare("SELECT medientyp, tmdb_fehler FROM movies WHERE tmdb_id = 900").get() as { medientyp: string; tmdb_fehler: string | null };
    expect(serie).toEqual({ medientyp: "serie", tmdb_fehler: null });
    expect(db.prepare("SELECT COUNT(*) n FROM movies WHERE tmdb_id = 901").get()).toEqual({ n: 0 });
    const neu = db.prepare("SELECT medientyp, tmdb_fehler FROM movies WHERE tmdb_id = 5555").get() as { medientyp: string; tmdb_fehler: string | null };
    expect(neu).toEqual({ medientyp: "film", tmdb_fehler: null });
  });

  it("tmdb-rematch: nur_medientyp wendet ausschließlich Namensraum-Fixes an", async () => {
    const einfuegen = db.prepare(
      `INSERT INTO movies (tmdb_id, titel, jahr, medientyp, genres, poster_url, overview, tmdb_json, land, regisseure, autoren, "cast", tmdb_fehler)
       VALUES (?, ?, ?, 'film', '[]', NULL, NULL, '{}', '[]', '[]', '[]', '[]', '404')`
    );
    einfuegen.run(800, "Serie im Filmraum", 2001);
    einfuegen.run(801, "Umzugskandidat", 1999);
    for (const id of [800, 801]) db.prepare("INSERT INTO collection (tmdb_id, added_by) VALUES (?, 1)").run(id);

    suchTreffer = {
      "Serie im Filmraum": [{ tmdb_id: 800, titel: "Serie im Filmraum", jahr: 2001, medientyp: "serie" }],
      Umzugskandidat: [{ tmdb_id: 9999, titel: "Umzugskandidat", jahr: 1999, medientyp: "film" }],
    };

    const r = await request(app).post("/api/admin/tmdb-rematch").set(admin).send({ nur_medientyp: true });
    expect(r.status).toBe(200);
    expect(r.body.typ_geaendert).toEqual([800]);
    expect(r.body.merges).toEqual([]);

    expect(db.prepare("SELECT medientyp, tmdb_fehler FROM movies WHERE tmdb_id = 800").get()).toEqual({
      medientyp: "serie",
      tmdb_fehler: null,
    });
    // Umzug bleibt unangetastet und weiter markiert
    expect(db.prepare("SELECT tmdb_id, tmdb_fehler FROM movies WHERE tmdb_id = 801").get()).toEqual({
      tmdb_id: 801,
      tmdb_fehler: "404",
    });
    expect(db.prepare("SELECT COUNT(*) n FROM movies WHERE tmdb_id = 9999").get()).toEqual({ n: 0 });
  });
});
