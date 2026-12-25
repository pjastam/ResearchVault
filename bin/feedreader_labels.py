"""
feedreader_labels.py — Labellogica van de leerloop
===================================================
Pure functies over logregels uit ``score_log.jsonl``. Geen I/O, geen netwerk,
alleen stdlib — zodat de tests op een kale CI-runner draaien, net als
``feedreader_fetch.py`` en ``feedreader_identity.py``.

**Waarom deze module bestaat.** De labellus zat in ``feedreader-learn.py``, en dat
bestand draagt een hyphen en is dus niet importeerbaar. Daardoor was de kern van
de leerloop de enige onteste laag van de pijplijn — en precies daar kan een
signaal dood blijven zonder dat iemand het merkt.

**Wat de auto-ster-markering repareert.** ``feedreader-score.py`` zet elk item met
score ≥ ``THRESHOLD_STAR`` in de star-queue; ``feedreader-learn.py`` sterrt die in
FreshRSS en haalt in *dezelfde run* de gesterde set weer op, waarna de labellus ze
als positief labelt. Vrijwel alle positieven komen zo uit de ster, en vrijwel
al die sterren liggen op of boven de drempel. Het drempeladvies rust dan
grotendeels op zelfbevestiging en komt niet toevallig uit op ongeveer de drempel
die het al had.

De labels worden **niet** vernietigd — de gesterde stream is gecapt op 1.000 items
en dat is niet terug te draaien. Ze worden gemarkeerd en uitgesloten uit het advies.
"""

from feedreader_identity import canonical_url

# Kandidaat-drempels voor het THRESHOLD_STAR-advies.
STAR_CANDIDATES = tuple(range(40, 91, 5))

# Hoeveel beter dan willekeurig een drempel minimaal moet zijn voordat hij
# aanbevolen wordt. Bewust arbitrair, maar expliciet arbitrair: het volledige
# lift-verloop wordt eronder getoond zodat de keuze te overrulen is. 2,5× is
# gekozen omdat lage drempels een lift van weinig meer dan 1× halen —
# dat is niet te onderscheiden van willekeurig sterren.
STAR_LIFT_TARGET = 2.5

# Onder dit aantal Zotero-treffers boven de drempel is de schatting te dun voor
# een getal. Liever geen advies dan valse precisie.
MIN_HITS_FOR_ADVICE = 30

# De ster-drempel die gold vóór logregels een eigen `star_threshold` gingen dragen
# (19 aug 2026). Van 29 apr tot die datum stond THRESHOLD_STAR op 70. Deze waarde
# hoort NOOIT mee te bewegen met de levende drempel: hij beschrijft een afgesloten
# periode. Verhoog je THRESHOLD_STAR, dan verandert hier niets.
HISTORIC_AUTOSTAR_THRESHOLD = 70


def apply_skips(entries, skips):
    """Markeert logregels die expliciet zijn afgewezen (👎).

    Hebben skip én logregel een identity, dan telt alleen die; mist een van beide
    er een (regels van vóór 16 aug 2026), dan telt de canonieke URL. Dat is nodig
    voor podcastfeeds die bij elke aflevering dezelfde showpagina als link geven:
    op de URL zou één 👎 de hele show raken. Een skip zónder identity waarvan de URL
    bij meer dan één identity hoort, wordt daarom niet toegepast maar teruggegeven
    met ``meerduidig: True``.

    Geeft ``(aantal_gemarkeerd, niet_gematchte_skips)`` terug. Die tweede bestaat
    omdat de skip-queue onvoorwaardelijk geleegd wordt: zonder dit verdwijnt een
    👎 dat nergens op past geruisloos, en ziet de uitvoerregel eruit als een
    rustige dag.
    """
    gezocht = []
    for skip in skips:
        ident, cu = skip.get("identity"), canonical_url(skip.get("url", ""))
        if ident or cu:
            gezocht.append([skip, (ident, cu), False])  # [skip, (identity, url), geraakt]

    per_url = {}
    zonder_identity = {cu for _, (ident, cu), _ in gezocht if not ident}
    if zonder_identity:
        for entry in entries:
            cu = canonical_url(entry.get("url", ""))
            if cu in zonder_identity and entry.get("identity"):
                per_url.setdefault(cu, set()).add(entry["identity"])

    count = 0
    for entry in entries:
        e_ident, e_cu = entry.get("identity"), canonical_url(entry.get("url", ""))
        if not (e_ident or e_cu):
            continue
        for paar in gezocht:
            ident, cu = paar[1]
            if not ident and len(per_url.get(cu, ())) > 1:
                paar[0]["meerduidig"] = True
                continue
            if (ident == e_ident) if (ident and e_ident) else bool(cu and cu == e_cu):
                paar[2] = True
                if not entry.get("skipped"):
                    entry["skipped"] = True
                    count += 1
                break
    ongematcht = [paar[0] for paar in gezocht if not paar[2]]
    return count, ongematcht


