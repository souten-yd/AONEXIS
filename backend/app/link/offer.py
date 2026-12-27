"""ほかの AONEXIS につながせる側（docs/connect-machines.md）。相手に見せる 6 桁の窓と、つないだ相手へ渡す物。

- 窓はメモリに 1 つだけ。10 分・1 回きりで、番号を 5 回まちがえられたら閉じる。番号を見られるのは、開いた管理者だけ。
- 渡すのは、この相手だけのゲートウェイの鍵と、Add-on の貸し借りの許可（addons/lending.link。新しい許可の仕組みは作らない）、起こすのに要る値。
  許可は 2 分の仮の物で、相手が登録を終えて初めて本物になる。途中で切れたら、許可も鍵も自分で消える。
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
from app.security.permits import manager

SCHEMA = "aonexis-link/1"
WINDOW_SECONDS = 600
MAX_WRONG = 5

_lock = threading.Lock()
_window: dict[str, Any] = {}           # code・expires・user_id・addons・permits・wrong。使った後は borrower（許可の行の id）・name・linked


def safe_path(request: Request) -> bool:
    """番号と鍵が、途中の機械に見えない道で来たか: この機械の中・https・Tailscale。
    相手の住所は kernel が教える物だけを見る。中継の見出しがあれば住所は中継の物なので、https のときだけ受ける
    （https かどうかは uvicorn が決める。見出しを信じるのは、同じ機械の中継から来たときだけ）。"""
    if request.scope.get("scheme") == "https" or is_loopback(request):
        return True
    return request.client is not None and nodes.in_tailnet(request.client.host) and not _relayed(request)


def about() -> dict[str, Any]:
    from app.addons.remote import own_name
    from app.models_mgmt.node_status import _app_version

    return {"schema": SCHEMA, "name": own_name(), "os": host.node_kind, "version": _app_version()}


def _state() -> str:
    if not _window or _window["expires"] + WINDOW_SECONDS < time.monotonic():         # 済んだ結果は、いつまでも出さない
        return "closed"
    if _window.get("borrower"):
        held = any(row["id"] == _window["borrower"] for row in lending._borrowers())  # noqa: SLF001 - 許可の行は lending が持つ
        if _window.get("linked"):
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
    with _lock:
        _window.clear()


def view(user_id: int) -> dict[str, Any]:
    """管理者の画面。番号は、開いた本人にだけ返す。"""
    with _lock:
        state = _state()
        code = _window["code"] if state == "open" and _window["user_id"] == user_id else ""
        return {"state": state, "code": code, "name": _window.get("name", ""),
                "expires_in": max(0, int(_window["expires"] - time.monotonic())) if state == "open" else 0}


def settled(borrower_id: str) -> None:
    """渡した許可を、相手が確定した（登録を終えた）。"""
    with _lock:
        if _window.get("borrower") == borrower_id:
            _window["linked"] = True


def pair(code: str, name: str, instance_id: str) -> dict[str, Any]:
    """番号が合えば、この相手だけの鍵と許可を渡す。"""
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
        _window.update(code="", borrower=row["id"], name=name)                 # 番号は 1 回きり
    return {**about(), "api_key": key, "secret": secret, "borrower_id": row["id"], "network": lent.network()}
