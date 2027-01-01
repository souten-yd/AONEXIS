"""目的: Add-on の健康確認が、失敗の閾値・復帰・リダイレクト・過大な応答・未承認の origin を扱い間違えないこと。
評価: 失敗が閾値を超えると利用不可になり、復帰する。degraded は健全 2 回で解ける。無効な Add-on は確認しない。リダイレクト・過大な応答・未承認の origin は失敗にする。異常が続いたときだけ 1 度知らせ、ホームに出し、治れば消える。準備待ちは知らせない。お休み中の異常は、明けてもまだ続いているときに 1 度だけ届ける。役目が止まった異常は、お休み中でも起こすかを AI に聞き、答えられない・長引くときは起こす。
対象: feature:addons, file:backend/app/addons
"""
from __future__ import annotations

import asyncio
import httpx
import pytest

from tests.test_addon_contract import addon_manifest


def _silence_background_health_loop(monkeypatch, health) -> None:
    """全体実行で session の `client`（lifespan）が起こした health_loop が、この試験と同じ module の状態
    （_failure_counts・_next_checks）を 1 秒ごとに触る。登録の作り直しの合間に走ると、数えた失敗が
    pop されて 3 回目が degraded のままになる（揺れの原因・台帳 #28）。loop からの poll だけを空に
    する。試験が自分で呼ぶ poll_once は通す。"""
    real = health.poll_once

    async def guarded(client=None):
        task = asyncio.current_task()
        if task is not None and getattr(task.get_coro(), "__qualname__", "") == "health_loop":
            return
        await real(client)

    monkeypatch.setattr(health, "poll_once", guarded)


@pytest.fixture()
def health_registry(monkeypatch, tmp_path):
    from app.addons import health, registry
    from app.addons.schema import parse_manifest

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()
    _silence_background_health_loop(monkeypatch, health)
    registry.install(parse_manifest(addon_manifest()))
    registry.set_enabled("fake-addon", True)
    return registry, health


def _client(responses: list[httpx.Response]) -> httpx.AsyncClient:
    async def handler(request: httpx.Request) -> httpx.Response:
        response = responses.pop(0)
        response.request = request
        return response

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_health_failure_threshold_and_unavailable_recovery(health_registry):
    registry, health = health_registry
    async def scenario():
        client = _client([httpx.Response(503), httpx.Response(503), httpx.Response(503), httpx.Response(200, json={
            "status": "healthy", "contract_version": "2.0", "contributions": {}, "setup": [],
        })])
        try:
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
            assert (await health.recheck("fake-addon", client))["state"] == "unavailable"
            assert (await health.recheck("fake-addon", client))["state"] == "healthy"
        finally:
            await client.aclose()
    asyncio.run(scenario())
    assert registry.health_observation("fake-addon").consecutive_failures == 0


def test_degraded_requires_two_healthy_checks_to_clear(health_registry):
    _registry, health = health_registry
    async def scenario():
        client = _client([
            httpx.Response(200, json={
                "status": "degraded", "contract_version": "2.0", "reason_code": "worker_not_installed",
                "message": "video missing", "action": {"kind": "open_route", "route": "/x/fake-addon/settings"},
            }),
            httpx.Response(200, json={"status": "healthy", "contract_version": "2.0"}),
            httpx.Response(200, json={"status": "healthy", "contract_version": "2.0"}),
        ])
        try:
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
            assert (await health.recheck("fake-addon", client))["state"] == "healthy"
        finally:
            await client.aclose()
    asyncio.run(scenario())


def test_health_rejects_redirect_oversize_and_unapproved_origin(health_registry, monkeypatch):
    registry, health = health_registry
    async def scenario():
        client = _client([
            httpx.Response(302, headers={"Location": "http://127.0.0.1:9999/"}),
            httpx.Response(200, content=b"x" * (64 * 1024 + 1)),
        ])
        try:
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
            assert (await health.recheck("fake-addon", client))["state"] == "degraded"
        finally:
            await client.aclose()

        current = registry.status("fake-addon")
        current["runtime"]["base_url"] = "https://unapproved.example"
        monkeypatch.setattr(registry, "status", lambda _addon_id: current)
        with pytest.raises(registry.AddonRegistryError, match="allowed_origins"):
            await health.fetch_health("fake-addon")
    asyncio.run(scenario())


