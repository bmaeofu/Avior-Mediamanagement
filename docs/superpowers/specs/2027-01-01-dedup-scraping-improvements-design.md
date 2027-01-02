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

- Geprüft wird die durch einen eindeutigen Staffelhinweis bestimmte Staffel
  bei allen zu Laufbeginn mit Schlüssel konfigurierten Anbietern (TMDb und
  OMDb); mindestens einer ist erforderlich, nicht konfigurierte Anbieter
  werden als nicht geprüft ausgewiesen. Ein Durchsuchen aller Staffeln findet
  nicht statt. Ohne eindeutigen Staffelhinweis liefert der Resolver `none`
  mit `season_unknown` und die Automatik überspringt die Episode. Für jeden
  konfigurierten Anbieter müssen alle erforderlichen Suchseiten und die
  bestimmte Staffel vollständig vorliegen, andernfalls ist das Ergebnis
  `unavailable` und es wird nicht geschrieben. Anbieterantworten werden
  innerhalb des Resolver-Aufrufs wiederverwendet.
- Eine Suchgrenze, abgeschnittene, ungültige oder nicht erreichbare Seiten
  gelten nicht als vollständige Suche. Treffer verschiedener Anbieter werden
  nur bei nachgewiesener übereinstimmender Serienidentität zusammengeführt;
  fehlt dieser Nachweis, ist die Zuordnung nicht eindeutig.
- Die Automatik verwendet für jede Aufnahme die von `build_title_candidates`
  gelieferten Basis- **und** Variantentitel sowie das vorhandene `Series=`
  aus dem Aufnahme-Kontext, jeweils ohne leere und case-insensitiv doppelte
  Begriffe. Jeder dieser Begriffe wird bei jedem konfigurierten Anbieter
  ausdrücklich als Seriensuche angefragt; ein Treffer beendet weder die
  übrigen Anfragen noch deren Paginierung. Die Begriffe dienen nur der
  Suche: Die Schreibfreigabe erfordert weiterhin den exakten Vergleich mit
  dem abgeleiteten Serientitel, nicht nur mit einer Suchvariante.
- Für jede Seriensuche werden alle vom Anbieter gemeldeten Seiten ab Seite 1
  vollständig gelesen. Ein ausdrücklich bestätigtes „keine Treffer“ ist
  vollständig; fehlende oder widersprüchliche Seiten- und Trefferzahlen,
  nicht abrufbare Seiten oder ein vom Anbieter gesetztes Limit vor dem Ende
  der Trefferliste sind es nicht. Für die einzige in Betracht kommende Serie
  wird ausschließlich die bestimmte Staffel mit allen dort ausgewiesenen
  Episoden vollständig abgerufen; fehlen dafür erforderliche Identitäten oder
  ist die Staffelliste oder Antwort unvollständig, lautet das Ergebnis
  `unavailable`. Eine nicht vorhandene, ausdrücklich als solche bestätigte
  Staffel ist kein Netzwerkfehler.
- Die Bewertung liefert exakte und – nur für Anzeigezwecke –
  Teilstring-Treffer getrennt (`exact: true/false`).
- Für die Automatik muss es genau eine Serienidentität und genau eine
  Episodenidentität geben. Ein exakter Titel bestimmt die Episodennummer; ein
  anderer Anbieter darf dieselbe Episode über Staffel-/Episodennummer und
  übereinstimmende Kennungen bestätigen, auch wenn sein lokalisierter Titel
  abweicht. Fehlt ein exakter Titel, kann ein eindeutiger Staffel-/Folgenhinweis
  die Nummer bestimmen, wenn alle konfigurierten Anbieter diese Nummer führen
  und ihre Details übereinstimmen. Teilstringtreffer ohne bestätigte Nummer,
  mehrere passende Episoden, fehlende Zielnummern oder widersprüchliche
  Anbieterangaben ergeben `ambiguous`/`provider_conflict` und keinen Schreibvorgang.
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

