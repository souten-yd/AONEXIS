"""手元の側: 借りている Add-on の画面を、手元の /addon-frame/<Add-on>/… にそのまま出す。約束は docs/one-desk.md「借りた Add-on の画面」。

- だれが・どの画面を開けるかは proxy.py が、手元の cookie と bridge session で確かめる。ここは、上流を「相手の AONEXIS の同じ口」に替えるだけ
  （相手の口は desk.py の addon-frame。通信・相手の答えを信じない扱い・WebSocket は at.py をそのまま使う）。使えるのは、ほかの機械の物と同じで管理者だけ。
- 手元の token・Cookie・Authorization は相手へ渡らない（desk.PASSED の見出しだけ）。相手では、許可した管理者として、相手の AONEXIS が自分の Add-on へ渡す。
- ファイル: Add-on は grant を相手の AONEXIS へ引き替えに行くので、手元で選んだ物（手元の grant）を、相手で通じる grant に替える（pass_grant）。
  読む物は今ある預かりで送る。書き出しは、相手の箱に確定した物を取って、選んだ書き出し先へ置く（貸し出しの受け取りと同じ置き方。remote_run._receive_file）。
"""
from __future__ import annotations

import asyncio
import collections
import hashlib
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import Request, WebSocket
from fastapi.responses import Response

from app.addon_runtime import grants
from app.addons import at, desk, desk_copy, registry, remote, remote_run
from app.addons.lending import _GRANT
from app.addons.proxy import MAX_REQUEST_BYTES
from app.addons.remote import RemoteError, opaque
from app.models_mgmt import nodes

logger = logging.getLogger("control_deck.addon_screen")

POLL_S = 2.0                             # 書き出しが確定したかを、相手へ聞く間（選んでから・最後に届いてから EAGER_S まで。その後は SLOW 倍あける）
EAGER_S = 600.0
SLOW = 5
TRIES = 3                                # 中身が壊れていた・形が違う 1 つを取り直す回数。過ぎたら、その 1 つだけ諦める
RENAMES = 20                             # 同じ名前の書き出しが重なったとき、名前を選び直す回数
NOTES_S = 600.0                          # 届いた知らせを、画面へ出す長さ
ADMIN = "settings.manage"
_GONE = ("box_not_found", "lend_not_allowed", "lend_not_approved", "lend_pending", "lend_owner_unavailable", "addon_not_lent")       # 待っても届かない
_watching: dict[str, asyncio.Task] = {}                        # 箱 → 待っている仕事
_notes: collections.deque[dict[str, Any]] = collections.deque(maxlen=50)


def _not_admin() -> RemoteError:
    return RemoteError("desk_not_allowed", "ほかの機械で動く Add-on の画面は、管理者だけが開けます", 403)


# ---------------------------------------------------------------- 様子
async def state(addon_id: str, admin: bool) -> dict[str, Any]:
    """画面を出せるか。screen は at の機械の一覧と同じ字（at.told: ready・asleep・not_allowed・old_version・unreachable）か、gaming・streaming（相手がゲーム中・配信中）・
    forbidden（管理者でない）・missing（登録が無い）。
    寝ているかを調べるために、起こさない。delivered は、この Add-on の書き出しで、手元へ届いた・届かなかった物の知らせ。"""
    machine = await asyncio.to_thread(registry.machine_of, addon_id)
    node = await asyncio.to_thread(nodes.get, machine) if machine else None
    if not admin:
        return {"screen": "forbidden", "message": str(_not_admin()), "delivered": []}
    if node is None or node.get("provider") or not node.get("enabled", True):
        return {"screen": "missing", "message": "借りている機械の登録が消えているか、無効になっています", "delivered": []}
    error = await at._trouble(node, addon_id)  # noqa: SLF001
    now = time.time()
    said = error.data.get("playing") if error else None            # gaming・streaming（相手が使用中で断った。つながらないのとは違う）
    return {"screen": said or at.told(error), "message": str(error or ""), "delivered": [note for note in _notes if note["addon"] == addon_id and now - note["at"] < NOTES_S]}