def mark_auto_starred(entries, star_urls, fallback_threshold=HISTORIC_AUTOSTAR_THRESHOLD):
    """Markeert logregels die de pijplijn zélf gesterd heeft.

    Twee bronnen van bewijs, in deze volgorde:

    * **de star-queue van deze run** — hard bewijs: wíj hebben hem gesterd;
    * **de vuistregel** "gesterd én score ≥ de drempel die op deze regel staat" —
      het vangnet voor regels waarvan het queue-bewijs niet (meer) bestaat.

    De vuistregel leest ``star_threshold`` van de regel zélf, niet de levende
    ``THRESHOLD_STAR``. Dat is de kern: een regel wordt beoordeeld met de drempel
    die tóén gold. Zou hij de huidige waarde lezen, dan zou elke verhoging de
    betekenis van bestaande regels veranderen — handmatige sterren in de band
    [oude drempel, nieuwe drempel) zouden als zelfbevestiging gaan gelden, en die
    band groeit bij elke volgende verhoging. Bevriezen op één constante lost dat
    niet op; dan schuift de fout alleen naar de andere kant.

    ``fallback_threshold`` geldt uitsluitend voor regels zónder dat veld. Die
    dateren per definitie van vóór 19 aug 2026, toen de drempel op 70 stond.

    De vuistregel is een gemeten benadering, geen zekerheid. Vrijwel geen gesterde
    logregel ligt onder de drempel; handmatig sterren
    laat een andere verdeling achter dan dat. Ze blijft nodig zolang het
    queue-bewijs verloren kan gaan — zie de append-semantiek van de star-queue.

    Eenrichting en idempotent: markeert alleen, verwijdert nooit. Regels met een
    expliciete afwijzing (``skipped``) worden overgeslagen — een 👎 blokkeert alle
    latere signalen.

    Geeft het aantal nieuw gemarkeerde regels terug.
    """
    canon = {canonical_url(u) for u in star_urls}
    canon.discard("")
    count = 0
    for entry in entries:
        if entry.get("skipped") or entry.get("auto_starred"):
            continue
        url = canonical_url(entry.get("url", ""))
        uit_queue = bool(url) and url in canon
        drempel_toen = entry.get("star_threshold")
        if drempel_toen is None:
            drempel_toen = fallback_threshold
        historisch = (
            entry.get("starred_in_freshrss") is True
            and (entry.get("score") or 0) >= drempel_toen
        )
        if uit_queue or historisch:
            entry["auto_starred"] = True
            count += 1
    return count


def split_positives(entries):
    """Splitst de positieven in menselijk oordeel en zelfbevestiging.

    Geeft ``(echt, auto)`` terug. Alleen ``echt`` hoort in het drempeladvies: een
    advies dat op auto-sterren rust, adviseert de drempel die het al had.

    Een expliciet afgewezen regel (``skipped``) telt in geen van beide — het 👎
    wint van elk afgeleid signaal, ook van een ster die je met de hand zette.
    """
    echt, auto = [], []
    for entry in entries:
        if entry.get("skipped"):
            continue
        if entry.get("added_to_zotero") is not True:
            continue
        (auto if entry.get("auto_starred") else echt).append(entry)
    return echt, auto


