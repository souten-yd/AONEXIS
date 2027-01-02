"""控えの側。司令塔からの頼みを許可し、写しを受け取り、人が押したら自分が表になる。

許可は Add-on の貸し出しと同じ形（6 桁を見くらべて、この機械の管理者が許可する）。印は別で、相手は 1 台だけ。
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import re
import threading
import time
from typing import Any

from app.addons.lending import LendError as StandbyError
from app.config import data_dir
from app.security import crypto
from app.security.permits import PENDING_SECONDS, Permits, TooMany, manager
from app.standby import addons_here, facts, incoming, role, swap
from app.standby.snapshot import Snapshot

logger = logging.getLogger("control_deck.standby")
HEADER = "X-Control-Deck-Standby"
SEEN_EVERY = 30
ALIVE = 180                             # 最後の連絡からこの間は、司令塔が動いていると見る（司令塔は 60 秒ごとに聞きに来る）

permits = Permits(lambda: data_dir() / swap.PERMITS, "peers")
_seen = 0.0                             # 司令塔から最後に連絡があった時刻
_seen_role = ""                         # そのとき司令塔が言った役（stopped は、いま止まるところ。空は、まだ聞いていない・古い版）
_work: dict[str, Any] = {}              # 交代の支度の様子 {state, message}
_snapshot: tuple[Snapshot, str, str] | None = None     # 戻すときに渡す写しの元（様子・理由）


def audit_as(action: str, row: dict[str, Any], **metadata: Any) -> None:
    from app.audit import service as audit
    from app.database import SessionLocal

    with SessionLocal() as db:
        audit.record(db, action, resource_type="standby", resource_id=row["id"], metadata={"name": row["name"], **metadata})


# ---- 許可
def ask(name: str, instance_id: str, key: str = "") -> dict[str, Any]:
    try:
        row, secret = permits.ask(name, instance_id, key=key)
    except TooMany:
        raise StandbyError(429, "too_many_pending", f"許可を待っている頼みが、もうあります。控えの画面で片づけてから、頼み直してください（待たなくなった頼みは {PENDING_SECONDS // 60} 分で消えます）") from None
    audit_as("standby.request", row)
    from app.alerts.events import notify_event

    notify_event("node_alert", title="控えにしたいという頼みが届きました", body=f"{name}。番号を見くらべて許可してください",
                 url="/settings/nodes", tag="standby-request", permission="settings.manage", cooldown=60)
    return {"permit_id": row["id"], "secret": secret, "code": row["code"], "state": "pending", "expires_in": PENDING_SECONDS}


def who() -> dict[str, Any]:
    """この機械の役・機械の印・だれの控えか（許可した相手の機械の印）。向きを変える頼みの前に、頼む側が、何も書かずに相手を確かめるための口。
    この口があること自体が、向きの入れ替え（取り下げ・起動時の仕上げ）を知っている版の印になる。"""
    state = role.load()
    held = next((row for row in permits.rows() if row["state"] == "approved"), None)
    return {"role": state["role"], "instance_id": state["instance_id"] or role.instance_id(), "standby_of": held["instance_id"] if held and state["role"] == "standby" else "", "turn": 1}


def withdraw(secret: str) -> dict[str, Any]:
    """頼んだ側が、許可を待っている頼みを取り下げる。もう許可されていたら断る（頼んだ側は、許可された物として進める）。"""
    with permits.lock:
        row = permits.who(secret)
        if row is None:
            raise StandbyError(403, "standby_not_approved", "この機械を控えにする許可がありません")
        if row["state"] == "approved":
            raise StandbyError(409, "already_approved", "もう許可されています")
        permits.save([other for other in permits.rows() if other["id"] != row["id"]])
    audit_as("standby.withdraw", row)
    return {"withdrawn": True}


def session(secret: str) -> dict[str, Any]:
    """許可された司令塔。知らない・取り消した・許可した人が管理者でなくなったら断る。"""
    row = permits.who(secret)
    if row is None or row["state"] != "approved":
        raise StandbyError(403, "standby_not_approved", "この機械を控えにする許可がありません")
    if not manager(row["approved_by"]):
        raise StandbyError(403, "standby_owner_unavailable", "許可した管理者が無効になったため、控えを止めています")
    global _seen
    _seen = time.time()
    return row


def me(secret: str, its_role: str = "", its_addons: str = "") -> dict[str, Any]:
    """この機械の役と写し。its_role は、聞いてきた司令塔の役。its_addons は、そこで動いている Add-on（コンマ区切り）。"""
    global _seen_role
    row = permits.who(secret)
    if row is None:
        raise StandbyError(403, "standby_not_approved", "この機械を控えにする許可がありません")
    if row["state"] != "approved":
        return {"state": "pending", "code": row["code"]}
    session(secret)
    _seen_role = its_role
    role.heard_addons([one for one in its_addons.split(",") if one])
    newest = next(iter(incoming.copies()), None)
    return {"state": "approved", **facts(), "peer_key": key_mark(), "copy": newest.view() if newest else None, "busy": busy(), "frozen": role.frozen(), "addons": addons_here()}


def busy() -> list[str]:
    from app.maintenance.auto_update import busy_reasons

    return busy_reasons(titles=False)


def approve(permit_id: str, user_id: int) -> dict[str, Any]:
    """この機械を控えにする。前の相手がいれば置き換える。"""
    with permits.lock:
        rows = permits.rows()
        row = next((row for row in rows if row["id"] == permit_id), None)
        if row is None:
            raise StandbyError(404, "permit_unknown", "この頼みはもうありません。司令塔からもう一度頼んでください")
        if row["state"] != "pending":
            raise StandbyError(409, "already_approved", "もう許可されています")
        state = role.load()
        led = bool((state["peer"] or {}).get("node"))
        if led and state["role"] == "active":      # 相手が表になった後は、その相手の控えになれる（向きを入れ替える）
            raise StandbyError(409, "has_standby", "この機械は、ほかの機械を控えにしています。控えの控えにはできません")
        if led and _returning():                   # 取りに行っている途中で相手を替えると、戻した後の表に控えも司令塔も無くなる
            raise StandbyError(409, "switching", "こちらを表に戻している途中なので、いまは許可できません")
        row.update(state="approved", approved_by=user_id, approved_at=time.time())
        permits.save([other for other in rows if other["state"] == "pending" or other is row])
        _settle(row, state)
    return row


def _returning() -> bool:
    from app.standby import link

    return link.returning()


def _settle(row: dict[str, Any], state: dict[str, Any]) -> None:
    """許可した相手の控えになる。司令塔だった機械（向きを変えた）は、前に送った写しの記録を捨てる: これからは相手の方が新しい。"""
    swap.peer_key().unlink(missing_ok=True)
    fresh = {"last_copy": None, "shared_until": None} if (state["peer"] or {}).get("node") else {}
    role.update(role="standby", peer={"permit_id": row["id"], "name": row["name"]}, **fresh)


def mend() -> None:
    """起動のときに 1 回。向きを変える許可を書いた直後に止まった（許可はあるのに、まだ司令塔の記録のままの控え）なら、許可のとおりの控えにする。

    役は変えない（控えのまま）。表の機械には触れない: 表のまま前の許可が残った側（頼んだ側）は、link.tidy が片づける。"""
    with permits.lock:
        row = next((row for row in permits.rows() if row["state"] == "approved"), None)
        state = role.load()
        if row is None or state["role"] != "standby" or not (state["peer"] or {}).get("node"):
            return
        logger.warning("許可の後で止まっていました。%s の控えになります", row["name"])
        _settle(row, state)


def heard() -> tuple[bool, str]:
    """司令塔から少し前に連絡があったかと、そのとき言った役。"""
    return time.time() - _seen < ALIVE, _seen_role


def switching() -> bool:
    return _work.get("state") in ("running", "restart")


def drop_commander() -> bool:
    """前の司令塔への許可と、そこから届いていた写し・鍵を消す（向きを変えた後）。退けたこの機械のデータ（kept）は残す。"""
    with permits.lock:
        rows = permits.rows()
        if not any(row["state"] == "approved" for row in rows):
            return False
        permits.save([row for row in rows if row["state"] == "pending"])
        swap.peer_key().unlink(missing_ok=True)
        incoming.forget()
    return True


def revoke(permit_id: str, force: bool = False) -> dict[str, Any]:
    """頼みを断る・控えをやめる。表の間は、司令塔が控えになっているのを確かめてから（許可が無くなると、司令塔はこの機械が表だと知れず、2 台とも表になる）。
    やめたら、受け取った写しは消す（相手のデータの写しなので、許可の無い機械に残さない）。退けたこの機械のデータは残す。"""
    with permits.lock:
        rows = permits.rows()
        row = next((row for row in rows if row["id"] == permit_id), None)
        if row is None:
            raise StandbyError(404, "permit_unknown", "この許可はもうありません")
        if row["state"] == "approved" and _work.get("state") in ("running", "restart"):
            raise StandbyError(409, "switching", "入れ替えの途中なので、いまはやめられません")
        if row["state"] == "approved" and (role.load()["role"] == "active" or led()):
            _need_commander_down(force)
        permits.save([other for other in rows if other is not row])
        if row["state"] == "approved":
            swap.peer_key().unlink(missing_ok=True)
            role.update(role="active", peer=None)
            incoming.forget()
    return row


def led() -> bool:
    """この機械のいまのデータが、表として使われていた物か（交代を 1 回でも経た）。初めから控えの機械は False。

    そういう控えが「控えをやめる」と、本番だったデータを持つ 2 台めの表になる（予定・通知・ニュースが二重に動き、書いた物が分かれる）。
    だから、表の間に許可を消すときと同じ確かめ（相手が止まった・控えだと言った、または人が確かめた印）を通す。
    初めから控えの機械（自分の DB で動いてきた）は、やめても自分のデータへ戻るだけなので、今までどおり確かめない。"""
    return role.load()["epoch"] > 1


# ---- 鍵。1 回だけ受け取り、交代まで使わない場所（0600）に置く
def key_mark() -> str:
    """写しを開ける鍵の印（受け取った鍵か、引き継いだ後ならこの機械の鍵）。"""
    path = swap.peer_key()
    return crypto.key_id(path.read_bytes().strip()) if path.exists() else crypto.key_id(crypto.current_key())


def put_key(key: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}=", key):
        raise StandbyError(422, "invalid_key", "鍵の形が違います")
    with permits.lock:
        if swap.peer_key().exists():
            raise StandbyError(409, "key_held", "鍵はもう受け取っています。入れ替えるには、控えの画面でいちどやめて許可し直してください")
        swap._put(swap.peer_key(), key.encode())
    return {"peer_key": key_mark()}


# ---- 写しを受け取る
def ready_for(head: dict[str, Any]) -> None:
    """この写しを受けてよいか。"""
    from app.standby import same_version

    if role.load()["role"] != "standby":
        raise StandbyError(409, "not_standby", "この機械がいま表なので、写しは受け取れません")
    if not same_version(head):
        raise StandbyError(409, "version_mismatch", "2 台の AONEXIS の版が違うので写せません。同じ版に更新してください")
    if not hmac.compare_digest(str(head.get("key") or ""), key_mark()):
        raise StandbyError(409, "key_missing", "この写しを開く鍵を、まだ受け取っていません")
    if _work.get("state") == "running":
        raise StandbyError(409, "switching", "交代の途中なので、写しは受け取れません")


# ---- 交代（この機械の画面で人が押す）
def overview() -> dict[str, Any]:
    return {"seen_at": _seen or None, "seen_role": _seen_role, "led": led(), "work": dict(_work), "copies": [copy.view() for copy in incoming.copies()], "receiving": incoming.receiving(), "own_newer": own_newer(),
            "requests": [{key: row[key] for key in ("id", "name", "code", "created_at")} for row in permits.rows() if row["state"] == "pending"],
            "permit": next(({key: row.get(key) for key in ("id", "name", "approved_at", "last_used_at")} for row in permits.rows() if row["state"] == "approved"), None)}


def own_newer() -> bool:
    """この機械のデータの方が、受け取った写しより新しいか（表だった間の中身を司令塔へ渡した後、まだ次の写しが来ていない）。"""
    state, newest = role.load(), next(iter(incoming.copies()), None)
    return bool(state["role"] == "standby" and state["shared_until"] and (newest is None or state["shared_until"] > newest.head["received_at"]))


def _need_commander_down(force: bool) -> None:
    """2 台が同時に表にならないか。この機械からは司令塔へ聞けないので、司令塔からの連絡で見分ける。

    表だと言っている（言っていた）間は断る。控えだと言った・止まると知らせてきたなら通す。しばらく連絡が無ければ force（人が危険を読んで選んだ印）が要る。
    止まると知らせた司令塔は、次に起きたとき、表の仕事を始める前にこの機械の役を聞き、控えになる。"""
    alive = time.time() - _seen < ALIVE
    if alive and _seen_role not in ("standby", "stopped"):
        raise StandbyError(409, "peer_active", f"少し前まで司令塔が表として動いていました。2 台が同時に表になるので、先に司令塔を止めてください（急に止まったときは、{ALIVE // 60} 分たつと選べます）")
    if not alive and not force:
        raise StandbyError(409, "peer_unreachable", "司令塔が止まっているかを確かめられません。まだ動いていると、2 台が同時に表になります")


def resume(force: bool = False) -> None:
    """入れ替えずに、いまのデータのまま、もう一度表になる（戻した直後に、司令塔がまた止まったとき）。"""
    if not own_newer():
        raise StandbyError(409, "copy_newer", "受け取った写しの方が新しいので、写しから始めてください")
    if _work.get("state") == "running" or incoming.busy():
        raise StandbyError(409, "receiving", "写しを受け取っている途中です。終わるか、止まってから押してください")
    _need_commander_down(force)
    role.update(role="active", epoch=role.load()["epoch"] + 1)


def take_over(copy_id: str, user_id: int, force: bool = False) -> None:
    """使える写しへ入れ替えて、この機械を表にする。支度は裏で行い、終わったら起動し直す。"""
    from app.standby import knows_schema, restart

    copy = next((copy for copy in incoming.copies() if copy.id == copy_id), None)
    if copy is None:
        raise StandbyError(404, "copy_unknown", "この写しはもうありません")
    state = role.load()
    if state["role"] != "standby":
        raise StandbyError(409, "not_standby", "この機械は控えではありません")
    _need_commander_down(force)
    if not knows_schema(str(copy.head.get("schema"))):
        raise StandbyError(409, "version_mismatch", "写しを作った AONEXIS の方が新しいので開けません。この機械の AONEXIS を先に更新してください")
    if incoming.busy():
        raise StandbyError(409, "receiving", "写しを受け取っている途中です。終わるか、止まってから押してください")
    restart.begin(_work, lambda say: swap.prepare(copy, epoch=max(state["epoch"], int(copy.head.get("epoch") or 0)) + 1, say=say, actor=user_id),
                  lambda: _need_commander_down(True))      # 支度の間に、司令塔が表として起きてきていないか


# ---- 戻すとき: 司令塔が、この機械の中身を取りに来る
def freeze(on: bool) -> dict[str, Any]:
    mark = role.freeze(on)
    if not on:
        drop_snapshot()
    return {"frozen": mark, "busy": busy()}


def _build(made: Snapshot) -> None:
    global _snapshot
    state, error = "ready", ""
    try:
        made.build()
    except StandbyError as exc:
        state, error = "failed", str(exc)
    except Exception as exc:  # noqa: BLE001 - 待っている司令塔へ、必ず理由を返す
        logger.exception("写しの元を作れません")
        state, error = "failed", f"写しの元を作れません（{type(exc).__name__}）"
    if _snapshot is not None and _snapshot[0] is made:
        _snapshot = (made, state, error)


def make_snapshot() -> dict[str, Any]:
    global _snapshot
    if _snapshot is None or _snapshot[1] != "preparing":
        drop_snapshot()
        made = Snapshot(projects=role.load()["projects_at"] is None)      # ここに無いプロジェクトは、戻さない（司令塔の側にそのままある）
        _snapshot = (made, "preparing", "")
        threading.Thread(target=_build, args=(made,), daemon=True, name="standby-snapshot").start()
    return {"id": _snapshot[0].id, "state": _snapshot[1]}


async def snapshot(snapshot_id: str, wait: float = 0) -> tuple[Snapshot, str, str]:
    until = time.monotonic() + wait
    while _snapshot is not None and _snapshot[1] == "preparing" and time.monotonic() < until:
        await asyncio.sleep(0.1)
    if _snapshot is None or _snapshot[0].id != snapshot_id:
        raise StandbyError(404, "snapshot_unknown", "この写しの元はもうありません。始めからやり直してください")
    if role.frozen():
        role.freeze(True)                                  # 取りに来ている間は、書き込み止めの期限を延ばす
    return _snapshot


def drop_snapshot() -> None:
    global _snapshot
    held, _snapshot = _snapshot, None
    if held is not None:
        held[0].close()


def hand_over(epoch: int, frozen: str | None) -> dict[str, Any]:
    """司令塔が表に戻る。この機械は控えに戻る。

    frozen は、書き込みを止めた回の印。途中で解けていたら（この機械が起動し直した・期限が切れた）、渡した写しに無い書き込みがあり得るので断る。
    印が無いのは、司令塔がもっと新しい表になっていて、この機械だけが知らなかったとき。"""
    state = role.load()
    if epoch <= state["epoch"]:
        raise StandbyError(409, "older_epoch", "この機械の方が新しい表です", epoch=state["epoch"])
    if state["role"] == "active" and frozen is not None and not (role.frozen() and hmac.compare_digest(frozen, role.freeze(True))):
        raise StandbyError(409, "thawed", "戻している途中で、書き込みの受け付けが再開していました。もう一度戻してください")
    if state["role"] == "active":
        role.update(role="standby", epoch=epoch, shared_until=time.time())
        global _seen_role
        _seen_role = "active"
        logger.warning("控えに戻りました epoch=%d", epoch)
    freeze(False)
    return facts()


def in_use() -> list[str]:
    """この機械を眠らせると困る理由（node_status.in_use が足す）。"""
    state = role.load()
    if state["role"] == "active" and (state["peer"] or {}).get("permit_id"):
        return ["司令塔の代わりに動いている"]
    if state["role"] == "active" and (state["peer"] or {}).get("state") == "approved":      # ほかの機械の見張りに、司令塔を眠らせない
        return ["控えを持つ表として動いている"]
    if incoming.busy() or _work.get("state") == "running":
        return ["控えの写しを受け取っている"]
    return []


def reset_for_tests() -> None:
    global _seen, _seen_role
    _seen, _seen_role = 0.0, ""
    _work.clear()
    drop_snapshot()
    incoming.reset_for_tests()
