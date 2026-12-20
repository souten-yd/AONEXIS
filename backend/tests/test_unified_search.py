"""資料の串刺し検索エンジン（knowledge/unified_search・search_index・GET /api/v1/search）。

目的（根拠: 2026-12-02 利用者「資料の串刺し検索エンジンを強化」「揺らぎ・請求項・高速化」。評価は ~/ControlDeck-評価/2026-12-02-串刺し検索エンジンの評価.md）:
- 番号の完全一致（表記ゆれ）が最上位に来ること。
- 守る資料（非公開の特許・規格・confidential）が手元の上位か範囲にあるとき Noesis へ問わないこと／公開だけなら問うこと。
- 種類の偏り（ニュースが件数で上を占める）を防ぐこと。
- 訳が予算内に返らないときは使わず、返った訳は覚えること。
- 古い入口（POST /knowledge/find）が同じ結果を返すこと。
- 表記ゆれ（長音・半角全角・ひらがな）・打ち間違い・請求項ごとの当たり（番号つき）・"句"・-除外。
- cloud（MCP）では守る資料・機密を返さないこと。
"""
from __future__ import annotations

import asyncio
import shutil
import time

import pytest

from app.config import data_dir
from tests.conftest import CSRF_HEADERS


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import context, federated, search_index, storage, store, unified_search as U

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    search_index._state.update(checked=0.0, path="")
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)
    U._embed_cache.clear()
    U._result_cache.clear()
    U._noesis_late.clear()
    U._translations.clear()

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(federated, "enabled", lambda: False)
    yield
    store._schema_ready.clear()


def _run(q, **kw):
    from app.knowledge import unified_search as U

    p = U.Params(q=q, rerank=False, translate=kw.pop("translate", False), noesis=kw.pop("noesis", False), **kw)
    return asyncio.run(U.search(p, use_cache=False))


def _patent(name, number, title, claims=None, sensitivity="public", **extra):
    from app.knowledge import store

    meta = {"category": "patent", "pub_number": number, "title": title, "assignees": ["Acme"], "section": "G",
            "pub_date": "2020-01-02", "claims": claims or [], **extra}
    r = store.add_document(name, [store.NewChunk(title + " の説明。" + number)], title=f"{number} {title}", meta=meta,
                           sensitivity=sensitivity, identifiers=[])
    return f"patents:{r['doc_id']}"


def test_number_variants_rank_first():
    from app.knowledge import store

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    a = _patent("pub", "JP2026116114A", "半導体装置")
    _patent("pub", "US6285999B1", "ノード順位づけ方法")
    for q in ("JP2026116114A", "JP2026116114", "jp2026-116114 の公報"):
        out = _run(q, types=("patent",))
        assert out["items"][0]["local_ref"] == a, q


def test_folding_and_typos_and_claim_numbers():
    from app.knowledge import search_index as si, store, unified_search as U

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    a = _patent("pub", "US1A", "サーバー装置", claims=[
        {"n": 1, "independent": True, "text": "ネットワークに接続されるサーバを備える装置"},
        {"n": 2, "independent": False, "text": "前記装置は電源を備える"},
        {"n": 3, "independent": False, "text": "前記電源はバッテリーである"}])
    assert si.fold("サーバー") == si.fold("サーバ") == si.fold("さーばー") and si.fold("ｻｰﾊﾞｰ") == si.fold("サーバ")
    out = _run("サーバ", types=("patent",), fields=("claims",))
    it = out["items"][0]
    assert it["local_ref"] == a and 1 in it["claims_hit"]
    assert _run("バッテリ", types=("patent",), fields=("claims",))["items"][0]["claims_hit"] == [3]
    assert _run("バッテリ", types=("patent",), fields=("claims",), claims="independent")["items"] == []     # 独立請求項だけ
    assert _run("ネットワーク サーバー装置", types=("patent",))["items"][0]["local_ref"] == a
    assert _run("ネットワクー", types=("patent",), fields=("claims",))["items"][0]["local_ref"] == a        # 打ち間違い（trigram の重なり）
    assert _run('"サーバー装置" -バッテリー', types=("patent",))["items"][0]["local_ref"] == a
    assert _run('"サーバー装置" -ネットワーク', types=("patent",), fields=("claims",))["items"] == []        # 除外
    assert U.Params(q="x").fields == ()