def test_health_poll_skips_disabled_addons(health_registry, monkeypatch):
    registry, health = health_registry
    registry.set_enabled("fake-addon", False)
    called = False

    async def unexpected(*_args, **_kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(health, "recheck", unexpected)
    asyncio.run(health.poll_once())
    assert called is False


def test_lasting_trouble_is_told_once_and_leaves_home_when_healed(health_registry, monkeypatch):
    """3 分続いた異常だけを 1 度知らせる。準備待ち（モデルの未導入など）と一瞬の切断では鳴らさない。"""
    from types import SimpleNamespace

    from app.alerts import events, home_notice

    _registry, health = health_registry
    clock = [1000.0]
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    told = []
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: told.append((kind, kw)) or {"users": 1, "resting": []})

    def sick(reason):
        return httpx.Response(200, json={"status": "degraded", "contract_version": "2.0", "reason_code": reason,
                                         "message": "自動の作業が止まっています"})

    async def check(response, seconds=0):
        clock[0] += seconds
        client = _client([response])
        try:
            await health.recheck("fake-addon", client)
        finally:
            await client.aclose()

    async def scenario():
        well = {"status": "healthy", "contract_version": "2.0"}
        await check(sick("model_not_installed"))
        await check(sick("model_not_installed"), 600)
        await check(httpx.Response(503), 15)              # 一瞬の切断
        await check(httpx.Response(200, json=well), 60)
        await check(httpx.Response(200, json=well), 15)
        assert not told and not health.notices()
        await check(sick("health_check_failed"), 15)
        await check(sick("health_check_failed"), 100)
        assert not told and not health.notices()
        await check(sick("health_check_failed"), 100)
        await check(sick("health_check_failed"), 100)
        assert [kind for kind, _ in told] == ["addon_alert"] and told[0][1]["permission"] == "settings.manage"
        rows = home_notice._collect(None, None, lambda perm: perm == "settings.manage")
        assert [r["message"] for r in rows if r["key"].startswith("addon:")] == ["自動の作業が止まっています"]
        await check(httpx.Response(200, json=well), 15)
        await check(httpx.Response(200, json=well), 15)
        assert not health.notices()
    asyncio.run(scenario())


def test_stopped_on_the_standby_is_not_trouble_while_the_leader_runs_it(health_registry, monkeypatch, tmp_path):
    """目的: 控えで止めてある Add-on を、異常として知らせない。
    評価: 表の機械が動かしていると聞いた Add-on は、つながらなくてもホームにも通知にも出ず、どこで動いているかを言う。聞いていない Add-on
    （控えで動かして貸している物）と、この機械が表になった後は、今までどおり知らせる。
    根拠: 2027-01-01 の依頼「Linux の AONEXIS に異常と表示されるが、Mac で動いているので異常ではないはず」。"""
    from types import SimpleNamespace

    from app.alerts import events
    from app.standby import role

    registry, health = health_registry
    monkeypatch.setattr(role, "data_dir", lambda: tmp_path / "data")
    clock, told = [1000.0], []
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: told.append(kind) or {"users": 1, "resting": []})

    async def down() -> None:
        for _ in range(4):
            clock[0] += 100
            client = _client([httpx.Response(503)])
            try:
                await health.recheck("fake-addon", client)
            finally:
                await client.aclose()

    try:
        role.update(role="standby", peer={"name": "司令塔"})
        role.heard_addons(["fake-addon"])
        asyncio.run(down())
        assert not told and not health.notices()
        assert registry.health_observation("fake-addon").report.message.startswith("司令塔 で動いています")
        role.heard_addons(["other"])
        asyncio.run(down())
        assert told == ["addon_alert"] and len(health.notices()) == 1
        role.heard_addons(["fake-addon"])
        asyncio.run(down())
        assert not health.notices()
        role.update(role="active")                       # 引き継いだ後は、ここで動いていなければ異常
        asyncio.run(down())
        assert len(told) == 2 and len(health.notices()) == 1
    finally:
        role.reset_for_tests()


