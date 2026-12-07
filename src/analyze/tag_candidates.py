#!/usr/bin/env python3
"""Taggea menciones de candidatos en comentarios (y posts) con keywords.yaml.

Reglas:
- global_negative_terms → si aparecen, el texto se marca como 'ruido_otra_contienda'
  y NO se taggea candidato (salvo que el nombre del candidato aparezca también
  en contexto Portoviejo — ver nota en keywords).
- required_any_name: al menos un alias del nombre.
- context_any: obligatorio solo si el alias coincide es de 1 token (apellido suelto)
  y el candidato no está en UNIQUE_NAME_CANDIDATES; alias de 2+ palabras (nombre
  completo) no requieren contexto — válido porque los posts de la muestra son
  electorales. negative_terms siguen excluyendo siempre.
- negative_terms del candidato → excluyen la mención.

Salida:
  data/processed/comments_tagged.csv  (+ col candidate_mentions, election_relevant)
  data/processed/posts_tagged.csv     (desde posts_raw)

Uso:
  py -3 src/analyze/tag_candidates.py
"""

from __future__ import annotations

import csv
import re
import sys
import unicodedata
from pathlib import Path

try:
    import yaml
except ImportError:
    print("Falta pyyaml: pip install pyyaml")
    sys.exit(1)

ROOT = Path(__file__).resolve().parents[2]
KW_PATH = ROOT / "config" / "keywords.yaml"
COMMENTS_IN = ROOT / "data" / "processed" / "comments_clean.csv"
COMMENTS_OUT = ROOT / "data" / "processed" / "comments_tagged.csv"
POSTS_IN = ROOT / "data" / "raw" / "manual" / "posts_raw.csv"
POSTS_OUT = ROOT / "data" / "processed" / "posts_tagged.csv"

# Apellidos/aliases bastantes únicos: contexto NO es obligatorio
# ('guillen' NO está: "Guillén" suelto es homónimo de otros Guillén)
UNIQUE_NAME_CANDIDATES = {"parraga", "avellan", "navia"}


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn"
    )


def build_patterns(alias: str, exact: bool = False) -> tuple[re.Pattern, re.Pattern | None, int]:
    """Devuelve (patron_acentuado, patron_sin_acentos|None, n_tokens).

    El espacio entre palabras se vuelve flexible: "J.J. Peña" matchea
    "J.j.peña", "lista 72" matchea "lista72".
    exact=True: solo patrón acentuado (p. ej. "Peña": la variante sin ñ
    colaría con la palabra común "pena").
    """
    parts = [re.escape(p) for p in alias.split()]
    joined = r"\s*".join(parts)
    ntok = len(parts)
    pat = re.compile(joined, re.I)
    # "Párraga" también matchea "Parraga" si quitamos acentos del texto
    pat_no = None if exact else re.compile(strip_accents(joined), re.I)
    return pat, pat_no, ntok