def test_noesis_query_is_decided_by_the_gate_table_not_by_the_search_words(monkeypatch):
    """Noesis へ問うかは、関所の表（access_rules.json の purposes.noesis_query）で決まる。既定は全部 allow
    （2026-12-20 利用者「検索語は検査しない。守るのは Noesis・knowledge から出ていく中身」。以前は結果の上位に守る資料があると問わなかった）。
    表で守る資料を deny にすれば、以前と同じく問わない（表を差し替えると判定が変わる）。"""
    from app.knowledge import access_gate, federated, store, unified_search as U

    monkeypatch.setattr(federated, "enabled", lambda: True)
    asked = []

    def fake(q, limit=40):
        asked.append(q)
        return []

    store.create_collection("mine", shard="patents", kind="patent", sensitivity="confidential")      # 守る資料（非公開の特許）
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    _patent("mine", "JP1A", "秘密のインバータ", sensitivity="confidential")
    out = asyncio.run(U.search(U.Params(q="秘密のインバータ", rerank=False, translate=False), noesis_fn=fake, use_cache=False))
    assert asked == ["秘密のインバータ"]
    assert out["items"][0]["protected"] is True                      # 手元の結果には出る
    rules = access_gate.default_rules()
    rules["purposes"]["noesis_query"] = {"protected": {"human": "deny", "local": "deny", "external": "deny"}}
    access_gate.set_rules_for_test(rules)
    try:
        asked.clear()
        out = asyncio.run(U.search(U.Params(q="秘密のインバータ", rerank=False, translate=False), noesis_fn=fake, use_cache=False))
        assert asked == [] and any("守る資料" in n for n in out["notes"])
        pub = _patent("pub", "US2A", "冷却ファン")
        out = asyncio.run(U.search(U.Params(q="冷却ファン", rerank=False, translate=False), noesis_fn=fake, use_cache=False))
        assert asked == ["冷却ファン"] and out["items"][0]["local_ref"] == pub
        asked.clear()      # 範囲に守るコレクションを指定したら、結果が公開でも問わない（表で deny のとき）
        asyncio.run(U.search(U.Params(q="冷却ファン", rerank=False, translate=False, collections=("mine",)), noesis_fn=fake, use_cache=False))
        assert asked == []
    finally:
        access_gate.set_rules_for_test(None)


def test_cloud_consumer_never_gets_protected_or_confidential():
    from app.knowledge import store

    store.create_collection("mine", shard="patents", kind="patent", sensitivity="confidential")
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    _patent("mine", "JP1A", "共通語 秘密", sensitivity="confidential")
    pub = _patent("pub", "US2A", "共通語 公開")
    refs = [i["local_ref"] for i in _run("共通語", consumer="cloud")["items"]]
    assert refs == [pub]


def test_types_are_balanced_against_news():
    from app.knowledge import store

    store.create_collection("news", shard="news", kind="news", sensitivity="public")
    for i in range(20):
        store.add_document("news", [store.NewChunk(f"電源回路のニュース {i} 電源 電源 電源 電源")], title=f"電源ニュース{i}", url=f"https://n/{i}", ext_id=f"n{i}")
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    pats = [_patent("pub", f"US3{c}", "電源回路") for c in "ABC"]
    out = _run("電源", per_page=6)
    assert set(pats) <= {i["local_ref"] for i in out["items"][:6]}
    assert sum(1 for i in out["items"][:6] if i["type"] == "news") <= 3        # 1 ページの半分まで（他の種類が足りなければ埋める）
    assert out["facets"]["types"]["news"] == 20 and out["facets"]["types"]["patent"] == 3


