#!/usr/bin/env python3
"""
feedreader-score.py — RSS-feeds scoren, gefilterde Atom-feed genereren en digest bestand maken
=================================================================================================
Haalt alle feeds op uit feedreader-list.txt, scoort elk item op relevantie
aan de hand van het ChromaDB-voorkeursprofiel, schrijft gesorteerde
Atom-feeds naar feedreader-serve/ (per type: webpage, youtube, podcast),
 en genereert een digest-markdown bestand voor de Mistral projectbibliotheek.

Gebruik:
    python3 feedreader-score.py

Vereisten:
    feedparser, chromadb, numpy (de itemzijde embedt via Ollama)

Configuratie (pas aan indien nodig):
    FEEDS_FILE      — pad naar de lijst van feed-URLs
    SERVE_DIR       — map waar de gefilterde feeds worden weggeschreven
    LOG_FILE        — pad naar het score-logboek (score_log.jsonl)
    CHROMA_PATH     — pad naar ChromaDB directory
    ZOTERO_SQLITE   — pad naar Zotero SQLite database
    WEIGHT_*        — gewichten voor het voorkeursprofiel
"""

import fcntl
import hashlib
import html
import html.parser
import json
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import chromadb
import feedparser  # niet lokaal gebruikt: backfill-scout.py benadert het via `fr.feedparser`
import numpy as np

from feedreader_embed import maak_embedder
from feedreader_fetch import fetch_feed
from feedreader_identity import (
    canonical_url,
    digest_selectie,
    item_identity,
    item_keys,
    logboek_onterecht_leeg,
    podcast_cache_id,
    recente_identiteiten,
)
from feedreader_core import (
    THRESHOLD_GREEN,
    THRESHOLD_YELLOW,
    THRESHOLD_STAR,
    PRIOR_RELEVANCE,
    WEIGHT_DEFAULT,
    cosine_similarity,
    compute_weighted_profile,
    bayesian_score,
    score_label,
    detect_source_type,
    extract_snippet,
    make_item_summary,
    splits_uitval,
)
from zotero_utils import make_sqlite_copy, get_library_keys_with_weights, inbox_collectie_id

# optionele afhankelijkheid — transcript-verrijking werkt alleen als dit pakket geïnstalleerd is
try:
    from youtube_transcript_api import YouTubeTranscriptApi
    _YT_API_OK = True
except ImportError:
    _YT_API_OK = False

# ── Configuratie ──────────────────────────────────────────────────────────────

_hn = socket.gethostname()
SERVER_HOST = _hn if _hn.endswith(".local") else _hn + ".local"

import paden

SCRIPT_DIR    = Path(__file__).parent
FEEDS_FILE    = paden.FEEDS_FILE
SERVE_DIR     = Path.home() / ".local" / "share" / "feedreader-serve"
LOG_FILE      = paden.SCORE_LOG
STAR_QUEUE    = paden.STAR_QUEUE
CHROMA_PATH   = Path.home() / ".config" / "zotero-mcp" / "chroma_db"
ZOTERO_SQLITE = Path.home() / "Zotero" / "zotero.sqlite"


def _public_base_url() -> str:
    """Publieke Tailscale-Funnel-basis van de feedreader-server (bijv. https://host:8443).

    Gebruikt voor de channel home-<link> in de Atom-feeds, zodat FreshRSS een htmlUrl
    opslaat en NNW-clients niet de kale poort-443-root raden (die faalt: de funnel
    luistert alleen op :8443). Leest FEEDREADER_PUBLIC_URL uit de omgeving of uit
    ~/bin/.researchvault-env — zelfde fallback-patroon als freshrss_utils. Leeg = geen link.
    """
    val = os.environ.get("FEEDREADER_PUBLIC_URL", "")
    if not val:
        env_file = Path.home() / "bin" / ".researchvault-env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("FEEDREADER_PUBLIC_URL="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    return val.rstrip("/")


PUBLIC_BASE_URL = _public_base_url()

FEED_TIMEOUT = 15  # seconden per feed
MAX_FEED_ITEMS = 300  # max items per type in de Atom-feed (sortering op score, dus top-N)
DIGEST_VENSTER_DAGEN = 7  # hoever de weekdigest terugkijkt in score_log.jsonl
EXIT_LOGBOEK = 3  # de batchscripts sturen hierop een pushmelding
MAX_AGE_DAYS_DEFAULT  = 30   # max leeftijd voor web/podcast/YouTube-items
MAX_AGE_DAYS_ACADEMIC = 365  # max leeftijd voor academische publicaties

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
TRANSCRIPT_CACHE_DIR = paden.TRANSCRIPT_CACHE
PURE_CACHE_DIR       = paden.PURE_CACHE
PURE_FEED_PATTERNS   = ("pure.eur.nl", "research.vu.nl")
# Minimum show notes length (chars) to be usable for content-based scoring and article generation;
# shorter entries contain too little context for a meaningful embedding.
SHOWNOTES_MIN_LENGTH = 200

# ── Hulpfuncties ──────────────────────────────────────────────────────────────

def is_academic_feed(feed_url: str) -> bool:
    return any(pat in feed_url for pat in ACADEMIC_FEED_PATTERNS)


def is_pure_feed(feed_url: str) -> bool:
    return any(p in feed_url for p in PURE_FEED_PATTERNS)


