"""6 桁で AONEXIS どうしをつなぐ、つながせる側（docs/connect-machines.md）。

目的: 鍵の無い相手に開く 2 つの口（/link/info・/link/pair）が、番号と鍵の見えない道から、正しい番号を 1 回だけ受け、
  この相手だけの鍵と許可を渡し、許可を取り消せば鍵も使えなくなること。相手が登録を終えなければ、許可も鍵も残らないこと。
評価: 平文の LAN・偽の見出し・番号違い・使い回し・期限切れ・連打・管理者でない人・無効になった管理者を、どれも断る。番号・鍵・秘密の値は
  監査と記録のファイルに現れない。uvicorn と同じ ProxyHeadersMiddleware で包んだ本体へ、接続元の住所を決めて送る。
対象: feature:inference-nodes, file:backend/app/link/offer.py, file:backend/app/link/router.py, file:backend/app/security/permits.py,
  file:backend/app/addons/lending.py, api:GET /api/v1/link/info, api:POST /api/v1/link/pair, api:GET /api/v1/link/window,
  api:POST /api/v1/link/window, api:DELETE /api/v1/link/window, api:PUT /api/v1/llm/v1/lend/borrowers/me, api:DELETE /api/v1/llm/v1/lend/borrowers/me
根拠: 2026-12-28 利用者「2 台を結ぶ最初の一歩が難しい」。相手の画面で「つなぐ」を押し、出た 6 桁を手元に入れるだけにする。
  同じ観点の試験は無い（test_node_pair は代理との 6 桁、test_addon_lending は頼んでから許可する形）。
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app.addons import lending
from app.security.permits import digest
from tests.conftest import CSRF_HEADERS, only_in
from tests.test_addon_lending import ADMIN, BASE, audits, lender, refused  # noqa: F401  (fixture)

INFO, PAIR, WINDOW = "/api/v1/link/info", "/api/v1/link/pair", "/api/v1/link/window"
TAILNET, LAN, LOOPBACK = "100.64.0.9", "192.168.1.20", "127.0.0.1"
EVERYTHING = {"addons": ["fake-addon", "other-addon"], "teams": True, "work": True, "desk": True, "shell": True, "power": True}


def send(method: str, path: str, *, peer: str = TAILNET, base: str = "http://100.64.0.5:8765", headers: dict | None = None, **kw) -> httpx.Response:
    """接続元の住所を決めて、本体へ 1 回送る（見出しの扱いは uvicorn の既定と同じ）。"""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.main import app

    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1"), client=(peer, 50000))
        async with httpx.AsyncClient(transport=transport, base_url=base) as client:
            return await client.request(method, path, headers={**CSRF_HEADERS, **(headers or {})}, **kw)
    return asyncio.run(go())


@pytest.fixture()
def desk(lender, monkeypatch):  # noqa: F811
    """つながせる側の画面。open() が番号を返す。"""
    from app.link import offer
    from app.power import lent
    from app.security.rate_limit import api_rate_limiter

    monkeypatch.setattr(lent.host, "lan_ports", dict, raising=False)                      # この機械の電源の道具は呼ばない
    lender.open_window = lambda **chosen: lender.client.post(WINDOW, json=chosen or EVERYTHING, headers=CSRF_HEADERS).json()["code"]
    lender.window = lambda: lender.client.get(WINDOW).json()
    offer.close_window()
    api_rate_limiter.clear()
    yield lender
    offer.close_window()
    api_rate_limiter.clear()


def pair(code: str, *, name: str = "司令塔", instance: str = "mac-1", **how) -> httpx.Response:
    return send("POST", PAIR, json={"code": code, "name": name, "instance_id": instance}, **how)


def me(given: dict, method: str = "GET", path: str = "/borrowers/me", **kw) -> httpx.Response:
    return send(method, BASE + path, headers={"Authorization": f"Bearer {given['api_key']}", "X-Control-Deck-Lend": given["secret"]}, **kw)


def confirm(given: dict, *before: dict, side: str = "borrower") -> httpx.Response:
    """確定の知らせ。before は、持っている前の許可（つなぎ直しなら、知っている印を付ける）。"""
    return me(given, "PUT", json={"known": [lending.proof(digest(old["secret"]), given["secret"], side) for old in before]})


def linked(desk, *before: dict, **how) -> dict:
    given = pair(desk.open_window(), **how).json()
    assert confirm(given, *before).status_code == 200
    return given


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10 ** 6:06d}"


def test_the_number_shown_here_connects_the_other_machine_once(desk):
    """番号を出す → 相手が入れる → 登録を終えたと言ってくる、で初めてつながる。渡した物で、貸し借りの口がそのまま使える。"""
    from app.addons import remote
    from app.link import offer

    assert send("GET", INFO).json() | {"name": "", "version": ""} == {"schema": "aonexis-link/1", "name": "", "version": "", "os": send("GET", INFO).json()["os"],
                                                                         "instance": offer.instance_of(remote._instance_id()), "open": False}
    assert remote._instance_id() not in send("GET", INFO).text                             # 許可の行に使う値そのものは、つなぐ前には出さない
    code = desk.open_window()
    assert len(code) == 6 and code.isdigit()
    assert send("GET", INFO).json()["open"] is True and code not in send("GET", INFO).text
    shown = desk.window()
    assert shown["state"] == "open" and shown["code"] == code and 590 < shown["expires_in"] <= 600

    given = pair(code).json()
    assert given["schema"] == "aonexis-link/1" and given["name"] and given["os"] in ("linux", "mac")
    assert given["api_key"] != desk.key and set(given["network"]) >= {"interfaces", "preferred_wake", "wake_issue", "power"}
    assert desk.window() == {"state": "joining", "code": "", "name": "司令塔", "back": "", "expires_in": 0}
    refused(pair(code), 409, "window_closed")                                             # 番号は 1 回きり

    body = me(given, "PUT").json()
    assert (body["state"], sorted(body["addons"]), body["teams"], body["work"], body["desk"], body["power"]) == ("approved", ["fake-addon", "other-addon"], True, True, True, True)
    assert desk.window()["state"] == "linked"
    assert me(given, "PUT").status_code == 200                                             # 答えが途中で消えて、送り直されてもよい
    assert [row["id"] for row in me(given, path="/addons").json()["addons"]] == ["fake-addon", "other-addon"]
    [row] = desk.client.get(ADMIN).json()["borrowers"]
    assert row["name"] == "司令塔" and row["power"] is True and row["owner_ok"]
    listed = send("GET", "/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {given['api_key']}"})
    assert listed.status_code == 200 and listed.json()["object"] == "list"                 # モデルの口も、同じ鍵で使える

    kept = (desk.data / "borrowers.json").read_text() + json.dumps([audits(a) for a in ("link.open", "link.pair", "addon.lend.linked")], ensure_ascii=False)
    assert "司令塔" in kept and not any(value in kept for value in (code, given["api_key"], given["secret"]))


def test_only_the_chosen_things_are_lent(desk):
    given = pair(desk.open_window(addons=["fake-addon"], work=True)).json()
    body = me(given, "PUT").json()
    assert (body["addons"], body["teams"], body["work"], body["desk"], body["power"]) == (["fake-addon"], False, True, False, False)
    refused(desk.client.post(WINDOW, json={"addons": ["nobody"]}, headers=CSRF_HEADERS), 422, "addon_not_found")


@pytest.mark.parametrize("how", [
    {"peer": LAN},                                                                          # 平文の LAN
    {"peer": LAN, "headers": {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"}},       # LAN から、中継のふり
    {"peer": LAN, "headers": {"X-Forwarded-For": TAILNET, "Forwarded": "proto=https", "Host": "localhost"}},
    {"peer": TAILNET, "headers": {"X-Forwarded-For": LAN}},                                 # Tailscale の先に、もう 1 つ中継がある
    {"peer": LOOPBACK, "headers": {"X-Forwarded-For": LAN, "X-Forwarded-Proto": "http"}},   # この機械の中継が、平文で受けた物
    {"peer": LOOPBACK, "headers": {"X-Forwarded-For": TAILNET}},                            # 中継の言う住所は、相手が書ける
    {"peer": LOOPBACK, "base": "http://evil.example:8765"},                                 # 名前の向き先を替えた頁
])
def test_a_path_where_the_number_can_be_seen_is_refused(desk, how):
    """落ちるべき道では、正しい番号でも、名前を聞くだけでも断る。番号は減らず、窓も開いたまま。"""
    code = desk.open_window()
    refused(send("GET", INFO, **how), 403, "link_insecure")
    refused(pair(code, **how), 403, "link_insecure")
    assert desk.window()["state"] == "open" and not desk.client.get(ADMIN).json()["borrowers"]


@pytest.mark.parametrize("how", [
    {"peer": TAILNET}, {"peer": "fd7a:115c:a1e0::9"},
    {"peer": LOOPBACK, "base": "http://127.0.0.1:8765"},
    {"peer": LAN, "base": "https://pc.example"},                                            # uvicorn 自身の TLS
    {"peer": LOOPBACK, "base": "http://pc.example", "headers": {"X-Forwarded-For": LAN, "X-Forwarded-Proto": "https"}},     # この機械の中継の https
])
def test_a_private_path_is_accepted(desk, how):
    assert pair(desk.open_window(), **how).status_code == 200


def test_five_wrong_numbers_close_the_window(desk):
    code = desk.open_window()
    for _ in range(5):
        assert "番号" in refused(pair(wrong(code)), 403, "bad_code")["message"]
    refused(pair(code), 409, "window_closed")
    assert desk.window() == {"state": "wrong", "code": "", "name": "", "back": "", "expires_in": 0}
    assert [row[1] for row in audits("link.pair")[-5:]] == ["denied"] * 5
    assert pair(desk.open_window()).status_code == 200                                      # 押し直せば、また使える


def test_the_window_ends_after_ten_minutes(desk, monkeypatch):
    from app.link import offer

    code, now = desk.open_window(), time.monotonic()
    only_in(monkeypatch, offer, "time", monotonic=lambda: now + 601)
    refused(pair(code), 409, "window_closed")
    assert desk.window()["state"] == "expired" and send("GET", INFO).json()["open"] is False
    only_in(monkeypatch, offer, "time", monotonic=lambda: now + 1201)
    assert desk.window()["state"] == "closed"                                           # 済んだ結果は、しばらくしたら出さない


def test_hammering_is_stopped_even_while_the_window_is_closed(desk):
    """窓が閉じていても、同じ相手からの連打は止める。止めている間は、正しい番号でも通さない。監査も増やさない。"""
    before = len(audits("link.pair"))
    codes = [pair("000000").status_code for _ in range(11)]
    assert codes == [409] * 10 + [429]
    code = desk.open_window()
    refused(pair(code), 429, "too_many_tries")
    assert len(audits("link.pair")) == before
    assert pair(code, peer="100.64.0.10").status_code == 200                                # ほかの相手は止めない


def test_the_request_must_have_the_agreed_shape(desk):
    code = desk.open_window()
    for body in ({"code": code}, {"code": "12345", "name": "a", "instance_id": "b"}, {"code": code, "name": "a\nb", "instance_id": "b"},
                 {"code": code, "name": "a", "instance_id": "b", "more": 1}):
        detail = refused(send("POST", PAIR, json=body), 422, "invalid_request")
        assert code not in detail["message"]
    refused(send("POST", PAIR, content=b"x" * 5000), 413, "body_too_large")
    assert desk.window()["state"] == "open"


def test_only_an_administrator_can_show_the_number(desk):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_alerts import _ensure_viewer

    _ensure_viewer()
    viewer = TestClient(app)
    assert viewer.post("/api/v1/auth/login", json={"username": "ro", "password": "viewer-pass-123"}, headers=CSRF_HEADERS).status_code == 200
    for method in ("GET", "POST", "DELETE"):
        response = viewer.request(method, WINDOW, headers=CSRF_HEADERS, **({"json": EVERYTHING} if method == "POST" else {}))
        assert response.status_code == 403, method
        assert send(method, WINDOW, **({"json": EVERYTHING} if method == "POST" else {})).status_code == 401
    from app.link import offer

    code = desk.open_window()
    assert offer.view(-1)["code"] == "" and offer.view(-1)["state"] == "open"               # 番号は、押した本人にだけ見せる
    desk.client.delete(WINDOW, headers=CSRF_HEADERS)
    refused(pair(code), 409, "window_closed")


def test_nothing_remains_when_the_other_side_does_not_finish(desk, monkeypatch):
    """相手が登録を終えたと言ってこなければ、2 分で許可も鍵も消える。やめると言ってくれば、すぐ消える。前からの許可はそのまま。"""
    from app.security import permits

    old = linked(desk)
    given = pair(desk.open_window()).json()
    assert len(desk.client.get(ADMIN).json()["borrowers"]) == 1                             # 途中の物は、一覧に出さない
    now = time.time()
    with monkeypatch.context() as later:
        only_in(later, permits, "time", time=lambda: now + 121)
        assert me(given, "PUT").status_code == 401 and desk.window()["state"] == "failed"
    assert me(old).json()["state"] == "approved"

    given = pair(desk.open_window()).json()
    assert me(given, "DELETE").status_code == 204
    assert me(given).status_code == 401 and desk.window()["state"] == "failed"
    assert me(old).json()["state"] == "approved"


def test_connecting_again_replaces_the_old_permission_and_key(desk):
    old, other = linked(desk), linked(desk, name="別の機械", instance="other-1")
    new = pair(desk.open_window()).json()
    answer = confirm(new, old).json()["known"]                                              # こちらも前の許可を知っていると、相手が確かめられる
    assert answer == [lending.proof(digest(old["secret"]), new["secret"], "lender")]
    assert me(new).status_code == 200 and me(old).status_code == 401 and me(other).status_code == 200
    assert sorted(row["name"] for row in desk.client.get(ADMIN).json()["borrowers"]) == ["別の機械", "司令塔"]


def test_a_machine_that_only_claims_to_be_the_same_does_not_end_the_permission(desk):
    """見分け（instance_id）を名乗るだけの別の機械がつないでも、前の機械の許可は消えない。ほかの相手の印・逆の向きの印でも同じ。"""
    old, other = linked(desk), linked(desk, name="別の機械", instance="other-1")
    assert me(old).status_code == 200 and me(other).status_code == 200                      # 使っている許可（1 度も使われなかった物は、名乗りだけで片づく）
    fake = pair(desk.open_window()).json()
    assert confirm(fake, {"secret": "x" * 43}).json()["known"] == [] and confirm(fake, old, side="lender").json()["known"] == []
    assert me(fake).status_code == 200 and me(old).status_code == 200 and me(other).status_code == 200
    third = pair(desk.open_window(), name="別の名前", instance="new-name").json()              # 見分けが変わっても、前の許可を知っていれば同じ機械
    assert len(confirm(third, other).json()["known"]) == 1 and me(third).status_code == 200 and me(other).status_code == 401
    refused(me(third, "PUT", json={"known": ["あ"]}), 422, "invalid_request")


def test_the_old_permission_lives_until_the_new_one_is_used(desk, monkeypatch):
    """つなぎ直しの確定が届いても、答えが途切れると、相手は前の鍵へ戻る。前の許可は、新しい許可が使われるまで残す。前の許可で始めた物も、それまで止めない。"""
    from app.addons import lending

    stopped: list[str] = []

    async def stop(borrower: str) -> None:
        stopped.append(borrower)

    monkeypatch.setattr(lending, "_revoked", [("desk", stop)])
    old = linked(desk)
    lost = pair(desk.open_window()).json()
    assert confirm(lost, old).json() == confirm(lost, old).json() and lost["borrower_id"] not in stopped               # 確定の送り直しは、使ったことに数えない
    assert me(old).json()["state"] == "approved" and me(old, path="/addons").status_code == 200   # 前の許可を使っても、新しい方を消さない
    assert me(lost, "DELETE").status_code == 204 and me(old).status_code == 200 and desk.window()["state"] == "failed"

    unheard = pair(desk.open_window()).json()                                               # やめる知らせも届かなかった
    assert confirm(unheard, old).status_code == 200
    new = pair(desk.open_window()).json()
    assert confirm(new, old).status_code == 200 and me(old).status_code == 200 and old["borrower_id"] not in stopped
    assert me(new).status_code == 200                                                       # 使い始めた: 前の物は、残りかけた物も含めて片づく
    assert me(old).status_code == me(unheard).status_code == 401 and len(desk.client.get(ADMIN).json()["borrowers"]) == 1
    assert stopped.count(old["borrower_id"]) == 1 and new["borrower_id"] not in stopped


def test_stopping_while_the_other_machine_is_connecting(desk):
    """番号を受け付けた後に「やめる」を押したら、その相手はもうつながれない。押す前に済んでいたら、済んだと見せる。"""
    given = pair(desk.open_window()).json()
    assert desk.window()["state"] == "joining"
    assert desk.client.delete(WINDOW, headers=CSRF_HEADERS).json()["state"] == "closed"
    assert me(given, "PUT").status_code == 401 and me(given).status_code == 401 and desk.client.get(ADMIN).json()["borrowers"] == []

    linked(desk)
    assert desk.client.delete(WINDOW, headers=CSRF_HEADERS).json()["state"] == "linked" and len(desk.client.get(ADMIN).json()["borrowers"]) == 1


def test_revoking_the_permission_also_stops_the_key(desk, monkeypatch):
    from app.models_mgmt import gateway

    given = linked(desk)
    [row] = desk.client.get(ADMIN).json()["borrowers"]
    desk.client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    assert desk.window()["state"] == "closed"                                           # 管理者が自分で取り消したのを、つなぐ失敗とは言わない
    key = {"Authorization": f"Bearer {given['api_key']}"}
    assert me(given).status_code == 401
    for method, path in (("GET", "/models"), ("GET", "/node"), ("POST", "/chat/completions")):
        assert send(method, f"/api/v1/llm/v1{path}", headers=key, **({"json": {}} if method == "POST" else {})).status_code == 401, path
    assert send("GET", "/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {desk.key}"}).status_code == 200      # 共通の鍵は別
    monkeypatch.setattr(gateway, "get_api_key", lambda: None)
    assert me(given).status_code == 401                                                # 共通の鍵を出していない機械でも、取り消しと分かる


@pytest.mark.parametrize("start", "lnA-_")
def test_the_common_key_is_never_taken_for_a_given_one(desk, monkeypatch, start):
    """共通の鍵は「cdk-」と乱数。乱数がどの字で始まっても、相手だけの鍵とみなして断らない（2026-12-28 頭の字で見分けていて、64 回に 1 回は全部を断っていた）。"""
    from app.models_mgmt import gateway

    common = gateway.KEY_PREFIX + start + "x" * 42
    monkeypatch.setattr(gateway, "get_api_key", lambda: common)
    assert send("GET", "/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {common}"}).status_code == 200
    assert linked(desk)["api_key"].endswith(".link")


def test_asking_again_keeps_the_key_that_was_given(desk):
    """6 桁でつないだ機械が、許可だけを頼み直しても（今ある「借りたい」）、渡してある鍵は使えるまま。"""
    given = linked(desk)
    asked = me(given, "POST", "/borrowers", json={"name": "司令塔", "instance_id": "mac-1"}).json()
    desk.client.post(f"{ADMIN}/{asked['borrower_id']}/approve", json={"addons": ["fake-addon"]}, headers=CSRF_HEADERS)
    assert me({**given, "secret": asked["secret"]}).json()["addons"] == ["fake-addon"]
    refused(me(given), 403, "lend_not_approved")


def test_the_key_stops_when_the_administrator_is_gone(desk, monkeypatch):
    from app.addons import lending
    from app.link import offer

    given, code = linked(desk), desk.open_window()
    monkeypatch.setattr(lending, "manager", lambda user_id: set())
    monkeypatch.setattr(offer, "manager", lambda user_id: set())
    chat = send("POST", "/api/v1/llm/v1/chat/completions", json={}, headers={"Authorization": f"Bearer {given['api_key']}"})
    assert chat.status_code == 403 and "管理者" in chat.json()["detail"]
    refused(me(given, path="/addons"), 403, "lend_owner_unavailable")
    refused(pair(code), 409, "window_closed")


def test_this_machine_itself_is_refused(desk):
    from app.addons import remote

    refused(pair(desk.open_window(), instance=remote._instance_id()), 409, "same_machine")


# ---------------------------------------------------------------- 電源を任せる
@pytest.fixture()
def switch(desk, monkeypatch):
    """OS の答えと、頼んだ操作だけを差し替える（本当の電源には触れない）。"""
    from app.models_mgmt import node_status
    from app.power import lent

    desk.able, desk.using, desk.done = {"can_suspend": "yes", "can_poweroff": "challenge"}, [], []
    monkeypatch.setattr(lent.host, "power_abilities", lambda: desk.able, raising=False)
    monkeypatch.setattr(lent.host, "power", lambda action, immediate=False: (desk.done.append(action), (True, ""))[1], raising=False)
    only_in(monkeypatch, lent, "time", sleep=lambda _s: None)
    monkeypatch.setattr(node_status, "in_use", lambda: list(desk.using))
    monkeypatch.setattr(node_status, "taken", lambda: [])          # 同じプロセスで先に流した試験の、残った仕事を見ない（見る試験は、自分で差し替える）
    return desk


def stop(given: dict, action: str = "suspend") -> httpx.Response:
    return me(given, "POST", "/power", json={"action": action})


def test_the_machine_sleeps_only_when_lent_allowed_and_unused(switch):
    given = linked(switch)
    switch.using = ["Job を実行中 1 件"]
    assert refused(stop(given), 409, "in_use")["reasons"] == ["Job を実行中 1 件"] and switch.done == []
    switch.using = []
    assert "challenge" in refused(stop(given, "poweroff"), 409, "power_not_allowed")["message"] and switch.done == []
    refused(stop(given, "reboot"), 422, "invalid_request")
    assert stop(given).status_code == 202 and switch.done == ["suspend"]
    switch.able["can_poweroff"] = "yes"
    assert stop(given, "poweroff").status_code == 202 and switch.done == ["suspend", "shutdown"]
    assert [(row[1], row[2]["power"]) for row in audits("power.lend")[-2:]] == [("success", "suspend"), ("success", "poweroff")]

    unlent = pair(switch.open_window(addons=["fake-addon"]), instance="mac-2").json()
    refused(stop(unlent), 403, "power_not_lent")
    assert len(switch.done) == 2


@pytest.mark.parametrize("late", [False, True])
def test_a_machine_taken_into_use_after_it_said_yes_does_not_sleep(switch, monkeypatch, late):
    """目的: 眠る頼みを受けてから実際に眠るまでの間に仕事が届いたら、眠らずに、その頼みをやめたと知らせる。失敗とは数えない。
    評価: 受けた後の 1 秒の待ちの間に使い始める・全部の理由を見ている間に届く（late）、の 2 つ。次に使っていない時の頼みでは眠る。
    対象: file:backend/app/power/lent.py（run・stayed）, file:backend/app/models_mgmt/node_status.py（taken）
    根拠: 2027-01-02 の通しの試し。受けて 0.3 秒後に届いた仕事が、受け取られたまま一緒に眠り、終わるまで 213 秒かかった。"""
    from app.models_mgmt import node_status
    from app.power import lent

    given, work = linked(switch), ["任された仕事 1 件"]
    monkeypatch.setattr(lent, "_stayed", "")
    monkeypatch.setattr(node_status, "taken", lambda: work if late else [])
    only_in(monkeypatch, lent, "time", sleep=lambda _s: None if late else switch.using.extend(work))
    first = stop(given)
    assert first.status_code == 202 and switch.done == [] and lent.stayed() == first.json()["ask"] != ""
    assert [(row[1], row[2]["power"]) for row in audits("power.lend")[-1:]] == [("canceled", "suspend")]
    switch.using, late = [], False
    monkeypatch.setattr(node_status, "taken", list)
    only_in(monkeypatch, lent, "time", sleep=lambda _s: None)
    second = stop(given)
    assert switch.done == ["suspend"] and lent.stayed() != second.json()["ask"]


def test_a_copy_for_checking_never_touches_the_power(switch, monkeypatch):
    """この Mac で並べて動かす検証用の本体（CONTROL_DECK_ISOLATED=1）は、頼まれても機械を止めない。"""
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")
    switch.able["can_poweroff"] = "yes"
    given = linked(switch)
    refused(stop(given), 409, "power_not_allowed")
    refused(stop(given, "poweroff"), 409, "power_not_allowed")
    assert switch.done == []


def test_the_values_needed_to_wake_it_are_handed_over(monkeypatch):
    """有線でつながっている口の MAC と broadcast を渡し、受け手（node_pair）がそのまま Wake-on-LAN の設定にできる。Wi-Fi は、起こせない理由と一緒に渡す。"""
    import socket
    from types import SimpleNamespace as N

    import psutil

    from app.models_mgmt import node_pair
    from app.platforms.base import LanPort
    from app.power import lent

    def nic(mac, ip=None, broadcast=None):
        return [N(family=psutil.AF_LINK, address=mac, broadcast=None), *([N(family=socket.AF_INET, address=ip, broadcast=broadcast)] if ip else [])]

    monkeypatch.setattr(lent.host, "power_abilities", lambda: {"can_suspend": "yes", "can_poweroff": "no"}, raising=False)
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {"wlan0": nic("AA:AA:AA:AA:AA:01", "192.168.1.7", "192.168.1.255"),
                                                         "eth1": nic("AA:AA:AA:AA:AA:02"), "eth0": nic("AA:AA:AA:AA:AA:03", "192.168.1.8", "192.168.1.255")})
    for ports, wake, issue in (({"eth0": "", "eth1": ""}, "eth0", ""), ({"eth0": "wakeup_disabled", "eth1": ""}, "", "wakeup_disabled"),
                               ({"eth1": ""}, "", "no_carrier"), ({"wlan0": "wifi_only", "eth1": ""}, "", "wifi_only"),
                               ({"wlan0": "wifi_only", "eth0": ""}, "eth0", ""), ({}, "", "no_interface")):
        monkeypatch.setattr(lent.host, "lan_ports", lambda ports=ports: {name: LanPort("", why, name != "eth1") for name, why in ports.items()}, raising=False)
        read = node_pair.sanitize_network(lent.network())
        assert (read["preferred_wake"] or {}).get("interface", "") == wake and read["wake_reason"] == issue, ports
        if wake:
            assert read["preferred_wake"] == {"interface": "eth0", "mac": "aa:aa:aa:aa:aa:03", "broadcast": "192.168.1.255"}
        assert issue in ("", *node_pair.WAKE_REASONS) and read["power"]["can_suspend"] is True and read["power"]["can_poweroff"] is False


def test_linux_reports_its_ports_and_what_logind_allows(monkeypatch, tmp_path):
    from app.platforms import linux

    for name, wakeup in (("eth0", "enabled"), ("eth1", "disabled"), ("eth2", None), ("wlan0", "enabled"), ("docker0", None)):
        (tmp_path / name).mkdir()
        if name != "docker0":
            (tmp_path / name / "device/power").mkdir(parents=True)
        if wakeup:
            (tmp_path / name / "device/power/wakeup").write_text(f"{wakeup}\n")
    (tmp_path / "wlan0/wireless").mkdir()
    (tmp_path / "eth0/carrier").write_text("1\n")
    (tmp_path / "eth1/carrier").write_text("0\n")
    monkeypatch.setattr(linux, "NET_CLASS", tmp_path)
    machine, asked = linux.LinuxPlatform(), []
    assert machine.lan_ports() == {"eth0": ("", "", True), "eth1": ("", "wakeup_disabled", False), "eth2": ("", "unknown", False), "wlan0": ("", "wifi_only", False)}
    monkeypatch.setattr(machine, "_read", lambda argv: (asked.append(argv[-1]), {"CanSuspend": 's "yes"\n', "CanPowerOff": 's "challenge"\n'}[argv[-1]])[1])
    assert machine.power_abilities() == {"can_suspend": "yes", "can_poweroff": "challenge"}
    monkeypatch.setattr(machine, "_read", lambda argv: "")                                   # systemd の無い機械
    assert machine.power_abilities() == {"can_suspend": "unknown", "can_poweroff": "unknown"}
    monkeypatch.setattr(machine, "_ran", lambda argv, timeout: (asked.append(argv), (True, ""))[1])
    machine.power("suspend"), machine.power("shutdown"), machine.power("reboot")
    assert asked[-3:] == [["systemctl", "suspend"], ["systemctl", "poweroff"], ["systemctl", "reboot"]]




def test_a_mac_reports_its_ports_with_the_real_addresses(monkeypatch):
    """macOS は常駐のプログラムに MAC を 02:00:00:00:00:00 と隠して返すので、networksetup の答えを使う（2027-01-02 本番の Mac で確かめた）。"""
    from types import SimpleNamespace as N

    import psutil

    from app.power import lent
    from app.platforms import macos

    listed = "\nHardware Port: Ethernet\nDevice: en0\nEthernet Address: AA:AA:AA:AA:AA:01\n\nHardware Port: Wi-Fi\nDevice: en1\nEthernet Address: aa:aa:aa:aa:aa:02\n"
    links = "en0: flags=8863<UP,RUNNING> mtu 1500\n\tether 02:00:00:00:00:00\n\tstatus: active\nen1: flags=8863<UP,RUNNING> mtu 1500\n\tstatus: inactive\n"
    answers, ran = {"-a": links, "-listallhardwareports": listed, "-g": " womp                 1\n"}, []
    monkeypatch.setattr(macos, "_run", lambda *argv, timeout=5.0: (ran.append(argv), (0, answers.get(argv[1], "")))[1])
    machine = macos.MacPlatform()
    assert machine.lan_ports() == {"en0": ("AA:AA:AA:AA:AA:01", "", True), "en1": ("aa:aa:aa:aa:aa:02", "wifi_only", False)}
    import socket

    monkeypatch.setattr(lent, "host", machine)
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {name: [N(family=psutil.AF_LINK, address="02:00:00:00:00:00", broadcast=None),
                                                                N(family=socket.AF_INET, address="192.168.1.9", broadcast="192.168.1.255")] for name in ("en0", "en1")})
    told = lent.network()
    assert told["preferred_wake"] == {"interface": "en0", "mac": "aa:aa:aa:aa:aa:01", "broadcast": "192.168.1.255"}
    assert [row["mac"] for row in told["interfaces"]] == ["aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02"]
    answers["-g"] = " womp                 0\n"
    assert machine.lan_ports()["en0"].issue == "wakeup_disabled"
    assert machine.power("suspend") == (True, "") and ran[-1] == ("/usr/bin/pmset", "sleepnow")
