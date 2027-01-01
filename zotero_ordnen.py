#!/usr/bin/env python3
"""zotero-ordnen: Sammlungen einer Zotero-Bibliothek nach einem Plan anlegen,
Einträge umsortieren, alte Sammlungen entfernen, neue Titel einlegen, Dateien importieren, PDFs aufbereiten,
Literaturlisten gegen einen Bibliothekskatalog im K10plus prüfen, Ordner gegen die
Bibliothek abgleichen und Vermerke im Feld Extra entfernen.

Arbeitet über die lokale Schnittstelle von Zotero 10 (http://localhost:23119/api/).
Zotero muss laufen, und unter Einstellungen > Erweitert muss der Zugriff
anderer Anwendungen erlaubt sein. Ohne --schreiben zeigt jeder Befehl nur,
was er tun würde.
"""
import argparse
import csv
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASIS = "http://localhost:23119/api"
BIB = "users/0"
APP = "zotero-ordnen"
KONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "zotero-ordnen"
SCHLUESSEL = KONFIG / "schluessel"
PLAN = KONFIG / "plan.toml"
ZUSTAND = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "zotero-aufraeumen"
TABELLE = ZUSTAND / "zotero_einteilung_vorschlag.tsv"
PROTOKOLL = ZUSTAND / "import_protokoll.tsv"
FEHLGESCHLAGEN = ZUSTAND / "import_fehlgeschlagen.tsv"
KANDIDATEN = ZUSTAND / "literatur_kandidaten.tsv"
KATALOGSEITE = ZUSTAND / "literatur_katalog.html"
ABGLEICH_BERICHT = ZUSTAND / "abgleich_bericht.tsv"
ABGLEICH_GELOESCHT = ZUSTAND / "abgleich_geloescht.tsv"
EXTRA_PROTOKOLL = ZUSTAND / "extra_protokoll.tsv"
SRU = "https://sru.k10plus.de/"
MARC = {"zs": "http://www.loc.gov/zing/srw/", "m": "http://www.loc.gov/MARC21/slim"}
ARBEIT = Path("/tmp/zotero-ordnen")
KLEIN = ARBEIT / "klein"
DATENORDNER = Path.home() / "Zotero"
INHALTSTYP = {".pdf": "application/pdf", ".epub": "application/epub+zip",
              ".djvu": "image/vnd.djvu", ".mobi": "application/x-mobipocket-ebook"}
OHNE_EIGENEN_EINTRAG = {"note", "attachment", "annotation"}


