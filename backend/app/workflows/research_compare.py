"""Deep Research の「比べる（表）」の段。対象を漏れなく並べ、同じ項目をそろえて表にする（設計: 2026-12-18 利用者「エアコンの比較…」）。

流れ: 対象の洗い出し（検索 3〜5 本→LLM が名寄せ→上位 N 件・実在の根拠のない候補は落とす）→ 項目の決定（5〜10・発表日と価格は問いに合えば必ず）
→ 対象ごとに 2〜3 本検索して本文を取り、値を抜く → **抜き書きが取得した本文に実際に含まれるかを機械で照合**（含まれない値は「不明」）→ 表と評価。

- 通信は今の調査と同じ道: 検索・本文の取得は呼び出し側（chat_router）が渡す web_search・page_fetch（検索エンジン・Web 収集の egress）だけ。
  この段は新しい通信先を作らない。始める前に ensure_external_allowed を通る（秘密の会話・守る資料・外部調査の禁止では動かない）。
- LLM は値を「書く」のでなく本文から「抜く」。抜き書きが本文に無い値は表に入れない（作り話を入れない）。
- 結果の形: {"entities":[...],"attributes":[...],"cells":{entity:{attr:{value,unit,source_key,quote,as_of}}}}（画面は別の担当）。
"""
from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from app.workflows.source_url import canonical_url

STYLES = ("survey", "compare")
DEFAULT_N, MIN_N, MAX_N = 8, 2, 15
MIN_ATTRS, MAX_ATTRS = 5, 10
SCOPE_QUERIES = (3, 5)           # 洗い出しの検索の本数（下限・上限）
PER_ENTITY_QUERIES = 3
FETCH_PER_ENTITY = 3
PAGE_CHARS = 6000
PARALLEL = 3
UNKNOWN = "不明"
MIN_QUOTE, MAX_QUOTE = 4, 240

Complete = Callable[..., Awaitable[str]]
Search = Callable[[str, int], Awaitable[list[dict]]]
Fetch = Callable[[str, int], Awaitable[str]]
Emit = Callable[..., None]


# ---- 形の判定 ----

_COMPARE_WORDS = re.compile(r"比較|比べ|違い|どれ(が|を)|どっち|おすすめ|オススメ|ランキング|選び方|\bvs\b|\bversus\b|compare|comparison|best\b", re.I)


def guess_shape(query: str) -> str:
    """計画の LLM が使えないときの語の規則。"""
    return "compare" if _COMPARE_WORDS.search(query or "") else "survey"


def decide_style(explicit: str, plan_shape: str, auto: bool) -> tuple[str, str]:
    """(使う型, 理由)。利用者の明示が最優先。自動の判定は勧めるだけで、auto が入のときだけ表の段を動かす。"""
    if explicit in STYLES:
        return explicit, "explicit"
    if plan_shape == "compare":
        return ("compare", "auto") if auto else ("survey", "suggested")
    return "survey", "default"


def clamp_n(value: Any) -> int:
    try:
        return max(MIN_N, min(MAX_N, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_N


# ---- 照合（作り話を表に入れない） ----

def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).casefold())


def quote_in_text(quote: str, text: str) -> bool:
    """抜き書きが取得した本文に含まれるか（全角半角・空白・大小を揃えて部分一致）。短すぎる・長すぎる抜き書きは認めない。"""
    q = _norm(quote)
    return MIN_QUOTE <= len(q) <= MAX_QUOTE and q in _norm(text)


def _digits(text: str) -> list[str]:
    return re.findall(r"\d+(?:[.,]\d+)?", unicodedata.normalize("NFKC", str(text or "")).replace(",", ""))


def value_supported(value: str, quote: str) -> bool:
    """数字を含む値は、その数字が抜き書きにも現れること（抜き書きは本物でも値を作っていないか）。"""
    ds = _digits(value)
    if not ds:
        return True
    qd = set(_digits(quote))
    return all(d.replace(",", "") in qd for d in ds)


def unknown_cell() -> dict:
    return {"value": UNKNOWN, "unit": "", "source_key": "", "quote": "", "as_of": ""}


