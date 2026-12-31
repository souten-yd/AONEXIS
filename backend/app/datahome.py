"""data の置き場と鍵が「あるはずなのに無い」まま、黙って作り直さないための目印（docs/design-resilience-and-security.md 1 節の 6・17）。

何が困るか: 外付けに置いた data が見えないまま起動すると、空の data・新しい鍵・空の DB で立ち上がり、後から元の data が戻っても
食い違う（macOS では、空のフォルダが残っていると、ディスクが別の名前でつながる）。`secret.key` だけが無いときは、新しい鍵が作られ、
封じてあった値が全部「未設定」に見える。

決まり:
- data の中に目印（`.aonexis-data`。id と、鍵の印）を置き、設定ファイルの隣に控え（`data-home.json`。data の道と id）を置く。
  どちらも、起動が済んだときに `stamp()` が書く。
- 止めるのは、**控えがあるのに、その道の data が見えない・空のとき**と、**目印に鍵の印があるのに `secret.key` が無いとき**だけ。
  初めての導入（控えも data も無い）と、この仕組みより前からある data（控えも目印も無い）は、何も止めない。
- 止めるときは落ちずに待つ（5 秒ごとに見直す）。外付けが後からつながれば、そのまま起動が続く。
- 目印の id の食い違い・鍵の印の食い違いは、止めずに記録だけ残して付け直す（交代で鍵と中身が入れ替わるため）。

設定の道を別の所へ変えたときは、新しい置き場として扱う（控えを書き直す）。
"""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from app import jsonfile
from app.config import config_path, get_config

logger = logging.getLogger("control_deck.datahome")

MARK = ".aonexis-data"
WITNESS = "data-home.json"
KEY = "secret.key"
POLL_SECONDS = 5.0
REMIND_SECONDS = 60.0
START_SECONDS = 120.0            # 待っている間、起動の上限をこれだけ先へ延ばし続ける（直ってから起動し終えるまでの分も入る）

armed = False       # 本物の起動（app.server）のときだけ True。試験や CLI が、設定の隣へ控えを書かないように


def root() -> Path:
    """設定の data の道。作らない（`config.data_dir()` は無ければ作る）。"""
    return Path(get_config().data_dir).expanduser()


def witness_path() -> Path:
    path = config_path()
    return (path.parent if path is not None else Path.home() / ".config" / "control-deck") / WITNESS


def _read(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def mark(home: Path | None = None) -> dict | None:
    return _read((home or root()) / MARK)


def _has_content(folder: Path) -> bool:
    try:
        return any(not item.name.startswith(".") for item in folder.iterdir())
    except OSError:
        return False


def problem() -> str:
    """data が「あるはずなのに見えない」ときの理由。問題が無ければ空。data には触らない（作らない）。"""
    witness = _read(witness_path())
    here = root()
    if witness is None or witness.get("path") != str(here):
        return ""                                   # 初めて・前からある data・置き場を変えた
    hint = "外付けのディスクが外れていないか確かめてください。置き場を作り直すなら " + str(witness_path()) + " を消します"
    if not here.is_dir():
        return f"data の置き場が見えません（{here}）。{hint}"
    if (here / MARK).is_file() or _has_content(here):
        return ""                                   # 目印が無くても、中身があれば使う（写しから戻した data）
    return f"data の置き場が空です（{here}）。前はここにデータがありました。{hint}"


def key_expected(home: Path | None = None) -> bool:
    """この data には、もう鍵があったか（目印に鍵の印がある）。"""
    return bool((mark(home) or {}).get("key_id"))


def key_problem(home: Path | None = None) -> str:
    """鍵が「あるはずなのに無い」ときの理由。問題が無ければ空。"""
    home = home or root()
    if not key_expected(home) or (home / KEY).is_file():
        return ""
    return (f"鍵（{home / KEY}）がありません。新しい鍵は作りません（封じてある値が全部読めなくなるため）。"
            f"バックアップか控えの鍵を戻してください。鍵を作り直すなら {home / MARK} を消します")


def _say(level: int, text: str) -> None:
    """待っている間は、まだログの設定が無い（uvicorn が始まる前）。そのときは、時刻を付けて標準エラーへ書く。"""
    if logging.getLogger().handlers or logger.handlers:
        logger.log(level, text)
    else:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {logging.getLevelName(level)} {logger.name}: {text}", file=sys.stderr, flush=True)


def _hold_start(reason: str) -> None:
    """起こした側に、まだ起動の途中だと伝える。伝えないと、systemd（Type=notify）は起動の上限で落とし、起こし直しを繰り返す。
    番人（guard/）は続けて落ちたとみなし、正常な版を前の版へ戻す。"""
    from app.maintenance.watchdog import sd_notify

    sd_notify(f"EXTEND_TIMEOUT_USEC={int(START_SECONDS * 1e6)}\nSTATUS=起動を止めています: {' '.join(reason.split())[:200]}")


def wait(check: Callable[[], str], *, sleep: Callable[[float], None] = time.sleep, limit: float | None = None) -> str:
    """問題が無くなるまで待つ。落ちて起こし直されるのを繰り返さず、直ればそのまま続ける。limit を過ぎたら、その理由を返す（試験用）。"""
    waited, said = 0.0, -REMIND_SECONDS
    while reason := check():
        if waited - said >= REMIND_SECONDS:
            _say(logging.ERROR, f"起動を止めています: {reason}")
            said = waited
        _hold_start(reason)
        if limit is not None and waited >= limit:
            return reason
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS
    if waited:
        _say(logging.INFO, "置き場と鍵がそろったので、起動を続けます")
    return ""


def _key_id() -> str:
    path = root() / KEY
    if not path.is_file():
        return ""
    from app.security import crypto

    try:
        return crypto.key_id(path.read_bytes().strip())
    except (OSError, ValueError):
        return ""


def note_key(key_id: str, home: Path | None = None) -> None:
    """鍵を作ったとき、その印を目印に書く。目印がまだ無ければ何もしない（起動が済んだときに stamp が書く）。"""
    current = mark(home)
    if current is not None and current.get("key_id") != key_id:
        try:
            _write_mark({**current, "key_id": key_id}, home)
        except OSError:
            pass                                    # 次の起動の stamp が書く


def _write_mark(value: dict, home: Path | None = None) -> None:
    jsonfile.write_json((home or root()) / MARK, value, indent=None)


def stamp() -> None:
    """起動が済んだときに、目印と控えを書く（無ければ作る。食い違いは記録して付け直す）。失敗しても起動は止めない。"""
    if not armed:
        return
    try:
        here = root()
        current, key_id = mark(), _key_id()
        if current is None or not current.get("id"):
            current = {"id": uuid.uuid4().hex, "created": int(time.time()), "key_id": key_id}
            _write_mark(current)
        elif key_id and current.get("key_id") != key_id:
            if current.get("key_id"):
                logger.warning("鍵が前の起動のときと違います（交代・写しからの戻しなら正常です）。目印を付け直します")
            current = {**current, "key_id": key_id}
            _write_mark(current)
        witness = _read(witness_path())
        if witness is not None and witness.get("path") == str(here) and witness.get("id") != current["id"]:
            logger.warning("data の目印が前の起動のときと違います（別の data に入れ替わりました）。控えを付け直します")
        wanted = {"path": str(here), "id": current["id"]}
        if witness != wanted:
            jsonfile.write_json(witness_path(), wanted, indent=None, make_parents=True)
    except OSError as exc:
        logger.warning("data の目印を書けません: %s", exc.strerror or exc)
