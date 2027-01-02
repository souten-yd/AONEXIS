"""Explicit, user-scheduled ControlDeck source update (not a startup hook).

The web process only checks and launches a job that outlives it; how the job is
started and the service restarted differs per OS and lives in app/platforms.
The worker allows fast-forward updates of a clean checked-out main from the
fixed ControlDeck repository. A failed build restores the previous checkout.
Never run this automatically at application startup.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any, BinaryIO

from app import jsonfile
from app.config import REPO_ROOT, data_dir
from app.maintenance import update_gate
from app.platforms import host
from app.web_collector import egress, github_api

# 2026-12-21 利用者の指示でリポジトリを AONEXIS へ改名した。GitHub は旧名から転送するので、旧名のままの取得元も受け付ける。
_REPOS = ("souten-yd/AONEXIS", "souten-yd/ControlDeck")
_ORIGINS = {url for repo in _REPOS for url in (
    f"https://github.com/{repo}", f"https://github.com/{repo}.git", f"git@github.com:{repo}.git", f"ssh://git@github.com/{repo}.git")}
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class SelfUpdateError(RuntimeError):
    pass


class UpdatePostponed(SelfUpdateError):
    """使用中などで見送った（版が悪いのではない）。自動更新の失敗の回数に数えない。"""


def _state_path() -> Path:
    return data_dir().resolve() / "updates" / "control-deck.json"


def _write_state(state: dict[str, Any]) -> None:
    # fsync してから置き換える。電源が落ちた後に、空のファイルや前の段の値が残ると、次の起動で「更新中」かどうかを読み違える
    jsonfile.write_json(_state_path(), state, indent=None, make_parents=True)


HISTORY_LIMIT = 30


def _history_path() -> Path:
    return data_dir().resolve() / "updates" / "history.json"


def history() -> list[dict]:
    """終わった更新の記録（新しい順）。自動か手動か・Release 名・前後のコミット・成否。

    2026-11-20 利用者「自動更新が動いていない気がする」。実際は 11/17 以降で自動 38 回・手動 19 回
    動いていたが、通知先が無く、画面にも前回の更新が出ないので気づけなかった。"""
    try:
        value = json.loads(_history_path().read_text(encoding="utf-8"))
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
    except FileNotFoundError:
        # 履歴を残し始める前の版から上がった直後: 直前の 1 回（状態ファイル）だけは見せる
        state = _saved_state()
        return [_history_entry(state)] if state.get("phase") in ("succeeded", "failed") else []
    except (OSError, ValueError):
        return []


def _history_entry(state: dict[str, Any]) -> dict:
    entry = {key: state.get(key) for key in (
        "phase", "automatic", "release_tag", "old_sha", "new_sha", "target_sha", "error", "started_at", "finished_at")}
    entry["automatic"] = bool(entry["automatic"])
    if state.get("kind"):    # 前の版へ戻した記録の印（無ければ通常の更新。既存の記録の形は変えない）
        entry["kind"] = str(state["kind"])
    if state.get("postponed"):
        entry["postponed"] = True
    entry["finished_at"] = entry["finished_at"] or int(time.time())
    return entry


def _record_history(state: dict[str, Any]) -> None:
    """終わった更新（succeeded / failed）を履歴へ足す。履歴を書けなくても更新は止めない。"""
    if state.get("phase") not in ("succeeded", "failed"):
        return
    entry = _history_entry(state)
    try:
        previous = history() if _history_path().exists() else []
        items = [entry, *previous][:HISTORY_LIMIT]
        path = _history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _read_state() -> dict:
    try:
        value = json.loads(_state_path().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


START_GRACE = 120       # 「開始待ち」を書いてから仕事が登録されるまでの余裕（戻しは、その間に最新の Release も調べる）
_lost_lock = threading.Lock()


def going() -> bool:
    """本体の更新か、前の版へ戻す仕事が、予定か実行中か。仕事が消えていれば偽（_saved_state が失敗へ直す）。"""
    return _saved_state().get("phase") in ("scheduled", "running")


def _in_progress(state: dict) -> bool:
    phase = state.get("phase")
    return phase == "running" or (phase == "scheduled" and time.time() - float(state.get("started_at") or 0) > START_GRACE)


def _saved_state() -> dict:
    """更新の状態。仕事が結果を書かずに消えていたら（Mac のログアウト・再起動・kill）、ここで失敗にして履歴へ残す。

    「更新中」のまま残ると、自動更新も画面の釦も前の版へ戻す操作も、ずっと断られる。"""
    state = _read_state()
    if not _in_progress(state):
        return state
    with _lost_lock:
        error = host.update_job_lost()
        state = _read_state()       # 確かめている間に、仕事が結果を書いて終わったかもしれない
        if not error or not _in_progress(state):
            return state
        state = {**state, "phase": "failed", "error": error, "interrupted": True, "finished_at": int(time.time())}
        state.pop("step", None)
        try:
            _write_state(state)
            _record_history(state)
        except OSError:
            pass
        return state


def _cmd(argv: list[str], *, timeout: int = 30, check: bool = True, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(argv, cwd=cwd or REPO_ROOT, capture_output=True,
                                text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SelfUpdateError(f"操作が実行できないか、タイムアウトしました: {Path(argv[0]).name}") from exc
    if check and result.returncode:
        # Never include stdout/stderr: git error output may contain remote URLs or credentials.
        raise SelfUpdateError(f"操作が失敗しました: {Path(argv[0]).name} (exit {result.returncode})")
    return result.stdout.strip()


def _git(*args: str, timeout: int = 30, check: bool = True) -> str:
    if problem := host.git_problem():
        raise SelfUpdateError(problem)
    return _cmd(["git", "-C", str(REPO_ROOT), *args], timeout=timeout, check=check)


def _preflight() -> str:
    if os.geteuid() == 0:
        raise SelfUpdateError("rootからAONEXISを更新できません")
    if not (REPO_ROOT / ".git").exists():
        raise SelfUpdateError("Git cloneで導入したAONEXISのみ更新できます")
    if _git("remote", "get-url", "origin") not in _ORIGINS:
        raise SelfUpdateError("originが公式AONEXISリポジトリではありません")
    if _git("branch", "--show-current") != "main":
        raise SelfUpdateError("mainブランチでのみ更新できます")
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise SelfUpdateError("未コミットの変更があります。保護のため更新を中止します")
    head = _git("rev-parse", "HEAD")
    if not _SHA_RE.fullmatch(head):
        raise SelfUpdateError("現在のGitコミットを確認できません")
    return head


def _remote_release() -> tuple[str, str]:
    try:   # 取得先は GitHub API だけ（egress の固定ホストの取得。リダイレクトの各段も検査する）
        metadata = json.loads(github_api.get_sync(
            f"https://api.github.com/repos/{_REPOS[0]}/releases/latest", hosts=egress.GITHUB_API, limit=2_000_000,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ControlDeck-Updater"}))
        tag = metadata.get("tag_name", "")
        if (metadata.get("draft") or metadata.get("prerelease")
                or not re.fullmatch(r"ControlDeck_v[0-9]+\.[0-9]+(?:\.[0-9]+)?", tag)):
            raise ValueError()
    except Exception as exc:
        raise SelfUpdateError("公式の正式Releaseを確認できません" + (f"（{github_api.note(exc)}）" if github_api.note(exc) else "")) from exc
    ref = "refs/tags/" + tag
    lines = _git("ls-remote", "origin", ref, ref + "^{}", timeout=30).splitlines()
    refs = dict((parts[1], parts[0]) for line in lines if len(parts := line.split()) == 2)
    sha = refs.get(ref + "^{}", refs.get(ref, ""))
    if not _SHA_RE.fullmatch(sha):
        raise SelfUpdateError("正式Releaseのコミットを確認できません")
    return tag, sha


def _release_names() -> dict[str, str]:
    """コミット → 正式 Release の名前（ControlDeck_vX.Y）。取れなければ空。

    2026-11-20 利用者「更新の画面が数値の羅列で、何から何へ更新するのか分からない。Release の名前で出して」。
    同じコミットに複数の名前があれば、版の大きい方を使う。"""
    try:
        lines = _git("ls-remote", "--tags", "origin", "refs/tags/ControlDeck_v*", timeout=30).splitlines()
    except SelfUpdateError:
        return {}
    names: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in lines:
        parts = line.split()
        if len(parts) != 2 or not _SHA_RE.fullmatch(parts[0]):
            continue
        ref = parts[1].removeprefix("refs/tags/")
        tag = ref.removesuffix("^{}")
        if not re.fullmatch(r"ControlDeck_v[0-9]+\.[0-9]+(?:\.[0-9]+)?", tag):
            continue
        (peeled if ref.endswith("^{}") else names)[tag] = parts[0]
    commits = {**names, **peeled}    # 注釈つきタグは ^{} の側がコミット

    def key(tag: str) -> tuple[int, ...]:
        return tuple(int(n) for n in tag.removeprefix("ControlDeck_v").split("."))

    result: dict[str, str] = {}
    for tag in sorted(commits, key=key):
        result[commits[tag]] = tag
    return result


def _remote_main() -> str:
    # Compatibility for existing callers; the update source is now a release.
    return _remote_release()[1]


def status(*, refresh: bool = True) -> dict:
    state = _saved_state()
    result = {
        "current_sha": "", "remote_sha": "", "update_available": False,
        "can_update": False, "channel": "release", "release_tag": "", "current_release_tag": "",
        "error": "", "job": state,
    }
    problem = host.update_problem()
    try:
        head = _preflight()
        result["current_sha"] = head
        result["can_update"] = not problem
        if refresh:
            tag, remote = _remote_release()
            result["release_tag"] = tag
            result["remote_sha"] = remote
            result["update_available"] = remote != head
            # いまの版の名前（Release のコミットでなければ空。画面はコミットの短い形で出す）
            result["current_release_tag"] = tag if remote == head else _release_names().get(head, "")
    except SelfUpdateError as exc:
        result["error"] = str(exc)
    if problem:             # 版は見せたまま、この動かし方では更新できない理由を出す
        result["error"] = problem
    return result


def _worker_config_args() -> list[str]:
    configured = os.environ.get("CONTROL_DECK_CONFIG")
    if not configured:
        return []
    # The systemd user manager need not inherit the API service's Environment.
    return [f"--setenv=CONTROL_DECK_CONFIG={Path(configured).resolve()}"]


def _start_job(unit: str, action: str, sha: str, description: str) -> None:
    problem = host.start_update_job(
        _cmd, unit=unit, cwd=REPO_ROOT / "backend", description=description, options=_worker_config_args(),
        argv=[host.update_python(REPO_ROOT), "-m", "app.maintenance.self_update", action, sha])
    if problem:
        raise SelfUpdateError(problem)


def _restart_web(*, confirm: bool = True) -> None:
    if problem := host.restart_web(_cmd, confirm=confirm):
        raise SelfUpdateError(problem)


def start(expected_sha: str, *, automatic: bool = False, release_tag: str = "") -> dict:
    """Launch a detached job; the server survives until restart.

    automatic: started by auto_update (L1 policy) rather than by an administrator. The flag
    and the release tag travel through every state write so the restarted server can report
    the outcome once.
    """
    if not _SHA_RE.fullmatch(expected_sha):
        raise SelfUpdateError("更新先コミットが不正です")
    current = status()
    if current["error"] or not current["can_update"]:
        raise SelfUpdateError(current["error"] or "更新できない環境です")
    if current["remote_sha"] != expected_sha or not current["update_available"]:
        raise SelfUpdateError("Releaseが変更されたか、既に最新版です。再確認してください")
    if not host.web_active(_cmd):
        raise SelfUpdateError("AONEXISの自動起動の登録が見つかりません")
    _write_state({"phase": "scheduled", "target_sha": expected_sha, "started_at": int(time.time()),
                  "automatic": bool(automatic), "release_tag": release_tag or current.get("release_tag", "")})
    if not automatic:                       # 利用者・道具の明示の更新は、戻した版の保留を解く
        from app.maintenance import auto_update

        auto_update.clear_hold()
    unit = "control-deck-update-" + expected_sha[:12]
    try:
        _start_job(unit, "--apply", expected_sha,
                   "Automatic ControlDeck update" if automatic else "Explicit ControlDeck update")
    except SelfUpdateError:
        failed = {"phase": "failed", "error": "更新ジョブを開始できません", "target_sha": expected_sha,
                  "automatic": bool(automatic), "release_tag": release_tag or current.get("release_tag", ""),
                  "finished_at": int(time.time())}
        _write_state(failed)
        _record_history(failed)
        raise
    return {"scheduled": True, "unit": unit, "target_sha": expected_sha}


def _prepare() -> None:
    # Runs only for the administrator-requested update, never on service startup.
    _cmd(host.prepare_command(REPO_ROOT), timeout=1800)


def _health_check() -> None:
    """更新後の確認。health だけでは画面やゲートウェイが壊れていても通るので、利用者が
    最初に触る面（画面の配信・meta・ゲートウェイ）まで確かめる。どれかが駄目なら巻き戻す。"""
    import httpx
    from app.http_tls import shared_ssl_context
    from app.config import get_config
    from app.parts import lends
    port = get_config().server.port
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 60
    with httpx.Client(verify=shared_ssl_context(), timeout=5, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                response = client.get(f"{base}/api/v1/health")
                if response.status_code == 200 and response.json().get("ok") is True:
                    break
                if response.headers.get("X-Node-Busy") in ("gaming", "streaming", "manual"):
                    deadline = time.monotonic() + 60          # 番人が明け渡している。壊れたのではないので、終わるまで待つ
            except (httpx.HTTPError, ValueError, AttributeError):
                pass
            time.sleep(1)
        else:
            raise SelfUpdateError("更新後のAONEXISが正常応答しません")
        try:
            page = client.get(f"{base}/")
            if page.status_code != 200 or ('"form":"lend"' if lends() else 'id="root"') not in page.text.replace(": ", ":"):
                raise SelfUpdateError("更新後の画面が配信されません")
            if client.get(f"{base}/api/v1/meta").status_code != 200:
                raise SelfUpdateError("更新後の meta が応答しません")
            from app.models_mgmt import gateway

            key = gateway.get_api_key(create=False)
            if key:
                models = client.get(f"{base}/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {key}"})
                if models.status_code != 200:
                    raise SelfUpdateError("更新後の LLM ゲートウェイが応答しません")
        except httpx.HTTPError as exc:
            raise SelfUpdateError("更新後の確認で接続できません") from exc


CHAT_DRAIN_TIMEOUT = 30 * 60


def _wait_for_chat() -> BinaryIO:
    deadline = time.monotonic() + CHAT_DRAIN_TIMEOUT
    while True:
        handle = update_gate.try_acquire(_state_path().parent, update=True)
        if handle is not None:
            return handle
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpdatePostponed("会話・OpenCodeの作業が続いているため、更新を見送りました")
        time.sleep(min(2, remaining))


def _check_checkout_unchanged(old: str) -> None:
    if _preflight() != old:
        raise UpdatePostponed("待機中に本体のコミットが変わったため、処理を見送りました")


def apply(expected_sha: str) -> None:
    if not _SHA_RE.fullmatch(expected_sha):
        raise SelfUpdateError("更新先コミットが不正です")
    lock_path = _state_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as lock, ExitStack() as gate:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SelfUpdateError("既に更新中です") from exc
        old = ""
        updated = False
        # 自動更新の印と Release 名は、途中の状態の書き込みでも保つ（再起動後に結果を一度だけ知らせるため）。
        carried = {key: value for key, value in _saved_state().items() if key in ("automatic", "release_tag")}

        started_at = int(time.time())

        def save(value: dict[str, Any]) -> None:
            state = dict(value, **carried)
            _write_state(state)
            _record_history({"started_at": started_at, **state})

        try:
            old = _preflight()
            save({"phase": "running", "step": "fetch", "old_sha": old,
                          "target_sha": expected_sha, "started_at": int(time.time())})
            # Use the repository's trusted origin and never accept a client-supplied URL/ref.
            tag, release_sha = _remote_release()
            if release_sha != expected_sha:
                raise SelfUpdateError("正式Releaseが変更されました。再確認してください")
            _git("fetch", "--no-tags", "origin", "refs/tags/" + tag, timeout=180)
            fetched = _git("rev-parse", "FETCH_HEAD^{commit}")
            if fetched != expected_sha:
                raise SelfUpdateError("更新中にReleaseのコミットが変わりました。再確認してください")
            _git("merge-base", "--is-ancestor", old, fetched)
            if old == fetched:
                save({"phase": "succeeded", "old_sha": old, "new_sha": old, "finished_at": int(time.time())})
                return
            save({"phase": "running", "step": "waiting_for_chat", "old_sha": old,
                  "target_sha": expected_sha})
            gate.enter_context(_wait_for_chat())
            _check_checkout_unchanged(old)
            backup = _state_path().parent / ("backup-" + str(int(time.time())))
            backup.mkdir(parents=True, mode=0o700, exist_ok=False)
            _cmd(host.backup_command(REPO_ROOT, backup), timeout=300)
            _check_checkout_unchanged(old)
            # Do not destroy user data or overwrite local edits.
            _git("merge", "--ff-only", fetched, timeout=60)
            updated = True
            save({"phase": "running", "step": "build", "old_sha": old, "target_sha": fetched})
            _prepare()
            save({"phase": "running", "step": "restart", "old_sha": old, "target_sha": fetched})
            _restart_web()
            _health_check()
            save({"phase": "succeeded", "old_sha": old, "new_sha": fetched,
                          "finished_at": int(time.time())})
        except Exception as exc:
            error = str(exc) if isinstance(exc, SelfUpdateError) else "更新に失敗しました"
            if updated:
                # Only restore when no other process has modified tracked files.
                try:
                    current = _git("rev-parse", "HEAD")
                    clean = not _git("status", "--porcelain", "--untracked-files=no")
                    if current == expected_sha and clean and old:
                        _git("reset", "--hard", old, timeout=60)
                        _prepare()
                        _restart_web(confirm=False)
                        _health_check()
                    else:
                        error += "。作業ツリーが変更されているため手動復旧が必要です"
                except Exception:
                    error += "。自動ロールバックできませんでした"
            save({"phase": "failed", "error": error, **({"postponed": True} if isinstance(exc, UpdatePostponed) else {}),
                          "old_sha": old, "target_sha": expected_sha,
                          "finished_at": int(time.time())})
            raise


# ---------------------------------------------------------------- 前の版へ戻す（2026-11-29 本番の操作の道具）
# 根拠: 更新で壊れたとき、Claude が手で前の版を入れていた（v0.223 → v0.224）。更新と同じ型（バックアップ → 切り替え →
# build → 再起動 → 健康確認 → 失敗なら元へ戻す）で、前の Release へ戻す道を道具から踏めるようにする。
MIGRATIONS_PATH = "backend/alembic/versions"


def rollback_target(target: str = "previous") -> dict:
    """戻し先の Release（名前とコミット）を決める。戻せないなら SelfUpdateError。

    target: "previous"（直近の成功した更新の前の版）か、Release の名前（ControlDeck_vX.Y）。
    戻し先は、いまの版より前（祖先）の正式 Release に限る。DB の移行（alembic）を含む版は戻さない
    （コードだけ戻すと DB の形と合わなくなる。バックアップから戻す判断は人が行う）。"""
    if problem := host.update_problem():
        raise SelfUpdateError(problem)
    head = _preflight()
    names = _release_names()
    by_tag = {tag: sha for sha, tag in names.items()}
    if target == "previous":
        sha = next((str(item.get("old_sha") or "") for item in history()
                    if item.get("phase") == "succeeded" and item.get("new_sha") == head
                    and item.get("old_sha") and item.get("old_sha") != head), "")
        if not _SHA_RE.fullmatch(sha):
            raise SelfUpdateError("前の版の記録がありません。Release の名前（ControlDeck_vX.Y）を指定してください")
        tag = names.get(sha, "")
    else:
        if not re.fullmatch(r"ControlDeck_v[0-9]+\.[0-9]+(?:\.[0-9]+)?", target) or target not in by_tag:
            raise SelfUpdateError("戻し先は正式な Release の名前（ControlDeck_vX.Y）で指定してください")
        sha, tag = by_tag[target], target
    if sha == head:
        raise SelfUpdateError("戻し先はいまの版と同じです")
    if subprocess.run(["git", "-C", str(REPO_ROOT), "merge-base", "--is-ancestor", sha, head],
                      capture_output=True, timeout=30, check=False).returncode != 0:
        raise SelfUpdateError("戻し先がいまの版より前の版ではありません")
    if problem := host.rollback_problem(lambda path: _git("show", f"{sha}:{path}", check=False)):
        raise SelfUpdateError(problem)
    if _git("diff", "--name-only", sha, head, "--", MIGRATIONS_PATH):
        raise SelfUpdateError("この範囲には DB の移行が含まれます。コードだけ戻すと DB と合わなくなるため戻しません（バックアップからの復元を人が判断してください）")
    return {"target_sha": sha, "release_tag": tag, "current_sha": head, "current_release_tag": names.get(head, "")}


def _hold_latest(target_sha: str) -> dict | None:
    """戻すとき、そのときの最新 Release を自動更新から外す（戻した版を保留にする。設定 hold_on_rollback）。
    最新が分からない（GitHub へ届かない）ときは保留せず None。保留した内容を返す。"""
    from app.maintenance import auto_update

    if not auto_update.get_settings().get("hold_on_rollback"):
        return None
    try:
        tag, remote = _remote_release()
    except SelfUpdateError:
        return None
    if not remote or remote == target_sha:
        return None
    auto_update.set_hold(remote, tag)
    return {"sha": remote, "release_tag": tag}


def start_rollback(target_sha: str, *, release_tag: str = "") -> dict:
    """前の版へ戻す独立のジョブを始める（本体はジョブの途中で再起動される）。"""
    if not _SHA_RE.fullmatch(target_sha):
        raise SelfUpdateError("戻し先コミットが不正です")
    if _saved_state().get("phase") in ("scheduled", "running"):
        raise SelfUpdateError("更新または戻しが進行中です")
    if not host.web_active(_cmd):
        raise SelfUpdateError("AONEXISの自動起動の登録が見つかりません")
    _write_state({"phase": "scheduled", "kind": "rollback", "target_sha": target_sha, "started_at": int(time.time()),
                  "automatic": False, "release_tag": release_tag})
    held = _hold_latest(target_sha)
    unit = "control-deck-rollback-" + target_sha[:12]
    try:
        _start_job(unit, "--rollback", target_sha, "Explicit ControlDeck rollback")
    except SelfUpdateError:
        failed = {"phase": "failed", "kind": "rollback", "error": "戻しジョブを開始できません", "target_sha": target_sha,
                  "automatic": False, "release_tag": release_tag, "finished_at": int(time.time())}
        _write_state(failed)
        _record_history(failed)
        if held:
            from app.maintenance import auto_update

            auto_update.clear_hold()
        raise
    return {"scheduled": True, "unit": unit, "target_sha": target_sha, "held": held}


def rollback(target_sha: str) -> None:
    """前の版へ戻す。バックアップ → reset → build → 再起動 → 健康確認。失敗なら元の版へ戻す。"""
    if not _SHA_RE.fullmatch(target_sha):
        raise SelfUpdateError("戻し先コミットが不正です")
    lock_path = _state_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as lock, ExitStack() as gate:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SelfUpdateError("既に更新中です") from exc
        old = ""
        moved = False
        carried = {key: value for key, value in _saved_state().items() if key == "release_tag"}
        started_at = int(time.time())

        def save(value: dict[str, Any]) -> None:
            state = dict(value, kind="rollback", automatic=False, **carried)
            _write_state(state)
            _record_history({"started_at": started_at, **state})

        try:
            old = _preflight()
            save({"phase": "running", "step": "backup", "old_sha": old, "target_sha": target_sha, "started_at": started_at})
            if _git("cat-file", "-t", target_sha, check=False) != "commit":
                raise SelfUpdateError("戻し先のコミットがこのチェックアウトにありません")
            save({"phase": "running", "step": "waiting_for_chat", "old_sha": old,
                  "target_sha": target_sha})
            gate.enter_context(_wait_for_chat())
            _check_checkout_unchanged(old)
            backup = _state_path().parent / ("backup-" + str(int(time.time())))
            backup.mkdir(parents=True, mode=0o700, exist_ok=False)
            _cmd(host.backup_command(REPO_ROOT, backup), timeout=300)
            _check_checkout_unchanged(old)
            _git("reset", "--hard", target_sha, timeout=60)
            moved = True
            save({"phase": "running", "step": "build", "old_sha": old, "target_sha": target_sha})
            _prepare()
            save({"phase": "running", "step": "restart", "old_sha": old, "target_sha": target_sha})
            _restart_web()
            _health_check()
            save({"phase": "succeeded", "old_sha": old, "new_sha": target_sha, "finished_at": int(time.time())})
        except Exception as exc:
            error = str(exc) if isinstance(exc, SelfUpdateError) else "戻しに失敗しました"
            if moved:
                try:
                    if old and not _git("status", "--porcelain", "--untracked-files=no"):
                        _git("reset", "--hard", old, timeout=60)
                        _prepare()
                        _restart_web(confirm=False)
                        _health_check()
                    else:
                        error += "。作業ツリーが変更されているため手動復旧が必要です"
                except Exception:
                    error += "。自動で元の版へ戻せませんでした"
            save({"phase": "failed", "error": error, "old_sha": old, "target_sha": target_sha, "finished_at": int(time.time())})
            raise


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--rollback":
        rollback(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--apply":
        apply(sys.argv[2])
    else:
        raise SystemExit("Usage: python -m app.maintenance.self_update --apply|--rollback COMMIT_SHA")
