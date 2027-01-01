from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from app.addons import registry as addon_registry
from app.addons.schema import AddonManifestV2, load_manifest_file
from app.applications import systemd
from app.config import data_dir, get_config
from app.features import part_env, private_catalog
from app.platforms import host
from app.web_collector import download, egress, github_api

logger = logging.getLogger("control_deck.features")
PACKAGE_MANIFEST = "control-deck-feature.json"
MAX_METADATA_BYTES = 2 * 1024 * 1024
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


class ReleaseBundleError(RuntimeError):
    pass


class PackageManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(ge=1, le=1)
    feature_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    version: str = Field(min_length=1, max_length=64)
    platform: str = Field(pattern=r"^(linux|macos)$")
    architecture: str = Field(pattern=r"^(x86_64|arm64)$")
    entrypoint: str = Field(min_length=1, max_length=256)
    addon_manifest: str = Field(min_length=1, max_length=256)
    provision_args: list[str] = Field(default_factory=list, max_length=8)
    smoke_args: list[str] = Field(default_factory=lambda: ["doctor"], max_length=8)
    service_args: list[str] = Field(default_factory=lambda: ["serve"], max_length=8)
    health_url: HttpUrl

    @field_validator("version")
    @classmethod
    def valid_version(cls, value: str) -> str:
        if VERSION_RE.fullmatch(value) is None:
            raise ValueError("version contains unsupported characters")
        return value

    @field_validator("entrypoint", "addon_manifest")
    @classmethod
    def relative_file(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or value.startswith("."):
            raise ValueError("bundle paths must be normalized relative paths")
        return value

    @field_validator("provision_args", "smoke_args", "service_args")
    @classmethod
    def bounded_args(cls, value: list[str]) -> list[str]:
        if any(not item or len(item) > 128 or "\x00" in item or "\n" in item for item in value):
            raise ValueError("bundle arguments are invalid")
        return value

    @field_validator("health_url")
    @classmethod
    def loopback_health(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "http" or value.host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("health_url must use loopback HTTP")
        return value


def host_platform() -> tuple[str, str]:
    machine = platform.machine().lower()
    return (host.name, "x86_64" if machine in {"x86_64", "amd64"} else machine)


def _lifecycle_environment(feature_id: str, bundle_root: Path) -> dict[str, str]:
    """Build a minimal child environment without leaking host service secrets."""
    environment = {name: os.environ[name] for name in part_env.BASE if name in os.environ}
    environment.update(_runtime_environment(feature_id, bundle_root))
    return environment


def _run_lifecycle(
    label: str,
    entrypoint: Path,
    args: list[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    timeout: int,
) -> None:
    try:
        result = subprocess.run(
            [str(entrypoint), *args],
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise ReleaseBundleError(f"release bundle {label} timed out") from exc
    except OSError as exc:
        raise ReleaseBundleError(f"release bundle {label} could not start") from exc
    if result.returncode != 0:
        raise ReleaseBundleError(f"release bundle {label} failed")


def _feature_root(feature_id: str) -> Path:
    base = (data_dir() / "features").resolve()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = base / feature_id
    if root.is_symlink() or root.resolve() != root or not root.resolve().is_relative_to(base):
        raise ReleaseBundleError("feature root is outside the managed directory")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ReleaseBundleError("feature root must be a private user-owned directory")
    return root


def _managed_directory(root: Path, name: str) -> Path:
    target = root / name
    if target.is_symlink():
        raise ReleaseBundleError(f"managed {name} directory cannot be a symlink")
    target.mkdir(mode=0o700, exist_ok=True)
    info = target.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ReleaseBundleError(f"managed {name} directory has unsafe ownership or permissions")
    return target


def _bounded_get(url: str, *, allowed_hosts: set[str], limit: int) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
        raise ReleaseBundleError("catalog URL host is not trusted")
    # 出口は egress の 1 か所: 検査済みの IP へ接続し、リダイレクトの各段も https・許可ホストだけ（以前は最後の URL だけ見ていた）
    try:
        return github_api.get_sync(url, hosts=tuple(allowed_hosts), limit=limit, timeout=30,
                                      headers={"Accept": "application/vnd.github+json", "User-Agent": "ControlDeck"})
    except egress.EgressRejected as exc:
        raise ReleaseBundleError("download redirected outside trusted hosts or exceeds catalog size limit") from exc


def _asset_bytes(spec: dict[str, Any], asset: dict[str, Any], limit: int) -> bytes:
    """Release の小さなファイル（manifest・署名・checksum）。非公開のものは gh の認証で読む。"""
    if repo := spec.get("private_repo"):
        try:
            return private_catalog.asset(repo, asset, limit)
        except private_catalog.PrivateCatalogError as exc:
            raise ReleaseBundleError(str(exc)) from exc
    return _bounded_get(str(asset.get("browser_download_url") or ""), allowed_hosts=_GITHUB_ASSET_HOSTS, limit=limit)


def _metadata(spec: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(private_catalog.release(spec["private_repo"]) if spec.get("private_repo") else _bounded_get(
            str(spec["release_metadata_url"]),
            allowed_hosts={"api.github.com"},
            limit=MAX_METADATA_BYTES,
        ))
    except private_catalog.PrivateCatalogError as exc:
        raise ReleaseBundleError(str(exc)) from exc
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError("release metadata could not be loaded" + (f" ({github_api.note(exc)})" if github_api.note(exc) else "")) from exc
    if not isinstance(value, dict) or not isinstance(value.get("assets"), list):
        raise ReleaseBundleError("release metadata is invalid")
    return value


def _select_release(spec: dict[str, Any], metadata: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    return _select_for_target(spec, metadata, host_platform())


def _select_for_target(
    spec: dict[str, Any], metadata: dict[str, Any], target: tuple[str, str],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    version = str(metadata.get("tag_name") or "").removeprefix("v")
    if VERSION_RE.fullmatch(version) is None or metadata.get("draft") is True:
        raise ReleaseBundleError("release version is invalid or draft")
    system, architecture = target
    name = str(spec["artifact_name"]).format(version=version, platform=system, arch=architecture)
    assets = {str(item.get("name")): item for item in metadata["assets"] if isinstance(item, dict)}
    artifact = assets.get(name)
    checksum = assets.get(name + ".sha256")
    if artifact is None or (checksum is None and not _publisher_keys(spec)):
        raise ReleaseBundleError(f"release has no verified artifact for {system}-{architecture}")
    return version, artifact, checksum


def published_version(spec: dict[str, Any]) -> str:
    """いま公開されている版。束は取得しない。"""
    return _select_release(spec, _metadata(spec))[0]


def _signed_assets(
    spec: dict[str, Any], metadata: dict[str, Any], artifact_name: str
) -> dict[str, dict[str, Any]] | None:
    """Locate the signed manifest, when this catalog entry trusts a publisher.

    An entry with a publisher key must be signed and never falls back to the
    legacy per-release digest path. Entries without publisher keys keep the
    existing migration path unchanged.
    """
    if not _publisher_keys(spec):
        return None
    assets = {str(item.get("name")): item for item in metadata.get("assets", []) if isinstance(item, dict)}
    manifest = assets.get(artifact_name + ".manifest.json")
    signature = assets.get(artifact_name + ".manifest.json.sig")
    if manifest is None or signature is None:
        raise ReleaseBundleError("release is not signed by the publisher")
    return {"manifest": manifest, "signature": signature}


def _download(spec: dict[str, Any], asset: dict[str, Any], destination: Path) -> None:
    if repo := spec.get("private_repo"):
        try:
            with destination.open("xb") as stream:
                private_catalog.asset(repo, asset, int(spec["max_download_bytes"]), stdout=stream)
        except private_catalog.PrivateCatalogError as exc:
            raise ReleaseBundleError(str(exc)) from exc
        return
    url = str(asset.get("browser_download_url") or "")
    allowed = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in allowed:
        raise ReleaseBundleError("release download host is not trusted")
    try:   # 出口は egress の 1 か所（リダイレクトの各段も https・許可ホストだけ）
        download.pinned_download_sync(url, destination, hosts=tuple(allowed), limit=int(spec["max_download_bytes"]))
    except download.TooLarge as exc:
        raise ReleaseBundleError("download exceeds catalog size limit") from exc
    except egress.EgressRejected as exc:
        raise ReleaseBundleError("release download redirected outside trusted hosts") from exc


# ── 発行者署名 ─────────────────────────────────────────────────────────
#
# digest を catalog に固定していると、Media Forge を出すたびに ControlDeck を
# 直す必要があった。信頼が「このファイル」に付いていて「これを出す人」に
# 付いていないためである。公開鍵を 1 度置けば、以降は向こう側だけで完結する。
#
# 署名するのは tarball の digest 単体ではなく manifest 全体である。digest だけ
# の署名は差し替えが効く: 正しく署名された古い版を新しい版として出せてしまう。
# feature id・版・platform・arch・大きさを署名対象に含め、その上で降格を拒む。

RELEASE_MANIFEST_SCHEMA_VERSION = 1
_SIGNATURE_LIMIT = 512
_MANIFEST_LIMIT = 8192
_GITHUB_ASSET_HOSTS = {
    "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
}
_SIGNED_MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "feature_id",
        "version",
        "platform",
        "architecture",
        "artifact_name",
        "sha256",
        "size_bytes",
    }
)


@dataclass(frozen=True)
class _SignedReleaseIntegrity:
    sha256: str
    size_bytes: int


def _publisher_keys(spec: dict[str, Any]) -> list[str]:
    """Trusted Ed25519 public keys, base64 raw. A list so keys can be rotated."""
    value = spec.get("publisher_keys")
    if value is None:
        return []
    if not isinstance(value, list) or not value or len(value) > 4:
        raise ReleaseBundleError("catalog publisher_keys is invalid")
    keys: list[str] = []
    for item in value:
        if not isinstance(item, str) or len(item) > 128:
            raise ReleaseBundleError("catalog publisher_keys is invalid")
        keys.append(item)
    return keys


def _verify_signed_release(
    spec: dict[str, Any],
    signed: dict[str, dict[str, Any]],
    *,
    version: str,
    artifact_name: str,
) -> _SignedReleaseIntegrity:
    """Authenticate the small release manifest before downloading the artifact."""
    message = _asset_bytes(spec, signed["manifest"], _MANIFEST_LIMIT)
    encoded = _asset_bytes(spec, signed["signature"], _SIGNATURE_LIMIT).decode("ascii", errors="strict").strip()
    try:
        signature = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ReleaseBundleError("release signature is not valid base64") from exc

    verified = False
    for encoded_key in _publisher_keys(spec):
        try:
            key = Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded_key, validate=True))
            key.verify(signature, message)
        except (ValueError, binascii.Error, InvalidSignature):
            continue
        verified = True
        break
    if not verified:
        raise ReleaseBundleError("release signature does not match any trusted publisher key")

    try:
        manifest = json.loads(message.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError("signed release manifest is not readable") from exc
    if not isinstance(manifest, dict):
        raise ReleaseBundleError("signed release manifest is not readable")
    if frozenset(manifest) != _SIGNED_MANIFEST_FIELDS:
        raise ReleaseBundleError("signed release manifest fields are invalid")

    canonical = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    if message != canonical:
        raise ReleaseBundleError("signed release manifest is not canonical JSON")

    system, architecture = host_platform()
    expected = {
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "feature_id": str(spec.get("addon_id") or ""),
        "version": version,
        "platform": system,
        "architecture": architecture,
        "artifact_name": artifact_name,
    }
    for field, value in expected.items():
        if manifest.get(field) != value:
            raise ReleaseBundleError(
                f"signed release manifest {field} does not describe this download"
            )
    digest = manifest.get("sha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ReleaseBundleError("signed release manifest has no usable digest")
    size = manifest.get("size_bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ReleaseBundleError("signed release manifest has no usable size")
    return _SignedReleaseIntegrity(sha256=digest, size_bytes=size)


def _verify_signed_manifest(
    spec: dict[str, Any],
    signed: dict[str, dict[str, Any]],
    *,
    version: str,
    artifact_name: str,
) -> str:
    """Backward-compatible digest-only seam used by existing focused tests."""
    return _verify_signed_release(
        spec,
        signed,
        version=version,
        artifact_name=artifact_name,
    ).sha256


def _refuse_downgrade(feature_id: str, version: str) -> None:
    """Reject replay of an older correctly signed release."""
    current_link = _feature_root(feature_id) / "current"
    if not current_link.is_symlink():
        return
    installed = current_link.resolve().name
    if VERSION_RE.fullmatch(installed) is None:
        return
    try:
        selected_version = Version(version)
        installed_version = Version(installed)
    except InvalidVersion as exc:
        if version != installed:
            raise ReleaseBundleError(
                "release versions cannot be safely ordered for downgrade protection"
            ) from exc
        return
    if selected_version < installed_version:
        raise ReleaseBundleError(
            f"release {version} is older than the installed {installed}; refusing to downgrade"
        )


def _expected_sha(spec: dict[str, Any], checksum: dict[str, Any], artifact_name: str) -> str:
    content = _asset_bytes(spec, checksum, 4096).decode("ascii", errors="strict").strip()
    fields = content.split()
    if not fields or re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]) is None:
        raise ReleaseBundleError("release checksum is invalid")
    if len(fields) > 1 and fields[-1].lstrip("*") != artifact_name:
        raise ReleaseBundleError("release checksum names another artifact")
    pinned = str(spec.get("sha256") or "")
    if not pinned and not bool(spec.get("preview", False)):
        raise ReleaseBundleError("generally available catalog entries require a pinned SHA-256")
    if pinned and pinned.lower() != fields[0].lower():
        raise ReleaseBundleError("release checksum differs from trusted catalog pin")
    return fields[0].lower()


def _verify_downloaded_artifact(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int | None = None,
) -> None:
    if expected_size is not None and path.stat().st_size != expected_size:
        raise ReleaseBundleError("release artifact size does not match signed manifest")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != expected_sha256:
        raise ReleaseBundleError("release artifact SHA-256 mismatch")


def _safe_extract(archive: Path, destination: Path, *, max_expanded_bytes: int) -> Path:
    total = 0
    roots: set[str] = set()
    with tarfile.open(archive, mode="r:gz") as bundle:
        members = bundle.getmembers()
        if len(members) > 10_000:
            raise ReleaseBundleError("archive contains too many entries")
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or not path.parts or ".." in path.parts:
                raise ReleaseBundleError("archive contains an unsafe path")
            roots.add(path.parts[0])
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise ReleaseBundleError("archive contains an unsupported entry type")
            if member.mode & (stat.S_ISUID | stat.S_ISGID):
                raise ReleaseBundleError("archive contains privileged mode bits")
            if member.isfile():
                total += member.size
                if total > max_expanded_bytes:
                    raise ReleaseBundleError("expanded bundle exceeds catalog size limit")
        if len(roots) != 1:
            raise ReleaseBundleError("archive must contain exactly one top-level directory")
        bundle.extractall(destination, filter="data")
    root = (destination / next(iter(roots))).resolve()
    if not root.is_relative_to(destination.resolve()) or not root.is_dir():
        raise ReleaseBundleError("archive root is invalid")
    return root


def _load_package(root: Path, feature_id: str, version: str, spec: dict[str, Any]) -> tuple[PackageManifest, Path, Path]:
    try:
        package = PackageManifest.model_validate_json((root / PACKAGE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseBundleError("package manifest is invalid") from exc
    system, architecture = host_platform()
    if (package.feature_id, package.version, package.platform, package.architecture) != (
        feature_id, version, system, architecture,
    ):
        raise ReleaseBundleError("package identity does not match catalog release")
    entrypoint = (root / package.entrypoint).resolve()
    addon_path = (root / package.addon_manifest).resolve()
    if not entrypoint.is_relative_to(root) or not entrypoint.is_file() or not os.access(entrypoint, os.X_OK):
        raise ReleaseBundleError("package entrypoint is not an executable regular file")
    if not addon_path.is_relative_to(root) or not addon_path.is_file():
        raise ReleaseBundleError("package Add-on manifest is missing")
    parsed = load_manifest_file(addon_path)
    if (
        not isinstance(parsed.manifest, AddonManifestV2)
        or parsed.manifest.id != str(spec["addon_id"])
        or parsed.manifest.version != version
    ):
        raise ReleaseBundleError("package Add-on identity does not match trusted catalog")
    allowed = set(spec.get("allowed_host_capabilities", []))
    if not set(parsed.manifest.host_capabilities).issubset(allowed):
        raise ReleaseBundleError("package requests capabilities outside the trusted catalog")
    addon_health = parsed.manifest.runtime.base_url.rstrip("/") + parsed.manifest.runtime.health_path
    if addon_health != str(package.health_url):
        raise ReleaseBundleError("package health URL does not match the Add-on manifest")
    return package, entrypoint, addon_path


def _atomic_current(root: Path, target: Path | None) -> None:
    current = root / "current"
    temporary = root / f".current-{os.getpid()}.tmp"
    if target is None:
        current.unlink(missing_ok=True)
        return
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(Path("versions") / target.name, target_is_directory=True)
    os.replace(temporary, current)


def _unit_name(feature_id: str) -> str:
    return f"cdapp-feature-{feature_id}.service"


def _runtime_environment(feature_id: str, version_root: Path) -> dict[str, str]:
    persistent = data_dir() / "feature-data" / feature_id
    persistent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shared_cache = data_dir() / "cache"
    shared_cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        "CONTROL_DECK_FEATURE_ROOT": str(version_root),
        "CONTROL_DECK_FEATURE_DATA_DIR": str(persistent),
        "CONTROL_DECK_SHARED_CACHE_DIR": str(shared_cache),
        "CONTROL_DECK_BASE_URL": f"http://127.0.0.1:{get_config().server.port}",
    }


def kept(spec: dict[str, Any]) -> bool:
    """止まっては困る常駐か（非公開の目録の keep_running）。"""
    return spec.get("keep_running") is True


def _write_service(
    feature_id: str, version_root: Path, package: PackageManifest, entrypoint: Path, *, keep: bool = False,
) -> None:
    root = _feature_root(feature_id)
    logs = _managed_directory(root, "logs")
    content = systemd.build_unit_content(
        name=f"Optional feature: {feature_id}",
        exec_argv=[str(entrypoint), *package.service_args],
        working_directory=str(version_root),
        environment=_runtime_environment(feature_id, version_root),
        restart_policy="always" if keep else "on-failure",
        stop_timeout_seconds=30,
        stdout_path=logs / "service.log",
        stderr_path=logs / "service.log",
        # 止まっては困る常駐: どの終わり方でも 1 秒後に起こし直し、回数で諦めない
        **({"restart_seconds": 1, "start_limit": False} if keep else {}),
    )
    systemd.write_unit(_unit_name(feature_id), content)


# ── 止まっては困る常駐: 望む状態に合わせる 1 か所 ─────────────────────────────
#
# 望む状態は 1 つ: この機械で有効なら「強く動く＋ログイン時の起動に登録」、無効なら「止まっている＋登録なし」。
# 導入・更新・戻し・有効化・無効化・削除・起動時の復旧は、どれも機能ごとの鍵の中で最後に settle を呼ぶ。
# 守ること: 2 つ同時に動かさない／人が止めたら止まったまま／黙って止まったまま・黙って動いたままにしない。

_held = threading.local()
T = TypeVar("T")


@contextlib.contextmanager
def feature_lock(feature_id: str) -> Iterator[None]:
    """機能ごとの鍵。スレッドにも、別のプロセス（CLI など）にも効く。同じスレッドからは重ねて取れる。"""
    depth: dict[str, int] = _held.__dict__.setdefault("depth", {})
    if depth.get(feature_id):
        depth[feature_id] += 1
        try:
            yield
        finally:
            depth[feature_id] -= 1
        return
    descriptor = os.open(_feature_root(feature_id) / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        depth[feature_id] = 1
        try:
            yield
        finally:
            depth[feature_id] = 0
    finally:
        os.close(descriptor)      # 閉じると鍵も外れる


def wanted(feature_id: str, spec: dict[str, Any]) -> bool | None:
    """この機械で有効か（ほかの機械から借りている間も、この機械に入れた方を見る）。登録の状態を 1 回だけ読んで決める。

    True = 有効。False = 登録の状態を読めて、無効と書いてある（または、読めた上で項目が無い）。
    None = 分からない。登録の状態を読めない・項目の型が違う。強い常駐が動いている・ログイン時の起動に登録があるのに、
    状態のファイルごと無い、または（Add-on は残っているのに）項目だけが無いときも、分からない（一度は書かれたはずの物が消えた）。
    分からない物を、無効として止めてはいけない。"""
    addon_id = str(spec["addon_id"])
    enabled, found = addon_registry.local_enabled(addon_id)
    if (found == "no-file" or (found == "no-entry" and addon_registry.local_present(addon_id))) and _left_behind(feature_id):
        return None
    return enabled


def _left_behind(feature_id: str) -> bool:
    """強い形の常駐が動いている、またはログイン時の起動に登録があるか。"""
    state = systemd.query_status(_unit_name(feature_id))
    running = state["status"] not in ("STOPPED", "UNKNOWN") or state.get("readable") is False
    return bool(state.get("enabled")) or (running and _strong(feature_id))


def _strong(feature_id: str) -> bool:
    """いま書いてある指示書が、止まっては困る常駐の形か（目録の印が後から外れても、動いている物はこの形のまま）。"""
    content = systemd.read_unit(_unit_name(feature_id))
    return "\nRestart=always\n" in content and "\nStartLimitIntervalSec=0\n" in content


def _running_version(feature_id: str, state: dict[str, Any]) -> str:
    """動いている実物の版（読めなければ空）。プロセスの作業フォルダ、無ければ OS に登録されている作業フォルダから読む。

    本体の記録には頼らない（起動と記録の間で落ちると、正常なのに食い違って見える）。"""
    import psutil

    folders: list[str] = []
    try:
        if state.get("pid"):
            folders.append(psutil.Process(int(state["pid"])).cwd())
    except (psutil.Error, OSError, ValueError):
        pass
    folders.append(str(state.get("working_directory") or ""))
    try:
        versions = (_feature_root(feature_id) / "versions").resolve()
    except (OSError, ReleaseBundleError):
        return ""
    for folder in folders:
        try:
            inside = Path(folder).resolve().relative_to(versions).parts if folder else ()
        except (OSError, ValueError):
            continue
        if inside:
            return inside[0]
    return ""


def resident(feature_id: str, spec: dict[str, Any]) -> dict[str, Any] | None:
    """止まっては困る常駐として扱う物の今の様子。扱わない物（印が無く、強い形でも登録済みでもない）は None。"""
    state = systemd.query_status(_unit_name(feature_id))
    strong = _strong(feature_id)
    if not (kept(spec) or strong or state.get("enabled")):
        return None
    selected = current(feature_id)
    runs = _running_version(feature_id, state) if selected and state["status"] == "RUNNING" else ""
    return {
        "strong": strong, "autostart": bool(state.get("enabled")), "status": state["status"],
        # 止まっている（登録も無い）と言えるのは、読めて、止まっているときだけ
        "running": state["status"] not in ("STOPPED", "UNKNOWN") or state.get("readable") is False,
        # 更新の途中で本体が落ちると、前の版が動いたまま current だけが進む。読めなければ、食い違いとは言わない
        "stale_version": runs if selected and runs and runs != selected[1].name else "",
        # 入れただけで、まだ動かして確かめていない版か（無効のまま導入・更新した物。確かめは有効化のとき）
        "unverified": bool(selected) and _verified(feature_id) != selected[1].name,
        # 目録に印があるのに、弱い形のまま動いている（強い形は、次に書き出すとき＝有効にし直したときに効く）
        "pending_strong": kept(spec) and not strong and state["status"] == "RUNNING",
    }


def _verified_path(feature_id: str) -> Path:
    return _feature_root(feature_id) / "verified-version"


def _verified(feature_id: str) -> str:
    try:
        return _verified_path(feature_id).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _note_verified(feature_id: str, version_root: Path) -> None:
    """動かして、健康を確かめられた版を残す（「まだ確かめていません」の 1 行と、有効化に失敗したときに戻す先）。

    書けなくても（空きが無いなど）、有効化・更新は落とさない。記録に残して続ける。"""
    try:
        path = _verified_path(feature_id)
        partial = path.with_suffix(".part")
        partial.write_text(version_root.name, encoding="utf-8")
        os.replace(partial, path)
    except OSError as exc:
        logger.error("確かめ済みの版を記録できません（続けます）: %s（%s）", feature_id, exc)


def settle(feature_id: str, spec: dict[str, Any], *, want: bool | None = None, must: bool = False) -> None:
    """止まっては困る常駐を、望む状態に合わせる。印の無い物（強い形でも登録済みでもない）には触れない。

    有効: 強い形で動いていれば、ログイン時の起動に登録する（起動した後にだけ。Mac は登録した物と同じ中身を置く）。
          強い形でない物の登録は消す。止まっている物はここでは起こさない（起こすのは ensure_running・install）。
    無効: 登録を先に消し、止める。止められなければ失敗として伝える。
    分からない（登録の状態を読めない）: 止めない・登録も外さない・起こさない。記録に残す（画面は要対応を出す）。
    want を渡すと、登録（有効・無効）を読まずにその向きへ合わせる（人が無効化・削除を押したときは、読めなくても止める）。
    must は、分からないまま「成功」と返してはいけない呼び手（導入・更新・有効化）用。分からなければ失敗にする。
    """
    with feature_lock(feature_id):
        now = resident(feature_id, spec)
        if now is None:
            return
        unit = _unit_name(feature_id)
        goal = wanted(feature_id, spec) if want is None else want
        if goal is None and must:
            raise ReleaseBundleError(UNREADABLE)
        if goal is None:
            logger.error("拡張機能の登録の状態を読めないため、常駐には触れません（止めない・ログイン時の起動も変えない）: %s", feature_id)
            return
        if goal:
            register = now["strong"] and now["status"] == "RUNNING"
            if now["autostart"] and not now["strong"]:
                systemd.set_enabled(unit, False)
            elif register and not now["autostart"]:
                systemd.set_enabled(unit, True)
                if not systemd.query_status(unit).get("enabled"):      # 黙って通さない（ログインの後、起きないまま気づけない）
                    raise ReleaseBundleError("feature service could not be registered to start at login")
            return
        if now["autostart"]:
            systemd.set_enabled(unit, False)       # 先に消す。止めるのに失敗しても、次のログインで起きない
        ok, error = systemd.stop(unit)
        after = systemd.query_status(unit)
        if not ok or after["status"] not in ("STOPPED", "UNKNOWN") or after.get("readable") is False:
            raise ReleaseBundleError(f"feature service failed to stop: {error[:200]}")


def settle_quietly(feature_id: str, spec: dict[str, Any], *, want: bool | None = None) -> str:
    """失敗の途中の後始末として合わせる。ここでの失敗は記録に残し、理由を返す（元の失敗に添える）。"""
    try:
        settle(feature_id, spec, want=want)
    except ReleaseBundleError as exc:
        logger.error("常駐を望む状態に合わせられません: %s（%s）", feature_id, exc)
        return str(exc)
    return ""


def withdraw(feature_id: str, spec: dict[str, Any], change: Callable[[], T], *, force: bool = True) -> T:
    """無効化・削除の 1 か所。鍵の中で登録の側（change）を変え、常駐を合わせる。

    この機械の物を無効にする・消す操作（force）は、登録を読み直した答えに頼らず、必ず止める: change が失敗しても、
    成功した後に登録を読めなくても。ただし、change の後も有効とはっきり読めるとき（無効化が、同時の有効化で取り消された）は止めない。
    ほかの機械から借りている Add-on への操作（force=False）は、この機械の登録を変えないので、常駐も変わらない。
    """
    with feature_lock(feature_id):
        try:
            result = change()
        except Exception as exc:
            if force and (left := settle_quietly(feature_id, spec, want=False)):
                raise ReleaseBundleError(f"{exc}（常駐も止められませんでした: {left}）") from exc
            raise
        settle(feature_id, spec, want=False if force and wanted(feature_id, spec) is not True else None)
        return result


def fall_back(feature_id: str, spec: dict[str, Any]) -> tuple[str, str] | None:
    """有効化で動かなかった、まだ確かめていない版から、確かめ済みの版へ戻す（止めた後に呼ぶ。起動はしない）。

    current・指示書・manifest をその版へ戻す。戻したら (動かなかった版, 戻した版)。戻す先が無ければ None。"""
    with feature_lock(feature_id):
        selected = current(feature_id)
        good = _verified(feature_id)
        root = _feature_root(feature_id)
        target = root / "versions" / good if good else None
        if selected is None or target is None or good == selected[1].name or not target.is_dir() or target.is_symlink():
            return None
        try:
            package, entrypoint, addon_path = _load_package(target, feature_id, good, spec)
            parsed = load_manifest_file(addon_path)      # 入れ替える前に、戻す版の中身を全部確かめる
            _atomic_current(root, target)
            _write_service(feature_id, target, package, entrypoint, keep=kept(spec))
            with contextlib.suppress(addon_registry.AddonRegistryError):
                addon_registry.install(parsed)
        except (ReleaseBundleError, OSError, ValueError) as exc:
            logger.error("確かめ済みの版へ戻せません: %s（%s）", feature_id, exc)
            return None
        return selected[1].name, good


def _wait_health(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                body = json.loads(response.read(64 * 1024 + 1))
            if response.status == 200 and body.get("status") in {"healthy", "setup_required"}:
                return
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        time.sleep(0.25)
    raise ReleaseBundleError("feature service did not become healthy")


def health(feature_id: str, package: PackageManifest) -> tuple[bool, str]:
    """Check the selected service instead of treating installation as health."""
    state = systemd.query_status(_unit_name(feature_id))
    if state["status"] != "RUNNING":
        return False, f"service is {str(state['status']).lower()}"
    try:
        with urllib.request.urlopen(str(package.health_url), timeout=1) as response:
            body = json.loads(response.read(64 * 1024 + 1))
        if response.status == 200 and body.get("status") in {"healthy", "setup_required"}:
            return True, ""
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return False, "service health check failed"


def ensure_running(feature_id: str, spec: dict[str, Any]) -> None:
    """Restore an installed service without downloading, provisioning, or restarting it.

    ログイン時の起動への登録は、呼んだ側が有効・無効を決めた後の settle がする。
    """
    with feature_lock(feature_id):
        selected = current(feature_id)
        if selected is None:
            raise ReleaseBundleError("installed release bundle is missing")
        selected_package, root = selected
        package, entrypoint, _addon_path = _load_package(root, feature_id, selected_package.version, spec)
        unit = _unit_name(feature_id)
        state = systemd.query_status(unit)
        if state["status"] not in {"RUNNING", "STARTING", "RESTARTING"}:
            # A missing unit can be rebuilt entirely from the validated installed bundle.
            _write_service(feature_id, root, package, entrypoint, keep=kept(spec))
            ok, error = systemd.start(unit)
            if not ok:
                raise ReleaseBundleError(f"feature service failed to start: {error[:200]}")
        _wait_health(str(package.health_url))
        _note_verified(feature_id, root)


UNREADABLE = "the Add-on registry state cannot be read, so a service that must keep running is not updated (fix the registry state first)"


def install(feature_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """導入・更新。同じ機能の導入・更新が進んでいる間は、待たずに断る（2 つめが途中のファイルを踏まない）。"""
    descriptor = os.open(_feature_root(feature_id) / ".install.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReleaseBundleError("この機能の導入・更新の途中です。終わってからやり直してください") from None
        return _install(feature_id, spec)
    finally:
        os.close(descriptor)


def _install(feature_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    if kept(spec) and wanted(feature_id, spec) is None:
        raise ReleaseBundleError(UNREADABLE)
    root = _feature_root(feature_id)
    versions = _managed_directory(root, "versions")
    downloads = _managed_directory(root, "downloads")
    metadata = _metadata(spec)
    version, artifact, checksum = _select_release(spec, metadata)
    artifact_name = str(artifact["name"])
    signed = _signed_assets(spec, metadata, artifact_name)
    _refuse_downgrade(feature_id, version)

    # Authenticate the small publisher metadata before downloading a potentially
    # large bundle. Publisher-key entries never fall back to legacy SHA pins.
    signed_integrity = (
        _verify_signed_release(
            spec,
            signed,
            version=version,
            artifact_name=artifact_name,
        )
        if signed is not None
        else None
    )
    expected_sha = (
        signed_integrity.sha256
        if signed_integrity is not None
        else _expected_sha(spec, checksum, artifact_name)
    )
    expected_size = signed_integrity.size_bytes if signed_integrity is not None else None

    partial = downloads / f"{artifact_name}.partial"
    partial.unlink(missing_ok=True)
    try:
        _download(spec, artifact, partial)
        _verify_downloaded_artifact(
            partial,
            expected_sha256=expected_sha,
            expected_size=expected_size,
        )
        # 署名と SHA-256 の後に、ClamAV（あれば）と記録
        from app.security import malware_scan

        malware_scan.scan_release_archive(partial, source=f"addon:{feature_id}", has_published_hash=True)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    old_target = (root / "current").resolve() if (root / "current").is_symlink() else None
    try:
        with tempfile.TemporaryDirectory(prefix=f".{version}-", dir=versions) as temporary:
            extracted = _safe_extract(partial, Path(temporary), max_expanded_bytes=int(spec["max_expanded_bytes"]))
            package, entrypoint, addon_path = _load_package(extracted, feature_id, version, spec)
            smoke_environment = _lifecycle_environment(feature_id, extracted)
            if package.provision_args:
                _run_lifecycle(
                    "provisioning", entrypoint, package.provision_args, cwd=extracted,
                    environment=smoke_environment,
                    timeout=min(7200, max(1, int(spec.get("provision_timeout_sec", 3600)))),
                )
            _run_lifecycle(
                "smoke test", entrypoint, package.smoke_args, cwd=extracted,
                environment=smoke_environment,
                timeout=int(spec.get("smoke_timeout_sec", 60)),
            )
            destination = versions / version
            same_version = old_target is not None and destination.resolve() == old_target.resolve()
            if not same_version:
                if destination.exists():
                    shutil.rmtree(destination)
                os.replace(extracted, destination)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    final_download = downloads / artifact_name
    final_download.unlink(missing_ok=True)
    partial.rename(final_download)
    package, entrypoint, addon_path = _load_package(destination, feature_id, version, spec)
    # ここからが入れ替え。無効化・有効化・削除・復旧と同時には進めない
    with feature_lock(feature_id):
        old_target = (root / "current").resolve() if (root / "current").is_symlink() else None
        # 有効かは、起動の直前に、鍵の中で読み直す。止まっては困る常駐が無効なら、どこでも起動しない
        # （試運転と入れ替えだけ。健康の確かめは、次に有効にするとき）。分からないなら、入れ替えの前に断る。
        enabled = wanted(feature_id, spec)
        if kept(spec) and enabled is None:
            raise ReleaseBundleError(UNREADABLE)
        start = not (kept(spec) and enabled is False)
        try:
            _atomic_current(root, destination)
            _write_service(feature_id, destination, package, entrypoint, keep=kept(spec))
            if start:
                ok, error = systemd.restart(_unit_name(feature_id))
                if not ok:
                    raise ReleaseBundleError(f"feature service failed to start: {error[:200]}")
                _wait_health(str(package.health_url))
                _note_verified(feature_id, destination)
            parsed = load_manifest_file(addon_path)
            addon_registry.install(parsed)
            settle(feature_id, spec, must=kept(spec))      # 分からなくなっていたら、成功と返さない
        except Exception as exc:
            silent = ""
            if start:
                systemd.stop(_unit_name(feature_id))
            _atomic_current(root, old_target)
            if old_target is not None:
                old_package, old_entrypoint, old_addon = _load_package(old_target, feature_id, old_target.name, spec)
                # 前の版も、同じ強さで起こす（無効な常駐は、戻すときも起こさない）
                _write_service(feature_id, old_target, old_package, old_entrypoint, keep=kept(spec))
                if start:
                    ok, _error = systemd.restart(_unit_name(feature_id))
                    if not ok and resident(feature_id, spec) is not None:
                        # 戻した版も起きない。動くと確かめていない物を、ログインのたびに起こさない
                        systemd.set_enabled(_unit_name(feature_id), False)
                    if ok:
                        try:        # 戻した版が本当に応答するまで待つ（待たずに「戻した」と返さない）
                            _wait_health(str(old_package.health_url))
                        except ReleaseBundleError:
                            ok = False
                    if not ok:
                        silent = "前の版も応答しません"
                with contextlib.suppress(addon_registry.AddonRegistryError):
                    addon_registry.install(load_manifest_file(old_addon))
            # 有効なら登録し直し、無効（初めての導入を含む）なら止めて登録を消す。ここでの失敗は、元の失敗に添えて伝える
            left = settle_quietly(feature_id, spec)
            notes = [note for note in (silent, f"and the service could not be settled afterwards: {left}" if left else "") if note]
            if notes or isinstance(exc, addon_registry.AddonRegistryError):
                raise ReleaseBundleError(f"{exc} ({'; '.join(notes)})" if notes else str(exc)) from exc
            raise
    keep = max(1, int(spec.get("retain_versions", 2)))
    ordered = sorted(
        (item for item in versions.iterdir() if item.is_dir() and not item.is_symlink()),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    protected = {destination.resolve()}
    if old_target is not None:
        protected.add(old_target.resolve())
    # 確かめ済みの版は、有効化に失敗したときの戻し先。数に入れずに残す
    spare = (versions / _verified(feature_id)).resolve() if _verified(feature_id) else None
    retained = 0
    for item in ordered:
        if item.resolve() == spare and spare not in protected:
            continue
        if item.resolve() in protected or retained < keep:
            retained += 1
            continue
        shutil.rmtree(item)
    return {"version": version, "previous_version": old_target.name if old_target else ""}


def uninstall(feature_id: str, spec: dict[str, Any]) -> None:
    root = _feature_root(feature_id)
    with feature_lock(feature_id):
        systemd.stop(_unit_name(feature_id))
        systemd.remove_unit(_unit_name(feature_id))
        for leftover in ("verified-version", "started-version"):       # started-version は前の作りの記録（今は使わない）
            (root / leftover).unlink(missing_ok=True)
        try:
            addon_registry.set_enabled(str(spec["addon_id"]), False, local=True)
            addon_registry.uninstall(str(spec["addon_id"]), local=True)      # ほかの機械から借りている分は残す
        except addon_registry.AddonRegistryError:
            pass
        (root / "current").unlink(missing_ok=True)
        for name in ("versions", "downloads", "logs"):
            target = root / name
            if target.exists() and target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)


def current(feature_id: str) -> tuple[PackageManifest, Path] | None:
    root = _feature_root(feature_id)
    link = root / "current"
    if not link.is_symlink():
        return None
    target = link.resolve()
    versions = (root / "versions").resolve()
    if not target.is_relative_to(versions) or not target.is_dir():
        return None
    try:
        package = PackageManifest.model_validate_json((target / PACKAGE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return package, target
