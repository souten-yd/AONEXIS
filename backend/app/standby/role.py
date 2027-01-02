"""役（表・控え）と、表だけが動かす物の入切。

data/standby.json（0600）: {role: "active"|"standby", epoch, instance_id, peer, last_copy, shared_until, home, projects_at, settings, reverse}
- epoch の大きい方が表。交代のたびに 1 増える。
- peer: 相手。司令塔では控えのノードと封じた秘密の値、控えでは許可した相手の名前。
- shared_until: この時刻までの中身は、相手も持っている（取り残された会話を探す起点。この機械の時計）。
- last_copy: 司令塔では最後に写せた写し {id, at, made_at, bytes, sent}。
- settings: 写す時の決まり（司令塔）。無い項目は SETTINGS。
- home: いまの DB の「機械に結び付いた行」（登録したアプリ・端末の予約）の持ち主。違う機械では動かさない。
- projects_at: プロジェクトを写さずに引き継いだとき、置いてある機械 {id, name}。この機械にあるなら None。
- reverse: 代わりに表になっている間に、前の司令塔へ「これからは控えになってほしい」と頼んだ記録（link.py の「向きを変える」）。
  相手が許可するまで、peer（前の司令塔への許可）はそのまま。頼んでいなければ None。
ファイルが無ければ、いままでどおりの表（何も止めない）。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.config import data_dir
from app.jsonfile import write_json
from app.security import keystore

logger = logging.getLogger("control_deck.standby")

FREEZE_SECONDS = 10 * 60             # 戻している途中の書き込み止め。相手から音沙汰が無ければ、自分で解く
DEFAULT: dict[str, Any] = {"role": "active", "epoch": 1, "instance_id": "", "peer": None, "last_copy": None, "shared_until": None, "home": "", "projects_at": None, "settings": {}, "reverse": None}
SETTINGS: dict[str, Any] = {"interval_min": 60, "after_work": True, "before_sleep": True, "daily": "", "projects": False}
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_LOCK = threading.RLock()
_waiting: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
_held = False                        # 起動の直後、相手に役を聞き終わるまで
_frozen_until = 0.0
_elsewhere: frozenset[str] = frozenset()      # 相手（表）で動いている Add-on。役を見くらべるたびに聞く
_frozen_mark = ""                    # 止めた回ごとの印。途中で解けたことを、戻す側が見分ける


def path() -> Path:
    return data_dir() / "standby.json"


def root(*parts: str) -> Path:
    folder = (data_dir() / "standby").joinpath(*parts)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def load() -> dict[str, Any]:
    """覚えている役。手で直して形の崩れた欄は、既定に戻して読む（起動と画面を止めない）。"""
    state = {**DEFAULT, **keystore.read_json(path())}
    for key in ("peer", "last_copy", "reverse", "settings"):
        if not isinstance(state[key], dict):
            state[key] = DEFAULT[key]
    return state


def update(**values: Any) -> dict[str, Any]:
    with _LOCK:
        state = {**load(), **values}
        state["instance_id"] = state["instance_id"] or uuid.uuid4().hex
        write_json(path(), state)
    _wake()
    return state


def settings() -> dict[str, Any]:
    return {**SETTINGS, **load()["settings"]}


def instance_id() -> str:
    return load()["instance_id"] or update()["instance_id"]


def is_active() -> bool:
    """予定・ニュース・通知などを動かしてよいか。"""
    return not _held and not frozen() and load()["role"] == "active"


def heard_addons(ids: Any) -> None:
    """相手が「自分で動かしている」と言った Add-on。言わない相手（控え・古い版）なら空にする。"""
    global _elsewhere
    _elsewhere = frozenset(str(one) for one in ids[:200]) if isinstance(ids, list) else frozenset()


def runs_elsewhere(addon_id: str) -> str:
    """控えの間、この Add-on を表の機械が動かしているなら、その機械の名前（ここで止まっているのは異常ではない）。違えば空。"""
    if addon_id not in _elsewhere or (state := load())["role"] != "standby":
        return ""
    return str((state["peer"] or {}).get("name") or "表の機械")


def copied_until() -> float | None:
    """控えの間、この時刻までの中身は表の写し（表にも同じ物がある）。控えでなければ None。"""
    state = load()
    return state["shared_until"] if state["role"] == "standby" else None


def owns_machine_rows() -> bool:
    """DB の中の、機械に結び付いた行（登録したアプリ・端末の予約）を動かしてよいか。よその機械の DB を引き継いでいる間は動かさない。"""
    state = load()
    return not state["home"] or state["home"] == state["instance_id"]


# ---- 書き込みを止める（表に戻す途中だけ）
def freeze(on: bool) -> str:
    """止める（もう止めていれば、期限だけ延ばす）・解く。止めた回の印を返す。"""
    global _frozen_until, _frozen_mark
    changed = on != frozen()
    if changed:
        _frozen_mark = uuid.uuid4().hex if on else ""
    _frozen_until = time.monotonic() + FREEZE_SECONDS if on else 0.0
    if changed:
        logger.info("書き込みを%s", "止めました（司令塔へ戻す途中）" if on else "受け付けます")
        _wake()
    return _frozen_mark


def frozen() -> bool:
    return time.monotonic() < _frozen_until


def refuses(method: str, url_path: str) -> bool:
    """この要求を、いまは断るか。ログインと、控えの口・LLM のゲートウェイは通す。"""
    return (frozen() and method in WRITES and url_path.startswith("/api/")
            and not url_path.startswith(("/api/v1/llm/", "/api/v1/auth/", "/api/v1/standby")))


def hold(on: bool) -> None:
    """起動の直後は、相手がもう表になっていないかを聞き終わるまで、表だけの物を始めない（2 台で同じ事をしない）。"""
    global _held
    if _held != on:
        _held = on
        _wake()


# ---- 表だけが動かす物
def _wake() -> None:
    for loop, event in list(_waiting):
        with contextlib.suppress(RuntimeError):            # 閉じた loop（試験）
            loop.call_soon_threadsafe(event.set)


async def _until(active: bool) -> None:
    entry = (asyncio.get_running_loop(), asyncio.Event())
    _waiting.add(entry)
    try:
        while await asyncio.to_thread(is_active) is not active:
            with contextlib.suppress(TimeoutError):        # 書き込み止めの期限切れだけは知らせが来ない
                async with asyncio.timeout(5 if frozen() else None):       # wait_for は、Python 3.11 で取り消しを飲み込むことがある
                    await entry[1].wait()
            entry[1].clear()
    finally:
        _waiting.discard(entry)


async def only_active(run: Callable[[], Awaitable[Any]]) -> Any:
    """run（常駐の仕事）を、この機械が表の間だけ動かす。控えになったら止め、表に戻ったら始めから動かす。"""
    while True:
        await _until(True)
        work, stop = asyncio.ensure_future(run()), asyncio.ensure_future(_until(False))
        try:
            await asyncio.wait({work, stop}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                return work.result()
        finally:
            for task in (work, stop):
                task.cancel()
            await asyncio.gather(work, stop, return_exceptions=True)


def reset_for_tests() -> None:
    global _held, _frozen_until, _elsewhere
    _held, _frozen_until, _elsewhere = False, 0.0, frozenset()
