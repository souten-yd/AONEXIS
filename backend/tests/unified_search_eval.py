"""串刺し検索の評価（2026-12-02）。今の各入口と新しいエンジンを、同じ問い・同じ正解で比べる（Recall@10・MRR・p50/p95）。

使い方（本番の実データを読むだけ。書かない）:
  PYTHONPATH=<worktree>/backend CONTROL_DECK_CONFIG=<本番 config> <本番の venv>/bin/python backend/tests/unified_search_eval.py 問い.json 出力.json [system ...]

問い（JSON）: [{id, q, kind, type, fields, claims, relevant:[{num|news_title_like+source_like|noesis_title}]}]。正解は実行のとき本番の DB から引く（番号・記事の題・Noesis の題）。
Recall@10 = 上位 10 件に入った正解 /（正解の数と 10 の小さい方）。MRR = 最初の正解の順位の逆数。時間は 1 問ずつ測る（埋め込み・結果の覚えは使わない）。
入口: browse（GET /knowledge/documents broad）・news_semantic（GET /news/semantic）・noesis（noesis_search）・mcp（今の knowledge_search）
・u_base（新エンジン: 欄の索引・訳・並べ直しなし）・u_idx（＋欄の索引）・u_trans（＋訳）・u_full（＋並べ直し）。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import statistics
import sys
import time
import unicodedata

from app.knowledge import documents, library, store, unified_search as U


def tkey(title: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", title or "").lower() if ch.isalnum())


def nkey(number: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", number or "").upper() if ch.isalnum())


def resolve_truth(question: dict) -> set[str]:
    keys: set[str] = set()
    conn = None
    for spec in question["relevant"]:
        if "num" in spec:
            keys.add("N:" + nkey(spec["num"]))
        elif "noesis_title" in spec:
            keys.add("T:" + tkey(spec["noesis_title"]))
        else:
            from app.news import db as news_db

            conn = conn or sqlite3.connect(f"file:{news_db.path()}?mode=ro", uri=True)
            sql, args = "SELECT title FROM news_items WHERE 1=1", []
            for like in spec.get("news_title_like", []):
                sql += " AND title LIKE ?"
                args.append(like)
            if spec.get("source_like"):
                sql += " AND source = ?"
                args.append(spec["source_like"])
            for (title,) in conn.execute(sql + " ORDER BY published_at DESC LIMIT 300", args):
                keys.add("T:" + tkey(title))
    return keys


def item_keys(item: dict) -> set[str]:
    out = set()
    if item.get("number"):
        out.add("N:" + nkey(item["number"]))
    for t in (item.get("title"), item.get("title_ja")):
        if t:
            out.add("T:" + tkey(t))
    return out


def score(order: list[dict], truth: set[str]) -> tuple[float, float, int]:
    seen: set[str] = set()
    found = 0
    first = 0
    for rank, item in enumerate(order[:10], 1):
        hit = item_keys(item) & truth
        new = hit - seen
        if new:
            found += len(new) if len(truth) <= 10 else 1
            seen |= hit
            first = first or rank
    denom = min(len(truth), 10) or 1
    return min(1.0, found / denom), (1.0 / first if first else 0.0), first


# ---- 入口（今のもの） ----

def _row_item(ref: str, title: str) -> dict:
    row = U.rows_by_ref().get(ref) or {}
    return {"ref": ref, "title": row.get("title") or title, "title_ja": row.get("title_ja") or "", "number": row.get("number") or ""}


async def sys_browse(q: str, **_) -> list[dict]:
    from app.knowledge import context

    vector, model = await context.query_vector(q)
    out = await asyncio.to_thread(library.browse, category="all", q=q, match="broad", per_page=10, query_vector=vector, model=model)
    return [{"ref": i["ref"], "title": i["title"], "title_ja": i.get("title_ja", ""), "number": i.get("number", "")} for i in out["items"]]


async def sys_news_semantic(q: str, **_) -> list[dict]:
    from app.news import rag

    return [{"ref": h["url"], "title": h["title"]} for h in await rag.search(q, 10)]


async def sys_noesis(q: str, **_) -> list[dict]:
    from app.knowledge import noesis_tools

    reply = await asyncio.to_thread(noesis_tools.search, q, limit=10, raw=True)
    return [{"ref": r["ref"], "title": r["title"]} for r in reply.get("rows", [])]


async def sys_mcp(q: str, **_) -> list[dict]:
    from app.knowledge import context

    built, ranked = await context.search_and_build(q, consumer="cloud", budget_chars=30_000)
    out = [_row_item(d["ref"], d["title"]) for d in ranked]
    return out


async def gateway_translate(q: str) -> str:
    """評価用の訳: サーバーの外から手元の LLM を呼ぶと GPU の割り当てで断られるため、ゲートウェイの HTTP（鍵は表示しない）。思考なし・0.1 秒前後。"""
    import urllib.request

    from app.models_mgmt.gateway import get_api_key

    body = json.dumps({"model": "auto", "messages": [{"role": "system", "content": U.TRANSLATE_SYSTEM}, {"role": "user", "content": q}],
                       "max_tokens": 64, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}}).encode()

    def call() -> str:
        req = urllib.request.Request("http://127.0.0.1:8765/api/v1/llm/v1/chat/completions", data=body,
                                     headers={"Authorization": "Bearer " + get_api_key(), "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=30))["choices"][0]["message"].get("content") or ""

    return await asyncio.to_thread(call)


def _unified(**flags):
    async def run(q: str, *, question: dict | None = None, **_):
        question = question or {}
        p = U.Params(q=q, per_page=10, consumer="human", fields=tuple(question.get("fields") or ()), claims=question.get("claims", "all"), **flags)
        out = await U.search(p, use_cache=False)
        run.last = out
        return [{"ref": i["ref"], "title": i["title"], "title_ja": i["title_ja"], "number": i["detail"].get("number", "")} for i in out["items"]]
    run.last = {}
    return run


SYSTEMS = {
    "browse": sys_browse, "news_semantic": sys_news_semantic, "noesis": sys_noesis, "mcp": sys_mcp,
    "u_base": _unified(index=False, translate=False, rerank=False),
    "u_idx": _unified(index=True, translate=False, rerank=False),
    "u_trans": _unified(index=True, translate=True, rerank=False),
    "u_full": _unified(index=True, translate=True, rerank=True),
    "u_full_rec": _unified(index=True, translate=True, rerank=True, recency=True),
    "u_full_int": _unified(index=True, translate=True, rerank=True, intent_weights=True),
    "u_full_both": _unified(index=True, translate=True, rerank=True, recency=True, intent_weights=True),
}


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(p * (len(s) - 1))))], 1)


async def main(questions_path: str, out_path: str, names: list[str]) -> None:
    import os
    import pathlib

    from app.knowledge import search_index

    search_index.index_path = pathlib.Path(os.environ.get("USEARCH_EVAL_INDEX", "/tmp/usearch-eval-index.sqlite3"))   # 本番の data へ書かない
    questions = json.load(open(questions_path, encoding="utf-8"))
    U.translator = gateway_translate
    U.EMBED_WAIT_S = float(os.environ.get("USEARCH_EMBED_WAIT", U.EMBED_WAIT_S))      # 正確さの測定では待つ（時間の測定では既定のまま）
    U.cache_path = None
    truth = {q["id"]: resolve_truth(q) for q in questions}
    missing = [i for i, t in truth.items() if not t]
    print("正解が引けない問い:", missing)
    U.rows_by_ref()
    if any(n.endswith(("_int", "_both")) for n in names):
        from app.knowledge import context, search_weights

        _, m = await context.query_vector("warmup")
        print("性格の見本の埋め込み:", await search_weights.prepare(m))
    results: dict = {}
    for name in names:
        fn = SYSTEMS[name]
        await fn("warmup query", question={})          # 索引・行列・接続の用意（初回の読み込みを測らない）
        per = []
        for q in questions:
            U._embed_cache.clear()          # 時間は毎回、埋め込み・訳を引き直す（覚えを使わない）
            U._translations.clear()
            t = time.monotonic()
            try:
                order = await fn(q["q"], question=q)
                err = ""
            except Exception as exc:  # noqa: BLE001 - 失敗は 0 点で数える
                order, err = [], f"{type(exc).__name__}: {exc}"[:120]
            ms = round((time.monotonic() - t) * 1000, 1)
            rec, mrr, first = score(order, truth[q["id"]]) if truth[q["id"]] else (0.0, 0.0, 0)
            per.append({"id": q["id"], "kind": q["kind"], "type": q["type"], "recall": rec, "mrr": mrr, "first": first, "ms": ms, "err": err,
                        "timing": getattr(fn, "last", {}).get("timing_ms") if hasattr(fn, "last") else None,
                        "notes": getattr(fn, "last", {}).get("notes") if hasattr(fn, "last") else None,
                        "top": [i["title"][:40] for i in order[:3]]})
            print(name, q["id"], f"R={rec:.2f} first={first} {ms}ms {err}", flush=True)
        results[name] = per
        json.dump(results, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def summarize(results: dict, groups: dict[str, callable] | None = None) -> list[dict]:
    rows = []
    for name, per in results.items():
        ms = [p["ms"] for p in per]
        rows.append({"system": name, "recall": round(statistics.mean(p["recall"] for p in per), 3), "mrr": round(statistics.mean(p["mrr"] for p in per), 3),
                     "p50": pct(ms, 0.5), "p95": pct(ms, 0.95), "errors": sum(1 for p in per if p["err"])})
    return rows


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 2:
        raise SystemExit(__doc__)
    asyncio.run(main(args[0], args[1], args[2:] or list(SYSTEMS)))
