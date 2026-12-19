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

from app.workflows.research_llm import JSON_TOKENS, call_json, obj, parse_json  # noqa: F401  共通の部品（ほかの段・試験もここから使う）
from app.workflows.source_url import canonical_url

STYLES = ("survey", "compare")
DEFAULT_N, MIN_N, MAX_N = 8, 2, 15
MIN_ATTRS, MAX_ATTRS = 5, 10
SCOPE_QUERIES = (3, 5)           # 洗い出しの検索の本数（下限・上限）
PER_ENTITY_QUERIES = 3
FETCH_PER_ENTITY = 3
PAGE_CHARS = 6000
PARALLEL = 4
UNKNOWN = "不明"
# 一般の Web の検索エンジン（ニュース・学術を含めない）。2026-12-18 実測: 既定の general は duckduckgo（CAPTCHA・時間切れ）と google cse
# （Google の上限で「Suspended: too many requests」）だけで、止まると 0 件になる。bing・yahoo は名指しすれば止まらず、持ち主の公式ページが出た。
GENERAL_ENGINES = "bing,yahoo"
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


def unknown_cell(note: str = "") -> dict:
    """値の無い枠。note は「なぜ不明か」（資料が取れなかった・資料に記述なし・抜き書きが本文と合わず不採用、など）。空なら note の鍵は付けない。"""
    cell = {"value": UNKNOWN, "unit": "", "source_key": "", "quote": "", "as_of": ""}
    if note:
        cell["note"] = note
    return cell


NOTE_NO_PAGES = "本文を取得できた資料がありません"
NOTE_NOT_STATED = "取得した資料に記述なし"
NOTE_NOT_VERIFIED = "抜き書きが本文と照合できず不採用"


# ---- 名指しの対象（問いが挙げた物は必ず行にする） ----

_NAMED_SPLIT = re.compile(r"[・、,，/／]|\s+(?:や|と|、)\s+")
_NAMED_TAIL = re.compile(r"(など|等|その他|ほか|他|\.\.\.|…)+$")


def named_in_query(query: str, names: Any) -> list[str]:
    """LLM が「問いに名前が書かれている」と挙げた対象のうち、問いの文に実際に書かれているものだけ（作り話・言い換えを外す）。順は挙げた順で重複なし。"""
    nq = _norm(query)
    out: list[str] = []
    for x in names if isinstance(names, list) else []:
        name = str(x or "").strip()[:80]
        if name and _norm(name) in nq and _norm(name) not in {_norm(o) for o in out}:
            out.append(name)
    return out[:MAX_N]


def guess_named(query: str) -> list[str]:
    """LLM が使えないときの規則: 問いの括弧の中に「・」「、」で並んだ名前（「（A・B・C など）」）を拾う。"""
    for m in re.finditer(r"[（(]([^（）()]{3,160})[）)]", str(query or "")):
        parts = [_NAMED_TAIL.sub("", p.strip()).strip() for p in _NAMED_SPLIT.split(m.group(1))]
        parts = [p for p in parts if 1 < len(p) <= 40 and not re.search(r"[。:：]", p)]
        if len(parts) >= 2:
            return list(dict.fromkeys(parts))[:MAX_N]
    return []


def _same_entity(name: str, e: dict) -> bool:
    """行の対象 e が、問いの名指し name に当たるか（表記ゆれ・「pgvector（PostgreSQL 拡張）」のような補足つきも含む）。"""
    n = _norm(name)
    cands = [_norm(e["name"]), *[_norm(a) for a in e.get("aliases", [])]]
    return bool(n) and any(c and (c == n or n in c or (len(c) >= 3 and c in n)) for c in cands)


def ensure_named(entities: list[dict], named: list[str], pool: list[dict], n: int) -> list[dict]:
    """名指しの対象を必ず行に入れ（先頭に並べ）、残りの枠を洗い出した対象で埋める。名指しが洗い出しに無ければ、検索結果に名前が出るものを根拠に足す
    （問いに書かれていること自体が実在の根拠。根拠の検索結果が無くても行は作る）。"""
    front: list[dict] = []
    rest = list(entities)
    for name in named:
        hit = next((e for e in rest if _same_entity(name, e)), None)
        if hit:
            rest.remove(hit)
            hit["named"] = True
            front.append(hit)
        elif not any(_same_entity(name, e) for e in front):
            ev = [r for r in pool if _norm(name) in _norm(_result_text(r))][:5]
            front.append({"name": name, "aliases": [], "evidence": ev, "named": True})
    return (front + rest)[:max(n, len(front))]


_json = parse_json
_obj = obj


_STR = {"type": "string"}
SCOPE_SCHEMA = _obj({"kind": {"type": "string", "maxLength": 200}, "unit": {"type": "string", "maxLength": 80}, "unit_reason": {"type": "string", "maxLength": 200},
                     "constraint": {"type": "string", "maxLength": 100}, "paired": {"type": "boolean"}, "one_per_parent": {"type": "boolean"},
                     "named": {"type": "array", "maxItems": MAX_N, "items": {"type": "string", "maxLength": 80}},
                     "queries": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string", "maxLength": 100}}},
                    ["kind", "unit", "unit_reason", "constraint", "paired", "one_per_parent", "named", "queries"])
NEWQ_SCHEMA = _obj({"queries": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 100}}}, ["queries"])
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
# ---- 資料の扱い ----

def _src_key(url: str) -> str:
    return canonical_url(str(url or "")) or str(url or "")


def _host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").casefold()


MEDIA_HOSTS = ("my-best.com", "kakakumag.com", "kakaku.com", "mybest", "note.com", "hatena", "youtube.com", "wikipedia.org", "ameblo.jp", "twitter.com",
               "x.com", "5ch", "price.com", "yahoo.co.jp", "amazon.", "rakuten.", "yodobashi.com", "biccamera.com", "joshin.co.jp", "nojima.co.jp",
               "blog", "news", "matome", "kaden", "navi")
PRICE_HOSTS = ("kakaku.com", "price.com", "amazon.", "rakuten.", "yodobashi.com", "biccamera.com", "joshin.co.jp", "yahoo.co.jp")
REVIEW_WORDS = ("レビュー", "review", "評価", "口コミ", "比較")
OFFICIAL_WORDS = ("公式", "official", "製品情報", "仕様", "specification", "spec")


