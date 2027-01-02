"""端末の CLI が「動いている」か「入力待ち」か（見分けはここ 1 つ。docs/design-remote-dev.md の 3 節）。

使う所: 眠らせない理由（models_mgmt/node_status）・ホームの「作業と分岐」（home/work.py）・AONEXIS の外で開いた CLI（SSH の tmux・画面の前の端末）。

動いている印が無い事は、入力待ちの証拠にしない（静かな見張り・画面なしの CLI の途中で眠る）。**次の全部を確かめられた時だけ「入力待ち」**で、1 つでも外れる・読めない・見始めたばかりなら「動いている」:
- 形: 対話の形で起こした AI の CLI（_form）。1 回きりの形（-p・exec・run など）・名前が引数に出るだけの命令・画面につながっていない物は、終わるまで動いている。
- 道具: CLI の下に、後から始まった子（シェル・命令）が残っていない（_Table.tools）。CLI と同時に起きた道具のサーバーは除く。同じシェルの裏の仕事も無い。
- 画面（AONEXIS の端末の中だけ。外の CLI の画面は読めない）: 入力欄か選ぶ窓が出ていて、作業中の行も知らない形の行も無い（commander/status.asking）。
- CPU: その下のプロセスまで合わせて、直近 MOVED_S に SPENT_S 秒以上使っていない。CLI 自身も数える（答えを待つ間も、画面を描き、流れを読む）。
- 会話の記録: CLI が会話を書くファイルの更新時刻が、直近 MOVED_S に変わっていない。中身は読まない（開かない）。
上限で止まり、時刻が来たら続ける CLI は LIMITED。続けるのはこの機械なので、眠らせない。
AI の CLI ではない命令も、終わるまで動いている（ssh も。線の先で何が動いているか分からない）。開いたままにするエディターなどだけは、CPU と画面が動かなければ入力待ち。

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
START_S = 10.0             # CLI のこの後までに起きた子は、CLI と同時に起きた道具のサーバーとみなす
CLI_NAMES = {"claude": "claude", "claude.exe": "claude", "codex": "codex", "codex.js": "codex",
             "gemini": "gemini", "opencode": "opencode", "opencode.exe": "opencode", "opencode2": "opencode"}
AI_CLIS = frozenset(CLI_NAMES.values())
OPEN_ENDED = {"vi", "vim", "nvim", "nano", "emacs", "less", "man", "top", "htop", "btop"}
# CLI の起こし方。言い切れない物は ONCE
TALK, ONCE, SERVER = "talk", "once", "server"
RUNNERS = re.compile(r"(?:node|bun|deno|python)[\d.]*")                         # CLI の名前が 2 つ目に出る物
SERVER_WORDS = {"app-server", "mcp-server", "exec-server", "serve", "--chrome-native-host", "--claude-in-chrome-mcp"}       # エディター・ブラウザー・ほかの CLI とつなぐ常駐
ONCE_WORDS = {"exec", "e", "run", "review", "--print", "--output-format", "--input-format", "--sdk-url", "--args-from-env"}
TALK_WORDS = {"resume", "fork"}                                                  # 頭に来ても対話のままの副命令。ほかの副命令（update など）は、終わるまで
# 会話を書く場所: CLI → (置き場を変える環境変数, ふだんの置き場, 記録の形)。ここに無い CLI は、記録を読めない物として扱う
RECORDS = {"claude": ("CLAUDE_CONFIG_DIR", ".claude", ("projects/{folder}/*.jsonl", "projects/{folder}/*/subagents/*.jsonl")),
           "codex": ("CODEX_HOME", ".codex", ("sessions/*/*/*/rollout-*.jsonl",)),
           "opencode": ("XDG_DATA_HOME", ".local/share", ("opencode/opencode.db", "opencode/opencode.db-wal"))}


class Look(NamedTuple):
    terminals: dict[str, str]          # 開いている端末の id → 様子。待っているだけのシェルは入れない
    clis: dict[str, str]               # そのうち AI の CLI の端末の id → CLI の名前
    outside: collections.Counter       # AONEXIS の外で開いた AI の CLI の、様子 → 件数


def _form(args: Iterable[str] | None) -> tuple[str, str]:
    """起動の引数から、(AI の CLI の名前, 起こし方)。CLI でなければ空。"""
    first, *rest = list(args or ()) or [""]
    if RUNNERS.fullmatch(Path(first).name):
        at = next((at for at, one in enumerate(rest) if not one.startswith("-")), None)
        first, rest = ("", []) if at is None else (rest[at], rest[at + 1:])
    cli = CLI_NAMES.get(Path(first).name, "")
    words = {one.split("=")[0] for one in rest}
    if not cli or words & SERVER_WORDS:
        return cli, SERVER if cli else ""
    printing = cli in ("claude", "gemini") and any(re.fullmatch(r"-[A-Za-z]*p[A-Za-z]*", one) for one in rest)       # -p は、Codex では設定の名前
    command = rest and re.fullmatch(r"[a-z][a-z-]*", rest[0]) and rest[0] not in TALK_WORDS
    # 空の引数は、CLI が自分の名前を書き換えた跡（元の引数が分からない）
    return cli, ONCE if printing or command or "" in rest or words & ONCE_WORDS else TALK


def _is_shell(args: list[str] | None) -> bool:
    from app.terminals.manager import IDLE_COMMANDS

    return bool(args) and Path(args[0]).name.lstrip("-") in IDLE_COMMANDS


def _env(pid: int) -> dict[str, str] | None:
    """プロセスの環境変数（記録の置き場を知るため）。読めなければ None。"""
    import psutil

    try:
        return psutil.Process(pid).environ()
    except (psutil.Error, OSError, SystemError):
        return None


def _has_tty(pid: int) -> bool:
    """画面（端末）につながっているか。エディターやアプリが起こした CLI には無い。"""
    import psutil

    try:
        return bool(psutil.Process(pid).terminal())
    except (psutil.Error, OSError, SystemError):
        return False


# ---------------------------------------------------------------- CPU
class _Table:
    """いま動いているプロセスの親子。"""

    def __init__(self) -> None:
        # 終わって、親の片付けを待つだけの物（ゾンビ）は、もう何もしない。macOS では CPU も読めないので、いない物とする
        self.rows = {proc.info["pid"]: proc.info for proc in processes("pid", "ppid", "create_time", "cmdline", "cpu_times", "status") if proc.info["status"] != "zombie"}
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
        level = [pid] if pid in self.rows else []
        for one in level:
            args = self.rows[one]["cmdline"]
            if name := _form(args)[0]:
                return name, one
            if _is_shell(args):
                level += [child for child in self._below.get(one, ()) if child not in level]
        return "", 0

    def _after(self, pid: int, start: float) -> bool:
        return self.rows[pid]["create_time"] - start > START_S

    def tools(self, pid: int) -> bool:
        """CLI pid の下に、道具らしい子がいるか。道具でないと言い切れるのは、CLI 自身の包み（node と本体）・CLI と同時に起きたシェルでない物・同じ CLI のサーバーと、
        それらが起きてすぐ始めた物だけ（CLI は道具のサーバーを、開いている間ずっと持つ）。頼みを付けて起こした CLI は、すぐ道具を始め得るので、同時でも除かない。"""
        cli, body = _form(self.rows[pid]["cmdline"])[0], [pid]
        for one in body:
            args, start = self.rows[one]["cmdline"], self.rows[one]["create_time"]
            at_once = not any(not word.startswith("-") and (" " in word or not word.isascii()) for word in args[1:])
            for child in self._below.get(one, ()):
                name, form = _form(said := self.rows[child]["cmdline"])
                if name == cli and form == TALK:
                    body.append(child)
                elif form != SERVER and (form or not at_once or _is_shell(said) or self._after(child, start)):
                    return True
                elif any(self._after(below, self.rows[child]["create_time"]) for below in self.tree(child)[1:]):
                    return True
        return False

    def beside(self, root: int, pid: int) -> bool:
        """端末 root から CLI pid までの間に、ほかの仕事（シェルの裏の命令）がいるか。"""
        while pid != root:
            above = self.rows[pid]["ppid"]
            if self._below[above] != [pid]:
                return True
            pid = above
        return False

    def spent(self, pid: int) -> dict[tuple[int, float], float | None]:
        """pid と、その下の、使った CPU 秒。読めない物は None。終わった子の分は、Linux では親の children_* に入る。"""
        out = {}
        for one in self.tree(pid):
            row = self.rows[one]
            out[(one, row["create_time"])] = None if (cpu := row["cpu_times"]) is None else cpu.user + cpu.system + cpu.children_user + cpu.children_system
        return out


class _Meter:
    """木ごとに、直近 MOVED_S に動いたか。CPU を SPENT_S 以上使う・会話の記録の時刻が変わる・道具が動いているのどれか。"""

    def __init__(self) -> None:
        self._last: dict[Any, tuple[dict[Any, float], float]] = {}
        self._sums: dict[Any, collections.deque[tuple[float, float]]] = {}

    def add(self, now: float, key: Any, spent: dict[Any, float | None], record: float | None = 0.0, tools: bool = False) -> bool | None:
        """いまの値を 1 つ足し、動いたかを返す。読めない・見ていた長さが足りない時は None。now は戻らない時計。記録は時計と比べない（戻ると見落とす）。"""
        if not spent or None in spent.values() or record is None:
            self._last.pop(key, None), self._sums.pop(key, None)          # 読めるようになったら、見始めからやり直す
            return None
        last, sums = self._last.get(key), self._sums.setdefault(key, collections.deque())
        grown = 0.0 if last is None else sum(max(0.0, cpu - last[0].get(one, 0.0)) for one, cpu in spent.items())
        if tools or last is not None and record != last[1]:
            grown += SPENT_S
        self._last[key] = spent, record          # type: ignore[assignment]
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


class _Records:
    """会話の記録が最後に動いた時刻。同じ置き場の答えは、1 回の look の中で使い回す。"""

    def __init__(self) -> None:
        self._known: dict[Any, float | None] = {}

    def at(self, cli: str, pid: int) -> float | None:
        """CLI pid の記録の時刻。置き場が分からない・読めない・まだ 1 つも無いなら None。置き場は、その CLI が受け取った環境変数で決まる。
        どの会話がどのプロセスの物かは、中を読まないと分からない。Claude Code だけは、作業フォルダごとに分かれている。"""
        if cli not in RECORDS or not (env := _env(pid)):
            return None
        variable, usual, _shapes = RECORDS[cli]
        home = env.get(variable) or (env.get("HOME") and os.path.join(env["HOME"], usual))
        key = cli, home, host.process_name_and_cwd(pid)[1] if cli == "claude" else ""
        if home and key not in self._known:
            self._known[key] = self._newest(*key)
        return self._known.get(key)

    @staticmethod
    def _newest(cli: str, home: str, cwd: str) -> float | None:
        # 作業フォルダの名前で見つからなければ、名前の決まりが違うか、まだ話していない。全部のフォルダで見る
        for folder in (re.sub(r"[^A-Za-z0-9]", "-", cwd) or "*", "*"):
            try:
                if newest := max((at for shape in RECORDS[cli][2] for at in _times(Path(home), shape.replace("{folder}", folder).split("/"))), default=0.0):
                    return newest
            except OSError:
                return None
        return None


# ---------------------------------------------------------------- 画面
def _screen(session: dict[str, Any], cli: str) -> str:
    from app.commander import resume, status
    from app.terminals.manager import manager

    text = manager.capture_text(str(session["id"]), status.CAPTURE_LINES)
    seen = status.classify(cli, text)
    if seen["state"] == status.LIMITED and resume.plan({**session, "commander_state": status.LIMITED, "commander_detail": seen["detail"]}, time.time())["action"] in ("wait", "send"):
        return LIMITED
    return WAITING if status.asking(cli, text) else WORKING          # 読めない時は、空の画面が返る（待っているとは言えない）


# ---------------------------------------------------------------- まとめ
_lock = threading.Lock()
_meter = _Meter()
_kept: tuple[float, Look] | None = None


class _Seen:
    """1 回の look で見る物。"""

    def __init__(self) -> None:
        self.now, self.table, self.records, self.keys = time.monotonic(), _Table(), _Records(), set()

    def quiet(self, root: int, cli: str = "", pid: int = 0) -> bool:
        """root の下の CPU と、（CLI なら）会話の記録・道具の、どれにも動きが無いと確かめられたか。"""
        rows = self.table.rows
        if root not in rows or cli and pid not in rows:
            return False
        key = root, rows[root]["create_time"], pid
        self.keys.add(key)
        signs = (self.records.at(cli, pid), self.table.tools(pid) or root != pid and self.table.beside(root, pid)) if cli else ()
        return _meter.add(self.now, key, self.table.spent(root), *signs) is False


def _terminal(seen: _Seen, session: dict[str, Any]) -> tuple[str, str]:
    """(様子, CLI の名前)。待っているだけのシェルは、様子が空。"""
    from app.terminals.manager import IDLE_COMMANDS

    program, root = str(session.get("program") or ""), int(session.get("pid") or 0)
    if program in IDLE_COMMANDS:           # シェルのスクリプトは、表示がシェルの名前のまま
        return ("" if host.shell_idle(root) else WORKING), ""
    cli, pid = seen.table.cli(root)
    if cli:
        talks = _form(seen.table.rows[pid]["cmdline"])[1] == TALK
        return (_screen(session, cli) if talks and seen.quiet(root, cli, pid) else WORKING), cli
    if program not in OPEN_ENDED or not seen.quiet(root):
        return WORKING, CLI_NAMES.get(program, "")
    return (WORKING if since(session.get("activity_at"), time.time()) < MOVED_S else WAITING), ""


def _outside(seen: _Seen, inside: set[int]) -> collections.Counter:
    """AONEXIS の端末でも、AONEXIS が自分で始めた物でもない AI の CLI。つなぐための常駐（SERVER）は、働いている時だけ数える。"""
    table, found = seen.table, collections.Counter()
    clis = {pid: said for pid, row in table.rows.items() if pid not in inside and (said := _form(row["cmdline"]))[0] and "serve" not in list(row["cmdline"])[1:3]}
    below = {child for pid in clis for child in table.tree(pid)[1:]}
    for pid, (cli, form) in clis.items():
        if pid not in below:
            quiet = form != ONCE and seen.quiet(pid, cli, pid)
            if form != SERVER or not quiet:
                found[WAITING if quiet and _has_tty(pid) else WORKING] += 1
    return found


def look(*, again: bool = False) -> Look:
    """いまの様子。端末の一覧を読めなければ例外（呼ぶ側は「分からない」として扱う）。again は、少し前の答えを使い回さない（止める直前）。"""
    from app.terminals.manager import manager

    global _kept
    with _lock:
        if not again and _kept and time.monotonic() - _kept[0] < REUSE_S:
            return _kept[1]
        sessions, seen = [one for one in manager.list_sessions() if one.get("alive", True)], _Seen()
        states = {str(one["id"]): _terminal(seen, one) for one in sessions}
        inside = {pid for root in [os.getpid(), *(int(one.get("pid") or 0) for one in sessions)] for pid in seen.table.tree(root)}
        found = Look({name: state for name, (state, _cli) in states.items() if state}, {name: cli for name, (state, cli) in states.items() if state and cli},
                     _outside(seen, inside))
        _meter.keep(seen.keys)
        _kept = seen.now, found
        return found


def reset() -> None:
    """見ていた値を忘れる（試験用）。"""
    global _kept, _meter
    with _lock:
        _kept, _meter = None, _Meter()
