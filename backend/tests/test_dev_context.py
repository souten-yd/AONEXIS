"""開発の文脈（knowledge/dev_context.py。S4・docs/PLAN-sim-knowledge.md §8）の試験。検索は差し替える（外へ出ない）。

目的: 依頼の文を既存の串刺し検索に通し、点数が近い文書だけを「関連する知識」「完了の条件」として担い手へ渡す部品が、
(1) verified のベンチマークだけを完了の条件にし、reference は知識だけにする、
(2) 読むだけの参照の実装に「写さない」を付ける、
(3) 近いものが無い・検索が壊れた・遅いときは何も足さず依頼を止めない、
(4) **語で発動しない**（同じ文書が返れば、どんな言い回しの依頼でも同じ結果。「シミュレーション」の語が無くても足される）、
(5) OpenCode の依頼の前の順序を変えず、設定で切れる、(6) Nexarch の依頼書の欄を消さず後ろへ足す、ことを守る。
根拠: 語の表で発動すると、言い回しの違いで知識が付かず、分野の外では誤って付く（利用者 2026-12-12「ワード固定はやめて」）。
完了の条件に reference が混ざると、根拠の無い基準で合否が決まる。read_only（GPL）の実装を写すと義務が生じる。
"""
import asyncio

import pytest

from app.knowledge import dev_context as dc
from app.simbench import catalog

def item(ident, title, excerpt=""):
    return {"ident": ident, "title": title, "ref": "noesis:x", "excerpt": excerpt, "score": {"final": 0.01}}


def fake_search(items):
    async def search(params):
        search.params = params
        return {"items": items}
    return search


def rerank_by(table, default=0.0001):
    """題の文字列 → reranker の点（模擬）。表に無ければ default（無関係の点）。"""
    async def rerank(query, texts):
        rerank.query = query
        return [next((v for k, v in table.items() if k in t), default) for t in texts]
    return rerank


def embed_by(table, default=0.5):
    """埋め込みの代わり。依頼の文は [1, 0]、文書（題＋改行＋抜粋）は表の値を cos とするベクトル。"""
    import math

    async def embed(text):
        if "\n" not in text:
            return [1.0, 0.0]
        c = next((v for k, v in table.items() if k in text), default)
        return [c, math.sqrt(max(0.0, 1 - c * c))]
    return embed


def verified_id():
    return next(b.id for b in catalog.load_all() if b.status == "verified")


def reference_id():
    return next(b.id for b in catalog.load_all() if b.status == "reference")


def run(coro):
    return asyncio.run(coro)


def sample():
    return [
        item(f"simbench:{verified_id()}", "検証用の問題"),
        item(f"simbench:{reference_id()}", "参考の問題"),
        item("simref:vedderb/bldc:motor_control/foc_math.c#L1-50", "VESC の観測器", "【読んで学ぶだけ。アプリへ写さない（GPL の義務が生じる）】"),
        item("simref:simplefoc/Arduino-FOC:src/FOCMotor.cpp", "SimpleFOC の loopFOC"),
        item("theory:x", "永久磁石同期電動機の dq 変換", "dq 座標系では…"),
        item("simbench:fluid-unknown", "遠い話"),
    ]


NEAR = {"検証用の問題": 0.9, "参考の問題": 0.5, "VESC": 0.3, "SimpleFOC": 0.2, "dq 変換": 0.1}


def build(q, items=None, table=NEAR, **kw):
    return run(dc.build(q, search_fn=fake_search(items if items is not None else sample()), rerank_fn=rerank_by(table), embed_fn=embed_by({}), **kw))


