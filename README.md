# zotero-ordnen

Legt die Sammlungen einer Zotero-Bibliothek nach einem Plan an, ordnet die vorhandenen Einträge den neuen Sammlungen zu, entfernt danach die Sammlungen, die nicht mehr im Plan stehen, legt neue PDFs mit Angaben zu ihrer DOI oder ISBN als Einträge an, importiert Dateien nach einer Einteilungstabelle in die passenden Sammlungen, versieht Scans mit einer Textschicht, verkleinert große PDF-Anhänge, hängt heruntergeladene PDFs per ISBN oder DOI an vorhandene Einträge, prüft Literaturlisten gegen den Katalog einer Bibliothek im K10plus, gleicht Ordner gegen die Bibliothek ab, damit Dateien, die schon in Zotero liegen, gelöscht werden können, und entfernt Vermerke aus dem Feld Extra. Das Programm spricht mit der lokalen Schnittstelle, die Zotero ab Version 10 unter `http://localhost:23119/api/` anbietet, und braucht weder ein Konto bei zotero.org noch einen API-Schlüssel von dort. Es nutzt nur die Standardbibliothek von Python ab 3.11.

Alle Befehle mit ihren Optionen beschreibt `man zotero-ordnen`. Die Manpage liegt unter `man/`, verknüpft wird sie mit `ln -s ~/Arbeitsmappe_Lokal/Code/zotero-ordnen/man/zotero-ordnen.1 ~/.local/share/man/man1/`.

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
python3 zotero_ordnen.py einlegen DATEI ... [--sammlung NAME] [--zusammen] [--kennung DOI|ISBN] [--ohne-aufbereitung]
python3 zotero_ordnen.py einlegen --schreiben DATEI ... [--behalten]
python3 zotero_ordnen.py importieren [--tabelle DATEI]
python3 zotero_ordnen.py importieren --schreiben [--grenze N] [--verkleinern-ab MB] [--dpi N] [--hoechstens MB]
python3 zotero_ordnen.py eingang [--schreiben]
python3 zotero_ordnen.py anhaengen [--ordner DIR] [--schreiben] [--aufraeumen]
python3 zotero_ordnen.py aufbereiten [--ab MB] [--je-seite KB] [--dpi N] [--ohne-texterkennung] [--erneut] [--nur SCHLÜSSEL ...] [--probe N]
python3 zotero_ordnen.py aufbereiten --schreiben [--ab MB] [--je-seite KB] [--dpi N] [--ohne-texterkennung] [--erneut] [--nur SCHLÜSSEL ...]
python3 zotero_ordnen.py katalog [--tabelle DATEI] [--ausgabe DATEI] [--datenbank NAME] [--link URL]
python3 zotero_ordnen.py abgleich ORDNER ... [--flach ORDNER] [--bericht DATEI] [--loeschen]
python3 zotero_ordnen.py extra MUSTER [--schreiben]
```

Ohne `--schreiben` ist jeder Befehl ein Probelauf und ändert nichts. `sammlungen` legt alle Sammlungen aus dem Plan an, die es noch nicht gibt, Elternsammlungen vor ihren Untersammlungen. `umsortieren` fügt jedem Eintrag die Zielsammlungen hinzu, die sich aus seinen bisherigen Sammlungen oder aus einer Einzelregel ergeben. Bisherige Sammlungen entfernt es nicht. `umsortieren` bricht ab, solange Zielsammlungen fehlen. `aufraeumen` löscht alle Sammlungen, deren Pfad nicht unter `struktur` steht, Untersammlungen vor ihren Eltern. Die Einträge bleiben erhalten. Vorher prüft der Befehl, ob jeder Eintrag aus diesen Sammlungen auch in einer Sammlung des Plans liegt. Fehlt das bei auch nur einem Eintrag, löscht er nichts und nennt die betroffenen Titel.

Jede Änderung eines Eintrags geht mit `If-Unmodified-Since-Version` an Zotero. Hat sich ein Eintrag seit dem Lesen geändert, lehnt Zotero die Änderung ab, und das Programm hält an.

## Einlegen

`einlegen` legt zu heruntergeladenen PDFs neue Einträge an, ohne dass der Zotero Connector im Browser nötig ist. Jede Datei gilt als eigener Titel. Mit `--zusammen` werden alle genannten Dateien in dieser Reihenfolge zu einem Titel zusammengefügt, etwa die Kapitel eines Buchs.

Die DOI oder ISBN sucht das Programm im Dateinamen und auf den ersten sechs Seiten. Angaben zu einer DOI holt es über `https://doi.org/` bei der Stelle, die sie vergeben hat, Angaben zu einer ISBN über die SRU-Schnittstelle des K10plus. Dort haben elektronische Ausgaben Vorrang. Ein Fund gilt nur, wenn sein Titel am Anfang des Dokuments oder im Dateinamen steht, weil im Text oft auch Kennungen zitierter Werke vorkommen. Findet sich nichts Sicheres, lässt das Programm die Datei aus und nennt den Grund. `--kennung` gibt die DOI oder ISBN für einen Titel vor. Passt der Titel dann nicht zum Dokument, steht ein Hinweis in der Ausgabe.

