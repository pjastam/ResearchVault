#!/usr/bin/env python3
"""
fetch-fulltext.py — Haal de volledige tekst van een Zotero-item op en sla op naar bestand.

Gebruik:
    python3 bin/fetch-fulltext.py ITEMKEY vault/.cache/bestand.txt

De volledige tekst wordt naar het opgegeven bestand geschreven.
Alleen lengte en status worden geprint — nooit de inhoud zelf.
"""

import html as html_module
import json
import os
import re
import sys
from pathlib import Path

# Laad vault .env als ZOTERO_API_KEY nog niet in de omgeving staat
if not os.environ.get("ZOTERO_API_KEY"):
    env_file = Path(__file__).parent.parent / ".env"
    if env_file.exists():
        from dotenv import load_dotenv
        load_dotenv(env_file)


# Onder deze grens is de opschoning mislukt of is er geen artikel (betaalmuur, cookiemuur,
# pagina die haar tekst pas via JavaScript laadt). Gekozen op een telling van opgeslagen
# pagina's: tot 75 woorden ligt een groep mislukkingen, daarboven beginnen de korte artikelen.
# Gelijk aan MIN_WEBTEKST_WOORDEN in build-zotero-bundle.py.
MIN_ARTIKEL_WOORDEN = 75


def extract_article_text(raw_html: str) -> str:
    """Haal de artikeltekst uit snapshot-HTML, zonder menu's, reclame en reacties.

    Er is bewust geen terugval op de hele pagina: bij een kort artikel is het meeste daarvan
    menutekst en koppen van andere artikelen, en de wiki-motor maakt daar begrippen van.
    Te weinig schone tekst geeft dus een lege string en daarmee een bundle met status `leeg`.
    Ontbreekt trafilatura, dan stopt het script met een fout in plaats van stil rommel te leveren.
    """
    import trafilatura
    return _bruikbaar(trafilatura.extract(raw_html, include_comments=False, include_tables=True))


def _bruikbaar(tekst: str | None) -> str:
    """De tekst als hij lang genoeg is voor een artikel, anders leeg. Los testbaar zonder trafilatura."""
    tekst = (tekst or "").strip()
    return tekst if len(tekst.split()) >= MIN_ARTIKEL_WOORDEN else ""


def snapshot_pad(attachment: dict, storage: Path) -> Path | None:
    """Het HTML-bestand van een snapshot: het gekoppelde bestand, of dat in de Zotero-opslag."""
    data = attachment["data"]
    if data.get("linkMode") == "linked_file":
        kandidaten = [Path(data["path"])] if data.get("path") else []
    else:
        kandidaten = sorted((storage / attachment["key"]).glob("*.html"))
    return next((p for p in kandidaten if p.is_file()), None)


