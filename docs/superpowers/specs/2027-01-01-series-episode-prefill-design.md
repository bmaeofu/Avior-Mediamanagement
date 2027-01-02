# Episodengenaue automatische NFO-Zuordnung für Serien — Design

Datum: 2027-01-01

## Ziel

Ein neuer Hintergrundjob in **Medienbibliothek → Serien** ergänzt fehlende
TMDb-/IMDb-Identitäten einzelner Serienepisoden automatisch. Er ist das
episodenbasierte Gegenstück zu **„Serien-Bewertungen vorbefüllen“**.

Bei eindeutiger Evidenz ergänzt der Job die passende Episode samt verfügbaren,
noch fehlenden TMDb-/IMDb-Bewertungen über einen erweiterten atomaren
Manual-Schreibweg. Vorhandene NFO-Daten bleiben dabei erhalten. Unklare,
mehrdeutige oder nicht sicher übernehmbare Fälle bleiben unverändert und können
weiterhin manuell bearbeitet werden.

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

Der Job verwendet den Serienkatalog und dieselbe Mindestzahl wie
**„Serien-Bewertungen vorbefüllen“**, aber einen strengeren Wurzelfilter:

- mindestens 4 Episoden im Serienkatalog,
- alle erkannten Aufnahme-Pfade ausschließlich unter `SerienHD` oder
  `KrimiHD`; auch jeder nicht zuordenbare Pfad schließt die ganze Serie aus.

Der bestehende Bewertungs-Prefill ignoriert bei seiner Wurzelprüfung nicht
zuordenbare Pfade. Er bleibt unverändert; sein Filter darf daher nicht
unverändert für diesen Job übernommen werden.

Innerhalb dieser Serien werden nur Episoden bearbeitet, deren NFO **keine
gültige Episodenidentität** nach den Regeln von `manual_identity` enthält:

- NFO fehlt,
- die NFO ist kein `<episodedetails>`,
- TMDb-/IMDb-Kennung, Serienkennung, Staffel oder Folge fehlt oder ist
  ungültig, doppelt oder widersprüchlich.

Eine nicht lesbare oder nicht parsbare NFO ist zwar prüfbedürftig, wird aber
übersprungen: Ihr Inhalt lässt sich nicht zuverlässig erhalten. Dasselbe gilt
für eine vorhandene NFO, deren Daten nicht sicher übernommen oder deren
vorhandene Identitätsangaben nicht widerspruchsfrei ergänzt werden können.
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
   ableiten. Soweit vorhanden, wird die Staffel/Folge aus einem eindeutigen
   Marker im Dateinamen oder in `.txt`/`.log` gelesen; fehlt er, darf der
   vorhandene Episodenguide der Serie (`EpisodeGuide`) über Episodentitel und
   `Episode=`-Nummer genau eine Staffel/Folge liefern. Ohne belastbaren
   Episodentitel oder eindeutige Staffel wird übersprungen (`no_title` bzw.
   `season_unknown`). Eine vollständige Suche über alle Staffeln findet nicht
   statt.
2. Die vollständige Seriensuche bei allen für den Lauf konfigurierten
   Anbietern findet genau eine Serienidentität, deren normalisierter Titel
   oder Originaltitel exakt dem normalisierten Serientitel entspricht. Alle
   Ergebnisseiten aller verwendeten Suchanfragen werden geprüft; bei
   unvollständiger Suche wird nicht geschrieben. Identitäten verschiedener
   Anbieter gelten nur bei nachgewiesener gemeinsamer Anbieterkennung als
   dieselbe Serie. Die verpflichtenden Suchbegriffe, Seiten und
   Vollständigkeitsprüfungen stehen in der Dedup-Spec.
3. Die bestimmte Staffel wird bei allen für den Lauf konfigurierten Anbietern
   (TMDb, OMDb) vollständig abgerufen. Ein exakter, normalisierter
   Episodentitel bestimmt die Episodennummer; ein Anbieter mit abweichendem,
   lokalisiertem Titel bestätigt dieselbe Episode über Staffel- und
   Episodennummer sowie übereinstimmende Serien- und Episodenkennungen.
   Teilstring- oder unscharfe Treffer reichen ohne bestätigte Episodennummer
   nicht aus. Liegt kein exakter Titel vor, darf ein eindeutiger
   Staffel-/Folgenhinweis die Episode nur dann bestimmen, wenn alle
   konfigurierten Anbieter diese Nummer führen und ihre Detailangaben
   übereinstimmen.
4. Mehrere passende Titel in einer Staffel, widersprüchliche
   Staffel-/Folgenangaben oder widersprüchliche Episodenkennungen zwischen
   Anbietern führen zum Überspringen (`ambiguous_episode` oder
   `provider_conflict`). Fehlt die bestimmte Episodennummer bei einem
   konfigurierten Anbieter, wird nicht geschrieben.
