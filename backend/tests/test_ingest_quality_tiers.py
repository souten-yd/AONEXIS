"""取り込み品質の段（fast・standard・high・max）と手元の VLM の範囲と、抽出を断念した図表の画像保存（2026-12-04 利用者）。

目的と根拠:
- 利用者「取り込み品質を選択できるように」（調査 ~/ControlDeck-評価/2026-12-04-図表の取り込み方式の調査.md §7）: 段で変わるのは VLM の範囲・回数・検証の厳しさだけ。
  模擬の VLM で問い合わせを数え、速い 0 回 < 標準（崩れだけ）< 高品質（全件）< 最高（ページ全体も）になること、高品質で機械と VLM の食い違いが
  捨てられず両案の版で残ること、グラフの意味づけが 3 回出て多数決されることを確かめる。
- 利用者「local_only の文書の図表は手元の VLM なら読ませてよい。購入した規格（prohibited）は渡さない。クラウド・外部へは渡さない」:
  local_only は VLM へ渡り、prohibited は全段で渡らず、行き先が手元のモデルでなければ vlm_ask が断る（外部へ落ちる道が無い）ことを確かめる。
- 利用者「グラフ、表の抽出を断念した場合は画像で保存する事」: 断念した枠だけが画像で残り（印と理由つき・検索の断片は「画像のみ」）、
  抽出できたものは画像を作らず、段を上げて読み直して成功したら画像は版として残り表示と断片は抽出結果へ切り替わる。
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip("pdfplumber")
pytest.importorskip("pypdfium2")
pytest.importorskip("PIL")

from app.config import data_dir  # noqa: E402
from app.knowledge import docview, ingest, intake, pdf_ingest, pdf_tables, store  # noqa: E402
from app.knowledge.reader import blocks, classify, graph as rg, refresh, tiers  # noqa: E402
from tests.conftest import CSRF_HEADERS  # noqa: E402
from tests.test_docextract import _pdf, _text  # noqa: E402
from tests.test_pdf_all_pages import _fused_page  # noqa: E402
from tests.test_reader_harness import _graph_page  # noqa: E402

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


def _clean_page() -> str:
    """読めている罫線の表（崩れの規則に当たらない）。"""
    ops = _text(60, 780, 14, "Table 6. Voltages", "F2")
    x0, y0, cw, rh = 60, 600, 150, 24
    for r in range(5):
        ops += f"{x0} {y0 + r * rh} m {x0 + 2 * cw} {y0 + r * rh} l S\n"
    for c in range(3):
        ops += f"{x0 + c * cw} {y0} m {x0 + c * cw} {y0 + 4 * rh} l S\n"
    cells = [["Name", "Value"], ["Alpha", "10"], ["Beta", "20"], ["Gamma", "30"]]
    for r, row in enumerate(cells):
        for c, cell in enumerate(row):
            ops += _text(x0 + c * cw + 6, y0 + (3 - r) * rh + 8, 9, cell)
    return ops


FUSED_ANSWER = [["Parameter", "Limit"], ["V 28.0", "1"], ["V 27.0", "2"], ["Ripple", "2.0 V"]]
CLEAN_ANSWER_SAME = [["Name", "Value"], ["Alpha", "10"], ["Beta", "20"], ["Gamma", "30"]]


def _fake_vlm(monkeypatch, calls: list, *, fused=FUSED_ANSWER, clean=CLEAN_ANSWER_SAME, specs=None):
    """表の問いは呼ばれた順の答え（先頭の表の次は clean）。graph の意味づけは specs を順に返す。"""
    state = {"table": 0, "spec": 0}

    async def vlm(prompt, png, job=None, *, max_tokens=2048, **kw):
        if prompt == pdf_tables.TABLE_PROMPT:
            calls.append("table")
            rows = fused if state["table"] % 2 == 0 else clean
            state["table"] += 1
            return json.dumps({"kind": "table", "title": "T", "header_rows": 1, "rows": rows}), "vlm-test"
        if prompt == rg.GRAPH_PROMPT:
            calls.append("graph_spec")
            spec = (specs or [_spec()])[state["spec"] % len(specs or [0])]
            state["spec"] += 1
            return json.dumps(spec), "vlm-test"
        if prompt == classify.CLASSIFY_PROMPT:
            calls.append("classify")
            return json.dumps({"kind": "table", "reason": "テスト"}), "vlm-test"
        calls.append("describe")
        return "説明", "vlm-test"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", vlm)


def _spec(y="V"):
    return {"title": "T", "x_axis": {"name": "Time", "unit": "s", "scale": "linear"}, "y_axis": {"name": y, "unit": "V", "scale": "linear"},
            "curves": [{"name": "c", "color": "赤", "style": ""}], "notes": ""}


def _ingest(tmp_path, pages, quality, ai_use=None, name="t.pdf"):
    path = tmp_path / name
    path.write_bytes(_pdf([pages[0] + _text(60, 100, 8, f"salt {name} {quality}"), *pages[1:]]))      # 同じ PDF は登録済みで飛ばされるので、段ごとに中身を変える
    try:
        store.create_collection("docs")
    except Exception:  # noqa: BLE001 - 2 回目以降は既にある
        pass
    return asyncio.run(ingest.ingest_pdf("docs", path, title=name, describe_figures=False, ai_use=ai_use, quality=quality))


# ---------------------------------------------------------------- 段の定義・既定

def test_tier_definitions_and_default_setting():
    assert [t.name for t in tiers.TIERS.values()] == ["fast", "standard", "high", "max"]
    assert tiers.resolve(None).name == "standard" and tiers.resolve("nonsense").name == "standard"
    assert tiers.TIERS["fast"].vlm_scope == "none" and not tiers.TIERS["standard"].compare and tiers.TIERS["high"].compare
    assert tiers.TIERS["high"].graph_votes == 3 and tiers.TIERS["max"].full_page and not tiers.TIERS["high"].full_page
    tiers.set_default("high")
    try:
        assert tiers.resolve(None).name == "high" and tiers.resolve("fast").name == "fast"      # 指定が既定に勝つ
    finally:
        tiers.set_default("standard")
    with pytest.raises(ValueError):
        tiers.set_default("ultra")


# ---------------------------------------------------------------- 段ごとの VLM の範囲と回数

def test_vlm_calls_grow_with_the_tier_and_stay_in_scope(tmp_path, monkeypatch, no_embed):
    """目的: 品質の段ごとに VLM への問い合わせの範囲と回数が変わる（速い 0・標準は崩れた表だけ・高品質は表の全件・最高はページ全体も）。
    対象: file:backend/app/knowledge/reader/tiers.py, file:backend/app/knowledge/pdf_tables.py
    根拠: 利用者 2026-12-04「取り込み品質を選択できるようにして」。調査 §7 の段の定義。"""
    counts = {}
    for q in ("fast", "standard", "high", "max"):
        calls: list = []
        _fake_vlm(monkeypatch, calls)
        r = _ingest(tmp_path, [_fused_page(), _clean_page()], q, name=f"{q}.pdf")
        counts[q] = calls
        meta = __import__("app.knowledge.documents", fromlist=["x"]).get_document(f"general:{r['doc_id']}")["meta"]
        assert meta["reader"]["quality"] == q                        # 段は文書の meta.reader に記録される
    assert counts["fast"] == []                                        # 速い: 画像モデルを使わない
    assert counts["standard"].count("table") == 1                      # 標準: 崩れた表 1 つだけ
    assert counts["high"].count("table") == 2                          # 高品質: 表の枠の全件（崩れていない表も）
    assert counts["max"].count("classify") >= 2 and len(counts["max"]) > len(counts["high"])     # 最高: ページ全体も読む


def test_high_keeps_both_readings_when_machine_and_vlm_disagree(tmp_path, monkeypatch, no_embed):
    calls: list = []
    disagree = [["Name", "Value"], ["Alpha", "10"], ["Beta", "99"], ["Gamma", "30"]]       # Beta の値だけ違う
    _fake_vlm(monkeypatch, calls, fused=disagree)
    r = _ingest(tmp_path, [_clean_page()], "high")
    ref = f"general:{r['doc_id']}"
    layout, _ = docview.load_layout(ref)
    block = next(b for b in layout["pages"][0]["blocks"] if b["t"] == "table")
    assert block["compare"]["status"] == "disagree" and block["compare"]["mismatch"][0]["machine"] == "20" and block["compare"]["mismatch"][0]["vlm"] == "99"
    assert [v["id"] for v in block["versions"]] == ["v0", "v1"] and all(v.get("auto") for v in block["versions"])   # 両案を版で残す（捨てない）
    assert block["versions"][1]["result"]["rows"][2][1] == "99" and block["rows"][2][1] == "20"
    # 文字層に出る「20」を持つ機械の読みが点数で勝つので表示は機械・VLM の読みは版として採れる
    assert block["current"] == "v0" and docview.tables(ref)[0]["compare"]["status"] == "disagree"
    assert blocks.collect_edits(ref) == []                             # 自動の版は「手の直し」として引き継がない
    out = blocks.adopt(ref, block["id"], "v1")
    assert out["current"] == "v1"


def test_high_confirms_agreement_without_duplicating_the_table(tmp_path, monkeypatch, no_embed):
    calls: list = []
    _fake_vlm(monkeypatch, calls, fused=CLEAN_ANSWER_SAME)
    r = _ingest(tmp_path, [_clean_page()], "high")
    layout, _ = docview.load_layout(f"general:{r['doc_id']}")
    block = next(b for b in layout["pages"][0]["blocks"] if b["t"] == "table")
    assert block["compare"]["status"] == "confirmed" and "vlm" not in block and "giveup" not in block
    assert r["pdf"]["layout"]["vlm_tables"]["confirmed"] == 1 and r["pdf"]["layout"]["vlm_tables"]["disagree"] == 0


def test_graph_meaning_is_voted_three_times_in_high_and_once_in_standard(tmp_path, monkeypatch, no_embed):
    for q, want in (("standard", 1), ("high", 3)):
        calls: list = []
        _fake_vlm(monkeypatch, calls, specs=[_spec(), _spec(), _spec("Volt")])
        r = _ingest(tmp_path, [_graph_page()], q, name=f"g{q}.pdf")
        assert calls.count("graph_spec") == want
        g = docview.graphs(f"general:{r['doc_id']}")
        assert len(g) == 1 and g[0]["curves"][0]["points"] >= 6                    # 点は今までどおり機械（ベクター・画素）
    chosen, info = rg.vote_specs([_spec(), _spec(), _spec("Volt")])
    assert chosen["y_axis"]["name"] == "V" and info["agree"] == 2 and info["consensus"]
    chosen, info = rg.vote_specs([_spec(), _spec("A"), _spec("B")])
    assert not info["consensus"] and "y_axis" in info["split"]


def test_max_reports_text_layer_gap_and_picks_up_dropped_items(tmp_path, monkeypatch, no_embed):
    calls: list = []
    _fake_vlm(monkeypatch, calls)
    r = _ingest(tmp_path, [_clean_page()], "max")
    full = r["pdf"]["layout"]["vlm_tables"]["full"]
    assert full["pages"] == 1 and "missing_rate" in full and "vlm_extra_rate" in full
    layout, _ = docview.load_layout(f"general:{r['doc_id']}")
    assert layout["pages"][0]["full_read"]["kind"] == "table"


# ---------------------------------------------------------------- 手元の VLM の範囲

def test_local_only_documents_reach_the_vlm_and_prohibited_never_do(tmp_path, monkeypatch, no_embed):
    """目的: local_only の文書は手元の VLM へ渡り、購入した規格（prohibited）はどの段でも渡らない。
    対象: file:backend/app/knowledge/pdf_tables.py, file:backend/app/knowledge/policy_sheet.py
    根拠: 利用者 2026-12-04「local_only の文書の図表は手元の VLM なら読ませてよい。購入した規格は今までどおり」。"""
    calls: list = []
    _fake_vlm(monkeypatch, calls)
    _ingest(tmp_path, [_fused_page()], "standard", ai_use="local_only", name="lo.pdf")
    assert calls.count("table") == 1                                   # 買った本・未公開の特許などは手元の VLM へ渡る

    async def boom(*a, **k):
        raise AssertionError("画像を VLM へ渡した")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", boom)
    for q in ("standard", "high", "max"):
        r = _ingest(tmp_path, [_fused_page(), _clean_page()], q, ai_use="prohibited", name=f"p{q}.pdf")      # 購入した規格はどの段でも渡さない
        assert r["pdf"]["layout"]["vlm_tables"]["vlm"] is False


def test_vlm_ask_refuses_a_non_local_destination_and_marks_requests_local_only(monkeypatch):
    """目的: 手元でない宛先へは VLM を呼ばず、要求に local_only を付ける（外部・クラウド・RunPod へ落ちる道が無い）。
    対象: file:backend/app/knowledge/pdf_ingest.py
    根拠: 利用者 2026-12-04「クラウドの VLM・RunPod・OpenRouter へは渡さない」。"""
    """行き先の保証は vlm_ask の 1 か所: 手元のモデルでない宛先は断り（外部・クラウド・ノードのモデルは選べない）、要求には local_only を付ける。"""
    import app.addon_runtime.ai as addon_ai
    import app.models_mgmt.ai_gateway as gw

    class T:
        base_url = "http://127.0.0.1:1/v1"
        model = "m"
        gateway_managed = True

    sent = []

    async def resolve(cap):
        assert cap == "vision.analyze"
        return T()

    async def complete(target, request, job_request, require_provenance=False):
        sent.append(request)
        return "ok", None

    monkeypatch.setattr(gw, "resolve_ai_target", resolve)
    monkeypatch.setattr(addon_ai, "_complete_with_host_admission", complete)
    # 外部（検証できない宛先）: require_local_target が断る → 呼ばれず (None, "")
    def refuse(target):
        raise gw.AITargetUnavailable("外部")

    monkeypatch.setattr(gw, "require_local_target", refuse)
    assert asyncio.run(pdf_ingest.vlm_ask("p", b"\x89PNG")) == (None, "") and sent == []
    monkeypatch.setattr(gw, "require_local_target", lambda target: None)
    assert asyncio.run(pdf_ingest.vlm_ask("p", b"\x89PNG"))[0] == "ok"
    assert sent[0].local_only is True                                  # ゲートウェイの機密の印・実行直前の再検査の元


def test_the_only_door_to_the_vision_model_is_vlm_ask():
    """knowledge/ の中で vision.analyze を解決して画像を送る場所は pdf_ingest.vlm_ask だけ（行き先の保証が 1 か所に集まっている）。"""
    root = Path(pdf_ingest.__file__).parent
    hits = [str(p.relative_to(root)) for p in root.rglob("*.py") if re.search(r"""vision\.(?:analyze|table)["']""", p.read_text("utf-8"))]
    assert hits == ["pdf_ingest.py"], hits
    src = Path(pdf_ingest.__file__).read_text("utf-8")
    body = src[src.index("async def vlm_ask"):src.index("async def describe_page")]
    assert "require_local_target" in body and "local_only=True" in body


