from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from app.addon_runtime.auth import RuntimePrincipal
from app.addon_runtime.service import RuntimeAuthorityError, principal_user_id
from app.config import data_dir
from app.files import service as files
from app.jobs import service as jobs
from app.jsonfile import write_json

GRANT_TTL_SECONDS = 60 * 60
MAX_TRANSFER_BYTES = 1024 * 1024 * 1024
_INLINE_RASTER_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})


logger = logging.getLogger(__name__)


class GrantError(RuntimeError):
    pass


class StagedTooLarge(GrantError):
    pass


# --- Job に閉じた預かり物（staged）。Add-on が自分の小さなデータ（音声など）を Host に預け、その Job と、
# Job の中で承認済みの委譲先だけが読める短命の read grant を受け取る。中身は addon-staged/ に 0600 で置く。
STAGED_MAX_BYTES = 50 * 1024 * 1024
STAGED_TTL_SECONDS = 30 * 60
STAGED_MAX_PER_JOB = 4
STAGED_MAX_TOTAL_BYTES = 512 * 1024 * 1024
STAGED_ORPHAN_SECONDS = 60 * 60
# 宣言の種類 -> (先頭バイトの検査, 拡張子)。宣言と中身が食い違えば断る。
STAGED_AUDIO_TYPES: dict[str, str] = {
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
    "audio/flac": "flac", "audio/x-flac": "flac",
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "m4a",
    "audio/ogg": "ogg", "audio/webm": "webm",
}
_STAGED_LOCK = threading.Lock()
_staged_jobs: set[str] = set()
_last_sweep = 0.0


def _root(name: str) -> Path:
    root = data_dir() / name
    if root.is_symlink():
        raise GrantError("Add-on file storageをsymlinkにはできません")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    resolved = root.resolve()
    info = resolved.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise GrantError("Add-on file storageのownerまたはmodeが不正です")
    return resolved


def _id(value: str) -> str:
    value = value.removeprefix("grant:")
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise GrantError("grant/output IDが不正です") from exc


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    write_json(path, value, indent=None)


def _read(path: Path) -> dict[str, Any]:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise GrantError("grant metadataが不正です")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise GrantError("grant metadataが不正です")
        return value
    except FileNotFoundError as exc:
        raise GrantError("grant/outputが見つかりません") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise GrantError("grant metadataが不正です") from exc


def create(addon_id: str, owner_user_id: int, path: str, kind: str) -> dict[str, Any]:
    if kind not in {"read", "export"}:
        raise GrantError("grant kindが不正です")
    resolved = files.resolve(path)
    if kind == "read" and not resolved.is_file():
        raise GrantError("read grantにはfileを選択してください")
    if kind == "export" and not resolved.is_dir():
        raise GrantError("export grantにはdirectoryを選択してください")
    info = resolved.stat()
    if kind == "read" and info.st_size > MAX_TRANSFER_BYTES:
        raise GrantError("read grantのfile sizeが上限を超えています")
    grant_id = str(uuid.uuid4())
    now = time.time()
    value = {
        "id": grant_id,
        "addon_id": addon_id,
        "owner_user_id": owner_user_id,
        "kind": kind,
        "path": str(resolved),
        "name": resolved.name,
        "size": info.st_size if kind == "read" else None,
        "device": info.st_dev,
        "inode": info.st_ino,
        "mtime_ns": info.st_mtime_ns,
        "created_at": now,
        "expires_at": now + GRANT_TTL_SECONDS,
    }
    _atomic_json(_root("addon-grants") / f"{grant_id}.json", value)
    return public_metadata(value)


# --- ほかの機械へ貸した実行（addons/lending.py）が使う資料と書き出し先。data/addon-lending/ の中だけを指せる。
# 場所を決めるのは Host だけで、頼んだ側の文字列は path にならない。
LENDING_DIR = "addon-lending"


