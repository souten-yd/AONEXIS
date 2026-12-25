"""Deep Research の修正への 2 回目の評価の指摘の試験（書けた章を捨てない・本文を消さない・止める条件・根拠の抜き出し・比の検査）。

目的: (A1) 章全体を囲みで返す・太字の 1 行だけの返事を「本文なし」として捨てない (A2) 本文や JSON に出てくる </think> で、その前を消さない
  (A3) 「しっかり」（前の広く浅く）は充足で止めない・「とことん」は一次資料だけを足りていると数える・同じ組織のサイトを別と数えない
  (B1) 抜き出しは点の高い文から枠まで取る (B2) 追加で取った本文で元の根拠を消さない (B3) LAN のランタイムには思考を切る引数を送る
  (B4) 物の性質の説明を「確かめられない」と読まない (B5) 小さい不具合 6 つ (B6) 比の検査の誤検知を減らす。
評価: LLM・検索・送信は偽物。報告・記録・送る中身を見る。直す前の版（21ac1123）では落ちる。
根拠: 2026-12-23 別のチームによる 2 回目の評価（21ac1123 に対する指摘）。
対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_verify.py file:backend/app/workflows/research_numbers.py
  file:backend/app/workflows/research_budget.py file:backend/app/workflows/research_concepts.py file:backend/app/models_mgmt/thinking.py file:backend/app/models_mgmt/runtime_provider.py
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.models_mgmt import runtime_provider as rp
from app.models_mgmt import thinking
from app.workflows import deep_research as dr
from app.workflows import research_budget as rbud
from app.workflows import research_concepts as rcon
from app.workflows import research_numbers as rn
from app.workflows import research_verify as rv
from tests.test_research_evidence_share import assess, src
from tests.test_research_lost_chapters import GOOD_ASSESS, PLAN, fake_llm, research, slow_recheck_case, title_of
from tests.test_research_review_fixes import LOCAL, OUTSIDE, fake_llm_with, send

LAN = "http://192.168.50.9:18080/v1"


def run(coro):
    return asyncio.run(coro)


# ---- A1. 囲みと太字 ----

@pytest.mark.parametrize("wrap", [
    "```markdown\n## {t}\n\n{b}\n{m}\n```", "```markdown\n## {t}\n\n{b}\n```\n{m}", "```md\n## {t}\n\n{b}\n\n```python\nx = 1\n```\n\n終わり。[1]\n```\n{m}", "```\n## {t}\n\n{b}\n```\n{m}",
    "## {t}\n\n```markdown\n{b}\n```\n{m}", "~~~markdown\n## {t}\n\n{b}\n~~~\n{m}"])
def test_chapters_wrapped_in_a_fence_are_kept_without_the_fence(wrap):
    base = fake_llm()

    async def complete(messages, *, max_tokens, response_format=None):
        title = title_of(messages) if response_format is None else ""
        if not title:
            return await base(messages, max_tokens=max_tokens, response_format=response_format)
        own = "".join(chr(0x4E00 + (sum(map(ord, title)) * 97 + i * 131) % 5000) for i in range(30))      # 章ごとに違う文（同じ事実としてまとめられない）
        return wrap.format(t=title, b=f"{title}では、{own}を確かめた。[1][2]", m=dr.SECTION_COMPLETE)

    out, _ = research(complete)
    metrics = out["research"]["citation_metrics"]
    assert metrics["missing_sections"] == [] and metrics["completed_sections"] == 6
    assert "```markdown" not in out["report"] and "~~~" not in out["report"] and "```md" not in out["report"]
    assert out["report"].count("## 主要分析") == 1 and "主要分析では、" in out["report"] and out["report"].count("```") % 2 == 0
    assert out["research"]["verification"]["claims_checked"] >= 6          # 囲みの中のままだと、照合の文にも数えられない


def test_a_wrong_sentence_is_deleted_without_asking_for_a_whole_rewrite():
    """計算と合わない文は、その文だけが決まりで消え、ほかの文と見出しは残る。全体の書き直しは頼まない。
    以前は「書き直しの返事が囲みで返っても囲みが残らない」の試験だった。書き直し自体を 2026-12-25 にやめた（6 回中 5 回が不採用で、新しい誤りの元にもなる）。
    誤りの文が残らない・見出しが 1 つ・囲みが無い、という元の期待は変えていない。"""
    report = "## 結論\n\n17µm の銅箔の吸収損失は 1GHz で 3dB である。[1]\n\n" + "\n\n".join(f"{w}は大気の熱を使う方式だと説明されている。[1]" for w in ("給湯機", "暖房機", "乾燥機"))
    asked: list[str] = []

    async def complete(messages, *, max_tokens, response_format=None):
        asked.append(messages[0]["content"])
        return "{}" if response_format else ""

    out = run(rv.verify_report(report, [{"title": "a", "url": "https://a.test", "snippet": "給湯機と暖房機と乾燥機は大気の熱を使う方式だと説明されている。" * 9}], complete=complete))
    body = out["report"].split("## 検証の結果")[0]
    assert "3dB" not in body and all(w in body for w in ("給湯機", "暖房機", "乾燥機")) and "```" not in body and out["report"].count("## 結論") == 1
    assert not out["revised"] and not any("校正者" in a for a in asked)


def test_two_wrapped_blocks_and_a_wrapped_continuation_do_not_turn_the_rest_into_code():
    two = dr._unwrap("```markdown\n## 章\n\n前半。[1]\n```\n\n```markdown\n後半。[2]\n```")
    assert "```" not in two and "前半。[1]" in two and "後半。[2]" in two
    assert dr._unwrap("```markdown\n## 章\n\n```\ncode\n```\n\n終わり。\n```") == "## 章\n\n```\ncode\n```\n\n終わり。"
    base = fake_llm()

    async def complete(messages, *, max_tokens, response_format=None):
        if messages[-1]["content"].startswith("直前の章が"):
            return f"```markdown\n続きの文で章を書き終える。[2]\n```\n{dr.SECTION_COMPLETE}"
        if response_format is None and title_of(messages) == "主要分析":
            return "## 主要分析\n\n途中まで書いた文。[1]\n\n```python\nx = 1"
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out, _ = research(complete)
    assert "```markdown" not in out["report"] and "続きの文で章を書き終える。" in out["report"]
    assert sum(line.startswith("```") for line in out["report"].splitlines()) % 2 == 0


@pytest.mark.parametrize("text,empty", [("思考の続きがここにある。\n</think>", True), ("考えの続き</think>", True), ("## 章\n\n閉じる印は `</think>`", False),
                                        ("## 章\n\n本文。[1]\n" + dr.SECTION_COMPLETE + "\n</think>", False), ("## 章\n\n<think> から </think>", False)])
def test_a_reply_that_is_only_the_end_of_thinking_is_empty(text, empty):
    assert dr._has_body(text) is not empty


def test_thinking_only_chapter_is_rewritten():
    replies = iter(["思考の続きがここにある。\n</think>"])
    base = fake_llm()

    async def complete(messages, *, max_tokens, response_format=None):
        if response_format is None and title_of(messages) == "主要分析" and (first := next(replies, None)):
            return first
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out, _ = research(complete)
    assert "思考の続きがここにある" not in out["report"] and out["research"]["citation_metrics"]["missing_sections"] == []


def test_ordinary_code_blocks_are_left_alone():
    text = "```python\nx = 1\n```\n\n説明の文。[1]\n\n```\ny\n```"
    assert dr._unwrap(text) == text and dr._has_body(text)


@pytest.mark.parametrize("text,body", [
    ("**冷媒は熱を運ぶ[1]**", True), ("**寒冷地では外気の温度が下がるほど、くみ上げられる熱が減り、霜取りの運転も増える**", True), ("**結論は変わらない。**", True),
    ("**主要な結論**", False), ("__まとめ__：", False), ("```mermaid\n```", False), ("```\n\n```", False), ("```\nx = 1\n```", True), ("## 見出し\n\n---", False)])
def test_what_counts_as_body(text, body):
    assert dr._has_body(text) is body


# ---- A2. 思考の印 ----

@pytest.mark.parametrize("text,kept", [
    ("<think>下書き</think>\n## 章\n\n本文。", "## 章\n\n本文。"), ("\n <think>a</think>\n<think>b</think>本文", "本文"), ("<think>閉じない", ""),
    ("考えの続き\n</think>\n\n## 章\n\n本文。", "## 章\n\n本文。"),
    ("## 章\n\n思考は </think> で閉じる。続きの本文。", None), ("## 章\n\n`<think>` と `</think>` の間が思考。", None), ("## 章\n\n<think> と書き始め、</think> と書き終える。", None),
    ("## 章\n\n```\n<think>\n考え\n</think>\n```\n\n## 次\n\n本文", None), ("## 章\n\n```\n考え\n</think>\n\n## 例\n```\n\n本文", None)])
def test_only_leading_thinking_is_removed(text, kept):
    assert thinking.strip_thinking(text).strip() == (text.strip() if kept is None else kept)


def test_json_replies_are_read_before_anything_is_removed():
    good = json.dumps({"a": "閉じる印は </think> と書く", "b": 1}, ensure_ascii=False)
    assert thinking.strip_thinking(good, json_reply=True) == good
    assert json.loads(thinking.strip_thinking("<think>{考え}</think>\n" + good, json_reply=True))["b"] == 1
    assert json.loads(thinking.strip_thinking('まず {"a": 0} を考える</think>\n{"b": 1}', json_reply=True)) == {"b": 1}


def test_a_chapter_about_the_tag_is_not_cut():
    out, _ = research(fake_llm_with({"主要分析": lambda _m: f"## 主要分析\n\n前半の大事な本文を書いた。[1]\n思考は </think> で閉じる決まりだと書かれている。[2]\n{dr.SECTION_COMPLETE}"}))
    assert "前半の大事な本文を書いた。" in out["report"] and "で閉じる決まり" in out["report"]


# ---- A3. 止める条件 ----

def rounds_of(budget, *, fresh=99, next_queries=("追加の語",), refused=()):
    """どの周も「足りている」と答える評価者。fresh 周目までは新しい資料が出る。refused 本目の検索は断られる。"""
    asked = []

    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps(PLAN)
        if name == "deep_research_assessment":
            return json.dumps({**GOOD_ASSESS, "next_queries": [f"{q} {len(asked)}" for q in next_queries]})
        return "{}" if name else f"## {title_of(messages)}\n\n本文を書いて確かめた。[1]\n{dr.SECTION_COMPLETE}"

    async def web(q, limit):
        asked.append(q)
        if len(asked) in refused:
            raise RuntimeError("HTTP 429")
        page = len(asked) if len(asked) <= fresh else 0
        return [{"title": f"t{i}", "url": f"https://s{i}-{page}.test/p", "snippet": "本文です。" * 200} for i in range(8)]

    async def none(*_a):
        return []

    async def fetch(url, limit):
        return ""

    out = run(dr.run_deep_research("給湯機", complete=complete, web_search=web, academic_search=none, page_fetch=fetch, budget=budget,
                                   requested_source_types=["web"], verify=False))
    return out["research"]["rounds"], out["research"]["stop"]["reason"], out["research"]["sources_discovered"], asked


STANDARD, THOROUGH, LOCAL_ONLY = rbud.TABLE["standard", "auto"], rbud.TABLE["thorough", "auto"], rbud.LOCAL["standard"]


def test_standard_goes_on_until_nothing_new_while_local_stops_when_covered():
    assert rounds_of(LOCAL_ONLY)[:2] == (2, "sufficient")
    assert rounds_of(STANDARD)[:2] == (2, "max_rounds")                         # 2 周目で足りていても、それを理由に止めない（周の上限は表の値）
    assert rounds_of(STANDARD, fresh=0)[:2] == (1, "no_new_sources") or rounds_of(STANDARD, fresh=0)[1] == "no_new_sources"
    assert set(PLAN["sub_questions"]) <= set(rounds_of(STANDARD, next_queries=())[3])                          # 評価者が次の検索語を出さなくても、サブ質問で続ける


def test_a_refused_search_is_not_read_as_nothing_new():
    """検索が断られて 0 件の周は、「新しい資料が出なくなった」ではない。"""
    top = rounds_of(STANDARD)[0]
    rounds, reason, found, _ = rounds_of(STANDARD, refused=(1, 2))      # 1 周目の 2 本だけ断られる
    assert (rounds, reason) == (top, "max_rounds") and found > 0
    assert rounds_of(STANDARD, refused=(3,))[:2] == (top, "max_rounds")


def test_thorough_counts_only_primary_sources():
    sources = [src(1, "q", 1000), src(2, "q", 1000), {**src(3, "q", 1000), "url": "https://www.meti.go.jp/a"}, src(4, "q", 1000)]
    plan = dr.DeepPlan(objective="x", sub_questions=["一", "二"], search_queries=["q", "q2"])
    given = dr.DeepAssessment(answers=[{"question": 1, "status": "covered", "refs": [1, 2]}, {"question": 2, "status": "covered", "refs": [3, 4]}])
    assert [a["status"] for a in dr._count_coverage(given, plan, sources).answers] == ["covered", "covered"]
    got = dr._count_coverage(given, plan, sources, need_primary=True)
    assert [a["status"] for a in got.answers] == ["partial", "covered"] and not got.sufficient


def test_thorough_does_not_stop_on_secondary_sources():
    """とことんは、一次資料でそろうまで集める（前の「一次資料を掘る」）。つながりの図も同じ深さなので同じ（前の「掘る」は二次資料でも止めた）。"""
    assert rounds_of(THOROUGH)[1] != "sufficient" and rounds_of(rbud.TABLE["thorough", "graph"])[1] != "sufficient"


@pytest.mark.parametrize("hosts,status", [(("www.a.jp", "a.jp"), "partial"), (("en.a.jp", "www.a.jp"), "partial"), (("a.co.jp", "b.co.jp"), "covered"), (("a.jp", "b.jp"), "covered")])
def test_sites_of_one_organisation_count_once(hosts, status):
    sources = [{**src(i, "q", 1000), "url": f"https://{h}/{i}"} for i, h in enumerate(hosts)]
    got, _ = assess([{"question": 1, "status": "covered", "refs": [1, 2]}], sources=sources)
    assert got.answers[0]["status"] == status


def test_a_question_without_evidence_keeps_the_search_going():
    """5 問中 4 問が足りて 80% でも、根拠の無い問いが残れば止めない。"""
    plan = dr.DeepPlan(objective="x", sub_questions=list("一二三四五"), search_queries=["q", "q2"])
    answers = [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 5)]
    got = dr._count_coverage(dr.DeepAssessment(answers=answers), plan, [src(i, "q", 1000) for i in range(3)])
    assert got.coverage_score == 80 and got.sufficient is False
    got = dr._count_coverage(dr.DeepAssessment(answers=[*answers, {"question": 5, "status": "partial", "refs": [1]}]), plan, [src(i, "q", 1000) for i in range(3)])
    assert got.sufficient is True


# ---- B1. 抜き出し ----

def test_passages_take_the_best_sentences_first_and_keep_the_document_order():
    weak = ("給湯機の展示会の案内と来場の方法についての文章がここに長く続いていて、" * 3 + "終わる。") * 6
    best = "寒冷地の給湯機の成績係数は外気温マイナス十五度で一・八まで下がる。"
    text = "\n".join(["会社の紹介の文章です。" * 10, weak, "広告の文章です。" * 30, "寒冷地の話題の導入の文である。", "広告の文章です。" * 30, best, "最後の文章です。" * 40])
    got = run(rv.candidate_passages("寒冷地の給湯機の成績係数", text, k=5, max_chars=260))[0]
    assert best in got and len(got) <= 260
    assert "導入の文" not in got or got.index("導入の文") < got.index(best)


def test_a_long_best_sentence_is_cut_around_the_match():
    text = "短い前置きの文です。\n" + "広告" * 800 + "寒冷地の成績係数は一・八まで下がる" + "広告" * 800
    got = run(rv.candidate_passages("寒冷地の成績係数", text, k=2, max_chars=300, head=60))[0]
    assert "寒冷地の成績係数は一・八" in got and len(got) <= 300


# ---- B2. 差し替え ----

def test_a_longer_page_does_not_erase_the_evidence_we_had():
    kept = "The composite film reached 44 dB shielding effectiveness. "

    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if (response_format or {}).get("name") != "claim_judge_batch":
            return ""
        out = []
        for row in [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]:
            quote = kept.strip() if "44" in row and kept.strip() in user else ""
            out.append({"id": int(row.split(".")[0]), "verdict": "supported" if quote else "not_found", "quote": quote, "missing_conditions": [], "reason": "x"})
        return json.dumps({"results": out})

    async def fetch(url):
        return "We use cookies to improve your experience. " * 60

    async def search(q):
        return []

    sources = [{"title": "Shielding of composite films", "url": "https://journal.test/a", "snippet": kept}]
    out = run(rv.verify_report("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]\n\nこの銅箔は 61 dB の遮蔽を示すことが確かめられた。[1]", sources, complete=complete,
                               ledger=rv.BudgetLedger(48), search=search, fetch=fetch, time_budget_s=60))
    assert kept.strip() in out["sources"][0]["snippet"] and "cookies" in out["sources"][0]["snippet"]
    assert "44 dB" in out["report"].split("## 検証の結果")[0]


# ---- B3. LAN のランタイム ----

@pytest.mark.parametrize("url,sent", [(LAN, True), ("http://10.0.0.5:8080", True), ("http://172.20.1.1/v1", True), ("http://[fd00::1]:8080/v1", True), ("http://gpu-box.local:8080/v1", True),
                                      (OUTSIDE, False), ("https://8.8.8.8/v1", False), ("http://192.168.50.9.example.test/v1", False)])
def test_lan_runtimes_get_the_arguments(url, sent):
    assert thinking.template_arguments_ok(url, "m") is sent and not thinking.template_arguments_ok(url, "cloud:openai/x")


def test_a_lan_runtime_that_refuses_is_asked_again_without_them(monkeypatch):
    text, posts = send(monkeypatch, LAN, "m", refuse=True)
    assert text == "本文" and ["chat_template_kwargs" in p for p in posts] == [True, False]


def test_a_streaming_lan_runtime_that_refuses_is_asked_again(monkeypatch):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append("chat_template_kwargs" in body)
        if seen[-1]:
            return httpx.Response(400, json={"error": {"message": "unknown field chat_template_kwargs"}})
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"本文"}}]}\n\ndata: [DONE]\n\n')

    real = httpx.AsyncClient
    monkeypatch.setattr(rp.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(rp, "check_destination", lambda request: None)

    async def go():
        request = rp.RuntimeChatRequest(base_url=LAN, model="m", messages=[], disable_thinking=True)
        provider = rp.OpenAICompatibleRuntimeProvider()
        return [c.content async for c in provider._stream_lines(request, provider._payload(request, stream=True), asyncio.Event())]

    assert run(go()) == ["本文"] and seen == [True, False]


# ---- B4. つながりの説明 ----

@pytest.mark.parametrize("text,denied", [
    ("上の層では肉眼で確認できない欠陥を検出できる", False), ("上の層は、外から読み取ることができない鍵を使う", False), ("上の層で特定できない故障を、この層の信号で見つける。", False),
    ("上の層との関係は書かれていない。", True), ("上の層とのつながりは本文から確認できない。", True)])
def test_properties_of_the_upper_layer_are_not_denials(text, denied):
    assert rcon._denies_confirmation(text) is denied


# ---- B5. 小さい不具合 ----

BODY = "給湯機は大気の熱を冷媒でくみ上げ、圧縮して高温にし、その熱で水を温める。外気が下がるほど汲み上げられる熱は減り、霜取りの運転も増える。" * 3
MISSING = [{"title": "主要分析", "reason": "空"}]


def test_the_chapter_is_found_at_its_own_depth_and_with_its_continuation():
    report = f"## 要約\n\n### 主要分析\n\n一言。\n\n## 主要分析\n\n{BODY}\n\n## 結論\n\n終わり。"
    start, end = dr._find_chapter(report, "主要分析")
    assert report[start:].startswith("## 主要分析\n\n給湯機は") and report[end:].startswith("## 結論")
    report = f"## 主要分析\n\n（省略）\n\n## 主要分析（続き）\n\n{BODY}\n\n## 結論\n\n終わり。"
    start, end = dr._find_chapter(report, "主要分析")
    assert BODY in report[start:end] and report[end:].startswith("## 結論")
    assert dr._keep_missing_notices(f"## 主要分析（続き）\n\n{BODY}", MISSING)[1] == []


def test_numbers_written_as_text_are_counted():
    got, _ = assess([{"question": "1", "status": "covered", "refs": ["1", "[2]"]}, {"question": "問2", "status": "partial", "refs": ["3"]}, {"question": None, "status": "covered", "refs": [None, "x"]}])
    assert [a["status"] for a in got.answers] == ["covered", "partial", "none", "none"]


@pytest.mark.parametrize("where", ["search", "fetch", "llm"])
def test_no_time_limit_survives_timeouts_of_others(where):
    async def boom(*_a, **_k):
        raise asyncio.TimeoutError

    async def judge(messages, *, max_tokens, response_format=None):
        if (response_format or {}).get("name") == "claim_judge_batch":
            return json.dumps({"results": [{"id": 1, "verdict": "not_found", "quote": "", "missing_conditions": [], "reason": "x"}]})
        if where == "llm":
            raise asyncio.TimeoutError
        return "english"

    async def ok(_q):
        return [{"title": "x", "url": "https://x.test", "snippet": "short"}]

    async def page(_u):
        return "page text " * 50

    phases = []
    out = run(rv.verify_report("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]", [{"title": "a long enough title", "url": "https://a.test", "snippet": "Unrelated text. " * 40}], complete=judge,
                               ledger=rv.BudgetLedger(48), search=boom if where == "search" else ok, fetch=boom if where == "fetch" else page, time_budget_s=None,
                               emit=lambda phase, label, **d: phases.append(label)))
    assert out["stats"]["followup"]["limit_s"] is None and out["stats"]["followup"]["not_searched"] == 0      # 時間の上限のせいではない


def test_a_tiny_budget_still_sends_one_source():
    corpus, stats = run(dr._build_corpus([src(i, "q", 6000) for i in range(5)], "問い", max_chars=400))
    assert stats["reached"] == 1 and stats["min_chars"] >= 100 and corpus.startswith("[1]") and len(corpus) <= 500
    assert run(dr._build_corpus([], "問い", max_chars=400))[1]["reached"] == 0


def posts_for(monkeypatch, answers, response_format=None, base=LOCAL):
    posts = []

    class Provider(rp.OpenAICompatibleRuntimeProvider):
        async def _post(self, request, payload):
            posts.append(payload)
            code, message = answers[min(len(posts), len(answers)) - 1]
            return httpx.Response(code, json={"error": {"message": message}} if code >= 400 else {"choices": [{"message": {"content": "本文"}}]})

    request = rp.RuntimeChatRequest(base_url=base, model="m", messages=[], disable_thinking=True, max_tokens=1000, response_format=response_format)
    try:
        run(Provider()._complete_body(request))
    except rp.RuntimeProviderError:
        pass
    return posts


FMT = {"type": "json_schema", "name": "x", "schema": {}}


@pytest.mark.parametrize("message", ["the request exceeds the available context size (8192 tokens), try increasing it", "This model's maximum context length is 8192 tokens. However, your messages resulted in 9000 tokens.",
                                     "prompt is too long: 9000 tokens > 8192 maximum"])
def test_a_context_overflow_is_not_sent_again(monkeypatch, message):
    assert len(posts_for(monkeypatch, [(400, message)], FMT)) == 1


@pytest.mark.parametrize("code", [429, 500, 503])
def test_busy_after_dropping_the_arguments_is_not_sent_again(monkeypatch, code):
    assert len(posts_for(monkeypatch, [(400, "unknown argument chat_template_kwargs"), (code, "busy")], FMT)) == 2


def test_an_overflow_caused_by_our_extra_room_is_sent_once_with_the_plain_room(monkeypatch):
    _, posts = send(monkeypatch, OUTSIDE, "m", max_tokens=1000)
    assert posts[0]["max_tokens"] > 1000      # 思考の分を足している
    sent = []

    class Provider(rp.OpenAICompatibleRuntimeProvider):
        async def _post(self, request, payload):
            sent.append(payload["max_tokens"])
            return httpx.Response(400, json={"error": {"message": "maximum context length is 8192 tokens, however you requested 9000 tokens (1000 in the messages, 8000 in the completion)"}})

    with pytest.raises(rp.RuntimeProviderError):
        run(Provider()._complete_body(rp.RuntimeChatRequest(base_url=OUTSIDE, model="m", messages=[], max_tokens=8000, plain_max_tokens=1000, response_format=FMT)))
    assert sent == [8000, 1000]


# ---- B6. 比の検査 ----

@pytest.mark.parametrize("sentence", [
    "圧力は 5 MPa から 1 MPa へ下がり、0.2 倍になった。", "15Ω/sq は 0.97mΩ/sq の約 15,000 倍"])
def test_right_ratios_and_their_reciprocals_pass(sentence):
    assert rn.check_ratio_claims(sentence) == []


@pytest.mark.parametrize("sentence", [
    "低圧側は 3 MPa、高圧側は 10 MPa で、効率は約 5 倍になる。", "低圧側は 3 MPa で約 6 倍、高圧側は 10 MPa で約 5 倍である。"])
def test_doubtful_ratios_are_warnings_not_blockers(sentence):
    found = rn.check_ratio_claims(sentence)
    assert found and all(f.severity == "minor" for f in found)
    out = run(rv.verify_report(sentence + "[1]", [{"title": "a", "url": "https://a.test", "snippet": sentence * 6}], complete=None))
    assert not any(b["kind"] == "ratio_mismatch" for b in out["gate"]["blockers"]) and any(w["kind"] == "ratio_mismatch" for w in out["gate"]["warnings"])


@pytest.mark.parametrize("sentence", ["15Ω/sq と 0.97mΩ/sq の比は約 15 倍", "シート抵抗は 15Ω/sq と 0.97mΩ/sq で、シート抵抗は約 15 倍", "圧力は 3 MPa から 10 MPa へ、約 8 倍になる。",
                                      "厚みは 10 µm から 150 µm へ増え、これは約 1.5 倍である。", "厚みは 10 µm から 150 µm へ増え、増加率は約 1.5 倍である。", "厚みは 10 µm から 150 µm になり、上昇は約 1.5 倍である。"])
def test_plain_ratio_errors_are_still_blockers(sentence):
    assert [f.severity for f in rn.check_ratio_claims(sentence)] == ["major"]


def test_inconsistent_ratios_across_sentences():
    found = rn.find_inconsistencies(["15Ω/sq と 0.97mΩ/sq の比は約 15 倍", "15Ω/sq は 0.97mΩ/sq の約 15,000 倍"])
    assert found[0]["values"] == [15.0, 15000.0] and found[0]["severity"] == "major"
    assert rn.find_inconsistencies(["10 MPa は 2 MPa の 5 倍である。", "2 MPa は 10 MPa の 0.2 倍である。"]) == []
    assert rn.find_inconsistencies(["10 MPa、20 MPa、60 MPa と並び、60 MPa は 10 MPa の 6 倍である。", "20 MPa は 10 MPa の 2 倍である。"]) == []
    weak = rn.find_inconsistencies(["低圧側は 3 MPa、高圧側は 10 MPa で、効率は約 9 倍になる。", "10 MPa は 3 MPa の約 3.3 倍である。"])
    assert all(x["severity"] == "minor" for x in weak)


# ---- 外しても落ちなかった所 ----

def test_copies_of_a_claim_carry_the_time_limit_mark():
    """同じ主張の写しにも、追加の資料を見終わらなかった印が付く（付かないと、写しの数値だけが根拠なしとして消える）。"""
    line = "この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]"
    out, _, _ = slow_recheck_case(slow=0.5, report=f"{line}\n\n{line}")
    copies = [c for c in out["claims"] if c.get("dup_of")]
    assert copies and all(c.get("recheck") == rv.NOT_CHECKED for c in copies)
    assert out["report"].split("## 検証の結果")[0].count("44 dB") == 2 and out["removed_numbers"] == []


def test_the_report_opens_with_the_chapters_that_were_cut():
    base = fake_llm_with({"主要分析": lambda _m: "## 主要分析\n\n途中まで書いた大事な本文です。[1]"})

    async def cut(messages, *, max_tokens, response_format=None):
        if messages[-1]["content"].startswith("直前の章が"):
            raise RuntimeError("接続が切れた")
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out, _ = research(cut)
    assert out["research"]["citation_metrics"]["cut_sections"] == [{"title": "主要分析", "reason": "RuntimeError: 接続が切れた"}] and "途中まで書いた大事な本文です。" in out["report"]
    assert "途中で終わった章: 主要分析" in out["report"][:300]
    assert "途中で終わった章" not in research(fake_llm())[0]["report"]