# ---------------------------------------------------------------- 断念した図表は画像で残す

def _table_block(ref):
    layout, figs = docview.load_layout(ref)
    return next(b for p in layout["pages"] for b in p["blocks"] if b["t"] == "table"), figs


def test_given_up_table_is_kept_as_an_image_with_reason_and_image_only_passage(tmp_path, monkeypatch, no_embed):
    """目的: 断念した表は枠の画像で残り、印と理由が付き、検索の断片は「画像のみ」になる。
    対象: file:backend/app/knowledge/reader/giveup.py
    根拠: 利用者 2026-12-04「グラフ、表の抽出を断念した場合は画像で保存する事」。"""
    r = _ingest(tmp_path, [_fused_page()], "fast")                    # 速い: 崩れた表は読み直さない → 断念
    ref = f"general:{r['doc_id']}"
    block, figs = _table_block(ref)
    g = block["giveup"]
    assert g["reason"] == "tier_fast" and g["label"] and g["image"] in figs
    assert store.blob_path(figs[g["image"]]).read_bytes()[:4] == b"RIFF"       # WebP の切り抜き（ページ全体ではない枠だけ）
    t = docview.tables(ref)[0]
    assert t["giveup"]["url"] and t["giveup"]["reason"] == "tier_fast"
    chunks = [c for c in _chunks() if c["locator"].get("id") == block["id"]]
    assert len(chunks) == 1 and "画像のみ" in chunks[0]["text"] and chunks[0]["locator"]["source"] == "image_only"
    assert "28.0 27.0" not in chunks[0]["text"] and "Table 5" in chunks[0]["text"]       # 崩れた行は索引に入れず、題名を入れる
    html = docview.page_html(ref, 1)
    assert "data-block=\"giveup\"" in html and "/api/v1/knowledge/assets/" in html


