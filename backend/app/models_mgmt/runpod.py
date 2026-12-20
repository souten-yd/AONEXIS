"""RunPod（外部の GPU）の管理: 鍵・費用の守り・Serverless の endpoint と Pod の一覧と操作。

設計: ~/ControlDeck-評価/2026-12-03-分散の掲示板とスキルの台帳の最終計画.md の 3.5 節（利用者の決定 2026-12-03）。
- **役: 公開の重みのローカル LLM の推論だけ**。RunPod は必ず trust=external（昇格させない。nodes.effective_trust）。
  守る資料・秘密の区分は手元のノードだけへ振るので RunPod へは渡らない（node_router.plan_sync・gateway の指紋の関所）。
- **通信は家から始めるだけ**。宛先は api.runpod.io（管理の API）と api.runpod.ai（推論・health）だけ。egress の検査つき。
- 鍵は暗号化して data/runpod.json（0600）に保存。画面にも API にも返さない（「設定済み」だけ）。ログ・監査・診断へ出さない。
- 使う RunPod の API（公式 https://docs.runpod.io/api-reference-v2/overview.md ・認証は `Authorization: Bearer <key>`）:
  GET /v2/billing/balance（残高・接続の確認）／GET /v2/serverless（endpoint 一覧。env からモデル名を読む）／
  GET /v2/pods・POST /v2/pods/{id}/action（start・stop）／GET /v2/billing/serverless・/v2/billing/pods（今日の使用額）／
  GET https://api.runpod.ai/v2/{id}/health（worker 数と待ち。worker を起こさない）。
- 推論の口 `https://api.runpod.ai/v2/<id>/openai/v1` は Serverless の worker を起こして課金される。**健康確認では叩かない**
  （health だけ）。モデルの一覧は endpoint の env（OPENAI_SERVED_MODEL_NAME_OVERRIDE・MODEL_NAME）から読み、
  `/v1/models` で確かめるのは利用者の明示の操作（冷えた起動 1 回）だけ。
- 費用の守り: 1 日の上限（既定は未設定＝何も起動させない）。使用額は RunPod の API（今日の分）。上限に達したら新しい要求を断り、
  ControlDeck が起動した Pod を止める。使わない Pod（ControlDeck が起動したもの）は idle_stop_min 分で自動停止。
- 冷えた起動: 要求は worker が起きるまで待って流す（エラーにしない）。待つ上限は cold_start_wait_s。待つ間 node は「起動中」。
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import Any

import httpx

from app.config import data_dir
from app.jsonfile import write_json

logger = logging.getLogger("control_deck.models.runpod")
_audit_log = logging.getLogger("control_deck.audit")

PROVIDER = "runpod"
API_BASE = "https://api.runpod.io"
AI_BASE = "https://api.runpod.ai"
NODE_PREFIX = "runpod-"
_ENDPOINT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_BASE_URL_RE = re.compile(r"^https://api\.runpod\.ai/v2/[A-Za-z0-9][A-Za-z0-9_-]{0,63}/openai/v1$")
# Pod の中継（vLLM の Pod）。ホスト名は「ControlDeck が作った Pod の id（created に記録のある物）＋ポート」の形だけ。任意のホストへは広げない
_PROXY_URL_RE = re.compile(r"^https://([A-Za-z0-9][A-Za-z0-9_-]{0,63})-(\d{2,5})\.proxy\.runpod\.net/v1$")
POD_NODE_PREFIX = NODE_PREFIX + "pod-"
POD_SERVE_PORT = 8000
DEFAULT_IDLE_STOP_MIN = 15
DEFAULT_COLD_WAIT_S = 300
DEFAULT_MAX_PODS = 1
DEFAULT_DELETE_STOPPED_H = 24
CREATED_PREFIX = "cd-"           # ControlDeck が作った物の印（名前の先頭）。削除・自動停止はこの印と記録のある物だけ
GUARD_INTERVAL_S = 60.0
SYNC_INTERVAL_S = 300.0
SPEND_STALE_S = 180.0
NEED_LIMIT = "1 日の上限を決めてください（RunPod は上限が決まるまで使えません）"

_lock = threading.RLock()
_transport: Any = None          # 試験用: httpx.MockTransport を差し込む（実際の RunPod へは呼ばない）
_spend: dict[str, Any] = {"at": 0.0, "total": 0.0, "by_endpoint": {}, "by_pod": {}}
_extra: dict[str, Any] = {"at": 0.0, "month_key": "", "month": None, "storage_per_hr": None, "by_volume": {}}
_balance_cache: dict[str, Any] = {"at": 0.0, "value": None}
_blocked_day = {"day": "", "stopped": False}
_touch: dict[str, float] = {}
_warming: dict[str, int] = {}
_last_sync = {"at": 0.0}


class RunpodError(ValueError):
    pass


# ---- 保存（data/runpod.json・鍵は暗号化） ----

def _path():
    return data_dir() / "runpod.json"


def _load() -> dict:
    import json

    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    write_json(_path(), data, make_parents=True)


def _num(value: Any, low: float, high: float, default: float | None) -> float | None:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return default


def api_key() -> str:
    from app.security.crypto import decrypt_text

    token = str(_load().get("key") or "")
    if not token:
        return ""
    try:
        return decrypt_text(token)
    except Exception:  # noqa: BLE001 - 復号できなければ鍵なし
        return ""


def settings() -> dict:
    """設定（鍵の値は含めない）。"""
    data = _load()
    limit = _num(data.get("daily_limit_usd"), 0.0, 100000.0, None)
    return {
        "key_set": bool(data.get("key")),
        "daily_limit_usd": limit if limit and limit > 0 else None,
        "idle_stop_min": int(_num(data.get("idle_stop_min"), 1, 1440, DEFAULT_IDLE_STOP_MIN) or DEFAULT_IDLE_STOP_MIN),
        "cold_start_wait_s": int(_num(data.get("cold_start_wait_s"), 30, 1800, DEFAULT_COLD_WAIT_S) or DEFAULT_COLD_WAIT_S),
        "max_pods": int(_num(data.get("max_pods"), 0, 20, DEFAULT_MAX_PODS) if data.get("max_pods") is not None else DEFAULT_MAX_PODS),
        "delete_stopped_after_h": int(_num(data.get("delete_stopped_after_h"), 0, 720, DEFAULT_DELETE_STOPPED_H)
                                      if data.get("delete_stopped_after_h") is not None else DEFAULT_DELETE_STOPPED_H),
        "auto_enabled": bool(data.get("auto_enabled", True)),
        "engines_enabled": bool(data.get("engines_enabled", False)),      # Strata・Maya の行（試作・既定は使わない）
    }


def update_settings(*, api_key_value: str | None = None, clear_key: bool = False, daily_limit_usd: Any = "keep",
                    idle_stop_min: Any = None, cold_start_wait_s: Any = None, max_pods: Any = None,
                    delete_stopped_after_h: Any = None, auto_enabled: Any = None,
                    engines_enabled: Any = None) -> tuple[dict, list[str]]:
    """設定を更新する。変えた項目の名前を返す（鍵の値は返さない・残さない）。"""
    from app.security.crypto import encrypt_text

    changed: list[str] = []
    with _lock:
        data = _load()
        if clear_key:
            data["key"] = ""
            changed.append("key")
        elif api_key_value:
            text = api_key_value.strip()
            if len(text) < 8 or re.search(r"\s", text):
                raise RunpodError("API キーの形が正しくありません")
            data["key"] = encrypt_text(text)
            changed.append("key")
        if daily_limit_usd != "keep":
            if daily_limit_usd in (None, "", 0):
                data["daily_limit_usd"] = None
            else:
                value = _num(daily_limit_usd, 0.01, 100000.0, None)
                if value is None:
                    raise RunpodError("1 日の上限は 0.01〜100000 ドルで指定してください")
                data["daily_limit_usd"] = round(value, 2)
            changed.append("daily_limit_usd")
        if idle_stop_min is not None:
            data["idle_stop_min"] = int(_num(idle_stop_min, 1, 1440, DEFAULT_IDLE_STOP_MIN) or DEFAULT_IDLE_STOP_MIN)
            changed.append("idle_stop_min")
        if cold_start_wait_s is not None:
            data["cold_start_wait_s"] = int(_num(cold_start_wait_s, 30, 1800, DEFAULT_COLD_WAIT_S) or DEFAULT_COLD_WAIT_S)
            changed.append("cold_start_wait_s")
        if max_pods is not None:
            data["max_pods"] = int(_num(max_pods, 0, 20, DEFAULT_MAX_PODS) or 0)
            changed.append("max_pods")
        if delete_stopped_after_h is not None:
            data["delete_stopped_after_h"] = int(_num(delete_stopped_after_h, 0, 720, DEFAULT_DELETE_STOPPED_H) or 0)
            changed.append("delete_stopped_after_h")
        if auto_enabled is not None:
            data["auto_enabled"] = bool(auto_enabled)
            changed.append("auto_enabled")
        if engines_enabled is not None:
            data["engines_enabled"] = bool(engines_enabled)
            changed.append("engines_enabled")
        _save(data)
    if "key" in changed:
        _spend.update(at=0.0)
    return settings(), changed


def _managed_pods() -> dict:
    pods = _load().get("managed_pods")
    return pods if isinstance(pods, dict) else {}


def _remember_pod(pod_id: str, managed: bool) -> None:
    with _lock:
        data = _load()
        pods = dict(_managed_pods())
        if managed:
            pods[pod_id] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        else:
            pods.pop(pod_id, None)
        data["managed_pods"] = pods
        _save(data)


def created_items() -> dict:
    """ControlDeck が作った物（{id: {kind, name, at, auto, ...}}）。削除と自動停止はここにある物だけ。"""
    items = _load().get("created")
    return items if isinstance(items, dict) else {}


def is_created(item_id: str) -> bool:
    return item_id in created_items()


def remember_created(item_id: str, kind: str, name: str, **extra: Any) -> None:
    with _lock:
        data = _load()
        items = dict(created_items())
        items[item_id] = {"kind": kind, "name": name, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}
        data["created"] = items
        _save(data)
    if kind == "pod":
        _remember_pod(item_id, True)


def forget_created(item_id: str) -> None:
    with _lock:
        data = _load()
        items = dict(created_items())
        items.pop(item_id, None)
        data["created"] = items
        _save(data)
    _remember_pod(item_id, False)
    forget_pod_key(item_id)


def update_created(item_id: str, **fields: Any) -> None:
    with _lock:
        data = _load()
        items = dict(created_items())
        if item_id in items:
            items[item_id] = {**items[item_id], **fields}
            data["created"] = items
            _save(data)


def auto_log_add(what: str, why: str, usd: float | None = None) -> None:
    """お任せの自動操作の記録（何を・なぜ・いくら）。画面の要約が読む。新しい順に 50 件まで。"""
    with _lock:
        data = _load()
        log = list(data.get("auto_log") or [])
        log.insert(0, {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "what": what[:200], "why": why[:300],
                       "usd": round(usd, 4) if usd is not None else None})
        data["auto_log"] = log[:50]
        _save(data)
    _audit_log.info("audit action=runpod.auto what=%s", what[:120])


def auto_log() -> list[dict]:
    log = _load().get("auto_log")
    return log if isinstance(log, list) else []


# ---- 費用の守り（同期。要求ごとに引かれるので RunPod へは問い合わせない・キャッシュだけを読む） ----

def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())     # RunPod の日の区切り（UTC）


def spend_today() -> float:
    return float(_spend["total"]) if _spend.get("day") == _today() else 0.0


def block_reason() -> str:
    """使えない理由（空なら使える）。鍵が無い・上限が未設定・上限に達した・使用額が長く読めない。"""
    cfg = settings()
    if not cfg["key_set"]:
        return "RunPod の API キーが設定されていません"
    if cfg["daily_limit_usd"] is None:
        return NEED_LIMIT
    if _spend.get("day") == _today() and spend_today() >= cfg["daily_limit_usd"]:
        return f"今日の使用額が上限（{cfg['daily_limit_usd']:.2f} ドル）に達しました（UTC の翌日に戻ります）"
    return ""


def allowed() -> bool:
    return not block_reason()


def is_runpod_node(node: dict) -> bool:
    return node.get("provider") == PROVIDER


def pod_proxy_url(pod_id: str, port: int = POD_SERVE_PORT) -> str:
    """Pod の中継の URL（https://{podId}-{port}.proxy.runpod.net/v1）。ControlDeck が作った Pod の id だけ。"""
    if not _ENDPOINT_ID_RE.match(str(pod_id or "")) or not is_created_pod(pod_id):
        raise ValueError("RunPod の宛先が正しくありません（AONEXIS が作った Pod の id ではありません）")
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("RunPod の宛先が正しくありません（ポートが範囲外です）")
    return f"https://{pod_id}-{port}.proxy.runpod.net/v1"


