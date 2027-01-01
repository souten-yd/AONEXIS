"""Explicit, isolated Project Maya-S add-on; never downloads weights on install.

Only the official mw00/project-maya GitHub Release is a source for managed code.
All commands have server-side fixed arguments. The 96.5 GB GGUF is downloaded
ONLY by an independent authenticated prepare-model action.
"""
from __future__ import annotations

import asyncio
import fcntl
import contextlib
from contextlib import contextmanager
from functools import partial, wraps
import json
import logging
import os
import stat
import platform
import re
import socket
import shutil
import subprocess
import time
import sys
import tempfile
from pathlib import Path

from app.config import data_dir
from app.features.part_env import part_env
from app.platforms import host
from app.web_collector import egress, github_api

logger = logging.getLogger(__name__)

_REPO = "https://github.com/mw00/project-maya.git"
_RELEASE = "https://api.github.com/repos/mw00/project-maya/releases/latest"
_RELEASES = "https://api.github.com/repos/mw00/project-maya/releases?per_page=30"
_TAG = re.compile(r"^v[0-9]+[.][0-9]+[.][0-9]+$")
# AONEXIS が扱える系統。v2 は、準備の手順・一覧・設定の形・モデルの持ち方が別物で、v1 で登録したモデルは起動しない
# （2027-01-01: 自動更新が v1.2.48 から v2.0.1 へ上げ、登録済みの 3 つとも動かなくなった）。系統が変わる版は、対応してから入れる。
_MAJOR = 1
_UNIT = "control-deck-maya-s.service"
_ALIAS = "maya-s"
ALIAS = _ALIAS
# Settings that only change ControlDeck's lifecycle handling, not Maya's config:
# they may be changed while the model runs (as llama.cpp's idle_exclude can).
LIFECYCLE_KEYS = ("on_demand_start", "idle_exclude", "auto_start")
_PORT = 8099
_MODEL = "glm-maya-s"
# Maya rejects prompt + max_tokens + 8 > context (its CTX_SLACK, as strata --serve).
CONTEXT_SLACK = 8
# Model bytes are separate from code and deliberately never removed by uninstall.

class MayaError(RuntimeError):
    pass


def root() -> Path:
    return data_dir().resolve() / "runtimes" / "maya-s"


def source() -> Path:
    return root() / "engine"


def entrypoint() -> Path:
    return source() / "maya.sh"


def models_dir() -> Path:
    return data_dir().resolve() / "models" / "maya-s"


def _marker() -> Path:
    return root() / "managed.json"


def _ensure_alias_port_available() -> None:
    from app.models_mgmt import local_llm
    other = local_llm.alias_taken_by_other_runtime(_ALIAS, "maya-s")
    if other:
        raise MayaError(f"別のランタイム({other})がMaya-Sのモデル名を使用しています")
    other = local_llm.port_taken_by_other_runtime(_PORT, "maya-s")
    if other:
        raise MayaError(f"別のランタイム({other})がMaya-SのAPIポートを使用しています")


