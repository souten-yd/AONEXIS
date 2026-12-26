"""本・PDF・規格の取り込みが、サーバーの再起動のあと続きから再開できること（knowledge/ingest_resume.py・Job 基盤の再開の仕組み）。

目的: 端末から送った資料の取り込み Job が、再起動（サーバーの停止）で中断されても、送ったファイル（upload_id）を残し、
  起動後に同じ原本で取り込み直すこと。終わったとき（成功・失敗・取り消し）だけファイルを消すこと。
  掃除（upload.sweep）が、再開に使うファイルを消さないこと。
根拠: 2026-12-04 14:00 に端末から送った本の PDF（約 45MB）の取り込み（Job 391147791df2）が 14:07 の本体の自動更新の再起動で中断され、
  取り込みの finally が upload_id のファイルを捨てていたため、再開したくても原本が無かった。
評価: 隔離した data に小さな PDF を置く。取り込み本体（register.ingest_file）は差し替え、LLM・埋め込みは呼ばない。
対象: feature:knowledge, file:backend/app/knowledge/ingest_resume.py, file:backend/app/knowledge/upload.py
"""
from __future__ import annotations

import asyncio
import shutil
import time

import pytest

from app.config import data_dir
from app.jobs import service as jobs
from app.knowledge import ingest_resume, intake, store, upload
from app.knowledge.reader import register
from tests.test_jobs_persistence import _admin_id, _job_row, _run, _use_tmp_resume_dir

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def fresh(client, monkeypatch, tmp_path):
    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    store._schema_ready.clear()
    intake.create_collection("books", shard="general", kind="book", policy_kind="book")
    monkeypatch.setattr(jobs, "_shutdown_started", False)
    root = _use_tmp_resume_dir(monkeypatch, tmp_path)
    yield root
    store._schema_ready.clear()


def _stage_upload(owner: int) -> tuple[str, "object"]:
    upload_id = "a" * 32
    folder = upload.root() / upload_id
    folder.mkdir(parents=True)
    (folder / "book.pdf").write_bytes(PDF)
    import json

    (folder / ".meta.json").write_text(json.dumps({"user_id": owner, "name": "book.pdf", "kind": "pdf"}))
    return upload_id, folder


def _params(owner: int, upload_id: str) -> dict:
    return ingest_resume.pdf_params(collection="books", path=upload.root() / upload_id / "book.pdf", upload_id=upload_id,
                                    user_id=owner, title="", describe_figures=True, quality=None, exclusive=False)


async def _wait_done(job):
    while job.status in ("queued", "running"):
        await asyncio.sleep(0.01)


def test_restart_keeps_the_upload_and_the_resumed_job_ingests_the_same_file_then_discards(monkeypatch, fresh):
    owner = _admin_id()
    upload_id, folder = _stage_upload(owner)
    params = _params(owner, upload_id)
    seen: list[str] = []
    gate = asyncio.Event()

    async def blocked(collection, path, **kw):
        seen.append(str(path))
        await gate.wait()
        return {"doc_id": 1}

    monkeypatch.setattr(register, "ingest_file", blocked)

    async def before_restart():
        job = jobs.create(ingest_resume.KIND_PDF, ingest_resume.pdf_title(params), ingest_resume.pdf_runner(params),
                          owner_user_id=owner, resume=params)
        while not seen:
            await asyncio.sleep(0.01)
        # サーバーの停止（lifespan の後始末が印を立て、task が cancel される）
        monkeypatch.setattr(jobs, "_shutdown_started", True)
        job.task.cancel()
        await asyncio.gather(job.task, return_exceptions=True)
        return job.id

    old_id = _run(before_restart())
    assert (folder / "book.pdf").exists(), "再開できる間は端末から送ったファイルを消さない"
    assert (fresh / f"{old_id}.json").exists()

    # 再起動: メモリは消え、DB の running は interrupted になる
    jobs._jobs.clear()
    monkeypatch.setattr(jobs, "_shutdown_started", False)
    assert jobs.recover_on_startup() >= 1
    assert _job_row(old_id).status == "interrupted"
    seen.clear()
    gate.set()

    async def after_restart():
        resumed = await jobs.resume_after_startup()
        assert len(resumed) == 1
        job = jobs.get(resumed[0])
        await _wait_done(job)
        return job

    job = _run(after_restart())
    assert job.status == "succeeded" and job.owner_user_id == owner
    assert seen == [str(folder / "book.pdf")], "同じ原本で取り込み直す"
    assert not folder.exists(), "終わったら消す"
    assert not list(fresh.glob("*.json")), "終わった Job の再開の記録は残さない"


