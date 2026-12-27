# CLAUDE.md — Werkwijze ResearchVault

> **Bevroren specificatie.** Pas dit bestand alleen aan na expliciete beslissing. Elke wijziging verandert het gedrag van alle toekomstige ingests en lint-runs.

## Gedragsregels voor Claude Code

- **Stel eerst vragen, neem niets aan.** Bij probleemanalyse en diagnose: stel gerichte vragen vóór je oorzaken of oplossingen formuleert. Werk iteratief: één hypothese tegelijk toetsen. Neem nooit situationele feiten aan (Ollama bereikbaar, Zotero draait, scriptpad klopt, config correct) zonder die eerst te verifiëren.
- **Plan eerst, voer pas uit na goedkeuring.** Presenteer bij elke voorgestelde wijziging (scripts, configuratie, bestanden) eerst het plan. Stel vragen als er keuzes te maken zijn. Voer pas iets door na expliciet akkoord.
- **Eén hypothese tegelijk.** Bij bugs of onverwacht gedrag: toets één oorzaak per stap. Maak niet meerdere wijzigingen tegelijk — dat maakt de oorzaak onherleidbaar.

Operationeel naslagdocument: **`RUNBOOK.md`** — raadpleeg dit bij vragen over de eerste run, de instellingen, automatisch draaien, de optionele lagen (FreshRSS, Tailscale, wiki-motor, Claude Code) en wat te doen als het misgaat.

## Sessie-startup

Verifieer bij elke sessie vóór de eerste actie of de services beschikbaar zijn:

```bash
# Zotero bereikbaar?
curl -s "http://localhost:23119/api/users/0/collections?limit=1" | head -c 80

# Ollama bereikbaar + het model uit `vault/synto.toml` aanwezig (wiki-motor; qwen3.5:9b voor fallback-scripts)?
curl -s http://localhost:11434/api/tags | python3 -c "import sys,json; m=[x['name'] for x in json.load(sys.stdin)['models']]; print('Ollama OK:', m)"
```

Als Zotero niet bereikbaar is: meld dit direct en vraag of de sessie zinvol is zonder Zotero-toegang.
Als Ollama niet bereikbaar is: meld dit en stel de sessie uit.

## Obsidian-conventies
- Alle bestanden zijn Markdown (.md)
- Gebruik [[dubbele haken]] voor interne links tussen notes
- Gebruik #tags voor thematische categorisatie
- Bestandsnamen: gebruik koppeltekens, geen spaties
  - `raw/`-bundles: `{citekey}__{itemKey}.md` (door `build-zotero-bundle.py`); `raw/notes/`: stabiele slug (door `promote-to-raw.py`)
  - `wiki/`-pagina's: naam = het concept/de bron, door de wiki-motor (synto) geschreven — niet handmatig opgeven

## Vault-structuur

| Map | Paginatype | Inhoud |
| --- | --- | --- |
| `raw/` | Canonieke bronlaag | Één bundle per Zotero-item (`{citekey}__{itemKey}.md`) — verbatim frontmatter, abstract, notities, PDF-annotaties, volledige tekst; geen LLM-bewerking. De invoer voor synto. |
| `raw/notes/` | Eigen denkwerk | Gepromote snapshots van rijpe authoring-notities (via `promote-to-raw.py`), gemarkeerd `source_type: personal` |
| `wiki/` | Door synto geschreven | Volledig door synto beheerd: conceptpagina's en `sources/` (per-bron). Vervangt het oude `literature/`. `synto review` = de menselijke gate; `wiki/.drafts/` = staging vóór goedkeuring. |
| `authoring/notes/` | Eigen denkwerk (bron) | Persoonlijke werknotities, bron voor `promote-to-raw.py`. `authoring/` is een echte map met per-item symlinks naar de plek waar je notities werkelijk staan (venster, gitignored); géén vault-native `notes/`-map. |
| `.cache/` | — | Ruwe/temp input die nog verwerkt moet worden |

## Bronlaag (`raw/`) en wiki-pagina's

`build-zotero-bundle.py` schrijft per Zotero-item een canonieke bundle naar `raw/` met deze YAML-frontmatter (verbatim, geen LLM-bewerking):
```yaml
---
citekey: auteur2024kernwoord
zotero_item_key: ITEMKEY
title: "Volledige titel van het werk"
creators: ["Achternaam, Voornaam", ...]
year: 'JJJJ'
doi: "10.xxxx/..."            # alleen als het item een DOI heeft
journal: "Naam tijdschrift of uitgever"
zotero_uri: "zotero://select/library/items/ITEMKEY"
tags: [thema1, thema2]
source_type: paper|web|youtube|podcast
exported_at: JJJJ-MM-DD
exporter_version: "1.0"
---
```
Daarna volgen verbatim: abstract, Zotero-notities, PDF-annotaties per pagina, en de volledige geëxtraheerde tekst. Gepromote eigen notities (`raw/notes/`) dragen `source_type: personal` + `origin_uri`.

**Let op:** schrijf tags zónder `#` in de frontmatter (bijv. `[beleid, zorg]`). Obsidian voegt de `#` automatisch toe in de UI. Een `#` binnen een YAML-array breekt de frontmatter-parse.

**Wiki-pagina's worden door synto geschreven** uit de `raw/`-bundles, op verzoek per begrip (`synto compile --concept "<begrip>"`), en verschijnen eerst als drafts in `wiki/.drafts/`; jij keurt ze goed via **`synto review`** (de menselijke gate). De structuur en cross-links van de concept-/bronpagina's zijn het domein van synto (aangestuurd via `vault/synto.toml`) — niet handmatig geschreven. Een begrip hernoem je alleen via synto, niet in Obsidian of Finder. Drie soorten pagina's, met vaste woorden: een **begrippagina** (per begrip, door synto geschreven), een **bewaard antwoord** (`wiki/synthesis/`, alleen na `synto query --synthesize`: een antwoord op één vraag, een momentopname) en een **onderwerppagina** (blijvend, per onderwerp, groeit mee met de bronnen; die laag bestaat nog niet en synto maakt haar niet). Gebruik het kale woord "synthese" niet. Tot december 2026 was olw de wiki-motor; het blok voor olw staat nog in `vault/wiki-backend.toml` als terugweg. Er zijn dus geen hand-geschreven literatuurnotities meer.

**Cross-link drempelwaarden** (leidraad, ook voor eigen aanvullingen): voeg een `[[link]]` toe als twee pagina's minstens twee gedeelde kernbegrippen delen, of bij een directe citatie-relatie. Geen links op oppervlakkige thema-overeenkomst alleen.

## Taal
- Antwoord in het Nederlands tenzij anders gevraagd
- Schrijf literatuurnotities in de taal van de originele bron (Engels artikel → Engelstalige note, Nederlands artikel → Nederlandstalige note)
- Citaten altijd in de originele taal

## Zotero-workflow
- Gebruik Zotero MCP om papers op te halen via hun titel of sleutelwoorden
- Verwerking loopt via de canonieke bronlaag: Zotero-item → `build-zotero-bundle.py` → `raw/{citekey}__{itemKey}.md` → `synto ingest` → `synto compile --concept` (op verzoek) → `synto review` → `wiki/`
- Zotero-tags komen mee in de bundle-frontmatter; synto beheert de wiki-pagina's (geen handmatige literatuurnotities meer)

## Ingest-procedure

synto verwerkt bestaande kennis — het genereert geen nieuwe kennis. De pijplijn draait lokaal; alleen JSON-status en tellingen bereiken Claude Code.

**Stap 1 — Kwaliteitscheck (fase 2)**
Beoordeel of het item de vault waard is via `index-score.py` (semantische relevantiescore t.o.v. je bibliotheek). Lage scores (🔴) worden niet ingest tenzij er een expliciete reden is.

**Stap 2 — Bundle bouwen (Go)**
```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/build-zotero-bundle.py --item-key ITEMKEY
# → {"status": "ok",   "path": "vault/raw/{citekey}__{itemKey}.md", "woorden": 10686}
# → {"status": "leeg", "path": "...", "woorden": 2, "hint": "..."}   ← NIET ingesten
```
Voor eigen denkwerk: `promote-to-raw.py --note <pad>` → `raw/notes/`. Geen bron-inhoud bereikt Claude Code.

**Status `leeg` (sinds 15 aug 2026).** Draagt de bundle minder dan 300 woorden body, dan is er
geen bruikbare tekst en heeft ingesten geen zin — de wiki-motor meldt dat niet zelf en levert dan nul of
enkele loze concepten. Oorzaak is bijna altijd dat Zotero het PDF niet heeft geïndexeerd:
`fetch-fulltext.py` haalt PDF-tekst uitsluitend uit Zotero's fulltext-index en kent geen
OCR-fallback. Meestal heeft zo'n PDF **wél een tekstlaag**; soms niet (gescand, OCR nodig).
Zotero 10 indexeert vanzelf en heeft geen knop om de index opnieuw op te bouwen. Klik bij een
ontbrekende PDF met rechts op het item en kies "Item opnieuw indexeren"; grijp pas daarna naar OCR.
Voor `web` geldt een grens van 75 woorden, geteld over alleen de volledige tekst.

**De guard geldt voor élk brontype, en de hint vertakt daarop (sinds 22 aug 2026).**
`_leegte_hint()` leest het `source_type` uit de frontmatter van de zojuist geschreven bundle en
kiest daarop: `paper` → index/OCR; `web` → open `~/Zotero/Snapshots/{key}.html` (cookiemuur,
paywall, of tekst die pas via JavaScript laadt); `youtube`/`podcast` → eerst
`attach-transcript.py` draaien; onbekend → neutrale melding. Elke variant eindigt op "Niet
ingesten". Een melding die naar de verkeerde plek wijst kost méér tijd dan geen melding.
Tests: `test_build_zotero_bundle.py`.

**Stap 3 — Ingest en schrijven (synto)**
```bash
# in de vaultmap
synto ingest raw/{...}.md                 # concept-extractie
synto compile --concept "<begrip>"        # draft → wiki/.drafts/, alleen op verzoek
```
De feedreader-Go (`/api/inbox/go`, sinds 14 nov 2026 uitgevoerd door `inbox-drain.py`) en `promote-to-raw.py` doen de ingest automatisch, via de ingang uit `vault/wiki-backend.toml`. Schrijven gebeurt niet gebatcht: alleen op verzoek, per begrip.

**Modelkeuze staat niet in het commando.** Beide stappen lezen het model uit `vault/synto.toml` — de enige modelbron.

**Stap 4 — Human review (de gate)**
```bash
# in de vaultmap
synto review
```
Per draft Go/No-go: approve → publiceren naar `wiki/`; reject → draft weg + rejection-feedback (voedt de leerloop). Claude leest geen draft-inhoud — jij beoordeelt in je eigen terminal.

**Stap 5 — Cross-links & syntheses**
synto legt cross-links aan bij het schrijven.