# ---------------------------------------------------------------- 画面の通信
async def _body(node: dict, request: Request) -> tuple[bytes | None, dict[str, str]]:
    """相手へ渡す本文と、足す見出し。1 回で送れる大きさ（desk.BODY_LIMIT）を超える本文は、今ある預かりで先に送り、その id を渡す。"""
    if request.method == "GET":
        return None, {}
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_REQUEST_BYTES:
            raise RemoteError("body_too_large", f"1 回に送れるのは {MAX_REQUEST_BYTES // 1024 ** 2} MiB までです", 413)
    if len(body) <= desk.BODY_LIMIT:
        return bytes(body), {}
    digest = (await asyncio.to_thread(hashlib.sha256, body)).hexdigest()
    async with remote.Link(node) as link:
        held = await remote_run.upload(link, lambda size, offset: bytes(body[offset:offset + size]), f"{desk.HELD}{uuid.uuid4().hex}.bin", len(body), digest, lambda *_said: None)
    return b"", {desk.BODY: held}


async def answer(machine: str, addon_id: str, path: str, request: Request, permissions: set[str], add: dict[str, str]) -> Response:
    """画面の 1 回の頼みを、相手の同じ口へ渡す。add は、手元が必ず付ける見出し（画面の cookie など）。"""
    node: dict = {}
    try:
        if ADMIN not in permissions:
            raise _not_admin()
        node = await at._machine(machine)  # noqa: SLF001
        body, ask = await _body(node, request)
    except RemoteError as exc:
        refusal = at._refusal(await at._said(node, exc) if node else exc)  # noqa: SLF001
        refusal.headers.update(add)
        return refusal
    return at.Through(node, request, f"addon-frame/{addon_id}/{path}", body, ask=ask, add=add)


async def join(websocket: WebSocket, machine: str, addon_id: str, path: str, permissions: set[str], offered: list[str], bridge: str | None) -> None:
    """画面の WebSocket を、相手の同じ口へつなぐ。bridge は手元の印なので、相手へは渡さず、相手が protocol を選ばなければ画面へそのまま返す。"""
    if ADMIN not in permissions:
        return await websocket.close(4403)
    await at._join(websocket, machine, f"addon-frame/{addon_id}/{path}", offered=offered, chosen_else=bridge)  # noqa: SLF001


# ---------------------------------------------------------------- ファイル
async def pass_grant(addon_id: str, grant_id: str, user_id: int) -> dict[str, Any]:
    """手元で選んだ物（手元の grant）を、相手の Add-on に通じる grant に替える。読む物は送り終えてから、書き出しは箱を作ってもらって返す。"""
    machine = await asyncio.to_thread(registry.machine_of, addon_id)
    if not machine:
        raise RemoteError("addon_here", "この Add-on は、この機械で動いています", 409)
    papers = remote_run._Papers(addon_id, [grant_id], subject=str(user_id), actor_user_id=user_id, grant_ids=None)  # noqa: SLF001
    try:
        value = (await asyncio.to_thread(papers.check))[grant_id]          # 持ち主・Add-on・期限・選んだときのままか。Add-on が自分で読むときと同じ確かめ
        node = await desk_copy.reach(machine)
        if value["kind"] == "read":
            desk_copy._need_hand(node)  # noqa: SLF001
            try:
                fd, size, digest = await asyncio.to_thread(papers.open, grant_id)
            except (OSError, grants.GrantError) as exc:
                raise RemoteError("grant_unavailable", f"渡す資料を読めません: {exc}", 403) from exc
        async with desk_copy.DeskLink(node) as link:
            upload = await remote_run.upload(link, fd, value["name"], size, digest, lambda *_said: None) if value["kind"] == "read" else ""
            made = await link.call("POST", "/desk/grants", json={"addon": addon_id, "upload_id": upload})
    finally:
        await asyncio.to_thread(papers.close)
    far, until = made.get("grant_id"), made.get("expires_at")
    if not isinstance(far, str) or not _GRANT.fullmatch(far) or not isinstance(until, (int, float)):
        raise RemoteError("lender_invalid_response", f"{node['name']} の答えの形が違います")
    until = min(float(until), float(value["expires_at"]))
    if value["kind"] == "export":
        entry = {"machine": node["id"], "node_created_at": node.get("created_at"), "addon": addon_id, "box": opaque(made.get("box")), "destination": value, "since": time.time(), "until": until}
        await asyncio.to_thread(_remember, entry)
        _watch(entry)
    return {"grant_id": far, "kind": value["kind"], "name": value["name"], "size": value.get("size"), "expires_at": until}


