"""ワークフローノードの実行関数。

各ノードは config と context（先行ノードの出力）を受け取り、出力 dict を返す。
任意シェル実行ノードは提供しない（安全モード、要求仕様 §20.6）。
"""
from __future__ import annotations

import asyncio
import copy
import csv
import contextvars
import heapq
import io
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from urllib.parse import urlsplit

from app.security.offline import ExternalResearchBlocked
from app.web_collector import egress

TEMPLATE_RE = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
_progress_reporter: contextvars.ContextVar[Any] = contextvars.ContextVar("workflow_node_progress", default=None)


def _egress_client(timeout: float) -> httpx.AsyncClient:
    """http.request・webhook ノードの外への通信の入口（egress の 1 か所。ダウンロードは同じ方針で web_collector/save）。
    宛先は利用者・LLM が書ける URL なので、内部のアドレス（ループバック・プライベート・リンクローカル・メタデータ）は
    拒否する。LAN の機器を呼ぶ正当な使い方は、管理者が設定 egress.lan_allowed_hosts に書いた宛先だけ許す（ノードの設定では広げられない）。"""
    return egress.guarded_client(timeout=timeout, policy=egress.configured_lan_policy())


def report_progress(message: str, current: int = 0, total: int = 0) -> None:
    reporter = _progress_reporter.get()
    if reporter is not None:
        reporter(message, current, total)


def render_template(text: str, context: dict[str, Any]) -> str:
    """{{nodeId.field.subfield}} を先行ノード出力で置換する。

    {{vars.名前}} / {{vars.名前.フィールド}} で名前付き変数（ノード設定の
    「出力変数名」で保存された出力）も参照できる。
    """

    def repl(m: re.Match) -> str:
        parts = m.group(1).split(".")
        if parts[0] == "vars":
            if len(parts) < 2:
                return ""
            value: Any = (context.get("__vars__") or {}).get(parts[1])
            rest = parts[2:]
        elif parts[0] == "secrets":
            # {{secrets.名前}}: 暗号化ストアの値（engine が実行開始時に復号注入）
            if len(parts) < 2:
                return ""
            value = (context.get("__secrets__") or {}).get(parts[1], "")
            rest = parts[2:]
        else:
            value = context.get(parts[0], {}).get("output", {})
            rest = parts[1:]
        for part in rest:
            if isinstance(value, dict):
                value = value.get(part)
            elif isinstance(value, list):
                try:
                    value = value[int(part)]
                except (ValueError, IndexError):
                    return ""
            else:
                return ""
        if value is None:
            return ""
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    return TEMPLATE_RE.sub(repl, text)


class NodeError(RuntimeError):
    def __init__(
        self, message: str, *, code: str = "NODE_ERROR", retryable: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details or {}


def _require_app(config: dict) -> int:
    app_id = config.get("app_id")
    if not isinstance(app_id, int):
        raise NodeError("アプリが選択されていません")
    return app_id


async def _app_control(action: str, config: dict) -> dict:
    from app.applications import service as apps
    from app.applications import systemd as sd
    from app.database import SessionLocal
    from app.models import ManagedApplication

    app_id = _require_app(config)

    def run() -> dict:
        db = SessionLocal()
        try:
            app = db.get(ManagedApplication, app_id)
            if app is None:
                raise NodeError(f"アプリ id={app_id} が見つかりません")
            if action == "status":
                rt = apps.runtime_info(app)
                return {"app": app.name, "status": rt.status, "pid": rt.pid, "uptime_seconds": rt.uptime_seconds}
            if action == "start" and app.application_type != "systemd_service":
                apps.sync_unit(app)
                sd.reset_failed(app.systemd_unit_name)
            fn = {"start": sd.start, "stop": sd.stop, "restart": sd.restart}[action]
            ok, err = fn(app.systemd_unit_name)
            if not ok:
                raise NodeError(f"{action} 失敗: {err}")
            rt = apps.runtime_info(app)
            return {"app": app.name, "ok": True, "status": rt.status}
        finally:
            db.close()

    return await asyncio.to_thread(run)


async def node_app_start(config: dict, ctx: dict) -> dict:
    return await _app_control("start", config)


async def node_app_stop(config: dict, ctx: dict) -> dict:
    return await _app_control("stop", config)


async def node_app_restart(config: dict, ctx: dict) -> dict:
    return await _app_control("restart", config)


async def node_app_status(config: dict, ctx: dict) -> dict:
    return await _app_control("status", config)


async def node_http_request(config: dict, ctx: dict) -> dict:
    url = render_template(str(config.get("url", "")), ctx)
    if not url.startswith(("http://", "https://")):
        raise NodeError(f"不正な URL: {url}")
    method = str(config.get("method", "GET")).upper()
    if method not in ("GET", "POST", "PUT", "DELETE", "HEAD"):
        raise NodeError(f"不正なメソッド: {method}")
    timeout = min(float(config.get("timeout", 30)), 300)
    body = config.get("body")
    if isinstance(body, str) and body.strip():
        body = render_template(body, ctx)
    content = body if isinstance(body, str) else None
    # 出口は egress の 1 か所（内部アドレスの拒否・各段のリダイレクトの検査・秘密の会話の停止）。LAN は管理者の設定だけが許す
    try:
        async with _egress_client(timeout) as client:
            current = url
            for _hop in range(egress.MAX_REDIRECTS + 1):
                r = await client.request(method, current, content=content)
                nxt = egress.redirect_target(current, r)
                if nxt is None:
                    break
                if urlsplit(nxt).scheme not in ("http", "https"):
                    raise NodeError("http(s) 以外へのリダイレクトは辿りません")
                if r.status_code in (301, 302, 303) and method not in ("GET", "HEAD"):
                    method, content = "GET", None   # httpx の既定と同じ（本文を捨てて GET へ）
                current = nxt
            else:
                raise NodeError("リダイレクトが多すぎます")
    except (egress.EgressRejected, ExternalResearchBlocked) as exc:
        raise NodeError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise NodeError(f"HTTP リクエストに失敗しました: {type(exc).__name__}") from exc
    expect = config.get("expect_status")
    ok = (r.status_code == int(expect)) if expect else r.status_code < 400
    output = {"status_code": r.status_code, "ok": ok, "body": r.text[:4096]}
    if expect and not ok:
        raise NodeError(f"期待ステータス {expect} に対し {r.status_code}")
    return output


OPS = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": lambda a, b: _num(a) > _num(b),
    "gte": lambda a, b: _num(a) >= _num(b),
    "lt": lambda a, b: _num(a) < _num(b),
    "lte": lambda a, b: _num(a) <= _num(b),
    "contains": lambda a, b: str(b) in str(a),
}


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        raise NodeError(f"数値比較できません: {v!r}")


async def node_condition(config: dict, ctx: dict) -> dict:
    left = render_template(str(config.get("left", "")), ctx)
    right = render_template(str(config.get("right", "")), ctx)
    op = str(config.get("op", "eq"))
    if op not in OPS:
        raise NodeError(f"不正な演算子: {op}")
    result = OPS[op](left, right)
    return {"result": bool(result), "left": left, "right": right}


async def node_wait(config: dict, ctx: dict) -> dict:
    try:
        seconds = max(0.0, min(float(render_template(str(config.get("seconds", 1)), ctx)), 3600.0))
    except (TypeError, ValueError) as exc:
        raise NodeError("待機秒数は数値で指定してください", code="WAIT_SECONDS_INVALID", retryable=False) from exc
    await asyncio.sleep(seconds)
    return {"waited_seconds": seconds}


async def node_control_delay(config: dict, ctx: dict) -> dict:
    """Durable delay completion. Waiting itself is persisted and resumed by the engine."""
    seconds = max(0.1, min(float(render_template(str(config.get("seconds", 1)), ctx)), 7 * 86400))
    response = config.get("__pause_response") if isinstance(config.get("__pause_response"), dict) else {}
    if response:
        return {
            "waited_seconds": seconds,
            "scheduled_for": str(response.get("scheduled_for") or ""),
            "resumed_at": str(response.get("resumed_at") or ""),
            "durable": True,
        }
    # Node単体テストなどexecution checkpointを持たない経路も同じexecutorを使う。
    await asyncio.sleep(seconds)
    return {"waited_seconds": seconds, "scheduled_for": "", "resumed_at": "", "durable": False}


async def node_human_approval(config: dict, ctx: dict) -> dict:
    """承認後にだけ実行される明示的なhuman gate。待機自体はengineが管理する。"""
    from app.workflows.redaction import collect_sensitive_values, redact

    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(value) for value in (ctx.get("__secrets__") or {}).values() if value)
    return {
        "approved": True,
        "response": config.get("__pause_response") if isinstance(config.get("__pause_response"), dict) else {},
        "message": redact(
            render_template(str(config.get("message") or "承認されました"), ctx),
            sensitive_values=sensitive,
        ),
        "approver": str(config.get("approver") or ""),
    }


async def node_human_form(config: dict, ctx: dict) -> dict:
    """Schema検証済みのdurable form responseを後続へ渡す。"""
    from app.workflows.redaction import collect_sensitive_values, redact

    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(value) for value in (ctx.get("__secrets__") or {}).values() if value)
    return {
        "submitted": True,
        "response": config.get("__pause_response") if isinstance(config.get("__pause_response"), dict) else {},
        "message": redact(
            render_template(str(config.get("message") or "入力を受け付けました"), ctx),
            sensitive_values=sensitive,
        ),
        "assignee": str(config.get("approver") or ""),
    }


async def node_control_merge(config: dict, ctx: dict) -> dict:
    """engineが確定した直接上流だけを、到着順を保って型付きで合流する。"""
    mode = str(config.get("mode") or "wait_all")
    if mode not in {"wait_all", "first_success", "first_complete", "quorum", "collect"}:
        raise NodeError(f"不正な合流方式: {mode}")
    source_ids = [str(value) for value in config.get("__merge_source_ids", [])]
    items = []
    for node_id in source_ids:
        entry = ctx.get(node_id)
        if not isinstance(entry, dict):
            continue
        items.append({
            "node_id": node_id,
            "status": str(entry.get("status") or "UNKNOWN"),
            "output": entry.get("output"),
        })
    successful = [item for item in items if item["status"] == "SUCCEEDED"]
    if mode == "first_success" and not successful:
        raise NodeError("成功した入力がありません")
    if mode == "quorum":
        quorum = max(1, min(int(config.get("quorum") or 1), 100))
        if len(successful) < quorum:
            raise NodeError(f"成功入力がquorumに未達です: {len(successful)}/{quorum}")
        items = successful[:quorum]
    elif mode == "first_success":
        items = successful[:1]
    elif mode == "first_complete":
        items = items[:1]
    return {
        "mode": mode,
        "items": items,
        "values": [item["output"] for item in items],
        "count": len(items),
        "succeeded": sum(item["status"] == "SUCCEEDED" for item in items),
        "value": items[0]["output"] if len(items) == 1 else [item["output"] for item in items],
    }


async def node_webhook(config: dict, ctx: dict) -> dict:
    url = str(config.get("url", ""))
    if not url.startswith(("http://", "https://")):
        raise NodeError(f"不正な URL: {url}")
    message = render_template(str(config.get("message", "")), ctx)
    fmt = config.get("format", "generic")
    payload = {
        "generic": {"message": message},
        "discord": {"content": message},
        "slack": {"text": message},
    }.get(fmt, {"message": message})
    try:
        async with _egress_client(30) as client:   # リダイレクトは辿らない（元から）。内部アドレス・秘密の会話は egress が止める
            r = await client.post(url, json=payload)
    except (egress.EgressRejected, ExternalResearchBlocked) as exc:
        raise NodeError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise NodeError(f"webhook の送信に失敗しました: {type(exc).__name__}") from exc
    return {"status_code": r.status_code, "ok": r.status_code < 400}


async def node_file_exists(config: dict, ctx: dict) -> dict:
    from app.files.service import FileAccessError, resolve

    path = render_template(str(config.get("path", "")), ctx)
    try:
        p = resolve(path)
        return {"exists": True, "is_dir": p.is_dir(), "size": p.stat().st_size}
    except FileNotFoundError:
        return {"exists": False}
    except FileAccessError as e:
        raise NodeError(str(e))


async def node_trigger(config: dict, ctx: dict) -> dict:
    # チャットフロー等の入力を出力へ展開（{{trigger.message}} で参照可能）
    inp = ctx.get("__input__") or {}
    out = {"ok": True, "message": str(inp.get("message", ""))}
    for k, v in inp.items():
        if k != "message":
            out[k] = v
    return out


async def node_signal_display(config: dict, ctx: dict) -> dict:
    """信号表示ノード。入力値を記録し、チャットウィンドウへ表示するために出力へ格納する。"""
    signal = str(config.get("signal", "output"))
    value = render_template(str(config.get("value", "")), ctx)
    return {"signal": signal, "value": value, "display": True}


async def node_output_render(config: dict, ctx: dict) -> dict:
    """型付き最終出力。API/手動/schedule/chatで同じcontractを返す。"""
    name = str(config.get("name") or config.get("signal") or "output").strip() or "output"
    renderer = str(config.get("renderer") or "auto").strip().lower()
    raw = render_template(str(config.get("value", "")), ctx)
    value: Any = raw
    if renderer in {"json", "json_tree", "json_raw", "table", "key_value", "image_gallery", "citation_list"}:
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
    return {
        "display": True, "output_contract": True, "signal": name, "name": name,
        "type": renderer, "renderer": renderer, "value": value,
        "title": render_template(str(config.get("title", "")), ctx),
        "description": render_template(str(config.get("description", "")), ctx),
        "downloadable": bool(config.get("downloadable", False)),
        "copyable": bool(config.get("copyable", True)),
        "collapsible": bool(config.get("collapsible", False)),
        "sensitive": bool(config.get("sensitive", False)),
        "filename": render_template(str(config.get("filename", "")), ctx),
        "mime_type": str(config.get("mime_type", "")),
    }