Liegt die Datei schon in Zotero oder gibt es einen Eintrag mit derselben DOI, derselben ISBN oder demselben Titel, der schon eine Datei hat, legt das Programm nichts an. Hat der vorhandene Eintrag noch keine Datei, hängt es die Datei dort an. Ein gleicher Titel mit anderem Jahr gilt als andere Auflage.

Scans ohne brauchbaren Text bekommen vor dem Einlegen eine Textschicht. PDFs ab 5 MB, die zugleich mindestens 100 KB je Seite brauchen, werden verkleinert, nach denselben Regeln wie bei `aufbereiten`. `--ohne-aufbereitung` schaltet beides ab. Ziel ist die Sammlung unter `--sammlung`, angegeben als ganzer Pfad oder als letzter Teil, sofern er eindeutig ist, sonst die Eingangssammlung.

Ohne `--schreiben` zeigt der Befehl nur, was er tun würde. Mit `--schreiben` legt er Eintrag und Anhang an und danach die eingelegten Ausgangsdateien mit `gio trash` in den Papierkorb. `--behalten` lässt sie liegen. Scheitert das Hochladen, nimmt das Programm den eben angelegten Eintrag zurück, und die Datei bleibt, wo sie ist.

```
zotero-ordnen einlegen --sammlung "Methoden und Statistik" --zusammen --kennung 978-3-16-148410-0 Kapitel*.pdf
```

## Import

`importieren` liest eine Einteilungstabelle (Tabulator getrennt, Standard `~/.local/state/zotero-aufraeumen/zotero_einteilung_vorschlag.tsv`) mit den Spalten `art`, `ziel`, `sicherheit`, `grund`, `datei` und `MB`. Importiert werden nur Zeilen mit `art` gleich `Zotero`. `ziel` ist der Pfad der Zielsammlung. Steht in `grund` am Ende „zusätzlich“ mit einem weiteren Sammlungspfad, kommt der Anhang auch dorthin. `datei` ist relativ zu dem Ordner, den die Umgebungsvariable `ZOTERO_ORDNEN_BASIS` nennt, bei Pfaden, die mit `Downloads/` beginnen, relativ zum Home-Verzeichnis. Absolute Pfade gelten, wie sie sind.

Jede Datei wird als eigenständiger Anhang mit gespeicherter Datei angelegt und über den Upload der lokalen Schnittstelle in den Zotero-Datenordner kopiert. Danach schreibt das Programm sie dort noch einmal, damit Zotero sie auch dann hochlädt, wenn während des Anlegens ein Abgleich lief. Die Quelldatei bleibt unverändert. Titel und Metadaten holt danach Zotero selbst: Anhänge markieren und im Kontextmenü „Metadaten abrufen“ wählen. Zeilen, deren `grund` mit „Kapitel eines Lehrbuchs“ beginnt, werden je Ordner mit `pdfunite` (poppler-utils) in Dateinamensreihenfolge zu einer PDF zusammengeführt. Heißt der Ordner „Titel (Autor)“, bekommt der Anhang den Titel „Autor - Titel“.