**Backend-routing:**
- Concept-extractie, schrijven, review-drafts → synto (lokaal model uit `vault/synto.toml`)
- Coördinatie, beslissingen, de review-gate → Claude (orchestrator) + jij
- Navigatie, zoeken, link management → hyalo (geen LLM)

## _inbox prioritering (index-score.py)
- Gebruik `bin/index-score.py` om items in de Zotero `_inbox` te scoren op relevantie vóór de fase 2-review
- Het script vergelijkt de embeddings van inbox-items met het gewogen gemiddelde van je bestaande bibliotheek (via ChromaDB; het embeddingmodel is dat waarmee zotero-mcp de bibliotheek indexeert, bijvoorbeeld `nomic-embed-text-v2-moe` via Ollama). `index-score.py` leest **beide** zijden uit ChromaDB en draagt dus geen eigen embedder
- Items met PDF-annotaties in Zotero wegen zwaarder mee in het voorkeursprofiel (gewicht 3 vs. 1)
- Uitvoeren: `~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/index-score.py`
- Output: gesorteerde lijst met scores 0–100, labels 🟢 (≥70) · 🟡 (40–69) · 🔴 (<40)

**`--snapshot PAD` — de batch scoort, de server leest (sinds 26 sep 2026).** De server
scoort niet zelf. ChromaDB opent de collectie **read-write**, en een server die aan het internet
hangt hoort dat schrijfrecht niet te hebben; zonder dat recht faalt live scoren stil (HTTP 200
met een lege scoretabel).

De scoring hoort daarom in de batch: `pipeline.py intake` draait de stap direct na
`zotero update-db` (want index-score leest beide zijden uit de collectie die daar wordt
bijgewerkt) en schrijft naar `vault/.cache/inbox-scores.json`. De server leest alleen nog dat
bestand.

Drie eigenschappen die geen van alle cosmetisch zijn:
- **Atomair** (`.tmp` + `replace()`, mode `644`) — de server kan elk moment lezen; een half
  geschreven bestand komt daar aan als corrupte JSON.
- **Bij een storing wordt er niets geschreven** (`_faal()` doet `sys.exit(1)` zonder schrijven). Een
  bestaande, goede snapshot overschrijven met een lege lijst zou een storing laten lezen als "de
  `_inbox` is leeg". Een lege `_inbox` is dát wél en wordt dus *wel* weggeschreven.
- **Vorm is een object, geen lijst**: `{"generated_at": <ISO8601 met offset>, "items": [...]}`. De
  tijdstempel is nodig omdat de pagina anders "nog niet berekend" niet kan onderscheiden van "geen
  score"; `lees_score_snapshot()` in de server wijst een kale lijst (het oude `--json`-formaat)
  daarom expliciet af als `onleesbaar`.

`--json` naar stdout is ongewijzigd gebleven voor handmatig gebruik. **Niet** in `SERVE_DIR`
wegschrijven: die map wordt statisch uitgeleverd en kan via een publieke tunnel aan het internet hangen.
Tests: `test_feedreader_server.py::TestScoreSnapshot` (6 stuks, kale stdlib).

## Zotero-hulpscripts
- `bin/zotero-inbox.py` — leest alle items uit de Zotero `_inbox` collectie via de lokale REST API (localhost:23119); gebruik voor overzicht of scripting: `python3 zotero-inbox.py --json`; vereist dat Zotero draait
- `bin/zotero-remove-from-inbox.py` — verwijdert een item uit de `_inbox` na verwerking via `zotero_api.py` (default: local API, vereist Zotero desktop):
  ```bash
  ~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/zotero-remove-from-inbox.py ITEMKEY
  ```
- `bin/zotero_utils.py` — gedeelde SQLite-hulpfuncties voor feedreader-score.py, feedreader-learn.py en index-score.py; leest items en gewichten direct uit de Zotero-database (geen API-aanroepen). `inbox_collectie_id()` zoekt het nummer van de collectie `_inbox` op naam op (sinds 2 dec 2026); staat die er niet precies één keer in de eigen bibliotheek, dan stopt het script met uitleg. Het nummer staat nergens meer in de code; de sleutel van de collectie evenmin: `zotero_api.inbox_collectie_sleutel()` zoekt hem lokaal op naam op en stopt op dezelfde manier (sinds 5 dec 2026). `make_sqlite_copy` is sinds 14 nov 2026 WAL-bewust (Zotero 10): kopieert hoofdbestand + `-wal`, toetst met `PRAGMA quick_check`, hooguit drie pogingen, daarna terugval op `zotero.sqlite.bak` met een waarschuwing op stderr.

  **`WEIGHT_DEFAULT` en `WEIGHT_ANNOTATIONS` zijn een paar absolute gewichten, geen basis plus opslag.**
  Een geannoteerd item weegt dus 3, niet 4.

  **Annotaties zitten bewust wél in de sleutelverzameling.** `annotation` is in Zotero een eigen
  itemtype en passeert het `note`/`attachment`-filter; het zijn de passages die jij zelf markeerde.
  Weghalen leverde in een eerdere vergelijking geen betere rangschikking op; verander het niet zonder die
  vergelijking te herhalen. Let op: `zotero-mcp update-db --fulltext` neemt
  annotaties niet op in ChromaDB (de route zonder `--fulltext` wel), dus
  `get_embeddings_for_keys()` vindt maar een deel van de sleutels terug. Dat is een bekend gevolg en geen storing.
  Tests: `test_zotero_utils.py` (kale stdlib — `numpy` wordt gestubd omdat `feedreader_core` het
  op modulehoogte importeert maar alleen binnen functies gebruikt). Die stub werkt alleen doordat
  `feedreader_core` `from __future__ import annotations` draagt: zonder die regel evalueert
  Python ≤3.13 de annotatie `np.ndarray` bij het inlezen van de module. De workflow draait daarom
  een matrix over 3.12 én 3.14.
- `bin/paden.py` — de enige plek waar gegevenspaden, de map met buurscripts (`CODE`) en de Python van zotero-mcp (`PYTHON`) vastliggen (sinds 29 nov 2026). Een script dat een logboek, wachtrij, cache of buurscript nodig heeft, haalt het pad hier; zo kan de code verhuizen terwijl de gegevens blijven liggen. `instelling(naam)` leest de omgeving en anders `~/bin/.researchvault-env`. `ZOTERO_PYTHON` komt alleen uit de omgeving. Drie instellingen lopen via `instelling()`: `RESEARCHVAULT_CONTACT` (afzender voor Crossref en Unpaywall; zonder adres slaat `enrich-inbox.py` Unpaywall over), `RESEARCHVAULT_NOTIFY` (een opdracht die een melding verstuurt; ze krijgt titel en bericht als twee argumenten. Zonder instelling schrijft `inbox-drain.py` de melding in zijn log) en `RESEARCHVAULT_EZPROXY` (voorvoegsel van de toegangsdienst van je bibliotheek; leeg = geen link). `test_paden.py` bewaakt ook dat geen Python-bestand een vast `/Users/…`-pad, e-mailadres, bibliotheeknummer, collectienummer, wachtrij in `/tmp` of adres van een toegangsdienst draagt. Ook `ssl_context()`: scripts die een willekeurige site openen (feeds, bronsite, audiohost, publicatiepagina) geven die mee aan `urlopen`, omdat de certificaatbundel van macOS die Python leest achterloopt op `certifi` (sinds 4 dec 2026).
- `bin/zotero_api.py` — unified Zotero API-client; kiest automatisch local of web op basis van `ZOTERO_ACCESS`; publieke API: `zotero_request(path, method, data, extra_headers)`; laadt vault `.env` voor web-modus credentials. **Schrijven in lokale modus (sinds 14 nov 2026, Zotero 10):** elke niet-GET stuurt de sleutel en het server-ID uit `~/.config/zotero-mcp/config.json` (sectie `local_api`, gezet door `zotero-mcp authorize-local`) mee als `Zotero-API-Key` en `Zotero-Server-ID`. Ontbreekt de sleutel, dan stopt de aanroep met exit 1; er is bewust geen terugval op de web-API. Tests: `test_zotero_api.py`
- `bin/enrich-inbox.py` — batch-verrijking van `_inbox`-items zonder `_enriched`-tag; alle Zotero-aanroepen via `zotero_api.py`. Verrijking *schrijft* (tags, metadata, bijlagen), in modus `local` of `auto` via de lokale API (:23119) met de lokale schrijfsleutel (sinds 14 nov 2026); een geplande keten kan `ZOTERO_ACCESS=auto` zetten, zodat Zotero zo nodig wordt gestart. Onder Zotero 9 was die API read-only en gaf elke PATCH `HTTP 501`, terwijl de stap exit 0 meldde. De les: `enriched 0` met HTTP-fouten in `errors` betekent dat de schrijfweg stuk is.
  **Exit-code (sinds 22 aug 2026):** 1 bij een *systematische* storing, 0 bij losse per-item-fouten. `systematische_fout()` toetst twee dingen, elk met een ondergrens van 3 fouten zodat één kapot item geen alarm geeft: (1) geen enkele poging slaagde, of (2) één foutsignatuur — de HTTP-status als die er is — dekt minstens de helft van de pogingen. Bij een storing draagt de summary een `systematisch`-veld en is `status` gelijk aan `systematisch-gefaald`, zodat `pipeline.py` zijn eigen WAARSCHUWING-regel logt. Tests: `test_enrich_inbox.py`.
  Per item: (1) metadata via CrossRef (DOI) of Open Graph (webartikel); (2) bijlage: OA-PDF via Unpaywall, HTML-snapshot, of voor podcast-items met show notes in feedreader-cache: show notes als `abstractNote` + tag `_enriched-shownotes`; een link via de toegangsdienst in `extra` (label `EZProxy:`, voorvoegsel uit `RESEARCHVAULT_EZPROXY`) als terugval voor papers achter een betaalmuur; een item dat de link al draagt, ook onder het oude label `VU EZProxy:`, krijgt er geen tweede

## Transcripten (attach-transcript.py)

`attach-transcript.py` verwerkt zowel YouTube- als podcast-items: haalt audio/transcript op, genereert een abstract via de geconfigureerde LLM-backend (Ollama of MLX) en slaat het transcript als `.txt`-bijlage op in Zotero. Alle Zotero-aanroepen lopen via `zotero_api.py`. **Let op:** de **schrijf**acties (abstractNote-PATCH, transcript-bijlage, child-notes) lopen sinds 14 nov 2026 via de lokale API (:23119) met de lokale schrijfsleutel (zie `zotero_api.py`); de feedreader-Go draait deze stap in `auto`-modus (het lokale `.txt` wordt als `linked_file` gekoppeld). Onder Zotero 9 gaf de lokale API 501/400 op writes en was `ZOTERO_ACCESS=web` vereist. De lokale schrijfweg is getoetst met een paper, nog niet met een transcript-item. Faalt deze stap met een HTTP-fout, draai hem dan eenmalig met `ZOTERO_ACCESS=web`.