async def node_flow_return(config: dict, ctx: dict) -> dict:
    """Leaf-only explicit workflow result using the shared typed output contract."""
    return {
        **await node_output_render(config, ctx),
        "terminal": True,
    }


async def node_flow_error(config: dict, ctx: dict) -> dict:
    """Raise a deliberate typed failure which can use the normal error route."""
    message = render_template(str(config.get("message") or "ワークフローが明示的に停止されました"), ctx)
    code = re.sub(r"[^A-Z0-9_]", "_", str(config.get("code") or "FLOW_ERROR").upper())[:64]
    raw_details = render_template(str(config.get("details") or ""), ctx)
    details: dict[str, Any] = {}
    if raw_details:
        try:
            parsed = json.loads(raw_details)
            details = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            details = {"value": raw_details}
    raise NodeError(message[:1000], code=code or "FLOW_ERROR", retryable=False, details=details)


async def node_flow_note(config: dict, ctx: dict) -> dict:
    """Executable no-side-effect annotation, useful in history and node inspection."""
    level = str(config.get("level") or "info")
    if level not in {"info", "warning"}:
        raise NodeError("Note levelはinfoまたはwarningを指定してください", code="NOTE_LEVEL_INVALID", retryable=False)
    return {"note": render_template(str(config.get("text") or ""), ctx), "level": level}


async def node_test_assert(config: dict, ctx: dict) -> dict:
    """Deterministic assertion for regression flows; never retries a failed assertion."""
    actual = render_template(str(config.get("actual") or ""), ctx)
    expected = render_template(str(config.get("expected") or ""), ctx)
    operator = str(config.get("operator") or "eq")
    if operator not in OPS:
        raise NodeError(f"不正なassert演算子: {operator}", code="ASSERT_OPERATOR_INVALID", retryable=False)
    try:
        passed = bool(OPS[operator](actual, expected))
    except NodeError as exc:
        raise NodeError(str(exc), code="ASSERT_TYPE_ERROR", retryable=False) from exc
    if not passed:
        message = render_template(str(config.get("message") or "期待値と一致しません"), ctx)
        raise NodeError(
            message[:1000], code="ASSERTION_FAILED", retryable=False,
            details={"operator": operator, "actual": actual, "expected": expected},
        )
    return {"passed": True, "operator": operator, "actual": actual, "expected": expected}


# ---- 変数・文字列・Markdown ----


async def node_set_variable(config: dict, ctx: dict) -> dict:
    value = render_template(str(config.get("value", "")), ctx)
    return {"value": value, "name": config.get("name", "value")}


async def node_string_op(config: dict, ctx: dict) -> dict:
    text = render_template(str(config.get("text", "")), ctx)
    op = config.get("op", "upper")
    if op == "upper":
        result = text.upper()
    elif op == "lower":
        result = text.lower()
    elif op == "trim":
        result = text.strip()
    elif op == "replace":
        result = text.replace(str(config.get("find", "")), render_template(str(config.get("replace", "")), ctx))
    elif op == "regex_extract":
        m = re.search(str(config.get("pattern", "")), text)
        result = (m.group(config.get("group", 0)) if m else "") if m else ""
    elif op == "split":
        return {"result": text.split(str(config.get("sep", "\n"))), "text": text}
    elif op == "length":
        return {"result": len(text), "text": text}
    elif op == "template":
        result = text  # すでにテンプレート展開済み
    elif op == "json_extract":
        try:
            data = json.loads(text)
            for key in str(config.get("path", "")).split("."):
                if key:
                    data = data[key] if isinstance(data, dict) else data[int(key)]
            result = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        except (json.JSONDecodeError, KeyError, IndexError, ValueError) as e:
            raise NodeError(f"JSON 抽出失敗: {e}")
    else:
        raise NodeError(f"不明な文字列操作: {op}")
    return {"result": result, "text": text}


async def node_markdown(config: dict, ctx: dict) -> dict:
    import markdown as md

    text = render_template(str(config.get("text", "")), ctx)
    html = md.markdown(text, extensions=["fenced_code", "tables"])
    return {"html": html, "markdown": text}


MAX_TRANSFORM_BYTES = 2 * 1024 * 1024


def _json_value(raw: Any, ctx: dict, *, label: str = "JSON") -> Any:
    if isinstance(raw, (dict, list)):
        def render_structured(item: Any) -> Any:
            if isinstance(item, dict):
                return {str(key): render_structured(value) for key, value in item.items()}
            if isinstance(item, list):
                return [render_structured(value) for value in item]
            # 固定JSON文字列の"1"を数値へ変えず、templateで参照した値だけ型復元する。
            if isinstance(item, str) and TEMPLATE_RE.search(item):
                return _template_literal(item, ctx)
            return copy.deepcopy(item)

        value = render_structured(raw)
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise NodeError(f"{label}が不正です: JSON互換の有限値を指定してください") from exc
        if len(encoded) > MAX_TRANSFORM_BYTES:
            raise NodeError(f"{label}が2MiB上限を超えました")
        return value
    if isinstance(raw, (int, float, bool)) or raw is None:
        return copy.deepcopy(raw)
    text = render_template(str(raw or ""), ctx)
    if len(text.encode("utf-8")) > MAX_TRANSFORM_BYTES:
        raise NodeError(f"{label}が2MiB上限を超えました")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise NodeError(f"{label}が不正です: {exc}") from exc


def _path_parts(raw: Any) -> list[str]:
    parts = [part for part in str(raw or "").split(".") if part]
    if not parts:
        raise NodeError("pathを指定してください")
    return parts


async def node_data_transform(config: dict, ctx: dict) -> dict:
    report_progress("データを変換中", 0, 1)
    operation = str(config.get("operation") or "json_parse")
    raw_input = config.get("input", "")
    if operation == "json_parse":
        value = _json_value(raw_input, ctx)
        return {"value": value, "valid": True}
    if operation in {"json_get", "json_set", "schema_validate", "json_to_csv"}:
        value = _json_value(raw_input, ctx)
    if operation == "json_get":
        result = value
        try:
            for part in _path_parts(config.get("path")):
                result = result[int(part)] if isinstance(result, list) else result[part]
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise NodeError(f"JSON pathが見つかりません: {exc}") from exc
        return {"value": result, "valid": True}
    if operation == "json_set":
        result = copy.deepcopy(value)
        parts = _path_parts(config.get("path"))
        target = result
        try:
            for part in parts[:-1]:
                target = target[int(part)] if isinstance(target, list) else target[part]
            new_value_raw = render_template(str(config.get("value", "null")), ctx)
            if len(new_value_raw.encode("utf-8")) > MAX_TRANSFORM_BYTES:
                raise NodeError("設定値が2MiB上限を超えました")
            try:
                new_value = json.loads(new_value_raw)
            except json.JSONDecodeError:
                new_value = new_value_raw
            if isinstance(target, list):
                target[int(parts[-1])] = new_value
            elif isinstance(target, dict):
                target[parts[-1]] = new_value
            else:
                raise TypeError("更新対象がobject/arrayではありません")
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise NodeError(f"JSON更新失敗: {exc}") from exc
        return {"value": result, "valid": True}
    if operation == "schema_validate":
        from jsonschema import Draft202012Validator, SchemaError

        schema = _json_value(config.get("schema", ""), ctx, label="JSON Schema")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise NodeError(f"JSON Schemaが不正です: {exc.message}") from exc
        errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda item: list(item.path))
        messages = [f"{'/'.join(str(x) for x in error.path) or '$'}: {error.message}"[:500] for error in errors[:50]]
        return {"value": value, "valid": not errors, "errors": messages}
    if operation == "csv_to_json":
        text = render_template(str(raw_input or ""), ctx)
        if len(text.encode("utf-8")) > MAX_TRANSFORM_BYTES:
            raise NodeError("CSVが2MiB上限を超えました")
        try:
            rows = list(csv.DictReader(io.StringIO(text), delimiter=str(config.get("delimiter") or ",")[:1]))
        except csv.Error as exc:
            raise NodeError(f"CSV解析失敗: {exc}") from exc
        if len(rows) > 10_000:
            raise NodeError("CSV行数が10000件上限を超えました")
        return {"value": rows, "rows": rows, "count": len(rows), "valid": True}
    if operation == "json_to_csv":
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            raise NodeError("json_to_csvのinputはobject配列にしてください")
        if len(value) > 10_000:
            raise NodeError("JSON行数が10000件上限を超えました")
        fields = list(dict.fromkeys(str(key) for row in value for key in row))
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore",
                                delimiter=str(config.get("delimiter") or ",")[:1])
        writer.writeheader()
        writer.writerows(value)
        text = output.getvalue()
        if len(text.encode("utf-8")) > MAX_TRANSFORM_BYTES:
            raise NodeError("CSV出力が2MiB上限を超えました")
        return {"value": text, "csv": text, "count": len(value), "valid": True}
    raise NodeError(f"未対応のデータ変換です: {operation}")


def _data_path(value: Any, raw_path: Any) -> Any:
    """object/arrayからdot pathを安全に取得する。空pathは値全体を返す。"""
    path = str(raw_path or "").strip()
    if not path:
        return value
    current = value
    try:
        for part in path.split("."):
            current = current[int(part)] if isinstance(current, list) else current[part]
    except (KeyError, IndexError, ValueError, TypeError):
        return None
    return current


def _template_literal(raw: Any, ctx: dict[str, Any]) -> Any:
    if not isinstance(raw, str):
        return copy.deepcopy(raw)
    rendered = render_template(raw, ctx)
    try:
        return json.loads(rendered)
    except json.JSONDecodeError:
        return rendered


async def node_data_template(config: dict, ctx: dict) -> dict:
    """コード実行なしの確定的なMustache/Jinja風テンプレート整形。"""
    template = str(config.get("template") or "")
    if len(template.encode("utf-8")) > MAX_TRANSFORM_BYTES:
        raise NodeError("テンプレートが2MiB上限を超えました")
    raw_data = config.get("data")
    data = {} if raw_data in (None, "") else _json_value(raw_data, ctx, label="テンプレートdata")
    template_ctx = dict(ctx)
    template_ctx["data"] = {"status": "SUCCEEDED", "output": data}
    text = render_template(template, template_ctx)
    if len(text.encode("utf-8")) > MAX_TRANSFORM_BYTES:
        raise NodeError("テンプレート出力が2MiB上限を超えました")
    output_format = str(config.get("output_format") or "text")
    if output_format == "json":
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise NodeError(f"テンプレート出力が不正なJSONです: {exc}") from exc
    elif output_format == "text":
        value = text
    else:
        raise NodeError(f"未対応の出力形式です: {output_format}")
    return {"text": text, "value": value, "format": output_format}


