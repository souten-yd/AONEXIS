"""Noesis にだけある資料（講座・参照コード・ベンチマーク）の一覧（2026-12-13）。資料の画面（library.browse）が、手元の文書と同じ一覧に並べるために使う。

- 手元に文書は無い。Noesis の技術・ソフトウェアの分野（index_only）にある。**既存の口（GET /changes?shard=<分野>。ControlDeck の写し noesis_replica と同じ読み方）を hub_link.call で読む**だけ
  （新しい通信の道を作らない）。読むのは題・識別子・出どころ・日付・AI の使い方だけ。本文は読まない（開くときは検索の結果と同じ Noesis の小さなシート）。
- 種類は ident の接頭辞で 1 つに決まる（material_kinds.kind_of_ident）。同じ文書が 2 つの種類に出ない。
- 画面（human）へは公開の区分だけ。ai_use=local_only（非営利の公開講座など）は「家の中だけ」の印つきで出す（noesis_tools.doc_visible）。
- 重い読みなので、分野ごとに 10 分覚える。つないでいない・遅い・失敗のときは空（手元の資料の一覧は止めない）。
"""
from __future__ import annotations

import logging
import threading
import time

from app.knowledge import material_kinds, noesis_tools
from app.news import hub_link

logger = logging.getLogger("control_deck.knowledge.noesis_catalog")

TTL = 600.0
PAGE = 500
MAX_PAGES = 20
_lock = threading.Lock()
_cache: dict[str, tuple[float, list[dict]]] = {}


def _shards() -> tuple[str, ...]:
    return tuple(dict.fromkeys(s for k in material_kinds.MATERIALS for s in k.shards))


def _read_shard(shard: str) -> list[dict]:
    rows: dict[int, dict] = {}      # 変更の記録は同じ文書の更新・削除が続くので、id ごとに最後の状態だけ残す
    cursor = 0
    for _ in range(MAX_PAGES):
        page = hub_link.call("GET", "/changes", params={"shard": shard, "cursor": cursor, "limit": PAGE}, timeout=15.0)
        for ch in page.get("changes") or []:
            if ch.get("op") == "delete":
                rows.pop(int(ch.get("id") or 0), None)
                continue
            d = ch.get("data") if ch.get("op") == "upsert" else None
            if not isinstance(d, dict) or not noesis_tools.doc_visible(d, "human"):
                continue
            kind = material_kinds.kind_of_ident(d.get("ident"))
            if not kind:
                continue
            published = str(d.get("published_at") or "")[:10]
            rows[int(d["id"])] = ({"ref": f"k:{shard}/{int(d['id'])}", "origin": "noesis", "category": kind, "title": str(d.get("title") or "")[:300], "title_ja": "",
                         "number": "", "ident": str(d.get("ident") or ""), "source": str(d.get("source") or ""), "collection": shard,
                         "date": published, "year": int(published[:4]) if published[:4].isdigit() else None, "created": 0,
                         "sensitivity": "public", "ai_use": str(d.get("ai_use") or "allowed"), "has_original": False, "has_summary": False, "summary_line": "",
                         "local_only": str(d.get("ai_use") or "allowed") == "local_only"})
        if not page.get("has_more"):
            break
        cursor = page.get("cursor") or cursor
    return list(rows.values())


def rows() -> list[dict]:
    """Noesis の講座・参照コード・ベンチマークの全部の軽い行。つながっていない・失敗は空。"""
    from app.knowledge import federated

    if not federated.enabled():
        return []
    out: list[dict] = []
    for shard in _shards():
        with _lock:
            hit = _cache.get(shard)
        if hit and time.monotonic() - hit[0] < TTL:
            out += hit[1]
            continue
        try:
            got = _read_shard(shard)
        except Exception as exc:  # noqa: BLE001 - Noesis が答えなくても手元の一覧は返す
            logger.info("Noesis の資料の一覧を読めませんでした（%s）: %s", shard, type(exc).__name__)
            if hit:
                out += hit[1]
            continue
        with _lock:
            _cache[shard] = (time.monotonic(), got)
        out += got
    return out


def forget() -> None:
    with _lock:
        _cache.clear()