def _waiting() -> list[dict[str, Any]]:
    return [row for row in remote.load().get("screens", []) if isinstance(row, dict)]


def _remember(entry: dict[str, Any]) -> None:
    remote.update(lambda raw: raw.setdefault("screens", []).append(entry))


def _forget(box: str) -> None:
    def change(raw: dict[str, Any]) -> None:
        raw["screens"] = [row for row in raw.get("screens", []) if row.get("box") != box]
    remote.update(change)


def _watch(entry: dict[str, Any]) -> None:
    if entry["box"] not in _watching:
        task = _watching[entry["box"]] = remote_run._spawn(_deliver(entry))  # noqa: SLF001
        task.add_done_callback(lambda _task: _watching.pop(entry["box"], None))


def resume(node: dict) -> None:
    """起動し直した後・相手が起きた後に、待っていた書き出しの続きを始める（remote.catalog が、相手が答えたときに呼ぶ）。"""
    for entry in _waiting():
        if entry.get("machine") == node["id"] and entry.get("node_created_at") == node.get("created_at"):
            _watch(entry)


def _vacant(destination: dict[str, Any], name: str) -> str:
    """書き出し先で空いている名前。同じ名前があれば、上書きせずに番号を付ける。"""
    folder, path = grants.resolved_grant(destination), Path(name)
    return next(candidate for candidate in (name, *(f"{path.stem} ({number}){path.suffix}" for number in range(2, 1000))) if not os.path.lexists(folder / candidate))


def _taken(destination: dict[str, Any], name: str) -> bool:
    return os.path.lexists(grants.resolved_grant(destination) / name)


def _label(name: object) -> str:
    """知らせに出す名前。置けなかった物の名前は相手の字のままなので、画面を乱す字（改行・向きを変える字）を除く。"""
    return "".join(ch for ch in str(name or "") if ch.isprintable())[:120]


def _note(entry: dict[str, Any], name: str, error: str = "") -> None:
    _notes.append({"id": uuid.uuid4().hex, "addon": entry["addon"], "at": time.time(), "name": _label(name),
                   "folder": Path(str(entry["destination"].get("path") or "")).name, "error": error})


def _run(entry: dict[str, Any]) -> str:
    return f"screen-{entry['box']}"


async def _take(link: remote.Link, entry: dict[str, Any], raw: dict[str, Any]) -> None:
    """確定した書き出し 1 つを、書き出し先へ置く。前に置いた物（相手に消してもらう頼みだけが届かなかった）は、置き直さず、知らせも出さない。
    同じフォルダへ同じ名前の書き出しが重なると、名前を選んでから置くまでの間に、ほかの 1 つが先にその名前を取る。断られたら名前を選び直す（取った中身はそのまま使う）。"""
    item, destination = remote_run._file_item(raw), entry["destination"]  # noqa: SLF001
    known = await asyncio.to_thread(grants.asset_record, item["asset_id"])
    if known is not None and (known.get("addon_id"), known.get("owner_user_id")) == (entry["addon"], destination["owner_user_id"]):
        return
    for _ in range(RENAMES):
        name = await asyncio.to_thread(_vacant, destination, item["name"])
        try:
            await remote_run._receive_file(link, {"run": _run(entry), "base": f"/desk/grants/{entry['box']}", "addon": entry["addon"], "job_id": None},  # noqa: SLF001
                                           {**raw, "name": name, "destination": destination})
        except (grants.GrantError, FileExistsError):     # 置く前の確かめ（GrantError）か、置く瞬間（上書きしない link の FileExistsError）に、名前を取られていた
            if not await asyncio.to_thread(_taken, destination, name):
                raise                                    # 名前の重なりではない（書き出し先が消えた・空きが無い）
            continue
        return _note(entry, name)
    raise grants.GrantError("同じ名前の書き出しが重なり、空いている名前を取れませんでした")


