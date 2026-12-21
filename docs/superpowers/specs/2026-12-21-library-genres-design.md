# Echtes Genre in der Media Library — Design

Datum: 2026-12-21

## Ziel und Begriffe

Die Media Library (unsere Aufnahmen unter `/media/...`, in der App „Medienbibliothek") soll je Eintrag ein **echtes, mehrwertiges Genre** haben. Der heutige Wert namens `genre` ist in Wahrheit der Zielordner der Aufnahme (KrimiHD → `krimi` usw.) und wird künftig **„Mediapfad"** genannt.

Nicht betroffen: die **Mediathek** (MediathekViewWeb-Suche und ihre Ergebnisliste), die Aufnahmen-/Timer-Bereiche der Übersicht und die Genre-Regeln in der Konfiguration. Der neue Genre-Filter wirkt ausschließlich auf Bibliothekszeilen.

Sichtbar wird das neue Feld in:

- Media Library → Reiter „Alle", „Serien", „Serienepisoden"
- Übersicht → Tafel „Medienbibliothek" (dort mit eigenem, von Aufnahmen/Timer/Mediathek getrenntem Filterzustand)

## Ist-Zustand (gemessen)

- `library_metadata.genre` hat 6 Werte: `doku` 30.123, `krimi` 13.427, `spielfilm` 11.830, `serie` 9.940, `musik` 3.631, `unterhaltung` 940. Das sind die `move_transcoded`-Zielordner.
- Die Filmdatenbank (`movie-db/filmdatenbank.db`, Tabelle `movies`) hat ein echtes Feld `genres` als JSON-Liste: 11.123 von 11.315 Filmen gefüllt, 37 verschiedene Rohwerte, z. B. Inception `["Action","Science Fiction","Krimi"]`. Nur 60 Einträge sind Serien.
- Über `works.sqlite` (Pfad → tmdb_id) treffen 11.470 der 70.718 Bibliothekszeilen einen FilmDB-Eintrag mit Genre. Die übrigen sind überwiegend Serienepisoden und müssen über die Serie gelöst werden.

## Datenmodell

`library_metadata.sqlite` erhält über den bestehenden `ALTER TABLE`-Migrationspfad drei Spalten:

| Spalte | Typ | Inhalt |
|---|---|---|
| `content_genres` | `TEXT` | JSON-Array kanonischer Genre-Namen, `[]` wenn unbekannt |
| `genre_source` | `TEXT` | `filmdb`, `tmdb`, `epg`, `sibling`, `llm`, `none` |
| `genre_checked` | `INTEGER` | 1, wenn alle Quellen einschließlich LLM geprüft wurden |

Die alte Spalte `genre` bleibt unverändert und wird nur in der UI zu „Mediapfad" umbenannt. Ein Serienurteil wird auf jede Episodenzeile derselben Serie geschrieben (denormalisiert), damit Filter und Sortierung ohne Join arbeiten. Die Seriengruppierung benutzt die bestehende Funktion `series_catalog_base` (`procedures.py:2504`); ein eigenes Serien-Keysystem wird nicht eingeführt. `genre_source` macht die Herkunft sichtbar; nachgelieferte belastbare Quellen ersetzen `llm`, `sibling` und `none`, aber niemals `filmdb`/`tmdb` ohne ausdrücklichen erneuten Abgleich.

Der FilmDB-Wert erreicht den Worker über den bestehenden Works-Sync: `movie-db` liefert in `/api/collection/works` zusätzlich das Feld `genres` (JSON-Rohliste), `works.sqlite` erhält die Spalte `genres`, und `Works.replace` schreibt sie mit. Das erfordert beim Rollout den Neubau beider Images (App und movie-db).

## Kanonisches Vokabular

Die 37 Rohwerte werden auf diese deutsche Liste gemappt; die Liste ist die einzige erlaubte Ausgabe der LLM:

`Drama, Komödie, Liebesfilm, Thriller, Krimi, Action, Abenteuer, Mystery, Historie, Fantasy, Horror, Science Fiction, Kriegsfilm, Western, Musik, Animation, Dokumentarfilm, TV-Film, Familie, Unterhaltung, Sport, Kinder, Bühne`

Beispiele für das Mapping: `Comedy` → `Komödie`; `Romance`, `Romantik`, `Liebe`, `Herzkino` → `Liebesfilm`; `Sci-Fi`, `Sci-Fi & Fantasy` → `Science Fiction` (+ `Fantasy`); `Crime` → `Krimi`; `Krimikomödie` → `Krimi` + `Komödie`; `War & Politics` → `Kriegsfilm`; `Reality`, `Reality-TV`, `Soap` → `Unterhaltung`; `Kids` → `Kinder`; `Theater` → `Bühne`; `Melodram` → `Drama`. Die Zuordnungstabelle liegt in einem Modul und ist mit Tests abgesichert.

## Befüllungsreihenfolge

1. **FilmDB:** Pfad → `works.genres` (aus `/api/collection/works`), Rohwerte gemappt. Quelle `filmdb`.
2. **TMDB-Serie:** Für Serien ohne Treffer wird die bestehende exakte TMDB-TV-Suche wiederverwendet; sie liefert bereits die tmdb_id, und ein zusätzlicher `/tv/{tmdb_id}`-Aufruf (genres) wird gemappt. Voraussetzung ist der bereits konfigurierte `TMDB_API_KEY`. Quelle `tmdb`.
3. **Geschwister:** Hat irgendeine Episode einer Serie Schritt 1 oder 2, erhalten nur die Episoden ohne eigenes Urteil dasselbe Set – bestehende `filmdb`/`tmdb`-Werte werden nie überschrieben. Quelle `sibling`.
4. **EPG:** Info-Zeile und Beschreibung werden nur aufgenommen, wenn ein Wort eindeutig ist (z. B. „Dokumentation", „Konzert"); sonst `none`. Quelle `epg`.
5. **LLM-Job:** Für alle Einträge, bei denen 1–4 nichts Belastbares ergaben – Serien **und** einzelne Filme (z. B. KrimiHD-Filme sind nicht automatisch nur „Krimi"). Serien werden einmal pro Serie, Filme einzeln an den Chat gegeben. Quelle `llm`, sonst `none` mit `genre_checked=1`.

## LLM-Job

- `POST /api/library/genres/prefill` startet, `GET /api/library/genres/prefill` liefert `running`, `done`, `total`, `last_error`; nur für Admins.
- Nutzt `chat_endpoints(config)` inklusive des Opencode-Free-Fallbacks. Offene Serien und offene Filme werden gemeinsam in Batches von 10 an den Chat gegeben.
- Pro Serie: Serienname und bis zu 8 verschiedene Episodentitel. Pro Film: Dateiname und EPG-Info/Beschreibungssnippet. Antwort: JSON-Index → `{"genres": [...], "reason": "..."}`; erlaubt sind nur kanonische Werte oder `unknown`.
- Ergebnis-Cache in `library-metadata.sqlite` (Tabelle `library_genre_llm`: Serien-Schlüssel oder Dateipfad, Chat-Modell, Prompt-Version, Urteil, Zeit). Ein Modellwechsel invalidiert den Cache.
- Fehler pro Batch werden geloggt und übersprungen; der Job läuft weiter. Nicht parsebare Antworten schreiben nichts. Ein `unknown` markiert die Serie als geprüft und lässt `content_genres` leer.
- Der Job wird manuell gestartet (wie „Prefill series ratings"), nicht automatisch beim Scan.

## UI und Filterverhalten

- Alter Filter und alte Spalte heißen in den drei Media-Library-Reitern und im Übersichts-Panel „Mediapfad"; Werte unverändert.
- Neue sortierbare Spalte „Genre" (mehrere Werte kommasepariert, `-` bei leer) und neuer Filter „Genre" mit den kanonischen Werten als Dropdown. Ein Filterwert trifft zu, wenn er in der Genre-Liste der Zeile enthalten ist. Sortierung: alphabetisch nach dem ersten Genre, fehlende Werte in aufsteigender Richtung zuletzt (wie die anderen Tabellen).
- Der Übersichts-Filter liegt im Bibliotheks-State, nicht im globalen Such-/Filter State; Aufnahmen, Timer und Mediathek bleiben unbeeinflusst.
- Serien-Reiter: Genre der Serie entsteht aus den Genres ihrer Episoden über die bestehende Aggregation in `series_catalog_base` (häufigstes Set, bei Gleichstand alphabetisch erster Wert).
- Alle neuen Spalten bekommen Sort-Accessoren; jede Tabelle behält ihren eigenen Sortierzustand.

## Tests und Dokumentation

- Backend: Migration und Defaultwerte, Rohwert-Mapping, Serienvererbung, EPG-Entscheidung, Filter/Sortierung in `library_search` und `series_catalog`, LLM-Batch-Parser und Cache, Job-Fehlerpfad.
- Frontend: Labels in allen vier Bereichen, Filter-Scope (Bibliothek vs. Übersicht), Sortierbarkeit beider Genre-Spalten.
- README: neues Feld, Quellenreihenfolge, Job-Bedienung, Umbenennung; Same-Commit-Regel.

## Nicht-Ziele

Keine Änderung an `move_transcoded`-Ordnern, keine Sidecar-/NFO-Schreiboperationen, kein automatisches LLM beim Scan, keine Änderung an MediathekViewWeb, Aufnahmen oder Timern.
