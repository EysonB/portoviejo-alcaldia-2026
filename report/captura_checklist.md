# Checklist de captura — Fase 0 (preservación)

**Objetivo:** guardar lo que podría desaparecer durante el silencio electoral (desde el 27 nov). NO transcribir páginas enteras.

**Cuánto:** ~30–45 min por sesión. Priorizar volumen de reacciones visibles sobre completitud.

---

## Sesión 1 — hoy 25 nov 2026

### A. Posts top de la última semana (~15 posts)
En cada página prioritaria, buscar los 1–2 posts con más reacciones de los últimos 7 días:

- [ ] Héctor Párraga (oficial)
- [ ] Jaime Leonel Muñoz (ADN)
- [ ] María José Fernández (Caminantes)
- [ ] Javier Pincay (alcalde actual — respaldo Párraga)
- [ ] Isaac Avellán
- [ ] Juan José Peña
- [ ] Mauricio Navia
- [ ] Denis Guillén
- [ ] El Diario / Manabí Noticias (posts de campaña)
- [ ] Municipio de Portoviejo

**Por cada post anotar en `posts_template.csv`:**
1. URL del post (botón derecho → "Copiar enlace" o desde el timestamp)
2. Fecha
3. Primeras ~120 caracteres del mensaje
4. Menciones de candidatos (IDs: `parraga|munoz|avellan|fernandez|pena|navia|guillen`)
5. Conteo de cada reacción (LIKE/LOVE/WOW/HAHA/SORRY/ANGRY — hover en el contador de reacciones)
6. N° comentarios y compartidos (visibles)

### B. Debate 23 nov (obligatorio)
- [ ] Buscar en CNE Manabí / El Diario / Ecuavisa los posts de la transmisión del debate
- [ ] Capturar 3–5 posts principales con métricas
- [ ] Guardar también los enlaces en `notes`

### C. Vínculo Pincay → Párraga
- [ ] 1–2 posts de Pincay respaldando a Párraga (contexto de continuidad)

---

## Sesión 2 — 26 nov 2026 (último día de campaña)

- [ ] Cierre de campaña: posts de los 7 candidatos (si hay actos)
- [ ] Actualizar posts top de la semana
- [ ] Revisar si algún post de sesión 1 fue borrado → capturar también captura de pantalla

---

## Post-silencio (27+ nov) — cuando se pueda

- [ ] 29 nov: posts de resultados / reacciones
- [ ] Conteo final de reacciones en posts top (pueden seguir subiendo)
- [ ] Añadir posts de medios sobre resultados

---

## Notas de captura

- **Reacciones por tipo:** en Facebook desktop, pasar el mouse/click sobre el número de reacciones abre el desglose.
- **Si un contador no desglosa:** anotar solo el total en `notes` y dejar los 6 campos vacíos o `0` con nota `total_only`.
- **URLs:** usar el enlace del timestamp del post (no el de "compartir").
- **Archivos:** llenar una copia de `posts_template.csv` por sesión (ej. `posts_2026-11-25.csv`) y luego:
  ```
  python src/collect/manual_import.py posts data/raw/manual/posts_2026-11-25.csv
  ```

## Enlaces de referencia (buscar en Facebook)

- Debate CNE Manabí: buscar página "CNE Manabí" → post del 23 nov 2026
- CNE Ecuador: transmisión oficial
- El Diario: cobertura debate Portoviejo
