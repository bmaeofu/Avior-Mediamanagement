# Scraping-Verbesserungen in Avior-Dedup — Design

Datum: 2027-01-01

## Ziel und Bezug

Diese Spezifikation beschreibt Verbesserungen der Scraping-Bausteine in
Avior-Dedup, die die episodengenaue automatische NFO-Zuordnung vorbereiten und
zugleich die Zuverlässigkeit der bestehenden Auswahl- und Scraping-Pfade
erhöhen.

Sie ergänzt die Spezifikation
`2027-01-01-series-episode-prefill-design.md`. Die dort definierten Regeln für
Automatik, Serienauswahl, NFO-Inhalt und Mediamanagement bleiben bestehen;
diese Spezifikation konkretisiert die Avior-Dedup-Bausteine und die
Job-Grenze für Serienepisoden.

Nicht Gegenstand sind eigene Sternebewertungen, Änderungen an der
Serien-Bewertungsvorbefüllung, neue Provider oder eine automatische
Zeitsteuerung.

## Ist-Zustand

Die relevanten Stellen in Avior-Dedup sind:

- `scraper/manual_providers.py`
  - `_Step.get` ruft für jede Anfrage `requests.get` mit zehn Sekunden
    Timeout auf. Bei HTTP 429 wird der Anbieter für den aktuellen Kontext
    gesperrt; es gibt kein `Retry-After`, keinen Backoff und keinen
    gemeinsamen HTTP-Client.
  - Zwischenaufrufe liegen nur im Aufnahme-Kontext (`ctx`) und damit nur für
    eine einzelne Aufnahme. Bei mehreren Episoden derselben Serie werden
    Serien- und Staffeldaten erneut abgerufen.
  - `_title_match_score` akzeptiert neben exakten Treffern (`1000`) auch
    Teilstring-Treffer (`500`).
  - `suggest_episode` liefert nur ein `(Staffel, Episode)`-Paar oder `None`.
    Es bricht beim ersten passenden Anbieter ab und kann Mehrdeutigkeiten oder
    widersprüchliche Anbieterangaben nicht als solche zurückmelden.
- `selected_recordings.py`
  - `_process` verlangt eine vorhandene NFO und ruft dort
    `ET.fromstring(original)` ohne Behandlung ungültigen XMLs auf.
  - `_publish` erwartet eine vorhandene NFO und vergleicht sie byteweise mit
    dem Ausgangsstand.
  - Die Fehlerbehandlung unterscheidet derzeit nur `ok` und `failed`; für
    die neue Automatik muss zusätzlich `skipped` mit einem sicheren Grund
    unterschieden werden.
- `scraper/manual_nfo.py`
  - `manual_identity` validiert bereits die explizite Episodenidentität.
  - `write_manual_nfo` schreibt die NFO, die Anbieter-IDs und die
    TMDb-/IMDb-Bewertungen und prüft das Ergebnis erneut.
- `server/selection_routes.py`
  - `_Job` verfolgt geordnete Ergebnisse für eine Liste von Pfaden.
  - `start_selection` reserviert den Scraper-/Rating-Arbeitsplatz bereits
    exklusiv, sodass Scrape- und Rating-Jobs nicht parallel schreiben.

## 1. Gemeinsamer Episoden-Resolver

Die Episodensuche wird in `manual_providers.py` um einen gemeinsamen Resolver
erweitert; `manual_candidates.py` stellt ihn als Fassade bereit.

Der Resolver bekommt den Aufnahme-Kontext und eine Serienzeile und liefert
ein strukturiertes Ergebnis:

- `status`: `unique`, `ambiguous`, `none` oder `unavailable`,
- `matches`: Liste der gefundenen Episoden mit `season`, `episode`, `title`,
  `exact`, Anbieterquelle und Anbieter-IDs,
- `reason`: ein sicherer Grundcode ohne URLs oder Zugangsdaten.

Regeln:

- Alle verfügbaren Staffeln und Anbieter (TMDb und OMDb) werden geprüft.
  Anbieterantworten werden innerhalb des Resolver-Aufrufs wiederverwendet.
- Die Bewertung liefert exakte und – nur für Anzeigezwecke –
  Teilstring-Treffer getrennt (`exact: true/false`).
- Für die Automatik zählen ausschließlich exakte Treffer. Es muss genau eine
  Serienidentität und genau eine Episodenidentität geben; mehrere passende
  Episoden oder widersprüchliche Anbieterangaben ergeben `ambiguous`.
- Die bestehende Anbieterauflösung mit `fetch_choice`/`_Step.resolve` bleibt
  die letzte Prüfung vor dem Schreiben.