def _filter_match(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "exists":
        return actual is not None
    if operator == "truthy":
        return bool(actual)
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "contains":
        if isinstance(actual, dict):
            return expected in actual
        if isinstance(actual, (list, tuple, set)):
            return expected in actual
        return str(expected) in str(actual or "")
    if operator in {"gt", "gte", "lt", "lte"}:
        try:
            left, right = float(actual), float(expected)
        except (TypeError, ValueError) as exc:
            raise NodeError("数値比較の対象をnumberへ変換できません") from exc
        return {"gt": left > right, "gte": left >= right, "lt": left < right, "lte": left <= right}[operator]
    raise NodeError(f"未対応のfilter演算子です: {operator}")


def _stable_sort_key(value: Any) -> tuple[int, Any]:
    if value is None:
        return (4, "")
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (0, float(value))
    if isinstance(value, str):
        return (2, value.casefold())
    return (3, json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


async def node_data_filter(config: dict, ctx: dict) -> dict:
    value = _json_value(config.get("input", ""), ctx, label="filter input")
    if not isinstance(value, list):
        raise NodeError("filter inputはarrayにしてください")
    if len(value) > 10_000:
        raise NodeError("filter inputは10000件上限です")
    operator = str(config.get("operator") or "truthy")
    field = config.get("field")
    expected = _template_literal(config.get("value", ""), ctx)
    items = [item for item in value if _filter_match(_data_path(item, field), operator, expected)]

    unique_by = str(config.get("unique_by") or "").strip()
    if unique_by:
        unique: list[Any] = []
        seen: set[str] = set()
        for item in items:
            key = json.dumps(_data_path(item, unique_by), ensure_ascii=False, sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                unique.append(item)
        items = unique

    sort_by = str(config.get("sort_by") or "").strip()
    if sort_by:
        items.sort(
            key=lambda item: _stable_sort_key(_data_path(item, sort_by)),
            reverse=str(config.get("sort_order") or "asc") == "desc",
        )
    limit = max(0, min(int(config.get("limit") or 0), 10_000))
    if limit:
        items = items[:limit]
    return {"items": items, "count": len(items), "original_count": len(value)}


async def node_data_aggregate(config: dict, ctx: dict) -> dict:
    value = _json_value(config.get("input", ""), ctx, label="aggregate input")
    if not isinstance(value, list):
        raise NodeError("aggregate inputはarrayにしてください")
    if len(value) > 10_000:
        raise NodeError("aggregate inputは10000件上限です")
    operation = str(config.get("operation") or "count")
    if operation not in {"count", "sum", "avg", "min", "max"}:
        raise NodeError(f"未対応の集計です: {operation}")
    field = str(config.get("field") or "").strip()
    if operation != "count" and not field:
        raise NodeError(f"{operation}にはfieldを指定してください")
    group_by = str(config.get("group_by") or "").strip()

    grouped: dict[str, tuple[Any, list[Any]]] = {}
    for item in value:
        group_value = _data_path(item, group_by) if group_by else None
        group_key = json.dumps(group_value, ensure_ascii=False, sort_keys=True, default=str)
        grouped.setdefault(group_key, (group_value, []))[1].append(item)

    def aggregate(items: list[Any]) -> int | float | None:
        if operation == "count":
            return len(items)
        numbers: list[float] = []
        for item in items:
            raw = _data_path(item, field)
            if raw is None:
                continue
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise NodeError(f"field '{field}' にnumber以外が含まれています")
            numbers.append(float(raw))
        if not numbers:
            return None
        if operation == "sum":
            return sum(numbers)
        if operation == "avg":
            return sum(numbers) / len(numbers)
        return min(numbers) if operation == "min" else max(numbers)

    groups = [
        {"group": group_value, "value": aggregate(items), "count": len(items)}
        for group_value, items in (entry for entry in grouped.values())
    ]
    result = groups if group_by else (groups[0]["value"] if groups else (0 if operation == "count" else None))
    return {"result": result, "groups": groups if group_by else [], "count": len(value), "operation": operation}


async def node_data_batch(config: dict, ctx: dict) -> dict:
    """Split a bounded JSON array into stable, ordered batches."""
    value = _json_value(config.get("input", ""), ctx, label="batch input")
    if not isinstance(value, list):
        raise NodeError("batch inputはarrayにしてください", code="BATCH_INPUT_INVALID", retryable=False)
    if len(value) > 10_000:
        raise NodeError("batch inputは10000件上限です", code="BATCH_INPUT_TOO_LARGE", retryable=False)
    try:
        batch_size = int(render_template(str(config.get("batch_size", 100)), ctx))
    except (TypeError, ValueError) as exc:
        raise NodeError("batch sizeは整数で指定してください", code="BATCH_SIZE_INVALID", retryable=False) from exc
    if batch_size < 1 or batch_size > 1_000:
        raise NodeError("batch sizeは1〜1000にしてください", code="BATCH_SIZE_INVALID", retryable=False)
    batches = [value[index:index + batch_size] for index in range(0, len(value), batch_size)]
    return {
        "batches": batches, "batch_count": len(batches), "item_count": len(value),
        "batch_size": batch_size,
    }


async def node_control_rate_limit(config: dict, ctx: dict) -> dict:
    """Acquire a durable Workflow-scoped fixed-window rate-limit slot."""
    from app.workflows import resilience
    from app.workflows.redaction import collect_sensitive_values

    scope = render_template(str(config.get("scope") or "default"), ctx).strip()
    try:
        max_calls = int(render_template(str(config.get("max_calls", 1)), ctx))
        window_seconds = float(render_template(str(config.get("window_seconds", 60)), ctx))
        max_wait_seconds = float(render_template(str(config.get("max_wait_seconds", 60)), ctx))
    except (TypeError, ValueError) as exc:
        raise NodeError("レート制限の件数・時間は数値で指定してください", code="RATE_LIMIT_CONFIG_INVALID", retryable=False) from exc
    mode = str(config.get("mode") or "wait").strip().lower()
    if mode not in {"wait", "reject"}:
        raise NodeError("到達時動作はwaitまたはrejectにしてください", code="RATE_LIMIT_CONFIG_INVALID", retryable=False)
    if max_wait_seconds < 0 or max_wait_seconds > 3_600:
        raise NodeError("最大待機は0〜3600秒にしてください", code="RATE_LIMIT_CONFIG_INVALID", retryable=False)
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(value) for value in (ctx.get("__secrets__") or {}).values() if value)
    started = asyncio.get_running_loop().time()
    while True:
        try:
            result = await asyncio.to_thread(
                resilience.acquire_rate_limit,
                workflow_id=int(config.get("__workflow_id") or 0),
                execution_id=int(config.get("__execution_id") or 0) or None,
                node_id=str(config.get("__node_id") or ""), scope=scope,
                max_calls=max_calls, window_seconds=window_seconds,
                sensitive_values=sensitive,
            )
        except resilience.WorkflowControlError as exc:
            raise NodeError(str(exc), code="RATE_LIMIT_CONFIG_INVALID", retryable=False) from exc
        waited = asyncio.get_running_loop().time() - started
        if result["acquired"]:
            return {**result, "mode": mode, "waited_seconds": waited, "durable": True}
        retry_after = float(result["retry_after_seconds"])
        if mode == "reject":
            raise NodeError(
                "レート制限に達しました", code="RATE_LIMITED", retryable=False,
                details={"scope": scope, "retry_after_seconds": retry_after, "reset_at": result["reset_at"]},
            )
        remaining = max_wait_seconds - waited
        if retry_after > remaining:
            raise NodeError(
                "レート制限の最大待機時間を超えます", code="RATE_LIMIT_TIMEOUT", retryable=False,
                details={"scope": scope, "retry_after_seconds": retry_after, "reset_at": result["reset_at"]},
            )
        await asyncio.sleep(max(0.001, retry_after))


async def node_control_circuit_breaker(config: dict, ctx: dict) -> dict:
    """Read or update a durable Workflow-scoped circuit breaker."""
    from app.workflows import resilience
    from app.workflows.redaction import collect_sensitive_values

    scope = render_template(str(config.get("scope") or "default"), ctx).strip()
    operation = render_template(str(config.get("operation") or "check"), ctx).strip().lower()
    try:
        failure_threshold = int(render_template(str(config.get("failure_threshold", 3)), ctx))
        recovery_seconds = float(render_template(str(config.get("recovery_seconds", 60)), ctx))
    except (TypeError, ValueError) as exc:
        raise NodeError("回路遮断のしきい値・回復待機は数値で指定してください", code="CIRCUIT_CONFIG_INVALID", retryable=False) from exc
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(value) for value in (ctx.get("__secrets__") or {}).values() if value)
    try:
        return await asyncio.to_thread(
            resilience.operate_circuit_breaker,
            workflow_id=int(config.get("__workflow_id") or 0),
            execution_id=int(config.get("__execution_id") or 0) or None,
            node_id=str(config.get("__node_id") or ""), scope=scope,
            operation=operation, failure_threshold=failure_threshold,
            recovery_seconds=recovery_seconds, sensitive_values=sensitive,
        )
    except resilience.WorkflowControlError as exc:
        raise NodeError(str(exc), code="CIRCUIT_CONFIG_INVALID", retryable=False) from exc


async def node_data_queue(config: dict, ctx: dict) -> dict:
    """Workflow-scoped durable FIFOへbounded JSON valueを読み書きする。"""
    from app.workflows import queue as workflow_queue
    from app.workflows.redaction import collect_sensitive_values

    operation = render_template(str(config.get("operation") or "size"), ctx).strip().lower()
    queue_name = render_template(str(config.get("queue") or "default"), ctx).strip()
    value = _json_value(config.get("value"), ctx, label="queue value") if operation == "enqueue" else None
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(item) for item in (ctx.get("__secrets__") or {}).values() if item)
    try:
        return await asyncio.to_thread(
            workflow_queue.operate,
            workflow_id=int(config.get("__workflow_id") or 0),
            execution_id=int(config.get("__execution_id") or 0) or None,
            node_id=str(config.get("__node_id") or ""),
            operation=operation, queue_name=queue_name, value=value,
            sensitive_values=sensitive,
        )
    except workflow_queue.WorkflowQueueError as exc:
        raise NodeError(str(exc), code="QUEUE_OPERATION_FAILED", retryable=False) from exc


async def node_data_cache(config: dict, ctx: dict) -> dict:
    """Workflow-scoped durable TTL cacheへbounded JSON valueを読み書きする。"""
    from app.workflows import cache as workflow_cache
    from app.workflows.redaction import collect_sensitive_values

    operation = render_template(str(config.get("operation") or "size"), ctx).strip().lower()
    namespace = render_template(str(config.get("namespace") or "default"), ctx).strip()
    key = render_template(str(config.get("key") or ""), ctx).strip()
    value = _json_value(config.get("value"), ctx, label="cache value") if operation == "set" else None
    raw_ttl = render_template(str(config.get("ttl_seconds") or 3600), ctx) if operation == "set" else 3600
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(item) for item in (ctx.get("__secrets__") or {}).values() if item)
    try:
        return await asyncio.to_thread(
            workflow_cache.operate,
            workflow_id=int(config.get("__workflow_id") or 0),
            execution_id=int(config.get("__execution_id") or 0) or None,
            node_id=str(config.get("__node_id") or ""), operation=operation,
            namespace=namespace, key=key, value=value, ttl_seconds=raw_ttl,
            sensitive_values=sensitive,
        )
    except workflow_cache.WorkflowCacheError as exc:
        raise NodeError(str(exc), code="CACHE_OPERATION_FAILED", retryable=False) from exc


async def node_data_state(config: dict, ctx: dict) -> dict:
    """Workflow-scoped durable typed stateをversion付きで読み書きする。"""
    from app.workflows import state as workflow_state
    from app.workflows.redaction import collect_sensitive_values

    operation = render_template(str(config.get("operation") or "get"), ctx).strip().lower()
    namespace = render_template(str(config.get("namespace") or "default"), ctx).strip()
    key = render_template(str(config.get("key") or "value"), ctx).strip()
    value = _json_value(config.get("value"), ctx, label="state value") if operation == "set" else None
    raw_expected = config.get("expected_version")
    expected_version = (
        "" if raw_expected is None or raw_expected == ""
        else render_template(str(raw_expected), ctx).strip()
    )
    raw_delta = config.get("delta", 1)
    delta = _json_value(raw_delta, ctx, label="state delta") if operation == "increment" else 1
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(item) for item in (ctx.get("__secrets__") or {}).values() if item)
    try:
        return await asyncio.to_thread(
            workflow_state.operate,
            workflow_id=int(config.get("__workflow_id") or 0),
            execution_id=int(config.get("__execution_id") or 0) or None,
            node_id=str(config.get("__node_id") or ""), operation=operation,
            namespace=namespace, key=key, value=value,
            value_type=str(config.get("value_type") or "auto"),
            expected_version=expected_version, delta=delta,
            sensitive_values=sensitive,
        )
    except workflow_state.WorkflowStateConflict as exc:
        raise NodeError(str(exc), code="STATE_VERSION_CONFLICT", retryable=False) from exc
    except workflow_state.WorkflowStateError as exc:
        raise NodeError(str(exc), code="STATE_OPERATION_FAILED", retryable=False) from exc


async def node_event_emit(config: dict, ctx: dict) -> dict:
    """DB outboxへ業務イベントを保存して公開済みsubscriberへ配送する。"""
    from app.workflows import business_events
    from app.workflows.redaction import collect_sensitive_values

    event_name = render_template(str(config.get("event_name") or ""), ctx).strip()
    payload = _json_value(config.get("payload", {}), ctx, label="event payload")
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(item) for item in (ctx.get("__secrets__") or {}).values() if item)
    try:
        return await business_events.emit_event(
            event_name=event_name, payload=payload,
            source_workflow_id=int(config.get("__workflow_id") or 0),
            source_execution_id=int(config.get("__execution_id") or 0),
            source_node_id=str(config.get("__node_id") or ""),
            lineage=ctx.get("__event_lineage__"),
            current_hop=int(ctx.get("__event_hop__") or 0),
            sensitive_values=sensitive,
        )
    except business_events.WorkflowBusinessEventError as exc:
        raise NodeError(str(exc), code="EVENT_EMIT_FAILED", retryable=False) from exc


# ---- ファイル入出力（許可ルート検証を通す） ----


async def node_file_read(config: dict, ctx: dict) -> dict:
    from app.files.service import FileAccessError, read_text

    path = render_template(str(config.get("path", "")), ctx)
    try:
        return {"content": read_text(path), "path": path}
    except (FileAccessError, FileNotFoundError, OSError) as e:
        raise NodeError(f"ファイル読み込み失敗: {e}")


async def node_file_write(config: dict, ctx: dict) -> dict:
    from app.files.service import FileAccessError, write_text

    path = render_template(str(config.get("path", "")), ctx)
    content = render_template(str(config.get("content", "")), ctx)
    if config.get("append"):
        from app.files.service import read_text

        try:
            content = read_text(path) + content
        except FileNotFoundError:
            pass
    try:
        write_text(path, content)
        return {"path": path, "bytes": len(content.encode())}
    except (FileAccessError, OSError) as e:
        raise NodeError(f"ファイル書き込み失敗: {e}")


async def node_file_op(config: dict, ctx: dict) -> dict:
    from app.files import service as files

    op = config.get("op", "copy")
    src = render_template(str(config.get("source", "")), ctx)
    try:
        if op == "copy":
            return {"path": files.copy(src, render_template(str(config.get("dest_dir", "")), ctx))}
        if op == "move":
            return {"path": files.move(src, render_template(str(config.get("dest_dir", "")), ctx))}
        if op == "delete":
            files.delete(src)
            return {"deleted": src}
        if op == "mkdir":
            files.make_directory(src)
            return {"created": src}
        raise NodeError(f"不明なファイル操作: {op}")
    except (files.FileAccessError, FileNotFoundError, FileExistsError, OSError) as e:
        raise NodeError(f"ファイル操作失敗: {e}")


async def node_file_glob(config: dict, ctx: dict) -> dict:
    from app.files import service as files

    base_raw = render_template(str(config.get("base_path") or ""), ctx)
    pattern = render_template(str(config.get("pattern") or "*"), ctx).strip()
    pattern_path = Path(pattern)
    if pattern_path.is_absolute() or ".." in pattern_path.parts:
        raise NodeError("glob patternはbase_pathからの相対指定にしてください")
    if bool(config.get("recursive")) and "**" not in pattern_path.parts:
        pattern = f"**/{pattern}"
    kind = str(config.get("kind") or "all")
    if kind not in {"all", "files", "directories"}:
        raise NodeError("kindが不正です")
    limit = max(1, min(int(config.get("limit") or 100), 1000))
    try:
        base = files.resolve(base_raw)
    except (files.FileAccessError, FileNotFoundError) as exc:
        raise NodeError(f"base pathが不正です: {exc}") from exc
    if not base.is_dir():
        raise NodeError("base pathはディレクトリを指定してください")
    report_progress("ファイルを検索中", 0, limit)

    def scan() -> list[dict]:
        def validated():
            for candidate in base.glob(pattern):
                try:
                    resolved = files.resolve(str(candidate))
                except (files.FileAccessError, FileNotFoundError, OSError):
                    continue
                if not resolved.is_relative_to(base):
                    continue
                is_dir = resolved.is_dir()
                if (kind == "files" and is_dir) or (kind == "directories" and not is_dir):
                    continue
                stat = resolved.stat()
                yield {
                    "path": str(resolved), "relative_path": str(resolved.relative_to(base)),
                    "name": resolved.name, "size": stat.st_size, "is_dir": is_dir,
                }

        try:
            matches = heapq.nsmallest(limit, validated(), key=lambda item: item["path"])
        except (OSError, ValueError) as exc:
            raise NodeError(f"glob検索失敗: {exc}") from exc
        report_progress("ファイル検索完了", len(matches), len(matches))
        return matches

    matches = await asyncio.to_thread(scan)
    return {"matches": matches, "paths": [item["path"] for item in matches], "count": len(matches)}


