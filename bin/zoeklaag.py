#!/usr/bin/env python3
"""
zoeklaag.py — zoeken over de hele Zotero-bibliotheek en de wiki, volledig lokaal
================================================================================
    zoeklaag.py bijwerken [--limiet N]      index bouwen of bijwerken
    zoeklaag.py omzetten [--limiet N]       pdf's opnieuw lezen waarvan de lijst een andere tekst vraagt
    zoeklaag.py zoek [--vraag BESTAND]      vraag uit een bestand, anders van de invoer
    zoeklaag.py lever --vragen B --uit B    fragmenten voor de schrijfpijplijn, zonder vertrouwelijke bronnen

Wie zijn vraag typt, krijgt een lokale vertaling (Nederlands <-> Engels) om na te kijken en zoekt in beide
talen: het model trekt bronnen in de taal van de vraag voor. Een vraag uit een bestand wordt niet vertaald.
Een term tussen dubbele aanhalingstekens moet letterlijk in het stuk staan: wat betekent "NZa"?
Met auteur:Jansen of auteur:"De Vries" zoekt de vraag alleen in bibliotheekitems van die auteur.

Vijf lagen, elk met een eigen lijst:
    bibliotheek   Zotero-items, volledige tekst in stukken (index van zotero-mcp)
    los           bijlagen zonder bovenliggend item; zotero-mcp slaat die over
    wiki          goedgekeurde pagina's bovenin vault/wiki/, bij elke vraag vers gelezen
    onderwerp     goedgekeurde pagina's in vault/wiki/onderwerpen/, idem
    notitie       gepromote notities in vault/raw/notes/, idem

Privacy: het scherm toont alleen aantallen, sleutels, scores en stuknummers. Titels en tekst staan
in vault/.zoeklaag/: de index, het logboek en uitslag.html (de leesbare uitslag voor de gebruiker).

De index staat los van die van de intake-scoring (~/.config/zotero-mcp). zotero-mcp valt op die index
terug als zijn instellingen ontbreken, en wist hem bij een ander model; daarom maakt en controleert dit
script de instellingen zelf voordat het zotero-mcp iets laat openen.

Draait op de Python van zotero-mcp (paden.PYTHON) en vraagt Ollama met het model hieronder.
"""

import argparse
import contextlib
import fcntl
import hashlib
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
import urllib.request
from itertools import zip_longest
from pathlib import Path

import paden
import wiki_backend

MAP          = paden.VAULT / ".zoeklaag"
MODEL        = "bge-m3"
VERTALER     = "qwen3.5:9b"
# Adres vast: anders kan OLLAMA_BASE_URL de tekst naar een andere machine sturen.
OLLAMA       = "http://localhost:11434"
STUK         = 1500        # tekens per stuk; ook de maat van zotero-mcp
OVERLAP      = 200
GEEN_GRENS   = 1_000_000   # zotero-mcp kent geen "onbeperkt": 0 valt terug op zijn standaard
LOS          = "losse_bijlagen"
OORDELEN     = "leesvolgorde.json"   # in MAP: {sleutel van de bijlage: "zotero" of een ander oordeel}
VIA_LIJST    = "zotero-lijst"        # herkomst van tekst die om die lijst uit Zotero komt
OP_BETEKENIS = 10          # treffers per laag waarvan het model de getoonde zinnen kiest; kost rekentijd
# shortcut: rust op tien vragen (28 dec 2026): zonder antwoord 0,51 en 0,65, afkorting met antwoord 0,52. Alleen een
# waarschuwing, geen filter; bijstellen als hij in het gebruik te vaak of te weinig verschijnt.
ZWAK         = 0.55
MAX_VIA_LIJST = 5          # bronnen in het blokje "via een literatuurlijst"
PER_AANROEP  = 64
OVERGESLAGEN = {"index.md", "log.md"}   # boekhouding van de wiki-motor


class Weigering(Exception):
    """Reden om te stoppen; de tekst is veilig om te tonen."""


# ── Instellingen: het slot op de index van de intake ─────────────────────────

def gewenst() -> dict:
    return {
        "persist_directory": str(MAP / "chroma_db"),
        "embedding_model": "ollama",
        "embedding_config": {"model_name": MODEL, "base_url": OLLAMA},
        "chunking": {"enabled": True, "chunk_size": STUK, "overlap": OVERLAP, "max_chunks_per_item": GEEN_GRENS},
        "extraction": {"pdf_max_pages": GEEN_GRENS},
    }


def instellingen() -> Path:
    """Pad van het instellingenbestand; maakt het aan, en weigert als een bestaand bestand afwijkt."""
    pad = MAP / "config.json"
    MAP.mkdir(mode=0o700, exist_ok=True)
    if not pad.exists():
        pad.write_text(json.dumps({"semantic_search": {**gewenst(), "update_config": {"auto_update": False}}}, indent=1),
                       encoding="utf-8")
    try:
        nu = json.loads(pad.read_text(encoding="utf-8"))["semantic_search"]
        anders = [k for k, v in gewenst().items() if nu.get(k) != v]
        # Deze horen er niet in: een andere verzameling, of een deel van de bibliotheek.
        anders += [k for k in ("collection_name", "collection_keys") if k in nu]
        # Herrangschikking kan zoekvraag en fragmenten naar een dienst buiten deze machine sturen.
        anders += ["reranker"] if (nu.get("reranker") or {}).get("enabled") else []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Weigering("instellingenbestand onleesbaar; niets geopend") from None
    if anders:
        raise Weigering(f"instellingen wijken af ({', '.join(anders)}); niets geopend")
    return pad


def open_index(verzameling: str = "zotero_library"):
    from zotero_mcp.chroma_client import ChromaClient
    g = gewenst()
    return ChromaClient(collection_name=verzameling, persist_directory=g["persist_directory"],
                        embedding_model=g["embedding_model"], embedding_config=dict(g["embedding_config"]))


@contextlib.contextmanager
def alles_naar_logboek():
    """Leidt ook uitvoer van bibliotheken om (titels, bestandsnamen); geeft het echte scherm terug."""
    sys.stdout.flush()
    sys.stderr.flush()
    oud = os.dup(1), os.dup(2)
    log = os.open(MAP / "logboek.txt", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    scherm = os.fdopen(os.dup(oud[0]), "w", encoding="utf-8")
    try:
        os.dup2(log, 1)
        os.dup2(log, 2)
        yield lambda *a: print(*a, file=scherm, flush=True)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(oud[0], 1)
        os.dup2(oud[1], 2)
        for fd in (*oud, log):
            os.close(fd)
        scherm.close()


# ── Bijwerken ────────────────────────────────────────────────────────────────

LOSSE_BIJLAGEN = """
SELECT i.key AS sleutel, ia.path AS pad, ia.contentType AS soort
FROM itemAttachments ia
JOIN items i ON i.itemID = ia.itemID
WHERE ia.parentItemID IS NULL AND ia.path IS NOT NULL
  AND ia.itemID NOT IN (SELECT itemID FROM deletedItems)
ORDER BY i.itemID
"""


def lees_bijlage(pad: Path, soort: str | None) -> str:
    from zotero_mcp.extract import categorize_attachment, extract_file
    # extract_file leest elk onbekend bestand als platte tekst, ook een plaatje of Word-bestand.
    doc = extract_file(pad, soort) if categorize_attachment(pad, soort) else None
    return doc.text if doc else ""


def liever_zotero() -> set[str]:
    """Bijlagen waarvan Zotero's tekst beter doorloopt dan die van zotero-mcp, zoals een pdf in kolommen."""
    try:
        oordelen = json.loads((MAP / OORDELEN).read_text(encoding="utf-8"))
        return {sleutel for sleutel, oordeel in oordelen.items() if oordeel == "zotero"}
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, AttributeError):
        raise Weigering(f"{OORDELEN} is onleesbaar; niets bijgewerkt") from None


