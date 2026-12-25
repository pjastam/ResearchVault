#!/usr/bin/env python3
"""
enrich-inbox.py — Verrijkt Zotero _inbox-items, bijvoorbeeld items die via iOS zijn gedeeld.

Verrijkt items zonder tag '_enriched' met:
1. Metadata: CrossRef (DOI-items) of Open Graph tags (webartikelen)
2. PDF-bijlage via Unpaywall (open access), of een link via de toegangsdienst van je bibliotheek in extra (paywall)
3. HTML-snapshot als linked_file bijlage (webartikelen zonder DOI)

Output (stdout): JSON-summary {"status","enriched","skipped","errors"}
Exit-code: 1 bij een *systematische* storing (zie `systematische_fout`), 0 bij
losse per-item-fouten. Dan draagt de summary ook een "systematisch"-veld en is
"status" gelijk aan "systematisch-gefaald".
Privacypatroon: geen webinhoud in stdout — alles gaat naar lokale bestanden.
"""
import collections
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from zotero_api import inbox_collectie_sleutel, zotero_request
import paden

# ── Constanten ─────────────────────────────────────────────────────────────────


# Zotero-veldnaam voor "publicatienaam" verschilt per itemtype
PUBLICATION_FIELD: dict = {
    "journalArticle": "publicationTitle",
    "magazineArticle": "publicationTitle",
    "newspaperArticle": "publicationTitle",
    "webpage": "websiteTitle",
    "blogPost": "blogTitle",
    # videoRecording, podcast, report etc. hebben geen publicatienaam-veld
}

# Contactadres voor Crossref en Unpaywall: RESEARCHVAULT_CONTACT (zie paden.py). Unpaywall eist er een.
CROSSREF_API = "https://api.crossref.org/works/{}" + (f"?mailto={paden.CONTACT}" if paden.CONTACT else "")
UNPAYWALL_API = "https://api.unpaywall.org/v2/{}?email=" + paden.CONTACT
# Voorvoegsel van de toegangsdienst (EZproxy) van je bibliotheek: RESEARCHVAULT_EZPROXY. Leeg = geen link.
EZPROXY = paden.instelling("RESEARCHVAULT_EZPROXY")


def met_ezproxy(extra: str, doi: str, prefix: str = EZPROXY) -> str:
    """`extra` met een toegangslink erbij. Ongewijzigd zonder instelling, of als er al een link staat
    (ook als het label een voorvoegsel draagt)."""
    if not prefix or "EZProxy:" in extra:
        return extra
    return (extra + f"\nEZProxy: {prefix}https://doi.org/{doi}").strip()

PAPERS_DIR = Path.home() / "Zotero" / "Papers"
SNAPSHOTS_DIR = Path.home() / "Zotero" / "Snapshots"
TRANSCRIPTS_DIR = Path.home() / "Zotero" / "Transcripts"
TRANSCRIPT_CACHE_DIR = paden.TRANSCRIPT_CACHE

UA = "Mozilla/5.0 (Macintosh) enrich-inbox/1.0" + (f" (mailto:{paden.CONTACT})" if paden.CONTACT else "")

# ── HTTP-helpers ────────────────────────────────────────────────────────────────

def _get(url: str, headers: dict = None, timeout: int = 30) -> bytes:
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout,
                                context=paden.ssl_context()) as r:
        return r.read()


# ── _inbox items ophalen ────────────────────────────────────────────────────────

def get_inbox_items() -> list:
    items, PAGE = [], 100
    inbox = inbox_collectie_sleutel()  # stopt met uitleg als _inbox ontbreekt of dubbel is
    try:
        for start in range(0, 5000, PAGE):
            batch = json.loads(
                zotero_request(f"/collections/{inbox}"
                        f"/items?limit={PAGE}&start={start}&format=json")
            )
            if not batch:
                break
            items.extend(batch)
            if len(batch) < PAGE:
                break
    except Exception as e:
        print(f"WAARSCHUWING: _inbox ophalen mislukt: {e}", file=sys.stderr)
    return [i for i in items if i["data"]["itemType"] not in ("attachment", "note")]

