"""グラフの段（2026-12-02。評価書 2026-12-02-704Fのグラフ読み取り.md の設計案 6 章 ＋ 利用者「点数の分解能を高く・標準偏差 5% 以下」）。

- 見つけ方（find_pages）: 文字層の「FIGURE N.」「Fig. N」「図 N」の行のあるページと、配置（docextract）が graph と判定した図の両方。
  グラフらしさは較正できるか（目盛りの数字の並び）で決める。
- 役割分担: VLM は軸の名前・単位・線形か対数か・曲線の名前と色や線種・題・注記だけを返す（GRAPH_PROMPT）。**値の点は VLM に推し量らせない**。
  点は digitize.py（較正＋ベクターのパス／画素の追跡）で取る。VLM が使えない・渡せない文書も、自動の仕様（色は画素から）で数値化できる
  （数値化は手元の CPU だけ）。VLM に渡す判定は呼び出し側が vlm_ok で渡す（自前では判定しない）。
- 方法（core.register）: vector（描画命令のパス）・raster（画素の追跡）・vlm_points（VLM が折れ点を返す。最後の手段・照合用）。
  点数は正解が無くても測れる基準（較正の残差・範囲・本文の数値との一致）。
- 検算: 各点が文字層（吹き出し・式・表）の数に出るか。式（a+b/x など）は評価して照らす。出ない点は「補間・未確認」でなく通常の測定値として
  残し（status m）、文字層で確かめられた点は c、途切れを補間した点は g（未確認）。警告: 軸の範囲外・x が単調でない・較正の残差が大きい。
- 持ち方: block["vlm_graph"]。検索の断片は曲線ごとに点を間引いた表（既定 20 点）で、全点は meta（block）に。
"""
from __future__ import annotations

from app.knowledge.source_snapshot import pdfium_input

import asyncio
import json
import logging
import math
import re
from collections import Counter
from pathlib import Path

import numpy as np

from app.knowledge.reader import core, digitize as dg

logger = logging.getLogger("control_deck.knowledge.reader.graph")

GRAPH_RULES = 1
PASSAGE_POINTS = 20
FIGURE_LINE = re.compile(r"^[ \t]*(?:FIGURE|Figure|FIG\.?|Fig\.?|図)[ \t]*([0-9０-９]+[A-Za-z]?)[ \t]*[.:：．][ \t]*(\S[^\n]{0,200})$", re.M)

GRAPH_PROMPT = (
    "これは技術文書のグラフ（図）のページの画像です。グラフの**数値の点は読まないでください**。グラフの意味だけを JSON だけで返してください"
    "（説明・前置きは不要）。形式: {\"title\": \"図の題\", \"x_axis\": {\"name\": \"軸の名前\", \"unit\": \"単位\", \"scale\": \"linear か log\"}, "
    "\"y_axis\": {同じ形}, \"curves\": [{\"name\": \"曲線の名前・凡例\", \"color\": \"黒・赤・青などの線の色\", \"style\": \"実線・破線・点線など\"}], "
    "\"notes\": \"図の中の注記・式・吹き出しの文字（読めたままの文字列）\"}。曲線は**右端の高さが高い（画面の上にある）順**に並べる。"
    "目盛りが 1・10・100 のように 10 倍ずつ並ぶ軸は log。グラフが無ければ {\"curves\": []}。読めないものは空文字。")
POINTS_PROMPT = (
    "これは技術文書のグラフのページの画像です。軸と曲線ごとの折れ点（曲がる点・端点・段差の点）を JSON だけで返してください。"
    "形式: {\"curves\": [{\"name\": \"曲線の名前\", \"points\": [[x, y], ...]}]}。軸の目盛り・図の中の吹き出しや式に書かれた値を優先し、"
    "読めない点は含めないこと。画像に無い値を作らないこと。")


# ---------------------------------------------------------------- 見つけ方

