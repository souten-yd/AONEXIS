"""調査の主張と検証の判定・根拠の紐付けが取りこぼさないこと（ID で結ぶ・全主張に判定か not_checked・各経路が保存する）。

目的: (1) 保存した主張と検証の原子を ID（文の指紋）で結び、言い換えた原子でも同じ文へ結ぶ。(2) 長いレポート（300 主張）でも打ち切らず、
全主張に判定か not_checked が付き、件数が合う。(3) ID の無い古い形のデータを読める。(4) OpenCode の前の調べ・MCP の精密調査・ワークフローも
research.from_chat の入口へ保存する（ローカルの情報源を使ったときは保存しない）。(5) 診断が件数・紐付け・未検証を出す。
評価: 隔離した data・LLM は注入した偽物・外への取得なし。
対象: feature:knowledge, file:backend/app/workflows/research_verify.py, file:backend/app/knowledge/research.py, file:backend/app/workflows/chat_persist.py, route:mcp-research-store
根拠: 2026-12-03 利用者「エビデンスの確認と紐付けデータの保存は重要」。文字列の近さの結び付けと先頭 200 件の打ち切りで、判定の無い主張が黙って残っていた。
"""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from app.config import data_dir
from app.knowledge import research, store
from app.workflows import research_verify as rv
from tests.test_research_evidence import fresh  # noqa: F401  (隔離した知識の data を使う fixture)

PAGE = "ワイヤレス給電の効率は、コイルの位置ずれが 5 mm を超えると 80 パーセントから急に下がる。" * 6


def run(coro):
    return asyncio.run(coro)


def _report(n: int) -> str:
    return "\n\n".join(f"項目{i}のコイルの位置ずれは {i + 1} mm を超えると効率が下がる。[1]" for i in range(n))


def _sources():
    return [{"reference_id": "R1", "title": "給電の効率", "url": "https://example.com/a", "excerpt_preview": PAGE[:80], "snippet": PAGE, "kind": "web"}]


def _verify(report: str, **kw) -> dict:
    return run(rv.verify_report(report, _sources(), complete=None, **kw))


def test_long_report_every_claim_gets_a_verdict_or_not_checked_and_ids_link():
    """300 主張: 打ち切らない。照合の予算（check_limit）を超えた分は not_checked で記録し、保存した主張の全部に判定か not_checked が付く。"""
    report = _report(300)
    out = _verify(report, check_limit=40)
    assert len(out["claims"]) == 300 and all(c["sid"] for c in out["claims"])
    assert out["counts"]["not_checked"] == 260 and sum(out["counts"].values()) == 300
    assert any(w["kind"] == "not_checked" and "260" in w["detail"] for w in out["gate"]["warnings"])   # 件数が表示に出る
    assert "予算超過で未検証 260 件" in out["report"]
    answer = report.replace("[1]", "[R1]") + "。" * 80
    done = rv.save_verified_research(conversation_id="", question="給電は？", answer=answer, web_sources=_sources(),
                                     verification={"claims": out["claims"]}, confidential=False)
    got = research.get(done["ref"])
    assert len(got["claims"]) == 300 and done["by_id"] == 300 and done["not_checked"] == 0
    labels = [c["verdict"]["label"] for c in got["claims"]]
    assert None not in labels and labels.count("not_checked") == 260
    assert all(c["checks"]["link"] == "id" and c["checks"]["atoms"][0]["evidence"] == ["e1"] for c in got["claims"])   # 根拠（evidence の id）まで結ぶ
    assert research.stats()["verdicts"]["pending"] == 0