@contextlib.contextmanager
def tekst_volgens_lijst(klasse, lijst: set[str]):
    """Laat zotero-mcp voor de bijlagen op de lijst Zotero's eigen tekst nemen; al het andere leest het zelf."""
    if not lijst:
        yield
        return
    # shortcut: grijpt in op een intern onderdeel van zotero-mcp (0.15.2); verandert dat, dan meldt `omzetten` 0 omgezet.
    eigen = klasse._extract_fulltext_for_item

    def lees(zelf, item_id, item_key=None):
        gekozen = zelf._resolve_extraction_target(item_id)
        tekst = zelf._read_zotero_ft_cache(gekozen[1]) if gekozen and gekozen[1] in lijst else None
        return (tekst, VIA_LIJST) if tekst and tekst.strip() else eigen(zelf, item_id, item_key)

    klasse._extract_fulltext_for_item = lees
    try:
        yield
    finally:
        klasse._extract_fulltext_for_item = eigen


def om_te_zetten(index, los, lijst: set[str]) -> tuple[list[tuple[str, str]], int]:
    """(laag, sleutel) van elke bron waarvan de herkomst niet bij de lijst past, en hoeveel er al via de lijst gelezen zijn."""
    nodig, klaar = [], 0
    for laag, verzameling, veld in (("bibliotheek", index, "fulltext_source"), ("los", los, "tekstbron")):
        for m in verzameling.collection.get(where={"chunk_index": 0}, include=["metadatas"])["metadatas"]:
            sleutel = m["parent_item_key"]
            via = m.get(veld) == VIA_LIJST
            klaar += via
            if laag == "bibliotheek" and not via and m.get(veld) != "pdf":
                continue
            bijlagen = (m.get("attachment_keys") or "").split(",") if laag == "bibliotheek" else [sleutel]
            if via == lijst.isdisjoint(bijlagen):
                nodig.append((laag, sleutel))
    return sorted(nodig), klaar


def vraag_opnieuw(index, sleutel: str) -> None:
    """Laat zotero-mcp dit item opnieuw lezen. De oude stukken blijven vindbaar tot de nieuwe er staan."""
    ids = index.collection.get(where={"parent_item_key": sleutel}, include=[])["ids"]
    # Zotero's tekst heeft geen bladzijden; zonder dit houdt een vervangen stuk het nummer van het oude.
    index.collection.update(ids=ids, metadatas=[{"page": None, "section": None} for _ in ids])
    # Een andere stand van de bijlagen is voor zotero-mcp de reden om opnieuw te lezen; daarna staat de echte er weer.
    index.collection.update(ids=[f"{sleutel}#0"], metadatas=[{"attachment_keys": "opnieuw lezen"}])


