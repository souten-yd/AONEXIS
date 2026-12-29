"""文書の構造（レイアウト・表・図）の保存と読み出し・軽量な原本の再構成。取り出しは docextract。

- 保存: レイアウトの JSON（asset role=layout）と図の WebP（role=layout_figure、meta.fig_id）を blob に置く。
  原本（role=original）はそのまま残す。ページの画像は保存せず、見比べるとき原本から都度描く（必要な大きさだけ）。
- 読み出し: 1 ページ分の再構成の HTML・元のページの WebP・表（JSON/CSV）。
"""
from __future__ import annotations

import functools
import json
import threading
from collections import OrderedDict
from contextlib import closing
import logging
from pathlib import Path

from app.knowledge import docextract, documents, store

logger = logging.getLogger("control_deck.knowledge.docview")
LAYOUT_ROLE = "layout"
FIGURE_ROLE = "layout_figure"


def compact(layout: dict) -> dict:
    """保存用に重複を省く（行の文字を持つ段落は、段落の文字を持たない。読むとき expand で戻す）。"""
    out = json.loads(json.dumps(layout))
    for page in out["pages"]:
        for b in page["blocks"]:
            if b.get("lines"):
                b.pop("text", None)
    return out


def expand(layout: dict) -> dict:
    for page in layout["pages"]:
        for b in page["blocks"]:
            if b.get("lines") and "text" not in b:
                b["text"] = " ".join(line[4] for line in b["lines"])
    return layout


def save_layout(shard: str, doc_id: int, result: docextract.Result, figure_shas: dict[str, str] | None = None,
                *, receipt: store.AssetIncarnation | None = None) -> dict:
    """レイアウトと図を保存する。前の版があれば置き換える（blob は共有されうるので消さない）。
    figure_shas: 塊ごとに先に blob へ置いた図（id -> sha256。メモリに図を溜めない大きな文書用）。"""
    if receipt is not None and (receipt.shard, receipt.doc_id) != (shard, doc_id):
        raise store.KnowledgeError("配置の保存先が文書と一致しません")
    if receipt is not None:
        with store.asset_publication(receipt):
            pass
    figs = {fid: store.put_blob(shard, data, "image/webp", role="figure") for fid, data in result.figures.items()}
    figs.update(figure_shas or {})
    body = json.dumps(compact(result.layout), ensure_ascii=False, separators=(",", ":")).encode()
    sha = store.put_blob(shard, body, "application/json", role="extraction")
    scope = store.asset_publication(receipt) if receipt is not None else closing(store.connect(shard))
    with scope as conn:
        conn.execute("DELETE FROM document_assets WHERE doc_id=? AND role IN (?,?)", (doc_id, LAYOUT_ROLE, FIGURE_ROLE))
        conn.execute("INSERT INTO document_assets(doc_id, sha256, role, ord, meta) VALUES(?,?,?,?,?)",
                     (doc_id, sha, LAYOUT_ROLE, 0, json.dumps({"engine": result.layout.get("engine"),
                                                              "version": result.layout.get("version")})))
        conn.executemany("INSERT INTO document_assets(doc_id, sha256, role, ord, meta) VALUES(?,?,?,?,?)",
                         [(doc_id, s, FIGURE_ROLE, i, json.dumps({"fig_id": fid})) for i, (fid, s) in enumerate(figs.items())])
        if receipt is None:
            conn.commit()
    return {"layout_sha": sha, "figures": len(figs), "layout_bytes": len(body),
            "figure_bytes": result.stats.get("figure_bytes", sum(len(v) for v in result.figures.values()))}


def write_layout(ref: str, layout: dict) -> str:
    """レイアウトだけを書き換える（図の WebP の行は触らない。図表 1 つ単位の読み直し・採用・戻しから）。"""
    shard, doc_id = documents.parse_ref(ref)
    body = json.dumps(compact(layout), ensure_ascii=False, separators=(",", ":")).encode()
    sha = store.put_blob(shard, body, "application/json", role="extraction")
    conn = store.connect(shard)
    try:
        conn.execute("UPDATE document_assets SET sha256=? WHERE doc_id=? AND role=?", (sha, doc_id, LAYOUT_ROLE))
        conn.commit()
    finally:
        conn.close()
    return sha


