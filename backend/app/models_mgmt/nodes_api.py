"""推論ノード（登録した別の機械）の API。登録・変更・削除・信頼の昇格は settings.manage で、すべて監査に残す（鍵の値は残さない・返さない）。

設計は models_mgmt/nodes.py の docstring。trust を home_lan（手元）にするのは trust_ack（利用者の明示）がある要求だけ。
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.addons.lending_router import LendBody
from app.models_mgmt import homehub, node_cache, node_ops, node_pair, node_router, node_wake, nodes
from app.security.deps import require_permission

router = APIRouter(prefix="/inference-nodes", tags=["inference-nodes"])
MANAGE = Depends(require_permission("settings.manage"))
VIEW = Depends(require_permission("system.view"))


class NodeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    base_url: str = Field(min_length=1, max_length=300)
    api_key: str = Field(default="", max_length=500, repr=False)
    kind: str = "linux"
    trust: str = "external"
    trust_ack: bool = False
    slots: int = Field(default=0, ge=0, le=64)
    on_demand: bool = False
    tunnel: str = Field(default="", max_length=20)
    id: str = Field(default="", max_length=31)
    power: dict | None = None
    tls_fingerprint: str | None = Field(default=None, max_length=120)


class NodePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=60)
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=500, repr=False)
    clear_key: bool = False
    kind: str | None = None
    trust: str | None = None
    trust_ack: bool = False
    slots: int | None = Field(default=None, ge=0, le=64)
    on_demand: bool | None = None
    tunnel: str | None = Field(default=None, max_length=20)
    enabled: bool | None = None
    auto_fetch: bool | None = None
    power: dict | None = None
    tls_fingerprint: str | None = Field(default=None, max_length=120)


class PowerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern="^(suspend|poweroff|reboot)$")
    force: bool = False


class UpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(default="", max_length=60, pattern=r"^[0-9A-Za-z.-]*$")
    dev: bool = False
    allow_bad: bool = False


class ModelArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=64)
    file: str = Field(default="", max_length=300)
    ctx: int | None = Field(default=None, ge=512, le=1 << 20)
    parallel: int | None = Field(default=None, ge=1, le=64)
    ngl: int | None = Field(default=None, ge=0, le=999)
    delete_file: bool = False


class PairDiscover(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hosts: list[str] = Field(default_factory=list, max_length=24)


class PairInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=200)
    via: Literal["agent", "aonexis"] = "agent"


class PairStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=6, max_length=6, pattern=r"^[0-9]{6}$", repr=False)


class PairLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=200)
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)
    trust_ack: Literal[True]          # 自分の機械として扱い、守る資料も渡せる相手にすることに同意した
    back: LendBody | None = None      # こちらの機械も、相手から使えるようにする（使わせる物。モデルは必ず入る）


class PairConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pending_id: str = Field(min_length=1, max_length=80)
    match: bool


class HubConnect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(min_length=1, max_length=300)
    api_key: str = Field(min_length=1, max_length=300, repr=False)


class NodeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_main_node: str = Field(default="", max_length=31)


def _out() -> dict:
    local = nodes.local_view()
    local.update({"status": "up", "has_key": False, "enabled": True, "base_url": "", "effective_trust": "local",
                  "trust_reason": "", "on_demand": False, "slots": 0, "secure_transport": True, "latency_ms": None})
    return {"local": local, "nodes": [nodes.view(n) for n in nodes.list_nodes()], "settings": nodes.settings(),
            "decisions": node_router.decisions(), "homehub": homehub.view()}


@router.get("")
async def list_all(user: User = VIEW):
    return await asyncio.to_thread(_out)


@router.get("/capacity")
async def capacity(user: User = VIEW):
    """ノードごとの空き枠 {node_id・trust・kind・models・slots_total・slots_busy・latency_ms・healthy}。"""
    return {"nodes": await asyncio.to_thread(nodes.capacity)}


# ---- 家のハブ（QnapHomeHub）。鍵は暗号化して保存し、返さない・監査にも残さない ----

def _hub_denied(db: Session, request: Request, user: User, action: str, exc: homehub.HubError) -> HTTPException:
    audit.record(db, action, user=user, resource_type="home_hub", resource_id=homehub.HUB_ID, result="denied", request=request,
                 metadata={"code": exc.code})
    return HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Hub-Code": exc.code})


@router.put("/homehub")
async def hub_connect(body: HubConnect, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """宛先と鍵を確かめて（GET /api/devices）保存する。確かめに通らなければ保存しない。機器の一覧を返す。"""
    try:
        out = await homehub.connect(body.base_url, body.api_key)
    except homehub.HubError as exc:
        raise _hub_denied(db, request, user, "home_hub.connect", exc) from exc
    audit.record(db, "home_hub.connect", user=user, resource_type="home_hub", resource_id=homehub.HUB_ID, request=request,
                 metadata={"base_url": out["base_url"], "devices": len(out["devices"])})     # 鍵は残さない
    return out


@router.post("/homehub/refresh")
async def hub_refresh(request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        return await homehub.refresh()
    except homehub.HubError as exc:
        raise _hub_denied(db, request, user, "home_hub.refresh", exc) from exc


@router.delete("/homehub")
async def hub_disconnect(request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    await asyncio.to_thread(homehub.disconnect)
    audit.record(db, "home_hub.disconnect", user=user, resource_type="home_hub", resource_id=homehub.HUB_ID, request=request)
    return homehub.view()


@router.post("/pair/discover")
async def pair_discover(body: PairDiscover, user: User = MANAGE):
    """探す: tailscale の相手と手で足した宛先の 8791 へ /pair/info（読むだけ）。"""
    return await node_pair.discover(body.hosts)


@router.post("/pair/link")
async def pair_link(body: PairLink, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """相手の AONEXIS の画面に出た 6 桁でつなぐ。登録・貸し借りの許可・起こし方までを 1 回で入れる（link/join.py）。番号・鍵は監査に残さない。
    back があれば、逆向き（相手から、この機械）も続けて入れる。そちらだけ失敗しても、つながりは残す。無ければ、前に許した物を取り消す（link/back.py）。"""
    from app.link import back, join

    try:
        node, instance_id = await join.link(body.host, body.code, username=user.username, back=body.back is not None)
    except node_pair.PairError as exc:
        audit.record(db, "inference_node.link", user=user, resource_type="inference_node", result="denied", request=request,
                     metadata={"host": body.host[:80], "code": exc.code})
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Pair-Code": exc.code}) from exc
    audit.record(db, "inference_node.link", user=user, resource_type="inference_node", resource_id=node["id"], request=request,
                 metadata={"base_url": node["base_url"], "kind": node["kind"], "trust": node["trust"],
                           "wake": (node.get("pair_auto") or {}).get("wake", "none")})
    if body.back is None:
        done = await back.take_back(instance_id)
        if done:
            audit.record(db, "inference_node.link_back", user=user, resource_type="inference_node", resource_id=node["id"], request=request, metadata=done)
        return {**await _joined(node), **({"back": done} if done else {})}
    things = body.back.model_dump()
    done, out = await asyncio.gather(back.give(node, instance_id, things.pop("addons"), things, user.id), _joined(node))
    audit.record(db, "inference_node.link_back", user=user, resource_type="inference_node", resource_id=node["id"], request=request,
                 result="success" if done["state"] == "linked" else "failed", metadata=body.back.model_dump())
    return {**out, "back": done}


async def _joined(node: dict) -> dict:
    """つないだ直後に 1 回確かめて、画面へ返す形（モデルの一覧と状態。家のハブの機器のうち、起こすのに使えそうな物）。"""
    await nodes.probe(node)
    out = nodes.view(nodes.get(node["id"]) or node)
    hub = homehub.view()           # 「SwitchBot で起こす」の初期値にする機器（機械の名前に似た物。無ければ空）
    out["homehub_suggest"] = homehub.suggest(out["name"], hub["devices"]) if hub["connected"] else ""
    return out


@router.post("/pair/info")
async def pair_info(body: PairInfo, user: User = MANAGE):
    """1 台の窓の状態を読み直す（「つなぐ」が開いたかを画面が数秒おきに見る）。読むだけ。"""
    from app.link import join

    try:
        found = (await join.look(body.host))[0] if body.via == "aonexis" else await node_pair.info_one(body.host)
    except node_pair.PairError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Pair-Code": exc.code}) from exc
    return {"found": found}


@router.post("/pair/start")
async def pair_start(body: PairStart, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """6 桁でつなぐ。新しい鍵は保留（メモリ 10 分）に置き、返すのは指紋の短い形だけ。番号・鍵は監査に残さない。"""
    try:
        out = await node_pair.start(body.host, body.code)
    except node_pair.PairError as exc:
        audit.record(db, "inference_node.pair_start", user=user, resource_type="inference_node", result="denied", request=request,
                     metadata={"host": body.host[:80], "code": exc.code})
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Pair-Code": exc.code}) from exc
    audit.record(db, "inference_node.pair_start", user=user, resource_type="inference_node", request=request,
                 metadata={"host": body.host[:80], "name": out["name"]})
    return out


@router.post("/pair/confirm")
async def pair_confirm(body: PairConfirm, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """同じ: 登録して代理へ確定を送る（失敗なら登録を消す）。違う: 保留を捨てる。"""
    if not body.match:
        node_pair.discard(body.pending_id)
        audit.record(db, "inference_node.pair_cancel", user=user, resource_type="inference_node", request=request, metadata={})
        return {"cancelled": True}
    try:
        node = await node_pair.confirm(body.pending_id, username=user.username)
    except node_pair.PairError as exc:
        audit.record(db, "inference_node.pair_confirm", user=user, resource_type="inference_node", result="denied", request=request,
                     metadata={"code": exc.code})
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Pair-Code": exc.code}) from exc
    audit.record(db, "inference_node.pair_confirm", user=user, resource_type="inference_node", resource_id=node["id"], request=request,
                 metadata={"base_url": node["base_url"], "kind": node["kind"], "on_demand": node["on_demand"],
                           "auto_filled": list((node.get("pair_auto") or {}).get("fields") or []),
                           "wake": (node.get("pair_auto") or {}).get("wake", "none")})      # 項目の名前だけ（MAC の値は残さない）
    if node_ops.paired(node)[0] and nodes.can_manage(node):
        await node_cache.push_share_url(node)       # モデルの共有の住所を渡す（失敗しても登録は成立。画面の「住所を送り直す」で再試行）
    return await _joined(node)


@router.post("", status_code=201)
async def create(body: NodeCreate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        node = await asyncio.to_thread(nodes.create, name=body.name, base_url=body.base_url, api_key=body.api_key,
                                       kind=body.kind, trust=body.trust, trust_ack=body.trust_ack, slots=body.slots,
                                       on_demand=body.on_demand, tunnel=body.tunnel, node_id=body.id, username=user.username,
                                       power=body.power, tls_fingerprint=body.tls_fingerprint or "")
    except nodes.NodeError as exc:
        audit.record(db, "inference_node.create", user=user, resource_type="inference_node", result="denied",
                     request=request, metadata={"base_url": body.base_url[:200], "reason": str(exc)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "inference_node.create", user=user, resource_type="inference_node", resource_id=node["id"],
                 request=request, metadata={"base_url": node["base_url"], "kind": node["kind"], "trust": node["trust"],
                                            "has_key": bool(node["key"])})
    await nodes.probe(node)           # 登録の直後に 1 回確かめて、モデルの一覧と状態を出す
    return nodes.view(nodes.get(node["id"]) or node)


@router.patch("/{node_id}")
async def patch(node_id: str, body: NodePatch, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    data = body.model_dump(exclude_unset=True)
    try:
        node, changed = await asyncio.to_thread(nodes.update, node_id, data, username=user.username)
    except nodes.NodeError as exc:
        audit.record(db, "inference_node.update", user=user, resource_type="inference_node", resource_id=node_id,
                     result="denied", request=request, metadata={"reason": str(exc)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # 鍵・宛先・信頼の変更は重要な操作。値は残さず、変えた項目の名前だけ残す
    audit.record(db, "inference_node.trust" if "trust" in changed else "inference_node.update", user=user,
                 resource_type="inference_node", resource_id=node_id, request=request,
                 metadata={"changed": changed, **({"trust": node["trust"]} if "trust" in changed else {})})
    if {"base_url", "key", "enabled", "tls_fingerprint"} & set(changed):
        await nodes.probe(node)
    return nodes.view(nodes.get(node_id) or node)


@router.delete("/{node_id}")
async def remove(node_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        await asyncio.to_thread(nodes.delete, node_id)
    except nodes.NodeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit.record(db, "inference_node.delete", user=user, resource_type="inference_node", resource_id=node_id, request=request)
    return {"ok": True}


@router.post("/{node_id}/probe")
async def probe_now(node_id: str, user: User = MANAGE):
    node = await asyncio.to_thread(nodes.get, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="登録されていないノードです")
    result = await nodes.probe(node)
    return {"result": {k: v for k, v in result.items() if k != "models"}, "node": nodes.view(nodes.get(node_id) or node)}


@router.post("/{node_id}/wake", status_code=202)
async def wake_now(node_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """Wake-on-LAN か家のハブ（SwitchBot）で起こす（待たずに 202 を返し、起きるまでの確認は裏で続ける。画面は status=waking を見る）。"""
    node = await asyncio.to_thread(nodes.get, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="登録されていないノードです")
    view = nodes.view(node)
    if view["status"] == "up":
        raise HTTPException(status_code=409, detail="すでに起きています")
    try:
        methods = node_wake.validate(node)          # MAC・送り先・ハブの検査（通らなければここで 422）
    except node_wake.WakeError as exc:
        audit.record(db, "inference_node.wake", user=user, resource_type="inference_node", resource_id=node_id,
                     result="denied", request=request, metadata={"reason": str(exc)})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "inference_node.wake", user=user, resource_type="inference_node", resource_id=node_id, request=request,
                 metadata={"methods": methods})
    node_wake.start(node)
    return nodes.view(nodes.get(node_id) or node)


@router.put("/settings")
async def put_settings(body: NodeSettings, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        saved = await asyncio.to_thread(nodes.set_chat_main, body.chat_main_node)
    except nodes.NodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "inference_node.settings", user=user, resource_type="inference_node", request=request,
                 metadata={"chat_main_node": saved["chat_main_node"]})
    return saved


# ---- 代理（node-agent）の遠隔の操作（ペア済みのノードだけ。約束は ControlDeckNode の CONTRACT.md）----

async def _node_or_404(node_id: str) -> dict:
    node = await asyncio.to_thread(nodes.get, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="登録されていないノードです")
    return node


async def _ops(db: Session, request: Request, user: User, node: dict, action: str, coro, metadata: dict | None = None):
    """操作を走らせ、結果を監査に残す（鍵・本文は残さない）。失敗は代理の言葉のまま返す。"""
    try:
        result = await coro
    except node_ops.OpsError as exc:
        audit.record(db, action, user=user, resource_type="inference_node", resource_id=node["id"], result="denied", request=request,
                     metadata={**(metadata or {}), "reason": exc.code or exc.message[:120]})
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Node-Op-Code": exc.code or "error"}) from exc
    audit.record(db, action, user=user, resource_type="inference_node", resource_id=node["id"], request=request, metadata=metadata or {})
    return result


def _need_primary(node: dict) -> None:
    """設定・モデル・電源・更新は、代理の主の司令塔（role=primary）の鍵だけが許される。主でなければ送らずに断る。"""
    if not nodes.can_manage(node):
        raise HTTPException(status_code=403, detail=nodes.MANAGE_DENIED_REASON, headers={"X-Node-Op-Code": "not_primary"})


@router.post("/{node_id}/power", status_code=202)
async def power(node_id: str, body: PowerBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """眠らせる・電源を切る・再起動する（代理が利用者の権限で systemctl。ゲーム中は force が要り、配信中は断る）。"""
    node = await _node_or_404(node_id)
    _need_primary(node)
    return await _ops(db, request, user, node, "inference_node.power", node_ops.power(node, body.action, body.force),
                      {"action": body.action, "force": body.force})


@router.get("/{node_id}/agent/diag")
async def agent_diag(node_id: str, user: User = MANAGE):
    node = await _node_or_404(node_id)
    try:
        return {"diag": await node_ops.diag(node), "alerts": node_ops.recent_alerts(node_id)}
    except node_ops.OpsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Node-Op-Code": exc.code or "error"}) from exc


@router.get("/{node_id}/agent/logs")
async def agent_logs(node_id: str, request: Request, source: str = "agent", lines: int = 200, db: Session = Depends(get_db),
                     user: User = MANAGE):
    node = await _node_or_404(node_id)
    return await _ops(db, request, user, node, "inference_node.agent_logs", node_ops.logs(node, source, lines), {"source": source})


@router.post("/{node_id}/agent/update", status_code=202)
async def agent_update(node_id: str, body: UpdateBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """署名つきのパッケージ（開発用は dev。版に dev の印・代理が許可したときだけ）を送る。代理が確かめ、失敗したら前の版へ戻す。"""
    node = await _node_or_404(node_id)
    _need_primary(node)
    return await _ops(db, request, user, node, "inference_node.agent_update",
                      node_ops.update(node, body.version or None, body.dev, body.allow_bad),
                      {"version": body.version or "latest", "dev": body.dev, "allow_bad": body.allow_bad})


@router.post("/{node_id}/agent/rollback", status_code=202)
async def agent_rollback(node_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    node = await _node_or_404(node_id)
    _need_primary(node)
    return await _ops(db, request, user, node, "inference_node.agent_rollback", node_ops.rollback(node))


@router.get("/{node_id}/agent/models")
async def agent_models(node_id: str, user: User = MANAGE):
    node = await _node_or_404(node_id)
    try:
        return await node_ops.models(node, "list")
    except node_ops.OpsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Node-Op-Code": exc.code or "error"}) from exc


@router.post("/{node_id}/agent/models/{action}")
async def agent_models_action(node_id: str, action: str, body: ModelArgs, request: Request, db: Session = Depends(get_db),
                              user: User = MANAGE):
    node = await _node_or_404(node_id)
    _need_primary(node)
    args = body.model_dump(exclude_none=True)
    result = await _ops(db, request, user, node, f"inference_node.models_{action}", node_ops.models(node, action, args),
                        {"model": args.get("alias") or args.get("model") or "", "delete_file": bool(args.get("delete_file"))})
    if action in ("add", "remove", "load", "unload"):
        await nodes.probe(node)
    return result


# ---- モデルの取得と保存（ControlDeckNode 0.7.0。約束は CONTRACT.md 2.3 節。推論 PC の model-share から取る）----

def _cache_error(exc: node_ops.OpsError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message, headers={"X-Node-Op-Code": exc.code or "error"})


@router.get("/{node_id}/agent/cache")
async def agent_cache(node_id: str, user: User = MANAGE):
    """保存しているモデル・容量の上限・取得の進み具合・設定（代理の GET /control/cache）と、ControlDeck が決めた共有の住所。"""
    node = await _node_or_404(node_id)
    try:
        st = await node_cache.state(node)
    except node_ops.OpsError as exc:
        raise _cache_error(exc) from exc
    url, problems = await asyncio.to_thread(node_cache.share_url_for, node)
    return {**st, "expected_share_url": url, "problems": problems, "auto_fetch": bool(node.get("auto_fetch")), "can_manage": nodes.can_manage(node)}


@router.get("/{node_id}/agent/cache/remote")
async def agent_cache_remote(node_id: str, user: User = MANAGE):
    """代理から見た共有の一覧（取れる単位）。共有に届かなければ 502。"""
    node = await _node_or_404(node_id)
    try:
        return await node_cache.remote(node)
    except node_ops.OpsError as exc:
        raise _cache_error(exc) from exc


class CacheArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    share_url: str | None = Field(default=None, max_length=200)
    max_gb: float | None = Field(default=None, ge=0, le=100000)
    reserve_gb: float | None = Field(default=None, ge=0, le=100000)
    auto_evict: bool | None = None
    fetch_while_gaming: bool | None = None
    gaming_limit_mbps: float | None = Field(default=None, ge=0, le=100000)
    limit_mbps: float | None = Field(default=None, ge=0, le=100000)
    root: str | None = Field(default=None, max_length=64)
    paths: list[str] | None = Field(default=None, max_length=64)
    dir: str | None = Field(default=None, max_length=500)
    load: str | None = Field(default=None, max_length=128)
    item_id: str | None = Field(default=None, max_length=32)
    id: str | None = Field(default=None, max_length=500)
    pinned: bool | None = None


@router.post("/{node_id}/agent/cache/push-share-url")
async def agent_cache_push(node_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """ControlDeck が決めた共有の住所をノードへ送り直す。"""
    node = await _node_or_404(node_id)
    _need_primary(node)
    res = await node_cache.push_share_url(node)
    audit.record(db, "inference_node.cache_share_url", user=user, resource_type="inference_node", resource_id=node["id"], request=request,
                 result="ok" if res["ok"] else "denied", metadata={"share_url": res.get("share_url", "")})
    return res


@router.post("/{node_id}/agent/cache/{action}")
async def agent_cache_action(node_id: str, action: str, body: CacheArgs, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """settings・fetch・cancel・pin・remove（主の司令塔の鍵だけ）。住所は家の中だけ（代理が断る）。"""
    node = await _node_or_404(node_id)
    _need_primary(node)
    args = body.model_dump(exclude_none=True)
    result = await _ops(db, request, user, node, f"inference_node.cache_{action}", node_cache.act(node, action, args),
                        {k: v for k, v in args.items() if k in ("share_url", "root", "dir", "id", "max_gb", "auto_evict", "fetch_while_gaming")})
    await nodes.probe(node)
    return result