def werk_los_bij(lezer, index, splits, limiet=None, lijst=frozenset(), opnieuw=frozenset()) -> dict:
    """Losse bijlagen gelijktrekken met Zotero: nieuw en gewijzigd erin, verdwenen eruit."""
    telling = {"gevonden": 0, "bijgewerkt": 0, "ongewijzigd": 0, "zonder tekst": 0, "verwijderd": 0, "fouten": 0}
    rijen = lezer._get_connection().execute(LOSSE_BIJLAGEN).fetchall()
    telling["gevonden"] = len(rijen)
    bekend = {m["parent_item_key"]: m["vingerafdruk"]
              for m in index.collection.get(where={"chunk_index": 0}, include=["metadatas"])["metadatas"]}
    weg = set(bekend) - {r["sleutel"] for r in rijen}
    if bekend and len(weg) > max(50, len(bekend) // 2):
        raise Weigering(f"{len(weg)} van {len(bekend)} losse bijlagen lijken verdwenen; niets verwijderd")
    for sleutel in weg:
        index.collection.delete(where={"parent_item_key": sleutel})
    telling["verwijderd"] = len(weg)

    for rij in rijen[:limiet]:
        sleutel = rij["sleutel"]
        try:
            pad = lezer._resolve_attachment_path(sleutel, rij["pad"])
            if pad is None or not pad.is_file():
                telling["zonder tekst"] += 1
                continue
            stand = pad.stat()
            vingerafdruk = f"{stand.st_size}-{stand.st_mtime_ns}"
            if bekend.get(sleutel) == vingerafdruk and sleutel not in opnieuw:
                telling["ongewijzigd"] += 1
                continue
            tekst = (lezer._read_zotero_ft_cache(sleutel) or "") if sleutel in lijst else ""
            herkomst = VIA_LIJST if tekst.strip() else "gewoon"
            if herkomst != VIA_LIJST:
                tekst = lees_bijlage(pad, rij["soort"]) or lezer._read_zotero_ft_cache(sleutel) or ""
            if not tekst.strip():
                telling["zonder tekst"] += 1
                continue
            stukken = [s[0] for s in splits(f"{pad.stem}\n\n{tekst}", STUK, OVERLAP, GEEN_GRENS)]
            basis = {"parent_item_key": sleutel, "title": pad.name, "vingerafdruk": vingerafdruk,
                     "tekstbron": herkomst}
            # Stuk 0 draagt het bewijs dat de bijlage af is, dus dat gaat als laatste.
            for begin in reversed(range(0, len(stukken), PER_AANROEP)):
                deel = stukken[begin:begin + PER_AANROEP]
                index.upsert_documents(deel, [{**basis, "chunk_index": begin + i} for i in range(len(deel))],
                                       [f"{sleutel}#{begin + i}" for i in range(len(deel))])
            index.prune_item_chunks(sleutel, len(stukken))
            telling["bijgewerkt"] += 1
        except Exception as fout:   # een slechte bijlage houdt de rest niet tegen; morgen weer
            print(f"FOUT {sleutel}: {type(fout).__name__}: {fout}")   # logboek
            telling["fouten"] += 1
    return telling


def bijwerken(toon, limiet=None, opnieuw=frozenset()) -> int:
    config = str(instellingen())
    lijst = liever_zotero()
    from zotero_mcp.cli import setup_zotero_environment
    from zotero_mcp.local_db import LocalZoteroReader
    from zotero_mcp.semantic_search import create_semantic_search, split_into_passages
    from zotero_mcp.utils import is_local_mode

    setup_zotero_environment()
    if not is_local_mode():
        raise Weigering("zotero-mcp staat niet op lokaal (ZOTERO_LOCAL); niets geopend")
    with tekst_volgens_lijst(LocalZoteroReader, lijst):
        uit = create_semantic_search(config).update_database(extract_fulltext=True, limit=limiet)
    toon("bibliotheek: " + ", ".join(f"{naam} {uit.get(veld, 0)}" for naam, veld in (
        ("bekeken", "total_items"), ("nieuw", "added_items"), ("bijgewerkt", "updated_items"),
        ("overgeslagen", "skipped_items"), ("verwijderd", "deleted_items"), ("fouten", "errors"))))
    mis = bool(uit.get("error") or uit.get("errors"))
    if uit.get("error"):
        toon("  MISLUKT: zie het logboek in vault/.zoeklaag/")
    for veld in ("skipped_reason", "deletion_skipped_reason"):   # vaste codes, geen tekst uit bronnen
        if uit.get(veld):
            toon(f"  LET OP: {veld} = {uit[veld]}")
            mis = True

    lezer = LocalZoteroReader()
    try:
        los = werk_los_bij(lezer, open_index(LOS), split_into_passages, limiet, lijst, opnieuw)
    finally:
        lezer.close()
    toon("los: " + ", ".join(f"{k} {v}" for k, v in los.items()))
    return 1 if mis or los["fouten"] else 0


def omzetten(toon, limiet=None) -> int:
    """Maakt de index gelijk aan de lijst, in beide richtingen: een sleutel van de lijst halen draait haar omzetting terug."""
    instellingen()
    lijst = liever_zotero()
    index, los = open_index(), open_index(LOS)
    nodig, klaar = om_te_zetten(index, los, lijst)
    ronde = nodig[:limiet]
    toon(f"op de lijst {len(lijst)}, al via de lijst gelezen {klaar}, om te zetten {len(nodig)}, in deze ronde {len(ronde)}")
    if not ronde:
        return 0
    for laag, sleutel in ronde:
        if laag == "bibliotheek":
            vraag_opnieuw(index, sleutel)
    code = bijwerken(toon, opnieuw={s for laag, s in ronde if laag == "los"})
    rest = set(om_te_zetten(open_index(), open_index(LOS), lijst)[0])
    mislukt = [s for bron in ronde if bron in rest for s in bron[1:]]
    toon(f"omgezet {len(ronde) - len(mislukt)} van {len(ronde)}" + (f"; niet gelukt: {', '.join(mislukt)}" if mislukt else ""))
    return 1 if code or mislukt else 0


# ── Zoeken ───────────────────────────────────────────────────────────────────

# Alleen woorden die in de andere taal niet voorkomen; dus geen "is", "in", "of", "was" of "over".
TAALWOORDEN = {
    "nl": set("de het een en van voor op te dat die wat welke hoe waarom wie wanneer zijn wordt worden niet ook bij naar uit door met "
              "aan er kan moet tussen zorg".split()),
    "en": set("the a an and to for on that which what how why who when are be does do did not also with by from at it can should "
              "between their this these has have".split())}


def taal(vraag: str) -> str | None:
    """'nl' of 'en', op gewone woorden; None als dat gelijk opgaat."""
    woorden = re.findall(r"\w+", vraag.lower())
    nl, en = (sum(w in TAALWOORDEN[t] for w in woorden) for t in ("nl", "en"))
    return None if nl == en else "nl" if nl > en else "en"


def vaktermen() -> list[tuple[str, str]]:
    """(Nederlands, Engels) per begrip uit de eigen lijst; het model vertaalt deze anders soms te letterlijk."""
    pad = paden.VAKTERMEN_FILE
    try:
        paren = []
        for n, rij in enumerate(tomllib.loads(pad.read_text(encoding="utf-8")).get("equivalent", []), 1):
            namen, engels = [rij.get("canoniek"), *rij.get("ook", [])], rij.get("en")
            if not (isinstance(engels, list) and engels and all(isinstance(t, str) and t.strip() for t in namen + engels[:1])):
                raise Weigering(f"begrip {n} in .claude/{pad.name} mist een naam of een vertaling")
            # Kleine beginletter, want de namen staan midden in een opdracht; een afkorting blijft staan.
            paren.append((", ".join(t[0].lower() + t[1:] if t[1:2].islower() else t for t in namen), engels[0]))
    except FileNotFoundError:
        raise Weigering(f"geen lijst met vaktermen; kopieer vaktermen.example.toml naar .claude/{pad.name} en zet er je eigen termen in") from None
    except (OSError, ValueError, TypeError, AttributeError) as fout:
        regel = re.search(r"at line \d+", str(fout)) if isinstance(fout, tomllib.TOMLDecodeError) else None
        raise Weigering(f".claude/{pad.name} is niet te lezen" + (f" (regel {regel[0].split()[-1]})" if regel else "")) from None
    if not paren:
        raise Weigering(f".claude/{pad.name} bevat geen begrippen")
    return paren


def vertaal(vraag: str) -> str:
    """De vraag in de andere taal, op een regel."""
    # De richting staat vast: moet het model haar raden, dan geeft het een Engelse vraag onvertaald terug (31 dec 2026).
    bron, paren = taal(vraag), vaktermen()
    richting = {"nl": "van het Nederlands naar het Engels", "en": "van het Engels naar het Nederlands",
                None: "van het Nederlands naar het Engels, of van het Engels naar het Nederlands"}[bron]
    if bron == "en":
        paren = [(engels, nederlands) for nederlands, engels in paren]
    termen = "\n".join(" = ".join(p) for p in paren)
    opdracht = (f"Vertaal de vraag hieronder {richting}. "
                "Laat namen, afkortingen en aanhalingstekens staan. Beantwoord de vraag niet en geef alleen de vertaling.\n\n"
                f"Gebruik voor deze vaktermen altijd deze vertaling:\n{termen}\n\nVraag: {vraag}")
    data = json.dumps({"model": VERTALER, "prompt": opdracht, "stream": False, "think": False,
                       "options": {"temperature": 0}}).encode()
    verzoek = urllib.request.Request(f"{OLLAMA}/api/generate", data, {"Content-Type": "application/json"})
    # Zonder proxy: een proxy uit de omgeving zou de vraag van deze machine sturen.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(verzoek, timeout=120) as r:
        return " ".join(json.load(r)["response"].split())


def vraag_na(voorstel: str) -> str:
    """Toont de vertaling op een regel die de gebruiker kan aanpassen of leegmaken."""
    # De regelbewerker van zsh: readline van deze Python (libedit) kan geen ingevulde regel tonen.
    r = subprocess.run(["/bin/zsh", "-f", "-c", 'vared -p "$PROMPTREGEL" VOORSTEL && print -r -- "$VOORSTEL"'],
                       env={**os.environ, "VOORSTEL": voorstel,
                            "PROMPTREGEL": "Vertaling (pas aan of maak leeg), dan Enter: "},
                       stdout=subprocess.PIPE, encoding="utf-8")
    return r.stdout.strip()


AUTEUR = re.compile(r'\b(?:auteur|author):\s*(?:["“”„]([^"“”„]+)["“”]|([^\s"“”„?,;]+))', re.I)


def zonder_auteur(vraag: str) -> tuple[str, tuple[str, ...]]:
    """De vraag zelf, en de auteurs die erin genoemd zijn (kleine letters: hoofdletters tellen niet)."""
    auteurs = tuple((a or b).strip().lower() for a, b in AUTEUR.findall(vraag))
    return " ".join(AUTEUR.sub(" ", vraag).split()), auteurs


def in_beide_talen(vraag: str) -> list[str]:
    print("vertalen ...", flush=True)
    try:
        voorstel = vertaal(zonder_auteur(vraag)[0])
    except Weigering:   # een lijst die ontbreekt of fout is, geeft ongemerkt slechtere vertalingen
        raise
    except Exception as fout:   # zoeken gaat door zonder vertaling
        print(f"vertalen mislukt ({type(fout).__name__}); typ de vertaling zelf of laat de regel leeg")
        voorstel = ""
    ander = vraag_na(voorstel)
    return [vraag, ander] if ander and ander != vraag else [vraag]


def om_en_om(lijsten: list[list[dict]], aantal: int) -> list[dict]:
    """Voegt samen op plek, niet op score: scores van twee talen zijn niet vergelijkbaar."""
    uit, gezien = [], set()
    for t in (t for rij in zip_longest(*lijsten) for t in rij if t):
        if not gezien & {t["sleutel"], t["tekst"]}:
            uit.append(t)
            gezien |= {t["sleutel"], t["tekst"]}
    return uit[:aantal]


# Kenmerken van een literatuurlijst, met per kenmerk een plafond en een gewicht (per 1.000 tekens geteld).
LIJSTKENMERKEN = (
    (re.compile(r"\b(?:19[5-9]\d|20[0-3]\d)[a-z]?\b"), 8, 1),                                        # jaartal
    (re.compile(r"\b[A-ZÀ-Þ][\w'’\-]+,? (?:[A-Z]\.?[ \-]?){1,3}(?=[,;.&(]| and | en |$)"), 10, .7),   # naam met initialen
    (re.compile(r"\b\d+ ?\(\d+[^)]{0,6}\) ?[:,]|\b\d+ ?: ?e?\d+ ?[-–]|\bpp?\. ?\d+|\b\d{2,4}[-–]\d{2,4}\b"), 8, 1),  # bladzijden
    (re.compile(r"doi|https?://|10\.\d{4}/", re.I), 6, .5),
)


def is_literatuurlijst(stuk: str) -> bool:
    """shortcut: vuistregel, geteld op 28 dec 2026: herkent 65%, 2,3% ten onrechte. Daarom apart tonen, nooit weglaten."""
    per_duizend = 1000 / max(len(stuk), 300)
    return sum(min(len(k.findall(stuk)) * per_duizend, plafond) * gewicht
               for k, plafond, gewicht in LIJSTKENMERKEN) >= 10


def beste_per_bron(rijen, aantal: int) -> list[dict]:
    """Per bron alleen het beste stuk; de rijen (id, afstand, metadata, tekst) staan al op volgorde van afstand."""
    uit, gezien = {}, set()
    for id_, afstand, meta, doc in rijen:
        sleutel, _, stuk = id_.partition("#")
        if sleutel not in uit and doc not in gezien:   # hetzelfde bestand kan twee keer in Zotero staan
            gezien.add(doc)
            # Ollama geeft vectoren met lengte 1 en Chroma de gekwadrateerde afstand: 1 - d/2 is dan de cosinus.
            uit[sleutel] = {"sleutel": sleutel, "score": 1 - afstand / 2, "stuk": int(stuk or 0),
                            "titel": (meta or {}).get("title") or sleutel, "auteurs": (meta or {}).get("creators") or "", "tekst": doc or "",
                            "link": f"zotero://select/library/items/{sleutel}"}
    return list(uit.values())[:aantal]


def exacte_termen(vraag: str) -> tuple[str, ...]:
    """Wat tussen dubbele aanhalingstekens staat, recht of gekruld."""
    return tuple(t.strip() for t in re.findall(r'["“”„]([^"“”„]+)["“”]', vraag) if t.strip())


def bevat_alle(termen):
    """Toets of een tekst alle termen als heel woord bevat; hoofdletters tellen alleen als de term ze heeft."""
    patronen = [re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, t.split())) + r"(?!\w)", re.I if t.islower() else 0)
                for t in termen]
    return lambda tekst: all(p.search(tekst or "") for p in patronen)