def window(items: list[dict], *, offset: int = 0, limit: int | None = None, page_from: int | None = None, page_to: int | None = None) -> tuple[list[dict], int]:
    """一覧のページ送り（と章などのページ範囲）。戻りは (その範囲の項目, 範囲に入る全件数)。limit なしは全部（既存の呼び出し）。"""
    if page_from is not None or page_to is not None:
        lo, hi = page_from if page_from is not None else 0, page_to if page_to is not None else 10**9
        items = [i for i in items if lo <= i["page"] <= hi]
    total = len(items)
    start = max(0, offset)
    return (items[start:] if limit is None else items[start:start + max(0, limit)]), total


def _graph_item(n: int, b: dict, figs: dict[str, str]) -> dict:
    from app.knowledge.reader import graph as reader_graph

    g = b.get("vlm_graph")
    if not g:
        return {"id": b["id"], "page": n, "bbox": b["bbox"], "title": (b["giveup"].get("caption") or ""), "giveup": _giveup(b, figs),
                "curves": [], "warnings": ["giveup"]}
    return {"id": b["id"], "page": n, "bbox": b["bbox"], "title": g.get("title"), "method": g.get("method"), "score": g.get("score"),
            "unconfirmed": g.get("unconfirmed"), "warnings": g.get("warnings"), "x_axis": g["x_axis"], "y_axis": g["y_axis"],
            "methods": g.get("methods"), "reason": g.get("reason"), "calibration": g.get("calibration"),
            "curves": [{"name": c["name"], "points": len(c["points"]), "markdown": reader_graph.markdown(c, g["x_axis"], g["y_axis"]),
                        "unconfirmed_points": c["status"].count("g")} for c in g["curves"]]}


def graphs_window(ref: str, *, offset: int = 0, limit: int | None = None, page_from: int | None = None,
                  page_to: int | None = None) -> tuple[list[dict], int]:
    """グラフ（較正つきで数値化したもの）の (その範囲の項目, 範囲に入る全件数)。元の図の画像は figures() の同じページの図。

    曲線の表（Markdown）は返す分だけ作る（1 ページ分の要求で、本 1 冊分の表を作らない）。"""
    got = load_layout(ref, shared=True)
    if got is None:
        return [], 0
    found = [{"page": p["n"], "b": b} for p in got[0]["pages"] for b in p["blocks"]
             if b["t"] == "graph" and (b.get("vlm_graph") or _giveup(b, got[1]))]
    picked, total = window(found, offset=offset, limit=limit, page_from=page_from, page_to=page_to)
    return [_graph_item(x["page"], x["b"], got[1]) for x in picked], total


def graphs(ref: str) -> list[dict]:
    return graphs_window(ref)[0]


def _assets(ref: str) -> list[dict]:
    return documents.document_assets(ref)


_LAYOUT_CACHE: "OrderedDict[str, dict]" = OrderedDict()   # レイアウトの blob の sha256 -> 展開済みのレイアウト（読み取り専用）
_LAYOUT_CACHE_MAX = 4
_cache_lock = threading.Lock()
_parse_lock = threading.Lock()     # 同じ本を開いた直後の並んだ要求（構造・図・表の件数）が、同じ JSON を何度も解釈しないように


def _read_layout(sha: str) -> dict:
    return expand(json.loads(store.blob_path(sha).read_text("utf-8")))


def _cached_layout(sha: str) -> dict | None:
    with _cache_lock:
        layout = _LAYOUT_CACHE.get(sha)
        if layout is not None:
            _LAYOUT_CACHE.move_to_end(sha)
        return layout


def _shared_layout(sha: str) -> dict:
    layout = _cached_layout(sha)
    if layout is not None:
        return layout
    with _parse_lock:                  # 待った側は、先に読んだ側の写しを使う
        layout = _cached_layout(sha)
        if layout is None:
            layout = _read_layout(sha)
            with _cache_lock:
                _LAYOUT_CACHE[sha] = layout
                while len(_LAYOUT_CACHE) > _LAYOUT_CACHE_MAX:
                    _LAYOUT_CACHE.popitem(last=False)
    return layout


def load_layout(ref: str, *, shared: bool = False) -> tuple[dict, dict[str, str]] | None:
    """(レイアウト, 図の id -> blob の sha256)。まだ取り出していない文書は None。

    shared=True は読むだけの呼び出し（一覧・ページの組み直し・要約）用: 1,000 ページ級の本でページ送りのたびに全体を
    読み直さないよう、展開済みのレイアウトを小さな LRU（数冊分）で持つ。鍵はレイアウトの blob の sha256 なので、
    読み直して blob が変われば自然に別の鍵になる（更新時刻の比較は要らない）。**共有の写しは書き換えない**こと
    （書き換える reader/blocks.py は既定の shared=False＝毎回読み直した自分の写し）。"""
    assets = _assets(ref)
    lay = next((a for a in assets if a["role"] == LAYOUT_ROLE), None)
    if lay is None:
        return None
    key = lay["sha256"]
    layout = _shared_layout(key) if shared else _read_layout(key)
    figs = {a["meta"].get("fig_id"): a["sha256"] for a in assets if a["role"] == FIGURE_ROLE}
    return layout, figs


