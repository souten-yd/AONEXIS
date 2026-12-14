"""目的: 同じ返答が作った MediaForge 画像だけを保存する。
根拠: 2026-12-14 利用者の要望。所有者や OpenCode のターンが違う仕事は表示しない。
対象: file:backend/app/workflows/assistant_image_sources.py
"""
import asyncio
import json
import os
from io import BytesIO

from PIL import Image

from app.jobs import service as jobs
from app.workflows import assistant_image_sources as sources
from app.workflows import assistant_images


def test_mediaforge_adapters_use_real_job_not_model_ids(monkeypatch):
    cid, mid = "0123456789abcdef", "1123456789abcdef"
    task = jobs.Job("0123456789ab", "addon.agent_tool.media-forge.media.generate", "test",
                    owner_user_id=7, status="succeeded", mcp_subject="opencode:chat-only")
    task.result = {"job_id": task.id, "output": {"asset_id": "asset_" + "1" * 32}}
    called = []

    async def fetch(addon, path, asset, **kwargs):
        assert addon == "media-forge"
        assert path == "/api/v1/assets/{id}/content"
        assert kwargs == {"subject": f"job:{task.id}", "actor_user_id": 7, "limit": assistant_images.MAX_BYTES}
        called.append(asset)
        stream = BytesIO()
        Image.new("RGB", (1, 2), "#445566").save(stream, format="PNG")
        return stream.getvalue()

    async def create(addon, name, args, **kwargs):
        assert (addon, name, args) == ("media-forge", "media.generate", {
            "operation": "image.generate", "intent": "Draw a kite illustration",
        })
        assert kwargs == {"owner_user_id": 7, "permissions": {"workflows.run"}}
        return task

    async def wait(job):
        assert job is task
        return task.result

    monkeypatch.setattr(sources.execution, "fetch_asset", fetch)
    monkeypatch.setattr(sources.execution, "create_agent_tool_job", create)
    monkeypatch.setattr(sources.execution, "wait_agent_tool_job", wait)
    monkeypatch.setattr(sources, "_tool_permissions", lambda _owner: {"workflows.run"})
    monkeypatch.setattr(sources.jobs, "get", lambda identifier: task if identifier == task.id else None)

    assert not sources.image_generation_requested("最近のニュースを教えて")
    assert not sources.image_generation_requested("画像のフォーマットって何？")
    assert sources.image_generation_requested("青い凧の画像を作って")
    assert sources.image_generation_requested("Draw a kite illustration")
    async def run():
        refs = []
        assert await sources.generate(cid, mid, 7, "Draw a kite illustration", refs)
        assert len(refs) == 1 and refs[0]["source"] == "mediaforge"

        event = {"name": "controldeck_addons_media_generate", "status": "completed", "output": json.dumps(task.result)}
        ctx = {"owner_id": 7, "subject": "opencode:chat-only", "since": task.created_at, "refs": refs}
        assert await sources.retain_opencode_mediaforge(cid, mid, event, **ctx)
        assert len(refs) == 1  # deduplication
        for overrides in ({"owner_id": 8}, {"subject": "opencode:another"}, {"since": task.created_at + 1},
                          {"refs": refs * assistant_images.MAX_IMAGES}):
            assert not await sources.retain_opencode_mediaforge(cid, mid, event, **(ctx | overrides))
        for overrides in ({"name": "shell"}, {"status": "failed"}, {"output": "/tmp/picture.png"},
                          {"output": json.dumps(task.result | {"output": {"asset_id": "https://outside.invalid/a.png"}})}):
            assert not await sources.retain_opencode_mediaforge(cid, mid, event | overrides, **ctx)
        assert called == [task.result["output"]["asset_id"]] * 2

    asyncio.run(run())


def test_workspace_capture_authority_and_write_limit(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app.integrations.opencode import chat_server
    from app.maintenance import sandbox, workspace_media

    photos = {}
    for index in range(10):
        path = tmp_path / f"capture-{index}.png"
        Image.new("RGB", (1, 2), (index, 0, 0)).save(path)
        photos[path.name] = path
    box = SimpleNamespace(repo=tmp_path)
    monkeypatch.setattr(sandbox, "load", lambda _workspace: box)
    monkeypatch.setattr(chat_server, "workspace_box", lambda repo, owner: box if repo == tmp_path and owner == 7 else None)
    opened = []

    def open_file(_box, path):
        opened.append(path)
        return os.open(photos[path], os.O_RDONLY), photos[path].stat().st_size, "image/png"

    monkeypatch.setattr(workspace_media, "open_file", open_file)
    monkeypatch.setattr(workspace_media, "media_list", lambda _box, since: {
        "items": [{"kind": "video", "size": 20, "path": "unrelated.webm"}] + [
            {"kind": "image", "size": photo.stat().st_size, "path": name} for name, photo in photos.items()],
    })
    refs = []
    cid, mid = "2123456789abcdef", "3123456789abcdef"
    assert not sources.retain_workspace_capture(cid, mid, "test", owner_id=8, since=0, refs=refs)
    assert not opened
    used = sources.retain_workspace_capture(cid, mid, "test", owner_id=7, since=0, refs=refs)
    assert len(used) == len(opened) == len(refs) == assistant_images.MAX_IMAGES
    assert len(list(assistant_images._folder(cid, mid).iterdir())) == assistant_images.MAX_IMAGES