def _json(text: str) -> Any:
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\{\[]", text or ""):
        try:
            return decoder.raw_decode(text[m.start():])[0]
        except json.JSONDecodeError:
            continue
    raise ValueError("JSON がありません")


# ---- 資料の扱い ----

def _src_key(url: str) -> str:
    return canonical_url(str(url or "")) or str(url or "")


def _host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").casefold()


PRICE_HOSTS = ("kakaku.com", "price.com", "amazon.", "rakuten.", "yodobashi.com", "biccamera.com", "joshin.co.jp", "yahoo.co.jp")
REVIEW_WORDS = ("レビュー", "review", "評価", "口コミ", "比較")
OFFICIAL_WORDS = ("公式", "official", "製品情報", "仕様", "specification", "spec")


def source_weight(entity: dict, result: dict) -> int:
    """公式の仕様ページ(3)・価格の比較(2)・レビュー(1)・その他(0) の順に重みを付ける。"""
    url, host = str(result.get("url") or ""), _host(result.get("url"))
    text = f"{result.get('title') or ''} {result.get('snippet') or ''}".casefold()
    names = [_norm(x) for x in [entity.get("name", ""), *entity.get("aliases", [])] if len(_norm(x)) >= 2]
    ascii_tokens = [t for t in (re.sub(r"[^a-z0-9]", "", x) for x in names) if len(t) >= 3]
    # 公式: ホスト名に対象の英字名が入る、または「公式・仕様」の語と対象名が同じ題・要約に出る
    if any(t in host.replace("-", "").replace(".", "") for t in ascii_tokens) or (any(w in text for w in OFFICIAL_WORDS) and any(t in _norm(text) for t in names)):
        return 3
    if any(h in host for h in PRICE_HOSTS) or "価格" in text:
        return 2
    if any(w in text for w in REVIEW_WORDS):
        return 1
    return 0


def _result_text(r: dict) -> str:
    return f"{r.get('title') or ''}\n{r.get('snippet') or ''}"


# ---- 1. 対象の洗い出し ----

SCOPE_SYSTEM = (
    "比べる問いから、並べる対象の種類と、候補を集める検索語を決める。JSON だけを返す。"
    '{"kind":"並べる対象の種類（例: 国内で売られる家庭用エアコンのメーカーと最新の主力機種）","queries":["検索語",...3〜5本]}'
)
MERGE_SYSTEM = (
    "検索結果の一覧から、問いが比べるべき対象を名寄せして挙げる（同じ物の表記ゆれ・別名は 1 つにする）。"
    "各対象に、その実在を示す検索結果の番号 evidence（1 つ以上）を必ず付ける。番号は与えた一覧にある物だけ。一覧に根拠が無い物は挙げない。"
    '重要度（市場の大きさ・知名度・問いへの合致）の高い順に最大 N 件。JSON だけ: {"entities":[{"name":"対象名","aliases":["別名"],"evidence":[1,2]}]}'
)


async def pick_entities(query: str, complete: Complete, web_search: Search, n: int, emit: Emit) -> tuple[list[dict], dict, dict]:
    """対象の候補を返す。(entities, scope, stats)。entities の各要素: {name, aliases, evidence:[結果 dict]}。根拠の無い候補は落とす。"""
    stats = {"candidates": 0, "dropped_no_evidence": 0, "search_calls": 0}
    raw = await complete([{"role": "system", "content": SCOPE_SYSTEM}, {"role": "user", "content": query}], max_tokens=600)
    try:
        scope = _json(raw)
        kind = str(scope.get("kind") or query)[:200]
        queries = [str(x)[:300] for x in scope.get("queries", []) if str(x).strip()]
    except Exception:  # noqa: BLE001
        kind, queries = query[:200], []
    queries = list(dict.fromkeys(queries))[:SCOPE_QUERIES[1]]
    for extra in (query, f"{query} 一覧 最新モデル", f"{query} 比較 ランキング"):    # 3 本に満たなければ問いから補う
        if len(queries) >= SCOPE_QUERIES[0]:
            break
        if extra not in queries:
            queries.append(extra[:300])
    pool: list[dict] = []
    seen: set[str] = set()
    for batch in await asyncio.gather(*(_safe(web_search, q, 8) for q in queries)):
        stats["search_calls"] += 1
        for r in batch:
            key = _src_key(r.get("url", "")) or _norm(r.get("title", ""))
            if key and key not in seen and (r.get("url") or r.get("title")):
                seen.add(key)
                pool.append(r)
    pool = pool[:40]
    if not pool:
        return [], {"kind": kind, "queries": queries}, stats
    listing = "\n".join(f"[{i}] {str(r.get('title') or '')[:120]} | {str(r.get('snippet') or '')[:220]}" for i, r in enumerate(pool, 1))
    raw = await complete([{"role": "system", "content": MERGE_SYSTEM.replace("N 件", f"{n} 件")},
                          {"role": "user", "content": f"問い: {query}\n対象の種類: {kind}\n\n検索結果:\n{listing}"}], max_tokens=1500)
    try:
        items = _json(raw).get("entities", [])
    except Exception:  # noqa: BLE001
        items = []
    out: list[dict] = []
    names: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:80]
        if not name:
            continue
        stats["candidates"] += 1
        aliases = [str(a).strip()[:80] for a in item.get("aliases", []) if str(a).strip()][:5] if isinstance(item.get("aliases"), list) else []
        evidence = []
        for idx in item.get("evidence", []) if isinstance(item.get("evidence"), list) else []:
            try:
                r = pool[int(idx) - 1]
            except (ValueError, TypeError, IndexError):
                continue
            # 実在の根拠: 示した結果に、対象の名前（か別名）が実際に出てくること
            if any(_norm(x) and _norm(x) in _norm(_result_text(r)) for x in (name, *aliases)) and r not in evidence:
                evidence.append(r)
        if not evidence:
            stats["dropped_no_evidence"] += 1
            continue
        nkey = _norm(name)
        if nkey in names:
            continue
        names.add(nkey)
        out.append({"name": name, "aliases": aliases, "evidence": evidence})
        if len(out) >= n:
            break
    return out, {"kind": kind, "queries": queries}, stats