def _chunks():
    conn = store.connect("general")
    try:
        return [{"text": r["text"], "locator": json.loads(r["locator"] or "{}")} for r in conn.execute("SELECT text, locator FROM chunks")]
    finally:
        conn.close()


def test_successful_extraction_makes_no_image(tmp_path, monkeypatch, no_embed):
    calls: list = []
    _fake_vlm(monkeypatch, calls)
    r = _ingest(tmp_path, [_fused_page(), _clean_page()], "standard")
    layout, _ = docview.load_layout(f"general:{r['doc_id']}")
    assert not any(b.get("giveup") for p in layout["pages"] for b in p["blocks"])
    assert r["pdf"]["layout"]["vlm_tables"]["giveup_images"]["tables"] == 0


def test_prohibited_document_gives_up_without_the_vlm_but_keeps_the_image(tmp_path, monkeypatch, no_embed):
    """購入した規格でも本文を保存してよい文書なら画像は残す。VLM には渡さない。"""
    async def boom(*a, **k):
        raise AssertionError("画像を VLM へ渡した")

    monkeypatch.setattr(pdf_ingest, "vlm_ask", boom)
    r = _ingest(tmp_path, [_fused_page()], "standard", ai_use="prohibited")
    block, figs = _table_block(f"general:{r['doc_id']}")
    assert block["giveup"]["reason"] == "vlm_not_permitted" and block["giveup"]["image"] in figs


