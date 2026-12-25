"""DeepResearch の引用の正しさの物差し・書いた後の出典の付け直し・単位の確かめ。

目的: (1) 引用の精度・再現（ALCE の考え方）を、照合の結果の再利用だけで数えること。(2) 支えていない引用を外し、支える資料があれば付け替え・足すこと
（照合していない文・支えを確かめていない文には付けない）。(3) 単位の取り違えを決まりだけで疑うこと（数値は直さない）。LLM の呼び出しは増やさない。
評価: 精度・再現が手計算の値と一致する。外す・足す・残すが決めた規則どおり。照合していない文へは出典が付かない。保存済みの本文（公開の Web の資料）でも
前後の物差しが動く。単位の疑いは作った誤りを拾い、正しい記述を拾わない。
対象: file:backend/app/workflows/research_citations.py, file:backend/app/workflows/research_units.py, file:backend/app/workflows/research_check.py, route:mcp-research
根拠: 2026-12-04 外部調査（ALCE の citation precision・recall、FACT・VeriScore、post-hoc citation）と、出典の付いた文の割合 0.68→0.53 の悪化（引用を安易に消さない）。
"""
import json
import pathlib

import pytest

from app.workflows import research_citations as rc
from app.workflows import research_quality as rq
from app.workflows import research_units as ru
from tests.research_fakes import FakeLlm, checked


def claim(text, cited, verdict, **kw):
    from app.knowledge import research

    base = {"id": "c", "sid": research.claim_id(text), "text": text, "cited": cited, "verdict": verdict, "by": "llm", "flags": [], "ref": None}
    base.update(kw)
    return base


S1 = "厚さ2.25 μmのMXene薄膜は45 dBの遮蔽効果を示した。"
S2 = "グラフェン膜は30 dBの遮蔽効果を示した。"
S3 = "銅箔は高い導電率を持つことが知られている。"
S4 = "銀ナノワイヤ膜は25 dBの遮蔽効果を示した。"


def test_claim_support_reads_per_source_then_falls_back_to_ref():
    assert rc.claim_support(claim(S1, [1, 2], "supported", per_source={"1": "supported", "2": "not_found", "3": "inferred"})) == {1: True, 2: False, 3: None}
    assert rc.claim_support(claim(S1, [1, 2], "supported", ref=2)) == {2: True}              # 古い記録: 最も支えた出典だけ分かる
    assert rc.claim_support(claim(S1, [1, 2], "not_found")) == {1: False, 2: False}          # 古い記録: 全体が not_found なら全部支えない
    assert rc.claim_support(claim(S1, [1], "not_found", by="fallback")) == {}                # LLM の判定ではないものは信じない
    assert rc.claim_support(claim(S1, [1], "unverifiable")) == {}


def test_precision_and_recall_match_hand_count():
    body = f"{S1}[1][2]\n\n{S2}[2]\n\n{S3}[1]\n\n{S4}\n"
    claims = [claim(S1, [1, 2], "supported", per_source={"1": "supported", "2": "not_found"}),
              claim(S2, [2], "not_found", per_source={"2": "not_found", "3": "supported"}),
              claim(S4, [3], "supported", per_source={"3": "supported"})]
    sc = rc.citation_scores(rq.fact_sentences(body), claims)
    # 照合した引用: S1[1]=支える・S1[2]=支えない・S2[2]=支えない（S3 は照合していないので数えない）→ 1/3
    assert (sc["citations_judged"], sc["citations_supported"], sc["citation_precision"]) == (3, 1, 0.333)
    # 支える資料がある文: S1（[1] が引用済み）・S4（[3] が未引用）→ 再現 1/2。S2 は supported の主張が無い
    assert (sc["recall_sentences"], sc["recall_hit"], sc["citation_recall"]) == (2, 1, 0.5)


def test_fix_removes_unsupported_swaps_and_adds_only_checked_support():
    body = f"{S1}[1][2]\n\n{S2}[2]\n\n{S3}[1]\n\n{S4}\n\n{S1.replace('45', '50')}\n"
    claims = [claim(S1, [1, 2], "supported", per_source={"1": "supported", "2": "not_found"}),
              claim(S2, [2], "supported", per_source={"2": "not_found", "3": "supported"}, ref=3),
              claim(S4, [3], "supported", per_source={"3": "supported"}, ref=3)]
    out, st = rc.fix_citations(body, claims, 3)
    assert f"{S1}[1]\n" in out and "[1][2]" not in out                 # 支えない [2] を外す（[1] が支えるので文の引用は残る）
    assert f"{S2}[3]" in out and "[2]" not in out.split(S2)[1][:6]      # 付け替え: [2] を外して支える [3]
    assert f"{S3}[1]" in out                                           # 照合していない文は触らない
    assert f"{S4}[3]" in out                                           # 引用の無い文へ、照合で supported の出典を足す（post-hoc）
    assert "50 dB" in out and "50 dBの遮蔽効果を示した。\n" in out + "\n"   # 照合していない文（主張が無い）へは付けない
    assert (st["removed"], st["added"], st["swapped_sentences"]) == (2, 2, 1)
    assert st["after"]["citation_precision"] == 1.0 and st["after"]["citation_recall"] == 1.0
    assert st["before"]["citation_precision"] < st["after"]["citation_precision"]


def test_sole_unsupported_citation_is_kept_by_default():
    body = f"{S2}[2]\n"
    claims = [claim(S2, [2], "not_found", per_source={"2": "not_found"})]
    kept, st = rc.fix_citations(body, claims, 3)
    assert kept == body and st["unsupported_kept"] == 1 and st["removed"] == 0
    dropped, st2 = rc.fix_citations(body, claims, 3, drop_sole=True)
    assert "[2]" not in dropped and st2["removed"] == 1 and st2["sentences_left_uncited"] == 1


