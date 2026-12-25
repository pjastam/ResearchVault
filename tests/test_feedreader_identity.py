"""
test_feedreader_identity.py — Unittests voor de identiteitssleutel

Draait op kale stdlib (CI heeft geen pip-install-stap):
    PYTHONPATH=bin python3 -m unittest discover -s tests -p 'test_feedreader_identity.py' -v
"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedreader_identity as fi
from feedreader_identity import (
    TRACKING_PARAMS_PER_HOST,
    canonical_url,
    dedupe_by_url,
    digest_selectie,
    item_identity,
    item_keys,
    logboek_onterecht_leeg,
    recente_identiteiten,
)


class TestGerapporteerdeBug(unittest.TestCase):
    """De concrete regressie: PubMed's ff= liet items dagelijks terugkeren.

    Beide URLs wijzen naar hetzelfde artikel in twee opeenvolgende pipeline-runs;
    alleen ff=, een tijdstempel, verschilt.
    """

    BASE = ("https://pubmed.ncbi.nlm.nih.gov/12345678/"
            "?utm_source=Other&utm_medium=rss&utm_campaign=None"
            "&utm_content=1VCF4_1oOVazbJoli5IZNQujrUQMxHsnQskPIE_UxXHtfOUEAc&fc=None")

    def test_zelfde_artikel_over_twee_runs(self):
        run1 = f"{self.BASE}&ff=20260816030418&v=2.20.1"
        run2 = f"{self.BASE}&ff=20260816070654&v=2.20.1"
        self.assertEqual(canonical_url(run1), canonical_url(run2))

    def test_overleeft_api_versiebump(self):
        """v= kan verspringen, bijvoorbeeld van 2.20.0.post5 naar 2.20.1."""
        oud = f"{self.BASE}&ff=20260805011630&v=2.20.0.post5+40e1b98"
        nieuw = f"{self.BASE}&ff=20260816030418&v=2.20.1"
        self.assertEqual(canonical_url(oud), canonical_url(nieuw))

    def test_sleutel_bevat_geen_ruis_meer(self):
        self.assertEqual(
            canonical_url(f"{self.BASE}&ff=20260816030418&v=2.20.1"),
            "https://pubmed.ncbi.nlm.nih.gov/12345678",
        )

    def test_verschillende_artikelen_blijven_verschillend(self):
        a = f"{self.BASE}&ff=20260816030418&v=2.20.1"
        b = a.replace("12345678", "12345679")
        self.assertNotEqual(canonical_url(a), canonical_url(b))


class TestYouTubeIdentiteit(unittest.TestCase):
    """De gevaarlijkste faalmodus: alle video's die samenklappen tot één item."""

    def test_v_blijft_behouden_op_youtube(self):
        self.assertIn("v=dQw4w9WgXcQ", canonical_url(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ"))

    def test_twee_videos_blijven_gescheiden(self):
        self.assertNotEqual(
            canonical_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            canonical_url("https://www.youtube.com/watch?v=-0kJLh9du4c"),
        )

    def test_zelfde_video_met_campagneruis(self):
        self.assertEqual(
            canonical_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            canonical_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"
                          "&utm_source=rss&fbclid=xyz"),
        )


class TestDenylistBeleid(unittest.TestCase):
    """Onbekende parameters blijven staan — falen richting duplicaten."""

    def test_onbekende_parameter_blijft(self):
        self.assertIn("artikelid=1234", canonical_url(
            "https://voorbeeld.nl/nieuws?artikelid=1234"))

    def test_v_blijft_op_onbekende_host(self):
        """'v' staat NIET globaal op de denylist — alleen per host."""
        self.assertIn("v=abc", canonical_url("https://voorbeeld.nl/x?v=abc"))

    def test_alleen_pubmed_heeft_een_per_host_regel(self):
        self.assertEqual(set(TRACKING_PARAMS_PER_HOST), {"pubmed.ncbi.nlm.nih.gov"})


class TestNormalisatie(unittest.TestCase):

    def test_parametervolgorde_maakt_niet_uit(self):
        self.assertEqual(
            canonical_url("https://voorbeeld.nl/a?x=1&y=2"),
            canonical_url("https://voorbeeld.nl/a?y=2&x=1"),
        )

    def test_afsluitende_slash(self):
        self.assertEqual(
            canonical_url("https://pure.eur.nl/en/publications/framework/"),
            canonical_url("https://pure.eur.nl/en/publications/framework"),
        )

    def test_fragment_valt_weg(self):
        self.assertEqual(
            canonical_url("https://voorbeeld.nl/a#sectie-3"),
            canonical_url("https://voorbeeld.nl/a"),
        )

    def test_hoofdletters_in_host_en_schema(self):
        self.assertEqual(
            canonical_url("HTTPS://Voorbeeld.NL/a"),
            canonical_url("https://voorbeeld.nl/a"),
        )

    def test_pad_blijft_hoofdlettergevoelig(self):
        """Paden zijn dat op de meeste servers wél."""
        self.assertNotEqual(
            canonical_url("https://voorbeeld.nl/Artikel"),
            canonical_url("https://voorbeeld.nl/artikel"),
        )

    def test_www_wordt_niet_gestript(self):
        """Conservatief: www en bare host kunnen verschillende sites zijn."""
        self.assertNotEqual(
            canonical_url("https://www.voorbeeld.nl/a"),
            canonical_url("https://voorbeeld.nl/a"),
        )

    def test_www_prefix_vindt_wel_de_per_host_regel(self):
        self.assertEqual(
            canonical_url("https://www.pubmed.ncbi.nlm.nih.gov/1/?v=2.20.1"),
            "https://www.pubmed.ncbi.nlm.nih.gov/1",
        )


class TestRobuustheid(unittest.TestCase):
    """Een kapotte URL mag nooit een hele pipeline-run laten klappen."""

    def test_lege_invoer(self):
        self.assertEqual(canonical_url(""), "")
        self.assertEqual(canonical_url("   "), "")

    def test_geen_host(self):
        self.assertEqual(canonical_url("mailto:iemand@voorbeeld.nl"),
                         "mailto:iemand@voorbeeld.nl")
        self.assertEqual(canonical_url("gewoon-tekst"), "gewoon-tekst")

    def test_lege_urls_vallen_niet_samen(self):
        """Twee items zonder URL mogen elkaar niet wegdedupen."""
        self.assertEqual(canonical_url(""), canonical_url(""))  # documenteert
        # ...daarom moet de aanroeper items zonder URL overslaan, niet dedupen.

    def test_parameter_zonder_waarde_blijft(self):
        self.assertIn("vlag=", canonical_url("https://voorbeeld.nl/a?vlag="))

    def test_idempotent(self):
        u = "https://pubmed.ncbi.nlm.nih.gov/12345678/?ff=123&v=2.20.1"
        self.assertEqual(canonical_url(canonical_url(u)), canonical_url(u))


class TestItemIdentity(unittest.TestCase):
    """Guid eerst, canonieke URL als terugval. De guids hieronder hebben de
    vorm waarin de betreffende feeds ze leveren."""

    def test_pubmed_guid_overleeft_link_churn(self):
        link = ("https://pubmed.ncbi.nlm.nih.gov/12345678/?utm_source=Other"
                "&fc=None&ff={}&v=2.20.1")
        self.assertEqual(
            item_identity(link.format("20260816030418"), "pubmed:12345678"),
            item_identity(link.format("20260816070654"), "pubmed:12345678"),
        )

    def test_captivate_afleveringen_blijven_gescheiden(self):
        """DE regressie voor het stille verlies: identieke link, andere guid."""
        showpagina = "https://podcast.example/een-show/"
        self.assertNotEqual(
            item_identity(showpagina, "9499d371-5688-4f21-a45d-558fd0e82723"),
            item_identity(showpagina, "9e2b8630-6ffd-4702-b549-6980ee6ca643"),
        )

    def test_pure_co_auteurs_blijven_samenvallen(self):
        """Zelfde paper via de feeds van twee co-auteurs."""
        guid = ("https://pure.eur.nl/en/publications/"
                "voorbeeld-van-een-publicatie/")
        self.assertEqual(item_identity(guid, guid), item_identity(guid, guid))
        self.assertEqual(item_identity(guid, guid), canonical_url(guid))

    def test_zonder_guid_terugval_op_link(self):
        link = "https://voorbeeld.nl/artikel?utm_source=rss"
        self.assertEqual(item_identity(link), canonical_url(link))
        self.assertEqual(item_identity(link, None), canonical_url(link))
        self.assertEqual(item_identity(link, "   "), canonical_url(link))

    def test_guid_in_url_vorm_wordt_gecanonicaliseerd(self):
        """Mocht een feed ooit tracking in de guid zetten."""
        self.assertEqual(
            item_identity("x", "https://tweakers.net/nieuws/234180?utm_source=rss"),
            "https://tweakers.net/nieuws/234180",
        )

    def test_opaque_guid_gaat_ongewijzigd_door(self):
        self.assertEqual(item_identity("x", "pubmed:12345678"), "pubmed:12345678")
        self.assertEqual(item_identity("x", "yt:video:dQw4w9WgXcQ"),
                         "yt:video:dQw4w9WgXcQ")

    def test_guid_wint_van_link(self):
        """Anders zou de link-churn alsnog doorwerken."""
        self.assertEqual(
            item_identity("https://a.nl/1?ff=1", "vast-id"),
            item_identity("https://b.nl/2?ff=2", "vast-id"),
        )


class TestItemKeys(unittest.TestCase):
    """De sleutelverzameling die de overgang naar guid-identiteiten draagt."""

    PUBMED_LINK = ("https://pubmed.ncbi.nlm.nih.gov/12345678/?utm_source=Other"
                   "&fc=None&ff=20260816030418&v=2.20.1")

    def test_bevat_beide_vormen(self):
        keys = item_keys(self.PUBMED_LINK, "pubmed:12345678")
        self.assertIn("pubmed:12345678", keys)
        self.assertIn("https://pubmed.ncbi.nlm.nih.gov/12345678", keys)

    def test_matcht_historische_logregel(self):
        """Regels van vóór 16 aug 2026 dragen alleen de canonieke URL.

        Zonder deze match zou de eerste run na de fix élk item als nieuw zien —
        nog één volledige duplicatengolf in NetNewsWire.
        """
        historie = {"https://pubmed.ncbi.nlm.nih.gov/12345678"}
        keys = item_keys(self.PUBMED_LINK, "pubmed:12345678")
        self.assertTrue(any(k in historie for k in keys))

    def test_youtube_matcht_zowel_guid_als_url(self):
        """backfill-scout.py kent via yt-dlp alleen de URL-vorm."""
        keys = item_keys("https://www.youtube.com/watch?v=abcdefghijk",
                         "yt:video:abcdefghijk")
        self.assertIn("yt:video:abcdefghijk", keys)
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", keys)

    def test_gedeelde_link_valt_terug_op_alleen_guid(self):
        """Captivate: showpagina bij élke aflevering, dus URL-vorm uitschakelen."""
        showpagina = "https://podcast.example/een-show/"
        a = item_keys(showpagina, "9499d371-5688-4f21-a45d-558fd0e82723",
                      link_is_shared=True)
        b = item_keys(showpagina, "9e2b8630-6ffd-4702-b549-6980ee6ca643",
                      link_is_shared=True)
        self.assertEqual(a, ("9499d371-5688-4f21-a45d-558fd0e82723",))
        self.assertFalse(set(a) & set(b), "afleveringen mogen niet overlappen")

    def test_zonder_de_vlag_zouden_afleveringen_botsen(self):
        """Documenteert waaróm link_is_shared bestaat."""
        showpagina = "https://podcast.example/een-show/"
        a = item_keys(showpagina, "uuid-1")
        b = item_keys(showpagina, "uuid-2")
        self.assertTrue(set(a) & set(b))

    def test_pure_co_auteurs_delen_een_sleutel(self):
        link = ("https://pure.eur.nl/en/publications/"
                "voorbeeld-van-een-publicatie/")
        eerste = item_keys(link, link)
        tweede = item_keys(link, link)
        self.assertTrue(set(eerste) & set(tweede))

    def test_zonder_guid_alleen_de_url(self):
        self.assertEqual(item_keys("https://voorbeeld.nl/a?utm_source=x"),
                         ("https://voorbeeld.nl/a",))

    def test_leeg_item_levert_geen_sleutels(self):
        """Anders zouden alle URL-loze items elkaar wegdedupen."""
        self.assertEqual(item_keys("", None), ())
        self.assertEqual(item_keys("", "", link_is_shared=True), ())


class TestDedupeByUrl(unittest.TestCase):
    """Telt de gelabelde dataset per artikel in plaats van per logregel."""

    def test_churn_valt_samen(self):
        """43 logregels van hetzelfde erratum → één artikel."""
        rows = [{"url": f"https://pubmed.ncbi.nlm.nih.gov/12345678/?ff={i}", "score": 71}
                for i in range(43)]
        self.assertEqual(len(dedupe_by_url(rows)), 1)

    def test_eerste_rij_wint(self):
        rows = [{"url": "https://a.nl/1?ff=1", "score": 90},
                {"url": "https://a.nl/1?ff=2", "score": 10}]
        self.assertEqual(dedupe_by_url(rows)[0]["score"], 90)

    def test_verschillende_artikelen_blijven(self):
        rows = [{"url": "https://a.nl/1"}, {"url": "https://a.nl/2"}]
        self.assertEqual(len(dedupe_by_url(rows)), 2)

    def test_rijen_zonder_url_dedupen_elkaar_niet(self):
        rows = [{"url": ""}, {"url": ""}, {}, {"url": "https://a.nl/1"}]
        self.assertEqual(len(dedupe_by_url(rows)), 4)

    def test_lege_invoer(self):
        self.assertEqual(dedupe_by_url([]), [])

    def test_alternatieve_sleutelnaam(self):
        rows = [{"link": "https://a.nl/1?ff=1"}, {"link": "https://a.nl/1?ff=2"}]
        self.assertEqual(len(dedupe_by_url(rows, url_key="link")), 1)



class TestAfleveringUrl(unittest.TestCase):
    GUID = "0a1b2c3d-1111-2222-3333-0a1b2c3d4e5f"
    SHOW = "9f8e7d6c-1111-2222-3333-9f8e7d6c5b4a"

    def test_captivate(self):
        self.assertEqual(fi.aflevering_url("https://feeds.captivate.fm/een-show/", self.GUID),
                         f"https://player.captivate.fm/episode/{self.GUID}")

    def test_redcircle(self):
        self.assertEqual(fi.aflevering_url(f"https://feeds.redcircle.com/{self.SHOW}", self.GUID),
                         f"https://redcircle.com/shows/{self.SHOW}/episodes/{self.GUID}")

    def test_onbekende_host_of_ander_nummer_geeft_niets(self):
        self.assertEqual(fi.aflevering_url("https://feeds.example.org/show", self.GUID), "")
        for guid in ("", None, "aflevering-12", self.GUID + "/../x"):
            self.assertEqual(fi.aflevering_url("https://feeds.captivate.fm/een-show/", guid), "")

    def test_bekende_aflevering_blijft_bekend(self):
        """Het nieuwe adres mag een al gelogde aflevering niet opnieuw in de feed zetten."""
        oud = fi.item_keys("https://show.test/", self.GUID, link_is_shared=True)
        nieuw = fi.item_keys(fi.aflevering_url("https://feeds.captivate.fm/s/", self.GUID),
                             self.GUID, link_is_shared=False)
        self.assertTrue(set(oud) & set(nieuw))


class TestPodcastCacheIds(unittest.TestCase):
    """Regressietests bij gemiste cache-treffers.

    De cache-sleutel is md5 van de rúwe feed-link; de URL in het Zotero-item komt van
    elders en kan verschillen op precies één as: het schema. Beide richtingen komen voor.
    """

    # Zotero had http, de feedreader-cache https.
    AIREPORT_ZOTERO = ("http://www.aireport.nl/podcast/s/aireport/"
                       "een_aflevering_met_een_lange_titel_in_het_pad")
    AIREPORT_CACHE = "https" + AIREPORT_ZOTERO[4:]

    # Precies andersom.
    BBC_ZOTERO = "https://www.bbc.co.uk/programmes/m0000000"
    BBC_CACHE = "http://www.bbc.co.uk/programmes/m0000000"

    def test_schrijfsleutel_blijft_de_ruwe_md5(self):
        # De schrijfkant mag niet verschuiven, anders wordt de hele cache wees.
        self.assertEqual(fi.podcast_cache_id(self.AIREPORT_CACHE),
                         "podcast_e9a019bd4240e14962728bf314679a39")

    def test_http_vindt_de_https_entry(self):
        self.assertIn(fi.podcast_cache_id(self.AIREPORT_CACHE),
                      fi.podcast_cache_ids(self.AIREPORT_ZOTERO))

    def test_https_vindt_de_http_entry(self):
        self.assertIn(fi.podcast_cache_id(self.BBC_CACHE),
                      fi.podcast_cache_ids(self.BBC_ZOTERO))

    def test_exacte_treffer_staat_vooraan(self):
        # Zo blijft de gangbare weg één bestandstoets, niet twee.
        ids = fi.podcast_cache_ids(self.BBC_ZOTERO)
        self.assertEqual(ids[0], fi.podcast_cache_id(self.BBC_ZOTERO))

    def test_precies_twee_kandidaten(self):
        # Denylist-beleid: alleen de gemeten as. Geen slash- of www-varianten.
        self.assertEqual(len(fi.podcast_cache_ids(self.BBC_ZOTERO)), 2)

    def test_niet_http_schema_geeft_een_kandidaat(self):
        self.assertEqual(len(fi.podcast_cache_ids("ftp://voorbeeld.nl/aflevering")), 1)

    def test_lege_url_geeft_niets(self):
        self.assertEqual(fi.podcast_cache_ids(""), [])
        self.assertEqual(fi.podcast_cache_ids("   "), [])

    def test_verschillende_afleveringen_botsen_niet(self):
        a = set(fi.podcast_cache_ids(self.AIREPORT_ZOTERO))
        b = set(fi.podcast_cache_ids(self.BBC_ZOTERO))
        self.assertEqual(a & b, set())


class TestLeegLogboek(unittest.TestCase):
    """De guard tegen een verdwenen logboek: logboek weg, feeds vol oude items."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.serve = Path(tmp.name)

    def test_leeg_logboek_met_bestaande_feeds_is_fout(self):
        (self.serve / "filtered-webpage.xml").touch()
        self.assertTrue(logboek_onterecht_leeg(set(), self.serve, {}))

    def test_verse_installatie_mag_leeg_beginnen(self):
        self.assertFalse(logboek_onterecht_leeg(set(), self.serve, {}))

    def test_tv_feed_telt_niet_als_eerdere_run(self):
        (self.serve / "filtered-tv.xml").touch()
        self.assertFalse(logboek_onterecht_leeg(set(), self.serve, {}))

    def test_gevuld_logboek_is_geen_fout(self):
        (self.serve / "filtered-webpage.xml").touch()
        self.assertFalse(logboek_onterecht_leeg({"pubmed:1"}, self.serve, {}))

    def test_bewuste_reset_via_omgeving(self):
        (self.serve / "filtered-webpage.xml").touch()
        env = {"FEEDREADER_ALLOW_EMPTY_LOG": "1"}
        self.assertFalse(logboek_onterecht_leeg(set(), self.serve, env))


class TestRecenteIdentiteiten(unittest.TestCase):
    NU = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)

    def schrijf(self, regels):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pad = Path(tmp.name) / "score_log.jsonl"
        pad.write_text("\n".join(regels) + "\n", encoding="utf-8")
        return pad

    def regel(self, dagen_geleden, **velden):
        moment = self.NU - timedelta(days=dagen_geleden)
        return json.dumps({"timestamp": moment.isoformat(), **velden})

    def test_venstergrens(self):
        pad = self.schrijf([
            self.regel(7, identity="pubmed:op-de-grens"),
            self.regel(7.01, identity="pubmed:net-te-oud"),
        ])
        self.assertEqual(recente_identiteiten(pad, self.NU, 7), {"pubmed:op-de-grens"})

    def test_regel_zonder_identity_valt_terug_op_url(self):
        url = "https://example.org/artikel?utm_source=rss"
        pad = self.schrijf([self.regel(1, url=url)])
        self.assertEqual(recente_identiteiten(pad, self.NU, 7), {canonical_url(url)})

    def test_kapotte_regels_worden_overgeslagen(self):
        pad = self.schrijf([
            "dit is geen json",
            json.dumps({"identity": "pubmed:zonder-tijd"}),
            json.dumps({"timestamp": "onzin", "identity": "pubmed:foute-tijd"}),
            json.dumps({"timestamp": None, "identity": "pubmed:geen-tijd"}),
            self.regel(1, identity="pubmed:goed"),
        ])
        self.assertEqual(recente_identiteiten(pad, self.NU, 7), {"pubmed:goed"})

    def test_tijd_zonder_zone_telt_als_utc(self):
        pad = self.schrijf([json.dumps({
            "timestamp": "2026-11-05T12:00:00", "identity": "pubmed:naief",
        })])
        self.assertEqual(recente_identiteiten(pad, self.NU, 7), {"pubmed:naief"})

    def test_ontbrekend_logboek_geeft_lege_set(self):
        self.assertEqual(recente_identiteiten(Path("/bestaat/niet"), self.NU, 7), set())


class TestDigestSelectie(unittest.TestCase):
    @staticmethod
    def titels(selectie):
        return [i["titel"] for i in selectie]

    def test_nieuw_en_recent_wel_ouder_niet(self):
        items = [
            {"titel": "nieuw", "keys": ("a",)},
            {"titel": "recent", "keys": ("b",)},
            {"titel": "ouder", "keys": ("c",)},
        ]
        selectie = digest_selectie(items, eerder_gezien={"b", "c"}, recent={"b"})
        self.assertEqual(self.titels(selectie), ["nieuw", "recent"])

    def test_dubbel_binnen_de_run_telt_een_keer(self):
        items = [
            {"titel": "eerste", "keys": ("a", "u")},
            {"titel": "tweede", "keys": ("b", "u")},
        ]
        self.assertEqual(self.titels(digest_selectie(items, set(), set())), ["eerste"])

    def test_dubbel_van_een_oud_item_laat_de_andere_vorm_niet_door(self):
        items = [
            {"titel": "eerste", "keys": ("c", "u")},
            {"titel": "tweede", "keys": ("d", "u")},
        ]
        self.assertEqual(digest_selectie(items, {"c", "u"}, set()), [])

    def test_items_zonder_sleutel_blijven_staan(self):
        items = [{"titel": "x", "keys": ()}, {"titel": "y", "keys": ()}]
        self.assertEqual(self.titels(digest_selectie(items, {"a"}, set())), ["x", "y"])

    def test_volgorde_blijft_behouden(self):
        items = [{"titel": t, "keys": (t,)} for t in ("hoog", "midden", "laag")]
        selectie = digest_selectie(items, set(), set())
        self.assertEqual(self.titels(selectie), ["hoog", "midden", "laag"])


if __name__ == "__main__":
    unittest.main()