class Zotero:
    def __init__(self):
        self.server_id = None
        self.key = None

    def serverkennung(self):
        if not self.server_id:
            with urllib.request.urlopen(f"{BASIS}/", timeout=30) as r:
                self.server_id = r.headers.get("Zotero-Server-ID")
            if not self.server_id:
                sys.exit("Zotero meldet keine Zotero-Server-ID. Läuft Zotero 10 oder neuer?")
        return self.server_id

    def anfrage(self, methode, pfad, daten=None, kopf=None, formular=None):
        if formular is not None:
            body = urllib.parse.urlencode(formular, quote_via=urllib.parse.quote).encode()
            typ = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(daten).encode() if daten is not None else None
            typ = "application/json"
        req = urllib.request.Request(f"{BASIS}/{pfad}", data=body, method=methode)
        req.add_header("Content-Type", typ)
        for k, v in (kopf or {}).items():
            req.add_header(k, v)
        if methode != "GET":
            req.add_header("Zotero-Server-ID", self.serverkennung())
            if self.key:
                req.add_header("Zotero-API-Key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                inhalt = r.read()
                return json.loads(inhalt) if inhalt else None
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code == 401:
                sys.exit(f"Zotero lehnt den Schlüssel ab (401). {SCHLUESSEL} löschen und neu starten.")
            if e.code == 403 and pfad == "local/authorize":
                sys.exit("Schreiberlaubnis in Zotero verweigert.")
            sys.exit(f"Fehler {e.code} bei {methode} {pfad}: {text}")
        except urllib.error.URLError as e:
            sys.exit(f"Zotero nicht erreichbar ({e.reason}). Läuft Zotero?")
        except TimeoutError:
            sys.exit(f"Zotero hat auf {methode} {pfad} zehn Minuten lang nicht geantwortet. "
                     "Zotero prüfen, notfalls neu starten, dann denselben Befehl erneut ausführen. "
                     "Ein dabei entstandener leerer Anhang wird beim nächsten Lauf gelöscht.")

    def alle(self, pfad):
        ergebnis, start = [], 0
        while True:
            t = "&" if "?" in pfad else "?"
            teil = self.anfrage("GET", f"{BIB}/{pfad}{t}limit=100&start={start}")
            ergebnis.extend(teil)
            start += len(teil)
            if len(teil) < 100:
                return ergebnis

    def anmelden(self):
        if SCHLUESSEL.exists():
            self.key = SCHLUESSEL.read_text().strip()
            return
        print("Zotero fragt jetzt in einem Dialog nach der Erlaubnis zum Schreiben.")
        print("Für mehrere Änderungen am Stück dort 'Immer erlauben' wählen.")
        antwort = self.anfrage("POST", "local/authorize", {"appName": APP})
        if not antwort.get("remember"):
            sys.exit("Nur einmalige Erlaubnis erteilt. Ein Lauf braucht viele Schreibvorgänge, "
                     "bitte erneut starten und 'Immer erlauben' wählen.")
        KONFIG.mkdir(parents=True, exist_ok=True)
        SCHLUESSEL.write_text(antwort["key"])
        SCHLUESSEL.chmod(0o600)
        self.key = antwort["key"]
        print(f"Schlüssel gespeichert in {SCHLUESSEL}. Widerrufen lässt er sich in Zotero unter "
              "Einstellungen > Erweitert.")


def normal(titel):
    """Titel für den Vergleich: ohne HTML, nur Buchstaben und Ziffern, klein."""
    titel = re.sub(r"<[^>]+>", "", titel or "")
    return "".join(z for z in titel.lower() if z.isalnum())


def sammlungsbaum(z):
    roh = {c["key"]: c["data"] for c in z.alle("collections")}

    def pfad(k):
        d = roh[k]
        eltern = d.get("parentCollection")
        return (pfad(eltern) + "/" if eltern else "") + d["name"]

    pfade = {}
    for k in roh:
        p = pfad(k)
        if p in pfade:
            print(f"Warnung: Sammlung doppelt vorhanden: {p}")
        pfade[p] = k
    return pfade


def plan_laden(datei, noetig=True):
    """Liest den Plan. Ohne Plan gelten leere Vorgaben, wenn der Befehl ihn nicht braucht."""
    if not datei.exists():
        if not noetig:
            return {}
        sys.exit(f"Plan nicht gefunden: {datei}")
    with open(datei, "rb") as f:
        return tomllib.load(f)


def befehl_sammlungen(z, plan, schreiben):
    struktur = plan.get("struktur", [])
    pfade = sammlungsbaum(z)
    for p in struktur:
        eltern = p.rsplit("/", 1)[0] if "/" in p else None
        if eltern and eltern not in struktur and eltern not in pfade:
            sys.exit(f"Elternsammlung fehlt im Plan: {eltern}")
    fehlend = [p for p in struktur if p not in pfade]
    print(f"{len(struktur)} Sammlungen im Plan, {len(struktur) - len(fehlend)} schon vorhanden, "
          f"{len(fehlend)} neu.")
    for p in fehlend:
        print(f"  neu: {p}")
    if not fehlend:
        return
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben anlegen.")
        return
    z.anmelden()
    for tiefe in sorted({p.count("/") for p in fehlend}):
        stufe = [p for p in fehlend if p.count("/") == tiefe]
        for i in range(0, len(stufe), 50):
            teil = stufe[i:i + 50]
            objekte = []
            for p in teil:
                o = {"name": p.rsplit("/", 1)[-1]}
                if "/" in p:
                    o["parentCollection"] = pfade[p.rsplit("/", 1)[0]]
                objekte.append(o)
            antwort = z.anfrage("POST", f"{BIB}/collections", objekte)
            if antwort.get("failed"):
                sys.exit(f"Anlegen fehlgeschlagen: {antwort['failed']}")
            for idx, key in antwort["success"].items():
                pfade[teil[int(idx)]] = key
    print(f"Angelegt: {len(fehlend)} Sammlungen.")


def befehl_umsortieren(z, plan, schreiben, ausfuehrlich):
    regeln = plan.get("umsortieren", {})
    einzeln = plan.get("einzeln", [])
    pfade = sammlungsbaum(z)
    key_zu_pfad = {k: p for p, k in pfade.items()}

    fehlende_ziele = sorted({ziel for ziele in regeln.values() for ziel in ziele} |
                            {ziel for e in einzeln for ziel in e["ziel"]})
    fehlende_ziele = [p for p in fehlende_ziele if p not in pfade]
    if fehlende_ziele:
        sys.exit("Zielsammlungen fehlen, erst 'sammlungen --schreiben' ausführen:\n  " +
                 "\n  ".join(fehlende_ziele))
    for alt in regeln:
        if alt not in pfade:
            print(f"Warnung: alte Sammlung aus dem Plan nicht gefunden: {alt}")

    einzeln_nach_titel = {normal(e["titel"]): e for e in einzeln}
    benutzt = set()
    aenderungen = []
    ohne_ziel = []
    zaehler = Counter()
    for item in z.alle("items/top"):
        d = item["data"]
        if d["itemType"] in OHNE_EIGENEN_EINTRAG:
            continue
        bisher = set(d.get("collections", []))
        n = normal(d.get("title"))
        if n in einzeln_nach_titel:
            ziele = set(einzeln_nach_titel[n]["ziel"])
            benutzt.add(n)
        else:
            ziele = set()
            for k in bisher:
                ziele.update(regeln.get(key_zu_pfad.get(k, ""), []))
        if not ziele:
            ohne_ziel.append(d.get("title", ""))
            continue
        for ziel in ziele:
            zaehler[ziel] += 1
        neu = bisher | {pfade[p] for p in ziele}
        if neu != bisher:
            aenderungen.append((d["key"], d["version"], sorted(neu), d.get("title", ""), sorted(ziele)))

    print("Einträge je Zielsammlung nach dem Umsortieren:")
    for ziel in sorted(zaehler):
        print(f"  {zaehler[ziel]:4}  {ziel}")
    print(f"Zu ändernde Einträge: {len(aenderungen)}")
    if ohne_ziel:
        print(f"Ohne Ziel, bleiben wie sie sind: {len(ohne_ziel)}")
        for t in ohne_ziel:
            print(f"  {t}")
    nicht_gefunden = [e["titel"] for e in einzeln if normal(e["titel"]) not in benutzt]
    if nicht_gefunden:
        print(f"Einzelregeln ohne passenden Eintrag: {len(nicht_gefunden)}")
        for t in nicht_gefunden:
            print(f"  {t}")
    if ausfuehrlich:
        for _, _, _, titel, ziele in aenderungen:
            print(f"  {titel[:70]}  ->  {', '.join(ziele)}")
    if not aenderungen:
        return
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben umsortieren.")
        return
    z.anmelden()
    for nr, (key, version, sammlungen, _, _) in enumerate(aenderungen, 1):
        z.anfrage("PATCH", f"{BIB}/items/{key}", {"collections": sammlungen},
                  {"If-Unmodified-Since-Version": str(version)})
        if nr % 25 == 0:
            print(f"  {nr} von {len(aenderungen)}")
    print(f"Umsortiert: {len(aenderungen)} Einträge. Die alten Sammlungen bestehen weiter.")


def befehl_aufraeumen(z, plan, schreiben):
    struktur = set(plan.get("struktur", []))
    sammlungen = {c["key"]: c for c in z.alle("collections")}
    pfade = sammlungsbaum(z)
    fehlend = sorted(p for p in struktur if p not in pfade)
    if fehlend:
        sys.exit("Sammlungen aus dem Plan fehlen, erst 'sammlungen --schreiben' ausführen:\n  " +
                 "\n  ".join(fehlend))
    im_plan = {pfade[p] for p in struktur}
    alt = {k: p for p, k in pfade.items() if p not in struktur}
    if not alt:
        print("Keine Sammlungen außerhalb des Plans.")
        return

    verwaist = []
    for item in z.alle("items/top"):
        d = item["data"]
        bisher = set(d.get("collections", []))
        if bisher & alt.keys() and not bisher & im_plan:
            verwaist.append(d.get("title") or d["key"])

    print(f"Sammlungen außerhalb des Plans: {len(alt)}")
    for k, p in sorted(alt.items(), key=lambda x: x[1]):
        anzahl = sammlungen[k].get("meta", {}).get("numItems", "?")
        print(f"  {anzahl:>4}  {p}")
    if verwaist:
        print(f"Abbruch: {len(verwaist)} Einträge liegen nur in alten Sammlungen "
              "und wären danach in keiner Sammlung mehr:")
        for t in verwaist:
            print(f"  {t}")
        sys.exit(1)
    print("Jeder Eintrag aus diesen Sammlungen liegt auch in einer Sammlung des Plans.")
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben löschen.")
        return
    z.anmelden()
    for k in sorted(alt, key=lambda k: (-alt[k].count("/"), alt[k])):
        version = z.anfrage("GET", f"{BIB}/collections/{k}")["version"]
        z.anfrage("DELETE", f"{BIB}/collections/{k}", kopf={"If-Unmodified-Since-Version": str(version)})
        print(f"  gelöscht: {alt[k]}")
    print(f"Gelöscht: {len(alt)} Sammlungen. Die Einträge bleiben erhalten.")


def quelle(datei):
    """Pfade der Einteilung sind relativ zu dem Ordner, den ZOTERO_ORDNEN_BASIS nennt, außer
    ~/Downloads und absoluten Pfaden. Der Ordner ist persönlich und steht deshalb nicht im Code."""
    if datei.startswith("/"):
        return Path(datei)
    if datei.startswith("Downloads/"):
        return Path.home() / datei
    basis = os.environ.get("ZOTERO_ORDNEN_BASIS")
    if not basis:
        sys.exit("ZOTERO_ORDNEN_BASIS ist nicht gesetzt: Ordner, zu dem die Pfade der Einteilung "
                 "relativ sind, etwa in der persönlichen Alias-Datei")
    return Path(basis).expanduser() / datei


def pruefsumme(pfad):
    h = hashlib.md5()
    with open(pfad, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def auftraege_lesen(tabelle):
    """Liest die Einteilung. Ergebnis: Importaufträge und Zähler der übrigen Zeilen."""
    if not tabelle.exists():
        sys.exit(f"Einteilung nicht gefunden: {tabelle}")
    with open(tabelle, encoding="utf-8", newline="") as f:
        zeilen = list(csv.DictReader(f, delimiter="\t"))
    auftraege, kapitel, sonst = [], defaultdict(lambda: {"dateien": [], "ziele": set(), "datei": []}), Counter()
    pruefen = []
    for r in zeilen:
        if r["art"] != "Zotero":
            sonst[r["art"]] += 1
            if r["art"] == "Prüfen":
                pruefen.append(r["datei"])
            continue
        ziele = {r["ziel"]}
        m = re.search(r"zusätzlich (\d\d .+)$", r["grund"])
        if m:
            ziele.add(m.group(1).strip())
        p = quelle(r["datei"])
        if r["grund"].startswith("Kapitel eines Lehrbuchs"):
            k = kapitel[p.parent]
            k["dateien"].append(p)
            k["ziele"] |= ziele
            k["datei"].append(r["datei"])
            continue
        auftraege.append({"titel": p.stem, "name": p.name, "dateien": [p], "ziele": ziele,
                          "kennung": r["datei"]})
    for ordner, k in kapitel.items():
        m = re.match(r"(.+?) \((.+)\)$", ordner.name)
        titel = f"{m.group(2)} - {m.group(1)}" if m else ordner.name
        auftraege.append({"titel": titel, "name": titel + ".pdf", "dateien": sorted(k["dateien"]),
                          "ziele": k["ziele"], "kennung": str(Path(k["datei"][0]).parent) + "/*"})
    return auftraege, sonst, pruefen


def datei_ablegen(ziel, inhalt):
    """Schreibt eine Datei in den Speicherordner von Zotero und prüft sie. Weil Inhalt und
    Änderungszeit von den zuletzt abgeglichenen Werten abweichen, erkennt Zotero sie beim nächsten
    Abgleich als geändert und lädt sie hoch."""
    teil = ziel.with_name(ziel.name + ".teil")
    try:
        teil.write_bytes(inhalt)
        os.replace(teil, ziel)
    finally:
        teil.unlink(missing_ok=True)
    if ziel.stat().st_size != len(inhalt) or pruefsumme(ziel) != hashlib.md5(inhalt).hexdigest():
        raise RuntimeError("Datei im Speicherordner stimmt nicht mit der Vorlage überein")


def datei_hochladen(z, key, pfad, md5, name=None):
    """Gibt einem neuen Anhang seine Datei. Läuft in Zotero ein Abgleich, während der Anhang noch
    leer ist, gilt er danach als abgeglichen und die Datei bliebe für immer nur auf diesem Rechner.
    Deshalb bekommt Zotero über die Schnittstelle zuerst eine Fassung mit einem angehängten
    Zeilenumbruch und einer älteren Änderungszeit, die richtige Datei kommt danach in den
    Speicherordner."""
    inhalt = pfad.read_bytes()
    if hashlib.md5(inhalt).hexdigest() != md5:
        raise RuntimeError("Datei hat sich seit der Prüfung geändert")
    name = name or pfad.name
    vorab = inhalt + b"\n"
    antwort = z.anfrage("POST", f"{BIB}/items/{key}/file", kopf={"If-None-Match": "*"},
                        formular={"md5": hashlib.md5(vorab).hexdigest(), "filename": name,
                                  "filesize": len(vorab), "mtime": int((time.time() - 600) * 1000)})
    if not antwort.get("exists"):
        url = antwort["url"]
        if url.startswith("/"):
            url = BASIS.rsplit("/api", 1)[0] + url
        req = urllib.request.Request(url, data=vorab, method="POST")
        req.add_header("Content-Type", antwort.get("contentType") or "application/octet-stream")
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                if r.status != 201:
                    raise RuntimeError(f"unerwartete Antwort {r.status}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{e.code}: {e.read().decode(errors='replace')}")
        z.anfrage("POST", f"{BIB}/items/{key}/file", kopf={"If-None-Match": "*"},
                  formular={"upload": antwort["uploadKey"]})
    datei_ablegen(DATENORDNER / "storage" / key / name, inhalt)


def anhang_mit_datei(z, key, pfad, md5, name=None):
    """Lädt die Datei hoch, mit einem zweiten Versuch. Gibt None oder die Fehlermeldung zurück."""
    fehler = None
    for versuch in (1, 2):
        try:
            datei_hochladen(z, key, pfad, md5, name)
            return None
        except (RuntimeError, SystemExit, urllib.error.URLError, OSError) as e:
            fehler = str(e.code if isinstance(e, SystemExit) else e)
            if versuch == 1:
                time.sleep(3)
    return fehler


def eintrag_loeschen(z, key, titel=""):
    """Löscht einen Eintrag. Scheitert das, bleibt es bei einem Hinweis."""
    try:
        version = z.anfrage("GET", f"{BIB}/items/{key}")["version"]
        z.anfrage("DELETE", f"{BIB}/items/{key}", kopf={"If-Unmodified-Since-Version": str(version)})
        return True
    except SystemExit as e:
        print(f"  Hinweis: leerer Anhang {titel} ({key}) ließ sich nicht löschen ({e.code}). "
              "In Zotero von Hand in den Papierkorb legen.")
        return False


def seitenzahl(pfad):
    aus = subprocess.run(["pdfinfo", str(pfad)], capture_output=True, text=True)
    m = re.search(r"^Pages:\s+(\d+)", aus.stdout, re.M)
    return int(m.group(1)) if m else None


def pdf_verkleinern(quelle, ziel, dpi):
    """Rechnet ein PDF mit Ghostscript neu. Gibt (angenommen, Grund) zurück.
    Angenommen wird das Ergebnis nur, wenn es höchstens zwei Drittel so groß ist
    und dieselbe Seitenzahl hat."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    if not ziel.exists():
        tmp = ziel.with_suffix(".teil")
        befehl = ["gs", "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite",
                  "-dCompatibilityLevel=1.6", "-dPDFSETTINGS=/ebook",
                  "-dDownsampleColorImages=true", f"-dColorImageResolution={dpi}",
                  "-dDownsampleGrayImages=true", f"-dGrayImageResolution={dpi}",
                  "-dDownsampleMonoImages=true", f"-dMonoImageResolution={max(dpi, 300)}",
                  "-dColorImageDownsampleThreshold=1.2", "-dGrayImageDownsampleThreshold=1.2",
                  "-dDetectDuplicateImages=true", "-dCompressFonts=true",
                  f"-sOutputFile={tmp}", str(quelle)]
        lauf = subprocess.run(befehl, capture_output=True, text=True)
        if lauf.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            return False, "Ghostscript-Fehler: " + (lauf.stderr.strip().splitlines() or ["?"])[-1][:120]
        tmp.rename(ziel)
    alt, neu = quelle.stat().st_size, ziel.stat().st_size
    if neu > alt * 2 / 3:
        return False, f"kaum kleiner ({neu / 1e6:.0f} MB)"
    s_alt, s_neu = seitenzahl(quelle), seitenzahl(ziel)
    if s_alt != s_neu:
        return False, f"Seitenzahl weicht ab ({s_alt} statt {s_neu})"
    text_neu, text_alt = seitentexte(ziel), seitentexte(quelle)
    if text_neu is None or text_alt is None:
        return False, "Text ließ sich nicht rechtzeitig vergleichen"
    if sum(text_neu) < 0.95 * sum(text_alt):
        return False, "beim Verkleinern ging Text verloren"
    return True, ""


def werkzeuge_pruefen(*namen):
    fehlt = [n for n in namen if not shutil.which(n)]
    if fehlt:
        sys.exit("Es fehlen: " + ", ".join(fehlt) + ". Pakete: ghostscript, poppler-utils, ocrmypdf.")


def speicherdatei(key, data):
    ordner = DATENORDNER / "storage" / key
    name = data.get("filename")
    if name and (ordner / name).exists():
        return ordner / name
    if ordner.is_dir():
        kandidaten = [f for f in ordner.iterdir() if f.is_file() and not f.name.startswith(".")
                      and f.suffix.lower() == ".pdf"]
        if len(kandidaten) == 1:
            return kandidaten[0]
    return None


def scans_suchen(anhaenge):
    """Prüft (Schlüssel, Pfad)-Paare mit scan_ohne_text, mehrere Dateien gleichzeitig, und zeigt den
    Fortschritt. Ergebnisse kommen mit Größe und Änderungszeit nach GEPRUEFT, sodass spätere Läufe
    nur neue und geänderte Dateien lesen. Gibt die Schlüssel der Scans ohne Text zurück."""
    bekannt = {}
    if GEPRUEFT.exists():
        with open(GEPRUEFT, encoding="utf-8") as f:
            for zeile in f:
                teile = zeile.rstrip("\n").split("\t")
                if len(teile) == 4:
                    bekannt[tuple(teile[:3])] = teile[3]
    scans, offen, unklar = set(), [], 0
    for key, pfad in anhaenge:
        st = pfad.stat()
        kennung = (key, str(st.st_size), str(st.st_mtime_ns))
        if kennung not in bekannt:
            offen.append((kennung, pfad))
        elif bekannt[kennung]:
            scans.add(key)
    if not offen:
        return scans
    schritt = 1 if sys.stdout.isatty() else max(1, len(offen) // 10)
    beginn = time.monotonic()
    GEPRUEFT.parent.mkdir(parents=True, exist_ok=True)
    with open(GEPRUEFT, "a", encoding="utf-8") as f, ThreadPoolExecutor(os.cpu_count() or 2) as gruppe:
        laeufe = {gruppe.submit(scan_ohne_text, pfad): kennung for kennung, pfad in offen}
        try:
            for nr, lauf in enumerate(as_completed(laeufe), 1):
                art, kennung = lauf.result(), laeufe[lauf]
                if art is None:
                    unklar += 1
                else:
                    f.write("\t".join((*kennung, art)) + "\n")
                    f.flush()
                if art:
                    scans.add(kennung[0])
                if nr % schritt == 0 or nr == len(offen):
                    rest = (time.monotonic() - beginn) / nr * (len(offen) - nr)
                    dauer = f", noch etwa {rest / 60:.0f} Min." if nr < len(offen) else "."
                    print(f"  {nr} von {len(offen)} geprüft{dauer}".ljust(60),
                          end="\r" if schritt == 1 and nr < len(offen) else "\n", flush=True)
        except KeyboardInterrupt:
            gruppe.shutdown(wait=False, cancel_futures=True)
            sys.exit("\nAbgebrochen. Was schon geprüft ist, wird beim nächsten Lauf nicht neu gelesen.")
    if unklar:
        print(f"  Nicht rechtzeitig fertig geworden: {unklar}, sie kommen beim nächsten Lauf wieder dran.")
    return scans


GEPRUEFT = ZUSTAND / "scans_geprueft.tsv"
AUFBEREITET = ZUSTAND / "aufbereitet.tsv"
VERWORFEN = ZUSTAND / "aufbereiten_verworfen.tsv"


def hat_text(pfad, seiten=6, mindestens=300):
    """Prüft, ob die ersten Seiten (seiten=None: alle) zusammen genug Text haben."""
    try:
        bereich = ["-l", str(seiten)] if seiten else []
        t = subprocess.run(["pdftotext", *bereich, "-q", str(pfad), "-"], capture_output=True,
                           text=True, errors="replace", timeout=120).stdout
    except subprocess.TimeoutExpired:
        return False
    return len(re.sub(r"\s", "", t)) >= mindestens


def seitentexte(pfad):
    """Zahl der Zeichen ohne Leerraum je Seite, None bei Zeitüberschreitung."""
    try:
        t = subprocess.run(["pdftotext", "-q", str(pfad), "-"], capture_output=True, text=True,
                           errors="replace", timeout=300).stdout
    except subprocess.TimeoutExpired:
        return None
    return [len(re.sub(r"\s", "", s)) for s in t.split("\f")[:-1]]


def scan_ohne_text(pfad, arm=200):
    """Prüft im ganzen Dokument, ob mindestens die Hälfte der Seiten Scans ohne brauchbaren Text
    sind. Ein Deckblatt mit Text oder ein Vermerk des Archivs auf jeder Seite täuscht so nicht.
    Als Scan zählt eine Seite mit weniger als „arm“ Zeichen und Bildern von zusammen mindestens
    einer halben Million Pixel. Gibt "" zurück oder die Betriebsart für ocrmypdf, None, wenn
    die Prüfung an der Zeit scheitert."""
    texte = seitentexte(pfad)
    if texte is None:
        return None
    duenn = {nr for nr, n in enumerate(texte, 1) if n < arm}
    if not texte or len(duenn) * 2 < len(texte):
        return ""
    try:
        liste = subprocess.run(["pdfimages", "-list", str(pfad)], capture_output=True, text=True,
                               errors="replace", timeout=300).stdout
    except subprocess.TimeoutExpired:
        return None
    pixel = Counter()
    for zeile in liste.splitlines()[2:]:
        w = zeile.split()
        if len(w) > 4 and w[0].isdigit() and w[3].isdigit() and w[4].isdigit():
            pixel[int(w[0])] += int(w[3]) * int(w[4])
    scans = {nr for nr in duenn if pixel[nr] >= 500_000}
    if len(scans) * 2 < len(texte):
        # keine Seitenbilder: nur wenn das Dokument so gut wie gar keinen Text hat
        return "--skip-text" if sum(texte) < 20 * len(texte) else ""
    # --skip-text ließe Seiten aus, auf denen nur ein Vermerk als Text steht
    mit_vermerk = sum(1 for nr in scans if texte[nr - 1])
    return "--redo-ocr" if mit_vermerk * 2 >= len(scans) else "--skip-text"


def _ocrmypdf(quelle, ziel, sprachen, art="--skip-text"):
    """Ein Lauf von ocrmypdf. Seiten, die auf dem Kopf oder quer stehen, werden dabei gedreht,
    wenn die Daten dafür (osd) da sind. Gibt None oder die letzte Fehlerzeile zurück."""
    tmp = ziel.with_suffix(".teil")
    drehen = ["--rotate-pages"] if _tesseract_kann("osd") else []
    lauf = subprocess.run(["ocrmypdf", "-q", "-l", sprachen, art, *drehen, "--output-type", "pdf",
                           "--optimize", "1", str(quelle), str(tmp)], capture_output=True, text=True)
    if lauf.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        zeilen = lauf.stderr.strip().splitlines() or ["?"]
        art = next((z for z in reversed(zeilen) if "Error" in z), zeilen[-1])
        return art[:120]
    tmp.rename(ziel)
    return None


def _entschluesseln(quelle, ziel):
    """Entfernt mit qpdf eine Verschlüsselung ohne Benutzerpasswort."""
    if not shutil.which("qpdf"):
        return "qpdf fehlt"
    lauf = subprocess.run(["qpdf", "--decrypt", str(quelle), str(ziel)], capture_output=True, text=True)
    # qpdf meldet mit 3 nur Warnungen, die Datei ist dann trotzdem brauchbar
    if lauf.returncode not in (0, 3) or not ziel.exists():
        ziel.unlink(missing_ok=True)
        return "qpdf-Fehler: " + (lauf.stderr.strip().splitlines() or ["?"])[-1][:100]
    return None


def _neu_rastern(quelle, ziel, dpi):
    """Rechnet jede Seite mit pdftoppm als Graustufen-JPEG neu und setzt sie mit img2pdf
    wieder zusammen. Hilft bei Bildformaten und beschädigten Streams, an denen ocrmypdf scheitert."""
    if not shutil.which("pdftoppm"):
        return "pdftoppm fehlt (poppler-utils)"
    try:
        import img2pdf
    except ImportError:
        img2pdf = None
        if not shutil.which("img2pdf"):
            return "img2pdf fehlt (Paket img2pdf)"
    ordner = ziel.with_suffix(".seiten")
    shutil.rmtree(ordner, ignore_errors=True)
    ordner.mkdir(parents=True)
    try:
        lauf = subprocess.run(["pdftoppm", "-r", str(dpi), "-gray", "-jpeg", "-jpegopt", "quality=80",
                               str(quelle), str(ordner / "s")], capture_output=True, text=True)
        seiten = sorted(ordner.glob("s-*.jpg"))
        if not seiten:
            return "pdftoppm-Fehler: " + (lauf.stderr.strip().splitlines() or ["?"])[-1][:100]
        if img2pdf:
            # pdftoppm schreibt keine Auflösung ins JPEG, deshalb die Seitengröße aus dpi berechnen
            try:
                layout = img2pdf.get_fixed_dpi_layout_fun((dpi, dpi))
                ziel.write_bytes(img2pdf.convert([str(s) for s in seiten], layout_fun=layout))
            except Exception as e:
                ziel.unlink(missing_ok=True)
                return f"img2pdf-Fehler: {e}"[:120]
        else:
            lauf = subprocess.run(["img2pdf", "--imgsize", f"{dpi}dpi", "-o", str(ziel), *map(str, seiten)], capture_output=True, text=True)
            if lauf.returncode != 0 or not ziel.exists():
                ziel.unlink(missing_ok=True)
                return "img2pdf-Fehler: " + (lauf.stderr.strip().splitlines() or ["?"])[-1][:100]
        return None
    finally:
        shutil.rmtree(ordner, ignore_errors=True)


def _tesseract_kann(daten):
    if not shutil.which("tesseract"):
        return False
    t = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout
    return daten in t.split()


def pdf_texterkennung(quelle, ziel, dpi=250):
    """Legt mit ocrmypdf eine Textschicht an. Scheitert das, wird die Datei mit qpdf
    entschlüsselt oder mit pdftoppm und img2pdf neu gerastert, bei zu wenig Text wird
    Fraktur versucht. Gibt (angenommen, Grund, Weg) zurück."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    s_alt = seitenzahl(quelle)
    alt = quelle.stat().st_size
    grenze = max(2 * alt, alt + 20e6)

    def pruefen(datei):
        if seitenzahl(datei) != s_alt:
            return "Seitenzahl weicht nach der Texterkennung ab"
        if datei.stat().st_size > grenze:
            return f"zu groß nach der Texterkennung ({datei.stat().st_size / 1e6:.0f} MB)"
        if not hat_text(datei, seiten=None, mindestens=100 * min(s_alt or 1, 10)):
            return "auch nach der Texterkennung kaum Text"
        if scan_ohne_text(datei):
            return "auch nach der Texterkennung kaum Text auf den meisten Seiten"
        return None

    gruende = []
    betriebsart = scan_ohne_text(quelle) or "--skip-text"
    versuche = [("Texterkennung", quelle, "deu+eng")]
    if ziel.exists():
        if not pruefen(ziel):
            return True, "", "Texterkennung"
        ziel.unlink()

    def aufraeumen():
        for hilfsdatei in ziel.parent.glob(ziel.stem + "-hilf-*.pdf"):
            hilfsdatei.unlink(missing_ok=True)

    while versuche:
        weg, eingabe, sprachen = versuche.pop(0)
        if eingabe is None:
            # neu rastern erst dann, wenn es gebraucht wird
            eingabe = ziel.with_name(ziel.stem + "-hilf-raster.pdf")
            f2 = _neu_rastern(quelle, eingabe, dpi)
            if f2:
                gruende.append(f"neu rastern: {f2}")
                continue
        fehler = _ocrmypdf(eingabe, ziel, sprachen,
                           "--skip-text" if "Neurastern" in weg else betriebsart)
        grund = f"ocrmypdf-Fehler: {fehler}" if fehler else pruefen(ziel)
        if not grund:
            aufraeumen()
            return True, "", weg
        ziel.unlink(missing_ok=True)
        gruende.append(f"{weg}: {grund}")
        if weg != "Texterkennung":
            continue
        if fehler:
            if "InputFileError" in fehler or "ncrypt" in fehler:
                offen = ziel.with_name(ziel.stem + "-hilf-offen.pdf")
                f2 = _entschluesseln(quelle, offen)
                if f2:
                    gruende.append(f"entschlüsseln: {f2}")
                else:
                    versuche.append(("Texterkennung nach Entschlüsseln", offen, sprachen))
            versuche.append(("Texterkennung nach Neurastern", None, sprachen))
        elif "kaum Text" in grund and _tesseract_kann("frk"):
            versuche.append(("Texterkennung Fraktur", quelle, "frk+deu"))
    aufraeumen()
    return False, "; ".join(gruende), ""


def datei_ersetzen(alt_md5, pfad, ziel):
    """Ersetzt die Datei eines Anhangs. Gibt None oder die Fehlermeldung zurück.
    Bewusst nicht über die Schnittstelle: Eine dort ersetzte Datei hält Zotero sofort für
    abgeglichen und lädt sie nie hoch
    (https://forums.zotero.org/discussion/134511, geprüft im Dezember 2026)."""
    try:
        if pruefsumme(ziel) != alt_md5:
            return "Datei wurde inzwischen geändert"
        datei_ablegen(ziel, pfad.read_bytes())
        return None
    except (RuntimeError, OSError) as e:
        return str(e)


def befehl_aufbereiten(z, ab_mb, dpi, texterkennung, probe, schreiben, erneut=False, je_seite=0, nur=()):
    werkzeuge_pruefen("gs", "pdfinfo", "pdftotext", "pdfimages", *(["ocrmypdf"] if texterkennung else []))
    erledigt = set()
    if AUFBEREITET.exists():
        with open(AUFBEREITET, encoding="utf-8") as f:
            erledigt = {zeile.split("\t")[0] for zeile in f if zeile.strip()}
    verworfen = set()
    if VERWORFEN.exists() and not erneut:
        with open(VERWORFEN, encoding="utf-8") as f:
            verworfen = {tuple(zeile.split("\t")[:3]) for zeile in f if zeile.strip()}
    print("Prüfe PDF-Anhänge auf Größe" + (" und Textschicht" if texterkennung else "") + " ...", flush=True)
    anhaenge = []
    for item in z.alle("items"):
        d = item["data"]
        if d["itemType"] != "attachment" or d.get("linkMode") != "imported_file" or d["key"] in erledigt:
            continue
        if nur and d["key"] not in nur and d.get("parentItem") not in nur:
            continue
        pfad = speicherdatei(d["key"], d)
        if pfad and pfad.suffix.lower() == ".pdf":
            anhaenge.append((d, pfad))
    if nur:
        fehlt = set(nur) - {k for d, _ in anhaenge for k in (d["key"], d.get("parentItem"))}
        if fehlt:
            sys.exit("Kein offener PDF-Anhang zu: " + ", ".join(sorted(fehlt)))
    scans = scans_suchen([(d["key"], pfad) for d, pfad in anhaenge]) if texterkennung else set()
    kandidaten = []
    for d, pfad in anhaenge:
        gross = pfad.stat().st_size >= ab_mb * 1e6 and \
            (not je_seite or pfad.stat().st_size >= je_seite * 1e3 * (seitenzahl(pfad) or 1))
        ocr = d["key"] in scans
        if (gross or ocr) and verworfen:
            md5 = pruefsumme(pfad)
            gross = gross and (d["key"], md5, "verkleinern") not in verworfen
            ocr = ocr and (d["key"], md5, "texterkennung") not in verworfen
        if gross or ocr:
            kandidaten.append((d, pfad, ocr, gross))
    kandidaten.sort(key=lambda x: (not x[2], -x[1].stat().st_size))
    n_ocr = sum(1 for k in kandidaten if k[2])
    n_gross = sum(1 for k in kandidaten if k[3])
    mb = sum(k[1].stat().st_size for k in kandidaten) / 1e6
    mb_text = f"{mb:,.0f}".replace(",", ".")
    print(f"Zu bearbeiten: {len(kandidaten)} PDFs, zusammen {mb_text} MB. "
          f"Texterkennung: {n_ocr}, ab {ab_mb} MB zum Verkleinern: {n_gross}.")
    if not schreiben and not probe:
        for d, pfad, ocr, gross in kandidaten:
            was = " + ".join(x for x, ja in (("Texterkennung", ocr), ("verkleinern", gross)) if ja)
            print(f"  {pfad.stat().st_size / 1e6:6.0f} MB  {d['key']}  {was:28} {pfad.name[:70]}")
        print("Probelauf, nichts bearbeitet. Mit --probe N die ersten N nach "
              f"{KLEIN} rechnen, mit --schreiben alle bearbeiten und in Zotero ersetzen.")
        return
    if probe and not schreiben:
        kandidaten = kandidaten[:probe]
    else:
        z.anmelden()
    vorher = nachher = 0
    fehler_liste = []
    for nr, (d, pfad, ocr, gross) in enumerate(kandidaten, 1):
        md5 = pruefsumme(pfad)
        alt = pfad.stat().st_size / 1e6
        aktuell, schritte, gescheitert = pfad, [], []
        if ocr:
            ziel = KLEIN / f"{d['key']}_{md5[:8]}_ocr.pdf"
            try:
                ok, grund, weg = pdf_texterkennung(aktuell, ziel, max(dpi, 250))
            except Exception as e:
                ok, grund, weg = False, f"unerwarteter Fehler: {type(e).__name__}: {e}"[:160], ""
            if ok:
                aktuell = ziel
                schritte.append(weg)
            else:
                schritte.append(f"keine Texterkennung ({grund})")
                gescheitert.append(("texterkennung", grund))
        if gross and aktuell.stat().st_size >= ab_mb * 1e6:
            ziel = KLEIN / f"{d['key']}_{md5[:8]}_{'ocr_' if aktuell != pfad else ''}{dpi}.pdf"
            ok, grund = pdf_verkleinern(aktuell, ziel, dpi)
            if ok:
                aktuell = ziel
                schritte.append("verkleinert")
            else:
                schritte.append(f"nicht verkleinert ({grund})")
                gescheitert.append(("verkleinern", grund))
        if schreiben and gescheitert:
            neu_liste = not VERWORFEN.exists()
            with open(VERWORFEN, "a", encoding="utf-8") as f:
                if neu_liste:
                    f.write("schluessel\tmd5\tschritt\tgrund\tdatei\tdatum\n")
                for schritt, grund in gescheitert:
                    f.write(f"{d['key']}\t{md5}\t{schritt}\t{grund}\t{pfad.name}\t{datetime.now():%Y-%m-%d}\n")
        neu = aktuell.stat().st_size / 1e6
        zeile = f"{nr:4}/{len(kandidaten)} {alt:6.0f} -> {neu:5.0f} MB  {pfad.name[:60]}  {', '.join(schritte)}"
        if aktuell == pfad:
            print(f"{zeile}  bleibt", flush=True)
            continue
        vorher += alt
        nachher += neu
        if not schreiben:
            print(f"{zeile}  Probe: {aktuell}", flush=True)
            continue
        fehler = datei_ersetzen(md5, aktuell, pfad)
        if fehler:
            fehler_liste.append(pfad.name)
            print(f"{zeile}  NICHT ersetzt: {fehler}", flush=True)
            continue
        AUFBEREITET.parent.mkdir(parents=True, exist_ok=True)
        with open(AUFBEREITET, "a", encoding="utf-8") as f:
            f.write(f"{d['key']}\t{md5}\t{pruefsumme(aktuell)}\t{', '.join(schritte)}\t{pfad.name}\n")
        print(f"{zeile}  ersetzt", flush=True)
    print(f"Zusammen {vorher:,.0f} MB -> {nachher:,.0f} MB.".replace(",", "."))
    if fehler_liste:
        print(f"Nicht ersetzt: {len(fehler_liste)}")
    if schreiben and nachher:
        print("In Zotero jetzt abgleichen, erst dann liegen die neuen Fassungen auch auf dem Server.")
        print("Zotero sucht in ersetzten Dateien noch im alten Text. Dafür die Einträge in Zotero markieren "
              "und im Kontextmenü neu indizieren lassen.")
    if not schreiben:
        print(f"Probe, in Zotero nichts geändert. Die Dateien liegen zum Ansehen in {KLEIN}.")


ZU_GROSS = ZUSTAND / "import_zu_gross.tsv"


def befehl_importieren(z, tabelle, schreiben, grenze, verkleinern_ab=0, dpi=200, hoechstens=0):
    auftraege, sonst, pruefen = auftraege_lesen(tabelle)
    pfade = sammlungsbaum(z)
    fehlende_ziele = sorted({ziel for a in auftraege for ziel in a["ziele"]} - pfade.keys())
    if fehlende_ziele:
        sys.exit("Zielsammlungen fehlen:\n  " + "\n  ".join(fehlende_ziele))
    if any(len(a["dateien"]) > 1 for a in auftraege) and not shutil.which("pdfunite"):
        sys.exit("pdfunite fehlt (Paket poppler-utils), es wird zum Zusammenführen von Kapiteln gebraucht.")

    erledigt = set()
    if PROTOKOLL.exists():
        with open(PROTOKOLL, encoding="utf-8", newline="") as f:
            erledigt = {r["kennung"] for r in csv.DictReader(f, delimiter="\t")}
    anhaenge = [i["data"] for i in z.alle("items") if i["data"]["itemType"] == "attachment"]
    vorhanden = {d.get("md5") for d in anhaenge if d.get("md5")}

    fehlt, schon, offen, zu_gross = [], [], [], []
    print(f"Prüfe {sum(len(a['dateien']) for a in auftraege)} Dateien ...")
    for a in auftraege:
        weg = [p for p in a["dateien"] if not p.exists()]
        if weg:
            fehlt.extend(weg)
            continue
        if a["kennung"] in erledigt:
            schon.append(a)
            continue
        if hoechstens and sum(p.stat().st_size for p in a["dateien"]) > hoechstens * 1e6:
            zu_gross.append(a)
            continue
        if len(a["dateien"]) == 1:
            a["md5"] = pruefsumme(a["dateien"][0])
            if a["md5"] in vorhanden:
                schon.append(a)
                continue
        offen.append(a)

    # Anhänge ohne Datei aus einem abgebrochenen Lauf: eigenständig, Titel eines offenen
    # Auftrags, ohne Prüfsumme und in den letzten drei Tagen angelegt.
    grenze_zeit = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    offene_titel = {a["titel"] for a in offen}
    verwaist = [d for d in anhaenge if d.get("title") in offene_titel and not d.get("parentItem")
                and not d.get("md5") and d.get("dateAdded", "") >= grenze_zeit]

    zaehler = Counter(z for a in offen for z in a["ziele"])
    groesse = sum(p.stat().st_size for a in offen for p in a["dateien"]) / 1e6
    print("Neue Anhänge je Sammlung:")
    for ziel in sorted(zaehler):
        print(f"  {zaehler[ziel]:5}  {ziel}")
    mb = f"{groesse:,.0f}".replace(",", ".")
    print(f"Zu importieren: {len(offen)} Anhänge aus "
          f"{sum(len(a['dateien']) for a in offen)} Dateien, zusammen {mb} MB.")
    for a in offen:
        if len(a["dateien"]) > 1:
            print(f"  zusammengeführt: {a['titel']} aus {len(a['dateien'])} Kapiteln")
    print(f"Schon in Zotero oder im Protokoll: {len(schon)}")
    if zu_gross:
        ZU_GROSS.parent.mkdir(parents=True, exist_ok=True)
        with open(ZU_GROSS, "w", encoding="utf-8") as f:
            f.write("kennung\tMB\tziele\tpfad\n")
            for a in zu_gross:
                mb = sum(p.stat().st_size for p in a["dateien"]) / 1e6
                f.write(f"{a['kennung']}\t{mb:.1f}\t{'; '.join(sorted(a['ziele']))}\t{a['dateien'][0]}\n")
        print(f"Über {hoechstens} MB, diesmal ausgelassen: {len(zu_gross)}, Liste in {ZU_GROSS}")
        for a in zu_gross:
            print(f"  {sum(p.stat().st_size for p in a['dateien']) / 1e6:5.0f} MB  {a['name']}")
    if verwaist:
        print(f"Anhänge ohne Datei aus einem abgebrochenen Lauf, werden vorher gelöscht: {len(verwaist)}")
        for d in verwaist:
            print(f"  {d['title']} ({d['key']})")
    if fehlt:
        print(f"Dateien nicht gefunden: {len(fehlt)}")
        for p in fehlt[:20]:
            print(f"  {p}")
    print("Nicht importiert laut Einteilung: " +
          ", ".join(f"{k} {v}" for k, v in sorted(sonst.items())))
    for d in pruefen:
        print(f"  Prüfen, an bestehenden Eintrag hängen: {d}")
    if not offen:
        return
    if grenze:
        offen = offen[:grenze]
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben importieren"
              + (f", hier begrenzt auf {grenze}." if grenze else "."))
        return

    z.anmelden()
    for d in verwaist:
        eintrag_loeschen(z, d["key"], d.get("title", ""))
    ARBEIT.mkdir(parents=True, exist_ok=True)
    fehlgeschlagen = []
    neu_protokoll = not PROTOKOLL.exists()
    PROTOKOLL.parent.mkdir(parents=True, exist_ok=True)
    with open(PROTOKOLL, "a", encoding="utf-8", newline="") as prot:
        if neu_protokoll:
            prot.write("kennung\tmd5\tschluessel\tziele\n")
        for nr, a in enumerate(offen, 1):
            if len(a["dateien"]) > 1:
                pfad = ARBEIT / a["name"]
                subprocess.run(["pdfunite", *map(str, a["dateien"]), str(pfad)], check=True)
                a["md5"] = pruefsumme(pfad)
            else:
                pfad = a["dateien"][0]
                if (verkleinern_ab and pfad.suffix.lower() == ".pdf"
                        and pfad.stat().st_size >= verkleinern_ab * 1e6):
                    werkzeuge_pruefen("gs", "pdfinfo")
                    klein = KLEIN / f"import_{a['md5'][:12]}_{dpi}.pdf"
                    ok, grund = pdf_verkleinern(pfad, klein, dpi)
                    if ok:
                        print(f"  verkleinert: {pfad.name} {pfad.stat().st_size / 1e6:.0f} -> "
                              f"{klein.stat().st_size / 1e6:.0f} MB")
                        pfad = klein
                        a["md5"] = pruefsumme(klein)
                    else:
                        print(f"  nicht verkleinert: {pfad.name}: {grund}")
            endung = pfad.suffix.lower()
            eintrag = {"itemType": "attachment", "linkMode": "imported_file", "title": a["titel"],
                       "contentType": INHALTSTYP.get(endung, "application/octet-stream"), "charset": "",
                       "filename": a["name"], "collections": sorted(pfade[p] for p in a["ziele"]),
                       "tags": [], "relations": {}, "note": ""}
            antwort = z.anfrage("POST", f"{BIB}/items", [eintrag])
            if antwort.get("failed") or "0" not in antwort.get("success", {}):
                sys.exit(f"Anlegen fehlgeschlagen bei {a['kennung']}: {antwort.get('failed')}")
            key = antwort["success"]["0"]
            fehler = anhang_mit_datei(z, key, pfad, a["md5"], a["name"])
            if fehler:
                eintrag_loeschen(z, key, a["titel"])
                mb = pfad.stat().st_size / 1e6
                fehlgeschlagen.append((a, pfad, mb, fehler))
                print(f"  nicht hochgeladen ({mb:.0f} MB): {pfad.name}: {fehler}")
                continue
            prot.write(f"{a['kennung']}\t{a['md5']}\t{key}\t{'; '.join(sorted(a['ziele']))}\n")
            prot.flush()
            if nr % 25 == 0 or nr == len(offen):
                print(f"  {nr} von {len(offen)}")
    print(f"Importiert: {len(offen) - len(fehlgeschlagen)} Anhänge. Protokoll: {PROTOKOLL}")
    if fehlgeschlagen:
        with open(FEHLGESCHLAGEN, "w", encoding="utf-8") as f:
            f.write("kennung\tMB\tziele\tpfad\tfehler\n")
            for a, pfad, mb, fehler in fehlgeschlagen:
                f.write(f"{a['kennung']}\t{mb:.1f}\t{'; '.join(sorted(a['ziele']))}\t{pfad}\t{fehler}\n")
        print(f"Nicht hochgeladen: {len(fehlgeschlagen)}, Liste in {FEHLGESCHLAGEN}")


def kennungen(text):
    """ISBN-13 (nur Ziffern) und DOIs (klein) aus einem Text."""
    text = text or ""
    isbn = {re.sub(r"\D", "", m) for m in re.findall(r"97[89](?:[-\s]?\d){10}", text)}
    doi = {m.lower().rstrip(".") for m in re.findall(r"10\.\d{4,9}/[^\s\"<>]+", text)}
    return isbn, doi


def befehl_anhaengen(z, ordner, schreiben, aufraeumen):
    dateien = sorted(p for p in ordner.iterdir() if p.is_file() and p.suffix.lower() in (".pdf", ".epub"))
    eintraege = [i["data"] for i in z.alle("items/top") if i["data"]["itemType"] not in OHNE_EIGENEN_EINTRAG]
    nach_isbn, nach_doi = {}, {}
    for d in eintraege:
        isbn, doi = kennungen(" ".join(str(d.get(f, "")) for f in ("ISBN", "DOI", "extra", "url")))
        for k in isbn:
            nach_isbn.setdefault(k, d)
        for k in doi:
            nach_doi.setdefault(k, d)
    paare, ohne = [], []
    for p in dateien:
        name = p.stem.replace("_", "/", 1) if re.match(r"10\.\d{4,9}_", p.stem) else p.stem
        isbn, doi = kennungen(name)
        d = next((nach_isbn[k] for k in isbn if k in nach_isbn), None) or \
            next((nach_doi[k] for k in doi if k in nach_doi), None)
        if not d:
            # Dateiname nur aus der ISBN, Eintrag mit DOI 10.1007/<ISBN>
            d = next((v for k, v in nach_doi.items() for i in isbn if i in re.sub(r"\D", "", k)), None)
        (paare if d else ohne).append((p, d))
    print(f"Dateien in {ordner}: {len(dateien)}, mit passendem Eintrag in Zotero: {len(paare)}")
    fertig = []
    if paare and schreiben:
        z.anmelden()
    for p, d in paare:
        kinder = z.anfrage("GET", f"{BIB}/items/{d['key']}/children")
        hat_datei = any(k["data"].get("linkMode") in ("imported_file", "imported_url") and
                        k["data"].get("contentType") in ("application/pdf", "application/epub+zip") for k in kinder)
        zeile = f"  {p.name[:45]:45} -> {(d.get('title') or '')[:60]}"
        if hat_datei:
            print(f"{zeile}  (hat schon eine Datei, ausgelassen)")
            continue
        if not schreiben:
            print(zeile)
            continue
        eintrag = {"itemType": "attachment", "parentItem": d["key"], "linkMode": "imported_file",
                   "title": "PDF" if p.suffix.lower() == ".pdf" else "EPUB",
                   "contentType": INHALTSTYP.get(p.suffix.lower(), "application/octet-stream"),
                   "charset": "", "filename": p.name, "tags": [], "relations": {}, "note": ""}
        antwort = z.anfrage("POST", f"{BIB}/items", [eintrag])
        key = antwort.get("success", {}).get("0")
        fehler = anhang_mit_datei(z, key, p, pruefsumme(p), p.name) if key else str(antwort.get("failed"))
        if fehler:
            if key:
                eintrag_loeschen(z, key, p.name)
            print(f"{zeile}  FEHLER: {fehler}")
            continue
        fertig.append(p)
        print(f"{zeile}  angehängt")
    for p, _ in ohne:
        print(f"  ohne passenden Eintrag: {p.name}")
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben anhängen.")
        return
    print(f"Angehängt: {len(fertig)}")
    if aufraeumen and fertig:
        weg = 0
        for p in fertig:
            if shutil.which("gio") and subprocess.run(["gio", "trash", str(p)]).returncode == 0:
                weg += 1
            else:
                print(f"  nicht in den Papierkorb gelegt: {p.name}")
        print(f"{weg} angehängte Dateien aus {ordner} in den Papierkorb gelegt.")


def befehl_eingang(z, plan, schreiben):
    ziel = plan.get("eingang", "99 Eingang")
    pfade = sammlungsbaum(z)
    if ziel not in pfade:
        sys.exit(f"Sammlung fehlt: {ziel}")
    lose = [i["data"] for i in z.alle("items/top") if not i["data"].get("collections")
            and not i["data"].get("deleted")]
    print(f"Einträge ohne Sammlung: {len(lose)}")
    for d in lose[:30]:
        print(f"  {(d.get('title') or d['itemType'])[:90]}")
    if len(lose) > 30:
        print(f"  … und {len(lose) - 30} weitere")
    if not lose:
        return
    if not schreiben:
        print(f"Probelauf, nichts geändert. Mit --schreiben nach „{ziel}“ legen.")
        return
    z.anmelden()
    for d in lose:
        z.anfrage("PATCH", f"{BIB}/items/{d['key']}", {"collections": [pfade[ziel]]},
                  {"If-Unmodified-Since-Version": str(d["version"])})
    print(f"Nach „{ziel}“ gelegt: {len(lose)}")


def _ascii(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", " ", text)


def _marc_felder(rec, tag):
    return rec.findall(f"m:datafield[@tag='{tag}']", MARC)


def _marc_sub(feld, code):
    return " ".join((s.text or "").strip() for s in feld.findall(f"m:subfield[@code='{code}']", MARC))


def _marc_kontroll(rec, tag):
    f = rec.find(f"m:controlfield[@tag='{tag}']", MARC)
    return (f.text or "") if f is not None else ""


def _marc_datensatz(rec):
    titel = " ".join(_marc_sub(f, "a").strip(" /:") +
                     (" : " + _marc_sub(f, "b").strip(" /:") if _marc_sub(f, "b") else "")
                     for f in _marc_felder(rec, "245"))
    titel = re.sub(r"\s+", " ", titel).strip(" /:")
    personen = " ".join(_marc_sub(f, "a") for t in ("100", "700", "110") for f in _marc_felder(rec, t))
    verlag = " ".join(_marc_sub(f, "b") for t in ("264", "260") for f in _marc_felder(rec, t)).strip(" ,:")
    jahr = ""
    for t in ("264", "260"):
        for f in _marc_felder(rec, t):
            m = re.search(r"\d{4}", _marc_sub(f, "c"))
            if m and not jahr:
                jahr = m.group(0)
    if not jahr:
        jahr = _marc_kontroll(rec, "008")[7:11]
    online = _marc_kontroll(rec, "007").startswith("cr") or any(
        "online" in _marc_sub(f, "a").lower() for f in _marc_felder(rec, "338"))
    alles = " ".join((s.text or "") for s in rec.iter(f"{{{MARC['m']}}}subfield"))
    vor_ort = bool(re.search(r"lesesaal|einzelplatz|vor ort", alles, re.I))
    urls = [_marc_sub(f, "u") for f in _marc_felder(rec, "856") if _marc_sub(f, "u")]
    volltext = next((u for f in _marc_felder(rec, "856") for u in [_marc_sub(f, "u")]
                     if u and not re.search(r"inhaltsverzeichnis|toc|cover|klappentext",
                                            _marc_sub(f, "3") + u, re.I)), "")
    return {"ppn": _marc_kontroll(rec, "001"), "titel": titel, "personen": personen, "verlag": verlag,
            "jahr": jahr, "online": online, "vor_ort": vor_ort, "url": volltext or (urls[0] if urls else "")}


def _sru_suche(datenbank, suche):
    q = urllib.parse.urlencode({"version": "1.1", "operation": "searchRetrieve", "maximumRecords": "15",
                                "recordSchema": "marcxml", "query": f'pica.all="{suche}"'})
    with urllib.request.urlopen(f"{SRU}{datenbank}?{q}", timeout=60) as r:
        wurzel = ET.fromstring(r.read())
    return [_marc_datensatz(rec) for rec in wurzel.iter(f"{{{MARC['m']}}}record")]


def _passt(d, k):
    nachname = _ascii(k["autor"].split(",")[0]).split()
    wort = [w for w in _ascii(k["titel"]).split() if len(w) > 3][:2]
    return (not nachname or nachname[-1] in _ascii(d["personen"] + " " + d["titel"])) and \
        all(w in _ascii(d["titel"]) for w in wort)


def _in_zotero(z, k):
    """Titel eines passenden Eintrags, "" wenn keiner passt, None wenn Zotero nicht antwortet."""
    nachname = k["autor"].split(",")[0].strip()
    try:
        daten = z.anfrage("GET", f"{BIB}/items/top?limit=100&q=" + urllib.parse.quote(nachname))
    except SystemExit:
        return None
    wort = [w for w in _ascii(k["titel"]).split() if len(w) > 3][:2]
    for i in daten or []:
        t = _ascii(i["data"].get("title", ""))
        if wort and all(w in t for w in wort):
            return i["data"].get("title", "")
    return ""


def befehl_katalog(z, plan, tabelle, ausgabe, datenbank, link):
    einstellung = plan.get("katalog", {})
    datenbank = datenbank or einstellung.get("datenbank")
    link = link or einstellung.get("link", "")
    if not datenbank:
        sys.exit("Keine Katalogdatenbank angegeben. Mit --datenbank oder im Plan unter [katalog] "
                 "datenbank = \"opac-de-18\" festlegen, siehe README.")
    if not tabelle.exists():
        sys.exit(f"Kandidatenliste nicht gefunden: {tabelle}")
    with open(tabelle, encoding="utf-8") as f:
        kandidaten = list(csv.DictReader(f, delimiter="\t"))
    fehlt = {"bereich", "autor", "titel", "suche", "warum"} - set(kandidaten[0] if kandidaten else [])
    if fehlt:
        sys.exit(f"In {tabelle} fehlen die Spalten: {', '.join(sorted(fehlt))}")
    reihenfolge = {"E-Book": 0, "E-Book, nur vor Ort": 1, "nur gedruckt": 2, "nicht gefunden": 3}
    ergebnisse, zotero_still = [], False
    for nr, k in enumerate(kandidaten, 1):
        try:
            treffer = [d for d in _sru_suche(datenbank, k["suche"]) if _passt(d, k)]
        except Exception as e:
            treffer, k["fehler"] = [], str(e)
        treffer.sort(key=lambda d: (not d["online"], d["vor_ort"], -int(d["jahr"] or 0)))
        if any(d["online"] and not d["vor_ort"] for d in treffer):
            status = "E-Book"
        elif any(d["online"] for d in treffer):
            status = "E-Book, nur vor Ort"
        elif treffer:
            status = "nur gedruckt"
        else:
            status = "nicht gefunden"
        vorhanden = _in_zotero(z, k)
        zotero_still = zotero_still or vorhanden is None
        ergebnisse.append((k, status, treffer[:4], vorhanden))
        print(f"{nr:3}/{len(kandidaten)}  {status:20} {'[in Zotero] ' if vorhanden else ''}"
              f"{k['autor'].split(',')[0]}: {k['titel']}", flush=True)
        time.sleep(1)
    if zotero_still:
        print("Hinweis: Zotero hat nicht geantwortet, der Abgleich mit der Bibliothek fehlt teilweise.")

    def katalogeintrag(d):
        name = html.escape(d["titel"][:90])
        return f"<a href='{html.escape(link)}{d['ppn']}'>{name}</a>" if link else f"{name} (PPN {d['ppn']})"

    teile = ["<!DOCTYPE html><meta charset='utf-8'>",
             f"<title>Katalogprüfung {html.escape(datenbank)}</title>",
             "<style>body{font-family:sans-serif;max-width:1100px;margin:2em auto;line-height:1.4}"
             "td,th{border-bottom:1px solid #ccc;padding:.4em;vertical-align:top;text-align:left}"
             "table{border-collapse:collapse;width:100%}.E{color:#060;font-weight:bold}.z{color:#666}</style>",
             f"<p>Stand {time.strftime('%d.%m.%Y %H:%M')}. Quelle: K10plus-SRU, Datenbank "
             f"{html.escape(datenbank)}. „E-Book“ heißt: Online-Ausgabe im Katalog, ohne Hinweis auf "
             "Nutzung nur vor Ort.</p>"]
    for bereich in dict.fromkeys(k["bereich"] for k in kandidaten):
        teile.append(f"<h2>{html.escape(bereich)}</h2><table>"
                     "<tr><th>Status</th><th>Werk</th><th>Treffer im Katalog</th></tr>")
        for k, status, treffer, vorhanden in sorted((e for e in ergebnisse if e[0]["bereich"] == bereich),
                                                    key=lambda e: reihenfolge[e[1]]):
            links = "<br>".join(
                f"{katalogeintrag(d)} ({html.escape(d['verlag'][:40])} {d['jahr']}"
                f"{', online' if d['online'] else ''}{', nur vor Ort' if d['vor_ort'] else ''})"
                + (f" <a href='{html.escape(d['url'])}'>Volltext</a>" if d["online"] and d["url"] else "")
                for d in treffer) or html.escape(k.get("fehler", ""))
            werk = (f"{html.escape(k['autor'])}: <b>{html.escape(k['titel'])}</b>"
                    f"<br><small>{html.escape(k['warum'])}</small>"
                    + (f"<br><span class='z'>schon in Zotero: {html.escape(vorhanden)}</span>" if vorhanden else ""))
            teile.append(f"<tr><td class='{'E' if status == 'E-Book' else ''}'>{status}</td>"
                         f"<td>{werk}</td><td>{links}</td></tr>")
        teile.append("</table>")
    ausgabe.parent.mkdir(parents=True, exist_ok=True)
    ausgabe.write_text("\n".join(teile), encoding="utf-8")
    zahl = {s: sum(1 for e in ergebnisse if e[1] == s) for s in reihenfolge}
    print("Zusammen: " + ", ".join(f"{s} {n}" for s, n in zahl.items()))
    print(f"Ergebnis: {ausgabe}")


def zotero_anhaenge_lebend():
    """Liest die Anhänge schreibgeschützt aus zotero.sqlite, auch bei laufendem Zotero.
    Ergebnis: Schlüssel -> True, wenn der Anhang eine Datei hat und weder er noch sein
    Eintrag im Papierkorb liegt."""
    db_pfad = DATENORDNER / "zotero.sqlite"
    if not db_pfad.exists():
        sys.exit(f"Zotero-Datenbank nicht gefunden: {db_pfad}")
    wal = DATENORDNER / "zotero.sqlite-wal"
    if wal.exists() and wal.stat().st_size:
        print("Hinweis: zotero.sqlite-wal ist nicht leer, ganz frische Änderungen fehlen eventuell.")
    db = sqlite3.connect(f"file:{db_pfad}?immutable=1", uri=True)
    papierkorb = {r[0] for r in db.execute("SELECT itemID FROM deletedItems")}
    lebt = {}
    for iid, key, eltern in db.execute(
            "SELECT i.itemID, i.key, a.parentItemID FROM items i JOIN itemAttachments a USING(itemID)"):
        ordner = DATENORDNER / "storage" / key
        hat_datei = ordner.is_dir() and any(f.is_file() and not f.name.startswith(".") for f in ordner.iterdir())
        lebt[key] = hat_datei and iid not in papierkorb and eltern not in papierkorb
    db.close()
    return lebt


def befehl_abgleich(ordner, flach, loeschen, bericht):
    """Gleicht Dateien in Ordnern gegen die Zotero-Bibliothek ab."""
    wurzeln = [(o.expanduser().resolve(), True) for o in ordner] + [(o.expanduser().resolve(), False) for o in flach]
    for w, _ in wurzeln:
        if not w.is_dir():
            sys.exit(f"Ordner nicht gefunden: {w}")
    lebt = zotero_anhaenge_lebend()

    import_pfad, import_md5 = {}, defaultdict(list)
    if PROTOKOLL.exists():
        with open(PROTOKOLL, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                k = r["kennung"]
                if k.endswith("/*"):
                    for p in quelle(k[:-2]).glob("*"):
                        import_pfad[str(p.resolve())] = r["schluessel"]
                else:
                    import_pfad[str(quelle(k).resolve())] = r["schluessel"]
                import_md5[r["md5"]].append(r["schluessel"])

    dateien = []
    for w, rekursiv in wurzeln:
        treffer = w.rglob("*") if rekursiv else w.iterdir()
        dateien += [(w, p) for p in treffer if p.is_file()]
    print(f"Prüfe {len(dateien)} Dateien in {len(wurzeln)} Ordnern ...", flush=True)

    ergebnis, offen = [], []
    for w, p in dateien:
        k = import_pfad.get(str(p))
        if k and lebt.get(k):
            ergebnis.append((w, p, "in Zotero (Import)", k))
        else:
            offen.append((w, p, k))
    groessen = {p.stat().st_size for _, p, _ in offen}
    speicher = defaultdict(list)
    if offen and (DATENORDNER / "storage").is_dir():
        for d in (DATENORDNER / "storage").iterdir():
            if d.is_dir():
                for f in d.iterdir():
                    if f.is_file() and not f.name.startswith(".") and f.stat().st_size in groessen:
                        speicher[pruefsumme(f)].append(d.name)
    for w, p, k in offen:
        m = pruefsumme(p)
        quelle_lebt = [x for x in import_md5.get(m, []) if lebt.get(x)]
        datei_lebt = [x for x in speicher.get(m, []) if lebt.get(x)]
        if quelle_lebt:
            ergebnis.append((w, p, "in Zotero (gleiche Quelle)", quelle_lebt[0]))
        elif datei_lebt:
            ergebnis.append((w, p, "in Zotero (gleiche Datei)", datei_lebt[0]))
        elif (k and k in lebt) or import_md5.get(m) or speicher.get(m):
            ergebnis.append((w, p, "nur im Papierkorb von Zotero", k or ""))
        else:
            ergebnis.append((w, p, "nicht in Zotero", ""))

    summe = defaultdict(lambda: [0, 0])
    for w, p, kat, _ in ergebnis:
        summe[(str(w), kat)][0] += 1
        summe[(str(w), kat)][1] += p.stat().st_size
    print(f"\n{'Anzahl':>6} {'MB':>9}  Kategorie, Ordner")
    for (w, kat), (n, b) in sorted(summe.items()):
        print(f"{n:6} {b / 1e6:9.1f}  {kat:28} {w}")
    weg = [e for e in ergebnis if e[2].startswith("in Zotero")]
    print(f"\nIn Zotero, löschbar: {len(weg)} Dateien, {sum(p.stat().st_size for _, p, _, _ in weg) / 1e6:.0f} MB")
    print(f"Zur Durchsicht: {len(ergebnis) - len(weg)} Dateien")

    bericht.parent.mkdir(parents=True, exist_ok=True)
    with open(bericht, "w", encoding="utf-8") as f:
        f.write("ordner\tdatei\tkategorie\tschluessel\tMB\n")
        for w, p, kat, k in sorted(ergebnis, key=lambda e: (e[2], str(e[1]))):
            f.write(f"{w}\t{p}\t{kat}\t{k}\t{p.stat().st_size / 1e6:.1f}\n")
    print(f"Bericht: {bericht}")

    if not loeschen:
        print("Probelauf, nichts gelöscht. Zum Löschen mit --loeschen aufrufen.")
        return
    neu_protokoll = not ABGLEICH_GELOESCHT.exists()
    jetzt = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(ABGLEICH_GELOESCHT, "a", encoding="utf-8") as log:
        if neu_protokoll:
            log.write("zeit\tdatei\tkategorie\tschluessel\n")
        for w, p, kat, k in weg:
            p.unlink()
            log.write(f"{jetzt}\t{p}\t{kat}\t{k}\n")
    leer = 0
    for w, rekursiv in wurzeln:
        if rekursiv:
            for d in sorted((d for d in w.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
                if not any(d.iterdir()):
                    d.rmdir()
                    leer += 1
    print(f"Gelöscht: {len(weg)} Dateien, {leer} leere Unterordner. Protokoll: {ABGLEICH_GELOESCHT}")


TRENNER = " \t,;|"


def extra_bereinigen(text, regel):
    """Entfernt die Treffer von regel zeilenweise aus text. Eine Zeile mit Treffer verliert
    danach Trenner am Anfang und Ende, eine leer gewordene Zeile entfällt. Gibt den neuen
    Text und die Liste der geänderten Zeilen als (alt, neu oder None) zurück."""
    zeilen, geaendert = [], []
    for zeile in text.splitlines():
        rest = regel.sub("", zeile)
        if rest == zeile:
            zeilen.append(zeile)
            continue
        rest = re.sub(r" {2,}", " ", rest).strip(TRENNER)
        geaendert.append((zeile, rest or None))
        if rest:
            zeilen.append(rest)
    return "\n".join(zeilen), geaendert


def befehl_extra(z, muster, schreiben):
    try:
        regel = re.compile(muster)
    except re.error as e:
        sys.exit(f"Muster ungültig: {e}")
    aenderungen = []
    for item in z.alle("items/top"):
        d = item["data"]
        alt = d.get("extra") or ""
        if not alt or d.get("deleted"):
            continue
        neu, zeilen = extra_bereinigen(alt, regel)
        if zeilen:
            aenderungen.append((d["key"], d["version"], d.get("title") or d["itemType"], alt, neu, zeilen))
    print(f"Einträge mit Treffern im Feld Extra: {len(aenderungen)}")
    for key, _, titel, _, _, zeilen in aenderungen:
        print(f"{key}  {titel[:70]}")
        for vorher, nachher in zeilen:
            print(f"    alt: {vorher}")
            print(f"    neu: {nachher if nachher is not None else '(Zeile entfällt)'}")
    if not aenderungen:
        return
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben entfernen.")
        return
    z.anmelden()
    ZUSTAND.mkdir(parents=True, exist_ok=True)
    neu_protokoll = not EXTRA_PROTOKOLL.exists()
    jetzt = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(EXTRA_PROTOKOLL, "a", encoding="utf-8") as log:
        if neu_protokoll:
            log.write("zeit\tschluessel\talt\tneu\n")
        for key, version, _, alt, neu, _ in aenderungen:
            z.anfrage("PATCH", f"{BIB}/items/{key}", {"extra": neu},
                      {"If-Unmodified-Since-Version": str(version)})
            log.write(f"{jetzt}\t{key}\t{json.dumps(alt, ensure_ascii=False)}\t"
                      f"{json.dumps(neu, ensure_ascii=False)}\n")
    print(f"Geändert: {len(aenderungen)} Einträge. Alte Inhalte stehen in {EXTRA_PROTOKOLL}")


CSL_TYP = {"article-journal": "journalArticle", "journal-article": "journalArticle", "book": "book",
           "monograph": "book", "edited-book": "book", "chapter": "bookSection",
           "book-chapter": "bookSection", "paper-conference": "conferencePaper",
           "proceedings-article": "conferencePaper", "report": "report", "thesis": "thesis",
           "dissertation": "thesis", "posted-content": "preprint", "article": "preprint"}
SPRACHE = {"ger": "de", "eng": "en", "fre": "fr", "spa": "es", "ita": "it", "dut": "nl", "por": "pt"}
KENNUNG_PERSON = {"aut": "author", "edt": "editor", "trl": "translator"}
K10PLUS = "opac-de-627"
UNNOETIG_GROSS = (5, 100)   # verkleinern ab so vielen MB und zugleich so vielen KB je Seite


def _glatt(text):
    """Nur Buchstaben und Ziffern, klein, Umlaute als Grundbuchstaben, für den Titelvergleich."""
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    return "".join(c for c in unicodedata.normalize("NFKD", text).lower() if c.isalnum())


def _sauber(text):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def _name_richten(text):
    """Namen, die ein Verlag in Großbuchstaben liefert, normal schreiben."""
    return text.title() if len(text) > 3 and text.isupper() and "." not in text else text


def _netz(url, kopf=None):
    """Lädt eine Adresse. None heißt nicht gefunden, bei Störungen bricht das Programm ab."""
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP}/1.0", **(kopf or {})})
    fehler = None
    for versuch in (1, 2, 3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 406, 410):
                return None
            fehler = e.code
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            fehler = getattr(e, "reason", e)
        if versuch < 3:
            time.sleep(2 * versuch)
    sys.exit(f"{urllib.parse.urlsplit(url).netloc} antwortet nicht ({fehler}). Nichts weiter geändert.")


def angaben_zu_doi(doi):
    """Angaben zu einer DOI als Zotero-Eintrag, über doi.org von der jeweiligen Vergabestelle."""
    roh = _netz("https://doi.org/" + urllib.parse.quote(doi, safe="/()"),
                {"Accept": "application/vnd.citationstyles.csl+json"})
    try:
        c = json.loads(roh) if roh else None
    except ValueError:
        c = None
    if not isinstance(c, dict):
        return None

    def eins(w):
        return _sauber(str((w[0] if w else "") if isinstance(w, list) else (w or "")))

    titel, unter = eins(c.get("title")), eins(c.get("subtitle"))
    if not titel:
        return None
    if unter and _glatt(unter) not in _glatt(titel):
        titel += (" " if titel[-1] in "?!:" else ": ") + unter
    personen = []
    for feld in ("author", "editor"):
        for p in c.get(feld) or []:
            if p.get("family"):
                personen.append({"creatorType": feld, "lastName": _name_richten(_sauber(p["family"])),
                                 "firstName": _name_richten(_sauber(p.get("given")))})
            elif p.get("literal") or p.get("name"):
                personen.append({"creatorType": feld, "name": _sauber(p.get("literal") or p["name"])})
    datum = ""
    for feld in ("published-print", "issued", "published-online"):
        teile = [t for t in ((c.get(feld) or {}).get("date-parts") or [[]])[0] if t]
        if teile:
            datum = "-".join(f"{int(t):02d}" for t in teile)
            break
    behaelter = eins(c.get("container-title"))
    typ = CSL_TYP.get(c.get("type"), "journalArticle" if behaelter else "document")
    seiten = str(c.get("page") or c.get("article-number") or "").replace("–", "-")
    e = {"itemType": typ, "title": titel, "creators": personen, "date": datum,
         "language": c.get("language") or "", "url": f"https://doi.org/{doi}"}
    if typ == "journalArticle":
        e.update(publicationTitle=behaelter, volume=str(c.get("volume") or ""),
                 issue=str(c.get("issue") or ""), pages=seiten, ISSN=eins(c.get("ISSN")), DOI=doi)
    elif typ == "bookSection":
        e.update(bookTitle=behaelter, pages=seiten, publisher=eins(c.get("publisher")),
                 ISBN=eins(c.get("ISBN")), extra=f"DOI: {doi}")
    elif typ == "conferencePaper":
        e.update(proceedingsTitle=behaelter, pages=seiten, publisher=eins(c.get("publisher")), DOI=doi)
    elif typ == "book":
        e.update(publisher=eins(c.get("publisher")), ISBN=eins(c.get("ISBN")), extra=f"DOI: {doi}")
    elif typ == "preprint":
        e.update(repository=eins(c.get("publisher")), DOI=doi)
    else:
        e.update(extra=f"DOI: {doi}")
    return {k: v for k, v in e.items() if v}


def _marc_eintrag(rec, isbn):
    """Buch aus einem MARC-Datensatz als Zotero-Eintrag."""
    ohne_klammern = lambda t: re.sub(r"[\[\]]", "", t).strip(" ,:;/")
    f = next(iter(_marc_felder(rec, "245")), None)
    if f is None:
        return None
    titel, unter = _marc_sub(f, "a").strip(" /:"), _marc_sub(f, "b").strip(" /:")
    personen = []
    for tag in ("100", "700"):
        for p in _marc_felder(rec, tag):
            rollen = {(s.text or "").strip() for s in p.findall("m:subfield[@code='4']", MARC)}
            art = next((KENNUNG_PERSON[r] for r in ("aut", "edt", "trl") if r in rollen), None)
            art = art or ("author" if tag == "100" and not rollen else None)
            nach, _, vor = _marc_sub(p, "a").strip(" ,").partition(",")
            person = {"creatorType": art, "lastName": nach.strip(), "firstName": vor.strip()}
            if art and nach and person not in personen:
                personen.append(person)
    if any(p["creatorType"] in ("author", "editor") for p in personen):
        personen.sort(key=lambda p: ("author", "editor", "translator").index(p["creatorType"]))
    ort = verlag = ""
    for tag in ("264", "260"):
        for v in _marc_felder(rec, tag):
            orte = [ohne_klammern(s.text or "") for s in v.findall("m:subfield[@code='a']", MARC)]
            ort = ort or ", ".join(o for o in orte if o)
            verlage = [ohne_klammern(s.text or "") for s in v.findall("m:subfield[@code='b']", MARC)]
            verlag = verlag or next((x for x in verlage if x), "")
    nummern = []
    for n in _marc_felder(rec, "020"):
        nummern += [k for k in kennungen(_marc_sub(n, "a") + " " + _marc_sub(n, "9"))[0] if k not in nummern]
    if isbn not in nummern:
        nummern.insert(0, isbn)
    umfang = next((_marc_sub(u, "a") for u in _marc_felder(rec, "300")), "")
    seiten = max((int(x) for x in re.findall(r"(\d+)\s*(?:S\b|Seiten|p\b|pages)", umfang)), default=0)
    sprache = next((_marc_sub(s, "a").split()[0] for s in _marc_felder(rec, "041") if _marc_sub(s, "a")), "") \
        or _marc_kontroll(rec, "008")[35:38]
    e = {"itemType": "book", "title": f"{titel}: {unter}" if unter else titel, "creators": personen,
         "edition": ohne_klammern(next((_marc_sub(a, "a") for a in _marc_felder(rec, "250")), "")),
         "place": ort, "publisher": verlag, "date": _marc_datensatz(rec)["jahr"], "ISBN": " ".join(nummern),
         "numPages": str(seiten or ""), "language": SPRACHE.get(sprache, sprache if sprache.isalpha() else "")}
    return {k: v for k, v in e.items() if v}


def angaben_zu_isbn(isbn, datenbanken):
    """Angaben zu einer ISBN aus dem K10plus, elektronische Ausgaben zuerst."""
    for datenbank in dict.fromkeys(datenbanken):
        for suche in (f"pica.isb={isbn}", f'pica.all="{isbn}"'):
            q = urllib.parse.urlencode({"version": "1.1", "operation": "searchRetrieve", "maximumRecords": "10",
                                        "recordSchema": "marcxml", "query": suche})
            roh = _netz(f"{SRU}{datenbank}?{q}")
            try:
                saetze = list(ET.fromstring(roh).iter(f"{{{MARC['m']}}}record")) if roh else []
            except ET.ParseError:
                saetze = []
            saetze.sort(key=lambda r: not _marc_kontroll(r, "007").startswith("cr"))
            for rec in saetze:
                e = _marc_eintrag(rec, isbn)
                if e and e.get("creators"):
                    return e
    return None


def isbn13(text):
    """Eine ISBN-10 oder ISBN-13 als 13 Ziffern, sonst None. Die Prüfziffer muss stimmen."""
    n = re.sub(r"[\s-]", "", text).upper()
    if re.fullmatch(r"\d{9}[\dX]", n):
        if sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(n)) % 11:
            return None
        kern = "978" + n[:9]
        return kern + str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(kern)) % 10)
    if re.fullmatch(r"97[89]\d{10}", n) and not sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(n)) % 10:
        return n
    return None


