#!/usr/bin/env python3
"""
zotero-toevoegen.py — zet gekozen items uit een levering in de Zotero-collectie `_inbox`
=======================================================================================
Aangeroepen door inbox-drain.py na een klik op de selectielijst. Titel en link komen uit het
leveringsbestand, nooit uit het verzoek. Staat een item al in Zotero, dan komt er geen tweede.
Ontbreken de auteurs en is er een DOI, dan komen ze van CrossRef: Zotero maakt de citeersleutel bij
het aanmaken en past hem daarna niet meer aan.

    zotero-toevoegen.py --levering ID --ids a,b,c

Stdout: alleen een JSON-statusobject met sleutels, geen titels.
"""
import argparse
import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import paden
from feedreader_identity import canonical_url
from selectielijst import lees_levering
from zotero_utils import make_sqlite_copy, zotero_items_per_veld

ZOTERO_SQLITE = Path.home() / "Zotero" / "zotero.sqlite"
OPZOEKTIJD    = 60   # seconden voor alle auteurs samen; inbox-drain.py breekt na 300 af


def itemtype(item: dict) -> str:
    if item["brontype"] == "youtube":
        return "videoRecording"
    if item["brontype"] == "podcast":
        return "podcast"
    return "journalArticle" if item.get("doi") or item.get("academisch") else "webpage"


def zotero_velden(item: dict, inbox: str, makers: list[dict] | None = None) -> dict:
    """De velden voor een nieuw item. Alleen wat bij het itemtype hoort: Zotero weigert de rest."""
    soort = itemtype(item)
    velden = {"itemType": soort, "title": item["titel"], "url": item["link"],
              "collections": [inbox], "tags": []}
    if item.get("samenvatting"):
        velden["abstractNote"] = item["samenvatting"]
    if item.get("datum") and soort != "podcast":
        velden["date"] = item["datum"]
    if soort == "journalArticle" and item.get("doi"):
        velden["DOI"] = item["doi"]
    if soort in ("journalArticle", "webpage") and item.get("auteurs"):
        velden["creators"] = [{"creatorType": "author", "name": a} for a in item["auteurs"]]
    elif soort == "journalArticle" and makers:
        velden["creators"] = makers
    return velden


def zonder_schema(url: str) -> str:
    return url.split("://", 1)[-1]


def zoek_bestaand(item: dict, per_url: dict, per_doi: dict) -> str | None:
    """Sleutel van een bestaand item: eerst op DOI, dan op link. Een gedeelde link telt niet."""
    if item.get("doi") and (key := per_doi.get(item["doi"].lower())):
        return key
    if item.get("gedeelde_link"):
        return None
    return per_url.get(zonder_schema(canonical_url(item["link"])))


def maak_aan(velden: dict, verzoek) -> str:
    """Maakt één item aan. Een antwoord 200 kan nog steeds een weigering per item bevatten."""
    antwoord = json.loads(verzoek("/items", method="POST", data=json.dumps([velden]).encode(),
                                  extra_headers={"Content-Type": "application/json"}))
    key = (antwoord.get("success") or {}).get("0") \
        or ((antwoord.get("successful") or {}).get("0") or {}).get("key")
    if not key:
        fout = (antwoord.get("failed") or {}).get("0") or {}
        raise RuntimeError(f"Zotero refused the item (code {fout.get('code', '?')})")
    return key


def crossref_makers(doi: str) -> list[dict]:
    spec = importlib.util.spec_from_file_location("enrich_inbox", paden.CODE / "enrich-inbox.py")
    enrich = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(enrich)
    return enrich.crossref_lookup(doi).get("creators", [])


def voeg_toe(items: list[dict], inbox: str, per_url: dict, per_doi: dict, verzoek,
             zoek_makers=crossref_makers) -> dict:
    uit = {}
    tot = time.monotonic() + OPZOEKTIJD
    for item in items:
        bestaand = zoek_bestaand(item, per_url, per_doi)
        if bestaand:
            uit[item["id"]] = {"key": bestaand, "nieuw": False}
            continue
        makers = None
        if item.get("doi") and not item.get("auteurs") and time.monotonic() < tot:
            try:
                makers = zoek_makers(item["doi"])
            except Exception as fout:   # zonder auteurs is beter dan niet: enrich-inbox.py probeert het later weer
                print(f"[zotero-toevoegen] {item['id']}: auteurs niet gevonden ({type(fout).__name__})", file=sys.stderr)
        try:
            uit[item["id"]] = {"key": maak_aan(zotero_velden(item, inbox, makers), verzoek), "nieuw": True}
        except Exception as fout:   # één geweigerd item mag de rest niet tegenhouden
            # De melding van Zotero kan de titel herhalen: die gaat naar het log, niet naar stdout.
            print(f"[zotero-toevoegen] {item['id']}: {fout}", file=sys.stderr)
            uit[item["id"]] = {"error": "Zotero did not accept the item; see the log"}
    return uit


def main() -> int:
    ap = argparse.ArgumentParser(description="Gekozen items uit een levering in _inbox zetten")
    ap.add_argument("--levering", required=True)
    ap.add_argument("--ids", required=True)
    args = ap.parse_args()

    ids = args.ids.split(",")
    _, items = lees_levering(paden.SELECTIES / f"{args.levering}.jsonl")
    gekozen = [i for i in items if i["id"] in ids]

    from zotero_api import inbox_collectie_sleutel, zotero_request
    inbox = inbox_collectie_sleutel()
    kopie = make_sqlite_copy(ZOTERO_SQLITE)
    conn = sqlite3.connect(kopie)
    try:
        per_url = {zonder_schema(canonical_url(u)): k
                   for u, k in zotero_items_per_veld(conn, "url") if u.startswith("http")}
        per_doi = {d.strip().lower(): k for d, k in zotero_items_per_veld(conn, "DOI") if d.strip()}
    finally:
        conn.close()
        os.unlink(kopie)
    print(json.dumps({"status": "ok", "items": voeg_toe(gekozen, inbox, per_url, per_doi, zotero_request)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
