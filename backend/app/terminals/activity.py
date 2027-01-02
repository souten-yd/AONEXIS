"""端末の CLI が「動いている」か「返事待ち」か（見分けはここ 1 つ。docs/design-remote-dev.md の 3 節）。

使う所: 眠らせない理由（models_mgmt/node_status）・ホームの「作業と分岐」（home/work.py）・AONEXIS の外で開いた CLI（SSH の tmux・画面の前の端末）。

見るのは、AI の CLI と、開いたままにする対話のコマンド（エディターなど）。ほかのコマンドは、終わるまで「動いている」。
「動いている」と言うのは、次のどれかが直近 MOVED_S にあった時:
- CPU: その下のプロセスまで合わせて SPENT_S 秒以上使った。子の数では見ない（CLI は、道具のサーバーを子として持ち続ける）。CLI 自身も数える（答えを待つ間も、画面を描き、流れを読む）。
- 会話の記録: CLI が会話を書くファイルの更新時刻が動いた。中身は読まない（開かない）。
- 画面（AONEXIS の端末の中だけ）: AI の CLI は、画面の文字が作業中（commander/status.classify）。ほかは、画面が動いた。
全部外れたら「返事待ち」で、機械を休ませるのを妨げない。**どれかを読めない・見始めたばかりで分からない時は「動いている」**（仕事を途中で眠らせない方が大事）。
上限で止まり、時刻が来たら続ける CLI は LIMITED。続けるのはこの機械なので、眠らせない。

新しい常駐は作らない。眠らせてよいかは 30 秒ごとに聞かれるので、その時に見た値との差で決める。
"""
from __future__ import annotations

import collections
import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Iterable, Iterator
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, NamedTuple

from app.elapsed import since
from app.platforms import host
from app.platforms.base import processes

logger = logging.getLogger("control_deck.terminals.activity")

WORKING, WAITING, LIMITED = "working", "waiting", "limited"
MOVED_S = 300.0            # 印のゆれを吸う長さ。機械を休ませるまでの待ち（power/policy.py）とは別で、設定にしない
SPENT_S = 1.5              # その間に使った CPU。開いたままの Codex 3 つは 5 分で 0.06〜0.5 秒、画面なしで働く Claude Code は 2 秒以上（Mac で実測）
REUSE_S = 5.0              # ホームと、眠らせない理由が続けて聞いても、見るのは 1 回
CLI_NAMES = {"claude": "claude", "claude.exe": "claude", "codex": "codex", "codex.js": "codex",
             "gemini": "gemini", "opencode": "opencode", "opencode.exe": "opencode", "opencode2": "opencode"}
