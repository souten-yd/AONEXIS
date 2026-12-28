from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote, urlsplit

import httpx
from app.http_tls import shared_ssl_context

from app.addon_runtime import grants as runtime_grants
from app.addons import health, inbox, registry, remote, remote_run, tokens
from app.security import offline
from app.security.permissions import ALL_PERMISSIONS

SCHEMA_LIMIT_BYTES = 64 * 1024
REQUEST_LIMIT_BYTES = 1024 * 1024
RESPONSE_LIMIT_BYTES = 4 * 1024 * 1024
SCHEMA_TIMEOUT_SECONDS = 5.0
# Add-on の生成系は同期で待つ。実測（R9700）では、GPU が空いていれば画像 1 枚が
# 読み込み 12 秒 + 生成 3.5 秒で終わるが、LLM が VRAM を 21〜27 GB 占めていると
# 空きに合わせて置き直すぶん時間が伸び、120 秒では足りずに切れていた。載せ替えや
# 場所空けを挟む場合の幅も見て 10 分を上限とする。
EXECUTION_TIMEOUT_SECONDS = 600.0
WORKFLOW_NODE_PREFIX = "addon.workflow:"
_NODE_PATTERN = re.compile(r"^addon\.workflow:([a-z][a-z0-9-]{0,63}):([a-z][a-z0-9._-]{0,127})$")
_GRANT_ID_PATTERN = re.compile(
    r"^grant:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_schema_cache: dict[tuple[int, str, str], dict[str, Any]] = {}
_agent_tool_map: dict[str, tuple[int, str, str]] = {}
_WORKFLOW_INTERNAL_KEYS = {
    "retry_count", "retry_wait", "node_timeout", "on_error", "output_var",
    "__pause_response", "__workflow_id", "__execution_id", "__node_id",
}


class AddonExecutionError(RuntimeError):
    def __init__(
        self, message: str, *, code: str = "addon_execution_failed", status_code: int = 502,
        job_id: str | None = None, upstream_job_id: str | None = None,
        upstream_status: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.job_id = _job_reference(job_id)
        self.upstream_job_id = _job_reference(upstream_job_id)
        self.upstream_status = (
            upstream_status if self.upstream_job_id and isinstance(upstream_status, str)
            and upstream_status in _UPSTREAM_JOB_STATES else None
        )

    def public_detail(self) -> dict[str, str]:
        detail = {"code": self.code, "message": str(self)}
        for name in ("job_id", "upstream_job_id", "upstream_status"):
            value = getattr(self, name)
            if value is not None:
                detail[name] = value
        return detail


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(verify=shared_ssl_context(), timeout=timeout, follow_redirects=False)


# Add-on が名乗った失敗の理由。呼び出し側が自分で直せるものだけを通す。
#
# 通さなかったとき何が起きたか（実機、2026-09-08）: OpenCode は「拡張機能の実行に
# 失敗しました」しか受け取れず、元画像が消えている（取り込み直せば直る）のと GPU が
# 空かない（待てば直る）のを区別できなかった。同じ呼び出しを 3 時間で 8 回繰り返し、
# 最後は他プロセスの環境変数から token を読み出して API を手で叩き始めた。
#
# 丸ごと通さないのは、Add-on の内部事情（path、内部 ID、例外の文面）を呼び出し側へ
# 流さないためである。形の決まった短い符号だけを通し、本文は通さない。
_UPSTREAM_CODE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_OPAQUE_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_UPSTREAM_JOB_STATES = frozenset({"queued", "running", "succeeded", "failed", "canceled"})


def _job_reference(value: object) -> str | None:
    return value if isinstance(value, str) and _OPAQUE_JOB_ID.fullmatch(value) else None


def _upstream_error(response: httpx.Response) -> "AddonExecutionError":
    """Add-on の応答から、呼び出し側へ返してよい符号を取り出す。

    取り出せなければ従来どおり `upstream_error` にする。読めない応答を理由に
    実行を別扱いしない——分からないことを分かったふりにしない。
    """
    code = ""
    context: dict[str, Any] = {}
    try:
        body = json.loads(response.content[:RESPONSE_LIMIT_BYTES])
    except (json.JSONDecodeError, ValueError):
        body = None
    detail = body.get("detail") if isinstance(body, dict) else None
    for candidate in (detail, body):
        if isinstance(candidate, dict) and isinstance(candidate.get("code"), str):
            code = candidate["code"]
            context = candidate
            break
    if not _UPSTREAM_CODE.fullmatch(code):
        return AddonExecutionError("拡張機能の実行に失敗しました", code="upstream_error")
    return AddonExecutionError(
        f"拡張機能の実行に失敗しました（{code}）", code=code,
        upstream_job_id=context.get("job_id"), upstream_status=context.get("status"),
    )


def workflow_node_type(addon_id: str, contribution_id: str) -> str:
    return f"{WORKFLOW_NODE_PREFIX}{addon_id}:{contribution_id}"


def parse_workflow_node_type(node_type: str) -> tuple[str, str] | None:
    match = _NODE_PATTERN.fullmatch(node_type)
    return match.groups() if match else None


def is_workflow_node_type(node_type: object) -> bool:
    return isinstance(node_type, str) and parse_workflow_node_type(node_type) is not None


def _effective(kind: str, permissions: set[str]) -> list[dict[str, Any]]:
    return registry.effective_for_permissions(permissions).get("contributions", {}).get(kind, [])


def discover(kind: str, permissions: set[str]) -> list[dict[str, Any]]:
    return _effective(kind, permissions)


def _find(kind: str, addon_id: str, contribution_id: str, permissions: set[str]) -> dict[str, Any]:
    item = next((
        value for value in _effective(kind, permissions)
        if value["addon_id"] == addon_id and value["id"] == contribution_id
    ), None)
    if item is None:
        try:
            current = registry.status(addon_id)
        except registry.AddonRegistryError as exc:
            raise AddonExecutionError("拡張機能が登録されていません", code="addon_not_found", status_code=404) from exc
        declared = any(value.get("id") == contribution_id for value in current.get("contributions", {}).get(kind, []))
        if not current.get("enabled"):
            raise AddonExecutionError("拡張機能は無効です", code="addon_disabled", status_code=409)
        if declared:
            # 借りている物は、許可・起こせないなどの理由がそのまま次の手になる
            why = (current.get("health") or {}).get("message") if current.get("machine") else ""
            raise AddonExecutionError(why or "拡張機能の実行contributionは現在利用できません", code="contribution_unavailable", status_code=409)
        raise AddonExecutionError("実行contributionが見つかりません", code="contribution_not_found", status_code=404)
    return item


def find_for_user(kind: str, addon_id: str, contribution_id: str, permissions: set[str]) -> dict[str, Any]:
    return _find(kind, addon_id, contribution_id, permissions)


def find_for_runtime(kind: str, addon_id: str, contribution_id: str) -> dict[str, Any]:
    return _find(kind, addon_id, contribution_id, set(ALL_PERMISSIONS))


def _url(addon_id: str, path: str) -> str:
    current = registry.status(addon_id)
    return health.approved_health_url(current["runtime"]["base_url"], path)


def _headers(
    addon_id: str,
    subject: str,
    *,
    actor_user_id: int | None = None,
    grant_ids: tuple[str, ...] | None = None,
    delegated_by: str | None = None,
    local_only: bool = False,
) -> dict[str, str]:
    token = tokens.issue(
        addon_id,
        subject=subject,
        kind="service",
        actor_user_id=actor_user_id,
        grant_ids=grant_ids,
        delegated_by=delegated_by,
        local_only=local_only,
    )
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Control-Deck-Addon-ID": addon_id,
    }
    if delegated_by is not None:
        headers["X-Control-Deck-Delegated-By"] = delegated_by
    if local_only:
        headers["X-Control-Deck-Local-Only"] = "1"
    return headers


def _decode_json(content: bytes, *, label: str, limit: int) -> dict[str, Any]:
    if len(content) > limit:
        raise AddonExecutionError(f"{label}が{limit // 1024}KiB上限を超えました", code="response_too_large")
    try:
        value = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AddonExecutionError(f"{label}はJSON objectである必要があります", code="invalid_response") from exc
    if not isinstance(value, dict):
        raise AddonExecutionError(f"{label}はJSON objectである必要があります", code="invalid_response")
    return value


async def _fetch_schema(addon_id: str, path: str, subject: str) -> dict[str, Any]:
    try:
        async with _client(SCHEMA_TIMEOUT_SECONDS) as client:
            response = await client.get(_url(addon_id, path), headers=_headers(addon_id, subject))
    except (httpx.HTTPError, registry.AddonRegistryError) as exc:
        raise AddonExecutionError("拡張機能のschemaを取得できません", code="schema_unavailable") from exc
    if response.status_code != 200:
        raise AddonExecutionError("拡張機能のschema取得に失敗しました", code="schema_unavailable")
    return _decode_json(response.content, label="schema response", limit=SCHEMA_LIMIT_BYTES)


async def schema(addon_id: str, path: str, *, subject: str = "discovery") -> dict[str, Any]:
    key = (registry.revision(), addon_id, path)
    cached = _schema_cache.get(key)
    if cached is not None:
        return cached
    if await asyncio.to_thread(registry.machine_of, addon_id):
        # 借りている Add-on は、借りるときに読んでおいた物（貸す側が寝ていても、道具の一覧と入力の形が出せる）
        value = await asyncio.to_thread(registry.borrowed_schema, addon_id, path)
        if value is None:
            raise AddonExecutionError("拡張機能のschemaを取得できません", code="schema_unavailable")
    else:
        value = await _fetch_schema(addon_id, path, subject)
    from jsonschema import Draft202012Validator, SchemaError

    try:
        Draft202012Validator.check_schema(value)
    except SchemaError as exc:
        raise AddonExecutionError("拡張機能のJSON Schemaが不正です", code="invalid_schema") from exc
    if value.get("type") != "object":
        raise AddonExecutionError("拡張機能のschema rootはobjectにしてください", code="invalid_schema")
    for stale in [cache_key for cache_key in _schema_cache if cache_key[0] != key[0]]:
        _schema_cache.pop(stale, None)
    _schema_cache[key] = value
    return value


def validate(schema_value: dict[str, Any], value: Any, *, label: str) -> None:
    from jsonschema import Draft202012Validator, ValidationError

    try:
        Draft202012Validator(schema_value).validate(value)
    except ValidationError as exc:
        path = ".".join(str(item) for item in exc.absolute_path)
        location = f" ({path})" if path else ""
        raise AddonExecutionError(
            f"{label}がcontribution schemaに一致しません{location}",
            code="schema_validation_failed",
            status_code=422,
        ) from exc


async def invoke(
    kind: str,
    addon_id: str,
    contribution_id: str,
    payload: dict[str, Any],
    *,
    subject: str,
    actor_user_id: int | None = None,
    grant_ids: tuple[str, ...] | None = None,
    permissions: set[str] | None = None,
    timeout: float = EXECUTION_TIMEOUT_SECONDS,
    delegated_by: str | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    contribution = (
        find_for_runtime(kind, addon_id, contribution_id)
        if permissions is None else find_for_user(kind, addon_id, contribution_id, permissions)
    )
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > REQUEST_LIMIT_BYTES:
        raise AddonExecutionError("拡張機能へのinputが1MiB上限を超えました", code="request_too_large", status_code=413)
    started = time.monotonic()
    result = "success"
    status_code = 0
    try:
        machine = await asyncio.to_thread(registry.machine_of, addon_id)
        if machine:
            output = await remote_run.invoke(
                machine, kind, addon_id, contribution_id, payload, _delegated_grant_ids(payload),
                subject=subject, actor_user_id=actor_user_id, grant_ids=grant_ids, local_only=local_only,
            )
            if len(json.dumps(output, ensure_ascii=False).encode()) > RESPONSE_LIMIT_BYTES:
                raise AddonExecutionError("execution responseが上限を超えました", code="response_too_large")
            # 動いている間に無効にされたら、できていても返さない（様子は途中で寝ることもあるので見ない）
            if not (await asyncio.to_thread(registry.status, addon_id))["enabled"]:
                raise AddonExecutionError("拡張機能は無効です", code="addon_disabled", status_code=409)
            return output
        async with _client(max(1.0, min(timeout, EXECUTION_TIMEOUT_SECONDS))) as client:
            response = await client.post(
                _url(addon_id, contribution["endpoint"]),
                headers=_headers(
                    addon_id,
                    subject,
                    actor_user_id=actor_user_id,
                    grant_ids=grant_ids,
                    delegated_by=delegated_by,
                    local_only=local_only,
                ),
                content=encoded,
            )
        status_code = response.status_code
        if response.is_redirect:
            result = "redirect_rejected"
            raise AddonExecutionError("拡張機能のredirectは許可されていません", code="redirect_rejected")
        if response.status_code >= 400:
            result = "upstream_error"
            raise _upstream_error(response)
        output = _decode_json(response.content, label="execution response", limit=RESPONSE_LIMIT_BYTES)
        # Disable/unavailable races fail closed even if the upstream already returned.
        if permissions is None:
            find_for_runtime(kind, addon_id, contribution_id)
        else:
            find_for_user(kind, addon_id, contribution_id, permissions)
        return output
    except asyncio.CancelledError:
        result = "canceled"
        raise
    except remote.RemoteError as exc:
        result = "canceled" if exc.code == "canceled" else "upstream_error"
        raise AddonExecutionError(str(exc), code=exc.code, status_code=exc.status, upstream_job_id=exc.upstream_job_id,
                                  upstream_status=exc.data.get("status")) from exc
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        result = "upstream_unavailable"
        raise AddonExecutionError("拡張機能serviceへ接続できません", code="upstream_unavailable") from exc
    except registry.AddonRegistryError as exc:
        result = "upstream_unavailable"
        raise AddonExecutionError("拡張機能serviceへ接続できません", code="upstream_unavailable") from exc
    except AddonExecutionError:
        if result == "success":
            result = "rejected"
        raise
    finally:
        try:
            registry.record_activity(
                addon_id,
                f"addon.{kind.rstrip('s')}.{'delegated' if delegated_by else 'invoke'}",
                result,
                {
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "status_code": status_code,
                    "field_count": len(payload),
                    "byte_count": len(encoded),
                },
            )
        except registry.AddonRegistryError:
            pass


_ASSET_ID_PATTERN = re.compile(r"^(asset[_:][A-Za-z0-9._:-]{1,128})$")
# Add-on が作った asset の読み出し口（{id} を 1 つ含む）。Host が取り出せる相手と口の一覧。
ASSET_CONTENT_PATHS = {
    "sonic-forge": "/addon/v1/assets/{id}/content",
    "media-forge": "/api/v1/assets/{id}/content",
}


async def _borrowed_asset(addon_id: str, asset_id: str, *, subject: str, actor_user_id: int | None) -> Path | None:
    """ほかの機械で作った物の、この機械での場所。この機械の Add-on の物なら None。"""
    machine = await asyncio.to_thread(registry.machine_of, addon_id)
    if not machine:
        return None if asset_id.startswith("asset:") else await asyncio.to_thread(remote_run.kept, addon_id, asset_id, actor_user_id)
    try:
        return await remote_run.asset(machine, addon_id, asset_id, subject=subject, actor_user_id=actor_user_id)
    except remote.RemoteError as exc:
        raise AddonExecutionError(str(exc), code=exc.code, status_code=exc.status) from exc
    except inbox.InboxError as exc:
        raise AddonExecutionError(str(exc), code=exc.code, status_code=exc.status_code) from exc


def _read_asset(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError as exc:
        raise AddonExecutionError("asset を取り出せません", code="asset_unavailable", status_code=502) from exc
    if len(data) > limit:
        raise AddonExecutionError("asset が大きすぎます", code="asset_too_large", status_code=502)
    return data


@asynccontextmanager
async def _asset_stream(addon_id: str, path_template: str, asset_id: str, *, subject: str,
                        actor_user_id: int | None) -> AsyncIterator[httpx.Response]:
    """Add-on 自身の読み出し口を開く。宛先は登録済みの runtime の origin だけ（_url が approved_health_url を通す）。"""
    if not _ASSET_ID_PATTERN.fullmatch(asset_id) or "{id}" not in path_template:
        raise AddonExecutionError("asset の指定が不正です", code="invalid_asset", status_code=422)
    try:
        async with _client(60.0) as client:
            async with client.stream(
                "GET", _url(addon_id, path_template.replace("{id}", asset_id)),
                headers=_headers(addon_id, subject, actor_user_id=actor_user_id),
            ) as response:
                if response.status_code != 200:
                    raise AddonExecutionError("asset を取り出せません", code="asset_unavailable",
                                              status_code=502)
                yield response
    except (httpx.HTTPError, registry.AddonRegistryError) as exc:
        raise AddonExecutionError("拡張機能serviceへ接続できません", code="upstream_unavailable") from exc


async def fetch_asset(addon_id: str, path_template: str, asset_id: str, *, subject: str,
                      actor_user_id: int | None = None, limit: int = 64 * 1024 * 1024) -> bytes:
    """Add-on が作った asset の中身を受け取る（Project Lab「声と立ち絵」が rounds へ保存するための 1 本道）。

    path_template は `/addon/v1/assets/{id}/content` のように `{id}` を 1 つ含む、Add-on 自身の読み出し口。
    大きさは limit で打ち切る。ほかの機械から受け取った物は、この機械の写しを読む（貸す側が寝ていても、借りるのをやめた後でも開ける）。
    """
    if not _ASSET_ID_PATTERN.fullmatch(asset_id) or "{id}" not in path_template:
        raise AddonExecutionError("asset の指定が不正です", code="invalid_asset", status_code=422)
    kept = await _borrowed_asset(addon_id, asset_id, subject=subject, actor_user_id=actor_user_id)
    if kept is not None:
        return await asyncio.to_thread(_read_asset, kept, limit)
    chunks: list[bytes] = []
    total = 0
    async with _asset_stream(addon_id, path_template, asset_id, subject=subject, actor_user_id=actor_user_id) as response:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > limit:
                raise AddonExecutionError("asset が大きすぎます", code="asset_too_large", status_code=502)
            chunks.append(chunk)
    return b"".join(chunks)


async def save_asset(addon_id: str, path_template: str, asset_id: str, target: Path, *, subject: str,
                     actor_user_id: int | None = None, limit: int) -> dict[str, Any]:
    """asset の中身を target（まだ無い場所）へ流して写す。メモリに溜めない。大きさ・SHA-256・種類・Add-on が付けた名前を返す。"""
    digest = hashlib.sha256()
    total = 0

    def write(stream: BinaryIO, chunk: bytes) -> None:
        digest.update(chunk)
        stream.write(chunk)

    async with _asset_stream(addon_id, path_template, asset_id, subject=subject, actor_user_id=actor_user_id) as response:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise AddonExecutionError("asset が大きすぎます", code="asset_too_large", status_code=413)
                    await asyncio.to_thread(write, stream, chunk)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return {"size": total, "sha256": digest.hexdigest(),
                "content_type": response.headers.get("content-type", ""),
                "disposition": response.headers.get("content-disposition", "")}


async def workflow_schemas(addon_id: str, contribution_id: str, *, permissions: set[str] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    contribution = (
        find_for_runtime("workflow_executors", addon_id, contribution_id)
        if permissions is None else find_for_user("workflow_executors", addon_id, contribution_id, permissions)
    )
    return await asyncio.gather(
        schema(addon_id, contribution["input_schema_path"]),
        schema(addon_id, contribution["output_schema_path"]),
    )


async def agent_schema(addon_id: str, contribution_id: str, *, permissions: set[str] | None = None) -> dict[str, Any]:
    contribution = (
        find_for_runtime("agent_tools", addon_id, contribution_id)
        if permissions is None else find_for_user("agent_tools", addon_id, contribution_id, permissions)
    )
    return await schema(addon_id, contribution["schema_path"])


# 制約付きデコード（llama.cpp の JSON schema → GBNF 変換）は minLength/maxLength を
# 「文字ルールを何回繰り返すか」へ展開する。maxLength: 100000 のフィールドが一つ
# あるだけで「ルール数 × 繰り返し数」が上限を超え、文法の生成に失敗する。すると
# そのtoolを含む全リクエストが 400 になり、Add-on toolを1つ有効にしただけで
# OpenCode がローカルモデルを一切使えなくなる（実際に起きた）。
#
# 長さ上限は入力検証のための制約であって、モデルへ伝えなければならないものではない。
# 実際の上限は create_agent_tool_job の validate() が引き続き強制するので、
# モデルへ渡す複製からだけ落とす。
_DECODER_HOSTILE_KEYS = frozenset({"minLength", "maxLength"})


def model_facing_schema(value: Any) -> Any:
    """Add-onのJSON schemaを、制約付きデコーダが展開できる形へ写した複製を返す。

    Add-onはサードパーティなので、文法にできる形で書かれている保証がない。
    モデルへ出す直前にControlDeck側で落とす。
    """
    if isinstance(value, dict):
        return {
            key: model_facing_schema(item)
            for key, item in value.items()
            if key not in _DECODER_HOSTILE_KEYS
        }
    if isinstance(value, list):
        return [model_facing_schema(item) for item in value]
    return value


def agent_tool_name(addon_id: str, contribution_id: str) -> str:
    stem = re.sub(r"[^a-zA-Z0-9_]", "_", f"addon_{addon_id}_{contribution_id}")[:52]
    suffix = hashlib.sha256(f"{addon_id}:{contribution_id}".encode()).hexdigest()[:8]
    return f"{stem}_{suffix}"


async def agent_tool_definitions(permissions: set[str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    revision = registry.revision()
    for contribution in await asyncio.to_thread(discover, "agent_tools", permissions):
        try:
            parameters = await agent_schema(
                contribution["addon_id"], contribution["id"], permissions=permissions,
            )
        except AddonExecutionError:
            continue
        name = agent_tool_name(contribution["addon_id"], contribution["id"])
        _agent_tool_map[name] = (revision, contribution["addon_id"], contribution["id"])
        label = contribution["label"]
        if isinstance(label, dict):
            label = label.get("ja") or label.get("en") or contribution["id"]
        result.append({
            "type": "function",
            "function": {
                "name": name,
                "description": f"{contribution['addon_id']} Add-on: {label}"[:240],
                "parameters": model_facing_schema(parameters),
            },
        })
    for name, value in list(_agent_tool_map.items()):
        if value[0] != revision:
            _agent_tool_map.pop(name, None)
    return result


def _mcp_tool_name(contribution: dict[str, Any], duplicate_ids: set[str]) -> str:
    contribution_id = str(contribution["id"])
    return (
        f"{contribution['addon_id']}.{contribution_id}"
        if contribution_id in duplicate_ids
        else contribution_id
    )


# 一覧に契約を載せない道具に置く、当たり障りのない入力 schema。
#
# MCP の inputSchema は省けないので、何でも受ける形を置く。実際の検証は
# create_agent_tool_job の validate() が本物の契約で行うので、境界は緩まない。
# 緩むのは「モデルが正しい形を当てられるか」だけで、そのために契約を取りに
# 来させる。
_WITHHELD_INPUT_SCHEMA = {"type": "object", "additionalProperties": True}

# 契約を一覧から外す境目（文字数）。0 なら従来どおり全部載せる。
#
# 道具定義の費用の 94% は説明ではなく schema である（実測: 道具 22 個で
# 22,837 トークン、うち説明は 6%）。しかも大きいものに偏っていて、3D の
# scene.create と scene.edit の二つだけで schema 全体の 54% を占める。
# 3D を触らない会話でもこれを毎ターン払っている。
#
# 小さい契約まで外すと往復が増えるだけなので、大きいものだけを外す。
DEFAULT_CONTRACT_THRESHOLD = 4000


def _contract_notice(name: str) -> str:
    # 道具の名前は client 側で書き換えられる（OpenCode は MCP server の名前を
    # 前に付け、記号を _ にする: controldeck_addons_media_scene_create）。
    # ここで名指しした名前がそのまま見えるとは限らないので、末尾で言う。
    return (
        "引数の契約はこの一覧に載せていない。名前が control_deck.tool_contract で"
        f'終わる道具に {{"name": "{name}"}} を渡して契約を読んでから呼ぶこと'
        "（この道具の名前をそのまま渡してもよい）。"
    )


async def agent_mcp_tools(
    permissions: set[str], *, contract_threshold: int = 0,
) -> list[dict[str, Any]]:
    contributions = await asyncio.to_thread(discover, "agent_tools", permissions)
    counts: dict[str, int] = {}
    for contribution in contributions:
        contribution_id = str(contribution["id"])
        counts[contribution_id] = counts.get(contribution_id, 0) + 1
    duplicate_ids = {key for key, count in counts.items() if count > 1}
    result: list[dict[str, Any]] = []
    for contribution in contributions:
        try:
            input_schema = await agent_schema(
                contribution["addon_id"], contribution["id"], permissions=permissions,
            )
        except AddonExecutionError:
            continue
        label = contribution["label"]
        if isinstance(label, dict):
            label = label.get("ja") or label.get("en") or contribution["id"]
        name = _mcp_tool_name(contribution, duplicate_ids)
        published = model_facing_schema(input_schema)
        description = _agent_tool_description(
            str(contribution["addon_id"]), str(label), input_schema
        )
        published = _without_hoisted_description(published)
        if contract_threshold > 0 and _schema_size(published) > contract_threshold:
            published = dict(_WITHHELD_INPUT_SCHEMA)
            description = f"{_contract_notice(name)}\n\n{description}"
        result.append({
            "name": name,
            "description": description,
            "inputSchema": published,
            "_meta": {"addon": str(contribution["addon_id"]), "machine": await asyncio.to_thread(registry.machine_of, str(contribution["addon_id"]))},
        })
    return result


def _without_hoisted_description(published: Any) -> Any:
    """道具の説明へ持ち上げた本文を、schema の側から落とす。

    _agent_tool_description は契約の top-level description を道具の説明に載せる。
    schema にも残しておくと、同じ本文が一つの道具定義に二度載る（実測: 道具 24 個で
    2,608 トークンぶんの重複）。

    落とすのは top-level だけである。引数ごとの説明（properties の側）は
    持ち上げていないので、そのまま残す。
    """
    if not isinstance(published, dict):
        return published
    detail = published.get("description")
    if not isinstance(detail, str) or not detail.strip():
        return published
    return {key: value for key, value in published.items() if key != "description"}


def _schema_size(published: Any) -> int:
    return len(json.dumps(published, ensure_ascii=False))


def _normalized_tool_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _match_tool_name(requested: str, candidates: list[str]) -> str | None:
    """client が書き換えた名前でも、元の道具に辿り着けるようにする。

    OpenCode は MCP server の名前を前に付け、記号を _ にする——モデルの一覧には
    controldeck_addons_media_scene_create と出る。契約を取りに来るときにモデルが
    渡すのは、たいていその見えている名前である。前置きを剥がして照合する。

    紛れたときは長い方を採る。scene_create が media_scene_create の後ろに
    重なるので、短い方を先に拾うと別の道具の契約を返してしまう。
    """
    normalized = _normalized_tool_name(requested)
    best: str | None = None
    for candidate in candidates:
        target = _normalized_tool_name(candidate)
        if normalized == target or normalized.endswith(f"_{target}"):
            if best is None or len(target) > len(_normalized_tool_name(best)):
                best = candidate
    return best


async def agent_contract(name: str, permissions: set[str]) -> dict[str, Any] | None:
    """一覧から外した契約を、名前を指定して取りに来るための入口。

    渡すのは一覧に載せるはずだったものと同じ複製である（model_facing_schema を
    通した後）。取れるのは、その利用者が元から呼べる道具の契約だけに限られる。
    """
    target = await agent_mcp_target(name, permissions)
    if target is None:
        contributions = await asyncio.to_thread(discover, "agent_tools", permissions)
        counts: dict[str, int] = {}
        for contribution in contributions:
            contribution_id = str(contribution["id"])
            counts[contribution_id] = counts.get(contribution_id, 0) + 1
        duplicate_ids = {key for key, count in counts.items() if count > 1}
        listed = [_mcp_tool_name(item, duplicate_ids) for item in contributions]
        matched = _match_tool_name(name, listed)
        if matched is None:
            return None
        target = await agent_mcp_target(matched, permissions)
        if target is None:
            return None
    addon_id, contribution_id = target
    schema_value = await agent_schema(addon_id, contribution_id, permissions=permissions)
    return model_facing_schema(schema_value)


# 道具の説明に使える長さ。label は画面に出す名前で 80 字までと決まっており、
# そこに使い方は書けない。使い方は Add-on が契約（入力 schema）の側に書いている。
AGENT_TOOL_DESCRIPTION_LIMIT = 1200


def _agent_tool_description(addon_id: str, label: str, input_schema: Any) -> str:
    """道具の一覧に出す説明を作る。

    label だけを出していた。label は画面に出す名前なので、一覧を見て道具を選ぶ
    側には「何をするものか」しか伝わらず、順番や前提が伝わらない（SonicForge で
    は、先に声を作らないと台詞ごとに別人の声になることが一覧から見えなかった）。

    使い方は Add-on が入力 schema の説明に書いている。そこまで読む使い方なら
    元から正しく使えていたが、一覧で選ぶ使い方には届いていなかった。届ける。
    """
    head = f"{addon_id} Add-on: {label}"
    detail = input_schema.get("description") if isinstance(input_schema, dict) else None
    if not isinstance(detail, str) or not detail.strip():
        return head[:AGENT_TOOL_DESCRIPTION_LIMIT]
    return f"{head}\n\n{detail.strip()}"[:AGENT_TOOL_DESCRIPTION_LIMIT]


async def agent_mcp_target(name: str, permissions: set[str]) -> tuple[str, str] | None:
    contributions = await asyncio.to_thread(discover, "agent_tools", permissions)
    counts: dict[str, int] = {}
    for contribution in contributions:
        contribution_id = str(contribution["id"])
        counts[contribution_id] = counts.get(contribution_id, 0) + 1
    duplicate_ids = {key for key, count in counts.items() if count > 1}
    for contribution in contributions:
        if _mcp_tool_name(contribution, duplicate_ids) != name:
            continue
        try:
            await agent_schema(
                contribution["addon_id"], contribution["id"], permissions=permissions,
            )
        except AddonExecutionError:
            return None
        return contribution["addon_id"], contribution["id"]
    return None


def _agent_target(name: str) -> tuple[str, str] | None:
    value = _agent_tool_map.get(name)
    if value is None or value[0] != registry.revision():
        return None
    return value[1], value[2]


def execution_owner(execution_id: object) -> int | None:
    try:
        parsed = int(execution_id)
    except (TypeError, ValueError):
        return None
    from app.database import SessionLocal
    from app.models import Workflow, WorkflowExecution

    with SessionLocal() as db:
        execution = db.get(WorkflowExecution, parsed)
        workflow = db.get(Workflow, execution.workflow_id) if execution else None
        return workflow.created_by if workflow else None


def execution_permissions(execution_id: object) -> set[str]:
    owner = execution_owner(execution_id)
    if owner is None:
        return set()
    from app.database import SessionLocal
    from app.models import User
    from app.security.deps import user_permissions

    with SessionLocal() as db:
        user = db.get(User, owner)
        return user_permissions(user) if user and user.is_active else set()


# Add-on ツールの実行を、利用者が見て分かる一語にする。
#
# job の kind（`addon.agent_tool.media-forge.media.generate`）だけでは、画像を
# 作っているのか動画なのか分からない。種別は引数の中にあるので、job を作る時に
# 拾ってしまう。拾えなければ add-on 側が付けた label へ落とし、それも無ければ
# 従来どおり `{addon}: {tool}` にする。
#
# 表示は英語で統一する。add-on の label もツール名も英語なので、そこだけ日本語に
# すると画面の中で言葉が混ざる。
_AGENT_TOOL_ACTIVITY: dict[str, str] = {
    # MediaForge: 引数の operation
    "image.generate": "Generating image",
    "image.edit": "Editing image",
    "video.generate": "Generating video",
    "video.edit": "Editing video",
    "media.inspect": "Inspecting media",
    "asset.pack": "Packing assets",
    # SonicForge: 引数の task
    "music.generate": "Generating music",
    "speech.tts.synthesize": "Generating speech",
    "audio.sfx.generate": "Generating sound effect",
    "audio.ambience.generate": "Generating ambience",
    "speech.asr.transcribe": "Transcribing audio",
}
# 引数を持たない、または種別が引数に出ないツールは contribution_id で決める。
_AGENT_TOOL_FALLBACK: dict[str, str] = {
    "media.scene.create": "Generating 3D scene",
    "media.scene.edit": "Editing 3D scene",
    "media.scene.material": "Applying 3D material",
    "media.scene.export": "Exporting 3D asset",
    "media.scene.snapshot": "Inspecting 3D scene",
    "media.capabilities": "Checking media capabilities",
    "media.pack": "Placing media asset",
    "media.job.status": "Checking media job",
    "media.job.cancel": "Canceling media job",
    "sonic.transcribe": "Transcribing audio",
    "sonic.pipeline": "Running audio pipeline",
    "sonic.inspect": "Inspecting audio",
    "sonic.pack": "Placing audio asset",
    "sonic.capabilities": "Checking audio capabilities",
}


def agent_tool_activity(contribution_id: str, arguments: dict[str, Any]) -> str | None:
    """実行中に出す一語。分からなければ None を返す。"""
    for key in ("operation", "task"):
        value = arguments.get(key)
        if isinstance(value, str) and value in _AGENT_TOOL_ACTIVITY:
            return _AGENT_TOOL_ACTIVITY[value]
    return _AGENT_TOOL_FALLBACK.get(contribution_id)


async def create_agent_tool_job(
    addon_id: str,
    contribution_id: str,
    arguments: dict[str, Any],
    *,
    owner_user_id: int | None,
    permissions: set[str] | None,
) -> Any:
    from app.jobs import service as jobs

    tool_schema = await agent_schema(addon_id, contribution_id, permissions=permissions)
    _reject_unscoped_host_paths(arguments)
    validate(tool_schema, arguments, label="agent tool input")
    grant_ids = tuple(_delegated_grant_ids(arguments))
    confidential = offline.in_confidential_scope()      # 順番を待ってから動く Job は、呼んだ所の印（鍵の会話）を引き継げない

    activity = agent_tool_activity(contribution_id, arguments)
    generating = bool(activity and activity.split()[0] in ("Generating", "Editing"))

    def announce(done: bool) -> None:
        # 画像・音楽・3D などの生成・編集の終わりを、起動した人へ知らせる（調べる・状態を見るだけの道具は知らせない）
        if generating and owner_user_id:
            from app.alerts.events import notify_event

            notify_event("media_done", title="生成が完了しました" if done else "生成に失敗しました", body=str(activity),
                         url="/assistant", tag=f"media-{contribution_id}", user_ids=[owner_user_id])

    async def runner(job) -> dict[str, Any]:
        job.log("Add-on agent toolを実行しています")
        try:
            with offline.confidential_scope(confidential):
                output = await invoke(
                    "agent_tools", addon_id, contribution_id,
                    {"input": arguments, "correlation": {"job_id": job.id}},
                    subject=f"job:{job.id}", actor_user_id=owner_user_id,
                    grant_ids=grant_ids, permissions=permissions,
                )
        except AddonExecutionError as exc:
            exc.job_id = job.id
            # The existing Job service persists this result while keeping failed
            # status. It is diagnostic context, never a successful output asset.
            job.result = {"error": exc.public_detail()}
            announce(False)
            raise
        announce(True)
        return {
            "job_id": job.id,
            "asset_id": f"job-result:{job.id}",
            "output": output,
        }

    return jobs.create(
        f"addon.agent_tool.{addon_id}.{contribution_id}",
        activity or f"{addon_id}: {contribution_id}",
        runner,
        owner_user_id=owner_user_id,
    )


async def wait_agent_tool_job(job: Any, *, timeout: float = EXECUTION_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Add-on の agent tool が終わるまで待つ。打ち切るのは「進んでいない」ときだけ。

    以前はここが受付からの総時間で、600 秒で必ず切っていた。1 コールで 1 件しか
    作らない tool ならそれで足りたが、Media Forge の batch のように「N 件を続けて
    作る」tool は、正常に進んでいても総時間で切られる。切られた側の job は走り
    続けるので、呼び出し側からは「失敗したのに物はできている」状態になる。

    進捗があるたびに待ち直す形にすると、時計が測るのは「無音が続いた長さ」に
    なる。止まった tool は従来どおり止まり、進んでいる tool は何件でも続けられる。
    Add-on は phase と progress を job へ送っており（addon_runtime/jobs.py）、
    その更新がそのまま job.changed になる。
    """
    from app.jobs import service as jobs

    idle = max(1.0, min(timeout, EXECUTION_TIMEOUT_SECONDS))
    try:
        while job.status in {"queued", "running"}:
            job.changed.clear()
            if job.status in {"queued", "running"}:
                # 待ち直すたびに時計が戻る。進捗が来る限り待ち続ける。
                await asyncio.wait_for(job.changed.wait(), timeout=idle)
    except TimeoutError as exc:
        await jobs.cancel_and_wait(job.id)
        raise AddonExecutionError(
            "Add-on agent tool Jobがtimeoutしました", code="agent_tool_timeout", status_code=504,
            job_id=job.id,
        ) from exc
    except asyncio.CancelledError:
        await jobs.cancel_and_wait(job.id)
        raise
    if job.task is not None and job.task is not asyncio.current_task():
        await asyncio.gather(job.task, return_exceptions=True)
    if job.status != "succeeded" or not isinstance(job.result, dict):
        detail = job.result.get("error") if isinstance(job.result, dict) else None
        detail = detail if isinstance(detail, dict) else {}
        code = detail.get("code", job.error)
        if not isinstance(code, str) or not _UPSTREAM_CODE.fullmatch(code):
            code = "agent_tool_failed"
        # 貸す側が寝ている・使用中などは、理由の文がそのまま次の手になる
        said = str(detail.get("message") or "") if code.startswith("lend") else ""
        raise AddonExecutionError(
            said or "Add-on agent tool Jobが失敗しました", code=code, status_code=502,
            job_id=job.id, upstream_job_id=detail.get("upstream_job_id"),
            upstream_status=detail.get("upstream_status"),
        )
    return job.result


def _reject_unscoped_host_paths(value: Any) -> None:
    """Keep raw host paths out of arguments crossing the Add-on boundary."""
    if isinstance(value, dict):
        for nested in value.values():
            _reject_unscoped_host_paths(nested)
        return
    if isinstance(value, list):
        for nested in value:
            _reject_unscoped_host_paths(nested)
        return
    if isinstance(value, str) and (value.startswith(("/", "~/")) or re.match(r"^[A-Za-z]:[\\\\/]", value)):
        raise AddonExecutionError(
            "agent toolにはhost pathではなくasset/grant IDを指定してください",
            code="unscoped_host_path", status_code=422,
        )


def _delegated_grant_ids(value: Any) -> list[str]:
    """Collect only opaque grants explicitly present in validated tool input."""
    found: list[str] = []

    def visit(current: Any) -> None:
        if isinstance(current, dict):
            for nested in current.values():
                visit(nested)
        elif isinstance(current, list):
            for nested in current:
                visit(nested)
        elif isinstance(current, str) and _GRANT_ID_PATTERN.fullmatch(current) and current not in found:
            found.append(current)

    visit(value)
    if len(found) > 8:
        raise AddonExecutionError(
            "agent toolへ委譲できるgrantは8件までです",
            code="too_many_grants", status_code=422,
        )
    return found


async def invoke_agent_tool_name(name: str, arguments: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    target = _agent_target(name)
    if target is None:
        return None
    execution_id = context.get("__execution_id")
    permissions = execution_permissions(execution_id)
    if not permissions:
        raise AddonExecutionError("agent toolの実行userを解決できません", code="agent_owner_unavailable", status_code=403)
    job = await create_agent_tool_job(
        *target, arguments,
        owner_user_id=execution_owner(execution_id), permissions=permissions,
    )
    return await wait_agent_tool_job(job)


def validate_context_reference(
    context_type: str,
    resource_id: str,
    *,
    addon_id: str,
    owner_user_id: int,
) -> tuple[str, str | None]:
    if context_type == "file" and resource_id.startswith("/"):
        try:
            grant = runtime_grants.create(addon_id, owner_user_id, resource_id, "read")
        except (runtime_grants.GrantError, PermissionError, FileNotFoundError, OSError) as exc:
            raise AddonExecutionError(str(exc), code="context_not_found", status_code=404) from exc
        return grant["grant_id"], grant["grant_id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", resource_id):
        raise AddonExecutionError("context resource_idはopaque IDで指定してください", code="invalid_context", status_code=422)
    if context_type == "project":
        from app.project_lab.service import ProjectLabError, resolve_project

        try:
            resolve_project(resource_id)
        except ProjectLabError as exc:
            raise AddonExecutionError(str(exc), code="context_not_found", status_code=404) from exc
        return resource_id, None
    from app.database import SessionLocal
    from app.models import Job, Workflow

    if context_type == "file":
        # File context accepts only an already opaque host asset/grant identifier, never a path.
        if not resource_id.startswith(("asset:", "grant:")):
            raise AddonExecutionError("file contextにはhostのasset/grant IDが必要です", code="invalid_context", status_code=422)
        return resource_id, resource_id if resource_id.startswith("grant:") else None
    with SessionLocal() as db:
        if context_type == "workflow":
            try:
                row = db.get(Workflow, int(resource_id))
            except ValueError:
                row = None
            if row is None:
                raise AddonExecutionError("workflowが見つかりません", code="context_not_found", status_code=404)
        elif context_type == "job":
            row = db.get(Job, resource_id)
            if row is None or row.owner_user_id not in {None, owner_user_id}:
                raise AddonExecutionError("jobが見つかりません", code="context_not_found", status_code=404)
        else:
            raise AddonExecutionError("context typeが不正です", code="invalid_context", status_code=422)
    return resource_id, None


def validate_context_result(addon_id: str, value: dict[str, Any]) -> dict[str, Any]:
    action = value.get("action")
    if action is None:
        return value
    if action != "open_route":
        raise AddonExecutionError(
            "Context Action応答のactionが不正です",
            code="invalid_context_response",
            status_code=502,
        )
    route = value.get("route")
    if not isinstance(route, str) or len(route) > 2048 or any(ord(character) < 32 for character in route):
        raise AddonExecutionError(
            "Context Action応答のrouteが不正です",
            code="invalid_context_response",
            status_code=502,
        )
    parsed = urlsplit(route)
    try:
        decoded_path = unquote(parsed.path, errors="strict")
    except UnicodeDecodeError as exc:
        raise AddonExecutionError(
            "Context Action応答のrouteが不正です",
            code="invalid_context_response",
            status_code=502,
        ) from exc
    prefix = f"/x/{addon_id}"
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or "\\" in decoded_path
        or any(ord(character) < 32 for character in decoded_path)
        or any(segment in {".", ".."} for segment in decoded_path.split("/"))
        or (decoded_path != prefix and not decoded_path.startswith(f"{prefix}/"))
    ):
        raise AddonExecutionError(
            "Context Actionは自身のAdd-on routeだけを開けます",
            code="invalid_context_response",
            status_code=502,
        )
    return value


def _validated_own_route(addon_id: str, route: object, *, message: str, code: str) -> str:
    """Add-on が返した route が自分自身の route であることを確認する。"""
    if not isinstance(route, str) or len(route) > 2048 or any(ord(character) < 32 for character in route):
        raise AddonExecutionError(message, code=code, status_code=502)
    parsed = urlsplit(route)
    try:
        decoded_path = unquote(parsed.path, errors="strict")
    except UnicodeDecodeError as exc:
        raise AddonExecutionError(message, code=code, status_code=502) from exc
    prefix = f"/x/{addon_id}"
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or "\\" in decoded_path
        or any(ord(character) < 32 for character in decoded_path)
        or any(segment in {".", ".."} for segment in decoded_path.split("/"))
        or (decoded_path != prefix and not decoded_path.startswith(f"{prefix}/"))
    ):
        raise AddonExecutionError(message, code=code, status_code=502)
    return route


async def invoke_command(
    addon_id: str,
    contribution_id: str,
    *,
    kind: str,
    input_value: dict[str, Any],
    owner_user_id: int,
    permissions: set[str],
) -> dict[str, Any]:
    """commands / quick_actions を宣言どおり実行する。

    宣言だけして呼ばないと、利用者には「押しても何も起きない項目」に見える。
    応答が自分自身の route を返した場合だけ、host はそこへ遷移する。
    """
    if kind not in {"commands", "quick_actions"}:
        raise AddonExecutionError("未対応のcontribution種別です", code="invalid_contribution_kind", status_code=422)
    result = await invoke(
        kind, addon_id, contribution_id,
        {"input": input_value, "correlation": {"kind": kind, "contribution_id": contribution_id}},
        subject=f"command:{owner_user_id}",
        actor_user_id=owner_user_id,
        permissions=permissions,
    )
    route = result.get("route")
    if route is None and result.get("action") is None:
        return {"route": None, "result": result}
    if result.get("action") is not None and result.get("action") != "open_route":
        raise AddonExecutionError(
            "command応答のactionが不正です", code="invalid_command_response", status_code=502
        )
    return {
        "route": _validated_own_route(
            addon_id, route,
            message="commandは自身のAdd-on routeだけを開けます",
            code="invalid_command_response",
        ),
        "result": result,
    }

async def invoke_context_action(
    addon_id: str,
    contribution_id: str,
    *,
    context_type: str,
    resource_id: str,
    input_value: dict[str, Any],
    owner_user_id: int,
    permissions: set[str],
) -> dict[str, Any]:
    contribution = find_for_user("context_actions", addon_id, contribution_id, permissions)
    if context_type not in contribution["contexts"]:
        raise AddonExecutionError("このactionは指定contextを受け付けません", code="invalid_context", status_code=422)
    scoped_resource_id, grant_id = validate_context_reference(
        context_type,
        resource_id,
        addon_id=addon_id,
        owner_user_id=owner_user_id,
    )
    result = await invoke(
        "context_actions", addon_id, contribution_id,
        {
            "input": input_value,
            "context": {"type": context_type, "resource_id": scoped_resource_id, "grant_id": grant_id},
        },
        subject=f"context:{owner_user_id}",
        actor_user_id=owner_user_id,
        grant_ids=(grant_id,) if grant_id is not None else (),
        permissions=permissions,
    )
    return validate_context_result(addon_id, result)


def cached_workflow_input_schema(node_type: str) -> dict[str, Any] | None:
    parsed = parse_workflow_node_type(node_type)
    if parsed is None:
        return None
    addon_id, contribution_id = parsed
    try:
        contribution = find_for_runtime("workflow_executors", addon_id, contribution_id)
    except AddonExecutionError:
        return None
    return _schema_cache.get((registry.revision(), addon_id, contribution["input_schema_path"]))


def _json_type(value: Any) -> str:
    if isinstance(value, list):
        value = next((item for item in value if item != "null"), "string")
    return value if value in {"string", "number", "integer", "boolean", "object", "array"} else "string"


def _output_types(schema_value: dict[str, Any]) -> dict[str, str]:
    properties = schema_value.get("properties")
    if not isinstance(properties, dict):
        return {}
    return {
        str(key): _json_type(value.get("type") if isinstance(value, dict) else None)
        for key, value in properties.items()
    }


async def workflow_catalog(permissions: set[str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for contribution in await asyncio.to_thread(discover, "workflow_executors", permissions):
        try:
            input_schema, output_schema = await workflow_schemas(
                contribution["addon_id"], contribution["id"], permissions=permissions,
            )
        except AddonExecutionError:
            continue
        properties = input_schema.get("properties") if isinstance(input_schema.get("properties"), dict) else {}
        required = set(input_schema.get("required") or [])
        label = contribution["label"]
        if isinstance(label, dict):
            label = label.get("ja") or label.get("en") or next(iter(label.values()), contribution["id"])
        config_schema = {
            str(key): {
                "type": _json_type(value.get("type") if isinstance(value, dict) else None),
                "required": key in required,
                "reason": str(value.get("description") or "Add-onが宣言した入力です")[:300]
                if isinstance(value, dict) else "Add-onが宣言した入力です",
                **({"default": value["default"]} if isinstance(value, dict) and "default" in value else {}),
            }
            for key, value in properties.items()
        }
        initial_config = {
            key: value["default"] for key, value in properties.items()
            if isinstance(value, dict) and "default" in value
        }
        result.append({
            "type": workflow_node_type(contribution["addon_id"], contribution["id"]),
            "version": 1,
            "metadata_version": 3,
            "description": f"{contribution['addon_id']} Add-onのremote executor「{label}」を実行します。",
            "side_effect": "external",
            "capabilities": ["addon.remote", "network"],
            "config_schema": config_schema,
            "initial_config": initial_config,
            "input_schema": input_schema,
            "output_schema": _output_types(output_schema),
            "ui_hints": {
                "help": "入力と出力はAdd-onのJSON Schemaでhostが検証します。無効化後も保存済みnodeは削除されません。",
                "quick_start": "必須入力を設定し、安全プレビューでschemaを確認してから実行してください。",
                "variable_picker": True,
                "show_recommended_defaults": True,
                "primary_input": next(iter(properties), None),
                "primary_output": next(iter(_output_types(output_schema)), None),
                "examples": [],
            },
            "security": {"allowed_in_generated_app": False, "requires_secret_reference": False},
            "supports": {"retry": True, "cancel": True, "progress": False, "dry_run": True},
            "addon": {
                "id": contribution["addon_id"], "contribution_id": contribution["id"], "label": label,
            },
        })
    return result


def _render_input(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        from app.workflows.nodes import render_template

        rendered = render_template(value, context)
        stripped = rendered.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                pass
        return rendered
    if isinstance(value, list):
        return [_render_input(item, context) for item in value]
    if isinstance(value, dict):
        return {str(key): _render_input(item, context) for key, item in value.items()}
    return value


async def execute_workflow_node(node_type: str, config: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_workflow_node_type(node_type)
    if parsed is None:
        raise AddonExecutionError("remote workflow node typeが不正です", code="invalid_node_type", status_code=422)
    addon_id, contribution_id = parsed
    input_schema, output_schema = await workflow_schemas(addon_id, contribution_id)
    payload = {
        key: _render_input(value, context) for key, value in config.items()
        if key not in _WORKFLOW_INTERNAL_KEYS
    }
    validate(input_schema, payload, label="workflow input")
    execution_id = config.get("__execution_id")
    actor_user_id = execution_owner(execution_id)
    if actor_user_id is None:
        raise AddonExecutionError(
            "workflow execution ownerを解決できません",
            code="workflow_owner_unavailable",
            status_code=403,
        )
    output = await invoke(
        "workflow_executors", addon_id, contribution_id,
        {
            "input": payload,
            "correlation": {
                "execution_id": str(execution_id) if execution_id is not None else None,
                "node_id": str(config.get("__node_id") or "") or None,
            },
        },
        subject=f"workflow:{execution_id if execution_id is not None else 'preview'}",
        actor_user_id=actor_user_id,
    )
    validate(output_schema, output, label="workflow output")
    return output


def workflow_executor(node_type: str) -> Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]] | None:
    if not is_workflow_node_type(node_type):
        return None

    async def execute(config: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        try:
            return await execute_workflow_node(node_type, config, context)
        except AddonExecutionError as exc:
            from app.workflows.nodes import NodeError

            raise NodeError(
                str(exc), code=exc.code.upper(),
                retryable=exc.code in {"upstream_unavailable", "upstream_error", "contribution_unavailable"},
            ) from exc

    return execute


def dry_run_workflow_node(node_type: str, config: dict[str, Any]) -> dict[str, Any]:
    parsed = parse_workflow_node_type(node_type)
    if parsed is None:
        raise AddonExecutionError("remote workflow node typeが不正です", code="invalid_node_type", status_code=422)
    addon_id, contribution_id = parsed
    # Discovery populates the schema cache. Dry-run itself never performs external I/O.
    input_schema = cached_workflow_input_schema(node_type)
    errors: list[str] = []
    if input_schema is None:
        errors.append("schema cacheがありません。node catalogを再取得してください")
    else:
        try:
            validate(
                input_schema,
                {key: value for key, value in config.items() if key not in _WORKFLOW_INTERNAL_KEYS},
                label="workflow input",
            )
        except AddonExecutionError as exc:
            errors.append(str(exc))
    return {
        "ok": not errors,
        "dry_run": True,
        "type": node_type,
        "status": "SIMULATED" if not errors else "BLOCKED",
        "description": f"{addon_id}/{contribution_id} remote executor",
        "side_effect": "external",
        "capabilities": ["addon.remote", "network"],
        "config": config,
        "would_output": {},
        "errors": errors,
        "notice": "schema検証だけを行い、Add-on executorは呼び出していません。",
    }


def reset_for_tests() -> None:
    _schema_cache.clear()
    _agent_tool_map.clear()
    _delegation_calls.clear()


DELEGATION_RATE_PER_MINUTE = 30
_delegation_calls: dict[str, list[float]] = {}


def delegation_rate_ok(caller_id: str, *, now: float | None = None) -> bool:
    """呼ぶ側の Add-on ごと・分あたりの呼び出し上限。数えるのは認証と Job の確認を通った試行すべて。"""
    current = time.monotonic() if now is None else now
    recent = [t for t in _delegation_calls.get(caller_id, ()) if current - t < 60.0]
    allowed = len(recent) < DELEGATION_RATE_PER_MINUTE
    if allowed:
        recent.append(current)
    _delegation_calls[caller_id] = recent
    return allowed


async def invoke_delegated(
    caller_id: str,
    target_addon: str,
    kind: str,
    contribution_id: str,
    input_value: dict[str, Any],
    *,
    owner_user_id: int,
    permissions: set[str],
    job_id: str,
    local_only: bool,
    grant_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    """別の Add-on の機能を、Job の持ち主の利用者の権限で呼ぶ（委譲）。

    呼ぶ前に宣言・許可は route 側が確かめてある。ここは利用者の権限（find_for_user）・schema・
    呼んだ後の再確認（invoke が行う）を担う。委譲された実行からさらに委譲はできない
    （相手へ渡す資格に delegated_by が付き、route が断る）。"""
    if kind not in {"commands", "quick_actions", "agent_tools", "workflow_executors"}:
        raise AddonExecutionError("委譲できない種類です", code="invalid_contribution_kind", status_code=422)
    find_for_user(kind, target_addon, contribution_id, permissions)
    if kind == "agent_tools":
        _reject_unscoped_host_paths(input_value)
        validate(await agent_schema(target_addon, contribution_id, permissions=permissions), input_value,
                 label="delegated agent tool input")
    output_schema: dict[str, Any] | None = None
    if kind == "workflow_executors":
        input_schema, output_schema = await workflow_schemas(target_addon, contribution_id, permissions=permissions)
        validate(input_schema, input_value, label="delegated workflow input")
    output = await invoke(
        kind, target_addon, contribution_id,
        {"input": input_value, "correlation": {
            "kind": kind, "contribution_id": contribution_id,
            "delegated_by": caller_id, "job_id": job_id, "local_only": local_only,
        }},
        subject=f"delegated:{caller_id}:{job_id}",
        actor_user_id=owner_user_id,
        grant_ids=grant_ids,
        permissions=permissions,
        delegated_by=caller_id,
        local_only=local_only,
    )
    if output_schema is not None:
        validate(output_schema, output, label="delegated workflow output")
    return output
