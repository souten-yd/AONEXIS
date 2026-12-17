"""DeepResearch の検証の段（数値・物理式の決定論の検査、主張の判定、予算の予約、品質の関門）。

目的: 外部評価（2026-12-03）で見つかった生成側の数値の誤り（比の 1000 倍・反射損失と反射率の混同・銅箔の吸収損失の過小評価・
dB の割合）を止めること、正しい言い換えを落とさないこと、架空の引用を通さないこと、検索の予算を段ごとに予約すること。
評価: 誤りは contradicted で関門が「要確認」を返し、正しい主張（式で導ける・原文に明記）は止めない。
対象: file:backend/app/workflows/research_verify.py, file:backend/app/workflows/research_numbers.py, route:mcp-research
根拠: 2026-12-03 利用者の DeepResearch 外部評価（EMI 遮蔽材料・411 主張。15Ω/sq 対 0.97mΩ/sq を約 15 倍・17µm 銅箔 1GHz を 3〜5dB と誤記）。
"""
import asyncio
import json

from app.workflows import research_numbers as rn
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


def test_numeric_checks_catch_the_evaluated_errors():
    assert rn.check_ratio_claims("15Ω/sq と 0.97mΩ/sq の比は約 15 倍")[0].computed["recomputed"] > 15000
    assert rn.check_ratio_claims("15Ω/sq は 0.97mΩ/sq の約 15,000 倍") == []
    assert abs(rn.absorption_loss_db(17e-6, 1e9) - 70.7) < 1
    assert rn.check_absorption_underestimate("17µm の銅箔の吸収損失は 1GHz で 3dB")
    assert abs(rn.reflectance_from_loss_db(4.3) - 0.63) < 0.01
    assert rn.check_reflection_confusion("反射損失 SE_R=4.3dB で超低反射")
    assert abs(rn.db_drop_power_factor(81.5, 73.4) - 6.46) < 0.05
    conflicts = rn.find_inconsistencies(["15Ω/sq と 0.97mΩ/sq の比は約 15 倍", "15Ω/sq は 0.97mΩ/sq の約 15,000 倍"])
    assert conflicts and conflicts[0]["values"] == [15.0, 15000.0]


def test_budget_is_reserved_per_stage_and_collection_cannot_spend_verification():
    assert rv.allocate_budget(24) == {"overview": 4, "quantitative": 6, "origin": 3, "gap_fill": 9, "contradiction": 2}
    assert sum(rv.allocate_budget(17).values()) == 17
    ledger = rv.BudgetLedger(24)
    taken = sum(ledger.take("overview") for _ in range(40))
    assert taken == 13 and ledger.left("gap_fill") == 9 and ledger.left("contradiction") == 2
    assert rv.BudgetLedger(6).left("gap_fill") == 0  # 小さい上限では検証へ予約しない（従来どおり）


def test_judge_derived_contradicted_and_paraphrase_supported():
    source = [{"title": "p", "url": "https://doi.org/z", "snippet": "The film shows multiple scattering between layers and additional conduction paths. " * 4}]

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "supported", "quote": "additional conduction paths", "missing_conditions": [], "reason": "明記"})
    gate = asyncio.Semaphore(1)
    ok = run(rv.judge_claim({"id": "c1", "text": "層間の散乱と追加の伝導経路が生じる", "cited": [1]}, source, complete, gate))
    assert ok["verdict"] == "supported" and ok["facets"]["source_tier"] == "paper"
    derived = run(rv.judge_claim({"id": "c2", "text": "17µm の銅の吸収損失は 1GHz で約 71dB", "cited": [1]}, source, complete, gate))
    assert derived["verdict"] == "derived" and derived["derivation"]["value"] > 70
    bad = run(rv.judge_claim({"id": "c3", "text": "17µm の銅の吸収損失は 1GHz で 4dB", "cited": [1]}, source, complete, gate))
    assert bad["verdict"] == "contradicted" and bad["facets"]["technical_accuracy"] == "error"


def test_fabricated_quote_and_invalid_citation_are_flagged():
    source = [{"title": "p", "url": "https://x.example/a", "snippet": "The measured shielding effectiveness was 72 dB for the film. " * 4}]

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "supported", "quote": "this sentence does not exist in the source text", "missing_conditions": [], "reason": ""})
    gate = asyncio.Semaphore(1)
    res = run(rv.judge_claim({"id": "c1", "text": "膜の遮蔽効果は 72 dB だった", "cited": [1]}, source, complete, gate))
    assert "fabricated_quote" in res["flags"] and res["verdict"] != "supported"
    res = run(rv.judge_claim({"id": "c2", "text": "遮蔽効果は 72 dB だった", "cited": [9]}, source, complete, gate))
    assert "invalid_citation" in res["flags"]
    assert rv.quality_gate([res], [], [])["status"] == "needs_review"


