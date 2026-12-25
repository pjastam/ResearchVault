"""Toetsen voor de selectielijst: levering, portie, keuzes, toevoegen aan Zotero en het vangnet. Kale stdlib."""
import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BIN = Path(__file__).resolve().parent.parent / "bin"
sys.path.insert(0, str(BIN))
try:
    import numpy  # noqa: F401
except ImportError:
    sys.modules["numpy"] = types.ModuleType("numpy")
import selectielijst as sl  # noqa: E402
import zotero_utils  # noqa: E402


def _laad(naam):
    spec = importlib.util.spec_from_file_location(naam.replace("-", "_"), BIN / f"{naam}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


toevoegen, gemist = _laad("zotero-toevoegen"), _laad("selectie-gemist")
drain, srv = _laad("inbox-drain"), _laad("feedreader-server")


def item(n, score, **kw):
    return sl.maak_item(f"Titel nummer {n} van de proef", f"https://voorbeeld.nl/{n}", score, "web", **kw)


class MetMap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.map = Path(tmp.name) / "selecties"
        self.keuzes = Path(tmp.name) / "keuzes.jsonl"

    def schrijf(self, items, lid="bron-x", **kw):
        return sl.schrijf_levering(lid, {"soort": "podcast", "naam": "X"}, items, groen=50, geel=40,
                                   beoordeeld=sl.lees_keuzes(self.keuzes), map_=self.map, **kw)

    def blokken(self):
        return sl.alle_porties(self.map, self.keuzes)

    def kies(self, blok, gekozen=()):
        for i in blok["items"]:
            sl.leg_keuze_vast(blok["id"], i, i["id"] in gekozen, pad=self.keuzes)


class Portie(MetMap):
    def test_hoogste_tien_groene_aangevinkt_en_hooguit_25_in_beeld(self):
        self.schrijf([item(n, 40 + n) for n in range(40)])
        blok, = self.blokken()
        self.assertEqual([i["score"] for i in blok["items"]], list(range(79, 54, -1)))
        self.assertEqual(blok["aangevinkt"], [i["id"] for i in blok["items"][:10]])
        self.assertEqual(blok["rest"], 15)

    def test_geel_en_titel_only_nooit_aangevinkt_en_titel_only_onderaan(self):
        self.schrijf([item(1, 90, titel_only=True), item(2, 45), item(3, 60)])
        blok, = self.blokken()
        self.assertEqual([i["score"] for i in blok["items"]], [60, 45, 90])
        self.assertEqual(blok["aangevinkt"], [blok["items"][0]["id"]])

    def test_volgende_portie_na_een_keuze_en_niets_komt_terug(self):
        alles = [item(n, 60) for n in range(30)]
        self.schrijf(alles)
        eerste, = self.blokken()
        self.kies(eerste)
        tweede, = self.blokken()
        self.assertEqual(len(tweede["items"]), 5)
        self.assertFalse({i["id"] for i in eerste["items"]} & {i["id"] for i in tweede["items"]})
        self.kies(tweede)
        self.assertEqual(self.schrijf(alles), 0)   # dezelfde bron opnieuw
        self.assertEqual(self.blokken(), [])

    def test_een_item_in_twee_leveringen_staat_een_keer_in_beeld(self):
        self.schrijf([item(1, 60)], "bron-a")
        self.schrijf([item(1, 60), item(2, 60)], "bron-b")
        self.assertEqual(sorted(i["link"] for b in self.blokken() for i in b["items"]),
                         ["https://voorbeeld.nl/1", "https://voorbeeld.nl/2"])

    def test_zelfde_video_met_en_zonder_guid_is_een_item(self):
        link = "https://www.youtube.com/watch?v=abcdefghijk"
        a = sl.maak_item("Video", link, 60, "youtube", guid="yt:video:abcdefghijk")
        b = sl.maak_item("Video", link, 60, "youtube")
        self.assertTrue(set(a["sleutels"]) & set(b["sleutels"]))

    def test_stuk_bestand_is_zichtbaar_en_houdt_de_rest_niet_tegen(self):
        self.schrijf([item(1, 60)])
        (self.map / "bron-stuk.jsonl").write_text("{half")
        self.assertEqual([bool(b.get("fout")) for b in self.blokken()], [True, False])


class Greep(MetMap):
    def test_vijf_rode_items_met_inhoud(self):
        self.schrijf([item(n, 10) for n in range(20)] + [item(99, 10, titel_only=True), item(100, 60)])
        blok, = self.blokken()
        greep = [i for i in blok["items"] if i.get("greep")]
        self.assertEqual(len(greep), 5)
        self.assertFalse(any(i["titel_only"] for i in greep))
        self.assertEqual(len(blok["aangevinkt"]), 1)

    def test_aanvullen_houdt_de_greep_op_vijf(self):
        rood = [item(n, 10) for n in range(20)]
        self.schrijf(rood)
        self.schrijf(rood)
        self.assertEqual(len(self.blokken()[0]["items"]), 5)


class Levering(MetMap):
    def test_aanvullen_verwijdert_niets_maar_laat_vervallen(self):
        self.schrijf([item(1, 60)])
        self.schrijf([item(2, 60)], overslaan=lambda i: i["link"].endswith("/1"))
        _, items = sl.lees_levering(self.map / "bron-x.jsonl")
        self.assertEqual(len(items), 2)
        self.assertEqual([i["link"] for i in self.blokken()[0]["items"]], ["https://voorbeeld.nl/2"])

    def test_alleen_weblinks(self):
        self.assertIsNone(sl.maak_item("x", "javascript:alert(1)", 90, "web"))
        self.assertIsNone(sl.maak_item("x", "", 90, "web"))

    def test_id_is_vast_per_bron_en_verschilt_bij_gelijke_slug(self):
        self.assertEqual(sl.levering_id("podcast", "A b"), sl.levering_id("podcast", "A b"))
        self.assertNotEqual(sl.levering_id("podcast", "A b"), sl.levering_id("podcast", "A-b"))
        self.assertRegex(sl.levering_id("podcast", "Ünï " * 50), sl.LEVERING_RE)

    def test_afgewezen_en_in_zotero_vallen_weg(self):
        log = [{"url": "https://voorbeeld.nl/1", "identity": "https://voorbeeld.nl/1", "skipped": True}]
        over = sl.bekende_items(log, {"https://voorbeeld.nl/2"}, set(), zotero_utils.in_zotero)
        self.assertEqual([over(item(n, 60)) for n in (1, 2, 3)], [True, True, False])
        gedeeld = item(2, 60, guid="aflevering-2", gedeelde_link=True)
        self.assertFalse(over(gedeeld))


class Verzoek(unittest.TestCase):
    def goed(self, **kw):
        a, b = "a" * 16, "b" * 16
        return {"levering": "bron-x", "getoond": [a, b], "gekozen": [a], "merk": {a: "vak"}, **kw}

    def test_goede_vorm(self):
        self.assertEqual(sl.lees_verzoek(self.goed(op="select", titel="genegeerd")), self.goed())

    def test_foute_vormen(self):
        a = "a" * 16
        for fout in ({"levering": "../x"}, {"levering": None}, {"getoond": []}, {"getoond": "a"},
                     {"gekozen": ["c" * 16]}, {"getoond": [f"{n:016x}" for n in range(31)], "gekozen": [], "merk": {}},
                     {"merk": {a: "anders"}}, {"merk": {"c" * 16: "vak"}}, {"merk": {a: ["vak"]}}, {"gekozen": [{}]}):
            self.assertIsNone(sl.lees_verzoek(self.goed(**fout)), fout)
        self.assertIsNone(sl.lees_verzoek([]))


class Verwerking(MetMap):
    def setUp(self):
        super().setUp()
        self.items = [item(n, 60) for n in range(3)]
        self.ids = [i["id"] for i in self.items]
        self.schrijf(self.items)
        self.aanroepen, self.uitkomst, self.zotero = [], None, True

    def _draai(self, script, *args, mode, timeout):
        self.aanroepen.append((script, args))
        ids = args[-1].split(",")
        uit = self.uitkomst or {"status": "ok", "items": {i: {"key": "AAAAAAAA", "nieuw": True} for i in ids}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(uit), stderr="")

    def verwerker(self):
        basis = self.map.parent
        return drain.Verwerker(draai=self._draai, start_zotero=lambda: self.zotero, jobs_pad=basis / "jobs.json",
                               selecties_map=self.map, keuzes_pad=self.keuzes)

    def verzoek(self, gekozen, getoond=None, merk=None):
        return {"levering": "bron-x", "getoond": getoond or self.ids, "gekozen": gekozen, "merk": merk or {}}

    def regels(self):
        return [json.loads(r) for r in self.keuzes.read_text().splitlines()] if self.keuzes.exists() else []

    def status(self):
        return json.loads((self.map.parent / "jobs.json").read_text())["jobs"]["sel_bron-x"]["status"]

    def test_gekozen_naar_zotero_en_de_rest_vastgelegd(self):
        n = self.verwerker().selecteer(self.verzoek(self.ids[:1], merk={self.ids[0]: "breed"}))
        self.assertEqual((n, self.status()), (1, "done"))
        self.assertEqual(self.aanroepen[0][1][-1], self.ids[0])
        self.assertEqual([(r["gekozen"], r["merk"], r["zotero_key"]) for r in self.regels()],
                         [(True, "breed", "AAAAAAAA"), (False, None, None), (False, None, None)])

    def test_niets_gekozen_raakt_zotero_niet(self):
        self.zotero = False
        self.verwerker().selecteer(self.verzoek([]))
        self.assertEqual((self.aanroepen, len(self.regels()), self.status()), ([], 3, "done"))

    def test_zotero_onbereikbaar_legt_niets_vast(self):
        self.zotero = False
        self.verwerker().selecteer(self.verzoek(self.ids[:1]))
        self.assertEqual((self.regels(), self.status()), ([], "error"))

    def test_geweigerd_item_blijft_op_de_lijst(self):
        self.uitkomst = {"status": "ok", "items": {self.ids[0]: {"error": "x"},
                                                   self.ids[1]: {"key": "BBBBBBBB", "nieuw": True}}}
        self.verwerker().selecteer(self.verzoek(self.ids[:2]))
        self.assertEqual(self.status(), "error")
        self.assertEqual([i["id"] for i in self.blokken()[0]["items"]], [self.ids[0]])

    def test_dubbelklik_de_eerste_keuze_geldt(self):
        v = self.verwerker()
        v.selecteer(self.verzoek(self.ids[:1]))
        v.selecteer(self.verzoek(self.ids))
        self.assertEqual((len(self.regels()), len(self.aanroepen)), (3, 1))

    def test_onbekend_id_of_levering_doet_niets(self):
        self.verwerker().selecteer(self.verzoek([], getoond=["f" * 16]))
        self.assertEqual((self.regels(), self.status()), ([], "error"))
        self.verwerker().selecteer({**self.verzoek([]), "levering": "bestaat-niet"})
        self.assertEqual(self.regels(), [])

    def test_onderbroken_keuze_geeft_het_blok_vrij(self):
        v = self.verwerker()
        v._zet("sel_bron-x", "running")
        v.ruim_onderbroken_op()
        self.assertEqual(self.status(), "error")

    def test_twee_porties_in_een_ronde_blijven_twee(self):
        regels = [json.dumps({"op": "select", **self.verzoek([], getoond=[i])}) for i in self.ids[:2]]
        selecties, overig, ongeldig = drain.splits_selecties(
            regels + ['{"op":"go","key":"AAAAAAAA"}', "stuk", '{"op":"select"}'])
        self.assertEqual((len(selecties), len(overig), ongeldig), (2, 2, 1))


class Server(MetMap):
    def test_wachtrijregel_draagt_alleen_getoetste_velden(self):
        verzoek = sl.lees_verzoek({"levering": "bron-x", "getoond": ["a" * 16], "gekozen": [], "titel": "x"})
        pad = self.map.parent / "q.jsonl"
        srv.zet_selectie_in_wachtrij(verzoek, pad)
        self.addCleanup(srv._in_wachtrij.clear)
        self.assertEqual(set(json.loads(pad.read_text())), {"op", "levering", "getoond", "gekozen", "merk", "ts"})
        self.assertEqual(srv.lees_jobs(self.map / "geen")["jobs"]["sel_bron-x"]["status"], "pending")

    def test_routes_vallen_onder_de_inboxgrens(self):
        self.assertTrue(srv._is_inbox_pad("/api/inbox/selections"))
        self.assertTrue(srv._is_inbox_pad("/api/inbox/select"))


class Toevoegen(unittest.TestCase):
    def test_itemtype(self):
        for brontype, extra, soort in (("youtube", {}, "videoRecording"), ("podcast", {}, "podcast"),
                                       ("web", {}, "webpage"), ("web", {"doi": "10.1/x"}, "journalArticle"),
                                       ("web", {"academisch": True}, "journalArticle")):
            self.assertEqual(toevoegen.itemtype({"brontype": brontype, **extra}), soort)

    def test_velden_passen_bij_het_type(self):
        vol = dict(datum="2024-01-01", doi="10.1/x", auteurs=["Jansen, A."], samenvatting="Kort")
        artikel = toevoegen.zotero_velden(item(1, 60, **vol), "INBOX")
        self.assertEqual((artikel["DOI"], artikel["collections"], len(artikel["creators"])), ("10.1/x", ["INBOX"], 1))
        podcast = toevoegen.zotero_velden({**item(1, 60, **vol), "brontype": "podcast"}, "INBOX")
        self.assertFalse({"DOI", "creators", "date"} & set(podcast))

    def test_bestaand_item_krijgt_geen_tweede(self):
        verzoek = mock.Mock(return_value=json.dumps({"success": {"0": "NIEUWNEW"}}).encode())
        a, b, c = item(1, 60), item(2, 60, doi="10.1/X"), item(3, 60)
        uit = toevoegen.voeg_toe([a, b, c], "INBOX", {"voorbeeld.nl/1": "OUDOUDOU"}, {"10.1/x": "DOIDOIDO"}, verzoek)
        self.assertEqual([uit[i["id"]]["key"] for i in (a, b, c)], ["OUDOUDOU", "DOIDOIDO", "NIEUWNEW"])
        self.assertEqual(verzoek.call_count, 1)

    def test_auteurs_eerst_opgezocht_en_een_storing_houdt_niets_tegen(self):
        maker = {"creatorType": "author", "firstName": "A.", "lastName": "Jansen"}
        gezocht = []

        def zoek(doi):
            gezocht.append(doi)
            if doi == "10.1/stuk":
                raise OSError
            return [maker]
        verzoek = mock.Mock(return_value=json.dumps({"success": {"0": "NIEUWNEW"}}).encode())
        items = [item(1, 60, doi="10.1/a"), item(2, 60, doi="10.1/stuk"), item(3, 60),
                 item(4, 60, doi="10.1/b", auteurs=["Bekend"]), item(5, 60, doi="10.1/c")]
        with mock.patch("sys.stderr"):
            uit = toevoegen.voeg_toe(items, "INBOX", {}, {"10.1/c": "BESTAAND"}, verzoek, zoek)
        self.assertEqual(gezocht, ["10.1/a", "10.1/stuk"])
        self.assertTrue(all(u.get("key") for u in uit.values()))
        verstuurd = [json.loads(c.kwargs["data"])[0].get("creators") for c in verzoek.call_args_list]
        self.assertEqual(verstuurd, [[maker], None, None, [{"creatorType": "author", "name": "Bekend"}]])

    def test_gedeelde_link_wijst_geen_andere_aflevering_aan(self):
        i = item(1, 60, guid="x", gedeelde_link=True)
        self.assertIsNone(toevoegen.zoek_bestaand(i, {"voorbeeld.nl/1": "OUDOUDOU"}, {}))

    def test_weigering_in_een_antwoord_200_is_een_fout(self):
        verzoek = mock.Mock(return_value=json.dumps({"success": {}, "failed": {"0": {"code": 400}}}).encode())
        with mock.patch("sys.stderr"):
            uit = toevoegen.voeg_toe([item(1, 60)], "INBOX", {}, {}, verzoek)
        self.assertIn("error", next(iter(uit.values())))


class ZoteroVelden(unittest.TestCase):
    def test_bijlage_telt_als_ouder_en_prullenbak_niet(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE items(itemID, key); CREATE TABLE fields(fieldID, fieldName);
            CREATE TABLE itemData(itemID, fieldID, valueID); CREATE TABLE itemDataValues(valueID, value);
            CREATE TABLE itemAttachments(itemID, parentItemID); CREATE TABLE deletedItems(itemID);
            INSERT INTO fields VALUES (1,'url');
            INSERT INTO items VALUES (1,'OUDER'),(2,'BIJLAGE'),(3,'WEG'),(4,'WEGBIJL');
            INSERT INTO itemAttachments VALUES (2,1),(4,3); INSERT INTO deletedItems VALUES (3);
            INSERT INTO itemDataValues VALUES (1,'http://a'),(2,'http://b');
            INSERT INTO itemData VALUES (2,1,1),(3,1,2),(4,1,2);""")
        self.assertEqual(zotero_utils.zotero_items_per_veld(conn, "url"), [("http://a", "OUDER")])


NU = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


def regel(n, dagen, score=60, **kw):
    return {"url": f"https://voorbeeld.nl/{n}", "identity": f"https://voorbeeld.nl/{n}", "title": f"Titel {n}",
            "score": score, "feed_name": "Bron", "source_type": "web", "text_length": 500, "embedder": "m",
            "academic": False, "timestamp": (NU - timedelta(days=dagen)).isoformat(), **kw}


class Vangnet(unittest.TestCase):
    def links(self, log, vorige=None, gelezen=frozenset()):
        return [i["link"].rsplit("/", 1)[1] for i in gemist.kandidaten(log, NU, vorige, set(gelezen))]

    def test_wachttijd_en_grens(self):
        self.assertEqual(self.links([regel(1, 13), regel(2, 14), regel(3, 30), regel(4, 31)]), ["2", "3"])

    def test_academisch_wacht_langer(self):
        log = [regel(1, 20, academic=True), regel(2, 91, academic=True), regel(3, 366, academic=True)]
        self.assertEqual(self.links(log), ["2"])

    def test_oude_regel_wordt_aan_het_adres_herkend(self):
        r = regel(1, 20, url="https://www.healthaffairs.org/1")
        del r["academic"]
        self.assertEqual(self.links([r]), [])

    def test_actie_sluit_uit_maar_een_automatische_ster_niet(self):
        log = [regel(1, 20, skipped=True), regel(2, 20, read_seen=True), regel(3, 20),
               regel(4, 20, auto_starred=True, added_to_zotero=True)]
        self.assertEqual(self.links(log, gelezen={"https://voorbeeld.nl/3"}), ["4"])

    def test_ander_scoremodel_en_geel_doen_niet_mee(self):
        log = [regel(1, 20, embedder="oud"), regel(2, 20, score=45), regel(3, 20, score=20), regel(4, 20)]
        self.assertEqual(self.links(log), ["3", "4"])

    def test_na_een_lange_pauze_verder_terug(self):
        self.assertEqual(self.links([regel(1, 45)], vorige=NU - timedelta(days=40)), ["1"])

    def test_gedeelde_link_wordt_niet_als_gelezen_gezien(self):
        show = "https://voorbeeld.nl/show"
        log = [regel(n, 20, url=show, identity=f"aflevering-{n}", read_in_nnw=True) for n in (1, 2)]
        uit = gemist.kandidaten(log, NU, None, {show})
        self.assertEqual(len({i["id"] for i in uit}), 2)

    def draai_main(self, *argv, gelezen=frozenset(), log=()):
        with tempfile.TemporaryDirectory() as tmp:
            basis = Path(tmp)
            (basis / "log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in log))
            with mock.patch.object(sys, "argv", ["x", *argv]), mock.patch.object(gemist, "haal_gelezen", lambda: gelezen), \
                 mock.patch.multiple(gemist.paden, SELECTIES=basis / "s", SCORE_LOG=basis / "log.jsonl",
                                     SELECTIE_KEUZES=basis / "k.jsonl"), \
                 mock.patch.object(gemist, "make_sqlite_copy", lambda p: self.kopie(basis)), \
                 mock.patch.object(gemist, "get_zotero_urls", lambda c: set()), \
                 mock.patch.object(gemist, "get_zotero_titles", lambda c: set()), mock.patch("builtins.print") as pr:
                codes = [gemist.main(), gemist.main()]
            return codes, [json.loads(c.args[0]) for c in pr.call_args_list], (basis / "s").exists()

    @staticmethod
    def kopie(basis):
        (basis / "kopie.sqlite").touch()
        return basis / "kopie.sqlite"

    def test_tellen_schrijft_niets(self):
        dagen = (datetime.now(timezone.utc) - NU).days
        codes, uit, geschreven = self.draai_main("--tel", log=[regel(1, 20 - dagen), regel(2, 20 - dagen, score=5)])
        self.assertEqual((codes, geschreven), ([0, 0], False))
        self.assertEqual((uit[0]["gemist"], uit[0]["rood_voor_de_greep"]), (1, 1))

    def test_hooguit_25_wachtend_hoogste_eerst(self):
        def nooit(i):
            return False
        nieuw = [item(n, 50 + n) for n in range(40)] + [item(99, 10)]
        eerste = gemist.vul_aan(nieuw, [], nooit, set())
        self.assertEqual([i["score"] for i in eerste], [*range(89, 64, -1), 10])
        eerste = eerste[:25]
        self.assertEqual(len(gemist.vul_aan(nieuw, eerste, nooit, set())), 1)   # vol: alleen de greep
        gekozen = {s for i in eerste[:5] for s in i["sleutels"]}
        self.assertEqual([i["score"] for i in gemist.vul_aan(nieuw, eerste, nooit, gekozen)], [64, 63, 62, 61, 60, 10])

    def test_een_keer_per_week(self):
        _, uit, _ = self.draai_main()
        self.assertEqual([u["status"] for u in uit], ["ok", "nog niet"])

    def test_onbekende_leesstatus_schrijft_niets(self):
        codes, _, geschreven = self.draai_main(gelezen=None)
        self.assertEqual((codes, geschreven), ([1, 1], False))


class Backfill(MetMap):
    """De koppeling tussen de scout en de lijst, met een namaak-feedreader."""

    def setUp(self):
        super().setUp()
        self.scout = _laad("backfill-scout")
        import feedreader_identity as fi
        self.cache = mock.Mock()
        self.fr = SimpleNamespace(
            canonical_url=fi.canonical_url, aflevering_url=fi.aflevering_url, item_keys=fi.item_keys,
            podcast_cache_id=fi.podcast_cache_id, strip_html=lambda s: s, SHOWNOTES_MIN_LENGTH=5,
            THRESHOLD_GREEN=50, THRESHOLD_YELLOW=40, cache_podcast_shownotes=self.cache)

    def feed(self, *links):
        entries = [{"link": link, "id": f"g{n}", "title": f"Aflevering {n}", "summary": "lange tekst",
                    "enclosures": [{"href": f"https://audio.nl/{n}.mp3"}]} for n, link in enumerate(links)]
        self.fr.feedparser = SimpleNamespace(parse=lambda *a, **k: SimpleNamespace(entries=entries))
        with mock.patch.object(self.scout, "_entry_date", lambda e: "2026-01-01"):
            uit = self.scout.enum_podcast(self.fr, "https://feeds.nl/x", 10)
        return uit[0] if isinstance(uit, tuple) else uit

    def test_afleveringen_met_een_link_blijven_apart(self):
        items = self.feed("https://show.nl", "https://show.nl", "https://show.nl/eigen")
        self.assertEqual([i["gedeelde_link"] for i in items], [True, True, False])
        for i in items:
            i["score"] = 60
        with mock.patch.multiple(sl.paden, SELECTIES=self.map, SELECTIE_KEUZES=self.keuzes):
            n = self.scout.write_selection(self.fr, "podcast", "Show", items, lambda i: False)
        self.assertEqual(n, 3)
        self.assertEqual(self.cache.call_count, 1)   # geen audio-adres onder een gedeelde sleutel
        self.assertEqual(self.cache.call_args.args[-1], "https://audio.nl/2.mp3")

    def test_scholar_houdt_doi_en_type(self):
        v = {"title": "Artikel", "url": "https://pure.nl/a", "date": "2020", "score": 60, "has_content": True,
             "doi": "10.1/x", "auteurs": ["A"], "samenvatting": "s", "_text": "s"}
        with mock.patch.multiple(sl.paden, SELECTIES=self.map, SELECTIE_KEUZES=self.keuzes):
            self.scout.write_selection(self.fr, "scholar", "Naam", [v], lambda i: False)
        blok, = self.blokken()
        self.assertEqual(toevoegen.itemtype(blok["items"][0]), "journalArticle")


if __name__ == "__main__":
    unittest.main()
