"""反復型Deep Researchエンジン。検索/LLM/provider実装はcallbackで注入する。"""
from __future__ import annotations

from collections import Counter

import asyncio
import functools
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.models_mgmt.thinking import strip_thinking
from app.workflows.research_scale import DEEP_CALLS
from app.workflows.source_url import canonical_url

logger = logging.getLogger(__name__)
Complete = Callable[..., Awaitable[str]]
Search = Callable[[str, int], Awaitable[list[dict]]]
SpecializedSearch = Callable[[str, str, int], Awaitable[list[dict]]]
Fetch = Callable[[str, int], Awaitable[str]]
Progress = Callable[[str, str, int, dict[str, Any]], None]


class DeepPlan(BaseModel):
    objective: str = Field(min_length=1, max_length=500)
    sub_questions: list[str] = Field(min_length=2, max_length=8)
    search_queries: list[str] = Field(min_length=2, max_length=8)
    evaluation_criteria: list[str] = Field(default_factory=list, max_length=8)
    source_types: list[str] = Field(default_factory=lambda: ["web", "academic"], max_length=6)
    query_purposes: list[str] = Field(default_factory=list, max_length=8)   # 段 2: search_queries と同じ順の「何を知るためか」
    intent: dict = Field(default_factory=dict)      # ブレスト（dr_intent）で採ったもの: goal・criteria・assumptions・concepts・questions・shape。計画の確認の往復でも保つ
    shape: str = Field(default="survey", pattern="^(survey|compare)$")      # 問いの形: survey=読んでまとめる・compare=対象を並べて表にする（将来 concept）

    @field_validator("source_types", mode="before")
    @classmethod
    def _unique_source_types(cls, value: Any) -> Any:
        """重複は schema の uniqueItems に頼らずここで除く（文法で守れない語として、断るランタイムがある）。"""
        return list(dict.fromkeys(value)) if isinstance(value, list) and all(isinstance(x, str) for x in value) else value


class DeepAssessment(BaseModel):
    sufficient: bool = False
    coverage_score: int = Field(default=0, ge=0, le=100)
    gaps: list[str] = Field(default_factory=list, max_length=6)
    contradictions: list[str] = Field(default_factory=list, max_length=6)
    next_queries: list[str] = Field(default_factory=list, max_length=6)
    next_purposes: list[str] = Field(default_factory=list, max_length=6)
    answers: list[dict] = Field(default_factory=list)     # サブ質問ごとの {question, status, refs}（refs は確かめた代表根拠の番号）
    failed: bool = False                                  # 評価の呼び出しに失敗し、資料の数だけで続ける・止めるを決めた


PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["objective", "sub_questions", "search_queries", "evaluation_criteria", "source_types", "shape"],
    "properties": {
        "objective": {"type": "string", "maxLength": 500},
        "sub_questions": {"type": "array", "minItems": 2, "maxItems": 8, "items": {"type": "string", "maxLength": 500}},
        "search_queries": {"type": "array", "minItems": 2, "maxItems": 8, "items": {"type": "string", "maxLength": 500}},
        "evaluation_criteria": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 300}},
        "shape": {"type": "string", "enum": ["survey", "compare"]},
        "source_types": {
            "type": "array", "minItems": 1, "maxItems": 6,
            "items": {"type": "string", "enum": ["web", "academic", "github", "patent", "market", "direct", "rag", "local_code", "knowledge"]},
        },
    },
}

ASSESSMENT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["answers", "gaps", "contradictions", "next_queries"],
    "properties": {
        "answers": {"type": "array", "maxItems": 10, "items": {
            "type": "object", "additionalProperties": False, "required": ["question", "status", "refs"],
            "properties": {"question": {"type": "integer"}, "status": {"type": "string", "enum": ["covered", "partial", "none"]},
                           "refs": {"type": "array", "maxItems": 8, "items": {"type": "integer"}}}}},
        "gaps": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 300}},
        "contradictions": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 300}},
        "next_queries": {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 500}},
    },
}


def _with_purposes(schema: dict, field: str, count_field: str) -> dict:
    out = json.loads(json.dumps(schema))
    out["required"] = [*out["required"], field]
    out["properties"][field] = {"type": "array", "maxItems": out["properties"][count_field]["maxItems"], "items": {"type": "string", "maxLength": 200}}
    return out


PLAN_SCHEMA_V2 = _with_purposes(PLAN_SCHEMA, "query_purposes", "search_queries")
ASSESSMENT_SCHEMA_V2 = _with_purposes(ASSESSMENT_SCHEMA, "next_purposes", "next_queries")


def _json_object(text: str) -> dict:
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("有効なJSON objectがありません")


def _intent_outcome(rec: dict | None, plan: "DeepPlan") -> dict:
    """outcome の intent。この回でブレストしたなら候補・採ったもの・検索の有無・呼び出し回数、確認済みの計画で再開したなら採ったものだけ。"""
    from app.workflows import research_brainstorm as rb

    if rec is not None:
        return {**rb.outcome_record(rec), "in_plan": plan.intent}
    return {"resumed": True, "in_plan": plan.intent}


def _failure_reason(exc: BaseException) -> str:
    """画面と記録に出す、失敗の理由の 1 行（返事や依頼の中身は入れない。形が合わないときは欠けた・合わない項目の名前）。"""
    if isinstance(exc, ValidationError):
        return "返事の形が合いません（" + "・".join(dict.fromkeys(str(e["loc"][0]) for e in exc.errors() if e["loc"])) + "）"
    return f"{type(exc).__name__}: {str(getattr(exc, 'detail', '') or exc)[:160]}".rstrip(": ")


def _fallback_plan(query: str) -> DeepPlan:
    return DeepPlan(
        objective=query,
        sub_questions=[
            f"{query}の現状と主要な仕組みは何か",
            f"{query}を裏付ける一次資料・実装・データは何か",
            f"{query}の比較対象、限界、反証は何か",
            f"{query}から実現可能な統合や次の判断は何か",
        ],
        search_queries=[query, f"{query} 仕組み 実装", f"{query} 比較 課題", f"{query} 論文 systematic review"],
        evaluation_criteria=["一次情報", "複数観点", "反証・限界", "実装またはデータの根拠"],
        source_types=["web", "academic", "github"],
        shape=_guess_shape(query),
    )


def _guess_shape(query: str) -> str:
    from app.workflows.research_compare import guess_shape

    return guess_shape(query)


async def _make_plan(query: str, complete: Complete, preview: str = "", search_mode: bool = False, intent_hint: str = "",
                     problems: list[str] | None = None, guide: str = "") -> DeepPlan:
    """調査の計画。作れなければ固定の計画を返し、理由を problems に残す（呼び出し側が進捗と記録に出す）。"""
    prompt = (
        "複雑な依頼を深く調査する計画を作ってください。単なる言い換えではなく、事実、仕組み、比較、"
        "限界・反証、実装や構造、統合可能性を検証できる問いへ分解します。GitHub URLやコード調査を含む場合は、"
        "repository構造、関数・変数、依存関係、テスト、CI、統合点も対象にします。"
        "source_typesは必要に応じweb/academic/github/patent/market/direct/rag/local_code/knowledgeから選びます（knowledgeは手元のナレッジ＝登録した資料・特許・規格・技術の本）。"
        "技術・科学はacademic、発明・競合技術はpatent、企業動向はmarketを積極的に併用します。"
        "shapeは、複数の対象（製品・企業・手法）を同じ項目で並べて比べる依頼ならcompare、それ以外はsurveyです。指定JSONだけを返してください。"
    )
    user = query
    prompt += guide
    if search_mode:
        prompt += (
            "search_queriesは広く始めて絞る順に並べ（先頭は概観・全体像、後ろほど具体的な数値・一次資料・反証）、"
            "query_purposesに各検索語の「何を知るためか」を同じ順で1文ずつ書く。"
        )
        if preview:
            user = f"{query}\n\n下見の検索結果（計画の手がかり。ここにある語・主体・用語を使って、的を絞った検索語にする）:\n{preview}"
    if intent_hint:
        user += "\n\n" + intent_hint
    try:
        raw = await complete(
            [{"role": "system", "content": prompt}, {"role": "user", "content": user}],
            max_tokens=1400,
            response_format={"type": "json_schema", "name": "deep_research_plan",
                             "schema": PLAN_SCHEMA_V2 if search_mode else PLAN_SCHEMA, "strict": True},
        )
        if not str(raw or "").strip():
            raise ValueError("返事が空です")
        return DeepPlan.model_validate(_json_object(raw))
    except Exception as exc:  # noqa: BLE001  計画の失敗で調査は止めない
        reason = _failure_reason(exc)
        logger.warning("Deep Research の計画を作れず、固定の検索語にしました: %s", reason)
        if problems is not None:
            problems.append(reason)
        return _fallback_plan(query)


async def revise_plan(plan: dict, instruction: str, complete: Complete) -> dict | None:
    """計画の確認（dr_plan_confirm）: 利用者の直しの指示を反映した計画を返す。直せなかったら None（元の計画のまま）。"""
    prompt = (
        "次の調査計画を、利用者の指示に沿って直してください。指示に無い部分は変えません。"
        "検索語・問い・情報源の種類は指示に関わるものだけ足す・消す・言い換える。指定JSONだけを返してください。"
    )
    intent = plan.get("intent") if isinstance(plan.get("intent"), dict) else {}
    schema = PLAN_SCHEMA
    if intent.get("assumptions"):     # ブレストの前提も指示で直せる（直した前提は計画の intent へ戻す）
        prompt += "計画の assumptions（前提）も、指示が前提に触れるときは直す（触れなければそのまま返す）。"
        schema = json.loads(json.dumps(PLAN_SCHEMA))
        schema["required"] = [*schema["required"], "assumptions"]
        schema["properties"]["assumptions"] = {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 200}}
    shown = {**{k: v for k, v in plan.items() if k != "intent"}, **({"assumptions": intent["assumptions"]} if intent.get("assumptions") else {})}
    user = f"現在の計画:\n{json.dumps(shown, ensure_ascii=False)}\n\n利用者の指示:\n{instruction[:1500]}"
    try:
        raw = await complete([{"role": "system", "content": prompt}, {"role": "user", "content": user}], max_tokens=1400,
                             response_format={"type": "json_schema", "name": "deep_research_plan", "schema": schema, "strict": True})
        data = _json_object(raw)
        assumptions = data.pop("assumptions", None)
        revised = DeepPlan.model_validate(data).model_dump()
        if intent:
            revised["intent"] = {**intent, **({"assumptions": [str(x)[:200] for x in assumptions if str(x).strip()][:5]} if isinstance(assumptions, list) else {})}
        return revised
    except Exception:  # noqa: BLE001
        return None


def _source_key(source: dict) -> str:
    provider = str(source.get("source") or "").casefold()
    if provider.startswith("github"):
        return f"github:{str(source.get('title') or '').strip().casefold()}"
    url = canonical_url(str(source.get("url") or ""))
    return url or re.sub(r"\W+", "", str(source.get("title") or "").casefold())[:200]


def _normalize_source(item: dict, provider: str, query: str) -> dict:
    actual_provider = str(item.get("source") or provider)
    return {
        "title": str(item.get("title") or item.get("url") or "無題")[:500],
        "url": str(item.get("url") or "")[:2048],
        "source": actual_provider[:128],
        "kind": str(item.get("kind") or ("paper" if provider == "academic" else "page")),
        "snippet": str(item.get("snippet") or item.get("abstract") or item.get("text") or "")[:12_000],
        "query": query[:500],
        "meta": item.get("meta") if isinstance(item.get("meta"), dict) else {},
    }


async def _evidence_summary(sources: list[dict], focus: str, limit_chars: int = 24_000) -> tuple[str, int]:
    """評価に見せる代表根拠と、その件数。ページの先頭（目次・広告が多い）でなく、問いに関連する塊を見せる。"""
    from app.workflows.research_context import pick_passages

    chunks: list[str] = []
    used = 0
    for index, source in enumerate(sources, 1):
        chunk = (
            f"[{index}] ({source.get('source','')}) {source.get('title','')}\n"
            f"query: {source.get('query','')}\n" + await pick_passages(f"{source.get('query', '')} {focus}", str(source.get("snippet") or ""), 700, k=3)
        )
        if used + len(chunk) > limit_chars:
            break
        chunks.append(chunk)
        used += len(chunk)
    return "\n\n".join(chunks), len(chunks)