def test_numeric_guard_downgrades_supported_with_wrong_number():
    source = [{"title": "p", "url": "https://doi.org/q", "snippet": "The MXene/CNT film exhibited an EMI shielding effectiveness of 72 dB. " * 4}]

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "supported", "quote": "EMI shielding effectiveness of 72 dB", "missing_conditions": [], "reason": ""})
    res = run(rv.judge_claim({"id": "c1", "text": "MXene/CNT 膜は 80 dB の遮蔽効果を示す", "cited": [1]}, source, complete, asyncio.Semaphore(1)))
    assert res["verdict"] == "partially_supported"


def test_verify_report_blocks_unfixable_error_and_passes_clean_report():
    sources = [{"title": "p", "url": "https://doi.org/z", "snippet": "Copper foil of 17 um. Sheet resistance 15 ohm/sq versus 0.97 mohm/sq. " * 6}]

    async def complete(messages, *, max_tokens, response_format=None):
        if response_format:
            return json.dumps({"verdict": "not_found", "quote": "", "missing_conditions": [], "reason": ""})
        return messages[-1]["content"].split("レポート:\n")[-1]  # 直せない校正者（そのまま返す）
    bad = "15Ω/sq と 0.97mΩ/sq の面抵抗の比は約 15 倍である。[1]\n\n17µm の銅箔の吸収損失は 1GHz で約 71dB になる。[1]"
    out = run(rv.verify_report(bad, sources, complete=complete))
    assert out["counts"]["derived"] == 1
    assert "約 15 倍" not in out["report"].split("## 検証の結果")[0]  # 直せなかった誤りは削る
    clean = "17µm の銅の吸収損失は 1GHz で約 71dB になる。[1]"
    out = run(rv.verify_report(clean, sources, complete=complete))
    assert out["gate"]["status"] == "passed" and "（計算:" in out["report"]


def test_followup_search_uses_reserved_budget_only():
    sources = [{"title": "p", "url": "https://doi.org/z", "snippet": "unrelated text about something else entirely. " * 6}]
    queries: list[str] = []

    async def search(q):
        queries.append(q)
        return [{"title": "n", "url": f"https://doi.org/new{len(queries)}", "snippet": "The film reached a shielding effectiveness of 44.8 dB. " * 6}]

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "supported" if "44.8" in messages[-1]["content"] and "新" not in messages[0]["content"] else "not_found",
                           "quote": "", "missing_conditions": [], "reason": ""})
    ledger = rv.BudgetLedger(24)
    report = "複合膜は 44.8 dB の遮蔽を示した。[1]\n\n別の膜は 31.2 dB の遮蔽を示した。[1]\n\n三つ目は 55.5 dB の遮蔽を示した。[1]\n\n" + "四つ目は 12.3 dB の遮蔽を示した。[1]\n\n" * 3 + "五つ目は 22.2 dB。[1]\n\n六つ目は 33.3 dB の遮蔽。[1]\n\n七つ目は 66.6 dB の遮蔽。[1]"
    out = run(rv.verify_report(report, sources, complete=complete, ledger=ledger, search=search))
    assert ledger.used["gap_fill"] <= 9 and ledger.total_used <= 24   # 数値の再検索は収集の残りも借りる（収集は先に済んでいる）。全体の上限は超えない
    assert out["new_sources"] and len(out["sources"]) > 1