# 種類を問わず原典になりやすいホスト（政府・国際機関・大学・論文の置き場）。分野の決め打ちではなく、ホスト名の型だけで見る
PRIMARY_HOST_RE = re.compile(r"(\.gov(\.[a-z]{2})?|\.go\.[a-z]{2}|\.lg\.jp|\.europa\.eu|\.int|\.edu|\.ac\.[a-z]{2})$|^(arxiv\.org|doi\.org|eur-lex\.europa\.eu|github\.com|openalex\.org)$")


def domain_host(domain: str) -> str:
    """LLM が挙げた原典の場所（host か host/path）から host だけ取り出す。形が違えば空。"""
    d = re.sub(r"^https?://", "", str(domain or "").strip().casefold()).split("/")[0].strip(".")
    return d if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d) else ""


def is_owner_host(host: str, official: list[str]) -> bool:
    """持ち主の域名（サブドメインを含む）に当たるホストか。"""
    host = str(host or "").casefold()
    return bool(host) and any(host == h or host.endswith("." + h) for h in map(domain_host, official) if h)


def is_official_host(host: str, official: list[str]) -> bool:
    """原典のホストか: 持ち主の域名に当たる、または政府・論文など原典の型のホスト。"""
    return is_owner_host(host, official) or PRIMARY_HOST_RE.search(str(host or "").casefold()) is not None


def is_owner_url(url: str, official: list[str]) -> bool:
    """持ち主の場所（host か host/path）に当たる URL か。path を挙げた持ち主（github.com/org/repo など）は path の前方一致も見る
    （host だけだと github.com の無関係なリポジトリ・論文まで持ち主扱いになる）。"""
    parts = urlsplit(str(url or ""))
    host, path = (parts.hostname or "").casefold(), (parts.path or "/").casefold()
    for d in official:
        h = domain_host(d)
        if not h or not (host == h or host.endswith("." + h)):
            continue
        want = re.sub(r"^https?://", "", str(d).strip().casefold()).partition("/")[2].strip("/")
        if not want or path.strip("/").startswith(want):
            return True
    return False


def source_weight(entity: dict, result: dict) -> int:
    """持ち主の場所(5)・原典のホスト(4)・公式の仕様ページ(3)・価格の比較(2)・レビュー(1)・その他(0) の順に重みを付ける。
    持ち主を原典の型のホスト（arXiv・GitHub 全体など）より先にする（2026-12-19 実測: 洗い出しの検索で拾った無関係の論文が同じ重みで先に並び、
    原典の 2 枠を使い切って持ち主の公式ページを 1 つも読まなかった）。"""
    url, host = str(result.get("url") or ""), _host(result.get("url"))
    text = f"{result.get('title') or ''} {result.get('snippet') or ''}".casefold()
    if is_owner_url(url, entity.get("official") or []):
        return 5
    if is_official_host(host, entity.get("official") or []):
        return 4
    names = [_norm(x) for x in [entity.get("name", ""), *entity.get("aliases", [])] if len(_norm(x)) >= 2]
    ascii_tokens = [t for t in (re.sub(r"[^a-z0-9]", "", x) for x in names) if len(t) >= 3]
    # 公式: ホスト名に対象の英字名が入る、または「公式・仕様」の語と対象名が同じ題・要約に出る
    media = any(h in host for h in MEDIA_HOSTS)
    maker = maker_of(entity.get("name", ""))
    if any(t in host.replace("-", "").replace(".", "") for t in ascii_tokens) or (
            not media and maker and maker in _norm(text) and (any(w in text for w in OFFICIAL_WORDS) or "/product" in url or "/lineup" in url or "/spec" in url)):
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
    "比べる問いから、表の「行」にする並べる単位を決める。単位は問いから決める（例: 会社・製品の系列・機種・国・手法・論文・ソフトウェア・政策・時代）。"
    "unit=単位の名前、unit_reason=なぜその単位かの 1 文、constraint=問いにある絞り（「最新」「主力」「2020 年以降」など。無ければ空）。"
    "paired=行の名前が「親の名 子の名」の組（会社名とシリーズ名など）なら true。one_per_parent=親ごとに 1 行にしたい（各社の主力 1 つなど）なら true。"
    "単位が国・手法・論文・政策などで組でなければ paired=false。"
    "named=問いの文に名前が書かれている行の対象（「A・B・C など」の A・B・C。「など」の前に挙がった物は全部。問いの表記のまま。無ければ空）。"
    "queries は短い検索語（各 40 字以内）3〜5 本。JSON だけを返す。"
    '{"kind":"並べる対象の種類","unit":"","unit_reason":"","constraint":"","paired":false,"one_per_parent":false,"named":["名前"],"queries":["検索語"]}'
)
MERGE_SYSTEM = (
    "検索結果の一覧から、問いが比べるべき対象（行の単位は与える）を名寄せして挙げる（同じ物の表記ゆれ・別名は 1 つにする）。"
    "各対象に、その実在を示す検索結果の番号 evidence（1 つ以上）を必ず付ける。番号は与えた一覧にある物だけ。一覧に根拠が無い物は挙げない。"
    "問いの絞り（最新・主力など）があれば合う物だけにする。"
    "名前の形は指示に従う（組なら「親の名 子の名」で、親の名は 1 語で先頭。他の親の子の名を付けない。親と子の名は同じ検索結果に一緒に出てくる物だけ）。"
    '重要度（規模・知名度・問いへの合致）の高い順に最大 N 件。JSON だけ: {"entities":[{"name":"対象名","aliases":["別名"],"evidence":[1,2]}]}'
)
NEWQ_SYSTEM = (
    "表に並べる対象を探している。すでに見つけた対象の一覧を見て、まだ出ていない対象を見つけるための新しい検索語を 3 本出す"
    "（各 40 字以内。すでに使った検索語と違う切り口で）。JSON だけ: "
    '{"queries":["検索語"]}'
)
MAX_DISCOVERY_ROUNDS = 3
MERGE_CHUNK = 12


def maker_of(name: str) -> str:
    """名前の先頭の 1 語（組の名前なら親の名）。"""
    return _norm(str(name).split()[0]) if str(name).split() else ""


