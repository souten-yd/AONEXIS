"""Deep Research「求めていることのブレスト」の段（設定 dr_intent・既定 切。設計: docs/design-research-shape.md §2.5）。

問いの文面だけで計画すると、書かれていない「本当に知りたいこと」を落とす。計画の前に、意図・判断の基準・前提・答えの形・掘る概念を広げ、
重要度の上位だけを計画へ流し込む。特定の分野の語や規則は持たない（比べる・掘る・総説のどの形の問いにも同じ手順）。

(注) 既存の research_intent.py は Web モードの「依頼の理解」（観点・検索語・時の範囲）で、役割が別。この段は Deep Research の計画の前だけで動く。

1. 意図の仮説: LLM を 1 回（json_schema）。立場を 2〜3 変えて、goal・criteria（明示／言外）・assumptions・shape・concepts・questions を重要度つきで出す。
2. 世の中の関心での裏づけ: 短い検索を最大 2 本だけ回し、題と要約から人が気にしている点を LLM 1 回で足す。守る資料・秘密の会話・外部調査の禁止では検索しない
   （research_compare.blocked と同じ ensure_external_allowed の道。呼び出し側が渡す web_search だけを使い、新しい通信先は作らない）。
3. 絞る: 候補をまとめ、重要度の上位を採る（採ったもの・採らなかったものを outcome に残す）。
LLM の呼び出しは最大 2 回、検索は最大 2 本。LLM は research_llm.call_json（空の返事の再試行つき）で呼ぶ。
"""
from __future__ import annotations

import asyncio
from datetime import date
from collections.abc import Awaitable, Callable
from typing import Any

from app.workflows.research_llm import JSON_TOKENS, call_json, obj

Complete = Callable[..., Awaitable[str]]
Search = Callable[[str, int], Awaitable[list[dict]]]

SHAPES = ("compare", "dig", "survey", "timeline", "verify")     # 比べる・掘る・見渡す・移り変わり・確かめる
SHAPE_LABEL = {"compare": "比べる", "dig": "掘る", "survey": "見渡す", "timeline": "移り変わり", "verify": "確かめる"}
MAX_SEARCHES = 2
MAX_CANDIDATES = 3
TOP = {"criteria": 6, "assumptions": 4, "concepts": 4, "questions": 3}
SEARCH_SUFFIXES = ("よくある質問", "注意点")     # 「<主題> よくある質問」「<主題> 注意点」。選び方・後悔など、人が気にする点が出る語
RESULTS_PER_SEARCH = 6

_STR = {"type": "string", "maxLength": 200}
_IMP = {"type": "integer", "minimum": 1, "maximum": 5}
CANDIDATE = obj({
    "perspective": {"type": "string", "maxLength": 60},
    "goal": _STR,
    "criteria": {"type": "array", "maxItems": 6, "items": obj({"text": _STR, "explicit": {"type": "boolean"}}, ["text", "explicit"])},
    "assumptions": {"type": "array", "maxItems": 5, "items": _STR},
    "shape": {"type": "string", "enum": list(SHAPES)},
    "concepts": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 80}},
    "questions": {"type": "array", "maxItems": 4, "items": _STR},
    "importance": _IMP,
}, ["perspective", "goal", "criteria", "assumptions", "shape", "concepts", "questions", "importance"])
HYPOTHESIS_SCHEMA = obj({"topic": {"type": "string", "maxLength": 60},
                         "candidates": {"type": "array", "minItems": 1, "maxItems": MAX_CANDIDATES, "items": CANDIDATE}}, ["topic", "candidates"])
CONCERN_SCHEMA = obj({"points": {"type": "array", "maxItems": 8, "items": obj({
    "kind": {"type": "string", "enum": ["criteria", "assumption", "concept", "question"]}, "text": _STR, "importance": _IMP},
    ["kind", "text", "importance"])}}, ["points"])

