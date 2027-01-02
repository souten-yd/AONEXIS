"""「聞いてから」の台帳（このプロセスの中だけ。約束は docs/design-one-computer.md の 3 節）。

サーバーは、起こす前・家の外へ送る前に聞く決まりなら、起こさず・送らずに `needs_ask` を返し、ここに 1 行残す。画面が聞いて、人が「はい」と答えたら:
- 起こす（what=wake）: 起こし始める。もう一度頼めば、起きるのを待って進む。頼んだ本人が答えられるのは、設定が「聞いてから」のとき（code=ask）だけ。
  機械ごとの「自動で起こさない」やゲームをする機械の決まりを越える問いに答えられるのは、settings.manage の人だけ（本人には answerable = false と、だれに頼むか = who を付けて見せる）。答えた時にも、いまの決まりで見直す（router.answer_ask）。
- 送る（what=outside）: 同じ頼み手・同じモデルの 1 回だけを通す。回の印（会話の 1 回の返事）があれば、最初に使った回だけ。無ければ PASS_S の間。
「いいえ」は、機械と頼んだ人の組ごとに NO_S の間覚え、聞き直さずに、起こさない扱いにする。
答えるまで何も起きない。EXPIRES_S たてば消える。待っている頼み（Hold）の問いは、その頼みが終われば消える。本文・鍵は持たない。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.placement.wake import Answer

CODE = "needs_ask"
WHO = "設定を管理できる人"               # 頼んだ本人が答えられない問いを、だれに頼むか
HOW = "起こしてよければ、その機械の「起こす」を押してから、もう一度頼んでください"
EXPIRES_S = 600.0
PASS_S = 1800.0
NO_S = 3600.0                          # 「いいえ」を覚えている長さ
MOST = 50

_lock = threading.Lock()


class Hold:
    """問いの答えを待っている頼み 1 つ（addons/remote.py の Link.patiently）。待ち終わったら release で手放す。"""
    gone = False


@dataclass
class Ask:
    what: str                          # wake | outside
    target: str                        # 機械の id か、モデルの名前
    name: str                          # 画面に出す名前
    text: str                          # 聞く文
    by: str = ""                       # 頼んだ道（opencode・assistant など）。送る方の通しは、この道だけに効く
    owner: int | None = None           # 頼んだ人（分からなければ None。管理者にだけ見せる）
    turn: str = ""
    code: str = ""                     # 起こす前に聞く訳（wake.Answer.code）
    need: str = ""                     # ゲームをする機械が要る訳
    wake_s: float | None = None        # 起きるまでの見込み（前に起こした時の秒数。まだ無ければ None）
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    at: float = field(default_factory=time.time)
    holds: set[Hold] = field(default_factory=set)      # この問いの答えを、いま待っている頼み
    kept: float = 0.0                  # 待たずに断られ、答えた後に頼み直す頼みが、最後に聞いた時刻（無ければ 0）


_asks: OrderedDict[str, Ask] = OrderedDict()
_passes: dict[tuple[str, str], tuple[float, str, int | None]] = {}      # (モデル, 道) → (期限, 結び付いた回, 人)
_owners: OrderedDict[str, int] = OrderedDict()                          # 回 → 人
_nos: dict[tuple[str, int | None], float] = {}                          # (機械, 頼んだ人) → 「いいえ」の期限


def _now() -> float:
    return time.time()


def _sweep() -> None:
    for one in [one for one in _asks.values() if not 0 <= _now() - one.at < EXPIRES_S]:
        _asks.pop(one.id, None)
    for key in [key for key, (until, _turn, _owner) in _passes.items() if until <= _now()]:
        _passes.pop(key, None)
    for who in [who for who, until in _nos.items() if until <= _now()]:
        _nos.pop(who, None)


def own(turn: str, owner: int | None) -> None:
    """会話の 1 回が、だれの物か（ゲートウェイに届く頼みには、人が書いていない）。"""
    if turn and owner is not None:
        with _lock:
            _owners[turn] = owner
            while len(_owners) > 500:
                _owners.popitem(last=False)


def _add(ask: Ask, hold: Hold | None = None) -> Ask | None:
    """同じ事を 2 度聞かない。「いいえ」と答えたばかりなら None。hold は、答えを待つ頼み。"""
    with _lock:
        _sweep()
        if hold is not None and hold.gone:             # 聞いている間に、待つのをやめた
            return None
        ask.owner = _owners.get(ask.turn) if ask.owner is None else ask.owner
        if ask.what == "wake" and (ask.target, ask.owner) in _nos:
            return None
        same = next((one for one in _asks.values() if (one.what, one.target, one.by, one.owner) == (ask.what, ask.target, ask.by, ask.owner)), None)
        if same is not None:
            same.text, same.turn, same.at, same.code, same.need, same.wake_s = ask.text, ask.turn or same.turn, ask.at, ask.code, ask.need, ask.wake_s
            ask = same
        if hold is None:
            ask.kept = ask.at
        else:
            ask.holds.add(hold)
        _asks[ask.id] = ask
        while len(_asks) > MOST:
            _asks.popitem(last=False)
        return ask


def release(hold: Hold) -> None:
    """待ち終わった（戻った・諦めた・取り消した）。その頼みだけが使っていた問いを閉じる。断られた頼みも使っている問いは、そちらが聞いた時からの期限に戻す。"""
    with _lock:
        hold.gone = True
        for one in [one for one in _asks.values() if hold in one.holds]:
            one.holds.discard(hold)
            if not one.holds and one.kept:
                one.at = one.kept
            elif not one.holds:
                _asks.pop(one.id)


def wake(node: dict[str, Any], answer: Answer, *, owner: int | None = None, turn: str = "", hold: Hold | None = None) -> Ask | None:
    """起こしてよいか聞く。node は、登録か、配り方の機械の姿。None なら、この人はさっき「いいえ」と答えたので、起こさない（訳は node_words.NO_WAKE["declined"]）。"""
    return _add(Ask("wake", node["id"], str(node.get("name") or node["id"]), f"{node.get('name') or node['id']} を起こして使いますか（{answer.text}）",
                    owner=owner, turn=turn, code=answer.code, need=answer.need, wake_s=node.get("wake_s") or node.get("wake_seconds") or None), hold)


def outside(model: str, by: str, *, owner: int | None = None, turn: str = "") -> Ask | None:
    return _add(Ask("outside", model, model, f"この頼みを、家の外の AI（{model}）へ送りますか。送るのは{'今回だけ' if turn else f'この後 {PASS_S / 60:.0f} 分の、同じ所からの頼みだけ'}です", by=by, owner=owner, turn=turn))


def shown(ask: Ask, answerable: bool | None = None) -> dict[str, Any]:
    """画面へ出す形。answerable を渡さなければ、頼んだ本人が見るとする（持ち主の分からない問いは、見ている人も分からないので、答える時に確かめる）。"""
    if answerable is None:
        answerable = ask.owner is None or _may(ask, ask.owner, False) or _manages(ask.owner)
    return {"id": ask.id, "what": ask.what, "code": ask.code, "answerable": answerable, "who": "" if answerable else WHO, "target": ask.target, "name": ask.name, "text": ask.text,
            "wake_s": ask.wake_s, "turn": ask.turn, "at": round(ask.at, 1), "until": round(ask.at + EXPIRES_S, 1)}


def detail(message: str, asked: Ask) -> dict[str, Any]:
    """HTTP の断りの中身（どの頼み方でも同じ形）。error は OpenAI の形の呼び手のため。"""
    ask = shown(asked)
    return {"code": CODE, "message": message, "ask": ask, "error": {"code": CODE, "type": CODE, "message": message, "ask": ask}}


def said(body: Any) -> str:
    """ゲートウェイの断りの本文が needs_ask なら、その文（JSON のまま画面に出さないため）。"""
    try:
        detail = json.loads(body).get("detail")
        return str(detail["message"]) if detail["code"] == CODE else ""
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""


def _manages(user_id: int) -> bool:
    from app.database import SessionLocal
    from app.models import User
    from app.security.deps import user_permissions

    with SessionLocal() as db:
        return (user := db.get(User, user_id)) is not None and "settings.manage" in user_permissions(user)


def _may(ask: Ask, user_id: int, manager: bool) -> bool:
    """この人が答えてよい問いか（見せる時も、答える時も、ここで決める）。"""
    return manager and (ask.owner in (None, user_id) or ask.code not in ("", "ask")) or ask.owner == user_id and ask.code in ("", "ask")


def listing(user_id: int, *, manager: bool) -> list[dict[str, Any]]:
    with _lock:
        _sweep()
        return [shown(one, may) for one in _asks.values() if (may := _may(one, user_id, manager)) or one.owner == user_id]


def find(ask_id: str, user_id: int, *, manager: bool) -> tuple[Ask | None, bool]:
    """(1 行, この人が答えてよいか)。ほかの人の頼みの物は、無いのと同じ。持ち主の分からない物と、設定を越える物に答えられるのは、settings.manage の人だけ。"""
    with _lock:
        _sweep()
        found = _asks.get(ask_id)
        may = found is not None and _may(found, user_id, manager)
        return (found if may or found is not None and found.owner in (None, user_id) else None), may


def close(ask: Ask, yes: bool) -> bool:
    """答えた 1 行を、台帳から外す。もう外れていれば False。"""
    with _lock:
        if _asks.pop(ask.id, None) is None:
            return False
        if not yes and ask.what == "wake":
            _nos[ask.target, ask.owner] = _now() + NO_S
        return True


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
    _nos.clear()
