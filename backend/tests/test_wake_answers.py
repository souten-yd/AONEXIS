"""起こしてよいかの問いへの答え方・名指しした機械・回数の忘れ方・「だれの頼みか」が途中で変わらないこと。

目的: (1) Add-on の AI は、どの入口から来ても Add-on の頼みとして扱う (2) 人が選んだ機械は、それだけで起こす訳になる (3) 問いに答えられるのは、越える決まりに見合う人だけで、
  答えた時にも見直す。「いいえ」は覚える (4) 途中で眠ったと分かった頼みも、同じ形の問いになる (5) 起きなかった回は、人が電源を入れれば忘れる。それでも送り続けない
  (6) 予約で始まった仕事は、再起動・承認待ち・別のプロセスを通っても、人の頼みに変わらない (7)「起こさずに」と頼まれた回は、起こさず、聞きもしない (8) 画面が見せる値は、判断が見る値と同じ
評価: 模擬の別の機械（本物の HTTP）を眠らせ、本体の口と部品を呼び、起こした数・断りの形・台帳・覚えを見る。
対象: file:backend/app/placement/asks.py, file:backend/app/placement/prefs.py, file:backend/app/placement/router.py, file:backend/app/models_mgmt/node_router.py,
  file:backend/app/models_mgmt/node_wake.py, file:backend/app/addon_runtime/ai.py, file:backend/app/jobs/service.py, file:backend/app/workflows/engine.py,
  file:backend/app/commander/teams.py, file:backend/app/addons/agent_mcp.py
根拠: 2027-01-02 の点検（Add-on の AI が人の頼みに数えられる・権限の低い人の「はい」が上限を越える・名指しした機械が動かす時に止まる ほか）。表そのものは test_wake_rules。
"""
from __future__ import annotations

import asyncio
import json
import time
import types

import pytest
from fastapi.testclient import TestClient

from app.addon_runtime import ai
from app.addons import remote
from app.models_mgmt import gateway, node_ops, node_router, node_wake, nodes
from app.placement import asks, choose, prefs, store, wake
from app.placement.wake import BOOKED, BORROW, LLM, PERSON, WORK
from app.power import policy
from tests.conftest import CSRF_HEADERS
from tests.test_assistant_anywhere import CHAT, busy_mac, mac  # noqa: F401 - fixture
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture
from tests.test_pc_llm_from_mac import AUTO_WAKE, POWER, _join, _send, _sleep, _waker, no_local_models, peers  # noqa: F401 - fixture
from tests.test_placement import ASLEEP, machine
from tests.test_wake_rules import GAMING, OFF, want  # noqa: F401 - fixture

ASKS = "/api/v1/placement/asks"
KEPT = {**POWER, "keep_asleep": True}


def _asleep_pc(peers, *, games=False, power=OFF, tries=()):  # noqa: F811
    _join(peer := peers(), power=power)
    nodes.remember("pc", "games", games)
    nodes.remember("pc", "wake_tries", [{"at": time.time() - 9, "by": by} for by in tries])
    _sleep(peer)
    return peer


def _questions() -> list:
    return list(asks._asks.values())  # noqa: SLF001


def _ask(owner=None):
    return asks.wake(nodes.get("pc"), wake.ask(nodes.get("pc"), PERSON), owner=owner)


# ---- だれの頼みか ----
@pytest.mark.parametrize(("setting", "games", "power", "tries", "woken"), [
    ("auto", False, KEPT, 0, 0), ("auto", True, AUTO_WAKE, 0, 0), ("auto", False, AUTO_WAKE, wake.ADDON_LIMIT, 0), ("ask", False, AUTO_WAKE, 0, 0), ("auto", False, OFF, 0, 1),
])
def test_an_add_on_using_the_ai_inside_the_server_is_still_an_add_on(mac, peers, monkeypatch, want, setting, games, power, tries, woken):  # noqa: F811
    """目的: サーバーの中の Add-on 用 AI から来ても、設定・機械ごとの切り替え・1 日 4 回・ゲームをする機械の決まりに従い、Add-on の名前で数える。聞く相手がいないので、問いも残さない。
    評価: 設定・機械・回数を変えて 1 回頼む。対象: ai._complete_via_nodes・node_router.asker。"""
    _asleep_pc(peers, games=games, power=power, tries=["media"] * tries)
    want(wake=setting)
    woke = []

    async def up(node, **more):
        woke.append(more.get("by"))
        return {"ok": False, "error": "x", "waited_s": 1.0}

    monkeypatch.setattr(node_wake, "wake", up)
    monkeypatch.setattr(ai, "provider_for_base_url", lambda *_: types.SimpleNamespace(_payload=lambda *_a, **_k: {"model": "pc-main", "messages": []}))
    request = types.SimpleNamespace(path_params={"addon_id": "media"}, headers={}, state=types.SimpleNamespace())
    with pytest.raises(Exception, match="pc-main"):
        asyncio.run(ai._complete_via_nodes(types.SimpleNamespace(model="pc-main"), types.SimpleNamespace(local_only=False, confidential=False), request))  # noqa: SLF001
    assert woke == ["media"] * woken and _questions() == []


# ---- 設定を選ぶ前・名指し ----
def test_before_choosing_a_reason_does_not_wake_a_gaming_machine(mac, peers, admin_client, monkeypatch, want):  # noqa: F811
    """目的: 設定を選んでいない利用者のゲームをする機械は、「自動で起こす」が切なら、そこにしか無いモデルを頼まれても起こさない（前の版のとおり）。選んだ後は起こす。"""
    _asleep_pc(peers, games=True)
    calls = _waker(monkeypatch, None)
    _send(admin_client, CHAT)
    assert calls == [] and choose.choose([machine(os="mac"), machine("pc", **GAMING)], [choose.Task("t", choose.Needs(os="linux"))], store.Setting(), by=choose.By(PERSON, None)).machines == []
    want(wake="auto")
    _send(admin_client, CHAT)
    assert calls == ["pc"]


