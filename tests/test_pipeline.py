"""Toetsen voor pipeline.py: volgorde, doorgaan na een fout, tijdslimiet, exitcode 3 en de bewaking op update-db."""

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import pipeline  # noqa: E402

GOED = "Indexing 2 items\nDatabase update completed:\n- Errors: 0\n"


def draai(functie, codes=None, update=(0, GOED)):
    """Draai een fase met nepstappen; geeft (exitcode, aangeroepen scripts, logregels zonder tijdstempel)."""
    codes, gedaan = codes or {}, []

    def nep(opdracht, limiet=None):
        naam = Path(str(opdracht[1])).name
        gedaan.append((naam, limiet))
        return codes.get(naam, 0)

    uit = io.StringIO()
    with mock.patch.object(pipeline, "stap", nep), \
         mock.patch.object(pipeline, "update_db", lambda: update), \
         contextlib.redirect_stdout(uit):
        rc = functie()
    return rc, gedaan, [r[21:] for r in uit.getvalue().splitlines()]


class Aanvoer(unittest.TestCase):
    def test_volgorde_tijdslimieten_en_markeerregels(self):
        rc, gedaan, regels = draai(pipeline.intake)
        self.assertEqual(rc, 0)
        self.assertEqual(gedaan, [("index-score.py", 300), ("inbox-drain.py", 7200),
                                  ("enrich-inbox.py", 600), ("feedreader-score.py", 600)])
        self.assertEqual(regels, [
            "--- 1/6: zotero update-db ---", "--- zotero update-db klaar ---",
            "--- 2/6: enrich-inbox ---", "--- enrich-inbox klaar ---",
            "--- 3/6: feedreader-score ---", "--- feedreader-score klaar ---"])

    def test_een_mislukte_stap_stopt_de_keten_niet(self):
        rc, gedaan, regels = draai(pipeline.intake, {"index-score.py": 1, "inbox-drain.py": 143,
                                                     "enrich-inbox.py": 1, "feedreader-score.py": 1})
        self.assertEqual(rc, 0)
        self.assertEqual(len(gedaan), 4)
        self.assertEqual(sum(r.startswith("WAARSCHUWING: ") for r in regels), 4)
        self.assertIn("WAARSCHUWING: inbox-drain gefaald (exit 143) -- wachtrij en itemlijst niet bijgewerkt", regels)

    def test_exitcode_3_van_het_scoren_komt_naar_buiten(self):
        rc, _, regels = draai(pipeline.intake, {"feedreader-score.py": 3})
        self.assertEqual(rc, 3)
        self.assertIn("WAARSCHUWING: feedreader-score afgekapt/gefaald (exit 3), wordt overgeslagen", regels)

    def test_logregel_heeft_tijdstempel_en_twee_spaties(self):
        uit = io.StringIO()
        with contextlib.redirect_stdout(uit):
            pipeline.log("x")
        self.assertRegex(uit.getvalue(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  x\n$")


class Leerloop(unittest.TestCase):
    def test_fout_is_een_waarschuwing(self):
        rc, gedaan, regels = draai(pipeline.learn, {"feedreader-learn.py": 1})
        self.assertEqual((rc, gedaan), (0, [("feedreader-learn.py", None)]))
        self.assertEqual(regels, ["--- 6/6: feedreader-learn ---",
                                  "WAARSCHUWING: feedreader-learn gefaald (exit 1), wordt overgeslagen",
                                  "--- feedreader-learn klaar ---"])

    def test_vangnet_alleen_na_een_geslaagde_leerloop(self):
        rc, gedaan, regels = draai(pipeline.learn, {"selectie-gemist.py": 1})
        self.assertEqual((rc, gedaan), (0, [("feedreader-learn.py", None), ("selectie-gemist.py", 300)]))
        self.assertIn("WAARSCHUWING: selectie-gemist gefaald (exit 1), wordt de volgende keer opnieuw geprobeerd", regels)


class BewakingUpdateDb(unittest.TestCase):
    def test_vier_uitkomsten(self):
        o = pipeline.oordeel_update_db
        self.assertIsNone(o(0, GOED))
        self.assertIn("gefaald (exit 1)", o(1, GOED))
        self.assertIn("patroon verouderd", o(0, "iets anders\n"))
        self.assertIn("meldt - Errors: 12 terwijl exit 0 was", o(0, GOED.replace("Errors: 0", "Errors: 12")))


class UitvoerUpdateDb(unittest.TestCase):
    def test_uitvoer_komt_byte_gelijk_door(self):
        # een voortgangsbalk schrijft \r; die mag geen regelovergang worden
        ruw = b"10%\r50%\r100%\nDatabase update completed:\n- Errors: 0\n"
        uit = io.BytesIO()
        rc, tekst = pipeline.update_db(
            [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({ruw!r})"], uit)
        self.assertEqual((rc, uit.getvalue()), (0, ruw))
        self.assertIsNone(pipeline.oordeel_update_db(rc, tekst))


class AdresUpdateDb(unittest.TestCase):
    def test_omgeving_kan_aanbieder_en_adres_niet_omzetten(self):
        vuil = {"OLLAMA_BASE_URL": "http://elders:1", "OPENAI_API_KEY": "x", "ZOTERO_EMBEDDING_MODEL": "openai", "BLIJFT": "ja"}
        uit = io.BytesIO()
        toon = "import os; print(sorted((k, os.environ[k]) for k in os.environ if k in %r))" % sorted([*vuil, "NO_PROXY"])
        with mock.patch.dict(pipeline.os.environ, vuil):
            rc, _ = pipeline.update_db([sys.executable, "-c", toon], uit)
        # het adres staat er uitdrukkelijk in: wat gezet is, vult zotero-mcp niet meer aan uit een andere bron
        verwacht = [("BLIJFT", "ja"), ("NO_PROXY", "localhost,127.0.0.1,::1"), ("OLLAMA_BASE_URL", "http://localhost:11434")]
        self.assertEqual((rc, uit.getvalue().strip().decode()), (0, repr(verwacht)))

    def test_afwijkende_instelling_start_niets(self):
        def afwijkend():
            raise pipeline.feedreader_embed.EmbedderConfigFout("adres wijst niet naar deze machine")
        fout = io.StringIO()
        with mock.patch.object(pipeline.feedreader_embed, "lees_model_uit_config", afwijkend), \
             mock.patch.object(pipeline.subprocess, "Popen", side_effect=AssertionError("gestart")), \
             contextlib.redirect_stderr(fout):
            rc, tekst = pipeline.update_db()
        self.assertEqual((rc, tekst), (126, ""))
        self.assertIn("geweigerd", fout.getvalue())
        self.assertIn("gefaald (exit 126)", pipeline.oordeel_update_db(rc, tekst))

    def test_model_dat_elders_draait_start_niets(self):
        def elders(naam):
            raise pipeline.feedreader_embed.EmbedderConfigFout("model draait niet op deze machine")
        with mock.patch.object(pipeline.feedreader_embed, "lees_model_uit_config", lambda: "m"), \
             mock.patch.object(pipeline.feedreader_embed, "eis_model_hier", elders), \
             mock.patch.object(pipeline.subprocess, "Popen", side_effect=AssertionError("gestart")), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.update_db(), (126, ""))


class Tijdslimiet(unittest.TestCase):
    def test_echte_stap_wordt_afgekapt(self):
        self.assertEqual(pipeline.stap([sys.executable, "-c", "import time; time.sleep(5)"], 0.3), 143)

    def test_exitcode_van_een_echte_stap(self):
        self.assertEqual(pipeline.stap([sys.executable, "-c", "raise SystemExit(4)"], 5), 4)

    def test_onbekende_opdracht(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(["pipeline.py", "x"]), 2)


class Droogloop(unittest.TestCase):
    def test_toont_de_vijf_stappen_en_start_niets(self):
        uit = io.StringIO()
        with mock.patch.object(pipeline.subprocess, "run", side_effect=AssertionError("gestart")), \
             mock.patch.object(pipeline.subprocess, "Popen", side_effect=AssertionError("gestart")), \
             mock.patch.object(pipeline, "DROOG", True), contextlib.redirect_stdout(uit):
            rc = pipeline.intake()
        zou = [r for r in uit.getvalue().splitlines() if r.startswith("  would run: ")]
        self.assertEqual((rc, len(zou)), (0, 5))
        self.assertIn("update-db --fulltext", zou[0])
        self.assertIn("feedreader-score.py", zou[4])
        self.assertNotIn("WAARSCHUWING", uit.getvalue())

    def test_vlag_alleen_bij_intake_en_learn(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(["pipeline.py", "check", "--dry-run"]), 2)
            self.assertEqual(pipeline.main(["pipeline.py", "intake", "--nep"]), 2)


class Installatiecontrole(unittest.TestCase):
    def controle(self, python, feeds, instellingen=None, model=None):
        uit = io.StringIO()
        with mock.patch.object(pipeline.paden, "PYTHON", Path(python)), \
             mock.patch.object(pipeline.paden, "FEEDS_FILE", Path(feeds)), \
             mock.patch.object(pipeline.paden, "instelling", lambda n: (instellingen or {}).get(n, "")), \
             mock.patch.object(pipeline.feedreader_embed, "lees_model_uit_config", model or (lambda: "m")), \
             mock.patch.object(pipeline.urllib.request, "urlopen", side_effect=OSError), \
             contextlib.redirect_stdout(uit):
            return pipeline.check(), uit.getvalue().splitlines()

    def test_lege_machine_noemt_alleen_wat_ontbreekt(self):
        def geen_model():
            raise pipeline.feedreader_embed.EmbedderConfigFout("geen configuratie")
        rc, regels = self.controle("/nergens/python3", "/nergens/feeds.txt", model=geen_model)
        vereist = [r for r in regels if r.startswith("MISSING")]
        self.assertEqual((rc, len(vereist), regels[-1]), (1, 3, "3 required part(s) missing."))
        self.assertTrue(all(r.startswith(("MISSING", "optional")) for r in regels[:-1]))

    def test_alles_aanwezig_geeft_nul(self):
        # deze Python heeft de pakketten niet; ontbrekende vereiste pakketten moeten dan wel tellen
        rc, regels = self.controle(sys.executable, __file__)
        ontbrekend = [r for r in regels if r.startswith("MISSING")]
        self.assertTrue(all("package " in r for r in ontbrekend))
        self.assertEqual(rc, 1 if ontbrekend else 0)


if __name__ == "__main__":
    unittest.main()
