"""目的: AI アシスタントが Noesis を使う道具 3 本（noesis_search・noesis_read・noesis_changes。app/knowledge/noesis_tools.py）と、
その物差し（noesis_tools_eval.py・問い 30 件 tests/data/noesis_tools_eval.json）の試験。ハブは偽物（hub_link.call を差し替える。本物・インターネットへは出ない）。

根拠: 2026-12-01 調査（~/ControlDeck-評価/2026-12-01-Noesis活用と足りない機能の調査.md 案 A・H）。旧 news_knowledge は記事の id・URL・本文を返さず続きを掘れなかったので、
見つける・開く・変化を見る の 3 本に吸収した（旧道具は消えている）。守ること:
- 3 本とも公開の区分だけ（confidential:false で呼び、行ごとに区分と protection を検査）。見張りの一覧（thing 無しの /watch/changes・/watch）・調査の記録は引かない。
- ref は d（記事）・t（物）・e（出来事）。形が違う・無い・入力の誤りは例外でなく is_error＋fix（直せる文）で返す（橋が HTTP エラーを握りつぶすため）。
- 吸収した旧道具が MCP の一覧・呼び出しに残らない。物差しは LLM 無しで、問いは公開の話題だけ（守る資料を入れない）。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.addons import agent_mcp
from app.knowledge import noesis_tools as nt
from app.knowledge import noesis_tools_eval as ev
from app.news import hub_link


class Hub:
    """hub_link.call の偽物。呼ばれた (method, path, kwargs) を記録する。"""

    def __init__(self, seeds=None, item=None, context=None, event=None, changes="# X (#6): 変化なし", numbers="# X\n- stars: 1", error=None, conflicts=None):
        self.calls, self.error = [], error
        self.conflicts = conflicts if conflicts is not None else {"items": []}      # /watch/conflicts の json。HubError を入れるとそれを投げる（古いハブ）
        self.seeds, self.item, self.context, self.event = seeds or [], item, context, event
        self.changes, self.numbers = changes, numbers

    def __call__(self, method, path, **kw):
        self.calls.append((method, path, kw))
        if self.error:
            raise self.error
        if path == "/retrieve/seeds":
            return {"items": self.seeds, "truncated": False}
        if path.startswith("/items/"):
            if self.item is None:
                raise hub_link.HubError("Not Found", 404)
            return self.item
        if path == "/knowledge/search":
            return {"hits": []}
        if path == "/things/context":
            return self.context or {"items": []}
        if path.startswith("/events/"):
            if self.event is None:
                raise hub_link.HubError("Not Found", 404)
            return self.event
        if path == "/watch/changes":
            return type("R", (), {"text": self.changes})()
        if path == "/watch/conflicts":
            if isinstance(self.conflicts, Exception):
                raise self.conflicts
            return self.conflicts
        if path == "/metrics/compare":
            return type("R", (), {"text": self.numbers})()
        raise AssertionError(path)


DOC = {"kind": "document", "id": 252, "article_id": 9, "title": "Microsoft declares 'Code Red'", "source": "Hacker News", "published_at": "2026-11-24T00:00:00Z", "sensitivity": "public",
       "score": 1.0, "position": {"snippet": "outage memo"}}
ENT = {"kind": "entity", "id": 164, "name": "Microsoft", "type": "org", "article_count": 103, "last_seen": "2026-12-01T00:00:00Z", "sensitivity": "public", "score": 0.9, "match": {"via": "name_exact", "terms": ["Microsoft"]}}
EVT = {"kind": "event", "id": 145, "title": "Code Red", "n_articles": 60, "n_sources": 26, "has_primary": False, "last_at": "2026-11-30T00:00:00Z", "published_at": "2026-11-24T00:00:00Z", "sensitivity": "public", "score": 0.8}
CLAIM = {"kind": "claim", "id": 5, "text": "Code Red を宣言した", "entity": {"id": 164, "name": "Microsoft"}, "documents": [{"id": 252, "title": "x", "source": "s", "published_at": "2026-11-24T00:00:00Z"}],
         "sensitivity": "public", "score": 0.95}


@pytest.fixture
def link(monkeypatch):
    def install(hub):
        monkeypatch.setattr(hub_link, "call", hub)
        monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
        return hub
    return install


def test_three_tools_defined_and_old_one_is_gone():
    names = {t["name"] for t in agent_mcp._noesis_tool_definitions()}
    assert names == {"control_deck.noesis_search", "control_deck.noesis_read", "control_deck.noesis_changes"} == set(nt.TOOLS)
    assert not hasattr(agent_mcp, "NEWS_KNOWLEDGE_TOOL") and not hasattr(agent_mcp, "_news_knowledge_tool")
    from app.knowledge import hub_expand
    assert not hasattr(hub_expand, "news_cards")
    required = {t["name"]: t["inputSchema"]["required"] for t in agent_mcp._noesis_tool_definitions()}
    assert required == {nt.SEARCH_TOOL: ["query"], nt.READ_TOOL: ["ref"], nt.CHANGES_TOOL: ["thing"]}
    for t in agent_mcp._noesis_tool_definitions():
        assert t["inputSchema"]["additionalProperties"] is False and len(t["description"]) < 600     # 説明は短く（いつ使う・返す形・続き・誤りの直し方）


def test_search_rows_have_refs_and_are_public_only(link):
    hub = link(Hub(seeds=[DOC, ENT, EVT, CLAIM, {**DOC, "id": 7, "sensitivity": "confidential"}]))
    out = nt.run(nt.SEARCH_TOOL, {"query": "Microsoft outage", "since": "7d"})
    lines = out["text"].splitlines()
    assert any(l.startswith("d252 2026-11-24 Hacker News |") for l in lines) and any(l.startswith("t164 ") for l in lines) and any(l.startswith("e145 ") for l in lines)
    assert "Code Red を宣言した" in out["text"]      # 主張は記事の 1 行の要点になる
    assert out["withheld"] == 1 and "d7 " not in out["text"]      # 公開でない行は落として数だけ返す
    body = hub.calls[0][2]["json_body"]
    assert body["confidential"] is False and body["since"].endswith("Z") and "claim" in body["kinds"]
    assert len([c for c in hub.calls if c[1] == "/retrieve/seeds"]) == 1      # ニュースの種は 1 回の呼び出し（知識の分野の検索 /knowledge/search は別に 1 回）
    assert len([c for c in hub.calls if c[1] == "/knowledge/search"]) == 1


def test_search_limits_and_fixable_errors(link):
    link(Hub(seeds=[]))
    empty = nt.run(nt.SEARCH_TOOL, {"query": "zzz"})
    assert empty["count"] == 0 and "fix" in empty
    bad_kind = nt.run(nt.SEARCH_TOOL, {"query": "x", "kinds": ["news"]})
    assert bad_kind["is_error"] and "article" in bad_kind["fix"]
    bad_since = nt.run(nt.SEARCH_TOOL, {"query": "x", "since": "last week"})
    assert bad_since["is_error"] and "7d" in bad_since["fix"]
    assert nt.run(nt.SEARCH_TOOL, {"query": "x", "extra": 1})["is_error"]
    assert nt.run(nt.SEARCH_TOOL, {})["is_error"] and nt.run(nt.SEARCH_TOOL, {"query": "x" * 501})["is_error"]
    many = [{**DOC, "id": 1000 + i, "score": 1 - i / 100} for i in range(30)]
    link(Hub(seeds=many))
    assert nt.run(nt.SEARCH_TOOL, {"query": "x", "limit": 3})["count"] <= 3


def test_read_ref_shapes_and_errors(link):
    link(Hub())
    for ref in ("x1", "d", "123", "d12a", "", "D-1"):
        out = nt.run(nt.READ_TOOL, {"ref": ref})
        assert out["is_error"] and "d12345" in out["fix"], ref
    assert nt.run(nt.READ_TOOL, {"ref": "d1", "detail": "huge"})["is_error"]


def test_read_article_thing_event(link):
    item = {"id": 252, "ref": "d252", "url": "https://x.test/a", "title": "T", "title_ja": None, "source": "HN", "kind": "news", "published_at": "2026-11-24T00:00:00Z", "summary": "要約です", "summary_ja": "",
            "gist": "要点", "body": "本文の頭" * 10, "body_chars": 40, "truncated": True, "lang": "en", "topics": ["a"], "entities": [{"id": 164, "name": "Microsoft", "type": "org"}],
            "events": [{"id": 145, "title": "Code Red"}], "claims": [{"id": 1, "text": "宣言", "stated_at": "2026-11-24"}], "dup_of": None, "sensitivity": "public"}
    nt._remember(252, 9)      # 検索の結果が持つ article_id（d の番号と記事 id は別）
    hub = link(Hub(item=item, context={"items": [{"id": 164, "name": "Microsoft", "type": "org", "status": "stable", "definition": "会社", "aliases": ["MS"], "relations": {"peers": [{"id": 98, "name": "OpenAI"}]},
                                                  "facts": [{"text": "宣言した"}]}]},
                   event={"id": 145, "title": "Code Red", "n_articles": 2, "n_sources": 2, "has_primary": False, "first_at": "2026-11-24T00:00:00Z", "last_at": "2026-11-25T00:00:00Z", "summary": "s",
                          "entities": [], "origins": [], "articles": [{"title": "a", "url": "https://u", "source": "s", "published_at": "2026-11-24T00:00:00Z"}]}))
    short = nt.run(nt.READ_TOOL, {"ref": "d252"})
    assert "https://x.test/a" in short["text"] and "本文の頭" not in short["text"] and "t164" in short["text"] and "e145" in short["text"]
    assert hub.calls[0][1] == "/items/9" and hub.calls[0][2]["params"]["body"] == "false"
    long = nt.run(nt.READ_TOOL, {"ref": "d252", "detail": "detailed"})
    assert "本文の頭" in long["text"] and "続きは URL" in long["text"] and hub.calls[1][2]["params"]["body"] == "true"
    thing = nt.run(nt.READ_TOOL, {"ref": "t164"})
    assert "# Microsoft (t164)" in thing["text"] and "OpenAI(t98)" in thing["text"] and hub.calls[2][2]["json_body"]["confidential"] is False
    event = nt.run(nt.READ_TOOL, {"ref": "e145"})
    assert "https://u" in event["text"]


def test_read_article_id_comes_from_search_not_the_d_number(link):
    item = {"id": 9, "ref": "d252", "url": "https://x.test/a", "title": "T", "source": "HN", "published_at": "2026-11-24T00:00:00Z", "sensitivity": "public"}
    hub = link(Hub(seeds=[{**DOC, "article_id": 9}, {**DOC, "id": None, "article_id": 77, "title": "文書の無い記事"}], item=item))
    found = nt.run(nt.SEARCH_TOOL, {"query": "x"})
    assert "a77 " in found["text"] and "d252 " in found["text"]
    assert nt.run(nt.READ_TOOL, {"ref": "d252"})["ref"] == "d252" and hub.calls[-1][1] == "/items/9"
    nt.run(nt.READ_TOOL, {"ref": "a77"})
    assert hub.calls[-1][1] == "/items/77"
    nt._ARTICLE_IDS.clear()      # 再起動後などで対応が無い d は、検索し直す直し方つきで断る（推測で別の記事を読まない）
    out = nt.run(nt.READ_TOOL, {"ref": "d252"})
    assert out["is_error"] and "noesis_search" in out["fix"] and len([c for c in hub.calls if c[1] != "/knowledge/search"]) == 3


def test_read_not_found_and_non_public_are_fixable_errors(link):
    link(Hub())      # item・context・event は無し
    nt._remember(1, 1)
    for ref in ("d1", "t1", "e1", "a1"):
        out = nt.run(nt.READ_TOOL, {"ref": ref})
        assert out["is_error"] and out["fix"], ref
    link(Hub(item={"id": 1, "title": "秘", "sensitivity": "confidential"}))
    out = nt.run(nt.READ_TOOL, {"ref": "a1"})
    assert out["is_error"] and "公開" in out["error"] and "秘" not in json.dumps(out, ensure_ascii=False)


def test_changes_always_names_a_thing_and_never_lists_the_watch(link):
    hub = link(Hub(seeds=[ENT], changes="# Microsoft (#164): 変化"))
    assert nt.run(nt.CHANGES_TOOL, {})["is_error"]      # thing 無しは断る（省くと見張りの一覧になる）
    out = nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft", "since": "14d"})
    assert out["thing"] == "t164" and "変化" in out["text"] and "numbers" not in out
    watch = [c for c in hub.calls if c[1] == "/watch/changes"]
    assert len(watch) == 1 and watch[0][2]["params"]["thing"] == "164" and watch[0][2]["params"]["confidential"] == "false" and "since" in watch[0][2]["params"]
    assert not [c for c in hub.calls if c[1] == "/watch"]
    out = nt.run(nt.CHANGES_TOOL, {"thing": "t164", "metric": "tok/s", "cond": "hw:R9700"})
    assert out["numbers"] and hub.calls[-1][1] == "/metrics/compare" and hub.calls[-1][2]["params"]["cond"] == "hw:R9700" and "平均" in out["numbers_note"]
    assert nt.run(nt.CHANGES_TOOL, {"thing": "e5"})["is_error"]
    link(Hub(seeds=[]))
    miss = nt.run(nt.CHANGES_TOOL, {"thing": "ないもの"})
    assert miss["is_error"] and "noesis_search" in miss["fix"]


def _group(metric, values, last_at="2026-12-01"):
    return {"kind": "price", "metric": metric, "n": len(values), "last_at": last_at,
            "entries": [{"value": v, "at": last_at, "title": f"{src} の報道", "doc": 10 + i, "url": f"https://x.test/{i}", "text": ""} for i, (v, src) in enumerate(values)]}


def test_changes_returns_conflicts_as_count_plus_at_most_5_lines(link):
    """目的: 食い違い（同じ物・同じ指標で出どころの違う文書が別の値）を、件数＋最大 5 行で返す。変化と同じ道具（view で絞る）。どちらが正しいかは言わない。
    古いハブ（API 無し）でも変化は返し、理由だけ添える。守る資料の道（見張りの一覧）は引かない。"""
    groups = [_group(f"指標{i}", [("100", "A"), ("120", "B")], last_at=f"2026-11-{10 + i}") for i in range(7)]
    hub = link(Hub(seeds=[ENT], changes="# Microsoft (#164): 変化", conflicts={"items": [{"thing": {"id": 164, "name": "Microsoft"}, "n_groups": 7, "groups": groups}]}))
    out = nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft"})
    lines = out["conflicts"].splitlines()
    assert out["conflicts_count"] == 7 and len(lines) == 5 and "ほか 2 組" in out["conflicts_note"] and "変化" in out["text"]
    assert lines[0].startswith("指標6") and "100" in lines[0] and "120" in lines[0] and "⇔" in lines[0] and "正しい" not in out["conflicts"]      # 新しい組が先
    call = [c for c in hub.calls if c[1] == "/watch/conflicts"][0]
    assert call[2]["params"]["thing"] == "164" and call[2]["params"]["confidential"] == "false" and not [c for c in hub.calls if c[1] == "/watch"]
    only = nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft", "view": "conflicts"})
    assert "text" not in only and only["conflicts_count"] == 7
    assert "conflicts" not in nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft", "view": "changes"})
    assert nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft", "view": "x"})["is_error"]
    link(Hub(seeds=[ENT], conflicts={"items": []}))
    assert nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft"})["conflicts"] == "食い違いはありません。"
    link(Hub(seeds=[ENT], changes="# M: 変化", conflicts=hub_link.HubError("Not Found", 404)))
    old = nt.run(nt.CHANGES_TOOL, {"thing": "Microsoft"})
    assert "変化" in old["text"] and old["conflicts_count"] == 0 and "更新が要ります" in old["conflicts_note"] and not old.get("is_error")


def test_hub_failures_and_not_linked_become_error_results(link, monkeypatch):
    link(Hub(error=hub_link.HubError("ハブが時間内に答えませんでした", 0)))
    out = nt.run(nt.SEARCH_TOOL, {"query": "x"})
    assert out["is_error"] and out["fix"] and "時間内" in out["error"]
    monkeypatch.setattr(hub_link, "ready", lambda state=None: False)
    assert "つながっていません" in nt.run(nt.SEARCH_TOOL, {"query": "x"})["error"]


def test_protected_rows_never_pass(monkeypatch):
    assert nt.public_row({"sensitivity": "public"}) and not nt.public_row({"sensitivity": "confidential"})
    assert not nt.public_row({"sensitivity": "public", "ai_use": "local_only"})      # protection の検査（外へ出すなと決めた資料）
    assert nt.public_row({})      # 区分の欄が無い行（物のカード）は、ハブが confidential:false で答えたものとして通す


def test_mcp_dispatch_runs_the_tools_and_requires_permission(link):
    link(Hub(seeds=[DOC]))
    out = asyncio.run(agent_mcp._run_noesis_tool(nt.SEARCH_TOOL, {"query": "x"}))
    assert out["count"] == 1
    assert agent_mcp.NOESIS_TOOLS == tuple(nt.TOOLS)


# ---- 物差し ----

def test_eval_questions_are_public_and_well_formed():
    qs = ev.load_questions()
    assert len(qs) == 30 and len({q["id"] for q in qs}) == 30
    assert {q["lang"] for q in qs} == {"ja", "en"} and {"recent", "relation", "numeric", "change", "event"} <= {q["category"] for q in qs}
    blob = json.dumps(qs, ensure_ascii=False)
    for word in ("特許", "規格", "standards", "patent", "案件", "ISO", "見張り"):
        assert word not in blob, word      # 守る資料の話題を入れない
    assert all(q["evidence"] for q in qs)


def test_eval_judge_and_aggregate():
    q = {"id": "q", "category": "recent", "question": "x", "evidence": [{"type": "title", "value": "Code Red"}, {"type": "thing", "value": "ＡＢＣ"}]}
    assert ev.judge(q, ["...code red..."]) == ["title:Code Red"] and ev.judge(q, ["abc"]) == ["thing:ＡＢＣ"] and ev.judge(q, ["無関係"]) == []
    rows = [{"id": "a", "category": "c", "reached": True, "hit": [], "calls": 2, "chars": 100, "errors": 0}, {"id": "b", "category": "c", "reached": False, "hit": [], "calls": 4, "chars": 300, "errors": 1}]
    agg = ev.aggregate(rows)
    assert agg["all"] == {"n": 2, "reached": 1, "reach_rate": 0.5, "calls_avg": 3.0, "chars_avg": 200, "errors": 1}


def test_eval_runs_on_fake_hub_without_listing_the_watch(monkeypatch):
    fake = ev.FakeNoesis()
    monkeypatch.setattr(hub_link, "call", fake)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    result = ev.evaluate_new(ev.hub_call)
    assert result["all"]["n"] == 30 and result["all"]["errors"] == 0 and result["all"]["reach_rate"] > 0.5
    assert 1.0 < result["all"]["calls_avg"] <= 4.0
    assert {p for _, p in fake.calls if p.startswith("/watch")} == {"/watch/changes", "/watch/conflicts"}      # 見張りの一覧（/watch）は引かない


def test_eval_s2_questions_conflict_needs_both_values_and_fake_hub_runs(monkeypatch):
    """目的: 段 2 の問い 10 件（食い違い 5・変化 5）。食い違いは「両方の値が結果に出る」ときだけ届き（片方では届かない）。偽のハブで段 1（view=changes）は食い違いに届かず、段 2（view=all）は届く。
    根拠: 調査 2026-12-01 の段 2（LLM 呼び出し 0 の物差し）・AGENTS.md（効果を測って採る）。"""
    qs = ev.load_questions(ev.S2_PATH)
    assert len(qs) == 10 and {q["category"] for q in qs} == {"conflict", "watch"} and all(q["require_all"] and len(q["evidence"]) == 2 for q in qs if q["category"] == "conflict")
    blob = json.dumps(qs, ensure_ascii=False)
    for word in ("特許", "規格", "patent", "案件", "見張りの一覧"):
        assert word not in blob, word
    q = qs[0]
    assert ev.reached(q, ["text:a"]) is False and ev.reached(q, ["text:a", "text:b"]) is True and ev.reached({"evidence": [1, 2]}, ["x"]) is True
    fake = ev.FakeNoesis(qs)
    monkeypatch.setattr(hub_link, "call", fake)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    before = ev.evaluate_new(ev.hub_call, qs, "changes")["by_category"]
    after = ev.evaluate_new(ev.hub_call, qs, "all")["by_category"]
    assert before["conflict"]["reached"] == 0 and after["conflict"]["reached"] == 5      # 食い違いは段 2 で初めて届く
    assert before["watch"]["reached"] == after["watch"]["reached"]      # 変化の問いは悪くならない


def test_changes_picks_the_exact_named_thing_not_a_short_name_in_the_query(link):
    """目的: 物の名前で引くとき、名前が一致する物を先に選ぶ。「Pixel Watch 5」を問うと問いの中の短い名前「Pixel」が先に当たり、別の物の変化・食い違いを返していた（2026-12-02 実測）。"""
    short = {**ENT, "id": 1, "name": "Pixel", "score": 0.99}
    exact = {**ENT, "id": 2, "name": "Pixel Watch 5", "score": 0.5}
    hub = link(Hub(seeds=[short, exact]))
    assert nt.run(nt.CHANGES_TOOL, {"thing": "pixel watch 5"})["thing"] == "t2"
    link(Hub(seeds=[short, {**exact, "match": {"via": "in_query", "terms": ["Pixel Watch"]}}]))
    assert nt.run(nt.CHANGES_TOOL, {"thing": "Pixel Watch 5 の値引き"})["thing"] == "t2"      # 完全一致が無ければ名前の長い（具体的な）方
    assert hub


def test_eval_baseline_is_recorded():
    base = ev.baseline()
    assert base and base["all"]["n"] == 30 and base["all"]["calls_avg"] == 1.0


def test_read_article_returns_translation_first_and_pages_the_body(link):
    """目的: noesis_read は日本語の訳があれば訳文を返し（lang=ja 既定）、原文は lang=orig。長い本文は offset で続きを読める（next_offset）。
    根拠: 2026-12-02 利用者「取得した記事の詳細や訳文は Noesis の DB に格納され、AI アシスタントでも再利用できるのか」。訳の表が読む道具から出ていなかった。"""
    item = {"id": 9, "ref": "d252", "url": "https://x.test/a", "title": "Foo released", "title_ja": "Foo が公開された", "source": "HN", "kind": "news", "published_at": "2026-11-24T00:00:00Z",
            "summary": "English summary", "summary_ja": "日本語の要約", "body": "訳文の一ページ目。" * 5, "body_chars": 400, "body_lang": "ja", "offset": 0, "next_offset": 45, "truncated": True,
            "lang": "en", "sensitivity": "public"}
    hub = link(Hub(item=item))
    nt._remember(252, 9)
    out = nt.run(nt.READ_TOOL, {"ref": "d252", "detail": "detailed"})
    assert out["title"] == "Foo が公開された" and "本文（日本語訳・機械翻訳）" in out["text"] and "offset=45" in out["text"] and out["next_offset"] == 45
    assert hub.calls[-1][2]["params"]["lang"] == "ja" and hub.calls[-1][2]["params"]["offset"] == 0
    nt.run(nt.READ_TOOL, {"ref": "d252", "lang": "orig", "offset": 45})      # offset を渡すと concise でも本文を読む
    p = hub.calls[-1][2]["params"]
    assert p["lang"] == "orig" and p["offset"] == 45 and p["body"] == "true"
    orig = nt.run(nt.READ_TOOL, {"ref": "d252", "lang": "orig"})
    assert orig["title"] == "Foo released" and "English summary" in orig["text"]
    # 訳が無いとき（body_lang=orig）は、原文と分かる言い方で返す
    hub.item = {**item, "body_lang": "orig", "title_ja": None, "next_offset": None, "truncated": False}
    plain = nt.run(nt.READ_TOOL, {"ref": "d252", "detail": "detailed"})
    assert "本文（原文）。日本語の訳はまだありません" in plain["text"]
    for bad in ({"lang": "fr"}, {"offset": -1}):
        assert nt.run(nt.READ_TOOL, {"ref": "d252", **bad})["is_error"]


def test_doc_rows_interleave_shards_so_later_shards_are_not_cut(monkeypatch):
    # 目的: Noesis が分野の順につないで返す文書の hit を、分野ごとの順位で交互に並べ直す（後ろの分野＝技術が、前の分野の件数の後ろで頭の数件から落ちない）。
    # 根拠: 2026-12-13 本番で、技術の分野の講座（TU Delft OCW）がソフトウェアの 20 件の後ろに並び、横断の検索の頭の数件に一度も出なかった。
    def hit(shard, i):
        return {"shard": shard, "snippet": "", "doc": {"id": i, "title": f"{shard}{i}", "ident": f"x:{shard}/{i}", "kind": "other", "sensitivity": "public", "ai_use": "allowed"}}
    hits = [hit("software", i) for i in range(1, 6)] + [hit("engineering", i) for i in range(1, 3)]
    monkeypatch.setattr(nt, "_hub", lambda method, path, **kw: {"hits": hits})
    rows, _ = nt.doc_rows("x", 10)
    assert [r["title"] for r in rows[:4]] == ["software1", "engineering1", "software2", "engineering2"]
    assert rows[0]["score"] > rows[1]["score"] and len(rows) == 7
