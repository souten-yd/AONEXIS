"""DeepResearch の照合の部品（数値・物理式の決まりの検査、主張の判定、出典の番号の崩れ、品質の関門、保存への書き出し、検索の回数の台帳）。

目的: 外部評価（2026-12-03）で見つかった生成側の数値の誤り（比の 1000 倍・反射損失と反射率の混同・銅箔の吸収損失の過小評価・
dB の割合）を止めること、正しい言い換えを落とさないこと、架空の引用を通さないこと、LLM の失敗を黙らないこと、「根拠が見当たらない」の理由を空にしないこと。
評価: 誤りは contradicted で関門が「要確認」を返し、正しい主張（式で導ける・原文に明記）は止めない。LLM は偽物。
対象: file:backend/app/workflows/research_verify.py, file:backend/app/workflows/research_numbers.py, file:backend/app/workflows/research_check.py, route:mcp-research
根拠: 2026-12-03 利用者の DeepResearch 外部評価（EMI 遮蔽材料・411 主張。15Ω/sq 対 0.97mΩ/sq を約 15 倍・17µm 銅箔 1GHz を 3〜5dB と誤記）と、
  実レポート（2026-12-02 の EMI 遮蔽・51,287 字・主張 1,073 件）で出た not_checked 827 件・誤検出 2・見逃し 1。
2026-12-25: 文を書き写させる照合・まとめて聞く形・段ごとの検索の予約・追加検索・広い再判定の試験は、照合を「番号 判定 文の番号」の短い返事へ替えたので消した
  （同じ約束の試験は test_research_check と test_research_match）。
"""
from app.workflows import research_numbers as rn
from app.workflows import research_verify as rv
from tests.research_fakes import FakeLlm, checked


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


def test_the_search_ledger_stops_at_the_total_and_records_it():
    ledger = rv.BudgetLedger(24)
    assert sum(ledger.take() for _ in range(40)) == 24 and ledger.left() == 0
    assert ledger.snapshot() == {"total": 24, "allocated": {"overview": 24}, "used": {"overview": 24}}      # 画面と保存が読む形
    assert not rv.BudgetLedger(0).take()


def test_paraphrase_is_supported_and_derived_and_error_are_separated():
    """言い換えは支持のまま。式で導ける主張は derived、式と合わない主張は contradicted（どちらも LLM に聞かない）。"""
    source = [{"title": "Shielding paper", "url": "https://doi.org/x", "snippet": "Interlayer scattering creates additional conduction paths in the laminate. Copper is used as the reference. " * 4}]
    llm = FakeLlm()
    out = checked([("層間の散乱と追加の伝導経路が生じる", [1]), ("17µm の銅の吸収損失は 1GHz で約 71dB", [1]), ("17µm の銅の吸収損失は 1GHz で 4dB", [1])], source, llm)
    same, derived, wrong = out["claims"]
    assert same["verdict"] == "supported" and same["facets"]["source_tier"] == "paper" and same["evidence"]["quote"] in source[0]["snippet"]
    assert derived["verdict"] == "derived" and derived["derivation"]["value"] > 70
    assert wrong["verdict"] == "contradicted" and wrong["facets"]["technical_accuracy"] == "error"
    assert "4dB" not in " ".join(llm.of("verify")) and "71dB" not in " ".join(llm.of("verify"))
    body = out["report"].split("## 検証の結果")[0]
    assert "約 71dB" in body and "4dB" not in body and out["counts"]["derived"] == 1


def test_a_citation_that_does_not_exist_never_stays_in_the_report():
    """存在しない出典を引く文は、LLM に聞かずに本文から外して一覧に出す。もし本文に残れば、関門が「要確認」にする。"""
    source = [{"title": "p", "url": "https://x.example/a", "snippet": "The measured shielding effectiveness was 72 dB for the film. " * 4}]
    llm = FakeLlm()
    out = checked([("遮蔽効果は 72 dB だった。", [9])], source, llm)
    assert "invalid_citation" in out["claims"][0]["flags"] and out["claims"][0]["verdict"] != "supported" and llm.calls == []
    body, _, result = out["report"].partition("## 検証の結果")
    assert "72 dB" not in body and "[9]" not in body and "72 dB" in result
    assert rv.quality_gate(out["claims"], [], [])["status"] == "needs_review"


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
    assert set(first["scores"]) <= {"support", "source_reliability", "technical_accuracy", "applicability"} and first["by"] == "deep_research_verify"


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
    # 照合の段: 引用が無く、時間の予算が 0 で、LLM が無くても、決まりの検査は走る
    text = "これらの数値は、同厚みの金属箔（17 µmの銅箔は高周波で概算して約3〜5 dBの吸収＋反射）を大幅に上回る。"
    out = checked([(text, [])], [], FakeLlm(replies={"verify": AssertionError("LLM は呼ばれない")}), budget_s=0)
    assert out["counts"]["contradicted"] == 1 and out["counts"][rv.NOT_CHECKED] == 0


