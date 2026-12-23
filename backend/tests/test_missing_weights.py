"""重みのファイルが消えた登録は、選択肢・auto・先読み・載せ替えから外れる（models_mgmt/weights.py）。

目的: 利用者がディスクを整理して重みを消しても、登録だけが残ると読み込みに失敗して通知が出る。
(1) 重みの有無の判定を weights.py の 1 か所にし、local_llm.list_instances が全ランタイムの登録へ印を付ける、
(2) 重みの無い登録は選択肢（llm_instances・/v1/models）・auto の候補・先読み・載せ替えに入れない、
(3) 名指しで呼ぶと載せようとせず理由つきの 409（503 にしない）、
(4) 通知は同じモデルで 1 回だけ（要求のたびに出さない）、
(5) ディスクそのものが見えない（未マウント）ときも使わないが、登録は消さず理由を分ける、ことを守る。
根拠: 2026-12-20 本番。Radiance の qwen3.8-27b-radiance の重みを整理で消したあと、swap_scheduler は
「先読みしません: 重みのファイルが見つかりません」と分かっていたのに 3 分後に読み込みを試み、スマホへ
「モデルを起動できませんでした」が出た。
対象: feature:models, file:backend/app/models_mgmt/weights.py, file:backend/app/models_mgmt/local_llm.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/swap_scheduler.py
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from app.models_mgmt import gateway, local_llm, swap_scheduler as ss, weights
from app.models_mgmt.swap_scheduler import ModelInfo, Settings, Snapshot, SwapScheduler


def _inst(alias, path, *, loaded=False, runtime="radiance"):
    return weights.annotate({"alias": alias, "runtime": runtime, "role": "llm", "model_path": str(path),
                             "loaded": loaded, "port": 9000, "base_url": "http://127.0.0.1:9000/v1"})


def test_state_missing_present_unknown_and_unreachable(tmp_path):
    present = tmp_path / "w.rad"
    present.write_bytes(b"x")
    assert weights.state(str(present)) == ""
    assert weights.state("") == ""                       # 登録に path が無い（初回に取得する等）は不明＝欠けと言わない
    assert weights.state("/nonexistent-root-xyz/a/b.rad") == weights.UNREACHABLE   # ディスクが見えない


def test_missing_vs_unreachable_are_distinguished():
    # 保存先の最上位（/usr）が見えていて中身がある → 重みが消えた。最上位そのものが無い → ディスクが見えない
    assert weights.state("/usr/share/nonexistent-weights/x.rad") == weights.MISSING
    item = weights.annotate({"model_path": "/nonexistent-root-xyz/x.rad"})
    assert item["weights_missing"] and item["weights_state"] == weights.UNREACHABLE
    assert "登録は消していません" in item["weights_reason"]
    gone = weights.annotate({"model_path": "/usr/share/nonexistent-weights/x.rad"})
    assert "登録を消すか" in gone["weights_reason"]


def test_usable_keeps_loaded_models(tmp_path):
    gone = _inst("a", tmp_path / "gone.rad")
    assert gone["weights_missing"] and not weights.usable(gone)
    assert weights.usable({**gone, "loaded": True})      # 動いているものは止めない
    assert weights.usable({"alias": "no-flag"})


def test_list_instances_annotates_every_runtime(tmp_path, monkeypatch):
    present = tmp_path / "ok.gguf"
    present.write_bytes(b"x")
    rows = {"llama.cpp": [{"alias": "L", "model_path": str(present), "role": "llm"}],
            "radiance": [{"alias": "R", "model_path": str(tmp_path / "gone.rad"), "role": "llm"}]}
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: rows["llama.cpp"])
    monkeypatch.setattr(local_llm, "_strata_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_maya_s_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_container_instances", lambda rt: rows["radiance"] if rt == "radiance" else [])
    monkeypatch.setattr(local_llm, "_reuse_enabled", lambda: False)
    by_alias = {i["alias"]: i for i in local_llm.list_instances()}
    assert by_alias["L"]["weights_missing"] is False
    assert by_alias["R"]["weights_missing"] is True
    # 選択肢（llm_instances）からは外れる。登録の画面用には include_missing で残る
    assert [i["alias"] for i in local_llm.llm_instances()] == ["L"]
    assert {i["alias"] for i in local_llm.llm_instances(include_missing=True)} == {"L", "R"}


def _patch_instances(monkeypatch, items):
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [dict(i) for i in items])
    monkeypatch.setattr(local_llm, "find", lambda alias: next((dict(i) for i in items if i["alias"] == alias), None))
    monkeypatch.setattr(gateway, "_selected_runtime", lambda: "radiance")


def test_auto_skips_missing_weights_and_named_call_is_409_with_one_notice(tmp_path, monkeypatch):
    ok = tmp_path / "ok.rad"
    ok.write_bytes(b"x")
    items = [_inst("gone", tmp_path / "gone.rad"), _inst("fine", ok)]
    _patch_instances(monkeypatch, items)
    sent = []
    from app.alerts import events
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: sent.append(kw))
    # auto は重みのある方へ（先頭が重み無しでも）
    assert gateway.resolve_instance("auto")["alias"] == "fine"
    # 名指しは理由つきの 409
    with pytest.raises(HTTPException) as err:
        gateway.resolve_instance("gone")
    assert err.value.status_code == 409 and "重みのファイルがありません" in err.value.detail
    assert [m["title"] for m in sent] == ["モデルの重みのファイルがありません"]
    assert sent[0]["cooldown"] >= 86400 and sent[0]["tag"] == "model-weights-missing-gone"
    # 全部重み無しなら auto は 404（載せようとして失敗しない）
    _patch_instances(monkeypatch, [_inst("gone", tmp_path / "gone.rad")])
    with pytest.raises(HTTPException) as none:
        gateway.resolve_instance("auto")
    assert none.value.status_code == 404


def test_load_failed_notice_is_replaced_by_weights_notice(tmp_path, monkeypatch):
    items = [_inst("gone", tmp_path / "gone.rad")]
    _patch_instances(monkeypatch, items)
    sent = []
    from app.alerts import events
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: sent.append(kw))
    gateway._announce_load_failed("gone")
    assert all(m["title"] != "モデルを起動できませんでした" for m in sent) and len(sent) == 1


def test_prefetch_skips_missing_weights(tmp_path):
    files, size, why = ss.plan_prefetch(str(tmp_path / "gone.rad"), 10**12)
    assert files == [] and size == 0 and "見つかりません" in why
    info = ModelInfo("gone", "radiance", model_path=str(tmp_path / "gone.rad"), weights_missing=True)

    async def scenario():
        sched = SwapScheduler(snapshot=lambda: Snapshot({}), loader=lambda a: asyncio.sleep(0),
                              settings=lambda: Settings(prefetch=True))
        sched._maybe_prefetch(info, Settings(prefetch=True))
        assert sched._prefetch_task is None and info.alias not in sched._prefetch_tried
    asyncio.run(scenario())


def test_waiting_ticket_for_missing_weights_gets_409_and_no_swap():
    """待っている間に重みが消えた（または消えていた）モデルは、載せ替えを始めず 409 で返す。"""
    swaps = []

    async def loader(alias):
        swaps.append(alias)

    models = {"A": ModelInfo("A", "strata", loaded=True),
              "G": ModelInfo("G", "radiance", weights_missing=True)}

    async def scenario():
        sched = SwapScheduler(snapshot=lambda: Snapshot(models, True), loader=loader, poll_seconds=0.02,
                              settings=lambda: Settings(prefetch=False))
        with pytest.raises(HTTPException) as err:
            await sched.acquire("G")
        assert err.value.status_code == 409
        assert swaps == []
    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_start_and_ensure_ready_refuse_missing_weights(tmp_path, monkeypatch):
    items = [_inst("gone", tmp_path / "gone.rad")]
    monkeypatch.setattr(local_llm, "find", lambda alias: dict(items[0]) if alias == "gone" else None)
    ok, detail = local_llm.start_instance("gone")
    assert not ok and "重みのファイルがありません" in detail
    assert asyncio.run(local_llm.ensure_ready("gone")) is False
