"""
test_inbox_drain.py — tests voor de verwerker van de inbox-wachtrij.

De wachtrij wordt gevuld door een publiek bereikbare server; deze tests bewaken vooral wat de
verwerker *niet* doet: niets met een sleutel buiten `_inbox`, niets met velden uit het verzoek,
en geen onbegrensde reeks No-go's. Draait op kale stdlib; Zotero-aanroepen zijn geïnjecteerd.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace


def _laad():
    pad = Path(__file__).resolve().parent.parent / "bin" / "inbox-drain.py"
    spec = importlib.util.spec_from_file_location("inbox_drain", pad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


drain = _laad()

INBOX = {
    "AAAAAAAA": {"key": "AAAAAAAA", "title": "Echte titel", "type": "journalArticle",
                 "author": "Jansen", "year": "2024", "tags": [], "url": "", "abstract": "Kort."},
    "BBBBBBBB": {"key": "BBBBBBBB", "title": "Video", "type": "videoRecording",
                 "author": "", "year": "", "tags": [], "url": "", "abstract": ""},
}


def regel(op, key="AAAAAAAA", **extra):
    return json.dumps({"op": op, "key": key, **extra})


class TestValideer(unittest.TestCase):
    def test_geldige_handelingen(self):
        verzoeken, afgewezen = drain.valideer(
            [regel("go"), regel("nogo"), regel("summarize"), regel("refresh", key="")])
        self.assertEqual(verzoeken, [("go", "AAAAAAAA"), ("nogo", "AAAAAAAA"),
                                     ("summarize", "AAAAAAAA"), ("refresh", "")])
        self.assertEqual(afgewezen, 0)

    def test_alleen_op_en_key_tellen(self):
        verzoeken, _ = drain.valideer([regel("go", title="verzonnen", url="http://kwaad", cmd="rm")])
        self.assertEqual(verzoeken, [("go", "AAAAAAAA")])

    def test_afgewezen_vormen(self):
        fout = ["geen json", "[]", '"tekst"', "42", regel("delete"), regel("go", key="../../etc"),
                regel("go", key="aaaaaaaa"), regel("go", key="AAAAAAAAA"), regel("go", key=None),
                json.dumps({"key": "AAAAAAAA"})]
        verzoeken, afgewezen = drain.valideer(fout)
        self.assertEqual(verzoeken, [])
        self.assertEqual(afgewezen, len(fout))

    def test_ontdubbelt_per_handeling_en_sleutel(self):
        verzoeken, _ = drain.valideer([regel("nogo"), regel("nogo"), regel("go")])
        self.assertEqual(verzoeken, [("nogo", "AAAAAAAA"), ("go", "AAAAAAAA")])

    def test_plafond(self):
        regels = [regel("nogo", key=f"{i:08d}") for i in range(drain.MAX_REGELS + 50)]
        verzoeken, afgewezen = drain.valideer(regels)
        self.assertEqual(len(verzoeken), drain.MAX_REGELS)
        self.assertEqual(afgewezen, 50)


class MetMap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.map = Path(self.tmp.name)
        self.aanroepen = []
        self.pushes = []
        self.antwoorden = {}          # script → (returncode, stdout-dict)
        self.inbox = dict(INBOX)
        self.ingest_uitkomst = {"status": "ok"}
        self.starts = []
        self.zotero_start_lukt = False

    def tearDown(self):
        self.tmp.cleanup()

    def _draai(self, script, *args, mode, timeout):
        self.aanroepen.append((script, args, mode))
        code, uit = self.antwoorden.get(script, (0, {"status": "ok"}))
        return SimpleNamespace(returncode=code, stdout=json.dumps(uit), stderr="")

    def verwerker(self, **kw):
        return drain.Verwerker(
            draai=self._draai, inbox=lambda: self.inbox,
            ingest=lambda pad: self.ingest_uitkomst,
            push=lambda titel, bericht: self.pushes.append((titel, bericht)),
            start_zotero=lambda: self.starts.append(1) or self.zotero_start_lukt,
            jobs_pad=self.map / "jobs.json", items_pad=self.map / "items.json",
            removals_pad=self.map / "removals.jsonl", held_pad=self.map / "held.jsonl", **kw)

    def jobs(self):
        return json.loads((self.map / "jobs.json").read_text())["jobs"]

    def scripts(self):
        return [a[0] for a in self.aanroepen]


class TestSamenvattenCacheId(MetMap):
    """Video en podcast: de verwerker geeft de sleutel van de transcript-cache mee."""

    VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"
    AFLEVERING = "http://podcast.example/show/aflevering-1"

    def setUp(self):
        super().setUp()
        p = mock.patch.object(drain, "TRANSCRIPT_CACHE_DIR", self.map)
        p.start()
        self.addCleanup(p.stop)

    def _item(self, soort, url):
        self.inbox = {"BBBBBBBB": {**INBOX["BBBBBBBB"], "type": soort, "url": url}}

    def _cache_id(self):
        self.verwerker().verwerk([("summarize", "BBBBBBBB")])
        args = self.aanroepen[0][1]
        return args[args.index("--type") + 1], args[args.index("--cache-id") + 1]

    def test_video_geeft_het_videonummer_mee(self):
        self._item("videoRecording", self.VIDEO)
        (self.map / "abcdefghijk.json").write_text("{}")
        self.assertEqual(self._cache_id(), ("youtube", "abcdefghijk"))

    def test_podcast_vindt_de_cache_ook_onder_het_andere_schema(self):
        import hashlib
        md5 = hashlib.md5(self.AFLEVERING.replace("http://", "https://").encode()).hexdigest()
        self._item("podcast", self.AFLEVERING)
        (self.map / f"podcast_{md5}.json").write_text("{}")
        self.assertEqual(self._cache_id(), ("podcast", md5))

    def test_zonder_cache_een_fout_en_geen_script(self):
        for soort, url in (("podcast", self.AFLEVERING), ("videoRecording", self.VIDEO),
                           ("videoRecording", "https://example.org/geen-video"), ("podcast", "")):
            self._item(soort, url)
            self.verwerker().verwerk([("summarize", "BBBBBBBB")])
            self.assertEqual(self.jobs()["sum_BBBBBBBB"]["status"], "error")
        self.assertEqual(self.aanroepen, [])


class TestWachtrij(MetMap):
    def test_lezen_leegt_de_wachtrij(self):
        q = self.map / "q.jsonl"
        q.write_text(regel("go") + "\n" + regel("nogo") + "\n")
        self.assertEqual(len(drain.leeg_wachtrij(q)), 2)
        self.assertEqual(q.read_text(), "")
        self.assertEqual(drain.leeg_wachtrij(q), [])

    def test_ontbrekende_wachtrij(self):
        self.assertEqual(drain.leeg_wachtrij(self.map / "bestaat-niet.jsonl"), [])


class TestVertrouwensgrens(MetMap):
    def test_sleutel_buiten_inbox_doet_niets(self):
        v = self.verwerker()
        telling = v.verwerk([("nogo", "ZZZZZZZZ"), ("go", "ZZZZZZZZ"), ("summarize", "ZZZZZZZZ")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(telling["niet_in_inbox"], 3)
        self.assertEqual(self.jobs()["nogo_ZZZZZZZZ"]["status"], "error")

    def test_samenvatten_neemt_metadata_uit_zotero(self):
        self.verwerker().verwerk([("summarize", "AAAAAAAA")])
        script, args, mode = self.aanroepen[0]
        self.assertEqual(script, "summarize_item.py")
        self.assertIn("Echte titel", args)
        self.assertEqual(args[args.index("--type") + 1], "paper")
        self.assertEqual(self.jobs()["sum_AAAAAAAA"]["status"], "done")

    def _eerst_dicht(self):
        """Een inbox die pas antwoordt nadat Zotero is gestart."""
        def inbox():
            if not self.starts:
                raise RuntimeError("geen Zotero")
            return self.inbox
        return inbox

    def test_verzoek_start_zotero_als_het_dicht_is(self):
        self.zotero_start_lukt = True
        v = self.verwerker()
        v.haal_inbox = self._eerst_dicht()
        v.verwerk([("nogo", "AAAAAAAA")])
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.scripts(), ["zotero-remove-from-inbox.py"])

    def test_lege_wachtrij_start_zotero_niet(self):
        self.zotero_start_lukt = True
        v = self.verwerker()
        v.haal_inbox = self._eerst_dicht()
        self.assertFalse(v.schrijf_itemlijst())
        self.assertEqual(self.starts, [])
        self.assertTrue(v.schrijf_itemlijst(starten=True))

    def test_zotero_onbereikbaar_geeft_zichtbare_fout(self):
        def kapot():
            raise RuntimeError("geen Zotero")
        v = self.verwerker()
        v.haal_inbox = kapot
        v.verwerk([("go", "AAAAAAAA")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(self.jobs()["AAAAAAAA"]["error"], "Zotero is not reachable")


class TestNogoEnRem(MetMap):
    def _vul_log(self, n, op="nogo", leeftijd=0):
        with (self.map / "removals.jsonl").open("a") as f:
            for i in range(n):
                f.write(json.dumps({"key": f"{i:08d}", "op": op, "ts": time.time() - leeftijd}) + "\n")

    def test_nogo_verwijdert_en_logt(self):
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        self.assertEqual(self.scripts(), ["zotero-remove-from-inbox.py"])
        self.assertEqual(self.aanroepen[0][2], "auto")
        log = [json.loads(r) for r in (self.map / "removals.jsonl").read_text().splitlines()]
        self.assertEqual([(r["key"], r["op"]) for r in log], [("AAAAAAAA", "nogo")])

    def test_mislukte_verwijdering_logt_niet(self):
        self.antwoorden["zotero-remove-from-inbox.py"] = (1, {})
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        self.assertFalse((self.map / "removals.jsonl").exists())
        self.assertEqual(self.jobs()["nogo_AAAAAAAA"]["status"], "error")

    def test_rem_houdt_nogos_vast(self):
        self._vul_log(drain.REM_AANTAL)
        v = self.verwerker()
        telling = v.verwerk([("nogo", "AAAAAAAA"), ("nogo", "BBBBBBBB")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(telling["vastgehouden"], 2)
        self.assertEqual(len((self.map / "held.jsonl").read_text().splitlines()), 2)
        self.assertEqual(len(self.pushes), 1)
        self.assertNotIn("AAAAAAAA", self.pushes[0][1])
        self.assertTrue(json.loads((self.map / "jobs.json").read_text())["paused"])

    def test_rem_laat_go_en_samenvatten_door(self):
        self._vul_log(drain.REM_AANTAL)
        self.antwoorden["build-zotero-bundle.py"] = (0, {"status": "ok", "path": "vault/raw/x.md"})
        self.verwerker().verwerk([("nogo", "BBBBBBBB"), ("summarize", "AAAAAAAA"), ("go", "AAAAAAAA")])
        self.assertIn("summarize_item.py", self.scripts())
        self.assertIn("build-zotero-bundle.py", self.scripts())

    def test_oude_en_go_verwijderingen_tellen_niet(self):
        self._vul_log(drain.REM_AANTAL, leeftijd=drain.REM_VENSTER + 60)
        self._vul_log(drain.REM_AANTAL, op="go")
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        self.assertEqual(self.scripts(), ["zotero-remove-from-inbox.py"])

    def test_pauze_blijft_tot_vrijgave_en_pusht_een_keer(self):
        self._vul_log(drain.REM_AANTAL)
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        (self.map / "removals.jsonl").write_text("")      # het venster is voorbij
        self.verwerker().verwerk([("nogo", "BBBBBBBB")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(len(self.pushes), 1)

    def test_vrijgeven_voert_alsnog_uit(self):
        self._vul_log(drain.REM_AANTAL)
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        self.assertEqual(self.verwerker().geef_vrij(uitvoeren=True), 1)
        self.assertEqual(self.scripts(), ["zotero-remove-from-inbox.py"])
        self.assertIsNone(json.loads((self.map / "jobs.json").read_text())["paused"])
        self.assertEqual((self.map / "held.jsonl").read_text(), "")

    def test_weggooien_voert_niets_uit(self):
        self._vul_log(drain.REM_AANTAL)
        self.verwerker().verwerk([("nogo", "AAAAAAAA")])
        self.assertEqual(self.verwerker().geef_vrij(uitvoeren=False), 1)
        self.assertEqual(self.aanroepen, [])
        self.assertNotIn("nogo_AAAAAAAA", self.jobs())


class TestGo(MetMap):
    def setUp(self):
        super().setUp()
        self.antwoorden["build-zotero-bundle.py"] = (0, {"status": "ok", "path": "vault/raw/x.md"})

    def test_paper_bouwt_ingest_en_verwijdert(self):
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        self.assertEqual(self.scripts(), ["build-zotero-bundle.py", "zotero-remove-from-inbox.py"])
        self.assertEqual(self.aanroepen[0][2], "auto")
        self.assertEqual(self.jobs()["AAAAAAAA"]["status"], "done")

    def test_gemarkeerde_bundel_rondt_af_met_melding(self):
        self.ingest_uitkomst = {"status": "skipped", "reason": "confidential"}
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        job = self.jobs()["AAAAAAAA"]
        self.assertEqual((job["status"], job["wiki"]), ("done", "skipped: tagged confidential"))
        self.assertEqual(self.scripts()[-1], "zotero-remove-from-inbox.py")

    def test_zonder_titel_start_niets(self):
        self.inbox["AAAAAAAA"] = {**INBOX["AAAAAAAA"], "title": "  "}
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(self.jobs()["AAAAAAAA"]["status"], "error")

    def test_av_zonder_url_start_niets(self):
        self.verwerker().verwerk([("go", "BBBBBBBB")])
        self.assertEqual(self.aanroepen, [])
        self.assertEqual(self.jobs()["BBBBBBBB"]["status"], "error")

    def test_av_haakt_eerst_het_transcript_aan(self):
        self.inbox["BBBBBBBB"] = {**INBOX["BBBBBBBB"], "url": "https://youtu.be/abcdefghijk"}
        self.verwerker().verwerk([("go", "BBBBBBBB")])
        self.assertEqual(self.scripts()[:2], ["attach-transcript.py", "build-zotero-bundle.py"])
        self.assertEqual([a[2] for a in self.aanroepen[:2]], ["auto", "auto"])

    def test_mislukt_transcript_stopt_de_go(self):
        self.inbox["BBBBBBBB"] = {**INBOX["BBBBBBBB"], "url": "https://youtu.be/abcdefghijk"}
        self.antwoorden["attach-transcript.py"] = (1, {"status": "error"})
        self.verwerker().verwerk([("go", "BBBBBBBB")])
        self.assertEqual(self.scripts(), ["attach-transcript.py"])
        self.assertEqual(self.jobs()["BBBBBBBB"]["status"], "error")

    def test_lege_bundle_blijft_in_inbox(self):
        self.antwoorden["build-zotero-bundle.py"] = (0, {"status": "leeg", "woorden": 2, "hint": "h"})
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        self.assertEqual(self.scripts(), ["build-zotero-bundle.py"])
        self.assertIn("Empty bundle (2 words)", self.jobs()["AAAAAAAA"]["error"])

    def test_ingest_fout_verwijdert_niet(self):
        self.ingest_uitkomst = {"status": "error", "error": "olw faalde"}
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        self.assertNotIn("zotero-remove-from-inbox.py", self.scripts())
        self.assertEqual(self.jobs()["AAAAAAAA"]["error"], "olw faalde")

    def test_niet_ondersteunde_ingest_blijft_in_inbox(self):
        self.ingest_uitkomst = {"status": "unsupported", "reason": "r", "hint": "doe dit"}
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        self.assertNotIn("zotero-remove-from-inbox.py", self.scripts())
        self.assertEqual(self.jobs()["AAAAAAAA"]["hint"], "doe dit")

    def test_mislukte_verwijdering_laat_done_staan(self):
        self.antwoorden["zotero-remove-from-inbox.py"] = (1, {})
        self.verwerker().verwerk([("go", "AAAAAAAA")])
        job = self.jobs()["AAAAAAAA"]
        self.assertEqual(job["status"], "done")
        self.assertIn("removal_error", job)


class TestDroogEnLijst(MetMap):
    def test_droog_telt_en_laat_alles_staan(self):
        q = self.map / "q.jsonl"
        inhoud = "\n".join([regel("go"), regel("nogo"), regel("refresh", key=""), "geen json"]) + "\n"
        q.write_text(inhoud)
        self.assertEqual(drain.droogloop(q), {"status": "droog", "go": 1, "nogo": 1, "summarize": 0, "select": 0,
                                              "refresh": 1, "afgewezen": 1})
        self.assertEqual(q.read_text(), inhoud)
        self.assertEqual([p.name for p in self.map.iterdir()], ["q.jsonl"])
        self.assertEqual(drain.droogloop(self.map / "bestaat-niet")["go"], 0)

    def test_main_droog_neemt_geen_slot_en_maakt_geen_verwerker(self):
        with mock.patch.object(sys, "argv", ["inbox-drain.py", "--droog"]), \
             mock.patch.object(drain, "QUEUE", self.map / "q.jsonl"), \
             mock.patch.object(drain, "neem_slot", side_effect=AssertionError), \
             mock.patch.object(drain, "Verwerker", side_effect=AssertionError), \
             mock.patch("builtins.print"):
            self.assertEqual(drain.main(), 0)

    def test_itemlijst_heeft_tijdstempel_en_items(self):
        self.assertTrue(self.verwerker().schrijf_itemlijst())
        data = json.loads((self.map / "items.json").read_text())
        self.assertEqual({it["key"] for it in data["items"]}, set(INBOX))
        self.assertTrue(data["generated_at"])
        self.assertEqual(os.stat(self.map / "items.json").st_mode & 0o777, 0o644)

    def test_storing_laat_de_vorige_lijst_staan(self):
        v = self.verwerker()
        v.schrijf_itemlijst()
        voor = (self.map / "items.json").read_text()

        def kapot():
            raise RuntimeError("geen Zotero")
        v.haal_inbox = kapot
        self.assertFalse(v.schrijf_itemlijst())
        self.assertEqual((self.map / "items.json").read_text(), voor)

    def test_oude_jobs_verdwijnen(self):
        (self.map / "jobs.json").write_text(json.dumps({"jobs": {
            "OUD": {"status": "done", "updated": time.time() - drain.JOB_BEWAARTIJD - 60},
            "NIEUW": {"status": "done", "updated": time.time()}}}))
        self.assertEqual(set(self.verwerker().staat["jobs"]), {"NIEUW"})


class TestSlot(MetMap):
    def test_tweede_verwerker_krijgt_het_slot_niet(self):
        slot = self.map / "slot"
        self.assertTrue(drain.neem_slot(slot))
        self.assertFalse(drain.neem_slot(slot))
        drain.geef_slot_vrij(slot)
        self.assertTrue(drain.neem_slot(slot))

    def test_slot_van_dood_proces_wordt_overgenomen(self):
        slot = self.map / "slot"
        slot.mkdir()
        (slot / "pid").write_text("999999")
        self.assertTrue(drain.neem_slot(slot))


class TestGecachteAudio(unittest.TestCase):
    """Regressietests bij gemiste podcast-transcripten.

    Een podcastaflevering die als itemType `webpage` in Zotero staat, glipte langs
    de transcript-gate en strandde daarna op een lege bundle.
    """

    # Een aflevering-URL die als `webpage` binnenkomt.
    OMNY = ("https://omny.fm/shows/een-podcast/"
            "001-een-aflevering")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self._origineel = drain.TRANSCRIPT_CACHE_DIR
        drain.TRANSCRIPT_CACHE_DIR = self.cache

    def tearDown(self):
        drain.TRANSCRIPT_CACHE_DIR = self._origineel
        self.tmp.cleanup()

    def _schrijf_cache(self, url, **velden):
        import hashlib as _h
        naam = f"podcast_{_h.md5(url.encode()).hexdigest()}.json"
        (self.cache / naam).write_text(json.dumps(velden), encoding="utf-8")

    def test_cache_met_audio_url_telt_als_audio(self):
        self._schrijf_cache(self.OMNY, audio_url="https://traffic.omny.fm/d/clips/x.mp3",
                            text="show notes")
        self.assertTrue(drain._heeft_gecachete_audio(self.OMNY))

    def test_geen_cache_geen_bewijs(self):
        # Een bron die niet in de feedlijst staat heeft geen cache-entry.
        self.assertFalse(drain._heeft_gecachete_audio("http://www.aireport.nl/podcast/s/x"))

    def test_cache_zonder_audio_url_telt_niet(self):
        # Alleen show notes, geen enclosure → geen bewijs van een downloadbaar bestand.
        self._schrijf_cache(self.OMNY, text="alleen show notes")
        self.assertFalse(drain._heeft_gecachete_audio(self.OMNY))

    def test_lege_audio_url_telt_niet(self):
        self._schrijf_cache(self.OMNY, audio_url="")
        self.assertFalse(drain._heeft_gecachete_audio(self.OMNY))

    def test_lege_url(self):
        self.assertFalse(drain._heeft_gecachete_audio(""))

    def test_stukke_json_klapt_niet(self):
        import hashlib as _h
        naam = f"podcast_{_h.md5(self.OMNY.encode()).hexdigest()}.json"
        (self.cache / naam).write_text("{niet: geldig", encoding="utf-8")
        self.assertFalse(drain._heeft_gecachete_audio(self.OMNY))

    def test_andere_url_deelt_de_cache_niet(self):
        # Een paper met een URL mag nooit een treffer geven.
        self._schrijf_cache(self.OMNY, audio_url="https://traffic.omny.fm/d/clips/x.mp3")
        self.assertFalse(drain._heeft_gecachete_audio("https://doi.org/10.1234/abcd"))


class TestMelding(unittest.TestCase):
    def test_start_de_ingestelde_opdracht_met_titel_en_bericht(self):
        with mock.patch.object(drain.paden, "instelling", return_value="/pad/meld"), \
             mock.patch.object(drain.subprocess, "run") as run:
            run.return_value.returncode = 0
            drain._push("T", "B")
        self.assertEqual(run.call_args.args[0], ["/pad/meld", "T", "B"])

    def test_zonder_instelling_een_logregel_en_geen_opdracht(self):
        with mock.patch.object(drain.paden, "instelling", return_value=""), \
             mock.patch.object(drain.subprocess, "run") as run, \
             mock.patch.object(drain, "_log") as log:
            drain._push("T", "B")
        run.assert_not_called()
        self.assertIn("T | B", log.call_args.args[0])

    def test_een_kapotte_opdracht_stopt_de_verwerking_niet(self):
        with mock.patch.object(drain.paden, "instelling", return_value="/bestaat/niet"), \
             mock.patch.object(drain, "_log") as log:
            drain._push("T", "B")
        self.assertIn("melding mislukt", log.call_args.args[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
