"""「聞いてから」の台帳（このプロセスの中だけ。約束は docs/design-one-computer.md の 3 節）。

サーバーは、起こす前・家の外へ送る前に聞く決まりなら、起こさず・送らずに `needs_ask` を返し、ここに 1 行残す。画面が聞いて、人が「はい」と答えたら:
- 起こす（what=wake）: 人が「起こす」を押したのと同じ。もう一度頼めば、起きるのを待って進む。
- 送る（what=outside）: 同じ頼み手・同じモデルの 1 回だけを通す。回の印（会話の 1 回の返事）があれば、最初に使った回だけ。無ければ PASS_S の間。
答えるまで何も起きない。EXPIRES_S たてば消える。本文・鍵は持たない。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

CODE = "needs_ask"
HOW = "起こしてよければ、画面の問いに「はい」と答えるか「起こす」を押してから、もう一度頼んでください"
EXPIRES_S = 600.0
PASS_S = 1800.0
MOST = 50

_lock = threading.Lock()


@dataclass
class Ask:
    what: str                          # wake | outside
    target: str                        # 機械の id か、モデルの名前
    name: str                          # 画面に出す名前
    text: str                          # 聞く文
    by: str = ""                       # 頼んだ道（opencode・assistant など）。送る方の通しは、この道だけに効く
    owner: int | None = None           # 頼んだ人（分からなければ None。管理者にだけ見せる）
    turn: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    at: float = field(default_factory=time.time)


_asks: OrderedDict[str, Ask] = OrderedDict()
_passes: dict[tuple[str, str], tuple[float, str, int | None]] = {}      # (モデル, 道) → (期限, 結び付いた回, 人)
_owners: OrderedDict[str, int] = OrderedDict()                          # 回 → 人


def _now() -> float:
    return time.time()


def _sweep() -> None:
    for one in [one for one in _asks.values() if not 0 <= _now() - one.at < EXPIRES_S]:
        _asks.pop(one.id, None)
    for key in [key for key, (until, _turn, _owner) in _passes.items() if until <= _now()]:
        _passes.pop(key, None)


def own(turn: str, owner: int | None) -> None:
    """会話の 1 回が、だれの物か（ゲートウェイに届く頼みには、人が書いていない）。"""
    if turn and owner is not None:
        with _lock:
            _owners[turn] = owner
            while len(_owners) > 500:
                _owners.popitem(last=False)


def _add(ask: Ask) -> dict[str, Any]:
    """同じ事を 2 度聞かない。"""
    with _lock:
        _sweep()
        ask.owner = _owners.get(ask.turn) if ask.owner is None else ask.owner
        same = next((one for one in _asks.values() if (one.what, one.target, one.by, one.owner) == (ask.what, ask.target, ask.by, ask.owner)), None)
        if same is not None:
            same.text, same.turn, same.at = ask.text, ask.turn or same.turn, ask.at
            ask = same
        _asks[ask.id] = ask
        while len(_asks) > MOST:
            _asks.popitem(last=False)
        return shown(ask)


def wake(node: dict[str, Any], why: str, *, owner: int | None = None, turn: str = "") -> dict[str, Any]:
    return _add(Ask("wake", node["id"], str(node.get("name") or node["id"]), f"{node.get('name') or node['id']} を起こして使いますか（{why}）", owner=owner, turn=turn))


def outside(model: str, by: str, *, owner: int | None = None, turn: str = "") -> dict[str, Any]:
    return _add(Ask("outside", model, model, f"この頼みを、家の外の AI（{model}）へ送りますか。送るのは{'今回だけ' if turn else f'この後 {PASS_S / 60:.0f} 分の、同じ所からの頼みだけ'}です", by=by, owner=owner, turn=turn))


def shown(ask: Ask) -> dict[str, Any]:
    return {"id": ask.id, "what": ask.what, "target": ask.target, "name": ask.name, "text": ask.text, "turn": ask.turn, "at": round(ask.at, 1), "until": round(ask.at + EXPIRES_S, 1)}


def detail(message: str, ask: dict[str, Any]) -> dict[str, Any]:
    """HTTP の断りの中身（どの頼み方でも同じ形）。error は OpenAI の形の呼び手のため。"""
    return {"code": CODE, "message": message, "ask": ask, "error": {"code": CODE, "type": CODE, "message": message, "ask": ask}}


def said(body: Any) -> str:
    """ゲートウェイの断りの本文が needs_ask なら、その文（JSON のまま画面に出さないため）。"""
    try:
        detail = json.loads(body).get("detail")
        return str(detail["message"]) if detail["code"] == CODE else ""
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""


def listing(user_id: int, *, everyone: bool) -> list[dict[str, Any]]:
    with _lock:
        _sweep()
        return [shown(one) for one in _asks.values() if one.owner == user_id or everyone and one.owner is None]


def take(ask_id: str, user_id: int, *, everyone: bool) -> Ask | None:
    """答えた 1 行を、台帳から外して返す（自分の物だけ。持ち主の分からない物は管理者だけ）。"""
    with _lock:
        _sweep()
        found = _asks.get(ask_id)
        if found is None or not (found.owner == user_id or everyone and found.owner is None):
            return None
        return _asks.pop(ask_id)


def let(ask: Ask) -> None:
    """家の外へ送る 1 回を通す。"""
    with _lock:
        _passes[ask.target, ask.by] = (_now() + PASS_S, "", ask.owner)


def passes(model: str, by: str, turn: str = "") -> bool:
    """この頼みは、「はい」と答えた 1 回か。回の印があれば、最初に使った回に結び付ける（道具の往復は同じ回）。"""
    with _lock:
        _sweep()
        until, bound, owner = _passes.get((model, by), (0.0, "", None))
        if not until or owner is not None and _owners.get(turn) != owner or bound and bound != turn:
            return False
        if turn:
            _passes[model, by] = (until, turn, owner)
        return True


def reset_for_tests() -> None:
    _asks.clear()
    _passes.clear()
    _owners.clear()