Jeder Eintrag in `ambiguous` enthält mindestens Titel, Staffel, Folge und
Anbieterquelle. Die Mediamanagement-Preview-Validierung und die Frontend-Typen
geben die Liste ausdrücklich weiter. Beim Klick auf eine Alternative lädt der
Dialog zunächst deren Staffel über die bestehende `episodes`-Operation; erst
ein dort angebotener Kandidat kann manuell ausgewählt und bestätigt werden.
So bleibt die Prüfung gegen die aktuelle Dedup-Session erhalten, auch wenn
Alternativen aus unterschiedlichen Staffeln stammen.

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
  Die Automatik schreibt bei unvollständiger Prüfung auch dann nicht, wenn
  ein anderer Anbieter einen Treffer liefert. Der Grund erscheint als sicherer
  Warnhinweis ohne vollständige URL oder Schlüssel.
- **Abbruch:** Ein Abbruch während der laufenden Episode wird vorgemerkt;
  deren Wartezeiten und Aufrufe laufen bis zum Ergebnis beziehungsweise zum
  Zeitlimit der Episode. Danach beginnt keine weitere Episode. Während der
  Wartephase vor Jobübernahme kann sofort abgebrochen werden.

### Zeitbudget der Automatik

Für jede Episode beginnt bei deren Verarbeitung eine monotone Frist von
`timeout_seconds` aus dem Jobauftrag. Mediamanagement setzt sie aus
`series.episode_prefill_timeout_seconds` (Standard 60 Sekunden, zulässig
15–600); Dedup prüft den ganzzahligen Wert und lehnt fehlende oder ungültige
Angaben ab. Die Frist umfasst den Aufnahme-Kontext, die vollständige Suche,
Retries und Wartezeiten, `fetch_choice`, NFO-Vorbereitung und Sperrwartezeit
bis unmittelbar vor dem NFO-Commit. Das Budget gilt nur für die neue
Automatik, nicht für den manuellen Dialog.

Ist die Frist vor dem Commit erreicht, wird die Episode mit `failed` und
`search_timeout` abgeschlossen; NFO und Fehlermarker bleiben unverändert.
Unvollständige Suchergebnisse werden niemals für eine Schreibfreigabe
verwendet. Der nächste Lauf darf die Episode erneut prüfen. Ein schon vor
Fristablauf begonnener atomarer Commit wird zu Ende geführt; danach gelten
`applied` und die Regeln für ausstehende Nacharbeiten. Die Frist begrenzt
folglich die Entscheidung zum Schreiben, nicht die Dauer solcher
Nacharbeiten.

Jeder Providerabruf einschließlich der abschließenden Anbieterauflösung
verwendet die verbleibende Zeit; Retries und Backoff enden spätestens mit der
Frist. Die Implementierung muss auch DNS-Auflösung und Antwortlesen begrenzen;
ein alleiniger Requests-Timeout pro Socket genügt nicht als Gesamtfrist.
Vor jedem weiteren Abruf, nach Rückkehr blockierender Arbeit und unmittelbar
vor dem Commit wird die Frist erneut geprüft. Nicht unterbrechbare
Dateisystemaufrufe können die Rückmeldung über die Frist hinaus verzögern;
nach ihrer Rückkehr darf bei abgelaufener Frist kein Commit mehr beginnen.
Der Abbruchwunsch des Jobs wird während der Episode vorgemerkt und ändert
diese Frist nicht; nach `search_timeout` wird keine nächste Episode begonnen,
wenn ein Abbruch vorliegt.

Für die automatische Episoden-Vorbefüllung kann Mediamanagement die offenen
Episoden einer Serie als geordnete Pfadliste an einen Dedup-Job übergeben.
Der Job verarbeitet die Episoden weiterhin streng nacheinander, teilt aber
den Provider-Cache. Die Fortschritts- und Ergebnisdaten bleiben pro Episode
erhalten.

## 3. Robuster NFO-Schreibpfad

