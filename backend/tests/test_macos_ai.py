"""Mac の AI Assistant・ナレッジ・音声・スキルが、Linux の道具が無くても動くこと（Linux の動きは変えないこと）。

目的:
(1) SearXNG を入れていない Mac で、Web の検索が 0 件にならないこと。Linux と、入れてある Mac では、検索の語を別の会社へ送らず失敗を出すこと
(2) この Mac の Splash だけがあるとき、外へ出さない決まりの処理（特許・ナレッジ・スキルの検査）が使えること
(3) ナレッジの保存先の守り（通信先のディスクに DB を置かない・動いている間に DB を移さない）が Mac でも効くこと
(4) ffmpeg が無くても、音声を認識の形へ変えられること
(5) 翻訳キューで Splash を選べること
(6) 機械の種類・モデルが載るかの判断が Mac の作りに合うこと
根拠: 2026-12-23 の Mac の機能検証（利用者「結構な機能が動かない」）。どれも画面では使えるように見えて、失敗か空の結果になっていた。
対象: feature:chat, feature:knowledge, feature:models, file:backend/app/workflows/research_tools.py, file:backend/app/models_mgmt/ai_gateway.py,
  file:backend/app/workflows/searxng.py, file:backend/app/knowledge/doc_translate.py, file:backend/app/addon_runtime/ai.py, file:backend/app/knowledge/storage.py, file:backend/app/knowledge/storage_cli.py,
  file:backend/app/companion/talk.py, file:backend/app/workflows/asr.py, file:backend/app/models_mgmt/model_fit.py, file:backend/app/skills/scan/llm.py
評価: OS の口（platforms）と通信を差し替えて、Mac の道と Linux の道の両方を見る。音の変換だけは Mac で本物を動かす。
"""
from __future__ import annotations

import asyncio
import io
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.platforms.base import HostPlatform, Memory
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform
from tests.conftest import only_in

DUCK = '<div class="result"><a class="result__a" href="https://example.com/a">題</a><a class="result__snippet">要約</a></div>'


@pytest.fixture()
def web(monkeypatch):
    """SearXNG へはつながらず、DuckDuckGo は 1 件返す通信の Mac。registered で導入の有無を切り替える。"""
    from app import platforms
    from app.web_collector import egress
    from app.workflows import research_tools, searxng

    state = SimpleNamespace(registered=False, asked=[], status=200, html=DUCK, failure=httpx.ConnectError("refused"))

    def local(request):
        if isinstance(state.failure, Exception):
            raise state.failure
        return httpx.Response(state.failure)

    async def get(url, *, params=None, accept="", headers=None):
        state.asked.append((url, dict(params or {})))
        return httpx.Response(state.status, text=state.html, request=httpx.Request("GET", url))

    def registered():
        if isinstance(state.registered, Exception):
            raise state.registered
        return state.registered

    async def ensure_running(base, window):
        return None

    monkeypatch.setattr(platforms, "host", MacPlatform())
    monkeypatch.setattr(research_tools, "_get", get)
    monkeypatch.setattr(egress, "guarded_transport", lambda policy: httpx.MockTransport(local))
    monkeypatch.setattr(searxng, "registered", registered)
    monkeypatch.setattr(searxng, "ensure_running", ensure_running)
    return state


def test_web_search_works_without_searxng(web):
    """目的: 既定の検索（SearXNG）のままでも結果が出ること。根拠: Mac では 0 件のまま回答していた。対象: engine_search。評価: 1 件返り、2 ページ目は同じ結果を繰り返さない。"""
    from app.workflows import research_tools

    found = asyncio.run(research_tools.engine_search("searxng", "q", 5))
    assert [(r["url"], r["source"]) for r in found] == [("https://example.com/a", "DuckDuckGo")]
    assert asyncio.run(research_tools.engine_search("searxng", "q", 5, pageno=2)) == []


BROKEN = {"no-answer": httpx.ReadTimeout("slow"), "connect-timeout": httpx.ConnectTimeout("slow"),
          "dropped": httpx.RemoteProtocolError("closed"), "http-500": 500}


