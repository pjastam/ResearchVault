"""
test_feedreader_server.py — tests voor de padbeveiliging van de feedreader-server.

Draait op kale stdlib (de CI heeft geen pip-install-stap). Het bestand draagt een
hyphen en is dus niet gewoon importeerbaar; vandaar de importlib-omweg, net als in
backfill-scout.py.
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


def _laad():
    pad = Path(__file__).resolve().parent.parent / "bin" / "feedreader-server.py"
    spec = importlib.util.spec_from_file_location("feedreader_server", pad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


srv = _laad()


class TestVeiligPad(unittest.TestCase):
    """Regressietests tegen padtraversal.

    Zonder deze toets gaf `GET /../buiten.xml` een HTTP 200 op een bestand buiten de
    serveermap, ook via de publieke Tailscale-Funnel.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.basis = Path(self.tmp.name) / "serve"
        self.basis.mkdir()
        (self.basis / "filtered-tv.xml").write_text("<feed/>")
        (self.basis / "sub").mkdir()
        (self.basis / "sub" / "diep.xml").write_text("<feed/>")
        # het bestand dat niet mag lekken: één niveau boven de serveermap
        (Path(self.tmp.name) / "buiten.xml").write_text("<geheim/>")

    def tearDown(self):
        self.tmp.cleanup()

    # ── wat er door moet ──────────────────────────────────────────────────────

    def test_gewoon_bestand(self):
        self.assertEqual(srv.veilig_pad(self.basis, "/filtered-tv.xml"),
                         (self.basis / "filtered-tv.xml").resolve())

    def test_submap(self):
        self.assertEqual(srv.veilig_pad(self.basis, "/sub/diep.xml"),
                         (self.basis / "sub" / "diep.xml").resolve())

    def test_dubbele_slash_blijft_binnen(self):
        # lstrip("/") maakt hier een relatief pad van; blijft dus in de serveermap
        self.assertIsNotNone(srv.veilig_pad(self.basis, "//filtered-tv.xml"))

    def test_niet_bestaand_pad_binnen_de_map_is_toegestaan(self):
        # bestaan is de zorg van de aanroeper; deze functie oordeelt alleen over ligging
        self.assertIsNotNone(srv.veilig_pad(self.basis, "/bestaat-niet.xml"))

    # ── wat er tegen moet worden gehouden ─────────────────────────────────────

    def test_traversal_wordt_geweigerd(self):
        self.assertIsNone(srv.veilig_pad(self.basis, "/../buiten.xml"))

    def test_diepe_traversal_wordt_geweigerd(self):
        self.assertIsNone(srv.veilig_pad(self.basis, "/../../../../etc/passwd.xml"))

    def test_percent_gecodeerde_traversal_wordt_geweigerd(self):
        # zonder unquote glipt deze vorm erlangs
        self.assertIsNone(srv.veilig_pad(self.basis, "/%2e%2e/buiten.xml"))
        self.assertIsNone(srv.veilig_pad(self.basis, "/..%2fbuiten.xml"))

    def test_traversal_die_terugkomt_is_toegestaan(self):
        # /sub/../filtered-tv.xml wijst nog steeds naar binnen
        self.assertIsNotNone(srv.veilig_pad(self.basis, "/sub/../filtered-tv.xml"))

    def test_symlink_naar_buiten_wordt_geweigerd(self):
        link = self.basis / "ontsnapping.xml"
        link.symlink_to(Path(self.tmp.name) / "buiten.xml")
        self.assertIsNone(srv.veilig_pad(self.basis, "/ontsnapping.xml"))

    def test_serveermap_zelf_is_geen_bestand(self):
        self.assertIsNone(srv.veilig_pad(self.basis, "/"))

    def test_nulbyte_wordt_geweigerd(self):
        self.assertIsNone(srv.veilig_pad(self.basis, "/filtered%00.xml"))



