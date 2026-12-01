/**
 * German translation of docs/search.md for the in-app SearchHelp dialog.
 */
export const searchGuideDe = `# Suchsyntax

Die Suchfelder in der Medienbibliothek und die übergreifende Suche in der Übersicht folgen der
Everything-Syntax, soweit der Index sie auswerten kann. Das Bibliotheks-Werkzeug im Chat nimmt
denselben Suchausdruck an.

Die Suche unterscheidet nicht zwischen Groß- und Kleinschreibung: \`wilsberg\` und \`WILSBERG\`
finden dieselben Zeilen.

## Suchoptionen

| Syntax | Bedeutung | Beispiel |
| --- | --- | --- |
| \`wort\` | Der Aufnahmename enthält das Fragment. Mehrere Wörter müssen alle vorkommen. | \`in aller freundschaft\` |
| \`"..."\` | Der Text in Anführungszeichen ist ein Begriff mit Leerzeichen. | \`"in aller freundschaft (1150)"\` |
| \`a\\|b\` | Eine der beiden Seiten passt. Leerzeichen um den Strich sind erlaubt. | \`wilsberg\\|rosenheim\`, \`wilsberg \\| rosenheim\` |
| \`!begriff\` | Die Aufnahme darf den Begriff nicht enthalten. | \`wilsberg !48\` |
| \`*\` | Passt auf beliebig viele Zeichen ohne Pfadtrenner. Ein Platzhaltermuster prüft den gesamten Namen. | \`Z*\`, \`*spessart*\`, \`*Z\` |
| \`**\` | Passt auf beliebig viele Zeichen einschließlich Pfadtrenner. | \`path:/media/**/Z*\` |
| \`?\` | Passt auf genau ein Zeichen ohne Pfadtrenner. | \`?atros*\`, \`11?0\` |
| \`*.ext\` | Die Datei endet auf \`.ext\` (Everything-Kurzform). | \`*.mp4\` |
| \`ext:name\` | Die Datei endet auf \`.name\`. Mehrere Endungen mit \`;\` oder \`\\|\` trennen. | \`ext:mp4\`, \`ext:jpg;png\`, \`ext:mp4\\|mkv\` |
| \`path:text\` | Der vollständige Pfad enthält den Text. | \`path:transcoded\`, \`path:FilmeHD\` |
| \`dm:zeitraum\` | Die Datei wurde in diesem Zeitraum geändert. | \`dm:7d\`, \`dm:today\`, \`dm:2026\`, \`dm:2026-10\`, \`dm:2026-10-21\` |
| \`series:yes\` | Findet Einträge mit Folgennummer oder Einträge, deren Titelanfang mindestens dreimal in der Bibliothek vorkommt. | \`series:yes\` |

Jeder Feldbegriff lässt sich verneinen: \`!ext:mp4\` listet jede Aufnahme, die kein MP4 ist, und
\`!path:transcoded wilsberg\` listet Wilsberg-Aufnahmen außerhalb der transcoded-Ordner.
\`!series:yes\` schließt Serien-Einträge aus.

\`dm:\` akzeptiert diese Zeiträume:

| Wert | Zeitraum |
| --- | --- |
| \`dm:7d\` | die letzten 7 Tage (beliebige Tageszahl) |
| \`dm:today\` | heute, Ortszeit |
| \`dm:2026\` | das Jahr 2026 |
| \`dm:2026-10\` | Oktober 2026 |
| \`dm:2026-10-21\` | genau dieser Tag |

## Wo die Optionen gelten

| Liste | Auswertbare Felder |
| --- | --- |
| Medienbibliothek, Übersichtssuche | Name, Pfad, Endung, Dateizeit, \`series:yes\` |
| Timer-Liste, Timer-Plan | nur Name (Timer haben keinen Pfad und keine Dateizeit) |

Eine Liste ignoriert Feldbegriffe, die sie nicht auswerten kann. In Timer-Listen haben
\`path:\`, \`ext:\` und \`dm:\` keine Wirkung.

## Beispiele

| Anfrage | Ergebnis |
| --- | --- |
| \`in aller freundschaft\` | alle Folgen der Serie |
| \`in aller freundschaft (115*\` | alle Folgen ab 1150 |
| \`"in aller freundschaft (1150)"\` | genau diese Folge |
| \`wilsberg ext:mkv\` | Wilsberg-Aufnahmen als MKV |
| \`*.mp4\` | jede MP4-Datei im Index |
| \`ext:mp4\\|mkv !in aller\` | MP4- und MKV-Aufnahmen ohne die Serie |
| \`tatort* !trailer\` | Tatort-Aufnahmen ohne Trailer |
| \`path:transcoded wilsberg\` | Wilsberg-Kopien in den transcoded-Ordnern |
| \`dm:7d\` | alles aus der letzten Woche |
| \`series:yes\` | Serien-Einträge mit Folgennummer oder mindestens drei Einträgen zum selben Titelanfang |
| \`!series:yes\` | Einträge ohne Serien-Merkmal |
| \`dm:today ext:mkv\` | heutige MKV-Dateien |

## Was dieser Index nicht unterstützt

\`regex:\`, \`content:\`, \`size:\`, \`date:\`, \`dm:\`-Aliase wie \`datemodified:\`, Klammerungen
sowie \`folder:\` / \`file:\` sind nicht implementiert. Ein unbekannter \`dm:\`-Wert erscheint in
\`ignored_terms\`, damit ein leeres Ergebnis erklärt wird.

## Sortierung

Namen, Pfade, Dateizeiten und Folgenkennungen stammen aus dem Scan-Snapshot. Genre,
Jahr, Info-Zeile, Aufnahmedatum, Dauer, Auflösung, Tonspur, Log-Status und Fehlerzahl
stammen aus dem persistenten Metadaten-Index, der nach einem vollständigen Lauf oder
einem Bibliotheks-Rescan im Hintergrund aufgebaut wird.

Server und Oberfläche sortieren Namen identisch (\`Ü\` bei \`U\`, \`ß\` wie \`ss\`), sodass
serverseitige Seitenaufteilung und Tabellensortierung übereinstimmen.
`;
