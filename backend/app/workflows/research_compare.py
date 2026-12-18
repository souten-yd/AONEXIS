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


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": required, "properties": props}


_STR = {"type": "string"}
SCOPE_SCHEMA = _obj({"kind": {"type": "string", "maxLength": 200}, "queries": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string", "maxLength": 100}}}, ["kind", "queries"])
MERGE_SCHEMA = _obj({"entities": {"type": "array", "maxItems": MAX_N, "items": _obj({
    "name": {"type": "string", "maxLength": 80}, "aliases": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 80}},
    "evidence": {"type": "array", "maxItems": 5, "items": {"type": "integer"}}}, ["name", "aliases", "evidence"])}}, ["entities"])
ATTR_SCHEMA = _obj({"attributes": {"type": "array", "maxItems": MAX_ATTRS, "items": _obj({
    "name": {"type": "string", "maxLength": 40}, "unit": {"type": "string", "maxLength": 20},
    "compare": {"type": "string", "enum": ["higher_better", "lower_better", "neutral", "text"]}}, ["name", "unit", "compare"])},
    "include_date_price": {"type": "boolean"}}, ["attributes", "include_date_price"])
# 項目名は問いごとに変わるので、cells は {attribute, ...} の配列（strict で使える形）。値は照合で検査する
EXTRACT_SCHEMA = _obj({"cells": {"type": "array", "maxItems": MAX_ATTRS, "items": _obj({
    "attribute": {"type": "string", "maxLength": 40}, "value": {"type": "string", "maxLength": 200}, "unit": {"type": "string", "maxLength": 20},
    "source": {"type": "integer"}, "quote": {"type": "string", "maxLength": MAX_QUOTE}, "as_of": {"type": "string", "maxLength": 40}},
    ["attribute", "value", "unit", "source", "quote", "as_of"])}}, ["cells"])
JSON_TOKENS = 4000      # 思考を出すモデルでも JSON が切れない余裕（response_format があれば本番の complete は思考を切る）


