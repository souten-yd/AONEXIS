"""機器へ出す「知識の地図」（Noesis の知識グラフの 1 つの物とその近く）を 466×466 の PNG に描く。

2026-12-05 利用者「ノイシスの知識の地図を時計で見られない？」。読む道は News の画面と同じ news/noesis_view（hub_route.read。読むだけ・公開の区分だけ）。
新しい通信の道は作らない。描くのは venv の Pillow だけ・日本語は手元のシステムのフォント（Noto Sans CJK）。外から取得しない。

- 中心 = 引数の物（名前か id）。省くと「今日のニュースで目立つ物」（今週の流れのカードに付く物のうち出てくる回数が多いもの。無ければ地図の入り口の候補）。
- 近い隣は最大 MAX_NEIGHBORS（確かさ×根拠の数の順）。線の色は Noesis の REL_COLOR（frontend/src/api/kg.ts と同じ値）・点の色は物の種類。
- 丸い画面なので、すべて円の内側（半径 R）に収める。黒地。
- 機器は応答の隣の一覧（neighbors）で次の物へ移る（名前か id ではなく id で呼ぶ）。
"""
from __future__ import annotations

import io
import math
import threading
import time
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.news import noesis_view

SIZE = 466
SCALE = 2                        # 2 倍で描いて縮める（線と文字の縁をなめらかに）
R = 226                          # 円の内側（画面は 233）
MAX_NEIGHBORS = 12
CACHE_SECONDS = 120.0
CACHE_MAX = 16

# Noesis の frontend/src/api/kg.ts の REL_COLOR と同じ値。
REL_COLOR = {"uses": "#2563eb", "supports": "#0d9488", "replaces": "#d97706", "competes": "#dc2626", "part_of": "#7c3aed", "implements": "#0891b2", "cites": "#65a30d",
             "contradicts": "#be185d", "made_by": "#b45309", "develops": "#4d7c0f", "co_occurs": "#71717a", "other": "#a1a1aa"}
REL_LABEL = {"uses": "使う", "supports": "対応する", "replaces": "置き換える", "competes": "競う", "part_of": "一部", "implements": "実装する", "cites": "引用する",
             "contradicts": "矛盾する", "made_by": "作った組織", "develops": "開発する", "co_occurs": "一緒に出る", "other": "その他の関係"}
# 暗い地で読める点の色（News の画面の THING_COLOR_DARK と同じ値）。
THING_COLOR = {"model": "#7aa2f7", "software": "#4fd1c5", "org": "#e0a458", "person": "#f28fb8", "tech": "#b79cff", "product": "#5ec8e0", "game": "#a3d977",
               "policy": "#f08080", "place": "#9ca3af", "other": "#8b93a7"}

FONT_PATHS = ("/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJKjp-Regular.otf",
              "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf", "/usr/share/fonts/truetype/takao-gothic/TakaoPGothic.ttf",
              "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc", "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc")         # 最後の 2 つは macOS の標準


class NoFont(Exception):
    pass


@lru_cache(maxsize=8)
def _font(px: int) -> ImageFont.FreeTypeFont:
    for path in FONT_PATHS:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, px, index=0)
            except OSError:
                continue
    raise NoFont("日本語のフォントが手元にありません")


_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


def _rgb(hex_color: str, k: float = 1.0) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return tuple(min(255, int(int(h[i:i + 2], 16) * k)) for i in (0, 2, 4))  # type: ignore[return-value]


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1] + "…"


# ---- 中心の決め方 ----