@pytest.mark.parametrize("kind", ["run", "check", "team", "addon:media-forge"])
def test_a_machine_someone_chose_needs_no_other_reason(kind):
    """目的: 人が行き先に選んだゲームをする機械は、手元でも出来る仕事でも、そこを使う（選ぶ時と動かす時で答えが変わらない）。2 番目に選んだ機械は、1 番目で足りれば起こさない。"""
    rows = [machine(), machine("game", **GAMING)]
    for setting, machines, asked in (("ask", [], ["game"]), ("never", [], []), ("auto", ["game"], [])):
        found = choose.choose(rows, [], store.Setting(mode="fixed", machines=["game"]), kind=kind, by=choose.By(PERSON, setting))
        assert (found.machines, list(found.ask)) == (machines, asked)
    assert found.need == {"game": wake.CHOSEN}
    assert choose.choose(rows, [], store.Setting(mode="fixed", machines=["game"]), kind=kind, by=choose.By(BOOKED, "auto")).machines == []
    assert choose.choose(rows, [], store.Setting(mode="fixed", machines=["local", "game"]), kind=kind, by=choose.By(PERSON, "auto")).machines == ["local"]


def test_a_gaming_machine_chosen_for_a_usage_is_woken_in_the_chosen_order(mac, peers, admin_client, monkeypatch, want):  # noqa: F811
    """目的: 用途の割り当てで選んだ機械も同じ。見込みの表示（look・takes・destination）も、起こして使うと言う。評価: 手元のモデルでも答えられる用途に、眠っているゲームの機械を割り当てる。"""
    from app.models_mgmt import usage_placement

    _asleep_pc(peers, games=True)
    monkeypatch.setattr(usage_placement, "resolve", lambda usage: {"chain": [{"node": "pc", "model": "pc-main", "when": []}] if usage == "assistant" else [], "last": "auto", "from": usage})
    want(wake="auto")
    assert node_router.look("auto", "assistant").how == "wake" and node_router.destination("auto", "assistant")[0]["id"] == "pc"
    assert node_router.takes({"node": "pc", "model": "pc-main", "when": []}, "auto", "assistant")
    calls = _waker(monkeypatch, None)
    _send(admin_client, {**CHAT, "X-LLM-Usage": "assistant"}, model="auto")
    assert calls == ["pc"]


# ---- 問いに答える ----
@pytest.fixture()
def operator():
    """設定を変えられない利用者（workflows.run はある）の (id, 画面の口)。"""
    from app.database import SessionLocal
    from app.main import app
    from app.models import Role, User
    from app.security.passwords import hash_password

    with SessionLocal() as db:
        user = User(username=f"op{time.time_ns()}", password_hash=hash_password("op-password-123"), role_id=db.query(Role).filter(Role.name == "operator").one().id)
        db.add(user)
        db.commit()
        uid, name = user.id, user.username
    client = TestClient(app, client=("10.1.1.1", 1))
    assert client.post("/api/v1/auth/login", json={"username": name, "password": "op-password-123"}, headers=CSRF_HEADERS).status_code == 200
    return uid, client


@pytest.fixture()
def started(monkeypatch):
    seen = []
    monkeypatch.setattr(node_wake, "start", lambda node, **_: seen.append(node["id"]))
    return seen


@pytest.mark.parametrize(("setting", "games", "power", "code", "theirs"), [
    ("ask", False, OFF, "ask", 200), ("auto", False, KEPT, "kept", 403), ("auto", True, OFF, "games", 403), ("auto", None, OFF, "unsure", 403),
])
def test_only_someone_who_may_change_the_setting_answers_past_it(mac, peers, admin_client, operator, started, want, setting, games, power, code, theirs):  # noqa: F811
    """目的: 頼んだ本人が「はい」と言えるのは、設定が「聞いてから」のときだけ。「自動で起こさない」機械・ゲームをする機械の問いは、答えられないことと、だれに頼むかを付けて見せる。
    設定を変えられる人は答えられる。評価: 本人 → 管理者の順に答え、問いの answerable・who・code・wake_s と、起こした数を見る。"""
    uid, client = operator
    _asleep_pc(peers, games=games, power=power)
    nodes.remember("pc", "wake_seconds", 41)
    want(wake=setting)
    question = _ask(uid)
    shown = asks.detail("x", question)["ask"]
    assert (shown["code"], shown["answerable"], shown["who"], shown["wake_s"]) == (code, theirs == 200, "" if theirs == 200 else asks.WHO, 41)
    assert [one for one in client.get(ASKS).json()["asks"]] == [shown]
    assert client.post(f"{ASKS}/{question.id}", json={"yes": True}, headers=CSRF_HEADERS).status_code == theirs and started == ["pc"] * (theirs == 200)
    question = _ask(None if theirs == 200 else uid)          # ほかの人の「聞いてから」の問いには、管理者も代わりに答えない
    assert [one["answerable"] for one in admin_client.get(ASKS).json()["asks"] if one["id"] == question.id] == [True]
    assert theirs == 403 or client.post(f"{ASKS}/{question.id}", json={"yes": True}, headers=CSRF_HEADERS).status_code == 403
    before = len(started)
    assert admin_client.post(f"{ASKS}/{question.id}", json={"yes": True}, headers=CSRF_HEADERS).status_code == 200 and len(started) == before + 1


def test_yes_is_checked_again_and_never_passes_the_daily_limit(mac, peers, admin_client, operator, started, want):  # noqa: F811
    """目的: 聞いた後に決まりが変わっていれば、「はい」でも起こさない。1 日の上限は、だれの「はい」でも越えず、使い切った機械は聞きもしない。評価: 問いを残してから、設定・機械ごとの決まり・回数を変えて答える。"""
    uid, theirs = operator
    _asleep_pc(peers)

    def answer(client, change):
        want(wake="ask")
        nodes.update("pc", {"power": {"keep_asleep": False}})
        nodes.remember("pc", "wake_tries", [])
        question = _ask(uid if client is theirs else None)
        change()
        return client.post(f"{ASKS}/{question.id}", json={"yes": True}, headers=CSRF_HEADERS).status_code

    for client in (theirs, admin_client):
        assert answer(client, lambda: want(wake="never")) == 409
        assert answer(client, lambda: nodes.remember("pc", "wake_tries", [{"at": time.time(), "by": ""}] * policy.DAILY_LIMIT)) == 409
        assert not wake.ask(nodes.get("pc"), PERSON).ask
    assert answer(theirs, lambda: nodes.update("pc", {"power": {"keep_asleep": True}})) == 403 and started == []
    assert answer(theirs, lambda: None) == 200 and started == ["pc"]