def stukken_met(termen, verzameling: str, auteurs=()) -> list[str]:
    """Nummers van de stukken met alle termen, van alle auteurs; rechtstreeks gelezen, want de woordindex van Chroma
    is niet betrouwbaar."""
    # Voorselectie in SQLite zelf, veel sneller; alleen bij hoofdletters, want instr let daarop. Leeg past altijd.
    eerst = next((t.split()[0] for t in termen if not t.islower()), "")
    with contextlib.closing(sqlite3.connect(f"{(MAP / 'chroma_db' / 'chroma.sqlite3').as_uri()}?mode=ro", uri=True)) as con:
        con.create_function("bevat", 1, bevat_alle(termen))
        con.create_function("van", 1, bevat_alle(auteurs))
        van = ("AND EXISTS (SELECT 1 FROM embedding_metadata a WHERE a.id = e.id AND a.key = 'creators' "
               "AND van(a.string_value)) ") if auteurs else ""
        return [r[0] for r in con.execute(
            "SELECT e.embedding_id FROM embeddings e JOIN segments s ON s.id = e.segment_id "
            "JOIN collections c ON c.id = s.collection "
            "JOIN embedding_metadata m ON m.id = e.id AND m.key = 'chroma:document' "
            f"WHERE c.name = ? {van}AND CASE WHEN instr(m.string_value, ?) THEN bevat(m.string_value) ELSE 0 END",
            (verzameling, eerst))]


def zoek_in_index(index, vector, aantal: int, ids=None, mee=None) -> tuple[list[dict], list[dict]]:
    """Twee lijsten: bronnen met een gewoon stuk, en bronnen met een stuk uit een literatuurlijst.
    Met ids alleen binnen die stukken; met mee(sleutel, tekst) alleen wat daar ja op krijgt."""
    totaal, vraag = index.collection.count() if ids is None else len(ids), aantal * 10
    while totaal:
        r = index.collection.query(query_embeddings=[vector], n_results=min(vraag, totaal), ids=ids,
                                   include=["documents", "metadatas", "distances"])
        rijen = list(zip(r["ids"][0], r["distances"][0], r["metadatas"][0], r["documents"][0]))
        if mee:   # voor het ontdubbelen: anders verdringt een geweigerde bron een gelijke die wel mag
            rijen = [rij for rij in rijen if mee(rij[0].partition("#")[0], rij[3] or "")]
        lijst = [is_literatuurlijst(rij[3] or "") for rij in rijen]
        gewoon, via_lijst = (beste_per_bron([rij for rij, x in zip(rijen, lijst) if x is soort], aantal)
                             for soort in (False, True))
        if len(gewoon) >= aantal or vraag >= min(totaal, 5000):
            return gewoon, via_lijst
        vraag *= 4   # een paar lange documenten vullen de lijst; ruimer vragen
    return [], []


def lees_pagina(pad: Path) -> tuple[dict, str]:
    """Frontmatter (alleen de regels zonder inspringing) en de tekst eronder."""
    tekst = pad.read_text(encoding="utf-8", errors="replace")
    if not tekst.startswith("---\n"):
        return {}, tekst
    kop, scheiding, rest = tekst[4:].partition("\n---")
    if not scheiding:
        return {}, tekst
    velden = (r.partition(":") for r in kop.splitlines() if r[:1].strip() and ":" in r)
    return {k.strip(): v.strip().strip("\"'") for k, _, v in velden}, rest


def paginas(vault: Path) -> dict[str, list[tuple[Path, str, str]]]:
    """De lagen die vers gelezen worden: per laag (pad, titel, tekst)."""
    uit = {"wiki": [], "onderwerp": [], "notitie": []}
    # Niet sources/: die pagina's heeft niemand goedgekeurd.
    for laag, map_ in (("wiki", vault / "wiki"), ("onderwerp", vault / "wiki" / "onderwerpen")):
        for pad in sorted(map_.glob("*.md")):
            kop, tekst = lees_pagina(pad)
            if pad.name not in OVERGESLAGEN and kop.get("status") == "published":
                uit[laag].append((pad, kop.get("title") or pad.stem, tekst))
    for pad in sorted((vault / "raw" / "notes").glob("*.md")):
        kop, tekst = lees_pagina(pad)
        uit["notitie"].append((pad, kop.get("title") or pad.stem, tekst))
    return uit


def paginacode(pad: Path) -> str:
    """Een bestandsnaam is een titel, dus scherm en levering krijgen een code."""
    return "p" + hashlib.sha256(pad.name.encode()).hexdigest()[:8]


def zoek_in_paginas(bladen, vectoren, embed, splits, aantal: int, termen) -> list[list[dict]]:
    """Een lijst per vraag; de pagina's gaan maar een keer door het model."""
    rijen = [(pad, titel, nr, s[0]) for pad, titel, tekst in bladen
             for nr, s in enumerate(splits(f"{titel}\n\n{tekst}", STUK, OVERLAP, GEEN_GRENS))]
    if not rijen:
        return []
    stukken, uit = embed([r[3] for r in rijen]), []
    for vector, bevat in zip(vectoren, map(bevat_alle, termen)):
        beste = {}
        for (pad, titel, nr, stuk), v in zip(rijen, stukken):
            if not bevat(stuk):
                continue
            score = sum(float(a) * float(b) for a, b in zip(vector, v))
            if pad not in beste or score > beste[pad]["score"]:
                beste[pad] = {"sleutel": paginacode(pad), "score": score,
                              "stuk": nr, "titel": titel, "tekst": stuk, "link": pad.as_uri()}
        uit.append(sorted(beste.values(), key=lambda t: -t["score"])[:aantal])
    return uit


