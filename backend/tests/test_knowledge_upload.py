"""端末のファイルを選んで送る Knowledge の投入口（knowledge/upload.py・POST /knowledge/uploads）。

目的:
- アシスタントの添付と同じ考え方（multipart・1 MiB ずつディスクへ・上限で 413・失敗で消す）で、本・PDF・規格・テキストを受けること。
  サーバーのパスを打ち込む道（path）は残り、upload_id と同時に・どちらも無しで渡すと 422。
- 拡張子だけを信じず中身を確かめる（PDF の頭・EPUB の zip）。ファイル名は安全化（ディレクトリ・制御文字を落とす）。
- 受けたファイルは取り込み（既存の ingest_file＝判定シート・intake の経路）へそのまま渡り、済めば一時の写しが消える。
  ほかの利用者の upload_id・種類違いは使えない。監査（knowledge.upload・add_pdf の via）に残る。
評価: 隔離した data に自作の小さなファイルを送る。LLM・埋め込みは呼ばない。
対象: feature:knowledge, api:POST /api/v1/knowledge/uploads, file:backend/app/knowledge/upload.py
根拠: 2026-12-04 利用者「Knowledge など、本の投入口などはアクセスしている端末からデータを投入したい。AI assistant の添付機能はそうなっていた」。
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import data_dir
from app.knowledge import store, upload
from app.knowledge.reader import register
from tests.conftest import CSRF_HEADERS
from tests.test_reader_harness import _epub

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
URL = "/api/v1/knowledge/uploads"


@pytest.fixture(autouse=True)
def fresh():
    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


def _post(client, name, data, ctype="application/octet-stream"):
    return client.post(URL, files={"file": (name, data, ctype)}, headers=CSRF_HEADERS)


def test_pdf_epub_and_text_are_accepted_and_kept_under_a_safe_name(admin_client, tmp_path):
    r = _post(admin_client, "../../etc/本 の.pdf", PDF)
    assert r.status_code == 201
    body = r.json()
    assert body["kind"] == "pdf" and body["bytes"] == len(PDF) and "/" not in body["name"] and body["name"].endswith(".pdf")
    saved = upload.root() / body["upload_id"] / body["name"]
    assert saved.read_bytes() == PDF
    epub = _epub(tmp_path)
    assert _post(admin_client, "b.epub", epub.read_bytes()).json()["kind"] == "epub"
    assert _post(admin_client, "n.md", "# 見出し".encode()).json()["kind"] == "text"


def test_content_is_checked_not_only_the_extension(admin_client):
    assert _post(admin_client, "fake.pdf", b"hello world").status_code == 422
    assert _post(admin_client, "fake.epub", b"PK-not-a-zip").status_code == 422
    assert _post(admin_client, "bin.txt", b"abc\x00def").status_code == 422
    assert _post(admin_client, "x.exe", b"MZ").status_code == 422
    assert _post(admin_client, "empty.pdf", b"").status_code == 422
    assert list((upload.root()).iterdir()) == []              # 断ったものは残らない


def test_over_the_limit_is_413_and_nothing_is_left(admin_client, monkeypatch):
    monkeypatch.setattr(upload, "max_bytes", lambda: 1024)
    r = _post(admin_client, "big.pdf", PDF + b"0" * 4096)
    assert r.status_code == 413
    assert list(upload.root().iterdir()) == []


def test_default_limit_is_1gib_for_books():
    assert upload.max_bytes() == 1024 * 1024 * 1024


def test_upload_requires_login():
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).post(URL, files={"file": ("a.pdf", PDF)}, headers=CSRF_HEADERS).status_code in (401, 403)


def test_book_job_takes_an_upload_id_and_discards_the_copy(admin_client, monkeypatch):
    from app.jobs import service as jobs

    up = _post(admin_client, "本.pdf", PDF).json()
    calls = []

    async def fake_ingest(collection, p, **kw):
        calls.append((collection, p.name, p.read_bytes()))
        return {"doc_id": 1}

    monkeypatch.setattr(register, "ingest_file", fake_ingest)
    r = admin_client.post("/api/v1/knowledge/books/pdf-jobs", json={"upload_id": up["upload_id"], "title": "T"}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    job = jobs.get(r.json()["job_id"])

    async def finish():
        await asyncio.wait_for(job.task, 10)

    admin_client.portal.call(finish)
    assert job.status == "succeeded", job.error
    assert calls == [("books", up["name"], PDF)]               # 既存の ingest_file（判定シートの経路）へ渡る
    assert not (upload.root() / up["upload_id"]).exists()      # 済んだら一時の写しは消える


def test_path_and_upload_id_are_exclusive_and_other_users_or_kinds_are_refused(admin_client):
    up = _post(admin_client, "a.pdf", PDF).json()
    url = "/api/v1/knowledge/books/pdf-jobs"
    assert admin_client.post(url, json={}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post(url, json={"path": "/x.pdf", "upload_id": up["upload_id"]}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post(url, json={"upload_id": "0" * 32}, headers=CSRF_HEADERS).status_code == 404
    assert admin_client.post(url, json={"upload_id": "../../x"}, headers=CSRF_HEADERS).status_code == 404
    text = _post(admin_client, "t.txt", b"abc").json()
    assert admin_client.post(url, json={"upload_id": text["upload_id"]}, headers=CSRF_HEADERS).status_code == 422   # テキストは本に入れない
    with pytest.raises(upload.UploadError):
        upload.resolve(up["upload_id"], user_id=999999, kinds=("pdf",))                                       # ほかの利用者


def test_text_upload_feeds_ingest_jobs_source_and_is_discarded(admin_client, monkeypatch):
    from app.jobs import service as jobs
    from app.workflows import knowledge_router, rag

    up = _post(admin_client, "メモ.md", "本文です".encode()).json()
    monkeypatch.setattr(rag, "collection_exists", lambda n: True)
    seen, made = [], []

    class FakeJob:
        id = "j"

        def set_progress(self, *a, **k):
            pass

    async def fake_ingest(name, text, source, api_key, reset, strategy):
        seen.append((text, source))
        return {"added_chunks": 1}

    monkeypatch.setattr(knowledge_router, "_ingest", fake_ingest)
    monkeypatch.setattr(jobs, "create", lambda kind, label, run, **kw: (made.append(run), FakeJob())[1])
    r = admin_client.post("/api/v1/knowledge/collections/c/ingest-jobs", json={"upload_id": up["upload_id"]}, headers=CSRF_HEADERS)
    assert r.status_code == 201
    asyncio.run(made[0](FakeJob()))
    assert seen == [("本文です", up["name"])] and not (upload.root() / up["upload_id"]).exists()


def test_upload_is_audited(admin_client):
    from app.audit import service as audit  # noqa: F401
    from app.database import SessionLocal
    from app.models import AuditLog

    up = _post(admin_client, "a.pdf", PDF)
    assert up.status_code == 201
    try:
        with SessionLocal() as db:
            row = db.query(AuditLog).filter(AuditLog.action == "knowledge.upload").order_by(AuditLog.id.desc()).first()
        assert row is not None and "a.pdf" in (row.metadata_json if hasattr(row, "metadata_json") else str(row.__dict__))
    finally:
        # Leave no synthetic product upload behind for other API tests.
        upload.discard(up.json()["upload_id"])
