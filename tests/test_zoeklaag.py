"""Toetsen voor zoeklaag.py: het slot op de intake-index, en geen titel of tekst op het scherm.

Alles op verzonnen bestanden met een nagebootst model; geen Ollama, geen echte Zotero. De toetsen met
een echte Chroma-index draaien alleen onder de Python van zotero-mcp en worden elders overgeslagen."""

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN))
import zoeklaag  # noqa: E402

MET_ZOTERO_MCP = importlib.util.find_spec("zotero_mcp") is not None
WOORDEN = ("appel", "peer", "fiets")


def vector(tekst: str) -> list[float]:
    """Nagebootst model: telt drie woorden en maakt de lengte 1, zoals Ollama."""
    v = [tekst.lower().count(w) + 0.01 for w in WOORDEN]
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


VOORBEELD = BIN.parent / "vaktermen.example.toml"


class Basis(unittest.TestCase):
    def setUp(self):
        tijdelijk = tempfile.TemporaryDirectory()
        self.addCleanup(tijdelijk.cleanup)
        self.vault = Path(tijdelijk.name) / "vault"
        (self.vault / "wiki" / "sources").mkdir(parents=True)
        (self.vault / "raw" / "notes").mkdir(parents=True)
        for doel, naam, waarde in ((zoeklaag, "MAP", self.vault / ".zoeklaag"), (zoeklaag.paden, "VAULT", self.vault),
                                   (zoeklaag.paden, "VAKTERMEN_FILE", VOORBEELD)):
            p = mock.patch.object(doel, naam, waarde)
            p.start()
            self.addCleanup(p.stop)


class Slot(Basis):
    def test_nieuw_bestand_wijst_naar_eigen_map_model_en_deze_machine(self):
        s = json.loads(zoeklaag.instellingen().read_text())["semantic_search"]
        self.assertEqual(s["persist_directory"], str(self.vault / ".zoeklaag" / "chroma_db"))
        self.assertEqual(s["embedding_config"], {"model_name": "bge-m3", "base_url": "http://localhost:11434"})

    def test_stand_van_zotero_mcp_in_het_bestand_mag(self):
        pad = zoeklaag.instellingen()
        d = json.loads(pad.read_text())
        d["semantic_search"]["last_sync_versions"] = {"0": 5}
        d["semantic_search"]["reranker"] = {"enabled": False}
        pad.write_text(json.dumps(d))
        self.assertEqual(zoeklaag.instellingen(), pad)

    def test_afwijking_of_onleesbaar_bestand_weigert(self):
        pad = zoeklaag.instellingen()
        goed = json.loads(pad.read_text())["semantic_search"]
        zonder_map = {k: v for k, v in goed.items() if k != "persist_directory"}
        for slecht in ("geen json", "[]", "{}", json.dumps({"semantic_search": zonder_map}),
                       json.dumps({"semantic_search": {**goed, "embedding_config": {"model_name": "ander"}}}),
                       json.dumps({"semantic_search": {**goed, "collection_keys": ["X"]}}),
                       json.dumps({"semantic_search": {**goed, "reranker": {"enabled": True}}})):
            with self.subTest(slecht[:30]):
                pad.write_text(slecht)
                with self.assertRaises(zoeklaag.Weigering):
                    zoeklaag.instellingen()


class Paginas(Basis):
    def test_alleen_goedgekeurde_paginas_en_gepromote_notities(self):
        w = self.vault / "wiki"
        (w / "Goed.md").write_text("---\ntitle: 'Goede titel'\nstatus: published\n---\ntekst")
        (w / "Concept.md").write_text("---\nstatus: draft\n---\ntekst")
        (w / "index.md").write_text("---\nstatus: published\n---\ntekst")
        (w / "onderwerpen").mkdir()
        (w / "onderwerpen" / "Goed.md").write_text("---\ntitle: Onderwerp\nstatus: published\n---\ntekst")
        (w / "onderwerpen" / "Concept.md").write_text("---\nstatus: concept\n---\ntekst")
        (w / "sources" / "Bron.md").write_text("---\nstatus: published\n---\ntekst")
        (self.vault / "raw" / "Bundel.md").write_text("bundel")
        (self.vault / "raw" / "notes" / "Notitie.md").write_text("zonder kop")
        p = zoeklaag.paginas(self.vault)
        self.assertEqual([t for _, t, _ in p["wiki"]], ["Goede titel"])
        self.assertEqual([t for _, t, _ in p["onderwerp"]], ["Onderwerp"])
        self.assertEqual([t for _, t, _ in p["notitie"]], ["Notitie"])


class BestePerBron(unittest.TestCase):
    def test_een_treffer_per_bron_met_cosinus(self):
        r = zoeklaag.beste_per_bron([("A#3", 0.2, {"title": "x"}, "t"), ("A#1", 0.4, {}, "u"), ("B#0", 1.0, {}, "v")], 10)
        self.assertEqual([(t["sleutel"], t["stuk"]) for t in r], [("A", 3), ("B", 0)])
        dubbel = zoeklaag.beste_per_bron([("A#0", 0.2, {}, "zelfde"), ("B#0", 0.2, {}, "zelfde")], 10)
        self.assertEqual([t["sleutel"] for t in dubbel], ["A"])
        self.assertAlmostEqual(r[0]["score"], 0.9)


LIJST = ("Jansen, A. B., & Smit, C. (2011). Appel. Tijdschrift, 12(3), 45-67. https://doi.org/10.1000/x1\n"
         "Bakker D, Visser EF (2015) Appel. Journal 8(2):101-119. doi:10.1000/x2\n") * 3


class Literatuurlijst(unittest.TestCase):
    def test_lijst_wel_en_alinea_met_verwijzingen_niet(self):
        self.assertTrue(zoeklaag.is_literatuurlijst(LIJST))
        self.assertFalse(zoeklaag.is_literatuurlijst(
            "Eerder onderzoek (Jansen & Smit, 2011; Bakker et al., 2015) laat zien dat de prijs daalt als het aanbod "
            "toeneemt. In 2019 was dat effect kleiner, vermoedelijk door nieuwe regels voor de markt. " * 3))
        self.assertFalse(zoeklaag.is_literatuurlijst(""))


class ExacteTermen(unittest.TestCase):
    def test_alleen_dubbele_aanhalingstekens(self):
        self.assertEqual(zoeklaag.exacte_termen('wat zegt “Van der Lee” over "NZa" in foto\'s?'), ("Van der Lee", "NZa"))
        self.assertEqual(zoeklaag.exacte_termen("Arrow's theorem 'x' \"\""), ())

    def test_heel_woord_en_hoofdletters(self):
        b = zoeklaag.bevat_alle
        self.assertTrue(b(("REM",))("de REM-methode"))
        self.assertFalse(b(("REM",))("rem of REMARK"))
        self.assertTrue(b(("passende zorg",))("Passende\nzorg"))
        self.assertFalse(b(("a.b",))("axb"))
        self.assertFalse(b(("appel", "peer"))("appel"))
        self.assertTrue(b(())(None))


