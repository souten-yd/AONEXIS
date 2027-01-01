"""Strata の目録が 1 か所に集約され、画面・API・登録のすべてが同じ値を見ることを守る。

確かめること: 全系列に量子化がある・id が重ならない・未知の系列を Pydantic が弾く・
NVIDIA 限定の行を NVIDIA の無い PC で出さない・「載るか」の計算・API の形（同期 endpoint）。
根拠: 2026-11-26 の指示書 M1。以前は目録が gateway・router・model_names・frontend に
二重・三重にあり、0.2.22 の全系列を登録画面に出せなかった。AGENTS.md「テストは目的と根拠を
書いてから足す」の決まりで、足す前に `./deck.sh test-catalog` で同じ観点を探した。
"""
from __future__ import annotations

import inspect

import pytest
from pydantic import ValidationError

from app.models_mgmt import strata_catalog

pytestmark = pytest.mark.usefixtures("discrete_gpu")


def test_catalog_is_complete_and_ids_do_not_collide():
    """目録の全行に量子化があり、系列 id・量子化 id が重ならない。"""
    rows = strata_catalog.families()
    assert rows
    family_ids = [row.id for row in rows]
    assert len(family_ids) == len(set(family_ids))
    for row in rows:
        assert row.quantizations, f"{row.id} に量子化が無い"
        quant_ids = [q.id for q in row.quantizations]
        assert len(quant_ids) == len(set(quant_ids)), f"{row.id} の量子化 id が重複"
        assert all(q.id == q.id.lower() and q.label for q in row.quantizations)
    # 既存の登録を壊さない id と、0.2.22 で増えた系列が両方ある。
    for family, model in (("qwen", "iq2_xs"), ("unsloth", "ud-iq4_xs"),
                          ("inkling-2-mini", "sq-20"),
                          ("gyro", "gyro-s"), ("qwen36", "ud-q4_k_xl"),
                          ("hy4-flash", "sq-64"), ("coder", "iq1_m"), ("swift", "iq3_s")):
        assert strata_catalog.is_valid(family, model)
    assert not strata_catalog.is_valid("orca", "iq3_xxs")   # 手作業の行は案内だけ
    assert not strata_catalog.is_valid("qwen", "ud-iq4_xs")  # 別の系列の量子化は混ぜない
    assert not strata_catalog.is_valid("evil;rm", "q2_0")


def test_catalog_engine_and_thinking_flags():
    """Qwen 用引数を渡さない系列と、0.2.22 で思考を持つ系列を間違えない。"""
    assert strata_catalog.is_other_engine("deepseek41")        # 動かさない系列でも、保存済みの設定を読む側の判定は残す
    assert strata_catalog.is_other_engine("inkling-2-mini")
    assert strata_catalog.is_other_engine("qwen36")
    assert not strata_catalog.is_other_engine("qwen")
    assert strata_catalog.has_thinking("inkling-2-mini")   # 0.2.19 の前提から更新
    assert strata_catalog.short_name("unsloth") == "Qwen3.8-Flash-Next"


def test_family_validator_uses_catalog_not_a_fixed_literal(monkeypatch):
    """API の系列は目録の id だけを受け付け、固定 Literal に無い新しい系列も通る。"""
    from app.models_mgmt.router import StrataModelBody

    body = StrataModelBody(alias="new", family="gyro", model="gyro-s", port=8120)
    assert body.family == "gyro"
    with pytest.raises(ValidationError):
        StrataModelBody(alias="bad", family="evil", model="q2_0")
    # 目録に足した系列だけが通るようになった（router の Literal を書き換えなくてよい）。
    assert "gyro" not in getattr(StrataModelBody.model_fields["family"].annotation, "__args__", ())


def test_nvidia_only_family_is_hidden_without_nvidia(monkeypatch):
    """NVIDIA の無い PC では nvfp4 を画面に出さない。目録自体からは消さない。"""
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    assert not strata_catalog.visible("nvfp4")
    assert strata_catalog.visible("qwen")
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: True)
    assert strata_catalog.visible("nvfp4")


