#!/usr/bin/env python3
"""
wiki_backend.py — dispatcher naar de geconfigureerde wiki-backend.

ResearchVault levert canonieke bundles in raw/; wat daarna gebeurt is een vervangbare
backend (olw, claude-obsidian, none). Deze module leest wiki-backend.toml per vault,
controleert de guardrail en draait het subprocess.

Library-first: elke functie geeft een dict terug en roept NOOIT sys.exit(). Drie
aanroepers importeren deze module in-process (promote-to-raw.py, inbox-drain.py en
migrate-wiki-backend.py). Een aanroeper kan een langlopend proces met een
`except Exception`-worker zijn — SystemExit erft daar niet van en zou de thread doden.

Privacy: geen subprocess-inhoud in enige returnwaarde. Alleen returncode + logbestandsnaam.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path

CONFIG_NAME = "wiki-backend.toml"
MARKER_NAME = ".confidential"
LOG_DIR_NAME = ".wiki-backend"

# Sleutels die op elke vault verplicht zijn, ongeacht backend.
REQUIRED_BACKEND_KEYS = ("locality", "invocation")
# Extra verplicht zodra de vault vertrouwelijk is.
REQUIRED_CONFIDENTIAL_KEYS = ("state_dir", "force_args")

VERBS = ("ingest", "compile", "approve", "reject", "capture")

# Een bundel met deze tag in zijn kop gaat nooit naar de backend (ingest wordt overgeslagen).
VERTROUWELIJK_TAG = "vertrouwelijk"

# Seconden tussen het nette stopsignaal en de harde stop bij een timeout.
STOP_WAIT = 10


def _err(msg: str, **extra) -> dict:
    return {"status": "error", "error": msg, **extra}


def normalize_vault(vault) -> Path:
    """Eén padrepresentatie voor configlookup, markercheck en de {vault}-placeholder.
    Zonder deze regel kan de guardrail pad A controleren terwijl het subprocess op
    pad B draait."""
    return Path(vault).expanduser().resolve()


def load(vault) -> dict:
    """Leest en valideert wiki-backend.toml. Geen guardrail, geen subprocess."""
    vpath = normalize_vault(vault)
    cfg_path = vpath / CONFIG_NAME
    if not cfg_path.is_file():
        return _err(
            f"{CONFIG_NAME} ontbreekt in {vpath}. Repareer met: "
            f"python3 bin/migrate-wiki-backend.py {vpath} --apply"
        )
    try:
        doc = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _err(f"{CONFIG_NAME} onleesbaar: {exc}")

    if "confidential" not in doc:
        return _err(f"'confidential' ontbreekt in {cfg_path} — verplicht, geen default")
    confidential = bool(doc["confidential"])

    marker = (vpath / MARKER_NAME).exists()
    if confidential != marker:
        return _err(
            f"config zegt confidential={confidential} maar {MARKER_NAME} is "
            f"{'aanwezig' if marker else 'afwezig'} in {vpath} — beide bronnen moeten "
            f"het eens zijn"
        )

    name = doc.get("backend")
    backends = doc.get("backends", {})
    if name not in backends:
        available = ", ".join(sorted(backends)) or "geen"
        return _err(f"onbekende backend '{name}'; beschikbaar: {available}")
    cfg = dict(backends[name])

    for key in REQUIRED_BACKEND_KEYS:
        if not cfg.get(key):
            return _err(f"'{key}' ontbreekt in [backends.{name}] — verplicht, geen default")

    has_verbs = any(cfg.get(v) for v in VERBS)
    if confidential and has_verbs:
        for key in REQUIRED_CONFIDENTIAL_KEYS:
            if not cfg.get(key):
                return _err(
                    f"'{key}' ontbreekt in [backends.{name}] terwijl deze vault "
                    f"vertrouwelijk is — verplicht"
                )

    return {
        "status": "ok",
        "vault": str(vpath),
        "confidential": confidential,
        "backend": name,
        "cfg": cfg,
    }


_OPTIONAL_RE = re.compile(r"\[([^\[\]]*)\]")
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _resolve_timeout(cfg: dict, verb: str):
    """Per-verb override wint van de fallback. Ontbreken beide → None (fout)."""
    value = cfg.get(f"timeout_{verb}", cfg.get("timeout"))
    return int(value) if value is not None else None


def _strip_optional_segments(template: str, values: dict) -> str:
    """Een segment tussen blokhaken vervalt volledig wanneer een placeholder erbinnen
    geen (niet-lege) waarde heeft. Nodig omdat een aanroeper --feedback alleen
    meestuurt als de gebruiker een reden invulde."""
    def repl(m: re.Match) -> str:
        segment = m.group(1)
        for key in _PLACEHOLDER_RE.findall(segment):
            if not values.get(key):
                return ""
        return segment
    return _OPTIONAL_RE.sub(repl, template)


def check_guardrail(loaded: dict) -> dict:
    """Weigert hard op een vertrouwelijke vault. Geen fallback.

    Locality wordt niet geverifieerd maar afgedwongen: olw ondersteunt zelf
    --provider groq|openai|azure en leest drie configlagen, dus `locality = "local"`
    is een verklaring, geen feit. force_args (in render() toegevoegd) zet de provider
    via de CLI zodat geen configlaag hem nog kan overrulen.
    """
    if not loaded["confidential"]:
        return {"status": "ok"}
    cfg, name, vpath = loaded["cfg"], loaded["backend"], loaded["vault"]

    if cfg["locality"] != "local":
        return _err(
            f"backend '{name}' heeft locality='{cfg['locality']}' en mag niet draaien op "
            f"de vertrouwelijke vault {vpath}"
        )
    if cfg["invocation"] != "cli":
        return _err(
            f"backend '{name}' heeft invocation='{cfg['invocation']}' en mag niet draaien "
            f"op de vertrouwelijke vault {vpath} — de guardrail kan een sessie-stap niet zien"
        )
    return {"status": "ok"}


def render(verb: str, vault, **args) -> dict:
    """Leest config en bepaalt capability (verbcheck, template). Controleert daarna de
    guardrail — een vertrouwelijke vault mag alleen naar een lokale cli-backend.
    Resolved timeout per verb. Vult placeholders in template in, voegt op een vertrouwelijke
    vault force_args toe en rendert naar argv-lijst. Voert niets uit."""
    loaded = load(vault)
    if loaded["status"] != "ok":
        return loaded
    cfg, vpath = loaded["cfg"], loaded["vault"]

    if verb not in cfg:
        return {"status": "skipped",
                "reason": f"backend '{loaded['backend']}' heeft geen {verb}"}
    template = cfg[verb]
    if not template:
        return {"status": "unsupported",
                "reason": f"backend '{loaded['backend']}' ondersteunt {verb} niet",
                "hint": cfg.get("session_hint", "")}

    guard = check_guardrail(loaded)
    if guard["status"] != "ok":
        return guard

    timeout = _resolve_timeout(cfg, verb)
    if timeout is None:
        return _err(f"geen timeout voor verb '{verb}' — zet timeout of timeout_{verb}")

    fail_pattern = cfg.get("fail_pattern", "")
    try:
        re.compile(fail_pattern)
    except (re.error, TypeError) as exc:
        return _err(f"fail_pattern in [backends.{loaded['backend']}] is ongeldig: {exc}")

    values = {
        "vault": vpath,
        "bin": str(Path(cfg["bin"]).expanduser()) if cfg.get("bin") else "",
        "root": str(Path(cfg["root"]).expanduser()) if cfg.get("root") else "",
        # Verouderd (sinds 14 aug 2026): de modelkeuze hoort in de backend-eigen
        # config, niet in het contract. Nieuwe vaults krijgen geen model-sleutel meer.
        # Blijft staan voor vaults die nog een {model}-placeholder dragen — zonder deze
        # regel zou hun ingest afbreken op een onvulbare placeholder.
        "model": cfg.get("model", ""),
    }
    for key in ("file", "draft", "feedback"):
        if args.get(key) is not None:
            values[key] = str(args[key])

    stripped = _strip_optional_segments(template, values)
    command: list[str] = []
    for token in shlex.split(stripped):
        names = _PLACEHOLDER_RE.findall(token)
        if not names:
            command.append(token)
            continue
        for name in names:
            if not values.get(name):
                return _err(f"placeholder '{{{name}}}' heeft geen waarde voor verb '{verb}'")
        command.append(_PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], token))

    if loaded["confidential"] and cfg.get("force_args"):
        command += shlex.split(cfg["force_args"])

    log_path = Path(vpath) / LOG_DIR_NAME / f"{verb}.log"
    return {"status": "ok", "command": command, "timeout": timeout, "log": str(log_path),
            "fail_pattern": fail_pattern}


def bundel_vertrouwelijk(pad) -> bool:
    """Draagt de kop van deze bundel de tag `vertrouwelijk`? Geen kop of geen `tags:`-regel
    telt als nee; een `tags:`-regel die geen JSON-lijst is geeft ValueError, een onleesbaar
    bestand OSError. De aanroeper weigert dan: onbekend is nooit goed."""
    with open(pad, encoding="utf-8") as fh:
        if fh.readline().strip() != "---":
            return False
        for regel in fh:
            if regel.strip() == "---":
                return False
            if regel.startswith("tags:"):
                tags = json.loads(regel[5:])
                if not isinstance(tags, list):
                    raise ValueError("tags is geen lijst")
                return any(str(t).strip().casefold() == VERTROUWELIJK_TAG for t in tags)
    return False


def run(verb: str, vault, **args) -> dict:
    """render() plus subprocess, logging en timeout."""
    plan = render(verb, vault, **args)
    if plan["status"] != "ok":
        return plan
    # Pas na render(): een backend zonder ingest leest de bundel niet en houdt zijn eigen status.
    if verb == "ingest" and args.get("file"):
        # Eén plek voor elke aanroeper (inbox-drain.py, promote-to-raw.py): een gemarkeerde
        # bundel blijft in raw/ staan maar bereikt de backend niet.
        try:
            if bundel_vertrouwelijk(args["file"]):
                return {"status": "skipped", "reason": "confidential"}
        except (OSError, ValueError) as exc:
            return _err(f"kop van de bundel niet leesbaar ({type(exc).__name__}); ingest geweigerd",
                        returncode=None)

    log_path = Path(plan["log"])
    # De backend kan in de vault schrijven, deze dispatcher ook daarbuiten: volg op de logplek nooit een koppeling.
    if log_path.parent.is_symlink():
        return _err(f"{LOG_DIR_NAME} is een symlink; geweigerd", returncode=None, log=str(log_path))
    try:
        log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # chmod mag alleen de eigenaar doen; een ander account kan via een ACL schrijven.
        if log_path.parent.stat().st_uid == os.getuid():
            os.chmod(log_path.parent, 0o700)
    except OSError as exc:
        return _err(f"kon logmap niet aanmaken: {exc}")

    try:
        # Append, geen truncate. Het logpad hangt aan het verb, niet aan de aanroeper,
        # dus meerdere ingest-aanroepers (promote-to-raw.py, inbox-drain.py)
        # delen ingest.log. Met "w" kapte de tweede run het log
        # van de eerste af en wees "zie ingest.log" naar andermans uitvoer. Een naam
        # per aanroeper zou het contract verbreden voor een diagnostisch probleem —
        # de dispatcher kent zijn aanroeper niet. De scheidingsregel hieronder is
        # dispatcher-eigen tekst (verb + tijdstempel), geen subprocess-uitvoer, en
        # houdt opeenvolgende runs uit elkaar. Flush vóór subprocess.run, anders
        # belandt de header ná de uitvoer die het kind naar dezelfde fd schrijft.
        with open(log_path, "a", encoding="utf-8",
                  opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW, 0o600)) as lf:
            if os.fstat(lf.fileno()).st_uid == os.getuid():
                os.chmod(log_path, 0o600)
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            lf.write(f"\n===== {verb} · {stamp} =====\n")
            lf.flush()
            start = lf.tell()
            with subprocess.Popen(plan["command"], stdout=lf, stderr=lf, cwd=plan_cwd(vault)) as proc:
                try:
                    proc.wait(plan["timeout"])
                except BaseException:
                    # Eerst netjes: de backend kan een omhulsel zijn dat zijn eigen kinderen
                    # moet opruimen. Een harde stop laat die kinderen doorlopen.
                    proc.terminate()
                    try:
                        proc.wait(STOP_WAIT)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise
    except subprocess.TimeoutExpired:
        return _err(f"{verb} timeout na {plan['timeout']}s, zie {log_path.name}",
                    returncode=None, log=str(log_path))
    except OSError as exc:
        # returncode is hier altijd aanwezig, ook al bestaat er geen exit-code: het
        # proces is nooit gestart. None is eerlijker dan de sleutel weglaten — een
        # aanroeper die res["returncode"] direct indexeert (geen .get()) mag hier niet
        # op een KeyError stuiten, juist op het pad waar de foutmelding het hardst nodig is.
        return _err(f"{verb} kon niet starten: {exc}", returncode=None, log=str(log_path))

    if proc.returncode != 0:
        # Log-inhoud NOOIT teruggeven — alleen de code en de bestandsnaam.
        return _err(f"{verb} faalde (exit {proc.returncode}), zie {log_path.name}",
                    returncode=proc.returncode, log=str(log_path))
    if plan["fail_pattern"]:
        # Een backend kan een mislukking alleen in zijn uitvoer melden en toch met 0 eindigen.
        with open(log_path, "rb") as lf:
            lf.seek(start)
            output = lf.read().decode("utf-8", errors="replace")
        if re.search(plan["fail_pattern"], output):
            return _err(f"{verb} meldde een mislukking, zie {log_path.name}",
                        returncode=0, log=str(log_path))
    return {"status": "ok", "returncode": 0, "log": str(log_path)}


def plan_cwd(vault) -> str:
    return str(normalize_vault(vault))


CONFIG_TEMPLATE = """\
# Wiki-backend contract voor deze vault. ResearchVault levert raw/; wat daarna
# gebeurt is een vervangbare backend. Zie ResearchVault/docs → "Wiki backends".
#
# Dit bestand beschrijft HOE de backend wordt aangeroepen, niet WAARMEE hij is
# afgesteld. De modelkeuze staat in de backend-eigen config (voor olw: wiki.toml).

