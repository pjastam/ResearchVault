# ResearchVault

A local intake chain for a Zotero library. It collects RSS feeds, YouTube channels and
podcasts, ranks every new item against what is already in your library, and turns what you
approve into one clean Markdown bundle per source. Everything runs on your own Mac.

```
feeds ──▶ score against your library ──▶ three filtered feeds ──▶ you read
                                                                    │ save what matters
                                                                    ▼
raw/ bundle ◀── Go ◀── review page (Go / No-go) ◀── Zotero collection _inbox
```

Three phases, each with a clear owner:

| Phase | What happens | Who decides |
|---|---|---|
| **1 — Cast wide** | Feeds are fetched and scored by similarity to your library. Your feed reader shows them sorted by score. Whatever you save — from the feeds, a browser or the share sheet — lands in the Zotero collection `_inbox` | The score ranks; you pick |
| **2 — Filter** | A review page lists `_inbox`, ranked, with a Go and a No-go button per item | You |
| **3 — Process** | A Go writes a bundle to `vault/raw/`: metadata, abstract, your notes and annotations, and the full text, verbatim | Nobody; it is mechanical |

A learning loop compares the scores with what you actually kept, and tells you when the
evidence supports another threshold.

The chain ends at `raw/`. What you build on the bundles — a wiki, a search index, nothing — is
a separate layer; see [Optional layers](#optional-layers).

## What you need

| Required | Role |
|---|---|
| A Mac with Apple Silicon | Embeddings and transcription run locally |
| [Zotero](https://www.zotero.org) 10 | Your library, and the collection `_inbox` |
| [zotero-mcp](https://pypi.org/project/zotero-mcp-server/) | Builds the search index of your library; the chain borrows its Python |
| [Ollama](https://ollama.com) | Runs the embedding model |
| A feed reader, e.g. [NetNewsWire](https://netnewswire.com) | Shows the three filtered feeds |

`bin/pipeline.py check` tells you what is missing on your machine.

## Optional layers

| Layer | Adds | Without it |
|---|---|---|
| [FreshRSS](RUNBOOK.md#freshrss-sync-stars-and-read-state) | Read and starred state across devices; stars and "read but not saved" as learning signals; automatic starring | The feed reader reads the feeds directly; the learning loop uses what you saved to Zotero |
| [Tailscale](RUNBOOK.md#tailscale-reaching-the-feeds-and-the-review-page-from-other-devices) | The feeds and the review page on your other devices | Everything stays on `localhost` |
| [A wiki backend](https://pjastam.github.io/ResearchVault/backends/choosing.html) | Compiles the bundles into interlinked pages | You stop at `raw/` |
| [Claude Code](RUNBOOK.md#claude-code) | Drives the same chain from a terminal session | You use the review page |
| whisper.cpp, yt-dlp | Transcripts for podcasts and videos | Those items are scored on title and show notes |

FreshRSS on Home Assistant is the one setup that has been tested end to end; other hosts are
described but not tested.

## Quick start

```bash
PY=~/.local/share/uv/tools/zotero-mcp-server/bin/python3

$PY bin/pipeline.py check                                   # 1. what is missing?
cp feedreader-list.example.txt .claude/feedreader-list.txt  # 2. then put in your own feeds
$PY bin/pipeline.py intake                                  # 3. fetch and score
FEEDREADER_BIND=127.0.0.1 FEEDREADER_INBOX_LOKAAL=1 $PY bin/feedreader-server.py   # 4. serve
```

5. Subscribe your feed reader to `http://localhost:8765/filtered-webpage.xml`,
   `filtered-youtube.xml` and `filtered-podcast.xml`, and save what you want to keep to the
   Zotero collection `_inbox`.
6. Open `http://localhost:8765/inbox`, give each item a Go or a No-go, and run
   `$PY bin/inbox-drain.py`. Each Go is now a bundle in `vault/raw/`.
7. `$PY bin/pipeline.py learn` — the learning loop.

The **[RUNBOOK](RUNBOOK.md)** has the full version of these steps, the settings, launchd
examples, the optional layers and a table for when something goes wrong. Installing the
individual tools is covered in the [handbook](https://pjastam.github.io/ResearchVault/).

## What stays on your machine

- Your library, the bundles, the scores and the transcripts stay on your Mac. Embedding and
  transcription run locally.
- The chain makes these outside connections: it fetches the feeds you list, asks YouTube for
  transcripts, and looks up metadata at Crossref and open-access PDFs at Unpaywall (a DOI, plus
  your contact address if you set one).
- Changes to `_inbox` go through Zotero's local API, not through zotero.org, unless you choose
  `ZOTERO_ACCESS=web`.
- Optional layers change the picture: a public tunnel makes the three feeds readable by anyone
  with the URL, a cloud wiki backend receives bundle content, and Claude Code sends
  orchestration to its provider (never source text; the scripts return status objects only).

The [privacy overview](https://pjastam.github.io/ResearchVault/reference/privacy.html) lists
every connection and how to switch it off.

## Layout

```
ResearchVault/
├── README.md, RUNBOOK.md        what it is; how to run it
├── bin/                         the scripts (pipeline.py runs them in order)
├── tests/                       unit tests, and eindtoets.sh: does a fresh clone stand on its own?
├── feedreader-list.example.txt  example feed list
├── vault/
│   ├── raw/                     the bundles — the output of the chain (not in git)
│   ├── wiki/                    pages written by a wiki backend (not in git)
│   └── wiki-backend.toml        which backend receives the bundles
├── .claude/                     your feed list, score log, queues and caches (not in git),
│                                and the optional Claude Code skills
├── docs/                        source of the handbook
├── compartimenten/              scripts for confidential compartments; not part of the core
└── CLAUDE.md, setup.sh          for the optional Claude Code layer
```

## Language

`pipeline.py check`, `--dry-run` and the review page are in English. The other scripts and all
log lines are in Dutch; the RUNBOOK quotes the lines you are most likely to meet.

## License

MIT — feel free to adapt this workflow for your own research setup.
