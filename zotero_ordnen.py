#!/usr/bin/env python3
"""zotero-ordnen: Sammlungen einer Zotero-Bibliothek nach einem Plan anlegen,
Einträge umsortieren, alte Sammlungen entfernen und Dateien importieren.

Arbeitet über die lokale Schnittstelle von Zotero 10 (http://localhost:23119/api/).
Zotero muss laufen, und unter Einstellungen > Erweitert muss der Zugriff
anderer Anwendungen erlaubt sein. Ohne --schreiben zeigt jeder Befehl nur,
was er tun würde.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import time
from collections import Counter, defaultdict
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
ARBEIT = Path("/tmp/zotero-ordnen")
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


def plan_laden(datei):
    if not datei.exists():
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
    """Pfade der Einteilung sind relativ zu ~/Nextcloud/Wolkenstadt, außer ~/Downloads."""
    if datei.startswith("Downloads/"):
        return Path.home() / datei
    return Path.home() / "Nextcloud" / "Wolkenstadt" / datei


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


def datei_hochladen(z, key, pfad, md5):
    st = pfad.stat()
    antwort = z.anfrage("POST", f"{BIB}/items/{key}/file", kopf={"If-None-Match": "*"},
                        formular={"md5": md5, "filename": pfad.name, "filesize": st.st_size,
                                  "mtime": int(st.st_mtime * 1000)})
    if antwort.get("exists"):
        return
    url = antwort["url"]
    if url.startswith("/"):
        url = BASIS.rsplit("/api", 1)[0] + url
    with open(pfad, "rb") as f:
        inhalt = f.read()
    req = urllib.request.Request(url, data=inhalt, method="POST")
    req.add_header("Content-Type", antwort.get("contentType") or "application/octet-stream")
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            if r.status != 201:
                raise RuntimeError(f"unerwartete Antwort {r.status}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code}: {e.read().decode(errors='replace')}")
    z.anfrage("POST", f"{BIB}/items/{key}/file", kopf={"If-None-Match": "*"},
              formular={"upload": antwort["uploadKey"]})


def anhang_mit_datei(z, key, pfad, md5):
    """Lädt die Datei hoch, mit einem zweiten Versuch. Gibt None oder die Fehlermeldung zurück."""
    fehler = None
    for versuch in (1, 2):
        try:
            datei_hochladen(z, key, pfad, md5)
            return None
        except (RuntimeError, SystemExit, urllib.error.URLError, OSError) as e:
            fehler = str(e.code if isinstance(e, SystemExit) else e)
            if versuch == 1:
                time.sleep(3)
    return fehler


def eintrag_loeschen(z, key):
    version = z.anfrage("GET", f"{BIB}/items/{key}")["version"]
    z.anfrage("DELETE", f"{BIB}/items/{key}", kopf={"If-Unmodified-Since-Version": str(version)})


def befehl_importieren(z, tabelle, schreiben, grenze):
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

    fehlt, schon, offen = [], [], []
    print(f"Prüfe {sum(len(a['dateien']) for a in auftraege)} Dateien ...")
    for a in auftraege:
        weg = [p for p in a["dateien"] if not p.exists()]
        if weg:
            fehlt.extend(weg)
            continue
        if a["kennung"] in erledigt:
            schon.append(a)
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
        eintrag_loeschen(z, d["key"])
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
            endung = pfad.suffix.lower()
            eintrag = {"itemType": "attachment", "linkMode": "imported_file", "title": a["titel"],
                       "contentType": INHALTSTYP.get(endung, "application/octet-stream"), "charset": "",
                       "filename": a["name"], "collections": sorted(pfade[p] for p in a["ziele"]),
                       "tags": [], "relations": {}, "note": ""}
            antwort = z.anfrage("POST", f"{BIB}/items", [eintrag])
            if antwort.get("failed") or "0" not in antwort.get("success", {}):
                sys.exit(f"Anlegen fehlgeschlagen bei {a['kennung']}: {antwort.get('failed')}")
            key = antwort["success"]["0"]
            fehler = anhang_mit_datei(z, key, pfad, a["md5"])
            if fehler:
                eintrag_loeschen(z, key)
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
    i = unter.add_parser("importieren", help="Dateien nach der Einteilungstabelle als Anhänge importieren")
    i.add_argument("--tabelle", type=Path, default=TABELLE, help=f"Einteilung (Standard: {TABELLE})")
    i.add_argument("--schreiben", action="store_true")
    i.add_argument("--grenze", type=int, default=0, help="höchstens so viele Anhänge importieren")
    args = parser.parse_args()
    plan = plan_laden(args.plan)
    z = Zotero()
    if args.befehl == "sammlungen":
        befehl_sammlungen(z, plan, args.schreiben)
    elif args.befehl == "umsortieren":
        befehl_umsortieren(z, plan, args.schreiben, args.ausfuehrlich)
    elif args.befehl == "aufraeumen":
        befehl_aufraeumen(z, plan, args.schreiben)
    elif args.befehl == "importieren":
        befehl_importieren(z, args.tabelle, args.schreiben, args.grenze)


if __name__ == "__main__":
    main()
