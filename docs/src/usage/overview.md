# Using the workflow

This section describes how to use the research workflow day to day, assuming everything has been installed (see the Installation and Extensions sections).

> **The chain runs without Claude Code.** `bin/pipeline.py` runs the steps and the review page at `/inbox` takes your Go and No-go; the [RUNBOOK](https://github.com/pjastam/ResearchVault/blob/main/RUNBOOK.md) describes that route. The pages in this section that mention Claude Code describe an optional layer that drives the same scripts from a terminal session.

The workflow has three phases. Phase 3 is handled by tooling; phases 1 and 2 involve you.

| Phase | What happens | Your role |
|---|---|---|
| **1 — Cast wide** | Items flow into Zotero `_inbox` from three sources | Forward items from the feedreader or share directly from iOS |
| **2 — Filter** | The review page (or, optionally, Claude Code) presents each `_inbox` item with a relevance score; you decide | Go / No-go per item |
| **3 — Process** | On Go, `build-zotero-bundle.py` writes a canonical bundle to `raw/` | None — happens automatically once you approve the item in Phase 2 |

Turning bundles into a wiki is handled by whichever backend is configured for the vault — see [Choosing a backend](../backends/choosing.md).

In Phase 3 nothing is generated: the bundle is assembled from what Zotero holds. When Claude Code is used, it only invokes the local tools and reports status. Whether the content that reaches your backend stays local depends on which backend is configured — see the [privacy overview](../reference/privacy.md) for exactly what leaves the machine under each one.

---

## Three sources into Zotero `_inbox` (Phase 1)

All items that enter the workflow pass through Zotero `_inbox` first. They arrive from three distinct sources:

| Source | What it is | Filtering before `_inbox` | Phase 2 treatment |
|---|---|---|---|
| **1. Feedreader** | Aggregated RSS/YouTube/podcast feeds scored daily by `feedreader-score.py`; you browse them in your feed reader and save interesting items | Partly autonomous (scoring algorithm), partly manual (your click) | Standard Go/No-go |
| **2. iOS share sheet** | Items you share directly from YouTube, Overcast, Safari, or NetNewsWire | Done by you — you consumed or deliberately selected the item | Lighter: you already pre-filtered |
| **3. Desktop / email / notes** | Manual additions from any other source | None — comparable to source 1 | Standard Go/No-go |

**Key distinction:** items from source 2 arrive after you have already read, watched, or listened to them (or deliberately chosen them in NetNewsWire). The Phase 2 Go/No-go step is therefore lighter for these items. Items from sources 1 and 3 still need a full Phase 2 review.

**One nuance for source 2:** if you open an item from the feeds and then share it to Zotero via iOS — without having read it fully — it still needs proper reading before a Go in Phase 2. The share action is not always a signal that the content has been consumed.

---

## Current state: calibration mode

The feedreader is in **calibration mode** until its scoring threshold is stable. During this phase:

- The feedreader runs automatically but does **not** yet route items to Zotero `_inbox` on its own.
- You browse the feeds and give feedback signals: add interesting items to Zotero for positive signals, press 👎 on irrelevant items for explicit negative signals.
- `feedreader-learn.py` processes these signals each time `pipeline.py learn` runs.
- Once **≥30 positive signals** have accumulated, `feedreader-learn.py` will recommend an initial threshold.

---

## Future state: autonomous mode

Once the threshold is set, the feedreader will route items above the threshold **automatically to Zotero `_inbox`** without any action from you. The filtered feeds stay available as a transparency window and as an ongoing calibration channel — occasional browsing and saving items to Zotero continues to refine the threshold over time.

See [Roadmap](roadmap.md) for the remaining steps.
