#!/usr/bin/env python3
"""Limpia comments_raw.csv → comments_clean.csv.

- Quita restos de UI (timestamps relativos, 'Responder', autores pegados)
- Normaliza whitespace
- Filtra comentarios vacíos / demasiado cortos / spam obvio de UI

Uso:
  py -3 src/analyze/clean_comments.py
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data" / "raw" / "manual" / "comments_raw.csv"
DST = ROOT / "data" / "processed" / "comments_clean.csv"

# "9 sem", "2 días", "18 h", "hace 18 horas", "un día", "3 min"
REL_TIME = re.compile(
    r"^(?:·\s*)?"
    r"(?:hace\s+)?"
    r"(?:un|una|\d+)\s*"
    r"(?:min(?:uto)?s?|h|horas?|d|d[ií]as?|sem|semanas?|mes(?:es)?|a[ñn]os?|weeks?|days?|hours?|months?|years?)"
    r"\b\.?\s*",
    re.I,
)
RESPONDER = re.compile(r"\bResponder\b(?:\s*\d+)?", re.I)
TRADUCIR = re.compile(r"\b(?:Traducir|See more|Ver m[aá]s|Most relevant|M[aá]s relevantes)\b", re.I)
ME_GUSTA_UI = re.compile(r"^(?:Me gusta|Like|Reaccionar|Compartir|Comentar)\s*$", re.I)
# "1", "4" sueltos al final (likes de reply)
TRAILING_LIKE = re.compile(r"(?:\s+\d{1,4})$")
# "2 respuestas" / "View 2 replies"
REPLIES = re.compile(r"\b(?:\d+\s*respuestas?|Ver\s+\d+\s*respuestas?|View\s+\d+\s*replies?)\b", re.I)
# autor al inicio: Nombre Apellido + (opcional '·') + tiempo relativo
REL_AFTER_NAME = re.compile(
    r"^(?P<author>[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ.'\-]*(?:\s+[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ.'\-]*){1,5})"
    r"\s*[·•]?\s*"
    r"(?:hace\s+)?(?:un|una|\d+)\s*"
    r"(?:min(?:uto)?s?|h|horas?|d|d[ií]as?|sem|semanas?|mes(?:es)?|a[ñn]os?|weeks?|days?|hours?|months?|years?)"
    r"\b\.?\s*",
    re.I,
)
STICKER = re.compile(
    r"(?:sticker|thumbs up|giving thumbs|image|foto|video)\s*$",
    re.I,
)

MIN_LEN = 8

# --- QC: marcar sin borrar (se conserva todo; flag documenta problemas) ---
RE_RUN_LETTER = re.compile(r"([^\W\daeiouAEIOU])\1{3,}")   # "kkkk", "JJJJ"
RE_RUN_DIGIT = re.compile(r"(\d)\1{4,}")                    # "77777"
RE_CTRL = re.compile(r"[\ufffd]|[\x7f-\x9f]")
RE_LATIN_EXT = re.compile(r"[Ā-ɏ]")          # fuera de español
RE_MENCION = re.compile(r"^@[\w\.\s]{1,40}$")


def qc_flags(text: str) -> str:
    flags = []
    if text.rstrip().endswith("…"):
        flags.append("truncado_fb")
    if RE_RUN_LETTER.search(text):
        flags.append("basura_letra")
    if RE_RUN_DIGIT.search(text):
        flags.append("basura_digito")
    if RE_CTRL.search(text):
        flags.append("control")
    if RE_LATIN_EXT.search(text):
        flags.append("latin_ext")
    if RE_MENCION.match(text.strip()):
        flags.append("mencion_sola")
    return "|".join(flags)


def clean_comment(raw: str) -> tuple[str, str]:
    """Devuelve (autor_estimado, texto_limpio)."""
    if not raw:
        return "", ""
    text = raw.replace("\u00a0", " ").replace("\n", " ").replace("\r", " ")
    text = re.sub(r"\s{2,}", " ", text).strip()

    author = ""
    m = REL_AFTER_NAME.match(text)
    if m:
        author = m.group("author").strip(" ·•\t")
        text = text[m.end():]

    text = REL_TIME.sub("", text)
    text = TRADUCIR.sub("", text)
    text = REPLIES.sub("", text)
    text = RESPONDER.sub("", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    text = TRAILING_LIKE.sub("", text).strip()
    text = STICKER.sub("", text).strip()
    text = text.strip(" ·•\t-")

    if ME_GUSTA_UI.match(text):
        return author, ""
    if len(text) < MIN_LEN:
        return author, ""
    return author, text


def main() -> None:
    if not SRC.exists():
        print(f"No existe {SRC}")
        sys.exit(1)

    DST.parent.mkdir(parents=True, exist_ok=True)
    kept = dropped = 0
    n_flagged = 0
    with SRC.open(newline="", encoding="utf-8-sig") as f, DST.open(
        "w", newline="", encoding="utf-8"
    ) as out:
        reader = csv.DictReader(f)
        fields = [
            "post_url", "comment_date", "comment_text", "comment_likes",
            "author_hash", "candidate_target", "sentiment_hint",
            "captured_by", "captured_at", "author_guess", "notes",
            "qc_flag",
        ]
        writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in reader:
            author, text = clean_comment(row.get("comment_text") or "")
            if not text:
                dropped += 1
                continue
            row["comment_text"] = text
            row["author_guess"] = author
            row["qc_flag"] = qc_flags(text)
            if row["qc_flag"]:
                n_flagged += 1
            writer.writerow(row)
            kept += 1

    print(f"OK: {kept} conservados, {dropped} descartados → {DST}")
    print(f"  qc_flag: {n_flagged} con al menos una marca (se conservan todos)")


if __name__ == "__main__":
    main()