def test_no_is_remembered_for_an_hour_for_that_person(mac, peers, admin_client, monkeypatch, want):  # noqa: F811
    """目的: 「いいえ」と答えた機械は、その人には 1 時間聞き直さず、起こさない扱いで断る。ほかの人には聞く。評価: 答えた後に同じ頼みを送り、断りの形と台帳を見る。時計を進めると、また聞く。"""
    _asleep_pc(peers)
    node = nodes.get("pc")
    calls = _waker(monkeypatch, None)
    want(wake="ask")
    store.put("llm", store.Setting(unavailable="refuse"))
    asked = _send(admin_client, CHAT)
    assert asked.status_code == 409
    assert admin_client.post(f"{ASKS}/{asked.json()['detail']['ask']['id']}", json={"yes": False}, headers=CSRF_HEADERS).json()["ok"] is False
    again = _send(admin_client, CHAT)
    assert again.status_code == 503 and "「いいえ」と答えたので" in again.text and _questions() == [] and calls == []
    with pytest.raises(remote.RemoteError, match="「いいえ」と答えたので") as refused:
        asyncio.run(remote.rouse(node, "応答がありません", lambda _said: None))
    assert refused.value.code == "lender_unreachable" and _ask(7) is not None
    now = asks._now()  # noqa: SLF001
    monkeypatch.setattr(asks, "_now", lambda: now + asks.NO_S + 1)
    assert _ask() is not None


@pytest.mark.parametrize(("setting", "tries", "status"), [("ask", 0, 409), ("auto", policy.DAILY_LIMIT, 503)])
def test_a_machine_found_asleep_on_the_way_is_asked_the_same(mac, peers, admin_client, monkeypatch, want, setting, tries, status):  # noqa: F811
    """目的: 起きていると思って送り、途中で眠っていたと分かった頼みも、初めから眠っていた頼みと同じ断り（問いか、起こさない訳）になる。評価: 健康確認の間に機械を落として 1 回、眠ったと分かってからもう 1 回送る。対象: node_router._refusal。"""
    _join(peer := peers(), power=OFF)
    nodes.remember("pc", "games", False)
    nodes.remember("pc", "wake_tries", [{"at": time.time() - 9, "by": ""}] * tries)
    calls = _waker(monkeypatch, None)
    want(wake=setting)
    store.put("llm", store.Setting(unavailable="refuse"))
    peer.close()
    for _ in range(2):
        refused = _send(admin_client, CHAT)
        assert refused.status_code == status and calls == [], refused.text
        assert refused.json()["detail"]["code"] == asks.CODE if status == 409 else "回起こしたので" in refused.text
        for _ in range(3):
            asyncio.run(nodes.probe(nodes.get("pc")))
    assert len(_questions()) == (status == 409)


# ---- 起こさずに ----
@pytest.mark.parametrize("waking", [False, True])
def test_a_request_to_go_without_waking_neither_wakes_waits_nor_asks(mac, peers, admin_client, monkeypatch, want, waking):  # noqa: F811
    """目的: 見出し X-Placement-Wake: no の頼みは、設定が何でも（選ぶ前でも）、起こさず・起きるのを待たず・聞かず、いま使える所で動かす。どこでも出来なければ、いつもの 503。予約や Add-on の頼みでも同じ。
    評価: 眠っている（もう起こしている）機械にしか無いモデルを頼む。見出しの無い次の頼みは、いつもどおり。対象: prefs.ReadSkip・wake.judge・gateway.client_headers。"""
    _asleep_pc(peers, power=AUTO_WAKE)
    store.put("llm", store.Setting(unavailable="refuse"))
    calls = _waker(monkeypatch, None)
    monkeypatch.setattr(node_wake, "is_waking", lambda _node: waking)
    for setting in (None, "auto", "ask"):
        if setting:
            want(wake=setting)
            store.put("llm", store.Setting(unavailable="refuse"))
        refused = _send(admin_client, {**CHAT, prefs.NO_WAKE_HEADER: "no"})
        assert refused.status_code == 503 and calls == [] and _questions() == [], refused.text
    rows, jobs = [machine(os="mac"), machine("pc", **ASLEEP)], [choose.Task("t", choose.Needs(os="linux"))]
    for who in (PERSON, BOOKED, wake.ADDON):
        found = choose.choose(rows, jobs, store.Setting(), by=choose.By(who, prefs.SKIP))
        assert (found.machines, found.ask) == ([], {})
    seen = []

    async def inside(_scope, _receive, _send):
        seen.append((prefs.wanted(), gateway.client_headers(gateway.base_url(), "assistant").get(prefs.NO_WAKE_HEADER)))

    for value in (b"no", b"yes"):
        asyncio.run(prefs.ReadSkip(inside)({"type": "http", "headers": [(b"x-placement-wake", value)]}, None, None))
    assert seen == [(prefs.SKIP, "no"), ("ask", None)] and prefs.wanted() == "ask"
    assert _send(admin_client, CHAT).status_code == (503 if waking else 409)


def _chat_turn(monkeypatch, seen):
    """会話の回の Job の中身を、見えている「起こさずに」を書き留めるだけの物にする。"""
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    async def turn(job, assistant_id, _conv_id, history, _params):
        seen.append((history[-1]["content"], prefs.wanted() == prefs.SKIP, job.no_wake))
        with SessionLocal() as db:
            db.get(ChatMessage, assistant_id).status = "completed"
            db.commit()
        return {}

    monkeypatch.setattr(chat_persist, "_run_chat_job", turn)


@pytest.mark.parametrize("before", [True, False])
def test_a_waiting_message_keeps_its_own_request_not_to_wake(admin_client, monkeypatch, before):
    """目的: 送信待ちの発言は、送った時の「起こさずに」で動く。前の回の頼み方が漏れず、自分の分も失わない。頼み方の違う発言は 1 つにまとめない。
    評価: 前の回（起こさずに・ふつう）の終わりに、両方の発言を待たせて送り、始まった回と Job の印を見る。前の版でも読める形（body_json）に入れる。
    対象: chat_queue.add_queue・dispatch_queue。根拠: 2027-01-02 の v0.492 の点検（前の回の Job の中で、次の送信を始めていた）。"""
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, ChatQueuedRequest, Conversation, User
    from app.workflows import chat_persist, chat_queue

    seen, cid, aid = [], f"q{time.time_ns()}", f"a{time.time_ns()}"
    _chat_turn(monkeypatch, seen)
    with SessionLocal() as db:
        db.add(Conversation(id=cid, owner_user_id=db.query(User).filter(User.username == "admin").one().id, title="t"))
        db.flush()
        db.add(ChatMessage(id=aid, conversation_id=cid, role="assistant", content="", status="generating", meta_json="{}"))
        db.commit()
    sent = (("ふつう", {}), ("起こさずに", {prefs.NO_WAKE_HEADER: "no"}), ("またふつう", {}))
    for text, header in sent:
        made = admin_client.post(f"/api/v1/chat/conversations/{cid}/queue", json={"content": text, "model": "test", "base_url": "http://127.0.0.1:9/v1", "hold": True}, headers={**CSRF_HEADERS, **header})
        assert made.status_code == 201, made.text
    with SessionLocal() as db:
        kept = [json.loads(one.body_json) for one in db.query(ChatQueuedRequest).filter_by(conversation_id=cid).order_by(ChatQueuedRequest.created_at)]
        assert [chat_persist.SendBody.model_validate({**one, "content": "x"}).mode for one in kept] == ["chat"] * 3
        assert ["no_wake" in one for one in kept] == [False, True, False]
        db.get(ChatMessage, aid).status = "completed"
        db.commit()

    async def last(job):
        chat_queue._after_turn(cid, aid, job)  # noqa: SLF001

    async def go():
        with prefs.skipping(before):
            jobs.create("test.turn", "前の回", last)
        while len(seen) < 3:
            await asyncio.sleep(0.02)

    asyncio.run(asyncio.wait_for(go(), 30))
    assert seen == [("ふつう", False, False), ("起こさずに", True, True), ("またふつう", False, False)]


