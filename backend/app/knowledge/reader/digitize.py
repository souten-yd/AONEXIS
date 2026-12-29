"""グラフの数値化（WebPlotDigitizer と同じ考え方。numpy・Pillow・pypdfium2・pdfplumber だけ。新しい依存は足さない）。

役割分担（2026-12-02 利用者「点数の分解能をもっと高く・標準偏差 5% 以下」）:
- VLM は軸の名前・単位・線形か対数か・曲線の名前と色や線種・題・注記だけを返す（graph.py）。**値の点は VLM に推し量らせない**。
- 較正（calibrate_axes）: 目盛りの数字の位置をページの文字層（PDF の文字の座標。無ければ OCR の箱）から取り、
  画素（PDF の点）⇔値の対応を軸ごとに最小二乗で作る（対数軸は log10 で線形）。残差を記録し、画像から検出した枠・目盛り線に
  吸着させて照らす。
- 数値化: ベクターの PDF は線のパス（描画命令）から直接（vector_curves。最も正確）、取れなければ画像（200dpi）から曲線の色で画素を選び、
  x 方向に既定 200 点で y を取る（raster_curves。同じ x に複数の画素は線の中心・縦の段差と途切れは保つ）。
座標は PDF の点・原点は左上（pdfplumber と同じ）。
"""
from __future__ import annotations

from app.knowledge.source_snapshot import plumber_input, pdfium_input

import io
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

DPI = 200
SAMPLES = 200                # x 方向の既定の点の数（設定: CONTROL_DECK_GRAPH_SAMPLES）
_NUM = re.compile(r"^[-−–+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$|^[-−–+]?\d+(?:\.\d+)?$")
COLOR_NAMES = {"black": (0, 0, 0), "黒": (0, 0, 0), "red": (220, 30, 30), "赤": (220, 30, 30), "blue": (30, 60, 220), "青": (30, 60, 220),
               "green": (30, 160, 50), "緑": (30, 160, 50), "orange": (255, 140, 0), "橙": (255, 140, 0), "purple": (150, 50, 170),
               "紫": (150, 50, 170), "gray": (128, 128, 128), "grey": (128, 128, 128), "灰": (128, 128, 128), "brown": (140, 80, 40),
               "cyan": (0, 180, 200), "magenta": (200, 0, 200), "yellow": (220, 200, 0)}


def parse_number(text: str) -> float | None:
    t = text.strip().replace("−", "-").replace("–", "-").replace(",", "")
    return float(t) if _NUM.match(text.strip().replace("−", "-").replace("–", "-")) else None


# ---------------------------------------------------------------- 文字（文字層 → 無ければ OCR）

def page_words(pdf_path: Path, page: int, *, ocr: bool = True) -> tuple[list[dict], str]:
    """ページの語 [{text,x0,x1,top,bottom}]（PDF の点・左上原点）と出どころ（text_layer / ocr / none）。
    数字がほとんど無い（画像だけのページ）ときは tesseract の箱を使う。"""
    import pdfplumber

    with pdfplumber.open(plumber_input(pdf_path)) as pdf:
        pg = pdf.pages[page - 1]
        words = [{"text": w["text"], "x0": w["x0"], "x1": w["x1"], "top": w["top"], "bottom": w["bottom"]}
                 for w in pg.extract_words(keep_blank_chars=False, use_text_flow=False)]
    seen: set = set()
    uniq = []
    for w in words:                      # 太字風の重ね打ち（同じ語を同じ位置へ何度も描く PDF）は 1 つにする
        key = (w["text"], round(w["x0"] / 1.5), round(w["top"] / 1.5))
        if key not in seen:
            seen.add(key)
            uniq.append(w)
    words = uniq
    if sum(1 for w in words if parse_number(w["text"]) is not None) >= 3 or not ocr or not shutil.which("tesseract"):
        return words, "text_layer" if words else "none"
    img = render(pdf_path, page, DPI)
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "p.png"
        from PIL import Image
        Image.fromarray(img).save(png)
        out = subprocess.run(["tesseract", str(png), "-", "--psm", "11", "tsv"], capture_output=True, timeout=240).stdout.decode("utf-8", "replace")
    k = 72 / DPI
    got = []
    for line in out.splitlines()[1:]:
        c = line.split("\t")
        if len(c) >= 12 and c[11].strip() and float(c[10]) > 30:
            x, y, ww, hh = (int(c[6]), int(c[7]), int(c[8]), int(c[9]))
            got.append({"text": c[11].strip(), "x0": x * k, "x1": (x + ww) * k, "top": y * k, "bottom": (y + hh) * k})
    return got, "ocr"