confidential = {confidential}
backend      = "olw"

[backends.olw]
invocation = "cli"
locality   = "local"
bin        = "~/.local/bin/olw"
config     = "wiki.toml"          # backend-eigen config; niet van ResearchVault
state_dir  = ".olw"
drafts_dir = "wiki/.drafts"
timeout    = 1800
timeout_approve = 120
timeout_reject  = 120
{force_line}ingest  = "{{bin}} ingest {{file}} --vault {{vault}}"
compile = "{{bin}} compile --vault {{vault}}"
approve = "{{bin}} approve {{draft}} --vault {{vault}}"
reject  = "{{bin}} reject {{draft}} --vault {{vault}}[ --feedback {{feedback}}]"
"""

FORCE_LINE = ('force_args = "--provider ollama '
              '--provider-url http://localhost:11434"\n')


def write_config(vault, confidential: bool) -> dict:
    """Schrijft wiki-backend.toml en (bij confidential) de marker. Idempotent:
    bestaande bestanden blijven ongemoeid. Aangeroepen door migrate-wiki-backend.py;
    hier staat het configformaat, zodat één plek het kent."""
    vpath = normalize_vault(vault)
    created = []
    cfg = vpath / CONFIG_NAME
    if not cfg.exists():
        cfg.write_text(CONFIG_TEMPLATE.format(
            confidential="true" if confidential else "false",
            force_line=FORCE_LINE if confidential else "",
        ), encoding="utf-8")
        os.chmod(cfg, 0o600 if confidential else 0o644)
        created.append(str(cfg))
    marker = vpath / MARKER_NAME
    if confidential and not marker.exists():
        marker.write_text("", encoding="utf-8")
        os.chmod(marker, 0o600)
        created.append(str(marker))
    return {"status": "ok", "vault": str(vpath), "created": created}


def main() -> None:
    """Dun CLI-omhulsel: vertaalt status naar exit-code. De enige plek met sys.exit()."""
    ap = argparse.ArgumentParser(description="Dispatch naar de geconfigureerde wiki-backend.")
    ap.add_argument("verb", choices=VERBS + ("load",))
    ap.add_argument("vault")
    ap.add_argument("--file")
    ap.add_argument("--draft")
    ap.add_argument("--feedback")
    ap.add_argument("--render-only", action="store_true")
    a = ap.parse_args()

    if a.verb == "load":
        res = load(a.vault)
    else:
        kwargs = {k: v for k, v in
                  (("file", a.file), ("draft", a.draft), ("feedback", a.feedback))
                  if v is not None}
        res = (render if a.render_only else run)(a.verb, a.vault, **kwargs)

    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if res["status"] in ("ok", "skipped") else 1)


if __name__ == "__main__":
    main()
