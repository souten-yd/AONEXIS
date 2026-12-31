"""ほかの AONEXIS につながせる側（docs/connect-machines.md）。相手に見せる 6 桁の窓と、つないだ相手へ渡す物。

- 窓はメモリに 1 つだけ。10 分・1 回きりで、番号を 5 回まちがえられたら閉じる。番号を見られるのは、開いた管理者だけ。
- 使い終わった番号の続き（逆向きの受付・やめる）は、番号ごとに持つ。次の番号を出しても、先の相手の途中を切らない。
- 渡すのは、この相手だけのゲートウェイの鍵と、Add-on の貸し借りの許可（addons/lending.link。新しい許可の仕組みは作らない）、起こすのに要る値。
  許可は 2 分の仮の物で、相手が確定して初めて本物になる。途中で切れたら、許可も鍵も自分で消える。
- 番号と鍵が見える道（家の LAN の平文）では受けない（safe_path）。番号・鍵・秘密の値は、ログ・監査に書かない。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

from fastapi import Request

from app.addons import lending
from app.addons.lending import LendError
from app.models_mgmt import nodes
from app.platforms import host
from app.power import lent
from app.security.localhost import _relayed, is_loopback
from app.security.permits import digest, manager

SCHEMA = "aonexis-link/1"
WINDOW_SECONDS = 600
MAX_WRONG = 5
BACK_SECONDS = 120                     # 番号を使った後、「こちらも使ってよい」を受ける長さ

_lock = threading.Lock()
_window: dict[str, Any] = {}           # code・expires・user_id・addons・permits・wrong。使った後は borrower（許可の行の id）
_used: dict[str, dict[str, Any]] = {}  # 使い終わった番号ごと（許可の行の id → name・instance_id・linked・back（逆向きの様子）・back_until）


def safe_path(request: Request) -> bool:
    """番号と鍵が、途中の機械に見えない道で来たか: この機械の中・https・Tailscale。
    相手の住所は kernel が教える物だけを見る。中継の見出しがあれば住所は中継の物なので、https のときだけ受ける
    （https かどうかは uvicorn が決める。見出しを信じるのは、同じ機械の中継から来たときだけ）。"""
    if request.scope.get("scheme") == "https" or is_loopback(request):
        return True
    return request.client is not None and nodes.in_tailnet(request.client.host) and not _relayed(request)


def about() -> dict[str, Any]:
    from app.addons.remote import _instance_id, own_name
    from app.models_mgmt.node_status import _app_version

    return {"schema": SCHEMA, "name": own_name(), "os": host.node_kind, "version": _app_version(), "instance": instance_of(_instance_id())}


def instance_of(instance_id: str) -> str:
    """AONEXIS の見分け。だれにでも答えるので、許可の行に使う instance_id そのものは出さない。"""
    return digest(instance_id)[:32]


def _state() -> str:
    if not _window or _window["expires"] + WINDOW_SECONDS < time.monotonic():         # 済んだ結果は、いつまでも出さない
        return "closed"
    if _window.get("borrower"):
        held = any(row["id"] == _window["borrower"] for row in lending._borrowers())  # noqa: SLF001 - 許可の行は lending が持つ
        if _used[_window["borrower"]]["linked"]:
            return "linked" if held else "closed"                                     # つながった後に、管理者が取り消した
        return "joining" if held else "failed"
    return "wrong" if _window["wrong"] >= MAX_WRONG else "open" if _window["expires"] > time.monotonic() else "expired"


def is_open() -> bool:
    return _state() == "open"


def open_window(user_id: int, addons: list[str], permits: dict[str, bool]) -> None:
    """番号を出す。前の番号は使えなくなる。"""
    if not set(addons) <= lending.lendable():
        raise LendError(422, "addon_not_found", "貸す Add-on を、入っている物から選んでください")
    with _lock:
        _window.clear()
        _window.update(code=f"{secrets.randbelow(10 ** 6):06d}", expires=time.monotonic() + WINDOW_SECONDS, wrong=0,
                       user_id=user_id, addons=list(dict.fromkeys(addons)), permits=permits)


def close_window() -> None:
    """やめる。番号を受け付けた後なら、その相手の仮の許可も消す。もうつながっていたら、つながったと見せる（取り消すのは「ほかの機械へ貸す」）。"""
    with _lock:
        if not (_window.get("borrower") and lending.held(_window["borrower"])):
            _window.clear()


def view(user_id: int) -> dict[str, Any]:
    """管理者の画面。番号は、開いた本人にだけ返す。"""
    with _lock:
        state = _state()
        code = _window["code"] if state == "open" and _window["user_id"] == user_id else ""
        used = _used.get(_window.get("borrower", ""), {})
        back = used.get("back", "") if state in ("joining", "linked") else ""
        if back in ("waiting", "taken") and used["back_until"] < time.monotonic():
            back = "failed"
        return {"state": state, "code": code, "name": used.get("name", ""), "back": "waiting" if back == "taken" else back,
                "expires_in": max(0, int(_window["expires"] - time.monotonic())) if state == "open" else 0}


def settled(borrower_id: str, *, done: bool = True) -> None:
    """渡した許可を、相手が確定した。done が偽なら、相手がやめた（登録できなかった）。"""
    with _lock:
        if borrower_id in _used:
            _used[borrower_id]["linked"] = done


def take_back(borrower_id: str) -> dict[str, str]:
    """つないだばかりの相手が「こちらも使ってよい」と言ってきた。受けるのは、番号 1 つにつき 1 回だけ（好きなときに、好きな宛先を見に行かせない）。
    返すのは、番号を使った時の相手の名前と instance_id。確かめるのに、ここで名乗り直した値は使わない。"""
    with _lock:
        used = _used.get(borrower_id)
        if not (used and used["linked"] and used["back"] == "waiting" and used["back_until"] > time.monotonic()):
            raise LendError(409, "back_closed", "つないだ直後の 1 回だけ受けます。もう一度、新しい番号でつないでください")
        used["back"] = "taken"
        return {"name": used["name"], "instance_id": used["instance_id"]}


def back_done(borrower_id: str, ok: bool) -> None:
    with _lock:
        if borrower_id in _used:
            _used[borrower_id]["back"] = "linked" if ok else "failed"


def pair(code: str, name: str, instance_id: str, back: bool = False) -> dict[str, Any]:
    """番号が合えば、この相手だけの鍵と許可を渡す。back は、相手が続けて「こちらも使ってよい」と言ってくるか（link/back.py）。"""
    from app.addons import remote

    with _lock:
        if not is_open():
            raise LendError(409, "window_closed", "相手の機械の画面で「つなぐ」を押して、番号を出してください")
        if not secrets.compare_digest(_window["code"], code):
            _window["wrong"] += 1
            raise LendError(403, "bad_code", "番号が違います" if is_open() else "番号の間違いが続いたので、窓を閉じました。もう一度「つなぐ」を押して、新しい番号を出してください")
        if instance_id == remote._instance_id():  # noqa: SLF001
            raise LendError(409, "same_machine", "この機械自身です。別の機械の番号を入れてください")
        if not manager(_window["user_id"]):
            _window.clear()
            raise LendError(409, "window_closed", "番号を出した管理者が無効になりました。もう一度「つなぐ」を押してください")
        row, secret, key = lending.link(name, instance_id, _window["addons"], _window["permits"], _window["user_id"])
        _window.update(code="", borrower=row["id"])                            # 番号は 1 回きり
        now = time.monotonic()
        for old in [one for one, used in _used.items() if used["back_until"] < now]:
            del _used[old]
        _used[row["id"]] = {"name": name, "instance_id": instance_id, "linked": False, "back": "waiting" if back else "", "back_until": now + BACK_SECONDS}
    return {**about(), "instance_id": remote._instance_id(), "api_key": key, "secret": secret, "borrower_id": row["id"], "network": lent.network()}
