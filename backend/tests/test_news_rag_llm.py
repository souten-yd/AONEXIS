"""目的: ニュースの RAG への蓄積・LLM の選択と外部送信の許可・更新のタイミング・日刊週刊のまとめの試験。外へは通信しない（LLM・埋め込み・ページ取得は全部モック）。

根拠: 2026-11-23 利用者「ニュースページ及びフィードの更新タイミング、その際に利用する LLM は個別に設定できること。このデータは基本公開情報だと
思うので OpenRouter の無料 LLM の利用を想定している。もちろんローカル LLM でも良い。検索した情報については、RAG に蓄積し、後で串刺し検索へ
利用したりできるようにして。ニュース用のデータベースは他と分けておいて。」
守ること:
- 記事は知識基盤の分野 news（public）へ入り、横断検索（クラウド向けを含む）に出る。本文の取り込みは設定を入れたときだけ。
- クラウドのモデルを選んでいて外部への送信が許可されていなければ、ローカルへ黙って切り替えず、その回のまとめを作らない（理由を残す）。
- クラウドへ出来事・チャットの題・好みは送らない。LLM が落ちたら、印つきの見出しの一覧のまとめになる。
- まとめの時刻・曜日・取得しない時間帯・通知。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from sqlalchemy import delete, select


def _patch_module_sleep(monkeypatch, module, fake_sleep) -> None:
    """module が使う asyncio.sleep だけを差し替える。`monkeypatch.setattr(module.asyncio, "sleep", ...)` は asyncio モジュールそのものを
    プロセス全体で差し替えるので、試験の間に動いていたセッションの常駐の周期（pause_recovery_loop など）の `asyncio.sleep(1)` まで
    fake_sleep（CancelledError を投げる）に当たって周期が黙って死に、後の全体実行の試験が待ちを使い切って落ちた（台帳 #56。
    診断で fake_sleep:499 を特定）。module の名前 asyncio だけを、sleep だけ違う代理へ向ける。"""
    import types

    proxy = types.SimpleNamespace(**{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith("__")})
    proxy.sleep = fake_sleep
    monkeypatch.setattr(module, "asyncio", proxy)

from app.alerts import events
from app.knowledge import context, ingest, store as kstore
from app.models_mgmt import cloud
from app.news import channels, digest, gist, llm, rag, service, settings, sources, store
from app.news import db as news_db
from app.news.db import NewsAction, NewsDigest, NewsItem
from tests.test_news import add, user_id

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
FAKE_DIM = 4


def _vec(text: str) -> np.ndarray:
    v = np.zeros(FAKE_DIM, dtype=np.float32)
    v[0 if "Qwen" in text else 1 if "ROCm" in text else 2] = 1.0
    return v


@pytest.fixture(autouse=True)
def isolated(client, tmp_path, monkeypatch):
    """設定・クラウドの設定は試験ごとの場所へ。ニュースの DB・RAG の news は空から。埋め込みと LLM は偽物（外へ出ない）。"""
    monkeypatch.setattr(sources, "_path", lambda: tmp_path / "news" / "sources.json")
    monkeypatch.setattr(settings, "_path", lambda: tmp_path / "news" / "settings.json")
    monkeypatch.setattr(channels, "_path", lambda: tmp_path / "news" / "channels.json")
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path)
    with news_db.session() as db:
        for model in (NewsAction, NewsItem, NewsDigest):
            db.execute(delete(model))
        db.commit()
    kstore.delete_collection("news")

    async def fake_embed(chunks, collection):
        for c in chunks:
            c.vector = _vec(c.text)
        return "fake-embed", True

    async def fake_query(question):
        return _vec(question), "fake-embed"

    monkeypatch.setattr(ingest, "_embed", fake_embed)
    monkeypatch.setattr(context, "query_vector", fake_query)
    service._last.update(started=0.0, finished=None, new=0, gist=None, rag=None)
    yield
    kstore.delete_collection("news")


def item(url: str, title: str, *, summary: str = "", kind: str = "news", source: str = "S", key: str = "rss:s") -> dict:
    return {"id": 0, "kind": kind, "source": source, "source_key": key, "title": title, "url": url, "summary": summary,
            "published_at": "2026-11-23T10:00:00Z", "topics": ["Qwen"], "gist": ""}


def run(coro):
    return asyncio.run(coro)


# ---- RAG の分野 news ----

def test_items_go_to_the_news_shard_as_public_and_show_in_cross_search():
    out = run(rag.ingest_items([item("https://a.test/1", "Qwen の新モデル", summary="量子化が速い"), item("https://a.test/2", "ROCm 7 が出た")],
                               {"https://a.test/1": ["ローカル LLM"]}))
    assert out["added"] == 2 and out["embedded"] is True
    ref = kstore.find_collection("news")
    assert (ref.shard, ref.kind, ref.sensitivity) == ("news", "news", "public")
    assert kstore.shard_path("news").name == "news.sqlite3" and kstore.shard_path("news").parent.name == "knowledge"
    # 横断検索（クラウド向け＝公開だけ）にも出る
    hits = kstore.search_all("Qwen", consumer="cloud", query_vector=_vec("Qwen"), model="fake-embed")
    assert hits and hits[0]["collection"] == "news" and hits[0]["sensitivity"] == "public" and hits[0]["url"] == "https://a.test/1"
    assert "ローカル LLM" in hits[0]["text"]                                # チャンネル名も文書に入る


def test_same_url_is_updated_not_duplicated_and_unchanged_is_skipped():
    run(rag.ingest_items([item("https://a.test/1", "Qwen の新モデル")], {}))
    again = run(rag.ingest_items([item("https://a.test/1", "Qwen の新モデル")], {}))
    assert again["added"] == 0 and again["unchanged"] == 1
    run(rag.ingest_items([item("https://a.test/1", "Qwen の新モデルが更新された")], {}))
    docs = kstore.list_documents("news")
    assert len(docs) == 1 and "更新された" in docs[0]["title"]


def test_events_are_never_put_in_rag():
    out = run(rag.ingest_items([item("/settings?news-event=1-2", "警報", kind="event")], {}))
    assert out["added"] == 0 and kstore.find_collection("news") is None


def test_fulltext_is_read_only_when_the_setting_is_on(monkeypatch):
    from app.workflows import research_tools

    calls = []

    async def fake_read(url, focus="", max_chars=6000, **kw):
        calls.append(url)
        return {"ok": True, "text": "本文の段落 Qwen がとても速い。"}

    monkeypatch.setattr(research_tools, "read_page", fake_read)
    run(rag.ingest_items([item("https://a.test/1", "題")], {}, fulltext=False))
    assert calls == []
    run(rag.ingest_items([item("https://a.test/2", "別の題")], {}, fulltext=True))
    assert calls == ["https://a.test/2"]
    body = kstore.search(["news"], "とても速い", mode="fulltext")
    assert body and "本文の段落" in body[0]["text"]


def test_fulltext_stops_when_external_reading_is_blocked(monkeypatch):
    from app.security.offline import ExternalResearchBlocked
    from app.workflows import research_tools

    calls = []

    async def blocked(url, **kw):
        calls.append(url)
        raise ExternalResearchBlocked("止まっています")

    monkeypatch.setattr(research_tools, "read_page", blocked)
    out = run(rag.ingest_items([item(f"https://a.test/{i}", f"題 {i}") for i in range(3)], {}, fulltext=True))
    assert out["added"] == 3 and len(calls) == 1             # 1 回断られたら、以後の本文は読まない（題と抜粋だけで登録）


def test_prune_keeps_rag_by_default_and_removes_it_when_set(monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(days=5)
    for i in range(3):
        add(f"https://p.test/{i}", title=f"Qwen {i}", published=old + timedelta(hours=i))
    with news_db.session() as db:
        rows = [store.item_dict(r) for r in db.scalars(select(NewsItem))]
    run(rag.ingest_items(rows, {}))
    assert len(kstore.list_documents("news")) == 3
    # 既定（残す）: ニュースの DB からは消えるが RAG は残る
    saved = service._save([], "keep")
    assert saved["removed_urls"] == []
    with news_db.session() as db:
        removed: list[str] = []
        assert store.prune(db, 1, removed) == 2 and len(removed) == 2
    assert len(kstore.list_documents("news")) == 3
    assert rag.delete_urls(removed) == 2 and len(kstore.list_documents("news")) == 1


def test_refresh_ingests_new_items_and_reports(monkeypatch, tmp_path):
    published = datetime.now(timezone.utc)

    async def fetch():
        return [sources.make_item(kind="news", source="Fake", source_key="rss:fake", title="Qwen が速い", url="https://f.test/1",
                                  summary="抜粋", published=published)]

    monkeypatch.setattr(sources, "build_sources", lambda cfg, ch=None: [sources.Source("rss:fake", "Fake", "news", fetch)])
    out = run(service.refresh(force=True))
    assert out["new"] == 1 and out["after"]["rag"]["added"] == 1
    assert service.status()["last"]["rag"]["added"] == 1
    assert [d["ext_id"] for d in kstore.list_documents("news")] == ["https://f.test/1"]


def test_rag_failure_does_not_fail_the_fetch(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("埋め込みの故障")

    monkeypatch.setattr(rag, "ingest_items", boom)
    saved = {"changed": [item("https://a.test/1", "題")], "removed_urls": []}
    info = run(service._after_save(saved, settings.load()))
    assert "RuntimeError" in info["rag"]["error"]


def test_semantic_search_endpoint_marks_archived_items(admin_client):
    keep = add("https://s.test/keep", title="Qwen の話", published=datetime.now(timezone.utc))
    with news_db.session() as db:
        rows = [store.item_dict(r) for r in db.scalars(select(NewsItem))]
    gone = item("https://s.test/gone", "Qwen の古い記事")
    run(rag.ingest_items(rows + [gone], {}))
    r = admin_client.get("/api/v1/news/semantic", params={"q": "Qwen"})
    assert r.status_code == 200
    body = r.json()
    by_url = {i["url"]: i for i in body["items"]}
    assert body["semantic"] is True
    assert by_url["https://s.test/keep"]["id"] == keep and "archived" not in by_url["https://s.test/keep"]
    assert by_url["https://s.test/gone"]["archived"] is True and by_url["https://s.test/gone"]["id"] == 0


def test_search_scope_accepts_news(admin_client):
    run(rag.ingest_items([item("https://a.test/1", "Qwen の新モデル")], {}))
    r = admin_client.get("/api/v1/search", params={"q": "Qwen", "types": "news", "source": "local"})
    assert r.status_code == 200 and r.json()["items"] and r.json()["items"][0]["collection"] == "news"


# ---- LLM の選択と外部送信の許可 ----

def configure_openrouter(models, *, egress):
    cloud.save_provider("openrouter", {"api_key": "-".join(["sk", "or", "v1", "secretvalue1234"])})
    cloud.save_provider("openrouter", {"enabled": True, "models": models})
    if egress:
        cloud.save_egress({"news": True})


def test_news_is_a_cloud_caller_shown_in_the_egress_screen(admin_client):
    assert "news" in cloud.CALLERS and cloud.CALLER_LABELS["news"] == "ニュース（公開情報だけ）"
    r = admin_client.get("/api/v1/models/cloud")
    assert r.status_code == 200 and r.json()["egress"]["news"] is False and r.json()["caller_labels"]["news"] == "ニュース（公開情報だけ）"
    assert cloud.save_egress({"news": True})["egress"]["news"] is True


def test_options_put_free_models_first_and_mark_paid():
    configure_openrouter(["anthropic/claude-x", "meta/llama:free", "acme/zero-price", "acme/aaa:free"], egress=False)
    out = llm.options([{"id": "auto", "name": "auto"}], frozenset({"acme/zero-price"}))
    names = [(r["id"].split("/", 1)[1], r["free"], r["paid"]) for r in out["cloud"]]
    assert [n[0] for n in names] == ["acme/aaa:free", "acme/zero-price", "meta/llama:free", "anthropic/claude-x"]
    assert [r["free"] for r in out["cloud"]] == [True, True, True, False]            # 無料が先
    assert out["cloud"][-1]["id"].endswith("anthropic/claude-x") and out["cloud"][-1]["paid"] is True
    assert out["egress"] is False and out["local"] == [{"id": "auto", "name": "auto"}]


def test_cloud_model_without_permission_is_not_allowed_and_never_falls_back_to_local():
    configure_openrouter(["meta/llama:free"], egress=False)
    with pytest.raises(llm.LlmNotAllowed, match="外部への送信が許可されていません"):
        run(llm.complete("cloud:openrouter/meta/llama:free", [{"role": "user", "content": "x"}]))
    configure_openrouter(["meta/llama:free"], egress=True)
    llm.check_allowed("cloud:openrouter/meta/llama:free")                           # 許可があれば通る
    with pytest.raises(llm.LlmNotAllowed):
        llm.check_allowed("cloud:openrouter/other/model")                             # 選ばれていないモデルは通さない
    llm.check_allowed("auto")                                                         # ローカルは許可の対象外


def test_cloud_call_goes_through_the_gateway_as_the_news_caller(monkeypatch):
    configure_openrouter(["meta/llama:free"], egress=True)
    seen = {}

    class FakeProvider:
        async def complete(self, request):
            seen.update(client=request.client, model=request.model, base=request.base_url, local_only=request.local_only)
            return "答え"

    from app.models_mgmt import runtime_provider

    monkeypatch.setattr(runtime_provider, "provider_for_request", lambda request: FakeProvider())
    assert run(llm.complete("cloud:openrouter/meta/llama:free", [{"role": "user", "content": "x"}])) == "答え"
    assert seen["client"] == "news" and seen["model"] == "cloud:openrouter/meta/llama:free" and "/v1" in seen["base"]


def test_llm_options_endpoint(admin_client, monkeypatch):
    from app.news import router as news_router

    configure_openrouter(["meta/llama:free", "anthropic/claude-x"], egress=True)

    async def fake_local(user):
        return [{"id": "auto", "name": "auto"}, {"id": "qwen-local", "name": "Qwen ローカル"}]

    async def no_remote():
        return frozenset()

    monkeypatch.setattr(news_router, "_local_models", fake_local)
    monkeypatch.setattr(news_router, "_free_model_ids", no_remote)
    body = admin_client.get("/api/v1/news/llm-options").json()
    assert [m["id"] for m in body["local"]] == ["auto", "qwen-local"] and body["egress"] is True
    assert [(m["id"], m["free"]) for m in body["cloud"]] == [("cloud:openrouter/meta/llama:free", True), ("cloud:openrouter/anthropic/claude-x", False)]


# ---- まとめ ----

def seed_articles(now=None):
    now = now or datetime.now(timezone.utc)
    add("https://d.test/1", title="Qwen の新モデルが出た", summary="量子化に対応", published=now - timedelta(hours=3), topics=["Qwen"])
    add("https://d.test/2", title="llama.cpp が高速化", summary="ROCm 対応", published=now - timedelta(hours=5), topics=["llama.cpp"])
    add("https://d.test/3", title="先月の記事 Qwen", published=now - timedelta(days=20), topics=["Qwen"])
    me = user_id("digest-user")
    add(f"/settings?news-event={me}-1", title="秘密の警報", kind="event", source="ControlDeck", uid=me, published=now - timedelta(hours=1))


GOOD_DIGEST = ("## ローカル LLM\n- 傾向: モデルの量子化と高速化が進んでいる。[1][2]\n- 主な技術・製品: Qwen の新モデルと llama.cpp。[1][2][9]\n- 注目点: ROCm 対応。[2]\n"
               "## 今日の 3 行\n- Qwen が出た。[1]\n- llama.cpp が速くなった。[2]\n- ROCm 対応が進む。[2]\n")


class Spy:
    def __init__(self, answer=GOOD_DIGEST):
        self.calls, self.answer = [], answer

    async def __call__(self, model, messages, **kw):
        self.calls.append((model, messages))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_digest_with_llm_cites_only_real_items_and_excludes_events_and_old_items(monkeypatch):
    seed_articles()
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    row = run(digest.generate("daily", "2026-11-23"))
    assert row["fallback"] is False and row["error"] == "" and row["model"] == "auto"
    assert "[1]" in row["body"] and "[9]" not in row["body"]                          # 存在しない番号の出典は消す
    sent = "\n".join(m["content"] for m in spy.calls[0][1])
    assert "Qwen の新モデルが出た" in sent and "llama.cpp が高速化" in sent
    assert "秘密の警報" not in sent and "先月の記事" not in sent                        # 出来事・期間外は渡さない
    assert len(row["item_ids"]) == 2


def test_digest_cloud_without_permission_makes_nothing_and_does_not_use_local(monkeypatch):
    seed_articles()
    cfg = settings.load()
    cfg["llm"]["digest_model"] = "cloud:openrouter/meta/llama:free"
    cfg["digest_weekly"]["enabled"] = False
    settings.save(cfg)
    configure_openrouter(["meta/llama:free"], egress=False)
    called = []

    from app.models_mgmt import runtime_provider

    monkeypatch.setattr(runtime_provider, "provider_for_request", lambda r: called.append(r) or None)
    notified = []
    monkeypatch.setattr(events, "notify_event", lambda *a, **k: notified.append(k))
    row = run(digest.generate("daily", "2026-11-23"))
    assert row["body"] == "" and "外部への送信が許可されていません" in row["error"] and row["fallback"] is False
    assert called == [] and notified == []                                            # LLM を呼ばない・ローカルへ落とさない・通知しない
    # 見張りは「作った」と数える（毎分やり直さない）
    assert run(digest.run_due(datetime(2026, 11, 23, 23, 0))) == []


def test_cloud_digest_sends_only_public_article_fields(monkeypatch):
    seed_articles()
    cfg = settings.load()
    cfg["llm"]["digest_model"] = "cloud:openrouter/meta/llama:free"
    settings.save(cfg)
    configure_openrouter(["meta/llama:free"], egress=True)
    from app.database import SessionLocal
    from app.models import Conversation

    me = user_id("digest-user")
    with SessionLocal() as db:
        db.add(Conversation(id="newstest-digest", title="未公開の発明の相談", owner_user_id=me, updated_at=datetime.now(timezone.utc)))
        db.commit()
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    try:
        run(digest.generate("daily", "2026-11-23"))
    finally:
        with SessionLocal() as db:
            db.execute(delete(Conversation).where(Conversation.id == "newstest-digest"))
            db.commit()
    model, messages = spy.calls[0]
    text = "\n".join(m["content"] for m in messages)
    assert model.startswith("cloud:") and "未公開の発明" not in text and "秘密の警報" not in text and "digest-user" not in text


def test_digest_falls_back_to_marked_headlines_when_llm_fails(monkeypatch):
    seed_articles()
    monkeypatch.setattr(llm, "complete", Spy(llm.LlmUnavailable("接続できません")))
    row = run(digest.generate("daily", "2026-11-23"))
    assert row["fallback"] is True and "接続できません" in row["error"]
    assert "- Qwen の新モデルが出た" in row["body"] and "llama.cpp が高速化" in row["body"] and "[1]" in row["body"]


def test_digest_notifies_when_made_and_regenerate_replaces(monkeypatch):
    seed_articles()
    monkeypatch.setattr(llm, "complete", Spy())
    sent = []
    monkeypatch.setattr(events, "notify_event", lambda kind, **k: sent.append((kind, k)))
    run(digest.generate("daily", "2026-11-23"))
    run(digest.generate("daily", "2026-11-23"))
    assert [k for k, _ in sent] == ["news_digest", "news_digest"]
    assert "news_digest" in events.KIND_BY_ID and events.KIND_BY_ID["news_digest"].default is True and events.KIND_BY_ID["news_digest"].label == "ニュースのまとめ"
    with news_db.session() as db:
        assert len(db.scalars(select(NewsDigest)).all()) == 1


def test_digest_api_lists_and_returns_sources(admin_client, monkeypatch):
    seed_articles()
    monkeypatch.setattr(llm, "complete", Spy())
    monkeypatch.setattr(events, "notify_event", lambda *a, **k: None)
    r = admin_client.post("/api/v1/news/digests/run", json={"period": "daily"}, headers={"X-Requested-With": "ControlDeck"})
    assert r.status_code == 200 and r.json()["period"] == "daily"
    listing = admin_client.get("/api/v1/news/digests").json()
    assert listing["latest"]["daily"]["label"] == "今朝のまとめ" and listing["latest"]["weekly"] is None
    detail = admin_client.get(f"/api/v1/news/digests/{listing['digests'][0]['id']}").json()
    assert {s["url"] for s in detail["sources"]} == {"https://d.test/1", "https://d.test/2"} and detail["sources"][0]["n"] == 1
    assert all(isinstance(s["topics"], list) for s in detail["sources"])     # 話題の絞り込みへ移る印に使う（2026-11-24 利用者）
    assert admin_client.get("/api/v1/news/digests/99999").status_code == 404
    assert admin_client.post("/api/v1/news/digests/run", json={"period": "monthly"}, headers={"X-Requested-With": "ControlDeck"}).status_code == 422


# ---- 一言要約と話題の語 ----

def test_gist_is_off_by_default_and_adds_gist_and_topics_when_on(monkeypatch):
    first = add("https://g.test/1", title="Qwen の新モデル", published=datetime.now(timezone.utc))
    rows = [store.item_dict(r) for r in news_db.session().scalars(select(NewsItem))]
    spy = Spy("1|新しいモデルが出た|Qwen, 量子化\n9|範囲外|X")
    monkeypatch.setattr(llm, "complete", spy)
    assert run(gist.enrich(rows)) == {"done": 0, "error": ""} and spy.calls == []        # 既定は切
    cfg = settings.load()
    cfg["llm"]["gist_enabled"] = True
    settings.save(cfg)
    assert run(gist.enrich(rows))["done"] == 1
    with news_db.session() as db:
        row = db.get(NewsItem, first)
        assert row.gist == "新しいモデルが出た" and "量子化" in row.topics
    assert "Qwen の新モデル" in spy.calls[0][1][1]["content"]


def test_gist_with_cloud_model_but_no_permission_does_nothing(monkeypatch):
    add("https://g.test/1", title="題", published=datetime.now(timezone.utc))
    rows = [store.item_dict(r) for r in news_db.session().scalars(select(NewsItem))]
    cfg = settings.load()
    cfg["llm"].update(gist_enabled=True, gist_model="cloud:openrouter/meta/llama:free")
    settings.save(cfg)
    configure_openrouter(["meta/llama:free"], egress=False)
    out = run(gist.enrich(rows))
    assert out["done"] == 0 and "許可されていません" in out["error"]


# ---- 更新のタイミング ----

def at(day: int, hour: int, minute: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute)          # 2026-11-23 は月曜


def test_settings_defaults_and_validation(admin_client):
    body = admin_client.get("/api/v1/news/settings").json()
    cfg = body["settings"]
    assert cfg["digest_daily"] == {"enabled": True, "time": "06:30"} and cfg["digest_weekly"] == {"enabled": True, "weekday": 0, "time": "07:00"}
    assert cfg["rag"] == {"enabled": True, "fulltext": False, "on_prune": "keep"} and cfg["llm"]["gist_enabled"] is False
    assert body["weekdays"][0] == "月" and body["interval_minutes"] == 30
    h = {"X-Requested-With": "ControlDeck"}
    for bad in ({"digest_daily": {"time": "6:30"}}, {"digest_weekly": {"weekday": 7}}, {"feed_refresh_minutes": 0},
                {"rag": {"on_prune": "maybe"}}, {"llm": {"digest_model": "bad model!"}}, {"quiet": {"start": "25:00"}}):
        assert admin_client.put("/api/v1/news/settings", json=bad, headers=h).status_code == 422, bad
    ok = admin_client.put("/api/v1/news/settings", json={"feed_refresh_minutes": 5, "digest_daily": {"enabled": False, "time": "05:00"},
                                                          "rag": {"fulltext": True, "on_prune": "delete"}}, headers=h)
    assert ok.status_code == 200 and ok.json()["settings"]["feed_refresh_minutes"] == 5 and ok.json()["settings"]["rag"]["fulltext"] is True


def test_daily_digest_is_due_after_the_time_only():
    cfg = settings.normalize({"digest_weekly": {"enabled": False}})
    assert settings.due_digests(cfg, at(23, 6, 29)) == []
    assert settings.due_digests(cfg, at(23, 6, 30)) == [("daily", "2026-11-23")]
    assert settings.due_digests(cfg, at(23, 22)) == [("daily", "2026-11-23")]         # 寝ていた後でも作る
    off = settings.normalize({"digest_daily": {"enabled": False}, "digest_weekly": {"enabled": False}})
    assert settings.due_digests(off, at(23, 12)) == []


def test_weekly_digest_follows_weekday_and_time():
    cfg = settings.normalize({"digest_daily": {"enabled": False}})                       # 月曜 07:00
    assert settings.due_digests(cfg, at(23, 6, 59)) == [("weekly", "2026-11-16")]       # 月曜の朝、まだ 7 時前: 先週の予定
    assert settings.due_digests(cfg, at(23, 7, 0)) == [("weekly", "2026-11-23")]
    assert settings.due_digests(cfg, at(25, 9)) == [("weekly", "2026-11-23")]           # 水曜でも今週の月曜の分
    fri = settings.normalize({"digest_daily": {"enabled": False}, "digest_weekly": {"weekday": 4, "time": "18:00"}})
    assert settings.due_digests(fri, at(23, 12)) == [("weekly", "2026-11-20")]
    assert settings.due_digests(fri, at(27, 18, 0)) == [("weekly", "2026-11-27")]


def test_quiet_hours_including_past_midnight():
    cfg = settings.normalize({"quiet": {"enabled": True, "start": "22:00", "end": "06:00"}})
    assert settings.in_quiet(cfg, at(23, 23)) and settings.in_quiet(cfg, at(23, 5, 59)) and not settings.in_quiet(cfg, at(23, 6, 0)) and not settings.in_quiet(cfg, at(23, 12))
    assert not settings.in_quiet(settings.normalize({}), at(23, 3))                        # 既定は切
    day = settings.normalize({"quiet": {"enabled": True, "start": "01:00", "end": "05:00"}})
    assert settings.in_quiet(day, at(23, 1, 0)) and not settings.in_quiet(day, at(23, 5, 0))


def test_run_due_makes_each_missing_digest_once(monkeypatch):
    seed_articles()
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    monkeypatch.setattr(events, "notify_event", lambda *a, **k: None)
    now = datetime(2026, 11, 23, 8, 0)
    made = run(digest.run_due(now))
    assert sorted(r["period"] for r in made) == ["daily", "weekly"]
    assert run(digest.run_due(now)) == [] and len(spy.calls) == 2                          # 2 回目は作らない


def test_news_loop_skips_fetch_in_quiet_hours(monkeypatch):
    calls = []

    async def fake_refresh(force=False):
        calls.append("refresh")
        return {"started": True, "new": 0, "failed": 0}

    async def fake_due(now=None):
        calls.append("due")
        return []

    real_sleep = asyncio.sleep

    async def fake_sleep(seconds):
        if seconds:
            raise asyncio.CancelledError      # 1 周したら止める（最初の待ち FIRST_DELAY は 0）
        await real_sleep(0)

    monkeypatch.setenv("CONTROL_DECK_NEWS_AUTO", "1")
    monkeypatch.setattr(service, "refresh", fake_refresh)
    monkeypatch.setattr(digest, "run_due", fake_due)
    monkeypatch.setattr(service, "FIRST_DELAY_SECONDS", 0)
    cfg = settings.normalize({"quiet": {"enabled": True, "start": "00:00", "end": "23:59"}})
    monkeypatch.setattr(settings, "load", lambda: cfg)
    _patch_module_sleep(monkeypatch, service, fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        run(service.news_loop())
    assert calls == ["due"]                                                                # 取得はせず、まとめの確認だけ



def test_semantic_search_reranks_and_merges_same_titles(monkeypatch):
    """目的: 意味で探すは、並べ替え（reranker）の順で返し、見出しが同じ記事（別の URL）は 1 件にまとめること。

    根拠: 2026-11-23 本番で「Claude Code cost control」のぴったりの記事が混合の検索だけでは 4 位以下に沈み、
    Phoronix の同じ記事が RSS と Google ニュースで 2 件出ていた。reranker が使えなければ混合の検索の順のまま。
    """
    import asyncio

    from app.knowledge import context
    from app.news import rag
    from app.workflows import research_tools as rt

    def hit(n, title):
        return {"doc_ref": f"news:{n}", "url": f"https://e.test/{n}", "title": title, "source": "s", "text": title, "score": 1.0 / n}

    async def qv(_q):
        return None, None

    import types

    fake_store = types.SimpleNamespace(find_collection=lambda _c: object(),
                                       search=lambda *a, **k: [hit(1, "A"), hit(2, "Same title"), hit(3, "same  TITLE!"), hit(4, "B")])
    monkeypatch.setattr(rag, "store", fake_store)   # 本物の store は試験の後片付けが使うので差し替えない
    monkeypatch.setattr(context, "query_vector", qv)
    monkeypatch.setattr(rag, "_meta", lambda ids: {})

    async def scores(q, texts, keep):
        return [0.1 if t.startswith("A") else 0.9 if t.startswith("B") else 0.5 for t in texts]

    monkeypatch.setattr(rt, "rerank_scores", scores)
    got = asyncio.run(rag.search("q", 10))
    assert [h["title"] for h in got] == ["B", "Same title", "A"]

    async def none(q, texts, keep):
        return None

    monkeypatch.setattr(rt, "rerank_scores", none)
    assert [h["title"] for h in asyncio.run(rag.search("q", 10))] == ["A", "Same title", "B"]


# ---- まとめの形・重点・返事の検査・英語の訳（2026-11-23 利用者の要望） ----

def _focus_cfg(focus: str, **extra):
    cfg = settings.load()
    cfg["llm"]["digest_focus"] = focus
    cfg["llm"].update(extra)
    cfg["digest_weekly"]["enabled"] = False
    settings.save(cfg)


def test_focus_goes_into_the_prompt_and_prompt_asks_for_trend_tech_attention_and_three_lines(monkeypatch):
    """目的: 利用者が書いた重点の文がプロンプトに入り、話題ごとの傾向・主な技術・注目点と最後の 3 行を求めること。
    根拠: 2026-11-23 利用者「AI モデルの最新動向…日本語で入力して、それをベースにまとめてもらう」「傾向と、メインの技術、注目すべき内容」。"""
    seed_articles()
    _focus_cfg("AI モデルの最新動向\nAI 技術の最新動向")
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    run(digest.generate("daily", "2026-11-23"))
    text = "\n".join(m["content"] for m in spy.calls[0][1])
    assert "AI モデルの最新動向" in text and "AI 技術の最新動向" in text and digest.FOCUS_NONE in text
    assert "傾向" in text and "主な技術・製品" in text and "注目点" in text and "今日の 3 行" in text
    _focus_cfg("")
    spy2 = Spy()
    monkeypatch.setattr(llm, "complete", spy2)
    run(digest.generate("daily", "2026-11-23"))
    assert "重点" not in "\n".join(m["content"] for m in spy2.calls[0][1])        # 重点が空なら枠も付けない


def test_weekly_prompt_uses_weekly_wording(monkeypatch):
    seed_articles()
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    run(digest.generate("weekly", "2026-11-23"))
    text = spy.calls[0][1][1]["content"]
    assert "週の傾向" in text and "今週の 3 行" in text


def test_cloud_prompt_carries_focus_but_no_other_user_info(monkeypatch):
    """目的: 外部へ送る中身は、公開の記事の項目と重点の文だけ（出来事・利用者名・チャットの題は入らない）。"""
    seed_articles()
    _focus_cfg("特許の動向", digest_model="cloud:openrouter/meta/llama:free")
    configure_openrouter(["meta/llama:free"], egress=True)
    spy = Spy()
    monkeypatch.setattr(llm, "complete", spy)
    run(digest.generate("daily", "2026-11-23"))
    text = "\n".join(m["content"] for m in spy.calls[0][1])
    assert "特許の動向" in text and "秘密の警報" not in text and "digest-user" not in text


def test_focus_matching_articles_are_ranked_first(monkeypatch):
    now = datetime.now(timezone.utc)
    for i in range(8):
        add(f"https://f.test/{i}", title=f"一般の話題 {i}", published=now - timedelta(hours=i + 1))
    add("https://f.test/hit", title="特許の審査基準が変わる", published=now - timedelta(hours=20))
    with news_db.session() as db:
        groups = digest.gather(db, "daily", now, "特許")
    titles = [i["title"] for g in groups for i in g["items"]]
    assert titles[0] == "特許の審査基準が変わる"


def test_broken_answers_fall_back_to_headlines(monkeypatch):
    """目的: 存在しない [n] だらけ・見出し無し・引用無し・傾向無し・空の返事は、見出しの一覧（fallback）に落ちること。"""
    for answer in ("## A\n- 傾向: x [8][9]\n", "- 傾向: x [1]", "## A\n- 傾向: 引用が無い\n", "## A\n- 注目点: x [1]\n", "   "):
        with news_db.session() as db:
            db.execute(delete(NewsItem)); db.execute(delete(NewsDigest)); db.commit()
        seed_articles()
        monkeypatch.setattr(llm, "complete", Spy(answer))
        row = run(digest.generate("daily", "2026-11-23"))
        assert row["fallback"] is True and "壊れていました" in row["error"]
        assert "- Qwen の新モデルが出た" in row["body"]


def test_focus_setting_is_validated_and_limited(admin_client):
    hdr = {"X-Requested-With": "ControlDeck"}
    assert settings.normalize({})["llm"]["digest_focus"] == "" and settings.normalize({})["llm"]["prep_enabled"] is True and settings.normalize({})["llm"]["prep_max_per_run"] == 100
    ok = admin_client.put("/api/v1/news/settings", json={"llm": {"digest_focus": "AI 技術の最新動向\n\x00AI モデルの最新動向"}}, headers=hdr)
    assert ok.status_code == 200 and ok.json()["settings"]["llm"]["digest_focus"] == "AI 技術の最新動向\nAI モデルの最新動向"
    too_long = admin_client.put("/api/v1/news/settings", json={"llm": {"digest_focus": "あ" * 1001}}, headers=hdr)
    assert too_long.status_code == 422 or too_long.status_code == 400


def _rows(count: int, tag: str = "e"):
    ids = [add(f"https://{tag}.test/{i}", title=f"Title number {i} of the day", summary=f"This is an English excerpt number {i} about new GPU drivers and models.",
               published=datetime.now(timezone.utc)) for i in range(count)]
    with news_db.session() as db:
        return ids, [store.item_dict(r) for r in db.scalars(select(NewsItem).where(NewsItem.id.in_(ids)).order_by(NewsItem.id))]


@pytest.fixture
def prep_counter(tmp_path, monkeypatch):
    from app.news import prep

    monkeypatch.setattr(prep, "_counter_path", lambda: tmp_path / "news" / "prep-calls.json")
    cfg = settings.load(); cfg["llm"]["prep_model"] = "auto"; settings.save(cfg)      # 既定は CPU の LLM。ここは今までのモデルの経路の試験
    return prep


def _answer(messages, *, skip=(), bad=()):
    count = len([ln for ln in messages[1]["content"].splitlines() if ln[:1].isdigit() and ". " in ln[:5]])
    body = {str(n): {"ja": f"新しい GPU ドライバーとモデルの記事です {n}", "img": f"a graphics card on a desk number {n}", "topics": ["GPU", "ドライバー"]}
            for n in range(1, count + 1) if n not in skip}
    for n in bad:
        body[str(n)] = {"ja": "english only", "img": ""}
    return json.dumps(body, ensure_ascii=False)


def test_prep_batches_20_per_call_saves_and_presents(monkeypatch, prep_counter):
    """目的: 下ごしらえは 20 件で 1 回の呼び出し。日本語の概要・画像の描写・話題の語を保存し、一覧は訳を出して元の抜粋も返すこと。呼び出し回数を数えること。切のときは呼ばない。
    根拠: 2026-11-24 利用者「ある程度のまとまりを送って構造的に個別に返してもらう…1 回としてできる」「参照元の記事の名前や概要をそのまま記載し、変換が終わったものから順次変えていく」。"""
    ids, rows = _rows(21)
    calls = []

    async def fake(model, messages, **kw):
        calls.append((model, messages))
        return _answer(messages)

    monkeypatch.setattr(llm, "complete", fake)
    out = run(prep_counter.run(rows))
    assert out == {"done": 21, "calls": 2, "error": ""} and len(calls) == 2           # 20 + 1
    assert prep_counter.calls_today() == 2
    with news_db.session() as db:
        row = db.get(NewsItem, ids[0])
        assert row.summary_ja.startswith("新しい GPU") and row.title == "Title number 0 of the day" and row.img_prompt.startswith("a graphics card")
        assert row.prep_tries == prep_counter.PREP_DONE and "GPU" in row.topics
        shown = store.present(row, {})
    assert shown["translated"] is True and shown["summary"] == row.summary_ja and "English excerpt number 0" in shown["summary_original"]
    # 切のときは呼ばない（済みの記事は再送もしない）
    calls.clear()
    cfg = settings.load(); cfg["llm"]["prep_enabled"] = False; settings.save(cfg)
    _, rows3 = _rows(1, "e2")
    assert run(prep_counter.run(rows3))["done"] == 0 and calls == []


def test_prep_parse_rejects_broken_and_misnumbered_replies(prep_counter):
    """目的: JSON が壊れていれば ValueError、番号が範囲外・整数でない項目は捨て、コードの囲み・配列の形も読み、英語だけの ja は使わないこと。"""
    with pytest.raises(ValueError):
        prep_counter.parse("すみません、できません", 2)
    with pytest.raises(ValueError):
        prep_counter.parse("{broken", 2)
    ok = prep_counter.parse('```json\n{"1": {"ja": "日本語の概要", "img": "a red rocket", "topics": ["A","B","C","D"]}, "7": {"ja": "範囲外"}, "x": {"ja": "番号が違う"}}\n```', 2)
    assert list(ok) == [1] and ok[1]["topics"] == ["A", "B", "C"]
    arr = prep_counter.parse('[{"n": 2, "ja": "二番目の概要", "img": "wind turbines"}]', 2)
    assert list(arr) == [2]
    assert prep_counter.parse('{"1": {"ja": "english only", "img": ""}}', 1) == {}


def test_prep_resends_only_missing_once_then_leaves_to_next_fetch(monkeypatch, prep_counter):
    """目的: 欠けた・合わない記事だけを同じ回の中で 1 回だけ送り直し、それでもだめな記事は試行を +1 して次の取得へ回す（3 回で諦める）こと。"""
    ids, rows = _rows(4)
    sent = []

    async def fake(model, messages, **kw):
        sent.append(messages[1]["content"])
        if len(sent) == 1:
            return _answer(messages, skip=(2,), bad=(3,))        # 2 は欠け、3 は英語だけ
        return _answer(messages, skip=(1,))                      # 送り直しの 1 番目（= 欠けていた記事）はまた返さない

    monkeypatch.setattr(llm, "complete", fake)
    out = run(prep_counter.run(rows))
    assert len(sent) == 2 and out["calls"] == 2 and out["done"] == 3
    assert "Title number 1 of the day" in sent[1] and "Title number 2 of the day" in sent[1] and "Title number 0 of the day" not in sent[1]
    with news_db.session() as db:
        got = {r.id: r for r in db.scalars(select(NewsItem))}
    assert got[ids[1]].prep_tries == 1 and got[ids[1]].summary_ja == "" and got[ids[0]].prep_tries == prep_counter.PREP_DONE
    # 次の取得: 新着が無くても、前に失敗した記事を拾って送る
    sent.clear()
    async def ok(model, messages, **kw):
        sent.append(1)
        return _answer(messages)
    monkeypatch.setattr(llm, "complete", ok)
    out = run(prep_counter.run([]))
    assert out["done"] == 1 and len(sent) == 1
    # 試行が上限に達した記事は送らない
    with news_db.session() as db:
        db.get(NewsItem, ids[1]).prep_tries = prep_counter.MAX_TRIES
        db.commit()
    assert run(prep_counter.run([])) == {"done": 0, "calls": 0, "error": ""}


def test_prep_respects_per_run_limit_and_unreadable_reply(monkeypatch, prep_counter):
    """目的: 1 回の取得の上限（既定 100 件 = 5 回）を超えて送らないこと。JSON が読めない返事は、記事を済みにしないこと。"""
    _, rows = _rows(130)
    calls = []

    async def fake(model, messages, **kw):
        calls.append(1)
        return _answer(messages)

    monkeypatch.setattr(llm, "complete", fake)
    out = run(prep_counter.run(rows))
    assert out["done"] == 100 and len(calls) == 5
    _, rows2 = _rows(2, "bad")

    async def junk(model, messages, **kw):
        return "not json"

    monkeypatch.setattr(llm, "complete", junk)
    out = run(prep_counter.run(rows2))
    assert out["done"] == 0 and out["calls"] == 2           # 送り直しは 1 回だけ
    with news_db.session() as db:
        assert all(r.prep_tries == 1 for r in db.scalars(select(NewsItem).where(NewsItem.id.in_([r["id"] for r in rows2]))))


def test_prep_without_egress_permission_does_nothing(prep_counter):
    _, rows = _rows(2)
    cfg = settings.load(); cfg["llm"]["prep_model"] = "cloud:openrouter/meta/llama:free"; settings.save(cfg)
    configure_openrouter(["meta/llama:free"], egress=False)
    out = run(prep_counter.run(rows))
    assert out["done"] == 0 and "許可されていません" in out["error"]


def test_prep_calls_shown_in_settings_and_day_rollover(admin_client, prep_counter, monkeypatch):
    """目的: 設定の画面に「今日の下ごしらえの呼び出し n 回」を出す値があり、日付が変われば 0 に戻ること（無料のモデルの 1 日の上限 50 回に気づけるように）。"""
    assert admin_client.get("/api/v1/news/settings").json()["prep_calls_today"] == 0
    prep_counter._count_call(); prep_counter._count_call()
    assert admin_client.get("/api/v1/news/settings").json()["prep_calls_today"] == 2
    monkeypatch.setattr(prep_counter, "_today", lambda: "2099-01-01")
    assert prep_counter.calls_today() == 0


def test_digest_rejects_english_and_retries_once():
    """目的: まとめが日本語で書かれていなければ、1 回だけ理由を伝えて書き直させ、それでも英語なら見出しの一覧に落とすこと。

    根拠: 2026-11-23 本番で無料のモデル（Nemotron 3.5 Lightning）が、日本語でと指示しても英語でまとめを返した。
    """
    import pytest

    from app.news import digest

    en = "## Local LLM\n- 傾向: x [1]\n- A new model was released with better efficiency and lower memory use [1]"
    en = en.replace("傾向: x [1]", "傾向: Models are getting smaller and faster on laptops today [1]")
    with pytest.raises(digest.BadDigest, match="日本語"):
        digest.validate_body(en, 3)
    ja = "## ローカル LLM\n- 傾向: ノート PC で動く小さなモデルが増えている [1]\n- 主な技術・製品: Inkling 2 Mini と Qwen 3.8 [2]"
    assert digest.validate_body(ja, 3).startswith("## ローカル LLM")
    assert digest.japanese_ratio(ja) > 0.4 > digest.japanese_ratio(en)


def test_news_llm_retries_when_busy_and_not_when_over_budget(monkeypatch):
    """目的: 混み合い（429・temporarily rate-limited）で断られたら待ってやり直し、上限額や許可の失敗はやり直さないこと。

    根拠: 2026-11-23 利用者「混み合いの制限などで一時的に断られた場合は、少し時間を置いてから再度実行する」。
    同日、無料のモデル（LFM 3 1.7B）が「temporarily rate-limited upstream」の 429 を返した。
    """
    import asyncio

    import pytest

    from app.news import llm

    calls, slept = [], []

    async def fake_sleep(seconds):
        slept.append(seconds)

    async def flaky(model, messages, **kw):
        calls.append(model)
        if len(calls) < 3:
            raise llm.LlmUnavailable("RuntimeProviderError: liquid/lfm-3-1.7b:free is temporarily rate-limited upstream (429)")
        return "まとめ"

    monkeypatch.setattr(llm, "_complete_once", flaky)
    _patch_module_sleep(monkeypatch, llm, fake_sleep)
    assert asyncio.run(llm.complete("m", [])) == "まとめ"
    assert len(calls) == 3 and slept == list(llm.RETRY_DELAYS[:2])

    async def over_budget(model, messages, **kw):
        raise llm.LlmUnavailable("RuntimeProviderError: 今月の上限額に達しました（429）")

    calls.clear(); slept.clear()
    monkeypatch.setattr(llm, "_complete_once", over_budget)
    with pytest.raises(llm.LlmUnavailable):
        asyncio.run(llm.complete("m", []))
    assert slept == []
    assert llm.is_busy("HTTP 429 Too Many Requests") and not llm.is_busy("モデルが見つかりません")


def test_digest_shows_headlines_while_the_llm_is_working(monkeypatch):
    """目的: まとめを作っている間も、先に見出しの一覧（作成中の印つき）が見られ、LLM ができたら置き換わること。

    根拠: 2026-11-23 利用者「参照元の記事の名前や概要をそのまま記載し、LLM で変換が終わったものから順次変えていくような形にすれば、
    見れないみたいな不具合は発生しない」。作成中のまま止まった行は、次の予定で作り直す（missing が数えない）。
    """
    from app.news import db as news_db

    seed_articles()
    seen = {}

    async def slow(model, messages, **kw):
        with news_db.session() as db:
            row = db.scalar(select(NewsDigest).where(NewsDigest.period == "daily", NewsDigest.day == "2026-11-23"))
            seen["pending"] = (row.error, row.fallback, row.body)
        return GOOD_DIGEST

    monkeypatch.setattr(llm, "complete", slow)
    row = run(digest.generate("daily", "2026-11-23"))
    assert seen["pending"][0] == digest.PENDING and seen["pending"][1] is True and "Qwen の新モデルが出た" in seen["pending"][2]
    assert row["fallback"] is False and row["error"] == ""


def test_prep_topics_are_not_split_into_letters(monkeypatch, prep_counter):
    """目的: LLM の返した話題の語が 1 文字ずつに分かれて保存されないこと。
    根拠: 2026-11-25、extract_topics(*語) と語を引数に展開していて、3 つ目の語（例 "tasks"）が "t" "a" "s" "k" に分かれていた
    （同じ不具合の Noesis でホットトピックの上位 10 が「n・s・e・t・r…」になった）。"""
    ids, rows = _rows(1, "split")

    async def fake(model, messages, **kw):
        body = json.loads(_answer(messages))
        for v in body.values():
            v["topics"] = ["Google", "Gemini", "tasks"]
        return json.dumps(body, ensure_ascii=False)

    monkeypatch.setattr(llm, "complete", fake)
    run(prep_counter.run(rows))
    with news_db.session() as db:
        topics = json.loads(db.get(NewsItem, ids[0]).topics)
    assert "tasks" in topics and not [t for t in topics if len(t) == 1]


def test_split_topics_already_saved_are_repaired_on_open():
    """目的: すでに崩れて保存された 1 文字の語を、DB を開くときに外す（何度流しても同じ）。根拠: 上と同じ不具合の残り。"""
    with news_db.session() as db:
        row = NewsItem(kind="news", source="a", source_key="a", title="t", url="https://x.test/split-old", summary="",
                       published_at=datetime.now(timezone.utc), topics=json.dumps(["Gemini", "tasks", "t", "a", "s"]))
        db.add(row)
        db.commit()
        item_id = row.id
    with news_db.engine().begin() as conn:
        assert news_db._repair_split_topics(conn) == 1
        assert news_db._repair_split_topics(conn) == 0
    with news_db.session() as db:
        assert json.loads(db.get(NewsItem, item_id).topics) == ["Gemini", "tasks"]


def test_single_character_topics_are_not_counted_as_breakage():
    """目的: 正しい 1 文字の話題の語（X・V・π・金・雪）を「崩れ」として外さず、再起動のたびに直したと数えないこと。
    根拠: 2026-11-29 本番で「1 文字の崩れを N 件直しました」が再起動ごとに出ていた。実データの該当 9 件はどれも LLM・ハブが付けた
    正しい語（["Shrek 5", "animation", "X"]・["雪", "雨"]・["π", ...]）で、割れた語ではなかった。割れた連なり（2 つ以上続く）だけ外す。"""
    assert news_db.strip_split_runs(["Shrek 5", "animation", "X"]) == ["Shrek 5", "animation", "X"]
    assert news_db.strip_split_runs(["日本海側", "雪", "雨"]) == ["日本海側", "雪", "雨"]
    assert news_db.strip_split_runs(["Gemini", "t", "a", "s", "k", "X"]) == ["Gemini"]
    assert news_db.strip_split_runs(["Gemini", "天", "気", "予"]) == ["Gemini"]
    assert news_db.strip_split_runs(["Gemini", "tasks", "t", "a"]) == ["Gemini", "tasks"]
    with news_db.session() as db:
        row = NewsItem(kind="news", source="a", source_key="a", title="t", url="https://x.test/single-ok", summary="",
                       published_at=datetime.now(timezone.utc), topics=json.dumps(["Shrek 5", "X"]))
        db.add(row)
        db.commit()
    with news_db.engine().begin() as conn:
        assert news_db._repair_split_topics(conn) == 0