@pytest.mark.parametrize(("stored", "pressed"), [(True, False), (False, True), (True, True)])
def test_sending_now_follows_the_press(admin_client, monkeypatch, stored, pressed):
    """目的: 止まっていた発言を人が「今すぐ送る」で送る時は、入れた時ではなく、押した時の頼み方で動く（中断した回の「再開」と同じ扱い）。
    評価: 「起こさずに」で入れた・ふつうに入れた発言を、逆の頼み方で押して送り、始まった回と Job の印を見る。対象: chat_queue.dispatch_queue_now。根拠: 2027-01-03 の点検。"""
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation, User

    seen, cid = [], f"n{time.time_ns()}"
    _chat_turn(monkeypatch, seen)
    with SessionLocal() as db:
        db.add(Conversation(id=cid, owner_user_id=db.query(User).filter(User.username == "admin").one().id, title="t"))
        db.flush()
        db.add(ChatMessage(id=f"m{cid}", conversation_id=cid, role="assistant", content="", status="stopped", meta_json="{}"))
        db.commit()

    def post(path, quiet, body):
        answer = admin_client.post(f"/api/v1/chat/conversations/{cid}/queue{path}", json=body, headers={**CSRF_HEADERS, **({prefs.NO_WAKE_HEADER: "no"} if quiet else {})})
        assert answer.status_code in (200, 201), answer.text

    post("", stored, {"content": "待っていた発言", "model": "test", "base_url": "http://127.0.0.1:9/v1", "hold": True})
    post("/dispatch", pressed, {})
    until = time.time() + 20
    while not seen and time.time() < until:
        time.sleep(0.02)
    assert seen == [("待っていた発言", pressed, pressed)]


def test_a_turn_cut_by_a_restart_keeps_its_own_request_not_to_wake(admin_client, monkeypatch, tmp_path):
    """目的: 「起こさずに」と頼んだ会話の回が、再起動の後に自動で続くときも、起こさない。人が押して続けるときは、押した頼みのとおり（Job の手の再開と同じ）。前の版の記録（印が無い）も読める。
    評価: 送る時に書かれる記録を見て、中断した形から再開し、始まった回の印を見る。対象: chat_resume.save_record・_handle・resume_turn。"""
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, JobControl
    from app.workflows import chat_resume

    seen, kept = [], {}
    monkeypatch.setattr(chat_resume, "_root", lambda: tmp_path / "chat_resume")
    _chat_turn(monkeypatch, seen)
    drop = chat_resume.discard
    monkeypatch.setattr(chat_resume, "discard", lambda one: (kept.setdefault(one, chat_resume.load_record(one)), drop(one)))
    saved = {}
    for name, header in (("起こさずに", {prefs.NO_WAKE_HEADER: "no"}), ("ふつう", {})):
        cid = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
        made = admin_client.post(f"/api/v1/chat/conversations/{cid}/send", json={"content": name, "model": "test", "base_url": "http://127.0.0.1:9/v1"}, headers={**CSRF_HEADERS, **header}).json()
        aid, until = made["assistant_message_id"], time.time() + 20
        while (aid not in kept or jobs.get(made["job_id"]).status == "running") and time.time() < until:
            time.sleep(0.02)
        saved[name] = (cid, aid, kept[aid])
    assert [saved[name][2].get("no_wake") for name in saved] == [True, False]

    def cut(name, **change):
        cid, aid, record = saved[name]
        with SessionLocal() as db:
            db.get(ChatMessage, aid).status = "interrupted"
            db.query(JobControl).filter_by(idempotency_key=aid).update({"idempotency_key": None})     # 終わった Job の使い回しをさせない
            db.commit()
        chat_resume.write_json(chat_resume._record_path(aid), {**record, **change}, indent=None)  # noqa: SLF001
        seen.clear()
        return cid, aid

    async def again():
        await chat_resume.resume_after_startup(0)
        while not seen:
            await asyncio.sleep(0.02)

    for name, skip in (("起こさずに", True), ("ふつう", False)):
        cut(name)
        asyncio.run(asyncio.wait_for(again(), 20))
        assert seen == [(name, skip, skip)]
    cid, aid = cut("起こさずに", handled=True)
    assert admin_client.post(f"/api/v1/chat/conversations/{cid}/resume-turn", json={"message_id": aid}, headers=CSRF_HEADERS).status_code == 201
    until = time.time() + 20
    while not seen and time.time() < until:
        time.sleep(0.02)
    assert seen == [("起こさずに", False, False)]


# ---- 画面が見せる値 ----
@pytest.mark.parametrize("power", [OFF, AUTO_WAKE, KEPT, {**AUTO_WAKE, "keep_asleep": True}])
def test_the_switch_shows_what_really_happens(mac, peers, admin_client, want, power):  # noqa: F811
    """目的: 画面の「休んでいたら自動で起こす」は、サーバーの 1 つの値（wake_on）で、人の頼みでも Add-on の頼みでも、実際に起こすかと同じ。切り替えれば、その場で両方変わる。
    評価: 機械ごとの値の組み合わせ × 設定を選ぶ前と後で、見せる値と判断の答えを比べる。選ぶ前は、会話の AI の道（前の版の「自動で起こす」）で見る。"""
    _asleep_pc(peers, power=power)
    for setting in (None, "auto"):
        if setting:
            want(wake=setting)
        for turn in (None, True, False):
            if turn is not None:
                nodes.update("pc", {"power": {"auto_wake": turn, "keep_asleep": not turn}})
            node = nodes.get("pc")
            shown = next(one for one in admin_client.get("/api/v1/inference-nodes").json()["nodes"] if one["id"] == "pc")["wake_on"]
            assert turn is None or shown is turn
            assert {wake.ask(node, who, LLM, by="media" if who == wake.ADDON else "").ok for who in (PERSON, wake.ADDON)} == {shown}, (setting, turn)


