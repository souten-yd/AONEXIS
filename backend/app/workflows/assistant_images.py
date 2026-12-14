"""Private assistant output snapshots. Only trusted, turn-scoped producers may write."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat

from fastapi import Depends, HTTPException, Response
from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ChatMessage, Conversation, User
from app.security.deps import require_permission
from app.workflows.chat_attachments import _attachment_root, router

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_IMAGES = 4
_SOURCES = {"capture", "web", "mediaforge"}
_ROW = re.compile(r"[0-9a-f]{16}")
_ID = re.compile(r"[0-9a-f]{64}")
_REFERENCE = re.compile(r"R[0-9A-Z]{1,12}")


def _folder(conv_id: str, message_id: str) -> Path:
    if not _ROW.fullmatch(conv_id) or not _ROW.fullmatch(message_id):
        raise ValueError("Invalid conversation or message ID")
    folder = _attachment_root(conv_id) / "assistant-images" / message_id
    if folder.resolve() != folder:
        raise ValueError("Invalid image directory")
    return folder


def _write(folder: Path, asset_id: str, blob: bytes) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(folder / asset_id, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if _read(folder, asset_id) != blob:
            raise ValueError("Existing image is invalid")
        return
    try:
        with os.fdopen(descriptor, "wb") as out:
            out.write(blob)
    except OSError:
        (folder / asset_id).unlink(missing_ok=True)
        raise


def save(conv_id: str, message_id: str, source: str, data: bytes) -> dict[str, str]:
    """Normalize a bounded raster to a metadata-free still PNG; caller attests provenance."""
    if source not in _SOURCES or not 0 < len(data) <= MAX_BYTES:
        raise ValueError("Invalid image source or size")
    with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as img:
        if img.width * img.height > MAX_PIXELS:
            raise ValueError("Image pixel limit exceeded")
        pixels = ImageOps.exif_transpose(img).convert("RGBA")
        pixels.info.clear()
        stream = BytesIO()
        pixels.save(stream, format="PNG")
        blob = stream.getvalue()
    if len(blob) > MAX_BYTES:
        raise ValueError("Retained image size limit exceeded")
    asset_id = hashlib.sha256(blob).hexdigest()
    _write(_folder(conv_id, message_id), asset_id, blob)
    return {"id": asset_id, "source": source}


def references(meta: object) -> list[dict[str, str]]:
    entries = meta.get("output_images") if isinstance(meta, dict) else None
    if not isinstance(entries, list):
        return []
    return [{"id": e["id"], "source": e["source"], **(
        {"reference_id": e["reference_id"]} if e.get("source") == "web"
        and isinstance(e.get("reference_id"), str) and _REFERENCE.fullmatch(e["reference_id"]) else {})}
            for e in entries[:MAX_IMAGES]
            if isinstance(e, dict) and isinstance(e.get("id"), str) and _ID.fullmatch(e["id"])
            and isinstance(e.get("source"), str) and e["source"] in _SOURCES]


def _read(folder: Path, asset_id: str) -> bytes:
    descriptor = os.open(folder / asset_id, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as image:
        if not stat.S_ISREG(os.fstat(image.fileno()).st_mode):
            raise ValueError("Not a regular image")
        data = image.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != asset_id:
        raise ValueError("Invalid retained image")
    return data


def copy(conv_id: str, message_id: str, target_id: str, target_message_id: str,
         meta: object) -> list[dict[str, str]]:
    copied = []
    for item in references(meta):
        try:
            blob = _read(_folder(conv_id, message_id), item["id"])
        except (OSError, ValueError):
            continue
        _write(_folder(target_id, target_message_id), item["id"], blob)
        copied.append(item)
    return copied


def remove(conv_id: str, message_id: str) -> None:
    import shutil

    try:
        shutil.rmtree(_folder(conv_id, message_id))
    except FileNotFoundError:
        pass


@router.get("/conversations/{conv_id}/messages/{message_id}/images/{asset_id}")
def get_output_image(conv_id: str, message_id: str, asset_id: str,
                     user: User = Depends(require_permission("workflows.run")),
                     db: Session = Depends(get_db)) -> Response:
    missing = HTTPException(status_code=404, detail="画像が見つかりません")
    if not _ID.fullmatch(asset_id):
        raise missing
    conv = db.get(Conversation, conv_id)
    if conv is None or conv.owner_user_id != user.id:
        raise missing
    message = db.get(ChatMessage, message_id)
    if (message is None or message.conversation_id != conv_id
            or message.role != "assistant" or message.status != "completed"):
        raise missing
    try:
        if not any(item["id"] == asset_id for item in references(json.loads(message.meta_json or "{}"))):
            raise missing
        blob = _read(_folder(conv_id, message_id), asset_id)
    except (OSError, ValueError):
        raise missing from None
    return Response(blob, media_type="image/png", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "same-origin",
    })
