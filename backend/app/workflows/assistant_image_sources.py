"""Trusted producer adapters for retained assistant images, never model-supplied paths."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re

from PIL import Image

from app.addons import execution
from app.database import SessionLocal
from app.jobs import service as jobs
from app.models import User
from app.security.deps import user_permissions
from app.workflows import assistant_images

logger = logging.getLogger(__name__)
MEDIA_ADDON = "media-forge"
MEDIA_GENERATE = "media.generate"
MEDIA_TOOL_NAME = "generate_reply_image"
_MEDIA_ID = re.compile(r"asset_[0-9a-f]{32}")
_IMAGE_TERM = re.compile(r"画像|イラスト|絵|立ち絵|image|illustration|picture|artwork", re.I)
_CREATE_TERM = re.compile(r"生成|作って|描いて|作成|generate|draw|create|make", re.I)
MEDIA_TOOL = {"type": "function", "function": {
    "name": MEDIA_TOOL_NAME,
    "description": "利用者が依頼した画像を MediaForge で生成して返答の中に出す。検索・説明だけの依頼には使わない。",
    "parameters": {"type": "object", "properties": {"prompt": {"type": "string"}}, "required": ["prompt"]},
}}


def image_generation_requested(query: str) -> bool:
    return bool(_IMAGE_TERM.search(query) and _CREATE_TERM.search(query))


def _tool_permissions(owner_id: int) -> set[str]:
    with SessionLocal() as db:
        user = db.get(User, owner_id)
        return user_permissions(user) if user is not None and user.is_active else set()


async def retain_mediaforge(conv_id: str, assistant_id: str, job: jobs.Job, *, owner_id: int,
                            refs: list[dict[str, str]]) -> bool:
    """A host-owned succeeded image job is the attestation; never accept an asset ID from a model."""
    if (len(refs) >= assistant_images.MAX_IMAGES or job.owner_user_id != owner_id or job.status != "succeeded"
            or job.kind != f"addon.agent_tool.{MEDIA_ADDON}.{MEDIA_GENERATE}"):
        return False
    result = job.result
    if not isinstance(result, dict) or result.get("job_id") != job.id:
        return False
    output = result.get("output")
    asset_id = output.get("asset_id") if isinstance(output, dict) else None
    if not isinstance(asset_id, str) or not _MEDIA_ID.fullmatch(asset_id):
        return False
    try:
        data = await execution.fetch_asset(MEDIA_ADDON, "/api/v1/assets/{id}/content", asset_id,
                                           subject=f"job:{job.id}", actor_user_id=owner_id,
                                           limit=assistant_images.MAX_BYTES)
        ref = await asyncio.to_thread(assistant_images.save, conv_id, assistant_id, "mediaforge", data)
    except (execution.AddonExecutionError, OSError, ValueError, Image.DecompressionBombError) as exc:
        logger.warning("MediaForge の返答画像を保存できません: %s", type(exc).__name__)
        return False
    if not any(item["id"] == ref["id"] for item in refs):
        refs.append(ref)
    return True


async def generate(conv_id: str, assistant_id: str, owner_id: int, prompt: str,
                   refs: list[dict[str, str]]) -> bool:
    if len(refs) >= assistant_images.MAX_IMAGES or not prompt or len(prompt) > 4000:
        return False
    permissions = await asyncio.to_thread(_tool_permissions, owner_id)
    if "workflows.run" not in permissions:
        return False
    try:
        job = await execution.create_agent_tool_job(
            MEDIA_ADDON, MEDIA_GENERATE, {"operation": "image.generate", "intent": prompt},
            owner_user_id=owner_id, permissions=permissions)
        await execution.wait_agent_tool_job(job)
    except execution.AddonExecutionError as exc:
        logger.warning("MediaForge の画像生成に失敗: %s", exc.code)
        return False
    return await retain_mediaforge(conv_id, assistant_id, job, owner_id=owner_id, refs=refs)


async def retain_opencode_mediaforge(conv_id: str, assistant_id: str, tool: dict, *,
                                     owner_id: int, subject: str, since: float,
                                     refs: list[dict[str, str]]) -> bool:
    # Ignore model prose, arbitrary MCP tools, job IDs in arguments, and old/concurrent-server jobs.
    if (len(refs) >= assistant_images.MAX_IMAGES or tool.get("status") != "completed"
            or tool.get("name") not in {"controldeck_addons_media_generate",
                                         "controldeck_addons_media_forge_media_generate"}):
        return False
    text = tool.get("output")
    if not isinstance(text, str) or len(text) > 24_000:
        return False
    try:
        event = json.loads(text)
    except ValueError:
        return False
    job_id = event.get("job_id") if isinstance(event, dict) else None
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return False
    job = jobs.get(job_id)
    if (job is None or job.mcp_subject != subject or job.created_at < since
            or job.result != event):
        return False
    return await retain_mediaforge(conv_id, assistant_id, job, owner_id=owner_id, refs=refs)


def retain_workspace_capture(conv_id: str, assistant_id: str, workspace: str, *,
                             owner_id: int, since: float, refs: list[dict[str, str]]) -> set[str]:
    """Snapshot only image entries from the existing authorized workspace media reader."""
    from app.integrations.opencode import chat_server
    from app.maintenance import sandbox, workspace_media

    box = sandbox.load(workspace)
    try:
        if chat_server.workspace_box(box.repo, owner_id) is None:
            return set()
    except chat_server.ChatServerError:
        return set()
    consumed: set[str] = set()
    for candidate in workspace_media.media_list(box, since=since)["items"][:12]:
        if len(refs) >= assistant_images.MAX_IMAGES:
            break
        if candidate["kind"] != "image" or candidate["size"] > assistant_images.MAX_BYTES:
            continue
        try:
            descriptor, length, _mime = workspace_media.open_file(box, candidate["path"])
            with os.fdopen(descriptor, "rb") as source:
                if length > assistant_images.MAX_BYTES or os.fstat(source.fileno()).st_mtime < since:
                    continue
                data = source.read(assistant_images.MAX_BYTES + 1)
            ref = assistant_images.save(conv_id, assistant_id, "capture", data)
        except (OSError, ValueError, Image.DecompressionBombError, workspace_media.MediaNotFound):
            continue
        if not any(item["id"] == ref["id"] for item in refs):
            refs.append(ref)
        consumed.add(candidate["path"])
    return consumed
