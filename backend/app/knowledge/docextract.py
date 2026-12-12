"""文書（PDF）の構造の取り出し・軽量化・軽い部品からの再構成。

特許・規格の公開文書から **文章（見出し・段落・ページ・座標）・表（行列）・図（図・写真・グラフ）** を取り出し、
軽い部品（レイアウトの JSON・WebP の図）として持つ。そこから「軽量な原本」（ページごとに文章・表・図を元の位置に
並べた HTML）を組み立てて、元の PDF のページと見比べられるようにする（`rebuild_html`）。

- 既定の取り出し（engine=light）: pypdfium2（描画）+ pdfplumber（文字・罫線・埋め込み画像の座標）+ Pillow（WebP）。
  文字の無いページ（スキャンの公報）は Tesseract（jpn+eng）の TSV の座標をそのまま使う。
- 代わりの取り出し（engine=docling）: Docling の出力（`export_to_dict()`）を同じレイアウトの形へ変換する
  （`from_docling`）。Docling 本体は重い（torch）ので本体の依存には入れない。比べた結果は
  `~/ControlDeck-評価/2026-12-02-特許・規格の文書の抽出と再構成.md`。
- 重い部品（pypdfium2・pdfplumber・Pillow）は使うときだけ import する。無ければ `ExtractUnavailable`。

レイアウトの形（座標はすべてページの左上を原点にした pt）::

  {"version": 1, "engine": "light", "pages": [{"n": 1, "w": 612, "h": 792, "method": "text|ocr",
     "blocks": [{"t": "heading|text|table|figure|furniture", "bbox": [x0, y0, x1, y1], "size": 10.0, ...}]}]}

  text/heading: text, level  / table: id, rows / figure: id, kind(figure|graph|drawing|ascii), caption, labels
"""
from __future__ import annotations

import html as _html
import io
import logging
import re
import shutil
import statistics
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

logger = logging.getLogger("control_deck.knowledge.docextract")

VERSION = 1
FIG_MAX_WIDTH = 1000          # 図の WebP の最大の幅（px）。見た目が崩れず軽くなる大きさ
FIG_QUALITY = 78
PAGE_MAX_WIDTH = 900          # 見比べ用のページ画像の幅（px）
OCR_DPI = 200
OCR_TIMEOUT = 120
MAX_FIGS_PER_PAGE = 12
_FIG_CAPTION = re.compile(r"^\s*(Figure|Fig\.?|FIG\.?|図|Table|TABLE|表)\s*[0-9０-９A-Z]", re.I)
_GRAPH_WORD = re.compile(r"(graph|chart|plot|curve|waveform|spectrum|histogram|グラフ|波形|曲線|特性|%)", re.I)
_TABLE_CAPTION = re.compile(r"^\s*(Table|TABLE|表)\s*[0-9０-９A-Z]")
_NUM = re.compile(r"^-?\d+([.,]\d+)?%?$")
_ASCII_ART = re.compile(r"(\+-[+-]{2,}|\|[ \d\w.]{0,12}\|[ \d\w.]{0,12}\||^[+|\-=_ ]{12,}$)")


class ExtractUnavailable(RuntimeError):
    """pypdfium2・pdfplumber・Pillow のどれかが入っていない。"""


@dataclass
class Seg:
    x0: float
    x1: float
    top: float
    bottom: float
    text: str
    size: float
    bold: bool = False


@dataclass
class Result:
    layout: dict
    figures: dict[str, bytes] = field(default_factory=dict)      # figure id -> WebP
    stats: dict = field(default_factory=dict)


def _deps():
    try:
        import pdfplumber
        import pypdfium2
        from PIL import Image
    except ImportError as exc:                         # pragma: no cover - 環境による
        raise ExtractUnavailable(f"部品が入っていません: {exc.name}") from exc
    return pdfplumber, pypdfium2, Image


def available() -> bool:
    try:
        _deps()
    except ExtractUnavailable:
        return False
    return True


# ---------------------------------------------------------------- 軽量化（WebP）

def to_webp(img, *, max_width: int = FIG_MAX_WIDTH, quality: int = FIG_QUALITY) -> bytes:
    """図・ページを WebP にする。白黒に近い（特許の線画・規格の図）ものは濃淡 1 チャンネルで小さくする。"""
    _, _, Image = _deps()
    if img.width > max_width:
        img = img.resize((max_width, max(1, round(img.height * max_width / img.width))), Image.LANCZOS)
    gray = img.convert("L")
    hist = gray.histogram()
    total = sum(hist) or 1
    near_bw = (sum(hist[:40]) + sum(hist[216:])) / total > 0.9
    colorful = False
    if not near_bw:
        small = img.convert("RGB").resize((64, 64))
        px = list(small.getdata())
        colorful = any(max(p) - min(p) > 24 for p in px[::7])
    target = gray if (near_bw and not colorful) else img.convert("RGB")
    best = b""
    for kwargs in ({"quality": quality, "method": 4}, {"lossless": True, "method": 4}) if near_bw else ({"quality": quality, "method": 4},):
        buf = io.BytesIO()
        target.save(buf, "WEBP", **kwargs)
        data = buf.getvalue()
        if not best or len(data) < len(best):
            best = data
    return best


def render_page_image(pdf_path: Path, page: int, *, max_width: int = PAGE_MAX_WIDTH, quality: int = 70) -> bytes:
    """元の PDF の 1 ページを、見比べに要る大きさの WebP にする（保存せず都度。1 始まり）。"""
    _, pdfium, _ = _deps()
    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない（pdfium_guard）
        pdf = pdfium.PdfDocument(str(pdf_path))
        try:
            if not 1 <= page <= len(pdf):
                raise ValueError("ページがありません")
            pg = pdf[page - 1]
            scale = max_width / max(pg.get_width(), 1)
            img = pg.render(scale=scale).to_pil()
        finally:
            pdf.close()
    return to_webp(img, max_width=max_width, quality=quality)


# ---------------------------------------------------------------- 文字 → 行 → 段落

def _bold(fontname: str) -> bool:
    low = (fontname or "").lower()
    return "bold" in low or "black" in low or "heavy" in low


_CID = re.compile(r"\(cid:\d+\)")


def clean_words(words: list[dict]) -> list[dict]:
    """文字の読み取りの後始末。(1) 写像の無い文字 `(cid:N)` は画面・検索に出さない（コードだけの記号は読めず、
    推測の置き換えは誤りになる）。(2) 小さな大文字（D EFINITION のように頭文字だけ大きい語）は、小さい方が
    直前の大きい 1 文字と隙間がごく小さいとき 1 語へ戻す（同じ大きさの単語どうしは本物の空白なので結合しない）。"""
    out: list[dict] = []
    for w in words:
        t = _CID.sub("", w["text"]).strip()
        if not t:
            continue
        w = {**w, "text": t} if t != w["text"] else w
        if out:
            p = out[-1]
            ps, ws = p.get("size") or 0, w.get("size") or 0
            same_line = abs(p["bottom"] - w["bottom"]) <= 0.25 * (p["bottom"] - p["top"])      # 小さな大文字は基線（下端）がそろう
            if (same_line and ps and ws and len(p["text"]) == 1 and p["text"].isupper() and w["text"].isupper()
                    and 0.55 * ps <= ws <= 0.92 * ps and -0.2 * ps <= w["x0"] - p["x1"] <= 0.45 * ps):
                out[-1] = {**p, "text": p["text"] + w["text"], "x1": w["x1"], "top": min(p["top"], w["top"]),
                           "bottom": max(p["bottom"], w["bottom"])}
                continue
        out.append(w)
    return out


