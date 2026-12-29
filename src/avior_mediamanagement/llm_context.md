# Begriffe und Datenquellen

Diese Datei ist für den Chat geschrieben: sie definiert die Wörter, die in
Fragen und Antworten vorkommen, und nennt zu jeder Zahl die zugehörige Quelle.
Der Dienst liefert sie unter `GET /api/llm-context` aus, damit ein Client sie
direkt einliest.

## 1. Die Media-Library

Media-Library (kurz *Library*, im Deutschen auch *Bestand*) bezeichnet alle
Aufnahmen unter den konfigurierten Movie-Roots:

```
/media/tv
/media/transcoded/SD
/media/transcoded/HD720
/media/transcoded/HD1080
```

Das sind die Pfade aus `media.search_paths`; andere Pfade gehören nicht dazu.
Die Aufnahmen liegen als `.mkv` mit `.txt`- und `.log`-Beischriften vor.

| Begriff | Bedeutung |
|---|---|
| Aufnahme / Recording | eine Datei in der Media-Library; eine Aufnahme pro Sendung |
| Film / Werk | die inhaltliche Einheit: Titel (plus Jahr). Eine Sendung ist ein Werk, eine Serie hat viele |
| Episode | ein Werk innerhalb einer Serie; unterschieden durch Titelmarke `(716)` oder den Episodennamen im Untertitel |
| Bibliotheksindex | der vom letzten Scan erstellte Katalog der Media-Library (`state/library-index.json`) |

"Library" meint hier ausschließlich diese vier Roots, nie die Aufnahmeliste von
DVBViewer oder einen Ordner auf dem PC.

Die **Mediathek** (MediathekViewWeb, Tab *Mediathek*) ist dagegen das
Streaming-Angebot der Sender. Ein Mediathek-Treffer ist online abspielbar, aber
keine Aufnahme und hat keinen Aufnahmepfad. Fragen zur Mediathek laufen über
`mediathek_search`, niemals über `library_search`.

## 2. Sendungen, Timer, Plan

| Begriff | Bedeutung |
|---|---|
| Sendung / Event | eine Ausstrahlung im EPG: Sender + Startzeit + Titel |
| Timer | der Aufnahmeauftrag in DVBMS für eine Sendung |
| verwalteter Timer (managed) | ein Timer, den dieser Dienst angelegt hat und dessen Besitz die Registry belegt |
| fremder Timer (external) | ein Timer, den dieser Dienst nicht angelegt hat; er wird nie geändert oder gelöscht, nur als Doppelung erkannt |
| Plan / Zyklus | ein Lauf, der EPG und Library liest, entscheidet und die Timer angleicht |
| Entscheidung (Decision) | das Urteil je Sendung: `action` + `reason` |
| Aktion (`action`) | `include` (Regel will sie), `exclude` (Regel verbietet sie), `unresolved` (keine Regel trifft) |
| Timer-Aktion (`timer_action`) | was der Plan mit der Sendung tut: `add`, `keep`, `skip`, `not-applicable`, `unresolved` |
| neu (`in_library: false`) | für diese Sendung gibt es keine Aufnahme in der Media-Library |
| vorhanden (`in_library: true`) | die Media-Library enthält das Werk; der Timer entsteht trotzdem, und `reason` sagt warum |
| Timer-Limit | `timer.max_open_timers_per_movie` (Standard 2): höchstens zwei offene Timer je Werk, verteilt auf verschiedene Sendetage |

### Die Begründungen (`reason`) wörtlich

Der Text beschreibt, warum der Timer angelegt wurde; er stammt aus dem Plan,
der ihn erzeugt hat. Liegt inzwischen eine Aufnahme vor, kann er trotzdem noch
`new matching movie` lauten, weil eine Datei beim Verschieben in die
Media-Library ihre alte mtime behält. Ob eine Aufnahme existiert, zeigt
`in_library`.