Der gemeinsame Auswahl-Worker in `selected_recordings.py` wird für die neue
Automatik um einen sicheren „NFO anlegen oder ersetzen“-Pfad erweitert:

- **Fehlende NFO:** Vorheriger Zustand ist „nicht vorhanden“. Die neue NFO
  wird mit `write_manual_nfo` gestaggt, erneut geprüft und erst dann atomar
  im Aufnahmeverzeichnis angelegt.
- **Ungültige NFO:** Eine nicht lesbare oder nicht parsbare NFO wird
  übersprungen, weil ihr Inhalt nicht zuverlässig erhalten werden kann.
  Parsbare NFOs ohne gültige Identität werden nur bei sicherer Übernahme
  ihrer Inhalte bearbeitet; bis zum Austausch bleiben ihre Bytes unverändert.
- **Daten erhalten:** Die Automatik ergänzt die Identitätsfelder in einer
  Kopie der bestehenden NFO statt sie aus der Manual-Vorlage neu aufzubauen.
  Bestehende nicht zur Identität gehörende Elemente, Attribute und Bewertungen
  bleiben semantisch erhalten; verfügbare Anbieterbewertungen werden nur
  ergänzt, wenn für den jeweiligen Anbieter noch keine vorhanden sind.
  Können Inhalt, XML-Struktur oder bestehende Identitätsangaben nicht
  widerspruchsfrei erhalten beziehungsweise ergänzt werden, wird
  übersprungen. Nur bei fehlender NFO wird eine neue Vorlage angelegt.
  Für vorhandene NFOs verwendet die Automatik einen separaten Merge-Helfer,
  nicht `write_manual_nfo`. Der bestehende manuelle Schreibpfad bleibt
  unverändert.
- **Grenzen der Übernahme:** Bei einer bestehenden NFO dürfen nur das
  Wurzelelement zu `episodedetails` umbenannt sowie die für
  `manual_identity` benötigten `uniqueid`-, `tmdb_series_id`-,
  `imdb_series_id`-, `season`- und `episode`-Angaben ergänzt werden. Bereits
  vorhandene Angaben dieser Felder werden nicht entfernt oder geändert;
  sie müssen zur aufgelösten Identität passen. Die übrigen Elemente
  einschließlich `id`, Titel, Plot, `nfostatus`, eigener Erweiterungen und
  aller bestehenden Bewertungen sowie Attribute, Reihenfolge, Text,
  Namensräume, Kommentare und Verarbeitungsanweisungen bleiben erhalten.
  Neue Providerbewertungen werden zusätzlich eingefügt, ohne bestehende
  Bewertungen oder deren Attribute zu ändern. XML-Formatierung und Präfixe
  dürfen sich ändern, soweit die genannten Inhalte erhalten bleiben.
  Nicht lesbares oder nicht parsbares XML, doppelte oder widersprüchliche
  Identitätsfelder, nicht passende vorhandene Kennungen und XML-Konstrukte,
  deren Erhalt nicht nachweisbar ist, ergeben den Status `skipped` mit dem
  Grund `nfo_not_preservable`. Die gestagte NFO wird vor dem Commit sowohl auf
  gültige neue Identität als auch auf den Erhalt der übrigen Inhalte geprüft.
  Der Index-Refresh darf für diese Automatik nicht voraussetzen, dass ein
  vorhandener `nfostatus` auf `nfo file ok` geändert wurde.
- **Vorhandene gültige Identität:** Vor dem Schreiben wird mit
  `manual_identity` geprüft, ob bereits eine gültige Episodenidentität
  vorliegt. In diesem Fall wird die Aufnahme übersprungen und nicht
  überschrieben.
