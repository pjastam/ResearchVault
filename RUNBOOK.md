# RUNBOOK — running ResearchVault

How to run the intake chain, automate it, add the optional layers, and what to do when
something breaks. The [README](README.md) says what the project is. Installing
the individual tools (Zotero, Ollama, zotero-mcp) is covered by their own documentation.

- [Overview](#overview)
- [Requirements](#requirements)
- [Check your machine](#check-your-machine)
- [First run](#first-run)
- [Settings](#settings)
- [Running it automatically](#running-it-automatically)
- [Optional layers](#optional-layers)
- [Selection lists](#selection-lists)
- [Reading the learning loop](#reading-the-learning-loop)
- [When something goes wrong](#when-something-goes-wrong)
- [File reference](#file-reference)
- [Language of messages](#language-of-messages)

## Overview

ResearchVault is an intake chain around a Zotero library:

```
feeds ──▶ score against your library ──▶ three filtered feeds ──▶ you read
                                                                    │ save what matters
                                                                    ▼
raw/ bundle ◀── Go ◀── review page (Go / No-go) ◀── Zotero collection _inbox
```

Everything in the chain runs on your Mac. `bin/pipeline.py` runs the steps in order;
`bin/feedreader-server.py` serves the feeds and the review page; `bin/inbox-drain.py` carries
out your Go and No-go decisions. The chain ends at `vault/raw/`: one Markdown bundle per
approved item. What you build on top of the bundles is a separate, optional layer.

## Requirements

| Required | Why |
|---|---|
| A Mac with Apple Silicon | Embeddings and transcription run locally |
| [Zotero](https://www.zotero.org) 10, with a collection named `_inbox` in your personal library | The inbox the chain reads and empties. The name must occur exactly once |
| Zotero's local API enabled (Settings → Advanced → *Allow other applications on this computer to communicate with Zotero*) | All reads and writes go through `localhost:23119` |
| [zotero-mcp](https://pypi.org/project/zotero-mcp-server/) (`uv tool install zotero-mcp-server`), with **Ollama as its embedding backend** | Builds the search index of your library. The chain borrows its Python, so reader and writer of the index use the same `chromadb` |
| `zotero-mcp authorize-local` run once | Gives the chain a local write key, so Go and No-go can change `_inbox` without the Zotero web API |
| [Ollama](https://ollama.com) with the embedding model that zotero-mcp is configured for (e.g. `nomic-embed-text-v2-moe`) | Feed items must be embedded with the same model as the library |
| `feedparser` in the Python of zotero-mcp | Fetching feeds |

The library's text goes to the embedder, so the intake only starts `zotero update-db` when
zotero-mcp is configured for Ollama, its address (`embedding_config.base_url`, if set) is Ollama's
standard port on this machine and Ollama runs the model here. Otherwise the step is skipped with
`WAARSCHUWING: zotero update-db gefaald (exit 126)`; the reason is on stderr. Set
`"base_url": "http://localhost:11434"` in that block to pin the address for every other caller
of zotero-mcp as well.

Optional packages in the same Python: `youtube-transcript-api` (scores YouTube items on their
transcript instead of the title) and `trafilatura` (clean text from saved web pages).

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 -m pip install feedparser youtube-transcript-api trafilatura
```

The examples below use this shorthand:

```bash
PY=~/.local/share/uv/tools/zotero-mcp-server/bin/python3
```

## Check your machine

```bash
$PY bin/pipeline.py check
```

It reads only and changes nothing. Lines starting with `MISSING` must be fixed; lines starting
with `optional` name a layer you have not set up. The exit code is 1 while a required part is
missing.

## First run

The smallest route: no Claude Code, no FreshRSS, no Tailscale, no Home Assistant.

1. **Meet the requirements** above and clone this repository.
2. **Check:** `$PY bin/pipeline.py check` until it says `All required parts are present.`
3. **Feed list:** copy the example and replace its feeds with your own, one URL per line.
   ```bash
   cp feedreader-list.example.txt .claude/feedreader-list.txt
   ```
   Your list is ignored by git. A feed listed twice is fetched twice and its items lose their
   URL identity, so keep each feed on one line only.
4. **Fetch and score:**
   ```bash
   $PY bin/pipeline.py intake            # add --dry-run to see the commands first
   ```
   This updates the zotero-mcp index, scores the items in `_inbox`, carries out queued
   decisions, enriches new inbox items with metadata, and scores all feeds. It writes three
   Atom feeds to `~/.local/share/feedreader-serve/`. The first run embeds your whole library
   and can take a while.
5. **Read and decide.** Start the server for this Mac only:
   ```bash
   FEEDREADER_BIND=127.0.0.1 FEEDREADER_INBOX_LOKAAL=1 $PY bin/feedreader-server.py
   ```
   Subscribe your feed reader to `http://localhost:8765/filtered-webpage.xml`,
   `filtered-youtube.xml` and `filtered-podcast.xml`. Titles carry their score
   (`🟢 54 | Title…`). Save what you want to keep to the Zotero collection `_inbox` with the
   Zotero Connector or the Zotero app. Then open `http://localhost:8765/inbox` and give each
   item a **Go** or a **No-go**.
6. **Carry out the decisions:**
   ```bash
   $PY bin/inbox-drain.py
   ```
   A Go builds `vault/raw/{citekey}__{itemKey}.md` and removes the item from `_inbox`; a No-go
   only removes it. The next `intake` does the same, so this step is only needed when you do
   not want to wait.
7. **Learn:**
   ```bash
   $PY bin/pipeline.py learn
   ```
   The learning loop labels every scored item by what you did with it (saved to Zotero or not)
   and reports how well the score predicts that.

Two things to know before step 6:

- **`FEEDREADER_INBOX_LOKAAL=1` is for a server that only this Mac can reach.** The review page
  normally refuses requests from `localhost`, because a public tunnel (see
  [Tailscale](#tailscale-reaching-the-feeds-and-the-review-page-from-other-devices)) delivers
  outside traffic there. Never combine this setting with a public tunnel.
- **After a bundle is built, a Go hands it to the configured wiki backend.** The repository
  ships with `backend = "synto"` in `vault/wiki-backend.toml`. Without that tool installed, set
  the backend to `none` as described under
  [Without a wiki backend](#without-a-wiki-backend); the chain then stops at `raw/`.

*What has been run:* `check`, the test suite and `intake --dry-run` run on a fresh clone with an
empty home directory (`tests/eindtoets.sh`<!--verify: path=tests/eindtoets.sh-->). The server settings of step 5 and the two launchd
examples below are verified on the author's Mac. The complete route on a clean machine with an
empty Zotero library has not been run yet.

## Settings

Settings are read from the environment, and otherwise from a line `NAME=value` in
`~/bin/.researchvault-env`; set `RESEARCHVAULT_ENV` in the environment to keep that file
somewhere else. All are optional. `ZOTERO_PYTHON`, `FEEDREADER_PORT`, `FEEDREADER_BIND`,
`FEEDREADER_INBOX_NETTEN`, `FEEDREADER_INBOX_LOKAAL` and `ZOTERO_ACCESS` are read from the
environment only.

| Setting | Effect | Without it |
|---|---|---|
| `ZOTERO_PYTHON` | Path to the Python of zotero-mcp | The default `uv tool` location is used |
| `RESEARCHVAULT_CONTACT` | E-mail address sent to Crossref and Unpaywall as the polite-pool contact | Unpaywall is skipped; Crossref is called without it |
| `RESEARCHVAULT_NOTIFY` | A command that sends a notification; it receives a title and a message as two arguments | Alerts are written to the log |
| `RESEARCHVAULT_EZPROXY` | Prefix of your library's access service; a link `EZProxy: <prefix>https://doi.org/<doi>` is stored with paywalled papers | No link is added |
| `FRESHRSS_URL`, `FRESHRSS_USER`, `FRESHRSS_API_WACHTWOORD` | Address, user and API password of a FreshRSS server | The learning loop uses what you saved to Zotero and your 👎 signals only |
| `FEEDREADER_PUBLIC_URL` | Public HTTPS base of the server; used for the home link and self link of the feeds | The links are left out |
| `FEEDREADER_PORT`, `FEEDREADER_BIND` | Port (default 8765) and address the server listens on | All interfaces, port 8765 |
| `FEEDREADER_INBOX_NETTEN` | Networks that may open the review page, as address ranges separated by commas, for example `100.64.0.0/10` for a tailnet | The review page answers 404 for every address |
| `FEEDREADER_INBOX_LOKAAL=1` | Review page reachable via `localhost` | Review page answers 404 on `localhost` |
| `ZOTERO_ACCESS` | `local` (default), `auto` (start Zotero when it is not running) or `web` (Zotero web API; needs `ZOTERO_API_KEY`, `ZOTERO_LIBRARY_ID` and `ZOTERO_INBOX_KEY`, the key of your `_inbox` collection, in `.env` in the root of your clone; in the other two modes the collection is looked up by name) | `local` |

### Values in the code that reflect the author's feeds

A few choices are constants in the code, set for the feeds this project was built around
(health economics, Dutch and German-language sources). They work as examples; change them in
the file itself when your feeds differ.

| What | Where |
|---|---|
| Which feeds count as academic, and which are university repositories | `ACADEMIC_FEED_PATTERNS` and `PURE_FEED_PATTERNS` in `bin/feedreader-score.py` |
| Which sites belong to which region | `detect_region()` in `bin/feedreader-score.py` |
| Score thresholds for the labels and for starring | `THRESHOLD_GREEN`, `THRESHOLD_YELLOW` and `THRESHOLD_STAR` in `bin/feedreader_core.py` |
| Prior probability that an item is relevant | `PRIOR_RELEVANCE` in `bin/feedreader_core.py`; the star threshold was calibrated under this value, so recalibrate it when you change the prior |
| End of the morning window in which missing YouTube feeds count as known | `VENSTER_EINDE_UUR` in `bin/feedreader_core.py`, on the clock of the machine |

## Running it automatically

`pipeline.py` needs no wrapper: call it from launchd, cron or by hand. Two LaunchAgents are
enough. Replace `YOUR_USERNAME`, the path to your clone and `com.example` (use your own
reverse domain).

**The server** — `~/Library/LaunchAgents/com.example.researchvault-server.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.researchvault-server</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USERNAME/.local/share/uv/tools/zotero-mcp-server/bin/python3</string>
    <string>/Users/YOUR_USERNAME/path/to/ResearchVault/bin/feedreader-server.py</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>FEEDREADER_BIND</key>
    <string>127.0.0.1</string>
    <key>FEEDREADER_INBOX_LOKAAL</key>
    <string>1</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/Users/YOUR_USERNAME/Library/Logs/researchvault-server.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/YOUR_USERNAME/Library/Logs/researchvault-server.log</string>
</dict>
</plist>
```

**The chain** — `~/Library/LaunchAgents/com.example.researchvault-intake.plist`, here at 09:00
and 18:00:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.researchvault-intake</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>PY=/Users/YOUR_USERNAME/.local/share/uv/tools/zotero-mcp-server/bin/python3; cd /Users/YOUR_USERNAME/path/to/ResearchVault; "$PY" bin/pipeline.py intake; "$PY" bin/pipeline.py learn</string>
  </array>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>9</integer><key>Minute</key><integer>0</integer></dict>
    <dict><key>Hour</key><integer>18</integer><key>Minute</key><integer>0</integer></dict>
  </array>
  <key>StandardOutPath</key>
  <string>/Users/YOUR_USERNAME/Library/Logs/researchvault-intake.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/YOUR_USERNAME/Library/Logs/researchvault-intake.log</string>
</dict>
</plist>
```

Load each one with:

```bash
plutil -lint ~/Library/LaunchAgents/com.example.researchvault-intake.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.researchvault-intake.plist
```

Notes:

- A LaunchAgent runs only while you are logged in. A scheduled time missed while the Mac slept
  runs once on wake; missed while it was off, it is skipped.
- Zotero must be running for the steps that write to `_inbox`. Set `ZOTERO_ACCESS=auto` in the
  agent's `EnvironmentVariables` to let the chain start it.
- With FreshRSS, run `learn` only after FreshRSS has fetched the new feeds (see below);
  otherwise the stars it wants to set stay queued until the next round.
- A wrapper script is only needed for extras of your own machine (backups, notifications
  through a home server, shutting down afterwards). The author uses one; it is not part of this
  repository.
- The author runs the server as a system daemon under a separate service account instead of as
  a LaunchAgent, because that server is reachable from the internet. The LaunchAgent form above
  is the simpler setup for a server that listens on `127.0.0.1` only.

## Optional layers

### FreshRSS: sync, stars and read state

Without FreshRSS your feed reader subscribes to the three feeds directly, and the learning loop
has two signals: what you saved to Zotero, and 👎 (see "Reading the learning loop"). You miss three things: read and
starred state shared between devices, stars and "read but not saved" as learning signals, and
automatic starring of items that score at or above `THRESHOLD_STAR`.

With FreshRSS, the chain talks to it through three settings (`FRESHRSS_URL`, `FRESHRSS_USER`,
`FRESHRSS_API_WACHTWOORD`); FreshRSS subscribes to the three feeds and your feed reader
connects to FreshRSS.

**Tested setup: FreshRSS as a Home Assistant add-on.** FreshRSS runs on a Home Assistant
device that is always on, so feed readers can sync while the Mac is off.

1. Install the [FreshRSS add-on](https://github.com/einschmidt/ha-addons) (Settings → Add-ons →
   Add-on Store) and complete the FreshRSS installation wizard on the port the add-on exposes.
2. In FreshRSS, allow API access (Settings → Authentication) and set an **API password**
   (Profile → API Management). That password, not the login password, goes in
   `FRESHRSS_API_WACHTWOORD`.
3. Add the three feeds in FreshRSS, using an address of the Mac that the Home Assistant device
   can reach. In the tested setup that is the Mac's Tailscale Funnel address (see below).
4. Set `FRESHRSS_URL` to the address of FreshRSS as seen from the Mac, followed by `/api`
   (the chain calls `<FRESHRSS_URL>/greader.php/…`).
5. In NetNewsWire: Settings → Accounts → **+** → FreshRSS, API URL
   `<FRESHRSS_URL>/greader.php` (the full path is required), with the user name and the API
   password.
6. Optional: FreshRSS fetches on its own schedule. To make it fetch right after a run, request
   `<address of FreshRSS>/i/?c=feed&a=actualize&id=<feed id>&user=<user>&token=<token>` for each of
   the three feeds between `intake` and `learn`. The token is the *authentication token* from
   the FreshRSS profile page, which is a different secret from the API password. This call
   belongs in your own wrapper script.

**Another always-on machine (a VPS, or Docker on the Mac) — described, not tested.** The chain
needs two things: `FRESHRSS_URL` reachable from the Mac, and the three feeds reachable from the
machine FreshRSS runs on. Follow the FreshRSS documentation for the installation itself. With
Docker on the same Mac, FreshRSS is only available while the Mac is awake.

**An external sync service** (Inoreader, Feedly) also works with the three feeds, but your
scored headlines then go to a third party, and the star and read signals are not available to
the learning loop.

### Tailscale: reaching the feeds and the review page from other devices

- **Inside your tailnet**, start the server without `FEEDREADER_BIND` and without
  `FEEDREADER_INBOX_LOKAAL`, and set `FEEDREADER_INBOX_NETTEN` to the address range of your
  tailnet (`100.64.0.0/10`, plus `fd7a:115c:a1e0::/48` for IPv6). The review page is then at
  `http://<tailnet name of the Mac>:8765/inbox` on any device in your tailnet. It answers 404
  on `localhost` and for every address outside the ranges you set, so other devices on your
  local network cannot reach it. Without `FEEDREADER_BIND` the server listens on all
  interfaces; the feeds stay readable for every address.
- **Tailscale Funnel** publishes the server on the public internet, which a FreshRSS server
  outside your tailnet needs. Set `FEEDREADER_PUBLIC_URL` to the Funnel
  address. Three things follow from "public":
  - Everything in `~/.local/share/feedreader-serve/` is readable by anyone who knows the URL,
    and the host name is not a secret (Funnel certificates appear in public Certificate
    Transparency logs). The review page and its API stay closed: Funnel traffic arrives from
    `localhost` and gets a 404.
  - The server never touches Zotero. It reads snapshots and writes requests to a queue;
    `inbox-drain.py` does the work as the owner of the library. From a request only the action
    and the item key are used, and nothing happens to a key that is not in `_inbox`. A choice
    on a [selection list](#selection-lists) names only a list and item ids; title and link come
    from the list file on your own machine.
  - Consider running the server under a separate account that can write the two queue files
    and nothing else.

### A wiki backend

The chain delivers bundles to `vault/raw/`. Turning them into a wiki is done by the backend
named in `vault/wiki-backend.toml`: that file says which command receives a bundle, and the
backend keeps its own configuration (for synto: `vault/synto.toml`, not in the repository). Since
December 2026 the author uses synto 0.8.0, the successor of olw (obsidian-llm-wiki). A Go only
ingests the bundle; articles are written on request, with `synto compile --concept "<concept>"`,
and approved with `synto review`. The olw block stays in the file as a way back.

#### Publications tagged as confidential

Give an item the tag `vertrouwelijk` in Zotero and a Go still builds its bundle in
`vault/raw/`, but the bundle is never handed to the wiki backend. The tag counts for the whole
publication: on the item itself, on a child note, on an attachment, or on an annotation of the
first PDF. The bundle builder then writes the tag into the header of the bundle and reports
`"vertrouwelijk": true`; the Go finishes with `"wiki": "skipped: tagged confidential"`. The same
check covers a promoted note whose tags contain `vertrouwelijk`. A bundle whose `tags:` line
cannot be read is refused instead of ingested.

Two limits. A bundle built before the item was tagged keeps its old header until it is
rebuilt, and what the backend already wrote from it stays in the wiki. And the check sits in
the dispatcher: running the backend's own ingest command by hand on such a bundle bypasses it.

To turn a tagged publication back into an ordinary source, remove the tag in Zotero (also
from its notes, attachments and annotations), then rebuild the bundle and hand it to the
backend through the dispatcher:

```
cd vault
ZOTERO_ACCESS=auto ZOTERO_LOCAL=true python3 ../bin/build-zotero-bundle.py --item-key <ITEMKEY>
python3 ../bin/wiki_backend.py ingest . --file ../<path from the first command>
```

The first command must report `"status": "ok"` without `"vertrouwelijk": true`; if the flag is
still there, the tag sits on a child item. The second reports `"skipped"` with reason
`confidential` as long as the header is still tagged, so running it too early does no harm.
The other direction has no command: tagging a publication after its Go leaves what the
backend already wrote in the wiki.

#### Without a wiki backend

Replace the backend in `vault/wiki-backend.toml` by:

```toml
confidential = false
backend      = "none"

[backends.none]
invocation = "cli"
locality   = "local"
```

A Go then builds the bundle, removes the item from `_inbox` and stops at `raw/`. Leave the
`ingest` line out altogether: an `ingest` line that is present but empty means "a manual step
is still waiting", and the item then stays in `_inbox`.

### Search across the whole library

`bin/zoeklaag.py`<!--verify: path=bin/zoeklaag.py--> answers a question from the full text of your Zotero library, attachments
without a parent item, approved wiki pages, approved topic pages in `vault/wiki/onderwerpen/` (if you have them) and
promoted notes. It needs `ollama pull bge-m3`, and
`ollama pull qwen3.5:9b` for the translation. It keeps its own index in `vault/.zoeklaag/`, apart from the one used for scoring.

```bash
/usr/bin/caffeinate -i "$PY" bin/zoeklaag.py bijwerken   # build or update; Zotero must be open
"$PY" bin/zoeklaag.py zoek                               # type a question
open vault/.zoeklaag/uitslag.html                        # the readable result
```

- After you type a question, a local model proposes the translation (Dutch to English or the
  reverse) on a line you can edit. Press Enter to search in both languages, or empty the line to
  search with your own question only. The two result lists are merged by rank, not by score,
  into 20 results per layer (`--aantal` changes that). Fixed translations of technical terms come
  from your own list: `cp vaktermen.example.toml .claude/vaktermen.toml`, then put in your terms.
  The first English term of each entry is the one used. Without a readable list the script stops
  as soon as it has to translate. A question from a file (`--vraag`) is not translated.
- Put a term between double quotes to see only passages that contain it literally:
  `wat betekent "NZa"?`. Whole words only; capitals count if the term has them. With several terms
  a passage must contain them all.
- Add `auteur:Jansen` or `auteur:"De Vries"` to search only library items by that author. Items
  without an author in Zotero, loose attachments, wiki pages, topic pages and notes are then left out.
- Sources that were found through a reference list appear in a separate, folded block of at most
  five (`bibliotheek-lijst` and `los-lijst` on the screen). The recognition is a rule of thumb: look there if you
  miss a source.
- An attachment without a parent item is left out if the same passage is already shown from the
  library.
- The search always returns the closest passages, also when your library has no answer. The page
  warns when the best library score is below 0.55 (`ZWAK`). A question within your field but
  without an answer can still score higher.
- The screen shows counts, item keys and scores only. Titles and text stay in
  `vault/.zoeklaag/`; each question overwrites the result page.
- The first build takes hours (about 100 seconds per 1,000 passages on an M4). An interrupted
  build continues where it stopped.
- Searching is refused while an update is running.
- A changed title or abstract is picked up only by a full rebuild: delete `vault/.zoeklaag/` and
  run `bijwerken` again.
- Scans without a text layer and most loose Word files are not searchable.
- zotero-mcp can read a PDF in the wrong order, for example across two columns. For such a file you can use
  Zotero's own text: put its attachment key in `vault/.zoeklaag/leesvolgorde.json` as `{"ATTACHKEY": "zotero"}` and
  run `zoeklaag.py omzetten` (`--limiet N` for a trial). Any other value leaves the file as it is. The choice is kept by
  later updates; remove the key and run `omzetten` again to undo it. Zotero's text has no page numbers, and tables
  become loose words. After an update of zotero-mcp, run `tests/test_zoeklaag.py` with its Python: it checks the internals this relies on.
- `zoeklaag.py lever --vragen FILE --uit FILE` writes passages for a writing script instead of the result page: per question the
  translation and the best passages per layer, each with its item key, authors, year, DOI, journal,
  volume, issue, pages and web address. All but the authors come from Zotero itself.
  Publications tagged `vertrouwelijk` are always left out. It refuses when no item carries that tag.
  With `--sleutels FILE`, a JSON list of keys delivered earlier (`ABCD1234`, or `wiki:p1a2b3c4` for a page), the output also
  lists under `geweigerd` the keys that may no longer be used: tagged since, a duplicate of a tagged item, deleted or unknown.
- `gestopt: instellingen wijken af` means that `config.json` in that folder was changed. The script
  refuses, because zotero-mcp could otherwise open and wipe the index used for scoring.

### Claude Code

Claude Code can drive the same chain in a terminal session through the skill in
`.claude/skills/`. `./setup.sh` writes its permission settings and, if the backend is olw, the olw
configuration. It is
a convenience, not a requirement: nothing in the chain needs it. Source text never goes into
the session; the scripts return status objects only.

### Transcripts and back catalogues

`bin/attach-transcript.py` (YouTube and podcast transcripts, with whisper.cpp for audio) and
`bin/backfill-scout.py` (scores the history of one source) describe their options in
`--help` and in the docstring at the top of each file.

## Selection lists

The button **Selection lists** on the review page shows items that are not in Zotero yet, one
block per source. Nothing enters Zotero without your click.

| Block | Written by | When |
|---|---|---|
| The history of one source | `bin/backfill-scout.py` | When you run it; a second run tops up the same block |
| "Missed, but scored high" | `bin/selectie-gemist.py`, part of `pipeline.py learn` | Once a week |

- **What you see.** At most 25 items per block, highest score first; the rest follows after your
  click. The ten highest green items are ticked in advance. Items scored on their title only are
  at the bottom and never ticked in advance. Below them are up to five random items with a low
  score, so that you can see what the score leaves out.
- **What the button does.** Ticked items go to `_inbox` in Zotero and follow the normal review
  from there. An item that is already in Zotero gets no second copy. Everything else in view is
  recorded as "shown, not chosen" and does not come back; it does not count as a rejection.
  Without a click nothing changes.
- **My field / Broad** is an optional label per item. It is only stored with your choice.
- **Missed** means: green, not in Zotero, not rejected, not read, and never shown on a list. An
  ordinary article counts as missed after 14 days, an article from an academic publisher after
  90 days. Each week the block is topped up to 25 items, highest score first; what does not make
  it drops out after 30 days (365 for academic articles). An automatic star does not count as
  something you did.
  `$PY bin/selectie-gemist.py --tel` counts without writing anything.
- **When Zotero cannot be reached**, nothing is recorded and the block stays, with an error. An
  item that Zotero refuses stays on the list too; the reason is in the log of `inbox-drain.py`.

Lists are in `.claude/selecties/`, your choices in `.claude/selectie_keuzes.jsonl`. Keep the
second file: without it, everything you have already judged is shown again.

## Reading the learning loop

`pipeline.py learn` labels each line in `.claude/score_log.jsonl`:

| Signal | Needs | Counts as |
|---|---|---|
| 👎: a line in `.claude/skip_queue.jsonl` | your own way to add that line, see below | negative; overrides every other signal |
| URL or title found in your Zotero library | — | positive |
| Starred by you in the feed reader | FreshRSS | positive (stars the chain set itself do not count) |
| Read, but not in Zotero after a day | FreshRSS | negative |
| No action after three days | FreshRSS | negative, but weak: "not seen" and "not interesting" look the same |

**Rejecting an item (👎).** The feeds carry no button: FreshRSS strips scripts and click handlers
from articles. Instead, `pipeline.py learn` reads `.claude/skip_queue.jsonl`, one JSON object per
line, and empties it: `{"url": "https://…"}`. How the line gets there is up to you, for example a
share-sheet shortcut that sends the address to a machine that is always on, and a small script
that appends it before `learn` runs. Take an exclusive lock (`flock`) on the file while you
append. An address that belongs to several items, such as a podcast whose episodes all link to
the same page, is reported and not applied; add `"identity"` (the `<id>` of the feed item) to
reject one episode.

Once there are enough positives it prints an evidence table for `THRESHOLD_STAR`, the only
threshold with consequences: per candidate threshold the number of starred items, how many of
those ended up in Zotero, how many you rejected, precision, coverage and lift over the base
rate. A threshold drops out when you rejected more items above it than you saved. It recommends
a value only when the evidence carries one. The thresholds live in `bin/feedreader_core.py`.

Two rules when you test or change the chain:

- **Never test on the score log itself.** Use a copy or a separate folder. The log is the whole
  de-duplication: a run that finds it empty or moved serves old items as new. Marking items as
  read in bulk in the feed reader is not a harmless clean-up either: after a day each one counts
  as a rejection, and a label cannot be undone.
- **A time rule may filter the message, never steer the fetching.** A threshold such as "skip
  these feeds before nine" builds an assumption about someone else's schedule into the code. When
  that assumption quietly stops being true, the chain skips work without anyone noticing. Keep
  fetching and the chain corrects itself.

Each run writes only the items it has not shown before, at most the 300 highest-scoring per
feed. Items older than 30 days (365 for feeds from the academic publishers listed in
`ACADEMIC_FEED_PATTERNS` in `bin/feedreader_identity.py`) are left out.

## When something goes wrong

| What you see | Likely cause | What to do |
|---|---|---|
| `check` says `MISSING` | A required part is absent | Fix what the line names and run `check` again |
| `Zotero-collectie '_inbox' komt N keer voor …` and the run stops | The collection `_inbox` does not exist, or exists more than once, in your personal library | Create it, or rename the duplicate |
| `… feedreader-list.txt niet gevonden` and exit 1 | No feed list | Step 3 of the first run |
| One feed fails every run with `CERTIFICATE_VERIFY_FAILED` while `curl` fetches it | Python reads a certificate bundle that lacks a newer root | The scripts use the roots of `certifi` when that package is present (it comes with `zotero-mcp`); update `zotero-mcp` to get a newer `certifi` |
| `intake` ends with exit code 3 | The score log is missing or empty while feeds already exist; the run stopped so that old items are not served as new | Restore `.claude/score_log.jsonl` from a backup. Never move or empty that file: it is how the chain knows what it has shown you. A deliberate reset: `FEEDREADER_ALLOW_EMPTY_LOG=1` |
| `WAARSCHUWING: zotero update-db meldt - Errors: N` | N items were not embedded, usually because Ollama was not up yet | The next run retries them |
| `WAARSCHUWING: guard vindt de update-db-samenvatting niet` | The output format of zotero-mcp changed | The outcome of that step is unknown; check `zotero-mcp db-status` |
| A feed reports `MISLUKT na …` or `TIMEOUT na …` | The feed could not be fetched | Open the URL with `curl -sL -A "Mozilla/5.0" -o /dev/null -w "%{http_code}\n" <url>`: 404/410 gone, 403 blocks scripts, 301/302 moved |
| Several YouTube feeds give `HTTP Error 404` early in the morning | YouTube's feed endpoint refuses requests at some hours | Nothing; a later run fetches them. Before 09:00 on the Mac's clock the run counts them separately (`VENSTER_EINDE_UUR` in `bin/feedreader_core.py`; the hour fits Dutch time) |
| `/inbox` gives 404 | You open it via `localhost` without `FEEDREADER_INBOX_LOKAAL=1`, or from an address outside `FEEDREADER_INBOX_NETTEN` | Use the tailnet name and add your network to `FEEDREADER_INBOX_NETTEN`, or set `FEEDREADER_INBOX_LOKAAL=1` on a local-only server |
| The review page shows items without a score | The item arrived after the last `intake`, or the score snapshot is missing | Run `intake` |
| A Go ends in an error about an empty bundle | The item has no usable text: the PDF is not in Zotero's full-text index, the saved page is a cookie wall, or an audio/video item has no transcript yet | Right-click the item in Zotero and choose Reindex Item, save the page again, or run `attach-transcript.py` first |
| No-go decisions are paused | 25 or more No-go removals within ten minutes; the brake protects `_inbox` against being emptied | In a terminal: `$PY bin/inbox-drain.py --vrijgeven` to carry them out, `--weggooien` to drop them |
| `enriched: 0` with HTTP errors in `errors` | The write path to Zotero is broken | Run `zotero-mcp authorize-local` again and make sure Zotero is running |
| The server does not answer | It is not running | `launchctl print gui/$(id -u)/com.example.researchvault-server`, and read its log |

Run the tests with:

```bash
PYTHONPATH=bin $PY -B -m unittest discover -s tests -p 'test_*.py'
```

## File reference

| Path | What |
|---|---|
| `bin/pipeline.py`<!--verify: path=bin/pipeline.py--> | Runs the chain: `intake`, `learn`, `check`, `--dry-run` |
| `bin/feedreader-score.py`, `feedreader-learn.py` | Score feeds; the learning loop |
| `bin/feedreader-server.py`<!--verify: path=bin/feedreader-server.py-->, `bin/inbox.html` | Serves the feeds and the review page |
| `bin/inbox-drain.py`<!--verify: path=bin/inbox-drain.py--> | Carries out Go, No-go, summarise and refresh |
| `bin/index-score.py` | Scores the items in `_inbox` |
| `bin/selectielijst.py`<!--verify: path=bin/selectielijst.py--> | Reads and writes selection lists and choices |
| `bin/selectie-gemist.py`, `bin/zotero-toevoegen.py` | Weekly list of missed items; adds chosen items to `_inbox` |
| `bin/enrich-inbox.py` | Adds metadata and open-access PDFs to new inbox items |
| `bin/build-zotero-bundle.py` | Writes the bundle for one Zotero item |
| `bin/zoeklaag.py`<!--verify: path=bin/zoeklaag.py--> | Builds and searches the index of the whole library |
| `bin/paden.py`<!--verify: path=bin/paden.py--> | The one place where paths and settings are defined |
| `feedreader-list.example.txt` | Example feed list |
| `.claude/feedreader-list.txt` | Your feed list (not in git) |
| `vaktermen.example.toml` | Example list of technical terms with their translation |
| `.claude/vaktermen.toml` | Your list of technical terms (not in git) |
| `.claude/score_log.jsonl` | Everything the chain has scored, with its labels (not in git) |
| `.claude/go_queue.jsonl`, `skip_queue.jsonl`, `star_queue.txt` | Queues between the server, the scorer and the workers (not in git) |
| `.claude/selecties/`, `.claude/selectie_keuzes.jsonl` | Selection lists, and what you chose (not in git) |
| `.claude/transcript_cache/` | Cache of transcripts and show notes (not in git) |
| `vault/raw/` | The bundles: the output of the chain (not in git) |
| `vault/.zoeklaag/` | Index of the whole library, its log and the last result page (not in git; can be rebuilt) |
| `vault/wiki-backend.toml` | Which wiki backend receives the bundles |
| `~/.local/share/feedreader-serve/` | The three Atom feeds as served |
| `tests/` | Unit tests, and `eindtoets.sh`: the check that a fresh clone stands on its own |

The data files under `.claude/` and `vault/` are not in git, so they need a backup of their
own.

## Language of messages

`pipeline.py check`, `--dry-run` and the review page are in English. The other scripts and all
log lines are in Dutch, because existing log checks match on them. The table above quotes the
Dutch lines you are most likely to meet.