def test_claims_without_a_source_or_its_text_are_decided_without_the_llm():
    """引用の無い文と、本文を取れなかった資料を引く文は、LLM に聞かずに決める。支持とは数えず、理由を必ず付ける。"""
    llm = FakeLlm()
    out = checked([("この方式は一般に広く使われていると言われている。", []), ("この複合膜は 44 dB の遮蔽効果を示す。", [1])], [{"title": "t", "url": "u", "snippet": "短い"}], llm, budget_s=0)
    assert [c["verdict"] for c in out["claims"]] == ["not_found", "unverifiable"] and out["counts"][rv.NOT_CHECKED] == 0 and llm.calls == []
    assert all(c["reasons"] and all(c["reasons"]) for c in out["claims"]) and out["counts"]["supported"] == 0


def test_important_claims_are_checked_first():
    assert rv.claim_priority({"text": "膜は 44 dB で、既存より 3 倍高いので採用を推奨する", "cited": [1]}) > rv.claim_priority({"text": "構造は柔軟である", "cited": []})
    assert rv.claim_priority({"text": "構造は柔軟である", "cited": [1], "lead": True}) > rv.claim_priority({"text": "膜は 44 dB で、既存より 3 倍高い", "cited": [1]})      # 冒頭の結論


def test_llm_failures_are_counted_marked_and_reach_gate_and_report():
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB shielding effectiveness in the test. " * 6}]
    out = checked([("この複合膜は 44 dB の遮蔽効果を示す。", [1]), ("別の複合膜は 55 dB の遮蔽効果を示す。", [1])], source, FakeLlm(replies={"verify": RuntimeError("応答の形が違う")}))
    assert all(c["by"] == "fallback" for c in out["claims"]) and out["health"]["fallback"] == 2
    assert out["gate"]["status"] == "unverified" and any(b["kind"] == "llm_all_failed" for b in out["gate"]["blockers"])
    assert any(w["kind"] == "llm_fallback" for w in out["gate"]["warnings"]) and "LLM の判定に失敗" in out["report"]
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
    # 実際に流す: LLM が食い違うと判定した文は、削られても warnings に残る
    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The lattice MXene film reached up to 81.5 dB at 17 um. " * 6}]
    out = checked([("MXene 膜は 92 dB の遮蔽効果を示す。", [1])], source, FakeLlm(verdict=lambda _claim: "C"))
    assert "92 dB" not in out["report"].split("## 検証の結果")[0] and any(w["kind"] == "contradicted_fixed" for w in out["gate"]["warnings"])


def test_broken_citation_marks_are_counted_and_warned():
    report = "[RD]の薄膜は厚み 15 µm である。[RD] 根拠[RA]は別の値を示す。[100] また [0] もある。[2]"
    issues = rv.citation_issues(report, 36)
    assert issues["letter"] == 3 and issues["out_of_range"] == 2 and issues["total"] == 5
    out = checked([("[RD]の薄膜は厚み 15 µm である。", [1])], [{"title": "t", "url": "u", "snippet": "x" * 100}])
    assert any(w["kind"] == "broken_citations" and "1 件" in w["detail"] for w in out["gate"]["warnings"]) and "出典の番号が壊れている" in out["report"] and "[RD]" not in out["report"]


def test_not_found_always_carries_a_reason_naming_the_source():
    source = [{"title": "Shielding review", "url": "https://doi.org/c", "snippet": "Some unrelated discussion about polymer processing. " * 8}]
    out = checked([("この複合膜は 44 dB の遮蔽効果を示す。", [1]), ("別の複合膜は 55 dB の遮蔽効果を示す。", [1])], source, FakeLlm(verdict=lambda _claim: "N"))
    assert len(out["claims"]) == 2
    for c in out["claims"]:
        assert c["verdict"] == "not_found" and any("Shielding review" in r and "見当たらなかった" in r for r in c["reasons"])


def test_research_progress_tolerates_missing_counters():
    # 目的: 通知の欠けで進捗の送出が落ちないこと（claims_done / sections_done が無くても工程だけ返す）。
    from app.workflows.deep_research import _research_progress
    assert _research_progress("verify_judged", None, {"claims_total": 3}) == {"stage": "verification"}
    assert _research_progress("verify_judged", None, {"claims_done": 1, "claims_total": 3}) == \
        {"stage": "verification", "completed": 1, "total": 3, "unit": "claims"}
    assert _research_progress("synthesize_sections", None, {}) == {"stage": "analysis"}
