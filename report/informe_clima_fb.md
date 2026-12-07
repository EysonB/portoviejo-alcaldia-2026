# Clima en Facebook — Elecciones a Alcaldía de Portoviejo 2026

*Generado: 2026-12-03 15:49 · Periodismo de datos · no es predicción electoral*

## 1. Qué se midió

| | |
|---|---|
| Posts en Facebook | **15** (medios, influencers y candidatos) |
| Comentarios | **1485** limpios (1569 capturados, 58.2% de 2695 reportados por FB) |
| Relevantes a la elección | **638** (43.0%) |
| Con mención a candidato | **634** |
| Ventana | posts sep–nov 2026 (campaña oficial 12–26 nov) |

**Método:** extracción Playwright de enlaces curados; postura con léxico español + reglas de mención (`config/keywords.yaml`). Solo agregados, sin identidad de comentaristas.

## 2. ¿Cómo afecta la campaña en Facebook?

### Sentimiento global (n=1485)

| Tono | n | % |
|------|---|---|
| Positivo | 629 | 42.4% |
| Neutral | 680 | 45.8% |
| Negativo | 176 | 11.9% |

### Solo comentarios de la elección (n=638)

| Tono | n | % |
|------|---|---|
| Positivo | 353 | 55.3% |
| Neutral | 270 | 42.3% |
| Negativo | 15 | 2.4% |

> **Lectura:** el clasificador mide mayoría positiva, pero **NO afirmar "casi sin negatividad"**: **gate RECHAZADO** — recall(neg) ponderado=0.2833 (IC95 0.19–0.39) < 0.5: no detecta suficiente negatividad. El clasificador mide **2.4%** de negatividad; la estimación ponderada del gold (n_gold=200, 1 anotador) es **~27.4% (IC95 21.3–33.7)**. El 2.4% **no es un mínimo**: la precisión neg del clasificador es 0.65 (incluye falsos positivos).

## 3. ¿A quién se menciona y con qué postura?

| Candidato | Menciones | SoV | Pos | Neg | Neu | Índice neto |
|-----------|----------:|----:|----:|----:|----:|------------:|
| Héctor Párraga (Somos Manabas) | 227 | 35.6% | 150 | 10 | 67 | **+0.62** |
| Dennys Guillén (EXU/D) | 197 | 30.9% | 151 | 1 | 45 | **+0.76** |
| María José Fernández (Caminantes) | 78 | 12.2% | 56 | 1 | 21 | **+0.71** |
| Juan José Peña (Unidos Somos Más) | 79 | 12.4% | 54 | 2 | 23 | **+0.66** |
| Jaime Muñoz (ADN) | 41 | 6.4% | 32 | 0 | 9 | **+0.78** |
| Mauricio Navia (Gente Nueva) | 10 | 1.6% | 8 | 0 | 2 | **+0.80** |
| Isaac Avellán (La Unidad Despega) | 5 | 0.8% | 1 | 1 | 3 | **+0.00** |

**Índice neto** = (pos − neg) / total menciones, en [−1, +1].

> ⚠️ **Índice neto y postura por candidato: NO validados.** El gate del clasificador fue rechazado (recall(neg) ponderado=0.2833, IC95 0.19–0.39). Se muestran *n* y dirección **descriptiva**, no cifras validadas. No citar estos netos como resultado confirmado.

### Hallazgos

1. **Concentración:** Párraga (35.6%) + Guillén (30.9%) = ~66.6% de todas las menciones.
2. **Todos los netos son positivos** — ningún candidato con clima negativo en esta muestra.
3. **Mauricio Navia** tiene el neto más alto (+0.80, n≥10); **Héctor Párraga** el más bajo (+0.62).
4. **Mención ≠ intención de voto.** Son comentarios en posts de terceros, no encuesta.

## 4. Posts de mayor engagement (contexto)

| Página | Reacciones | Comentarios | Fecha |
|--------|----------:|------------:|-------|
| PortOnline | 1964 | 382 | 16 sep |
| DatoFlash | 1212 | 404 | 23 nov |
| Leonel Munoz | 1163 | 312 | 23 nov |
| Poder Informativo | 752 | 173 | 6 oct |
| Ulbio Solorzano | 700 | 127 | 27 nov |
| el DATO | 552 | 72 | 24 nov |
| PortoCom. | 503 | 351 | 14 sep |
| PortoCom. | 383 | 118 | 6 oct |

## 5. Limitaciones (leer antes de citar)

1. **No es predicción electoral** — clima en redes, no encuesta ni proyección de votos.
2. **Muestra sesgada:** posts de lista curada; 1569/2695 comentarios reportados por FB capturados (58.2%).
3. **Rango de edad no disponible:** FB no publica demografía de comentaristas; Insights solo para páginas propias. *No se estimó edad.*
4. **Sentimiento por léxico ES** (reglas + diccionario), no modelo transformer; posible error en ironía/slang. Validación: Gate RECHAZADO (recall(neg) ponderado=0.2833) — no titularizar baja negatividad.
5. **Criterio del gold set:** se etiquetó **tono general del comentario** (pos/neg/neutral), **no** la postura hacia un candidato; la interpretación de "negativo" depende de esa definición. Un solo anotador y kappa no calculado → el techo del clasificador no está medido; la postura por candidato (`stance_by_candidate`) **no** está validada por el gold.
6. **Calidad de texto:** 49 comentarios con `qc_flag` (truncados FB/basura de teclado) — conservados y marcados, no excluidos; ver `data/processed/comments_clean.csv`.
7. **Reacciones del post:** FB solo muestra algunos tipos en aria; total = `reaction_total` o suma de `r_*`.
8. **Likes de comentario** no expuestos en el DOM → no se usan como peso.
9. **Autores:** solo hash (`author_hash`), sin identidad; no se publican ni se envían a modelos.
10. Posts con fechas anteriores a la campaña (sep–oct) incluidos como contexto.

## 6. Cómo regenerar

```powershell
# 1) scraping (si hay links nuevos)
py -3 src/collect/scrape_posts.py data/raw/manual/links_v2.txt --comments-only --top-comments 0 --max-comments 350 --headless
# 2) análisis
py -3 scripts/run_analysis.ps1
# 3) validación del clasificador (tras anotar el gold set)
py -3 src/analyze/build_goldset.py --force   # solo para regenerar la hoja
py -3 src/analyze/eval_classifier.py
```

**Archivos:** `data/processed/metrics_by_candidate.csv` · `metrics_summary.json` · `comments_stance.csv` · `dashboard/index.html`
