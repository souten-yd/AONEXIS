"""Models の目録の点検（2026-12-12）で足した直しの試験。

Maya の probe が 1 回の目録で 1 回だけ・キャッシュされること、取れない Maya の行が押す前に分かること、
Strata の手の表の判定が必要メモリで 1 か所に決まること、出典と確認日が行に出ること。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models_mgmt import maya_s, model_fit, runtime_catalog as rc
from app.platforms.linux import LinuxPlatform

FIX = Path(__file__).parent / "fixtures"
RAM, VRAM = 91.8, 31.9


def _fixture() -> dict:
    return json.loads((FIX / "maya-catalog-1.1.84.json").read_text())


def _quant(**kw) -> dict:
    base = {"family": "glm", "setup_id": "x-maya", "tier": "Maya-X", "quant": "Q", "size_gb": 50.0, "memory_gb": 50,
            "repo": "owner/Repo", "model": "GLM-5.3-Flash", "blockers": [], "registered": "", "folder_name": ""}
    return {**base, **kw}


@pytest.fixture
def maya(monkeypatch):
    """Maya の probe を数える偽物に差し替える（本物の subprocess は走らせない）。"""
    state = {"calls": 0, "data": _fixture()}

    def fake_catalog(folder=""):
        state["calls"] += 1
        return state["data"]

    maya_s.clear_catalog_cache()
    monkeypatch.setattr(maya_s, "installed", lambda: True)
    monkeypatch.setattr(maya_s, "catalog", fake_catalog)
    yield state
    maya_s.clear_catalog_cache()


def _entries(maya_state, quants, memory=None):
    maya_state["data"] = {"memory": memory or {"ram_gb": 60.0, "vram_gb": 30.0}, "quants": quants}
    maya_s.clear_catalog_cache()
    return {e.id: e for e in rc._maya_entries()}


def test_maya_row_shape_comes_from_probe(maya):
    """目的: Maya の行が probe の値（repo・大きさ・必要メモリ・登録済み・出典）をそのまま持つこと。

    根拠: 点検 A9。_maya_entries を直接見る試験が無かった。推測の値を足さない（checked は不明なので None）。
    """
    rows = {e.id: e for e in rc._maya_entries()}
    row = rows["glm-maya-m"]
    assert (row.repo, row.size_gib, row.memory_gib, row.acquire, row.supported) == (
        "peasantsmith/GLM-5.3-Flash-Maya-GGUF", 116.0, 116.0, "maya", True)
    assert "deepseek-maya-xs" not in rows  # 1017 は登録済みでも新規追加に出さない
    assert next(q for q in maya_s.catalog()["quants"] if q["setup_id"] == "deepseek-maya-xs")["registered"] == "maya-deepseek-xs"
    api = row.api_row("fits")
    assert api["source_url"] == "https://huggingface.co/peasantsmith/GLM-5.3-Flash-Maya-GGUF"
    assert api["checked"] is None


def test_maya_fit_boundary_is_capacity_minus_headroom(maya, monkeypatch):
    """目的: 「載る」の境界が RAM＋VRAM−8GB（以下が載る・超えると遅い）であること。

    根拠: Maya は使うエキスパートを GPU と RAM に置き、足りない分を SSD から読む（超えても動くが遅い）。
    """
    monkeypatch.setattr(model_fit, "host", LinuxPlatform())       # GPU と RAM が別の機械
    cap = 60.0 + 30.0 - rc.MAYA_HEADROOM_GB
    rows = _entries(maya, [_quant(setup_id="a", memory_gb=cap), _quant(setup_id="b", memory_gb=cap + 1),
                           _quant(setup_id="c", memory_gb=None)])
    assert (rows["a"].fit, rows["b"].fit, rows["c"].fit) == ("fits", "slow", "unknown")


def test_maya_rows_that_cannot_be_fetched_say_why_before_pressing(maya):
    """目的: 複数 repo・error・blockers・未公開の行が supported=False と日本語の理由で出ること。

    根拠: maya_s.py の取得の拒否（multi_repo・error・blockers）と同じ条件。押してから失敗させない。
    error の行を「まだ公開されていません」と誤表示しない。
    """
    rows = _entries(maya, [
        _quant(setup_id="multi", multi_repo=["a/x", "b/y"]),
        _quant(setup_id="err", error="boom", size_gb=0),
        _quant(setup_id="block", blockers=["tokenizers が必要です"]),
        _quant(setup_id="unpub", published=False, size_gb=0),
        _quant(setup_id="ok"),
    ])
    assert not rows["multi"].supported and "複数の repo" in rows["multi"].reason
    assert not rows["err"].supported and "公開" not in rows["err"].reason and rows["err"].reason
    assert not rows["block"].supported and "tokenizers" in rows["block"].reason
    assert not rows["unpub"].supported and "公開されていません" in rows["unpub"].reason
    assert rows["ok"].supported and rows["ok"].reason == ""
    variant = {v["id"]: v for m in rc.models_for("maya", RAM, VRAM, list(rows.values())) for v in m["variants"]}
    assert variant["multi"]["acquire"] == "none" and "複数の repo" in variant["multi"]["reason"]


def test_maya_probe_is_cached_and_dropped_after_registry_change(maya):
    """目的: 2 回目の目録では probe を呼ばず、登録の変更（_save_registry）のあとは呼ぶこと。

    根拠: probe は subprocess で最大 180 秒。画面を開くたびに走らせない（Strata の strata_live と同じ 6 時間）。
    """
    maya_s.clear_catalog_cache()
    rc._maya_entries()
    rc._maya_entries()
    assert maya["calls"] == 1
    maya_s.clear_catalog_cache()          # _save_registry が呼ぶのと同じ
    rc._maya_entries()
    assert maya["calls"] == 2


def test_maya_save_registry_clears_cache(maya, tmp_path, monkeypatch):
    """目的: 登録・削除（_save_registry）が実際にキャッシュを捨てること。根拠: 登録済みの表示が古いままになる。"""
    monkeypatch.setattr(maya_s, "_registry_path", lambda: tmp_path / "reg.json")
    maya_s.catalog_cached()
    maya_s._save_registry([])
    maya_s.catalog_cached()
    assert maya["calls"] == 2


def test_maya_probe_failure_is_not_retried_for_a_while(monkeypatch):
    """目的: probe が失敗したら 10 分は再試行せず、目録は空の Maya で出ること。根拠: 画面のたびに 180 秒待たせない。"""
    calls = {"n": 0}

    def broken(folder=""):
        calls["n"] += 1
        raise maya_s.MayaError("読めない")

    maya_s.clear_catalog_cache()
    monkeypatch.setattr(maya_s, "installed", lambda: True)
    monkeypatch.setattr(maya_s, "catalog", broken)
    assert rc._maya_entries() == [] and rc._maya_entries() == []
    assert calls["n"] == 1
    maya_s.clear_catalog_cache()


@pytest.mark.usefixtures("linux_catalog")
def test_api_payload_probes_maya_once(maya, monkeypatch):
    """目的: GET /models/catalog 1 回で Maya の probe が 1 回だけ走ること（entries と models で 2 回走らせない）。"""
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (RAM, VRAM))
    maya_s.clear_catalog_cache()
    payload = rc.api_payload()
    assert maya["calls"] == 1
    block = next(b for b in payload["runtimes"] if b["id"] == "maya")
    assert block["entries"] and block["models"]


def test_strata_hand_table_fit_uses_required_memory(discrete_gpu, monkeypatch):
    """目的: 手の表の Strata の判定がダウンロード量でなく必要メモリ（strata_catalog.fit）であること。

    根拠: qwen/q2_0 はダウンロード 66GB・必要メモリ 37.6GB。RAM 64＋VRAM 31.9 なら必要メモリでは「載る」。
    ダウンロード量で判定すると「遅い」と誤って出ていた（点検 A4）。
    """
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (64.0, 31.9))
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    rows = {e.id: e for e in rc.entries_for("strata")}
    assert rows["qwen/q2_0"].fit == "fits" == rc._fit_for(rows["qwen/q2_0"], 64.0, 31.9)
    assert rows["qwen/iq3_s"].fit == "fits"                     # 大きさ null でもメモリ 54.8 で判定できる
    for entry in rows.values():
        if entry.memory_gib and entry.source == "catalog":
            assert entry.fit == {"fits": "fits", "tight": "tight", "no": "no"}[
                strata_catalog.fit(entry.family, entry.quantization, 64.0, 31.9)], entry.id


def test_strata_hand_table_fit_boundaries(discrete_gpu, monkeypatch):
    """目的: 必要メモリの 1.1 倍以上で載る・以上で tight・未満で no（strata_catalog.fit）が手の表の行にも出ること。"""
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    for ram, vram, expected in ((35.0 * 1.1, 0.0, "fits"), (35.0, 0.0, "tight"), (34.9, 0.0, "no")):
        monkeypatch.setattr(strata_catalog, "machine_gib", lambda r=ram, v=vram: (r, v))
        row = next(e for e in rc.entries_for("strata") if e.id == "qwen/q2_0")
        assert row.fit == expected, (ram, expected)


def test_strata_third_party_rows_follow_the_quantization_rule(discrete_gpu, monkeypatch):
    """目的: 手で足した第三者の Strata の行（HF）が GSQ-RCO・UD-*・Q8_0 の決まりに合うこと。

    根拠: 決まり「Strata は GSQ-RCO・Unsloth UD-*・Q8_0 だけ」。決まりは手で足した行にだけかける
    （Strata 本体が出す公式の行は本体の提供なので対象外）。手の表・live のどちらでも同じ行が出る。
    """
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    for source in (None, json.loads((FIX / "strata-catalog-0.2.27.json").read_text())):
        monkeypatch.setattr(strata_live, "rows", lambda s=source, **kw: s)
        hf_rows = [e for e in rc.entries_for("strata") if e.source == "hf"]
        assert hf_rows
        for entry in hf_rows:
            quant = entry.quantization.casefold()
            ok = (quant.startswith("gsq-rco") or quant.startswith("ud-") or quant == "q8_0"
                  or quant in ("iq2_xs", "iq3_xxs", "iq3_s") and "gsq-rco" in entry.repo.casefold()
                  or quant in ("iq2_xs", "iq3_xxs", "iq3_s") and entry.files == ())   # Swift 版（GSQ-RCO のフォルダ）
            assert ok, entry.id


def test_every_api_row_has_source_url_or_none_and_checked_format():
    """目的: 全行に source_url（HF の repo から作れる行だけ）と checked（YYYY-MM-DD か null）が出ること。

    根拠: 点検 B2。出典の無い行を推測で埋めない。repo のある行は必ずリンクを持つ。
    """
    import re

    for spec in rc.RUNTIMES:
        for entry in rc.entries_for(spec["id"]):
            row = entry.api_row("unknown")
            if entry.repo:
                assert row["source_url"] == f"https://huggingface.co/{entry.repo}", entry.id
            else:                      # repo の無い行は、出典を手で付けた行（Strata の GSQ-RCO）以外は null
                assert row["source_url"] is None or row["source_url"].startswith("https://huggingface.co/"), entry.id
            assert row["checked"] is None or re.fullmatch(r"\d{4}-\d\d-\d\d", row["checked"]), entry.id
    assert all(e.checked for e in rc.entries_for("radiance"))


# ---- 2026-12-12 の目録への追加（Qwen4-35B-A3B・Sly の注記）---------------------------------------------

def test_new_rows_carry_source_and_checked_date(discrete_gpu, monkeypatch):
    """目的: 12-12 に足した行（Radiance Qwen4 の 4 段・llama.cpp の 3 行・Strata の GSQ-RCO）に出典 URL と確認日が付くこと。

    根拠: 依頼「足した行には source_url と checked（2026-12-12）」。大きさは HF の tree の値（Radiance・llama）と
    Strata の公式 README の値で、推測の値は無い。
    """
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    rad = [e for e in rc.entries_for("radiance") if e.id.startswith("radiance-qwen4-35b-a3b-iq") and e.id.endswith("-v4-df2")]
    assert len(rad) == 15       # 2026-12-20: IQR-V4 の全 15 段（IQ2R 〜 IQ8R）。IQ8R も目録には載せる
    assert {e.label.split("（")[0] for e in rad} >= {"IQ3R", "IQ4R", "IQ5R", "IQ6R-S", "IQ8R", "IQ4R-S"}
    llama = [e for e in rc.entries_for("llama") if not e.uncensored or e.maker == "AtomicChat"]   # 12-19 の OpenUncensored・bartowski の行は除く
    # 12-12 の 3 行（12-19 に K 量子などを足したので、確認日が 12-12 の ISTA の 3 行だけを見る）
    strata = [e for e in rc.entries_for("strata") if e.family == "qwen4-35b-a3b"
              and e.quantization in ("gsq-rco-iq2_s", "gsq-rco-iq3_xxs", "gsq-rco-iq3_s")]
    assert len(llama) == 3 and len(strata) == 3
    for entry in [*rad, *llama, *strata]:
        row = entry.api_row("unknown")
        assert row["checked"] == ("2026-12-20" if entry in rad else "2026-12-12") and row["source_url"].startswith("https://huggingface.co/"), entry.id
    assert all(e.files and e.acquire == "hf" for e in llama)
    sizes = {e.id: e.size_gib for e in rad}
    assert sizes["radiance-qwen4-35b-a3b-iq6r-s-v4-df2"] == 45.51 and sizes["radiance-qwen4-35b-a3b-iq2r-v4-df2"] == 32.42


def test_new_strata_gsq_rco_rows_follow_the_quantization_rule(discrete_gpu, monkeypatch):
    """目的: 足した Strata の量子化が決まり（GSQ-RCO・UD-*・Q8_0）の名前で、Strata 本体が検証できる id であること。

    根拠: Strata 0.2.29 README「GSQ-RCO builds in the app」の IQ2_S・IQ3_XXS・IQ3_S（id は Inkling の gsq-rco-iq3_s と同じ綴り）。
    12-19 の更新: 上流の表（qwen4_family.py）のファイルの大きさから、必要メモリ = 1 つ目のファイル + PLE の Q8_0 の表、
    ダウンロード = それ + 画像の部品で出した（以前の 13.4・メモリ None は 1 つ目のファイルだけの値で、表の分が抜けていた）。
    """
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    for quant in ("gsq-rco-iq2_s", "gsq-rco-iq3_xxs", "gsq-rco-iq3_s"):
        assert strata_catalog.is_valid("qwen4-35b-a3b", quant)
    assert not strata_catalog.is_valid("qwen4-35b-a3b", "q4_k_m")
    rows = {e.quantization: e for e in rc.entries_for("strata") if e.family == "qwen4-35b-a3b"}
    assert rows["gsq-rco-iq2_s"].size_gib == 36.0 and rows["gsq-rco-iq2_s"].memory_gib == 35.1


def test_llama_uncensored_row_only_when_atomicchat_is_whitelisted(monkeypatch):
    """目的: AtomicChat の無検閲 AD-IQ4_XS は、白名単に AtomicChat があるときだけ出ること（外れたら消える）。"""
    from app.models_mgmt import uncensored_whitelist

    assert any(e.uncensored for e in rc.entries_for("llama"))
    monkeypatch.setattr(uncensored_whitelist, "WHITELIST", {})
    assert not any(e.uncensored for e in rc.entries_for("llama"))
    assert len(rc.entries_for("llama")) == 2


@pytest.mark.usefixtures("linux_catalog")
def test_sly_radiance_block_has_a_discontinued_notice():
    """目的: Sly-Radiance の欄に「上流の開発は終了」の注記が API で出て、他のランタイムには出ないこと。

    根拠: 2026-12-11 に上流が開発終了・repo が archived。行は消さない（登録済みの利用者を壊さない）。
    """
    blocks = {b["id"]: b for b in rc.api_payload()["runtimes"]}
    assert "開発は終了" in blocks["sly-radiance"]["notice"] and "Radiance" in blocks["sly-radiance"]["notice"]
    assert all(b["notice"] == "" for k, b in blocks.items() if k != "sly-radiance")
    assert blocks["sly-radiance"]["entries"]


def test_maya_recommended_row_comes_first_and_card_is_recommended(maya):
    """目的: probe が recommended を付けた行（qwen4moe の FITQ）が Maya の目録でおすすめになり、複数 repo の行は押せないこと。"""
    rows = _entries(maya, [
        _quant(family="qwen4moe", setup_id="qwen4-fitq-4.0bpw", tier="FITQ-4.0bpw", model="Qwen4-35B-A3B", recommended=True),
        _quant(family="qwen4moe", setup_id="qwen4-ud-iq4_xs", tier="UD-IQ4_XS", model="Qwen4-35B-A3B",
               multi_repo=["a/x", "b/y"])])
    models = rc.models_for("maya", RAM, VRAM, list(rows.values()))
    assert models[0]["recommended"] and models[0]["recommended_variant"] == "qwen4-fitq-4.0bpw"
    ud = next(v for v in models[0]["variants"] if v["id"] == "qwen4-ud-iq4_xs")
    assert not ud["supported"] and "複数の repo" in ud["reason"]


@pytest.mark.usefixtures("linux_catalog")
def test_sly_parallel_slider_stops_at_the_conversation_limit():
    """目的: Sly-Radiance の「同時に処理する数」のつまみの上限を、会話用の保存の上限（sly_radiance.MAX_SEQS＝8）にそろえる。
    根拠: 保存 API の上限 16 は文書専用 VLM の分（#925）。画面が 16 まで選ばせ、保存で断られていた（E2E sly-radiance.spec が main で落ちていた・2026-12-12）。"""
    from app.models_mgmt import runtime_settings, sly_radiance

    caps = runtime_settings.api_payload()["runtimes"]["sly-radiance"]
    fields = [f for sec in caps["sections"] for f in sec["fields"] if f["id"] == "max_num_seqs"]
    assert fields and all(f["max"] == sly_radiance.MAX_SEQS == 8 for f in fields)