def test_given_up_graph_is_kept_as_an_image(tmp_path, monkeypatch, no_embed):
    async def none(*a, **k):
        return None

    monkeypatch.setattr(rg, "read_page", none)                           # 数値化に失敗
    r = _ingest(tmp_path, [_graph_page()], "standard")
    ref = f"general:{r['doc_id']}"
    layout, figs = docview.load_layout(ref)
    g = next(b for p in layout["pages"] for b in p["blocks"] if b["t"] == "graph")
    assert g["giveup"]["reason"] == "graph_uncalibrated" and g["giveup"]["image"] in figs and "vlm_graph" not in g
    assert docview.graphs(ref)[0]["giveup"]["url"]
    chunk = next(c for c in _chunks() if c["locator"].get("id") == g["id"])
    assert "画像のみ" in chunk["text"] and "FIGURE 3" in chunk["text"] or "Voltage" in chunk["text"]


def test_raising_the_tier_rereads_and_the_image_stays_as_a_version(tmp_path, monkeypatch, no_embed, run_knowledge_job):
    r = _ingest(tmp_path, [_fused_page()], "fast")
    ref = f"general:{r['doc_id']}"
    block, _ = _table_block(ref)
    # 個別の読み直し: 成功したら画像は版 v0（image_only）として残り、採ると表示と断片が抽出結果へ切り替わる
    calls: list = []
    _fake_vlm(monkeypatch, calls)
    got = asyncio.run(blocks.reextract(ref, block["id"], "vlm"))
    assert got["versions"][0]["method"] == "image_only" and got["new_version"] == "v1"
    blocks.adopt(ref, block["id"], "v1")
    t = docview.tables(ref)[0]
    assert "giveup" not in t and t["alt"]["rows"][3][1] == "2.0 V"
    chunk = next(c for c in _chunks() if c["locator"].get("id") == block["id"])
    assert "画像のみ" not in chunk["text"] and "2.0 V" in chunk["text"]
    blocks.revert(ref, block["id"])
    assert docview.tables(ref)[0]["giveup"]["url"]                      # 戻すと画像のみの表示に戻る
    # 段を上げた読み直し（Job）: 文書の段が低ければ対象になり、成功すれば断念は無くなる
    assert refresh.plan(("tables", "graphs"), quality="standard")["todo"] == 1
    assert refresh.plan(("tables", "graphs"))["todo"] == 0
    out = run_knowledge_job("knowledge.reader_refresh", lambda job: refresh.run_job(job, stages=("tables",), quality="standard"))
    assert out["done"] == 1 and out["quality"] == "standard"
    conn = store.connect("general")
    new_ref = f"general:{conn.execute('SELECT MAX(id) FROM documents').fetchone()[0]}"
    conn.close()
    layout, _ = docview.load_layout(new_ref)
    assert not any(b.get("giveup") for p in layout["pages"] for b in p["blocks"])