def _doi_aus_namen(name):
    m = re.match(r"(10\.\d{4,9})[_/](.+)", name)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _anfangstext(dateien, seiten=6):
    aus = []
    for p in dateien[:3]:
        r = subprocess.run(["pdftotext", "-q", "-l", str(seiten), str(p), "-"], capture_output=True,
                           text=True, errors="replace")
        aus.append(r.stdout)
    return "\n".join(aus)


def angaben_finden(dateien, kennung, datenbanken):
    """Sucht Angaben zu den Dateien. Gibt (Eintrag, Herkunft, Hinweis) zurück, der Eintrag ist
    None, wenn nichts Sicheres zu finden war. Ohne vorgegebene Kennung gilt ein Fund nur, wenn
    sein Titel am Anfang des Dokuments oder im Dateinamen steht."""
    text = _anfangstext(dateien)
    vergleich = _glatt(text) + " " + " ".join(_glatt(p.stem) for p in dateien)

    def titel_passt(e):
        haupt = _glatt(re.split(r"[:.?!–]\s", e["title"])[0])
        return bool(haupt) and (haupt if len(haupt) >= 12 else _glatt(e["title"])[:40]) in vergleich

    if kennung:
        kennung = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*|isbn:?\s*)", "", kennung.strip(), flags=re.I)
        if kennung.startswith("10."):
            e, herkunft = angaben_zu_doi(kennung), f"DOI {kennung}"
        elif isbn13(kennung):
            e, herkunft = angaben_zu_isbn(isbn13(kennung), datenbanken), f"ISBN {isbn13(kennung)}"
        else:
            return None, "", f"„{kennung}“ ist weder eine DOI noch eine gültige ISBN"
        if not e:
            return None, "", f"keine Angaben zu {herkunft}"
        return e, herkunft, "" if titel_passt(e) else "Titel steht nicht am Anfang der Datei, bitte prüfen"
    dois, isbns = [], []
    for p in dateien:
        doi = _doi_aus_namen(p.stem)
        if doi:
            dois.append(doi)
        isbns += [isbn13(m) for m in re.findall(r"97[89](?:-?\d){10}", p.stem)]
    for m in re.findall(r"10\.\d{4,9}/[^\s\"<>,;]+", text):
        m = m.rstrip(".)]}")
        if m.lower() not in [d.lower() for d in dois]:
            dois.append(m)
    isbns += [isbn13(m) for m in re.findall(r"97[89](?:[-– ]?\d){10}", text.replace("–", "-"))]
    isbns = [i for i in dict.fromkeys(isbns) if i]
    if not dois and not isbns:
        return None, "", "keine DOI oder ISBN gefunden, mit --kennung angeben"
    # eine ISBN im Dateinamen steht für das ganze Buch, eine DOI im Text oft für ein Zitat
    im_namen = [i for i in isbns if any(i in re.sub(r"\D", "", p.stem) for p in dateien)]
    versuche = [("ISBN", i) for i in im_namen] + [("DOI", d) for d in dois[:6]] + \
        [("ISBN", i) for i in isbns[:4] if i not in im_namen]
    for art, wert in versuche:
        e = angaben_zu_doi(wert) if art == "DOI" else angaben_zu_isbn(wert, datenbanken)
        if e and titel_passt(e):
            return e, f"{art} {wert}", ""
    return None, "", "Angaben passen nicht sicher zum Titel, mit --kennung angeben (geprüft: " + \
        ", ".join(w for _, w in versuche[:4]) + ")"


