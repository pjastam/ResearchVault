# Step 12: RSS integration + feedreader filtering

In the 3-phase model, feeds are pre-filtered before you see them: the feedreader
(`feedreader-score.py`) is part of phase 1. It scores every new feed item against your library,
so that your feed reader shows the items most likely to matter first. You browse that selection
and save interesting items to the Zotero collection `_inbox`. Only in phase 2 do you decide
what goes into the vault.

> **Running, scheduling and the optional layers are described in the
> [RUNBOOK](https://github.com/pjastam/ResearchVault/blob/main/RUNBOOK.md):** the first run,
> launchd examples, FreshRSS, Tailscale, the learning loop and what to do when something goes
> wrong. This page explains what the feedreader does.

## 12a. Feedreader — automatic relevance filtering

`feedreader-score.py` produces three scored Atom feeds from your subscriptions: web articles,
YouTube and podcasts. It uses the same ChromaDB preference profile as `index-score.py`: items
are scored by semantic similarity to your existing library, and items you annotated weigh more.

> **Requires the Ollama embedding backend.** Unlike `index-score.py`, which reads both sides
> from ChromaDB, this layer embeds *incoming feed items* at scoring time and must reproduce the
> library's vectors exactly. It therefore reads the model from `~/.config/zotero-mcp/config.json`
> and refuses to run against the bundled `default` backend rather than silently comparing 384
> dimensions with 768. Configure it as described in [zotero-mcp](../installation/zotero-mcp.md).

**Install dependencies:**

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 -m pip install feedparser youtube-transcript-api
```

`youtube-transcript-api` fetches transcripts for YouTube items in your feeds. A transcript
gives a better score than a title alone, and is cached in `.claude/transcript_cache/` so it is
fetched once per video.

**Configure your feeds** — copy `feedreader-list.example.txt` to `.claude/feedreader-list.txt`
and put one URL per line (`#` starts a comment):

```
https://example.org/journal/feed.xml
https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID
https://example.org/podcast/feed.xml
```

Your own list is ignored by git. Useful sources: journal feeds, PubMed searches
(`https://pubmed.ncbi.nlm.nih.gov/rss/search/?term=[searchterm]&format=abstract`), policy sites,
trade blogs, Substack (`[name].substack.com/feed`). List each feed once: a feed listed twice is
fetched twice and its items lose their URL identity.

**Run it** — `bin/pipeline.py intake` runs the whole intake chain, including this step; see the
RUNBOOK. To score the feeds alone:

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/feedreader-score.py
```

**The feeds** are written to `~/.local/share/feedreader-serve/` and served by
`bin/feedreader-server.py` on port 8765:

- `http://localhost:8765/filtered-webpage.xml`
- `http://localhost:8765/filtered-youtube.xml`
- `http://localhost:8765/filtered-podcast.xml`

Three separate feeds let you organise them into folders and apply a different reading flow per
type. Each feed holds at most the 300 highest-scoring items. Items older than 30 days (365 for
academic journal feeds) are left out. An item is shown once: the score log
(`.claude/score_log.jsonl`) records what has been served.

> **Serve directory:** the files are served from `~/.local/share/feedreader-serve/` and not
> from `~/Documents/`, because macOS privacy protection (TCC) keeps background jobs out of the
> Documents folder.

**Reading articles for videos and podcasts** — the server can generate a reading article for a
YouTube video at `/article/{video_id}` and for a podcast episode at
`/article/podcast/{episode_id}` (Introduction, Key points, Conclusion, in the language of the
source). It is generated locally through Ollama from the transcript or, for podcasts, from show
notes of at least 200 characters. The first visit takes 30–60 seconds; later visits are served
from `.claude/article_cache/`.

> **Privacy note:** scoring runs entirely locally. Feeds are fetched directly from their
> source; no feed content is sent to a cloud service.

## 12b. Reading the feeds in NetNewsWire

[NetNewsWire](https://netnewswire.com) is a free, open-source feed reader for macOS and iOS
(`brew install --cask netnewswire`). Rather than subscribing to your sources, you subscribe to
the three filtered feeds — directly, or through FreshRSS when you want read and starred state
shared between devices (see the RUNBOOK).

Titles are prefixed with score and label (`🟢 54 | Title…`). Within a feed, items are sorted by
score: the feedreader assigns a synthetic publication time within today's date (higher score =
later time), so higher-scoring items come first in **Newest First** order. The server always
answers feed requests with HTTP 200, never 304, so the reader refreshes on every poll.

**The 👎 button** — each item can carry a **👎 Overslaan** button at the bottom of the article.
It marks the item as skipped, the only unambiguous negative signal for the learning loop.

- It needs JavaScript: NetNewsWire → Settings → Article Content → **Enable JavaScript**.
- It needs `FEEDREADER_PUBLIC_URL`, an HTTPS address of the server. The feed reader receives
  the article over HTTPS, so a plain-HTTP request counts as mixed content and is blocked
  without a visible error. Without the setting the button is left out — better no button than
  one that is silently blocked.

The button sends a silent request to the server; the item's URL, feed guid and title are
written to `.claude/skip_queue.jsonl`, and the learning loop processes the queue on its next
run.

**Auto-starring** (with FreshRSS only) — items that score at or above `THRESHOLD_STAR` are
starred in FreshRSS. `feedreader-score.py` writes their URLs to `.claude/star_queue.txt`;
`feedreader-learn.py` stars them through the FreshRSS API. Stars the chain set itself do not
count as evidence in the learning loop.

> **Phase 1:** items in the filtered feeds have not been saved; they only exist in your feed
> reader. Only what is relevant gets saved to Zotero.

## 12c. From the feed reader to the vault

Open the article in a browser and click the Zotero Connector, or use the Zotero app's share
sheet on iOS: the item is saved with full metadata to the collection `_inbox`. For academic
articles this is the recommended route, because it gives you citation metadata and annotation.

From `_inbox` the item is ranked by `index-score.py` and waits for your Go or No-go
([phase 2](../usage/phase2-filter.md)). A Go builds a bundle in `raw/`
([phase 3](../usage/phase3-process.md)).

## 12d. Feedback signals

The learning loop (`feedreader-learn.py`, run by `pipeline.py learn`) labels every scored item
by what you did with it — saved to Zotero, starred, read without saving, skipped with 👎, or
ignored — and reports whether the evidence supports another `THRESHOLD_STAR`. The signals, what
each one needs and how to read the report are described in the RUNBOOK under *Reading the
learning loop* and in [phase 1](../usage/phase1-sources.md).
