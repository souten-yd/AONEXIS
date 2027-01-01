"""機械が知らせてきた MAC と送り先が、起こし方の欄へ自動で入ること（node_pair.learn・node_status.network_section）。

目的: つないだ後も値が自動で入り、変わったら直る。人が打った値・起こす順・自動で起こすかは、勝手に変えない。
評価: 登録の中身を、知らせを受ける前と後で比べる。健康確認は、本物の HTTP の相手（手元の口）で通す。
対象: feature:inference-nodes, file:backend/app/models_mgmt/node_pair.py, file:backend/app/models_mgmt/node_status.py, file:backend/app/models_mgmt/node_ops.py
根拠: 2027-01-02 利用者「各機器のMACとブロードキャストアドレスは自動で入力するようにして」。それまでは 6 桁でつないだ瞬間だけ入り、後から有線にしても、機器を替えても変わらなかった。
  同じ日の別の組の評価（値の一致で「自動の値」を推し量ると、人の選びを取り消し、宛先を替えた後に固まり、空きの口の MAC へ移った）。
"""
from __future__ import annotations

import asyncio
import ipaddress
import time

import pytest

from app.models_mgmt import node_ops, node_pair, node_status, node_wake, nodes

MAC, OTHER, CAST = "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "192.168.1.255"


def report(mac=MAC, cast=CAST, *, issue="", wired=True, name="eth0", more=()):
    row = {"name": name, "mac": mac, "ipv4": "192.168.1.9", "broadcast": cast, "wired": wired, "carrier": True}
    return {"interfaces": [row, *more], "preferred_wake": None if issue else {"interface": name, "mac": mac, "broadcast": cast}, "wake_issue": issue}


@pytest.fixture()
def machine(monkeypatch):
    monkeypatch.setattr(node_wake, "_own_networks", lambda: [ipaddress.ip_network("192.168.1.0/24"), ipaddress.ip_network("192.168.3.0/24")])
    nodes.reset()
    for node in nodes.list_nodes():
        nodes.delete(node["id"])

    def make(power=None, *, paired="", trust="home_lan"):
        """paired は、6 桁でつないだときに起こせなかった理由。「ok」なら起こせて、MAC と送り先が自動で入った登録。"""
        filled = node_pair.WAKE_FIELDS if paired == "ok" else ()
        auto = {"fields": ["name", *filled], "wake": "wol" if filled else "none", "wake_reason": "" if filled else paired, "wake_reason_text": "", "wake_interface": "", "network_reported": True}
        return nodes.create(name="pc", base_url="http://127.0.0.1:59231/v1", api_key="k", trust=trust, trust_ack=True, power=power,
                            pair_auto=auto if paired else None)["id"]

    yield make
    for node in nodes.list_nodes():
        nodes.delete(node["id"])
    nodes.reset()


def address(node_id):
    power = nodes.get(node_id)["power"]
    return power["wake"], power["mac_address"], power["broadcast"]


def learned(machine):
    """自動で MAC が入った機械。"""
    pc = machine({"wake": "wol", "mac_address": MAC}, paired="ok")
    node_pair.learn(pc, report())
    assert address(pc) == ("wol", MAC, CAST) and nodes.view(nodes.get(pc))["wake_seen"]["auto"] is True
    return pc


def test_a_changed_address_follows_but_a_typed_one_stays(machine):
    pc = learned(machine)
    node_pair.learn(pc, report(OTHER, "192.168.3.255"))
    assert address(pc) == ("wol", OTHER, "192.168.3.255")          # 機器や LAN が変わったら付いていく
    nodes.update(pc, {"power": {"mac_address": "aa:bb:cc:dd:ee:99", "broadcast": "192.168.9.255"}})
    node_pair.learn(pc, report())
    assert address(pc) == ("wol", "aa:bb:cc:dd:ee:99", "192.168.9.255")
    seen = nodes.view(nodes.get(pc))["wake_seen"]
    assert seen["mac"] == MAC and seen["auto"] is False              # 画面が「この値を使う」を出せる
    nodes.update(pc, {"power": {"mac_address": MAC, "broadcast": CAST}})       # 「この値を使う」を押したら、また自動で直す
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)


def test_a_typed_address_stays_even_after_the_machine_says_the_same(machine):
    """人が打った値と同じ値を機械が 1 度知らせても、「自動の値」にはならない。前の版で手で入れた登録も同じ。"""
    pc = machine({"wake": "wol", "mac_address": OTHER, "broadcast": CAST})
    node_pair.learn(pc, report(OTHER))
    node_pair.learn(pc, report(MAC, "192.168.3.255"))
    assert address(pc) == ("wol", OTHER, CAST)
    nodes.update(pc, {"power": {"wake_timeout_s": 200}})              # 別の欄の保存では、印は変わらない
    node_pair.learn(pc, report(MAC))
    assert address(pc) == ("wol", OTHER, CAST)


