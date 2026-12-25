#!/usr/bin/env python3
"""
selectielijst.py — leveringen en keuzes van de selectielijst op de reviewpagina
===============================================================================
Een leverancier (backfill-scout.py, selectie-gemist.py, later een zoekscript) schrijft één
leveringsbestand; de pagina toont elke levering als een eigen blok. Alleen wat de gebruiker
aanvinkt, komt in Zotero.

Leveringsbestand: `.claude/selecties/<id>.jsonl`. Eerste regel is de kop, daarna één item per regel.
Alleen de leverancier schrijft het; alleen `inbox-drain.py` schrijft keuzes. Een leverancier
verwijdert nooit een item: een pagina die nog openstaat, verwijst ernaar. Wat niet meer hoort te
verschijnen, krijgt `vervallen`.

Alleen de standaardbibliotheek: ook de server gebruikt dit, en die draait zonder numpy.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import random
import re
from datetime import datetime, timezone
from pathlib import Path

import paden
from feedreader_identity import canonical_url, item_identity, item_keys

IN_BEELD   = 25   # items per portie, zonder de greep
AANGEVINKT = 10   # hoogste groene items die vooraf aangevinkt staan
GREEP      = 5    # willekeurige laag gescoorde items per levering
MAX_IDS    = IN_BEELD + GREEP

LEVERING_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
ITEM_RE     = re.compile(r"[0-9a-f]{16}")
MERKEN      = ("vak", "breed")


# ── Leverancier ───────────────────────────────────────────────────────────────

def levering_id(soort: str, naam: str) -> str:
    """Vast id per bron, zodat een tweede run hetzelfde blok aanvult."""
    slug = re.sub(r"[^a-z0-9]+", "-", naam.lower()).strip("-")[:60] or "bron"
    # Twee namen kunnen op dezelfde slug uitkomen (andere tekens, afgekapt).
    return f"{soort}-{slug}-{hashlib.sha256(naam.encode()).hexdigest()[:6]}"


def maak_item(titel: str, link: str, score: int, brontype: str, *, guid: str = "",
              gedeelde_link: bool = False, titel_only: bool = False, **extra) -> dict | None:
    """Eén item voor een levering; None als het geen bruikbare weblink heeft.

    `extra`: datum, bron, doi, auteurs (lijst), samenvatting, academisch. Lege waarden vallen weg.
    """
    if not re.match(r"https?://", link or "", re.IGNORECASE):
        return None
    identiteit = item_identity(link, guid)
    return {
        "id": hashlib.sha256(identiteit.encode()).hexdigest()[:16],
        "sleutels": list(item_keys(link, guid, link_is_shared=gedeelde_link)),
        "titel": titel, "link": link, "gedeelde_link": gedeelde_link,
        "score": score, "brontype": brontype, "titel_only": titel_only,
        **{k: v for k, v in extra.items() if v},
    }


def schrijf_levering(lid: str, kop: dict, items: list[dict], *, groen: int, geel: int,
                     overslaan=lambda item: False, beoordeeld: set[str] = frozenset(),
                     map_: Path | None = None, kies=random.sample) -> int:
    """Schrijft of vult een levering aan. Geeft het aantal items dat nog op een keuze wacht.

    `overslaan(item)`: True voor wat niet (meer) op de lijst hoort, zoals een item dat intussen in
    Zotero staat. `beoordeeld`: sleutels waarover al gekozen is. Van de rode items gaat alleen een
    willekeurige greep mee; titel-only items doen daar niet aan mee.
    """
    if not LEVERING_RE.fullmatch(lid):
        raise ValueError("ongeldig leverings-id")
    pad = (map_ or paden.SELECTIES) / f"{lid}.jsonl"
    bestaand = {i["id"]: i for i in lees_levering(pad)[1]} if pad.exists() else {}
    for item in bestaand.values():
        item["vervallen"] = bool(overslaan(item))

    rood = []
    for item in items:
        if beoordeeld.intersection(item["sleutels"]) or overslaan(item):
            continue
        if item["score"] >= geel:
            bestaand[item["id"]] = {**item, "vervallen": False}
        elif not item["titel_only"] and item["id"] not in bestaand:
            rood.append(item)
    open_greep = sum(1 for i in bestaand.values() if i.get("greep") and not i["vervallen"]
                     and not beoordeeld.intersection(i["sleutels"]))
    rood = list({i["id"]: i for i in rood}.values())
    for item in kies(rood, min(len(rood), max(0, GREEP - open_greep))):
        bestaand[item["id"]] = {**item, "greep": True, "vervallen": False}

    kop = {**kop, "id": lid, "groen": groen, "geel": geel,
           "tijdstip": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    pad.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(pad.parent, 0o755)   # de server (mogelijk een ander account) moet kunnen lezen
    tmp = pad.with_name(pad.name + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                           for r in (kop, *bestaand.values())), encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(pad)
    return sum(1 for i in bestaand.values()
               if not i["vervallen"] and not beoordeeld.intersection(i["sleutels"]))


# ── Lezen ─────────────────────────────────────────────────────────────────────

def lees_levering(pad: Path) -> tuple[dict, list[dict]]:
    """`(kop, items)`. Werpt ValueError bij een onleesbaar bestand: stuk is niet hetzelfde als leeg."""
    try:
        regels = [json.loads(r) for r in pad.read_text(encoding="utf-8").splitlines() if r.strip()]
        kop, items = regels[0], regels[1:]
        kop["id"], kop["groen"], kop["geel"]
        for i in items:
            i["id"], i["sleutels"], i["titel"], i["link"], i["score"], i["brontype"], i["titel_only"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as fout:
        raise ValueError(f"levering onleesbaar ({type(fout).__name__})") from fout
    return kop, items


def lees_keuzes(pad: Path | None = None) -> set[str]:
    """Alle sleutels waarover al gekozen is, in welke levering dan ook."""
    try:
        regels = (pad or paden.SELECTIE_KEUZES).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return set()
    sleutels: set[str] = set()
    for regel in regels:
        try:
            sleutels.update(json.loads(regel)["sleutels"])
        except (ValueError, KeyError, TypeError):
            continue   # één afgekapte regel mag de rest niet onleesbaar maken
    return sleutels


def leg_keuze_vast(levering: str, item: dict, gekozen: bool, merk: str | None = None,
                   zotero_key: str | None = None, pad: Path | None = None) -> None:
    regel = {"levering": levering, "id": item["id"], "sleutels": item["sleutels"], "link": item["link"],
             "score": item["score"], "gekozen": gekozen, "merk": merk, "greep": bool(item.get("greep")),
             "titel_only": item["titel_only"], "zotero_key": zotero_key,
             "ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with (pad or paden.SELECTIE_KEUZES).open("a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(regel, ensure_ascii=False) + "\n")


# ── Pagina ────────────────────────────────────────────────────────────────────

def portie(kop: dict, items: list[dict], bekend: set[str]) -> dict:
    """Wat er nu van een levering in beeld komt.

    Volgorde: op score, dan wat alleen op titel gescoord is, onderaan de greep. `bekend` wordt
    aangevuld met wat hier verschijnt: een item in twee leveringen staat zo maar één keer in beeld.
    """
    open_ = []
    for item in items:
        if not item.get("vervallen") and not bekend.intersection(item["sleutels"]):
            bekend.update(item["sleutels"])
            open_.append(item)
    greep = [i for i in open_ if i.get("greep")][:GREEP]
    rest  = sorted((i for i in open_ if not i.get("greep")),
                   key=lambda i: (i["titel_only"], -i["score"]))
    beeld = rest[:IN_BEELD]
    vinkjes = [i["id"] for i in beeld if not i["titel_only"] and i["score"] >= kop["groen"]][:AANGEVINKT]
    return {"items": beeld + greep, "aangevinkt": vinkjes, "rest": len(rest) - len(beeld)}


def alle_porties(map_: Path | None = None, keuzes: Path | None = None) -> list[dict]:
    """Elke levering met iets te kiezen, de nieuwste eerst; een stuk bestand geeft een blok met `fout`."""
    bekend, stuk, heel = lees_keuzes(keuzes), [], []
    for pad in sorted((map_ or paden.SELECTIES).glob("*.jsonl")):
        if not LEVERING_RE.fullmatch(pad.stem):
            continue
        try:
            heel.append(lees_levering(pad))
        except ValueError as fout:
            stuk.append({"id": pad.stem, "fout": str(fout), "items": [], "aangevinkt": [], "rest": 0})
    blokken = []
    for kop, items in sorted(heel, key=lambda li: li[0].get("tijdstip", ""), reverse=True):
        p = portie(kop, items, bekend)
        if p["items"]:
            blokken.append({**kop, **p})
    return stuk + blokken


# ── Verzoek van de pagina ─────────────────────────────────────────────────────

def lees_verzoek(data) -> dict | None:
    """Toetst een keuze van de pagina op vorm; None als die niet klopt.

    De server en de verwerker roepen dit allebei aan: de wachtrij is een vertrouwensgrens.
    """
    if not isinstance(data, dict):
        return None
    lid, getoond, gekozen = data.get("levering"), data.get("getoond"), data.get("gekozen")
    merk = data.get("merk") or {}
    if not isinstance(lid, str) or not LEVERING_RE.fullmatch(lid):
        return None
    if not isinstance(getoond, list) or not isinstance(gekozen, list) or not isinstance(merk, dict):
        return None
    if not 0 < len(getoond) <= MAX_IDS or len(gekozen) > MAX_IDS or len(merk) > MAX_IDS:
        return None
    if not all(isinstance(i, str) and ITEM_RE.fullmatch(i) for i in getoond + gekozen):
        return None
    if not set(gekozen) <= set(getoond) or not set(merk) <= set(getoond):
        return None
    if any(m not in MERKEN for m in merk.values()):
        return None
    return {"levering": lid, "getoond": list(dict.fromkeys(getoond)),
            "gekozen": list(dict.fromkeys(gekozen)), "merk": merk}


def bekende_items(log: list[dict], zotero_urls: set[str], zotero_titels: set[str], in_zotero):
    """Geeft een functie `overslaan(item)`: staat het in Zotero, of is het eerder afgewezen?"""
    afgewezen: set[str] = set()
    for r in log:
        if r.get("skipped"):
            # Alleen de identiteit: het adres kan bij de hele show horen.
            afgewezen.add(r.get("identity") or canonical_url(r.get("url", "")))
    afgewezen.discard("")

    def overslaan(item: dict) -> bool:
        if afgewezen.intersection(item["sleutels"]):
            return True
        # Een gedeelde link zegt niets over deze aflevering; de titel wel.
        url = "" if item.get("gedeelde_link") else item["link"]
        return in_zotero({"url": url, "title": item["titel"]}, zotero_urls, zotero_titels)
    return overslaan