def test_slow_translation_is_skipped_then_remembered(monkeypatch):
    from app.knowledge import unified_search as U

    async def slow(q):
        await asyncio.sleep(0.4)
        return "power protection"

    monkeypatch.setattr(U, "translator", slow)
    monkeypatch.setattr(U, "cache_path", None)

    async def go():
        en, state = await U.translate_with_budget("電源保護", 0.05)
        assert (en, state) == ("", "skipped:slow")
        await asyncio.sleep(0.6)                                       # 裏で続けて覚える
        return await U.translate_with_budget("電源保護", 0.05)

    assert asyncio.run(go()) == ("power protection", "cached")
    en, state = asyncio.run(U.translate_with_budget("English only", 0.05))
    assert state == "off"


def test_translation_adds_english_terms(monkeypatch):
    from app.knowledge import store, unified_search as U

    async def fast(q):
        return "lightning protection"

    monkeypatch.setattr(U, "translator", fast)
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    a = _patent("pub", "US9A", "Lightning protection circuit")
    out = _run("雷保護", types=("patent",), translate=True)
    assert out["query"]["q_en"] == "lightning protection" and out["items"][0]["local_ref"] == a


def test_search_entrance_returns_the_engine_result(admin_client):
    from app.knowledge import store

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    a = _patent("pub", "US5A", "電力変換の装置")
    _patent("pub", "US6A", "別の発明")
    mine = _run("電力変換", types=("patent",))
    new = admin_client.get("/api/v1/search", params={"q": "電力変換", "types": "patent", "source": "local"}).json()
    assert [i["local_ref"] for i in new["items"]] == [i["local_ref"] for i in mine["items"]] and new["items"][0]["local_ref"] == a
    assert {"items", "facets", "took_ms", "notes", "timing_ms"} <= set(new) and "_cands" not in new
    assert admin_client.get("/api/v1/search", params={"q": "x", "types": "bogus"}).status_code == 422
    assert admin_client.get("/api/v1/search", params={"q": "x", "fields": "bogus"}).status_code == 422


def test_result_cache_is_dropped_when_data_changes():
    from app.knowledge import store, unified_search as U

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    _patent("pub", "US7A", "冷却ファン")
    p = lambda: U.Params(q="冷却ファン", rerank=False, translate=False, noesis=False, types=("patent",))
    first = asyncio.run(U.search(p()))
    assert asyncio.run(U.search(p()))["cached"] is True
    time.sleep(0.01)
    _patent("pub", "US8A", "冷却ファンの制御")
    again = asyncio.run(U.search(p()))
    assert not again.get("cached") and again["total"] == first["total"] + 1


def test_search_keeps_one_hop_relations(admin_client):
    """related=true は上位の文書から書誌の関係（引用する）を 1 段だけ足す（元の search_documents の 1 hop と同じ）。"""
    from app.knowledge import documents, store

    store.create_collection("lit", shard="patents", kind="patent", sensitivity="public")
    a = store.add_document("lit", [store.NewChunk("スイッチング損失を減らす。先行技術: 特許第7123456号")], title="特開2026-116114 インバータ",
                           body="【書誌事項】特開2026-116114\\n先行技術: 特許第7123456号")
    b = store.add_document("lit", [store.NewChunk("ゲート駆動回路")], title="特許第7123456号 電力変換装置", body="【書誌事項】特許第7123456号")
    ra, rb = f"patents:{a['doc_id']}", f"patents:{b['doc_id']}"
    old = documents.search_documents("スイッチング損失", names=["lit"], consumer="human", mode="fulltext")
    new = admin_client.get("/api/v1/search", params={"q": "スイッチング損失", "types": "patent", "source": "local", "related": "true"}).json()
    rows = [(r["local_ref"], r.get("relation", "match")) for r in new["items"] + new["related"]]
    assert old[0]["ref"] == ra and (rb, "cites") in rows and rows[0][0] == ra


