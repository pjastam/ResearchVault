"""
feedreader_identity.py — Stabiele identiteit voor feed-items
=============================================================
Eén functie, ``canonical_url()``, die van een feed-link een sleutel maakt die
hetzelfde artikel over meerdere fetches en meerdere feeds heen herkent.

**Waarom dit bestaat.** De feedreader gebruikte de ruwe ``entry.link`` als
identiteit op drie plekken: het dedup-filter, het logboek en de Atom-``<id>``.
Een URL is echter een *locatie*, geen *identiteit* — publishers hangen er vrij
parameters aan. PubMed plakt bij elke fetch ``ff=<timestamp>`` aan de link:

    .../12345678/?utm_source=Other&fc=None&ff=20260816030418&v=2.20.1
                                            ^^^^^^^^^^^^^^^^ verandert per fetch

Daardoor zag elke pipeline-run hetzelfde artikel als nieuw, kreeg het een nieuwe
Atom-``<id>``, en toonde NetNewsWire het opnieuw — met bij elke run een
overtollige regel in ``score_log.jsonl``.

**Beleid: denylist, niet allowlist.** Onbekende parameters blijven staan. Een
gemiste trackingparameter kost duplicaten — zichtbaar en makkelijk te
diagnosticeren. Een te agressieve strip laat artikelen stil samenklappen, en
ontbrekende items maken geen geluid.

Alleen stdlib, zodat ``test_feedreader_identity.py`` in CI draait zonder
pip-install-stap (net als ``feedreader_fetch.py``).
"""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# ── Globale denylist ────────────────────────────────────────────────────────
# Elke regel berust op een meting in een score_log.jsonl. De
# beslissende toets: varieert de parameter bínnen dezelfde host+pad? Zo ja, dan
# verandert hij terwijl het artikel gelijk blijft — dus tracking.
TRACKING_PARAMS = frozenset({
    # De hoofdschuldige: PubMed's fetch-timestamp. Een nieuwe waarde voor één
    # en dezelfde pagina bij elke pipeline-run.
    "ff",
    # PubMed, altijd letterlijk "None" — nul onderscheidend vermogen.
    "fc",
    # De UTM-familie is per definitie campagne-tracking.
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
    # ScienceDirect, altijd "rss_sd_all".
    "dgcid",
    # Wiley + Health Affairs, altijd "R".
    "af",
    # NPO-podcasts. Redundant: het pad bevat het aflevering-id al
    # (/file/<programma>/<id>/...), dus elk pad hoort bij precies één
    # aflevering.
    "awCollectionid", "awEpisodeid",
    # Preventief — niet gemeten, maar universeel click-tracking.
    "fbclid", "gclid",
})

# ── Per-host uitbreidingen ──────────────────────────────────────────────────
# Bewust NIET globaal. "v" is een parameternaam met tegengestelde rollen:
#
#   www.youtube.com          één pad (/watch) · een eigen v-waarde per video
#                            → v IS de video-identiteit; strippen klapt alle
#                              video's op één item
#   pubmed.ncbi.nlm.nih.gov  veel paden · een paar v-waarden
#                            (bv. "2.20.1") → API-versie
#
# Sleutel zonder "www."-prefix; de lookup normaliseert dat.
TRACKING_PARAMS_PER_HOST = {
    "pubmed.ncbi.nlm.nih.gov": frozenset({"v"}),
}


def _host_key(host: str) -> str:
    """Lookup-sleutel voor TRACKING_PARAMS_PER_HOST (zonder www-prefix)."""
    return host[4:] if host.startswith("www.") else host