def test_picks_knowledge_and_only_verified_as_condition(monkeypatch):
    monkeypatch.setattr(dc, "_manifest", lambda: {"simplefoc/Arduino-FOC": "copyable"})
    ctx = build("インバータの電流制御の推定器を検証したい")
    assert ctx.state == "ok"
    assert [p.ident for p in ctx.conditions] == [f"simbench:{verified_id()}"]
    # reference は知識の欄にだけ（合否に使わない）
    assert f"simbench:{reference_id()}" in ctx.knowledge_text and "合否には使わない" in ctx.knowledge_text
    assert f"simbench:{reference_id()}" not in ctx.conditions_text
    assert dc.KNOWLEDGE_HEAD in ctx.text and dc.CONDITION_HEAD in ctx.text
    assert f"./deck.sh simbench judge {verified_id()} <結果の JSON>" in ctx.conditions_text
    assert "simbench:fluid-unknown" not in ctx.text            # 近さが無いものは入らない
    assert len(ctx.text) <= dc.MAX_CHARS


def test_selection_uses_absolute_closeness_not_rank():
    # 目的: 検索の順位は相対で、何を問われても 1 位が出る（2026-12-12 の本番の測定）。順位の先頭でも reranker の点が低ければ選ばない。
    ctx = build("x", table={})                                  # 全部が無関係の点
    assert ctx.text == "" and ctx.state == "empty" and ctx.candidates == 6
    # 順位の後ろでも近ければ選ぶ
    items = sample()[::-1]
    ctx = build("x", items=items, table={"検証用の問題": 0.9})
    assert [p.ident for p in ctx.conditions] == [f"simbench:{verified_id()}"]


def test_middle_band_needs_embedding_agreement():
    # reranker が最低限（RERANK_LOW 以上 RERANK_HIGH 未満）のとき、埋め込みが近い物だけ足す（「〜を作って」の言い方で reranker の点が下がる近い物を拾う）
    items = [item("d:a", "近い文書"), item("d:b", "遠い文書")]
    table = {"近い文書": 0.002, "遠い文書": 0.002}
    near = run(dc.build("q", search_fn=fake_search(items), rerank_fn=rerank_by(table), embed_fn=embed_by({"近い文書": 0.8, "遠い文書": 0.6})))
    assert [p.ident for p in near.knowledge] == ["d:a"]
    below = run(dc.build("q", search_fn=fake_search(items), rerank_fn=rerank_by({"近い文書": 0.0005}), embed_fn=embed_by({"近い文書": 0.99})))
    assert below.text == ""                                     # reranker が最低限に届かなければ埋め込みが近くても選ばない


def test_reranker_unavailable_adds_nothing():
    async def none(query, texts):
        return None

    ctx = run(dc.build("x", search_fn=fake_search(sample()), rerank_fn=none, embed_fn=embed_by({})))
    assert ctx.text == "" and ctx.state == "no_rerank"


def test_read_only_reference_is_marked_do_not_copy(monkeypatch):
    monkeypatch.setattr(dc, "_manifest", lambda: {"simplefoc/Arduino-FOC": "copyable"})
    ctx = build("x")
    lines = {p.ident: l for p in ctx.knowledge for l in ctx.knowledge_text.splitlines() if p.ident and p.ident in l}
    assert "読んで学ぶだけ・写さない" in lines["simref:vedderb/bldc:motor_control/foc_math.c#L1-50"]
    assert "写してよい" in lines["simref:simplefoc/Arduino-FOC:src/FOCMotor.cpp"]


def test_unknown_copy_class_falls_back_to_read_only(monkeypatch):
    # 区分を確認できない参照の実装は「写さない」側へ倒す
    monkeypatch.setattr(dc, "_manifest", lambda: {})
    ctx = build("x", items=[item("simref:a/b:c.py", "題")], table={"題": 0.9})
    assert "写さない" in ctx.knowledge_text and dc.UNCHECKED_NOTE in ctx.knowledge_text


@pytest.mark.parametrize("items", [[], [item("simbench:x", "遠い")]])
def test_nothing_close_adds_nothing(items):
    ctx = build("ログイン画面の文言を直して", items=items, table={})
    assert ctx.text == "" and ctx.state == "empty"


