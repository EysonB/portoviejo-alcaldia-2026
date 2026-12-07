#!/usr/bin/env python3
"""Evalúa el clasificador de sentimiento contra el gold set anotado.

- Cruza data/eval/goldset_claves.csv + goldset_annotacion.csv (sent_gold).
- Por defecto re-clasifica cada texto con el clasificador ACTUAL
  (sentiment.score_lexicon v2). Con --pred-file usa un archivo externo
  (p. ej. comments_stance.csv con sent_source=llm) unido por row_id.
- Reporta: matriz de confusión, precisión/recall/F1 por clase, exactitud,
  versión ponderada (peso = 1/sampling_prob, corrige el muestreo estratificado;
  es la PRINCIPAL), bootstrap 2000 reps con IC95% para recall(neg) y la
  negatividad poblacional, baseline v1 (sent_v1) y kappa si hay 2º anotador.
- GATE: recall(neg) PONDERADO < 0.5 → en eval_summary.json queda
  headline_negatividad_permitida = false (no usar titular "casi sin negatividad").

Salida: stdout + data/eval/eval_summary.json

Uso:
  py -3 src/analyze/eval_classifier.py [--pred-file ruta.csv]
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "data" / "eval"
CLAVES = EVAL / "goldset_claves.csv"
ANOT = EVAL / "goldset_annotacion.csv"
SUMMARY = EVAL / "eval_summary.json"

VALID = ("pos", "neg", "neutral")


def _read_csv(path: Path) -> list[dict]:
    """Lee CSV de Excel de forma tolerante: UTF-8 con BOM → cp1252 (ANSI);
    delimitador ';' o ',' automático (detectado en el header)."""
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    header = text.splitlines()[0] if text else ""
    delim = ";" if header.count(";") >= header.count(",") else ","
    return list(csv.DictReader(text.splitlines(), delimiter=delim))


def load_gold() -> list[dict]:
    if not CLAVES.exists() or not ANOT.exists():
        print("Falta gold set — corre build_goldset.py y anota goldset_annotacion.csv")
        sys.exit(1)
    anot_all = _read_csv(ANOT)
    claves = {r["gold_id"]: r for r in _read_csv(CLAVES)}
    n_invalid = 0
    out = []
    for a in anot_all:
        k = claves.get(a.get("gold_id") or "")
        if not k:
            continue
        gold = (a.get("sent_gold") or "").strip().lower()
        if gold not in VALID:
            n_invalid += 1
            continue
        out.append({
            "gold_id": a["gold_id"],
            "gold": gold,
            "gold2": (a.get("sent_gold_2") or "").strip().lower(),
            "anotador2": (a.get("anotador2") or "") == "1",
            "text": a.get("comment_text") or "",
            "row_id": k.get("row_id") or "",
            "sampling_prob": float(k.get("sampling_prob") or 1) or 1.0,
            "sent_v1": (k.get("sent_v1") or "").strip().lower(),
        })
    print(f"gold cargado: {len(out)} etiquetas válidas de {len(anot_all)} filas"
          + (f" ({n_invalid} inválidas/vacías omitidas)" if n_invalid else ""))
    return out


def metrics(pairs: list[tuple[str, str]], weights: list[float] | None = None) -> dict:
    """pairs = [(gold, pred)]; weights opcional (ponderado)."""
    n = len(pairs)
    if n == 0:
        return {}
    wsum = sum(weights) if weights else float(n)
    conf = {g: {p: 0.0 for p in VALID} for g in VALID}
    for i, (g, p) in enumerate(pairs):
        if p not in VALID:
            p = "neutral"
        conf[g][p] += weights[i] if weights else 1.0
    per = {}
    for c in VALID:
        tp = conf[c][c]
        fn = sum(conf[c][p] for p in VALID if p != c)
        fp = sum(conf[g][c] for g in VALID if g != c)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[c] = {"precision": prec, "recall": rec, "f1": f1, "soportes": tp + fn}
    acc = sum(conf[c][c] for c in VALID) / wsum
    return {"n": n, "accuracy": acc, "per_class": per,
            "confusion": {g: {p: conf[g][p] for p in VALID} for g in VALID}}


def cohen_kappa(pairs: list[tuple[str, str]]) -> tuple[float, float]:
    """(acuerdo_crudo, kappa) entre anotador 1 y 2 en filas overlap."""
    n = len(pairs)
    if n == 0:
        return 0.0, 0.0
    agree = sum(1 for a, b in pairs if a == b) / n
    pa = {c: sum(1 for a, _ in pairs if a == c) / n for c in VALID}
    pb = {c: sum(1 for _, b in pairs if b == c) / n for c in VALID}
    pe = sum(pa[c] * pb[c] for c in VALID)
    kappa = (agree - pe) / (1 - pe) if pe < 1 else 1.0
    return agree, kappa


def fmt_metrics(m: dict) -> str:
    lines = [f"n={m['n']}  exactitud={m['accuracy']:.3f}"]
    lines.append("clase       P     R    F1   soporte")
    for c in VALID:
        p = m["per_class"][c]
        lines.append(f"  {c:<9} {p['precision']:.3f} {p['recall']:.3f} {p['f1']:.3f}  {p['soportes']:.0f}")
    lines.append("matriz (filas=gold, cols=pred: pos neg neu):")
    for g in VALID:
        row = m["confusion"][g]
        lines.append(f"  {g:<8} {row['pos']:5.0f} {row['neg']:5.0f} {row['neutral']:5.0f}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred-file", help="CSV con row_id,sent_label (modelo externo/llm)")
    args = ap.parse_args()

    rows = load_gold()
    if not rows:
        print("Gold set sin anotaciones válidas (sent_gold vacío). Anota goldset_annotacion.csv primero.")
        sys.exit(1)

    # predicciones
    if args.pred_file:
        pred = {}
        with open(args.pred_file, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                rid = (r.get("row_id") or "").strip()
                if rid:
                    pred[rid] = (r.get("sent_label") or "").strip().lower()
        pairs = [(r["gold"], pred.get(r["row_id"], "neutral")) for r in rows]
        source = args.pred_file
    else:
        from sentiment import score_lexicon
        pairs = [(r["gold"], score_lexicon(r["text"])[1]) for r in rows]
        source = "sentiment.py (actual)"

    weights = [1.0 / r["sampling_prob"] for r in rows]
    m_raw = metrics(pairs)
    m_w = metrics(pairs, weights)
    # baseline v1 guardado al muestrear
    m_v1 = metrics([(r["gold"], r["sent_v1"] or "neutral") for r in rows])

    # acuerdo entre anotadores (overlap)
    ov = [(r["gold"], r["gold2"]) for r in rows if r["anotador2"] and r["gold2"] in VALID]
    agree, kappa = cohen_kappa(ov)

    # GATE sobre el recall PONDERADO (estimación poblacional honesta)
    recall_neg_w = m_w["per_class"]["neg"]["recall"]
    recall_neg_raw = m_raw["per_class"]["neg"]["recall"]
    gate_ok = recall_neg_w >= 0.5
    gate_msg = 'PERMITE titular "casi sin negatividad"' if gate_ok else 'VETO: NO usar titular "casi sin negatividad"'

    # --- bootstrap (estimación + IC95%) ---
    rng = random.Random(42)
    n = len(pairs)
    triples = [(g, p, w) for (g, p), w in zip(pairs, weights)]
    b_recall: list[float] = []
    b_negpct: list[float] = []
    for _ in range(2000):
        sample = [triples[rng.randrange(n)] for _ in range(n)]
        den = sum(w for g, _, w in sample if g == "neg")
        num = sum(w for g, p, w in sample if g == "neg" and p == "neg")
        b_recall.append(num / den if den else 0.0)
        tot = sum(w for _, _, w in sample)
        b_negpct.append(sum(w for g, _, w in sample if g == "neg") / tot if tot else 0.0)

    def ci95(vals: list[float]) -> tuple[float, float]:
        s = sorted(vals)
        lo = s[max(0, int(0.025 * len(s)))]
        hi = s[min(len(s) - 1, int(0.975 * len(s)))]
        return lo, hi

    ci_recall = ci95(b_recall)
    ci_negpct = ci95(b_negpct)

    # distribución gold ponderada (estima proporción poblacional)
    wgd = {c: sum(w for (g, _), w in zip(pairs, weights) if g == c) for c in VALID}
    wgd_total = sum(wgd.values()) or 1.0
    wgd_pct = {c: 100.0 * wgd[c] / wgd_total for c in VALID}

    print("=" * 62)
    print(f"EVAL clasificador de sentimiento — fuente: {source}")
    print("=" * 62)
    print("[PONDERADO por 1/sampling_prob — estimación poblacional (principal)]")
    print(fmt_metrics(m_w))
    print("\n[sin ponderar — diagnóstico sobre la muestra estratificada]")
    print(fmt_metrics(m_raw))
    print("\n[baseline v1 guardado en claves]")
    print(fmt_metrics(m_v1))
    if ov:
        print(f"\n2º anotador: n={len(ov)}  acuerdo={agree:.3f}  kappa={kappa:.3f}")
    else:
        print("\n2º anotador: no calculado (sin sent_gold_2) — techo del clasificador no medido")
    print(f"\nDistribución gold ponderada (población): "
          f"pos={wgd_pct['pos']:.1f}%  neg={wgd_pct['neg']:.1f}%  neutral={wgd_pct['neutral']:.1f}%")
    print(f"  negatividad poblacional est.: {wgd_pct['neg']:.1f}%  "
          f"(IC95 {100 * ci_negpct[0]:.1f}–{100 * ci_negpct[1]:.1f})")
    print(f"  recall(neg) ponderado: {recall_neg_w:.3f}  "
          f"(IC95 {ci_recall[0]:.3f}–{ci_recall[1]:.3f});  sin ponderar: {recall_neg_raw:.3f}")
    print(f"\nGATE recall(neg) ponderado={recall_neg_w:.3f} → {gate_msg}")

    summary = {
        "source": source,
        "n_gold": len(rows),
        "n_anotadores": 2 if ov else 1,
        "label_definition": "Tono general del comentario (pos/neg/neutral), no postura hacia candidato.",
        "weighted": m_w,
        "unweighted": m_raw,
        "baseline_v1": m_v1,
        "weighted_gold_dist_pct": {c: round(v, 2) for c, v in wgd_pct.items()},
        "bootstrap": {"reps": 2000, "seed": 42},
        "recall_neg": round(recall_neg_w, 4),
        "recall_neg_unweighted": round(recall_neg_raw, 4),
        "ci95_recall_neg": [round(ci_recall[0], 4), round(ci_recall[1], 4)],
        "ci95_neg_pct": [round(100 * ci_negpct[0], 2), round(100 * ci_negpct[1], 2)],
        "annotator2": {"n": len(ov), "agreement": round(agree, 3), "kappa": round(kappa, 3)},
        "headline_negatividad_permitida": gate_ok,
    }
    EVAL.mkdir(parents=True, exist_ok=True)
    SUMMARY.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n→ {SUMMARY}")


if __name__ == "__main__":
    main()