def item_identity(link: str, guid: str | None = None) -> str:
    """Geeft de identiteitssleutel van een feed-item: guid eerst, link als terugval.

    De RSS-``<guid>`` is de sleutel die de publisher zélf als identiteit bedoelt,
    en op elke gemeten feed is hij minstens zo goed als de link:

    ==================  ==========================  ==========================
    feed                guid                        link
    ==================  ==========================  ==========================
    PubMed              ``pubmed:12345678`` stabiel churnt per fetch (``ff=``)
    PURE (EUR/VU)       = de link, schoon           schoon — beide co-auteur-
                                                    feeds geven dezelfde guid,
                                                    dus cross-feed merging blijft
    Captivate-podcast   UUID per aflevering         showpagina, voor álle
                                                    afleveringen identiek
    Tweakers            al canoniek                 met parameters
    ==================  ==========================  ==========================

    De Captivate-rij is de reden dat dit niet puur op de URL kan: zulke
    podcastfeeds geven bij
    elke aflevering dezelfde showpagina als link. Een URL-only sleutel ziet
    aflevering 2 dan als duplicaat van aflevering 1 en gooit hem weg — stil.

    Een guid die zélf een URL is wordt gecanonicaliseerd (mocht een feed ooit
    trackingparameters in de guid zetten); een opaque guid gaat ongewijzigd door.

    Bekende faalmodus: een feed die zijn guids hergenereert geeft duplicaten.
    Dat is de gekozen faalrichting — zichtbaar en te diagnosticeren, in plaats
    van items die stil verdwijnen.
    """
    g = (guid or "").strip()
    if g:
        return canonical_url(g) if "://" in g else g
    return canonical_url(link)


def dedupe_by_url(rows: list[dict], url_key: str = "url") -> list[dict]:
    """Houdt één rij per artikel over, op canonieke URL.

    Gebruikt door ``feedreader-learn.py`` bij het opbouwen van de gelabelde
    dataset. Tot 16 aug 2026 kreeg hetzelfde artikel bij elke run een nieuwe
    logregel (PubMed's ``ff=<timestamp>``), waardoor één opgeslagen artikel
    tientallen keren als positief meetelde. Bij de bron verholpen, maar een
    logboek van vóór die datum draagt de scheefgroei nog.

    Sleutel is bewust de canonieke URL en niet het ``identity``-veld: dat veld
    bestaat alleen op regels van ná die datum, dus op de guid sleutelen zou een
    artikel in een oude en een nieuwe helft splitsen — precies de scheefgroei
    die dit moet wegnemen.

    Bekende beperking: podcastfeeds die bij elke aflevering dezelfde showpagina
    als link geven (Captivate/RedCircle) vallen hier per show samen in plaats
    van per aflevering. Dat raakt alleen deze statistiek, niet de labels zelf.

    Rijen zonder bruikbare URL blijven allemaal staan — die mogen elkaar niet
    wegdedupen.
    """
    gezien: set[str] = set()
    uniek: list[dict] = []
    for row in rows:
        key = canonical_url(row.get(url_key, ""))
        if key:
            if key in gezien:
                continue
            gezien.add(key)
        uniek.append(row)
    return uniek


def item_keys(link: str, guid: str | None = None,
              link_is_shared: bool = False) -> tuple[str, ...]:
    """Alle sleutelvormen waaronder dit item bekend kan zijn.

    Een item matcht als *één* van deze sleutels al gezien is. Twee vormen zijn
    nodig omdat de identiteitsruimte heterogeen is:

    * de guid-vorm (``pubmed:12345678``, ``yt:video:abcdefghijk``, een UUID);
    * de canonieke URL, die de historie draagt — ``score_log.jsonl`` bevat van
      vóór 16 aug 2026 alleen URLs, en ``backfill-scout.py`` kan via yt-dlp
      sowieso geen guid berekenen.

    ``link_is_shared`` zet de URL-vorm uit. Zet hem als de link binnen dezelfde
    feed-fetch bij meer dan één item voorkomt: dan onderscheidt hij niets. De
    Captivate-podcasts geven bij élke aflevering de showpagina als link — met de
    URL-vorm erbij zou aflevering 2 als duplicaat van aflevering 1 gelden en stil
    verdwijnen. Alleen de guid is daar bruikbaar.

    Zonder die vlag wint de historie-compatibiliteit: doet een feed het netjes,
    dan matcht de canonieke URL de bestaande logregels en blijft de overgang naar
    guid-identiteiten onzichtbaar — geen eenmalige duplicatengolf.
    """
    keys: list[str] = []
    ident = item_identity(link, guid)
    if ident:
        keys.append(ident)
    if not link_is_shared:
        cu = canonical_url(link)
        if cu and cu not in keys:
            keys.append(cu)
    return tuple(keys)