SUFFICIENT_SCORE = 80      # サブ質問の 8 割に根拠があり（一部は半分と数える）、根拠の無い問いが残っていなければ探索を終えてよい


def _number(value: Any) -> int:
    """番号（3・"3"・"[3]"・"問3"）。読めなければ 0。"""
    m = re.search(r"\d+", str(value))
    return int(m.group(0)) if m else 0


def _count_coverage(assessment: DeepAssessment, plan: DeepPlan, shown: list[dict], *, need_primary: bool = False) -> DeepAssessment:
    """充足率を、モデルの自己採点でなくサブ質問ごとの根拠の番号から数える（2026-12-23 実測: 採点を任せた 4 本・13 周がすべて 0% で、止める判断が一度も効かなかった）。
    「足りている」は別の組織のサイトの根拠が 2 件以上、「一部」は 1 件以上の実在する番号があるときだけ認める。
    need_primary（一次資料を掘る）では、一次資料が 1 件も付いていない問いを「足りている」にしない。"""
    from app.workflows.research_source_quality import classify, registrable

    given = {_number(a.get("question")): a for a in assessment.answers}
    answers = []
    for number in range(1, len(plan.sub_questions) + 1):
        item = given.get(number) or {}
        refs = [r for r in dict.fromkeys(map(_number, item.get("refs") or [])) if 1 <= r <= len(shown)]
        hosts = {registrable((urlsplit(str(shown[r - 1].get("url") or "")).hostname or "").lower()) or f"no-url-{r}" for r in refs}
        status = str(item.get("status") or "none") if refs else "none"
        if status == "covered" and (len(hosts) < 2 or (need_primary and not any(classify(shown[r - 1]) == "primary" for r in refs))):
            status = "partial"
        answers.append({"question": number, "status": status, "refs": refs if status != "none" else []})
    points = sum({"covered": 1.0, "partial": 0.5}.get(a["status"], 0.0) for a in answers)
    score = round(100 * points / max(1, len(answers)))
    return assessment.model_copy(update={"answers": answers, "coverage_score": score,
                                         "sufficient": score >= SUFFICIENT_SCORE and all(a["status"] != "none" for a in answers)})


def _assessment_schema(questions: int, shown: int, search_mode: bool) -> dict:
    """評価の JSON の形。番号は実在するものだけの選択肢にする（整数とだけ書くと、手元のモデルが桁の終わらない番号を書き続けて
    出力の枠を使い切り、評価が失敗することがある。2026-12-23 Splash の実測）。"""
    schema = json.loads(json.dumps(ASSESSMENT_SCHEMA_V2 if search_mode else ASSESSMENT_SCHEMA))
    row = schema["properties"]["answers"]["items"]["properties"]
    row["question"] = {"type": "integer", "enum": list(range(1, questions + 1))}
    row["refs"]["items"] = {"type": "integer", "enum": list(range(1, max(1, shown) + 1))}
    return schema


def _coverage_label(assessment: DeepAssessment) -> str:
    if assessment.failed:
        return "充足を評価できません（資料の数で判断）"
    count = Counter(a["status"] for a in assessment.answers)
    return f"coverage {assessment.coverage_score}%（{len(assessment.answers)} 問中 根拠あり {count['covered']}・一部 {count['partial']}・なし {count['none']}）"


async def _assess(
    query: str, plan: DeepPlan, sources: list[dict], round_number: int, complete: Complete,
    learned: str = "", search_mode: bool = False, need_primary: bool = False,
) -> DeepAssessment:
    assessment_sources = _select_evidence(sources, max_sources=32)
    summary, shown = await _evidence_summary(assessment_sources, " ".join(plan.sub_questions))
    prompt = (
        f"調査依頼:\n{query}\n\nサブ質問:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(plan.sub_questions, 1)) +
        f"\n\n第{round_number}ラウンドまでの代表根拠（各資料の関連する一部）:\n" + summary +
        "\n\nサブ質問ごとに answers を 1 件返してください。question はサブ質問の番号、refs はその問いに答える代表根拠の番号です。"
        "status は、独立した 2 件以上の根拠で具体的に答えられるなら covered、答えの一部だけ・根拠が 1 件だけなら partial、答える根拠が無ければ none。"
        "細かい不足が残っていても、問いの中心に答えられるなら covered にし、残る不足は gaps に書きます。"
        "gaps には一次情報、反証、最新性、コード構造の観点で足りないものを、next_queries には不足（none・partial の問いを先に）を埋める重複しない検索語を返します。"
        "資料数だけで十分と判断しないでください。指定JSONだけを返してください。"
    )
    if search_mode:
        if learned:
            prompt += "\n\n直前までの学び（これを踏まえ、既に分かったことの繰り返しでなく、残る不足を絞って突く検索語にする）:\n" + learned
        prompt += "\n次の検索語ごとに next_purposes へ「何を知るためか」を同じ順で1文ずつ書く。重要な結論は独立した2つ以上の出典があるかも評価する。"

    try:
        raw = await complete(
            [{"role": "system", "content": "あなたは厳格な調査coverage評価器です。"}, {"role": "user", "content": prompt}],
            max_tokens=2000,
            response_format={"type": "json_schema", "name": "deep_research_assessment",
                             "schema": _assessment_schema(len(plan.sub_questions), shown, search_mode), "strict": True},
        )
        return _count_coverage(DeepAssessment.model_validate(_json_object(raw)), plan, assessment_sources[:shown], need_primary=need_primary)
    except Exception as exc:  # noqa: BLE001  評価の失敗で調査は止めない
        logger.warning("Deep Research の充足の評価に失敗し、資料の数で続ける・止めるを決めます: %s", _failure_reason(exc))
        enough = len(sources) >= 18 and round_number >= 2
        return DeepAssessment(
            sufficient=enough, failed=True,
            gaps=[] if enough else ["構造化coverage評価を利用できないため追加探索"],
            next_queries=[] if enough else [f"{query} limitations evidence", f"{query} implementation architecture"],
        )


BODY_CHARS = 800      # これ以上の長さなら、検索の抜き書きでなく本文（論文は要旨）を読めた資料とみなす


def _query_turns(sources: list[dict]) -> dict[int, int]:
    """資料（id）→ 同じ検索語の中での順番（検索の結果の並び）。検索語（観点）ごとに 1 件ずつ順番に取るために使う。"""
    seen: Counter = Counter()
    turns: dict[int, int] = {}
    for source in sources:
        query = str(source.get("query") or "")
        turns[id(source)] = seen[query]
        seen[query] += 1
    return turns


def _select_evidence(sources: list[dict], max_sources: int = 36, by_relevance: bool = False) -> list[dict]:
    selected: list[dict] = []
    domain_counts: dict[str, int] = {}
    # 本文を読めた資料を先に、その中では検索語（観点）ごとに順番に取る。長い順に取ると、長いページの多い検索語だけで根拠の枠が埋まる
    bodies = {id(s): len(str(s.get("snippet") or "")) >= BODY_CHARS for s in sources}
    turns = {**_query_turns([s for s in sources if bodies[id(s)]]), **_query_turns([s for s in sources if not bodies[id(s)]])}
    ranked = sorted(
        sources,
        key=lambda source: (
            0 if str(source.get("source") or "").startswith("GitHub") else 1,
            # 段 2: 一次資料を先に・低品質は後ろ。by_relevance のときは「質の重み × 問いとの関連」の大きい順（無関係な論文を先頭に出さない）
            -_rank_key(source) if by_relevance else {"primary": 0, "secondary": 1, "low": 2}.get(str(source.get("quality") or ""), 1),
            not bodies[id(source)], turns[id(source)],
        ),
    )
    for source in ranked:
        hostname = urlsplit(str(source.get("url") or "")).hostname or "no-domain"
        provider = str(source.get("source") or "")
        is_code_analysis = provider.startswith(("GitHub", "Local"))
        cap = 16 if is_code_analysis else 4
        if domain_counts.get(hostname, 0) >= cap:
            continue
        selected.append(source)
        domain_counts[hostname] = domain_counts.get(hostname, 0) + 1
        if len(selected) >= max_sources:
            break
    return selected


def _rank_key(source: dict) -> float:
    from app.workflows.research_relevance import rank_key

    return rank_key(source)


def _quality_label(source: dict) -> str:
    from app.workflows.research_source_quality import label

    return label(source)


FULL_CHARS = 6_000                     # 1 件の資料に渡す字数の上限
SHARE_CHARS = (800, 1_500)             # 枠が足りないとき、どの資料にもまず渡す字数（下限・上限）
SHARE_PART = 0.6                       # 枠のうち、全件にまず渡す分の割合。残りは先の資料から全文に使う
_CORPUS_SEP = "\n\n---\n\n"


def _share_chars(lengths: list[int], heads: list[int], max_chars: int, full_chars: int = FULL_CHARS) -> list[int]:
    """資料ごとに渡す字数。まず全件に少しずつ渡し、残りの枠を先の資料から全文になるまで使う（全件を一律に短くすると深さが無くなる）。
    全件に下限も渡せない小さい枠では、後ろの資料を外す（最低 1 件は切って渡す）。返り値の長さが渡す件数。"""
    need = [min(n, full_chars) for n in lengths]
    for count in range(len(need), 0, -1):
        room = max_chars - sum(heads[:count]) - len(_CORPUS_SEP) * (count - 1)
        floor = int(min(SHARE_CHARS[1], max(SHARE_CHARS[0], SHARE_PART * room / count)))
        given = [min(n, floor) for n in need[:count]]
        left = room - sum(given)
        if left < 0:
            continue
        for i in range(count):
            more = min(need[i] - given[i], left)
            given[i] += more
            left -= more
        return given
    return [min(need[0], max(100, max_chars - heads[0]))] if need else []      # 極端に小さい枠でも、根拠なしで書かせない


async def _build_corpus(sources: list[dict], focus: str, *, max_chars: int = 90_000, full_chars: int = FULL_CHARS,
                        numbers: list[int] | None = None) -> tuple[str, dict]:
    """(LLM に渡す根拠, 届いた件数の記録)。numbers は資料の番号（省くと 1 から）。短くする資料は、先頭からでなく問いと検索語に関連する塊を残す。"""
    from app.workflows.research_context import pick_passages

    heads = [
        f"[{index}] ({source.get('source','')}; {source.get('kind','')}{_quality_label(source)}) {source.get('title','')}\n"
        f"URL: {source.get('url','')}\n取得クエリ: {source.get('query','')}\n"
        for index, source in zip(numbers or range(1, len(sources) + 1), sources)
    ]
    texts = [str(source.get("snippet") or "")[:2 * FULL_CHARS] for source in sources]
    shares = _share_chars([len(t) for t in texts], [len(h) for h in heads], max_chars, full_chars)
    parts = [
        await pick_passages(f"{source.get('query', '')} {focus}", text, share, k=max(2, share // 200))
        for source, text, share in zip(sources, texts, shares)
    ]
    stats = {
        "selected": len(sources), "reached": len(shares), "full": sum(share >= min(len(t), full_chars) for t, share in zip(texts, shares)),
        "min_chars": min(shares, default=0), "chars": sum(map(len, parts)), "limit": max_chars,
    }
    return _CORPUS_SEP.join(h + p for h, p in zip(heads, parts)), stats


def citation_metrics(report: str, source_count: int) -> dict:
    citations = [int(value) for value in re.findall(r"\[(\d{1,3})\]", report)]
    valid = [value for value in citations if 1 <= value <= source_count]
    invalid = sorted({value for value in citations if value < 1 or value > source_count})
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", report) if len(part.strip()) >= 80]
    cited_paragraphs = sum(bool(re.search(r"\[\d{1,3}\]", part)) for part in paragraphs)
    coverage = cited_paragraphs / len(paragraphs) if paragraphs else 0.0
    return {
        "citation_count": len(valid), "cited_sources": len(set(valid)), "invalid_citations": invalid,
        "citation_coverage": round(coverage, 3), "report_chars": len(report),
    }


SECTION_COMPLETE = "<!-- CONTROLDECK_SECTION_COMPLETE -->"
MISSING_MARK = "> この章は書けませんでした"


def _has_body(chapter: str) -> bool:
    """文字か数字のある地の文（表・囲みの中を含む）があるか。見出し・見出しがわりの太字の行・区切り線・空の囲み・コメントは、本文に数えない。"""
    return bool(_prose(chapter))


def _prose(chapter: str) -> str:
    if SECTION_COMPLETE not in chapter and "<think>" not in chapter and re.search(r"(?<!`)</think>\s*\Z", chapter):
        return ""      # 始まりの印の欠けた思考だけで終わった返事
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", chapter.replace(SECTION_COMPLETE, ""), flags=re.S)
    return "\n".join(line for line in text.splitlines()
                     if re.search(r"[^\W_]", line) and not re.match(r"\s*(?:#{1,6}(?:\s|$)|```|~~~)", line) and not _bold_heading(line))


def _bold_heading(line: str) -> bool:
    """見出しのかわりの太字だけの行か。出典の番号がある行・文として終わる行・長い行は本文。"""
    m = re.match(r"\s*(\*\*|__)([^*_]+)\1[\s:：]*$", line)
    return bool(m) and not re.search(r"\[\d+\]|[。．!?！？]\s*$", m.group(2)) and len(m.group(2)) < 30


_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})[ \t]*(\S*)[ \t]*$")


