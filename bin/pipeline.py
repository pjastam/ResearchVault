#!/usr/bin/env python3
"""Conductor for the intake chain: runs the steps in order, one log line per step.

    pipeline.py intake   update-db -> score snapshot -> inbox queue -> enrich -> score feeds
    pipeline.py learn    the learning loop (run it after your feed reader has fetched)

A failing step is a warning, never a stop. Exit code: 3 when feed scoring returned 3
(score log missing or empty, the feeds are frozen), otherwise 0. Standard library only.
The log lines are Dutch on purpose: existing log checks match on them.
"""

import subprocess
import sys
from datetime import datetime
from pathlib import Path

import paden

CODE = Path(__file__).resolve().parent
AFGEKAPT = 143   # same code a SIGTERM gives in a shell, so the log reads as before


def log(tekst: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {tekst}", flush=True)


def stap(opdracht: list, limiet: float | None = None) -> int:
    """Run one step; its output goes straight to ours. Returns the exit code."""
    try:
        return subprocess.run([str(o) for o in opdracht], timeout=limiet).returncode
    except subprocess.TimeoutExpired:
        return AFGEKAPT
    except OSError as fout:
        print(f"pipeline: {fout}", file=sys.stderr, flush=True)
        return 127


def update_db(opdracht: list | None = None, uit=None) -> tuple[int, str]:
    """Run zotero update-db, pass its output through and keep a copy for the check.

    Bytes, not text: the progress bar uses carriage returns, and text mode would turn
    each of them into a new line in the log.
    """
    opdracht = opdracht or [paden.PYTHON, "-m", "zotero_mcp.cli", "update-db", "--fulltext"]
    uit = uit or sys.stdout.buffer
    stukken = []
    try:
        proces = subprocess.Popen([str(o) for o in opdracht], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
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
    if melding:
        log(melding)
    log("--- zotero update-db klaar ---")

    rc = stap([py, CODE / "index-score.py", "--snapshot", paden.VAULT / ".cache" / "inbox-scores.json"], 300)
    if rc:
        log(f"WAARSCHUWING: index-score snapshot gefaald (exit {rc}) -- de inbox-pagina meldt dit zelf")

    rc = stap([py, CODE / "inbox-drain.py"], 900)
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
    return 0


def main(argv: list) -> int:
    opdrachten = {"intake": intake, "learn": learn}
    if len(argv) != 2 or argv[1] not in opdrachten:
        print("usage: pipeline.py {intake|learn}", file=sys.stderr)
        return 2
    return opdrachten[argv[1]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