# ---- 2. 項目の決定 ----

ATTR_SYSTEM = (
    f"比べる問いに対して、全対象に共通して比べる項目を {MIN_ATTRS}〜{MAX_ATTRS} 個決める。"
    '各項目: name（短く）・unit（単位。無ければ空）・compare（higher_better=大きいほど良い・lower_better=小さいほど良い・neutral・text=文章で比べる）。'
    "発表日・年式と価格は、問いに合うなら必ず含める。JSON だけ: "
    '{"attributes":[{"name":"","unit":"","compare":"higher_better"}],"include_date_price":true}'
)
_DATE_RE = re.compile(r"発表|発売|年式|release|発売日")
_PRICE_RE = re.compile(r"価格|値段|price|円")
COMPARES = ("higher_better", "lower_better", "neutral", "text")


async def decide_attributes(query: str, kind: str, complete: Complete) -> list[dict]:
    raw = await complete([{"role": "system", "content": ATTR_SYSTEM}, {"role": "user", "content": f"問い: {query}\n対象の種類: {kind}"}], max_tokens=900)
    attrs: list[dict] = []
    include = True
    try:
        data = _json(raw)
        include = data.get("include_date_price", True) is not False
        for a in data.get("attributes", []):
            name = str(a.get("name") or "").strip()[:40]
            if name and name not in [x["name"] for x in attrs]:
                cmp = str(a.get("compare") or "neutral")
                attrs.append({"name": name, "unit": str(a.get("unit") or "")[:20], "compare": cmp if cmp in COMPARES else "neutral"})
    except Exception:  # noqa: BLE001
        pass
    attrs = attrs[:MAX_ATTRS]
    if include:
        musts = []
        if not any(_DATE_RE.search(a["name"]) for a in attrs):
            musts.append({"name": "発表日・年式", "unit": "", "compare": "text"})
        if not any(_PRICE_RE.search(a["name"]) for a in attrs):
            musts.append({"name": "価格", "unit": "円", "compare": "lower_better"})
        attrs = attrs[:MAX_ATTRS - len(musts)] + musts
    if len(attrs) < 2:      # LLM が使えない場合の最小の枠
        attrs = [{"name": "発表日・年式", "unit": "", "compare": "text"}, {"name": "価格", "unit": "円", "compare": "lower_better"},
                 {"name": "主な特徴", "unit": "", "compare": "text"}]
    return attrs


# ---- 3. 枠を埋める ----

EXTRACT_SYSTEM = (
    "対象について、与えた資料の本文から各項目の値を抜く。本文に書いてある値だけ。推測・補完・計算で作らない。"
    "各項目に: value（本文どおりの値）・unit・source（資料の番号）・quote（その値が書かれている本文の一節を一字一句そのまま。短く）・as_of（資料に書かれた時点・発表日。無ければ空）。"
    "本文に無い項目は value を null にする。同じ対象の最新の主力機種の値を使い、型番が違う値を混ぜない。"
    'JSON だけ: {"cells":{"項目名":{"value":null,"unit":"","source":1,"quote":"","as_of":""}}}'
)