@pytest.mark.parametrize("case", ["linux", "registered", "db-error", "own-url", "engines", "images", *BROKEN])
def test_a_real_searxng_failure_is_still_reported(web, monkeypatch, case):
    """目的: Linux・入れてある SearXNG の故障・登録を確かめられないとき・接続先やエンジンの指定・画像の検索で、検索の語を黙って別の会社へ送らないこと。
    根拠: 本番の Linux は自分の SearXNG だけを使う。未登録や停止のとき、今までは失敗だった検索の語が DuckDuckGo へ出ていた。
      登録していなくても、動いている SearXNG の時間切れ・途中の切断・HTTP の失敗は、替える理由にならない。
    対象: engine_search・platforms の search_without_searxng。評価: どれも失敗になり、DuckDuckGo へ聞かない。"""
    from sqlalchemy.exc import OperationalError

    from app import platforms
    from app.workflows import research_tools

    if case == "linux":
        monkeypatch.setattr(platforms, "host", LinuxPlatform())
    web.failure = BROKEN.get(case, web.failure)
    web.registered = {"registered": True, "db-error": OperationalError("select", {}, Exception("locked"))}.get(case, False)
    kwargs = {"own-url": {"searxng_url": "http://127.0.0.1:9"}, "engines": {"engines": "github"}, "images": {"categories": "images"}}.get(case, {})
    with pytest.raises(research_tools.SearchEngineError):
        asyncio.run(research_tools.engine_search("searxng", "q", 5, **kwargs))
    assert not any("duckduckgo" in url for url, _ in web.asked)


def test_searxng_counts_as_installed_only_when_its_program_is_here(client, monkeypatch, tmp_path):
    """目的: port の欄が空の SearXNG も「入れてある」とみなし、登録だけで実体が無いものは「入っていない」とみなすこと。
    根拠: port の有無で見ていて、登録があるのに DuckDuckGo へ替わっていた。逆に、Linux から移したデータでは /home の下を指す登録だけが
      残り、Mac の検索が 1 件ごとに起動を 25 秒待って、代わりの検索へも替わらなかった（2026-12-25 実測。広く浅くの調査が 2 分たっても進まない）。
    対象: searxng.registered・_start_registered_app。評価: 登録の前は False、実体のある port の無い登録は True。
      実体が消えると False になり、起動は OS に頼まず、無い場所を言って断る。"""
    from app.applications import systemd
    from app.database import SessionLocal
    from app.models import ManagedApplication
    from app.workflows import searxng

    program = tmp_path / "run.sh"
    program.write_text("#!/bin/bash\n")
    assert searxng.registered() is False
    with SessionLocal() as db:
        item = ManagedApplication(name="SearXNG", application_type="shell_script", script_path=str(program))
        db.add(item)
        db.commit()
        try:
            assert searxng.registered() is True
            program.unlink()
            monkeypatch.setattr(systemd, "start", lambda name: pytest.fail("無いものを起動しようとした"))
            assert searxng.registered() is False
            assert str(program) in searxng._start_registered_app()
        finally:
            db.delete(item)
            db.commit()


def test_a_robot_check_is_a_failure_and_not_zero_results(web, monkeypatch):
    """目的: DuckDuckGo に断られたことを「結果 0 件」と取り違えないこと（代わりに使ったときも、名指しで選んだときも）。
    根拠: ロボット確認は 202 で返り、0 件として回答していた。2026-12-25 に名指しの扱いも変えた。前は「Linux でも使うので今までどおり 0 件」としていたが、
      断られた検索を 0 件と見せると、調査の報告に「資料が無い」と書かれる（docs/design-research-renewal.md §2.3・§4）。
    対象: _duck_search。評価: 202 でも結果があれば両方とも返す。無ければ両方とも失敗。200 で無いときは 0 件。"""
    from app.workflows import research_tools

    monkeypatch.setattr(research_tools, "DUCK_PACE", research_tools.Pace(9, 0, 0))
    web.status = 202
    for engine in ("searxng", "duckduckgo"):
        assert len(asyncio.run(research_tools.engine_search(engine, "q", 5))) == 1
    web.html = "<form>anomaly</form>"
    for engine in ("searxng", "duckduckgo"):
        with pytest.raises(research_tools.SearchEngineError, match="断られました"):
            asyncio.run(research_tools.engine_search(engine, "q", 5))
    web.status = 200
    assert asyncio.run(research_tools.engine_search("duckduckgo", "q", 5)) == []