def render(pdf_path: Path, page: int, dpi: int = DPI, *, vector_off: bool = False) -> np.ndarray:
    import pypdfium2

    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない
        pdf = pypdfium2.PdfDocument(pdfium_input(pdf_path))
        try:
            return np.asarray(pdf[page - 1].render(scale=dpi / 72).to_pil().convert("RGB"))
        finally:
            pdf.close()


# ---------------------------------------------------------------- 較正

def _fit(positions: list[float], values: list[float], log: bool) -> dict | None:
    """pos → value（対数は log10 value）の最小二乗。残差は軸の幅に対する比（対数軸は log の幅）。"""
    if len(positions) < 3 or len(set(values)) < 3:
        return None
    if log and min(values) <= 0:
        return None
    vals = np.log10(values) if log else np.asarray(values, float)
    p = np.asarray(positions, float)
    a, b = np.polyfit(p, vals, 1)
    pred = a * p + b
    span = float(vals.max() - vals.min()) or 1.0
    res = np.abs(pred - vals) / span
    return {"a": float(a), "b": float(b), "log": log, "residual_max": float(res.max()), "residual_rms": float(math.sqrt((res ** 2).mean())),
            "n": len(positions)}


def _rows(words: list[dict], axis: str, region: tuple[float, float, float, float] | None) -> list[list[dict]]:
    nums = []
    for w in words:
        v = parse_number(w["text"])
        if v is None:
            continue
        cx, cy = (w["x0"] + w["x1"]) / 2, (w["top"] + w["bottom"]) / 2
        if region and not (region[0] <= cx <= region[2] and region[1] <= cy <= region[3]):
            continue
        nums.append({**w, "v": v, "cx": cx, "cy": cy})
    groups: dict[int, list[dict]] = {}
    key = "cy" if axis == "x" else "x1"            # x 軸の目盛りは同じ高さ・y 軸の目盛りは右端がそろう
    tol = 2.5
    for w in sorted(nums, key=lambda w: w[key]):
        for g in groups.values():
            if abs(g[0][key] - w[key]) <= tol:
                g.append(w)
                break
        else:
            groups[len(groups)] = [w]
    return [sorted(g, key=lambda w: w["cx"] if axis == "x" else w["cy"]) for g in groups.values() if len(g) >= 3]


def ink_centers(img: np.ndarray, words: list[dict], dpi: int = DPI) -> list[dict]:
    """数字の語の位置を、画像の中の文字の墨（暗い画素）の外接の中心に直す。文字層の箱は字体の上下の余白を含み、
    中心が目盛りからずれる（実測で軸の幅の 1.5%）ため。墨が取れない語はそのまま。"""
    k = dpi / 72
    out = []
    for w in words:
        if parse_number(w["text"]) is None:
            out.append(w)
            continue
        x0, x1 = max(int(w["x0"] * k) - 1, 0), int(w["x1"] * k) + 2
        y0, y1 = max(int(w["top"] * k) - 1, 0), int(w["bottom"] * k) + 2
        sub = img[y0:y1, x0:x1].mean(axis=2) < 140
        ys, xs = np.where(sub)
        if len(xs) < 4:
            out.append(w)
            continue
        nw = dict(w)
        nw.update({"x0": (x0 + xs.min()) / k, "x1": (x0 + xs.max() + 1) / k, "top": (y0 + ys.min()) / k, "bottom": (y0 + ys.max() + 1) / k})
        out.append(nw)
    return out


def calibrate_axes(words: list[dict], *, log_x: bool | None = None, log_y: bool | None = None,
                   region: tuple[float, float, float, float] | None = None) -> dict | None:
    """文字層の数字の並びから x・y の較正を作る。log_x/log_y は VLM が言った線形（False）・対数（True）。None は両方試して残差の小さい方。
    戻り {"x": axis, "y": axis, "ok": bool}。axis = {scale, a, b, residual_max, residual_rms, ticks[{label,value,pos}], n}。"""
    out: dict = {}
    for axis, want_log in (("x", log_x), ("y", log_y)):
        best = None
        for row in _rows(words, axis, region):
            pos = [w["cx"] if axis == "x" else w["cy"] for w in row]
            vals = [w["v"] for w in row]
            if len(set(round(p, 1) for p in pos)) < len(pos) or not all(b > a for a, b in zip(pos, pos[1:])):
                continue
            # y は画像の下向きが正なので、値が下がる並び（上から下へ減る）が普通
            for log in ([want_log] if want_log is not None else [False, True]):
                fit = _fit(pos, vals, log)
                row_, pos_, vals_ = row, pos, vals
                if (fit is None or fit["residual_max"] > 0.02) and len(pos) >= 5:
                    # 外れた 1 つ（軸の途切れの印の「0」・混じった別の数字）を除いて当てはめ直す
                    for j in range(len(pos)):
                        sub = _fit(pos[:j] + pos[j + 1:], vals[:j] + vals[j + 1:], log)
                        if sub and sub["residual_max"] <= 0.02 and (fit is None or sub["residual_max"] < fit["residual_max"]):
                            fit, row_, pos_, vals_ = sub, row[:j] + row[j + 1:], pos[:j] + pos[j + 1:], vals[:j] + vals[j + 1:]
                if fit is None:
                    continue
                score = (fit["residual_max"] > 0.02, -fit["n"], fit["residual_max"])
                if want_log is None and log is False and fit["residual_max"] > 0.02:
                    continue
                if best is None or score < best[0]:
                    best = (score, fit, row_, pos_, vals_)
        if best is None:
            return None
        _, fit, row, pos, vals = best
        fit["scale"] = "log" if fit.pop("log") else "linear"
        fit["ticks"] = [{"label": w["text"], "value": v, "pos": round(p, 2)} for w, v, p in zip(row, vals, pos)]
        out[axis] = fit
    out["ok"] = out["x"]["residual_max"] <= 0.02 and out["y"]["residual_max"] <= 0.02
    return out


