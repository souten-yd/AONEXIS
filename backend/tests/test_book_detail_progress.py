"""本まわりの改善 3 つ: 前付けから著者・出版社・年を補う／章ごとに読む／取り込み中の Job の進みを DB へ残す。

目的（利用者 2026-12-04「やって」）:
1. 取り込みで書名と ISBN は取れても著者・出版社・年が空になる。前付け（Copyright のページなど）の文字から規則で取り（book.front_rules）、
   足りない項目だけを手元の LLM（patent_meta.local_completer＝require_local_target の 1 本）で補う（reader/book_front.py）。
   入っている値は上書きしない・prohibited の文書へは LLM を使わない・クラウドの道を持たない。取り込み済みの本へも Job で当てられる。
2. 目次（meta.book.toc）から章の一覧（ページ・本文の文字位置）を出し、章の範囲で原文・訳・全文の訳（翻訳キューの start・end）へ移れる（knowledge/chapters.py）。
3. 動いている Job の「running」と進み具合（段・ページ）が DB に残る（queued のままにならない）。書き込みは間隔を空ける（jobs/service.py）。
   取り込み（knowledge.pdf）は段（文字・配置・表・グラフ・索引）とページ数を set_progress で出す。
評価: 試験の中で作る架空の PDF・EPUB だけ（利用者の本・本番の data は使わない）。LLM は差し替え（手元のモデルを呼ばない）。
対象: feature:knowledge, file:backend/app/knowledge/reader/book_front.py, file:backend/app/knowledge/chapters.py, file:backend/app/jobs/service.py, api:GET /api/v1/knowledge/documents/{ref}/chapters, api:POST /api/v1/knowledge/books/front
根拠: 2026-12-04 利用者「Knowledge の本まわりの改善を 3 つまとめて行う」。
"""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from app.config import data_dir
from app.jobs import service as jobs
from app.knowledge import chapters, documents, ingest, store
from app.knowledge.reader import book, book_front, register
from tests.conftest import CSRF_HEADERS


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import storage

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()

    async def no_embed(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", no_embed)
    yield
    store._schema_ready.clear()


# ---------------------------------------------------------------- 1. 前付けの規則

@pytest.mark.parametrize("text,expected", [
    ("Copyright © 2007, Elsevier Inc.\nAll rights reserved.\nDOI 10.1016/B978-0-12-000000-0.X5000-2.",
     {"year": 2007, "publisher": "Elsevier Inc.", "doi": "10.1016/B978-0-12-000000-0.X5000-2"}),
    ("Copyright © 2010 by John Wiley & Sons, Inc. All rights reserved.\nSecond edition\nEdited by Jane Roe, Bob Lee",
     {"year": 2010, "publisher": "John Wiley & Sons, Inc.", "edition": "Second Edition", "authors": ["Jane Roe", "Bob Lee"]}),
    ("First published 2004 by Example University Press\n", {"year": 2004, "publisher": "Example University Press"}),
    ("© 2015 Jane Roe\n", {"year": 2015}),                        # 人名は出版社にしない（LLM に回す）
    ("nothing useful here", {}),
])
def test_front_rules_take_what_rules_can(text, expected):
    assert book.front_rules(text) == expected


def test_front_text_is_only_the_first_few_pages():
    body = "".join(f"〔p.{n}〕\n{'x' * 3000 if n == 1 else f'page {n}'}\n\n" for n in range(1, 40))
    front = book_front.front_text(body)
    assert "[p.1]" in front and "[p.8]" in front and "[p.9]" not in front and len(front) <= book_front.FRONT_TOTAL_CHARS


def _make_book(meta_book: dict, body: str = "", *, ai_use=None) -> str:
    store.create_collection("books", kind="book")
    adm = register.admit_for("books", "book")
    out = asyncio.run(ingest.ingest_text("books", body or "〔p.1〕\nTitle page\n\n〔p.2〕\nCopyright © 2007, Elsevier Inc.\n",
                                         title="架空の本", admission=adm, meta={"book": meta_book}))
    return f"general:{out['doc_id']}"


def test_front_fills_only_empty_fields_and_never_overwrites():
    ref = _make_book({"title": "T", "authors": ["手で直した著者"], "publisher": "", "year": None, "isbn": "", "toc": [],
                      "_from": {"authors": "manual"}})
    assert asyncio.run(book_front.process(ref, complete=None)) == "filled"
    bk = documents.get_document(ref)["meta"]["book"]
    assert bk["authors"] == ["手で直した著者"]                                     # 入っている値は守る
    assert bk["publisher"] == "Elsevier Inc." and bk["year"] == 2007
    assert bk["_from"]["publisher"] == "rule" and bk["_from"]["authors"] == "manual"
    assert bk["front"]["llm"] == "skipped" and book_front.needs_work(bk) is False        # 足りない物が無いので LLM は呼ばない


def test_front_asks_the_local_llm_only_for_what_is_still_missing_and_validates_the_answer():
    ref = _make_book({"title": "T", "authors": [], "publisher": "", "year": None, "toc": []},
                     "〔p.1〕\nPower Things\nAlice Example, Bob Sample\n〔p.2〕\nCopyright © 2007, Elsevier Inc.\n")
    prompts: list[str] = []

    async def complete(messages):
        prompts.append(messages[-1]["content"])
        return '<think>x</think>```json\n{"authors": ["Alice Example", "Bob Sample"], "year": 1999, "publisher": "Wrong"}\n```'

    assert asyncio.run(book_front.process(ref, complete=complete, model="local-test")) == "filled"
    bk = documents.get_document(ref)["meta"]["book"]
    assert bk["authors"] == ["Alice Example", "Bob Sample"] and bk["_from"]["authors"] == "llm"
    assert bk["publisher"] == "Elsevier Inc." and bk["year"] == 2007 and bk["_from"]["year"] == "rule"   # 規則で取れた物は LLM の答えで変えない
    assert bk["front"] == {**bk["front"], "ver": book_front.VERSION, "llm": "done", "model": "local-test"}
    assert len(prompts) == 1 and "authors: 著者" in prompts[0]
    assert "publisher: 出版社名" not in prompts[0] and "year: 出版年" not in prompts[0]        # 規則で済んだ項目は聞かない
    assert "Copyright" in prompts[0] and "[p.1]" in prompts[0]                                  # 渡すのは前付けの文字だけ


def test_llm_answer_parsing_rejects_junk():
    need = ["authors", "publisher", "year"]
    assert book_front.parse_llm('{"authors": ["A B"], "publisher": " P  Co ", "year": 2001}', need) == {"authors": ["A B"], "publisher": "P Co", "year": 2001}
    assert book_front.parse_llm('{"authors": [], "publisher": "", "year": 1066}', need) == {}
    assert book_front.parse_llm("not json", need) == {}
    assert book_front.parse_llm('{"year": "2003", "publisher": "X"}', ["year"]) == {"year": 2003}


def test_prohibited_documents_never_reach_the_llm(monkeypatch):
    ref = _make_book({"title": "T", "authors": [], "publisher": "", "year": None, "toc": []}, "〔p.1〕\nno front matter at all\n")
    from app.knowledge import policy_sheet

    monkeypatch.setattr(policy_sheet, "read", lambda doc: {"local_llm": False})
    called = []

    async def complete(messages):
        called.append(1)
        return "{}"

    asyncio.run(book_front.process(ref, complete=complete))
    assert called == []


def test_job_uses_the_one_local_only_completer_and_falls_back_to_rules(monkeypatch):
    ref = _make_book({"title": "T", "authors": [], "publisher": "", "year": None, "toc": []})
    from app.knowledge import analysis, patent_meta

    async def unavailable(job=None):
        raise analysis.AnalysisUnavailable("ローカルのモデルがありません")

    monkeypatch.setattr(patent_meta, "local_completer", unavailable)

    class Job:
        status = "running"
        seen: list = []

        def set_progress(self, *a, **k):
            self.seen.append(a)

    out = asyncio.run(book_front.run_job(Job()))
    assert out["total"] == 1 and out["llm_available"] is False and "ローカル" in out["llm_error"] and out["failed"] == 0
    bk = documents.get_document(ref)["meta"]["book"]
    assert bk["publisher"] == "Elsevier Inc." and bk["front"]["llm"] == "unavailable"
    assert book_front.needs_work(bk) is True                      # モデルが使えるようになったらやり直せる
    src = open(book_front.__file__, encoding="utf-8").read()
    assert "openrouter" not in src.lower() and "cloud_completer" not in src      # クラウドの道を持たない


def test_book_front_api(admin_client, monkeypatch):
    ref = _make_book({"title": "T", "authors": [], "publisher": "", "year": None, "toc": []})
    assert admin_client.get("/api/v1/knowledge/books/front").json() == {"total": 1, "todo": 1, "done": 0}
    made = []

    class FakeJob:
        id = "job-front"

    monkeypatch.setattr(jobs, "create", lambda kind, label, run, **kw: made.append(kind) or FakeJob())
    r = admin_client.post("/api/v1/knowledge/books/front", json={"refs": [ref]}, headers=CSRF_HEADERS)
    assert r.status_code == 201 and r.json() == {"job_id": "job-front"} and made == ["knowledge.book_front"]
    assert admin_client.post("/api/v1/knowledge/books/front", json={"refs": ["general:99999"]}, headers=CSRF_HEADERS).status_code == 404


# ---------------------------------------------------------------- 2. 章

def _pdf_book_body(pages: int = 6) -> str:
    return "".join(f"〔p.{n}〕\nPage {n} text of the made-up book. " + "word " * 30 + "\n\n" for n in range(1, pages + 1))


def test_chapters_from_toc_give_page_and_text_ranges():
    toc = [{"title": "Front", "page": 1, "level": 1}, {"title": "Basics", "page": 3, "level": 1},
           {"title": "Basics sub", "page": 4, "level": 2}, {"title": "Advanced", "page": 5, "level": 1}]
    ref = _make_book({"title": "T", "toc": toc}, _pdf_book_body())
    store.update_meta("general", int(ref.split(":")[1]), lambda m: {**m, "pdf": {"page_count": 6}})
    out = chapters.build(ref)
    rows = {c["title"]: c for c in out["chapters"]}
    assert out["format"] == "pdf" and list(rows) == ["Front", "Basics", "Basics sub", "Advanced"]
    assert (rows["Front"]["first"], rows["Front"]["last"]) == (1, 2)
    assert (rows["Basics"]["first"], rows["Basics"]["last"]) == (3, 4) and (rows["Basics sub"]["first"], rows["Basics sub"]["last"]) == (4, 4)
    assert (rows["Advanced"]["first"], rows["Advanced"]["last"]) == (5, 6)
    text = documents.document_text(ref)
    assert text[rows["Basics"]["start"]:rows["Basics"]["end"]].startswith("〔p.3〕") and "Page 5" not in text[rows["Basics"]["start"]:rows["Basics"]["end"]]
    assert rows["Advanced"]["end"] == len(text)


def test_chapters_empty_without_a_toc_and_for_epub_from_titles(tmp_path):
    ref = _make_book({"title": "T", "toc": []}, _pdf_book_body(2))
    assert chapters.build(ref)["chapters"] == []
    from tests.test_reader_harness import _epub

    out = asyncio.run(register.ingest_file("books", _epub(tmp_path)))
    built = chapters.build(f"general:{out['doc_id']}")
    assert built["format"] == "epub" and [c["title"] for c in built["chapters"]] == ["First Chapter", "Second Chapter"]
    text = documents.document_text(f"general:{out['doc_id']}")
    assert "Alpha beta" in text[built["chapters"][0]["start"]:built["chapters"][0]["end"]]
    assert "Delta epsilon" in text[built["chapters"][1]["start"]:built["chapters"][1]["end"]]


def test_chapter_range_goes_to_the_translation_queue_and_view(admin_client):
    toc = [{"title": "One", "page": 1, "level": 1}, {"title": "Two", "page": 3, "level": 1}]
    english = "".join(f"〔p.{n}〕\nThis is the made-up page {n} of an English book about power converters and their control. " * 3 + "\n\n" for n in range(1, 5))
    ref = _make_book({"title": "T", "toc": toc}, english)
    store.update_meta("general", int(ref.split(":")[1]), lambda m: {**m, "pdf": {"page_count": 4}})
    r = admin_client.get(f"/api/v1/knowledge/documents/{ref}/chapters")
    assert r.status_code == 200 and [c["title"] for c in r.json()["chapters"]] == ["One", "Two"]
    two = r.json()["chapters"][1]
    assert "text" not in two                                         # 本文は返さない（範囲だけ）
    view = admin_client.get(f"/api/v1/knowledge/documents/{ref}/translation", params={"start": two["start"], "end": two["end"]})
    assert view.status_code == 200 and view.json()["n"] >= 1
    assert all("page 1" not in c["src"] for c in view.json()["chunks"])
    q = admin_client.post("/api/v1/knowledge/translate-queue", json={"ref": ref, "start": two["start"], "end": two["end"]}, headers=CSRF_HEADERS)
    assert q.status_code == 201 and q.json()["start"] == two["start"] and q.json()["end"] == two["end"]
    assert admin_client.get(f"/api/v1/knowledge/documents/general:99999/chapters").status_code == 404


# ---------------------------------------------------------------- 3. Job の進みを DB へ

def _row(job_id: str):
    from app.database import SessionLocal
    from app.models import Job as JobRow

    db = SessionLocal()
    try:
        row = db.get(JobRow, job_id)
        return (row.status, json.loads(row.progress_json or "{}")) if row else None
    finally:
        db.close()


def test_running_state_and_progress_reach_the_db_while_the_job_runs(client, monkeypatch):
    monkeypatch.setattr(jobs, "PROGRESS_DB_INTERVAL", 0.2)
    seen = {}

    async def scenario():
        gate = asyncio.Event()

        async def work(job):
            job.set_progress("PDF を読んでいます（10/100 ページ）", 0, 5, stage="text", page=10, pages=100)
            for k in range(30):                      # 間隔（0.2 秒）より速く何度も出しても、書き込みは間引かれる
                job.set_progress(f"p.{k}", 0, 5, stage="text", page=k, pages=100)
                await asyncio.sleep(0.01)
            job.set_progress("表を確かめています", 2, 5, stage="tables", page=50, pages=100)
            await gate.wait()
            return {}

        job = jobs.create("test.progress", "進み", work, owner_user_id=None)
        await asyncio.sleep(0.15)
        seen["early"] = _row(job.id)                 # 実行が始まった直後: queued のままではない
        await asyncio.sleep(0.5)
        seen["late"] = _row(job.id)
        gate.set()
        for _ in range(50):
            await asyncio.sleep(0.05)
            if job.status == "succeeded":
                break
        await job.task
        seen["done"] = _row(job.id)

    asyncio.run(scenario())
    assert seen["early"][0] == "running"
    assert seen["late"][0] == "running" and seen["late"][1]["stage"] == "tables" and seen["late"][1]["pages"] == 100
    assert seen["done"][0] == "succeeded"


def test_progress_db_writes_are_throttled(client, monkeypatch):
    writes = []
    real = jobs._db_write
    monkeypatch.setattr(jobs, "_db_write", lambda job, finished=False: (writes.append(1), real(job, finished))[1])
    monkeypatch.setattr(jobs, "PROGRESS_DB_INTERVAL", 60.0)

    async def scenario():
        async def work(job):
            for k in range(200):
                job.set_progress(f"p.{k}", k, 200, stage="text", page=k, pages=200)
            await asyncio.sleep(0.1)

        job = jobs.create("test.throttle", "間引き", work, owner_user_id=None)
        for _ in range(50):
            await asyncio.sleep(0.05)
            if job.status == "succeeded":
                break
        await job.task

    asyncio.run(scenario())
    assert len(writes) <= 4          # 作成・実行開始・（最初の進み）・完了。200 回の進みは 1 回に間引かれる


# ---------------------------------------------------------------- 3b. 取り込みの段とページ

def test_ingest_reports_stage_and_pages(tmp_path, monkeypatch, run_knowledge_job):
    monkeypatch.setenv("CONTROL_DECK_PDF_VLM_TABLES", "0")
    pytest.importorskip("pdfplumber")
    pytest.importorskip("pypdfium2")
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext が無い")
    from tests.test_docextract import _pdf, _text

    path = tmp_path / "fake-book.pdf"
    pages = []
    for n in range(1, 4):
        ops = _text(60, 780, 14, f"Chapter {n} Made up", "F2")
        for line in range(6):
            ops += _text(60, 740 - line * 14, 10, f"Page {n} line {line} text of a made-up book number {n * 10 + line}.")
        pages.append(ops)
    pages[1] += _text(60, 300, 10, "Copyright (c) 2011, Example Press Ltd.")
    path.write_bytes(_pdf(pages))
    store.create_collection("books", kind="book")

    from app.jobs import service as jobs
    calls = []
    original_progress = jobs.Job.set_progress

    def record(job, status, completed=None, total=None, **detail):
        if job.kind == "knowledge.pdf":
            calls.append((status, completed, total, detail))
        original_progress(job, status, completed, total, **detail)

    monkeypatch.setattr(jobs.Job, "set_progress", record)
    out = run_knowledge_job("knowledge.pdf", lambda job: register.ingest_file("books", path, job=job))
    stages = [d.get("stage") for *_, d in calls if d.get("stage")]
    assert stages[0] == "text" and "layout" in stages and "index" in stages
    assert set(stages) <= set(ingest.PROGRESS_STAGES)
    paged = [d for *_, d in calls if d.get("pages")]
    assert paged and all(d["pages"] == 3 and 0 <= d["page"] <= 3 for d in paged)
    assert any(d["stage"] == "text" and d["page"] == 3 for d in paged)
    assert calls[-1][0] == "完了"
    bk = documents.get_document(f"general:{out['doc_id']}")["meta"]["book"]
    assert bk["year"] == 2011 and bk["publisher"] == "Example Press Ltd."          # 取り込みの規則で前付けから取れる


# ---------------------------------------------------------------- 4. 大きな本でも詳細・一覧が軽い

"""目的（利用者 2026-12-04「プレビュー表示が重い」。本番の 1,409 ページの本: 詳細 814KB・図 2,742 件 819KB・表 216 件・ページごとに layout を読み直し 0.28 秒）:
- GET /documents/{ref} は本文の冒頭だけ（既定 20,000 字）＋全体の長さ text_chars。続きは GET /documents/{ref}/text の範囲で取れる。
- 図・表・グラフの一覧は offset・limit のページ送りとページ範囲（章）で取れ、total が全件を返す。limit なしは従来どおり全部。
- docview.load_layout(shared=True) は展開済みのレイアウトを小さな LRU で持ち、ページ送りで読み直さない。blob が変われば別の鍵。
評価: 架空の 1,000 ページ・図 2,000 件・表 200 件の layout を試験の中で作る（利用者の本は使わない）。"""


class _FakeResult:
    def __init__(self, layout, figures):
        self.layout, self.figures, self.stats = layout, figures, {}


def _big_book(pages=1000, figures=2000, tables=200) -> str:
    body = "".join(f"〔p.{n}〕\n" + f"Made-up page {n} text. " * 3 + "\n\n" for n in range(1, pages + 1))
    ref = _make_book({"title": "Big", "toc": [{"title": f"Chapter {k}", "page": 1 + (k - 1) * 100, "level": 1} for k in range(1, 11)]}, body * 20)
    shard, doc_id = "general", int(ref.split(":")[1])
    layout = {"engine": "light", "version": 1, "page_count": pages, "pages": []}
    figs: dict[str, bytes] = {}
    for n in range(1, pages + 1):
        blocks = [{"t": "text", "id": f"tx{n}", "bbox": [10, 10, 200, 30], "text": f"page {n}", "size": 10}]
        for k in range(figures // pages):
            fid = f"f{n}-{k}"
            blocks.append({"t": "figure", "id": fid, "kind": "drawing", "caption": f"Figure {n}", "axis_text": "", "bbox": [10, 40, 100, 100]})
            figs[fid] = f"fig-{fid}".encode()
        if n <= tables:
            blocks.append({"t": "table", "id": f"t{n}", "bbox": [10, 120, 200, 200], "rows": [["a", "b"], ["1", "2"]]})
        layout["pages"].append({"n": n, "w": 595, "h": 842, "method": "text", "blocks": blocks})
    from app.knowledge import docview

    docview.save_layout(shard, doc_id, _FakeResult(layout, figs))
    return ref


def test_detail_response_is_small_and_text_comes_by_range(admin_client):
    ref = _big_book()
    full = len(documents.document_text(ref))
    r = admin_client.get(f"/api/v1/knowledge/documents/{ref}")
    assert r.status_code == 200 and len(r.content) < 120_000                       # 本文が数 MB でも詳細は小さい
    d = r.json()
    assert len(d["text"]) == 20_000 and d["text_chars"] == full and d["text_truncated"] is True
    assert len(admin_client.get(f"/api/v1/knowledge/documents/{ref}", params={"text_limit": 50}).json()["text"]) == 50
    t = admin_client.get(f"/api/v1/knowledge/documents/{ref}/text", params={"start": 20_000}).json()
    assert t["start"] == 20_000 and len(t["text"]) == 60_000 and t["next"] == 80_000 and t["chars"] == full
    last = admin_client.get(f"/api/v1/knowledge/documents/{ref}/text", params={"start": full - 10}).json()
    assert len(last["text"]) == 10 and last["next"] is None
    capped = admin_client.get(f"/api/v1/knowledge/documents/{ref}/text", params={"start": 0, "end": 100}).json()
    assert len(capped["text"]) == 100 and capped["next"] is None


def test_figure_table_lists_page_by_offset_and_by_chapter_pages(admin_client):
    ref = _big_book()
    base = f"/api/v1/knowledge/documents/{ref}"
    first = admin_client.get(f"{base}/figures", params={"limit": 60}).json()
    assert len(first["figures"]) == 60 and first["total"] == 2000 and len(admin_client.get(f"{base}/figures", params={"limit": 60}).content) < 40_000
    second = admin_client.get(f"{base}/figures", params={"limit": 60, "offset": 60}).json()
    assert second["figures"][0]["id"] not in {f["id"] for f in first["figures"]} and second["offset"] == 60
    chapter = admin_client.get(f"{base}/figures", params={"page_from": 101, "page_to": 200}).json()
    assert chapter["total"] == 200 and {f["page"] for f in chapter["figures"]} <= set(range(101, 201))
    assert admin_client.get(f"{base}/tables", params={"limit": 20}).json()["total"] == 200
    assert len(admin_client.get(f"{base}/tables", params={"limit": 20}).json()["tables"]) == 20
    assert len(admin_client.get(f"{base}/tables").json()["tables"]) == 200         # limit なしは従来どおり全部
    assert admin_client.get(f"{base}/tables", params={"page_from": 201}).json()["total"] == 0
    assert admin_client.get(f"{base}/graphs", params={"limit": 10}).json() == {"graphs": [], "total": 0, "offset": 0}


def test_layout_cache_avoids_rereading_and_follows_the_blob(monkeypatch):
    from app.knowledge import docview

    ref = _big_book(pages=40, figures=80, tables=5)
    docview._LAYOUT_CACHE.clear()
    reads = []
    real = docview.expand
    monkeypatch.setattr(docview, "expand", lambda layout: (reads.append(1), real(layout))[1])
    for n in (1, 2, 3, 1):
        assert "page" in docview.page_html(ref, n)
    assert len(reads) == 1                                                          # ページ送りで読み直さない
    assert docview.page_html(ref, 2) == docview.page_html(ref, 2)                   # 共有の写しを書き換えない
    mine = docview.load_layout(ref)[0]                                              # 既定（書き換える側）は毎回自分の写し
    assert mine is not docview.load_layout(ref)[0] and len(reads) == 3
    layout, _ = docview.load_layout(ref, shared=True)
    layout["pages"][0]["blocks"] = layout["pages"][0]["blocks"][:1]
    docview.write_layout(ref, layout)                                               # blob が変われば別の鍵＝古い写しは返らない
    assert len(docview.load_layout(ref, shared=True)[0]["pages"][0]["blocks"]) == 1
    docview._LAYOUT_CACHE.clear()
    for k in range(10):
        docview._LAYOUT_CACHE[f"k{k}"] = {}
    docview.load_layout(ref, shared=True)                                           # 新しく読んで入れるときに上限まで縮める
    assert len(docview._LAYOUT_CACHE) <= docview._LAYOUT_CACHE_MAX


# ---------------------------------------------------------------- 5. 画面からの読み直し（段を選ぶ・1 冊だけ・VLM は選んだときだけ）

"""目的（利用者 2026-12-04: #929 で text 3・layout 2・chunks 2 に上がったが、画面の読み直しは表・グラフしか読み直せなかった）:
- 取り込みは chunks 段も記録する（記録が無いと、どの文書も永久に古い扱いになる）。新しく取り込んだ本は全段が最新。
- GET /reader/refresh は段ごとの古い文書の数（by_stage）を返し、refs で 1 冊に絞れる（その冊の古い段の一覧つき）。VLM の段（表・グラフ）は件数と目安の時間つき。
- 読み直しの Job は、表・グラフを選んでいないとき VLM を使わない（速い＝機械だけ）。選んだときだけ指定の品質。進みは「（n/N）」の頭つきで段・ページごと Job へ出る。
評価: 試験の中で作る架空の PDF 1 冊（再取り込みの本体は差し替え。実際の VLM は呼ばない）。"""


def _fake_pdf_book(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_PDF_VLM_TABLES", "0")      # 表の画像化（pdfium を複数スレッドで呼ぶ）を試験で走らせない
    pytest.importorskip("pdfplumber")
    pytest.importorskip("pypdfium2")
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext が無い")
    from tests.test_docextract import _pdf, _text

    path = tmp_path / "fake.pdf"
    path.write_bytes(_pdf([_text(60, 780, 14, f"Chapter {n} Made up", "F2") + _text(60, 740, 10, f"Page {n} text.") for n in (1, 2)]))
    store.create_collection("books", kind="book")
    out = asyncio.run(register.ingest_file("books", path))
    return f"general:{out['doc_id']}"


def test_fresh_ingest_has_no_stale_stage_and_counts_follow_old_versions(tmp_path, monkeypatch):
    from app.knowledge.reader import refresh

    ref = _fake_pdf_book(tmp_path, monkeypatch)
    meta = documents.get_document(ref)["meta"]
    machine = ("text", "layout", "chunks")                                         # VLM を使わない段。表は VLM が使えなかった文書を古い扱いにする（別の決まり）
    assert refresh.stale_for(meta, machine, True) == []                            # chunks も記録している
    plan = refresh.plan(refs=[ref])
    assert {k: plan["by_stage"][k]["stale"] for k in machine} == {s: 0 for s in machine}

    def old(m):
        m["reader"]["stages"]["text"]["ver"] = 1
        m["reader"]["stages"]["layout"]["ver"] = 1
        m["reader"]["stages"].pop("chunks")
        return m

    store.update_meta("general", int(ref.split(":")[1]), old)
    by = refresh.plan(refs=[ref])["by_stage"]
    assert [s for s in ("text", "layout", "chunks") if by[s]["stale"]] == ["text", "layout", "chunks"]
    assert by["text"]["docs"] == [ref] and by["tables"]["vlm"] is True and by["text"]["vlm"] is False and "eta_seconds" in by["tables"]
    assert refresh.plan()["by_stage"]["text"]["stale"] == 1 and "docs" not in refresh.plan()["by_stage"]["text"]
    assert refresh.plan(refs=["general:424242"])["by_stage"]["text"]["stale"] == 0   # 指定した冊だけを数える


def test_refresh_job_uses_no_vlm_unless_a_vlm_stage_is_chosen(tmp_path, monkeypatch):
    from app.knowledge import rebuild
    from app.knowledge.reader import refresh

    ref = _fake_pdf_book(tmp_path, monkeypatch)
    seen = []

    async def fake_reingest(r, describe, force=False, quality=None, job=None):
        seen.append(quality)
        job.set_progress("PDF を読んでいます（1/2 ページ）", 0, 5, stage="text", page=1, pages=2)
        return r

    monkeypatch.setattr(rebuild, "_reingest", fake_reingest)

    class Job:
        status = "running"

        def __init__(self):
            self.calls = []

        def set_progress(self, status, completed=None, total=None, **detail):
            self.calls.append((status, detail))

    j1 = Job()
    asyncio.run(refresh.run_job(j1, [ref], True, ("text", "layout", "chunks"), True, None))
    j2 = Job()
    asyncio.run(refresh.run_job(j2, [ref], True, ("text", "tables"), True, "standard"))
    assert seen == ["fast", "standard"]                                            # 表・グラフを選んだときだけ VLM を使いうる品質
    assert ("（1/1）PDF を読んでいます（1/2 ページ）", {"stage": "text", "page": 1, "pages": 2}) in j1.calls


def test_refresh_api_plan_by_stage_and_refs(admin_client, tmp_path, monkeypatch):
    ref = _fake_pdf_book(tmp_path, monkeypatch)
    r = admin_client.get("/api/v1/knowledge/reader/refresh", params={"refs": ref, "stages": "text,layout,chunks,tables,graphs"})
    assert r.status_code == 200 and set(r.json()["by_stage"]) == {"text", "layout", "chunks", "tables", "graphs"}
    assert all(r.json()["by_stage"][k]["stale"] == 0 for k in ("text", "layout", "chunks"))


def test_progress_never_writes_a_db_row_for_a_job_nobody_created(client, monkeypatch):
    """目的: jobs.create を通らない Job（試験や呼び出し側が直接作った物）の set_progress が DB に行を作らない。
    根拠: #930 の全体実行で test_opencode_recovery が揺れた（provider.run の set_progress が opencode.run の行を DB に残し、
    次の試験の /jobs 一覧に紛れた）。_db_write は行が無いと作るため、管理外の Job は書かない。"""
    monkeypatch.setattr(jobs, "PROGRESS_DB_INTERVAL", 0.0)

    async def scenario():
        stray = jobs.Job(id="stray-job-1", kind="opencode.run", title="管理外")
        stray.set_progress("進み", 1, 2)
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert _row("stray-job-1") is None


# ---------------------------------------------------------------- 5. 開くときの読み直しを重ねない

"""目的（利用者 2026-12-26「読み取り機能の無理無駄を」）:
- 本を開いた直後に並ぶ要求（構造・図の件数・表の件数）で、同じレイアウトの JSON を 1 回だけ解釈する。
- グラフの一覧は返す分の表（Markdown）だけを作る（1 ページ分の要求で本 1 冊分を作らない）。
- 詳細は注釈の版の確かめのために文書を読み直さない。版の食い違いの印（stale）は変わらない。
- 図表の一覧が使う軽い読み（documents.document_assets）も、ごみ箱・無い文書は断る。
評価: 架空の本。対象: file:backend/app/knowledge/docview.py, file:backend/app/knowledge/documents.py, file:backend/app/knowledge/analysis.py, api:GET /api/v1/knowledge/documents/{ref}/graphs
根拠: 2026-12-26 の計測（詳細 1 回で文書を 3〜4 回読み、並んだ要求が同じ JSON を重ねて解釈していた）。"""


def test_parallel_first_open_parses_the_layout_once(monkeypatch):
    import threading
    import time

    from app.knowledge import docview

    ref = _big_book(pages=3, figures=3, tables=1)
    docview._LAYOUT_CACHE.clear()
    real, calls = docview._read_layout, []

    def slow(sha):
        calls.append(sha)
        time.sleep(0.1)
        return real(sha)

    monkeypatch.setattr(docview, "_read_layout", slow)
    threads = [threading.Thread(target=fn, args=(ref,)) for fn in (docview.summary, docview.figures, docview.tables)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_graph_list_builds_only_the_requested_window(monkeypatch):
    from app.knowledge import docview
    from app.knowledge.reader import graph as reader_graph

    ref = _make_book({"title": "G", "toc": []}, "〔p.1〕\ntext\n")
    curve = {"name": "c", "points": [[0, 0], [1, 2]], "status": "gm"}
    pages = [{"n": n, "w": 595, "h": 842, "method": "text", "blocks": [
        {"t": "graph", "id": f"g{n}", "bbox": [0, 0, 1, 1], "vlm_graph": {"title": f"G{n}", "x_axis": {}, "y_axis": {}, "curves": [curve]}},
        {"t": "graph", "id": f"plain{n}", "bbox": [0, 0, 1, 1]}]} for n in range(1, 6)]     # 中身の無い枠は数えない
    docview.save_layout("general", int(ref.split(":")[1]), _FakeResult({"engine": "light", "version": 1, "page_count": 5, "pages": pages}, {}))
    built = []
    real = reader_graph.markdown
    monkeypatch.setattr(reader_graph, "markdown", lambda c, x, y: built.append(1) or real(c, x, y))
    items, total = docview.graphs_window(ref, page_from=3, page_to=3, limit=100)
    assert total == 1 and [g["id"] for g in items] == ["g3"] and len(built) == 1
    assert items[0]["curves"][0]["unconfirmed_points"] == 1
    assert [g["id"] for g in docview.graphs(ref)] == [f"g{n}" for n in range(1, 6)]


def test_detail_reads_the_document_once_and_keeps_stale_marks(admin_client, monkeypatch):
    from app.knowledge import analysis

    ref = _make_book({"title": "N", "toc": []}, "〔p.1〕\nbody text\n")
    current = analysis.revision(ref)
    for rev in (current, "old", ""):
        analysis._save(ref, "summary", "note", rev)
    real, calls = documents.get_document, []
    monkeypatch.setattr(documents, "get_document", lambda r, **k: calls.append(r) or real(r, **k))
    d = admin_client.get(f"/api/v1/knowledge/documents/{ref}").json()
    assert [a["stale"] for a in d["annotations"]] == [False, True, False]
    assert len(calls) == 1


def test_light_asset_read_refuses_missing_and_trashed_documents():
    ref = _make_book({"title": "A", "toc": []}, "〔p.1〕\ntext\n")
    assert documents.document_assets(ref) == []
    with pytest.raises(store.KnowledgeError):
        documents.document_assets("general:999999")
    store.create_collection("bin", kind="trash")
    conn = store.connect("general")
    conn.execute("UPDATE documents SET collection_id=(SELECT id FROM collections WHERE name='bin') WHERE id=?", (int(ref.split(":")[1]),))
    conn.commit()
    conn.close()
    with pytest.raises(store.KnowledgeError):
        documents.document_assets(ref)
