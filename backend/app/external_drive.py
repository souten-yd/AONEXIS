"""外付けのディスクに、作り直せて書き換えの多い物を置くための部品（受け取った成果物の一時フォルダ・配った仕事の作業場所）。

どの外付けに置くかの設定は 1 つで、受け取り箱（addons/inbox.py）が持つ。使う前に毎回書けるかを確かめ、駄目なら呼んだ側が内蔵へ切り替える。
外付けは、抜ける・macOS の許可待ちで読み書きが固まる、のどちらも起きる。初めに触るときは必ず `on_drive` を通す。
"""
from __future__ import annotations

import errno
import os
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.security.paths import is_within

PROBE_S = 3.0                             # 外付けが答えるのを待つ秒数
_stuck: dict[str, threading.Thread] = {}


def on_drive(drive: str, call: Callable, *args: Any, wait: float = PROBE_S) -> Any:
    """外付けの読み書き。固まっても wait 秒で見切り、OSError にする。固まっている間は、次からは待たずに断る。drive が空なら内蔵。"""
    if not drive:
        return call(*args)
    stuck = _stuck.get(drive)
    if stuck is not None and stuck.is_alive():
        raise OSError(errno.ETIMEDOUT, "外付けが応答しません")
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call(*args)
        except BaseException as exc:  # noqa: BLE001 - 呼んだ側の thread で上げ直す
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True, name="external-drive")
    thread.start()
    thread.join(wait)
    if thread.is_alive():
        _stuck[drive] = thread
        raise OSError(errno.ETIMEDOUT, "外付けが応答しません")
    if "error" in box:
        raise box["error"]
    return box["value"]


def mounted(drive: str) -> bool:
    return os.path.ismount(drive)       # 外した後にフォルダだけが残る OS で、内蔵へ書かない


def _probe(drive: str, folder: Path) -> None:
    if not mounted(drive):
        raise FileNotFoundError(errno.ENOENT, "外付けが見えません", drive)
    if not is_within(folder.resolve(), Path(drive).resolve()):
        raise PermissionError(errno.EPERM, "外付けの置き場が、外付けの外を指しています", str(folder))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    check = folder / f".check-{uuid.uuid4().hex}"
    check.write_bytes(b"ok")
    check.unlink()


def probe(drive: str, folder: Path) -> None:
    """外付けの folder に、今、書けるか。書けなければ OSError。"""
    on_drive(drive, _probe, drive, folder)
