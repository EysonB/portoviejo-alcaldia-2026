#!/usr/bin/env python3
"""Construye el gold set estratificado para validar el clasificador de sentimiento.

- Muestreo estratificado por sent_label (predicción léxica v1) con
  SOBREMUESTREO de 'neutral' (la clase más grande y más ruidosa).
- 200 filas por defecto, de las cuales 50 quedan marcadas para el 2º anotador.
- `sampling_prob` por fila = n_muestreada_h / N_h (para ponderar el eval).

Salidas (en data/eval/):
  goldset_annotacion.csv  — HOJA A CIEGAS: texto + qc_flag (marcas de calidad,
                            sin excluir nada) + columnas de anotación. NO
                            contiene predicciones (para no sesgar al anotador).
  goldset_claves.csv      — claves internas: row_id, stratum, sampling_prob,
                            sent_v1 (predicción al momento de muestrear), etc.
  goldset_rubrica.txt     — instrucciones de anotación.

Si existe una anotación ya hecha, NO la pisa salvo --force.

Uso:
  py -3 src/analyze/build_goldset.py [--n 200] [--overlap 50] [--seed 42] [--force]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data" / "processed" / "comments_stance.csv"
OUT = ROOT / "data" / "eval"

VALID = {"pos", "neg", "neutral"}

RUBRICA = """\
GOLD SET — Sentimiento general en comentarios de Facebook (Portoviejo EE 2026)
=============================================================================
Para cada comentario (solo texto, sin autor ni página), escriba en `sent_gold`
UNA de estas etiquetas, en minúsculas:

  pos      Apoyo, elogio, entusiasmo, optimismo o respaldo hacia el candidato
           o la política/electoral que describe. Ej.: "María José Fernández
           nuestra alcaldesa", "el mejor preparado", "mi voto por él".
  neg      Crítica, rechazo, insulto, desaprobación, miedo o ironía/burla
           hacia el candidato o el proceso. Ej.: "otro ladrón",
           "no sirve", "jajaja este payaso", "promesas de siempre".
  neutral  Sin juicio: saludos, datos/información, dudas, stickers textualizados,
           mensajes mixtos sin postura clara, o texto sobre otras cosas.
           Ej.: "gracias", "¿cuándo es el debate?", "yo soy de Portoviejo".

Reglas:
- Etiquete el SENTIDO del texto, no las palabras sueltas. Si hay ironía clara
  ("ah sí, un ángel"), use la etiqueta del sentido (aquí casi siempre neg).
- Mezcla de apoyo y crítica sin predominio → neutral.
- Si el texto es ilegible o quedó basura de UI → neutral.
- En `sent_gold_2` solo rellene las filas con anotador2=1 (segundo anotador;
  50 filas, servirá para medir acuerdo entre anotadores).

Columna qc_flag (marcadores de calidad — NO excluir, solo contexto):
- truncado_fb: Facebook cortó el comentario con "…". Anote por lo VISIBLE;
  si el fragmento no da para juzgar → neutral.
- basura_letra / basura_digito / latin_ext / mencion_sola: teclado basura o
  solo una mención. Si no hay sentido que juzgar → neutral.
- Vacío = texto normal.

