from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.addons.contract import AddonHealthState, ContributionAvailability
from app.addons.schema import (
    MAX_MANIFEST_BYTES,
    PLUGIN_ID_PATTERN,
    AddonHealthReport,
    AddonManifestV2,
    ParsedManifest,
    delegation_key,
    parse_manifest,
)
from app.config import data_dir
from app.jsonfile import write_json

MANIFEST_NAME = "control-deck-addon.json"
# ほかの機械から借りている Add-on（state の machine がノードの id）の、貸す側の manifest と schema の写し（docs/addon-lending.md）。
# この機械に入れた物（MANIFEST_NAME と state の local）はそのまま残し、いつでも戻せる。
BORROWED_NAME = "borrowed-addon.json"
BORROWED_SCHEMAS_NAME = "borrowed-schemas.json"
BORROWED_SCHEMAS_LIMIT = 8 * 1024 * 1024
_BORROW_KEYS = ("machine", "digest", "local")
STATE_NAME = "state.json"
MAX_ACTIVITY_PER_ADDON = 100
_LOCK = threading.RLock()
_observations: dict[str, "HealthObservation"] = {}
_activity: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=MAX_ACTIVITY_PER_ADDON))
_disable_pending: set[str] = set()
_revision = 0
_revision_event = threading.Condition(_LOCK)


class AddonRegistryError(RuntimeError):
    pass


@dataclass(frozen=True)
class HealthObservation:
    report: AddonHealthReport
    checked_at: float
    consecutive_failures: int = 0
    consecutive_healthy: int = 0


def _root() -> Path:
    raw = data_dir() / "addons"
    if raw.is_symlink():
        raise AddonRegistryError("addon rootをsymlinkにはできません")
    raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = raw.resolve()
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise AddonRegistryError("addon rootは実行user所有のdirectoryである必要があります")
    if info.st_mode & 0o022:
        raise AddonRegistryError("addon rootをgroupまたはotherから書込み可能にはできません")
    return root


def _addon_dir(addon_id: str) -> Path:
    if re.fullmatch(PLUGIN_ID_PATTERN, addon_id) is None:
        raise AddonRegistryError("不正なaddon IDです")
    root = _root()
    candidate = root / addon_id
    if candidate.is_symlink():
        raise AddonRegistryError("addon管理先をsymlinkにはできません")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root) or resolved != candidate:
        raise AddonRegistryError("addon pathが管理directory外です")
    return candidate


def _validate_directory(directory: Path) -> None:
    try:
        info = directory.lstat()
    except FileNotFoundError as exc:
        raise AddonRegistryError("拡張機能が登録されていません") from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise AddonRegistryError("addon管理先は実行user所有かつ安全な権限のdirectoryである必要があります")


def _atomic_json(path: Path, value: object) -> None:
    write_json(path, value)


def _state_path() -> Path:
    return _root() / STATE_NAME


