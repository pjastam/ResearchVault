"""Toetsen voor paden.py: de standaardplekken, de instellingen, en geen spoor van één machine in de code."""

import importlib
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HIER = Path(__file__).resolve().parent.parent / "bin"   # de map met de scripts
sys.path.insert(0, str(HIER))
import paden  # noqa: E402


class Standaardplekken(unittest.TestCase):
    def test_gegevens_liggen_in_dot_claude_van_de_repo(self):
        self.assertEqual(paden.REPO, HIER.parent)
        self.assertEqual(paden.DATA, HIER.parent / ".claude")
        self.assertEqual(paden.SCORE_LOG, HIER.parent / ".claude" / "score_log.jsonl")
        self.assertEqual(paden.GO_QUEUE.name, "go_queue.jsonl")
        self.assertEqual(paden.STAR_QUEUE, HIER.parent / ".claude" / "star_queue.txt")
        # de melding bij een ontbrekende feedlijst verwijst naar dit voorbeeld
        self.assertTrue((HIER.parent / "feedreader-list.example.txt").exists())
        self.assertEqual(paden.INBOX_HTML, HIER / "inbox.html")
        self.assertEqual(paden.VAULT, HIER.parent / "vault")

    def test_buurscripts_staan_naast_paden(self):
        self.assertEqual(paden.CODE, HIER)


class Instellingen(unittest.TestCase):
    def test_omgeving_wint_van_bestand(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / "env"
            env.write_text('export X_TOETS="uit-bestand"\n')
            with mock.patch.object(paden, "MACHINE_ENV", env):
                with mock.patch.dict(os.environ, {"X_TOETS": "uit-omgeving"}):
                    self.assertEqual(paden.instelling("X_TOETS"), "uit-omgeving")
                with mock.patch.dict(os.environ, clear=True):
                    self.assertEqual(paden.instelling("X_TOETS"), "uit-bestand")
                    self.assertEqual(paden.instelling("X_ONTBREEKT"), "")

    def test_onleesbaar_bestand_geeft_leeg(self):
        with mock.patch.object(paden, "MACHINE_ENV", Path("/bestaat/niet/env")):
            with mock.patch.dict(os.environ, clear=True):
                self.assertEqual(paden.instelling("X_TOETS"), "")

    def test_zotero_python_uit_de_omgeving(self):
        with mock.patch.dict(os.environ, {"ZOTERO_PYTHON": "/elders/python3"}):
            self.assertEqual(importlib.reload(paden).PYTHON, Path("/elders/python3"))
        importlib.reload(paden)

    def test_instellingenbestand_is_te_verleggen(self):
        with mock.patch.dict(os.environ, {"RESEARCHVAULT_ENV": "/elders/env"}):
            self.assertEqual(importlib.reload(paden).MACHINE_ENV, Path("/elders/env"))
        with mock.patch.dict(os.environ):
            os.environ.pop("RESEARCHVAULT_ENV", None)
            self.assertEqual(importlib.reload(paden).MACHINE_ENV, Path.home() / "bin" / (".researchvault" + "-env"))
        importlib.reload(paden)


class GeenSpoorVanEenMachine(unittest.TestCase):
    # De patronen staan gesplitst, anders vindt de toets zichzelf.
    PATRONEN = [r"/Users/" + r"[a-z]", r"@piet" + r"stam\.nl", r"\b24" + r"775\b",
                # ook geen collectienummer, wachtrij in /tmp of adres van één universiteit
                r"INBOX_ID\s*=\s*" + r"\d", r"/tmp/feedreader-" + r"star", r"idm\.oclc" + r"\.org",
                # en geen sleutel van een collectie: die wordt op naam opgezocht
                r"COLLECTION_KEY\s*=\s*" + r"[\"'][A-Z0-9]{8}"]
    # Het instellingenbestand heeft één adres, in paden.py; nergens anders een eigen kopie van het pad.
    ALLEEN_IN_PADEN = r"\.researchvault" + r"-env"

    def test_geen_vast_pad_adres_of_bibliotheeknummer(self):
        treffers = []
        for pad in sorted([*HIER.glob("*.py"), *(HIER.parent / "tests").glob("*.py")]):
            tekst = pad.read_text(encoding="utf-8")
            for patroon in self.PATRONEN:
                for m in re.finditer(patroon, tekst):
                    regel = tekst.count("\n", 0, m.start()) + 1
                    treffers.append(f"{pad.name}:{regel}")
                if pad.name != "paden.py" and re.search(self.ALLEEN_IN_PADEN, tekst):
                    treffers.append(f"{pad.name}: pad van het instellingenbestand")
        self.assertEqual(treffers, [])


if __name__ == "__main__":
    unittest.main()
