"""ワークフロー Chat / アシスタント API。

- （旧 /chat/stream・/chat/search・/chat/generate-workflow は削除した。2026-11-29 安全の監査 D1。
  送信は chat_persist の /chat/messages/{id}/stream、生成は /chat/build を使う。検索・生成の部品は残してある）
- chat/register-workflow: 定義の検証・登録（任意で即実行）
- chat/build WS: 生成→検証→登録→実行→結果確認→LLM 修正の自動ループ

新規ノードは追加せず、既存ノード実装（web.search / academic.search 等）を再利用する。
"""
from __future__ import annotations

import asyncio
import json

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import SessionLocal, get_db
from app.models import User, Workflow, WorkflowExecution
from app.models_mgmt.gateway import default_llm_url
from app.security.deps import authenticate_websocket, require_permission
from app.workflows import catalog, engine, research_scale
from app.security.offline import NOTICE as OFFLINE_NOTICE
from app.security.offline import confidential_request_kwargs, confidential_scope, external_research_blocked
from app.workflows import external_search as ext
from app.workflows.nodes import node_web_search

router = APIRouter(prefix="/chat", tags=["chat"])
# WebSocket は分ける。router には会話の添付の関所（knowledge/chat_space）が付き、Request を取る依存は WebSocket を開けなくする
socket_router = APIRouter(prefix="/chat", tags=["chat"])


OFFLINE_SOURCES = ("rag", "local_code")   # オフライン調査中に Deep Research が使ってよい情報源


def resolve_think(base_url: str, model: str, requested: object = None):
    """このリクエストの思考設定を決める。

    共通設定は参照しない（思考の深さはモデルごとに適正が違うため、モデル個別設定が正）。
    リクエストで明示された場合だけそれを優先する。
    """
    from app.models_mgmt import thinking

    if requested not in (None, "", "auto"):
        return thinking.spec(requested)
    return thinking.resolve(base_url, model)


async def _llm(
    messages: list[dict], base_url: str, model: str, api_key: str,
    temperature: float = 0.4, *, max_tokens: int = 2048,
    disable_thinking: bool = False, response_format: dict | None = None,
    context_window: int | None = None, timeout_seconds: int = 300, think_allowance: int = 0,
) -> str:
    """OpenAI互換の有限生成。

    reasoning modelが回答を出さないままcontext上限まで走らないよう、全呼び出しに
    max tokenを設定する。構造化生成ではthinkingを止め、schemaを優先する。
    think_allowance: disable_thinking でも思考を切れない相手にだけ、最短の思考を頼み、この分を max_tokens に足す（答えの枠を思考に使わせない）。
    """
    from app.models_mgmt.runtime_provider import (
        RuntimeChatRequest, RuntimeProviderError, provider_for_base_url, resolve_target,
    )

    # thinking もモデル個別設定なので、解決後のエンドポイント/aliasで引く。
    base_url, model = resolve_target(base_url, model)
    think_spec = resolve_think(base_url, model)
    think = False if disable_thinking else think_spec.chat_thinking
    extra_body, plain_max_tokens = None, max_tokens
    if disable_thinking and think_allowance > 0:
        from app.models_mgmt import thinking

        forced = await asyncio.to_thread(thinking.forced, base_url, model)
        if forced == "budget":
            max_tokens = await asyncio.to_thread(thinking.room_with_thinking, model, max_tokens, think_allowance)
        elif forced == "effort":
            max_tokens += think_allowance      # この PC の llama.cpp。上限より大きくても断らない
            extra_body = {"chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"}}
    request = RuntimeChatRequest(
        client="assistant",
        base_url=base_url, model=model, messages=messages, api_key=api_key,
        temperature=temperature, max_tokens=max_tokens,
        thinking=think, disable_thinking=disable_thinking,
        reasoning_effort=None if disable_thinking else think_spec.reasoning_effort,
        response_format=response_format, context_window=context_window, extra_body=extra_body, plain_max_tokens=plain_max_tokens,
        timeout_seconds=timeout_seconds, **confidential_request_kwargs(),
    )
    try:
        from app.security.offline import check_external_guard

        provider = provider_for_base_url(base_url)
        check_external_guard()
        return await provider.complete(request)
    except RuntimeProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ---- 検索（チャットのコンテキスト注入用） ----


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: str = "web"  # web | academic | deep
    engine: str = "searxng"  # web/deep 用: searxng（既定・ローカル） | duckduckgo
    searxng_url: str = ""
    categories: str = "general,science,news"
    max_results: int = 8
    # deep 用 LLM
    base_url: str = Field(default_factory=default_llm_url)
    model: str = "llama3.2"
    api_key: str = ""
    depth: str = "deep"  # quick | standard | deep | exhaustive | custom
    source_types: list[str] | None = Field(default=None, max_length=9)
    rag_collection: str = Field(default="", max_length=128)
    local_project_path: str = Field(default="", max_length=4096)
    conversation_id: str = Field(default="", max_length=64)   # 秘密の会話なら、外部の検索をしない
    max_rounds: int = Field(default=0, ge=0, le=6)
    max_search_calls: int = Field(default=0, ge=0, le=research_scale.MAX_CALLS)
    max_evidence_chars: int = Field(default=0, ge=0, le=500000)
    max_report_tokens: int = Field(default=0, ge=0, le=262144)
    # 段 5: 計画の確認（dr_plan_confirm）。plan_only=計画だけ作って返す・plan_override=確認済み（直した）計画で続ける
    plan_only: bool = False
    plan_override: dict | None = None
    plan_fallback: str = ""     # 確認の前の計画が固定の検索語になった理由（plan_override と一緒に引き継ぐ）
    # 調べ方（Deep Research）: "" は指定なし（設定 dr_style・自動の判定は勧めるだけ）・survey=標準・compare=比べる（表）・dig=根っこまで掘る・broad=広く浅く・primary=一次資料を掘る
    style: str = Field(default="", pattern="^(|broad|survey|compare|dig|primary)$")
    # 報告の「前提」を直して調べ直すとき（ブレストが置いた前提の代わりに使う）
    assumptions: list[str] = Field(default_factory=list, max_length=5)


