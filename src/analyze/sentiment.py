#!/usr/bin/env python3
"""Postura hacia candidato + sentimiento general en español (léxico v2).

Por cada comentario taggeado:
- Para cada candidato mencionado → stance ∈ {pos, neg, neutral} hacia él
- Sentimiento general del texto ∈ {pos, neg, neutral}

Léxico político/campaña ES (no genérico de reviews) + emojis + plurales.
Upgrade opcional:
- `--model`: si `pysentimiento` está instalado, RoBERTuito como modelo,
  léxico como fallback.
- `--llm`: clasifica vía API compatible con OpenAI (env LLM_API_KEY o
  OPENAI_API_KEY, LLM_BASE_URL, LLM_MODEL). Cada llamada queda registrada en
  data/eval/llm_log.jsonl (SOLO texto e id; NUNCA author_hash ni otros datos).

Salida: data/processed/comments_stance.csv (incluye row_id estable)

Uso:
  py -3 src/analyze/sentiment.py [--model|--llm]
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data" / "processed" / "comments_tagged.csv"
DST = ROOT / "data" / "processed" / "comments_stance.csv"
LLM_LOG = ROOT / "data" / "eval" / "llm_log.jsonl"

# --- Léxico campaña ES -------------------------------------------------
# Positivo: apoyo, elogio, voto, esperanza hacia el candidato
POS = {
    "voto", "votar", "votemos", "apoyo", "apoyar", "apoyamos", "respaldo",
    "el mejor", "mejor", "excelente", "gran", "grande", "genial", "perfecto",
    "futuro", "esperanza", "cambio", "renace", "renacer", "bendicion",
    "bendición", "administrador", "alcald", "alcaldesa", "lider", "líder",
    "honesto", "honesta", "trabajo", "trabajar", "cumple", "cumplira",
    "cumplirá", "salvador", "salvara", "salvará", "unico", "único",
    "siempre", "necesario", "necesita", "queremos", "querido", "querida",
    "amor", "paz", "progreso", "prosperidad", "digno", "digna",
    "preferido", "preferida", "candidato ideal", "la mejor",
    "por supuesto", "sin duda", "totalmente", "claro que",
    "que si", "que sí", "sin dudarlo", "apuesto", "confio", "confío",
    "confianza", "seguro", "segura", "ganador", "ganadora", "vencerá",
    "vencera", "triunfo", "buen", "buena", "bien", "genial", "increible",
    "increíble", "maravilloso", "maravillosa", "bravo", "felicidades",
    "exitos", "éxitos", "adelante", "pa lante", "p'alante",
}
# Negativo: rechazo, crítica, insulto, desaprobación
NEG = {
    "no", "nunca", "jamas", "jamás", "mal", "malo", "mala", "peor",
    "terrible", "horrible", "corrupto", "corrupta", "ladron", "ladrón",
    "inepto", "incompetente", "mentiroso", "mentirosa", "falso", "falsa",
    "traidor", "traidora", "vende", "vendido", "vendida", "promesa",
    "promesas", "engaño", "engano", "nada", "ninguno", "ninguna",
    "desastroso", "desastre", "dictadura", "autoritario", "autoritaria",
    "repudio", "rechazo", "odio", "asco", "verguenza", "vergüenza",
    "lamentable", "penoso", "penosa", "decepcion", "decepción",
    "decepciona", "decepcionante", "inutil", "inútil", "payaso",
    "payasa", "burla", "burlarse", "critica", "crítica", "criticar",
    "problema", "problemas", "fracaso", "fracasado", "fracasada",
    "renuncia", "renuncie", "fuera", "basta", "ya no", "no mas",
    "no más", "que mal", "qué mal", "lástima", "lastima", "no sirve",
    "no sirven", "impostor", "impostora", "usurpador", "ilegal",
    "invalido", "inválido", "pendejo", "estupido", "estúpido",
    "idiota", "basura", "asco", "odio", "detesto", "detesta",
}

# Negación simple: "no es bueno" → inverte la ventana de 3 palabras
NEGATION = re.compile(
    r"\b(?:no|nunca|jamás|jamas|ni|sin|tampoco|nada)\b", re.I
)
# "pero/mas sin embargo" → el lado derecho manda
CONTRAST = re.compile(
    r"\b(?:pero|mas|peró|más|sin embargo|aunque|aunque|no obstante)\b", re.I
)

# Stance fuerte hacia candidato: verbos de apoyo/rechazo explícitos
STRONG_POS = re.compile(
    r"\b(?:voto|votar[eá]?|votemos|apoy[oa]|apoyamos|respaldo|elijo|elijo|"
    r"elige|elijan|prefer[ií]|apuesto|cuento contigo|count on)\b",
    re.I,
)
STRONG_NEG = re.compile(
    r"\b(?:no\s+(?:votar|voto|apoy|elij|elige)|nunca\s+(?:vot|apoy)|"
    r"rechaz[oa]|repudio|detesto|odio|en\s+contra\s+de|jamás\s+(?:vot|apoy))\b",
    re.I,
)

# v2: plurales/conjugaciones y léxico coloquial de campaña
POS |= {
    "transparencia", "honestidad", "experiencia", "preparacion", "preparación",
    "trayectoria", "compromiso", "capaz", "capacitado", "capacitada",
    "adecuado", "adecuada", "eficiente", "integral", "independiente",
}
NEG |= {
    "corrupcion", "corrupción", "corruptos", "corruptas", "ladrones",
    "mentira", "mentiras", "mentirosos", "ineptos", "estupido", "estúpido",
    "estupidos", "estupidas", "pendejo", "pendejos", "idiota", "idiotas",
    "imbecil", "imbécil", "sinverguenza", "sinvergüenza", "robar", "roban",
    "robado", "robada", "robaron", "abuso", "abusan", "nepotismo",
    "prometer", "incumplidor", "incumplio", "vende humo",
    "asqueroso", "asquerosa",
}

# v2: emojis/stickers con carga de sentimiento (se cuentan sobre el texto crudo)
EMOJI_POS = {"👍", "❤️", "🔥", "👏", "💪", "🎉", "✅", "🙌", "🤝", "😍", "🥰"}
EMOJI_NEG = {"👎", "🤬", "🤮", "🤢", "💩", "😡", "🤦", "😠", "😒", "😑"}


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn"
    )


def score_lexicon(text: str) -> tuple[int, str, int, int]:
    """→ (score_general, label_general, pos_hits, neg_hits)"""
    t = strip_accents(text.lower())
    words = re.findall(r"[a-záéíóúñ]+", t)
    pos = neg = 0
    for i, w in enumerate(words):
        window = " ".join(words[max(0, i - 2) : i + 3])
        if w in POS or any(p in window for p in POS if " " in p):
            # negación en las 2 palabras previas
            prev = " ".join(words[max(0, i - 2) : i])
            if NEGATION.search(prev) and w not in NEG:
                neg += 1
            else:
                pos += 1
        if w in NEG:
            prev = " ".join(words[max(0, i - 2) : i])
            # "no malo" raro — si hay negación antes de neg, cuenta doble positivo? no:
            # simple: negación de negativo → neutral/positivo ligero
            if NEGATION.search(prev):
                pos += 0.5
            else:
                neg += 1
    # frases multi-palabra POS (sobre texto original en minúsculas)
    for p in POS:
        if " " in p and p in t:
            pos += 1
    # v2: emojis/stickers sobre el texto crudo (independientes de minúsculas)
    pos += sum(text.count(e) for e in EMOJI_POS)
    neg += sum(text.count(e) for e in EMOJI_NEG)
    score = pos - neg
    if score > 0:
        label = "pos"
    elif score < 0:
        label = "neg"
    else:
        label = "neutral"
    return int(round(score)), label, int(pos), int(neg)


def stance_toward(text: str, label_general: str, pos_n: int, neg_n: int) -> str:
    """Postura hacia el candidato mencionado en este texto."""
    if STRONG_POS.search(text):
        return "pos"
    if STRONG_NEG.search(text):
        return "neg"
    # sin verbo fuerte: usar sentimiento general si hay señal
    if pos_n >= 2 and pos_n > neg_n:
        return "pos"
    if neg_n >= 2 and neg_n > pos_n:
        return "neg"
    if label_general == "pos" and pos_n > neg_n:
        return "pos"
    if label_general == "neg" and neg_n > pos_n:
        return "neg"
    if pos_n == 0 and neg_n == 0:
        # solo nombre del candidato → mención neutra (o apoyo implícito en slogan)
        # slogans tipo "Dennys Guillén alcalde" → pos si incluye 'alcalde'/'voto'
        if re.search(r"\b(?:alcalde|alcaldesa|voto|votemos|futuro|cambio)\b", text, re.I):
            return "pos"
        return "neutral"
    return "neutral"


def try_robertuito(text: str):
    """Opcional: pysentimiento. Devuelve (label, prob) o None."""
    try:
        from pysentimiento import create_analyzer  # type: ignore
    except Exception:
        return None
    global _ANALYZER
    if "_ANALYZER" not in globals():
        try:
            _ANALYZER = create_analyzer(task="sentiment", lang="es")
        except Exception:
            return None
    try:
        r = _ANALYZER.predict(text)
        return r.output, getattr(r, "probas", None)
    except Exception:
        return None


LLM_SYS = (
    "Eres un clasificador de sentimiento de comentarios de Facebook en español "
    "de una campaña electoral local. Para cada id devuelve su etiqueta exacta: "
    "pos (apoyo/elogio/optimismo), neg (crítica/rechazo/insulto/ironía "
    "burlona), neutral (saludos, datos, dudas, sin juicio). "
    'Responde SOLO JSON: {"<id>": "<pos|neg|neutral>"}'
)


def llm_classify(items: list[tuple[str, str]], model: str, base: str, key: str) -> dict[str, str]:
    """items = [(id, text)] → {id: label}. Registra cada llamada en llm_log.jsonl.

    PRIVACIDAD: solo se envía id + text. Nunca author_hash ni otros metadatos.
    """
    out: dict[str, str] = {}
    BATCH = 25
    for start in range(0, len(items), BATCH):
        batch = items[start:start + BATCH]
        payload = json.dumps(
            {"id_textos": [{"id": i, "text": t[:1000]} for i, t in batch]},
            ensure_ascii=False,
        )
        body = json.dumps({
            "model": model,
            "messages": [
                {"role": "system", "content": LLM_SYS},
                {"role": "user", "content": payload},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base.rstrip('/')}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            _log_llm(model, [i for i, _ in batch], None, {"error": str(e)})
            print(f"LLM error (lote {start}): {e}", file=sys.stderr)
            sys.exit(1)
        content = raw["choices"][0]["message"]["content"]
        _log_llm(model, [i for i, _ in batch], content, {"secs": round(time.time() - t0, 1)})
        try:
            labels = json.loads(content)
        except json.JSONDecodeError:
            _log_llm(model, [i for i, _ in batch], content, {"error": "json_decode"})
            print("LLM devolvió JSON inválido", file=sys.stderr)
            sys.exit(1)
        for i, _t in batch:
            lab = str(labels.get(i, "neutral")).strip().lower()
            out[i] = lab if lab in VALID else "neutral"
        print(f"  llm lote {start // BATCH + 1}: {len(batch)} textos ok")
    return out


VALID = {"pos", "neg", "neutral"}


def _log_llm(model: str, ids: list[str], content: str | None, extra: dict) -> None:
    LLM_LOG.parent.mkdir(parents=True, exist_ok=True)
    with LLM_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": model,
            "ids": ids,
            "content": content,
            **extra,
        }, ensure_ascii=False) + "\n")


def row_id_of(post_url: str, text: str) -> str:
    return hashlib.sha1(f"{post_url}\n{text}".encode("utf-8")).hexdigest()[:12]


def main() -> None:
    if not SRC.exists():
        print(f"Falta {SRC} — corre tag_candidates.py primero")
        sys.exit(1)

    use_model = "--model" in sys.argv
    use_llm = "--llm" in sys.argv

    llm_labels: dict[str, str] = {}
    llm_cfg: tuple[str, str, str] | None = None
    if use_llm:
        key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not key:
            print("Sin LLM_API_KEY/OPENAI_API_KEY en el entorno — no se puede --llm")
            sys.exit(1)
        llm_cfg = (
            os.environ.get("LLM_MODEL", "gpt-4o-mini"),
            os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
            key,
        )

    with SRC.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    fields = list(rows[0].keys()) if rows else []
    for col in ("row_id", "stance_by_candidate", "sent_label", "sent_score",
                "sent_pos_n", "sent_neg_n", "sent_source"):
        if col not in fields:
            fields.append(col)

    # modo llm: clasificar todo de una (lotes), antes del bucle
    if use_llm and rows:
        items = [(row_id_of(r.get("post_url") or "", r.get("comment_text") or ""),
                  r.get("comment_text") or "") for r in rows]
        print(f"Clasificando {len(items)} textos vía LLM ({llm_cfg[0]})…")
        llm_labels = llm_classify(items, *llm_cfg)

    n_pos = n_neg = n_neu = 0
    for r in rows:
        text = r.get("comment_text") or ""
        rid = row_id_of(r.get("post_url") or "", text)
        score, label, pn, nn = score_lexicon(text)
        src = "lexicon"
        if use_llm:
            label = llm_labels.get(rid, "neutral")
            src = "llm"
        elif use_model:
            m = try_robertuito(text)
            if m and m[0] in {"POS", "NEG", "NEU"}:
                label = {"POS": "pos", "NEG": "neg", "NEU": "neutral"}[m[0]]
                src = "robertuito"

        # stance por cada candidato mencionado
        mentions = [m for m in (r.get("candidate_mentions") or "").split(";") if m]
        stances = []
        for cid in mentions:
            st = stance_toward(text, label, pn, nn)
            stances.append(f"{cid}:{st}")
        r["row_id"] = rid
        r["stance_by_candidate"] = ";".join(stances)
        r["sent_label"] = label
        r["sent_score"] = str(score)
        r["sent_pos_n"] = str(pn)
        r["sent_neg_n"] = str(nn)
        r["sent_source"] = src

        if label == "pos":
            n_pos += 1
        elif label == "neg":
            n_neg += 1
        else:
            n_neu += 1

    DST.parent.mkdir(parents=True, exist_ok=True)
    with DST.open("w", newline="", encoding="utf-8") as out:
        w = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    print(f"OK {len(rows)} comentarios → {DST.name}")
    print(f"  sentimiento: pos={n_pos} neg={n_neg} neutral={n_neu}")
    if not use_model and not use_llm:
        print("  (léxico v2; opciones: --model RoBERTuito, --llm API con log en data/eval/llm_log.jsonl)")


if __name__ == "__main__":
    main()
