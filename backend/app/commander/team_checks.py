"""Nexarch の AI チームの確認のコマンド（T2b・コードが実行して合否を決める。LLM なし）。

報告が取り込まれたとき（自動・「報告を取り込む」・手入力のどれでも）、タスクに checks があれば、
担当のコンソールの作業フォルダで 1 つずつ実行して合否を決める。

- 実行は専用のスレッド（見張りの tick・API の中では待たない）。`shell=True` は使わない
  （shlex.split した引数列。パイプや && は使えない）。環境変数は PATH・HOME・LANG だけ。
- 作業フォルダは Terminal の実体のパス（manager.session_cwd）を commander.workdir.resolve_dir で検証してから使う。
  分からない・検証に通らなければ実行せず `error`（「実行できませんでした」）。
- 結果は task["checks_result"] = {status: running|passed|failed|error, ran_at, results: [{cmd, exit_code, seconds, tail, machine}]}。
  落ちたコマンドで止める（残りは実行しない）。machine は動いた機械の名前。
- 動かす機械は「仕事の配り方」の「試験・確認」に従う（_run_away。docs/distributed-work.md）。ほかの機械では箱の中・作業場所の写しで動く。
- 落ちたら（failed）担当へ自動でもう一度送る（リセットしない＝前の文脈を使う）。2 回まで。
  それでも落ちれば status を blocked にして通知（種類 blocked）。T3 で別のモデルへの付け替えを足す前提。
- 失敗は「コードの不合格」と「確認のコマンドの誤り」に分ける（classify_failure）。誤り（pytest の終了コード 4・5・127 など）は
  担い手へ再挑戦させず blocked（blocked_reason=check_command_error）でリーダーへ渡す。同じ指紋（fingerprint）の失敗が続くときも
  残りの再挑戦を使わずリーダーへ回す（blocked_reason=same_failure）。本当の不合格で再挑戦が尽きたら、一度だけ hard の役割の担い手へ格上げする。
  根拠: 2026-11-29 本番のチーム t28316bd5 の仕事 #2（`backend/tests/...` の誤りで 4 巡・実行 24 回・約 17 分を空費した）。
- 監査ログ commander.team.checks にはコマンドの文字列と終了コードだけを入れる（出力は入れない）。
根拠: 利用者の方針（2026-11-27）「勝手に完成している状態を目指して欲しい。ユーザーの負担はない形」と
docs/PLAN-nexarch-team.md（検証できる完了報告・落ちたら自動で直させる）。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

from app.commander import team_watch, teams, workdir
from app.terminals.manager import manager

logger = logging.getLogger(__name__)

CHECK_TIMEOUT = 600
TAIL_MAX = 2000
_running: set[tuple[str, int]] = set()
_pending_rerun: dict[tuple[str, int], bool] = {}   # ヘッドレスの再挑戦（確認の実行が終わってから始める）
_pending_escalate: dict[tuple[str, int], bool] = {}   # より強い担い手への格上げ（確認の実行が終わってから送る）
_running_lock = threading.Lock()


def _spawn(func, *args) -> None:
    threading.Thread(target=func, args=args, name="nexarch-checks", daemon=True).start()


def schedule(team_id: str, task_id: int) -> None:
    """確認の実行をスレッドで始める。同じタスクがもう走っていれば何もしない。"""
    key = (team_id, task_id)
    with _running_lock:
        if key in _running:
            return
        _running.add(key)
    _spawn(_run_guarded, team_id, task_id)


def _run_guarded(team_id: str, task_id: int) -> None:
    try:
        run_checks(team_id, task_id)
    except Exception:  # noqa: BLE001 - スレッドの失敗で落とさない。印は error にする
        logger.exception("Nexarch の確認の実行に失敗しました")
        _finish(team_id, task_id, {"status": "error", "ran_at": teams._now(), "results": [],
                                   "message": "実行できませんでした（内部エラー）"})
    finally:
        with _running_lock:
            _running.discard((team_id, task_id))
    if _pending_escalate.pop((team_id, task_id), False):
        _dispatch_escalated(team_id, task_id)
    if _pending_rerun.pop((team_id, task_id), False):
        from app.commander import team_runner
        try:
            team_runner.start_run(team_id, task_id, "Nexarch", retry=True)
        except teams.TeamError as exc:
            logger.info("ヘッドレスの再挑戦をすぐには始められませんでした（待ちに戻します）: %s", exc)


def _dispatch_escalated(team_id: str, task_id: int) -> None:
    try:
        teams.dispatch_task(team_id, task_id, "Nexarch")
    except teams.TeamError as exc:
        logger.info("格上げ先へすぐには送れませんでした（待ちに戻します）: %s", exc)


def _env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    for key in ("HOME", "LANG"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def _tail(text: str, limit: int = TAIL_MAX) -> str:
    return text[-limit:]


# 出力は一時ファイルへ（メモリに全部を持たない。大量に出すコマンドで backend が膨らまない）。
# ファイルも上限を超えたら切る（ディスクを食い尽くさない）。読むのは最後の TAIL_MAX 字だけ。
OUTPUT_FILE_MAX = 50 * 1024 * 1024


def _read_tail(handle, limit: int = TAIL_MAX) -> str:
    handle.flush()
    size = handle.seek(0, 2)
    handle.seek(max(0, size - limit * 4))
    return handle.read().decode("utf-8", errors="replace")[-limit:]


def _run_one(cmd: str, cwd: Path) -> dict:
    """確認のコマンドを 1 つ走らせる。出力は一時ファイルへ、上限（OUTPUT_FILE_MAX）を超えたら止める。

    子に RLIMIT_FSIZE は掛けない（子が書くすべてのファイルに効き、試験の DB・ビルドの成果物・CLI の記録で
    SIGXFSZ になる。2026-11-28 にチームの実行で Codex が落ちたのと同じ。team_runner.output_too_large）。"""
    import tempfile

    from app.commander.team_runner import kill_group, output_too_large

    started = time.monotonic()
    with tempfile.NamedTemporaryFile() as out_file:
        path = Path(out_file.name)
        try:
            argv = shlex.split(cmd)
            if not argv:
                raise ValueError("空のコマンドです")
            proc = subprocess.Popen(  # noqa: S603 - shell=False・引数列・作業フォルダは検証済み
                argv, cwd=str(cwd), stdout=out_file, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, env=_env(), start_new_session=True,
            )
            note = ""
            while proc.poll() is None:
                if time.monotonic() - started > CHECK_TIMEOUT:
                    note = f"（{CHECK_TIMEOUT} 秒でタイムアウト）\n"
                elif output_too_large(path):
                    note = f"（出力が {OUTPUT_FILE_MAX // (1024 * 1024)}MB を超えたので止めました）\n"
                if note:
                    kill_group(proc, 0)
                    break
                time.sleep(0.2)
            proc.wait()
            code = -1 if note else proc.returncode
            out = _read_tail(out_file) + ("\n" + note.strip() if note else "")   # 理由は末尾に（tail で切れない）
        except (OSError, ValueError) as exc:
            code, out = 127, f"実行できませんでした: {exc}"
    return {"cmd": cmd, "exit_code": code, "seconds": round(time.monotonic() - started, 2), "tail": _tail(out)}


def _workdir_for(sid: str) -> Path | None:
    try:
        raw = manager.session_cwd(sid)
    except (KeyError, OSError, RuntimeError, ValueError, AttributeError):
        return None
    if not raw:
        return None
    try:
        return workdir.resolve_dir(raw)
    except (OSError, ValueError):  # PermissionError・FileNotFoundError・NotADirectoryError を含む
        return None


def _is_lean(entry: object) -> bool:
    return isinstance(entry, dict) and entry.get("kind") == "lean"


def _run_lean(entry: dict, base: Path) -> dict:
    """Lean の形式検証の確認（検証の段）。合否は Lean の終了コードと公理・禁止の語の検査だけ（LLM なし）。
    終了コード 127（Lean 未導入・パスの誤り）は classify_failure が「確認の誤り」にしてリーダーへ渡す。"""
    from app.commander import lean_check

    return lean_check.run_entry(entry, base)


def _resolve_check(entry: object, base: Path) -> tuple[str, Path | None]:
    """1 つの確認のコマンドと実行場所。{command, cwd} の cwd は実行場所（base）の中の相対パスとして
    realpath で検証する（brief E・リンクで外へ出られない・外なら None）。"""
    if isinstance(entry, dict):
        command = teams.normalize_check_command(str(entry.get("command") or ""))
        raw = str(entry.get("cwd") or "")
        if not raw:
            return command, base
        try:
            target = (base / raw).resolve(strict=True)
        except OSError:
            return command, None
        if not target.is_relative_to(base) or not target.is_dir():
            return command, None
        return command, target
    return teams.normalize_check_command(str(entry)), base


def run_checks(team_id: str, task_id: int) -> dict:
    """checks を順に実行して結果を書く（同期。テストは直接呼ぶ）。結果の dict を返す。"""
    with teams._lock:
        task = teams._find_task(teams._find_team(teams._load(), team_id), task_id)
        team = teams._find_team(teams._load(), team_id)
        commands = list(task.get("checks") or [])
        sid = task.get("assignee") or ""
        member = teams.find_member(team, sid) if sid else None
        headless = member is not None and teams.is_headless(member)
        team_dir = str(task.get("cwd") or team.get("workdir") or "")  # worktree の仕事はその worktree で確かめる（T3c）
    if not commands:
        return {}
    if headless:  # ヘッドレスの担当はチームの作業場所で確かめる
        try:
            cwd = workdir.resolve_dir(team_dir) if team_dir else None
        except (OSError, ValueError):
            cwd = None
    else:
        cwd = _workdir_for(sid) if sid else None
    if cwd is None:
        result = {"status": "error", "ran_at": teams._now(), "results": [],
                  "message": "実行できませんでした（作業フォルダが分からない・許可の外）"}
    else:
        result = _run_all(cwd, commands, local_only=bool(team.get("local_only")))
    _finish(team_id, task_id, result)
    return result


def run_commands(cwd: str, commands: list, *, local_only: bool = False) -> dict:
    """任意のコマンド列を cwd（検証する）で順に実行して結果を返す（同期。leader の run_checks が使う）。
    落ちたら残りは実行しない。{command, cwd} の形も受け付ける（cwd は cwd の中の相対パス・realpath 検証）。"""
    try:
        path = workdir.resolve_dir(cwd)
    except (OSError, ValueError):
        return {"status": "error", "ran_at": teams._now(), "results": [], "message": "実行できませんでした（作業フォルダが分からない・許可の外）"}
    return _run_all(path, commands, local_only=local_only)


# 相手の機械・箱に無い物が理由らしい失敗。コードの不合格とは言い切れない
_FOREIGN_RE = re.compile(r"ModuleNotFoundError|Cannot find (module|package)|No such file or directory|Read-only file system|Operation not permitted"
                         r"|name resolution|getaddrinfo|ENOTFOUND|EAI_AGAIN|Network is unreachable|Could not resolve host", re.I)


def _run_away(base: Path, commands: list, *, local_only: bool) -> dict | None:
    """配り方（仕事の配り方 › 試験・確認）がほかの機械を選んだら、そこで動かした結果。None なら、この機械で今までどおり動かす。

    この機械でも動かしてよい配り方で、落ちた理由が相手の機械に無い物らしければ、合否にせずこの機械で確かめ直す（直せない誤りで担い手を再挑戦させない）。"""
    if any(_is_lean(entry) for entry in commands):
        return None
    from app.work import uses

    found = [_resolve_check(entry, base) for entry in commands]
    if any(where is None for _command, where in found):
        return None
    away = uses.check(base, [(command, os.path.relpath(where, base)) for command, where in found], local_only=local_only, timeout=CHECK_TIMEOUT)
    if away is None:
        return None
    failed = next((row for row in away.rows if row["exit_code"] != 0), None)
    if away.here_too and (away.message or failed and (classify_failure(failed) == "command" or _FOREIGN_RE.search(failed["tail"]))):
        return None
    rows = [{**row, "tail": _tail(row["tail"])} for row in away.rows]
    if away.message:
        return {"status": "error", "ran_at": teams._now(), "results": rows, "message": f"実行できませんでした（{away.message}）"}
    return _verdict(rows, commands)


def _verdict(rows: list[dict], commands: list) -> dict:
    ok = len(rows) == len(commands) and all(r["exit_code"] == 0 for r in rows)
    return {"status": "passed" if ok else "failed", "ran_at": teams._now(), "results": rows}


def _run_all(base: Path, commands: list, *, local_only: bool) -> dict:
    """確認を順に動かす。落ちたら残りは実行しない（直してからまとめてやり直す）。"""
    if (away := _run_away(base, commands, local_only=local_only)) is not None:
        return away
    from app.models_mgmt.nodes import self_name

    rows: list[dict] = []
    for entry in commands:
        inside = str(entry.get("cwd") or "") if isinstance(entry, dict) else ""
        if _is_lean(entry):
            row = _run_lean(entry, base)
        else:
            command, where = _resolve_check(entry, base)
            row = _run_one(command, where) if where is not None else {
                "cmd": command, "exit_code": 127, "seconds": 0.0, "tail": f"実行できませんでした（cwd が作業フォルダの外か、ありません: {inside[:120]}）"}
            if inside:
                row["cwd"] = inside
        rows.append({**row, "machine": self_name()})
        if row["exit_code"] != 0:
            break
    return _verdict(rows, commands)


def _audit(team_id: str, task_id: int, result: dict) -> None:
    try:
        from app.audit import service as audit
        from app.database import SessionLocal

        with SessionLocal() as db:
            audit.record(db, "commander.team.checks", username="nexarch", resource_type="commander_team",
                         resource_id=team_id, metadata={
                             "task": task_id, "status": result["status"],
                             "results": [{"cmd": r["cmd"], "exit_code": r["exit_code"]} for r in result.get("results", [])],
                         })
    except Exception:  # noqa: BLE001 - 監査の失敗で確認の結果を失わない
        logger.exception("確認の監査ログを書けませんでした")


BLOCK_COMMAND_ERROR = "check_command_error"
BLOCK_SAME_FAILURE = "same_failure"
KIND_COMMAND_ERROR = "command_error"
COMMAND_ERROR_TEXT = "確認のコマンドの誤り（コードの不合格ではない）"
_TESTRUNNER_RE = re.compile(r"(^|[\s/])(pytest|py\.test|deck\.sh)(\s|$)|-m\s+pytest")
_MISSING_EXEC_RE = re.compile(r"^(?P<exe>[^\s:]+): .*No such file or directory\s*$", re.M)


def classify_failure(row: dict) -> str:
    """落ちた確認 1 行を「code」（コードの不合格）か「command」（確認のコマンドの誤り）に分ける。

    command: 終了コード 126・127（実行できない・コマンドが無い）／pytest 系の 4（使い方の誤り・file or directory not found）・
    5（試験が 1 つも集まらない）／出力に「file or directory not found」「command not found」や、コマンド自身の
    「<実行ファイル>: ... No such file or directory」があるとき。試験の中身が出す No such file（コードの不具合）は command にしない。"""
    code = row.get("exit_code")
    tail = str(row.get("tail") or "")
    cmd = str(row.get("cmd") or "")
    if code in (126, 127):
        return "command"
    if code in (4, 5) and _TESTRUNNER_RE.search(cmd):
        return "command"
    try:
        exe = os.path.basename(shlex.split(cmd)[0])
    except (ValueError, IndexError):
        exe = ""
    if _TESTRUNNER_RE.search(cmd) and re.search(r"ERROR: file or directory not found", tail, re.I):
        return "command"
    if re.search(r"command not found", tail) and code not in (0, None):
        return "command"
    for m in _MISSING_EXEC_RE.finditer(tail):
        if re.match(r"[^\s:]+: line \d+:", m.group(0)):
            continue  # スクリプトの中の行（コード・スクリプトの不具合）。コマンド自身が実行できない形ではない
        if exe and os.path.basename(m.group("exe")) in (exe, "env", "bash", "sh"):
            return "command"
    return "code"


def fingerprint(row: dict) -> str:
    """失敗の指紋。同じコマンドで出力の要点が同じなら同じ値（数字・時間・アドレスの違いは無視する）。"""
    tail = re.sub(r"0x[0-9a-fA-F]+", "0x", str(row.get("tail") or "")[-600:])
    tail = re.sub(r"\d+", "#", tail)
    tail = " ".join(tail.split())
    raw = f"{row.get('cmd') or ''}\n{row.get('exit_code')}\n{tail}"
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:16]  # noqa: S324 - 同一性の印で、安全には使わない


def _retry_text(task: dict, attempt: int, result: dict) -> str:
    failed = next((r for r in result["results"] if r["exit_code"] != 0), None)
    detail = f"$ {failed['cmd']}（終了コード {failed['exit_code']}）\n{_tail(failed['tail'], teams.RETRY_TAIL)}" if failed else ""
    return (
        f"【Nexarch タスク #{task['id']} 再挑戦 {attempt}/{teams.MAX_RETRIES}】確認のコマンドが失敗しました。"
        f"直して、同じ 5 行で報告してください。\n{detail}"
    )


def _block(team: dict, task: dict, reason: str, why: str, fp: str, notice: str | None = None) -> dict | None:
    """確認の失敗で blocked にして、リーダーへ渡す（理由つき）。通知の出来事（要るなら）を返す。"""
    task["status"] = "blocked"
    if reason:
        task["blocked_reason"] = reason
    else:
        task.pop("blocked_reason", None)
    task["blocked_fps"] = (list(task.get("blocked_fps") or []) + [fp])[-6:]
    teams._event(task, f"状態 review → blocked（{why}）", "Nexarch")
    if team.get("notify", True) is False:
        return None
    notified = task.setdefault("notified", {})
    if notified.get(team_watch.KIND_BLOCKED):
        return None
    notified[team_watch.KIND_BLOCKED] = True
    return {"title": "Nexarch", "team": team["id"], "message": team_watch.message_for(task, team_watch.KIND_BLOCKED, why if notice is None else notice)}


def _stronger_member(team: dict, task: dict) -> dict | None:
    """本当の不合格が続いたときの引き継ぎ先: hard の役割の担い手のうち、今の担い手より強い（役割の候補の順で前の）もの。

    順の取り方は既存の仕組みそのまま（役割 hard の chain＝primary → secondary。新しい設定は足さない）。
    今の担い手が hard の chain に載っていれば、それより前の候補だけ（同じか後ろは「より強い」ではない）。載っていなければ最初の使える候補。
    閉じたチーム（local_only）はローカル LLM の候補だけ（ローカルの中で格上げ）。回復待ちの候補は使わない。"""
    from app.commander import team_roles

    hard = team_roles.tier_role(team, "hard")
    if hard is None or hard["id"] == task.get("role"):
        return None
    current = teams.find_member(team, str(task.get("assignee") or ""))
    current_ep = team_roles.member_endpoint(current) if current else None
    chain = team_roles.chain(hard)
    limit = len(chain)
    if current_ep is not None:
        keys = [team_roles.endpoint_key(e) for e in chain]
        if team_roles.endpoint_key(current_ep) in keys:
            limit = keys.index(team_roles.endpoint_key(current_ep))
    now = time.time()
    for index, ep in enumerate(chain[:limit]):
        if team.get("local_only") and teams.endpoint_local_problem(ep):
            continue
        if team_roles.cooling_until(team, ep, now) is not None:
            continue
        member = team_roles.ensure_member(team, hard, ep)
        if member is None:
            continue
        hard["last_index"] = index
        return member
    return None


def _finish(team_id: str, task_id: int, result: dict) -> None:
    """結果を書く。failed は種類で分ける（classify_failure）。

    - 確認のコマンドの誤り: 担い手へ再挑戦させず blocked（check_command_error）でリーダーへ。
    - 前回と同じ指紋の失敗: 残りの再挑戦を使わず blocked（same_failure）でリーダーへ。
    - 本当の不合格: 自動で再送（2 回まで）。尽きたら一度だけ、より強い担い手へ格上げ。それでも尽きたら blocked＋通知。"""
    blocked_event: dict | None = None
    escalate = False
    with teams._lock:
        all_teams = teams._load()
        try:
            team = teams._find_team(all_teams, team_id)
            task = teams._find_task(team, task_id)
        except teams.TeamError:
            return  # 確認の間に消された
        if task.get("status") != "review":
            return  # 差し戻し・合格などで状況が変わった。古い結果は捨てる
        failed_row = next((r for r in result.get("results", []) if r.get("exit_code") != 0), None)
        fp = fingerprint(failed_row) if result["status"] == "failed" and failed_row else ""
        command_error = bool(fp) and classify_failure(failed_row) == "command"
        if result["status"] == "failed":
            result["kind"] = KIND_COMMAND_ERROR if command_error else "code"
            result["fingerprint"] = fp
        task["checks_result"] = result
        member = teams.find_member(team, str(task.get("assignee") or ""))
        headless = member is not None and teams.is_headless(member)
        rerun: tuple[str] | None = None
        label = {"passed": "合格", "failed": "不合格", "error": "実行できず"}[result["status"]]
        teams._event(task, f"確認: {label}" + (f"（{COMMAND_ERROR_TEXT}）" if command_error else ""), "Nexarch")
        if result["status"] == "passed":
            task.pop("last_check_fp", None)
        if result["status"] == "failed":
            attempts = int(task.get("attempts") or 0)
            same = bool(fp) and fp == task.get("last_check_fp")
            task["last_check_fp"] = fp
            if command_error:
                blocked_event = _block(team, task, BLOCK_COMMAND_ERROR, COMMAND_ERROR_TEXT, fp)
            elif same:
                blocked_event = _block(team, task, BLOCK_SAME_FAILURE, "同じ失敗が続いています（再挑戦しても変わらない）", fp)
            elif attempts < teams.MAX_RETRIES:
                text = _retry_text(task, attempts + 1, result)
                try:
                    if headless:  # 排他の外で実行を始める（下）。新しい会話なので前回の報告を添える
                        previous = (task.get("report") or {}).get("summary") if isinstance(task.get("report"), dict) else ""
                        if previous:
                            text = f"前回の報告: {previous}\n{text}"
                    else:
                        manager.inject_input(task.get("assignee") or "", text, submit=True)
                except (KeyError, OSError, RuntimeError, ValueError) as exc:
                    teams._event(task, f"自動で直させる送信ができませんでした: {exc}", "Nexarch")
                else:
                    task["attempts"] = attempts + 1
                    task["status"] = "todo" if headless else "doing"
                    if headless:
                        task["resume_note"] = text
                        rerun = (text,)
                    for key in ("stalled_at", "limited_at", "closed_noted", "notified"):
                        task.pop(key, None)
                    teams._event(task, f"自動で再挑戦 {attempts + 1}/{teams.MAX_RETRIES}", "Nexarch")
            else:
                stronger = None if task.get("escalated") else _stronger_member(team, task)
                if stronger is not None:
                    old = teams.find_member(team, str(task.get("assignee") or ""))
                    from app.commander import team_dispatch, team_roles

                    prev_label = team_dispatch.member_label(old) if old else "前の担当"
                    new_label = team_dispatch.member_label(stronger)
                    task["assignee"] = teams.member_key(stronger)
                    task["role"] = (team_roles.tier_role(team, "hard") or {}).get("id") or task.get("role")
                    task["escalated"] = True
                    task["attempts"] = 0
                    task["status"] = "todo"
                    task["resume_note"] = (f"前の担当（{prev_label}）は、確認のコマンドが通らないまま再挑戦が尽きました。"
                                           f"より強い担当として引き継ぎます。\n"
                                           + (f"$ {failed_row['cmd']}（終了コード {failed_row['exit_code']}）\n{_tail(failed_row['tail'], teams.RETRY_TAIL)}"
                                              if failed_row else ""))
                    for key in ("stalled_at", "limited_at", "closed_noted", "notified", "run", "last_check_fp"):
                        task.pop(key, None)
                    teams._event(task, f"再挑戦が尽きた（コードの不合格）→ より強い担当（{new_label}）へ格上げ", "Nexarch")
                    escalate = True
                else:
                    blocked_event = _block(team, task, "", "自動で直せず", fp, notice="")
        teams._save(all_teams)
    _audit(team_id, task_id, result)
    if rerun is not None:
        _pending_rerun[(team_id, task_id)] = True
    if escalate:
        with _running_lock:
            inside = (team_id, task_id) in _running
        if inside:
            _pending_escalate[(team_id, task_id)] = True   # 確認の実行が終わってから送る（次の確認が「実行中」で飛ばされないように）
        else:
            _dispatch_escalated(team_id, task_id)
    if blocked_event:
        try:
            asyncio.run(team_watch.send(blocked_event["title"], blocked_event["message"], "team_blocked"))
        except Exception:  # noqa: BLE001
            logger.exception("blocked の通知を送れませんでした")
