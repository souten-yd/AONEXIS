"""読み取りハーネス（knowledge/reader/）の試験。目的と根拠（利用者 2026-12-02）:
- 「論文や本も取り込めるように。規格や特許と同じ読み取り器具で。共通部分を共通化し、一度の改善で全体に適用」→ 段の記録・profile の表・古い入口が同じ結果。
- 「グラフの点数の分解能を高く・標準偏差 5% 以下」→ 較正＋ベクター／画素の数値化の誤差が軸の幅の 5% 以下（合成の既知の関数）。
- 「図表の取り方は複数手法を用意し、ものごとに精度確認の後に選ぶ」→ 点数で選ぶ・届けば止める・VLM は最後・印の付いた方法は選ばない。
- 「図が崩れていた場合個別に再変換できるように」→ 版の積み・採る・戻す・他の断片を壊さない。
- 守る資料（local_only など）は全段で VLM に渡さない（判定は pdf_tables.vlm_permitted / meta.policy を読むだけ）。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import zipfile

import numpy as np
import pytest

pytest.importorskip("pdfplumber")
pytest.importorskip("pypdfium2")
pytest.importorskip("PIL")

from app.config import data_dir  # noqa: E402
from app.knowledge import docview, ingest, intake, pdf_ingest, pdf_tables, store  # noqa: E402
from app.knowledge.reader import blocks, book, core, digitize as dg, graph as rg, paper, profiles, refresh, register  # noqa: E402
from tests.test_docextract import _pdf, _text  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext が無い")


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


def _graph_page(log: bool = False, caption: bool = True) -> str:
    """枠（x 100〜400・y 300〜500）に赤い折れ線。x の目盛り 0〜10（log なら 1・10・100）・y の目盛り 0〜100。"""
    ops = ""
    if caption:
        ops += _text(100, 250, 11, "FIGURE 3. Voltage transient envelope.")
    ops += "0.78 g 0.78 G 0.6 w\n"
    for i in range(6):
        ops += f"{100 + i * 60} 300 m {100 + i * 60} 500 l S\n"
    for j in range(6):
        ops += f"100 {300 + j * 40} m 400 {300 + j * 40} l S\n"
    ops += "0 g 0 G 1 w\n100 300 300 200 re S\n"
    xs = ["1", "10", "100"] if log else ["0", "2", "4", "6", "8", "10"]
    pos = [100, 250, 400] if log else [100 + i * 60 for i in range(6)]
    for label, x in zip(xs, pos):
        ops += _text(x - 2.8 * len(label), 285, 10, label)
    for j in range(6):
        label = str(j * 20)
        ops += _text(92 - 5.6 * len(label), 297 + j * 40, 10, label)
    ops += _text(230, 270, 10, "Time (s)") + _text(40, 400, 10, "Level (V)")
    ops += "1 0 0 RG 2 w\n"
    pts = [(1, 10), (10, 55), (100, 90)] if log else [(0, 0), (2, 20), (4, 40), (6, 60), (8, 80), (10, 100)]
    for k, (x, y) in enumerate(pts):
        px = 100 + (60 * x / 2 if not log else 150 * np.log10(x))
        py = 300 + 2 * y
        ops += f"{px} {py} {'m' if k == 0 else 'l'}\n"
    ops += "S\n"
    return ops


def _write(tmp_path, ops: str):
    path = tmp_path / "g.pdf"
    path.write_bytes(_pdf([ops]))
    return path


def test_calibration_and_vector_digitizing_are_within_5_percent(tmp_path):
    path = _write(tmp_path, _graph_page())
    item = {"page": 1, "label": "図3", "caption": "x", "bbox": None}
    got = asyncio.run(rg.read_page(path, item, "", vlm_ok=False, spec={"title": "t", "x_axis": {"name": "", "unit": "", "scale": "linear"},
                                                                       "y_axis": {"name": "", "unit": "", "scale": "linear"},
                                                                       "curves": [{"name": "c", "color": "red", "style": ""}], "notes": ""}))
    assert got is not None and got["calibration"]["x"]["residual_max"] < 0.01
    pts = np.array(got["curves"][0]["points"])
    assert pts[:, 0].min() < 0.5 and pts[:, 0].max() > 9.5
    err = (pts[:, 1] - 10 * pts[:, 0]) / 100                      # 正解 y = 10x・軸の幅 100
    assert err.std() <= 0.05 and abs(err).max() <= 0.05


def test_log_axis_is_calibrated_in_log_space_and_raster_tracks_the_color(tmp_path):
    path = _write(tmp_path, _graph_page(log=True))
    words, _ = dg.page_words(path, 1)
    img = dg.render(path, 1)
    cal = dg.calibrate_axes(dg.ink_centers(img, words), log_x=True, log_y=False)
    assert cal["x"]["scale"] == "log" and cal["x"]["residual_max"] < 0.01
    dg.snap_to_lines(img, cal)
    found = dg.raster_curves(img, cal, [{"color": "red"}])[0]["points"]
    xs = np.array([p[0] for p in found])
    ys = np.array([p[1] for p in found])
    # 折れ線 (1,10)-(10,55)-(100,90) を log x 上で直線補間した値
    truth = np.interp(np.log10(xs), np.log10([1, 10, 100]), [10, 55, 90])
    assert ((ys - truth) / 100).std() <= 0.05
    # 自動の判定（線形・対数を両方試す）でも対数と分かる
    assert dg.calibrate_axes(dg.ink_centers(img, words))["x"]["scale"] == "log"


def test_graph_pages_are_found_by_caption_lines_and_layout_figures():
    texts = {1: "FIGURE 3. Envelope of voltage\nbody", 2: "As Figure 3 shows the curve", 3: "Fig. 7: Spectrum\n", 4: "図 12. 周波数特性", 5: "nothing"}
    found = rg.find_pages(texts)
    assert [(f["page"], f["label"]) for f in found] == [(1, "図3"), (3, "図7"), (4, "図12")]         # 本文中の言及は拾わない
    layout = [{"n": 5, "blocks": [{"t": "figure", "kind": "graph", "id": "f1", "bbox": [0, 0, 10, 10], "caption": ""}]}]
    assert any(f["page"] == 5 and f["source"] == "layout" for f in rg.find_pages(texts, layout))


def test_points_are_checked_against_the_text_layer_and_formulas():
    cal = {"x": {"scale": "linear", "ticks": [{"value": 0}, {"value": 10}]}, "y": {"scale": "linear", "ticks": [{"value": 100}, {"value": 200}]}}
    text = "balloon 180 V; 0.05 sec\nV = 124.6 + 2.77/t"
    st = rg.verify_points([[0.05, 180.0], [1.0, 127.37], [3.0, 150.0]], cal, text)
    assert st == "ccm"                                              # 吹き出しの値・式を評価した値は確認済み、どこにも出ない点は測定のまま
    assert "x_not_monotone" in rg.warnings_for([[0, 1], [5, 2], [2, 3]], cal)
    assert "y_out_of_range" in rg.warnings_for([[1, 900.0]], cal)


def test_choose_stops_at_the_first_method_that_reaches_the_bar_and_vlm_is_last(monkeypatch):
    calls = []

    def mk(name, score, vlm=False, cost=1):
        async def run(ctx):
            calls.append(name)
            return {"result": name, "score": score}
        return core.Method(name, "table", run, cost=cost, needs_vlm=vlm)

    saved = list(core._REGISTRY["table"])
    core._REGISTRY["table"] = []
    try:
        for m in (mk("a", 0.9, cost=1), mk("b", 0.95, cost=2), mk("v", 0.99, vlm=True, cost=9)):
            core.register(m)
        out = asyncio.run(core.choose("table", "t", {}, record_stats=False))
        assert out["chosen"] == "a" and calls == ["a"] and out["confirmed"]          # 届いたらそこで止める（全部は走らせない）
        calls.clear()
        out = asyncio.run(core.choose("table", "t", {}, flagged=["a"], record_stats=False))
        assert out["chosen"] == "b" and calls == ["b"]                              # 印の付いた方法は選ばない
        core._REGISTRY["table"] = [mk("lo", 0.3), mk("v", 0.8, vlm=True, cost=9)]
        calls.clear()
        out = asyncio.run(core.choose("table", "t", {}, record_stats=False))
        assert calls == ["lo", "v"] and out["chosen"] == "v"                         # 他が届かないときだけ VLM
        calls.clear()
        out = asyncio.run(core.choose("table", "t", {}, vlm_ok=False, record_stats=False))
        assert calls == ["lo"] and out["chosen"] == "lo" and not out["confirmed"]    # 渡せない文書は VLM を使わず、基準未達は「未確認」
    finally:
        core._REGISTRY["table"] = saved


def test_method_stats_reorder_methods_by_subject():
    core.note_stats("graph", "graph:text:log", "raster", 0.95, 0.5, True)
    core.note_stats("graph", "graph:text:log", "vector", 0.2, 0.1, False)
    names = [m.name for m in core.order("graph", "graph:text:log")]
    assert names.index("raster") < names.index("vector") and names[-1] == "vlm_points"      # 成績の良い方から・VLM は最後
    core.note_stats("graph", "graph:text:log", "raster", 0.0, 0, False, flagged=True)
    core.note_stats("graph", "graph:text:log", "raster", 0.0, 0, False, flagged=True)
    assert core.load_stats()["graph"]["graph:text:log"]["raster"]["flagged"] == 2


def _chunks(collection: str = "docs") -> list[dict]:
    conn = store.connect("general")
    try:
        return [{"id": r["id"], "text": r["text"], "locator": json.loads(r["locator"] or "{}")}
                for r in conn.execute("SELECT id, text, locator FROM chunks ORDER BY id").fetchall()]
    finally:
        conn.close()


def _ingest_graph(tmp_path, ai_use=None, monkeypatch=None):
    path = _write(tmp_path, _graph_page())
    store.create_collection("docs")
    return asyncio.run(ingest.ingest_pdf("docs", path, title="G", describe_figures=False, ai_use=ai_use))


def test_ingest_records_stages_and_graph_chunks_and_reread_is_idempotent(tmp_path, no_embed, run_knowledge_job):
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    meta = __import__("app.knowledge.documents", fromlist=["x"]).get_document(ref)["meta"]
    stages = meta["reader"]["stages"]
    assert set(stages) >= {"text", "layout", "tables", "graphs"} and all(v["ver"] >= 1 for v in stages.values())
    assert stages["graphs"]["detail"]["graphs"] == 1 and meta["reader"]["profile"] == "general"
    g = docview.graphs(ref)
    assert len(g) == 1 and g[0]["page"] == 1 and g[0]["curves"][0]["points"] >= 6 and g[0]["method"] in ("vector", "raster")
    chunks = _chunks()
    graph_chunks = [c for c in chunks if c["locator"].get("source") == "vlm_graph"]
    assert graph_chunks and graph_chunks[0]["locator"]["kind"] == "graph" and "| " in graph_chunks[0]["text"]
    # 段の版が今と同じなら読み直し対象にならない（冪等）。版を上げた段だけが対象になる
    assert refresh.plan(("tables", "graphs"))["todo"] == 0
    core.STAGE_VERSIONS["graphs"] += 1
    try:
        assert refresh.plan(("tables", "graphs"))["todo"] == 1 and refresh.plan(("tables",))["todo"] == 0
        out = run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("graphs",)))
        assert out["done"] == 1 and out["total"] == 1
        assert refresh.plan(("graphs",))["todo"] == 0
        out = run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("graphs",)))
        assert out["total"] == 0                                                   # 2 回目は何もしない
    finally:
        core.STAGE_VERSIONS["graphs"] -= 1


@pytest.mark.parametrize("ai_use", ["prohibited"])
def test_protected_documents_never_reach_the_vlm_in_any_stage(tmp_path, monkeypatch, no_embed, ai_use):
    async def boom(*a, **k):
        raise AssertionError("画像を VLM へ渡した")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", boom)
    result = _ingest_graph(tmp_path, ai_use=ai_use)
    ref = f"general:{result['doc_id']}"
    assert len(docview.graphs(ref)) == 1                                           # 数値化は手元の CPU だけ（VLM なし）で進む
    with pytest.raises(blocks.BlockError):
        asyncio.run(blocks.reextract(ref, docview.graphs(ref)[0]["id"], "vlm_points"))   # 個別の読み直しでも VLM は使えない
    plan = refresh.plan(("graphs",), include_local=False)
    assert plan["blocked"] == 1                                                    # 古い入口（表の読み直し）は渡せない文書を blocked に数える
    from app.knowledge import table_refine

    assert table_refine.plan()["blocked"] == 1


def test_block_versions_adopt_revert_flag_do_not_touch_other_chunks(tmp_path, no_embed):
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    bid = docview.graphs(ref)[0]["id"]
    before = {c["id"]: c["text"] for c in _chunks()}
    got = asyncio.run(blocks.reextract(ref, bid, "raster"))
    assert got["new_version"] == "v1" and got["current"] == "v0" and len(got["versions"]) == 2
    assert {c["id"]: c["text"] for c in _chunks()} == before        # 採るまで検索の断片は変わらない
    out = blocks.adopt(ref, bid, "v1")
    assert out["current"] == "v1" and docview.graphs(ref)[0]["method"] == "raster"
    after = {c["id"]: c["text"] for c in _chunks()}
    body = [c["text"] for c in _chunks() if c["locator"].get("source") != "vlm_graph" and c["id"] in before]
    assert all(t in after.values() for t in body)                                  # 本文・他の断片は壊れない
    assert blocks.revert(ref, bid)["current"] == "v0"
    flagged = blocks.flag(ref, bid, "vector")
    assert flagged["flagged"] == ["vector"]
    with pytest.raises(blocks.BlockError):
        asyncio.run(blocks.reextract(ref, bid, "vector"))                          # 印の付いた方法は選べない
    assert core.load_stats()["graph"]  # 成績に印が反映される
    with pytest.raises(blocks.BlockError):
        asyncio.run(blocks.reextract(ref, bid, "auto"))                            # 渡せる方法はもう無い（vector は印・raster は試した・VLM は使えない）


def test_stage_versions_and_rules_stay_in_step():
    assert core.STAGE_VERSIONS["tables"] == pdf_tables.RULES_VERSION and set(core.STAGE_VERSIONS) == set(core.STAGES)


def test_profiles_are_one_table_and_old_entrances_are_thin():
    assert set(profiles.PROFILES) == {"patent", "standard", "paper", "book", "general"}
    assert profiles.profile_for("patent").name == "patent" and profiles.profile_for("general", clauses=True).name == "standard"
    assert profiles.profile_for("book").chunker == "chapter"
    assert ingest._patent_biblio is profiles.patent_biblio
    import inspect

    from app.knowledge import table_refine

    assert "refresh." in inspect.getsource(table_refine.run_job)


def test_paper_profile_extracts_the_fields():
    text = ("〔p.1〕\narXiv:2401.01234v2 [cs.CL] 5 Jan 2024\nA Fast Method for Graph Reading\nAlice Smith, Bob Jones\nUniversity of Tokyo\n"
            "Abstract\nWe present a method that reads graphs from PDFs with high accuracy and low cost in a single pass over the page.\n"
            "Keywords: graphs, PDF, digitizing\n1 Introduction\nThis work is licensed under CC BY 4.0. DOI 10.1000/xyz123\n"
            "〔p.2〕\nbody\n\nReferences\n[1] A. Author. A long enough reference title about graphs. 2020.\n[2] B. Author. Another long enough reference title. 2021.\n")
    f = paper.fields(text)
    assert f["arxiv_id"] == "2401.01234" and f["year"] == 2024 and f["doi"].startswith("10.1000/xyz123")
    assert f["abstract"].startswith("We present") and f["keywords"][:2] == ["graphs", "PDF"]
    assert f["references"]["count"] == 2 and f["license_hint"].upper().startswith("CC BY") and "University of Tokyo" in f["affiliations"]


def test_paper_title_ignores_the_rotated_arxiv_margin_stamp(tmp_path):
    """2026-12-02 実物の arXiv 3 件の評価で、余白に縦に入る「arXiv:… [cs.CL]」が題名として取れた不具合（回転した文字を外す）。"""
    ops = "BT /F1 10 Tf 0 1 -1 0 30 300 Tm (arXiv:1706.03762v7 [cs.CL] 2 Aug 2023) Tj ET\n"
    ops += _text(100, 760, 20, "Attention Is All You Need", "F2") + _text(100, 735, 10, "Ashish Vaswani, Noam Shazeer") + _text(100, 722, 10, "Google Brain")
    ops += _text(100, 690, 10, "Abstract") + _text(100, 676, 10, "The dominant sequence transduction models are based on complex recurrent networks and attention.")
    ops += _text(100, 640, 10, "1 Introduction")
    path = tmp_path / "p.pdf"
    path.write_bytes(_pdf([ops]))
    words = paper.first_page_words(path)
    f = paper.fields("〔p.1〕\nAttention Is All You Need\nAshish Vaswani, Noam Shazeer\nGoogle Brain\nAbstract\nThe dominant sequence transduction models are based on complex recurrent networks and attention. 1 Introduction\n", words)
    assert f["title"] == "Attention Is All You Need" and f["abstract"].startswith("The dominant") and "Google Brain" in f["affiliations"]


def test_paper_policy_is_decided_at_intake_public_only_when_the_license_is_known(tmp_path, no_embed):
    store.create_collection("papers", kind="paper")
    unknown = register.admit_for("papers", "paper", license_hint="")
    assert unknown.ai_use == "local_only" and unknown.policy["protected"] is True and pdf_tables.vlm_permitted(unknown)      # 手元の VLM だけ（2026-12-04）
    known = register.admit_for("papers", "paper", license_hint="CC BY 4.0")
    assert known.sensitivity == "public" and known.ai_use == "allowed" and known.policy["protected"] is False
    path = tmp_path / "p.pdf"
    path.write_bytes(_pdf([_text(60, 780, 18, "A Study of Things", "F2") + _text(60, 740, 10, "Abstract") + _text(60, 720, 10, "We study things in great detail here and there and everywhere.")]))
    out = asyncio.run(register.ingest_file("papers", path))
    doc = __import__("app.knowledge.documents", fromlist=["x"]).get_document(f"general:{out['doc_id']}")
    assert doc["meta"]["reader"]["profile"] == "paper" and doc["meta"]["paper"]["category"] == "paper" and doc["ai_use"] == "local_only"


def test_paper_and_book_intake_defaults_match_the_policy_sheet():
    """扱いの既定は判定シート（knowledge/policy_sheet.py）の行と同じ。入口（register.admit_for → intake）の値がシートとずれたら落ちる
    （シートへ置き換えるときの目印。利用者 2026-12-02「全ての資料がその判定を通る」）。"""
    from app.knowledge import policy_sheet as ps

    store.create_collection("c1")
    for kind, hint, open_license in (("paper", "CC BY 4.0", True), ("paper", "", False), ("book", "", False)):
        adm = register.admit_for("c1", kind, license_hint=hint)
        d = ps.decide(ps.Facts(kind=kind, shard="general", collection_sensitivity="confidential", open_license=open_license, declared_public=open_license))
        assert (adm.sensitivity, adm.ai_use, adm.policy["protected"]) == (d.sensitivity, d.ai_use, d.protected), (kind, hint, d.reasons)
        assert pdf_tables.vlm_permitted(adm) == d.local_vlm


def _epub(tmp_path):
    path = tmp_path / "b.epub"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   '<dc:title>Test Book</dc:title><dc:creator>Jane Doe</dc:creator><dc:publisher>Pub Co</dc:publisher><dc:date>2019-05-01</dc:date>'
                   '<dc:identifier>urn:isbn:9781234567897</dc:identifier></metadata><manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                   '<item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
        z.writestr("OEBPS/c1.xhtml", "<html><body><h1>First Chapter</h1><p>" + "Alpha beta gamma. " * 30 + "</p><script>bad()</script></body></html>")
        z.writestr("OEBPS/c2.xhtml", "<html><body><h2>Second Chapter</h2><p>" + "Delta epsilon zeta. " * 30 + "</p></body></html>")
    return path


def test_epub_is_read_with_the_standard_library_and_split_by_chapter(tmp_path, no_embed):
    parsed = book.read_epub(_epub(tmp_path))
    assert parsed["metadata"]["title"] == "Test Book" and parsed["metadata"]["isbn"] == "9781234567897" and parsed["metadata"]["year"] == 2019
    assert [c["title"] for c in parsed["chapters"]] == ["First Chapter", "Second Chapter"] and "bad()" not in parsed["chapters"][0]["text"]
    store.create_collection("books", kind="book")
    out = asyncio.run(register.ingest_file("books", _epub(tmp_path)))
    from app.knowledge import documents

    doc = documents.get_document(f"general:{out['doc_id']}")
    assert doc["meta"]["book"]["authors"] == ["Jane Doe"] and doc["meta"]["policy"]["protected"] is True and doc["ai_use"] == "local_only"
    assert doc["sensitivity"] == "confidential"                                     # 本の既定は守る資料（入口の種類 book の既定）
    chapters = {(c["locator"] or {}).get("chapter") for c in _chunks()}
    assert chapters == {"First Chapter", "Second Chapter"}


def test_book_pdf_is_split_by_chapter_from_the_toc():
    toc = [{"title": "Intro", "page": 1, "level": 1}, {"title": "Methods", "page": 3, "level": 1}]
    assert book.chapter_ranges(toc, 5) == [{"title": "Intro", "first": 1, "last": 2}, {"title": "Methods", "first": 3, "last": 5}]
    body = "".join(f"〔p.{n}〕\nPage {n} text here for the book.\n\n" for n in range(1, 6))
    out = profiles.chunks(profiles.PROFILES["book"], body, toc=toc, page_count=5)
    assert {c.locator["chapter"] for c in out} == {"Intro", "Methods"}
    assert book.toc_from_text("〔p.2〕\nChapter 1 Basics\n〔p.9〕\n第 2 章 応用\n")[1]["page"] == 9


def test_reader_api_requires_permissions_and_reports_counts(admin_client):
    r = admin_client.get("/api/v1/knowledge/reader/refresh")
    assert r.status_code == 200 and set(r.json()) >= {"todo", "done", "blocked", "not_pdf", "stages"}
    assert admin_client.get("/api/v1/knowledge/documents/general:1/blocks/g1_1/versions").status_code in (404, 422)


def test_hand_edits_survive_a_reread_and_flags_keep_a_method_out(tmp_path, no_embed, run_knowledge_job):
    """読み直し（取り込み直し）で、採った版・崩れているの印・版の履歴が消えない（利用者の手の直しは新しい読みより優先）。"""
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    bid = docview.graphs(ref)[0]["id"]
    asyncio.run(blocks.reextract(ref, bid, "raster"))
    blocks.adopt(ref, bid, "v1")
    blocks.flag(ref, bid, "vector")
    core.STAGE_VERSIONS["graphs"] += 1
    try:
        out = run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("graphs",)))
        assert out["done"] == 1 and out["edits_restored"] == 1 and out["edits_unmatched"] == 0
    finally:
        core.STAGE_VERSIONS["graphs"] -= 1
    conn = store.connect("general")
    new_id = conn.execute("SELECT MAX(id) FROM documents").fetchone()[0]
    conn.close()
    new_ref = f"general:{new_id}"
    got = blocks.list_versions(new_ref, docview.graphs(new_ref)[0]["id"])
    assert got["flagged"] == ["vector"] and len(got["versions"]) >= 3           # 履歴が残り、新しい読みが版として足される
    live = next(v for v in got["versions"] if v["id"] == got["current"])
    assert live["id"] == "v1" and docview.graphs(new_ref)[0]["method"] == "raster"   # 採った版が新しい読みより優先


def test_flag_alone_makes_the_reread_pick_another_method(tmp_path, no_embed, run_knowledge_job):
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    bid = docview.graphs(ref)[0]["id"]
    assert docview.graphs(ref)[0]["method"] == "vector"
    blocks.flag(ref, bid, "vector")
    core.STAGE_VERSIONS["graphs"] += 1
    try:
        run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("graphs",)))
    finally:
        core.STAGE_VERSIONS["graphs"] -= 1
    conn = store.connect("general")
    new_ref = f"general:{conn.execute('SELECT MAX(id) FROM documents').fetchone()[0]}"
    conn.close()
    assert docview.graphs(new_ref)[0]["method"] != "vector"                    # 印の付いた方法は選ばない


def test_edits_without_a_matching_figure_are_kept_in_the_meta_and_reported(tmp_path, no_embed):
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    saved = [{"page": 9, "kind": "graph", "label": "図99", "bbox": [0, 0, 1, 1], "id": "g9_1", "versions": [{"id": "v0"}, {"id": "v1"}], "current": "v1", "flagged": ["raster"]}]
    out = asyncio.run(blocks.restore_edits(ref, saved))
    assert out["restored"] == 0 and out["unmatched"][0]["label"] == "図99"
    from app.knowledge import documents

    assert documents.get_document(ref)["meta"]["reader"]["orphan_edits"][0]["id"] == "g9_1"


def _axis_overlap_page(thick: float = 2.5) -> str:
    """黒の細いグリッドの上で、(1) 枠の下辺（0 の軸）の上を走って x=4 で立ち上がる黒い線、(2) グリッド線（y=60）の上を走る黒い線。
    704F 図 14 の不足電圧の 0 V の区間（枠に重なって読み取りから抜けた）型。2 本は交差しない。"""
    ops = _text(100, 250, 11, "FIGURE 4. Axis overlap.") + "0 g 0 G 0.5 w\n"
    for i in range(6):
        ops += f"{100 + i * 60} 300 m {100 + i * 60} 500 l S\\n".replace("\\n", "\n")
    for j in range(6):
        ops += f"100 {300 + j * 40} m 400 {300 + j * 40} l S\n"
    ops += "1 w\n100 300 300 200 re S\n"
    for i, label in enumerate(["0", "2", "4", "6", "8", "10"]):
        ops += _text(100 + i * 60 - 2.8 * len(label), 285, 10, label)
    for j in range(6):
        ops += _text(92 - 5.6 * len(str(j * 20)), 297 + j * 40, 10, str(j * 20))
    ops += f"0 G {thick} w\n100 300 m 220 300 l 220 460 l 400 460 l S\n"            # 軸の上 → x=4 で立ち上がる（y 80）
    ops += f"280 420 m 400 420 l S\n"                                               # グリッド線（y=60）の上の平らな線（x 6〜10）
    return ops


@pytest.mark.parametrize("method", ["vector", "raster"])
def test_lines_riding_the_axis_frame_and_gridlines_are_not_lost(tmp_path, method):
    """線が軸の枠・グリッドに重なる区間を取りこぼさない（利用者 2026-12-02「図 14 の不足電圧の 0 V の部分が抜けていた」）。
    ベクターは描画命令の線のパスを枠・グリッドと分けて取る。画素は枠に重なる区間を、両端が枠の上で連続しているときに補い「未確認」の印を付ける。"""
    path = _write(tmp_path, _axis_overlap_page())
    spec = {"title": "", "x_axis": {"name": "", "unit": "", "scale": "linear"}, "y_axis": {"name": "", "unit": "", "scale": "linear"},
            "curves": [{"name": "step", "color": "black", "style": ""}, {"name": "flat", "color": "black", "style": ""}], "notes": ""}
    got = asyncio.run(rg.read_page(path, {"page": 1, "label": "図4", "caption": "", "bbox": None}, "", vlm_ok=False, only=method, spec=spec))
    assert got is not None and got["method"] == method
    step = np.array(got["curves"][0]["points"])
    flat = np.array(got["curves"][1]["points"])
    assert step[:, 0].min() < 0.2 and abs(step[step[:, 0] < 3, 1]).max() < 2            # 0〜3 の軸の上の区間（y=0）が取れている
    assert abs(step[:, 1].max() - 80) < 3 and flat[:, 0].min() < 6.3 and abs(flat[:, 1] - 60).max() < 3
    if method == "raster":
        assert got["curves"][0]["status"].count("g") > 0                                 # 補った区間は未確認の印


# ---------------------------------------------------------------- 分類（まず何が写っているか）と 👁️（VLM の全部読み）

def test_classification_rules_separate_graph_diagram_and_table_inside_figures():
    """表と誤認された罫線（グラフの枠の中・図の中の箱）は表にしない。グラフの中の数値の表は表も残す（利用者 2026-12-02）。"""
    from app.knowledge.reader import classify

    frame = [100.0, 300.0, 400.0, 500.0]
    junk = [["1", ""], ["", "c"], ["180 V", ""], ["", ""]]                       # 目盛り・吹き出しの断片（figure_like）
    real = [["Load (kVA)", "Unbalance (VA)"], ["0.5", "100"], ["1.0", "200"], ["4.0", "390"]]
    assert classify.rules(junk, [120, 320, 200, 400], [frame], [])["kind"] == "graph"
    assert classify.rules(real, [120, 320, 200, 400], [frame], [])["kind"] == "graph_with_table"
    assert classify.rules(junk, [10, 10, 60, 60], [], [[0, 0, 100, 100]])["kind"] == "diagram"
    assert classify.rules(real, [10, 10, 60, 60], [], []) is None                 # 図の外の普通の表は規則では決めない
    block = {"t": "table"}
    classify.mark(block, classify.rules(junk, [120, 320, 200, 400], [frame], []))
    assert block["not_table"] and block["classification"]["by"] == "rules"
    classify.mark(block, {"kind": "table", "reason": "", "by": "vlm"})
    assert "not_table" not in block
    assert classify.parse_classification('{"kind":"flowchart","reason":"箱と矢印"}')["kind"] == "diagram"
    assert classify.parse_classification('{"rows": []}') is None and classify.parse_classification("読めません") is None


def test_table_read_by_vlm_that_is_really_a_diagram_is_not_a_table(tmp_path, monkeypatch, no_embed):
    """VLM が「表ではなく流れ図」と分類したら、表として保存・検索しない（block.not_table）。分類は block に残る。"""
    from tests.test_pdf_all_pages import _fused_page

    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        return json.dumps({"kind": "diagram", "reason": "箱と矢印の流れ図", "rows": []}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)
    path = tmp_path / "t.pdf"
    path.write_bytes(_pdf([_fused_page()]))
    store.create_collection("docs")
    result = asyncio.run(ingest.ingest_pdf("docs", path, title="Spec", describe_figures=False))
    ref = f"general:{result['doc_id']}"
    tabs = docview.tables(ref)
    assert tabs and tabs[0]["not_table"] and tabs[0]["classification"]["kind"] == "diagram" and tabs[0]["classification"]["by"] == "vlm"
    assert not [c for c in _chunks() if c["locator"].get("kind") == "table"]          # 表の断片が無い
    assert "<table" not in docview.page_html(ref, 1, "flow")


def _eye_vlm(monkeypatch, kind: str):
    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        from app.knowledge.reader import classify

        if prompt == classify.CLASSIFY_PROMPT:
            return json.dumps({"kind": kind, "reason": f"テスト: {kind}"}), "vlm-test"
        if prompt == pdf_tables.TABLE_PROMPT:
            return json.dumps({"kind": "table", "title": "凡例の表", "rows": [["Item", "Value"], ["Speed", "12 kn"]]}), "vlm-test"
        if prompt == rg.GRAPH_PROMPT:
            return json.dumps({"title": "T", "x_axis": {"name": "Time", "unit": "s", "scale": "linear"}, "y_axis": {"name": "V", "unit": "V", "scale": "linear"},
                               "curves": [{"name": "c", "color": "赤", "style": ""}], "notes": ""}), "vlm-test"
        return "ブロックが矢印でつながる流れ図。", "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)


def test_eye_button_classifies_first_then_reads_by_kind_and_adopt_revert(tmp_path, monkeypatch, no_embed):
    """👁️（method=vlm_full）: graph_with_table はグラフと表を別の部品で返す・採ると断片が入れ替わり、戻すと元へ戻る・ページ全体も同じ道。"""
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    bid = docview.graphs(ref)[0]["id"]
    before = {c["id"]: c["text"] for c in _chunks()}
    _eye_vlm(monkeypatch, "graph_with_table")
    got = asyncio.run(blocks.reextract(ref, bid, "vlm_full"))
    assert got["method"] == "vlm_full" and got["current"] == "v0"
    prev = blocks.preview(ref, bid, got["new_version"])
    cand = prev["candidate"]
    assert cand["classification"]["kind"] == "graph_with_table" and cand["curves"] and cand["tables"] == [[["Item", "Value"], ["Speed", "12 kn"]]]
    assert {c["id"]: c["text"] for c in _chunks()} == before                         # 採るまで断片は変わらない
    blocks.adopt(ref, bid, got["new_version"])
    kinds = {c["locator"].get("kind") for c in _chunks() if c["locator"].get("id") == bid}
    assert kinds == {"graph", "table"} and any(c["locator"].get("source") == "vlm_full" for c in _chunks())
    blocks.revert(ref, bid)
    assert [c["text"] for c in _chunks() if c["locator"].get("id") == bid and c["locator"].get("source") == "vlm_full"] == []
    # ページ全体: 図として分類されたら説明で残る
    _eye_vlm(monkeypatch, "diagram")
    pg = asyncio.run(blocks.reextract(ref, "pg1", "vlm_full"))
    assert blocks.preview(ref, "pg1", pg["new_version"])["candidate"]["description"].startswith("ブロック")
    blocks.adopt(ref, "pg1", pg["new_version"])
    assert any(c["locator"].get("id") == "pg1" and c["locator"].get("kind") == "figure" for c in _chunks())
    blocks.revert(ref, "pg1")
    assert not any(c["locator"].get("id") == "pg1" for c in _chunks())


def test_eye_button_never_sends_protected_documents_to_the_vlm(tmp_path, monkeypatch, no_embed):
    result = _ingest_graph(tmp_path, ai_use="prohibited")
    ref = f"general:{result['doc_id']}"

    async def boom(*a, **k):
        raise AssertionError("画像を VLM へ渡した")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", boom)
    for bid in (docview.graphs(ref)[0]["id"], "pg1"):
        with pytest.raises(blocks.BlockError):
            asyncio.run(blocks.reextract(ref, bid, "vlm_full"))


def test_eye_result_survives_a_reread_of_the_document(tmp_path, monkeypatch, no_embed, run_knowledge_job):
    result = _ingest_graph(tmp_path)
    ref = f"general:{result['doc_id']}"
    _eye_vlm(monkeypatch, "diagram")
    got = asyncio.run(blocks.reextract(ref, "pg1", "vlm_full"))
    blocks.adopt(ref, "pg1", got["new_version"])
    core.STAGE_VERSIONS["graphs"] += 1
    try:
        out = run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("graphs",)))
    finally:
        core.STAGE_VERSIONS["graphs"] -= 1
    assert out["edits_restored"] >= 1
    conn = store.connect("general")
    new_ref = f"general:{conn.execute('SELECT MAX(id) FROM documents').fetchone()[0]}"
    conn.close()
    assert blocks.list_versions(new_ref, "pg1")["current"] == got["new_version"]
    assert any(c["locator"].get("id") == "pg1" for c in _chunks())


def test_layout_reports_whether_the_eye_button_is_allowed(admin_client):
    r = admin_client.get("/api/v1/knowledge/documents/general:1/layout")
    assert r.status_code in (200, 404)


def test_auto_spec_ignores_colored_text_outside_the_plot_frame(tmp_path):
    """VLM を使えない文書の曲線の色は軸の枠の内側だけで数える（704F はページ下に青いリンク文字があり、曲線の色と取り違えて 17 枚が取れなかった）。"""
    ops = _graph_page() + "0 0 1 rg\n" + _text(100, 100, 10, "Source: https://example.org check the version") + "0 g\n"
    path = _write(tmp_path, ops)
    got = asyncio.run(rg.read_page(path, {"page": 1, "label": "図3", "caption": "", "bbox": None}, "", vlm_ok=False))
    assert got is not None and len(got["curves"]) == 1 and got["curves"][0]["points"][-1][1] > 90


def test_numeric_table_inside_a_graph_frame_is_rescued_without_the_vlm(tmp_path):
    """規則が「グラフの罫線」と分類した中の数値の表（704F p.22 の負荷と不平衡の表型）は、文字の座標の格子で取り戻して表も残す。"""
    from app.knowledge.reader import classify, tables as rtables

    ops = _text(300, 500, 10, "Load (kVA)") + _text(400, 500, 10, "Unbalance (VA)")
    for i, (a, b) in enumerate([("0.5", "100"), ("1.0", "200"), ("4.0", "390"), ("7.0", "500")]):
        ops += _text(300, 480 - i * 14, 10, a) + _text(400, 480 - i * 14, 10, b)
    path = _write(tmp_path, ops)
    junk = [["1", "a"], ["", "c"], ["", ""], ["x", "b"], ["", "y"], ["", ""], ["z", "d"], ["", "w"], ["", ""]]
    block = {"t": "table", "id": "t1", "bbox": [290, 330, 480, 420], "rows": junk}
    classify.mark(block, {"kind": "graph", "reason": "r", "by": "rules"})
    page = {"n": 1, "w": 595.0, "h": 842.0, "method": "text", "blocks": [block]}
    text = "Load (kVA) Unbalance (VA) 0.5 100 1.0 200 4.0 390 7.0 500"
    assert rtables.rescue_inner_tables(path, [page], {1: text}) == 1
    assert block["classification"]["kind"] == "graph_with_table" and not block.get("not_table") and block["orig_unreliable"]
    assert block["vlm"]["rows"][1] == ["0.5", "100"]


def test_row_count_check_flags_a_table_cut_short(tmp_path, monkeypatch):
    """行数の照合（利用者 2026-12-02「表の行が途中で切れる」）: 文字層にある数値の行が表に入っていなければ警告と未確認の印・断片にも書く。"""
    ops = _text(300, 500, 10, "Load (kVA)") + _text(400, 500, 10, "Unbalance (VA)")
    data = [("0.5", "100"), ("1.0", "200"), ("4.0", "390"), ("7.0", "500"), ("12.0", "650"), ("20.0", "825"), ("24.0", "900")]
    for i, (a, b) in enumerate(data):
        ops += _text(300, 480 - i * 14, 10, a) + _text(400, 480 - i * 14, 10, b)
    path = _write(tmp_path, ops)
    cut = [["Load (kVA)", "Unbalance (VA)"]] + [list(r) for r in data[:4]]            # 4 行で切れた読み
    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        return json.dumps({"kind": "table", "rows": cut}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)
    text = " ".join(a + " " + b for a, b in data) + " Load (kVA) Unbalance (VA)"
    got = asyncio.run(pdf_tables.read_table(path, 1, [290, 330, 480, 470], text))
    assert "rows_missing" in got[0]["warnings"] and len(got[0]["missing_rows"]) == 3
    assert "未確認" in pdf_tables.passage(got[0], 1)
    full = [["Load (kVA)", "Unbalance (VA)"]] + [list(r) for r in data]
    async def vlm_full_rows(prompt, png, job=None, *, max_tokens=2048, **kw):
        return json.dumps({"kind": "table", "rows": full}), "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm_full_rows)
    ok = asyncio.run(pdf_tables.read_table(path, 1, [290, 330, 480, 470], text))
    assert "rows_missing" not in ok[0]["warnings"]