def test_every_road_that_shows_a_machine_says_the_same_about_it(mac, peers, admin_client, operator, monkeypatch, want):  # noqa: F811
    """目的: 応答しない機械の様子（言葉・最後に見た時刻・起きるまでの秒）は、どの口でも同じ値。上限と一言もサーバーが作る。設定を変えられない人にも、配り方の口から届く。
    評価: 休ませた記録のある機械を、機械の一覧・配り方・早見表・割り当て・借りる機械・別の機械の口で読み比べる。"""
    from app.addons import at

    _asleep_pc(peers)
    nodes.remember("pc", "wake_seconds", 41)
    nodes.remember("pc", "power_log", [{"at": time.time() + 5, "what": "sleep"}])
    want(wake="auto")
    view = nodes.mood(nodes.view(nodes.get("pc")))
    assert (view["rest"], view["rest_text"], view["wake_s"]) == ("resting", "休んでいます", 41)

    def row(client, path, key):
        return next(one for one in client.get(f"/api/v1/{path}").json()[key] if one["id"] == "pc")

    for shown in (row(admin_client, "inference-nodes", "nodes"), row(admin_client, "models/ai-map", "places"), row(admin_client, "models/usage-placement", "ledger"),
                  row(operator[1], "placement", "machines"), asyncio.run(remote.machine_view(nodes.get("pc")))):
        assert {key: shown[key] for key in view} == view
    with monkeypatch.context() as here:
        here.setattr(remote, "permission", lambda _node: {"state": "approved"})
        shown = asyncio.run(at._look(nodes.get("pc")))  # noqa: SLF001
    assert {key: shown[key] for key in view} == view and shown["state"] == "asleep"
    assert row(operator[1], "placement", "machines")["wake_note"] == "使うと起こします"
    want(wake="ask")
    monkeypatch.setattr(store, "get", lambda kind: store.Setting(mode="fixed", machines=["pc"]) if kind == "run" else store.Setting())
    run = next(one for one in operator[1].get("/api/v1/placement").json()["kinds"] if one["kind"] == "run")
    assert isinstance(run["now"]["ask"], list)                # 聞けば使える機械の id だけ（訳の中身は出さない）
    want(wake="auto")
    nodes.remember("pc", "wake_tries", [{"at": time.time(), "by": ""}] * policy.DAILY_LIMIT)
    assert f"{policy.DAILY_LIMIT} 回起こしたので" in row(operator[1], "placement", "machines")["wake_note"]
    assert operator[1].get("/api/v1/placement/prefs").json()["wake_limit"] == policy.DAILY_LIMIT
    assert "休んでいます" in str(at._away(nodes.get("pc")))  # noqa: SLF001


# ---- 用が済んだ問い ----
@pytest.fixture()
def resting(mac, peers, monkeypatch, want):  # noqa: F811
    """この AONEXIS が休ませた機械。up を真にすると、ひとりでに戻る。"""
    _asleep_pc(peers)
    want(wake="ask")
    state = types.SimpleNamespace(up=False)

    async def alive(*_):
        return state.up

    async def once(*_args, **_more):
        if not state.up:
            raise remote.RemoteError("lender_unreachable", "応答がありません", 503, transient=True)
        return {"fine": True}

    monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: not state.up)
    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(remote, "RETRY_S", 0.02)
    state.ask = lambda owner=7: _patient(owner, once)
    return state


def _patient(owner, once):
    link = remote.Link(nodes.get("pc"))
    link.owner = owner
    return asyncio.create_task(link.patiently("GET", "/x", once=once, say=lambda _said: None))


async def _asked(count=1):
    while len(_questions()) < count:
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("way", ["戻った", "諦めた", "取り消した"])
def test_a_question_is_closed_when_the_request_behind_it_is_over(resting, monkeypatch, way):
    """目的: 待っていた頼みの用が済んだら（機械がひとりでに戻った・待つのを諦めた・取り消した）、その頼みが残した問いを閉じる。済んだ事を 10 分も聞き続けない。
    評価: 問いが出てから、3 つの終わり方で抜け、台帳を見る。対象: remote.Link.patiently・asks.release。根拠: 2027-01-02 の v0.492 の点検。"""
    monkeypatch.setattr(remote, "RECONNECT_S", 0.5 if way == "諦めた" else 30)

    async def go():
        waiting = resting.ask()
        await _asked()
        if way == "戻った":
            resting.up = True
        elif way == "取り消した":
            waiting.cancel()
        return (await asyncio.gather(waiting, return_exceptions=True))[0]

    ended = asyncio.run(asyncio.wait_for(go(), 20))
    assert {"戻った": ended == {"fine": True}, "諦めた": getattr(ended, "code", "") == "lender_lost", "取り消した": isinstance(ended, asyncio.CancelledError)}[way]
    assert _questions() == []


def test_a_question_someone_else_still_needs_stays(resting, monkeypatch):
    """目的: 同じ人の別の頼みが使っている問いは、片方が終わっても残す。断って問いを残した頼み（答えた後に頼み直す）の分は、その頼みの 10 分まで残す。ほかの人の問いにも触らない。
    評価: 2 つの頼みを待たせて片方ずつやめる。待たない頼みが先に聞いた問いを、待つ頼みが使って終わる。対象: asks._add・release。"""
    monkeypatch.setattr(remote, "RECONNECT_S", 30)

    async def stop(waiting):
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    async def go():
        first, second, other = resting.ask(), resting.ask(), resting.ask(owner=8)
        await _asked(2)
        await asyncio.sleep(0.3)
        await stop(first)
        assert {one.owner for one in _questions()} == {7, 8}
        await stop(second)
        assert {one.owner for one in _questions()} == {8}
        await stop(other)
        assert _questions() == []
        kept = _ask(owner=7)
        at, clock = kept.at, asks._now  # noqa: SLF001
        third = resting.ask()
        await asyncio.sleep(0.3)
        assert [one.id for one in _questions()] == [kept.id] and kept.at > at
        await stop(third)
        assert [(one.id, one.at) for one in _questions()] == [(kept.id, at)]
        monkeypatch.setattr(asks, "_now", lambda: clock() + asks.EXPIRES_S + 1)
        assert asks.listing(7, manager=True) == []

    asyncio.run(asyncio.wait_for(go(), 20))