def test_claims_are_the_sentences_themselves_and_link_to_the_saved_claims_by_id():
    """主張は報告の文そのもの（LLM で分けない）で、元の文の ID で保存した主張へ結ぶ。
    以前は LLM が言い換えて分けた原子を結ぶ試験だった。分解の LLM は 2026-12-25 にやめた（文がほぼそのまま返るのに 20〜30 秒かかった）。
    ID だけで全部が結ばれる、という元の期待は変えていない。"""
    par = "給電の効率は位置ずれ 5 mm で 80 % となる。[1] 整列すると位置ずれ 1 mm で 95 % となる。[1]"
    atoms = rv.claims_of(par)
    assert [a["cited"] for a in atoms] == [[1], [1]] and atoms[0]["sid"] != atoms[1]["sid"] and all(par[a["at"]:].startswith(a["text"][:8]) for a in atoms)
    saved = research.claims_from_answer(par.replace("[1]", "[R1]"), [{"id": "e1", "label": "R1", "excerpt": PAGE}])
    assert [a["sid"] for a in atoms] == [c["id"] for c in saved]
    claims = [{**a, "verdict": "supported", "facets": {"support": 1.0, "source_reliability": 0.9, "technical_accuracy": "ok", "applicability": "ok"},
               "reasons": [], "quote": ""} for a in atoms]
    verdicts, stat = rv.verdicts_for_saved(saved, claims)
    assert stat["by_id"] == 2 and stat["by_text"] == 0 and [v["label"] for v in verdicts] == ["supported", "supported"]


def test_every_item_of_the_overview_links_to_the_saved_claims_by_id():
    """「広く浅く」の一覧は、章の最初の項目も含めて、保存した主張と照合の結果が ID で結ばれる。
    2026-12-25 の実測で、見出しの直後の項目だけが結ばれず「未照合」と保存されていた（保存の側の文の分け方は、見出しから文の終わりまでを 1 文にする）。"""
    from app.workflows.research_check import Checker

    items = [("給電の効率は位置ずれ 5 mm で 80 % となる。", [(1, 1)]), ("位置を揃えると、ずれが抑えられる。効率は位置ずれ 1 mm で 95 % となる。", [(1, 2)]), ("センサで位置を合わせる方式である。", [(1, 3)])]

    async def judge(messages, *, max_tokens, response_format=None):
        n = messages[-1]["content"].count("根拠の文:")
        return "\n".join(f"{i} P 1.1" for i in range(1, n + 1))

    async def go():
        checker = Checker([{"title": "給電", "url": "https://example.com/a", "snippet": PAGE * 2}], judge)
        claims = checker.add("効率", items)
        await checker.settle()
        rows = list(map(checker.line, claims))
        return await checker.finish("## 結論\n\n" + rows[0] + "\n\n## 観点ごとの一覧\n\n### 効率\n\n" + rows[1] + "\n" + rows[2])

    out = run(go())
    saved = research.claims_from_answer(out["report"].split("## 検証の結果")[0].replace("[1]", "[R1]"), [{"id": "e1", "label": "R1", "excerpt": PAGE}])
    verdicts, stat = rv.verdicts_for_saved(saved, out["claims"])
    assert stat["by_id"] == 3 and [v["label"] for v in verdicts if v["label"] != "not_checked"] == ["partially_supported"] * 3