# ---- LLM（OpenAI 互換 Chat Completions: vLLM / llama.cpp / OpenAI 等） ----


def default_llm_url() -> str:
    """宛先を書かないノードの既定の LLM の宛先。ControlDeck のゲートウェイ（Models で選んだランタイムへ解決される）。
    書き出した単体のアプリ（models_mgmt を含まない）では、本体の既定のアドレスを返す（宛先は設定で書く）。"""
    try:
        from app.models_mgmt.gateway import default_llm_url as _gateway_url

        return _gateway_url()
    except ImportError:
        return "http://127.0.0.1:8765/api/v1/llm/v1"


def _strip_json_fences(text: str) -> str:
    """```json ... ``` フェンスを剥がす（ローカル LLM が付けがち）。"""
    m = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)
    return m.group(1).strip() if m else text.strip()


def ctx_protected(ctx: dict) -> bool:
    """ここまでのノード（名前付き変数を含む）の出力に、守るデータを読んだ印（node_rag_query の protected）があるか。
    どのノードの出力が LLM のプロンプトに入るかは見ない（過剰に守る側）。"""
    def marked(entry) -> bool:
        out = entry.get("output") if isinstance(entry, dict) else None
        return isinstance(out, dict) and out.get("protected") is True

    for key, entry in (ctx or {}).items():
        if key == "__vars__":
            if any(isinstance(v, dict) and v.get("protected") is True for v in (entry or {}).values()):
                return True
        elif marked(entry):
            return True
    return False


# 守るデータ（規格・自分のアイデア）を読んだ実行で、そのあと動かしてよいノードの種類（許可の一覧。足したノードは既定で断る）。
# データを PC の外へ出さないもの（加工・条件・ファイル・待ち）と、接続先をローカルだけに確かめる LLM 系（llm.chat・ai.utility）だけ。
# 外へ出うるもの（http.*・notify.webhook・web.*・cmd.*・academic/research・flow.call/map の別のフロー・db.query・rag.build の
# 別のコレクションへの写し・通知へ本文が載りうる human.* と event.emit・Add-on のノード）は断る。2026-11-29 Claude のレビュー。
PROTECTED_SAFE_NODES = frozenset({
    "trigger", "signal.display", "output.render", "flow.return", "flow.error", "flow.note", "test.assert",
    "condition.if", "control.merge", "util.wait", "control.delay", "file.exists", "var.set", "string.op",
    "data.transform", "data.template", "data.filter", "data.aggregate", "data.batch", "data.queue", "data.cache",
    "data.state", "text.markdown", "file.read", "file.write", "file.op", "file.glob", "util.now",
    "llm.chat", "ai.route", "ai.utility", "rag.query", "control.try", "control.rate_limit", "control.circuit_breaker",
})


def refuse_after_protected(ntype: str, ctx: dict) -> None:
    """守るデータを読んだ実行で、許可の一覧に無いノードを実行前に断る（engine の run_single が呼ぶ）。"""
    if ntype not in PROTECTED_SAFE_NODES and ctx_protected(ctx):
        raise NodeError(f"このフローは規格・自分のアイデアを読んだので、外へ出うるノード（{ntype}）は使えません",
                        code="PROTECTED_LOCAL_ONLY", retryable=False)


def _llm_request(base_url: str, model: str, api_key: str, ctx: dict, *, timeout: float,
                 temperature: float | None = None, max_tokens: int = 2048) -> Any:
    """Workflow の LLM 系ノードの要求（LLM の出口 = runtime_provider へ渡す形）。caller=workflows を名乗り、
    守るデータを読んだ実行（ctx_protected）は機密・ローカル専用の印を付ける（loopback 以外・cloud: は出口が断る）。"""
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    protected = ctx_protected(ctx)
    return RuntimeChatRequest(
        base_url=base_url, model=model, messages=[], api_key=api_key, temperature=temperature,
        max_tokens=max_tokens, timeout_seconds=int(timeout), local_only=protected, confidential=protected,
        client="workflows",
    )


def _refused_why(response: httpx.Response) -> str:
    """ゲートウェイが文を添えて断った理由（起こす前・外へ送る前に聞く設定など）。無ければ空。配布アプリにも同梱するので、本体の部品を使わない。"""
    try:
        return str(response.json()["detail"]["message"])
    except (ValueError, TypeError, KeyError):
        return ""


async def _llm_post(request: Any, path: str, payload: dict, *, timeout: float, base: str | None = None) -> httpx.Response:
    """LLM の出口（runtime_provider.post_json）へ送る。出口が断ったときは NodeError（再試行しない）にする。
    通信の失敗（httpx.HTTPError）はそのまま上げる（呼び出し側がノードごとの文言にする）。"""
    from app.models_mgmt.runtime_provider import RuntimeProviderError, post_json
    from app.security.offline import ExternalResearchBlocked

    try:
        return await post_json(request, path, payload, timeout=timeout, base=base)
    except RuntimeProviderError as exc:
        raise NodeError(str(exc), code="LLM_DESTINATION_REFUSED", retryable=False) from exc
    except ExternalResearchBlocked as exc:
        raise NodeError(str(exc), code="EXTERNAL_BLOCKED", retryable=False) from exc


async def _with_skills(system: str, config: dict, base_url: str, model: str) -> str:
    """ノードの設定「スキル」で選んだものの本文だけを system の後ろへ足す（目録・資料・台本は入れない。自動では選ばない）。
    選んだスキルが使えない・クラウドのモデルへ渡せない・守る資料の写しを含むときは、黙って抜かず実行を止める。"""
    raw = config.get("skills")
    selected = [s.strip() for s in raw.split(",")] if isinstance(raw, str) else [str(s) for s in raw] if isinstance(raw, list) else []
    selected = [s for s in selected if s]
    if not selected:
        return system
    from app.knowledge import protection
    from app.knowledge import access_gate
    from app.skills import serve

    try:
        text = await serve.workflow_system_text(selected, local=access_gate.is_local_endpoint(base_url, model))
    except serve.ServeError as exc:
        raise NodeError(str(exc), code="SKILL_UNAVAILABLE", retryable=False) from exc
    return f"{system}\n\n{text}" if system else text


async def node_llm(config: dict, ctx: dict) -> dict:
    from app.models_mgmt.runtime_lifecycle import RuntimeStartupError, ensure_chat_model_ready
    from app.models_mgmt.runtime_provider import response_format_candidates, sending_target
    from app.models_mgmt.runtime_policy import ensure_gpu_profile

    base_url = render_template(str(config.get("base_url", default_llm_url())), ctx).strip().rstrip("/")
    model = render_template(str(config.get("model", "llama3")), ctx).strip()
    if not base_url.startswith(("http://", "https://")) or not model:
        raise NodeError("LLM runtime routeが不正です", code="LLM_ROUTE_INVALID", retryable=False)
    # ゲートウェイ宛は実エンドポイントへ解決する。以降のGPUプロファイル・起動待ち・
    # 直接HTTP呼び出しはいずれも実ポート前提のため。
    base_url, model = sending_target(base_url, model)
    if ctx_protected(ctx):
        # このフローは守るデータ（規格・自分のアイデア）を読んでいる。プロンプトに入りうるので、ローカルの LLM だけ
        from app.knowledge import protection
        from app.knowledge import access_gate

        try:
            access_gate.require_local_endpoint(base_url, model)
        except access_gate.ProtectedLocalOnly as exc:
            raise NodeError(str(exc), code="PROTECTED_LOCAL_ONLY", retryable=False) from exc
    try:
        await asyncio.to_thread(ensure_gpu_profile, base_url=base_url)
    except RuntimeError as e:
        raise NodeError(str(e)) from e
    auto_load = str(config.get("auto_load", True)).lower() not in {"0", "false", "off", "no"}
    if auto_load:
        report_progress("LLMを起動・ロード中", 0, 1)
        try:
            await ensure_chat_model_ready(
                base_url,
                model,
                timeout_seconds=float(config.get("startup_timeout") or 240),
            )
        except (RuntimeStartupError, ValueError) as exc:
            raise NodeError(f"LLM準備失敗: {exc}") from exc
        report_progress("LLMの準備完了", 1, 1)
    prompt = render_template(str(config.get("prompt", "")), ctx)
    system = render_template(str(config.get("system", "")), ctx)
    system = await _with_skills(system, config, base_url, model)
    api_key = str(config.get("api_key") or "")      # 無ければ空のまま渡す。何を付けるかは LLM の出口（internal_api_key）が宛先で決める
    if str(config.get("agent_tools", "") or "") == "1":
        # エージェントモード: LLM が既存ノードをツールとして自律的に呼ぶ
        return await _agent_llm(base_url, model, api_key, system, prompt, config, ctx)
    response_format = str(config.get("response_format", "") or "")
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(config.get("temperature", 0.7)),
        "stream": False,
    }
    # 無指定でも有限にする。reasoning modelが回答なしでcontext上限まで走るのを防ぐ。
    payload["max_tokens"] = int(config.get("max_tokens") or 2048)
    # 構造化出力（OpenAI 互換 response_format。非対応サーバーはエラーを返すので
    # その場合はプロンプト指示のみで動くよう再送する）
    schema_obj = None
    if response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    elif response_format == "json_schema":
        raw_schema = render_template(str(config.get("json_schema", "")), ctx).strip()
        if not raw_schema:
            raise NodeError("JSON スキーマが空です")
        try:
            schema_obj = json.loads(raw_schema)
        except json.JSONDecodeError as e:
            raise NodeError(f"JSON スキーマが不正です: {e}")
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "output", "schema": schema_obj, "strict": True},
        }
    timeout = min(float(config.get("timeout", 120)), 600)

    llm_request = _llm_request(base_url, model, api_key, ctx, timeout=timeout)

    async def call(p: dict) -> httpx.Response:
        return await _llm_post(llm_request, "/chat/completions", p, timeout=timeout)

    try:
        r: httpx.Response | None = None
        candidates = response_format_candidates(payload.get("response_format"))
        for index, candidate in enumerate(candidates):
            attempt = dict(payload)
            if candidate is None:
                attempt.pop("response_format", None)
            else:
                attempt["response_format"] = candidate
            if index > 0:
                instruction = "必ず JSON のみで応答してください。"
                if schema_obj is not None:
                    instruction += " スキーマ: " + json.dumps(schema_obj, ensure_ascii=False)
                attempt["messages"] = [{"role": "system", "content": instruction}, *messages]
            r = await call(attempt)
            if r.status_code < 400 or r.status_code not in {400, 404, 415, 422, 501}:
                break
    except httpx.HTTPError as e:
        raise NodeError(f"LLM 接続失敗: {e}")
    if r is None:
        raise NodeError("LLM 応答がありません")
    if r.status_code >= 400:
        raise NodeError(_refused_why(r) or f"LLM エラー {r.status_code}: {r.text[:200]}")
    data = r.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError):
        raise NodeError("LLM 応答の解析に失敗しました")
    usage = data.get("usage", {})
    out: dict = {"content": content, "model": model, "tokens": usage.get("total_tokens")}
    if response_format in ("json_object", "json_schema"):
        try:
            out["json"] = json.loads(_strip_json_fences(content))
        except json.JSONDecodeError:
            out["json"] = None
            out["json_error"] = "応答を JSON として解析できませんでした"
    return out