def test_a_refusal_stops_further_requests_for_a_while(web, monkeypatch):
    """目的: 断られた相手へ、続けて頼み続けないこと。根拠: 2026-12-25 の実測で、断られた後の検索 6 本も全部断られた。相手にも迷惑になる。
    対象: _duck_search・Pace。評価: 断られた後の検索は、送らずに失敗になる（0 件と見せない）。休む時間が過ぎれば、また送る。"""
    from app.workflows import research_tools

    sent = []
    real = research_tools._get

    async def counted(*a, **k):
        sent.append(k["params"]["q"])
        return await real(*a, **k)

    pace = research_tools.Pace(9, 0, 60)
    monkeypatch.setattr(research_tools, "DUCK_PACE", pace)
    monkeypatch.setattr(research_tools, "_get", counted)
    web.status, good, web.html = 202, web.html, "<form>anomaly</form>"
    for q in "ab":
        with pytest.raises(research_tools.SearchEngineError, match="断られました"):
            asyncio.run(research_tools.engine_search("duckduckgo", q, 5))
    assert sent == ["a"]
    web.status, web.html, pace.closed = 200, good, 0
    assert asyncio.run(research_tools.engine_search("duckduckgo", "c", 5)) and sent == ["a", "c"]


def test_one_refusal_rests_briefly_and_a_second_one_rests_longer(monkeypatch):
    """目的: 1 本の拒否で、次の周の検索まで止めないこと。根拠: 2026-12-25 の実測で、1 本断られた約 15 秒後の 4 本が、送る前に自分の 60 秒の休みで全部失敗し、2 つの章が空になった。
    対象: Pace。評価: はじめは短く休む。同時に送った物の拒否は 1 回と数える。続けて断られたら長く休む。残りが短ければ、失敗にせず待つ。間が空けば、また短い休みから。"""
    from app.workflows import research_tools

    clock = [1000.0]
    slept = []

    async def sleep(seconds):
        slept.append(round(seconds, 1))
        clock[0] += seconds

    monkeypatch.setattr(research_tools, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    # asyncio.sleep そのものを替えると、ほかの試験が残した周期の sleep(2) まで混ざり、CI で落ちた（2026-12-26）。Pace が見る asyncio だけを替える
    monkeypatch.setattr(research_tools, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError))
    pace = research_tools.Pace(9, 0, 60, 15)
    pace.refused(), pace.refused()
    assert pace.resting and pace.closed == 1015
    clock[0] = 1011
    asyncio.run(pace.turn())
    assert slept == [4.0] and not pace.resting
    pace.refused()
    assert pace.closed == clock[0] + 60
    asyncio.run(pace.turn())
    assert slept[-1] == 0 and pace.resting      # 長い休みは待たずに、失敗にする
    clock[0] += 500
    pace.refused()
    assert pace.closed == clock[0] + 15


def test_a_burst_is_sent_at_once_and_the_rest_is_spaced(monkeypatch):
    """目的: 続けて送ってよい本数までは待たせず、その先だけ間隔を空けること。やめた検索が番を使い切らないこと。
    根拠: 3 秒足らずに 11 本で断られた（7〜8 本なら断られていない）。対象: Pace。評価: 3 本まで同時・4 本目と 5 本目は 0.1 秒ずつ後。取り消した分は次の待ちに残らない。"""
    from app.workflows import research_tools

    async def main():
        pace, begun, times = research_tools.Pace(3, 0.1, 60), time.monotonic(), []

        async def one():
            await pace.turn()
            times.append(time.monotonic() - begun)

        await asyncio.gather(*(one() for _ in range(5)))
        tasks = [asyncio.ensure_future(one()) for _ in range(4)]
        await asyncio.sleep(0)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return times, pace.due - time.monotonic()

    times, left = asyncio.run(main())
    assert max(times[:3]) < 0.08 and 0.09 < times[3] < 0.19 and 0.19 < times[4] < 0.35
    assert left < 0.35


