#!/usr/bin/env python3
"""Conductor for the intake chain: runs the steps in order, one log line per step.

    pipeline.py intake   update-db -> score snapshot -> inbox queue -> enrich -> score feeds
    pipeline.py learn    the learning loop, and once a week the missed-items list
                         (run it after your feed reader has fetched)
    pipeline.py check    report what is missing on this machine; reads only, changes nothing

Add --dry-run to intake or learn to print the commands without running them.

A failing step is a warning, never a stop. Exit code: 3 when feed scoring returned 3
(score log missing or empty, the feeds are frozen), otherwise 0. Standard library only.
The log lines are Dutch on purpose: existing log checks match on them.
"""

import os
import shlex
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import feedreader_embed
import paden

CODE = Path(__file__).resolve().parent
AFGEKAPT = 143   # same code a SIGTERM gives in a shell, so the log reads as before
DROOG = False    # --dry-run: print each command, start nothing


def log(tekst: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {tekst}", flush=True)


def stap(opdracht: list, limiet: float | None = None) -> int:
    """Run one step; its output goes straight to ours. Returns the exit code."""
    if DROOG:
        print("  would run: " + shlex.join(str(o) for o in opdracht), flush=True)
        return 0
    try:
        return subprocess.run([str(o) for o in opdracht], timeout=limiet).returncode
    except subprocess.TimeoutExpired:
        return AFGEKAPT
    except OSError as fout:
        print(f"pipeline: {fout}", file=sys.stderr, flush=True)
        return 127


def schone_omgeving() -> dict:
    """The environment for update-db: no variable can switch provider or address.

    The address is set, not just removed: zotero-mcp fills gaps from its own config and from
    Claude Desktop's, and leaves alone what is already set.
    """
    omgeving = {k: v for k, v in os.environ.items()
                if not k.startswith(("OLLAMA_", "OPENAI_", "GEMINI_", "GOOGLE_", "ZOTERO_EMBEDDING"))}
    hier = "localhost,127.0.0.1,::1"
    return {**omgeving, "OLLAMA_BASE_URL": feedreader_embed.OLLAMA_BASE_URL, "NO_PROXY": hier, "no_proxy": hier}


def update_db(opdracht: list | None = None, uit=None) -> tuple[int, str]:
    """Run zotero update-db, pass its output through and keep a copy for the check.

    Bytes, not text: the progress bar uses carriage returns, and text mode would turn
    each of them into a new line in the log.
    """
    eigen = opdracht is None
    opdracht = opdracht or [paden.PYTHON, "-m", "zotero_mcp.cli", "update-db", "--fulltext"]
    if DROOG:
        return stap(opdracht), ""
    if eigen:   # update-db sends the library's text to the embedder: only to Ollama on this machine
        try:
            feedreader_embed.eis_model_hier(feedreader_embed.lees_model_uit_config())
        except feedreader_embed.EmbedderConfigFout as fout:
            print(f"pipeline: update-db geweigerd: {fout}", file=sys.stderr, flush=True)
            return 126, ""
    uit = uit or sys.stdout.buffer
    stukken = []
    try:
        proces = subprocess.Popen([str(o) for o in opdracht], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  env=schone_omgeving())
    except OSError as fout:
        print(f"pipeline: {fout}", file=sys.stderr, flush=True)
        return 127, ""
    for stuk in iter(lambda: proces.stdout.read1(65536), b""):
        uit.write(stuk)
        uit.flush()
        stukken.append(stuk)
    return proces.wait(), b"".join(stukken).decode("utf-8", errors="replace")


def oordeel_update_db(rc: int, uitvoer: str) -> str | None:
    """update-db exits 0 while its summary reports errors; three outcomes besides 'fine'."""
    if rc != 0:
        return f"WAARSCHUWING: zotero update-db gefaald (exit {rc}), wordt overgeslagen"
    regels = uitvoer.splitlines()
    if not any(r.startswith("Database update completed:") for r in regels):
        return "WAARSCHUWING: guard vindt de update-db-samenvatting niet — patroon verouderd, uitkomst ONBEKEND"
    fouten = next((r for r in regels if r.startswith("- Errors:")), "")
    if fouten[len("- Errors: "):][:1] in tuple("123456789"):
        return (f"WAARSCHUWING: zotero update-db meldt {fouten} terwijl exit 0 was — "
                "items niet ge-embed; de eerstvolgende run herkanst ze")
    return None


def intake() -> int:
    py = paden.PYTHON

    log("--- 1/6: zotero update-db ---")
    melding = oordeel_update_db(*update_db())
    if melding and not DROOG:   # a dry run has no summary to judge
        log(melding)
    log("--- zotero update-db klaar ---")

    rc = stap([py, CODE / "index-score.py", "--snapshot", paden.VAULT / ".cache" / "inbox-scores.json"], 300)
    if rc:
        log(f"WAARSCHUWING: index-score snapshot gefaald (exit {rc}) -- de inbox-pagina meldt dit zelf")

    # Ruimer dan de grens per bron in wiki-backend.toml: deze grens stopt hard en laat een lopende backend achter.
    rc = stap([py, CODE / "inbox-drain.py"], 7200)
    if rc:
        log(f"WAARSCHUWING: inbox-drain gefaald (exit {rc}) -- wachtrij en itemlijst niet bijgewerkt")

    log("--- 2/6: enrich-inbox ---")
    rc = stap([py, CODE / "enrich-inbox.py"], 600)
    if rc:
        log(f"WAARSCHUWING: enrich-inbox afgekapt/gefaald (exit {rc}), wordt overgeslagen")
    log("--- enrich-inbox klaar ---")

    log("--- 3/6: feedreader-score ---")
    score = stap([py, CODE / "feedreader-score.py"], 600)
    if score:
        log(f"WAARSCHUWING: feedreader-score afgekapt/gefaald (exit {score}), wordt overgeslagen")
    log("--- feedreader-score klaar ---")
    return 3 if score == 3 else 0


def learn() -> int:
    log("--- 6/6: feedreader-learn ---")
    rc = stap([paden.PYTHON, CODE / "feedreader-learn.py"])
    if rc:
        log(f"WAARSCHUWING: feedreader-learn gefaald (exit {rc}), wordt overgeslagen")
    log("--- feedreader-learn klaar ---")
    if rc == 0:   # het vangnet leest de labels en de leesstatus die de leerloop net schreef
        rc = stap([paden.PYTHON, CODE / "selectie-gemist.py"], 300)
        if rc:
            log(f"WAARSCHUWING: selectie-gemist gefaald (exit {rc}), wordt de volgende keer opnieuw geprobeerd")
    return 0


def check() -> int:
    """Say what is missing for the chain, and nothing else. Exit 1 when a required part is missing."""
    py = paden.PYTHON
    ontbreekt = []   # (required, text)

    if not py.exists():
        ontbreekt.append((True, f"Python of zotero-mcp not found at {py} "
                                "(install: uv tool install zotero-mcp-server, or set ZOTERO_PYTHON)"))
    for pakket, vereist, waarvoor in (("feedparser", True, "fetching feeds"),
                                      ("chromadb", True, "reading the search index"),
                                      ("numpy", True, "scoring"),
                                      ("youtube_transcript_api", False, "YouTube transcripts"),
                                      ("trafilatura", False, "clean text from web snapshots")):
        if py.exists() and stap_stil([py, "-c", f"import {pakket}"]):
            ontbreekt.append((vereist, f"package {pakket} is not installed in that Python ({waarvoor})"))
    if not paden.FEEDS_FILE.exists():
        ontbreekt.append((True, f"no feed list at {paden.FEEDS_FILE} "
                                "(copy feedreader-list.example.txt there and add your own feeds)"))
    try:
        feedreader_embed.lees_model_uit_config()
    except feedreader_embed.EmbedderConfigFout as fout:
        ontbreekt.append((True, f"zotero-mcp has no Ollama embedding model configured: {fout}"))
    try:
        urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2).close()
    except OSError:
        ontbreekt.append((False, "Ollama does not answer on http://localhost:11434 (start it before a run)"))
    for naam, waarvoor in (("RESEARCHVAULT_CONTACT", "without it Unpaywall is skipped"),
                           ("RESEARCHVAULT_NOTIFY", "without it alerts only go to the log"),
                           ("RESEARCHVAULT_EZPROXY", "without it no library-access link is added"),
                           ("FRESHRSS_URL", "without it the learning loop uses the Zotero signal only")):
        if not paden.instelling(naam):
            ontbreekt.append((False, f"{naam} is not set ({waarvoor})"))

    for vereist, tekst in ontbreekt:
        print(("MISSING   " if vereist else "optional  ") + tekst)
    aantal = sum(v for v, _ in ontbreekt)
    print(f"{aantal} required part(s) missing." if aantal else "All required parts are present.")
    return 1 if aantal else 0


def stap_stil(opdracht: list) -> int:
    """Exit code of a command, its output discarded; 127 when it cannot start."""
    try:
        return subprocess.run([str(o) for o in opdracht], capture_output=True, timeout=60).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 127


def main(argv: list) -> int:
    global DROOG
    opdrachten = {"intake": intake, "learn": learn, "check": check}
    droog = argv[2:] == ["--dry-run"]
    if len(argv) < 2 or argv[1] not in opdrachten or (argv[2:] and not droog) or (droog and argv[1] == "check"):
        print("usage: pipeline.py {intake|learn} [--dry-run] | pipeline.py check", file=sys.stderr)
        return 2
    DROOG = droog
    return opdrachten[argv[1]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
