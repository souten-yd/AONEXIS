"""6 桁で 1 回つなぐだけで、逆向き（相手から、この機械）も使えるようにする（docs/connect-machines.md「両方向」）。

目的: 番号をもう 1 度出さなくても、両方の機械が互いを使えること。逆向きが届かなくても、先にできた片道は残り、理由と直し方が出て、半端な許可・鍵・登録がどちらにも残らないこと。
  相手に「この宛先を見て」と頼む口が、好きな宛先を調べる道具にならないこと。片方を取り消しても、もう片方は動くこと。2 台の間で依頼が回り続けないこと。
評価: 手元の側は、約束どおりに答える偽の相手へ本物の通信で頼み、残った許可の行を見る。相手の側は、本体へ本物の要求を送り、出ていった TCP の宛先・登録・監査を見る。
  Tailscale の命令・電源・実機には触れない。2 台の本物どうしは ~/ControlDeck/lend-test/link.py で確かめる。
対象: feature:inference-nodes, file:backend/app/link/back.py, file:backend/app/link/router.py, file:backend/app/link/offer.py, file:backend/app/addons/lending.py,
  api:POST /api/v1/llm/v1/lend/back, api:POST /api/v1/inference-nodes/pair/link
根拠: 2026-12-28 利用者「推論 PC で作ったプロジェクトの開発に、Mac の推論の力を当てたい」。前は片道だけで、逆向きにはもう一度つなぐ操作が要った。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException

from app.addons import lending, remote
from app.link import back, offer
from app.models_mgmt import node_pair, node_router, nodes
from app.security.permits import digest
from tests.conftest import CSRF_HEADERS, only_in
from tests.test_addon_lending import ADMIN, BASE, audits, lender, refused  # noqa: F401  (fixture)
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.test_link_join import API, CODE, KEY, SECRET, Lender, Wire, pc  # noqa: F401  (fixture)
from tests.test_link_offer import desk, me, pair, send  # noqa: F401  (fixture)

MINE = [{"url": "http://100.64.0.9:8765", "address": "100.64.0.9"}]
ONLY_MODELS = {"addons": [], "teams": False, "work": False, "desk": False, "shell": False, "power": False}


# ---------------------------------------------------------------- この機械の宛先
def commands(monkeypatch, status: dict | None, serve: dict | None = None, host: str = "127.0.0.1", port: int = 18766):
    from app.config import get_config

    async def said(*args):
        answer = {("status",): status, ("serve", "status"): serve or {}}[args]
        return ({}, "missing") if answer is None else (answer, "ok")

    monkeypatch.setattr(node_pair, "tailscale", said)
    monkeypatch.setattr(get_config().server, "host", host)
    monkeypatch.setattr(get_config().server, "port", port)
    return asyncio.run(back.own_hosts())


SELF = {"BackendState": "Running", "Self": {"TailscaleIPs": ["100.64.0.9", "fd7a:115c:a1e0::9"], "DNSName": "mac.example.ts.net."}}


def serving(proxy: str, place: str = "mac.example.ts.net:443") -> dict:
    return {"Web": {place: {"Handlers": {"/": {"Proxy": proxy}}}}}


def test_the_addresses_to_tell_are_the_ones_that_reach_this_machine(monkeypatch):
    """`tailscale serve` の https（利用者の Mac の形）が先。外から受ける設定なら住所も。ほかのプログラムへの serve は数えない。無ければ、理由と直し方を言う。"""
    https = {"url": "https://mac.example.ts.net", "address": "100.64.0.9"}
    assert commands(monkeypatch, SELF, serving("http://127.0.0.1:18766")) == ([https], "")
    assert commands(monkeypatch, SELF, serving("http://localhost:18766", "mac.example.ts.net:8443"), host="0.0.0.0")[0] == [
        {**https, "url": "https://mac.example.ts.net:8443"}, {"url": "http://100.64.0.9:18766", "address": "100.64.0.9"}]
    for hosts, why in (commands(monkeypatch, SELF, serving("http://127.0.0.1:3000")), commands(monkeypatch, SELF)):
        assert hosts == [] and "tailscale serve --bg 18766" in why and "もう一度" in why
    for status in (None, {"BackendState": "Stopped", "Self": SELF["Self"]}, {"BackendState": "Running", "Self": {"TailscaleIPs": ["192.168.1.9"]}}):
        hosts, why = commands(monkeypatch, status)
        assert hosts == [] and "Tailscale が動いていません" in why


# ---------------------------------------------------------------- 手元の側
@pytest.fixture()
def both(pc, monkeypatch):  # noqa: F811
    """逆向きも頼む手元。asked に、相手へ渡した物が入る。相手は、確かめた後に登録を終えたと言ってくる（settle）。"""
    async def mine():
        return MINE, ""

    monkeypatch.setattr(back, "own_hosts", mine)
    monkeypatch.setattr(back.lent.host, "lan_ports", dict, raising=False)
    lending.reset_for_tests()
    usual = pc.usual
    pc.settles, pc.back, pc.had = True, (200, {"state": "linked"}), []

    def answer(method, path):
        if (method, path) != ("POST", "/llm/v1/lend/back"):
            return usual(method, path)
        pc.asked = next(body for _, path, body, _ in reversed(pc.seen) if path == "/llm/v1/lend/back")
        if pc.settles:                                                # 本物の相手と同じに、前にもらった許可を知っている印を付ける（join.enter）
            new = pc.asked["secret"]
            asyncio.run(lending.settle(new, [lending.proof(digest(old), new, "borrower") for old in pc.had]))
            pc.had.append(new)
            if pc.back is None or pc.back[0] == 200:                # 登録まで済んだら、新しい許可を 1 度使う
                asyncio.run(lending.hello(pc.asked["secret"]))
        return pc.back

    pc.usual = answer
    pc.press = lambda **things: pc.client.post(f"{API}/pair/link", json={"host": pc.host, "code": CODE, "trust_ack": True, "back": {**ONLY_MODELS, **things}}, headers=CSRF_HEADERS)
    pc.rows = lambda: pc.client.get(ADMIN).json()["borrowers"]
    yield pc
    for row in pc.rows():
        pc.client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    lending.reset_for_tests()


def test_one_press_connects_both_ways(both):
    """1 回の操作で、相手だけの鍵と許可も渡る。初めはモデルだけで、選んだ物だけが足される。鍵・秘密の値は、答えにも監査にも出ない。"""
    response = both.press()
    assert response.status_code == 200 and response.json()["back"] == {"state": "linked", "message": ""} and response.json()["status"] == "up"
    [row] = both.rows()
    assert row["name"] == "推論 PC" and row["addons"] == [] and not any(row[name] for name in lending.PERMITS)
    asked = both.asked
    assert asked["hosts"] == MINE and "instance_id" not in asked and asked["api_key"].endswith(lending.LINK_KEY)
    assert asked["api_key"] not in (KEY, both.given["api_key"]) and lending.key_owner(asked["api_key"])["id"] == row["id"]
    assert next(body for _, path, body, _ in both.seen if path == "/link/pair")["back"] is True
    kept = response.text + json.dumps(audits("inference_node.link_back"), ensure_ascii=False) + (lending._permits._path()).read_text()
    assert not any(value in kept for value in (asked["api_key"], asked["secret"], CODE, SECRET))

    assert both.press(desk=True, work=True).json()["back"]["state"] == "linked"              # つなぎ直しは入れ替え。2 行にならない
    [row] = both.rows()
    assert (row["desk"], row["work"], row["teams"], row["power"]) == (True, True, False, False)
    assert send("GET", "/api/v1/llm/v1/models", headers={"Authorization": f"Bearer {asked['api_key']}"}).status_code == 401      # 前の鍵は使えない


@pytest.mark.parametrize("answer, words", [
    ((502, {"detail": {"code": "back_unreachable", "message": "届きません"}}), "この機械へ届きませんでした"),
    ((409, {"detail": {"code": "back_failed", "message": "登録できるのは 16 台までです"}}), "16 台"),
    ((404, {"detail": "Not Found"}), "古いため"),
    (None, "応答しません"),
    ((200, {"state": "linked"}), "登録できませんでした"),                                       # できたと言うのに、登録を終えていない
])
def test_the_one_way_connection_stays_when_the_other_way_fails(both, answer, words):
    """逆向きだけ失敗しても、つながりはそのまま使える。渡しかけた許可と鍵は消え、遅れて「終えた」と言われても本物にならない。"""
    both.settles, both.back = False, answer
    body = both.press().json()
    assert body["back"]["state"] == "failed" and words in body["back"]["message"], body["back"]
    assert body["effective_trust"] == "home_lan" and body["status"] == "up" and len(nodes.list_nodes()) == 1
    assert both.did("DELETE") == [] and both.rows() == [] and lending._borrowers() == []
    assert lending.key_owner(both.asked["api_key"]) is None and audits("inference_node.link_back")[-1][1] == "failed"
    with pytest.raises(lending.LendError):
        asyncio.run(lending.settle(both.asked["secret"]))


def test_a_lost_answer_does_not_undo_what_the_other_side_finished(both):
    """相手が登録を終えた後で、答えだけが途切れたら、つながったままにする（片方だけが「使える」と思う形を残さない）。"""
    both.back = None
    assert both.press().json()["back"] == {"state": "linked", "message": ""} and len(both.rows()) == 1


def test_turning_it_off_takes_back_what_was_given_before(both):
    """逆向きを切にしてつなぎ直したら、前に許した物を取り消す。ほかの機械への許可は残る。画面には、前もってそう出る（一覧の lent）。"""
    def find():
        return both.client.post(f"{API}/pair/discover", json={"hosts": [both.host]}, headers=CSRF_HEADERS).json()["found"][0]["lent"]

    assert find() is None
    both.press(desk=True)
    assert find() == {**ONLY_MODELS, "desk": True}
    other = lending.link("別の機械", "other-1", [], {}, 1)
    asyncio.run(lending.settle(other[1]))
    off = both.client.post(f"{API}/pair/link", json={"host": both.host, "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS).json()
    assert off["back"] == {"state": "revoked", "message": ""} and [row["name"] for row in both.rows()] == ["別の機械"]
    assert lending.key_owner(both.asked["api_key"]) is None


def test_a_failed_reconnection_does_not_say_the_old_way_is_gone(both):
    """つなぎ直しで逆向きだけ失敗しても、前の許しは残る。「使えません」とは言わない。"""
    both.press(desk=True)
    before = both.asked["api_key"]
    both.settles, both.back = False, (502, {"detail": {"code": "back_unreachable", "message": "届きません"}})
    said = both.press().json()["back"]
    assert said["state"] == "kept" and "届きませんでした" in said["message"]
    [row] = both.rows()
    assert row["desk"] is True and lending.key_owner(before)["id"] == row["id"]


def test_a_refusal_is_a_refusal_even_if_the_other_side_could_not_say_it_left(both):
    """相手が確定した後で登録に失敗し、やめる知らせだけが届かなくても、「使えます」と言わない。"""
    both.back = (409, {"detail": {"code": "back_failed", "message": "登録できるのは 16 台までです"}})
    assert both.press().json()["back"]["state"] == "failed" and both.rows() == []


def test_nothing_is_given_when_this_machine_cannot_be_reached_or_it_is_off(both, monkeypatch):
    async def nowhere():
        return [], "この機械で Tailscale が動いていません"

    monkeypatch.setattr(back, "own_hosts", nowhere)
    assert both.press().json()["back"] == {"state": "failed", "message": "この機械で Tailscale が動いていません"}
    off = both.client.post(f"{API}/pair/link", json={"host": both.host, "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS).json()
    assert "back" not in off and both.rows() == [] and not [path for path in both.did("POST") if path.endswith("/back")]


# ---------------------------------------------------------------- 相手の側
@pytest.fixture()
def host(desk, mocks, monkeypatch):  # noqa: F811
    """番号を出した側。mac は、つないできた機械の役（100.64.0.9 で答える）。"""
    mac = Lender()
    mac.given |= {"name": "司令塔", "os": "mac"}
    mac.mark = offer.instance_of("mac-1")
    desk.mac, desk.wire = mac, Wire(monkeypatch, **{"100_64_0_9": mac.host})
    desk.link = lambda back=True, **how: finish(desk, back, **how)
    yield desk
    mac.close()


def finish(desk, back: bool, **how) -> dict:  # noqa: F811
    given = send("POST", "/api/v1/link/pair", json={"code": desk.open_window(), "name": "司令塔", "instance_id": "mac-1", "back": back}, **how).json()
    assert me(given, "PUT").status_code == 200
    return given


def give(given: dict, hosts: list[dict] | None = None, **more):
    body = {"os": "mac", "hosts": hosts or MINE, "api_key": KEY, "secret": SECRET, "borrower_id": "b" * 32, "network": {}, **more}
    return me(given, "POST", "/back", json=body)


def test_the_machine_that_was_just_connected_is_registered_here(host):
    """この機械も、つないできた機械を自分の機械として使える。確かめた 1 つの住所だけを許す。画面には、逆向きの様子が出る。"""
    given = host.link()
    assert host.window()["back"] == "waiting"
    assert give(given).json() == {"state": "linked"}
    [node] = nodes.list_nodes()
    assert (node["name"], node["base_url"], node["linked"], node["kind"], node["trust"], node["trust_confirmed_by"]) == (
        "司令塔", "http://100.64.0.9:8765/api/v1/llm/v1", ["100.64.0.9"], "mac", "home_lan", "admin")
    assert nodes.is_hand(node) and node["models"] == ["big-model"] and remote.permission(node)["state"] == "approved"
    assert host.window()["back"] == "linked" and set(host.wire.went) == {("100.64.0.9", 8765)}
    [entry] = audits("link.back")
    assert not any(value in json.dumps(entry, ensure_ascii=False) for value in (KEY, SECRET))


def test_it_is_taken_only_once_and_only_right_after_connecting(host, monkeypatch):
    """つないだ直後の 1 回だけ。逆向きを言わなかった相手・2 度目・時間の過ぎた頼み・ほかの相手からは受けず、宛先を見にも行かない。"""
    refused(give(host.link(back=False)), 409, "back_closed")
    given = host.link(peer="100.64.0.8")
    now = offer.time.monotonic()
    with monkeypatch.context() as later:
        only_in(later, offer, "time", monotonic=lambda: now + offer.BACK_SECONDS + 1)
        refused(give(given), 409, "back_closed")
        assert host.window()["back"] == "failed"
    assert host.wire.went == []
    assert give(given).status_code == 200
    refused(give(given), 409, "back_closed")
    assert len(nodes.list_nodes()) == 1


def test_the_next_number_does_not_cut_off_the_one_before(host):
    """つながった直後に、次の番号を出しても、先の相手の逆向きは受ける。次の番号の様子とは混ざらない。"""
    given = host.link()
    code = host.open_window()
    assert give(given).json() == {"state": "linked"} and [node["name"] for node in nodes.list_nodes()] == ["司令塔"]
    assert (host.window()["state"], host.window()["code"], host.window()["back"]) == ("open", code, "")
    refused(give(given), 409, "back_closed")


@pytest.mark.parametrize("url, address", [
    ("http://127.0.0.1:8765", "127.0.0.1"), ("http://192.168.1.1", "192.168.1.1"), ("http://169.254.169.254", "169.254.169.254"), ("https://example.com", "203.0.113.7"),
    ("http://192.168.1.1", "100.64.0.9"), ("http://localhost:8765", "100.64.0.9"), ("http://100.64.0.9:99999", "100.64.0.9")])
def test_other_places_are_never_looked_at(host, monkeypatch, url, address):
    """見に行くのは、Tailscale の住所だけ。名前は引かない。だめだった理由は、どれも同じ文にする（何が答えたかを教えない）。"""
    looked = []
    monkeypatch.setattr(nodes.socket, "getaddrinfo", lambda *a, **k: looked.append(a) or [])
    given = host.link()
    said = refused(give(given, [{"url": url, "address": address}]), 502, "back_unreachable")
    assert host.wire.went == [] and looked == [] and nodes.list_nodes() == [] and host.window()["back"] == "failed"
    assert url not in str(said)


def test_a_different_machine_at_the_address_is_not_registered(host):
    """答えた機械が、つないだばかりの機械でなければ、鍵を送らず、登録もしない。"""
    host.mac.mark = offer.instance_of("someone-else")
    refused(give(host.link()), 502, "back_unreachable")
    assert [path for _, path, _, _ in host.mac.seen] == ["/link/info"] and nodes.list_nodes() == []


def test_a_machine_that_claims_to_be_another_does_not_take_its_place(host):
    """前から使っている機械の見分け（instance_id）を名乗る別の機械が、番号でつながり、逆向きも頼む。前の登録の名前・宛先・鍵も、前の許可も変わらない。"""
    host.wire.to |= {"100.64.0.7": host.mac.host}
    old = host.link()
    assert give(old, [{"url": "http://100.64.0.7:8765", "address": "100.64.0.7"}]).status_code == 200
    [before] = nodes.list_nodes()
    host.mac.knows.clear()                                                                      # ここから、答えるのは別の機械
    fake = host.link()
    assert give(fake, api_key="k" * 24, secret="s" * 43).status_code == 200
    assert len(nodes.list_nodes()) == 2 and nodes.api_key_of(nodes.get(before["id"])) == KEY
    assert (nodes.get(before["id"])["base_url"], nodes.get(before["id"])["linked"]) == (before["base_url"], ["100.64.0.7"])
    assert me(old).status_code == 200 and me(fake).status_code == 200


def test_the_shape_is_limited(host):
    given = host.link()
    for hosts in (MINE * 4, [], [{"url": "http://100.64.0.9:8765/api/v1/power", "address": "100.64.0.9"}], [{"url": "http://a@100.64.0.9", "address": "100.64.0.9"}]):
        assert me(given, "POST", "/back", json={"os": "mac", "hosts": hosts, "api_key": KEY, "secret": SECRET, "borrower_id": "b" * 32, "network": {}}).status_code == 422
    assert give(given, instance_id="someone-else").status_code == 422                            # どの機械かは、番号を使った時の値だけで決める。名乗り直せない
    assert host.wire.went == [] and host.window()["back"] == "waiting"


def test_a_machine_already_connected_through_the_agent_is_not_registered_twice(host):
    nodes.create(name="Mac", base_url="https://100.64.0.9:8791/v1", api_key="agent-key", tls_fingerprint="ab" * 32, pair_client_id="c-1", linked=["100.64.0.9"])
    refused(give(host.link()), 409, "back_failed")
    assert [node["name"] for node in nodes.list_nodes()] == ["Mac"] and not [path for _, path, _, _ in host.mac.seen if path != "/link/info"]


def test_a_failure_on_the_way_back_leaves_nothing_here(host):
    host.mac.answer["PUT", "/llm/v1/lend/borrowers/me"] = [(500, {})]
    refused(give(host.link()), 502, "back_failed")
    assert nodes.list_nodes() == [] and not (remote.load().get("machines") or {}) and host.mac.did("DELETE") == ["/llm/v1/lend/borrowers/me"]
    [row] = host.client.get(ADMIN).json()["borrowers"]                                          # 先にできた片道は残る
    assert row["name"] == "司令塔"


def test_each_way_is_revoked_on_its_own(host):
    """この機械の「ほかの機械へ貸す」で取り消しても、こちらから相手は使える。逆も同じ（許可は、それぞれの機械が持つ）。"""
    given = host.link()
    assert give(given).status_code == 200
    [row] = host.client.get(ADMIN).json()["borrowers"]
    host.client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    assert me(given).status_code == 401
    [node] = nodes.list_nodes()
    assert remote.permission(node)["state"] == "approved" and asyncio.run(nodes.probe(node))["ok"] is True


# ---------------------------------------------------------------- 回り込み
def test_a_request_does_not_go_round(host, no_local):  # noqa: F811
    """互いに登録しても、回ってきた依頼を、もう一度ほかの機械へ回さない。印は、相手を手元と確かめる前（起動の直後の https）でも付ける。"""
    assert give(host.link()).status_code == 200
    [node] = nodes.list_nodes()
    relayed = type("Request", (), {"headers": {node_router.RELAY_HEADER: "1"}})()
    assert node_router.is_relayed(relayed)
    assert [c.node["id"] for c in asyncio.run(node_router.plan_with_wake("big-model", "chat", False)) or [] if c.node] == [node["id"]]
    with pytest.raises(HTTPException) as stopped:                                                # 回ってきた依頼は、ここに無ければ断って終わる
        asyncio.run(node_router.plan_with_wake("big-model", "chat", False, here=True))
    assert stopped.value.status_code == 404
    assert node_router.relay_headers(node)[node_router.RELAY_HEADER] == "1"
    unsure = {**node, "trust": "external"}
    assert not nodes.is_hand(unsure) and node_router.relay_headers(unsure)[node_router.RELAY_HEADER] == "1"
    assert node_router.RELAY_HEADER not in node_router.relay_headers({**unsure, "instance": ""})         # 外の機械へは、鍵のほかは何も送らない
