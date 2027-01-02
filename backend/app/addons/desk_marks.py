"""ほかの機械（借り手）が触った会話・作業場の印。端末を許していない借り手が触った物の AI には、この機械の上で直接動く道具を渡さない。約束は docs/one-desk.md の「許可」。

AI の道具（agent_mcp.py）は、許した管理者の権限で動く。だれが頼んだかは、画面の API（desk.py）を通った時にここへ控え、次の所で引く。
- 会話の AI は、OpenCode のサーバーとその鍵を、持ち主の会話と分ける（chat_server.ensure）。鍵にも借り手を書くので、作り直しても落ちない。
- 持ち主の返事の途中で借り手が触ったときは、いま動いているサーバーに印が移る。作業場はサーバーも鍵も 1 つなので、作業場に印が付く。
- 道具を使うたびに、いまの許しで決める（limited）。許しを外すと、動いている会話にもすぐ効き、許し直すと戻る。居なくなった借り手の印は、許しの無い物として残る。
- 控えが壊れて読めないときは、だれが触ったか分からないので、どの会話・作業場にも「分からない」の印（UNKNOWN）が付いていることにする。
- 会話を消しても、会話の印は消さない。その会話から始めたチームが動いていると、印が無くなったとたんに制限が外れるため（1 件 60 バイトほど）。
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable
from typing import Any

from app import http_body
from app.addon_runtime import grants
from app.addons import lending
from app.security import keystore

TALK, BOX, SERVER = "talk:", "box:", "server:"           # 印を付ける物: 会話の id・作業場の名前・会話のサーバーの番号
_TALKS, _BOXES = "chat/conversations/{conv_id}/", "opencode/workspaces/{name}/"
_PLAIN = {"title", "archived"}           # 会話の設定のうち、後の送信の力を変えない物。ほか（AI チームの入切と、これから増える物）は、触ったとみなす
_LOCK = threading.Lock()
UNKNOWN = "?"            # 控えが壊れて、だれが触ったか分からない。触れる機械の全部に端末を許しているときだけ、制限しない
logger = logging.getLogger(__name__)


def _path():
    return grants.lending_root() / "desk-marks.json"


def _load() -> dict[str, Any]:
    """{"by": {物: [借り手の id]}, "ran": {会話のサーバーの番号: {"talks": [会話], "box": 作業場}}}"""
    empty: dict[str, Any] = {"by": {}, "ran": {}}
    try:
        kept = json.loads(_path().read_text(encoding="utf-8"))
        if isinstance(kept, dict) and all(isinstance(kept.get(key, {}), dict) for key in empty):
            return {**empty, **kept}
    except FileNotFoundError:
        return empty
    except (OSError, ValueError):
        pass
    logger.error("借り手の印の控え（%s）が読めません。端末を許していない機械があるあいだ、AI の強い道具を止めます", _path().name)
    return {**empty, "lost": True}           # 次に書くときも残す（書き直しただけで、制限が外れないように）


def _add(kept: dict[str, Any], what: str, ids: Iterable[str]) -> bool:
    have = kept["by"].get(what, [])
    kept["by"][what] = [*have, *(new := [one for one in ids if one not in have])]
    if not kept["by"][what]:
        del kept["by"][what]
    return bool(new)


def note(borrower: str, method: str, shape: str, values: dict[str, str], asked: dict[str, Any]) -> None:
    """借り手が、会話か作業場を変えようとしている。中へ渡す前に控える。asked は会話の頼みの本文。"""
    sets = method == "PATCH" and f"{shape}/" == _TALKS and any(value is not None and key not in _PLAIN for key, value in asked.items())
    if method == "GET" or not (sets or shape.startswith((_TALKS, _BOXES))):
        return
    if shape.startswith(_BOXES):
        touched = [BOX + values["name"]]
    else:
        touched = [TALK + values["conv_id"]]
    with _LOCK:
        kept = _load()
        if "conv_id" in values:
            touched += [BOX + run["box"] if run["box"] else SERVER + key for key, run in kept["ran"].items() if values["conv_id"] in run["talks"]]
        if any([_add(kept, one, [borrower]) for one in touched]):
            keystore.write_json(_path(), kept)


def made(borrower: str, shape: str, answer: bytes | bytearray) -> None:
    """借り手が作業場を作った。中の AI の道具は作る時に選ぶので、後で持ち主が使うときのために控える。名前は、任せたときは答えにだけある。"""
    given = http_body.json_of(answer) if f"{shape}/{{name}}/" == _BOXES else None
    if not isinstance(given, dict) or not given.get("name"):
        return
    with _LOCK:
        kept = _load()
        if _add(kept, BOX + str(given["name"]), [borrower]):
            keystore.write_json(_path(), kept)


def who(what: str) -> list[str]:
    """これに触った借り手。"""
    kept = _load()
    return [*kept["by"].get(what, []), *([UNKNOWN] if kept.get("lost") else [])]


def limited(borrowers: Iterable[str]) -> bool:
    """この中に、いま端末を許していない借り手が居るか。"""
    ids = set(borrowers)
    if not ids:
        return False
    known = [row for row in lending._borrowers() if row["state"] == "approved"]  # noqa: SLF001
    free = {row["id"] for row in known if row["shell"]}
    return not ids <= (free | {UNKNOWN} if free and len(free) == len(known) else free)


def copy(conversation: str, to: str) -> None:
    """会話を分岐した。"""
    with _LOCK:
        kept = _load()
        if _add(kept, TALK + to, kept["by"].get(TALK + conversation, [])):
            keystore.write_json(_path(), kept)


def moved(old: str, new: str) -> None:
    """同じ機械がつなぎ直して、許しの行の id が変わった。"""
    with _LOCK:
        kept = _load()
        if any(old in ids for ids in kept["by"].values()):
            kept["by"] = {what: list(dict.fromkeys(new if one == old else one for one in ids)) for what, ids in kept["by"].items()}
            keystore.write_json(_path(), kept)


def started(key: str, conversation: str, box: str = "") -> None:
    """会話が、このサーバーで動く。作業場なら、会話の印が作業場に移る。"""
    with _LOCK:
        kept = _load()
        run = kept["ran"].setdefault(key, {"talks": [], "box": box})
        fresh = conversation not in run["talks"]
        if fresh:
            run["talks"].append(conversation)
        if _add(kept, BOX + box if box else SERVER + key, kept["by"].get(TALK + conversation, [])) or fresh:
            keystore.write_json(_path(), kept)


def ended(what: str) -> None:
    """サーバーが止まった・作業場が消えた（同じ番号と名前は、次の物が使う）。"""
    with _LOCK:
        kept = _load()
        ran = kept["ran"].pop(what.removeprefix(SERVER), None) if what.startswith(SERVER) else None
        if kept["by"].pop(what, None) is not None or ran is not None:
            keystore.write_json(_path(), kept)