def test_conversation_notes_are_left_out_and_news_cues_help():
    from app.knowledge import store

    store.create_collection("chat-abc", shard="general", kind="general", sensitivity="confidential")
    store.add_document("chat-abc", [store.NewChunk("リリース 新機能 発表 のメモ")], title="参照文献: リリースの質問")
    store.create_collection("news", shard="news", kind="news", sensitivity="public")
    store.add_document("news", [store.NewChunk("リリース 新機能 発表")], title="新機能のリリース", url="https://n/1", ext_id="n1")
    out = _run("リリース 新機能 発表")
    assert out["items"][0]["type"] == "news"
    out = _run("参照文献 リリース 新機能 発表")
    assert {i["type"] for i in out["items"]} == {"news"}           # 会話の置き場（chat-*）は kind=conversation になり、一般の分野の検索へ出ない（2026-12-05）


def test_index_is_updated_after_intake_write_not_at_search_time(monkeypatch):
    import time as _t

    from app.knowledge import intake, search_index as si, store

    monkeypatch.setattr(si, "DEBOUNCE_S", 0.05)
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    intake.write(intake.admit("pub", kind="document", sensitivity="public"), [store.NewChunk("冷却ファンの制御方法")], title="冷却ファン", meta={"category": "patent"})
    _t.sleep(0.6)
    assert any("patents:" in r["ref"] for r in si.search("冷却ファン", types=None))
    calls = []
    monkeypatch.setattr(si, "refresh", lambda *a, **k: calls.append(1))
    _run("冷却ファン")                                                 # 検索は印が同じなら更新しない
    _run("冷却ファン 制御")
    assert calls == []


def test_slow_embedding_returns_words_first_then_remembers(monkeypatch):
    from app.knowledge import store, unified_search as U

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    a = _patent("pub", "US5A", "冷却ファン")
    monkeypatch.setattr(U, "EMBED_WAIT_S", 0.05)

    async def slow_query_vector(question):
        import numpy as np

        await asyncio.sleep(1.5)
        return np.ones(1024, dtype="float32"), "embed-bge-m3"

    from app.knowledge import context

    monkeypatch.setattr(context, "query_vector", slow_query_vector)

    async def go():
        first = await U.search(U.Params(q="冷却ファン", rerank=False, translate=False, noesis=False), use_cache=True)
        await asyncio.sleep(1.8)
        second = await U.search(U.Params(q="冷却ファン", rerank=False, translate=False, noesis=False), use_cache=True)
        return first, second

    first, second = asyncio.run(go())
    assert first["items"][0]["local_ref"] == a and any("間に合わなかった" in n for n in first["notes"])
    assert not any("間に合わなかった" in n for n in second["notes"]) and not second.get("cached")


def test_clean_translation_keeps_english_around_japanese_names():
    """訳に日本語の固有名詞が混ざっても英語の語だけ使う（2026-12-03 評価: 捨てると英語の資料への橋が無くなる）。日本語だけなら使わない。"""
    from app.knowledge import unified_search as U

    assert U._clean_translation("NVIDIA の Cosmos 3 VLM local deployment") == "NVIDIA Cosmos 3 VLM local deployment"
    assert U._clean_translation("<think>x</think>\nnode ranking method") == "node ranking method"
    assert U._clean_translation("日本語だけ") == ""


def test_translated_terms_also_search_news(monkeypatch):
    """日本語の問いの英訳でニュースの索引も引く（日→英の橋）。訳が使えなければ引かない。"""
    from app.knowledge import store, unified_search as U

    async def fast(q):
        return "lightning protection"

    monkeypatch.setattr(U, "translator", fast)
    store.create_collection("news", shard="news", kind="news", sensitivity="public")
    store.add_document("news", [store.NewChunk("Lightning protection for aircraft")], title="Lightning protection for aircraft", url="https://n/1", ext_id="n1")
    seen = []
    real = U.news_term_search
    monkeypatch.setattr(U, "news_term_search", lambda q, uid, **kw: (seen.append(q), real(q, uid, **kw))[1])
    _run("雷保護", types=("news",), translate=True)
    assert "lightning protection" in seen
    seen.clear()
    _run("雷保護", types=("news",), translate=False)
    assert seen == ["雷保護"]


