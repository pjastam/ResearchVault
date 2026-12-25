#!/usr/bin/env python3
"""
selectie-gemist.py — het vangnet: hoog gescoord, maar zonder actie gebleven
==========================================================================
Zet eens per week op de selectielijst wat groen scoorde en daarna bleef liggen: niet in Zotero, niet
afgewezen, niet gelezen, niet eerder getoond. Een automatische ster telt niet als actie; daarom
vergelijkt dit script met Zotero zelf en niet met het label `added_to_zotero`.

    selectie-gemist.py          schrijf de levering, hooguit eens per zeven dagen
    selectie-gemist.py --tel    tel alleen; schrijft niets

De wachttijd loopt vanaf de dag dat de feedreader een item voor het eerst zag. Stdout: alleen een
JSON-statusobject met aantallen.
"""
import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import paden
import selectielijst
from feedreader_core import THRESHOLD_GREEN, THRESHOLD_YELLOW
from feedreader_identity import canonical_url, is_academic_feed
from freshrss_utils import freshrss_auth, freshrss_read_stream, load_freshrss_creds
from zotero_utils import get_zotero_titles, get_zotero_urls, in_zotero, make_sqlite_copy

ZOTERO_SQLITE = Path.home() / "Zotero" / "zotero.sqlite"
LEVERING      = "gemist"
RITME_DAGEN   = 7
MAX_OPEN      = selectielijst.IN_BEELD   # één portie per week; de rest vervalt vanzelf met het venster
VENSTER          = (14, 30)    # (wachttijd, hoe ver terug) in dagen
VENSTER_ACADEMIC = (90, 365)


def lees_log(pad: Path) -> list[dict]:
    regels = []
    with pad.open(encoding="utf-8") as f:
        for regel in f:
            try:
                regels.append(json.loads(regel))
            except json.JSONDecodeError:
                continue
    return regels


def academisch(regel: dict) -> bool:
    """Regels van vóór het veld `academic` worden herkend aan het adres van het artikel: een benadering."""
    return regel["academic"] if "academic" in regel else is_academic_feed(regel.get("url", ""))


def kandidaten(log: list[dict], nu: datetime, vorige: datetime | None, gelezen: set[str]) -> list[dict]:
    """Items die oud genoeg zijn en waar niets mee gedaan is, als items voor een levering."""
    # Een score is alleen te vergelijken binnen het model dat hem berekende.
    model = next((r["embedder"] for r in reversed(log) if r.get("embedder")), None)
    per_link: dict[str, set] = {}
    for r in log:
        if r.get("identity"):
            per_link.setdefault(canonical_url(r.get("url", "")), set()).add(r["identity"])
    # Na een lange pauze verder terugkijken, anders valt wat toen rijp werd tussen wal en schip.
    pauze = (nu - vorige).days + 1 if vorige else 0

    uit = {}
    for r in log:
        try:
            leeftijd = nu - datetime.fromisoformat(r["timestamp"])
            score = int(r["score"])
        except (KeyError, ValueError, TypeError):
            continue
        wacht, terug = VENSTER_ACADEMIC if academisch(r) else VENSTER
        if not model or r.get("embedder") != model:
            continue
        if not timedelta(days=wacht) <= leeftijd <= timedelta(days=max(terug, wacht + pauze)):
            continue
        link = canonical_url(r.get("url", ""))
        gedeeld = len(per_link.get(link, ())) > 1
        if r.get("skipped"):
            continue
        # Bij een gedeelde link is niet te zeggen welke aflevering gelezen is.
        if not gedeeld and (r.get("read_seen") or r.get("read_in_nnw") or link in gelezen):
            continue
        if THRESHOLD_YELLOW <= score < THRESHOLD_GREEN:
            continue   # "gemist" is groen; onder geel doet een item alleen mee voor de greep
        titel = r.get("title", "")
        item = selectielijst.maak_item(
            titel, r.get("url", ""), score, r.get("source_type") or "web", guid=r.get("identity", ""),
            gedeelde_link=gedeeld, titel_only=r.get("text_length", 0) <= len(titel),
            bron=r.get("feed_name"), academisch=academisch(r))
        if item:
            uit[item["id"]] = item
    return list(uit.values())