def logboek_onterecht_leeg(identiteiten, serve_dir, environ) -> bool:
    """True als het logboek leeg is op een installatie die al eerder draaide.

    Een leeg logboek laat de ontdubbeling niets tegenhouden: elk item in het
    leeftijdsvenster gaat dan opnieuw de feeds in. Wie ``score_log.jsonl`` ook
    maar even wegzet, krijgt van de run die daarin valt alle oude items terug,
    en de feedlezer toont ze als nieuw. Op een verse
    installatie zijn er nog geen feeds, en daar is een leeg logboek normaal.

    shortcut: vangt geen gedeeltelijk afgekapt logboek, upgraden als dat ooit voorkomt
    """
    if identiteiten or environ.get("FEEDREADER_ALLOW_EMPTY_LOG"):
        return False
    # Niet filtered-*.xml: een feed van een ander programma in deze map (bv. filtered-tv.xml) zegt niets over deze run.
    return any(
        (Path(serve_dir) / f"filtered-{naam}.xml").exists()
        for naam in ("webpage", "youtube", "podcast")
    )


def recente_identiteiten(path, now: datetime, dagen: int) -> set[str]:
    """Sleutels van logregels uit de laatste ``dagen`` dagen.

    Dezelfde twee sleutelvormen als ``load_existing_log()`` in
    ``feedreader-score.py``. Regels zonder leesbare tijdstempel tellen niet mee.
    """
    path = Path(path)
    if not path.exists():
        return set()
    grens = now - timedelta(days=dagen)
    sleutels: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
            moment = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
        except (json.JSONDecodeError, KeyError, ValueError, AttributeError, TypeError):
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if moment < grens:
            continue
        for sleutel in (entry.get("identity", ""), canonical_url(entry.get("url", ""))):
            if sleutel:
                sleutels.add(sleutel)
    return sleutels


def digest_selectie(items: list[dict], eerder_gezien, recent) -> list[dict]:
    """Items voor de weekdigest: nieuw in deze run, of recent gelogd.

    Staat los van de ontdubbeling voor de feeds. Die laat alleen nieuwe items
    door, waardoor een digest daarop alleen de laatste run bevat — en dat nodigt
    uit tot het wegzetten van het logboek. De volgorde van ``items`` blijft behouden
    en een item dat binnen deze run dubbel voorkomt, telt één keer.

    shortcut: alleen items die nog in de feed staan, upgraden als de digest items mist
    """
    gezien: set[str] = set()
    selectie = []
    for item in items:
        keys = item["keys"]
        if keys and any(k in gezien for k in keys):
            continue
        gezien.update(keys)
        if not any(k in eerder_gezien for k in keys) or any(k in recent for k in keys):
            selectie.append(item)
    return selectie


def canonical_url(url: str) -> str:
    """Geeft een stabiele identiteitssleutel voor een feed-link.

    Verwijdert trackingparameters, normaliseert schema/host/volgorde en laat de
    fragment-identifier vallen. De ruwe URL blijft elders bewaard: dit is de
    sleutel om op te vergelijken, niet de link om te openen.

    Lege of onparsbare invoer geeft de invoer ongewijzigd terug — een item
    zonder bruikbare URL mag nooit samenvallen met een ander item, en een
    exception hier zou een hele pipeline-run laten klappen.
    """
    if not url or not url.strip():
        return ""

    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()

    # Zonder host valt er niets te normaliseren (mailto:, urn:, kale strings).
    if not parts.netloc:
        return url.strip()

    host = parts.netloc.lower()
    drop = TRACKING_PARAMS | TRACKING_PARAMS_PER_HOST.get(_host_key(host), frozenset())

    kept = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in drop
    )

    # Afsluitende slash normaliseren: PubMed levert hem wel, andere feeds naar
    # dezelfde pagina soms niet. Een kaal pad blijft "/".
    path = parts.path.rstrip("/") or "/"

    return urlunsplit((parts.scheme.lower(), host, path, urlencode(kept), ""))


