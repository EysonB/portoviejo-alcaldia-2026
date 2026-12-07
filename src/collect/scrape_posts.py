#!/usr/bin/env python3
"""Scraper Playwright de posts de Facebook (solo lectura).

Uso:
  py -3 src/collect/scrape_posts.py data/raw/manual/links_v2.txt --top-comments 0
  py -3 src/collect/scrape_posts.py data/raw/manual/links_v2.txt --limit 2

- Primera ejecución: abre el navegador para login (.auth/fb_state.json).
- Métricas (reacciones/desglose, comentarios, shares): interceptor GraphQL
  con fallback al DOM.
- Comentarios con orden "Todos los comentarios" (--top-comments 0 = todos los posts).
- Privacidad: autores solo como author_hash = sha256(sal+autor)[:12]
  (sal en .auth/salt, fuera del repo). Fechas de comentario en ISO.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import re
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    print("Falta Playwright. Instala con:")
    print("  py -3 -m pip install playwright")
    print("  py -3 -m playwright install chromium")
    sys.exit(1)

ROOT = Path(__file__).resolve().parents[2]
AUTH_STATE = ROOT / ".auth" / "fb_state.json"
SALT_PATH = ROOT / ".auth" / "salt"  # sal de seudonimización: FUERA del repo
POSTS_CSV = ROOT / "data" / "raw" / "manual" / "posts_raw.csv"
COMMENTS_CSV = ROOT / "data" / "raw" / "manual" / "comments_raw.csv"

POSTS_COLS = [
    "page_name", "page_category", "post_url", "post_date", "message_snippet",
    "candidate_mentions", "r_like", "r_love", "r_wow", "r_haha", "r_sorry",
    "r_angry", "comments_count", "shares_count", "reaction_total",
    "captured_by", "captured_at", "notes",
]
COMMENTS_COLS = [
    "post_url", "comment_date", "comment_text", "comment_likes",
    "author_hash", "candidate_target", "sentiment_hint",
    "captured_by", "captured_at", "notes",
]

_SALT: bytes | None = None


def load_salt() -> bytes:
    """Sal para author_hash. Se crea una vez en .auth/salt (nunca se commitea)."""
    global _SALT
    if _SALT is not None:
        return _SALT
    if SALT_PATH.exists():
        s = SALT_PATH.read_bytes().strip()
        if s:
            _SALT = s
            return _SALT
    SALT_PATH.parent.mkdir(parents=True, exist_ok=True)
    s = secrets.token_hex(32).encode()
    SALT_PATH.write_bytes(s)
    try:
        os.chmod(SALT_PATH, 0o600)
    except OSError:
        pass
    _SALT = s
    return _SALT


def hash_author(author: str) -> str:
    """sha256(sal + autor)[:12] — seudonimización, no PII en claro."""
    if not author:
        return ""
    return hashlib.sha256(load_salt() + author.strip().encode("utf-8")).hexdigest()[:12]


def ctext_key(post_url: str, text: str) -> str:
    """Clave de dedupe de comentario: (post_url, sha256(texto normalizado))."""
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(f"{post_url}\x00{norm}".encode("utf-8")).hexdigest()


_REL_DATE_RE = re.compile(
    r"hace\s+(?:(?P<num>\d+)|(?P<word>un|una|unos|unas))\s*"
    r"(?P<unit>min(?:uto)?s?|horas?|h|d(?:[ií]as?)?|"
    r"semanas?|sem|mes(?:es)?|a[ñn]os?)",
    re.I,
)


def rel_to_iso(raw: str, now: datetime | None = None) -> str:
    """'hace 3 semanas' → 'YYYY-MM-DD' (fecha de captura − delta)."""
    if not raw:
        return ""
    m = _REL_DATE_RE.search(raw)
    if not m:
        return ""
    num = int(m.group("num")) if m.group("num") else 1
    unit = m.group("unit").lower()
    now = now or datetime.now(timezone.utc)
    if unit.startswith("min"):
        delta = timedelta(minutes=num)
    elif unit.startswith("h"):
        delta = timedelta(hours=num)
    elif unit.startswith("sem"):
        delta = timedelta(weeks=num)
    elif unit.startswith("mes"):
        delta = timedelta(days=30 * num)
    elif unit.startswith("a"):
        delta = timedelta(days=365 * num)
    else:  # día / d
        delta = timedelta(days=num)
    return (now - delta).date().isoformat()

REACTION_KEYS = {
    "me gusta": "r_like", "like": "r_like",
    "me encanta": "r_love", "love": "r_love",
    "me asombra": "r_wow", "wow": "r_wow",
    "me divierte": "r_haha", "haha": "r_haha",
    "me entristece": "r_sorry", "sorry": "r_sorry",
    "me enoja": "r_angry", "angry": "r_angry",
}

# reaction_type de GraphQL → campo CSV (CARE cuenta como LIKE)
GRAPHQL_RX_FIELDS = {
    "LIKE": "r_like", "LOVE": "r_love", "WOW": "r_wow",
    "HAHA": "r_haha", "SORRY": "r_sorry", "ANGRY": "r_angry",
    "CARE": "r_like",
}

POST_URL_RE = re.compile(
    r"https?://(www\.)?facebook\.com/.*?"
    r"(story_fbid=|posts/|videos/|reel/|photos/|permalink\.php)"
    r"[^\s]*",
    re.I,
)

UI_COMMENT_NOISE = re.compile(
    r"^(Responder|Traducir|Ver más|Ver todo|Me gusta|Compartir|Comentar|"
    r"Guardar|Reaccionar|\d+\s*min|\d+\s*h|\d+\s*d|\d+\s*años?)\b",
    re.I,
)

# Pausa y silencia todos los <video>: los reels re-renderizan el panel de
# comentarios mientras reproducen (labels oscilan) y pueden crashear el browser.
JS_PAUSE_VIDEOS = """() => {
  let n = 0;
  document.querySelectorAll('video').forEach(v => {
    try { v.pause(); v.muted = true; n++; } catch (e) {}
  });
  return n;
}"""

# fetch GraphQL desde la propia página (sesión/cookies/lsd válidos) — usado para
# paginar comentarios de reels más allá del techo de la UI (~36).
JS_FETCH_GQL = """async (args) => {
  const strip = ['host','content-length','connection','cookie','accept-encoding','origin'];
  const headers = {};
  for (const [k, v] of Object.entries(args.headers)) {
    if (strip.includes(k.toLowerCase())) continue;
    headers[k] = v;
  }
  try {
    const r = await fetch(args.url, {method: 'POST', credentials: 'include',
                                     headers, body: args.body});
    const t = await r.text();
    return {status: r.status, text: t};
  } catch (e) {
    return {status: -1, text: String(e)};
  }
}"""

# doc_id de CommentsListComponentsPaginationQuery (FB web, nov 2026)
GQL_PAG_DOC_ID = "40038128942501746"


def log(msg: str) -> None:
    try:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    except UnicodeEncodeError:
        print(
            f"[{datetime.now().strftime('%H:%M:%S')}] {msg.encode('ascii', 'replace').decode()}",
            flush=True,
        )


# aria-labels de desglose de reacciones del POST (no de comentarios)
RX_LABEL_FIELDS = [
    (r"Me gusta:\s*([\d.,]+)", "r_like"),
    (r"Like:\s*([\d.,]+)", "r_like"),
    (r"Me encanta:\s*([\d.,]+)", "r_love"),
    (r"Love:\s*([\d.,]+)", "r_love"),
    (r"Me asombra:\s*([\d.,]+)", "r_wow"),
    (r"Wow:\s*([\d.,]+)", "r_wow"),
    (r"Me divierte:\s*([\d.,]+)", "r_haha"),
    (r"Haha:\s*([\d.,]+)", "r_haha"),
    (r"Me entristece:\s*([\d.,]+)", "r_sorry"),
    (r"Sorry:\s*([\d.,]+)", "r_sorry"),
    (r"Me enoja:\s*([\d.,]+)", "r_angry"),
    (r"Angry:\s*([\d.,]+)", "r_angry"),
    (r"Me preocupa:\s*([\d.,]+)", "r_like"),  # CARE → like
]


def _pick_main_article(page):
    """El artículo del POST (no un comentario ni el feed de fondo).

    En permalink, FB suele abrir el post en un dialog/modal — preferir ahí.
    """
    def score(art) -> tuple[int, int]:
        try:
            labels = [
                (el.get_attribute("aria-label") or "")
                for el in art.locator("[aria-label]").all()
            ]
        except Exception:
            return (-1, -1)
        joined = " | ".join(labels)
        has_c = int(
            "Comentar la publicaci" in joined or "Comment on the post" in joined
        )
        has_s = int("Compartir" in joined or "Share " in joined or "Share" in joined)
        has_rx = sum(1 for lab in labels if "personas" in lab or "people" in lab)
        has_metrics = int(
            any("comentarios" in lab for lab in labels)
            and any("compartida" in lab or "shared" in lab for lab in labels)
        )
        return (has_c + has_s + has_metrics, has_rx)

    # 1) Dentro de dialogs (permalink en modal)
    dialogs = page.locator('div[role="dialog"]')
    for di in range(min(dialogs.count(), 3)):
        arts = dialogs.nth(di).locator('div[role="article"]')
        best = None
        best_sc = (-1, -1)
        for i in range(min(arts.count(), 8)):
            art = arts.nth(i)
            sc = score(art)
            if sc > best_sc:
                best_sc = sc
                best = art
        if best is not None and best_sc[0] >= 2:
            return best

    # 2) Artículos de la página
    arts = page.locator('div[role="article"]')
    best = None
    best_sc = (-1, -1)
    for i in range(min(arts.count(), 15)):
        art = arts.nth(i)
        sc = score(art)
        if sc > best_sc:
            best_sc = sc
            best = art
    if best is not None and best_sc[0] >= 2:
        return best
    return arts.first if arts.count() else None


def extract_post_dom(page, is_reel: bool = False) -> dict:
    data: dict = {
        "page_name": "",
        "post_date": "",
        "message_snippet": "",
        "r_like": "", "r_love": "", "r_wow": "",
        "r_haha": "", "r_sorry": "", "r_angry": "",
        "comments_count": "",
        "shares_count": "",
        "notes": "",
    }

    art = None if is_reel else _pick_main_article(page)
    if art is None:
        data["notes"] = "no_article"
        # reels/videos no tienen div[role="article"]: fallback por meta tags.
        # evaluate (0 s) en vez de locator: og:title NO existe en reels y el
        # locator con timeout default esperaba 30 s (la página podía morir
        # durante esa espera y nunca llegaba el clic al panel de comentarios).
        try:
            t = page.evaluate(
                "() => (document.querySelector('meta[property=\"og:title\"]')||{}).content || ''"
            ) or ""
        except Exception:
            t = ""
        if not t or t.strip().lower() in ("facebook", ""):
            try:
                t = page.title() or ""
            except Exception:
                t = ""
        t = t.strip()
        t = re.sub(r"\s*[·|\-–]\s*Facebook\s*$", "", t, flags=re.I).strip()
        if t and t.lower() != "facebook":
            cand = re.split(r"\s[·|\-–]\s| \| ", t)[0].strip()[:80]
            # reels: title suele ser "Facebook – …" o "(1) Facebook" (badge)
            if cand and not cand.lower().endswith("facebook"):
                data["page_name"] = cand
        return data

    labels: list[str] = []
    try:
        for el in art.locator("[aria-label]").all():
            lab = el.get_attribute("aria-label") or ""
            if lab:
                labels.append(lab)
    except Exception:
        pass

    # --- Autor ---
    for lab in labels:
        # "Comentar la publicación de Portoviejo Informa, 15 comentarios"
        m = re.search(
            r"(?:Comentar la publicaci[oó]n de|Comment on the post by)\s+(.+?)(?:,\s*\d+|$)",
            lab,
        )
        if m:
            data["page_name"] = m.group(1).strip()
            break
    if not data["page_name"]:
        try:
            h = art.locator("h2 a, h3 a").first
            if h.count():
                data["page_name"] = (h.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass

    # --- Comentarios / shares desde aria-label ---
    for lab in labels:
        if not data["comments_count"]:
            m = re.search(r"(\d[\d.,]*)\s+comentarios?", lab, re.I)
            if m and ("Comentar" in lab or "comment" in lab.lower()):
                v = parse_int(m.group(1))
                if v is not None:
                    data["comments_count"] = str(v)
        if not data["shares_count"]:
            m = re.search(r"(\d[\d.,]*)\s+veces compartida", lab, re.I)
            if m:
                v = parse_int(m.group(1))
                if v is not None:
                    data["shares_count"] = str(v)
            else:
                m = re.search(r"(\d[\d.,]*)\s+veces compartido", lab, re.I)
                if m:
                    v = parse_int(m.group(1))
                    if v is not None:
                        data["shares_count"] = str(v)

    # --- Desglose por tipo: "Me gusta: 187 personas" (del POST) ---
    rx_sum = 0
    for lab in labels:
        # excluir etiquetas de comentarios ("1 reacción; mira quién...")
        if "reaccionó a esto" in lab or "reaccionado" in lab:
            continue
        for pat, field in RX_LABEL_FIELDS:
            m = re.search(pat, lab, re.I)
            if m:
                v = parse_int(m.group(1))
                if v is not None and v > 0:
                    # CARE se suma a like
                    if field == "r_like" and data["r_like"]:
                        prev = int(data["r_like"] or 0)
                        # solo sumar si es label distinto (Me preocupa vs Me gusta)
                        if "preocupa" in lab.lower() or "care" in lab.lower():
                            data["r_like"] = str(prev + v)
                            rx_sum += v
                            continue
                    data[field] = str(v)
                    rx_sum += v

    # --- Total de reacciones: primer número en la barra de feedback ---
    # Estructura visible: [iconos] 216 | 15 comentarios | 31 compartidas
    total_rx = None
    try:
        # números cortos dentro del artículo, en orden
        nums = []
        for el in art.locator("span, div").all():
            try:
                t = (el.inner_text(timeout=150) or "").strip()
            except Exception:
                continue
            t = t.replace("\u00a0", "").strip()
            if t and len(t) <= 8 and re.match(r"^[\d.,]+[KMBkmb]?$", t):
                v = parse_int(t)
                if v is not None:
                    nums.append(v)
        # el total de reacciones suele ser el primer número >= suma de desglose
        # y distinto de comments/shares ya capturados
        comments_v = int(data["comments_count"] or 0)
        shares_v = int(data["shares_count"] or 0)
        for v in nums:
            if v == comments_v or v == shares_v:
                continue
            if rx_sum and v < rx_sum:
                continue
            total_rx = v
            break
    except Exception:
        pass

    if total_rx:
        data["notes"] = (data.get("notes", "") + f" rx_total={total_rx}").strip()
        # si el desglose no cuadra con el total, anotar
        if rx_sum and rx_sum != total_rx:
            data["notes"] = (data["notes"] + f" rx_sum_partial={rx_sum}").strip()

    # --- Fecha: preferir cabecera del post, nunca fechas de comentarios ---
    month_re = (
        r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|"
        r"octubre|noviembre|diciembre|January|February|March|April|May|"
        r"June|July|August|September|October|November|December"
    )
    abs_date_re = re.compile(
        rf"(?:lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo),?\s+"
        rf"\d{{1,2}}\s+de\s+(?:{month_re})\s+de\s+202\d"
        rf"(?:\s+a\s+las\s+\d{{1,2}}:\d{{2}}\s*(?:a\.?\s?m\.?|p\.?\s?m\.?))?",
        re.I,
    )

    def _from_unix(s: str) -> str:
        if s and s.isdigit() and int(s) > 1_600_000_000:
            return datetime.fromtimestamp(int(s), tz=timezone.utc).isoformat()
        return ""

    # 1) abbr[data-utime] solo en la cabecera (no en comentarios)
    try:
        for abbr in art.locator("abbr[data-utime]").all():
            # si el abbr está después de un "Comentario de", ignorar
            try:
                parent_txt = abbr.evaluate(
                    "el => { let p = el; for (let i=0;i<8&&p;i++,p=p.parentElement) {"
                    " if ((p.getAttribute('aria-label')||'').startsWith('Comentario de')) return 'C';"
                    " } return ''; }"
                )
            except Exception:
                parent_txt = ""
            if parent_txt == "C":
                continue
            utime = abbr.get_attribute("data-utime") or ""
            d = _from_unix(utime)
            if d:
                data["post_date"] = d
                break
    except Exception:
        pass

    # 2) aria-labels con fecha absoluta ANTES del primer "Comentario de"
    if not data["post_date"]:
        for lab in labels:
            if lab.startswith("Comentario de") or lab.startswith("Comment by"):
                break
            m = abs_date_re.search(lab)
            if m:
                data["post_date"] = m.group(0).strip()
                break

    # 3) Cabecera del dialog o del artículo (texto antes del cuerpo)
    if not data["post_date"]:
        try:
            dlg = page.locator('div[role="dialog"]').first
            if dlg.count() and dlg.is_visible(timeout=500):
                header_txt = dlg.inner_text(timeout=2000) or ""
            else:
                header_txt = art.inner_text(timeout=2000) or ""
        except Exception:
            header_txt = ""
        # cortar en el primer comentario para no colgar fecha de reply
        cut = re.search(r"Comentario de |Comment by ", header_txt)
        if cut:
            header_txt = header_txt[: cut.start()]
        m = abs_date_re.search(header_txt[:600])
        if m:
            data["post_date"] = m.group(0).strip()

    # 4) time[datetime] en la cabecera
    if not data["post_date"]:
        try:
            tm = art.locator("time[datetime]").first
            if tm.count():
                dt = tm.get_attribute("datetime") or ""
                if dt:
                    data["post_date"] = dt.strip()
        except Exception:
            pass

    # --- Texto del post ---
    for sel in [
        '[data-ad-preview="message"]',
        'div[dir="auto"]',
        'div[dir="ltr"]',
    ]:
        try:
            locs = art.locator(sel)
            n = min(locs.count(), 10)
            for i in range(n):
                try:
                    t = (locs.nth(i).inner_text(timeout=600) or "").strip()
                except Exception:
                    continue
                if t and len(t) > 15 and "Comentario de" not in t:
                    data["message_snippet"] = t[:200].replace("\n", " ")
                    break
            if data["message_snippet"]:
                break
        except Exception:
            continue

    return data


def clean_url(url: str) -> str:
    return url.strip().lstrip("\ufeff").replace("\u200b", "").strip()


def sanitize_cell(v) -> str:
    if v is None:
        return ""
    s = str(v)
    return re.sub(r"[\r\n]+", " ", s).strip()


def read_links(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8-sig")
    links: list[str] = []
    for line in text.splitlines():
        line = clean_url(line)
        if not line or line.startswith("#"):
            continue
        # primer token de la línea
        token = clean_url(line.split()[0])
        if POST_URL_RE.search(token):
            links.append(token)
        else:
            log(f"AVISO (omitida, no parece URL de post): {token[:80]}")
    seen: set[str] = set()
    out: list[str] = []
    for u in links:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def parse_int(text: str | None) -> int | None:
    if not text:
        return None
    t = text.strip().replace("\u00a0", "").replace(" ", "")
    t = t.replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if not m:
        return None
    num = m.group(1)
    try:
        if "k" in text.lower():
            return int(float(num) * 1000)
        if re.search(r"\d\s*m\b", text.lower()):
            return int(float(num) * 1_000_000)
        return int(float(num))
    except ValueError:
        return None


def ensure_csv(path: Path, cols: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.stat().st_size == 0:
        with path.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=cols).writeheader()
        return
    # si el header no termina en salto de línea (por Set-Content -NoNewline), arreglarlo
    raw = path.read_bytes()
    if not raw.endswith(b"\n") and not raw.endswith(b"\r\n"):
        with path.open("a", encoding="utf-8") as f:
            f.write("\n")


def append_rows(path: Path, cols: list[str], rows: list[dict]) -> None:
    if not rows:
        return
    ensure_csv(path, cols)
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        for r in rows:
            w.writerow({k: sanitize_cell(r.get(k, "")) for k in cols})


# ---------------------------------------------------------------------------
# Interceptación GraphQL → métricas del post
# ---------------------------------------------------------------------------

def _walk_json(node, found: list[dict]) -> None:
    if isinstance(node, dict):
        candidate: dict = {}

        rc = node.get("reaction_count")
        if isinstance(rc, int) and rc >= 0:
            candidate["reaction_total"] = rc

        # desglose por tipo (varias formas de FB)
        for key in ("reaction_count_by_type", "reaction_by_type",
                    "reactions_by_type", "top_reactions"):
            blk = node.get(key)
            if not isinstance(blk, dict):
                continue
            # {LIKE: 1, ...} plano
            for k, v in blk.items():
                if k.upper() in GRAPHQL_RX_FIELDS and isinstance(v, (int, float)):
                    candidate.setdefault("by_type", {})[k.upper()] = int(v)
            # {nodes: [{reaction_type, count}]}
            for arr_key in ("nodes", "edges", "list"):
                arr = blk.get(arr_key)
                if not isinstance(arr, list):
                    continue
                for item in arr:
                    if not isinstance(item, dict):
                        continue
                    inner = item.get("node", item)
                    rtype = inner.get("reaction_type") or inner.get("type")
                    cnt = inner.get("count") or inner.get("reaction_count")
                    if rtype and isinstance(cnt, (int, float)):
                        candidate.setdefault("by_type", {})[
                            str(rtype).upper()
                        ] = int(cnt)

        # comentarios
        cc = node.get("comment_count")
        if isinstance(cc, int):
            candidate["comments_count"] = cc
        elif isinstance(cc, dict):
            if isinstance(cc.get("total_count"), int):
                candidate["comments_count"] = cc["total_count"]
        tlc = node.get("top_level_comments")
        if isinstance(tlc, dict) and isinstance(tlc.get("total_count"), int):
            candidate["comments_count"] = tlc["total_count"]
        if isinstance(node.get("comment_total_count"), int):
            candidate["comments_count"] = node["comment_total_count"]

        # shares
        sc = node.get("share_count")
        if isinstance(sc, int):
            candidate["shares_count"] = sc
        elif isinstance(sc, dict) and isinstance(sc.get("count"), int):
            candidate["shares_count"] = sc["count"]
        if isinstance(node.get("share_count"), dict):
            pass

        # fecha
        ct = node.get("creation_time")
        if isinstance(ct, int) and ct > 1_000_000_000:
            candidate["creation_time"] = ct

        # texto (para anclar al post correcto)
        msg = node.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("text"), str):
            candidate["message"] = msg["text"]
        elif isinstance(msg, str):
            candidate["message"] = msg
        if isinstance(node.get("story"), str):
            candidate.setdefault("story", node["story"])

        if candidate:
            found.append(candidate)

        for v in node.values():
            _walk_json(v, found)
    elif isinstance(node, list):
        for item in node:
            _walk_json(item, found)


def _merge_metrics(dst: dict, src: dict) -> None:
    # creation_time / message: primer valor gana si ya hay
    for key in ("reaction_total", "comments_count", "shares_count"):
        if key in src and src[key] is not None:
            dst[key] = src[key]
    if "by_type" in src:
        dst.setdefault("by_type", {}).update(src["by_type"])
    if "creation_time" in src and "creation_time" not in dst:
        dst["creation_time"] = src["creation_time"]
    if "message" in src and not dst.get("message"):
        dst["message"] = src["message"]


class GraphQLMetrics:
    """Escucha respuestas de la página y acumula métricas del post."""

    def __init__(self) -> None:
        self.metrics: dict = {}
        self.hits = 0

    def on_response(self, response) -> None:
        try:
            url = response.url
        except Exception:
            return
        if not any(s in url for s in ("graphql", "ajax/api", "/api/graphql")):
            return
        try:
            if response.status != 200:
                return
            text = response.text()
        except Exception:
            return
        if not text:
            return
        # FB a veces antepone for (;;);
        if text.startswith("for (;;);"):
            text = text[7:]
        docs = _loads_all(text)
        if not docs:
            return
        found: list[dict] = []
        try:
            for d in docs:
                _walk_json(d, found)
        except Exception:
            return
        if not found:
            return
        # elegir el candidato más completo
        found.sort(
            key=lambda c: (
                int("reaction_total" in c)
                + int("comments_count" in c)
                + int("shares_count" in c)
                + int("by_type" in c)
            ),
            reverse=True,
        )
        _merge_metrics(self.metrics, found[0])
        self.hits += 1


def apply_metrics_to_row(row: dict, metrics: dict) -> None:
    """Completa campos vacíos desde GraphQL. No pisa valores ya obtenidos del DOM."""
    if metrics.get("reaction_total") is not None and not row.get("reaction_total"):
        row["reaction_total"] = str(int(metrics["reaction_total"]))
    if metrics.get("reaction_total") is not None:
        has_rx = any(row.get(f) for f in
                     ("r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry"))
        if not has_rx:
            total = int(metrics["reaction_total"])
            by_type = metrics.get("by_type") or {}
            if by_type:
                for gkey, field in GRAPHQL_RX_FIELDS.items():
                    if gkey in by_type:
                        val = int(by_type[gkey])
                        if gkey == "CARE":
                            prev = int(row.get(field) or 0)
                            row[field] = str(prev + val)
                        else:
                            row[field] = str(val)
            else:
                row["r_like"] = str(total)
                row["notes"] = (row.get("notes", "") + " total_only").strip()
    if metrics.get("comments_count") is not None and not row.get("comments_count"):
        row["comments_count"] = str(int(metrics["comments_count"]))
    if metrics.get("shares_count") is not None and not row.get("shares_count"):
        row["shares_count"] = str(int(metrics["shares_count"]))
    # creation_time de GraphQL solo si el DOM no trajo fecha
    # (y solo si parece de la campaña 2026, no basura de otros nodos)
    if metrics.get("creation_time") and not str(row.get("post_date") or "").strip():
        ct = int(metrics["creation_time"])
        if 1_760_000_000 <= ct <= 1_800_000_000:  # ~oct 2026-ene 2027 (antes el tope quedaba en jun-2026)
            row["post_date"] = datetime.fromtimestamp(ct, tz=timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Login / DOM
# ---------------------------------------------------------------------------

def ensure_login(page, browser_context) -> None:
    if AUTH_STATE.exists():
        log(f"Sesión existente: {AUTH_STATE}")
        return
    log("No hay estado de sesión. Abriendo navegador para login…")
    page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=60000)
    print("\n*** Inicia sesión en Facebook en el navegador. ***")
    print("*** Cuando veas tu feed, vuelve a esta terminal y presiona Enter. ***")
    input("Enter para continuar y guardar sesión… ")
    AUTH_STATE.parent.mkdir(parents=True, exist_ok=True)
    browser_context.storage_state(path=str(AUTH_STATE))
    log(f"Sesión guardada en {AUTH_STATE}")


def scrape_comments(page, post_url: str, max_comments: int = 150, is_reel: bool = False) -> list[dict]:
    """Extrae comentarios: aria-labels 'Comentario de …' + click 'Ver más comentarios'."""
    rows: list[dict] = []
    seen: set[str] = set()

    def count_labels() -> int:
        try:
            return int(
                page.evaluate(
                    """(reel) => {
                      // posts: último dialog (evita labels del feed de fondo);
                      // reels: NO hay dialog — scoping a uno vacío daba siempre 0
                      let root = document;
                      if (!reel) {
                        const roots = [...document.querySelectorAll('div[role="dialog"]')];
                        if (roots.length) root = roots[roots.length-1];
                      }
                      let n=0;
                      root.querySelectorAll('[aria-label]').forEach(el => {
                        if ((el.getAttribute('aria-label')||'').startsWith('Comentario de')) n++;
                      });
                      return n;
                    }""",
                    is_reel,
                )
            )
        except Exception:
            return 0

    # botón de comentarios de la interfaz de reel: aria-label "Comentar, N
    # comentarios" — SOLO el visible dentro del viewport y más arriba (el del
    # reel actual; el del siguiente reel queda bajo el fold). Excluye los
    # propios labels ("Comentario de …") y "Bajar comentario".
    JS_CLICK_COMMENTS_BTN = """() => {
      const vh = window.innerHeight;
      const cands = [...document.querySelectorAll('[aria-label]')].filter(el => {
        const al = (el.getAttribute('aria-label')||'').toLowerCase();
        if (!al.includes('comentario')) return false;
        if (al.startsWith('comentario de')) return false;
        if (al.includes('bajar comentario')) return false;
        if (al.includes('comentar la publicaci')) return false;
        const r = el.getBoundingClientRect();
        return r.width >= 4 && r.height >= 4 && r.y >= 0 && r.y < vh;
      }).sort((a, b) => a.getBoundingClientRect().y - b.getBoundingClientRect().y);
      if (!cands.length) return 'none';
      const el = cands[0];
      try { el.click(); return 'clicked:' + (el.getAttribute('aria-label')||'').slice(0,50); }
      catch (e) { return 'err'; }
    }"""

    # fail-fast: página muerta (crash previo) → no gastar ciclos
    if page.is_closed():
        try:
            u = page.url
        except Exception:
            u = "?"
        log(f"    página cerrada antes de comentarios (url={u})")
        return []

    def reel_button_open() -> bool:
        """reel: clic en 'Comentar, N comentarios' (solo viewport) + poll."""
        for attempt in range(4):
            if count_labels() > 0:
                return True
            try:
                res = page.evaluate(JS_CLICK_COMMENTS_BTN)
                log(f"    botón comentarios reel: {res} (intento {attempt + 1})")
            except Exception as btn_err:
                if page.is_closed():
                    return False
                log(f"    botón comentarios reel: error {btn_err}")
            for _ in range(8):  # poll ~2s por intento
                time.sleep(0.25)
                if count_labels() > 0:
                    return True
        return False

    # abrir el dialog de comentarios (reels: PRIMERO el botón de su interfaz;
    # posts: selectores genéricos)
    opened = False
    if is_reel:
        opened = reel_button_open()
    if not opened:
        for sel in (
            '[aria-label*="comentarios"]',
            '[aria-label*="Comment"]',
            '[aria-label*="Comentar la"]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible(timeout=500):
                    loc.click(timeout=3500, force=True)
                    time.sleep(1.5)
                    opened = True
                    break
            except Exception:
                continue
    if not opened:
        try:
            page.get_by_text("comentarios", exact=False).first.click(timeout=2000, force=True)
            time.sleep(1.2)
        except Exception:
            pass
    # si aún 0 labels, esperar un poco más / reintentar click
    if count_labels() == 0 and not is_reel:
        time.sleep(1.0)
        try:
            page.locator('[aria-label*="comentarios"]').first.click(timeout=2000, force=True)
            time.sleep(1.5)
        except Exception:
            pass

    # pausar videos otra vez (el autoplay de reels puede haber reanudado)
    try:
        page.evaluate(JS_PAUSE_VIDEOS)
    except Exception:
        pass

    # orden "Todos los comentarios" (hoy por defecto viene "Más relevantes")
    JS_SORT_ALL = """async () => {
      const norm = s => (s||'').replace(/\\s+/g,' ').trim().toLowerCase();
      const sleep = ms => new Promise(r => setTimeout(r, ms));
      const vis = el => { const r = el.getBoundingClientRect(); return r.width>=4 && r.height>=4; };
      const btns = () => [...document.querySelectorAll(
        'div[role="button"],span[role="button"],a[role="button"],a[role="link"],div[tabindex="0"],span[tabindex="0"]'
      )];
      const isTrigger = el => {
        const t = norm(el.innerText);
        const al = (el.getAttribute('aria-label')||'').toLowerCase();
        if (t.includes('todos los comentarios') || al.includes('todos los comentarios')) return 'all';
        if (t.includes('relevantes') || t.includes('recientes') || t.includes('ordenar') ||
            al.includes('ordenar') || al.includes('relevantes') || al.includes('sort')) return 'sort';
        return null;
      };
      let trigger = null, already = false;
      for (const el of btns()) {
        if (!vis(el)) continue;
        const kind = isTrigger(el);
        if (kind === 'all') { already = true; trigger = el; break; }
        if (kind === 'sort') { trigger = el; break; }
      }
      if (!trigger) return 'not-found';
      try { trigger.click(); } catch (e) {}
      await sleep(already ? 500 : 700);
      const items = [...document.querySelectorAll('[role="menuitem"],[role="menuitemradio"],div[role="button"],span[role="button"]')]
        .filter(el => {
          const t = norm(el.innerText);
          return (t === 'todos los comentarios' || t === 'all comments') && vis(el);
        });
      for (const it of items) {
        if (it === trigger) continue;
        try { it.click(); await sleep(400); return 'set-todos'; } catch (e) {}
      }
      return already ? 'already' : 'trigger-only';
    }"""
    try:
        sort_res = page.evaluate(JS_SORT_ALL)
        log(f"    orden comentarios: {sort_res}")
        if sort_res == "set-todos":
            time.sleep(1.0)
    except Exception as sort_err:
        log(f"    orden comentarios: fallo ({sort_err})")

    # scroll: contenedor scrollable con más altura (infinite scroll de comentarios)
    # allowWindow=false (reels): NO existen dialogs en reels; los comentarios viven
    # en un panel lateral inline. Solo se hace scroll del scrollable que CONTIENE
    # los labels — jamás el feed (scroll de página en /reel/ navega al siguiente
    # reel y desmonta el panel).
    JS_SCROLL_DIALOG = """(allowWindow) => {
      const findPanel = () => {
        const labels = [...document.querySelectorAll('[aria-label^="Comentario de"]')];
        if (!labels.length) return null;
        // 1) ancestro scrollable más cercano
        let el = labels[0].parentElement;
        while (el && el !== document.body) {
          const s = getComputedStyle(el);
          if (s.overflowY === 'auto' || s.overflowY === 'scroll') return el;
          el = el.parentElement;
        }
        // 2) scrollable que contiene un label y NO contiene videos (el feed sí)
        const scrollables = [...document.querySelectorAll('*')].filter(x => {
          const s = getComputedStyle(x);
          return (s.overflowY === 'auto' || s.overflowY === 'scroll') &&
                 x.scrollHeight - x.clientHeight > 30;
        });
        return scrollables.find(sc => sc.contains(labels[0]) && !sc.querySelector('video')) || null;
      };
      if (!allowWindow) {
        const panel = findPanel();
        if (panel) { panel.scrollTop = panel.scrollHeight; return 'panel'; }
        return 'reel-wait';
      }
      const roots = [...document.querySelectorAll('div[role="dialog"]')];
      const scope = roots.length ? roots[roots.length-1] : document.body;
      let best = null, bestOver = 0;
      scope.querySelectorAll('*').forEach(el => {
        const s = getComputedStyle(el);
        if (s.overflowY !== 'auto' && s.overflowY !== 'scroll') return;
        const over = el.scrollHeight - el.clientHeight;
        if (over > bestOver + 30) { bestOver = over; best = el; }
      });
      if (best) { best.scrollTop = best.scrollHeight; return 'inner'; }
      // fallback: scroll de la pagina (comentarios inline, sin dialog)
      window.scrollBy(0, Math.round(window.innerHeight * 0.9));
      if (document.scrollingElement) {
        document.scrollingElement.scrollTop = document.scrollingElement.scrollHeight;
      }
      scope.scrollTop = scope.scrollHeight;
      return 'window';
    }"""

    JS_EXPAND = """(scopeMode) => {
      const norm = s => (s||'').replace(/\\s+/g,' ').trim().toLowerCase();
      let roots = null;
      if (scopeMode === 'panel') {
        // reels: clicks SOLO dentro del panel de comentarios (el scrollable que
        // contiene los labels); sin panel → nada (evita clics al feed de fondo)
        const labels = [...document.querySelectorAll('[aria-label^="Comentario de"]')];
        let panel = null;
        if (labels.length) {
          let el = labels[0].parentElement;
          while (el && el !== document.body) {
            const s = getComputedStyle(el);
            if (s.overflowY === 'auto' || s.overflowY === 'scroll') { panel = el; break; }
            el = el.parentElement;
          }
          if (!panel) {
            const scrollables = [...document.querySelectorAll('*')].filter(x => {
              const s = getComputedStyle(x);
              return (s.overflowY === 'auto' || s.overflowY === 'scroll') &&
                     x.scrollHeight - x.clientHeight > 30;
            });
            panel = scrollables.find(sc => sc.contains(labels[0]) && !sc.querySelector('video')) || null;
          }
        }
        if (!panel) return {rep: 0, more: null, note: 'no-panel'};
        roots = [...panel.querySelectorAll(
          'div[role="button"],span[role="button"],a[role="link"],a,div[tabindex="0"]'
        )];
      } else {
        roots = [...document.querySelectorAll(
          'div[role="button"],span[role="button"],a[role="link"],a,div[tabindex="0"]'
        )];
      }
      const nodes = roots;
      let clickedRep = 0;
      let clickedMore = null;
      for (const el of nodes) {
        const t = norm(el.innerText);
        if (!t || t.length > 70) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        // respuestas (máx 4 por llamada)
        if (clickedRep < 4 && (
          /^ver \\d+ respuestas?$/.test(t) ||
          t === 'ver las respuestas' ||
          t === 'ver respuestas' ||
          t === 'view replies'
        )) {
          try { el.click(); clickedRep++; } catch (e) {}
          continue;
        }
        // solo botones explícitos de cargar más comentarios (no 'Ver más' del post)
        if (!clickedMore && (
          t.includes('ver más comentarios') ||
          t.includes('ver mas comentarios') ||
          t === 'view more comments' ||
          t === 'cargar más comentarios'
        )) {
          try { el.click(); clickedMore = t; } catch (e) {}
        }
      }
      return {rep: clickedRep, more: clickedMore};
    }"""

    def expand_once() -> None:
        # reels: re-pausar en cada ciclo (el autoplay puede reanudarse)
        try:
            page.evaluate(JS_PAUSE_VIDEOS)
        except Exception:
            pass
        # scroll primero (dispara infinite scroll + GraphQL)
        try:
            page.evaluate(JS_SCROLL_DIALOG, not is_reel)
        except Exception:
            pass
        time.sleep(0.15)
        try:
            page.evaluate(JS_EXPAND, 'panel' if is_reel else 'doc')
        except Exception:
            pass
        time.sleep(0.7)
        try:
            page.evaluate(JS_SCROLL_DIALOG, not is_reel)
        except Exception:
            pass

    # fase de carga — corte por el MEJOR conteo visto (los reels oscilan:
    # 66→0→46…; con el valor instantáneo el loop cortaba prematuramente)
    best_seen = -1
    no_grow = 0
    for cycle in range(100):
        if page.is_closed():
            log("    página cerrada → cortando loop de carga")
            break
        cur = count_labels()
        if cur >= max_comments:
            break
        expand_once()
        cur2 = count_labels()
        # reel: el panel desapareció (o se cerró) → reabrir sin tocar la página
        if is_reel and cur2 == 0 and best_seen > 0:
            try:
                page.evaluate(JS_PAUSE_VIDEOS)
                res = page.evaluate(JS_CLICK_COMMENTS_BTN)
                time.sleep(1.5)
                cur2 = count_labels()
                log(f"    panel reel reabierto: {res} → {cur2} labels")
            except Exception:
                pass
        if cur2 > best_seen:
            best_seen = cur2
            no_grow = 0
        else:
            no_grow += 1
        if cycle % 3 == 0:
            log(f"    carga comentarios: {cur2} labels (mejor {best_seen}) (ciclo {cycle})")
        if best_seen >= max_comments:
            break
        # scroll infinito a veces tarda: más paciencia
        if no_grow >= 10 and best_seen > 0:
            break
        if no_grow >= 12 and best_seen <= 0:
            break

    total_labels = count_labels()
    log(f"    labels aria: {total_labels}")

    # recolectar: preferir scope del dialog para evitar duplicados del feed de fondo
    els = None
    n = 0
    try:
        dlg = page.locator('div[role="dialog"]')
        if dlg.count():
            els = dlg.last.locator('[aria-label^="Comentario de"]')
            n = els.count()
        if n == 0:
            els = page.locator('[aria-label^="Comentario de"]')
            n = els.count()
    except Exception as n_err:
        log(f"    error locator comentarios: {n_err}")
        n = 0
        els = None

    log(f"    locator count: {n}")

    if els is not None:
        for i in range(min(n, max_comments + 80)):
            if len(rows) >= max_comments:
                break
            try:
                el = els.nth(i)
                label = el.get_attribute("aria-label") or ""
                if not label.startswith("Comentario de"):
                    continue
                # textContent funciona aunque esté fuera de viewport (virtualización)
                txt = el.evaluate(
                    "el => (el.innerText || el.textContent || '').trim()"
                ) or ""
                if not txt:
                    try:
                        el.scroll_into_view_if_needed(timeout=300)
                        txt = (el.inner_text(timeout=400) or "").strip()
                    except Exception:
                        txt = ""
                parsed = parse_comment_from_aria(label, txt, post_url)
                if not parsed:
                    continue
                key = ctext_key(post_url, parsed["comment_text"])
                if key in seen:
                    continue
                seen.add(key)
                rows.append(parsed)
            except Exception:
                continue

    log(f"    parseados: {len(rows)}")
    return rows[:max_comments]


def parse_comment_from_aria(label: str, body_text: str, post_url: str) -> dict | None:
    """label: 'Comentario de {autor} hace {tiempo}'
    body_text: '{autor} · {tiempo}{cuerpo}Me gustaResponderN'
    """
    # autor desde aria-label
    author = ""
    m = re.match(r"Comentario de\s+(.+?)\s+hace\s+", label, re.I)
    if m:
        author = m.group(1).strip()
    elif label.startswith("Comentario de "):
        author = label[len("Comentario de "):].strip()

    # tiempo desde aria → ISO (fecha de captura − delta)
    comment_date = ""
    raw_date = ""
    m2 = re.search(
        r"\bhace\s+(.+)$", label, re.I
    )
    if m2:
        raw_date = ("hace " + m2.group(1).strip()).strip()
        comment_date = rel_to_iso(raw_date)

    if not body_text:
        return None

    text = body_text.replace("\n", " ").strip()
    # quitar autor al inicio si está pegado
    if author and text.startswith(author):
        text = text[len(author):].strip()
    # quitar " · 10 sem" o "· hace 10 semanas" residual al inicio
    # (incluye caso pegado: "10 semDennys…" — sin \b tras la unidad)
    text = re.sub(r"^·\s*", "", text)
    text = re.sub(
        r"^(?:hace\s+)?(?:un|una|\d+)\s*"
        r"(?:min(?:uto)?s?|horas?|h|d[ií]as?|d|semanas?|sem|mes(?:es)?|a[ñn]os?)"
        r"(?:\s+|(?=[A-ZÁÉÍÓÚÑ\"'(\[]))?",
        "",
        text,
        count=1,
        flags=re.I,
    ).strip()
    # si aún empieza con "10 sem" pegado a minúscula rara
    text = re.sub(r"^\d+\s*sem(?=[A-Za-zÁÉÍÓÚÑáéíóúñ])", "", text).strip()

    # likes: número antes de Me gusta / al final
    likes = ""
    m_like = re.search(r"(\d+)\s*Me gusta", text, re.I)
    if m_like:
        likes = m_like.group(1)
        text = text[: m_like.start()] + text[m_like.end():]
    # quitar chrome final: Responder N / Me gusta / Compartir
    text = re.sub(r"\bMe gusta\b", "", text, flags=re.I)
    text = re.sub(r"\bResponder\s*\d*\b", "", text, flags=re.I)
    text = re.sub(r"\bCompartir\b", "", text, flags=re.I)
    text = re.sub(r"\s{2,}", " ", text).strip(" ·\t-")

    if not text or len(text) < 2:
        return None
    if text.lower() in ("responder", "me gusta", "traducir", "ver más"):
        return None

    return {
        "post_url": post_url,
        "comment_date": comment_date,
        "comment_text": text[:1500],
        "comment_likes": likes,
        "author_hash": hash_author(author),
        "candidate_target": "",
        "sentiment_hint": "",
        "captured_by": "scrape_posts",
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "notes": f"raw_date={raw_date}" if raw_date else "",
    }


def clean_comment_text(raw: str) -> str:
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    # quitar líneas que son puro chrome de UI
    lines = [ln for ln in lines if not UI_COMMENT_NOISE.match(ln)]
    # quitar "Responder N" al final de cualquier línea
    cleaned = []
    for ln in lines:
        ln = re.sub(r"\bResponder\s*\d*\b", "", ln, flags=re.I).strip()
        ln = re.sub(r"^·\s*", "", ln).strip()
        ln = re.sub(r"\s{2,}", " ", ln)
        if ln:
            cleaned.append(ln)
    if not cleaned:
        return ""
    # primera línea a veces es autor; si hay 2+ líneas unir todo como cuerpo
    body = " ".join(cleaned)
    # quitar timestamps tipo "2 min" pegados al inicio
    body = re.sub(r"^\·?\s*\d+\s*(min|h|d|sem|año)s?\s*", "", body, flags=re.I).strip()
    if body.lower() in ("responder", "traducir", "comentar", "me gusta", ""):
        return ""
    return body


class ReelGqlCapture:
    """Captura respuestas GraphQL de comentarios (preloading + paginación) en reels."""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def on_response(self, response) -> None:
        try:
            if "graphql" not in response.url or response.status != 200:
                return
            friendly = (response.request.headers or {}).get("x-fb-friendly-name", "")
            if "Comment" not in friendly:
                return
            txt = response.text()
        except Exception:
            return
        if txt.startswith("for (;;);"):
            txt = txt[7:]
        if len(txt) < 2000:
            return
        try:
            self.items.append({
                "friendly": friendly,
                "url": response.request.url,
                "body": response.request.post_data or "",
                "headers": dict(response.request.headers),
                "resp": txt,
            })
        except Exception:
            return


def _loads_all(text: str) -> list:
    """json.loads tolerante a JSONs concatenados (FB responde multi-doc)."""
    try:
        return [json.loads(text)]
    except Exception:
        pass
    dec = json.JSONDecoder()
    docs: list = []
    idx = 0
    try:
        while idx < len(text):
            while idx < len(text) and text[idx] in " \t\r\n":
                idx += 1
            if idx >= len(text):
                break
            obj, off = dec.raw_decode(text, idx)
            docs.append(obj)
            idx = off
    except Exception:
        pass
    return docs


def parse_gql_comments(resp_text: str, post_url: str) -> list[dict]:
    """Nodos __typename=Comment de una respuesta GraphQL → filas de comentarios."""
    docs = _loads_all(resp_text)
    if not docs:
        return []
    found: dict[str, dict] = {}

    def walk(node) -> None:
        if isinstance(node, dict):
            if node.get("__typename") == "Comment":
                body = node.get("body")
                text = body.get("text") if isinstance(body, dict) else None
                if isinstance(text, str) and text.strip():
                    key = str(node.get("legacy_fbid") or node.get("id") or "") or text[:60]
                    if key not in found:
                        found[key] = node
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for d in docs:
        walk(d)
    rows: list[dict] = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for node in found.values():
        text = " ".join(str(node["body"]["text"]).split())[:1500]
        if len(text) < 2:
            continue
        author = ""
        a = node.get("author")
        if isinstance(a, dict):
            author = str(a.get("name") or "")
        comment_date = ""
        ct = node.get("created_time")
        if isinstance(ct, int) and ct > 1_000_000_000:
            comment_date = datetime.fromtimestamp(ct, timezone.utc).date().isoformat()
        rows.append({
            "post_url": post_url,
            "comment_date": comment_date,
            "comment_text": text,
            "comment_likes": "",
            "author_hash": hash_author(author),
            "candidate_target": "",
            "sentiment_hint": "",
            "captured_by": "scrape_posts",
            "captured_at": now,
            "notes": "gql=1",
        })
    return rows


def _gql_post_extras(resp_text: str) -> dict:
    """creation_time y total_count de comentarios desde la respuesta preloading."""
    out: dict = {}
    docs = _loads_all(resp_text)
    if not docs:
        return out

    def walk(node) -> None:
        if isinstance(node, dict):
            if "creation_time" not in out:
                ct = node.get("creation_time")
                if isinstance(ct, int) and ct > 1_700_000_000:
                    out["creation_time"] = ct
            if "owner_name" not in out:
                o = node.get("owner")
                if (isinstance(o, dict) and isinstance(o.get("name"), str)
                        and o["name"].strip()
                        and o["name"].strip().lower() != "facebook"):
                    out["owner_name"] = o["name"].strip()
            cri = node.get("comment_rendering_instance")
            if isinstance(cri, dict):
                cc = cri.get("comments")
                if isinstance(cc, dict) and isinstance(cc.get("total_count"), int):
                    out["comment_total"] = cc["total_count"]
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for d in docs:
        walk(d)
    return out


def _pag_template_from(cap: "ReelGqlCapture") -> dict | None:
    """Template del request de CommentsListComponentsPaginationQuery: el capturado
    al clickear 'ver más comentarios'; si no, construido desde el preloading.
    OJO: otras queries contienen 'Pagination' (p. ej. respuestas de un comentario);
    hay que igualar la de lista de comentarios exacta."""
    for it in cap.items:
        if "CommentsListComponentsPagination" in it["friendly"] and it["body"]:
            return it
    pre = next((it for it in cap.items if "Preloading" in it["friendly"] and it["body"]), None)
    if not pre:
        return None
    from urllib.parse import parse_qsl, urlencode
    feedback_id = ""
    try:
        docs = _loads_all(pre["resp"])

        def walk(n) -> None:
            nonlocal feedback_id
            if feedback_id:
                return
            if isinstance(n, dict):
                cr = n.get("comment_list_renderer")
                if isinstance(cr, dict):
                    fb = cr.get("feedback")
                    if isinstance(fb, dict) and isinstance(fb.get("id"), str):
                        feedback_id = fb["id"]
                        return
                for v in n.values():
                    walk(v)
            elif isinstance(n, list):
                for item in n:
                    walk(item)
        for d in docs:
            walk(d)
    except Exception:
        return None
    if not feedback_id:
        return None
    parts = parse_qsl(pre["body"], keep_blank_values=True)
    relay_flags: dict = {}
    for k, v in parts:
        if k == "variables":
            try:
                jv0 = json.loads(v)
                relay_flags = {kk: vv for kk, vv in jv0.items()
                               if kk.startswith("__relay_internal__pv__")}
            except Exception:
                pass
    jv = {
        "commentsAfterCount": -1,
        "commentsAfterCursor": None,
        "commentsBeforeCount": None,
        "commentsBeforeCursor": None,
        "commentsIntentToken": None,
        "feedLocation": "COMET_MEDIA_VIEWER",
        "focusCommentID": None,
        "scale": 1,
        "targetDialect": None,
        "useDefaultActor": False,
        "id": feedback_id,
    }
    jv.update(relay_flags)
    out_parts = []
    for k, v in parts:
        if k == "variables":
            out_parts.append((k, json.dumps(jv, separators=(",", ":"))))
        elif k == "doc_id":
            out_parts.append((k, GQL_PAG_DOC_ID))
        else:
            out_parts.append((k, v))
    headers = dict(pre["headers"])
    headers["x-fb-friendly-name"] = "CommentsListComponentsPaginationQuery"
    return {"url": pre["url"], "body": urlencode(out_parts), "headers": headers,
            "friendly": "CommentsListComponentsPaginationQuery(build)"}


def gql_reel_supplement(
    page, cap: "ReelGqlCapture", post_url: str, max_comments: int
) -> tuple[list[dict], dict, str]:
    """Comentarios de reels vía GraphQL: la UI se detiene ~36, la cadena de
    paginación (CommentsListComponentsPaginationQuery) trae el resto.
    Devuelve (filas, extras_post, nota)."""
    if not cap.items:
        return [], {}, "gql_no_capture"
    rows: list[dict] = []
    seen: set[str] = set()
    for it in cap.items:
        for r in parse_gql_comments(it["resp"], post_url):
            k = ctext_key(post_url, r["comment_text"])
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    extras: dict = {}
    for it in cap.items:
        if "Preloading" in it["friendly"]:
            extras = _gql_post_extras(it["resp"])
            break
    tmpl = _pag_template_from(cap)
    if not tmpl:
        return rows, extras, "gql_no_template"
    # cadena SIEMPRE desde el end_cursor del preloading: re-petición barata,
    # dedupe por texto; no depende de cuántos 'ver más' clickeó la UI
    # (así se evita concluir 'completo' por una respuesta ajena sin next).
    cursor = ""
    for it in cap.items:
        if "Preloading" in it["friendly"]:
            m = re.search(r'"end_cursor":"([^"]+)"', it["resp"])
            if m and '"has_next_page":true' in it["resp"]:
                cursor = m.group(1)
            break
    if not cursor:
        return rows, extras, ("gql_small" if rows else "gql_no_cursor")
    from urllib.parse import parse_qsl, urlencode
    try:
        parts0 = parse_qsl(tmpl["body"], keep_blank_values=True)
    except Exception:
        return rows, extras, "gql_bad_template"
    vars0 = None
    for k, v in parts0:
        if k == "variables":
            try:
                vars0 = json.loads(v)
            except Exception:
                vars0 = None
    if not vars0:
        return rows, extras, "gql_bad_vars"
    hdrs = {k: v for k, v in tmpl["headers"].items()
            if k.lower() in ("content-type", "x-fb-friendly-name", "x-fb-lsd",
                             "referer", "x-fb-navigation-chain", "x-fb-entry-nonce")}
    seen_cursors: set[str] = set()
    pages = 0
    while cursor and pages < 40 and len(rows) < max_comments:
        if cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
        jv = dict(vars0)
        jv["commentsAfterCursor"] = cursor
        # normalizar: traer TODO lo que sigue (el template capturado puede traer
        # commentsAfterCount chico de la UI) y no arrastrar before-cursors
        jv["commentsAfterCount"] = -1
        jv["commentsBeforeCursor"] = None
        jv["commentsBeforeCount"] = None
        body = urlencode([
            (k, json.dumps(jv, separators=(",", ":")) if k == "variables" else v)
            for k, v in parts0
        ])
        try:
            out = page.evaluate(JS_FETCH_GQL,
                                {"url": tmpl["url"], "headers": hdrs, "body": body})
        except Exception:
            return rows, extras, f"gql_fetch_err pages={pages}"
        t = str(out.get("text") or "")
        if t.startswith("for (;;);"):
            t = t[7:]
        if out.get("status") != 200 or len(t) < 500:
            log(f"    gql chain: http={out.get('status')} len={len(t)} "
                f"preview={t[:120]!r}")
            return rows, extras, (
                f"gql_http_{out.get('status')} pages={pages} len={len(t)}"
            )
        n_before = len(rows)
        for r in parse_gql_comments(t, post_url):
            k = ctext_key(post_url, r["comment_text"])
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
        pages += 1
        m = re.search(r'"end_cursor":"([^"]+)"', t)
        if not m:
            log(f"    gql chain: stop sin end_cursor len={len(t)} "
                f"preview={t[:150]!r}")
            return rows[:max_comments], extras, (
                f"gql_pages={pages} gql_rows={len(rows)} chain_stop=no_cursor len={len(t)}"
            )
        if '"has_next_page":true' not in t:
            log(f"    gql chain: stop sin has_next len={len(t)} "
                f"page_rows={len(rows) - n_before} preview={t[:150]!r}")
            return rows[:max_comments], extras, (
                f"gql_pages={pages} gql_rows={len(rows)} chain_stop=no_next "
                f"len={len(t)}"
            )
        cursor = m.group(1)
        time.sleep(0.3)
    return rows[:max_comments], extras, f"gql_pages={pages} gql_rows={len(rows)}"


def scrape_one(
    context, url: str, need_comments: bool, max_comments: int = 150
) -> tuple[dict, list[dict]]:
    page = context.new_page()
    collector = GraphQLMetrics()
    page.on("response", collector.on_response)
    page.on("crash", lambda _: log("  PAGE CRASH (renderer)"))
    post_row: dict | None = None
    comment_rows: list[dict] = []
    is_reel = bool(re.search(r"/(reel|videos)/", url, re.I))
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        # pausar videos YA (reels: si reproducen, el panel oscila y puede crashear)
        try:
            nv = page.evaluate(JS_PAUSE_VIDEOS)
            if is_reel and nv:
                log(f"    videos pausados: {nv}")
        except Exception:
            pass
        try:
            # los reels no tienen div[role="article"]: esperar poco y seguir
            page.wait_for_selector(
                'div[role="article"]', timeout=4000 if is_reel else 12000
            )
        except PWTimeout:
            if "login" in page.url or "checkpoint" in page.url:
                log(f"  Sesión expirada o checkpoint: {page.url}")
                return {"notes": "login_required", "post_url": url}, []
        # dar tiempo a que lleguen respuestas GraphQL
        time.sleep(random.uniform(2.0, 3.5))
        try:
            # reels: NO wheel — en el feed de reels scrollear navega al
            # siguiente reel y desmonta/crashea el renderer actual
            if not is_reel:
                page.mouse.wheel(0, 300)
                time.sleep(0.8)
        except Exception:
            pass
        time.sleep(0.5)
        try:
            page.evaluate(JS_PAUSE_VIDEOS)
        except Exception:
            pass

        data = extract_post_dom(page, is_reel=is_reel)
        apply_metrics_to_row(data, collector.metrics)
        # sincronizar reaction_total (columna) <-> rx_total (notes, legacy)
        if not data.get("reaction_total"):
            m_rx = re.search(r"rx_total=(\d+)", data.get("notes") or "")
            if m_rx:
                data["reaction_total"] = m_rx.group(1)
        elif "rx_total=" not in (data.get("notes") or ""):
            data["notes"] = (
                (data.get("notes", "") + f" rx_total={data['reaction_total']}").strip()
            )

        data["post_url"] = url
        data["captured_by"] = "scrape_posts"
        data["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        data.setdefault("page_category", "")
        data.setdefault("candidate_mentions", "")
        if collector.hits == 0:
            data["notes"] = (data.get("notes", "") + " graphql_miss").strip()
        post_row = data

        if need_comments:
            log("  extrayendo comentarios…")
            gql_cap = ReelGqlCapture() if is_reel else None
            if gql_cap is not None:
                page.on("response", gql_cap.on_response)
            comment_rows = scrape_comments(page, url, max_comments=max_comments, is_reel=is_reel)
            if gql_cap is not None and not page.is_closed():
                gql_rows, extras, gql_note = gql_reel_supplement(
                    page, gql_cap, url, max_comments
                )
                if gql_rows:
                    gkeys = {ctext_key(url, r["comment_text"]) for r in gql_rows}
                    comment_rows = gql_rows + [
                        r for r in comment_rows
                        if ctext_key(url, r["comment_text"]) not in gkeys
                    ]
                if gql_note:
                    data["notes"] = ((data.get("notes") or "") + " " + gql_note).strip()
                ct = extras.get("creation_time")
                if ct and not str(data.get("post_date") or "").strip():
                    try:
                        data["post_date"] = datetime.fromtimestamp(
                            int(ct), tz=timezone.utc
                        ).isoformat(timespec="seconds")
                    except Exception:
                        pass
                tc = extras.get("comment_total")
                if tc and not str(data.get("comments_count") or "").strip():
                    data["comments_count"] = str(tc)
                onm = extras.get("owner_name")
                cur_pn = str(data.get("page_name") or "").strip()
                if onm and (not cur_pn or cur_pn.lower().endswith("facebook")):
                    data["page_name"] = onm
                comment_rows = comment_rows[:max_comments]
            log(f"  comentarios extraídos: {len(comment_rows)}")
            if page.is_closed():
                data["notes"] = (
                    (data.get("notes", "") + " page_closed_mid_comments").strip()
                )

        total_rx = 0
        for k in ("r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry"):
            try:
                total_rx += int(data.get(k) or 0)
            except ValueError:
                pass
        log(
            f"  OK {data.get('page_name', '?')[:30]} | "
            f"rx_total={total_rx} | "
            f"comentarios={data.get('comments_count', '?')} | "
            f"shares={data.get('shares_count', '?')} | "
            f"fecha={data.get('post_date') or '—'} | "
            f"gql_hits={collector.hits} | "
            f"notes={data.get('notes', '')}"
        )
    except Exception as e:
        log(f"  ERROR: {e}")
        post_row = {
            "post_url": url,
            "notes": sanitize_cell(f"error:{e}"),
            "captured_by": "scrape_posts",
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    finally:
        try:
            page.close()
        except Exception:
            pass
    return post_row or {}, comment_rows


def load_existing_posts() -> list[dict]:
    if not POSTS_CSV.exists():
        return []
    with POSTS_CSV.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def existing_comment_keys() -> set[str]:
    """Claves (post_url, sha256(texto)) ya presentes en comments_raw.csv."""
    keys: set[str] = set()
    if not COMMENTS_CSV.exists():
        return keys
    with COMMENTS_CSV.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            t = (r.get("comment_text") or "").strip()
            if t:
                keys.add(ctext_key(r.get("post_url") or "", t))
    return keys


def make_context(browser):
    return browser.new_context(
        viewport={"width": 1366, "height": 900},
        locale="es-EC",
        storage_state=str(AUTH_STATE) if AUTH_STATE.exists() else None,
    )


def scrape_with_retry(
    browser, context, url: str, need_comments: bool, max_comments: int,
    headless: bool = False, playwright=None,
):
    """scrape_one; si la página/navegador murió (crash de video) → recrear
    context (relanzando Chromium si el navegador murió) y reintentar hasta 2."""
    row, crows = scrape_one(context, url, need_comments=need_comments,
                            max_comments=max_comments)
    for attempt in range(1, 3):
        notes = str((row or {}).get("notes") or "")
        if "error:" not in notes and "page_closed_mid_comments" not in notes:
            break
        log(f"  página/contexto caído → recrear y reintentar ({attempt})")
        try:
            context.close()
        except Exception:
            pass
        try:
            if playwright is not None and not browser.is_connected():
                log("  navegador murió → relanzar Chromium")
                try:
                    browser.close()
                except Exception:
                    pass
                browser = playwright.chromium.launch(headless=headless)
            context = make_context(browser)
        except Exception as re_err:
            log(f"  reintento: no se pudo recrear contexto ({re_err})")
            break
        row, crows = scrape_one(context, url, need_comments=need_comments,
                                max_comments=max_comments)
    return browser, context, row, crows


def main() -> None:
    ap = argparse.ArgumentParser(description="Scraper de posts de Facebook")
    ap.add_argument("links_file", type=Path, help="TXT con URLs (una por línea)")
    ap.add_argument("--limit", type=int, default=0, help="Máx posts (0 = todos)")
    ap.add_argument("--top-comments", type=int, default=5,
                    help="Comentarios de los N posts con más reacciones (0 = todos los posts)")
    ap.add_argument("--max-comments", type=int, default=1000,
                    help="Tope de comentarios por post (0 = 1000)")
    ap.add_argument("--comments-only", action="store_true",
                    help="No re-scrapear métricas; solo comentar posts ya en posts_raw.csv")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    max_c = args.max_comments if args.max_comments > 0 else 1000

    def dedupe_new(rows: list[dict]) -> list[dict]:
        """Quita comentarios ya presentes en comments_raw.csv."""
        have = existing_comment_keys()
        out, skipped = [], 0
        for r in rows:
            k = ctext_key(r.get("post_url") or "", r.get("comment_text") or "")
            if k in have:
                skipped += 1
                continue
            have.add(k)
            out.append(r)
        if skipped:
            log(f"  dedupe vs archivo existente: {skipped} omitidos")
        return out

    if args.comments_only:
        posts_src = load_existing_posts()
        if not posts_src:
            print("No hay posts_raw.csv para --comments-only")
            sys.exit(1)
        ranked = posts_src
        if args.top_comments > 0:
            def rx_sum(r: dict) -> int:
                s = 0
                for k in ("r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry"):
                    try:
                        s += int(r.get(k) or 0)
                    except ValueError:
                        pass
                return s
            ranked = sorted(posts_src, key=rx_sum, reverse=True)[: args.top_comments]
        if args.limit > 0:
            ranked = ranked[: args.limit]
        log(f"comments-only: {len(ranked)} posts, max_comments={max_c}")
        ensure_csv(COMMENTS_CSV, COMMENTS_COLS)
        all_comments: list[dict] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=args.headless)
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="es-EC",
                storage_state=str(AUTH_STATE) if AUTH_STATE.exists() else None,
            )
            page = context.new_page()
            ensure_login(page, context)
            page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=45000)
            time.sleep(2)
            if "login" in page.url or "checkpoint" in page.url:
                log("Sesión inválida. Borra .auth/fb_state.json y repite el login.")
                browser.close()
                sys.exit(1)
            log("Sesión OK")
            for i, row in enumerate(ranked, 1):
                url = row.get("post_url") or ""
                if not url or row.get("notes") == "login_required":
                    continue
                log(f"[{i}/{len(ranked)}] {row.get('page_name','?')[:30]} | {url[:70]}")
                browser, context, _, crows = scrape_with_retry(
                    browser, context, url, need_comments=True, max_comments=max_c,
                    headless=args.headless, playwright=p,
                )
                crows = dedupe_new(crows)
                if crows:
                    all_comments.extend(crows)
                    append_rows(COMMENTS_CSV, COMMENTS_COLS, crows)
                log(f"  acumulado comentarios={len(all_comments)}")
                time.sleep(random.uniform(1.5, 3.0))
        log(f"Fin comments-only. +{len(all_comments)} → {COMMENTS_CSV}")
        try:
            browser.close()
        except Exception:
            pass
        return

    if not args.links_file.exists():
        print(f"No existe: {args.links_file}")
        sys.exit(1)

    links = read_links(args.links_file)
    if args.limit > 0:
        links = links[: args.limit]
    if not links:
        print("No hay URLs válidas en el archivo.")
        sys.exit(1)

    log(f"{len(links)} URL(s) a procesar")
    ensure_csv(POSTS_CSV, POSTS_COLS)
    ensure_csv(COMMENTS_CSV, COMMENTS_COLS)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=args.headless)
        context = browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="es-EC",
            storage_state=str(AUTH_STATE) if AUTH_STATE.exists() else None,
        )
        page = context.new_page()
        ensure_login(page, context)

        page.goto("https://www.facebook.com/", wait_until="domcontentloaded", timeout=45000)
        time.sleep(2)
        if "login" in page.url or "checkpoint" in page.url:
            log("Sesión inválida. Borra .auth/fb_state.json y repite el login.")
            browser.close()
            sys.exit(1)
        log("Sesión OK")

        posts: list[dict] = []
        all_comments: list[dict] = []

        # top_comments=0 → todos los posts con texto de comentarios
        # (guardado incremental por post: una corrida larga no se pierde)
        if args.top_comments == 0:
            for i, url in enumerate(links, 1):
                log(f"[{i}/{len(links)}] {url[:100]}")
                browser, context, row, crows = scrape_with_retry(
                    browser, context, url, need_comments=True, max_comments=max_c,
                    headless=args.headless, playwright=p,
                )
                if row:
                    posts.append(row)
                    append_rows(POSTS_CSV, POSTS_COLS, [row])
                crows = dedupe_new(crows)
                if crows:
                    all_comments.extend(crows)
                    append_rows(COMMENTS_CSV, COMMENTS_COLS, crows)
                log(f"  acumulado comentarios={len(all_comments)}")
                time.sleep(random.uniform(1.5, 3.0))
        else:
            for i, url in enumerate(links, 1):
                log(f"[{i}/{len(links)}] {url[:100]}")
                browser, context, row, _ = scrape_with_retry(
                    browser, context, url, need_comments=False, max_comments=max_c,
                    headless=args.headless, playwright=p,
                )
                if row:
                    posts.append(row)
                    append_rows(POSTS_CSV, POSTS_COLS, [row])
                time.sleep(random.uniform(2.0, 4.0))

            def rx_sum(r: dict) -> int:
                s = 0
                for k in ("r_like", "r_love", "r_wow", "r_haha", "r_sorry", "r_angry"):
                    try:
                        s += int(r.get(k) or 0)
                    except ValueError:
                        pass
                return s

            if args.top_comments > 0 and posts:
                ranked = sorted(posts, key=rx_sum, reverse=True)[: args.top_comments]
                log(f"Comentarios de top {len(ranked)} por reacciones…")
                for row in ranked:
                    url = row.get("post_url")
                    if not url or row.get("notes") == "login_required":
                        continue
                    log(f"  comentarios → {url[:80]}")
                    browser, context, _, crows = scrape_with_retry(
                        browser, context, url, need_comments=True, max_comments=max_c,
                        headless=args.headless, playwright=p,
                    )
                    crows = dedupe_new(crows)
                    if crows:
                        all_comments.extend(crows)
                        append_rows(COMMENTS_CSV, COMMENTS_COLS, crows)
                    time.sleep(random.uniform(2.0, 4.0))

        log(f"Fin. posts={len(posts)} → {POSTS_CSV}")
        log(f"comentarios={len(all_comments)} → {COMMENTS_CSV}")
        try:
            browser.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