Vor dem Import berechnet das Programm für jede Datei die MD5-Prüfsumme und überspringt Dateien, die schon als Anhang in Zotero liegen. Jeder fertige Anhang wird mit Schlüssel und Prüfsumme in `~/.local/state/zotero-aufraeumen/import_protokoll.tsv` vermerkt. Ein abgebrochener Lauf lässt sich deshalb einfach neu starten. Anhänge, die ein abgebrochener Lauf ohne Datei hinterlassen hat, erkennt der nächste Lauf am Titel und am fehlenden MD5-Wert, sofern sie höchstens drei Tage alt sind, und löscht sie vorher. Scheitert das Hochladen einer Datei auch beim zweiten Versuch, löscht das Programm den eben angelegten Anhang wieder, macht mit der nächsten Datei weiter und schreibt die gescheiterten Dateien nach `~/.local/state/zotero-aufraeumen/import_fehlgeschlagen.tsv`. In Zotero 10.0.8 scheiterten so Dateien um 300 MB mit Fehler 500, solche Dateien lassen sich in Zotero von Hand in die Sammlung ziehen. Mit `--grenze N` importiert ein Lauf höchstens N Anhänge, etwa für einen ersten Versuch mit wenigen Dateien. Mit `--hoechstens MB` lässt ein Lauf größere Dateien aus und schreibt sie nach `~/.local/state/zotero-aufraeumen/import_zu_gross.tsv`. Solche Dateien lassen sich in Zotero von Hand in die Sammlung ziehen.

## Eingang

`eingang` legt alle Einträge der obersten Ebene, die in keiner Sammlung liegen, in die Sammlung „99 Eingang“. Ein anderer Name lässt sich im Plan mit `eingang = "…"` festlegen. So bleibt nichts unsortiert, was etwa der Zotero Connector ohne gewählte Sammlung gespeichert hat.

## Anhängen

`anhaengen` sucht in einem Ordner (Standard `~/Downloads`) PDFs und EPUBs, deren Dateiname eine ISBN-13 oder eine DOI enthält, etwa `978-3-531-91437-4.pdf` von SpringerLink oder `10.1515_9783839439722.pdf`. Passt die Kennung zu den Feldern ISBN, DOI, Extra oder URL eines Eintrags in Zotero, hängt das Programm die Datei als gespeicherten Anhang an diesen Eintrag. Einträge, die schon eine PDF- oder EPUB-Datei haben, lässt es aus. Gedacht ist das für Einträge, die der Zotero Connector ohne Datei angelegt hat. `--aufraeumen` legt die angehängten Dateien danach mit `gio trash` in den Papierkorb.

## Aufbereiten

`aufbereiten` sucht alle PDF-Anhänge mit gespeicherter Datei, die zur Hälfte oder mehr aus Scans ohne brauchbaren Text bestehen oder mindestens 80 MB groß sind (`--ab`). Mit `--je-seite KB` werden nur solche verkleinert, die im Schnitt mindestens so viel je Seite brauchen. Dicke Bücher mit kleinen Seiten bleiben dann, wie sie sind. Als Scan ohne brauchbaren Text zählt eine Seite mit weniger als 200 Zeichen und einem Bild von mindestens einer halben Million Pixel. Geprüft wird das ganze Dokument, damit ein Deckblatt mit Text oder ein Vermerk des Archivs auf jeder Seite nicht täuscht. Solche Scans bekommen mit `ocrmypdf` (Deutsch und Englisch) eine Textschicht. Seiten, die auf dem Kopf oder quer stehen, werden dabei gedreht (`--rotate-pages`), sofern die Tesseract-Daten `osd` da sind (Paket `tesseract-ocr-osd`). Seiten mit eigenem Text bleiben dabei unberührt (`--skip-text`). Steht auf den meisten Scans ein Vermerk als Text, läuft `ocrmypdf` mit `--redo-ocr` und erkennt den Text im Bild trotzdem. Danach lassen sie sich durchsuchen, und „Metadaten abrufen“ in Zotero findet eher etwas. Große Dateien rechnet Ghostscript neu, Bilder in Farbe und Graustufen mit 200 dpi (`--dpi`), Strichbilder mit mindestens 300 dpi. Text und Textschicht bleiben erhalten. Ein verkleinertes Ergebnis wird nur genommen, wenn es höchstens zwei Drittel so groß ist und laut `pdfinfo` dieselbe Seitenzahl hat, eine Texterkennung nur bei gleicher Seitenzahl, höchstens doppelter Größe (mindestens 20 MB Spielraum) und genug Text im ganzen Dokument, nämlich 100 Zeichen je Seite, höchstens 1000, und wenn danach nicht mehr die Hälfte der Seiten ohne Text ist. Beim Verkleinern müssen mindestens 95 Prozent des Textes erhalten bleiben. Das ganze Dokument zählt, weil Umschlag, Vakat und Titelei die ersten Seiten eines Buchs oft fast leer lassen.