@pytest.mark.parametrize("how", ["success", "failure", "cancel"])
def test_upload_is_discarded_only_when_the_job_is_over(monkeypatch, how):
    owner = _admin_id()
    upload_id, folder = _stage_upload(owner)
    params = _params(owner, upload_id)
    started = asyncio.Event()

    async def fake(collection, path, **kw):
        started.set()
        if how == "failure":
            raise RuntimeError("壊れた PDF")
        if how == "cancel":
            await asyncio.sleep(60)
        return {"doc_id": 1}

    monkeypatch.setattr(register, "ingest_file", fake)

    async def go():
        job = jobs.create(ingest_resume.KIND_PDF, "t", ingest_resume.pdf_runner(params), owner_user_id=owner, resume=params)
        if how == "cancel":
            await started.wait()
            job.task.cancel()                 # 利用者の取り消し（サーバーの停止ではない）
        await _wait_done(job)
        return job

    job = _run(go())
    assert job.status == {"success": "succeeded", "failure": "failed", "cancel": "canceled"}[how]
    assert not folder.exists()


def test_user_pause_keeps_the_upload_and_cancelling_the_stopped_job_discards_it(monkeypatch):
    owner = _admin_id()
    upload_id, folder = _stage_upload(owner)
    params = _params(owner, upload_id)

    async def forever(collection, path, **kw):
        await asyncio.sleep(60)

    monkeypatch.setattr(register, "ingest_file", forever)

    async def go():
        job = jobs.create(ingest_resume.KIND_PDF, "t", ingest_resume.pdf_runner(params), owner_user_id=owner, resume=params)
        await asyncio.sleep(0.05)
        await jobs.stop(job.id)
        return job

    job = _run(go())
    assert job.status == "interrupted" and (folder / "book.pdf").exists()
    assert _run(jobs.cancel_and_wait(job.id)) is True       # 停止中の取り消し＝cleanup が消す
    assert not folder.exists()


def test_sweep_keeps_an_upload_that_a_resume_record_still_uses(monkeypatch, fresh):
    owner = _admin_id()
    upload_id, folder = _stage_upload(owner)
    other, other_folder = "b" * 32, upload.root() / ("b" * 32)
    other_folder.mkdir()
    old = time.time() - 3 * 24 * 3600
    import os

    for d in (folder, other_folder):
        os.utime(d, (old, old))
    fresh.mkdir(parents=True, exist_ok=True)
    (fresh / "j1.json").write_text(__import__("json").dumps(
        {"kind": ingest_resume.KIND_PDF, "params": _params(owner, upload_id), "owner_user_id": owner, "title": "t",
         "created_at": time.time(), "attempts": 0}))
    assert upload.sweep() == 1
    assert folder.exists() and not other_folder.exists()


def test_resume_is_closed_when_the_upload_is_gone(fresh):
    """原本が消えていたら、再開できないと記録して終える（黙って別のものを取り込まない）。"""
    owner = _admin_id()
    with pytest.raises(upload.UploadError):
        ingest_resume.pdf_runner(_params(owner, "c" * 32))


def test_standard_with_pdf_is_resumable_and_keeps_text_out_of_the_record(monkeypatch):
    from app.knowledge import router as kr
    from app.knowledge import standards

    owner = _admin_id()
    upload_id, folder = _stage_upload(owner)
    body = kr.StandardBody(designation="IEC 60034-1", instrument="purchase", pdf_upload_id=upload_id)
    params = ingest_resume.standard_params(body, path=folder / "book.pdf", user_id=owner)
    assert "text" not in params and params["pdf_upload_id"] == upload_id
    seen = {}

    async def fake_register(**kw):
        seen.update(kw)
        return {"doc_ref": "standards:1"}

    monkeypatch.setattr(standards, "register", fake_register)
    job = _run((lambda: _go_standard(params, owner))())
    assert job.status == "succeeded" and seen["pdf_path"] == str(folder / "book.pdf") and seen["designation"] == "IEC 60034-1"
    assert not folder.exists()


async def _go_standard(params, owner):
    job = jobs.create(ingest_resume.KIND_STANDARD, "t", ingest_resume.standard_runner(params), owner_user_id=owner, resume=params)
    await _wait_done(job)
    return job