def dateiname_zu(e, endung=".pdf"):
    personen = e.get("creators") or [{}]
    art = [p for p in personen if p.get("creatorType") == personen[0].get("creatorType")]
    name = (personen[0].get("lastName") or personen[0].get("name") or "ohne Namen") + \
        (" u. a." if len(art) > 1 else "")
    jahr = (re.search(r"\d{4}", e.get("date") or "") or [""])[0]
    roh = " - ".join(t for t in (name, jahr, e["title"][:90].strip()) if t)
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]', " ", roh)).strip(" .") + endung


def sammlung_finden(pfade, name):
    """Pfad einer Sammlung, angegeben als ganzer Pfad oder als eindeutiger letzter Teil."""
    if name in pfade:
        return name
    treffer = [p for p in pfade if p.rsplit("/", 1)[-1].lower() == name.lower()]
    if len(treffer) == 1:
        return treffer[0]
    if treffer:
        sys.exit(f"Sammlung „{name}“ ist nicht eindeutig: {', '.join(treffer)}.")
    worte = [w for w in re.findall(r"\w+", name.lower()) if len(w) > 3]
    aehnlich = sorted(p for p in pfade if any(w in p.rsplit("/", 1)[-1].lower() for w in worte))
    sys.exit(f"Sammlung „{name}“ gibt es nicht." + (f" Ähnlich: {', '.join(aehnlich)}." if aehnlich else ""))