def test_advertisements_are_not_results_and_do_not_use_up_the_limit(web):
    """目的: 広告を資料として読まないこと。根拠: 2026-12-25 の実測で、蓄電池の補助金の検索 12 件中 2 件が広告（duckduckgo.com/y.js）で、上位の枠も使っていた。
    対象: _duck_search。評価: 広告 2 件（直の URL・リダイレクトの形）が結果に入らず、2 件を頼めば広告でない 2 件が返る。"""
    from app.workflows import research_tools

    row = '<div class="result"><a class="result__a" href="{}">題</a></div>'
    web.html = "".join(map(row.format, ("https://duckduckgo.com/y.js?ad_domain=shop.example", "//duckduckgo.com/l/?uddg=https%3A%2F%2Fduckduckgo.com%2Fy.js%3Fad_domain%3Dx",
                                        "//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2Fy.js", "https://b.example/2")))
    assert [r["url"] for r in asyncio.run(research_tools.engine_search("duckduckgo", "q", 2))] == ["https://a.example/y.js", "https://b.example/2"]


def test_the_switch_is_visible_beside_the_source(web):
    """目的: 別のエンジンで探したことが、利用者に見えること。根拠: 検索の語の送り先が変わる。出典の一覧は source を括弧で出す。
    対象: run_search_tool・research_intent の出典。評価: 替えたときだけ DuckDuckGo、ほかの出典は今までどおり web。"""
    from app.workflows import research_intent, research_tools

    registered = []

    async def register(raw):
        registered.extend(raw)
        return [{**item, "reference_id": "R1"} for item in raw]

    asyncio.run(research_tools.run_search_tool({"name": "web_search", "arguments": '{"query": "調べ物"}'}, max_chars=2000, register=register,
                                               searx=research_tools.searx_for({}, "", "")))
    assert [item["source"] for item in registered] == ["DuckDuckGo"]
    results = [{"title": "a", "url": "https://example.com/a", "snippet": "調べ物", "source": "DuckDuckGo"},
               {"title": "b", "url": "https://example.com/b", "snippet": "調べ物", "source": "Reddit"}]

    async def searx(query, limit, time_range, pageno):
        return results

    async def read(url, *args, **kwargs):
        return {"title": url, "url": url, "text": "調べ物の本文", "date": ""}

    async def ranker(query, texts, keep):
        return [1.0] * len(texts)

    intent = research_intent.Intent(goal="調べ物", aspects=[research_intent.Aspect("調べ物", ["調べ物"])], simple=True)
    found = asyncio.run(research_intent.investigate(intent, searx=searx, base_url="", model="", rounds=1, read=read, ranker=ranker, llm=None))
    assert {s["url"][-1]: s["source"] for s in found.sources()} == {"a": "DuckDuckGo", "b": "web"}


def test_translation_queue_can_use_the_splash_of_this_mac(monkeypatch):
    """目的: 翻訳キューの一覧から Splash を選ぶと訳せること。根拠: 一覧には出るのに、この PC の登録だけを探して必ず「手元にありません」になっていた。
    対象: doc_translate.target_for。評価: 宛先は自分のゲートウェイで、手元の確認を通る。手元でない名前と、確認を通らない物は断る。"""
    from app.knowledge import doc_translate
    from app.models_mgmt import ai_gateway, gateway, local_llm, nodes

    monkeypatch.setattr(ai_gateway, "_upstream", lambda: "")
    monkeypatch.setattr(local_llm, "find", lambda model: None)
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(nodes, "hand_serves", lambda model: model == "mine")
    target = asyncio.run(doc_translate.target_for("mine"))
    assert (target.base_url, target.model, target.gateway_managed) == (gateway.base_url(), "mine", True)
    with pytest.raises(doc_translate.DocTranslateError):
        asyncio.run(doc_translate.target_for("outside"))

    def refuse(target):
        raise ai_gateway.AITargetUnavailable("x")

    monkeypatch.setattr(ai_gateway, "require_local_target", refuse)
    with pytest.raises(doc_translate.DocTranslateError):
        asyncio.run(doc_translate.target_for("mine"))