async def _web_results(body: SearchBody, query: str, limit: int, categories: str = "", engines: str = "") -> list[dict]:
    """engines は調査の側が選ぶ（利用者の指定ではない）ので、default_engines で渡す。"""
    config = {
        "query": query, "engine": body.engine, "searxng_url": body.searxng_url,
        "categories": categories or body.categories, "default_engines": engines, "max_results": limit,
    }
    out = await node_web_search(config, {})
    return out["results"]


async def _page_text(url: str, limit_chars: int = 3500) -> str:
    """公開ページ/PDF の本文を有限長で。取得は Web 収集エンジンの共通の取得（解決した IP に接続・各段のリダイレクトを検査）。

    以前はここで公開 IP を確かめてから httpx が別に名前解決していた（DNS rebinding で抜けられた）。本文も
    BeautifulSoup で 1 行に連結していた。docs/PLAN-web-collector.md W1。"""
    from app.web_collector import fetch

    page = await fetch.collect(url, limit_chars=max(limit_chars, 1), render="auto")
    return page["markdown"][:limit_chars] if page["status"] == "success" else ""


@router.post("/searxng-warmup")
async def searxng_warmup(user: User = Depends(require_permission("workflows.run"))):
    """SearXNG の先読み起動。UI がエンジン選択時に投げ、検索時の待ちをなくす。"""
    from app.workflows import searxng

    url = await searxng.resolve_url("")
    asyncio.get_event_loop().create_task(searxng.ensure_running(url))
    return {"ok": True, "url": url}


async def _deep_search(body: SearchBody, progress=None, *, preserve_academic_only: bool = False) -> dict:
    """守るコレクション（規格・自分のアイデア）を情報源にするなら、ローカルの LLM だけ（実行前に断る）。
    さらに外部の情報源は渡さず、通信の直前でも止まるよう秘密のスコープの中で動かす（knowledge/protection.py）。"""
    from app.knowledge import protection
    from app.knowledge import access_gate

    if body.rag_collection and access_gate.is_protected_collection(body.rag_collection):
        try:
            access_gate.require_local_for([body.rag_collection], body.base_url, body.model)
        except access_gate.ProtectedLocalOnly as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        with confidential_scope():
            return await _deep_search_impl(body, progress)
    opts = {"preserve_academic_only": True} if preserve_academic_only else {}
    return await _deep_search_impl(body, progress, **opts)


