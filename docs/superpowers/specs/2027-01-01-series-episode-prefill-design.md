# Episodengenaue automatische NFO-Zuordnung für Serien — Design

Datum: 2027-01-01

## Ziel

Ein neuer Hintergrundjob in **Medienbibliothek → Serien** ergänzt fehlende
TMDb-/IMDb-Identitäten einzelner Serienepisoden automatisch. Er ist das
episodenbasierte Gegenstück zu **„Serien-Bewertungen vorbefüllen“**.

Bei eindeutiger Evidenz schreibt der Job die passende Episode samt verfügbarer
TMDb-/IMDb-Bewertungen über denselben atomaren Schreibweg wie **„Manuell
zuordnen“**. Unklare, mehrdeutige oder nicht auflösbare Fälle bleiben
unverändert und können weiterhin manuell bearbeitet werden.

Nicht betroffen sind eigene Sternebewertungen, die Serien-Bewertungen im
Serienkatalog und bereits gültige NFO-Identitäten.

## Ist-Zustand

- **„Serien-Bewertungen vorbefüllen“** füllt nur die IMDb-Bewertung einer
  gesamten Serie im Serienkatalog (`series_imdb_rating`). Es werden keine
  Episoden bewertet und keine NFOs geschrieben.
- **„Manuell zuordnen“** sucht für eine Aufnahme TMDb-/OMDb-Treffer, schlägt bei
  Serien anhand des Titels eine Staffel und Episode vor und schreibt erst nach
  Bestätigung die NFO samt verfügbarer TMDb-/IMDb-Bewertungen über den
  atomaren Manual-Worker.
- Die Auswahl der Serien für das Vorbefüllen von Serien-Bewertungen verwendet
  `series_catalog_base`: mindestens 4 Episoden und alle erkannten Pfade
  ausschließlich unter `SerienHD` oder `KrimiHD` (gemischte Wurzeln werden
  übersprungen).
- Die Gültigkeit einer expliziten Episodenidentität ist in
  `manual_nfo.manual_identity` definiert: `<episodedetails>` mit mindestens
  einer gültigen TMDb- oder IMDb-Kennung sowie vollständigen, nicht
  widersprüchlichen Staffel-/Folgen- und Serienkennungen.
- Eine automatische Zuordnung ganzer Serien auf Episodenebene gibt es bisher
  nicht. Scraper- und Manual-Jobs schließen sich gegenseitig aus.

## Auswahlumfang

Der Job verwendet dieselbe Serienauswahl wie **„Serien-Bewertungen
vorbefüllen“**:

- mindestens 4 Episoden im Serienkatalog,
- alle erkannten Aufnahme-Pfade ausschließlich unter `SerienHD` oder
  `KrimiHD`.

Innerhalb dieser Serien werden nur Episoden bearbeitet, deren NFO **keine
gültige Episodenidentität** nach den Regeln von `manual_identity` enthält:

- NFO fehlt oder ist nicht lesbar,
- die NFO ist kein `<episodedetails>`,
- TMDb-/IMDb-Kennung, Serienkennung, Staffel oder Folge fehlt oder ist
  ungültig, doppelt oder widersprüchlich.

Eine vorhandene, aber fachlich falsche Zuordnung mit gültiger Episodenidentität
wird **nicht** verändert. Das gilt unabhängig davon, ob der Prüfstatus
„Check nfo file …“ lautet oder ob Bewertungen fehlen. Der Job verändert kein
Video und keine vorhandenen Sidecars außer der NFO; neu angelegte NFOs sind
möglich.

Die Bibliotheksmitgliedschaft bestimmt, ob eine Datei eine Episode der Serie
ist. Fehlende Dateien werden übersprungen. Der Job startet keinen neuen
Bibliotheksscan, sondern verwendet den aktuellen Serienkatalog als Ausgangspunkt.

## Automatische Zuordnung

Die Entscheidung ist deterministisch und verwendet die vorhandenen
Manual-Bausteine für Titelkontext, Anbietersuche, Anbieterauflösung und
Identitätsprüfung. Es werden **keine Chat-/KI-Anfragen** und keine
Plot-Ähnlichkeitsbewertung als Schreibfreigabe verwendet.

Automatisch geschrieben wird nur, wenn sämtliche Bedingungen erfüllt sind:

1. Aus `.txt`, dem klassischen EPG-Block in `.log` und dem Dateinamen lassen
   sich gemäß den bestehenden Regeln ein Serienname und ein Episodentitel
   ableiten. Ohne belastbaren Episodentitel wird übersprungen.
2. Die Anbietersuche findet genau eine Serienidentität, deren normalisierter
   Titel oder Originaltitel exakt dem normalisierten Serientitel entspricht.
   Mehrere unterschiedliche Serienidentitäten mit passendem Titel führen zum
   Überspringen.
3. Über alle verfügbaren Staffeln und Anbieter (TMDb, OMDb) existiert genau
   eine passende `(Staffel, Episode)`-Identität. Es gilt eine exakte,
   normalisierte Titelübereinstimmung; Teilstring- oder unscharfe Treffer
   reichen für die Automatik nicht aus.
4. Mehrere Episoden mit gleichem normalisiertem Titel oder widersprüchliche
   Staffel-/Folgenangaben zwischen Anbietern führen zum Überspringen.
5. Die vollständige Anbieterauflösung über denselben Weg wie beim manuellen
   Zuordnen (`fetch_choice`) bestätigt die Identität, den Episodentitel und die
   bestehenden Regeln für Produktionsjahr und Anbieterkennungen.
6. Die Aufnahme hat sich seit der Prüfung nicht verändert; der Fingerprint wird
   beim Schreiben erneut geprüft.

Anbieter- oder Netzwerkfehler werden pro Episode behandelt und führen nicht
zu einem Schreibvorgang. Die Episode bleibt unverändert und wird beim nächsten
Lauf erneut geprüft. Ein Abbruch beendet die laufende Episode noch atomar.

## Schreibweg

Der Job verwendet den bestehenden Manual-Worker in Avior-Dedup mit derselben
Auswahlstruktur wie **„Manuell zuordnen“**:

- Prüfung der Anbieterdaten und der Aufnahme-Identität vor dem Schreiben,
- gestagte NFO im selben Verzeichnis,
- atomarer Austausch der NFO,
- Übernahme der verfügbaren TMDb-/IMDb-Bewertungen,
- Entfernen eines `.scrapefail`-Markers nur nach Erfolg.

Bei einem Fehler bleibt die vorhandene NFO bytegleich erhalten und der
Fehlermarker unverändert. `.plot.txt`, `.txt`, `.log`, Bilder und das Video
werden nicht angefasst. Nach einem erfolgreichen Schreiben wird der
Metadateneintrag der Aufnahme über den bestehenden inkrementellen Weg
aktualisiert; ein vollständiger Bibliotheksscan ist nicht nötig.

## Job und Schnittstellen

Die Steuerung liegt in Avior Mediamanagement wie bei den bestehenden
Vorbefüll-Jobs. Avior-Dedup führt Suche, Validierung und Schreiben pro
Episode seriell aus.

Das Zeitbudget wird in der Konfiguration über
`series.episode_prefill_timeout_seconds` (Feld „Zeitlimit pro Episode
(Sekunden)“) bearbeitet. Der Wert gilt nur für neue Läufe; laufende Aufträge
behalten das beim Start übernommene Budget.

Neue Admin-Endpunkte in Mediamanagement:

- `POST /api/library/series/episodes/prefill`: startet den Job. Ein zweiter
  Start während eines laufenden Jobs startet keinen zweiten Lauf und liefert
  den aktuellen Status. Ohne gescannten Bibliotheksindex wird mit `409`
  abgelehnt.
- `GET /api/library/series/episodes/prefill`: liefert den Status mit
  `running`, `phase`, `total`, `done`, `applied`, `skipped`, `failed`,
  `current_series`, `current_episode`, `error`, `started_at`, `finished_at`
  und `cancelled`.
- `DELETE /api/library/series/episodes/prefill`: fordert Abbruch an. Die
  laufende Episode wird noch abgeschlossen; alle bereits geschriebenen NFOs
  bleiben gültig, der Rest bleibt unverändert.

Der Job läuft in einem Hintergrundthread und verwendet eine feste Reihenfolge
(Serie, dann Pfad), damit der Fortschritt nachvollziehbar ist. Er ist
idempotent: erfolgreich geschriebene NFOs erfüllen die Zielbedingung nicht
mehr und werden beim nächsten Lauf übersprungen. Nach Prozessneustart oder
Abbruch setzt ein neuer Lauf bei den noch offenen Aufnahmen fort.