async def node_ai_utility(config: dict, ctx: dict) -> dict:
    from app.models_mgmt.runtime_policy import ensure_gpu_profile

    operation = str(config.get("operation") or "embedding")
    if operation not in {"embedding", "rerank", "judge"}:
        raise NodeError(f"未対応のAI補助操作です: {operation}")
    base_url = render_template(str(config.get("base_url") or default_llm_url()), ctx).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise NodeError("base_urlはhttp(s) URLで指定してください")
    model = render_template(str(config.get("model") or ""), ctx).strip()
    if not model:
        raise NodeError("modelを指定してください")
    from app.models_mgmt.runtime_provider import resolve_target

    base_url, model = resolve_target(base_url, model)
    if ctx_protected(ctx):     # 守るデータを読んだあとの埋め込み・並べ替え・判定は、ローカルの接続先だけ
        from app.knowledge import protection
        from app.knowledge import access_gate

        try:
            access_gate.require_local_endpoint(base_url, model)
        except access_gate.ProtectedLocalOnly as exc:
            raise NodeError(str(exc), code="PROTECTED_LOCAL_ONLY", retryable=False) from exc
    api_key = str(config.get("api_key") or "")
    timeout = max(5.0, min(float(config.get("timeout") or 120), 300.0))
    report_progress("AI補助処理を準備中", 0, 2)
    try:
        await asyncio.to_thread(ensure_gpu_profile, base_url=base_url)
    except RuntimeError as exc:
        raise NodeError(str(exc)) from exc
    if str(config.get("auto_load", True)).lower() not in {"0", "false", "off", "no"}:
        # 停止中の Strata・Maya・Radiance・llama.cpp を起動してから呼ぶ（node_llm と同じ。接続失敗を待たない）
        from app.models_mgmt.runtime_lifecycle import RuntimeStartupError, ensure_managed_runtime_ready

        try:
            await ensure_managed_runtime_ready(base_url, timeout_seconds=float(config.get("startup_timeout") or 240))
        except (RuntimeStartupError, ValueError) as exc:
            raise NodeError(f"AI補助のランタイム準備失敗: {exc}") from exc

    if operation == "embedding":
        raw = render_template(str(config.get("input") or ""), ctx)
        try:
            parsed = json.loads(raw)
            inputs = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            inputs = [line for line in raw.splitlines() if line.strip()] or [raw]
        if not inputs or len(inputs) > 100 or any(not isinstance(item, str) or not item.strip() or len(item) > 32_768 for item in inputs):
            raise NodeError("embedding inputは文字列100件以内・各32KiB以内です")
        endpoint, payload = "/embeddings", {"model": model, "input": inputs}
    elif operation == "rerank":
        query = render_template(str(config.get("query") or ""), ctx).strip()
        raw_docs = render_template(str(config.get("documents") or ""), ctx)
        try:
            documents = json.loads(raw_docs)
        except json.JSONDecodeError:
            documents = [line for line in raw_docs.splitlines() if line.strip()]
        if not query or not isinstance(documents, list) or not documents:
            raise NodeError("rerankにはqueryとdocuments配列が必要です")
        if len(documents) > 100 or any(not isinstance(item, str) or len(item) > 32_768 for item in documents):
            raise NodeError("rerank documentsは文字列100件以内・各32KiB以内です")
        top_n = max(1, min(int(config.get("top_n") or len(documents)), len(documents)))
        endpoint = "/rerank"
        payload = {"model": model, "query": query, "documents": documents, "top_n": top_n}
    else:
        subject = render_template(str(config.get("input") or ""), ctx).strip()
        rubric = render_template(str(config.get("rubric") or "正確性・関連性・明瞭さを評価"), ctx).strip()
        if not subject or len(subject) > 65_536 or len(rubric) > 16_384:
            raise NodeError("judge input/rubricの長さが不正です")
        endpoint = "/chat/completions"
        payload = {
            "model": model, "stream": False, "temperature": 0,
            "max_tokens": max(64, min(int(config.get("max_tokens") or 512), 2048)),
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "評価者として0〜100のscoreと簡潔なreasonをJSON objectだけで返してください。"},
                {"role": "user", "content": f"評価基準:\n{rubric}\n\n評価対象:\n{subject}"},
            ],
        }
    try:
        report_progress("AI補助APIを実行中", 1, 2)
        response = await _llm_post(_llm_request(base_url, model, api_key, ctx, timeout=timeout), endpoint, payload,
                                   timeout=timeout)
    except httpx.HTTPError as exc:
        raise NodeError(f"AI補助APIへ接続できません: {type(exc).__name__}") from exc
    if len(response.content) > 2 * 1024 * 1024:
        raise NodeError("AI補助API応答が2MiB上限を超えました")
    if response.status_code >= 400:
        raise NodeError(f"AI補助APIエラー {response.status_code}")
    try:
        data = response.json()
        if operation == "embedding":
            from app.workflows import rag

            vectors = rag.parse_embeddings(data)    # 埋め込み応答の読み方は RAG の取り込み・検索と共通
            return {"vectors": vectors, "count": len(vectors), "dim": len(vectors[0]) if vectors else 0,
                    "model": data.get("model") or model}
        if operation == "rerank":
            normalized = []
            for item in data.get("results", []):
                index = int(item.get("index"))
                if index < 0 or index >= len(documents):
                    raise ValueError("rerank indexが範囲外です")
                normalized.append({"index": index, "score": item.get("relevance_score", item.get("score")),
                                   "document": item.get("document", documents[index] if index < len(documents) else "")})
            return {"results": normalized, "count": len(normalized), "model": model}
        content = data["choices"][0]["message"]["content"]
        judged = json.loads(_strip_json_fences(content))
        score = max(0.0, min(float(judged["score"]), 100.0))
        return {"score": score, "reason": str(judged.get("reason") or "")[:4000], "model": model}
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise NodeError("AI補助API応答を解析できません") from exc


async def node_ai_route(config: dict, ctx: dict) -> dict:
    """稼働状況からLLM runtimeを選び、後続ノードへ型付き経路を返す。"""
    from app.workflows.runtime_route import RuntimeRouteError, choose_runtime

    candidates = None
    raw_candidates = config.get("candidates")
    if raw_candidates not in (None, ""):
        try:
            candidates = _json_value(raw_candidates, ctx)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise NodeError("runtime候補はJSON arrayで指定してください", code="AI_ROUTE_CONFIG_INVALID", retryable=False) from exc
    try:
        return await choose_runtime(
            strategy=str(config.get("strategy") or "balanced"),
            candidates=candidates,
            min_context=int(render_template(str(config.get("min_context") or 0), ctx)),
            min_free_vram_mb=int(render_template(str(config.get("min_free_vram_mb") or 0), ctx)),
            allow_unavailable=str(config.get("allow_unavailable", False)).lower() in {"1", "true", "yes", "on"},
        )
    except (TypeError, ValueError) as exc:
        raise NodeError("runtime選択条件が不正です", code="AI_ROUTE_CONFIG_INVALID", retryable=False) from exc
    except RuntimeRouteError as exc:
        raise NodeError(str(exc), code="AI_RUNTIME_UNAVAILABLE", retryable=True) from exc


# ---- エージェントモード（llm.chat 拡張。既存ノードをツールとして公開） ----

