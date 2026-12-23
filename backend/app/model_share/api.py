"""モデルの共有の設定 API（設定 › AI › モデルの共有）。管理者（settings.manage）だけ。変更はすべて監査に残す。

- 入・切（enabled）は systemd --user の control-deck-model-share.service を start・stop する。
- roots・exclude・フォルダごとの公開・allowed_peers は settings.json に書くだけで、サーバーが次の要求から読み直す。口は再起動が要る（動いていれば restart）。
- 根は存在するディレクトリだけ。/・/home・秘密や設定の置き場・シンボリックリンクは policy.validate_root が断る。
"""
from __future__ import annotations

import asyncio
import glob
import ipaddress
import os
import socket
import subprocess
import sys

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.applications.systemd import _escape_exec_arg, user_unit_dir
from app.audit import service as audit
from app.config import REPO_ROOT, ModelShareConfig
from app.database import get_db
from app.models import User
from app.platforms import host
from app.security.deps import require_permission

from . import policy, settings

router = APIRouter(prefix="/model-share", tags=["model-share"])
MANAGE = Depends(require_permission("settings.manage"))
UNIT = "control-deck-model-share.service"


class UpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    port: int | None = Field(default=None, ge=1024, le=65535)
    roots: list[str] | None = Field(default=None, max_length=16)
    exclude: list[str] | None = Field(default=None, max_length=64)
    allowed_peers: list[str] | None = Field(default=None, max_length=32)


class FolderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=300)
    public: bool


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return host.service(*args)


def unit_installed() -> bool:
    return not host.has_systemd or (user_unit_dir() / UNIT).exists()       # systemd の無い OS では、入にするときに本体が書く


def _write_unit() -> None:
    """起動の指示書を、動いている本体と同じ Python・ソース・設定で書く（Linux は ./deck.sh model-share install が書く）。"""
    text = (REPO_ROOT / "deploy/systemd/control-deck-model-share.service.in").read_text(encoding="utf-8")
    text = text.replace("@REPO_ROOT@/.venv/bin/python", _escape_exec_arg(sys.executable)).replace("@REPO_ROOT@", str(REPO_ROOT))
    config = os.environ.get("CONTROL_DECK_CONFIG")
    if config:
        text = text.replace("[Service]\n", f"[Service]\nEnvironment={_escape_exec_arg(f'CONTROL_DECK_CONFIG={config}')}\n")
    (user_unit_dir() / UNIT).write_text(text, encoding="utf-8")


def unit_active() -> bool:
    try:
        return _systemctl("is-active", UNIT).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def _addresses(cfg: ModelShareConfig) -> list[str]:
    """この機械の、接続元の許可範囲に入る IPv4 の住所（LAN と Tailscale）。"""
    try:
        import psutil
        nets = [ipaddress.ip_network(p, strict=False) for p in cfg.allowed_peers]
        out = []
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family != socket.AF_INET or a.address.startswith("127."):
                    continue
                ip = ipaddress.ip_address(a.address)
                if any(ip.version == n.version and ip in n for n in nets):
                    out.append(f"http://{a.address}:{cfg.port}")
        return sorted(set(out))
    except Exception:  # noqa: BLE001 - 住所が取れなくても設定は返す
        return []


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _view() -> dict:
    cfg = settings.load()
    roots_out = []
    names = policy.root_names(cfg.roots)
    for name, setting in zip(names, cfg.roots):
        path = policy.expand(setting)
        try:
            policy.validate_root(path)
        except ValueError as exc:
            roots_out.append({"name": name, "path": path, "setting": setting, "valid": False, "reason": str(exc), "models": []})
            continue
        root = policy.Root(name, path, path)
        models = policy.list_root(root, cfg, with_files=False, include_hidden=True)
        roots_out.append({"name": name, "path": path, "setting": setting, "valid": True, "reason": "", "models": models})
    return {
        "settings": cfg.model_dump(),
        "status": {"active": unit_active(), "unit_installed": unit_installed(), "urls": _addresses(cfg)},
        "roots": roots_out,
    }


@router.get("")
async def get_state(user: User = MANAGE):
    return await asyncio.to_thread(_view)