Es werden keine parallelen Scraper- oder Manual-Schreibvorgänge ausgeführt.
Ist der Scraper-Arbeitsplatz durch einen anderen Lauf belegt, wartet der Job
(Statusphase `waiting`), bis er frei ist. Während der Job den Arbeitsplatz
nutzt, erhalten andere Scrape-Anfragen weiterhin die bestehende
`409`-Meldung. Der Abbruch wird vor und nach jeder Anbieter- und
Schreiboperation geprüft.

## Bedienung

Im Kopfbereich von **Medienbibliothek → Serien** erhalten Administratoren
neben **„Serien-Bewertungen vorbefüllen“** den neuen Button
**„Staffel/Episoden automatisch zuordnen“**. Der Name grenzt die Aktion von
**„Staffel/Episoden Info laden“** ab: Dieses lädt nur den Episodenguide, während
der neue Button fehlende Staffel-/Folgen-Identitäten in NFOs ergänzt.

- Während des Laufs zeigt die Oberfläche Fortschritt und Zähler für
  geprüfte, automatisch zugeordnete, übersprungene und fehlgeschlagene
  Episoden sowie die aktuelle Serie/Episode.
- Ein Abbruch-Button ist während des Laufs verfügbar.
- Nach Abschluss werden die Serienansicht und die betroffenen
  Metadateneinträge aktualisiert.
- Nicht-Administratoren sehen den Button nicht; die Endpunkte bleiben wie
  die anderen Admin-Aktionen geschützt.
- Übersprungene und fehlgeschlagene Episoden bleiben unverändert und können
  weiterhin über **Wartung → Scrape-Abweichungen → Manuell zuordnen** oder
  einen erneuten Lauf behandelt werden.

## Tests und Dokumentation

- Avior-Dedup: deterministische Auswahl bei genau einer Serie und genau einer
  Episode, exakte Titelübereinstimmung, Überspringen bei mehreren Serien,
  mehreren Episoden, Teilstringtreffern, widersprüchlichen Anbietern,
  fehlendem Titel oder fehlgeschlagener Auflösung; keine KI-Aufrufe;
  Identitätsprüfung und atomarer Fehlerpfad des Manual-Workers.
- Mediamanagement: gleiche Serienauswahl wie beim Serien-Bewertungs-Prefill;
  Zielauswahl für fehlende, ungültige und unvollständige NFO-Identitäten;
  unangetastete gültige NFOs unabhängig vom Prüfstatus; Fortschritt,
  Idempotenz, Abbruch, Warten bei belegtem Scraper, Fehlerisolation,
  Admin-Schutz und inkrementelle Metadatenaktualisierung.
- Frontend: Button nur für Admins, Fortschrittsanzeige, Abbruch,
  Übersetzungen und Neuladen nach Abschluss; Konfigurationsfeld „Zeitlimit pro
  Episode (Sekunden)“ mit Prüfung des zulässigen Bereichs.
- README in beiden Repositorys: Zielauswahl, Sicherheitsgrenzen, Bedienung und
  Hinweis, dass gültige, aber falsch zugeordnete NFOs weiterhin manuell
  korrigiert werden müssen.
- Deployment-Reihenfolge: Avior-Dedup zuerst, danach Mediamanagement.

## Nicht-Ziele

- Keine automatische Korrektur vorhandener, gültiger, aber fachlich falscher
  NFO-Identitäten; dafür bleibt „Manuell zuordnen“ bzw. ein expliziter
  Rescrape zuständig.
- Keine eigenen Sternebewertungen und keine Speicherung von
  Episodenbewertungen im Serienkatalog.
- Keine KI-/Chat-basierte Titel- oder Episodensuche für automatische
  Schreibentscheidungen.
- Keine automatische zeitgesteuerte Auslösung; der Job wird ausdrücklich per
  Button gestartet.
- Keine Änderungen an Videos, `.txt`, `.log`, `.plot.txt`, Bildern,
  Timern, der bestehenden Serien-Bewertungsvorbefüllung oder parallelen
  Scraper-Läufen.
