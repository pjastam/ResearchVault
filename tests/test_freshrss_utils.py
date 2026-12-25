"""
test_freshrss_utils.py — Tests voor de FreshRSS GReader-laag
=============================================================
Draait op kale stdlib: de opener wordt geïnjecteerd, dus geen netwerk en geen
FreshRSS nodig. Zelfde opzet als test_feedreader_fetch.py.

Aanleiding: `freshrss_fetch_stream` deed `except Exception: return {}`, waardoor
HTTP 400, netwerkfouten, verlopen auth en een echt lege stream ononderscheidbaar
waren. Het leerloop-signaal "gelezen in NNW" kon daardoor droog staan zonder dat
iets het meldde.
"""

import json
import unittest
import urllib.error
from unittest import mock

import freshrss_utils
from freshrss_utils import (
    STREAM_LEEG,
    STREAM_MISLUKT,
    STREAM_OK,
    STREAM_AFGEKAPT,
    STREAM_TIMEOUT,
    freshrss_fetch_stream,
    freshrss_read_stream,
)

BASE = "http://freshrss.test/api"
AUTH = "token123"
STREAM = "user/-/state/com.google/starred"


class FakeOpener:
    """Geeft een JSON-body terug, of werpt een meegegeven exceptie."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append((url, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return json.dumps(self.result).encode("utf-8")


class FakePager:
    """Geeft achtereenvolgens de meegegeven pagina's terug.

    Elke pagina is een dict zoals GReader hem levert: {"items": [...],
    "continuation": "<token>"} — zonder `continuation` is de stroom op.
    Een Exception in de lijst wordt geworpen op die pagina.
    """

    def __init__(self, *pages):
        self.pages = list(pages)
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        page = self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]
        if isinstance(page, Exception):
            raise page
        return json.dumps(page).encode("utf-8")


def pagina(start, aantal, continuation=None, gelezen=False):
    """Bouwt een GReader-pagina met `aantal` items, genummerd vanaf `start`."""
    cats = ["user/-/state/com.google/reading-list"]
    if gelezen:
        cats.append("user/-/state/com.google/read")
    page = {"items": [
        {"id": f"g{i}", "categories": list(cats),
         "alternate": [{"href": f"https://a.test/{i}"}]}
        for i in range(start, start + aantal)
    ]}
    if continuation:
        page["continuation"] = continuation
    return page


class FetchStreamTest(unittest.TestCase):
    def test_items_geven_status_ok(self):
        body = {"items": [{"id": "g1", "alternate": [{"href": "https://a.test/1"}]}]}
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener(body))
        self.assertEqual(res.status, STREAM_OK)
        self.assertTrue(res.ok)
        self.assertFalse(res.failed)
        self.assertEqual(res.items, {"https://a.test/1": "g1"})

    def test_lege_stream_is_leeg_niet_mislukt(self):
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener({"items": []}))
        self.assertEqual(res.status, STREAM_LEEG)
        self.assertFalse(res.failed)
        self.assertEqual(res.items, {})

    def test_http_400_is_mislukt(self):
        exc = urllib.error.HTTPError(BASE, 400, "Bad Request", {}, None)
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener(exc))
        self.assertEqual(res.status, STREAM_MISLUKT)
        self.assertTrue(res.failed)
        self.assertIn("400", str(res.error))

    def test_timeout_is_eigen_status(self):
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener(TimeoutError()))
        self.assertEqual(res.status, STREAM_TIMEOUT)
        self.assertTrue(res.failed)

    def test_urlerror_met_timeout_reden_telt_als_timeout(self):
        exc = urllib.error.URLError(TimeoutError("timed out"))
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener(exc))
        self.assertEqual(res.status, STREAM_TIMEOUT)

    def test_kapotte_json_is_mislukt(self):
        class BadOpener:
            def __call__(self, url, timeout):
                return b"<html>niet eens json</html>"

        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=BadOpener())
        self.assertEqual(res.status, STREAM_MISLUKT)

    def test_item_zonder_bruikbare_alternate_wordt_overgeslagen(self):
        body = {"items": [
            {"id": "g1", "alternate": [{"type": "text/html"}]},
            {"id": "g2", "alternate": [{"href": "https://a.test/2"}]},
        ]}
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, opener=FakeOpener(body))
        self.assertEqual(res.items, {"https://a.test/2": "g2"})


class ReadStreamRouteTest(unittest.TestCase):
    """De read-state komt uit de reading-list, niet uit een eigen read-stream.

    FreshRSS antwoordt op stream/contents/user/-/state/com.google/read met
    HTTP 400. De
    reading-list levert dezelfde items mét hun categorieën, en die dragen de
    read-state — één call, en de URL zit erbij.
    """

    def test_leest_read_state_uit_categories(self):
        body = {"items": [
            {"id": "g1",
             "categories": ["user/-/state/com.google/reading-list",
                            "user/-/state/com.google/read"],
             "alternate": [{"href": "https://a.test/gelezen"}]},
            {"id": "g2",
             "categories": ["user/-/state/com.google/reading-list"],
             "alternate": [{"href": "https://a.test/ongelezen"}]},
        ]}
        res = freshrss_read_stream(BASE, AUTH, opener=FakeOpener(body))
        self.assertEqual(res.status, STREAM_OK)
        self.assertEqual(res.items, {"https://a.test/gelezen": "g1"})

    def test_vraagt_de_reading_list_op_niet_de_read_stream(self):
        opener = FakeOpener({"items": []})
        freshrss_read_stream(BASE, AUTH, opener=opener)
        gevraagde_url = opener.calls[0][0]
        self.assertIn("reading-list", gevraagde_url)
        # De oude route eindigde op .../com.google/read?… — die geeft bij FreshRSS 400.
        self.assertNotIn("com.google/read?", gevraagde_url)

    def test_geen_gelezen_items_is_leeg_niet_mislukt(self):
        body = {"items": [
            {"id": "g2",
             "categories": ["user/-/state/com.google/reading-list"],
             "alternate": [{"href": "https://a.test/ongelezen"}]},
        ]}
        res = freshrss_read_stream(BASE, AUTH, opener=FakeOpener(body))
        self.assertEqual(res.status, STREAM_LEEG)
        self.assertFalse(res.failed)

    def test_mislukte_fetch_blijft_mislukt(self):
        exc = urllib.error.HTTPError(BASE, 500, "Server Error", {}, None)
        res = freshrss_read_stream(BASE, AUTH, opener=FakeOpener(exc))
        self.assertTrue(res.failed)
        self.assertEqual(res.status, STREAM_MISLUKT)

    def test_item_zonder_categories_telt_niet_als_gelezen(self):
        body = {"items": [{"id": "g3", "alternate": [{"href": "https://a.test/x"}]}]}
        res = freshrss_read_stream(BASE, AUTH, opener=FakeOpener(body))
        self.assertEqual(res.items, {})


class PagineringTest(unittest.TestCase):
    """Een stream mag nooit stil bij de paginagrens ophouden.

    `n=1000` geeft hooguit één pagina terug, ook als de stream meer items telt. Een
    verzoeklimiet die zich voordoet als een compleet antwoord — dezelfde
    vermomming als "0 items" bij een mislukte fetch.
    """

    def test_leest_door_tot_de_stream_op_is(self):
        opener = FakePager(
            pagina(0, 3, continuation="tok1"),
            pagina(3, 3, continuation="tok2"),
            pagina(6, 2),  # geen continuation → klaar
        )
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, page_size=3, opener=opener)
        self.assertEqual(res.status, STREAM_OK)
        self.assertEqual(len(res.items), 8)
        self.assertEqual(len(opener.calls), 3)

    def test_geeft_het_continuation_token_mee(self):
        opener = FakePager(pagina(0, 2, continuation="tok1"), pagina(2, 1))
        freshrss_fetch_stream(BASE, AUTH, STREAM, page_size=2, opener=opener)
        self.assertNotIn("c=", opener.calls[0])
        self.assertIn("c=tok1", opener.calls[1])

    def test_eerste_pagina_zonder_continuation_doet_een_ronde(self):
        opener = FakePager(pagina(0, 2))
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, page_size=1000, opener=opener)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(len(res.items), 2)

    def test_veiligheidsgrens_geeft_een_eigen_status(self):
        """Bij de bovengrens stoppen we — maar dan mag het geen 'ok' heten."""
        opener = FakePager(
            pagina(0, 3, continuation="tok1"),
            pagina(3, 3, continuation="tok2"),
            pagina(6, 3, continuation="tok3"),
        )
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, page_size=3,
                                    max_items=6, opener=opener)
        self.assertEqual(res.status, STREAM_AFGEKAPT)
        self.assertTrue(res.failed, "afgekapt telt als onbetrouwbaar")

    def test_storing_op_een_latere_pagina_is_mislukt_niet_gedeeltelijk(self):
        """Een half gelezen stream is niet te onderscheiden van een hele.

        Downstream labelt er negatieven mee, dus gedeeltelijke data stil
        doorgeven zou items als 'niet gelezen' wegzetten die dat wel zijn.
        """
        opener = FakePager(
            pagina(0, 3, continuation="tok1"),
            urllib.error.HTTPError(BASE, 500, "boom", {}, None),
        )
        res = freshrss_fetch_stream(BASE, AUTH, STREAM, page_size=3, opener=opener)
        self.assertEqual(res.status, STREAM_MISLUKT)
        self.assertTrue(res.failed)

    def test_read_stream_pagineert_ook(self):
        opener = FakePager(
            pagina(0, 2, continuation="tok1", gelezen=True),
            pagina(2, 2, gelezen=True),
        )
        res = freshrss_read_stream(BASE, AUTH, page_size=2, opener=opener)
        self.assertEqual(len(res.items), 4)
        self.assertEqual(len(opener.calls), 2)



class LaadGegevensTest(unittest.TestCase):
    """De gegevens komen via paden.instelling: omgeving per variabele, anders het instellingenbestand."""

    def _laad(self, bestand, omgeving):
        import os, tempfile
        from pathlib import Path
        from unittest import mock
        import paden
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / "env"
            env.write_text(bestand)
            with mock.patch.object(paden, "MACHINE_ENV", env), mock.patch.dict(os.environ, omgeving, clear=True):
                return freshrss_utils.load_freshrss_creds()

    def test_uit_het_bestand_en_omgeving_wint_per_variabele(self):
        bestand = 'export FRESHRSS_URL="http://f.test/api"\nFRESHRSS_USER=uit-bestand\nFRESHRSS_API_WACHTWOORD=w\n'
        self.assertEqual(self._laad(bestand, {}),
                         {"url": "http://f.test/api", "user": "uit-bestand", "password": "w"})
        self.assertEqual(self._laad(bestand, {"FRESHRSS_USER": "uit-omgeving"})["user"], "uit-omgeving")

    def test_oude_naam_voor_het_adres_werkt_nog(self):
        self.assertEqual(self._laad("FRESHRSS_HA_URL=http://oud.test/api\n", {})["url"], "http://oud.test/api")

    def test_niets_ingesteld_geeft_lege_waarden(self):
        self.assertEqual(self._laad("", {}), {"url": "", "user": "", "password": ""})


class SterTest(unittest.TestCase):
    """Alleen wat niet gesterd is komt terug, zodat de wachtrij leeg kan lopen."""

    def _ster(self, stream, urls, fout_bij=()):
        class Antwoord:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def urlopen(req, timeout):
            if any(f"i={i}&".encode() in req.data for i in fout_bij):
                raise OSError("weg")
            return Antwoord()

        with mock.patch.object(freshrss_utils, "freshrss_fetch_stream", return_value=stream), \
             mock.patch.object(freshrss_utils.urllib.request, "urlopen", urlopen):
            return freshrss_utils.freshrss_star_by_urls("http://f.test/api", "auth", "post", urls)

    def test_geeft_onvindbare_en_mislukte_urls_terug(self):
        stream = freshrss_utils.StreamResult({"a": "1", "b": "2"}, STREAM_OK)
        self.assertEqual(self._ster(stream, ["a", "b", "weg"], fout_bij=("2",)), ["b", "weg"])

    def test_alles_gelukt_is_een_lege_lijst(self):
        stream = freshrss_utils.StreamResult({"a": "1"}, STREAM_OK)
        self.assertEqual(self._ster(stream, ["a"]), [])

    def test_mislukte_lookup_is_geen_uitkomst(self):
        stream = freshrss_utils.StreamResult({}, freshrss_utils.STREAM_MISLUKT)
        self.assertIsNone(self._ster(stream, ["a"]))


class TestMaskeerGeheimen(unittest.TestCase):
    """Regressietests tegen een tokenlek via het foutpad.

    Een verkeerd samengestelde URL laat urllib de melding
    "unknown url type: '<gebruiker>/<40 hex>/reader/api/...'" werpen, mét de
    GReader-auth-token erin. Zo'n melding kan in een log of als tool-output in
    een LLM-context belanden; het foutpad is een route die verder niets afdekt.
    """

    NEP_AUTH = "gebruiker/0123456789abcdef0123456789abcdef01234567"

    def test_greader_auth_wordt_gemaskeerd(self):
        tekst = f"unknown url type: '{self.NEP_AUTH}/reader/api/0/subscription/list'"
        uit = freshrss_utils.maskeer_geheimen(tekst)
        self.assertNotIn("01234567", uit)
        self.assertIn("verwijderd", uit)

    def test_query_sleutels_worden_gemaskeerd(self):
        tekst = ("http://host:7077/i/?c=feed&a=actualize&id=13"
                 "&user=alice&token=abc123geheim")
        uit = freshrss_utils.maskeer_geheimen(tekst)
        self.assertNotIn("abc123geheim", uit)
        self.assertIn("id=13", uit)          # niet-geheime parameters blijven staan

    def test_wachtwoordvelden_worden_gemaskeerd(self):
        for sleutel in ("Passwd", "password", "wachtwoord", "api_key"):
            uit = freshrss_utils.maskeer_geheimen(f"{sleutel}=zeergeheim&x=1")
            self.assertNotIn("zeergeheim", uit, sleutel)

    def test_losse_lange_hex_wordt_gemaskeerd(self):
        uit = freshrss_utils.maskeer_geheimen("hash " + "a" * 40)
        self.assertNotIn("a" * 40, uit)

    def test_gewone_meldingen_blijven_leesbaar(self):
        for tekst in ("HTTP Error 400: Bad Request", "timed out", "id=13 klaar"):
            self.assertEqual(freshrss_utils.maskeer_geheimen(tekst), tekst)

    def test_lege_invoer(self):
        self.assertEqual(freshrss_utils.maskeer_geheimen(""), "")

    def test_streamresult_maskeert_de_exceptie(self):
        exc = urllib.error.URLError(f"unknown url type: '{self.NEP_AUTH}/reader'")
        res = freshrss_utils.StreamResult({}, freshrss_utils.STREAM_MISLUKT, exc)
        self.assertNotIn("01234567", str(res.error))
        self.assertIsNotNone(res._exc)       # rauwe exceptie blijft voor lokaal debuggen

    def test_streamresult_zonder_fout(self):
        res = freshrss_utils.StreamResult({}, freshrss_utils.STREAM_OK)
        self.assertIsNone(res.error)


if __name__ == "__main__":
    unittest.main()