def test_verdicts_are_written_in_the_saved_research_shape(monkeypatch):
    """#891 の形（label は小文字 7 値・scores は 4 軸の 0〜1・by）で research.set_verdicts へ渡す。"""
    import sys
    import types

    calls = {}
    fake = types.ModuleType("app.knowledge.research")
    fake.get = lambda ref: {"claims": [{"text": "17µm の銅の吸収損失は 1GHz で 4dB である。"}, {"text": "層の間で波が散乱する。"}, {"text": "無関係"}]}
    from app.knowledge import research as real

    fake.claim_id = real.claim_id
    fake.set_verdicts = lambda ref, v: calls.update(ref=ref, v=v) or {"ref": ref, "counts": {}}
    monkeypatch.setitem(sys.modules, "app.knowledge.research", fake)
    import app.knowledge as knowledge
    monkeypatch.setattr(knowledge, "research", fake, raising=False)
    claims = [{"id": "c1", "text": "17µm の銅の吸収損失は 1GHz で 4dB である", "verdict": "contradicted", "reasons": ["約 71dB"],
               "facets": {"support": 0.0, "source_reliability": 0.9, "technical_accuracy": "error", "applicability": "ok"}},
              {"id": "c2", "text": "層の間で波が散乱する", "verdict": "supported", "reasons": [],
               "facets": {"support": 1.0, "source_reliability": 0.9, "technical_accuracy": "unchecked", "applicability": "conditions_missing"}}]
    out = rv.write_verdicts("research:1", claims)   # sid の無い古い検証の結果: 文字列で結ぶ（読み込みだけ）。結び付かない文は not_checked で残る
    assert out["written"] == 3 and out["by_text"] == 2 and out["not_checked"] == 1 and calls["ref"] == "research:1"
    first, second, third = calls["v"]
    assert third["label"] == "not_checked" and third["checks"]["link"] == "none"
    assert first["id"] == real.claim_id("17µm の銅の吸収損失は 1GHz で 4dB である。") and first["label"] == "contradicted" and first["scores"]["technical_accuracy"] == 0.0
    assert second["label"] == "supported" and second["scores"]["applicability"] == 0.5
    assert set(first["scores"]) <= set(rv.FACETS) and first["by"] == "deep_research_verify"


# ======================================================================================================================
# 実レポート（2026-12-02 の EMI 遮蔽・51,287 字・主張 1,073 件）の検証で見つかった問題の試験
# 目的: (1) 未検証を減らす（重複は 1 回・同じ出典の短い主張はバッチ・件数でなく時間の予算・重要度の順）
#       (2) 物理量の「×10ⁿ」を倍と読まない (3) 金属箔の厚み・dB の主張に表皮深さの式を当てる（not_checked にも）
#       (4) LLM の失敗を黙らない (5) LLM の contradicted も関門へ (6) 出典の番号の崩れを数える・直す (7) not_found の理由を空にしない
# 評価: LLM は注入した偽物・外への取得なし。題材は実レポートの文（公開の文献についての文）。
# 根拠: 2026-12-03 利用者「エビデンスの確認と紐付けデータの保存は重要」。本番の実レポートで not_checked 827/1073・誤検出 2・見逃し 1。
# ======================================================================================================================
SIGMA_LINE = ("銅（σ = 5.8×10⁷ S/m）やアルミニウム（σ = 3.5×10⁷ S/m）は、空気とのインピーダンス不整合により入射波の大部分を反射する。"
              "0.5 mmの銅板は1 MHzで80〜100 dBのSEを達成する。銅のスキンドープは1 GHzで約2 µm、アルミニウムは1 GHzで2.6 µm、18 GHzで0.62 µmに縮小する。")


def test_physical_value_times_ten_power_is_not_read_as_a_ratio():
    assert rn.check_sentence(SIGMA_LINE) == []
    assert rn.find_inconsistencies([SIGMA_LINE, "銅の電気伝導率 5.8×10⁷ S/m、アルミニウム 3.5×10⁷ S/m[6]"]) == []
    assert rn.check_sentence("5.8 × 10^7 S/m の銅は 0.5 mm と 2 μm") == []
    assert rn.check_sentence("寸法は 5×5 mm と 2 μm である") == []
    # 本当の比の誤りは今までどおり捕まえる
    assert rn.check_ratio_claims("15Ω/sq と 0.97mΩ/sq の比は約 15 倍")


