"""司令塔の側。控えにする機械へ許可を頼み、写しを送り、戻すときは中身を取りに行く。向きはいつもこちらから。

通信は貸し借りと同じ部品（addons/remote.Link）。復号の鍵と写しは、守られた道（証明書のピン留め・VPN・この機械の中）でだけ送る。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

from app.addons import remote
from app.addons.lending import LendError as StandbyError
from app.addons.remote import RemoteError
from app.elapsed import since
from app.models_mgmt import nodes
from app.placement import wake
from app.security import crypto, keystore
from app.standby import addons_here, incoming, peer, restart, role, same_version, snapshot, swap
from app.standby.snapshot import BLOCK, Changed, Snapshot

logger = logging.getLogger("control_deck.standby")

TICK_SECONDS = 20
LOOK_EVERY = 60                         # 起きている控えの役を確かめる間隔
LEAVE_WAIT = 2                          # 止まるときに、控えへ知らせる時間の上限
START_WAIT = 15                         # 起動の直後、相手に役を聞く時間の上限
AFTER_WORK_GAP = 10 * 60                # 仕事が終わるたびに写す間隔の下限
RETRY_AFTER = 5 * 60                    # 失敗した後、次に自分から試すまで
POLL = 20                               # 1 回の問い合わせで待つ秒数
WAIT_LIMIT = 30 * 60                    # 相手の確かめ（SHA-256・quick_check）を待つ上限
ROUNDS = 5                              # 写している間に元が変わったとき、作り直す回数
MISSING = 2000                          # 1 回に聞く足りない塊の数

_busy = asyncio.Lock()
_work: dict[str, Any] = {}              # いま・最後の様子 {state, message, at}
_back: dict[str, Any] = {}              # 戻す支度の様子
_seen: dict[str, Any] = {}              # 控えの最後の答え（役・版・写し）と時刻
_asked = 0.0                            # 最後に自分から写そうとした時刻
_was_busy = False
_after_work = False


class StandbyLink(remote.Link):
    prefix, header, refused = "/lend/standby", peer.HEADER, "standby_not_approved"
    who = wake.BOOKED                  # 毎日の写しは、「休んでいる機械」の設定で止めない

    def record(self) -> dict[str, Any]:
        return _peer() or {}

    def forget(self) -> None:
        row = _peer()
        if row and row.get("secret") == self._sealed:
            role.update(peer={**row, "secret": "", "code": "", "state": "revoked"})

    def not_allowed(self, row: dict[str, Any]) -> RemoteError:
        return RemoteError("standby_not_approved", f"{self.name} の側で、控えの許可がありません。もう一度頼んでください", 409)


class ReverseLink(StandbyLink):
    """向きを変える頼みの相手（前の司令塔）。許可の記録は reverse に置く。peer（前の司令塔への許可）には触れない。"""

    def record(self) -> dict[str, Any]:
        return _reverse() or {}

    def forget(self) -> None:
        """相手が、この秘密の値を知らないと答えた（断った・10 分で切れた・許可を消した）。このときだけ、秘密の値を捨てる。"""
        row = _reverse()
        if row and row.get("secret") == self._sealed:      # 取り下げている途中だったなら、もう済んでいる
            role.update(reverse=None if row.get("state") == "withdrawing" else {**row, "secret": "", "code": "", "state": "refused", "message": ""})


def _peer() -> dict[str, Any] | None:
    """控えにした（頼んだ）機械。この機械が控えの側なら None。"""
    row = role.load()["peer"]
    return row if row and row.get("node") else None


def _node() -> dict[str, Any]:
    row = _peer()
    node = nodes.get(row["node"]) if row else None
    if row is None or node is None or node.get("created_at") != row.get("node_created_at"):
        raise StandbyError(404, "no_standby", "控えにする機械を、まだ決めていません")
    _need_safe(node)
    return node


def _need_safe(node: dict[str, Any]) -> None:
    if not nodes.is_hand(node) or not nodes.secure_transport(node):
        raise StandbyError(409, "unsafe_route", f"{node['name']} への道が暗号化されていないので、写しを送れません。設定の「別の機械」で、証明書のピン留めか VPN を使ってください")


# ---------------------------------------------------------------- 許可
async def request(node_id: str) -> None:
    """控えになってほしいと頼む。両方の画面に同じ 6 桁が出る。"""
    node = nodes.get(node_id)
    if node is None or node.get("provider"):
        raise StandbyError(404, "node_unknown", "その機械は登録されていません")
    await asyncio.to_thread(_need_safe, node)
    if role.load()["role"] != "active" or (role.load()["peer"] or {}).get("permit_id"):
        raise StandbyError(409, "not_active", "この機械は控えなので、ほかの機械を控えにはできません")
    async with StandbyLink(node, asking=True) as link:
        body = await link.call("POST", "/ask", json={"name": remote.own_name(), "instance_id": role.instance_id()})
    secret, code = body.get("secret"), str(body.get("code") or "")
    if not isinstance(secret, str) or not 16 <= len(secret) <= 512 or not re.fullmatch(r"\d{6}", code):
        raise RemoteError("lender_invalid_response", f"{node['name']} の答えの形が違います")
    role.update(peer={"node": node_id, "name": node["name"], "node_created_at": node.get("created_at"), "secret": keystore.seal(secret),
                      "code": code, "state": "pending", "expires_at": time.time() + float(body.get("expires_in") or 600)},
                last_copy=None, shared_until=None)
    _seen.clear()


def forget() -> None:
    """控えをやめる（この機械の側の記録だけ。相手に残る許可は、相手の画面で消す）。"""
    if role.load()["role"] != "active":
        raise StandbyError(409, "not_active", "いまは相手が表です。先に、こちらを表に戻してください")
    role.update(peer=None, last_copy=None, shared_until=None)
    _seen.clear()
    _work.clear()


# ---------------------------------------------------------------- 向きを変える（代わりに表になった機械が、表を続ける）
# 頼んでから相手が許可するまで、この機械の役・番号・前の司令塔への許可は変えない。だから、断られた・切れた・途中で止まったときは、
# 前の形のまま（前の司令塔の「こちらを表に戻す」も使える）。相手が許可した（= 相手がこの機械の控えになった）のを見てから、
# この機械の記録を 1 回の書き込みで替える。役はどちらも変わらないので、2 台が同時に表になる組は通らない（docs/design-standby.md の表）。
# 頼みの秘密の値は、相手が「知らない」と答えたときにだけ捨てる。相手が許可済み・分からない間に捨てると、相手だけがこの機械の控えになり、
# この機械からは二度と届かない（相手の出口が「控えをやめる」＝ 2 台とも表、だけになる）。
_turning = asyncio.Lock()               # 画面の確かめと見張りが、同じ頼みを同時に進めない


def _reverse() -> dict[str, Any] | None:
    row = role.load()["reverse"]
    return row if isinstance(row, dict) else None


def returning() -> bool:
    return _back.get("state") in ("running", "restart")


def _leading_for() -> dict[str, Any]:
    """前の司令塔の代わりに表になっている間の、その司令塔への許可の行。違えば断る。"""
    state = role.load()
    permit_id = (state["peer"] or {}).get("permit_id")
    permit = next((row for row in peer.permits.rows() if row["state"] == "approved" and row["id"] == permit_id), None)
    if state["role"] != "active" or permit is None:
        raise StandbyError(409, "not_leading", "この機械は、ほかの機械の代わりに表になっていません")
    if role.frozen() or peer.switching():
        raise StandbyError(409, "switching", f"{permit['name']} が表に戻している途中です。終わってから、もう一度押してください")
    return permit


async def _who(node: dict[str, Any]) -> dict[str, Any]:
    """相手の役・機械の印・だれの控えか。何も書かずに聞く。向きの入れ替えを知らない版（この口が無い）なら断る。"""
    try:
        async with StandbyLink(node, asking=True) as link:
            who = await link.call("GET", "/who")
    except RemoteError as exc:
        if exc.code != "lend_unsupported" and exc.status not in (404, 405):
            raise
        who = {}
    if not isinstance(who, dict) or not who.get("turn") or not who.get("instance_id"):
        raise StandbyError(409, "peer_outdated", f"{node['name']} の AONEXIS が古く、向きの入れ替えに対応していません。先に {node['name']} を同じ版に更新してください")
    return who


async def _find(row: dict[str, Any]) -> dict[str, Any] | None:
    """頼んだ相手への道。一覧で登録し直されていたら、機械の印が同じ登録を探して、頼みの記録を付け替える。"""
    node = nodes.get(row["node"])
    if node is not None and node.get("created_at") == row.get("node_created_at"):
        await asyncio.to_thread(_need_safe, node)
        return node
    for other in nodes.list_nodes():
        if other.get("provider") or not other.get("enabled", True) or not nodes.is_hand(other) or not nodes.secure_transport(other):
            continue
        with contextlib.suppress(StandbyError, RemoteError):
            if (await _who(other)).get("instance_id") == row.get("instance_id") and row.get("instance_id"):
                _note({"node": other["id"], "name": other["name"], "node_created_at": other.get("created_at")}, row)
                return other
    return None


def _note(values: dict[str, Any], row: dict[str, Any]) -> None:
    """頼みの記録を書き足す。その間に替わっていたら（向きが替わった・頼み直した）書かない。"""
    with peer.permits.lock:
        held = _reverse()
        if held is not None and held.get("secret") == row.get("secret"):
            role.update(reverse={**held, **values})


async def reverse_request(node_id: str) -> None:
    """前の司令塔へ、これからはこの機械の控えになってほしいと頼む。

    頼む前に、相手が向きの入れ替えを知っている版で、前の司令塔その物で、いま控えなのを、何も書かずに確かめる。確かめられなければ送らない。
    前の頼みが残っていれば、先にその結末を見る: 相手がもう許可していたら、頼み直さずに向きを替え終える。"""
    node = nodes.get(node_id)
    if node is None or node.get("provider"):
        raise StandbyError(404, "node_unknown", "その機械は登録されていません")
    await asyncio.to_thread(_need_safe, node)
    permit = await asyncio.to_thread(_leading_for)
    who = await _who(node)
    if who.get("instance_id") != permit["instance_id"]:
        raise StandbyError(409, "wrong_machine", f"{node['name']} は {permit['name']} ではありません。{permit['name']} を選んでください")
    if who.get("role") != "standby":
        raise StandbyError(409, "peer_not_standby", f"{node['name']} がいま控えではないので、頼めません")
    if (held := _reverse()) and held.get("secret"):
        await reverse_look()                   # 許可済みなら、ここで向きが替わる。待ちなら、下で取り下げてから頼み直す
        if _peer():
            return
        if (held := _reverse()) and held.get("secret"):
            await _withdraw(node, held)
    async with StandbyLink(node, asking=True) as link:
        body = await link.call("POST", "/ask", json={"name": remote.own_name(), "instance_id": role.instance_id()})
    secret, code = body.get("secret"), str(body.get("code") or "")
    if not isinstance(secret, str) or not 16 <= len(secret) <= 512 or not re.fullmatch(r"\d{6}", code):
        raise RemoteError("lender_invalid_response", f"{node['name']} の答えの形が違います")
    role.update(reverse={"node": node_id, "name": node["name"], "node_created_at": node.get("created_at"), "secret": keystore.seal(secret),
                         "code": code, "state": "pending", "message": "", "expires_at": time.time() + float(body.get("expires_in") or 600),
                         "instance_id": permit["instance_id"]})


async def _withdraw(node: dict[str, Any], row: dict[str, Any]) -> None:
    """待ちの頼みを相手から消して、記録も消す。相手がもう許可していた・届かないときは、記録を残して断る（もう一度押すと、続きから進む）。"""
    try:
        async with ReverseLink(node) as link:
            await link.call("POST", "/withdraw")
    except RemoteError:
        if (_reverse() or {}).get("secret"):               # 相手が「知らない」と答えたのではない（届かない・もう許可されていた）
            raise
    _drop(row)


def _drop(row: dict[str, Any]) -> None:
    """頼みの記録を消す。その間に頼み直していたら（別の秘密の値）消さない。"""
    with peer.permits.lock:
        held = _reverse()
        if held is not None and held.get("secret") in ("", row.get("secret")):
            role.update(reverse=None)


async def reverse_cancel() -> None:
    """頼みを取り下げる。相手がもう許可していたら、相手はこの機械の控えになっているので、向きを替えて終える。"""
    row = _reverse()
    if row is None:
        return
    if row.get("secret"):
        _note({"state": "withdrawing"}, row)
        try:
            await reverse_look()
        except RemoteError:
            if (_reverse() or {}).get("secret"):           # 届かない。覚えておいて、届いたときに取り下げる
                raise StandbyError(409, "peer_unreachable", f"{row['name']} に届かないので、頼みをまだ取り下げられていません。届いたときに取り下げます") from None
        if (left := _reverse()) is not None and left.get("secret"):
            raise StandbyError(409, "peer_unreachable", f"{row['name']} が応じないので、頼みをまだ取り下げられていません。届いたときに取り下げます")
    if _reverse() is not None:
        role.update(reverse=None)


async def reverse_look() -> None:
    async with _turning:
        await _reverse_look()


async def _reverse_look() -> None:
    """頼みの様子を 1 回聞く。許可されていたら向きを替える。相手が「知らない」と答えたら（断った・10 分で切れた）、その印を残す（前の形のまま）。

    進めない理由があるときは、秘密の値を持ったまま message に残し、次にまた聞く。"""
    row = _reverse()
    if row is None or not row.get("secret"):
        return
    if role.frozen() or peer.switching() or returning():      # 戻している途中。決まってから見る
        return
    leading = role.load()["role"] == "active" and _peer() is None      # 表のままで、まだ控えを持っていない
    node = await _find(row)
    if node is None:
        _note({"message": f"{row['name']} の登録が見つかりません。上の一覧に {row['name']} を登録し直すと、続きから進みます"}, row)
        return
    row = _reverse() or row
    async with ReverseLink(node) as link:
        try:
            theirs = await link.call("GET", "/me", params={"role": role.load()["role"], "addons": ",".join(await asyncio.to_thread(addons_here))})
        except RemoteError as exc:
            if exc.code == "standby_not_approved":         # 相手がこの頼みを知らない（断った・切れた）。ReverseLink.forget が印を残した
                return
            raise
        if theirs.get("state") != "approved":
            if not leading or row["state"] == "withdrawing":       # 前の司令塔が表に戻った後の頼みも、取り下げる
                await link.call("POST", "/withdraw")
                _drop(row)
            elif row.get("message"):
                _note({"message": ""}, row)
            return
    # ここから先は、相手が許可済み（= 相手はこの機械の控えになっている）。秘密の値は捨てない
    problem = ("この機械がいま表ではないので、向きを替えられません" if not leading
               else f"{row['name']} は、頼んだときの機械ではありません" if theirs.get("instance_id") != row.get("instance_id")
               else f"{row['name']} が控えになっていません" if theirs.get("role") != "standby" else "")
    if not problem and await asyncio.to_thread(_turn, row):
        _seen.clear()
        _work.clear()
        start("向きを変えた")
        return
    _note({"state": "pending", "message": problem or "向きを替えられませんでした。次に確かめたときに、もう一度進めます"}, row)      # もう替わっていたら、何も書かない


def _turn(row: dict[str, Any]) -> bool:
    """相手が控えになったのを見た後。この機械を、相手を控えに持つ表にする（役と番号は変えない）。"""
    with peer.permits.lock:
        held = _reverse()
        if role.load()["role"] != "active" or _peer() is not None or role.frozen() or held is None or held.get("secret") != row.get("secret"):
            return False
        role.update(peer={"node": held["node"], "name": held["name"], "node_created_at": held.get("node_created_at"), "secret": held["secret"], "code": "", "state": "approved"},
                    reverse=None, last_copy=None, shared_until=None)
        tidy()
    peer.audit_as("standby.reverse", {"id": held["node"], "name": held["name"]})
    logger.warning("向きを変えました。これからは %s が控えです", held["name"])
    return True


def tidy() -> None:
    """控えを持つ表なのに、前の司令塔への許可が残っている（向きを変えた直後に止まった）なら、許可と、届いていた古い写し・鍵を消す。"""
    state = role.load()
    if state["role"] == "active" and _peer() and _peer().get("state") == "approved" and peer.drop_commander():
        logger.info("前の司令塔への許可と、届いていた写しを消しました")


# ---------------------------------------------------------------- 役を見くらべる
async def compare(link: StandbyLink) -> dict[str, Any]:
    """控えの役と写しを聞き、epoch の大きい方を表にする。"""
    asked = _peer() or {}
    theirs = await link.call("GET", "/me", params={"role": role.load()["role"], "addons": ",".join(await asyncio.to_thread(addons_here))})
    row = _peer()
    if row is None or row.get("secret") != asked.get("secret"):      # 聞いている間に、相手が替わった（この機械が、相手の控えになった）。古い答えで記録を書かない
        return {"state": "changed"}
    if theirs.get("state") != "approved":
        return theirs
    role.heard_addons(theirs.get("addons"))
    if row.get("state") != "approved":
        role.update(peer={**row, "state": "approved", "code": ""})
    mine = role.load()
    epoch = int(theirs.get("epoch") or 0)
    if theirs.get("role") == "active" and mine["role"] == "active":
        if epoch > mine["epoch"]:
            role.update(role="standby", epoch=epoch)       # 番号も合わせる。合わせないと、また表になったときに相手と同じ番号になり、どちらも譲らない
            logger.warning("%s が表になっています（epoch %d）。この機械は控えになります", link.name, epoch)
        elif epoch < mine["epoch"]:
            theirs = {**theirs, **await link.call("POST", "/yield", json={"epoch": mine["epoch"]})}
    if theirs.get("frozen") and _back.get("state") != "running":      # 戻す途中でこの機械が止まった。相手の書き込みを再開する
        await link.call("POST", "/freeze", json={"on": False})
    _seen.update({key: theirs.get(key) for key in ("role", "epoch", "name", "version", "schema", "copy", "busy")}, at=time.time())
    return theirs


async def _reach(link: StandbyLink, say: Callable[[str], None]) -> dict[str, Any]:
    """つながるまで。寝ていれば起こす。"""
    try:
        return await compare(link)
    except RemoteError as exc:
        if not exc.transient:
            raise
        await remote.rouse(link.node, str(exc), say, who=link.who)
    until = time.monotonic() + 90
    while True:                                            # 起きた直後は、代理だけが先に答える
        try:
            return await compare(link)
        except RemoteError as exc:
            if not exc.transient or time.monotonic() > until:
                raise
        await asyncio.sleep(3)


async def look() -> dict[str, Any]:
    """起こさずに 1 回だけ聞く。"""
    async with StandbyLink(await asyncio.to_thread(_node)) as link:
        return await compare(link)


# ---------------------------------------------------------------- 写す
def _say(message: str, state: str = "running") -> None:
    _work.update(state=state, message=message, at=time.time())


def sending() -> bool:
    return _busy.locked()


async def copy_now() -> dict[str, Any]:
    """いまの中身を控えへ写す。寝ていれば起こす。"""
    global _asked
    _asked = time.time()
    if _busy.locked():
        raise StandbyError(409, "copying", "もう写しています")
    async with _busy:
        try:
            done = await _copy()
            _say("写しました", "done")
            return done
        except (StandbyError, RemoteError) as exc:
            _say(str(exc), "failed")
            raise
        except Exception as exc:
            logger.exception("控えへ写せません")
            _say(f"控えへ写せません（{type(exc).__name__}）", "failed")
            raise


async def _copy() -> dict[str, Any]:
    _say("つないでいます")
    node = await asyncio.to_thread(_node)
    async with StandbyLink(node) as link:
        theirs = await _reach(link, _say)
        if theirs.get("state") != "approved":
            raise StandbyError(409, "standby_pending", f"{node['name']} の画面で、まだ許可されていません")
        if role.load()["role"] != "active" or theirs.get("role") != "standby":
            raise StandbyError(409, "not_active", f"いまは {node['name']} が表なので、写しは送りません")
        if not await asyncio.to_thread(same_version, theirs):
            raise StandbyError(409, "version_mismatch", f"{node['name']} の AONEXIS と版が違うので写せません。同じ版に更新してください")
        key = await asyncio.to_thread(crypto.current_key)
        if theirs.get("peer_key") != crypto.key_id(key):
            await link.call("PUT", "/key", json={"key": key.decode()})
        with Snapshot(projects=role.settings()["projects"] and role.load()["projects_at"] is None) as made:      # ここに無い物を送ると、置いてある機械の物を退けてしまう
            for turn in range(ROUNDS):
                _say("写しを作っています")
                try:
                    await asyncio.to_thread(made.build)
                    return await _send(link, made)
                except Changed as exc:
                    logger.info("写している間に変わったので、作り直します（%d 回目）: %s", turn + 1, exc)
                except RemoteError as exc:
                    if exc.code != "copy_unknown":         # 相手が起動し直した。届いていた分は残っているので、続きから送る
                        raise
    raise StandbyError(409, "too_busy", "書き込みが続いていて、写しがまとまりません。しばらくしてから試します")


async def _send(link: StandbyLink, made: Snapshot) -> dict[str, Any]:
    async def tell(data: bytes, offset: int) -> int:
        return int((await link.patiently("PUT", "/manifest", params={"offset": offset}, content=data))["size"])

    _say("控えが、手元にある分を見くらべています")
    copy_id = made.id
    buffer, told = bytearray(), 0
    for line in made.lines():
        buffer += line
        while len(buffer) >= snapshot.PACK:
            told = await tell(bytes(buffer[:snapshot.PACK]), told)
            del buffer[:snapshot.PACK]
    await tell(bytes(buffer), told)
    await link.patiently("POST", "/copies")
    sent = 0
    until = time.monotonic() + WAIT_LIMIT
    while True:
        state = await link.patiently("GET", f"/copies/{copy_id}", params={"wait": POLL, "limit": MISSING})
        if state["state"] == "failed":
            raise StandbyError(409, "copy_failed", f"{link.name}: {state['error']}")
        if state["state"] == "ready":
            break
        if state["state"] == "receiving":
            wanted = [bytes.fromhex(block) for block in state["missing"]]
            for group in made.groups(wanted):
                data = await asyncio.to_thread(made.pack, group)
                left = (await link.patiently("POST", f"/copies/{copy_id}/blocks", content=data))["left"]
                sent += len(data)
                _say(f"送っています（{sent / 1e6:,.0f} MB・残り {left / 1e6:,.0f} MB）")
                until = time.monotonic() + WAIT_LIMIT
            if not wanted:
                await link.patiently("POST", f"/copies/{copy_id}/finish")
                _say("控えが、中身を確かめています")
        if time.monotonic() > until:
            raise StandbyError(504, "copy_timeout", f"{link.name} の確かめが終わりません")
    done = {"id": state["copy"], "at": time.time(), "made_at": made.made_at, "bytes": made.bytes, "files": len(made.items), "sent": sent}
    role.update(last_copy=done, shared_until=made.made_at)
    logger.info("控えへ写しました files=%d bytes=%d sent=%d", done["files"], done["bytes"], sent)
    return done


# ---------------------------------------------------------------- こちらを表に戻す
async def take_back(user_id: int, *, force: bool = False) -> None:
    """控え（いまの表）の中身を取りに行き、この機械を表に戻す。force は、相手の作業中の仕事を待たない。"""
    if _back.get("state") == "running":
        raise StandbyError(409, "switching", "もう戻している途中です")
    node = await asyncio.to_thread(_node)
    if role.load()["role"] != "standby":
        raise StandbyError(409, "already_active", "この機械は、もう表です")
    _back.clear()
    _back.update(state="running", message="つないでいます")
    _tasks.add(task := asyncio.create_task(_take_back(node, user_id, force)))
    task.add_done_callback(_tasks.discard)


_tasks: set[asyncio.Task[None]] = set()


def _back_say(message: str) -> None:
    _back.update(state="running", message=message)


async def _take_back(node: dict[str, Any], user_id: int, force: bool) -> None:
    try:
        async with _busy, StandbyLink(node) as link:
            theirs = await _reach(link, _back_say)
            await asyncio.to_thread(_can_return, node, theirs)
            try:
                frozen = await _quiet(link, force)
                copy = await _fetch(link)
                await _finish_return(link, copy, max(int(theirs["epoch"]), role.load()["epoch"]) + 1, frozen, user_id)
            except BaseException:
                with contextlib.suppress(RemoteError):
                    await link.call("POST", "/freeze", json={"on": False})
                raise
    except (StandbyError, RemoteError) as exc:
        _back.update(state="failed", message=str(exc))
    except asyncio.CancelledError:
        _back.update(state="failed", message="AONEXIS が止まったので、やめました")
        raise
    except Exception as exc:  # noqa: BLE001 - 理由を画面へ出す。この機械も相手も、いまのデータのまま
        logger.exception("表に戻せません")
        _back.update(state="failed", message=f"表に戻せません（{type(exc).__name__}）")


def _can_return(node: dict[str, Any], theirs: dict[str, Any]) -> None:
    name = node["name"]
    if theirs.get("state") != "approved" or theirs.get("role") != "active" and int(theirs.get("epoch") or 0) <= role.load()["epoch"]:
        raise StandbyError(409, "nothing_newer", f"{name} は表になっていません")
    if not same_version(theirs):
        raise StandbyError(409, "version_mismatch", f"{name} の AONEXIS と版が違うので戻せません。同じ版に更新してください")
    if theirs.get("key") != crypto.key_id(crypto.current_key()):
        raise StandbyError(409, "key_missing", f"{name} の中身を開く鍵が、この機械の鍵と違います")


async def _quiet(link: StandbyLink, force: bool) -> str:
    """相手の書き込みを止め、始まっている仕事が終わるのを待つ。止めた回の印を返す。"""
    until = time.monotonic() + role.FREEZE_SECONDS / 2
    while True:
        state = await link.call("POST", "/freeze", json={"on": True})
        if force or not state.get("busy"):
            return str(state["frozen"])
        if time.monotonic() > until:
            raise StandbyError(409, "standby_busy", f"{link.name} の仕事が終わりません（{'・'.join(map(str, state['busy']))[:120]}）。待たずに戻すこともできます", busy=state["busy"])
        _back_say(f"{link.name} の仕事が終わるのを待っています（{'・'.join(map(str, state['busy']))[:80]}）")
        await asyncio.sleep(3)


async def _fetch(link: StandbyLink) -> incoming.Copy:
    for _ in range(ROUNDS):
        _back_say(f"{link.name} が写しを作っています")
        made = await link.call("POST", "/snapshots")
        until = time.monotonic() + WAIT_LIMIT
        while made["state"] == "preparing" and time.monotonic() < until:
            made = await link.patiently("GET", f"/snapshots/{made['id']}", params={"wait": POLL})
        if made["state"] != "ready":
            raise StandbyError(409, "copy_failed", f"{link.name}: {made.get('error') or '写しの元を作れません'}")
        listing = (await link.patiently("GET", f"/snapshots/{made['id']}/items", once=link.send)).content

        async def whole() -> AsyncIterator[bytes]:
            yield listing

        head, items = await incoming.read_manifest(whole())
        if not await asyncio.to_thread(same_version, head):
            raise StandbyError(409, "version_mismatch", f"{link.name} の AONEXIS と版が違うので戻せません。同じ版に更新してください")
        _back_say("手元にある分と見くらべています")
        copy = incoming.begin(head, items)
        try:
            return await _receive(link, made["id"], copy)
        except RemoteError as exc:
            if exc.code != "snapshot_changed":
                raise
        finally:
            copy.stop()
    raise StandbyError(409, "too_busy", f"{link.name} の書き込みが続いていて、写しがまとまりません")


async def _receive(link: StandbyLink, snapshot_id: str, copy: incoming.Incoming) -> incoming.Copy:
    while True:
        await copy.settled(3600)
        if copy.state == "failed":
            raise StandbyError(409, "copy_failed", copy.error)
        if copy.state == "ready" and copy.copy is not None:
            return copy.copy
        wanted = await asyncio.to_thread(copy.missing, snapshot.PACK // BLOCK)
        if not wanted:
            _back_say("受け取った中身を確かめています")
            incoming.finish(copy.id)
            continue
        response = await link.patiently("POST", f"/snapshots/{snapshot_id}/blocks", once=link.send, json={"blocks": [block.hex() for block in wanted]})
        left = await asyncio.to_thread(copy.put, response.content)
        _back_say(f"受け取っています（{copy.received / 1e6:,.0f} MB・残り {left / 1e6:,.0f} MB）")


async def _finish_return(link: StandbyLink, copy: incoming.Copy, epoch: int, frozen: str, user_id: int) -> None:
    loop = asyncio.get_running_loop()

    def commit() -> None:
        # ここで相手は控えに戻る。この直後に落ちたら両方が控えになるが、中身は相手に残っているので、もう一度押せば戻る
        asyncio.run_coroutine_threadsafe(link.call("POST", "/yield", json={"epoch": epoch, "frozen": frozen}), loop).result(60)

    thread = restart.begin(_back, lambda say: swap.prepare(copy, epoch=epoch, say=say, actor=user_id, move=True), commit)
    beat = 0.0
    while thread.is_alive():
        if time.monotonic() - beat > 60:                   # 支度の間も、相手の書き込み止めの期限を延ばす
            beat = time.monotonic()
            with contextlib.suppress(RemoteError):
                await link.call("POST", "/freeze", json={"on": True})
        await asyncio.sleep(0.2)
    if _back.get("state") == "failed":
        raise StandbyError(409, "switch_failed", _back["message"])


async def lead(*, force: bool = False) -> None:
    """取りに行かずに、この機械のいまのデータのまま表になる（相手が壊れて、戻せないとき）。

    相手に届くなら、先に控えになってもらい、答えを見てから表になる。届かないときは、force（人が危険を読んで選んだ印）が要る。"""
    if _back.get("state") in ("running", "restart"):
        raise StandbyError(409, "switching", "戻している途中です")
    if role.load()["role"] != "standby":
        raise StandbyError(409, "already_active", "この機械は、もう表です")
    epoch, reached = role.load()["epoch"], False
    try:
        async with StandbyLink(await asyncio.to_thread(_node)) as link:
            theirs = await compare(link)
            reached = theirs.get("state") == "approved"
            epoch = max(epoch, int(theirs.get("epoch") or 0))
            if theirs.get("role") == "active":
                theirs = await link.call("POST", "/yield", json={"epoch": epoch + 1})
            if theirs.get("role") != "standby":
                raise StandbyError(409, "peer_active", f"{link.name} が控えになったことを確かめられません")
    except (StandbyError, RemoteError) as exc:
        if reached:                                        # 動いているのに確かめられなかった。もう一度押してもらう
            raise
        if not force:
            raise StandbyError(409, "peer_unreachable", f"相手が控えになったことを確かめられません（{exc}）。まだ動いていると、2 台が同時に表になります") from exc
    role.update(role="active", epoch=epoch + 1)
    _seen.clear()


# ---------------------------------------------------------------- 予定
def settings(values: dict[str, Any]) -> dict[str, Any]:
    role.update(settings={**role.settings(), **values})
    return role.settings()


def _last_copy() -> float:
    return float((role.load()["last_copy"] or {}).get("at") or 0)


def sending_to(node_id: str) -> bool:
    return _busy.locked() and (_peer() or {}).get("node") == node_id


def before_sleep(node_id: str) -> bool:
    """眠らせる前の 1 回を始めたら True（終わるまで眠らせない）。写せなくても、眠るのは止めない。"""
    row = _peer()
    if (row is None or row["node"] != node_id or row.get("state") != "approved" or not role.settings()["before_sleep"] or not role.is_active()
            or min(since(_last_copy(), time.time()), since(_asked, time.time())) < AFTER_WORK_GAP):
        return False
    start("眠らせる前")
    return True


def _daily_at(now: float) -> float:
    """毎日の写しの、今日の時刻（決めていなければ 0）。"""
    if not (daily := role.settings()["daily"]):
        return 0.0
    hour, minute = map(int, daily.split(":"))
    return datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()


def next_daily(node_id: str, now: float) -> float | None:
    """この機械を起こして写す、次の時刻（決めていない・控えでない機械は None）。その直前に眠らせないために読む（node_status.booked_for）。"""
    row, wanted = _peer(), _daily_at(now)
    if row is None or row["node"] != node_id or row.get("state") != "approved" or not wanted:
        return None
    return wanted if wanted > now else wanted + 86400


def start(why: str) -> None:
    async def run() -> None:
        with contextlib.suppress(StandbyError, RemoteError):    # 理由は _work に残る
            logger.info("控えへ写します（%s）", why)
            await copy_now()

    global _asked
    _asked = time.time()
    _tasks.add(task := asyncio.create_task(run()))
    task.add_done_callback(_tasks.discard)


def _due(now: float, awake: bool) -> str:
    """いま自分から写す理由（無ければ空）。"""
    global _after_work
    rules, last = role.settings(), since(_last_copy(), now)
    if since(_asked, now) < RETRY_AFTER:
        return ""
    if (wanted := _daily_at(now)) and wanted <= now < wanted + 3600 and last > now - wanted:
        return "決めた時刻"                                 # 寝ていれば起こす
    if not awake:
        return ""
    if rules["interval_min"] and last >= rules["interval_min"] * 60:
        return "決めた間隔"
    if rules["after_work"] and _after_work and last >= AFTER_WORK_GAP:
        _after_work = False
        return "仕事が終わった"
    return ""


async def loop() -> None:
    """控えの様子を見て、決まりのとおりに写す。控えを決めていなければ何もしない。"""
    global _was_busy, _after_work
    from app.maintenance.auto_update import job_reasons

    looked = 0.0
    try:
        await asyncio.to_thread(snapshot.sweep)
        await asyncio.to_thread(tidy)
        if _peer():
            async with asyncio.timeout(START_WAIT):
                await look()
                looked = time.monotonic()
    except (TimeoutError, StandbyError, RemoteError) as exc:
        logger.info("起動の直後に、控えの役を聞けませんでした: %s", exc)
    finally:
        role.hold(False)
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            if _reverse():                                 # 向きを変える頼みの様子（画面を閉じていても、許可されたら進む）
                with contextlib.suppress(StandbyError, RemoteError):
                    await reverse_look()
            row = _peer()
            if row is None or _busy.locked() or row.get("state") == "revoked":
                continue
            awake = nodes.state(row["node"]).healthy is True
            if awake and time.monotonic() - looked >= LOOK_EVERY:
                looked = time.monotonic()
                await look()
            now_busy = bool(await asyncio.to_thread(job_reasons))
            if _was_busy and not now_busy:
                _after_work = True
            _was_busy = now_busy
            if role.is_active() and (_peer() or {}).get("state") == "approved" and (why := _due(time.time(), awake)):
                start(why)
        except (StandbyError, RemoteError) as exc:
            logger.info("控えの様子を聞けません: %s", exc)
        except Exception:  # noqa: BLE001 - 常駐を落とさない
            logger.exception("控えの見張りに失敗しました")


def on_startup() -> None:
    """常駐の仕事を起こす前に 1 回。控えがいるなら、相手の役を聞き終わるまで表だけの仕事を待たせる。"""
    peer.mend()
    if _peer() and role.load()["role"] == "active":
        role.hold(True)


async def leaving() -> None:
    """止まる直前に 1 回。控えに「止まる」と知らせ、待たずに引き継げるようにする。届かなければ、控えの側で人が確かめる。"""
    if (_peer() or {}).get("state") != "approved" or role.load()["role"] != "active":
        return
    with contextlib.suppress(StandbyError, RemoteError, TimeoutError):
        async with asyncio.timeout(LEAVE_WAIT), StandbyLink(await asyncio.to_thread(_node)) as link:
            await link.call("GET", "/me", params={"role": "stopped"})


# ---------------------------------------------------------------- 様子（画面）
def candidates() -> list[dict[str, Any]]:
    """控えにできる機械（AONEXIS が動いている機械）。使えない理由も返す。"""
    found = []
    for node in nodes.list_nodes():
        if node.get("provider") or not node.get("enabled", True):
            continue
        reason = ""
        try:
            _need_safe(node)
        except StandbyError as exc:
            reason = str(exc)
        found.append({"id": node["id"], "name": node["name"], "reason": reason})
    return found


def overview() -> dict[str, Any]:
    row, turning = _peer(), _reverse()
    return {"peer": {key: row.get(key) for key in ("node", "name", "state", "code", "expires_at")} if row else None,
            "reverse": {key: turning.get(key) for key in ("node", "name", "state", "code", "expires_at", "message")} if turning else None,
            "seen": dict(_seen), "work": dict(_work), "back": dict(_back), "sending": sending(), "last_copy": role.load()["last_copy"], "settings": role.settings(),
            "candidates": candidates()}


def reset_for_tests() -> None:
    global _asked, _was_busy, _after_work, _busy, _turning
    _asked, _was_busy, _after_work, _busy, _turning = 0.0, False, False, asyncio.Lock(), asyncio.Lock()
    for held in (_work, _back, _seen):
        held.clear()
