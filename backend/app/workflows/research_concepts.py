"""Deep Research「根っこまで掘る」の段（調べ方 dig・設計: docs/design-research-shape.md §3.3・§3.4）。

調べた内容から、理解に欠かせない「鍵の概念」（これを知らないと上の主張がなぜ成り立つか説明できないもの）を拾い、概念ごとに小さな調査をして
下の層へ降り、上の層とのつながりを「根拠つきの有向の辺」として出す。特定の分野の語や規則は持たない（原理・仕組みを問うどの問いにも同じ手順）。

流れ:
1. 鍵の概念を選ぶ（LLM 1 回）。種は 2 つ: ブレストの concepts（plan.intent）と、集めた資料（報告の冒頭・学びのメモ）から LLM が拾うもの。
2. 概念ごとに短い調査: 検索（Web 2 本・学術 1 本）→教科書・総説・解説を優先して本文を取る→LLM 1 回で「定義・仕組み・上の層でどう効くか」と
   「上の層との関係（辺）」を抜く。抜き書きが取得した本文に実在するか機械で照合し、無いものは捨てる（辺は「出典未確認」の印を付けて残す）。
3. 深さの上限（既定 1 段・2 段まで）と概念の数の上限の内で、各概念の下にさらに必要な概念（children）があれば降りる。同じ概念には 2 度降りない。
4. 報告の節「## 根っこまで（つながり）」: Mermaid の図と、各つなぎ目の説明（引用番号つき）、各層の要点。

通信は今の調査と同じ道だけ（呼び出し側が渡す web_search・academic_search・page_fetch）。始める前に research_compare.blocked（ensure_external_allowed）を通る。
守る資料・秘密の会話・外部調査の禁止では動かない。新しい通信先は作らない。
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from app.workflows.research_llm import JSON_TOKENS, call_json, obj
from app.workflows.source_url import canonical_url

Complete = Callable[..., Awaitable[str]]
Search = Callable[[str, int], Awaitable[list[dict]]]
Fetch = Callable[[str, int], Awaitable[str]]
Emit = Callable[..., None]

DEFAULT_DEPTH, MAX_DEPTH = 2, 2     # 既定 2 段（2026-12-19 実走: 既定 1 段では「上の層とのつながり」の 1 段しか出ず、掘ったことにならなかった）
DEFAULT_MAX, MIN_MAX, MAX_MAX = 6, 1, 8
FETCH_PER_CONCEPT = 3
PAGE_CHARS = 6000
MIN_PAGE = 200
PARALLEL = 3
RESULTS = 8
MIN_QUOTE, MAX_QUOTE = 4, 240

# 辺の向きは、上の層（from）から下の層（to）へ。種類は上の層から見た言い方。
RELATIONS = {"uses": "使う", "rests_on": "の上に成り立つ", "limited_by": "が限界を決める", "explained_by": "で説明される", "caused_by": "によって起こる"}
SENTENCE = {"uses": "{a}は{b}を使う", "rests_on": "{a}は{b}の上に成り立つ", "limited_by": "{b}が{a}の限界を決める", "explained_by": "{a}は{b}で説明される", "caused_by": "{a}は{b}によって起こる"}
KIND_LABEL = {"definition": "定義", "mechanism": "仕組み", "role": "上の層での効き方"}

_STR = {"type": "string", "maxLength": 250}
PICK_SCHEMA = obj({
    "root": {"type": "string", "maxLength": 60},
    "concepts": {"type": "array", "maxItems": MAX_MAX, "items": obj({
        "name": {"type": "string", "maxLength": 40}, "en": {"type": "string", "maxLength": 60}, "why": {"type": "string", "maxLength": 160}}, ["name", "en", "why"])},
}, ["root", "concepts"])
NOTE_SCHEMA = obj({
    "facts": {"type": "array", "maxItems": 5, "items": obj({
        "kind": {"type": "string", "enum": list(KIND_LABEL)}, "text": _STR, "source": {"type": "integer"},
        "quote": {"type": "string", "maxLength": MAX_QUOTE}}, ["kind", "text", "source", "quote"])},
    "link": obj({"related": {"type": "boolean"}, "stated": {"type": "boolean"}, "relation": {"type": "string", "enum": list(RELATIONS)}, "explanation": _STR, "source": {"type": "integer"},
                 "quote": {"type": "string", "maxLength": MAX_QUOTE}}, ["related", "stated", "relation", "explanation", "source", "quote"]),
    "children": {"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 40}},
}, ["facts", "link", "children"])

PICK_SYSTEM = (
    "調査の問いと、集めた内容の抜粋を読み、理解に欠かせない「鍵の概念」を選ぶ。鍵の概念とは、これを知らないと上の層の主張（問いの答え）が"
    "なぜ成り立つか説明できない、原理・仕組み・基礎概念である。製品名・企業名・年表の出来事・一般的すぎる語は選ばない。分野を決め打ちしない。"
    "root=問いの主題を表す短い名詞句（20 字程度）。concepts=鍵の概念（名前は短い名詞句、en=その概念の英語の学術用語（教科書・論文での呼び名。英語なら同じ語。無ければ空）、why=その概念が上の層のどの主張を支えているか 1 文）。重要な順に、"
    "指定された件数以内。「候補」が渡されたら、鍵の概念として妥当なものは採り、妥当でないものは外してよい。抜粋に無いが理解に欠かせない基礎概念を足してよい。JSON だけを返す。"
)
NOTE_SYSTEM = (
    "概念を 1 つ調べる。番号つきの資料の本文だけを根拠にして、次を抜く。"
    "facts=その概念の定義・仕組み・上の層でどう効いているか（kind=definition・mechanism・role。各 1 文・合わせて 2〜5 件）。"
    "text は本文の内容を言い直した 1 文、quote は根拠になる本文中の語句を、一字も変えずにそのまま抜き書きしたもの（4〜240 字）、source=その本文の番号。"
    "本文に書かれていないことは書かない（推測で足さない）。"
    "link=上の層（親の概念）との関係を 1 つ。related=資料が、この概念を上の層と同じ分野・同じ意味の概念として説明していれば true（上の層との関係が本文に直接書かれていなくてもよい）・別の意味の語・無関係な分野の話なら false（false のときは他の欄を空にしてよい）。relation=uses（上の層はこの概念を使う）・rests_on（上の層はこの概念の上に成り立つ）・"
    "limited_by（この概念が上の層の限界を決める）・explained_by（上の層の挙動はこの概念で説明される）・caused_by（上の層の現象はこの概念によって起こる。原因を問う問いで使う）のどれか。最も近い 1 つを選ぶ。"
    "explanation=上の層とこの概念のつながりを 1 文で（『上の層』『この概念』の名前を使う）、quote と source は同じく本文からの抜き書きと番号。"
    "stated=その quote を読めば、explanation に書いたつながりが本文で確かめられるなら true・本文からは確かめられない（概念の名前が出るだけ・一般的な知識で補った）なら false。"
    "children=資料の本文が、この概念の前提・土台として挙げている概念（0〜3・無ければ空。本文に出てこない概念を足さない。既に挙がっている概念は除く）。JSON だけを返す。"
)

PREFERRED_WORDS = re.compile(r"教科書|解説|総説|入門|講義|レビュー|基礎|原理|仕組み|とは|tutorial|textbook|review|introduction|overview|lecture|explained|primer|survey|handbook|encyclop", re.I)
PREFERRED_HOSTS = (".edu", ".ac.jp", ".ac.uk", ".gov", "wikipedia.org", "britannica.com", "arxiv.org", "nature.com", "sciencedirect.com", "libretexts", "khanacademy",
                   "kotobank", "jstage", "nii.ac.jp", "ocw.", "springer.com", "iop.org", "aps.org", "acs.org", "ieee.org")
AVOID_HOSTS = ("note.com", "ameblo", "youtube.com", "youtu.be", "x.com", "twitter.com", "amazon.", "rakuten.", "reddit.com", "5ch", "hatenablog", "pinterest", "facebook.com")
# 報道・プレスリリース・株の速報は、概念の定義・仕組みの原典ではない（2026-12-19 実走: 掘る資料が PR TIMES・日経・株探だけで、教科書・総説に届かなかった）
NEWS_HOSTS = ("prtimes.jp", "nikkei.com", "kabutan.jp", "zaikei.co.jp", "news.", "newswire", "press", "businesswire", "reuters.com", "bloomberg.", "itmedia.co.jp", "impress.co.jp")
NEWS_WORDS = re.compile(r"プレスリリース|発表しました|発表|決算|株価|提携|開発に成功|press release|announces?\b|stock|shares\b", re.I)


# 説明の文そのものが「本文で確かめられない」と言っている形。抜き書きが本文にあっても、つながりの根拠にはならない。
# 書いていないことを言う語（記載・述べる・触れる・示す など）の打ち消しか、「確認できない・読み取れない」の打ち消しが、つながりか資料を指す語の近くにあるときだけ。
# 「肉眼で確認できない欠陥を検出できる」「鍵がなければ読み取れない性質」のような、物の性質の説明は当てはまらない
_ABOUT = r"(?:関係|関連|つながり|繋がり|本文|資料|文献|原文|出典|抜粋|記事|文中|上の層|両者|因果)"
_NOT_FOUND_JA = (r"(?:確認|確かめ|読み取|裏付け|判断|特定)[^。、]{0,6}?(?:でき(?:ない|ず|ません)|られ(?:ない|ず|ません)|れ(?:ない|ず|ません))"
                 r"|(?:書かれ|述べられ|示され|触れられ|説明され|記され|記載され|記述され|明記され|言及され)て(?:は)?(?:いない|いません|おらず|ない)"
                 r"|(?:記載|記述|明記|言及|説明|根拠)(?:が|は|も)[^。、]{0,6}?(?:な[いく]|ありません|見当たら)|不明(?:で|だ|。|$)")
_SAID_NOWHERE = re.compile(r"(?:書かれ|述べられ|触れられ|言及され|記載され|記述され|明記され)て(?:は)?(?:いない|いません|おらず)[^。、]{0,4}(?:[。、]|が|ため|$)")
_UNCONFIRMED = re.compile(rf"{_ABOUT}[^。]{{0,24}}?(?:{_NOT_FOUND_JA})|(?:{_NOT_FOUND_JA})[^。、]{{0,8}}{_ABOUT}")
_UNCONFIRMED_EN = re.compile(
    r"\b(?:not|never|n't|cannot|unable to|no)\b[^.]{0,30}?\b(?:stated?|mention(?:ed|s)?|described?|confirm(?:ed)?|specif(?:y|ied)|discuss(?:ed)?|explain(?:ed)?|support(?:ed)?|evidence)\b", re.I)
_ABOUT_EN = re.compile(r"\b(?:relation(?:ship)?|connection|link|source|text|document|passage|article|excerpt|paper)\b", re.I)


def _denies_confirmation(explanation: str) -> bool:
    """つながりの説明が、本文では確かめられないと言っているか。"""
    if _UNCONFIRMED.search(explanation) or _SAID_NOWHERE.search(explanation):
        return True
    return any(_UNCONFIRMED_EN.search(s) and _ABOUT_EN.search(s) for s in re.split(r"(?<=[.!?])\s+", explanation))


def clamp_depth(value: Any) -> int:
    try:
        return max(1, min(MAX_DEPTH, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_DEPTH


def clamp_max(value: Any) -> int:
    try:
        return max(MIN_MAX, min(MAX_MAX, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_MAX


def _norm(text: str) -> str:
    import unicodedata

    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).casefold())


def _clean(text: Any, limit: int = 200) -> str:
    return " ".join(str(text or "").split())[:limit]


def quote_in_text(quote: str, text: str) -> bool:
    q = _norm(quote)
    return MIN_QUOTE <= len(q) <= MAX_QUOTE and q in _norm(text)


def _host(url: str) -> str:
    return (urlsplit(str(url or "")).hostname or "").casefold()


def _key(url: str) -> str:
    return canonical_url(str(url or "")) or str(url or "")


def blocked() -> str:
    """動かさない理由（動かせるなら空）。守る資料・秘密の会話・外部調査の禁止では "protected"（research_compare.blocked と同じ ensure_external_allowed の道）。"""
    from app.workflows.research_compare import blocked as _blocked

    return _blocked("根っこまで掘る（概念の調査）")


def source_score(result: dict) -> int:
    """教科書・総説・解説らしい資料を先に読む。題の語と配信元だけで決める（LLM を呼ばない）。"""
    host, title = _host(result.get("url")), str(result.get("title") or "")
    score = 0
    if PREFERRED_WORDS.search(title):
        score += 2
    if any(h in host for h in PREFERRED_HOSTS):
        score += 2
    if any(h in host for h in AVOID_HOSTS):
        score -= 3
    if any(h in host for h in NEWS_HOSTS):
        score -= 3
    if NEWS_WORDS.search(title) and not PREFERRED_WORDS.search(title):
        score -= 1
    return score


def split_levels(cap: int, depth: int) -> tuple[int, int]:
    """概念の数の上限 cap を、1 段目と 2 段目へ分ける。深さ 1 は全部 1 段目。2 段目があるときは 1 段目に 6 割（最低 1）。"""
    if depth <= 1 or cap <= 1:
        return cap, 0
    first = max(1, math.ceil(cap * 0.6))
    return first, cap - first


def _queries(concept: str, parent: str, cjk: bool, en: str = "") -> list[str]:
    """概念の検索語。報道ではなく、教科書・総説・大学・百科の解説に届く語（とは・原理・講義・総説・Wikipedia）を使う。
    英語の学術用語（en）があれば、英語の教科書・総説を探す 1 本を足す（日本語の検索は報道・企業の発表が上位を占めやすい）。"""
    if cjk:
        qs = [f"{concept} とは 仕組み 原理 解説 大学 講義", f"{concept} {parent} 関係 なぜ"]
        if en:
            qs.append(f"{en} wikipedia textbook review lecture notes")
        return qs
    return [f"{concept} explained mechanism textbook review", f"{concept} {parent} role why", f"{concept} wikipedia lecture notes"]


def digest_of(report: str, notes: list[dict] | None, limit: int = 5000) -> str:
    """鍵の概念を拾うための、集めた内容の抜粋（報告の冒頭＋学びのメモ）。"""
    parts = [str(report or "")[:limit]]
    if notes:
        parts.append("学びのメモ:\n" + "\n".join("- " + str(n.get("text") or "")[:200] for n in notes[:15]))
    return "\n\n".join(p for p in parts if p)[:limit + 2400]


async def pick_concepts(query: str, digest: str, seeds: list[str], limit: int, complete: Complete, errors: list[str]) -> tuple[str, list[dict]]:
    """鍵の概念を最大 limit 件（root 名・[{name, why}]）。LLM が使えないときは種（ブレストの概念）だけ。"""
    user = f"問い: {query}\n指定件数: {limit} 件以内\n"
    if seeds:
        user += "候補（ブレストで挙がった概念）: " + " / ".join(seeds) + "\n"
    user += "\n集めた内容の抜粋:\n" + (digest or "（まだありません）")
    got = await call_json(complete, "research_concepts_pick", PICK_SCHEMA, PICK_SYSTEM, user, JSON_TOKENS, errors)
    root = _clean(got.get("root"), 60) if isinstance(got, dict) else ""
    out: list[dict] = []
    seen: set[str] = {_norm(root)}
    for c in (got.get("concepts", []) if isinstance(got, dict) else []):
        name = _clean(c.get("name") if isinstance(c, dict) else "", 40)
        if name and _norm(name) not in seen:
            seen.add(_norm(name))
            out.append({"name": name, "en": _clean(c.get("en"), 60), "why": _clean(c.get("why"), 160), "seed": any(_norm(s) == _norm(name) for s in seeds)})
    for s in seeds:       # LLM が外した種は、枠が余っているときだけ足す（ブレストの勧めを黙って捨てない）
        name = _clean(s, 40)
        if name and _norm(name) not in seen and len(out) < limit:
            seen.add(_norm(name))
            out.append({"name": name, "why": "", "seed": True})
    return root or _clean(query, 30), out[:limit]


async def research_concept(concept: dict, parent: str, root: str, query: str, taken: list[str], *, complete: Complete, web_search: Search,
                           academic_search: Search | None, page_fetch: Fetch, cjk: bool, stats: dict) -> dict:
    """1 つの概念の小さな調査。返す: {name, parent, why, facts, link, children, sources(本文を取れた資料), unsupported}。"""
    name = concept["name"]
    rec: dict[str, Any] = {"name": name, "parent": parent, "why": concept.get("why", ""), "facts": [], "link": None, "children": [], "sources": [], "unsupported": 0}

    async def safe(fn: Search, q: str) -> list[dict]:
        stats["search_calls"] += 1
        try:
            return list(await fn(q, RESULTS))[:RESULTS * 2]
        except Exception as exc:  # noqa: BLE001  検索の失敗で段は止めない
            stats["errors"].append(f"検索「{q[:40]}」: {type(exc).__name__}")
            return []

    en = _clean(concept.get("en"), 60)
    qs = _queries(name, parent, cjk, en)
    tasks = [safe(web_search, q) for q in qs]
    if academic_search is not None:
        tasks.append(safe(academic_search, f"{en} review" if en else (f"{name} review" if not cjk else f"{name} review 総説")))
    batches = await asyncio.gather(*tasks)
    web = [r for b in batches[:len(qs)] for r in b]
    academic = batches[len(qs)] if academic_search is not None else []
    seen: set[str] = set()
    pool: list[dict] = []
    for r in web:
        k = _key(r.get("url", ""))
        if r.get("url") and k not in seen:
            seen.add(k)
            pool.append(r)
    pool.sort(key=lambda r: -source_score(r))
    pages: list[dict] = []

    async def read(r: dict) -> dict | None:
        stats["fetches"] += 1
        try:
            text = await page_fetch(str(r["url"]), PAGE_CHARS)
        except Exception as exc:  # noqa: BLE001
            stats["errors"].append(f"本文取得「{str(r.get('url'))[:60]}」: {type(exc).__name__}")
            return None
        text = str(text or "")
        if len(text) < MIN_PAGE:
            return None
        return {"key": _key(r["url"]), "title": _clean(r.get("title"), 120) or str(r["url"]), "url": str(r["url"]), "text": text[:PAGE_CHARS]}

    got = await asyncio.gather(*(read(r) for r in pool[:FETCH_PER_CONCEPT + 2]))
    pages = [p for p in got if p][:FETCH_PER_CONCEPT]
    for r in sorted(academic, key=lambda r: -source_score(r)):      # 学術は要旨（検索結果の要約）を 1 件だけ資料に足す。本文は取りに行かない
        text = str(r.get("snippet") or "")
        if len(text) >= MIN_QUOTE * 40 and r.get("url") and _key(r["url"]) not in {p["key"] for p in pages}:
            pages.append({"key": _key(r["url"]), "title": _clean(r.get("title"), 120) or str(r["url"]), "url": str(r["url"]), "text": text[:PAGE_CHARS]})
            break
    if not pages:
        stats["no_sources"].append(name)
        return rec
    body = "\n\n".join(f"[{i}] {p['title']}\n{p['text']}" for i, p in enumerate(pages, 1))
    stats["llm_calls"] += 1
    note = await call_json(complete, "research_concepts_note", NOTE_SCHEMA, NOTE_SYSTEM,
                           f"問い: {query}\n主題: {root}\n上の層（親の概念）: {parent}\n調べる概念: {name}\n既に挙がっている概念（childrenに入れない）: {' / '.join(taken)}\n\n資料:\n{body}",
                           JSON_TOKENS, stats["errors"])
    if not isinstance(note, dict):
        stats["note_failed"].append(name)
        return rec
    used: set[int] = set()

    def ok(item: dict) -> bool:
        n = item.get("source")
        return isinstance(n, int) and 1 <= n <= len(pages) and quote_in_text(str(item.get("quote") or ""), pages[n - 1]["text"])

    for f in note.get("facts", []):
        if isinstance(f, dict) and _clean(f.get("text")):
            if ok(f):
                rec["facts"].append({"kind": f["kind"], "text": _clean(f["text"], 250), "key": pages[f["source"] - 1]["key"], "quote": _clean(f["quote"], MAX_QUOTE)})
                used.add(f["source"])
            else:
                rec["unsupported"] += 1
    link = note.get("link")
    if isinstance(link, dict) and link.get("related") is False and not _clean(link.get("explanation")):
        # 関係の説明まで書いていない false だけを「別の意味の語」として落とす（2026-12-19 実走: 鍵の概念そのもの「固体電解質のイオン伝導機構」まで、
        # 説明と抜き書きを付けたうえで related=false と返され、6 件中 4 件が図から消えた。説明があれば残し、辺は抜き書きの照合で実線・点線を決める）
        stats["unrelated"].append(name)         # 資料が上の層との関係を書いていない（別の意味の語など）。図に入れない
    elif isinstance(link, dict) and link.get("relation") in RELATIONS and _clean(link.get("explanation")):
        # 抜き書きが本文にあるだけでは足りない（2026-12-23 実測: 説明が「関係を本文から確認できない」なのに確認済みの実線になった）
        supported = ok(link) and link.get("stated") is not False and not _denies_confirmation(_clean(link["explanation"]))
        rec["link"] = {"relation": link["relation"], "explanation": _clean(link["explanation"], 250), "supported": supported,
                       "key": pages[link["source"] - 1]["key"] if supported else "", "quote": _clean(link.get("quote"), MAX_QUOTE) if supported else ""}
        if supported:
            used.add(link["source"])
        else:
            rec["unsupported"] += 1
    rec["children"] = [c for c in (_clean(x, 40) for x in note.get("children", [])) if c]
    rec["sources"] = [pages[i - 1] for i in sorted(used)]
    stats["unsupported"] += rec["unsupported"]
    return rec


async def run_dig(query: str, *, complete: Complete, web_search: Search, academic_search: Search | None, page_fetch: Fetch, emit: Emit | None = None,
                  digest: str = "", seeds: list[str] | None = None, depth: int = DEFAULT_DEPTH, max_concepts: int = DEFAULT_MAX) -> dict:
    """掘る段の本体。返す: {skipped_reason, graph: {root, nodes, edges}, sources, stats}。graph が None なら作れなかった（理由は skipped_reason）。"""
    emit = emit or (lambda *a, **k: None)
    from app.workflows.research_compare import general_only

    web_search = general_only(web_search)      # 一般の Web に絞る（既定の general,science,news ではニュース・プレスリリースが上位を占める）
    depth, cap = clamp_depth(depth), clamp_max(max_concepts)
    started = time.monotonic()
    stats: dict[str, Any] = {"llm_calls": 0, "search_calls": 0, "fetches": 0, "unsupported": 0, "errors": [], "no_sources": [], "note_failed": [], "unrelated": [], "unconfirmed": [],
                             "depth": depth, "max_concepts": cap, "levels": []}
    reason = blocked()
    if reason:
        return {"skipped_reason": reason, "graph": None, "sources": [], "stats": stats}
    cjk = bool(re.search(r"[぀-ヿ一-鿿]", query))
    first_cap, second_cap = split_levels(cap, depth)
    emit("dig_pick", "鍵の概念を選ぶ")
    stats["llm_calls"] += 1
    root, picked = await pick_concepts(query, digest, [s for s in (seeds or []) if s], first_cap, complete, stats["errors"])
    if not picked:
        stats["elapsed_s"] = round(time.monotonic() - started, 1)
        return {"skipped_reason": "no_concepts", "graph": None, "sources": [], "stats": stats}
    visited: set[str] = {_norm(root)} | {_norm(c["name"]) for c in picked}      # 同じ概念には 2 度降りない
    sem = asyncio.Semaphore(PARALLEL)
    done_by_level: dict[int, int] = {}
    nodes: list[dict] = []
    pages: dict[str, dict] = {}

    async def one(c: dict, parent: str, level: int, total: int) -> dict:
        async with sem:
            res = await research_concept(c, parent, root, query, sorted(visited), complete=complete, web_search=web_search,
                                         academic_search=academic_search, page_fetch=page_fetch, cjk=cjk, stats=stats)
        done = done_by_level[level] = done_by_level.get(level, 0) + 1      # 段ごとに数える（2 段目が「5/2」と出た）
        emit("dig_concept", f"概念「{c['name']}」を調べる（{done}/{total}）", done=done, total=total, level=level)
        res["level"] = level
        return res

    level1 = list(await asyncio.gather(*(one(c, root, 1, len(picked)) for c in picked)))
    stats["levels"].append(len(level1))
    nodes += level1
    if second_cap > 0:
        cands: list[tuple[str, str]] = []
        for parent in level1:
            for child in parent["children"]:
                if _norm(child) not in visited:
                    visited.add(_norm(child))
                    cands.append((child, parent["name"]))
        cands = cands[:second_cap]
        if cands:
            emit("dig_level2", f"さらに下の層 {len(cands)} 件を調べる")
            level2 = list(await asyncio.gather(*(one({"name": n, "why": ""}, p, 2, len(cands)) for n, p in cands)))
            stats["levels"].append(len(level2))
            nodes += level2
    edges = []
    for n in nodes:
        for p in n["sources"]:
            pages.setdefault(p["key"], p)
        if n["link"]:
            edges.append({"from": n["parent"], "to": n["name"], **n["link"]})
    stats["unconfirmed"] = [n["name"] for n in nodes if n["link"] and not (n["facts"] or n["link"]["supported"])]
    # 事実に引いた資料も出典に入れる（link の根拠と同じ資料が多いので setdefault で重ねない）
    nodes = [n for n in nodes if n["link"] and (n["facts"] or n["link"]["supported"])]      # 上の層につながらない・何も取れなかった概念は図に出さない（名前は stats.no_sources / note_failed / unrelated / unconfirmed に残る）
    stats["concepts"] = len(nodes)
    stats["elapsed_s"] = round(time.monotonic() - started, 1)
    stats["errors"] = stats["errors"][:30]
    if not nodes:
        return {"skipped_reason": "no_evidence", "graph": None, "sources": [], "stats": stats}
    graph_nodes = [{"name": n["name"], "level": n["level"], "parent": n["parent"], "why": n["why"], "facts": n["facts"]} for n in nodes]
    return {"skipped_reason": "", "graph": {"root": root, "nodes": graph_nodes, "edges": [e for e in edges if e["to"] in {n["name"] for n in nodes}]},
            "sources": list(pages.values()), "stats": stats}


# ---- 報告の節 ----

def _label(text: str, limit: int = 30) -> str:
    """Mermaid のラベルに入れられる形（引用符・括弧・縦線を除く）。"""
    return re.sub(r"[\"'`\[\]{}()<>|#;\\]", " ", " ".join(str(text or "").split()))[:limit].strip() or "-"


def render_mermaid(graph: dict) -> str:
    ids = {graph["root"]: "n0"}
    for i, n in enumerate(graph["nodes"], 1):
        ids[n["name"]] = f"n{i}"
    lines = ["graph TD", f'  n0["{_label(graph["root"])}"]']
    lines += [f'  {ids[n["name"]]}["{_label(n["name"])}"]' for n in graph["nodes"]]
    for e in graph["edges"]:
        a, b = ids.get(e["from"]), ids.get(e["to"])
        if a and b:
            arrow = "-->" if e["supported"] else "-.->"
            lines.append(f'  {a} {arrow}|{RELATIONS[e["relation"]]}| {b}')
    return "```mermaid\n" + "\n".join(lines) + "\n```"


def _cite(key: str, number_of: dict[str, int]) -> str:
    return f"[{number_of[key]}]" if key in number_of else ""


def render_markdown(graph: dict, number_of: dict[str, int], depth: int) -> str:
    """節「根っこまで（つながり）」の本文（見出しは呼び出し側が付ける）。引用番号は number_of（資料の key → 出典の番号）にあるものだけ。"""
    out = [f"問い「{graph['root']}」から、理解に欠かせない鍵の概念を {depth} 段まで掘り、上の層とのつながりを出典つきで示します。"
           "点線の矢印は、根拠となる抜き書きを本文で確かめられなかったつながりです。", "", render_mermaid(graph), "", "### つなぎ目の説明", ""]
    for e in graph["edges"]:
        cite = _cite(e["key"], number_of) if e["supported"] else "（出典未確認）"
        out.append(f"- **{e['from']} → {e['to']}**（{SENTENCE[e['relation']].format(a=e['from'], b=e['to'])}）: {e['explanation']}{cite}")
    out += ["", "### 各層の要点", ""]
    for n in graph["nodes"]:
        facts = [f for f in n["facts"] if _cite(f["key"], number_of)]
        if not facts:
            continue
        body = " ".join(f"{f['text']}{_cite(f['key'], number_of)}" for f in facts)
        out.append(f"- **{n['name']}**（{n['level']} 段目）: {body}")
    return "\n".join(out)


def record(res: dict) -> dict:
    """outcome["research"]["dig"] に残す要約（鍵の概念の一覧・辺の数・呼び出しの回数・時間・理由）。"""
    g = res.get("graph") or {}
    st = res.get("stats") or {}
    return {"ran": bool(g), "skipped_reason": res.get("skipped_reason", ""), "root": g.get("root", ""),
            "concepts": [{"name": n["name"], "level": n["level"], "parent": n["parent"]} for n in g.get("nodes", [])],
            "edges": [{k: e[k] for k in ("from", "to", "relation", "supported")} for e in g.get("edges", [])],
            "stats": {k: st.get(k) for k in ("llm_calls", "search_calls", "fetches", "unsupported", "elapsed_s", "depth", "max_concepts", "levels", "no_sources", "note_failed", "unrelated", "unconfirmed", "errors")}}
