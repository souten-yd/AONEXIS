"""Deep Research の修正への 2 回目の評価の指摘の試験（書けた章を捨てない・本文を消さない・止める条件・比の検査）。

目的: (A1) 一覧の全体を囲みで返す・太字の 1 行だけの返事を「本文なし」として捨てない (A2) 本文や JSON に出てくる </think> で、その前を消さない
  (A3) 新しい資料が出なくなったら止め、断られた検索を「出尽くした」と読まない (B1) LAN のランタイムには思考を切る引数を送る
  (B2) 物の性質の説明を「確かめられない」と読まない (B3) 断られた相手へ同じ物を送り直さない (B4) 比の検査の誤検知を減らす。
評価: LLM・検索・送信は偽物。報告・記録・送る中身を見る。
根拠: 2026-12-23 別のチームによる 2 回目の評価（21ac1123 に対する指摘）。
2026-12-25: 充足の数え上げ・根拠の抜き出しと差し替え・章の続き・再照合の試験は、その段をやめたので消した。
対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/workflows/research_flow.py file:backend/app/workflows/research_verify.py
  file:backend/app/workflows/research_numbers.py file:backend/app/workflows/research_concepts.py file:backend/app/models_mgmt/thinking.py file:backend/app/models_mgmt/runtime_provider.py
"""
from __future__ import annotations

import asyncio
import json
import re

import httpx
import pytest

from app.models_mgmt import runtime_provider as rp
from app.models_mgmt import thinking
from app.workflows import deep_research as dr
from app.workflows import research_concepts as rcon
from app.workflows import research_numbers as rn
from tests.research_fakes import ASPECTS, FakeLlm, FakeWeb, checked, research
from tests.test_research_review_fixes import LOCAL, OUTSIDE, send

LAN = "http://192.168.50.9:18080/v1"


def run(coro):
    return asyncio.run(coro)


# ---- A1. 囲みと太字 ----

@pytest.mark.parametrize("wrap", ["```markdown\n## 章\n\n{b}\n```", "```md\n{b}\n\n```python\nx = 1\n```\n\n```", "```\n{b}\n```", "## 章\n\n```markdown\n{b}\n```", "~~~markdown\n{b}\n~~~",
                                  "前置きの文です。\n\n**一覧**\n{b}\n\n以上です。"])
def test_lists_wrapped_in_a_fence_are_read_without_the_fence(wrap):
    llm = FakeLlm()
    plain = llm._list
    llm._list = lambda user: wrap.format(b=plain(user))
    out = research(llm=llm)
    assert out.research["citation_metrics"]["missing_sections"] == [] and [out.report.count(f"### {a}\n") for a in ASPECTS] == [1] * len(ASPECTS)
    assert not re.search(r"```|~~~|x = 1|前置き|以上です", out.report)
    assert out.research["verification"]["claims_checked"] > len(out.result["sources"]) and out.research["verification"]["status"] == "passed"


def test_a_wrong_sentence_is_deleted_and_the_rest_stays():
    """計算と合わない文は、その文だけが決まりで消え、ほかの文は残る。全体の書き直しは頼まない（LLM が無くても働く）。"""
    source = [{"title": "a", "url": "https://a.test", "snippet": "給湯機と暖房機と乾燥機は大気の熱を使う方式だと説明されている。" * 9}]
    good = [f"{w}は大気の熱を使う方式だと説明されている。" for w in ("給湯機", "暖房機", "乾燥機")]
    out = checked([("17µm の銅箔の吸収損失は 1GHz で 3dB である。", [1]), *((text, [1]) for text in good)], source)
    body, _, result = out["report"].partition("## 検証の結果")
    assert "3dB" not in body and all(text in body for text in good) and "3dB" in result and not out["revised"]



@pytest.mark.parametrize("text,empty", [("思考の続きがここにある。\n</think>", True), ("考えの続き</think>", True), ("## 章\n\n閉じる印は `</think>`", False),
                                        ("## 章\n\n<think> から </think>", False)])
def test_a_reply_that_is_only_the_end_of_thinking_is_empty(text, empty):
    assert dr._has_body(text) is not empty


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


def test_an_item_about_the_tag_is_not_cut():
    """本文が </think> という印に触れただけで、その前を捨てない。"""
    def tagged(user: str) -> str:
        n = re.search(r"(?m)^\[(\d+)\.1\]", user).group(1)
        return f"- 前半の大事な本文を書いた。[{n}.1]\n- 思考は </think> で閉じる決まりだと書かれている。[{n}.2]"

    out = research(llm=FakeLlm(chapter={ASPECTS[1]: tagged}))
    assert "前半の大事な本文を書いた。" in out.report and "で閉じる決まり" in out.report


# ---- A3. 止める条件 ----

def test_nothing_new_stops_the_search_but_a_refused_search_does_not():
    """新しい資料が 1 件も出なければ止める。検索が断られて 0 件の周は、「新しい資料が出なくなった」ではない。"""
    gaps = [{"aspect": 1, "query": "追加の調べ 1"}, {"aspect": 2, "query": "追加の調べ 2"}]
    same = lambda query: ["https://a.test/1", "https://b.test/2"]      # noqa: E731
    asked = []

    def stop(**kwargs):
        out = research(llm=FakeLlm(gaps=gaps), max_rounds=3, **kwargs)
        asked.append(out.research["rounds"])
        return out.research["stop"]["reason"]

    assert stop(web=FakeWeb(urls=same)) == "no_new_sources" and asked == [2]
    assert stop(web=FakeWeb(urls=same, refuse=["追加の調べ"])) != "no_new_sources"
    assert stop(web=FakeWeb(urls=same, refuse=["追加の調べ 1"])) != "no_new_sources"


# ---- B1. LAN のランタイム ----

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


# ---- B2. つながりの説明 ----

@pytest.mark.parametrize("text,denied", [
    ("上の層では肉眼で確認できない欠陥を検出できる", False), ("上の層は、外から読み取ることができない鍵を使う", False), ("上の層で特定できない故障を、この層の信号で見つける。", False),
    ("上の層との関係は書かれていない。", True), ("上の層とのつながりは本文から確認できない。", True)])
def test_properties_of_the_upper_layer_are_not_denials(text, denied):
    assert rcon._denies_confirmation(text) is denied


# ---- B3. 断られた相手 ----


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


# ---- B4. 比の検査 ----

@pytest.mark.parametrize("sentence", [
    "圧力は 5 MPa から 1 MPa へ下がり、0.2 倍になった。", "15Ω/sq は 0.97mΩ/sq の約 15,000 倍"])
def test_right_ratios_and_their_reciprocals_pass(sentence):
    assert rn.check_ratio_claims(sentence) == []


@pytest.mark.parametrize("sentence", [
    "低圧側は 3 MPa、高圧側は 10 MPa で、効率は約 5 倍になる。", "低圧側は 3 MPa で約 6 倍、高圧側は 10 MPa で約 5 倍である。"])
def test_doubtful_ratios_are_warnings_not_blockers(sentence):
    found = rn.check_ratio_claims(sentence)
    assert found and all(f.severity == "minor" for f in found)
    out = checked([(sentence, [1])], [{"title": "a", "url": "https://a.test", "snippet": sentence * 6}])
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
