# zotero-ordnen

Legt die Sammlungen einer Zotero-Bibliothek nach einem Plan an, ordnet die vorhandenen Einträge den neuen Sammlungen zu entfernt danach die Sammlungen, die nicht mehr im Plan stehen, und importiert Dateien nach einer Einteilungstabelle in die passenden Sammlungen. Das Programm spricht mit der lokalen Schnittstelle, die Zotero ab Version 10 unter `http://localhost:23119/api/` anbietet, und braucht weder ein Konto bei zotero.org noch einen API-Schlüssel von dort. Es nutzt nur die Standardbibliothek von Python ab 3.11.

## Voraussetzungen

Zotero 10 oder neuer muss laufen. In Zotero unter Einstellungen, Erweitert, muss erlaubt sein, dass andere Anwendungen auf diesem Rechner mit Zotero kommunizieren. Lesen geht dann ohne weiteres. Zum Schreiben fragt Zotero beim ersten schreibenden Lauf in einem Dialog nach. Ein Lauf ändert viele Einträge, deshalb ist dort „Immer erlauben“ zu wählen. Der Schlüssel liegt danach in `~/.config/zotero-ordnen/schluessel` (Rechte 600) und gilt für alle Bibliotheken, die das Zotero-Konto bearbeiten darf, einschließlich Löschen. Zurückziehen lässt er sich in Zotero unter Einstellungen, Erweitert, mit „Clear Write Authorizations“. Danach die Datei löschen.

Vor dem ersten schreibenden Lauf bei geschlossenem Zotero `zotero.sqlite` aus dem Datenordner sichern.

## Aufruf

```
python3 zotero_ordnen.py sammlungen
python3 zotero_ordnen.py sammlungen --schreiben
python3 zotero_ordnen.py umsortieren [--ausfuehrlich]
python3 zotero_ordnen.py umsortieren --schreiben
python3 zotero_ordnen.py aufraeumen
python3 zotero_ordnen.py aufraeumen --schreiben
python3 zotero_ordnen.py importieren [--tabelle DATEI]
python3 zotero_ordnen.py importieren --schreiben [--grenze N]
```

Ohne `--schreiben` ist jeder Befehl ein Probelauf und ändert nichts. `sammlungen` legt alle Sammlungen aus dem Plan an, die es noch nicht gibt, Elternsammlungen vor ihren Untersammlungen. `umsortieren` fügt jedem Eintrag die Zielsammlungen hinzu, die sich aus seinen bisherigen Sammlungen oder aus einer Einzelregel ergeben. Bisherige Sammlungen entfernt es nicht. `umsortieren` bricht ab, solange Zielsammlungen fehlen. `aufraeumen` löscht alle Sammlungen, deren Pfad nicht unter `struktur` steht, Untersammlungen vor ihren Eltern. Die Einträge bleiben erhalten. Vorher prüft der Befehl, ob jeder Eintrag aus diesen Sammlungen auch in einer Sammlung des Plans liegt. Fehlt das bei auch nur einem Eintrag, löscht er nichts und nennt die betroffenen Titel.

Jede Änderung eines Eintrags geht mit `If-Unmodified-Since-Version` an Zotero. Hat sich ein Eintrag seit dem Lesen geändert, lehnt Zotero die Änderung ab, und das Programm hält an.

## Import

`importieren` liest eine Einteilungstabelle (Tabulator getrennt, Standard `~/.local/state/zotero-aufraeumen/zotero_einteilung_vorschlag.tsv`) mit den Spalten `art`, `ziel`, `sicherheit`, `grund`, `datei` und `MB`. Importiert werden nur Zeilen mit `art` gleich `Zotero`. `ziel` ist der Pfad der Zielsammlung. Steht in `grund` am Ende „zusätzlich“ mit einem weiteren Sammlungspfad, kommt der Anhang auch dorthin. `datei` ist relativ zu `~/Nextcloud/Wolkenstadt`, bei Pfaden, die mit `Downloads/` beginnen, relativ zum Home-Verzeichnis.

Jede Datei wird als eigenständiger Anhang mit gespeicherter Datei angelegt und über den Upload der lokalen Schnittstelle in den Zotero-Datenordner kopiert. Die Quelldatei bleibt unverändert. Titel und Metadaten holt danach Zotero selbst: Anhänge markieren und im Kontextmenü „Metadaten abrufen“ wählen. Zeilen, deren `grund` mit „Kapitel eines Lehrbuchs“ beginnt, werden je Ordner mit `pdfunite` (poppler-utils) in Dateinamensreihenfolge zu einer PDF zusammengeführt. Heißt der Ordner „Titel (Autor)“, bekommt der Anhang den Titel „Autor - Titel“.

Vor dem Import berechnet das Programm für jede Datei die MD5-Prüfsumme und überspringt Dateien, die schon als Anhang in Zotero liegen. Jeder fertige Anhang wird mit Schlüssel und Prüfsumme in `~/.local/state/zotero-aufraeumen/import_protokoll.tsv` vermerkt. Ein abgebrochener Lauf lässt sich deshalb einfach neu starten. Anhänge, die ein abgebrochener Lauf ohne Datei hinterlassen hat, erkennt der nächste Lauf am Titel und am fehlenden MD5-Wert, sofern sie höchstens drei Tage alt sind, und löscht sie vorher. Scheitert das Hochladen einer Datei auch beim zweiten Versuch, löscht das Programm den eben angelegten Anhang wieder, macht mit der nächsten Datei weiter und schreibt die gescheiterten Dateien nach `~/.local/state/zotero-aufraeumen/import_fehlgeschlagen.tsv`. In Zotero 10.0.8 scheiterten so Dateien um 300 MB mit Fehler 500, solche Dateien lassen sich in Zotero von Hand in die Sammlung ziehen. Mit `--grenze N` importiert ein Lauf höchstens N Anhänge, etwa für einen ersten Versuch mit wenigen Dateien.

## Plan

Standardort ist `~/.config/zotero-ordnen/plan.toml`, ein anderer Ort geht mit `--plan`. Sammlungen werden als Pfad mit `/` angegeben. Namen dürfen deshalb keinen Schrägstrich enthalten.

```toml
struktur = [
  "01 Soziologie",
  "01 Soziologie/Soziologische Theorie",
  "50 Projekte",
  "50 Projekte/Gabe und Fediverse",
]

[umsortieren]
"Alte Sammlung" = ["01 Soziologie/Soziologische Theorie"]
"Alte Sammlung/Untersammlung" = ["50 Projekte/Gabe und Fediverse"]

[[einzeln]]
titel = "Politik der Gabe: Für ein Anderes Zusammenleben"
ziel = ["50 Projekte/Gabe und Fediverse", "01 Soziologie/Soziologische Theorie"]
```

Unter `umsortieren` steht für jede alte Sammlung, wohin ihre Einträge kommen. Ein Eintrag aus mehreren alten Sammlungen bekommt die Ziele aller dieser Sammlungen. Eine Einzelregel unter `einzeln` ersetzt diese Ziele für einen bestimmten Eintrag. Verglichen wird über den Titel, wobei HTML-Auszeichnung, Satzzeichen, Leerzeichen sowie Groß- und Kleinschreibung keine Rolle spielen. Einzelregeln, zu denen sich kein Eintrag findet, meldet der Probelauf.

## Grenzen

Das Programm arbeitet nur mit „Meine Bibliothek“ (`users/0`), nicht mit Gruppenbibliotheken. Einträge löscht es nicht.

## Lizenz

GPL-3.0-or-later, siehe `LICENSE`.
