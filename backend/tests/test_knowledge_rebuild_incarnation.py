"""
目的: 作り直し Job における文書世代・資料集・権限の照合。
根拠: 同一 rowid・同一ハッシュへ戻った別文書を開始済み Job で取り込まない。
評価: 実登録Jobの世代変更・削除再挿入・最終書込直前の変更などを注入し、元文書の再構築が成功する場合と失敗する場合を検査する。 合成資料のみ。
対象: feature:knowledge, api:POST /api/v1/knowledge/rebuild, file:backend/app/knowledge/rebuild.py
"""
import asyncio
import hashlib
import json
from contextlib import closing
import pytest
from app.knowledge import intake, rebuild, documents, store, source_snapshot
from app.knowledge.reader import register
from app.jobs import service as jobs
from tests.test_docextract import _pdf, _text
from tests.test_knowledge_source_snapshot import isolated, post, queue
from tests.conftest import CSRF_HEADERS

@pytest.mark.parametrize("mode",["normal","cancel","generation","reinsert","legacy","commit"])
def test_rebuild_job_current_identity(admin_client, monkeypatch, mode):
    collection = "synthetic-rebuild"
    intake.create_collection(collection, shard="general",kind="paper",policy_kind="paper")
    original = _pdf([_text(60,780,14,"SYNTHETIC CC BY 4.0 ORIGINAL")])
    up,path=post(admin_client,"paper.pdf",original)
    result=queue(admin_client,up,collection)
    ref=f"general:{result['doc_id']}"
    docid=result['doc_id']
    if mode=="legacy":
        with closing(store.connect("general")) as con:
            con.execute("DELETE FROM asset_incarnations WHERE doc_id=?", (docid,)); con.commit()
    todo={"retag_ai_answers":[],"reembed":[],"reingest_pdf":[ref],"describe_figures":[]}
    monkeypatch.setattr(rebuild,"plan",lambda:todo)
    capture=source_snapshot.capture
    old_gen=[]; changed_gen=[]; record=[]
    def observed(path,**kwargs):
        snap=capture(path,**kwargs)
        if not record and kwargs.get("expected_sha"):
            record.append(snap.sha256)
            if mode=="cancel":
                job=next(j for j in jobs._jobs.values() if j.kind=="knowledge.rebuild" and j.status=="running")
                job.cancel_requested=True
            if mode in ("generation","reinsert"):
                with closing(store.connect("general")) as con:
                    old_gen.append(con.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (docid,)).fetchone()[0])
                    if mode=="generation":
                        con.execute("UPDATE asset_incarnations SET generation=randomblob(16) WHERE doc_id=?",(docid,))
                    else:
                        # Delete and reinsert the *exact* row, including its rowid,
                        # preserving original association and every compared field.
                        row=con.execute("SELECT * FROM documents WHERE id=?", (docid,)).fetchone()
                        fields=list(row.keys())
                        con.execute("DELETE FROM documents WHERE id=?", (docid,))
                        con.execute("INSERT INTO documents("+",".join(fields)+") VALUES("+",".join("?" for _ in fields)+")", tuple(row))
                    changed_gen.append(con.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (docid,)).fetchone()[0])
                    con.commit()
        return snap
    monkeypatch.setattr(source_snapshot,"capture",observed)
    if mode == "commit":
        writer=store.add_document
        def changed_at_commit(*a, **kw):
            if kw.get("_rebuild_source") is not None:
                with closing(store.connect("general")) as con:
                    old_gen.append(con.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (docid,)).fetchone()[0])
                    con.execute("UPDATE asset_incarnations SET generation=randomblob(16) WHERE doc_id=?", (docid,))
                    changed_gen.append(con.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (docid,)).fetchone()[0])
                    con.commit()
            return writer(*a, **kw)
        monkeypatch.setattr(store,"add_document",changed_at_commit)
    resp=admin_client.post("/api/v1/knowledge/rebuild",json={"describe_figures":False,"quality":"fast"},headers=CSRF_HEADERS)
    assert resp.status_code==201,resp.text
    job=jobs.get(resp.json()["job_id"])
    async def wait(): await asyncio.wait_for(job.task,15)
    admin_client.portal.call(wait)
    assert record==[hashlib.sha256(original).hexdigest()]
    if mode in ("normal","legacy"):
        assert job.status=="succeeded",job.error
        assert job.result["reingested"]==[ref]
    elif mode=="cancel":
        assert job.status!="succeeded"
    else:
        assert old_gen and changed_gen and old_gen != changed_gen
        assert job.status!="succeeded", "stale rebuild accepted across a new document incarnation"
        with closing(store.connect("general")) as con:
            assert con.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (docid,)).fetchone()[0]==changed_gen[-1]
        assert {a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original"}=={hashlib.sha256(original).hexdigest()}
