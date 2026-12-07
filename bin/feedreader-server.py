#!/usr/bin/env python3
"""
feedreader-server.py — Lokale HTTP-server voor de feedreader
=============================================================
Serveert statische bestanden uit SERVE_DIR en handelt GET /action?type=skip
requests af om items toe te voegen aan de skip-queue (negatief leersignaal).

Biedt ook een REST API voor de inbox-review HTML-pagina (/inbox):
  GET  /inbox               → inbox.html
  GET  /api/inbox/items     → gecombineerde scores + itemlijst (momentopnamen)
  GET  /api/inbox/summary/{key} → samenvatting van één item
  GET  /api/inbox/jobs      → status van de jobs van inbox-drain.py
  POST /api/inbox/go|nogo|summarize|refresh → verzoek in de wachtrij

Deze server kan via een publieke tunnel aan het internet hangen en raakt Zotero daarom niet
aan: hij leest momentopnamen en schrijft verzoeken in `go_queue.jsonl`. Het werk doet
`inbox-drain.py`, dat als eigenaar van de bibliotheek draait.

Gebruik (bijvoorbeeld als launchd-dienst):
    python3 feedreader-server.py
"""

import http.server
import ipaddress
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

SERVE_DIR  = Path.home() / ".local" / "share" / "feedreader-serve"
import paden

SKIP_QUEUE = paden.SKIP_QUEUE
PORT       = int(os.environ.get("FEEDREADER_PORT", "8765"))   # override voor test-instance
BIND       = os.environ.get("FEEDREADER_BIND", "")           # leeg = alle interfaces; testinstantie: 127.0.0.1
# Alleen voor een testinstantie op 127.0.0.1: daar komt álle verkeer van loopback.
INBOX_VIA_LOOPBACK = os.environ.get("FEEDREADER_INBOX_LOKAAL") == "1"


def lees_netten(tekst: str) -> list:
    """Adresbereiken (CIDR, gescheiden door komma of spatie). Een onleesbaar bereik stopt de server:
    stil overslaan zou de inbox dichter of opener maken dan bedoeld."""
    try:
        return [ipaddress.ip_network(deel, strict=False) for deel in tekst.replace(",", " ").split()]
    except ValueError as exc:
        sys.exit(f"FOUT: FEEDREADER_INBOX_NETTEN bevat een onleesbaar adresbereik: {exc}")


# Welke netwerken bij de inbox-routes mogen. Leeg = geen enkel: standaard dicht.
INBOX_NETTEN = lees_netten(os.environ.get("FEEDREADER_INBOX_NETTEN", ""))

# Zotero keys zijn altijd 8 hoofdletters/cijfers
_KEY_RE = re.compile(r'^[A-Z0-9]{8}$')

VAULT_ROOT = Path(__file__).resolve().parent.parent
INBOX_DIR  = VAULT_ROOT / "vault" / ".cache"   # temp-input (fase-2 previews e.d.); gitignored

# Score-snapshot voor de inbox-pagina, geschreven door `index-score.py --snapshot` in de
# batch. Deze server kan onder een dienstaccount zonder schrijfrecht draaien en opent
# ChromaDB niet zelf (die wordt read-write geopend), dus scoren gebeurt in de batch en hier
# wordt alleen gelezen. Bewust NIET in SERVE_DIR: die map wordt statisch uitgeleverd en kan
# aan het publieke internet hangen — Zotero-titels en abstracts horen daar niet opvraagbaar te zijn.
SCORES_SNAPSHOT = INBOX_DIR / "inbox-scores.json"

# Deze server raakt Zotero niet meer aan: hij kan via een publieke tunnel aan het
# internet hangen. Lezen gaat uit momentopnamen die `inbox-drain.py` (als eigenaar van de
# bibliotheek) schrijft; Go, No-go, samenvatten en verversen zijn regels in een wachtrij waaraan
# deze server alleen toevoegt. INBOX_QUEUE: eigen wachtrij voor een testinstantie.
ITEMS_SNAPSHOT = INBOX_DIR / "inbox-items.json"
JOBS_SNAPSHOT  = INBOX_DIR / "inbox-jobs.json"
GO_QUEUE       = Path(os.environ.get("INBOX_QUEUE") or paden.GO_QUEUE)




