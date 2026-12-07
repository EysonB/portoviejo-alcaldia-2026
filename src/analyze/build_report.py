#!/usr/bin/env python3
"""Genera report/informe_clima_fb.md desde datos procesados."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMENTS = ROOT / "data" / "processed" / "comments_stance.csv"
POSTS = ROOT / "data" / "raw" / "manual" / "posts_raw.csv"
REGISTRY = ROOT / "report" / "registro_posts.csv"
EVAL = ROOT / "data" / "eval" / "eval_summary.json"
OUT = ROOT / "report" / "informe_clima_fb.md"

NAMES = {
    "parraga": "Héctor Párraga (Somos Manabas)",
    "munoz": "Jaime Muñoz (ADN)",
    "avellan": "Isaac Avellán (La Unidad Despega)",
    "fernandez": "María José Fernández (Caminantes)",
    "pena": "Juan José Peña (Unidos Somos Más)",
    "navia": "Mauricio Navia (Gente Nueva)",
    "guillen": "Dennys Guillén (EXU/D)",
}
ORDER = ["parraga", "guillen", "fernandez", "pena", "munoz", "navia", "avellan"]


def rx(p: dict) -> int:
    rt = (p.get("reaction_total") or "").strip()
    if rt.isdigit():
        return int(rt)
    m = re.search(r"rx_total=(\d+)", p.get("notes") or "")
    if m:
        return int(m.group(1))
    s = 0
    for k in ("r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry"):
        v = (p.get(k) or "").strip()
        if v.isdigit():
            s += int(v)
    return s


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.1f}%" if d else "—"


def date_short(s: str) -> str:
    m = re.search(r"(\d{1,2}) de (\w+)", s or "")
    if m:
        return f"{m.group(1)} {m.group(2)[:3]}"
    return (s or "")[:16]


def main() -> None:
    rows = list(csv.DictReader(COMMENTS.open(encoding="utf-8-sig")))
    posts = list(csv.DictReader(POSTS.open(encoding="utf-8-sig")))

    # cobertura desde el registro (dinámico, no hardcodeado)
    reported = captured = 0
    if REGISTRY.exists():
        reg = list(csv.DictReader(REGISTRY.open(encoding="utf-8-sig")))
        reported = sum(int((r.get("comentarios_reportados") or 0)) for r in reg)
        captured = sum(int((r.get("comentarios_capturados") or 0)) for r in reg)

    # gate del clasificador (si el gold set ya fue eval)
    ev = json.loads(EVAL.read_text(encoding="utf-8")) if EVAL.exists() else None

    per: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        for part in (r.get("stance_by_candidate") or "").split(";"):
            if not part or ":" not in part:
                continue
            cid, st = part.split(":", 1)
            per[cid][st] += 1

    mention: Counter = Counter()
    for r in rows:
        for m in {x for x in (r.get("candidate_mentions") or "").split(";") if x}:
            mention[m] += 1
    total_m = sum(mention.values()) or 1

    sent = Counter(r.get("sent_label") for r in rows)
    rel = [r for r in rows if r.get("election_relevant") == "1"]
    sent_rel = Counter(r.get("sent_label") for r in rel)
    n_cand = sum(1 for r in rows if r.get("candidate_mentions"))

    L: list[str] = []
    A = L.append
    A("# Clima en Facebook — Elecciones a Alcaldía de Portoviejo 2026")
    A("")
    A(f"*Generado: {datetime.now().strftime('%Y-%m-%d %H:%M')} · Periodismo de datos · no es predicción electoral*")
    A("")
    A("## 1. Qué se midió")
    A("")
    A("| | |")
    A("|---|---|")
    A(f"| Posts en Facebook | **{len(posts)}** (medios, influencers y candidatos) |")
    if reported:
        cov = f"{captured} capturados, {pct(captured, reported)} de {reported} reportados por FB"
    else:
        cov = "reportados FB no disponibles"
    A(f"| Comentarios | **{len(rows)}** limpios ({cov}) |")
    A(f"| Relevantes a la elección | **{len(rel)}** ({pct(len(rel), len(rows))}) |")
    A(f"| Con mención a candidato | **{n_cand}** |")
    A("| Ventana | posts sep–nov 2026 (campaña oficial 12–26 nov) |")
    A("")
    A(
        "**Método:** extracción Playwright de enlaces curados; postura con léxico español "
        "+ reglas de mención (`config/keywords.yaml`). Solo agregados, sin identidad de comentaristas."
    )
    A("")
    A("## 2. ¿Cómo afecta la campaña en Facebook?")
    A("")
    A("### Sentimiento global (n=%d)" % len(rows))
    A("")
    A("| Tono | n | % |")
    A("|------|---|---|")
    A(f"| Positivo | {sent['pos']} | {pct(sent['pos'], len(rows))} |")
    A(f"| Neutral | {sent['neutral']} | {pct(sent['neutral'], len(rows))} |")
    A(f"| Negativo | {sent['neg']} | {pct(sent['neg'], len(rows))} |")
    A("")
    A("### Solo comentarios de la elección (n=%d)" % len(rel))
    A("")
    A("| Tono | n | % |")
    A("|------|---|---|")
    A(f"| Positivo | {sent_rel['pos']} | {pct(sent_rel['pos'], len(rel))} |")
    A(f"| Neutral | {sent_rel['neutral']} | {pct(sent_rel['neutral'], len(rel))} |")
    A(f"| Negativo | {sent_rel['neg']} | {pct(sent_rel['neg'], len(rel))} |")
    A("")
    neg_rel_pct = pct(sent_rel["neg"], len(rel))
    if ev is not None:
        wgd = ev.get("weighted_gold_dist_pct") or {}
        ci_neg = ev.get("ci95_neg_pct") or [0, 0]
        ci_r = ev.get("ci95_recall_neg") or [0, 0]
        prec_neg = (ev.get("weighted", {}).get("per_class", {}).get("neg", {}) or {}).get("precision", 0)
        est_line = (
            f"El clasificador mide **{neg_rel_pct}** de negatividad; la estimación ponderada del gold "
            f"(n_gold={ev.get('n_gold')}, 1 anotador) es **~{wgd.get('neg', 0):.1f}% "
            f"(IC95 {ci_neg[0]:.1f}–{ci_neg[1]:.1f})**. El {neg_rel_pct} **no es un mínimo**: "
            f"la precisión neg del clasificador es {prec_neg:.2f} (incluye falsos positivos)."
        )
    if ev is None:
        lectura = (
            f"> **Lectura:** la conversación electoral en FB es **mayoritariamente positiva** "
            f"(apoyo/movilización); negatividad medida {neg_rel_pct}. "
            f"**Validación del clasificador: PENDIENTE** (gold set de 200 sin anotar) — "
            f"hasta que `eval_classifier.py` apruebe el gate (recall(neg) ≥ 0.5) "
            f"**no afirmar** \"casi sin negatividad\"."
        )
    elif ev.get("headline_negatividad_permitida"):
        lectura = (
            f"> **Lectura:** la conversación electoral en FB es **mayoritariamente positiva** "
            f"(apoyo/movilización) con baja negatividad. **Gate aprobado** "
            f"(recall(neg) ponderado={ev.get('recall_neg')}, IC95 {ci_r[0]:.2f}–{ci_r[1]:.2f}). {est_line}"
        )
    else:
        lectura = (
            f"> **Lectura:** el clasificador mide mayoría positiva, pero **NO afirmar \"casi sin negatividad\"**: "
            f"**gate RECHAZADO** — recall(neg) ponderado={ev.get('recall_neg')} "
            f"(IC95 {ci_r[0]:.2f}–{ci_r[1]:.2f}) < 0.5: no detecta suficiente negatividad. {est_line}"
        )
    A(lectura)
    A("")
    A("## 3. ¿A quién se menciona y con qué postura?")
    A("")
    A("| Candidato | Menciones | SoV | Pos | Neg | Neu | Índice neto |")
    A("|-----------|----------:|----:|----:|----:|----:|------------:|")
    for cid in ORDER:
        c = per.get(cid, Counter())
        m = mention.get(cid, 0)
        pos, neg, neu = c.get("pos", 0), c.get("neg", 0), c.get("neutral", 0)
        den = pos + neg + neu
        net = (pos - neg) / den if den else 0.0
        A(f"| {NAMES[cid]} | {m} | {pct(m, total_m)} | {pos} | {neg} | {neu} | **{net:+.2f}** |")
    A("")
    A("**Índice neto** = (pos − neg) / total menciones, en [−1, +1].")
    A("")
    if ev is not None and not ev.get("headline_negatividad_permitida"):
        ci_r = ev.get("ci95_recall_neg") or [0, 0]
        A(
            "> ⚠️ **Índice neto y postura por candidato: NO validados.** "
            f"El gate del clasificador fue rechazado (recall(neg) ponderado={ev.get('recall_neg')}, "
            f"IC95 {ci_r[0]:.2f}–{ci_r[1]:.2f}). Se muestran *n* y dirección **descriptiva**, "
            "no cifras validadas. No citar estos netos como resultado confirmado."
        )
        A("")
    A("### Hallazgos")
    A("")
    pg = mention.get("parraga", 0)
    gg = mention.get("guillen", 0)
    A(
        f"1. **Concentración:** Párraga ({pct(pg, total_m)}) + Guillén ({pct(gg, total_m)}) "
        f"= ~{pct(pg + gg, total_m)} de todas las menciones."
    )
    # netos calculados (no hardcodeados)
    nets = []
    for cid in ORDER:
        c = per.get(cid, Counter())
        pos, neg, neu = c.get("pos", 0), c.get("neg", 0), c.get("neutral", 0)
        den = pos + neg + neu
        if den >= 10:
            nets.append(((pos - neg) / den, cid))
    if nets:
        all_pos = all(n > 0 for n, _ in nets)
        A(
            "2. **Todos los netos son positivos** — ningún candidato con clima negativo en esta muestra."
            if all_pos
            else "2. Hay candidatos con neto ≤ 0 — revisar fila a fila."
        )
        top = max(nets)
        bot = min(nets)
        name_top = NAMES[top[1]].split(" (")[0]
        name_bot = NAMES[bot[1]].split(" (")[0]
        A(
            f"3. **{name_top}** tiene el neto más alto ({top[0]:+.2f}, n≥10); "
            f"**{name_bot}** el más bajo ({bot[0]:+.2f})."
        )
    else:
        A("2. Sin volumen suficiente por candidato para netos (n≥10).")
        A("3. —")
    A("4. **Mención ≠ intención de voto.** Son comentarios en posts de terceros, no encuesta.")
    A("")
    A("## 4. Posts de mayor engagement (contexto)")
    A("")
    A("| Página | Reacciones | Comentarios | Fecha |")
    A("|--------|----------:|------------:|-------|")
    for p in sorted(posts, key=rx, reverse=True)[:8]:
        d = date_short(p.get("post_date") or "")
        A(f'| {(p.get("page_name") or "")[:36]} | {rx(p)} | {p.get("comments_count") or ""} | {d} |')
    A("")
    A("## 5. Limitaciones (leer antes de citar)")
    A("")
    A("1. **No es predicción electoral** — clima en redes, no encuesta ni proyección de votos.")
    if reported:
        A(f"2. **Muestra sesgada:** posts de lista curada; {captured}/{reported} comentarios reportados por FB capturados ({pct(captured, reported)}).")
    else:
        A("2. **Muestra sesgada:** posts de lista curada; cobertura parcial de comentarios (FB oculta histórico).")
    A("3. **Rango de edad no disponible:** FB no publica demografía de comentaristas; Insights solo para páginas propias. *No se estimó edad.*")
    estado_eval = (
        f"Gate aprobado (recall(neg) ponderado={ev.get('recall_neg')})"
        if (ev and ev.get("headline_negatividad_permitida"))
        else (f"Gate RECHAZADO (recall(neg) ponderado={ev.get('recall_neg')}) — no titularizar baja negatividad"
              if ev else "gold set de 200 sin anotar; gate pendiente")
    )
    n_qc = sum(1 for r in rows if (r.get("qc_flag") or "").strip())
    A(f"4. **Sentimiento por léxico ES** (reglas + diccionario), no modelo transformer; posible error en ironía/slang. Validación: {estado_eval}.")
    A("5. **Criterio del gold set:** se etiquetó **tono general del comentario** (pos/neg/neutral), **no** la postura hacia un candidato; la interpretación de \"negativo\" depende de esa definición. Un solo anotador y kappa no calculado → el techo del clasificador no está medido; la postura por candidato (`stance_by_candidate`) **no** está validada por el gold.")
    A(f"6. **Calidad de texto:** {n_qc} comentarios con `qc_flag` (truncados FB/basura de teclado) — conservados y marcados, no excluidos; ver `data/processed/comments_clean.csv`.")
    A("7. **Reacciones del post:** FB solo muestra algunos tipos en aria; total = `reaction_total` o suma de `r_*`.")
    A("8. **Likes de comentario** no expuestos en el DOM → no se usan como peso.")
    A("9. **Autores:** solo hash (`author_hash`), sin identidad; no se publican ni se envían a modelos.")
    A("10. Posts con fechas anteriores a la campaña (sep–oct) incluidos como contexto.")
    A("")
    A("## 6. Cómo regenerar")
    A("")
    A("```powershell")
    A("# 1) scraping (si hay links nuevos)")
    A("py -3 src/collect/scrape_posts.py data/raw/manual/links_v2.txt --comments-only --top-comments 0 --max-comments 350 --headless")
    A("# 2) análisis")
    A("py -3 scripts/run_analysis.ps1")
    A("# 3) validación del clasificador (tras anotar el gold set)")
    A("py -3 src/analyze/build_goldset.py --force   # solo para regenerar la hoja")
    A("py -3 src/analyze/eval_classifier.py")
    A("```")
    A("")
    A("**Archivos:** `data/processed/metrics_by_candidate.csv` · `metrics_summary.json` · `comments_stance.csv` · `dashboard/index.html`")
    A("")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(L), encoding="utf-8")
    print(f"OK {OUT} ({len(L)} líneas)")


if __name__ == "__main__":
    main()
