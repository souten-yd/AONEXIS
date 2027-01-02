"""LLM runtimeの生成処理をprovider差分から分離する共通契約。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from app.http_tls import shared_ssl_context
from app.models_mgmt import vram_gate
from app.models_mgmt.thinking import template_arguments_ok

logger = logging.getLogger(__name__)


def _timing_target(base_url: str) -> tuple[int, bool]:
    """(ポート, ローカルのエンジンか)。外部モデルはゲートウェイ自身へ送られ（cloud:）、外の URL は
    この PC で動いていないので、LLM の電気代の「処理中」に数えない。"""
    from app.models_mgmt.gateway import is_gateway_url

    base = normalize_openai_base(base_url)
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    local = host in ("127.0.0.1", "localhost", "::1") and not is_gateway_url(base)
    return parts.port or 0, local

def _trace_args(request: "RuntimeChatRequest") -> dict[str, Any]:
    """live_stats.begin へ渡す使用の記録の引数。準備（起動・載せ替え）が 3 秒以上かかったら載せ替えを伴ったとみなす。"""
    return {"kind": "direct", "model": request.model, "wait_ms": request.prepared_ms,
            "swapped": request.prepared_ms >= 3000.0}


class RuntimeProviderError(RuntimeError):
    """provider固有情報や秘密値を含めない生成エラー。

    上流（ランタイム・ノード）が HTTP の 4xx を返したときは status と upstream（code・message・n_prompt_tokens・n_ctx だけ）を持つ。
    Add-on へ 502 にまとめず、そのまま渡して判断（分けて再送・待つ）させるため。入力の本文は入れない。"""

    status: int = 0
    upstream: dict[str, Any] | None = None

    def __init__(self, *args: object, status: int = 0, upstream: dict[str, Any] | None = None, retry_after: str = "") -> None:
        super().__init__(*args)
        self.status = status
        self.upstream = upstream
        self.retry_after = retry_after


def upstream_error_fields(body: Any) -> dict[str, Any]:
    """上流の OpenAI 形式のエラー本文から、記録・返却してよい項目だけを取り出す（code・message・n_prompt_tokens・n_ctx）。
    message は 300 字まで。本文（入力の中身）は取り出さない。形が違えば空。"""
    if not isinstance(body, dict):
        return {}
    err = body.get("error")
    if not isinstance(err, dict):
        err = body if ("code" in body or "message" in body) else {}
    out: dict[str, Any] = {}
    code = err.get("code") or err.get("type")
    if code:
        out["code"] = str(code)[:80]
    if err.get("message"):
        out["message"] = str(err["message"])[:300]
    for key in ("n_prompt_tokens", "n_ctx"):
        value = err.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


class GenerationCancelled(RuntimeProviderError):
    pass


@dataclass(slots=True)
class RuntimeChatRequest:
    base_url: str
    model: str
    messages: list[dict[str, Any]]
    api_key: str = ""
    # None は「送らない」: 各モデルの設定（llama.cpp の個別設定、Strata / Maya-S のモデルカード
    # 推奨値）に任せる。構造化生成などで決め打ちしたい呼び出しだけ数値を渡す。
    temperature: float | None = 0.4
    max_tokens: int = 2048
    # max_tokens に思考の分を足したときの、足す前の値。相手が断ったら、この値でやり直す（None = 足していない）
    plain_max_tokens: int | None = None
    thinking: bool | str | None = None
    disable_thinking: bool = False
    # OpenAI互換の思考強度（low/medium/high/xhigh）。モデル個別設定から解決する。
    reasoning_effort: str | None = None
    response_format: dict[str, Any] | None = None
    # Deep Research等の大規模入力で要求するcontext。providerがrequest単位で対応する場合だけ使う。
    context_window: int | None = None
    timeout_seconds: int = 300
    local_only: bool = False
    managed_chat: bool = False
    # 発明の内容を含む要求。local_only と同じく cloud: を拒否し、ゲートウェイにも印を付けて二重に守る。
    # local_only=True も機密扱い（loopback の検査は local_only のときだけ）。
    confidential: bool = False
    # ゲートウェイへ送るときに名乗る呼び出し元（外部モデルの許可はこの単位）。
    # 既定は許可の対象外（internal → ゲートウェイでは api 扱い）。AI アシスタントの経路だけが
    # 明示的に "assistant" を名乗る。Add-on などが黙ってアシスタントの許可を使わないため。
    client: str = "internal"
    # モデル自身が呼ぶ道具（OpenAI 互換の tools）。渡したときだけ送る。呼ばれたら "tool_call" の chunk で返す
    tools: list[dict[str, Any]] | None = None
    # 要求の本文へそのまま足す OpenAI 互換の追加の項目（vLLM の skip_special_tokens など）。None は足さない
    extra_body: dict[str, Any] | None = None
    # 呼び出し側（Add-on 用 AI ゲートウェイ）が、すでに llm_admission で受け入れ済み（二重に数えない）。
    pre_admitted: bool = False
    # Maya の拒否の除去（要求ごとの入／切。None はモデルの既定）。Maya の provider だけが読む（ほかのランタイムへは送らない）
    ablate: bool | None = None
    # 記録用（llm_trace）。_prepare（起動・載せ替えの待ち）にかかった ms。provider が入れる。呼び出し側は触らない
    prepared_ms: float = 0.0
    # 記録用。答えた機械の id（この機械は local）と、答えたモデル。応答にある事実だけを provider が入れ、分からなければ空のまま
    answered_by: str = ""
    answered_model: str = ""
    # 選んだ機械が使えず、この機械が代わりに答えたときの「機械の id;理由」（ゲートウェイの見出し。node_router.stand_in）
    stood_in: str = ""


@dataclass(slots=True)
class RuntimeChunk:
    type: Literal["content", "thinking", "usage", "tool_call"]
    content: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    # type == "tool_call": [{"id", "name", "arguments"（JSON 文字列）}]
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


class ToolsUnsupported(RuntimeError):
    """endpoint が tools 付きの要求を受け付けなかった（道具を呼べないモデル・runtime）。呼び出し側は道具なしで続ける。"""


def normalize_openai_base(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


# 出力の文法では守らせられず、strict の要求を 400 で断るランタイムがある語（Splash 1.9 の tool_schema.UNENFORCED_KEYWORDS をソースで確認。
# llama.cpp は黙って無視する）。どれも「さらに絞る」語なので、外しても正しい返事は断られない。守りたい制約は受け取る側のコードで確かめる。
_UNENFORCED_KEYWORDS = frozenset({
    "uniqueItems", "contains", "minContains", "maxContains", "not", "if", "then", "else", "dependentSchemas", "dependentRequired",
    "dependencies", "propertyNames", "unevaluatedProperties", "unevaluatedItems",
})
_SCHEMA_MAPS = ("properties", "patternProperties", "$defs", "definitions")                        # 名前 → schema（名前は語ではない）
_SUBSCHEMAS = ("items", "prefixItems", "additionalItems", "additionalProperties", "allOf", "anyOf", "oneOf")


def _enforceable_schema(schema: Any) -> Any:
    """schema の位置にある、文法で守れない語だけを外した写し。項目の名前・enum や default の値には触らない。"""
    if isinstance(schema, list):
        return [_enforceable_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _UNENFORCED_KEYWORDS:
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            value = {name: _enforceable_schema(item) for name, item in value.items()}
        elif key in _SUBSCHEMAS:
            value = _enforceable_schema(value)
        out[key] = value
    return out


def normalize_response_format(value: dict[str, Any]) -> dict[str, Any]:
    """内部の簡略schema表現をOpenAI互換の標準payloadへ正規化する。strict の schema からは、ランタイムが断る語を外す（全部の構造化出力がここを通る）。"""
    if value.get("type") != "json_schema":
        return value
    if "schema" in value:
        spec = {"name": str(value.get("name") or "structured_output"), "schema": value["schema"], "strict": bool(value.get("strict", True))}
    elif isinstance(value.get("json_schema"), dict):
        spec = value["json_schema"]
    else:
        return value
    if spec.get("strict") and "schema" in spec:
        spec = {**spec, "schema": _enforceable_schema(spec["schema"])}
    return {"type": "json_schema", "json_schema": spec}


def response_format_candidates(value: dict[str, Any] | None) -> list[dict[str, Any] | None]:
    """provider差を吸収する構造化出力dialectの優先順。

    OpenAI標準JSON Schemaを第一候補にし、未対応runtimeではJSON Object、最後に
    prompt制約のみへ段階的に退避する。llama.cpp/vLLM/外部OpenAI互換で共有する。
    """
    if value is None:
        return [None]
    normalized = normalize_response_format(value)
    if normalized.get("type") == "json_schema":
        return [normalized, {"type": "json_object"}, None]
    if normalized.get("type") == "json_object":
        return [normalized, None]
    return [normalized, None]


def check_destination(request: RuntimeChatRequest) -> None:
    """LLM の出口の共通の関門。chat・embeddings・rerank のどれも、送る前にここを通る（道は関所に集める）。

    ① 機密・ローカル専用の要求は cloud: と loopback 以外の宛先を断る ② 外へ出うる宛先は、秘密のスコープ
    （confidential_scope）の中なら ExternalResearchBlocked で止める。"""
    from app.security import caller_tier
    from app.security.offline import check_external_guard

    check_external_guard()
    if request.confidential and str(request.model or "").startswith("cloud:"):
        raise RuntimeProviderError("発明の内容を含むため、外部のモデルへは送れません")
    if request.confidential and not request.local_only and not caller_tier.hand_url(request.base_url):
        # 機密の要求は cloud: だけでなく、外部 URL の直叩きも止める（loopback のゲートウェイ・ローカルのランタイムだけ通す）
        raise RuntimeProviderError("発明の内容を含むため、この PC のモデル以外の接続先へは送れません")
    if request.local_only:
        # ゲートウェイは loopback だが、cloud: はそこから外部へ出る。ローカル専用の要求では通さない。
        if str(request.model or "").startswith("cloud:"):
            raise RuntimeProviderError("local-only transport cannot use an external model")
        if not caller_tier.hand_url(request.base_url):
            raise RuntimeProviderError("local-only transport requires a loopback endpoint or a hand node")
    if caller_tier.leaves_machine(request.base_url, request.model):
        from app.security.offline import ensure_external_allowed

        ensure_external_allowed("外部の LLM への送信")


async def check_task(request: RuntimeChatRequest) -> None:
    """用途の入切（models_mgmt/llm_tasks）。文を作る要求だけ（埋め込み・並べ直しは部品なので見ない）。"""
    from app.models_mgmt import llm_tasks

    try:
        llm_tasks.check_internal(request.client)      # 呼び出しの階層を見るので、thread へ出さずにここで（読むのは小さな 1 ファイル）
    except llm_tasks.TaskOff as exc:
        raise RuntimeProviderError(str(exc), status=403) from None


async def _verify_managed_listener(request: RuntimeChatRequest, *, port: int | None = None) -> None:
    """Tokenizers, like completion, receive the full conversation and need the same guard."""
    if not request.managed_chat:
        return
    from app.security import caller_tier

    if (port is not None and urlsplit(request.base_url).port != port) or not await asyncio.to_thread(
            caller_tier.serving, request.base_url, request.model):
        raise RuntimeProviderError("この会話のローカル LLM の実行元を確認できません")


async def _fit_to_server(root: str, payload: dict[str, Any]) -> dict[str, Any]:
    """会話の要求を、送る先のサーバーに合わせる（MLX・Splash だけ。ほかはそのまま返す）。送る直前に、どの出口でも通る。"""
    from app.models_mgmt import container_runtime

    server = await asyncio.to_thread(container_runtime.process_module_at, root)
    if server is None:
        return payload
    module, cfg = server
    fitted = dict(payload)
    try:
        await asyncio.to_thread(module.prepare, fitted, cfg)
    except ValueError as exc:
        raise RuntimeProviderError(str(exc), status=400) from exc
    return fitted


async def post_json(
    request: RuntimeChatRequest, path: str, payload: dict[str, Any], *,
    timeout: float | None = None, base: str | None = None, normalize: bool = False, record: bool = True,
    admit: bool = True,
) -> httpx.Response:
    """OpenAI 互換の endpoint へ JSON を POST する LLM の出口（chat/completions・embeddings・rerank 共通）。

    呼び出し元の名乗り（client）・機密の印・Authorization・loopback 限定・秘密のスコープの検査を 1 か所で付ける。
    応答の解釈と HTTP エラーの扱いは呼び出し側に任せる（ノードごとに文言・再送の規則が違うため）。

    record: ローカルのランタイムへの直結を使用の記録（llm_trace）へ 1 件足す。provider の complete は live_stats で
    記録するので False で呼ぶ（二重に数えない）。ゲートウェイ宛はゲートウェイ側で記録するので足さない。

    admit: chat/completions だけ、ローカルの管理下のモデル宛なら llm_admission の受け入れ（実行中の数・載せ替えの順番・
    貸し出し中の待ち）を通す（設定 internal_admission が入のときだけ実際に待つ。切は数えるだけ）。provider の中から呼ぶときは
    provider が 1 回の生成ぜんぶを受け入れているので False（二重に数えない）。埋め込み・rerank は通さない。"""
    check_destination(request)
    if admit and path.endswith("/chat/completions"):
        await check_task(request)      # provider の中から呼ぶとき（admit=False）は、provider の入口で済んでいる
    if request.managed_chat:
        from app.security import caller_tier

        if base not in (None, request.base_url) or not await asyncio.to_thread(
                caller_tier.serving, request.base_url, request.model):
            raise RuntimeProviderError("この会話のローカル LLM の実行元を確認できません")
    root = base if base is not None else request.base_url
    root = normalize_openai_base(root) if normalize else root.rstrip("/")
    if path.endswith("/chat/completions"):
        payload = await _fit_to_server(root, payload)
    started = time.monotonic()

    import contextlib

    from app.models_mgmt import llm_admission

    admission = (llm_admission.internal(root, pre_admitted=request.pre_admitted)
                 if admit and path.endswith("/chat/completions") else contextlib.nullcontext())
    async with admission:
        async with httpx.AsyncClient(timeout=timeout if timeout is not None else request.timeout_seconds,
                                     trust_env=not request.local_only, follow_redirects=False) as client:
            from app.security.offline import check_external_guard

            check_external_guard()   # admission may have waited
            response = await client.post(root + path, json=payload, headers=_request_headers(request))
    if record:
        try:
            _record_direct(request, root, path, response, started)
        except Exception:  # noqa: BLE001 - 記録の不調で LLM の応答を失わない
            pass
    return response


def _record_direct(request: RuntimeChatRequest, root: str, path: str, response: httpx.Response, started: float) -> None:
    from app.models_mgmt import llm_trace
    from app.models_mgmt.gateway import is_gateway_url
    from app.security import caller_tier

    if caller_tier.leaves_machine(request.base_url, request.model) or is_gateway_url(root):
        return
    kind = "embed" if "embed" in path else "rerank" if "rerank" in path else "direct"
    prompt, completion = (0, 0) if kind == "embed" and len(response.content) > 65536 else llm_trace.tokens_from_body(response.content)
    llm_trace.record_call(llm_trace.infer_caller(), kind, request.model or "unknown", prompt_tokens=prompt,
                          completion_tokens=completion, duration_ms=(time.monotonic() - started) * 1000)


class LlmRuntimeProvider(ABC):
    kind = "unknown"
    # 会話で道具（tool calling）を渡してよいか。実機で「呼ぶ・結果を受けて続ける」を確かめた runtime だけ True にする。
    # 道具を黙って無視する runtime に渡すと、資料を一度も探さなくなるため（2026-11-20）
    tools_verified = False

    def __init__(self) -> None:
        self._active: dict[str, asyncio.Event] = {}

    def get_capabilities(self) -> set[str]:
        return {"chat", "stream", "cancel"}

    @property
    def active_request_count(self) -> int:
        return len(self._active)

    async def complete(self, request: RuntimeChatRequest) -> str:
        # P4: ローカルの管理下のモデルなら、1 回の生成ぜんぶ（起動・準備・推論）を受け入れる。切（既定）は影の記録だけ
        from app.models_mgmt import llm_admission

        await check_task(request)
        async with llm_admission.internal(request.base_url, pre_admitted=request.pre_admitted):
            await self._timed_prepare(request)
            return await self._complete_impl(request)

    async def _timed_prepare(self, request: RuntimeChatRequest) -> None:
        started = time.monotonic()
        await self._prepare(request)
        await _verify_managed_listener(request)
        request.prepared_ms = (time.monotonic() - started) * 1000

    async def stream_chat(
        self, request: RuntimeChatRequest, *, request_id: str | None = None,
    ) -> AsyncIterator[RuntimeChunk]:
        await check_task(request)
        identifier = request_id or uuid.uuid4().hex
        if identifier in self._active:
            raise RuntimeProviderError("同じrequest IDの生成が既に実行中です")
        cancel_event = asyncio.Event()
        self._active[identifier] = cancel_event
        try:
            from app.models_mgmt import llm_admission

            async with llm_admission.internal(request.base_url, pre_admitted=request.pre_admitted):
                await self._timed_prepare(request)
                async for chunk in self._stream_impl(request, cancel_event):
                    if cancel_event.is_set():
                        raise GenerationCancelled("生成をキャンセルしました")
                    yield chunk
                if cancel_event.is_set():
                    raise GenerationCancelled("生成をキャンセルしました")
        finally:
            self._active.pop(identifier, None)

    async def cancel(self, request_id: str) -> bool:
        event = self._active.get(request_id)
        if event is None:
            return False
        event.set()
        return True

    async def _prepare(self, request: RuntimeChatRequest) -> None:
        check_destination(request)
        if request.managed_chat:
            from app.security import caller_tier

            if not await asyncio.to_thread(caller_tier.registered, request.base_url, request.model):
                raise RuntimeProviderError("この会話には管理下のローカル LLM が必要です")
        from app.models_mgmt.runtime_policy import ensure_gpu_profile

        try:
            await asyncio.to_thread(ensure_gpu_profile, base_url=request.base_url)
        except RuntimeError as exc:
            raise RuntimeProviderError(str(exc)) from exc

    @abstractmethod
    async def _complete_impl(self, request: RuntimeChatRequest) -> str: ...

    @abstractmethod
    async def _stream_impl(
        self, request: RuntimeChatRequest, cancel_event: asyncio.Event,
    ) -> AsyncIterator[RuntimeChunk]: ...


def _request_headers(request: RuntimeChatRequest) -> dict[str, str]:
    """生成要求のヘッダ。ゲートウェイ宛にだけ呼び出し元を名乗る（1 か所で付ける）。"""
    from app.models_mgmt import gateway

    return {"Authorization": f"Bearer {gateway.internal_api_key(request.base_url, request.api_key)}",
            **gateway.client_headers(request.base_url, request.client),
            **gateway.confidential_headers(request.base_url, request.confidential or request.local_only)}


ANSWERED_BY = "X-Control-Deck-Node"      # ゲートウェイの応答の見出し: 別の機械が答えたときの、その id（main.py が付ける）


def _note_answer(request: RuntimeChatRequest, response: httpx.Response) -> None:
    """答えた機械とモデルを控える。クラウド・外の URL・ミラーの上流など、こちらから見えない相手は空のまま（推測しない）。"""
    from app.models_mgmt import gateway, node_router, nodes

    if str(request.model).startswith("cloud:") or gateway.upstream_base():
        return
    if gateway.is_gateway_url(request.base_url):
        request.answered_by = response.headers.get(ANSWERED_BY) or nodes.LOCAL_ID      # モデルは応答の中の名前を使う
        request.stood_in = response.headers.get(node_router.STAND_IN_HEADER) or ""
    elif _timing_target(request.base_url)[1]:
        request.answered_by, request.answered_model = nodes.LOCAL_ID, request.model


def _http_error(request: RuntimeChatRequest, status_code: int, body: bytes | str = b"") -> RuntimeProviderError:
    """ゲートウェイが返した理由（外部送信が未許可・上限額など）は利用者へそのまま伝える。"""
    from app.models_mgmt import gateway
    from app.placement import asks

    detail = ""
    if gateway.is_gateway_url(request.base_url):
        try:
            detail = asks.said(body) or str(json.loads(body).get("detail") or "")[:300]
        except (ValueError, AttributeError, TypeError):
            detail = ""
    upstream: dict[str, Any] = {}
    if 400 <= status_code < 500:
        try:
            upstream = upstream_error_fields(json.loads(body))
        except (ValueError, TypeError):
            upstream = {}
    return RuntimeProviderError(detail or upstream.get("message") or f"LLM HTTPエラー {status_code}",
                                status=status_code if 400 <= status_code < 500 else 0, upstream=upstream or None)


_refused_formats: set[tuple[str, str, str]] = set()


def _without_thinking_arguments(request: RuntimeChatRequest, payload: dict[str, Any]) -> dict[str, Any] | None:
    """思考を切る引数と、足した思考の枠を外した要求。外すものが無ければ None。"""
    room = min(payload["max_tokens"], request.plain_max_tokens or payload["max_tokens"])
    if "chat_template_kwargs" not in payload and room == payload["max_tokens"]:
        return None
    return {**{k: v for k, v in payload.items() if k != "chat_template_kwargs"}, "max_tokens": room}


def _blames_thinking_arguments(response: httpx.Response) -> bool:
    return any(word in response.text for word in ("chat_template_kwargs", "enable_thinking", "max_tokens", "max_completion_tokens"))


_OVERFLOW = re.compile(r"context_length_exceeded|exceed_context_size|(?:maximum|available|model'?s?) context|context (?:length|size|window)[^.]{0,40}exceed"
                       r"|exceeds?[^.]{0,40}context|n_ctx|(?:prompt|input|request) (?:is )?too long|too many (?:input )?tokens", re.I)


def _context_overflow(response: httpx.Response) -> bool:
    """文脈の長さを超えた拒否か。形や引数を変えて送り直しても通らない。"""
    return bool(_OVERFLOW.search(response.text))


def _note_format_refused(request: RuntimeChatRequest, candidate: dict[str, Any] | None, response: httpx.Response) -> None:
    """schema を断られて緩い形で送り直すことを、黙って済ませず記録する（診断の「警告・エラー」に出る。同じ相手・形・理由は 1 回だけ）。"""
    if not candidate or candidate.get("type") != "json_schema":
        return
    try:
        reason = str(upstream_error_fields(response.json()).get("message") or "")[:200]
    except (ValueError, TypeError, AttributeError):
        reason = ""
    name = str((candidate.get("json_schema") or {}).get("name") or "")
    key = (request.model, name, reason)
    if key in _refused_formats or len(_refused_formats) >= 256:
        return
    _refused_formats.add(key)
    logger.warning("LLM が出力の形（%s）を付けた要求を HTTP %s で断りました。形の指定を緩めて送り直します: %s", name, response.status_code, reason or "理由なし")


class OpenAICompatibleRuntimeProvider(LlmRuntimeProvider):
    kind = "openai-compatible"

    @staticmethod
    def _response_format(value: dict[str, Any]) -> dict[str, Any]:
        return normalize_response_format(value)

    def _payload(self, request: RuntimeChatRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": request.messages,
            "stream": stream,
            "max_tokens": request.max_tokens,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        # 思考の入／切を会話の型へ渡す引数。知らない引数を断る相手（クラウド・登録の無い外部の URL）には送らない
        off = request.disable_thinking or request.thinking is False
        if (off or request.thinking is True or isinstance(request.thinking, str)) and template_arguments_ok(request.base_url, request.model):
            payload["chat_template_kwargs"] = {"enable_thinking": not off}
        # 思考強度を解釈できるendpoint向け。llama.cppはinstanceの--reasoning-budgetが正なので、
        # ここは外部OpenAI互換endpointへの伝達手段として使う。
        if request.reasoning_effort and not request.disable_thinking:
            payload["reasoning_effort"] = request.reasoning_effort
        if request.response_format is not None:
            payload["response_format"] = self._response_format(request.response_format)
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = "auto"
        if request.extra_body:
            payload.update(request.extra_body)
        return payload

    def _capacity_retries(self) -> int:
        """KV枯渇での再試行回数。共有KVを持つ管理下runtimeだけが上書きする。"""
        return 0

    async def _wait_for_capacity(self, request: RuntimeChatRequest) -> None:
        return None

    def _is_capacity_error(self, response: httpx.Response) -> bool:
        """KVプール枯渇による拒否か。

        llama.cpp は共有KVが尽きると 500 "Context size has been exceeded." を返す。
        単一リクエストがCTXを超える場合は 400 で別メッセージ（そちらは再試行しても無駄）。
        """
        if response.status_code != 500:
            return False
        message = ""
        try:
            message = str(response.json().get("error", {}).get("message") or "")
        except (ValueError, AttributeError, TypeError):
            message = ""
        if not message:
            # 本文がJSONでない/形が違う場合も取りこぼさない
            message = response.text or ""
        return "context size has been exceeded" in message.lower()

    async def _post(self, request: RuntimeChatRequest, payload: dict[str, Any]) -> httpx.Response:
        return await post_json(request, "/chat/completions", payload, normalize=True, record=False, admit=False)

    async def _complete_impl(self, request: RuntimeChatRequest) -> str:
        from app.models_mgmt import live_stats
        port, local = _timing_target(request.base_url)
        timing = live_stats.begin(port, local=local, **_trace_args(request))
        body: dict = {}
        try:
            text, body = await self._complete_body(request)
            return text
        finally:
            live_stats.end(timing, body.get("usage"), body.get("timings"))

    async def _complete_body(self, request: RuntimeChatRequest) -> tuple[str, dict]:
        payload = self._payload(request, stream=False)
        response: httpx.Response | None = None
        candidates = response_format_candidates(request.response_format)
        for candidate in candidates:
            attempt = dict(payload)
            if candidate is None:
                attempt.pop("response_format", None)
            else:
                attempt["response_format"] = candidate
            response = await self._post(request, attempt)
            for _ in range(self._capacity_retries()):
                if not self._is_capacity_error(response):
                    break
                # 共有KVが尽きて弾かれた。空くのを待って投げ直す。
                await self._wait_for_capacity(request)
                response = await self._post(request, attempt)
            if response.status_code < 400:
                break
            # 認証失敗、rate limit、provider内部障害はdialect差ではないので再送しない。
            if response.status_code not in {400, 404, 415, 422, 501}:
                break
            plain = _without_thinking_arguments(request, payload)
            overflow = _context_overflow(response)
            if overflow and (plain is None or plain["max_tokens"] >= payload["max_tokens"]):
                break      # 入力が長すぎる。足した思考の枠のせいでなければ、送り直しても同じ
            blamed = plain is not None and (overflow or _blames_thinking_arguments(response))
            if not blamed:
                _note_format_refused(request, candidate, response)
            if plain is not None and (blamed or candidate is candidates[-1]):
                # 思考を切る引数か、思考の分を足した枠を断られた。外して 1 回だけやり直す（全部の章が同じ理由で失敗するのを防ぐ）
                payload = plain
                attempt = {**{k: v for k, v in payload.items() if k != "response_format"}, **({"response_format": candidate} if candidate else {})}
                response = await self._post(request, attempt)
                if response.status_code not in {400, 404, 415, 422, 501} or _context_overflow(response):
                    break      # 通った、または混雑・障害・長さの超過（形を緩めて送り直しても同じ）
        if response is None:
            raise RuntimeProviderError("LLM応答がありません")
        if response.status_code >= 300:
            raise _http_error(request, response.status_code, response.content)
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            return str(message.get("content") or ""), body
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise RuntimeProviderError("LLM応答の形式が不正です") from exc

    async def _stream_impl(
        self, request: RuntimeChatRequest, cancel_event: asyncio.Event,
    ) -> AsyncIterator[RuntimeChunk]:
        payload = self._payload(request, stream=True)
        # 最終chunkで正確なprompt/completionトークン数を得る（OpenAI標準。未対応serverは無視する）
        payload["stream_options"] = {"include_usage": True}
        from app.models_mgmt import live_stats
        port, local = _timing_target(request.base_url)
        timing = live_stats.begin(port, local=local, **_trace_args(request))
        final_usage = None
        try:
            async for chunk in self._stream_lines(request, payload, cancel_event):
                if chunk.type in ("thinking", "content"):
                    live_stats.delta(timing, thinking=chunk.type == "thinking")
                elif chunk.type == "usage":
                    final_usage = chunk.usage
                yield chunk
        finally:
            live_stats.end(timing, final_usage)  # streamed: ControlDeck's own timing

    async def _stream_lines(
        self, request: RuntimeChatRequest, payload: dict[str, Any], cancel_event: asyncio.Event,
    ) -> AsyncIterator[RuntimeChunk]:
        check_destination(request)
        if request.managed_chat:
            from app.security import caller_tier

            if not await asyncio.to_thread(caller_tier.serving, request.base_url, request.model):
                raise RuntimeProviderError("この会話のローカル LLM の実行元を確認できません")
        payload = await _fit_to_server(normalize_openai_base(request.base_url), payload)
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=None, trust_env=not request.local_only, follow_redirects=False) as client:
            async with client.stream(
                "POST", normalize_openai_base(request.base_url) + "/chat/completions",
                json=payload,
                headers=_request_headers(request),
            ) as response:
                if response.status_code >= 300:
                    body = await response.aread()
                    if "chat_template_kwargs" in payload and response.status_code in (400, 422) and b"chat_template_kwargs" in body:
                        # LAN のランタイムが思考の引数を知らない。まだ何も流していないので、外して 1 回だけやり直す
                        async for chunk in self._stream_lines(request, {k: v for k, v in payload.items() if k != "chat_template_kwargs"}, cancel_event):
                            yield chunk
                        return
                    if payload.get("tools") and response.status_code in (400, 404, 422, 501):
                        raise ToolsUnsupported(f"LLM HTTPエラー {response.status_code}")
                    raise _http_error(request, response.status_code, body)
                _note_answer(request, response)
                # 道具の呼び出しは断片（index ごとの name / arguments）で流れてくるので、つなげてから返す
                calls: dict[int, dict[str, Any]] = {}
                async for line in response.aiter_lines():
                    if cancel_event.is_set():
                        raise GenerationCancelled("生成をキャンセルしました")
                    if not line.startswith("data:"):
                        if line.startswith(": answered ") and request.answered_by and len(parts := line.split()) == 4:
                            # 待たせた後の答え（ゲートウェイは頭を先に返したので、答えた機械と、代わりに答えた印は注釈で届く）
                            request.answered_by, request.stood_in = (parts[2] if parts[2] != "-" else request.answered_by), (parts[3] if parts[3] != "-" else "")
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        item = json.loads(data)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if isinstance(item, dict) and isinstance(item.get("error"), dict):
                        # 流し始めた後の失敗（別の機械が途中で切れた・外部の上限など）。読み飛ばすと、途中までの文が「完了」になる
                        fields = upstream_error_fields(item)
                        raise RuntimeProviderError(fields.get("message") or "LLM の返事が途中で止まりました", upstream=fields or None)
                    if request.answered_by and not request.answered_model and (said := str(item.get("model") or "")) != "auto" and not said.startswith("/"):
                        request.answered_model = said[:120]      # 名前だけ（ファイルの場所は出さない）
                    usage = item.get("usage")
                    try:
                        delta = item["choices"][0]["delta"]
                    except (KeyError, IndexError, TypeError):
                        delta = {}
                    if isinstance(delta, dict):
                        # 外部のプロバイダ（OpenRouter）は推論を reasoning で流す。
                        reasoning = str(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        content = str(delta.get("content") or "")
                        if reasoning:
                            yield RuntimeChunk("thinking", content=reasoning)
                        if content:
                            yield RuntimeChunk("content", content=content)
                        for part in delta.get("tool_calls") or []:
                            if not isinstance(part, dict):
                                continue
                            entry = calls.setdefault(int(part.get("index") or 0), {"id": "", "name": "", "arguments": ""})
                            entry["id"] = str(part.get("id") or entry["id"])
                            function = part.get("function") or {}
                            entry["name"] += str(function.get("name") or "")
                            arguments = function.get("arguments")
                            entry["arguments"] += arguments if isinstance(arguments, str) else (
                                json.dumps(arguments, ensure_ascii=False) if arguments else "")
                    if isinstance(usage, dict):
                        yield RuntimeChunk("usage", usage=usage)
                if calls:
                    yield RuntimeChunk("tool_call", tool_calls=[
                        {**calls[i], "id": calls[i]["id"] or f"call_{i}"} for i in sorted(calls) if calls[i]["name"]])


class LlamaCppRuntimeProvider(OpenAICompatibleRuntimeProvider):
    kind = "llama.cpp"
    # 2026-11-20 実機（b12388、jinja 既定、Qwen3-4B-Instruct）で、要るときだけ呼び、結果を受けて答えるのを確かめた
    tools_verified = True

    # モデル読み込み（大型GGUFで数十秒〜数分）を待つ上限
    _READY_TIMEOUT_SECONDS = 240
    # KVプールの空き待ちの上限。超えたら待たずに投げる（従来どおりの挙動へ戻る）
    _CAPACITY_TIMEOUT_SECONDS = 120
    # KV枯渇で弾かれたときの再試行回数。空き容量は正確には予測できないため、
    # 予測を厳しくするのではなく、弾かれたら待って投げ直す方針で吸収する。
    _CAPACITY_RETRIES = 3

    async def _prepare(self, request: RuntimeChatRequest) -> None:
        await super()._prepare(request)
        # 停止中のinstanceは生成前に自動起動して
        # /health 200（モデル読み込み完了）まで待つ。
        from app.models_mgmt import large_model_lifecycle, llama, local_llm, model_turn
        from urllib.parse import urlsplit as _split

        target = await asyncio.to_thread(
            local_llm.instance_for_port, _split(normalize_openai_base(request.base_url)).port or 0)
        try:
            if target is not None:
                await large_model_lifecycle.prepare_switch(str(target["alias"]))
            ok = await llama.ensure_ready_by_base_url(
                normalize_openai_base(request.base_url), timeout_seconds=self._READY_TIMEOUT_SECONDS,
            )
        except model_turn.TurnRefused as exc:
            raise RuntimeProviderError(str(exc)) from exc
        finally:
            model_turn.give_back(only_mine=True)
        if not ok:
            raise RuntimeProviderError(vram_gate.why(
                str(target["alias"]) if target is not None else "", "llama.cppの自動起動またはモデル読み込みに失敗しました"))
        # KVプールの空きを待ってから投げる。
        # 共有KV(kv_unified)では総量が尽きると llama.cpp は待たずに 500 を返し、
        # しかも実行中の他リクエストごと巻き込んで失敗させる。先に空くのを待つ。
        from urllib.parse import urlsplit

        await self._wait_for_capacity(request)

    def _capacity_retries(self) -> int:
        return self._CAPACITY_RETRIES

    async def _wait_for_capacity(self, request: RuntimeChatRequest) -> None:
        """KVプールに空きが出るまで待つ。

        共有KV(kv_unified)では総量が尽きると llama.cpp は待たずに 500 を返し、
        実行中の他リクエストごと巻き込んで失敗させる。投げる前に待つ。
        空き容量は正確には予測できない（出力分の予約・プロンプトキャッシュ・断片化が
        効くため）ので、ここでは過度に厳しくせず、弾かれたら再試行する側で吸収する。
        """
        from urllib.parse import urlsplit

        from app.models_mgmt import llama

        port = urlsplit(request.base_url).port
        if not port:
            return
        # 必要量: プロンプト概算（4文字≒1token）+ 出力上限（予約される前提で見る）
        prompt_chars = sum(len(str(m.get("content") or "")) for m in request.messages)
        needed = prompt_chars // 4 + max(0, int(request.max_tokens or 0))
        await llama.await_capacity(port, needed, timeout_seconds=self._CAPACITY_TIMEOUT_SECONDS)


class StrataRuntimeProvider(OpenAICompatibleRuntimeProvider):
    """Managed Strata OpenAI-compatible server with explicit first activation."""

    kind = "strata"
    # 2026-11-20 実機（Qwen3.8 Flash Next、ゲートウェイ経由）で、挨拶・計算では呼ばず、番組表は資料と Web で、
    # 天気は Web で探して答えるのを確かめた。Maya も別に確かめた
    tools_verified = True

    async def _prepare(self, request: RuntimeChatRequest) -> None:
        await super()._prepare(request)
        from app.models_mgmt import strata_gateway
        from urllib.parse import urlsplit

        port = urlsplit(normalize_openai_base(request.base_url)).port
        instance = next(
            (item for item in await asyncio.to_thread(strata_gateway.list_instances) if item["port"] == port),
            None,
        )
        if instance is None or not await strata_gateway.ensure_ready(
            str(instance["alias"]), timeout_seconds=420
        ):
            raise RuntimeProviderError(vram_gate.why(
                str((instance or {}).get("alias") or ""), "Strataモデルが未登録・未起動、または読み込みに失敗しました"))

    def _payload(self, request: RuntimeChatRequest, *, stream: bool) -> dict[str, Any]:
        payload = super()._payload(request, stream=stream)
        # Strata exposes its own model ID on its one-model OpenAI endpoint.
        payload["model"] = "strata"
        return payload


class MayaRuntimeProvider(OpenAICompatibleRuntimeProvider):
    """Managed Maya-S. It never truncates: prompt + max_tokens over its context is a 400.

    llama.cpp quietly accepts an oversized max_tokens, so callers size it for the
    model rather than for this server. Count the prompt with Maya's own template
    first and shrink only the output budget to fit.
    """

    kind = "maya-s"
    # 2026-11-20 実機（DS-XS、ゲートウェイ経由・ストリーム）: 道具の呼び出しは DeepSeek の DSML で書かれ、Maya が
    # OpenAI の tool_calls に直して返す（形式の違いは無い）。挨拶 8 回とも呼ばず、天気 8 回とも Web を探した。
    # 最初の確認で挨拶に資料を探した 1 回は、起動直後の最初の要求だけで再現しなかった
    tools_verified = True

    async def _prepare(self, request: RuntimeChatRequest) -> None:
        await super()._prepare(request)
        from app.models_mgmt import maya_s, vram_gate

        # 要求されたモデル（登録名）を起動する。分からなければ動いているもの、それも無ければ最初に登録したもの
        aliases = [str(item["alias"]) for item in await asyncio.to_thread(maya_s.list_instances)]
        alias = request.model if request.model in aliases else await asyncio.to_thread(maya_s.running_alias)
        if request.managed_chat and alias != request.model:
            raise RuntimeProviderError("Maya のモデル登録が変更されたため、入力を送りません")
        if not await maya_s.ensure_ready(alias):
            raise RuntimeProviderError(vram_gate.why(alias, "Mayaが起動していないか、読み込み中です。Modelsで起動してください"))
        instances = await asyncio.to_thread(maya_s.list_instances)
        port = next((int(item["port"]) for item in instances if item["alias"] == alias), maya_s._PORT)
        instance = next((item for item in instances if item["alias"] == alias), {})
        try:
            flag = maya_s.ablate_for_request(instance, request.ablate)
        except maya_s.MayaError as exc:
            raise RuntimeProviderError(str(exc)) from exc
        if flag is not None:
            request.extra_body = {**(request.extra_body or {}), "ablate": flag}
        await _verify_managed_listener(request, port=port)
        counted = await maya_s.prompt_room(request.messages, port=port)
        if counted is None:
            # Count unavailable: let the server decide, as before.
            return
        prompt, context = counted
        room = context - prompt
        if room < 1:
            raise RuntimeProviderError(
                f"入力が長すぎます（{prompt}トークン）。Mayaのコンテキストは{context}トークンです。"
                "会話を短くするか、Modelsでコンテキストを広げてください")
        request.max_tokens = min(int(request.max_tokens or room), room)


class RadianceRuntimeProvider(OpenAICompatibleRuntimeProvider):
    """Managed Radiance model: started on request (when allowed), then plain OpenAI chat.

    Radiance cuts an oversized max_tokens to what its context leaves rather than
    refusing it, so only the prompt itself has to fit.
    """

    kind = "radiance"
    label = "Radiance"
    # 2026-11-20 実機（Qwen3.8-27B Radiance、ControlDeck のゲートウェイ経由）で、挨拶・お礼・計算では呼ばず、
    # 「さっき調べた番組表で夜 9 時は？」では「神奈川 地上波 番組表 夜 9時」で探して答えるのを確かめた
    tools_verified = True

    async def _prepare(self, request: RuntimeChatRequest) -> None:
        await super()._prepare(request)
        from app.models_mgmt import local_llm
        from urllib.parse import urlsplit

        module = local_llm.module_for(self.kind)
        port = urlsplit(normalize_openai_base(request.base_url)).port
        instance = next(
            (item for item in await asyncio.to_thread(module.list_instances) if item["port"] == port), None)
        if instance is None or not await module.ensure_ready(str(instance["alias"])):
            raise RuntimeProviderError(vram_gate.why(
                str((instance or {}).get("alias") or ""), f"{self.label}モデルが未登録・未起動、または読み込みに失敗しました"))
        await _verify_managed_listener(request, port=port)
        kwargs = {"expected_port": port} if request.managed_chat else {}
        counted = await module.prompt_room(str(instance["alias"]), request.messages, **kwargs)
        if counted is not None and counted[0] >= counted[1]:
            raise RuntimeProviderError(
                f"入力が長すぎます（{counted[0]}トークン）。このモデルのコンテキストは{counted[1]}トークンです。"
                "会話を短くするか、Modelsでコンテキストを広げてください")
        if counted is not None:
            self._fit_output(request, counted)

    def _fit_output(self, request: RuntimeChatRequest, counted: tuple[int, int]) -> None:
        """Radiance cuts an oversized max_tokens itself; nothing to fit."""

    def _payload(self, request: RuntimeChatRequest, *, stream: bool) -> dict[str, Any]:
        payload = super()._payload(request, stream=stream)
        # The server is started with --served-model-name <alias>; any name is served anyway.
        return payload


class SlyRadianceRuntimeProvider(RadianceRuntimeProvider):
    """Managed Sly-Radiance (vLLM): same start-on-request, but vLLM refuses prompt + max_tokens over the
    context (Radiance cuts it), so the output budget is fitted to what the prompt leaves."""

    kind = "sly-radiance"
    label = "Sly-Radiance"
    tools_verified = False   # not yet measured through the gateway (unlike Radiance, 2026-11-20)

    def _fit_output(self, request: RuntimeChatRequest, counted: tuple[int, int]) -> None:
        room = counted[1] - counted[0]
        request.max_tokens = min(int(request.max_tokens or room), room)


class MlxRuntimeProvider(SlyRadianceRuntimeProvider):
    """Managed MLX model (mlx-vlm): also refuses prompt + max_tokens over the context."""

    kind = "mlx"
    label = "MLX"


class SplashRuntimeProvider(SlyRadianceRuntimeProvider):
    """Managed Splash model: also refuses prompt + max_tokens over the context."""

    kind = "splash"
    label = "Splash"


_LLAMA = LlamaCppRuntimeProvider()
_STRATA = StrataRuntimeProvider()
_MAYA = MayaRuntimeProvider()
_RADIANCE = RadianceRuntimeProvider()
_SLY_RADIANCE = SlyRadianceRuntimeProvider()
_MLX = MlxRuntimeProvider()
_SPLASH = SplashRuntimeProvider()
_OPENAI = OpenAICompatibleRuntimeProvider()


def provider_for_base_url(base_url: str) -> LlmRuntimeProvider:
    """管理中endpointを識別し、外部互換endpointは汎用providerへfallbackする。"""
    normalized = normalize_openai_base(base_url)
    try:
        from app.models_mgmt import llama, strata, strata_gateway

        parsed = urlsplit(normalized)
        if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
            # A registered Strata/Maya-S model owns its port. Check these before
            # llama.cpp: an empty llama endpoint left on the same port would
            # otherwise send a stopped Strata request to llama, which never
            # starts it ("All connection attempts failed").
            if strata.installed() and parsed.port in {int(i["port"]) for i in strata_gateway.list_instances()}:
                return _STRATA
            from app.models_mgmt import maya_s

            if parsed.port in {int(i["port"]) for i in maya_s.list_instances()}:
                return _MAYA
            from app.models_mgmt import radiance

            if radiance.installed() and parsed.port in {int(i["port"]) for i in radiance.list_instances()}:
                return _RADIANCE
            from app.models_mgmt import sly_radiance

            if sly_radiance.installed() and parsed.port in {int(i["port"]) for i in sly_radiance.list_instances()}:
                return _SLY_RADIANCE
            from app.models_mgmt import mlx

            if mlx.installed() and parsed.port in {int(i["port"]) for i in mlx.list_instances()}:
                return _MLX
            from app.models_mgmt import splash

            if splash.registered(normalized) is not None and splash.installed():
                return _SPLASH
            if parsed.port in llama.endpoint_ports():
                return _LLAMA
    except Exception:
        pass
    return _OPENAI


def resolve_target(base_url: str, model: str) -> tuple[str, str]:
    """ゲートウェイ宛の接続先を実エンドポイントへ解決する。

    UI・OpenCode・ワークフローはゲートウェイの1アドレスを指すが、ControlDeck内部の
    生成は自分のHTTPへ戻らず実インスタンスを直接叩く。ホップを増やさずに済み、
    thinking解決・キャンセル・KV受け入れ制御など既存のprovider処理もそのまま効く。
    """
    from app.models_mgmt import gateway

    return gateway.resolve_internal_target(base_url, model)


def sending_target(base_url: str, model: str) -> tuple[str, str]:
    """resolve_target と同じ。すぐ後に本当に送る所が使い、「自動」でこの機械に決まった依頼を行き先に数える。"""
    from app.models_mgmt import auto_spread, gateway, usage_placement

    found = resolve_target(base_url, model)
    if gateway.is_gateway_url(base_url) and not gateway.is_gateway_url(found[0]):
        auto_spread.stays(model, usage_placement.current_usage())
    return found


def provider_for_request(request: RuntimeChatRequest) -> LlmRuntimeProvider:
    """requestの接続先を解決したうえでproviderを選ぶ。requestも解決後の値へ揃える。"""
    request.base_url, request.model = sending_target(request.base_url, request.model)
    return provider_for_base_url(request.base_url)


_ALL_PROVIDERS = (_LLAMA, _STRATA, _MAYA, _RADIANCE, _SLY_RADIANCE, _MLX, _SPLASH, _OPENAI)


def tools_of(runtime: str) -> bool:
    """この実行環境のモデルに、会話で道具を渡してよいか（実機で確かめた物だけ）。別の機械へも申告する。"""
    return any(p.kind == runtime and p.tools_verified for p in _ALL_PROVIDERS)


def active_request_count() -> int:
    return sum(provider.active_request_count for provider in _ALL_PROVIDERS)


async def cancel_request(request_id: str) -> bool:
    """provider種別を知らない上位job/APIから生成を明示取消する。"""
    results = await asyncio.gather(*(provider.cancel(request_id) for provider in _ALL_PROVIDERS))
    return any(results)