AGENT_TOOLS = [
    {"type": "function", "function": {
        "name": "web_search",
        "description": "Web を検索してタイトル/URL/スニペットを得る",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "academic_search",
        "description": "学術ソース（OpenAlex/arXiv/Crossref 等）を串刺し検索する",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "rag_query",
        "description": "ローカルナレッジ（RAG）から関連文脈を検索する",
        "parameters": {"type": "object", "properties": {
            "collection": {"type": "string", "description": "コレクション名（既定 docs）"},
            "question": {"type": "string"}}, "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "http_get",
        "description": "URL に GET リクエストして本文を得る（http/https のみ）",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "許可ルート配下のテキストファイルを読む",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
]


async def _agent_call_tool(name: str, args: dict, ctx: dict) -> str:
    """ツール呼び出しを既存ノード実装へ委譲する（安全なサブセットのみ）。"""
    try:
        from app.addons.execution import invoke_agent_tool_name

        remote = await invoke_agent_tool_name(name, args, ctx)
        if remote is not None:
            return json.dumps(remote, ensure_ascii=False)[:8000]
        if name == "web_search":
            out = await node_web_search({"query": str(args.get("query", "")), "max_results": 6}, ctx)
            return out["text"][:4000] or "(結果なし)"
        if name == "academic_search":
            from app.workflows import external_search as ext

            fed = await ext.federated(str(args.get("query", "")), 5)
            return "\n\n".join(
                f"{x['title']} ({x.get('meta', {}).get('year', '')})\n{x.get('snippet', '')[:300]}\n{x.get('url', '')}"
                for x in fed["results"][:8]) or "(結果なし)"
        if name == "rag_query":
            from app.knowledge import protection
            from app.knowledge import access_gate

            endpoint = ctx.get("__llm_endpoint__")
            if endpoint is not None:   # エージェントの LLM がローカルでなければ、守るコレクションは引かせない
                try:
                    access_gate.require_local_for([str(args.get("collection", "docs") or "docs")], *endpoint)
                except access_gate.ProtectedLocalOnly as exc:
                    return f"ツールエラー: {exc}"
            out = await node_rag_query({"collection": str(args.get("collection", "docs") or "docs"),
                                        "question": str(args.get("question", ""))}, ctx)
            return str(out.get("context", ""))[:4000] or "(該当なし)"
        if name == "http_get":
            out = await node_http_request({"method": "GET", "url": str(args.get("url", ""))}, ctx)
            return str(out.get("body", ""))[:4000]
        if name == "read_file":
            out = await node_file_read({"path": str(args.get("path", ""))}, ctx)
            return str(out.get("content", ""))[:4000]
        return f"未知のツール: {name}"
    except (NodeError, RuntimeError) as e:
        return f"ツールエラー: {e}"


async def _agent_llm(
    base_url: str, model: str, api_key: str, system: str, prompt: str, config: dict, ctx: dict
) -> dict:
    """tool calling で反復実行するエージェントループ。"""
    max_rounds = max(1, min(int(config.get("agent_max_steps", 6) or 6), 12))
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    tool_log: list[dict] = []
    timeout = min(float(config.get("timeout", 180)), 600)
    from app.addons.execution import agent_tool_definitions, execution_permissions

    addon_tools = await agent_tool_definitions(execution_permissions(config.get("__execution_id")))
    tools = [*AGENT_TOOLS, *addon_tools]
    agent_context = {**ctx, "__execution_id": config.get("__execution_id"), "__llm_endpoint__": (base_url, model)}

    llm_request = _llm_request(base_url, model, api_key, ctx, timeout=timeout)
    for round_no in range(1, max_rounds + 1):
        try:
            r = await _llm_post(
                llm_request, "/chat/completions",
                {"model": model, "messages": messages, "tools": tools,
                 "temperature": float(config.get("temperature", 0.4))},
                timeout=timeout)
        except httpx.HTTPError as e:
            raise NodeError(f"LLM 接続失敗: {e}")
        if r.status_code >= 400:
            raise NodeError(_refused_why(r) or f"LLM エラー {r.status_code}（モデルが tool calling 非対応の可能性）: {r.text[:150]}")
        msg = r.json()["choices"][0]["message"]
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            return {"content": msg.get("content", ""), "model": model,
                    "tool_log": tool_log, "rounds": round_no}
        messages.append(msg)
        for tc in tool_calls[:4]:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            result = await _agent_call_tool(name, args, agent_context)
            tool_log.append({"round": round_no, "tool": name, "args": args, "result": result[:500]})
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": result})
    return {"content": "(ツール使用の上限に達しました)", "model": model, "tool_log": tool_log, "rounds": max_rounds}


# ---- サブワークフロー呼び出し ----


MAX_SUBFLOW_MAP_ITEMS = 100
MAX_SUBFLOW_MAP_PARALLEL = 5


def _published_subflow_snapshot(workflow_id: int) -> tuple[int, str]:
    """Resolve one immutable published version for every item in a map run."""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import WorkflowVersion

    with SessionLocal() as db:
        version = db.execute(
            select(WorkflowVersion).where(
                WorkflowVersion.workflow_id == workflow_id,
                WorkflowVersion.published_at.is_not(None),
            ).order_by(WorkflowVersion.published_at.desc(), WorkflowVersion.version.desc()).limit(1)
        ).scalar_one_or_none()
        if version is None:
            raise NodeError(
                "公開済みバージョンがありません。先にワークフローを公開してください",
                code="SUBFLOW_NOT_PUBLISHED", retryable=False,
            )
        return version.id, version.definition_json


def _subflow_lineage(config: dict, ctx: dict, target_workflow_id: int) -> list[int]:
    lineage: list[int] = []
    for raw in ctx.get("__subflow_lineage__") or []:
        try:
            workflow_id = int(raw)
        except (TypeError, ValueError):
            continue
        if workflow_id > 0 and workflow_id not in lineage:
            lineage.append(workflow_id)
    current_workflow_id = int(config.get("__workflow_id") or 0)
    if current_workflow_id > 0 and current_workflow_id not in lineage:
        lineage.append(current_workflow_id)
    if target_workflow_id in lineage:
        raise NodeError(
            "サブフローの循環参照を検出しました",
            code="SUBFLOW_CYCLE", retryable=False,
            details={"target_workflow_id": target_workflow_id, "lineage": lineage},
        )
    return [*lineage, target_workflow_id]


async def _run_subflow(
    config: dict, ctx: dict, *, input_base: dict[str, Any] | None = None,
    published_snapshot: tuple[int, str] | None = None, trigger_type: str = "subflow",
) -> dict[str, Any]:
    """Run one published subflow and return its terminal state without masking it."""
    from app.database import SessionLocal
    from app.models import WorkflowExecution
    from app.workflows import engine
    from app.workflows.contracts import final_outputs

    wf_id = config.get("workflow_id")
    if not isinstance(wf_id, (int, float)) or int(wf_id) <= 0:
        raise NodeError("呼び出すワークフローを選択してください")
    target_workflow_id = int(wf_id)
    lineage = _subflow_lineage(config, ctx, target_workflow_id)
    depth = int(ctx.get("__depth__", 0))
    message = render_template(str(config.get("message", "")), ctx)
    extra: dict[str, Any] = {}
    configured_input = config.get("input_json", "")
    if isinstance(configured_input, dict):
        rendered_input = _json_value(configured_input, ctx, label="subflow input")
        if not isinstance(rendered_input, dict):
            raise NodeError("追加入力はJSON objectにしてください", code="SUBFLOW_INPUT_INVALID", retryable=False)
        extra = rendered_input
    else:
        raw_input = render_template(str(configured_input), ctx).strip()
    if not isinstance(configured_input, dict) and raw_input:
        try:
            parsed = json.loads(raw_input)
            if not isinstance(parsed, dict):
                raise NodeError("追加入力はJSON objectにしてください", code="SUBFLOW_INPUT_INVALID", retryable=False)
            extra = parsed
        except json.JSONDecodeError as e:
            raise NodeError(f"入力 JSON が不正です: {e}", code="SUBFLOW_INPUT_INVALID", retryable=False) from e
    run_options: dict[str, Any] = {}
    if published_snapshot is not None:
        run_options = {
            "workflow_version_id": published_snapshot[0],
            "definition_json": published_snapshot[1],
        }
    try:
        exec_id = await engine.run_workflow(
            target_workflow_id, trigger_type=trigger_type,
            input_data={"message": message, **extra, **(input_base or {})},
            depth=depth + 1, published_only=True, subflow_lineage=lineage,
            **run_options,
        )
    except engine.DefinitionError as e:
        raise NodeError(str(e), code="SUBFLOW_DEFINITION_ERROR", retryable=False) from e

    wait_limit = max(10, min(int(config.get("timeout", 600) or 600), 3600))
    import asyncio as _asyncio

    deadline = _asyncio.get_event_loop().time() + wait_limit
    try:
        while _asyncio.get_event_loop().time() < deadline:
            await _asyncio.sleep(0.2)

            def fetch() -> tuple[str, str, str]:
                db = SessionLocal()
                try:
                    row = db.get(WorkflowExecution, exec_id)
                    return (row.status, row.error or "", row.context_json or "{}") if row else ("FAILED", "実行消失", "{}")
                finally:
                    db.close()

            status, error, ctx_json = await _asyncio.to_thread(fetch)
            if status not in ("RUNNING", "WAITING"):
                sub_ctx = json.loads(ctx_json)
                outputs = final_outputs(sub_ctx, expose_source=False)
                displays = [str(item.get("value", "")) for item in outputs.values()]
                error_contexts = [
                    entry.get("error_context") or (entry.get("output") or {}).get("error")
                    for entry in sub_ctx.values() if isinstance(entry, dict)
                    and (entry.get("status") in {"FAILED", "TIMED_OUT"})
                ]
                error_context = next((item for item in reversed(error_contexts) if isinstance(item, dict)), None)
                return {
                    "execution_id": exec_id, "status": status, "ok": status == "SUCCEEDED",
                    "outputs": outputs, "result": "\n\n".join(value for value in displays if value),
                    "count": len(outputs), "error": error_context or ({
                        "code": f"SUBFLOW_{status}", "message": error or f"サブフローが{status}になりました",
                        "retryable": False,
                    } if status != "SUCCEEDED" else None),
                }
    except _asyncio.CancelledError:
        engine.cancel_execution(exec_id)
        raise
    engine.cancel_execution(exec_id)
    return {
        "execution_id": exec_id, "status": "TIMED_OUT", "ok": False,
        "outputs": {}, "result": "", "count": 0,
        "error": {
            "code": "SUBFLOW_TIMEOUT",
            "message": f"サブフローが {wait_limit} 秒以内に完了しませんでした",
            "retryable": True,
        },
    }


async def node_flow_call(config: dict, ctx: dict) -> dict:
    """別のワークフローを実行し、成功結果を返す。失敗は従来どおり親node error。"""
    result = await _run_subflow(config, ctx)
    if not result["ok"]:
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        raise NodeError(
            str(error.get("message") or f"サブフローが {result['status']}")[:300],
            code=str(error.get("code") or "SUBFLOW_FAILED"),
            retryable=bool(error.get("retryable", True)),
            details={"execution_id": result["execution_id"], "status": result["status"]},
        )
    return {
        "execution_id": result["execution_id"], "status": result["status"],
        "result": result["result"], "count": result["count"],
    }


async def node_control_try(config: dict, ctx: dict) -> dict:
    """Treat a published subflow as a try boundary and expose success/error branches."""
    return await _run_subflow(config, ctx)


def _audit_subflow_map(
    *, source_workflow_id: int, source_execution_id: int, source_node_id: str,
    target_workflow_id: int, version_id: int, item_count: int, parallel: int,
    failure_policy: str, succeeded: int, failed: int, execution_ids: list[int], result: str,
) -> None:
    from app.audit import service as audit
    from app.database import SessionLocal

    with SessionLocal() as db:
        audit.record(
            db, "workflow.subflow_map", username="workflow-engine",
            resource_type="workflow", resource_id=str(source_workflow_id), result=result,
            metadata={
                "source_execution_id": source_execution_id, "source_node_id": source_node_id[:64],
                "target_workflow_id": target_workflow_id, "target_version_id": version_id,
                "item_count": item_count, "parallel": parallel, "failure_policy": failure_policy,
                "succeeded": succeeded, "failed": failed, "execution_ids": execution_ids,
            },
        )


async def node_flow_map(config: dict, ctx: dict) -> dict:
    """Run one pinned published subflow for each typed item and preserve input ordering."""
    from app.workflows.redaction import collect_sensitive_values, redact

    workflow_id = config.get("workflow_id")
    if not isinstance(workflow_id, (int, float)) or int(workflow_id) <= 0:
        raise NodeError("呼び出すワークフローを選択してください", code="SUBFLOW_MAP_TARGET_REQUIRED", retryable=False)
    items = _json_value(config.get("items", ""), ctx, label="map items")
    if not isinstance(items, list):
        raise NodeError("MapのitemsはJSON arrayにしてください", code="SUBFLOW_MAP_ITEMS_INVALID", retryable=False)
    if len(items) > MAX_SUBFLOW_MAP_ITEMS:
        raise NodeError(
            f"Mapのitemsは{MAX_SUBFLOW_MAP_ITEMS}件以内にしてください",
            code="SUBFLOW_MAP_ITEMS_LIMIT", retryable=False,
        )
    try:
        parallel = int(config.get("parallel", 3) or 3)
    except (TypeError, ValueError) as exc:
        raise NodeError("Mapの並列数は整数にしてください", code="SUBFLOW_MAP_PARALLEL_INVALID", retryable=False) from exc
    if parallel < 1 or parallel > MAX_SUBFLOW_MAP_PARALLEL:
        raise NodeError(
            f"Mapの並列数は1〜{MAX_SUBFLOW_MAP_PARALLEL}にしてください",
            code="SUBFLOW_MAP_PARALLEL_INVALID", retryable=False,
        )
    failure_policy = str(config.get("failure_policy") or "stop")
    if failure_policy not in {"stop", "collect"}:
        raise NodeError("Mapの失敗方針が不正です", code="SUBFLOW_MAP_POLICY_INVALID", retryable=False)

    target_workflow_id = int(workflow_id)
    # cycleはversion検索や子execution作成より先に拒否する。
    _subflow_lineage(config, ctx, target_workflow_id)
    snapshot = await asyncio.to_thread(_published_subflow_snapshot, target_workflow_id)
    node_id = str(config.get("__node_id") or "map")
    sensitive = collect_sensitive_values(ctx)
    sensitive.update(str(value) for value in (ctx.get("__secrets__") or {}).values() if value)
    ordered: list[dict[str, Any] | None] = [None] * len(items)

    async def run_item(index: int, item: Any) -> tuple[int, dict[str, Any]]:
        iteration_context = dict(ctx)
        iteration_context[node_id] = {
            "status": "RUNNING", "type": "flow.map",
            "output": {"index": index, "item": item, "total": len(items)},
        }
        result = await _run_subflow(
            config, iteration_context,
            input_base={"item": item, "index": index, "total": len(items)},
            published_snapshot=snapshot, trigger_type="subflow:map",
        )
        return index, redact({"index": index, "item": item, **result}, sensitive_values=sensitive)

    stop_after_batch = False
    for base in range(0, len(items), parallel):
        batch = list(enumerate(items))[base:base + parallel]
        completed = await asyncio.gather(*(run_item(index, item) for index, item in batch))
        for index, result in completed:
            ordered[index] = result
        report_progress("サブフローMap実行中", min(base + len(batch), len(items)), len(items))
        if failure_policy == "stop" and any(not result["ok"] for _index, result in completed):
            stop_after_batch = True
            break

    results = [item for item in ordered if item is not None]
    succeeded = sum(1 for item in results if item["ok"])
    failed = sum(1 for item in results if not item["ok"])
    execution_ids = [int(item["execution_id"]) for item in results]
    audit_args = {
        "source_workflow_id": int(config.get("__workflow_id") or 0),
        "source_execution_id": int(config.get("__execution_id") or 0),
        "source_node_id": node_id, "target_workflow_id": target_workflow_id,
        "version_id": snapshot[0], "item_count": len(items), "parallel": parallel,
        "failure_policy": failure_policy, "succeeded": succeeded, "failed": failed,
        "execution_ids": execution_ids,
    }
    if stop_after_batch:
        await asyncio.to_thread(_audit_subflow_map, **audit_args, result="failure")
        raise NodeError(
            f"Map内のサブフローが失敗しました（成功{succeeded}／失敗{failed}）",
            code="SUBFLOW_MAP_FAILED", retryable=False,
            details={
                "target_workflow_id": target_workflow_id, "target_version_id": snapshot[0],
                "succeeded": succeeded, "failed": failed,
                "failed_indexes": [item["index"] for item in results if not item["ok"]],
                "execution_ids": execution_ids,
            },
        )
    await asyncio.to_thread(_audit_subflow_map, **audit_args, result="success")
    return {
        "results": results, "count": len(results), "succeeded": succeeded, "failed": failed,
        "all_succeeded": failed == 0, "execution_ids": execution_ids,
        "target_workflow_id": target_workflow_id, "target_version_id": snapshot[0],
    }


# ---- ユーティリティ ----


async def node_now(config: dict, ctx: dict) -> dict:
    """現在日時。format（strftime）で整形した文字列と各要素を返す。"""
    from datetime import datetime

    fmt = str(config.get("format", "") or "%Y-%m-%d %H:%M:%S")
    now = datetime.now()
    try:
        text = now.strftime(fmt)
    except ValueError as e:
        raise NodeError(f"日時フォーマットが不正です: {e}")
    return {
        "text": text,
        "iso": now.isoformat(),
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "timestamp": int(now.timestamp()),
        "weekday": now.strftime("%a"),
    }


async def node_http_download(config: dict, ctx: dict) -> dict:
    """URL の内容をファイルへ保存する（許可ルート配下のみ、上限 500MB）。指定したパスへ、種類を問わず上書きする。
    取得は Web 収集の共通の保存（robots.txt の関所・各段の検査・失敗や取り消しで書きかけを残さない）。"""
    from app.files.service import FileAccessError, resolve
    from app.web_collector import save

    url = render_template(str(config.get("url", "")), ctx)
    if not url.startswith(("http://", "https://")):
        raise NodeError(f"不正な URL: {url}")
    raw_path = render_template(str(config.get("path", "")), ctx)
    try:
        dest = resolve(raw_path, must_exist=False)
    except FileAccessError as e:
        raise NodeError(f"保存先が不正です: {e}")
    real = dest.resolve() if dest.is_symlink() else dest       # リンクはそのまま残し、指している先へ書く（先も resolve が検査済み）
    try:
        saved = await save.save_url(url, real.parent, overwrite=real, max_bytes=500 * 1024 * 1024, policy=egress.configured_lan_policy(),
                                    timeout=min(float(config.get("timeout", 300)), 1800))
    except (egress.EgressRejected, ExternalResearchBlocked) as e:
        raise NodeError(f"ダウンロードしません: {e}") from e
    except save.SaveError as e:
        raise NodeError(str(e)) from e
    return {"path": str(dest), "bytes": saved.size, "url": url}


# ---- Web スクレイピング ----


def _extract_one(soup, selector: str, attr: str, multiple: bool) -> Any:
    """1 つの抽出器を適用して値を返す（multiple なら配列、単体なら先頭のみ）。"""
    elements = soup.select(selector) if selector else []

    def value_of(el) -> str:
        if attr == "text" or not attr:
            return el.get_text(" ", strip=True)
        if attr == "html":
            return el.decode_contents()
        return el.get(attr, "")

    values = [value_of(el) for el in elements]
    if multiple:
        return values
    return values[0] if values else ""


async def node_scrape(config: dict, ctx: dict) -> dict:
    """ページを取得して、セレクタで抜き出す（無ければ本文）。取得は Web 収集エンジンの共通の取得
    （内部のアドレスへ届かない・リダイレクトを各段で検査）。以前は follow_redirects で内部へも届いた。"""
    from bs4 import BeautifulSoup

    from app.web_collector import fetch

    url = render_template(str(config.get("url", "")), ctx)
    if not url.startswith(("http://", "https://")):
        raise NodeError(f"不正な URL: {url}")
    timeout = min(float(config.get("timeout", 30)), 120)
    page = await fetch.collect(url, timeout=timeout, keep_html=True, render="auto")
    if page["status"] not in ("success", "empty"):
        raise NodeError(page["error"] if page["status"] == "robots_denied" else f"取得失敗（{page['status']}）: {page['error'] or page['http_status']}")

    class _Resp:  # 以前の httpx の応答の代わり（status_code と text）
        status_code = page["http_status"]
        text = page.get("html") or page["markdown"]

    r = _Resp()
    soup = BeautifulSoup(r.text, "html.parser")

    # 複数抽出器（extractors）優先。無ければ単一 selector（後方互換）
    extractors = config.get("extractors")
    if isinstance(extractors, list) and extractors:
        out: dict[str, Any] = {"status_code": r.status_code}
        for ex in extractors:
            if not isinstance(ex, dict):
                continue
            name = str(ex.get("name") or "").strip()
            selector = str(ex.get("selector") or "").strip()
            if not name or not selector:
                continue
            out[name] = _extract_one(soup, selector, str(ex.get("attribute") or "text"), bool(ex.get("multiple")))
        return out

    selector = str(config.get("selector", "")).strip()
    attr = str(config.get("attribute", "")).strip()
    if not selector:
        return {"text": soup.get_text(" ", strip=True)[:20000], "status_code": r.status_code,
                "markdown": page["markdown"][:20000], "title": page["title"], "url": page["final_url"]}
    elements = soup.select(selector)
    results = [el.get(attr, "") if attr else el.get_text(" ", strip=True) for el in elements]
    return {"results": results, "count": len(results), "first": results[0] if results else "", "status_code": r.status_code}


# ---- OCR（tesseract） ----


_OCR_LANG = re.compile(r"[a-z]{3}(?:_[A-Za-z0-9]{1,16})?(?:\+[a-z]{3}(?:_[A-Za-z0-9]{1,16})?){0,5}")


async def node_ocr(config: dict, ctx: dict) -> dict:
    import shutil as _shutil

    from app.files.service import FileAccessError, resolve

    if not _shutil.which("tesseract"):
        from app.features import system_packages

        raise NodeError(f"tesseract が未インストールです。{system_packages.guide('system-ocr')}")
    path = render_template(str(config.get("path", "")), ctx)
    try:
        p = resolve(path)
    except (FileAccessError, FileNotFoundError) as e:
        raise NodeError(str(e))
    lang = str(config.get("lang", "jpn+eng")).strip()
    if not _OCR_LANG.fullmatch(lang):
        raise NodeError("OCR の言語は tesseract の言語コード（jpn・eng・jpn+eng など）だけ指定できます")

    def run() -> str:
        import subprocess

        r = subprocess.run(
            ["tesseract", str(p), "stdout", "-l", lang],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            raise NodeError(f"OCR 失敗: {r.stderr[:200]}")
        return r.stdout

    text = await asyncio.to_thread(run)
    return {"text": text.strip(), "chars": len(text)}


# ---- Wake-on-LAN ----


async def node_wol(config: dict, ctx: dict) -> dict:
    import socket

    mac = render_template(str(config.get("mac", "")), ctx).replace("-", "").replace(":", "").strip()
    if len(mac) != 12 or not re.fullmatch(r"[0-9a-fA-F]{12}", mac):
        raise NodeError(f"不正な MAC アドレス: {mac}")
    packet = b"\xff" * 6 + bytes.fromhex(mac) * 16
    broadcast = str(config.get("broadcast", "255.255.255.255"))
    port = int(config.get("port", 9))

    def send() -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(packet, (broadcast, port))

    await asyncio.to_thread(send)
    return {"sent": True, "mac": mac}


# ---- SSH / Git / C++ ビルド / Python 実行（コマンド実行系） ----
# これらは登録済みコマンド相当。shell=False の配列実行で、shell 文字列連結はしない。


# 本体だけが使う環境変数（DB の合言葉を含む URL）。ノードが動かすコマンドへは渡さない
_PRIVATE_ENV = frozenset({"CONTROL_DECK_DB_URL", "CONTROL_DECK_CANDIDATE_DB_URL"})


def _command_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _PRIVATE_ENV}


async def _run_command(argv: list[str], cwd: str | None, timeout: float, input_text: str | None = None, env: dict[str, str] | None = None) -> dict:
    def run() -> dict:
        import subprocess

        r = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd or None,
            input=input_text,
            env=_command_env() if env is None else env,
        )
        return {
            "exit_code": r.returncode,
            "stdout": r.stdout[-16000:],
            "stderr": r.stderr[-8000:],
            "ok": r.returncode == 0,
        }

    try:
        result = await asyncio.to_thread(run)
    except FileNotFoundError as e:
        raise NodeError(f"コマンドが見つかりません: {e}")
    except Exception as e:
        raise NodeError(f"実行失敗: {e}")
    if not result["ok"]:
        result["error"] = result["stderr"][:500] or f"exit {result['exit_code']}"
    return result


def _resolve_cwd(config: dict, ctx: dict) -> str | None:
    from app.files.service import FileAccessError, resolve

    raw = render_template(str(config.get("cwd", "")), ctx).strip()
    if not raw:
        return None
    try:
        return str(resolve(raw))
    except (FileAccessError, FileNotFoundError) as e:
        raise NodeError(f"作業ディレクトリが不正です: {e}")


async def node_ssh(config: dict, ctx: dict) -> dict:
    host = render_template(str(config.get("host", "")), ctx).strip()
    user = render_template(str(config.get("user", "")), ctx).strip()
    command = render_template(str(config.get("command", "")), ctx)
    if not host or not command:
        raise NodeError("host と command は必須です")
    if (not re.fullmatch(r"[A-Za-z0-9._@-]+", host) or (user and not re.fullmatch(r"[A-Za-z0-9._-]+", user))
            or host.startswith("-") or user.startswith("-")):
        raise NodeError("host / user に使用できない文字が含まれます")
    target = f"{user}@{host}" if user else host
    port = str(int(config.get("port", 22)))
    # 鍵認証・非対話（BatchMode）。パスワードは扱わない
    argv = [
        "ssh", "-p", port,
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
        target, "--", command,
    ]
    timeout = min(float(config.get("timeout", 120)), 600)
    return await _run_command(argv, None, timeout)


async def node_git(config: dict, ctx: dict) -> dict:
    """使ってよい引数の表と場所の検査は git_node、リポジトリの設定から命令を起こさせない守りは security/git_guard。"""
    from app.security import git_guard
    from app.workflows import git_node

    subcommand = str(config.get("subcommand", "status")).strip()
    if subcommand not in git_node.COMMANDS:
        raise NodeError(f"許可されていない git サブコマンド: {subcommand}")
    args = render_template(str(config.get("args", "")), ctx).strip()
    cwd = _resolve_cwd(config, ctx)
    try:
        argv = await asyncio.to_thread(git_node.prepare, subcommand, args, cwd)
    except git_node.Refused as exc:
        raise NodeError(str(exc)) from exc
    timeout = min(float(config.get("timeout", 120)), 600)
    out = await _run_command(argv, cwd, timeout, input_text="", env=git_guard.environment(_command_env()))
    note = await asyncio.to_thread(git_guard.skipped_hooks, cwd, subcommand, unverified="--no-verify" in argv or subcommand == "commit" and "-n" in argv)
    return {**out, "note": note}


async def node_cpp_build(config: dict, ctx: dict) -> dict:
    cwd = _resolve_cwd(config, ctx)
    system = config.get("system", "cmake")
    timeout = min(float(config.get("timeout", 600)), 1800)
    if system == "cmake":
        build_dir = render_template(str(config.get("build_dir", "build")), ctx) or "build"
        import shlex

        configure = await _run_command(["cmake", "-S", ".", "-B", build_dir, *shlex.split(str(config.get("cmake_args", "")))], cwd, timeout)
        if not configure["ok"]:
            return {"stage": "configure", **configure}
        build = await _run_command(["cmake", "--build", build_dir, "-j"], cwd, timeout)
        return {"stage": "build", **build}
    if system == "make":
        import shlex

        return await _run_command(["make", *shlex.split(str(config.get("make_args", "")))], cwd, timeout)
    raise NodeError(f"不明なビルドシステム: {system}")


async def node_python_exec(config: dict, ctx: dict) -> dict:
    """Python コード実行。任意コード実行のため設定で明示的に許可された場合のみ動作する。"""
    from app.config import get_config

    if not get_config().security.allow_arbitrary_commands:
        raise NodeError(
            "Python コード実行は無効です。config.yaml の security.allow_arbitrary_commands: true で許可してください"
        )
    from app.config import data_dir

    code = str(config.get("code", ""))
    stdin_text = render_template(str(config.get("stdin", "")), ctx)
    cwd = _resolve_cwd(config, ctx)
    python_bin = str(data_dir().parent) and None  # プレースホルダ回避
    import sys

    timeout = min(float(config.get("timeout", 120)), 600)
    # venv の python で -c 実行（配列引数、shell 経由なし）
    return await _run_command([sys.executable, "-I", "-c", code], cwd, timeout, input_text=stdin_text)


async def node_work_run(config: dict, ctx: dict) -> dict:
    """コマンド（1 行に 1 つ）を、配り方に従って機械で動かす。箱の中・作業場所の写しで動き、元のファイルは変わらない。

    コマンドが落ちたら ok=false（stop_on_failure なら、ここで失敗にする）。動かせなかったときは、いつも失敗にする。"""
    from app.work import uses
    from app.work.run import WorkError

    folder = _resolve_cwd(config, ctx)
    if folder is None:
        raise NodeError("作業ディレクトリ（git のフォルダ）を指定してください", code="WORK_NOT_STARTED", retryable=False)
    written = str(config.get("commands", ""))
    if re.search(r"\{\{\s*secrets\.", written):
        raise NodeError("コマンドへ鍵（secrets）は渡せません。記録と、動かす機械に残るためです", code="WORK_NOT_STARTED", retryable=False)
    commands = [line.strip() for line in render_template(written, ctx).splitlines() if line.strip()]
    try:
        ask = uses.asked({"commands": commands, "on": render_template(str(config.get("machine") or ""), ctx).strip(), "spread": str(config.get("spread") or ""),
                          "timeout": int(float(config.get("timeout") or 900))})
        out = await asyncio.to_thread(uses.shown, await uses.perform(Path(folder), ask, on_change=lambda report: report_progress(*uses.progress(report)[:3])))
    except (WorkError, ValueError) as exc:
        raise NodeError(str(exc), code="WORK_NOT_STARTED", retryable=False) from exc
    first = out["units"][0]
    out = {**out, "ok": out["state"] == "passed", "machines": "・".join(one["name"] for one in out["machines"] if one["done"]), "exit_code": first["exit_code"],
           "output": first["output"]}
    if out["state"] in ("error", "canceled"):
        raise NodeError(f"動かせませんでした: {first.get('reason') or first['command']}", code="WORK_NOT_RUN", details=out)
    if not out["ok"] and config.get("stop_on_failure") in (True, "true"):
        raise NodeError(f"{out['total']} 件のうち {out['failed']} 件が通りませんでした（{first['command'][:120]}: 終了コード {first['exit_code']}）",
                        code="WORK_FAILED", retryable=False, details=out)
    return out


# ---- RAG（埋め込み + SQLite ベクトルストア） ----


async def node_rag_build(config: dict, ctx: dict) -> dict:
    """RAG 取り込み。チャンク戦略はコレクション設定に従う（ナレッジ画面で設定）。
    存在しないコレクションは設定を引き継いで自動作成する。"""
    from app.workflows import rag

    collection = str(config.get("collection", "default"))
    text = render_template(str(config.get("text", "")), ctx)
    if not text.strip() and config.get("path"):
        from app.files.service import FileAccessError, read_text

        try:
            text = read_text(render_template(str(config["path"]), ctx))
        except (FileAccessError, FileNotFoundError, OSError) as e:
            raise NodeError(str(e))
    # ノード側でチャンク戦略を上書き指定できる（コレクション設定へ反映）
    override: dict = {}
    for k in ("strategy", "size", "overlap", "parent_mode", "parent_size", "search_mode"):
        if config.get(k) not in (None, ""):
            override[k] = config[k]
    override["embed_base_url"] = str(config.get("base_url", default_llm_url()))
    override["embed_model"] = str(config.get("embed_model", "nomic-embed-text"))
    try:
        if not rag.collection_exists(collection):
            rag.create_collection(collection, override)
        return await rag.add_document(
            collection=collection,
            text=text,
            source=render_template(str(config.get("source", "workflow")), ctx),
            api_key=str(config.get("api_key", "")),
            config_override=override,
            reset=bool(config.get("reset")),
            kind="workflow",
        )
    except rag.RagError as e:
        raise NodeError(f"RAG 構築失敗: {e}")


async def node_rag_query(config: dict, ctx: dict) -> dict:
    """RAG 検索。検索方式（vector/fulltext/hybrid）を選択できる（空はコレクション設定）。"""
    from app.workflows import rag

    question = render_template(str(config.get("question", "")), ctx)
    if not question.strip():
        raise NodeError("質問が空です")
    mode = str(config.get("search_mode", "") or "") or None
    hyde = bool(config.get("hyde"))
    try:
        mq = int(config.get("multi_query", 0) or 0)
    except (TypeError, ValueError):
        mq = 0
    collection_name = str(config.get("collection", "default"))
    result = await _rag_query_run(config, question, mode, hyde, mq)
    from app.knowledge import protection
    from app.knowledge import access_gate

    if access_gate.is_protected_collection(collection_name):
        # 守るデータの印。後ろの LLM ノード・エージェントはローカルだけに限る（ctx_protected）
        result = {**result, "protected": True}
    return result


async def _rag_query_run(config: dict, question: str, mode, hyde: bool, mq: int) -> dict:
    from app.workflows import rag

    try:
        if hyde or mq:
            return await rag.search_enhanced(
                collection=str(config.get("collection", "default")),
                question=question, top_k=int(config.get("top_k", 4)),
                api_key=str(config.get("api_key", "")), mode_override=mode,
                hyde=hyde, multi_query=mq,
                llm_base_url=str(config.get("llm_base_url", default_llm_url())),
                llm_model=str(config.get("llm_model", "llama3.2")),
            )
        return await rag.search(
            collection=str(config.get("collection", "default")),
            question=question,
            top_k=int(config.get("top_k", 4)),
            api_key=str(config.get("api_key", "")),
            mode_override=mode,
        )
    except rag.RagError as e:
        raise NodeError(f"RAG 検索失敗: {e}")


# ---- Web 検索（SearXNG / DuckDuckGo）: Deep Search フローの部品 ----


async def node_web_search(config: dict, ctx: dict) -> dict:
    """Web 検索結果（タイトル/URL/スニペット）を返す。ワークフローで組み合わせやすい部品。

    engine: searxng（自前/公開インスタンス, JSON API）/ duckduckgo（キー不要 HTML）
    結果の url は web.scrape / http.download と繋いで本文取得できる。
    """
    query = render_template(str(config.get("query", "")), ctx).strip()
    if not query:
        raise NodeError("検索クエリが空です")
    engine = str(config.get("engine", "duckduckgo"))
    limit = max(1, min(int(config.get("max_results", 8) or 8), 30))
    # 検索の実体（SearXNG・DuckDuckGo）は research_tools.engine_search に 1 つだけ置く（オフライン調査の遮断もそこ）
    from app.workflows import research_tools

    try:
        results = await research_tools.engine_search(
            engine, query, limit,
            searxng_url=render_template(str(config.get("searxng_url", "")), ctx) if engine == "searxng" else "",
            categories=str(config.get("categories", "") or "").strip(),
            time_range=str(config.get("time_range") or ""), pageno=int(config.get("pageno") or 1),
            engines=str(config.get("engines") or "").strip())
    except research_tools.SearchEngineError as e:
        raise NodeError(str(e))

    urls = [x["url"] for x in results if x["url"]]
    combined = "\n\n".join(f"# {x['title']}\n{x['snippet']}\n{x['url']}" for x in results)
    return {"results": results, "urls": urls, "count": len(results), "text": combined,
            "first_url": urls[0] if urls else ""}


# ---- Deep Research（反復探索エージェント。手軽な一括実行用） ----


async def node_deep_research(config: dict, ctx: dict) -> dict:
    """AIアシスタントと同じ反復Deep Researchエンジンをワークフローから実行する。"""
    from app.workflows import chat_router, research_budget, research_levels

    topic = render_template(str(config.get("topic", "")), ctx).strip()
    if not topic:
        raise NodeError("調査テーマが空です")
    aliases = {"arxiv": "academic", "crossref": "academic", "local": "local_code"}
    source_types = [
        aliases.get(value.strip(), value.strip())
        for value in str(config.get("sources") or "web,academic,github,direct").split(",")
        if value.strip()
    ]

    def integer(key: str) -> int:
        try:
            return int(config.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    # depth は前の版の設定。保存済みの Workflow はそのまま動く
    choice = research_levels.read_report(**{key: str(config.get(key) or "") for key in ("level", "shape", "depth")})
    body = chat_router.SearchBody(
        query=topic, mode="deep", level=choice.level, shape=choice.shape,
        engine=str(config.get("web_engine") or "searxng"),
        searxng_url=str(config.get("searxng_url") or ""),
        categories=str(config.get("categories") or "general,science,news"),
        base_url=str(config.get("llm_base_url") or default_llm_url()),
        model=str(config.get("llm_model") or "llama3.2"),
        api_key=render_template(str(config.get("api_key") or ""), ctx),
        source_types=source_types,
        rag_collection=str(config.get("collection") or ""),
        local_project_path=render_template(str(config.get("project_path") or ""), ctx),
        max_rounds=integer("max_rounds"), max_search_calls=integer("max_search_calls"),
        max_evidence_chars=integer("max_evidence_chars"),
    )
    rounds = body.max_rounds or research_budget.choose(*choice, local=set(source_types) <= set(chat_router.OFFLINE_SOURCES)).rounds
    try:
        result = await chat_router._deep_search(
            body,
            progress=lambda phase, label, round_number, details: report_progress(
                label, round_number, rounds,
            ),
        )
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        raise NodeError(str(detail or exc)) from exc
    sources = result.get("sources", [])
    from app.workflows.research_verify import save_deep_result

    saved = await asyncio.to_thread(save_deep_result, topic, result, created_by="workflow",
                                    local_sources=bool(body.rag_collection) or bool({"knowledge", "local_code"} & set(source_types)))
    return {
        **result,
        **({"research_ref": saved["ref"]} if saved and saved.get("ref") else {}),
        "findings": sources,
        "count": len(sources),
        "sources_used": source_types,
    }


# ---- 外部検索（論文 / 文献 / 特許 / 市場調査 を統合） ----


async def node_academic_search(config: dict, ctx: dict) -> dict:
    """論文・文献・特許・市場情報をソース選択で検索する。RAG 取り込みや要約に渡せる。

    source: arxiv(論文) / crossref(文献) / patent(特許・要APIキー) / market(SEC EDGAR)
    """
    from app.workflows import external_search as ext

    source = str(config.get("source", "arxiv"))
    query = render_template(str(config.get("query", "")), ctx).strip()
    if not query:
        raise NodeError("検索クエリが空です")
    limit = int(config.get("max_results", 10) or 10)
    try:
        if source == "all":
            fed = await ext.federated(query, limit)
            results = fed["results"]
            combined = "\n\n".join(f"# {x['title']} ({x.get('source','')})\n{x.get('snippet','')}\n{x.get('url','')}" for x in results)
            return {"results": results, "count": len(results), "text": combined, "source": "all", "errors": fed["errors"]}
        results = await ext.search(source, query, limit, api_key=str(config.get("api_key", "")))
    except ext.SearchError as e:
        raise NodeError(str(e))
    combined = "\n\n".join(
        f"# {x['title']}\n{x.get('snippet','')}\n{x.get('url','')}" for x in results
    )
    return {"results": results, "count": len(results), "text": combined, "source": source}


# ---- データベース操作 ----

_DDL_DML_RE = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|WITH|PRAGMA|REPLACE)\b", re.IGNORECASE)


def _sqlite_url(raw: str, query: dict[str, str] | None = None):
    """SQLite のファイルを Files の決まりで確かめ、確かめた場所だけを指す URL を作る。

    文字列をつないで URL にすると、名前の中の ``?`` より後ろが設定として読まれ、確かめたのと別のファイルが開く。``file:`` の書き方も同じ。"""
    from urllib.parse import quote, unquote_to_bytes

    from sqlalchemy.engine import URL

    from app.files.service import FileAccessError, resolve

    options = {key: value for key, value in (query or {}).items() if key in ("mode", "cache", "immutable")}
    path = raw
    if raw[:5].lower() == "file:":
        path, _, inline = raw[5:].partition("#")[0].partition("?")
        if inline:
            raise NodeError("DB パスが不正です: file: の後ろの ? は、接続 URL の設定として書いてください")
        path = os.fsdecode(unquote_to_bytes(path))
        if path.startswith("//"):
            host, _, path = path[2:].partition("/")
            if host not in ("", "localhost"):
                raise NodeError("DB パスが不正です: file: に機械の名前は書けません")
            path = "/" + path
    if path in ("", ":memory:"):
        return URL.create("sqlite", database=":memory:")
    try:
        real = resolve(path, must_exist=False)
        real = real.resolve() if real.is_symlink() else real
    except (FileAccessError, OSError, ValueError) as e:
        raise NodeError(f"DB パスが不正です: {e}")
    if not options:
        return URL.create("sqlite", database=str(real))
    return URL.create("sqlite", database="file:" + quote(str(real)), query={**options, "uri": "true"})


def _db_url(raw: str):
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        url = make_url(raw)
    except (ArgumentError, ValueError) as e:
        raise NodeError(f"接続 URL が不正です: {type(e).__name__}")
    if url.drivername.lower().partition("+")[0] != "sqlite":
        return url
    if url.host:
        raise NodeError("接続 URL が不正です: sqlite は sqlite:////絶対パス の形で書いてください")
    return _sqlite_url(url.database or "", {key: value if isinstance(value, str) else value[-1] for key, value in url.query.items()})


async def node_db_query(config: dict, ctx: dict) -> dict:
    """SQLite（許可ルート配下のファイル）または任意 SQLAlchemy URL に対して SQL を実行する。"""
    from sqlalchemy import create_engine, text as sql_text

    engine_kind = config.get("engine", "sqlite")
    sql = render_template(str(config.get("query", "")), ctx).strip()
    if not sql:
        raise NodeError("SQL が空です")
    if not _DDL_DML_RE.match(sql):
        raise NodeError("先頭が SELECT/INSERT/UPDATE/DELETE/CREATE 等でない SQL は実行できません")

    if engine_kind == "sqlite":
        raw = render_template(str(config.get("path", "")), ctx)
        if not raw.startswith(("/", "~")):
            raise NodeError("DB パスが不正です: 絶対パスで指定してください")
        url = _sqlite_url(raw)
    else:
        url = render_template(str(config.get("url", "")), ctx).strip()
        if not url:
            raise NodeError("接続 URL が空です")
        url = _db_url(url)

    params_raw = config.get("params")
    params: dict = {}
    if isinstance(params_raw, str) and params_raw.strip():
        try:
            params = json.loads(render_template(params_raw, ctx))
        except json.JSONDecodeError as e:
            raise NodeError(f"パラメータ JSON が不正です: {e}")
    elif isinstance(params_raw, dict):
        params = params_raw

    def run() -> dict:
        eng = create_engine(url)
        try:
            with eng.begin() as conn:
                result = conn.execute(sql_text(sql), params)
                if result.returns_rows:
                    rows = [dict(r._mapping) for r in result.fetchmany(500)]
                    return {"rows": rows, "row_count": len(rows), "columns": list(result.keys())}
                return {"rows": [], "row_count": result.rowcount, "affected": result.rowcount}
        finally:
            eng.dispose()

    try:
        return await asyncio.to_thread(run)
    except Exception as e:
        raise NodeError(f"DB エラー: {type(e).__name__}: {str(e)[:300]}")


# ---- ブラウザ操作（Playwright があれば） ----


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


async def node_browser(config: dict, ctx: dict) -> dict:
    """ブラウザ操作。Web 収集の共通のブラウザ（この PC の Chrome・使い捨てのプロファイル・全通信を検査する中継）で開く。
    以前は Playwright を直接起動し、接続先の制限が無かった（docs/PLAN-web-collector.md W2）。"""
    from app.web_collector import browser as web_browser
    from app.web_collector import robots

    url = render_template(str(config.get("url", "")), ctx)
    if not url.startswith(("http://", "https://")):
        raise NodeError(f"不正な URL: {url}")
    action = config.get("action", "content")
    selector = str(config.get("selector", "")).strip()
    timeout = min(float(config.get("timeout", 60)), 180)
    try:
        allowed, reason = await robots.check(url)       # 断られたページのために Chrome を起動しない（移った先は session の関所が見る）
        if not allowed:
            raise NodeError(reason)
        # 画面写真のときだけ画像を取る。それ以外は画像・動画・フォントを取らない
        async with web_browser.session(timeout_s=timeout + 10, block_resources=action != "screenshot") as sess:
            page = sess.page

            def stop_if_refused() -> None:      # 開く途中・開いた後に、断っているページへ移ろうとした（取りに行く前に止めてある）
                if sess.refusal:
                    raise NodeError(sess.refusal)
            try:
                await page.goto(url, timeout=int(timeout * 1000), wait_until="domcontentloaded")
            except Exception as e:  # noqa: BLE001
                stop_if_refused()
                if sess.proxy.rejected:
                    raise NodeError(f"ブラウザで開けない URL です: {sess.proxy.rejected[0].reason}")
                raise
            output: dict = {"url": url, "title": await page.title()}
            stop_if_refused()
            if action == "screenshot":
                from app.files.service import resolve

                out_path = render_template(str(config.get("output_path", "")), ctx)
                dest = resolve(out_path, must_exist=False)
                kind = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}.get(dest.suffix.lower())
                if kind is None:
                    raise NodeError("画面写真の保存先は .png・.jpg・.webp のファイルにしてください")
                shot = await page.screenshot(type=kind, full_page=bool(config.get("full_page")))
                output["screenshot"] = str(dest)
            elif action == "text" and selector:
                el = await page.query_selector(selector)
                output["text"] = (await el.inner_text()) if el else ""
            else:
                output["content"] = (await page.content())[:20000]
            stop_if_refused()
            if action == "screenshot":      # 断られていないと分かってから書く（断られたときに、前のファイルを上書きしない）
                await asyncio.to_thread(_write_file, dest, shot)
            return output
    except NodeError:
        raise
    except (egress.EgressRejected, ExternalResearchBlocked) as e:
        raise NodeError(f"ブラウザで開けない URL です: {e}")
    except web_browser.BrowserError as e:
        raise NodeError(str(e))
    except Exception as e:
        raise NodeError(f"ブラウザ操作失敗: {type(e).__name__}: {e}")


NODE_EXECUTORS = {
    "trigger": node_trigger,
    "signal.display": node_signal_display,
    "output.render": node_output_render,
    "flow.return": node_flow_return,
    "flow.error": node_flow_error,
    "flow.note": node_flow_note,
    "test.assert": node_test_assert,
    "app.start": node_app_start,
    "app.stop": node_app_stop,
    "app.restart": node_app_restart,
    "app.status": node_app_status,
    "http.request": node_http_request,
    "condition.if": node_condition,
    "human.approval": node_human_approval,
    "human.form": node_human_form,
    "control.merge": node_control_merge,
    "util.wait": node_wait,
    "control.delay": node_control_delay,
    "notify.webhook": node_webhook,
    "file.exists": node_file_exists,
    # v2 追加
    "var.set": node_set_variable,
    "string.op": node_string_op,
    "data.transform": node_data_transform,
    "data.template": node_data_template,
    "data.filter": node_data_filter,
    "data.aggregate": node_data_aggregate,
    "data.batch": node_data_batch,
    "data.queue": node_data_queue,
    "data.cache": node_data_cache,
    "data.state": node_data_state,
    "event.emit": node_event_emit,
    "text.markdown": node_markdown,
    "file.read": node_file_read,
    "file.write": node_file_write,
    "file.op": node_file_op,
    "file.glob": node_file_glob,
    "llm.chat": node_llm,
    "ai.route": node_ai_route,
    "ai.utility": node_ai_utility,
    "util.now": node_now,
    "http.download": node_http_download,
    "web.scrape": node_scrape,
    "media.ocr": node_ocr,
    "net.wol": node_wol,
    "cmd.ssh": node_ssh,
    "cmd.git": node_git,
    "cmd.cpp_build": node_cpp_build,
    "cmd.python": node_python_exec,
    "work.run": node_work_run,
    "web.browser": node_browser,
    "rag.build": node_rag_build,
    "rag.query": node_rag_query,
    "academic.search": node_academic_search,
    "web.search": node_web_search,
    "research.deep": node_deep_research,
    "db.query": node_db_query,
    "flow.call": node_flow_call,
    "flow.map": node_flow_map,
    "control.try": node_control_try,
    "control.rate_limit": node_control_rate_limit,
    "control.circuit_breaker": node_control_circuit_breaker,
}

# ノードごとの既定タイムアウト（秒）
NODE_TIMEOUTS = {
    "util.wait": 3700,
    "http.request": 320,
    "http.download": 1830,
    "llm.chat": 620,
    "ai.route": 15,
    "ai.utility": 320,
    "web.scrape": 130,
    "media.ocr": 130,
    "cmd.ssh": 620,
    "cmd.git": 620,
    "cmd.cpp_build": 1820,
    "cmd.python": 620,
    "work.run": 6 * 3600 + 600,
    "web.browser": 190,
    "rag.build": 620,
    "rag.query": 320,
    "academic.search": 60,
    "web.search": 60,
    "research.deep": 1800,
    "db.query": 320,
    "flow.call": 3660,
    "flow.map": 7200,
    "control.rate_limit": 3700,
}

# Optional integrationはfeature有効時だけexecutorへ登録する。通常起動ではimportもしない。
from app.features.registry import follow_switch as _follow_switch


def _code_agent(enabled: bool) -> None:
    if not enabled:
        NODE_EXECUTORS.pop("code.agent", None)
        return
    from app.integrations.opencode.node import node_code_agent

    NODE_EXECUTORS["code.agent"] = node_code_agent
    NODE_TIMEOUTS["code.agent"] = 3660


_follow_switch("opencode-v2", _code_agent)

DEFAULT_NODE_TIMEOUT = 120