def test_a_question_written_after_the_request_ended_is_not_left(resting):
    """目的: 聞く仕事は別のスレッドで動くので、取り消した後に書き終わることがある。その問いも残さない。評価: 先に手放してから聞く。対象: asks.release・_add。"""
    hold = asks.Hold()
    asks.release(hold)
    assert asks.wake(nodes.get("pc"), wake.ask(nodes.get("pc"), PERSON), owner=7, hold=hold) is None and _questions() == []


# ---- 起きなかった回 ----
def test_failed_wakes_are_forgotten_once_the_machine_is_seen_up(mac, peers, monkeypatch, want):  # noqa: F811
    """目的: 起きなかった回で 1 日の回数を使い切らない。人が電源を入れて起きているのを見たら忘れる。見るまでは、同じ回数で止めて、合図を送り続けない。Add-on の 1 日 4 回は忘れない。
    評価: 起きない機械を続けて起こし、起きているのを見せてから、また眠らせる。対象: node_wake._finish・forget_failures。"""
    _asleep_pc(peers, power=AUTO_WAKE)
    sent, real = [], nodes.normalize_power
    monkeypatch.setattr(node_wake, "_send_udp", lambda *args: sent.append(args))
    monkeypatch.setattr(nodes, "normalize_power", lambda *args: {**real(*args), "wake_timeout_s": 0.1})
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.02)
    monkeypatch.setattr(node_wake, "FAIL_BACKOFF_S", (0.0,))
    monkeypatch.setattr(node_ops, "_alert", lambda *_, **__: None)
    want(wake="auto")

    def codes():
        return {wake.ask(nodes.get("pc"), who, way).code for who, way in ((PERSON, LLM), (PERSON, WORK), (BOOKED, BORROW))}

    for n in range(policy.DAILY_LIMIT):
        assert codes() == {""}, n
        asyncio.run(node_wake.wake(nodes.get("pc"), by="media"))
    assert wake.facts(nodes.get("pc")).count == 0 and codes() == {"missed"}
    state = nodes.state("pc")
    state.healthy, state.answered_at, state.busy = True, time.time(), False
    node_ops._note_up()  # noqa: SLF001
    state.healthy = False
    assert codes() == {""} and wake.ask(nodes.get("pc"), wake.ADDON, wake.WANT, by="media").code == "addon"
    node_wake.reset()


# ---- 予約で始まった仕事 ----
def _runner(quiet, seen):
    async def run(_job):
        seen.append((quiet, node_router.work_for()))
    return run


def test_a_booked_job_is_still_booked_after_a_restart(monkeypatch, tmp_path):
    """目的: 予約で始まった Job が再起動で止まり、続きから始まっても、人の頼みに変わらない。人が頼んだ Job の続きは、人の頼みのまま。評価: 再開の記録を書いて読み直し、続きの Job の中で見える印を比べる。対象: jobs._write_resume_file・resume_after_startup。"""
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import Job as JobRow

    seen, made = [], []
    monkeypatch.setattr(jobs, "_resume_dir", lambda: tmp_path)
    monkeypatch.setitem(jobs._resumable_kinds, "test.booked", types.SimpleNamespace(  # noqa: SLF001
        factory=lambda params: _runner(params["quiet"], seen), title=lambda _params: "続き", cleanup=None, keep_partial=False))

    async def first():
        gate = asyncio.Event()

        async def wait(_job):
            await gate.wait()

        for quiet in (True, False):
            token = node_router.unattended() if quiet else None
            made.append(jobs.create("test.booked", "予約", wait, resume={"quiet": quiet}))
            if token is not None:
                token.var.reset(token)
        kept = {path.name: path.read_text() for path in tmp_path.glob("*.json")}
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(*(job.task for job in made if job.task is not None))
        return kept

    kept = asyncio.run(asyncio.wait_for(first(), 20))
    with SessionLocal() as db:                       # 途中で止まった形に戻す
        for job in made:
            db.get(JobRow, job.id).status = "interrupted"
        db.commit()
    for name, text in kept.items():
        (tmp_path / name).write_text(text)

    async def again():
        await jobs.resume_after_startup()
        while len(seen) < 2:
            await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(again(), 20))
    assert sorted(seen) == [(False, PERSON), (True, BOOKED)]


def test_a_job_keeps_its_own_request_not_to_wake(monkeypatch, tmp_path):
    """目的: 「起こさずに」は、そう頼んだ Job だけに効く。順番を待っても、再起動の後の続きでも変わらず、前に終わった Job の物が移らない。
    評価: 1 つずつしか動かない設定で、起こさずに・ふつうを交互に作り、Job の中で見える設定を比べる。止めて続きから始めた Job でも比べる。対象: jobs._run_job・_write_resume_file・resume_after_startup。
    根拠: 2027-01-02 の別のチームの点検（順番を待った Job が、前に終わった Job の頼み方で動いた）。"""
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import Job as JobRow
    from app.placement import prefs

    seen, made, kept = {}, [], {}
    monkeypatch.setattr(jobs, "MAX_CONCURRENT", 1)
    monkeypatch.setattr(jobs, "_resume_dir", lambda: tmp_path)

    def saw(name):
        async def run(_job):
            seen[name] = prefs.wanted() == prefs.SKIP
        return run

    monkeypatch.setitem(jobs._resumable_kinds, "test.skip", types.SimpleNamespace(  # noqa: SLF001
        factory=lambda params: saw(f"続き{params['n']}"), title=lambda _params: "続き", cleanup=None, keep_partial=False))

    async def first():
        gate = asyncio.Event()

        async def wait(_job):
            await gate.wait()

        for n, skip in enumerate((True, False, True, False)):
            token = prefs._skip.set(skip)  # noqa: SLF001
            try:
                made.append(jobs.create("test.skip", "頼み", saw(f"{n}") if n else wait, resume={"n": n}))
            finally:
                prefs._skip.reset(token)  # noqa: SLF001
        kept.update({path.name: path.read_text() for path in tmp_path.glob("*.json")})
        await asyncio.sleep(0)
        gate.set()
        while len(seen) < 3:
            await asyncio.sleep(0.01)
        await asyncio.gather(*(job.task for job in made if job.task is not None))

    async def again():
        await jobs.resume_after_startup()
        while len(seen) < 7:
            await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(first(), 20))
    with SessionLocal() as db:                       # 途中で止まった形に戻す
        for job in made:
            db.get(JobRow, job.id).status = "interrupted"
        db.commit()
    for name, text in kept.items():
        (tmp_path / name).write_text(text)
    asyncio.run(asyncio.wait_for(again(), 20))
    assert seen == {"1": False, "2": True, "3": False, "続き0": True, "続き1": False, "続き2": True, "続き3": False}