def test_trouble_at_night_is_told_in_the_morning_unless_healed(health_registry, monkeypatch, tmp_path):
    """目的: お休み中に始まった異常が、朝になっても誰にも届かないままにならないこと。
    根拠: 2026-12-26。知らせは 1 件に 1 回だけなので、休み中に捨てると治るまで二度と届かなかった。"""
    from datetime import datetime
    from types import SimpleNamespace

    from app.alerts import events, webpush

    _registry, health = health_registry
    clock, hour, sent, news = [1000.0], [23], [], []
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    monkeypatch.setattr(events, "_path", lambda: tmp_path / "prefs.json")
    monkeypatch.setattr(events, "local_now", lambda: datetime(2026, 12, 26, hour[0]))
    monkeypatch.setattr(events, "_users_with_permission", lambda permission: [7, 8])
    monkeypatch.setattr(events, "_record_news", lambda kind, **kw: news.append(kind))
    monkeypatch.setattr(webpush, "send_in_background", lambda **kw: sent.append(kw["user_ids"]))
    current = {"id": "watch-me", "name": "拡張", "contributions": {"navigation": [{"route": "/x/watch-me"}]}}

    def look(reason=None, seconds=100):
        clock[0] += seconds
        doc = {"status": "degraded" if reason else "healthy", "contract_version": "2.0", "reason_code": reason,
               "message": "見張りが止まっています"}
        health._watch(current, health.AddonHealthReport.model_validate(doc))

    def begin(reason):
        events._last_sent.clear()
        sent.clear()
        hour[0] = 23
        for _ in range(4):
            look(reason)

    begin("health_check_failed")
    assert not sent and len(news) == 1 and health.notices()      # ホームには夜のうちから出る
    hour[0] = 7
    look("health_check_failed")
    look("health_check_failed")
    assert sent == [[7, 8]] and len(news) == 1                   # 朝に 1 度だけ。出来事の記録は二重にしない
    look()
    begin("health_check_failed")
    look()                                                       # 夜のうちに治った
    hour[0] = 7
    look()
    assert not sent
    events.save_prefs(7, quiet={"urgent_alerts": True})          # 緊急は夜も受け取る人
    begin("service_not_running")
    assert sent == [[7]] and health._trouble["watch-me"]["url"] == "/x/watch-me"
    hour[0] = 7
    look("service_not_running")
    look("service_not_running")
    assert sent == [[7], [8]]                                    # 夜に届いた人へは繰り返さない
    look()


@pytest.fixture()
def night(health_registry, monkeypatch, tmp_path):
    """23 時。7 番だけが購読している。answers に入れた答えを AI が順に返す（文字列でなければ失敗）。"""
    from datetime import datetime
    from types import SimpleNamespace

    from app.addons import night_judge
    from app.alerts import events, webpush
    from app.models_mgmt import cloud

    _registry, health = health_registry
    clock, sent, asked, answers = [100000.0], [], [], []
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    monkeypatch.setattr(events, "_path", lambda: tmp_path / "prefs.json")
    monkeypatch.setattr(events, "local_now", lambda: datetime(2026, 12, 26, 23))
    monkeypatch.setattr(events, "_users_with_permission", lambda permission: [7])
    monkeypatch.setattr(events, "_record_news", lambda kind, **kw: None)
    monkeypatch.setattr(webpush, "send_in_background", lambda **kw: sent.append(kw))
    monkeypatch.setattr(cloud, "models_for", lambda caller: [])
    events._last_sent.clear()

    async def complete(model, text, seconds):
        asked.append((model, text))
        if not answers or not isinstance(answers[0], str):
            raise RuntimeError("つながらない")
        return answers.pop(0)

    monkeypatch.setattr(night_judge, "_complete", complete)
    current = {"id": "watch-me", "name": "拡張", "contributions": {"navigation": [{"route": "/x/watch-me"}]}}

    async def look(reason, message, seconds):
        clock[0] += seconds
        doc = {"status": "degraded" if reason else "healthy", "contract_version": "2.0", "reason_code": reason, "message": message}
        health._watch(current, health.AddonHealthReport.model_validate(doc))
        health._judge_when_due("watch-me")
        if task := health._judging.get("watch-me"):
            await task

    return SimpleNamespace(look=look, sent=sent, asked=asked, answers=answers, health=health, events=events, cloud=cloud, monkeypatch=monkeypatch)


WAIT, WAKE = '{"decision": "wait", "reason": "すぐ戻りそう"}', '考えた結果 {"decision": "wake", "reason": "余裕が無い"}'