HYPOTHESIS_SYSTEM = (
    "調査の依頼を受けて、調べる前に「依頼者が本当に求めていること」を広げる。問いの文面に書かれていないことも補う。"
    "立場を変えて 2〜3 候補を出す（例: 初めて知る人・詳しい人・反対の立場や慎重な立場）。特定の分野に決め打ちせず、問いの形（比べる・掘る・見渡す・移り変わり・確かめる）に合わせる。"
    "topic=問いの主題を表す短い名詞句（検索語に使う。20 字程度）。各候補: perspective=立場、goal=何を決める・知るための調査か（1 文）、"
    "criteria=判断の基準（explicit=問いに書かれている基準は true・言外に推測した基準は false）、assumptions=前提と条件（地域・時期・予算・規模・立場など。書かれていなければ最もありそうな値を置く）、"
    "shape=答えの形（compare=対象を並べて比べる・dig=仕組み・原理を掘る・survey=全体を見渡す・timeline=移り変わり・verify=本当かを確かめる）、"
    "concepts=理解に欠かせず深く掘るべき概念（無ければ空）、questions=依頼者に聞かないと決まらないこと、importance=1〜5（5=最も重要）。"
    "事実を断定しない（前提は『〜とする』の形）。JSON だけを返す。"
)
CONCERN_SYSTEM = (
    "同じ主題について人が実際に気にしていること（よくある質問・注意点・失敗しやすい点）を、検索結果の題と要約から読み取り、足りない観点を足す。"
    "結果に根拠が見える点だけを挙げる（推測で作らない）。kind=criteria（判断の基準）・assumption（前提・条件）・concept（掘るべき概念）・question（聞かないと決まらないこと）のどれか、"
    "text=1 文以内、importance=1〜5。concept は短い名詞句（20 字以内）、それ以外も 1 文以内。既に挙がっている点と同じものは出さない。最大 8 件。JSON だけを返す。"
)


def blocked() -> str:
    """検索してよいか（してよいなら空）。守る資料・秘密の会話・外部調査の禁止では "protected"。"""
    from app.workflows.research_compare import blocked as _blocked

    return _blocked("求めていることの整理（検索）")


def _clean(text: Any, limit: int = 200) -> str:
    return " ".join(str(text or "").split())[:limit]