def pdfs_zusammenfuegen(quellen, ziel):
    """Fügt PDFs in der angegebenen Reihenfolge zusammen. Gibt None oder den Grund zurück."""
    soll = sum(seitenzahl(q) or 0 for q in quellen)
    for befehl in (["pdfunite", *map(str, quellen), str(ziel)],
                   ["qpdf", "--empty", "--pages", *map(str, quellen), "--", str(ziel)]):
        if shutil.which(befehl[0]):
            subprocess.run(befehl, capture_output=True)
            if ziel.exists() and soll and seitenzahl(ziel) == soll:
                return None
            ziel.unlink(missing_ok=True)
    return "Zusammenfügen gescheitert"


def _bestand(z):
    """Vorhandene Einträge nach DOI, ISBN und Titel, dazu Prüfsummen und Einträge mit Datei."""
    b = {"doi": {}, "isbn": {}, "titel": {}, "md5": {}, "mit_datei": set()}
    for i in z.alle("items"):
        d = i["data"]
        if d.get("deleted"):
            continue
        if d["itemType"] == "attachment":
            if d.get("md5"):
                b["md5"][d["md5"]] = d
            if d.get("parentItem") and d.get("contentType") in INHALTSTYP.values() and \
                    d.get("linkMode") in ("imported_file", "imported_url"):
                b["mit_datei"].add(d["parentItem"])
        elif d["itemType"] not in OHNE_EIGENEN_EINTRAG:
            _in_bestand(b, d)
    return b


