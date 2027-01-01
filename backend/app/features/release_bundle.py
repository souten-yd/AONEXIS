from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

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


def _autostart(feature_id: str, keep: bool) -> None:
    """止まっては困る常駐だけ、ログインのときに OS が直接起こす（AONEXIS が起きていなくても）。

    起動した後に呼ぶ（Mac は、登録した物と同じ中身を自動起動に置く）。印が外れた物・止めた物の登録は消す。
    印の無い物は登録したことが無いので、何も変えない。
    """
    unit = _unit_name(feature_id)
    if keep or systemd.query_status(unit).get("enabled"):
        systemd.set_enabled(unit, keep)
    if keep and not systemd.query_status(unit).get("enabled"):      # 登録の失敗は黙って通さない（ログインの後、起きないまま気づけない）
        raise ReleaseBundleError("feature service could not be registered to start at login")


def stand_down(feature_id: str, spec: dict[str, Any]) -> None:
    """無効にした「止まっては困る常駐」を止め、自動起動の登録も消す。印の無い物は今までどおり触れない。

    印が目録から外れた後でも、強く動かしている間（自動起動の登録がある間）は同じに止める。
    """
    unit = _unit_name(feature_id)
    if not (kept(spec) or systemd.query_status(unit).get("enabled")):
        return
    systemd.set_enabled(unit, False)       # 先に消す。止めるのに失敗しても、次のログインで起きない
    ok, error = systemd.stop(unit)
    if not ok:
        raise ReleaseBundleError(f"feature service failed to stop: {error[:200]}")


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
    """Restore an installed service without downloading, provisioning, or restarting it."""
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
        _autostart(feature_id, kept(spec))
    _wait_health(str(package.health_url))


def install(feature_id: str, spec: dict[str, Any]) -> dict[str, Any]:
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
    try:
        _atomic_current(root, destination)
        _write_service(feature_id, destination, package, entrypoint, keep=kept(spec))
        ok, error = systemd.restart(_unit_name(feature_id))
        if not ok:
            raise ReleaseBundleError(f"feature service failed to start: {error[:200]}")
        _autostart(feature_id, kept(spec))
        _wait_health(str(package.health_url))
        parsed = load_manifest_file(addon_path)
        addon_registry.install(parsed)
    except Exception:
        systemd.stop(_unit_name(feature_id))
        _autostart(feature_id, False)          # 入らなかった版を、ログインのときに起こさない
        _atomic_current(root, old_target)
        if old_target is not None:
            old_package, old_entrypoint, old_addon = _load_package(old_target, feature_id, old_target.name, spec)
            # 前の版も、同じ強さで起こす
            _write_service(feature_id, old_target, old_package, old_entrypoint, keep=kept(spec))
            ok, _error = systemd.restart(_unit_name(feature_id))
            if ok and kept(spec):
                with contextlib.suppress(ReleaseBundleError):      # 伝えるのは、元の失敗
                    _autostart(feature_id, True)
            addon_registry.install(load_manifest_file(old_addon))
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
    retained = 0
    for item in ordered:
        if item.resolve() in protected or retained < keep:
            retained += 1
            continue
        shutil.rmtree(item)
    return {"version": version, "previous_version": old_target.name if old_target else ""}


def uninstall(feature_id: str, spec: dict[str, Any]) -> None:
    root = _feature_root(feature_id)
    systemd.stop(_unit_name(feature_id))
    systemd.remove_unit(_unit_name(feature_id))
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