- **Konkurrierender Wechsel:** Alle beteiligten NFO-Schreibwege beider
  Anwendungen – Automatik, Manual, Rescrape, Add Rating, NFO löschen und
  Mark OK einschließlich ihrer ausführenden Worker – verwenden dieselbe
  pro Aufnahme und prozessübergreifend wirksame Sperre auf dem gemeinsam
  eingebundenen Dateisystem. Sie wird vor der abschließenden Fingerprint-,
  Existenz- und Inhaltsprüfung erworben und erst nach dem atomaren NFO-Commit
  freigegeben. Fehlende NFO und fehlende relevante Sidecars sind eigene
  Fingerprint-Zustände. Ein abweichender Zustand verhindert den Commit.
  Das Verfahren und seine Sperrsemantik müssen auf dem eingesetzten
  Dateisystem verifiziert sein; ist die Sperre nicht verfügbar, wird nicht
  geschrieben. Nicht kooperierende externe Schreibprogramme sind von dieser
  Garantie ausgenommen; ein bloßer Vorher-Vergleich ist keine atomare
  Compare-and-swap-Operation.
- **Commit und Nacharbeiten:** Der atomare NFO-Austausch beziehungsweise das
  atomare Anlegen ist der Commitpunkt. Vorherige Fehler lassen NFO und Marker
  unverändert. Nach dem Commit ist das Ergebnis `applied`; Markerentfernung
  und Indexaktualisierung sind getrennte, dauerhaft vermerkte und wiederholbare
  Nacharbeiten. Ihr Fehlschlag wird ausdrücklich gemeldet, aber nicht als
  fehlgeschlagener NFO-Schreibvorgang oder Anlass zum erneuten Schreiben
  ausgegeben. Die Marker-Nacharbeit hält dieselbe Sperre und entfernt nur den
  zuvor erfassten, unveränderten Marker; bei einem neuen oder geänderten
  Marker meldet sie einen Konflikt statt ihn zu löschen. Ein Prozessabbruch
  zwischen diesen Schritten darf keine Nacharbeit verlieren. Video, `.txt`,
  `.log`, `.plot.txt` und Bilder bleiben unangetastet.

Der bestehende `manual`, `rescrape`- und `add_rating`-Ablauf behält zunächst
seine bisherigen Vorbedingungen. Die neue Automatik nutzt den erweiterten
Pfad ausdrücklich; eine spätere Freigabe für weitere Aktionen ist ein eigener
Schritt.

### Konkreter Sperrvertrag

Für die bestehende Unraid-Konfiguration liegt das gemeinsame Verzeichnis
`/media/tv/.avior-nfo-locks` auf dem in beiden Containern eingebundenen,
beschreibbaren `/mnt/user/media/tv`. Beide Anwendungen bilden den Schlüssel
aus dem unter `/media` validierten, kanonischen absoluten Videopfad und
verwenden denselben SHA-256-Hexwert als Namen einer regulären Sperrdatei in
diesem Verzeichnis. Die Datei wird ohne Symlink-Verfolgung geöffnet und
niemals gelöscht oder ersetzt; ein exklusives Linux-`flock` auf ihrem offenen
Dateideskriptor wird bis zum Ende des geschützten Abschnitts gehalten.
Alle genannten Schreibpfade verwenden denselben Schlüssel und dieselbe
Sperre, auch für Aufnahmen außerhalb von `/media/tv`. Verzeichnis und Dateien
müssen für beide Container zugänglich sein.

Vor Freigabe der Funktion wird auf der tatsächlich eingesetzten
Unraid-/SMB-/CIFS-Mountkonfiguration ein Zwei-Prozess-Test **zwischen den
beiden Containern** verlangt: Während einer die Datei exklusiv sperrt, muss
der andere an derselben Datei mit nichtblockierendem `flock` scheitern und
nach Freigabe erfolgreich sein. Dabei wird auch geprüft, dass beide denselben
gemeinsamen Sperrdatei-Inode sehen. Die Prüfung wird nach Neustart oder
Mountwechsel wiederholt; ein nicht verfügbarer, nicht beschreibbarer oder
nicht verifizierter Sperrbereich, ein Lockfehler oder ein erkannter Verlust
der Sperrverbindung verhindert den Schreib-Commit und wird gemeldet. Die
Sperre ist kooperativ: Ein erfolgreicher Test schützt nicht gegen externe
Programme, die sie nicht verwenden, und behauptet keine Absicherung gegen
nicht erkennbare Dateisystem- oder Netzwerkfehler.