def _apply_unit(enabled: bool, port_changed: bool) -> str:
    """enabled に合わせて unit を動かす。失敗は 409。"""
    if enabled:
        if not unit_installed():
            raise HTTPException(status_code=409, detail="起動の設定が未導入です（推論 PC で ./deck.sh model-share install を実行してください）")
        if not host.has_systemd:
            _write_unit()
        res = _systemctl("restart" if port_changed and unit_active() else "start", UNIT)
    else:
        res = _systemctl("stop", UNIT) if unit_active() else subprocess.CompletedProcess([], 0, "", "")
    if res.returncode != 0:
        raise HTTPException(status_code=502, detail=f"unit を操作できませんでした: {(res.stderr or res.stdout).strip()[:200]}")
    return "ok"


@router.patch("")
async def update(body: UpdateBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    cfg = settings.load()
    new = cfg.model_dump()
    data = body.model_dump(exclude_unset=True)
    changed: list[str] = []
    try:
        if "roots" in data:
            roots = [policy.STRATA_TOKEN if policy.validate_root(r) == policy.strata_dir() else policy.validate_root(r) for r in data["roots"] or []]
            new["roots"] = list(dict.fromkeys(roots))
        for k in ("exclude", "allowed_peers", "port", "enabled"):
            if k in data and data[k] is not None:
                new[k] = data[k]
        valid = ModelShareConfig.model_validate(new)
    except ValueError as exc:
        audit.record(db, "model_share.update", user=user, resource_type="model_share", result="denied", request=request,
                     metadata={"reason": str(exc)[:300]})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    port_changed = valid.port != cfg.port
    if port_changed and not unit_active() and not _port_free(valid.port):
        raise HTTPException(status_code=422, detail=f"口 {valid.port} は使われています")
    changed = [k for k in ("enabled", "port", "roots", "exclude", "allowed_peers") if getattr(valid, k) != getattr(cfg, k)]
    await asyncio.to_thread(settings.save, valid)
    if "enabled" in changed or (port_changed and unit_active()):
        try:
            await asyncio.to_thread(_apply_unit, valid.enabled, port_changed)
        except HTTPException as exc:
            audit.record(db, "model_share.update", user=user, resource_type="model_share", result="failure", request=request,
                         metadata={"changed": changed, "reason": exc.detail})
            raise
    audit.record(db, "model_share.update", user=user, resource_type="model_share", request=request, metadata={"changed": changed})
    return await asyncio.to_thread(_view)


def _hidden_after(cfg: ModelShareConfig, root: str, name: str, public: bool) -> list[str]:
    """フォルダ 1 つの公開・非公開を切り替えた後の hidden。ワイルドカード（既定の */refusal-directions）は、
    切り替える相手に当たるときだけ、ほかの当たりを明示の名前へ展開して外す。"""
    key = f"{root}/{name}"
    esc = glob.escape(key)
    if not public:
        return list(dict.fromkeys([*cfg.hidden, esc]))
    existing = []
    for r in policy.active_roots(cfg):
        for m in policy.list_root(r, cfg, with_files=False, include_hidden=True):
            existing.append(f"{r.name}/{m['name']}")
    out: list[str] = []
    for pat in cfg.hidden:
        if not policy.name_matches(key, pat):
            out.append(pat)
        elif pat != esc:
            out += [glob.escape(k) for k in existing if k != key and policy.name_matches(k, pat)]
    return list(dict.fromkeys(out))


@router.post("/folders")
async def set_folder(body: FolderBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    cfg = settings.load()
    roots = policy.active_roots(cfg)
    root = next((r for r in roots if r.name == body.root), None)
    known = {m["name"] for m in policy.list_root(root, cfg, with_files=False, include_hidden=True)} if root else set()
    if root is None or body.name not in known or body.name == policy.LOOSE:
        raise HTTPException(status_code=404, detail="そのフォルダはありません")
    new = cfg.model_copy(update={"hidden": _hidden_after(cfg, body.root, body.name, body.public)})
    await asyncio.to_thread(settings.save, new)
    audit.record(db, "model_share.folder", user=user, resource_type="model_share", resource_id=f"{body.root}/{body.name}",
                 request=request, metadata={"public": body.public})
    return await asyncio.to_thread(_view)