def to_value(axis: dict, pos: float) -> float:
    v = axis["a"] * pos + axis["b"]
    return 10 ** v if axis["scale"] == "log" else v


def to_pos(axis: dict, value: float) -> float:
    v = math.log10(value) if axis["scale"] == "log" else value
    return (v - axis["b"]) / axis["a"]


def span_of(axis: dict) -> float:
    """誤差の分母に使う軸の幅（対数軸は log10 の幅）。目盛りの範囲。"""
    vals = [t["value"] for t in axis["ticks"]]
    return (math.log10(max(vals)) - math.log10(min(vals))) if axis["scale"] == "log" else (max(vals) - min(vals))


def snap_to_lines(img: np.ndarray, cal: dict, dpi: int = DPI) -> dict:
    """画像から長い縦線・横線（目盛り線・グリッド・枠）を見つけ、文字の中心の較正と照らす。
    ラベルの位置から 2.5pt 以内に線があればその線へ寄せて較正し直す（残差が小さくなったときだけ採用）。
    記録: cal[axis]["snap"] = {"snapped": 寄せた数, "residual_before", "residual_after"}。frame（枠の点座標）も付ける。"""
    k = dpi / 72
    gray = img.mean(axis=2)
    dark = gray < 200
    xs = [t["pos"] for t in cal["x"]["ticks"]]
    ys = [t["pos"] for t in cal["y"]["ticks"]]
    x0, x1 = int(min(xs) * k) - 40, int(max(xs) * k) + 40
    y0, y1 = int(min(ys) * k) - 40, int(max(ys) * k) + 40
    x0, y0 = max(x0, 0), max(y0, 0)
    sub = dark[y0:y1, x0:x1]
    cols = sub.mean(axis=0)
    rows = sub.mean(axis=1)
    vlines = _line_centers(cols, 0.5)
    hlines = _line_centers(rows, 0.5)
    for axis, lines, off in (("x", vlines, x0), ("y", hlines, y0)):
        a = cal[axis]
        pos = [t["pos"] for t in a["ticks"]]
        new = []
        snapped = 0
        for p in pos:
            cands = [(abs((c + off) / k - p), (c + off) / k) for c in lines]
            near = [c for c in cands if c[0] <= 2.5]
            if near:
                new.append(min(near)[1])
                snapped += 1
            else:
                new.append(p)
        before = a["residual_max"]
        if snapped >= 3:
            vals = [t["value"] for t in a["ticks"]]
            fit = _fit(new, vals, a["scale"] == "log")
            if fit and fit["residual_max"] <= before + 1e-9:
                a.update({k_: fit[k_] for k_ in ("a", "b", "residual_max", "residual_rms")})
                for t, p in zip(a["ticks"], new):
                    t["pos"] = round(p, 2)
        a["snap"] = {"snapped": snapped, "residual_before": before, "residual_after": a["residual_max"]}
    # 枠: 目盛りの範囲の外側で最も外にある長い線（目盛りの範囲 ±15% 以内）
    fx = [(c + x0) / k for c in vlines]
    fy = [(c + y0) / k for c in hlines]
    wx = (max(xs) - min(xs)) * 0.15
    wy = (max(ys) - min(ys)) * 0.15
    cal["frame"] = {"x0": min([min(xs)] + [c for c in fx if min(xs) - wx <= c <= min(xs) + 1]),
                    "x1": max([max(xs)] + [c for c in fx if max(xs) - 1 <= c <= max(xs) + wx]),
                    "y0": min([min(ys)] + [c for c in fy if min(ys) - wy <= c <= min(ys) + 1]),
                    "y1": max([max(ys)] + [c for c in fy if max(ys) - 1 <= c <= max(ys) + wy])}
    return cal