def star_threshold_report(rows, candidates=STAR_CANDIDATES,
                          lift_target=STAR_LIFT_TARGET,
                          min_hits=MIN_HITS_FOR_ADVICE):
    """Evidentie-tabel voor `THRESHOLD_STAR`: wat levert elke drempel op?

    **Positief is de Zotero-match (`zotero_hit`), niet de ster.** De ster mag
    zichzelf niet beoordelen — precies de circulariteit die op 19 aug 2026 uit de
    leerloop is gehaald. Elke rij is één artikel (ontdubbeld), met
    `score`, `zotero_hit` en eventueel `skipped`.

    Drie grootheden per kandidaat-drempel:

    * **precisie** — welk deel van wat je zou sterren, belandde in Zotero;
    * **dekking** — welk deel van alles wat in Zotero belandde, zou je sterren;
    * **lift** — precisie gedeeld door het basispercentage. 1,0 betekent: niet te
      onderscheiden van willekeurig sterren.

    De 👎-signalen wegen mee tegen de Zotero-treffers: een drempel valt af als er
    op of boven die score meer artikelen zijn afgewezen dan bewaard (`valt_af`). Een
    vloer op de hoogste afgewezen score zou één 👎 op een hoge score het hele advies
    laten blokkeren.

    De timeout-negatieven doen hier bewust *niet* aan mee. Hun scoreverdeling ligt
    vrijwel over die van de positieven heen:
    "genegeerd" betekent overwegend "niet gezien", niet "niet interessant". Ze
    zijn bovendien zo talrijk dat ze het enige informatieve signaal zouden
    overstemmen. De aanroeper hoort dat te melden in plaats van ze stil weg te
    laten.

    Geeft een dict met `basisrate`, `totaal`, `treffers_totaal`,
    `rijen` (per drempel) en `advies` + `reden`.
    """
    totaal = len(rows)
    treffers_totaal = sum(1 for r in rows if r.get("zotero_hit"))
    basisrate = treffers_totaal / totaal if totaal else 0.0

    tabel = []
    for drempel in candidates:
        boven = [r for r in rows if r.get("score", 0) >= drempel]
        treffers = sum(1 for r in boven if r.get("zotero_hit"))
        afgewezen = sum(1 for r in boven if r.get("skipped"))
        precisie = treffers / len(boven) if boven else 0.0
        tabel.append({
            "drempel":  drempel,
            "gesterd":  len(boven),
            "treffers": treffers,
            "afgewezen": afgewezen,
            "precisie": precisie,
            "dekking":  treffers / treffers_totaal if treffers_totaal else 0.0,
            "lift":     precisie / basisrate if basisrate else 0.0,
            "valt_af":  afgewezen > treffers,
        })

    advies, reden = _kies_drempel(tabel, lift_target, min_hits,
                                  treffers_totaal, basisrate)
    return {
        "basisrate":       basisrate,
        "totaal":          totaal,
        "treffers_totaal": treffers_totaal,
        "rijen":           tabel,
        "advies":          advies,
        "reden":           reden,
    }


def _kies_drempel(tabel, lift_target, min_hits, treffers_totaal, basisrate):
    """De laagste niet-afgevallen drempel die de lift én het minimum aantal haalt.

    De láágste, niet de beste: elke stap hoger kost dekking, en een gemiste ster
    is goedkoop omdat er niets wordt weggefilterd — het item staat gewoon in de
    gesorteerde feed. Zodra de lift gehaald is, is verder verhogen alleen nog
    verlies.
    """
    if not treffers_totaal or not basisrate:
        return None, "geen enkele Zotero-treffer in het logboek; niets om op te ijken"

    met_lift = [r for r in tabel if r["lift"] >= lift_target]
    haalbaar = [r for r in met_lift if not r["valt_af"]]
    if met_lift and not haalbaar:
        return None, ("bij elke drempel die de lift haalt, zijn er meer artikelen "
                      "afgewezen dan bewaard")
    if not haalbaar:
        return None, (f"geen enkele drempel haalt een lift van {lift_target}× — "
                      f"de score onderscheidt hier te weinig")

    genoeg = [r for r in haalbaar if r["treffers"] >= min_hits]
    if not genoeg:
        beste = max(haalbaar, key=lambda r: r["treffers"])
        return None, (f"te weinig treffers boven de drempel ({beste['treffers']} < {min_hits}); "
                      f"de schatting is te dun voor een getal")

    keuze = min(genoeg, key=lambda r: r["drempel"])
    return keuze["drempel"], (f"laagste drempel met lift ≥ {lift_target}× "
                              f"en ≥ {min_hits} treffers")
