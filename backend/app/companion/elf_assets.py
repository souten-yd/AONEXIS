"""Validated, paired-device-only M5OS ELF assets; separate from legacy OTA."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from app.companion import firmware, registry
from app.config import data_dir

MAX_BYTES = 4 * 1024 * 1024
_SHA = re.compile(r"[a-f0-9]{64}")
_MARK = re.compile(rb"M5OS-APP:1\|[a-z0-9_-]{1,12}\|(?:stopwatch|cores3)\|\x00")
_lock = threading.RLock()


def _error(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def root(app_id: str) -> Path:
    return data_dir() / "companion" / "elf" / registry.check_id(app_id)


def plans(manifest: dict | None, assets: dict, app_id: str) -> dict[str, dict]:
    """Explicit ELF declarations only; no guessed assets or manifest URLs."""
    raw = manifest.get("elf") if manifest else None
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw or set(raw) - set(firmware.BOARDS):
        raise _error("manifest の elf は対応機種の表で指定してください")
    out = {}
    for board, entry in raw.items():
        name = f"{app_id}-{board}.elf"
        if not isinstance(entry, dict) or entry.get("file") != name or name not in assets:
            raise _error(f"Release に機種別の {name} がありません")
        sha = entry.get("sha256")
        size = entry.get("size")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise _error(f"{name} の sha256 が不正です")
        if type(size) is not int or not 52 <= size <= MAX_BYTES:
            raise _error(f"{name} の大きさが範囲外です（上限 4 MiB）")
        asset = assets[name]
        d = asset.get("digest")
        if d is not None and (not isinstance(d, str) or d.lower() != f"sha256:{sha}"):
            raise _error(f"{name} の sha256 が GitHub Release の digest と違います")
        if asset.get("size") is not None and asset["size"] != size:
            raise _error(f"{name} の大きさが GitHub Release と違います")
        out[board] = {"asset": asset, "sha256": sha, "size": size, "file": name}
    return out


def validate(app_id: str, board: str, data: bytes, plan: dict) -> None:
    if len(data) != plan["size"] or hashlib.sha256(data).hexdigest() != plan["sha256"]:
        raise _error("M5OS ELF の大きさまたは sha256 が一致しません")
    if (len(data) < 52 or data[:7] != b"\x7fELF\x01\x01\x01" or
            struct.unpack_from("<HHI", data, 16) != (3, 94, 1)):  # ET_DYN, Xtensa
        raise _error("M5OS 用の Xtensa ELF32 ではありません")
    entry, phoff = struct.unpack_from("<II", data, 24)
    ehsize, phsize, phnum = struct.unpack_from("<HHH", data, 40)
    if (ehsize != 52 or phsize != 32 or not 0 < phnum <= 32 or
            phoff < 52 or phoff + phnum * phsize > len(data)):
        raise _error("M5OS ELF の実行領域が不正です")
    valid_entry = False
    markers = set()
    for i in range(phnum):
        kind, offset, vaddr, _, filesz, memsz, flags, _ = struct.unpack_from("<8I", data, phoff + i * phsize)
        if kind != 1:   # PT_LOAD
            continue
        if offset + filesz > len(data) or filesz > memsz:
            raise _error("M5OS ELF の実行領域が不正です")
        if flags & 1 and vaddr <= entry < vaddr + filesz:
            valid_entry = True
        if not flags & 2:
            markers.update((offset + m.start(), m.group()) for m in _MARK.finditer(data, offset, offset + filesz))
    if not valid_entry:
        raise _error("M5OS ELF の起動入口がありません")
    expected = f"M5OS-APP:1|{app_id}|{board}|\0".encode("ascii")
    if len(markers) != 1 or next(iter(markers))[1] != expected or _MARK.findall(data) != [expected]:
        raise _error("M5OS ELF のアプリまたは対象機種が違います")


def _read(folder: Path) -> dict:
    try:
        data = json.loads((folder / "catalog.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _path(folder: Path, board: str, sha: str) -> Path:
    return folder / f"{board}-{sha}.elf"


def info(app_id: str, board: str, repo: str) -> dict | None:
    if board not in firmware.BOARDS or not repo:
        return None
    folder = root(app_id)
    m = _read(folder).get(board)
    if (not isinstance(m, dict) or m.get("repo") != repo or m.get("kind") != app_id or
            m.get("board") != board or not firmware.version_tuple(str(m.get("version", "")))):
        return None
    sha, size = m.get("sha256"), m.get("size")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha) or type(size) is not int or not 52 <= size <= MAX_BYTES:
        return None
    try:
        return m if _path(folder, board, sha).stat().st_size == size else None
    except OSError:
        return None


def load(app_id: str, board: str, repo: str, sha: str) -> tuple[dict, bytes] | None:
    with _lock:
        m = info(app_id, board, repo)
        if m is None or sha != m["sha256"]:
            return None
        try:
            with _path(root(app_id), board, sha).open("rb") as f:
                data = f.read(m["size"] + 1)
            if len(data) != m["size"] or hashlib.sha256(data).hexdigest() != sha:
                return None
            return m, data
        except OSError:
            return None


def check_version(app_id: str, repo: str, version: str, boards: dict) -> None:
    if boards and not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", version):
        raise _error("M5OS ELF の版は 1.2.3 の形で指定してください")
    for board in boards:
        m = info(app_id, board, repo)
        if m and firmware.version_tuple(version) < firmware.version_tuple(m["version"]):
            raise HTTPException(status_code=409, detail="今より古い M5OS ELF は登録できません")


def publish(app_id: str, repo: str, version: str, notes: str, results: dict) -> dict:
    """Complete app-level switch; no metadata is visible until all binaries exist."""
    if not results:
        return {}
    folder = root(app_id)
    with _lock:
        check_version(app_id, repo, version, results)
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=folder) as stage_name:
            stage = Path(stage_name)
            metadata = {}
            for board, (data, look) in results.items():
                sha = hashlib.sha256(data).hexdigest()
                filename = _path(stage, board, sha)
                filename.write_bytes(data)
                filename.replace(_path(folder, board, sha))
                metadata[board] = {"kind": app_id, "board": board, "repo": repo,
                                   "version": version, "size": len(data), "sha256": sha,
                                   "notes": notes[:300], "published_at": datetime.now(timezone.utc).isoformat(), **look}
            mfile = stage / "catalog.json"
            mfile.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
            mfile.replace(folder / "catalog.json")
        current = {_path(folder, b, m["sha256"]).name for b, m in metadata.items()}
        for file in folder.glob("*.elf"):
            if file.name not in current:
                try:
                    file.unlink()
                except OSError:
                    pass
        return metadata


def purge(app_id: str) -> bool:
    with _lock:
        folder = root(app_id)
        if not folder.is_dir():
            return False
        shutil.rmtree(folder)
        return True