async def _deep_search_impl(body: SearchBody, progress=None, *, preserve_academic_only: bool = False) -> dict:
    """反復型Deep Research。検索実装とruntimeを共通engineへ注入する。

    秘密の会話のスコープの中なら、情報源は添付・RAG とローカルコードだけ（外部の情報源は渡さない）。
    万一外へ出ようとしても、通信の直前（security/offline.py）で止まる。"""
    from app.models_mgmt import runtime_policy
    from app.models_mgmt.runtime_provider import resolve_target
    from app.workflows import deep_research
    from app.workflows.engine import _load_secrets

    public_types = {"web", "academic", "github", "direct", "patent", "market"}
    allowed_types = public_types | {"rag", "knowledge", "local_code"}
    requested_sources = (["web", "academic", "github", "direct"] if body.source_types is None
                         else [value for value in body.source_types if value in allowed_types])
    if not requested_sources:
        raise HTTPException(status_code=422, detail="Deep調査の情報源を選び直してください。")
    if external_research_blocked():
        # 空を検索エンジンへ渡して、モデルの選んだ情報源に戻さない。
        requested_sources = [value for value in requested_sources if value in OFFLINE_SOURCES] or list(OFFLINE_SOURCES)
    allow_public_sources = bool(public_types.intersection(requested_sources))
    preserve_academic_only = preserve_academic_only and set(requested_sources) == {"academic"} and not external_research_blocked()

    settings = runtime_policy.get_policy().deep_research
    secrets = await asyncio.to_thread(_load_secrets)
    # Deep Researchはctx拡張やidle判定でエンドポイントを直接触るため、先に解決しておく。
    body.base_url, body.model = resolve_target(body.base_url, body.model)
    context_state = await runtime_policy.prepare_deep_research_context(body.base_url, body.model)
    request_context = context_state.get("request_context_tokens")
    evidence, report = settings.evidence_context_chars, settings.max_report_tokens
    budget = None
    if settings.auto_from_context:
        from app.models_mgmt import context_budget

        # Deep Research 専用の CTX に切り替えたなら、その窓で決める
        budget = (context_budget.for_window(int(request_context)) if request_context
                  else context_budget.for_model(body.base_url, body.model))
        evidence, report = budget.research_evidence_chars, budget.research_report_tokens
    presets = {
        "quick": (2, 8, min(30_000, evidence), min(8_192, report)),
        "standard": (3, 24, min(60_000, evidence), min(16_384, report)),
        "deep": (4, research_scale.DEEP_CALLS, evidence, report),
        "exhaustive": (6, research_scale.MAX_CALLS, budget.exhaustive_evidence_chars if budget else min(300_000, evidence * 2),
                       budget.exhaustive_report_tokens if budget else min(131_072, report * 2)),
    }
    preset = presets.get(body.depth, presets["deep"])
    max_rounds = body.max_rounds or preset[0]
    max_search_calls = body.max_search_calls or preset[1]
    evidence_chars = body.max_evidence_chars or preset[2]
    report_tokens = body.max_report_tokens or preset[3]
    if budget is not None:
        context_state = {**context_state, "budget_window": budget.window, "budget_known": budget.known,
                         "evidence_chars": evidence_chars, "report_tokens": report_tokens}
    if progress:
        progress(
            "context", f"Deep Research CTX: {context_state.get('reason') or '未適用'}"
            + (f"・根拠 {evidence_chars:,} 文字・レポート {report_tokens:,} トークン（窓 {budget.window:,}）" if budget else ""), 0,
            {"context_profile": context_state},
        )

    from app.models_mgmt import thinking

    # 思考の分の枠は、窓の小さいモデルで根拠と合わせて窓を超えないよう、窓の 1/8 まで
    think_allowance = min(thinking.FORCED_THINK_TOKENS, budget.window // 8) if budget is not None else thinking.FORCED_THINK_TOKENS

    def make_complete(model_name: str):
        async def complete(messages: list[dict], *, max_tokens: int, response_format: dict | None = None) -> str:
            # 調査の呼び出しは、JSON だけでなく本文を書かせるときも思考を切る。思考が出力の枠を使い切ると本文が 0 字になり、章が消える（2026-12-23 実測）
            return await _llm(
                messages, body.base_url, model_name, body.api_key, temperature=0.25,
                max_tokens=max_tokens, disable_thinking=True, think_allowance=think_allowance,
                response_format=response_format, context_window=request_context,
                timeout_seconds=settings.timeout_seconds,
            )
        return complete

    complete = make_complete(body.model)

    async def web_search(query: str, limit: int, categories: str = "", engines: str = "") -> list[dict]:
        if "web" not in requested_sources:
            return []
        return await _web_results(body, query, limit, categories, engines)

    from app.workflows import research_keys

    search_mode = await asyncio.to_thread(research_keys.flag, "dr_search")

    search_notes: list[str] = []

    async def academic_search(query: str, limit: int) -> list[dict]:
        if "academic" not in requested_sources:
            return []
        if preserve_academic_only:
            from app.security.offline import ensure_external_allowed

            ensure_external_allowed("チャットの学術調査")
        # 段 2: arXiv・OpenAlex・Semantic Scholar を直接検索に含める（Semantic Scholar は混雑で失敗しても他は残る）
        result = await ext.federated(query, limit, [*ext.FEDERATED_SOURCES, "semanticscholar"] if search_mode else None)
        for src, message in (result.get("errors") or {}).items():   # 黙って落とさず、調査の診断（取得上の制限）へ残す
            search_notes.append(f"学術の検索元 {src}: {message}")
        return result.get("results", [])[: max(12, limit * 3)]

    async def specialized_search(source_type: str, query: str, limit: int) -> list[dict]:
        if source_type not in requested_sources:
            return []
        if source_type == "rag":
            from app.workflows import rag

            if not body.rag_collection or not rag.collection_exists(body.rag_collection):
                return []
            result = await rag.search(body.rag_collection, query, limit, api_key=body.api_key)
            return [{
                "title": f"RAG: {body.rag_collection}", "url": "", "source": "RAG",
                "kind": "document", "snippet": str(item.get("context") or ""),
                "meta": {"collection": body.rag_collection, "score": item.get("score")},
            } for item in result.get("matches", [])]
        if source_type == "knowledge":
            from app.workflows import research_tools

            return await research_tools.knowledge_search(
                query, limit, consumer=research_tools.knowledge_consumer(body.base_url, body.model))
        if source_type == "local_code":
            if not body.local_project_path:
                return []
            from app.workflows.local_research import inspect_local_project

            result = await asyncio.to_thread(inspect_local_project, body.local_project_path, query)
            return result["sources"][:limit]
        api_key = secrets.get("PATENTSVIEW_API_KEY", "") if source_type == "patent" else ""
        return await ext.search(source_type, query, limit, api_key=api_key)

    async def selected_page_fetch(url: str, limit: int) -> str:
        return await _page_text(url, limit) if allow_public_sources else ""

    async def _embed_texts(texts: list[str]) -> list[list[float]]:
        # 段 2: 検索語の重複・関連の見積り用。管理中の埋め込みモデル（ループバックだけ）。使えなければ呼び出し側が語の一致へ戻る
        from app.workflows import rag

        vectors = await rag._embed_batched(texts, rag._merged({}), body.api_key)  # noqa: SLF001
        return [v.tolist() for v in vectors]

    async def _link_checker(urls: list[str]) -> dict[str, str]:
        from app.workflows.research_links import check_links

        return await check_links(urls)

    # 章の執筆など LLM を呼ぶ処理の同時数: モデルの空き枠から（共通の決め方 parallel_slots.free_slots）
    from app.models_mgmt import parallel_slots
    from app.workflows import research_keys

    limits = await asyncio.to_thread(research_keys.limits)
    # 段 5（dr_roles）: 段ごとのモデル。守る資料・秘密の会話ではローカルでないモデルは使わない。失敗したら今のモデルでやり直す
    from app.workflows import research_roles

    role_complete: dict = {}
    role_models: dict[str, str] = {}
    role_notes: list[str] = []
    role_stats: dict = {}
    if await asyncio.to_thread(research_keys.flag, "dr_roles"):
        from app.knowledge import protection as _protection
        from app.knowledge import access_gate
        from app.security import offline as _offline

        local_only = bool(body.rag_collection and access_gate.is_protected_collection(body.rag_collection)) or _offline.in_confidential_scope() or external_research_blocked()
        role_models, role_notes = await asyncio.to_thread(
            research_roles.usable_roles, await asyncio.to_thread(research_keys.roles), body.base_url, body.model, local_only=local_only)
        for role, name in role_models.items():
            role_complete[role] = research_roles.with_fallback(make_complete(name), complete, role_stats, role)
        if role_notes and progress:
            progress("roles", "役割ごとのモデル: " + "・".join(role_notes), 0, {"role_notes": role_notes})
    write_model = role_models.get("write", body.model)
    verify_model = role_models.get("verify", body.model)
    llm_parallel = parallel_slots.free_slots(body.base_url, write_model, limits["llm_parallel"], limits["llm_reserve"])  # イベントループ上で調停の使用中を読む
    try:
        result = await deep_research.run_deep_research(
            body.query, complete=complete, web_search=web_search, academic_search=academic_search,
            specialized_search=specialized_search, page_fetch=selected_page_fetch, progress=progress,
            scale_mode=bool(await asyncio.to_thread(research_keys.flag, "dr_scale")) and not (body.max_rounds or body.max_search_calls),
            roles=role_complete or None, plan_only=body.plan_only, plan_override=body.plan_override, plan_fallback=body.plan_fallback, role_notes=role_notes,
            max_rounds=max_rounds, max_search_calls=max_search_calls, explicit_search_limit=body.max_search_calls > 0,
            max_sources=budget.research_max_sources if budget else 36,
            max_evidence_chars=evidence_chars, max_report_tokens=report_tokens,
            requested_source_types=requested_sources, preserve_academic_only=preserve_academic_only, llm_parallel=llm_parallel,
            context_mode=await asyncio.to_thread(research_keys.flag, "dr_context"),
            chunks_only_mode=await asyncio.to_thread(research_keys.flag, "dr_chunks_only"),
            snowball_mode=allow_public_sources and await asyncio.to_thread(research_keys.flag, "dr_snowball"),   # 守る資料・秘密の会話の切は run_deep_research が検査
            embed=_embed_texts if search_mode else None,
            style=body.style or {1: "survey", 2: "compare", 3: "dig", 4: "broad", 5: "primary"}.get(limits["dr_style"], ""),
            compare_auto=bool(limits["dr_compare_auto"]), compare_n=limits["dr_compare_n"],
            dig_auto=bool(limits["dr_dig_auto"]), dig_depth=limits["dr_dig_depth"], dig_max_concepts=limits["dr_dig_concepts"],
            compare_allowed=allow_public_sources and "web" in requested_sources and not external_research_blocked(),
            intent_mode=await asyncio.to_thread(research_keys.flag, "dr_intent"), assumptions=body.assumptions,
            writing_mode=await asyncio.to_thread(research_keys.flag, "dr_writing"),
            citation_mode=await asyncio.to_thread(research_keys.flag, "dr_citation"),
            search_mode=search_mode, resolve_oa=ext.oa_lookup if search_mode and "academic" in requested_sources else None,
            oa_fetch_per_round=limits["dr_oa_fetch"], search_notes=search_notes,
            check_links=_link_checker if search_mode and allow_public_sources else None,
            # 照合の段の本数は、その時点のモデルの空き枠で決め直す（Strata など伸びないモデルは 1。他の要求が枠を使っていれば減る）
            verify_parallel=lambda: parallel_slots.free_slots(body.base_url, verify_model, limits["llm_parallel"], limits["llm_reserve"]),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        restore_state = await runtime_policy.restore_deep_research_context(context_state)
        context_state.update(restore_state)
        if progress:
            progress(
                "context_restore", f"Deep Research CTX: {restore_state['restore_reason']}", 0,
                {"context_profile": context_state},
            )
    if result.get("mode") == "deep_plan":   # 計画の確認: ここで止める（資料もレポートも無い）
        result["report"] = ""
        result["research"] = {"context_profile": context_state}
        return result
    result["research"]["context_profile"] = context_state
    if isinstance(result["research"].get("llm"), dict):
        result["research"]["llm"]["fallbacks"] = role_stats.get("fallbacks", {})
    if external_research_blocked():
        result["research"]["offline_research"] = True
        result["report"] = f"> {OFFLINE_NOTICE}。添付・資料とローカルのコードだけで調べました。\n\n{result.get('report', '')}"
    return result


# ---- ワークフロー生成 ----


GEN_SYSTEM = """あなたは AONEXIS のワークフロー設計器です。ユーザーの目的から、
実行可能なワークフロー定義を **JSON のみ** で出力します。形式:
{"name":"...", "nodes":[{"id":"n1","type":"...","name":"...","config":{...}}],
 "edges":[{"source":"n1","target":"n2","branch":null}]}

規則:
- 必ず trigger ノードを1つだけ含める（id は "trigger" 推奨、config は {"mode":"manual"}）
- 使用できる type は以下のノード一覧のみ。存在しない type は使わない
- テンプレートは {{ノードID.フィールド}} で前段出力を参照
- 分岐ノードは edges の branch に "true"/"false"、ループは "body"/"done" を指定
- チャット応答/結果表示には signal.display ノードを最後に置く
- LLM を使うノードの base_url/model は {base_url} / {model} を設定
- 余計な説明は書かず JSON だけを返す

利用可能ノード:
{catalog}
"""

WORKFLOW_SCHEMA = {
    "type": "object",
    "required": ["name", "nodes", "edges"],
    "properties": {
        "name": {"type": "string"},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object", "required": ["id", "type", "config"],
                "properties": {
                    "id": {"type": "string"}, "type": {"type": "string"},
                    "name": {"type": "string"}, "config": {"type": "object"},
                },
            },
        },
        "edges": {
            "type": "array",
            "items": {
                "type": "object", "required": ["source", "target"],
                "properties": {
                    "source": {"type": "string"}, "target": {"type": "string"},
                    "branch": {"type": ["string", "null"]},
                },
            },
        },
    },
}