def test_named_title_beats_articles_across_types():
    """題名が問いと同じ候補（名指しの物・製品名）は、記事の合算に負けず上へ出る。部分一致（長い問いに題名が入るだけ）は加点しない。
    根拠: 2026-12-03 評価（段 2）物の MRR 0.14→0.90。題名の重み増し（部分一致）は特許・規格を悪くしたため、完全一致だけにした。"""
    from app.knowledge import unified_search as U

    thing = U.Cand(ref="noesis:t", type="thing", row={"title": "Waymo"})
    article = U.Cand(ref="n:1", type="news", row={"title": "Waymo recalls vehicles"})
    long_title = U.Cand(ref="n:2", type="news", row={"title": "Waymo"})
    cands = {c.ref: c for c in (thing, article)}
    U._title_signal(cands, "Waymo")                      # noqa: SLF001
    assert U.NAME_BOOST > 0
    assert thing.named and not article.named
    other = {"x": long_title}
    U._title_signal(other, "Waymo の最新ニュース")        # noqa: SLF001
    assert not long_title.named and "title" in long_title.ranks     # 題名が問いの一部に入るだけ: 順位の信号は付くが名指しではない



def test_later_pages_dig_deeper_than_the_first_30():
    """目的: 30 件（POOL）で結果が止まらず、続きのページで残りが出ること。1 ページ目の深さ（POOL）は変えないこと。
    評価: 同じ語を持つ公報を 75 件入れ、20 件ずつ全部のページを（画面と同じ cumulative で）取って、重複を除いた件数が 75 になる・最後のページで more が偽になる。
    根拠: 2026-12-04 利用者「いま 30 件しか検索されないけど仕様か」（POOL=30 で次のページが無かった）。"""
    from app.knowledge import store, unified_search as U

    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    for i in range(75):
        _patent("pub", f"JP20990{i:05d}A", f"冷却装置の制御 {i}")
    first = _run("冷却装置", types=("patent",), per_page=20)
    assert first["depth"] == U.POOL and len(first["items"]) == 20 and first["more"] is True
    assert first["query"]["noesis"] == "none"
    seen = {i["local_ref"] for i in first["items"]}
    page, last = 2, first
    while last["more"] and page < 12:
        last = _run("冷却装置", types=("patent",), per_page=20, page=page, cumulative=True)      # 画面の続きの読み込みと同じ（先頭から返す。切れ目で抜けない）
        assert last["depth"] > U.POOL and len(last["items"]) <= page * 20
        seen |= {i["local_ref"] for i in last["items"]}
        page += 1
    assert len(seen) == 75
    assert last["more"] is False


def test_search_api_reports_more_and_drops_superseded_on_request(admin_client):
    """目的: GET /api/v1/search が続きの有無（more）と Noesis に問うたかの状態（query.noesis）を返し、画面の指定（drop_superseded）で規格の旧版を除くこと。
    評価: 現行と旧版の規格を 1 件ずつ入れ、指定なしでは 2 件・指定ありでは現行だけが返る。
    根拠: 2026-12-04 Knowledge の「探す」を POST /knowledge/find から GET /search へ替えた（find は旧版を除いていた）。"""
    from app.knowledge import store

    store.create_collection("standards", shard="standards", kind="standard", sensitivity="public")
    for status, title in (("current", "DEMO-STD 1:2026 架空の耐久試験"), ("superseded", "DEMO-STD 1:2020 架空の耐久試験")):
        store.add_document("standards", [store.NewChunk(title + " の本文。耐久試験の方法。")], title=title,
                           meta={"category": "standard", "standard": {"status": status, "designation": title.split(" 架空")[0]}}, sensitivity="public", identifiers=[])
    both = admin_client.get("/api/v1/search", params={"q": "耐久試験", "types": "standard"}).json()
    assert both["more"] is False and both["query"]["noesis"] in ("not_linked", "none")
    assert len(both["items"]) == 2
    kept = admin_client.get("/api/v1/search", params={"q": "耐久試験", "types": "standard", "drop_superseded": "true"}).json()
    assert len(kept["items"]) == 1 and "2020" not in (kept["items"][0]["title"] + kept["items"][0]["detail"].get("number", ""))


