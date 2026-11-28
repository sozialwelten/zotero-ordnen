#!/usr/bin/env python3
"""zotero-ordnen: Sammlungen einer Zotero-Bibliothek nach einem Plan anlegen,
Einträge umsortieren und alte Sammlungen entfernen.

Arbeitet über die lokale Schnittstelle von Zotero 10 (http://localhost:23119/api/).
Zotero muss laufen, und unter Einstellungen > Erweitert muss der Zugriff
anderer Anwendungen erlaubt sein. Ohne --schreiben zeigt jeder Befehl nur,
was er tun würde.
"""
import argparse
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

BASIS = "http://localhost:23119/api"
BIB = "users/0"
APP = "zotero-ordnen"
KONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "zotero-ordnen"
SCHLUESSEL = KONFIG / "schluessel"
PLAN = KONFIG / "plan.toml"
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

    def anfrage(self, methode, pfad, daten=None, kopf=None):
        body = json.dumps(daten).encode() if daten is not None else None
        req = urllib.request.Request(f"{BASIS}/{pfad}", data=body, method=methode)
        req.add_header("Content-Type", "application/json")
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
    args = parser.parse_args()
    plan = plan_laden(args.plan)
    z = Zotero()
    if args.befehl == "sammlungen":
        befehl_sammlungen(z, plan, args.schreiben)
    elif args.befehl == "umsortieren":
        befehl_umsortieren(z, plan, args.schreiben, args.ausfuehrlich)
    elif args.befehl == "aufraeumen":
        befehl_aufraeumen(z, plan, args.schreiben)


if __name__ == "__main__":
    main()