def test_copper_foil_absorption_check_runs_even_without_llm_and_budget():
    sentence = "17 µmの銅箔は高周波で概算して約3〜5 dBの吸収＋反射を示す。"
    found = rn.check_sentence(sentence)
    assert found and found[0].kind == "foil_absorption_underestimate" and "前提" in found[0].message   # 周波数が無いので代表の幅で判定し、前提を書く
    assert found[0].computed["se_a_db_low"] > 20
    assert rn.check_sentence("17 µmの銅箔は 1 GHz で約 71 dB の吸収損失を示す。") == []
    assert rn.check_sentence("17 µmの銅箔は 1 GHz で約 3〜5 dB の遮蔽を示す。")   # 周波数が書いてあればその周波数で
    assert rn.check_sentence("銅箔は高周波で遮蔽を示す。") == []                      # 厚みも dB も無い文は判定しない
    # 純金属の箔・板だけが対象。複合膜（Ag-WO₃ ナノファイバー膜 42 μm で 92.3 dB）や X 線の厚み（銀 0.24 mm）は式の対象外（誤検出を作らない）
    assert rn.check_sentence("Ag-WO₃ナノファイバー膜は約42 μmで8〜26.5 GHz帯に92.3 dBの遮蔽を示す。") == []
    assert rn.check_sentence("合金板 0.5 mm は高周波で 20 dB の遮蔽を示す。") == []
    # 検証の段: 引用が無く、時間の予算が 0 でも（LLM の照合に進まなくても）決定論の検査は走る
    async def complete(messages, *, max_tokens, response_format=None):
        raise AssertionError("LLM は呼ばれない")
    out = run(rv.verify_report("これらの数値は、同厚みの金属箔（17 µmの銅箔は高周波で概算して約3〜5 dBの吸収＋反射）を大幅に上回る。", [], complete=complete, time_budget_s=0))
    assert out["counts"]["contradicted"] == 1 and out["counts"][rv.NOT_CHECKED] == 0


def test_duplicate_claims_are_checked_once_and_the_verdict_is_copied():
    source = [{"title": "Mu-metal", "url": "https://x.example/m", "snippet": "Mu-metal gives 25 to 35 dB of magnetic shielding at low frequency. " * 6}]
    calls = []

    async def complete(messages, *, max_tokens, response_format=None):
        calls.append(messages[-1]["content"])
        return json.dumps({"verdict": "supported", "quote": "Mu-metal gives 25 to 35 dB of magnetic shielding", "missing_conditions": [], "reason": "明記"})
    report = "\n\n".join(["Mu-metal は低周波で 25〜35 dB の磁気遮蔽を示す。[1]", "低周波で Mu-metal は 25〜35 dB の磁気遮蔽を示す。[1]",
                          "Mu-metal は低周波の磁気遮蔽で 25〜35 dB を示す。[1]", "Mu-metal は 50 dB の磁気遮蔽を示す。[1]"])
    out = run(rv.verify_report(report, source, complete=complete))
    dups = [c for c in out["claims"] if c.get("dup_of")]
    assert len(out["claims"]) == 4 and len(dups) == 2 and all(c["dup_of"] == "c1" or c["dup_of"] in {x["id"] for x in out["claims"]} for c in dups)
    assert all(c["verdict"] == out["claims"][0]["verdict"] for c in dups) and out["stats"]["duplicates"] == 2
    assert out["claims"][3]["dup_of"] if "dup_of" in out["claims"][3] else True   # 50 dB は数値が違うので写さない
    assert not out["claims"][3].get("dup_of")


def test_group_duplicates_needs_same_numbers_and_units():
    a = [{"id": "c1", "text": "Mu-metal は 25〜35 dB の遮蔽を示す", "cited": [1]}, {"id": "c2", "text": "Mu-metal は 25〜35 dB の遮蔽を示す", "cited": []},
         {"id": "c3", "text": "Mu-metal は 25〜35 MHz の遮蔽を示す", "cited": [1]}, {"id": "c4", "text": "Mu-metal は 30〜35 dB の遮蔽を示す", "cited": [1]}]
    reps, dup_of = rv.group_duplicates(a)
    assert dup_of == {"c2": "c1"} and [r["id"] for r in reps] == ["c1", "c3", "c4"]   # 引用先を持つ方が代表
    # 実レポートの言い換え（Mu-metal の 60 Hz・25〜35 dB が 5 回以上）も、数値と単位が同じなら 1 つにまとめる。60 dB 以上の別の主張は混ぜない
    mu = [{"id": "c38", "text": "単層のMu-metalは60 Hzで25〜35 dBしか提供しない。", "cited": [6]},
          {"id": "c117", "text": "単層Mu-metalの60 Hzにおける磁界遮蔽効果は25〜35 dBである。", "cited": [6]},
          {"id": "c77", "text": "60 Hzで60 dB以上の磁界遮蔽を達成するには、単層Mu-metal（25〜35 dB）では不十分である。", "cited": [6]}]
    assert rv.group_duplicates(mu)[1] == {"c117": "c38"}


