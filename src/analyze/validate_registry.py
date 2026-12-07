"""Valida report/registro_posts.csv (hoja de selección de posts).

Uso:
    py -3 src/analyze/validate_registry.py [ruta_registro]

Reglas (error = bloquea; warning = avisa):
  E1  columnas exactas del template
  E2  campos obligatorios no vacios
  E3  valores de tipo_pagina / ventana / incluir en el dominio
  E4  post_url unicos
  E5  incluir=si exige comentarios_reportados >= 100
  E6  motivo obligatorio cuando incluir=no
  W1  ninguna pagina >30% de los comentarios reportados de incluir=si
  W2  distribucion tipo_pagina de incluir=si fuera de metas:
        medios 50-60%, influencers 15-20%, grupos 10-15%, candidatos 10-15%
  W3  menos de 15 posts con incluir=si (meta 15-20)
  W4  sin posts en ventana posresultados
  W5  filas con fecha vacia (pendiente de captura)
"""
import csv
import sys
from collections import Counter

HDR = [
    "post_url", "pagina", "tipo_pagina", "alineamiento", "fecha",
    "comentarios_reportados", "comentarios_capturados",
    "candidatos_mencionados", "ventana", "incluir", "motivo",
]
TIPOS = {"medio", "influencer_opinion", "grupo", "candidato_partido", "pendiente"}
VENTANAS = {"campana", "posresultados", "contexto"}
INCLUIR = {"si", "sí", "no"}
MIN_COMENTARIOS = 100
MIN_POSTS_SI = 15
MAX_PAGE_SHARE = 0.30
METAS = {  # min, max de la proporcion de posts incluidos
    "medio": (0.50, 0.60),
    "influencer_opinion": (0.15, 0.20),
    "grupo": (0.10, 0.15),
    "candidato_partido": (0.10, 0.15),
}


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "report/registro_posts.csv"
    errors, warnings = [], []

    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HDR:
            errors.append(f"E1 columnas incorrectas: {reader.fieldnames}")
            return _out(errors, warnings)
        rows = list(reader)

    seen_urls = set()
    for i, r in enumerate(rows, start=2):
        tag = f"fila {i}"
        for col in ("post_url", "pagina", "tipo_pagina", "ventana", "incluir"):
            if not (r.get(col) or "").strip():
                errors.append(f"E2 {tag}: vacio '{col}'")
        if (r.get("tipo_pagina") or "").strip() not in TIPOS:
            errors.append(f"E3 {tag}: tipo_pagina invalido '{r.get('tipo_pagina')}'")
        if (r.get("ventana") or "").strip() not in VENTANAS:
            errors.append(f"E3 {tag}: ventana invalida '{r.get('ventana')}'")
        inc = (r.get("incluir") or "").strip().lower()
        if inc not in INCLUIR:
            errors.append(f"E3 {tag}: incluir invalido '{r.get('incluir')}'")
        url = (r.get("post_url") or "").strip()
        if url in seen_urls:
            errors.append(f"E4 {tag}: post_url duplicada")
        seen_urls.add(url)
        try:
            rep = int(r.get("comentarios_reportados") or 0)
        except ValueError:
            errors.append(f"E2 {tag}: comentarios_reportados no entero")
            rep = 0
        if inc in ("si", "sí"):
            if rep < MIN_COMENTARIOS:
                errors.append(
                    f"E5 {tag}: incluir=si con {rep} reportados (<{MIN_COMENTARIOS})")
            if not (r.get("motivo") or "").strip():
                warnings.append(f"W5 {tag}: incluir=si sin motivo (opcional)")
        else:
            if not (r.get("motivo") or "").strip():
                errors.append(f"E6 {tag}: incluir=no sin motivo")
        if not (r.get("fecha") or "").strip():
            warnings.append(f"W5 {tag}: fecha vacia (pendiente de captura)")

    incl = [
        r for r in rows
        if (r.get("incluir") or "").strip().lower() in ("si", "sí")
    ]

    total_rep = sum(int(r.get("comentarios_reportados") or 0) for r in incl)
    if total_rep:
        by_page = Counter()
        for r in incl:
            by_page[r["pagina"].strip()] += int(r.get("comentarios_reportados") or 0)
        for page, n in by_page.most_common():
            share = n / total_rep
            if share > MAX_PAGE_SHARE:
                warnings.append(
                    f"W1 pagina '{page}' = {share:.1%} de los reportados "
                    f"incluidos (>30%); analizar con y sin ella")

    if incl:
        by_tipo = Counter(r["tipo_pagina"].strip() for r in incl)
        n = len(incl)
        for tipo, (lo, hi) in METAS.items():
            share = by_tipo.get(tipo, 0) / n
            if share < lo - 1e-9 or share > hi + 1e-9:
                warnings.append(
                    f"W2 '{tipo}' = {share:.1%} de posts incluidos "
                    f"(meta {lo:.0%}-{hi:.0%}; n={by_tipo.get(tipo, 0)})")
        if n < MIN_POSTS_SI:
            warnings.append(
                f"W3 solo {n} posts con incluir=si (meta {MIN_POSTS_SI}-20)")

    if not any((r.get("ventana") or "").strip() == "posresultados" for r in rows):
        warnings.append("W4 sin posts en ventana posresultados (29-30 nov)")

    return _out(errors, warnings, n_rows=len(rows), n_si=len(incl), total=total_rep)


def _out(errors, warnings, **extra) -> int:
    for e in errors:
        print(f"[ERROR] {e}")
    for w in warnings:
        print(f"[WARN]  {w}")
    if extra:
        print(f"[INFO]  filas={extra.get('n_rows')} incluir_si={extra.get('n_si')} "
              f"reportados_incluidos={extra.get('total')}")
    print(f"[INFO]  {len(errors)} errores, {len(warnings)} advertencias")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