def lending_root() -> Path:
    return _root(LENDING_DIR)


def _lent_path(path: Path) -> Path:
    """渡す箱・預かった資料の実体。lending_root() の中の、symlink を通らない場所だけ。"""
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise GrantError("grant対象を安全に解決できません") from exc
    if resolved != path or lending_root() not in resolved.parents:
        raise GrantError("grant対象を安全に解決できません")
    return resolved


def create_lent(addon_id: str, owner_user_id: int, path: Path, kind: str, *, job_id: str, name: str) -> str:
    """貸した実行 1 回ぶんの grant。name は Add-on に見せるファイル名（置き場所の名前とは別）。grant の id を返す。"""
    resolved = _lent_path(path)
    if kind not in {"read", "export"} or not (resolved.is_file() if kind == "read" else resolved.is_dir()):
        raise GrantError("grant kindが不正です")
    info = resolved.stat()
    grant_id = str(uuid.uuid4())
    now = time.time()
    _atomic_json(_root("addon-grants") / f"{grant_id}.json", {
        "id": grant_id, "addon_id": addon_id, "owner_user_id": owner_user_id, "kind": kind,
        "path": str(resolved), "name": name, "size": info.st_size if kind == "read" else None,
        "device": info.st_dev, "inode": info.st_ino, "mtime_ns": info.st_mtime_ns,
        "created_at": now, "expires_at": now + GRANT_TTL_SECONDS, "lent": True, "job_id": job_id,
    })
    return f"grant:{grant_id}"


def purge_lent(job_id: str | None = None, *, kind: str | None = None) -> None:
    """貸した実行の grant と、その委譲先向けの写しを消す。job_id なしなら期限の切れた物すべて。"""
    now = time.time()
    for meta_path in _root("addon-grants").glob("*.json"):
        try:
            value = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(value, dict) or not value.get("lent") or (kind is not None and value.get("kind") != kind):
            continue
        if value.get("job_id") == job_id or (job_id is None and float(value.get("expires_at", 0)) <= now):
            meta_path.unlink(missing_ok=True)


def committed_in(folder: Path, *, since: float) -> list[dict[str, Any]]:
    """folder へ確定した書き出し（commit_output の記録）を、確定した順に返す。貸した実行から委譲された Add-on の書き出しも含む。"""
    found: list[dict[str, Any]] = []
    for meta_path in _root("addon-assets").glob("*.json"):
        try:
            if meta_path.stat().st_mtime < since:
                continue
            value = _read(meta_path)
        except (OSError, GrantError):
            continue
        if Path(str(value.get("path", ""))).parent == folder:
            found.append(value)
    return sorted(found, key=lambda value: float(value.get("created_at", 0)))


def forget_committed(asset_id: str) -> None:
    """渡し終えて実体を消した書き出しの記録を消す。"""
    (_root("addon-assets") / f"{_id(asset_id.removeprefix('asset:'))}.json").unlink(missing_ok=True)


def _subject_user_id(principal: RuntimePrincipal) -> int:
    if principal.subject.startswith("job:"):
        job = jobs.get(principal.subject.removeprefix("job:"))
        if job is None or not jobs.addon_owns(job, principal.addon_id) or job.owner_user_id is None:
            raise GrantError("service tokenのJob ownerを解決できません")
        return job.owner_user_id
    try:
        return principal_user_id(principal)
    except RuntimeAuthorityError as exc:
        raise GrantError("service token subjectをgrant ownerに解決できません") from exc


def load(grant_id: str, principal: RuntimePrincipal, *, kind: str | None = None) -> dict[str, Any]:
    normalized_grant_id = f"grant:{_id(grant_id)}"
    if principal.grant_ids is not None and normalized_grant_id not in principal.grant_ids:
        raise GrantError("grantが見つかりません")
    value = _read(_root("addon-grants") / f"{_id(normalized_grant_id)}.json")
    check_holder(value, principal)
    if float(value.get("expires_at", 0)) <= time.time():
        raise GrantError("grantの有効期限が切れています")
    if kind is not None and value.get("kind") != kind:
        raise GrantError("grant kindが一致しません")
    return value