NO consulte las predicciones del clasificador (están fuera de esta hoja).
"""


def row_id_of(post_url: str, text: str) -> str:
    return hashlib.sha1(f"{post_url}\n{text}".encode("utf-8")).hexdigest()[:12]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200, help="total de filas (default 200)")
    ap.add_argument("--overlap", type=int, default=50, help="filas para 2º anotador (default 50)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--force", action="store_true", help="pisa anotación existente")
    args = ap.parse_args()

    if not SRC.exists():
        print(f"Falta {SRC} — corre sentiment.py primero")
        sys.exit(1)

    OUT.mkdir(parents=True, exist_ok=True)
    anot = OUT / "goldset_annotacion.csv"
    if anot.exists() and not args.force:
        existing = list(csv.DictReader(anot.open(newline="", encoding="utf-8-sig")))
        if any((r.get("sent_gold") or "").strip() for r in existing):
            print(f"Ya hay anotación en {anot.name} — usa --force para regenerar (borra lo anotado).")
            sys.exit(1)

    with SRC.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("comments_stance.csv vacío")
        sys.exit(1)

    # estratos por predicción v1
    strata: dict[str, list[int]] = {"pos": [], "neg": [], "neutral": []}
    for i, r in enumerate(rows):
        lab = (r.get("sent_label") or "neutral").strip()
        if lab not in strata:
            lab = "neutral"
        strata[lab].append(i)

    # objetivo: sobremuestrear neutral (~45%), resto a partes iguales
    frac = {"neutral": 0.45, "pos": 0.275, "neg": 0.275}
    target = {k: int(round(args.n * frac[k])) for k in strata}
    take = {k: min(target[k], len(strata[k])) for k in strata}
    # reparto del faltante (si algún estrato no alcanza)
    falta = args.n - sum(take.values())
    while falta > 0:
        cap = {k: len(strata[k]) - take[k] for k in take}
        cands = sorted(cap, key=lambda k: cap[k], reverse=True)
        moved = False
        for k in cands:
            if cap[k] > 0 and falta > 0:
                take[k] += 1
                falta -= 1
                moved = True
        if not moved:
            break

    rng = random.Random(args.seed)
    picked: list[tuple[str, int, float]] = []  # (stratum, idx, prob)
    for k, n_h in take.items():
        idxs = sorted(strata[k])[: len(strata[k])]
        sample = rng.sample(idxs, n_h) if n_h < len(idxs) else list(idxs)
        prob = n_h / len(strata[k]) if strata[k] else 0.0
        picked.extend((k, i, prob) for i in sample)
    rng.shuffle(picked)
    if len(picked) > args.n:
        picked = picked[: args.n]

    # overlap 2º anotador
    overlap_idx = set(rng.sample(range(len(picked)), min(args.overlap, len(picked))))

    anot_rows, clave_rows = [], []
    for n, (stratum, i, prob) in enumerate(picked, start=1):
        r = rows[i]
        gid = f"G{n:03d}"
        text = r.get("comment_text") or ""
        anot_rows.append({
            "gold_id": gid,
            "comment_text": text,
            "qc_flag": (r.get("qc_flag") or "").strip(),
            "sent_gold": "",
            "sent_gold_2": "",
            "anotador2": "1" if (n - 1) in overlap_idx else "0",
        })
        clave_rows.append({
            "gold_id": gid,
            "row_id": row_id_of(r.get("post_url") or "", text),
            "post_url": r.get("post_url") or "",
            "stratum": stratum,
            "sampling_prob": f"{prob:.6f}",
            "sent_v1": (r.get("sent_label") or "").strip(),
            "candidate_mentions": r.get("candidate_mentions") or "",
            "election_relevant": r.get("election_relevant") or "",
        })

    # delimiter=';' + BOM → Excel (es) abre bien con doble clic y acentos OK
    with anot.open("w", newline="", encoding="utf-8-sig") as out:
        w = csv.DictWriter(out, fieldnames=["gold_id", "comment_text", "qc_flag", "sent_gold", "sent_gold_2", "anotador2"], delimiter=";")
        w.writeheader()
        w.writerows(anot_rows)
    with (OUT / "goldset_claves.csv").open("w", newline="", encoding="utf-8-sig") as out:
        w = csv.DictWriter(out, fieldnames=list(clave_rows[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(clave_rows)
    (OUT / "goldset_rubrica.txt").write_text(RUBRICA, encoding="utf-8")

    dist = {k: sum(1 for s, _, _ in picked if s == k) for k in take}
    print(f"OK gold set n={len(picked)} (seed={args.seed}) → {anot.name}")
    print(f"  estratos (muestra): {dist}")
    print(f"  población: {{{', '.join(f'{k}: {len(v)}' for k, v in strata.items())}}}")
    print(f"  overlap 2º anotador: {len(overlap_idx)} filas (anotador2=1)")
    print("  anotar en goldset_annotacion.csv siguiendo goldset_rubrica.txt")
    print("  luego: py -3 src/analyze/eval_classifier.py")


if __name__ == "__main__":
    main()
