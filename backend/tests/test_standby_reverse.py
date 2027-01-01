"""目的: 入れ替えの後、代わりに表になった機械が「このまま表を続ける」と決め、前の司令塔を新しい控えにするまで（standby/link.py の「向きを変える」）が、
どこで失敗・中断・起動し直しても、2 台が同時に表にならず、前の形のままか、もう一度頼めること。
評価: 頼む前に相手が控えなのを確かめる。相手が許可するまで、この機械の役・番号・前の司令塔への許可は 1 つも変えない（断られた・10 分で切れた・届かない・
取り下げた、のどれの後も前の形）。許可を見たときだけ、1 回の書き込みで「相手を控えに持つ表」になり、前の許可と届いていた古い写しを消す。退けたデータ（kept）は消さない。
どの段でも、この機械は表のまま・相手は控えのままで、番号は変わらない。相手の側は、本物の口（/ask・/withdraw・許可）で確かめる。
対象: feature:standby, file:backend/app/standby/link.py, file:backend/app/standby/peer.py, file:backend/app/standby/router.py, file:backend/app/standby/role.py
根拠: 2027-01-01 の依頼。控えだった機械が表になると、画面に押せる物が無く、写しがどこにも無いまま続き、その機械が壊れると入れ替えの後に書いた物が全部失われた。
docs/design-standby.md「向きを変える」の表。
"""
from __future__ import annotations

import asyncio
import time

import pytest
from cryptography.fernet import Fernet

from app.addons.lending import LendError
from app.addons.remote import RemoteError
from app.models_mgmt import nodes
from app.standby import incoming, link, peer, role, swap
from tests.conftest import CSRF_HEADERS
from tests.test_standby_roles import ADMIN, Commander, clean, code_of, commander, key  # noqa: F401 - fixture

NODE = {"id": "mac", "name": "司令塔", "base_url": "http://127.0.0.1:1/api/v1/llm", "created_at": 1, "trust": "home_lan", "trust_confirmed_at": "x"}


