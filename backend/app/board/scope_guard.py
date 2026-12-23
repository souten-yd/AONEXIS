"""担当範囲の編集の阻止（計画 6.3）。掲示板の仕事を取った担い手が、その仕事の担当範囲（scope.paths）の外を編集しようとしたら警告する／止める。

新しい関所を作らず、既にある 2 つの仕組みに乗せる:
- **hooks（箱の Claude Code の PreToolUse）**: 実行ごとの設定（`--settings`）へ `scope_hook.py` を足す。フォルダは箱へ読み取りで見せる実行の sock_dir の下なので、担い手は書き換えられない。
  OpenCode はチャットの箱の権限プラグイン（`plugins/controldeck-permission`）の evaluate が同じフォルダの約束（active.json・<uid24>.json・config.json）を読む。
  Codex（0.174）にも PreToolUse の hook はあるが、設定の形と hook の信頼の確認が実機で確かめられていないので入れない（下の監査が拾う）。
- **実行後の差分の監査（`audit`）**: git の差分（コミット済み＋未コミット）を担当範囲と照らす。Claude・Codex・OpenCode のどれでも、シェルでの書き込みも拾う。
  外れたものは `run_record.after_run` が板へ message（scope_violation）で記録する。モード `block` でも、実行後の監査は記録だけ（巻き戻しはしない）。
- 既定は警告（`board/settings.scope_mode` = warn。記録だけ）。`block` で hook が deny する。`off` で何もしない。
- 担当範囲の引き方: 実行に結び付けた固定の範囲（swarm の claim・`active.json`）か、担い手が自分で board_claim した仕事（ブランチ `task/<uid24>-<token>`・`<uid24>.json`）。
  範囲の登録は `data/board/scopes.json`（再起動で消えない）。仕事を手放す・失敗・期限切れで消す。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path

from app.board import scope_hook, settings
from app.config import data_dir
from app.platforms import host
from app.security import git_guard

logger = logging.getLogger("control_deck.board.scope")

HOOK_TOOLS = "Edit|Write|MultiEdit|NotebookEdit"
SCOPE_DIR_NAME = "board-scope"
_lock = threading.Lock()
_extra_dirs: set[str] = set()      # 箱の実行の外に置く参照フォルダ（OpenCode のチャットの箱など）。メモリだけ
in_scope = scope_hook.in_scope


def _path() -> Path:
    return data_dir() / "board" / "scopes.json"


def _load() -> dict:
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


def clean_paths(scope: object) -> list[str]:
    raw = scope.get("paths") if isinstance(scope, dict) else scope
    return [str(p).strip() for p in (raw or []) if isinstance(p, str) and p.strip()][:50]


def register(task_uid: str, token: object, scope: object) -> None:
    """仕事を取った（board_claim・swarm の claim）。範囲を覚えて、動いている箱へ配る。"""
    if not task_uid:
        return
    with _lock:
        data = _load()
        data[task_uid[:24]] = {"uid": task_uid, "token": int(token) if str(token).lstrip("-").isdigit() else 0, "paths": clean_paths(scope)}
        _save(data)
    publish()


def drop(task_uid: object) -> None:
    key = str(task_uid or "")[:24]
    if not key:
        return
    with _lock:
        data = _load()
        if data.pop(key, None) is None:
            return
        _save(data)
    for d in scope_dirs():
        (d / f"{key}.json").unlink(missing_ok=True)


def lookup(task_uid: object) -> dict | None:
    return _load().get(str(task_uid or "")[:24])


def lookup_by_branch(branch: str) -> dict | None:
    m = scope_hook.BRANCH.match(branch or "")
    return _load().get(m.group(1)) if m else None


def add_dir(path: Path) -> None:
    """箱の外の参照フォルダを登録する（OpenCode のチャットの箱）。作って最新の内容を配る。"""
    path.mkdir(parents=True, exist_ok=True)
    _extra_dirs.add(str(path))
    publish()


def scope_dirs() -> list[Path]:
    from app.maintenance import cli_box

    out = [Path(p) for p in _extra_dirs]
    try:
        out += [d for d in cli_box.root().glob(f"*/sock/{SCOPE_DIR_NAME}") if d.is_dir()]
    except OSError:
        pass
    return out


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def publish() -> int:
    """登録してある範囲とモードを、動いている箱の参照フォルダへ書く。書いたフォルダの数を返す。"""
    scopes, mode, n = _load(), settings.scope_mode(), 0
    for d in scope_dirs():
        try:
            _write(d / "config.json", {"mode": mode})
            keep = set()
            for key, item in scopes.items():
                _write(d / f"{key}.json", {"uid": item["uid"], "paths": item["paths"]})
                keep.add(f"{key}.json")
            for old in d.glob("*.json"):      # 取り消した仕事の範囲を消す
                if old.name not in keep and old.name not in ("config.json", "active.json"):
                    old.unlink(missing_ok=True)
            n += 1
        except OSError:
            logger.info("担当範囲を箱へ書けませんでした: %s", d)
    return n


def stage(sock_dir: Path, scope: object = None) -> dict:
    """実行の箱へ hook を用意する（実行の sock_dir の下）。Claude の `--settings` へ足す hooks の辞書を返す（モードが off・python が無ければ空）。
    scope があれば（swarm の claim など）固定の範囲 active.json にする。"""
    mode = settings.scope_mode()
    if mode == "off":
        return {}
    d = sock_dir / SCOPE_DIR_NAME
    d.mkdir(mode=0o700, exist_ok=True)
    script = d / "scope_hook.py"
    shutil.copyfile(Path(scope_hook.__file__), script)
    if scope is not None:
        _write(d / "active.json", {"paths": clean_paths(scope)})
    publish()
    _write(d / "config.json", {"mode": mode})
    return {"hooks": {"PreToolUse": [{"matcher": HOOK_TOOLS, "hooks": [{"type": "command", "command": f"{host.box_python} {script} {d}", "timeout": 10}]}]}}


# ---- 実行後の監査 ----

class _Unreadable(Exception):
    """git の様子を読めなかった。「変わったファイルが無い」とは違う。"""


def _git(cwd: Path, *args: str, absent: bool = False) -> str:
    """git の出力。動かせない・失敗したら _Unreadable（absent なら、失敗は「無い」の意味なので空）。"""
    try:
        out = subprocess.run(git_guard.command(cwd, *args), cwd=cwd, env=git_guard.environment(os.environ), stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError, git_guard.UnsafeRepository) as exc:
        raise _Unreadable("git が時間切れです" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)) from exc
    if out.returncode != 0 and not absent:
        raise _Unreadable(git_guard.shown(git_guard.as_text(out.stderr)).strip()[:200] or f"git {args[0]} が失敗しました")
    return git_guard.as_text(out.stdout) if out.returncode == 0 else ""


def branch_of(cwd: Path) -> str:
    """今のブランチ。担当範囲はブランチの名前で引くので、git を動かせないときも監査ごと飛ばさないよう、HEAD のファイルから読む。"""
    try:
        here = Path(cwd).resolve()
        dot = next((place / ".git" for place in (here, *here.parents) if (place / ".git").exists()), None)
        if dot is None:
            return ""
        if dot.is_file():       # worktree。中身は「gitdir: <本当の場所>」
            dot = dot.parent / git_guard.as_text(dot.read_bytes()[:4096]).rstrip("\r\n").removeprefix("gitdir: ")
        with open(dot / "HEAD", encoding="utf-8", errors="replace") as file:
            return file.read(1024).strip().partition("ref: refs/heads/")[2]
    except OSError:
        return ""


def changed_files(cwd: Path) -> list[str]:
    """作業場で変わったファイル（未コミット＋ベース〔origin/main か main〕からのコミット済み）。"""
    # 名前をそのまま（-z）受ける。動かしたファイルは、元の場所も変わったと数える
    files = {entry[3:] for entry in _git(cwd, "status", "--porcelain", "--no-renames", "--untracked-files=all", "-z").split("\0")}
    for base in ("origin/main", "main"):
        found = _git(cwd, "merge-base", "HEAD", base, absent=True).strip()
        if found:
            files |= set(_git(cwd, "diff", "--name-only", "--no-renames", "-z", f"{found}..HEAD").split("\0"))
            break
    return sorted(f for f in files if f)


def audit(cwd: Path, paths: list[str]) -> list[str]:
    """担当範囲（paths）の外で変わったファイル。paths が空なら制限なし。"""
    if not paths or not any(os.path.lexists(place / ".git") for place in (cwd, *Path(cwd).resolve().parents)):
        return []
    try:
        return [git_guard.shown(f) for f in changed_files(cwd) if not scope_hook.in_scope(paths, f)]
    except _Unreadable as exc:      # 変えたファイルを確かめられない。範囲の外を変えた扱いにする
        return [f".git（変えたファイルを確かめられません: {exc}）"]


# ---- OpenCode のチャットの箱（権限プラグインが読む） ----

def opencode_env(config_dir: Path) -> dict[str, str]:
    """OpenCode のチャットの箱へ渡す環境変数（権限プラグインが担当範囲を引く）。モードが off なら空。"""
    if settings.scope_mode() == "off":
        return {}
    d = config_dir / SCOPE_DIR_NAME
    add_dir(d)
    return {"CONTROLDECK_BOARD_SCOPE_DIR": str(d)}