def _named_in(name: str, aliases: list[str], result: dict, paired: bool = False) -> bool:
    """対象の名前が検索結果に実在するか。組（paired）は、親の名と子の名の両方が同じ結果の題・要約に一緒に出ること
    （他の親の子の名をくっつけた組・架空の組を落とす）。組でなければ名前の一致（別名でも可）。"""
    text = _norm(_result_text(result))
    parts = [_norm(x) for x in str(name).split() if _norm(x)]
    if paired and parts and all(x in text for x in parts):
        return True
    if not paired and _norm(name) and _norm(name) in text:
        return True
    return any(_norm(a) and _norm(a) in text for a in aliases)


def dedupe_parents(entities: list[dict]) -> list[dict]:
    """親ごとに 1 行にする（親の名が同じ行をまとめる。根拠の多い方を残し、別名と根拠を足す）。"""
    out: list[dict] = []
    for e in entities:
        m = maker_of(e["name"])
        same = next((o for o in out if m and maker_of(o["name"]) == m), None)
        if not same:
            out.append(e)
            continue
        keep, drop = (e, same) if len(e["evidence"]) > len(same["evidence"]) else (same, e)
        keep["aliases"] = list(dict.fromkeys([*keep["aliases"], drop["name"], *drop["aliases"]]))[:5]
        keep["evidence"] = keep["evidence"] + [r for r in drop["evidence"] if r not in keep["evidence"]]
        out[out.index(same)] = keep
    return out


def _verified(items: list[dict], pool: list[dict], stats: dict, recount: bool = True, paired: bool = False) -> list[dict]:
    """名寄せの結果を機械で確かめる。実在の根拠: 示した結果に、対象の名前が実際に出てくること。無ければ落とす。同じ名前は 1 つに。"""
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
            if _named_in(name, aliases, r, paired) and r not in evidence:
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
                        seeds: list[str] | None = None, assumptions: list[str] | None = None) -> tuple[list[dict], dict, dict]:
    """対象を洗い出す。(entities, scope, stats)。行の単位は問いから LLM が決める（scope に単位・理由・絞りを残す）。
    検索→名寄せを、新しい対象が増えなくなる（飽和）か上限 n 件か MAX_DISCOVERY_ROUNDS 回まで繰り返す。
    根拠（示した結果に名前が実在）の無い候補は落とす。stats に errors・rounds・saturated・new_per_round を残す。"""
    stats: dict[str, Any] = {"candidates": 0, "dropped_no_evidence": 0, "search_calls": 0, "errors": [], "rounds": 0, "new_per_round": [],
                             "saturated": False, "stopped_by": ""}
    scope = await call_json(complete, "compare_scope", SCOPE_SCHEMA, SCOPE_SYSTEM, query + (("\n依頼の前提・条件（constraint と検索語の絞りに反映する）: " + " / ".join(assumptions[:4])) if assumptions else ""), JSON_TOKENS, stats["errors"])
    info = {"kind": query[:200], "unit": "", "unit_reason": "", "constraint": "", "paired": False, "one_per_parent": False, "queries": [], "named": []}
    if isinstance(scope, dict):
        for k in ("kind", "unit", "unit_reason", "constraint"):
            info[k] = str(scope.get(k) or info[k])[:200]
        info["paired"] = scope.get("paired") is True
        info["one_per_parent"] = info["paired"] and scope.get("one_per_parent") is True
        info["queries"] = [str(x)[:100] for x in scope.get("queries", []) if isinstance(x, str) and x.strip()]
        info["named"] = named_in_query(query, scope.get("named"))
    info["named"] = info.get("named") or guess_named(query)      # LLM が挙げなければ（使えなければ）括弧の中の並びを規則で拾う
    named = info["named"]
    n = max(n, min(len(named), MAX_N))                           # 名指しの数が上限より多くても、名指しは全部行にする
    paired, kind = info["paired"], info["kind"]
    unit_note = f"行の単位: {info['unit'] or '（問いから判断）'}。絞り: {info['constraint'] or 'なし'}。名前の形: " + ("「親の名 子の名」の組" if paired else "対象の名前だけ")
    queries = list(dict.fromkeys(info["queries"]))[:SCOPE_QUERIES[1]]
    for extra in fallback_queries(query, seeds):    # 3 本に満たなければ補う
        if len(queries) >= SCOPE_QUERIES[0]:
            break
        if extra not in queries:
            queries.append(extra)
    for nm in named:             # 名指しの対象は、それぞれを名指しで探す検索を必ず 1 本入れる（洗い出しの検索に名前が無ければ補う）
        if not any(_norm(nm) in _norm(q) for q in queries):
            queries.append(f"{nm} 公式 概要"[:100])
    used_queries = list(queries)
    pool: list[dict] = []
    seen: set[str] = set()
    entities: list[dict] = []
    sem = asyncio.Semaphore(PARALLEL)

    async def merge_chunk(start: int, end: int) -> list[dict]:
        part = pool[start:end]
        listing = "\n".join(f"[{start + i}] {str(r.get('title') or '')[:120]} | {str(r.get('snippet') or '')[:220]}" for i, r in enumerate(part, 1))
        async with sem:
            data = await call_json(complete, "compare_entities", MERGE_SCHEMA, MERGE_SYSTEM.replace("N 件", f"{n} 件"),
                                   f"問い: {query}\n対象の種類: {kind}\n{unit_note}\n\n検索結果:\n{listing}", JSON_TOKENS, stats["errors"])
        items = data.get("entities", []) if isinstance(data, dict) else []
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    for round_no in range(1, MAX_DISCOVERY_ROUNDS + 1):
        stats["rounds"] = round_no
        start = len(pool)
        async def search(q: str) -> list[dict]:
            try:
                got = [r for r in await web_search(q, 8) if isinstance(r, dict)]
            except Exception as exc:  # noqa: BLE001  1 本の失敗で止めない。理由は残す
                stats["errors"].append(f"検索「{q[:40]}」に失敗（{type(exc).__name__}）")
                return []
            if not got:
                stats["errors"].append(f"検索「{q[:40]}」は 0 件")
            return got

        for batch in await asyncio.gather(*(search(q) for q in queries)):
            stats["search_calls"] += 1
            for r in batch:
                key = _src_key(r.get("url", "")) or _norm(r.get("title", ""))
                if key and key not in seen and (r.get("url") or r.get("title")):
                    seen.add(key)
                    pool.append(r)
        pool = pool[:80]
        if len(pool) <= start:
            if round_no == 1:
                stats["errors"].append("検索結果が 0 件でした")
            stats["new_per_round"].append(0)
            stats["saturated"], stats["stopped_by"] = round_no > 1, "no_new_results"
            break
        # 新しい結果だけを 12 行ずつに分けて名寄せ（1 回の空・長い入力で全体が 0 件にならないように）
        parts = await asyncio.gather(*(merge_chunk(i, min(i + MERGE_CHUNK, len(pool))) for i in range(start, len(pool), MERGE_CHUNK)))
        found = _verified([x for part in parts for x in part], pool, stats, paired=paired)
        before = len(entities)
        merged = _verified([*entities, *found], pool, stats, recount=False, paired=paired)
        if info["one_per_parent"]:
            merged = dedupe_parents(merged)
        entities = merged
        new = len(entities) - before
        stats["new_per_round"].append(new)
        emit("compare_scope", f"対象を洗い出す（{round_no} 回目: 新しい対象 {new} 件・計 {len(entities)} 件）")
        if len(entities) >= n:
            stats["stopped_by"] = "max_n"
            break
        if round_no > 1 and new == 0:                  # 新しい検索で新しい対象が増えなくなった
            stats["saturated"], stats["stopped_by"] = True, "saturated"
            break
        if round_no == MAX_DISCOVERY_ROUNDS:
            stats["stopped_by"] = "max_rounds"
            break
        more = await call_json(complete, "compare_newqueries", NEWQ_SCHEMA, NEWQ_SYSTEM,
                               f"問い: {query}\n{unit_note}\n見つけた対象: {'・'.join(e['name'] for e in entities) or 'まだ無い'}\nすでに使った検索語: {' / '.join(used_queries[-8:])}",
                               JSON_TOKENS, stats["errors"])
        queries = [str(x)[:100] for x in (more.get("queries", []) if isinstance(more, dict) else []) if isinstance(x, str) and x.strip() and x not in used_queries][:3]
        if not queries:                                  # 新しい検索語を作れなければ、問いの言い換えで 1 回だけ広げる
            queries = [q for q in [f"{fallback_queries(query, None)[0]} {w}" for w in ("一覧", "主要 比較", "最新 動向")] if q not in used_queries][:3]
        used_queries.extend(queries)
    stats["chunk_candidates"] = len(entities)
    if len(entities) > 1:         # 合わせてもう一度名寄せ（表記ゆれの統合と上位 N 件）。失敗しても合わせた結果を使う
        listing = "\n".join(f"[{i}] {e['name']}（別名: {'・'.join(e['aliases']) or '-'}）根拠 {len(e['evidence'])} 件" for i, e in enumerate(entities, 1))
        data = await call_json(complete, "compare_entities", MERGE_SCHEMA, MERGE2_SYSTEM.replace("N 件", f"{n} 件"),
                               f"問い: {query}\n対象の種類: {kind}\n{unit_note}\n\n候補:\n{listing}", JSON_TOKENS, stats["errors"])
        picked = []
        for item in (data.get("entities", []) if isinstance(data, dict) and isinstance(data.get("entities"), list) else []):
            ids = [int(i) for i in item.get("evidence", []) if isinstance(i, int) and 1 <= i <= len(entities)] if isinstance(item, dict) else []
            if ids:
                group = [entities[i - 1] for i in ids]
                ev = [r for g in group for r in g["evidence"]]
                picked.append({"name": str(item.get("name") or group[0]["name"]).strip()[:80] or group[0]["name"],
                               "aliases": list(dict.fromkeys(a for g in group for a in [g["name"], *g["aliases"]]))[:5],
                               "evidence": [r for i, r in enumerate(ev) if r not in ev[:i]]})
        picked = _verified(picked, pool, stats, recount=False, paired=paired)
        if picked:
            entities = dedupe_parents(picked) if info["one_per_parent"] else picked
        else:
            stats["errors"].append("compare_entities: 2 回目の名寄せが使えなかったため、分けた結果をそのまま使います")
            entities = sorted(entities, key=lambda e: -len(e["evidence"]))
    entities = ensure_named(entities, named, pool, n) if named else entities[:n]
    stats["named"] = named
    stats["named_without_evidence"] = [e["name"] for e in entities if e.get("named") and not e["evidence"]]
    if not entities and not stats["errors"]:
        stats["errors"].append(f"対象の候補 {stats['candidates']} 件のうち、根拠のあるものが 0 件でした")
    info["queries"] = used_queries
    return entities, info, stats