def _titelschluessel(d):
    namen = d.get("creators") or [{}]
    return _glatt(d.get("title")), _glatt(namen[0].get("lastName") or namen[0].get("name"))


def _in_bestand(b, d):
    isbn, doi = kennungen(" ".join(str(d.get(f, "")) for f in ("DOI", "extra", "url")))
    # die ISBN eines Kapitels ist die des Sammelbands und sagt nichts über das Kapitel
    for k in (kennungen(d.get("ISBN"))[0] if d["itemType"] != "bookSection" else ()):
        b["isbn"].setdefault(k, d)
    for k in doi:
        b["doi"].setdefault(k, d)
    b["titel"].setdefault(_titelschluessel(d), d)


def _vorhanden(b, e):
    doi = kennungen(" ".join(str(e.get(f, "")) for f in ("DOI", "extra")))[1]
    isbn = kennungen(e.get("ISBN"))[0] if e["itemType"] != "bookSection" else ()
    alt = next((b["doi"][k] for k in doi if k in b["doi"]), None) or \
        next((b["isbn"][k] for k in isbn if k in b["isbn"]), None)
    if alt:
        return alt
    # nur der Titel stimmt: bei anderem Jahr ist es eher eine andere Auflage
    jahr = lambda d: int((re.search(r"\d{4}", d.get("date") or "") or ["0"])[0])
    alt = b["titel"].get(_titelschluessel(e))
    if alt and jahr(alt) and jahr(e) and abs(jahr(alt) - jahr(e)) > (e["itemType"] == "journalArticle"):
        print(f"  Hinweis: gleicher Titel mit Jahr {jahr(alt)} liegt schon in Zotero")
        return None
    return alt