# ── Eigen pagina per podcastaflevering ────────────────────────────────────────

_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def aflevering_url(feed_url: str, guid: str) -> str:
    """De eigen pagina van een aflevering bij Captivate of RedCircle, anders "".

    Sommige makers geven bij elke aflevering hun eigen website als link. Dan hoort
    een ster, een 👎 of een cache-bestand bij de hele show. Bij deze twee hosts is de
    guid ook het nummer in het webadres van de aflevering (gemeten 25 dec 2026).
    """
    if not _UUID.fullmatch(guid or ""):
        return ""
    parts = urlsplit(feed_url)
    if parts.hostname == "feeds.captivate.fm":
        return f"https://player.captivate.fm/episode/{guid}"
    show = parts.path.strip("/")
    if parts.hostname == "feeds.redcircle.com" and _UUID.fullmatch(show):
        return f"https://redcircle.com/shows/{show}/episodes/{guid}"
    return ""


# ── Podcast-cachesleutels ─────────────────────────────────────────────────────
# De feedreader schrijft show notes en de directe audio-URL weg als
# `transcript_cache/podcast_{md5(url)}.json`. Die conventie stond op drie plekken
# los van elkaar (feedreader-score.py, attach-transcript.py, feedreader-server.py);
# hier staat hij één keer.

def podcast_cache_id(url: str) -> str:
    """De sleutel waaronder de feedreader een aflevering wégschrijft."""
    return "podcast_" + hashlib.md5(url.encode()).hexdigest()


def podcast_cache_ids(url: str) -> list[str]:
    """Alle sleutels waaronder een aflevering *gevonden* mag worden.

    Waarom meer dan één: de sleutel is de md5 van de rúwe link uit de feed, terwijl
    de URL in het Zotero-item van elders komt (share sheet, Connector, podcastspeler).
    Die twee verschillen in de praktijk op precies één as — het schema:

        Zotero  http://www.example.org/podcast/s/show/aflevering…
        cache   https://www.example.org/podcast/s/show/aflevering…

    en soms andersom (Zotero https, cache http). Alles ná het schema
    is dan byte-identiek. Een deel van de cache staat onder `http`, dus
    beide richtingen komen voor.

    Bewust *niet* opgelost door `canonical_url()` http en https te laten samenvallen:
    dat is de sleutel waarop score_log.jsonl ontdubbelt, waarop de FreshRSS-signalen
    matchen en waarop de leerloop labelt — hem verruimen laat bestaande identiteiten
    met terugwerkende kracht samenvallen. Deze cache is daarentegen wegwerpbaar en een
    verkeerde treffer kost er niets. Verruim dus de opzoeking, niet de identiteit.

    Alleen de gemeten as wordt gedekt (denylist-beleid, net als `TRACKING_PARAMS`):
    geen slash- of www-varianten, want die zijn hier nooit waargenomen.
    """
    if not url or not url.strip():
        return []
    url = url.strip()
    kandidaten = [url]
    if url.startswith("https://"):
        kandidaten.append("http://" + url[len("https://"):])
    elif url.startswith("http://"):
        kandidaten.append("https://" + url[len("http://"):])
    # dict.fromkeys houdt de volgorde: exacte treffer eerst.
    return list(dict.fromkeys(podcast_cache_id(u) for u in kandidaten))


# ── Academische feeds ─────────────────────────────────────────────────────────

ACADEMIC_FEED_PATTERNS = (
    "pure.eur.nl",
    "research.vu.nl",
    "pubs.aeaweb.org",
    "healthaffairs.org",
    "biomedcentral.com",
    "link.springer.com",
    "journals.lww.com",
    "rss.sciencedirect.com",
    "onlinelibrary.wiley.com",
    "rand.org/topics/health-and-health-care",
    "esb.nu",
    "mejudice.nl",
)


def is_academic_feed(feed_url: str) -> bool:
    return any(pat in feed_url for pat in ACADEMIC_FEED_PATTERNS)