def test_emptying_the_fields_brings_back_the_reported_address(machine):
    pc = machine({"wake": "wol", "mac_address": OTHER})
    node_pair.learn(pc, report())
    assert address(pc)[1] == OTHER
    nodes.update(pc, {"power": {"mac_address": "", "broadcast": ""}})
    assert address(pc) == ("wol", MAC, CAST)
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)
    plain = nodes.create(name="other", base_url="http://127.0.0.1:59232/v1", trust="external")["id"]
    with pytest.raises(nodes.NodeError):                            # 知らせが無ければ、今までどおり断る
        nodes.update(plain, {"power": {"wake": "wol", "mac_address": ""}})


def test_another_machine_behind_the_address_replaces_the_old_one(machine):
    """宛先を別の機械へ替えたら、前の機械の MAC へ合図を送り続けない。"""
    pc = learned(machine)
    nodes.update(pc, {"base_url": "http://127.0.0.1:59233/v1", "trust": "home_lan", "trust_ack": True})
    assert nodes.get(pc).get("wake_seen") is None
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)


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


@pytest.mark.parametrize("saves", [[{"wake": "none"}], [{"wake": "wol", "mac_address": OTHER}, {"wake": "none"}],
                                   [{"wake": "homehub", "homehub_device": "pc", "auto_wake": True, "idle_action": "poweroff"}, {"wake": "none"}]],
                         ids=["起こさないのまま保存", "Wake-on-LAN から戻した", "家のハブから戻した"])
@pytest.mark.parametrize("old", [False, True], ids=["この版で保存", "前の版で保存"])
def test_a_machine_a_person_chose_not_to_wake_is_left_alone(machine, saves, old):
    pc = machine(paired="wifi_only")
    for power in saves:
        nodes.update(pc, {"power": power})
    if old:
        nodes.amend(pc, lambda node: node.pop("wake_auto", None))
    before = nodes.get(pc)["power"]
    node_pair.learn(pc, report())
    if old and len(saves) == 1:
        assert address(pc)[0] == "wol"                               # 触った跡が無い前の版の登録は、自動で入れる
    else:
        assert nodes.get(pc)["power"] == before


def test_the_way_to_wake_is_not_changed(machine):
    """家のハブの機械に MAC を入れると Wake-on-LAN を先に試すようになる。手で登録した機械の「起こさない」も、そのまま。"""
    pc = machine({"wake": "homehub", "homehub_device": "pc-button"}, paired="no_carrier")
    node_pair.learn(pc, report())
    assert address(pc) == ("homehub", "", "")
    nodes.delete(pc)
    pc = machine()
    node_pair.learn(pc, report())
    assert address(pc) == ("none", "", "")
    nodes.update(pc, {"power": {"wake": "wol"}})                     # 選べば、知らせてきた値が入る
    assert address(pc) == ("wol", MAC, CAST)
    nodes.delete(pc)
    pc = machine({"wake": "wol", "mac_address": MAC}, trust="external")       # 自分の機械でもつないだ機械でもない
    node_pair.learn(pc, report(MAC))
    assert address(pc) == ("wol", MAC, "")


def test_a_lost_cable_keeps_the_wired_address(machine):
    """ケーブルが抜けて Wi-Fi だけになった・起きた直後で有線の口が 1 つも使えない知らせでは、空きの口や Wi-Fi の MAC へ移らない。"""
    pc = learned(machine)
    for gone in (report(OTHER, issue="wifi_only", wired=False, name="wlan0"), {**report(OTHER, "", issue="no_carrier"), "interfaces": [
            {"name": "eth1", "mac": OTHER, "ipv4": "", "broadcast": "", "wired": True, "carrier": False}]}):
        node_pair.learn(pc, gone)
        seen = nodes.view(nodes.get(pc))["wake_seen"]
        assert address(pc) == ("wol", MAC, CAST) and seen["mac"] == MAC and "有線をつなぐ" in seen["reason_text"]
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)