def main():
    if len(sys.argv) != 3:
        print("Gebruik: fetch-fulltext.py ITEMKEY doelbestand.txt", file=sys.stderr)
        sys.exit(1)

    item_key = sys.argv[1]
    output_path = sys.argv[2]

    # Gebruik web API als ZOTERO_API_KEY beschikbaar is, anders lokale API
    if not os.environ.get("ZOTERO_API_KEY"):
        os.environ["ZOTERO_LOCAL"] = "true"

    from zotero_mcp.server import get_zotero_client

    client = get_zotero_client()

    # Haal children op om attachment key te vinden
    children = client.children(item_key)
    attachments = [
        c for c in children
        if c["data"].get("itemType") == "attachment"
        and c["data"].get("contentType") in ("application/pdf", "text/html")
    ]

    if not attachments:
        # Probeer ook snapshot en andere types
        attachments = [
            c for c in children
            if c["data"].get("itemType") == "attachment"
            and c["data"].get("contentType") not in ("", None)
        ]

    if not attachments:
        # Fallback: zoek naar transcript-note (_transcript tag).
        # Web API heeft een bekende bug waarbij notes niet opvraagbaar zijn via GET,
        # ook al zijn ze aangemaakt. Gebruik lokale Zotero API (port 23119) als fallback.
        def _find_transcript_notes(items):
            return [
                c for c in items
                if c["data"].get("itemType") == "note"
                and any(t["tag"] == "_transcript" for t in c["data"].get("tags", []))
            ]

        transcript_notes = _find_transcript_notes(children)

        if not transcript_notes:
            # Fallback naar lokale Zotero API
            try:
                import urllib.request as _ureq
                _local_url = f"http://localhost:23119/api/users/0/items/{item_key}/children"
                with _ureq.urlopen(_local_url, timeout=5) as _r:
                    _local_children = json.loads(_r.read())
                transcript_notes = _find_transcript_notes(_local_children)
                if transcript_notes:
                    print(f"  Transcript-note gevonden via lokale Zotero API", file=sys.stderr)
            except Exception as _e:
                print(f"  Lokale Zotero API niet bereikbaar: {_e}", file=sys.stderr)
        if transcript_notes:
            note_html = transcript_notes[0]["data"].get("note", "")
            # Strip HTML-tags en decode HTML-entiteiten
            text = re.sub(r"<[^>]+>", " ", note_html)
            content = html_module.unescape(text).strip()
            content = re.sub(r" {2,}", " ", content)
            if content:
                os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
                with open(output_path, "w", encoding="utf-8") as f:
                    f.write(content)
                print(f"Opgeslagen: {output_path} ({len(content):,} tekens, type: transcript note)")
                return
        # Fallback: gebruik abstractNote als het item de _enriched-shownotes tag heeft.
        # Dit dekt podcast-items die via enrich-inbox.py show notes hebben gekregen
        # maar nog geen transcript-bijlage hebben.
        try:
            import urllib.request as _ureq
            _item_url = f"http://localhost:23119/api/users/0/items/{item_key}"
            with _ureq.urlopen(_item_url, timeout=5) as _r:
                _item_data = json.loads(_r.read())
            _tags = [t["tag"] for t in _item_data["data"].get("tags", [])]
            if "_enriched-shownotes" in _tags:
                _abstract = _item_data["data"].get("abstractNote", "").strip()
                if _abstract:
                    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
                    with open(output_path, "w", encoding="utf-8") as f:
                        f.write(_abstract)
                    print(f"Opgeslagen: {output_path} ({len(_abstract):,} tekens, type: shownotes)")
                    return
        except Exception as _e:
            print(f"  Show notes fallback mislukt: {_e}", file=sys.stderr)

        print(f"Geen bijlage of transcript-note gevonden voor item {item_key}", file=sys.stderr)
        sys.exit(1)

    attachment_key = attachments[0]["key"]
    attachment_type = attachments[0]["data"].get("contentType", "?")
    attachment_link_mode = attachments[0]["data"].get("linkMode", "")
    attachment_path = attachments[0]["data"].get("path", "")

    # Webpagina: eerst het opgeslagen bestand opschonen. De fulltext-index van Zotero bevat de
    # hele pagina, dus die telt alleen als er geen bestand is.
    snapshot = None
    if attachment_type == "text/html":
        snapshot = snapshot_pad(attachments[0], Path.home() / "Zotero" / "storage")

    content = ""
    if snapshot:
        content = extract_article_text(snapshot.read_text(encoding="utf-8", errors="replace"))
        print(f"  Snapshot gelezen: {snapshot.name} ({len(content):,} tekens, schoongemaakt)", file=sys.stderr)
    else:
        try:
            content = client.fulltext_item(attachment_key).get("content", "")
        except Exception:
            pass  # zie de fallbacks hieronder

    # Fallback voor linked_file text/plain (transcripten): lees direct van het opgegeven pad.
    if not content and attachment_type == "text/plain" and attachment_link_mode == "linked_file" and attachment_path:
        linked = Path(attachment_path)
        if linked.exists():
            content = linked.read_text(encoding="utf-8", errors="replace")
            print(f"  Linked transcript gelezen: {linked.name} ({len(content):,} tekens)", file=sys.stderr)

    # Fallback voor PDF: pyzotero gebruikt het web-gebruiker-ID ook in lokale modus,
    # waardoor /users/<nummer>/... 404 geeft. Direct via de lokale REST API met /users/0/.
    if not content and attachment_type == "application/pdf":
        try:
            import urllib.request as _ureq
            _ft_url = f"http://localhost:23119/api/users/0/items/{attachment_key}/fulltext"
            with _ureq.urlopen(_ft_url, timeout=10) as _r:
                _ft_data = json.loads(_r.read())
                content = _ft_data.get("content", "")
                if content:
                    print(f"  PDF-fulltext via lokale API ({len(content):,} tekens)", file=sys.stderr)
        except Exception as _e:
            print(f"  Lokale fulltext-API niet bereikbaar voor PDF: {_e}", file=sys.stderr)

    if not content:
        print(f"Geen tekstinhoud gevonden in bijlage {attachment_key} (type: {attachment_type})",
              file=sys.stderr)
        sys.exit(1)

    # Schrijf naar doelbestand
    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)

    print(f"Opgeslagen: {output_path} ({len(content):,} tekens, type: {attachment_type})")


if __name__ == "__main__":
    main()