def test_fit_compares_memory_estimate_with_ram_plus_vram():
    """「載る／ぎりぎり／載らない／不明」が RAM+VRAM と目安の比べで決まる。"""
    # qwen/q2_0 のメモリ目安は 35.0GB（2026-12-19 に本番の Strata 本体 0.1.84 の値へ更新）。
    assert strata_catalog.fit("qwen", "q2_0", 91.0, 32.0) == strata_catalog.FITS
    assert strata_catalog.fit("qwen", "q2_0", 35.0, 0.0) == strata_catalog.TIGHT
    assert strata_catalog.fit("qwen", "q2_0", 16.0, 0.0) == strata_catalog.NO_FIT
    # 目安が未確認の量子化は「載らない」と決めつけない。
    assert strata_catalog.fit("nvfp4", "nvfp4", 1.0, 0.0) == strata_catalog.UNKNOWN
    # この PC の RAM を読めないとき（0・None）も「載らない」と決めつけない。
    assert strata_catalog.fit("qwen", "q2_0", 0.0, 32.0) == strata_catalog.UNKNOWN


def test_api_payload_shape_and_sync_endpoint(monkeypatch):
    """目録 API が画面に必要な形を返し、同期 endpoint で event loop を塞がない。"""
    from app.models_mgmt import router

    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (91.0, 32.0))
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    payload = strata_catalog.api_payload()
    assert payload["hardware"] == {"ram_total_gib": 91.0, "vram_total_gib": 32.0}
    rows = {row["id"]: row for row in payload["families"]}
    assert len(rows) == len(strata_catalog.families())
    qwen = rows["qwen"]
    assert qwen["engine"] == "qwen" and qwen["thinking"] is True and qwen["visible"] is True
    quant = next(item for item in qwen["quantizations"] if item["id"] == "q2_0")
    assert quant["download_gib"] == 66.4 and quant["memory_gib"] == 35.0
    assert quant["fit"] == strata_catalog.FITS
    assert rows["nvfp4"]["visible"] is False
    orca = rows["orca"]
    assert orca["manual"] is True and orca["uncensored"] is True
    assert all(item["manual"] for item in orca["quantizations"])
    assert not inspect.iscoroutinefunction(router.strata_catalog_endpoint)
    assert router.strata_catalog_endpoint(user=object())["families"]


def test_qwen4_and_ling_are_registerable_and_unwhitelisted_uncensored_is_hidden():
    """目的: Strata 0.2.26 の Qwen4-35B-A3B と 0.2.25 の Ling-3.2-Air が登録できる系列で、白名単の外の無検閲（OrcaRouter）は画面に出ないこと。

    根拠: 2026-12-05 利用者「Qwen4 の Strata 追加があったはず」「無検閲は有名どころの白名単だけ」。値は本番の Strata 本体の目録
    （control 0.1.74.4）。表に無い系列は本体が出しても supported が偽になり「まだ使えません」と出る。
    """
    for quant in ("compact", "balanced", "ultra", "ud-q4_k_xl", "ud-iq4_xs", "ud-iq3_xxs"):
        assert strata_catalog.is_valid("qwen4-35b-a3b", quant), quant
    assert strata_catalog.is_valid("ling-3.2-air", "sq-96")
    assert strata_catalog.is_other_engine("qwen4-35b-a3b")          # Qwen3.8 用の引数を渡さない
    assert not strata_catalog.visible("orca", nvidia=False)
    assert strata_catalog.visible("qwen4-35b-a3b", nvidia=False)


# ---- 2026-12-19: Strata 0.2.30〜0.2.34 への更新。出典は上流 Niko1221/Strata の読み取り（docs/QWEN4_35B.md・
# terminal/strata_control/qwen4_fit.py・qwen4_family.py・inkling_fit.py・hy4_gguf.py・docs/DEEPSEEK41.md・リリースノート）。
# 対象: file:backend/app/models_mgmt/strata_catalog.py