def leesbaar(tekst: str) -> str:
    """Opmaakresten van pdf en Markdown weg; alleen voor de weergave, de index houdt de tekst zoals hij is."""
    tekst = re.sub(r"(\w)- (?!en\b|of\b|and\b|or\b)([a-zà-ÿ])", r"\1\2", tekst)   # "adjust- ment", niet "in- en uitstroom"
    tekst = re.sub(r"!?\[([^\]\n]*)\]\([^)\s]*\)", r"\1", tekst)              # link: alleen de woorden
    tekst = re.sub(r"</?\w+>|\*+|^#+ |:?-{3,}:?|^[ \t]*[-•] ", " ", tekst, flags=re.M)
    alineas = (re.sub(r"\s*([|·]\s*)+", " · ", " ".join(a.split())).strip(" ·") for a in re.split(r"\n\s*\n", tekst))
    return "\n\n".join(a for a in alineas if a)


def zinsgroepen(tekst: str) -> list[str]:
    """Elke drie opeenvolgende zinnen, hooguit 450 tekens."""
    zinnen = re.split(r"(?<=[.!?])\s+|\n\n| · ", tekst)
    if len(zinnen) > 3 and zinnen[0][:1].islower():   # een stuk begint vaak midden in een woord
        zinnen = zinnen[1:]
    groepen = (" ".join(zinnen[i:i + 3]) for i in range(max(1, len(zinnen) - 2)))
    return [g if len(g) <= 450 else g[:450].rsplit(" ", 1)[0] + " …" for g in groepen]


def kern(tekst: str, vraag: str) -> str:
    """De zinsgroep met de meeste woorden uit de vraag."""
    woorden = {w for w in re.findall(r"\w+", vraag.lower()) if len(w) > 4}
    return max(zinsgroepen(tekst), key=lambda g: sum(w in g.lower() for w in woorden))


def kern_op_betekenis(treffers: list[dict], vectoren, embed, termen=()) -> None:
    """Zet bij elke treffer de zinsgroep die het best bij een van de vragen past, zo mogelijk met de exacte termen."""
    groepen = []
    for t in treffers:
        alle = [g for g in zinsgroepen(leesbaar(t["tekst"])) if g]
        groepen += [(t, g) for g in [g for g in alle if any(bevat_alle(x)(g) for x in termen)] or alle]
    beste = {}
    for (t, g), v in zip(groepen, embed([g for _, g in groepen]) if groepen else []):
        score = max(sum(float(a) * float(b) for a, b in zip(vector, v)) for vector in vectoren)
        if score > beste.get(t["sleutel"], -2):
            beste[t["sleutel"]], t["kern"] = score, g


STIJL = """:root{color-scheme:light dark}body{font:17px/1.6 system-ui;max-width:46rem;margin:2rem auto;padding:0 1rem}
h1{font-size:1.5rem}h2{margin-top:2.5rem;border-bottom:1px solid #8886}h3{font-size:1.05rem;margin:1.6rem 0 .2rem}
p{margin:.3rem 0}small,summary{opacity:.7;font-size:.85rem}summary{cursor:pointer}.stuk{white-space:pre-wrap}"""
KOPPEN = {"bibliotheek": "Bibliotheek", "los": "Losse bijlagen", "wiki": "Begrippagina's",
          "onderwerp": "Onderwerppagina's", "notitie": "Notities"}


def schrijf_uitslag(vragen: list[str], lagen: dict[str, list[dict]], auteurs=()) -> None:
    e = html.escape
    delen = [f"<!doctype html><html lang='nl'><meta charset='utf-8'><title>Zoeklaag</title><style>{STIJL}</style>"
             f"<h1>{e(vragen[0])}</h1>", *(f"<p>{e(v)}</p>" for v in vragen[1:]),
             "<p><small>Dit zijn de best passende stukken. Ze bevatten niet per se het antwoord.</small></p>"]
    if auteurs:
        delen.append(f"<p>Alleen bibliotheekitems van auteur: {e(', '.join(auteurs))}.</p>")
    if max((t["score"] for t in lagen.get("bibliotheek", [])), default=0) < ZWAK:
        delen.append("<p><strong>Zwakke treffers: mogelijk staat hierover niets in je bibliotheek.</strong></p>")
    for laag, treffers in lagen.items():
        via_lijst = laag.endswith("-lijst")   # dichtgeklapt onder de sectie erboven
        if via_lijst:
            bronnen = "1 bron" if len(treffers) == 1 else f"{len(treffers)} bronnen"
            delen.append(f"<details><summary>nog {bronnen} via een literatuurlijst</summary>")
        else:
            delen.append(f"<h2>{e(KOPPEN[laag])}</h2>" + ("" if treffers else "<p>Geen treffers.</p>"))
        for n, t in enumerate(treffers, 1):
            tekst = leesbaar(t["tekst"])
            delen.append(f"<h3>{n}. <a href='{e(t['link'])}'>{e(t['titel'])}</a></h3><p>{e(t.get('kern') or kern(tekst, ' '.join(vragen)))}</p>"
                         f"<details><summary>hele stuk · {e(t['sleutel'])} · score {t['score']:.2f}</summary>"
                         f"<p class='stuk'>{e(tekst)}</p></details>")
        if via_lijst:
            delen.append("</details>")
    pad = MAP / "uitslag.html"
    pad.touch(mode=0o600)
    pad.write_text("\n".join(delen), encoding="utf-8")


def zoek(toon, vragen: list[str], aantal: int) -> int:
    instellingen()
    if not (MAP / "chroma_db").is_dir():
        raise Weigering("er is nog geen index; start eerst 'bijwerken'")
    from zotero_mcp.semantic_search import split_into_passages
    auteurs = zonder_auteur(vragen[0])[1]
    vragen = [v for v in (zonder_auteur(v)[0] for v in vragen) if v]
    if not vragen:
        raise Weigering("typ naast de auteur ook een vraag")
    bibliotheek = open_index()
    embed = bibliotheek.embedding_function
    vectoren = [[float(x) for x in embed.embed_query_text(re.sub(r'["“”„]', "", v))] for v in vragen]
    # Raakt de vertaling haar aanhalingstekens kwijt, dan gelden die van de vraag zelf.
    termen = [exacte_termen(v) or exacte_termen(vragen[0]) for v in vragen]
    lagen, getoond = {}, set()   # getoond: hetzelfde document staat vaak ook los in Zotero; de bibliotheek gaat voor
    indexen = {"bibliotheek": bibliotheek}
    if not auteurs:   # alleen bibliotheekitems hebben een auteursveld
        indexen["los"] = open_index(LOS)
    for laag, index in indexen.items():
        naam = LOS if laag == "los" else "zotero_library"
        ids = {t: stukken_met(t, naam, auteurs) if t or auteurs else None for t in set(termen)}
        gewoon, via_lijst = zip(*(zoek_in_index(index, v, 2 * aantal, ids[t])   # ruim, voor wat wegvalt
                                  for v, t in zip(vectoren, termen)))
        kandidaten = [t for lijst in gewoon + via_lijst for t in lijst]
        dubbel = {t["sleutel"] for t in kandidaten if t["tekst"] in getoond}   # met een van zijn stukken al getoond
        lagen[laag] = [t for t in om_en_om(gewoon, len(kandidaten)) if t["sleutel"] not in dubbel][:aantal]
        al = dubbel | {t["sleutel"] for t in lagen[laag]}
        rest = [t for t in om_en_om(via_lijst, len(kandidaten)) if t["sleutel"] not in al][:MAX_VIA_LIJST]
        if rest:
            lagen[f"{laag}-lijst"] = rest
        in_beeld = {t["sleutel"] for t in lagen[laag] + rest}
        getoond |= {t["tekst"] for t in kandidaten if t["sleutel"] in in_beeld}
    kern_op_betekenis([t for laag in indexen for t in lagen[laag][:OP_BETEKENIS]], vectoren, embed,
                      [t for t in termen if t])
    for laag, bladen in ({} if auteurs else paginas(paden.VAULT)).items():
        lagen[laag] = om_en_om(zoek_in_paginas(bladen, vectoren, embed, split_into_passages, aantal, termen), aantal)
    schrijf_uitslag(vragen, lagen, auteurs)
    toon("laag\tsleutel\tscore\tstuk")
    for laag, treffers in lagen.items():
        for t in treffers:
            toon(f"{laag}\t{t['sleutel']}\t{t['score']:.3f}\t{t['stuk']}")
    toon("leesbare uitslag: vault/.zoeklaag/uitslag.html")
    return 0