def check_holder(value: dict[str, Any], principal: RuntimePrincipal) -> None:
    """持ち主・Add-on・（預かり物なら）その Job の確かめ。期限は見ない: 期限のうちに load した物を、同じ仕事の間だけ使い直すとき
    （相手の機械のゲームが終わるのを待った後のやり直し。addons/remote_run.py）にも、毎回通す。"""
    if value.get("addon_id") != principal.addon_id or value.get("owner_user_id") != _subject_user_id(principal):
        raise GrantError("grantが見つかりません")
    if value.get("staged"):
        _check_staged_scope(value, principal)


def _principal_job_id(principal: RuntimePrincipal) -> str | None:
    if principal.subject.startswith("job:"):
        return principal.subject.removeprefix("job:")
    if principal.subject.startswith("delegated:"):
        # delegated:{呼ぶ側}:{Host Job}。相手 Add-on の実行は呼ぶ側の Job の名前で動く
        return principal.subject.rsplit(":", 1)[-1]
    return None


def _job_active(job_id: str) -> bool:
    job = jobs.get(job_id)
    return job is not None and job.status in {"queued", "running"}


def _check_staged_scope(value: dict[str, Any], principal: RuntimePrincipal) -> None:
    """預かり物は、その Job の資格（本人の Job 鍵・その Job の委譲先）だけが読める。Job が終われば読めない。"""
    job_id = value.get("job_id")
    if not isinstance(job_id, str) or _principal_job_id(principal) != job_id:
        raise GrantError("grantが見つかりません")
    if not _job_active(job_id):
        raise GrantError("grantの有効期限が切れています")


DELEGATED_GRANT_TTL_SECONDS = 10 * 60


def derive_for_delegate(
    grant_id: str, principal: RuntimePrincipal, *, target_addon_id: str, job_id: str,
) -> str:
    """呼ぶ側が持つ grant を、委譲先の Add-on 向けの短命な grant に写す（委譲の file 受け渡し）。

    元の grant は呼ぶ側の本人・Add-on のものとして検査する（load）。写しは同じ対象・同じ種類・同じ
    持ち主で、委譲先の id に結び、寿命は元の残りと 10 分の短いほう。元は変えない。"""
    original = load(grant_id, principal)
    if original.get("staged") and original.get("job_id") != job_id:
        raise GrantError("grantが見つかりません")
    now = time.time()
    derived_id = str(uuid.uuid4())
    value = dict(original)
    value.update({
        "id": derived_id,
        "addon_id": target_addon_id,
        "created_at": now,
        "expires_at": min(float(original["expires_at"]), now + DELEGATED_GRANT_TTL_SECONDS),
        "delegated_from": {"addon_id": principal.addon_id, "grant_id": f"grant:{original['id']}", "job_id": job_id},
    })
    _atomic_json(_root("addon-grants") / f"{derived_id}.json", value)
    return f"grant:{derived_id}"


def is_staged(grant_id: str) -> bool:
    try:
        return bool(_read(_root("addon-grants") / f"{_id(grant_id)}.json").get("staged"))
    except GrantError:
        return False


def public_metadata(value: dict[str, Any]) -> dict[str, Any]:
    display_name = "".join(character for character in str(value["name"]) if ord(character) >= 32 and ord(character) != 127)
    return {
        "grant_id": f"grant:{value['id']}",
        "kind": value["kind"],
        "name": display_name or "selected",
        "size": value.get("size"),
        "expires_at": value["expires_at"],
    }