def lees_score_snapshot(pad: Path | None = None):
    """Lees de score-snapshot. Geeft `(scores_by_key, generated_at, status)`.

    Status is `ok`, `ontbreekt` of `onleesbaar`. Een storing wordt hier bewust **niet**
    opgeslokt: tot 26 sep 2026 startte deze route `index-score.py` zelf en viel bij een
    non-zero exit stil terug op een lege scoretabel, waarna de pagina een keurige 200 gaf
    met alleen ongescoorde items. Sindsdien gaat elke faalvorm naar stderr — bij een
    launchd-dienst kan die naar de serverlog — én naar de client, die er een zichtbare
    melding van maakt.

    Staat op modulehoogte en niet in de handler omdat er niets aan `self` hangt; zo is hij
    los te testen zonder een HTTP-request na te bootsen.
    """
    pad = pad or SCORES_SNAPSHOT
    try:
        rauw = Path(pad).read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"[inbox] score-snapshot ontbreekt: {pad} — "
              f"draait de batchstap 'index-score.py --snapshot' wel?", file=sys.stderr)
        return {}, None, "ontbreekt"
    except OSError as exc:
        print(f"[inbox] score-snapshot onleesbaar: {exc}", file=sys.stderr)
        return {}, None, "onleesbaar"

    try:
        data = json.loads(rauw)
        items = data["items"]
        scores = {item["key"]: item for item in items}
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        print(f"[inbox] score-snapshot corrupt: {exc}", file=sys.stderr)
        return {}, None, "onleesbaar"

    return scores, data.get("generated_at"), "ok"


