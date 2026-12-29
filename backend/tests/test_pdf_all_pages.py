"""PDF は何ページでも全部読む（塊ごと・再開可）と、読めない表の画像→VLM での読み直し（knowledge/pdf_ingest.py・pdf_tables.py）。

目的（利用者 2026-12-02「MIL-STD-810H は 1,107 ページあり、上限の 400 ページを超えるので取り込めません」→「何がきても全ページ読めるように。
表が読めなければ全体を画像とし、VLM にて値を取得することで表にできないか」）:
- ページ数で拒まない。塊（既定 50 ページ）ごとに順に処理し、塊ごとに進みを出し、止まっても済んだ塊から再開できる。
- 表の抽出が崩れた（1 セルに複数行・列数がばらつく・大半が空・数値の列が崩れる・見出しだけあって表が無い）ものを規則で見分ける。
- 読めない表は画像にして VLM で読み、元の抽出を残したまま別に保存する。VLM の各セルがページの文字に出なければ未確認の印を付けて数える。
- AI 利用が allowed でない文書（守る資料・local_only・購入した規格）は、ローカルの VLM にも画像を渡さない。
根拠: 評価 ~/ControlDeck-評価/2026-12-02-FAA・MILの公開規格の取り込み.md（704F p.20 は 1 セルに行がまとまる・AC 20-136C p.13 は罫線なしで細く流れる）。
"""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

pytest.importorskip("pdfplumber")
pytest.importorskip("pypdfium2")
pytest.importorskip("PIL")

from app.config import data_dir  # noqa: E402
from app.knowledge import ingest, intake, pdf_ingest, pdf_tables, store  # noqa: E402
from tests.test_docextract import _pdf, _text  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext が無い")


def _plain(n: int) -> str:
    ops = _text(60, 780, 14, f"Section {n}", "F2")
    for line in range(8):
        ops += _text(60, 740 - line * 14, 10, f"Page {n} line {line} requirement text number {n * 10 + line}.")
    return ops


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


