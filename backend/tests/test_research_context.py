"""Deep Research 段 1（資料の渡し方）の回帰試験。

目的: 本文の先頭 6,000 字切りをやめ、関連する塊・学びのメモ・章ごとの渡し分け・文脈超過の切り詰め・探索の停止が働くこと、
および context_mode=False では従来の挙動のままであること（段ごとに入・切で物差しを比べるため）。
根拠: docs/PLAN-deepresearch-product-level.md 段 1（OSS 調査 1・2・3・6）。模擬の LLM・取得だけを使い、外へは出ない。
"""
import asyncio
import json

from app.workflows import research_context as rc
from app.workflows.deep_research import run_deep_research

NEEDLE = "ニッケル合金の透磁率は 4,321 である"


def run(coro):
    return asyncio.run(coro)


def test_validate_note_rejects_bad_refs_marks_and_numbers():
    passages = {1: "銅の導電率は 5.8e7 S/m で、厚み 35 um。", 2: "別の資料"}
    assert rc.validate_note({"text": "導電率は 5.8e7 S/m[1]", "refs": [1]}, passages) == {"text": "導電率は 5.8e7 S/m", "refs": [1], "conditions": ""}
    assert rc.validate_note({"text": "導電率は 5.8e7 S/m", "refs": [1]}, passages)            # 印が無くても refs があれば通る
    assert rc.validate_note({"text": "x [2]", "refs": [1]}, passages) is None                # 印の集合と refs の食い違い
    assert rc.validate_note({"text": "x", "refs": [9]}, passages) is None                     # 範囲外の番号
    assert rc.validate_note({"text": "導電率は 9.9e9 S/m", "refs": [1]}, passages) is None    # 引用先に無い数値
    assert rc.validate_note({"text": "x", "refs": []}, passages) is None


def test_pick_passages_finds_text_beyond_first_6000_chars():
    text = ("無関係な文です。" * 1500) + NEEDLE + "。" + ("別の無関係な文です。" * 500)
    assert text.index(NEEDLE) > 6000
    picked = run(rc.pick_passages("ニッケル合金の透磁率", text, 1500))
    assert NEEDLE in picked and len(picked) <= 1500 + 400


def test_complete_shrinking_retries_only_on_context_errors():
    sizes = []

    async def complete(messages, **kw):
        sizes.append(len(messages[0]["content"]))
        if len(sizes) < 3:
            raise RuntimeError("request exceeds the available context size")
        return "ok"

    out = run(rc.complete_shrinking(complete, lambda sc: [{"role": "user", "content": "x" * int(1000 * sc)}], max_tokens=10))
    assert out == "ok" and sizes == [1000, 600, 350]

    async def broken(messages, **kw):
        raise ValueError("boom")

    try:
        run(rc.complete_shrinking(broken, lambda sc: [{"role": "user", "content": "x"}], max_tokens=10))
        raise AssertionError("should raise")
    except ValueError:
        pass


def _harness(prompts, *, overflow_first=False, fetch_text=None):
    state = {"overflow": overflow_first}

    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({"objective": "合金の透磁率", "sub_questions": ["透磁率は", "比較は"], "search_queries": ["alloy permeability", "alloy data"],
                               "evaluation_criteria": [], "source_types": ["web"]})
        if name == "deep_research_assessment":
            return json.dumps({"sufficient": False, "coverage_score": 40, "gaps": [], "contradictions": [], "next_queries": ["alloy more"]})
        if name == "deep_research_notes":
            return json.dumps({"notes": [{"text": f"{NEEDLE}[1]", "refs": [1]}, {"text": "根拠の無い数値 99999[1]", "refs": [1]}]})
        prompts.append(messages[-1]["content"])
        if state["overflow"]:
            state["overflow"] = False
            raise RuntimeError("context length exceeded")
        return "## 分析\n\n透磁率を確認した。[1][2]\n\n比較した。[1][3]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def web(query, limit):
        if "more" in query:
            return []          # 2 ラウンド目は新しい資料が出ない
        return [{"title": f"W{i}", "url": f"https://w{i}.test/a", "snippet": "要約 " * 60} for i in range(4)]

    async def academic(query, limit):
        return []

    async def fetch(url, limit):
        base = fetch_text or (("無関係な文です。" * 1500) + NEEDLE + "。" + ("別の文です。" * 300))
        return base[:limit]

    return complete, web, academic, fetch


def test_context_mode_passes_relevant_chunks_notes_and_stops_when_nothing_new():
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts)
    result = run(run_deep_research("合金の透磁率", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=True, max_rounds=4))
    r = result["research"]
    assert r["rounds"] == 2 and r["stop"]["reason"] == "no_new_queries"   # 新しい情報が出なければ止まる（同じ検索語しか残らない）
    assert r["notes"]["calls"] == 1 and r["notes"]["raw"] == 2 and r["notes"]["kept"] == 1         # 数値が根拠に無いメモは捨てられる
    section_prompts = [p for p in prompts if "章だけを書いて" in p]
    assert len(section_prompts) >= 6
    assert all(NEEDLE in p for p in section_prompts)                    # 6,000 字より後ろの塊が渡る
    assert all("学びのメモ" in p for p in section_prompts)
    ctx = r["citation_metrics"]["context"]
    assert ctx["notes"] == 1 and ctx["notes_refs"] >= 1
    assert all("fulltext" not in s and len(str(s.get("snippet", ""))) <= 12_000 for s in result["sources"])