def pick_default() -> dict:
    """今日のニュースで目立つ物: 今週の流れのカードに付く物の出現回数が最多（同数なら先に出たもの）。無ければ地図の入り口の候補の先頭。"""
    counts: dict[int, list] = {}
    try:
        for field in noesis_view.today().get("fields", []):
            for card in field.get("cards", []):
                for t in card.get("things", []):
                    row = counts.setdefault(t["id"], [0, t])
                    row[0] += 1
    except noesis_view.Unavailable:
        raise
    if counts:
        best = max(counts.values(), key=lambda r: r[0])
        return {"id": best[1]["id"], "name": best[1]["name"], "type": best[1]["type"]}
    seeds = noesis_view.graph_seeds(1)
    if not seeds:
        raise noesis_view.Unavailable("empty", "目立つ物がまだありません")
    return seeds[0]


def resolve(entity: str) -> dict:
    entity = (entity or "").strip()
    if not entity:
        return pick_default()
    if entity.isdigit():
        return {"id": int(entity), "name": "", "type": ""}
    found = noesis_view.find_thing(entity)
    if found is None:
        raise noesis_view.Unavailable("not_found", f"「{entity[:30]}」という物は見つかりません")
    return found


# ---- 周りの取り方 ----

def build(entity: str) -> dict:
    """{"center", "neighbors"[{id,name,type,rel,rel_label}], "edges"（描く辺）}。同じ物は 2 分覚える（PNG と一覧を別々に呼ばれても Noesis へは 1 回）。"""
    ref = resolve(entity)
    key = str(ref["id"])
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    data = noesis_view.graph_neighbors(ref["id"])
    center = data["center"]
    best: dict[int, dict] = {}
    for e in data["edges"]:
        if center["id"] not in (e["source"], e["target"]):
            continue
        other = e["target"] if e["source"] == center["id"] else e["source"]
        score = (e["confidence"] or 0.1) * (1 + min(e["evidence_count"], 20) / 5)
        if other not in best or score > best[other]["score"]:
            best[other] = {**e, "score": score, "other": other}
    nodes = {n["id"]: n for n in data["nodes"]}
    ranked = [b for b in sorted(best.values(), key=lambda b: -b["score"]) if b["other"] in nodes and b["other"] != center["id"]][:MAX_NEIGHBORS]
    neighbors = [{"id": b["other"], "name": nodes[b["other"]]["name"], "type": nodes[b["other"]]["type"], "rel": b["type"] if b["type"] in REL_COLOR else "other",
                  "rel_label": REL_LABEL.get(b["type"], REL_LABEL["other"]), "confidence": b["confidence"]} for b in ranked]
    shown = {n["id"] for n in neighbors}
    side = [e for e in data["edges"] if e["source"] in shown and e["target"] in shown][:10]      # 隣どうしのつながり（薄く）
    out = {"center": center, "neighbors": neighbors, "side_edges": side}
    with _lock:
        _cache[key] = (now, out)
        while len(_cache) > CACHE_MAX:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
    return out


def reset() -> None:
    with _lock:
        _cache.clear()


# ---- 描く ----

EDGE = 12                        # 円の縁からここまでは文字を置かない
NODE_R, CENTER_R = 8, 17


def _positions(n: int) -> list[tuple[float, float]]:
    """隣の置き場所（だ円）。左右の隣は中心の近くへ寄せ、文字を外側へ置く余地を残す。上下の隣は遠くへ置く（文字の幅は上下のほうが広く取れる）。"""
    cx = cy = SIZE / 2
    a, b = (110, 125) if n <= 6 else (95, 150)
    out = []
    for i in range(n):
        ang = -math.pi / 2 + 2 * math.pi * i / max(n, 1)
        out.append((cx + a * math.cos(ang), cy + b * math.sin(ang)))
    return out