def inbox_toegestaan(client_ip: str, via_loopback: bool | None = None, netten: list | None = None) -> bool:
    """De inbox-routes zijn er alleen voor adressen uit FEEDREADER_INBOX_NETTEN, en nooit voor loopback.

    Een publieke tunnel stuurt alles door naar `localhost`, dus publiek verkeer komt hier altijd
    van loopback binnen; verkeer over het eigen netwerk of een VPN komt van een ander adres.
    Loopback wordt daarom altijd geweigerd, ook als het in de lijst staat; elk ander adres mag
    er alleen in als het in een van de ingestelde netwerken valt. Zonder instelling is de inbox
    dicht. De feeds blijven voor iedereen: een feedlezer kan ze via de tunnel ophalen. Prijs: de
    inbox-pagina werkt op de machine zelf niet meer via `localhost`, wel via een ander adres.
    """
    if INBOX_VIA_LOOPBACK if via_loopback is None else via_loopback:
        return True
    try:
        ip = ipaddress.ip_address(client_ip.split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_loopback:
        return False
    return any(ip in net for net in (INBOX_NETTEN if netten is None else netten))


def _is_inbox_pad(path: str) -> bool:
    return path == "/inbox" or path.startswith("/api/inbox")


def lees_itemlijst(pad: Path | None = None):
    """Lees de itemlijst van `inbox-drain.py`. Geeft `(items, generated_at, status)`.

    Zelfde drie uitkomsten als `lees_score_snapshot`, om dezelfde reden: een ontbrekende of
    stukke lijst mag er niet uitzien als een lege `_inbox`.
    """
    pad = pad or ITEMS_SNAPSHOT
    try:
        data = json.loads(Path(pad).read_text(encoding="utf-8"))
        items = data["items"]
        if not isinstance(items, list):
            raise TypeError("items is geen lijst")
    except FileNotFoundError:
        print(f"[inbox] itemlijst ontbreekt: {pad} — draait inbox-drain.py wel?", file=sys.stderr)
        return [], None, "ontbreekt"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[inbox] itemlijst onleesbaar: {exc}", file=sys.stderr)
        return [], None, "onleesbaar"
    return items, data.get("generated_at"), "ok"


_wachtrij_lock = threading.Lock()
_in_wachtrij   = {}    # job-sleutel → tijdstip waarop deze server het verzoek neerlegde
_WACHT_MAX     = 3600  # daarna geldt een nooit opgepakt verzoek als verloren
_JOB_VENSTER    = 12 * 3600

_JOB_PREFIX = {"go": "", "summarize": "sum_", "nogo": "nogo_"}


def zet_in_wachtrij(op: str, key: str, pad: Path | None = None) -> None:
    """Voegt één verzoek toe. Alleen handeling en sleutel: de verwerker vertrouwt niets anders."""
    regel = json.dumps({"op": op, "key": key, "ts": time.time()})
    with _wachtrij_lock:
        with (pad or GO_QUEUE).open("a", encoding="utf-8") as f:
            f.write(regel + "\n")
        if op in _JOB_PREFIX:
            _in_wachtrij[_JOB_PREFIX[op] + key] = time.time()


def lees_jobs(pad: Path | None = None) -> dict:
    """Jobstatus van de verwerker, aangevuld met wat hier nog op verwerking wacht.

    Tussen het neerleggen van een verzoek en de start van de verwerker kent het statusbestand
    de job nog niet; zonder deze aanvulling zou de pagina hem in die seconden als onbekend zien.
    """
    try:
        staat = json.loads((pad or JOBS_SNAPSHOT).read_text(encoding="utf-8"))
        jobs = dict(staat.get("jobs") or {})
        paused = staat.get("paused")
    except (OSError, ValueError, AttributeError, TypeError):
        jobs, paused = {}, None
    nu = time.time()
    # Het statusbestand bewaart een week; de statusbalk hoort alleen het werk van vandaag te tellen.
    jobs = {k: v for k, v in jobs.items()
            if isinstance(v, dict) and nu - v.get("updated", 0) <= _JOB_VENSTER}
    with _wachtrij_lock:
        for job_key, sinds in list(_in_wachtrij.items()):
            job = jobs.get(job_key)
            if (job and job.get("updated", 0) >= sinds) or nu - sinds > _WACHT_MAX:
                del _in_wachtrij[job_key]
            else:
                jobs[job_key] = {"status": "pending", "path": None, "error": None}
    return {"jobs": jobs, "paused": paused}


def veilig_pad(basis: Path, verzoekpad: str) -> Path | None:
    """Zet een URL-pad om naar een pad binnen `basis`, of None als het eruit wijst.

    `http.server.SimpleHTTPRequestHandler.translate_path()` strijkt `..` zelf weg,
    maar routes die het pad zélf samenstellen omzeilen die bescherming. Dat gold
    voor `_serve_xml`: `SERVE_DIR / path.lstrip("/")` liet `/../buiten.xml` uit de
    serveermap klimmen. Hangt de server via een publieke tunnel aan het internet,
    dan is dat een onauthenticated leesmogelijkheid op elk `.xml`-bestand van de
    gebruiker.

    Twee stappen zijn allebei nodig: eerst percent-decoderen, want anders glipt
    `%2e%2e/` erlangs; daarna het opgeloste pad vergelijken met de wortel, wat ook
    symlinks afvangt die naar buiten wijzen.
    """
    schoon = urllib.parse.unquote(verzoekpad).lstrip("/")
    if "\x00" in schoon:
        return None
    try:
        doel = (basis / schoon).resolve()
        wortel = basis.resolve()
    except OSError:
        return None
    return doel if doel.is_relative_to(wortel) and doel != wortel else None


class FeedreaderHandler(http.server.SimpleHTTPRequestHandler):

    _FEED_FILES = ("filtered-webpage.xml", "filtered-youtube.xml", "filtered-podcast.xml")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SERVE_DIR), **kwargs)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path   = parsed.path

        if _is_inbox_pad(path) and not inbox_toegestaan(self.client_address[0]):
            self.send_error(404)   # 404 en niet 403: niet verklappen dat de route bestaat
            return

        if path == "/action":
            self._handle_action(parsed.query)
        elif path == "/inbox":
            self._serve_inbox_html()
        elif path == "/api/inbox/items":
            self._handle_inbox_items()
        elif path.startswith("/api/inbox/summary/"):
            key = path[len("/api/inbox/summary/"):]
            self._handle_inbox_summary(key)
        elif path == "/api/inbox/jobs":
            self._handle_inbox_jobs()
        elif path.endswith(".xml"):
            self._serve_xml(path)
        else:
            super().do_GET()

    def do_POST(self):
        if not inbox_toegestaan(self.client_address[0]):   # alle POST-routes zijn inbox-routes
            self.send_error(404)
            return
        # CSRF-bescherming: vereis application/json en blokkeer cross-origin verzoeken.
        # Origin mag ontbreken (programmatische aanroepen), maar als die er is moet hij
        # overeenkomen met de Host-header (same-server; werkt ook bij toegang via een IP-adres).
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._respond_json(403, {"error": "forbidden"})
            return
        origin = self.headers.get("Origin", "")
        host   = self.headers.get("Host", "")
        if origin and origin != f"http://{host}":
            self._respond_json(403, {"error": "forbidden"})
            return

        parsed = urllib.parse.urlparse(self.path)
        path   = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        body   = self.rfile.read(length) if length else b""
        try:
            data = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self._respond_json(400, {"error": "Invalid JSON"})
            return

        if path == "/api/inbox/go":
            self._handle_go(data)
        elif path == "/api/inbox/nogo":
            self._handle_nogo(data)
        elif path == "/api/inbox/summarize":
            self._handle_summarize(data)
        elif path == "/api/inbox/refresh":
            self._handle_refresh()
        else:
            self._respond_json(404, {"error": "Not found"})

    def do_OPTIONS(self):
        path = urllib.parse.urlparse(self.path).path
        self.send_response(200)
        if not path.startswith("/api/inbox"):
            # Niet-API paden (bijv. /action GIF): wildcard OK (GET-only, geen subprocessen)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        # Geen CORS-headers voor /api/inbox/* — inbox.html is same-origin
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # ── Inbox HTML ────────────────────────────────────────────────────────────

    def _serve_inbox_html(self):
        html_path = paden.INBOX_HTML
        if not html_path.exists():
            self._respond_html(404, "<p>inbox.html niet gevonden.</p>")
            return
        data = html_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    # ── Inbox API ─────────────────────────────────────────────────────────────

    def _handle_inbox_items(self):
        """Combineert de score-snapshot met de itemlijst van inbox-drain.py."""
        scores_by_key, scores_generated_at, scores_status = lees_score_snapshot()
        inbox_items, items_generated_at, items_status = lees_itemlijst()
        if items_status != "ok":
            self._respond_json(503, {
                "error": ("The item list is " + {"ontbreekt": "missing", "onleesbaar": "unreadable"}.get(items_status, items_status)
                          + " — has inbox-drain.py run?"),
                "items_status": items_status,
            })
            return

        combined = []
        for item in inbox_items:
            key = item.get("key", "")
            score_data = scores_by_key.get(key, {})
            combined.append({
                "key":        key,
                "title":      item.get("title", ""),
                "type":       item.get("type", ""),
                "author":     item.get("author", ""),
                "year":       item.get("year", ""),
                "tags":       item.get("tags", []),
                "url":        item.get("url", ""),
                "abstract":   item.get("abstract", ""),
                "zotero_url": f"zotero://select/library/items/{key}",
                "score":      score_data.get("score"),
                "label":      score_data.get("label"),
            })

        # Sorteer: gescoorde items eerst (op score desc), dan ongescoorde. Dat is precies het
        # juiste gedrag voor een item dat ná de laatste batchrun in de _inbox belandde: het
        # staat er wél, onderaan, zonder verzonnen score.
        combined.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0)))
        self._respond_json(200, {
            "generated_at":       scores_generated_at,
            "scores_status":      scores_status,
            "items_generated_at": items_generated_at,
            "items_status":       items_status,
            "items":              combined,
        })

    def _handle_inbox_summary(self, key: str):
        """Leest een al-gegenereerde samenvatting uit .cache/_summary_{key}.md."""
        if not _KEY_RE.fullmatch(key):
            self._respond_json(400, {"error": "Invalid key"})
            return
        summary_path = INBOX_DIR / f"_summary_{key}.md"
        if not summary_path.exists():
            self._respond_json(404, {"status": "not_found"})
            return
        text = summary_path.read_text(encoding="utf-8")
        self._respond_json(200, {"status": "ready", "text": text})

    def _handle_inbox_jobs(self):
        """Geeft de status van alle jobs terug, en of de No-go-rem is aangeslagen."""
        staat = lees_jobs()
        counts = {"pending": 0, "running": 0, "done": 0, "error": 0}
        for v in staat["jobs"].values():
            status = v.get("status") if isinstance(v, dict) else None
            counts[status] = counts.get(status, 0) + 1
        self._respond_json(200, {"jobs": staat["jobs"], "counts": counts,
                                 "paused": staat["paused"]})

    def _wachtrij_verzoek(self, op: str, data: dict):
        """Go, No-go en samenvatten: sleutel toetsen en het verzoek neerleggen.

        Het werk zelf (Zotero, bundle, ingest) doet `inbox-drain.py` als eigenaar van de
        bibliotheek. Titel, type en url uit het verzoek worden bewust niet doorgegeven.
        """
        key = (data.get("key") or "").strip() if isinstance(data.get("key"), str) else ""
        if not _KEY_RE.fullmatch(key):
            self._respond_json(400, {"error": "Invalid key"})
            return
        lopend = lees_jobs()["jobs"].get(_JOB_PREFIX[op] + key, {})
        if lopend.get("status") in ("pending", "running"):
            self._respond_json(200, {"queued": False, "reason": "al in wachtrij"})
            return
        self._leg_neer(op, key)

    def _leg_neer(self, op: str, key: str):
        try:
            zet_in_wachtrij(op, key)
        except OSError as exc:
            print(f"[inbox] wachtrij niet schrijfbaar: {exc}", file=sys.stderr)
            self._respond_json(500, {"error": "The queue is not writable"})
            return
        self._respond_json(200, {"queued": True})

    def _handle_go(self, data: dict):
        self._wachtrij_verzoek("go", data)

    def _handle_nogo(self, data: dict):
        self._wachtrij_verzoek("nogo", data)

    def _handle_summarize(self, data: dict):
        self._wachtrij_verzoek("summarize", data)

    def _handle_refresh(self):
        """Vraagt de verwerker de itemlijst opnieuw uit Zotero te halen."""
        self._leg_neer("refresh", "")

    # ── Bestaande routes ──────────────────────────────────────────────────────

    def _serve_xml(self, path: str):
        """Serveert XML-feeds altijd als volledige respons (nooit 304)."""
        file_path = veilig_pad(SERVE_DIR, path)
        # 404 en niet 403: een verboden pad mag niet verklappen of het bestaat.
        if file_path is None or not file_path.is_file():
            self.send_error(404)
            return
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle_action(self, query_string: str):
        params = urllib.parse.parse_qs(query_string)
        url      = params.get("url",      [""])[0]
        action   = params.get("type",     [""])[0]
        title    = params.get("title",    [""])[0]
        # De guid uit de Atom-feed. feedreader-learn.py matcht daarop vóór de URL,
        # zodat een 👎 op een podcastaflevering niet de hele show raakt (die feeds
        # geven bij elke aflevering dezelfde showpagina als link).
        identity = params.get("identity", [""])[0]

        if not url or action != "skip":
            self._respond_html(400, "<p>Ongeldige aanvraag.</p>")
            return

        ts = datetime.now(timezone.utc).isoformat()
        with SKIP_QUEUE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"url": url, "identity": identity,
                                "title": title, "timestamp": ts},
                               ensure_ascii=False) + "\n")
        self._respond_pixel(200)

    # ── Response helpers ──────────────────────────────────────────────────────

    def _respond_json(self, code: int, payload):
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        # Geen ACAO-header: inbox.html is same-origin (zelfde server en poort)
        self.end_headers()
        self.wfile.write(encoded)

    def _respond_pixel(self, code: int):
        """Retourneert een 1×1 transparante GIF — onload = succes, onerror = fout."""
        gif = (b'\x47\x49\x46\x38\x39\x61\x01\x00\x01\x00\x80\x00\x00'
               b'\xff\xff\xff\x00\x00\x00\x21\xf9\x04\x00\x00\x00\x00\x00'
               b'\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02\x44\x01\x00\x3b')
        self.send_response(code)
        self.send_header("Content-Type", "image/gif")
        self.send_header("Content-Length", str(len(gif)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(gif)

    def _respond_html(self, code: int, body: str):
        encoded = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format, *args):
        # Een geslaagde GET /action (200) viel voorheen door alle drie de
        # voorwaarden heen en werd dus nooit gelogd, terwijl een falende (4xx/5xx)
        # er wél in kwam. Het instrument waarmee je zou controleren of het
        # 👎-signaal leeft, was dus blind voor het geval dát het leeft — en dat
        # vertraagt de diagnose van een dode knop.
        if args and (
            str(args[0]).startswith("POST")
            or (len(args) > 1 and str(args[1]) >= "400")
            or "/action" in str(args[0])
            or (len(args) > 1 and str(args[1]) == "200" and any(f in str(args[0]) for f in self._FEED_FILES))
        ):
            super().log_message(format, *args)


if __name__ == "__main__":
    SERVE_DIR.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    print(f"feedreader-server: luistert op http://{BIND or '*'}:{PORT}")
    print(f"Skip-queue: {SKIP_QUEUE}")
    with http.server.ThreadingHTTPServer((BIND, PORT), FeedreaderHandler) as httpd:
        httpd.serve_forever()