**YouTube** — `feedreader-score.py` haalt het transcript al bij het scoren op en bewaart het in `transcript_cache/`; een Go via de reviewpagina draait `attach-transcript.py` automatisch. Handmatig aanroepen:
```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/attach-transcript.py \
  --item-key ITEMKEY --url "https://www.youtube.com/watch?v=..."
```
Gebruikt `YouTubeTranscriptApi` (of `transcript_cache/`); prefereert het transcript in `nl`/`en` en valt anders terug op elke beschikbare taal (nodig voor NL-bronnen als NOS/VPRO/NPO — `en`-only faalde daarop). Geconfigureerde LLM-backend genereert abstract.

**Podcast** — altijd handmatig (whisper.cpp vereist audio-download, duurt minuten):
```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/attach-transcript.py \
  --item-key ITEMKEY --url "https://podcast-episode-pagina-url"
```
Dit doet:
1. Audio downloaden via directe MP3-URL uit feedreader-cache (`audio_url` uit RSS `<enclosure>`) of yt-dlp
2. Taal detecteren uit show notes in feedreader-cache (automatisch `--language nl` voor NL-podcasts); `--language` overschrijft dit
3. Transcriberen via `whisper-cli` (model: `large-v3-turbo`)
4. Abstract genereren via Qwen; als `abstractNote` al gevuld is (show notes van `enrich-inbox.py`) → verplaatsen naar child note "Shownotes"
5. Transcript als `.txt`-bijlage naar Zotero; abstract als `abstractNote`; tag `_enriched-transcript`

Optioneel: `--whisper-model base` of `--language en` om defaults te overschrijven; `--force` om te hertranscriberen (overschrijft bestaand transcript-bestand, maakt geen duplicaat).

**Na Go: verwerk via `build-zotero-bundle.py` → `raw/` → synto** — zelfde als papers (zie Ingest-procedure). Het transcript zit als `.txt`-bijlage in het Zotero-item en komt zo mee in de bundle. synto schrijft de wiki-pagina op verzoek; timecodes/citaten worden niet als geverifieerde bron opgenomen.

**Fallback:** `fetch-fulltext.py` leest de transcript-bijlage uit het Zotero-item (lokale API).

## Zotero database-onderhoud
- De semantische zoekdatabase wordt bijgewerkt door `pipeline.py intake` (stap `zotero update-db`); draait die automatisch, dan is er geen handmatige actie nodig vóór een sessie
- Herinner de gebruiker eraan de database handmatig bij te werken als zoekopdrachten recente toevoegingen missen
- Handmatig: `zotero-mcp update-db --fulltext`; status: `zotero-mcp db-status`

## Podcast-transcripten (whisper.cpp via attach-transcript.py)

Podcast-transcripten worden handmatig aangemaakt via `attach-transcript.py` (zie § Transcripten hierboven). Whisper.cpp draait volledig lokaal (Metal GPU, geen data naar buiten). Audio wordt tijdelijk opgeslagen in `.cache/` als `_audio_{ITEMKEY}.mp3` en na verwerking automatisch opgeruimd.

**ffmpeg-voorstap (sinds 22 aug 2026).** `_naar_wav()` zet de gedownloade audio eerst om naar 16 kHz mono 16-bit PCM — precies wat whisper.cpp intern toch al wil. Reden: whisper-cli leest audio via de ingebouwde decoders van ggml/dr_libs en is nergens tegen `libav*` gelinkt (`otool -L` bevestigt dat). Die kennen wav, mp3 en flac, maar géén m4a/aac of opus — en bij een onleesbaar bestand meldt whisper-cli `error: failed to read audio file` met **exit 0** en zonder `.txt`, wat niet te onderscheiden is van een mislukte transcriptie. `download_audio()` accepteerde daarentegen wél `m4a|ogg`, dus die twee stonden scheef op elkaar. De tijdelijke WAV wordt opgeruimd door de functie die hem maakte; de `.txt` niet — die leest de aanroeper nog.

> `brew install ffmpeg` alléén lost dit niet op: whisper-cli start geen ffmpeg-proces. Ontbreekt ffmpeg, dan geeft `_naar_wav()` `None` en krijgt whisper het originele bestand — exact het gedrag van vóór deze stap. ffmpeg is dus een verbetering, geen harde afhankelijkheid.

**Crash in de afbouw ≠ crash tijdens het rekenwerk.** Een non-zero exit betekent niet automatisch dat er niets is. `_draai_whisper()` accepteert de `.txt` alsnog als whisper aantoonbaar tot zijn eind kwam — beide eindmarkeringen (`output_txt: saving output to` én `whisper_print_timings:`) in stderr, én het bestand bestaat. Ontbreekt die evidentie, dan wordt hij afgewezen: een half transcript mag zich niet voordoen als een heel transcript. whisper-cli kan crashen in de afbouw, ná `exit()`, terwijl het transcript compleet is. `_knip()` bewaart bij het loggen van stderr kop én staart, omdat bij een stackdump de eigenlijke foutregel bovenaan staat.

> **Privacygrens:** whisper-cli schrijft de transcripttekst naar **stdout** en uitsluitend motordiagnostiek naar **stderr**. Daarom mag stderr in de serverlog en stdout nooit. Wie dit omdraait, doorbreekt de privacygrens.

**De whisper-aanroep woont sinds 28 aug 2026 in `bin/whisper_local.py`**, losgemaakt uit `attach-transcript.py` zodat gereedschap buiten deze repo kan transcriberen zonder de Zotero-laag mee te slepen (`attach-transcript.py` importeert eruit en gedraagt zich ongewijzigd). De module hangt aan niets anders dan de stdlib — dat is haar bestaansreden. `transcribe_audio()` en `_draai_whisper()` nemen een `formats`-parameter met `("-otxt",)` als default; wie tijdcodes nodig heeft voor sprekerherkenning geeft `("-otxt", "-oj")` mee. `-otxt` moet erbij blijven, want de eindmarkering-controle hangt aan de markering die whisper bij het wegschrijven van de `.txt` afdrukt en dat pad is ook de retourwaarde — zonder die vlag zou de functie bij een geslaagde run stilzwijgend `None` geven, vandaar een `ValueError`.

Tests: `tests/test_whisper_local.py` — 19 unittests op `_whisper_liep_af()`, `_knip()`, `_naar_wav()` en de `formats`-parameter; draait op kale stdlib (de echte-ffmpeg-test slaat zichzelf over waar `/opt/homebrew/bin/ffmpeg` ontbreekt, zoals op de CI-runner). Heette tot 28 aug 2026 `test_attach_transcript.py`; door de hernoeming vervielen de `importlib`-omweg en de nep-`ZOTERO_API_KEY` die alleen nodig waren omdat het koppelteken in `attach-transcript.py` een gewone import blokkeerde.

**Taaldetectie:** `attach-transcript.py` leidt de taal af uit de show notes in de feedreader-cache. Voor Nederlandstalige podcasts wordt `--language nl` automatisch doorgegeven; voor Engelstalige podcasts (Engelse show notes) wordt niets meegegeven (whisper auto-detect). Gebruik `--language` om dit handmatig te overschrijven.

**Tip:** als yt-dlp faalt met "Unsupported URL", voeg de feed toe aan `feedreader-list.txt`; na de volgende feedreader-score.py-run is de directe audio-URL gecachet en werkt de download zonder yt-dlp. Dat is de bedoelde weg: een aflevering hoort via de feedreader binnen te komen, waar hij meteen een `audio_url` én een relevantiescore krijgt. yt-dlp is de nooduitgang voor losse afleveringen van feeds waar je je niet op abonneert — en die tak (`-x --audio-format mp3`) kán niet zonder ffmpeg.

**Let op bij het bijhouden van `feedreader-list.txt`:** `load_feeds()` ontdubbelt niet. Staat een feed twee keer in de lijst, dan wordt hij elke run twee keer opgehaald én telt de dedup-sleutel `(feed_url, canonieke link)` elke aflevering dubbel — waardoor `link_is_shared` aanslaat en de items terugvallen op guid-only.

**Na transcriptie:** verwerk via `build-zotero-bundle.py` → `raw/` → synto (zelfde als papers, zie Ingest-procedure). Het transcript zit als bijlage in het Zotero-item en komt mee in de bundle.

## Feedreader — RSS-filtering (feedreader-score.py)

De feedreader scoort RSS/YouTube/podcast-feeds automatisch op relevantie en produceert drie gefilterde Atom-feeds (webartikel, YouTube, podcast) die via FreshRSS in NetNewsWire binnenkomen. Het is de automatische filterfunctie binnen fase 1 van de workflow. Kan automatisch draaien (zie `RUNBOOK.md`).