def _line_centers(frac: np.ndarray, thr: float) -> list[float]:
    idx = np.where(frac >= thr)[0]
    out, run = [], []
    for i in idx:
        if run and i != run[-1] + 1:
            out.append(float(np.mean(run)))
            run = []
        run.append(i)
    if run:
        out.append(float(np.mean(run)))
    return out


# ---------------------------------------------------------------- ベクターのパスから直接

def vector_paths(pdf_path: Path, page: int) -> list[dict]:
    """_vector_paths を pdfium のロック（pdfium_guard）の中で呼ぶ。"""
    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:
        return _vector_paths(pdf_path, page)


def _vector_paths(pdf_path: Path, page: int) -> list[dict]:
    """ページの線のパス [{pts[(x,y)…点・左上原点], color(rgb), width, closed, bbox}]。曲線（ベジェ）は端点だけ使う。
    変換は pdfium の物体行列で行い、物体の境界に収まらないものは捨てる（入れ子の座標系の取り違え対策）。"""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    pdf = pdfium.PdfDocument(pdfium_input(pdf_path))
    out: list[dict] = []
    try:
        pg = pdf[page - 1]
        height = pg.get_size()[1]
        for o in pg.get_objects(max_depth=8):
            if o.type != raw.FPDF_PAGEOBJ_PATH:
                continue
            h = o.raw
            n = raw.FPDFPath_CountSegments(h)
            if n < 2:
                continue
            m = raw.FS_MATRIX()
            raw.FPDFPageObj_GetMatrix(h, m)
            pts = []
            closed = False
            for i in range(n):
                seg = raw.FPDFPath_GetPathSegment(h, i)
                x, y = ctypes.c_float(), ctypes.c_float()
                raw.FPDFPathSegment_GetPoint(seg, x, y)
                if raw.FPDFPathSegment_GetType(seg) == raw.FPDF_SEGMENT_BEZIERTO and (i % 1 == 0):
                    pass
                if raw.FPDFPathSegment_GetClose(seg):
                    closed = True
                pts.append((m.a * x.value + m.c * y.value + m.e, m.b * x.value + m.d * y.value + m.f))
            l, b, r, t = o.get_bounds()
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if min(xs) < l - 2 or max(xs) > r + 2 or min(ys) < b - 2 or max(ys) > t + 2:
                continue
            red, g, bl, a = (ctypes.c_uint() for _ in range(4))
            raw.FPDFPageObj_GetStrokeColor(h, red, g, bl, a)
            fl, st = ctypes.c_int(), ctypes.c_int()
            raw.FPDFPath_GetDrawMode(h, fl, st)
            sw = ctypes.c_float()
            raw.FPDFPageObj_GetStrokeWidth(h, sw)
            out.append({"pts": [(x_, height - y_) for x_, y_ in pts], "width": round(float(sw.value), 2), "color": (red.value, g.value, bl.value), "stroke": bool(st.value),
                        "fill": fl.value != 0, "closed": closed, "bbox": [l, height - t, r, height - b]})
    finally:
        pdf.close()
    return out


def color_dist(a, b) -> float:
    return float(np.sqrt(sum((int(x) - int(y)) ** 2 for x, y in zip(a, b))))