def _umfang(byte):
    return f"{byte / 1e6:.1f} MB" if byte >= 1e6 else f"{byte / 1e3:.0f} KB"


def befehl_einlegen(z, plan, dateien, sammlung, zusammen, kennung, ohne_aufbereitung, behalten, schreiben):
    werkzeuge_pruefen("pdfinfo", "pdftotext", "pdfimages")
    for p in dateien:
        if not p.is_file():
            sys.exit(f"Datei nicht gefunden: {p}")
        if p.suffix.lower() != ".pdf" or not seitenzahl(p):
            sys.exit(f"Keine lesbare PDF: {p}")
    gruppen = [dateien] if zusammen else [[p] for p in dateien]
    if kennung and len(gruppen) > 1:
        sys.exit("--kennung gilt für einen Titel. Mehrere Dateien eines Titels mit --zusammen einlegen, "
                 "verschiedene Titel einzeln.")
    pfade = sammlungsbaum(z)
    ziel = sammlung_finden(pfade, sammlung or plan.get("eingang", "99 Eingang"))
    datenbanken = [K10PLUS] + [d for d in [plan.get("katalog", {}).get("datenbank")] if d]
    bestand = _bestand(z)
    if schreiben:
        z.anmelden()
    zaehler, weg = Counter(), []
    for gruppe in gruppen:
        print(gruppe[0].name + (f" und {len(gruppe) - 1} weitere" if len(gruppe) > 1 else ""))
        schon = next((bestand["md5"][m] for m in map(pruefsumme, gruppe) if m in bestand["md5"]), None)
        if schon:
            print("  liegt schon in Zotero, ausgelassen")
            zaehler["schon da"] += 1
            continue
        e, herkunft, hinweis = angaben_finden(gruppe, kennung, datenbanken)
        if not e:
            print(f"  AUSGELASSEN: {hinweis}")
            zaehler["ausgelassen"] += 1
            continue
        namen = ", ".join(p.get("lastName") or p.get("name", "") for p in e.get("creators", [])[:4])
        print(f"  {namen} {(e.get('date') or '')[:4]}: {e['title']}\n  {e['itemType']}, Angaben aus {herkunft}"
              + (f". {hinweis}" if hinweis else ""))
        alt = _vorhanden(bestand, e)
        if alt and alt["key"] in bestand["mit_datei"]:
            print(f"  Eintrag mit Datei schon vorhanden: {(alt.get('title') or '')[:70]}, ausgelassen")
            zaehler["schon da"] += 1
            continue
        with tempfile.TemporaryDirectory(prefix="zotero-ordnen-") as t:
            ordner = Path(t)
            datei, schritte = gruppe[0], []
            if len(gruppe) > 1:
                datei = ordner / "zusammen.pdf"
                fehler = pdfs_zusammenfuegen(gruppe, datei)
                if fehler:
                    print(f"  AUSGELASSEN: {fehler}")
                    zaehler["ausgelassen"] += 1
                    continue
                schritte.append(f"{len(gruppe)} Teile zusammengefügt" if schreiben else f"{len(gruppe)} Teile zusammenfügen")
            seiten, groesse = seitenzahl(datei), datei.stat().st_size
            ocr = not ohne_aufbereitung and bool(scan_ohne_text(datei))
            gross = not ohne_aufbereitung and groesse >= UNNOETIG_GROSS[0] * 1e6 and \
                groesse >= UNNOETIG_GROSS[1] * 1e3 * seiten
            if not schreiben:
                schritte += ["Text erkennen"] * ocr + ["verkleinern"] * gross
            else:
                if ocr and not shutil.which("ocrmypdf"):
                    schritte.append("OHNE Texterkennung, ocrmypdf fehlt")
                elif ocr:
                    ok, grund, _ = pdf_texterkennung(datei, ordner / "ocr.pdf")
                    datei = ordner / "ocr.pdf" if ok else datei
                    schritte.append("Text erkannt" if ok else f"keine Texterkennung ({grund})")
                if gross and shutil.which("gs"):
                    ok, grund = pdf_verkleinern(datei, ordner / "klein.pdf", 200)
                    datei = ordner / "klein.pdf" if ok else datei
                    schritte.append("verkleinert" if ok else f"nicht verkleinert ({grund})")
            neu_gross = datei.stat().st_size
            print(f"  {seiten} Seiten, {_umfang(groesse)}" + (f" -> {_umfang(neu_gross)}" if neu_gross != groesse else "")
                  + (", " + ", ".join(schritte) if schritte else ""))
            print("  " + ("hängt die Datei an den vorhandenen Eintrag ohne Datei" if alt else f"nach {ziel}"))
            if not schreiben:
                zaehler["einzulegen"] += 1
                continue
            if alt:
                eltern, neu = alt["key"], False
                if sammlung and pfade[ziel] not in alt.get("collections", []):
                    z.anfrage("PATCH", f"{BIB}/items/{eltern}", {"collections": [*alt.get("collections", []), pfade[ziel]]},
                              {"If-Unmodified-Since-Version": str(alt["version"])})
            else:
                antwort = z.anfrage("POST", f"{BIB}/items", [{**e, "collections": [pfade[ziel]], "tags": [], "relations": {}}])
                eltern, neu = antwort.get("success", {}).get("0"), True
                if not eltern:
                    print(f"  FEHLER beim Anlegen: {antwort.get('failed')}")
                    zaehler["Fehler"] += 1
                    continue
            name = dateiname_zu(e)
            antwort = z.anfrage("POST", f"{BIB}/items", [{
                "itemType": "attachment", "parentItem": eltern, "linkMode": "imported_file", "title": "PDF",
                "contentType": "application/pdf", "charset": "", "filename": name, "tags": [], "relations": {}, "note": ""}])
            key = antwort.get("success", {}).get("0")
            md5 = pruefsumme(datei)
            fehler = anhang_mit_datei(z, key, datei, md5, name) if key else str(antwort.get("failed"))
            if fehler:
                if key:
                    eintrag_loeschen(z, key, name)
                if neu:
                    eintrag_loeschen(z, eltern, name)
                print(f"  FEHLER beim Anhängen, nichts angelegt: {fehler}")
                zaehler["Fehler"] += 1
                continue
            eintrag = alt or {**e, "key": eltern}
            _in_bestand(bestand, eintrag)
            bestand["mit_datei"].add(eltern)
            bestand["md5"][md5] = eintrag
            print(f"  eingelegt als {name}")
            zaehler["eingelegt"] += 1
            weg += gruppe
    print("Zusammen: " + (", ".join(f"{n} {was}" for was, n in zaehler.items()) or "nichts"))
    if not schreiben:
        print("Probelauf, nichts geändert. Mit --schreiben einlegen.")
    elif weg and not behalten:
        geschafft = sum(1 for p in weg if shutil.which("gio") and
                        subprocess.run(["gio", "trash", str(p)]).returncode == 0)
        print(f"Im Papierkorb: {geschafft} von {len(weg)} eingelegten Dateien.")


