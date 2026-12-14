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
    monkeypatch.setattr(sandbox, "load", lambda _workspace: SimpleNamespace())
    assert not sources.retain_workspace_capture(cid, mid, "test", owner_id=7, since=0, refs=refs)
    assert not opened
    monkeypatch.setattr(sandbox, "load", lambda _workspace: box)
    used = sources.retain_workspace_capture(cid, mid, "test", owner_id=7, since=0, refs=refs)
    assert len(used) == len(opened) == len(refs) == assistant_images.MAX_IMAGES
    assert len(list(assistant_images._folder(cid, mid).iterdir())) == assistant_images.MAX_IMAGES


def test_web_images_begin_at_configured_search_and_keep_source(monkeypatch):
    from app.security.offline import confidential_scope
    from app.workflows import research_tools

    requested = []
    fetched = []

    async def search(engine, query, limit, **kwargs):
        assert (engine, limit, kwargs) == ("searxng", 4, {
            "categories": "images", "retain_image_metadata": True,
        })
        requested.append(query)
        return [
            {"title": "bad", "url": "https://example.invalid/page", "image_url": "file:///etc/private.png"},
            {"title": "kite", "url": "https://example.invalid/kite", "image_url": "https://example.invalid/kite.png",
             "image_thumbnail_url": "https://example.invalid/kite-thumbnail.png"},
        ]

    async def fetch(url):
        fetched.append(url)
        if url.endswith("/kite.png"):
            return None  # The original exceeded the 8 MiB guard; the source supplies a smaller image.
        image = BytesIO()
        Image.new("RGB", (2, 2), "#665544").save(image, format="PNG")
        return image.getvalue()

    def register(_conv, row):
        assert row["url"] == "https://example.invalid/kite" and "image_url" not in row
        return [row | {"reference_id": "R1"}]

    monkeypatch.setattr(research_tools, "engine_search", search)
    monkeypatch.setattr(sources, "_web_pixels", fetch)
    monkeypatch.setattr(sources, "_web_reference", register)

    async def run():
        conv, message = "4123456789abcdef", "5123456789abcdef"
        refs = []
        assert not await sources.retain_web_search(conv, message, "画像形式の違いを教えて", refs)
        assert not await sources.retain_web_search(conv, message, "https://example.invalid/a の画像を探して", refs)
        with confidential_scope():
            assert not await sources.retain_web_search(conv, message, "凧の画像を探して", refs)
        assert not requested
        cited = await sources.retain_web_search(conv, message, "凧の画像を探して", refs)
        assert requested == ["凧の画像を探して"]
        assert fetched == ["https://example.invalid/kite.png", "https://example.invalid/kite-thumbnail.png"]
        assert cited[0]["reference_id"] == refs[0]["reference_id"] == "R1"
        assert assistant_images.references({"output_images": refs}) == refs

    asyncio.run(run())


def test_web_image_download_checks_redirect_types_and_bounds(monkeypatch):
    import httpx

    from app.web_collector import egress

    seen = []

    def handle(req):
        seen.append(str(req.url))
        if req.url.path == "/link":
            return httpx.Response(302, headers={"Location": "file:///tmp/other.png"})
        if req.url.path == "/svg":
            return httpx.Response(200, headers={"Content-Type": "image/svg+xml"}, content=b"<svg/>")
        return httpx.Response(200, headers={"Content-Type": "image/png", "Content-Length": "100000000"})

    def client(**kwargs):
        assert kwargs["headers"]["User-Agent"].startswith("ControlDeck/")
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=False)

    monkeypatch.setattr(egress, "guarded_client", client)

    async def run():
        for file in ("link", "svg", "large"):
            assert await sources._web_pixels(f"https://example.invalid/{file}") is None
        assert seen == ["https://example.invalid/link", "https://example.invalid/svg", "https://example.invalid/large"]

    asyncio.run(run())