## 4. Einheitliche Identität und Ergebnisgründe

`manual_identity` bleibt die einzige Regel für gültige explizite
Episodenidentitäten. Die Automatik und der manuelle Schreibpfad verwenden sie
gemeinsam.

Die neue Automatik-Aktion liefert pro Aufnahme einen Status:

- `applied` — NFO erfolgreich geschrieben,
- `skipped` — bewusst nicht geschrieben, zum Beispiel `identity_present`,
  `no_title`, `season_unknown`, `no_series`, `ambiguous_series`, `no_episode`,
  `ambiguous_episode`, `provider_conflict` oder `nfo_not_preservable`,
- `failed` — technischer Fehler, zum Beispiel `provider_unavailable`,
  `search_timeout`, `recording_changed` oder `write_failed`.

Die bestehenden Job-Felder `ok` und `failed` bleiben für kompatible Aufrufe
erhalten; die neue Aktion ergänzt `status`, `reason` und die Zählung
`skipped`. Für sie gilt `done = ok + skipped + failed`, wobei `ok` die
`applied`-Ergebnisse zählt. Der Mediamanagement-Client und seine strikte
Statusvalidierung werden entsprechend erweitert; bestehende Aktionen
behalten ihren bisherigen Vertrag. Ein `applied`-Ergebnis weist ausstehende
Nacharbeiten gesondert aus. Fehlermeldungen enthalten niemals Zugangsdaten
oder vollständige Provider-URLs.

## 5. Job-Grenze und Wiederaufnahme

Mediamanagement vergibt und speichert vor dem Absenden eine eindeutige
Auftragskennung. Dedup nimmt dieselbe Kennung idempotent an und stellt über
sie den Auftrag und seine Ergebnisse dauerhaft abrufbar bereit. Ein
wiederholtes Absenden derselben Kennung mit anderen Daten wird abgelehnt.
Damit lässt sich ein verlorenes POST-Ergebnis durch Statusabfrage klären,
ohne einen zweiten Worker zu starten.

Der zusätzliche Dedup-Vertrag verwendet den bestehenden authentifizierten
Selection-Zugang und ist unabhängig von den bisherigen numerischen Job-IDs:

- `POST /api/selection/episode-prefill/jobs` mit
  `{"client_job_id":"<uuid>", "series_name":"<Serienname>",
  "timeout_seconds":<int>, "paths":["<absoluter Videopfad>"],
  "hints":{"<absoluter Videopfad>":{"season":<int|null>,"episode":<int|null>}}}`
  nimmt eine geordnete, nichtleere Pfadliste einer Serie an. Die optionalen
  `hints` enthalten die von Mediamanagement aus Dateiname, Sidecar oder
  vorhandenem Episodenguide bestimmten Staffel-/Folgen-Hinweise; fehlt oder
  widerspricht ein Hinweis, wird die Episode nicht über alle Staffeln
  gesucht, sondern übersprungen. `client_job_id` ist eine von
  Mediamanagement vor dem Absenden dauerhaft gespeicherte UUID;
  `timeout_seconds` ist eine ganze Zahl von 15 bis 600 und stammt aus
  `series.episode_prefill_timeout_seconds`. Dedup validiert Pfade und Anfrage,
  speichert Kennung und Payload vor der Annahme dauerhaft und antwortet mit
  `202` und `{"client_job_id":"<uuid>"}`. Wiederholung mit gleicher Kennung
  und gleichem Payload liefert dieselbe Kennung, mit abweichendem Payload
  `409`; auch ein geänderter `timeout_seconds`-Wert ist ein abweichender
  Payload. Ist der Arbeitsplatz belegt, liefert die erste Annahme `409`;
  Mediamanagement wartet und verwendet für den erneuten Versuch dieselbe
  Kennung und denselben Payload.