async def _deliver(entry: dict[str, Any]) -> None:
    """箱へ確定した書き出しを待ち、手元の書き出し先へ置く。寝ている相手は起こさず、起きるのを待つ。箱は、選んだ許可の期限まで開けておく
    （Add-on が、1 つ目の後しばらくして 2 つ目を書き出しても届く）。置けない・壊れている 1 つは、その 1 つだけ諦めて知らせ、後ろの物を止めない。"""
    box, done, failed, strikes, last = entry["box"], set(), set(), {}, float(entry["since"])

    async def give_up(key: str, raw: dict[str, Any], why: str) -> None:
        failed.add(key)
        await asyncio.to_thread(lambda: remote_run._part(_run(entry), key).unlink(missing_ok=True))  # noqa: SLF001 - 取りかけを残さない
        _note(entry, raw.get("name"), why)

    while time.time() < entry["until"]:
        node = await asyncio.to_thread(nodes.get, entry["machine"])
        if node is None or node.get("created_at") != entry["node_created_at"]:
            break
        if await asyncio.to_thread(at._away, node) is None:  # noqa: SLF001
            try:
                async with desk_copy.DeskLink(node) as link:
                    for raw in (await link.call("GET", f"/desk/grants/{box}")).get("files") or []:
                        key = raw.get("id") if isinstance(raw, dict) else None
                        if not isinstance(key, str) or key in failed:
                            continue
                        if key not in done:
                            try:
                                await _take(link, entry, raw)
                            except (grants.GrantError, OSError) as exc:       # 置けない（書き出し先が消えた・空きが無い）。待っても変わらないので、この 1 つは諦める
                                await give_up(key, raw, str(exc) or exc.__class__.__name__)
                                continue
                            except RemoteError as exc:
                                if exc.code not in ("checksum_mismatch", "lender_invalid_response"):
                                    raise
                                strikes[key] = strikes.get(key, 0) + 1
                                if strikes[key] >= TRIES:
                                    await give_up(key, raw, str(exc))
                                continue
                            done.add(key)
                            last = time.time()
                        try:                             # 置いた物は、相手の箱から消してもらう。前にこの頼みが切れた物は、置き直さずに、ここでもう一度頼む
                            await link.call("DELETE", f"/desk/grants/{box}", params={"file": key})
                        except RemoteError as exc:
                            if exc.code in _GONE:
                                raise
            except RemoteError as exc:
                if exc.code in _GONE:
                    break
                if not exc.transient and exc.code != "lender_busy":
                    logger.info("借りた画面の書き出しを受け取れません node=%s code=%s", entry["machine"], exc.code)
            except httpx.HTTPError:
                pass                                     # 切れた。途中まで取った分は残っていて、次に続きから取る
        await asyncio.sleep(POLL_S if time.time() - last < EAGER_S else POLL_S * SLOW)
    await asyncio.to_thread(_forget, box)
    node = await asyncio.to_thread(nodes.get, entry["machine"])
    if node is not None and not failed:                  # 置けなかった物がある箱は、相手の掃除（3 日）まで残す
        try:
            async with desk_copy.DeskLink(node) as link:
                await link.call("DELETE", f"/desk/grants/{box}")
        except (RemoteError, httpx.HTTPError):
            pass                                         # 相手が 3 日で消す


def reset_for_tests() -> None:
    for task in _watching.values():
        task.cancel()
    _watching.clear()
    _notes.clear()
