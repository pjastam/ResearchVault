"""
paden.py — één plek voor de paden van de vault
===============================================
Scripts halen hier op waar hun gegevens liggen, waar hun buurscripts staan en met welke
Python ze elkaar starten. Zo kan de code verhuizen zonder dat een script zijn gegevens
kwijtraakt, en staat er geen pad of gegeven van één bepaalde machine in de scripts zelf.

Instellingen (omgeving, of een regel NAAM=waarde in MACHINE_ENV):
    ZOTERO_PYTHON          — de Python van zotero-mcp, als die niet op de standaardplek staat
    RESEARCHVAULT_CONTACT  — e-mailadres dat Crossref en Unpaywall als afzender krijgen
    RESEARCHVAULT_NOTIFY   — opdracht die een melding verstuurt (titel en bericht als argumenten)
    RESEARCHVAULT_EZPROXY  — voorvoegsel van de toegangsdienst van je bibliotheek; leeg = geen link
"""

import functools
import os
import ssl
from pathlib import Path

CODE  = Path(__file__).resolve().parent   # hier staan de scripts
REPO  = CODE.parent
DATA  = REPO / ".claude"                  # logboek, wachtrijen en caches
VAULT = REPO / "vault"

# Bestand met instellingen van deze machine; elders neerzetten kan met RESEARCHVAULT_ENV.
MACHINE_ENV = Path(os.environ.get("RESEARCHVAULT_ENV") or Path.home() / "bin" / ".researchvault-env")

FEEDS_FILE       = DATA / "feedreader-list.txt"
VAKTERMEN_FILE   = DATA / "vaktermen.toml"   # vaste vertalingen voor de zoeklaag
SCORE_LOG        = DATA / "score_log.jsonl"
SKIP_QUEUE       = DATA / "skip_queue.jsonl"
GO_QUEUE         = DATA / "go_queue.jsonl"
STAR_QUEUE       = DATA / "star_queue.txt"   # kandidaten voor het auto-sterren, tussen score en learn
INBOX_REMOVALS   = DATA / "inbox-removals.jsonl"
BACKFILL_STATE   = DATA / "backfill_state.json"
SELECTIES        = DATA / "selecties"             # een bestand per levering van de selectielijst
SELECTIE_KEUZES  = DATA / "selectie_keuzes.jsonl"
INBOX_HTML       = CODE / "inbox.html"   # een pagina, geen gegeven
TRANSCRIPT_CACHE = DATA / "transcript_cache"
PURE_CACHE       = DATA / "pure_cache"


def instelling(naam: str) -> str:
    """Waarde uit de omgeving, anders uit MACHINE_ENV; leeg als ze nergens staat."""
    waarde = os.environ.get(naam, "")
    if waarde:
        return waarde
    try:
        regels = MACHINE_ENV.read_text(encoding="utf-8").splitlines()
    except OSError:  # geen bestand, of een dienstaccount dat er niet bij mag
        return ""
    for regel in regels:
        n, _, w = regel.strip().removeprefix("export ").partition("=")
        if n == naam:
            waarde = w.strip().strip('"').strip("'")
    return waarde


# De scripts lezen de zoekindex die zotero-mcp schrijft; met diens Python gebruiken ze
# dezelfde chromadb-versie als de schrijver.
PYTHON = Path(os.environ.get("ZOTERO_PYTHON")
              or Path.home() / ".local" / "share" / "uv" / "tools" / "zotero-mcp-server" / "bin" / "python3")

CONTACT = instelling("RESEARCHVAULT_CONTACT")


@functools.lru_cache(maxsize=1)
def ssl_context():
    """Voor verbindingen met willekeurige sites: de wortelcertificaten van certifi, of None zonder dat pakket."""
    # De bundel van macOS die Python leest kan achterlopen: een site met een nieuwere wortel faalt er dan op.
    try:
        import certifi
    except ImportError:
        return None  # urlopen neemt dan de standaard van Python
    return ssl.create_default_context(cafile=certifi.where())
