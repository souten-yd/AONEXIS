"""One-time static checks at local model registration; never a trust verdict for chat."""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import time
from contextlib import contextmanager
from typing import Callable
from pathlib import Path

from app.platforms import host
from app.security import malware_scan

# Increment when the receipt can no longer be reused with the scan policy.
SCAN_VERSION = 2
# “Not inspected” is not “no findings”. Keep the rule local to registration.
INCOMPLETE_RULES = frozenset({
    "unreadable", "pickle-unreadable", "pickle-no-pickle", "pickle-too-large",
    "pickle-unresolved-import", "pickle-partial", "safetensors-malformed",
    "gguf-malformed", "gguf-template-large", "python-too-large", "python-unparseable",
})
MAX_ENTRIES = 4096
# Linux opens entries without read access (O_PATH). macOS has no such flag: a non-blocking open never waits on a FIFO.
_LOOK = getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK) | os.O_CLOEXEC
_LINK = "モデルフォルダにリンクまたは通常のファイルでない項目があります"


class RegistrationScanError(RuntimeError):
    pass


@contextmanager
def _root(path: Path):
    if not path.is_absolute() or ".." in path.parts:
        raise RegistrationScanError("登録には正規化済みの絶対パスが必要です")
    fd = os.open("/", _LOOK | os.O_DIRECTORY)
    try:
        for component in path.parts[1:]:
            child = os.open(component, _LOOK | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _inventory(roots: tuple[Path, ...], visit: Callable[[Path, int], None] | None = None) -> tuple[str, int]:
    """Walk via non-following file descriptors; never open a FIFO for reading."""
    digest = hashlib.sha256()
    entries = files = 0
    deadline = time.monotonic() + 120

    def walk(path: Path, fd: int, depth: int) -> None:
        nonlocal entries, files
        info = os.fstat(fd)
        entries += 1
        if entries > MAX_ENTRIES or depth > 32:
            raise RegistrationScanError("モデルフォルダのファイル数または深さが検査の上限を超えています")
        if time.monotonic() > deadline:
            raise RegistrationScanError("モデルフォルダの検査が時間上限を超えました")
        fields = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        digest.update(os.fsencode(path) + b"\0" + repr(fields).encode("ascii") + b"\0")
        if stat.S_ISDIR(info.st_mode):
            directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=fd)
            try:
                names = []
                with os.scandir(directory) as rows:
                    for row in rows:
                        if len(names) >= MAX_ENTRIES - entries:
                            raise RegistrationScanError("モデルフォルダのファイル数が検査の上限を超えています")
                        names.append(row.name)
                for name in sorted(names):
                    child = os.open(name, _LOOK | os.O_NOFOLLOW, dir_fd=directory)
                    try:
                        walk(path / name, child, depth + 1)
                    finally:
                        os.close(child)
            finally:
                os.close(directory)
        elif stat.S_ISREG(info.st_mode):
            files += 1
            if visit is not None:
                visit(path, fd)
                # atime may change due to the scan itself.
                now = os.fstat(fd)
                if (now.st_size, now.st_mtime_ns, now.st_ctime_ns) != fields[-3:]:
                    raise RegistrationScanError("検査中にモデルのファイルが変わりました")
        else:
            raise RegistrationScanError(_LINK)

    for path in roots:
        with _root(path) as fd:
            walk(path, fd, 0)
        if time.monotonic() > deadline:
            raise RegistrationScanError("モデルフォルダの検査が時間上限を超えました")
    return digest.hexdigest(), files


def check_registration(roots: tuple[Path, ...], *, source: str, previous: dict | None = None, names: dict[Path, str] | None = None) -> dict:
    """Reuse the inspection only for an unchanged registration input. Do not move caller-owned files.

    names: the real name of a file stored under another one (Hugging Face cache blobs have no extension, and the extension picks the check)."""
    try:
        if hasattr(os, "O_PATH") and not Path("/proc/self/fd").is_dir():
            raise RegistrationScanError("安全なフォルダ検査には /proc が必要です")
        fingerprint, files = _inventory(roots)
        if not files:
            raise RegistrationScanError("登録するモデルファイルが見つかりません")
        engine = shutil.which("clamdscan") or shutil.which("clamscan") or ""
        if (isinstance(previous, dict) and previous.get("version") == SCAN_VERSION
                and previous.get("fingerprint") == fingerprint and previous.get("clamav_engine") == engine
                and "error" not in (previous.get("clamav") or [])):
            return previous.copy()
        results = []

        def inspect(path: Path, fd: int) -> None:
            # Without a re-openable descriptor (macOS) the name is read; the inventories around the scan catch a swap.
            stable = Path(host.pinned_path(fd) or path)
            results.append(malware_scan.scan_file(stable, label=(names or {}).get(path, path.name), clamav_timeout=10))
            result = results[-1]
            result.path = str(path)
            if any(f.rule in INCOMPLETE_RULES for f in result.findings):
                result.add("blocked", "registration-inspection-incomplete", "登録に必要な形式別検査を完了できませんでした")

        scanned, _ = _inventory(roots, inspect)
        current, _ = _inventory(roots)
        if not fingerprint == scanned == current:
            raise RegistrationScanError("検査中にモデルのファイルが変わりました。変更が終わってから登録してください")
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RegistrationScanError(_LINK) from exc
        raise RegistrationScanError("モデルフォルダを検査できません。内容と権限を確認してください") from exc

    malware_scan.record_local_registration(source, results)
    failed = next((r for r in results if r.verdict == "blocked"), None)
    if failed:
        raise RegistrationScanError(
            f"モデルを登録できませんでした: {failed.name} は危険な内容を含むか、必要な検査を完了できませんでした。"
            "元のファイルは移動・削除していません。検査結果は診断で確認できます。")
    return {"version": SCAN_VERSION, "fingerprint": fingerprint, "files": len(results),
            "verdict": "warn" if any(r.verdict == "warn" for r in results) else "ok",
            "clamav": sorted({r.clamav for r in results}), "clamav_engine": engine}