def summary(ref: str) -> dict | None:
    got = load_layout(ref, shared=True)
    if got is None:
        return None
    layout, figs = got
    pages = [{"n": p["n"], "w": p["w"], "h": p["h"], "method": p["method"],
              "tables": sum(1 for b in p["blocks"] if b["t"] == "table"),
              "figures": sum(1 for b in p["blocks"] if b["t"] == "figure")} for p in layout["pages"]]
    return {"engine": layout.get("engine"), "page_count": layout.get("page_count"), "pages": pages}


def page_html(ref: str, page: int, mode: str = "layout") -> str:
    got = load_layout(ref, shared=True)
    if got is None:
        raise store.KnowledgeError("構造の取り出しがありません")
    layout, figs = got
    return docextract.rebuild_html(
        layout, page, mode=mode, fig_url=lambda fid: f"/api/v1/knowledge/assets/{figs[fid]}" if fid in figs else None)


def _giveup(b: dict, figs: dict[str, str]) -> dict | None:
    g = b.get("giveup")
    if not g or b.get("vlm") or b.get("vlm_graph"):
        return None            # 読み直して抽出できた図表は断念の扱いを外す（画像は版 v0 に残る）
    return {"reason": g.get("reason"), "label": g.get("label", ""), "context": g.get("context", ""),
            "url": f"/api/v1/knowledge/assets/{figs[g['image']]}" if g.get("image") in figs else None}


def tables(ref: str) -> list[dict]:
    got = load_layout(ref, shared=True)
    if got is None:
        return []
    out = []
    for p in got[0]["pages"]:
        for b in p["blocks"]:
            if b["t"] == "table":
                item = {"id": b["id"], "page": p["n"], "bbox": b["bbox"], "rows": b["rows"]}
                if b.get("vlm"):
                    item["alt"] = {"rows": b["vlm"]["rows"], "source": b["vlm"].get("source", "vlm"), "unconfirmed": len(b["vlm"].get("unconfirmed") or [])}
                if b.get("methods"):
                    item["methods"] = b["methods"]
                if b.get("classification"):
                    item["classification"] = b["classification"]
                item["not_table"] = bool(b.get("not_table"))
                if b.get("compare"):
                    item["compare"] = {k: b["compare"].get(k) for k in ("status", "agreement", "mismatch_count")}
                gu = _giveup(b, got[1])
                if gu:
                    item["giveup"] = gu
                out.append(item)
    return out


def figures(ref: str) -> list[dict]:
    got = load_layout(ref, shared=True)
    if got is None:
        return []
    layout, figs = got
    return [{"id": b["id"], "page": p["n"], "kind": b["kind"], "caption": b.get("caption", ""),
             "axis_text": b.get("axis_text", ""), "bbox": b["bbox"],
             "url": f"/api/v1/knowledge/assets/{figs[b['id']]}" if b["id"] in figs else None}
            for p in layout["pages"] for b in p["blocks"] if b["t"] == "figure"]


def original_pdf(ref: str) -> Path:
    asset = next((a for a in _assets(ref) if a["role"] == "original" and a.get("mime") == "application/pdf"), None)
    if asset is None:
        raise store.KnowledgeError("原本がありません")
    return store.blob_path(asset["sha256"])


@functools.lru_cache(maxsize=48)
def _page_webp(path: str, page: int) -> bytes:
    return docextract.render_page_image(Path(path), page)


def original_page_webp(ref: str, page: int) -> bytes:
    """元の PDF の 1 ページ（見比べ用の大きさの WebP）。保存せず都度描く。"""
    return _page_webp(str(original_pdf(ref)), page)


def build(ref: str, *, max_pages: int | None = None) -> dict:
    """保存済みの原本から構造を取り出して保存する（既存の文書への後付け・作り直し）。"""
    shard, doc_id = documents.parse_ref(ref)
    result = docextract.extract(original_pdf(ref), max_pages=max_pages)
    info = save_layout(shard, doc_id, result)
    return {**info, **result.stats}