def vul_aan(items: list[dict], bestaand: list[dict], overslaan, keuzes: set[str]) -> list[dict]:
    """De hoogste groene items tot er MAX_OPEN op een keuze wachten, plus alles voor de greep."""
    def telt(i: dict) -> bool:
        return not overslaan(i) and not keuzes.intersection(i["sleutels"])
    wachtend = {i["id"] for i in bestaand if not i.get("greep") and telt(i)}
    groen = sorted((i for i in items if i["score"] >= THRESHOLD_GREEN and i["id"] not in wachtend and telt(i)),
                   key=lambda i: (i["titel_only"], -i["score"]))
    return groen[:max(0, MAX_OPEN - len(wachtend))] + [i for i in items if i["score"] < THRESHOLD_YELLOW]


def haal_gelezen() -> set[str] | None:
    """Gelezen links uit FreshRSS; leeg zonder FreshRSS, None als het niet vast te stellen is."""
    creds = load_freshrss_creds()
    if not all(creds.values()):
        return set()
    auth, _ = freshrss_auth(creds)
    if not auth:
        return None
    stroom = freshrss_read_stream(creds["url"], auth)
    return None if stroom.failed else {canonical_url(u) for u in stroom.items} - {""}


def vorige_levering(pad: Path) -> datetime | None:
    if not pad.exists():
        return None
    return datetime.fromisoformat(selectielijst.lees_levering(pad)[0]["tijdstip"])


def main() -> int:
    ap = argparse.ArgumentParser(description="Gemiste, hoog gescoorde items op de selectielijst zetten")
    ap.add_argument("--tel", action="store_true", help="alleen tellen; schrijft niets")
    args = ap.parse_args()

    nu = datetime.now(timezone.utc)
    pad = paden.SELECTIES / f"{LEVERING}.jsonl"
    vorige = vorige_levering(pad)
    if not args.tel and vorige and (nu.date() - vorige.date()).days < RITME_DAGEN:
        print(json.dumps({"status": "nog niet", "vorige": vorige.date().isoformat()}))
        return 0
    if not paden.SCORE_LOG.exists():
        print(json.dumps({"status": "geen logboek"}))
        return 0

    gelezen = haal_gelezen()
    if gelezen is None:
        print(json.dumps({"status": "error", "error": "leesstatus niet vast te stellen"}))
        return 1
    log = lees_log(paden.SCORE_LOG)
    kopie = make_sqlite_copy(ZOTERO_SQLITE)
    conn = sqlite3.connect(kopie)
    try:
        overslaan = selectielijst.bekende_items(log, get_zotero_urls(conn), get_zotero_titles(conn), in_zotero)
    finally:
        conn.close()
        os.unlink(kopie)

    # Ook wat al op de lijst stond en intussen gelezen is, hoort er niet meer op.
    gelezen_ids = gelezen | {r["identity"] for r in log if r.get("read_seen") and r.get("identity")}
    bekend = overslaan
    overslaan = lambda i: bekend(i) or bool(gelezen_ids.intersection(i["sleutels"]))  # noqa: E731

    items, keuzes = kandidaten(log, nu, vorige, gelezen), selectielijst.lees_keuzes()
    if args.tel:
        over = [i for i in items if not overslaan(i) and not keuzes.intersection(i["sleutels"])]
        groen = Counter("academisch" if i.get("academisch") else "gewoon"
                        for i in over if i["score"] >= THRESHOLD_GREEN)
        print(json.dumps({"status": "telling", "gemist": sum(groen.values()), "gewoon": groen["gewoon"],
                          "academisch": groen["academisch"],
                          "rood_voor_de_greep": sum(i["score"] < THRESHOLD_YELLOW for i in over)}))
        return 0
    bestaand = selectielijst.lees_levering(pad)[1] if vorige else []
    items = vul_aan(items, bestaand, overslaan, keuzes)
    n = selectielijst.schrijf_levering(
        LEVERING, {"soort": "gemist", "naam": "Missed, but scored high"}, items,
        groen=THRESHOLD_GREEN, geel=THRESHOLD_YELLOW, overslaan=overslaan, beoordeeld=keuzes)
    print(json.dumps({"status": "ok", "wacht_op_keuze": n}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