# ---- 2. 項目の決定 ----

MERGE2_SYSTEM = (
    "候補の一覧から、問いが比べるべき対象を名寄せして最大 N 件に絞る（同じ物・別名は 1 つにまとめ、重要度の高い順）。"
    "各対象に、まとめた候補の番号を evidence に入れる（一覧の番号だけ）。"
    'JSON だけ: {"entities":[{"name":"対象名","aliases":[],"evidence":[1,2]}]}'
)
ATTR_SYSTEM = (
    f"比べる問いに対して、全対象に共通して比べる項目を決める。問いが挙げた項目を最優先で入れ、足りなければ他の項目を足して {MIN_ATTRS}〜7 個にする（多すぎると不明が増える）。"
    '各項目: name（短く）・unit（単位。無ければ空）・compare（higher_better=大きいほど良い・lower_better=小さいほど良い・neutral・text=文章で比べる）。'
    "発表日・年式と価格は、製品・サービスの比較で問いに合うなら必ず含める（include_date_price を true。製品でなければ false）。対象の名前から分かる項目（名前・親の名・系列名）は入れない。"
    "公式ページ・一次資料・解説に載っていて値を抜ける項目に限る（実測しないと分からない項目・使い方で変わる項目は避ける）。JSON だけ: "
    '{"attributes":[{"name":"","unit":"","compare":"higher_better"}],"include_date_price":true}'
)
_DATE_RE = re.compile(r"発表|発売|年式|release|発売日|リリース|公開日|最新版|バージョン")   # 「最新版」「リリース日」と「発表日・年式」が二重に並んだ（2026-12-19 実走）
_PRICE_RE = re.compile(r"価格|値段|price|円")
COMPARES = ("higher_better", "lower_better", "neutral", "text")