def test_old_data_without_ids_is_still_read_and_written():
    """ID の無い古い調査（claims に id なし）も get で ID が付き、ID を持つ判定・ID の無い古い検証の結果（文字列で結ぶ）のどちらも書ける。"""
    ev = [{"type": "web", "label": "R1", "title": "給電", "url": "https://example.com/old", "excerpt": PAGE[:60], "body": PAGE}]
    ans = "位置ずれが 5 mm を超えると効率が下がる [R1]。センサで位置を合わせるとずれを抑えられる [R1]。" + "。" * 80
    done = research.save(question="旧", answer=ans, evidence=ev)
    shard, doc_id = research.documents.parse_ref(done["ref"])

    def strip(meta):
        for c in meta["research"]["claims"]:
            c.pop("id", None)
            c.pop("at", None)
        return meta

    store.update_meta(shard, doc_id, strip)
    got = research.get(done["ref"])
    assert [c["id"] for c in got["claims"]] == [research.claim_id(c["text"]) for c in got["claims"]]
    new_style = [{"id": "c1", "sid": got["claims"][0]["id"], "text": "x", "verdict": "supported", "reasons": [],
                  "facets": {"support": 1.0, "source_reliability": 0.9, "technical_accuracy": "ok", "applicability": "ok"}}]
    legacy = [{"id": "c1", "text": "位置ずれが 5 mm を超えると効率が下がる", "verdict": "partially_supported", "reasons": [],
               "facets": {"support": 0.5, "source_reliability": 0.9, "technical_accuracy": "ok", "applicability": "ok"}}]
    out = rv.write_verdicts(done["ref"], new_style, ["R1"])
    assert out["by_id"] == 1 and out["not_checked"] == 1
    out = rv.write_verdicts(done["ref"], legacy, ["R1"])
    assert out["by_text"] == 1 and out["not_checked"] == 1
    labels = [c["verdict"]["label"] for c in research.get(done["ref"])["claims"]]
    assert labels == ["partially_supported", "not_checked"]


def test_unverified_run_marks_every_saved_claim_not_checked_with_reason():
    done = rv.save_verified_research(conversation_id="", question="Q", answer="位置ずれが 5 mm を超えると効率が下がる [R1]。" + "。" * 80,
                                     web_sources=_sources(), verification={"status": "unverified", "error": "X"}, confidential=False)
    got = research.get(done["ref"])
    assert [c["verdict"]["label"] for c in got["claims"]] == ["not_checked"] and "動かなかった" in got["claims"][0]["verdict"]["note"]


def test_every_research_route_saves_through_from_chat(monkeypatch):
    """OpenCode の前の調べ・MCP の精密調査・ワークフローも調査として保存する。ローカルの情報源を使ったときは保存しない。"""
    from app.workflows import chat_persist as cp

    monkeypatch.setattr(cp, "_is_confidential_conv", lambda conv_id: False)
    answer = "位置ずれが 5 mm を超えると効率が下がる [R1]。" + "。" * 80
    out = cp._save_code_research("c1", "給電は？", {"content": answer, "meta": {"sources": _sources()}})
    assert out and research.get(out["ref"])["created_by"] == "assistant"
    assert cp._save_code_research("c2", "給電は？", {"content": answer, "meta": {}}) is None            # 調べていない回は保存しない
    research.set_settings("off")
    assert cp._save_code_research("c3", "給電は？", {"content": answer, "meta": {"sources": _sources()}}) is None   # off は自動で残さない
    research.set_settings("deep")
    result = {"report": "位置ずれが 5 mm を超えると効率が下がる [1]。" + "。" * 80, "sources": [{"title": "給電", "url": "https://example.com/m", "snippet": PAGE}],
              "research": {"verification": {"claims": []}}}
    mcp = rv.save_deep_result("給電は？", result, created_by="mcp", local_sources=False)
    assert research.get(mcp["ref"])["created_by"] == "mcp"
    wf = rv.save_deep_result("給電は？", result, created_by="workflow", local_sources=False)
    assert research.get(wf["ref"])["created_by"] == "workflow"
    assert rv.save_deep_result("給電は？", result, created_by="mcp", local_sources=True) is None        # 守る資料に触れうる情報源は保存しない


def test_diagnose_reports_counts_and_warns_about_unjudged_claims():
    assert research.diagnose()[0] is True
    ev = [{"type": "web", "label": "R1", "title": "給電", "url": "https://example.com/d", "excerpt": PAGE[:60], "body": PAGE}]
    done = research.save(question="診断", answer="位置ずれが 5 mm を超えると効率が下がる [R1]。" + "。" * 80, evidence=ev)
    ok, text = research.diagnose()
    assert ok == "warn" and "調査 1 件・主張 1" in text and "未判定 1" in text
    rv.write_verdicts(done["ref"], [], ["R1"], "検証なし")
    ok, text = research.diagnose()
    assert ok is True and "未検証 1" in text