def node_base_url(node: dict) -> str:
    """推論ノードの宛先の検査。api.runpod.ai の endpoint か、記録のある Pod の中継だけ。ほかは断る（保存された値も毎回確かめる）。"""
    url = str(node.get("base_url") or "")
    if _BASE_URL_RE.match(url):
        return url
    match = _PROXY_URL_RE.match(url)
    if match and node.get("pod_id") == match.group(1) and is_created_pod(match.group(1)):
        return url
    raise ValueError("RunPod の宛先が正しくありません")


def is_created_pod(pod_id: str) -> bool:
    rec = created_items().get(pod_id)
    return isinstance(rec, dict) and rec.get("kind") == "pod"


# ---- Pod ごとの推論の鍵（vLLM の --api-key。Pod ごとに新しい乱数・暗号化して保存・ControlDeck の鍵とは別） ----

def new_pod_key() -> str:
    import secrets

    return "pk-" + secrets.token_urlsafe(32)


def set_pod_key(pod_id: str, key: str) -> None:
    from app.security.crypto import encrypt_text

    with _lock:
        data = _load()
        keys = dict(data.get("pod_keys") if isinstance(data.get("pod_keys"), dict) else {})
        keys[pod_id] = encrypt_text(key)
        data["pod_keys"] = keys
        _save(data)