def test_local_only_work_can_use_the_splash_of_this_mac(monkeypatch):
    """目的: 外へ出さない処理が Splash で動き、他の宛先・外のノードは断ること。根拠: 特許の AI・ナレッジの要約が Mac で全部 503 だった。
    対象: require_local_target。評価: 自分のゲートウェイ＋手元のノードのモデルだけ通る。"""
    from app.models_mgmt import ai_gateway, gateway, local_llm, nodes

    monkeypatch.setattr(ai_gateway, "_upstream", lambda: "")
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(nodes, "hand_serves", lambda model: model == "mine")
    own = gateway.base_url()
    ai_gateway.require_local_target(ai_gateway.AITarget(base_url=own, model="mine", gateway_managed=False))
    for base, model in ((own, "outside"), ("http://127.0.0.1:1/v1", "mine"), ("https://example.com/v1", "mine")):
        with pytest.raises(ai_gateway.AITargetUnavailable):
            ai_gateway.require_local_target(ai_gateway.AITarget(base_url=base, model=model, gateway_managed=False))


def test_skill_reader_uses_a_loaded_splash(monkeypatch):
    """目的: スキルの検査（LLM の読み取り）が、載っている Splash を使うこと。根拠: Mac では「載るのを待っています」のまま終わらなかった。
    対象: pick_loaded_model。評価: 載っていれば名前、止まっていれば NoModelLoaded。"""
    from app.models_mgmt import local_llm, splash
    from app.skills.scan import llm

    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])
    monkeypatch.setattr(splash, "model", lambda: {"alias": "mine", "loaded": True})
    assert llm.pick_loaded_model() == "mine"
    for item in ({"alias": "mine", "loaded": False}, None):
        monkeypatch.setattr(splash, "model", lambda item=item: item)
        with pytest.raises(llm.NoModelLoaded):
            llm.pick_loaded_model()


def test_network_disks_are_recognised_on_a_mac(monkeypatch, tmp_path):
    """目的: SQLite を通信先のディスク（SMB など）に置かせない守りが Mac でも効くこと。根拠: /proc が無く、種別がいつも空だった。
    場所の名前の比較では、大文字小文字だけ違う書き方（/volumes/nas）が通信先と分からなかった。
    対象: storage.filesystem・mount_of。評価: OS の答え（書き方によらない）をそのまま使い、まだ無い場所は親で聞く。FUSE も通信先とみなす。"""
    from app.knowledge import storage

    (tmp_path / "NAS").mkdir()
    asked = []

    def mount_of(path, kind="smbfs"):
        asked.append(path)
        return "/Volumes/nas", kind, "//nas/share"

    monkeypatch.setattr(storage, "host", SimpleNamespace(mount_of=mount_of))
    assert storage.filesystem(tmp_path / "NAS" / "new" / "deck") == {"mount": "/Volumes/nas", "fstype": "smbfs", "network": True, "source": "//nas/share"}
    assert asked == [tmp_path / "NAS"]
    for kind, network in (("macfuse", True), ("osxfuse", True), ("apfs", False)):
        monkeypatch.setattr(storage, "host", SimpleNamespace(mount_of=lambda path, kind=kind: mount_of(path, kind)))
        assert storage.filesystem(tmp_path)["network"] is network
    assert LinuxPlatform().mount_of(tmp_path) is None and HostPlatform().mount_of(tmp_path) is None       # Linux は今までどおり mountinfo を読む