@pytest.fixture
def no_embed(monkeypatch):
    async def fake(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", fake)


def test_1200_pages_are_read_in_chunks_without_a_page_limit(tmp_path):
    path = tmp_path / "big.pdf"
    path.write_bytes(_pdf([_plain(n) for n in range(1, 1201)]))
    seen: list[int] = []
    got = asyncio.run(pdf_ingest.extract(path, images=False, on_chunk=lambda done, total: seen.append(done)))
    assert got.page_count == 1200 and len(got.pages) == 1200 and got.chunks == 24
    assert seen == list(range(50, 1201, 50))                      # 塊ごとに進みが出る
    assert "requirement text number 12000" in got.pages[-1].text.replace("\n", " ") or "Page 1200" in got.pages[-1].text
    assert pdf_ingest.chunk_ranges(1107)[-1] == (1101, 1107) and len(pdf_ingest.chunk_ranges(1107)) == 23


def test_a_stopped_run_resumes_from_the_finished_chunks(tmp_path, monkeypatch):
    path = tmp_path / "doc.pdf"
    path.write_bytes(_pdf([_plain(n) for n in range(1, 13)]))
    monkeypatch.setattr(pdf_ingest, "CHUNK_PAGES", 4)
    ckpt = tmp_path / "ckpt"
    real, calls = pdf_ingest._extract_chunk, []

    async def flaky(p, first, last, **kw):
        calls.append(first)
        if first == 9 and calls.count(9) == 1:
            raise RuntimeError("電源断")
        return await real(p, first, last, **kw)

    monkeypatch.setattr(pdf_ingest, "_extract_chunk", flaky)
    with pytest.raises(RuntimeError):
        asyncio.run(pdf_ingest.extract(path, images=False, checkpoint_dir=ckpt))
    assert calls == [1, 5, 9]
    got = asyncio.run(pdf_ingest.extract(path, images=False, checkpoint_dir=ckpt))
    assert calls == [1, 5, 9, 9] and [p.number for p in got.pages] == list(range(1, 13))   # 済んだ 2 塊は読み直さない


def test_page_count_over_the_warning_value_only_warns(tmp_path, monkeypatch):
    path = tmp_path / "doc.pdf"
    path.write_bytes(_pdf([_plain(n) for n in range(1, 6)]))
    monkeypatch.setattr(pdf_ingest, "WARN_PAGES", 3)
    got = asyncio.run(pdf_ingest.extract(path, images=False))
    assert got.page_count == 5 and got.notices and "5 ページ" in got.notices[0]


def test_quality_rules_name_why_a_table_is_unreadable():
    good = [["Level", "Voltage", "Time"], ["L1", "3.3 V", "10 s"], ["L2", "5.0 V", "20 s"]]
    assert pdf_tables.quality_issues(good) == []
    fused = [["Parameter", "Limit"], ["Steady state voltage 28.0 27.0 29.0 30.5 26.0 25.0", "1 2 3 4"], ["x", "y"]]
    assert "merged_cells" in pdf_tables.quality_issues(fused)                  # 704F p.20 型
    assert "merged_cells" in pdf_tables.quality_issues(good, cell_lines=7)     # 行数 3 に対して 8 行のセル
    assert "merged_cells" not in pdf_tables.quality_issues(good, cell_lines=5)  # 4〜6 行のセルは読めている表にもある（評価 12/02）
    ragged = [["a", "b", "c", "d"], ["a", "", "", ""], ["a", "b", "c", "d"], ["a", "", "", ""], ["a", "", "", ""]]
    assert "ragged" in pdf_tables.quality_issues(ragged)
    sparse = [["a", "", "", "", ""]] + [["", "", "", "", ""], ["", "x", "", "", ""]] * 2
    assert "sparse" in pdf_tables.quality_issues(sparse)
    split = [["id", "v"], ["1", "10"], ["2", "20"], ["3", "30"], ["4", "12.5 V typ"], ["5", "13.5 V max"]]
    assert "numeric_split" in pdf_tables.quality_issues(split)
    assert pdf_tables.caption_without_table("Table 3. Limits\nvalue", [{"t": "text"}])   # AC 20-136C p.13 型
    assert not pdf_tables.caption_without_table("Table 3. Limits", [{"t": "table"}])
    assert not pdf_tables.caption_without_table("no caption here", [])


def test_vlm_cells_not_in_the_page_text_are_marked_unconfirmed():
    page = "Table 1 Voltage levels\nLevel Voltage Time\nL1 3.3 V 10 s\nL2 5.0 V 20 s"
    rows = [["Level", "Voltage", "Time"], ["L1", "3.3 V", "10 s"], ["L2", "5.0 V", "99 s"], ["L3", "12.0 V", "20 s"]]
    assert pdf_tables.verify_cells(rows, page) == [[2, 2], [3, 0], [3, 1]]      # 99 s・L3・12.0 V は作り話の疑い
    out = pdf_tables.passage({"rows": rows, "unconfirmed": [[2, 2]], "title": "Table 1"}, 20)
    assert "99 s（未確認）" in out and "3.3 V（未確認）" not in out


def test_vlm_json_is_parsed_even_with_a_fence_and_a_preface():
    answer = '表です。\n```json\n{"title": "T", "header_rows": 1, "rows": [["a", "b"], ["1", "2"]]}\n```'
    assert pdf_tables.parse_tables(answer)[0]["rows"] == [["a", "b"], ["1", "2"]]
    assert pdf_tables.parse_tables('{"rows": []}') == [] and pdf_tables.parse_tables("読めません") == []
    assert len(pdf_tables.parse_tables('{"tables": [{"rows": [["a","b"],["1","2"]]}, {"rows": [["c","d"],["3","4"]]}]}')) == 2


def _fused_page() -> str:
    """罫線の表で、2 行目のセルに複数の値がまとまる（704F 型）。"""
    ops = _text(60, 780, 14, "Table 5. Limits", "F2")
    x0, y0, cw, rh = 60, 600, 150, 24
    for r in range(4):
        ops += f"{x0} {y0 + r * rh} m {x0 + 2 * cw} {y0 + r * rh} l S\n"
    for c in range(3):
        ops += f"{x0 + c * cw} {y0} m {x0 + c * cw} {y0 + 3 * rh} l S\n"
    cells = [["Parameter", "Limit"], ["V 28.0 27.0 29.0 30.5 26.0", "1 2 3 4 5"], ["Ripple", "2.0 V"]]
    for r, row in enumerate(cells):
        for c, cell in enumerate(row):
            ops += _text(x0 + c * cw + 6, y0 + (2 - r) * rh + 8, 9, cell)
    return ops


def test_unreadable_table_is_read_by_vlm_and_the_original_is_kept(tmp_path, monkeypatch, no_embed):
    path = tmp_path / "t.pdf"
    path.write_bytes(_pdf([_fused_page()]))
    asked = []

    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        asked.append(png[:4])
        rows = [["Parameter", "Limit"], ["V 28.0", "1"], ["V 27.0", "2"], ["Ripple", "2.0 V"], ["Spike", "77.7 V"]]
        return json.dumps({"title": "Table 5", "header_rows": 1, "rows": rows}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)
    store.create_collection("docs")
    result = asyncio.run(ingest.ingest_pdf("docs", path, title="Spec", describe_figures=False))
    stat = result["pdf"]["layout"]["vlm_tables"]
    assert asked == [b"\x89PNG"] and stat["tables"] == 1 and stat["model"] == "vlm-test"
    assert stat["unconfirmed"] == 2 and stat["cells"] == 10                     # Spike・77.7 V が未確認
    ref = f"general:{result['doc_id']}"
    from app.knowledge import docview

    block = docview.tables(ref)[0]
    assert block["rows"][1][0].startswith("V 28.0 27.0")                        # 元の抽出も残る
    layout, _ = docview.load_layout(ref)
    vlm_block = next(b for b in layout["pages"][0]["blocks"] if b["t"] == "table")["vlm"]
    assert vlm_block["model"] == "vlm-test" and vlm_block["page"] == 1 and vlm_block["unconfirmed"] == [[4, 0], [4, 1]]
    hits = store.search(["docs"], "Ripple 2.0 V", mode="fulltext")
    assert any(h["locator"].get("source") == "vlm" for h in hits)


@pytest.mark.parametrize("ai_use", ["prohibited"])
def test_documents_that_are_not_ai_allowed_never_reach_the_vlm(tmp_path, monkeypatch, no_embed, ai_use):
    path = tmp_path / "t.pdf"
    path.write_bytes(_pdf([_fused_page()]))

    async def boom(*a, **k):
        raise AssertionError("画像を VLM へ渡した")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", boom)
    store.create_collection("docs")
    result = asyncio.run(ingest.ingest_pdf("docs", path, title="Spec", describe_figures=False, ai_use=ai_use))
    assert result["pdf"]["layout"]["vlm_tables"]["vlm"] is False and result["pdf"]["layout"]["vlm_tables"]["asked"] == 0     # VLM へは渡さない（文字の座標の方法だけ）


def test_vlm_permission_follows_the_intake_policy():
    store.create_collection("docs")
    assert pdf_tables.vlm_permitted(intake.admit("docs"))
    # local_only（買った本・ライセンス不明の論文・機密の特許）は 2026-12-04 から手元の VLM にだけ渡す（行き先の保証は vlm_ask）。prohibited は渡さない
    assert pdf_tables.vlm_permitted(intake.admit("docs", ai_use="local_only"))
    assert not pdf_tables.vlm_permitted(intake.admit("docs", ai_use="prohibited"))
    # 購入した規格・守る資料は、保存が許されても allowed でも渡さない（方針の protected）
    base = intake.admit("docs")
    from dataclasses import replace

    assert not pdf_tables.vlm_permitted(replace(base, policy={**base.policy, "protected": True}))
    assert not pdf_tables.vlm_permitted(replace(base, store_fulltext=False))
    local = intake.admit("docs", ai_use="local_only")
    assert not pdf_tables.vlm_permitted(replace(local, store_fulltext=False))        # 本文を保存できない文書は local_only でも渡さない
    assert not pdf_tables.vlm_permitted(replace(base, shard="standards", policy={**base.policy, "protected": True}))


def test_chunked_layout_keeps_ids_unique_and_every_page(tmp_path, monkeypatch, no_embed):
    path = tmp_path / "multi.pdf"
    pages = [_plain(n) if n % 3 else _fused_page() for n in range(1, 9)]
    path.write_bytes(_pdf(pages))
    monkeypatch.setattr(pdf_ingest, "CHUNK_PAGES", 3)

    async def nothing(*a, **k):
        return None, ""

    monkeypatch.setattr(pdf_ingest, "vlm_ask", nothing)
    store.create_collection("docs")
    result = asyncio.run(ingest.ingest_pdf("docs", path, title="Spec", describe_figures=False))
    assert result["pdf"]["page_count"] == 8 and result["pdf"]["chunks"] == 3
    from app.knowledge import docview

    ref = f"general:{result['doc_id']}"
    ids = [t["id"] for t in docview.tables(ref)]
    assert len(ids) == len(set(ids)) == 2 and [t["page"] for t in docview.tables(ref)] == [3, 6]
    assert docview.summary(ref)["page_count"] == 8
    assert not (data_dir() / "tmp" / "pdf-ingest").exists() or not list((data_dir() / "tmp" / "pdf-ingest").iterdir())


# ---- 2026-12-02 規則の直し（実物の公開規格 11 文書・30 表の評価: ~/ControlDeck-評価/2026-12-02-実物の規格の表をVLMで読む評価.md） ----

def test_figures_and_graphs_are_not_read_as_tables():
    box = [["", "Element 2:", "", "", "", "Element 6: Verify"], ["", "Identify and", "", "", "", ""], ["", "Document Hazards", "", "", "", ""]]
    assert pdf_tables.figure_like(box)                                          # 882E の流れ図の箱
    axis = [["80 70 60 )V µB d( 50 le veL 40 30 20 10", "", "x"], ["a", "b", "c"]]
    assert pdf_tables.figure_like(axis)                                         # 461G のグラフの軸の文字
    labels = [["", "Preferred", "Optional"], ["UII 1", "", ""], ["UII 2", "", ""], ["Non-UID", "Serialized item", ""]]
    assert "empty_column" in pdf_tables.quality_issues(labels) and not pdf_tables.figure_like(labels)    # 130N p.62 型（ラベル見本の画像）
    real = [["Level", "Voltage", "Time"], ["L1", "3.3 V", "10 s"], ["L2", "5.0 V", "20 s"]]
    assert not pdf_tables.figure_like(real)


def test_caption_needs_a_title_at_line_start_and_not_a_prose_mention():
    assert pdf_tables.caption_without_table("Table 5. Dwell times\nfoo", [])
    assert pdf_tables.caption_without_table("TABLE III - Limits of x\nfoo", [])
    assert pdf_tables.caption_without_table("表 2 試験の条件\n", [])
    assert not pdf_tables.caption_without_table("As Table 5 shows, the limit is 3 V.", [])
    assert not pdf_tables.caption_without_table("Table 5 shows the dwell times in seconds.", [])   # 本文中の言及（882E・130N で誤判定）


def test_verify_cells_treats_superscripts_and_micro_sign_as_plain_characters():
    page = "Event Probability 2.5 x 10-7 per flight\nLimit 77 dBµA"
    rows = [["a", "b"], ["2.5 x 10⁻⁷ per flight", "77 dBμA"], ["Limit", "1 x 10⁶"]]
    assert pdf_tables.verify_cells(rows, page) == [[2, 1]]                      # 10⁶ だけがページに無い（10-7 の上付きは一致）


def test_vlm_table_same_as_the_original_keeps_the_original():
    orig = [["Level", "Voltage"], ["L1", "3.3 V"], ["L2", "5.0 V"]]
    assert pdf_tables.same_as_original(orig, [["Level", "Voltage"], ["L1", "3.3 V"], ["L2", "5.0 V"]])
    assert not pdf_tables.same_as_original(orig, [["Level", "Voltage"], ["L1", "3.3 V"], ["L2", "5.0 V"], ["L3", "12.0 V"], ["L4", "9.0 V"]])
    fused = [["Steady state characteristics", "Limits"], ["Steady state voltage Voltage unbalance", "108.0 to 118.0 Volts 3.0 Volts"]]
    split = [["Steady state characteristics", "Limits"], ["Steady state voltage", "108.0 to 118.0 Volts"], ["Voltage unbalance", "3.0 Volts"]]
    assert not pdf_tables.same_as_original(fused, split)                          # 語は全部元にあるが 1 セルに行がまとまっている（704F p.20 型）
    sup = [["Rate"], ["1 x 10-7"]]
    assert not pdf_tables.same_as_original(sup, [["Rate"], ["1 x 10⁻⁷"]])        # 元が落とした上付きを VLM が持つ（25.1309 p.65 型）


def test_header_row_missing_and_ragged_rows_are_warned():
    orig = [["MCS No.", "Combined Probability", "Basic Event"], ["1", "1.0", "A001"]]
    assert "header_missing" in pdf_tables.table_warnings(orig, [["1", "1.0", "A001"], ["2", "2.0", "A002"]])
    assert "header_missing" not in pdf_tables.table_warnings(orig, [["MCS No.", "Combined Probability", "Basic Event"], ["1", "1.0", "A001"]])
    assert "ragged_rows" in pdf_tables.table_warnings(None, [["a", "b", "c"], ["1", "2"]])
    assert pdf_tables.table_warnings(None, [["a", "b"], ["1", "2"]]) == []
    assert "列数" in pdf_tables.TABLE_PROMPT and "見出しの行も" in pdf_tables.TABLE_PROMPT


def test_a_scan_only_page_is_sent_whole_and_nothing_is_added_when_it_has_no_table(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    path.write_bytes(_pdf([_plain(1), _plain(2)]))
    sizes = []

    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        sizes.append(len(png))
        if len(sizes) == 1:
            return json.dumps({"title": "Table 1", "rows": [["Item", "Value"], ["Speed", "12 kn"]]}), "vlm-test"
        return json.dumps({"rows": []}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)
    pages = [{"n": n, "w": 612.0, "h": 792.0, "method": "ocr", "blocks": []} for n in (1, 2)]
    stat = asyncio.run(pdf_tables.refine_pages(path, pages, {1: "Speed 12 kn", 2: "ocr noise"}, budget=10))
    assert stat["asked"] == 2 and stat["tables"] == 1 and stat["scan_pages"] == 1 and stat["rules"] == pdf_tables.RULES_VERSION
    assert pages[0]["blocks"][0]["vlm_only"] and pages[0]["blocks"][0]["vlm"]["rows"][1] == ["Speed", "12 kn"]
    assert pages[1]["blocks"] == []                                             # 表が無ければ何もしない
    # 文字のページ（method=text）で表も見出しも無ければ読まない
    quiet = [{"n": 1, "w": 612.0, "h": 792.0, "method": "text", "blocks": []}]
    assert asyncio.run(pdf_tables.refine_pages(path, quiet, {1: "plain"}, budget=10))["asked"] == 0
    # 予算は問い合わせの数で数える（答えが空でも使う）
    again = [{"n": n, "w": 612.0, "h": 792.0, "method": "ocr", "blocks": []} for n in (1, 2)]
    sizes.clear()
    stat = asyncio.run(pdf_tables.refine_pages(path, again, {1: "a", 2: "b"}, budget=1))
    assert stat["asked"] == 1 and stat["skipped"] == 1


def test_default_budget_covers_the_real_810h_workload():
    assert pdf_tables.DEFAULT_BUDGET >= 300
    assert ingest.pdf_tables.DEFAULT_BUDGET == pdf_tables.DEFAULT_BUDGET


def _gov_standard_doc(**over):
    meta = {"policy": {"v": 1, "protected": False, "store_fulltext": True, "sensitivity": "public", "ai_use": "allowed"},
            "license_input": {"instrument": "us_gov_public"},
            "license": {"instrument": "us_gov_public", "ai_use": "allowed", "storage": "shared_server", "publisher": "faa"}}
    return {"shard": "standards", "collection": "standards", "ai_use": "allowed", "sensitivity": "public", **over, "meta": {**meta, **over.get("meta", {})}}


def test_only_public_us_gov_standards_are_the_exception_for_registered_documents():
    assert pdf_tables.vlm_permitted_doc(_gov_standard_doc())
    # 購入した規格（ISO・ASTM など）・local_only・方針なし・守る方針は渡さない
    assert not pdf_tables.vlm_permitted_doc(_gov_standard_doc(meta={"license_input": {"instrument": "purchased"}, "license": {"instrument": "purchased", "ai_use": "prohibited", "storage": "shared_server", "publisher": "iso"}}))
    assert not pdf_tables.vlm_permitted_doc(_gov_standard_doc(ai_use="prohibited"))
    assert pdf_tables.vlm_permitted_doc(_gov_standard_doc(ai_use="local_only"))      # 手元の VLM だけ（2026-12-04）
    assert not pdf_tables.vlm_permitted_doc(_gov_standard_doc(meta={"policy": {"v": 1, "protected": True, "store_fulltext": True}}))
    no_policy = _gov_standard_doc()
    no_policy["meta"] = {k: v for k, v in no_policy["meta"].items() if k != "policy"}
    assert not pdf_tables.vlm_permitted_doc(no_policy)
    assert not pdf_tables.vlm_permitted_doc({"shard": "patents", "collection": "x", "ai_use": "allowed", "sensitivity": "confidential",
                                             "meta": {"policy": {"protected": True, "store_fulltext": True}}})


def test_refine_job_is_idempotent_and_never_sends_blocked_documents(tmp_path, monkeypatch, no_embed, run_knowledge_job):
    from app.knowledge import table_refine

    asked = []

    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        if prompt == pdf_tables.TABLE_PROMPT:          # 表の読み直しだけを数える（読み直しの Job は図の説明も付ける・2026-12-02）
            asked.append(1)
        rows = [["Parameter", "Limit"], ["V 28.0", "1"], ["Ripple", "2.0 V"]]
        return json.dumps({"title": "Table 5", "rows": rows}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)
    store.create_collection("docs")
    ok = tmp_path / "ok.pdf"
    ok.write_bytes(_pdf([_fused_page()]))
    local = tmp_path / "local.pdf"
    local.write_bytes(_pdf([_fused_page(), _plain(2)]))
    asyncio.run(ingest.ingest_pdf("docs", ok, title="Ok", describe_figures=False))
    asyncio.run(ingest.ingest_pdf("docs", local, title="Local", describe_figures=False, ai_use="prohibited"))
    first = len(asked)
    assert first == 1                                                           # 取り込みで 1 回（prohibited は渡さない）
    plan = table_refine.plan()
    assert plan["done"] == 1 and plan["blocked"] == 1 and plan["todo"] == 0     # 今の規則で読み済みは飛ばす
    out = run_knowledge_job("knowledge.table_refine", lambda job: table_refine.run_job(job))
    assert out["total"] == 0 and len(asked) == first
    # 古い規則の版で読んだ文書は対象になり、読み直しで版が付く。local_only は force でも渡さない
    shard, doc_id = "general", next(int(r.split(":")[1]) for r in table_refine.targets()["done"])

    def old(meta):
        meta["pdf"]["layout"]["vlm_tables"]["rules"] = 1
        return meta

    store.update_meta(shard, doc_id, old)
    assert table_refine.plan()["todo"] == 1
    out = run_knowledge_job("knowledge.table_refine", lambda job: table_refine.run_job(job))
    assert out["done"] == 1 and len(asked) == first + 1
    assert table_refine.plan()["todo"] == 0
    out = run_knowledge_job("knowledge.table_refine", lambda job: table_refine.run_job(job, force=True))
    assert out["total"] == 1 and len(asked) == first + 2                        # blocked は force でも対象にならない
    blocked_ref = table_refine.targets(True)["blocked"][0]
    out = run_knowledge_job("knowledge.table_refine", lambda job: table_refine.run_job(job, [blocked_ref], force=True))
    assert out["blocked"] == 1 and len(asked) == first + 2


def test_table_refine_api_needs_settings_manage_and_reports_counts(admin_client):
    r = admin_client.get("/api/v1/knowledge/tables/refine")
    assert r.status_code == 200 and set(r.json()) >= {"todo", "done", "blocked", "not_pdf", "rules"}