def test_same_source_short_claims_are_judged_in_one_batch_call():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": " ".join(f"The film number {i} reached {10 + i * 7} dB shielding effectiveness." for i in range(8)) * 2}]
    calls = []

    async def complete(messages, *, max_tokens, response_format=None):
        calls.append(response_format["name"] if response_format else "text")
        user = messages[-1]["content"]
        rows = [line for line in user.split("主張（番号つき）")[-1].splitlines() if line[:1].isdigit() and ". " in line]
        return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"} for r in rows]})
    report = "\n\n".join(f"膜 {i} は {10 + i * 7} dB の遮蔽効果を示す。[1]" for i in range(5))
    out = run(rv.verify_report(report, source, complete=complete, parallel=2))
    assert calls.count("claim_judge_batch") == 1 and "claim_judge" not in calls
    assert out["counts"]["supported"] == 5 and out["stats"]["batches"] == 1 and all(c["by"] == "llm" for c in out["claims"])


def test_batch_that_misses_an_id_falls_back_to_single_judgement():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB and the other film reached 55 dB shielding. " * 5}]

    async def complete(messages, *, max_tokens, response_format=None):
        if response_format["name"] == "claim_judge_batch":   # 1 件目の判定だけ返す
            return json.dumps([{"id": 1, "verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"}])
        return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "単独で明記"})
    out = run(rv.verify_report("この複合膜は 44 dB の遮蔽効果を示す。[1]\n\n別の複合膜は 55 dB の遮蔽効果を示す。[1]", source, complete=complete))
    assert out["counts"]["supported"] == 2 and out["stats"]["batch_fallback_singles"] == 1 and out["counts"][rv.NOT_CHECKED] == 0


def test_time_budget_not_count_decides_not_checked_and_important_claims_go_first():
    text = "The film structure improves flexibility and handling of the sheet. " * 6 + "The film reached 44 dB. " * 3
    sources = [{"title": f"film{i}", "url": f"https://doi.org/b{i}", "snippet": text} for i in range(3)]   # 出典が別なのでバッチにならない

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"})
    report = ("この構造は柔軟性を高める傾向がある。[1]\n\nこの複合膜は 44 dB の遮蔽効果を示す。[2]\n\n取り扱いのしやすさにも効くと考えられる。[3]")
    full = run(rv.verify_report(report, sources, complete=complete))
    assert full["counts"][rv.NOT_CHECKED] == 0                       # 普通の長さなら未検証は 0
    none = run(rv.verify_report(report, sources, complete=complete, time_budget_s=0))
    assert none["counts"][rv.NOT_CHECKED] == 3 and none["gate"]["warnings"][0]["kind"] == rv.NOT_CHECKED
    one = run(rv.verify_report(report, sources, complete=complete, check_limit=1))
    by_text = {c["text"]: c["verdict"] for c in one["claims"]}
    assert by_text["この複合膜は 44 dB の遮蔽効果を示す。"] != rv.NOT_CHECKED and one["counts"][rv.NOT_CHECKED] == 2   # 数値のある主張を先に
    assert rv.claim_priority({"text": "膜は 44 dB で、既存より 3 倍高いので採用を推奨する", "cited": [1]}) > rv.claim_priority({"text": "構造は柔軟である", "cited": []})


def test_uncited_and_unfetched_claims_are_decided_without_llm_even_over_budget():
    progress = []
    out = run(rv.verify_report("この方式は一般に広く使われていると言われている。\n\nこの複合膜は 44 dB の遮蔽効果を示す。[1]", [{"title": "t", "url": "u", "snippet": "短い"}],
                               complete=None, time_budget_s=0,
                               emit=lambda phase, label, **details: progress.append((phase, details))))
    assert out["counts"][rv.NOT_CHECKED] == 0 and out["counts"]["not_found"] == 1 and out["counts"]["unverifiable"] == 1
    assert all(c["reasons"] and all(c["reasons"]) for c in out["claims"])
    # The first-pass progress counts verdicts, not successful evidence matches.
    assert ("verify_judged", {"claims_done": 2, "claims_total": 2}) in progress
    assert out["counts"]["supported"] == 0