def _staged_path(value: dict[str, Any]) -> Path:
    """預かり物の実体。addon-staged/ の中の通常ファイルで、作ったときの dev・inode・大きさと一致するものだけ。"""
    root = _root("addon-staged")
    path = Path(str(value.get("path", "")))
    try:
        info = path.lstat()
    except OSError as exc:
        raise GrantError("grant対象を安全に解決できません") from exc
    if (
        path.parent != root or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
        or info.st_dev != value["device"] or info.st_ino != value["inode"] or info.st_size != value["size"]
    ):
        raise GrantError("grant対象が選択後に変更されました")
    return path


def resolved_grant(value: dict[str, Any]) -> Path:
    if value.get("staged"):
        return _staged_path(value)
    try:
        resolved = _lent_path(Path(value["path"])) if value.get("lent") else files.resolve(value["path"])
        info = resolved.stat()
    except (FileNotFoundError, OSError, files.FileAccessError) as exc:
        raise GrantError("grant対象を安全に解決できません") from exc
    if (
        str(resolved) != value["path"]
        or info.st_dev != value["device"]
        or info.st_ino != value["inode"]
        or (value["kind"] == "read" and (
            info.st_size != value["size"] or info.st_mtime_ns != value["mtime_ns"]
        ))
    ):
        raise GrantError("grant対象が選択後に変更されました")
    return resolved


def create_output(
    principal: RuntimePrincipal,
    *,
    job_id: str,
    grant_id: str,
    filename: str,
    size: int,
    sha256: str | None,
    content_type: str | None,
) -> dict[str, Any]:
    if Path(filename).name != filename or filename in {"", ".", ".."}:
        raise GrantError("output filenameが不正です")
    if size < 0 or size > MAX_TRANSFER_BYTES:
        raise GrantError("output sizeが上限を超えています")
    destination = load(grant_id, principal, kind="export")
    resolved_grant(destination)
    output_id = str(uuid.uuid4())
    output_root = _root("addon-outputs")
    part = output_root / f"{output_id}.part"
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(descriptor)
    meta = {
        "id": output_id,
        "addon_id": principal.addon_id,
        "owner_user_id": _subject_user_id(principal),
        "job_id": job_id,
        "grant_id": grant_id,
        "filename": filename,
        "size": size,
        "sha256": sha256,
        "content_type": content_type or "application/octet-stream",
        "created_at": time.time(),
        "expires_at": time.time() + GRANT_TTL_SECONDS,
    }
    _atomic_json(output_root / f"{output_id}.json", meta)
    return {"output_id": output_id, "name": filename, "size": size, "received": 0}


def load_output(output_id: str, principal: RuntimePrincipal) -> tuple[dict[str, Any], Path, Path]:
    safe = _id(output_id)
    root = _root("addon-outputs")
    meta_path = root / f"{safe}.json"
    part = root / f"{safe}.part"
    value = _read(meta_path)
    if value.get("addon_id") != principal.addon_id or value.get("owner_user_id") != _subject_user_id(principal):
        raise GrantError("outputが見つかりません")
    if float(value.get("expires_at", 0)) <= time.time():
        part.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        raise GrantError("output stagingの有効期限が切れています")
    try:
        info = part.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise GrantError("output staging fileが不正です")
    except FileNotFoundError as exc:
        raise GrantError("outputが見つかりません") from exc
    return value, meta_path, part


def commit_output(output_id: str, principal: RuntimePrincipal) -> dict[str, Any]:
    value, meta_path, part = load_output(output_id, principal)
    if part.stat().st_size != value["size"]:
        raise GrantError("output uploadが完了していません")
    if value.get("sha256") and file_sha256(part) != value["sha256"]:
        raise GrantError("output checksumが一致しません")
    receipt = publish(part, load(value["grant_id"], principal, kind="export"), filename=value["filename"],
                      job_id=value["job_id"], content_type=value["content_type"])
    meta_path.unlink(missing_ok=True)
    return receipt


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def output_part(name: str) -> Path:
    """書き出しの途中のファイルの置き場（addon-outputs/）。"""
    return _root("addon-outputs") / f"{name}.part"