AI_CLIS = frozenset(CLI_NAMES.values())
OPEN_ENDED = AI_CLIS | {"vi", "vim", "nvim", "nano", "emacs", "less", "man", "top", "htop", "btop", "ssh"}
# 会話を書く場所: CLI → (置き場を変える環境変数, ふだんの置き場, 記録の形)。ここに無い CLI は、記録を読めない物として扱う
RECORDS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude", ("projects/{folder}/*.jsonl", "projects/{folder}/*/subagents/*.jsonl")),
           "codex": ("CODEX_HOME", ".codex", ("sessions/*/*/*/rollout-*.jsonl",)),
           "opencode": ("", ".local/share/opencode", ("opencode.db", "opencode.db-wal"))}


class Look(NamedTuple):
    terminals: dict[str, str]          # 開いている端末の id → 様子。待っているだけのシェルは入れない
    clis: dict[str, str]               # そのうち AI の CLI の端末の id → CLI の名前
    outside: collections.Counter       # AONEXIS の外で開いた AI の CLI の、様子 → 件数


def cli_in(args: Iterable[str] | None) -> str:
    """起動の引数から、AI の CLI の名前。CLI でなければ空。node で動く CLI は 2 つ目に出る。"""
    return next((CLI_NAMES[name] for name in (Path(arg).name for arg in list(args or ())[:2]) if name in CLI_NAMES), "")


# ---------------------------------------------------------------- CPU
class _Table:
    """いま動いているプロセスの親子。"""

    def __init__(self) -> None:
        self.rows = {proc.info["pid"]: proc.info for proc in processes("pid", "ppid", "create_time", "cmdline", "cpu_times")}
        self._below: dict[int, list[int]] = {}
        for pid, row in self.rows.items():
            self._below.setdefault(row["ppid"], []).append(pid)

    def tree(self, pid: int) -> list[int]:
        """pid と、その下の全部（近い順）。pid がいなければ空。"""
        found = [pid] if pid in self.rows else []
        for one in found:
            found += [child for child in self._below.get(one, ()) if child not in found]
        return found

    def cli(self, pid: int) -> tuple[str, int]:
        """pid の端末で開いている AI の CLI と、その番号。間にシェルのほかの物（make など）があれば、CLI ではなくその仕事なので空。"""
        from app.terminals.manager import IDLE_COMMANDS

        level = [pid] if pid in self.rows else []
        for one in level:
            args = self.rows[one]["cmdline"]
            if name := cli_in(args):
                return name, one
            if args and Path(args[0]).name.lstrip("-") in IDLE_COMMANDS:
                level += [child for child in self._below.get(one, ()) if child not in level]
        return "", 0

    def spent(self, pid: int) -> dict[tuple[int, float], float | None]:
        """pid と、その下の、使った CPU 秒。読めない物は None。終わった子の分は、Linux では親の children_* に入る。"""
        out = {}
        for one in self.tree(pid):
            row = self.rows[one]
            out[(one, row["create_time"])] = None if (cpu := row["cpu_times"]) is None else cpu.user + cpu.system + cpu.children_user + cpu.children_system
        return out


class _Meter:
    """木ごとに、直近 MOVED_S に使った CPU が SPENT_S 以上か。"""

    def __init__(self) -> None:
        self._last: dict[Any, dict[Any, float]] = {}
        self._sums: dict[Any, collections.deque[tuple[float, float]]] = {}

    def add(self, now: float, key: Any, spent: dict[Any, float | None]) -> bool | None:
        """いまの値を 1 つ足し、動いたかを返す。読めない・見ていた長さが足りない時は None。now は戻らない時計。"""
        if not spent or None in spent.values():
            self._last.pop(key, None), self._sums.pop(key, None)          # 読めるようになったら、見始めからやり直す
            return None
        last, sums = self._last.get(key), self._sums.setdefault(key, collections.deque())
        grown = 0.0 if last is None else sum(max(0.0, cpu - last.get(one, 0.0)) for one, cpu in spent.items())
        self._last[key] = spent          # type: ignore[assignment]
        sums.append((now, (sums[-1][1] if sums else 0.0) + grown))
        while len(sums) > 1 and now - sums[1][0] >= MOVED_S:
            sums.popleft()
        if sums[-1][1] - sums[0][1] >= SPENT_S:
            return True
        return False if now - sums[0][0] >= MOVED_S else None

    def keep(self, keys: set[Any]) -> None:
        """もう無い木を忘れる。"""
        for gone in self._last.keys() - keys:
            del self._last[gone], self._sums[gone]


# ---------------------------------------------------------------- 会話の記録（更新時刻だけ）
def _homes(cli: str) -> list[Path]:
    """CLI の置き場（ふだんの物と、Nexarch のアカウントごとの物）のうち、有る物。"""
    from app.commander import accounts

    variable, folder, _shapes = RECORDS[cli]
    usual = Path((os.environ.get(variable) if variable else "") or Path.home() / folder)
    root = accounts.accounts_root() / cli
    return [path for path in [usual, *(root.iterdir() if root.is_dir() else ())] if path.is_dir()]


def _times(folder: Path, parts: list[str]) -> Iterator[float]:
    """folder の下の、形 parts に合うファイルの更新時刻。無い物は飛ばし、読めない所があれば OSError（pathlib の glob は、読めない所を黙って飛ばす）。"""
    try:
        entries = list(os.scandir(folder))
    except (FileNotFoundError, NotADirectoryError):
        return
    for entry in entries:
        if fnmatchcase(entry.name, parts[0]):
            if len(parts) > 1:
                yield from _times(Path(entry.path), parts[1:])
            else:
                with contextlib.suppress(FileNotFoundError):
                    yield entry.stat().st_mtime


def _recorded(cli: str, cwd: str) -> float | None:
    """会話の記録が最後に動いた時刻。まだ 1 つも無ければ 0、置き場が分からない・読めないなら None。
    どの会話がどのプロセスの物かは、中を読まないと分からない。Claude Code だけは、作業フォルダごとに分かれている。"""
    if cli not in RECORDS:
        return None
    try:
        homes = _homes(cli)
        # 作業フォルダの名前で見つからなければ、名前の決まりが違うか、まだ話していない。全部のフォルダで見る
        for folder in (re.sub(r"[^A-Za-z0-9]", "-", cwd) or "*", "*") if homes else ():
            if newest := max((at for home in homes for shape in RECORDS[cli][2] for at in _times(home, shape.replace("{folder}", folder).split("/"))), default=0.0):
                return newest
        return 0.0 if homes else None
    except OSError:
        return None


# ---------------------------------------------------------------- 画面
def _screen(session: dict[str, Any], cli: str) -> str:
    from app.commander import resume, status
    from app.terminals.manager import manager

    text = manager.capture_text(str(session["id"]), status.CAPTURE_LINES)
    if not text.strip():                   # 読めない時も空が返る
        return WORKING
    seen = status.classify(cli, text)
    if seen["state"] == status.LIMITED and resume.plan({**session, "commander_state": status.LIMITED, "commander_detail": seen["detail"]}, time.time())["action"] in ("wait", "send"):
        return LIMITED
    return WORKING if seen["state"] == status.WORKING else WAITING


# ---------------------------------------------------------------- まとめ
_lock = threading.Lock()
_meter = _Meter()
_kept: tuple[float, Look] | None = None


def _quiet(now: float, table: _Table, root: int, cli: str, pid: int, keys: set[Any]) -> bool:
    """CPU と会話の記録の、どちらにも動きが無いと確かめられたか。"""
    key = (root, table.rows[root]["create_time"]) if root in table.rows else None
    if key is None:
        return False
    keys.add(key)
    if _meter.add(now, key, table.spent(root)) is not False:
        return False
    at = _recorded(cli, host.process_name_and_cwd(pid)[1]) if cli else 0.0
    return at is not None and since(at, time.time()) >= MOVED_S


def _terminal(now: float, table: _Table, session: dict[str, Any], keys: set[Any]) -> tuple[str, str]:
    """(様子, CLI の名前)。待っているだけのシェルは、様子が空。"""
    from app.terminals.manager import IDLE_COMMANDS

    program, root = str(session.get("program") or ""), int(session.get("pid") or 0)
    if program in IDLE_COMMANDS:           # シェルのスクリプトは、表示がシェルの名前のまま
        return ("" if host.shell_idle(root) else WORKING), ""
    cli, pid = table.cli(root)
    cli = CLI_NAMES.get(program, cli)
    if not cli and program not in OPEN_ENDED:
        return WORKING, ""
    if not _quiet(now, table, root, cli, pid, keys):
        return WORKING, cli
    if cli:
        return _screen(session, cli), cli
    return (WORKING if since(session.get("activity_at"), time.time()) < MOVED_S else WAITING), ""


def _outside(now: float, table: _Table, inside: set[int], keys: set[Any]) -> collections.Counter:
    """AONEXIS の端末でも、AONEXIS が自分で始めた物でもない AI の CLI。"""
    clis = {pid: cli for pid, row in table.rows.items() if pid not in inside and (cli := cli_in(row["cmdline"])) and "serve" not in list(row["cmdline"])[1:3]}
    below = {child for pid in clis for child in table.tree(pid)[1:]}
    return collections.Counter(WAITING if _quiet(now, table, pid, cli, pid, keys) else WORKING for pid, cli in clis.items() if pid not in below)


def look() -> Look:
    """いまの様子。端末の一覧を読めなければ例外（呼ぶ側は「分からない」として扱う）。"""
    from app.terminals.manager import manager

    global _kept
    with _lock:
        now = time.monotonic()
        if _kept and now - _kept[0] < REUSE_S:
            return _kept[1]
        sessions, table, keys = [one for one in manager.list_sessions() if one.get("alive", True)], _Table(), set()
        seen = {str(one["id"]): _terminal(now, table, one, keys) for one in sessions}
        inside = {pid for root in [os.getpid(), *(int(one.get("pid") or 0) for one in sessions)] for pid in table.tree(root)}
        found = Look({name: state for name, (state, _cli) in seen.items() if state}, {name: cli for name, (state, cli) in seen.items() if state and cli},
                     _outside(now, table, inside, keys))
        _meter.keep(keys)
        _kept = now, found
        return found


def reset() -> None:
    """見ていた値を忘れる（試験用）。"""
    global _kept, _meter
    with _lock:
        _kept, _meter = None, _Meter()