def _gen_system(base_url: str, model: str) -> str:
    return (GEN_SYSTEM
            .replace("{catalog}", catalog.catalog_prompt())
            .replace("{base_url}", base_url)
            .replace("{model}", model))


def _extract_json(text: str) -> dict:
    """説明文やcode fenceが混じっても、最初の完全なJSON objectを取り出す。"""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("LLM が完全な JSON object を返しませんでした")


def _workflow_max_tokens(base_url: str, model: str) -> int:
    """ワークフローJSONも選択モデルの個別出力上限へ従う。"""
    from app.models_mgmt.runtime_policy import model_output_tokens

    return model_output_tokens(base_url, model)


def _validate_generated(definition: dict) -> list[str]:
    """未知タイプ + 構造検証 + 意味検証（エラーのみ）。問題のリストを返す（空なら OK）。"""
    from app.workflows.validation import semantic_check

    problems: list[str] = []
    unknown = sorted({str(n.get("type")) for n in definition.get("nodes", [])} - catalog.valid_types())
    if unknown:
        problems.append(f"存在しないノード type が使われています: {', '.join(unknown)}")
    try:
        engine.validate_definition(json.dumps(definition))
    except engine.DefinitionError as e:
        problems.append(str(e))
    if not problems:  # 構造 OK のときのみ意味検証（エラーだけ修正対象に）
        errors, _ = semantic_check(definition.get("nodes", []), definition.get("edges", []))
        problems.extend(errors)
    return problems


