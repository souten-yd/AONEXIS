"""Inactive-by-default fleet USB preflight. No port opens, credentials or enrollment."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.companion import service, usb
from app.config import data_dir
from app.models import CompanionDevice

logger = logging.getLogger(__name__)
BOARDS = {"display": "cores3", "watch": "stopwatch"}
_lock = threading.Lock()
Role = Literal["display", "watch"]


def enabled() -> bool:
    return os.environ.get("CONTROL_DECK_FLEET_USB_PREVIEW") == "1"


def _path() -> Path:
    return data_dir() / "companion" / "usb-fleet-boards.json"


def _records() -> dict:
    try:
        value = json.loads(_path().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def record_board(serial: str, device_id: str, board: str) -> None:
    """Bind the normalized board from a previously authorized USB registration to that exact binding."""
    if not enabled() or not serial or board not in BOARDS.values():
        return
    path = _path()
    try:
        with _lock:
            rows = _records()
            rows[serial] = {"device_id": device_id, "board": board}
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
                    tmp = f.name
                    json.dump(rows, f)
                os.replace(tmp, path)
            finally:
                if tmp and os.path.exists(tmp):
                    os.unlink(tmp)
    except OSError:
        # Do not invalidate a normal USB enrollment if optional preview evidence cannot be stored.
        logger.warning("艦隊ペアの機種確認を保存できませんでした")


def active_owner_devices(db: Session, owner: int) -> dict[str, CompanionDevice]:
    rows = db.execute(select(CompanionDevice).where(CompanionDevice.user_id == owner,
                                                   CompanionDevice.revoked_at.is_(None))).scalars()
    return {d.id: d for d in rows if service.device_out(d)["state"] == "active"}


def _board(records: dict, serial: str, device_id: str) -> str | None:
    value = records.get(serial)
    if isinstance(value, dict) and value.get("device_id") == device_id and value.get("board") in BOARDS.values():
        return value["board"]
    return None


def _registered_serials(known: dict) -> dict[str, list[str]]:
    bound: dict[str, list[str]] = {}
    for serial, device_id in known.items():
        if serial and isinstance(device_id, str):
            bound.setdefault(device_id, []).append(serial)
    return bound


def _detail(d: CompanionDevice, serials: dict, records: dict) -> dict:
    choices = serials.get(d.id, [])
    board = _board(records, choices[0], d.id) if len(choices) == 1 else None
    return {"id": d.id, "name": d.name, "board": board, "registered": len(choices) == 1}


def options(db: Session, owner: int, known: dict) -> list[dict]:
    records, serials = _records(), _registered_serials(known)
    return [_detail(d, serials, records) for d in active_owner_devices(db, owner).values() if len(serials.get(d.id, [])) == 1]


def preflight(db: Session, owner: int, display_id: str, watch_id: str, usb_role: Role,
              port: str, known: dict, ports: list[usb.Port]) -> dict:
    if display_id == watch_id:
        raise HTTPException(status_code=422, detail="表示役と操作役は別の機器を選んでください")
    devices = active_owner_devices(db, owner)
    if display_id not in devices or watch_id not in devices:
        raise HTTPException(status_code=404, detail="利用できる機器が見つかりません")
    serials, records = _registered_serials(known), _records()
    choice = {"display": devices[display_id], "watch": devices[watch_id]}
    result = {role: _detail(d, serials, records) for role, d in choice.items()}
    if any(not item["registered"] for item in result.values()):
        raise HTTPException(status_code=409, detail="2台ともこのControlDeckのUSBで登録済みである必要があります")
    if any(item["board"] is not None and item["board"] != BOARDS[role] for role, item in result.items()):
        raise HTTPException(status_code=409, detail="機種と役割が一致しません（表示役 CoreS3、操作役 StopWatch）")

    # Snapshot check only. A future write would additionally need to verify the
    # opened FD and revalidate the owner, role, board and generation at send time.
    found = next((p for p in ports if p.path == port), None)
    if found is None:
        raise HTTPException(status_code=404, detail="そのUSBの口が見つかりません")
    if found.busy:
        raise HTTPException(status_code=409, detail="そのUSBの口は使用中です")
    if not found.serial or known.get(found.serial) != choice[usb_role].id:
        raise HTTPException(status_code=409, detail="USBでつながっている機器が指定した役割の機器と一致しません")
    if sum(p.serial == found.serial for p in ports) != 1:
        raise HTTPException(status_code=409, detail="同じUSBの名乗りがあり、機器を区別できません")
    return {"dry_run": True, "can_write": False, "eligible": all(item["board"] for item in result.values()),
            "usb_role": usb_role, "devices": result}
