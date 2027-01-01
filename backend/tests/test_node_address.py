"""機械が知らせてきた MAC と送り先が、起こし方の欄へ自動で入ること（node_pair.learn・node_status.network_section）。

目的: つないだ後も値が自動で入り、変わったら直る。人が打った値・起こす順・自動で起こすかは、勝手に変えない。
評価: 登録の中身を、知らせを受ける前と後で比べる。健康確認は、本物の HTTP の相手（手元の口）で通す。
対象: feature:inference-nodes, file:backend/app/models_mgmt/node_pair.py, file:backend/app/models_mgmt/node_status.py, file:backend/app/models_mgmt/node_ops.py
根拠: 2027-01-02 利用者「各機器のMACとブロードキャストアドレスは自動で入力するようにして」。それまでは 6 桁でつないだ瞬間だけ入り、後から有線にしても、機器を替えても変わらなかった。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.models_mgmt import node_ops, node_pair, node_status, nodes

MAC, OTHER, CAST = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "192.168.1.255"


def report(mac=MAC, cast=CAST, *, issue="", wired=True, name="eth0", more=()):
    row = {"name": name, "mac": mac, "ipv4": "192.168.1.9", "broadcast": cast, "wired": wired, "carrier": True}
    return {"interfaces": [row, *more], "preferred_wake": None if issue else {"interface": name, "mac": mac, "broadcast": cast}, "wake_issue": issue}


@pytest.fixture()
def machine():
    nodes.reset()
    for node in nodes.list_nodes():
        nodes.delete(node["id"])

    def make(power=None, *, paired="", trust="home_lan"):
        auto = {"fields": ["name"], "wake": "none", "wake_reason": paired, "wake_reason_text": "", "wake_interface": "", "network_reported": True}
        return nodes.create(name="pc", base_url="http://127.0.0.1:59231/v1", api_key="k", trust=trust, trust_ack=True, power=power,
                            pair_auto=auto if paired else None)["id"]

    yield make
    for node in nodes.list_nodes():
        nodes.delete(node["id"])
    nodes.reset()


def address(node_id):
    power = nodes.get(node_id)["power"]
    return power["wake"], power["mac_address"], power["broadcast"]


def test_a_changed_address_follows_but_a_typed_one_stays(machine):
    pc = machine({"wake": "wol", "mac_address": MAC, "broadcast": ""})
    node_pair.learn(pc, report())
    assert address(pc) == ("wol", MAC, CAST)                       # 空の欄が埋まる
    node_pair.learn(pc, report(OTHER, "192.168.3.255"))
    assert address(pc) == ("wol", OTHER, "192.168.3.255")          # 機器や LAN が変わったら付いていく
    nodes.update(pc, {"power": {"mac_address": "aa:bb:cc:dd:ee:99", "broadcast": "192.168.9.255"}})
    node_pair.learn(pc, report())
    assert address(pc) == ("wol", "aa:bb:cc:dd:ee:99", "192.168.9.255")
    assert nodes.view(nodes.get(pc))["wake_seen"]["mac"] == MAC     # 画面が「この値を使う」を出せる


def test_emptying_the_fields_brings_back_the_reported_address(machine):
    pc = machine({"wake": "wol", "mac_address": OTHER})
    node_pair.learn(pc, report())
    assert address(pc)[1] == OTHER
    nodes.update(pc, {"power": {"mac_address": "", "broadcast": ""}})
    assert address(pc) == ("wol", MAC, CAST)
    with pytest.raises(nodes.NodeError):                            # 知らせが無ければ、今までどおり断る
        nodes.update(machine_without_report(), {"power": {"wake": "wol", "mac_address": ""}})


def machine_without_report():
    return nodes.create(name="other", base_url="http://127.0.0.1:59232/v1", trust="external")["id"]


def test_a_machine_that_could_not_wake_gets_it_once_it_can(machine):
    pc = machine(paired="no_carrier")
    node_pair.learn(pc, report(issue="wifi_only", wired=False, name="wlan0"))
    assert address(pc) == ("none", "", "") and nodes.get(pc)["wake_seen"]["mac"] == MAC
    node_pair.learn(pc, report(OTHER))                              # ケーブルをつないだ
    node = nodes.get(pc)
    assert address(pc) == ("wol", OTHER, CAST) and node["power"]["auto_wake"] is False
    assert node["pair_auto"]["wake"] == "wol" and node["pair_auto"]["wake_reason"] == "" and "power.mac_address" in node["pair_auto"]["fields"]
    nodes.update(pc, {"power": {"wake": "none"}})                   # 人が「起こさない」を選んだら、戻さない
    node_pair.learn(pc, report(OTHER))
    assert address(pc)[0] == "none"


def test_the_way_to_wake_is_not_changed(machine):
    """家のハブの機械に MAC を入れると Wake-on-LAN を先に試すようになる。手で「起こさない」にした機械も、そのまま。"""
    pc = machine({"wake": "homehub", "homehub_device": "pc-button"}, paired="no_carrier")
    node_pair.learn(pc, report())
    assert address(pc) == ("homehub", "", "")
    nodes.delete(pc)
    pc = machine()
    node_pair.learn(pc, report())
    assert address(pc) == ("none", "", "")
    nodes.delete(pc)
    pc = machine({"wake": "wol", "mac_address": MAC}, trust="external")       # 自分の機械でもつないだ機械でもない
    node_pair.learn(pc, report(MAC, "192.168.7.255"))
    assert address(pc) == ("wol", MAC, "")


def test_a_lost_cable_keeps_the_wired_address(machine):
    pc = machine({"wake": "wol", "mac_address": MAC, "broadcast": CAST})
    node_pair.learn(pc, report())
    node_pair.learn(pc, report(OTHER, issue="wifi_only", wired=False, name="wlan0"))
    seen = nodes.view(nodes.get(pc))["wake_seen"]
    assert address(pc) == ("wol", MAC, CAST) and seen["mac"] == MAC and "有線をつなぐ" in seen["reason_text"]
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)


@pytest.mark.parametrize("raw", [None, "x", {}, {"interfaces": []}, report("02:00:00:00:00:00"), report("ff:ff:ff:ff:ff:ff"), report("zz"),
                                 report(name="docker0")], ids=["古い機械", "文字", "空", "口なし", "macOS が隠した値", "全員宛て", "形違い", "仮想の口"])
def test_useless_reports_change_nothing(machine, raw):
    pc = machine({"wake": "wol", "mac_address": MAC, "broadcast": CAST})
    if raw == report(name="docker0"):
        raw["preferred_wake"], raw["wake_issue"] = None, "unknown"
    before = nodes.get(pc)
    node_pair.learn(pc, raw)
    assert nodes.get(pc) == before


def test_a_report_with_an_outside_destination_is_not_used(machine):
    pc = machine({"wake": "wol", "mac_address": MAC})
    node_pair.learn(pc, report())
    node_pair.learn(pc, report(OTHER, "8.8.8.8"))
    assert address(pc) == ("wol", MAC, CAST)
    node_pair.learn(pc, report(OTHER.upper().replace(":", "-"), ""))              # 送り先が読めないだけなら、前の送り先のまま
    assert address(pc) == ("wol", OTHER, CAST)


def test_the_status_tells_the_address_without_asking_the_os_every_time(monkeypatch):
    from app.power import lent

    asked = []
    monkeypatch.setattr(lent, "network", lambda: (asked.append(1), {**report(), "power": {"can_suspend": "yes"}})[1])
    monkeypatch.setattr(node_status, "_network", {"at": None, "value": {}})
    first, again = node_status.network_section(), node_status.network_section()
    assert first == again == report() and len(asked) == 1
    monkeypatch.setattr(lent, "network", lambda: 1 / 0)
    monkeypatch.setattr(node_status, "_network", {"at": None, "value": {}})
    assert node_status.network_section() == {}


@pytest.mark.parametrize("answer,wait", [((200, {"network": report()}), node_ops.NETWORK_EVERY_S), ((403, {}), node_ops.NETWORK_EVERY_S),
                                         ((0, "切れた"), node_ops.NETWORK_RETRY_S)], ids=["読めた", "役割で断られた", "届かない"])
def test_an_agent_is_asked_once_a_day(machine, monkeypatch, answer, wait):
    pc, seen = machine({"wake": "wol", "mac_address": MAC}), []

    async def call(node, method, path, **_):
        seen.append(path)
        return answer

    monkeypatch.setattr(node_ops, "call", call)
    monkeypatch.setattr(node_ops, "_network_due", {})
    for _ in range(3):
        asyncio.run(node_ops._learn_network(nodes.get(pc)))
    assert seen == ["/diag"] and abs(node_ops._network_due[pc] - time.monotonic() - wait) < 60
    assert (address(pc)[2] == CAST) is (answer[0] == 200)
