"""
目的: URL 取り込みの出典・資料集・現在の認可・履歴の照合。
根拠: 生 URL の認証情報や旧認可により公開・取り込みへ誤用しない。
評価: 合成URLと署名メタデータをテスト用HTTP応答で保持し、出典の重複判定・旧再開情報・診断内容・PDF保存のスコープを確認する。 合成資料のみ。
対象: feature:knowledge, file:backend/app/knowledge/url_origin.py
"""
import hashlib
import hmac
import json
from types import SimpleNamespace
from pathlib import Path
import asyncio
import pytest
from fastapi import HTTPException

from app.knowledge import url_origin, store, ingest_resume, bulk
from app.workflows import knowledge_router as cr, rag, scrape_tools
from app.web_collector import router as web_router


@pytest.fixture(autouse=True)
def synthetic_key(monkeypatch):
    monkeypatch.setattr(url_origin, "_digest", lambda purpose, message: hmac.new(b"fixture-key-not-product", (purpose + "\0" + message).encode(), hashlib.sha256).hexdigest())


def registered_actor(monkeypatch):
    from app.database import Base, SessionLocal, engine
    from app.models import User, Role
    from app.jobs import service as jobs
    import json,uuid
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        role=Role(name="fixture-"+uuid.uuid4().hex,permissions_json=json.dumps(["workflows.edit"]))
        db.add(role); db.flush()
        user=User(username="fixture-"+uuid.uuid4().hex,password_hash="fixture",role_id=role.id,totp_enabled=True)
        db.add(user); db.commit(); uid=user.id
    job=jobs.Job(id=uuid.uuid4().hex,kind="rag.ingest_url",title="Synthetic",status="running",owner_user_id=uid)
    monkeypatch.setitem(jobs._jobs,job.id,job)
    monkeypatch.setattr(job,"set_progress",lambda *a,**k:None)
    return SimpleNamespace(id=uid),job


def test_direct_url_route_metadata_and_legacy(monkeypatch):
    collection = "synthetic-url-origin"
    store.create_collection(collection)
    user, job = registered_actor(monkeypatch)
    fetched, audited = [], []
    async def fetch(url, **kw):
        fetched.append(url)
        return "synthetic document text", "label from redirect contains CANARY", "https://cdn.invalid/path/CANARY?sig=CANARY"
    async def ingest(name, text, source, *a, **kw):
        return store.add_document(name, [store.NewChunk(text)], body=text, source=source, **kw)
    monkeypatch.setattr(scrape_tools, "fetch_document", fetch)
    monkeypatch.setattr(cr, "_ingest", ingest)
    monkeypatch.setattr(rag, "collection_exists", lambda n: True)
    monkeypatch.setattr(cr.audit, "record", lambda *a, **kw: audited.append(kw["metadata"]))
    async def run():
        a = "https://example.invalid/document/CANARY?q=ordinary+public+words"
        b = "https://example.invalid/document/CANARY?q=other+public+words"
        for url in (a, b, a):
            await cr.add_document(collection, cr.DocumentAdd.model_validate({"url": url, "source": url, "url_origin": {"scope_mac": "CALLER_CANARY", "ext_id": "CALLER_CANARY"}}), None, user, None)
        assert fetched == [a, b, a]
        rows = store.list_documents(collection)
        assert len(rows) == 2 and len({row["ext_id"] for row in rows}) == 2
        assert all(row["url"] == row["source"] == row["title"] == "https://example.invalid/" for row in rows)
        assert "CANARY" not in repr(rows) + repr(audited)
        assert all(x.startswith("web-hmac256:") for x in [row["ext_id"] for row in rows])
        for url in ("https://u:CANARY@example.invalid/a", "https://example.invalid/a?access_token=CANARY"):
            with pytest.raises(HTTPException) as error:
                await cr.add_document(collection, cr.DocumentAdd(url=url), None, user, None)
            assert error.value.status_code == 422 and "CANARY" not in str(error.value.detail)
        assert fetched == [a,b,a]
        # Legacy raw record remains unchanged when import would duplicate it.
        old = "https://legacy.invalid/doc?q=ordinary"
        store.add_document(collection, [store.NewChunk("legacy")], body="legacy", source="legacy", ext_id="web:" + old)
        before = store.list_documents(collection)
        with pytest.raises(HTTPException) as error:
            await cr.add_document(collection, cr.DocumentAdd(url=old), None, user, None)
        assert error.value.status_code == 422 and "旧形式" in error.value.detail
        assert store.list_documents(collection) == before
    asyncio.run(run())