def pod_key(pod_id: str) -> str:
    from app.security.crypto import decrypt_text

    keys = _load().get("pod_keys")
    token = str(keys.get(pod_id) or "") if isinstance(keys, dict) else ""
    if not token:
        return ""
    try:
        return decrypt_text(token)
    except Exception:  # noqa: BLE001 - 復号できなければ鍵なし（鍵なしでは送らない）
        return ""


def forget_pod_key(pod_id: str) -> None:
    with _lock:
        data = _load()
        keys = data.get("pod_keys")
        if isinstance(keys, dict) and pod_id in keys:
            keys = dict(keys)
            keys.pop(pod_id, None)
            data["pod_keys"] = keys
            _save(data)


# ---- 「RunPod で動かす」と登録したモデル（目録の印）・要求の区分 ----

def eval_log_add(rec: dict) -> None:
    """「試しに動かす」の結果の履歴（新しい順・50 件まで。鍵・本文は入れない）。"""
    with _lock:
        data = _load()
        data["evals"] = ([rec] + [e for e in (data.get("evals") or []) if isinstance(e, dict)])[:50]
        _save(data)


def eval_log() -> list[dict]:
    items = _load().get("evals")
    return [e for e in items if isinstance(e, dict)] if isinstance(items, list) else []


def run_models() -> list[str]:
    models = _load().get("run_models")
    return [str(m) for m in models] if isinstance(models, list) else []


