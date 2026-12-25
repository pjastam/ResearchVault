"""
test_fetch_fulltext.py — tests voor de opschoning van webpagina's.

Draait op kale stdlib (de CI heeft geen pip-install-stap en dus geen trafilatura); de
beslissing zit daarom in `_bruikbaar()` en `snapshot_pad()`, los van de extractie zelf. Het
bestand draagt een hyphen en is niet gewoon importeerbaar; vandaar de importlib-omweg.
"""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "bin"


def _laad():
    sys.path.insert(0, str(SCRIPT_DIR))
    pad = SCRIPT_DIR / "fetch-fulltext.py"
    spec = importlib.util.spec_from_file_location("fetch_fulltext", pad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ff = _laad()


def woorden(n):
    return " ".join(["woord"] * n)


class TestBruikbaar(unittest.TestCase):
    def test_grens(self):
        self.assertEqual(ff._bruikbaar(woorden(74)), "")
        self.assertEqual(len(ff._bruikbaar(woorden(75)).split()), 75)

    def test_niets_gevonden(self):
        self.assertEqual(ff._bruikbaar(None), "")
        self.assertEqual(ff._bruikbaar("  "), "")


class TestExtractie(unittest.TestCase):
    def _met_nep_trafilatura(self, uitkomst):
        nep = types.SimpleNamespace(extract=lambda *a, **k: uitkomst)
        with mock.patch.dict(sys.modules, {"trafilatura": nep}):
            return ff.extract_article_text("<nav>" + woorden(900) + "</nav>")

    def test_kort_artikel_blijft_schoon(self):
        self.assertEqual(len(self._met_nep_trafilatura(woorden(91)).split()), 91)

    def test_mislukte_opschoning_geeft_nooit_de_hele_pagina(self):
        self.assertEqual(self._met_nep_trafilatura(woorden(20)), "")
        self.assertEqual(self._met_nep_trafilatura(None), "")


class TestSnapshotPad(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.map = Path(tmp.name)

    def _bijlage(self, **data):
        return {"key": "BIJL0001", "data": data}

    def test_gekoppeld_bestand(self):
        pad = self.map / "a.html"
        pad.write_text("x")
        self.assertEqual(ff.snapshot_pad(self._bijlage(linkMode="linked_file", path=str(pad)), self.map), pad)

    def test_bestand_in_de_opslag(self):
        pad = self.map / "BIJL0001" / "b.html"
        pad.parent.mkdir()
        pad.write_text("x")
        self.assertEqual(ff.snapshot_pad(self._bijlage(linkMode="imported_url"), self.map), pad)

    def test_geen_bestand(self):
        weg = str(self.map / "weg.html")
        self.assertIsNone(ff.snapshot_pad(self._bijlage(linkMode="linked_file", path=weg), self.map))
        self.assertIsNone(ff.snapshot_pad(self._bijlage(linkMode="linked_file"), self.map))
        self.assertIsNone(ff.snapshot_pad(self._bijlage(linkMode="imported_url"), self.map))


if __name__ == "__main__":
    unittest.main()