def test_scope_bound_resume_and_legacy_reject(tmp_path, monkeypatch):
    from app.knowledge import intake
    store.create_collection("collection")
    user, job = registered_actor(monkeypatch)
    scope = intake.capture_processing_scope("collection", job=job)
    authorized = url_origin.authorize("https://site.invalid/path?q=ordinary", "collection", user.id)
    proof = url_origin.seal_resume(authorized, upload_id="synthetic-upload", scope=scope, job=job, source_sha="f"*64, aliases=(authorized.origin.ext_id,))
    path = tmp_path / "safe.pdf"
    params = ingest_resume.pdf_params(collection="collection", path=path, upload_id="synthetic-upload", user_id=user.id, title="https://site.invalid/", describe_figures=False, quality=None, exclusive=False, url_origin=proof)
    assert "ordinary" not in repr(params) and "/path" not in repr(params)
    def resumed(p):
        return url_origin.resume_origin(p, scope=scope, job=job)
    assert resumed(params)["ext_id"] == authorized.origin.ext_id
    for key, value in [("collection", "other"), ("user_id", user.id+1), ("upload_id", "other")]:
        with pytest.raises(ValueError):
            resumed({**params, key: value})
    with pytest.raises(ValueError):
        resumed({**params, "url": "https://site.invalid/?token=CANARY"})
    with pytest.raises(ValueError):
        resumed({**params, "url_origin": {**params["url_origin"], "path": "/tmp/CANARY"}})
    with pytest.raises(ValueError):
        resumed({**params, "url_origin": {**params["url_origin"], "url": "https://other.invalid/"}})


def test_job_reject_before_create_and_sanitizes_denial(monkeypatch):
    from app.jobs import service as jobs
    user, _ = registered_actor(monkeypatch)
    store.create_collection("synthetic")
    monkeypatch.setattr(rag, "collection_exists", lambda n: True)
    def forbidden(*a, **kw):
        raise AssertionError("must not create job")
    monkeypatch.setattr(jobs, "create", forbidden)
    async def reject(url, **kw):
        raise HTTPException(409, {"code": "robots_denied", "message": "redirect URL CANARY"})
    monkeypatch.setattr(web_router, "refuse_closed_site", reject)
    async def run():
        for url, code in [("https://site.invalid/a?api_key=CANARY", 422), ("https://site.invalid/a?q=public", 409)]:
            with pytest.raises(HTTPException) as error:
                await cr.ingest_job("synthetic", cr.DocumentAdd(url=url), None, user, None)
            assert error.value.status_code == code and "CANARY" not in repr(error.value.detail)
    asyncio.run(run())


def test_dedup_collection_scope_and_concurrent_same_identity():
    from concurrent.futures import ThreadPoolExecutor
    a = "https://EXAMPLE.invalid:443/doc?q=public+words"
    b = "https://example.invalid/doc?q=public+words"
    first, other = "synthetic-atomic-a", "synthetic-atomic-b"
    for name in (first, other):
        store.create_collection(name)
    authority = url_origin.authorize(a, first, 7)
    assert authority.origin == url_origin.authorize(b, first, 7).origin
    assert authority.origin.ext_id != url_origin.authorize(b, other, 7).origin.ext_id
    def insert(i):
        return store.add_document(first, [store.NewChunk("synthetic repeated")], source=authority.origin.url,
                                  body="synthetic repeated", **authority.origin.fields())
    with ThreadPoolExecutor(max_workers=4) as executor:
        got = list(executor.map(insert, range(4)))
    assert len(store.list_documents(first)) == 1
    store.add_document(first, [store.NewChunk("old")], source="old", body="old", ext_id="web:" + a)
    before = store.list_documents(first)
    with pytest.raises(ValueError, match="旧形式"):
        url_origin.reject_legacy(first, b)
    url_origin.reject_legacy(other, b)
    assert store.list_documents(first) == before


def test_job_error_does_not_expose_fetch_exception(monkeypatch):
    from app.jobs import service as jobs
    user, _ = registered_actor(monkeypatch)
    if store.find_collection("synthetic") is None:
        store.create_collection("synthetic")
    monkeypatch.setattr(rag, "collection_exists", lambda n: True)
    async def permitted(*a, **kw):
        return None
    monkeypatch.setattr(web_router, "refuse_closed_site", permitted)
    async def unsafe(*a, **kw):
        raise RuntimeError("redirect CANARY")
    monkeypatch.setattr(cr, "_ingest_body", unsafe)
    monkeypatch.setattr(cr.audit, "record", lambda *a, **kw: None)
    runners = []
    def create(*args, **kw):
        runners.append(args[2])
        return SimpleNamespace(id="synthetic")
    monkeypatch.setattr(jobs, "create", create)
    async def run():
        reply = await cr.ingest_job("synthetic", cr.DocumentAdd(url="https://site.invalid/a?q=public"), SimpleNamespace(headers={}), user, None)
        assert reply == {"job_id": "synthetic"}
        with pytest.raises(rag.RagError) as error:
            await runners[0](SimpleNamespace(set_progress=lambda *a: None))
        assert "CANARY" not in repr(error.value)
    asyncio.run(run())