def main() -> None:
    kw = yaml.safe_load(KW_PATH.read_text(encoding="utf-8"))
    cands = kw["candidates"]
    global_neg = [re.escape(t) for t in (kw.get("global_negative_terms") or [])]
    global_neg_pats = [re.compile(t, re.I) for t in global_neg if t and not t.startswith("#")]
    # notas de dict global_negative_terms pueden colar — filtrar solo strings
    global_neg_pats = [
        re.compile(re.escape(str(t)), re.I)
        for t in (kw.get("global_negative_terms") or [])
        if isinstance(t, str) and t
    ]

    # precompilar
    shared_ctx = [t for t in (kw.get("election_context") or []) if isinstance(t, str) and t]
    compiled = {}
    for cid, spec in cands.items():
        names = spec.get("required_any_name") or []
        names_exact = spec.get("required_exact") or []
        ctx = spec.get("context_any") or []
        neg = spec.get("negative_terms") or []
        compiled[cid] = {
            "names": [build_patterns(a) for a in names]
            + [build_patterns(a, exact=True) for a in names_exact],
            "ctx_local": [build_patterns(a) for a in ctx],
            "ctx_full": [build_patterns(a) for a in ctx + shared_ctx],
            "neg": [build_patterns(a) for a in neg],
            "unique": cid in UNIQUE_NAME_CANDIDATES,
            "label": cid,
        }

    def find_any(text: str, pats) -> bool:
        t_acc = text
        t_no = strip_accents(text)
        for pa, pn, _n in pats:
            if pa.search(t_acc) or (pn is not None and pn.search(t_no)):
                return True
        return False

    def find_ntok(text: str, pats) -> int | None:
        """Tokens del alias que coincide (más largo gana); None si no coincide."""
        t_acc = text
        t_no = strip_accents(text)
        best: int | None = None
        for pa, pn, n in pats:
            if pa.search(t_acc) or (pn is not None and pn.search(t_no)):
                if best is None or n > best:
                    best = n
        return best

    def tag_text(text: str) -> tuple[list[str], bool, bool]:
        """→ (candidatos, election_relevant, ruido_otra_contienda)"""
        if not text:
            return [], False, False
        ruido = any(p.search(text) or p.search(strip_accents(text)) for p in global_neg_pats)
        hits: list[str] = []
        for cid, c in compiled.items():
            ntok = find_ntok(text, c["names"])
            if ntok is None:
                continue
            if find_any(text, c["neg"]):
                continue
            # contexto obligatorio solo para alias de 1 token (apellidos sueltos);
            # alias de 2+ palabras (nombre completo) son inequívocos en posts electorales
            if not c["unique"] and c["ctx_full"] and ntok < 2 and not find_any(text, c["ctx_full"]):
                continue
            # ruido de otra contienda: exige contexto LOCAL del candidato
            # (el contexto electoral compartido no alcanza para saltar ruido)
            if ruido and not find_any(text, c["ctx_local"]):
                continue
            hits.append(cid)
        gen = any(
            find_any(text, [build_patterns(t)])
            for t in (kw.get("election_generic", {}) or {}).get("terms", [])
        )
        relevant = bool(hits) or gen or (ruido and not hits)
        # election_relevant: menciona candidato, o términos genéricos de elección
        election_rel = bool(hits) or gen
        return hits, election_rel, ruido

    # --- comments ---
    if COMMENTS_IN.exists():
        with COMMENTS_IN.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        fields = list(rows[0].keys()) if rows else []
        for col in ("candidate_mentions", "election_relevant", "ruido_otra_contienda"):
            if col not in fields:
                fields.append(col)
        n_hits = 0
        for r in rows:
            hits, rel, ruido = tag_text(r.get("comment_text") or "")
            r["candidate_mentions"] = ";".join(hits)
            r["election_relevant"] = "1" if rel else "0"
            r["ruido_otra_contienda"] = "1" if ruido else "0"
            if hits:
                n_hits += 1
        COMMENTS_OUT.parent.mkdir(parents=True, exist_ok=True)
        with COMMENTS_OUT.open("w", newline="", encoding="utf-8") as out:
            w = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"comments: {len(rows)} filas, {n_hits} con candidato → {COMMENTS_OUT.name}")

    # --- posts ---
    if POSTS_IN.exists():
        with POSTS_IN.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        fields = list(rows[0].keys()) if rows else []
        for col in ("candidate_mentions", "election_relevant"):
            if col not in fields:
                fields.append(col)
        n_hits = 0
        for r in rows:
            # título/caption si existe + page name no basta; usar caption/title/body
            blob = " ".join(
                str(r.get(k) or "")
                for k in ("title", "caption", "body", "post_text", "text",
                          "message_snippet", "page_name")
            )
            # si no hay texto de post, usar solo lo disponible (page + notes)
            if not blob.strip():
                blob = str(r.get("notes") or "")
            hits, rel, _ = tag_text(blob)
            # también buscar en page_name? no — posts de medios no nombran siempre
            r["candidate_mentions"] = ";".join(hits)
            r["election_relevant"] = "1" if rel else "0"
            if hits:
                n_hits += 1
        with POSTS_OUT.open("w", newline="", encoding="utf-8") as out:
            w = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"posts: {len(rows)} filas, {n_hits} con candidato → {POSTS_OUT.name}")


if __name__ == "__main__":
    main()