def _extract_pure_metadata_from_html(html_text: str) -> dict:
    """
    Haalt bibliografische metadata op uit een PURE-publicatiepagina.

    Strategie:
      1. JSON-LD (<script type="application/ld+json">) — betrouwbaar voor
         abstract, auteurs, DOI, tijdschrift, ISSN en publicatiedatum.
      2. HTML-fallback — vangt volume, jaargang en pagina's op die PURE
         doorgaans niet in JSON-LD zet.
    """
    meta: dict = {}

    # ── 1. JSON-LD ────────────────────────────────────────────────────────
    for jld_m in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text, re.DOTALL | re.IGNORECASE,
    ):
        try:
            data = json.loads(jld_m.group(1))
        except json.JSONDecodeError:
            continue

        nodes = (
            data if isinstance(data, list)
            else data.get("@graph", [data]) if isinstance(data, dict)
            else []
        )
        for node in nodes:
            if not isinstance(node, dict):
                continue
            node_type = node.get("@type", "")
            scholarly = any(t in node_type for t in (
                "ScholarlyArticle", "Article", "Thesis",
                "Book", "CreativeWork", "Report",
            ))
            if not scholarly:
                continue

            if node.get("description") and not meta.get("abstract"):
                meta["abstract"] = re.sub(r"\s+", " ", str(node["description"])).strip()
            if node.get("name") and not meta.get("title"):
                meta["title"] = node["name"]

            # Auteurs
            if node.get("author") and not meta.get("authors"):
                raw = node["author"]
                if isinstance(raw, dict):
                    raw = [raw]
                meta["authors"] = [
                    a["name"] for a in raw
                    if isinstance(a, dict) and a.get("name")
                ]

            # DOI via sameAs (kan string of lijst zijn)
            same_as = node.get("sameAs", [])
            if isinstance(same_as, str):
                same_as = [same_as]
            for s in same_as:
                m = re.search(r'doi\.org/(10\.[^\s"<>]+)', s)
                if m and not meta.get("doi"):
                    meta["doi"] = m.group(1).rstrip(".,")

            # Tijdschrift + ISSN
            is_part_of = node.get("isPartOf") or {}
            if isinstance(is_part_of, dict):
                if is_part_of.get("name") and not meta.get("journal"):
                    meta["journal"] = is_part_of["name"]
                issn = is_part_of.get("issn") or is_part_of.get("issn-l", "")
                if issn and not meta.get("issn"):
                    meta["issn"] = (issn[0] if isinstance(issn, list) else issn)

            if node.get("datePublished") and not meta.get("date_published"):
                meta["date_published"] = str(node["datePublished"])[:10]

            if node.get("keywords") and not meta.get("keywords"):
                kw = node["keywords"]
                meta["keywords"] = (
                    kw if isinstance(kw, list)
                    else [k.strip() for k in str(kw).split(",")]
                )

    # ── 2. HTML-fallback voor ontbrekende velden ──────────────────────────

    # Abstract
    if not meta.get("abstract"):
        for pat in (
            r'class="[^"]*\brendering_abstractportal\b[^"]*"[^>]*>(.*?)</div>',
            r'class="[^"]*\babstract\b[^"]*"[^>]*>(.*?)</(?:div|section)>',
            r'<h[23][^>]*>\s*Abstract\s*</h[23]>\s*<p[^>]*>(.*?)</p>',
        ):
            m = re.search(pat, html_text, re.DOTALL | re.IGNORECASE)
            if m:
                candidate = strip_html(m.group(1))
                if len(candidate) > 50:
                    meta["abstract"] = candidate
                    break

    # DOI
    if not meta.get("doi"):
        m = re.search(r'https?://doi\.org/(10\.[^\s"<>]+)', html_text)
        if m:
            meta["doi"] = m.group(1).rstrip(".,")

    # Volume — eerst PURE span-klasse, daarna vrije tekst
    if not meta.get("volume"):
        m = re.search(
            r'<[^>]+class="[^"]*\bvolume\b[^"]*"[^>]*>\s*(\d+)\s*</',
            html_text, re.IGNORECASE,
        )
        if not m:
            m = re.search(r'\bvol(?:ume)?\.?\s+(\d+)', html_text, re.IGNORECASE)
        if m:
            meta["volume"] = m.group(1)

    # Issue/number
    if not meta.get("issue"):
        m = re.search(
            r'<[^>]+class="[^"]*\b(?:issue|number)\b[^"]*"[^>]*>\s*(\d+)\s*</',
            html_text, re.IGNORECASE,
        )
        if not m:
            m = re.search(r'\bno\.?\s*(\d+)', html_text, re.IGNORECASE)
        if m:
            meta["issue"] = m.group(1)

    # Pagina's — span-klasse of pp.-notatie
    if not meta.get("pages"):
        m = re.search(
            r'<[^>]+class="[^"]*\bpages\b[^"]*"[^>]*>\s*([\d]+\s*[-–]\s*[\d]+)\s*</',
            html_text, re.IGNORECASE,
        )
        if not m:
            m = re.search(r'\bpp?\.?\s*([\d]+\s*[-–]\s*[\d]+)', html_text, re.IGNORECASE)
        if m:
            meta["pages"] = re.sub(r"\s", "", m.group(1))

    return meta


def fetch_pure_metadata(url: str) -> dict:
    """
    Haalt bibliografische metadata op van een PURE-publicatiepagina en
    cachet het resultaat in pure_cache/{url_hash}.json.

    Bij een netwerk- of parsefout wordt alsnog een cache-bestand geschreven
    (met 'error'-sleutel) om herhaalde pogingen te voorkomen. Geeft
    altijd een dict terug — leeg bij fatale fout.
    """
    cache_key  = hashlib.md5(url.encode()).hexdigest()
    cache_file = PURE_CACHE_DIR / f"{cache_key}.json"

    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass  # beschadigd bestand — opnieuw ophalen

    meta: dict = {
        "url":        url,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; feedreader-score/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=15, context=paden.ssl_context()) as resp:
            html_text = resp.read().decode("utf-8", errors="replace")
        meta.update(_extract_pure_metadata_from_html(html_text))
    except Exception as exc:
        meta["error"] = str(exc)

    PURE_CACHE_DIR.mkdir(exist_ok=True)
    cache_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def within_max_age(published: str, max_age_days: int, now: datetime) -> bool:
    """Geeft True als het item binnen de maximale leeftijd valt, of als er geen datum is."""
    if not published:
        return True
    try:
        dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
        return (now - dt).days <= max_age_days
    except ValueError:
        return True

class _HTMLStripper(html.parser.HTMLParser):
    """Strips HTML tags; handle_data is called with already-decoded entities."""
    def __init__(self):
        super().__init__()
        self._parts: list[str] = []
    def handle_data(self, d: str) -> None:
        self._parts.append(d)
    def get_data(self) -> str:
        return " ".join(self._parts)


def strip_html(text: str) -> str:
    """Verwijdert HTML-tags en decodeert HTML-entiteiten."""
    s = _HTMLStripper()
    s.feed(text)
    return re.sub(r"\s+", " ", s.get_data()).strip()


