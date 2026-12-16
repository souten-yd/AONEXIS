"""One-time static checks at local model registration; never a trust verdict for chat."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from app.security import malware_scan

# Increment when the receipt can no longer be reused with the scan policy.
SCAN_VERSION = 1
MAX_ENTRIES = 4096


class RegistrationScanError(RuntimeError):
    pass


def _inventory(roots: tuple[Path, ...]) -> tuple[str, list[Path]]:
    """Snapshot local file identity without rereading large weight blobs."""
    digest = hashlib.sha256()
    entries = 0
    files: list[Path] = []
    pending = list(reversed(roots))
    while pending:
        path = pending.pop()
        info = path.lstat()
        entries += 1
        if entries > MAX_ENTRIES:
            raise RegistrationScanError("モデルフォルダのファイル数が登録時検査の上限を超えています")
        fields = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        digest.update(os.fsencode(path) + b"\0" + repr(fields).encode("ascii") + b"\0")
        if stat.S_ISDIR(info.st_mode):
            remaining = MAX_ENTRIES - entries - len(pending)
            children: list[Path] = []
            with os.scandir(path) as rows:
                for row in rows:
                    if len(children) >= remaining:
                        raise RegistrationScanError("モデルフォルダのファイル数が登録時検査の上限を超えています")
                    children.append(Path(row.path))
            pending.extend(sorted(children, reverse=True))
        elif stat.S_ISREG(info.st_mode):
            files.append(path)
        else:
            raise RegistrationScanError("モデルフォルダにリンクまたは通常のファイルでない項目があります")
    return digest.hexdigest(), files


def check_registration(roots: tuple[Path, ...], *, source: str, previous: dict | None = None) -> dict:
    """Reuse the inspection only for an unchanged registration input. Do not move caller-owned files."""
    try:
        fingerprint, files = _inventory(roots)
        if not files:
            raise RegistrationScanError("登録するモデルファイルが見つかりません")
        if (isinstance(previous, dict) and previous.get("version") == SCAN_VERSION
                and previous.get("fingerprint") == fingerprint):
            return previous.copy()
        results = [malware_scan.scan_file(path) for path in files]
        current, _ = _inventory(roots)
        if current != fingerprint:
            raise RegistrationScanError("検査中にモデルのファイルが変わりました。変更が終わってから登録してください")
    except OSError as exc:
        raise RegistrationScanError("モデルフォルダを検査できません。内容と権限を確認してください") from exc

    malware_scan.record_local_registration(source, results)
    failed = next((r for r in results if r.verdict == "blocked" or any(f.rule == "unreadable" for f in r.findings)), None)
    if failed:
        raise RegistrationScanError(
            f"モデルを登録できませんでした: {failed.name} に危険な内容、または読み取れない箇所があります。"
            "元のファイルは移動・削除していません。検査結果は診断で確認できます。")
    return {"version": SCAN_VERSION, "fingerprint": fingerprint, "files": len(results),
            "verdict": "warn" if any(r.verdict == "warn" for r in results) else "ok",
            "clamav": sorted({r.clamav for r in results})}