def vector_curves(paths: list[dict], cal: dict, curves: list[dict], samples: int = SAMPLES) -> dict[int, dict]:
    """曲線ごと（curves[i]["color"] は名前か #rrggbb か (r,g,b)）に、色が近く 3 点以上ある線のパスを集めて値にする。
    枠（軸に平行な 4〜5 点の閉じた長方形）・目盛り・グリッド（2 点）は除く。点 = パスの頂点（正確）。多ければ x で 200 点へ。"""
    fr = cal["frame"]
    pad = 3
    # 点が枠の中（境界の ±3pt を含む）にある線のパス。2 点の線も入れる（704F は曲線を 2 点のパスの連なりで描く。軸の枠に重なる 0 V の区間も別のパス）。
    # 枠・グリッド・目盛りは曲線にならない: 長方形・太さが違う線とはつなげない（chains が太さごとに別に連ねる）・軸に平行で枠の幅の 9 割以上の 1 本線は除く
    lines = [p for p in paths if p["stroke"] and len(p["pts"]) == 2 and _frame_like(p, fr)]
    grid_w = min((p["width"] for p in lines), default=0)
    # 枠の幅いっぱいの 1 本線は、枠・軸の上のものと、最も細い太さ（グリッド）の線は除く。それより太い線（グリッドに重なる平らな曲線）は曲線の候補に残す
    keep_lines = {id(p) for p in lines if p["width"] > 1.5 * grid_w and not _on_frame(p, fr)}
    inside = [p for p in paths if p["stroke"] and len(p["pts"]) >= 2 and not _is_rect(p) and (not _frame_like(p, fr) or id(p) in keep_lines)
              and all(fr["x0"] - pad <= x <= fr["x1"] + pad and fr["y0"] - pad <= y <= fr["y1"] + pad for x, y in p["pts"])]
    out: dict[int, dict] = {}
    used: set[int] = set()
    rgbs = [parse_color(c.get("color")) for c in curves]
    for rgb in dict.fromkeys(rgbs):
        ids = [i for i, c in enumerate(rgbs) if c == rgb]
        if rgb is None and len(curves) > 1:
            continue                  # 色が分からない複数の曲線は、パスを割り当てられない
        pick = [(i, p) for i, p in enumerate(inside) if i not in used and (rgb is None or color_dist(p["color"], rgb) < 90)]
        chains = [ch for ch in _chains([p for _, p in pick]) if not _whole_frame(ch, fr)]
        chains = sorted(chains, key=lambda ch: -_extent(ch))[:len(ids)]
        # 同じ色の曲線が複数なら、右端が上（y が小さい）ものから曲線の順に割り当てる（VLM は上から下の順で返す約束）
        chains.sort(key=lambda ch: max((pt for p in ch for pt in p["pts"]), key=lambda pt: pt[0])[1])
        for ci, chain in zip(ids, chains):
            pts = _walk(chain)
            data = [[to_value(cal["x"], x), to_value(cal["y"], y)] for x, y in pts]
            out[ci] = {"points": _thin(data, samples, cal), "method": "vector", "n_raw": len(data), "paths": len(chain)}
    return out


def _extent(chain: list[dict]) -> float:
    return max(p["bbox"][2] for p in chain) - min(p["bbox"][0] for p in chain)


def _chains(paths: list[dict], tol: float = 2.5) -> list[list[dict]]:
    """端点どうしがつながる線のパスを 1 本の曲線にまとめる（段差など複数のパスで描く曲線）。引き出し線・注記の線はつながらないので別になる。"""
    n = len(paths)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    ends = [(p["pts"][0], p["pts"][-1]) for p in paths]
    for i in range(n):
        for j in range(i + 1, n):
            wa, wb = paths[i].get("width") or 0, paths[j].get("width") or 0
            if abs(wa - wb) > 0.3 * max(wa, wb):
                continue              # 太さが大きく違う線（グリッド・枠）とはつなげない（同じ曲線でも継ぎ目で太さが 1〜2 割違うことがある）
            if any(abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol for a in ends[i] for b in ends[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(paths[i])
    return list(groups.values())


def _frame_like(p: dict, fr: dict) -> bool:
    """軸に平行で枠の幅（高さ）の 9 割以上ある 1 本の線（グリッド線・枠・軸）。曲線の一部にはしない。"""
    xs = [x for x, _ in p["pts"]]
    ys = [y for _, y in p["pts"]]
    w, h = fr["x1"] - fr["x0"], fr["y1"] - fr["y0"]
    return (len(p["pts"]) == 2 and ((max(ys) - min(ys) < 1.0 and max(xs) - min(xs) >= 0.9 * w) or (max(xs) - min(xs) < 1.0 and max(ys) - min(ys) >= 0.9 * h)))


def _on_frame(p: dict, fr: dict) -> bool:
    xs = [x for x, _ in p["pts"]]
    ys = [y for _, y in p["pts"]]
    return any(abs(v - e) <= 1.5 for v in ys for e in (fr["y0"], fr["y1"])) and max(ys) - min(ys) < 1.0 or \
        any(abs(v - e) <= 1.5 for v in xs for e in (fr["x0"], fr["x1"])) and max(xs) - min(xs) < 1.0


def _whole_frame(chain: list[dict], fr: dict) -> bool:
    xs = [x for p in chain for x, _ in p["pts"]]
    ys = [y for p in chain for _, y in p["pts"]]
    return (max(xs) - min(xs) >= 0.9 * (fr["x1"] - fr["x0"])) and (max(ys) - min(ys) >= 0.9 * (fr["y1"] - fr["y0"])) and len(chain) >= 3


def _walk(chain: list[dict]) -> list[tuple[float, float]]:
    """つながったパスの点を、端から順にたどった並びにする（端が分からなければパスの順）。2 点のパスが多数連なる曲線用。"""
    if len(chain) == 1:
        return list(chain[0]["pts"])
    key = lambda pt: (round(pt[0] / 1.0), round(pt[1] / 1.0))
    adj: dict = {}
    for i, p in enumerate(chain):
        for pt in (p["pts"][0], p["pts"][-1]):
            adj.setdefault(key(pt), []).append(i)
    ends = [k for k, v in adj.items() if len(v) == 1]
    if not ends:
        return [pt for p in chain for pt in p["pts"]]
    start = min(ends)
    seen: set[int] = set()
    out: list[tuple[float, float]] = []
    cur = start
    while True:
        nxt = next((i for i in adj.get(cur, []) if i not in seen), None)
        if nxt is None:
            break
        seen.add(nxt)
        pts = chain[nxt]["pts"] if key(chain[nxt]["pts"][0]) == cur else chain[nxt]["pts"][::-1]
        out += pts if not out else pts[1:]
        cur = key(pts[-1])
    out += [pt for i, p in enumerate(chain) if i not in seen for pt in p["pts"]]
    return out


def _is_rect(p: dict) -> bool:
    xs = {round(x, 0) for x, _ in p["pts"]}
    ys = {round(y, 0) for _, y in p["pts"]}
    return len(p["pts"]) in (4, 5) and len(xs) <= 2 and len(ys) <= 2


def _thin(data: list[list[float]], samples: int, cal: dict) -> list[list[float]]:
    """点が多すぎるとき、samples*2 点へ間引く。等間隔の点に加え、曲がり角（段差・折れ点。向きが 12 度以上変わる点）は必ず残す。"""
    if len(data) <= samples * 2:
        return [[float(x), float(y)] for x, y in data]
    arr = np.asarray(data, float)
    nx = np.log10(np.maximum(arr[:, 0], 1e-300)) if cal["x"]["scale"] == "log" else arr[:, 0]
    ny = np.log10(np.maximum(arr[:, 1], 1e-300)) if cal["y"]["scale"] == "log" else arr[:, 1]
    nx = (nx - nx.min()) / ((np.ptp(nx)) or 1.0)
    ny = (ny - ny.min()) / ((np.ptp(ny)) or 1.0)
    d = np.diff(np.stack([nx, ny], axis=1), axis=0)
    ang = np.arctan2(d[:, 1], d[:, 0])
    turn = np.abs(np.angle(np.exp(1j * np.diff(ang))))
    corners = np.where(turn > np.radians(12))[0] + 1
    keep = np.unique(np.concatenate([np.linspace(0, len(arr) - 1, samples * 2).astype(int), corners, [0, len(arr) - 1]]))
    if len(keep) > samples * 4:               # 角が多すぎる（ぎざぎざの線）ときは等間隔だけ
        keep = np.unique(np.linspace(0, len(arr) - 1, samples * 2).astype(int))
    return [[float(arr[i, 0]), float(arr[i, 1])] for i in keep]


def parse_color(c) -> tuple[int, int, int] | None:
    if c is None:
        return None
    if isinstance(c, (tuple, list)) and len(c) == 3:
        return tuple(int(v) for v in c)
    s = str(c).strip().lower()
    if re.fullmatch(r"#[0-9a-f]{6}", s):
        return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))
    for k, v in COLOR_NAMES.items():
        if k in s:
            return v
    return None


