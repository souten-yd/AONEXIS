"""CLI（Claude Code・Codex・OpenCode など）の様子を、動いている機械の AONEXIS が掲示板へ 1 行で残す（docs/design-board-and-cli.md 3.1）。

- どの機械で動く CLI も、Noesis の板 1 つに「機械・CLI・プロジェクト・状態」が並ぶ。司令塔からは板を見れば、ほかの機械の CLI が止まった・終わったが分かる。
- 見るのは今ある見回り（commander/resume.tick。コンソールと、普通の端末で動く CLI を 1 分ごとに読む）。新しい見張りは作らない。
- 書くのは **作業中から抜けたとき**（入力待ち・上限・エラー・終了）だけ。始めて見たセッション・待ち→待ちは書かない。
- **画面の文字・最後の行・指示の本文は載せない**（板は公開の区分だけ。CLI の画面には守る資料が映り得る）。載せるのは状態と名前と、変わったファイルの数だけ。
  プロジェクトの名前が秘密らしい値・守る資料に当たれば、名前も省く。
- uid は `cli-<機械>-<セッション>-<起こした回>-<回>` で決まる（どちらもファイルに残す）。同じ変化を 2 度見ても、再起動をはさんでも 1 件。
  「起こした回」は、一覧に無かったセッションを見つけるたびに付ける印。同じ端末で CLI を起こし直すと「回」は 0 に戻るので、これが無いと前と同じ uid になり、送り箱が捨てる。
- 端末の一覧を読めなかった回は、呼ぶ側（resume.tick）が見せない（見えないだけの CLI を「終了」と書かないため）。
- Noesis とつないでいない機械・切（settings の cli_events）では何もしない（送り箱に貯めない）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.board import guard, outbox, settings
from app.config import data_dir
from app.news import hub_link
from app.security import git_guard

logger = logging.getLogger("control_deck.board.cli_events")

MATERIAL = {"kind": "public_source", "shard": "news"}
WORKING = "working"
LEFT = {"waiting": "入力待ち", "limited": "上限で停止", "error": "エラーで停止", "exited": "終了"}
GIT_TIMEOUT = 5.0
_lock = threading.Lock()


def _path() -> Path:
    return data_dir() / "board" / "cli-events.json"


def _read() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _machine() -> str:
    from app.addons import remote

    return str(remote.own_name())[:60]


def _safe(text: object) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", str(text))[:40] or "x"


def _changed(cwd: str) -> int | None:
    """作業フォルダの、まだコミットしていない変更の数（git でない・読めない・安全に動かせないリポジトリは None）。

    利用者と AI が書けるフォルダなので、守り（security/git_guard）を通す: リポジトリの設定で別のプログラムが起きる形なら、git を動かさない。"""
    if not cwd or not Path(cwd, ".git").exists():
        return None
    try:
        argv = git_guard.command(cwd, "status", "--porcelain")
        out = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=GIT_TIMEOUT, env=git_guard.environment(os.environ), check=False, stdin=subprocess.DEVNULL)  # noqa: S603
    except (OSError, subprocess.SubprocessError, git_guard.UnsafeRepository):
        return None
    return len([line for line in git_guard.as_text(out.stdout).splitlines() if line.strip()]) if out.returncode == 0 else None


def _post(sid: str, run: str, n: int, row: dict, state: str) -> None:
    machine, cli = _machine(), str(row.get("commander_cli") or "cli")[:30]
    project = str(row.get("commander_workdir_name") or Path(str(row.get("cwd") or "")).name)[:80]
    try:
        guard.check_secret([project])
        guard.check_content_sync([project])
    except guard.Refused:
        project = ""      # 名前が守る資料に当たる: 名前を省いて、状態だけ残す
    changed = _changed(str(row.get("cwd") or ""))
    text = f"{machine} の {cli}" + (f"（{project}）" if project else "") + f": {LEFT[state]}" + (f"・変更 {changed} ファイル" if changed else "")
    body = {"text": text, "event": "cli_state", "machine": machine, "cli": cli, "state": state, "work": f"work:cli-{_safe(machine)}"}
    if project:
        body["project"] = project
    if changed is not None:
        body["changed"] = changed
    tag = hashlib.sha256(machine.encode()).hexdigest()[:8]
    outbox.enqueue({"uid": f"cli-{tag}-{_safe(sid)}-{run}-{n}", "kind": "message", "sens": "public", "schema_v": 1, "author": {"cli": cli, "role": "console"}, "body": body, "refs": [],
                    "task_uid": None, "thread": "", "token": None, "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})


def observe(rows: list[dict]) -> int:
    """見回りの 1 回分。rows は commander の一覧の行（id・commander_cli・commander_state・cwd）。板へ書いた件数を返す。"""
    if not settings.cli_events() or not hub_link.ready():
        return 0
    try:
        guard.check_class(MATERIAL)
    except guard.Refused:
        return 0
    posted = 0
    with _lock:
        seen = _read()
        after: dict[str, dict] = {}
        for row in rows:
            sid, state = str(row.get("id") or ""), str(row.get("commander_state") or "")
            if not sid or not state:
                continue
            before = seen.get(sid) or {}
            n, run = int(before.get("n") or 0), str(before.get("run") or uuid.uuid4().hex[:8])
            if before.get("state") == WORKING and state in LEFT:
                n += 1
                _post(sid, run, n, row, state)
                posted += 1
            after[sid] = {"state": state, "run": run, "n": n, "cli": str(row.get("commander_cli") or ""), "cwd": str(row.get("cwd") or ""), "name": str(row.get("commander_workdir_name") or "")}
        for sid, before in seen.items():      # 作業中のまま一覧から消えた（閉じた・tmux ごと落ちた）
            if sid not in after and before.get("state") == WORKING:
                _post(sid, str(before.get("run") or "0"), int(before.get("n") or 0) + 1, {"commander_cli": before.get("cli"), "cwd": before.get("cwd"), "commander_workdir_name": before.get("name")}, "exited")
                posted += 1
        if after != seen:      # 変わったときだけ書く（1 分ごとに SSD へ書かない）
            _save(after)
    return posted