def load_feeds(path: Path) -> list[str]:
    """Leest feed-URLs uit het configuratiebestand."""
    urls = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline commentaar (spatie + # + tekst)
        if " #" in line:
            line = line[:line.index(" #")].strip()
        if line:
            urls.append(line)
    return urls


def get_embeddings_for_keys(collection, keys: list[str]) -> dict[str, np.ndarray]:
    if not keys:
        return {}
    result = collection.get(ids=keys, include=["embeddings", "documents"])
    out = {}
    skipped = 0
    for item_id, emb, doc in zip(result["ids"], result["embeddings"], result["documents"]):
        text = (doc or "").strip()
        if len(text) < 30 or "No authors listed" in text:
            skipped += 1
            continue
        out[item_id] = np.array(emb, dtype=np.float32)
    if skipped:
        print(f"     {skipped} items zonder bruikbare tekst uitgesloten van profiel.")
    return out




def load_existing_log(path: Path) -> set[str]:
    """Geeft de set van identiteiten die al in het logboek staan.

    Let op — deze functie gaf tot 16 aug 2026 ruwe URLs terug. Dat brak de
    dedup zodra een publisher parameters aan de link hing: PubMed plakt bij elke
    fetch ``ff=<timestamp>`` aan de URL, waardoor hetzelfde artikel elke run als
    nieuw gold en in NetNewsWire opnieuw verscheen.

    Regels van vóór die datum dragen geen ``identity``-veld; die worden hier
    alsnog gecanonicaliseerd, zodat de fix meteen op de bestaande historie werkt
    zonder het logboek te herschrijven.

    De set bevat per regel *beide* sleutelvormen: de opgeslagen identiteit én de
    canonieke URL. Dat is nodig omdat de identiteitsruimte heterogeen is — de
    YouTube-RSS geeft ``yt:video:iF5IWjOWcA4`` als guid terwijl de link
    ``…/watch?v=iF5IWjOWcA4`` is. ``backfill-scout.py`` enumereert via yt-dlp en
    heeft dus geen guid; die kan alleen de canonieke URL berekenen. Door beide
    op te nemen hoeft niet elke aanroeper elke sleutelvorm na te bouwen, en vangt
    de URL-vorm bovendien een feed op die ooit zijn guids hergenereert.
    """
    seen = set()
    if not path.exists():
        return seen
    for line in path.read_text().splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        for sleutel in (entry.get("identity", ""), canonical_url(entry.get("url", ""))):
            if sleutel:
                seen.add(sleutel)
    return seen


def append_log(path: Path, entries: list[dict]) -> None:
    """Voegt nieuwe entries toe aan het JSONL-logboek (exclusief vergrendeld)."""
    with path.open("a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def extract_video_id(url: str) -> str | None:
    """Extraheert het YouTube video-ID uit een watch-URL."""
    m = re.search(r'[?&]v=([a-zA-Z0-9_-]{11})', url)
    return m.group(1) if m else None


def is_block(exc: Exception) -> bool:
    """Herkent een rate-limit of IP-blokkade aan de naam van de exceptie.

    Bewust op de klassenaam en niet op het type: youtube_transcript_api hernoemt
    zijn excepties tussen versies, en een gemiste blokkade is duurder dan een
    valse treffer — die kost hooguit een herhaalde poging, terwijl een gemiste
    blokkade de cache voorgoed vergiftigt.

    Woonde tot 19 aug 2026 alleen in backfill-scout.py, terwijl beide scripts naar
    dezelfde cachemap schrijven. Eén schrijver was gehard, de andere niet.
    """
    n = type(exc).__name__.lower()
    return "block" in n or "ratelimit" in n or "toomanyrequests" in n


def fetch_and_cache_transcript(
    video_id: str, title: str, channel: str, url: str, published: str
) -> str | None:
    """
    Haalt het transcript op via YouTubeTranscriptApi en slaat het op in de cache.

    Bij een écht ontbrekend transcript wordt de mislukking gecachet, om herhaalde
    API-pogingen te vermijden. Bij een blokkade juist niet: die zegt niets over
    dit transcript, alleen over dit moment. Meting 19 aug 2026: 81 van de 275
    YouTube-cachebestanden (29,5%) stond op `text: null`, en er is achteraf niet
    te zien welke daarvan echt geen transcript hebben en welke ooit geblokkeerd
    werden. Een titel-only item scoort aantoonbaar scheef.
    """
    TRANSCRIPT_CACHE_DIR.mkdir(exist_ok=True)
    cache_file = TRANSCRIPT_CACHE_DIR / f"{video_id}.json"

    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8")).get("text")
        except Exception as e:
            print(f"⚠️  transcript-cache corrupt, opnieuw ophalen: {cache_file.name}: {e}", file=sys.stderr)

    if not _YT_API_OK:
        return None

    text = None
    try:
        snippets = YouTubeTranscriptApi().fetch(
            video_id, languages=["nl", "en", "de", "fr"]
        )
        text = " ".join(s.text for s in snippets)
    except Exception as exc:
        if is_block(exc):
            # Niet cachen. Zou dit als `text: null` in de cache belanden, dan is
            # de video voorgoed titel-only — ononderscheidbaar van een video die
            # echt geen transcript heeft.
            print(f"⚠️  transcript geblokkeerd ({type(exc).__name__}) voor {video_id}; "
                  f"niet gecachet, volgende run opnieuw", file=sys.stderr)
            return None
        # Geen blokkade: er is echt geen transcript. Wel cachen, om herhaalde
        # API-pogingen te vermijden.

    cache_file.write_text(json.dumps({
        "video_id":   video_id,
        "title":      title,
        "channel":    channel,
        "url":        url,
        "published":  published,
        "text":       text,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }, ensure_ascii=False))
    return text


def cache_podcast_shownotes(
    episode_id: str, title: str, channel: str, url: str, published: str, text: str,
    audio_url: str = "",
) -> None:
    """
    Slaat podcast show notes op in de transcript_cache map (prefix: podcast_).
    Schrijft alleen als er nog geen cache-bestand bestaat.
    audio_url: directe MP3/M4A-URL uit de RSS <enclosure> tag.
    """
    TRANSCRIPT_CACHE_DIR.mkdir(exist_ok=True)
    cache_file = TRANSCRIPT_CACHE_DIR / f"{episode_id}.json"
    if not cache_file.exists():
        cache_file.write_text(json.dumps({
            "episode_id": episode_id,
            "title":      title,
            "channel":    channel,
            "url":        url,
            "audio_url":  audio_url,
            "published":  published,
            "text":       text,
            "source":     "shownotes",
            "cached_at":  datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False))



def atom_escape(text: str) -> str:
    """Escapet tekst voor gebruik in XML."""
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def score_to_fake_date(score: int, generated_at: datetime) -> str:
    """
    Zet score (0–100) om naar een tijdstip op de dag van generated_at zodat
    NetNewsWire op tijdstip kan sorteren (= sorteren op relevantie), terwijl
    alle items als 'vandaag' worden getoond.
    Score 100 → 23:59:00, score 0 → 00:00:00.
    """
    day_start = generated_at.replace(hour=0, minute=0, second=0, microsecond=0)
    seconds = int(score * 86340 / 100)  # 86340 = 23u59m in seconden
    return (day_start + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_atom_content_html(item: dict) -> str:
    """
    Genereert HTML-content voor het Atom <content type="html">-element.

    Toont alleen tekstinhoud per brontype (transcript, show notes of lange
    beschrijving). Geen actieknoppen — NNW-sterren dienen als enige
    in-app signaal; de leerloop leest de ster-status via de GReader API.

    De content wordt als CDATA ingebed zodat geen dubbele XML-escaping nodig is.
    """
    source_type = item.get("source_type", "web")
    parts = []

    text_content = None
    if source_type == "youtube" and item.get("has_transcript"):
        text_content = item.get("transcript_snippet", "") or None
    elif source_type == "podcast" and item.get("has_shownotes"):
        text_content = item.get("description", "") or None
    else:
        desc = item.get("description", "")
        if len(desc) > 600:
            text_content = desc

    if text_content:
        for para in text_content.split("\n\n"):
            para = para.strip()
            if para:
                parts.append(f"<p>{html.escape(para)}</p>")

    parts.extend(_skip_button_html(item))

    content = "\n".join(parts)
    return content.replace("]]>", "]]&gt;")


def _skip_button_html(item: dict) -> list[str]:
    """De 👎-knop onder een artikel, of niets als er geen HTTPS-adres is.

    **Het adres moet PUBLIC_BASE_URL zijn.** NetNewsWire krijgt het artikel over
    HTTPS binnen via de Tailscale-funnel; een HTTP-subresource daarin is mixed
    content en wordt door WebKit stil geweigerd. Precies dat maakte de knop tussen
    18 en 29 april 2026 waardeloos: hij wees naar `http://{hostname}.local:8765`,
    en dat is bovendien mDNS (alleen op het thuisnetwerk). In dat venster
    passeerden 993 items en kwam er nul 👎 binnen.

    Gemeten op 19 aug 2026 met drie varianten onder één artikel in NNW: knop over
    HTTPS kwam aan, dezelfde knop over HTTP niet, en een gewone link over HTTPS
    ook wel. Zie ADR-0005.

    Vereist "Enable JavaScript" in NNW → Settings → Article Content. Zonder
    PUBLIC_BASE_URL geven we bewust géén knop: liever geen knop dan een knop die
    stil geblokkeerd wordt.
    """
    if not PUBLIC_BASE_URL:
        return []

    q = urllib.parse.urlencode({
        "url":      item.get("url", ""),
        "title":    item.get("title", ""),
        # De identity meesturen zodat feedreader-learn.py op de guid kan matchen.
        # Zonder dit valt de match terug op de canonieke URL, en dan raakt één 👎
        # op een Captivate-podcast álle afleveringen van die show.
        "identity": item.get("identity", ""),
        "type":     "skip",
    })
    action_url = f"{PUBLIC_BASE_URL}/action?{q}"
    btn_style = (
        "cursor:pointer;border:1px solid #ccc;border-radius:5px;"
        "background:#f5f5f5;padding:.25rem .6rem;font-size:.85em;"
    )
    return [
        '<hr style="margin:1.5em 0;border:none;border-top:1px solid #ccc">',
        f'<p><button style="{btn_style}" onclick="rvSkip(this)">👎 Overslaan</button></p>',
        '<script>function rvSkip(b){'
        'b.disabled=true;b.style.opacity=".5";'
        'var i=new Image();'
        'i.onload=function(){b.textContent="\\u2713 Afgewezen";};'
        'i.onerror=function(){b.textContent="\\u26a0\\ufe0f Fout";};'
        # Bewust NIET html.escape(): de inhoud van een <script> is in HTML raw
        # text, dus character references worden er niet gedecodeerd. Een `&amp;`
        # zou letterlijk in de URL belanden, waardoor `type` verandert in
        # `amp;type` en de server 400 antwoordt — de knop zou stuk zijn.
        # Veilig zonder escapen omdat urlencode() alle aanhalingstekens en
        # punthaken al percent-codeert; uitbreken uit de JS-string kan niet.
        f'i.src="{action_url}";'
        '}</script>',
    ]


def generate_atom(items: list[dict], generated_at: datetime,
                  feed_title: str = "Feedreader — Gefilterde RSS-feed",
                  feed_slug: str = "") -> str:
    """Genereert een Atom 1.0 feed als string.

    Bevat per item:
      <summary>  — schone teaser per brontype (transcript, show notes of gefilterde tekst)
      <content>  — volledigere tekst indien beschikbaar
      <rv:score> — relevantiescore (0–100)
      <rv:type>  — brontype (youtube | podcast | web)
    """
    ts = generated_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = []
    for item in items:
        label     = score_label(item["score"])
        title     = atom_escape(f"{label} {item['score']:3d} | {item['title']}")
        link      = atom_escape(item["url"])
        feed_name = atom_escape(item["feed_name"])
        summary   = atom_escape(make_item_summary(item, max_len=400))
        # <id> is identiteit, <link> is locatie — Atom staat toe dat ze verschillen.
        # FreshRSS/NetNewsWire ontdubbelen op <id>, dus die moet stabiel zijn over
        # runs heen; de <link> hierboven houdt de ruwe URL zodat doorklikken werkt.
        # Laatste terugval is bewust deterministisch: een uuid4() zou elke run een
        # nieuwe id geven en precies de bug reproduceren die we hier oplossen.
        entry_id  = atom_escape(
            item.get("identity")
            or item.get("url")
            or "urn:feedreader:" + hashlib.md5(
                f"{item.get('feed_name','')}|{item.get('title','')}".encode()
            ).hexdigest()
        )
        updated   = score_to_fake_date(item["score"], generated_at)
        source_type = item.get("source_type", "web")

        content_html = _make_atom_content_html(item)
        content_xml  = f"\n    <content type=\"html\"><![CDATA[{content_html}]]></content>"

        entries.append(f"""  <entry>
    <title>{title}</title>
    <link href="{link}"/>
    <id>{entry_id}</id>
    <updated>{updated}</updated>
    <author><name>{feed_name}</name></author>
    <category term="{feed_name}"/>
    <rv:score>{item['score']}</rv:score>
    <rv:type>{source_type}</rv:type>
    <summary>{summary}</summary>{content_xml}
  </entry>""")

    entries_xml = "\n".join(entries)
    # rel="alternate" → FreshRSS slaat een htmlUrl op (zie _public_base_url).
    # rel="self" → aanbeveling van de W3C Feed Validator; helpt lezers die de feed
    # opnieuw willen vinden of doorgeven. Alleen zinvol als we onze publieke basis kennen.
    links = ""
    if PUBLIC_BASE_URL:
        links = (
            f'\n  <link rel="alternate" type="text/html" '
            f'href="{atom_escape(PUBLIC_BASE_URL)}/inbox"/>'
        )
        if feed_slug:
            links += (
                f'\n  <link rel="self" type="application/atom+xml" '
                f'href="{atom_escape(PUBLIC_BASE_URL)}/filtered-{atom_escape(feed_slug)}.xml"/>'
            )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:rv="urn:researchvault:feedreader:1">
  <title>{atom_escape(feed_title)}</title>
  <id>urn:feedreader:filtered-{feed_slug or "feed"}</id>{links}
  <updated>{ts}</updated>
  <author><name>feedreader-score.py</name></author>
{entries_xml}
</feed>
"""


def detect_region(feed_url: str, url: str = "") -> str:
    """
    Detecteert de regio van een item op basis van feed_url of item URL.
    Returns: NL, DE, CH, VS, of "" (onbekend)
    """
    # NL domeinen en patronen
    nl_patterns = [
        "esb.nu", "skipr.nl", "mejudice.nl", "nza.nl", "zinl.nl", "cbs.nl",
        "vcggz.nl", "nvz.org", "knmg.nl", "zorggroep", "zorgverzekeraar",
        ".nl/", "//nl.", "amsterdam", "rotterdam", "utrecht", "eindhoven",
        "denhaag", "groningen", "maastricht", "leiden", "nijmegen"
    ]
    # DE/CH domeinen
    de_ch_patterns = [
        ".de/", "//de.", ".ch/", "//ch.", "berlin", "munich", "hamburg",
        "zurich", "geneva", "basel", " swiss", "schweiz", "deutsch"
    ]
    # VS/UK domeinen
    vs_uk_patterns = [
        "healthaffairs.org", "healthpolicy", "kff.org", "commonwealthfund.org",
        "brookings.edu", "cms.gov", "nih.gov", "cdc.gov", "medicare.gov",
        "nhs.uk", "bmj.com", "thelancet.com", "nejm.org", "jama.net",
        ".us/", "//us.", ".gov/", ".org/", ".edu/"
    ]
    
    check_url = (feed_url + " " + url).lower()
    
    for pattern in nl_patterns:
        if pattern.lower() in check_url:
            return "NL"
    for pattern in de_ch_patterns:
        if pattern.lower() in check_url:
            return "DE/CH"
    for pattern in vs_uk_patterns:
        if pattern.lower() in check_url:
            return "VS/NHS"
    
    return ""


def generate_digest(path: Path, all_items: list, star_candidates: list, week_str: str,
                    ontbrekende_feeds: int = 0):
    """
    Genereer digest-markdown bestand met top-N=50 + alle 👍 items.

    Args:
        path: Output pad voor het digest-bestand
        all_items: Lijst van alle gescorde items
        star_candidates: Lijst van URLs van items met score >= THRESHOLD_STAR (👍)
        week_str: Weekidentificatie (bijv. "2026-week45")
        ontbrekende_feeds: YouTube-feeds die deze run in het 404-venster uitvielen
    """
    from feedreader_core import score_label
    
    # Selecteer top-50 items
    top_n = 50
    selected_items = all_items[:top_n]
    
    # Voeg alle star-candidates toe (👍 items)
    star_urls = set(star_candidates)
    for item in all_items[top_n:]:  # Voeg toe uit de rest
        if item.get("url") in star_urls:
            selected_items.append(item)
    
    # Deduplicatie (top-N en star_candidates kunnen overlappen)
    seen_urls = set()
    unique_items = []
    for item in selected_items:
        url = item.get("url", "")
        if url and url not in seen_urls:
            seen_urls.add(url)
            unique_items.append(item)
    
    # Genereer Markdown
    lines = []
    lines.append(f"# ResearchVault Digest — {week_str}")
    lines.append("")
    lines.append(f"*Automatisch gegenereerd op {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}*")
    if ontbrekende_feeds:
        lines.append(f"*Let op: {ontbrekende_feeds} YouTube-feeds ontbreken in deze digest "
                     "(404-venster van YouTube in de ochtendrun).*")
    lines.append("")
    lines.append("## Top Items")
    lines.append("")
    
    for i, item in enumerate(unique_items, 1):
        title = item.get("title", "(geen titel)")
        url = item.get("url", "")
        source_type = item.get("source_type", "unknown")
        feed_name = item.get("feed_name", "Onbekend")
        feed_url = item.get("feed_url", "")
        score = item.get("score", 0)
        score_raw = item.get("score_raw", 0)
        published = item.get("published", "")
        description = item.get("description", "")
        pure_meta = item.get("pure_meta", {})
        signaal = score_label(score) if score is not None else "❓"
        
        # Format datum als DD-MM-YYYY als het ISO format is
        if published and "T" in published:
            try:
                dt = datetime.strptime(published, "%Y-%m-%dT%H:%M:%SZ")
                published = dt.strftime("%d-%m-%Y")
            except ValueError:
                pass
        
        # Detecteer regio
        region = detect_region(feed_url, url)
        
        # Build abstract met extra metadata
        abstract_parts = []
        if description:
            abstract_parts.append(description)
        if pure_meta.get("abstract"):
            abstract_parts.append(pure_meta["abstract"])
        
        full_abstract = " ".join(abstract_parts) if abstract_parts else ""
        
        lines.append(f"### {i}. [{title}]({url})")
        lines.append(f"- **Bron:** {feed_name} ({source_type})")
        if region:
            lines.append(f"- **Regio:** {region}")
        lines.append(f"- **Score:** {score:.1f} ({score_raw:.1f}) {signaal}")
        lines.append(f"- **Datum:** {published}")
        
        # Voeg DOI toe als beschikbaar
        if pure_meta.get("doi"):
            lines.append(f"- **DOI:** {pure_meta['doi']}")
        if pure_meta.get("journal"):
            lines.append(f"- **Tijdschrift:** {pure_meta['journal']}")
        if pure_meta.get("authors"):
            authors = ", ".join(pure_meta["authors"][:3])
            if len(pure_meta.get("authors", [])) > 3:
                authors += ", et al."
            lines.append(f"- **Auteurs:** {authors}")
        
        if full_abstract:
            # Voeg volledige abstract toe (geen truncatie)
            lines.append(f"- **Abstract:** {full_abstract}")
        lines.append("")
    
    # Voeg star-candidates sectie toe als er 👍 items zijn
    if star_candidates:
        lines.append("## Starred Items (👍)")
        lines.append("")
        for url in star_candidates[:10]:  # Max 10 star items
            star_item = next((item for item in all_items if item.get("url") == url), None)
            if star_item:
                title = star_item.get("title", "(geen titel)")
                feed_name = star_item.get("feed_name", "Onbekend")
                lines.append(f"- [{title}]({url}) — {feed_name}")
        lines.append("")
    
    # Atomair: een bestaand weekbestand wordt niet meer overschreven, dus een half
    # geschreven bestand zou de hele week blijven staan.
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)
    return len(unique_items)


def stop_op_logboek() -> None:
    """Stopt de run: zonder logboek komen alle oude items opnieuw in de feeds."""
    print(f"❌ {LOG_FILE.name} ontbreekt of is leeg terwijl er al feeds bestaan. "
          "Gestopt; de feeds blijven ongewijzigd. "
          "Bewust opnieuw beginnen kan met FEEDREADER_ALLOW_EMPTY_LOG=1.")
    sys.exit(EXIT_LOGBOEK)


# ── Hoofdprogramma ────────────────────────────────────────────────────────────

def main():
    print("\n📡 feedreader-score — RSS-feeds scoren")
    print("=" * 52)

    # Serveermap aanmaken indien nodig
    SERVE_DIR.mkdir(exist_ok=True)

    # 1. Feeds laden
    if not FEEDS_FILE.exists():
        sys.exit(f"{FEEDS_FILE} niet gevonden — kopieer feedreader-list.example.txt uit de repo naar die plek en zet er je eigen feeds in.")
    feed_urls = load_feeds(FEEDS_FILE)
    if not feed_urls:
        print("⚠️  Geen feed-URLs gevonden in feedreader-list.txt.")
        return
    print(f"\n[1/5] {len(feed_urls)} feed(s) geladen.")

    # 2. ChromaDB-profiel opbouwen
    print("[2/5] Voorkeursprofiel laden uit ChromaDB...")
    if not ZOTERO_SQLITE.exists():
        print(f"❌  Zotero database niet gevonden: {ZOTERO_SQLITE}")
        return

    tmp_db = make_sqlite_copy(ZOTERO_SQLITE)
    conn = sqlite3.connect(tmp_db)
    try:
        lib_weights = get_library_keys_with_weights(conn, inbox_collectie_id(conn))
    finally:
        conn.close()
        os.unlink(tmp_db)

    chroma_client = chromadb.PersistentClient(path=str(CHROMA_PATH))
    chroma_col    = chroma_client.get_collection("zotero_library")
    lib_embeddings = get_embeddings_for_keys(chroma_col, list(lib_weights.keys()))

    if not lib_embeddings:
        print("❌  Geen bibliotheek-embeddings gevonden. Voer eerst 'update-zotero' uit.")
        return

    profile = compute_weighted_profile(lib_embeddings, lib_weights)
    print(f"     Profiel gebaseerd op {len(lib_embeddings)} bibliotheekitems.")

    # 3. Feeds ophalen en items verzamelen
    print("[3/5] Feeds ophalen...")
    # Model uit ~/.config/zotero-mcp/config.json — dezelfde bron als de collectie
    # waar `profile` hierboven uit komt. Zie feedreader_embed.py voor het waarom.
    model = maak_embedder()
    existing_identities = load_existing_log(LOG_FILE)
    if logboek_onterecht_leeg(existing_identities, SERVE_DIR, os.environ):
        stop_op_logboek()
    all_items = []

    failed_feeds = []

    for feed_url in feed_urls:
        result = fetch_feed(feed_url, timeout=FEED_TIMEOUT)
        entries = result.entries

        if result.failed:
            failed_feeds.append((feed_url, result.status, result.error))
            reason = f" — {result.error}" if result.error else ""
            print(f"     ⚠️  {result.status.upper()} na {result.attempts} poging(en): {feed_url}{reason}")
            continue

        feed_name = result.name
        retried = "  (na herkansing)" if result.attempts > 1 else ""
        print(f"     {feed_name}: {len(entries)} items{retried}")

        for entry in entries:
            url   = entry.get("link", "")
            title = strip_html(entry.get("title", "(geen titel)"))
            # RSS-<guid>: de identiteit die de publisher zélf bedoelt. Nodig omdat
            # sommige feeds geen bruikbare per-item link geven — de Captivate-
            # podcasts zetten bij élke aflevering de showpagina als link.
            guid  = entry.get("id", "") or ""

            # Beschrijving: probeer zo veel mogelijk tekst te pakken
            description = ""
            if entry.get("content"):
                description = strip_html(entry["content"][0].get("value", ""))
            elif entry.get("summary"):
                description = strip_html(entry.get("summary", ""))

            # Publicatiedatum
            published = ""
            if entry.get("published_parsed"):
                try:
                    dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                    published = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                except Exception:
                    pass

            source_type = detect_source_type(feed_url, entry)
            score_text = title
            transcript_snippet = ""
            if description:
                score_text += " " + description[:1000]

            # YouTube-transcriptverrijking voor betere scoring
            video_id = None
            has_transcript = False
            if source_type == "youtube":
                video_id = extract_video_id(url)
                if video_id:
                    transcript = fetch_and_cache_transcript(
                        video_id, title, feed_name, url, published
                    )
                    if transcript:
                        score_text += " " + transcript[:3000]
                        has_transcript = True
                        transcript_snippet = transcript[:2000]

            # Podcast show notes cachen voor artikelgeneratie
            episode_id = None
            has_shownotes = False
            if source_type == "podcast" and len(description) >= SHOWNOTES_MIN_LENGTH:
                episode_id = podcast_cache_id(url)
                # Directe audio-URL uit RSS <enclosure> tag (gebruikt door attach-transcript.py)
                encs = getattr(entry, "enclosures", []) or []
                audio_url = encs[0].get("href", encs[0].get("url", "")) if encs else ""
                cache_podcast_shownotes(episode_id, title, feed_name, url, published,
                                        description, audio_url)
                has_shownotes = True

            # PURE-verrijking: abstract + bibliografische velden ophalen van de publicatiepagina.
            # PURE-feeds leveren alleen een titel; de pagina zelf bevat abstract, auteurs,
            # DOI, tijdschrift, volume, jaargang en pagina's.
            pure_meta: dict = {}
            if source_type == "web" and is_pure_feed(feed_url):
                _cache_path  = PURE_CACHE_DIR / f"{hashlib.md5(url.encode()).hexdigest()}.json"
                _was_cached  = _cache_path.exists()
                pure_meta    = fetch_pure_metadata(url)
                if not _was_cached and not pure_meta.get("error"):
                    time.sleep(0.3)  # beleefd wachten bij nieuwe HTTP-requests
                abstract = pure_meta.get("abstract", "")
                if abstract:
                    description = abstract          # vult de anders-lege feed-beschrijving
                    score_text  = title + " " + abstract[:1000]

            all_items.append({
                "url":            url,
                "guid":           guid,
                "identity":       item_identity(url, guid),
                "title":          title,
                "description":    description,
                "feed_name":      feed_name,
                "feed_url":       feed_url,
                "published":      published,
                "source_type":    source_type,
                "score_text":     score_text,
                "video_id":       video_id,
                "has_transcript": has_transcript,
                "episode_id":          episode_id,
                "has_shownotes":       has_shownotes,
                "transcript_snippet":  transcript_snippet,
                "pure_meta":           pure_meta,
            })

    bekend = []
    if failed_feeds:
        # YouTube's RSS-endpoint weigert dagelijks tot 09:00 met een 404, ongeacht het
        # IP (ADR-0012). Die uitval apart tellen: een waarschuwing die elke ochtend
        # onterecht afgaat, leert je hem te negeren.
        bekend, onverwacht = splits_uitval(failed_feeds, datetime.now())
        if bekend:
            print(f"     ⓘ  {len(bekend)} van {len(feed_urls)}: YouTube-404-venster "
                  f"(bekend, dagrun 09:00 haalt ze op)")
        if onverwacht:
            print(f"     ⚠️  {len(onverwacht)} van {len(feed_urls)} feeds onverwacht "
                  f"onbereikbaar na herkansing:")
            for url, status, _fout in onverwacht:
                print(f"         [{status}] {url}")

    if not all_items:
        print("⚠️  Geen items gevonden in de feeds.")
        return

    # 4. Scoren
    yt_transcripts = sum(1 for i in all_items if i.get("has_transcript"))
    if yt_transcripts:
        print(f"     {yt_transcripts} YouTube-transcript(en) beschikbaar voor verrijkte scoring")
    print(f"[4/5] {len(all_items)} items scoren...")
    texts = [item["score_text"] for item in all_items]
    embeddings = model.encode(texts, batch_size=32, show_progress_bar=False)

    # Item- en bibliotheekzijde moeten uit hetzelfde model komen. Ze doen dat ook,
    # want beide leiden hun model af uit config.json — maar als de collectie nog met
    # een vorig model gebouwd is, valt dat pas hier op. Zonder deze controle geeft
    # cosine_similarity() een vormfout diep in numpy, ver van de oorzaak.
    if embeddings.shape[1] != profile.shape[0]:
        print(f"❌  Dimensies lopen uiteen: items {embeddings.shape[1]}, profiel "
              f"{profile.shape[0]}. De ChromaDB-collectie is met een ander model "
              f"gebouwd dan {model.model_name!r} — herindexeer met "
              f"'zotero-mcp update-db --fulltext --force-rebuild'.")
        return

    now = datetime.now(timezone.utc)
    for item, emb in zip(all_items, embeddings):
        sim             = cosine_similarity(np.array(emb, dtype=np.float32), profile)
        raw             = max(0, min(100, int(round(sim * 100))))
        item["score_raw"] = raw
        item["score"]     = bayesian_score(raw)


    # Sorteren op score descending
    all_items.sort(key=lambda x: x["score"], reverse=True)

    # Datumfilter: academisch max 365 dagen, overig max 30 dagen
    all_items = [
        i for i in all_items
        if within_max_age(
            i["published"],
            MAX_AGE_DAYS_ACADEMIC if is_academic_feed(i["feed_url"]) else MAX_AGE_DAYS_DEFAULT,
            now,
        )
    ]

    # ── Ontdubbelen ───────────────────────────────────────────────────────────
    # Welke links dragen eigenlijk identiteit? Komt dezelfde canonieke link
    # binnen één feed meer dan één keer voor, dan onderscheidt hij niets en is
    # alleen de guid bruikbaar. Sleutel is (feed, link) en niet de link alleen:
    # dezelfde publicatie in de PURE-feeds van twee co-auteurs telt zo in elke
    # feed als 1, zodat de URL-vorm bruikbaar blijft en de twee samenvallen.
    link_telling: dict[tuple[str, str], int] = {}
    for i in all_items:
        sleutel = (i["feed_url"], canonical_url(i["url"]))
        link_telling[sleutel] = link_telling.get(sleutel, 0) + 1

    for i in all_items:
        i["keys"] = item_keys(
            i["url"], i["guid"],
            link_is_shared=link_telling[(i["feed_url"], canonical_url(i["url"]))] > 1,
        )

    # Vóór de filters hieronder: de digest kijkt een week terug, de feeds alleen
    # naar wat nieuw is.
    gescoord = all_items

    # Filter 1 — tegen eerdere runs. Vergelijkt op identiteit, niet op ruwe URL:
    # PubMed's ff=<timestamp> maakte elke link uniek per fetch, waardoor dit
    # filter niets meer tegenhield en NetNewsWire elk artikel dagelijks opnieuw
    # toonde.
    #
    # Filter 2 — binnen deze run. Ontbrak volledig: een paper in de PURE-feeds
    # van twee co-auteurs (Cattel én Van Kleef) kwam tweemaal in de output.
    #
    # all_items is hierboven op score gesorteerd, dus de eerste treffer is meteen
    # de best scorende variant. Items zónder sleutel worden met rust gelaten —
    # die mogen elkaar niet wegdedupen.
    gezien_deze_run: set[str] = set()
    uniek, n_eerder_gezien, n_dubbel_in_run = [], 0, 0
    for i in all_items:
        keys = i["keys"]
        if keys and any(k in existing_identities for k in keys):
            n_eerder_gezien += 1
            continue
        if keys and any(k in gezien_deze_run for k in keys):
            n_dubbel_in_run += 1
            continue
        gezien_deze_run.update(keys)
        uniek.append(i)
    all_items = uniek

    if n_eerder_gezien or n_dubbel_in_run:
        print(f"     Ontdubbeld: {n_eerder_gezien} al eerder gezien, "
              f"{n_dubbel_in_run} dubbel binnen deze run.")

    # Logboek tijdens deze run verdwenen? Dan zou append_log hieronder een klein nieuw
    # bestand maken, en passeert de volgende run de controle aan het begin.
    if existing_identities and (not LOG_FILE.exists() or LOG_FILE.stat().st_size == 0):
        stop_op_logboek()

    # Log alleen wat daadwerkelijk in de output terechtkomt (na leeftijds- en deduplicatiefilter)
    new_log_entries = [
        {
            "url":             item["url"],
            # Sleutel waarop toekomstige runs ontdubbelen. De ruwe url blijft
            # ernaast staan: die is de link om te openen, deze is de identiteit.
            "identity":        item["identity"],
            "title":           item["title"],
            "score":           item["score"],
            "score_raw":       item["score_raw"],
            "feed_name":       item["feed_name"],
            "source_type":     item["source_type"],
            "timestamp":       now.isoformat(),
            "text_length":     len(item["score_text"]),
            # De ster-drempel die op dit moment gold. feedreader-learn.py
            # beoordeelt een regel met de drempel die tóén actief was: zonder dit
            # veld zou elke verhoging van THRESHOLD_STAR de betekenis van
            # bestaande regels verschuiven, en zouden handmatige sterren in de
            # band [oude drempel, nieuwe drempel) als zelfbevestiging gaan gelden.
            "star_threshold":  THRESHOLD_STAR,
            # De prior die op dit moment gold, om dezelfde reden als star_threshold:
            # bayesian_score() legt elke ruwe cosine erdoorheen, dus een priorwissel
            # verschuift de betekenis van elke bestaande regel. Regels zónder dit veld
            # dateren van vóór 23 aug 2026 en zijn niet met één constante te duiden:
            # PRIOR_RELEVANCE ging op 2 mei 2026 van 0.70 naar 0.80. Lees zo'n regel dus
            # bij zijn eigen timestamp — vóór die datum 0.70, erna 0.80.
            "prior":           PRIOR_RELEVANCE,
            # Het embeddingmodel dat deze score voortbracht, om dezelfde reden als
            # star_threshold en prior: een ruwe cosine is alleen te duiden binnen het
            # model dat hem berekende. De wissel van all-MiniLM-L6-v2 naar
            # nomic-embed-text-v2-moe (23 aug 2026, ADR-0007) maakt score_raw
            # onvergelijkbaar over die datum heen. Regels zónder dit veld dateren van
            # vóór de wissel en komen dus uit all-MiniLM-L6-v2.
            "embedder":        model.model_name,
            "added_to_zotero": None,
        }
        for item in all_items
        if item["url"]
    ]

    # 4b. Star-kandidaten opslaan voor verwerking in feedreader-learn.py (na freshrss actualize)
    star_candidates = [i["url"] for i in all_items if i.get("score", 0) >= THRESHOLD_STAR and i.get("url")]
    if star_candidates:
        # Appenden, niet overschrijven. feedreader-learn.py leegt de queue pas na
        # een geslaagde sterractie; draait score.py intussen opnieuw — bijvoorbeeld
        # omdat de FreshRSS-authenticatie een dag faalde — dan zou write_text het
        # bewijs van de vorige ronde wissen. Dat bewijs is wat mark_auto_starred
        # onderscheidt van de vuistregel. learn.py ontdubbelt bij het lezen.
        with STAR_QUEUE.open("a", encoding="utf-8") as f:
            f.write("\n".join(star_candidates) + "\n")
        print(f"     ⭐ {len(star_candidates)} item(s) met score ≥{THRESHOLD_STAR} opgeslagen in star-queue.")
    else:
        print("     Geen star-kandidaten.")

    # 5. Atom-feeds schrijven
    print("[5/5] Atom-feeds genereren...")

    # Type-gefilterde feeds voor NetNewsWire
    for source_type, filename, label, emoji in [
        ("youtube", "youtube",  "YouTube-video's", "▶️"),
        ("podcast", "podcast",  "Podcasts",        "🎙️"),
        ("web",     "webpage",  "Webartikelen",   "📄"),
    ]:
        subset = [i for i in all_items if i["source_type"] == source_type][:MAX_FEED_ITEMS]
        path   = SERVE_DIR / f"filtered-{filename}.xml"
        path.write_text(
            generate_atom(subset, now, feed_title=f"Feedreader {emoji} {label}",
                          feed_slug=filename),
            encoding="utf-8",
        )

    # Logboek bijwerken
    if new_log_entries:
        append_log(LOG_FILE, new_log_entries)

    # 6. Digest genereren voor Mistral push. Ná het logboek: een digestfout mag de
    # ontdubbeling van de volgende run niet raken.
    print("[6/6] Digest genereren...")
    iso = datetime.now(timezone.utc).isocalendar()
    # ISO-jaar, net als `date +%G` in push-digest.sh: rond de jaarwisseling wijkt
    # dat af van het kalenderjaar.
    week_str = f"{iso[0]}-week{iso[1]:02d}"
    # Gitignored instance-data; de upload loopt via een script buiten deze repo
    REPO_DIR = SCRIPT_DIR.parent  # bin/ -> ResearchVault root
    digest_path = REPO_DIR / "vault" / ".cache" / "digest" / f"digest-{week_str}.md"
    if digest_path.exists():
        # Eén digest per week: een mislukte push kan zo hetzelfde bestand opnieuw proberen.
        print(f"     Digest van {week_str} bestaat al.")
    else:
        try:
            digest_items = digest_selectie(
                gescoord,
                existing_identities,
                recente_identiteiten(LOG_FILE, now, DIGEST_VENSTER_DAGEN),
            )
            digest_stars = [
                i["url"] for i in digest_items
                if i.get("score", 0) >= THRESHOLD_STAR and i.get("url")
            ]
            if digest_items:
                digest_count = generate_digest(digest_path, digest_items, digest_stars,
                                               week_str, ontbrekende_feeds=len(bekend))
                print(f"     Digest met {digest_count} items weggeschreven naar {digest_path}")
            else:
                # Niet wegschrijven: het weekbestand wordt niet meer overschreven.
                print("     Geen items voor de digest; volgende run opnieuw.")
        except Exception as fout:
            print(f"     ⚠️  Digest mislukt ({type(fout).__name__}: {fout}); volgende run opnieuw.")

    # ── Samenvatting ──────────────────────────────────────────────────────────
    green  = sum(1 for i in all_items if i["score"] >= THRESHOLD_GREEN)
    yellow = sum(1 for i in all_items if THRESHOLD_YELLOW <= i["score"] < THRESHOLD_GREEN)
    red    = sum(1 for i in all_items if i["score"] < THRESHOLD_YELLOW)

    print(f"\n{'=' * 52}")
    print(f"✅  {len(all_items)} items verwerkt")
    print(f"🟢 {green} sterk  🟡 {yellow} mogelijk  🔴 {red} zwak")
    print(f"📝 {len(new_log_entries)} nieuwe items toegevoegd aan score_log.jsonl")
    print(f"\n   XML YouTube:   http://localhost:8765/filtered-youtube.xml")
    print(f"   XML Podcasts:  http://localhost:8765/filtered-podcast.xml")
    print(f"   XML Web:       http://localhost:8765/filtered-webpage.xml\n")


if __name__ == "__main__":
    main()