def test_the_reported_port_is_the_one_with_a_cable_not_the_one_with_an_address(monkeypatch):
    """起きた直後（まだ住所が無い）と、ブリッジの下（住所はブリッジが持つ）でも、ケーブルのある口を知らせる。"""
    import socket
    from types import SimpleNamespace as N

    import psutil

    from app.platforms.base import LanPort
    from app.power import lent

    def nic(mac, ip=""):
        return [N(family=psutil.AF_LINK, address=mac, broadcast=None), *([N(family=socket.AF_INET, address=ip, broadcast=CAST)] if ip else [])]

    monkeypatch.setattr(lent, "abilities", dict)
    monkeypatch.setattr(lent.host, "lan_ports", lambda: {"enp3s0": LanPort("", "", False), "enp9s0": LanPort("", "", True)}, raising=False)
    for addresses in ({"enp3s0": nic(OTHER), "enp9s0": nic(MAC)}, {"enp3s0": nic(OTHER), "enp9s0": nic(MAC), "br0": nic(MAC, "192.168.1.9")},
                      {"enp3s0": nic(OTHER), "enp9s0": nic(MAC, "192.168.1.9")}):
        monkeypatch.setattr(psutil, "net_if_addrs", lambda addresses=addresses: addresses)
        assert lent.network()["preferred_wake"]["mac"] == MAC
    monkeypatch.setattr(lent.host, "lan_ports", lambda: {"enp3s0": LanPort("", "", True), "enp9s0": LanPort("", "", True)}, raising=False)
    for addresses in ({"enp9s0": nic(MAC, "192.168.1.9"), "enp3s0": nic(OTHER)}, {"enp3s0": nic(OTHER, "192.168.1.3"), "enp9s0": nic(MAC)}):
        monkeypatch.setattr(psutil, "net_if_addrs", lambda addresses=addresses: addresses)
        assert lent.network()["preferred_wake"]["mac"] == OTHER          # 2 口とも使えるなら、いつも同じ口


def test_an_address_typed_on_the_version_before_stays(machine):
    """前の版は印を知らない。上げる前・戻している間に打ち直した値も、上げた後に消えない。"""
    pc = machine({"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:99", "broadcast": "192.168.3.255"}, paired="ok")        # つないだ後に、前の版で打ち直した
    node_pair.learn(pc, report())
    assert address(pc) == ("wol", "aa:bb:cc:dd:ee:99", "192.168.3.255")
    nodes.delete(pc)
    pc = learned(machine)
    nodes.amend(pc, lambda node: node["power"].update(mac_address="aa:bb:cc:dd:ee:98"))                                 # 前の版へ戻して打った
    node_pair.learn(pc, report(OTHER))
    assert address(pc)[1] == "aa:bb:cc:dd:ee:98"


def test_an_emptied_field_goes_back_to_automatic(machine):
    """手で打った値が、機械の知らせと同じでも、空にして保存すれば自動へ戻り、その後の知らせに付いていく。"""
    pc = machine({"wake": "wol", "mac_address": MAC, "broadcast": CAST})
    node_pair.learn(pc, report())
    assert {"mac_address", "broadcast"} <= nodes.by_hand(nodes.get(pc))
    nodes.update(pc, {"power": {"mac_address": "", "broadcast": ""}})
    assert address(pc) == ("wol", MAC, CAST)
    node_pair.learn(pc, report(OTHER))
    assert address(pc) == ("wol", OTHER, CAST)


@pytest.mark.parametrize("back", [MAC, OTHER], ids=["同じ機械", "別の機械"])
def test_settings_come_back_with_the_same_wired_port(machine, back):
    """USB の有線を外して Wi-Fi の住所へ替えると起こせなくなるが、挿し直せば「自動で起こす」「使わないとき」も戻る。別の機械の口なら戻さない。"""
    pc = learned(machine)
    nodes.amend(pc, lambda node: node["power"].update(auto_wake=True, can_suspend=True, idle_action="suspend"))
    nodes.update(pc, {"base_url": "http://127.0.0.1:59233/v1", "trust": "home_lan", "trust_ack": True})
    node_pair.learn(pc, report("aa:bb:cc:dd:ee:44", issue="wifi_only", wired=False, name="wlan0"))
    power = nodes.get(pc)["power"]
    assert (power["wake"], power["auto_wake"], power["idle_action"]) == ("none", False, "none")
    node_pair.learn(pc, report(back))
    power = nodes.get(pc)["power"]
    assert (power["wake"], power["mac_address"]) == ("wol", back)
    assert (power["auto_wake"], power["can_suspend"], power["idle_action"]) == ((True, True, "suspend") if back == MAC else (False, False, "none"))


def test_linking_the_same_machine_again_over_wifi_keeps_how_it_wakes(machine):
    """つなぎ直し（同じ機械と分かっている）では、宛先が替わっても起こし方を消さない。"""
    pc = learned(machine)
    nodes.amend(pc, lambda node: node.update(instance="same"))
    nodes.update(pc, {"base_url": "http://127.0.0.1:59233/v1", "trust": "home_lan", "trust_ack": True, "linked": [], "instance": "same"})
    node_pair.learn(pc, report("aa:bb:cc:dd:ee:44", issue="wifi_only", wired=False, name="wlan0"))
    assert address(pc) == ("wol", MAC, CAST)


