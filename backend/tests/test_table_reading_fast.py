"""表の読み取りを速く正確にする（2026-12-04 文書専用 VLM の実測 ~/ControlDeck-評価/2026-12-04-文書専用VLMの実測.md の実装）。

目的と根拠（利用者 2026-12-04「Knowledge の PDF・本の取り込みで、表の読み取りを速く正確にする」）:
- 並列: 1 冊の中で表の VLM の読みを同時 N 本で投げる（実測: 4〜8 本で頭打ち）。順序と結果の対応を崩さず、1 件の失敗は 1 件だけ記録して続ける。
- 標準の段の構造の確かめ: 機械の抽出は文字は正確だが行列が崩れる（高信頼 10 表で 3/10）。崩れた印のある表だけ VLM へ回し、崩れていない表は機械のまま。
- 表専用 VLM の送り先: 登録があれば vision.table（MinerU2.5・OTSL）→ 無い・落ちているときは今の vision.analyze。道は pdf_ingest.vlm_ask の 1 本のまま
  （手元の検査 require_local_target と local_only=True は表専用の宛先にも同じ）。登録の起動引数は実測の構成（SDPA の回避・video:0・最大 16 系列）。
- GPU の専有: 調停役の中で常駐 LLM を降ろし、専有の間は他の要求が載せ直さず、最長時間・中断のどちらでも必ず戻す。既定は使わない。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.knowledge import pdf_ingest, pdf_tables
from app.knowledge.reader import exclusive, tables as reader_tables, tiers
from app.models_mgmt import ai_gateway as gw
from app.models_mgmt import resource_provider
from app.models_mgmt import sly_radiance as sly
from tests.machine import linux_only


# ---------------------------------------------------------------- 並列


def _fused_block(i: int) -> dict:
    """1 セルに行が詰まった表（merged_cells。機械の読みは基準に届かず VLM へ回る）。"""
    return {"t": "table", "id": f"t{i}", "bbox": [0, 0, 100, 100], "cell_lines": 40,
            "rows": [["Parameter", "Limit"], [f"V {i} 28.0 27.0 29.0 30.5 26.0", "1 2 3 4 5"], ["Ripple", "2.0 V"]]}


def _pages(count: int) -> tuple[list[dict], dict[int, str]]:
    pages = [{"n": n, "w": 600, "h": 800, "method": "text", "blocks": [_fused_block(n)]} for n in range(1, count + 1)]
    return pages, {n: f"page {n} Parameter Limit Ripple V" for n in range(1, count + 1)}


def _vlm_table(page: int) -> dict:
    rows = [["Parameter", "Limit"], [f"row{page}", "1"], ["Ripple", "2.0 V"]]
    return {"title": "", "header_rows": 1, "rows": rows, "source": "vlm", "model": "fake", "page": page, "bbox": None, "dpi": 200,
            "cells": 6, "unconfirmed": [], "warnings": []}


def _refine(pages, texts, concurrency, **kw):
    return asyncio.run(pdf_tables.refine_pages(Path("/nonexistent.pdf"), pages, texts, budget=100, vlm_ok=True, concurrency=concurrency, **kw))


def test_vlm_reads_run_concurrently_up_to_the_setting_and_keep_page_pairing(monkeypatch):
    """目的: 同時 N 本まで並び、結果は読んだページの表へ対応する（順序を崩さない）。根拠: 実測で同時 4〜8 本まで処理量が伸びる。"""
    state = {"now": 0, "max": 0}

    async def fake_read(pdf_path, page, bbox, page_text, job=None, orig_rows=None, note=None):
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.05)
        state["now"] -= 1
        return [_vlm_table(page)]

    monkeypatch.setattr(pdf_tables, "read_table", fake_read)
    pages, texts = _pages(8)
    stat = _refine(pages, texts, 3)
    assert state["max"] == 3 and stat["concurrency"] == 3
    assert stat["tables"] == 8 and stat["errors"] == 0
    for entry in pages:                                    # ページごとの結果が、そのページの表に付いている
        assert entry["blocks"][0]["vlm"]["rows"][1][0] == f"row{entry['n']}"
    state["max"] = 0
    pages, texts = _pages(4)
    _refine(pages, texts, 1)
    assert state["max"] == 1                               # 1 なら今までどおり順に


def test_one_failed_read_is_recorded_and_the_rest_continue(monkeypatch):
    """目的: 1 件の失敗・中断は 1 件だけ記録し、全体は止めない。"""
    real_select = reader_tables.select

    async def flaky(pdf_path, page, bbox, block, entry, text, **kw):
        if page == 3:
            raise RuntimeError("boom")
        return await real_select(pdf_path, page, bbox, block, entry, text, **kw)

    async def fake_read(pdf_path, page, bbox, page_text, job=None, orig_rows=None, note=None):
        await asyncio.sleep(0.01)
        return [_vlm_table(page)]

    monkeypatch.setattr(pdf_tables, "read_table", fake_read)
    monkeypatch.setattr(reader_tables, "select", flaky)
    pages, texts = _pages(5)
    stat = _refine(pages, texts, 4)
    assert stat["errors"] == 1 and stat["tables"] == 4 and stat["giveup"] == 1
    assert pages[2]["blocks"][0]["giveup"]["reason"] == "read_error"
    assert all(pages[i]["blocks"][0].get("vlm") for i in (0, 1, 3, 4))


def test_cancelling_the_whole_refine_cancels_pending_reads(monkeypatch):
    started = []

    async def slow(pdf_path, page, bbox, page_text, job=None, orig_rows=None, note=None):
        started.append(page)
        await asyncio.sleep(30)
        return [_vlm_table(page)]

    monkeypatch.setattr(pdf_tables, "read_table", slow)
    pages, texts = _pages(6)

    async def go():
        task = asyncio.create_task(pdf_tables.refine_pages(Path("/x.pdf"), pages, texts, budget=100, vlm_ok=True, concurrency=2))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(go()) == [] and started[:2] == [1, 2] and 4 not in started          # 先読みの読みが残らない（同時数を超えて始めない）


def test_concurrency_setting_defaults_and_clamps(monkeypatch):
    monkeypatch.delenv("CONTROL_DECK_PDF_VLM_CONCURRENCY", raising=False)
    assert tiers.vlm_concurrency() == 4 and tiers.vlm_concurrency(True) == 8
    tiers.update_settings({"vlm_concurrency": 99, "exclusive_concurrency": 0, "table_vlm": False})
    try:
        assert tiers.vlm_concurrency() == 16 and tiers.vlm_concurrency(True) == 1 and not tiers.table_vlm_enabled()
        tiers.set_default("fast")
        assert tiers.vlm_concurrency() == 16                        # 既定の段を変えても他の設定は消えない
    finally:
        tiers.update_settings({"vlm_concurrency": 4, "exclusive_concurrency": 8, "table_vlm": True})
        tiers.set_default("standard")


# ---------------------------------------------------------------- 標準の段の構造の確かめ


def test_structure_issues_flag_split_columns_and_text_mismatch_but_not_clean_tables():
    clean = [["Name", "Value"], ["Alpha", "10"], ["Beta", "20"], ["Gamma", "30"]]
    text = "Name Value Alpha 10 Beta 20 Gamma 30"
    assert pdf_tables.structure_issues(clean, text) == []
    # 4 列の表が 12 列に割れた（810H p81 型）: 行の大半がほとんど空
    split = [["Test", "", "", "", "", "", "", "", "", "", "", "Limit"], ["A", "", "", "", "", "", "", "", "", "", "", "1"],
             ["B", "", "", "", "", "", "", "", "", "", "", "2"], ["C", "", "", "", "", "", "", "", "", "", "", "3"]]
    assert "split_columns" in pdf_tables.structure_issues(split, "Test Limit A B C 1 2 3")
    # 文字が結合・分割して、セルがページの文字に出ない
    broken = [["Param eter", "Li mit"], ["Al pha", "1 0"], ["Be ta", "2 0"], ["Gam ma", "3 0"]]
    assert "text_mismatch" in pdf_tables.structure_issues(broken, text)
    assert "text_mismatch" not in pdf_tables.structure_issues(broken, "")        # 文字層が無いときは見ない


def test_only_flagged_tables_are_targets_in_the_standard_tier():
    clean = {"t": "table", "id": "c", "bbox": [0, 0, 1, 1], "rows": [["Name", "Value"], ["Alpha", "10"], ["Beta", "20"], ["Gamma", "30"]]}
    entry = {"n": 1, "blocks": [clean, _fused_block(1)], "method": "text"}
    targets, _ = pdf_tables._targets(entry, "Name Value Alpha 10 Beta 20 Gamma 30 Parameter Limit Ripple", all_tables=False)
    assert [b["id"] for b, _ in targets] == ["t1"]                   # 崩れていない表は機械のまま
    targets, _ = pdf_tables._targets(entry, "x", all_tables=True)
    assert len(targets) == 2                                          # 高品質以上は全件


# ---------------------------------------------------------------- 表専用 VLM の読み・送り先


OTSL = ("<otsl><ched>Parameter<ched>Limit<nl><fcel>Alpha<fcel>10<nl><fcel>Beta<ecel><nl><fcel>Span<lcel><nl></otsl><|im_end|>")


def test_parse_otsl_rows_and_merged_cells():
    got = pdf_tables.parse_otsl(OTSL)
    assert got and got[0]["rows"] == [["Parameter", "Limit"], ["Alpha", "10"], ["Beta", ""], ["Span", ""]]
    assert pdf_tables.parse_otsl('{"rows": [["a", "b"], ["c", "d"]]}') == []     # JSON は OTSL ではない（JSON の読みへ回る）


def test_read_table_reads_otsl_from_the_table_model(monkeypatch):
    seen = {}

    async def ask(prompt, png, job=None, *, max_tokens=2048, role="general", role_prompt=None):
        seen.update(role=role, role_prompt=role_prompt)
        return OTSL, "mineru2.5"

    monkeypatch.setattr(pdf_ingest, "vlm_ask", ask)
    monkeypatch.setattr(pdf_tables, "render_region_async", lambda *a: asyncio.sleep(0, result=b"png"))
    out = asyncio.run(pdf_tables.read_table(Path("/x.pdf"), 1, None, "Parameter Limit Alpha 10 Beta Span", None))
    assert seen == {"role": "table", "role_prompt": pdf_tables.TABLE_OTSL_PROMPT}
    assert out and out[0]["model"] == "mineru2.5" and out[0]["rows"][1] == ["Alpha", "10"] and out[0]["source"] == "vlm"


class _Target:
    def __init__(self, model):
        self.base_url, self.model, self.gateway_managed = "http://127.0.0.1:1/v1", model, True


@pytest.fixture
def door(monkeypatch):
    """vlm_ask の外側（解決・手元の検査・実行）を模擬する。呼ばれた (宛先, 要求) を残す。"""
    import app.addon_runtime.ai as addon_ai

    state = {"table": True, "table_fails": False, "local_ok": True, "sent": []}

    async def resolve(cap):
        if cap == "vision.table":
            if not state["table"]:
                raise gw.AITargetUnavailable("none")
            return _Target("mineru")
        return _Target("qwen")

    def require_local(target):
        if not state["local_ok"] and target.model == "mineru":
            raise gw.AITargetUnavailable("not local")

    async def complete(target, request, job_request, require_provenance=False):
        state["sent"].append((target.model, request))
        if target.model == "mineru" and state["table_fails"]:
            raise RuntimeError("down")
        return ("T" if target.model == "mineru" else "Q"), None

    monkeypatch.setattr(gw, "resolve_ai_target", resolve)
    monkeypatch.setattr(gw, "require_local_target", require_local)
    monkeypatch.setattr(addon_ai, "_complete_with_host_admission", complete)
    return state


def test_vlm_ask_table_role_prefers_the_table_model_and_falls_back(door):
    ask = lambda **kw: asyncio.run(pdf_ingest.vlm_ask("GENERAL", b"\x89PNG", role="table", role_prompt="OTSL", **kw))   # noqa: E731
    assert ask() == ("T", "mineru")
    model, request = door["sent"][-1]
    assert request.local_only is True and request.extra_body == {"skip_special_tokens": False}
    assert request.messages[0]["content"][0]["text"] == "OTSL"
    door["table"] = False                                           # 登録が無い → 今の vision
    assert ask() == ("Q", "qwen")
    assert door["sent"][-1][1].extra_body is None and door["sent"][-1][1].messages[0]["content"][0]["text"] == "GENERAL"
    door.update(table=True, table_fails=True)                       # 落ちている → 今の vision へ戻る
    assert ask() == ("Q", "qwen")
    door.update(table_fails=False, local_ok=False)                  # 手元の検査を通らない表専用の宛先へは送らない
    n = len(door["sent"])
    assert ask() == ("Q", "qwen") and all(m == "qwen" for m, _ in door["sent"][n:])
    door.update(local_ok=True)
    tiers.update_settings({"table_vlm": False})                      # 設定で切れる
    try:
        assert ask() == ("Q", "qwen")
    finally:
        tiers.update_settings({"table_vlm": True})
    assert asyncio.run(pdf_ingest.vlm_ask("GENERAL", b"\x89PNG"))[1] == "qwen"      # 役割の無い呼び出し（グラフなど）は今のまま


def test_table_target_selection(monkeypatch):
    from app.models_mgmt import local_llm

    rows = [{"alias": "paddle", "runtime": "sly-radiance", "role": "llm", "doc_vlm": "table", "loaded": False, "base_url": "http://127.0.0.1:8201/v1"},
            {"alias": "mineru", "runtime": "sly-radiance", "role": "llm", "doc_vlm": "table", "loaded": True, "base_url": "http://127.0.0.1:8202/v1"},
            {"alias": "chat", "runtime": "sly-radiance", "role": "llm", "doc_vlm": "", "loaded": True, "base_url": "http://127.0.0.1:8203/v1"}]
    monkeypatch.setattr(sly, "installed", lambda: True)
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: rows)
    monkeypatch.setattr(gw, "_upstream", lambda: "")
    assert gw._table_target().model == "mineru"                      # 起動中を優先
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [rows[2]])
    with pytest.raises(gw.AITargetUnavailable):
        gw._table_target()                                           # 登録が無い → 呼ぶ側が vision.analyze へ戻る
    monkeypatch.setattr(gw, "_upstream", lambda: "http://x")
    with pytest.raises(gw.AITargetUnavailable):
        gw._table_target()


def test_doc_vlm_is_a_local_target_but_never_a_general_chat_or_vision_target(monkeypatch, tmp_path):
    from app.models_mgmt import local_llm

    folder = tmp_path / "MinerU2.5"
    folder.mkdir()
    row = {"alias": "mineru", "runtime": "sly-radiance", "role": "llm", "doc_vlm": "table", "model_path": str(folder),
           "base_url": "http://127.0.0.1:8202/v1", "loaded": True}
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [row])
    monkeypatch.setattr(gw, "_upstream", lambda: "")
    from app.models_mgmt import gateway, nodes

    monkeypatch.setattr(gateway, "is_gateway_url", lambda url: False)
    gw.require_local_target(gw.AITarget(base_url=row["base_url"], model="mineru", gateway_managed=True))      # 例外なく通る
    with pytest.raises(gw.AITargetUnavailable):
        gw.require_local_target(gw.AITarget(base_url=row["base_url"], model="mineru", gateway_managed=False))   # 管理外は断る
    monkeypatch.setattr(sly, "installed", lambda: True)
    monkeypatch.setattr(sly, "list_instances", lambda: [row])
    with pytest.raises(gw.AITargetUnavailable):
        gw._sly_radiance_target("text.generate")                     # 文書専用は一般の文章生成の宛先にならない


# ---------------------------------------------------------------- 表専用 VLM の登録（Sly-Radiance の doc_vlm）


@pytest.fixture
def managed(monkeypatch, tmp_path):
    from app.files import service as files
    from app.models_mgmt import local_llm, runtime_policy, strata_catalog

    monkeypatch.setattr(sly, "root", lambda: tmp_path / "sly")
    monkeypatch.setattr(sly, "installed", lambda: True)
    monkeypatch.setattr(sly, "_running", lambda alias: False)
    model = tmp_path / "MinerU2.5-2509-1.2B"
    model.mkdir()
    (model / "config.json").write_text("{}")
    # 登録時の実際の検査を通すため、test_sly_radiance と同じ最小の U8 テンソルを使う。
    header = b'{"sample":{"dtype":"U8","shape":[1],"data_offsets":[0,1]}}'
    header += b" " * (-len(header) % 8)
    (model / "model.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + bytes(1))
    monkeypatch.setattr(files, "resolve", lambda value: Path(value))
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: "")
    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (64.0, 32.0))
    monkeypatch.setattr(runtime_policy, "vram_margin_mib", lambda: 3072)
    return model


@linux_only("AMD の GPU 用のエンジン")
def test_doc_vlm_registration_and_launch_arguments_follow_the_measured_setup(managed):
    row = sly.save_instance("mineru", model_path=str(managed), port=8202, context=16384, max_num_seqs=16,
                            gpu_memory_utilization=0.5, doc_vlm="table")
    assert row["doc_vlm"] == "table" and row["role"] == "llm" and row["n_parallel"] == 16
    args = sly.launch_args("mineru", sly._read()["mineru"])
    assert args[0].endswith("podman") or "podman" in args[0]
    assert args[args.index("--entrypoint") + 1] == "/opt/vllm/bin/vllm"
    tail = args[args.index(sly._image_ref()) + 1:]
    assert tail[0] == "serve" and tail[1] == "/models/MinerU2.5-2509-1.2B"
    assert tail[tail.index("--host") + 1] == "127.0.0.1"                              # loopback だけ
    assert tail[tail.index("--max-num-seqs") + 1] == "16" and "--enforce-eager" in tail and "--trust-remote-code" in tail
    assert tail[tail.index("--limit-mm-per-prompt") + 1] == '{"image":1,"video":0}'
    assert float(tail[tail.index("--gpu-memory-utilization") + 1]) == 0.5
    env = {args[i + 1].split("=")[0]: args[i + 1].split("=", 1)[1] for i, a in enumerate(args) if a == "-e"}
    assert env["PYTHONPATH"] == "/sitecustom" and "RADIANCE_MXFP4" not in env and "R4D_KV" not in "".join(env)
    assert any(a.endswith(":/sitecustom:ro") for a in args)
    assert "--speculative-config.method" not in tail and "--kv-cache-dtype" not in tail         # 会話用の引数は付かない


@linux_only("AMD の GPU 用のエンジン")
def test_doc_vlm_start_writes_the_sdpa_workaround(managed, monkeypatch):
    sly.save_instance("mineru", model_path=str(managed), port=8202, context=16384, gpu_memory_utilization=0.5, doc_vlm="table")
    started = {}
    monkeypatch.setattr(container_runtime_module(), "start_unit", lambda unit, log, argv, label: (started.update(argv=argv) or (True, "")))
    from app.models_mgmt import large_model_lifecycle

    monkeypatch.setattr(large_model_lifecycle, "mark_used", lambda *a: None)
    monkeypatch.setattr(large_model_lifecycle, "follow_selection", lambda *a: None)
    assert sly.start_instance("mineru") == (True, "")
    text = (sly._sitecustom_dir() / "sitecustomize.py").read_text()
    assert "enable_flash_sdp(False)" in text and "enable_mem_efficient_sdp(False)" in text
    assert started["argv"]


def container_runtime_module():
    from app.models_mgmt import container_runtime

    return container_runtime


def test_doc_vlm_registration_limits_and_chat_registrations_unchanged(managed):
    for patch in (dict(max_num_seqs=17), dict(gpu_memory_utilization=0.2), dict(gpu_memory_utilization=0.95), dict(context=2048),
                  dict(doc_vlm="ocr")):
        with pytest.raises(sly.SlyRadianceError):
            sly.save_instance("x", model_path=str(managed), port=8210, **{"doc_vlm": "table", **patch})
    with pytest.raises(sly.SlyRadianceError):                          # 会話用の上限（8 系列・0.50）は今のまま
        sly.save_instance("c1", model_path=str(managed), port=8211, max_num_seqs=9)
    with pytest.raises(sly.SlyRadianceError):
        sly.save_instance("c2", model_path=str(managed), port=8212, gpu_memory_utilization=0.4)


@linux_only("AMD の GPU 用のエンジン")
def test_exclusive_overrides_apply_only_while_set(managed):
    sly.save_instance("mineru", model_path=str(managed), port=8202, context=16384, max_num_seqs=16, gpu_memory_utilization=0.5, doc_vlm="table")
    cfg = sly._read()["mineru"]
    sly.set_overrides("mineru", {"gpu_memory_utilization": 0.85, "max_num_seqs": 32})
    try:
        tail = sly.serve_args("mineru", cfg)
        assert tail[tail.index("--max-num-seqs") + 1] == "32" and float(tail[tail.index("--gpu-memory-utilization") + 1]) == 0.85
    finally:
        sly.set_overrides("mineru", None)
    tail = sly.serve_args("mineru", cfg)
    assert tail[tail.index("--max-num-seqs") + 1] == "16"


# ---------------------------------------------------------------- GPU の専有（調停役の内側）


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def prov(monkeypatch):
    from app.resources.devices import DeviceCollection
    from app.resources.telemetry import ResourceTelemetry

    clock = _Clock()
    value = resource_provider.LocalLlmCapacityProvider(DeviceCollection(), ResourceTelemetry(), clock=clock)
    value.clock = clock
    value.log = []

    async def release_on_request(*, include_helpers=False, hold_new=False, lend_to="", large=True):
        value.log.append(("released", lend_to))
        value._lent, value._lent_since = [("strata", "chat-llm")], clock()      # 降ろした LLM を覚える（戻すとき載せ直す）
        return True, "released", 1

    async def restore(alias):
        value.log.append(("restored", alias))

    monkeypatch.setattr(value, "release_on_request", release_on_request)
    monkeypatch.setattr(value, "_restore", restore)
    from app.resources import addon_provider

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(addon_provider.provider, "step_aside", noop)
    return value


def test_exclusive_blocks_other_requests_but_not_the_owner_and_always_returns(prov):
    released = []

    async def on_release():
        released.append(1)

    async def go():
        ok, reason, token = await prov.begin_exclusive("bulk", 600, on_release)
        assert ok and reason == "released" and prov.exclusive_active()
        assert prov.lending()                                       # 他の要求は専有の間は待たされる（載せ直さない）
        marker = resource_provider.EXCLUSIVE_CALLER.set(token)
        try:
            assert not prov.lending()                               # 持ち主の流れは通る（表専用 VLM を載せて使う）
            await asyncio.wait_for(prov.enter_request(), 1)
            await prov.leave_request()
        finally:
            resource_provider.EXCLUSIVE_CALLER.reset(marker)
        waiter = asyncio.create_task(prov.enter_request())
        await asyncio.sleep(0.1)
        assert not waiter.done()                                    # 他の要求は専有が終わるまで入れない
        assert await prov.end_exclusive(token)
        await asyncio.wait_for(waiter, 5)
        assert not await prov.end_exclusive(token)                  # 二重に終えても無害
        return token

    asyncio.run(go())
    assert released == [1] and ("restored", "chat-llm") in prov.log and not prov.exclusive_active()


def test_exclusive_refuses_when_nothing_can_be_released_and_never_nests(prov, monkeypatch):
    async def refuse(**kw):
        return False, "clients_connected", 0

    monkeypatch.setattr(prov, "release_on_request", refuse)
    assert asyncio.run(prov.begin_exclusive("bulk", 600)) == (False, "clients_connected", "")
    assert not prov.exclusive_active()


def test_exclusive_watchdog_returns_after_the_max_seconds(prov):
    released = []

    async def on_release():
        released.append(1)

    async def go():
        ok, _, token = await prov.begin_exclusive("bulk", 120, on_release)
        await prov.lending_tick()
        assert prov.exclusive_active() and not released             # まだ最長時間の内
        prov.clock.t += 121
        await prov.lending_tick()                                   # 最長時間を過ぎた → 見回りが必ず戻す
        return ok

    assert asyncio.run(go()) and released == [1] and not prov.exclusive_active() and ("restored", "chat-llm") in prov.log


def test_exclusive_hold_context_restores_on_cancel_and_is_off_by_default(prov, monkeypatch):
    from app.models_mgmt import local_llm

    monkeypatch.setattr(resource_provider, "provider", lambda: prov)
    monkeypatch.setattr(exclusive, "table_vlm_alias", lambda: "mineru")
    monkeypatch.setattr(sly, "stop_instance", lambda alias: (True, ""))
    monkeypatch.setattr(local_llm, "invalidate_instances", lambda: None)

    async def off():
        async with exclusive.hold(False) as ex:
            return ex

    assert asyncio.run(off())["active"] is False and prov.log == []          # 既定は使わない

    async def cancelled():
        async def body():
            async with exclusive.hold(True) as ex:
                assert ex["active"] and exclusive.concurrency() == 8 and sly._OVERRIDES["mineru"]["gpu_memory_utilization"] == 0.85
                await asyncio.sleep(30)

        task = asyncio.create_task(body())
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled())
    assert ("restored", "chat-llm") in prov.log and not prov.exclusive_active() and "mineru" not in sly._OVERRIDES
    assert exclusive.concurrency() == 4                                       # 専有の外では通常の同時数


def test_exclusive_is_skipped_without_a_registered_table_vlm(prov, monkeypatch):
    monkeypatch.setattr(resource_provider, "provider", lambda: prov)
    monkeypatch.setattr(exclusive, "table_vlm_alias", lambda: "")

    async def go():
        async with exclusive.hold(True) as ex:
            return ex

    ex = asyncio.run(go())
    assert ex["active"] is False and ex["reason"] == "no_table_vlm" and prov.log == []     # 載せるものが無ければ LLM を降ろさない


# ---------------------------------------------------------------- 描画のプロセス


def test_render_in_a_process_pool_matches_the_thread_result(tmp_path, monkeypatch):
    pytest.importorskip("pypdfium2")
    from tests.test_docextract import _pdf, _text

    path = tmp_path / "t.pdf"
    path.write_bytes(_pdf([_text(60, 700, 14, "Hello table")]))
    expected = pdf_tables.render_region(path, 1, [40, 60, 300, 120])
    monkeypatch.setenv("CONTROL_DECK_RENDER_WORKERS", "1")
    try:
        got = asyncio.run(pdf_tables.render_region_async(path, 1, [40, 60, 300, 120]))
    finally:
        pdf_tables.shutdown_render_pool()
    assert got == expected and got.startswith(b"\x89PNG")
