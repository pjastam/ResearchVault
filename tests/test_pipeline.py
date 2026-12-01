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
        self.assertEqual(gedaan, [("index-score.py", 300), ("inbox-drain.py", 900),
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


class Tijdslimiet(unittest.TestCase):
    def test_echte_stap_wordt_afgekapt(self):
        self.assertEqual(pipeline.stap([sys.executable, "-c", "import time; time.sleep(5)"], 0.3), 143)

    def test_exitcode_van_een_echte_stap(self):
        self.assertEqual(pipeline.stap([sys.executable, "-c", "raise SystemExit(4)"], 5), 4)

    def test_onbekende_opdracht(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pipeline.main(["pipeline.py", "x"]), 2)


if __name__ == "__main__":
    unittest.main()
