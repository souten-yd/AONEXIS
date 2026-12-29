"""抽出を断念した図表を画像で残す（2026-12-04 利用者「グラフ、表の抽出を断念した場合は画像で保存する事」）。

- 断念: どの方法も基準に届かない・VLM が使えない／使わない段／渡せない文書・グラフの較正や数値化に失敗、のとき。
  表は pdf_tables.refine_pages が block["giveup"]={"reason"} を付け、グラフは graph.refine_graphs が stat["giveups"] に集める。
- 残し方: その枠だけの切り抜きを WebP にして blob へ置く（docextract の図と同じ role=figure・fig_id の仕組み）。ページ全体の画像は保存しない
  （ページは原本から都度描く）。block["giveup"] = {reason, label（日本語の理由）, image（fig_id）, caption, context（周りの文）}。
  グラフは枠ごと block {"t": "graph", "giveup": …}（vlm_graph なし）を足す。枠が分からないときだけそのページの画像。
- 守り: 画像を保存してよいのは本文を保存してよい文書だけ（store_fulltext。呼び出し側 ingest._extract_layout が保証）。VLM へ渡す判定とは別
  （購入した規格でも本文を保存してよければ画像は残すが、VLM には渡さない）。
- 読み直して成功したら（blocks.reextract → adopt）、この画像は版 v0（method=image_only）として残り、表示と断片は抽出結果へ切り替わる。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger("control_deck.knowledge.reader.giveup")

REASONS = {
    "tier_fast": "取り込み品質が「速い」のため画像モデルで読み直していない",
    "vlm_not_permitted": "この資料は画像モデルに渡せない扱いのため、機械の抽出が崩れたまま",
    "vlm_unavailable": "画像モデルが使えず、機械の抽出が崩れたまま",
    "budget": "画像モデルへの問い合わせの上限に達した",
    "low_score": "どの方法でも読み取りの点数が基準に届かなかった",
    "graph_uncalibrated": "軸の目盛りを較正できず、グラフを数値にできなかった",
    "graph_failed": "グラフの数値化に失敗した",
}
CONTEXT_CHARS = 240


def label(reason: str) -> str:
    return REASONS.get(reason, reason)


def _context(page: dict, bbox: list[float] | None) -> str:
    """枠の直前・直後の本文（近い 2 つ）。検索の断片に入れて、画像だけでも探せるようにする。"""
    if not bbox:
        return ""
    texts = [b for b in page["blocks"] if b["t"] in ("text", "heading") and b.get("text")]
    above = [t for t in texts if t["bbox"][3] <= bbox[1] + 4]
    below = [t for t in texts if t["bbox"][1] >= bbox[3] - 4]
    near = []
    if above:
        near.append(max(above, key=lambda t: t["bbox"][3])["text"])
    if below:
        near.append(min(below, key=lambda t: t["bbox"][1])["text"])
    return " / ".join(x.strip().replace("\n", " ") for x in near)[:CONTEXT_CHARS * 2]


def _webp(pdf_path: Path, page: int, bbox: list[float] | None) -> bytes:
    import io

    from PIL import Image

    from app.knowledge import docextract, pdf_tables

    png = pdf_tables.render_region(pdf_path, page, bbox)
    return docextract.to_webp(Image.open(io.BytesIO(png)))


async def keep_images(pdf_path: Path, pages: list[dict], graph_giveups: list[dict], put_blob, store_fulltext: bool, *, stage_check=None) -> dict:
    """断念した枠の画像を保存し、block に印・理由・画像の id を付ける。put_blob(data) -> sha256（呼び出し側が shard を束ねる）。
    戻り {"images": {fig_id: sha256}, "tables": 件数, "graphs": 件数, "reasons": {理由: 件数}}。
    store_fulltext が偽なら何も保存しない（本文を保存できない文書は画像も置かない）。"""
    out = {"images": {}, "tables": 0, "graphs": 0, "reasons": {}}
    if not store_fulltext:
        return out
    by_n = {p["n"]: p for p in pages}

    async def save(fid: str, n: int, bbox) -> bool:
        if stage_check is not None:
            await asyncio.to_thread(stage_check)
        try:
            data = await asyncio.to_thread(_webp, pdf_path, n, bbox)
            out["images"][fid] = await asyncio.to_thread(put_blob, data)
            return True
        except Exception as exc:  # noqa: BLE001 - 画像にできなくても取り込みは続ける（印と理由は残す）
            logger.warning("断念した図表の画像を保存できません（p.%s）: %s", n, exc)
            return False

    for entry in pages:
        for b in entry["blocks"]:
            g = b.get("giveup")
            if b["t"] != "table" or not g or g.get("image") or b.get("vlm_only"):
                continue
            fid = f"gu_{b['id']}"
            g.update({"label": label(g["reason"]), "context": _context(entry, b["bbox"]), "page": entry["n"]})
            if await save(fid, entry["n"], b["bbox"]):
                g["image"] = fid
            out["tables"] += 1
            out["reasons"][g["reason"]] = out["reasons"].get(g["reason"], 0) + 1
    for k, item in enumerate(graph_giveups, 1):
        entry = by_n.get(item["page"])
        if entry is None:
            continue
        bbox = item.get("bbox")
        if not bbox:                      # 見出しだけで見つけたグラフ: 同じページの図（グラフ）の枠があればそれ
            figs = [b for b in entry["blocks"] if b["t"] == "figure" and b.get("kind") == "graph"]
            bbox = figs[0]["bbox"] if len(figs) == 1 else None
        fid = f"gu_g{item['page']}_{k}_{len(out['images'])}"
        block = {"t": "graph", "id": f"gg{item['page']}_{k}", "item_label": item.get("label", ""),
                 "bbox": bbox or [0, 0, entry["w"], entry["h"]], "size": 0,
                 "giveup": {"reason": item["reason"], "label": label(item["reason"]), "caption": item.get("caption", ""),
                            "context": _context(entry, bbox), "page": item["page"], **({"whole_page": True} if not bbox else {})}}
        if await save(fid, item["page"], bbox):
            block["giveup"]["image"] = fid
        entry["blocks"].append(block)
        out["graphs"] += 1
        out["reasons"][item["reason"]] = out["reasons"].get(item["reason"], 0) + 1
    return out


def passage(block: dict, page: int, title: str = "") -> dict:
    """断念した図表の検索の断片: 題名（キャプション）・周りの文・「画像のみ」の印。抽出の崩れた行は索引に入れない。"""
    g = block["giveup"]
    kind = "グラフ" if block["t"] == "graph" else "表"
    cap = title or g.get("caption") or ""
    lines = [cap] if cap else []
    lines.append(f"（p.{page} の{kind}・抽出を断念・画像のみ。理由: {g.get('label') or label(g['reason'])}）")
    if g.get("context"):
        lines.append(f"周りの文: {g['context']}")
    return {"text": "\n".join(lines),
            "locator": {"page": page, "kind": "table" if block["t"] != "graph" else "graph", "id": block["id"], "bbox": block["bbox"],
                        "source": "image_only", "basis": "image_only"}}