@pytest.mark.skipif(sys.platform != "darwin", reason="statfs の形は OS で違う")
def test_the_real_mount_does_not_depend_on_the_spelling(tmp_path):
    """目的: 場所の書き方が違っても、同じディスクと答えること。根拠: Mac のディスクは大文字小文字を区別しない。
    対象: MacPlatform.mount_of。評価: 本物の一時フォルダで、大文字にした書き方・リンク越しでも同じ答え。無い場所は None。"""
    (tmp_path / "disk").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "disk")
    found = MacPlatform().mount_of(tmp_path / "disk")
    assert found and found[0].startswith("/") and found[1] and Path(found[0]).stat().st_dev == tmp_path.stat().st_dev
    assert MacPlatform().mount_of(tmp_path / "link") == found and MacPlatform().mount_of(tmp_path / "none") is None
    if (tmp_path / "DISK").exists():
        assert MacPlatform().mount_of(tmp_path / "DISK") == found


def test_moving_the_database_is_refused_while_the_app_runs(monkeypatch):
    """目的: 動いている間に DB を移さない守りが Mac でも効くこと。根拠: systemctl が無く、いつも「止まっている」と見ていた。
    対象: storage_cli._service_active。評価: Mac は常駐の状態と、本体の番号で待ち受けているか（名前を変えた導入）。Linux は systemctl の答え。"""
    from app.config import get_config
    from app.knowledge import storage_cli
    from app.platforms import linux

    port = get_config().server.port
    for running, unknown, ports in ((True, False, []), (False, False, []), (False, True, []), (False, False, [("127.0.0.1", port)]),
                                    (False, False, [("*", port + 1)])):
        monkeypatch.setattr(storage_cli, "host", SimpleNamespace(
            has_login_services=True, listening=lambda p=ports: p,
            login_service=lambda name, r=running, u=unknown: {"running": r and name == "web", "unknown": u}))
        assert storage_cli._service_active() is (running or unknown or ("127.0.0.1", port) in ports)            # noqa: SLF001
    monkeypatch.setattr(storage_cli, "host", LinuxPlatform())
    asked = []
    monkeypatch.setattr(linux.subprocess, "run", lambda argv, **k: asked.append(argv) or SimpleNamespace(stdout="active\n"))
    assert storage_cli._service_active() is True                   # noqa: SLF001
    assert asked == [["systemctl", "--user", "is-active", "control-deck-web.service"]]


def test_an_unreadable_service_is_not_called_stopped(monkeypatch, tmp_path):
    """目的: launchctl が答えないとき、「止まっている」と言い切らないこと。根拠: 動いている本体の DB を移すと壊れる。
    対象: MacPlatform.login_service。評価: 登録が無い（113）は止まっている、それ以外の失敗は分からない。"""
    from app.platforms import macos

    plist = tmp_path / "com.controldeck.web.plist"
    plist.write_text("x")
    monkeypatch.setattr(macos, "_agent", lambda name: ("gui/1", "com.controldeck.web", plist))
    for code, unknown in ((113, False), (-1, True), (1, True)):
        monkeypatch.setattr(macos, "_run", lambda *argv, code=code, **k: (code, ""))
        state = MacPlatform().login_service("web")
        assert (state["installed"], state["running"], state["unknown"]) == (True, False, unknown)


def test_stopping_an_unreadable_service_is_not_a_success(monkeypatch, tmp_path):
    """目的: 動いているかを読めないとき、「止めました」と答えないこと。根拠: 読めないときの running は False なので、止める操作がすぐ成功になっていた。
    対象: MacPlatform.login_service_run。評価: 最初から読めないときも、止めた後に読めなくなったときも失敗。読めて止まっていれば成功。"""
    from app.platforms import macos

    plist = tmp_path / "com.controldeck.llm.plist"
    plist.write_text("x")
    monkeypatch.setattr(macos, "_agent", lambda name: ("gui/1", "com.controldeck.llm", plist))
    monkeypatch.setattr(macos, "_isolated", lambda: False)
    only_in(monkeypatch, macos, "time", sleep=lambda seconds: None)

    def answers(first, later):
        states = iter([first])
        monkeypatch.setattr(macos, "_run", lambda *argv, **k: next(states, later) if argv[1] == "print" else (0, ""))
        return MacPlatform().login_service_run("llm", False)[0]

    running = (0, "\tpid = 42\n")
    assert answers((-1, "timeout"), (-1, "timeout")) is False
    assert answers(running, (-1, "timeout")) is False
    assert answers(running, (113, "")) is True