def test_search_failure_and_timeout_are_empty_not_errors(monkeypatch):
    async def boom(params):
        raise RuntimeError("down")

    async def slow(params):
        await asyncio.sleep(1)

    ctx = run(dc.build("x", search_fn=boom))
    assert ctx.text == "" and ctx.state == "failed"
    monkeypatch.setattr(dc, "SEARCH_TIMEOUT_S", 0.01)
    ctx = run(dc.build("x", search_fn=slow))
    assert ctx.text == "" and ctx.state == "timeout" and ctx.took_ms >= 0


def test_does_not_depend_on_wording(monkeypatch):
    # 同じ文書が近ければ、言い回しが違っても（「シミュレーション」の語が無くても）同じ結果。依頼の語は選びに使わない。
    monkeypatch.setattr(dc, "_manifest", lambda: {"simplefoc/Arduino-FOC": "copyable"})
    a = build("インバータの電流制御の推定器を検証したい")
    b = build("センサレス制御のモデルを作って")
    assert a.text and a.text == b.text
    # 検索へは依頼の文がそのまま渡り、語の加工・分野の指定をしない。reranker へも同じ文
    s, r = fake_search(sample()), rerank_by(NEAR)
    run(dc.build("センサレス制御のモデルを作って", search_fn=s, rerank_fn=r, embed_fn=embed_by({})))
    assert s.params.q == "センサレス制御のモデルを作って" and s.params.types == dc.SEARCH_TYPES and r.query == s.params.q


def test_text_limit():
    many = [item(f"simref:o/r:{i}.py", "題" * 70, "抜" * 200) for i in range(3)] + [item(f"d:{i}", "概念" * 40, "説明" * 80) for i in range(3)]
    ctx = build("x", items=many, table={"題": 0.9, "概念": 0.9})
    assert 0 < len(ctx.text) <= dc.MAX_CHARS


def test_enrich_brief_appends_and_keeps_existing(monkeypatch):
    monkeypatch.setattr(dc, "_manifest", lambda: {})
    ctx = build("x")
    out = dc.enrich_brief({"goal": "g", "acceptance": "利用者が書いた条件", "background": "背景"}, ctx)
    assert out["acceptance"].startswith("利用者が書いた条件\n\n") and "simbench judge" in out["acceptance"]
    assert out["background"].startswith("背景\n\n") and dc.KNOWLEDGE_HEAD in out["background"]
    assert out["goal"] == "g"
    # 何も足す物が無ければ変わらない・欄が空でも足せる
    assert dc.enrich_brief({"goal": "g"}, dc.DevContext()) == {"goal": "g"}
    assert "simbench judge" in dc.enrich_brief({"goal": "g"}, ctx)["acceptance"]
    # 足すと上限を超える欄は足さない（元を消さない）
    long = "あ" * 5900
    assert dc.enrich_brief({"goal": "g", "acceptance": long}, ctx)["acceptance"] == long


def test_fetch_doc_candidates_unions_terms_and_caps_per_shard(monkeypatch):
    # 目的: 依頼のような長い文は Noesis の語の検索が全部の語を要求して 0〜数件になる。文全体と語ごとの検索の和を取り、分野ごとの上位だけ採る
    # （行の順は分野ごとで関連の順ではない）。重複は 1 つ。守りの判定は持たない（doc_rows が公開・AI 利用可の行だけ返す）。
    from app.knowledge import federated, noesis_tools

    def rows(q, limit, consumer="cloud"):
        table = {"長い文": [], "語甲": [{"ref": f"k:books/{i}", "source": "books", "ident": f"book:{i}"} for i in range(30)],
                 "語乙": [{"ref": "k:engineering/1", "source": "engineering", "ident": "simbench:a"}, {"ref": "k:books/0", "source": "books", "ident": "book:0"}]}
        return table[q], 0

    monkeypatch.setattr(noesis_tools, "doc_rows", rows)
    monkeypatch.setattr(noesis_tools, "doc_terms", lambda q: "語甲 語乙 字")
    out = federated.fetch_doc_candidates("長い文")
    idents = [r["ident"] for r in out]
    assert "simbench:a" in idents and len([i for i in idents if i.startswith("book:")]) == federated.DOC_PER_SHARD
    assert len(set(r["ref"] for r in out)) == len(out)
    assert federated.fetch_noesis("長い文", kinds=["doc"], limit=150) == out