def test_quality_api_lists_tiers_and_saves_the_default(admin_client):
    r = admin_client.get("/api/v1/knowledge/ingest/quality")
    assert r.status_code == 200 and [t["name"] for t in r.json()["tiers"]] == ["fast", "standard", "high", "max"] and r.json()["default"] == "standard"
    assert admin_client.put("/api/v1/knowledge/ingest/quality", json={"default": "ultra"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put("/api/v1/knowledge/ingest/quality", json={"default": "high"}, headers=CSRF_HEADERS).json()["default"] == "high"
    try:
        assert admin_client.get("/api/v1/knowledge/ingest/quality").json()["default"] == "high"
    finally:
        admin_client.put("/api/v1/knowledge/ingest/quality", json={"default": "standard"}, headers=CSRF_HEADERS)


def test_region_png_keeps_pixels_and_uses_slow_compression_only_near_the_limit(monkeypatch):
    """目的: VLM へ渡す PNG を速い圧縮にしても画素は同じで、上限を超えそうなときは従来どおり最小化を試す。
    根拠: 2026-12-26 の計測で取り込みの約 1 割が optimize=True の圧縮だった。対象: file:backend/app/knowledge/pdf_tables.py"""
    import io
    import random

    from PIL import Image

    img = Image.frombytes("RGB", (64, 64), bytes(random.Random(0).choices(range(4), k=64 * 64 * 3)))
    seen = []
    real = Image.Image.save
    monkeypatch.setattr(Image.Image, "save", lambda self, fp, fmt=None, **k: seen.append(k) or real(self, fp, fmt, **k))
    fast = pdf_tables._png(img)
    assert seen == [{}] and Image.open(io.BytesIO(fast)).tobytes() == img.tobytes()
    seen.clear()
    monkeypatch.setattr(pdf_ingest, "MAX_IMAGE_BYTES", 10)
    small = pdf_tables._png(img)
    assert seen == [{}, {"optimize": True}] and Image.open(io.BytesIO(small)).tobytes() == img.tobytes()


@pytest.mark.parametrize("path,body", [
    ("reader/refresh", {"force": True, "stages": ["tables"], "quality": "standard"}),
    ("tables/refine", {"force": True}),
])
def test_reader_management_route_keeps_job_authority(path, body, admin_client, tmp_path, monkeypatch, no_embed):
    """目的・根拠: 管理画面の読み直しは進捗用の Job ラッパーを使っても本人の権限のまま実行されること。"""
    from app.jobs import service as jobs

    result = _ingest(tmp_path, [_fused_page()], "fast")
    ref = f"general:{result['doc_id']}"
    calls = []
    _fake_vlm(monkeypatch, calls)
    response = admin_client.post("/api/v1/knowledge/" + path, json={**body, "refs": [ref]}, headers=CSRF_HEADERS)
    assert response.status_code == 201, response.text
    job = jobs.get(response.json()["job_id"])

    async def finish():
        await asyncio.wait_for(job.task, 10)

    admin_client.portal.call(finish)
    assert job.status == "succeeded", job.error
    assert job.result["done"] == 1, job.result
    assert "table" in calls
