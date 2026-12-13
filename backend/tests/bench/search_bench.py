"""検索の評価の物差し（ベンチ）。ControlDeck と Noesis のすべての検索の入口を、同じ問いの集まり・同じ指標で測る。

使い方（`./deck.sh bench search` が下のコマンドを組み立てる）:
  ./deck.sh bench search [--entry find,noesis_search …] [--type patent,news …] [--limit N] [--save 名前] [--compare 名前] [--list]

守ること:
- 本番の実データを読むだけで測る。本番の DB へは書かない（実行の前後で DB ファイルの大きさ・更新時刻を比べ、変わっていれば結果に出す）。
- 手元の LLM はゲートウェイの HTTP（鍵は表示も保存もしない）。クラウドの LLM は使わない。
- 問いは公開の資料だけ（search_questions.json）。守る資料の文は入れない。
- 検索のエンジン本体には触らない。入口の関数を呼び、時間の内訳は関数を包んで測る（`parts`）。

指標（入口ごと・種類ごと・問いの型ごと）:
  Recall@5/10・MRR・nDCG@10（正解は「文書の単位」。ニュースの題の揺れは 1 つの正解の別名として数える）
  重複率（上位 10 のうち同じ文書・同じ題の 2 件目以降の割合）・種類の偏り（上位 10 の種類の割合と、問いの種類と違う割合）
  p50 / p95（全体の時間と内訳 embed・local・federated・noesis・rerank・web）
DeepResearch（type=web）: 答えの要点の網羅率・引用の正しさ・作り話の数（LLM の判定は手元のモデル。判定の指示文は JUDGE_PROMPTS で、結果にも保存する）。
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import math
import os
import re
import sqlite3
import statistics
import tempfile
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

QUESTIONS = Path(__file__).with_name("search_questions.json")
OUT_DIR = Path(os.environ.get("BENCH_OUT", "~/ControlDeck-評価/bench")).expanduser()
GATEWAY = os.environ.get("BENCH_GATEWAY", "http://127.0.0.1:8765/api/v1/llm/v1")
K = 10

# 問いの種類 → 上位に出てよい結果の種類（種類の偏りの「違う割合」の物差し）。cross は複数なので見ない
EXPECTED_KINDS = {"patent": {"patent"}, "standard": {"standard"}, "news": {"news", "noesis-article"},
                  "thing": {"noesis-thing"}, "event": {"noesis-event"}}

JUDGE_PROMPTS = {
    "key_point": ("あなたは採点者です。【報告】が【要点】を述べているかだけを判定します。言い換え・別の言語・別の言い回しでも、"
                  "意味が合っていれば述べているとみなします。報告に無い・食い違うなら述べていないとみなします。"
                  "JSON だけを返します: {\"stated\": true か false}"),
    "citation": ("あなたは根拠検証の採点者です。【主張】が【出典の本文】とどう関係するかを次の 7 つから 1 つ選びます。"
                 "Supported=出典に書いてある（言い換え・日英の違い・単位表記の違いを含む）／Partially=一部だけ・条件や数値の一部が違う／"
                 "Contradicted=出典と食い違う（数値・向き・条件）／Derived=出典の数値から計算や物理式で導ける（導出が正しいときだけ）／"
                 "Inferred=複数の資料や常識からの推論で、出典には直接ない／NotFound=出典に無い・出典が関係しない／"
                 "Unverifiable=出典の本文が空・短すぎて判定できない。出典に無いことを主張が足しているなら NotFound か Partially。"
                 "JSON だけを返します: {\"verdict\": \"Supported\"|\"Partially\"|\"Contradicted\"|\"Derived\"|\"Inferred\"|\"NotFound\"|\"Unverifiable\"}"),
    "condition": ("あなたは採点者です。【主張】に数値があるとき、出典がその数値に付けている測定条件（周波数・厚み・温度・方法・規格など）を、"
                  "主張が保っているかを判定します。主張に数値が無い、または出典がその数値に条件を付けていないなら na。"
                  "保っている=kept、条件を落とした・変えた=lost。JSON だけを返します: {\"condition\": \"kept\"|\"lost\"|\"na\"}"),
    "calc": ("あなたは採点者です。【主張】は出典の数値から計算・物理式で導いたものです。計算（単位の変換・倍率・dB と電力の換算・面積など）を"
             "自分でやり直し、主張の値が正しいか判定します。JSON だけを返します: {\"calc_ok\": true か false}"),
    "contradiction": ("あなたは採点者です。【報告】の中で、同じ量・同じ対象について数値や結論が食い違っている箇所の数を数えます"
                      "（別の条件の値の違いは数えない）。JSON だけを返します: {\"contradictions\": 整数}"),
}


# ---------------------------------------------------------------- 正規化・正解

def tkey(title: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", title or "").lower() if ch.isalnum())


def nkey(number: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", number or "").upper() if ch.isalnum())


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["questions"] if isinstance(data, dict) else data


def resolve_units(question: dict, news_conn: sqlite3.Connection | None = None) -> list[set[str]]:
    """正解の単位（文書 1 件 = 1 単位）ごとの鍵の集合。番号は N:、題は T:。ニュースは本番の DB から題を引く（読むだけ）。"""
    units: list[set[str]] = []
    for spec in question.get("relevant", []):
        if "num" in spec:
            units.append({"N:" + nkey(spec["num"])})
        elif "noesis_title" in spec:
            units.append({"T:" + tkey(spec["noesis_title"])})
        elif news_conn is not None:
            sql, args = "SELECT title FROM news_items WHERE 1=1", []
            for like in spec.get("news_title_like", []):
                sql += " AND title LIKE ?"
                args.append(like)
            if spec.get("source_like"):
                sql += " AND source = ?"
                args.append(spec["source_like"])
            keys = {"T:" + tkey(t) for (t,) in news_conn.execute(sql + " ORDER BY published_at DESC LIMIT 300", args)}
            if keys:
                units.append(keys)
    return units


def item_matches(item: dict, keys: set[str]) -> bool:
    titles = {"T:" + tkey(item.get("title", "")), "T:" + tkey(item.get("title_ja", ""))}
    hay = nkey(" ".join([item.get("number", ""), item.get("title", "")]))
    for key in keys:
        if key.startswith("N:"):
            if key[2:] and key[2:] in hay:
                return True
        elif key in titles:
            return True
    return False


# ---------------------------------------------------------------- 指標（純粋な関数。試験で確かめる）

def score_items(items: list[dict], units: list[set[str]]) -> dict:
    """items は上位から。units は正解の単位。1 つの単位は最初に当たった順位だけ数える。"""
    top = items[:K]
    found: dict[int, int] = {}
    for rank, item in enumerate(top, 1):
        for i, keys in enumerate(units):
            if i not in found and item_matches(item, keys):
                found[i] = rank
                break
    n = len(units)

    def recall(k: int) -> float:
        return sum(1 for r in found.values() if r <= k) / min(n, k) if n else 0.0

    dcg = sum(1.0 / math.log2(r + 1) for r in found.values())
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(n, K) + 1))
    first = min(found.values()) if found else 0
    # 重複: 同じ番号・同じ題の 2 件目以降
    seen: set[str] = set()
    dup = 0
    for item in top:
        key = ("N:" + nkey(item["number"])) if item.get("number") else "T:" + tkey(item.get("title", ""))
        if key in seen:
            dup += 1
        seen.add(key)
    return {"recall5": round(recall(5), 4), "recall10": round(recall(10), 4), "mrr": round(1.0 / first if first else 0.0, 4),
            "ndcg10": round(dcg / ideal if ideal else 0.0, 4), "first": first, "dup_rate": round(dup / len(top), 4) if top else 0.0,
            "units": n, "found": len(found)}


def kind_stats(items: list[dict], question_type: str) -> dict:
    top = items[:K]
    counts: dict[str, int] = {}
    for item in top:
        counts[item.get("kind", "?")] = counts.get(item.get("kind", "?"), 0) + 1
    expected = EXPECTED_KINDS.get(question_type)
    off = sum(c for k, c in counts.items() if k not in expected) / len(top) if expected and top else None
    return {"kinds": counts, "off_type": None if off is None else round(off, 4), "n": len(top)}


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round(p * (len(s) - 1))))], 1)


def mean(values: list[float]) -> float:
    return round(statistics.mean(values), 4) if values else 0.0


def aggregate(per: list[dict]) -> dict:
    """問いごとの結果 → 平均と時間。失敗（err あり）は 0 点で数える。resolved=False の問い（正解が引けない）は除く。"""
    rows = [p for p in per if p.get("resolved", True)]
    ms = [p["ms"] for p in rows]
    out = {"n": len(rows), "errors": sum(1 for p in rows if p.get("err")), "unresolved": len(per) - len(rows)}
    for k in ("recall5", "recall10", "mrr", "ndcg10", "dup_rate"):
        out[k] = mean([p[k] for p in rows])
    offs = [p["off_type"] for p in rows if p.get("off_type") is not None]
    out["off_type"] = mean(offs) if offs else None
    out["p50"], out["p95"] = percentile(ms, 0.5), percentile(ms, 0.95)
    parts: dict[str, list[float]] = {}
    for p in rows:
        for name, value in (p.get("parts") or {}).items():
            parts.setdefault(name, []).append(value)
    out["parts"] = {name: {"p50": percentile(v, 0.5), "p95": percentile(v, 0.95), "n": len(v)} for name, v in parts.items()}
    kinds: dict[str, int] = {}
    for p in rows:
        for name, c in (p.get("kinds") or {}).items():
            kinds[name] = kinds.get(name, 0) + c
    total = sum(kinds.values()) or 1
    out["kind_share"] = {name: round(c / total, 3) for name, c in sorted(kinds.items(), key=lambda kv: -kv[1])}
    return out


def group_by(per: list[dict], field: str) -> dict:
    groups: dict[str, list[dict]] = {}
    for p in per:
        groups.setdefault(p.get(field) or "?", []).append(p)
    return {name: aggregate(rows) for name, rows in sorted(groups.items())}


# ---------------------------------------------------------------- 時間の内訳（入口の中の段を包んで測る）

_parts: contextvars.ContextVar[dict | None] = contextvars.ContextVar("bench_parts", default=None)


def _wrap(module, name: str, label: str) -> None:
    fn = getattr(module, name, None)
    if fn is None or getattr(fn, "_bench", False):
        return

    def record(started: float) -> None:
        acc = _parts.get()
        if acc is not None:
            acc[label] = round(acc.get(label, 0.0) + (time.monotonic() - started) * 1000, 1)

    if asyncio.iscoroutinefunction(fn):
        async def timed_async(*a, **kw):
            started = time.monotonic()
            try:
                return await fn(*a, **kw)
            finally:
                record(started)
        timed_async._bench = True      # type: ignore[attr-defined]
        setattr(module, name, timed_async)
    else:
        def timed(*a, **kw):
            started = time.monotonic()
            try:
                return fn(*a, **kw)
            finally:
                record(started)
        timed._bench = True            # type: ignore[attr-defined]
        setattr(module, name, timed)


def install_timers() -> None:
    from app.knowledge import context, documents, federated, library, noesis_tools, sources
    from app.workflows import research_tools

    for module, name, label in ((context, "query_vector", "embed"), (documents, "search_documents", "local"),
                                (federated, "fetch_noesis", "federated"), (noesis_tools, "search", "noesis"),
                                (library, "browse", "browse"), (research_tools, "rerank_scores", "rerank"),
                                (sources, "search_hits", "web")):
        _wrap(module, name, label)


# ---------------------------------------------------------------- 結果の種類（出どころの分類）

class Catalog:
    """collection → 種類、ref → 番号の表。読むだけ。"""

    def __init__(self) -> None:
        from app.knowledge import library, store

        self.col_kind: dict[str, str] = {}
        for c in store.list_collections():
            if c["kind"] == "conversation":
                self.col_kind[c["collection"]] = "chat"
            else:
                self.col_kind[c["collection"]] = {"patents": "patent", "standards": "standard", "news": "news"}.get(c["shard"], "general")
        self.ref_number: dict[str, str] = {}
        self.title_number: dict[str, str] = {}
        for category in ("patent", "standard"):
            for row in library.browse(category=category, per_page=60)["items"]:
                self.ref_number[row["ref"]] = row.get("number") or ""
                self.title_number[tkey(row["title"])] = row.get("number") or ""

    def doc_item(self, ref: str, title: str, collection: str = "") -> dict:
        kind = self.col_kind.get(collection) or ("patent" if ref.startswith("patents:") else "standard" if ref.startswith("standards:") else "general")
        number = self.ref_number.get(ref) or self.title_number.get(tkey(title), "")
        return {"ref": ref, "title": title, "number": number, "kind": kind}

    @staticmethod
    def noesis_item(ref: str, title: str, kind: str) -> dict:
        return {"ref": ref, "title": title, "number": "", "kind": "noesis-" + kind}


# ---------------------------------------------------------------- 入口（戻りは上位の items。None は「この問いには当てはまらない」）

class Entry:
    def __init__(self, name: str, label: str, route: str, types: set[str], fn, *, kinds: set[str] | None = None, skip_kinds: set[str] | None = None, pause_s: float = 0.0, setup=None, prepare=None):
        self.name, self.label, self.route, self.types, self.fn = name, label, route, types, fn
        self.setup, self.prepare = setup, prepare       # setup(ctx): 入口ごとに 1 度の準備。prepare(q, ctx): 問いごとの準備（どちらも測る時間に入れない）
        self.pause_s = pause_s        # 外の検索エンジンは続けて問うと空を返す（絞られる）。問いの間をあける
        self.kinds, self.skip_kinds = kinds, skip_kinds or set()

    def applies(self, q: dict) -> bool:
        return q["type"] in self.types and (self.kinds is None or q["kind"] in self.kinds) and q["kind"] not in self.skip_kinds


ENTRIES: dict[str, Entry] = {}


def entry(name: str, label: str, route: str, types: set[str], **kw):
    def deco(fn):
        ENTRIES[name] = Entry(name, label, route, types, fn, **kw)
        return fn
    return deco


LOCAL_TYPES = {"patent", "standard", "news", "thing", "event", "cross"}


@entry("browse", "GET /knowledge/documents（broad）", "knowledge-browse", {"patent", "standard", "cross"})
async def e_browse(q: str, ctx: dict) -> list[dict]:
    from app.knowledge import context, library

    vector, model = await context.query_vector(q)
    out = await asyncio.to_thread(library.browse, category="all", q=q, match="broad", per_page=10, query_vector=vector, model=model)
    return [ctx["catalog"].doc_item(i["ref"], i["title"], i.get("collection", "")) | ({"number": i["number"]} if i.get("number") else {}) for i in out["items"]]


@entry("news_semantic", "GET /news/semantic", "news-semantic", {"news"})
async def e_news_semantic(q: str, ctx: dict) -> list[dict]:
    from app.news import rag

    return [{"ref": h["url"], "title": h["title"], "number": "", "kind": "news"} for h in await rag.search(q, 10)]


@entry("news_items", "GET /news/items?q=（手元の記事の語の検索）", "news-items", {"news"})
async def e_news_items(q: str, ctx: dict) -> list[dict]:
    from app.news import db as news_db
    from app.news import store as news_store

    def run() -> list[dict]:
        with news_db.session() as db:
            return news_store.list_items(db, 1, view="latest", q=q, limit=10)["items"]

    return [{"ref": str(i.get("id", "")), "title": i["title"], "number": "", "kind": "news"} for i in await asyncio.to_thread(run)]


@entry("noesis_search", "noesis_search（MCP の道具・チャットの道具・ニュース画面の Noesis 検索）", "mcp-noesis", {"news", "thing", "event", "cross"})
async def e_noesis_search(q: str, ctx: dict) -> list[dict]:
    from app.knowledge import noesis_tools

    reply = await asyncio.to_thread(noesis_tools.search, q, limit=10, raw=True)
    if reply.get("error"):
        raise RuntimeError(str(reply["error"])[:100])
    return [Catalog.noesis_item(r["ref"], r["title"], r["kind"]) for r in reply.get("rows", [])]


@entry("mcp_knowledge", "MCP knowledge_search（cloud 扱い・手元＋Noesis）", "mcp-knowledge", LOCAL_TYPES)
async def e_mcp_knowledge(q: str, ctx: dict) -> list[dict]:
    from app.addons import agent_mcp

    out = await agent_mcp._run_knowledge({"query": q})        # noqa: SLF001 - MCP の入口の中身をそのまま呼ぶ
    cat: Catalog = ctx["catalog"]
    items = [{"ref": s["label"], "title": s["title"], "number": cat.title_number.get(tkey(s["title"]), ""), "kind": "?"} for s in out.get("sources", [])]
    for it in items:
        it["kind"] = "patent" if re.match(r"^[A-Z]{2}\d", it["title"]) else "standard" if it["number"] and not re.match(r"^[A-Z]{2}\d", it["number"]) else "general"
    items += [Catalog.noesis_item(r["noesis_ref"], r["title"], r["kind"]) for r in out.get("noesis", [])]
    return items


@entry("assistant_context", "AI アシスタントの資料の文脈（context.search_and_build）", "assistant-context", {"patent", "standard", "news"})
async def e_assistant_context(q: str, ctx: dict) -> list[dict]:
    from app.knowledge import context

    _, ranked = await context.search_and_build(q, consumer="local", budget_chars=30_000)
    return [ctx["catalog"].doc_item(d["ref"], d["title"], d["collection"]) for d in ranked]


@entry("patents_search", "POST /patents/search（特許の画面）", "patents-search", {"patent"}, skip_kinds={"number"})
async def e_patents_search(q: str, ctx: dict) -> list[dict]:
    from app.patents import service

    rows = await service.search(q, limit=10)
    return [ctx["catalog"].doc_item(r["doc_ref"], r["title"], r["collection"]) for r in rows]


@entry("patent_search_tool", "MCP patent_search（外の検索エンジンで番号を探す）", "mcp-patent", {"patent"}, kinds={"term", "paraphrase", "ja2en", "typo"}, pause_s=6.0)
async def e_patent_search_tool(q: str, ctx: dict) -> list[dict]:
    from app.knowledge import patent_tools

    text, record = await patent_tools.search(q, approved=True, consumer="cloud")
    if record.get("error"):
        raise RuntimeError(str(record["error"])[:100])
    return [{"ref": m.group(1), "title": m.group(0), "number": m.group(1), "kind": "patent"} for m in re.finditer(r"^- ([A-Z]{2}[0-9A-Z]+)\b.*$", text, re.M)]


@entry("patent_get_tool", "MCP patent_get（番号で取る。手元にある番号だけ）", "mcp-patent", {"patent"}, kinds={"number", "variant"})
async def e_patent_get_tool(q: str, ctx: dict) -> list[dict] | None:
    from app.knowledge import patent_tools

    num = await asyncio.to_thread(patent_tools._number_of, q)        # noqa: SLF001
    if not num or await asyncio.to_thread(patent_tools._read, num, "cloud") is None:       # noqa: SLF001 - 手元に無い番号は取りに行かない（取り込みは書き込み）
        return None
    text, record = await patent_tools.get(num, consumer="cloud")
    return [{"ref": num, "title": text.splitlines()[0] if text else "", "number": num, "kind": "patent"}] if not record.get("error") else []


async def _unified_setup(ctx: dict) -> None:
    """サーバーと同じ条件にそろえる（段 1 の評価で、環境の差が「後退」に見えたため。BENCH_RAW=1 なら何もしない＝旧い測り方）。
    ①reranker を温める（冷たい起動は 10 秒で、予算 0.7 秒に入らず 1 度も動かない）②英訳はゲートウェイの HTTP（サーバーの中の呼び口は外から使えない）。"""
    if os.environ.get("BENCH_RAW") == "1":
        return
    from app.knowledge import unified_search as U           # noqa: N812
    from app.workflows import research_tools as rt

    for _ in range(6):
        if await rt.rerank_scores("warmup", ["warmup text a", "warmup text b", "warmup text c"], 3):
            ctx["reranker_warm"] = True
            break
    if not ctx.get("reranker_warm"):
        print("  注意: reranker を温められなかった（並べ直しは動かない）", flush=True)

    async def translate(q: str) -> str:
        return await gateway_chat([{"role": "system", "content": U.TRANSLATE_SYSTEM}, {"role": "user", "content": q}], max_tokens=64, timeout=30)

    U.translator = translate
    ctx["translator"] = "gateway"


async def _unified_prepare(q: str, ctx: dict) -> None:
    """埋め込みと訳を測る時間の外で先に取り、サーバーの覚え（_embed_cache・訳の覚え）へ入れる。負荷で 6〜30 秒かかる日があり、待ちの 0.35 秒で
    語だけの結果になるのを避ける（静かなサーバーは 0.1 秒で返す）。"""
    if os.environ.get("BENCH_RAW") == "1":
        return
    from app.knowledge import context
    from app.knowledge import unified_search as U           # noqa: N812

    key = U._norm_q(q).lower()          # noqa: SLF001
    if key not in U._embed_cache:       # noqa: SLF001
        try:
            vec, mod = await asyncio.wait_for(context.query_vector(q), 60)
        except Exception:               # noqa: BLE001 - 取れなければ本来の待ちで測る
            vec = None
        if vec is not None:
            U._embed_cache[key] = (vec, mod)       # noqa: SLF001
    if U.JA.search(q) and not U.cached_translation(q):
        try:
            await asyncio.wait_for(U._translate_job(U._norm_q(q)), 30)     # noqa: SLF001
        except Exception:               # noqa: BLE001
            pass


@entry("unified_search", "GET /api/v1/search（資料の串刺し・#883）", "unified-search", LOCAL_TYPES, setup=_unified_setup, prepare=_unified_prepare)
async def e_unified(q: str, ctx: dict) -> list[dict]:
    import tempfile

    from app.knowledge import search_index
    from app.knowledge import unified_search as U           # noqa: N812

    if not ctx.get("index_redirected"):       # 欄の索引は検索のとき作られる。本番の data へ書かないよう、評価用は /tmp の別ファイル
        search_index.index_path = Path(os.environ.get("BENCH_SEARCH_INDEX", Path(tempfile.gettempdir()) / "bench-search-index.sqlite3"))
        ctx["index_redirected"] = True

    # GET /search の中身（search_router.search）と同じ Params。監査の書き込みだけ省く（読むだけの決まり）。欄・請求項の指定は問いのもの
    question = ctx.get("question") or {}
    p = U.Params(q=q, per_page=10, consumer="human", fields=tuple(question.get("fields") or ()), claims=question.get("claims", "all"))
    out = await U.search(p)
    acc = _parts.get()
    if acc is not None:
        for name, value in (out.get("timing_ms") or {}).items():
            if isinstance(value, (int, float)):
                acc["u_" + name] = round(float(value), 1)
    kinds = {"thing": "noesis-thing", "event": "noesis-event", "article": "noesis-article"}
    return [{"ref": i["ref"], "title": i["title"], "title_ja": i.get("title_ja", ""), "number": i["detail"].get("number", "") if isinstance(i.get("detail"), dict) else "",
             "kind": kinds.get(i.get("type"), i.get("type", "?"))} for i in out["items"]]


def entry_available(name: str) -> str:
    """入口が今のコードにあるか。無ければ理由（空なら使える）。"""
    if name == "unified_search":
        try:
            import app.knowledge.unified_search  # noqa: F401
        except ImportError:
            return "このコードには GET /api/v1/search が無い"
    return ""


# ---------------------------------------------------------------- 本番を書かない確認

WRITES: list[str] = []
_WRITE_SQL = re.compile(r"^\s*(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|VACUUM|CREATE(?!\s+(TEMP|TEMPORARY)\b)(?!.*\bIF\s+NOT\s+EXISTS\b))", re.I | re.S)       # CREATE … IF NOT EXISTS は表がある限り何もしない（接続のたびに出る定型）


def install_write_guard() -> None:
    """この実行が出す SQL を見張る。書く文（INSERT・UPDATE・DELETE・CREATE…）を 1 つでも出したら結果に残し、終了コードを 1 にする。
    文の頭と対象の表だけ記録する（値は残さない）。本番が自分で書く分は混ざらない（この行程の接続だけを見るため）。"""
    real = sqlite3.connect

    def connect(*a, **kw):
        conn = real(*a, **kw)
        target = str(a[0]) if a else str(kw.get("database", ""))
        if target.startswith(("/tmp/", ":memory:")) or target.startswith(tempfile.gettempdir() + "/"):
            return conn           # 評価用の一時の索引（/tmp）は書いてよい。本番の data は見張る

        def trace(sql: str) -> None:
            if _WRITE_SQL.match(sql):
                head = re.sub(r"\s+", " ", sql.strip())[:60]
                if head not in WRITES:
                    WRITES.append(head)
        try:
            conn.set_trace_callback(trace)
        except sqlite3.Error:
            pass
        return conn

    sqlite3.connect = connect         # type: ignore[assignment]


def data_snapshot() -> dict[str, tuple[int, int]]:
    from app.config import data_dir

    snap: dict[str, tuple[int, int]] = {}
    root = data_dir()
    for pattern in ("*.db", "*.sqlite3", "knowledge/**/*.db", "knowledge/**/*.sqlite3", "news/**/*.db", "news/**/*.sqlite3"):
        for path in root.glob(pattern):
            if path.is_file():
                st = path.stat()
                snap[str(path.relative_to(root))] = (st.st_size, int(st.st_mtime))
    return snap


def snapshot_diff(before: dict, after: dict) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


# ---------------------------------------------------------------- 実行

def load_avg() -> list[float]:
    return [round(x, 2) for x in os.getloadavg()]


async def run_entry(e: Entry, questions: list[dict], ctx: dict, news_conn, limit: int = 0) -> list[dict]:
    per: list[dict] = []
    targets = [q for q in questions if e.applies(q)]
    if limit:
        targets = targets[:limit]
    if targets and e.setup:
        await e.setup(ctx)
    if targets:                  # 初回の読み込み（索引・接続）を測らない。1 問ならし運転
        try:
            await e.fn("warmup query", ctx)
        except Exception:        # noqa: BLE001, S110 - ならし運転の失敗は本番の問いの err に出る
            pass
    for q in targets:
        if e.pause_s:
            await asyncio.sleep(e.pause_s)
        units = resolve_units(q, news_conn)
        if e.prepare:
            await e.prepare(q["q"], ctx)
        acc: dict = {}
        token = _parts.set(acc)
        started = time.monotonic()
        err = ""
        try:
            ctx["question"] = q
            items = await e.fn(q["q"], ctx)
        except Exception as exc:  # noqa: BLE001 - 失敗は 0 点で数える
            items, err = [], f"{type(exc).__name__}: {exc}"[:140]
        finally:
            _parts.reset(token)
        ms = round((time.monotonic() - started) * 1000, 1)
        if items is None:
            continue
        rec = {"id": q["id"], "type": q["type"], "kind": q["kind"], "lang": q["lang"], "ms": ms, "parts": acc, "err": err,
               "resolved": bool(units), "units": len(units)}
        if units:
            rec.update(score_items(items, units))
        else:
            rec.update(recall5=0.0, recall10=0.0, mrr=0.0, ndcg10=0.0, first=0, dup_rate=0.0, found=0)
        ks = kind_stats(items, q["type"])
        rec.update(kinds=ks["kinds"], off_type=ks["off_type"], top=[f"{i.get('kind', '?')}:{i.get('title', '')[:48]}" for i in items[:3]])
        per.append(rec)
        print(f"  {e.name} {q['id']:<4} R10={rec['recall10']:.2f} first={rec['first']} {ms:>7.0f}ms {err}", flush=True)
    return per


def summarize_entry(per: list[dict]) -> dict:
    return {"overall": aggregate(per), "by_type": group_by(per, "type"), "by_kind": group_by(per, "kind"), "by_lang": group_by(per, "lang"), "per_question": per}


async def run_search(entries: list[str], types: set[str] | None, limit: int, questions_path: Path) -> dict:
    from app.knowledge import store  # noqa: F401 - 読み込みの確認
    from app.news import db as news_db

    questions = [q for q in load_questions(questions_path) if q["type"] != "web" and (not types or q["type"] in types)]
    install_write_guard()
    install_timers()
    ctx = {"catalog": Catalog()}
    news_conn = sqlite3.connect(f"file:{news_db.path()}?mode=ro", uri=True)
    before = data_snapshot()
    result: dict = {"entries": {}, "skipped": {}, "load_start": load_avg(), "started": datetime.now().isoformat(timespec="seconds")}
    for name in entries:
        e = ENTRIES[name]
        why = entry_available(name)
        if why:
            result["skipped"][name] = why
            print(f"[{name}] 飛ばす: {why}")
            continue
        print(f"[{name}] {e.label}", flush=True)
        load0 = load_avg()
        per = await run_entry(e, questions, ctx, news_conn, limit)
        result["entries"][name] = {"label": e.label, "route": e.route, "load_before": load0, "load_after": load_avg(), **summarize_entry(per)}
    news_conn.close()
    result["load_end"] = load_avg()
    result["finished"] = datetime.now().isoformat(timespec="seconds")
    result["db_changed"] = snapshot_diff(before, data_snapshot())      # 参考: 本番の常駐が書いた分も含む
    result["db_writes"] = list(WRITES)                                  # この実行が出した書く文（あれば不合格）
    result["unresolved"] = sorted({p["id"] for r in result["entries"].values() for p in r["per_question"] if not p["resolved"]})
    return result


# ---------------------------------------------------------------- DeepResearch（type=web）

async def gateway_chat(messages: list[dict], *, max_tokens: int = 1024, json_mode: bool = False, timeout: int = 600) -> str:
    """手元の LLM をゲートウェイの HTTP で呼ぶ（鍵は表示も保存もしない。クラウドの LLM は使わない）。"""
    import urllib.request

    from app.models_mgmt.gateway import get_api_key

    payload = {"model": "auto", "messages": messages, "max_tokens": max_tokens, "temperature": 0.2,
               "chat_template_kwargs": {"enable_thinking": False}}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    body = json.dumps(payload).encode()

    def call() -> str:
        req = urllib.request.Request(GATEWAY + "/chat/completions", data=body,
                                     headers={"Authorization": "Bearer " + get_api_key(), "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=timeout))["choices"][0]["message"].get("content") or ""

    return await asyncio.to_thread(call)


def parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        return {}


async def judge_key_points(report: str, key_points: list[str]) -> list[bool]:
    out = []
    for point in key_points:
        reply = await gateway_chat([{"role": "system", "content": JUDGE_PROMPTS["key_point"]},
                                    {"role": "user", "content": f"【要点】{point}\n\n【報告】\n{report[:12000]}"}], max_tokens=40, json_mode=True)
        out.append(parse_json(reply).get("stated") is True)
    return out


def cited_claims(report: str, sources: list[dict], limit: int = 12) -> tuple[list[dict], list[int]]:
    """報告の中の「[n] が付いた文」を (主張, 出典の本文) の組にする。範囲外の番号は別に返す（作り話の一種）。"""
    claims, invalid = [], []
    for sentence in re.split(r"(?<=[。!?！？\n])\s*|(?<=\.)\s+", report):
        refs = [int(n) for n in re.findall(r"\[(\d{1,3})\]", sentence)]
        text = re.sub(r"\[\d{1,3}\]", "", sentence).strip()
        if not refs or len(text) < 20:
            continue
        invalid += [n for n in refs if not 1 <= n <= len(sources)]
        valid = [n for n in refs if 1 <= n <= len(sources)]
        if valid:
            src = sources[valid[0] - 1]
            claims.append({"claim": text[:400], "source": valid[0], "evidence": f"{src.get('title', '')}\n{src.get('snippet', '')}"[:6000]})
    if len(claims) > limit:
        step = len(claims) / limit
        claims = [claims[int(i * step)] for i in range(limit)]
    return claims, sorted(set(invalid))


VERDICTS = ("Supported", "Partially", "Contradicted", "Derived", "Inferred", "NotFound", "Unverifiable")
UNSUPPORTED = {"Contradicted", "NotFound", "Unverifiable"}          # 根拠が無い側（根拠不足の検出・Precision/Recall の「陽性」）
_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
SI = {"p": 1e-12, "n": 1e-9, "µ": 1e-6, "μ": 1e-6, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9}
_QTY = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([pnµμumkMG]?)(Ω|ohm|Hz|m|S|dB|V|A|W|g|s)(?:/sq)?")


def numbers_in(text: str) -> list[str]:
    """数値（小数・桁区切りを含む）を、桁区切りを除いた文字列で返す。1 桁の整数は番号・個数が多いので数えない。"""
    out = []
    for m in _NUM.findall(unicodedata.normalize("NFKC", text)):
        v = m.replace(",", "")
        if "." in v or len(v) >= 2:
            out.append(v)
    return out


def numeric_accuracy(claim: str, evidence: str) -> tuple[int, int]:
    """主張の数値のうち、出典の本文にそのまま現れるものの数と、主張の数値の数（決定論。導出した値は Derived なので別に数える）。"""
    ev = unicodedata.normalize("NFKC", evidence).replace(",", "")
    nums = numbers_in(claim)
    return sum(1 for n in nums if n in ev), len(nums)


def _si_value(num: str, prefix: str) -> float:
    return float(num.replace(",", "")) * SI.get(prefix, 1.0)


def ratio_check(report: str) -> tuple[int, int]:
    """「A と B の比は約 N 倍」の形（同じ種類の量が 2 つ・N 倍が 1 つが 1 文にある）を、単位の接頭辞をそろえて計算し直す（決定論）。
    戻りは (確かめた数, 10% を超えて違った数)。dB の換算・物理式は決定論で書けないので LLM（calc）側で見る。"""
    checked = wrong = 0
    for sentence in re.split(r"(?<=[。!?！？\n])|(?<=\.)\s", unicodedata.normalize("NFKC", report)):
        m = re.search(r"(?:約|およそ|about|approximately)?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:倍|x|times)", sentence)
        if not m:
            continue
        qty = [(_si_value(n, pre), unit) for n, pre, unit in _QTY.findall(sentence) if unit != "dB"]
        for unit in {u for _, u in qty}:
            vals = [v for v, u in qty if u == unit]
            if len(vals) == 2 and min(vals) > 0:
                checked += 1
                stated = float(m.group(1).replace(",", ""))
                if abs(max(vals) / min(vals) - stated) / stated > 0.10:
                    wrong += 1
            break
    return checked, wrong


def fabricated_citations(report: str, sources: list[dict]) -> list[str]:
    """架空の引用: 範囲外の [n]、取得した資料に無い URL（報告が出典として書いた URL が資料の一覧に無い）。"""
    urls = {str(s.get("url", "")).rstrip("/") for s in sources if s.get("url")}
    bad = [f"[{n}]" for n in sorted({int(x) for x in re.findall(r"\[(\d{1,3})\]", report)}) if not 1 <= n <= len(sources)]
    bad += [u for u in sorted(set(re.findall(r"https?://[^\s)>\]\"']+", report))) if u.rstrip("/.,;") not in urls and not any(u.rstrip("/.,;") in x for x in urls)]
    return bad


async def judge_claim(claim: str, evidence: str) -> dict:
    """1 つの主張を 7 つの判定へ。数値があれば測定条件の保持、Derived なら計算のやり直しも判定する。"""
    reply = await gateway_chat([{"role": "system", "content": JUDGE_PROMPTS["citation"]},
                                {"role": "user", "content": f"【主張】{claim}\n\n【出典の本文】\n{evidence}"}], max_tokens=60, json_mode=True)
    verdict = parse_json(reply).get("verdict", "NotFound")
    verdict = verdict if verdict in VERDICTS else "NotFound"
    out = {"verdict": verdict, "condition": "na", "calc_ok": None}
    if numbers_in(claim) and verdict in ("Supported", "Partially", "Derived"):
        out["condition"] = parse_json(await gateway_chat([{"role": "system", "content": JUDGE_PROMPTS["condition"]},
                                                          {"role": "user", "content": f"【主張】{claim}\n\n【出典の本文】\n{evidence}"}], max_tokens=40, json_mode=True)).get("condition", "na")
    if verdict == "Derived":
        out["calc_ok"] = parse_json(await gateway_chat([{"role": "system", "content": JUDGE_PROMPTS["calc"]},
                                                        {"role": "user", "content": f"【主張】{claim}\n\n【出典の本文】\n{evidence}"}], max_tokens=40, json_mode=True)).get("calc_ok") is True
    return out


async def judge_citations(report: str, sources: list[dict], max_claims: int = 12) -> dict:
    claims, invalid = cited_claims(report, sources, limit=max_claims)
    judged = []
    num_ok = num_all = 0
    for c in claims:
        j = await judge_claim(c["claim"], c["evidence"])
        ok, total = numeric_accuracy(c["claim"], c["evidence"]) if j["verdict"] != "Derived" else (0, 0)
        num_ok, num_all = num_ok + ok, num_all + total
        judged.append({"claim": c["claim"][:160], "source": c["source"], **j})
    verdicts = [j["verdict"] for j in judged]
    n = len(verdicts)
    rc, rw = ratio_check(report)
    contradictions = parse_json(await gateway_chat([{"role": "system", "content": JUDGE_PROMPTS["contradiction"]},
                                                    {"role": "user", "content": f"【報告】\n{report[:12000]}"}], max_tokens=40, json_mode=True)).get("contradictions", 0)
    derived = [j for j in judged if j["verdict"] == "Derived"]
    return {"checked": n, "verdicts": {v: verdicts.count(v) for v in VERDICTS},
            "num_ok": num_ok, "num_all": num_all,
            "calc_checked": len(derived) + rc, "calc_ok": sum(1 for j in derived if j["calc_ok"]) + (rc - rw), "ratio_wrong": rw,
            "cond_kept": sum(1 for j in judged if j["condition"] == "kept"), "cond_lost": sum(1 for j in judged if j["condition"] == "lost"),
            "contradicted": verdicts.count("Contradicted"), "internal_contradictions": int(contradictions) if str(contradictions).isdigit() else 0,
            "fabricated_citations": fabricated_citations(report, sources), "invalid_numbers": invalid, "claims": judged}


async def run_deep_question(q: dict, depth: str = "quick") -> dict:
    """1 問。本番の組み立て（chat_router._deep_search_impl）と同じ道具（Web 検索・ページ取得・学術検索）で run_deep_research を呼び、LLM はゲートウェイの HTTP。"""
    from app.workflows import chat_router as cr
    from app.workflows import deep_research

    preset = {"quick": (2, 8, 30_000, 8192), "standard": (3, 16, 60_000, 16384)}[depth]
    body = cr.SearchBody(query=q["q"], mode="deep")

    async def complete(messages: list[dict], *, max_tokens: int, response_format: dict | None = None) -> str:
        return await gateway_chat(messages, max_tokens=max_tokens, json_mode=response_format is not None, timeout=900)

    async def web(query: str, limit: int) -> list[dict]:
        return await cr._web_results(body, query, limit)            # noqa: SLF001

    async def academic(query: str, limit: int) -> list[dict]:
        return (await cr.ext.federated(query, limit)).get("results", [])[: max(12, limit * 3)]

    started = time.monotonic()
    rec = {"id": q["id"], "type": "web", "kind": q["kind"], "lang": q["lang"], "err": "", "load_before": load_avg()}
    try:
        result = await deep_research.run_deep_research(
            q["q"], complete=complete, web_search=web, academic_search=academic, page_fetch=cr._page_text,       # noqa: SLF001
            max_rounds=preset[0], max_search_calls=preset[1], max_evidence_chars=preset[2], max_report_tokens=preset[3],
            requested_source_types=["web", "academic"])
    except Exception as exc:  # noqa: BLE001
        rec.update(err=f"{type(exc).__name__}: {exc}"[:140], ms=round((time.monotonic() - started) * 1000, 1))
        return rec
    rec["ms"] = round((time.monotonic() - started) * 1000, 1)
    rec["run_ms"] = rec["ms"]
    report, sources = result["report"], result["sources"]
    stated = await judge_key_points(report, q["key_points"])
    cites = await judge_citations(report, sources)
    rec.update(report_chars=len(report), sources=len(sources), rounds=result["research"]["rounds"], search_calls=result["research"]["search_calls"],
               key_points=len(stated), key_points_stated=sum(stated), key_point_coverage=round(sum(stated) / len(stated), 3),
               missing_points=[p for p, s in zip(q["key_points"], stated) if not s], **{f"cite_{k}": v for k, v in cites.items()},
               report_head=report[:300])
    return rec


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def aggregate_deep(per: list[dict]) -> dict:
    """利用者の外部評価（2026-12-03）の「合格の目安」に対応する値。主張の単位でまとめて数える（報告ごとの平均ではない）。
    根拠検証の Precision/Recall・根拠不足の検出率は、人が付けた正解が要るので `--gold`（judge_gold）で測る。"""
    ok = [p for p in per if not p.get("err")]
    ms = [p["ms"] for p in per]

    def total(key: str) -> int:
        return sum(p.get(key, 0) for p in ok)

    verdicts = {v: sum((p.get("cite_verdicts") or {}).get(v, 0) for p in ok) for v in VERDICTS}
    checked = total("cite_checked")
    return {"n": len(per), "errors": len(per) - len(ok), "key_point_coverage": mean([p["key_point_coverage"] for p in ok]),
            "claims_checked": checked, "verdicts": verdicts,
            "semantic_alignment": _rate(verdicts["Supported"] + verdicts["Derived"], checked),
            "semantic_alignment_incl_partial": _rate(verdicts["Supported"] + verdicts["Derived"] + verdicts["Partially"], checked),
            "numeric_accuracy": _rate(total("cite_num_ok"), total("cite_num_all")),
            "calc_accuracy": _rate(total("cite_calc_ok"), total("cite_calc_checked")),
            "condition_retention": _rate(total("cite_cond_kept"), total("cite_cond_kept") + total("cite_cond_lost")),
            "contradicted_claims": total("cite_contradicted"), "internal_contradictions": total("cite_internal_contradictions"),
            "fabricated_citations": sum(len(p.get("cite_fabricated_citations") or []) for p in ok),
            "fabricated_per_report": mean([len(p.get("cite_fabricated_citations") or []) + p.get("cite_contradicted", 0) for p in ok]),
            "not_found_rate": _rate(verdicts["NotFound"] + verdicts["Unverifiable"], checked),
            "p50": percentile(ms, 0.5), "p95": percentile(ms, 0.95)}


# ---- 判定器そのものの評価（人が付けた正解で Precision / Recall。--gold）

def judge_scores(pairs: list[tuple[str, str]]) -> dict:
    """pairs = [(正解の判定, 予測の判定)]。陽性 = 根拠が無い側（Contradicted・NotFound・Unverifiable）。"""
    tp = sum(1 for g, p in pairs if g in UNSUPPORTED and p in UNSUPPORTED)
    fp = sum(1 for g, p in pairs if g not in UNSUPPORTED and p in UNSUPPORTED)
    fn = sum(1 for g, p in pairs if g in UNSUPPORTED and p not in UNSUPPORTED)
    precision, recall = _rate(tp, tp + fp), _rate(tp, tp + fn)
    nf = [(g, p) for g, p in pairs if g in ("NotFound", "Unverifiable")]
    f1 = round(2 * precision * recall / (precision + recall), 3) if precision and recall else 0.0
    return {"n": len(pairs), "exact": _rate(sum(1 for g, p in pairs if g == p), len(pairs)), "precision": precision, "recall": recall, "f1": f1,
            "insufficient_detection": _rate(sum(1 for g, p in nf if p in UNSUPPORTED), len(nf)),
            "supported_kept": _rate(sum(1 for g, p in pairs if g in ("Supported", "Derived") and p in ("Supported", "Derived")), sum(1 for g, _ in pairs if g in ("Supported", "Derived")))}


async def run_gold(path: Path) -> dict:
    """gold: [{id, claim, evidence, label}]。判定器（JUDGE_PROMPTS["citation"] と手元のモデル）が人の正解にどれだけ合うか。"""
    items = json.loads(path.read_text(encoding="utf-8"))["items"]
    pairs, rows = [], []
    for it in items:
        j = await judge_claim(it["claim"], it["evidence"])
        pairs.append((it["label"], j["verdict"]))
        rows.append({"id": it["id"], "label": it["label"], "predicted": j["verdict"]})
        print(f"  gold {it['id']:<6} 正解={it['label']:<13} 予測={j['verdict']}", flush=True)
    return {"label": "根拠検証の判定器（人の正解との一致）", **judge_scores(pairs), "rows": rows, "judge_prompts": JUDGE_PROMPTS}


async def run_deep(types: set[str] | None, limit: int, questions_path: Path, depth: str) -> dict:
    questions = [q for q in load_questions(questions_path) if q["type"] == "web"]
    if limit:
        questions = questions[:limit]
    per = []
    for q in questions:
        rec = await run_deep_question(q, depth)
        per.append(rec)
        print(f"  deep_research {q['id']} coverage={rec.get('key_point_coverage', '-')} claims={rec.get('cite_checked', '-')} contradicted={rec.get('cite_contradicted', '-')} fab={len(rec.get('cite_fabricated_citations') or [])} {rec['ms'] / 1000:.0f}s {rec['err']}", flush=True)
    return {"label": f"DeepResearch（{depth}・最終の答えの品質）", "route": "deep-research", "overall": aggregate_deep(per), "per_question": per,
            "judge_prompts": JUDGE_PROMPTS, "depth": depth}


# ---------------------------------------------------------------- 表・比較・保存

def pct(x) -> str:
    return "-" if x is None else f"{x:.2f}"


def markdown_summary(result: dict, name: str) -> str:
    lines = [f"# 検索の評価の物差し: {name}", "",
             f"- 実行: {result['started']} 〜 {result['finished']}",
             f"- 負荷の平均（load average 1/5/15 分）: 開始 {result['load_start']} → 終了 {result['load_end']}",
             f"- 本番の DB へ書く文（この実行が出したもの。あれば不合格）: {'なし' if not result['db_writes'] else result['db_writes']}",
             f"- 参考: DB ファイルの更新（本番の常駐が書いた分を含む）: {result['db_changed'] or 'なし'}",
             f"- 正解が引けない問い: {result['unresolved'] or 'なし'}", ""]
    ent = result["entries"]
    if ent:
        lines += ["## 入口ごと（全体）", "", "| 入口 | 問い | R@5 | R@10 | MRR | nDCG@10 | 重複率 | 違う種類 | p50 ms | p95 ms | 失敗 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, r in ent.items():
            o = r["overall"]
            lines.append(f"| {n} | {o['n']} | {pct(o['recall5'])} | {pct(o['recall10'])} | {pct(o['mrr'])} | {pct(o['ndcg10'])} | {pct(o['dup_rate'])} | {pct(o['off_type'])} | {o['p50']:.0f} | {o['p95']:.0f} | {o['errors']} |")
        lines += ["", "## 入口 × 問いの種類（Recall@10 / MRR）", ""]
        types = sorted({t for r in ent.values() for t in r["by_type"]})
        lines += ["| 入口 | " + " | ".join(types) + " |", "|---|" + "---|" * len(types)]
        for n, r in ent.items():
            lines.append(f"| {n} | " + " | ".join(f"{pct(r['by_type'][t]['recall10'])} / {pct(r['by_type'][t]['mrr'])}" if t in r["by_type"] else "-" for t in types) + " |")
        lines += ["", "## 入口 × 問いの型（Recall@10）", ""]
        kinds = sorted({k for r in ent.values() for k in r["by_kind"]})
        lines += ["| 入口 | " + " | ".join(kinds) + " |", "|---|" + "---|" * len(kinds)]
        for n, r in ent.items():
            lines.append(f"| {n} | " + " | ".join(pct(r["by_kind"][k]["recall10"]) if k in r["by_kind"] else "-" for k in kinds) + " |")
        lines += ["", "## 時間の内訳（p50 / p95 ms。包んだ関数の合計。federated は noesis を含む）", "", "| 入口 | 全体 | embed | local | federated | noesis | rerank | web |", "|---|---|---|---|---|---|---|---|"]
        for n, r in ent.items():
            o = r["overall"]
            cells = [f"{o['p50']:.0f} / {o['p95']:.0f}"] + [f"{o['parts'][p]['p50']:.0f} / {o['parts'][p]['p95']:.0f}" if p in o["parts"] else "-" for p in ("embed", "local", "federated", "noesis", "rerank", "web")]
            lines.append(f"| {n} | " + " | ".join(cells) + " |")
        lines += ["", "## 上位 10 の種類の割合", "", "| 入口 | 割合 |", "|---|---|"]
        for n, r in ent.items():
            lines.append(f"| {n} | " + "・".join(f"{k} {v:.0%}" for k, v in r["overall"]["kind_share"].items()) + " |")
        lines += ["", "## 外れた問い（Recall@10 が 0 の問い。入口ごとの上位）", ""]
        for n, r in ent.items():
            miss = [p for p in r["per_question"] if p["resolved"] and p["recall10"] == 0]
            lines.append(f"- {n}: {len(miss)} 問 / {r['overall']['n']} — " + "・".join(f"{p['id']}({p['kind']})" for p in miss[:14]))
    for n, r in ent.items():
        if r.get("note"):
            lines.append(f"- 注 {n}: {r['note']}")
    for n, why in result.get("skipped", {}).items():
        lines.append(f"- 飛ばした入口 {n}: {why}")
    deep = result.get("deep")
    if deep:
        o = deep["overall"]
        lines += ["", f"## {deep['label']}", "",
                  f"問い {o['n']}（失敗 {o['errors']}）・判定した主張 {o['claims_checked']}・時間 p50 {o['p50'] / 1000:.0f}s / p95 {o['p95'] / 1000:.0f}s", "",
                  "| 指標（利用者の外部評価 2026-12-03 の合格の目安） | 今回 | 初期の実用 | 高信頼 |", "|---|---|---|---|",
                  f"| 要点の網羅率（問いごとの答えの要点） | {pct(o['key_point_coverage'])} | | |",
                  f"| 数値抽出の正確率（主張の数値が出典に現れる） | {pct(o['numeric_accuracy'])} | 0.95 | 0.99 |",
                  f"| 単位変換・計算の正確率（倍率は決定論・導出は LLM） | {pct(o['calc_accuracy'])} | 0.99 | 1.00 |",
                  f"| 引用先との意味的な整合率（Supported+Derived） | {pct(o['semantic_alignment'])}（部分を含む {pct(o['semantic_alignment_incl_partial'])}） | 0.90 | 0.98 |",
                  f"| 測定条件の保持率 | {pct(o['condition_retention'])} | 0.90 | 0.98 |",
                  f"| 根拠不足（NotFound・Unverifiable）の割合 | {pct(o['not_found_rate'])} | 参考 | 参考 |",
                  f"| 重大な矛盾（Contradicted の主張・報告内の食い違い） | {o['contradicted_claims']}・{o['internal_contradictions']} | 0 | 0 |",
                  f"| 架空の引用（範囲外の [n]・資料に無い URL） | {o['fabricated_citations']} | 0 | 0 |", "",
                  "判定の内訳: " + "・".join(f"{k} {v}" for k, v in o["verdicts"].items()), "",
                  "根拠検証の Precision / Recall・根拠不足の検出率は、人の正解が要るので `--gold` で別に測る（下）。"]
    gold = result.get("gold")
    if gold:
        lines += ["", f"## {gold['label']}", "",
                  "| 件数 | 判定の一致 | Precision | Recall | F1 | 根拠不足の検出率 | 正しい主張を落とさない率 |", "|---|---|---|---|---|---|---|",
                  f"| {gold['n']} | {pct(gold['exact'])} | {pct(gold['precision'])} | {pct(gold['recall'])} | {pct(gold['f1'])} | {pct(gold['insufficient_detection'])} | {pct(gold['supported_kept'])} |"]
    return "\n".join(lines) + "\n"


def compare_tables(cur: dict, prev: dict, prev_name: str) -> str:
    lines = [f"# 前回（{prev_name}）との差", "", "| 入口 | 指標 | 前回 | 今回 | 差 |", "|---|---|---|---|---|"]
    for n, r in cur.get("entries", {}).items():
        p = prev.get("entries", {}).get(n)
        if not p:
            lines.append(f"| {n} | （前回に無い入口） | | | |")
            continue
        for key, label in (("recall5", "R@5"), ("recall10", "R@10"), ("mrr", "MRR"), ("ndcg10", "nDCG@10"), ("dup_rate", "重複率"), ("p50", "p50 ms"), ("p95", "p95 ms")):
            a, b = p["overall"][key], r["overall"][key]
            lines.append(f"| {n} | {label} | {a:.2f} | {b:.2f} | {b - a:+.2f} |" if key not in ("p50", "p95") else f"| {n} | {label} | {a:.0f} | {b:.0f} | {b - a:+.0f} |")
        before = {x["id"]: x["recall10"] for x in p["per_question"]}
        after = {x["id"]: x["recall10"] for x in r["per_question"]}
        worse = [i for i in after if i in before and after[i] < before[i]]
        better = [i for i in after if i in before and after[i] > before[i]]
        lines.append(f"| {n} | 問いごとの変化 | 良くなった {len(better)} | 悪くなった {len(worse)} | {'・'.join(worse[:12])} |")
    if cur.get("deep") and prev.get("deep"):
        a, b = prev["deep"]["overall"], cur["deep"]["overall"]
        for key, label in (("key_point_coverage", "要点の網羅率"), ("numeric_accuracy", "数値抽出の正確率"), ("calc_accuracy", "計算の正確率"),
                           ("semantic_alignment", "意味的な整合率"), ("condition_retention", "測定条件の保持率"), ("contradicted_claims", "矛盾した主張"),
                           ("fabricated_citations", "架空の引用")):
            x, y = a.get(key), b.get(key)
            lines.append(f"| deep_research | {label} | {pct(x)} | {pct(y)} | {'-' if x is None or y is None else format(y - x, '+.2f')} |")
        lines.append(f"| deep_research | p50 s | {a['p50'] / 1000:.0f} | {b['p50'] / 1000:.0f} | {(b['p50'] - a['p50']) / 1000:+.0f} |")
    return "\n".join(lines) + "\n"


def result_path(name: str) -> Path:
    return OUT_DIR / f"search-{name}.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="検索の評価の物差し（本番の実データを読むだけ）")
    ap.add_argument("--entry", default="", help="入口（カンマ区切り。既定は全部。web は DeepResearch）")
    ap.add_argument("--type", default="", help="問いの種類で絞る（patent,standard,news,thing,event,cross）")
    ap.add_argument("--limit", type=int, default=0, help="入口ごとの問いの数の上限（試し用）")
    ap.add_argument("--save", default="", help="結果を名前で保存する（~/ControlDeck-評価/bench/search-名前.json と .md）")
    ap.add_argument("--compare", default="", help="保存した結果と比べる")
    ap.add_argument("--depth", default="quick", choices=["quick", "standard"], help="DeepResearch の深さ")
    ap.add_argument("--questions", default=str(QUESTIONS))
    ap.add_argument("--gold", default="", help="根拠検証の判定器を人の正解（search_dr_gold.json 形式）で測る")
    ap.add_argument("--list", action="store_true", help="入口と問いの数を出して終わる")
    args = ap.parse_args(argv)

    qpath = Path(args.questions)
    questions = load_questions(qpath)
    if args.list:
        for n, e in ENTRIES.items():
            print(f"{n:<20} {sum(1 for q in questions if e.applies(q)):>3} 問  {e.label}")
        print(f"{'deep_research':<20} {sum(1 for q in questions if q['type'] == 'web'):>3} 問  DeepResearch（最終の答えの品質）")
        return 0
    wanted = [x for x in args.entry.split(",") if x] or [*ENTRIES, "deep_research"]
    bad = [x for x in wanted if x not in ENTRIES and x not in ("deep_research", "web")]
    if bad:
        print("知らない入口:", bad, "。--list で一覧", file=sys.stderr)
        return 2
    if args.gold:
        gold = asyncio.run(run_gold(Path(args.gold)))
        print(json.dumps({k: v for k, v in gold.items() if k not in ("rows", "judge_prompts")}, ensure_ascii=False))
        args.gold_result = gold
        if not args.entry:
            if args.save:
                OUT_DIR.mkdir(parents=True, exist_ok=True)
                (OUT_DIR / f"search-{args.save}-gold.json").write_text(json.dumps(gold, ensure_ascii=False, indent=1), encoding="utf-8")
            return 0
    do_deep = any(x in ("deep_research", "web") for x in wanted)
    types = {x for x in args.type.split(",") if x} or None
    result = asyncio.run(run_search([x for x in wanted if x in ENTRIES], types, args.limit, qpath))
    if do_deep:
        result["deep"] = asyncio.run(run_deep(types, args.limit, qpath, args.depth))
        result["db_writes"] = list(WRITES)
    if getattr(args, "gold_result", None):
        result["gold"] = args.gold_result
    summary = markdown_summary(result, args.save or "(未保存)")
    print("\n" + summary)
    if args.compare:
        prev_path = result_path(args.compare)
        if not prev_path.exists():
            print("比べる結果がありません:", prev_path, file=sys.stderr)
        else:
            table = compare_tables(result, json.loads(prev_path.read_text(encoding="utf-8")), args.compare)
            print(table)
            summary += "\n" + table
    if args.save:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        result["questions_version"] = json.loads(qpath.read_text(encoding="utf-8")).get("version") if qpath.read_text(encoding="utf-8").lstrip().startswith("{") else 0
        result_path(args.save).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        result_path(args.save).with_suffix(".md").write_text(summary, encoding="utf-8")
        print("保存:", result_path(args.save))
    return 1 if result["db_writes"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