def test_a_booked_workflow_stays_booked_after_a_pause(monkeypatch):
    """目的: 予約で始まったワークフローが、承認待ち・再起動をはさんで続きから動いても、人の頼みに変わらない。サブフロー（きっかけは subflow）も同じ。古い記録は、きっかけから分かる。
    評価: 一時停止の記録を作って続きを始め、実行に渡る印を見る。対象: engine._resume_pause。"""
    from app.database import SessionLocal
    from app.models import Workflow, WorkflowExecution, WorkflowPause, utcnow
    from app.workflows import engine

    got = []

    async def launch(_execution, _workflow, _nodes, _edges, context, **_):
        got.append(context["__unattended__"])

    monkeypatch.setattr(engine, "_launch_execution", launch)
    definition = json.dumps({"nodes": [{"id": "start", "type": "trigger.manual", "config": {}}], "edges": []})
    for trigger, saved, quiet in (("schedule", {}, True), ("subflow", {"__unattended__": True}, True), ("manual", {"__unattended__": False}, False), ("manual", {}, False)):
        with SessionLocal() as db:
            flow = Workflow(name=f"w{time.time_ns()}", definition_json=definition)
            db.add(flow)
            db.flush()
            run = WorkflowExecution(workflow_id=flow.id, status="WAITING", trigger_type=trigger, definition_snapshot_json=definition, context_json=json.dumps(saved))
            db.add(run)
            db.flush()
            pause = WorkflowPause(execution_id=run.id, node_id="start", pause_type="approval", status="APPROVED", expires_at=utcnow())
            db.add(pause)
            db.commit()
            ids = (pause.id, run.id, flow.id)
        asyncio.run(engine._resume_pause(ids[0]))  # noqa: SLF001
        assert got[-1] is quiet, trigger
        with SessionLocal() as db:
            for model, one in zip((WorkflowPause, WorkflowExecution, Workflow), ids):
                db.delete(db.get(model, one))
                db.commit()


def test_a_key_made_in_a_booked_run_keeps_that_nobody_waits(monkeypatch):
    """目的: 予約の中で始めたエージェントとチームは、別のプロセスから鍵で呼んでも、人の頼みに変わらない。人が頼み直したチームは、人の頼みに戻る。
    評価: 予約の中と外で鍵を作り、鍵で呼んだ時に見える印を見る。更新した鍵にも残る。対象: agent_mcp._attend・teams.asked_now。"""
    from app.addons import agent_mcp, tokens
    from app.commander import teams

    def read(token):
        return tokens.verify(token, addon_id="control-deck", kind="agent-mcp", max_ttl_seconds=agent_mcp.MCP_TOKEN_TTL_SECONDS)

    def seen(claims):
        token = node_router._background.set(False)  # noqa: SLF001
        try:
            agent_mcp._attend(claims)  # noqa: SLF001
            return node_router.work_for()
        finally:
            token.var.reset(token)

    team = {"id": "t0000abcd"}
    monkeypatch.setattr(teams, "load_all", lambda: [team])
    worker = read(agent_mcp.issue_worker_token(1, team["id"], 1))
    assert seen(read(agent_mcp.issue_opencode_token(1, "job1"))) == seen(worker) == PERSON
    token = node_router.unattended()
    booked = read(agent_mcp.issue_opencode_token(1, "job1"))
    teams.asked_now(team)
    renewed = read(agent_mcp._renewed_token({**booked, "exp": int(time.time()) + 5}))  # noqa: SLF001
    token.var.reset(token)
    assert seen(booked) == seen(renewed) == seen(worker) == BOOKED
    teams.asked_now(team)
    assert seen(worker) == PERSON


def _opencode(booked, **more):
    """OpenCode に渡す設定のうち、AI への頼みに付ける見出し。本物の作り方で作り、読んだら捨てる。"""
    from app.integrations.opencode import provider

    token = node_router._background.set(booked)  # noqa: SLF001
    try:
        config = provider._runtime_config("wf-booked", gateway.base_url(), "pc-main", **more)  # noqa: SLF001
    finally:
        token.var.reset(token)
    try:
        text = next(path for path in config.rglob("opencode*.json")).read_text()
    finally:
        provider._discard_runtime_config("v2", config)  # noqa: SLF001

    def find(value):
        if isinstance(value, dict):
            if gateway.CLIENT_HEADER in value:
                return value
            value = list(value.values())
        return next((found for one in value if (found := find(one))), None) if isinstance(value, list) else None

    return {key: str(value) for key, value in find(json.loads(text)).items()}


@pytest.mark.parametrize(("booked", "setting", "games", "power", "woken", "asked"), [
    (True, "auto", True, OFF, 0, 0), (True, "ask", True, OFF, 0, 0),                # 予約は、訳があってもゲームをする機械を起こさない。見ている人がいないので、聞きもしない
    (True, "auto", False, OFF, 1, 0), (True, "ask", False, OFF, 1, 0), (True, "never", False, KEPT, 1, 0),      # 推論の機械は起こす（予約のコマンドと同じ）
    (False, "auto", True, OFF, 1, 0), (False, "ask", True, OFF, 0, 1), (False, "never", False, OFF, 0, 0),       # 人が頼んだ OpenCode は今のまま
    (True, None, False, AUTO_WAKE, 1, 0), (True, None, False, OFF, 0, 0),           # 設定を選ぶ前は、前の版のとおり
])
def test_opencode_in_a_booked_run_is_a_booking(mac, peers, admin_client, monkeypatch, want, booked, setting, games, power, woken, asked):  # noqa: F811
    """目的: 予約のワークフローの中の OpenCode が送る AI の頼みも「予約」と数え、ゲームをする機械を起こさない。人が画面から頼んだ OpenCode は、人の頼みのまま。
    評価: 予約の中と外で作った OpenCode の設定の見出しで、本物のゲートウェイへ頼み、起こした数と問いを見る。
    対象: provider._runtime_config・node_router.mark_background・asker。根拠: 2027-01-02 の v0.492 の点検（文書の「予約では起こさない」と食い違っていた）。"""
    _asleep_pc(peers, games=games, power=power)
    if setting:
        want(wake=setting)
    woke = _waker(monkeypatch, None)
    _send(admin_client, _opencode(booked))
    assert (len(woke), len(_questions())) == (woken, asked)


