"""Optional, user-space Strata Terminal integration for ControlDeck.

This feature manages only the Strata CLI installed under ControlDeck's data directory.
It does not change the active LLM runtime, download a model, run a server, or
delete the user's model library. Upstream code is executed ONLY after an explicit
authenticated add-on install action; sources are fixed server-side.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.config import data_dir
from app.features.part_env import part_env
from app.platforms import host
from app.web_collector import egress, github_api

logger = logging.getLogger(__name__)

RELEASE_REPO = "Niko1221/Strata"
INSTALLER_URL = "https://github.com/Niko1221/Strata/releases/latest/download/install.sh"
LATEST_API = "https://api.github.com/repos/Niko1221/Strata/releases/latest"
ENGINE_BACKEND = "STRATA_ENGINE_BACKEND"
_INSTALLER_HOSTS = egress.GITHUB_DOWNLOAD   # github.com から配布の CDN（githubusercontent.com）へ移る


class StrataError(RuntimeError):
    """Error safe to display in the add-on UI."""


def _root() -> Path:
    return data_dir().resolve() / "runtimes" / "strata"


def _home() -> Path:
    return _root() / "home"


def _binary() -> Path:
    return _home() / ".local" / "bin" / "strata"


def binary_path() -> Path:
    return _binary()


def _marker() -> Path:
    return _root() / "managed.json"


def _env() -> dict[str, str]:
    env = part_env()
    home = _home()
    env.update({
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "STRATA_HOME": str(home / ".strata"),
        "PATH": str(home / ".local" / "bin") + os.pathsep + env.get("PATH", "/usr/bin:/bin"),
    })
    return env


def launch_env() -> dict[str, str]:
    """モデルの起動と目録の読み取りに使う環境。AMD の GPU だけの PC では、エンジンの種類（hip）を先に渡す。

    渡さないと Strata は目録の行ごとに rocminfo を呼び直す。続けて呼ぶと 1 回約 1 秒かかり（ROCm が GPU を閉じて開き直す）、
    100 行の目録で 100 秒を超えて、目録の読み取り（90 秒）と要求時の起動（420 秒）が時間切れになる。渡すと 2〜6 秒
    （2026-12-26 本番の R9700・Strata 0.2.42 と 0.2.44 で実測）。
    導入と更新には渡さない（Strata は「利用者が選んだ」と扱い、GPU を替えたときの確認を飛ばす）。"""
    from app.models_mgmt import strata_catalog

    env = _env()
    if strata_catalog.gpu_vendors() == {strata_catalog.AMD_VENDOR}:
        env.setdefault(ENGINE_BACKEND, "hip")
    return env


UNSUPPORTED = "Strata が動くのは Linux（x86_64）と、Apple Silicon の Mac（macOS 15 以降）です"


def available() -> bool:
    return host.supports_strata()


def installed() -> bool:
    return _marker().is_file() and _binary().is_file() and os.access(_binary(), os.X_OK)


def _run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    if not installed():
        raise StrataError("AONEXIS管理のStrataは導入されていません")
    try:
        return subprocess.run([str(_binary()), *args], env=_env(), capture_output=True,
                              text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StrataError("Strataコマンドが失敗またはタイムアウトしました") from exc


def _version() -> str:
    if not installed():
        return ""
    try:
        result = _run(["--version"], timeout=15)
        if result.returncode == 0:
            return (result.stdout or result.stderr).strip().splitlines()[0][:100]
    except (StrataError, IndexError):
        pass
    return ""


def runtime_status() -> dict:
    supported = available()
    state = installed()
    return {
        "installed": state,
        "version": _version(),
        "available": supported or state,
        "reason": "" if supported else UNSUPPORTED,
        "cli_path": str(_binary()) if state else "",
        "models_dir": str(data_dir().resolve() / "models" / "strata"),
        "warning": "モデルの取得・起動は明示操作が必要です。既存のllama.cppは変更しません。",
    }


def _download_installer() -> bytes:
    try:
        # 取得先は INSTALLER_URL のホスト（とそのリダイレクト先で許したもの）だけ。上限は egress が見る（誤公開で RAM・ディスクを埋めない）
        payload = egress.pinned_get_sync(INSTALLER_URL, hosts=_INSTALLER_HOSTS, limit=2_000_000, timeout=120,
                                         headers={"User-Agent": "ControlDeck-Strata-Addon"})
    except Exception as exc:
        raise StrataError("公式Strataインストーラーを取得できません") from exc
    if len(payload) > 2_000_000 or not payload.startswith((b"#!/", b"# ")):
        raise StrataError("公式インストーラーの形式またはサイズが不正です")
    return payload


def _install() -> dict:
    if not available():
        raise StrataError(UNSUPPORTED)
    if installed():
        raise StrataError("Strataは導入済みです。更新ボタンを使用してください")
    root = _root()
    home = _home()
    if root.is_symlink() or home.is_symlink():
        raise StrataError("Strata管理ディレクトリにシンボリックリンクは使用できません")
    home.mkdir(parents=True, exist_ok=True)
    # Upstream may suggest a model path inside HOME; point it at a separate,
    # retained model library so deleting the runtime never deletes user weights.
    models = data_dir().resolve() / "models" / "strata"
    models.mkdir(parents=True, exist_ok=True)
    default_models = home / "Documents" / "Strata" / "Models"
    default_models.parent.mkdir(parents=True, exist_ok=True)
    if not default_models.exists() and not default_models.is_symlink():
        default_models.symlink_to(models, target_is_directory=True)
    payload = _download_installer()
    with tempfile.TemporaryDirectory(prefix="strata-installer-", dir=root) as temp:
        script = Path(temp) / "install.sh"
        script.write_bytes(payload)
        try:
            result = subprocess.run(["/bin/sh", str(script)], env=_env(), cwd=root,
                                    capture_output=True, text=True, timeout=900,
                                    stdin=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StrataError("Strataのインストールに失敗またはタイムアウトしました") from exc
    if result.returncode != 0 or not _binary().is_file():
        detail = (result.stderr or result.stdout)[-500:].strip()
        raise StrataError(f"Strataインストーラーが失敗しました: {detail[:300]}")
    _marker().write_text(json.dumps({"repo": RELEASE_REPO, "managed": True}), encoding="utf-8")
    return runtime_status()


async def install_stream(job=None) -> dict:
    if job:
        job.set_progress("Strata公式Terminalをユーザー領域へ導入中", 0, 1)
    return await asyncio.to_thread(_install)


_TROUBLE = re.compile(r"\b(?:failed|did not|could not|cannot|refused|error)\b", re.IGNORECASE)


def _update_failure(result: subprocess.CompletedProcess) -> str:
    """更新が通らなかった訳。Strata はエンジンを種類ごとに順に更新し、失敗の行の後にも、うまくいった種類と「既定の整え直し」の覚え書きを続けて出す。
    出力の終わりだけを見せると、失敗していない行が失敗に見える（2027-01-02 の自動更新）。失敗を言う行を選んで見せる。"""
    lines = [" ".join(line.split()) for line in f"{result.stderr or ''}\n{result.stdout or ''}".splitlines() if line.strip()]
    trouble = [line for line in lines if _TROUBLE.search(line) and "auto-refresh defaults" not in line]
    logger.warning("strata update が終了コード %s で終わりました: %s", result.returncode, " / ".join(lines)[-4000:])
    why = " / ".join(line[:200] for line in trouble[:3]) or " / ".join(lines)[-300:]
    # 6 = 新しいエンジンの試し起動などに失敗して、前の版のまま（Strata の update_cmd の終了コード）
    head = "一部のエンジンを更新できませんでした（前の版のまま使えます）" if result.returncode == 6 else "Strata更新に失敗しました"
    return f"{head}: {why}"


def _update() -> dict:
    if not installed():
        raise StrataError("管理導入済みStrataがありません")
    result = _run(["update", "--yes"], timeout=1800)
    if result.returncode != 0:
        # Upstream exit 7 means an active model needs an explicit stop; never
        # interrupt existing inference as an implicit side effect of Update.
        if result.returncode == 7:
            raise StrataError("Strataモデルが稼働中です。モデルを停止してから更新してください")
        raise StrataError(_update_failure(result))
    return runtime_status()


async def update_stream(job=None) -> dict:
    if job:
        job.set_progress("Strata更新を確認・適用中", 0, 1)
    return await asyncio.to_thread(_update)


def _release_status() -> dict:
    current = _version()
    state = {"installed_tag": current, "latest_tag": "", "update_available": False,
             "published_at": "", "error": ""}
    try:
        metadata = json.loads(github_api.get_sync(
            LATEST_API, hosts=egress.GITHUB_API, limit=2_000_000,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ControlDeck-Strata-Addon"}))
        tag = str(metadata.get("tag_name") or "")
        state["latest_tag"] = tag
        state["published_at"] = str(metadata.get("published_at") or "")
        current_versions = re.findall(r"[0-9]+[.][0-9]+[.][0-9]+", current)
        latest_versions = re.findall(r"[0-9]+[.][0-9]+[.][0-9]+", tag)
        if current_versions and latest_versions:
            state["update_available"] = tuple(map(int, latest_versions[0].split("."))) > tuple(
                map(int, current_versions[0].split(".")))
    except Exception as exc:
        state["error"] = "GitHubのリリース情報を取得できません" + (f"（{github_api.note(exc)}）" if github_api.note(exc) else "")
    return state


async def available_update() -> dict:
    return await asyncio.to_thread(_release_status)


def uninstall() -> dict:
    from app.models_mgmt.runtime_policy import get_policy
    if get_policy().selected_runtime == "strata":
        raise StrataError("Strataを削除する前に共通設定でllama.cppなどへ切り替えてください")
    if not installed():
        raise StrataError("AONEXIS管理のStrataがありません")
    result = _run(["launch", "--status", "--output", "json"], timeout=30)
    # Refuse destructive cleanup unless a reliable machine-readable status is available.
    if result.returncode != 0:
        raise StrataError("稼働状態を確認できません。Strataを停止してから削除してください")
    try:
        state = json.loads(result.stdout.splitlines()[0])
    except (ValueError, TypeError) as exc:
        raise StrataError("稼働状態を解釈できません。Strataを停止してから削除してください") from exc
    if not isinstance(state, dict) or not isinstance(state.get("running"), list):
        raise StrataError("稼働状態が不明です。Strataを停止してから削除してください")
    from app.models_mgmt import strata_flash, strata_gateway
    if state["running"] or any(cfg.get("family") == strata_flash.FAMILY and strata_gateway._unit_active(alias)
                               for alias, cfg in strata_gateway._read().items()):
        raise StrataError("Strataモデルが稼働中です。停止してから削除してください")
    # Delete only the CLI and managed engine. Never delete downloaded models,
    # shared GGUF libraries, configurations or a Strata installation on PATH.
    for file in (_binary(), _marker()):
        if file.is_symlink() or file.is_file():       # 命令は本体への symlink（消えるのは symlink だけ）
            file.unlink()
    flash_root = _root() / "flash"
    if flash_root.is_dir() and not flash_root.is_symlink():
        shutil.rmtree(flash_root)
    for subdir in (_home() / ".local" / "share" / "strata" / name for name in ("terminal", "components")):
        if subdir.is_dir() and not subdir.is_symlink():
            shutil.rmtree(subdir)
    return runtime_status()