def _norm(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _topic(topic: str, query: str) -> str:
    return _clean(topic, 40) or _clean(query, 30)


def _dedup(items: list[tuple[str, float, dict]], limit: int) -> list[dict]:
    """(文, 点, 付属) の一覧を、同じ文をまとめて点の高い順に limit 件。"""
    best: dict[str, tuple[str, float, dict]] = {}
    for text, score, extra in items:
        key = _norm(text)
        if not key:
            continue
        if key not in best:
            best[key] = (text, score, extra)
        else:
            old = best[key]
            best[key] = (old[0], old[1] + score * 0.5, {**old[2], **extra})      # 複数の立場が挙げた点は重みを足す
    ranked = sorted(best.values(), key=lambda x: -x[1])
    return [{"text": t, "score": round(s, 2), **e} for t, s, e in ranked[:limit]]


def select(candidates: list[dict], concerns: list[dict]) -> dict:
    """候補を重要度で絞って「採ったもの」にする。候補の重要度（1〜5）が点。世の中の関心は、その点の重要度で足す。"""
    weight = lambda c: float(c.get("importance") or 3)      # noqa: E731
    ranked = sorted(candidates, key=lambda c: -weight(c))
    lead = ranked[0] if ranked else {}
    pools: dict[str, list[tuple[str, float, dict]]] = {k: [] for k in TOP}
    shapes: dict[str, float] = {}
    for c in ranked:
        w = weight(c)
        shapes[c.get("shape", "survey")] = shapes.get(c.get("shape", "survey"), 0) + w
        for cr in c.get("criteria", []):
            pools["criteria"].append((cr["text"], w + (0.5 if cr.get("explicit") else 0), {"explicit": bool(cr.get("explicit"))}))
        pools["assumptions"] += [(t, w, {}) for t in c.get("assumptions", [])]
        pools["concepts"] += [(t, w, {}) for t in c.get("concepts", [])]
        pools["questions"] += [(t, w, {}) for t in c.get("questions", [])]
    kinds = {"criteria": "criteria", "assumption": "assumptions", "concept": "concepts", "question": "questions"}
    for cn in concerns:
        key = kinds.get(cn.get("kind", ""))
        if key:
            extra = {"public": True, **({"explicit": False} if key == "criteria" else {})}
            pools[key].append((cn["text"], float(cn.get("importance") or 3) + 0.25, extra))     # 世の中が気にしている点は、わずかに優先
    adopted: dict[str, Any] = {"goal": lead.get("goal", ""), "perspective": lead.get("perspective", "")}
    dropped: dict[str, list[str]] = {}
    for key, limit in TOP.items():
        items = _dedup(pools[key], 40)
        adopted[key] = items[:limit]
        dropped[key] = [i["text"] for i in items[limit:limit + 6]]
    order = sorted(shapes.items(), key=lambda kv: -kv[1])
    adopted["shape"] = order[0][0] if order else "survey"
    adopted["sub_shape"] = order[1][0] if len(order) > 1 else ""
    adopted["dropped"] = dropped
    return adopted


async def brainstorm(query: str, *, complete: Complete, web_search: Search | None, searchable: bool = True) -> dict:
    """求めていることの候補と、採ったものを返す。LLM が使えなければ ok=False（調査は今までどおり進む）。
    返す: {ok, candidates, concerns, adopted, searched, search_queries, llm_calls, llm_attempts, search_calls, errors, skipped_search}"""
    errors: list[str] = []
    attempts = {"n": 0}

    async def counted(messages: list[dict], **kwargs: Any) -> str:
        attempts["n"] += 1
        return await complete(messages, **kwargs)

    rec: dict[str, Any] = {"ok": False, "candidates": [], "concerns": [], "adopted": {}, "searched": False, "search_queries": [], "skipped_search": "",
                           "llm_calls": 0, "llm_attempts": 0, "search_calls": 0, "errors": errors}

    def finish() -> dict:
        rec["llm_attempts"] = attempts["n"]
        return rec

    rec["llm_calls"] = 1
    data = await call_json(counted, "research_intent_hypotheses", HYPOTHESIS_SCHEMA, HYPOTHESIS_SYSTEM, f"今日の日付: {date.today().isoformat()}（時期の前提はこの日付を基準にする）\n調査の依頼: {query[:1500]}", JSON_TOKENS, errors)
    cands: list[dict] = []
    for c in (data or {}).get("candidates", []) if isinstance(data, dict) else []:
        if not isinstance(c, dict):
            continue
        shape = c.get("shape") if c.get("shape") in SHAPES else "survey"
        cands.append({
            "perspective": _clean(c.get("perspective"), 60), "goal": _clean(c.get("goal")), "shape": shape,
            "criteria": [{"text": _clean(x.get("text")), "explicit": x.get("explicit") is True} for x in c.get("criteria", []) if isinstance(x, dict) and _clean(x.get("text"))],
            "assumptions": [_clean(x) for x in c.get("assumptions", []) if _clean(x)],
            "concepts": [_clean(x, 80) for x in c.get("concepts", []) if _clean(x, 80)],
            "questions": [_clean(x) for x in c.get("questions", []) if _clean(x)],
            "importance": max(1, min(5, int(c["importance"]))) if isinstance(c.get("importance"), int) and not isinstance(c.get("importance"), bool) else 3,
        })
    if not cands:
        rec["errors"].append("意図の仮説を得られませんでした（今までどおりの計画で進めます）")
        return finish()
    rec["candidates"] = cands[:MAX_CANDIDATES]
    topic = _topic((data or {}).get("topic", ""), query)

    concerns: list[dict] = []
    if web_search is None or not searchable:
        rec["skipped_search"] = "no_search"
    else:
        reason = blocked()
        if reason:
            rec["skipped_search"] = reason
    if not rec["skipped_search"]:
        queries = [f"{topic} {s}" for s in SEARCH_SUFFIXES[:MAX_SEARCHES]]
        rec["search_queries"] = queries

        async def one(q: str) -> list[dict]:
            try:
                return list(await web_search(q, RESULTS_PER_SEARCH))[:RESULTS_PER_SEARCH]       # type: ignore[misc]
            except Exception as exc:  # noqa: BLE001  検索の失敗でブレストは止めない
                errors.append(f"検索「{q}」: {type(exc).__name__}")
                return []

        rec["search_calls"] = len(queries)
        found = await asyncio.gather(*(one(q) for q in queries))
        seen: set[str] = set()
        lines: list[str] = []
        for results in found:
            for r in results:
                title = _clean(r.get("title"), 120)
                if not title or title in seen:
                    continue
                seen.add(title)
                lines.append(f"- {title}: {_clean(r.get('snippet'), 200)}")
        rec["searched"] = bool(lines)
        if lines:
            have = "; ".join(x["text"] for c in cands for x in c["criteria"])[:600]
            rec["llm_calls"] = 2
            got = await call_json(counted, "research_intent_concerns", CONCERN_SCHEMA, CONCERN_SYSTEM,
                                  f"主題: {topic}\n既に挙がっている基準: {have}\n\n検索結果:\n" + "\n".join(lines[:16]), JSON_TOKENS, errors)
            for p in (got or {}).get("points", []) if isinstance(got, dict) else []:
                if isinstance(p, dict) and p.get("kind") in ("criteria", "assumption", "concept", "question") and _clean(p.get("text")):
                    imp = p.get("importance")
                    concerns.append({"kind": p["kind"], "text": _clean(p["text"]), "importance": imp if isinstance(imp, int) and 1 <= imp <= 5 else 3})
    rec["concerns"] = concerns
    rec["adopted"] = select(rec["candidates"], concerns)
    rec["ok"] = True
    return finish()


# ---- 計画への流し込み ----

def plan_hint(adopted: dict) -> str:
    """計画の LLM への入力に足す文（採ったものだけ）。"""
    if not adopted:
        return ""
    t = lambda key: [x["text"] for x in adopted.get(key, [])]      # noqa: E731
    out = ["求めていることの整理（依頼の文面に無い点も含む。計画に反映する）:"]
    if adopted.get("goal"):
        out.append(f"- 目的: {adopted['goal']}")
    if t("criteria"):
        out.append("- 判断の基準（sub_questions に入れる。比べる依頼なら比べる項目の候補にもなる）: " + " / ".join(t("criteria")))
    if t("assumptions"):
        out.append("- 前提・条件（検索語と絞りに反映する）: " + " / ".join(t("assumptions")))
    if t("concepts"):
        out.append("- 掘るべき概念（sub_questions に 1 つ以上入れる）: " + " / ".join(t("concepts")))
    shape = adopted.get("shape")
    if shape:
        out.append(f"- 答えの形の勧め: {SHAPE_LABEL.get(shape, shape)}" + (f"（副: {SHAPE_LABEL.get(adopted['sub_shape'], '')}）" if adopted.get("sub_shape") else "")
                   + "。shape の判断の参考にする（複数の対象を同じ項目で並べる形なら compare）")
    return "\n".join(out)


def plan_record(rec: dict) -> dict:
    """計画（DeepPlan.intent）に残す、採ったものの要約。確認の画面・比べる段・報告の冒頭が読む。"""
    a = rec.get("adopted") or {}
    t = lambda key: [x["text"] for x in a.get(key, [])]      # noqa: E731
    return {"goal": a.get("goal", ""), "criteria": t("criteria"), "assumptions": t("assumptions"), "concepts": t("concepts"),
            "questions": t("questions"), "shape": a.get("shape", ""), "sub_shape": a.get("sub_shape", "")}


def outcome_record(rec: dict) -> dict:
    """outcome["research"]["intent"]（候補・採ったもの・検索の有無・LLM 呼び出し回数）。"""
    return {"ok": rec.get("ok", False), "candidates": rec.get("candidates", []), "concerns": rec.get("concerns", []), "adopted": rec.get("adopted", {}),
            "searched": rec.get("searched", False), "search_queries": rec.get("search_queries", []), "skipped_search": rec.get("skipped_search", ""),
            "llm_calls": rec.get("llm_calls", 0), "llm_attempts": rec.get("llm_attempts", 0), "search_calls": rec.get("search_calls", 0),
            "errors": rec.get("errors", [])[:10]}


def assumptions_section(intent: dict) -> str:
    """報告の冒頭に置く「前提」の節（前提が無ければ空）。"""
    items = [x for x in (intent or {}).get("assumptions", []) if x]
    if not items:
        return ""
    body = "\n".join(f"- {x}" for x in items)
    return f"## 前提\n\nこの調査は、次の前提で進めました。前提が違うときは、その文を直して調べ直してください。\n\n{body}"