def test_pdf_fallback_actual_route_and_scoped_upload(monkeypatch, tmp_path):
    from app.knowledge import upload
    from app.knowledge.reader import register
    from app.web_collector import save
    user, job = registered_actor(monkeypatch)
    collection = "synthetic-pdf-origin"
    store.create_collection(collection)
    opened, seen = [], []
    async def probe(url, **kw):
        assert kw["stop_at_pdf"]
        return None
    async def download(url, folder, **kw):
        opened.append(url)
        folder.mkdir(parents=True)
        path = folder / "CANARY.pdf"
        path.write_bytes(b"%PDF-1.0\nsynthetic")
        return save.Saved(path, path.stat().st_size, "https://cdn.invalid/CANARY?sig=CANARY")
    async def ingest_file(name, path, **kw):
        seen.append((name, path.name, kw["url"], kw["source"], kw["ext_id"], kw["title"]))
        assert path.read_bytes() == b"%PDF-1.0\nsynthetic"
        return {"doc_id": 1}
    monkeypatch.setattr(scrape_tools, "fetch_document", probe)
    monkeypatch.setattr(save, "save_url", download)
    monkeypatch.setattr(upload, "root", lambda: tmp_path / "uploads")
    monkeypatch.setattr(register, "ingest_file", ingest_file)
    url = "https://source.invalid/CANARY?q=ordinary"
    async def run():
        result, display = await cr._ingest_body(collection, cr.DocumentAdd(url=url), user, job=job)
        assert result["doc_id"] == 1 and display == "https://source.invalid/"
        assert len(seen) == 1 and seen[0][1] == "document.pdf"
        assert "CANARY" not in repr(seen)
        assert not list(upload.root().iterdir())
        store.add_document(collection, [store.NewChunk("legacy")], body="legacy", ext_id="web:https://cdn.invalid/CANARY?sig=CANARY")
        before = store.list_documents(collection)
        with pytest.raises(rag.RagError) as error:
            await cr._ingest_body(collection, cr.DocumentAdd(url=url), user, job=job)
        assert "CANARY" not in str(error.value)
        assert len(seen) == 1 and store.list_documents(collection) == before and not list(upload.root().iterdir())
    asyncio.run(run())


def test_actual_text_admission_and_embedding_diagnostic_do_not_record_redirect(monkeypatch):
    logged = []
    monkeypatch.setattr(rag.logger, "warning", lambda fmt, *args, **kwargs: logged.append(fmt % args))
    collection = "synthetic-safe-embed-fallback"
    store.create_collection(collection)
    user, job = registered_actor(monkeypatch)
    signed = "https://cdn.invalid/document?q=REDIRECT_CANARY&sig=REDIRECT_CANARY"
    opened, audited = [], []
    async def collect(url, **kw):
        opened.append(url)
        return "synthetic content for text intake", "REDIRECT_CANARY", signed
    async def fail(*args, **kwargs):
        raise rag.RagError(signed)
    monkeypatch.setattr(scrape_tools, "fetch_document", collect)
    monkeypatch.setattr(rag, "_embed_batched", fail)
    monkeypatch.setattr(cr.audit, "record", lambda *a, **kw: audited.append(kw["metadata"]))
    async def run():
        reply = await cr.add_document(collection, cr.DocumentAdd(url="https://public.invalid/doc?q=ordinary"), None, user, None)
        assert reply["embedded"] is False
        assert reply["embed_error"] == "RagError"
        assert "REDIRECT_CANARY" not in repr(reply) + repr(audited) + repr(logged)
        rows = store.list_documents(collection)
        assert len(rows) == 1 and "REDIRECT_CANARY" not in repr(rows)
        assert "REDIRECT_CANARY" not in b"".join(bulk.iter_export(collection)).decode()
    asyncio.run(run())


def test_alias_added_between_early_check_and_actual_store_is_rejected_before_reset(monkeypatch):
    collection = "synthetic-late-legacy-race"
    store.create_collection(collection)
    origin_url = "https://example.invalid/doc?q=ordinary+words"
    signed = "https://cdn.invalid/file?token=CANARY"
    user, job = registered_actor(monkeypatch)
    store.add_document(collection, [store.NewChunk("other")], body="other", ext_id="unrelated")
    before = []
    async def collect(url, **kw):
        return "synthetic body", "ignored", signed
    async def embed(*args, **kwargs):
        # This simulates another writer winning admission after the early URL
        # duplicate check, before intake.write begins its write transaction.
        store.add_document(collection, [store.NewChunk("legacy")], body="legacy", ext_id="web:" + signed)
        before[:] = store.list_documents(collection)
        return [None]
    monkeypatch.setattr(scrape_tools, "fetch_document", collect)
    monkeypatch.setattr(rag, "_embed_batched", embed)
    monkeypatch.setattr(cr.audit, "record", lambda *a, **kw: pytest.fail("must not record success"))
    async def run():
        with pytest.raises(HTTPException) as error:
            await cr.add_document(collection, cr.DocumentAdd(url=origin_url, reset=True), None, user, None)
        assert error.value.status_code == 422 and "CANARY" not in repr(error.value.detail)
        assert len(before) == 2 and store.list_documents(collection) == before
    asyncio.run(run())