def _port_busy(port: int = _PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
        conn.settimeout(0.5)
        return conn.connect_ex(("127.0.0.1", port)) == 0


def _prepared_marker() -> Path:
    return root() / "model-prepared.json"


def _find_config() -> Path | None:
    # Configs of the models registered beside it (instances.json) are never the first model's,
    # even when their name also says "maya-s" (MiniMax's Maya-S: maya-maya-s-hip.json).
    others = {str(row.get("config") or "") for row in _registry()}
    files = [p for p in source().glob("maya-*-hip.json")
             if re.search(r"maya-s(?![a-z0-9])", p.name.lower()) and p.name not in others]
    return files[0] if len(files) == 1 and files[0].is_file() and not files[0].is_symlink() else None


def _config() -> Path | None:
    # A partial/failed download may leave a config file; never treat it as ready.
    if not installed() or not _prepared_marker().is_file() or _prepared_marker().is_symlink():
        return None
    try:
        prepared = json.loads(_prepared_marker().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(prepared, dict) or prepared.get("model") != _MODEL:
        return None
    return _find_config()


class MayaBusy(MayaError):
    """別の操作がロックを持っている（待てば終わる）。ほかの MayaError は、待っても直らない。"""


@contextmanager
def _operation_lock(*, strict: bool = True):
    """strict=False は、途中で終わった更新を戻せなくても進む操作（止める・消す）。戻せないせいで、止めることまでできなくしない。"""
    directory = root()
    if directory.is_symlink():
        raise MayaError("管理ディレクトリがシンボリックリンクです")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "operation.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise MayaError("Maya操作の安全なロックを作成できません") from exc
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MayaBusy("Maya-Sの別の操作が実行中です") from exc
        # 更新は始めから終わりまでこのロックを持つ。取れたのに控えが残っていれば、更新の途中で本体が落ちている
        try:
            if _restore_previous():
                logger.warning("途中で終わっていた Maya の更新を、更新の前の姿へ戻しました")
        except (MayaError, OSError) as exc:
            logger.warning("途中で終わった Maya の更新を、元へ戻せませんでした: %s", exc)
            if strict:
                raise MayaError("途中で終わった更新を元へ戻せません。空き容量を確かめて、もう一度試してください。"
                                "直らなければ、Maya を削除して入れ直してください（モデルのファイルは残ります）") from exc
        yield
    finally:
        os.close(descriptor)


def _serialized(fn=None, *, strict: bool = True):
    if fn is None:
        return partial(_serialized, strict=strict)

    @wraps(fn)
    def call(*args, **kwargs):
        if os.geteuid() == 0:
            raise MayaError("Maya-Sの管理操作はrootで実行できません")
        with _operation_lock(strict=strict):
            return fn(*args, **kwargs)
    return call


def available() -> bool:
    return sys.platform == "linux" and platform.machine().lower() in ("x86_64", "amd64")


# DeepSeek 系の pack が使う tokenizers。Maya のエンジンの venv（<engine>/.venv）へ入れる。
# 以前は「手で pip install してください」と案内するだけだった（2026-11-23 利用者「追加で入れないといけないものは
# 機能と拡張に導入ボタンを」）。導入・更新（Maya-S の機能のボタン）の中で、venv ができていれば入れる。
TOKENIZERS_PACKAGE = "tokenizers==0.23.3"


def _venv_python() -> Path:
    return source() / ".venv" / "bin" / "python"


def tokenizers_installed() -> bool:
    python = _venv_python()
    if not python.is_file():
        return False
    try:
        return subprocess.run([str(python), "-I", "-c", "import tokenizers"], capture_output=True, timeout=60,
                              check=False, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ensure_tokenizers() -> bool:
    """エンジンの venv に tokenizers が無ければ入れる。venv が無い（エンジン未構築）なら何もしない。入ったら True。"""
    python = _venv_python()
    if not python.is_file() or tokenizers_installed():
        return tokenizers_installed()
    result = subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", TOKENIZERS_PACKAGE],
                            capture_output=True, text=True, timeout=900, check=False, stdin=subprocess.DEVNULL, env=part_env())
    return result.returncode == 0 and tokenizers_installed()


def installed() -> bool:
    return (_marker().is_file() and not _marker().is_symlink()
            and entrypoint().is_file() and not source().is_symlink()
            and not entrypoint().is_symlink())


def _exec(argv: list[str], *, cwd: Path | None = None, timeout: int = 120,
          check: bool = True) -> subprocess.CompletedProcess:
    env = part_env(MAYA_UPDATE_CHECK="0")
    # The image encoder's CMake guesses the ROCm root from the first clang it finds
    # (/opt/rocm-*/core-*, which has no hip-lang package) and stops configuring; the
    # engine build already uses /opt/rocm, so point the encoder at the same one.
    rocm = Path("/opt/rocm").resolve()
    if "ROCM_PATH" not in env and (rocm / "lib/cmake/hip-lang/hip-lang-config.cmake").is_file():
        env["ROCM_PATH"] = str(rocm)
    # Long-running setup can print gigabytes of progress over many hours.
    # Never accumulate an unbounded subprocess pipe in ControlDeck memory.
    long_run = timeout > 300
    try:
        result = subprocess.run(
            argv, cwd=cwd or root(), env=env, check=False,
            stdout=subprocess.DEVNULL if long_run else subprocess.PIPE,
            stderr=subprocess.DEVNULL if long_run else subprocess.PIPE,
            text=True, timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MayaError("Maya操作を実行できないか、タイムアウトしました") from exc
    if check and result.returncode:
        # Maya itself writes maya-setup.log within the engine folder.
        # Do not include arbitrary upstream output; it may contain secrets.
        raise MayaError(f"Maya操作が失敗しました（exit {result.returncode}）。maya-setup.logを確認してください")
    return result


def _latest_release() -> str:
    """AONEXIS が扱える系統（_MAJOR）の、いちばん新しい正式な版。"""
    meta = _github(_RELEASE)
    tag = meta.get("tag_name") if isinstance(meta, dict) else None
    if not isinstance(tag, str) or not _TAG.fullmatch(tag):
        raise MayaError("Project Mayaのリリースタグが不正です")
    if meta.get("draft") or meta.get("prerelease"):
        raise MayaError("プレリリースは導入できません")
    if _version(tag)[0] == _MAJOR:
        return tag
    rows = _github(_RELEASES)
    usable = [str(row["tag_name"]) for row in (rows if isinstance(rows, list) else [])
              if isinstance(row, dict) and _TAG.fullmatch(str(row.get("tag_name") or ""))
              and not row.get("draft") and not row.get("prerelease") and _version(str(row["tag_name"]))[0] == _MAJOR]
    if not usable:
        raise MayaError(f"AONEXISが扱える Maya v{_MAJOR} 系の版が見つかりません（最新は {tag}）")
    return max(usable, key=_version)


def _version(tag: str) -> tuple[int, ...]:
    return tuple(map(int, tag.lstrip("v").split(".")))


def _github(url: str) -> object:
    try:   # 取得先は GitHub API だけ（egress の固定ホストの取得）
        return json.loads(github_api.get_sync(
            url, hosts=egress.GITHUB_API, limit=2_000_000,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ControlDeck-Maya-S"}))
    except (OSError, ValueError, egress.EgressRejected) as exc:
        raise MayaError("Project MayaのGitHub Releaseを取得できません" + (f"（{github_api.note(exc)}）" if github_api.note(exc) else "")) from exc


def _running(alias: str = _ALIAS) -> bool:
    return _exec(["systemctl", "--user", "is-active", _unit(alias)], timeout=15,
                 check=False).stdout.strip() == "active"


def _any_running() -> bool:
    return _running(_ALIAS) or any(_running(row["alias"]) for row in _registry())


def _build_dir() -> Path:
    # Upstream setup compiles the HIP engine here and its config points at it.
    return source() / "build-hip"


def _built(tag: str) -> bool:
    if not (_build_dir() / "maya").is_file():
        return False
    marker = root() / "build-version"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == tag:
        return True
    # Built by the upstream setup during model preparation or update.
    return (_build_dir() / "MAYA-BUILD.json").is_file()


def runtime_status() -> dict:
    state = installed()
    tag = ""
    if state:
        try:
            item = json.loads(_marker().read_text(encoding="utf-8"))
            tag = str(item.get("tag") or "") if isinstance(item, dict) else ""
        except (OSError, ValueError):
            pass
    config = _config() if state else None
    return {
        "installed": state,
        "available": available() or state,
        "version": tag,
        "configured": bool(config),
        "built": _built(tag) if state else False,
        "settings": get_settings(),
        "running": _running() if config else False,
        "entrypoint": str(entrypoint()) if state else "",
        "models_dir": str(models_dir()),
        "error": "" if available() else "Linux x86_64のみ管理導入対応",
        "warning": "Maya-Sは約96.5GB。モデル取得は別操作で明示的に承認するまで実行しません。ROCm 7以降・R9700 HIPが必要です。",
    }


@_serialized
def _install() -> dict:
    if not available() or os.geteuid() == 0:
        raise MayaError("Linux x86_64の非rootユーザーで導入してください")
    if installed():
        raise MayaError("Maya-Sは導入済みです。更新操作を使ってください")
    target = root()
    if target.is_symlink() or source().is_symlink():
        raise MayaError("管理ディレクトリがシンボリックリンクです")
    target.mkdir(parents=True, exist_ok=True)
    if source().exists():
        raise MayaError("既存のMayaディレクトリがあります。自動上書きしません")
    tag = _latest_release()
    with tempfile.TemporaryDirectory(dir=target, prefix="maya-install-") as temporary:
        staged = Path(temporary) / "engine"
        _exec(["git", "-c", "core.hooksPath=/dev/null", "clone", "--depth", "1",
               "--single-branch", "--branch", tag, _REPO, str(staged)], cwd=target, timeout=600)
        if not (staged / "maya.sh").is_file():
            raise MayaError("公式Mayaの起動スクリプトが存在しません")
        # Do not invoke setup at this point; upstream setup may download 96.5 GB.
        staged.rename(source())
    _marker().write_text(json.dumps({"source": _REPO, "tag": tag}), encoding="utf-8")
    return runtime_status()


async def install_stream(job=None) -> dict:
    if job:
        job.set_progress("Project Mayaの正式Releaseコードを取得中。モデルはダウンロードしません", 0, 1)
    return await asyncio.to_thread(_install)


# 更新の前の姿。コードだけを戻しても、作り直した実行ファイル・設定・登録は新しい版のまま残るので、まとめて控える。
_KEPT_ROOT = ("instances.json", "model-prepared.json", "settings.json", "managed.json", "build-version")
_KEPT_ENGINE = ("maya-*.json", "run-maya-*.sh")


def _previous() -> Path:
    return root() / "previous"


def _clear_git_locks() -> None:
    """途中で止められた git が残したロックを消す（残っていると、以後の git が全部失敗する）。
    管理ディレクトリの git は、ここのロックの中でしか動かさないので、持ち主はもう居ない。Lock held by the caller."""
    for name in ("index.lock", "HEAD.lock", "shallow.lock"):
        (source() / ".git" / name).unlink(missing_ok=True)


def _keep_previous(commit: str) -> None:
    """更新の前の姿を控える。commit のファイルは最後に書く（それがあれば、控えは完全）。"""
    kept = _previous()
    shutil.rmtree(kept, ignore_errors=True)
    (kept / "engine").mkdir(parents=True, mode=0o700)
    for name in _KEPT_ROOT:
        if (root() / name).is_file():
            shutil.copy2(root() / name, kept / name)
    for path in (p for pattern in _KEPT_ENGINE for p in source().glob(pattern)):
        if path.is_file() and not path.is_symlink():
            shutil.copy2(path, kept / "engine" / path.name)
    if _build_dir().is_dir():
        shutil.copytree(_build_dir(), kept / "build-hip", symlinks=True)
    os.sync()                              # 電源が落ちても、commit があるのに中身が無い控えを残さない
    with open(kept / "commit.part", "w", encoding="utf-8") as file:
        file.write(commit)
        file.flush()
        os.fsync(file.fileno())
    os.replace(kept / "commit.part", kept / "commit")


def _drop_previous() -> None:
    """控えを捨てる。途中で終わった更新は、登録の一覧からモデルを外したままのことがあるので、一覧だけは控えの物へ戻す
    （重みは残っているので、入れ直せばまた使える）。Lock held by the caller."""
    kept = _previous()
    if (kept / "commit").is_file() and (kept / "instances.json").is_file():
        shutil.copy2(kept / "instances.json", root() / "instances.json")
    shutil.rmtree(kept, ignore_errors=True)


def _restore_previous() -> bool:
    """完全な控えがあれば、更新の前の姿へ戻す。Lock held by the caller."""
    kept = _previous()
    if not (kept / "commit").is_file():
        return False
    commit = (kept / "commit").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return False                       # 控えが完全になる前に切れた = 更新はまだ何も変えていない
    if not source().exists():              # 削除の途中で切れた。戻す先のコードはもう無いので、登録だけを戻す
        _drop_previous()
        return False
    _clear_git_locks()
    _exec(["git", "checkout", "--force", "--detach", commit], cwd=source(), timeout=600)
    for name in _KEPT_ROOT:
        if (kept / name).is_file():
            shutil.copy2(kept / name, root() / name)
        else:
            (root() / name).unlink(missing_ok=True)
    for path in (p for pattern in _KEPT_ENGINE for p in source().glob(pattern)):
        if not (kept / "engine" / path.name).is_file():
            path.unlink()
    for path in (kept / "engine").iterdir():
        shutil.copy2(path, source() / path.name)
    if (kept / "build-hip").is_dir():
        shutil.rmtree(_build_dir(), ignore_errors=True)
        (kept / "build-hip").rename(_build_dir())
    (kept / "commit").unlink()
    shutil.rmtree(kept, ignore_errors=True)
    return True


def _refused() -> dict:
    """前に入れて、登録済みのモデルを準備できなかった版。毎日の自動更新は、次の版が出るまで飛ばす（人が押せば試す）。"""
    try:
        value = json.loads((root() / "refused.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


@_serialized
def _update() -> dict:
    """更新し、登録済みのモデルも新しい版に合わせて準備し直す（ダウンロードはしない）。途中のどこで失敗しても、
    準備し直せないモデルが 1 つでもあっても、更新の前の姿へ戻す: 動いていたモデルを、更新のせいで動かなくしない。
    全部を 1 つのロックの中で行う（間にモデルの起動や登録を挟ませない）。"""
    if not installed():
        raise MayaError("管理導入したMaya-Sがありません")
    if _any_running():
        raise MayaError("Mayaを停止してから更新してください")
    tag = _latest_release()
    current = runtime_status()["version"]
    if current == tag:
        ensure_tokenizers()   # 版が同じでも、足りない tokenizers は入れる（更新ボタンが直す入口）
        refreshed, broken = _refresh_all()
        if broken:
            raise MayaError(f"登録済みのモデルを準備し直せませんでした: {broken}")
        return {**runtime_status(), "refreshed": refreshed}
    _clear_git_locks()
    # Source stays in place so generated local configs are retained. Never reset dirty code.
    if _exec(["git", "status", "--porcelain", "--untracked-files=no"],
             cwd=source()).stdout.strip():
        raise MayaError("Mayaのソースに未コミット変更があります。更新しません")
    previous_commit = _exec(["git", "rev-parse", "HEAD"], cwd=source()).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", previous_commit):
        raise MayaError("更新前のコミットを確認できません")
    _exec(["git", "fetch", "--depth", "1", "origin", "tag", tag], cwd=source(), timeout=600)
    try:
        _keep_previous(previous_commit)
    except OSError as exc:
        shutil.rmtree(_previous(), ignore_errors=True)
        raise MayaError("更新の前の姿を控えられないので、更新しません（空き容量を確かめてください）") from exc
    try:
        _switch(tag)
        refreshed, broken = _refresh_all()
        if broken:
            raise MayaError(f"登録済みのモデル（{broken}）を準備できません")
    except Exception as exc:  # noqa: BLE001 - 何で失敗しても、動いていた姿へ戻す
        logger.warning("Maya を %s へ更新できませんでした: %s", tag, exc)
        try:
            _restore_previous()
        except (MayaError, OSError) as failed:
            raise MayaError(f"{tag} への更新に失敗し、{current} へも戻せませんでした（{failed}）。"
                            "次の操作で、もう一度戻します") from exc
        reason = str(exc) if isinstance(exc, MayaError) else f"{exc.__class__.__name__}"
        (root() / "refused.json").write_text(json.dumps({"tag": tag, "reason": reason}, ensure_ascii=False), encoding="utf-8")
        raise MayaError(f"{tag} へ更新できなかったので、{current} へ戻しました: {reason}") from exc
    (_previous() / "commit").unlink()      # 先に「完全な控え」でなくす（消す途中で落ちても、戻さない）
    shutil.rmtree(_previous(), ignore_errors=True)
    (root() / "refused.json").unlink(missing_ok=True)
    return {**runtime_status(), "refreshed": refreshed}


def _switch(tag: str) -> None:
    """コードを tag にし、最初のモデル（maya-s）を準備し直して、版を記録する。"""
    keep_env = _config_env()
    _exec(["git", "checkout", "--detach", tag], cwd=source(), timeout=600)
    if _config() is not None:
        # Rebuild the managed engine explicitly, not during ControlDeck startup.
        # Upstream --yes never downloads weights unless --download-model is present;
        # it does fetch the 1.14 GB image encoder once (pictures are on).
        gpu = 0
        try:
            gpu = int(json.loads(_prepared_marker().read_text(encoding="utf-8")).get("gpu_index", 0))
        except (ValueError, OSError, AttributeError):
            pass
        _exec(["bash", str(entrypoint()), "--setup", "--backend", "hip",
               "--gpu", str(gpu), "--model", _MODEL, "--context", "8192",
               "--yes", "--plain", "--no-start",
               "--models-dir", str(models_dir()), "--port", str(_PORT),
               "--host", "127.0.0.1"], cwd=source(), timeout=3*3600)
    _enable_fit_max_tokens(keep_env)
    ensure_tokenizers()
    _marker().write_text(json.dumps({"source": _REPO, "tag": tag}), encoding="utf-8")


def _refresh_all() -> tuple[list[dict], str]:
    """登録済みのモデルの準備し直しの結果と、できなかったモデルの名前。"""
    refreshed = _refresh_registered()
    return refreshed, "、".join(row["alias"] for row in refreshed if row["status"] == "failed")


async def update_stream(job=None) -> dict:
    if job:
        job.set_progress("Project Maya正式Releaseへ更新中。モデルは再取得しません", 0, 1)
    return await asyncio.to_thread(_update)


async def available_update() -> dict:
    current = (await asyncio.to_thread(runtime_status))["version"]
    try:
        latest = await asyncio.to_thread(_latest_release)
        # 扱えない系統が入っている機械では、扱える系統へ戻すことも「更新」として出す
        newer = bool(current and _TAG.fullmatch(current)
                     and (_version(current)[0] != _MAJOR or _version(latest) > _version(current)))
        refused = await asyncio.to_thread(_refused)
        return {"installed_tag": current, "latest_tag": latest, "update_available": newer,
                "published_at": "", "error": "",
                "held": str(refused.get("reason") or "前に失敗した版です") if newer and refused.get("tag") == latest else ""}
    except MayaError as exc:
        return {"installed_tag": current, "latest_tag": "",
                "update_available": False, "published_at": "", "error": str(exc)}


def _config_env() -> dict:
    """The engine env of the current config (tuning such as MAYA_GLM_PCIE_SHARE lives there)."""
    config = _find_config()
    try:
        env = json.loads(config.read_text(encoding="utf-8")).get("env") if config else None
    except (OSError, ValueError):
        return {}
    return dict(env) if isinstance(env, dict) else {}


def _enable_fit_max_tokens(keep_env: dict | None = None) -> None:
    """Let Maya clamp an oversized output cap itself (clients size it for llama.cpp).

    `keep_env`: the env before a (re)setup. The setup writes its own env again and drops
    keys it does not know (measured tuning); those come back, the setup's values win.
    """
    config = _find_config()
    if config is None:
        return
    cfg = json.loads(config.read_text(encoding="utf-8"))
    # A (re)setup writes the card's defaults; put back what ControlDeck manages.
    effort = str(get_settings().get("reasoning_effort") or "high")
    env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
    missing = {k: v for k, v in (keep_env or {}).items() if k not in env}
    if cfg.get("fit_max_tokens") is not True or cfg.get("reasoning_effort") != effort or missing:
        cfg["fit_max_tokens"] = True
        cfg["reasoning_effort"] = effort
        if missing:
            cfg["env"] = {**env, **missing}
        config.write_text(json.dumps(cfg, indent=1), encoding="utf-8")


@_serialized
def _download_dir(target: str = "") -> Path:
    """ダウンロードの保存先。指定が無ければ既定の置き場（data/models/maya-s）。

    指定はファイル操作と同じ検証（許可された場所の中だけ）を通し、既存のフォルダに限る。
    """
    if not target:
        return models_dir()
    from app.files.service import resolve

    try:
        path = resolve(target)
    except Exception as exc:  # noqa: BLE001 - 許可外・存在しないパスは同じ扱い
        raise MayaError("保存先のフォルダを使えません") from exc
    if not path.is_dir() or path.is_symlink():
        raise MayaError("保存先は既存のフォルダを選んでください")
    if not os.access(path, os.W_OK):
        raise MayaError("保存先のフォルダに書き込めません")
    return path


def _prepare_model(*, gpu_index: int = 0, download_dir: str = "") -> dict:
    if not 0 <= gpu_index <= 15:
        raise MayaError("GPU番号が範囲外です")
    if not installed():
        raise MayaError("先にMaya-Sランタイムを導入してください")
    if _any_running():
        raise MayaError("モデル準備の前にMayaを停止してください")
    if _config() is not None:
        raise MayaError("Maya-Sはセットアップ済みです。再設定は手動で行ってください")
    if os.geteuid() == 0:
        raise MayaError("root実行は禁止されています")
    _ensure_alias_port_available()
    target = _download_dir(download_dir)
    target.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target).free < 110 * 1000**3:
        raise MayaError(f"保存先（{target}）に約110GB以上の空き領域が必要です")
    _exec(["bash", str(entrypoint()), "--backend", "hip", "--gpu", str(gpu_index),
           "--model", _MODEL, "--context", "8192",
           "--yes", "--plain", "--download-model", "--no-start",
           "--models-dir", str(target), "--port", str(_PORT), "--host", "127.0.0.1"],
          cwd=source(), timeout=8*3600)
    if _find_config() is None:
        raise MayaError("セットアップは終了しましたがHIP設定を確認できません")
    _enable_fit_max_tokens()
    ensure_tokenizers()
    _prepared_marker().write_text(json.dumps({
        "model": _MODEL, "gpu_index": gpu_index, "port": _PORT
    }), encoding="utf-8")
    return runtime_status()


async def prepare_model_stream(job=None, *, gpu_index: int = 0, download_dir: str = "") -> dict:
    if job:
        job.set_progress("約96.5GBのMaya-Sを取得・検証、HIPエンジンを準備中", 0, 1)
    return await asyncio.to_thread(_prepare_model, gpu_index=gpu_index, download_dir=download_dir)


# ---- instances: the first model (alias maya-s, port 8099, its settings) and the ones registered
# beside it (instances.json). One Maya model holds the card at a time.

FAMILY_LABEL = {"glm": "GLM-5.3-Flash", "deepseek": "DeepSeek-V4.1-Flash", "minimax": "MiniMax-M3.1-Flash",
                "hy4": "Hy4-Flash", "qwen": "Qwen-3.8-Flash-Next", "ik2": "Inkling 2", "ling": "Ling-3.2-air",
                "qwen4moe": "Qwen4-35B-A3B", "nemochonk": "Mistral 5 Nano"}
_PORTS = range(8100, 8140)
_CONFIG_NAME = re.compile(r"^maya-[a-z0-9._-]{1,120}\.json$")
_NEW_ALIAS = re.compile(r"^maya-(glm|deepseek|minimax|hy4|qwen|ik2|ling|qwen4moe|nemochonk)-[a-z0-9-]{1,40}$")


def _registry_path() -> Path:
    return root() / "instances.json"


def _registry() -> list[dict]:
    path = _registry_path()
    if not path.is_file() or path.is_symlink():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict) and _NEW_ALIAS.fullmatch(str(row.get("alias") or ""))
            and _CONFIG_NAME.fullmatch(str(row.get("config") or ""))] if isinstance(rows, list) else []


def _save_registry(rows: list[dict]) -> None:
    path = _registry_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    clear_catalog_cache()                    # 登録・削除のあとは目録の「登録済み」が変わる


def _unit(alias: str) -> str:
    return _UNIT if alias == _ALIAS else f"control-deck-{alias}.service"


def _record(alias: str) -> dict | None:
    """An instance's identity: alias, port, engine config, labels. None if not ready to run."""
    if alias == _ALIAS:
        config = _config()
        if config is None:
            return None
        return {"alias": _ALIAS, "port": _PORT, "config": config, "family": "glm", "tier": "Maya-S",
                "model_label": "glm-5.3-flash · maya-s", "legacy": True}
    row = next((r for r in _registry() if r["alias"] == alias), None)
    if row is None or not installed():
        return None
    config = source() / row["config"]
    if not config.is_file() or config.is_symlink():
        return None
    return {**row, "config": config, "legacy": False}


def _records() -> list[dict]:
    rows = [_record(_ALIAS)] + [_record(r["alias"]) for r in _registry()]
    return [row for row in rows if row is not None]


def display_name(record: dict) -> str:
    family = str(record.get("family"))
    label = FAMILY_LABEL.get(family, family)
    if family == "deepseek":
        label += "-1214" if str(record.get("setup_id")).startswith("deepseek-1214-") else "-1017"
    return f"{label} · {record.get('tier')}"


def _apply_vram_margin(record: dict) -> Path:
    """Keep the native config identity and remember the model's original reserve."""
    from app.models_mgmt.runtime_policy import with_margin_arg

    path = Path(record["config"])
    cfg = json.loads(path.read_text(encoding="utf-8"))
    family = record.get("family", "glm")
    # 各エンジンが受け取る余白の引数（Maya v1.1.73 の set_vram_reserve と同じ）: GLM/Qwen は MiB、DeepSeek は
    # MiB、MiniMax は GiB、Hy4 は GB（10^9 バイト）— どちらもフラグは --reserve-gb で単位が違う。
    if family == "ik2":
        return path          # Inkling 2（maya-ik2）のエンジンには VRAM の余白の設定が無い（set_vram_reserve が None を返す系列）
    flag = {"deepseek": "--reserve-mib", "minimax": "--reserve-gb", "hy4": "--reserve-gb", "ling": "--reserve-gb",
            "nemochonk": "--reserve-gb"}.get(
        family, "--vram-reserve-mib")
    args = list(cfg.get("args") or [])

    def reserve_value(values: list[str]) -> str | None:
        reserves: list[str] = []
        for index, arg in enumerate(values):
            if arg.startswith(flag + "="):
                reserves.append(arg.split("=", 1)[1])
            if arg == flag:
                if index + 1 >= len(values):
                    raise ValueError(f"{flag} の値がありません")
                reserves.append(values[index + 1])
        return max(reserves, key=float) if reserves else None

    original = reserve_value(args)
    managed = cfg.get("control_deck_vram_margin") or {}
    if managed.get("flag") == flag and original == managed.get("applied"):
        # Undo only our previous reserve; keep any other changes from the native UI.
        original = managed.get("original")
        restored: list[str] = []
        index = 0
        while index < len(args):
            if args[index] == flag:
                index += 2
            elif args[index].startswith(flag + "="):
                index += 1
            else:
                restored.append(args[index])
                index += 1
        args = restored + ([flag, original] if original is not None else [])
    cfg["args"] = with_margin_arg(args, flag, gib=family in ("minimax", "ling", "nemochonk"), gb10=family == "hy4")
    cfg["control_deck_vram_margin"] = {"flag": flag, "original": original, "applied": cfg["args"][-1]}
    temp = path.with_suffix(".tmp")
    temp.touch(mode=0o600, exist_ok=True)
    temp.chmod(0o600)
    temp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
    return path


@_serialized
def start_instance(alias: str = _ALIAS) -> tuple[bool, str]:
    record = _record(alias)
    if record is None:
        return False, "明示的なMayaモデル準備が必要です"
    if _running(alias):
        return True, ""
    from app.models_mgmt import large_model_lifecycle, vram_gate
    _stopped.discard(alias)
    vram_gate.clear_problem(alias)         # 前の回の理由を、この回の結果として出さない
    try:
        if record["legacy"]:
            _ensure_alias_port_available()
        # One Maya model fills the card: stop the other one first.
        for other in _records():
            if other["alias"] != alias and _running(other["alias"]):
                _stopped.add(other["alias"])
                _exec(["systemctl", "--user", "stop", _unit(other["alias"])], timeout=600)
        if _port_busy(record["port"]):
            raise MayaError(f"127.0.0.1:{record['port']}が別のサーバーに使用されています")
        launch_config = _apply_vram_margin(record)
        # MAYA_NO_OPEN: Maya は DISPLAY のある機械で動くと、準備ができたらブラウザでページを開く（maya.py の --open）。
        # ControlDeck が裏で起動する Maya は画面を持たないので開かせない（2026-12-19 利用者「デスクトップでブラウザが開くのを止めて」）
        _exec(["systemd-run", "--user", "--collect", "--unit",
               _unit(alias).removesuffix(".service"), "--working-directory", str(source()),
               "--setenv=MAYA_NO_OPEN=1", "bash", str(entrypoint()), "--config", str(launch_config), "--port",
               str(record["port"]), "--host", "127.0.0.1"], cwd=source(), timeout=45)
    except (MayaError, OSError, ValueError) as exc:
        return False, str(exc)
    large_model_lifecycle.mark_used(large_model_lifecycle.MAYA, alias)
    large_model_lifecycle.follow_selection(large_model_lifecycle.MAYA)
    return True, ""


@_serialized(strict=False)
def stop_instance(alias: str | None = None) -> tuple[bool, str]:
    """Stop one Maya model, or (no alias) whichever is running."""
    if alias is not None and alias != _ALIAS and not any(r["alias"] == alias for r in _registry()):
        return False, "Mayaのモデル名が不正です"
    try:
        for name in [alias] if alias is not None else [_ALIAS] + [r["alias"] for r in _registry()]:
            if _running(name):
                _stopped.add(name)
                _exec(["systemctl", "--user", "stop", _unit(name)], timeout=600)
        return True, ""
    except MayaError as exc:
        return False, str(exc)


async def health(alias: str = _ALIAS) -> dict:
    """Only accept our loopback instance; a launched unit is not a ready model."""
    record = await asyncio.to_thread(_record, alias)
    if record is None or not await asyncio.to_thread(_running, alias):
        return {"ok": False, "status_code": None}
    import httpx
    from app.http_tls import shared_ssl_context
    port = int(record["port"])
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), trust_env=False, timeout=5) as client:
            response = await client.get(f"http://127.0.0.1:{port}/health")
            if response.status_code != 200:
                return {"ok": False, "status_code": response.status_code}
            # Maya reports unloaded after an idle unload. Do not claim ready.
            state = response.json()
            if isinstance(state, dict) and state.get("model_loaded") is False and state.get("running") is False:
                # エンジンが設定のモデルを扱えず、モデルの無い待機画面だけを立てた。待っても載らない
                return {"ok": False, "status_code": 200, "failed": True}
            if not isinstance(state, dict) or state.get("status") != "ok" or state.get("unloaded") is True:
                return {"ok": False, "status_code": 200}
            # A port collision must never make an unrelated server look like our model.
            label = str(state.get("model_label") or "").strip().casefold()
            if record["legacy"]:
                if label != record["model_label"]:
                    return {"ok": False, "status_code": 200}
            elif label and str(record.get("tier") or "").casefold() not in label:
                return {"ok": False, "status_code": 200}
            models = await client.get(f"http://127.0.0.1:{port}/v1/models")
            if models.status_code != 200:
                return {"ok": False, "status_code": models.status_code}
            payload = models.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            loaded = any(
                isinstance(m, dict) and m.get("status", {}).get("value") == "loaded"
                for m in (data if isinstance(data, list) else [])
            )
            # 動いているエンジンが実際に画像を読めるか（設定ファイルではなく、起動したときに読み込んだもの）
            return {"ok": loaded, "status_code": 200, "images": state.get("images")}
    except (httpx.HTTPError, ValueError):
        return {"ok": False, "status_code": None}


async def prompt_room(messages: list, *, port: int = _PORT) -> tuple[int, int] | None:
    """(prompt tokens, context) counted by Maya's own chat template; None if unknown.

    Maya never truncates: prompt + max_tokens over its context is rejected with 400.
    """
    import httpx
    from app.http_tls import shared_ssl_context
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), trust_env=False, timeout=30) as client:
            response = await client.post(f"http://127.0.0.1:{port}/api/tokens",
                                         json={"messages": messages})
        if response.status_code != 200:
            return None
        counted = response.json()
        return int(counted["tokens"]), int(counted["max_context"]) - CONTEXT_SLACK
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