async def call_json(complete: Complete, name: str, schema: dict, system: str, user: str, max_tokens: int, errors: list[str] | None = None) -> Any:
    """JSON の返事を得る。response_format（json_schema）を付けて呼ぶ（本番の complete は付いたときだけ思考を切る）。
    空・読めない返事・呼び出しの失敗は最大 2 回再試行する（上流の返事が確率的に空になる: 2026-12-18 本番の試し）。
    再試行では temperature を変え、最後は response_format なしで max_tokens を倍にして呼ぶ。読めなければ None（理由はすべて errors に残す）。"""
    rf = {"type": "json_schema", "name": name, "schema": schema, "strict": True}
    plans = ((None, rf, max_tokens), (0.7, rf, max_tokens), (1.0, None, max_tokens * 2))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for attempt, (temperature, fmt, tokens) in enumerate(plans, 1):
        kwargs: dict[str, Any] = {"max_tokens": tokens, "response_format": fmt}
        if temperature is not None:
            kwargs["temperature"] = temperature
        try:
            try:
                raw = await complete(messages, **kwargs)
            except TypeError:       # temperature を受け取らない complete は、そのまま呼び直す
                kwargs.pop("temperature", None)
                raw = await complete(messages, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if errors is not None:
                errors.append(f"{name}: {attempt} 回目 LLM の呼び出しに失敗（{type(exc).__name__}）")
            continue
        try:
            return _json(raw)
        except ValueError:
            if errors is not None:
                what = "空の返事" if not str(raw or "").strip() else f"JSON を読めませんでした（返事の先頭: {str(raw)[:80]!r}）"
                errors.append(f"{name}: {attempt} 回目 {what}")
    return None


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


MERGE_CHUNK = 12


def _verified(items: list[dict], pool: list[dict], stats: dict, recount: bool = True) -> list[dict]:
    """名寄せの結果を機械で確かめる。実在の根拠: 示した結果に、対象の名前（か別名）が実際に出てくること。無ければ落とす。同じ名前は 1 つに。"""
    out: list[dict] = []
    for item in items:
        name = str(item.get("name") or "").strip()[:80]
        if not name:
            continue
        if recount:
            stats["candidates"] += 1
        aliases = [str(a).strip()[:80] for a in item.get("aliases", []) if str(a).strip()][:5] if isinstance(item.get("aliases"), list) else []
        evidence = []
        for idx in item.get("evidence", []) if isinstance(item.get("evidence"), list) else []:
            if isinstance(idx, dict):          # 2 回目の名寄せで束ねた根拠（結果そのもの）
                evidence.append(idx)
                continue
            try:
                r = pool[int(idx) - 1]
            except (ValueError, TypeError, IndexError):
                continue
            if any(_norm(x) and _norm(x) in _norm(_result_text(r)) for x in (name, *aliases)) and r not in evidence:
                evidence.append(r)
        if not evidence:
            if recount:
                stats["dropped_no_evidence"] += 1
            continue
        same = next((o for o in out if _norm(o["name"]) == _norm(name) or _norm(name) in {_norm(a) for a in o["aliases"]}), None)
        if same:
            same["evidence"] += [r for r in evidence if r not in same["evidence"]]
            same["aliases"] = list(dict.fromkeys([*same["aliases"], *aliases]))[:5]
            continue
        out.append({"name": name, "aliases": aliases, "evidence": evidence})
    return out


def fallback_queries(query: str, seeds: list[str] | None) -> list[str]:
    """LLM が使えないときの検索語。計画の検索語があればそれ、無ければ問いの最初の文を短くした語（問いの全文は検索に向かない）。"""
    out = [str(x).strip()[:100] for x in (seeds or []) if str(x).strip()]
    head = re.split(r"[。\n]", query.strip(), 1)[0]
    head = re.sub(r"(を|で|について)?(比較|比べ)(して|てください|したい).*$", "", head)[:40].strip() or query[:40]
    out += [head, f"{head} 一覧 最新", f"{head} 比較 ランキング"]
    return list(dict.fromkeys(out))


async def pick_entities(query: str, complete: Complete, web_search: Search, n: int, emit: Emit,
                        seeds: list[str] | None = None) -> tuple[list[dict], dict, dict]:
    """対象の候補を返す。(entities, scope, stats)。entities の各要素: {name, aliases, evidence:[結果 dict]}。根拠の無い候補は落とす。
    stats["errors"] に失敗の理由（JSON を読めなかった等）を残す。"""
    stats: dict[str, Any] = {"candidates": 0, "dropped_no_evidence": 0, "search_calls": 0, "errors": []}
    scope = await call_json(complete, "compare_scope", SCOPE_SCHEMA, SCOPE_SYSTEM, query, JSON_TOKENS, stats["errors"])
    kind, queries = query[:200], []
    if isinstance(scope, dict):
        kind = str(scope.get("kind") or query)[:200]
        queries = [str(x)[:100] for x in scope.get("queries", []) if isinstance(x, str) and x.strip()]
    queries = list(dict.fromkeys(queries))[:SCOPE_QUERIES[1]]
    for extra in fallback_queries(query, seeds):    # 3 本に満たなければ補う
        if len(queries) >= SCOPE_QUERIES[0]:
            break
        if extra not in queries:
            queries.append(extra)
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
        stats["errors"].append("検索結果が 0 件でした")
        return [], {"kind": kind, "queries": queries}, stats
    # 名寄せは 12 行ずつに分け（1 回の空・長い入力で全体が 0 件にならないように）、候補を合わせてもう一度名寄せする
    sem = asyncio.Semaphore(PARALLEL)

    async def merge_chunk(start: int) -> list[dict]:
        part = pool[start:start + MERGE_CHUNK]
        listing = "\n".join(f"[{start + i}] {str(r.get('title') or '')[:120]} | {str(r.get('snippet') or '')[:220]}" for i, r in enumerate(part, 1))
        async with sem:
            data = await call_json(complete, "compare_entities", MERGE_SCHEMA, MERGE_SYSTEM.replace("N 件", f"{n} 件"),
                                   f"問い: {query}\n対象の種類: {kind}\n\n検索結果:\n{listing}", JSON_TOKENS, stats["errors"])
        items = data.get("entities", []) if isinstance(data, dict) else []
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    raw_items: list[dict] = [x for part in await asyncio.gather(*(merge_chunk(i) for i in range(0, len(pool), MERGE_CHUNK))) for x in part]
    merged = _verified(raw_items, pool, stats)
    stats["chunk_candidates"] = len(merged)
    out = merged
    if len(merged) > 1:         # 合わせてもう一度名寄せ（表記ゆれの統合と上位 N 件）。失敗しても合わせた結果を使う
        listing = "\n".join(f"[{i}] {e['name']}（別名: {'・'.join(e['aliases']) or '-'}）根拠 {len(e['evidence'])} 件" for i, e in enumerate(merged, 1))
        data = await call_json(complete, "compare_entities", MERGE_SCHEMA, MERGE2_SYSTEM.replace("N 件", f"{n} 件"),
                               f"問い: {query}\n対象の種類: {kind}\n\n候補:\n{listing}", JSON_TOKENS, stats["errors"])
        picked = []
        for item in (data.get("entities", []) if isinstance(data, dict) and isinstance(data.get("entities"), list) else []):
            ids = [int(i) for i in item.get("evidence", []) if isinstance(i, int) and 1 <= i <= len(merged)] if isinstance(item, dict) else []
            if ids:
                group = [merged[i - 1] for i in ids]
                ev = [r for g in group for r in g["evidence"]]
                picked.append({"name": str(item.get("name") or group[0]["name"]).strip()[:80] or group[0]["name"],
                               "aliases": list(dict.fromkeys(a for g in group for a in [g["name"], *g["aliases"]]))[:5],
                               "evidence": [r for i, r in enumerate(ev) if r not in ev[:i]]})
        picked = _verified(picked, pool, stats, recount=False)
        if picked:
            out = picked
        else:
            stats["errors"].append("compare_entities: 2 回目の名寄せが使えなかったため、分けた結果をそのまま使います")
    out = sorted(out, key=lambda e: -len(e["evidence"]))[:n] if out is merged else out[:n]
    if not out and not stats["errors"]:
        stats["errors"].append(f"対象の候補 {stats['candidates']} 件のうち、根拠のあるものが 0 件でした")
    return out, {"kind": kind, "queries": queries}, stats


# ---- 2. 項目の決定 ----

MERGE2_SYSTEM = (
    "候補の一覧から、問いが比べるべき対象を名寄せして最大 N 件に絞る（同じ物・別名は 1 つにまとめ、重要度の高い順）。"
    "各対象に、まとめた候補の番号を evidence に入れる（一覧の番号だけ）。"
    'JSON だけ: {"entities":[{"name":"対象名","aliases":[],"evidence":[1,2]}]}'
)
ATTR_SYSTEM = (
    f"比べる問いに対して、全対象に共通して比べる項目を {MIN_ATTRS}〜{MAX_ATTRS} 個決める。"
    '各項目: name（短く）・unit（単位。無ければ空）・compare（higher_better=大きいほど良い・lower_better=小さいほど良い・neutral・text=文章で比べる）。'
    "発表日・年式と価格は、問いに合うなら必ず含める。JSON だけ: "
    '{"attributes":[{"name":"","unit":"","compare":"higher_better"}],"include_date_price":true}'
)
_DATE_RE = re.compile(r"発表|発売|年式|release|発売日")
_PRICE_RE = re.compile(r"価格|値段|price|円")
COMPARES = ("higher_better", "lower_better", "neutral", "text")


async def decide_attributes(query: str, kind: str, complete: Complete, errors: list[str] | None = None) -> list[dict]:
    data = await call_json(complete, "compare_attributes", ATTR_SCHEMA, ATTR_SYSTEM, f"問い: {query}\n対象の種類: {kind}", JSON_TOKENS, errors)
    attrs: list[dict] = []
    include = True
    try:
        include = data.get("include_date_price", True) is not False  # data が None なら AttributeError で下の except へ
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
    "本文に無い項目は value を空文字にする（source は 0）。同じ対象の最新の主力機種の値を使い、型番が違う値を混ぜない。"
    'JSON だけ: {"cells":[{"attribute":"項目名","value":"","unit":"","source":1,"quote":"","as_of":""}]}'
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
           "search_calls": len(queries), "errors": []}
    if not pages:
        out["errors"].append(f"{name}: 本文を取得できた資料がありません")
        return out
    texts = {i: p["text"] for i, p in enumerate(pages, 1)}
    keys = {i: p["key"] for i, p in enumerate(pages, 1)}
    body = "\n\n".join(f"[資料{i}] {p['title']} ({p['url']})\n{p['text'][:PAGE_CHARS]}" for i, p in enumerate(pages, 1))
    errors: list[str] = []
    data = await call_json(complete, "compare_extract", EXTRACT_SCHEMA, EXTRACT_SYSTEM,
                           f"問い: {query}\n対象: {name}\n項目: {attr_names}\n\n{body}", JSON_TOKENS, errors)
    out["errors"] = [f"{name}: {e}" for e in errors]
    if not isinstance(data, dict):
        return out
    cells_in = data.get("cells", [])
    raw_cells = ({str(c.get("attribute")): c for c in cells_in if isinstance(c, dict)} if isinstance(cells_in, list) else cells_in)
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
                                + "\n表:\n" + json.dumps(facts, ensure_ascii=False)}], max_tokens=JSON_TOKENS + 2000)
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
                      n: int = DEFAULT_N, today: str | None = None, seed_queries: list[str] | None = None) -> dict:
    """比べる段の本体。返す: {skipped_reason, table, sources, entities_stats, assessment_input...}。
    table が None なら表は作れなかった（理由は skipped_reason）。"""
    emit = emit or (lambda *a, **k: None)
    n = clamp_n(n)
    today = today or date.today().isoformat()
    reason = blocked()
    if reason:
        return {"skipped_reason": reason, "table": None, "sources": [], "stats": {}}
    emit("compare_scope", "対象を洗い出す")
    entities, scope, stats = await pick_entities(query, complete, web_search, n, emit, seed_queries)
    if not entities:
        return {"skipped_reason": "no_entities", "table": None, "sources": [], "stats": stats, "scope": scope}
    emit("compare_attrs", f"比べる項目を決める（対象 {len(entities)} 件）", entities=[e["name"] for e in entities])
    attributes = await decide_attributes(query, scope["kind"], complete, stats["errors"])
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
        stats["errors"].extend(f.get("errors", []))
    stats["errors"] = stats["errors"][:30]
    stats.update(totals)
    table = {"entities": [e["name"] for e in entities], "attributes": attributes, "cells": cells}
    return {"skipped_reason": "", "table": table, "sources": list(sources.values()), "stats": stats, "scope": scope}