class TestScoreSnapshot(unittest.TestCase):
    """Tests tegen een stil mislukte scoretabel.

    De server draaide `index-score.py` zelf; draait hij onder een account dat ChromaDB
    niet kan openen (die wordt read-write geopend), dan mislukt dat. De oude code toetste
    `returncode == 0` en liet de scoretabel anders leeg — de pagina gaf dus HTTP 200 met
    ongescoorde items en niemand merkte het. Deze tests bewaken dat elke faalvorm een
    eigen, herkenbare status oplevert in plaats van "stilletjes geen scores".
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pad = Path(self.tmp.name) / "inbox-scores.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _schrijf(self, payload):
        self.pad.write_text(json.dumps(payload), encoding="utf-8")

    def test_geldige_snapshot(self):
        self._schrijf({
            "generated_at": "2026-09-26T15:11:54+00:00",
            "items": [
                {"key": "AAAA1111", "score": 73, "label": "🟢"},
                {"key": "BBBB2222", "score": 41, "label": "🟡"},
            ],
        })
        scores, wanneer, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "ok")
        self.assertEqual(wanneer, "2026-09-26T15:11:54+00:00")
        self.assertEqual(scores["AAAA1111"]["score"], 73)
        self.assertEqual(set(scores), {"AAAA1111", "BBBB2222"})

    def test_ontbrekend_bestand_is_geen_lege_scoretabel(self):
        # Het onderscheid dat de oude code niet maakte: "nog geen snapshot" is iets
        # anders dan "alle items scoren nul".
        scores, wanneer, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "ontbreekt")
        self.assertEqual(scores, {})
        self.assertIsNone(wanneer)

    def test_corrupte_json(self):
        self.pad.write_text("{items: [", encoding="utf-8")
        _, _, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "onleesbaar")

    def test_json_zonder_items_sleutel(self):
        # Een half geschreven of oud-formaat bestand mag niet als geldig doorgaan.
        self._schrijf({"generated_at": "2026-09-26T15:11:54+00:00"})
        _, _, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "onleesbaar")

    def test_kale_lijst_is_het_oude_formaat_en_telt_niet(self):
        # Vóór 26 sep 2026 gaf index-score --json een kale lijst. Die vorm hoort hier
        # als onleesbaar te gelden, niet stilzwijgend als nul scores.
        self._schrijf([{"key": "AAAA1111", "score": 73}])
        _, _, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "onleesbaar")

    def test_item_zonder_score_blijft_in_de_tabel(self):
        # index-score neemt items zonder embedding op met score None; die horen mee te
        # komen, zodat de pagina ze onderaan kan tonen in plaats van ze te verzwijgen.
        self._schrijf({
            "generated_at": "2026-09-26T15:11:54+00:00",
            "items": [{"key": "CCCC3333", "score": None, "label": None}],
        })
        scores, _, status = srv.lees_score_snapshot(self.pad)
        self.assertEqual(status, "ok")
        self.assertIsNone(scores["CCCC3333"]["score"])


class TestWachtrij(unittest.TestCase):
    """De server legt verzoeken neer en leest momentopnamen; meer niet."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.map = Path(self.tmp.name)
        srv._in_wachtrij.clear()

    def tearDown(self):
        srv._in_wachtrij.clear()
        self.tmp.cleanup()

    def test_regel_draagt_alleen_handeling_sleutel_en_tijd(self):
        q = self.map / "q.jsonl"
        srv.zet_in_wachtrij("go", "AAAAAAAA", q)
        regel = json.loads(q.read_text())
        self.assertEqual(set(regel), {"op", "key", "ts"})
        self.assertEqual((regel["op"], regel["key"]), ("go", "AAAAAAAA"))

    def test_regels_worden_toegevoegd_niet_overschreven(self):
        q = self.map / "q.jsonl"
        srv.zet_in_wachtrij("go", "AAAAAAAA", q)
        srv.zet_in_wachtrij("nogo", "BBBBBBBB", q)
        self.assertEqual(len(q.read_text().splitlines()), 2)

    def test_neergelegd_verzoek_is_pending_tot_de_verwerker_het_oppakt(self):
        srv.zet_in_wachtrij("summarize", "AAAAAAAA", self.map / "q.jsonl")
        jobs = self.map / "jobs.json"
        self.assertEqual(srv.lees_jobs(jobs)["jobs"]["sum_AAAAAAAA"]["status"], "pending")
        jobs.write_text(json.dumps({"jobs": {"sum_AAAAAAAA": {
            "status": "done", "updated": 9999999999}}}))
        self.assertEqual(srv.lees_jobs(jobs)["jobs"]["sum_AAAAAAAA"]["status"], "done")
        self.assertEqual(srv._in_wachtrij, {})

    def test_oude_status_verdringt_een_nieuw_verzoek_niet(self):
        jobs = self.map / "jobs.json"
        jobs.write_text(json.dumps({"jobs": {"AAAAAAAA": {"status": "error", "updated": 1}}}))
        srv.zet_in_wachtrij("go", "AAAAAAAA", self.map / "q.jsonl")
        self.assertEqual(srv.lees_jobs(jobs)["jobs"]["AAAAAAAA"]["status"], "pending")

    def test_jobs_van_gisteren_tellen_niet_mee(self):
        import time as _t
        jobs = self.map / "jobs.json"
        jobs.write_text(json.dumps({"jobs": {
            "OUD00000": {"status": "done", "updated": _t.time() - srv._JOB_VENSTER - 60},
            "NIEUW000": {"status": "done", "updated": _t.time()}}}))
        self.assertEqual(set(srv.lees_jobs(jobs)["jobs"]), {"NIEUW000"})

    def test_verversen_is_geen_job(self):
        srv.zet_in_wachtrij("refresh", "", self.map / "q.jsonl")
        self.assertEqual(srv.lees_jobs(self.map / "jobs.json")["jobs"], {})

    def test_stuk_statusbestand_klapt_niet(self):
        jobs = self.map / "jobs.json"
        jobs.write_text("{half")
        self.assertEqual(srv.lees_jobs(jobs), {"jobs": {}, "paused": None})

    def test_pauze_komt_mee(self):
        jobs = self.map / "jobs.json"
        jobs.write_text(json.dumps({"jobs": {}, "paused": {"reden": "rem"}}))
        self.assertEqual(srv.lees_jobs(jobs)["paused"], {"reden": "rem"})