def test_qwen4_gguf_rows_match_upstream_and_follow_the_existing_size_rule():
    """目的: Qwen4 の GGUF の行が上流の表の全部（Unsloth の UD-*・ISTA の K 量子・UkisAI の Swift）にそろい、
    大きさが「1 つ目のファイル + PLE の表」の計算（2027-01-01 に Unsloth の v3.5 のファイルで計算し直した）で出ていること。

    根拠: 2026-12-19 利用者「Models の LLM 目録を更新」。上流の GGUF_QUANTS のファイルの大きさ（バイト）から計算した値。
    推測で埋めない: Compact・Balanced は 0.2.30 から v3（15.26・24.87GB）で必要メモリの公式値が無いので None。
    """
    ple = {"iq4_nl": 11_520_258_240, "q5_1": 15_360_344_256, "q8_0": 21_760_487_616}
    shard1 = {"ud-q4_k_xl": (25_096_552_544, "iq4_nl"), "ud-iq3_xxs": (17_301_864_544, "iq4_nl"), "ud-q4_k_m": (23_664_328_800, "iq4_nl"),
              "ud-q5_k_xl": (27_838_636_640, "q5_1"), "ud-q6_k_xl": (30_450_999_392, "q8_0"),
              "ud-q8_k_xl": (41_651_081_312, "q8_0"), "gsq-rco-q4_k_s": (20_924_383_520, "q8_0"),
              "gsq-rco-iq3_s": (16_613_949_728, "q8_0"), "ukisai-gsq-rco-iq2_s": (13_386_391_776, "q8_0")}
    for quant, (size, table) in shard1.items():
        row = next(q for q in strata_catalog.quantizations("qwen4-35b-a3b") if q.id == quant)
        assert row.memory_gib == round((size + ple[table]) / 1e9, 1), quant
        extra = (902_822_144 + (923 * 2 ** 20 if quant.startswith("ud-") else 0)) / 1e9      # 画像の部品（+ UD は MTP の部品）
        assert row.download_gib == round((size + ple[table]) / 1e9 + extra, 1), quant
    for quant in ("ud-q4_k_m", "ud-q5_k_xl", "ud-q6_k_xl", "ud-q8_k_xl", "gsq-rco-q3_k_xxs", "gsq-rco-q3_k",
                  "gsq-rco-q3_k_xl", "gsq-rco-q4_k_s", "ukisai-gsq-rco-iq2_s", "ukisai-gsq-rco-iq3_xxs",
                  "ukisai-gsq-rco-iq3_s"):
        assert strata_catalog.is_valid("qwen4-35b-a3b", quant) and strata_catalog.quant_visible("qwen4-35b-a3b", quant)
    assert strata_catalog.is_valid("qwen4-35b-a3b", "gsq-rco-q2_k_xl")            # 0.2.40 では Intel Arc だけの行ではなくなった
    tiers = {q.id: q for q in strata_catalog.quantizations("qwen4-35b-a3b")}
    assert tiers["compact"].download_gib == 27.2 and tiers["compact"].memory_gib == 31.3      # v3（0.2.30〜）
    assert tiers["balanced"].download_gib == 36.8 and tiers["balanced"].memory_gib == 40.9
    assert tiers["ultra"].download_gib == 40.0 and tiers["ultra"].memory_gib == 44.1          # Ultra は v2 のまま


def test_unwhitelisted_uncensored_quant_is_neither_shown_nor_registerable(monkeypatch):
    """目的: SC117 の無検閲 GSQ-RCO は 2026-12-19 に白名単へ入ったので出る。白名単の外へ戻す（作り手が外れる）と画面にも登録にも出ない。

    根拠: 2026-12-05 利用者「無検閲は有名どころの白名単だけ」・2026-12-19 利用者「無検閲のモデルも目録に加えてほしい」
    （SC117 は Strata 公式 docs/QWEN4_35B.md が案内する作り手）。
    """
    from app.models_mgmt import uncensored_whitelist

    quant = "gsq-rco-iq3_xxs-abliterated"
    assert strata_catalog.is_valid("qwen4-35b-a3b", quant) and strata_catalog.quant_visible("qwen4-35b-a3b", quant)
    monkeypatch.delitem(uncensored_whitelist.WHITELIST, "sc117")
    assert not strata_catalog.is_valid("qwen4-35b-a3b", quant)
    assert not strata_catalog.quant_visible("qwen4-35b-a3b", quant)
    assert quant not in {q["id"] for row in strata_catalog.api_payload()["families"]
                         if row["id"] == "qwen4-35b-a3b" for q in row["quantizations"]}