_stopped: set[str] = set()       # AONEXIS が止めたモデル。待っていた要求が「途中で落ちた」と言わないため


async def wait_ready(*, timeout_seconds: int = 900, alias: str = _ALIAS, started: bool = False) -> bool:
    """載るまで待つ。待っても載らないと分かったら、時間いっぱい待たずに終え、理由を残す（vram_gate.why。会話・通知に出る）。
    started = 呼び手が起動した（動いていなければ、もう落ちている）。そうでなければ、ほかの要求が起動するのを待つ。"""
    import time

    from app.models_mgmt import vram_gate

    deadline = time.monotonic() + timeout_seconds
    seen, gone = started, 0
    while time.monotonic() < deadline:
        state = await health(alias)
        if state["ok"]:
            vram_gate.clear_problem(alias)
            return True
        if state.get("failed"):
            vram_gate.record_problem(alias, f"Maya {await asyncio.to_thread(_version_now)} が、このモデルを読み込めませんでした。"
                                            "エンジンの版とモデルの形が合っていません")
            try:
                await asyncio.to_thread(stop_instance, alias)        # 待機画面だけの物を残さない（次の起動の邪魔になる）
            except MayaError:
                pass                      # ほかの操作の途中。人が止めるか、次の更新の前に止める
            return False
        if await asyncio.to_thread(_running, alias):
            seen, gone = True, 0
        else:
            gone += 1                     # 1 回だけの見間違いでは決めない
            if seen and gone >= 2:
                if alias not in _stopped:
                    vram_gate.record_problem(alias, f"Maya {await asyncio.to_thread(_version_now)} が、読み込みの途中で止まりました")
                return False
        await asyncio.sleep(3)
    if not seen and not vram_gate.why(alias, ""):       # 起動した側が書いた本当の理由を、上書きしない
        vram_gate.record_problem(alias, "Maya の別の操作（更新・登録など）が終わらず、起動できませんでした。終わってから、もう一度試してください")
    return False


def _version_now() -> str:
    return runtime_status()["version"] or "（版は不明）"


def _config_context(config: Path) -> int:
    try:
        args = json.loads(config.read_text(encoding="utf-8")).get("args") or []
        return int(args[args.index("--max-context") + 1])
    except (OSError, ValueError, IndexError, TypeError):
        return 0