def _quality(definition: dict, run_ok: bool | None = None) -> dict:
    from app.workflows.validation import quality_score

    return quality_score(definition.get("nodes", []), definition.get("edges", []), run_ok)


class RegisterBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    definition: dict
    run: bool = False


@router.post("/register-workflow", status_code=201)
async def register_workflow(
    body: RegisterBody,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db: Session = Depends(get_db),
):
    """生成/編集した定義をワークフローとして登録する。run=true で即実行（動作確認）。"""
    definition = json.dumps(body.definition, ensure_ascii=False)
    try:
        engine.validate_definition(definition)
    except engine.DefinitionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    wf = Workflow(name=body.name, description="AI アシスタント生成", definition_json=definition, created_by=user.id)
    db.add(wf)
    db.commit()
    wf_id, wf_name = wf.id, wf.name
    audit.record(db, "workflow.generate", user=user, resource_type="workflow", resource_id=str(wf_id), request=request, metadata={"name": wf_name})
    result: dict = {"id": wf_id, "name": wf_name}
    if body.run:
        try:
            result["execution_id"] = await engine.run_workflow(wf_id, trigger_type="chat-gen")
        except Exception as e:
            result["run_error"] = str(e)[:200]
    return result


# ---- 自動ビルド（生成→検証→登録→実行→確認→修正のループ） ----