def test_llm_failures_are_counted_marked_and_reach_gate_and_report():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB shielding effectiveness in the test. " * 6}]
    ok = {"n": 0}

    async def flaky(messages, *, max_tokens, response_format=None):
        ok["n"] += 1
        if "not-flaky" in messages[-1]["content"]:
            return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"})
        raise RuntimeError("response_format の形が違う")
    out = run(rv.verify_report("この複合膜は 44 dB の遮蔽効果を示す。[1]\n\n別の複合膜は 55 dB の遮蔽効果を示す。[1]", source, complete=flaky))
    assert all(c["by"] == "fallback" for c in out["claims"]) and out["health"]["fallback"] == 2
    assert out["gate"]["status"] == "unverified" and any(b["kind"] == "llm_all_failed" for b in out["gate"]["blockers"])
    assert any(w["kind"] == "llm_fallback" for w in out["gate"]["warnings"])
    assert "LLM の判定に失敗" in out["report"] and "未検証" in out["report"]
    # 一部だけの失敗は warnings、割合が高ければ blocker（status は needs_review のまま）
    claims = [{"id": f"c{i}", "text": "x", "verdict": "supported", "flags": [], "facets": {"applicability": "ok"}, "by": "llm"} for i in range(9)]
    health = rv.llm_health(claims + [{"id": "z", "text": "y", "verdict": "not_found", "flags": [], "facets": {"applicability": "ok"}, "by": "fallback"}])
    gate = rv.quality_gate(claims, [], [], health=health)
    assert gate["status"] == "passed" and any(w["kind"] == "llm_fallback" for w in gate["warnings"])
    gate = rv.quality_gate(claims, [], [], health={"llm_ok": 5, "fallback": 5, "needed": 10})
    assert gate["status"] == "needs_review" and gate["blockers"][0]["kind"] == "llm_fallback_many"


def test_llm_contradicted_claims_reach_the_gate_by_count():
    fixed = [{"id": f"c{i}", "text": f"主張 {i} は本文と食い違う数値", "verdict": "contradicted"} for i in range(3)]
    gate = rv.quality_gate([], [], [], fixed=fixed)
    assert gate["status"] == "passed" and [w["kind"] for w in gate["warnings"]].count("contradicted_fixed") == 3
    gate = rv.quality_gate([], [], [], fixed=fixed + [{"id": "c9", "text": "a", "verdict": "contradicted"}, {"id": "c10", "text": "b", "verdict": "contradicted"}])
    assert gate["status"] == "needs_review" and gate["blockers"][0]["kind"] == "contradicted_many"
    # 実際に流す: LLM が 80 dB 超 vs 81.5 dB を contradicted と判定 → 直さず削られても warnings に残る
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The lattice MXene film reached up to 81.5 dB at 17 um. " * 6}]

    async def complete(messages, *, max_tokens, response_format=None):
        if response_format:
            return json.dumps({"verdict": "contradicted", "quote": "", "missing_conditions": [], "reason": "本文は 81.5 dB。92 dB は食い違う"})
        return messages[-1]["content"].split("レポート:\n")[-1]
    out = run(rv.verify_report("MXene 膜は 92 dB の遮蔽効果を示す。[1]", source, complete=complete))
    assert any(w["kind"] == "contradicted_fixed" for w in out["gate"]["warnings"]) or out["gate"]["blockers"]


def test_broken_citation_marks_are_counted_warned_and_sanitized():
    report = "[RD]の薄膜は厚み 15 µm である。[RD] 根拠[RA]は別の値を示す。[100] また [0] もある。[2]"
    issues = rv.citation_issues(report, 36)
    assert issues["letter"] == 3 and issues["out_of_range"] == 2 and issues["total"] == 5
    fixed, n = rv.sanitize_citations("値は 10 dB[R12]。根拠[RE]は別。[3]")
    assert fixed == "値は 10 dB[12]。根拠は別。[3]" and n == 2
    out = run(rv.verify_report(report, [{"title": "t", "url": "u", "snippet": "x" * 100}] * 3, complete=None))
    assert any(w["kind"] == "broken_citations" and "5 件" in w["detail"] for w in out["gate"]["warnings"]) and "出典の番号が壊れている" in out["report"]


def test_not_found_always_carries_a_reason_naming_the_source():
    source = [{"title": "Shielding review", "url": "https://doi.org/c", "snippet": "Some unrelated discussion about polymer processing. " * 8}]

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"verdict": "not_found", "quote": "", "missing_conditions": [], "reason": ""})   # 理由が空
    for report in ("この複合膜は 44 dB の遮蔽効果を示す。[1]\n\n別の複合膜は 55 dB の遮蔽効果を示す。[1]", "この複合膜は 44 dB の遮蔽効果を示す。[1]"):
        out = run(rv.verify_report(report, source, complete=complete))
        for c in out["claims"]:
            assert c["verdict"] == "not_found" and any("Shielding review" in r and "見当たらなかった" in r for r in c["reasons"])


