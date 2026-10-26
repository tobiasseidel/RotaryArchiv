"""Gutachten: sitzt die Box auf ihrem Text? (PP4-Nachpruefung, Vorstufe Phase 5)

Die erste Zufallsstichprobe kam mit dem Urteil zurueck, dass die meisten
Boxen mit falscher Ground Truth **falsch angeordnet** waren (Beispiel: ein
Artefakt der Nachbarseite am Seitenrand). Damit steht eine Frage vor dem
Textabgleich, nicht an der Score-Schwelle:

    Sitzt die Box auf ihrem Text?

Dieser Bogen testet genau das -- **ohne** die eigene Regel vorwegzunehmen:
weder die gemessenen Werte (Breite, Hoehe, Randabstand) noch das Ergebnis des
nachtraeglich ueberlegten Geometriefilters stehen in der Seite. Die Urteile
kommen blind zustande, und erst danach werden sie gegen die Regel gerechnet.
Aus dem Zusammenspiel der beiden Urteile pro Zeile entsteht die Zahl, die fuer
die Abnahme fehlt:

===================================  ==================================
Box ``sitzt`` + GT ``falsch``        echter Fund (die Kennzahlen nennen
                                     ihn Fehlalarm)
Box ``falsch angeordnet`` + GT       kein Fund -- die Box trug keinen
``falsch``                           Zeilentext, die GT ist dort nicht
                                     definiert
===================================  ==================================

Gezogen wird pro **Box**, nicht pro Einheit: dieselbe Box dreimal zu
beurteilen, kostet Zeit und sagt nichts Neues. Die 27 Boxen der ersten
Stichprobe (Quelle 7, 40 Einheiten, nur ``label 0``) sind ausgeschlossen --
der Bogen zeigt also ausschliesslich noch nie beurteilte Stellen.

Es wird nichts gespeichert und nichts gesendet. Die Zaehlleiste am Kopf
rechnet mit, der Knopf daneben legt die Urteile als JSON in die
Zwischenablage, damit die Auswertung beim Menschen landet.

Aufruf::

    venv/Scripts/python -m scripts.poc_textverify.gutachten
    venv/Scripts/python -m scripts.poc_textverify.gutachten --fp 24 --tp 12

Liest ``phase3/phase3.json`` und je Seite ``<seite>/words.json`` +
``<seite>/page.jpg``; schreibt ``gutachten.html`` nebst
``gutachten/<seite>_<box>_uebersicht.png``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw

from scripts.poc_textverify.phase3 import (
    CACHE_DIR,
    OUT_DIR,
    context_html,
    esc,
    gt_hint,
    sample_flagged,
    unit_flagged,
)

# Die erste Stichprobe (22.10.2026): ihre Boxen gelten als beurteilt.
BEURTEILTE_STICHPROBE = {"seed": 7, "n": 40, "only_fp": True}

# Seitenansicht: so breit steht sie in der Tabelle. Der rote Rahmen ist die
# BBox aus words.json, massstabsgerecht auf das verkleinerte Seitenbild.
UEBERSICHT_BREITE = 440
RAHMEN = (220, 0, 60)


def box_groups(
    records: Sequence[dict],
    *,
    method: str,
    margin: float,
    label: int,
) -> dict[tuple[int, int], list[dict]]:
    """Markierte Einheiten nach Boxen gruppiert.

    Args:
        label: ``0`` = Box gilt als sauber (daraus kommt die Fehlalarmquote),
            ``1`` = enthaelt einen gepflanzten Fehler.
    """
    groups: dict[tuple[int, int], list[dict]] = {}
    for record in sorted(
        records, key=lambda r: (r["page"], r["bbox_id"], r.get("i", 0))
    ):
        if record["label"] != label:
            continue
        if not unit_flagged(record["methods"][method], margin):
            continue
        groups.setdefault((record["page"], record["bbox_id"]), []).append(record)
    return groups


def sample_boxes(
    records: Sequence[dict],
    *,
    method: str,
    margin: float,
    label: int,
    n: int,
    seed: int,
    exclude: frozenset[tuple[int, int]] | set[tuple[int, int]] = frozenset(),
) -> list[dict]:
    """Zufallsstichprobe **distinkter** Boxen, je Box die erste Einheit.

    ``exclude`` nimmt bereits beurteilte Boxen aus dem Pool -- sonst misst
    der Bogen dasselbe Material wie die erste Stichprobe und haelt es fuer
    neu.
    """
    groups = box_groups(records, method=method, margin=margin, label=label)
    pool = [key for key in groups if key not in exclude]
    if not pool:
        return []
    rng = random.Random(seed)
    picks = sorted(rng.sample(pool, min(n, len(pool))))
    return [groups[key][0] for key in picks]


def page_overview(
    page_dir: Path,
    bbox_id: int,
    out_dir: Path,
    *,
    width: int = UEBERSICHT_BREITE,
) -> str | None:
    """Seitenansicht mit markierter Box.

    Rueckgabe ist der Dateiname relativ zum Ausgabeordner (``<name>.png``),
    ``None`` wenn Seite oder Box nicht vorliegen -- der Bogen laesst die
    Spalte dann leer, statt ein Bild zu erfinden.
    """
    words_path = page_dir / "words.json"
    image_path = page_dir / "page.jpg"
    if not words_path.exists() or not image_path.exists():
        return None
    meta = json.loads(words_path.read_text(encoding="utf-8"))
    box = next(
        (
            entry.get("bbox_px_page")
            for entry in meta.get("bboxes", [])
            if entry.get("bbox_id") == bbox_id
        ),
        None,
    )
    if not box or len(box) != 4:
        return None
    try:
        with Image.open(image_path) as opened:
            image = opened.convert("RGB")
    except OSError:
        return None

    scale = width / image.width
    thumb = image.resize((width, max(1, round(image.height * scale))), Image.LANCZOS)
    x0, y0, x1, y1 = (float(v) * scale for v in box)
    draw = ImageDraw.Draw(thumb)
    draw.rectangle(
        [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)],
        outline=RAHMEN,
        width=2,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{page_dir.name}_{bbox_id}_uebersicht.png"
    thumb.save(out_dir / name)
    return name


def _zeile(
    *,
    number: int,
    record: dict,
    method: str,
    overview: str | None,
    img_prefix: str,
) -> str:
    """Eine Gutachtszeile: Bild, Kontext, alle Lesarten, zwei Urteile."""
    unit = record["unit"]
    label = record["label"]
    kind = {"mismatch": "Zeichen", "missing": "fehlt", "extra": "zu oft"}.get(
        unit["kind"], unit["kind"]
    )
    art = "Fehlalarm (laut Etikett)" if not label else "gepflanzter Fehler"
    suchwort = unit["candidate"] or unit["tess"] or ""

    bild = record["images"].get(method) or ""
    vergleich = (
        f"<a href='{esc(bild)}'><img class='cmp' src='{esc(bild)}' "
        f"loading='lazy' alt='Vergleichsbild'></a>"
        if bild
        else "<span class='muted'>kein Bild</span>"
    )
    seitenblick = (
        f"<img class='seit' src='{esc(f'{img_prefix}/{overview}')}' "
        f"loading='lazy' alt='Seitenansicht mit Box'>"
        if overview
        else "<span class='muted'>kein Seitenbild</span>"
    )

    urteil_box = (
        f"<label><input type='radio' name='b{number}' value='sitzt'> sitzt</label>"
        f"<label><input type='radio' name='b{number}' value='falsch'> "
        "falsch angeordnet</label>"
        f"<label><input type='radio' name='b{number}' value='unklar'> unklar</label>"
    )
    if label:
        # Bei gepflanzten Fehlern ist "stimmt die GT?" von der Konstruktion
        # her beantwortet -- die Frage wuerde nur den Rahmen fuellen.
        urteil_gt = "<span class='muted'>entf&auml;llt (gepflanzter Fehler)</span>"
        gt_hinweis = "0"
    else:
        urteil_gt = (
            f"<label><input type='radio' name='g{number}' value='stimmt'> "
            "stimmt</label>"
            f"<label><input type='radio' name='g{number}' value='falsch'> "
            "falsch</label>"
            f"<label><input type='radio' name='g{number}' value='unklar'> "
            "unklar</label>"
        )
        gt_hinweis = "1"

    return (
        f"<tr data-nr='{number}' data-page='{record['page']}' "
        f"data-bbox='{record['bbox_id']}' data-label='{label}' "
        f"data-gt='{gt_hinweis}'>"
        f"<td class='nr'>{number}</td>"
        f"<td>{record['page']} / {record['bbox_id']}</td>"
        f"<td class='muted'>{esc(art)}<br><span class='muted'>{esc(kind)}</span></td>"
        f"<td>{seitenblick}</td>"
        f"<td class='ctx'>{context_html(record.get('box_text', ''), suchwort)}</td>"
        f"<td><code>{esc(unit['candidate'])}</code></td>"
        f"<td><code>{esc(unit['tess'])}</code></td>"
        f"<td><code>{esc(gt_hint(unit))}</code></td>"
        f"<td>{vergleich}</td>"
        f"<td class='urteil'>{urteil_box}</td>"
        f"<td class='urteil'>{urteil_gt}</td>"
        "</tr>"
    )


def render_review(
    *,
    records: Sequence[dict],
    method: str,
    margin: float,
    seed: int,
    n_fp: int,
    n_tp: int,
    pages_root: Path = OUT_DIR,
    out_dir: Path | None = None,
    img_prefix: str = "gutachten",
    exclude: set[tuple[int, int]] | None = None,
) -> str:
    """Gutachtens-Bogen: frische Boxen, zwei Urteile je Zeile, Blind-Test.

    Args:
        exclude: Boxen, die als bereits beurteilt gelten. ``None`` = die
            erste Stichprobe (``BEURTEILTE_STICHPROBE``) wird selbst gezogen.
    """
    out_dir = out_dir or (OUT_DIR / img_prefix)

    if exclude is None:
        frueher = sample_flagged(
            records,
            method=method,
            margin=margin,
            n=BEURTEILTE_STICHPROBE["n"],
            seed=BEURTEILTE_STICHPROBE["seed"],
            only_fp=BEURTEILTE_STICHPROBE["only_fp"],
        )
        beurteilt = {(r["page"], r["bbox_id"]) for r in frueher}
    else:
        beurteilt = set(exclude)

    picks: list[dict] = []
    for label, anzahl, quelle in ((0, n_fp, seed), (1, n_tp, seed + 1)):
        picks.extend(
            sample_boxes(
                records,
                method=method,
                margin=margin,
                label=label,
                n=anzahl,
                seed=quelle,
                exclude=beurteilt,
            )
        )
    picks.sort(key=lambda r: (r["page"], r["bbox_id"]))

    rows: list[str] = []
    for number, record in enumerate(picks, 1):
        overview = page_overview(
            pages_root / str(record["page"]), record["bbox_id"], out_dir
        )
        rows.append(
            _zeile(
                number=number,
                record=record,
                method=method,
                overview=overview,
                img_prefix=img_prefix,
            )
        )

    return "".join(
        [
            "<!doctype html><html lang='de'><head><meta charset='utf-8'>",
            f"<title>Gutachten {esc(method)} / Margin {margin:g}</title>",
            "<style>",
            "body{font:14px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:1400px;"
            "color:#1b1b1b;padding:0 1rem}",
            "table{border-collapse:collapse;margin:1rem 0;width:100%}",
            "th,td{border:1px solid #d5d5d5;padding:.3rem .5rem;text-align:left;vertical-align:top}",
            "thead th{background:#f0f0f0}",
            "code{background:#f4f4f4;padding:0 .25rem}",
            "mark{background:#ffe9a8;padding:0 .1rem}",
            ".ctx{font-size:13px;max-width:24em}",
            ".nr{width:2em;text-align:right}",
            ".cmp{image-rendering:pixelated;width:440px;max-width:100%;"
            "border:1px solid #ccc}",
            ".seit{width:220px;max-width:100%;border:1px solid #ccc}",
            ".urteil label{display:block;white-space:nowrap}",
            ".muted{color:#777}",
            ".zaehl{font-size:15px;padding:.4rem .6rem;background:#f4f4f4;"
            "border:1px solid #ddd;margin:.5rem 0}",
            ".knopf{font-size:13px;padding:.3rem .6rem;margin:0 .4rem .5rem 0;"
            "cursor:pointer}",
            "#export{width:100%;height:6rem;font:12px/1.4 monospace}",
            "</style></head><body>",
            "<h1>Gutachten: sitzt die Box auf ihrem Text?</h1>",
            f"<p class='muted'>Variante {esc(method)}, Margin {margin:g}, "
            f"Quelle {seed}. Gezogen pro <b>Box</b> (nicht pro Einheit); die "
            f"{len(beurteilt)} bereits beurteilten Boxen sind ausgeschlossen, "
            "alles hier ist neu. Zwei Urteile je Zeile: "
            "<b>Box</b> = liegt die Umrandung auf dem Text, umfasst sie genau "
            "eine Zeile, bleibt sie im Satzspiegel? <b>GT</b> = stimmt die als "
            "sauber geltende Ground Truth mit dem Scan ueberein (wie in der "
            "ersten Stichprobe). Wo beide vorliegen, entsteht daraus, wie viele "
            "der &laquo;Fehlalarme&raquo; echte Funde sind. "
            "<b>Die gemessenen Boxwerte und der Geometriefilter stehen bewusst "
            "nicht in diesem Bogen</b> -- die Urteile sollen unabhaengig von "
            "ihrer Regel zustande kommen.</p>",
            "<div class='zaehl' id='zaehl'>Noch nichts gewaehlt.</div>",
            "<button class='knopf' id='kopieren' type='button'>"
            "Ergebnis in die Zwischenablage kopieren (JSON)</button>",
            "<button class='knopf' id='reset' type='button'>Zuruecksetzen</button>",
            "<textarea id='export' hidden readonly></textarea>",
            "<table><thead><tr><th>#</th><th>Seite / BBox</th><th>Etikett</th>"
            "<th>Seite (Box rot)</th>"
            "<th>Kontext</th>"
            "<th>Kandidatin</th><th>Tesserat</th><th>GT</th>"
            "<th>Vergleichsbild</th>"
            "<th>Urteil Box</th><th>Urteil GT</th></tr></thead><tbody>",
            *rows,
            "</tbody></table>",
            "<script>",
            "const zaehl=document.getElementById('zaehl');",
            "const feld=document.getElementById('export');",
            "function zeilen(){return Array.from(document.querySelectorAll('tbody tr'));}",
            "function wert(tr,p){",
            '  const c=tr.querySelector("input[name=\'"+p+tr.dataset.nr+"\']:checked");',
            "  return c?c.value:null;}",
            "function daten(){return zeilen().map(tr=>({",
            "  nr:+tr.dataset.nr,page:+tr.dataset.page,bbox:+tr.dataset.bbox,",
            "  label:+tr.dataset.label,box:wert(tr,'b'),",
            "  gt:tr.dataset.gt==='1'?wert(tr,'g'):null}));}",
            "function tally(){",
            "  const rs=zeilen();",
            "  const b={sitzt:0,falsch:0,unklar:0},g={stimmt:0,falsch:0,unklar:0};",
            "  let bn=0,gn=0,gmax=0,beide=0,echt=0,irrel=0;",
            "  rs.forEach(tr=>{",
            "    const bv=wert(tr,'b'); if(bv){bn++;b[bv]++;}",
            "    if(tr.dataset.gt==='1'){gmax++;",
            "      const gv=wert(tr,'g'); if(gv){gn++;g[gv]++;}",
            "      if(bv&&gv){beide++;",
            "        if(gv==='falsch'&&bv==='sitzt')echt++;",
            "        if(gv==='falsch'&&bv==='falsch')irrel++;}}});",
            "  const t=[];",
            "  t.push('Box: '+bn+' von '+rs.length+' -- '+b.sitzt+' sitzt, '",
            "    +b.falsch+' falsch angeordnet, '+b.unklar+' unklar.');",
            "  if(gmax)t.push('GT: '+gn+' von '+gmax+' -- '+g.stimmt+' stimmt, '",
            "    +g.falsch+' falsch, '+g.unklar+' unklar.');",
            "  if(beide)t.push('beide Urteile ('+beide+'): '+echt",
            "    +' echte Funde (GT falsch, Box sitzt), '+irrel",
            "    +' ohne Fund (GT falsch, Box falsch angeordnet).');",
            "  zaehl.textContent=(bn+gn===0)?'Noch nichts gewaehlt.':t.join(' ');}",
            "document.addEventListener('change',tally);",
            "document.getElementById('kopieren').addEventListener('click',()=>{",
            "  const text=JSON.stringify(daten());",
            "  feld.hidden=false; feld.value=text;",
            "  const ok=()=>{zaehl.textContent='JSON kopiert ('+text.length",
            "    +' Zeichen) -- oder unten markieren und kopieren.';};",
            "  if(navigator.clipboard&&navigator.clipboard.writeText){",
            "    navigator.clipboard.writeText(text).then(ok,()=>{feld.select();});}",
            "  else{feld.select();}});",
            "document.getElementById('reset').addEventListener('click',()=>{",
            '  document.querySelectorAll("input[type=radio]").forEach(i=>i.checked=false);',
            "  tally();});",
            "tally();",
            "</script>",
            "</body></html>",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.poc_textverify.gutachten",
        description="Frische Boxen beurteilen: sitzt die Box auf ihrem Text?",
    )
    parser.add_argument("--json", type=Path, default=CACHE_DIR / "phase3.json")
    parser.add_argument("--fp", type=int, default=24, help="frische saubere Boxen")
    parser.add_argument("--tp", type=int, default=12, help="Boxen mit Fund")
    parser.add_argument("--seed", type=int, default=23, help="Zufallsquelle")
    parser.add_argument("--method", choices=("A", "B", "C"), default="B")
    parser.add_argument(
        "--margin", type=float, default=None, help="Standard: Margin aus dem JSON"
    )
    parser.add_argument("--out", type=Path, default=OUT_DIR / "gutachten.html")
    parser.add_argument(
        "--bilder",
        type=Path,
        default=None,
        help="Ordner der Seitenansichten (Default: <ordner-von --out>/gutachten)",
    )
    parser.add_argument(
        "--pages",
        type=Path,
        default=OUT_DIR,
        help="Ordner mit <seite>/page.jpg und words.json",
    )
    args = parser.parse_args(argv)

    if not args.json.exists():
        print(f"  fehlt: {args.json} -- erst phase3.py ausfuehren")
        return 1
    payload = json.loads(args.json.read_text(encoding="utf-8"))
    margin = (
        args.margin
        if args.margin is not None
        else payload["config"].get("margin", 0.02)
    )
    bilder = args.bilder or (args.out.parent / "gutachten")
    text = render_review(
        records=payload["records"],
        method=args.method,
        margin=margin,
        seed=args.seed,
        n_fp=args.fp,
        n_tp=args.tp,
        pages_root=args.pages,
        out_dir=bilder,
        img_prefix=Path(os.path.relpath(bilder, args.out.parent)).as_posix(),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(f"Gutachten: {args.out}")
    print(f"Bilder:    {bilder}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