def verify_cells(raw_cells: dict, attributes: list[dict], texts: dict[int, str], keys: dict[int, str], today: str) -> tuple[dict, dict]:
    """LLM の抜いた値を機械で照合する。返す: (cells[attr]=セル, 数 {kept, unknown, dropped_fabricated})。
    抜き書きが本文に無い・値の数字が抜き書きに無い・出典が無い値は「不明」にする。"""
    cells: dict[str, dict] = {}
    count = {"kept": 0, "unknown": 0, "dropped_fabricated": 0}
    raw_cells = raw_cells if isinstance(raw_cells, dict) else {}
    for attr in attributes:
        name = attr["name"]
        c = raw_cells.get(name)
        if not isinstance(c, dict) or c.get("value") in (None, "", UNKNOWN):
            cells[name] = unknown_cell()
            count["unknown"] += 1
            continue
        try:
            sid = int(c.get("source"))
        except (TypeError, ValueError):
            sid = -1
        value, quote = str(c.get("value")).strip()[:200], str(c.get("quote") or "")
        if sid not in texts or not quote_in_text(quote, texts[sid]) or not value_supported(value, quote):
            cells[name] = unknown_cell()
            count["dropped_fabricated"] += 1
            continue
        cells[name] = {"value": value, "unit": str(c.get("unit") or attr.get("unit") or "")[:20], "source_key": keys[sid],
                       "quote": quote.strip()[:MAX_QUOTE], "as_of": str(c.get("as_of") or "").strip()[:40] or f"取得日 {today}"}
        count["kept"] += 1
    return cells, count


async def _safe(fn, *args) -> list[dict]:
    try:
        return [r for r in await fn(*args) if isinstance(r, dict)]
    except Exception:  # noqa: BLE001  1 本の失敗で表の段を止めない（外部調査の禁止だけは上で止めている）
        return []


async def fill_entity(entity: dict, attributes: list[dict], query: str, complete: Complete, web_search: Search, fetch: Fetch, today: str) -> dict:
    """1 つの対象の枠を埋める。返す: {cells, sources:[{key,title,url,text}], count, search_calls}。"""
    name = entity["name"]
    attr_names = "・".join(a["name"] for a in attributes)
    queries = [f"{name} 公式 仕様", f"{name} 価格 比較 最新", f"{name} レビュー 評価"][:PER_ENTITY_QUERIES]
    results: list[dict] = list(entity["evidence"])
    for batch in await asyncio.gather(*(_safe(web_search, q, 6) for q in queries)):
        results.extend(batch)
    ranked: list[dict] = []
    seen: set[str] = set()
    for r in sorted(results, key=lambda r: -source_weight(entity, r)):
        k = _src_key(r.get("url", ""))
        if r.get("url") and k not in seen:
            seen.add(k)
            ranked.append(r)
    pages: list[dict] = []
    for r in ranked[:FETCH_PER_ENTITY]:
        try:
            text = await fetch(str(r["url"]), PAGE_CHARS)
        except Exception:  # noqa: BLE001
            text = ""
        if text and len(text) >= 80:
            pages.append({"key": _src_key(r["url"]), "title": str(r.get("title") or r["url"])[:300], "url": str(r["url"]), "text": text, "weight": source_weight(entity, r)})
    out = {"cells": {a["name"]: unknown_cell() for a in attributes}, "sources": [], "count": {"kept": 0, "unknown": len(attributes), "dropped_fabricated": 0},
           "search_calls": len(queries)}
    if not pages:
        return out
    texts = {i: p["text"] for i, p in enumerate(pages, 1)}
    keys = {i: p["key"] for i, p in enumerate(pages, 1)}
    body = "\n\n".join(f"[資料{i}] {p['title']} ({p['url']})\n{p['text'][:PAGE_CHARS]}" for i, p in enumerate(pages, 1))
    try:
        raw = await complete([{"role": "system", "content": EXTRACT_SYSTEM},
                              {"role": "user", "content": f"問い: {query}\n対象: {name}\n項目: {attr_names}\n\n{body}"}], max_tokens=1800)
        raw_cells = _json(raw).get("cells", {})
    except Exception:  # noqa: BLE001
        return out
    cells, count = verify_cells(raw_cells, attributes, texts, keys, today)
    used = {c["source_key"] for c in cells.values() if c["source_key"]}
    out.update(cells=cells, count=count, sources=[p for p in pages if p["key"] in used])
    return out


# ---- 4. 表と評価 ----

def _cell_text(cell: dict, number_of: dict[str, int]) -> str:
    if cell["value"] == UNKNOWN:
        return UNKNOWN
    unit = cell.get("unit") or ""
    value = cell["value"] if (not unit or unit in cell["value"]) else f"{cell['value']} {unit}"
    n = number_of.get(cell["source_key"])
    return f"{value} [{n}]".replace("|", "／") if n else value.replace("|", "／")