def test_code_preface_order_and_setting(monkeypatch):
    from app.workflows import chat_persist as cp

    parts = cp._code_preface(["L"], "H", "R", "D", ["A"], "DOC")
    assert parts == ["L", "H", "R", "D", "A", "DOC"]
    assert cp._code_preface(["L"], "", "", "", [], "") == ["L"]

    from app.integrations.opencode import provider
    assert provider.DEFAULT_SETTINGS["dev_context"] is True


def test_chat_note_empty_when_nothing_close(monkeypatch):
    from app.workflows import chat_persist as cp

    async def empty(task, **kw):
        return dc.DevContext()

    monkeypatch.setattr(dc, "build", empty)

    class J:
        def log(self, *a, **k): ...

    buf = {"meta": {}}
    assert run(cp._dev_context_note(J(), buf, "x")) == "" and "dev_context" not in buf["meta"]

    async def some(task, **kw):
        return run_ctx

    run_ctx = dc.DevContext(knowledge=[dc.Pick("d:1", "題", "doc", 0.9)], knowledge_text="## 関連する知識（第二の脳）\n- a", took_ms=12.0)
    monkeypatch.setattr(dc, "build", some)
    assert run(cp._dev_context_note(J(), buf, "x")).startswith("## 関連する知識") and buf["meta"]["dev_context"]["knowledge"] == ["d:1"]


def test_nexarch_request_enriched_and_switchable(monkeypatch):
    from app.addons import agent_mcp
    from app.integrations.opencode import provider

    async def some(task, **kw):
        return dc.DevContext(conditions=[dc.Pick("simbench:a", "題", "benchmark", 0.9, status="verified")],
                             knowledge_text=dc.KNOWLEDGE_HEAD + "\n- k", conditions_text=dc.CONDITION_HEAD + "\n- c")

    monkeypatch.setattr(dc, "build", some)
    monkeypatch.setattr(provider, "get_settings", lambda: {"dev_context": True})
    out = run(agent_mcp._with_dev_context({"goal": "g", "acceptance": "既存"}))
    assert out["acceptance"] == "既存\n\n- c" and out["background"].endswith("- k")
    monkeypatch.setattr(provider, "get_settings", lambda: {"dev_context": False})
    assert run(agent_mcp._with_dev_context({"goal": "g"})) == {"goal": "g"}


def test_eval_scoring_and_fixture_shape():
    # 目的: 物差し（dev_context_eval）の数え方と、問いの組の形を守る。技術の依頼 20 件ほど・普通の依頼 20 件ほど、「シミュレーション」の語が無い依頼を含む。
    import json

    from app.knowledge import dev_context_eval as ev

    cases = json.loads(ev.FIXTURE.read_text(encoding="utf-8"))
    assert len(cases["tech"]) >= 20 and len(cases["plain"]) >= 20
    assert any("シミュレーション" not in c["q"] for c in cases["tech"])
    assert all(c["expect"] and all(isinstance(g, list) and g for g in c["expect"]) for c in cases["tech"])
    case = {"q": "q", "expect": [["simbench:a"], ["simref:x"]], "related": ["simref:"]}
    ok = dc.DevContext(knowledge=[dc.Pick("simref:x:1", "t", "code_ref", 1.0), dc.Pick("simbench:a", "t", "benchmark", 1.0)], knowledge_text="k", took_ms=100)
    bad = dc.DevContext(knowledge=[dc.Pick("other:1", "t", "doc", 1.0)], took_ms=300)
    s = ev.score([(case, ok), ({"q": "r", "expect": [["z"]]}, bad)], [("p1", dc.DevContext(took_ms=0)), ("p2", ok)])
    assert (s["recall"], s["tech"], s["added"], s["correct"], s["plain_empty"], s["plain"], s["mean_ms"]) == (1, 2, 3, 2, 1, 2, 125.0)
