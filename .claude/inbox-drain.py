#!/usr/bin/env python3
"""
inbox-drain.py — verwerkt de wachtrij van de inbox-reviewpagina, als eigenaar van de bibliotheek
================================================================================================
`feedreader-server.py` hangt via de Funnel aan het publieke internet en raakt Zotero daarom niet
meer aan (ADR-A2). Hij schrijft alleen verzoeken in `go_queue.jsonl`; dit script voert ze uit.

Gestart door de LaunchAgent `nl.<jouwnaam>.inbox-drain` (WatchPaths op de wachtrij) en nogmaals
door de batch. De wachtrij is een vertrouwensgrens: uit een verzoek gelden alleen de handeling
en de sleutel. Titel, type en url komen uit Zotero zelf, en er gebeurt niets met een sleutel die
niet in `_inbox` staat.

Gebruik:
    inbox-drain.py               verwerk de wachtrij en schrijf de itemlijst
    inbox-drain.py --droog       valideer en meld wat er zou gebeuren; alleen verversen is echt
    inbox-drain.py --vrijgeven   voer de door de rem vastgehouden No-go's alsnog uit
    inbox-drain.py --weggooien   gooi de vastgehouden No-go's weg

Stdout: alleen een JSON-statusobject (privacy-grens). Details gaan naar stderr.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_ROOT = SCRIPT_DIR.parent
VAULT_DIR  = VAULT_ROOT / "vault"
CACHE_DIR  = VAULT_DIR / ".cache"
PYTHON     = Path("/Users/pietstam/.local/share/uv/tools/zotero-mcp-server/bin/python3")

# INBOX_QUEUE: eigen wachtrij voor een testinstantie.
QUEUE     = Path(os.environ.get("INBOX_QUEUE") or SCRIPT_DIR / "go_queue.jsonl")
HELD      = QUEUE.with_name(QUEUE.stem + ".held.jsonl")
REMOVALS  = SCRIPT_DIR / "inbox-removals.jsonl"
JOBS      = CACHE_DIR / "inbox-jobs.json"
ITEMS     = CACHE_DIR / "inbox-items.json"
LOCK      = Path("/tmp/inbox-drain.lock")
TRANSCRIPT_CACHE_DIR = SCRIPT_DIR / "transcript_cache"

OPS            = ("go", "nogo", "summarize", "refresh")
MAX_REGELS     = 200      # de server is publiek: een volgeschreven wachtrij mag geen uren werk geven
REM_AANTAL     = 25       # No-go's ...
REM_VENSTER    = 600      # ... per zoveel seconden, gemeten op het eigen herstellogboek
JOB_BEWAARTIJD = 7 * 86400

_KEY_RE     = re.compile(r'^[A-Z0-9]{8}$')
_YOUTUBE_RE = re.compile(r'(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})')

sys.path.insert(0, str(SCRIPT_DIR))
from feedreader_identity import podcast_cache_ids  # noqa: E402


def _log(msg: str) -> None:
    print(f"[inbox-drain] {msg}", file=sys.stderr)


def _nu() -> float:
    return time.time()


# ── Wachtrij ──────────────────────────────────────────────────────────────────

def leeg_wachtrij(pad: Path) -> list[str]:
    """Leest de wachtrij en leegt hem binnen één exclusieve lock (zoals drain_skip_queue)."""
    if not pad.exists():
        return []
    with pad.open("r+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            regels = f.read().splitlines()
            f.seek(0)
            f.truncate()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return regels


def valideer(regels: list[str]) -> tuple[list[tuple[str, str]], int]:
    """Maakt van ruwe wachtrijregels een ontdubbelde lijst `(op, key)`.

    Alleen `op` en `key` tellen; elk ander veld wordt genegeerd. Geeft ook het aantal
    afgewezen regels terug (stukke JSON, onbekende handeling, ongeldige sleutel, boven het plafond).
    """
    verzoeken, gezien, afgewezen = [], set(), 0
    for regel in regels:
        if len(verzoeken) >= MAX_REGELS:
            afgewezen += 1
            continue
        try:
            data = json.loads(regel)
            op, key = data.get("op"), data.get("key", "")
        except (json.JSONDecodeError, AttributeError):
            afgewezen += 1
            continue
        if op == "refresh":
            key = ""
        elif op not in OPS or not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            afgewezen += 1
            continue
        if (op, key) not in gezien:
            gezien.add((op, key))
            verzoeken.append((op, key))
    return verzoeken, afgewezen


# ── Herstellogboek en rem ─────────────────────────────────────────────────────

def log_verwijdering(key: str, op: str, pad: Path | None = None) -> None:
    with (pad or REMOVALS).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"key": key, "op": op, "ts": _nu()}) + "\n")


def recente_nogos(pad: Path | None = None, nu: float | None = None) -> int:
    """Aantal No-go-verwijderingen in het remvenster, op de eigen klok van dit script.

    Verwijderingen na een Go tellen niet mee: een bulk-Go zou de rem anders laten aanslaan.
    """
    nu = _nu() if nu is None else nu
    try:
        regels = (pad or REMOVALS).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return 0
    n = 0
    for regel in regels:
        try:
            r = json.loads(regel)
        except json.JSONDecodeError:
            continue
        if r.get("op") == "nogo" and nu - r.get("ts", 0) <= REM_VENSTER:
            n += 1
    return n


# ── Transcript-gate (verhuisd uit feedreader-server.py) ───────────────────────

def _is_youtube(url: str) -> bool:
    return bool(url) and bool(_YOUTUBE_RE.search(url))


def _heeft_gecachete_audio(url: str) -> bool:
    """True als de feedreader voor déze URL een aflevering met directe audio-URL kent.

    Zotero's itemType is de keuze van de Connector, niet van de bron: een omny.fm-aflevering
    kwam binnen als `webpage` en glipte langs de transcript-gate (22 aug 2026). Een gecachete
    `audio_url` is bewijs dat er audio is; een paper-met-URL krijgt zo'n entry nooit.
    """
    if not url:
        return False
    for episode_id in podcast_cache_ids(url):
        try:
            inhoud = json.loads((TRANSCRIPT_CACHE_DIR / f"{episode_id}.json")
                                .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if inhoud.get("audio_url"):
            return True
    return False


def _samenvat_type(zotero_type: str) -> str:
    """Zelfde afbeelding als `mapType()` in inbox.html."""
    t = (zotero_type or "").lower()
    if "video" in t or "youtube" in t:
        return "youtube"
    if "podcast" in t or "audio" in t:
        return "podcast"
    return "paper"


# ── Zotero en subprocessen ────────────────────────────────────────────────────

def _zotero_env(mode: str) -> dict:
    """De lokale API (:23119) is read-only → schrijven via `web`, lezen via `auto`."""
    env = {k: v for k, v in os.environ.items() if k != "ZOTERO_LOCAL"}
    env["ZOTERO_ACCESS"] = mode
    if mode in ("auto", "local"):
        env["ZOTERO_LOCAL"] = "true"
    return env


def _draai(script: str, *args: str, mode: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run([str(PYTHON), str(SCRIPT_DIR / script), *args],
                          capture_output=True, text=True, timeout=timeout,
                          cwd=str(VAULT_DIR), env=_zotero_env(mode))


def haal_inbox() -> dict[str, dict]:
    """De huidige `_inbox`, als `{key: metadata}`. Werpt RuntimeError als Zotero niet antwoordt."""
    r = _draai("zotero-inbox.py", "--json", mode="auto", timeout=90)
    if r.returncode != 0:
        raise RuntimeError(f"zotero-inbox.py faalde (exit {r.returncode})")
    return {it["key"]: it for it in json.loads(r.stdout or "[]")}


def _zotero_antwoordt() -> bool:
    try:
        urllib.request.urlopen("http://localhost:23119/api/users/0/collections?limit=1",
                               timeout=3).close()
        return True
    except Exception:
        return False


def _start_zotero() -> bool:
    """Start Zotero (op de achtergrond) en wacht tot de lokale API antwoordt, hooguit 60 s.

    Alleen aangeroepen als er een geldig verzoek ligt: de pagina moet ook werken als Zotero
    dicht staat, bijvoorbeeld vanaf de iPad.
    """
    if _zotero_antwoordt():
        return True
    _log("Zotero niet actief — wordt gestart")
    subprocess.Popen(["/usr/bin/open", "-ga", "Zotero"])
    einde = time.monotonic() + 60
    while time.monotonic() < einde:
        time.sleep(2)
        if _zotero_antwoordt():
            return True
    return False


def _schrijf_atomair(pad: Path, data) -> None:
    pad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pad.with_name(pad.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o644)   # de server (_feedreader) moet kunnen lezen
    tmp.replace(pad)


def _push(titel: str, bericht: str) -> None:
    """HA-push. Geen titels of sleutels in het bericht: het verlaat de machine."""
    env = dict(os.environ)
    env_file = Path.home() / "bin" / ".researchvault-env"
    if env_file.exists():
        for regel in env_file.read_text().splitlines():
            naam, _, waarde = regel.strip().removeprefix("export ").partition("=")
            if naam in ("HA_URL", "HA_TOKEN", "HA_NOTIFY_TARGET"):
                env.setdefault(naam, waarde.strip().strip('"').strip("'"))
    if not all(env.get(k) for k in ("HA_URL", "HA_TOKEN", "HA_NOTIFY_TARGET")):
        _log("push overgeslagen: HA-gegevens ontbreken")
        return
    req = urllib.request.Request(
        f"{env['HA_URL']}/api/services/notify/{env['HA_NOTIFY_TARGET']}",
        data=json.dumps({"title": titel, "message": bericht}).encode(),
        headers={"Authorization": f"Bearer {env['HA_TOKEN']}", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as exc:   # een mislukte melding mag de verwerking niet stoppen
        _log(f"push mislukt: {type(exc).__name__}")


# ── Verwerker ─────────────────────────────────────────────────────────────────

class Verwerker:
    """Voert verzoeken uit en houdt de jobstatus bij.

    `draai`, `inbox`, `ingest`, `push` en `start_zotero` zijn injecteerbaar, zodat de tests
    zonder Zotero draaien.
    """

    def __init__(self, droog=False, draai=_draai, inbox=haal_inbox, ingest=None, push=_push,
                 start_zotero=_start_zotero,
                 jobs_pad=None, items_pad=None, removals_pad=None, held_pad=None):
        self.droog, self.draai, self.haal_inbox, self.push = droog, draai, inbox, push
        self.start_zotero = start_zotero
        self.ingest = ingest or self._ingest
        self.jobs_pad     = jobs_pad or JOBS
        self.items_pad    = items_pad or ITEMS
        self.removals_pad = removals_pad or REMOVALS
        self.held_pad     = held_pad or HELD
        self.staat = self._lees_staat()

    # -- status -----------------------------------------------------------------

    def _lees_staat(self) -> dict:
        try:
            staat = json.loads(self.jobs_pad.read_text(encoding="utf-8"))
            jobs = {k: v for k, v in staat.get("jobs", {}).items()
                    if _nu() - v.get("updated", 0) <= JOB_BEWAARTIJD}
            return {"jobs": jobs, "paused": staat.get("paused")}
        except (OSError, ValueError, AttributeError):
            return {"jobs": {}, "paused": None}

    def _zet(self, job_key: str, status: str, **velden) -> None:
        self.staat["jobs"][job_key] = {"status": status, "path": None, "error": None,
                                       "updated": _nu(), **velden}
        _schrijf_atomair(self.jobs_pad, self.staat)

    def _inbox(self, starten: bool) -> dict[str, dict]:
        """De `_inbox`; start Zotero als dat mag en het niet antwoordt."""
        try:
            return self.haal_inbox()
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError):
            if not (starten and self.start_zotero()):
                raise
            return self.haal_inbox()

    # -- handelingen ------------------------------------------------------------

    @staticmethod
    def _ingest(bundle_path: str) -> dict:
        import wiki_backend
        return wiki_backend.run("ingest", VAULT_DIR, file=str(VAULT_ROOT / bundle_path))

    def _verwijder(self, key: str, op: str) -> str | None:
        """Haalt een item uit `_inbox`. Geeft een foutmelding terug, of None bij succes."""
        try:
            rm = self.draai("zotero-remove-from-inbox.py", "--", key, mode="web", timeout=30)
        except subprocess.TimeoutExpired:
            return "timeout bij verwijderen"
        if rm.returncode != 0:
            _log(f"verwijderen faalde voor {key}: {rm.stderr.strip()[-300:]}")
            return "verwijderen uit _inbox mislukt; zie het log van inbox-drain"
        log_verwijdering(key, op, self.removals_pad)
        return None

    def nogo(self, key: str) -> None:
        fout = self._verwijder(key, "nogo")
        self._zet(f"nogo_{key}", "error" if fout else "done", error=fout)

    def samenvatten(self, key: str, meta: dict) -> None:
        job = f"sum_{key}"
        self._zet(job, "running")
        cmd = ["--item-key", key, "--type", _samenvat_type(meta.get("type", ""))]
        for vlag, veld in (("--title", "title"), ("--authors", "author"),
                           ("--year", "year"), ("--abstract", "abstract")):
            if meta.get(veld):
                cmd += [vlag, str(meta[veld])]
        try:
            r = self.draai("summarize_item.py", *cmd, mode="auto", timeout=300)
            data = json.loads(r.stdout.strip() or "{}")
        except subprocess.TimeoutExpired:
            return self._zet(job, "error", error="timeout na 300s")
        except json.JSONDecodeError:
            data = {}
        if r.returncode == 0 and data.get("status") == "ok":
            return self._zet(job, "done", path=data.get("path"))
        _log(f"samenvatten faalde voor {key} (exit {r.returncode})\nstderr:\n{r.stderr}")
        self._zet(job, "error", error=data.get("message") or "samenvatten mislukt; zie het log")

    def go(self, key: str, meta: dict) -> None:
        """Transcript aanhaken (alleen AV) → bundle → ingest → uit `_inbox`.

        Faalt een stap, dan blijft het item in `_inbox`: zichtbaar en herverwerkbaar. stderr van
        de subprocessen kan brontekst dragen en gaat daarom naar het log, nooit in de jobstatus.
        """
        self._zet(key, "running")
        # De server eiste een titel in het verzoek; die eis verhuisde mee naar waar de titel bekend is.
        if not (meta.get("title") or "").strip():
            return self._zet(key, "error",
                             error="geen titel in Zotero — vul de titel aan en geef opnieuw Go")
        url = (meta.get("url") or "").strip()
        av = (meta.get("type") in ("videoRecording", "podcast")
              or _is_youtube(url) or _heeft_gecachete_audio(url))
        if av and not url:
            return self._zet(key, "error", error="AV-item zonder URL — transcript niet mogelijk")
        try:
            if av:
                tr = self.draai("attach-transcript.py", "--item-key", key, "--url", url,
                                mode="web", timeout=1800)
                tr_data = json.loads(tr.stdout.strip() or "{}")
                if tr.returncode != 0 or tr_data.get("status") != "ok":
                    _log(f"attach-transcript faalde voor {key} (exit {tr.returncode})\n"
                         f"stderr:\n{tr.stderr}")
                    return self._zet(key, "error", error=f"attach-transcript faalde "
                                     f"(exit {tr.returncode}); zie het log van inbox-drain")
            # AV: bouwen via web, zodat de zojuist aangemaakte transcript-bijlage zichtbaar is.
            r = self.draai("build-zotero-bundle.py", "--item-key", key,
                           mode="web" if av else "auto", timeout=300)
            data = json.loads(r.stdout.strip() or "{}")
        except subprocess.TimeoutExpired as exc:
            return self._zet(key, "error", error=f"timeout na {int(exc.timeout)}s")
        except json.JSONDecodeError:
            return self._zet(key, "error", error="onleesbaar antwoord van een verwerkstap; zie het log")

        if r.returncode != 0 or data.get("status") != "ok":
            if data.get("status") == "leeg":
                fout = (f"Lege bundle ({data.get('woorden', '?')} woorden) — "
                        f"{data.get('hint') or 'geen bruikbare tekst'}")
                # Een lege bundle in raw/ is niet van een echte te onderscheiden: opruimen.
                if data.get("path"):
                    (VAULT_ROOT / data["path"]).unlink(missing_ok=True)
            else:
                fout = data.get("message") or "onbekende fout"
            _log(f"bundle-bouw faalde voor {key} (exit {r.returncode}) — "
                 f"status={data.get('status')!r}\nstderr:\n{r.stderr}")
            return self._zet(key, "error", error=fout)

        pad = data.get("path")
        ingest = self.ingest(pad) if pad else {"status": "skipped"}
        if ingest["status"] == "error":
            return self._zet(key, "error", path=pad, error=ingest["error"])
        if ingest["status"] == "unsupported":
            # De backend kent geen ingest-subprocess: er wacht nog een handmatige stap, dus het
            # item blijft in `_inbox`.
            return self._zet(key, "unsupported", path=pad,
                             reason=ingest.get("reason", ""), hint=ingest.get("hint", ""))
        # Een mislukte verwijdering zet een geslaagde Go niet terug naar `error`.
        fout = self._verwijder(key, "go")
        self._zet(key, "done", path=pad, **({"removal_error": fout} if fout else {}))

    # -- rondes -----------------------------------------------------------------

    def _houd_vast(self, keys: list[str]) -> None:
        with self.held_pad.open("a", encoding="utf-8") as f:
            for key in keys:
                f.write(json.dumps({"op": "nogo", "key": key}) + "\n")
        eerste_keer = not self.staat.get("paused")
        self.staat["paused"] = {
            "sinds": datetime.now(timezone.utc).isoformat(),
            "reden": f"meer dan {REM_AANTAL} No-go's in {REM_VENSTER // 60} minuten",
            "vastgehouden": len(self.held_pad.read_text(encoding="utf-8").splitlines()),
        }
        for key in keys:
            self._zet(f"nogo_{key}", "pending", error="wachtrij gepauzeerd")
        if eerste_keer:
            self.push("⚠️ Inbox: No-go's gepauzeerd",
                      f"Meer dan {REM_AANTAL} No-go's in {REM_VENSTER // 60} minuten. Vrijgeven of "
                      f"weggooien: inbox-drain.py --vrijgeven / --weggooien.")

    def verwerk(self, verzoeken: list[tuple[str, str]], rem: bool = True) -> dict:
        """Eén ronde. Volgorde: No-go (snel), samenvatten (daar wacht iemand op), Go (minuten)."""
        telling = {"go": 0, "nogo": 0, "summarize": 0, "niet_in_inbox": 0, "vastgehouden": 0}
        acties = [v for v in verzoeken if v[0] != "refresh"]
        if not acties:
            return telling
        try:
            inbox = self._inbox(starten=True)
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            _log(f"Zotero niet bereikbaar: {exc}")
            for op, key in acties:
                self._zet(self._job_key(op, key), "error", error="Zotero niet bereikbaar")
            return telling

        rang = {"nogo": 0, "summarize": 1, "go": 2}
        vast: list[str] = []
        for op, key in sorted(acties, key=lambda v: rang[v[0]]):
            job = self._job_key(op, key)
            if key not in inbox:
                telling["niet_in_inbox"] += 1
                self._zet(job, "error", error="item staat niet (meer) in _inbox")
                continue
            if self.droog:
                self._zet(job, "done", droog=True)
            elif op == "nogo":
                if rem and (self.staat.get("paused")
                            or recente_nogos(self.removals_pad) >= REM_AANTAL):
                    vast.append(key)
                    continue
                self.nogo(key)
            elif op == "summarize":
                self.samenvatten(key, inbox[key])
            else:
                self.go(key, inbox[key])
            telling[op] += 1
        if vast:
            self._houd_vast(vast)
            telling["vastgehouden"] = len(vast)
        return telling

    @staticmethod
    def _job_key(op: str, key: str) -> str:
        return {"go": key, "summarize": f"sum_{key}", "nogo": f"nogo_{key}"}[op]

    def schrijf_itemlijst(self, starten: bool = False) -> bool:
        """Schrijft `inbox-items.json`. Bij een storing blijft de vorige lijst staan.

        `starten`: Zotero mag gestart worden. Alleen waar als er een verzoek lag; de naveegregel
        in de batch opent Zotero niet voor een lege wachtrij.
        """
        try:
            items = list(self._inbox(starten).values())
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            _log(f"itemlijst niet ververst: {exc}")
            return False
        _schrijf_atomair(self.items_pad, {
            "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "items": items,
        })
        return True

    def geef_vrij(self, uitvoeren: bool) -> int:
        """Vastgehouden No-go's alsnog uitvoeren (zonder rem) of weggooien."""
        regels = leeg_wachtrij(self.held_pad)
        verzoeken, _ = valideer(regels)
        self.staat["paused"] = None
        if uitvoeren:
            self.verwerk(verzoeken, rem=False)
        else:
            for _, key in verzoeken:
                self.staat["jobs"].pop(f"nogo_{key}", None)
        _schrijf_atomair(self.jobs_pad, self.staat)
        return len(verzoeken)