def _unwrap(text: str) -> str:
    """章の全体を ```markdown … ``` で囲んだ返事から、外側の囲みだけを外す。囲みのままだと、見出しも出典の番号も「コード」として扱われる。
    ふつうのコードの囲みは変えない。出力の上限で閉じていない囲みも外す。"""
    lines = text.strip().splitlines()
    first = [i for i, line in enumerate(lines[:4]) if line.strip()]
    at = next((i for i in first[:2] if _FENCE.match(lines[i])), None) if first and (_FENCE.match(lines[first[0]]) or lines[first[0]].startswith("#")) else None
    if at is None:
        return text
    mark, lang = _FENCE.match(lines[at]).groups()
    rest = lines[at + 1:]
    opening = next((line for line in rest if line.strip()), "")
    if lang.lower() not in ("markdown", "md") and (lang or at or not opening.startswith("#")):
        return text
    # 外側の囲みがいくつも続く返事は、囲みごとに外す
    starts = [i for i, line in enumerate(rest) if (m := _FENCE.match(line)) and m.group(2).lower() in ("markdown", "md")]
    parts = [rest[a:b] for a, b in zip([0, *(i + 1 for i in starts)], [*starts, len(rest)])]
    for part in parts:
        fences = [i for i, line in enumerate(part) if _FENCE.match(line) and line.strip().startswith(mark[:3])]
        if len(fences) % 2 and not _FENCE.match(part[fences[-1]]).group(2):      # 中の囲みは対になる。余りの最後が、外側を閉じる印
            del part[fences[-1]]
    head = [] if opening.startswith("#") else lines[:at]
    return "\n".join([*head, *(line for part in parts for line in part)]).strip()


def _close_fence(text: str) -> str:
    """閉じていないコードの囲みを閉じる（閉じないと、後ろの章も全部コードになる）。最後の行だけの余った印は消す。"""
    lines = text.rstrip().splitlines()
    fences = [i for i, line in enumerate(lines) if re.match(r"[ \t]*(```|~~~)", line)]
    if len(fences) % 2 == 0:
        return text
    if fences[-1] == len(lines) - 1 and (m := _FENCE.match(lines[-1])) and not m.group(2):
        return "\n".join(lines[:-1]).rstrip()
    return "\n".join([*lines, lines[fences[-1]].strip()[:3]])


def _chapter_progress_complete(chapter: str, last_output: str) -> bool:
    """Progress requires chapter text and a standalone terminal marker, not mere occurrence."""
    lines = last_output.rstrip().splitlines()
    if not lines or lines[-1].strip() != SECTION_COMPLETE:
        return False
    return _has_body(chapter)


def _missing_chapter(title: str, reason: str) -> str:
    # 見出しと同じ塊に置く（空行を入れない）。検証の段は見出しで始まる塊を主張に数えないので、この知らせが「根拠の無い主張」にならない
    return f"## {title}\n{MISSING_MARK}（{reason}）。"


def _keep_missing_notices(report: str, missing: list[dict]) -> tuple[str, list[dict]]:
    """全体の書き直しの後で、書けなかった章の知らせが消えていれば戻す。書き直しがその章の本文を書いていれば、書けた章として外す。
    見出しは番号・深さ・飾りの違いを無視して探す。「本文なし。」のような一言は、書けたとは見なさない。"""
    still: list[dict] = []
    for item in missing:
        start, end = _find_chapter(report, item["title"])
        body = report[start:end]
        prose = _prose(body)
        if MISSING_MARK not in body and (len(prose) >= MIN_CHAPTER_CHARS or re.search(r"\[\d+\]", prose)):
            continue
        still.append(item)
        if start == end:
            report = report.rstrip() + "\n\n" + _missing_chapter(item["title"], item["reason"])
        elif MISSING_MARK not in body:
            report = report[:start] + _missing_chapter(item["title"], item["reason"]) + "\n\n" + report[end:]
    return report, still


MIN_CHAPTER_CHARS = 80     # 出典の番号が無くても、書き直しが章を書いたと見なす地の文の長さ


