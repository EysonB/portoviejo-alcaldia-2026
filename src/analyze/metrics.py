#!/usr/bin/env python3
"""Métricas agregadas por candidato.

Entradas:
  data/processed/comments_stance.csv
  data/processed/posts_tagged.csv  (métricas de post)

Salidas:
  data/processed/metrics_by_candidate.csv
  data/processed/metrics_summary.json  (para dashboard/notebook)

Métricas:
- share_of_voice: % de menciones de candidato (entre candidatos)
- stance: pos/neg/neu + índice neto = (pos-neg)/(pos+neg+neu)  [-1,1]
- engagement_comentarios: suma de comment_likes en menciones
- posts_engagement: cuando el post taggea al candidato → rx/cmt/shr del post

Uso:
  py -3 src/analyze/metrics.py
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMENTS = ROOT / "data" / "processed" / "comments_stance.csv"
POSTS = ROOT / "data" / "processed" / "posts_tagged.csv"
REGISTRY = ROOT / "report" / "registro_posts.csv"
OUT_CSV = ROOT / "data" / "processed" / "metrics_by_candidate.csv"
OUT_JSON = ROOT / "data" / "processed" / "metrics_summary.json"

CANDIDATE_ORDER = [
    "parraga", "munoz", "avellan", "fernandez", "pena", "navia", "guillen",
]
NAMES = {
    "parraga": "Héctor Párraga",
    "munoz": "Jaime Muñoz",
    "avellan": "Isaac Avellán",
    "fernandez": "María José Fernández",
    "pena": "Juan José Peña",
    "navia": "Mauricio Navia",
    "guillen": "Dennys Guillén",
}


def parse_rx_total(notes: str) -> int:
    m = re.search(r"rx_total=(\d+)", notes or "")
    if m:
        return int(m.group(1))
    return 0


def main() -> None:
    if not COMMENTS.exists():
        print(f"Falta {COMMENTS}")
        sys.exit(1)

    with COMMENTS.open(newline="", encoding="utf-8-sig") as f:
        comments = list(csv.DictReader(f))

    # --- conteos por candidato ---
    mention_n = Counter()
    stance_n: dict[str, Counter] = defaultdict(Counter)
    like_sum = Counter()  # engagement en comentarios que mencionan
    authors_by: dict[str, set] = defaultdict(set)

    for r in comments:
        mentions = [m for m in (r.get("candidate_mentions") or "").split(";") if m]
        if not mentions:
            continue
        likes = 0
        try:
            likes = int(float(r.get("comment_likes") or 0))
        except ValueError:
            likes = 0
        stance_map = {}
        for part in (r.get("stance_by_candidate") or "").split(";"):
            if ":" in part:
                cid, st = part.split(":", 1)
                stance_map[cid] = st
        for cid in mentions:
            mention_n[cid] += 1
            st = stance_map.get(cid, "neutral")
            stance_n[cid][st] += 1
            like_sum[cid] += likes
            a = r.get("author_hash") or r.get("author_guess") or ""
            if a:
                authors_by[cid].add(a)

    total_mentions = sum(mention_n.values()) or 1

    # --- posts por candidato ---
    posts_rx = Counter()
    posts_cmt = Counter()
    posts_shr = Counter()
    posts_n = Counter()
    if POSTS.exists():
        with POSTS.open(newline="", encoding="utf-8-sig") as f:
            posts = list(csv.DictReader(f))
        for p in posts:
            for cid in [m for m in (p.get("candidate_mentions") or "").split(";") if m]:
                posts_n[cid] += 1
                rt = (p.get("reaction_total") or "").strip()
                if rt.isdigit():
                    posts_rx[cid] += int(rt)
                else:
                    posts_rx[cid] += parse_rx_total(p.get("notes") or "")
                try:
                    posts_cmt[cid] += int(p.get("comments_count") or 0)
                except ValueError:
                    pass
                try:
                    posts_shr[cid] += int(p.get("shares_count") or 0)
                except ValueError:
                    pass

    # --- fila por candidato ---
    rows = []
    for cid in CANDIDATE_ORDER:
        m = mention_n.get(cid, 0)
        c = stance_n.get(cid, Counter())
        pos, neg, neu = c.get("pos", 0), c.get("neg", 0), c.get("neutral", 0)
        denom = pos + neg + neu
        net = (pos - neg) / denom if denom else 0.0
        rows.append({
            "candidate_id": cid,
            "candidate_name": NAMES[cid],
            "mentions": m,
            "share_of_voice": round(100.0 * m / total_mentions, 1) if m else 0.0,
            "stance_pos": pos,
            "stance_neg": neg,
            "stance_neutral": neu,
            "stance_net": round(net, 3),
            "comment_likes_sum": like_sum.get(cid, 0),
            "distinct_authors": len(authors_by.get(cid, set())),
            "posts_tagged": posts_n.get(cid, 0),
            "posts_rx_sum": posts_rx.get(cid, 0),
            "posts_comments_sum": posts_cmt.get(cid, 0),
            "posts_shares_sum": posts_shr.get(cid, 0),
        })

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # --- resumen JSON ---
    n_comments = len(comments)
    n_relevant = sum(1 for r in comments if r.get("election_relevant") == "1")
    n_with_cand = sum(1 for r in comments if (r.get("candidate_mentions") or "").strip())
    sent = Counter(r.get("sent_label") for r in comments)

    # cobertura dinámica desde el registro de selección
    coverage = "Muestra: posts de lista curada (links v2)."
    if REGISTRY.exists():
        with REGISTRY.open(newline="", encoding="utf-8-sig") as f:
            reg = list(csv.DictReader(f))
        rep = sum(int((r.get("comentarios_reportados") or 0)) for r in reg)
        cap = sum(int((r.get("comentarios_capturados") or 0)) for r in reg)
        if rep:
            coverage = (
                f"Muestra: {len(reg)} posts de links curados; {cap} de {rep} comentarios "
                f"reportados por FB capturados ({100 * cap / rep:.0f}%; el resto lo oculta FB)."
            )

    summary = {
        "n_comments_total": n_comments,
        "n_comments_election_relevant": n_relevant,
        "n_comments_with_candidate": n_with_cand,
        "n_posts": 0,
        "sentiment_all": dict(sent),
        "candidates": rows,
        "caveats": [
            "Clima en redes (no predicción electoral).",
            "Reacciones: FB expone solo algunos tipos por post; total = reaction_total o suma de r_* (notes rx_total).",
            coverage,
            "Sentimiento: léxico ES v2 (upgradable: --model RoBERTuito o --llm API con log).",
        ],
    }
    if POSTS.exists():
        with POSTS.open(newline="", encoding="utf-8-sig") as f:
            summary["n_posts"] = sum(1 for _ in csv.DictReader(f))

    OUT_JSON.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # --- tabla en consola ---
    print(f"{'candidato':22} {'menc':>5} {'SoV%':>6} {'pos':>4} {'neg':>4} {'neu':>4} {'net':>6} {'likes':>6}")
    for r in rows:
        print(
            f"{r['candidate_name'][:22]:22} {r['mentions']:>5} {r['share_of_voice']:>6.1f} "
            f"{r['stance_pos']:>4} {r['stance_neg']:>4} {r['stance_neutral']:>4} "
            f"{r['stance_net']:>+6.2f} {r['comment_likes_sum']:>6}"
        )
    print(f"\ncomentarios={n_comments} relevantes={n_relevant} con_candidato={n_with_cand}")
    print(f"→ {OUT_CSV.name} + {OUT_JSON.name}")


if __name__ == "__main__":
    main()