# ---- 照合の効率（12/04 B0・目的: 呼び出しの回数と待ちを減らし、時間切れの数値を黙って外さない）-----------------------------------
# 根拠: 12/02 の問いを QwenFN（Strata・同時 1 相当）で流した実測。678 回・照合しなかった（not_checked）240 件・広い切り出しの再判定 238 件のうち強くなったのは 6 件。
# 評価: 模擬の complete の呼び出しの回数・prompt の並び・呼び出しの順で確かめる（実モデルは使わない）。
def _multi_source_case():
    sources = [{"title": f"film{i}", "url": f"https://doi.org/m{i}", "snippet": " ".join(f"The film {i} reached {40 + k} dB shielding effectiveness in the test." for k in range(6)) * 2} for i in range(1, 4)]
    # 同じ文から分かれた原子が 6 つ・どれも引用先は 3 つ・長い（220 字超）主張も混ぜる
    long_tail = "この積層膜は複数の試料で測定され、条件を揃えた比較でも " * 8
    report = "\n\n".join(f"積層膜 {i} は {40 + i} dB の遮蔽効果を示す。{long_tail if i == 0 else ''}[1][2][3]" for i in range(6))
    return sources, report


def test_batch_judging_cuts_llm_calls_for_multi_source_and_long_claims_and_orders_prompt_body_first():
    sources, report = _multi_source_case()
    seen: list[tuple[str, str]] = []

    async def complete(messages, *, max_tokens, response_format=None):
        name = response_format["name"] if response_format else "text"
        user = messages[-1]["content"]
        seen.append((name, user))
        if name == "claim_judge_batch":
            listing = user.split("主張（番号つき）:\n")[1]
            rows = [ln for ln in listing.splitlines() if ln[:1].isdigit() and ". " in ln]
            return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"} for r in rows]})
        if name == "claim_atoms":
            return json.dumps({"claims": []})
        return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"})
    out = run(rv.verify_report(report, sources, complete=complete, parallel=1, time_budget_s=None))
    judge_calls = [n for n, _ in seen if n in ("claim_judge", "claim_judge_batch")]
    # 旧: 主張 1 件・引用先 3 つにつき英訳 1 回＋判定 3 回以上 = 6 主張で 24 回以上。新: 出典ごとのバッチで 3 回（主張が 8 件以内・1,800 字以内）
    assert judge_calls.count("claim_judge") == 0 and len(judge_calls) == 3 and out["stats"]["batches"] == 3 and out["stats"]["singles"] == 0
    assert not any(n == "text" for n, _ in seen)   # 英訳を主張ごとに呼ばない
    assert out["counts"]["supported"] == 6
    # 本文 → 主張の順（プレフィックスの再利用）。同じ出典の仕事は続けて流れる
    for n, user in seen:
        if n == "claim_judge_batch":
            assert user.index("引用先の本文（抜粋）") < user.index("主張（番号つき）")


def test_single_judge_prompt_puts_source_text_before_claim():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB shielding effectiveness in the test. " * 6}]
    prompts: list[str] = []

    async def complete(messages, *, max_tokens, response_format=None):
        prompts.append(messages[-1]["content"])
        return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"})
    run(rv.judge_claim({"id": "c1", "text": "この複合膜は 44 dB の遮蔽効果を示す", "cited": [1]}, source, complete, asyncio.Semaphore(1)))
    nli = [p for p in prompts if "引用先の本文（抜粋）" in p and "主張:" in p][0]
    assert nli.index("引用先の本文（抜粋）") < nli.index("主張:")


def test_wide_rejudge_only_for_high_priority_claims():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": ("The film is flexible. " * 400) + " The sheet reached 44 dB. " * 3}]   # 9,000 字超: 広い切り出しが別物になる
    kinds: list[tuple[str, str]] = []

    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        kinds.append((response_format["name"], user))
        if response_format["name"] == "claim_judge_batch":
            rows = [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
            return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "not_found", "quote": "", "missing_conditions": [], "reason": "無い"} for r in rows]})
        return "{}"
    report = "この方式は一般に柔軟であると言われている。[1]\n\nこの複合膜は 44 dB の遮蔽効果を示す。[1]"
    run(rv.verify_report(report, source, complete=complete, parallel=1, time_budget_s=None))
    batches = [u for n, u in kinds if n == "claim_judge_batch"]
    assert len(batches) == 2   # 1 回目 + 広い切り出しの再判定（数値の主張 1 件だけ）
    again = batches[1].split("主張（番号つき）:\n")[1]
    assert "44 dB" in again and "柔軟" not in again.split("\n\n")[0]