BUILD_MAX_ATTEMPTS = 4
BUILD_RUN_TIMEOUT = 180  # 動作確認 1 回あたりの待ち上限（秒）


def _db_call(fn):
    """SessionLocal を開いて fn(db) を実行するヘルパー（スレッドで呼ぶ）。"""
    db = SessionLocal()
    try:
        return fn(db)
    finally:
        db.close()


def _failure_summary(context: dict, error: str) -> str:
    """実行コンテキストから失敗ノードの情報を抽出して LLM 修正用の説明を作る。"""
    lines = [f"実行エラー: {error}"] if error else []
    for node_id, entry in context.items():
        if not isinstance(entry, dict) or node_id.startswith("__"):
            continue
        if entry.get("status") in ("FAILED", "TIMED_OUT"):
            lines.append(f"ノード {node_id}: {entry.get('status')} — {entry.get('error', '')}")
    return "\n".join(lines) or "詳細不明の失敗"


async def _run_build_job(job, req: dict, user_id: int) -> dict:
    """自動ビルド本体（サーバー側ジョブ。ブラウザを閉じても継続する）。"""

    async def emit(payload: dict) -> None:
        job.emit(payload)
        if payload.get("type") == "phase":
            job.set_progress(str(payload.get("phase", "")))

    goal = str(req.get("goal", "")).strip()
    base_url = str(req.get("base_url") or default_llm_url())
    model = str(req.get("model") or "llama3.2")
    api_key = str(req.get("api_key") or "")
    name = str(req.get("name") or "").strip()
    run_check = bool(req.get("run_check", True))
    definition: dict | None = req.get("definition") or None

    history: list[dict] = [
        {"role": "system", "content": _gen_system(base_url, model)},
        {"role": "user", "content": goal or "以下の定義を修正してください"},
    ]
    wf_id: int | None = None
    exec_id: int | None = None
    status = "FAILED"

    if True:  # 旧 WS 実装との差分を最小にするためのブロック
        for attempt in range(1, BUILD_MAX_ATTEMPTS + 1):
            # 1. 生成（definition が与えられた最初の周は省略）
            if definition is None:
                await emit({"type": "phase", "phase": "generate", "attempt": attempt})
                try:
                    content = await _llm(
                        history, base_url, model, api_key, temperature=0.2,
                        max_tokens=_workflow_max_tokens(base_url, model), disable_thinking=True,
                        response_format={"type": "json_schema", "schema": WORKFLOW_SCHEMA},
                    )
                except HTTPException as e:
                    await emit({"type": "error", "message": e.detail})
                    return {"status": "FAILED", "error": str(e.detail)}
                try:
                    data = _extract_json(content)
                except (ValueError, json.JSONDecodeError) as e:
                    await emit({"type": "log", "message": f"JSON 解析失敗: {e} — 再生成します"})
                    history += [{"role": "assistant", "content": content},
                                {"role": "user", "content": f"JSON の解析に失敗しました（{e}）。正しい JSON のみを返してください。"}]
                    continue
                definition = {"nodes": data.get("nodes", []), "edges": data.get("edges", [])}
                name = name or str(data.get("name", "") or "生成ワークフロー")

            # 2. 検証
            await emit({"type": "phase", "phase": "validate", "attempt": attempt})
            problems = _validate_generated(definition)
            if problems:
                await emit({"type": "log", "message": "検証 NG: " + " / ".join(problems)})
                history += [{"role": "assistant", "content": json.dumps(definition, ensure_ascii=False)},
                            {"role": "user", "content": "検証エラーです。修正した JSON のみを返してください:\n" + "\n".join(problems)}]
                definition = None
                continue
            await emit({"type": "log", "message": f"検証 OK（ノード {len(definition['nodes'])} 個）",
                        "definition": definition, "name": name})

            # 3. 登録 or 定義更新
            def_json = json.dumps(definition, ensure_ascii=False)
            if wf_id is None:
                def create(db: Session) -> int:
                    wf = Workflow(name=name or "生成ワークフロー", description=f"AI 自動構築: {goal[:180]}",
                                  definition_json=def_json, created_by=user_id)
                    db.add(wf)
                    db.commit()
                    audit.record(db, "workflow.generate", resource_type="workflow",
                                 resource_id=str(wf.id), metadata={"name": wf.name, "auto_build": True})
                    return wf.id

                wf_id = await asyncio.to_thread(_db_call, create)
                await emit({"type": "phase", "phase": "register", "workflow_id": wf_id})
            else:
                def update(db: Session) -> None:
                    wf = db.get(Workflow, wf_id)
                    if wf is not None:
                        wf.definition_json = def_json
                        db.commit()

                await asyncio.to_thread(_db_call, update)
                await emit({"type": "log", "message": f"修正した定義でワークフロー #{wf_id} を更新しました"})

            if not run_check:
                status = "REGISTERED"
                break

            # 4. 実行（動作確認）
            await emit({"type": "phase", "phase": "run", "attempt": attempt, "workflow_id": wf_id})
            exec_id = await engine.run_workflow(wf_id, trigger_type="chat-build", input_data={"message": goal})

            deadline = asyncio.get_event_loop().time() + BUILD_RUN_TIMEOUT
            row_status, row_error, context = "RUNNING", "", {}
            while asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(1.5)

                def fetch(db: Session) -> tuple[str, str, str]:
                    r = db.get(WorkflowExecution, exec_id)
                    return (r.status, r.error or "", r.context_json or "{}") if r else ("FAILED", "実行レコード消失", "{}")

                row_status, row_error, ctx_json = await asyncio.to_thread(_db_call, fetch)
                if row_status != "RUNNING":
                    context = json.loads(ctx_json)
                    break
            else:
                engine.cancel_execution(exec_id)
                row_status, row_error = "TIMED_OUT", f"動作確認が {BUILD_RUN_TIMEOUT} 秒以内に終わりませんでした"

            await emit({"type": "phase", "phase": "check", "status": row_status, "execution_id": exec_id})
            if row_status == "SUCCEEDED":
                status = "SUCCEEDED"
                break

            # 5. 失敗 → LLM に修正させて再試行
            summary = _failure_summary(context, row_error)
            await emit({"type": "log", "message": f"動作確認 NG:\n{summary}"})
            if attempt >= BUILD_MAX_ATTEMPTS:
                break
            history += [{"role": "assistant", "content": json.dumps(definition, ensure_ascii=False)},
                        {"role": "user", "content":
                         f"実行したところ失敗しました。原因を直した完全な JSON のみを返してください。\n{summary}"}]
            definition = None

        # 品質スコア（実動作の成否を反映）
        run_ok = True if status == "SUCCEEDED" else (False if run_check else None)
        quality = _quality(definition, run_ok) if definition else None
        await emit({"type": "done", "status": status, "workflow_id": wf_id,
                    "execution_id": exec_id, "name": name, "quality": quality})
    return {"status": status, "workflow_id": wf_id, "execution_id": exec_id, "name": name}


