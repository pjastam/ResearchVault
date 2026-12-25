#!/usr/bin/env python3
"""
zotero_utils.py — Gedeelde Zotero SQLite-hulpfuncties
=====================================================
Gedeeld door feedreader-score.py, feedreader-learn.py, index-score.py, backfill-annotated.py en de
scripts van de selectielijst.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from feedreader_core import WEIGHT_DEFAULT, WEIGHT_ANNOTATIONS
from feedreader_identity import canonical_url


KOPIE_POGINGEN = 3


def _handtekening(pad: Path):
    """Grootte en mtime, of None als het bestand ontbreekt."""
    try:
        st = pad.stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


def _ruim_op(doel: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(str(doel) + suffix).unlink(missing_ok=True)


def _kopieer_en_toets(bron: Path, doel: Path) -> bool:
    """Kopieert `bron` (+ zijn WAL) naar `doel` en vouwt de WAL in tot één bestand.

    False als de bron tijdens het kopiëren veranderde of de kopie `quick_check` niet haalt.
    De `-shm` gaat niet mee: de eerste verbinding bouwt die index zelf opnieuw op uit de WAL.
    """
    wal = Path(str(bron) + "-wal")
    voor = (_handtekening(bron), _handtekening(wal))
    _ruim_op(doel)
    shutil.copy2(bron, doel)
    if voor[1] and voor[1][0] > 0:
        shutil.copy2(wal, str(doel) + "-wal")
    if (_handtekening(bron), _handtekening(wal)) != voor:
        return False
    try:
        conn = sqlite3.connect(doel)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return False
            # WAL → hoofdbestand, zodat aanroepers één bestand lezen en opruimen.
            conn.execute("PRAGMA journal_mode=DELETE")
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False
    return True


def make_sqlite_copy(source: Path) -> Path:
    """
    Maakt een tijdelijke, op zichzelf staande kopie van de Zotero SQLite database.

    Zotero 10 schrijft in WAL-modus: recente wijzigingen staan in `zotero.sqlite-wal`, en een
    kopie van alleen het hoofdbestand is dan verouderd of inconsistent. Daarom gaan
    hoofdbestand en WAL samen mee, met een `quick_check` en hooguit KOPIE_POGINGEN pogingen.
    Lukt dat niet, dan geldt Zotero's eigen dagelijkse `zotero.sqlite.bak`.
    """
    # ZOTERO_DB_PATH wijst naar een andere bron; zonder variabele geldt `source`.
    source = Path(os.environ.get("ZOTERO_DB_PATH") or source)
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    tmp.close()
    doel = Path(tmp.name)

    for _ in range(KOPIE_POGINGEN):
        if _kopieer_en_toets(source, doel):
            return doel

    bak = Path(str(source) + ".bak")
    print(f"WAARSCHUWING: geen consistente kopie van {source.name} na {KOPIE_POGINGEN} pogingen"
          f" — terugval op {bak.name}", file=sys.stderr)
    if bak.exists() and _kopieer_en_toets(bak, doel):
        return doel
    _ruim_op(doel)
    raise RuntimeError(f"geen leesbare kopie van {source} en ook niet van {bak}")


INBOX_NAAM = "_inbox"


def inbox_collectie_id(conn: sqlite3.Connection) -> int:
    """Het collectionID van `_inbox` in de eigen bibliotheek. Stopt als die er niet precies één keer is:
    met een geraden collectie zou het voorkeursprofiel stil de verkeerde items uitsluiten."""
    ids = [r[0] for r in conn.execute(
        "SELECT collectionID FROM collections WHERE collectionName = ? AND libraryID = 1", (INBOX_NAAM,))]
    if len(ids) != 1:
        sys.exit(f"Zotero-collectie '{INBOX_NAAM}' komt {len(ids)} keer voor in je bibliotheek; "
                 "er moet er precies één zijn (maak hem aan, of hernoem de dubbele).")
    return ids[0]


def get_library_keys_with_weights(
    conn: sqlite3.Connection,
    inbox_id: int,
) -> dict[str, float]:
    """
    Haalt alle item_keys op die NIET in _inbox zitten, met gewichten:
      - WEIGHT_DEFAULT voor elk item
      - WEIGHT_ANNOTATIONS (niet: erbovenop) als het item PDF-annotaties heeft

    De twee constanten zijn een paar absolute gewichten, geen basis plus opslag.
    Tot 23 aug 2026 stond hier `+=`, wat een geannoteerd item op 4 zette terwijl
    `feedreader_core.py` zijn eigen constante becommentarieert als "3x weight vs.
    unannotated".

    Retourneert een dict {item_key: gewicht}.
    """
    cur = conn.execute("""
        SELECT DISTINCT i.key
        FROM items i
        WHERE i.itemID NOT IN (
            SELECT itemID FROM collectionItems WHERE collectionID = ?
        )
        AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
        AND i.itemTypeID NOT IN (
            SELECT itemTypeID FROM itemTypes WHERE typeName IN ('note', 'attachment')
        )
    """, (inbox_id,))
    all_keys = {row[0]: float(WEIGHT_DEFAULT) for row in cur.fetchall()}

    if not all_keys:
        return all_keys

    cur = conn.execute("""
        SELECT DISTINCT i.key
        FROM items i
        JOIN itemAttachments ia ON ia.parentItemID = i.itemID
        JOIN itemAnnotations ann ON ann.parentItemID = ia.itemID
        WHERE i.key IN ({})
    """.format(",".join("?" * len(all_keys))), list(all_keys.keys()))
    for row in cur.fetchall():
        if row[0] in all_keys:
            all_keys[row[0]] = float(WEIGHT_ANNOTATIONS)

    return all_keys


def get_zotero_urls(conn: sqlite3.Connection) -> set[str]:
    """Haalt alle bekende URLs op uit Zotero, als canonieke sleutels.

    Vroeg tot 16 aug 2026 ``itemAttachments.path`` op met ``LIKE 'http%'``. Dat
    veld bevat echter bestandspaden (``/Users/…``, ``storage:…``) en nooit een
    URL — de URL van zowel een item als een link-bijlage staat in ``itemData``
    onder het veld ``url``. De query gaf daardoor altijd een lege set terug en
    positief signaal 2 uit de signaalhiërarchie heeft nooit gevuurd.

    Dat bleef onzichtbaar doordat signaal 3 (titelmatching) het grotendeels
    opving: een dood signaal en een rustige dag zien er in de uitvoer identiek
    uit (``✅ via URL: 0 nieuw gelabeld``). Regels die daardoor ten onrechte als
    negatief gelabeld stonden, zet de herlabelpas in main() recht.

    De URLs worden gecanonicaliseerd teruggegeven omdat de andere kant van de
    vergelijking dat ook wordt: Zotero bewaart de URL zoals de browser hem na
    redirects zag, de feedreader die uit de RSS-link. Zonder normalisatie
    verschillen die twee op trackingparameters en afsluitende slashes.
    """
    cur = conn.execute("""
        SELECT DISTINCT idv.value
        FROM itemData idata
        JOIN itemDataValues idv ON idv.valueID = idata.valueID
        JOIN fields f           ON f.fieldID   = idata.fieldID
        WHERE f.fieldName = 'url'
          AND idv.value LIKE 'http%'
          AND idata.itemID NOT IN (SELECT itemID FROM deletedItems)
    """)
    urls = set()
    for (value,) in cur.fetchall():
        key = canonical_url(value or "")
        if key:
            urls.add(key)
    return urls


def normalize_title(title: str) -> str:
    """Normaliseert een titel voor vergelijking: lowercase + genormaliseerde whitespace."""
    return " ".join(title.lower().split())


MIN_TITLE_LENGTH = 15  # kortere titels worden niet gebruikt voor titelmatching


def get_zotero_titles(conn: sqlite3.Connection) -> set[str]:
    """Haalt genormaliseerde titels op van alle Zotero-items (geen bijlagen)."""
    cur = conn.execute("""
        SELECT DISTINCT idv.value
        FROM itemData id
        JOIN fields f ON f.fieldID = id.fieldID
        JOIN itemDataValues idv ON idv.valueID = id.valueID
        JOIN items i ON i.itemID = id.itemID
        WHERE f.fieldName = 'title'
          AND i.itemTypeID NOT IN (SELECT itemTypeID FROM itemTypes WHERE typeName = 'attachment')
          AND id.itemID NOT IN (SELECT itemID FROM deletedItems)
    """)
    titles = set()
    for (title,) in cur.fetchall():
        if title and len(title) >= MIN_TITLE_LENGTH:
            titles.add(normalize_title(title))
    return titles


def in_zotero(entry: dict, zotero_urls: set[str], zotero_titles: set[str]) -> bool:
    """Staat dit artikel in Zotero? URL-match vóór titelmatch.

    Dit is de maatstaf voor het THRESHOLD_STAR-advies: de ster mag zichzelf niet
    beoordelen, dus "was dit de moeite waard" wordt afgemeten aan of je het
    daadwerkelijk hebt opgeslagen. Zelfde twee routes als positief signaal 2 en 3 in
    de labellus, maar hier zonder de `continue` — een item mag beide dragen.
    """
    url = canonical_url(entry.get("url", ""))
    if url and url in zotero_urls:
        return True
    titel = entry.get("title", "")
    return (len(titel) >= MIN_TITLE_LENGTH
            and normalize_title(titel) in zotero_titles)


def zotero_items_per_veld(conn: sqlite3.Connection, veld: str) -> list[tuple[str, str]]:
    """`(waarde, sleutel)` voor elk item met dit veld. Een bijlage telt als haar bovenliggende item;
    wat in de prullenbak zit, telt niet."""
    return conn.execute("""
        SELECT idv.value, COALESCE(ouder.key, i.key)
        FROM itemData idata
        JOIN itemDataValues idv      ON idv.valueID = idata.valueID
        JOIN fields f                ON f.fieldID = idata.fieldID
        JOIN items i                 ON i.itemID = idata.itemID
        LEFT JOIN itemAttachments ia ON ia.itemID = i.itemID
        LEFT JOIN items ouder        ON ouder.itemID = ia.parentItemID
        WHERE f.fieldName = ?
          AND COALESCE(ouder.itemID, i.itemID) NOT IN (SELECT itemID FROM deletedItems)
          AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
    """, (veld,)).fetchall()