def _ds4_pack_has_vision(cfg: dict) -> bool:
    """DeepSeek（maya-ds4）: pack に vision tower が入っているか（Maya の ds4_pack_has_vision と同じ見方: ds4.txt）。
    相対の --pack はエンジンの作業フォルダ（config の cwd、無ければ Maya のソース）から見る。"""
    pack = _flag(list(cfg.get("args") or []), "--pack")
    if not pack:
        return False
    path = Path(pack)
    if not path.is_absolute():
        path = Path(str(cfg.get("cwd") or source())) / path
    try:
        return any(line.startswith("vision.num_hidden_layers ") for line in
                   (path / "ds4.txt").read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return False


def _hy4_pack_has_vision(cfg: dict) -> bool:
    """Hy4-Flash（maya-hy4）: pack に vision tower が入っているか（Maya の hy4_pack_has_vision と同じ見方:
    hy4.txt の vision.dim）。相対の --pack はエンジンの作業フォルダから見る。"""
    pack = _flag(list(cfg.get("args") or []), "--pack")
    if not pack:
        return False
    path = Path(pack)
    if not path.is_absolute():
        path = Path(str(cfg.get("cwd") or source())) / path
    try:
        return any(line.startswith("vision.dim ") for line in
                    (path / "hy4.txt").read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return False


def _read_config(config: Path | str | None) -> dict:
    try:
        return json.loads(Path(config).read_text(encoding="utf-8")) if config else {}
    except (OSError, ValueError):
        return {}


def _config_vision(config: Path | None, family: str = "") -> bool:
    """Maya が画像を読めるか。GLM は config の "vision"（画像エンコーダー）で、DeepSeek（maya-ds4）と
    Hy4-Flash（maya-hy4）は pack に vision tower が入っていて `--vision off` でないとき（engine が tower を
    自分で動かす。Maya #416・write_config_hy4）。以前は GLM の見方だけで、DeepSeek は画像を読めても
    「読めない」扱いだった（2026-11-18）。"""
    try:
        cfg = json.loads(config.read_text(encoding="utf-8")) if config else {}
    except (OSError, ValueError):
        return False
    if isinstance(cfg.get("vision"), dict):
        return True
    args = list(cfg.get("args") or [])
    exe = Path(str(cfg.get("exe") or "")).name
    if family == "deepseek" or (not family and exe.startswith("maya-ds4")):
        return _flag(args, "--vision") != "off" and _ds4_pack_has_vision(cfg)
    if family == "hy4" or (not family and exe.startswith("maya-hy4")):
        return _flag(args, "--vision") != "off" and _hy4_pack_has_vision(cfg)
    return False


def get_instance(alias: str) -> dict:
    record = _record(alias)
    if record is None:
        raise KeyError(alias)
    if record["legacy"]:
        return {"alias": _ALIAS, "runtime": "maya-s", "role": "llm",
                "model": _MODEL, "port": _PORT,
                "base_url": f"http://127.0.0.1:{_PORT}/v1",
                "loaded": _running(), "model_path": get_settings()["model_path"],
                "ctx_size": get_settings()["context"],
                "configured": True, "n_parallel": 1, "vision": _vision_configured(),
                "family": "glm", "tier": "Maya-S", "display_name": display_name(record),
                "ablate": ablate_state(record["config"], "glm")}
    return {"alias": alias, "runtime": "maya-s", "role": "llm", "model": record["setup_id"],
            "port": int(record["port"]), "base_url": f"http://127.0.0.1:{record['port']}/v1",
            "loaded": _running(alias), "model_path": str(record.get("model_dir") or ""),
            "ctx_size": _config_context(record["config"]), "configured": True, "n_parallel": 1,
            "vision": _config_vision(record["config"], record["family"]), "family": record["family"], "tier": record["tier"],
            # 画像の部品はあるが設定で切にしている（ゲートウェイが断るときの案内に使う）
            "vision_switched_off": record["family"] == "deepseek" and not _config_vision(record["config"], record["family"])
            and _ds4_pack_has_vision(_read_config(record["config"])),
            "size_gb": record.get("size_gb"), "display_name": display_name(record),
            "update_available": bool(record.get("update_available")), "update_gb": record.get("update_gb") or 0,
            "setup_id": record["setup_id"], "folder": str(_row_folder(record) or ""),
            "ablate": ablate_state(record["config"], str(record["family"]), str(record["setup_id"]))}


# ---- 拒否の除去（refusal ablation・Maya 1.2.x の `ablate`） ----
# 方向のファイル（Maya の setup が固定の版で取る）をエンジンが読み込み、要求ごと・モデルの既定ごとに入／切できる。
# 設定の置き場所は Maya の Models 画面と同じ config の `ablate.default`（再起動なしで効くのはエンジン側。ControlDeck は
# 要求ごとに入／切を明示して送るので、稼働中でも切り替えがすぐ効く）。対応する系列はエンジンの ABLATE_FAMILIES と同じ。
_ABLATE_FAMILIES = ("deepseek", "minimax", "glm", "ik2", "qwen4moe", "nemochonk")
_ABLATE_QWEN4MOE_BACKENDS = ("cpu", "cuda", "hip", "intel", "sycl")


def _ablate_key(family: str, setup_id: str = "") -> str | None:
    # The installed Maya's catalogue supplies the actual repo, filename and pin. Do not substitute a direction
    # from another checkpoint (1214 vs 1017) or from Inkling Mini for an Inkling Small.
    if family == "deepseek":
        return "deepseek-1214" if setup_id.startswith("deepseek-1214-") else "deepseek"
    if family == "glm":
        return "glm-dsa" if setup_id.startswith("glm-dsa") else "glm"
    if family == "ik2" and not setup_id.startswith("inkling-2-mini"):
        return None
    return family if family in _ABLATE_FAMILIES else None


def _ablate_probe(key: str, candidate: Path | None = None) -> dict:
    python = source() / ".venv" / "bin" / "python"
    argv = [str(python), "-I", str(_PROBE), str(source()), "--ablate-direction", key]
    if candidate is not None:
        argv.append(str(candidate))
    try:
        result = subprocess.run(argv, cwd=source(), env=part_env(**_OFFLINE_ENV),
                                capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL)
        data = json.loads(result.stdout.strip().splitlines()[-1]) if result.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
        raise MayaError("Maya の方向ファイルの情報を読めません") from exc
    if not isinstance(data, dict) or not data or data.get("error"):
        raise MayaError("このモデル用の有効な方向ファイルを Maya で確認できません")
    return data


_ABLATE_MAX_BYTES = 1 << 20


def _fetch_ablate_direction(record: dict) -> dict:
    """Explicit toggle only: fetch one official small control-vector, not weights or setup.
    The source is the installed Maya's catalogue; pin the exact Hub commit and verify its bytes before publishing.
    """
    import hashlib
    from app.security import malware_scan
    from app.security.offline import ensure_external_allowed

    key = _ablate_key(str(record["family"]), str(record.get("setup_id") or _MODEL))
    if key is None:
        raise MayaError("このモデル用の方向ファイルは自動取得できません")
    info = _ablate_probe(key)
    repo, name, hub_name = (info.get(k) for k in ("repo", "name", "hub_name"))
    if (not isinstance(repo, str) or not re.fullmatch(r"peasantsmith/[A-Za-z0-9_.-]+", repo)
            or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+-refusal-direction[.]gguf", name)
            or not isinstance(hub_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+-refusal-direction[.](gguf|bin)", hub_name)):
        raise MayaError("Maya の公式方向ファイルの情報が不正です")

    directory = models_dir() / "refusal-directions"
    if (not directory.resolve().is_relative_to(data_dir().resolve()) or directory.is_symlink()
            or models_dir().is_symlink()):
        raise MayaError("方向ファイルの保存先が不正です")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = directory / name
    if dest.is_symlink():
        raise MayaError("方向ファイルの保存先がシンボリックリンクです")
    # A locally cached direction that passes Maya’s shape/checkpoint verifier is reusable.
    if dest.is_file() and 0 < dest.stat().st_size <= _ABLATE_MAX_BYTES:
        try:
            pin = info.get("pin")
            if pin and (dest.stat().st_size != pin[1] or hashlib.sha256(dest.read_bytes()).hexdigest() != pin[2]):
                raise MayaError("既存の方向ファイルが固定ハッシュと一致しません")
            checked = _ablate_probe(key, dest)
            return {"file": str(dest), **{k: v for k, v in checked.items() if v}}
        except MayaError:
            pass

    try:
        ensure_external_allowed("Hugging Face の方向ファイル取得（Maya）")
        pin = info.get("pin")
        revision = pin[0] if pin else "main"
        if revision != "main" and not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise MayaError("方向ファイルの revision が不正です")
        # Fetch metadata through the shared guarded HF route. Even if upstream has not pinned this
        # file yet, resolve main to a specific immutable revision and check its published object hash.
        meta = json.loads(egress.pinned_get_sync(
            f"https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true&securityStatus=true",
            hosts=egress.HF_HOSTS, limit=4 << 20, timeout=15))
        sha = meta.get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or (pin and sha != revision):
            raise MayaError("方向ファイルの固定 revision を確認できません")
        siblings = {f.get("rfilename"): f for f in meta.get("siblings") or []}
        remote = f"refusal-directions/{hub_name}"
        if not pin and remote not in siblings and hub_name in siblings:
            remote = hub_name
        entry = siblings.get(remote)
        if entry is None:
            raise MayaError("このモデル用の方向ファイルは公式リポジトリにまだありません")
        refuse, _caution = malware_scan.hf_security_problems(meta, [remote])
        if refuse:
            malware_scan.record_refused(f"hf:{repo}", refuse)
            raise MayaError("Hugging Face の安全性検査で取得を中止しました")
        size = pin[1] if pin else entry.get("size")
        digest = pin[2] if pin else (entry.get("lfs") or {}).get("sha256")
        if digest and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise MayaError("方向ファイルの公開ハッシュが不正です")
        blob = entry.get("blobId")
        if not isinstance(size, int) or not 0 < size <= _ABLATE_MAX_BYTES:
            raise MayaError("方向ファイルの容量が不正です")
        if not ((isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest))
                or (not pin and isinstance(blob, str) and re.fullmatch(r"[0-9a-f]{40}", blob))):
            raise MayaError("方向ファイルの公開ハッシュを確認できません")
        body = egress.pinned_get_sync(
            f"https://huggingface.co/{repo}/resolve/{sha}/{remote}", hosts=egress.HF_HOSTS,
            limit=size, timeout=20)
        actual = hashlib.sha256(body).hexdigest()
        matches = actual == digest if digest else hashlib.sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest() == blob
        if len(body) != size or not matches:
            raise MayaError("方向ファイルのサイズまたは公開ハッシュが一致しません")
        with tempfile.TemporaryDirectory(dir=directory, prefix=".ablate-") as temporary:
            staged = Path(temporary) / name
            staged.write_bytes(body)
            checked = _ablate_probe(key, staged)
            malware_scan.gate([(staged, actual)], source=f"maya:{record.get('setup_id', _MODEL)}:direction",
                              quarantine_root=directory / ".quarantine")
            os.replace(staged, dest)
        return {"file": str(dest), **{k: v for k, v in checked.items() if v}}
    except MayaError:
        raise
    except Exception as exc:  # noqa: BLE001 - keep the previous config on any retrieval/validation failure
        logger.warning("Maya 方向ファイルの取得に失敗しました (%s)", type(exc).__name__)
        raise MayaError("方向ファイルを取得できませんでした。通信とモデルの対応状況を確認し、もう一度試してください") from exc


def ablate_state(config: Path | str | None, family: str, setup_id: str = "") -> dict:
    """{available, supported, default, why}（supported=False は系列が対応しない: 画面はスイッチを出さない）: 画面と要求がこのモデルで拒否の除去を使えるか（エンジンの ablate_choice と同じ規則）。
    読むだけ。方向のファイルが無い・対応しない系列・条件に合わないときは available=False と理由を返す。"""
    cfg = _read_config(config)
    section = cfg.get("ablate") if isinstance(cfg.get("ablate"), dict) else {}
    default = section.get("default") is True or (cfg.get("sampling") or {}).get("ablate") is True
    args = [str(x) for x in cfg.get("args") or []]
    backend = str(cfg.get("backend") or "")
    if family not in _ABLATE_FAMILIES:
        return {"available": False, "supported": False, "default": False, "why": "このモデルの系列は拒否の除去に対応していません"}
    if family == "glm" and backend == "metal":
        return {"available": False, "supported": True, "default": False, "why": "Mac のエンジンでは使えません"}
    if family == "qwen4moe" and (backend or "cuda") not in _ABLATE_QWEN4MOE_BACKENDS:
        return {"available": False, "supported": True, "default": False, "why": "このバックエンドでは使えません（CPU・CUDA・HIP・SYCL で対応）"}
    if family == "minimax":
        tp = _flag(args, "--tp")
        if tp and tp.isdigit() and int(tp) > 0:
            return {"available": False, "supported": True, "default": False, "why": "テンソル並列（--tp）の分割では使えません"}
    file = section.get("file") or _flag(args, "--ablate")
    try:
        found = bool(file) and Path(str(file)).expanduser().is_file()
    except OSError:
        found = False
    if not found:
        can_fetch = _ablate_key(family, setup_id) is not None
        return {"available": False, "supported": True, "default": False, "can_fetch": can_fetch,
                "why": "方向のファイルがありません。" + ("入にすると公式のファイルを自動取得します" if can_fetch else "このモデルは自動取得に対応していません")}
    return {"available": True, "supported": True, "default": default, "why": ""}


@_serialized
def set_ablate_default(alias: str, on: bool) -> dict:
    """モデルの既定（要求が ablate を省いたときの値）を config の ablate.default へ書く。稼働中でも書ける
    （方向が読み込み済みなら要求ごとの明示で即時に効く）。未取得なら停止中に補助ファイルだけを取得する。"""
    record = _record(alias)
    if record is None:
        raise MayaError("登録したモデルが見つかりません")
    path = Path(record["config"])
    setup_id = str(record.get("setup_id") or _MODEL)
    state = ablate_state(path, str(record["family"]), setup_id)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if on and not state["available"]:
        if not state.get("can_fetch"):
            raise MayaError("拒否の除去を入にできません: " + state["why"])
        if _running(alias):
            raise MayaError("初回の取得はモデルの停止中に行ってください。稼働中のモデルは自動停止しません")
        try:
            direction = _fetch_ablate_direction(record)
        except OSError as exc:
            raise MayaError("方向ファイルの保存先を確認してください") from exc
        args = [str(x) for x in cfg.get("args") or []]
        # Match Maya's ablate_step: replacing a missing file must preserve the user's scale.
        previous = cfg.get("ablate")
        scale = previous.get("scale") if isinstance(previous, dict) else None
        if scale is None:
            scale = _flag(args, "--ablate-scale")
        cfg["ablate"] = direction
        for flag in ("--ablate", "--ablate-default", "--ablate-layer", "--ablate-scale"):
            _set_flag(args, flag, None)
        args += ["--ablate", direction["file"], "--ablate-default", "off"]
        if scale is not None:
            direction["scale"] = scale
            args += ["--ablate-scale", str(scale)]
        cfg["args"] = args
        if isinstance(cfg.get("installer"), dict):
            cfg["installer"]["ablate"] = "loaded"
    section = cfg.get("ablate") if isinstance(cfg.get("ablate"), dict) else None
    if on:
        if section is None:
            section = cfg["ablate"] = {"file": _flag([str(x) for x in cfg.get("args") or []], "--ablate")}
        section["default"] = True
    else:
        if section is not None:
            section.pop("default", None)
        if isinstance(cfg.get("sampling"), dict):
            cfg["sampling"].pop("ablate", None)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(cfg, stream, indent=1)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    try:
        from app.models_mgmt import local_llm

        local_llm.invalidate_instances()      # 使い回している一覧に古い既定が残らないように
    except Exception:  # noqa: BLE001 - 一覧の更新の失敗で保存を無かったことにしない
        logger.warning("拒否の除去の既定を保存しましたが、一覧の更新に失敗しました", exc_info=True)
    return ablate_state(path, str(record["family"]), setup_id)


def ablate_for_request(instance: dict, requested: object) -> bool | None:
    """要求に載せる `ablate` の値。対応するモデルなら要求の指定（無ければモデルの既定）を必ず明示して返す
    （エンジンの既定が古くても、ControlDeck の既定がそのまま効く）。対応しないモデルで入を求められたら MayaError。
    対応しないモデルで切・省略なら None（何も送らない）。"""
    state = instance.get("ablate") if isinstance(instance.get("ablate"), dict) else {}
    wanted = requested if isinstance(requested, bool) else None
    if not state.get("available"):
        if wanted is True:
            raise MayaError("このモデルでは拒否の除去を使えません: " + str(state.get("why") or "方向のファイルがありません"))
        return None
    return wanted if wanted is not None else bool(state.get("default"))


# ---- 追加で登録したモデル（DS-XS など）の設定。エンジンの設定ファイル（args・config）へ直接書く ----
# DeepSeek（maya-ds4）だけが持つ起動オプション。値が None / "auto" のときはオプションを付けない（エンジン既定）。
_DS4_FLAGS = {"dspark": "--dspark", "cpu_threads": "--cpu-threads", "vram_experts": "--vram-experts",
              "mmap_experts": "--mmap-experts", "ssd_cache": "--ssd-cache", "prefill_chunk": "--prefill-chunk"}


def _flag(args: list[str], flag: str) -> str | None:
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def _set_flag(args: list[str], flag: str, value: str | None) -> None:
    if flag in args:
        i = args.index(flag)
        del args[i:i + 2]
    if value is not None:
        args.extend([flag, value])


def instance_settings(alias: str) -> dict:
    """登録したモデルの調整値（画面の「個別設定」）。最初のモデル（maya-s）は get_settings を使う。"""
    record = _record(alias)
    if record is None or record["legacy"]:
        raise MayaError("登録したモデルが見つかりません")
    cfg = json.loads(Path(record["config"]).read_text(encoding="utf-8"))
    args = list(cfg.get("args") or [])
    sampling = cfg.get("sampling") or {}
    shared = get_settings()
    out = {
        "family": record["family"],
        "context": int(_flag(args, "--max-context") or 0) or 65536,
        "parallel": int(_flag(args, "--parallel") or 1),
        "gpu_index": int((cfg.get("gpu") or [0])[0]),
        "reasoning_effort": str(cfg.get("reasoning_effort") or "high"),
        "thinking_budget": int(cfg.get("thinking_budget") or 0),
        "temperature": float(sampling.get("temperature", 1.0)),
        "top_p": float(sampling.get("top_p", 1.0)),
        "vram_reserve_mib": int(_flag(args, "--reserve-mib") or 0),
        # 起動と停止は Maya 全体で共通（同時に動く Maya は 1 つ）
        "on_demand_start": bool(shared.get("on_demand_start", True)),
        "idle_exclude": bool(shared.get("idle_exclude", False)),
        "auto_start": bool(shared.get("auto_start", False)),
        "running": _running(alias),
    }
    if record["family"] == "deepseek":
        has_tower = _ds4_pack_has_vision(cfg)
        out.update({
            "dspark": _flag(args, "--dspark") or "on",
            "cpu_threads": int(_flag(args, "--cpu-threads") or 0),
            "vram_experts": float(_flag(args, "--vram-experts") or 0),
            "mmap_experts": _flag(args, "--mmap-experts") or "auto",
            "ssd_cache": _flag(args, "--ssd-cache") or "off",
            "prefill_chunk": int(_flag(args, "--prefill-chunk") or 0),
            # 画像の読み取り。vision tower を pack に入れたときだけ選べる（入れるのは Maya の設定し直し）
            "vision_available": has_tower,
            "vision": "off" if _flag(args, "--vision") == "off" or not has_tower else "on",
        })
    return out


@_serialized
def save_instance_settings(alias: str, values: dict) -> dict:
    """登録したモデルの調整値を設定ファイルへ書く。起動と停止の切り替えだけなら稼働中でもよい。"""
    record = _record(alias)
    if record is None or record["legacy"]:
        raise MayaError("登録したモデルが見つかりません")
    current = instance_settings(alias)
    # 何かを書く前に確かめる（断ったのに起動の設定だけ保存される、を防ぐ）
    if values.get("vision") == "on" and not current.get("vision_available"):
        raise MayaError("このモデルには画像の部品（vision tower）が入っていません。Maya の設定し直しで入れてください")
    changed = {k for k, v in values.items() if k in current and current[k] != v}
    lifecycle = {k: values[k] for k in LIFECYCLE_KEYS if k in values and values[k] != current[k]}
    if lifecycle:
        shared = get_settings()
        shared.update(lifecycle)
        (root() / "settings.json").write_text(json.dumps(shared, indent=2), encoding="utf-8")
    engine = changed - set(LIFECYCLE_KEYS)
    if not engine:
        return instance_settings(alias)
    if _running(alias):
        raise MayaError("このモデルを停止してから変えてください（起動中は起動の設定だけ変えられます）")
    path = Path(record["config"])
    cfg = json.loads(path.read_text(encoding="utf-8"))
    args = list(cfg.get("args") or [])
    v = {**current, **values}
    _set_flag(args, "--max-context", str(int(v["context"])))
    _set_flag(args, "--parallel", str(int(v["parallel"])))
    cfg["gpu"] = [int(v["gpu_index"])]
    cfg["reasoning_effort"] = str(v["reasoning_effort"])
    if int(v.get("thinking_budget") or 0) > 0:
        cfg["thinking_budget"] = int(v["thinking_budget"])
    else:
        cfg.pop("thinking_budget", None)
    cfg["sampling"] = {**(cfg.get("sampling") or {}), "temperature": float(v["temperature"]), "top_p": float(v["top_p"])}
    if record["family"] == "deepseek":
        _set_flag(args, "--dspark", str(v["dspark"]))
        _set_flag(args, "--cpu-threads", str(int(v["cpu_threads"])) if int(v["cpu_threads"]) > 0 else None)
        _set_flag(args, "--vram-experts", f"{float(v['vram_experts']):g}" if float(v["vram_experts"]) > 0 else None)
        _set_flag(args, "--mmap-experts", None if v["mmap_experts"] == "auto" else str(v["mmap_experts"]))
        _set_flag(args, "--ssd-cache", None if str(v["ssd_cache"]) == "off" else str(v["ssd_cache"]))
        _set_flag(args, "--prefill-chunk", str(int(v["prefill_chunk"])) if int(v["prefill_chunk"]) > 0 else None)
        # 入／切を選んだときだけ書く。ほかの項目の保存で、tower が無いための「off」を書き込まない
        # （書くと、あとで tower を入れても切のまま残る。レビュー指摘 2026-11-18）
        if "vision" in values:
            _set_flag(args, "--vision", "off" if str(values["vision"]) == "off" else None)
    cfg["args"] = args
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return instance_settings(alias)


def _vision_configured() -> bool:
    return _config_vision(_config())


def list_instances() -> list[dict]:
    return [get_instance(record["alias"]) for record in _records()]


def residency_key(instance: dict) -> str:
    if instance.get("alias", _ALIAS) == _ALIAS:
        return "maya-s:glm-5.3-flash"
    return f"maya-s:{instance.get('family')}:{str(instance.get('tier') or '').lower()}"


def is_running() -> bool:
    return any(_running(record["alias"]) for record in _records())


def running_alias() -> str:
    """The Maya model now running, else the first registered one (the default target).

    2026-11-20 本番: DeepSeek（maya-deepseek-xs）だけを登録した環境で、止まっているときに未登録の既定名 maya-s を
    返していた。そのため AI チャットが起動を試みず「Mayaが起動していないか」で失敗した（他の runtime は自動起動する）。"""
    records = _records()
    for record in records:
        if _running(record["alias"]):
            return record["alias"]
    return records[0]["alias"] if records else _ALIAS


async def ensure_ready(alias: str, *, timeout_seconds: int = 420, start: bool | None = None) -> bool:
    """Ready for a request. Starts the prepared model when "要求時に自動起動" is on.

    Never downloads or prepares weights: only an already prepared model starts.
    `start` overrides the setting (autostart passes True).
    """
    from app.models_mgmt import large_model_lifecycle, vram_gate

    if await asyncio.to_thread(_record, alias) is None:
        return False
    if (await health(alias))["ok"]:
        large_model_lifecycle.mark_used(large_model_lifecycle.MAYA, alias)
        return True
    allowed = get_settings().get("on_demand_start", True) if start is None else start
    if not allowed:
        return False
    started = False
    if not await asyncio.to_thread(_running, alias):
        vram_gate.clear_problem(alias)
        try:
            await large_model_lifecycle.release_for(large_model_lifecycle.MAYA)
        except RuntimeError:
            return False
        try:
            ok, reason = await asyncio.to_thread(start_instance, alias)
            started = ok
        except MayaBusy:
            ok, reason = True, ""  # another request holds the operation lock and is starting it
        except MayaError as exc:
            ok, reason = False, str(exc)   # 待っても直らない
        if not ok:
            vram_gate.record_problem(alias, reason)
            return False
    if not await wait_ready(timeout_seconds=timeout_seconds, alias=alias, started=started):
        return False
    large_model_lifecycle.mark_used(large_model_lifecycle.MAYA, alias)
    return True


def mark_used_by_base_url(_base_url: str) -> None:
    return None

@_serialized(strict=False)
def uninstall() -> dict:
    if not installed() and not _previous().exists():     # 更新の途中で壊れた物は、起動スクリプトが無くても消せる
        raise MayaError("AONEXIS管理のMaya-Sがありません")
    if _any_running():
        raise MayaError("モデル稼働中は削除できません。停止してください")
    target = root()
    if target.is_symlink() or source().is_symlink() or not source().is_dir():
        raise MayaError("削除先にシンボリックリンクが含まれています")
    # Remove managed code only, preserve models_dir, secrets, global Maya installs.
    _drop_previous()                       # 先に捨てる（戻す先の無い控えを残さない）
    shutil.rmtree(source())
    _prepared_marker().unlink(missing_ok=True)
    _marker().unlink(missing_ok=True)
    return runtime_status()


def get_settings() -> dict:
    defaults = {"model_path": "", "context": 8192, "gpu_index": 0,
                "parallel": 1, "ram_headroom_gb": 16, "drafting": "on",
                "on_demand_start": True, "idle_exclude": False, "auto_start": False,
                # Maya's cap on the thinking; the answer starts past it.
                "thinking_budget": 32768,
                # The depth a request gets when it names none. The GLM card's default is max
                # (about 30 min per coding answer on an R9700); high gave the same passing
                # code in a quarter of the time, so it is the default for coding here.
                "reasoning_effort": "high"}
    path = root() / "settings.json"
    if path.is_file() and not path.is_symlink():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 壊れた settings.json で API 全体を落とさない（書き込みは非原子的）。既定で続け、
            # 次回の保存で作り直す。直すべき異常なのでログには残す。
            logger.warning("Maya の settings.json を読めませんでした。既定で続けます: %s", path)
        else:
            if isinstance(stored, dict):
                defaults.update(stored)
            else:
                logger.warning("Maya の settings.json が辞書ではありません。既定で続けます: %s", path)
    return defaults


@_serialized
def save_settings(settings: dict) -> dict:
    if not installed():
        raise MayaError("先にMaya-Sを導入してください")
    previous = get_settings()
    value = {**previous, **dict(settings)}
    changed = {key for key in value if value.get(key) != previous.get(key)}
    if changed <= set(LIFECYCLE_KEYS) and (changed or _running()):
        # Lifecycle flags only: no Maya config change, fine while running.
        (root() / "settings.json").write_text(json.dumps(value, indent=2), encoding="utf-8")
        return runtime_status()
    if _running():
        raise MayaError("Maya-Sを停止してから設定を変更してください")
    if value.get("model_path"):
        from app.files.service import resolve
        path = resolve(value["model_path"])
        if not path.is_file() or path.suffix.lower() != ".gguf":
            raise MayaError("既存GGUFの先頭ファイルを指定してください")
        with path.open("rb") as stream:
            if stream.read(4) != b"GGUF":
                raise MayaError("GGUFファイルではありません")
        value["model_path"] = str(path)
    config = _config()
    if config and value.get("model_path") == previous.get("model_path"):
        cfg = json.loads(config.read_text(encoding="utf-8"))
        args = cfg.get("args", [])
        for flag, setting in (("--max-context", "context"), ("--parallel", "parallel")):
            if flag in args:
                args[args.index(flag) + 1] = str(value[setting])
            else:
                args.extend([flag, str(value[setting])])
        cfg["args"] = args
        cfg["fit_max_tokens"] = True
        cfg["gpu"] = [value["gpu_index"]]
        # Maya's own cap on the thinking; past it the answer starts.
        cfg["thinking_budget"] = int(value["thinking_budget"])
        cfg["reasoning_effort"] = str(value["reasoning_effort"])
        cfg.setdefault("env", {})["MAYA_GLM_RAM_HEADROOM_GB"] = str(value["ram_headroom_gb"])
        cfg["env"]["MAYA_GLM_MTP_DECODE"] = "1" if value["drafting"] == "on" else "0"
        config.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    elif config:
        _prepared_marker().unlink(missing_ok=True)
    (root() / "settings.json").write_text(json.dumps(value, indent=2), encoding="utf-8")
    return runtime_status()


@_serialized
def build_engine() -> dict:
    """Compile code only. Never invoke the model installer or inference engine."""
    if not installed() or _any_running():
        raise MayaError("導入済み・停止中のMaya-Sが必要です")
    rocm = Path("/opt/rocm").resolve()
    compiler = rocm / "llvm/bin/clang++"
    if not compiler.is_file():
        raise MayaError("/opt/rocmのHIPコンパイラーが必要です")
    build = _build_dir()
    commands = [
        ["cmake", "-S", str(source()), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
         "-DSTRATA_ENABLE_HIP=ON", "-DSTRATA_ENABLE_CUDA=OFF", "-DSTRATA_PREFILL_MMQ=ON",
         "-DSTRATA_NATIVE_EXPERTS=ON", "-DSTRATA_BUILD_TESTS=OFF",
         "-DCMAKE_HIP_ARCHITECTURES=gfx1201", f"-DCMAKE_HIP_COMPILER={compiler}",
         f"-DCMAKE_HIP_COMPILER_ROCM_ROOT={rocm}", f"-DCMAKE_PREFIX_PATH={rocm}"],
        ["cmake", "--build", str(build), "--target", "maya", "-j", "1"],
    ]
    with (root() / "build.log").open("w", encoding="utf-8") as log:
        for command in commands:
            try:
                result = subprocess.run(command, cwd=source(), stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, timeout=3*3600,
                                        env=part_env(MAYA_UPDATE_CHECK="0"), check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise MayaError("HIP構築を完了できません。build.logを確認してください") from exc
            if result.returncode:
                raise MayaError("HIP構築に失敗しました。build.logを確認してください")
    (root() / "build-version").write_text(runtime_status()["version"], encoding="utf-8")
    return runtime_status()


@_serialized
def prepare_existing() -> dict:
    """Prepare a user-supplied GGUF without downloading weights or running a benchmark."""
    if not installed() or _any_running():
        raise MayaError("導入済み・停止中のMaya-Sが必要です")
    value = get_settings()
    from app.files.service import resolve
    path = resolve(value["model_path"])
    if not value["model_path"] or not path.is_file() or path.suffix.lower() != ".gguf":
        raise MayaError("詳細設定で既存GGUFを指定してください")
    _ensure_alias_port_available()
    keep_env = _config_env()
    _prepared_marker().unlink(missing_ok=True)
    _exec(["bash", str(entrypoint()), "--setup", "--backend", "hip",
           "--gguf-dir", str(path), "--gpu", str(value["gpu_index"]),
           "--context", str(value["context"]), "--parallel", str(value["parallel"]),
           "--env", f"MAYA_GLM_RAM_HEADROOM_GB={value['ram_headroom_gb']}",
           "--drafting", value["drafting"], "--no-speed-calibration",
           "--yes", "--plain", "--no-start",
           "--models-dir", str(models_dir()), "--port", str(_PORT), "--host", "127.0.0.1"],
          cwd=source(), timeout=8*3600)
    if _find_config() is None:
        raise MayaError("Maya-SのHIP設定を確認できません。他のモデル形式には対応していません")
    _enable_fit_max_tokens(keep_env)
    _prepared_marker().write_text(json.dumps({"model": _MODEL, "gpu_index": value["gpu_index"],
                                            "port": _PORT}), encoding="utf-8")
    clear_catalog_cache()
    return runtime_status()


# ---- registering more Maya models from files already on disk (never downloads)

_PROBE = Path(__file__).with_name("maya_probe.py")
# Every way the setup could reach the network goes to a closed port: a file it would have to
# download makes the setup fail instead (the owner downloads by hand, with the shown command).
_OFFLINE_ENV = {**{key: "http://127.0.0.1:9" for key in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")},
    "NO_PROXY": "", "no_proxy": "", "HF_HUB_OFFLINE": "1", "PIP_NO_INDEX": "1", "MAYA_UPDATE_CHECK": "0"}


def memory() -> dict:
    """RAM and the largest card's VRAM in GB: what a Maya model's files are compared with."""
    mem = host.memory()
    ram, vram = (mem.total / 1e9 if mem else 0.0), 0.0
    for path in Path("/sys/class/drm").glob("card*/device/mem_info_vram_total"):
        try:
            vram = max(vram, int(path.read_text(encoding="utf-8").strip()) / 1e9)
        except (OSError, ValueError):
            continue
    return {"ram_gb": round(ram, 1), "vram_gb": round(vram, 1)}


def _alias_for(family: str, tier: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", tier.lower()).strip("-").removeprefix("maya-") or "model"
    return f"maya-{family}-{slug}"


def _folder(folder: str) -> Path:
    from app.files.service import resolve
    path = resolve(folder)
    if not path.is_dir():
        raise MayaError("フォルダを指定してください")
    return path


def _probe(folder: Path | None) -> dict:
    python = source() / ".venv" / "bin" / "python"
    if not installed() or not python.is_file():
        raise MayaError("先にMayaを導入してください")
    try:
        result = subprocess.run([str(python), "-I", str(_PROBE), str(source()), str(folder) if folder else "-"],
                                cwd=source(), env=part_env(**_OFFLINE_ENV), capture_output=True, text=True,
                                timeout=180, check=False, stdin=subprocess.DEVNULL)
        data = json.loads(result.stdout.strip().splitlines()[-1]) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
        raise MayaError("Mayaの量子化一覧を読めません") from exc
    if not isinstance(data, dict) or not isinstance(data.get("quants"), list):
        raise MayaError("Mayaの量子化一覧を読めません")
    return data


def catalog(folder: str = "") -> dict:
    """Maya's quants, and (with a folder) whether their files are there. Reads only."""
    path = _folder(folder) if folder else None
    data = _probe(path)
    registered = {"glm-maya-s": _ALIAS} if _config() is not None else {}
    registered.update({row["setup_id"]: row["alias"] for row in _registry()})
    rows = []
    for item in data["quants"]:
        files = item.get("files") or []
        missing = [f for f in files if f.get("required") and not f.get("present")]
        if path is not None:
            item.update(_download_plan(item, path))
        tier = item["tier"]
        if item["setup_id"].startswith("deepseek-1214-"):
            tier = "1214-" + tier
        item.update(
            alias=_alias_for(item["family"], tier), registered=registered.get(item["setup_id"], ""),
            missing_gb=round(sum(int(f.get("size") or 0) for f in missing) / 1e9, 1),
            ready=bool(path and files and not missing and not item.get("error") and not item.get("blockers")
                       and not item.get("folder_error") and item.get("published", True)))
        rows.append(item)
    return {"folder": str(path) if path else "", "memory": memory(), "build": data.get("build") or {},
            "version": data.get("version", ""), "quants": rows}


# 目録の画面用の probe の結果（folder なし）。Strata の strata_live と同じ形: 6 時間覚え、失敗は 10 分は試さない。
# probe は subprocess で最大 180 秒かかるので、画面を開くたびには走らせない。
_CATALOG_KEEP_S = 6 * 3600
_CATALOG_FAILED_RETRY_S = 600
_catalog_cache: dict = {"at": 0.0, "data": None, "failed_at": 0.0}


def clear_catalog_cache() -> None:
    """登録・削除・準備のあとに呼ぶ（次の目録で probe を読み直す）。"""
    _catalog_cache.update(at=0.0, data=None, failed_at=0.0)


def addition_catalog(folder: str = "") -> dict:
    """新規追加には 1214 だけを出す。1017 の更新や削除には元の catalog が必要。"""
    data = catalog(folder)
    return {**data, "quants": [q for q in data["quants"] if q["family"] != "deepseek"
                               or q["setup_id"].startswith("deepseek-1214-")]}


def catalog_cached(*, refresh: bool = False) -> dict:
    """`catalog()`（folder なし）を覚えて返す。読めなければ MayaError（失敗後 10 分は試さず同じ失敗を返す）。"""
    now = time.time()
    if refresh:
        clear_catalog_cache()
    elif _catalog_cache["data"] is not None and now - _catalog_cache["at"] < _CATALOG_KEEP_S:
        return _catalog_cache["data"]
    if now - _catalog_cache["failed_at"] < _CATALOG_FAILED_RETRY_S:
        raise MayaError("Mayaの量子化一覧を読めません（少し前に失敗したので、しばらく試しません）")
    try:
        data = addition_catalog()
    except Exception:
        _catalog_cache["failed_at"] = time.time()
        raise
    _catalog_cache.update(at=time.time(), data=data)
    return data


def catalog_peek() -> dict | None:
    """メモリに覚えた Maya の目録（probe）。無ければ None（読みに行かない。待てない所が使う）。"""
    return _catalog_cache["data"]


def _free_port() -> int:
    from app.models_mgmt import local_llm
    used = {int(row.get("port") or 0) for row in _registry()}
    for port in _PORTS:
        if port in used or local_llm.port_taken_by_other_runtime(port, "maya-s") or _port_busy(port):
            continue
        return port
    raise MayaError("Mayaに使える空きポートがありません（8100〜8139）")


def _snapshot() -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in source().glob("maya-*.json") if p.is_file() and not p.is_symlink()}


@_serialized
def register(setup_id: str, folder: str, *, context: int = 65536, gpu_index: int = 0) -> dict:
    """Set up one Maya quant from files already in `folder`, beside the first model. No download."""
    return _register(setup_id, folder, context=context, gpu_index=gpu_index)


def _link_tables_here(tables: list[dict], model_dir: Path) -> bool:
    """目録の表（present・path が別のサイズのフォルダ）を model_dir へ hard-link する。全部置けたら True。

    同じ repo の取得先の中（model_dir の親）だけ・symlink は辿らない・既に在る名前は上書きしない・
    別のディスク（hard-link できない）なら置かずに False（写すと 60GB を超えるので写さない）。"""
    try:
        root = model_dir.parent.resolve(strict=True)
        model_real = model_dir.resolve(strict=True)
    except OSError:
        return False
    for f in tables:
        name = Path(str(f.get("name") or "")).name
        source = Path(str(f.get("path") or ""))
        if not (f.get("present") and name and source.name == name):
            return False
        target = model_real / name
        if target.is_file() and not target.is_symlink():
            continue
        try:
            if source.is_symlink() or not source.is_file():
                return False
            real = source.resolve(strict=True)
            if root not in real.parents or target.exists() or target.is_symlink():
                return False
            os.link(real, target)
        except OSError:
            logger.warning("Hy4 の n-gram 表を %s へ hard-link できませんでした", model_real)
            return False
        logger.info("Hy4 の n-gram 表 %s を %s へ hard-link しました", name, model_real)
    return True


def _register(setup_id: str, folder: str, *, context: int = 65536, gpu_index: int = 0,
              port: int | None = None, keep: dict | None = None) -> dict:
    """The work of register(), without the lock (download and refresh call it while holding it).

    `port` / `keep`: when a model is set up again (an engine update, a newer version of its files),
    keep its port and what ControlDeck tuned in its config (env, thinking settings).
    """
    if _any_running():
        raise MayaError("Mayaのモデルを停止してから登録してください")
    if not 1024 <= int(context) <= 1048576 or not 0 <= int(gpu_index) <= 15:
        raise MayaError("コンテキストかGPU番号が範囲外です")
    item = next((q for q in catalog(folder)["quants"] if q["setup_id"] == setup_id), None)
    if item is None:
        raise MayaError("Mayaの量子化が見つかりません")
    if item["registered"]:
        raise MayaError(f"{display_name(item)} は登録済みです（{item['registered']}）")
    if not item["ready"]:
        why = item.get("folder_error") or "; ".join(item.get("blockers") or []) or item.get("error") or \
            f"ファイルが足りません（あと約{item['missing_gb']}GB）。先に取得してください: {item.get('hf', '')}"
        raise MayaError(why)
    # GLM-5.3-Flash · Maya-S is the first model (alias maya-s, port 8099, its own settings):
    # setting it up again from here puts it back under that identity.
    legacy = setup_id == _MODEL
    alias = _ALIAS if legacy else item["alias"]
    from app.models_mgmt import local_llm
    if local_llm.alias_taken_by_other_runtime(alias, "maya-s"):
        raise MayaError(f"モデル名 {alias} は別のランタイムが使っています")
    port = _PORT if legacy else (port or _free_port())
    legacy_env = _config_env() if legacy else {}
    model_dir = Path(item["model_dir"])
    argv = ["bash", str(entrypoint()), "--setup", "--backend", "hip", "--gpu", str(int(gpu_index)),
            "--context", str(int(context)), "--no-speed-calibration",
            "--yes", "--plain", "--no-start", "--port", str(port), "--host", "127.0.0.1"]
    if item["family"] != "hy4":
        argv += ["--parallel", "1"]   # Hy4-Flash は 1 度に 1 要求: --parallel を渡すと本体の setup が fail する
    if item["family"] == "glm":
        argv += ["--gguf-dir", str(model_dir), "--models-dir", str(models_dir())]
        vision = [f for f in item.get("files") or [] if f.get("what") == "vision"]
        if not vision or not all(f.get("present") for f in vision):
            argv.append("--no-vision")
    elif item["family"] == "hy4":
        # Hy4-Flash: mmproj（画像の部品）がそろっていれば画像を読む（Maya 本体の setup と同じ見方）。
        # n-gram 表は全サイズで同じ 1 ファイルで XS のフォルダに在り、このサイズのフォルダへは本体の
        # hy4_places（登録済み Hy4 の config の model_dir か --models-dir 直下の正式名フォルダ）から
        # hard-link される — XS を先に登録しておくのが最短。どちらにも無いなら、長いビルドの後に
        # setup が表を見つけられず失敗するので、先に断る（レビュー指摘 2026-11-22）。
        tables = [f for f in item.get("files") or [] if f.get("what") == "tables"]
        # 表がこのサイズのフォルダに在るか（Maya 本体の目録の present と path で見る。XS は自分のフォルダに在る）
        # （利用者が手で置いた場合は目録に出ないので、このフォルダに実際に在るかも見る）
        in_dir = tables and all((f.get("present") and Path(str(f.get("path") or "")).parent == model_dir)
                                or (model_dir / str(f.get("name") or "")).is_file() for f in tables)
        linked = tables and all(f.get("present") for f in tables) \
            and any(r.get("family") == "hy4" for r in _registry())
        if tables and not (in_dir or linked):
            # 取得で XS のフォルダに表が在るなら、このサイズのフォルダへ hard-link する（Maya 本体の setup と同じ置き方・
            # 同じディスクなので容量は増えない）。2026-11-29: L だけを「ダウンロードして登録」すると、表は XS のフォルダに
            # 取れたのに、ここで断って登録できなかった（利用者「Hy4 が登録されたと出るが一覧に出ない」）。
            in_dir = _link_tables_here(tables, model_dir)
        if tables and not (in_dir or linked):
            raise MayaError(f"Hy4 の n-gram テーブル（全サイズで同じ 1 ファイル）は XS のフォルダに在ります。"
                            f"先に Maya-XS を登録するか、テーブル（{', '.join(str(f.get('name')) for f in tables)}）"
                            f"を {model_dir} へ置いてください")
        argv += ["--model", setup_id, "--model-dir", str(model_dir), "--models-dir", str(item["models_dir"])]
        vision = [f for f in item.get("files") or [] if f.get("what") == "vision"]
        if not vision or not all(f.get("present") for f in vision):
            argv.append("--no-vision")
    else:
        # Their vision towers come from other repos: text only until the owner adds them.
        argv += ["--model", setup_id, "--model-dir", str(model_dir), "--models-dir", str(item["models_dir"]),
                 "--no-vision"]
    before = _snapshot()
    owned = {name for name in before if name in {r["config"] for r in _registry()}}
    first = _find_config()
    if first is not None and not legacy:
        owned.add(first.name)
    log = root() / f"register-{alias}.log"
    try:
        with log.open("w", encoding="utf-8") as stream:
            result = subprocess.run(argv, cwd=source(), env=part_env(**_OFFLINE_ENV),
                                    stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                    timeout=8 * 3600, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MayaError(f"Mayaのセットアップを実行できませんでした（{log.name}）") from exc
    after = _snapshot()
    # The other models' configs are theirs: put back anything the setup rewrote.
    clobbered = [name for name in owned if after.get(name) != before.get(name)]
    for name in clobbered:
        (source() / name).write_bytes(before[name])
    changed = [name for name in after if name not in owned and after[name] != before.get(name)]
    if legacy and not result.returncode and not clobbered and _find_config() is not None:
        # The first model's config keeps its name; it may come back byte for byte.
        _prepared_marker().write_text(json.dumps({"model": _MODEL, "gpu_index": int(gpu_index), "port": _PORT}),
                                      encoding="utf-8")
        _enable_fit_max_tokens({**legacy_env, **dict((keep or {}).get("env") or {})})
        settings = get_settings()
        first_file = next((f for f in item.get("files") or [] if f.get("what") == "model" and f.get("path")), None)
        if first_file:
            settings["model_path"] = str(first_file["path"])
            (root() / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
        return get_instance(_ALIAS)
    if result.returncode or clobbered or not changed:
        for name in changed:
            if name not in before:
                (source() / name).unlink(missing_ok=True)
        if clobbered:
            raise MayaError("このモデルの設定は既存のMayaモデルと同じ設定ファイルを使うため登録できません")
        raise MayaError(f"Mayaのセットアップに失敗しました（exit {result.returncode}）。{log} を確認してください")
    name = max(changed, key=lambda n: (source() / n).stat().st_mtime)
    config = source() / name
    cfg = json.loads(config.read_text(encoding="utf-8"))
    cfg["fit_max_tokens"] = True
    cfg["port"] = port
    if keep:
        # The setup writes its defaults; put back what was tuned (its values win only for new keys).
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        cfg["env"] = {**env, **dict(keep.get("env") or {})}
        for key in _KEPT_KEYS:
            if key in keep:
                cfg[key] = keep[key]
    config.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    rows = [r for r in _registry() if r["alias"] != alias]
    rows.append({"alias": alias, "setup_id": setup_id, "family": item["family"], "tier": item["tier"],
                 "config": name, "port": port, "model_dir": str(model_dir), "size_gb": item.get("size_gb"),
                 "folder": str(item.get("repo_root") or model_dir.parent),
                 "created_at": int(__import__("time").time())})
    _save_registry(rows)
    return get_instance(alias)


async def register_stream(job=None, **kwargs) -> dict:
    if job:
        job.set_progress("Mayaのモデルを手元のファイルから準備中（ダウンロードしません）", 0, 1)
    return await asyncio.to_thread(register, **kwargs)


@_serialized
def unregister(alias: str, *, delete_files: bool = False) -> dict:
    """Forget a registered Maya model: its engine config. With `delete_files`, also the files its
    manifest lists inside its folder (never anything else, never files another model still uses)."""
    if _running(alias):
        raise MayaError("モデルを停止してから削除してください")
    deleted: list[str] = []
    if alias == _ALIAS:
        # 最初のモデル（maya-s）は準備済みの印を外して一覧から消す。エンジンの設定ファイルと
        # 調整した値（env・思考設定）は残すので、ファイルを戻して準備し直せば同じ設定で使える。
        if delete_files:
            deleted = _delete_model_files(_MODEL, _legacy_folder(), alias)
        _prepared_marker().unlink(missing_ok=True)
        return {"alias": alias, "removed": True, "deleted_files": len(deleted)}
    row = next((r for r in _registry() if r["alias"] == alias), None)
    if row is None:
        raise MayaError("登録されたMayaモデルが見つかりません")
    if delete_files:
        deleted = _delete_model_files(row["setup_id"], _row_folder(row), alias)
    config = source() / row["config"]
    if config.is_file() and not config.is_symlink():
        config.unlink()
    _save_registry([r for r in _registry() if r["alias"] != alias])
    return {"alias": alias, "removed": True, "deleted_files": len(deleted)}


# ---- ダウンロード・ファイルの削除・エンジン更新後の登録し直し ----

# Settings ControlDeck writes into a model's engine config; kept when it is set up again.
_KEPT_KEYS = ("reasoning_effort", "thinking_budget", "fit_max_tokens", "gpu", "control_deck_vram_margin")


def _row_folder(row: dict) -> Path | None:
    folder = str(row.get("folder") or "")
    if folder:
        return Path(folder)
    model_dir = str(row.get("model_dir") or "")
    return Path(model_dir).parent if model_dir else None


def _legacy_folder() -> Path | None:
    """The first model's folder (the one holding its quant folder), from its settings."""
    model_path = str(get_settings().get("model_path") or "")
    return Path(model_path).parent.parent if model_path else models_dir()


def _existing_parent(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _download_root(item: dict, folder: Path) -> Path:
    """Where the files go. DeepSeek reads its n-gram tables from a folder with the repo's own name,
    so a folder of another name gets that folder made inside it."""
    name = str(item.get("folder_name") or "")
    if name and folder.name != name:
        return folder / name
    return Path(str(item.get("repo_root") or folder))


def _wanted(item: dict) -> list[dict]:
    """The files a download fetches: the required ones and the quant's own drafter."""
    return [f for f in item.get("files") or [] if f.get("required") or f.get("download") or f.get("what") == "drafter"]


def _download_plan(item: dict, folder: Path) -> dict:
    """Size, destination and free space for 「ダウンロードして登録」 (shown before the owner agrees)."""
    root = _download_root(item, folder)
    wanted = [f for f in _wanted(item) if not f.get("present")]
    known = sum(int(f.get("size") or 0) for f in wanted)
    unknown = any(f.get("size") is None for f in wanted)
    # GLM's manifest has no byte counts for every file: use the quant's whole size then.
    need = float(item.get("size_gb") or 0) * 1e9 if unknown else known
    try:
        free = shutil.disk_usage(_existing_parent(root)).free
    except OSError:
        free = 0
    return {"download_root": str(root), "download_gb": round(need / 1e9, 1), "free_gb": round(free / 1e9, 1),
            "download_files": [f["name"] for f in wanted], "can_download": bool(
                wanted and item.get("repo") and item.get("published", True) and not item.get("error")
                and not item.get("multi_repo")      # 複数の repo にまたがる物は、この取得（1 repo・1 revision）では取れない
                and need + 2e9 <= free),
            "download_note": ("ファイルが複数の repo にあるため、この画面からは取得できません（自分で取得してください）"
                              if item.get("multi_repo") and wanted else "")}


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(16 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _prepare_download(setup_id: str, folder: str) -> tuple[dict, Path, dict]:
    """取得の前の確かめ（量子化・空き容量・取得先）。取得先のフォルダは作る。"""
    base = _folder(folder)
    item = next((q for q in catalog(str(base))["quants"] if q["setup_id"] == setup_id), None)
    if item is None:
        raise MayaError("Mayaの量子化が見つかりません")
    plan = _download_plan(item, base)
    root = Path(plan["download_root"])
    if not plan["can_download"] and plan["download_files"]:
        raise MayaError(f"空き容量が足りません（必要 約{plan['download_gb']}GB・空き {plan['free_gb']}GB）"
                        if plan["download_gb"] * 1e9 + 2e9 > plan["free_gb"] * 1e9 else "この量子化はダウンロードできません")
    root.mkdir(parents=True, exist_ok=True)
    if root != base:
        item = next(q for q in catalog(str(root))["quants"] if q["setup_id"] == setup_id)
    return item, root, plan


def _pending_files(item: dict, root: Path) -> list[tuple[str, Path, int]]:
    """まだ無いファイルの (repo の中の道・保存先・大きさ)。保存先は取得先の中だけ（外へ書かない）。"""
    out = []
    real_root = root.resolve()
    for f in _wanted(item):
        if f.get("present"):
            continue
        target = Path(f["path"])
        rel = target.resolve().relative_to(real_root)      # 外なら ValueError（保存先が取得先の外へ出ないことの確認）
        # repo の中の道が手元の並びと違う系列（qwen・ik2・ling は手元ではファイル名だけで並ぶ）は "remote" の道で取る
        out.append((str(f.get("remote") or rel.as_posix()), target, int(f.get("size") or 0)))
    return out


def _stale_hf_cli_partials(root: Path) -> list[Path]:
    """hf の CLI（huggingface_hub 2.4 以降）が残した、続きから取れない途中のファイル。

    2.4 から途中のファイルはプロセスごとに新しい名前（<etag>.<乱数>.incomplete）で、続きから取らない
    （上流 PR #4228）。2026-11-28 に再起動のたびに作り直され、Maya の取得先に 81GB の断片が残った。
    """
    cache = root / ".cache" / "huggingface" / "download"
    if not cache.is_dir() or cache.is_symlink():
        return []
    return [p for p in cache.rglob("*.incomplete") if p.is_file() and not p.is_symlink()]


async def _fetch_files(job, item: dict, root: Path, plan: dict) -> None:
    """マニフェストのファイルを、固定の revision から、自前の取得（Range で続きから・hf.py）で取る。

    2026-11-29: それまでの hf の CLI は 2.4 から続きから取らず、本体の更新のたびに 0 から取り直していた。
    停止・本体の再起動では .part を残し、次の実行（自動の再開を含む）で続きから取る。取り消しだけ .part を消す。
    """
    from app.models_mgmt import hf

    pending = _pending_files(item, root)
    if not pending:
        return
    def _clear_stale() -> None:
        for stale in _stale_hf_cli_partials(root):          # 続きから取れない断片は片付ける（場所だけ食う）
            stale.unlink(missing_ok=True)

    await asyncio.to_thread(_clear_stale)
    repo = str(item["repo"])
    hf._validate_repo(repo)
    hf._validate_files([rel for rel, _t, _s in pending])
    revision = str(item.get("revision") or "main")
    sources = {Path(f["path"]): f for f in _wanted(item)}
    known = [size for _r, _t, size in pending]
    total = sum(known) if all(known) else int(float(plan.get("download_gb") or 0) * 1e9)

    class _Quiet:
        def set_progress(self, *_a, **_k) -> None:
            pass

    progress = job or _Quiet()
    done = 0
    hf.ensure_external_allowed("Hugging Face のモデル取得（Maya）")
    async with hf._client(None, with_auth=False) as client:
        for index, (rel, target, size) in enumerate(pending, 1):
            await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
            source_file = sources[target]
            file_repo = source_file.get("repo", repo)
            file_revision = source_file.get("revision", revision)
            hf._validate_repo(file_repo)
            if "revision" in source_file and not re.fullmatch(r"[0-9a-f]{40}", file_revision):
                raise MayaError("Maya のファイルの revision が不正です")
            url = f"{hf.HF_RESOLVE}/{file_repo}/resolve/{file_revision}/{rel}"
            try:
                done += await hf._download_file(
                    progress, client, url, target, label=f"{display_name(item)} {target.name}（{index}/{len(pending)} ファイル目）",
                    done_bytes=done, total_bytes=total, expected_size=size)
            except asyncio.CancelledError:
                if job is not None and not hf._keep_partial(job):
                    await asyncio.to_thread(target.with_suffix(target.suffix + ".part").unlink, missing_ok=True)
                raise
            except hf.HfError as exc:
                raise MayaError(f"{exc}。もう一度実行すると続きから取ります") from exc
    # 取得の後・登録の前の検査（形・ClamAV。SHA-256 の照合はこの後の _verify_download がマニフェストの値で行う）
    from app.security import malware_scan

    try:
        await asyncio.to_thread(malware_scan.gate, [(target, "") for _rel, target, _size in pending],
                                source=f"maya:{item.get('setup_id', '')}", quarantine_root=root / ".quarantine")
    except malware_scan.MalwareBlocked as exc:
        raise MayaError(str(exc)) from exc


def _verify_download(setup_id: str, root: Path, job=None) -> dict:
    item = next(q for q in catalog(str(root))["quants"] if q["setup_id"] == setup_id)
    missing = [f["name"] for f in _wanted(item) if not f.get("present")]
    if missing:
        raise MayaError(f"ファイルがそろいません: {', '.join(missing[:3])}")
    if job:
        job.set_progress("ファイルを検証中（SHA-256）", 1, 3)
    for f in _wanted(item):
        allowed = _allowed_sha256(f.get("sha256"))
        actual = _sha256(Path(f["path"])) if allowed else ""
        if allowed and actual not in allowed:
            # 診断のため、手元の値の先頭と、上流の値の数を出す（照合の側の誤りか、ファイルの破損かを見分ける）
            raise MayaError(f"{f['name']} の SHA-256 が一致しません（手元 {actual[:12]}…・上流の値 {len(allowed)} 個のどれとも違う）。"
                            "消して取り直してください")
    return item


def _allowed_sha256(value: object) -> set[str]:
    """マニフェストの sha256 は 1 つの値か、当てはまる値のリスト（どれかと一致すればよい）。

    2026-11-29: GLM Maya-M の 1 つ目のファイルは上流のマニフェストが 2 つの値を持つ（Maya 本体の
    tools/maya_import.py も "sha": [...] のどれかとの一致で扱う）。文字列とだけ比べていたので、正しいファイルでも
    必ず「一致しません」になった。"""
    values = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else []
    return {v.strip().lower() for v in values if isinstance(v, str) and v.strip()}


async def download_and_register_stream(job=None, *, setup_id: str, folder: str, context: int = 65536,
                                       gpu_index: int = 0, replace: str = "") -> dict:
    """取得は非同期で（停止・取り消しが効く・Range で続きから）、検証と登録は排他の中で。"""
    item, root, plan = await asyncio.to_thread(_prepare_download, setup_id, folder)
    if job and _pending_files(item, root):
        job.set_progress(f"{display_name(item)} をダウンロード中（約{plan['download_gb']}GB → {root}）", 0, 3)
    await _fetch_files(job, item, root, plan)

    def run() -> dict:
        with _operation_lock():
            _verify_download(setup_id, root, job)
            if job:
                job.set_progress("Mayaのセットアップ中（ダウンロードは終わりました）", 2, 3)
            if replace:
                return _setup_again(replace, root)
            return _register(setup_id, str(root), context=context, gpu_index=gpu_index)
    return await asyncio.to_thread(run)


def _keep_of(config: Path | None) -> dict:
    try:
        cfg = json.loads(config.read_text(encoding="utf-8")) if config else {}
    except (OSError, ValueError):
        return {}
    keep = {key: cfg[key] for key in _KEPT_KEYS if key in cfg}
    if isinstance(cfg.get("env"), dict):
        keep["env"] = dict(cfg["env"])
    return keep


def _setup_again(alias: str, folder: Path | None = None) -> dict:
    """Set a registered model up again (engine update, newer files) keeping its alias, port and
    tuning. Lock held by the caller."""
    if alias == _ALIAS:
        record = _record(_ALIAS)
        keep = _keep_of(record["config"] if record else _find_config())
        target = folder or _legacy_folder()
        _prepared_marker().unlink(missing_ok=True)
        return _register(_MODEL, str(target), context=int(get_settings().get("context") or 65536),
                         gpu_index=int(get_settings().get("gpu_index") or 0), keep=keep)
    row = next((r for r in _registry() if r["alias"] == alias), None)
    if row is None:
        raise MayaError("登録されたMayaモデルが見つかりません")
    config = source() / row["config"]
    keep = _keep_of(config)
    context = _config_context(config) or 65536
    backup = config.read_bytes() if config.is_file() else b""
    rows = _registry()
    _save_registry([r for r in rows if r["alias"] != alias])
    if config.is_file():
        config.unlink()
    try:
        return _register(row["setup_id"], str(folder or _row_folder(row)), context=context,
                         gpu_index=int((keep.get("gpu") or [0])[0]) if isinstance(keep.get("gpu"), list) else 0,
                         port=int(row["port"]), keep=keep)
    except Exception:
        # Put the working registration back: a failed refresh must not lose the model.
        if backup:
            config.write_bytes(backup)
        _save_registry(rows)
        raise


def refresh_registered() -> list[dict]:
    """After an engine update: set every registered model up again (no download) so its config
    follows the new engine and manifest. A model whose manifest now lists other files (a new
    version of the weights) keeps its old registration and is marked 「新しい版あり」. A model the engine
    no longer knows, or whose list cannot be read, has failed: it would not start."""
    with _operation_lock():
        return _refresh_registered()


def _refresh_registered() -> list[dict]:
    """The work of refresh_registered(). Lock held by the caller."""
    results = []
    for row in list(_registry()):
        folder = _row_folder(row)
        try:
            present = bool(folder and folder.is_dir())       # 重みのフォルダが無いのは、エンジンの版のせいではない
            item = next((q for q in _probe(folder)["quants"] if q["setup_id"] == row["setup_id"]), None) if present else None
            if present and item is None:
                raise MayaError("このエンジンの一覧に、このモデルがありません")
            missing = [f for f in (item or {}).get("files") or [] if f.get("required") and not f.get("present")]
            if item is None or missing:
                gb = round(sum(int(f.get("size") or 0) for f in missing) / 1e9, 1)
                _mark(row["alias"], update_available=True, update_gb=gb)
                results.append({"alias": row["alias"], "status": "new_version", "update_gb": gb})
                continue
            _setup_again(row["alias"], folder)
            _mark(row["alias"], update_available=False, update_gb=0)
            results.append({"alias": row["alias"], "status": "refreshed"})
        except Exception as exc:  # noqa: BLE001 - 新しい版の一覧・設定の形が違えば、何が起きるか分からない
            results.append({"alias": row["alias"], "status": "failed", "error": (str(exc) or exc.__class__.__name__)[:200]})
    return results


def _mark(alias: str, **fields) -> None:
    rows = _registry()
    for row in rows:
        if row["alias"] == alias:
            row.update(fields)
    _save_registry(rows)


def _delete_model_files(setup_id: str, folder: Path | None, alias: str) -> list[str]:
    """Delete the manifest's files of one quant inside its folder. Files another registered model
    lists (shared n-gram tables) and anything outside the folder or behind a symlink are left."""
    # フォルダやファイルがもう無い（利用者が先に消した）ときは、消す物が無いだけ。登録の削除は止めない
    # （2026-12-19 利用者「LLM の元ファイルを消したら Models の登録を消せなくなった。ファイルがなくても消せるようにして」）。
    # symlink の先は従来どおり断る（フォルダの外を消さない）。
    if folder is None or not folder.exists():
        return []
    if not folder.is_dir() or folder.is_symlink():
        raise MayaError("モデルのフォルダが通常のフォルダでないため、ファイルは消せません")
    base = folder.resolve()
    try:
        item = next((q for q in _probe(folder)["quants"] if q["setup_id"] == setup_id), None)
    except MayaError:
        item = None
    if item is None:
        return []
    others: set[str] = set()
    for row in _registry():
        if row["alias"] == alias:
            continue
        other = _row_folder(row)
        if other and other.is_dir():
            try:
                q = next((x for x in _probe(other)["quants"] if x["setup_id"] == row["setup_id"]), None)
            except MayaError:
                q = None
            others.update(str(Path(f["path"]).resolve()) for f in (q or {}).get("files") or [])
    if alias != _ALIAS and _config() is not None:
        legacy = _legacy_folder()
        if legacy and legacy.is_dir():
            try:
                q = next((x for x in _probe(legacy)["quants"] if x["setup_id"] == _MODEL), None)
            except MayaError:
                q = None
            others.update(str(Path(f["path"]).resolve()) for f in (q or {}).get("files") or [])
    deleted, parents = [], set()
    for f in item.get("files") or []:
        path = Path(f["path"])
        if path.is_symlink() or not path.is_file():
            continue
        real = path.resolve()
        if not real.is_relative_to(base) or str(real) in others:
            continue
        real.unlink()
        deleted.append(str(real))
        parents.add(real.parent)
    # Empty folders left behind (the quant's folder, dspark/): never the chosen folder itself,
    # except DeepSeek's repo-named folder, which was made for these files.
    for parent in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        p = parent
        while p != base and p.is_relative_to(base) and p.is_dir() and not any(p.iterdir()):
            p.rmdir()
            p = p.parent
    if item.get("folder_name") and base.name == item["folder_name"] and base.is_dir():
        cache = base / ".cache"
        if not any(x for x in base.iterdir() if x != cache):
            shutil.rmtree(cache, ignore_errors=True)
            with contextlib.suppress(OSError):
                base.rmdir()
    return deleted