class TestInboxAlleenTailnet(unittest.TestCase):
    """De Funnel komt altijd van loopback binnen; daar horen de inbox-routes niet te werken."""

    def test_loopback_wordt_geweigerd(self):
        for ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "127.0.0.53"):
            self.assertFalse(srv.inbox_toegestaan(ip, via_loopback=False), ip)

    NETTEN = srv.lees_netten("100.64.0.0/10, fd7a:115c:a1e0::/48")

    def test_alleen_ingestelde_netten_mogen(self):
        for ip in ("100.64.0.1", "fd7a:115c:a1e0::1", "::ffff:100.64.0.1"):
            self.assertTrue(srv.inbox_toegestaan(ip, via_loopback=False, netten=self.NETTEN), ip)
        for ip in ("192.168.1.20", "10.0.0.5", "fe80::1%en0", "203.0.113.9"):
            self.assertFalse(srv.inbox_toegestaan(ip, via_loopback=False, netten=self.NETTEN), ip)

    def test_zonder_instelling_is_de_inbox_dicht(self):
        self.assertEqual(srv.lees_netten(""), [])
        for ip in ("100.64.0.1", "192.168.1.20"):
            self.assertFalse(srv.inbox_toegestaan(ip, via_loopback=False, netten=[]), ip)

    def test_loopback_blijft_dicht_ook_als_het_in_de_lijst_staat(self):
        netten = srv.lees_netten("127.0.0.0/8 ::1/128 0.0.0.0/0")
        for ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            self.assertFalse(srv.inbox_toegestaan(ip, via_loopback=False, netten=netten), ip)

    def test_onleesbaar_bereik_stopt_de_server(self):
        with self.assertRaises(SystemExit):
            srv.lees_netten("100.64.0.0/10, geen-net")

    def test_onleesbaar_adres_wordt_geweigerd(self):
        self.assertFalse(srv.inbox_toegestaan("geen-adres", via_loopback=False))

    def test_testinstantie_mag_loopback(self):
        self.assertTrue(srv.inbox_toegestaan("127.0.0.1", via_loopback=True))

    def test_welke_paden_inbox_zijn(self):
        for pad in ("/inbox", "/api/inbox/items", "/api/inbox/go", "/api/inbox"):
            self.assertTrue(srv._is_inbox_pad(pad), pad)
        for pad in ("/filtered-webpage.xml", "/action", "/article/abc", "/", "/inbox.html"):
            self.assertFalse(srv._is_inbox_pad(pad), pad)


class TestItemlijst(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pad = Path(self.tmp.name) / "inbox-items.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_geldige_lijst(self):
        self.pad.write_text(json.dumps({"generated_at": "2026-11-13T12:00:00+01:00",
                                        "items": [{"key": "AAAAAAAA"}]}))
        items, wanneer, status = srv.lees_itemlijst(self.pad)
        self.assertEqual((len(items), status), (1, "ok"))
        self.assertTrue(wanneer)

    def test_lege_inbox_is_ok(self):
        self.pad.write_text(json.dumps({"generated_at": "x", "items": []}))
        self.assertEqual(srv.lees_itemlijst(self.pad)[2], "ok")

    def test_ontbrekend_bestand_is_geen_lege_inbox(self):
        self.assertEqual(srv.lees_itemlijst(self.pad), ([], None, "ontbreekt"))

    def test_stukke_of_verkeerde_vorm(self):
        for inhoud in ("{half", "[]", json.dumps({"items": "geen lijst"}), json.dumps({"x": 1})):
            self.pad.write_text(inhoud)
            self.assertEqual(srv.lees_itemlijst(self.pad)[2], "onleesbaar", inhoud)


class TestGeenZotero(unittest.TestCase):
    """De server mag geen proces meer starten en geen Zotero-script meer kennen."""

    def test_geen_subprocess_en_geen_zoteroscripts(self):
        bron = (Path(__file__).resolve().parent.parent / "bin" / "feedreader-server.py").read_text()
        for verboden in ("import subprocess", "zotero-inbox.py", "zotero-remove-from-inbox.py",
                         "build-zotero-bundle.py", "attach-transcript.py", "summarize_item.py",
                         "ZOTERO_ACCESS", "wiki_backend"):
            self.assertNotIn(verboden, bron)


if __name__ == "__main__":
    unittest.main()