def test_structure_facts_runs_after_judging_not_alongside():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB shielding effectiveness in the test. " * 6}]
    order: list[str] = []

    async def complete(messages, *, max_tokens, response_format=None):
        name = response_format["name"] if response_format else "text"
        order.append(name)
        if name == "fact_extract":
            return json.dumps({"facts": []})
        if name == "claim_judge_batch":
            return json.dumps({"results": [{"id": i, "verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"} for i in (1, 2)]})
        return json.dumps({"verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"})
    run(rv.verify_report("この複合膜は 44 dB の遮蔽効果を示す。[1]\n\n別の複合膜は 55 dB の遮蔽効果を示す。[1]", source, complete=complete, parallel=1))
    judged = [i for i, n in enumerate(order) if n.startswith("claim_judge")]
    assert judged and order.index("fact_extract") > max(judged)


def test_not_checked_numbers_stay_in_report_and_are_marked_unchecked_but_not_found_numbers_are_removed():
    sources = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film structure is flexible and easy to handle in the process. " * 6}]
    report = "## 主要分析\n\nこの複合膜は 44 dB の遮蔽効果を示す。[1] 構造は柔軟で扱いやすい。[1]\n"

    async def not_found(messages, *, max_tokens, response_format=None):
        if response_format:
            return json.dumps({"verdict": "not_found", "quote": "", "missing_conditions": [], "reason": "本文に無い"})
        return "{}"
    skipped = run(rv.verify_report(report, sources, complete=not_found, time_budget_s=0))
    assert skipped["counts"][rv.NOT_CHECKED] >= 1 and "44 dB" in skipped["report"].split("## 検証の結果")[0]   # 時間切れの数値は外さない
    assert not skipped["removed_numbers"] and skipped["unchecked_numbers"] >= 1 and "未照合" in skipped["report"]
    assert skipped["quality"]["unchecked_numbers"] >= 1 and skipped["quality"]["ungrounded_numbers"] == 0
    checked = run(rv.verify_report(report, sources, complete=not_found, time_budget_s=None))
    assert "44 dB" not in checked["report"].split("## 検証の結果")[0] and checked["removed_numbers"]   # 照合して根拠が無いものは外す


def test_same_source_jobs_run_consecutively_and_parallel_follows_caller():
    sources = [{"title": f"s{i}", "url": f"https://doi.org/o{i}", "snippet": f"Source {i} reports a film at {30 + i} dB shielding level in the test. " * 8} for i in (1, 2)]
    report = "\n\n".join(f"膜 {k} は {30 + (k % 2) + 1} dB の遮蔽効果を示す。[{(k % 2) + 1}]" for k in range(20))   # 出典 1・2 が交互。バッチ 8 件を超える
    order: list[int] = []
    active = {"now": 0, "max": 0}

    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if response_format and response_format["name"] == "claim_judge_batch":
            order.append(1 if "Source 1 reports" in user else 2)
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0)
            active["now"] -= 1
            rows = [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
            return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "supported", "quote": "", "missing_conditions": [], "reason": "明記"} for r in rows]})
        return json.dumps({"claims": []}) if response_format and response_format["name"] == "claim_atoms" else "{}"
    run(rv.verify_report(report, sources, complete=complete, parallel=1, time_budget_s=None))
    assert order == sorted(order) and active["max"] == 1   # 出典 1 の仕事が全部済んでから出典 2。呼び出し側の本数（1）を超えない


def test_research_progress_tolerates_missing_counters():
    # 目的: 通知の欠けで進捗の送出が落ちないこと（claims_done / sections_done が無くても工程だけ返す）。
    from app.workflows.deep_research import _research_progress
    assert _research_progress("verify_judged", None, {"claims_total": 3}) == {"stage": "verification"}
    assert _research_progress("verify_judged", None, {"claims_done": 1, "claims_total": 3}) == \
        {"stage": "verification", "completed": 1, "total": 3, "unit": "claims"}
    assert _research_progress("synthesize_sections", None, {}) == {"stage": "analysis"}
