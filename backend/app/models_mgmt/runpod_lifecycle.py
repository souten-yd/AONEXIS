"""RunPod の「準備から片付けまで」: GPU の単価・Pod／テンプレート／ネットワークボリューム／Serverless endpoint の作成・削除と、お任せ（自動）。

設計（利用者の決定 2026-12-04）: 「Pod を作ったり、操作したり、準備を丸々やってほしい。削除とか停止とかもしてほしい」
「ユーザは RunPod の操作を一切せずに ControlDeck からいい感じに操作したい」→ 利用者がするのは API キーを 1 回入れることだけ。
- 通信は runpod._request だけ（宛先は api.runpod.io / api.runpod.ai の固定・egress の検査つき）。新しい宛先は足さない。
- **ControlDeck が作った物の印**: 名前の先頭を `cd-` にし、作った物の ID を data/runpod.json の created へ記録する。
  **削除と自動停止・自動削除は、この記録のある物だけ**。利用者が RunPod の画面で作った物は force_foreign=true の明示が要る。
- **費用の守り（backend だけで掛ける。画面・MCP の道具は薄い）**: 作成・起動の前に「時間単価×見込み時間（＋ボリュームの日割り）」を
  今日の使用額と 1 日の上限（daily_limit_usd）に当てて、超えるなら断る（日本語の理由）。同時に動かす Pod は max_pods まで。
  止まったまま delete_stopped_after_h 時間の ControlDeck の Pod は削除（ディスクの課金を止める）。Serverless は worker の最小を 0 に強制。
- **情報の守り**: RunPod は trust=external。env に ControlDeck の鍵・ゲートウェイの鍵を入れさせない。お任せは守る区分
  （機密・local_only・規格など）の仕事を、送り先を選ぶ段（decide の前）で弾く。
- **お任せ**: 形（Serverless か Pod）・GPU・イメージ・モデルを決めて、作る→待つ→使う→片付ける。決め方は decide（純粋な関数・試験しやすい）。
  短い・たまにの推論は Serverless（worker 最小 0）、長い一括処理（30 分以上）は Pod（終わったら削除）、GPU は必要な VRAM を満たす中で
  単価がいちばん安いもの（在庫が無ければ次）。全部 1 日の上限の中に収める。収まらなければ作らず、手元の GPU で待つか断る。
- 未確認（鍵が無く本物の RunPod を叩いていない）: catalog の応答の細かい項目名・Serverless の gpu.pools に入れる値・vLLM の既製イメージの
  タグ。読み取りは複数の候補名を試し、足りなければ断る（推測で課金しない）。
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
from typing import Any

from app.models_mgmt import runpod
from app.models_mgmt.runpod import API_BASE, CREATED_PREFIX, RunpodError

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,200}$")
_PORT_RE = re.compile(r"^\d{2,5}/(http|tcp)$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_SECRET_ENV_RE = re.compile(r"(?i)(control_?deck|gateway|commander|passw|secret|private|api_?key|_key$|token|credential|cookie)")
_ENV_ALLOWED = {"HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"}     # 公開の重みの取得（制限つきのモデル）に要る。値が ControlDeck の鍵なら断る
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}")

VLLM_POD_IMAGE = "vllm/vllm-openai:latest"
VLLM_WORKER_IMAGE = "runpod/worker-v1-vllm:stable-cuda12.1.0"
POD_AUTO_MIN = 30                      # 分。これ以上の仕事は Pod（終わったら削除）
CPU_POD_ASSUMED_USD_H = 0.25           # CPU Pod の単価は catalog に無いので概算（保守的に見る）
VOLUME_USD_GB_MONTH = 0.07             # ネットワークボリュームの課金の目安（1 TB 未満）
MAX_POD_HOURS = 72.0
CATALOG_TTL_S = 300.0
READY_POLL_S = 5.0
_catalog_cache: dict[str, Any] = {"by_product": {}}
_sleep = asyncio.sleep                  # 試験が差し替える
_mono = time.monotonic


# ---- 共通の部品 ----

def cd_name(name: str, *, fallback: str = "job") -> str:
    """ControlDeck が作った物の名前（先頭 cd-）。"""
    body = _NAME_RE.sub("-", str(name or "").strip()).strip("-._") or fallback
    if body.startswith(CREATED_PREFIX):
        body = body[len(CREATED_PREFIX):] or fallback
    return (CREATED_PREFIX + body)[:60]


def _check_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise RunpodError(f"{label} の id が正しくありません")
    return value


def check_env(env: dict | None) -> dict[str, str]:
    """環境変数の検査。ControlDeck の鍵・ゲートウェイの鍵・RunPod の鍵を RunPod へ渡さない（名前でも値でも断る）。"""
    out: dict[str, str] = {}
    if not env:
        return out
    if not isinstance(env, dict) or len(env) > 50:
        raise RunpodError("環境変数は 50 個までの {名前: 値} で渡してください")
    secrets = {runpod.api_key()}
    try:
        from app.models_mgmt import gateway

        secrets.add(gateway.get_api_key())
    except Exception:  # noqa: BLE001 - 鍵が読めなくても名前の検査は行う
        pass
    secrets.discard("")
    for key, value in env.items():
        key, value = str(key), str(value)
        if not _ENV_KEY_RE.match(key) or len(value) > 4000:
            raise RunpodError(f"環境変数 {key[:30]} の形が正しくありません")
        if key not in _ENV_ALLOWED and _SECRET_ENV_RE.search(key):
            raise RunpodError(f"環境変数 {key[:30]} は鍵・秘密に見えるので RunPod へは渡せません（ControlDeck の鍵は外へ出しません）")
        if any(secret and secret in value for secret in secrets):
            raise RunpodError(f"環境変数 {key[:30]} の値に ControlDeck の鍵が含まれています。RunPod へは渡せません")
        out[key] = value
    return out


def ensure_public_data(data_class: str | None) -> None:
    """RunPod（trust=external）へ送ってよい区分かを確かめる。送ってよい区分を並べる形（許可の一覧）で、
    区分が分からない・空・守る区分は断る（決まり「分からない区分は断る」。お任せでも手動でも、送り先を選ぶ段で弾く）。"""
    from app.knowledge import access_gate

    cls = access_gate.class_of_name(data_class)      # 区分の語の読み方は資料の関所 1 か所
    if cls == "protected":
        raise RunpodError("守る区分（機密・local_only・規格・未公開の特許など）の資料は RunPod へ送りません。手元の GPU で処理します")
    if cls != "public":
        raise RunpodError("資料の区分が分からないので RunPod へは送りません（public など送ってよい区分を data_class で渡してください）。手元の GPU で処理します")


def _foreign_guard(item_id: str, force_foreign: bool, label: str) -> None:
    if not runpod.is_created(item_id) and not force_foreign:
        raise RunpodError(f"その {label} は ControlDeck が作った物ではありません。消すには force_foreign=true の明示と画面の確認が要ります")


async def _ensure_spend() -> None:
    if runpod._spend.get("day") != runpod._today() or time.time() - float(runpod._spend.get("at") or 0) > runpod.SPEND_STALE_S:  # noqa: SLF001
        await runpod.refresh_spend()


async def cost_gate(rate_per_hr: float, hours: float, *, extra_usd: float = 0.0, what: str = "作成") -> dict:
    """作成・起動の前の費用の守り。「単価×見込み時間（＋追加）」が今日の残りに収まらなければ断る。"""
    reason = runpod.block_reason()
    if reason:
        raise RunpodError(reason)
    try:
        await _ensure_spend()
    except RunpodError as exc:
        raise RunpodError(f"今日の使用額を読めないので{what}を断ります（{exc}）") from exc
    limit = float(runpod.settings()["daily_limit_usd"] or 0)
    est = round(max(0.0, rate_per_hr) * max(0.0, hours) + max(0.0, extra_usd), 4)
    spent = runpod.spend_today()
    remaining = round(max(0.0, limit - spent), 2)
    if spent + est > limit:
        raise RunpodError(f"{what}を断りました: 見込み {est:.2f} ドル（{rate_per_hr:.2f} ドル/時間 × {hours:g} 時間）が、今日の残り "
                          f"{remaining:.2f} ドル（上限 {limit:.2f} ドル・使用済み {spent:.2f} ドル）に収まりません。見込み時間を短くするか、上限を上げてください")
    return {"est_usd": est, "remaining_usd": remaining, "limit_usd": limit, "spent_usd": round(spent, 4)}


async def _active_pods() -> list[dict]:
    """ControlDeck が作った・起動した Pod のうち動いている物（利用者が RunPod で動かしている物は数えない）。"""
    return [p for p in await runpod.list_pods() if p["managed"] and p["status"] not in ("EXITED", "TERMINATED", "")]


async def _pod_slots_gate() -> None:
    cap = runpod.settings()["max_pods"]
    active = await _active_pods()
    if len(active) >= cap:
        raise RunpodError(f"同時に動かす Pod の上限（{cap} 個）に達しています（動いている Pod {len(active)} 個）。止めるか、設定で上限を上げてください")


async def guard_start(pod_id: str) -> None:
    """既存の Pod を起動する前の守り（単価は Pod の応答の cost から。1 時間分を見込む）。"""
    pods = await runpod.list_pods()
    pod = next((p for p in pods if p["id"] == pod_id), None)
    if pod is None:
        return
    active = [p for p in pods if p["managed"] and p["status"] not in ("EXITED", "TERMINATED", "") and p["id"] != pod_id]
    cap = runpod.settings()["max_pods"]
    if len(active) >= cap:
        raise RunpodError(f"同時に動かす Pod の上限（{cap} 個）に達しています。他の Pod を止めてから起動してください")
    await cost_gate(float(pod.get("cost_per_hr") or 0.0), 1.0, what="起動")


# ---- GPU の種類と単価 ----

def _first(item: dict, *names: str) -> Any:
    for name in names:
        if item.get(name) is not None:
            return item[name]
    return None


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _price(value: Any) -> float | None:
    """単価（1 GPU・1 時間のドル）。0 や負は「その形では使えない」なので None。"""
    n = _num(value)
    return n if n is not None and n > 0 else None


def _gpu_view(item: dict) -> dict | None:
    """GET /v2/catalog/gpus の 1 件（実物の形）: id・name・memory(GB)・pool・price.{community,secure,serverless}・availability（include 付きのとき）。"""
    gpu_id = str(item.get("id") or "")
    if not gpu_id:
        return None
    price = item.get("price") if isinstance(item.get("price"), dict) else {}
    avail = item.get("availability")
    level = str(avail).strip().upper() if isinstance(avail, str) else ""
    return {"id": gpu_id, "name": str(item.get("name") or gpu_id)[:60], "pool": str(item.get("pool") or ""),
            "vram_gb": _num(item.get("memory")),
            "price_secure": _price(price.get("secure")), "price_community": _price(price.get("community")),
            "price_serverless": _price(price.get("serverless")),
            "availability": level, "available": level != "NONE"}      # 在庫の段階は HIGH・MEDIUM・LOW・NONE。NONE だけ候補から外す


async def gpu_catalog(*, force: bool = False, product: str = "POD") -> list[dict]:
    """GPU の種類・VRAM・時間単価（1 GPU あたり）の一覧。作る形（POD か SERVERLESS）ごとの在庫つき。5 分キャッシュ。
    include=AVAILABILITY は product（POD・CLUSTER・SERVERLESS）が必須（無いと 400）。"""
    product = product.upper()
    if product not in ("POD", "SERVERLESS"):
        raise RunpodError("product は POD か SERVERLESS です")
    cached = _catalog_cache["by_product"].get(product)
    if not force and cached and cached["gpus"] and time.time() - cached["at"] < CATALOG_TTL_S:
        return list(cached["gpus"])
    body = await runpod._request("GET", API_BASE, "/v2/catalog/gpus", params={"include": "AVAILABILITY", "product": product})  # noqa: SLF001
    rows = body.get("gpus") if isinstance(body, dict) else None
    gpus = [g for g in (_gpu_view(r) for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)) if g]
    gpus.sort(key=lambda g: min([p for p in ((g["price_serverless"],) if product == "SERVERLESS" else (g["price_community"], g["price_secure"])) if p is not None] or [1e9]))
    _catalog_cache["by_product"][product] = {"at": time.time(), "gpus": gpus}
    return list(gpus)


def _pod_rate(gpu: dict, cloud: str) -> float | None:
    price = gpu["price_community"] if cloud == "COMMUNITY" else gpu["price_secure"]
    return price


# ---- Pod ----

def _ports(ports: list[str] | None) -> list[str]:
    out = []
    for port in ports or []:
        if not isinstance(port, str) or not _PORT_RE.match(port):
            raise RunpodError("公開ポートは「8000/http」または「22/tcp」の形で渡してください")
        out.append(port)
    return out[:10]


async def create_pod(*, name: str, image: str, gpu_type_id: str | None = None, gpu_count: int = 1, cpu_id: str | None = None,
                     vcpu_count: int = 2, disk_gb: int = 30, volume_id: str | None = None, volume_path: str = "/workspace",
                     env: dict | None = None, ports: list[str] | None = None, cloud: str = "SECURE", expected_hours: float = 1.0,
                     cmd: list[str] | None = None, auto: bool = False, model: str = "", dry_run: bool = False, data_center: str = "",
                     serve_model: str = "", engine_spec: dict | None = None) -> dict:
    """Pod を作る（GPU でも CPU でも）。費用の見込みが今日の残りに収まり、同時の数の上限の中のときだけ。

    serve_model（Hugging Face の「組織/名前」）を渡すと vLLM の推論 Pod として作る: --api-key に Pod ごとの新しい乱数の鍵を付け
    （鍵は暗号化して保存・ControlDeck の鍵は使わない）、作ったら推論ノード（trust=external）へ「起動中」で登録する。
    準備ができたら見張り（reconcile_pod_nodes）か prepare が使えるようにする。
    engine_spec（runpod_engines.launch_spec・Strata）を渡すと vLLM の代わりにそのイメージ・環境変数・ポートで作る（鍵は同じく Pod ごとの乱数・環境変数 API_KEY）。"""
    if cloud not in ("SECURE", "COMMUNITY"):
        raise RunpodError("クラウドの種類は SECURE か COMMUNITY です")
    if not _IMAGE_RE.match(image or ""):
        raise RunpodError("イメージの名前が正しくありません")
    if bool(gpu_type_id) == bool(cpu_id):
        raise RunpodError("GPU の種類か CPU の種類のどちらか一方を指定してください")
    if not 1 <= int(gpu_count) <= 8:
        raise RunpodError("GPU の数は 1〜8 です")
    if not 10 <= int(disk_gb) <= 2000:
        raise RunpodError("ディスクは 10〜2000 GB です")
    if not 0.05 <= float(expected_hours) <= MAX_POD_HOURS:
        raise RunpodError(f"見込み時間は 0.05〜{MAX_POD_HOURS:g} 時間です")
    safe_env = check_env(env)
    port_list = _ports(ports)
    pod_key = ""
    serve_port = runpod.POD_SERVE_PORT
    if serve_model and engine_spec:
        if not _MODEL_RE.fullmatch(serve_model):
            raise RunpodError("モデル名は「組織/名前」の形で渡してください")
        if gpu_type_id is None:
            raise RunpodError("推論の Pod には GPU が要ります")
        pod_key = runpod.new_pod_key()
        model = model or serve_model
        serve_port = int(engine_spec["port"])
        port_list = port_list + [f"{serve_port}/http"]
        safe_env = {**safe_env, **engine_spec["env"], engine_spec["key_env"]: pod_key}    # 呼び出し側の env は check_env を通した後。台本の env は信頼する
        volume_path = engine_spec.get("volume_path") or volume_path
        cmd = None
    elif serve_model:
        if not _MODEL_RE.fullmatch(serve_model):
            raise RunpodError("モデル名は Hugging Face の「組織/名前」の形で渡してください")
        if gpu_type_id is None:
            raise RunpodError("推論の Pod には GPU が要ります")
        if any("--api-key" in str(c) for c in (cmd or [])):
            raise RunpodError("--api-key は ControlDeck が Pod ごとに作ります（渡さないでください）")
        pod_key = runpod.new_pod_key()
        model = model or serve_model
        if f"{runpod.POD_SERVE_PORT}/http" not in port_list:
            port_list = port_list + [f"{runpod.POD_SERVE_PORT}/http"]
        cmd = list(cmd or ["--model", serve_model, "--max-model-len", "8192"])
    if volume_id:
        _check_id(volume_id, "ネットワークボリューム")
        if cloud != "SECURE":
            raise RunpodError("ネットワークボリュームは Secure Cloud の Pod にしか付けられません（RunPod の資料）")
    if gpu_type_id:
        gpu = next((g for g in await gpu_catalog() if g["id"] == gpu_type_id), None)
        rate = _pod_rate(gpu, cloud) if gpu else None
        if rate is None:
            raise RunpodError("その GPU の単価を確かめられません（一覧にありません）。GPU の一覧から選んでください")
        rate_hr = rate * int(gpu_count)
        spec: dict[str, Any] = {"gpu": {"id": gpu_type_id, "count": int(gpu_count)}}
    else:
        rate_hr = CPU_POD_ASSUMED_USD_H
        spec = {"cpu": {"id": str(cpu_id), "vcpuCount": max(2, int(vcpu_count))}}
    gate = await cost_gate(rate_hr, float(expected_hours), what="Pod の作成")
    await _pod_slots_gate()
    pod_name = cd_name(name)
    body: dict[str, Any] = {"name": pod_name, "cloud": cloud, "image": image, "disk": int(disk_gb), **spec}
    if engine_spec and engine_spec.get("min_ram_gb"):
        body["minRAMPerGPU"] = int(engine_spec["min_ram_gb"])          # 未確認: REST の項目名（設計書の「未確認の点」）
    if safe_env:
        body["env"] = safe_env
    if port_list:
        body["ports"] = port_list
    if cmd:
        body["cmd"] = [str(c) for c in cmd][:40] + (["--api-key", pod_key] if pod_key else [])
    if volume_id:
        body["mounts"] = {"network": [{"volumeId": volume_id, "path": volume_path}]}
        if data_center:
            body["dataCenterIds"] = [data_center]          # ボリュームのあるデータセンターに限る（未確認: 項目名）
    plan = {"name": pod_name, "rate_per_hr": round(rate_hr, 4), "hours": float(expected_hours), **gate, "cpu": gpu_type_id is None}
    if dry_run:
        return {"dry_run": True, **plan}
    created = await runpod._request("POST", API_BASE, "/v2/pods", body=body, timeout=60)  # noqa: SLF001
    pod_id = str(created.get("id") or "") if isinstance(created, dict) else ""
    if not _ID_RE.match(pod_id):
        raise RunpodError("RunPod が Pod の id を返しませんでした")
    runpod.remember_created(pod_id, "pod", pod_name, auto=auto, model=model, rate_per_hr=round(rate_hr, 4), stopped_at=0,
                            serve=bool(serve_model), volume_id=volume_id or "", port=serve_port, engine=(engine_spec or {}).get("engine", "vllm"), expires_at=round(time.time() + float(expected_hours) * 3600 * 1.5 + 900) if auto else 0)
    runpod.touch_pod(pod_id)
    runpod._audit_log.info("audit action=runpod.pod.create pod=%s rate=%.3f auto=%s serve=%s", pod_id, rate_hr, auto, bool(serve_model))  # noqa: SLF001
    node_id = ""
    if serve_model:
        from app.models_mgmt import nodes

        await asyncio.to_thread(runpod.set_pod_key, pod_id, pod_key)
        try:
            node = await asyncio.to_thread(nodes.register_pod_node, pod_id, model=serve_model, name=pod_name, port=serve_port, pending=True)
            node_id = node["id"]
            runpod._audit_log.info("audit action=runpod.pod.node_register pod=%s node=%s", pod_id, node_id)  # noqa: SLF001
        except (ValueError, nodes.NodeError) as exc:
            runpod.logger.warning("Pod %s の推論ノードを登録できませんでした: %s", pod_id, exc)
    return {**plan, "id": pod_id, "node_id": node_id, "status": str(created.get("status") or created.get("desiredStatus") or "CREATED")}


async def delete_pod(pod_id: str, *, force_foreign: bool = False) -> dict:
    _check_id(pod_id, "Pod")
    _foreign_guard(pod_id, force_foreign, "Pod")
    foreign = not runpod.is_created(pod_id)
    await runpod._request("DELETE", API_BASE, f"/v2/pods/{pod_id}", timeout=30)  # noqa: SLF001
    runpod.forget_created(pod_id)             # 推論の鍵も一緒に消える
    runpod._touch.pop(pod_id, None)  # noqa: SLF001
    from app.models_mgmt import nodes

    await asyncio.to_thread(nodes.remove_pod_node, pod_id)      # 消したら推論ノードも外す
    runpod._audit_log.warning("audit action=runpod.pod.delete pod=%s foreign=%s", pod_id, foreign)  # noqa: SLF001
    return {"id": pod_id, "deleted": True, "foreign": foreign}


async def cleanup_stopped() -> list[str]:
    """止まったまま N 時間たった ControlDeck の Pod を削除する（ディスクの課金を止める）。お任せの Pod は止まったらすぐ削除。"""
    created = {k: v for k, v in runpod.created_items().items() if v.get("kind") == "pod"}
    if not created:
        return []
    hours = runpod.settings()["delete_stopped_after_h"]
    pods = {p["id"]: p for p in await runpod.list_pods()}
    now, deleted = time.time(), []
    for pod_id, rec in created.items():
        pod = pods.get(pod_id)
        if pod is None:
            runpod.forget_created(pod_id)          # RunPod の側で消えた
            continue
        if pod["status"] not in ("EXITED", "TERMINATED"):
            if rec.get("stopped_at"):
                runpod.update_created(pod_id, stopped_at=0)
            continue
        stopped_at = float(rec.get("stopped_at") or 0)
        if not stopped_at:
            runpod.update_created(pod_id, stopped_at=now)
            stopped_at = now
        if rec.get("auto") or (hours > 0 and now - stopped_at >= hours * 3600):
            try:
                await delete_pod(pod_id)
                deleted.append(pod_id)
                runpod.auto_log_add(f"Pod {pod_id} を削除", "止まったままの Pod を片付けた（ディスクの課金を止める）")
            except RunpodError as exc:
                runpod.logger.warning("Pod %s を削除できませんでした: %s", pod_id, exc)
    return deleted


# ---- テンプレート・ネットワークボリューム ----

async def _list(path: str, key: str) -> list[dict]:
    body = await runpod._request("GET", API_BASE, path, params={"limit": 200})  # noqa: SLF001
    rows = body.get(key) if isinstance(body, dict) else body
    return [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict) and r.get("id")]


async def list_templates() -> list[dict]:
    return [{"id": str(r["id"]), "name": str(r.get("name") or r["id"])[:60], "image": str(r.get("image") or "")[:80],
             "created": runpod.is_created(str(r["id"]))} for r in await _list("/v2/templates", "templates")]


async def create_template(*, name: str, image: str, disk_gb: int = 30, env: dict | None = None, ports: list[str] | None = None,
                          serverless: bool = False) -> dict:
    if not _IMAGE_RE.match(image or ""):
        raise RunpodError("イメージの名前が正しくありません")
    body = {"name": cd_name(name, fallback="template"), "image": image, "disk": int(disk_gb), "serverless": bool(serverless)}
    safe_env, port_list = check_env(env), _ports(ports)
    if safe_env:
        body["env"] = safe_env
    if port_list:
        body["ports"] = port_list
    made = await runpod._request("POST", API_BASE, "/v2/templates", body=body)  # noqa: SLF001
    tid = str(made.get("id") or "") if isinstance(made, dict) else ""
    if not _ID_RE.match(tid):
        raise RunpodError("RunPod がテンプレートの id を返しませんでした")
    runpod.remember_created(tid, "template", body["name"])
    runpod._audit_log.info("audit action=runpod.template.create id=%s", tid)  # noqa: SLF001
    return {"id": tid, "name": body["name"]}


async def delete_template(template_id: str, *, force_foreign: bool = False) -> dict:
    _check_id(template_id, "テンプレート")
    _foreign_guard(template_id, force_foreign, "テンプレート")
    await runpod._request("DELETE", API_BASE, f"/v2/templates/{template_id}")  # noqa: SLF001
    runpod.forget_created(template_id)
    runpod._audit_log.warning("audit action=runpod.template.delete id=%s", template_id)  # noqa: SLF001
    return {"id": template_id, "deleted": True}


def _volume_in_use(volume_id: str) -> bool:
    """記録のある Pod（ControlDeck が作った物）が、このボリュームを付けているか。"""
    return any(rec.get("kind") == "pod" and rec.get("volume_id") == volume_id for rec in runpod.created_items().values())


async def list_volumes() -> list[dict]:
    out = []
    for r in await _list("/v2/network-volumes", "networkVolumes"):
        vid = str(r["id"])
        size = r.get("size")
        out.append({"id": vid, "name": str(r.get("name") or vid)[:60], "size_gb": size, "data_center": str(r.get("dataCenterId") or r.get("dataCenter") or ""),
                    "created": runpod.is_created(vid), "in_use": _volume_in_use(vid),
                    # 消さない限り課金が続く（Pod を消しても残る）
                    "est_usd_per_month": round(VOLUME_USD_GB_MONTH * float(size or 0), 2)})
    return out


def volume_name(engine: str) -> str:
    return cd_name(f"models-{engine}", fallback="models")


async def engine_volume(row: dict) -> dict | None:
    """このエンジンの重みを置く ControlDeck のボリューム（あれば）。無ければ None（ボリュームなしで毎回取得する）。"""
    try:
        return next((v for v in await list_volumes() if v["created"] and v["name"] == volume_name(str(row.get("engine") or "vllm"))), None)
    except RunpodError:
        return None


async def delete_unused_volumes(*, confirm: bool) -> dict:
    """ControlDeck が作り、どの Pod にも付いていないボリュームを全部消す（課金を止める。中の重みも消える＝次は取り直し）。confirm=true が要る。"""
    if confirm is not True:
        raise RunpodError("中の重みも消えます。確かめてから消してください（confirm が要ります）")
    deleted, saved = [], 0.0
    for vol in await list_volumes():
        if vol["created"] and not vol["in_use"]:
            await delete_volume(vol["id"])
            deleted.append(vol["id"])
            saved += vol["est_usd_per_month"]
    return {"deleted": deleted, "saved_usd_per_month": round(saved, 2)}


async def create_volume(*, name: str, size_gb: int, data_center: str) -> dict:
    if not 10 <= int(size_gb) <= 4096:
        raise RunpodError("ボリュームは 10〜4096 GB です")
    if not re.fullmatch(r"[A-Za-z0-9-]{2,40}", data_center or ""):
        raise RunpodError("データセンターの名前が正しくありません")
    extra = VOLUME_USD_GB_MONTH * int(size_gb) / 30       # 1 日分を今日の見込みに入れる
    await cost_gate(0.0, 0.0, extra_usd=extra, what="ボリュームの作成")
    body = {"name": cd_name(name, fallback="volume"), "size": int(size_gb), "dataCenter": data_center}
    made = await runpod._request("POST", API_BASE, "/v2/network-volumes", body=body)  # noqa: SLF001
    vid = str(made.get("id") or "") if isinstance(made, dict) else ""
    if not _ID_RE.match(vid):
        raise RunpodError("RunPod がボリュームの id を返しませんでした")
    runpod.remember_created(vid, "volume", body["name"], size_gb=int(size_gb))
    runpod._audit_log.info("audit action=runpod.volume.create id=%s size=%s", vid, size_gb)  # noqa: SLF001
    return {"id": vid, "name": body["name"], "size_gb": int(size_gb), "est_usd_per_month": round(VOLUME_USD_GB_MONTH * int(size_gb), 2)}


async def delete_volume(volume_id: str, *, force_foreign: bool = False) -> dict:
    _check_id(volume_id, "ボリューム")
    _foreign_guard(volume_id, force_foreign, "ボリューム")
    await runpod._request("DELETE", API_BASE, f"/v2/network-volumes/{volume_id}")  # noqa: SLF001
    runpod.forget_created(volume_id)
    runpod._audit_log.warning("audit action=runpod.volume.delete id=%s", volume_id)  # noqa: SLF001
    return {"id": volume_id, "deleted": True}


# ---- Serverless endpoint ----

async def _register_nodes(*, exclude: str | None = None, add: dict | None = None) -> dict:
    """endpoint を推論ノードへ反映（作ったら登録・消したら外す）。RunPod の一覧に add を足し exclude を除いて同期する。"""
    from app.models_mgmt import nodes

    eps = [e for e in await runpod.list_endpoints() if e["id"] != exclude]
    if add and all(e["id"] != add["id"] for e in eps):
        eps.append(add)
    elif add:
        for e in eps:
            if e["id"] == add["id"] and not e.get("models"):
                e["models"] = add.get("models") or []
    return await asyncio.to_thread(nodes.sync_runpod_nodes, eps)


def _vllm_env(model: str, max_model_len: int | None) -> dict[str, str]:
    env = {"MODEL_NAME": model, "OPENAI_SERVED_MODEL_NAME_OVERRIDE": model, "GPU_MEMORY_UTILIZATION": "0.92"}
    if max_model_len:
        env["MAX_MODEL_LEN"] = str(int(max_model_len))
    return env


async def create_endpoint(*, name: str, model: str = "", image: str = "", gpu_id: str, gpu_count: int = 1, workers_max: int = 1,
                          idle_timeout_s: int = 30, env: dict | None = None, disk_gb: int = 60, max_model_len: int | None = None,
                          expected_hours: float = 1.0, auto: bool = False, dry_run: bool = False) -> dict:
    """Serverless endpoint を作る。worker の最小は 0 に強制（待機の課金を防ぐ）。model を渡すと vLLM の既製イメージで作る。"""
    if not 1 <= int(workers_max) <= 3:
        raise RunpodError("worker の最大は 1〜3 です")
    if not 1 <= int(idle_timeout_s) <= 3600:
        raise RunpodError("待機の秒数は 1〜3600 です")
    if not 1 <= int(gpu_count) <= 8:
        raise RunpodError("GPU の数は 1〜8 です")
    if model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}", model):
        raise RunpodError("モデル名は Hugging Face の「組織/名前」の形で渡してください")
    image = image or VLLM_WORKER_IMAGE
    if not _IMAGE_RE.match(image):
        raise RunpodError("イメージの名前が正しくありません")
    merged = {**(_vllm_env(model, max_model_len) if model else {}), **check_env(env)}
    gpu = next((g for g in await gpu_catalog(product="SERVERLESS") if g["id"] == gpu_id), None)
    rate = gpu["price_serverless"] if gpu else None
    if gpu is None or rate is None:
        raise RunpodError("その GPU の単価を確かめられません（一覧にありません）。GPU の一覧から選んでください")
    rate_hr = rate * int(gpu_count)
    gate = await cost_gate(rate_hr, float(expected_hours), what="endpoint の作成")
    ep_name = cd_name(name, fallback="endpoint")
    body = {"name": ep_name, "type": "QUEUE", "image": image, "disk": int(disk_gb), "env": merged,
            "gpu": {"pools": [gpu["pool"] or gpu["id"]], "count": int(gpu_count)},
            "scaling": {"type": "REQUEST_COUNT", "requestCount": 1},
            "workers": {"min": 0, "max": int(workers_max), "idleTimeout": int(idle_timeout_s)}}      # min は 0 固定
    plan = {"name": ep_name, "rate_per_hr": round(rate_hr, 4), "workers_min": 0, "workers_max": int(workers_max),
            "idle_timeout_s": int(idle_timeout_s), "note": "worker の最小は 0 です（要求が無い間は課金されません）", **gate}
    if dry_run:
        return {"dry_run": True, **plan}
    made = await runpod._request("POST", API_BASE, "/v2/serverless", body=body, timeout=60)  # noqa: SLF001
    eid = str(made.get("id") or "") if isinstance(made, dict) else ""
    if not _ID_RE.match(eid):
        raise RunpodError("RunPod が endpoint の id を返しませんでした")
    runpod.remember_created(eid, "endpoint", ep_name, auto=auto, model=model, rate_per_hr=round(rate_hr, 4))
    sync = await _register_nodes(add={"id": eid, "name": ep_name, "models": [model] if model else [], "workers_max": int(workers_max)})
    runpod._audit_log.info("audit action=runpod.endpoint.create id=%s rate=%.3f auto=%s", eid, rate_hr, auto)  # noqa: SLF001
    return {**plan, "id": eid, "node_id": runpod.NODE_PREFIX + eid, "registered": runpod.NODE_PREFIX + eid in sync.get("added", []) or True}


async def update_endpoint(endpoint_id: str, *, workers_max: int | None = None, idle_timeout_s: int | None = None) -> dict:
    """worker の最大・待機の秒数を変える（最小は常に 0）。ControlDeck が作った物だけ。"""
    _check_id(endpoint_id, "endpoint")
    _foreign_guard(endpoint_id, False, "endpoint")
    workers: dict[str, int] = {"min": 0}
    if workers_max is not None:
        if not 0 <= int(workers_max) <= 3:
            raise RunpodError("worker の最大は 0〜3 です")
        workers["max"] = int(workers_max)
    if idle_timeout_s is not None:
        if not 1 <= int(idle_timeout_s) <= 3600:
            raise RunpodError("待機の秒数は 1〜3600 です")
        workers["idleTimeout"] = int(idle_timeout_s)
    await runpod._request("PATCH", API_BASE, f"/v2/serverless/{endpoint_id}", body={"workers": workers})  # noqa: SLF001
    runpod._audit_log.info("audit action=runpod.endpoint.update id=%s", endpoint_id)  # noqa: SLF001
    return {"id": endpoint_id, "workers": workers}


async def delete_endpoint(endpoint_id: str, *, force_foreign: bool = False) -> dict:
    _check_id(endpoint_id, "endpoint")
    _foreign_guard(endpoint_id, force_foreign, "endpoint")
    foreign = not runpod.is_created(endpoint_id)
    await runpod._request("DELETE", API_BASE, f"/v2/serverless/{endpoint_id}", timeout=30)  # noqa: SLF001
    runpod.forget_created(endpoint_id)
    await _register_nodes(exclude=endpoint_id)        # 推論ノードの登録も外す
    runpod._audit_log.warning("audit action=runpod.endpoint.delete id=%s foreign=%s", endpoint_id, foreign)  # noqa: SLF001
    return {"id": endpoint_id, "deleted": True, "foreign": foreign}


# ---- お任せ（自動） ----

def estimate_vram_gb(model: str) -> float:
    """モデル名から必要な VRAM（GB）の目安。「7B」「30B-A3B」などの総パラメータ数 × 重みの大きさ ×1.2 ＋ 作業領域 2 GB。分からなければ 24。"""
    name = model.lower()
    sizes = [float(m) for m in re.findall(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)b(?![a-z])", name.replace("-", " ").replace("_", " "))]
    if not sizes:
        return 24.0
    params = max(sizes)                      # MoE は総数（A3B は有効数なので大きい方を取る）
    per_param = 0.55 if re.search(r"awq|gptq|int4|4bit|q4|nvfp4", name) else 1.05 if re.search(r"fp8|int8|8bit|q8", name) else 2.0
    return round(params * per_param * 1.2 + 2, 1)


def decide(*, model: str, catalog: list[dict], vram_gb: float | None = None, duration_min: float = 10.0,
           remaining_usd: float | None = None, volume_gb: int = 0, active_pods: int = 0, max_pods: int = 1,
           shape: str | None = None, gpu_id: str | None = None, max_candidates: int = 4, cloud_only: str | None = None) -> dict:
    """形・GPU の候補・見込み額を決める（純粋な関数）。{ok, shape, candidates, est_usd, hours, vram_gb, reason}。
    shape（pod・serverless）を渡すと時間による自動の判定を使わない（目録・Nexarch の指定）。gpu_id を渡すとその GPU だけを候補にする。"""
    need = float(vram_gb) if vram_gb else estimate_vram_gb(model)
    if shape not in (None, "pod", "serverless"):
        raise RunpodError("shape は pod か serverless です")
    shape = shape or ("pod" if duration_min >= POD_AUTO_MIN else "serverless")
    hours = round(max(0.25, duration_min / 60 + (0.25 if shape == "pod" else 0.0)), 3)
    out: dict[str, Any] = {"ok": False, "shape": shape, "candidates": [], "est_usd": None, "hours": hours, "vram_gb": need, "reason": ""}
    if shape == "pod" and active_pods >= max_pods:
        out["reason"] = f"同時に動かす Pod の上限（{max_pods} 個）に達しているので、手元の GPU で待つか、動いている Pod の終了を待ってください"
        return out
    cands: list[dict] = []
    for gpu in catalog:
        if not gpu.get("available", True) or not gpu.get("vram_gb"):
            continue
        if gpu_id and gpu["id"] != gpu_id:
            continue
        count = max(1, math.ceil(need / gpu["vram_gb"]))
        if count > 4:
            continue
        if shape == "serverless":
            price = gpu.get("price_serverless")      # Serverless の単価だけで比べる（0＝使えない形は None）
            cloud = "SECURE"
        else:
            options = [(p, c) for p, c in ((gpu.get("price_community"), "COMMUNITY"), (gpu.get("price_secure"), "SECURE"))
                       if p is not None and cloud_only in (None, c)]      # cloud_only: ボリュームを付ける Pod は Secure だけ
            price, cloud = min(options) if options else (None, "SECURE")
        if price is None:
            continue
        cands.append({"gpu_id": gpu["id"], "name": gpu["name"], "pool": gpu.get("pool", ""), "vram_gb": gpu["vram_gb"], "count": count,
                      "rate_per_hr": round(price * count, 4), "cloud": cloud, "availability": gpu.get("availability", "")})
    cands.sort(key=lambda c: (c["rate_per_hr"], c["count"]))
    if not cands:
        out["reason"] = f"必要な VRAM（約 {need:g} GB）を満たす GPU が見つからない（または在庫が無い）ので、手元の GPU で処理してください"
        return out
    volume_usd = VOLUME_USD_GB_MONTH * volume_gb / 30 if volume_gb else 0.0
    fits = [c for c in cands if remaining_usd is None or c["rate_per_hr"] * hours + volume_usd <= remaining_usd]
    if not fits:
        cheapest = cands[0]
        est = cheapest["rate_per_hr"] * hours + volume_usd
        out.update(candidates=cands[:1], est_usd=round(est, 4),
                   reason=f"今日の残り {remaining_usd or 0:.2f} ドルでは足りません（いちばん安い {cheapest['name']} で見込み {est:.2f} ドル）。"
                          "新しくは作らず、手元の GPU で待つか、上限を上げてください")
        return out
    out.update(ok=True, candidates=fits[:max_candidates], est_usd=round(fits[0]["rate_per_hr"] * hours + volume_usd, 4))
    return out


async def wait_pod_ready(pod_id: str, timeout_s: float) -> bool:
    deadline = _mono() + timeout_s
    while True:
        pod = next((p for p in await runpod.list_pods() if p["id"] == pod_id), None)
        if pod and pod["status"] == "RUNNING":
            return True
        if _mono() >= deadline:
            return False
        await _sleep(READY_POLL_S)


async def wait_pod_serving(pod_id: str, timeout_s: float) -> bool:
    """Pod が RUNNING になり、vLLM が /v1/models に答える（Pod の鍵つき）まで待って、推論ノードを使えるようにする。"""
    from app.models_mgmt import nodes

    deadline = _mono() + timeout_s
    while True:
        pod = next((p for p in await runpod.list_pods() if p["id"] == pod_id), None)
        if pod and pod["status"] == "RUNNING":
            node = await asyncio.to_thread(nodes.get, runpod.POD_NODE_PREFIX + pod_id)
            if node is not None:
                try:
                    ids = await runpod.pod_models(node)
                except (RunpodError, ValueError):
                    ids = []
                if ids:
                    await asyncio.to_thread(nodes.set_pod_ready, pod_id, ids)
                    return True
        if _mono() >= deadline:
            return False
        await _sleep(READY_POLL_S)


async def reconcile_pod_nodes() -> dict:
    """見張りから 1 分ごと: 推論の Pod のノードを実際の Pod に合わせる。
    Pod が消えた・止まった → ノードを外す。準備中のノードは vLLM が答えたら使えるようにする（手動で作った Pod もここで使えるようになる）。"""
    from app.models_mgmt import nodes

    served = {k: v for k, v in runpod.created_items().items() if v.get("kind") == "pod" and v.get("serve")}
    if not served:
        return {"removed": [], "ready": []}
    pods = {p["id"]: p for p in await runpod.list_pods()}
    removed, ready = [], []
    for pod_id in served:
        pod = pods.get(pod_id)
        if pod is None or pod["status"] in ("EXITED", "TERMINATED"):
            if await asyncio.to_thread(nodes.remove_pod_node, pod_id):
                removed.append(pod_id)
            continue
        node = await asyncio.to_thread(nodes.get, runpod.POD_NODE_PREFIX + pod_id)
        if node is not None and node.get("pending") and pod["status"] == "RUNNING":
            try:
                ids = await runpod.pod_models(node)
            except (RunpodError, ValueError):
                continue
            if ids and await asyncio.to_thread(nodes.set_pod_ready, pod_id, ids):
                ready.append(pod_id)
    return {"removed": removed, "ready": ready}


async def cleanup_expired() -> list[str]:
    """お任せ・一括処理で借りた Pod が期限（見込み時間の 1.5 倍＋15 分）を過ぎたら削除する（release を忘れても課金が続かない）。"""
    now, deleted = time.time(), []
    for pod_id, rec in list(runpod.created_items().items()):
        exp = float(rec.get("expires_at") or 0)
        if rec.get("kind") == "pod" and rec.get("auto") and exp and now >= exp:
            try:
                await delete_pod(pod_id)
                deleted.append(pod_id)
                runpod.auto_log_add(f"Pod {pod_id} を削除", "借りた期限を過ぎたので片付けた（release されなかった）", 0.0)
            except RunpodError as exc:
                runpod.logger.warning("Pod %s を削除できませんでした: %s", pod_id, exc)
    return deleted


async def prepare(*, model: str, duration_min: float = 10.0, data_class: str | None, vram_gb: float | None = None,
                  use_volume: bool = False, shape: str | None = None, gpu_id: str | None = None,
                  max_usd: float | None = None, idle_min: int | None = None, row: dict | None = None) -> dict:
    """お任せ: 仕事に要る GPU を決めて、作る→待つ→（使えるよう登録）。片付けは release か見張りが行う。
    shape・gpu_id は目録・Nexarch の明示の指定（無ければ時間と単価で自動）。max_usd はこの準備 1 回の見込み額の上限（チームの上限）。
    idle_min は Pod を使わないまま止めるまでの分（無ければ全体の設定）。
    row は目録のエンジン（Strata・Maya）の行。渡すと vLLM の代わりにその起動の台本（runpod_engines.launch_spec）で作る。"""
    from app.models_mgmt import runpod_engines as engines
    spec = engines.launch_spec(row) if row and engines.is_engine(row) else None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}", model or ""):
        raise RunpodError("モデル名は Hugging Face の「組織/名前」の形で渡してください")
    cfg = runpod.settings()
    if not cfg["auto_enabled"]:
        raise RunpodError("お任せ（自動）は切ってあります。設定で「お任せを使う」にしてください")
    ensure_public_data(data_class)                       # 送り先を選ぶ段で弾く（以降の判断はすべてこの後）
    reason = runpod.block_reason()
    if reason:
        raise RunpodError(reason)
    try:
        await _ensure_spend()
    except RunpodError as exc:
        raise RunpodError(f"今日の使用額を読めないので RunPod は使いません（{exc}）") from exc
    # 同じモデルの ControlDeck の endpoint があれば作らず使い回す（Serverless。worker 最小 0 なので待機の課金は無い）
    is_pod = (shape == "pod") if shape else duration_min >= POD_AUTO_MIN
    if not is_pod:
        for eid, rec in runpod.created_items().items():
            if rec.get("kind") == "endpoint" and rec.get("model") == model:
                runpod.auto_log_add(f"endpoint {eid} を再利用（{model}）", "同じモデルの endpoint が既にあるので作り直さない", 0.0)
                return {"shape": "serverless", "id": eid, "node_id": runpod.NODE_PREFIX + eid, "reused": True, "est_usd": 0.0}
    limit = float(cfg["daily_limit_usd"] or 0)
    remaining = max(0.0, limit - runpod.spend_today())
    catalog = await gpu_catalog(product="POD" if is_pod else "SERVERLESS")     # 形ごとの在庫
    active = len(await _active_pods()) if is_pod else 0
    volume_gb = 50 if use_volume else 0
    volume_dc = ""
    volume_id = ""
    if spec:
        found = await engine_volume(row)          # 重みのボリュームがあれば使う（Secure Cloud に限る）。無ければ毎回取得する
        if found:
            volume_id, volume_dc = found["id"], found["data_center"]
    plan = decide(model=model, catalog=catalog, vram_gb=vram_gb, duration_min=duration_min, remaining_usd=remaining,
                  volume_gb=volume_gb, active_pods=active, max_pods=cfg["max_pods"],
                  shape="pod" if is_pod else "serverless", gpu_id=gpu_id, cloud_only="SECURE" if volume_id else None)
    if not plan["ok"]:
        runpod.auto_log_add(f"作らない（{model}）", plan["reason"], 0.0)
        raise RunpodError(plan["reason"])
    if max_usd is not None and plan["est_usd"] is not None and plan["est_usd"] > float(max_usd):
        reason = (f"チームの上限を超えるので断りました: 見込み {plan['est_usd']:.2f} ドルが、チームに決めた上限 {float(max_usd):.2f} ドルを超えます。"
                  "上限を上げるか、見込み時間・GPU を見直してください")
        runpod.auto_log_add(f"作らない（{model}）", reason, 0.0)
        raise RunpodError(reason)
    if use_volume and not spec:
        existing = next((v for v in await list_volumes() if v["created"] and v["name"] == cd_name("models")), None)
        if existing:
            volume_id = existing["id"]
    last_error = ""
    for cand in plan["candidates"]:
        why = (f"{'Pod（目安 {0} 分）'.format(int(duration_min)) if plan['shape'] == 'pod' else 'Serverless（worker 最小 0）'}。"
               f"必要 VRAM 約 {plan['vram_gb']:g} GB を満たす中でいちばん安い {cand['name']} ×{cand['count']}（{cand['rate_per_hr']:.2f} ドル/時間）")
        try:
            if plan["shape"] == "serverless":
                made = await create_endpoint(name=model.split("/")[-1], model=model, gpu_id=cand["gpu_id"], gpu_count=cand["count"],
                                             expected_hours=plan["hours"], auto=True)
                runpod.auto_log_add(f"endpoint {made['id']} を作成（{model}）", why, made["est_usd"])
                return {"shape": "serverless", "id": made["id"], "node_id": made["node_id"], "gpu": cand["name"], "est_usd": made["est_usd"], "plan": plan}
            made = await create_pod(name=model.split("/")[-1], image=spec["image"] if spec else VLLM_POD_IMAGE, gpu_type_id=cand["gpu_id"],
                                    gpu_count=cand["count"], disk_gb=spec["disk_gb"] if spec else 60, cloud=cand["cloud"], expected_hours=plan["hours"],
                                    ports=[] if spec else ["8000/http"], engine_spec=spec, data_center=volume_dc,
                                    env=None if spec else ({"HF_HOME": "/workspace/hf"} if volume_id else None), volume_id=volume_id or None,
                                    auto=True, model=model, serve_model=model)
            if idle_min:
                runpod.update_created(made["id"], idle_min=int(idle_min))
            runpod.auto_log_add(f"Pod {made['id']} を作成（{model}）", why, made["est_usd"])
            ready = await wait_pod_serving(made["id"], float(max(cfg["cold_start_wait_s"], spec["ready_wait_s"]) if spec else cfg["cold_start_wait_s"]))
            if not ready:
                await delete_pod(made["id"])
                runpod.auto_log_add(f"Pod {made['id']} を削除", "準備が待ち時間内に終わらなかったので課金を止めた", 0.0)
                last_error = "Pod の準備が待ち時間内に終わりませんでした"
                continue
            return {"shape": "pod", "id": made["id"], "node_id": made["node_id"], "gpu": cand["name"], "est_usd": made["est_usd"], "ready": True,
                    "plan": plan, "note": "仕事が終わったら release で削除します（止まった・期限を過ぎたら見張りも自動で削除します）"}
        except RunpodError as exc:
            last_error = str(exc)        # 在庫なし・上限などは次に安い GPU を試す。費用・守りの断りは同じ理由で全部断られる
            if any(w in last_error for w in ("断りました", "収まりません", "同時に動かす Pod の上限")):
                break
    runpod.auto_log_add(f"作れなかった（{model}）", last_error or "候補がありません", 0.0)
    raise RunpodError(f"RunPod に準備できませんでした: {last_error}。手元の GPU で待つか、後でやり直してください")


@contextlib.asynccontextmanager
async def batch(*, model: str, duration_min: float, data_class: str | None, vram_gb: float | None = None):
    """一括処理（30 分以上）の口: prepare → 使う → release。Nexarch の仕事・Knowledge の一括処理から「RunPod で回す」を選ぶ。

        async with batch(model="org/name", duration_min=90, data_class="public") as job:
            ... job["headers"] を付けてゲートウェイへ job["model"] を投げる ...

    守る区分・区分が分からない資料は prepare の最初で断る（RunpodError）。出るときは必ず片付ける（Pod は削除）。
    片付けに失敗しても期限切れの掃除（cleanup_expired）が消す。Serverless（30 分未満を渡したとき）は endpoint を残す（worker は 0）。"""
    from app.models_mgmt.runpod_auto import DATA_CLASS_HEADER

    info = await prepare(model=model, duration_min=duration_min, data_class=data_class, vram_gb=vram_gb)
    handle = {"model": model, "id": info["id"], "shape": info["shape"], "node_id": info.get("node_id", ""),
              "headers": {DATA_CLASS_HEADER: str(data_class or "").strip().lower()}, "est_usd": info.get("est_usd")}
    try:
        yield handle
    finally:
        if info["shape"] == "pod":
            try:
                await release(info["id"])
            except RunpodError as exc:
                runpod.logger.warning("Pod %s の片付けに失敗しました（期限切れの掃除が消します）: %s", info["id"], exc)


async def release(item_id: str) -> dict:
    """お任せで作った物の片付け（Pod は削除・endpoint は削除して推論ノードの登録も外す）。ControlDeck が作った物だけ。"""
    rec = runpod.created_items().get(item_id)
    if rec is None:
        raise RunpodError("ControlDeck が作った物ではありません（RunPod の物は触りません）")
    if rec.get("kind") == "pod":
        out = await delete_pod(item_id)
    elif rec.get("kind") == "endpoint":
        out = await delete_endpoint(item_id)
    else:
        raise RunpodError("片付けられるのは Pod と endpoint だけです")
    runpod.auto_log_add(f"{rec.get('kind')} {item_id} を片付けた", "仕事が終わったので削除した", 0.0)
    return out


async def emergency_stop() -> dict:
    """非常停止: 動いている ControlDeck の Pod を全部止め、endpoint の worker の最大を 0 にし、お任せを切る。"""
    runpod.update_settings(auto_enabled=False)
    stopped, scaled, errors = [], [], []
    for pod in await runpod.list_pods():
        if pod["managed"] and pod["status"] not in ("EXITED", "TERMINATED", ""):
            try:
                await runpod.pod_action(pod["id"], "stop")
                stopped.append(pod["id"])
            except RunpodError as exc:
                errors.append(f"Pod {pod['id']}: {exc}")
    for eid, rec in runpod.created_items().items():
        if rec.get("kind") == "endpoint":
            try:
                await runpod._request("PATCH", API_BASE, f"/v2/serverless/{eid}", body={"workers": {"min": 0, "max": 0}})  # noqa: SLF001
                scaled.append(eid)
            except RunpodError as exc:
                errors.append(f"endpoint {eid}: {exc}")
    runpod.auto_log_add("非常停止", f"Pod {len(stopped)} 個を停止・endpoint {len(scaled)} 個の worker を 0 に・お任せを切った", 0.0)
    return {"stopped": stopped, "scaled_down": scaled, "errors": errors, "auto_enabled": False}


def reset() -> None:
    _catalog_cache["by_product"].clear()
