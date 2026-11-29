"""
test_zotero_api.py — tests voor de lokale schrijfweg van zotero_api.

Draait op kale stdlib en zonder netwerk: `urlopen` wordt vervangen, de sleutel komt uit
een tijdelijk configbestand.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
# Een gezette sleutel laat zotero_api de dotenv-import overslaan (zie test_enrich_inbox.py).
os.environ.setdefault("ZOTERO_API_KEY", "test-geen-echte-sleutel")
import zotero_api  # noqa: E402


class _Antwoord:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"{}"


class TestLokaleSchrijfweg(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / "config.json"
        self.verzoeken = []

        def nep_urlopen(req, timeout=None):
            self.verzoeken.append(req)
            return _Antwoord()

        for doel, waarde in (
            ("_MODE", "local"),
            ("_LOCAL_READY", True),  # geen bereikbaarheidscheck: er gaat geen verzoek uit
            ("_LOCAL_CONFIG", self.config),
        ):
            p = mock.patch.object(zotero_api, doel, waarde)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(zotero_api.urllib.request, "urlopen", nep_urlopen)
        p.start()
        self.addCleanup(p.stop)

    def _schrijf_config(self, inhoud):
        self.config.write_text(json.dumps(inhoud))

    def test_schrijven_draagt_sleutel_en_server_id(self):
        self._schrijf_config({"local_api": {"key": "lokaal-geheim", "server_id": "srv-1"}})
        zotero_api.zotero_request("/items/ABCD1234", method="PATCH", data=b"{}",
                                  extra_headers={"If-Unmodified-Since-Version": "7"})
        req = self.verzoeken[0]
        self.assertTrue(req.full_url.startswith("http://localhost:23119/"))
        self.assertEqual(req.get_header("Zotero-api-key"), "lokaal-geheim")
        self.assertEqual(req.get_header("Zotero-server-id"), "srv-1")
        self.assertEqual(req.get_header("If-unmodified-since-version"), "7")

    def test_lezen_stuurt_geen_sleutel_en_leest_de_config_niet(self):
        # Geen configbestand: lezen moet blijven werken zonder autorisatie.
        zotero_api.zotero_request("/items/ABCD1234")
        self.assertEqual(self.verzoeken[0].header_items(), [])

    def test_schrijven_zonder_sleutel_stopt_zonder_verzoek(self):
        for inhoud in (None, {}, {"local_api": {"server_id": "srv-1"}}, {"local_api": None}):
            with self.subTest(inhoud=inhoud):
                if inhoud is None:
                    self.config.unlink(missing_ok=True)
                else:
                    self._schrijf_config(inhoud)
                with mock.patch.object(sys, "stderr"), self.assertRaises(SystemExit) as cm:
                    zotero_api.zotero_request("/items", method="POST", data=b"[]")
                self.assertEqual(cm.exception.code, 1)
                self.assertEqual(self.verzoeken, [])


if __name__ == "__main__":
    unittest.main()