def test_partial_and_unchecked_claims_never_add_citations():
    body = f"{S2}\n\n{S4}\n"
    claims = [claim(S2, [1], "partially_supported", per_source={"1": "partially_supported"}, ref=1),     # 部分的な支持は付けない
              claim(S4, [1], "not_checked", by="none")]                                                    # 時間切れで照合していない
    out, st = rc.fix_citations(body, claims, 3)
    assert out == body and st["added"] == 0
    flagged = [claim(S2, [1], "supported", per_source={"1": "supported"}, flags=["fabricated_quote"])]    # 引用が本文に無い supported も付けない
    assert rc.fix_citations(body, flagged, 3)[0] == body


def test_unit_checks_catch_made_up_errors_and_pass_correct_text():
    kinds = lambda t: {s["kind"] for s in ru.sentence_suspects(t)}  # noqa: E731
    assert kinds("周波数は5 mmで測定した。") == {"dimension_mismatch"}
    assert kinds("膜の厚さは10 GHzである。") == {"dimension_mismatch"}
    assert kinds("テラヘルツ帯（0.2〜1.6 GHz）で測定した。") == {"band_mismatch"}
    assert kinds("GHz帯（8〜12 MHz）で測定した。") == {"band_mismatch"}
    assert kinds("MXene薄膜の厚さは25 mmである。") == {"thin_film_thickness"}
    assert len(ru.sentence_suspects("テラヘルツ帯（0.2〜1.6 GHz）で測定した。")) == 1   # 範囲は 1 件
    for ok in ("厚さ2.25 μmのMXene薄膜がGHz帯（8.2–40 GHz）で遮蔽効果（SE）45 dBを達成した。", "ミリ波帯（24〜100 GHz）の遮蔽効果は60 dBである。",
               "0.5〜25 μmの厚さで60 dB以上の減衰を示す。", "SE（1 μmで70 dB）を実現した。", "Xバンド（8.2〜12.4 GHz）で測定した。", "熱伝導率は5 W/mKである。"):
        assert kinds(ok) == set(), ok


def test_source_prefix_mismatch_is_flagged_but_matching_source_is_not():
    sources = [{"snippet": "The thin film has a thickness of 45 um and an SE of 40 dB. " * 3}, {"snippet": "The foil is 45 mm thick. " * 3}]
    wrong = ru.unit_suspects("この薄膜の厚さは45 mmであると報告されている。[1]\n", sources)
    assert "source_prefix" in [s["kind"] for s in wrong] and "45 μm" in [w for w in wrong if w["kind"] == "source_prefix"][0]["detail"].replace("um", "μm")
    assert ru.unit_suspects("この薄膜の厚さは45 μmであると報告されている。[1]\n", sources) == []             # 一致
    assert "source_prefix" not in {s["kind"] for s in ru.unit_suspects("この箔の厚さは45 mmであると報告されている。[1][2]\n", sources)}          # 他の引用先に同じ値があれば出さない


def test_unsupported_citations_are_removed_without_extra_llm_calls():
    """引用先ごとの判定は照合の副産物で、LLM の呼び出しは増えない。文を支えない引用だけを外し、支える引用は残す。"""
    sources = [{"title": "a", "url": "https://doi.org/a", "snippet": "The alpha film reached a shielding effectiveness of 45 dB at 2.25 um thickness. " * 4},
               {"title": "b", "url": "https://doi.org/b", "snippet": "A report about unrelated copper pricing and logistics in the market. " * 6}]
    llm = FakeLlm()      # 見せられた最初の文（資料 1）だけを根拠に挙げる
    out = checked([("alphaフィルムは厚さ2.25 umで遮蔽効果45 dBを示した。", [1, 2])], sources, llm)
    assert out["claims"][0]["per_source"] == {"1": "supported", "2": "not_found"} and len(llm.calls) == 1
    body = out["report"].split("## 検証の結果")[0]
    assert "[1]" in body and "[2]" not in body
    assert out["quality"]["citation_precision"] == 1.0


EVAL = pathlib.Path.home() / "ControlDeck-評価" / "DeepResearch-比較スクリプト"


@pytest.mark.skipif(not (EVAL / "2026-12-04-照合効率" / "radiance-new2.json").exists(), reason="保存済みの評価データが無い環境")
@pytest.mark.parametrize("name,claims_f,src_f", [("radiance", "radiance-new2.json", "radiance-before.json"), ("qwenfn", "fn-new.json", "qwenfn-before.json")])
def test_saved_real_reports_move_the_metrics(name, claims_f, src_f):
    """保存済みの本文（公開の Web の資料の調査）。前の物差しが 0.6〜0.9 で、付け直しで精度・再現が上がり、出典の付いた文の割合は下がらない。"""
    r = json.load(open(EVAL / "2026-12-04-照合効率" / claims_f))
    sources = json.load(open(EVAL / src_f))["sources"][:36]
    body = r["report"].split("\n## 検証の結果")[0]
    out, st = rc.fix_citations(body, r["claims"], len(sources))
    b, a = st["before"], st["after"]
    assert 0.5 < b["citation_precision"] < 0.9 and 0.7 < b["citation_recall"] < 0.95
    assert a["citation_precision"] > b["citation_precision"] and a["citation_recall"] >= b["citation_recall"]
    assert st["added"] > 0 and st["removed"] > 0
    assert rq.report_metrics(out, len(sources))["cited_sentence_ratio"] >= rq.report_metrics(body, len(sources))["cited_sentence_ratio"]
    assert ru.unit_suspects(out, sources) is not None