def _find_chapter(report: str, title: str) -> tuple[int, int]:
    """章の始まりと終わり（次の同じ深さ以上の見出しまで。直後の「（続き）」の章を含む）。無ければ (0, 0)。
    同じ題の見出しがいくつもあれば、章と同じ深さ（##）のものを先に採る（要約の中の小見出しを章と取り違えない）。"""
    heads = [(m.start(), len(m.group(1)), re.sub(r"^(?:第?\s*[\d０-９]+\s*章?(?:[.．]\d+)*[.．)）、:：]?\s*)|[*_:：\s]+", "", m.group(2).strip("*_ \t")))
             for m in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*$", report)]
    name = re.sub(r"\s+", "", title)
    same = [i for i, (_, _, text) in enumerate(heads) if re.sub(r"[（(]続き[)）]$", "", text) == name]
    if not same:
        return 0, 0
    first = min(same, key=lambda i: (heads[i][1] != 2, heads[i][1], i))
    end = next((at for i, (at, depth, _) in enumerate(heads) if i > first and depth <= heads[first][1] and i not in same), len(report))
    return heads[first][0], end


def _merge_continuation(previous: str, continuation: str) -> str:
    """継続生成が末尾を繰り返した場合、最大400文字の重複を除いて結合する。"""
    next_text = continuation.replace(SECTION_COMPLETE, "").strip()
    base = previous.rstrip()
    max_overlap = min(400, len(base), len(next_text))
    for size in range(max_overlap, 19, -1):
        if base[-size:] == next_text[:size]:
            return base + next_text[size:]
    if base and not re.search(r"[。．.!?！？)）\]\|>\n]$", base):
        return base + next_text   # 文の途中で切れていた: 続きをそのままつなぐ（間に空行を入れて語・文を割らない）
    return base + "\n\n" + next_text


CITE_RULE = (
    "書くときは、根拠にした資料の[番号]を、その主張の文にそのまま付ける（学びのメモ・元の塊の見出しの番号を使う）。"
    "資料に無い主張は書かない。方法・範囲・用語の説明の文には番号を付けなくてよい。推論には「推論:」を付ける。"
)


async def _synthesize(
    query: str, plan: DeepPlan, sources: list[dict], assessment: DeepAssessment,
    coverage_limits: list[str], complete: Complete, *, max_context_chars: int = 90_000,
    max_report_tokens: int = 32_768, llm_parallel: int = 1, weak_note: bool = True, edit_pass: bool = True,
    context_mode: bool = False, fulltext: dict[str, str] | None = None, notes: list[dict] | None = None,
    search_mode: bool = False, writing_mode: bool = False, citation_mode: bool = False, chunks_only: bool = False,
    section_progress: Callable[[int, int], None] | None = None, section_missing: Callable[[int, int, list[dict]], None] | None = None,
) -> tuple[str, dict]:
    from app.workflows import research_context as rc

    fulltext = fulltext or {}
    evidence_stats: dict | None = None
    if context_mode:   # 段 1: 本文の先頭で切らず、問いに関連する塊を選ぶ
        corpus = await rc.build_corpus(sources, fulltext, f"{query} {plan.objective}", max_chars=max_context_chars, key_of=_source_key)
    else:
        corpus, evidence_stats = await _build_corpus(sources, " ".join([query, plan.objective, *plan.sub_questions]), max_chars=max_context_chars)
    number_of = {_source_key(source): i for i, source in enumerate(sources, 1)}
    notes_refs_all: set[int] = set()
    system = (
        "あなたはDeep Researchアナリストです。与えられた根拠だけを使い、日本語の監査可能な長文レポートを作成します。"
        "事実主張には必ず[番号]を付け（出典の印は根拠の見出しにある半角の[1]のような数字だけ。[R1]・[RA]・[A]のように英字を混ぜた印は作らない）、数値（単位つきの数・％など）と固有の事実はその直後に[番号]を付け、異なる資料を相互確認します。検索結果一覧の紹介で終わらず、因果、構造、比較、"
        "矛盾、限界を分析してください。コード対象では関数・変数・データフロー・依存・API境界・テスト・CIを評価し、"
        "既存構成から実現可能な統合機能、接続点、制約、追加実装を具体化します。静的観測と推論を区別し、"
        "根拠のない実装詳細は断定しません。末尾の出典一覧はUIが生成するため不要です。"
        "根拠に無い数値は書かない（推測の数値を作らない。数値が無ければ定性的に書く）。数値は条件（材料・厚み・周波数・測定法・単位）と同じ文に書き、"
        "資料で確認できた事実と、推論・提案を書き分ける（推論には「推論:」を付ける）。同じ事実・同じ数値を繰り返さない。"
    )
    common_user = (
        f"調査依頼: {query}\n\n目的: {plan.objective}\n\nサブ質問:\n- " + "\n- ".join(plan.sub_questions) +
        "\n\n最終coverage評価:\n" + json.dumps(assessment.model_dump(), ensure_ascii=False) +
        "\n\n取得上の制限:\n- " + ("\n- ".join(coverage_limits) if coverage_limits else "特記事項なし")
    )
    if not context_mode:
        common_user += "\n\n根拠:\n" + corpus
    if citation_mode:   # 段 4: 書く段で主張ごとの出典番号を持たせる（書いた後の付け直し・弱めに頼らない）
        system += CITE_RULE
    if search_mode:
        system += (
            "根拠の見出しの「質: 一次・二次・低」は資料の質の印です。一次資料（公式・論文・規格・メーカー）を優先し、"
            "質が低の資料だけを根拠に事実を断定しない（使うなら「〜とされる」と留め、一次資料が無いと書く）。"
            "要約・結論に書く重要な主張は、独立した（別の組織の）2つ以上の出典を付ける。1組織の出典しか無い主張は単独の出典と明記する。"
        )
    section_specs = [
        ("エグゼクティブサマリー", "重要な結論、判断根拠、利用者への影響を先にまとめる"),
        ("調査範囲と方法", "検索範囲、資料種別、評価方法、取得限界を監査可能に示す"),
        ("主要分析", "サブ質問を漏れなく横断し、複数資料を比較・反証する"),
        ("構造・機能・統合評価", "コード、関数、変数、データフロー、依存、テスト、統合可能性を詳述する"),
        ("矛盾と不確実性", "資料間の食い違い、source freshness、未確認事項、推論を区別する"),
        ("結論と次の行動", "優先順位付きの結論、実施案、検証方法を具体化する"),
    ]
    from app.workflows import research_quality as rq
    from app.workflows import research_writing as rw

    question_kind = rw.classify_question(query)
    if writing_mode:   # 段 3: 問いの種類で型を変える（冒頭の結論＋確信度・表・限界と反対の見方・洞察の節）
        section_specs = rw.section_specs(question_kind)
        system += (
            "レポートの型: 冒頭の章は結論3〜5行・確信度・最大の不確かさを必ず含める。比較の軸が2つ以上ある箇所はMarkdownの表にする"
            "（セルには数値と条件と[番号]。資料に無いセルは「資料なし」と書き、推測で埋めない）。"
            "「限界・不確かな点・反対の見方」の章では結論への反対の見方を必ず示す。"
        )

    # 章ごとの担当範囲を先に決め、同じ事実を複数の章に書かせない（章は並列に書くので互いの内容を知らない）
    scope = "\n".join(f"- {t}: {rq.SECTION_SCOPE[t]}" for t, _ in section_specs if t in rq.SECTION_SCOPE)
    common_user += "\n\n章の担当範囲（他章の担当の内容は繰り返さず、必要なら参照だけにする）:\n" + scope
    incomplete: list[str] = []
    requested_tokens = 0
    section_budget = max_report_tokens // min(len(section_specs), 6)   # 章が 7 になっても 1 章の予算を縮めない（要約が途切れる原因の 1 つ）
    gate = asyncio.Semaphore(max(1, int(llm_parallel)))

    async def write_section(title: str, instruction: str, widen: int = 1) -> tuple[str, bool, int, bool]:
        # 章どうしは依存しない（どれも根拠一式だけを入力にする）ので、空き枠の数だけ同時に書く。
        # 総予算を6章へ均等配分する。一章だけが使い切って後半章を欠落させない。
        # 128K設定では一章あたり約21Kまで継続できる。
        # widen: 本文が空だった章の書き直しで、最初の枠を広げる倍率（思考を切れないと分かっていない相手が、同じ枠をまた思考で使い切らないように）
        initial_tokens = min(4096, max(1024, section_budget - min(4096, section_budget // 3))) * widen
        tail = (
            f"\n\nこの応答では「## {title}」章だけを書いてください。{instruction}。"
            "他章へ進まず、章を省略・途中終了しないでください。完結した末尾に必ず " + SECTION_COMPLETE + " を付けます。"
        )
        if context_mode:
            # 章ごとに、その章に必要なメモと塊だけを渡す（全章に同じ生の抜粋を渡さない）。文脈の超過は段階的に切り詰める
            focus = f"{title} {instruction} {plan.objective}"
            memo, memo_refs = ("", set()) if chunks_only else rc.render_notes(notes or [], number_of, focus)
            notes_refs_all.update(memo_refs)

            async def make_messages(scale: float) -> list[dict]:
                part = await rc.build_corpus(sources, fulltext, focus, max_chars=int(max_context_chars * scale / 2.5), key_of=_source_key)
                memo_part = "" if chunks_only else (
                    f"\n\n学びのメモ（出典番号・条件・元の塊つき。メモは目次で、根拠は元の塊と下の塊。数値は条件とセットで書く）:\n{memo or '（なし）'}")
                body = f"{common_user}{memo_part}\n\n根拠（この章に関連する塊）:\n{part}{tail}"
                return [{"role": "system", "content": system}, {"role": "user", "content": body}]

            messages = []
        else:
            messages = [{"role": "system", "content": system}, {"role": "user", "content": f"{common_user}{tail}"}]
        requested = initial_tokens
        async with gate:
            if context_mode:
                text = None
                for scale in rc.SHRINK_SCALES:
                    messages = await make_messages(scale)
                    try:
                        text = await complete(messages, max_tokens=initial_tokens)
                        break
                    except Exception as exc:  # noqa: BLE001
                        if not rc.is_context_overflow(exc) or scale == rc.SHRINK_SCALES[-1]:
                            raise
            else:
                text = await complete(messages, max_tokens=initial_tokens)
            section_used = initial_tokens
            complete_marker = SECTION_COMPLETE in text
            last_output = text
            merged = text.replace(SECTION_COMPLETE, "").strip()
            continuation_count = 0
            while _has_body(merged) and not complete_marker and continuation_count < 8:     # 本文が空なら「続き」は無い（書き直しへ）
                available = section_budget - section_used
                if available < 512:
                    break
                continuation_tokens = min(4096, available)
                followup = (
                    "直前の章が出力上限で途切れました。新しい見出しや前置きを付けず、最後の文の続きから同じ章だけを完結させ、"
                    f"末尾に{SECTION_COMPLETE}を付けてください。"
                )
                try:
                    continuation = await complete(
                        messages + [{"role": "assistant", "content": merged}, {"role": "user", "content": followup}],
                        max_tokens=continuation_tokens,
                    )
                except Exception as exc:  # noqa: BLE001  続きの失敗で、書けた分を捨てない
                    cut[title] = _failure_reason(exc)
                    break
                requested += continuation_tokens
                section_used += continuation_tokens
                complete_marker = SECTION_COMPLETE in continuation
                last_output = continuation
                merged = _merge_continuation(merged, _unwrap(continuation))
                continuation_count += 1
        return _close_fence(_unwrap(merged)), complete_marker, requested, _chapter_progress_complete(merged, _unwrap(last_output))

    completed_sections = 0
    cut: dict[str, str] = {}     # 続きの呼び出しが失敗して、途中までになった章（題 → 理由）
    if section_progress:
        section_progress(0, len(section_specs))

    async def safe_section(title: str, instruction: str) -> tuple[str, bool, int, bool] | str:
        # 1 章の失敗で全体を止めない: 失敗か、本文が空なら 1 回だけ書き直し、それでも駄目なら理由を返す（Job の中止＝CancelledError はそのまま通す）
        nonlocal completed_sections
        reason, widen = "", 1
        for _ in range(2):
            try:
                result = await write_section(title, instruction, widen)
            except Exception as exc:  # noqa: BLE001
                reason = f"LLM の呼び出しに失敗。{_failure_reason(exc)}"
                continue
            if not _has_body(result[0]):
                reason, widen = "モデルの返事に本文がありませんでした", 3
                continue
            if result[3]:  # A stricter UI signal than the existing synthesis stop marker.
                completed_sections += 1
                if section_progress:
                    section_progress(completed_sections, len(section_specs))
            return result
        return reason

    summary_repaired = False
    results = list(await asyncio.gather(*(safe_section(title, instruction) for title, instruction in section_specs)))
    if all(isinstance(item, str) for item in results):
        raise RuntimeError(f"Deep Researchの章をどれも生成できませんでした（{results[0]}）")
    summary_title = section_specs[0][0]
    if not isinstance(results[0], str) and not results[0][1]:
        # 冒頭の要約が途切れた（Q12）: 結論が 1 項目で終わる。簡潔に書く指示で 1 回だけ書き直し、完結したときだけ採る
        try:
            again = await write_section(summary_title, section_specs[0][1] + "。簡潔に（800字以内）まとめ、必ず最後まで書き切る")
            if again[1]:
                cut.pop(summary_title, None)
                results[0] = (again[0], True, results[0][2] + again[2], again[3])
                summary_repaired = True
                if again[3]:
                    completed_sections += 1
                    if section_progress:
                        section_progress(completed_sections, len(section_specs))
        except Exception:  # noqa: BLE001
            pass
    sections: list[str] = []
    missing: list[dict] = []     # 書けなかった章（題と理由）。報告・検証の状態・進捗に出す
    for (title, _), item in zip(section_specs, results):   # 入れた順に並べる（完了順にしない）
        if isinstance(item, str):
            sections.append(_missing_chapter(title, item))
            missing.append({"title": title, "reason": item})
            continue
        merged, marker, requested, _ = item
        requested_tokens += requested
        if not marker:
            incomplete.append(title)
        sections.append(merged)
    if missing:
        logger.warning("Deep Research で書けなかった章があります: %s", "、".join(f"{m['title']}（{m['reason']}）" for m in missing))
    if cut:
        logger.warning("Deep Research で途中までになった章があります: %s", "、".join(f"{t}（{r}）" for t, r in cut.items()))
    if missing:
        if section_missing:
            section_missing(completed_sections, len(section_specs), missing)
    report = "\n\n".join(sections).strip()
    from app.workflows.research_verify import sanitize_citations

    report, stray_marks = sanitize_citations(report)   # 生成側で混じる英字の出典の印（[RD] など）を直す（[R12]→[12]・番号の無い印は消す）
    # 重複の統合（同じ事実は 1 か所へ）→ 章ごとの最後の編集（検査つき）
    report, merged_dups = rq.dedupe_report(report)
    edit_stat: dict = {}
    if edit_pass:
        report, edit_stat = await rq.edit_sections(report, complete, gate)
        report, more_dups = rq.dedupe_report(report)
        merged_dups += more_dups
    metrics = citation_metrics(report, len(sources))
    metrics["stray_citation_marks"] = stray_marks
    metrics["duplicates_merged"] = len(merged_dups)
    metrics["edit_pass"] = edit_stat
    if writing_mode:
        metrics["writing"] = rw.structure_report(report, question_kind)
    if context_mode:
        metrics["context"] = {"notes": len(notes or []), **rc.notes_report_consistency(notes_refs_all, report, len(sources))}
    section_metrics = {
        "section_count": len(sections), "completed_sections": len(sections) - len(incomplete) - len(missing),
        "possibly_truncated_sections": incomplete, "cut_sections": [{"title": t, "reason": r} for t, r in cut.items()], "requested_token_budget": requested_tokens,
    }
    section_metrics["summary_repaired"] = summary_repaired
    metrics.update(section_metrics)
    min_diversity = min(6, len(sources))
    if metrics["invalid_citations"] or metrics["citation_coverage"] < 0.55 or metrics["cited_sources"] < min_diversity:
        revision = (
            "次の草稿は引用検証に不合格です。根拠にない内容を削除し、各事実段落へ有効な[番号]を付け、"
            f"少なくとも{min_diversity}件の異なる根拠を使って全面改稿してください。存在しない番号は禁止です。\n\n"
            f"草稿:\n{report}\n\n根拠:\n{corpus}"
        )
        try:
            if context_mode:
                revised = await rc.complete_shrinking(
                    complete, lambda sc: [{"role": "system", "content": system}, {"role": "user", "content": revision.replace(corpus, corpus[: int(len(corpus) * sc)])}],
                    max_tokens=8192)
            else:
                revised = await complete([{"role": "system", "content": system}, {"role": "user", "content": revision}], max_tokens=8192)
            revised = _unwrap(revised)
            revised_metrics = citation_metrics(revised, len(sources))
            if len(revised) >= int(len(report) * 0.85) and not revised_metrics["invalid_citations"] and (
                revised_metrics["citation_coverage"], revised_metrics["cited_sources"]
            ) >= (metrics["citation_coverage"], metrics["cited_sources"]):
                report, metrics = revised, revised_metrics
                metrics.update(section_metrics)
                metrics["revised"] = True
        except Exception:
            pass
    metrics.setdefault("revised", False)
    # 中身の検証: 引用先の本文が文を支えているか。弱い文だけを一度直させ、残ったものは末尾に並べる
    from app.workflows.claim_check import check_claims, weak_claims_note

    claims = check_claims(report, sources)
    if claims["weak"]:
        try:
            listing = "\n".join(f"- {item['sentence']}（引用 {item['cited']}）" for item in claims["weak"][:20])
            fix = (
                "次のレポートで、引用先の本文に支えられていない文があります。下の文だけを、引用先の内容に合わせて"
                "書き直すか、支えられない部分を削ってください。他の文・章立て・引用番号の体系は変えず、"
                "レポート全体を返してください。\n\n支えが弱い文:\n" + listing +
                f"\n\nレポート:\n{report}\n\n根拠:\n{corpus}"
            )
            fix_tokens = max(8192, min(max_report_tokens, 16384))
            if context_mode:
                revised = await rc.complete_shrinking(
                    complete, lambda sc: [{"role": "system", "content": system}, {"role": "user", "content": fix.replace(corpus, corpus[: int(len(corpus) * sc)])}],
                    max_tokens=fix_tokens)
            else:
                revised = await complete([{"role": "system", "content": system}, {"role": "user", "content": fix}], max_tokens=fix_tokens)
            revised = _unwrap(revised)
            revised_claims = check_claims(revised, sources)
            revised_metrics = citation_metrics(revised, len(sources))
            if (len(revised) >= int(len(report) * 0.8) and not revised_metrics["invalid_citations"]
                    and revised_claims["weak_claims"] < claims["weak_claims"]):
                report, claims = revised, revised_claims
                metrics.update({k: v for k, v in revised_metrics.items()})
                metrics["claims_revised"] = True
        except Exception:
            pass
    metrics.setdefault("claims_revised", False)
    metrics.update({"claims_checked": claims["claims_checked"], "weak_claims": claims["weak_claims"],
                    "supported_ratio": claims["supported_ratio"]})
    if missing:
        report, still = _keep_missing_notices(report, missing)
        metrics["completed_sections"] += len(missing) - len(still)
        if len(still) != len(missing) and section_missing:
            section_missing(metrics["completed_sections"], len(section_specs), still)
        missing = still
    metrics["missing_sections"] = missing
    metrics["evidence"] = evidence_stats      # 選んだ件数・LLM に届いた件数・全文で届いた件数（引用した資料の数の上限が分かる）
    if weak_note:
        report += weak_claims_note(claims)
    return report, metrics


def _citation_view(outcome: dict) -> dict:
    """画面用: 主張ごとの根拠の箇所と、段 4 の処置（付け直し・弱めた・文言を合わせた）。根拠か処置のある主張だけ（上限 200）。"""
    rows = [{"id": c["id"], "text": c["text"][:300], "verdict": c["verdict"], "action": c.get("citation_action") or ("removed" if c.get("removed") else None),
             "evidence": c.get("evidence"), "cited": c.get("cited")}
            for c in outcome["claims"] if (c.get("evidence") or c.get("citation_action")) and not c.get("merged")]
    return {"claims": rows[:200], "record": outcome.get("citation_stage")}


async def _snowball_step(query: str, plan: "DeepPlan", academic_gated: bool, source_by_key: dict[str, dict], state: dict,
                         links: Any, embed: Any, emit: Callable[..., None], round_number: int, pool: int) -> None:
    """段 2b: 学術の問いか DOI つきの資料があるときだけ、引用をたどって関連する資料を加える（失敗しても調査は続ける）。"""
    from app.workflows import research_relevance as rr
    from app.workflows import research_snowball as rsn

    sources = list(source_by_key.values())
    if not rsn.is_eligible(rr.is_academic_question(query), "academic" in plan.source_types and not academic_gated, sources):
        state["skipped_reason"] = "not_academic"
        return
    if links is None:
        from app.workflows import external_search

        links = external_search.openalex_links
    emit("snowball", "引用をたどって関連する資料を探す", round_number)
    try:
        items = await rsn.run_once(query, sources, state, links=links, key_of=_source_key, embed=embed)
    except Exception as exc:  # noqa: BLE001  たどりの失敗で調査全体を落とさない
        state["skipped_reason"] = f"error:{type(exc).__name__}"
        return
    for item in items:
        if len(source_by_key) >= pool:
            break
        source = _normalize_source(item, "academic", query)
        source["source"] = "academic:OpenAlex 引用"
        source_by_key[_source_key(source)] = source
    emit("snowball_done", f"引用のたどり: {len(items)}件を追加（後方 {state['backward']}・前方 {state['forward']}・既知の割合 {state['overlap']}）", round_number)


def _research_progress(phase: str, ledger: Any, details: dict[str, Any]) -> dict | None:
    """Allowlist work counts; never substitute model confidence for evidence coverage."""
    if phase in {"scale", "preview", "intent", "plan", "plan_fallback", "style", "plan_ready"}:
        return {"stage": "strategy", "completed": int(phase == "plan_ready"), "total": 1, "unit": "steps"}
    if phase in {"round", "search", "github", "fetch", "notes", "assess", "coverage", "snowball", "snowball_done"}:
        from app.workflows.research_verify import COLLECT_STAGES

        budget = ledger.snapshot()
        total = sum(budget["allocated"][stage] for stage in COLLECT_STAGES)
        used = sum(budget["used"][stage] for stage in COLLECT_STAGES)
        return {"stage": "collection", **({"completed": used, "total": total, "unit": "search_calls"} if total else {})}
    if phase in {"synthesize_sections", "synthesize_missing"}:
        if isinstance(details.get("sections_done"), int) and details.get("sections_total"):
            return {"stage": "analysis", "completed": details["sections_done"], "total": details["sections_total"], "unit": "sections"}
        return {"stage": "analysis"}
    if phase == "synthesize":
        return {"stage": "analysis"}
    if (phase.startswith("verify") and phase != "verify") or phase == "links":
        if details.get("claims_total"):
            done = details.get("claims_done")
            if isinstance(done, int) and not isinstance(done, bool):
                return {"stage": "verification", "completed": done, "total": details["claims_total"], "unit": "claims"}
        return {"stage": "verification"}
    return None


async def _oa_candidate_urls(paper: dict, resolve_oa) -> list[str]:
    """論文の本文の取り先の候補（優先順）。検索元が持つ URL（PDF・OpenAlex の場所）→ 無ければ DOI から調べる（resolve_oa は文字列でもリストでも）。"""
    meta = paper.get("meta") or {}
    urls = [str(meta.get("pdf") or ""), *[str(u) for u in (meta.get("oa_urls") or [])], str(meta.get("oa") or "")]
    urls = list(dict.fromkeys(u for u in urls if u.startswith("http")))
    if not urls and "doi.org/" in str(paper.get("url") or ""):
        found = await resolve_oa(paper["url"])
        urls = [u for u in ([found] if isinstance(found, str) else list(found or [])) if u]
    return urls


async def run_deep_research(
    query: str, *, complete: Complete, web_search: Search, academic_search: Search,
    page_fetch: Fetch, specialized_search: SpecializedSearch | None = None,
    progress: Progress | None = None,
    max_rounds: int = 4, max_search_calls: int = DEEP_CALLS,
    max_evidence_chars: int = 90_000, max_report_tokens: int = 32_768,
    requested_source_types: list[str] | None = None, preserve_academic_only: bool = False,
    initial_sources: list[dict] | None = None,
    max_sources: int = 36, llm_parallel: int = 1, verify: bool = True, verify_time_budget_s: float | None = None,
    verify_parallel: "int | Callable[[], int] | None" = None,
    context_mode: bool = False, search_mode: bool = False, writing_mode: bool = False, citation_mode: bool = False, resolve_oa: Callable[[str], Awaitable[str]] | None = None,
    check_links: "Callable[[list[str]], Awaitable[dict[str, str]]] | None" = None,
    scale_mode: bool = False, roles: "dict[str, Complete] | None" = None,
    plan_only: bool = False, plan_override: dict | None = None, plan_fallback: str = "", role_notes: list[str] | None = None,
    chunks_only_mode: bool = False, embed: "Callable[[list[str]], Awaitable[list[list[float]]]] | None" = None,
    oa_fetch_per_round: int = 3, search_notes: list[str] | None = None,
    snowball_mode: bool = False, snowball_links: "Callable[[str, int], Awaitable[dict[str, list[dict]]]] | None" = None,
    style: str = "", compare_auto: bool = False, compare_n: int = 8, compare_allowed: bool = True,
    intent_mode: bool = False, assumptions: list[str] | None = None,
    dig_auto: bool = False, dig_depth: int = 2, dig_max_concepts: int = 6,
    academic_for_dig: bool = True,
    explicit_search_limit: bool = False,
) -> dict:
    # LLM 呼び出しの数と最大同時数を測る（llm_parallel=1 なら従来どおり 1）。段 5: 役割（search・extract・verify・write）ごとの数も数える
    llm_stats: dict[str, Any] = {"calls": 0, "active": 0, "max_active": 0, "by_role": {}}
    raw_complete = complete
    started = time.monotonic()
    stage_log: list[dict] = []     # 物差し用: 段の名前・開始からの秒・その時点の LLM 呼び出し数

    def _counted(role: str, fn: Complete) -> Complete:
        async def call(*args: Any, **kwargs: Any) -> str:
            llm_stats["calls"] += 1
            llm_stats["by_role"][role] = llm_stats["by_role"].get(role, 0) + 1
            llm_stats["active"] += 1
            llm_stats["max_active"] = max(llm_stats["max_active"], llm_stats["active"])
            try:
                return strip_thinking(await fn(*args, **kwargs), json_reply=bool(kwargs.get("response_format")))
            finally:
                llm_stats["active"] -= 1
        return call

    c_search, c_extract, c_verify, c_write = (_counted(r, (roles or {}).get(r) or raw_complete) for r in ("search", "extract", "verify", "write"))

    from app.workflows import research_broad as rbroad
    from app.workflows import research_budget as rbud

    flow = rbud.flow(style if compare_allowed else "survey")     # 進め方の数。守る資料・秘密の会話では標準のまま
    clock = rbroad.Clock(started, flow.limit_s)
    c_search, c_extract = clock.wrap(c_search, rbroad.COLLECT_PART), clock.wrap(c_extract, rbroad.COLLECT_PART)
    ledger = None

    def emit(phase: str, label: str, round_number: int = 0, **details: Any) -> None:
        stage_log.append({"phase": phase, "t": round(time.monotonic() - started, 1), "llm_calls": llm_stats["calls"]})
        if progress:
            metric = _research_progress(phase, ledger, details)
            progress(phase, label, round_number, {
                **details, "llm_calls": llm_stats["calls"],
                **({"research_progress": metric} if metric is not None else {}),
            })

    # 段 5: 問いの種類で規模を決める（語の規則だけ・LLM なし）
    scale = None
    fetch_limit = 8
    read_depth = 1.0
    if scale_mode and not explicit_search_limit:
        from app.workflows import research_scale

        scale = research_scale.decide(query, max_rounds, max_search_calls, max_sources)
        max_rounds, max_search_calls, max_sources, fetch_limit = scale.rounds, scale.search_calls, scale.max_sources, scale.fetch_per_round
        read_depth = scale.read_depth
        emit("scale", f"問いの種類「{scale.kind}」で規模を決定: {scale.rounds}周・検索{scale.search_calls}回・本文{scale.fetch_per_round}件/周・出典{scale.max_sources}件", details=scale.as_dict())
    fetch_limit = flow.fetch or fetch_limit
    from app.workflows import research_relevance as rr

    from app.workflows.research_verify import BudgetLedger

    ledger = BudgetLedger(max_search_calls, verify=verify)  # 検索の予算を段ごとに予約（不足の補完・矛盾と反証は検証の段のために残す）
    search_calls = 0
    preview = ""
    # 1 回を明示した場合は、根拠を集めるために唯一の枠を残す。
    if (search_mode and not plan_override and "web" in (requested_source_types or ["web"])
            and not (explicit_search_limit and max_search_calls == 1)):
        # 段 2: 計画の前に下見の検索を 1 回（LLM は呼ばない・検索予算の「概観」から 1 件）
        emit("preview", "下見の検索で計画の手がかりを集める")
        if ledger.take("overview"):
            search_calls += 1
            try:
                found = await web_search(query[:300], 6)
                preview = "\n".join(f"- {str(r.get('title') or '')[:120]}: {str(r.get('snippet') or '')[:200]}" for r in found[:6])
            except Exception:  # noqa: BLE001  下見の失敗で調査は止めない
                preview = ""
    # 求めていることのブレスト（dr_intent）: 計画の前。確認済みの計画（plan_override）には結果が入っているので、やり直さない
    intent_rec: dict | None = None
    intent_hint = ""
    # 報告の「前提」を利用者が直して調べ直すとき（画面の「前提を直して調べ直す」）。確認済みの計画では計画の中の前提が正
    fixed_assumptions = [" ".join(str(a).split())[:200] for a in (assumptions or []) if str(a).strip()][:5]
    if intent_mode and not plan_override:
        from app.workflows import research_brainstorm as rb

        emit("intent", "求めていることを整理しています")
        try:
            intent_rec = await rb.brainstorm(query, complete=c_search, web_search=web_search, searchable=compare_allowed and "web" in (requested_source_types or ["web"]))
        except Exception as exc:  # noqa: BLE001  ブレストの失敗で調査は止めない
            intent_rec = {"ok": False, "errors": [f"error:{type(exc).__name__}"]}
        if intent_rec.get("ok"):
            if fixed_assumptions:     # 利用者が直した前提は、ブレストが置いた前提より優先する
                intent_rec["adopted"]["assumptions"] = [{"text": a} for a in fixed_assumptions]
            intent_hint = rb.plan_hint(intent_rec["adopted"])
    if fixed_assumptions and not intent_hint and not plan_override:
        intent_hint = "利用者が確認した前提・条件（検索語と絞りに反映する）: " + " / ".join(fixed_assumptions)
    emit("plan", "調査計画を作成中")
    plan_problems: list[str] = []
    if plan_override:
        plan = DeepPlan.model_validate(plan_override)
    else:
        plan = await _make_plan(query, c_search, preview, search_mode, intent_hint, plan_problems, guide=rbroad.PLAN_GUIDE if flow.overview else "")
        if intent_rec and intent_rec.get("ok"):
            plan.intent = rb.plan_record(intent_rec)
            if plan.intent.get("shape") == "compare" and plan.shape != "compare" and plan_problems:
                plan.shape = "compare"      # 計画の LLM が使えず固定の計画になったときだけ、ブレストの勧めで形を決める
        if fixed_assumptions:
            plan.intent = {**plan.intent, "assumptions": fixed_assumptions}
    # 固定の計画に落ちた理由（落ちていなければ空）。確認済みの計画で再開したときは、確認の前の理由（引数）を引き継ぐ
    plan_fallback = plan_problems[0] if plan_problems else (plan_fallback if plan_override else "")
    if plan_fallback:
        emit("plan_fallback", f"調査の計画を作れなかったため、固定の検索語で調べます（{plan_fallback}）", plan_fallback=plan_fallback)
    if requested_source_types:
        allowed = {"web", "academic", "github", "patent", "market", "direct", "rag", "local_code", "knowledge"}
        selected_types = [value for value in requested_source_types if value in allowed]
        if selected_types:
            plan.source_types = list(dict.fromkeys(selected_types))[:6]
    academic_gated = False
    # Only the owner-verified interactive chat route may override the language
    # heuristic. A generic workflow/MCP source list cannot grant this.
    academic_only = preserve_academic_only is True and set(requested_source_types or ()) == {"academic"}
    if (search_mode and not plan_override and not academic_only
            and "academic" in plan.source_types and not rr.is_academic_question(query)):
        # 自動・複数情報源では、学術向きでない問いに無関係な論文を混ぜない。
        plan.source_types = [t for t in plan.source_types if t != "academic"] or ["web"]
        academic_gated = True
    # 段 2b: 引用のたどり（dr_snowball）。守る資料・秘密の会話・外部調査の禁止では常に切（DOI・題名を OpenAlex へ送らない）
    snow = None
    if snowball_mode:
        from app.workflows import research_snowball as rsn

        snow = rsn.new_state()
        from app.security import offline as _off

        if _off.in_confidential_scope() or _off.external_research_blocked():
            snow["skipped_reason"], snowball_mode = "protected", False
    # 調べ方ごとの予算の配り直し（設計 §4）: 比べる・掘る・一次資料を掘るは、ふつうの周回を減らして段の分を空ける（上乗せしない）
    final_style, style_reason = rbud.decide(style, plan.shape, str(plan.intent.get("shape") or ""), compare_auto, dig_auto)
    before_budget = {"rounds": max_rounds, "calls": max_search_calls, "sources": max_sources, "verify_s": verify_time_budget_s}
    if verify_time_budget_s is None and final_style != "survey":
        from app.workflows import research_keys as _rk

        verify_time_budget_s = 60.0 * _rk.limits()["verify_minutes"]
        before_budget["verify_s"] = verify_time_budget_s
    budget_new = rbud.apply(final_style if compare_allowed else "survey", max_rounds, max_search_calls, max_sources, verify_time_budget_s)
    if explicit_search_limit:
        # 主台帳の 1 実行の上限。個別の提供元への通信・別段・再開との合算ではない。
        budget_new["calls"] = min(budget_new["calls"], max_search_calls)
    if budget_new["changed"]:
        taken_preview = ledger.total_used
        max_rounds, max_search_calls, max_sources, verify_time_budget_s = budget_new["rounds"], budget_new["calls"], budget_new["sources"], budget_new["verify_s"]
        ledger = BudgetLedger(max_search_calls, verify=verify and flow.followup)
        for _ in range(taken_preview):
            ledger.take("overview")
        oa_fetch_per_round += rbud.TABLE[final_style].oa_extra
    until = rbud.TABLE[final_style].until if compare_allowed else "covered"      # 集めるのをいつやめるか
    budget_record = rbud.record(final_style, style_reason, before_budget, budget_new)
    # 調べ方と勧めを、計画ができた時点で画面へ知らせる（勧めを調査の終わりまで待たせない）
    emit("style", f"調べ方: {budget_record['label']}", style={k: budget_record[k] for k in ("style", "label", "reason")})
    emit("plan_ready", f"{len(plan.sub_questions)}個の検証項目を計画", details=plan.model_dump())
    if plan_only:   # 計画の確認（dr_plan_confirm）: ここで止めて計画を返す。続きは plan_override で再開する
        return {"mode": "deep_plan", "plan": plan.model_dump(), "plan_fallback": plan_fallback, "scale": scale.as_dict() if scale else None, "sources": [], "budget": budget_record,
                "llm": {"calls": llm_stats["calls"], "by_role": llm_stats["by_role"]}}
    pending = list(plan.search_queries)
    purposes: dict[str, str] = {}      # 検索語 → 何を知るためか（段 2）
    for q_text, purpose in zip(plan.search_queries, plan.query_purposes):
        purposes[" ".join(q_text.split()).casefold()] = purpose[:200]
    oa_done: set[str] = set()
    seen_queries: set[str] = set()
    source_by_key: dict[str, dict] = {}
    fetched_urls: set[str] = set()
    inspected_repositories: set[tuple[str, str]] = set()
    coverage_limits: list[str] = [f"調査の計画を作れず、固定の検索語で調べた（{plan_fallback}）"] if plan_fallback else []
    rounds = 0
    assessment = DeepAssessment()
    from app.workflows import research_context as rc

    fulltext: dict[str, str] = {}     # 段 1: 取得した本文の全体（資料の dict には載せない＝保存・応答を太らせない）
    notes: list[dict] = []
    noted_keys: set[str] = set()
    notes_stats = {"calls": 0, "raw": 0, "kept": 0}
    use_notes = context_mode and not chunks_only_mode and not flow.overview      # 観点ごとの一覧は資料から直に書く
    objective_stop = context_mode or scale_mode      # 止め条件: 自己採点（coverage・sufficient）でなく、新しい成果が 2 周なし
    stale_rounds = 0
    stop_reason = "max_rounds"
    query_history: list[tuple[str, list[float] | None]] = []
    dedup_dropped = 0
    relevance_method = ""

    for item in initial_sources or []:
        source = _normalize_source(item, str(item.get("source") or "provided"), query)
        key = _source_key(source)
        if key:
            source_by_key[key] = source

    url_re = re.compile(r"https?://[^\s<>()\]\[\"']+")
    for url in url_re.findall(query):
        source = _normalize_source({"title": url, "url": url}, "direct URL", query)
        source_by_key[_source_key(source)] = source

    searches: list[dict] = []      # 頼んだ検索の記録。failed は空 = 返った。上限で切った検索は「時間の上限」のまま残る

    def safe_search(callback: Search, search_query: str, limit: int, provider: str) -> Awaitable[list[dict]]:
        record = {"provider": provider, "query": search_query, "failed": "時間の上限"}
        searches.append(record)

        async def work() -> list[dict]:
            try:
                found = [_normalize_source(item, provider, search_query) for item in await callback(search_query, limit)]
                record["failed"] = ""
                return found
            except Exception as exc:
                record["failed"] = type(exc).__name__
                coverage_limits.append(f"{provider}検索「{search_query[:80]}」: {type(exc).__name__}")
                return []
        return work()

    for round_number in range(1, max(2, min(max_rounds, 6)) + 1):
        queries = []
        for candidate in pending:
            normalized = " ".join(candidate.split()).casefold()
            if normalized and normalized not in seen_queries:
                seen_queries.add(normalized)
                queries.append(candidate[:500])
            if len(queries) >= flow.queries:
                break
        if search_mode and queries:
            queries, dropped = await rr.dedupe_queries(queries, query_history, embed)   # 段 2: 意味が同じ検索語は 1 つに
            dedup_dropped += dropped
        if not queries:
            stop_reason = "no_new_queries"
            break
        rounds = round_number
        stage = "overview" if round_number == 1 else "quantitative" if round_number == 2 else "origin"
        emit("round", f"探索ラウンド {round_number}/{max_rounds}", round_number, queries=queries,
             purposes=[purposes.get(" ".join(x.split()).casefold(), "") for x in queries] if search_mode else None)
        tasks: list[Awaitable[list[dict]]] = []
        if "web" in plan.source_types:
            for search_query in queries:
                if not ledger.take(stage):
                    break
                tasks.append(safe_search(web_search, search_query, flow.results, "web"))
                search_calls += 1
        if "academic" in plan.source_types:
            for search_query in queries[:3]:
                if not ledger.take(stage):
                    break
                tasks.append(safe_search(academic_search, search_query, 4, "academic"))
                search_calls += 1
        if specialized_search is not None:
            for source_type in ("patent", "market", "rag", "local_code", "knowledge"):
                if source_type not in plan.source_types:
                    continue
                for search_query in queries[:2]:
                    if not ledger.take(stage):
                        break
                    async def search_specialized(q: str, limit: int, kind: str = source_type) -> list[dict]:
                        return await specialized_search(kind, q, limit)
                    tasks.append(safe_search(search_specialized, search_query, 5, source_type))
                    search_calls += 1
        emit("search", f"{len(tasks)}件の検索を並列実行", round_number, search_calls=search_calls)
        limits_before = len(coverage_limits)
        batches = [b for b in await clock.gather(tasks, rbroad.COLLECT_PART) if isinstance(b, list)]
        if search_notes:   # 検索元の失敗（dblp のロボット確認・arXiv の混雑など）を数えて診断へ（同じ内容は 1 つ・回数つき）
            for note, count in Counter(search_notes).items():
                label = f"{note}（{count} 回）" if count > 1 else note
                if not any(x.startswith(note) for x in coverage_limits):
                    coverage_limits.append(label)
            search_notes.clear()
        search_failed = len(coverage_limits) > limits_before      # 断られた・失敗した検索があった周（結果が少ないことを「出尽くした」と読まない）
        new_count = 0
        known = set(source_by_key)
        for source in (item for batch in batches for item in batch):
            key = _source_key(source)
            if key and key not in source_by_key and len(source_by_key) < flow.pool:
                source_by_key[key] = source
                new_count += 1

        if snowball_mode and snow is not None and not snow["saturated"]:
            await _snowball_step(query, plan, academic_gated, source_by_key, snow, snowball_links, embed, emit, round_number, flow.pool)

        # GitHub repositoryはmetadata/tree/主要コード/静的symbol索引まで展開する。
        from app.workflows.github_research import extract_repositories, inspect_repository

        repo_inputs = [query] + [f"{source.get('url','')} {source.get('title','')}" for source in source_by_key.values()]
        # 既に調査済みのURLが入力先頭に残っていても、後続roundで発見した候補を
        # 上限より手前で切り捨てない。抽出後に既調査分を除外し、残枠だけを使う。
        repository_slots = max(0, 3 - len(inspected_repositories)) if "github" in plan.source_types else 0
        repos = [
            repo for repo in extract_repositories(repo_inputs, 12)
            if repo not in inspected_repositories
        ][:repository_slots]
        if repos:
            emit("github", f"GitHubリポジトリ {len(repos)}件の構造を解析", round_number)
        repo_results = await clock.gather([inspect_repository(owner, repo, query) for owner, repo in repos], rbroad.COLLECT_PART)
        for repo, result in zip(repos, repo_results):
            inspected_repositories.add(repo)
            if isinstance(result, BaseException):
                if not clock.hit:
                    raise result
                coverage_limits.append(f"GitHub「{repo[0]}/{repo[1]}」: 時間の上限")
                continue
            coverage_limits.extend(str(error) for error in result.get("errors", []))
            for item in result.get("sources", []):
                source = _normalize_source(item, str(item.get("source") or "GitHub"), query)
                source["canonical_id"] = f"github:{repo[0].casefold()}/{repo[1].casefold()}:{source['title'].casefold()}"
                source_by_key[_source_key(source)] = source

        fetch_pool = [
            source for source in source_by_key.values()
            if source.get("url") and source["url"] not in fetched_urls
            and "github.com" not in str(source["url"]).casefold()
            and not str(source.get("source") or "").startswith("academic")
        ]
        # この周で見つけた資料を先に、検索語（観点）ごとに順番に読む。見つけた順の先頭から読むと、どの周も 1 周目の最初の検索語の結果を読み続け、
        # 不足を埋める検索語の結果は本文を読まないまま終わる（2026-12-23 実測）
        turns = _query_turns(fetch_pool)
        fetch_pool.sort(key=lambda s: (_source_key(s) in known, turns[id(s)]))
        if search_mode and len(fetch_pool) > fetch_limit:
            # 段 2: 読む資料は「質 × 問いとの関連」の上位（取得した順の先頭ではない）
            relevance_method = await rr.rank(query, fetch_pool, embed)
            fetch_pool.sort(key=lambda x: -rr.rank_key(x))
            if flow.overview:      # 観点の偏りを防ぐ。順番の中では関連の高い順
                turns = _query_turns(fetch_pool)
                fetch_pool.sort(key=lambda s: turns[id(s)])
        fetch_candidates = fetch_pool[:fetch_limit]
        if fetch_candidates:
            emit("fetch", f"{len(fetch_candidates)}ページの本文を取得", round_number)
        texts = await clock.gather([page_fetch(str(source["url"]), rc.FETCH_CHARS if context_mode else 6000) for source in fetch_candidates], rbroad.COLLECT_PART)
        for source, text in zip(fetch_candidates, texts):
            fetched_urls.add(str(source["url"]))
            if isinstance(text, BaseException):
                coverage_limits.append(f"本文取得「{str(source['url'])[:120]}」: {type(text).__name__}")
                continue
            if text and len(text) > len(str(source.get("snippet") or "")):
                source["snippet"] = text[:12_000]
                if context_mode:
                    fulltext[_source_key(source)] = text[: rc.FULLTEXT_KEEP]

        if search_mode and resolve_oa is not None:
            # 学術: 論文の本文（open access）を取る。書誌が持つ URL を先に、無ければ DOI から Unpaywall
            papers = [x for x in source_by_key.values() if x.get("kind") == "paper" and x.get("url") and x["url"] not in oa_done][:max(0, oa_fetch_per_round)]
            for paper in papers:
                if clock.over(rbroad.COLLECT_PART):
                    break
                oa_done.add(paper["url"])
                try:
                    candidates = await _oa_candidate_urls(paper, resolve_oa)
                except Exception as exc:  # noqa: BLE001
                    coverage_limits.append(f"論文本文の場所「{paper['url'][:100]}」: {type(exc).__name__}")
                    continue
                text = ""
                for oa_url in candidates[:3]:   # 出版社の版が取れなければ次（arXiv の版・HTML）へ。出版元の壁は回避しない
                    try:
                        text = await page_fetch(oa_url, rc.FETCH_CHARS)
                    except Exception as exc:  # noqa: BLE001
                        coverage_limits.append(f"論文本文「{oa_url[:100]}」: {type(exc).__name__}")
                        continue
                    if text and len(text) > len(str(paper.get("snippet") or "")):
                        break
                    text = ""
                if text:
                    paper["snippet"] = text[:12_000]
                    fulltext[_source_key(paper)] = text[: rc.FULLTEXT_KEEP]
                    paper["fulltext_from"] = "open_access"

        notes_added = 0
        if use_notes:
            # 学びのメモ: 新しく読んだ資料（本文を取れたもの優先）から、5 件ずつ最大 NOTE_CALLS_PER_ROUND 回。失敗しても調査は続く
            pool = [(k, src, fulltext.get(k) or str(src.get("snippet") or "")) for k, src in source_by_key.items() if k not in noted_keys]
            pool = [item for item in pool if len(item[2]) >= 200]
            pool.sort(key=lambda item: item[0] not in fulltext)
            for call_index in range(rc.NOTE_CALLS_PER_ROUND):
                batch = pool[call_index * rc.NOTE_BATCH:(call_index + 1) * rc.NOTE_BATCH]
                if not batch:
                    break
                emit("notes", f"{len(batch)}件の資料から学びのメモを作成", round_number)
                noted_keys.update(item[0] for item in batch)
                new_notes, st = await rc.extract_notes(c_extract, query + " / " + " / ".join(plan.sub_questions[:4]), batch, read_depth)
                notes.extend(new_notes)
                notes_added += len(new_notes)
                notes_stats["calls"] += 1
                notes_stats["raw"] += st.get("raw", 0)
                notes_stats["kept"] += st.get("kept", 0)
        if objective_stop:
            # 止め条件（段 1・5）: 成果＝新しいメモ（メモなしの形では新しい資料）が 2 周続けて無ければ終える。評価の呼び出しも省く
            gained = notes_added if use_notes else new_count
            stale_rounds = 0 if gained > 0 else stale_rounds + 1
            if stale_rounds >= 2 and round_number >= 2:
                stop_reason = "no_new_notes_2_rounds" if use_notes else "no_new_sources_2_rounds"
                coverage_limits.append(f"{'新しいメモ' if use_notes else '新しい資料'}が 2 周続けて出なかったため探索を終了（ラウンド {round_number}）")
                break

        current_sources = list(source_by_key.values())
        emit("assess", f"{len(current_sources)}件の根拠coverageを評価", round_number, new_sources=new_count)
        learned = "\n".join("- " + n["text"] for n in notes[-12:]) if search_mode else ""
        assessment = await _assess(query, plan, current_sources, round_number, c_search, learned, search_mode, need_primary=until == "primary")
        for q_text, purpose in zip(assessment.next_queries, assessment.next_purposes):
            purposes[" ".join(q_text.split()).casefold()] = purpose[:200]
        emit(
            "coverage", (f"未解決 {len(assessment.gaps)}件" if objective_stop else f"{_coverage_label(assessment)} · 未解決 {len(assessment.gaps)}件"),
            round_number, assessment=assessment.model_dump(), sources=len(current_sources),
        )
        if round_number < max_rounds and clock.over(rbroad.COLLECT_PART):
            stop_reason = "time_limit"
            break
        if until == "exhausted":      # 広く見渡す調べ方は、足りているかでなく、新しい資料が出なくなったかで止める
            found = sum(len(batch) for batch in batches)
            # 1 周目に 1 件も無いのは「出尽くした」ではないので、もう 1 周する（同じ資料ばかりが返ったときは 1 周目でも止める）
            if new_count <= flow.fresh_min * found and (new_count or round_number >= 2) and not search_failed:
                stop_reason = "no_new_sources"
                coverage_limits.append(f"新しい資料が増えなくなったため探索を終了（ラウンド {round_number}。{found} 件中 新しいもの {new_count} 件）")
                break
        elif not objective_stop and round_number >= 2 and len(current_sources) >= 12 and assessment.sufficient:
            stop_reason = "sufficient"
            break
        pending = assessment.next_queries
        if until == "exhausted" and not pending:
            pending = plan.sub_questions
        if not pending and round_number < 2:
            pending = [f"{query} limitations counter evidence", f"{query} implementation architecture integration"]
        if ledger.left(stage) <= 0:
            stop_reason = "search_budget"
            reserved = max_search_calls - ledger.total_used
            coverage_limits.append(
                f"探索枠を使い切りました（探索で{ledger.total_used}回使用、検証用に{reserved}回確保、合計上限{max_search_calls}回）"
            )
            break

    if not source_by_key:
        # Web を調べたときは Web の分だけで判断する（学術の検索は、断られても 0 件で返ることがある）
        name, asked = ("Web 検索", [s for s in searches if s["provider"] == "web"]) if any(s["provider"] == "web" for s in searches) else ("検索", searches)
        lost = [s for s in asked if s["failed"]]
        why = "" if not lost or len(lost) < len(asked) else (
            f"（時間の上限までに、{name}が 1 本も返りませんでした）" if all(s["failed"] == "時間の上限" for s in lost)
            else f"（{name} {len(lost)} 本が全部断られた・失敗しました）")
        raise RuntimeError(f"Deep Researchで根拠を取得できませんでした{why}")
    web = [s for s in searches if s["provider"] == "web"]
    web_record = {"total": len(web), "failed": sum(bool(s["failed"]) for s in web)}
    web_notice = (f"Web 検索 {web_record['total']} 本中 {web_record['failed']} 本が断られた・失敗したため、資料が少ない可能性があります。"
                  if flow.overview and web_record["failed"] else "")
    quality_counts = None
    if search_mode:
        from app.workflows.research_source_quality import apply_quality

        quality_counts = apply_quality(list(source_by_key.values()))
        relevance_method = await rr.rank(query, list(source_by_key.values()), embed)   # 全資料を 1 回で（正規化を揃える）
    selected = _select_evidence(list(source_by_key.values()), max_sources=max_sources, by_relevance=search_mode and not flow.overview)
    emit("synthesize", f"{len(selected)}件の根拠からレポートを統合", rounds)
    if verify and verify_time_budget_s is None:   # 設定（research:limits の verify_minutes）。件数ではなく時間で区切る
        from app.workflows import research_keys

        verify_time_budget_s = 60.0 * research_keys.limits()["verify_minutes"]
    check_lanes = max(1, verify_parallel() if callable(verify_parallel) else (verify_parallel or llm_parallel))
    checker = None
    if flow.overview and verify:      # 広く浅く: 観点が書けるたびに、根拠の文と照らし始める
        from app.workflows.research_check import Checker

        checker = Checker(selected, c_verify, parallel=check_lanes, budget_s=verify_time_budget_s, emit=lambda phase, label, **d: emit(phase, label, rounds, **d))
    writer = functools.partial(
        rbroad.write, clock=clock, full_chars=flow.full_chars, failed_queries=[s["query"] for s in web if s["failed"]], checker=checker,
        section_ready=lambda title, text: emit("section_ready", f"「{title}」を書きました", rounds, title=title, text=text)) if flow.overview else functools.partial(
        _synthesize, max_report_tokens=max_report_tokens, weak_note=not verify, context_mode=context_mode, fulltext=fulltext, notes=notes,
        search_mode=search_mode, writing_mode=writing_mode, citation_mode=citation_mode, chunks_only=chunks_only_mode)
    report, metrics = await writer(
        query, plan, selected, assessment, coverage_limits, c_write, max_context_chars=max_evidence_chars, llm_parallel=llm_parallel,
        section_progress=lambda done, total: emit("synthesize_sections", "レポートの章を作成", rounds, sections_done=done, sections_total=total),
        section_missing=lambda done, total, items: emit(
            "synthesize_missing", "書けなかった章: " + ("、".join(m["title"] for m in items) or "なし（全体の書き直しで補った）"), rounds,
            sections_done=done, sections_total=total, sections_missing=[m["title"] for m in items]),
    )
    missing_sections: list[dict] = metrics["missing_sections"]
    # 根っこまで掘る段: 検証と並べて走らせる（報告の本文が出来た時点で鍵の概念を拾える。検証の時間を待たせない）。守る資料・秘密の会話・外部調査の禁止では動かない
    dig_task: "asyncio.Task | None" = None
    dig_record: dict | None = None
    dig_depth_used = 0
    if final_style in ("dig", "primary"):
        if not compare_allowed:
            dig_record = {"ran": False, "skipped_reason": "protected"}
        else:
            from app.workflows import research_concepts as rcon

            dig_depth_used = rcon.clamp_depth(dig_depth) if final_style == "dig" else rbud.TABLE[final_style].depth
            cap_used = rcon.clamp_max(dig_max_concepts)
            if rbud.TABLE[final_style].concept_cap:
                cap_used = min(cap_used, rbud.TABLE[final_style].concept_cap)
            dig_task = asyncio.ensure_future(rcon.run_dig(
                query, complete=c_search, web_search=web_search, academic_search=academic_search if academic_for_dig else None, page_fetch=page_fetch,
                emit=lambda phase, label, **d: emit(phase, label, rounds, **d), digest=rcon.digest_of(report, notes),
                seeds=list(plan.intent.get("concepts") or []), depth=dig_depth_used, max_concepts=cap_used))
    elif final_style == "survey" and style_reason == "suggested_dig":
        emit("dig_suggest", "仕組み・原理を問う問いです。「根っこまで掘る」で調べ直すと、鍵の概念とそのつながりを図にできます", rounds)
    verification: dict | None = None
    if verify:
        from app.workflows.research_verify import verify_report

        async def followup_search(q: str) -> list[dict]:
            web, academic = await asyncio.gather(safe_search(web_search, q, 4, "web"), safe_search(academic_search, q, 3, "academic"))
            return web + academic

        async def followup_fetch(url: str) -> str:
            return await page_fetch(url, 6000)

        emit("verify_claims", "主張を引用先の本文と照合", rounds)
        try:
            outcome = await checker.finish(report, missing_sections=missing_sections, ledger=ledger) if checker else await verify_report(
                report, selected, complete=c_verify, ledger=ledger, search=followup_search if flow.followup else None, fetch=followup_fetch,
                key_only=flow.verify_key_only,
                parallel=check_lanes,
                emit=lambda phase, label, **d: emit(phase, label, rounds, **d),
                time_budget_s=clock.within(verify_time_budget_s), citation_stage=citation_mode, missing_sections=missing_sections,
            )
            report, selected = outcome["report"], outcome["sources"]
            search_calls = ledger.total_used
            verification = {
                "status": outcome["gate"]["status"], "blockers": outcome["gate"]["blockers"], "warnings": outcome["gate"]["warnings"],
                "counts": outcome["counts"], "claims_checked": len(outcome["claims"]),
                # 全部の主張を残す（先頭 200 件の打ち切りをやめた。sid=元の文の ID・ref=最も支えた出典の番号。保存の主張と ID で結ぶ）
                "stats": outcome.get("stats"), "health": outcome.get("health"), "citation_issues": outcome.get("citation_issues"),
                "claims": [{k: c.get(k) for k in ("id", "sid", "at", "ref", "text", "cited", "verdict", "facets", "quote", "reasons", "flags", "derivation",
                                                  "by", "dup_of", "per_source")}
                           for c in outcome["claims"]],
                "new_sources": len(outcome["new_sources"]), "revised": outcome["revised"], "budget": outcome["budget"],
                "internal_conflicts": outcome["internal_conflicts"],
            }
            verification["removed_numbers"] = outcome.get("removed_numbers")
            verification["quality"] = outcome.get("quality")
            verification["citation_audit"] = outcome.get("citation_audit")
            if citation_mode or checker:      # 広く浅くは、どの主張も根拠の文を持つので、いつも画面に出す
                verification["citation_stage"] = _citation_view(outcome)
                verification["unsupported_claims"] = outcome.get("unsupported_claims")
            verification["unit_suspects"] = outcome.get("unit_suspects")
            metrics["verification_status"] = verification["status"]
        except Exception as exc:  # 検証の失敗で調査全体を落とさない。ただし未検証であることを残す
            verification = {"status": "unverified", "error": type(exc).__name__}
            report += "\n\n> 検証の段が失敗したため、このレポートは検証されていません。"
    extra: dict = {}
    if search_mode:
        from app.workflows.research_source_quality import apply_quality, mark_single_source

        apply_quality(selected)
        report, single = mark_single_source(report, selected)
        extra = {"single_source": single, "source_quality": quality_counts, "query_purposes": purposes,
                 "academic_gated": academic_gated, "relevance_method": relevance_method, "queries_deduped": dedup_dropped}
        if check_links is not None:
            cited = {int(n) for n in re.findall(r"\[(\d{1,3})\]", report) if 1 <= int(n) <= len(selected)}
            emit("links", f"出典 {len(cited)}件の URL の生死を確認", rounds)
            states = await check_links([str(selected[n - 1].get("url") or "") for n in sorted(cited)])
            for source in selected:
                if source.get("url") in states:
                    source["link"] = states[source["url"]]
            dead = [n for n in sorted(cited) if states.get(str(selected[n - 1].get("url") or "")) == "dead"]
            extra["links"] = {"checked": len(states), "dead": dead,
                              "blocked": sum(v == "blocked" for v in states.values()), "alive": sum(v == "alive" for v in states.values())}
            if dead:
                report += "\n\n> 到達できなかった出典（リンク切れの可能性）: " + "、".join(f"[{n}]" for n in dead)
    # 比べる（表）の段: 利用者の明示（style=compare）が最優先。自動の判定（plan.shape）は勧めるだけで、compare_auto が入のときだけ動かす。
    compare_record: dict | None = None
    comparison: dict | None = None
    dig_graph: dict | None = None
    from app.workflows import research_compare as rcmp

    compare_record = {"style": final_style, "reason": style_reason, "plan_shape": plan.shape, "ran": False}
    if final_style == "compare":
        if not compare_allowed:
            compare_record["skipped_reason"] = "protected"
        else:
            try:
                cres = await rcmp.run_compare(query, complete=c_search, web_search=web_search, page_fetch=page_fetch,
                                              emit=lambda phase, label, **d: emit(phase, label, rounds, **d), n=compare_n,
                                                  seed_queries=list(plan.search_queries),
                                                  criteria=plan.intent.get("criteria"), assumptions=plan.intent.get("assumptions"))
            except Exception as exc:  # noqa: BLE001  表の段の失敗で調査全体を落とさない
                cres = {"skipped_reason": f"error:{type(exc).__name__}", "table": None, "sources": [], "stats": {}}
            compare_record.update(skipped_reason=cres["skipped_reason"], stats=cres.get("stats"), scope=cres.get("scope"))
            if cres["table"]:
                number_of: dict[str, int] = {}
                existing = {_source_key(s_): i for i, s_ in enumerate(selected, 1)}
                for page in cres["sources"]:
                    k = page["key"]
                    if k in existing:
                        number_of[k] = existing[k]
                        continue
                    src = _normalize_source({"title": page["title"], "url": page["url"], "snippet": page["text"]}, "web", query)
                    src["source"] = "web:比べる（表）"
                    selected.append(src)
                    number_of[k] = existing[k] = len(selected)
                comparison = cres["table"]
                comparison["sources"] = {k: {"n": n_, "url": next((p["url"] for p in cres["sources"] if p["key"] == k), ""),
                                             "title": next((p["title"] for p in cres["sources"] if p["key"] == k), "")} for k, n_ in number_of.items()}
                review = await rcmp.assess(query, comparison, number_of, c_write)
                report += "\n\n## 比べる（表）\n\n" + rcmp.render_markdown(comparison, number_of) + (f"\n\n### 用途別のおすすめと差の理由\n\n{review}" if review else "")
                compare_record["ran"] = True
    elif style_reason == "suggested":
        emit("compare_suggest", "複数の対象を並べて比べる問いです。「比べる（表）」で調べ直すと、項目をそろえた表にできます", rounds)
    if dig_task is not None:
        try:
            dres = await dig_task
        except Exception as exc:  # noqa: BLE001  掘る段の失敗で調査全体を落とさない
            dres = {"skipped_reason": f"error:{type(exc).__name__}", "graph": None, "sources": [], "stats": {}}
        dig_record = rcon.record(dres)
        if dres["graph"]:
            number_of_d: dict[str, int] = {}
            existing_d = {_source_key(s_): i for i, s_ in enumerate(selected, 1)}
            for page in dres["sources"]:
                k = page["key"]
                if k not in existing_d:
                    src = _normalize_source({"title": page["title"], "url": page["url"], "snippet": page["text"]}, "web", query)
                    src["source"] = "web:根っこまで掘る"
                    selected.append(src)
                    existing_d[k] = len(selected)
                number_of_d[k] = existing_d[k]
            report += "\n\n## 根っこまで（つながり）\n\n" + rcon.render_markdown(dres["graph"], number_of_d, dig_depth_used)
            dig_graph = dres["graph"]
            dig_record["sources"] = {k: {"n": n_, "url": next((p["url"] for p in dres["sources"] if p["key"] == k), "")} for k, n_ in number_of_d.items()}
    if clock.hit:
        report = (f"> 時間の上限（{flow.limit_s / 60:g} 分）に収めるため、途中でやめた所があります。そこまでに集めた資料と、書けた所・照合できた所までの報告です。\n\n") + report
    if web_notice:
        report = f"> {web_notice}\n\n" + report
    if metrics.get("cut_sections"):
        report = (f"> 途中で終わった章: {'、'.join(m['title'] for m in metrics['cut_sections'])}。続きを書かせる呼び出しが失敗したため、書けた所までです。\n\n") + report
    if missing_sections:      # 欠けた章は冒頭で知らせる（検証を切っていても出す）
        report = (f"> 書けなかった章: {'、'.join(m['title'] for m in missing_sections)}。この報告はその章の内容を欠いています。"
                  "もう一度調べ直すか、別のモデルで試してください。\n\n") + report
    if plan.intent.get("assumptions"):      # 前提を置いて進めた（または利用者が確認した）ときは、報告の冒頭に書く
        from app.workflows import research_brainstorm as rb2

        report = rb2.assumptions_section(plan.intent) + "\n\n" + report
    if plan_fallback:      # 計画を作れなかったことは、終わった後の報告にも残す
        report = f"> 調査の計画を作れなかったため、固定の検索語で調べました（{' '.join(plan_fallback.split())}）。\n\n" + report
    emit("verify", f"引用coverage {metrics['citation_coverage'] * 100:.0f}% · 出典の支え "
         f"{metrics.get('supported_ratio', 1.0) * 100:.0f}%（弱い主張 {metrics.get('weak_claims', 0)}件）", rounds, metrics=metrics)
    return {
        "mode": "deep", "report": report, "sources": selected,
        "sub_questions": plan.sub_questions, "comparison": comparison, "dig_graph": dig_graph,
        "research": {
            "rounds": rounds, "search_calls": search_calls, "sources_discovered": len(source_by_key),
            "sources_selected": len(selected), "repositories_inspected": len(inspected_repositories),
            "coverage": assessment.model_dump(), "citation_metrics": metrics,
            "coverage_limits": coverage_limits[:30], "searches": {"web": web_record}, "plan": plan.model_dump(), "plan_fallback": plan_fallback,
            "verification": verification, "search_budget": ledger.snapshot(),
            **extra, "intent": _intent_outcome(intent_rec, plan) if (intent_rec or plan.intent) else None,
            "compare": compare_record, "dig": dig_record, "budget": budget_record, "snowball": rsn.record(snow) if snow is not None else None, "search_mode": search_mode, "context_mode": context_mode, "chunks_only": bool(context_mode and chunks_only_mode),
            "notes": notes_stats if use_notes else None, "stop": {"reason": stop_reason, "stale_rounds": stale_rounds},
            "llm": {"calls": llm_stats["calls"], "max_concurrent": llm_stats["max_active"], "parallel": llm_parallel,
                    "by_role": llm_stats["by_role"], "roles": {r: bool((roles or {}).get(r)) for r in ("search", "extract", "verify", "write")},
                    "fallbacks": llm_stats.get("fallbacks", {}), "role_notes": role_notes or []},
            "scale": scale.as_dict() if scale else None, "stage_log": stage_log[:120], "elapsed_s": round(time.monotonic() - started, 1),
        },
    }