def _wrap(d: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, width: float, lines: int = 2) -> list[str]:
    """幅に収まるように字で折り返す（最大 lines 行。入りきらなければ最後に「…」）。"""
    out: list[str] = []
    rest = text
    while rest and len(out) < lines:
        cut = len(rest)
        while cut > 1 and d.textlength(rest[:cut], font=f) > width:
            cut -= 1
        if cut < len(rest) and " " in rest[:cut] and rest[:cut].rfind(" ") > 2:      # 英語は語の切れ目で折る
            cut = rest[:cut].rfind(" ") + 1
        elif 0 < len(rest) - cut <= 2 and d.textlength(rest, font=f) <= width * 1.2:
            cut = len(rest)          # 「ベンチマー/ク」「OpenRoute/r」のように 1〜2 字だけ次の行へ落とさない（2 割まではみ出してよい）
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        last = out[-1]
        while len(last) > 1 and d.textlength(last + "…", font=f) > width:
            last = last[:-1]
        out[-1] = last + "…"
    return out


def render(data: dict) -> bytes:
    s = SCALE
    big = SIZE * s
    img = Image.new("RGBA", (big, big), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    c = SIZE / 2
    cx = cy = big / 2
    d.ellipse((cx - R * s, cy - R * s, cx + R * s, cy + R * s), outline=(30, 34, 44), width=2 * s)
    center, neighbors = data["center"], data["neighbors"]
    pos = _positions(len(neighbors))
    where = {center["id"]: (c, c)}
    for n, p in zip(neighbors, pos):
        where[n["id"]] = p

    def line(a: tuple[float, float], b: tuple[float, float], ra: float, rb: float, color: tuple[int, int, int], w: float) -> None:
        """点の手前で止める線（両端を点の半径ぶん縮める）。"""
        dx, dy = b[0] - a[0], b[1] - a[1]
        dist = math.hypot(dx, dy) or 1.0
        ux, uy = dx / dist, dy / dist
        p0, p1 = (a[0] + ux * (ra + 3), a[1] + uy * (ra + 3)), (b[0] - ux * (rb + 3), b[1] - uy * (rb + 3))
        d.line((p0[0] * s, p0[1] * s, p1[0] * s, p1[1] * s), fill=color, width=max(1, int(round(w * s))))

    for e in data.get("side_edges", []):
        a, b = where.get(e["source"]), where.get(e["target"])
        if a and b:
            line(a, b, NODE_R, NODE_R, _rgb(REL_COLOR.get(e["type"], REL_COLOR["other"]), 0.35), 0.8)
    for n, p in zip(neighbors, pos):
        line((c, c), p, CENTER_R, NODE_R, _rgb(REL_COLOR.get(n.get("rel"), REL_COLOR["other"])), 1.4 + 1.3 * min(1.0, float(n.get("confidence") or 0.5)))     # 今までの 2/3 ほどの太さ

    cc = THING_COLOR.get(center["type"], THING_COLOR["other"])
    d.ellipse((cx - CENTER_R * s, cy - CENTER_R * s, cx + CENTER_R * s, cy + CENTER_R * s), fill=_rgb(cc), outline=(255, 255, 255), width=2 * s)
    for n, p in zip(neighbors, pos):
        x, y = p[0] * s, p[1] * s
        d.ellipse((x - NODE_R * s, y - NODE_R * s, x + NODE_R * s, y + NODE_R * s), fill=_rgb(THING_COLOR.get(n["type"], THING_COLOR["other"])), outline=(0, 0, 0), width=1 * s)

    limit = (R - EDGE) * s
    placed: list[list[float]] = []

    def overlaps(box: list[float]) -> bool:
        return any(box[0] < o[2] and box[2] > o[0] and box[1] < o[3] and box[3] > o[1] for o in placed)

    def outside(box: list[float]) -> bool:
        return any(math.hypot(px - cx, py - cy) > limit for px in (box[0], box[2]) for py in (box[1], box[3]))

    def shift(box: list[float], dx: float, dy: float) -> None:
        box[0] += dx; box[2] += dx; box[1] += dy; box[3] += dy      # noqa: E702

    def put(rows: list[str], f: ImageFont.FreeTypeFont, box: list[float], align: str, fill: tuple[int, int, int], push: float) -> None:
        """box（左上と右下）へ行を重ねて書く。ほかの文字と重なれば縦に（push の向きへ）ずらし、円の縁から出れば中心へ寄せる。"""
        for _ in range(6):                      # 重なりを縦にずらす → 縁から出たら中心へ寄せる、を数回
            for _ in range(8):
                if not overlaps(box):
                    break
                shift(box, 0, push * 6 * s)
            for _ in range(30):
                if not outside(box):
                    break
                mx, my = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                shift(box, (cx - mx) * 0.04, (cy - my) * 0.04)
            if not overlaps(box) and not outside(box):
                break
        placed.append(box)
        lh = f.size * 1.2
        for i, row in enumerate(rows):
            w = d.textlength(row, font=f)
            x = box[0] if align == "left" else box[2] - w if align == "right" else (box[0] + box[2]) / 2 - w / 2
            d.text((x, box[1] + i * lh), row, font=f, fill=fill, stroke_width=3 * s, stroke_fill=(0, 0, 0))

    # 中心の名前: 中心の点の下。半透明の黒い下地つき
    bf = _font(24 * s)
    clines = _wrap(d, center["name"] or "?", bf, 230 * s)
    lh = bf.size * 1.2
    cw = max(d.textlength(r_, font=bf) for r_ in clines)
    plate = [cx - cw / 2 - 8 * s, cy + (CENTER_R + 6) * s, cx + cw / 2 + 8 * s, cy + (CENTER_R + 6) * s + lh * len(clines) + 4 * s]
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rounded_rectangle(plate, radius=8 * s, fill=(0, 0, 0, 170))
    img.alpha_composite(overlay)
    d = ImageDraw.Draw(img)
    for i, row in enumerate(clines):
        w = d.textlength(row, font=bf)
        d.text((cx - w / 2, plate[1] + 2 * s + i * lh), row, font=bf, fill=(255, 255, 255), stroke_width=3 * s, stroke_fill=(0, 0, 0))
    placed.append(plate)

    font = _font((17 if len(neighbors) > 8 else 19) * s)
    lh = font.size * 1.2
    for i, (n, p) in enumerate(zip(neighbors, pos)):
        ax, ay = p[0] * s, p[1] * s
        ang = -math.pi / 2 + 2 * math.pi * i / max(len(neighbors), 1)      # 置いた向き（だ円でなく角度で左右・上下を決める）
        ux, uy = math.cos(ang), math.sin(ang)
        gap = (NODE_R + 5) * s
        text = n["name"]
        if abs(ux) < 0.4:                                   # 真上・真下の隣: 点の上か下へ中央揃え
            far = abs(ay - cy) + gap + 2 * lh      # 2 行ぶん外へ出た端での円の幅に収める
            rows = _wrap(d, text, font, min(2 * math.sqrt(max(0.0, limit ** 2 - far ** 2)), 210 * s))
            w = max(d.textlength(r_, font=font) for r_ in rows)
            h = lh * len(rows)
            top = ay - gap - h if uy < 0 else ay + gap
            put(rows, font, [ax - w / 2, top, ax + w / 2, top + h], "center", (240, 242, 246), -1 if uy < 0 else 1)
        else:
            right = ux > 0
            x0 = ax + gap if right else ax - gap
            span = math.sqrt(max(0.0, limit ** 2 - (abs(ay - cy) + lh) ** 2))      # 2 行ぶんの縦の端で
            avail = (cx + span - x0) if right else (x0 - (cx - span))
            rows = _wrap(d, text, font, max(avail, 40 * s))
            w = max(d.textlength(r_, font=font) for r_ in rows)
            h = lh * len(rows)
            box = [x0, ay - h / 2, x0 + w, ay + h / 2] if right else [x0 - w, ay - h / 2, x0, ay + h / 2]
            put(rows, font, box, "left" if right else "right", (240, 242, 246), 1 if uy >= 0 else -1)

    out = img.convert("RGB").resize((SIZE, SIZE), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()