- Es werden keine Chat-/KI-Aufrufe und keine Plot-Ähnlichkeit verwendet.

Der manuelle Vorschlagsdialog verwendet denselben Resolver. Liefert er genau
einen eindeutigen Treffer, bleibt das bisherige Verhalten mit
`suggested_id` erhalten. Bei mehreren konkurrierenden Treffern wird keine
Episode stillschweigend vorausgewählt; die Antwort enthält die
Mehrdeutigkeitsliste, und die Oberfläche zeigt die Alternativen zur Auswahl.
Teilstring-Treffer können im manuellen Dialog weiterhin als Vorschläge
erscheinen, werden in der Automatik aber nie geschrieben.

Die `suggest`-Antwort der Preview-API wird dafür um eine Liste
`ambiguous` ergänzt. `suggested_id` wird nur noch bei eindeutigem Treffer
gesetzt; bei Mehrdeutigkeit zeigt der manuelle Dialog in Mediamanagement die
Alternativen zur Auswahl an. Die bestehende Ranking-, Plot- und
KI-Unterstützung des Dialogs bleibt unverändert.

## 2. Provider-Cache und schonende Wiederholungen

Der Providerzugriff in `manual_providers.py` wird von einzelnen
`requests.get`-Aufrufen auf einen pro Job geteilten Client umgestellt.

- **Gemeinsamer Cache:** Erfolgreiche Antworten werden für die Dauer eines
  Dedup-Jobs im Arbeitsspeicher gehalten. Der Schlüssel enthält Anbieter,
  Pfad und normalisierte Parameter ohne API-Schlüssel. Maximal 512 Antworten
  (LRU); keine dauerhafte Speicherung auf Platte.
- **Keine Fehler im Cache:** Timeouts, HTTP-Fehler, ungültige Antworten,
  fehlende Schlüssel und Abbrüche werden nicht gespeichert.
- **Begrenzte Wiederholungen:** Idempotente GET-Anfragen werden bei HTTP 429,
  HTTP 5xx und Netzwerk-Timeouts höchstens dreimal versucht. Zwischen den
  Versuchen wird exponentiell gewartet (1 s, 2 s); ein `Retry-After`-Header
  wird bis maximal 10 s beachtet.
- **Anbieter-Sperre:** Bleibt ein Anbieter danach nicht verfügbar, wird er
  für den restlichen Job gesperrt. Andere Anbieter werden weiter versucht.
  Der Grund erscheint als sicherer Warnhinweis ohne vollständige URL oder
  Schlüssel.
- **Abbruch:** Jede Wartezeit prüft die Abbruchfunktion des Jobs und bricht
  sofort ab.

Für die automatische Episoden-Vorbefüllung kann Mediamanagement die offenen
Episoden einer Serie als geordnete Pfadliste an einen Dedup-Job übergeben.
Der Job verarbeitet die Episoden weiterhin streng nacheinander, teilt aber
den Provider-Cache. Die Fortschritts- und Ergebnisdaten bleiben pro Episode
erhalten.

## 3. Robuster NFO-Schreibpfad

Der gemeinsame Auswahl-Worker in `selected_recordings.py` wird für die neue
Automatik um einen sicheren „NFO anlegen oder ersetzen“-Pfad erweitert:

- **Fehlende NFO:** Vorheriger Zustand ist „nicht vorhanden“. Die neue NFO
  wird gestaggt, erneut geprüft und erst dann atomar im Aufnahmeverzeichnis
  angelegt.
- **Ungültige NFO:** Vorhandene Bytes bleiben bis zum erfolgreichen
  Austausch unverändert; für den Vorher-Vergleich wird kein erfolgreiches
  XML-Parsing vorausgesetzt.
- **Vorhandene gültige Identität:** Vor dem Schreiben wird mit
  `manual_identity` geprüft, ob bereits eine gültige Episodenidentität
  vorliegt. In diesem Fall wird die Aufnahme übersprungen und nicht
  überschrieben.
- **Konkurrierender Wechsel:** Vor dem Austausch werden Existenz und Inhalt
  der NFO erneut geprüft. Hat sich die Datei während der Verarbeitung
  geändert, bricht die Aufnahme ab, ohne die neue NFO zu veröffentlichen.
- **Fehler:** Bei einem Fehler bleibt der ursprüngliche Zustand erhalten:
  keine neue NFO, keine geänderte NFO, unveränderte Sidecars und kein
  entferntes `.scrapefail`.
- **Erfolg:** `.scrapefail` wird wie beim manuellen Zuordnen entfernt.
  Video, `.txt`, `.log`, `.plot.txt` und Bilder bleiben unangetastet.