Scheitert die Texterkennung, versucht das Programm weitere Wege. Bei `InputFileError`, meist ein verschlüsseltes E-Book, entschlüsselt `qpdf --decrypt` die Datei, sofern sie kein Benutzerpasswort hat. Bei anderen Fehlern von `ocrmypdf`, etwa nicht unterstützten Bildformaten oder beschädigten Streams, rechnet `pdftoppm` jede Seite als Graustufen-JPEG mit 250 dpi neu (oder `--dpi`, wenn höher), `img2pdf` setzt die Seiten wieder zusammen, und die Texterkennung läuft auf dem Ergebnis. Kommt kaum Text heraus und ist das Tesseract-Modell `frk` installiert (Paket `tesseract-ocr-frk`), folgt ein Versuch mit Fraktur. Was dann immer noch scheitert, steht mit Schlüssel, Prüfsumme, Schritt und Grund in `~/.local/state/zotero-aufraeumen/aufbereiten_verworfen.tsv` und wird bei späteren Läufen übersprungen, solange sich die Datei nicht ändert. Das gilt ebenso für Dateien, die sich nicht verkleinern ließen. `--erneut` nimmt auch die verworfenen Dateien wieder auf.

Ohne weitere Angabe listet der Befehl nur, was er tun würde, mit dem Schlüssel jedes Anhangs. `--nur` beschränkt ihn auf einzelne Anhänge oder Einträge, angegeben mit diesem Schlüssel. Beim ersten Mal liest er jedes PDF ganz, mehrere gleichzeitig, und zeigt den Fortschritt. Ersetzte Dateien schreibt das Programm direkt in den Speicherordner von Zotero, nicht über die lokale Schnittstelle: Eine dort ersetzte Datei hält Zotero 10 sofort für abgeglichen und [lädt sie nie hoch](https://forums.zotero.org/discussion/134511). So erkennt Zotero sie beim nächsten Abgleich als geändert. Bis dieser Abgleich fertig ist, gibt es die neue Fassung nur auf diesem Rechner. Das Ergebnis der Prüfung steht danach mit Größe und Änderungszeit in `~/.local/state/zotero-aufraeumen/scans_geprueft.tsv`, spätere Läufe lesen nur neue und geänderte Dateien. `--probe N` rechnet die ersten N Dateien nach `/tmp/zotero-ordnen/klein/`, ohne in Zotero etwas zu ändern. `--schreiben` bearbeitet alle und ersetzt die Datei des Anhangs, sofern sie noch die alte Prüfsumme hat, schon gerechnete Dateien werden wiederverwendet. Jeder ersetzte Anhang kommt nach `~/.local/state/zotero-aufraeumen/aufbereitet.tsv` und wird beim nächsten Lauf übersprungen. Zotero lädt die neuen Dateien beim nächsten Abgleich hoch. Seinen Suchindex erneuert es beim Ersetzen nicht, neu erkannter Text wird erst gefunden, wenn die Einträge in Zotero über das Kontextmenü neu indiziert sind. `--ohne-texterkennung` verkleinert nur.

`importieren --verkleinern-ab MB` verkleinert PDFs ab der angegebenen Größe schon vor dem Hochladen. Das hilft bei Dateien, an denen das Hochladen über die lokale Schnittstelle scheitert.

Gebraucht werden `gs` (ghostscript), `pdfinfo`, `pdftotext` und `pdfimages` (poppler-utils) sowie für die Texterkennung `ocrmypdf` mit den Sprachdaten `tesseract-ocr-deu`. Für die Auswege kommen `qpdf`, `pdftoppm` (poppler-utils), `img2pdf` (als Python-Modul oder Befehl) und wahlweise `tesseract-ocr-frk` hinzu. Fehlt eines davon, entfällt nur der jeweilige Ausweg.

## Katalog

`katalog` prüft eine Liste gesuchter Bücher gegen den Katalog einer Bibliothek im K10plus, dem gemeinsamen Verbundkatalog von GBV und SWB, und gleicht sie mit der Bibliothek in Zotero ab. Es lädt nichts herunter und ändert nichts in Zotero. Ergebnis ist eine HTML-Seite (Standard `~/.local/state/zotero-aufraeumen/literatur_katalog.html`) mit einem Abschnitt je Bereich. Je Werk stehen dort der Status „E-Book“, „E-Book, nur vor Ort“, „nur gedruckt“ oder „nicht gefunden“, bis zu vier Treffer aus dem Katalog mit Verlag und Jahr, bei E-Books ein Link zum Volltext und ein Hinweis, wenn ein passender Eintrag schon in Zotero liegt. „Nur vor Ort“ erkennt das Programm an Wörtern wie „Lesesaal“, „Einzelplatz“ oder „vor Ort“ im Datensatz.

Die Liste ist eine Tabelle mit Tabulatoren (Standard `~/.local/state/zotero-aufraeumen/literatur_kandidaten.tsv`) und den Spalten `bereich`, `autor` (Nachname, Vorname), `titel`, `suche` (Suchbegriffe für den Katalog) und `warum` (eine Bemerkung, die auf der Seite erscheint). Ein Katalogtreffer zählt, wenn der Nachname unter den Personen oder im Titel vorkommt und die ersten beiden Wörter des gesuchten Titels mit mehr als drei Buchstaben im Katalogtitel stehen. Zwischen zwei Anfragen wartet das Programm eine Sekunde. Gefragt wird die SRU-Schnittstelle unter `https://sru.k10plus.de/` im Format MARCXML.

Die Datenbank einer Bibliothek heißt dort in der Regel `opac-` mit der ISIL der Bibliothek in Kleinbuchstaben, etwa `opac-de-18` für die Staats- und Universitätsbibliothek Hamburg. Sie steht entweder beim Aufruf mit `--datenbank` oder im Plan:

```toml
[katalog]
datenbank = "opac-de-18"
link = "https://katalogplus.sub.uni-hamburg.de/vufind/Record/"
```

`link` ist der Anfang der Adresse eines Katalogeintrags, an den das Programm die PPN hängt. Ohne `link` zeigt die Seite die PPN ohne Link. Läuft Zotero nicht, prüft das Programm trotzdem den Katalog und meldet am Ende, dass der Abgleich mit Zotero fehlt.

## Plan

Standardort ist `~/.config/zotero-ordnen/plan.toml`, ein anderer Ort geht mit `--plan`. Nötig ist der Plan nur für `sammlungen`, `umsortieren` und `aufraeumen`. Alle anderen Befehle laufen auch ohne ihn und nehmen dann ihre Vorgaben, etwa „99 Eingang“. Sammlungen werden als Pfad mit `/` angegeben. Namen dürfen deshalb keinen Schrägstrich enthalten.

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

Einzelne Werte wie `eingang = "…"` stehen am Anfang der Datei, vor der ersten Tabelle in eckigen Klammern. Sonst ordnet TOML sie dieser Tabelle zu. Tabellen wie `[katalog]` dürfen am Ende stehen.

Unter `umsortieren` steht für jede alte Sammlung, wohin ihre Einträge kommen. Ein Eintrag aus mehreren alten Sammlungen bekommt die Ziele aller dieser Sammlungen. Eine Einzelregel unter `einzeln` ersetzt diese Ziele für einen bestimmten Eintrag. Verglichen wird über den Titel, wobei HTML-Auszeichnung, Satzzeichen, Leerzeichen sowie Groß- und Kleinschreibung keine Rolle spielen. Einzelregeln, zu denen sich kein Eintrag findet, meldet der Probelauf.

## Extra

`extra` entfernt aus dem Feld Extra aller Einträge der obersten Ebene, was auf einen regulären Ausdruck nach Python passt. Gedacht ist das für Vermerke, die ein Import oder eine frühere Durchsicht hinterlassen hat und die nicht mehr gebraucht werden. Der Ausdruck wirkt Zeile für Zeile. Hat eine Zeile einen Treffer, verliert sie danach Leerzeichen, Kommas, Semikolons und senkrechte Striche am Anfang und am Ende. Bleibt nichts übrig, entfällt die Zeile. Zeilen ohne Treffer bleiben unverändert.

Ein Beispiel: Mit dem Ausdruck `(?:[,;|]\s*)?[\w ]*\bprüfen\b(?:\s*\([^)]*\))?` wird aus „Quelle: DigiZeitschriften | Seiten prüfen“ die Zeile „Quelle: DigiZeitschriften“, aus „Herausgabe und Jahr prüfen; Holzschnitt von Ludwig Richter“ die Zeile „Holzschnitt von Ludwig Richter“, und „Heft prüfen“ entfällt. „Angaben aus dem Dateinamen, ungeprüft“ bleibt, weil „ungeprüft“ nicht auf `\bprüfen\b` passt.

Der Probelauf zeigt für jeden Eintrag die alte und die neue Zeile. Mit `--schreiben` schreibt das Programm den neuen Inhalt und vermerkt Schlüssel, alten und neuen Inhalt in `~/.local/state/zotero-aufraeumen/extra_protokoll.tsv`. Die Inhalte stehen dort als JSON-Zeichenkette, damit Zeilenumbrüche erhalten bleiben. Aus dem Protokoll lässt sich ein Eintrag von Hand wiederherstellen.

## Abgleich

`abgleich` prüft für jede Datei in den angegebenen Ordnern samt Unterordnern, ob sie schon in Zotero liegt. Mit `--flach ORDNER` zählen von einem Ordner nur die Dateien direkt darin, nicht die in Unterordnern. Die Option lässt sich mehrfach angeben. Gedacht ist der Befehl für den Schluss eines Imports, wenn die alten Literaturordner aufgelöst werden sollen.

Eine Datei gilt als vorhanden, wenn ihr Pfad in `import_protokoll.tsv` steht und der Anhang mit diesem Schlüssel noch lebt. Lebend heißt: Der Anhang hat eine Datei im Speicherordner, und weder er noch sein Eintrag liegt im Papierkorb von Zotero. So zählen auch Dateien, die `aufbereiten` inzwischen ersetzt hat und die deshalb eine andere Prüfsumme haben als ihre Quelle. Steht der Pfad nicht im Protokoll, vergleicht das Programm die MD5-Prüfsumme mit den Quellen im Protokoll und mit allen Dateien im Speicherordner von Zotero. So werden Dubletten und angehängte Dateien erkannt. Was nur zu Anhängen im Papierkorb passt, steht als „nur im Papierkorb von Zotero“ im Bericht, alles andere als „nicht in Zotero“.

Welche Anhänge leben, liest das Programm schreibgeschützt aus `zotero.sqlite` im Datenordner (`immutable=1`). Das geht auch bei laufendem Zotero und braucht die lokale Schnittstelle nicht. Änderungen der letzten Minuten können dabei fehlen, solange Zotero sie noch nicht in die Datenbank geschrieben hat.

Der Befehl gibt eine Übersicht je Ordner und Kategorie aus und schreibt alle Dateien mit Kategorie und Schlüssel nach `~/.local/state/zotero-aufraeumen/abgleich_bericht.tsv` (`--bericht`). Ohne `--loeschen` ändert er nichts. Mit `--loeschen` gleicht er neu ab und löscht nur die Dateien der Kategorien „in Zotero“, danach die leer gewordenen Unterordner. Die Ordner selbst bleiben stehen. Jede gelöschte Datei kommt mit Zeit, Kategorie und Schlüssel nach `~/.local/state/zotero-aufraeumen/abgleich_geloescht.tsv`. Liegen die Ordner in einem Cloud-Ordner wie Nextcloud, landen gelöschte Dateien dort im Papierkorb des Servers.

## Einrichtung von Zotero

Das Programm setzt keine bestimmte Einrichtung voraus. Entstanden ist es für den folgenden Aufbau, der sich bewährt hat.

Der Datenordner von Zotero (Standard `~/Zotero`) liegt außerhalb jedes Ordners, den ein Cloud-Client synchronisiert. `zotero.sqlite` ist eine SQLite-Datenbank, und eine Datenbank, die ein anderes Programm im laufenden Betrieb kopiert, kann beschädigt werden.

Zotero synchronisiert auf zwei getrennten Wegen. Einträge, Sammlungen, Notizen und Tags laufen über ein Konto bei zotero.org, dafür gibt es keine Speichergrenze. Die Dateien von „Meine Bibliothek“ können statt im Speicher von zotero.org per WebDAV auf einem eigenen Server liegen, etwa in einer Nextcloud unter `https://SERVER/remote.php/dav/files/BENUTZER/Zotero`. Zotero legt darin einen Unterordner `zotero` an und speichert jeden Anhang als ZIP-Datei mit einer `.prop`-Datei daneben. Dieser Ordner ist nur für Zotero da und wird im Nextcloud-Client von der Synchronisierung ausgenommen. Für WebDAV empfiehlt sich ein eigenes App-Passwort, das sich einzeln widerrufen lässt. Gruppenbibliotheken können kein WebDAV nutzen, ihre Dateien zählen gegen den Speicher bei zotero.org der Person, der die Gruppe gehört.

Einstellungen und Plugins synchronisiert Zotero nicht, sie werden auf jedem Rechner von Hand gesetzt. Für eine Bibliothek mit wenigen, selbst vergebenen Tags werden die automatischen Tags abgeschaltet: unter Einstellungen, Allgemein, Verschiedenes „Automatisch Tags aus Schlüsselwörtern und Schlagwörtern erstellen“, unter Allgemein, Gruppen das Mitnehmen von Tags beim Kopieren zwischen Bibliotheken und in der Tag-Auswahl „Automatische Tags anzeigen“.

Neue Literatur aus einer Bibliothek kommt auf zwei Wegen herein. Entweder wird nur das PDF heruntergeladen, und `einlegen --schreiben` legt Eintrag und Datei an. Oder den Eintrag legt der Zotero Connector im Browser an, das PDF wird heruntergeladen, danach hängt `anhaengen --schreiben --aufraeumen` es per ISBN oder DOI an, und `eingang --schreiben` legt alles ohne Sammlung in die Eingangssammlung.

## Grenzen

Das Programm arbeitet nur mit „Meine Bibliothek“ (`users/0`), nicht mit Gruppenbibliotheken. Einträge löscht es nicht, mit zwei Ausnahmen: Anhänge ohne Datei, die ein abgebrochener Import hinterlassen hat, und Einträge, die `einlegen` im selben Lauf angelegt hat und deren Datei sich nicht hochladen ließ. `aufraeumen` löscht Sammlungen, nie die Einträge darin. `abgleich --loeschen` löscht Dateien außerhalb von Zotero, nie etwas in der Bibliothek.

## Lizenz

GPL-3.0-or-later, siehe `LICENSE`.