async def decide_attributes(query: str, kind: str, complete: Complete, errors: list[str] | None = None, unit: str = "", criteria: list[str] | None = None) -> list[dict]:
    note = ("\n依頼者が気にしていそうな判断の基準（項目の候補。値を抜けるものだけ採る）: " + " / ".join(criteria[:6])) if criteria else ""
    data = await call_json(complete, "compare_attributes", ATTR_SCHEMA, ATTR_SYSTEM, f"問い: {query}\n対象の種類: {kind}\n行の単位: {unit or '（問いから判断）'}{note}", JSON_TOKENS, errors)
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


# ---- 2b. 原典の持ち主の特定（種類を問わない汎用の規則） ----

SOURCE_TYPES = ("product", "law", "paper", "software", "other")
OWNER_SCHEMA = _obj({"items": {"type": "array", "maxItems": MAX_N, "items": _obj({
    "name": {"type": "string", "maxLength": 80}, "owner": {"type": "string", "maxLength": 80},
    "domains": {"type": "array", "maxItems": 2, "items": {"type": "string", "maxLength": 80}},
    "type": {"type": "string", "enum": list(SOURCE_TYPES)},
    "paper_query": {"type": "string", "maxLength": 100},
    "terms": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 30}}}, ["name", "owner", "domains", "type", "paper_query", "terms"])}}, ["items"])
OWNER_SYSTEM = (
    "表に並べる各対象について、その事実を最も確かに載せている原典（一次資料）の持ち主と、その公式サイトのドメインを答える。"
    "型の考え方: 製品・サービス=作った会社の公式サイト／法令・制度=制定した政府・規制当局・官報／論文・研究=出版元・arXiv・DOI の置き場／"
    "ソフトウェア・規格=公式の文書サイトか github.com の公式の組織。報道・比較サイト・販売店・個人のブログは原典ではない。"
    "owner=持ち主の名前、domains=ドメイン（host か host/path・最大 2 個・https:// は付けない。知らない・自信が無いときは空配列。作らない）、"
    "type=product|law|paper|software|other。方式・手法・理論・現象のように特定の持ち主が無い対象は type=paper（原典は論文）にし、domains は空にする。"
    "paper_query=type が paper のとき、論文の検索（arXiv・OpenAlex）に使う英語の検索語（対象と問いの分野を含め 8 語以内）。それ以外は空。"
    "terms=原典の本文に出る言語（英語の原典なら英語）での、与えた比べる項目に当たる語や言い回し（各 1〜3 語・最大 10 個。長い原典から該当箇所を探すのに使う。原典が日本語なら項目名のままでよい）。対象の名前は与えた通りに name へ写す。"
    'JSON だけ: {"items":[{"name":"","owner":"","domains":[""],"type":"product","paper_query":"","terms":[""]}]}'
)


async def resolve_owners(query: str, entities: list[dict], kind: str, complete: Complete, errors: list[str], attributes: list[dict] | None = None) -> dict:
    """対象ごとに原典の持ち主・ドメイン・種類を決め、entity["official"]・["owner"]・["source_type"] に入れる（1 回の LLM 呼び出し）。
    ドメインは LLM の推定にすぎない。当たっているかは、そのドメインに絞った検索（site:）に結果が返るかで fill_entity が確かめる。"""
    stats = {"resolved": 0, "with_domain": 0}
    listing = "\n".join(f"- {e['name']}" for e in entities)
    data = await call_json(complete, "compare_owner", OWNER_SCHEMA, OWNER_SYSTEM, f"問い: {query}\n対象の種類: {kind}\n比べる項目: {'・'.join(a['name'] for a in attributes or [])}\n対象:\n{listing}", JSON_TOKENS, errors)
    by_name = {_norm(str(i.get("name"))): i for i in (data.get("items", []) if isinstance(data, dict) and isinstance(data.get("items"), list) else []) if isinstance(i, dict)}
    for e in entities:
        item = by_name.get(_norm(e["name"]))
        e.setdefault("official", [])
        if not item:
            continue
        stats["resolved"] += 1
        e["owner"] = str(item.get("owner") or "")[:80]
        e["source_type"] = item.get("type") if item.get("type") in SOURCE_TYPES else "other"
        e["paper_query"] = str(item.get("paper_query") or "").strip()[:100]
        e["terms"] = [str(t)[:30] for t in item.get("terms", []) if isinstance(t, str) and t.strip()][:10]
        e["official"] = list(dict.fromkeys(d.strip().casefold() for d in item.get("domains", []) if isinstance(d, str) and domain_host(d)))[:2]
        stats["with_domain"] += bool(e["official"])
    return stats


# ---- 3. 枠を埋める ----

EXTRACT_SYSTEM = (
    "対象について、与えた資料の本文から各項目の値を抜く。本文に書いてある値だけ。推測・補完・計算で作らない。"
    "各項目に: value（本文どおりの値。quote の中にある連続した一続きの文字列をそのまま写し、単位は unit へ。関係の無い数字を混ぜない）・unit・source（資料の番号）・"
    "quote（その値が書かれている本文の一節を一字一句そのまま。値を含む最小の範囲で 40 字以内が望ましい）・as_of（資料に書かれた時点・発表日。無ければ空）。"
    "本文に無い項目は value を空文字にする（source は 0）。対象と別の物（型番・版・国・方式が違う物）の値を混ぜない。問いの絞り（最新・主力など）に合う値を使う。"
    'JSON だけ: {"cells":[{"attribute":"項目名","value":"","unit":"","source":1,"quote":"","as_of":""}]}'
)


def _nmap(text: str) -> tuple[str, list[int]]:
    """値の照合用に正規化（NFKC・大小・空白と桁区切りのカンマを除く）し、各文字の元の位置を返す。"""
    chars, idx = [], []
    for i, ch in enumerate(str(text or "")):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if not c.isspace() and c not in ",，、":
                chars.append(c)
                idx.append(i)
    return "".join(chars), idx


def strip_unit(value: str, unit: str) -> str:
    """値の末尾に単位が付いていれば外す（表示で「2.2kW kW」と二重にしない）。"""
    nv, nu = _nmap(value)[0], _nmap(unit)[0]
    if nu and nv.endswith(nu) and len(nv) > len(nu):
        raw = str(value).rstrip()
        for k in range(len(raw)):
            if _nmap(raw[:k + 1])[0] == nv[:len(nv) - len(nu)]:
                return raw[:k + 1].strip()
    return str(value).strip()