def _load_raw() -> tuple[str, dict[str, Any]]:
    """登録の状態のファイルを 1 回読む。読んだ結果: "ok" / "no-file"（まだ無い＝何も登録が無い）/ "unreadable"。

    unreadable は、一時的な OSError・壊れている・安全でない持ち主や権限。そのときの中身は空。"""
    path = _state_path()
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022 or info.st_size > MAX_MANIFEST_BYTES:
            return "unreadable", {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return "unreadable", {}
        return "ok", value
    except FileNotFoundError:
        return "no-file", {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "unreadable", {}


def _load_state() -> tuple[str, dict[str, dict[str, Any]]]:
    """登録の状態（形の合う項目だけ）と、読んだ結果（_load_raw と同じ）。"""
    found, value = _load_raw()
    return found, {key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, dict)}


def _read_state() -> dict[str, dict[str, Any]]:
    return _load_state()[1]


UNREADABLE_STATE = ("拡張機能の登録の状態を読めないため、書き換えません（ほかの拡張機能の登録を消さないため）。"
                    f"{STATE_NAME} を直してからやり直してください")


def _state_to_change() -> dict[str, dict[str, Any]]:
    """書き換えるために読む。読めなければ、空の状態を元にせず失敗にする（ほかの Add-on の登録を消さないため）。"""
    found, state = _load_state()
    if found == "unreadable":
        raise AddonRegistryError(UNREADABLE_STATE)
    return state


def _write_state(value: dict[str, dict[str, Any]]) -> None:
    # 読めなかった時の空の状態を元に書くと、ほかの Add-on の登録（有効・許可・借り先）をまとめて消してしまう
    if _load_state()[0] == "unreadable":
        raise AddonRegistryError(UNREADABLE_STATE)
    _atomic_json(_state_path(), value)


def local_enabled(addon_id: str) -> tuple[bool | None, str]:
    """この機械に入れた方が有効かを、登録の状態から直に 1 回だけ読む（フォルダや manifest は通さない）。

    答えは (有効か, 根拠)。根拠は "entry"（項目があった）/ "no-entry"（読めた上で、項目が無い）/ "no-file"（状態のファイルがまだ無い）/
    "unreadable"。有効かが None なのは、分からないとき（読めない・項目の型が違う）。無効と言うのは、読めて、そう書いてある・または項目が無いときだけ。
    借りている間は、この機械に入れた方の設定（local）を見る。"""
    with _LOCK:
        found, state = _load_raw()
    if found != "ok":
        return (None, found) if found == "unreadable" else (False, found)
    if addon_id not in state:
        return False, "no-entry"
    whole = state[addon_id]
    if not isinstance(whole, dict):
        return None, "entry"
    stored = whole.get("local") if whole.get("machine") else whole
    if stored is None:              # 借りているだけで、この機械に入れた方は無い
        return False, "no-entry"
    if not isinstance(stored, dict) or not isinstance(stored.get("enabled", False), bool):
        return None, "entry"
    return stored.get("enabled", False), "entry"


def local_present(addon_id: str) -> bool:
    """この機械に入れた Add-on の manifest が残っているか（削除すると消える）。見られないときは、残っているとみなす。"""
    try:
        os.lstat(_addon_dir(addon_id) / MANIFEST_NAME)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


# manifest の読み込み結果。health の poll が数秒おきに全 Add-on を読み直すため、
# file が変わらない（inode・mtime・size が同じ）間は前回の検証結果を使い回す。
_manifest_cache: dict[Path, tuple[tuple[int, int, int], ParsedManifest]] = {}


def _load_path(path: Path) -> ParsedManifest:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise AddonRegistryError("manifestは実行user所有かつ安全な通常fileにしてください")
        if info.st_size > MAX_MANIFEST_BYTES:
            raise AddonRegistryError("manifestは64KiB以下にしてください")
        signature = (info.st_ino, info.st_mtime_ns, info.st_size)
        cached = _manifest_cache.get(path)
        if cached is not None and cached[0] == signature:
            return cached[1]
        value = json.loads(path.read_text(encoding="utf-8"))
        parsed = parse_manifest(value)
        if not isinstance(parsed.manifest, AddonManifestV2):
            raise AddonRegistryError("v2 Add-on registryにはapi_version 2 manifestが必要です")
        if path.name == BORROWED_NAME:
            parsed = _borrowed_view(parsed)
        _manifest_cache[path] = (signature, parsed)
        return parsed
    except FileNotFoundError as exc:
        raise AddonRegistryError("addon manifestがありません") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        raise AddonRegistryError(f"addon manifestが不正です: {exc}") from exc


def _borrowed_view(parsed: ParsedManifest) -> ParsedManifest:
    """借り物の manifest のうち、この機械で使える所だけ。貸す側の loopback の住所は、ここでは別の物を指すので持ち込まない
    （空の住所は approved_health_url が必ず断る）。委任は貸す側の中で閉じ、約束に無い実行の種類は出さない。"""
    manifest = parsed.manifest
    return replace(parsed, manifest=manifest.model_copy(update={
        "runtime": manifest.runtime.model_copy(update={"base_url": ""}),
        "delegations": [],
        "contributions": manifest.contributions.model_copy(update={"quick_actions": [], "device_relays": []}),
    }))


def _source(directory: Path, stored: dict[str, Any], local: bool) -> tuple[Path, dict[str, Any]]:
    """いま使う manifest と設定。借り物なら貸す側の写し、local なら（借りていても）この機械に入れた方。"""
    if not stored.get("machine"):
        return directory / MANIFEST_NAME, stored
    return (directory / MANIFEST_NAME, stored.get("local") or {}) if local else (directory / BORROWED_NAME, stored)


def _store(state: dict[str, dict[str, Any]], addon_id: str, entry: dict[str, Any], local: bool) -> None:
    """設定を置き換える。借りている間は machine と、この機械に入れた方の設定（local）を失わない。"""
    stored = state.get(addon_id, {})
    if not stored.get("machine"):
        state[addon_id] = entry
    elif local:
        state[addon_id] = {**stored, "local": entry}
    else:
        state[addon_id] = {**{key: stored[key] for key in _BORROW_KEYS if key in stored}, **entry}


def _bump_revision() -> None:
    global _revision
    _revision += 1
    _revision_event.notify_all()


def revision() -> int:
    with _LOCK:
        return _revision


def revision_nowait() -> int:
    """ロックを取らずに今の版を返す（int の読み取りは原子的）。event loop から呼ぶ用。
    導入中は _LOCK を長く持つので、ここで待つと loop 全体が止まる。"""
    return _revision


def health_observation(addon_id: str) -> HealthObservation | None:
    with _LOCK:
        status(addon_id)
        return _observations.get(addon_id)


def wait_for_revision(previous: int, timeout: float = 30.0) -> int:
    with _revision_event:
        if _revision == previous:
            _revision_event.wait(timeout=max(0.0, min(timeout, 60.0)))
        return _revision


def install(parsed: ParsedManifest) -> dict[str, Any]:
    if not isinstance(parsed.manifest, AddonManifestV2):
        raise AddonRegistryError("v2 Add-on registryにはapi_version 2 manifestが必要です")
    manifest = parsed.manifest
    with _LOCK:
        directory = _prepared_dir(manifest.id)
        state = _state_to_change()
        _atomic_json(directory / MANIFEST_NAME, manifest.model_dump(mode="json"))
        _path, current = _source(directory, state.get(manifest.id, {}), True)
        declared = {item.key for item in manifest.delegations}
        _store(state, manifest.id, {
            "enabled": bool(current.get("enabled", False)),
            "granted_capabilities": [
                item for item in current.get("granted_capabilities", []) if item in manifest.host_capabilities
            ],
            "warnings": list(parsed.warnings),
            # 更新で宣言が増えても、許可済みの分だけが残る（増えた分は許可し直すまで閉じる）。
            "approved_delegations": [
                item for item in current.get("approved_delegations", []) if item in declared
            ],
        }, True)
        _write_state(state)      # 途中の無効化（_disable_pending）は消さない。更新は、人の無効化を取り消さない
        _bump_revision()
        return status(manifest.id)


def _prepared_dir(addon_id: str) -> Path:
    directory = _addon_dir(addon_id)
    if directory.exists() and (directory.is_symlink() or not directory.is_dir()):
        raise AddonRegistryError("addon管理先が安全なdirectoryではありません")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    _validate_directory(directory)
    return directory


def borrow(parsed: ParsedManifest, machine: str, schemas: dict[str, dict[str, Any]], digest: str) -> dict[str, Any]:
    """ほかの機械（machine = ノードの id）の Add-on を、この機械の Add-on として使う。読み直しでも呼ぶ（有効・無効は変えない）。

    借り始め（と、借りる機械を替えたとき）は、この機械の管理者が選んだ操作なので、そのとき宣言されていた権限を持つ。
    読み直しでは権限を増やさない。貸す側が後から足した分は承認待ち（pending_capabilities）になり、この機械の管理者が
    有効化の承認をし直すまで渡さない（画面がこの機械に出るので、権限の相手は貸す側ではなく、この機械の人・マイク・ファイル）。
    宣言から消えた分は外す。"""
    if not isinstance(parsed.manifest, AddonManifestV2) or not machine:
        raise AddonRegistryError("v2 Add-on registryにはapi_version 2 manifestが必要です")
    manifest = parsed.manifest
    with _LOCK:
        directory = _prepared_dir(manifest.id)
        state = _state_to_change()
        _atomic_json(directory / BORROWED_SCHEMAS_NAME, schemas)
        _atomic_json(directory / BORROWED_NAME, manifest.model_dump(mode="json"))
        stored = state.get(manifest.id, {})
        moved = stored.get("machine") != machine
        local = stored.get("local") if stored.get("machine") else stored
        state[manifest.id] = {
            "machine": machine,
            "digest": digest,
            **({"local": local} if local else {}),
            "enabled": moved or bool(stored.get("enabled", False)),
            "granted_capabilities": [item for item in manifest.host_capabilities
                                     if moved or item in stored.get("granted_capabilities", [])],
            "warnings": list(parsed.warnings),
            "approved_delegations": [],
        }
        _write_state(state)
        if moved:
            _observations.pop(manifest.id, None)
            _disable_pending.discard(manifest.id)
        _bump_revision()
        return status(manifest.id)


def return_home(addon_id: str) -> dict[str, Any]:
    """借りるのをやめる。この機械に入れた物があればその設定へ戻し、無ければ登録ごと消す。"""
    with _LOCK:
        directory = _addon_dir(addon_id)
        state = _state_to_change()
        stored = state.get(addon_id, {})
        if not stored.get("machine"):
            raise AddonRegistryError("借りている拡張機能ではありません")
        if not (directory / MANIFEST_NAME).is_file():
            return uninstall(addon_id)
        state[addon_id] = stored.get("local") or {}
        _write_state(state)
        for name in (BORROWED_NAME, BORROWED_SCHEMAS_NAME):
            (directory / name).unlink(missing_ok=True)
        _observations.pop(addon_id, None)
        _disable_pending.discard(addon_id)
        _bump_revision()
        return status(addon_id)


def borrowed() -> dict[str, dict[str, Any]]:
    """借りている Add-on の id → machine と digest（貸す側の manifest の指紋）。"""
    with _LOCK:
        return {addon_id: {"machine": str(item["machine"]), "digest": str(item.get("digest", ""))}
                for addon_id, item in _read_state().items() if item.get("machine")}


def machine_of(addon_id: str) -> str:
    """どの機械で動かすか（ノードの id）。空ならこの機械。"""
    with _LOCK:
        return str(_read_state().get(addon_id, {}).get("machine") or "")


def borrowed_schema(addon_id: str, path: str) -> dict[str, Any] | None:
    """借りるときに読んでおいた schema。貸す側が寝ていても、入力の形が読める。"""
    with _LOCK:
        file = _addon_dir(addon_id) / BORROWED_SCHEMAS_NAME
        try:
            info = file.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > BORROWED_SCHEMAS_LIMIT:
                return None
            value = json.loads(file.read_text(encoding="utf-8")).get(path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            return None
        return value if isinstance(value, dict) else None


def manifests(*, local: bool = False) -> list[tuple[AddonManifestV2, tuple[str, ...]]]:
    """登録している Add-on の manifest。local なら、借りている間も、この機械に入れた物だけ。"""
    result: list[tuple[AddonManifestV2, tuple[str, ...]]] = []
    state = _read_state()
    for directory in sorted(_root().iterdir(), key=lambda item: item.name):
        if directory.name == STATE_NAME or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            _validate_directory(directory)
            parsed = _load_path(_source(directory, state.get(directory.name, {}), local)[0])
            if parsed.manifest.id != directory.name:
                continue
            result.append((parsed.manifest, parsed.warnings))
        except AddonRegistryError:
            continue
    return result


def installed_ids() -> set[str]:
    """導入済みAdd-onのID。

    manifestの検証まではせず、管理directoryとmanifestの有無だけを見る。file APIの
    path検証から呼ばれて1要求に何度も走るため、解決のたびにJSONを読ませない。
    表示名など中身が要る用途は`manifests()`を使う。
    """
    try:
        root = _root()
    except AddonRegistryError:
        return set()
    return {
        directory.name
        for directory in root.iterdir()
        if directory.name != STATE_NAME
        and not directory.is_symlink()
        and directory.is_dir()
        and (directory / MANIFEST_NAME).is_file()
    }


def _approved_delegations(stored: dict[str, Any], manifest: AddonManifestV2) -> list[str]:
    declared = {item.key for item in manifest.delegations}
    raw = stored.get("approved_delegations", [])
    return [item for item in raw if isinstance(item, str) and item in declared] if isinstance(raw, list) else []


def _state_name(enabled: bool, observation: HealthObservation | None) -> str:
    if not enabled:
        return "installed_disabled"
    if observation is None:
        return "enabling"
    return observation.report.status.value


def status(addon_id: str, *, local: bool = False) -> dict[str, Any]:
    """登録の様子。machine は動かす機械（空ならこの機械）。local なら、借りている間も、この機械に入れた方を返す。"""
    with _LOCK:
        directory = _addon_dir(addon_id)
        _validate_directory(directory)
        whole = _read_state().get(addon_id, {})
        path, stored = _source(directory, whole, local)
        active = stored is whole
        machine = str(stored.get("machine") or "")
        enabled = bool(stored.get("enabled", False))
        try:
            parsed = _load_path(path)
        except AddonRegistryError:
            return {
                "api_version": "2",
                "id": addon_id,
                "name": addon_id,
                "machine": machine,
                "installed": True,
                "enabled": enabled,
                "state": "incompatible",
                "granted_capabilities": [],
                "warnings": [],
                "health": {
                    "status": "unavailable",
                    "contract_version": "2.0",
                    "reason_code": "contract_incompatible",
                    "message": "manifestまたはcontractが現在のhostと互換ではありません",
                    "action": {"kind": "documentation"},
                    "contributions": {},
                    "setup": [],
                },
                "health_checked_at": None,
            }
        manifest = parsed.manifest
        observation = _observations.get(addon_id) if active else None
        warnings = stored.get("warnings", list(parsed.warnings))
        return {
            **manifest.model_dump(mode="json"),
            "machine": machine,
            "installed": True,
            "enabled": enabled,
            "state": "disable_pending" if active and enabled and addon_id in _disable_pending else _state_name(enabled, observation),
            "granted_capabilities": [
                item for item in stored.get("granted_capabilities", []) if item in manifest.host_capabilities
            ],
            "warnings": warnings if isinstance(warnings, list) else [],
            "approved_delegations": _approved_delegations(stored, manifest),
            "pending_delegations": [
                item.key for item in manifest.delegations
                if item.key not in _approved_delegations(stored, manifest)
            ],
            "health": observation.report.model_dump(mode="json") if observation else None,
            "health_checked_at": observation.checked_at if observation else None,
        }


def list_addons() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for directory in sorted(_root().iterdir(), key=lambda item: item.name):
        if directory.name == STATE_NAME or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            result.append(status(directory.name))
        except AddonRegistryError:
            continue
    return result


def set_enabled(
    addon_id: str, enabled: bool, grants: list[str] | None = None,
    approved_delegations: list[str] | None = None, *, local: bool = False,
) -> dict[str, Any]:
    """有効・無効を切り替える。local なら、借りている間も、この機械に入れた方だけを変える。"""
    with _LOCK:
        current = status(addon_id, local=local)
        state = _state_to_change()
        active = not (local and state.get(addon_id, {}).get("machine"))
        if current["state"] == "incompatible":
            if enabled:
                raise AddonRegistryError("互換性のない拡張機能は有効化できません")
            _store(state, addon_id, {"enabled": False, "granted_capabilities": [], "warnings": []}, local)
            _write_state(state)
            if active:
                _observations.pop(addon_id, None)
                _disable_pending.discard(addon_id)
            _bump_revision()
            return status(addon_id, local=local)
        manifest = _load_path(_source(_addon_dir(addon_id), state.get(addon_id, {}), local)[0]).manifest
        requested = set(manifest.host_capabilities)
        selected = list(manifest.host_capabilities) if grants is None else list(dict.fromkeys(grants))
        if not set(selected).issubset(requested):
            raise AddonRegistryError("manifestが要求していないhost capabilityはgrantできません")
        # 委譲の許可は None なら今のまま（新しく宣言された分は増えない）。指定したときだけ置き換える。
        approved = current["approved_delegations"]
        if approved_delegations is not None:
            approved = _validated_delegation_keys(manifest, approved_delegations)
        _store(state, addon_id, {
            "enabled": enabled,
            "granted_capabilities": selected if enabled else current["granted_capabilities"],
            "warnings": current["warnings"],
            "approved_delegations": approved,
        }, local)
        _write_state(state)
        if active:
            _disable_pending.discard(addon_id)
            if not enabled:
                _observations.pop(addon_id, None)
        _bump_revision()
        return status(addon_id, local=local)


def _validated_delegation_keys(manifest: AddonManifestV2, keys: list[str]) -> list[str]:
    declared = {item.key for item in manifest.delegations}
    selected = list(dict.fromkeys(keys))
    if not set(selected).issubset(declared):
        raise AddonRegistryError("manifestが宣言していない委譲は許可できません")
    return selected


def set_approved_delegations(addon_id: str, keys: list[str]) -> dict[str, Any]:
    """委譲の許可を置き換える（空にすれば全部取り消し）。有効・無効には触れない。"""
    with _LOCK:
        current = status(addon_id)
        if current["state"] == "incompatible":
            raise AddonRegistryError("互換性のない拡張機能の委譲は変更できません")
        state = _state_to_change()
        manifest = _load_path(_source(_addon_dir(addon_id), state.get(addon_id, {}), False)[0]).manifest
        approved = _validated_delegation_keys(manifest, keys)
        entry = dict(state.get(addon_id, {}))
        entry["approved_delegations"] = approved
        state[addon_id] = entry
        _write_state(state)
        _bump_revision()
        return status(addon_id)


def delegation_state(caller_id: str, target_addon: str, kind: str, contribution: str) -> str:
    """委譲の可否。"allowed" / "not_declared" / "not_approved" / "caller_unavailable"。

    呼ぶ側が有効で、manifest が宣言し、利用者が許可した 3 つが揃ったときだけ "allowed"。"""
    key = delegation_key(target_addon, kind, contribution)
    with _LOCK:
        try:
            current = status(caller_id)
        except AddonRegistryError:
            return "caller_unavailable"
        if not current["enabled"] or current["state"] in {"disable_pending", "incompatible"}:
            return "caller_unavailable"
        if not any(item.get("addon") == target_addon and item.get("kind") == kind
                   and item.get("contribution") == contribution for item in current.get("delegations", [])):
            return "not_declared"
        if key not in current["approved_delegations"]:
            return "not_approved"
        return "allowed"


def delegation_allowed_to(caller_id: str, target_addon: str) -> bool:
    """呼ぶ側が有効で、相手向けの宣言のうち管理者が許可したものが 1 つでもあるか（成果物の受け取りの前提）。"""
    with _LOCK:
        try:
            current = status(caller_id)
        except AddonRegistryError:
            return False
        if not current["enabled"] or current["state"] in {"disable_pending", "incompatible"}:
            return False
        approved = set(current["approved_delegations"])
        return any(item.get("addon") == target_addon
                   and delegation_key(target_addon, item.get("kind", ""), item.get("contribution", "")) in approved
                   for item in current.get("delegations", []))


def begin_disable(addon_id: str) -> dict[str, Any]:
    """Expose a transient effective state so open views can prepare to close."""
    with _LOCK:
        current = status(addon_id)
        if not current["enabled"] or addon_id in _disable_pending:
            return current
        _disable_pending.add(addon_id)
        _bump_revision()
        return status(addon_id)


def complete_disable(addon_id: str) -> dict[str, Any]:
    """Finish a pending disable, unless a concurrent enable canceled it."""
    with _LOCK:
        if addon_id not in _disable_pending:
            _state_to_change()      # 読めないときの「無効」を、無効にできた証拠にしない
            return status(addon_id)
        return set_enabled(addon_id, False)


def uninstall(addon_id: str, *, local: bool = False) -> dict[str, Any]:
    """登録を消す。local なら、この機械に入れた方だけ（借りている間は、借りるのは続ける）。"""
    with _LOCK:
        current = status(addon_id, local=local)
        directory = _addon_dir(addon_id)
        if directory.is_symlink() or not directory.is_dir() or not directory.is_relative_to(_root()):
            raise AddonRegistryError("削除対象がaddon管理directory外です")
        state = _state_to_change()      # 書き換えられないなら、フォルダを消す前に失敗にする
        if local and state.get(addon_id, {}).get("machine"):
            (directory / MANIFEST_NAME).unlink(missing_ok=True)
            state[addon_id].pop("local", None)
            _write_state(state)
            _bump_revision()
            return {**current, "installed": False, "enabled": False, "state": "not_installed"}
        shutil.rmtree(directory)
        state.pop(addon_id, None)
        _write_state(state)
        _observations.pop(addon_id, None)
        _activity.pop(addon_id, None)
        _disable_pending.discard(addon_id)
        _bump_revision()
        return {**current, "installed": False, "enabled": False, "state": "not_installed"}


def update_health(addon_id: str, report: AddonHealthReport, *, failed: bool = False) -> dict[str, Any]:
    with _LOCK:
        current = status(addon_id)
        if not current["enabled"]:
            raise AddonRegistryError("無効な拡張機能のhealthは更新できません")
        previous = _observations.get(addon_id)
        failures = (previous.consecutive_failures if previous else 0) + 1 if failed else 0
        healthy = (previous.consecutive_healthy if previous else 0) + 1 if report.status == AddonHealthState.HEALTHY else 0
        _observations[addon_id] = HealthObservation(report, time.time(), failures, healthy)
        # 正常なときの message（預かり物の報告）は画面に出さない。変わっても拡張機能の一覧は読み直させない
        shown = report.model_copy(update={"message": ""}) if report.status == AddonHealthState.HEALTHY else report
        before = previous.report if previous else None
        if before is not None and before.status == AddonHealthState.HEALTHY:
            before = before.model_copy(update={"message": ""})
        if before != shown:
            _bump_revision()
        return status(addon_id)


def _contribution_availability(report: AddonHealthReport | None, kind: str, item_id: str) -> str:
    if report is None:
        return ContributionAvailability.UNAVAILABLE.value
    value = report.contributions.get(f"{kind}:{item_id}")
    if value is None:
        return ContributionAvailability.AVAILABLE.value
    return value.value if isinstance(value, ContributionAvailability) else value.state.value


def effective_for_permissions(permissions: set[str]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    addons: list[dict[str, Any]] = []
    for manifest, _warnings in manifests():
        item = status(manifest.id)
        if not item["enabled"]:
            continue
        granted = set(item["granted_capabilities"])
        # 更新で新しい host 機能を要求し始めた add-on を、丸ごと隠さない。以前は
        # 未許可が 1 つでもあると一覧から消え、利用者は理由も分からないまま
        # 使えていた画面を失った。実際の防御は呼び出しごとに bridge が行う
        # (capability_not_granted) ので、ここで隠すのは二重で、締め出すだけだった。
        # 許可済みの範囲で使い続けられるようにし、未許可のものは承認待ちとして伝える。
        pending = sorted(set(manifest.host_capabilities) - granted)
        report = _observations.get(manifest.id).report if manifest.id in _observations else None
        addons.append({
            "id": manifest.id,
            "name": manifest.name,
            "machine": item["machine"],
            "state": item["state"],
            "pending_capabilities": pending,
            "health": report.model_dump(mode="json") if report else None,
        })
        for kind in type(manifest.contributions).model_fields:
            for contribution in getattr(manifest.contributions, kind):
                if contribution.permission not in permissions:
                    continue
                availability = _contribution_availability(report, kind.rstrip("s"), contribution.id)
                navigation = kind == "navigation"
                setup_surface = kind in {"navigation", "embedded_views", "settings"}
                overall_unavailable = report is None or report.status in {
                    AddonHealthState.UNAVAILABLE,
                } or (report.status == AddonHealthState.SETUP_REQUIRED and not setup_surface)
                if not navigation and (availability == ContributionAvailability.UNAVAILABLE.value or overall_unavailable):
                    continue
                groups.setdefault(kind, []).append({
                    "addon_id": manifest.id,
                    **contribution.model_dump(mode="json"),
                    "availability": availability,
                })
    for values in groups.values():
        values.sort(key=lambda value: (value.get("order", 100), value["addon_id"], value["id"]))
    payload = {"revision": revision(), "addons": addons, "contributions": groups}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    payload["etag"] = f'"{hashlib.sha256(canonical).hexdigest()}"'
    return payload


def record_activity(addon_id: str, method: str, result: str, metadata: dict[str, Any] | None = None) -> None:
    with _LOCK:
        status(addon_id)
        bounded_metadata = {
            key: value for key, value in (metadata or {}).items()
            if key in {"duration_ms", "status_code", "field_count", "byte_count"}
            and isinstance(value, (int, float)) and not isinstance(value, bool)
        }
        _activity[addon_id].appendleft({
            "at": time.time(),
            "method": method[:128],
            "result": result[:32],
            "metadata": bounded_metadata,
        })


def activity(addon_id: str) -> list[dict[str, Any]]:
    with _LOCK:
        status(addon_id)
        return list(_activity.get(addon_id, ()))


def reset_runtime_state_for_tests() -> None:
    global _revision
    with _LOCK:
        _observations.clear()
        _manifest_cache.clear()
        _activity.clear()
        _disable_pending.clear()
        _revision = 0