5. Die vollständige Anbieterauflösung über denselben Weg wie beim manuellen
   Zuordnen (`fetch_choice`) bestätigt die Identität, den Episodentitel und die
   bestehenden Regeln für Produktionsjahr und Anbieterkennungen.
6. Die Aufnahme hat sich seit der Prüfung nicht verändert; der Fingerprint wird
   beim Schreiben erneut geprüft.

Für den Lauf wird zu Beginn festgehalten, welche der beiden Anbieter mit
Schlüssel konfiguriert sind; mindestens einer ist erforderlich. Ein nicht
konfigurierter Anbieter wird im Status als nicht geprüft genannt. Ist ein
konfigurierter Anbieter bei einem für die Entscheidung erforderlichen Abruf
nicht verfügbar oder ist dessen Ergebnis unvollständig, wird nicht
geschrieben – auch wenn der andere Anbieter einen eindeutigen Treffer liefert.
Die Eindeutigkeit bezieht sich damit ausdrücklich auf die vollständig
geprüften konfigurierten Anbieter, nicht auf unbekannte Daten anderer Quellen.
Solche Fehler werden pro Episode gemeldet und beim nächsten Lauf erneut
geprüft.

Für jede Episode gilt ab Beginn ihrer Verarbeitung ein konfigurierbares
Zeitbudget von `series.episode_prefill_timeout_seconds` (Standard 60 Sekunden,
zulässig 15–600) für Suche, Anbieterauflösung und Vorbereitung bis zum
NFO-Commit. Der Wert wird beim Start des Mediamanagement-Jobs festgehalten,
im Dedup-Auftrag als `timeout_seconds` übergeben und gilt für alle Episoden
dieses Laufs; eine Konfigurationsänderung wirkt erst beim nächsten Lauf.
Ist das Budget vor dem Commit aufgebraucht, wird nicht geschrieben und die
Episode als `failed` mit `search_timeout` gezählt. Ein bereits begonnener
atomarer Commit und seine Nacharbeiten werden nicht durch das Zeitlimit
unterbrochen. Die Dedup-Spec regelt die Fristprüfung und die Grenzen bei
blockierenden Dateisystemoperationen. Ein Abbruch beendet die laufende
Episode innerhalb dieser Regeln.

## Schreibweg

Der Job verwendet die Auswahlstruktur von **„Manuell zuordnen“**, aber einen
erweiterten Manual-Worker in Avior-Dedup:

- Prüfung der Anbieterdaten und der Aufnahme-Identität vor dem Schreiben,
- gestagte NFO im selben Verzeichnis,
- atomarer Austausch der NFO,
- Erhalt vorhandener NFO-Inhalte und Ergänzung fehlender Bewertungen,
- Entfernen eines `.scrapefail`-Markers erst nach dem NFO-Commit.

Vor dem NFO-Commit bleiben bei Fehlern die vorhandene NFO bytegleich und der
Fehlermarker unverändert. Der atomare Austausch der NFO ist der Commitpunkt:
Danach gilt die Zuordnung als `applied`, auch wenn das Entfernen des Markers
oder die Indexaktualisierung fehlschlägt. Diese Nacharbeiten werden separat
als ausstehend gemeldet und wiederholbar nachgeholt, ohne die NFO erneut zu
schreiben. Ein zwischenzeitlich veränderter oder neu angelegter Fehlermarker
wird nicht entfernt, sondern als Konflikt gemeldet. `.plot.txt`, `.txt`,
`.log`, Bilder und das Video werden nicht angefasst. Die Indexaktualisierung
erfolgt inkrementell; ein vollständiger Bibliotheksscan ist nicht nötig.

Ein gemeinsamer aufnahmebezogener Schreibschutz muss vor der abschließenden
Prüfung bis einschließlich NFO-Commit von allen beteiligten Schreibpfaden in
beiden Anwendungen eingehalten werden. Seine Einzelheiten und Grenzen stehen
in der ergänzenden Dedup-Spec. Die dafür benötigten persistenten Sperrdateien
liegen in einem gemeinsamen Sperrverzeichnis, nicht als Sidecars neben den
Aufnahmen. Nicht kooperierende externe Programme sind dadurch nicht geschützt.

## Job und Schnittstellen

Die Steuerung liegt in Avior Mediamanagement wie bei den bestehenden
Vorbefüll-Jobs. Avior-Dedup führt Suche, Validierung und Schreiben pro
Episode seriell aus.