def main():
    parser = argparse.ArgumentParser(prog="zotero-ordnen", description=__doc__.split("\n")[0])
    parser.add_argument("--plan", type=Path, default=PLAN, help=f"Plandatei (Standard: {PLAN})")
    unter = parser.add_subparsers(dest="befehl", required=True)
    s = unter.add_parser("sammlungen", help="fehlende Sammlungen aus dem Plan anlegen")
    s.add_argument("--schreiben", action="store_true")
    u = unter.add_parser("umsortieren", help="Einträge den neuen Sammlungen zuordnen")
    u.add_argument("--schreiben", action="store_true")
    u.add_argument("--ausfuehrlich", action="store_true", help="jede Änderung einzeln zeigen")
    a = unter.add_parser("aufraeumen", help="Sammlungen löschen, die nicht im Plan stehen")
    a.add_argument("--schreiben", action="store_true")
    e = unter.add_parser("eingang", help="Einträge ohne Sammlung nach „99 Eingang“ legen")
    e.add_argument("--schreiben", action="store_true")
    h = unter.add_parser("anhaengen", help="PDFs aus einem Ordner per ISBN oder DOI an vorhandene Einträge hängen")
    h.add_argument("--ordner", type=Path, default=Path.home() / "Downloads")
    h.add_argument("--schreiben", action="store_true")
    h.add_argument("--aufraeumen", action="store_true", help="angehängte Dateien danach in den Papierkorb")
    n = unter.add_parser("einlegen", help="PDFs mit Angaben zu DOI oder ISBN als neue Einträge einlegen")
    n.add_argument("datei", type=Path, nargs="+", help="PDF-Dateien, jede ein eigener Titel")
    n.add_argument("--sammlung", help="Zielsammlung, als Pfad oder eindeutiger letzter Teil (Standard: Eingang)")
    n.add_argument("--zusammen", action="store_true", help="alle Dateien in dieser Reihenfolge zu einem Titel zusammenfügen")
    n.add_argument("--kennung", help="DOI oder ISBN, wenn sie nicht in der Datei steht")
    n.add_argument("--ohne-aufbereitung", action="store_true", help="weder Texterkennung noch Verkleinern")
    n.add_argument("--behalten", action="store_true", help="eingelegte Dateien nicht in den Papierkorb legen")
    n.add_argument("--schreiben", action="store_true")
    i = unter.add_parser("importieren", help="Dateien nach der Einteilungstabelle als Anhänge importieren")
    i.add_argument("--tabelle", type=Path, default=TABELLE, help=f"Einteilung (Standard: {TABELLE})")
    i.add_argument("--schreiben", action="store_true")
    i.add_argument("--grenze", type=int, default=0, help="höchstens so viele Anhänge importieren")
    i.add_argument("--verkleinern-ab", type=int, default=0, metavar="MB",
                   help="PDFs ab dieser Größe vor dem Hochladen mit Ghostscript verkleinern")
    i.add_argument("--dpi", type=int, default=200, help="Bildauflösung beim Verkleinern (Standard 200)")
    i.add_argument("--hoechstens", type=int, default=0, metavar="MB",
                   help="Dateien über dieser Größe auslassen und auflisten")
    v = unter.add_parser("aufbereiten", help="Scans mit Texterkennung versehen und große PDFs verkleinern")
    v.add_argument("--ab", type=int, default=80, metavar="MB", help="verkleinern ab dieser Größe (Standard 80 MB)")
    v.add_argument("--je-seite", type=int, default=0, metavar="KB",
                   help="nur verkleinern, was im Schnitt mindestens so viel je Seite braucht")
    v.add_argument("--dpi", type=int, default=200, help="Bildauflösung beim Verkleinern (Standard 200)")
    v.add_argument("--ohne-texterkennung", action="store_true", help="nur verkleinern")
    v.add_argument("--probe", type=int, default=0, metavar="N", help="die ersten N nur zur Ansicht rechnen")
    v.add_argument("--nur", nargs="+", default=[], metavar="SCHLÜSSEL",
                   help="nur diese Anhänge oder Einträge, angegeben mit ihrem Schlüssel in Zotero")
    v.add_argument("--erneut", action="store_true", help="auch Dateien, die früher verworfen wurden")
    v.add_argument("--schreiben", action="store_true")
    k = unter.add_parser("katalog", help="Literaturliste gegen einen Bibliothekskatalog im K10plus prüfen")
    k.add_argument("--tabelle", type=Path, default=KANDIDATEN, help=f"Kandidaten (Standard: {KANDIDATEN})")
    k.add_argument("--ausgabe", type=Path, default=KATALOGSEITE, help=f"HTML-Seite (Standard: {KATALOGSEITE})")
    k.add_argument("--datenbank", help="SRU-Datenbank im K10plus, etwa opac-de-18 (sonst aus dem Plan)")
    k.add_argument("--link", help="Anfang der Links zu Katalogeinträgen, die PPN wird angehängt (sonst aus dem Plan)")
    g = unter.add_parser("abgleich", help="Ordner gegen die Bibliothek abgleichen, Dateien in Zotero löschen")
    g.add_argument("ordner", type=Path, nargs="*", help="Ordner, die samt Unterordnern geprüft werden")
    g.add_argument("--flach", type=Path, action="append", default=[], metavar="ORDNER",
                   help="Ordner, von dem nur die Dateien direkt darin geprüft werden (mehrfach möglich)")
    g.add_argument("--bericht", type=Path, default=ABGLEICH_BERICHT, help=f"Bericht (Standard: {ABGLEICH_BERICHT})")
    g.add_argument("--loeschen", action="store_true", help="Dateien löschen, die nachweislich in Zotero liegen")
    x = unter.add_parser("extra", help="Textstellen im Feld Extra nach einem Muster entfernen")
    x.add_argument("muster", help="regulärer Ausdruck nach Python, seine Treffer werden aus Extra entfernt")
    x.add_argument("--schreiben", action="store_true")
    args = parser.parse_args()
    if args.befehl == "abgleich":
        if not args.ordner and not args.flach:
            parser.error("abgleich braucht mindestens einen Ordner")
        befehl_abgleich(args.ordner, args.flach, args.loeschen, args.bericht)
        return
    plan = plan_laden(args.plan, args.plan != PLAN or args.befehl in ("sammlungen", "umsortieren", "aufraeumen"))
    z = Zotero()
    if args.befehl == "sammlungen":
        befehl_sammlungen(z, plan, args.schreiben)
    elif args.befehl == "umsortieren":
        befehl_umsortieren(z, plan, args.schreiben, args.ausfuehrlich)
    elif args.befehl == "aufraeumen":
        befehl_aufraeumen(z, plan, args.schreiben)
    elif args.befehl == "eingang":
        befehl_eingang(z, plan, args.schreiben)
    elif args.befehl == "anhaengen":
        befehl_anhaengen(z, args.ordner, args.schreiben, args.aufraeumen)
    elif args.befehl == "einlegen":
        befehl_einlegen(z, plan, args.datei, args.sammlung, args.zusammen, args.kennung,
                        args.ohne_aufbereitung, args.behalten, args.schreiben)
    elif args.befehl == "importieren":
        befehl_importieren(z, args.tabelle, args.schreiben, args.grenze, args.verkleinern_ab, args.dpi,
                           args.hoechstens)
    elif args.befehl == "aufbereiten":
        befehl_aufbereiten(z, args.ab, args.dpi, not args.ohne_texterkennung, args.probe, args.schreiben,
                           args.erneut, args.je_seite, args.nur)
    elif args.befehl == "extra":
        befehl_extra(z, args.muster, args.schreiben)
    elif args.befehl == "katalog":
        befehl_katalog(z, plan, args.tabelle, args.ausgabe, args.datenbank, args.link)


if __name__ == "__main__":
    main()