- `GET /api/selection/episode-prefill/jobs/{client_job_id}` liefert
  `client_job_id`, `running`, `cancelled`, `total`, `done`, `ok`, `skipped`,
  `failed`, `current`, `error` und `results`. Jedes abgeschlossene Ergebnis
  enthält `path`, `status`, `reason` und ausstehende Nacharbeiten. Die
  Ergebnisse bleiben nach Neustart abrufbar; ein unbekannter Auftrag liefert
  `404`.
- `DELETE /api/selection/episode-prefill/jobs/{client_job_id}` merkt den
  Abbruch dauerhaft vor und antwortet mit `202`; für bereits beendete
  Aufträge ist die Anfrage ebenfalls idempotent. Ein unbekannter Auftrag
  liefert `404`. Der Status zeigt den Abschluss erst nach Beendigung der
  aktuellen Episode.

Nach einer verlorenen POST-Antwort fragt Mediamanagement zuerst mit der
gespeicherten Kennung ab. Nur bei bestätigtem `404` darf es denselben POST
mit derselben Kennung und unverändertem Payload wiederholen; bei fehlender
Erreichbarkeit wartet es und meldet den ungeklärten Zustand. Gleichzeitige
Wiederholungen derselben Kennung dürfen höchstens einen Worker erzeugen.
Für jede weitere Serien-Pfadliste wird eine eigene Kennung vor dem Absenden
gespeichert.

Dedup protokolliert je Episode vor dem Commit die geplante Identität, den
Vorherzustand und den Fingerprint der fertig gestagten NFO sowie danach das
Ergebnis und ausstehende Nacharbeiten dauerhaft.
Nach eigenem Neustart wird ein unterbrochener Commit anhand dieses Journals
und der NFO unter derselben Sperre geklärt; ein nicht eindeutig klärbarer
Ausgang wird als solcher gemeldet und nicht automatisch erneut geschrieben.
Bereits bestätigte Ergebnisse bleiben abrufbar. Mediamanagement speichert die
Dedup-Kennung und übernimmt Ergebnisse nach eigener Wiederverbindung;
ausstehende Indexaktualisierungen werden auch für bereits gültige NFOs
nachgeholt. Ein neuer Lauf beginnt erst nach Klärung des alten Auftrags.
Dedup darf nach einem Serverneustart keinen zweiten Worker starten, solange
der frühere Worker noch läuft oder dessen Zustand nicht geklärt ist.

Die Abbruchanforderung wird über eine idempotente Dedup-Schnittstelle
dauerhaft vorgemerkt. Die aktuelle Episode endet regulär oder bei Erreichen
ihres Zeitbudgets; ein bereits begonnener Commit wird nicht hart
unterbrochen. Danach wird kein weiterer Pfad begonnen. Bei verlorenem
Kontakt gilt der Auftrag bis zur bestätigten Beendigung weiter als aktiv.

## 6. Betroffene Module und Tests