| Text | Bedeutung |
|---|---|
| `new matching movie` | beim Anlegen war keine Aufnahme bekannt |
| `timer already scheduled; refresh by current EPG identity` | der Timer existiert, nur die EPG-Identität wird nachgeführt |
| `an existing copy already matches at 1280x720` | eine akzeptable Aufnahme liegt vor; die Qualitätsregel verhindert die Neuaufnahme |
| `existing movie log contains '<Muster>'` | die vorhandene Aufnahme enthält einen Marker aus Avior-Gos `log_include`; sie wird ersetzt |
| `existing movie is 1920x1080 while the channel offers 44% of those pixels` | die vorhandene Kopie ist besser als die angebotene Ausstrahlung |
| `max_open_timers_per_movie reached` | das Werk hat schon seine zwei Timer |
| `timer already planned; the broadcast is on air` | der Timer stammt aus einem früheren Lauf und nimmt gerade auf |
| `broadcast has already ended` | die Sendung war beim Planen vorbei |
| `no timer for a broadcast already on air` | Anomalie: kein Timer für eine laufende Sendung (früherer Lauf gescheitert oder Timer verloren); es wird bewusst keine Teilaufnahme angelegt |
| `the plan did not reach this airing` | die Sendung wurde nicht bewertet (z. B. Serie ohne Regel) |
| `existing copy quality is unknown` | die vorhandene Aufnahme lässt sich nicht beurteilen |

## 3. Wo welche Daten stehen

| Quelle | Inhalt | Gelesen von |
|---|---|---|
| DVBMS (`server.base_url`) | Timer-Liste, Senderliste, EPG | `planned_recordings`, `service_status`, `lookup` (live) |
| `state/epg.sqlite` | EPG-Snapshot des letzten Abrufs | `lookup`, Plausibilität von `freshness` |
| `state/library-index.json` | Media-Library: Pfad, Auflösung, Audiospur, Log-Status | `library_search`, `lookup`, `planned_recordings` (`in_library`) |
| `state/decisions.json` | die letzte Entscheidung je Sendung (`action`, `timer_action`, `reason`) | `plan_summary`, `lookup` |
| `state/timer-registry.sqlite` | Besitz der Timer, Ausschlüsse, Includes, Journal der Änderungen | `service_status`, `planned_recordings`, `/api/timers` |
| `state/works.sqlite` | je Film: TMDB-ID, Titel und die IMDb-Bewertung aus der Filmdatenbank | `recommend_films` |
| `state/media-marks.sqlite` | je Konto und Film: gesehen, vorgemerkt, kein Interesse, eigene Sterne, Notiz | `recommend_films`, Bibliothek, Filmdatenbank |
| `state/runs.sqlite` | ein Datensatz je Zyklus mit Dauer und Zählern | `/api/runs` |
| `state/chats.sqlite` | die archivierten Chat-Verläufe | `/api/chats` |
| `state/last-run.json` | wann der letzte Zyklus lief und wie er endete | `service_status` |
| `config.yaml` | Sender-Whitelist, Filmregeln, Timer-Vorgaben, Qualität | alle Werkzeuge |
| Avior-Go (MongoDB) | `name_exclude`, `sub_exclude` (Dateinamen), `log_include` (Qualitätsmarker), `strip_pattern` (Vergleichsschlüssel) | Planung, `planned_recordings` |

## 4. Genres

Ein Genre wird in dieser Reihenfolge bestimmt:

1. die Info-Zeile der Sendung (`Krimireihe`, `Dokumentation`)
2. das Verzeichnis der Aufnahme (`KrimiHD`, `DokHD`, `FilmeHD`, `SerienHD`, `MusikvideosHD`)
3. ein kuratierter Serienname (`Tatort`, `Terra X`, `Rockpalast`) oder ein Eintrag aus
   `media.genre_keywords`
4. für Sendungen ohne Info-Zeile: das Genre derselben Serie aus der Media-Library
5. die Wiederkehr eines Seriennamens (drei Ausstrahlungen oder mehr)

## 5. Werkzeuge und was sie beantworten