@socket_router.websocket("/build")
async def build_workflow_stream(websocket: WebSocket):
    """自然言語の目的からワークフローを自動構築する（サーバー側ジョブ + ストリーム）。

    受信(最初の1メッセージ):
      {goal, base_url, model, api_key?, name?, definition?, run_check?} で新規開始、
      または {job_id} で切断後の再接続。
    送信イベント: {type: job|phase|log|done|error, ...}
    ビルド本体はジョブとして走るため、WS を閉じても処理は継続する。
    """
    from app.jobs import service as jobs_svc

    db = SessionLocal()
    try:
        user = await authenticate_websocket(websocket, db, "workflows.edit")
        if user is None:
            return
        user_id = user.id
    finally:
        db.close()
    await websocket.accept()
    try:
        first = await asyncio.wait_for(websocket.receive_text(), timeout=20)
        req = json.loads(first)
    except Exception:
        await websocket.close(code=4400)
        return

    job = None
    if req.get("job_id"):
        job = jobs_svc.get(str(req["job_id"]))
        if job is None or job.kind != "workflow.build" or not jobs_svc.visible_to(job, user_id):
            await websocket.send_text(json.dumps({"type": "error", "message": "ジョブが見つかりません"}))
            await websocket.close()
            return
    else:
        goal = str(req.get("goal", "")).strip()
        if not goal and not req.get("definition"):
            await websocket.send_text(json.dumps({"type": "error", "message": "goal か definition が必要です"}))
            await websocket.close()
            return
        job = jobs_svc.create("workflow.build", f"自動ビルド: {goal[:60]}",
                              lambda j: _run_build_job(j, req, user_id), owner_user_id=user_id,
                              idempotency_key=str(req.get("idempotency_key") or "") or None, priority=5)

    # ジョブのイベントをストリーム（切断してもジョブは続く。job_id で再接続可能）
    try:
        await websocket.send_text(json.dumps({"type": "job", "job_id": job.id}, ensure_ascii=False))
        cursor = job.event_offset
        while True:
            await jobs_svc.wait_events(job, cursor)
            events, next_cursor, truncated = job.events_since(cursor)
            if truncated:
                await websocket.send_text(json.dumps({
                    "type": "log", "message": "一部の詳細ログを省略し、最新状態へ追いつきました",
                }, ensure_ascii=False))
            for ev in events:
                await websocket.send_text(json.dumps(ev, ensure_ascii=False))
            cursor = next_cursor
            if job.status not in ("queued", "running") and cursor >= job.event_sequence:
                if job.status == "failed":
                    await websocket.send_text(json.dumps({"type": "error", "message": job.error}, ensure_ascii=False))
                break
    except WebSocketDisconnect:
        return
    except Exception:
        pass
    finally:
        try:
            await websocket.close()
        except RuntimeError:
            pass