def set_run_model(model: str, on: bool) -> list[str]:
    """モデルに「RunPod で動かす」の印を付ける・外す（Hugging Face の「組織/名前」の形だけ）。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}", model or ""):
        raise RunpodError("モデル名は Hugging Face の「組織/名前」の形で渡してください")
    with _lock:
        data = _load()
        models = [m for m in run_models() if m != model]
        if on:
            models.append(model)
        data["run_models"] = sorted(models)[:200]
        _save(data)
    return run_models()


def is_run_model(model: str) -> bool:
    return bool(model) and model in run_models()


def runpod_models() -> set[str]:
    """RunPod の node が持つモデル名（閉じたチーム・守る資料の関所が「外の GPU」と見分けるのに使う）。"""
    from app.models_mgmt import nodes

    out: set[str] = set()
    for node in nodes.list_nodes():
        if is_runpod_node(node):
            out.update(str(m) for m in node.get("models") or [])
    return out


def is_runpod_model(model: str) -> bool:
    return bool(model) and model in runpod_models()


def mark_warming(node: dict, on: bool) -> None:
    with _lock:
        count = _warming.get(node["id"], 0) + (1 if on else -1)
        if count > 0:
            _warming[node["id"]] = count
        else:
            _warming.pop(node["id"], None)


def is_warming(node_id: str) -> bool:
    return _warming.get(node_id, 0) > 0


def touch_pod(pod_id: str) -> None:
    _touch[pod_id] = time.time()


def pod_id_of(node: dict) -> str:
    return str(node.get("pod_id") or "") if node.get("provider") == PROVIDER else ""


def requires_class(node: dict) -> bool:
    """この外部ノードを使うのに、要求が「送ってよい区分」を自分で名乗っている必要があるか。
    RunPod のノードは全部（endpoint・Pod・手で作った物も）必要。外部の機械は「分からない区分は断る」に例外を作らない。"""
    return node.get("provider") == PROVIDER


# ---- 通信（api.runpod.io / api.runpod.ai だけ） ----

def _client(timeout: Any = 20) -> httpx.AsyncClient:
    """宛先は egress の検査つき（guarded_transport）。試験だけ _transport（MockTransport）に差し替える。"""
    from app.web_collector import egress

    transport = _transport if _transport is not None else egress.guarded_transport(egress.configured_lan_policy())
    return httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False, follow_redirects=False)


def node_client(timeout: Any) -> httpx.AsyncClient:
    """推論ノード（RunPod の endpoint）への要求の中継に使うクライアント。"""
    return _client(timeout)


def _headers() -> dict[str, str]:
    key = api_key()
    if not key:
        raise RunpodError("RunPod の API キーが設定されていません")
    return {"Authorization": f"Bearer {key}", "Accept": "application/json"}


_SCOPE_RE = re.compile(r"\b([a-z][a-z_-]{1,30}:(?:read|write))\b")


def _missing_scope(detail: Any) -> str:
    """403 の応答の detail から、足りない権限の名前（例 catalog:read）を拾う。鍵の値は含まれない。"""
    match = _SCOPE_RE.search(str(detail or "")[:500])
    return match.group(1) if match else ""


def _explain(status: int, detail: Any = "") -> str:
    if status == 401:
        return "鍵が受け付けられません（RunPod の API キーを確かめてください）"
    if status == 403:
        scope = _missing_scope(detail)
        if scope:
            return f"鍵の権限が足りません（{scope} が要ります。RunPod の API キーの権限に足してください）"
        return "鍵の権限が足りません（pods・serverless・billing・catalog・templates の読み取りが要ります。Pod の操作は pods の書き込みも）"
    if status == 404:
        return "見つかりません"
    if status == 409:
        return "いまの状態ではその操作はできません（または GPU の同時数の上限です）"
    if status == 429:
        return "RunPod の呼び出し回数の上限です。少し待ってください"
    return f"RunPod が HTTP {status} を返しました"


async def _request(method: str, base: str, path: str, *, params: dict | None = None, body: dict | None = None,
                   timeout: float = 20) -> Any:
    from app.security.offline import ExternalResearchBlocked, ensure_external_allowed

    try:
        ensure_external_allowed("RunPod の API の呼び出し")     # 出口の関所。秘密の会話のスコープでは止める
    except ExternalResearchBlocked as exc:
        raise RunpodError(str(exc)) from exc
    headers = _headers()
    try:
        async with _client(timeout) as client:
            response = await client.request(method, base + path, params=params, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise RunpodError(f"RunPod へ接続できません（{exc.__class__.__name__}）") from exc
    if response.status_code >= 400:
        detail: Any = ""
        if response.status_code == 403:
            try:
                err = response.json()
                detail = err.get("detail") or err.get("message") or err.get("error") or "" if isinstance(err, dict) else ""
            except ValueError:
                detail = ""
        raise RunpodError(_explain(response.status_code, detail))
    if response.status_code == 204 or not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise RunpodError("RunPod が JSON でない応答を返しました") from exc


async def verify() -> dict:
    """接続の確認（読むだけ: 残高）。"""
    body = await _request("GET", API_BASE, "/v2/billing/balance")
    if not isinstance(body, dict):
        raise RunpodError("残高の応答の形が正しくありません")
    return {"ok": True, "balance_usd": body.get("balanceAmount"), "billing_mode": str(body.get("billingMode") or "")}


def _model_names(env: Any) -> list[str]:
    """endpoint の env（dict か [{key,value}]）から、OpenAI 互換の口が返すモデル名を読む。"""
    pairs: dict[str, str] = {}
    if isinstance(env, dict):
        pairs = {str(k): str(v) for k, v in env.items()}
    elif isinstance(env, list):
        for item in env:
            if isinstance(item, dict) and item.get("key") is not None:
                pairs[str(item["key"])] = str(item.get("value") or "")
    for key in ("OPENAI_SERVED_MODEL_NAME_OVERRIDE", "MODEL_NAME"):
        if pairs.get(key):
            return [pairs[key]]
    return []


async def list_endpoints() -> list[dict]:
    body = await _request("GET", API_BASE, "/v2/serverless", params={"limit": 200})
    rows = body.get("endpoints") if isinstance(body, dict) else None
    out = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict) or not _ENDPOINT_ID_RE.match(str(item.get("id") or "")):
            continue
        workers = item.get("workers") if isinstance(item.get("workers"), dict) else {}
        out.append({"id": str(item["id"]), "name": str(item.get("name") or item["id"])[:60], "type": str(item.get("type") or ""),
                    "models": _model_names(item.get("env")), "workers_min": workers.get("min"), "workers_max": workers.get("max"),
                    "idle_timeout": workers.get("idleTimeout"), "gpu": item.get("gpu") if isinstance(item.get("gpu"), dict) else None})
    return out


async def endpoint_health(endpoint_id: str) -> dict:
    """worker の数と待ち（worker を起こさない）。{workers: {...}, in_queue, in_progress}。"""
    if not _ENDPOINT_ID_RE.match(endpoint_id):
        raise RunpodError("endpoint の id が正しくありません")
    body = await _request("GET", AI_BASE, f"/v2/{endpoint_id}/health", timeout=10)
    workers = body.get("workers") if isinstance(body, dict) and isinstance(body.get("workers"), dict) else {}
    jobs = body.get("jobs") if isinstance(body, dict) and isinstance(body.get("jobs"), dict) else {}

    def count(source: dict, key: str) -> int:
        try:
            return max(0, int(source.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    return {"workers": {k: count(workers, k) for k in ("running", "idle", "initializing", "throttled", "unhealthy")},
            "in_queue": count(jobs, "inQueue"), "in_progress": count(jobs, "inProgress")}


def _pod_view(item: dict) -> dict:
    gpu = item.get("gpu") if isinstance(item.get("gpu"), dict) else {}
    gpu_name = str(gpu.get("displayName") or gpu.get("name") or gpu.get("typeId") or gpu.get("type") or gpu.get("id") or "")
    try:
        cost = float(item.get("cost")) if item.get("cost") is not None else None
    except (TypeError, ValueError):
        cost = None
    pod_id = str(item.get("id") or "")
    return {"id": pod_id, "name": str(item.get("name") or pod_id)[:60], "status": str(item.get("status") or ""),
            "gpu": gpu_name[:60], "cost_per_hr": cost, "started_at": str(item.get("startedAt") or ""),
            "image": str(item.get("image") or "")[:80], "managed": pod_id in _managed_pods() or is_created(pod_id),
            "created": is_created(pod_id)}


async def list_pods() -> list[dict]:
    body = await _request("GET", API_BASE, "/v2/pods", params={"limit": 200})
    rows = body.get("pods") if isinstance(body, dict) else None
    return [_pod_view(p) for p in (rows if isinstance(rows, list) else []) if isinstance(p, dict) and p.get("id")]


async def balance(*, force: bool = False) -> dict:
    """残高。SPEND_STALE_S 以内の読みはそのまま返す（billing を叩きすぎない）。"""
    if not force and _balance_cache["value"] is not None and time.time() - _balance_cache["at"] < SPEND_STALE_S:
        return dict(_balance_cache["value"])
    body = await _request("GET", API_BASE, "/v2/billing/balance")
    value = {"balance_usd": body.get("balanceAmount") if isinstance(body, dict) else None,
            "billing_mode": str(body.get("billingMode") or "") if isinstance(body, dict) else ""}
    _balance_cache.update(at=time.time(), value=value)
    return dict(value)


async def refresh_spend() -> dict:
    """今日の使用額（Serverless と Pod の課金履歴の今日の 1 日分）。{total, by_endpoint, by_pod}。"""
    query = {"bucketSize": "day", "lastN": 1}
    serverless, pods = await asyncio.gather(_request("GET", API_BASE, "/v2/billing/serverless", params=query),
                                            _request("GET", API_BASE, "/v2/billing/pods", params=query))
    by_endpoint: dict[str, float] = {}
    by_pod: dict[str, float] = {}
    for rec in (serverless.get("records") if isinstance(serverless, dict) else None) or []:
        if isinstance(rec, dict) and rec.get("serverlessId"):
            by_endpoint[str(rec["serverlessId"])] = by_endpoint.get(str(rec["serverlessId"]), 0.0) + float(rec.get("totalAmount") or 0)
    for rec in (pods.get("records") if isinstance(pods, dict) else None) or []:
        if isinstance(rec, dict) and rec.get("podId"):
            by_pod[str(rec["podId"])] = by_pod.get(str(rec["podId"]), 0.0) + float(rec.get("totalAmount") or 0)
    total = sum(by_endpoint.values()) + sum(by_pod.values())
    _spend.update(at=time.time(), day=_today(), total=round(total, 4), by_endpoint=by_endpoint, by_pod=by_pod)
    return {"total": _spend["total"], "by_endpoint": by_endpoint, "by_pod": by_pod}


# ---- Pod の操作 ----

async def pod_action(pod_id: str, action: str) -> dict:
    """Pod の起動・停止。起動は上限が決まっていて余裕があるときだけ（停止はいつでもできる）。"""
    if action not in ("start", "stop"):
        raise RunpodError("操作は start か stop です")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pod_id):
        raise RunpodError("Pod の id が正しくありません")
    if action == "start":
        from app.models_mgmt import runpod_lifecycle

        reason = block_reason()
        if reason:
            raise RunpodError(reason)
        await runpod_lifecycle.guard_start(pod_id)       # 費用の見込み・同時の数（作成と同じ守り）
    body = await _request("POST", API_BASE, f"/v2/pods/{pod_id}/action", body={"action": action}, timeout=30)
    if action == "start":
        _remember_pod(pod_id, True)
        touch_pod(pod_id)
        update_created(pod_id, stopped_at=0)
    else:
        update_created(pod_id, stopped_at=time.time())
    _audit_log.info("audit action=runpod.pod.%s pod=%s", action, pod_id)
    return _pod_view(body) if isinstance(body, dict) and body.get("id") else {"id": pod_id, "status": "STARTING" if action == "start" else "EXITED"}


# ---- endpoint を推論ノードとして登録 ----

async def sync_nodes() -> dict:
    """RunPod の endpoint を推論ノード（trust=external・on_demand）として登録・更新し、消えたものを外す。"""
    from app.models_mgmt import nodes

    endpoints = await list_endpoints()
    result = await asyncio.to_thread(nodes.sync_runpod_nodes, endpoints)
    _last_sync["at"] = time.time()
    return result


async def refresh_models(endpoint_id: str) -> list[str]:
    """`/v1/models` で確かめる（worker を起こす＝冷えた起動 1 回分の費用。利用者の明示の操作だけ）。"""
    from app.models_mgmt import nodes

    reason = block_reason()
    if reason:
        raise RunpodError(reason)
    node = nodes.get(NODE_PREFIX + endpoint_id)
    if node is None:
        raise RunpodError("その endpoint はまだ登録されていません（先に同期してください）")
    wait = settings()["cold_start_wait_s"]
    body = await _request("GET", AI_BASE, f"/v2/{endpoint_id}/openai/v1/models", timeout=wait)
    ids = [str(m.get("id")) for m in (body.get("data") if isinstance(body, dict) else None) or [] if isinstance(m, dict) and m.get("id")]
    if ids:
        await asyncio.to_thread(nodes.set_models, node["id"], ids)
    return ids


# ---- 現在の費用（今月の額・いま 1 時間あたりにかかっている額） ----
# 出どころ: 今月＝GET /v2/billing（bucketSize=month）／Pod＝GET /v2/pods の cost（時間単価。RUNNING だけ）／
# Serverless＝GET /v2/serverless/{id}/workers（課金される worker＝RUNNING・IDLE・INITIALIZING。health で worker があるときだけ呼ぶ）
# ×GET /v2/catalog/gpus の serverless 単価／ストレージ＝GET /v2/billing/network-volumes の前日 1 日分÷24（日割り）。
# 取れなかった項目は None（画面は出さない）。billing は SPEND_STALE_S のキャッシュを守る。
_BILLED_WORKER = ("RUNNING", "IDLE", "INITIALIZING")


def _amount(rec: Any) -> float:
    try:
        return float(rec.get("totalAmount") or 0) if isinstance(rec, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


async def refresh_extra(*, force: bool = False) -> dict:
    """今月の使用額とストレージの日割り。SPEND_STALE_S 以内なら RunPod へ問い合わせない。失敗した項目は None のまま警告を返す。"""
    month_key = time.strftime("%Y-%m", time.gmtime())
    if not force and _extra["month_key"] == month_key and time.time() - float(_extra["at"]) < SPEND_STALE_S:
        return {"warnings": []}
    warnings: list[str] = []
    month: float | None = None
    storage: float | None = None
    by_volume: dict[str, float] = {}
    try:
        body = await _request("GET", API_BASE, "/v2/billing", params={"bucketSize": "month", "lastN": 1})
        recs = body.get("records") if isinstance(body, dict) else None
        month = round(sum(_amount(r) for r in recs or []), 4)
    except RunpodError as exc:
        warnings.append(f"今月の使用額: {exc}")
    try:
        body = await _request("GET", API_BASE, "/v2/billing/network-volumes", params={"bucketSize": "day", "lastN": 2})
        recs = [r for r in (body.get("records") if isinstance(body, dict) else None) or [] if isinstance(r, dict)]
        starts = sorted({str(r.get("startTime") or "") for r in recs})
        if len(starts) >= 2:      # 前日（完了した 1 日）だけを日割りに使う。今日の分は途中なので使わない
            recs = [r for r in recs if str(r.get("startTime") or "") == starts[0]]
        for r in recs:
            by_volume[str(r.get("networkVolumeId") or "?")] = by_volume.get(str(r.get("networkVolumeId") or "?"), 0.0) + _amount(r) / 24.0
        storage = round(sum(by_volume.values()), 4)
    except RunpodError as exc:
        warnings.append(f"ストレージの日割り: {exc}")
    _extra.update(at=time.time(), month_key=month_key, month=month, storage_per_hr=storage,
                  by_volume={k: round(v, 4) for k, v in by_volume.items()})
    return {"warnings": warnings}


async def _serverless_rates(endpoints: list[dict], healths: list[Any]) -> tuple[dict[str, dict], list[str]]:
    """worker が居る endpoint ごとの時間単価の目安。{id: {rate, workers, unpriced}}。何も居なければ呼ばない。"""
    from app.models_mgmt import runpod_lifecycle

    active = []
    for ep, health in zip(endpoints, healths, strict=True):
        w = (health or {}).get("workers") or {}
        if (w.get("running") or 0) + (w.get("idle") or 0) + (w.get("initializing") or 0) > 0:
            active.append(ep)
    if not active:
        return {}, []
    warnings: list[str] = []
    try:
        catalog = await runpod_lifecycle.gpu_catalog(product="SERVERLESS")
    except RunpodError as exc:
        warnings.append(f"GPU 単価: {exc}")
        catalog = []
    price_of: dict[str, float] = {}
    for g in catalog:
        price = g.get("price_serverless")
        if price is not None:
            price_of[str(g["id"])] = float(price)
            price_of[str(g.get("name") or "")] = float(price)

    async def one(ep: dict):
        try:
            body = await _request("GET", API_BASE, f"/v2/serverless/{ep['id']}/workers", timeout=15)
        except RunpodError as exc:
            warnings.append(f"endpoint {ep['id']} の worker: {exc}")
            return ep["id"], None
        rows = body.get("workers") if isinstance(body, dict) else None
        rate, count, unpriced = 0.0, 0, 0
        for w in rows if isinstance(rows, list) else []:
            if not isinstance(w, dict) or str(w.get("status") or "").upper() not in _BILLED_WORKER:
                continue
            count += 1
            price = price_of.get(str(w.get("gpuTypeId") or ""))
            try:
                gpus = max(1, int(w.get("gpuCount") or 1))
            except (TypeError, ValueError):
                gpus = 1
            if price is None:
                unpriced += 1
            else:
                rate += price * gpus
        return ep["id"], {"rate": round(rate, 4), "workers": count, "unpriced": unpriced}

    out = dict(await asyncio.gather(*(one(ep) for ep in active)))
    return {k: v for k, v in out.items() if v is not None}, warnings


async def _current_cost(cfg: dict, out: dict, endpoints: list[dict], pods: list[dict], healths: list[Any]) -> dict:
    """画面向けの「いまの費用」。overview の部品を再利用し、足りない分だけ RunPod へ問い合わせる。"""
    warnings: list[str] = out["warnings"]
    extra_w = (await refresh_extra()).get("warnings", [])
    sl_rates, sl_w = await _serverless_rates(endpoints, healths)
    warnings.extend(extra_w + sl_w)
    pod_rows = [{"id": p["id"], "name": p["name"], "rate": round(p["cost_per_hr"] or 0.0, 4), "known": p["cost_per_hr"] is not None}
                for p in pods if p["status"] == "RUNNING"]
    pod_rate = round(sum(r["rate"] for r in pod_rows), 4)
    sl_rows = [{"id": ep["id"], "name": ep["name"], **sl_rates[ep["id"]]} for ep in endpoints if ep["id"] in sl_rates]
    sl_rate = round(sum(r["rate"] for r in sl_rows), 4)
    storage = _extra["storage_per_hr"]
    rate = round(pod_rate + sl_rate + (storage or 0.0), 4)
    partial = bool(sl_w or any(r["unpriced"] for r in sl_rows) or any(not r["known"] for r in pod_rows))
    limit = cfg["daily_limit_usd"]
    remaining = None if not limit else max(0.0, limit - spend_today())
    return {"balance_usd": out.get("balance_usd"), "spend_today": out["spend_today"], "daily_limit_usd": limit,
            "spend_month": _extra["month"], "rate_per_hr": rate, "stopped": pod_rate + sl_rate <= 0,   # 止まっている＝計算（Pod・worker）が無い。ストレージの日割りは別に出す
            "pod_rate_per_hr": pod_rate, "serverless_rate_per_hr": sl_rate, "storage_rate_per_hr": storage,
            "partial": partial,
            "hours_to_limit": round(remaining / rate, 1) if remaining is not None and rate > 0 else None,
            "by_pod": pod_rows, "by_endpoint": sl_rows,
            "by_volume": [{"id": k, "rate": v} for k, v in _extra["by_volume"].items() if v > 0]}


# ---- 画面向けの全体像 ----

async def overview(*, refresh: bool = True) -> dict:
    """Nexarch の RunPod のタイルと設定の画面が読む全体像。部分の失敗は warnings に入れて返す（全体は落とさない）。"""
    from app.models_mgmt import nodes

    cfg = settings()
    out: dict = {"configured": cfg["key_set"], "settings": cfg, "endpoints": [], "pods": [], "warnings": [],
                 "balance_usd": None, "billing_mode": "", "spend_today": spend_today(),
                 "blocked": bool(block_reason()), "block_reason": block_reason()}
    if not cfg["key_set"]:
        return out
    warnings: list[str] = out["warnings"]

    async def safe(coro, label: str):
        try:
            return await coro
        except RunpodError as exc:
            warnings.append(f"{label}: {exc}")
            return None

    if refresh:
        await safe(refresh_spend(), "使用額")
    bal, endpoints, pods = await asyncio.gather(safe(balance(), "残高"), safe(list_endpoints(), "endpoint"), safe(list_pods(), "Pod"))
    if bal:
        out.update(bal)
    out.update(spend_today=spend_today(), blocked=bool(block_reason()), block_reason=block_reason())
    limit = cfg["daily_limit_usd"]
    out["remaining_usd"] = round(max(0.0, limit - spend_today()), 2) if limit else None
    healths = await asyncio.gather(*(safe(endpoint_health(e["id"]), f"endpoint {e['id']}") for e in endpoints or []))
    by_node = {n["id"]: n for n in await asyncio.to_thread(nodes.list_nodes) if is_runpod_node(n)}
    for ep, health in zip(endpoints or [], healths, strict=True):
        node = by_node.get(NODE_PREFIX + ep["id"])
        workers = (health or {}).get("workers") or {}
        if node is not None and not node.get("enabled", True):
            state = "disabled"
        elif health is None:
            state = "down"
        elif is_warming(NODE_PREFIX + ep["id"]) or workers.get("initializing"):
            state = "warming"
        elif workers.get("running") or health.get("in_progress"):
            state = "running"
        else:
            state = "idle"          # worker 0（課金なし）。要求が来れば冷えた起動
        out["endpoints"].append({**ep, "created": is_created(ep["id"]), "node_id": NODE_PREFIX + ep["id"], "registered": node is not None, "state": state,
                                 "workers": workers, "in_queue": (health or {}).get("in_queue", 0),
                                 "models": list((node or {}).get("models") or ep["models"]),
                                 "spend_today": round(_spend["by_endpoint"].get(ep["id"], 0.0), 4) if _spend.get("day") == _today() else 0.0})
    for pod in pods or []:
        pod["spend_today"] = round(_spend["by_pod"].get(pod["id"], 0.0), 4) if _spend.get("day") == _today() else 0.0
        if pod["managed"] and pod["status"] == "RUNNING":
            last = _touch.setdefault(pod["id"], time.time())
            pod["auto_stop_at"] = last + cfg["idle_stop_min"] * 60
        out["pods"].append(pod)
    try:
        out["cost"] = await _current_cost(cfg, out, endpoints or [], pods or [], healths)
    except RunpodError as exc:      # 費用の表示の失敗で全体は落とさない
        warnings.append(f"現在の費用: {exc}")
        out["cost"] = None
    out["auto_log"] = auto_log()[:10]
    out["created_ids"] = sorted(created_items())
    return out


def public_status() -> dict:
    """鍵・設定・ブロックの状態だけ（RunPod へは問い合わせない）。"""
    return {**settings(), "blocked": bool(block_reason()), "block_reason": block_reason(), "spend_today": spend_today()}


# ---- 常駐（上限の見張り・使わない Pod の停止・endpoint の同期） ----

def _busy_pod_ids() -> set[str]:
    """推論の要求を処理中の Pod の id（止めない・待ち時間に数えない）。"""
    from app.models_mgmt import nodes

    return {str(n.get("pod_id")) for n in nodes.list_nodes() if n.get("pod_id") and nodes.state(n["id"]).inflight > 0}


async def guard_once() -> dict:
    """1 回分の見張り。試験から直接呼べる。"""
    cfg = settings()
    stopped: list[str] = []
    if not cfg["key_set"]:
        return {"stopped": stopped}
    try:
        await refresh_spend()
    except RunpodError as exc:
        logger.warning("RunPod の使用額を読めませんでした: %s", exc)
        return {"stopped": stopped, "error": str(exc)}
    if time.time() - _last_sync["at"] > SYNC_INTERVAL_S:
        try:
            await sync_nodes()
        except RunpodError as exc:
            logger.warning("RunPod の endpoint の同期に失敗しました: %s", exc)
    limit = cfg["daily_limit_usd"]
    over = bool(limit) and spend_today() >= limit
    try:
        running = [p for p in await list_pods() if p["status"] in ("RUNNING", "STARTING", "PROVISIONING") and p["managed"]]
    except RunpodError:
        return {"stopped": stopped}
    now = time.time()
    busy_pods = await asyncio.to_thread(_busy_pod_ids)
    for pod in running:
        if pod["id"] in busy_pods and not over:
            _touch[pod["id"]] = now          # 推論の最中は使われている（待ち時間に数えない）
            continue
        idle_for = now - _touch.setdefault(pod["id"], now)
        idle_min = int(created_items().get(pod["id"], {}).get("idle_min") or 0) or cfg["idle_stop_min"]   # Nexarch のチームが決めた分があれば優先
        reason = "上限" if over else "使われていない" if idle_for >= idle_min * 60 else ""
        if not reason:
            continue
        try:
            await pod_action(pod["id"], "stop")
            stopped.append(pod["id"])
            _audit_log.warning("audit action=runpod.pod.auto_stop pod=%s reason=%s", pod["id"], reason)
        except RunpodError as exc:
            logger.warning("Pod %s を止められませんでした: %s", pod["id"], exc)
    deleted: list[str] = []
    try:
        from app.models_mgmt import runpod_lifecycle

        await runpod_lifecycle.reconcile_pod_nodes()          # Pod が消えた・止まったら推論ノードを外す／準備ができたら使えるようにする
        deleted = await runpod_lifecycle.cleanup_stopped()
        deleted += await runpod_lifecycle.cleanup_expired()   # 借りたまま忘れた Pod（期限切れ）も消す
    except RunpodError as exc:
        logger.warning("止まったままの Pod の片付けに失敗しました: %s", exc)
    return {"stopped": stopped, "over": over, "deleted": deleted}


async def guard_loop() -> None:
    while True:
        try:
            await guard_once()
            await asyncio.sleep(GUARD_INTERVAL_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 見張りの不調で本体を落とさない
            logger.exception("RunPod の見張りに失敗しました")
            await asyncio.sleep(GUARD_INTERVAL_S)


async def probe_node(node: dict) -> dict:
    """RunPod の endpoint の健康確認。health だけを読む（worker を起こさない・課金しない）。"""
    from app.models_mgmt import nodes

    st = nodes.state(node["id"])
    st.last_checked = time.time()
    if node.get("pod_id"):
        return await _probe_pod_node(node, st)
    endpoint_id = node["id"][len(NODE_PREFIX):]
    if not api_key():
        nodes.report_failure(node, "RunPod の API キーがありません")
        return {"ok": False, "error": "RunPod の API キーがありません"}
    started = time.monotonic()
    try:
        health = await endpoint_health(endpoint_id)
    except RunpodError as exc:
        nodes.report_failure(node, str(exc))
        return {"ok": False, "error": str(exc)}
    ms = (time.monotonic() - started) * 1000
    with nodes._lock:  # noqa: SLF001
        st.busy, st.busy_reason = False, ""
        st.fails, st.healthy, st.cooldown_until, st.last_error = 0, True, 0.0, ""
        st.stat.observe(ms, 200, count_slow=False)
        st.slots_auto = max(1, int(node.get("slots") or 0) or 1)
    return {"ok": True, "ms": round(ms, 1), "health": health, "models": list(node.get("models") or [])}


async def pod_models(node: dict) -> list[str]:
    """Pod の vLLM の /v1/models を読む（Pod ごとの鍵つき。宛先は node_base_url の検査を通った物だけ）。読めなければ RunpodError。"""
    base = node_base_url(node)
    key = pod_key(str(node.get("pod_id") or ""))
    if not key:
        raise RunpodError("Pod の推論の鍵がありません")
    async with node_client(15) as client:
        try:
            response = await client.get(base + "/models", headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as exc:
            raise RunpodError(f"Pod に届きません（{exc.__class__.__name__}）") from exc
    if response.status_code != 200:
        raise RunpodError(f"Pod の推論サーバーがまだ応答しません（HTTP {response.status_code}）")
    try:
        body = response.json()
    except ValueError as exc:
        raise RunpodError("Pod の応答が JSON ではありません") from exc
    return [str(m.get("id")) for m in (body.get("data") if isinstance(body, dict) else None) or [] if isinstance(m, dict) and m.get("id")]


async def _probe_pod_node(node: dict, st) -> dict:
    """Pod の健康確認: /v1/models（Pod はすでに課金中なので叩いてよい）。"""
    from app.models_mgmt import nodes

    started = time.monotonic()
    try:
        ids = await pod_models(node)
    except (RunpodError, ValueError) as exc:
        nodes.report_failure(node, str(exc))
        return {"ok": False, "error": str(exc)}
    ms = (time.monotonic() - started) * 1000
    with nodes._lock:  # noqa: SLF001
        st.busy, st.busy_reason = False, ""
        st.fails, st.healthy, st.cooldown_until, st.last_error = 0, True, 0.0, ""
        st.stat.observe(ms, 200, count_slow=False)
        st.slots_auto = max(1, int(node.get("slots") or 0) or 1)
    return {"ok": True, "ms": round(ms, 1), "models": ids}


def reset() -> None:
    """試験用。"""
    global _transport
    _transport = None
    _spend.update(at=0.0, day="", total=0.0, by_endpoint={}, by_pod={})
    _extra.update(at=0.0, month_key="", month=None, storage_per_hr=None, by_volume={})
    _balance_cache.update(at=0.0, value=None)
    _touch.clear()
    _warming.clear()
    _last_sync["at"] = 0.0