class Auteur(unittest.TestCase):
    def test_auteur_uit_de_vraag_en_niet_naar_de_vertaler(self):
        z = zoeklaag.zonder_auteur
        self.assertEqual(z('wat vindt "NZa" auteur:Jansen?'), ('wat vindt "NZa" ?', ("jansen",)))
        self.assertEqual(z('Author: “De Vries” why'), ("why", ("de vries",)))
        self.assertEqual(z("welke auteur schrijft dit"), ("welke auteur schrijft dit", ()))
        with mock.patch.object(zoeklaag, "vertaal", return_value="why") as vertaal, \
                mock.patch.object(zoeklaag, "vraag_na", return_value="why"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(zoeklaag.in_beide_talen("waarom auteur:Jansen"), ["waarom auteur:Jansen", "why"])
        vertaal.assert_called_once_with("waarom")


class BeideTalen(Basis):
    def test_om_en_om_op_plek_en_elke_bron_een_keer(self):
        def t(sleutel, tekst):
            return {"sleutel": sleutel, "tekst": tekst}
        nl, en = [t("A", "1"), t("B", "2"), t("C", "3")], [t("X", "4"), t("A", "5"), t("Y", "2")]
        self.assertEqual([r["sleutel"] for r in zoeklaag.om_en_om([nl, en], 10)], ["A", "X", "B", "C"])
        self.assertEqual([r["sleutel"] for r in zoeklaag.om_en_om([nl, en], 2)], ["A", "X"])
        self.assertEqual(zoeklaag.om_en_om([nl], 10), nl)
        self.assertEqual(zoeklaag.om_en_om([], 10), [])

    def test_vertaalopdracht_bevat_vaktermen_en_blijft_op_deze_machine(self):
        with mock.patch.object(zoeklaag.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = io.StringIO('{"response": " a\\nb "}')
            self.assertEqual(zoeklaag.vertaal("mijn vraag"), "a b")
        verzoek = opener.return_value.open.call_args.args[0]
        self.assertTrue(verzoek.full_url.startswith("http://localhost:11434/"))
        opdracht = json.loads(verzoek.data)["prompt"]
        self.assertIn("risicoverevening = risk equalization\n", opdracht)
        self.assertTrue(opdracht.endswith("mijn vraag"))

    def test_taal_op_gewone_woorden(self):
        for vraag, verwacht in (("Wat is het effect van de appel op de fiets?", "nl"), ("What does the abbreviation ABC mean?", "en"),
                                ("What solution does Van der Peer propose for the apple?", "en"), ("appel", None),
                                ("Is de risk adjuster nodig?", "nl"), ("How does risk equalization work in the Netherlands?", "en")):
            self.assertEqual(zoeklaag.taal(vraag), verwacht, vraag)
        self.assertFalse(zoeklaag.TAALWOORDEN["nl"] & zoeklaag.TAALWOORDEN["en"])

    def test_vertaalopdracht_noemt_een_richting_en_draait_de_vaktermen_mee(self):
        opdrachten = []

        def open_(verzoek, timeout):
            opdrachten.append(json.loads(verzoek.data)["prompt"])
            return io.BytesIO(b'{"response": "x"}')
        with mock.patch.object(zoeklaag.urllib.request, "build_opener", return_value=SimpleNamespace(open=open_)):
            for vraag in ("Wat is de appel?", "What is the apple?", "appel"):
                zoeklaag.vertaal(vraag)
        nl, en, onbekend = opdrachten
        self.assertIn("van het Nederlands naar het Engels.", nl)
        self.assertIn("risicoverevening = risk equalization\n", nl)
        self.assertIn("van het Engels naar het Nederlands.", en)
        self.assertNotIn("van het Nederlands naar het Engels", en)
        self.assertIn("risk equalization = risicoverevening\n", en)
        self.assertIn(", of van het Engels naar het Nederlands.", onbekend)

    def test_vaktermen_eerste_vertaling_telt_en_een_foute_lijst_stopt(self):
        pad = self.vault / "vaktermen.toml"
        goed = '[[equivalent]]\ncanoniek = "Appel"\nook = ["Goudrenet"]\nen = ["apple", "pome"]\n[[equivalent]]\ncanoniek = "NZa"\nen = ["NZA"]\n'
        with mock.patch.object(zoeklaag.paden, "VAKTERMEN_FILE", pad):
            with self.assertRaisesRegex(zoeklaag.Weigering, "vaktermen.example.toml"):
                zoeklaag.vaktermen()
            pad.write_text(goed)
            self.assertEqual(zoeklaag.vaktermen(), [("appel, goudrenet", "apple"), ("NZa", "NZA")])
            for inhoud, melding in (("", "geen begrippen"), (goed + "GEHEIM x = 1\n", r"niet te lezen \(regel 8\)"), ("equivalent = 3", "niet te lezen"),
                                    ("equivalent = [3]", "niet te lezen"), (goed.replace('["NZA"]', "[]"), "begrip 2"),
                                    (goed.replace('["NZA"]', '"NZA"'), "begrip 2"), (goed.replace('"NZa"', '""'), "begrip 2"),
                                    (goed.replace('canoniek = "Appel"\n', ""), "begrip 1")):
                with self.subTest(inhoud):
                    pad.write_text(inhoud)
                    with self.assertRaisesRegex(zoeklaag.Weigering, melding) as fout:
                        zoeklaag.vaktermen()
                    self.assertNotIn("GEHEIM", str(fout.exception))
                    with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(zoeklaag.Weigering):
                        zoeklaag.in_beide_talen("vraag")   # niet stil verder zonder vertaling

    def test_vertaling_nagekeken_leeg_of_mislukt(self):
        for uitkomst, antwoord, verwacht in ((["question"], "better question", ["vraag", "better question"]),
                                             (["question"], "", ["vraag"]),
                                             (OSError("GEHEIM"), "typed", ["vraag", "typed"])):
            with self.subTest(verwacht), contextlib.redirect_stdout(io.StringIO()) as scherm, \
                    mock.patch.object(zoeklaag, "vertaal", side_effect=uitkomst), \
                    mock.patch.object(zoeklaag, "vraag_na", return_value=antwoord) as na:
                self.assertEqual(zoeklaag.in_beide_talen("vraag"), verwacht)
                na.assert_called_once_with("" if isinstance(uitkomst, OSError) else "question")
                self.assertNotIn("GEHEIM", scherm.getvalue())


class Scherm(Basis):
    def test_uitvoer_en_foutmelding_van_een_bibliotheek_blijven_van_het_scherm(self):
        code = ("import os, sys; from pathlib import Path; import zoeklaag\n"
                "zoeklaag.MAP = Path(sys.argv[1])\n"
                "def stuk(toon, limiet):\n"
                "    toon('aantal 1'); print('GEHEIM'); os.system('echo GEHEIM; echo GEHEIM >&2')\n"
                "    raise ValueError('GEHEIM')\n"
                "zoeklaag.bijwerken = stuk\nsys.exit(zoeklaag.main(['bijwerken']))")
        r = subprocess.run([sys.executable, "-c", code, str(self.vault / ".zoeklaag")], capture_output=True,
                           text=True, env={**os.environ, "PYTHONPATH": str(BIN)})
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("GEHEIM", r.stdout + r.stderr)
        self.assertIn("aantal 1", r.stdout)
        self.assertIn("ValueError", r.stdout)
        self.assertIn("GEHEIM", (self.vault / ".zoeklaag" / "logboek.txt").read_text())

    def test_leesbare_uitslag_maakt_tekens_onschadelijk(self):
        zoeklaag.MAP.mkdir()
        zoeklaag.schrijf_uitslag(["<b>vraag", "<i>question"], {"wiki": [{"sleutel": "p1", "score": 0.5, "stuk": 0, "link": "file:///x",
                                                       "titel": "<script>", "tekst": "a<b"}]})
        h = (zoeklaag.MAP / "uitslag.html").read_text()
        self.assertNotIn("<script>", h)
        self.assertNotIn("<i>", h)
        self.assertIn("&lt;i&gt;question", h)
        self.assertIn("a&lt;b", h)


    def test_waarschuwing_alleen_bij_zwakke_treffers(self):
        zoeklaag.MAP.mkdir()
        for score, zwak in ((0.52, True), (0.55, False), (None, True)):
            t = {"sleutel": "A", "score": score, "stuk": 0, "link": "x", "titel": "t", "tekst": "a"}
            zoeklaag.schrijf_uitslag(["vraag"], {"bibliotheek": [t] if score else []})
            h = (zoeklaag.MAP / "uitslag.html").read_text()
            self.assertIn("niet per se het antwoord", h)
            self.assertEqual("Zwakke treffers" in h, zwak)


class Leesbaar(unittest.TestCase):
    def test_opmaakresten_verdwijnen_en_woorden_blijven(self):
        r = zoeklaag.leesbaar("# Kop\n\n|a|b|\n|---|---|\n||x|\n\n- risk adjust- ment, in- en uitstroom")
        self.assertEqual(r, "Kop\n\na · b · x\n\nrisk adjustment, in- en uitstroom")

    def test_kern_op_betekenis_kiest_per_treffer_de_best_passende_zinnen(self):
        vulling = "Een zin. Nog een zin. Weer een zin. "
        a = {"sleutel": "A", "tekst": vulling + "De appel is rijp. " + vulling}
        b = {"sleutel": "B", "tekst": vulling + "Een fiets staat buiten. " + vulling}
        leeg = {"sleutel": "C", "tekst": ""}
        zoeklaag.kern_op_betekenis([a, b, leeg], [vector("appel"), vector("fiets")], lambda t: [vector(x) for x in t])
        self.assertIn("appel", a["kern"])
        self.assertIn("fiets", b["kern"])
        self.assertNotIn("kern", leeg)
        zoeklaag.kern_op_betekenis([], [vector("appel")], None)

    def test_kern_kiest_de_zinnen_bij_de_vraag(self):
        tekst = "Een. Twee. Drie. Vier. Doelmatigheid stijgt. Zes. Zeven."
        self.assertIn("Doelmatigheid stijgt.", zoeklaag.kern(tekst, "wat doet doelmatigheid?"))
        self.assertLessEqual(len(zoeklaag.kern("woord " * 500, "x")), 452)
        self.assertEqual(zoeklaag.kern("", "x"), "")


@unittest.skipUnless(MET_ZOTERO_MCP, "alleen onder de Python van zotero-mcp")
class EchteIndex(Basis):
    """Echte Chroma en de echte klasse van zotero-mcp; alleen het model is nagebootst."""

    def setUp(self):
        super().setUp()
        from zotero_mcp.embeddings.providers.ollama import OllamaEmbeddingFunction
        p = mock.patch.object(OllamaEmbeddingFunction, "_embed_batch",
                              lambda _zelf, teksten, is_query=False: [vector(t) for t in teksten])
        p.start()
        self.addCleanup(p.stop)
        zoeklaag.instellingen()

        self.bestanden = self.vault / "opslag"
        self.bestanden.mkdir()
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            "CREATE TABLE items(itemID, key); CREATE TABLE deletedItems(itemID);"
            "CREATE TABLE itemAttachments(itemID, parentItemID, path, contentType);")
        self.addCleanup(self.db.close)
        self.lezer = SimpleNamespace(_get_connection=lambda: self.db, _read_zotero_ft_cache=lambda s: "",
                                     _resolve_attachment_path=lambda s, p: self.bestanden / p)

    def bijlage(self, nr, sleutel, naam, tekst, ouder=None, soort="text/plain"):
        self.db.execute("INSERT INTO items VALUES(?, ?)", (nr, sleutel))
        self.db.execute("INSERT INTO itemAttachments VALUES(?, ?, ?, ?)", (nr, ouder, naam, soort))
        if tekst is not None:
            (self.bestanden / naam).write_text(tekst)

    def werk_bij(self):
        from zotero_mcp.semantic_search import split_into_passages
        return zoeklaag.werk_los_bij(self.lezer, zoeklaag.open_index(zoeklaag.LOS), split_into_passages)

    def test_losse_bijlagen_nieuw_gewijzigd_en_verdwenen(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel. " * 2000)
        self.bijlage(2, "BBBB2222", "b.txt", "peer")
        self.bijlage(3, "CCCC3333", "c.txt", "fiets", ouder=1)   # hoort bij een item
        self.bijlage(4, "DDDD4444", "d.txt", None)               # bestand ontbreekt
        t = self.werk_bij()
        self.assertEqual((t["gevonden"], t["bijgewerkt"], t["zonder tekst"], t["fouten"]), (3, 2, 1, 0))
        self.assertEqual(self.werk_bij()["ongewijzigd"], 2)

        (self.bestanden / "a.txt").write_text("appel")           # korter: oude stukken moeten weg
        self.db.execute("DELETE FROM itemAttachments WHERE itemID = 2")
        t = self.werk_bij()
        self.assertEqual((t["bijgewerkt"], t["verwijderd"]), (1, 1))
        self.assertEqual(zoeklaag.open_index(zoeklaag.LOS).collection.get()["ids"], ["AAAA1111#0"])

    def lijst(self, **oordelen):
        (zoeklaag.MAP / zoeklaag.OORDELEN).write_text(json.dumps(oordelen))

    def test_lijst_onleesbaar_weigert_en_ontbrekend_is_leeg(self):
        self.assertEqual(zoeklaag.liever_zotero(), set())
        self.lijst(AAAA1111="zotero", BBBB2222="blijft")
        self.assertEqual(zoeklaag.liever_zotero(), {"AAAA1111"})
        for inhoud in ("{", "[]"):
            (zoeklaag.MAP / zoeklaag.OORDELEN).write_text(inhoud)
            with self.assertRaises(zoeklaag.Weigering):
                zoeklaag.liever_zotero()

    def omgeving(self, zotero):
        """Echte zotero-mcp op een echte (verzonnen) Zotero-database is te veel; dit bootst alleen de keuze per item na."""
        import zotero_mcp.cli
        import zotero_mcp.local_db
        import zotero_mcp.semantic_search as sem
        import zotero_mcp.utils
        self.gelezen = []
        toets = self

        class Lezer:
            _get_connection = staticmethod(lambda: toets.db)
            _read_zotero_ft_cache = staticmethod(zotero.get)
            _resolve_attachment_path = staticmethod(lambda s, p: toets.bestanden / p)
            _resolve_extraction_target = staticmethod(lambda i: (Path("x.pdf"), f"PDF{i}"))
            _extract_fulltext_for_item = lambda zelf, i, k=None: ("peer " * 900, "pdf")  # noqa: E731
            close = staticmethod(lambda: None)

        def update_database(**_):
            index, lezer = zoeklaag.open_index(), Lezer()
            for i, sleutel in enumerate(("ITEM0000", "ITEM1111")):
                nu = index.get_document_metadata(sleutel)
                if nu and nu["attachment_keys"] == f"PDF{i}":     # dezelfde voorwaarde als in zotero-mcp
                    continue
                toets.gelezen.append(sleutel)
                tekst, bron = lezer._extract_fulltext_for_item(i, sleutel)
                delen = [s[0] for s in sem.split_into_passages(tekst, 1500, 200, 99)]
                index.upsert_documents(delen, [
                    {"parent_item_key": sleutel, "chunk_index": n, "attachment_keys": f"PDF{i}", "fulltext_source": bron,
                     **({"page": 1} if bron == "pdf" else {})} for n in range(len(delen))],
                    [f"{sleutel}#{n}" for n in range(len(delen))])
                index.prune_item_chunks(sleutel, len(delen))
            return {}

        for doel, naam, waarde in ((zotero_mcp.local_db, "LocalZoteroReader", Lezer),
                                   (zotero_mcp.cli, "setup_zotero_environment", lambda: None),
                                   (zotero_mcp.utils, "is_local_mode", lambda: True),
                                   (sem, "create_semantic_search", lambda _: SimpleNamespace(update_database=update_database))):
            p = mock.patch.object(doel, naam, waarde)
            p.start()
            self.addCleanup(p.stop)

    def draai(self, *opdracht):
        uit = io.StringIO()
        regels = []
        with contextlib.redirect_stdout(uit):
            code = getattr(zoeklaag, opdracht[0])(regels.append, *opdracht[1:])
        return code, "\n".join(regels)

    def stand(self):
        uit = {}
        for naam, veld in (("zotero_library", "fulltext_source"), (zoeklaag.LOS, "tekstbron")):
            r = zoeklaag.open_index(naam).collection.get(include=["metadatas", "documents"])
            for id_, m, tekst in zip(r["ids"], r["metadatas"], r["documents"]):
                uit[id_] = (m[veld], m.get("page"), "appel" in tekst)
        return uit

    def test_omzetten_alleen_van_de_lijst_blijft_staan_en_is_terug_te_draaien(self):
        self.omgeving({"PDF0": "appel " * 100, "PDF1": "appel", "AAAA1111": "appel", "BBBB2222": "appel"})
        self.bijlage(1, "AAAA1111", "a.txt", "peer " * 900)
        self.bijlage(2, "BBBB2222", "b.txt", "peer")
        self.assertEqual(self.draai("bijwerken")[0], 0)
        voor = self.stand()
        self.assertEqual({v[0] for v in voor.values()}, {"pdf", "gewoon"})
        self.assertGreater(len(voor), 4)

        self.lijst(PDF0="zotero", PDF1="blijft", AAAA1111="zotero")
        self.gelezen.clear()
        self.draai("bijwerken")                       # de batch zet uit zichzelf niets om
        self.assertEqual((self.gelezen, self.stand()), ([], voor))

        code, scherm = self.draai("omzetten", 1)
        self.assertEqual((code, self.gelezen), (0, ["ITEM0000"]))
        self.assertIn("om te zetten 2, in deze ronde 1", scherm)
        code, scherm = self.draai("omzetten")
        self.assertIn("omgezet 1 van 1", scherm)
        na = self.stand()
        self.assertEqual({k: v for k, v in na.items() if v[2]},
                         {"ITEM0000#0": ("zotero-lijst", None, True), "AAAA1111#0": ("zotero-lijst", None, True)})
        self.assertEqual(na["BBBB2222#0"], voor["BBBB2222#0"])
        self.assertFalse({"ITEM0000#1", "AAAA1111#1"} & set(na))

        self.gelezen.clear()
        self.draai("bijwerken")
        self.assertEqual((self.gelezen, self.stand()), ([], na))
        self.assertIn("om te zetten 0", self.draai("omzetten")[1])

        self.lijst()
        self.assertEqual(self.draai("omzetten")[0], 0)
        self.assertEqual(self.stand(), voor)

    def test_zonder_tekst_bij_zotero_blijft_de_eigen_tekst_en_wordt_dat_gemeld(self):
        self.omgeving({})
        self.draai("bijwerken")
        voor = self.stand()
        self.lijst(PDF0="zotero")
        code, scherm = self.draai("omzetten")
        self.assertEqual((code, self.stand()), (1, voor))
        self.assertIn("omgezet 0 van 1; niet gelukt: ITEM0000", scherm)

    def test_de_onderdelen_van_zotero_mcp_waarop_het_omzetten_leunt(self):
        import inspect
        from zotero_mcp import semantic_search
        from zotero_mcp.local_db import LocalZoteroReader
        self.assertEqual(list(inspect.signature(LocalZoteroReader._extract_fulltext_for_item).parameters),
                         ["self", "item_id", "item_key"])
        for naam in ("_resolve_extraction_target", "_read_zotero_ft_cache"):
            self.assertTrue(callable(getattr(LocalZoteroReader, naam)))
        self.assertIn("self._extract_fulltext_for_item(", inspect.getsource(LocalZoteroReader.extract_fulltext_for_items))
        self.assertIn('existing_metadata.get("attachment_keys") != att_keys', inspect.getsource(semantic_search))
        with zoeklaag.tekst_volgens_lijst(LocalZoteroReader, {"A"}):
            lezer = SimpleNamespace(_resolve_extraction_target=lambda i: (Path("x"), "A"), _read_zotero_ft_cache=lambda s: "tekst")
            self.assertEqual(LocalZoteroReader._extract_fulltext_for_item(lezer, 1), ("tekst", zoeklaag.VIA_LIJST))
        self.assertEqual(LocalZoteroReader._extract_fulltext_for_item.__name__, "_extract_fulltext_for_item")

    def test_plaatje_en_word_bestand_worden_niet_als_tekst_gelezen(self):
        self.bijlage(1, "AAAA1111", "a.png", "ruis", soort="image/png")
        self.bijlage(2, "BBBB2222", "b.docx", "ruis",
                     soort="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        t = self.werk_bij()
        self.assertEqual((t["bijgewerkt"], t["zonder tekst"], t["fouten"]), (0, 2, 0))

    def test_zoeken_toont_sleutels_en_scores_maar_geen_titel_of_tekst(self):
        self.bijlage(1, "AAAA1111", "geheimenaam.txt", "appel geheimetekst")
        self.bijlage(2, "BBBB2222", "geheimeander.txt", "fiets geheimetekst")
        self.werk_bij()
        zoeklaag.open_index().upsert_documents(["peer geheimetekst"], [{"title": "geheimetitel"}], ["EEEE5555#0"])
        (self.vault / "wiki" / "onderwerpen").mkdir()
        for map_ in ("wiki", "wiki/onderwerpen"):
            (self.vault / map_ / "Geheimpagina.md").write_text("---\nstatus: published\n---\nappel geheimetekst")
        vraag = self.vault / "vraag.txt"
        vraag.write_text("appel geheimevraag\n")
        r = io.StringIO()

        @contextlib.contextmanager
        def scherm():
            yield lambda *a: print(*a, file=r)
        with mock.patch.object(zoeklaag, "alles_naar_logboek", scherm), \
                mock.patch.object(zoeklaag, "vertaal", side_effect=AssertionError("vraag uit een bestand: niet vertalen")):
            self.assertEqual(zoeklaag.main(["zoek", "--vraag", str(vraag)]), 0)
        self.assertNotIn("geheim", r.getvalue().lower())
        regels = [x.split("\t") for x in r.getvalue().splitlines() if "\t" in x][1:]
        los = [x for x in regels if x[0] == "los"]
        self.assertEqual([x[1] for x in los], ["AAAA1111", "BBBB2222"])
        self.assertGreater(float(los[0][2]), 0.99)
        self.assertEqual({x[0] for x in regels}, {"bibliotheek", "los", "wiki", "onderwerp"})
        self.assertIn("geheimetitel", (zoeklaag.MAP / "uitslag.html").read_text())

    def test_literatuurlijst_staat_apart_en_bron_met_gewoon_stuk_niet_dubbel(self):
        self.bijlage(1, "AAAA1111", "a.txt", LIJST)
        self.bijlage(2, "BBBB2222", "b.txt", "appel peer fiets")
        self.werk_bij()
        index = zoeklaag.open_index(zoeklaag.LOS)
        index.upsert_documents([LIJST + "x"], [{"title": "b"}], ["BBBB2222#1"])
        regels = []
        zoeklaag.zoek(regels.append, ["appel"], 10)
        self.assertEqual([r.split("\t")[:2] for r in regels if r.startswith("los")],
                         [["los", "BBBB2222"], ["los-lijst", "AAAA1111"]])
        h = (zoeklaag.MAP / "uitslag.html").read_text()
        self.assertIn("nog 1 bron via een literatuurlijst", h)
        self.assertEqual(h.count("<details>"), h.count("</details>"))
        self.assertEqual(h.count("<h2>"), 5)

    def test_losse_bijlage_met_zelfde_stuk_als_de_bibliotheek_valt_weg(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel")
        self.bijlage(2, "BBBB2222", "b.txt", "appel peer")
        self.werk_bij()
        stuk = zoeklaag.open_index(zoeklaag.LOS).collection.get(ids=["AAAA1111#0"])["documents"][0]
        zoeklaag.open_index().upsert_documents([stuk], [{"title": "t"}], ["EEEE5555#0"])
        regels = []
        zoeklaag.zoek(regels.append, ["appel"], 1)   # de volgende schuift op
        self.assertEqual([r.split("\t")[:2] for r in regels if r.startswith(("bib", "los"))],
                         [["bibliotheek", "EEEE5555"], ["los", "BBBB2222"]])

    def test_dubbele_bijlage_komt_niet_terug_via_haar_literatuurlijst(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel")
        self.werk_bij()
        los = zoeklaag.open_index(zoeklaag.LOS)
        los.upsert_documents([LIJST], [{"title": "a"}], ["AAAA1111#1"])
        stuk = los.collection.get(ids=["AAAA1111#0"])["documents"][0]
        zoeklaag.open_index().upsert_documents([stuk, LIJST], [{"title": "t"}] * 2, ["EEEE5555#0", "EEEE5555#1"])
        regels = []
        zoeklaag.zoek(regels.append, ["appel"], 10)
        self.assertEqual([r.split("\t")[:2] for r in regels if r.startswith(("bib", "los"))], [["bibliotheek", "EEEE5555"]])

    def test_exacte_term_beperkt_alle_lagen_ook_zonder_tekens_in_de_vertaling(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel")
        self.bijlage(2, "BBBB2222", "b.txt", "fiets NZa")
        self.werk_bij()
        zoeklaag.open_index().upsert_documents(["appel"], [{"title": "t"}], ["EEEE5555#0"])
        (self.vault / "wiki" / "Een.md").write_text("---\nstatus: published\n---\nappel")
        (self.vault / "wiki" / "Twee.md").write_text("---\nstatus: published\n---\nfiets NZa")
        for vragen, los, wiki in ((['appel "NZa"', "appel"], ["BBBB2222"], 1), (["appel", "fiets"], ["AAAA1111", "BBBB2222"], 2),
                                  (['"bestaatniet"'], [], 0)):
            with self.subTest(vragen):
                regels = []
                zoeklaag.zoek(regels.append, vragen, 10)
                self.assertEqual([r.split("\t")[1] for r in regels if r.startswith("los\t")], los)
                self.assertEqual(sum(r.startswith("wiki\t") for r in regels), wiki)
                self.assertEqual(sum(r.startswith("bibliotheek\t") for r in regels), int(bool(los) and "NZa" not in vragen[0]))

    def test_auteur_beperkt_tot_haar_bibliotheekitems(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel")
        self.werk_bij()
        zoeklaag.open_index().upsert_documents(
            ["appel", "appel NZa", "appel peer NZa"],
            [{"title": "t", "creators": c} for c in ("Jansen, A.; De Vries, B.", "Jansen, A.", "Jansensen, C.")],
            ["EEEE5555#0", "FFFF6666#0", "GGGG7777#0"])
        for vraag, verwacht in (("appel auteur:Jansen", {"EEEE5555", "FFFF6666"}), ('appel auteur:"de vries"', {"EEEE5555"}),
                                ('appel "NZa" auteur:jansen', {"FFFF6666"}), ("appel auteur:Niemand", set())):
            with self.subTest(vraag):
                regels = []
                zoeklaag.zoek(regels.append, [vraag, "apple"], 10)
                self.assertEqual({r.split("\t")[1] for r in regels[1:] if "\t" in r}, verwacht)
        with self.assertRaises(zoeklaag.Weigering):
            zoeklaag.zoek(print, ["auteur:Jansen"], 10)

    def test_tweede_vraag_haalt_haar_eigen_beste_bron_naar_boven(self):
        self.bijlage(1, "AAAA1111", "a.txt", "appel")
        self.bijlage(2, "BBBB2222", "b.txt", "appel peer")
        self.bijlage(3, "CCCC3333", "c.txt", "fiets")
        self.werk_bij()
        for vragen, verwacht in ((["appel"], "BBBB2222"), (["appel", "fiets"], "CCCC3333")):
            regels = []
            zoeklaag.zoek(regels.append, vragen, 10)
            los = [r.split("\t")[1] for r in regels if r.startswith("los")]
            self.assertEqual(los[:2], ["AAAA1111", verwacht])


@unittest.skipUnless(MET_ZOTERO_MCP, "alleen onder de Python van zotero-mcp")
class Leveren(Basis):
    """Proef 1 en 2 van bouwstap 7a: niets vertrouwelijks bereikt de schrijfpijplijn. Alles verzonnen."""

    BEGRIP = "---\ntitle: Appels\nstatus: published\n---\nWIKITEKST over de appel.\n"

    def setUp(self):
        super().setUp()
        from zotero_mcp import local_db
        from zotero_mcp.embeddings.providers.ollama import OllamaEmbeddingFunction
        self.zotero = self.vault.parent / "zotero.sqlite"
        self.db = sqlite3.connect(self.zotero)
        self.addCleanup(self.db.close)
        self.db.executescript(
            "CREATE TABLE items(itemID INTEGER PRIMARY KEY, key); CREATE TABLE deletedItems(itemID);"
            "CREATE TABLE itemAttachments(itemID, parentItemID); CREATE TABLE itemNotes(itemID, parentItemID);"
            "CREATE TABLE itemAnnotations(itemID, parentItemID); CREATE TABLE tags(tagID INTEGER PRIMARY KEY, name);"
            "CREATE TABLE itemTags(itemID, tagID); CREATE TABLE fields(fieldID, fieldName);"
            "CREATE TABLE itemData(itemID, fieldID, valueID); CREATE TABLE itemDataValues(valueID INTEGER PRIMARY KEY, value);"
            "INSERT INTO fields VALUES(1, 'title'), (2, 'DOI'), (3, 'date'), (4, 'publicationTitle'), (5, 'volume'), (6, 'issue'), (7, 'pages'), (8, 'url'); INSERT INTO tags VALUES(1, 'vertrouwelijk'), (2, 'gewoon');")
        self.lezer = SimpleNamespace(db_path=str(self.zotero), _get_connection=lambda: self.db, close=lambda: None,
                                     _connection_target=("snapshot", ""))
        for doel, naam, waarde in (
                (OllamaEmbeddingFunction, "_embed_batch", lambda _z, teksten, is_query=False: [vector(x) for x in teksten]),
                (local_db, "LocalZoteroReader", lambda: self.lezer), (zoeklaag, "alleen_hier", lambda *m: None),
                (zoeklaag, "vertaal", lambda v: "apple " + v)):
            q = mock.patch.object(doel, naam, waarde)
            q.start()
            self.addCleanup(q.stop)
        zoeklaag.instellingen()
        self.index = zoeklaag.open_index()
        self.item("SCHOON01", "SCHONETEKST over een appel")
        self.item("GEHEIM01", "GEHEIMETEKST over een appel", tag=1)

    def item(self, sleutel, tekst, tag=None, titel=None, doi=None, weg=False, datum=None, meer=()):
        nr = self.db.execute("INSERT INTO items(key) VALUES(?)", (sleutel,)).lastrowid
        for veld, waarde in ((1, titel or f"Titel {sleutel}"), (2, doi), (3, datum), *zip((4, 5, 6, 7, 8), meer)):
            if waarde:
                w = self.db.execute("INSERT INTO itemDataValues(value) VALUES(?)", (waarde,)).lastrowid
                self.db.execute("INSERT INTO itemData VALUES(?, ?, ?)", (nr, veld, w))
        if tag:
            self.db.execute("INSERT INTO itemTags VALUES(?, ?)", (nr, tag))
        if weg:
            self.db.execute("INSERT INTO deletedItems VALUES(?)", (nr,))
        self.db.commit()
        if tekst:
            self.index.upsert_documents([tekst], [{"title": sleutel, "creators": "Jansen, A."}], [f"{sleutel}#0"])
        return nr

    def kind(self, tabel, ouder, tag=None):
        nr = self.db.execute("INSERT INTO items(key) VALUES(?)", (f"KIND{self.db.execute('SELECT count(*) FROM items').fetchone()[0]:04}",)).lastrowid
        self.db.execute(f"INSERT INTO {tabel} VALUES(?, ?)", (nr, ouder))
        if tag:
            self.db.execute("INSERT INTO itemTags VALUES(?, ?)", (nr, tag))
        self.db.commit()
        return nr

    def synto(self, **bronnen):
        """Verzonnen staat van synto: per pagina (bronnen van het artikel, bronnen van het begrip)."""
        (self.vault / ".synto").mkdir(exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.vault / ".synto" / "state.db")) as con:
            con.executescript("CREATE TABLE concept_entities(id, status, merged_into); CREATE TABLE concepts(entity_id, source_path);"
                              "CREATE TABLE wiki_articles(path, entity_id, sources, status);")
            for naam, (artikel, begrip) in bronnen.items():
                con.execute("INSERT INTO concept_entities VALUES(?, 'active', NULL)", (naam,))
                # De bron hangt aan een begrip dat in dit begrip is opgegaan.
                con.execute("INSERT INTO concept_entities VALUES(?, 'merged', ?)", (naam + "-oud", naam))
                con.executemany("INSERT INTO concepts VALUES(?, ?)", [(naam + "-oud", b) for b in begrip])
                con.execute("INSERT INTO wiki_articles VALUES(?, ?, ?, 'published')", (f"wiki/{naam}.md", naam, json.dumps(artikel)))
                (self.vault / "wiki" / f"{naam}.md").write_text(self.BEGRIP.replace("WIKITEKST", f"WIKI{naam.upper()}"))
            con.commit()

    def onderwerp(self, naam, blok="vertrouwelijk_blok: nee\n", bronnen="bronnen:\n- SCHOON01\n", tekst="appel"):
        map_ = self.vault / "wiki" / "onderwerpen"
        map_.mkdir(exist_ok=True)
        (map_ / f"{naam}.md").write_text(f"---\ntitle: {naam}\nstatus: published\n{blok}{bronnen}---\nPAGINA{naam.upper()} {tekst}\n")

    def draai(self, vragen=("appel",), code=0, aantal=10, extra=()):
        b, doel = self.vault.parent / "vragen.json", self.vault.parent / "uit.json"
        doel.unlink(missing_ok=True)
        b.write_text(json.dumps(list(vragen)))
        # De scherm-omleiding werkt op bestandsniveau; vang haar in een bestand.
        with tempfile.TemporaryFile("w+") as f:
            sys.stdout.flush()
            oud = os.dup(1)
            os.dup2(f.fileno(), 1)
            try:
                with os.fdopen(os.dup(1), "w") as s, contextlib.redirect_stdout(s):
                    uitkomst = zoeklaag.main(["lever", "--vragen", str(b), "--uit", str(doel), "--aantal", str(aantal), *extra])
                    s.flush()
            finally:
                os.dup2(oud, 1)
                os.close(oud)
            f.seek(0)
            self.scherm = f.read()
        self.assertEqual(uitkomst, code, self.scherm)
        self.assertEqual(doel.exists(), code == 0)
        for woord in ("TEKST", "Titel", "PAGINA", "WIKI", "BLOKZIN", "NOTITIE", "appel"):
            self.assertNotIn(woord, self.scherm)
        self.levering = doel.read_text() if doel.exists() else ""
        return json.loads(self.levering) if self.levering else None

    def sleutels(self, d):
        return {f["sleutel"] for v in d["vragen"] for f in v["fragmenten"]}

    def test_gemarkeerd_item_gaat_niet_mee_en_de_rest_wel(self):
        d = self.draai()
        self.assertEqual(self.sleutels(d), {"SCHOON01"})
        self.assertNotIn("GEHEIM", self.levering)
        self.assertEqual((self.vault.parent / "uit.json").stat().st_mode & 0o777, 0o600)
        self.assertFalse((zoeklaag.MAP / "uitslag.html").exists())
        self.assertEqual(d["vragen"][0]["vertaling"], "apple appel")
        self.assertEqual(d["vragen"][0]["fragmenten"][0]["label"], "ruwe bron")

    def test_tag_op_bijlage_notitie_of_annotatie_telt_voor_de_publicatie(self):
        for n, tabel in enumerate(("itemAttachments", "itemNotes")):
            self.kind(tabel, self.item(f"VIAKIND{n}", f"VIAKINDTEKST{n} appel"), tag=1)
        bijlage = self.kind("itemAttachments", self.item("VIAANNO1", "VIAANNOTEKST appel"))
        self.kind("itemAnnotations", bijlage, tag=1)
        self.assertEqual(self.sleutels(self.draai()), {"SCHOON01"})

    def test_andere_schrijfwijze_van_de_tag_telt(self):
        self.db.execute("INSERT INTO tags VALUES(3, ' Vertrouwelijk')")
        self.item("GEHEIM02", "ANDERS appel", tag=3)
        self.assertEqual(self.sleutels(self.draai()), {"SCHOON01"})

    def test_dubbel_van_een_gemarkeerd_item_valt_ook_weg(self):
        self.item("DUBBEL01", "geheimetekst  over een appel")                        # zelfde tekst
        self.item("DUBBEL02", "ANDERSGELEZEN appel", titel="titel  GEHEIM01")         # zelfde titel, andere tekstlaag
        self.item("GEHEIM03", "DERDE appel", tag=1, doi="10.1/ABC")
        self.item("DUBBEL03", "VIERDE appel", doi="https://doi.org/10.1/abc")
        self.assertEqual(self.sleutels(self.draai()), {"SCHOON01"})

    def test_geweigerde_bronnen_verdringen_de_goede_niet(self):
        for n in range(60):
            self.item(f"GEHEIM{n + 10:02}", f"appel appel appel nummer {n}", tag=1)
        self.assertEqual(self.sleutels(self.draai(aantal=1)), {"SCHOON01"})

    def test_prullenbak_en_verdwenen_items_doen_niet_mee(self):
        self.item("WEGGOOI1", "WEGGEGOOID appel", weg=True)
        self.index.upsert_documents(["SPOOK appel"], [{"title": "x"}], ["SPOOK001#0"])
        self.assertEqual(self.sleutels(self.draai()), {"SCHOON01"})

    def test_eerder_geleverde_sleutels_opnieuw_getoetst(self):
        self.item("DUBBEL01", "geheimetekst  over een appel")
        self.item("WEGGOOI1", None, weg=True)
        self.synto(goed=(["raw/SCHOON01.md"], []), fout=(["raw/GEHEIM01.md"], []))
        self.onderwerp("fout")   # schoon, met dezelfde bestandsnaam als de geweigerde begrippagina
        code = {n: zoeklaag.paginacode(Path(f"{n}.md")) for n in ("goed", "fout")}
        mag = ["SCHOON01", f"wiki:{code['goed']}", f"onderwerp:{code['fout']}"]
        niet = ["GEHEIM01", "DUBBEL01", "WEGGOOI1", "ONBEKEND", f"wiki:{code['fout']}", "notitie:p00000000"]
        b = self.vault.parent / "sleutels.json"
        b.write_text(json.dumps(mag + niet))
        self.assertEqual(self.draai(extra=("--sleutels", str(b)))["geweigerd"], niet)
        self.assertIn("nu geweigerd: 6 van 9", self.scherm)
        self.assertEqual(self.draai()["geweigerd"], [])
        for inhoud in ('{"a": 1}', "[1]", "geen json"):
            b.write_text(inhoud)
            self.draai(code=1, extra=("--sleutels", str(b)))

    def test_losse_bijlagen_doen_niet_mee(self):
        zoeklaag.open_index(zoeklaag.LOS).upsert_documents(["LOSSETEKST appel"], [{"title": "x"}], ["LOSBIJL1#0"])
        self.kind("itemAttachments", None)
        self.assertEqual(self.sleutels(self.draai()), {"SCHOON01"})

    def test_nul_gemarkeerde_items_stopt(self):
        self.db.execute("DELETE FROM itemTags")
        self.db.commit()
        self.draai(code=1)
        self.assertIn("geen enkel item draagt de tag", self.scherm)

    def test_nieuwste_wijzigingen_niet_leesbaar_stopt(self):
        Path(str(self.zotero) + "-wal").write_bytes(b"x")
        self.lezer._connection_target = ("inplace", None)
        self.draai(code=1)
        self.assertIn("nieuwste wijzigingen", self.scherm)

    def test_zotero_onleesbaar_stopt(self):
        self.db.execute("DROP TABLE itemNotes")
        self.db.commit()
        self.draai(code=1)

    def test_begrippagina_alleen_als_al_haar_bronnen_mee_mogen(self):
        schoon, geheim = "raw/a__SCHOON01.md", "raw/b__GEHEIM01.md"
        self.synto(goed=([schoon], [schoon]), artikel=([schoon, geheim], [schoon]), begrip=([schoon], [geheim]),
                   notitie=([schoon, "raw/notes/ABCDEFGH.md"], []), leeg=([], []), onbekend=(["raw/zomaar.md"], []))
        (self.vault / "wiki" / "nieuw.md").write_text(self.BEGRIP)      # synto kent haar niet
        d = self.draai()
        self.assertIn("WIKIGOED", self.levering)
        for naam in ("ARTIKEL", "BEGRIP", "NOTITIE", "LEEG", "ONBEKEND", "TEKST over de"):
            self.assertNotIn(f"WIKI{naam}", self.levering)
        self.assertEqual(d["weggevallen_paginas"]["wiki"], 6)

    def test_synto_bezig_stopt(self):
        self.synto(goed=(["raw/a__SCHOON01.md"], []))
        (self.vault / ".synto" / "state.db-wal").write_bytes(b"x")
        self.draai(code=1)
        self.assertIn("synto is bezig", self.scherm)

    def test_onderwerppagina_zonder_blok_met_schone_bronnen_gaat_mee(self):
        self.onderwerp("a")
        self.onderwerp("b", bronnen="bronnen: ['SCHOON01']\n")
        self.onderwerp("c", bronnen="bronnen:\n- SCHOON01\n- GEHEIM01\n")
        self.onderwerp("d", tekst="appel [Zotero](zotero://select/library/items/GEHEIM01)")
        self.onderwerp("e", bronnen="")
        self.onderwerp("f", bronnen="bronnen:\n- geen sleutel\n")
        d = self.draai()
        self.assertEqual([x in self.levering for x in ("PAGINAA", "PAGINAB", "PAGINAC", "PAGINAD", "PAGINAE", "PAGINAF")],
                         [True, True] + [False] * 4)
        self.assertEqual(d["weggevallen_paginas"]["onderwerp"], 4)

    def test_blok_wordt_weggeknipt_en_bij_twijfel_valt_de_pagina_weg(self):
        b, e, ja = zoeklaag.BLOK_BEGIN, zoeklaag.BLOK_EIND, "vertrouwelijk_blok: ja\n"
        blok = f"{b}\n## Uit vertrouwelijke bronnen\nBLOKZIN appel zotero://select/library/items/GEHEIM01\n{e}"
        self.onderwerp("goed", ja, tekst=f"appel VOOR\n{blok}\nNA appel")
        fout = {"geenveld": ("", "appel"), "nee": ("vertrouwelijk_blok: nee\n", blok), "zonder": (ja, "BLOKZIN appel"),
                "geeneind": (ja, blok.replace(e, "")), "omgekeerd": (ja, f"{e} BLOKZIN {b}"), "twee": (ja, blok + blok),
                "vreemd": ("vertrouwelijk_blok: misschien\n", blok), "kopbuiten": (ja, f"{blok}\n## Uit  Vertrouwelijke bronnen\nBLOKZIN"),
                "typfout": ("vertrouwelijk_blok: nee\n", "<!--vertrouwelijk:begin--> BLOKZIN"),
                "alleenkop": ("vertrouwelijk_blok: nee\n", "## Uit vertrouwelijke bronnen\nBLOKZIN")}
        for naam, (veld, tekst) in fout.items():
            self.onderwerp(naam, veld, tekst=tekst)
        d = self.draai()
        self.assertIn("VOOR", self.levering)
        self.assertIn("NA appel", self.levering)
        self.assertNotIn("BLOKZIN", self.levering)
        self.assertEqual(d["weggevallen_paginas"]["onderwerp"], len(fout))

    def test_notitie_alleen_met_verklaring(self):
        for naam, kop in (("met", "niet_vertrouwelijk: 2026-12-31\n"), ("zonder", ""), ("ja", "niet_vertrouwelijk: ja\n"),
                          ("tag", 'niet_vertrouwelijk: 2026-12-31\ntags: ["Vertrouwelijk"]\n')):
            (self.vault / "raw" / "notes" / f"{naam}.md").write_text(f"---\ntitle: x\n{kop}---\nNOTITIE{naam.upper()} appel\n")
        self.draai()
        self.assertEqual([f"NOTITIE{x}" in self.levering for x in ("MET", "ZONDER", "JA", "TAG")], [True, False, False, False])

    def test_promoten_zet_de_verklaring_alleen_met_de_vlag(self):
        spec = importlib.util.spec_from_file_location("promoot", BIN / "promote-to-raw.py")
        promoot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(promoot)
        bron = self.vault.parent / "idee.md"
        bron.write_text("---\ntitle: x\nniet_vertrouwelijk: 2026-01-01\n---\nNOTITIEBRON appel\n")   # de vlag telt, niet de bron
        for vlag in ([], ["--niet-vertrouwelijk"]):
            argv = ["promote", "--note", str(bron), "--no-ingest", *vlag]
            with mock.patch.multiple(promoot, VAULT_ROOT=self.vault.parent, RAW_NOTES_DIR=self.vault / "raw" / "notes"), \
                    mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                promoot.main()
            self.draai()
            self.assertEqual("NOTITIEBRON" in self.levering, bool(vlag))

    def test_bronnenlijst_die_niet_helemaal_leesbaar_is_weigert(self):
        for n, lijst in enumerate(("- SCHOON01\n# opmerking\n- GEHEIM01\n", "- SCHOON01\n\n- GEHEIM01\n", "- SCHOON01\nbronnen:\n- GEHEIM01\n",
                                   "- SCHOON01\n  GEHEIM01\n")):
            self.onderwerp(f"half{n}", bronnen=f"bronnen:\n{lijst}")
        self.onderwerp("heel", bronnen="bronnen:\n  - SCHOON01\nbeweringen: 3\n")
        self.assertEqual(self.draai()["weggevallen_paginas"]["onderwerp"], 4)
        self.assertIn("PAGINAHEEL", self.levering)

    def test_bron_die_een_stuk_deelt_met_een_gemarkeerde_valt_helemaal_weg(self):
        self.item("DUBBEL04", "GEHEIMETEKST over een appel")
        self.index.upsert_documents(["VERVOLGTEKST appel appel"], [{"title": "x"}], ["DUBBEL04#1"])
        d = self.draai()
        self.assertEqual(self.sleutels(d), {"SCHOON01"})
        self.assertEqual(d["zelfde_tekst"], 1)

    def test_begrippagina_met_link_of_blok_valt_weg(self):
        bron = (["raw/a__SCHOON01.md"], [])
        self.synto(goed=bron, link=bron, blok=bron)
        for naam, extra in (("link", "zotero://select/library/items/GEHEIM01"), ("blok", zoeklaag.BLOK_BEGIN)):
            pad = self.vault / "wiki" / f"{naam}.md"
            pad.write_text(pad.read_text() + extra)
        self.assertEqual(self.draai()["weggevallen_paginas"]["wiki"], 2)
        self.assertIn("WIKIGOED", self.levering)

    def test_promoten_ziet_de_tag_in_elke_schrijfwijze(self):
        spec = importlib.util.spec_from_file_location("promoot", BIN / "promote-to-raw.py")
        promoot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(promoot)
        bron, doel = self.vault.parent / "idee.md", self.vault / "raw" / "notes" / "idee.md"
        for tags in ("tags: [Vertrouwelijk]", "tags:\n  - a\n  - Vertrouwelijk", "tags:\n- 'vertrouwelijk'", "tags: a, vertrouwelijk", "tags: vertrouwelijk",
                     "tags:\n  - a\n  # opmerking\n  - vertrouwelijk", "tags:\n  - a\n\n  - vertrouwelijk", "tags: [a,\n  vertrouwelijk]",
                     "tags: # mijn tags\n  - vertrouwelijk", "tags: ['#Vertrouwelijk']", "Tags: vertrouwelijk"):
            for vlag in ([], ["--niet-vertrouwelijk"]):
                doel.unlink(missing_ok=True)
                bron.write_text(f"---\ntitle: x\n{tags}\nupdated: 2026-01-01\n---\nNOTITIEBRON appel\n")
                with mock.patch.multiple(promoot, VAULT_ROOT=self.vault.parent, RAW_NOTES_DIR=doel.parent), \
                        mock.patch.object(sys, "argv", ["promote", "--note", str(bron), "--no-ingest", *vlag]), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if vlag:
                        self.assertRaises(SystemExit, promoot.main)
                        self.assertFalse(doel.exists())
                    else:
                        promoot.main()
                        self.assertTrue(zoeklaag.wiki_backend.bundel_vertrouwelijk(doel), tags)

    def test_meer_vragen_en_mislukte_vertaling(self):
        with mock.patch.object(zoeklaag, "vertaal", side_effect=OSError):
            d = self.draai(["appel", "auteur:Pietersen appel"])
        self.assertEqual([(len(v["fragmenten"]), v["vertaling"]) for v in d["vragen"]], [(1, None), (0, None)])
        self.assertIn("zonder vertaling 2", self.scherm)
        with mock.patch.object(zoeklaag, "vertaal", side_effect=zoeklaag.Weigering("lijst")):   # geen levering met stil slechtere vertalingen
            self.draai(code=1)
        self.assertIn("gestopt: lijst", self.scherm)
        with mock.patch.object(zoeklaag, "vertaal", lambda v: v.upper()):   # onvertaald terug
            self.assertIsNone(self.draai()["vragen"][0]["vertaling"])
        self.assertIn("zonder vertaling 1", self.scherm)

    def test_auteurs_gaan_mee_en_een_pagina_heeft_er_geen(self):
        self.onderwerp("fruit")
        auteurs = {f["laag"]: f["auteurs"] for f in self.draai()["vragen"][0]["fragmenten"]}
        self.assertEqual(auteurs, {"bibliotheek": "Jansen, A.", "onderwerp": ""})

    def test_brongegevens_komen_uit_zotero_want_de_index_kent_ze_niet(self):
        self.onderwerp("fruit")
        self.item("DATUM001", "TEKST een appel", doi="https://doi.org/10.1234/ab.5", datum="2020-05-00 mei 2020", meer=("Blad", "12", "3", "45-67", "https://voorbeeld.nl/a?b=1"))
        self.item("DATUM002", "TEKST twee appel", doi="onbekend", datum="0000-00-00 in druk", meer=("", "", "", "", "file:///tmp/a.pdf"))
        rij = next(f for f in self.draai()["vragen"][0]["fragmenten"] if f["sleutel"] == "DATUM001")
        self.assertEqual([rij[k] for k in ("tijdschrift", "jaargang", "nummer", "paginas", "url")], ["Blad", "12", "3", "45-67", "https://voorbeeld.nl/a?b=1"])
        self.assertNotIn("file:", self.levering)
        f = {f["sleutel"]: (f["jaar"], f["doi"]) for f in self.draai()["vragen"][0]["fragmenten"]}
        pagina = next(s for s in f if s.startswith("p"))
        self.assertEqual(f, {"DATUM001": ("2020", "10.1234/ab.5"), "DATUM002": ("", ""), "SCHOON01": ("", ""), pagina: ("", "")})

    def test_nagekeken_vertaling_gaat_voor_en_telt_mee_bij_het_zoeken(self):
        self.item("PEERBRON", "PERENTEKST peer peer")
        with mock.patch.object(zoeklaag, "vertaal", side_effect=lambda v: "fiets " + v) as model:
            d = self.draai([{"vraag": "iets", "vertaling": "peer  auteur:Jansen"}, {"vraag": "appel", "vertaling": ""}, "appel"], aantal=1)
        self.assertEqual([v["vertaling"] for v in d["vragen"]], ["peer", "fiets appel", "fiets appel"])
        self.assertEqual([v["nagekeken"] for v in d["vragen"]], [True, False, False])
        self.assertEqual(model.call_count, 2)
        with mock.patch.object(zoeklaag, "vertaal", side_effect=AssertionError):
            d = self.draai([{"vraag": "peer", "vertaling": "peer peer"}], aantal=1)
        self.assertEqual(self.sleutels(d), {"PEERBRON"})

    def test_vragen_in_een_verkeerde_vorm_weigeren(self):
        for inhoud in ([], [""], [{"vertaling": "x"}], [3], {"vraag": "x"}, [{"vraag": "x", "vertaling": 3}]):
            pad = self.vault.parent / "v.json"
            pad.write_text(json.dumps(inhoud))
            self.assertRaises(zoeklaag.Weigering, zoeklaag.lees_vragen, pad)

    def test_bestaand_uitvoerbestand_blijft_staan(self):
        doel = self.vault.parent / "uit.json"
        doel.write_text("van gisteren")
        (self.vault.parent / "vragen.json").write_text('["appel"]')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(zoeklaag.main(["lever", "--vragen", str(self.vault.parent / "vragen.json"), "--uit", str(doel)]), 1)
        self.assertEqual(doel.read_text(), "van gisteren")


class AlleenHier(unittest.TestCase):
    def test_doorgestuurd_model_of_geen_antwoord_weigert(self):
        for antwoord, goed in (({}, True), ({"remote_host": "https://elders"}, False), ({"remote_model": "x"}, False), (None, False)):
            opener = mock.Mock()
            opener.open.side_effect = OSError if antwoord is None else lambda *a, **k: io.BytesIO(json.dumps(antwoord).encode())
            with mock.patch.object(zoeklaag.urllib.request, "build_opener", return_value=opener):
                if goed:
                    zoeklaag.alleen_hier("m")
                else:
                    self.assertRaises(zoeklaag.Weigering, zoeklaag.alleen_hier, "m")


if __name__ == "__main__":
    unittest.main()