def test_at_night_the_ai_decides_whether_to_wake(night):
    """目的: 夜に役目が止まったとき、AI の答えどおりに、起こす・10 分後に聞き直すこと。治れば聞かないこと。
    根拠: 2026-12-26 利用者「夜に止まった場合は、LLM（フロンティア/ローカル）に判断を求めて」。"""
    async def scenario():
        night.answers += [WAIT, WAKE]
        await night.look(None, "預かり 3 件・余裕 5%", 0)
        for _ in range(3):
            await night.look("service_unreachable", "つながりません", 100)
        assert len(night.asked) == 1 and not night.sent
        assert "預かり 3 件・余裕 5%" in night.asked[0][1] and "起きるまで: 480 分" in night.asked[0][1]
        assert "様子を見る（すぐ戻りそう）" in night.health.notices()[0]["message"]
        await night.look("service_unreachable", "つながりません", 500)
        assert len(night.asked) == 1                          # 10 分は聞き直さない
        await night.look("service_unreachable", "つながりません", 100)
        assert len(night.asked) == 2 and [s["user_ids"] for s in night.sent] == [[7]]
        assert "余裕が無い" in night.sent[0]["body"] and night.sent[0]["url"] == "/settings?extension=watch-me"
        await night.look("service_unreachable", "つながりません", 3000)
        assert len(night.asked) == 2 and len(night.sent) == 1     # 起こすのは 1 度だけ
        await night.look(None, "預かり 3 件・余裕 5%", 10)
        await night.look("service_unreachable", "つながりません", 10)
        await night.look(None, None, 60)
        assert len(night.asked) == 2
    asyncio.run(scenario())


def test_rules_wake_when_the_ai_cannot_answer_or_waits_too_long(night):
    """目的: 預かり物があるのに、AI の不調や様子見の続けすぎで朝まで黙らないこと。預かり物が無ければ起こさないこと。
    根拠: 見張りが止まる原因の多くは通信の不調で、そのときは AI にも聞けない。"""
    async def stop(reason, kept):
        night.asked.clear()
        night.sent.clear()
        night.events._last_sent.clear()
        await night.look(None, kept, 10)
        for _ in range(3):
            await night.look(reason, "止まりました", 100)

    async def scenario():
        await stop("service_unreachable", "預かり 3 件")
        assert len(night.sent) == 1 and "AI が答えられません" in night.sent[0]["body"]
        night.answers += ["わかりません"]                       # 形の違う答えを「様子を見る」にしない
        await stop("service_unreachable", "預かり 3 件")
        assert len(night.sent) == 1
        night.answers.clear()
        await stop("service_not_running", None)                 # 自分から伝えてきた停止は預かり物とみなす
        assert len(night.sent) == 1
        await stop("service_unreachable", None)
        assert len(night.asked) == 1 and not night.sent         # 朝に知らせる（今までどおり）
        await night.look("service_unreachable", "止まりました", 3000)
        assert len(night.asked) == 1 and not night.sent
        night.answers += [WAIT] * 9
        await stop("service_not_running", None)
        for _ in range(3):
            await night.look("service_not_running", "止まりました", 600)
        assert len(night.sent) == 1 and "30分たっても" in night.sent[0]["body"]
        night.events.save_prefs(7, quiet={"judge": False})      # 任せない人には聞かない・起こさない
        await stop("service_not_running", None)
        assert not night.asked and not night.sent
    asyncio.run(scenario())


def test_the_cloud_is_asked_first_only_when_allowed(night):
    """目的: 外のモデルは許可されたときだけ先に聞き、だめなら手元のモデルに聞くこと。無料の枠は使わないこと。"""
    async def scenario():
        rows = [{"id": "cloud:x/a:free"}, {"id": "cloud:x/b"}]
        night.monkeypatch.setattr(night.cloud, "models_for", lambda caller: rows if caller == "alerts" else [])
        for _ in range(3):
            await night.look("service_not_running", "止まりました", 100)
        assert [model for model, _ in night.asked] == ["cloud:x/b", "auto"]
    asyncio.run(scenario())


def test_what_a_healthy_addon_holds_does_not_reload_the_list(health_registry):
    """目的: 正常な拡張機能が預かり物の報告（message）を変えても、全画面の一覧の読み直しを起こさないこと。
    根拠: 毎分変わりうる。版が上がると開いている画面がすべて一覧を取り直す。状態が変わったときは上がること。"""
    registry, health = health_registry

    def put(**report):
        registry.update_health("fake-addon", health.AddonHealthReport(contract_version="2.0", **report))
        return registry._revision

    first = put(status="healthy", message="実行中の処理 3 件")
    assert put(status="healthy", message="実行中の処理 2 件") == first and put(status="healthy") == first
    assert put(status="degraded", reason_code="worker_not_installed", message="部品がありません") > first