def test_retired_and_legacy_rows_are_hidden_but_installed_ones_stay_valid(monkeypatch):
    """目的: 0.2.13 までの DeepSeek V4.1 の量子化は登録できない（0.2.40 の 1214 版は出る）。Inkling の Unsloth の 9 種（0.2.23 から提供終了）は
    画面に出ないが、入れてある物は動くので登録の検査は通す。Hy4 は 4.0 の 5 種が「手元にある物だけ」になり、4.1 の GGUF が出る。

    根拠: 上流 docs/DEEPSEEK41.md「Strata no longer runs DeepSeek V4.1-Flash」・inkling_fit.py の LEGACY_UNSLOTH_ORDER・
    hy4_gguf.py の ENGINE_NOTE。「動かない物を目録に出さない」。
    """
    assert strata_catalog.visible("deepseek41", nvidia=False)
    assert not strata_catalog.is_valid("deepseek41", "ista-das-coder")
    assert strata_catalog.is_valid("inkling-2-mini", "ud-q8_k_xl")
    assert not strata_catalog.quant_visible("inkling-2-mini", "ud-q8_k_xl")
    for quant in ("sq-20", "sq-15", "sq-10", "ud-q4_k_xl", "gsq-rco-iq3_s"):
        assert strata_catalog.quant_visible("inkling-2-mini", quant), quant
    for quant in ("sq-64", "sq-96", "sq-128", "q4_k_m_mtp_q8_0", "q4_k_m_mtp_q8_0_prune25"):
        assert strata_catalog.is_valid("hy4-flash", quant) and not strata_catalog.quant_visible("hy4-flash", quant, nvidia=True), quant
    assert strata_catalog.quant_visible("hy4-flash", "gsq-rco-iq2_xxs", nvidia=False)
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (64.0, 16.0))
    rows = {row["id"]: row for row in strata_catalog.api_payload()["families"]}
    assert {q["id"] for q in rows["inkling-2-mini"]["quantizations"]} == {
        "sq-20", "sq-15", "sq-10", "ud-q4_k_xl", "gsq-rco-iq3_s"}
    assert "q4_k_m_mtp_q8_0" not in {q["id"] for q in rows["hy4-flash"]["quantizations"]}


def test_mistral_5_nano_gsq_rows_match_upstream_and_need_the_new_strata(monkeypatch):
    """目的: Mistral 5 Nano（NemoChonk）の GSQ-RCO の 5 種が上流の大きさで並び、古い Strata では登録の前に「どの版から使えるか」が出ること。
    作り手は Mistral AI（以前は NVIDIA と書いていた）。

    根拠: 2026-12-26 利用者「推論PC側でこれ入れて」（Strata v0.2.44 × Mistral 5 Nano の図）。大きさは上流の nemochonk_family.py の
    GSQRCO_FILES（byte）、取得 = 本体 + 画像の部品 1,742,110,720 + 下書き 1,075,544,064。
    対象: file:backend/app/models_mgmt/strata_catalog.py
    """
    from app.models_mgmt import strata_live

    files = {"iq3_s": 39_965_122_144, "iq3_xxs": 37_009_231_456, "iq2_s": 34_051_706_464, "iq2_xs": 31_086_095_968, "iq2_xxs": 28_141_301_344}
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 96))
    for bits, size in files.items():
        quant = f"gsq-rco-{bits}"
        row = strata_catalog.get_quant("nemochonk", quant)
        assert abs(row.memory_gib - size / 1e9) < 0.1 and abs(row.download_gib - (size + 1_742_110_720 + 1_075_544_064) / 1e9) < 0.1
        assert strata_catalog.is_valid("nemochonk", quant) and not strata_catalog.unusable("nemochonk", quant)
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 94))
    assert "v0.2.44" in strata_catalog.unusable("nemochonk", "gsq-rco-iq3_s")
    assert not strata_catalog.unusable("nemochonk", "compact")              # 前からある 2 種は止めない
    assert "Mistral AI" in strata_catalog.get("nemochonk").name and "NVIDIA" not in strata_catalog.get("nemochonk").name