# ---------------------------------------------------------------- 画像から

def raster_curves(img: np.ndarray, cal: dict, curves: list[dict], *, samples: int = SAMPLES, dpi: int = DPI) -> dict[int, dict]:
    """描画の領域（枠の内側）を切り出し、曲線の色に近い画素を選び、x ごとに y（線の中心）を取る。
    グリッド（薄い灰色）・文字・凡例は色で除く。1 列に画素の塊が複数あれば直前の y に近い塊を線とし、塊が縦に長い（段差）ときは
    上下の端を両方残す。途切れは補間せず、短い（4% 以内）ものだけ補間して未確認の印を付ける。"""
    k = dpi / 72
    fr = cal["frame"]
    x0, x1 = int(fr["x0"] * k) + 4, int(fr["x1"] * k) - 3
    y0, y1 = int(fr["y0"] * k) + 4, int(fr["y1"] * k) - 3
    crop = img[y0:y1, x0:x1].astype(int)
    out: dict[int, dict] = {}
    palette = _auto_colors(crop) if any(parse_color(c.get("color")) is None for c in curves) else []
    rgbs = [parse_color(c.get("color")) or (palette[i] if i < len(palette) else (0, 0, 0)) for i, c in enumerate(curves)]
    masks: dict[tuple, np.ndarray] = {}
    for rgb in set(rgbs):
        tol = 70 if sum(rgb) > 90 else 85
        mask = np.sqrt(((crop - np.array(rgb)) ** 2).sum(axis=2)) < tol
        if max(rgb) < 60:
            mask &= crop.mean(axis=2) < 90          # 黒は薄い灰色のグリッドを除く
            opened = _open(mask)
            if opened.sum() >= 0.3 * max(mask.sum(), 1):
                mask = opened                         # 細い黒線（グリッド）を除き、太い曲線を残す
        masks[rgb] = mask
    for rgb, mask in masks.items():
        ids = [i for i, c in enumerate(rgbs) if c == rgb]
        parts = [mask] if len(ids) == 1 else _split_components(mask, len(ids))
        for ci, part in zip(ids, parts):
            pts, flags = _trace(part, samples)
            if not pts:
                continue
            pts, flags = _bridge_frame(pts, flags, part.shape[1], part.shape[0], samples)
            data = [[to_value(cal["x"], (px + x0 + 0.5) / k), to_value(cal["y"], (py + y0 + 0.5) / k)] for (px, py) in pts]
            out[ci] = {"points": data, "method": "raster", "flags": flags, "gaps": sum(1 for f in flags if f), "pixels": int(part.sum())}
    return dict(sorted(out.items()))