class Former:
    """前の司令塔（いまは控え）の答え。約束は router.py・peer.py と同じ: 待ちの頼みは取り下げられる。許可した後は取り下げを断る。無い頼みは断る。"""

    def __init__(self, monkeypatch, instance: str) -> None:
        self.role, self.instance, self.state, self.lost, self.name, self.old, self.asked = "standby", instance, "none", False, "司令塔", False, 0
        monkeypatch.setattr(link, "StandbyLink", lambda _node, asking=False: self)
        monkeypatch.setattr(link, "ReverseLink", lambda _node: self)
        monkeypatch.setattr(nodes, "get", lambda node_id: NODE if node_id == "mac" else None)
        monkeypatch.setattr(nodes, "is_hand", lambda _node: True)
        self.started: list[str] = []
        monkeypatch.setattr(link, "start", self.started.append)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def call(self, _method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> dict:
        if self.lost:
            raise RemoteError("lender_unreachable", "応答しません", transient=True)
        if path == "/ask":
            self.state, self.asked = "pending", self.asked + 1
            return {"secret": "s" * 32, "code": "123456", "expires_in": 600, **({} if self.old else {"role": self.role, "instance_id": self.instance})}
        if self.state == "none":                                  # 断った・切れた。本物の Link は、ここで記録に印を付けてから断る
            row = role.load()["reverse"]
            role.update(reverse={**row, "secret": "", "code": "", "state": "refused"})
            raise RemoteError("standby_not_approved", "控えの許可がありません", 409)
        if path == "/withdraw":
            if self.state == "approved":
                raise RemoteError("already_approved", "もう許可されています", 409)
            self.state = "none"
            return {"withdrawn": True}
        assert path == "/me" and params["role"] == role.load()["role"]
        return {"state": "pending", "code": "123456"} if self.state == "pending" else {"state": "approved", "role": self.role, "epoch": 2, "instance_id": self.instance}


@pytest.fixture
def leading(commander, monkeypatch):
    """代わりに表になった機械: 前の司令塔への許可を持ったまま表（番号 2）。司令塔は控えになり、少し前に「控えだ」と言ってきた。古い写しと、退けたデータがある。"""
    commander.approved()
    role.update(role="active", epoch=2)
    commander.call("GET", "/me", params={"role": "standby"})
    (role.root("copies", "old") / "copy.json").write_text("{}")
    (role.root("kept", "20270101-000000") / "control-deck.db").write_text("退けたデータ")
    swap._put(swap.peer_key(), Fernet.generate_key())
    return Former(monkeypatch, commander.instance)


def shape() -> tuple:
    state = role.load()
    return state["role"], state["epoch"], state["peer"], [row["id"] for row in peer.permits.rows() if row["state"] == "approved"]


def ask(client) -> dict:
    response = client.post(f"{ADMIN}/reverse", json={"node": "mac"}, headers=CSRF_HEADERS)
    return response.json() if response.status_code == 200 else {"code": code_of(response)}


def look(client) -> dict:
    return client.post(f"{ADMIN}/look", headers=CSRF_HEADERS).json()


# ---------------------------------------------------------------- 頼んだ側（代わりに表になった機械）
def test_it_keeps_leading_and_the_former_commander_becomes_its_standby(leading, commander, admin_client):
    """頼む → 番号 → 相手が許可 → この機械が、相手を控えに持つ表になる。それまでは何も変えない。役と番号は最後まで同じ。"""
    before = shape()
    assert admin_client.get(f"{ADMIN}/banner").json()["unmirrored"] == "司令塔"
    seen = ask(admin_client)
    assert seen["commander"]["reverse"] == {"node": "mac", "name": "司令塔", "state": "pending", "code": "123456", "expires_at": pytest.approx(time.time() + 600, abs=5), "message": ""}
    assert "secret" not in str(seen) and shape() == before and seen["standby"]["permit"]["id"] == commander.id, "許可されるまで、前の形のまま"
    assert look(admin_client)["commander"]["reverse"]["state"] == "pending" and shape() == before and leading.started == []

    leading.state = "approved"                                   # 相手の画面で、人が番号を見くらべて許可した
    seen = look(admin_client)
    assert shape() == ("active", 2, {"node": "mac", "name": "司令塔", "node_created_at": 1, "secret": role.load()["peer"]["secret"], "code": "", "state": "approved"}, [])
    assert (seen["role"], seen["commander"]["reverse"], seen["commander"]["peer"]["state"], seen["standby"]["permit"]) == ("active", None, "approved", None)
    assert incoming.copies() == [] and not swap.peer_key().exists(), "前の司令塔から届いていた古い写しと鍵は消す"
    assert [row["name"] for row in swap.kept()] == ["20270101-000000"], "退けたデータ（取り残された会話）は消さない"
    assert leading.started == ["向きを変えた"] and admin_client.get(f"{ADMIN}/banner").json()["unmirrored"] == ""
    assert peer.in_use() == ["控えを持つ表として動いている"]


@pytest.mark.parametrize("said, seen_ago, frozen, expected", [
    ("active", 0, False, "peer_not_standby"),                  # 相手が表だと言っている
    ("stopped", 0, False, "peer_not_standby"),
    ("standby", peer.ALIVE + 5, False, "peer_not_standby"),    # しばらく連絡が無い
    ("standby", 0, True, "switching"),                         # 相手が表に戻している途中
])
def test_it_asks_only_while_the_former_commander_is_seen_as_standby(leading, commander, admin_client, monkeypatch, said, seen_ago, frozen, expected):
    """相手がいま控えなのを確かめられないとき・戻している途中は、頼みもしない（相手に何も送らない）。"""
    before = shape()
    commander.call("GET", "/me", params={"role": said})
    monkeypatch.setattr(peer, "_seen", time.time() - seen_ago)
    role.freeze(frozen)
    assert ask(admin_client) == {"code": expected} and leading.asked == 0 and shape() == before and role.load()["reverse"] is None


def test_only_a_machine_that_leads_for_another_can_ask(commander, admin_client, monkeypatch):
    """ふつうの表・控え・もう控えを持っている表には、この口は効かない。"""
    Former(monkeypatch, commander.instance)
    assert ask(admin_client) == {"code": "not_leading"}
    commander.approved()
    assert ask(admin_client) == {"code": "not_leading"} and role.load()["role"] == "standby"


@pytest.mark.parametrize("change, message", [
    (lambda former: setattr(former, "instance", "ほかの機械"), "ではありません"),
    (lambda former: setattr(former, "role", "active"), "いま控えではありません"),
    (lambda former: setattr(former, "old", True), "更新してください"),
])
def test_an_answer_from_the_wrong_machine_is_withdrawn(leading, admin_client, change, message):
    """頼んだ先が、前の司令塔でない・控えでない・相手を確かめられない古い版なら、頼みを取り下げて断る（相手の画面で押されても、宙に浮かせない）。"""
    before = shape()
    change(leading)
    response = admin_client.post(f"{ADMIN}/reverse", json={"node": "mac"}, headers=CSRF_HEADERS)
    assert code_of(response) == "wrong_machine" and message in response.json()["detail"]["message"]
    assert leading.state == "none" and role.load()["reverse"] is None and shape() == before


def test_refused_or_expired_leaves_the_former_shape_and_can_be_asked_again(leading, admin_client):
    """相手が断った・10 分で切れた: 前の形のまま（前の司令塔の「こちらを表に戻す」も使える）。理由が見え、もう一度頼める。"""
    before = shape()
    ask(admin_client)
    leading.state = "none"
    response = admin_client.post(f"{ADMIN}/look", headers=CSRF_HEADERS)
    assert code_of(response) == "standby_not_approved"
    seen = admin_client.get(ADMIN).json()
    assert seen["commander"]["reverse"]["state"] == "refused" and shape() == before and incoming.copies() != []
    assert ask(admin_client)["commander"]["reverse"]["state"] == "pending" and leading.asked == 2
    leading.state = "approved"
    assert look(admin_client)["commander"]["peer"]["state"] == "approved"


def test_withdrawing_reaches_the_other_side_or_waits(leading, admin_client):
    """やめる: 相手の頼みも消す。届かなければ、届くまで覚えておいて取り下げる。その間も、前の形のまま。"""
    before = shape()
    ask(admin_client)
    assert admin_client.delete(f"{ADMIN}/reverse", headers=CSRF_HEADERS).json()["commander"]["reverse"] is None and leading.state == "none" and shape() == before
    ask(admin_client)
    leading.lost = True
    assert code_of(admin_client.delete(f"{ADMIN}/reverse", headers=CSRF_HEADERS)) in ("peer_unreachable", "lender_unreachable")
    assert role.load()["reverse"]["state"] == "withdrawing" and leading.state == "pending" and shape() == before
    leading.lost = False
    asyncio.run(link.reverse_look())                              # 見張りが、次に届いたときに取り下げる
    assert role.load()["reverse"] is None and leading.state == "none" and shape() == before


def test_withdrawing_after_the_other_side_approved_turns_around(leading, admin_client):
    """取り下げより先に、相手が許可していた: 相手はもうこの機械の控えなので、宙に浮かせず、向きを変えて終える。"""
    ask(admin_client)
    leading.state = "approved"
    seen = admin_client.delete(f"{ADMIN}/reverse", headers=CSRF_HEADERS).json()
    assert (seen["role"], seen["commander"]["peer"]["state"], seen["commander"]["reverse"], seen["standby"]["permit"]) == ("active", "approved", None, None)


def test_a_restart_in_the_middle_goes_on_from_where_it_was(leading, admin_client, monkeypatch):
    """頼んだ後に起動し直しても、頼みは覚えていて、許可を見たら進む。替えた直後（片づけの前）に止まっても、次の起動で片づく。"""
    ask(admin_client)
    for module in (peer, link):
        module.reset_for_tests()                                  # 起動し直し: 覚えているのは standby.json と許可のファイルだけ
    leading.state = "approved"
    with monkeypatch.context() as patch:
        patch.setattr(peer, "drop_commander", lambda: (_ for _ in ()).throw(OSError("ここで止まった")))
        with pytest.raises(OSError):
            asyncio.run(link.reverse_look())
    state = role.load()
    assert (state["role"], state["epoch"], state["peer"]["state"], state["reverse"]) == ("active", 2, "approved", None)
    assert [row for row in peer.permits.rows() if row["state"] == "approved"], "片づけの前に止まった"
    link.tidy()
    assert shape()[3] == [] and incoming.copies() == [] and admin_client.get(ADMIN).json()["standby"]["permit"] is None
    link.tidy()                                                   # 2 度めは何もしない


def test_tidying_never_touches_an_ordinary_standby_or_leader(commander):
    """片づけは、控えを持つ表に前の許可が残っているときだけ。ふつうの控え・代わりの表の許可と写しは消さない。"""
    commander.approved()
    (role.root("copies", "a") / "copy.json").write_text("{}")
    for now in ("standby", "active"):
        role.update(role=now)
        link.tidy()
        assert shape()[3] == [commander.id] and incoming.copies() != []


def test_when_the_former_commander_took_it_back_meanwhile_the_request_is_withdrawn(leading, admin_client):
    """頼んだ後で、前の司令塔が「こちらを表に戻す」を使った（この機械は控えに戻った）: 頼みは取り下げ、向きは変えない。"""
    ask(admin_client)
    role.update(role="standby", epoch=3)
    asyncio.run(link.reverse_look())
    state = role.load()
    assert (state["role"], state["reverse"], state["peer"].get("permit_id") is not None, leading.state) == ("standby", None, True, "none")


def test_nothing_is_decided_while_the_other_side_takes_it_back(leading, admin_client):
    """相手が取りに来ている間（書き込みを止めている間）は、許可が見えても向きを変えない。"""
    ask(admin_client)
    leading.state = "approved"
    role.freeze(True)
    asyncio.run(link.reverse_look())
    assert role.load()["reverse"]["state"] == "pending" and role.load()["peer"].get("permit_id")


# ---------------------------------------------------------------- 頼まれた側（前の司令塔。いまは控え）
def as_former_commander() -> None:
    role.update(role="standby", epoch=2, peer={"node": "pc", "name": "推論 PC", "state": "approved"}, last_copy={"at": 1.0, "made_at": 1.0}, shared_until=time.time())


def test_the_former_commander_says_who_it_is_and_becomes_a_plain_standby(commander, admin_client):
    """頼まれた側は、役と機械の印を答える。許可すると、相手の控えになり、前に送った写しの記録は捨てる（これからは相手の方が新しい）。"""
    as_former_commander()
    answer = commander.ask().json()
    assert (answer["role"], answer["instance_id"]) == ("standby", role.load()["instance_id"])
    assert admin_client.post(f"{ADMIN}/requests/{commander.id}/approve", headers=CSRF_HEADERS).status_code == 200
    state = role.load()
    assert (state["role"], state["epoch"], state["peer"], state["last_copy"], state["shared_until"]) == ("standby", 2, {"permit_id": commander.id, "name": "司令塔"}, None, None)
    seen = admin_client.get(ADMIN).json()
    assert seen["standby"]["own_newer"] is False and seen["commander"]["peer"] is None, "「いまのデータの方が新しい」「こちらを表に戻す」は、もう出さない"
    assert admin_client.get(f"{ADMIN}/banner").json()["active_name"] == "司令塔"


def test_it_cannot_be_approved_while_taking_back(commander, admin_client, monkeypatch):
    """こちらを表に戻している途中は、許可できない（戻した後の表に、控えも司令塔も無くなる）。"""
    as_former_commander()
    commander.ask()
    monkeypatch.setitem(link._back, "state", "running")
    assert code_of(admin_client.post(f"{ADMIN}/requests/{commander.id}/approve", headers=CSRF_HEADERS)) == "switching"
    assert role.load()["peer"]["node"] == "pc"


def test_a_pending_request_can_be_withdrawn_but_an_approved_one_cannot(commander, admin_client):
    """取り下げ: 待ちの頼みは消え、その後は許可できない。許可した後は断る。知らない値も断る。"""
    assert code_of(commander.call("POST", "/withdraw")) == "standby_not_approved"
    commander.ask()
    assert commander.call("POST", "/withdraw").json() == {"withdrawn": True}
    assert code_of(admin_client.post(f"{ADMIN}/requests/{commander.id}/approve", headers=CSRF_HEADERS)) == "permit_unknown" and role.load()["role"] == "active"
    commander.approved()
    assert code_of(commander.call("POST", "/withdraw")) == "already_approved" and commander.call("GET", "/me").json()["state"] == "approved"


def test_an_approval_cut_short_by_a_stop_is_finished_at_startup(commander):
    """許可を書いた直後に止まった（役は前のまま）: 次の起動で、許可のとおりの控えになる。許可が無ければ何もしない。"""
    link.on_startup()
    assert not role.path().exists()
    as_former_commander()
    commander.ask()
    rows = peer.permits.rows()
    rows[0].update(state="approved", approved_by=1, approved_at=time.time())
    peer.permits.save(rows)
    link.on_startup()
    state = role.load()
    assert (state["role"], state["epoch"], state["peer"]) == ("standby", 2, {"permit_id": commander.id, "name": "司令塔"})


def test_the_whole_path_never_has_two_leaders(leading, commander, admin_client):
    """移り変わりの表（docs/design-standby.md）のどの段でも: この機械は表・相手は控え・番号は同じ。表になる道（/resume・/takeover）は、前と同じ確かめを通る。"""
    steps = [lambda: ask(admin_client), lambda: look(admin_client), lambda: setattr(leading, "state", "approved"), lambda: look(admin_client), link.tidy]
    for step in steps:
        step()
        assert (role.load()["role"], role.load()["epoch"], leading.role) == ("active", 2, "standby")
    with pytest.raises(LendError, match="もう表"):
        asyncio.run(link.lead())
