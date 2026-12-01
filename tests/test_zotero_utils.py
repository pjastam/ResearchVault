#!/usr/bin/env python3
"""
test_zotero_utils.py — regressietests op get_library_keys_with_weights().

Aanleiding (23 aug 2026): het annotatiegewicht stond op `+=`, waardoor een
geannoteerd item gewicht 4 kreeg terwijl vier van de zes signalen in de
codebase 3 zeggen — de constante zelf ("3x weight vs. unannotated"), haar
naamgeving als tegenhanger van WEIGHT_DEFAULT, en CLAUDE.md. De tegenspraak
zat al in de commit die de constante introduceerde en heeft vijf maanden
ongezien bestaan, want er was geen enkele test op dit bestand.

Draait op kale stdlib: feedreader_core importeert numpy op modulehoogte maar
gebruikt het alleen binnen functies, dus een stub volstaat. De CI-runner heeft
geen pip-install-stap.
"""
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.modules.setdefault("numpy", types.ModuleType("numpy"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from feedreader_core import WEIGHT_ANNOTATIONS, WEIGHT_DEFAULT  # noqa: E402
from zotero_utils import get_library_keys_with_weights, inbox_collectie_id, make_sqlite_copy  # noqa: E402

INBOX = 99

SCHEMA = """
CREATE TABLE itemTypes       (itemTypeID INTEGER, typeName TEXT);
CREATE TABLE items           (itemID INTEGER, key TEXT, itemTypeID INTEGER);
CREATE TABLE collectionItems (itemID INTEGER, collectionID INTEGER);
CREATE TABLE deletedItems    (itemID INTEGER);
CREATE TABLE itemAttachments (itemID INTEGER, parentItemID INTEGER);
CREATE TABLE itemAnnotations (itemID INTEGER, parentItemID INTEGER);
"""

TYPES = {1: "journalArticle", 2: "note", 3: "attachment", 4: "annotation"}


class Vault:
    """Minimale Zotero-database in het geheugen."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO itemTypes VALUES (?, ?)", TYPES.items())
        self._id = 0

    def item(self, key, typenaam="journalArticle", inbox=False, verwijderd=False):
        self._id += 1
        tid = next(k for k, v in TYPES.items() if v == typenaam)
        self.conn.execute("INSERT INTO items VALUES (?, ?, ?)", (self._id, key, tid))
        if inbox:
            self.conn.execute("INSERT INTO collectionItems VALUES (?, ?)", (self._id, INBOX))
        if verwijderd:
            self.conn.execute("INSERT INTO deletedItems VALUES (?)", (self._id,))
        return self._id

    def annoteer(self, ouder_id, aantal=1):
        self._id += 1
        bijlage = self._id
        self.conn.execute("INSERT INTO items VALUES (?, ?, 3)", (bijlage, f"ATT{bijlage}"))
        self.conn.execute("INSERT INTO itemAttachments VALUES (?, ?)", (bijlage, ouder_id))
        for _ in range(aantal):
            self._id += 1
            self.conn.execute("INSERT INTO items VALUES (?, ?, 4)", (self._id, f"ANN{self._id}"))
            self.conn.execute("INSERT INTO itemAnnotations VALUES (?, ?)", (self._id, bijlage))

    def gewichten(self):
        return get_library_keys_with_weights(self.conn, INBOX)


class TestGewichten(unittest.TestCase):

    def test_kaal_item_krijgt_basisgewicht(self):
        v = Vault()
        v.item("PLAIN001")
        self.assertEqual(v.gewichten()["PLAIN001"], float(WEIGHT_DEFAULT))

    def test_geannoteerd_item_krijgt_precies_weight_annotations(self):
        """De kern: WEIGHT_ANNOTATIONS is een absoluut gewicht, geen opslag."""
        v = Vault()
        v.annoteer(v.item("ANNOT001"))
        gewicht = v.gewichten()["ANNOT001"]
        self.assertEqual(gewicht, float(WEIGHT_ANNOTATIONS))
        self.assertNotEqual(gewicht, float(WEIGHT_DEFAULT + WEIGHT_ANNOTATIONS))

    def test_meerdere_annotaties_tellen_niet_op(self):
        v = Vault()
        v.annoteer(v.item("MANY0001"), aantal=5)
        self.assertEqual(v.gewichten()["MANY0001"], float(WEIGHT_ANNOTATIONS))

    def test_inbox_item_valt_af(self):
        v = Vault()
        v.item("INBOX001", inbox=True)
        v.item("KEEP0001")
        self.assertNotIn("INBOX001", v.gewichten())
        self.assertIn("KEEP0001", v.gewichten())

    def test_verwijderd_item_valt_af(self):
        v = Vault()
        v.item("TRASH001", verwijderd=True)
        self.assertNotIn("TRASH001", v.gewichten())

    def test_note_en_attachment_vallen_af(self):
        v = Vault()
        v.item("NOTE0001", typenaam="note")
        v.item("ATTA0001", typenaam="attachment")
        self.assertEqual(v.gewichten(), {})

    def test_annotatie_blijft_bewust_in_de_sleutelverzameling(self):
        """
        Annotaties dragen een eigen itemtype en passeren het note/attachment-filter.
        Gemeten 23 aug 2026: 58% van de sleutelverzameling is een losse PDF-markering
        van mediaan 17 tekens. Ronde 1 van de embedding-bake-off toonde dat weghalen
        niets oplevert — de vier varianten overlapten volledig in hun 95%-intervallen —
        dus dit gedrag blijft staan. Deze test legt vast dat het een keuze is en geen
        vergissing; verander het niet zonder opnieuw te meten.
        """
        v = Vault()
        v.item("LOSSEANN", typenaam="annotation")
        self.assertIn("LOSSEANN", v.gewichten())


def _maak_db(pad: Path, *waarden: str) -> None:
    conn = sqlite3.connect(pad)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [(w,) for w in waarden])
    conn.commit()
    conn.close()


class TestInboxOpNaam(unittest.TestCase):
    """Het collectienummer verschilt per bibliotheek; de naam `_inbox` niet."""

    def _conn(self, *rijen):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE collections (collectionID INTEGER, collectionName TEXT, libraryID INTEGER)")
        conn.executemany("INSERT INTO collections VALUES (?, ?, ?)", rijen)
        return conn

    def test_nummer_van_de_eigen_inbox(self):
        self.assertEqual(inbox_collectie_id(self._conn((7, "andere", 1), (42, "_inbox", 1))), 42)

    def test_inbox_van_een_groepsbibliotheek_telt_niet(self):
        self.assertEqual(inbox_collectie_id(self._conn((42, "_inbox", 1), (43, "_inbox", 2))), 42)

    def test_geen_of_twee_stopt_met_uitleg(self):
        for rijen in ([(7, "andere", 1)], [(42, "_inbox", 1), (44, "_inbox", 1)]):
            with self.assertRaises(SystemExit) as fout:
                inbox_collectie_id(self._conn(*rijen))
            self.assertIn("precies één", str(fout.exception.code))


class KopieTest(unittest.TestCase):
    def setUp(self):
        self.map = Path(tempfile.mkdtemp())
        self.oud = os.environ.pop("ZOTERO_DB_PATH", None)

    def tearDown(self):
        os.environ.pop("ZOTERO_DB_PATH", None)
        if self.oud is not None:
            os.environ["ZOTERO_DB_PATH"] = self.oud

    def _inhoud(self, bron: str = "live.sqlite") -> list[str]:
        kopie = make_sqlite_copy(self.map / bron)
        self.addCleanup(kopie.unlink, missing_ok=True)
        self.kopie = kopie
        conn = sqlite3.connect(kopie)
        try:
            return [r[0] for r in conn.execute("SELECT v FROM t ORDER BY rowid")]
        finally:
            conn.close()


class TestMomentopname(KopieTest):
    """ZOTERO_DB_PATH (ADR-A7) wint van het meegegeven pad."""

    def setUp(self):
        super().setUp()
        _maak_db(self.map / "live.sqlite", "live")
        _maak_db(self.map / "snap.sqlite", "snap")

    def test_zonder_variabele_geldt_het_argument(self):
        self.assertEqual(self._inhoud(), ["live"])

    def test_lege_variabele_geldt_het_argument(self):
        os.environ["ZOTERO_DB_PATH"] = ""
        self.assertEqual(self._inhoud(), ["live"])

    def test_variabele_wint(self):
        os.environ["ZOTERO_DB_PATH"] = str(self.map / "snap.sqlite")
        self.assertEqual(self._inhoud(), ["snap"])


class TestWalKopie(KopieTest):
    """Zotero 10 schrijft in WAL: wat nog niet is weggeschreven, moet in de kopie zitten."""

    def _open_wal_db(self) -> sqlite3.Connection:
        """Een bron met een open schrijver, zoals een draaiende Zotero: 'oud' staat in het
        hoofdbestand, 'nieuw' alleen in de WAL."""
        conn = sqlite3.connect(self.map / "live.sqlite")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('oud')")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO t VALUES ('nieuw')")
        conn.commit()
        self.addCleanup(conn.close)
        return conn

    def test_wal_inhoud_zit_in_de_kopie(self):
        self._open_wal_db()
        self.assertGreater((self.map / "live.sqlite-wal").stat().st_size, 0)
        self.assertEqual(self._inhoud(), ["oud", "nieuw"])

    def test_kopie_is_een_enkel_bestand(self):
        self._open_wal_db()
        self._inhoud()
        self.assertFalse(Path(str(self.kopie) + "-wal").exists())
        self.assertFalse(Path(str(self.kopie) + "-shm").exists())

    def test_bron_blijft_onaangeroerd(self):
        self._open_wal_db()
        voor = (self.map / "live.sqlite-wal").stat().st_size
        self._inhoud()
        self.assertEqual((self.map / "live.sqlite-wal").stat().st_size, voor)

    def test_kapotte_bron_valt_terug_op_bak(self):
        (self.map / "live.sqlite").write_bytes(b"geen sqlite" * 500)
        _maak_db(self.map / "live.sqlite.bak", "uit de bak")
        self.assertEqual(self._inhoud(), ["uit de bak"])

    def test_kapotte_bron_zonder_bak_faalt_luid(self):
        (self.map / "live.sqlite").write_bytes(b"geen sqlite" * 500)
        with self.assertRaises((RuntimeError, FileNotFoundError)):
            make_sqlite_copy(self.map / "live.sqlite")


if __name__ == "__main__":
    unittest.main(verbosity=2)