Das Zeitbudget wird in der Konfiguration über
`series.episode_prefill_timeout_seconds` (Feld „Zeitlimit pro Episode
(Sekunden)“) bearbeitet. Der Wert gilt nur für neue Läufe; laufende Aufträge
behalten das beim Start übernommene Budget. Management übergibt die aus
Dateiname, Sidecar oder vorhandenem Episodenguide bestimmten
Staffel-/Folgen-Hinweise im Dedup-Auftrag; fehlt ein Hinweis, wird die
Episode übersprungen und nicht über alle Staffeln gesucht.

Neue Admin-Endpunkte in Mediamanagement:

- `POST /api/library/series/episodes/prefill`: startet den Job. Ein zweiter
  Start während eines laufenden Jobs startet keinen zweiten Lauf und liefert
  den aktuellen Status. Ohne gescannten Bibliotheksindex wird mit `409`
  abgelehnt.
- `GET /api/library/series/episodes/prefill`: liefert den Status mit
  `running`, `phase`, `total`, `done`, `applied`, `skipped`, `failed`,
  `current_series`, `current_episode`, `error`, `started_at`, `finished_at`
  und `cancelled` sowie ausstehenden Nacharbeiten und Anbieterhinweisen.
- `DELETE /api/library/series/episodes/prefill`: fordert Abbruch an. Die
  laufende Episode wird noch abgeschlossen; alle bereits geschriebenen NFOs
  bleiben gültig, der Rest bleibt unverändert.

Der Job läuft in einem Hintergrundthread und verwendet eine feste Reihenfolge
(Serie, dann Pfad), damit der Fortschritt nachvollziehbar ist. Er ist
idempotent: erfolgreich geschriebene NFOs erfüllen die Zielbedingung nicht
mehr und werden beim nächsten Lauf übersprungen. Aufträge, bereits übergebene
Dedup-Jobkennungen, Ergebnisse und ausstehende Nacharbeiten werden dauerhaft
gespeichert. Nach einem Neustart verbindet sich Mediamanagement zuerst wieder
mit dem laufenden Dedup-Job oder übernimmt dessen dauerhaftes Ergebnis; ein
unbekannter Ausgang wird ausdrücklich gemeldet und nicht blind erneut
eingereicht. Die Dedup-Spec legt Kennung, Request-, Status- und
Abbruchschnittstelle fest. Erst nach Klärung und Nacharbeiten kann ein neuer
Lauf die noch offenen Aufnahmen bearbeiten. Ein abgebrochener Lauf wird auf
diese Weise abgeschlossen; ein neuer Lauf prüft die verbliebenen Aufnahmen.

Es werden keine parallelen Scraper- oder Manual-Schreibvorgänge ausgeführt.
Ist der Scraper-Arbeitsplatz durch einen anderen Lauf belegt, wartet der Job
(Statusphase `waiting`), bis er frei ist. Während der Job den Arbeitsplatz
nutzt, erhalten andere Scrape-Anfragen weiterhin die bestehende
`409`-Meldung. Während `waiting` ist der Abbruch sofort möglich. Nach Beginn
einer Episode wird der Abbruchwunsch dauerhaft vorgemerkt und an Dedup
weitergegeben; Provider-Aufrufe und begrenzte Wartezeiten dieser Episode
laufen höchstens bis zur Zeitgrenze, einschließlich eines etwaigen vorher
begonnenen NFO-Commits. Danach wird keine weitere Episode begonnen. Der
Abbruch darf den Worker nicht hart beenden.

## Bedienung

Im Kopfbereich von **Medienbibliothek → Serien** erhalten Administratoren
neben **„Serien-Bewertungen vorbefüllen“** den neuen Button
**„NFO zu Episoden ergänzen“**. Der Name grenzt die Aktion von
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
  Episode innerhalb der bestimmten Staffel, Bestätigung lokalisierter Titel
  über Staffel-/Episodennummer und Anbieterkennungen, Überspringen bei
  mehreren Serien, mehreren Episoden, Teilstringtreffern ohne bestätigte
  Nummer, widersprüchlichen Anbietern, fehlendem Titel, fehlendem Staffelhinweis oder
  fehlgeschlagener Auflösung; keine Anfragen an andere Staffeln; keine
  KI-Aufrufe; Identitätsprüfung und atomarer Fehlerpfad des Manual-Workers.
- Mediamanagement: Mindestzahl wie beim Serien-Bewertungs-Prefill, strenger
  Wurzelfilter einschließlich unbekannter Wurzeln;
  Zielauswahl für fehlende, ungültige und unvollständige NFO-Identitäten;
  unangetastete gültige NFOs unabhängig vom Prüfstatus; Fortschritt,
  Idempotenz, Abbruch, konfigurierbares Zeitlimit (einschließlich Übergabe des
  Werts an Dedup), Warten bei belegtem Scraper, Fehlerisolation, Admin-Schutz,
  inkrementelle Metadatenaktualisierung und Wiederaufnahme ausstehender
  Nacharbeiten nach Unterbrechung.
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
