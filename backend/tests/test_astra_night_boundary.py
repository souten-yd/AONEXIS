"""目的: 夜の異常の判断が、拡張機能の自由な文・名前を外部の AI へ渡さず、その許可を正規の処理以外に使わせないこと。フロンティアと手元の両方で判断できること。
評価: 拡張機能の健康の報告（正常時・異常時）に合成の機密の文字列を入れ、見張り → 判断 → 送信までを本物のコードで通す。通信だけを模擬の相手に替え、
  外部へ出た要求（URL・見出し・本文）・ログ・保存したファイルに文字列が無く、手元のモデルには届くことを見る。
  許可の切・送る直前の取り消し・ゲートウェイでの名乗り・ミラーの中継・形の違う答えでは外へ送らない（または使わない）こと。ほかの 5 種類の呼び出し元は変わらないこと。
対象: file:backend/app/addons/night_judge.py, file:backend/app/addons/night_contract.py, file:backend/app/addons/health.py, file:backend/app/models_mgmt/cloud.py,
  file:backend/app/models_mgmt/gateway.py, api:POST /api/v1/llm/v1/chat/completions, api:GET /api/v1/notification-settings/judge
根拠: 2026-12-28 利用者「AONEXIS 夜間異常判定のセキュリティ修正依頼」。#1254 は拡張機能の message・kept の先頭 200 字を外部のモデルへ渡し、ゲートウェイは
  見出しの名乗り（alerts）だけで夜の判断の許可を使わせた（Astra の模擬の HTTP の試験で確認。#1256 が暫定の対策）。実データ・実際の外部の API は使わない。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Literal, get_args, get_origin

import httpx
import pytest
from pydantic import ValidationError

from app.addons import health as health_module, night_contract, night_judge
from app.alerts import events, webpush
from app.config import get_config
from app.models_mgmt import cloud, gateway, llm_tasks, runtime_policy
from tests.test_addon_health import health_registry  # noqa: F401 - fixture

# 合成の文字列だけ（実在の人・資料・鍵ではない）。鍵の形の物は、秘密の検査が本物と見分けられるように、ここで組み立てる
KEY = "-".join(("sk", "synthetic", "held"))
HELD = f"SYNTHETIC-HELD 山田花子さんの「合成資料アルファ」 3,210,000円 https://private.example/held?token={KEY} /srv/private/held.pdf"
ERROR = "SYNTHETIC-ERROR 佐藤一郎さん宛 987,654円 https://private.example/error /home/synthetic/error.key"
SECRETS = ("SYNTHETIC", "山田", "佐藤", "合成資料", "3,210,000", "987,654", "private.example", KEY, "/srv/private", "/home/synthetic",
           "Fake Add-on", "fake-addon", "合成の拡張")
MODEL = "cloud:openrouter/vendor/fixture"
LOCAL = "http://127.0.0.1:18099/v1"
UPSTREAM = "http://127.0.0.1:19999/api/v1/llm/v1"
WAKE, WAIT = ('{"decision": "wake", "reason": "not_recovering"}', '{"decision": "wait", "reason": "may_recover"}')


class _Body(httpx.AsyncByteStream):      # 中継は応答をそのまま流すので、流せる形で返す
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data


def _chat(text, model="main-local"):
    body = {"model": model, "choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"cost": 0.001}}
    return httpx.Response(200, headers={"content-type": "application/json"}, stream=_Body(json.dumps(body).encode()))


@pytest.fixture()
def world(health_registry, monkeypatch, tmp_path, caplog):  # noqa: F811
    """23 時に、7 番が「AI に任せる」で寝ている。通信の相手は 3 つ: 拡張機能・手元のモデル・外部のモデル（それ以外は外部とみなして控える）。"""
    registry, health = health_registry
    caplog.set_level(logging.DEBUG)
    it = SimpleNamespace(clock=[100000.0], report={}, outside=[], local=[], pushed=[], outside_says=WAIT, local_says=WAIT, users=[7],
                         registry=registry, health=health, log=caplog, tmp=tmp_path, monkeypatch=monkeypatch)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 9130:
            return httpx.Response(200, json=it.report) if it.report else httpx.Response(503, text=ERROR)
        if request.url.host == "127.0.0.1":
            it.local.append(request)
            return _chat(it.local_says)
        it.outside.append(request)
        return it.outside_says if isinstance(it.outside_says, httpx.Response) else _chat(it.outside_says, model="vendor/fixture")

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: it.clock[0], monotonic=lambda: it.clock[0]))
    monkeypatch.setattr(events, "_path", lambda: tmp_path / "prefs.json")
    monkeypatch.setattr(events, "local_now", lambda: datetime(2026, 12, 26, 23))
    monkeypatch.setattr(events, "_users_with_permission", lambda permission: list(it.users) if permission == "settings.manage" else [])
    monkeypatch.setattr(events, "_record_news", lambda kind, **kw: None)
    monkeypatch.setattr(webpush, "send_in_background", lambda **kw: it.pushed.append(kw))
    monkeypatch.setattr(webpush, "send_to", lambda **kw: it.pushed.append(kw) or {"sent": 1, "removed": 0, "failed": 0})
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(night_judge, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(gateway, "resolve_internal_target", lambda base, model: (LOCAL, "main-local") if model == "auto" else (base, model))
    monkeypatch.setattr(runtime_policy, "ensure_gpu_profile", lambda **kw: None)
    events._last_sent.clear()
    cloud.save_provider("openrouter", {"api_key": "-".join(("sk", "or", "synthetic", "provider"))})
    cloud.save_provider("openrouter", {"enabled": True, "models": ["vendor/fixture"]})
    cloud.save_egress({"alerts": True})

    async def check(seconds, report=None):
        """拡張機能の health を 1 回読む（report が無ければ 503）。判断を始めていたら終わるまで待つ。"""
        it.clock[0] += seconds
        it.report = report and {"contract_version": "2.0", **report}
        await health.recheck("fake-addon")
        if task := health._judging.get("fake-addon"):
            await task

    async def fall(report=None, held=HELD):
        """正常（預かり物の報告つき）→ 異常が 3 分続く。"""
        await check(0, {"status": "healthy", "message": held} if held else {"status": "healthy"})
        for _ in range(3):
            await check(100, report)

    it.check, it.fall = check, fall
    return it


STOPPED = {"status": "degraded", "reason_code": "service_not_running", "message": ERROR}


def _nothing_leaked(world):
    for request in world.outside:
        sent = f"{request.url} {dict(request.headers)} {request.content.decode()} {json.dumps(json.loads(request.content), ensure_ascii=False)}"
        assert not [word for word in SECRETS if word in sent]
    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in world.log.records if r.name.startswith("control_deck"))
    assert not [word for word in SECRETS if word in logged and word not in ("fake-addon", "Fake Add-on")]      # 拡張機能の id は前から記録している
    for name in ("cloud-usage.jsonl", "push/night-judge.json"):
        if (path := world.tmp / name).exists():
            assert not [word for word in SECRETS if word in path.read_text(encoding="utf-8")]


@pytest.mark.parametrize("report, trouble", [(STOPPED, "service_not_running"), (None, "service_unreachable")])
def test_private_text_reaches_only_the_local_model(world, report, trouble):
    """評価: 外部のモデルに出るのは決まった 5 つの区分だけ。形の違う答えなら手元へ移り、手元のモデルは詳しい文を今までどおり受け取る。"""
    world.outside_says = "わかりません"
    asyncio.run(world.fall(report))
    assert len(world.outside) == 1 and len(world.local) == 1
    sent = json.loads(world.outside[0].content)
    assert str(world.outside[0].url) == "https://openrouter.ai/api/v1/chat/completions"
    assert set(sent) == {"model", "messages", "stream", "max_tokens", "usage", "provider"} and sent["provider"] == {"data_collection": "deny"}
    assert [m["role"] for m in sent["messages"]] == ["system", "user"] and sent["messages"][0]["content"] == night_contract.OUTSIDE_SYSTEM
    assert json.loads(sent["messages"][1]["content"]) == {
        "trouble": trouble, "holding": True, "stopped_for": "under_10_minutes", "wakes_in": "over_6_hours", "waited": 0}
    asked = json.loads(world.local[0].content)["messages"][1]["content"]
    assert HELD in asked and (ERROR in asked) == (report is not None) and world.local[0].url.host == "127.0.0.1"
    _nothing_leaked(world)


def test_the_real_night_judge_still_works_with_an_outside_model(world):
    """評価: 許可があれば外部のモデルに先に聞き、その答えで起こす・10 分後に聞き直す。通知と画面に出る理由はこちらの文で、モデルの文は使わない。"""
    async def scenario():
        await world.fall(STOPPED)
        assert len(world.outside) == 1 and not world.local and not world.pushed
        assert "様子を見る（自然に戻りそうです）" in world.health.notices()[0]["message"]
        await world.check(500, STOPPED)
        assert len(world.outside) == 1
        world.outside_says = WAKE
        await world.check(100, STOPPED)
    asyncio.run(scenario())
    assert len(world.outside) == 2 and not world.local
    assert json.loads(json.loads(world.outside[1].content)["messages"][1]["content"]) | {"wakes_in": ""} == {
        "trouble": "service_not_running", "holding": True, "stopped_for": "10_to_20_minutes", "wakes_in": "", "waited": 1}
    assert [p["user_ids"] for p in world.pushed] == [[7]] and "起こす（時間がたっても戻りません）" in world.pushed[0]["body"]
    assert night_judge.last() | {"at": 0} == {"at": 0, "wake": True, "reason": "時間がたっても戻りません", "by": "outside",
                                              "model": "OpenRouter / vendor/fixture", "machine": ""}
    assert [row["caller"] for row in cloud.usage_rows()] == ["alerts", "alerts"]
    _nothing_leaked(world)


@pytest.mark.parametrize("off", [{"alerts": False}, {"alerts": False, "api": True, "assistant": True}])
def test_without_permission_only_the_local_model_is_asked(world, off):
    cloud.save_egress(off)
    world.local_says = WAKE
    asyncio.run(world.fall(STOPPED))
    assert not world.outside and len(world.local) == 1 and len(world.pushed) == 1
    assert night_judge.last()["by"] == "local" and night_judge.last()["model"] == "main-local"


def _switch_off(world):
    world.monkeypatch.setattr(llm_tasks, "check_internal", lambda client="": (_ for _ in ()).throw(llm_tasks.TaskOff("切")) if client == "alerts" else None)


REVOKED = {
    "外部への送信を切った": lambda w: cloud.save_egress({"alerts": False}),
    "使うモデルから外した": lambda w: cloud.save_provider("openrouter", {"models": ["vendor/other"]}),
    "提供元を切った": lambda w: cloud.save_provider("openrouter", {"enabled": False}),
    "鍵を消した": lambda w: cloud.save_provider("openrouter", {"api_key": ""}),
    "月の上限に達した": lambda w: w.monkeypatch.setattr(cloud, "spent_this_month", lambda provider: 9.0),
    "任せるのをやめた": lambda w: events.save_prefs(7, quiet={"judge": False}),
    "お休みを切った": lambda w: events.save_prefs(7, quiet={"enabled": False}),
    "権限を外した": lambda w: w.users.clear(),
    "拡張機能を無効にした": lambda w: w.registry.set_enabled("fake-addon", False),
    "異常が治った": lambda w: w.health._trouble.clear(),
    "この用途の AI を切った": _switch_off,
}


@pytest.mark.parametrize("change", REVOKED)
def test_what_is_withdrawn_just_before_sending_is_not_sent(world, change):
    """評価: 候補を選んだ後・送る前に取り消されたら、外部へは 1 通も出さない。まだ人が任せているなら、手元のモデルか決まりが続きを受け持つ。"""
    cloud.save_provider("openrouter", {"monthly_budget_usd": 5})
    choose = night_judge.outside_models

    def then_withdrawn():
        found = choose()
        assert found
        REVOKED[change](world)
        return found

    world.monkeypatch.setattr(night_judge, "outside_models", then_withdrawn)
    asyncio.run(world.fall(STOPPED))
    assert not world.outside
    nobody = change in ("任せるのをやめた", "お休みを切った", "権限を外した", "拡張機能を無効にした", "異常が治った")
    if nobody:
        assert not world.local and not world.pushed and night_judge.last() is None      # 手元の AI も起動せず、使わなかった判断を「最後の判断」に出さない
    assert bool(world.health.notices() and world.health._trouble["fake-addon"]["judged"]) != nobody
    if change == "この用途の AI を切った":
        assert len(world.pushed) == 1 and night_judge.last()["by"] == "rule"      # 手元も使えないときは、安全の側（起こす）
    elif not nobody:
        assert len(world.local) == 1 and not world.pushed


@pytest.mark.parametrize("healed", ["外の返事を待つ間", "手元の返事を待つ間"])
def test_a_trouble_that_heals_while_asking_is_dropped(world, healed):
    """評価: 返事を待つ間に治ったら、次の AI に聞かず、起こさず、使わなかった判断を画面の「最後の判断」に残さない。
    根拠: 2026-12-28 の独立レビュー（治った後に手元のモデルを起動し、適用していない判断が画面に出た）。"""
    inside = healed == "外の返事を待つ間"
    cloud.save_egress({"alerts": inside})

    parse = night_contract.parse

    def parsed(text):
        world.health._trouble.clear()      # 答えが届いた時点で治っている
        return parse(text)

    world.monkeypatch.setattr(night_contract, "parse", parsed)
    world.outside_says, world.local_says = "わかりません", WAKE
    asyncio.run(world.fall(STOPPED))
    assert (len(world.outside), len(world.local)) == ((1, 0) if inside else (0, 1))
    assert not world.pushed and night_judge.last() is None


def test_a_confidential_scope_does_not_go_outside(world):
    """評価: 外への通信を止めている範囲（秘密の会話と同じ守り）の中では、許可があっても外部へ 1 通も出さず、手元が答える。"""
    from app.security.offline import confidential_scope

    with confidential_scope():
        asyncio.run(world.fall(STOPPED))
    assert not world.outside and len(world.local) == 1 and night_judge.last()["by"] == "local"


def test_an_outage_outside_moves_to_the_local_model_and_then_to_the_rule(world):
    """評価: 外部が失敗しても手元が答え、手元も答えられなければ起こす。"""
    world.outside_says = httpx.Response(500, json={"error": {"message": ERROR}})
    world.local_says = WAIT
    asyncio.run(world.fall(STOPPED))
    assert len(world.outside) == 1 and len(world.local) == 1 and not world.pushed
    world.health._trouble.clear()
    world.local_says = "{}"
    asyncio.run(world.fall(STOPPED))
    assert "AI が答えられません" in world.pushed[0]["body"] and night_judge.last()["by"] == "rule"
    _nothing_leaked(world)


def test_a_failure_while_judging_keeps_the_text_out_of_the_log(world):
    """評価: 判断の処理そのものが、文を含む例外で失敗しても、記録に残るのは種類だけ。1 分後に聞き直す。"""
    async def broken(*_args):
        raise ValueError(HELD)

    world.monkeypatch.setattr(night_judge, "ask", broken)
    asyncio.run(world.fall(STOPPED))
    assert "type=ValueError" in world.log.text and world.health._trouble["fake-addon"]["ask_at"] == world.clock[0] + 60
    _nothing_leaked(world)


def test_a_failed_news_record_keeps_the_text_out_of_the_error(tmp_path):
    """評価: 通知の文はニュースの DB にも残す。保存の失敗の文（呼び手がログへ書く）に、その文が混ざらない。"""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from app.news import db as news_db

    with news_db._open(tmp_path / "news.sqlite3").connect() as conn, pytest.raises(SQLAlchemyError) as caught:
        conn.execute(text("INSERT INTO no_such_table VALUES (:body)"), {"body": ERROR})
    assert "SYNTHETIC" not in str(caught.value)


# ---- 渡してよい物・受け取ってよい答えの約束

def test_the_facts_have_no_place_for_text():
    """評価: 欄は決まった語・真偽・小さな数だけ。起こすかを聞く異常の種類と、渡せる種類が同じ。"""
    for name, field in night_contract.NightFacts.model_fields.items():
        kind = field.annotation
        assert get_origin(kind) is Literal or kind in (bool, int), name
    assert set(get_args(night_contract.NightFacts.model_fields["trouble"].annotation)) == {r.value for r in health_module.URGENT_REASONS}
    good = {"trouble": "service_unreachable", "holding": True, "stopped_for": "under_10_minutes", "wakes_in": "unknown", "waited": 0}
    assert night_contract.NightFacts(**good)
    for bad in ({"message": HELD}, {"trouble": HELD}, {"holding": HELD}, {"stopped_for": HELD}, {"wakes_in": HELD}, {"waited": HELD}, {"waited": 4}):
        with pytest.raises(ValidationError):
            night_contract.NightFacts(**{**good, **bad})
    with pytest.raises(ValidationError):
        night_contract.facts(trouble=HELD, holding=True, stopped_seconds=0, morning=None, waited=0)


@pytest.mark.parametrize("seconds, morning, waited, expected", [
    (0, None, 0, ("under_10_minutes", "unknown", 0)), (599, 0, 1, ("under_10_minutes", "under_1_hour", 1)), (600, 59, 2, ("10_to_20_minutes", "under_1_hour", 2)),
    (1200, 60, 3, ("20_to_30_minutes", "1_to_3_hours", 3)), (1799, 180, 4, ("20_to_30_minutes", "3_to_6_hours", 3)), (1800, 360, 99, ("over_30_minutes", "over_6_hours", 3)),
])
def test_lengths_are_rounded_into_bands(seconds, morning, waited, expected):
    made = night_contract.facts(trouble="service_unreachable", holding=False, stopped_seconds=seconds, morning=morning, waited=waited)
    assert (made.stopped_for, made.wakes_in, made.waited) == expected


@pytest.mark.parametrize("given", [
    HELD, {"trouble": "service_unreachable"},
    night_contract.NightFacts.model_construct(trouble=HELD, holding=True, stopped_for="under_10_minutes", wakes_in="unknown", waited=0),
    night_contract.NightFacts.model_construct(trouble="service_unreachable", holding=HELD, stopped_for="under_10_minutes", wakes_in="unknown", waited=0),
])
def test_the_sender_refuses_anything_but_checked_facts(world, given):
    """評価: 送る関数を直に呼んでも、型の確かめを通っていない物は 1 通も出ない。"""
    with pytest.raises((TypeError, ValidationError)):
        asyncio.run(night_judge._ask_outside(given, MODEL, lambda: True))
    assert not world.outside


@pytest.mark.parametrize("text, expected", [
    (WAKE, (True, "not_recovering")), (f"<think>考え中 {WAKE}</think>\n{WAIT}", (False, "may_recover")), (f"```json\n{WAIT}\n```", (False, "may_recover")),
    ("", None), (None, None), ("wait", None), ("[]", None), ('"wait"', None), ('{"decision": "wait"}', None),
    (f"起こすべきです。{WAKE}", None), (f"{WAIT}\n{WAKE}", None),
    ('{"decision": "wait", "reason": "すぐ戻りそう"}', None), ('{"decision": "wait", "reason": "held_at_risk"}', None),
    ('{"decision": "restart", "reason": "may_recover"}', None), ('{"decision": "wait", "reason": "may_recover", "action": "restart"}', None),
    ('{"decision": "wake", "decision": "wait", "reason": "may_recover"}', None), ('{"decision": ["wait"], "reason": "may_recover"}', None),
    ('{"decision": "wait", "reason": {"may_recover": 1}}', None), ("[" * 9000, None),
])
def test_only_the_agreed_answers_are_accepted(text, expected):
    if expected:
        assert night_contract.parse(text) == expected
        return
    with pytest.raises(ValueError, match="^答えの形が違います$"):
        night_contract.parse(text)


# ---- ゲートウェイでの名乗り

def _post(client, caller, body=None, **headers):
    return client.post("/api/v1/llm/v1/chat/completions", headers={
        "Authorization": f"Bearer {gateway.get_api_key(create=True)}", **({gateway.CLIENT_HEADER: caller} if caller else {}), **headers},
        json=body or {"model": MODEL, "messages": [{"role": "user", "content": ERROR}]})


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("claimed", ["alerts", " Alerts "])
def test_claiming_to_be_the_night_judge_does_not_open_the_gateway(client, world, claimed, stream):
    """評価: 夜の判断の許可があっても（外部クライアントの許可まであっても）、名乗った要求は 403。外へ出ず、監査に本文は残らない。"""
    cloud.save_egress({"alerts": True, "api": True})
    answer = _post(client, claimed, {"model": MODEL, "messages": [{"role": "user", "content": ERROR}], "stream": stream})
    assert answer.status_code == 403 and answer.json()["detail"] == cloud.INTERNAL_REFUSAL
    assert not world.outside and "gateway.internal_caller_blocked" in world.log.text
    _nothing_leaked(world)


def test_the_night_permission_cannot_be_borrowed(client, world):
    """評価: 許可が夜の判断だけのとき、名乗らない要求・ほかの名乗りも外へ出ない。関所を通さずに許可だけを使うこともできない。"""
    for caller in ("", "night", "assistant", "opencode"):
        assert _post(client, caller).status_code == 403
    assert not world.outside
    with pytest.raises(cloud.CloudError) as caught:
        cloud.resolve(MODEL, caller="alerts")
    assert caught.value.status == 403 and cloud.resolve(MODEL, caller="alerts", internal=True).model == "vendor/fixture"


@pytest.mark.parametrize("caller", ["api", "assistant", "workflows", "news", "opencode"])
def test_the_other_five_callers_are_unchanged(client, world, caller):
    """評価: 許可すれば今までどおり中身のまま届き、取り消せば届かない。"""
    cloud.save_egress({"alerts": False, caller: True})
    answer = _post(client, caller, {"model": MODEL, "messages": [{"role": "user", "content": "公開の文"}], "temperature": 0.3})
    assert answer.status_code == 200 and answer.json()["choices"][0]["message"]["content"] == WAIT
    sent = json.loads(world.outside[0].content)
    assert sent["messages"] == [{"role": "user", "content": "公開の文"}] and sent["temperature"] == 0.3 and sent["model"] == "vendor/fixture"
    assert cloud.usage_rows()[0]["caller"] == caller
    cloud.save_egress({caller: False})
    assert _post(client, caller).status_code == 403 and len(world.outside) == 1


# ---- 隔離環境（ミラー）

@pytest.fixture()
def mirror(world, monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")
    monkeypatch.setattr(get_config(), "llm_upstream", UPSTREAM)
    monkeypatch.setattr(gateway, "resolve_internal_target", lambda base, model: (UPSTREAM, model))
    return world


def test_a_mirror_refuses_before_passing_the_claim_on(client, mirror):
    """評価: 中継へ渡す前に断る（中継は名乗りを付け替え、上流が古い版のこともある）。ほかの要求は今までどおり渡す。"""
    assert _post(client, "alerts").status_code == 403 and not mirror.local and not mirror.outside
    broken = client.post("/api/v1/llm/v1/chat/completions", content=b'{"model": "cloud:', headers={gateway.CLIENT_HEADER: "alerts",
                         "Authorization": f"Bearer {gateway.get_api_key(create=True)}"})
    assert broken.status_code == 400 and not mirror.local
    assert _post(client, "assistant").status_code == 200
    assert mirror.local[0].headers[gateway.CLIENT_HEADER] == "assistant" and json.loads(mirror.local[0].content)["model"] == MODEL


def test_a_mirror_judges_with_the_local_model_of_the_upstream(mirror):
    """評価: 上流へ頼むときは手元のモデルだけ（auto）で、機密の印つき。隔離環境の設定に許可があっても外部へは送らない。"""
    asyncio.run(mirror.fall(STOPPED))
    facts = night_contract.facts(trouble="service_unreachable", holding=True, stopped_seconds=0, morning=None, waited=0)
    with pytest.raises(RuntimeError, match="隔離環境"):      # 候補の一覧を通らずに直に頼んでも送らない
        asyncio.run(night_judge._ask_outside(facts, MODEL, lambda: True))
    assert not mirror.outside and len(mirror.local) == 1
    sent = mirror.local[0]
    assert str(sent.url) == f"{UPSTREAM}/chat/completions" and json.loads(sent.content)["model"] == "auto"
    assert sent.headers[gateway.CONFIDENTIAL_HEADER] == "1"
    assert night_judge.last()["by"] == "local" and night_judge.last()["model"] == ""      # 上流のモデルの名前は分からないので書かない


def test_an_isolated_machine_without_an_upstream_keeps_the_same_boundary(client, world, monkeypatch):
    """評価: 上流の無い隔離環境（本体として使う機械）でも、外へ出るのは区分だけで、名乗りは断る。"""
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")
    monkeypatch.setattr(get_config(), "llm_upstream", "")
    asyncio.run(world.fall(STOPPED))
    assert len(world.outside) == 1 and set(json.loads(json.loads(world.outside[0].content)["messages"][1]["content"])) == set(night_contract.NightFacts.model_fields)
    assert _post(client, "alerts").status_code == 403 and len(world.outside) == 1
    _nothing_leaked(world)


# ---- 設定の画面

def test_the_settings_show_what_can_really_be_used(admin_client, world, monkeypatch):
    """評価: 使えるかは送るときと同じ確かめ方で出す（許可・モデル・上限・用途の切）。最後に使ったモデルを、記録した事実だけで出す。"""
    monkeypatch.setattr(gateway, "settle_auto", lambda model: model)
    monkeypatch.setattr(gateway, "resolve_instance", lambda model: {"alias": "main-local"})

    def view():
        answer = admin_client.get("/api/v1/notification-settings/judge")
        assert answer.status_code == 200
        return answer.json()

    first = view()
    assert first == {"outside": {"ready": True, "models": ["OpenRouter / vendor/fixture"], "why": ""},
                     "local": {"ready": True, "model": "main-local", "why": ""}, "last": None}
    asyncio.run(world.fall(STOPPED))
    assert view()["last"]["model"] == "OpenRouter / vendor/fixture" and view()["last"]["by"] == "outside"
    cloud.save_provider("openrouter", {"monthly_budget_usd": 5})
    monkeypatch.setattr(cloud, "spent_this_month", lambda provider: 9.0)
    assert not view()["outside"]["ready"] and "上限額" in view()["outside"]["why"]
    cloud.save_provider("openrouter", {"models": ["vendor/fixture:free"]})
    assert "選ばれていません" in view()["outside"]["why"]
    cloud.save_egress({"alerts": False})
    assert "許可していません" in view()["outside"]["why"] and view()["local"]["ready"]
    _switch_off(world)
    assert not view()["outside"]["ready"] and not view()["local"]["ready"]


def test_only_people_who_get_the_alert_can_see_the_status(client):
    client.cookies.clear()
    assert client.get("/api/v1/notification-settings/judge").status_code == 401
