"""Trusted producer adapters for retained assistant images, never model-supplied paths."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx

from PIL import Image
from sqlalchemy import select

from app.addons import execution
from app.database import SessionLocal
from app.jobs import service as jobs
from app.models import ChatMessage, Conversation, User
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
    repo = getattr(box, "repo", None)
    if not isinstance(repo, Path):
        return set()
    try:
        if chat_server.workspace_box(repo, owner_id) is None:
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


_WEB_REQUEST = re.compile(
    r"(?:画像|写真|イラスト)(?:を|も)?(?:検索して|探して|見つけて)|"
    r"(?:Web|ウェブ|ネット).{0,16}(?:画像|写真|イラスト).{0,12}(?:見せて|出して)|"
    r"(?:image search for|(?:find|search for|look up).{0,60}(?:images|photos|pictures))", re.I)
_WEB_RASTER = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def _public_link(url: object) -> str | None:
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or any(ord(c) < 33 for c in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme in {"http", "https"} and parts.hostname and parts.username is None
                and parts.password is None and parts.port in {None, 80, 443} and "\\" not in url):
            return url
    except ValueError:
        pass
    return None


async def _web_pixels(url: str) -> bytes | None:
    from app.web_collector import egress

    async with egress.guarded_client(timeout=5, headers={"Accept": "image/png,image/jpeg,image/webp,image/gif",
                                                         "Accept-Encoding": "identity",
                                                         "User-Agent": "ControlDeck/1.0 (https://github.com/souten-yd/ControlDeck)"}) as client:
        for _ in range(3):
            next_url = _public_link(url)
            if next_url is None:
                return None
            async with client.stream("GET", next_url) as response:
                redirect = egress.redirect_target(next_url, response)
                if redirect:
                    url = redirect
                    continue
                if (response.status_code != 200
                        or response.headers.get("content-type", "").split(";")[0].strip().lower() not in _WEB_RASTER
                        or response.headers.get("content-encoding", "identity").strip().lower() != "identity"):
                    return None
                length = response.headers.get("content-length")
                if length is not None and (not length.isdecimal() or int(length) > assistant_images.MAX_BYTES):
                    return None
                data = bytearray()
                async for chunk in response.aiter_raw(chunk_size=65_536):
                    if len(data) + len(chunk) > assistant_images.MAX_BYTES:
                        return None
                    data.extend(chunk)
                return bytes(data)
    return None


def _web_reference(conv_id: str, row: dict) -> list[dict]:
    from app.workflows.reference_registry import register_sources

    with SessionLocal() as db:
        return register_sources(db, conv_id, [row])


async def retain_web_search(conv_id: str, assistant_id: str, query: str,
                            refs: list[dict[str, str]]) -> list[dict]:
    """Find raster images only on explicit request via configured SearXNG, not a URL/tool proxy."""
    from app.security import offline
    from app.web_collector import egress
    from app.workflows import research_tools

    if (len(refs) >= assistant_images.MAX_IMAGES or offline.external_research_blocked()
            or not 0 < len(query) <= 500 or not _WEB_REQUEST.search(query)
            or "://" in query or any(mark in query for mark in ("検索しない", "探さない", "not search"))):
        return []
    try:
        candidates = await asyncio.wait_for(research_tools.engine_search(
            "searxng", query, 4, categories="images", retain_image_metadata=True), timeout=12)
    except (TimeoutError, ValueError, research_tools.SearchEngineError, egress.EgressRejected,
            offline.ExternalResearchBlocked):
        return []
    sources = []
    for hit in candidates[:4]:
        if len(refs) >= assistant_images.MAX_IMAGES or len(sources) >= 2:
            break
        links = dict.fromkeys(filter(None, (
            _public_link(hit.get("image_url")), _public_link(hit.get("image_thumbnail_url")),
        )))
        source_url = _public_link(hit.get("url"))
        if not links or not source_url:
            continue
        ref = None
        for target in links:
            try:
                data = await asyncio.wait_for(_web_pixels(target), timeout=6)
                if data is None:
                    continue
                ref = await asyncio.to_thread(assistant_images.save, conv_id, assistant_id, "web", data)
                break
            except (TimeoutError, OSError, ValueError, httpx.HTTPError, egress.EgressRejected,
                    offline.ExternalResearchBlocked, Image.DecompressionBombError):
                continue
        if ref is None:
            continue
        if any(item["id"] == ref["id"] for item in refs):
            continue
        registered = await asyncio.to_thread(_web_reference, conv_id, {
            "title": str(hit.get("title") or "画像の出典")[:240], "url": source_url, "source": str(hit.get("source") or "SearXNG"),
        })
        if registered:
            ref["reference_id"] = registered[0]["reference_id"]
            sources.extend(registered)
        refs.append(ref)
    return sources


_PRIOR_CAPTURE = re.compile(
    r"(?:さっき|先ほど|前の|直前|同じ|この会話).{0,22}(?:スクショ|画面の記録|キャプチャ).{0,16}(?:表示|見せ|出して)|"
    r"(?:show|display).{0,30}(?:previous|last|same).{0,20}(?:screenshot|screen capture)", re.I)


def retain_prior_capture(conv_id: str, assistant_id: str, owner_id: int, query: str,
                         refs: list[dict[str, str]]) -> bool:
    """For ordinary chat, reuse an already authorized capture from this conversation only."""
    if len(refs) >= assistant_images.MAX_IMAGES or not _PRIOR_CAPTURE.search(query):
        return False
    with SessionLocal() as db:
        conversation = db.get(Conversation, conv_id)
        current = db.get(ChatMessage, assistant_id)
        if (conversation is None or conversation.owner_user_id != owner_id or current is None
                or current.conversation_id != conv_id or current.role != "assistant"):
            return False
        rows = db.scalars(select(ChatMessage).where(
            ChatMessage.conversation_id == conv_id, ChatMessage.role == "assistant", ChatMessage.status == "completed",
            ChatMessage.created_at <= current.created_at, ChatMessage.id != current.id,
            ChatMessage.meta_json.contains('"output_images"'),
        ).order_by(ChatMessage.created_at.desc()).limit(20)).all()
        previous = [(row.id, row.meta_json) for row in rows]
    for message_id, metadata in previous:
        try:
            offered = assistant_images.references(json.loads(metadata or "{}"))
        except ValueError:
            continue
        known = {ref["id"] for ref in refs}
        captures = [ref for ref in offered if ref["source"] == "capture" and ref["id"] not in known]
        if not captures:
            continue
        copied = assistant_images.copy(conv_id, message_id, conv_id, assistant_id,
                                       {"output_images": captures[:assistant_images.MAX_IMAGES - len(refs)]})
        if copied:
            refs.extend(copied)
            return True
    return False