# ── Leveren aan de schrijfpijplijn ───────────────────────────────────────────
# Alles hier weigert bij twijfel: wat niet is vast te stellen, gaat niet mee.

LABELS = {"bibliotheek": "ruwe bron", "wiki": "nagekeken", "onderwerp": "nagekeken", "notitie": "eigen notitie"}
SLEUTEL = re.compile(r"[A-Z0-9]{8}")
BLOK_BEGIN, BLOK_EIND = "<!-- vertrouwelijk:begin -->", "<!-- vertrouwelijk:eind -->"
BLOK_KOP = "uit vertrouwelijke bronnen"


def alleen_hier(*modellen: str) -> None:
    """Weigert een model dat Ollama zelf naar een andere machine doorstuurt."""
    for model in modellen:
        verzoek = urllib.request.Request(f"{OLLAMA}/api/show", json.dumps({"model": model}).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(verzoek, timeout=60) as r:
                info = json.load(r)
        except (OSError, ValueError):
            raise Weigering(f"model {model} is niet na te gaan; draait Ollama?") from None
        if info.get("remote_host") or info.get("remote_model"):
            raise Weigering(f"model {model} draait niet op deze Mac")


def plat(tekst: str) -> str:
    return " ".join(str(tekst).split()).casefold()


def zotero_verbinding(lezer):
    """De stand van dit moment; Zotero bewaart de nieuwste wijzigingen in een apart bestand (-wal)."""
    con = lezer._get_connection()
    wal = Path(os.path.realpath(lezer.db_path) + "-wal")
    if wal.exists() and wal.stat().st_size and lezer._connection_target[0] != "snapshot":
        raise Weigering("de nieuwste wijzigingen in Zotero zijn niet te lezen; probeer het opnieuw")
    return con


def zotero_stand(con) -> tuple[set[str], set[str]]:
    """(sleutels die mee mogen, gemarkeerde sleutels). De tag telt voor de hele publicatie, waar hij ook hangt, en ook
    voor een ander item met dezelfde titel of DOI. De prullenbak doet niet mee."""
    sleutel = dict(con.execute("SELECT itemID, key FROM items").fetchall())
    ouder = {}
    for tabel in ("itemAttachments", "itemNotes", "itemAnnotations"):
        ouder.update(con.execute(f"SELECT itemID, parentItemID FROM {tabel}").fetchall())
    merk = wiki_backend.VERTROUWELIJK_TAG
    tags = [i for i, naam in con.execute("SELECT tagID, name FROM tags").fetchall() if plat(naam) == merk]
    gemarkeerd = set()
    for tag in tags:
        for (item,) in con.execute("SELECT itemID FROM itemTags WHERE tagID = ?", (tag,)).fetchall():
            while ouder.get(item):   # annotatie, dan bijlage, dan item
                item = ouder[item]
            gemarkeerd.add(item)
    if not gemarkeerd:
        raise Weigering("geen enkel item draagt de tag vertrouwelijk; dat is niet te geloven, dus er is niets geleverd")
    velden = [(i, soort, plat(w)) for i, soort, w in con.execute(
        "SELECT d.itemID, f.fieldName, w.value FROM itemData d JOIN fields f ON f.fieldID = d.fieldID "
        "JOIN itemDataValues w ON w.valueID = d.valueID WHERE f.fieldName IN ('title', 'DOI')").fetchall()]
    velden = [(i, soort, re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", w) if soort == "DOI" else w) for i, soort, w in velden]
    besmet = {(soort, w) for i, soort, w in velden if i in gemarkeerd and w}
    gemarkeerd |= {i for i, soort, w in velden if (soort, w) in besmet and i not in ouder}
    weg = {i for (i,) in con.execute("SELECT itemID FROM deletedItems").fetchall()}
    merk_sleutels = {sleutel[i] for i in gemarkeerd if i in sleutel}
    return {k for i, k in sleutel.items() if i not in ouder and i not in weg} - merk_sleutels, merk_sleutels


BRONVELDEN = {"publicationTitle": "tijdschrift", "volume": "jaargang", "issue": "nummer", "pages": "paginas"}


def brongegevens(con) -> dict[str, dict[str, str]]:
    """Per sleutel jaar, DOI, webadres en BRONVELDEN, uit Zotero zelf: bij het lokaal bijwerken laat zotero-mcp die velden in de index leeg."""
    uit = {}
    for sleutel, veld, waarde in con.execute(
            "SELECT i.key, f.fieldName, w.value FROM itemData d JOIN items i ON i.itemID = d.itemID JOIN fields f ON f.fieldID = d.fieldID "
            "JOIN itemDataValues w ON w.valueID = d.valueID WHERE f.fieldName IN ('date', 'DOI', 'publicationTitle', 'volume', 'issue', 'pages', 'url')"):
        if veld in BRONVELDEN:
            uit.setdefault(sleutel, {})[BRONVELDEN[veld]] = " ".join(str(waarde).split())
        elif veld == "url":   # geen pad naar een bestand op deze Mac
            adres = str(waarde).strip()
            uit.setdefault(sleutel, {})["url"] = adres if re.fullmatch(r"https?://\S+", adres, re.I) else ""
        elif veld == "DOI":
            doi = re.search(r"10\.\d{4,9}/\S+", str(waarde))
            uit.setdefault(sleutel, {})["doi"] = doi[0] if doi else ""
        else:   # Zotero bewaart "2020-05-00 mei 2020"; zonder herkend jaar begint het met 0000
            jaar = re.search(r"(?<!\d)(1[5-9]|20)\d\d(?!\d)", str(waarde))
            uit.setdefault(sleutel, {})["jaar"] = jaar[0] if jaar else ""
    return uit


def met_zelfde_tekst(gemarkeerd: set[str]) -> set[str]:
    """Alle bronnen in de index die een stuk delen met een gemarkeerd item: hetzelfde document onder een andere sleutel.
    De hele bron telt, want alleen het gelijke stuk weglaten laat de rest van het document door."""
    with contextlib.closing(sqlite3.connect(f"{(MAP / 'chroma_db' / 'chroma.sqlite3').as_uri()}?mode=ro", uri=True)) as con:
        per_bron, geheim = {}, set()
        for id_, tekst in con.execute("SELECT e.embedding_id, m.string_value FROM embeddings e JOIN embedding_metadata m "
                                      "ON m.id = e.id AND m.key = 'chroma:document' WHERE m.string_value <> ''"):
            sleutel, afdruk = id_.partition("#")[0], hashlib.sha256(plat(tekst).encode()).digest()
            if sleutel in gemarkeerd:
                geheim.add(afdruk)
            else:
                per_bron.setdefault(afdruk, set()).add(sleutel)
        return {s for afdruk in geheim for s in per_bron.get(afdruk, ())}


def bronnen_van_synto() -> dict[Path, set[str]]:
    """Per goedgekeurde begrippagina de sleutels van al haar bronnen; een pagina met een onbekende bron ontbreekt."""
    vault = paden.VAULT.resolve()
    db = vault / ".synto" / "state.db"
    if not db.exists():
        return {}
    if any(p.exists() and p.stat().st_size for p in (db.with_name("state.db-journal"), db.with_name("state.db-wal"))):
        raise Weigering("synto is bezig; probeer het later")
    try:
        with contextlib.closing(sqlite3.connect(f"{db.as_uri()}?immutable=1", uri=True)) as con:
            opvolger = dict(con.execute("SELECT id, merged_into FROM concept_entities WHERE merged_into IS NOT NULL").fetchall())
            begrippen = con.execute("SELECT entity_id, source_path FROM concepts").fetchall()
            artikelen = con.execute("SELECT path, entity_id, sources FROM wiki_articles WHERE status = 'published'").fetchall()
    except sqlite3.Error:
        raise Weigering("de staat van synto is niet te lezen") from None

    def volg(i):
        gezien = set()
        while i in opvolger and i not in gezien:
            gezien.add(i)
            i = opvolger[i]
        return i
    per_begrip = {}
    for i, pad in begrippen:
        per_begrip.setdefault(volg(i), set()).add(pad)
    uit = {}
    for pad, i, bronnen in artikelen:
        try:
            # Beide: waaruit de pagina is geschreven, en wat synto er nu aan koppelt.
            alle = {str(b) for b in json.loads(bronnen)} | per_begrip.get(volg(i), set())
        except (ValueError, TypeError):
            continue
        # shortcut: een pagina die ook op een eigen notitie steunt valt weg; verruimen als dat in de praktijk voorkomt.
        sleutels = [None if b.startswith("raw/notes/") else re.search(r"(?:^|/|__)([A-Z0-9]{8})\.md$", b) for b in alle]
        if alle and all(sleutels):
            uit[vault / pad] = {m[1] for m in sleutels}
    return uit


def bronnen_in_kop(tekst: str) -> set[str]:
    """De lijst onder `bronnen:` in de kop; ValueError als er iets anders dan sleutels in staat."""
    m = re.match(r"---\n(.*?)\n---(?:\n|\Z)", tekst, re.S)
    m = m and re.search(r"^bronnen:[ \t]*(\[[^\]]*\]|(?:\n[ \t]*- .*)+)", m[1], re.M)
    # Loopt de lijst door op een manier die hier niet gelezen wordt, dan is ze niet volledig bekend.
    rest = m and m.string[m.end():]
    if not m or (rest and not re.match(r"\n[^\s#-]", rest)) or len(re.findall(r"^bronnen:", m.string, re.M)) != 1:
        raise ValueError("geen volledig leesbare bronnen in de kop")
    delen = m[1].strip("[]").split(",") if m[1].startswith("[") else re.findall(r"^[ \t]*- (.*)$", m[1], re.M)
    sleutels = {d.strip().strip("\"'") for d in delen}
    if not all(SLEUTEL.fullmatch(s) for s in sleutels):
        raise ValueError("een bron is geen sleutel")
    return sleutels


def zonder_blok(kop: dict, tekst: str) -> str:
    """De pagina zonder het blok "Uit vertrouwelijke bronnen"; ValueError als kop en tekst niet kloppen."""
    veld, begin, eind = kop.get("vertrouwelijk_blok"), tekst.count(BLOK_BEGIN), tekst.count(BLOK_EIND)
    if veld == "ja" and begin == eind == 1 and tekst.index(BLOK_BEGIN) < tekst.index(BLOK_EIND):
        tekst = tekst.partition(BLOK_BEGIN)[0] + tekst.partition(BLOK_EIND)[2]
    elif veld != "nee" or begin or eind:
        raise ValueError("blok niet vast te stellen")
    # Een half overgetypte markering of een blok zonder markering.
    if BLOK_KOP in plat(tekst) or "vertrouwelijk:" in plat(tekst):
        raise ValueError("resten van het blok")
    return tekst


def in_links(tekst: str) -> set[str]:
    return set(re.findall(r"zotero://select/library/items/([A-Z0-9]{8})", tekst))


def schone_paginas(mag: set[str]) -> tuple[dict[str, list], dict[str, int]]:
    """De pagina's en notities die mee mogen, en per laag hoeveel er wegvielen."""
    synto, uit, weg = None, {}, {}
    for laag, bladen in paginas(paden.VAULT).items():
        uit[laag] = []
        for pad, titel, tekst in bladen:
            try:
                kop, _ = lees_pagina(pad)
                if laag == "notitie":
                    # Alleen met de verklaring van promote-to-raw.py (besluit 31 dec 2026).
                    goed = bool(re.fullmatch(r"\d{4}-\d\d-\d\d", kop.get("niet_vertrouwelijk", ""))) \
                        and not wiki_backend.bundel_vertrouwelijk(pad)
                elif laag == "wiki":
                    synto = bronnen_van_synto() if synto is None else synto
                    bronnen = synto.get(pad.resolve())
                    # Een begrippagina hoort geen blok te hebben; zonder_blok weigert elke rest ervan.
                    goed = bool(bronnen) and bronnen | in_links(zonder_blok({"vertrouwelijk_blok": "nee"}, tekst)) <= mag
                else:
                    tekst = zonder_blok(kop, tekst)
                    # De kop kan door de motor herschreven zijn, dus ook de links in de tekst tellen.
                    goed = bronnen_in_kop(pad.read_text(encoding="utf-8")) | in_links(tekst) <= mag
            except (OSError, ValueError):
                goed = False
            if goed:
                uit[laag].append((pad, titel, tekst))
        weg[laag] = len(bladen) - len(uit[laag])
    return uit, weg


def lever(toon, vragen: list[tuple[str, str]], doel: Path, aantal: int, sleutels: list[str] = ()) -> int:
    """Per vraag de best passende fragmenten per laag, in een bestand dat alleen de gebruiker kan lezen. Losse bijlagen
    en treffers in een literatuurlijst doen niet mee. Raakt uitslag.html niet.
    `sleutels` zijn bronnen die eerder geleverd zijn: de levering noemt onder "geweigerd" welke daarvan nu niet (meer) mee mogen."""
    instellingen()
    if not (MAP / "chroma_db").is_dir():
        raise Weigering("er is nog geen index; start eerst 'bijwerken'")
    from zotero_mcp.local_db import LocalZoteroReader
    from zotero_mcp.semantic_search import split_into_passages
    alleen_hier(MODEL, VERTALER)
    lezer = LocalZoteroReader()
    try:
        con = zotero_verbinding(lezer)
        mag, gemarkeerd = zotero_stand(con)
        gegevens = brongegevens(con)
    finally:
        lezer.close()
    dubbel = met_zelfde_tekst(gemarkeerd) & mag
    mag -= dubbel
    bladen, weg = schone_paginas(mag)
    nu = mag | {f"{laag}:{paginacode(pad)}" for laag, blad in bladen.items() for pad, _, _ in blad}
    geweigerd = [s for s in sleutels if s not in nu]

    rijen = []   # per vraag: wat erover in de levering komt, auteurs, varianten
    for vraag, eigen in vragen:
        kaal, auteurs = zonder_auteur(vraag)
        if not kaal:
            raise Weigering("een vraag bestaat alleen uit een auteur")
        try:
            vertaling = zonder_auteur(eigen)[0] or vertaal(kaal)   # wat de gebruiker nakeek gaat voor
            if not vertaling or plat(vertaling) == plat(kaal):   # onvertaald terug is geen vertaling
                vertaling = None
        except Weigering:
            raise
        except Exception as fout:   # zoeken gaat door in een taal; de levering meldt het
            print(f"FOUT vertalen: {type(fout).__name__}")   # logboek
            vertaling = None
        rijen.append(({"vraag": vraag, "vertaling": vertaling, "nagekeken": bool(vertaling and eigen)}, auteurs, [kaal] + ([vertaling] if vertaling else [])))

    index = open_index()
    embed = index.embedding_function
    platte = [(r, v, exacte_termen(v) or exacte_termen(rijen[r][2][0])) for r in range(len(rijen)) for v in rijen[r][2]]
    vectoren = [[float(x) for x in embed.embed_query_text(re.sub(r'["“”„]', "", v))] for _, v, _ in platte]
    treffers = {(r, laag): [] for r in range(len(rijen)) for laag in LABELS}
    for (r, _, termen), vector in zip(platte, vectoren):
        auteurs = rijen[r][1]
        ids = stukken_met(termen, "zotero_library", auteurs) if termen or auteurs else None
        treffers[r, "bibliotheek"].append(zoek_in_index(index, vector, 2 * aantal, ids,
                                                        lambda s, _: s in mag)[0])
    for laag, blad in bladen.items():
        lijsten = zoek_in_paginas(blad, vectoren, embed, split_into_passages, aantal, [t for _, _, t in platte])
        for (r, _, _), lijst in zip(platte, lijsten):
            if not rijen[r][1]:   # met een auteur alleen bibliotheekitems
                treffers[r, laag].append(lijst)

    uit, tellers = [], dict.fromkeys(LABELS, 0)
    for r, (kop, _, _) in enumerate(rijen):
        fragmenten = []
        for laag, label in LABELS.items():
            for t in om_en_om(treffers[r, laag], aantal):
                bron = gegevens.get(t["sleutel"], {}) if laag == "bibliotheek" else {}   # een pagina heeft deze gegevens niet
                fragmenten.append({"laag": laag, "label": label, "auteurs": t.get("auteurs", ""), 
                                   **{k: bron.get(k, "") for k in ("jaar", "doi", "url", *BRONVELDEN.values())},
                                   **{k: t[k] for k in ("sleutel", "stuk", "score", "titel", "tekst")}})
                tellers[laag] += 1
        uit.append({**kop, "fragmenten": fragmenten})
    # Laatste controle op wat er echt in het bestand komt.
    if any(f["laag"] == "bibliotheek" and f["sleutel"] not in mag for v in uit for f in v["fragmenten"]):
        raise Weigering("een fragment hoort bij een bron die niet mee mag; niets geleverd")
    with os.fdopen(os.open(doel, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump({"vragen": uit, "weggevallen_paginas": weg, "gemarkeerd": len(gemarkeerd), "zelfde_tekst": len(dubbel), "geweigerd": geweigerd}, f, ensure_ascii=False)
    toon(f"vragen {len(uit)}, zonder vertaling {sum(v['vertaling'] is None for v in uit)}, gemarkeerde publicaties {len(gemarkeerd)}, "
         f"ook geweigerd om dezelfde tekst {len(dubbel)}")
    toon("geleverd: " + ", ".join(f"{k} {n}" for k, n in tellers.items()))
    toon("weggevallen pagina's: " + ", ".join(f"{k} {n}" for k, n in weg.items()))
    if sleutels:
        toon(f"eerder geleverd en nu geweigerd: {len(geweigerd)} van {len(sleutels)}")
    return 0


def lees_vragen(pad: Path) -> list[tuple[str, str]]:
    """(vraag, nagekeken vertaling of leeg); een vraag is een tekst, of {"vraag": ..., "vertaling": ...}."""
    try:
        vragen = json.loads(pad.read_text(encoding="utf-8"))
        if not isinstance(vragen, list):
            raise ValueError
        vragen = [v if isinstance(v, dict) else {"vraag": v} for v in vragen]
        vragen = [(" ".join(v["vraag"].split()), " ".join((v.get("vertaling") or "").split())) for v in vragen]
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        raise Weigering("het bestand met vragen heeft niet de goede vorm") from None
    if not vragen or not all(v for v, _ in vragen):
        raise Weigering("geen vraag gekregen, of een lege")
    return vragen


def lees_sleutels(pad: Path) -> list[str]:
    try:
        sleutels = json.loads(pad.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sleutels = None
    if not isinstance(sleutels, list) or not all(isinstance(s, str) for s in sleutels):
        raise Weigering("het bestand met sleutels heeft niet de goede vorm")
    return sleutels


# ── Start ────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Lokaal zoeken over de Zotero-bibliotheek en de wiki.")
    sub = p.add_subparsers(dest="opdracht", required=True)
    b = sub.add_parser("bijwerken", help="index bouwen of bijwerken")
    b.add_argument("--limiet", type=int, help="alleen de eerste N items en N losse bijlagen (proef)")
    o = sub.add_parser("omzetten", help="pdf's opnieuw lezen volgens de lijst leesvolgorde.json")
    o.add_argument("--limiet", type=int, help="alleen de eerste N bronnen (proef)")
    z = sub.add_parser("zoek", help="een vraag stellen")
    z.add_argument("--vraag", type=Path, help="bestand met de vraag; zonder dit van de invoer")
    z.add_argument("--aantal", type=int, default=20, help="treffers per laag, van beide talen samen (standaard 20)")
    s = sub.add_parser("lever", help="fragmenten voor de schrijfpijplijn, zonder vertrouwelijke bronnen")
    s.add_argument("--vragen", type=Path, required=True, help="JSON-bestand: een lijst vragen, elk met of zonder nagekeken vertaling")
    s.add_argument("--uit", type=Path, required=True, help="nieuw bestand voor de fragmenten; mag nog niet bestaan")
    s.add_argument("--aantal", type=int, default=10, help="fragmenten per vraag en per laag (standaard 10)")
    s.add_argument("--sleutels", type=Path, help="JSON-bestand: eerder geleverde sleutels (ABCD1234, wiki:p1a2b3c4); meldt welke nu niet mee mogen")
    a = p.parse_args(argv)
    try:
        if a.opdracht == "lever":
            vragen = lees_vragen(a.vragen)
            sleutels = lees_sleutels(a.sleutels) if a.sleutels else []
            if a.uit.exists():
                raise Weigering("het uitvoerbestand bestaat al; niets overschreven")
        if a.opdracht == "zoek":
            getypt = a.vraag is None and sys.stdin.isatty()
            if getypt:
                print("Je vraag, dan Enter: ", end="", flush=True)
            vraag = (a.vraag.read_text(encoding="utf-8") if a.vraag else sys.stdin.readline()).strip()
            if not vraag:
                raise Weigering("geen vraag gekregen")
            vragen = in_beide_talen(vraag) if getypt else [vraag]
        MAP.mkdir(mode=0o700, exist_ok=True)
        with open(MAP / "slot", "w") as slot:
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Weigering("de zoeklaag is al bezig") from None
            with alles_naar_logboek() as toon:
                try:
                    if a.opdracht == "zoek":
                        return zoek(toon, vragen, max(1, a.aantal))
                    if a.opdracht == "lever":
                        return lever(toon, vragen, a.uit, max(1, a.aantal), sleutels)
                    return (omzetten if a.opdracht == "omzetten" else bijwerken)(toon, a.limiet)
                except Weigering:
                    raise
                except Exception:
                    import traceback
                    traceback.print_exc()   # naar het logboek
                    raise
    except Weigering as reden:
        print(f"gestopt: {reden}")
    except Exception as fout:   # de tekst van een fout kan een titel of pad bevatten
        print(f"MISLUKT: {type(fout).__name__}; zie het logboek in vault/.zoeklaag/")
    return 1


if __name__ == "__main__":
    sys.exit(main())
