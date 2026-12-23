"""Lean 4 の toolchain を ControlDeck の管理領域（data/tools/lean）へ入れる機能。

目的: Nexarch の「検証の段」（`lean_check`・`prove` の役割。docs/PLAN-nexarch-team.md「Lean 4 の形式検証」）が、
合否を LLM でなく Lean の照合器に決めさせるための実行環境。root 不要（ユーザー空間）。
  - 取得は Lean 公式の GitHub Release（leanprover/lean4）の tar.zst だけ。URL と sha256 は CATALOG に固定
    （最新を勝手に取らない）。更新するときは人が動作を確かめて CATALOG を書き換える。
  - elan は使わない。elan は自分で別の配布元（release.lean-lang.org）から toolchain を取りに行き、ControlDeck の
    外への出口（egress）と sha256 の固定を通らないため。固定した版の toolchain（lean・lake を同梱）を直接入れ、
    `lean` / `lake` をそのパスで呼ぶ（プロジェクトの `lean-toolchain` ファイルは読まない）。
  - Mathlib は入れない（任意の後の段）。`import` できるのは Lean 本体の Init・Std だけ（lean_check 側で制限）。
  - 外への取得は利用者が設定の画面で「入れる」を押したときだけ（自動更新にも入れない）。取得の前に
    ensure_external_allowed（秘密の会話の中なら止まる）を通す。egress の固定ホストの取得（pinned_stream_sync）を使う。
  - tar.zst は sha256 を確かめてから `zstd -dc`（argv・shell なし）で伸ばし、tarfile のストリームで
    パスが展開先の外へ出ない・リンクが外を指さない・特殊ファイルを含まない、を検査して展開する。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from typing import Callable

FEATURE_ID = "lean-toolchain"

# 互換の目録（版の固定）。sha256 は GitHub の Release の asset の digest（2026-12-10 に取得した実物とも一致を確認）。
CATALOG = {
    "version": "4.36.0",
    "url": "https://github.com/leanprover/lean4/releases/download/v4.36.0/lean-4.36.0-linux.tar.zst",
    "sha256": "2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb",
    "top_dir": "lean-4.36.0-linux",
    "max_bytes": 700 * 1024 * 1024,
    "hosts": ("github.com", ".githubusercontent.com"),
    # 参考（使わない）: elan の最新 Release は v4.5.0（elan-x86_64-unknown-linux-gnu.tar.gz・5350019 バイト）
}

STATE_FILE = ".controldeck-lean.json"
MAX_MEMBERS = 200_000
MAX_EXPANDED = 6 * 1024 * 1024 * 1024
MEMBER_RE = re.compile(r"^[A-Za-z0-9._+@~=,-]{1,200}$")

GUIDE = "設定 → 機能と拡張 → Lean 4（形式検証）を導入してください"


class LeanToolchainError(RuntimeError):
    pass


def _data() -> Path:
    from app.config import data_dir

    return Path(data_dir()).resolve()


def root_dir(data: Path | None = None) -> Path:
    return (data.resolve() if data is not None else _data()) / "tools" / "lean"


def toolchain_dir(root: Path | None = None) -> Path:
    return (root or root_dir()) / "toolchain"


def lean_path(root: Path | None = None) -> Path:
    return toolchain_dir(root) / "bin" / "lean"


def lake_path(root: Path | None = None) -> Path:
    return toolchain_dir(root) / "bin" / "lake"


def read_state(root: Path | None = None) -> dict:
    try:
        raw = json.loads(((root or root_dir()) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_state(root: Path, state: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    temp = root / (STATE_FILE + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, root / STATE_FILE)


def installed(root: Path | None = None) -> bool:
    root = root or root_dir()
    return lean_path(root).is_file() and lake_path(root).is_file() and os.access(lean_path(root), os.X_OK)


# ---------------------------------------------------------------- 取得・展開

def _fetch(url: str, destination: Path, max_bytes: int) -> None:
    """公式の tar.zst を取得する。呼ぶのは利用者のボタン操作のジョブだけ。試験では差し替える。"""
    from urllib.parse import urlsplit

    from app.security.offline import ensure_external_allowed

    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "github.com":
        raise LeanToolchainError("取得先が目録の外です")
    ensure_external_allowed("Lean 4 の取得")
    from app.web_collector import download

    try:
        download.pinned_download_sync(url, destination, hosts=CATALOG["hosts"], limit=max_bytes, timeout=120)
    except download.TooLarge as exc:
        raise LeanToolchainError("取得したファイルが大きすぎます") from exc


def verify_sha256(path: Path, expected: str) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise LeanToolchainError("取得したファイルの sha256 が目録と一致しません（取り込みを中止しました）")


def safe_extract_tar(stream, target: Path, *, top_dir: str) -> None:
    """tar のストリームを target へ展開する。パスの逃げ出し・絶対パス・外を指すリンク・特殊ファイル・大きすぎるものは断る。
    すべてのメンバーは top_dir の下になければならず、展開では top_dir を外して target 直下へ置く。"""
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    count = 0
    total = 0
    deferred_links: list[tuple[Path, str, bool]] = []
    with tarfile.open(fileobj=stream, mode="r|") as bundle:
        for member in bundle:
            count += 1
            total += max(0, member.size)
            if count > MAX_MEMBERS or total > MAX_EXPANDED:
                raise LeanToolchainError("tar の中身が多すぎる・大きすぎます")
            name = member.name
            posix = PurePosixPath(name)
            if name.startswith("/") or "\\" in name or ".." in posix.parts or not posix.parts:
                raise LeanToolchainError(f"tar の中のパスが不正です（{name[:80]}）")
            parts = [p for p in posix.parts if p != "."]
            if not parts:
                continue
            if parts[0] != top_dir:
                raise LeanToolchainError(f"tar の中身が想定と違います（{name[:80]}）")
            rel = parts[1:]
            if not rel:
                continue
            if any(not MEMBER_RE.match(p) for p in rel):
                raise LeanToolchainError(f"tar の中の名前が不正です（{name[:80]}）")
            dest = target.joinpath(*rel)
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isreg():
                dest.parent.mkdir(parents=True, exist_ok=True)
                source = bundle.extractfile(member)
                if source is None:
                    raise LeanToolchainError(f"tar の中身を読めません（{name[:80]}）")
                with source, dest.open("wb") as out:
                    shutil.copyfileobj(source, out)
                dest.chmod(0o755 if member.mode & 0o111 else 0o644)
            elif member.issym() or member.islnk():
                link = member.linkname
                link_path = PurePosixPath(link)
                if member.islnk():   # ハードリンクは top_dir 相対で解決する
                    inner = [p for p in link_path.parts if p != "."]
                    if not inner or inner[0] != top_dir or ".." in inner:
                        raise LeanToolchainError(f"tar の中のリンクが不正です（{name[:80]}）")
                    deferred_links.append((dest, str(Path(target, *inner[1:])), True))
                else:
                    if link_path.is_absolute() or "\\" in link:
                        raise LeanToolchainError(f"tar の中のリンクが不正です（{name[:80]}）")
                    resolved = os.path.normpath(os.path.join(os.path.dirname(dest), link))
                    if os.path.commonpath([str(target), resolved]) != str(target):
                        raise LeanToolchainError(f"tar の中のリンクが展開先の外を指します（{name[:80]}）")
                    deferred_links.append((dest, link, False))
            else:
                raise LeanToolchainError(f"tar の中に不正な種類があります（{name[:80]}）")
    for dest, link, hard in deferred_links:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        if hard:
            shutil.copyfile(link, dest)
        else:
            os.symlink(link, dest)


def _extract_zst(archive: Path, target: Path, *, top_dir: str, zstd: str | None = None) -> None:
    exe = zstd or shutil.which("zstd")
    if not exe:
        raise LeanToolchainError("zstd が見つかりません（sudo apt install zstd）")
    proc = subprocess.Popen([exe, "-dc", "--", str(archive)], stdout=subprocess.PIPE,  # noqa: S603 - argv・shell なし
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        assert proc.stdout is not None
        safe_extract_tar(proc.stdout, target, top_dir=top_dir)
        # tar の終わりの後の余りを読み捨てて zstd の終了を待つ
        while proc.stdout.read(1024 * 1024):
            pass
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.wait()
    if proc.returncode != 0:
        raise LeanToolchainError("zstd の展開に失敗しました（ファイルが壊れています）")


def install(*, root: Path | None = None, fetch: Callable[[str, Path, int], None] | None = None,
            run: Callable = subprocess.run) -> dict:
    """固定した版の toolchain を root/toolchain へ入れる（導入も修復も同じ）。入っていて版が同じなら何もしない。
    外部から取得する。呼ぶのは利用者のボタン操作のジョブだけ。"""
    root = root or root_dir()
    spec = CATALOG
    if installed(root) and read_state(root).get("version") == spec["version"]:
        return status(root)
    root.mkdir(parents=True, exist_ok=True)
    staging = root / ".staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        archive = staging / "lean.tar.zst"
        (fetch or _fetch)(spec["url"], archive, spec["max_bytes"])
        verify_sha256(archive, spec["sha256"])
        _extract_zst(archive, staging / "x", top_dir=spec["top_dir"])
        archive.unlink()
        if not (staging / "x" / "bin" / "lean").is_file() or not (staging / "x" / "bin" / "lake").is_file():
            raise LeanToolchainError("tar の中身が想定と違います（bin/lean・bin/lake が無い）")
        target = toolchain_dir(root)
        if target.exists():
            shutil.rmtree(target)
        shutil.move(str(staging / "x"), str(target))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    # 動作の確認（lean --version）。argv・shell なし
    try:
        result = run([str(lean_path(root)), "--version"], capture_output=True, text=True, timeout=60, check=False,
                     stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LeanToolchainError(f"lean を実行できませんでした（{exc}）") from exc
    if result.returncode != 0 or spec["version"] not in (result.stdout or ""):
        raise LeanToolchainError(f"lean の版の確認に失敗しました（{(result.stdout or result.stderr or '').strip()[:120]}）")
    _write_state(root, {"version": spec["version"], "sha256": spec["sha256"], "url": spec["url"]})
    return status(root)


def uninstall(root: Path | None = None) -> None:
    """管理領域の Lean だけを消す（data/tools/lean の外は消さない）。"""
    root = root or root_dir()
    if root.name != "lean" or root.parent.name != "tools":
        raise LeanToolchainError("削除対象が管理領域の外です")
    if root.exists():
        shutil.rmtree(root)


def _size(path: Path) -> int:
    total = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def status(root: Path | None = None) -> dict:
    root = root or root_dir()
    state = read_state(root)
    ok = installed(root)
    return {"installed": ok, "root": str(root), "version": state.get("version", "") if ok else "",
            "catalog_version": CATALOG["version"], "size_bytes": _size(toolchain_dir(root)) if ok else 0,
            "zstd": bool(shutil.which("zstd")),
            "bwrap": bool(shutil.which("bwrap"))}