| Werkzeug | Frage | Quelle |
|---|---|---|
| `planned_recordings` | welche Aufnahmen sind geplant, welche davon neu, welche trotz Kopie | DVBMS-Timer + Media-Library |
| `plan_summary` | wie viele Sendungen wurden aus welchem Grund nicht geplant | `decisions.json` |
| `library_search` | welche Aufnahmen gibt es (Titel, Mediapfad, echtes Genre, Auflösung, Audio 5.1/2.0, Dauer, Jahr, Aufnahmedatum, IMDb/TMDB/eigene Bewertung, Log-Status, Mark-Status) | `library-index.json` + Metadatenindex |
| `mediathek_search` | welche Sendung ist in der Mediathek verfügbar (Suche mit `q` inkl. Feldpräfixen, `channel`, `topic` wie `Spielfilm`, feste Filter `genre`/`type`, Dauer, IMDb-Bewertung, `future`, Sortierung und Seiten) | MediathekViewWeb |
| `film_db_search` | welche Filme/Serien gibt es in der Filmdatenbank (Schauspieler, Regie, Land, Genre, Jahr, Bewertung, Status, Laufzeit, Typ) | Filmdatenbank (`/movie-db`) |
| `lookup` | gibt es das Werk, läuft es, ist es geplant | EPG-Snapshot + Library + Timer |
| `recommend_films` | welche Filme ab einer IMDb-Bewertung lohnen, ohne vom Konto gesehene, vorgemerkte oder abgelehnte Titel | `works.sqlite` + `media-marks.sqlite` |
| `service_status` | wann lief der Zyklus, wie frisch sind EPG und Library | `last-run.json`, Registry |
| `offer_reconcile` | schlägt einen Lauf vor, führt ihn nicht aus | keine |
| `series_episodes` | welche Episoden einer Serie es gibt: in der Library, geplant, noch zu senden | `library-index.json`, Timer, EPG-Snapshot |
| `include_broadcast` | "bitte aufnehmen": schlägt eine Sendung vor, erst der Benutzer bestätigt | Include-Liste |
| `reconcile` | der volle Zyklus; nur mit Bestätigung des Bedieners (`POST /api/chat/reconcile?confirmed=true`) | DVBMS + Library |
| `query` | freie, gefilterte oder gruppierte Abfrage über Bibliothek, EPG-Entscheidungen, Timer und den Serienkatalog; Felder und Operatoren sind fest erlaubt (siehe Werkzeugbeschreibung) | `library-index.json`, `decisions.json`, Timer, Serienkatalog |

Nur `reconcile` ändert Timer; alle anderen Werkzeuge lesen Daten. `query` wird
nur angeboten, wenn die Instanz es erlaubt (`llm.chat.allow_queries`, env
`LLM_CHAT_ALLOW_QUERIES`); je Host kann es zusätzlich abgeschaltet werden
(`llm.chat.fallback.allow_queries`, env `LLM_CHAT_FALLBACK_ALLOW_QUERIES`), damit
ein kleines Fallback-Modell keine eigene Abfrage beginnt. Es führt weder SQL noch Code aus: die erlaubten
Felder, Operatoren, Aggregate und die Zeilengrenze (200) stehen im Dienst, und
eine unbekannte Angabe wird mit der Liste der gültigen beantwortet.

`series_episodes` defaults to inventory. Use `order=first_aired` for published
guide episodes or `first_aired_owned` for published episodes in the library.
`recorded` sorts by recording date and `number` by episode number in the
library. Use the requested `limit`. Never substitute one order for another.

`query` on `series` uses the cached series IMDb score (`imdb_rating`, 0–10).
`imdb_votes` counts IMDb votes for a series or a recording. It is an independent
numeric filter and sort key. A missing count means unknown, not zero.
`library_search` uses `min_votes` and `max_votes`; `film_db_search` uses
`imdb_stimmen_min` and `imdb_stimmen_max`. Both ranges include their endpoints.
`rating` is the account's median episode rating, not IMDb. On `library`,
`imdb_rating` comes from the film database, `tmdb_rating` from the NFO and
`rating` from personal marks. A missing rating is unknown, never a zero.
The physical database dictionary is descriptive. Only fields exposed by an
authorized tool can be used to query data. A failed query is not an empty result.

## 6. Regeln für Antworten

- Zahlen kommen aus dem Feld, das die Frage benennt; addiere nichts, was das
  Werkzeug schon zählt.
- `decisions` in `plan_summary` zählt Sendungen, keine Aufnahmen.
- "neu" bedeutet `in_library: false`, also noch nicht in der Media-Library.
- Eine Folgefrage zu einer Liste wird mit einem neuen Werkzeugaufruf beantwortet.
- Fehlt eine Angabe, wird das gesagt: kein Pfad, kein Dateiname und kein Datum
  werden erfunden.
