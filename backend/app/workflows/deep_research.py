"""Deep Research の入口と、調査の部品が共有する形（計画・資料・引用の測り方）。

入口の run_deep_research は、量を決めて流れ（research_flow.run）を呼ぶだけ。検索・LLM・ページの取得は、呼び出し側が関数で渡す。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.workflows import research_budget as rbud
from app.workflows.research_llm import parse_json
from app.workflows.source_url import canonical_url

Complete = Callable[..., Awaitable[str]]
Search = Callable[[str, int], Awaitable[list[dict]]]
SpecializedSearch = Callable[[str, str, int], Awaitable[list[dict]]]
Fetch = Callable[[str, int], Awaitable[str]]
Progress = Callable[[str, str, int, dict[str, Any]], None]


class DeepPlan(BaseModel):
    objective: str = Field(min_length=1, max_length=500)
    sub_questions: list[str] = Field(min_length=2, max_length=8)
    search_queries: list[str] = Field(min_length=2, max_length=8)
    source_types: list[str] = Field(default_factory=lambda: ["web", "academic"], max_length=6)
    intent: dict = Field(default_factory=dict)      # 置いた前提（assumptions）。前の版の計画は goal・criteria・concepts・shape も持つ。計画の確認の往復でも保つ
    shape: str = Field(default="survey", pattern="^(survey|compare)$")      # 問いの形: survey=読んでまとめる・compare=対象を並べて比べる

    @field_validator("source_types", mode="before")
    @classmethod
    def _unique_source_types(cls, value: Any) -> Any:
        """重複は schema の uniqueItems に頼らずここで除く（文法で守れない語として、断るランタイムがある）。"""
        return list(dict.fromkeys(value)) if isinstance(value, list) and all(isinstance(x, str) for x in value) else value


class DeepAssessment(BaseModel):
    """集め終えた時点で、資料の足りない観点（報告の「分からない事」に使う）。"""
    gaps: list[str] = Field(default_factory=list, max_length=6)


PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["objective", "sub_questions", "search_queries", "source_types", "shape"],
    "properties": {
        "objective": {"type": "string", "maxLength": 500},
        "sub_questions": {"type": "array", "minItems": 2, "maxItems": 8, "items": {"type": "string", "maxLength": 500}},
        "search_queries": {"type": "array", "minItems": 2, "maxItems": 8, "items": {"type": "string", "maxLength": 500}},
        "shape": {"type": "string", "enum": ["survey", "compare"]},
        "source_types": {
            "type": "array", "minItems": 1, "maxItems": 6,
            "items": {"type": "string", "enum": ["web", "academic", "github", "patent", "market", "direct", "rag", "local_code", "knowledge"]},
        },
    },
}


def _failure_reason(exc: BaseException) -> str:
    """画面と記録に出す、失敗の理由の 1 行（返事や依頼の中身は入れない。形が合わないときは欠けた・合わない項目の名前）。"""
    if isinstance(exc, ValidationError):
        return "返事の形が合いません（" + "・".join(dict.fromkeys(str(e["loc"][0]) for e in exc.errors() if e["loc"])) + "）"
    return f"{type(exc).__name__}: {str(getattr(exc, 'detail', '') or exc)[:160]}".rstrip(": ")


async def revise_plan(plan: dict, instruction: str, complete: Complete) -> dict | None:
    """計画の確認（dr_plan_confirm）: 利用者の直しの指示を反映した計画を返す。直せなかったら None（元の計画のまま）。"""
    prompt = (
        "次の調査計画を、利用者の指示に沿って直してください。指示に無い部分は変えません。"
        "検索語・問い・情報源の種類は指示に関わるものだけ足す・消す・言い換える。指定JSONだけを返してください。"
    )
    intent = plan.get("intent") if isinstance(plan.get("intent"), dict) else {}
    schema = PLAN_SCHEMA
    if intent.get("assumptions"):     # 置いた前提も指示で直せる（直した前提は計画の intent へ戻す）
        prompt += "計画の assumptions（前提）も、指示が前提に触れるときは直す（触れなければそのまま返す）。"
        schema = json.loads(json.dumps(PLAN_SCHEMA))
        schema["required"] = [*schema["required"], "assumptions"]
        schema["properties"]["assumptions"] = {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 200}}
    shown = {**{k: v for k, v in plan.items() if k != "intent"}, **({"assumptions": intent["assumptions"]} if intent.get("assumptions") else {})}
    user = f"現在の計画:\n{json.dumps(shown, ensure_ascii=False)}\n\n利用者の指示:\n{instruction[:1500]}"
    try:
        raw = await complete([{"role": "system", "content": prompt}, {"role": "user", "content": user}], max_tokens=1400,
                             response_format={"type": "json_schema", "name": "deep_research_plan", "schema": schema, "strict": True})
        data = parse_json(raw)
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


def _select_evidence(sources: list[dict], max_sources: int = 36) -> list[dict]:
    """書く段へ渡す資料。利用者が渡した資料と問いの中の URL（周 0）は、1 つのサイトの上限に数えず先に入れる。"""
    selected: list[dict] = []
    domain_counts: dict[str, int] = {}
    # 本文を読めた資料を先に、その中では検索語（観点）ごとに順番に取る。長い順に取ると、長いページの多い検索語だけで根拠の枠が埋まる
    bodies = {id(s): len(str(s.get("snippet") or "")) >= BODY_CHARS for s in sources}
    turns = {**_query_turns([s for s in sources if bodies[id(s)]]), **_query_turns([s for s in sources if not bodies[id(s)]])}
    ranked = sorted(
        sources,
        key=lambda source: (
            source.get("round") != 0,
            0 if str(source.get("source") or "").startswith("GitHub") else 1,
            {"primary": 0, "secondary": 1, "low": 2}.get(str(source.get("quality") or ""), 1),
            not bodies[id(source)], turns[id(source)],
        ),
    )
    for source in ranked:
        hostname = urlsplit(str(source.get("url") or "")).hostname or "no-domain"
        provider = str(source.get("source") or "")
        is_code_analysis = provider.startswith(("GitHub", "Local"))
        cap = 16 if is_code_analysis else 4
        if source.get("round") != 0 and domain_counts.get(hostname, 0) >= cap:
            continue
        selected.append(source)
        domain_counts[hostname] = domain_counts.get(hostname, 0) + 1
        if len(selected) >= max_sources:
            break
    return selected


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


MISSING_MARK = "> この章は書けませんでした"


def _has_body(chapter: str) -> bool:
    """文字か数字のある地の文（表・囲みの中を含む）があるか。見出し・見出しがわりの太字の行・区切り線・空の囲み・コメントは、本文に数えない。"""
    if "<think>" not in chapter and re.search(r"(?<!`)</think>\s*\Z", chapter):
        return False      # 始まりの印の欠けた思考だけで終わった返事
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", chapter, flags=re.S)
    return any(re.search(r"[^\W_]", line) and not re.match(r"\s*(?:#{1,6}(?:\s|$)|```|~~~)", line) and not _bold_heading(line) for line in text.splitlines())


def _bold_heading(line: str) -> bool:
    """見出しのかわりの太字だけの行か。出典の番号がある行・文として終わる行・長い行は本文。"""
    m = re.match(r"\s*(\*\*|__)([^*_]+)\1[\s:：]*$", line)
    return bool(m) and not re.search(r"\[\d+\]|[。．!?！？]\s*$", m.group(2)) and len(m.group(2)) < 30


def _missing_chapter(title: str, reason: str) -> str:
    # 見出しと同じ塊に置く（空行を入れない）。検証の段は見出しで始まる塊を主張に数えないので、この知らせが「根拠の無い主張」にならない
    return f"## {title}\n{MISSING_MARK}（{reason}）。"


def _citation_view(outcome: dict) -> dict:
    """画面用: 主張ごとの根拠の箇所と、段 4 の処置（付け直し・弱めた・文言を合わせた）。根拠か処置のある主張だけ（上限 200）。"""
    rows = [{"id": c["id"], "text": c["text"][:300], "verdict": c["verdict"], "action": c.get("citation_action") or ("removed" if c.get("removed") else None),
             "evidence": c.get("evidence"), "cited": c.get("cited")}
            for c in outcome["claims"] if (c.get("evidence") or c.get("citation_action")) and not c.get("merged")]
    return {"claims": rows[:200], "record": outcome.get("citation_stage")}


def _research_progress(phase: str, ledger: Any, details: dict[str, Any]) -> dict | None:
    """Allowlist work counts; never substitute model confidence for evidence coverage."""
    if phase in {"plan", "plan_fallback", "style", "plan_ready"}:
        return {"stage": "strategy", "completed": int(phase == "plan_ready"), "total": 1, "unit": "steps"}
    if phase in {"search", "github", "fetch", "discover", "discovered"}:
        return {"stage": "collection", **({"completed": ledger.used, "total": ledger.total, "unit": "search_calls"} if ledger.total else {})}
    if phase in {"synthesize_sections", "synthesize_missing"}:
        if isinstance(details.get("sections_done"), int) and details.get("sections_total"):
            return {"stage": "analysis", "completed": details["sections_done"], "total": details["sections_total"], "unit": "sections"}
        return {"stage": "analysis"}
    if phase in {"synthesize", "section_ready"}:
        return {"stage": "analysis"}
    if phase.startswith("verify") and phase != "verify":
        if details.get("claims_total"):
            done = details.get("claims_done")
            if isinstance(done, int) and not isinstance(done, bool):
                return {"stage": "verification", "completed": done, "total": details["claims_total"], "unit": "claims"}
        return {"stage": "verification"}
    return None


async def run_deep_research(
    query: str, *, complete: Complete, web_search: Search, academic_search: Search, page_fetch: Fetch,
    specialized_search: SpecializedSearch | None = None, progress: Progress | None = None,
    budget: rbud.Budget | None = None, max_rounds: int = 0, max_search_calls: int = 0, max_evidence_chars: int = 90_000,
    requested_source_types: list[str] | None = None, initial_sources: list[dict] | None = None,
    llm_parallel: int = 1, verify: bool = True, verify_parallel: "int | Callable[[], int] | None" = None,
    plan_only: bool = False, plan_override: dict | None = None, plan_fallback: str = "", assumptions: list[str] | None = None,
    compare_allowed: bool = True, search_notes: list[str] | None = None, web_room: tuple[int, int] | None = None,
    resolve_oa: "Callable[[str], Awaitable[list[str]]] | None" = None,
) -> dict:
    """調査を 1 本行い、報告・資料・記録を返す（中身は research_flow）。
    budget: 深さと形の量（research_budget）。無ければ、手元だけの調べの量。max_rounds・max_search_calls は呼び出し側が明示した数で、表より優先する。
    plan_only: 計画だけを作って返す。plan_override: 確認済みの計画で続ける（plan_fallback は、その計画が固定の検索語になった理由）。
    assumptions: 利用者が確かめた前提。initial_sources: 必ず入れる資料。compare_allowed: 表・図のために、外へ探しに行ってよいか。
    web_room: 1 周目と 2 周目に頼む一般検索の本数。search_notes: 検索の部品が書き足す、取得上の制限の文。
    resolve_oa: DOI から open access の本文の場所を引く（検索元が場所を返さなかった論文に使う）。"""
    from app.workflows import research_flow

    flow = rbud.with_numbers(budget or rbud.LOCAL["standard"], rounds=max_rounds, calls=max_search_calls)
    return await research_flow.run(
        query, flow=flow, complete=complete, web_search=web_search, academic_search=academic_search, page_fetch=page_fetch, specialized_search=specialized_search,
        progress=progress, source_types=requested_source_types, initial_sources=initial_sources, max_evidence_chars=max_evidence_chars, llm_parallel=llm_parallel,
        verify=verify, verify_parallel=verify_parallel, plan_only=plan_only, plan_override=plan_override, plan_fallback=plan_fallback, assumptions=assumptions,
        compare_allowed=compare_allowed, search_notes=search_notes, web_room=web_room, resolve_oa=resolve_oa)