def find_gutter(words: list[dict], page_w: float) -> float | None:
    """2 段組なら段の間（列の溝）の x を返す。どの行もまたがない縦の帯を、ページの中ほどから探す。
    溝をまたぐ語（題名・図の説明の通しの行）が少なく、左右の段の両方に何行もあるときだけ 2 段組とみなす。"""
    if len(words) < 40:
        return None
    best_x, best_n = None, len(words)
    x = page_w * 0.35
    while x <= page_w * 0.65:
        n = sum(1 for w in words if w["x0"] < x < w["x1"])
        if n < best_n:
            best_x, best_n = x, n
        x += 2
    if best_x is None or best_n > 0.12 * len(words):
        return None
    left = [w for w in words if w["x1"] <= best_x]
    right = [w for w in words if w["x0"] >= best_x]
    rows = lambda ws: len({round((w["top"] + w["bottom"]) / 2 / 3) for w in ws})
    if len(left) < 0.25 * len(words) or len(right) < 0.25 * len(words) or rows(left) < 6 or rows(right) < 6:
        return None
    # 溝の両側がそろって余白に挟まれているか（左の段の右端〜右の段の左端の空き）
    lmax = statistics.median(sorted(w["x1"] for w in left)[-max(3, len(left) // 10):])
    rmin = statistics.median(sorted(w["x0"] for w in right)[:max(3, len(right) // 10)])
    if rmin - lmax < 4:
        return None
    return (lmax + rmin) / 2


def _segments_from_words(words: list[dict], gutter: float | None = None) -> list[Seg]:
    """単語（pdfplumber 形式）を行にまとめ、列の間の大きな空きで区切って Seg にする。
    gutter（2 段組の溝の x）があれば、溝をまたぐ語の無い行は溝で左右の段に分ける（左右の段が 1 行につながらない）。"""
    words = sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    lines: list[list[dict]] = []
    for w in words:
        cy = (w["top"] + w["bottom"]) / 2
        if lines:
            cur = lines[-1]
            ly = sum((x["top"] + x["bottom"]) / 2 for x in cur) / len(cur)
            h = min(w["bottom"] - w["top"], cur[0]["bottom"] - cur[0]["top"])
            if abs(cy - ly) <= 0.5 * h + 0.5:
                cur.append(w)
                continue
        lines.append([w])
    segs: list[Seg] = []
    for line in lines:
        line.sort(key=lambda w: w["x0"])
        size = statistics.median(w.get("size") or (w["bottom"] - w["top"]) for w in line)
        cur: list[dict] = [line[0]]
        parts: list[list[dict]] = [cur]
        for prev, w in zip(line, line[1:]):
            at_gutter = gutter is not None and prev["x1"] <= gutter <= w["x0"] and not any(
                x["x0"] < gutter < x["x1"] for x in line)
            if w["x0"] - prev["x1"] > max(2.6 * size, 20) or at_gutter:
                cur = [w]
                parts.append(cur)
            else:
                cur.append(w)
        for part in parts:
            text = " ".join(w["text"] for w in part).strip()
            if not text:
                continue
            segs.append(Seg(min(w["x0"] for w in part), max(w["x1"] for w in part), min(w["top"] for w in part),
                            max(w["bottom"] for w in part), text, round(size, 1),
                            sum(1 for w in part if _bold(w.get("fontname", ""))) * 2 > len(part)))
    return segs


def _columns(segs: list[Seg], page_w: float) -> list[Seg]:
    """2 段組なら左の段 → 右の段の順に並べ直す（そうでなければ上から下）。"""
    if len(segs) < 8:
        return sorted(segs, key=lambda s: (s.top, s.x0))
    # 段の間の谷（どの行もまたがない縦の帯）を、ページの中ほどから探す
    best_x, best_n = page_w / 2, len(segs)
    x = page_w * 0.4
    while x <= page_w * 0.6:
        n = sum(1 for s in segs if s.x0 < x < s.x1)
        if n < best_n:
            best_x, best_n = x, n
        x += 2
    mid = best_x
    left = [s for s in segs if s.x1 <= mid]
    right = [s for s in segs if s.x0 >= mid]
    cross = len(segs) - len(left) - len(right)
    if len(left) >= 0.25 * len(segs) and len(right) >= 0.25 * len(segs) and cross <= 0.1 * len(segs):
        full = [s for s in segs if s not in left and s not in right]
        # 通しの行（題名・図の説明）は段組の前後に置く。単純に上端で左右の段の前後へ振り分ける
        top_edge = min((s.top for s in left + right), default=0)
        head = sorted((s for s in full if s.top < top_edge), key=lambda s: s.top)
        tail = sorted((s for s in full if s.top >= top_edge), key=lambda s: s.top)
        return head + sorted(left, key=lambda s: s.top) + sorted(right, key=lambda s: s.top) + tail
    return sorted(segs, key=lambda s: (s.top, s.x0))


def _paragraphs(segs: list[Seg], page_w: float, body_size: float) -> list[dict]:
    blocks: list[dict] = []
    cur: list[Seg] = []

    def flush():
        if not cur:
            return
        text = " ".join(s.text for s in cur)
        size = statistics.median(s.size for s in cur)
        bold = all(s.bold for s in cur)
        bbox = [min(s.x0 for s in cur), min(s.top for s in cur), max(s.x1 for s in cur), max(s.bottom for s in cur)]
        block = {"t": "text", "bold": bold, "bbox": [round(v, 1) for v in bbox], "size": size, "text": text,
                 "lines": [[round(s.x0, 1), round(s.top, 1), round(s.x1, 1), round(s.bottom, 1), s.text] for s in cur]}
        blocks.append(block)
        cur.clear()

    for seg in segs:
        if cur:
            prev = cur[-1]
            gap = seg.top - prev.bottom
            same_col = abs(seg.x0 - prev.x0) < 3 * max(seg.size, 8) and seg.x0 < prev.x1
            similar = abs(seg.size - prev.size) <= 0.15 * max(seg.size, prev.size) and seg.bold == prev.bold
            if not (same_col and similar and -0.3 * seg.size <= gap <= 0.75 * seg.size):
                flush()
        cur.append(seg)
    flush()
    return blocks


# ---------------------------------------------------------------- OCR（文字の無いページ）

def _ocr_words(img, page_w: float) -> list[dict]:
    """ページの画像を Tesseract の TSV で読み、単語（pt 座標）を返す。"""
    tess = shutil.which("tesseract")
    if not tess:
        return []
    scale = page_w / img.width
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "p.png"
        img.convert("L").save(path)
        try:
            proc = subprocess.run([tess, str(path), "-", "-l", "eng+jpn", "--psm", "3", "tsv"], capture_output=True,
                                  timeout=OCR_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            return []
    words = []
    for row in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12 or cols[0] != "5" or not cols[11].strip():
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if conf < 35:
            continue
        left, top, w, h = (int(cols[i]) for i in (6, 7, 8, 9))
        words.append({"text": cols[11].strip(), "x0": left * scale, "x1": (left + w) * scale, "top": top * scale,
                      "bottom": (top + h) * scale, "size": h * scale * 0.82, "fontname": ""})
    return words


# ---------------------------------------------------------------- 図の領域

def _merge_boxes(boxes: list[list[float]], pad: float) -> list[list[float]]:
    boxes = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        out: list[list[float]] = []
        for b in boxes:
            for o in out:
                if b[0] - pad <= o[2] and b[2] + pad >= o[0] and b[1] - pad <= o[3] and b[3] + pad >= o[1]:
                    o[0], o[1], o[2], o[3] = min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])
                    changed = True
                    break
            else:
                out.append(b)
        boxes = out
    return boxes


def _inside(b: list[float], region: list[float], tol: float = 2.0) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return region[0] - tol <= cx <= region[2] + tol and region[1] - tol <= cy <= region[3] + tol


def _figure_regions(page, tables: list[list[float]], page_w: float, page_h: float) -> list[list[float]]:
    """埋め込み画像と、線・曲線・塗りが固まっている領域（グラフ・図）の枠。"""
    boxes: list[list[float]] = []
    for im in page.images:
        b = [im["x0"], im["top"], im["x1"], im["bottom"]]
        if b[2] - b[0] >= 30 and b[3] - b[1] >= 30:
            boxes.append(b)
    drawn: list[list[float]] = []
    margin = page_h * 0.06
    for obj in list(page.curves) + list(page.lines) + list(page.rects):
        b = [obj["x0"], obj["top"], obj["x1"], obj["bottom"]]
        if b[3] < margin or b[1] > page_h - margin:
            continue                                           # ヘッダー・フッターの罫線
        if (b[2] - b[0]) * (b[3] - b[1]) > 0.35 * page_w * page_h:
            continue                                           # 背景・切り抜きの枠
        if any(_inside(b, t, 3) for t in tables):
            continue
        if (b[2] - b[0]) > 0.9 * page_w and (b[3] - b[1]) < 3:
            continue                                           # ページ幅の水平線
        drawn.append(b)
    regions = []
    for r in _merge_boxes(drawn, 6):
        n = sum(1 for b in drawn if _inside(b, r, 1))
        if n >= 6 and (r[2] - r[0]) >= 40 and (r[3] - r[1]) >= 30:
            regions.append(r)
    return _merge_boxes(boxes + regions, 8)[:MAX_FIGS_PER_PAGE]


def _ascii_table(segs: list[Seg]) -> list[list[str]] | None:
    """+---+---+ と | a | b | で組んだ文字の表を行列にする。表でなければ None（図として扱う）。"""
    lines: list[tuple[float, list[Seg]]] = []
    for seg in sorted(segs, key=lambda s: (s.top, s.x0)):
        if lines and abs(seg.top - lines[-1][0]) <= 2:
            lines[-1][1].append(seg)
        else:
            lines.append((seg.top, [seg]))
    texts = [" ".join(x.text for x in sorted(group, key=lambda s: s.x0)) for _, group in lines]
    seps = [i for i, t in enumerate(texts) if re.fullmatch(r"\+[-=+ ]{3,}\+?", t.replace(" ", "")) or re.fullmatch(r"[+\-= ]{6,}", t)]
    barred = [t for t in texts if t.count("|") >= 2 and not re.search(r"[\\/<>^]", t)]
    if len(seps) < 2 or len(barred) < 2 or len(barred) < 0.6 * (len(texts) - len(seps)):
        return None
    rows: list[list[str]] = []
    cur: list[str] | None = None
    for t in texts:
        if re.fullmatch(r"[+\-= ]{6,}", t.replace("|", "")) or t.strip().startswith("+-"):
            if cur and any(cur):
                rows.append(cur)
            cur = None
            continue
        cells = [c.strip() for c in t.strip().strip("|").split("|")]
        if cur is None:
            cur = cells
        else:
            for i, c in enumerate(cells[: len(cur)]):
                cur[i] = (cur[i] + " " + c).strip()
    if cur and any(cur):
        rows.append(cur)
    return rows if len(rows) >= 2 and max(len(r) for r in rows) >= 2 else None


def _gap_table(segs: list[Seg]) -> list[list[str]] | None:
    """罫線の無い表（列が空きで分かれている）。行ごとの列の数がそろっているときだけ表とみなす。"""
    lines: list[list[Seg]] = []
    for seg in sorted(segs, key=lambda s: (s.top, s.x0)):
        if lines and abs(seg.top - lines[-1][0].top) <= 2:
            lines[-1].append(seg)
        else:
            lines.append([seg])
    if len(lines) < 3:
        return None
    counts = [len(x) for x in lines]
    common = max(set(counts), key=counts.count)
    if common < 2 or counts.count(common) < 0.6 * len(lines):
        return None
    rows = [[x.text for x in sorted(line, key=lambda s: s.x0)] for line in lines if len(line) == common]
    return rows if len(rows) >= 3 else None


def _classify_figure(caption: str, labels: list[str], drawing_sheet: bool) -> str:
    if drawing_sheet:
        return "drawing"
    nums = sum(1 for t in labels if _NUM.match(t))
    if _GRAPH_WORD.search(caption) or nums >= 6:
        return "graph"
    return "figure"


# ---------------------------------------------------------------- 本体

def extract(path: Path, *, max_pages: int | None = None, ocr: bool = True,
            progress: Callable[[int, int], None] | None = None, first: int = 1, last: int | None = None,
            table_base: int = 0, finalize: bool = True, text_only: bool = False) -> Result:
    """PDF から文章・表・図を取り出し、レイアウトと WebP の図を返す（engine=light）。

    first・last（1 始まり・両端を含む）で塊だけを読む（大きな PDF を塊ごとに処理するため。メモリは塊の分）。
    塊のときは finalize=False で見出し・ヘッダーの判定を保留し、全塊をつないでから finalize_layout を呼ぶ。
    table_base: 表の id の通し番号の開始（塊をまたいで id が重ならないように）。
    text_only: 文章だけ（段組・読む順は同じ。表の罫線検出・図の切り出し・画像化をしない＝速い。表・図の中の文字も本文の行として残る）。"""
    pdfplumber, pdfium, _ = _deps()
    path = Path(path)
    pdf = pdfplumber.open(str(path))
    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        rpdf = pdfium.PdfDocument(str(path))
    try:
        total = len(pdf.pages)
        count = min(total, max_pages) if max_pages else total
        if last:
            count = min(count, last)
        pages: list[dict] = []
        figures: dict[str, bytes] = {}
        table_n = table_base
        for i in range(max(first, 1) - 1, count):
            page = pdf.pages[i]
            page_w, page_h = float(page.width), float(page.height)
            entry = {"n": i + 1, "w": round(page_w, 1), "h": round(page_h, 1), "method": "text", "blocks": []}
            # 語の切れ目の許容は文字の大きさに比例（小さい字の脚注で空白が消えない）
            words = clean_words(page.extract_words(x_tolerance_ratio=0.15, y_tolerance=2, extra_attrs=["size", "fontname"]))
            chars = sum(len(w["text"]) for w in words)
            render_cache: dict = {}

            def render():
                if "img" not in render_cache:
                    with PDFIUM_LOCK:
                        render_cache["img"] = rpdf[i].render(scale=OCR_DPI / 72).to_pil()
                return render_cache["img"]

            drawing_sheet = False
            tables: list[list[float]] = []
            fig_boxes: list[list[float]] = []
            if chars < 30 and ocr:
                entry["method"] = "ocr"
                words = _ocr_words(render(), page_w)
                chars = sum(len(w["text"]) for w in words)
                covered = sum((w["x1"] - w["x0"]) * (w["bottom"] - w["top"]) for w in words) / (page_w * page_h)
                if chars < 250 or covered < 0.03:
                    drawing_sheet = True
                    fig_boxes = [[0.0, 0.0, page_w, page_h]]
            elif not text_only:
                for t in page.find_tables():
                    raw = t.extract()
                    nl = max((len((c or "").strip().split("\n")) - 1 for r in raw for c in r), default=0)
                    rows = [[(c or "").replace("\n", " ").strip() for c in r] for r in raw]
                    rows = [r for r in rows if any(r)]
                    if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                        table_n += 1
                        b = [round(v, 1) for v in t.bbox]
                        tables.append(b)
                        entry["blocks"].append({"t": "table", "bbox": b, "id": f"t{table_n}", "rows": rows,
                                                "size": 0, "cell_lines": nl})
                fig_boxes = _figure_regions(page, tables, page_w, page_h)
            # 表・図の中の単語は本文から外す
            def tick(w):          # 図のすぐ外の目盛りの数字（軸の値）も図のラベルとして扱う
                return _NUM.match(w["text"]) and any(_inside([w["x0"], w["top"], w["x1"], w["bottom"]],
                                                              [r[0] - 22, r[1] - 12, r[2] + 12, r[3] + 16]) for r in fig_boxes)

            free = [w for w in words if not any(_inside([w["x0"], w["top"], w["x1"], w["bottom"]], r) for r in tables + fig_boxes)
                    and not (fig_boxes and not drawing_sheet and tick(w))]
            gutter = find_gutter(free, page_w) if entry["method"] == "text" else None
            segs = _segments_from_words(free, gutter)
            if entry["method"] == "ocr" and segs:
                # OCR の高さは文字の形でばらつく。本文の大きさへそろえ、目立って大きい行だけ見出しの候補にする
                med = statistics.median(s.size for s in segs)
                for s in segs:
                    if s.size < 1.45 * med:
                        s.size = round(med, 1)
            # RFC などの罫線の図（+-+-+）は文字のままの図として切り出す
            art = [s for s in segs if _ASCII_ART.search(s.text)]
            if len(art) >= 3 and not text_only:
                groups = _merge_boxes([[s.x0, s.top, s.x1, s.bottom] for s in art], 40)
                line_h = statistics.median(s.size for s in art) or 8
                for g in groups:
                    for _ in range(2):          # 図の中の罫線でない行（ラベル）も、図の縦の範囲に入るものは取り込む
                        for s in segs:
                            if s.top >= g[1] - 2 and s.bottom <= g[3] + 2:
                                g[0], g[2] = min(g[0], s.x0), max(g[2], s.x1)
                for g in _merge_boxes(groups, 44):
                    if g[3] - g[1] >= 3 * line_h:
                        g = [max(g[0] - 3, 0), max(g[1] - 3, 0), min(g[2] + 3, page_w), min(g[3] + 3, page_h)]
                        cap_near = any(_TABLE_CAPTION.match(s.text) and g[1] - 45 <= s.top <= g[3] + 45 for s in segs)
                        grid = _ascii_table([s for s in segs if _inside([s.x0, s.top, s.x1, s.bottom], g)]) if cap_near else None
                        if grid:                   # 文字の罫線の表（RFC）は、行列にして表として持つ
                            table_n += 1
                            entry["blocks"].append({"t": "table", "bbox": [round(v, 1) for v in g], "id": f"t{table_n}",
                                                    "rows": grid, "size": 0, "ascii": True})
                        else:
                            fig_boxes.append(g)
                        segs = [s for s in segs if not _inside([s.x0, s.top, s.x1, s.bottom], g)]
            body = statistics.median([s.size for s in segs]) if segs else 10.0
            ordered = _columns(segs, page_w)
            text_blocks = _paragraphs(ordered, page_w, body)
            # 図: 画像化・説明（直前直後の「Figure N」）・ラベル（図の中の文字＝グラフの軸など）
            fig_n = 0
            for box in sorted(fig_boxes, key=lambda b: (b[1], b[0])):
                box = [max(box[0] - 2, 0), max(box[1] - 2, 0), min(box[2] + 2, page_w), min(box[3] + 2, page_h)]
                labels = [w["text"] for w in words if _inside([w["x0"], w["top"], w["x1"], w["bottom"]], box)
                          or (not drawing_sheet and tick(w) and _inside([w["x0"], w["top"], w["x1"], w["bottom"]],
                                                                       [box[0] - 22, box[1] - 12, box[2] + 12, box[3] + 16]))]
                for w in words:               # 目盛りの数字まで画像に入れる
                    if not drawing_sheet and tick(w) and _inside([w["x0"], w["top"], w["x1"], w["bottom"]],
                                                                 [box[0] - 22, box[1] - 12, box[2] + 12, box[3] + 16]):
                        box = [min(box[0], w["x0"] - 2), min(box[1], w["top"] - 2), max(box[2], w["x1"] + 2), max(box[3], w["bottom"] + 2)]
                box = [max(box[0], 0), max(box[1], 0), min(box[2], page_w), min(box[3], page_h)]
                caption = ""
                for blk in text_blocks:
                    if blk["t"] in ("text", "heading") and _FIG_CAPTION.match(blk["text"]):
                        near = (blk["bbox"][1] >= box[3] - 4 and blk["bbox"][1] - box[3] < 40) or \
                               (blk["bbox"][3] <= box[1] + 4 and box[1] - blk["bbox"][3] < 40)
                        if near and blk["bbox"][0] < box[2] and blk["bbox"][2] > box[0]:
                            caption = blk["text"][:300]
                            blk["caption_of"] = True
                            break
                if drawing_sheet and not caption:
                    m = re.search(r"(FIG\.?\s*\d+[A-Za-z]?)", " ".join(labels), re.I)
                    caption = m.group(1) if m else ""
                if box[2] - box[0] < 20 or box[3] - box[1] < 20:
                    continue
                if _TABLE_CAPTION.match(caption) and not drawing_sheet:
                    inner = _segments_from_words([w for w in words if _inside([w["x0"], w["top"], w["x1"], w["bottom"]], box)])
                    grid = _ascii_table(inner) or _gap_table(inner)
                    if grid:                       # 「Table N」の表を図の画像のままにせず、行列として持つ
                        table_n += 1
                        entry["blocks"].append({"t": "table", "bbox": [round(v, 1) for v in box], "id": f"t{table_n}",
                                                "rows": grid, "size": 0, "gap": True})
                        continue
                kind = _classify_figure(caption, labels, drawing_sheet)
                if kind == "figure" and len(_NUM.findall(" ".join(labels))) == 0 and any(_ASCII_ART.search(l) for l in labels):
                    kind = "ascii"
                fig_n += 1
                fid = f"p{i + 1}f{fig_n}"
                scale = OCR_DPI / 72
                if "img" not in render_cache:
                    render()
                img = render_cache["img"]
                crop = img.crop((int(box[0] * scale), int(box[1] * scale), int(box[2] * scale), int(box[3] * scale)))
                figures[fid] = to_webp(crop)
                block = {"t": "figure", "bbox": [round(v, 1) for v in box], "id": fid, "kind": kind,
                         "caption": caption, "size": 0, "bytes": len(figures[fid])}
                if kind == "graph":
                    block["axis_text"] = " ".join(labels)[:400]
                entry["blocks"].append(block)
            entry["blocks"].extend(b for b in text_blocks)
            entry["_order"] = [id(b) for b in entry["blocks"]]
            pages.append(entry)
            page.flush_cache()
            if progress:
                progress(i + 1, count)
        if not finalize:
            return Result(layout={"version": VERSION, "engine": "light", "page_count": total, "pages": pages},
                          figures=figures, stats={"tables": table_n - table_base})
        _headings(pages)
        _mark_furniture(pages)
        for entry in pages:
            entry.pop("_order", None)
            entry["blocks"] = _reading_order(entry)
        layout = {"version": VERSION, "engine": "light", "page_count": total, "pages": pages}
        return Result(layout=layout, figures=figures, stats=_stats(layout, figures))
    finally:
        pdf.close()
        with PDFIUM_LOCK:
            rpdf.close()


def finalize_layout(pages: list[dict], total: int) -> dict:
    """塊ごとに取り出したページをつないだあとの仕上げ（見出し・ヘッダーは文書全体で判定する）。"""
    _headings(pages)
    _mark_furniture(pages)
    for entry in pages:
        entry.pop("_order", None)
        entry["blocks"] = _reading_order(entry)
    return {"version": VERSION, "engine": "light", "page_count": total, "pages": pages}


def _reading_order(entry: dict) -> list[dict]:
    """段組の順に並んだ本文と、表・図を、上端（左→右）で混ぜた読む順にする。"""
    text = [b for b in entry["blocks"] if b["t"] in ("text", "heading", "furniture")]
    other = [b for b in entry["blocks"] if b["t"] in ("table", "figure", "graph")]
    out: list[dict] = []
    other.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    for blk in text:
        while other and other[0]["bbox"][1] <= blk["bbox"][1]:
            out.append(other.pop(0))
        out.append(blk)
    out.extend(other)
    return out


def _headings(pages: list[dict]) -> None:
    """文書全体の本文の大きさ（文字数で重み）を基準に見出しを決める。ページごとに決めると表紙・短いページで狂う。"""
    for method in ("text", "ocr"):
        sizes: list[tuple[float, int]] = [(b["size"], len(b["text"])) for p in pages if p["method"] == method
                                          for b in p["blocks"] if b["t"] == "text"]
        if not sizes:
            continue
        sizes.sort()
        half, acc, body = sum(n for _, n in sizes) / 2, 0, sizes[0][0]
        for size, n in sizes:
            acc += n
            if acc >= half:
                body = size
                break
        for p in pages:
            if p["method"] != method:
                continue
            for b in p["blocks"]:
                if b["t"] != "text":
                    continue
                text, size = b["text"], b["size"]
                big = size >= body * (1.15 if method == "text" else 1.45)
                bold = method == "text" and b.get("bold") and len(text) <= 120 and len(b.get("lines", [])) <= 2
                if (big or bold) and len(text) <= 200 and len(text) >= 2:
                    b["t"] = "heading"
                    m = re.match(r"^(\d+(?:\.\d+)*)\.?\s", text)
                    b["level"] = min(4, (m.group(1).count(".") + 1) if m else (1 if size >= body * 1.5 else 2))
                b.pop("bold", None)


def _mark_furniture(pages: list[dict]) -> None:
    """ほとんどのページに繰り返し出る上下の行（ヘッダー・フッター・ページ番号）を印づける。"""
    if len(pages) < 3:
        return
    seen: dict[tuple, int] = {}
    for p in pages:
        keys = set()
        for b in p["blocks"]:
            if b["t"] != "text":
                continue
            y0, y1 = b["bbox"][1], b["bbox"][3]
            if y1 < p["h"] * 0.09 or y0 > p["h"] * 0.9:
                keys.add((re.sub(r"\d+", "#", b["text"])[:60], round(y0 / 12)))
        for k in keys:
            seen[k] = seen.get(k, 0) + 1
    furn = {k for k, v in seen.items() if v >= max(3, 0.3 * len(pages))}
    for p in pages:
        for b in p["blocks"]:
            if b["t"] == "text" and (re.sub(r"\d+", "#", b["text"])[:60], round(b["bbox"][1] / 12)) in furn:
                b["t"] = "furniture"


def _stats(layout: dict, figures: dict[str, bytes]) -> dict:
    kinds: dict[str, int] = {}
    for p in layout["pages"]:
        for b in p["blocks"]:
            kinds[b["t"]] = kinds.get(b["t"], 0) + 1
    figs = [b for p in layout["pages"] for b in p["blocks"] if b["t"] == "figure"]
    return {"pages": len(layout["pages"]), "blocks": kinds, "figure_kinds": _count(b["kind"] for b in figs),
            "figure_bytes": sum(len(v) for v in figures.values()),
            "ocr_pages": sum(1 for p in layout["pages"] if p["method"] == "ocr")}


def _count(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return out


# ---------------------------------------------------------------- 検索の断片（表・図の説明）

def table_markdown(rows: list[list[str]]) -> str:
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(c.replace("|", "/") for c in r) + " |" for r in norm]
    lines.insert(1, "|" + " --- |" * width)
    return "\n".join(lines)


def table_csv(rows: list[list[str]]) -> str:
    import csv

    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue()


def search_passages(layout: dict) -> list[dict]:
    """表・図を検索に出せる断片にする。{text, locator}（locator に page・kind・id・bbox）。"""
    out: list[dict] = []
    for p in layout["pages"]:
        # 表の直前の「Table N」の行を表の題名として付ける
        texts = [b for b in p["blocks"] if b["t"] in ("text", "heading")]
        for b in p["blocks"]:
            if b["t"] == "table" and b.get("not_table"):
                continue                # 表でないと分類された罫線（グラフの枠・流れ図の箱）は表の断片にしない
            if b["t"] == "table":
                above = [t for t in texts if t["bbox"][3] <= b["bbox"][1] + 4 and re.match(r"^\s*(Table|表|TABLE)", t["text"])]
                title = max(above, key=lambda t: t["bbox"][3])["text"][:200] if above else ""
                if b.get("giveup") and not b.get("vlm"):
                    from app.knowledge.reader import giveup as reader_giveup

                    out.append(reader_giveup.passage(b, p["n"], title))      # 抽出を断念した表: 題名・周りの文・「画像のみ」（崩れた行は索引に入れない）
                    continue
                text = (f"{title}\n" if title else "") + f"（p.{p['n']} の表）\n" + table_markdown(b["rows"])
                if b.get("rows") and not b.get("vlm_only") and not b.get("orig_unreliable"):
                    out.append({"text": text, "locator": {"page": p["n"], "kind": "table", "id": b["id"], "bbox": b["bbox"]}})
                v = b.get("vlm")
                if v and v.get("rows"):       # 画像を VLM で読んだ表（モデルの読み取り・未確認の値に印）
                    from app.knowledge import pdf_tables

                    out.append({"text": (f"{title}\n" if title else "") + pdf_tables.passage(v, p["n"]),
                                "locator": {"page": p["n"], "kind": "table", "id": b["id"], "bbox": b["bbox"],
                                            "source": v.get("source", "vlm"),
                                            **({"basis": "model_inference"} if v.get("source", "vlm") == "vlm" else {})}})
            elif b["t"] == "graph" and b.get("giveup") and not b.get("vlm_graph"):
                from app.knowledge.reader import giveup as reader_giveup

                out.append(reader_giveup.passage(b, p["n"]))        # 数値化を断念したグラフ: 題名・周りの文・「画像のみ」
            elif b["t"] == "graph" and b.get("vlm_graph"):
                from app.knowledge.reader import graph as reader_graph

                out += reader_graph.passages(b)         # グラフ: 曲線ごとの折れ点の表（点を間引き・未確認の印）
            elif b["t"] == "figure" and (b.get("caption") or b.get("axis_text")):
                text = f"（p.{p['n']} の{_KIND_JA.get(b['kind'], '図')}）{b.get('caption', '')}"
                if b.get("axis_text"):
                    text += f"\n軸・目盛りの文字: {b['axis_text']}"
                out.append({"text": text, "locator": {"page": p["n"], "kind": "figure_caption", "id": b["id"], "bbox": b["bbox"]}})
    return out


_KIND_JA = {"figure": "図", "graph": "グラフ", "drawing": "図面", "ascii": "図"}


# ---------------------------------------------------------------- 再構成（HTML）

PAGE_CSS = """
.dx{--dx-fg:#18181b;--dx-mut:#71717a;--dx-line:#d4d4d8;--dx-bg:#fff;color:var(--dx-fg);font-family:system-ui,sans-serif}
@media (prefers-color-scheme:dark){.dx{--dx-fg:#e4e4e7;--dx-mut:#a1a1aa;--dx-line:#3f3f46;--dx-bg:#18181b}}
.dx-pg{position:relative;container-type:inline-size;background:var(--dx-bg);border:1px solid var(--dx-line);width:100%;overflow:hidden}
.dx-pg .b{position:absolute;margin:0;line-height:1.12;overflow:visible;white-space:normal}
.dx-pg .b[data-lw]{transform-origin:0 50%}
.dx-pg h1.b,.dx-pg h2.b,.dx-pg h3.b,.dx-pg h4.b{font-weight:700}
.dx-pg .furn{opacity:.45}
.dx-pg table{border-collapse:collapse;width:100%;height:100%;table-layout:fixed}
.dx-pg td,.dx-pg th{border:1px solid var(--dx-line);padding:0 .3em;overflow:hidden;vertical-align:top;word-break:break-word}
.dx-pg figure.b{display:block}
.dx-pg figure.b img{width:100%;height:100%;display:block;object-fit:fill}
.dx-flow{padding:.5rem .75rem;border:1px solid var(--dx-line);background:var(--dx-bg);font-size:.9rem;line-height:1.55}
.dx-flow table{border-collapse:collapse;margin:.5rem 0;max-width:100%;display:block;overflow-x:auto}
.dx-flow td,.dx-flow th{border:1px solid var(--dx-line);padding:.15rem .4rem;font-size:.8rem}
.dx-flow figure{margin:.6rem 0}.dx-flow img{max-width:100%;height:auto;display:block}
.dx-flow figcaption{font-size:.75rem;color:var(--dx-mut)}
.dx-flow h1,.dx-flow h2,.dx-flow h3,.dx-flow h4{margin:.8rem 0 .3rem;font-size:1rem}
.dx-flow p{margin:.35rem 0}
"""


def _esc(s: str) -> str:
    return _html.escape(s, quote=True)


def rebuild_html(layout: dict, page: int, *, fig_url: Callable[[str], str | None], mode: str = "layout") -> str:
    """1 ページ分の再構成の HTML。mode=layout は元の位置どおり（座標を % と cqw で置く）、mode=flow は読む順に並べる。
    文字はすべてエスケープする。画像は fig_url(図の id) の返す URL だけ（None なら枠だけ）。"""
    entry = next((p for p in layout["pages"] if p["n"] == page), None)
    if entry is None:
        raise ValueError("ページがありません")
    w, h = entry["w"], entry["h"]
    out: list[str] = []
    if mode == "flow":
        out.append(f'<div class="dx dx-flow" data-page="{page}">')
        for b in entry["blocks"]:
            if b["t"] == "furniture":
                continue
            out.append(_block_flow(b, fig_url))
        out.append("</div>")
        return "".join(out)
    out.append(f'<div class="dx"><div class="dx-pg" data-page="{page}" style="aspect-ratio:{w}/{h}">')
    for b in entry["blocks"]:
        x0, y0, x1, y1 = b["bbox"]
        pos = f"left:{x0 / w * 100:.2f}%;top:{y0 / h * 100:.2f}%;width:{max(x1 - x0, 1) / w * 100:.2f}%;height:{max(y1 - y0, 1) / h * 100:.2f}%"
        if b["t"] in ("text", "heading", "furniture"):
            tag = f"h{min(b.get('level', 2) + 1, 4)}" if b["t"] == "heading" else "p"
            size = b.get("size") or 10
            cls = "b furn" if b["t"] == "furniture" else "b"
            # 行ごとの座標で置く（文字の幅の違いがあっても、行の頭は元の位置・隣の行と重ならない）
            cls = "b furn" if b["t"] == "furniture" else "b"
            for ln in b.get("lines") or [[*b["bbox"], b["text"]]]:
                lx0, ly0, lx1, ly1, ltext = ln
                # 行の高さ＝元の bbox の高さ。line-height も同じにして、文字を bbox の上下の中央（元の基準線の近く）へ置く。
                # data-lw は元の行の幅（ページ幅に対する %）。ブラウザのフォントは元の PDF と字幅が違うので、描いたあと
                # frontend（fitRebuildLines）が実際の幅を測り、横だけ scaleX で bbox の幅に合わせる（pdf.js のテキスト層と同じ考え方）
                lh = max(ly1 - ly0, 1) / h * 100
                lpos = f"left:{lx0 / w * 100:.2f}%;top:{ly0 / h * 100:.2f}%;height:{lh:.2f}%;line-height:{max(ly1 - ly0, 1) / w * 100:.3f}cqw"
                out.append(f'<{tag} class="{cls}" data-block="{b["t"]}" data-lw="{max(lx1 - lx0, 1) / w * 100:.3f}" style="{lpos};white-space:nowrap;font-size:{size / w * 100:.3f}cqw">{_esc(ltext)}</{tag}>')
        elif b["t"] == "table" and b.get("not_table"):
            continue                    # 表でないと分類された罫線は再構成でも表にしない（元の図は左の画像）
        elif b["t"] in ("table", "graph") and b.get("giveup") and not b.get("vlm") and not b.get("vlm_graph"):
            url = fig_url(b["giveup"].get("image") or "")        # 抽出を断念した図表は、枠の切り抜き画像で出す
            img = f'<img src="{_esc(url)}" alt="抽出を断念した図表（画像で保存）">' if url else ""
            out.append(f'<figure class="b" data-block="giveup" data-id="{_esc(b["id"])}" title="{_esc(b["giveup"].get("label", ""))}" style="{pos}">{img}</figure>')
        elif b["t"] == "table":
            shown = b["vlm"]["rows"] if b.get("orig_unreliable") and b.get("vlm") else b["rows"]          # 元の抽出が崩れていて読み直した表があるときはそちらを出す
            rows = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>" for r in shown)
            size = min(10, max(5, (y1 - y0) / max(len(b["rows"]), 1) * 0.55))
            out.append(f'<div class="b" data-block="table" data-id="{_esc(b["id"])}" style="{pos};font-size:{size / w * 100:.3f}cqw"><table>{rows}</table></div>')
        elif b["t"] == "figure":
            url = fig_url(b["id"])
            img = f'<img src="{_esc(url)}" alt="{_esc(b.get("caption") or "図")}">' if url else ""
            out.append(f'<figure class="b" data-block="figure" data-id="{_esc(b["id"])}" style="{pos}">{img}</figure>')
    out.append("</div></div>")
    return "".join(out)


def _block_flow(b: dict, fig_url) -> str:
    if b["t"] == "heading":
        return f'<h{min(b.get("level", 2) + 1, 4)}>{_esc(b["text"])}</h{min(b.get("level", 2) + 1, 4)}>'
    if b["t"] == "text":
        return f"<p>{_esc(b['text'])}</p>"
    if b["t"] == "table" and b.get("not_table"):
        return ""
    if b["t"] in ("table", "graph") and b.get("giveup") and not b.get("vlm") and not b.get("vlm_graph"):
        url = fig_url(b["giveup"].get("image") or "")
        img = f'<img src="{_esc(url)}" alt="抽出を断念した図表（画像で保存）">' if url else ""
        return f'<figure data-id="{_esc(b["id"])}">{img}<figcaption>{_esc(b["giveup"].get("label", ""))}（画像で保存）</figcaption></figure>'
    if b["t"] == "table":
        rows = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>" for r in b["rows"])
        return f'<table data-id="{_esc(b["id"])}">{rows}</table>'
    if b["t"] == "graph" and b.get("vlm_graph"):
        from app.knowledge.reader import graph as reader_graph

        g = b["vlm_graph"]
        return "".join(f'<table data-id="{_esc(b["id"])}" data-curve="{i}"><caption>{_esc(g.get("title", ""))} — {_esc(c["name"])}</caption>'
                       + "".join("<tr>" + "".join(f"<td>{_esc(x)}</td>" for x in row.strip("|").split("|")) + "</tr>"
                                 for row in reader_graph.markdown(c, g["x_axis"], g["y_axis"]).splitlines() if not row.startswith("|---"))
                       + "</table>" for i, c in enumerate(g["curves"]))
    if b["t"] == "figure":
        url = fig_url(b["id"])
        img = f'<img src="{_esc(url)}" alt="{_esc(b.get("caption") or "図")}">' if url else ""
        cap = f"<figcaption>{_esc(b['caption'])}</figcaption>" if b.get("caption") else ""
        return f"<figure>{img}{cap}</figure>"
    return ""


# ---------------------------------------------------------------- Docling の出力を同じ形へ

def from_docling(doc: dict) -> dict:
    """Docling の `export_to_dict()` を、このモジュールのレイアウトへ変換する（図の画像は含めない）。"""
    pages_meta = {int(k): v for k, v in (doc.get("pages") or {}).items()}
    pages: dict[int, dict] = {}

    def page_of(n: int) -> dict:
        meta = pages_meta.get(n, {}).get("size", {"width": 612, "height": 792})
        return pages.setdefault(n, {"n": n, "w": float(meta["width"]), "h": float(meta["height"]), "method": "docling", "blocks": []})

    def bbox_of(prov: dict, ph: float) -> list[float]:
        b = prov["bbox"]
        if str(b.get("coord_origin", "")).upper().endswith("BOTTOMLEFT"):
            return [round(b["l"], 1), round(ph - b["t"], 1), round(b["r"], 1), round(ph - b["b"], 1)]
        return [round(b["l"], 1), round(b["t"], 1), round(b["r"], 1), round(b["b"], 1)]

    tn = fn = 0
    for t in doc.get("texts") or []:
        for prov in t.get("prov") or []:
            pg = page_of(prov["page_no"])
            label = t.get("label", "text")
            kind = "heading" if label in ("section_header", "title") else "furniture" if label in ("page_header", "page_footer") else "text"
            blk = {"t": kind, "bbox": bbox_of(prov, pg["h"]), "size": 10.0, "text": t.get("text", "")}
            if kind == "heading":
                blk["level"] = min(4, int(t.get("level", 1)) + 0)
            pg["blocks"].append(blk)
    for t in doc.get("tables") or []:
        cells = (t.get("data") or {}).get("table_cells") or []
        nrows = (t.get("data") or {}).get("num_rows", 0)
        ncols = (t.get("data") or {}).get("num_cols", 0)
        grid = [["" for _ in range(ncols)] for _ in range(nrows)]
        for c in cells:
            for r in range(c["start_row_offset_idx"], min(c["end_row_offset_idx"], nrows)):
                for k in range(c["start_col_offset_idx"], min(c["end_col_offset_idx"], ncols)):
                    grid[r][k] = c.get("text", "")
        for prov in (t.get("prov") or [])[:1]:
            pg = page_of(prov["page_no"])
            tn += 1
            pg["blocks"].append({"t": "table", "bbox": bbox_of(prov, pg["h"]), "id": f"t{tn}", "rows": grid, "size": 0})
    for t in doc.get("pictures") or []:
        for prov in (t.get("prov") or [])[:1]:
            pg = page_of(prov["page_no"])
            fn += 1
            pg["blocks"].append({"t": "figure", "bbox": bbox_of(prov, pg["h"]), "id": f"d{fn}", "kind": "figure", "caption": "", "size": 0})
    out = [pages[k] for k in sorted(pages)]
    for p in out:
        p["blocks"].sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    return {"version": VERSION, "engine": "docling", "page_count": len(out), "pages": out}


# ---------------------------------------------------------------- 国立国会図書館の layouttext を同じ形へ

_NDL_FURNITURE = ("柱", "ノンブル")        # 柱（ページの上の書名・章名）・ノンブル（ページ番号）。本文の検索に入れない
_NDL_FIGURE = ("図版",)
_NDL_PAGE_NO = re.compile(r"_R?0*(\d+)\.[A-Za-z0-9]+$")
_NUM_KANJI = "一二三四五六七八九十百〇０-９0-9"
_HEAD_LEVELS: tuple[tuple[re.Pattern, int], ...] = (
    (re.compile(rf"^\s*第\s*[{_NUM_KANJI}]+\s*[編部]"), 1),
    (re.compile(rf"^\s*第\s*[{_NUM_KANJI}]+\s*章"), 2),
    (re.compile(rf"^\s*第\s*[{_NUM_KANJI}]+\s*節"), 3),
    (re.compile(rf"^\s*(?:[{_NUM_KANJI}]+|[a-zA-Zａ-ｚＡ-Ｚ])\s*[.．、)）]"), 3),
)


def _ndl_heading_level(text: str) -> int:
    for pattern, level in _HEAD_LEVELS:
        if pattern.match(text):
            if level == 3 and re.match(r"^\s*[a-zA-Zａ-ｚＡ-Ｚ]\s*[.．、)）]", text):
                return 4            # 「a. 鐵心のある場合」のような小見出しは 1 段下
            return level
    return 2


def _ndl_page_no(imagename: str, fallback: int) -> int:
    m = _NDL_PAGE_NO.search(imagename or "")
    return int(m.group(1)) if m else fallback


def _ndl_box(el) -> list[float]:
    x, y = float(el.get("X", 0)), float(el.get("Y", 0))
    return [x, y, x + float(el.get("WIDTH", 0)), y + float(el.get("HEIGHT", 0))]


def _union(boxes: list[list[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _norm_line(d: dict, seq: int, block_id: str = "") -> dict:
    """行の dict（type・bbox〔x0,y0,x1,y1 または x,y,w,h〕・conf・text・order）を内部の形にそろえる。"""
    box = d.get("bbox") or [d.get("x", 0), d.get("y", 0), d.get("x", 0) + d.get("w", d.get("width", 0)), d.get("y", 0) + d.get("h", d.get("height", 0))]
    order = d.get("order")
    return {"ndl_type": str(d.get("type") or d.get("ndl_type") or "本文"), "bbox": [float(v) for v in box[:4]],
            "conf": float(d.get("conf") or 0), "order": int(order) if isinstance(order, (int, float)) and not isinstance(order, bool) else None,
            "text": str(d.get("text") or ""), "block": block_id, "seq": seq}


def reading_order(lines: list[dict], width: float, height: float) -> tuple[list[dict], dict]:
    """行を読み順に並べる（NDL の ORDER は信用しない。コマ 20 では Y の小さい行に大きい ORDER が付いていた）。汎用の決まり:
    見開き（width > height）は行の中心の X で左右のページに分け、縦書き（行の高さ > 幅×2 が過半）は右のページ・X の大きい順、
    横書きは左のページ・Y の順（同じ行は X の順）。戻りは (並べた行, {spread, vertical})。各行に side（L/R/""）を付ける。"""
    spread = width > height > 0
    vertical = bool(lines) and sum(1 for ln in lines if (ln["bbox"][3] - ln["bbox"][1]) > 2 * (ln["bbox"][2] - ln["bbox"][0])) * 2 > len(lines)
    sides: dict[str, list[dict]] = {"L": [], "R": [], "": []}
    for ln in lines:
        cx = (ln["bbox"][0] + ln["bbox"][2]) / 2
        ln["side"] = ("L" if cx < width / 2 else "R") if spread else ""
        sides[ln["side"]].append(ln)
    out: list[dict] = []
    bands_seen = 1
    for side in (("R", "L") if vertical else ("L", "R")) if spread else ("",):
        # 段組: 縦書きは上下の段（上の段を右から左へ読み切ってから下の段）、横書きは左右の段（左の段を上から下へ読み切ってから右の段）
        bands = _bands(sides[side], vertical)
        bands_seen = max(bands_seen, len(bands))
        for group in bands:
            if vertical:
                group.sort(key=lambda ln: (-(ln["bbox"][0] + ln["bbox"][2]) / 2, ln["bbox"][1]))
            else:
                group.sort(key=lambda ln: ((ln["bbox"][1] + ln["bbox"][3]) / 2, ln["bbox"][0]))
                rows: list[list[dict]] = []          # 同じ行（中心の Y の差が行の高さの半分以内）は X の順
                for ln in group:
                    cy = (ln["bbox"][1] + ln["bbox"][3]) / 2
                    first = rows[-1][0]["bbox"] if rows else None
                    if first and abs(cy - (first[1] + first[3]) / 2) <= 0.5 * (first[3] - first[1]):
                        rows[-1].append(ln)
                    else:
                        rows.append([ln])
                group = [ln for row in rows for ln in sorted(row, key=lambda x: x["bbox"][0])]
            out.extend(group)
    return out, {"spread": spread, "vertical": vertical, "bands": bands_seen}


def _bands(lines: list[dict], vertical: bool) -> list[list[dict]]:
    """1 ページ（見開きなら片側）の行を段に分ける。縦書きは Y の上下の段、横書きは X の左右の段。段の切れ目は、行の進む向き（縦書きは Y・横書きは X）に
    どの行も通らない帯（行の太さの中央値の半分以上）。段をまたぐ長い行（題・通しの行。長さの中央値の 1.5 倍超）は切れ目を探すときに除き、始まりのある段に入れる。
    横書きは表（列の間に隙間がある）を段と取り違えないよう、各段が行の 25% 以上・幅の 25% 以上のときだけ分ける。分けられなければ 1 段のまま返す。"""
    if len(lines) < 6:
        return [list(lines)]
    lo, hi = (1, 3) if vertical else (0, 2)               # 行の進む向きの座標
    tlo, thi = (0, 2) if vertical else (1, 3)             # 行の太さの向きの座標
    lengths = sorted(ln["bbox"][hi] - ln["bbox"][lo] for ln in lines)
    median_len = lengths[len(lengths) // 2]
    thick = sorted(ln["bbox"][thi] - ln["bbox"][tlo] for ln in lines)
    min_gap = 0.5 * thick[len(thick) // 2]
    core = sorted((ln for ln in lines if ln["bbox"][hi] - ln["bbox"][lo] <= 1.5 * median_len), key=lambda ln: ln["bbox"][lo])
    cuts: list[float] = []
    reach = None
    for ln in core:
        if reach is not None and ln["bbox"][lo] - reach >= min_gap:
            cuts.append((reach + ln["bbox"][lo]) / 2)
        reach = ln["bbox"][hi] if reach is None else max(reach, ln["bbox"][hi])
    if not cuts:
        return [list(lines)]
    bands: list[list[dict]] = [[] for _ in range(len(cuts) + 1)]
    for ln in lines:
        bands[sum(1 for c in cuts if ln["bbox"][lo] >= c)].append(ln)
    bands = [b for b in bands if b]
    if not vertical:
        extent = max(ln["bbox"][hi] for ln in lines) - min(ln["bbox"][lo] for ln in lines)
        if any(len(b) < 0.25 * len(lines) or (max(x["bbox"][hi] for x in b) - min(x["bbox"][lo] for x in b)) < 0.25 * extent for b in bands):
            return [list(lines)]
    return bands


def _adjacent(prev: dict, ln: dict, vertical: bool) -> bool:
    """同じ段落の続きか（読み順で隣り合い、行の間があいていない）。"""
    pb, lb = prev["bbox"], ln["bbox"]
    if vertical:
        return pb[0] - lb[2] <= 1.5 * (pb[2] - pb[0])
    return lb[1] - pb[3] <= 1.5 * (pb[3] - pb[1])


def _build_page(n: int, width: float, height: float, image: str, lines: list[dict], frames: list[dict]) -> dict:
    out = {"n": n, "koma": n, "w": width, "h": height, "method": "ndl-ocr", "unit": "px", "image": image, "blocks": []}
    flow = [ln for ln in lines if ln["ndl_type"] not in _NDL_FURNITURE]
    furniture = [ln for ln in lines if ln["ndl_type"] in _NDL_FURNITURE]
    ordered, info = reading_order(flow, width, height)
    out["spread"], out["vertical"] = info["spread"], info["vertical"]
    blocks: list[dict] = []
    prev: dict | None = None
    for ln in ordered:
        kind = ln["ndl_type"]
        thick = ln["bbox"][3] - ln["bbox"][1]
        item = {"bbox": ln["bbox"], "conf": ln["conf"], "order": ln["order"], "ndl_type": kind, "side": ln["side"]}
        if kind == "タイトル本文":
            blocks.append({"t": "heading", "size": float(thick), "text": ln["text"], "level": _ndl_heading_level(ln["text"]),
                           "lines": [dict(item, text=ln["text"])], **{k: item[k] for k in ("bbox", "conf", "order", "ndl_type", "side")}})
            prev = None
            continue
        last = blocks[-1] if blocks else None
        if (prev is not None and last is not None and last["t"] == "text" and prev["ndl_type"] == kind and prev["side"] == ln["side"]
                and prev["block"] == ln["block"] and _adjacent(prev, ln, info["vertical"])):
            last["lines"].append(dict(item, text=ln["text"]))
            last["text"] += ln["text"]
            last["bbox"] = _union([last["bbox"], ln["bbox"]])
            last["conf"] = round(sum(x["conf"] for x in last["lines"]) / len(last["lines"]), 3)
        else:
            blk = {"t": "text", "size": float(thick), "text": ln["text"], "lines": [dict(item, text=ln["text"])],
                   **{k: item[k] for k in ("bbox", "conf", "order", "ndl_type", "side")}}
            if kind == "キャプション":
                blk["role"] = "caption"
            blocks.append(blk)
        prev = ln
    for b in blocks:       # 行ごとの座標・CONF・NDL の ORDER は locator（lines）と品質の判定に使う
        b["lines"] = [{"bbox": x["bbox"], "conf": x["conf"], "order": x["order"], "text": x["text"]} for x in b["lines"]]
    out["blocks"] = blocks
    for fr in frames + furniture:
        t = fr["ndl_type"]
        base = {"bbox": fr["bbox"], "size": 0, "conf": fr["conf"], "ndl_type": t}
        if t in _NDL_FIGURE:
            out["blocks"].append({**base, "t": "figure", "id": f"p{n}f{sum(1 for b in out['blocks'] if b['t'] == 'figure') + 1}", "kind": "figure", "caption": ""})
        elif t in _NDL_FURNITURE:
            out["blocks"].append({**base, "t": "furniture", "text": fr.get("text", "")})
    return out


def _ndl_page(page, fallback_n: int, koma: int | None) -> dict:
    """XML の PAGE 1 つ → レイアウトのページ。"""
    image = page.get("IMAGENAME", "")
    n = koma if koma is not None else _ndl_page_no(image, fallback_n)
    lines: list[dict] = []
    frames: list[dict] = []
    block_seq = 0
    for child in page:
        if child.tag == "TEXTBLOCK":
            block_seq += 1
            for el in child.iter("LINE"):
                lines.append(_norm_line({"type": el.get("TYPE"), "bbox": _ndl_box(el), "conf": el.get("CONF"), "text": el.get("STRING"),
                                         "order": int(el.get("ORDER")) if (el.get("ORDER") or "").isdigit() else None}, len(lines), f"b{block_seq}"))
        elif child.tag == "LINE":
            lines.append(_norm_line({"type": child.get("TYPE"), "bbox": _ndl_box(child), "conf": child.get("CONF"), "text": child.get("STRING"),
                                     "order": int(child.get("ORDER")) if (child.get("ORDER") or "").isdigit() else None}, len(lines)))
        elif child.tag == "BLOCK":
            frames.append(_norm_line({"type": child.get("TYPE"), "bbox": _ndl_box(child), "conf": child.get("CONF")}, len(frames)))
    return _build_page(n, float(page.get("WIDTH", 0)), float(page.get("HEIGHT", 0)), image, lines, frames)


def _dict_page(item: dict, fallback_n: int, koma: int | None) -> dict:
    """行の dict の列（Noesis の /knowledge/books/{pid}/page/{koma}/text の形）→ レイアウトのページ。
    item: {"koma", "w", "h", "lines": [{type, bbox, conf, text, order?}]}。w・h が無ければ行の外接から見積もる。type が 図版 の行は枠（figure）、柱・ノンブルは furniture。"""
    lines = [_norm_line(d, i) for i, d in enumerate(item.get("lines") or [])]
    frames = [ln for ln in lines if ln["ndl_type"] in _NDL_FIGURE]
    lines = [ln for ln in lines if ln["ndl_type"] not in _NDL_FIGURE]
    allb = [ln["bbox"] for ln in lines + frames]
    width = float(item.get("w") or (max(b[2] for b in allb) if allb else 0))
    height = float(item.get("h") or (max(b[3] for b in allb) if allb else 0))
    n = koma if koma is not None else int(item.get("koma") or fallback_n)
    return _build_page(n, width, height, str(item.get("image") or ""), lines, frames)


def toc_from_layout(layout: dict, *, max_level: int = 3, min_conf: float = 0.3) -> list[dict]:
    """レイアウトの見出しから目次（{title, koma, level}）を作る。読み順（ページ・ORDER）のまま。CONF の低い見出し・同じ題の連続は除く。"""
    toc: list[dict] = []
    for page in layout.get("pages", []):
        for b in page["blocks"]:
            if b["t"] != "heading" or b.get("level", 2) > max_level or b.get("conf", 1.0) < min_conf:
                continue
            title = re.sub(r"\s+", " ", b["text"]).strip()
            if not title or (toc and toc[-1]["title"] == title and toc[-1]["koma"] == page.get("koma", page["n"])):
                continue
            toc.append({"title": title, "koma": page.get("koma", page["n"]), "level": b.get("level", 2)})
    return toc


def from_layouttext(sources: "str | tuple[int, str] | Iterable[str | tuple[int, str]]", *, pid: str = "") -> dict:
    """NDL の layouttext（OCR の座標つき XML）を、このモジュールのレイアウトへ変換する。

    sources: XML の文字列、(コマ番号, XML) の組、または行の dict の列（{"koma", "w", "h", "lines": [{type, bbox, conf, text}]}・
    (コマ番号, 行の列)。Noesis の /knowledge/books/{pid}/page/{koma}/text の形）、またはそれらの並び（本は 1 コマ 1 ファイル）。コマ番号は、与えられなければ
    IMAGENAME（…_R0000020.jp2 → 20）から読む。座標は NDL の画像のピクセル（unit=px。原点は左上）。
    ブロックは読み順（reading_order: 見開き・縦横書きを見て座標から決める。NDL の ORDER は信用せず block["order"] に残すだけ）に並べる。見出し（TYPE=タイトル本文）は level を付け、柱・ノンブルは furniture、図版は figure にする。
    各ブロックは conf（CONF の平均）と lines（行の bbox・conf・order・text）を持つ。目次は layout["toc"]、OCR の品質は layout["ocr"]
    （conf_mean・geta_ratio＝判読できない 〓 の割合）。"""
    import xml.etree.ElementTree as ET

    def one(src) -> tuple[int | None, "str | dict"]:
        if isinstance(src, tuple):
            koma, body = src
            return koma, ({"lines": body} if isinstance(body, list) else body)
        return (int(src["koma"]) if isinstance(src, dict) and src.get("koma") is not None else None), src

    if isinstance(sources, (str, dict)) or (isinstance(sources, tuple) and len(sources) == 2 and isinstance(sources[0], int)):
        sources = [sources]
    pages: list[dict] = []
    for koma, body in (one(s) for s in sources):
        if isinstance(body, dict):
            pages.append(_dict_page(body, len(pages) + 1, koma))
            continue
        for page in ET.fromstring(body).iter("PAGE"):
            pages.append(_ndl_page(page, len(pages) + 1, koma))
    pages.sort(key=lambda p: p["n"])
    chars = geta = 0
    confs: list[float] = []
    for p in pages:
        for b in p["blocks"]:
            if b["t"] in ("text", "heading"):
                for ln in b.get("lines", []):
                    confs.append(ln["conf"])
                    chars += len(ln["text"])
                    geta += ln["text"].count("〓")
    layout = {"version": VERSION, "engine": "ndl-layouttext", "page_count": len(pages), "pages": pages,
              "ocr": {"conf_mean": round(sum(confs) / len(confs), 3) if confs else 0.0, "geta_ratio": round(geta / chars, 4) if chars else 0.0}}
    if pid:
        layout["pid"] = pid
    layout["toc"] = toc_from_layout(layout)
    return layout