def test_a_late_answer_from_the_machine_before_is_not_used(machine):
    pc = learned(machine)
    asked = nodes.get(pc)["base_url"]
    nodes.update(pc, {"base_url": "http://127.0.0.1:59233/v1", "trust": "home_lan", "trust_ack": True})
    node_pair.learn(pc, report(OTHER), nodes.get(pc)["base_url"])
    node_pair.learn(pc, report("aa:bb:cc:dd:ee:77"), asked)
    assert address(pc) == ("wol", OTHER, CAST)


@pytest.mark.parametrize("same", [False, True], ids=["別の機械", "同じ機械"])
def test_a_wifi_only_machine_behind_the_new_address(machine, same):
    """宛先を替えた先が Wi-Fi だけの別の機械なら、前の機械の MAC へ合図を送らない。同じ機械なら（空きの有線の口に同じ MAC がある）、値は残す。"""
    pc = learned(machine)
    nodes.update(pc, {"base_url": "http://127.0.0.1:59233/v1", "trust": "home_lan", "trust_ack": True})
    free = {"name": "eth0", "mac": MAC if same else "aa:bb:cc:dd:ee:55", "ipv4": "", "broadcast": "", "wired": True, "carrier": False}
    node_pair.learn(pc, report(OTHER, issue="wifi_only", wired=False, name="wlan0", more=[free]))
    assert address(pc) == (("wol", MAC, CAST) if same else ("none", "", ""))
    node_pair.learn(pc, report("aa:bb:cc:dd:ee:55"))                     # 有線をつないだ
    assert address(pc) == ("wol", "aa:bb:cc:dd:ee:55", CAST)


@pytest.mark.parametrize("raw", [None, "x", {}, {"interfaces": []}, report("02:00:00:00:00:00"), report("ff:ff:ff:ff:ff:ff"), report("zz"),
                                 report(name="docker0")], ids=["古い機械", "文字", "空", "口なし", "macOS が隠した値", "全員宛て", "形違い", "仮想の口"])
def test_useless_reports_change_nothing(machine, raw):
    pc = machine({"wake": "wol", "mac_address": MAC, "broadcast": CAST}, paired="ok")
    if raw == report(name="docker0"):
        raw["preferred_wake"], raw["wake_issue"] = None, "unknown"
    before = nodes.get(pc)
    node_pair.learn(pc, raw)
    assert nodes.get(pc) == before


def test_a_report_with_a_wrong_destination_is_not_used(machine):
    pc = learned(machine)
    node_pair.learn(pc, report(OTHER, "8.8.8.8"))                  # 家の外
    assert address(pc) == ("wol", MAC, CAST)
    for odd in ("", "192.168.1.20", "10.9.9.9"):                     # 読めない・1 台の住所・この機械がつながっていない LAN なら、前の送り先のまま
        node_pair.learn(pc, report(OTHER.upper().replace(":", "-"), odd))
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
def test_an_agent_is_asked_once_a_day_without_holding_up_the_check(machine, monkeypatch, answer, wait):
    pc, seen = machine({"wake": "wol", "mac_address": MAC}, paired="ok"), []
    monkeypatch.setattr(node_ops, "_network_due", {})
    monkeypatch.setattr(node_ops, "paired", lambda node: (True, ""))

    async def go():
        slow = asyncio.Event()

        async def call(node, method, path, **_):
            seen.append(path)
            await slow.wait()
            return answer

        async def no_events(node):
            return []

        monkeypatch.setattr(node_ops, "call", call)
        monkeypatch.setattr(node_ops, "pull_events", no_events)
        for _ in range(3):
            await asyncio.wait_for(node_ops.after_probe(nodes.get(pc), {}), 5)          # 診断が答えなくても、健康確認は終わる
        slow.set()
        await asyncio.gather(*node_ops._network_asking)
        due = node_ops._network_due[(pc, nodes.get(pc)["base_url"])]
        assert seen == ["/diag"] and abs(due - time.monotonic() - wait) < 60
        nodes.update(pc, {"base_url": "http://127.0.0.1:59234/v1"})
        for info in ({"busy": True}, {"info": {"upstream": "controldeck"}}, {}):       # ゲーム中と、自分で知らせてくる AONEXIS には聞かない
            await node_ops.after_probe(nodes.get(pc), info)
        await asyncio.gather(*node_ops._network_asking)
        assert seen == ["/diag"] * 2                                 # 宛先を替えたら聞き直す

    asyncio.run(go())
    assert (address(pc)[2] == CAST) is (answer[0] == 200)