# ── Slot en hoofdprogramma ────────────────────────────────────────────────────

def neem_slot(pad: Path | None = None) -> bool:
    """mkdir-slot met pid. Een slot van een proces dat niet meer bestaat wordt overgenomen."""
    pad = pad or LOCK
    for _ in range(2):
        try:
            pad.mkdir()
            (pad / "pid").write_text(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                os.kill(int((pad / "pid").read_text()), 0)
                return False
            except (OSError, ValueError):
                (pad / "pid").unlink(missing_ok=True)
                try:
                    pad.rmdir()
                except OSError:
                    return False
    return False


def geef_slot_vrij(pad: Path | None = None) -> None:
    pad = pad or LOCK
    (pad / "pid").unlink(missing_ok=True)
    try:
        pad.rmdir()
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Verwerk de wachtrij van de inbox-reviewpagina")
    groep = parser.add_mutually_exclusive_group()
    groep.add_argument("--droog", action="store_true",
                       help="alleen valideren en melden; verversen is wel echt")
    groep.add_argument("--vrijgeven", action="store_true", help="vastgehouden No-go's uitvoeren")
    groep.add_argument("--weggooien", action="store_true", help="vastgehouden No-go's weggooien")
    args = parser.parse_args()

    if not neem_slot():
        print(json.dumps({"status": "bezig"}))
        return 0
    try:
        v = Verwerker(droog=args.droog)
        if args.vrijgeven or args.weggooien:
            n = v.geef_vrij(uitvoeren=args.vrijgeven)
            v.schrijf_itemlijst(starten=args.vrijgeven)
            print(json.dumps({"status": "ok", "vrijgegeven" if args.vrijgeven else "weggegooid": n}))
            return 0

        totaal = {"afgewezen": 0}
        er_lag_iets = False
        # Tijdens een lange Go komen er regels bij; doorgaan tot de wachtrij leeg is.
        for _ in range(20):
            regels = leeg_wachtrij(QUEUE)
            if not regels:
                break
            verzoeken, afgewezen = valideer(regels)
            er_lag_iets = er_lag_iets or bool(verzoeken)
            totaal["afgewezen"] += afgewezen
            for naam, n in v.verwerk(verzoeken).items():
                totaal[naam] = totaal.get(naam, 0) + n
        lijst = v.schrijf_itemlijst(starten=er_lag_iets)
        print(json.dumps({"status": "ok", "itemlijst": lijst, **totaal}))
        return 0
    finally:
        geef_slot_vrij()


if __name__ == "__main__":
    sys.exit(main())