def focus_quote(value: str, quote: str, width: int = 28) -> str | None:
    """値が抜き書きの中の連続した一続きであることを確かめ、値の前後だけの短い抜き書きにする（関係の無い数字を持ち込まない）。
    連続していなければ None。"""
    nv, _ = _nmap(value)
    nq, idx = _nmap(quote)
    pos = nq.find(nv) if nv else -1
    if pos < 0:
        return None
    start, end = idx[pos], idx[pos + len(nv) - 1] + 1
    return quote[max(0, start - width):end + width].strip()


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
            cells[name] = unknown_cell(NOTE_NOT_STATED)
            count["unknown"] += 1
            continue
        try:
            sid = int(c.get("source"))
        except (TypeError, ValueError):
            sid = -1
        value, quote = str(c.get("value")).strip()[:200], str(c.get("quote") or "")
        unit = str(c.get("unit") or attr.get("unit") or "")[:20]
        value = strip_unit(value, unit)
        focused = focus_quote(value, quote) if sid in texts and quote_in_text(quote, texts[sid]) and value_supported(value, quote) else None
        if focused is None or not quote_in_text(focused, texts[sid]):
            cells[name] = unknown_cell(NOTE_NOT_VERIFIED)
            count["dropped_fabricated"] += 1
            continue
        cells[name] = {"value": value, "unit": unit, "source_key": keys[sid],
                       "quote": focused[:MAX_QUOTE], "as_of": str(c.get("as_of") or "").strip()[:40] or f"取得日 {today}"}
        count["kept"] += 1
    return cells, count


def general_only(web_search: Search) -> Search:
    """検索エンジンを一般の Web 用（GENERAL_ENGINES）に絞って探す検索に包む（2026-12-18 実測: 既定の general,science,news ではニュース・
    プレスリリースが上位を占め、公式の仕様ページが出ない。ニュースを外した一般の Web なら同じ語で持ち主の公式サイトが上位に出た）。
    engines を受け取れる検索（chat_router の web_search）にだけ渡す。受け取れない検索はそのまま使う。"""
    import inspect

    try:
        accepts = "engines" in inspect.signature(web_search).parameters
    except (TypeError, ValueError):
        accepts = False
    if not accepts:
        return web_search

    async def search(query: str, limit: int) -> list[dict]:
        return await web_search(query, limit, engines=GENERAL_ENGINES)   # type: ignore[call-arg]

    return search


async def _default_academic(query: str, limit: int) -> list[dict]:
    """論文の対象の学術検索。調査の学術検索と同じ入口（external_search.federated: arXiv・OpenAlex）を使う。"""
    from app.workflows import external_search as ext

    return (await ext.federated(query, limit)).get("results", [])