def test_purchased_book_does_not_stop_asking_noesis_but_secrets_still_do(monkeypatch):
    """目的: 購入した本（local_only）が結果にある・範囲にあるだけでは、家の Noesis へ問うのを止めない。秘密（非公開の特許・案件・規格）は今までどおり止める。
    根拠: 2026-12-12 利用者「無駄に止めなくて良い。必要な防御のみ徹底して」。『POWER ELECTRONICS HANDBOOK』（local_only）が技術の問いの上位に入り、横断検索が Noesis を問わなくなっていた。
    本の中身をクラウドへ出さない守り（is_protected_doc・手元の結果の protected）は変えない。"""
    from app.knowledge import federated, protection, store, unified_search as U

    monkeypatch.setattr(federated, "enabled", lambda: True)
    asked = []

    def fake(q, limit=40):
        asked.append(q)
        return []

    store.create_collection("shelf", shard="general", kind="book", sensitivity="confidential")
    r = store.add_document("shelf", [store.NewChunk("円柱まわりの流れの抗力係数の説明")], title="流体力学ハンドブック", sensitivity="confidential", ai_use="local_only")
    ref = f"general:{r['doc_id']}"
    out = asyncio.run(U.search(U.Params(q="円柱まわりの流れ 抗力係数", rerank=False, translate=False), noesis_fn=fake, use_cache=False))
    assert asked == ["円柱まわりの流れ 抗力係数"]                                  # 本が結果にあっても Noesis に問う
    assert any(it.get("local_ref") == ref and it.get("protected") for it in out["items"])      # 本の守り（中身を外へ出さない）は残る
    assert protection.is_protected_doc({"ref": ref, "ai_use": "local_only"}) and not protection.is_secret_doc({"ref": ref, "ai_use": "local_only"})
    out2 = asyncio.run(U.search(U.Params(q="円柱まわりの流れ 抗力係数", rerank=False, translate=False, collections=("shelf",)), noesis_fn=fake, use_cache=False))
    assert out2["query"]["noesis"] == "used" and not any("守る資料" in n for n in out2["notes"])      # 本の資料集を範囲にしても止めない（同じ問いは覚えた答えを使う）
    assert protection.is_secret_doc({"ref": "standards:1", "ai_use": "local_only"})      # 規格は秘密


def test_rerank_over_budget_keeps_running_in_the_background(monkeypatch):
    # 目的: 並べ直しが予算（RERANK_BUDGET_S）を超えたら今回は使わないが、裏の呼び出しは打ち切らずに最後まで走らせる（reranker の起動を殺さず、次の検索で温まっている）。
    # 根拠: 2026-12-13 物差し v1 で、本番の検索の並べ直しが 100 問中 0 回しか効いていなかった。打ち切りで GPU の reranker の起動（初回 約 4 秒）ごと止まり、毎回冷えていた。
    from app.knowledge import unified_search as U
    from app.workflows import research_tools as rt
    finished = []

    async def slow(q, texts, keep):
        await asyncio.sleep(0.2)
        finished.append(True)
        return [1.0] * len(texts)
    monkeypatch.setattr(rt, "rerank_scores", slow)
    monkeypatch.setattr(U, "RERANK_BUDGET_S", 0.05)

    async def run():
        pool = [U.Cand(ref=f"x:{i}", type="general", origin=["local"], row={"title": f"t{i}"}) for i in range(3)]
        used = await U._rerank("q", pool)
        await asyncio.sleep(0.3)
        return used
    assert asyncio.run(run()) is False and finished == [True]


