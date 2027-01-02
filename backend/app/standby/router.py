"""控え（ミラー）と交代の口。中身は peer.py（控えの側）・link.py（司令塔の側）・leftover.py。

- router: 司令塔が控えに対して使う口（/api/v1/llm/v1/lend/standby/…）。ゲートウェイの鍵に加えて、見出し X-Control-Deck-Standby の秘密の値を見る。
- admin_router: 両方の機械の管理者の画面（/api/v1/standby）。settings.manage・監査つき。/standby/banner だけは、ログインした人の全員に答える。
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field

from app.addons.lending import LendError as StandbyError
from app.addons.lending_router import BorrowerRequest, LendRoute, Strict, _gateway_key, _read
from app.addons.remote import RemoteError
from app.audit import service as audit
from app.database import SessionLocal
from app.models import User
from app.security.deps import get_current_user, require_permission
from app.security.localhost import bearer_of
from app.standby import facts, incoming, leftover, link, manifest, peer, role, snapshot, swap
from app.standby.snapshot import BLOCK, Changed

router = APIRouter(prefix="/llm/v1/lend/standby", tags=["standby"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])
Secret = Annotated[str, Header(alias=peer.HEADER, max_length=200)]


async def _commander(secret: Secret = "") -> dict[str, Any]:
    return await asyncio.to_thread(peer.session, secret)


Commander = Annotated[dict[str, Any], Depends(_commander)]
Wait = Annotated[float, Query(ge=0, le=60, allow_inf_nan=False)]


class KeyBody(Strict):
    key: str = Field(max_length=200, repr=False)


class OnBody(Strict):
    on: bool


class YieldBody(Strict):
    epoch: int = Field(ge=1, le=10 ** 9)
    frozen: str | None = Field(default=None, max_length=64)


class BlocksBody(Strict):
    blocks: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(min_length=1, max_length=snapshot.PACK // BLOCK)


@router.post("/ask", status_code=201)
async def ask(request: Request) -> dict[str, Any]:
    body = BorrowerRequest.model_validate_json(await _read(request, 16 * 1024))
    return await asyncio.to_thread(peer.ask, body.name, body.instance_id, bearer_of(request))


@router.get("/who")
def who() -> dict[str, Any]:
    """役・機械の印・だれの控えか。頼む前に、何も書かずに相手を確かめる（許可は要らない。ゲートウェイの鍵だけ）。"""
    return peer.who()


@router.post("/withdraw")
async def withdraw(secret: Secret = "") -> dict[str, Any]:
    """頼んだ側が、許可を待っている頼みを取り下げる。"""
    return await asyncio.to_thread(peer.withdraw, secret)


@router.get("/me")
def me(secret: Secret = "", role: Annotated[str, Query(pattern="^(|active|standby|stopped)$")] = "",
       addons: Annotated[str, Query(max_length=8000)] = "") -> dict[str, Any]:
    """role は、聞いてきた司令塔の役（この機械からは聞きに行けないので、教えてもらう）。"""
    return peer.me(secret, role, addons)


@router.put("/key")
async def put_key(request: Request, commander: Commander) -> dict[str, Any]:
    body = KeyBody.model_validate_json(await _read(request, 1024))
    held = await asyncio.to_thread(peer.put_key, body.key)
    await asyncio.to_thread(peer.audit_as, "standby.key", commander)
    return held


@router.put("/manifest")
async def put_manifest(request: Request, commander: Commander, offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    return {"size": await asyncio.to_thread(incoming.add_manifest, offset, await _read(request, snapshot.PACK))}


@router.post("/copies", status_code=202)
async def begin_copy(commander: Commander) -> dict[str, Any]:
    """PUT /manifest で送り終えた目録の写しを、受け取り始める。"""
    head, items = await incoming.stored_manifest()
    await asyncio.to_thread(peer.ready_for, head)
    return incoming.begin(head, items).view()


@router.get("/copies/{copy_id}")
async def copy_state(copy_id: str, commander: Commander, wait: Wait = 0, limit: Annotated[int, Query(ge=1, le=5000)] = 1000) -> dict[str, Any]:
    made = incoming.current(copy_id)
    await made.settled(wait)
    missing = await asyncio.to_thread(made.missing, limit) if made.state == "receiving" else []
    return {**made.view(), "missing": [block.hex() for block in missing], "copy": made.copy.id if made.copy else None}


@router.post("/copies/{copy_id}/blocks")
async def put_blocks(copy_id: str, request: Request, commander: Commander) -> dict[str, Any]:
    made = incoming.current(copy_id)
    return {"left": await asyncio.to_thread(made.put, await _read(request, snapshot.PACK + BLOCK))}


@router.post("/copies/{copy_id}/finish", status_code=202)
async def finish_copy(copy_id: str, commander: Commander) -> dict[str, Any]:
    return incoming.finish(copy_id).view()


@router.post("/freeze")
async def freeze(request: Request, commander: Commander) -> dict[str, Any]:
    body = OnBody.model_validate_json(await _read(request, 1024))
    return await asyncio.to_thread(peer.freeze, body.on)


@router.post("/snapshots", status_code=202)
def make_snapshot(commander: Commander) -> dict[str, Any]:
    if not role.frozen():
        raise StandbyError(409, "not_frozen", "書き込みを止めてから、写しを頼んでください")
    return peer.make_snapshot()


@router.get("/snapshots/{snapshot_id}")
async def snapshot_state(snapshot_id: str, commander: Commander, wait: Wait = 0) -> dict[str, Any]:
    made, state, error = await peer.snapshot(snapshot_id, wait)
    return {"id": made.id, "state": state, "error": error}


async def _ready(snapshot_id: str) -> snapshot.Snapshot:
    made, state, error = await peer.snapshot(snapshot_id)
    if state != "ready":
        raise StandbyError(409, "snapshot_not_ready", error or "写しの元を作っている途中です")
    return made


@router.get("/snapshots/{snapshot_id}/items")
async def snapshot_items(snapshot_id: str, commander: Commander) -> StreamingResponse:
    made = await _ready(snapshot_id)

    def lines() -> Iterator[bytes]:
        yield from made.lines()

    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@router.post("/snapshots/{snapshot_id}/blocks")
async def snapshot_blocks(snapshot_id: str, request: Request, commander: Commander) -> Response:
    body = BlocksBody.model_validate_json(await _read(request, 64 * 1024))
    made = await _ready(snapshot_id)
    try:
        data = await asyncio.to_thread(made.pack, [bytes.fromhex(block) for block in body.blocks])
    except Changed as exc:
        raise StandbyError(409, "snapshot_changed", "写している間に中身が変わりました") from exc
    return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.post("/yield")
async def hand_over(request: Request, commander: Commander) -> dict[str, Any]:
    body = YieldBody.model_validate_json(await _read(request, 1024))
    result = await asyncio.to_thread(peer.hand_over, body.epoch, body.frozen)
    await asyncio.to_thread(peer.audit_as, "standby.yield", commander, epoch=body.epoch)
    return result


# ---------------------------------------------------------------- 画面
class AdminRoute(LendRoute):
    """相手の機械が断った・切れたときの理由も、同じ形で返す。"""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                return await handle(request)
            except RemoteError as exc:
                return JSONResponse({"detail": {"code": exc.code, "message": str(exc)}}, exc.status)

        return wrapped


admin_router = APIRouter(prefix="/standby", tags=["standby"], route_class=AdminRoute)
Manager = Annotated[User, Depends(require_permission("settings.manage"))]


class NodeBody(Strict):
    node: str = Field(min_length=1, max_length=40)


class CopyBody(Strict):
    copy_id: str = Field(min_length=1, max_length=60)
    force: bool = False


class ReturnBody(Strict):
    force: bool = False


class SettingsBody(Strict):
    interval_min: int | None = Field(default=None, ge=0, le=24 * 60)
    after_work: bool | None = None
    before_sleep: bool | None = None
    daily: str | None = Field(default=None, pattern=r"^(|([01]\d|2[0-3]):[0-5]\d)$")
    projects: bool | None = None


class TakeBody(Strict):
    ids: list[str] = Field(min_length=1, max_length=leftover.LIMIT)


def _record(action: str, user: User, request: Request, **metadata: Any) -> None:
    with SessionLocal() as db:
        audit.record(db, action, user=user, resource_type="standby", request=request, metadata=metadata)


def _overview() -> dict[str, Any]:
    return {**{key: value for key, value in facts().items() if key != "key"}, "configured": role.load()["peer"] is not None, "problem": manifest.problem(),
            "projects_at": _projects_at(), "commander": link.overview(), "standby": peer.overview(), "kept": swap.kept(), "last_swap": swap.last()}


def _projects_at() -> str:
    """プロジェクトを置いてある、ほかの機械の名前（この機械にあれば空）。"""
    return str((role.load()["projects_at"] or {}).get("name") or "")


@admin_router.get("")
def standby_overview(user: Manager) -> dict[str, Any]:
    return _overview()


@admin_router.get("/banner")
def standby_banner(user: Annotated[User, Depends(get_current_user)]) -> dict[str, Any]:
    """画面の上に出す知らせ（控えのとき・書き込みを止めているとき）。"""
    state = role.load()
    known = state["peer"] or {}
    # unmirrored: 代わりに表になったまま、写しがどこにも無い（前の司令塔が戻すか、この機械が表を続けると決めるまで）。名前は、前の司令塔
    return {"role": state["role"], "active_name": known.get("name", "") if state["role"] == "standby" else "", "frozen": role.frozen(),
            "projects_at": _projects_at(), "unmirrored": known.get("name", "") if state["role"] == "active" and known.get("permit_id") else ""}


@admin_router.post("/request")
async def request_standby(body: NodeBody, request: Request, user: Manager) -> dict[str, Any]:
    await link.request(body.node)
    await asyncio.to_thread(_record, "standby.ask", user, request, node=body.node)
    return await asyncio.to_thread(_overview)


@admin_router.post("/look")
async def look(user: Manager) -> dict[str, Any]:
    if role.load()["reverse"]:
        await link.reverse_look()
    else:
        await link.look()
    return await asyncio.to_thread(_overview)


@admin_router.post("/reverse")
async def reverse(body: NodeBody, request: Request, user: Manager) -> dict[str, Any]:
    """代わりに表になっている機械が、このまま表を続ける: 前の司令塔へ、控えになってほしいと頼む。"""
    await link.reverse_request(body.node)
    await asyncio.to_thread(_record, "standby.reverse.ask", user, request, node=body.node)
    return await asyncio.to_thread(_overview)


@admin_router.delete("/reverse")
async def cancel_reverse(request: Request, user: Manager) -> dict[str, Any]:
    await link.reverse_cancel()
    await asyncio.to_thread(_record, "standby.reverse.cancel", user, request)
    return await asyncio.to_thread(_overview)


@admin_router.delete("/peer")
async def forget_standby(request: Request, user: Manager) -> dict[str, Any]:
    await asyncio.to_thread(link.forget)
    await asyncio.to_thread(_record, "standby.forget", user, request)
    return await asyncio.to_thread(_overview)


@admin_router.put("/settings")
def change_settings(body: SettingsBody, request: Request, user: Manager) -> dict[str, Any]:
    values = body.model_dump(exclude_none=True)
    link.settings(values)
    _record("standby.settings", user, request, **values)
    return _overview()


@admin_router.post("/copy", status_code=202)
async def copy_now(request: Request, user: Manager) -> dict[str, Any]:
    """いま写す。終わるのを待たない（様子は GET で見る）。"""
    if link.sending():
        raise StandbyError(409, "copying", "もう写しています")
    link.start("画面から")
    await asyncio.to_thread(_record, "standby.copy", user, request)
    return await asyncio.to_thread(_overview)


@admin_router.post("/return", status_code=202)
async def take_back(body: ReturnBody, request: Request, user: Manager) -> dict[str, Any]:
    await link.take_back(user.id, force=body.force)
    await asyncio.to_thread(_record, "standby.return", user, request, force=body.force)
    return await asyncio.to_thread(_overview)


@admin_router.post("/requests/{permit_id}/approve")
def approve(permit_id: str, request: Request, user: Manager) -> dict[str, Any]:
    row = peer.approve(permit_id, user.id)
    _record("standby.approve", user, request, name=row["name"])
    return _overview()


@admin_router.delete("/requests/{permit_id}")
def revoke(permit_id: str, request: Request, user: Manager, force: bool = False) -> dict[str, Any]:
    """頼みを断る・控えをやめる。force は、表の間に、司令塔が控えなのを確かめられなくてもやめる。"""
    row = peer.revoke(permit_id, force)
    _record("standby.deny" if row["state"] == "pending" else "standby.revoke", user, request, name=row["name"])
    return _overview()


@admin_router.post("/takeover", status_code=202)
def take_over(body: CopyBody, request: Request, user: Manager) -> dict[str, Any]:
    peer.take_over(body.copy_id, user.id, body.force)
    _record("standby.takeover", user, request, copy=body.copy_id, force=body.force)
    return _overview()


@admin_router.post("/resume")
async def resume(request: Request, user: Manager, body: ReturnBody = ReturnBody()) -> dict[str, Any]:
    """入れ替えずに、いまのデータのまま、もう一度表になる。2 台が同時に表にならないよう、相手が控えなのを確かめる。force は、確かめられなくても進む。"""
    if (role.load()["peer"] or {}).get("node"):
        await link.lead(force=body.force)
    else:
        await asyncio.to_thread(peer.resume, body.force)
    await asyncio.to_thread(_record, "standby.resume", user, request, force=body.force)
    return await asyncio.to_thread(_overview)


@admin_router.get("/kept/{name}/conversations")
def left_conversations(name: str, user: Manager) -> dict[str, Any]:
    return {"conversations": leftover.find(name, user.username)}


@admin_router.post("/kept/{name}/conversations")
def take_conversations(name: str, body: TakeBody, request: Request, user: Manager) -> dict[str, Any]:
    count = leftover.take(name, user.username, body.ids)
    _record("standby.leftover", user, request, kept=name, count=count)
    return {"taken": count, "conversations": leftover.find(name, user.username)}


@admin_router.delete("/kept/{name}")
def drop_kept(name: str, request: Request, user: Manager) -> dict[str, Any]:
    try:
        swap.drop_kept(name)
    except KeyError as exc:
        raise StandbyError(404, "kept_unknown", "この古いデータはもうありません") from exc
    _record("standby.kept.delete", user, request, kept=name)
    return _overview()
