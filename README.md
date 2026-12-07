# Portoviejo EE 2026 — Clima en Facebook

Análisis de sentimiento de comentarios en Facebook durante la campaña a la
**Alcaldía de Portoviejo 2026** (elección 29 nov 2026).

> Esto mide **clima en redes**, no intención de voto. No es una encuesta ni una predicción.

![Dashboard del análisis](assets/dashboard.png)

## Datos

- 15 posts de medios, influencers y candidatos (ventana sep–nov 2026).
- 1 569 comentarios capturados → **1 485 limpios** (84 descartados por ruido de interfaz).
- 638 comentarios relevantes a la elección; 634 mencionan a algún candidato.

## Método (resumen)

1. Captura con Playwright de una lista curada de enlaces.
2. Limpieza de filas de interfaz; se conserva todo lo demás (marcado con `qc_flag`).
3. Mención de candidatos por reglas y alias (`config/keywords.yaml`).
4. Sentimiento con léxico español + reglas (`src/analyze/sentiment.py`).
5. **Validación** contra 200 comentarios etiquetados a mano (gold set estratificado).

## Resultado principal (honesto)

El clasificador mide **11.9%** de negatividad en los comentarios electorales.
La validación mostró que **subestima** la negatividad real:

- Recall de negativos **ponderado = 0.28** (IC95 0.19–0.39).
- Negatividad estimada en la población: **~27%** (IC95 21–34).

Por eso el **gate de validación se rechaza**: las cifras de postura por candidato
se reportan como *no validadas* (solo *n* y dirección descriptiva). No se afirma
"casi sin negatividad".

## Limitaciones

- Muestra de 15 posts de una lista curada (cobertura parcial de comentarios).
- Clasificador por léxico, sin modelo transformer: falla en ironía/slang.
- Un solo anotador en el gold set → el techo del clasificador no está medido.
- Sin demografía de comentaristas (Meta no la expone).

## Estructura

```
config/      candidatos, keywords, páginas
src/collect/ captura (Playwright)
src/analyze/ limpieza, menciones, sentimiento, métricas, validación
report/      informe (informe_clima_fb.md) y registro de posts
dashboard/   dashboard HTML autocontenido (index.html)
```

## Cómo regenerar

```powershell
py -3 scripts/run_analysis.ps1          # clean → tag → sentiment → metrics → dashboard → report
py -3 src/analyze/eval_classifier.py    # evaluación del clasificador (gold set)
```

## Ética

Solo datos públicos y agregados. **No se publican comentarios crudos ni
identidades de comentaristas** (los autores se guardan como hash). Las carpetas
`data/` y la sesión de scraping quedan fuera del repositorio (ver `.gitignore`).

## Conclusión (Análisis en retrospectiva)

Este trabajo analizó 1 485 comentarios públicos de Facebook, recogidos en 15 publicaciones de medios, influencers y candidatos entre septiembre y noviembre de 2026, durante la campaña a la Alcaldía de Portoviejo. De ese total, 638 comentarios se refieren a la elección y 634 mencionan a algún candidato.

Hallazgo principal. Aproximadamente uno de cada cuatro comentarios electorales expresa negatividad: ~27% (IC95: 21–34%). La cifra proviene de la validación contra 200 comentarios etiquetados manualmente. El clasificador automático, basado en léxico y reglas, arrojó solo 11.9%. La validación mostró que subestimaba la negatividad, porque detectaba apenas 28% de los comentarios negativos (recall ponderado = 0.28, IC95: 0.19–0.39).

Qué significa. El clima observado en estos comentarios incluye una proporción considerable de expresiones negativas. Con la evidencia actual no es posible decir si esa proporción es mayor que la de otros temas o de otras regiones. Tampoco es posible distinguir entre críticas legítimas, burla e insulto. La hipótesis de que la política genera más negatividad en redes, especialmente en la Costa, queda planteada y todavía sin contrastar.

Por qué no se reportan cifras por candidato. Como el clasificador no superó la validación, la postura hacia cada candidato se presenta solo de forma descriptiva (número de comentarios y dirección), sin presentarla como medición confiable.

Alcance. Los resultados describen el clima en los comentarios de las publicaciones analizadas. No representan la opinión del electorado ni predicen el resultado de la elección.