| Modul | Änderung | Testschwerpunkt |
|---|---|---|
| `scraper/manual_providers.py` | Gemeinsamer Resolver, Cache, Backoff, strukturierte Mehrdeutigkeiten | eindeutige/mehrdeutige Treffer, Anbieterkonflikte, Teilstring-Ablehnung in der Automatik, Cache- und Retry-Verhalten, Abbruch |
| `scraper/manual_candidates.py` | Fassade für den Resolver, keine LLM-/Plot-Nutzung in der Automatik | Aufnahmekontext, Ergebnisweitergabe, identische Regeln für manuellen und automatischen Weg |
| `scraper/manual_nfo.py` | `manual_identity` für beide Fälle, `write_manual_nfo` nur für neue NFOs, separater Merge-Helfer für bestehende NFOs | gültige Identität unangetastet, Daten beim Merge erhalten, geschriebene NFO erneut validiert |
| `selected_recordings.py` | NFO bei fehlender oder erhaltbar unvollständiger NFO anlegen/ergänzen, Statusunterscheidung, neue Automatikaktion | fehlende, nicht parsbare und unvollständige NFO, atomarer Fehlerpfad, Sidecars und `.scrapefail`, keine LLM-/Plot-Aufrufe |
| `server/selection_routes.py` | Mehrpfad-Automatikjob, gemeinsame Sperre, Ergebnisstatus, `ambiguous` in der Suggest-Antwort | Ergebnis `applied`/`skipped`/`failed`, parallele Jobs erhalten `409`, Pfad- und Admin-Prüfung, mehrdeutige Vorschläge |
| `frontend/src/components/dialogs/ManualScrapeDialog.vue` und `frontend/src/composables/useManualScrape.ts` | Mehrdeutige Episodenvorschläge als Auswahl anzeigen, keinen Treffer automatisch vorauswählen | genau ein Treffer bleibt automatisch markiert; mehrere Treffer sind manuell auswählbar |
| `server/selection_settings.py` | Nur falls erforderlich: feste sichere Konfiguration für die Automatik | gespeicherte Optionen lösen keine LLM-Prüfung aus |
| Mediamanagement: `scrape_rescrape.py`, `app.py` und Frontend-Typen | Preview- und Ergebnisverträge, gemeinsame Sperre, persistente Jobwiederaufnahme und Nacharbeiten | Mehrdeutigkeit über mehrere Staffeln, `skipped`, verlorene Antworten und Neustarts |

Zusätzlich:

- Regressionstests für die bestehenden Aktionen `rescrape`, `add_rating` und
  `manual` sowie die Preview-Endpunkte.
- Keine echten Provider-Aufrufe in Tests; HTTP-Antworten werden über
  Attrappen bzw. vorhandene Testmuster ersetzt.
- Ein kombinierter Test mit mehreren Episoden einer Serie prüft, dass der
  Cache Serien-/Staffeldaten teilt und höchstens ein Schreibzugriff
  gleichzeitig läuft.
- Tests für unvollständige Suchseiten und Providerausfälle, nicht parsbare und
  datenreiche NFOs, konkurrierende beteiligte Schreibpfade, Abbruch während
  Retry und Commit sowie Neustart unmittelbar vor und nach dem Commit.
- Tests für die konfigurierte `timeout_seconds`-Frist während Suche, Retry,
  Anbieterauflösung und Sperrwartezeit sowie unmittelbar vor und nach Beginn
  des Commits; ungültige oder fehlende Zeitwerte werden abgelehnt, bei
  Timeout vor dem Commit bleiben NFO und Marker unverändert.
- Tests für Staffelhinweise: nur die bestimmte Staffel wird abgefragt, keine
  Anfragen an andere Staffeln; fehlender oder misslungener Hinweis führt zu
  `season_unknown` ohne Schreibvorgang.
- Der Zwei-Container-Sperrtest auf dem tatsächlich verwendeten Mount ist eine
  Deployment-Voraussetzung; zusätzlich testen automatisierte Tests den
  Lockvertrag, Fehlerfälle, idempotente Auftragsannahme und Wiederanbindung.
- README in beiden Repositorys um die neue Aktion, Ergebnisgründe,
  Zeitkonfiguration und Sicherheitsgrenzen ergänzen.

## Nicht-Ziele

- Keine automatische Korrektur bereits gültiger, aber fachlich falscher NFOs.
- Kein vollständiger Durchlauf aller Staffeln zur Episodensuche.
- Keine LLM-/Plot-Freigabe für automatische Schreibentscheidungen.
- Keine Änderung an der bestehenden manuellen Bewertungs- und Rankinglogik
  außer der gemeinsamen Vorschlagsauflösung.
- Kein dauerhafter Provider-Cache und keine Speicherung von Providerantworten
  auf Platte.
- Kein automatischer Start von Scans, Jobs oder Zeitplänen.
- Kein Dry-Run in dieser ersten Spezifikation; ein solcher kann später als
  eigener Bedienmodus ergänzt werden.