def render_markdown(table: dict, number_of: dict[str, int]) -> str:
    """Markdown の表。引用の番号は今の報告の出典の番号（[n]）。"""
    attrs = [a["name"] for a in table["attributes"]]
    head = "| 対象 | " + " | ".join(x["name"] + (f"（{x['unit']}）" if x.get("unit") else "") for x in table["attributes"]) + " |"
    rows = [head, "|" + "---|" * (len(attrs) + 1)]
    for e in table["entities"]:
        cells = table["cells"].get(e, {})
        rows.append(f"| {e} | " + " | ".join(_cell_text(cells.get(a) or unknown_cell(), number_of) for a in attrs) + " |")
    return "\n".join(rows)


ASSESS_SYSTEM = (
    "比較表を基に、用途別のおすすめと、差が出た理由を日本語で書く。表の値だけを根拠にし、「不明」の枠や表に無い事実は使わない。"
    "値を挙げるときは表と同じ出典の番号 [n] を付ける。見出しは使わず、箇条書きと短い段落で 400 字から 900 字。"
)


async def assess(query: str, table: dict, number_of: dict[str, int], complete: Complete) -> str:
    facts = {e: {a: _cell_text(c, number_of) for a, c in cells.items()} for e, cells in table["cells"].items()}
    try:
        text = await complete([{"role": "system", "content": ASSESS_SYSTEM},
                               {"role": "user", "content": f"問い: {query}\n比べ方: " + json.dumps({a["name"]: a["compare"] for a in table["attributes"]}, ensure_ascii=False)
                                + "\n表:\n" + json.dumps(facts, ensure_ascii=False)}], max_tokens=1600)
    except Exception:  # noqa: BLE001
        return ""
    # 表に無い出典の番号を作らない
    valid = set(number_of.values())
    return re.sub(r"\[(\d{1,3})\]", lambda m: m.group(0) if int(m.group(1)) in valid else "", str(text)).strip()


def blocked() -> str:
    """動かさない理由（動かせるなら空）。秘密の会話・外部調査の禁止では動かさない。"""
    from app.security import offline

    if offline.in_confidential_scope() or offline.external_research_blocked():
        return "protected"
    try:
        offline.ensure_external_allowed("比べる（表）の調査")
    except Exception:  # noqa: BLE001  ExternalResearchBlocked・外部調査の許可の確認
        return "protected"
    return ""


async def run_compare(query: str, *, complete: Complete, web_search: Search, page_fetch: Fetch, emit: Emit | None = None,
                      n: int = DEFAULT_N, today: str | None = None) -> dict:
    """比べる段の本体。返す: {skipped_reason, table, sources, entities_stats, assessment_input...}。
    table が None なら表は作れなかった（理由は skipped_reason）。"""
    emit = emit or (lambda *a, **k: None)
    n = clamp_n(n)
    today = today or date.today().isoformat()
    reason = blocked()
    if reason:
        return {"skipped_reason": reason, "table": None, "sources": [], "stats": {}}
    emit("compare_scope", "対象を洗い出す")
    entities, scope, stats = await pick_entities(query, complete, web_search, n, emit)
    if not entities:
        return {"skipped_reason": "no_entities", "table": None, "sources": [], "stats": stats, "scope": scope}
    emit("compare_attrs", f"比べる項目を決める（対象 {len(entities)} 件）", entities=[e["name"] for e in entities])
    attributes = await decide_attributes(query, scope["kind"], complete)
    sem = asyncio.Semaphore(PARALLEL)
    done = 0

    async def one(entity: dict) -> dict:
        nonlocal done
        async with sem:
            res = await fill_entity(entity, attributes, query, complete, web_search, page_fetch, today)
        done += 1
        emit("compare_fill", f"{entity['name']}を調べる（{done}/{len(entities)}）", done=done, total=len(entities))
        return res

    filled = await asyncio.gather(*(one(e) for e in entities))
    cells = {e["name"]: f["cells"] for e, f in zip(entities, filled)}
    sources: dict[str, dict] = {}
    totals = {"kept": 0, "unknown": 0, "dropped_fabricated": 0}
    for f in filled:
        for k in totals:
            totals[k] += f["count"][k]
        for p in f["sources"]:
            sources.setdefault(p["key"], p)
        stats["search_calls"] += f["search_calls"]
    stats.update(totals)
    table = {"entities": [e["name"] for e in entities], "attributes": attributes, "cells": cells}
    return {"skipped_reason": "", "table": table, "sources": list(sources.values()), "stats": stats, "scope": scope}
