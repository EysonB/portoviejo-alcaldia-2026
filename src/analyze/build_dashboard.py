#!/usr/bin/env python3
"""Genera dashboard/index.html desde metrics_summary.json (sin dependencias web)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUMMARY = ROOT / "data" / "processed" / "metrics_summary.json"
OUT = ROOT / "dashboard" / "index.html"


def bar(pct: float, color: str = "#2563eb") -> str:
    return (
        f'<div class="bar"><div class="fill" style="width:{pct:.1f}%;background:{color}"></div>'
        f'<span>{pct:.1f}%</span></div>'
    )


def net_bar(net: float) -> str:
    # -1..1 → ancho 0..100 con centro en 50
    w = (net + 1) / 2 * 100
    color = "#16a34a" if net > 0 else "#dc2626" if net < 0 else "#9ca3af"
    return (
        f'<div class="netbar"><div class="netfill" style="width:{w:.1f}%;background:{color}"></div>'
        f'<span>{net:+.2f}</span></div>'
    )


def main() -> None:
    s = json.loads(SUMMARY.read_text(encoding="utf-8"))
    cands = sorted(s["candidates"], key=lambda c: -c["mentions"])
    sent = s.get("sentiment_all", {})

    # gate del clasificador (gold set), si existe
    eval_path = ROOT / "data" / "eval" / "eval_summary.json"
    gate_li = ""
    if eval_path.exists():
        ev = json.loads(eval_path.read_text(encoding="utf-8"))
        ok = ev.get("headline_negatividad_permitida")
        ci_r = ev.get("ci95_recall_neg") or [0, 0]
        wgd = (ev.get("weighted_gold_dist_pct") or {}).get("neg", 0)
        ci_neg = ev.get("ci95_neg_pct") or [0, 0]
        gate_li = (
            f"<li><b>Gate sentimiento (ponderado):</b> recall(neg)={ev.get('recall_neg')} "
            f"(IC95 {ci_r[0]:.2f}–{ci_r[1]:.2f}) "
            f"({'aprobado' if ok else 'RECHAZADO'} — "
            f"{'sí' if ok else 'NO'} se puede titularizar \"casi sin negatividad\"; "
            f"negatividad poblacional del gold ~{wgd:.1f}% "
            f"(IC95 {ci_neg[0]:.1f}–{ci_neg[1]:.1f}); n_gold={ev.get('n_gold')})</li>"
        )
        if not ok:
            gate_li += (
                "<li><b>Índice neto por candidato: NO validado</b> — el gate fue rechazado; "
                "la tabla de postura es descriptiva, no un resultado confirmado.</li>"
            )

    rows = []
    for c in cands:
        rows.append(
            f"""<tr>
  <td>{c['candidate_name']}</td>
  <td>{c['mentions']}</td>
  <td>{bar(c['share_of_voice'])}</td>
  <td>{c['stance_pos']}</td>
  <td>{c['stance_neg']}</td>
  <td>{c['stance_neutral']}</td>
  <td>{net_bar(c['stance_net'])}</td>
  <td>{c['distinct_authors']}</td>
</tr>"""
        )

    total = s["n_comments_total"] or 1
    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Portoviejo EE 2026 — Clima en redes</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 960px; color: #111; }}
  h1 {{ font-size: 1.4rem; }} h2 {{ font-size: 1.1rem; margin-top: 2rem; }}
  .cards {{ display: flex; gap: 1rem; flex-wrap: wrap; }}
  .card {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 1rem 1.2rem; min-width: 140px; }}
  .card b {{ font-size: 1.5rem; display: block; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 0.9rem; }}
  th, td {{ border-bottom: 1px solid #e2e8f0; padding: 0.5rem 0.4rem; text-align: left; }}
  th {{ background: #f1f5f9; }}
  .bar {{ background: #e2e8f0; border-radius: 4px; height: 18px; position: relative; min-width: 80px; }}
  .fill {{ height: 100%; border-radius: 4px; }}
  .bar span, .netbar span {{ position: absolute; right: 6px; top: 0; font-size: 0.75rem; line-height: 18px; color: #334155; }}
  .netbar {{ background: #e2e8f0; border-radius: 4px; height: 18px; position: relative; min-width: 80px; }}
  .netfill {{ height: 100%; border-radius: 4px; }}
  .caveats {{ font-size: 0.8rem; color: #64748b; margin-top: 2rem; }}
  .caveats li {{ margin-bottom: 0.3rem; }}
</style>
</head>
<body>
<h1>Portoviejo · Elecciones seccionales 29-nov-2026 — Clima en Facebook</h1>
<p class="muted">Periodismo de datos · muestra exploratoria (no es predicción electoral)</p>

<div class="cards">
  <div class="card"><b>{s['n_posts']}</b>posts analizados</div>
  <div class="card"><b>{s['n_comments_total']}</b>comentarios</div>
  <div class="card"><b>{s['n_comments_with_candidate']}</b>con candidato</div>
  <div class="card"><b>{sent.get('pos', 0)}</b>sent. positivo</div>
  <div class="card"><b>{sent.get('neg', 0)}</b>sent. negativo</div>
  <div class="card"><b>{sent.get('neutral', 0)}</b>neutral</div>
</div>

<h2>Menciones y postura por candidato</h2>
<table>
  <thead>
    <tr>
      <th>Candidato</th><th>Menciones</th><th>Share of voice</th>
      <th>Pos</th><th>Neg</th><th>Neu</th><th>Índice neto</th><th>Autores</th>
    </tr>
  </thead>
  <tbody>
{chr(10).join(rows)}
  </tbody>
</table>

<h2>Cómo leer</h2>
<ul>
  <li><b>Share of voice</b>: % de las menciones de candidato que caen en cada uno.</li>
  <li><b>Índice neto</b>: (pos − neg) / total menciones, en [−1, +1].</li>
  <li>Solo agregados; sin identidad de comentaristas.</li>
</ul>

<ul class="caveats">
{chr(10).join(f'<li>{c}</li>' for c in s.get('caveats', []))}
  {gate_li}
  <li>Generado desde data/processed/metrics_summary.json</li>
</ul>
</body>
</html>"""

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