Der bestehende `manual`, `rescrape`- und `add_rating`-Ablauf behält zunächst
seine bisherigen Vorbedingungen. Die neue Automatik nutzt den erweiterten
Pfad ausdrücklich; eine spätere Freigabe für weitere Aktionen ist ein eigener
Schritt.

## 4. Einheitliche Identität und Ergebnisgründe

`manual_identity` bleibt die einzige Regel für gültige explizite
Episodenidentitäten. Die Automatik und der manuelle Schreibpfad verwenden sie
gemeinsam.

Die neue Automatik-Aktion liefert pro Aufnahme einen Status:

- `applied` — NFO erfolgreich geschrieben,
- `skipped` — bewusst nicht geschrieben, zum Beispiel `identity_present`,
  `no_title`, `no_series`, `ambiguous_series`, `no_episode`,
  `ambiguous_episode` oder `provider_conflict`,
- `failed` — technischer Fehler, zum Beispiel `provider_unavailable`,
  `recording_changed` oder `write_failed`.

Die bestehenden Job-Felder `ok` und `failed` bleiben für kompatible Aufrufe
erhalten; die neue Aktion ergänzt `status`, `reason` und die Zählung
`skipped`. Fehlermeldungen enthalten niemals Zugangsdaten oder vollständige
Provider-URLs.

## 5. Betroffene Module und Tests

| Modul | Änderung | Testschwerpunkt |
|---|---|---|
| `scraper/manual_providers.py` | Gemeinsamer Resolver, Cache, Backoff, strukturierte Mehrdeutigkeiten | eindeutige/mehrdeutige Treffer, Anbieterkonflikte, Teilstring-Ablehnung in der Automatik, Cache- und Retry-Verhalten, Abbruch |
| `scraper/manual_candidates.py` | Fassade für den Resolver, keine LLM-/Plot-Nutzung in der Automatik | Aufnahmekontext, Ergebnisweitergabe, identische Regeln für manuellen und automatischen Weg |
| `scraper/manual_nfo.py` | Wiederverwendung von `manual_identity` und `write_manual_nfo`; ggf. gemeinsamer Identitätshelfer | gültige Identität unangetastet, geschriebene NFO erneut validiert |
| `selected_recordings.py` | NFO anlegen/ersetzen bei fehlender/kaputter NFO, Statusunterscheidung, neue Automatikaktion | fehlende/kaputte NFO, atomarer Fehlerpfad, Sidecars und `.scrapefail`, keine LLM-/Plot-Aufrufe |
| `server/selection_routes.py` | Mehrpfad-Automatikjob, gemeinsame Sperre, Ergebnisstatus, `ambiguous` in der Suggest-Antwort | Ergebnis `applied`/`skipped`/`failed`, parallele Jobs erhalten `409`, Pfad- und Admin-Prüfung, mehrdeutige Vorschläge |
| `frontend/src/components/dialogs/ManualScrapeDialog.vue` und `frontend/src/composables/useManualScrape.ts` | Mehrdeutige Episodenvorschläge als Auswahl anzeigen, keinen Treffer automatisch vorauswählen | genau ein Treffer bleibt automatisch markiert; mehrere Treffer sind manuell auswählbar |
| `server/selection_settings.py` | Nur falls erforderlich: feste sichere Konfiguration für die Automatik | gespeicherte Optionen lösen keine LLM-Prüfung aus |

Zusätzlich:

- Regressionstests für die bestehenden Aktionen `rescrape`, `add_rating` und
  `manual` sowie die Preview-Endpunkte.
- Keine echten Provider-Aufrufe in Tests; HTTP-Antworten werden über
  Attrappen bzw. vorhandene Testmuster ersetzt.
- Ein kombinierter Test mit mehreren Episoden einer Serie prüft, dass der
  Cache Serien-/Staffeldaten teilt und höchstens ein Schreibzugriff
  gleichzeitig läuft.
- README in Avior-Dedup um die neue Aktion, Ergebnisgründe und
  Sicherheitsgrenzen ergänzen.

## Nicht-Ziele

- Keine automatische Korrektur bereits gültiger, aber fachlich falscher NFOs.
- Keine LLM-/Plot-Freigabe für automatische Schreibentscheidungen.
- Keine Änderung an der bestehenden manuellen Bewertungs- und Rankinglogik
  außer der gemeinsamen Vorschlagsauflösung.
- Kein dauerhafter Provider-Cache und keine Speicherung von Providerantworten
  auf Platte.
- Kein automatischer Start von Scans, Jobs oder Zeitplänen.
- Kein Dry-Run in dieser ersten Spezifikation; ein solcher kann später als
  eigener Bedienmodus ergänzt werden.