def best_window(text: str, terms: list[str], size: int) -> str:
    """長い本文から、項目の語（項目名・対象名）が最も多く出る size 字の範囲を選ぶ（先頭は目次・前文のことが多い）。語が 1 つも出なければ先頭。"""
    if len(text) <= size:
        return text
    norm_terms = [t for t in dict.fromkeys(_norm(x) for x in terms) if len(t) >= 2]
    step = max(size // 3, 1)
    best, best_score = 0, -1
    for start in range(0, len(text) - size + step, step):
        chunk = _norm(text[start:start + size])
        score = sum(chunk.count(t) for t in norm_terms)
        if score > best_score:
            best, best_score = start, score
    return text[best:best + size] if best_score > 0 else text[:size]


async def _safe(fn, *args) -> list[dict]:
    try:
        return [r for r in await fn(*args) if isinstance(r, dict)]
    except Exception:  # noqa: BLE001  1 本の失敗で表の段を止めない（外部調査の禁止だけは上で止めている）
        return []


def merge_page_cells(per_page: list[dict], attributes: list[dict]) -> dict:
    """ページごとの照合済みのセルを合わせる。重みの高いページ（公式）の値を先に採る。"""
    out = {}
    for a in attributes:
        found = [p["cells"].get(a["name"]) for p in per_page]
        known = next((c for c in found if c and c["value"] != UNKNOWN), None)
        if known:
            out[a["name"]] = known
            continue
        notes = [c.get("note", "") for c in found if c]      # 不明の理由: 照合で落とした抜き書きがあればそれ、無ければ「資料に記述なし」
        out[a["name"]] = unknown_cell(NOTE_NOT_VERIFIED if NOTE_NOT_VERIFIED in notes else NOTE_NOT_STATED)
    return out


MIN_FILLED = 2            # 表に残す行は、少なくともこの数の枠が埋まっていること
MAX_UNKNOWN = 0.4          # 不明の割合がこれを超えるあいだ、次の資料を取り寄せて足りない項目だけ抜き直す
FETCH_ROUNDS = 2
FETCH_TIMEOUT = 60         # 1 資料の取得の上限（秒）。大きな PDF・応答しないサイトで調べ全体が止まらないように
MAX_OFFICIAL_PAGES = 2     # 1 つの対象で本文を取る原典の資料の上限（残りの枠は他の資料）
FETCH_WINDOW = 5           # 取得する長さ（PAGE_CHARS の倍数）。長い資料は、項目の語が多く出る一続きの範囲を抜き取りに渡す


async def fill_entity(entity: dict, attributes: list[dict], query: str, complete: Complete, web_search: Search, fetch: Fetch, today: str,
                      constraint: str = "", academic_search: Search | None = None) -> dict:
    """1 つの対象の枠を埋める。公式の資料を優先して本文を取り、1 ページずつ抜き取って（空の返事・長い入力を避ける）合わせる。
    不明が多いあいだは次の資料を取り寄せ、足りない項目だけを抜き直す（最大 FETCH_ROUNDS 回）。対象の名前が本文に無い資料は使わない。
    返す: {cells, sources:[{key,title,url,text}], count, search_calls, errors}。"""
    name = entity["name"]
    constraint_note = f"絞り: {constraint}\n" if constraint else ""
    specs = " ".join(a["name"] for a in attributes[:3])
    rest = " ".join(a["name"] for a in attributes[3:6])
    official = [d for d in entity.get("official", []) if domain_host(d)]
    owner = entity.get("owner", "")
    # 原典を先に探す: ①持ち主のドメインに絞った検索（site:）②持ち主の名前を入れた一般の検索。当たらなければ従来の語へ戻る
    # 「日本」「EU」のように名前だけでは主題が決まらない対象（国・手法など）のため、問いの絞りの語（無ければ問いの冒頭）を足す。名前に含まれていれば足さない
    topic = (constraint or re.split(r"[。\n]", query.strip(), 1)[0])[:30]
    topic = "" if topic and topic in name else topic
    queries = [f"site:{domain_host(d)} {name} {topic} {specs}".replace("  ", " ") for d in official[:1]]
    queries += [f"{owner} {name} {topic} 公式 {specs}".replace("  ", " ") if owner else f"{name} {topic} 公式 {specs}".replace("  ", " "), f"{name} {rest or specs}"]
    queries = queries[:PER_ENTITY_QUERIES + (1 if official else 0)]
    results: list[dict] = list(entity["evidence"])
    for q, batch in zip(queries, await asyncio.gather(*(_safe(web_search, q, 6) for q in queries))):
        results.extend(batch)
    if official and not any(is_official_host(_host(r.get("url")), official[:1]) for r in results if r not in entity["evidence"]):
        entity["official"] = []         # site: に当たりが 1 件も無い（ドメインの推定が外れた）。公式とは扱わない
    if entity.get("source_type") == "paper" and academic_search is not None:
        # 論文は学術検索（OpenAlex など）の入口を使う。題と要約は英語が多く対象の日本語名が本文に無いので、名前の照合は免除する（検索語で選んだ論文）
        results.extend({**r, "_academic": True} for r in await _safe(academic_search, entity.get("paper_query") or f"{name} {specs}", 5))
    ranked: list[dict] = []
    seen: set[str] = set()
    for r in sorted(results, key=lambda r: -source_weight(entity, r)):
        k = _src_key(r.get("url", ""))
        if r.get("url") and k not in seen:
            seen.add(k)
            ranked.append(r)
    out = {"cells": {a["name"]: unknown_cell(NOTE_NO_PAGES) for a in attributes}, "sources": [], "count": {"kept": 0, "unknown": len(attributes), "dropped_fabricated": 0},
           "search_calls": len(queries) + (1 if entity.get("source_type") == "paper" and academic_search else 0), "errors": [], "hosts": [], "empty_replies": 0}
    # 本文に対象の名前（先頭の 1 語・名前全体・別名のどれか）が出る資料だけを使う
    keys = [k for k in (maker_of(name), _norm(name), *[_norm(a) for a in entity.get("aliases", [])]) if k]
    # 法令・論文・方式などの原典は、対象の名前（日本・EU など）が原典の言語（Japan・European Union など）では本文に出ない。
    # 持ち主のドメインの資料に限り名前の照合を免除する（製品・ソフトウェアは型番違いの別の物を混ぜないため免除しない。値は抜き書きの照合が守る）
    relaxed = entity.get("source_type") in ("law", "paper", "other")
    cursor = 0
    pages: list[dict] = []
    per_page: list[dict] = []

    async def next_pages() -> list[dict]:
        nonlocal cursor
        got: list[dict] = []
        while cursor < len(ranked) and len(got) < FETCH_PER_ENTITY and cursor < FETCH_PER_ENTITY * 4:     # 取れなかった分は次の候補で補う（取得の制限は回避しない）
            r = ranked[cursor]
            cursor += 1
            host = _host(r["url"])
            if sum(p["weight"] >= 4 for p in [*pages, *got]) >= MAX_OFFICIAL_PAGES and source_weight(entity, r) >= 4:
                continue        # 原典の資料で枠を使い切らない（長い法令・仕様書の冒頭だけを読んで、ほかの資料を取り逃がさないため）
            try:
                text = best_window(await asyncio.wait_for(fetch(str(r["url"]), PAGE_CHARS * FETCH_WINDOW), FETCH_TIMEOUT), [name, *entity.get("terms", []), *[a["name"] for a in attributes]], PAGE_CHARS)
            except Exception as exc:  # noqa: BLE001
                out["errors"].append(f"{name}: 本文の取得に失敗 {host}（{type(exc).__name__}）")
                continue
            if not text:
                out["errors"].append(f"{name}: 本文なし {host}（拒否・ログイン・JS だけのページの可能性）")
            elif len(text) < 80:
                out["errors"].append(f"{name}: 本文が短い {host}（{len(text)} 字・JS だけの可能性）")
            elif keys and not r.get("_academic") and not (relaxed and is_owner_host(host, entity.get("official", []))) and not any(k in _norm(text) for k in keys):
                out["errors"].append(f"{name}: 本文に対象の名前が無い {host}（使わない）")
            else:
                got.append({"key": _src_key(r["url"]), "title": str(r.get("title") or r["url"])[:300], "url": str(r["url"]), "text": text,
                            "weight": source_weight(entity, r)})
        return got

    async def one(page: dict, need: list[dict]) -> dict:
        errors: list[str] = []
        data = await call_json(complete, "compare_extract", EXTRACT_SCHEMA, EXTRACT_SYSTEM,
                               f"問い: {query}\n{constraint_note}対象: {name}\n項目: {'・'.join(a['name'] for a in need)}\n\n[資料1] {page['title']} ({page['url']})\n{page['text'][:PAGE_CHARS]}",
                               JSON_TOKENS, errors)
        res = {"page": page, "errors": [f"{name}: {_host(page['url'])} {e}" for e in errors], "empty": sum("空の返事" in e for e in errors),
               "cells": {}, "fabricated": 0}
        if isinstance(data, dict):
            cells_in = data.get("cells", [])
            raw = ({str(c.get("attribute")): c for c in cells_in if isinstance(c, dict)} if isinstance(cells_in, list) else cells_in)
            res["cells"], count = verify_cells(raw, need, {1: page["text"]}, {1: page["key"]}, today)
            res["fabricated"] = count["dropped_fabricated"]
        return res

    cells = out["cells"]
    for _ in range(FETCH_ROUNDS):
        need = [a for a in attributes if cells[a["name"]]["value"] == UNKNOWN]
        if not need or (len(need) / len(attributes) <= MAX_UNKNOWN and pages):
            break
        batch = await next_pages()
        if not batch:
            break
        pages.extend(batch)
        per_page.extend(await asyncio.gather(*(one(p, need) for p in batch)))
        per_page.sort(key=lambda x: -x["page"]["weight"])
        cells = merge_page_cells(per_page, attributes)
    if not pages:
        out["errors"].append(f"{name}: 本文を取得できた資料がありません")
        return out
    for r in per_page:
        out["errors"].extend(r["errors"])
    out["empty_replies"] = sum(r["empty"] for r in per_page)
    kept = sum(c["value"] != UNKNOWN for c in cells.values())
    out["count"] = {"kept": kept, "unknown": len(attributes) - kept, "dropped_fabricated": sum(r["fabricated"] for r in per_page)}
    used = {c["source_key"] for c in cells.values() if c["source_key"]}
    out.update(cells=cells, sources=[p for p in pages if p["key"] in used], hosts=[_host(p["url"]) for p in pages])
    return out


# ---- 4. 表と評価 ----

def _cell_text(cell: dict, number_of: dict[str, int]) -> str:
    if cell["value"] == UNKNOWN:
        return f"{UNKNOWN}（{cell['note']}）" if cell.get("note") else UNKNOWN
    unit = cell.get("unit") or ""
    numeric = re.fullmatch(r"[\d.,\-〜~～\s]+", str(cell["value"])) is not None      # 数だけの値にだけ単位を付ける（文章・複数の単位の値に付けない）
    value = f"{cell['value']} {unit}" if (unit and numeric) else cell["value"]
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
    if table.get("dropped"):
        rows += ["", "表から外した対象: " + "、".join(f"{d['name']}（{d['reason']}）" for d in table["dropped"])]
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


def blocked(label: str = "比べる（表）の調査") -> str:
    """動かさない理由（動かせるなら空）。秘密の会話・外部調査の禁止では動かさない。"""
    from app.security import offline

    if offline.in_confidential_scope() or offline.external_research_blocked():
        return "protected"
    try:
        offline.ensure_external_allowed(label)
    except Exception:  # noqa: BLE001  ExternalResearchBlocked・外部調査の許可の確認
        return "protected"
    return ""


async def run_compare(query: str, *, complete: Complete, web_search: Search, page_fetch: Fetch, emit: Emit | None = None,
                      n: int = DEFAULT_N, today: str | None = None, seed_queries: list[str] | None = None,
                      criteria: list[str] | None = None, assumptions: list[str] | None = None, academic_search: Search | None = None) -> dict:
    """比べる段の本体。返す: {skipped_reason, table, sources, entities_stats, assessment_input...}。
    table が None なら表は作れなかった（理由は skipped_reason）。"""
    emit = emit or (lambda *a, **k: None)
    n = clamp_n(n)
    today = today or date.today().isoformat()
    reason = blocked()
    if reason:
        return {"skipped_reason": reason, "table": None, "sources": [], "stats": {}}
    web_search = general_only(web_search)
    if academic_search is None:
        academic_search = _default_academic
    emit("compare_scope", "対象を洗い出す")
    entities, scope, stats = await pick_entities(query, complete, web_search, n, emit, seed_queries, assumptions)
    if not entities:
        return {"skipped_reason": "no_entities", "table": None, "sources": [], "stats": stats, "scope": scope}
    emit("compare_attrs", f"比べる項目を決める（対象 {len(entities)} 件）", entities=[e["name"] for e in entities])
    attributes = await decide_attributes(query, scope["kind"], complete, stats["errors"], scope.get("unit", ""), criteria)
    stats["owners"] = await resolve_owners(query, entities, scope["kind"], complete, stats["errors"], attributes)
    sem = asyncio.Semaphore(PARALLEL)
    done = 0

    async def one(entity: dict) -> dict:
        nonlocal done
        async with sem:
            res = await fill_entity(entity, attributes, query, complete, web_search, page_fetch, today, scope.get("constraint", ""), academic_search)
        done += 1
        emit("compare_fill", f"{entity['name']}を調べる（{done}/{len(entities)}）", done=done, total=len(entities))
        return res

    filled = list(await asyncio.gather(*(one(e) for e in entities)))
    # 数え上げは外す前の全部で（2026-12-19: 外した行の「資料なし・照合落ち」が統計から消え、原因が見えなくなった）
    totals = {"kept": 0, "unknown": 0, "dropped_fabricated": 0}
    for f in filled:
        for k in totals:
            totals[k] += f["count"][k]
        stats["errors"].extend(f.get("errors", []))
        stats["empty_replies"] = stats.get("empty_replies", 0) + f.get("empty_replies", 0)
        stats["search_calls"] += f["search_calls"]
    # ほとんど埋まらなかった行（2 枠未満）は表から外し、名前と理由を残す（空の行で表を埋めない）。2 行以上残るときだけ外す。
    # ただし問いが名指しした対象は外さない（利用者が比べたいと書いた物。埋まらなくても「不明」と理由を行に残す）
    good = [(e, f) for e, f in zip(entities, filled) if f["count"]["kept"] >= MIN_FILLED or e.get("named")]
    dropped: list[dict] = []
    if len(good) >= 2 and len(good) < len(entities):
        dropped = [{"name": e["name"], "reason": f"埋まった枠が {f['count']['kept']} 件（{MIN_FILLED} 件未満）で、表から外した"}
                   for e, f in zip(entities, filled) if not (f["count"]["kept"] >= MIN_FILLED or e.get("named"))]
        stats["dropped_sparse_entities"] = [d["name"] for d in dropped]
        entities, filled = [e for e, _ in good], [f for _, f in good]
    cells = {e["name"]: f["cells"] for e, f in zip(entities, filled)}
    sources: dict[str, dict] = {}
    for f in filled:
        for p in f["sources"]:
            sources.setdefault(p["key"], p)
    stats["errors"] = stats["errors"][:40]
    stats.update(totals)
    # 原典から取れた値の数（持ち主のドメイン・政府・論文などの型のホスト）。診断・評価で「原典に届いたか」を見る
    stats["official_cells"] = sum(is_official_host(_host(c["source_key"]), e.get("official", [])) for e, f in zip(entities, filled) for c in f["cells"].values() if c["source_key"])
    stats["official_domains"] = {e["name"]: e.get("official", []) for e in entities}
    table = {"entities": [e["name"] for e in entities], "attributes": attributes, "cells": cells,
             "named": [e["name"] for e in entities if e.get("named")], "dropped": dropped}
    return {"skipped_reason": "", "table": table, "sources": list(sources.values()), "stats": stats, "scope": scope}