def test_a_booked_opencode_never_rouses_a_gaming_machine_behind_the_scenes(mac, peers, monkeypatch, want):  # noqa: F811
    """目的: この機械で足りない重い仕事が裏で起こす機械も、予約の中の OpenCode ならゲームをする機械を選ばない（人の頼みなら、要る訳があれば選ぶ）。対象: auto_spread._asleep。"""
    from app.models_mgmt import auto_spread

    _asleep_pc(peers, games=True)
    want(wake="auto")
    monkeypatch.setattr(auto_spread, "_need", lambda _payload: "収まるモデルが、ほかにありません")
    found = {}
    for booked in (False, True):
        headers = {key: value for key, value in _opencode(booked).items()}
        token = node_router._booked.set(False)  # noqa: SLF001
        try:
            node_router.mark_background(types.SimpleNamespace(headers=headers), "opencode")
            found[booked] = auto_spread._asleep({"model": "auto", "messages": []}, "opencode")  # noqa: SLF001
        finally:
            token.var.reset(token)
    assert found[False][0]["id"] == "pc" and found[False][1].ok and found[True] is None


def test_the_booked_mark_cannot_be_made_up_and_never_sticks_to_a_shared_server(mac, peers, admin_client, monkeypatch, want):  # noqa: F811
    """目的: 予約の印は「起こさない」でも止まらないので、外の呼び手が書いた物は受けない。会話のサーバーは人の頼みと使い回すので、印を付けない。起動し直しても印は生きる。箱の中継は印を通す。
    評価: 作り物・別の用途の鍵の印で頼む。会話の設定を予約の中で作る。対象: node_router.booked_header・_booking。"""
    from app.addons import agent_mcp
    from app.maintenance import sandbox_gateway

    _asleep_pc(peers, games=False)
    want(wake="never")
    woke = _waker(monkeypatch, None)
    real = _opencode(True)
    name = next(key for key in real if key.lower() == node_router.BOOKED_HEADER.lower())
    assert name.lower() in sandbox_gateway.FORWARD_REQUEST_HEADERS
    for fake in ("1", "yes", real[name][:-4] + "AAAA", agent_mcp.issue_opencode_token(1, "job1")):
        _send(admin_client, {**real, name: fake})
    assert woke == []
    assert name not in _opencode(True, chat_server=True) and name not in _opencode(False)
    monkeypatch.setattr(node_router, "_TURN_KEY", b"another start")
    _send(admin_client, real)
    assert len(woke) == 1


@pytest.mark.parametrize(("days", "woken"), [(0, 1), (2.9, 1), (3.1, 0), (400, 0)])
def test_the_booked_mark_lasts_for_days_and_then_wakes_nothing(mac, peers, admin_client, monkeypatch, want, days, woken):  # noqa: F811
    """目的: 予約の印は、何日も動く予約の途中では切れない。期限を過ぎた印は、人の頼みにも予約にも戻さず、人の待っていない仕事として、何も起こさず、聞きもしない。どの実行の物かが印で分かる。
    評価: 印を作った時刻をずらし、本物のゲートウェイへ頼んで、起こした数と問いを見る（人の頼みなら起こすか聞く設定で）。対象: node_router.booked_header・mark_background。根拠: 2027-01-03 の点検。"""
    from app.addons import tokens

    _asleep_pc(peers, games=False)
    want(wake="auto")
    woke, clock = _waker(monkeypatch, None), time.time
    with monkeypatch.context() as patch:
        patch.setattr(tokens.time, "time", lambda: clock() - days * 86400)
        headers = _opencode(True)
    mark = next(value for key, value in headers.items() if key.lower() == node_router.BOOKED_HEADER.lower())
    claims = tokens.verify(mark, addon_id="control-deck", kind="booked", max_ttl_seconds=tokens.BOOKED_TOKEN_TTL_SECONDS, allow_expired=True)
    assert claims["sub"] == "wf-booked" and claims["exp"] - claims["iat"] == tokens.BOOKED_TOKEN_TTL_SECONDS
    _send(admin_client, headers)
    assert (len(woke), len(_questions())) == (woken, 0)


def test_whether_a_machine_may_be_woken_depends_on_who_asked(mac, peers, want):  # noqa: F811
    """目的: 行き先の見込みと一覧も、だれの頼みかで答えを変える。人なら、訳のあるゲームをする機械と推論の機械を起こせる。予約なら、ゲームをする機械は起こさない。「起こさない」では、予約だけが推論の機械を起こせる。
    評価: 受けている依頼の印だけを変えて、同じ機械について聞く。対象: node_router.may_wake。根拠: 2027-01-03 の点検（人と予約を取り違えても、試験が落ちなかった）。"""
    _asleep_pc(peers)

    def ask(booked, games, setting):
        nodes.remember("pc", "games", games)
        want(wake=setting)
        token = node_router._booked.set(booked)  # noqa: SLF001
        try:
            return node_router.may_wake(nodes.get("pc"), "pc-main", need=wake.CHOSEN)
        finally:
            token.var.reset(token)

    assert [ask(booked, True, "auto") for booked in (False, True)] == [True, False]
    assert [ask(booked, False, "auto") for booked in (False, True)] == [True, True]
    assert [ask(booked, False, "never") for booked in (False, True)] == [False, True]


def test_a_booking_wakes_a_machine_nobody_has_looked_at_yet(mac, peers, monkeypatch, want):  # noqa: F811
    """目的: 予約と控えの写しは、ゲームをする機械かをまだ確かめていない機械でも止まらない（利用者が決めた仕事。前の版のとおり）。"""
    _asleep_pc(peers, games=None)
    woke = []

    async def up(node, **_):
        woke.append(node["id"])
        return {"ok": True, "error": "", "waited_s": 1.0}

    monkeypatch.setattr(node_wake, "wake", up)
    rows = [machine(os="mac"), machine("pc", **{**ASLEEP, "facts": {"games": None}})]
    for setting in (None, "auto", "ask", "never"):
        if setting:
            want(wake=setting)
        asyncio.run(remote.rouse(nodes.get("pc"), "応答がありません", lambda _said: None, who=BOOKED))
        assert choose.choose(rows, [choose.Task("t", choose.Needs(os="linux"))], store.Setting(), by=choose.By(BOOKED, setting)).machines == ["pc"]
    assert len(woke) == 4