def test_local_tool_result_becomes_downloadable_reply_image(admin_client, monkeypatch):
    """Run the real local chat tool loop/checkpoint and retrieve the resulting raster."""
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation
    from app.knowledge import store as knowledge_store
    from app.models_mgmt.runtime_provider import RuntimeChunk
    from app.workflows import chat_persist, chat_tools, rag
    from tests.conftest import CSRF_HEADERS

    url = "/api/v1/chat/conversations"
    conv_id = admin_client.post(url, headers=CSRF_HEADERS).json()["id"]
    assistant_id = "6123456789abcdef"
    with SessionLocal() as db:
        owner_id = db.get(Conversation, conv_id).owner_user_id
        db.add(ChatMessage(id=assistant_id, conversation_id=conv_id, role="assistant", status="generating", content=""))
        db.commit()
    image_job = jobs.Job("6123456789ab", "addon.agent_tool.media-forge.media.generate", "generate",
                         owner_user_id=owner_id, status="succeeded")
    image_job.result = {"job_id": image_job.id, "output": {"asset_id": "asset_" + "6" * 32}}
    requests = []

    class Provider:
        tools_verified = True

        async def stream_chat(self, request, request_id=None):
            requests.append(request)
            if len(requests) == 1:
                assert sources.MEDIA_TOOL_NAME in [item["function"]["name"] for item in request.tools]
                yield RuntimeChunk("tool_call", tool_calls=[{
                    "id": "image-1", "name": sources.MEDIA_TOOL_NAME, "arguments": '{"prompt":"A red kite"}',
                }])
            else:
                remaining = {item["function"]["name"] for item in request.tools or []}
                assert sources.MEDIA_TOOL_NAME not in remaining
                assert chat_tools.SEARCH_KNOWLEDGE in remaining
                assert any("返答に添付しました" in str(m.get("content")) for m in request.messages if m["role"] == "tool")
                yield RuntimeChunk("content", content="赤い凧を作りました。")

        async def cancel(self, request_id):
            return False

    async def create(*_args, **_kwargs):
        return image_job

    async def wait(job):
        return job.result

    async def fetch(*_args, **_kwargs):
        stream = BytesIO()
        Image.new("RGB", (6, 4), "#FF0000").save(stream, format="PNG")
        return stream.getvalue()

    async def context(*_args):
        return 32768

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda _base: Provider())
    monkeypatch.setattr(chat_persist, "_context_max", context)
    monkeypatch.setattr(knowledge_store, "has_shared_collections", lambda: True)
    monkeypatch.setattr(rag, "collection_exists", lambda _collection: False)
    monkeypatch.setattr(sources.execution, "create_agent_tool_job", create)
    monkeypatch.setattr(sources.execution, "wait_agent_tool_job", wait)
    monkeypatch.setattr(sources.execution, "fetch_asset", fetch)
    monkeypatch.setattr(sources, "_tool_permissions", lambda _owner: {"workflows.run"})

    async def run():
        return await chat_persist._run_chat_job(
            jobs.Job("7123456789ab", "chat.completion", "test", owner_user_id=owner_id),
            assistant_id, conv_id, [{"role": "user", "content": "赤い凧の画像を作って"}],
            {"base_url": "http://127.0.0.1:9/v1", "model": "test", "mode": "chat", "mode_choice": "chat",
             "thinking": "off", "max_output_tokens": 128, "owner_user_id": owner_id})

    asyncio.run(run())
    rows = admin_client.get(f"{url}/{conv_id}/messages").json()["messages"]
    reply = next(row for row in rows if row["id"] == assistant_id)
    assert reply["status"] == "completed"
    refs = reply["meta"]["output_images"]
    assert len(refs) == 1 and refs[0]["source"] == "mediaforge"
    asset = admin_client.get(f"{url}/{conv_id}/messages/{assistant_id}/images/{refs[0]['id']}")
    assert asset.status_code == 200
    with Image.open(BytesIO(asset.content)) as actual:
        assert actual.size == (6, 4) and actual.getpixel((0, 0)) == (255, 0, 0, 255)