**Bestanden:**
- `.claude/feedreader-list.txt` — lijst van feed-URLs (één per regel, `#` = commentaar); bevat webartikel-, YouTube- en podcast-feeds ingedeeld per categorie met `# ── Naam ────` headers. Je eigen lijst; staat sinds 2 dec 2026 niet meer in git. Het voorbeeld is `feedreader-list.example.txt` in de wortel. Ontbreekt de lijst, dan stopt `feedreader-score.py` met uitleg en exit 1 (tot die datum: stil met exit 0)
- `bin/feedreader-score.py` — haalt feeds op, scoort items, detecteert brontype; voor YouTube-items haalt het eerst een transcript op via `youtube_transcript_api` (gecachet in `transcript_cache/`) en gebruikt de transcripttekst voor de scoreberekening; voor podcast-items met show notes ≥ 200 tekens (constante `SHOWNOTES_MIN_LENGTH`) worden de show notes gecachet in `transcript_cache/podcast_{episode_id}.json` (`episode_id` = MD5-hash van de URL); slaat tevens de directe audio-URL op uit de RSS `<enclosure>`-tag als `audio_url`-veld (gebruikt door `attach-transcript.py` voor directe MP3-download); schrijft de drie Atom-feeds (`filtered-webpage.xml`, `filtered-youtube.xml`, `filtered-podcast.xml`). `generate_html()` is op 18 apr 2026 verwijderd; er is geen HTML-lezer meer. De gegenereerde Atom-feeds dragen een channel home-`<link rel="alternate">` naar `{FEEDREADER_PUBLIC_URL}/inbox` (sinds 28 okt 2026; daarvóór naar het verdwenen `/filtered.html`, waardoor lezers en de favicon-zoektocht van FreshRSS op een 404 stuitten), waarbij `FEEDREADER_PUBLIC_URL` (het publieke HTTPS-adres van de server, bijvoorbeeld een Tailscale Funnel) uit de omgeving of `~/bin/.researchvault-env` komt — leeg = geen link. Zonder die link slaat FreshRSS geen `htmlUrl` op en raadt NNW de kale poort-443-root (`https://<host>/`), die faalt als de tunnel op een andere poort luistert (cosmetische "HTML Metadata: TLS error"/"could not connect" in de NNW Activity Log). Sinds 21 aug 2026 draagt elke feed daarnaast een `<link rel="self">` (aanbeveling van de W3C Feed Validator) en een **eigen** `<id>` (`urn:feedreader:filtered-{webpage,youtube,podcast}`) — daarvóór deelden de drie feeds één identiteit, wat een lezer mag opvatten als één feed. Dat is geldige Atom en wordt dus door geen validator gemeld
- `bin/feedreader_embed.py` — de **itemzijde** van de scoring: `OllamaEmbedder` (een adapter met de `.encode()`-vorm van `SentenceTransformer` rond Ollama's `/api/embed`) en `maak_embedder()`, die het model uit `~/.config/zotero-mcp/config.json` leest. Bestaat sinds 23 aug 2026, toen de embedder van `all-MiniLM-L6-v2` naar `nomic-embed-text-v2-moe` ging.

  **Eén modelbron.** `feedreader-score.py`, `backfill-scout.py` en zotero-mcp lezen dezelfde configuratiesleutel; het model staat nergens als constante. Anders scoort één van de drie stil met een andere dimensie tegen hetzelfde profiel.

  **De fabriek weigert in plaats van te raden.** Ontbreekt `embedding_config.model_name`, dan valt zotero-mcp terug op `qwen3-embedding` (`embeddings/registry.py`) — een ander model, met een plausibel ogende maar onvergelijkbare uitslag. `maak_embedder()` werpt dan een `EmbedderConfigFout`, net als bij een niet-`ollama` backend. Gevolg voor de publieke installatie: de RSS-filterlaag vereist nu de Ollama-embeddingbackend; zie `RUNBOOK.md` § Requirements.

  **Een storing mag zich niet voordoen als een uitkomst.** `encode()` toetst dat er evenveel vectoren uit komen als er teksten in gingen — anders zou `zip(all_items, embeddings)` in `feedreader-score.py` verschuiven en kreeg elk item de score van een ánder item. Ollama antwoordt bovendien met HTTP 200 en een `error`-veld als het model ontbreekt; dat wordt afgevangen, niet als lege array doorgegeven. Tests: `test_feedreader_embed.py` (19 stuks, kale stdlib, injecteerbare opener)
- `bin/feedreader_core.py` — gedeelde functies: `cosine_similarity`, `compute_weighted_profile`, `score_label`, `detect_source_type`, `bayesian_score`; constanten: `THRESHOLD_GREEN`, `THRESHOLD_YELLOW`, `THRESHOLD_STAR`, `PRIOR_RELEVANCE`, `WEIGHT_DEFAULT`, `WEIGHT_ANNOTATIONS`. Sinds 12 sep 2026 ook `splits_uitval()` + `VENSTER_EINDE_UUR` + `_is_404()`: die splitsen mislukte feeds in "bekend 404-venster" en echte storing. `_is_404()` kijkt naar `.code` en valt terug op `str(fout)`, omdat `FetchResult.error` het exception-object draagt en niet zijn tekst — `"404" in fout` geeft stil `False` bij een `HTTPError` (file-achtig en dus itereerbaar) en werpt een TypeError bij een `URLError`. Draagt sinds 28 aug 2026 `from __future__ import annotations`: dit bestand noemt numpy in zijn signaturen terwijl de meeste functies er niet mee rekenen, en `test_zotero_utils.py` leunt daarop met een lege nep-numpy. Zie § Zotero-hulpscripts
- `bin/feedreader_fetch.py` — ophaallaag met eigen HTTP-verzoek, tijdslimiet en herkansing. `fetch_feed()` onderscheidt vier uitkomsten: `ok` (items aanwezig), `leeg` (feed-titel maar geen items — een echt lege feed), `mislukt` (géén titel én géén items, dus de XML is niet geparsed) en `timeout`. Alleen de twee faaltoestanden worden herkanst (`FETCH_RETRIES = 1`, `FETCH_RETRY_DELAY = 2.0`); feeds met een gezette `bozo`-vlag maar bruikbare items gelden als geslaagd. Drie problemen waren de aanleiding:
  1. **Stille netwerkfouten** — `feedparser.parse()` werpt geen exceptie maar geeft een leeg object terug, waardoor mislukte fetches als "0 items" in het log verdwenen, ononderscheidbaar van een feed die niets publiceerde.
  2. **Geen tijdslimiet** — `FEED_TIMEOUT` in `feedreader-score.py` was dode code; feedparser's eigen downloader krijgt er geen mee, dus een server die de verbinding openhield kon de hele scoring-stap laten hangen tot de tijdslimiet van de batch ingreep — waarmee niet één maar álle feeds verloren gingen. Daarom doen we het HTTP-verzoek nu zelf, met expliciete time-out.
  3. **gzip met rommel erachter** — `_maybe_gunzip()` kijkt naar de gzip-magic bytes in plaats van naar `Content-Encoding` (servers liegen daarover) en pakt in twee trappen uit: eerst `gzip.decompress()` (handelt ook aaneengeschakelde leden correct af), en als die weigert omdat er ná de stroom nog bytes staan, een redding via `zlib.decompressobj(31)`. Sommige caching-plugins plakken platte HTML achter de gzip-stroom. Let bij zulke diagnoses ook op redirects: een client die redirects niet volgt (curl zonder `-L`) ziet een leeg bestand terwijl de feed prima werkt.

  `FetchResult.error` draagt het **exception-object** van de laatste poging, niet zijn tekst — wie erop filtert moet `str()` of een attribuut als `.code` gebruiken. `"404" in error` werpt bij een `URLError` een TypeError en geeft bij een `HTTPError` stil `False` (dat object is file-achtig en dus itereerbaar).

  Downloader en parser zijn injecteerbaar en `feedparser` wordt lazy geïmporteerd, zodat `test_feedreader_fetch.py` op kale stdlib draait (CI heeft geen pip-install-stap). **Let op:** `import feedparser` in `feedreader-score.py` is daar niet lokaal in gebruik maar moet blijven staan — `backfill-scout.py` benadert het via `fr.feedparser`
- `tests/test_feedreader_fetch.py` — unittests voor de ophaallaag (nep-downloader en nep-parser, geen netwerk); draait mee in de `tests`-workflow
- `tests/test_feedreader_core.py` — 13 unittests op `splits_uitval()` (geen netwerk). **De tests bouwen hun invoer via `fetch_feed()` met een geïnjecteerde downloader die een echte `HTTPError` werpt, niet met handgeschreven strings.** Dat is geen stijlkwestie: een toets met handgeschreven strings kan volledig slagen en toch een productiepad dekken dat geen enkele feed goed indeelt — een test die zijn eigen invoer verzint, toetst de aanname van de schrijver en niet het contract. Achtergrond: YouTube's RSS-endpoint weigert dagelijks een aantal uren met een 404, ongeacht welk IP het verzoek doet; het venster eindigt rond middernacht Pacific, in Nederland ~09:00 (`VENSTER_EINDE_UUR`, op de klok van de machine). Latere runs halen die items alsnog op, dus het is uitstel en geen verlies, en een run vóór dat uur telt ze daarom apart in plaats van als storing. De tests bewaken vooral wat er **niet** onder valt: een time-out, een DNS-fout zonder 404, een niet-YouTube-feed, en een 404 buiten het venster blijven alle vier een ⚠️. **Let op:** dit bestand stubt numpy alleen als het écht ontbreekt; `sys.modules.setdefault` zoals in `test_zotero_utils.py` zet de stub ook mét numpy geïnstalleerd, en elk testbestand dat daarna draait krijgt dan de lege module (dat brak `unittest discover` op `test_feedreader_embed.py`)
- `bin/feedreader_identity.py` — bepaalt wanneer twee feed-items hetzelfde item zijn. Kernfuncties: `canonical_url()` strijkt trackingparameters weg, `item_identity()` kiest guid-vóór-link, `item_keys()` levert de sleutelverzameling waarop wordt vergeleken, en `dedupe_by_url()` telt rijen per artikel (gebruikt door `feedreader-learn.py`). Daarnaast de podcast-cachesleutels, en sinds 6 nov 2026 de logboek-guard en de digestselectie (`logboek_onterecht_leeg()`, `recente_identiteiten()`, `digest_selectie()`). Alleen stdlib, zodat de tests op kale stdlib draaien (net als `feedreader_fetch.py`). Aanleiding waren drie los van elkaar staande defecten:
  1. **Onstabiele link tussen runs** — de identiteit was de ruwe `entry.link`, en PubMed plakt bij elke fetch `ff=<timestamp>` aan de URL. Daardoor gold hetzelfde artikel elke run als nieuw, kreeg het een nieuwe Atom-`<id>` en verscheen het opnieuw in de feedlezer.
  2. **Geen deduplicatie bínnen een run** — een publicatie in de PURE-feeds van twee co-auteurs kwam tweemaal in de output. De ruwe URLs zijn daar identiek, dus dit stond los van punt 1.
  3. **Stil verlies bij podcasts** — sommige hosts (Captivate, RedCircle) geven bij élke aflevering de showpagina als link. Een URL-sleutel zag aflevering 2 daardoor als duplicaat van aflevering 1 en gooide hem weg.

  **Beleid: denylist, niet allowlist.** Onbekende parameters blijven staan; falen richting duplicaten (zichtbaar) in plaats van richting stil verlies. `TRACKING_PARAMS` bevat alleen wat gemeten is: `ff`/`fc` (PubMed), de UTM-familie, `dgcid` (ScienceDirect, altijd `rss_sd_all`), `af` (Wiley/Health Affairs, altijd `R`), `awCollectionid`/`awEpisodeid` (NPO — redundant, het pad draagt het aflevering-id al), plus `fbclid`/`gclid` preventief. `v` staat **niet** globaal op de lijst maar per host (`TRACKING_PARAMS_PER_HOST`): op PubMed is het een API-versienummer, op YouTube de video-identiteit.

  **Guid vóór link.** De RSS-`<guid>` is op elke gemeten feed minstens zo goed als de link: PubMed `pubmed:<nummer>` (stabiel), YouTube `yt:video:…`, Captivate een UUID per aflevering, PURE = de link zelf (en beide co-auteurfeeds geven dezelfde guid, dus cross-feed samenvallen blijft werken).

  **`link_is_shared` — de subtiliteit.** Een item draagt twee sleutelvormen: de guid-vorm én de canonieke URL. Die tweede is nodig omdat logregels van vóór 16 aug 2026 alleen URLs kennen; zonder die vorm zou de eerste run na de wissel élk item als nieuw zien — nog een volledige duplicatengolf. Maar bij de podcasts van punt 3 zou de URL-vorm afleveringen laten botsen. Daarom telt `feedreader-score.py` per `(feed, canonieke link)`: komt dezelfde link binnen één feed meer dan één keer voor, dan onderscheidt hij niets en valt dat item terug op alleen de guid. De teller is bewust op *(feed, link)* gesleuteld en niet op de link alleen — zo telt dezelfde publicatie in twee co-auteurfeeds in elke feed als 1 en blijft de URL-vorm daar bruikbaar.
  **Eigen pagina per aflevering (sinds 25 dec 2026).** `aflevering_url()` bouwt uit de guid het adres van de afleveringspagina bij Captivate en RedCircle. `feedreader-score.py` gebruikt dat zodra een link binnen één feed vaker voorkomt; zonder dat hoorden een ster, een 👎 en het gecachete audio-adres bij de hele show. Andere hosts houden de gedeelde link; een 👎 daarop wordt gemeld en niet toegepast.
  **Podcast-cachesleutels (sinds 22 aug 2026).** `podcast_cache_id()` en `podcast_cache_ids()` wonen hier ook: de conventie `transcript_cache/podcast_{md5(url)}.json` stond los van elkaar in `feedreader-score.py`, `attach-transcript.py` én `feedreader-server.py`. `podcast_cache_id()` is de sleutel waaronder wórdt weggeschreven (ongewijzigd); `podcast_cache_ids()` levert de sleutels waaronder mag worden *gevonden*. Er is er meer dan één omdat de URL in het Zotero-item van elders komt dan de link in de feed (share sheet, Connector, podcastspeler) en op precies één as verschilde — het schema (`http` tegenover `https`); beide richtingen komen voor.
  **Bewust niet opgelost door `canonical_url()` `http` en `https` te laten samenvallen:** dat is de sleutel waarop `score_log.jsonl` ontdubbelt, waarop de FreshRSS-signalen matchen en waarop de leerloop labelt — hem verruimen laat bestaande identiteiten met terugwerkende kracht samenvallen. De cache is daarentegen wegwerpbaar en een verkeerde treffer kost er niets. Verruim dus de opzoeking, niet de identiteit. Alleen de gemeten as wordt gedekt (denylist-beleid, net als `TRACKING_PARAMS`): geen slash- of www-varianten
- `tests/test_feedreader_identity.py` — 66 unittests (geen netwerk); de regressietests gebruiken URLs met de vorm van de gevallen hierboven (PubMed-`ff`, `http` tegenover `https`). Draait mee in de `tests`-workflow
- `bin/freshrss_utils.py` — GReader API helpers: authenticatie, stream-fetch, auto-sterren; leest credentials uit de omgeving en anders uit `~/bin/.researchvault-env`. `freshrss_fetch_stream()` geeft sinds 19 aug 2026 een `StreamResult` met status `ok`/`leeg`/`mislukt`/`timeout`/`afgekapt` — dezelfde vorm als `feedreader_fetch.fetch_feed()`, en om dezelfde reden: `except Exception: return {}` maakte een HTTP 400 ononderscheidbaar van een lege stream, waardoor signaal 3 droogstond.

  **Streams worden volledig uitgelezen** via het GReader-`continuation`-token (`STREAM_PAGE_SIZE = 1000` per verzoek, noodrem `MAX_STREAM_ITEMS = 50_000`). Vóór 19 aug 2026 vroeg de code `?n=1000` en gaf terug wat er kwam; GReader honoreert dat getal letterlijk, dus je kreeg 999 items en dat zag eruit als een compleet antwoord in plaats van als een afkapping. Wordt de noodrem geraakt, dan is de status `afgekapt` en telt die als `failed` — een grens mag zich nooit voordoen als een uitkomst. Een storing op een látere pagina geeft `mislukt` en géén gedeeltelijke data: de labellus zet er negatieven mee, en een half gelezen stream is daar niet te onderscheiden van een hele. Kosten: 1–2 seconden per stream. `freshrss_read_stream()` leidt de read-state af uit de reading-list (`categories`), want de directe read-stream geeft bij FreshRSS 400. Opener injecteerbaar → `test_freshrss_utils.py` draait op kale stdlib

  **Geheimen blijven uit foutmeldingen (sinds 21 aug 2026).** `maskeer_geheimen()` haalt GReader-auth-tokens (`gebruiker/<40 hex>`), `token=`/`Passwd=`/`password=`-parameters en losse lange hexreeksen uit tekst; `StreamResult.error` draagt daarom een **gemaskeerde melding** in plaats van de rauwe exceptie (die blijft in `_exc` voor lokaal debuggen). Aanleiding: een verkeerd samengestelde URL liet `urllib` de melding `unknown url type: '<gebruiker>/<40 hex>/reader/api/…'` werpen — mét de auth-token — en die belandde als tool-output in een LLM-context. Het env-bestand is gitignored, curl-aanroepen sturen hun uitvoer naar `/dev/null` en de credential-sleutels worden gefilterd; géén van die maatregelen dekt een exceptie die zijn invoer terugecho't. Wie geheimen uit logs en tool-output wil houden, moet dus ook het foutpad afdekken
- `bin/feedreader-server.py` — lokale HTTP-server (poort 8765); serveert Atom-feeds en statische bestanden; biedt ook de inbox-review REST API (zie URLs hieronder)

  **De server raakt Zotero niet meer (sinds 14 nov 2026).** Hij kan via een publieke tunnel (bijvoorbeeld Tailscale Funnel) aan het internet hangen en kan dan onder een apart account met weinig rechten draaien (zie `RUNBOOK.md`). Tot die datum las hij de `_inbox` zelf uit Zotero en voerde hij Go, No-go en samenvatten in een eigen werkthread uit, waarvoor de server een Zotero-sleutel, leesrecht op de bibliotheek en schrijfrecht op `raw/` nodig had. Nu leest hij alleen momentopnamen (`vault/.cache/inbox-scores.json`, `inbox-items.json`, `inbox-jobs.json`) en schrijft hij verzoeken in `.claude/go_queue.jsonl`; het werk doet `inbox-drain.py` (zie hieronder) als eigenaar van de bibliotheek. De server schrijft alleen nog in `go_queue.jsonl` (tot 25 dec 2026 ook in `skip_queue.jsonl`, via de verdwenen route `/action`) en heeft `.env` en de Zotero-map niet meer nodig. De inbox-routes (`/inbox`, `/api/inbox/*`) antwoorden met **404 op verkeer van loopback** (`inbox_toegestaan()`): een tunnel als de Funnel levert publiek verkeer op `localhost` af; alleen adressen uit `FEEDREADER_INBOX_NETTEN` worden toegelaten (sinds 5 dec 2026; zonder die instelling is de inbox dicht). De feeds blijven voor iedereen bereikbaar. De twee alinea's hieronder beschrijven logica die bij die overgang ongewijzigd naar `inbox-drain.py` is verhuisd; de jobstatus leeft niet meer in het geheugen maar in `inbox-jobs.json` en overleeft dus een herstart.

  **Transcript-gate en foutrapportage (sinds 22 aug 2026).** De Go-voorstap zat achter `itemType in ("videoRecording", "podcast") or _is_youtube(url)`. Zotero's itemType is echter de keuze van de Connector, niet van de bron: een aflevering bij een podcast-host kan binnenkomen als `webpage` en glipt er dan langs, zonder transcript en met een lege bundle als gevolg. Derde tak is nu `_heeft_gecachete_audio(url)` — een gecachete `audio_url` is *bewijs* dat er audio is, terwijl een hostnamenlijst stilletjes veroudert; een paper-met-URL krijgt zo'n cache-entry nooit, dus de gate blijft even streng. De opzoeking loopt via `feedreader_identity.podcast_cache_ids()`.

  Daarnaast leest de worker de foutmelding nu uit het juiste veld: `build-zotero-bundle` kent twee faalvormen — `error` (draagt `message`) en `leeg` (draagt `woorden` + `hint`) — en de oude regel las alleen `message`, waarna hij terugviel op stderr of op "onbekende fout". Bij `leeg` wordt de wees-bundle ook verwijderd: hij wordt toch niet ge-ingest, en anders is een lege bundle in `raw/` niet van een echte te onderscheiden. Elke mislukking gaat naar de serverlog, want `_job_status` leefde alleen in het geheugen. stderr gaat bewust **niet** in de jobstatus (die wordt via HTTP uitgeleverd en kan brontekstfragmenten dragen), alleen in de log. Tests: `test_feedreader_server.py`

  **Padbeveiliging (sinds 21 aug 2026).** Elke route die zélf een bestandspad samenstelt omzeilt `http.server.SimpleHTTPRequestHandler.translate_path()`, die `..` normaal wegstrijkt. Dat gold voor `_serve_xml` — die bestaat om nooit een 304 te sturen en bouwde daarom een eigen pad — waardoor `GET /../buiten.xml` een bestand buiten `SERVE_DIR` teruggaf. Op een server die via een publieke tunnel aan het internet hangt, is dat onauthenticated leestoegang tot elk `.xml`-bestand van de gebruiker. `veilig_pad()` decodeert nu eerst percent-notatie — anders glipt `%2e%2e/` erlangs — en vergelijkt daarna het **opgeloste** pad met de serveermap, wat ook symlinks naar buiten afvangt. Afwijzing geeft **404 en geen 403**, zodat het antwoord niet verklapt of het bestand bestaat. `_handle_inbox_summary` was al gedekt door `_KEY_RE`
- `tests/test_feedreader_server.py` — 35 regressietests: `veilig_pad()` (met letterlijk het pad dat lekte), de score-snapshot, de wachtrij, de itemlijst, de tailnet-grens van de inbox-routes en `TestGeenZotero` (de bron van de server bevat geen `subprocess` en geen Zotero-script meer); laadt het script via `importlib` (hyphen in de naam) en draait op kale stdlib, dus mee in de `tests`-workflow
- `bin/inbox-drain.py` — verwerkt `go_queue.jsonl` als eigenaar van de bibliotheek (sinds 14 nov 2026). Draait in `pipeline.py intake`, direct na de score-snapshot (naveegregel: verwerkt wat is blijven liggen en ververst de itemlijst), en kan daarnaast door een bewaker op de wachtrij worden gestart, bijvoorbeeld een LaunchAgent met `WatchPaths`. Vier handelingen: `go` (transcript-gate → `build-zotero-bundle.py` → ingest → uit `_inbox`), `nogo`, `summarize` en `refresh` (itemlijst opnieuw uit Zotero). Stdout is alleen een JSON-statusobject.
- `bin/selectielijst.py` — leest en schrijft de leveringen en keuzes van de selectielijst (sinds 25 dec 2026). Een leverancier schrijft één bestand per bron en verwijdert nooit een item; alleen `inbox-drain.py` schrijft keuzes. Alleen stdlib, want de server gebruikt het ook.
- `bin/selectie-gemist.py` — het vangnet: groen gescoord en zonder actie gebleven. Draait na een geslaagde leerloop, eens per week, aangevuld tot 25. `--tel` telt alleen.
- `bin/zotero-toevoegen.py` — zet gekozen items in `_inbox`; aangeroepen door `inbox-drain.py`. Titel en link komen uit de levering, nooit uit het verzoek.

  **De wachtrij is een vertrouwensgrens.** Uit een verzoek gelden alleen de handeling en de sleutel; titel, type en url haalt de verwerker zelf uit Zotero, en hij doet niets met een sleutel die op dat moment niet in `_inbox` staat. Meer dan 200 regels per ronde verwerkt hij niet (`MAX_REGELS`).

  **Bescherming tegen een leeggehaalde `_inbox`.** Elke verwijdering gaat met sleutel en tijdstip naar het herstellogboek `.claude/inbox-removals.jsonl`. Staan daar 25 of meer No-go-verwijderingen in de laatste 10 minuten (`REM_AANTAL`, `REM_VENSTER`; gemeten op de eigen klok, niet op de `ts` uit het verzoek), dan blijven de resterende No-go's liggen in `go_queue.held.jsonl`, volgt een melding zonder titels of sleutels via de opdracht in `RESEARCHVAULT_NOTIFY` en toont de pagina een pauze. Vrijgeven of weggooien kan alleen in de terminal van de eigenaar (`--vrijgeven`, `--weggooien`), nooit via de pagina. Go, samenvatten en verversen lopen tijdens de pauze door.

  **Lezen en schrijven lopen beide lokaal (sinds 14 nov 2026).** De verwerker schrijft via de lokale API met de lokale schrijfsleutel; een afgehandeld item is daarom na één ↻ in de kopregel van de pagina weg, zonder Zotero-sync. De naveegregel in `pipeline.py intake` opent Zotero niet voor een lege wachtrij: draait Zotero dan niet, dan meldt hij `itemlijst: false` en blijft de vorige lijst staan. `--droog` valideert en meldt zonder te schrijven (alleen verversen is echt). Tests: `test_inbox_drain.py` (45 stuks, kale stdlib)
- `.claude/go_queue.jsonl` — wachtrij van de inbox-reviewpagina; één regel per verzoek (`op`, `key`, `ts`). Geschreven door de server, geleegd door `inbox-drain.py`
- `.claude/selecties/` en `.claude/selectie_keuzes.jsonl` — leveringen en keuzes. Leeg of verplaats het keuzebestand niet: dan komt alles wat al beoordeeld is terug.
- **Logboek-guard en weekdigest (sinds 6 nov 2026).** **Verplaats of leeg `score_log.jsonl` nooit**: een run met een leeg logboek ziet elk item als nieuw en zet de hele historie opnieuw in de feeds. `logboek_onterecht_leeg()` stopt de run met exit 3 als er geen identiteiten zijn terwijl er al webartikel-, YouTube- of podcastfeeds in `SERVE_DIR` staan, en dezelfde stop volgt als het logboek tijdens de run verdwijnt. Een verse installatie blijft werken en een bewuste reset gaat via `FEEDREADER_ALLOW_EMPTY_LOG=1`. Een gedeeltelijk afgekapt logboek vangt de controle niet. De digest (`vault/.cache/digest/digest-<ISO-jaar>-week<WW>.md`, gitignored): `digest_selectie()` neemt items die nieuw zijn of in de laatste 7 dagen zijn gelogd, los van de ontdubbeling voor de feeds. Per ISO-week ontstaat één bestand; een run zonder items schrijft niets. De digest draait ná `append_log` in een `try`, dus een digestfout raakt de ontdubbeling niet. Draait de eerste run van de week in het YouTube-404-venster, dan mist de digest de YouTube-items van die run en meldt dat in een eigen regel. Er is bewust geen logrotatie: een leeg logboek na rotatie heeft hetzelfde effect als een verplaatst logboek. Tests: `test_feedreader_identity.py`
- `bin/feedreader-learn.py` — leerloop: verwerkt skip-queue, haalt FreshRSS-signalen op (gestefd/gelezen), matcht Zotero-toevoegingen, geeft drempeladvies (continu proces). De pure labellogica zit in `feedreader_labels.py`; dit script doet de I/O en de coördinatie
- `bin/pipeline.py` — de dirigent: draait de keten in volgorde en schrijft per stap een logregel (sinds 1 dec 2026). `pipeline.py intake` doet `zotero update-db` (met de bewaking op zijn samenvatting), de score-snapshot, `inbox-drain.py`, `enrich-inbox.py` en `feedreader-score.py`; `pipeline.py learn` doet de leerloop. Een mislukte stap geeft een regel `WAARSCHUWING: …` en de keten gaat door. Exitcode 3 betekent dat het scoren 3 gaf (scorelogboek weg of leeg), anders 0. Alleen de standaardbibliotheek. `pipeline.py check` zegt wat er op de machine ontbreekt (leest alleen; exit 1 als een vereist onderdeel ontbreekt) en `--dry-run` bij `intake` of `learn` toont de opdrachten zonder ze te starten. Deze meldingen zijn Engels. Draai `learn` nadat je feedlezer de nieuwe feeds heeft opgehaald; anders blijven de sterren in de wachtrij staan tot de volgende ronde. De uitvoer van `update-db` gaat als bytes door, omdat zijn voortgangsbalk carriage returns schrijft. Tests: `test_pipeline.py`
- `bin/feedreader_labels.py` — pure labellogica over logregels, alleen stdlib en dus testbaar (`test_feedreader_labels.py`, inclusief de doc-contracttabel als testgevallen). Vier functies: `apply_skips()` (👎 markeren op identity vóór URL, en melden wat niet matchte), `mark_auto_starred()` (sterren die de pijplijn zichzelf gaf, beoordeeld met de drempel van tóén), `split_positives()` (menselijk oordeel scheiden van zelfbevestiging) en `star_threshold_report()` (de evidentie-tabel voor `THRESHOLD_STAR`). Bestaat omdat `feedreader-learn.py` een hyphen draagt en dus niet importeerbaar is — daardoor was de kern van de leerloop de enige onteste laag van de pijplijn
- `.claude/score_log.jsonl` — groeiend logboek (URL, identity, score, score_raw, bron, source_type, timestamp, star_threshold, prior, embedder, added_to_zotero, skipped, auto_starred). `identity` (sinds 16 aug 2026) is de sleutel waarop volgende runs ontdubbelen; `url` blijft de ruwe link ernaast staan — dat is de link om te openen, en `feedreader-learn.py` matcht daar FreshRSS-signalen op. Oudere regels dragen geen `identity`; `load_existing_log()` canonicaliseert die bij het inlezen alsnog, dus het logboek is niet herschreven. `embedder` (sinds 23 aug 2026) legt vast welk embeddingmodel de score voortbracht: `score_raw` is een ruwe cosine en alleen te duiden binnen het model dat hem berekende, dus het logboek is over de wisseldatum heen niet één reeks. Regels zónder dat veld komen uit `all-MiniLM-L6-v2`. `prior` (sinds 23 aug 2026) legt vast welke `PRIOR_RELEVANCE` gold toen de regel werd geschreven. Regels zónder dat veld: de waarde in de code was 0.70 tot 2 mei 2026 en daarna 0.80; lees zo'n regel bij zijn eigen `timestamp`. `star_threshold` (sinds 19 aug 2026) legt vast welke `THRESHOLD_STAR` gold toen de regel werd geschreven, zodat `mark_auto_starred()` een regel beoordeelt met de drempel van tóén. Zonder dat veld zou elke verhoging de betekenis van bestaande regels verschuiven: handmatige sterren in de band [oude drempel, nieuwe drempel) zouden als zelfbevestiging gaan gelden, en die band groeit bij elke volgende verhoging. Bevriezen op één constante lost dat niet op — dan schuift de fout naar de andere kant. Regels zónder het veld dateren van vóór die datum en krijgen `HISTORIC_AUTOSTAR_THRESHOLD = 70`, een waarde die bewust níet meebeweegt
- `.claude/star_queue.txt` — kandidaten voor het auto-sterren (tot 2 dec 2026 in `/tmp`, waar een herstart hem wiste), geschreven door `feedreader-score.py` en verwerkt door `feedreader-learn.py`. **Appendt** sinds 19 aug 2026 (was `write_text`) en houdt na een sterractie alleen de URLs over die níét gesterd zijn (sinds 25 dec 2026): `freshrss_star_by_urls()` geeft ze terug, of `None` als de reading-list niet op te halen was, en dan blijft de hele queue staan. Een URL kan ontbreken omdat de batch de queue leest vóórdat FreshRSS de feeds heeft opgehaald. Tot 25 dec bleef bij één ontbrekende URL de hele queue staan; die liep nooit leeg en elke run zette dezelfde sterren terug, ook als de gebruiker ze had weggehaald. Een URL die nooit meer opduikt blijft staan; dat is goedkoop. Daarvoor gold: draaide score.py twee keer voordat learn.py hem las — bijvoorbeeld nadat de FreshRSS-authenticatie een dag faalde — dan was het bewijs van de eerste ronde weg, en viel de auto-ster-markering terug op de vuistregel. `learn.py` leest de queue buiten het auth-blok en ontdubbelt bij het lezen
- `.claude/skip_queue.jsonl` — wachtrij van expliciet afgewezen items (👎); velden `url`, `identity` (de feed-guid), `title`, `timestamp`. Alleen `url` is verplicht. Gevuld door een eigen script buiten deze repo (zie `RUNBOOK.md` § Reading the learning loop). Verwerkt door `feedreader-learn.py` → `drain_skip_queue()` + `feedreader_labels.apply_skips()`, die op de identity matcht vóór de URL. Skips die geen logregel raken worden gemeld, niet stil weggegooid; een skip zonder identity waarvan de URL bij meerdere identities hoort (podcast met één showpagina) wordt niet toegepast maar gemeld
- `.claude/transcript_cache/` — JSON-cache van transcripten en show notes; YouTube: `{video_id}.json`; podcast: `podcast_{episode_id}.json`
- `~/.local/share/feedreader-serve/` — serveermap (buiten Documents vanwege macOS TCC)

**URLs (lokale HTTP-server op poort 8765):**
- ~~`http://localhost:8765/filtered.html`~~ — **bestaat niet meer.** De HTML-lezer is op 18 apr 2026 verwijderd; NNW + FreshRSS namen de leeslaag over. Tot 28 okt 2026 bleef deze dode URL als channel home-`<link>` in de Atom-feeds staan; sindsdien wijst die link naar `/inbox`
- `http://localhost:8765/filtered-webpage.xml` — Atom-feed webartikelen voor NetNewsWire
- `http://localhost:8765/filtered-youtube.xml` — Atom-feed YouTube voor NetNewsWire
- `http://localhost:8765/filtered-podcast.xml` — Atom-feed podcasts voor NetNewsWire
- `http://<tailnet-naam>:8765/inbox` — inbox-review pagina (iPad-vriendelijk). **Sinds 14 nov 2026 niet meer via `localhost`: verkeer van loopback, en dus ook van een publieke tunnel, krijgt 404; alleen adressen uit `FEEDREADER_INBOX_NETTEN` worden toegelaten (sinds 5 dec 2026; zonder die instelling is de inbox dicht).** De pagina en de foutteksten die ze toont zijn Engels (sinds 2 dec 2026); logregels, de JSON-sleutels en de melding blijven Nederlands. Toont Zotero `_inbox`-items gesorteerd op score met Go/No-go knoppen; beide knoppen leggen een verzoek in de wachtrij, `inbox-drain.py` voert het uit: Go → `build-zotero-bundle.py` → `raw/` + `synto ingest` + verwijder uit `_inbox`; No-go → verwijder uit `_inbox`. De ↻ in de kopregel vraagt een verse itemlijst aan (de herlaadknop van de browser doet dat niet). Bevat tevens een bulk-knop in de header (**✅ All ✅ items → Go (N)**) die alle openstaande `✅`-getagde items in één keer via het bestaande per-item `/api/inbox/go`-endpoint queuet (sequentieel, doorgaan-bij-fout; verschijnt alleen bij N>0). De statusbalk toont sinds 22 aug 2026 ook de **foutteksten** (ontdubbeld, want bij een bulk-run is dezelfde oorzaak meestal de helft van de lijst) — daarvóór stond er alleen `❌ N fout` en werd het `error`-veld van de job nergens gerenderd, waardoor een mislukte bulk-Go geen enkele aanwijzing gaf.

  **Let op bij het beoordelen:** de knop filtert de `items`-array die bij het *laden* van de pagina is opgehaald. Tag je op de iPad in Zotero terwijl de pagina al open staat, dan ziet de knop die items niet — herlaad dan eerst. En de `✅`-tag wordt na verwerking niet verwijderd: filter je in de Zotero-app op die tag zónder de `_inbox`-collectie te selecteren, dan zie je de hele historie

**Inbox-review REST API (POST vereist `Content-Type: application/json`):**
- `GET  /api/inbox/items` — gecombineerde score + Zotero metadata per `_inbox`-item. **Antwoordt sinds 26 sep 2026 met een object, niet met een kale lijst:** `{"generated_at": <ISO8601|null>, "scores_status": "ok"|"ontbreekt"|"onleesbaar", "items": [...]}`. De scores komen uit `vault/.cache/inbox-scores.json` (zie § _inbox prioritering); `scores_status` is er zodat een ontbrekende of stukke snapshot als **melding** op de pagina landt in plaats van als een lijst die er gewoon ongesorteerd uitziet. Items zonder score houden `score: null` en sorteren achteraan — precies goed voor een item dat ná de laatste batchrun in de `_inbox` kwam
- `GET  /api/inbox/jobs` — status van alle jobs (`pending`/`running`/`done`/`error`) uit `vault/.cache/inbox-jobs.json`, plus `paused` als de No-go-rem is aangeslagen
- `GET  /api/inbox/summary/{key}` — leest `.cache/_summary_{key}.md` als die bestaat
- `POST /api/inbox/go` · `nogo` · `summarize` — toetst alleen de vorm van `key` en legt een regel in `go_queue.jsonl` (`{"queued": true}`; loopt er al een job voor die sleutel, dan `{"queued": false}`). Al het andere uit de body wordt genegeerd. `inbox-drain.py` voert uit: Go = /research-pariteit (voor `videoRecording`/`podcast`/YouTube of een gecachete `audio_url` eerst `attach-transcript.py`, dan `build-zotero-bundle.py` + `synto ingest`, daarna uit `_inbox`); faalt de transcript-stap → job `error`, item blijft in `_inbox`. Niets hiervan is nog synchroon
- `GET /api/inbox/selections` · `POST /api/inbox/select` — de blokken, en één klik daarop.
- `POST /api/inbox/refresh` — vraagt de verwerker de itemlijst opnieuw uit Zotero te halen

Alle inbox-routes geven 404 op verkeer van loopback en op elk adres buiten `FEEDREADER_INBOX_NETTEN` (zie `feedreader-server.py` hierboven).

**Scores en labels:** 🟢 ≥50 · 🟡 40–49 · 🔴 <40 (Bayesiaanse scores met prior π=**0.80**; de ruwe cosine komt sinds 23 aug 2026 uit `nomic-embed-text-v2-moe` (768 dim) in plaats van `all-MiniLM-L6-v2` (384 dim) — zie het `embedder`-veld in `score_log.jsonl`; drempels worden bijgesteld via feedreader-learn.py). `THRESHOLD_STAR` is geijkt op scores onder deze prior: wie de prior wijzigt, maakt die ijking stil ongeldig en moet de drempel opnieuw bepalen. Het kantelpunt van `bayesian_score()` ligt op `raw = (1−prior)×100`, dus bij raw 20. Bij een prior van 0.70 lag het op raw 30: raw 20 gaf toen 🔴 (37), nu 🟢 (50). Items met score ≥`THRESHOLD_STAR` (sinds 19 aug 2026: **75**, was 70) worden auto-gestefd in FreshRSS/NNW.

**Handmatig uitvoeren:**
```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/feedreader-score.py
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/feedreader-learn.py
```

**Leerloop — signaalhi­ërarchie (verwerkingsvolgorde in de labellus):**
1. ⭐ NNW-ster (FreshRSS starred) → positief
2. ✅ Zotero URL-match of titelmatching → positief
3. 📖 NNW gelezen maar niet in Zotero na >1 dag → negatief
4. ❌ Timeout >3 dagen zonder actie → negatief (zwakst onderbouwd; vuurt alleen in een run waarin de FreshRSS-signalen betrouwbaar binnenkwamen)
5. 👎 Expliciete afwijzing via `skip_queue.jsonl` → negatief. De knop in het artikel is op 25 dec 2026 verwijderd: FreshRSS strijkt script en klikactie weg, dus hij deed niets. **Harde stop sinds 19 aug 2026:** een 👎 blokkeert alle latere signalen, ook een handmatig gezette ster. Wordt daarom als eerste getoetst, niet als laatste

**Volgorde ≠ bewijskracht — en de volgorde is op 19 aug 2026 gedeeltelijk omgedraaid.** Dit is de
lijstvolgorde, maar de labellus toetst `skipped` nu vóór alles (nummer 5 dus als eerste): een
expliciete afwijzing blokkeert elk afgeleid signaal. Voor de rest geldt nog steeds dat elke treffer
met `continue` afsluit, dus een eerder signaal verhindert de latere — waardoor signaal 1 signaal 3
vrijwel volledig afdekte. Dat effect is nu kleiner:
die sterren dragen `auto_starred` en tellen niet als menselijk positief. Naar bewijskracht is de
rangorde ongeveer omgekeerd: 👎 is de enige ondubbelzinnige afwijzing, terwijl
de timeout alleen de *afwezigheid* van handeling vastlegt — "niet gezien" en "niet interessant"
zijn daarin niet te onderscheiden. Vandaag
heeft dat verschil geen gevolg, want negatieven voeden het drempeladvies niet: dat komt uitsluitend
uit de positieven. Zodra negatieven wél gewogen worden, is dit onderscheid het eerste wat telt.

Het drempeladvies is sinds 19 aug 2026 een **evidentie-tabel voor `THRESHOLD_STAR`** — de enige drempel met gevolgen (`THRESHOLD_GREEN`/`YELLOW` kleuren alleen; er wordt niets weggefilterd, alleen `MAX_FEED_ITEMS` begrenst). Per kandidaat-drempel: gesterd, daarvan in Zotero, precisie, dekking en **lift** t.o.v. het basispercentage. Maatstaf is de Zotero-match, niet de ster — die mag zichzelf niet beoordelen. De 👎's wegen mee: een drempel valt af als er op of boven die score meer artikelen zijn afgewezen dan in Zotero bewaard (sinds 25 dec 2026; daarvóór een harde vloer op de hoogste afgewezen score, waarmee één 👎 op een hoge score het advies kon blokkeren). De timeout-negatieven blijven eruit en dat wordt gemeld. Aanbeveling = laagste overgebleven drempel met lift ≥ 2,5× en ≥ 30 treffers; anders géén getal. Zie `feedreader_labels.star_threshold_report()`.

**Waarom de signalen zo zijn ingericht.** Signaal 2 (URL-match) en signaal 3 (gelezen) kunnen ongemerkt niets leveren als een lege uitkomst niet van een storing te onderscheiden is; een dood signaal dat door een buurman wordt opgevangen geeft geen alarm. Daarom lopen alle URL-vergelijkingen via `canonical_url()`, telt het drempeladvies per artikel (`dedupe_by_url()`), dragen streams een status, en zijn sterren die de pijplijn zelf zette (`auto_starred`) uitgesloten uit het advies — anders bevestigt de lus zijn eigen drempel. Een herlabelpas in `feedreader-learn.py` zet een negatief label alsnog op positief bij een Zotero-URL-treffer (alleen die richting) en markeert de regel met `relabeled_zotero_url`.

**Automatisch draaien:** de server (`feedreader-server.py`, poort 8765) draait permanent; `pipeline.py intake` en later `pipeline.py learn` draaien op vaste momenten; `inbox-drain.py` draait in `intake` mee en kan daarnaast door een bewaker op de wachtrij worden gestart. Hoe je dat met launchd inricht, en de optionele lagen (FreshRSS, Tailscale), staat in `RUNBOOK.md`.

## RSS-feeds
- RSS-feeds worden gefilterd door de feedreader; de Atom-feeds in NetNewsWire (via FreshRSS) tonen items gesorteerd op relevantiescore
- Feeds toevoegen: zet de feed-URL op een nieuwe regel in `.claude/feedreader-list.txt`
- Academische artikelen die interessant zijn: voeg ze toe aan Zotero via de browser-extensie of iOS-app → komen in `_inbox` terecht
- Niet-academische artikelen: voeg toe via Zotero Connector of de iOS share sheet — alle bronnen komen via de Zotero `_inbox` de vault in

## Back-catalog scout (`backfill-scout.py`)

De feedreader is een **flow**-instrument (`MAX_AGE_DAYS_DEFAULT = 30`; YouTube-RSS cap ~15) — de **back-catalog (stock)** van een bron is onzichtbaar. `bin/backfill-scout.py` vult die blinde vlek: het enumereert de historie van **één bron** en scoort elk item **met dezelfde methode als de feedreader** tegen het gewogen Zotero-profiel.

**Single-source (geen batch):** elke run verwerkt precies één bron. Rationale: houdt YouTube-transcript-fetches per run onder de ~30/IP-grens (met verse VPN per run → nooit `IpBlocked`), geeft controle over IP-rotatie, en is uniform over de drie brontypes.

```bash
PY=~/.local/share/uv/tools/zotero-mcp-server/bin/python3
$PY bin/backfill-scout.py --source youtube --target "Kanaalnaam" --enrich-top-n 25
$PY bin/backfill-scout.py --source podcast --target "Podcastnaam" --max-items 150
$PY bin/backfill-scout.py --source scholar --target "Achternaam"
```
`--target` = naam-substring (tegen `feedreader-list.txt`, hyphen/spatie-ongevoelig) of directe id/url.

- **youtube** — `yt-dlp --flat-playlist` enumereert; **twee-traps**: trap 1 titel-only (gratis), trap 2 transcript[:3000] voor de top-N (`--enrich-top-n`, throttled, block-aware — cache wordt niet vervuild bij IpBlocked). ⚠️-bucket = titel-only (skewt te hoog, niet-vergelijkbare schaal). yt-dlp hangt op sommige VPN-datacenter-exits → andere exit-node proberen.
- **podcast** — `feedparser` op de RSS; score = titel + show notes[:1000] (géén transcript; whisper blijft post-Go). Dunne show notes (<200) → ⚠️-bucket. Verhoog `--max-items` om voorbij de flow-dekking te komen.
- **scholar** — `feedparser` + `fetch_pure_metadata`; score = titel + abstract[:1000]. PURE-feed toont ~50 recente pubs (geen diepere historie) → **geconsolideerde per-auteur ranking**, géén dedupe.
- **Hergebruik:** laadt `feedreader-score.py` via `importlib` (hyphen → niet importeerbaar) en erft functies (`fetch_and_cache_transcript`-equivalent, `get_embeddings_for_keys`, `fetch_pure_metadata`, `strip_html`), profiel-opbouw én paden-constanten (deelt de transcript-cache). youtube/podcast deduppen tegen `score_log.jsonl` — via `fr.canonical_url()`, want `load_existing_log()` geeft sinds 16 aug 2026 identiteiten terug in plaats van ruwe URLs. yt-dlp levert geen RSS-guid, dus de canonieke URL is hier de enige berekenbare sleutelvorm; die staat ook in de set omdat `load_existing_log()` per logregel beide vormen opneemt.
- **Output:** rapport per bron naar `vault/.cache/backfill-<source>-<slug>-<datum>.md` (🟢 ≥50 / 🟡 40–49 / 🔴 rest / ⚠️). State in `.claude/backfill_state.json` (per `source:target`).
  Daarnaast een levering voor de selectielijst. Niet aangevinkt betekent "getoond, niet gekozen" en is geen afwijzing: het telt niet mee in de leerloop.
- **Privacy:** stdout = alleen een JSON-statusobject; bron-/transcripttekst wordt nooit geprint. Embeddings via het lokale Ollama-model (`maak_embedder()`), geen Anthropic-API.

## Stock-intake (back-catalog)

Naast de **flow** (nieuwe items via de feedreader) kent de vault een **stock**-as: de bronnen die al in je bibliotheek staan. Die hebben fase 2 al gehad — bewaren = impliciete Go — en hebben dus geen scoring nodig. `bin/backfill-annotated.py` selecteert de geannoteerde items (gewicht > `WEIGHT_DEFAULT`), slaat bestaande `raw/`-bundles over (idempotent) en draait `build-zotero-bundle.py` per item. Draai eerst `--dry-run` (alleen tellen) of `--limit N`, en verwerk een grote bibliotheek in delen: de wiki-motor is gebouwd voor honderden bronnen, niet voor duizenden. Externe historie (YouTube, podcast, scholar) loopt via `backfill-scout.py`, mét scoring (zie hierboven).


## Architectuurprincipes (niet onderhandelbaar)

- **Privacy-grens**: source content (volledige tekst van papers, podcasts, video's) gaat NOOIT naar de Anthropic API. Alleen JSON status-objecten en metadata mogen Claude Code bereiken vanuit de subagents.
- **Systeem vs. instance**: deze repo is **publiek** en bevat het *systeem* — code, tests, mapstructuur, configuratiesjablonen, documentatie. Alles wat van deze specifieke vault is (broninhoud in `raw/`, gegenereerde pagina's in `wiki/`, runtime-state, logs) is *instance* en blijft buiten git. Bij twijfel: instance — een publieke push is niet terug te draaien, een gitignore-regel wel. Controleer vóór elke push of er niets van de instance in de commit zit. **Gitignore en backup zijn ontkoppeld**: wat buiten git blijft, heeft een eigen back-upregel nodig — anders valt het in geen enkele backuplaag.
- **Subagent-patroon**: `build-zotero-bundle.py`, `promote-to-raw.py` en **synto** (ingest/compile/review) worden aangeroepen als lokale (sub)processen die alleen JSON-status of tellingen teruggeven. `summarize_item.py` (fase-2-previews) volgt hetzelfde patroon. Claude Code stuurt ze aan maar voert zelf geen inhoudsverwerking uit — draai-uitvoer van synto altijd naar een log, lees alleen exit-code/tellingen, nooit draft-/conceptinhoud.
- **Model van de wiki-motor**: synto (concept-extractie + schrijven) draait op het lokale model uit `vault/synto.toml` (fast=heavy, denken uit); `synto review` is de kwaliteitspoort. Wijzig het model alleen na een uitdrukkelijk besluit op basis van een vergelijking op eigen materiaal.
- **`--hd`**: vervallen op 24 dec 2026. Broninhoud gaat nooit naar een cloudmodel, ook niet na bevestiging (zie de research-skill, § 6).
- **LLM-backend**: alle AI-scripts (`summarize_item.py`, `attach-transcript.py`, `ollama-generate.py`) ondersteunen twee backends via `--backend ollama|mlx`. Default is `ollama` (localhost:11434). Stel `LLM_BACKEND=mlx` in `ResearchVault/.env` in om alle scripts op de MLX-server (localhost:8080, `mlx-community/Qwen3-8B-4bit`) te laten draaien. Een expliciete `--backend`-vlag wint altijd van de env var. Start MLX-server met: `python3 -m mlx_lm server --model mlx-community/Qwen3-8B-4bit`.
- **Zotero**: de Zotero Web API (`api.zotero.org`) is **niet het standaardgedrag** — alle scripts gebruiken by default de lokale REST API op `localhost:23119`. Web API-aanroepen vinden alleen plaats als `ZOTERO_ACCESS=web` expliciet is ingesteld. Modus via omgevingsvariabele `ZOTERO_ACCESS`: `local` (default) — localhost:23119, vereist Zotero desktop; lezen zonder authenticatie, schrijven met de lokale sleutel van `zotero-mcp authorize-local`; `auto` — start Zotero als het niet draait (anders exit 1 na de wachttijd), dan local API; `web` — api.zotero.org, headless-safe, vereist `ZOTERO_API_KEY`, `ZOTERO_LIBRARY_ID` en `ZOTERO_INBOX_KEY` (de sleutel van je `_inbox`; in deze stand wordt hij niet opgezocht, om geen extra verzoeken naar api.zotero.org te sturen) uit `.env` in de wortel van de repo. Rationale per context: een geplande keten in een ingelogde sessie zet `auto` en kan Zotero dus zelf starten; interactieve sessies gebruiken de default `local`; `web` is voor een machine zonder Zotero desktop. Alle Zotero-aanroepen lopen via `bin/zotero_api.py`. Geen andere cloud-diensten.
- **Ontwikkelsessies**: ook tijdens het schrijven of testen van nieuwe scripts gelden dezelfde privacyregels. Test nooit met echte paper-inhoud als die inhoud als tool-output in Claude's context kan komen. Gebruik synthetische testdata of alleen metadata bij ontwikkeling en debugging.

## Privacyregel: broninhoud blijft lokaal

**Noch de volledige tekst van bronnen (papers, artikelen, transcripten), noch enige door het model gegenereerde tekst op basis daarvan (samenvattingen, parafrases, afgeleide tekst) mag ooit als output van een Bash-commando in Claude's context terechtkomen.** Zodra tekst als tool-output terugkomt, is hij naar de Anthropic API gegaan — ook als de intentie was om hem alleen lokaal te verwerken.

Correcte aanpak voor het verwerken van een bron: bouw eerst de canonieke bundle met `bin/build-zotero-bundle.py` (privacy-preserving — alleen JSON-status):

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/build-zotero-bundle.py --item-key ITEMKEY
# → {"status": "ok", "path": "vault/raw/{citekey}__{itemKey}.md"}
```

Voor eigen denkwerk: `bin/promote-to-raw.py --note <pad>` → `raw/notes/` (zelfde JSON-only patroon). Beide roepen intern `fetch-fulltext.py` / synto aan; geen bron-inhoud bereikt Claude Code als tool-output. De wiki-draft ontstaat daarna op verzoek via `synto compile --concept` (draai-uitvoer naar een log, nooit conceptinhoud tonen) en de menselijke `synto review`-gate.

De oude `process_item.py`→`literature/`-tak is verwijderd: bronnen lopen uitsluitend via `build-zotero-bundle.py` → `raw/` → synto.

Correcte aanpak voor compacte samenvattingen (fase 2, 📖-items): gebruik `bin/summarize_item.py`. Zelfde privacy-patroon: de samenvatting wordt naar een lokaal bestand geschreven; alleen het pad wordt teruggegeven:

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/summarize_item.py \
  --item-key ITEMKEY \
  --type paper|youtube|podcast \
  --title "Titel" --authors "Achternaam, V." --year 2024
# → {"status": "ok", "path": "vault/.cache/_summary_ITEMKEY.md"}
```

Claude Code toont het pad; de gebruiker leest het bestand en geeft Go of No-go.

Voor losse stappen of speciale gevallen (transcripten, snapshots): gebruik `bin/fetch-fulltext.py` direct:

```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/fetch-fulltext.py ITEMKEY .cache/bestand.txt
```

**Snapshot-schoonmaak:** bij een webpagina schoont `fetch-fulltext.py` eerst het opgeslagen bestand op met **trafilatura** (`extract_article_text()`). De index van Zotero bevat de hele pagina en telt alleen als er geen bestand is. Onder 75 woorden schone tekst (`MIN_ARTIKEL_WOORDEN`, gelijk aan `MIN_WEBTEKST_WOORDEN` in `build-zotero-bundle.py`) is de bundle `leeg`; er is bewust geen terugval op de hele pagina, want menutekst en koppen van andere artikelen worden dan begrippen in de wiki. Ontbreekt trafilatura, dan levert het script een fout en geen tekst. Tests: `test_fetch_fulltext.py`. `trafilatura` moet in de zotero-mcp-venv staan (`bin/python3 -m pip install trafilatura`); pin het t.z.t. in de uv-tool-spec zodat een venv-rebuild het niet verliest.

Daarna verwerken via lokale LLM:
```bash
~/.local/share/uv/tools/zotero-mcp-server/bin/python3 bin/ollama-generate.py \
  --input .cache/bestand.txt --output raw/notes/bestand.md --prompt "..." [--backend ollama|mlx]
```

Dit geldt ook voor snapshot-HTML, VTT-transcripten en podcast-transcripten: nooit `cat` of `print` op de volledige inhoud uitvoeren als Bash-tool.

## Actieve skills
- Lees en volg `.claude/skills/SKILL.md` bij elke research-sessie.