def test_search_health_rates_and_diagnostic_warns_when_a_stage_keeps_missing(monkeypatch):
    # 目的: 検索の段（意味の検索・並べ直し・Noesis）が時間内に間に合った割合を覚え、半分以上落ちている段があれば診断「検索の速さ」が警告する。対象でない回（Noesis を問わない等）は数えない。
    # 根拠: 2026-12-13 物差し v1。埋め込みが 1 回 2.7 秒で意味の検索がほぼ毎回落ち、並べ直しは 100 問中 0 回しか効いていなかったのに、どこにも出ていなかった（直したら検知する診断も足す決まり）。
    from app.diagnostics import selftest
    from app.knowledge import unified_search as U
    monkeypatch.setattr(U, "_health", [])
    for i in range(12):
        U._record_health(degraded=i % 4 != 0, rerank_wanted=True, reranked=True, noesis_state="used" if i % 2 else "none")
    h = U.health()
    assert h["embed"]["ok_rate"] == 0.25 and h["rerank"]["ok_rate"] == 1.0 and h["noesis"]["n"] == 6
    status, text = selftest._search_health()
    assert status == "warn" and "意味の検索" in text


def test_tech_scope_picks_noesis_tech_docs_deeply_and_filters_kinds(admin_client, monkeypatch):
    """目的: 画面の「技術」の分野（types=tech）が、Noesis の講座（ocw:）・ベンチマーク（simbench:）・参照の実装（simref:）だけを文書の行で深く取り、
    kinds で細かく絞れること。手元は問わない・種類は search_weights.material_kind の 1 か所で見分ける（別の表を作らない）。画面（human）へは家の中だけの講座も出し、守る印が付くこと。
    根拠: 2026-12-13 利用者「通常検索は分野ごとに選択できると思うので」。既存の種類のタブでは講座などが「一般」にまとまって選べなかった。"""
    from app.knowledge import federated

    monkeypatch.setattr(federated, "enabled", lambda: True)
    seen = {}
    rows = [
        {"kind": "doc", "ref": "d1", "title": "流体力学の講義", "ident": "ocw:mit/fluid/1", "source": "ocw", "ai_use": "local_only", "point": "流体の式"},
        {"kind": "doc", "ref": "d2", "title": "キャビティ流れの基準解", "ident": "simbench:cavity", "source": "bench", "ai_use": "allowed", "point": "流体の基準"},
        {"kind": "doc", "ref": "d3", "title": "流体ソルバの実装", "ident": "simref:openfoam:icoFoam", "source": "ref", "ai_use": "allowed", "point": "流体の実装"},
        {"kind": "doc", "ref": "d4", "title": "ふつうの文書", "ident": "other:1", "source": "web", "ai_use": "allowed", "point": "流体"},
    ]

    def fake_fetch(q, limit=40, kinds=None, consumer="cloud"):
        seen.update(kinds=kinds, consumer=consumer, limit=limit)
        return rows

    monkeypatch.setattr(federated, "fetch_noesis", fake_fetch)
    get = lambda **kw: admin_client.get("/api/v1/search", params={"q": "流体", "types": "tech", **kw})
    out = get().json()
    assert seen["kinds"] == ["doc"] and seen["consumer"] == "human"                       # 文書の行を深く・画面の consumer
    by = {i["noesis_ref"]: i for i in out["items"]}
    assert set(by) == {"d1", "d2", "d3"} and {i["kind"] for i in by.values()} == {"lecture", "benchmark", "code_ref"}      # ふつうの文書は出ない
    assert by["d1"]["protected"] is True and by["d2"]["protected"] is False               # 家の中だけの講座は画面に出て、印が付く
    assert [i["noesis_ref"] for i in get(kinds="benchmark").json()["items"]] == ["d2"]
    assert {i["noesis_ref"] for i in get(kinds="lecture,code_ref").json()["items"]} == {"d1", "d3"}
    assert get(kinds="bogus").status_code == 422
    assert admin_client.get("/api/v1/search", params={"q": "流体", "types": "lecture,code_ref"}).status_code == 200      # 新しい形: 種類を直接渡す（tech は互換の短縮）
    assert admin_client.get("/api/v1/search", params={"q": "流体", "types": "general", "kinds": "lecture"}).status_code == 422