def test_model_fit_counts_shared_memory_once(monkeypatch):
    """目的: GPU と RAM が同じメモリの Mac で、同じ量を 2 回数えて「載る」と言わないこと。根拠: Mac の目録は全部「不明」だった。
    対象: judge_by_size・judge_by_total・gpu_memory_limit。評価: 32GB の Mac で 17GB は載る・40GB は載らない。Linux の判断は変わらない。"""
    from app.models_mgmt import model_fit

    gib = 1024 ** 3
    mac = MacPlatform()
    monkeypatch.setattr(MacPlatform, "memory", lambda self: Memory(32 * gib, 16 * gib))
    monkeypatch.setattr(MacPlatform, "apple_silicon", True)
    limit = mac.gpu_memory_limit() / gib
    assert 21 < limit < 22 and LinuxPlatform().gpu_memory_limit() is None
    monkeypatch.setattr(model_fit, "host", mac)
    assert model_fit.judge_by_size(17, 32, limit)["fit"] == "fits" and model_fit.judge_by_size(35, 32, limit)["fit"] == "no"
    assert model_fit.judge_by_total(30, 32, limit)["fit"] == "fits" and model_fit.judge_by_total(40, 32, limit)["fit"] == "no"
    monkeypatch.setattr(model_fit, "host", LinuxPlatform())
    assert model_fit.judge_by_size(35, 32, limit)["fit"] == "slow"          # GPU と RAM が別の機械
    assert model_fit.judge_by_total(40, 32, limit)["fit"] == "fits"


def test_this_machine_is_listed_with_its_own_kind():
    """目的: 機械の一覧で、この Mac が Linux と出ないこと。根拠: 種類が固定の文字だった。対象: node_kind。評価: Mac は mac、Linux は linux。"""
    from app.models_mgmt import nodes

    assert MacPlatform.node_kind == "mac" and LinuxPlatform.node_kind == "linux"
    assert {MacPlatform.node_kind, LinuxPlatform.node_kind} <= set(nodes.KINDS)


def test_linux_has_no_substitute_for_ffmpeg(monkeypatch):
    """目的: Linux では ffmpeg だけを使い、画面にも WAV で送らせないこと。根拠: 本番の命令は変えない。対象: wav_argv・asr.status。評価: Linux は None と False。"""
    from app.workflows import asr

    assert LinuxPlatform().wav_argv(Path("a"), Path("b"), 16000) is None
    monkeypatch.setattr(asr, "host", LinuxPlatform())
    monkeypatch.setattr(asr.shutil, "which", lambda name: None)
    assert asr.status()["wav_only"] is False
    monkeypatch.setattr(asr, "host", MacPlatform())
    assert asr.status()["wav_only"] is True


@pytest.mark.skipif(sys.platform != "darwin", reason="afconvert は Mac にしか無い")
def test_sound_is_converted_without_ffmpeg(monkeypatch):
    """目的: 読み上げの音を、時計が鳴らせる形へ変えられること。根拠: Mac では「ffmpeg がありません」で止まっていた。対象: talk._pcm_without_ffmpeg。
    評価: 1 秒の 48 kHz が、1 秒ぶんの 16 bit・1 ch になる。壊れた音は 502。"""
    from fastapi import HTTPException

    from app.companion import talk

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(2)
        sound.setsampwidth(2)
        sound.setframerate(48000)
        sound.writeframes(b"\x00\x10" * 2 * 48000)
    assert abs(len(talk._pcm_without_ffmpeg(buffer.getvalue())) - talk.SPEECH_RATE * 2) < 200       # noqa: SLF001
    with pytest.raises(HTTPException):
        talk._pcm_without_ffmpeg(b"broken")                                                         # noqa: SLF001