def find_pages(texts: dict[int, str], layout_pages: list[dict] | None = None) -> list[dict]:
    """グラフを含みそうなページ [{page, label, caption, source, bbox|None}]。文字層の図の見出しと、配置の graph の図の和。"""
    found: dict[tuple[int, str], dict] = {}
    for n, text in sorted(texts.items()):
        for m in FIGURE_LINE.finditer(text or ""):
            label = f"図{m.group(1)}"
            found.setdefault((n, label), {"page": n, "label": label, "caption": m.group(2).strip(), "source": "caption", "bbox": None})
    for entry in layout_pages or []:
        graphs = [b for b in entry["blocks"] if b["t"] == "figure" and b.get("kind") == "graph"]
        for b in graphs:
            have = [v for k, v in found.items() if k[0] == entry["n"]]
            if have and len(graphs) == 1 and have[0]["bbox"] is None:
                have[0]["source"] = "caption+layout"
                continue
            found[(entry["n"], f"layout:{b['id']}")] = {"page": entry["n"], "label": b.get("caption", "")[:20] or "グラフ",
                                                          "caption": b.get("caption", ""), "source": "layout", "bbox": b["bbox"]}
    return sorted(found.values(), key=lambda f: (f["page"], f["label"]))


# ---------------------------------------------------------------- 仕様（VLM）

