#!/usr/bin/env python3
"""Importa captura manual (posts/comments) a CSV canónico con validación.

Uso:
  python manual_import.py posts  <archivo_lleno.csv>
  python manual_import.py comments <archivo_lleno.csv>
  python manual_import.py init          # crea plantillas si faltan

Valida columnas obligatorias y normaliza candidate_mentions (pipe-separated).
No requiere PyYAML: los IDs de candidato se aceptan libres pero se reportan
si no coinciden con config/candidates.yaml (si PyYAML está disponible).
"""

from __future__ import annotations

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "manual"
CONFIG = ROOT / "config"

POSTS_COLS = [
    "page_name", "page_category", "post_url", "post_date", "message_snippet",
    "candidate_mentions", "r_like", "r_love", "r_wow", "r_haha", "r_sorry",
    "r_angry", "comments_count", "shares_count", "captured_by", "captured_at",
    "notes",
]
COMMENTS_COLS = [
    "post_url", "comment_date", "comment_text", "comment_likes",
    "candidate_target", "sentiment_hint", "captured_by", "captured_at", "notes",
]
INT_COLS_POSTS = [
    "r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry",
    "comments_count", "shares_count",
]
INT_COLS_COMMENTS = ["comment_likes"]

CANONICAL_POSTS = RAW / "posts_raw.csv"
CANONICAL_COMMENTS = RAW / "comments_raw.csv"


def load_known_candidate_ids() -> set[str] | None:
    try:
        import yaml  # type: ignore
    except ImportError:
        return None
    path = CONFIG / "candidates.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {c["id"] for c in data.get("candidates", [])}


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def validate_rows(rows: list[dict], required: list[str], int_cols: list[str],
                  label: str) -> list[str]:
    errors: list[str] = []
    if not rows:
        errors.append(f"{label}: archivo sin filas de datos.")
        return errors
    header = list(rows[0].keys())
    missing = [c for c in required if c not in header]
    if missing:
        errors.append(f"{label}: faltan columnas: {', '.join(missing)}")
        return errors
    for i, row in enumerate(rows, start=2):
        for col in required:
            if col in int_cols:
                continue
            if col in ("notes", "sentiment_hint", "captured_at", "captured_by"):
                continue
            if not (row.get(col) or "").strip():
                errors.append(f"{label} fila {i}: columna vacía '{col}'")
        for col in int_cols:
            val = (row.get(col) or "").strip()
            if val == "":
                continue
            try:
                int(val)
            except ValueError:
                errors.append(f"{label} fila {i}: '{col}' no es entero: {val!r}")
        url = (row.get("post_url") or "").strip()
        if url and not (url.startswith("http://") or url.startswith("https://")):
            errors.append(f"{label} fila {i}: post_url no es URL válida")
    return errors


def check_candidate_ids(rows: list[dict], col: str) -> list[str]:
    known = load_known_candidate_ids()
    if known is None:
        return ["(PyYAML no instalado — se omite validación de candidate IDs)"]
    warnings: list[str] = []
    for i, row in enumerate(rows, start=2):
        raw = (row.get(col) or "").strip()
        if not raw:
            continue
        for token in raw.replace(";", "|").split("|"):
            tid = token.strip().lower()
            if tid and tid not in known:
                warnings.append(
                    f"fila {i}: candidate ID desconocido {tid!r} "
                    f"(válidos: {', '.join(sorted(known))})"
                )
    return warnings


def append_rows(src: Path, dst: Path, cols: list[str],
                int_cols: list[str], label: str) -> None:
    rows = read_csv(src)
    errors = validate_rows(rows, cols, int_cols, label)
    if errors:
        print("ERRORES DE VALIDACIÓN — no se importó nada:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    id_col = "candidate_mentions" if "candidate_mentions" in cols else "candidate_target"
    for w in check_candidate_ids(rows, id_col):
        print(f"  AVISO: {w}")

    new_file = not dst.exists()
    dst.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with dst.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        for row in rows:
            if not (row.get("captured_at") or "").strip():
                row["captured_at"] = now
            if not (row.get("captured_by") or "").strip():
                row["captured_by"] = "manual"
            writer.writerow(row)
    print(f"OK: {len(rows)} fila(s) → {dst}")


def init_templates() -> None:
    for path, cols in ((RAW / "posts_template.csv", POSTS_COLS),
                       (RAW / "comments_template.csv", COMMENTS_COLS)):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=cols).writeheader()
            print(f"plantilla creada: {path}")
        else:
            print(f"ya existe: {path}")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("posts", "comments", "init"):
        print(__doc__)
        sys.exit(2)
    mode = sys.argv[1]
    if mode == "init":
        init_templates()
        return
    if len(sys.argv) < 3:
        print(f"Indica el CSV a importar. Ej: python manual_import.py {mode} captura.csv")
        sys.exit(2)
    src = Path(sys.argv[2])
    if not src.exists():
        print(f"No existe: {src}")
        sys.exit(1)
    if mode == "posts":
        append_rows(src, CANONICAL_POSTS, POSTS_COLS, INT_COLS_POSTS, "posts")
    else:
        append_rows(src, CANONICAL_COMMENTS, COMMENTS_COLS, INT_COLS_COMMENTS, "comments")


if __name__ == "__main__":
    main()