def asset_record(asset_id: str) -> dict[str, Any] | None:
    """確定した書き出し（`asset:<uuid>`）の記録。無ければ None。"""
    try:
        return _read(_root("addon-assets") / f"{_id(asset_id.removeprefix('asset:'))}.json")
    except GrantError:
        return None


def ensure_vacant(directory: Path, filename: str) -> None:
    if os.path.lexists(directory / filename):
        raise GrantError("同名のoutputがすでに存在します")


def publish(
    part: Path, destination_grant: dict[str, Any], *, filename: str, job_id: str | None, content_type: str,
    asset_id: str | None = None,
) -> dict[str, Any]:
    """中身を確かめた途中のファイルを、書き出し先（export grant）へ上書きせずに置き、asset として記録する。

    asset_id は、ほかの機械で確定した物を同じ id で受け取るとき（docs/addon-lending.md の「受け取り」）だけ渡す。"""
    if Path(filename).name != filename or filename in {"", ".", ".."}:
        raise GrantError("output filenameが不正です")
    asset_id = _id(asset_id.removeprefix("asset:")) if asset_id else str(uuid.uuid4())
    record_path = _root("addon-assets") / f"{asset_id}.json"
    if record_path.exists():
        raise GrantError("同じIDの成果物がすでにあります")
    destination_dir = resolved_grant(destination_grant)
    directory_fd = os.open(destination_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    local_name = f".control-deck-output-{uuid.uuid4().hex}.part"
    try:
        directory_info = os.fstat(directory_fd)
        if directory_info.st_dev != destination_grant["device"] or directory_info.st_ino != destination_grant["inode"]:
            raise GrantError("export grant対象が選択後に変更されました")
        try:
            os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise GrantError("同名のoutputがすでに存在します")
        local_fd = os.open(
            local_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        try:
            with part.open("rb") as source, os.fdopen(local_fd, "wb") as destination_stream:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    destination_stream.write(chunk)
                destination_stream.flush()
                os.fsync(destination_stream.fileno())
            # link is an atomic no-replace publish inside the granted
            # directory. Unlike replacing the central staging file, it also
            # works when the grant is on another filesystem.
            os.link(
                local_name,
                filename,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
            os.unlink(local_name, dir_fd=directory_fd)
            os.fsync(directory_fd)
        except BaseException:
            try:
                os.unlink(local_name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
        info = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
    finally:
        os.close(directory_fd)
    part.unlink(missing_ok=True)
    destination = destination_dir / filename
    _atomic_json(record_path, {
        "id": asset_id,
        "addon_id": destination_grant["addon_id"],
        "owner_user_id": destination_grant["owner_user_id"],
        "job_id": job_id,
        "path": str(destination),
        "name": destination.name,
        "size": info.st_size,
        "content_type": content_type,
        "device": info.st_dev,
        "inode": info.st_ino,
        "created_at": time.time(),
    })
    return {
        "asset_id": f"asset:{asset_id}",
        "job_id": job_id,
        "name": destination.name,
        "size": info.st_size,
        "content_type": content_type,
    }


def committed_image_receipt(
    asset_id: str, *, addon_id: str, owner_user_id: int, job_id: str,
) -> dict[str, Any]:
    """ホストが commit した画像の公開メタデータだけを返す。

    addon_id・owner_user_id・job_id は呼び出し元の認証済みコンテキストから渡す。
    この検査は配信や内容検査の代わりではない。配信時の会話権限やファイル同一性は別途検査する。
    """
    if not asset_id.startswith("asset:"):
        raise GrantError("画像の成果物が見つかりません")
    raw_id = asset_id[len("asset:"):]
    try:
        if str(uuid.UUID(raw_id)) != raw_id:
            raise ValueError("noncanonical asset id")
    except ValueError as exc:
        raise GrantError("画像の成果物が見つかりません") from exc
    record = _read(_root("addon-assets") / f"{raw_id}.json")
    if (
        record.get("id") != raw_id
        or record.get("addon_id") != addon_id
        or record.get("owner_user_id") != owner_user_id
        or record.get("job_id") != job_id
    ):
        raise GrantError("画像の成果物が見つかりません")
    content_type = record.get("content_type")
    size = record.get("size")
    name = record.get("name")
    if (
        not isinstance(content_type, str)
        or content_type not in _INLINE_RASTER_TYPES
        or type(size) is not int
        or not 0 < size <= MAX_TRANSFER_BYTES
        or not isinstance(name, str)
        or Path(name).name != name
        or name in {"", ".", ".."}
    ):
        raise GrantError("画像の成果物のメタデータが不正です")
    name = "".join(c for c in name if ord(c) >= 32 and ord(c) != 127)
    return {"asset_id": asset_id, "job_id": job_id, "name": name or "image",
            "size": size, "content_type": content_type}


def _staged_sniff(declared: str, head: bytes) -> bool:
    ext = STAGED_AUDIO_TYPES[declared]
    if ext == "wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == "flac":
        return head[:4] == b"fLaC"
    if ext == "mp3":
        return head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    if ext == "m4a":
        return head[4:8] == b"ftyp"
    if ext == "ogg":
        return head[:4] == b"OggS"
    return head[:4] == b"\x1a\x45\xdf\xa3"  # webm (EBML)


def _staged_metas() -> list[tuple[Path, dict[str, Any]]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    for meta_path in _root("addon-grants").glob("*.json"):
        try:
            value = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and value.get("staged"):
            found.append((meta_path, value))
    return found


def _audit_staged(action: str, addon_id: str, job_id: str, metadata: dict[str, Any], result: str = "success") -> None:
    """中身は記録しない。件数・大きさ・理由だけ。"""
    try:
        from app.audit import service as audit
        from app.database import SessionLocal
        with SessionLocal() as db:
            audit.record(db, action, username=f"addon:{addon_id}", resource_type="addon_staged",
                         resource_id=job_id, result=result, metadata={"job_id": job_id, **metadata})
    except Exception:  # 監査の失敗で掃除を止めない
        logger.warning("staged audit failed: %s", action)


def purge_staged(*, job_id: str | None = None, reason: str = "expired") -> int:
    """預かり物（と、その委譲先向けの写し）を消す。job_id なしなら、期限切れ・Job が終わったものすべて。"""
    removed = 0
    now = time.time()
    paths: dict[str, tuple[str, str]] = {}
    with _STAGED_LOCK:
        for meta_path, value in _staged_metas():
            vjob = str(value.get("job_id", ""))
            if job_id is not None and vjob != job_id:
                continue
            if job_id is None and float(value.get("expires_at", 0)) > now and _job_active(vjob):
                continue
            meta_path.unlink(missing_ok=True)
            if value.get("path"):
                paths[str(value["path"])] = (str(value.get("addon_id", "")), vjob)
            if "delegated_from" not in value:
                removed += 1
        for path, (addon_id, vjob) in paths.items():
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                logger.warning("staged file could not be removed")
            _audit_staged("addon.runtime.staged.purge", addon_id, vjob, {"reason": reason})
        if job_id is not None:
            _staged_jobs.discard(job_id)
        else:
            keep = {str(v.get("path")) for _p, v in _staged_metas()}
            for orphan in _root("addon-staged").glob("*"):
                try:
                    if str(orphan) not in keep and now - orphan.stat().st_mtime > STAGED_ORPHAN_SECONDS:
                        orphan.unlink(missing_ok=True)
                except OSError:
                    pass
    return removed


def discard_staged(value: dict[str, Any]) -> None:
    """預かり物の元の grant と、その写し（委譲先向け）と実体を消す。"""
    with _STAGED_LOCK:
        for meta_path, other in _staged_metas():
            if other.get("path") == value.get("path"):
                meta_path.unlink(missing_ok=True)
        try:
            Path(str(value["path"])).unlink(missing_ok=True)
        except OSError:
            logger.warning("staged file could not be removed")


def on_job_finished(job_id: str) -> None:
    """Job が終わったら、その Job の預かり物を消す（jobs の終端から呼ぶ。失敗しても Job は止めない）。"""
    if job_id in _staged_jobs:
        try:
            purge_staged(job_id=job_id, reason="job_finished")
        except Exception:
            logger.warning("staged purge on job end failed")


def sweep_staged(*, force: bool = False) -> int:
    global _last_sweep
    now = time.monotonic()
    if not force and now - _last_sweep < 30:
        return 0
    _last_sweep = now
    return purge_staged(reason="sweep")


def staged_stats() -> dict[str, int]:
    """診断用: 残っている預かり物の数と大きさ（元の grant だけ数える）。"""
    count = size = expired = 0
    now = time.time()
    for _path, value in _staged_metas():
        if "delegated_from" in value:
            continue
        count += 1
        size += int(value.get("size") or 0)
        if float(value.get("expires_at", 0)) <= now or not _job_active(str(value.get("job_id", ""))):
            expired += 1
    return {"count": count, "bytes": size, "stale": expired}


async def stage(
    principal: RuntimePrincipal, *, job_id: str, owner_user_id: int, local_only: bool,
    content_type: str, chunks: AsyncIterator[bytes],
) -> dict[str, Any]:
    """Job の資格を持つ本人が預けたデータを、その Job に閉じた read grant にする。"""
    declared = content_type.split(";")[0].strip().lower()
    if declared not in STAGED_AUDIO_TYPES:
        raise GrantError("預けられる種類は wav / flac / mp3 / m4a / ogg / webm の音声だけです")
    sweep_staged()
    root = _root("addon-staged")
    mine = [v for _p, v in _staged_metas()
            if v.get("job_id") == job_id and v.get("addon_id") == principal.addon_id and "delegated_from" not in v]
    if len(mine) >= STAGED_MAX_PER_JOB:
        raise GrantError("この Job に預けられる数の上限です")
    total = sum(int(v.get("size") or 0) for _p, v in _staged_metas() if "delegated_from" not in v)
    stage_id = str(uuid.uuid4())
    path = root / f"{stage_id}.{STAGED_AUDIO_TYPES[declared]}"
    received = 0
    head = b""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            async for chunk in chunks:
                received += len(chunk)
                if received > STAGED_MAX_BYTES:
                    raise StagedTooLarge("預けられる大きさの上限（50 MB）を超えています")
                if total + received > STAGED_MAX_TOTAL_BYTES:
                    raise GrantError("預かり物の合計の上限です")
                if len(head) < 16:
                    head += chunk[: 16 - len(head)]
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if received == 0 or not _staged_sniff(declared, head):
            raise GrantError("宣言した種類と中身が一致しません")
        info = path.stat()
        now = time.time()
        # 預けている間に Job が終わっていたら残さない
        if not _job_active(job_id):
            raise GrantError("Job はすでに終了しています")
        value = {
            "id": stage_id, "addon_id": principal.addon_id, "owner_user_id": owner_user_id, "kind": "read",
            "path": str(path), "name": f"staged.{STAGED_AUDIO_TYPES[declared]}", "size": info.st_size,
            "device": info.st_dev, "inode": info.st_ino, "mtime_ns": info.st_mtime_ns,
            "created_at": now, "expires_at": now + STAGED_TTL_SECONDS,
            "staged": True, "job_id": job_id, "local_only": local_only, "content_type": declared,
        }
        with _STAGED_LOCK:
            _atomic_json(_root("addon-grants") / f"{stage_id}.json", value)
            _staged_jobs.add(job_id)
        return public_metadata(value)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