# ── DOI-detectie ────────────────────────────────────────────────────────────────

def detect_doi(data: dict) -> Optional[str]:
    if doi := data.get("DOI", "").strip():
        return doi
    m = re.search(r'(?:^|\n)DOI:\s*(10\.\S+)', data.get("extra", ""), re.IGNORECASE)
    if m:
        return m.group(1).rstrip(".,)")
    url = data.get("url", "")
    # doi.org of dx.doi.org links
    m = re.search(r'(?:doi\.org|dx\.doi\.org)/?([^?\s#]+)', url)
    if m:
        return m.group(1).rstrip(".,)")
    # Springer/publisher PDF-URLs: link.springer.com/content/pdf/10.xxx/yyy.pdf
    m = re.search(r'/(10\.\d{4,}/[^?\s#]+?)(?:\.pdf)?$', url)
    if m:
        return m.group(1).rstrip(".,)")
    return None

# ── YouTube-helpers ─────────────────────────────────────────────────────────────

def extract_video_id(url: str) -> Optional[str]:
    m = re.search(r'(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None


def get_cached_transcript(video_id: str) -> Optional[str]:
    cache_file = TRANSCRIPT_CACHE_DIR / f"{video_id}.json"
    if not cache_file.exists():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        return data.get("text") or None
    except Exception:
        return None


def get_cached_shownotes(url: str) -> Optional[str]:
    episode_id = "podcast_" + hashlib.md5(url.encode()).hexdigest()
    cache_file = TRANSCRIPT_CACHE_DIR / f"{episode_id}.json"
    if not cache_file.exists():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if data.get("source") == "shownotes" and data.get("text"):
            return data["text"]
    except Exception:
        pass
    return None

# ── Fase 1: Metadata ─────────────────────────────────────────────────────────────

def crossref_lookup(doi: str) -> dict:
    raw = json.loads(_get(CROSSREF_API.format(urllib.parse.quote(doi, safe=""))))["message"]
    fields = {}
    if raw.get("title"):
        fields["title"] = raw["title"][0]
    creators = []
    for a in raw.get("author", []):
        if "family" in a:
            creators.append({"creatorType": "author",
                              "firstName": a.get("given", ""), "lastName": a["family"]})
        elif "name" in a:
            creators.append({"creatorType": "author", "name": a["name"]})
    if creators:
        fields["creators"] = creators
    if abstract := re.sub(r'<[^>]+>', '', raw.get("abstract", "")).strip():
        fields["abstractNote"] = abstract
    if containers := raw.get("container-title", []):
        fields["publicationTitle"] = containers[0]
    published = raw.get("published-print") or raw.get("published-online") or {}
    parts = published.get("date-parts", [[]])[0]
    if parts:
        fields["date"] = f"{parts[0]}-{parts[1]:02d}" if len(parts) > 1 else str(parts[0])
    for crossref_f, zotero_f in (("volume", "volume"), ("issue", "issue"), ("page", "pages")):
        if raw.get(crossref_f):
            fields[zotero_f] = str(raw[crossref_f])
    if raw.get("DOI"):
        fields["DOI"] = raw["DOI"]
    return fields


def fetch_og_tags(url: str) -> dict:
    try:
        html = _get(url, timeout=15).decode("utf-8", errors="replace")
    except Exception:
        return {}

    def meta(*names) -> str:
        for name in names:
            for pat in [
                rf'<meta[^>]+(?:property|name)\s*=\s*["\'][^"\']*{re.escape(name)}[^"\']*["\'][^>]*content\s*=\s*["\']([^"\']+)',
                rf'<meta[^>]+content\s*=\s*["\']([^"\']+)["\'][^>]*(?:property|name)\s*=\s*["\'][^"\']*{re.escape(name)}[^"\']*["\']',
            ]:
                if m := re.search(pat, html, re.IGNORECASE):
                    return m.group(1).strip()
        return ""

    fields = {}
    if desc := meta("og:description", "description"):
        fields["abstractNote"] = desc
    if author := meta("author", "article:author"):
        parts = author.rsplit(" ", 1)
        fields["creators"] = [{"creatorType": "author",
                                "firstName": parts[0] if len(parts) > 1 else "",
                                "lastName": parts[-1]}]
    if site := meta("og:site_name"):
        fields["publicationTitle"] = site
    if pub := meta("article:published_time", "datePublished"):
        if m := re.match(r'(\d{4}-\d{2}-\d{2})', pub):
            fields["date"] = m.group(1)
    return fields

# ── Fase 2: Bijlage ──────────────────────────────────────────────────────────────

def unpaywall_lookup(doi: str) -> Optional[str]:
    if not paden.CONTACT:
        print("Unpaywall overgeslagen: RESEARCHVAULT_CONTACT is niet ingesteld", file=sys.stderr)
        return None
    try:
        data = json.loads(_get(UNPAYWALL_API.format(urllib.parse.quote(doi, safe=""))))
        best = data.get("best_oa_location") or {}
        return best.get("url_for_pdf") or best.get("url")
    except Exception:
        return None


def download_pdf(pdf_url: str, dest: Path) -> bool:
    try:
        content = _get(pdf_url, timeout=60)
        if not content.startswith(b"%PDF"):
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        return True
    except Exception:
        return False


def fetch_html_snapshot(url: str, dest: Path) -> bool:
    try:
        html = _get(url, timeout=30)
        # Verwijder script- en stijl-tags voor een beter leesbaar snapshot
        cleaned = re.sub(rb'<script[^>]*>.*?</script>', b'', html, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(rb'<style[^>]*>.*?</style>', b'', cleaned, flags=re.DOTALL | re.IGNORECASE)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(cleaned)
        return True
    except Exception:
        return False


def create_attachment(item_key: str, path: Path, content_type: str, title: str):
    payload = json.dumps([{
        "itemType": "attachment", "linkMode": "linked_file",
        "title": title, "parentItem": item_key,
        "contentType": content_type, "path": str(path),
    }]).encode()
    zotero_request("/items", method="POST", data=payload,
            extra_headers={"Content-Type": "application/json"})

# ── Hoofd-enrichment ─────────────────────────────────────────────────────────────

def enrich_item(item: dict) -> dict:
    data = item["data"]
    key = data["key"]
    existing_tags = {t["tag"] for t in data.get("tags", [])}

    if "_enriched" in existing_tags:
        return {"key": key, "status": "skipped"}

    actions = []
    doi = detect_doi(data)
    url = data.get("url", "")

    # ── Fase 1: Metadata (externe API-calls) ─────────────────────────────────
    metadata = {}
    if doi:
        try:
            metadata = crossref_lookup(doi)
            actions.append("crossref")
        except Exception as e:
            print(f"  CrossRef {key}: {e}", file=sys.stderr)
    elif url:
        try:
            metadata = fetch_og_tags(url)
            if metadata:
                actions.append("og-tags")
        except Exception as e:
            print(f"  OG-tags {key}: {e}", file=sys.stderr)

    # ── Fase 2: Bijlage (lokale opslag, vóór Zotero-PATCH) ───────────────────
    pdf_path = snapshot_path = transcript_path = None
    ezproxy_needed = False
    shownotes_text: Optional[str] = None

    if doi:
        if pdf_url := unpaywall_lookup(doi):
            dest = PAPERS_DIR / f"{key}.pdf"
            if download_pdf(pdf_url, dest):
                pdf_path = dest
                actions.append("unpaywall-pdf")
        if not pdf_path:
            ezproxy_needed = True
            actions.append("ezproxy")
            # Probeer ook HTML-snapshot als fallback bijlage (URL is doorgaans wel beschikbaar)
            if url:
                dest = SNAPSHOTS_DIR / f"{key}.html"
                if fetch_html_snapshot(url, dest):
                    snapshot_path = dest
                    actions.append("html-snapshot")
    elif url:
        video_id = extract_video_id(url)
        if video_id:
            # YouTube-item: ruwe transcript uit cache opslaan als linked_file
            transcript_text = get_cached_transcript(video_id)
            if transcript_text:
                dest = TRANSCRIPTS_DIR / f"{key}.txt"
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(transcript_text, encoding="utf-8")
                    transcript_path = dest
                    actions.append("transcript-cache")
                except Exception as e:
                    print(f"  Transcript opslaan {key}: {e}", file=sys.stderr)
        else:
            shownotes_text = get_cached_shownotes(url)
            if shownotes_text:
                actions.append("shownotes")
            else:
                dest = SNAPSHOTS_DIR / f"{key}.html"
                if fetch_html_snapshot(url, dest):
                    snapshot_path = dest
                    actions.append("html-snapshot")

    # ── Zotero bijwerken: één GET → één PATCH → optioneel POST bijlage ────────
    try:
        current = json.loads(zotero_request(f"/items/{key}"))
        current_data = current["data"]
        version = current_data["version"]
        item_type = current_data.get("itemType", "")

        # Bouw gecombineerde update-payload (veldnamen aanpassen per itemtype)
        update: dict = {}
        for k, v in metadata.items():
            if k == "tags":
                continue
            if k == "publicationTitle":
                mapped = PUBLICATION_FIELD.get(item_type)
                if mapped:
                    update[mapped] = v
                # Geen geldig veld voor dit type → weglaten
            elif k == "creators" and item_type == "podcast":
                pass  # Zotero kent bij een podcast geen maker van het type 'author'
            elif k in ("volume", "issue", "pages") and item_type not in (
                "journalArticle", "magazineArticle", "newspaperArticle"
            ):
                pass  # Paginering irrelevant voor niet-artikel types
            else:
                update[k] = v

        if ezproxy_needed and doi:
            extra = current_data.get("extra", "")
            if (nieuw := met_ezproxy(extra, doi)) != extra:
                update["extra"] = nieuw

        if shownotes_text and not update.get("abstractNote") \
                and not current_data.get("abstractNote", "").strip():
            update["abstractNote"] = shownotes_text

        # Tags: bewaar bestaande + voeg nieuwe toe
        new_tags = list(current_data.get("tags", []))
        tag_names = {t["tag"] for t in new_tags}
        new_tags.append({"tag": "_enriched"})
        if metadata and "_enriched-metadata" not in tag_names:
            new_tags.append({"tag": "_enriched-metadata"})
        if pdf_path and "_enriched-pdf" not in tag_names:
            new_tags.append({"tag": "_enriched-pdf"})
        if ezproxy_needed and "_enriched-oa-missing" not in tag_names:
            new_tags.append({"tag": "_enriched-oa-missing"})
        if snapshot_path and "_enriched-snapshot" not in tag_names:
            new_tags.append({"tag": "_enriched-snapshot"})
        if transcript_path and "_enriched-transcript" not in tag_names:
            new_tags.append({"tag": "_enriched-transcript"})
        if shownotes_text and "_enriched-shownotes" not in tag_names:
            new_tags.append({"tag": "_enriched-shownotes"})
        update["tags"] = new_tags

        zotero_request(
            f"/items/{key}", method="PATCH",
            data=json.dumps(update).encode(),
            extra_headers={"Content-Type": "application/json",
                   "If-Unmodified-Since-Version": str(version)},
        )

        # Bijlage aanmaken na de PATCH (verwijzing naar al opgeslagen bestand)
        if pdf_path:
            create_attachment(key, pdf_path, "application/pdf", f"PDF – {doi}")
        if snapshot_path:
            create_attachment(key, snapshot_path, "text/html", "Snapshot")
        if transcript_path:
            create_attachment(key, transcript_path, "text/plain", "Transcript")

        return {"key": key, "status": "ok", "actions": actions}

    except Exception as e:
        return {"key": key, "status": "error", "error": str(e), "actions": actions}

# ── Main ──────────────────────────────────────────────────────────────────────────

# Wanneer is een run "systematisch gefaald"? ─────────────────────────────────────
# Zonder deze toets kan een run {"status": "ok", "enriched": 0, "errors": [5x HTTP 501]}
# melden met exit 0. Is de schrijfweg naar Zotero dicht, dan faalt élke PATCH — maar de
# leeskant werkt, dus de stap ziet er gezond uit. De items blijven dan onverrijkt, waarna
# hun Go-bundle op "leeg" strandt. Een dichte schrijfweg mag zich niet voordoen als een
# rustige dag (zelfde regel als `afgekapt` in freshrss_utils.StreamResult).
#
# Niet élke fout is een storing: één kapotte CrossRef-lookup of een 404 op een snapshot
# is normaal per-item-ruis. Onderscheidend is het *patroon* — daarom twee criteria.
SYSTEMATISCH_MIN_FOUTEN = 3


def _foutsignatuur(error: str) -> str:
    """Kort kenmerk waarop fouten worden gegroepeerd: de HTTP-status als die er is,
    anders de eerste regel. Zo vallen 5x 'HTTP 501' samen, maar blijven vijf
    verschillende netwerkfouten vijf losse gevallen."""
    m = re.search(r"HTTP (\d{3})", error or "")
    if m:
        return f"HTTP {m.group(1)}"
    return (error or "?").strip().splitlines()[0][:60]


def systematische_fout(enriched: int, errors: list[dict]) -> str | None:
    """Geeft een omschrijving als deze run op een storing wijst, anders None.

    Twee criteria, beide met een ondergrens zodat een enkel stuk item geen alarm geeft:
      1. geen enkele poging slaagde (de weg is dicht);
      2. één oorzaak domineert: dezelfde signatuur bij minstens de helft van de pogingen.
    """
    pogingen = enriched + len(errors)
    if len(errors) < SYSTEMATISCH_MIN_FOUTEN:
        return None
    if enriched == 0:
        top = collections.Counter(_foutsignatuur(e.get("error", "")) for e in errors)
        sig, n = top.most_common(1)[0]
        return (f"geen enkele van de {pogingen} pogingen slaagde "
                f"(meest voorkomend: {n}x {sig})")
    top = collections.Counter(_foutsignatuur(e.get("error", "")) for e in errors)
    sig, n = top.most_common(1)[0]
    if n >= SYSTEMATISCH_MIN_FOUTEN and n * 2 >= pogingen:
        return f"{n} van {pogingen} pogingen faalden met dezelfde oorzaak ({sig})"
    return None


def main():
    items = get_inbox_items()
    enriched = skipped = 0
    errors = []

    for item in items:
        result = enrich_item(item)
        print(f"  {result['status']:7s} {result['key']} "
              f"{result.get('actions', [])}", file=sys.stderr)
        if result["status"] == "ok":
            enriched += 1
        elif result["status"] == "skipped":
            skipped += 1
        else:
            errors.append({"key": result["key"], "error": result.get("error", "?")})
        if result["status"] != "skipped":   # overslaan doet geen verzoek
            time.sleep(1.5)  # Beleefd jegens externe APIs en Zotero Web API rate limit

    storing = systematische_fout(enriched, errors)
    print(json.dumps({
        "status": "systematisch-gefaald" if storing else "ok",
        "enriched": enriched,
        "skipped": skipped,
        "errors": errors,
        **({"systematisch": storing} if storing else {}),
    }, ensure_ascii=False))
    if storing:
        # Naar stderr én non-zero exit: pipeline.py logt dan zijn eigen
        # "WAARSCHUWING: enrich-inbox ... gefaald"-regel, die wél opvalt in de log.
        print(f"FOUT: verrijking systematisch gefaald — {storing}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