def test_legacy_mode_cuts_at_6000_and_makes_no_note_calls():
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts)
    result = run(run_deep_research("合金の透磁率", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=False, max_rounds=2))
    assert result["research"]["notes"] is None
    assert not any(NEEDLE in p for p in prompts if "章だけを書いて" in p)


def test_context_overflow_in_section_retries_with_less_material():
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts, overflow_first=True)
    result = run(run_deep_research("合金の透磁率", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=True, max_rounds=2))
    assert result["research"]["citation_metrics"]["completed_sections"] == 6
    sizes = [len(p) for p in prompts if "章だけを書いて" in p]
    assert min(sizes[:2]) < max(sizes)   # 超過後のやり直しは小さい


# ---- 2026-12-06 直し: 条件・元の塊つきのメモ・止め条件・塊のみ・要約の途切れ ----

def test_notes_carry_conditions_and_original_excerpt_and_are_rendered():
    passages = {1: "銅箔の導電率は 5.8e7 S/m（20 度・焼鈍後）。別の文。"}
    ok = rc.validate_note({"text": "導電率は 5.8e7 S/m", "refs": [1], "conditions": "20 度・焼鈍後"}, passages)
    assert ok["conditions"] == "20 度・焼鈍後"
    assert rc.validate_note({"text": "導電率は 5.8e7 S/m", "refs": [1], "conditions": "測定温度 99 度"}, passages) is None   # 条件の数値も根拠に無ければ捨てる

    async def complete(messages, *, max_tokens, response_format=None):
        return json.dumps({"notes": [{"text": "導電率は 5.8e7 S/m[1]", "refs": [1], "conditions": "20 度"}]})

    text = "前置き。" * 50 + "銅箔の導電率は 5.8e7 S/m（20 度・焼鈍後）。" + "後書き。" * 50
    notes, st = run(rc.extract_notes(complete, "銅の導電率", [("k1", {"title": "T"}, text)]))
    assert st["kept"] == 1 and "5.8e7" in notes[0]["excerpt"] and notes[0]["conditions"] == "20 度"
    memo, refs = rc.render_notes(notes, {"k1": 1}, "導電率")
    assert "条件: 20 度" in memo and "元の塊:" in memo and "5.8e7" in memo and refs == {1}


def test_chunks_only_makes_no_note_calls_and_prompts_have_no_memo():
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts)
    result = run(run_deep_research("合金の透磁率", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=True, chunks_only_mode=True, max_rounds=2))
    r = result["research"]
    assert r["notes"] is None and r["chunks_only"] is True
    section_prompts = [p for p in prompts if "章だけを書いて" in p]
    assert section_prompts and all("学びのメモ" not in p and NEEDLE in p for p in section_prompts)
    both = run(run_deep_research("合金の透磁率", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                 verify=False, context_mode=True, max_rounds=2))
    assert both["research"]["notes"]["calls"] >= 1 and both["research"]["chunks_only"] is False


def test_stops_after_two_rounds_without_new_notes_ignoring_self_score():
    state = {"n": 0}
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts)

    async def web2(query, limit):   # 毎ラウンド新しい資料は出るが、メモは 1 周目だけ（2 周目以降は空）
        state["n"] += 1
        return [{"title": f"R{state['n']}-{i}", "url": f"https://r{state['n']}-{i}.test/a", "snippet": "要約 " * 60} for i in range(3)]

    async def complete2(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_assessment":
            return json.dumps({"sufficient": True, "coverage_score": 0, "gaps": [], "contradictions": [], "next_queries": [f"more {state['n']}"]})
        if name == "deep_research_notes":
            state["calls"] = state.get("calls", 0) + 1
            notes = [{"text": f"{NEEDLE}[1]", "refs": [1], "conditions": ""}] if state["calls"] == 1 else []
            return json.dumps({"notes": notes})
        return await complete(messages, max_tokens=max_tokens, response_format=response_format)

    result = run(run_deep_research("合金の透磁率", complete=complete2, web_search=web2, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=True, max_rounds=6))
    r = result["research"]
    assert r["stop"]["reason"] == "no_new_notes_2_rounds" and r["rounds"] == 3   # sufficient=True でも止まらず、メモが 2 周出なかった所で止まる
    assert any("coverage" in e.get("phase", "") for e in r["stage_log"])


def test_continuation_joins_mid_sentence_and_truncated_summary_is_rewritten():
    from app.workflows import deep_research as dr

    assert dr._merge_continuation("本文の途中で高速", "化された。") == "本文の途中で高速化された。"
    assert dr._merge_continuation("文が完結した。", "次の文。") == "文が完結した。\n\n次の文。"
    prompts: list[str] = []
    complete, web, academic, fetch = _harness(prompts)
    calls = {"summary": 0}

    async def complete3(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if response_format is None and "「## エグゼクティブサマリー」章だけ" in user:
            calls["summary"] += 1
            if "800字以内" in user:
                return "## エグゼクティブサマリー\n\n簡潔な結論。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
            return "## エグゼクティブサマリー\n\n- 結論1。[1]\n- 結論"   # 印が無い（途切れ）
        if response_format is None and "途切れました" in user:
            return "の続きだが印が無い"
        return await complete(messages, max_tokens=max_tokens, response_format=response_format)

    completed = []

    def progress(phase, _label, _round, details):
        if phase == "synthesize_sections":
            metric = details["research_progress"]
            completed.append((metric["completed"], metric["total"]))

    result = run(run_deep_research("合金の透磁率", complete=complete3, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, context_mode=True, max_rounds=2, progress=progress))
    assert "簡潔な結論" in result["report"] and result["research"]["citation_metrics"]["summary_repaired"] is True
    assert completed == [(n, 6) for n in range(7)]