def parse_spec(answer: str | None) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (answer or "").strip(), flags=re.M)
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        obj = json.loads(text[s:e + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    curves = [{"name": str(c.get("name") or ""), "color": str(c.get("color") or ""), "style": str(c.get("style") or "")}
              for c in (obj.get("curves") or []) if isinstance(c, dict)]
    def axis(a):
        a = a if isinstance(a, dict) else {}
        return {"name": str(a.get("name") or ""), "unit": str(a.get("unit") or ""), "scale": "log" if str(a.get("scale", "")).lower().startswith("log") else "linear"}
    return {"title": str(obj.get("title") or ""), "x_axis": axis(obj.get("x_axis")), "y_axis": axis(obj.get("y_axis")), "curves": curves,
            "notes": str(obj.get("notes") or "")}


def _spec_key(spec: dict) -> tuple:
    def n(x):
        return re.sub(r"\s+", "", str(x or "")).lower()

    def axis(a):
        return (n(a.get("name")), n(a.get("unit")), a.get("scale"))
    return (axis(spec["x_axis"]), axis(spec["y_axis"]), tuple(sorted(n(c["name"]) for c in spec["curves"])))


def vote_specs(specs: list[dict | None]) -> tuple[dict | None, dict | None]:
    """VLM の意味づけ（軸の名前・単位・線形か対数か・曲線の名前）を複数回出させた結果の多数決（高品質以上。点は VLM に出させない）。
    項目（x 軸・y 軸・曲線の名前の集合）ごとに最頻の値を採り、(採った仕様, 投票の記録) を返す。
    記録 {"n": 有効な回数, "agree": 全項目が採った仕様と同じだった回数, "split": 項目ごとに過半数が無かったもの, "consensus": 全項目に過半数がある}。"""
    got = [sp for sp in specs if sp]
    if not got:
        return None, None
    keys = [_spec_key(sp) for sp in got]
    pick: list = []
    split: list[str] = []
    for i, field in enumerate(("x_axis", "y_axis", "curves")):
        top, cnt = max(Counter(k[i] for k in keys).items(), key=lambda kv: (kv[1], -keys.index(next(k for k in keys if k[i] == kv[0]))))
        pick.append(top)
        if len(got) >= 2 and cnt * 2 <= len(got):
            split.append(field)
    chosen = next((sp for sp, k in zip(got, keys) if all(k[i] == pick[i] for i in range(3))), None)
    if chosen is None:
        base = next(sp for sp, k in zip(got, keys) if k[0] == pick[0] or k[1] == pick[1] or k[2] == pick[2])
        chosen = {**base, "x_axis": next(sp["x_axis"] for sp, k in zip(got, keys) if k[0] == pick[0]),
                  "y_axis": next(sp["y_axis"] for sp, k in zip(got, keys) if k[1] == pick[1]),
                  "curves": next(sp["curves"] for sp, k in zip(got, keys) if k[2] == pick[2])}
    agree = sum(1 for k in keys if all(k[i] == pick[i] for i in range(3)))
    return chosen, {"n": len(got), "asked": len(specs), "agree": agree, "split": split, "consensus": not split}


def auto_spec(img: np.ndarray | None, cal: dict | None = None) -> dict:
    """VLM が使えない・渡せないときの仕様。曲線の色は画素から（色の付いた線の色の数。無ければ黒 1 本）。名前は付けない。
    色は軸の枠の内側だけで数える（ページの下の青いリンク文字などを曲線の色と取り違えない）。"""
    colors: list = []
    if img is not None and cal is not None:
        k = dg.DPI / 72
        fr = cal["frame"]
        crop = img[int(fr["y0"] * k) + 4:int(fr["y1"] * k) - 3, int(fr["x0"] * k) + 4:int(fr["x1"] * k) - 3]
        colors = dg._auto_colors(crop.astype(int)) if crop.size else []
        if not colors and crop.size:
            # 色の付いた線が無い（黒だけのグラフ）: 太い黒の連結成分の数を曲線の数とする（最大 4 本）。同じ色は右端の高さの順に割り当てる
            mask = dg._open(crop.mean(axis=2) < 90)
            comps = dg._components(mask)
            big = [c for c in comps if comps and c.sum() >= 0.15 * comps[0].sum()][:4]
            return {"title": "", "x_axis": {"name": "", "unit": "", "scale": None}, "y_axis": {"name": "", "unit": "", "scale": None},
                    "curves": [{"name": f"曲線{i + 1}", "color": "black", "style": ""} for i in range(max(len(big), 1))], "notes": ""}
    return {"title": "", "x_axis": {"name": "", "unit": "", "scale": None}, "y_axis": {"name": "", "unit": "", "scale": None},
            "curves": [{"name": f"曲線{i + 1}", "color": "#%02x%02x%02x" % c, "style": ""} for i, c in enumerate(colors)] or [{"name": "曲線1", "color": "black", "style": ""}],
            "notes": ""}


# ---------------------------------------------------------------- 検算

_FORMULA = re.compile(r"(?<![\w.])(\d+\.?\d*)\s*([+\-])\s*(\d+\.?\d*)\s*/\s*([A-Za-z])\b")
_NUMTOK = re.compile(r"(?<![\w.])[-−]?\d+(?:\.\d+)?(?![\w])")


def text_numbers(page_text: str) -> list[float]:
    return [float(t.replace("−", "-")) for t in _NUMTOK.findall(page_text or "")][:3000]


def text_formulas(page_text: str) -> list[tuple[float, float, float]]:
    """「124.6 + 2.77/t」型の式 → (a, 符号付き b, 1/x の係数)。y = a ± b / x。"""
    return [(float(a), float(b) * (1 if sign == "+" else -1), 0.0) for a, sign, b, _ in _FORMULA.findall(page_text or "")]


def verify_points(points: list[list[float]], cal: dict, page_text: str) -> str:
    """各点の状態の文字列（c = x か y が文字層の数に出る／式を評価して合う、m = 測定値のまま）。"""
    nums = np.asarray(text_numbers(page_text) or [np.nan], float)
    forms = text_formulas(page_text)
    sx, sy = dg.span_of(cal["x"]), dg.span_of(cal["y"])
    tol_x, tol_y = 0.004, 0.004
    out = []
    for x, y, *_ in points:
        ok = False
        for v, axis, tol in ((x, "x", tol_x), (y, "y", tol_y)):
            a = cal[axis]
            nv = np.log10(nums[nums > 0]) if a["scale"] == "log" else nums
            if a["scale"] == "log" and v <= 0:
                continue
            tv = math.log10(v) if a["scale"] == "log" else v
            nv = nv[np.isfinite(nv)]
            if len(nv) and np.min(np.abs(nv - tv)) <= tol * (sx if axis == "x" else sy):
                ok = True
                break
        if not ok and x:
            for a0, b0, _ in forms:
                yy = a0 + b0 / x
                ty = math.log10(yy) if cal["y"]["scale"] == "log" and yy > 0 else yy
                ay = math.log10(y) if cal["y"]["scale"] == "log" and y > 0 else y
                if abs(ty - ay) <= tol_y * sy:
                    ok = True
                    break
        out.append("c" if ok else "m")
    return "".join(out)


def warnings_for(curve_points: list[list[float]], cal: dict, *, step_ok: bool = True) -> list[str]:
    out = []
    for axis, idx in (("x", 0), ("y", 1)):
        vals = [p[idx] for p in curve_points]
        t = [t_["value"] for t_ in cal[axis]["ticks"]]
        lo, hi = min(t), max(t)
        margin = (hi - lo) * 0.05 if cal[axis]["scale"] == "linear" else 0
        if vals and (min(vals) < lo - margin - (abs(lo) * 1e-9) or max(vals) > hi + margin + 1e-9) and not (cal[axis]["scale"] == "log" and min(vals) >= lo / 1.5 and max(vals) <= hi * 1.5):
            out.append(f"{axis}_out_of_range")
    xs = [p[0] for p in curve_points]
    span = max(xs) - min(xs) if xs else 0
    if span and any(b < a - 0.01 * span for a, b in zip(xs, xs[1:])):
        out.append("x_not_monotone")
    return out


def thin(points: list[list[float]], n: int = PASSAGE_POINTS) -> list[int]:
    """表に出す点の番号（端・変化の大きい所を含めて n 点）。"""
    if len(points) <= n:
        return list(range(len(points)))
    return sorted({int(round(i)) for i in np.linspace(0, len(points) - 1, n)})


# ---------------------------------------------------------------- 点数（正解が無くても測れる基準）

def score_graph(cal: dict, found: dict[int, dict], expected: int, page_text: str) -> tuple[float, dict]:
    res = max(cal["x"]["residual_max"], cal["y"]["residual_max"])
    cal_s = 1 - min(1.0, res / 0.02)
    cov = min(1.0, len(found) / max(expected, 1))
    fr = cal["frame"]
    width = (fr["x1"] - fr["x0"]) or 1
    extents = []
    for c in found.values():
        xs = [dg.to_pos(cal["x"], p[0]) for p in c["points"] if p[0] > 0 or cal["x"]["scale"] == "linear"]
        extents.append(min(1.0, ((max(xs) - min(xs)) / width) / 0.5) if xs else 0.0)
    ext = float(np.mean(extents)) if extents else 0.0
    status = [verify_points(c["points"][:: max(1, len(c["points"]) // 60)], cal, page_text) for c in found.values()]
    tot = sum(len(s) for s in status)
    match = (sum(s.count("c") for s in status) / tot) if tot else 0.0
    text_s = 0.7 if not text_numbers(page_text) else min(1.0, 0.5 + match)
    score = 0.4 * cal_s + 0.3 * cov * ext + 0.3 * text_s
    return score, {"calibration": round(cal_s, 3), "coverage": round(cov, 3), "extent": round(ext, 3), "text_match": round(match, 3)}


def _pack(found: dict[int, dict], cal: dict, page_text: str, spec: dict) -> list[dict]:
    curves = []
    for i, c in found.items():
        pts = [[float(p[0]), float(p[1])] for p in c["points"]]
        status = list(verify_points(pts, cal, page_text))
        for j, fl in enumerate(c.get("flags") or []):
            if fl and j < len(status):
                status[j] = "g"
        meta = spec["curves"][i] if i < len(spec["curves"]) else {}
        curves.append({"name": meta.get("name") or f"曲線{i + 1}", "color": meta.get("color", ""), "style": meta.get("style", ""),
                       "points": [[round(p[0], 6), round(p[1], 6)] for p in pts], "status": "".join(status),
                       "warnings": warnings_for(pts, cal), "method": c.get("method", "")})
    return curves


# ---------------------------------------------------------------- 方法

def _ctx_curves(ctx: dict) -> list[dict]:
    return ctx["spec"]["curves"]


def _m_vector(ctx: dict):
    if ctx.get("rotation") or ctx.get("scanned"):
        return None
    found = dg.vector_curves(ctx["paths"](), ctx["cal"], _ctx_curves(ctx), ctx["samples"])
    # 描画の線とみなせる広がり（文字の輪郭のような小さいパスだけなら取れなかった扱い）
    fr = ctx["cal"]["frame"]
    width = fr["x1"] - fr["x0"]
    found = {i: c for i, c in found.items() if _spread(c, ctx["cal"]) >= 0.25 * width}
    if not found:
        return None
    # 照合: 画素で見た曲線の x の広がりより、パスから取れた広がりが大きく足りなければ、パスが途切れている（一部の線しか取れていない）ので使わない
    try:
        pix = dg.raster_curves(ctx["img"], ctx["cal"], _ctx_curves(ctx), samples=ctx["samples"])
    except Exception:  # noqa: BLE001 - 照合は補助
        pix = {}
    for i, c in found.items():
        if i in pix and _spread(pix[i], ctx["cal"]) - _spread(c, ctx["cal"]) > 0.15 * width:
            return None
    if len(found) < len(pix):
        return None
    return _scored(ctx, found, "ベクターの描画命令から直接（画素の追跡と広がりを照合）")


def _m_raster(ctx: dict):
    found = dg.raster_curves(ctx["img"], ctx["cal"], _ctx_curves(ctx), samples=ctx["samples"])
    return _scored(ctx, found, "画素の追跡（較正つき）") if found else None


async def _m_vlm_points(ctx: dict):
    from app.knowledge import pdf_ingest

    answer, model = await pdf_ingest.vlm_ask(POINTS_PROMPT, ctx["png"], ctx.get("job"), max_tokens=3000)
    ctx["model"] = model or ctx.get("model", "")
    if not answer:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip(), flags=re.M)
    s, e = text.find("{"), text.rfind("}")
    try:
        obj = json.loads(text[s:e + 1])
    except ValueError:
        return None
    found = {}
    for i, c in enumerate(obj.get("curves") or []):
        pts = [[float(a), float(b)] for a, b in (c.get("points") or []) if isinstance(a, (int, float)) and isinstance(b, (int, float))]
        if len(pts) >= 2:
            found[i] = {"points": pts, "method": "vlm_points"}
    if not found:
        return None
    score, checks = score_graph(ctx["cal"], found, len(_ctx_curves(ctx)), ctx["text"])
    score = min(score, 0.7)          # 点が目の読み（折れ点だけ）なので、基準に届かない（他の方法が取れないときの最後の手段）
    return {"result": found, "score": score, "checks": checks, "reason": "VLM の折れ点（点数の上限 0.7）"}


def _spread(c: dict, cal: dict) -> float:
    xs = [dg.to_pos(cal["x"], p[0]) for p in c["points"] if p[0] > 0 or cal["x"]["scale"] == "linear"]
    return (max(xs) - min(xs)) if xs else 0.0


def _scored(ctx: dict, found: dict, why: str) -> dict:
    score, checks = score_graph(ctx["cal"], found, len(_ctx_curves(ctx)), ctx["text"])
    return {"result": found, "score": score, "checks": checks, "reason": why}


core.register(core.Method("vector", "graph", _m_vector, cost=1))
core.register(core.Method("raster", "graph", _m_raster, cost=2))
core.register(core.Method("vlm_points", "graph", _m_vlm_points, cost=9, needs_vlm=True))


def subject_of(cal: dict | None, scanned: bool) -> str:
    """題材の種類（方法の成績をためる単位）。"""
    if cal is None:
        return "graph:uncalibrated"
    return "graph:" + ("scan" if scanned else "text") + ":" + ("log" if "log" in (cal["x"]["scale"], cal["y"]["scale"]) else "linear")


# ---------------------------------------------------------------- 1 ページ

async def read_page(pdf_path: Path, item: dict, page_text: str, *, vlm_ok: bool, job=None, only: str | None = None,
                    flagged: tuple[str, ...] = (), samples: int | None = None, spec: dict | None = None, votes: int = 1) -> dict | None:
    """1 つのグラフを読む。較正できなければ None（グラフではない）。戻りは block["vlm_graph"] の中身。"""
    import os

    from app.knowledge import pdf_tables

    samples = samples or int(os.environ.get("CONTROL_DECK_GRAPH_SAMPLES", str(dg.SAMPLES)))
    page = item["page"]
    words, source = await asyncio.to_thread(dg.page_words, pdf_path, page)
    img = await asyncio.to_thread(dg.render, pdf_path, page)
    words = dg.ink_centers(img, words)
    region = tuple(item["bbox"]) if item.get("bbox") else None
    png = None
    model = ""
    vote_info = None
    if spec is None and vlm_ok:
        from app.knowledge import pdf_ingest

        png = await asyncio.to_thread(pdf_tables.render_region, pdf_path, page, item.get("bbox"))
        specs = []
        for _ in range(max(votes, 1)):          # 高品質以上は意味づけだけを複数回出させて多数決（値の点は VLM に出させない）
            answer, model_i = await pdf_ingest.vlm_ask(GRAPH_PROMPT, png, job, max_tokens=1500)
            model = model_i or model
            specs.append(parse_spec(answer))
        spec, vote_info = vote_specs(specs) if votes > 1 else (specs[0], None)
    cal = dg.calibrate_axes(words, log_x=_flag(spec["x_axis"]["scale"]) if spec else None, log_y=_flag(spec["y_axis"]["scale"]) if spec else None, region=region)
    if cal is None:
        return None
    dg.snap_to_lines(img, cal)
    spec = spec or auto_spec(img, cal)
    scanned = source == "ocr"
    import pypdfium2

    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない
        pdf = pypdfium2.PdfDocument(pdfium_input(pdf_path))
        try:
            rotation = pdf[page - 1].get_rotation()
        finally:
            pdf.close()
    cache: dict = {}
    ctx = {"cal": cal, "img": img, "spec": spec, "text": page_text, "samples": samples, "rotation": rotation, "scanned": scanned,
           "paths": lambda: cache.setdefault("p", dg.vector_paths(pdf_path, page)), "job": job, "model": model}
    if vlm_ok and png is None:
        png = await asyncio.to_thread(pdf_tables.render_region, pdf_path, page, item.get("bbox"))
    ctx["png"] = png
    picked = await core.choose("graph", subject_of(cal, scanned), ctx, flagged=flagged, only=only, vlm_ok=vlm_ok)
    if picked["result"] is None:
        return None
    curves = _pack(picked["result"], cal, page_text, spec)
    warnings = sorted({w for c in curves for w in c["warnings"]})
    if max(cal["x"]["residual_max"], cal["y"]["residual_max"]) > 0.02:
        warnings.append("calibration_residual_high")
    if vote_info and not vote_info["consensus"]:
        warnings.append("spec_vote_split")           # 軸・曲線の意味づけが回ごとに割れた（どれが正しいか決められない）
    return {"title": spec["title"] or item.get("caption", ""), "label": item.get("label", ""), "x_axis": {**spec["x_axis"], "scale": cal["x"]["scale"]},
            "y_axis": {**spec["y_axis"], "scale": cal["y"]["scale"]}, "curves": curves, "notes": spec["notes"],
            "calibration": {k: {"scale": cal[k]["scale"], "residual_max": round(cal[k]["residual_max"], 6), "n": cal[k]["n"],
                                "ticks": [t["value"] for t in cal[k]["ticks"]]} for k in ("x", "y")},
            "frame": {k: round(float(v), 2) for k, v in cal["frame"].items()}, "method": picked["chosen"], "methods": picked["methods"],
            "reason": picked["reason"], "score": round(picked["score"], 3), "unconfirmed": not picked["confirmed"], "warnings": warnings,
            "model": ctx.get("model") or model, "page": page, "bbox": item.get("bbox"), "samples": samples, "rules": GRAPH_RULES,
            "flagged": list(flagged), **({"vote": vote_info} if vote_info else {})}


def _flag(scale) -> bool | None:
    return None if scale is None else scale == "log"


# ---------------------------------------------------------------- 段（取り込み・読み直しから）

async def refine_graphs(pdf_path: Path, layout_pages: list[dict], texts: dict[int, str], *, vlm_ok: bool, budget: int, job=None, votes: int = 1) -> dict:
    """グラフを見つけて読み、layout_pages の該当ページへ block {"t": "graph", "vlm_graph": …} を足す。集計を返す。"""
    stat = {"found": 0, "graphs": 0, "pages": [], "curves": 0, "points": 0, "unconfirmed": 0, "asked": 0, "skipped": 0, "model": "",
            "methods": {}, "seconds": 0.0, "rules": GRAPH_RULES, "giveups": [], "vote_split": 0}
    import time

    t0 = time.monotonic()
    by_page = {p["n"]: p for p in layout_pages}
    items = find_pages({n: texts.get(n, "") for n in by_page}, layout_pages)
    stat["found"] = len(items)
    for item in items:
        entry = by_page[item["page"]]
        if any(b["t"] == "graph" and b.get("item_label") == item["label"] for b in entry["blocks"]):
            continue
        ask = vlm_ok and stat["asked"] < budget          # 予算を使い切ったら VLM なし（自動の仕様）で数値化は続ける
        if vlm_ok and not ask:
            stat["skipped"] += 1
        stat["asked"] += votes if ask else 0
        why = ""
        try:
            got = await read_page(pdf_path, item, texts.get(item["page"], ""), vlm_ok=ask, job=job, votes=votes)
        except Exception as exc:  # noqa: BLE001 - グラフが読めなくても取り込みは続ける
            logger.warning("グラフの読み取りに失敗（p.%s）: %s", item["page"], exc)
            got, why = None, "graph_failed"
        if got is None:
            # 断念: 較正できない・数値化できない。枠の画像を残す（reader/giveup.py）。bbox が無い（見出しだけで見つけた）ときは枠が分からない
            stat["giveups"].append({"page": item["page"], "label": item["label"], "caption": item.get("caption", ""), "bbox": item.get("bbox"),
                                    "reason": why or "graph_uncalibrated"})
            continue
        stat["vote_split"] += int(any(w == "spec_vote_split" for w in got["warnings"]))
        fr = got["frame"]
        entry["blocks"].append({"t": "graph", "id": f"g{item['page']}_{len([b for b in entry['blocks'] if b['t'] == 'graph']) + 1}",
                                "item_label": item["label"], "bbox": [fr["x0"], fr["y0"], fr["x1"], fr["y1"]], "vlm_graph": got, "size": 0})
        stat["graphs"] += 1
        stat["pages"].append(item["page"])
        stat["curves"] += len(got["curves"])
        stat["points"] += sum(len(c["points"]) for c in got["curves"])
        stat["unconfirmed"] += int(got["unconfirmed"])
        stat["model"] = got["model"] or stat["model"]
        stat["methods"][got["method"]] = stat["methods"].get(got["method"], 0) + 1
    stat["seconds"] = round(time.monotonic() - t0, 1)
    return stat


# ---------------------------------------------------------------- 検索の断片・表

def markdown(curve: dict, x_axis: dict, y_axis: dict, n: int = PASSAGE_POINTS) -> str:
    xl = (x_axis.get("name") or "x") + (f" [{x_axis['unit']}]" if x_axis.get("unit") else "")
    yl = (y_axis.get("name") or "y") + (f" [{y_axis['unit']}]" if y_axis.get("unit") else "")
    lines = [f"| {xl} | {yl} | 確認 |", "|---|---|---|"]
    for i in thin(curve["points"], n):
        x, y = curve["points"][i]
        st = curve["status"][i] if i < len(curve["status"]) else "m"
        lines.append(f"| {x:.6g} | {y:.6g} | {'文字層で確認' if st == 'c' else ('補間・未確認' if st == 'g' else '測定')} |")
    return "\n".join(lines)


def passages(block: dict) -> list[dict]:
    """曲線ごとの断片 {text, locator}。点は間引き（全点は block の meta）。較正が悪い・低い点数・補間の点は未確認の印。"""
    g = block["vlm_graph"]
    out = []
    for i, c in enumerate(g["curves"]):
        flag = "・未確認の値あり" if g["unconfirmed"] or "g" in c["status"] or "calibration_residual_high" in g["warnings"] else ""
        head = f"{g['title']}\n" if g.get("title") else ""
        axes = f"横軸: {g['x_axis'].get('name', '')}（{g['x_axis']['scale']}）・縦軸: {g['y_axis'].get('name', '')}（{g['y_axis']['scale']}）"
        text = (f"{head}（p.{g['page']} のグラフ・曲線「{c['name']}」。{c['method']} で数値化・点を間引き{flag}）\n{axes}\n" + markdown(c, g["x_axis"], g["y_axis"])
                + (f"\n注記: {g['notes']}" if g.get("notes") and i == 0 else ""))
        out.append({"text": text, "locator": {"page": g["page"], "kind": "graph", "id": block["id"], "curve": i, "bbox": block["bbox"],
                                              "source": "vlm_graph", "basis": "model_inference"}})
    return out