def _bridge_frame(pts: list[tuple[float, float]], flags: list[bool], w: int, h: int, samples: int,
                  edge: int = 9) -> tuple[list[tuple[float, float]], list[bool]]:
    """軸の枠に重なって走る区間の補い。枠の線と曲線は同じ色で、枠の内側だけを見るので、枠の上を通る区間は画素が取れず抜ける（704F 図 14 の 0 V の線）。
    曲線の端（先頭・末尾）または途切れの前後が、枠の同じ辺の上（辺から edge 画素以内）で、間が x の 3% 以上空いているとき、その辺の上に直線で補い、
    補った点は「未確認」（flag）にする。枠の上で連続していると見える場合だけ補う（曲線が別の所から来ていれば補わない）。"""
    if len(pts) < 2:
        return pts, flags

    def side(pt):
        x, y = pt
        return "t" if y <= edge else "b" if y >= h - 1 - edge else "l" if x <= edge else "r" if x >= w - 1 - edge else ""

    step = max(1.0, w / max(samples - 1, 1))
    gap = 0.03 * w
    out: list[tuple[float, float]] = []
    fl: list[bool] = []

    def fill(a, b):
        n = max(int((b[0] - a[0]) / step), 1)
        for j in range(1, n):
            t = j / n
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            fl.append(True)

    first = pts[0]
    if first[0] > gap and side(first) in ("t", "b"):              # 先頭より左に枠の上の区間がある
        a = (0.0, first[1])
        out.append(a)
        fl.append(True)
        fill(a, first)
    for i, (pt, f) in enumerate(zip(pts, flags)):
        if i and pt[0] - pts[i - 1][0] > gap and side(pt) == side(pts[i - 1]) in ("t", "b"):
            fill(pts[i - 1], pt)
        out.append(pt)
        fl.append(f)
    last = pts[-1]
    if (w - 1) - last[0] > gap and side(last) in ("t", "b"):
        b = (float(w - 1), last[1])
        fill(last, b)
        out.append(b)
        fl.append(True)
    return out, fl


def _open(mask: np.ndarray) -> np.ndarray:
    """3×3 の開（収縮→膨張）。幅 2 画素以下の線（グリッド）が消える。"""
    from PIL import Image, ImageFilter

    im = Image.fromarray((mask * 255).astype("uint8"))
    return np.asarray(im.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))) > 127


def _components(mask: np.ndarray) -> list[np.ndarray]:
    """連結成分（列ごとの塊の隣り合わせを併合）。大きい順の画素の座標配列 (ys, xs) のリスト。"""
    h, w = mask.shape
    parent: dict[tuple[int, int], tuple[int, int]] = {}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    prev: list[tuple[int, int]] = []
    runs_all: list[list[tuple[int, int]]] = []
    for x in range(w):
        runs = _runs(mask[:, x])
        for r in runs:
            parent[(x, r[0])] = (x, r[0])
        for r in runs:
            for q in prev:
                if q[0] <= r[1] + 1 and r[0] <= q[1] + 1:
                    ra, rb = find((x, r[0])), find((x - 1, q[0]))
                    if ra != rb:
                        parent[ra] = rb
        runs_all.append(runs)
        prev = runs
    groups: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    for x, runs in enumerate(runs_all):
        for r in runs:
            groups.setdefault(find((x, r[0])), []).append((x, r[0], r[1]))
    comps = []
    for g in groups.values():
        m = np.zeros((h, w), bool)
        for x, a, b in g:
            m[a:b + 1, x] = True
        comps.append(m)
    return sorted(comps, key=lambda m: -int(m.sum()))


def _split_components(mask: np.ndarray, n: int) -> list[np.ndarray]:
    """同じ色の曲線 n 本を、大きい連結成分 n 個に分け、右端の y が小さい（上にある）順に並べる（VLM は上から下の順で返す約束）。"""
    comps = _components(mask)[:n]
    def right_y(m):
        xs = np.where(m.any(axis=0))[0]
        ys = np.where(m[:, xs.max()])[0]
        return ys.mean()
    return sorted(comps, key=right_y)


