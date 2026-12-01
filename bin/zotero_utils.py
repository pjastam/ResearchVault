#!/usr/bin/env python3
"""
zotero_utils.py — Gedeelde Zotero SQLite-hulpfuncties
=====================================================
Gedeeld door feedreader-score.py, feedreader-learn.py en index-score.py.
"""

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from feedreader_core import WEIGHT_DEFAULT, WEIGHT_ANNOTATIONS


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
    kopie van alleen het hoofdbestand is dan verouderd of inconsistent (ADR-A7). Daarom gaan
    hoofdbestand en WAL samen mee, met een `quick_check` en hooguit KOPIE_POGINGEN pogingen.
    Lukt dat niet, dan geldt Zotero's eigen dagelijkse `zotero.sqlite.bak`.
    """
    # ZOTERO_DB_PATH wijst naar een andere bron (ADR-A7); zonder variabele geldt `source`.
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
    unannotated" en `CLAUDE.md` "gewicht 3 vs. 1" zegt. De tegenspraak zat al in de
    commit die de constante introduceerde (bcf6736, 24 mrt 2026); er is dus nooit
    een refactor geweest die de betekenis verschoof. Gemeten effect: geen — in
    ronde 1 van de embedding-bake-off was de ongewogen variant niet te
    onderscheiden van de gewogen.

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