def _auto_colors(crop: np.ndarray) -> list[tuple[int, int, int]]:
    """色が分からない曲線用: 彩度のある画素を色相で分け、画素の多い順に代表色（最も彩度の高い色）を返す。
    同じ線の縁（薄い色）は同じ色相として 1 本にまとめる。色の付かない（黒だけの）グラフは空＝呼び出し側が黒 1 本にする。"""
    import colorsys

    px = crop.reshape(-1, 3)
    sat = px.max(axis=1) - px.min(axis=1)
    px = px[sat > 80]
    if len(px) == 0:
        return []
    q = (px // 32) * 32 + 16
    keys, counts = np.unique(q, axis=0, return_counts=True)
    clusters: list[dict] = []
    for key, n in sorted(zip(map(tuple, keys.tolist()), counts.tolist()), key=lambda kc: -kc[1]):
        h, s_, v = colorsys.rgb_to_hsv(*(min(c, 255) / 255 for c in key))
        for c in clusters:
            dh = min(abs(h - c["h"]), 1 - abs(h - c["h"]))
            if dh < 0.06:
                c["n"] += n
                if s_ * v > c["sv"]:
                    c["sv"], c["rgb"] = s_ * v, key
                break
        else:
            clusters.append({"h": h, "n": n, "sv": s_ * v, "rgb": key})
    top = max(c["n"] for c in clusters)
    return [tuple(min(int(v), 255) for v in c["rgb"]) for c in sorted(clusters, key=lambda c: -c["n"]) if c["n"] >= 0.12 * top][:6]


def _drop_text_like(mask: np.ndarray) -> np.ndarray:
    return mask


def _trace(mask: np.ndarray, samples: int) -> tuple[list[tuple[float, float]], list[bool]]:
    """列ごとの塊を追跡して (px, py) の列（crop の画素座標）を作る。samples 個の x へ等間隔に標本化。"""
    h, w = mask.shape
    cols = np.where(mask.any(axis=0))[0]
    if len(cols) < 3:
        return [], []
    xs_target = np.unique(np.linspace(cols.min(), cols.max(), samples).round().astype(int))
    pts: list[tuple[float, float]] = []
    flags: list[bool] = []
    prev: float | None = None
    gap_limit = max(3, int(0.04 * w))
    for x in xs_target:
        runs = _runs(mask[:, x])
        if not runs:
            continue
        # 直前の y に近い塊（最初は画素の多い塊）
        if prev is None:
            run = max(runs, key=lambda r: r[1] - r[0])
        else:
            run = min(runs, key=lambda r: min(abs(r[0] - prev), abs(r[1] - prev), abs((r[0] + r[1]) / 2 - prev)))
        top, bot = run
        center = (top + bot) / 2
        if bot - top >= 6 and prev is None:             # 先頭の列が縦に長い（段差が最初にある）: 端に近い方から順に両端を残す（枠の上から立ち上がる線）
            near, far = (top, bot) if top < (h - 1 - bot) else (bot, top)
            pts.append((float(x), float(near)))
            flags.append(False)
            pts.append((float(x), float(far)))
            flags.append(False)
            prev = far
        elif bot - top >= 6 and prev is not None:          # 縦に長い塊＝段差。直前から遠い端 → 近い端の順に両方残す
            near, far = (top, bot) if abs(top - prev) < abs(bot - prev) else (bot, top)
            pts.append((float(x), float(near)))
            flags.append(False)
            pts.append((float(x), float(far)))
            flags.append(False)
            prev = far
        else:
            pts.append((float(x), float(center)))
            flags.append(False)
            prev = center
    # 途切れの補間（短い 4% 以内だけ・未確認の印）。長い途切れは補間せず空ける（曲線が無い区間）
    filled: list[tuple[float, float]] = []
    fflags: list[bool] = []
    step = max(1.0, (xs_target[-1] - xs_target[0]) / max(len(xs_target) - 1, 1))
    for p, f in zip(pts, flags):
        if filled and step * 1.5 < p[0] - filled[-1][0] <= gap_limit:
            x_a, y_a = filled[-1]
            n = int((p[0] - x_a) / step)
            for j in range(1, n):
                t = j / n
                filled.append((x_a + (p[0] - x_a) * t, y_a + (p[1] - y_a) * t))
                fflags.append(True)
        filled.append(p)
        fflags.append(f)
    return filled, fflags


def _runs(col: np.ndarray) -> list[tuple[int, int]]:
    idx = np.where(col)[0]
    if len(idx) == 0:
        return []
    out, start, last = [], idx[0], idx[0]
    for i in idx[1:]:
        if i != last + 1:
            out.append((int(start), int(last)))
            start = i
        last = i
    out.append((int(start), int(last)))
    return out
