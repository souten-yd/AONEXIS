"""Add-on の「重い計算をする別の機械を起こしてほしい」（GET /health の見出し X-Control-Deck-Wants）。

目的: 許した Add-on の印だけで、選んだ機械を上限のうちで起こし、印が出ている間だけ眠らせないこと。上限を過ぎればふつうに眠り、
  起こさない理由は 1 回だけ知らせること。ゲームをする機械・使用中の機械・控えの間は、起こさないこと。
評価: 偽の Add-on（MockTransport の応答）と偽の機械（配り先の姿・偽の代理）に、作り物の時計で何時間も見張りを回し、起こした回数・
  眠らせた時刻・覚え（nodes.json）・知らせを見る。起こす口（node_wake.start）は記録だけに差し替え、本物の合図は送らない。
対象: feature:addons, route:llm-node-wake, route:notify-addon, file:backend/app/addons/wants.py, file:backend/app/addons/health.py, file:backend/app/models_mgmt/node_ops.py
根拠: docs/design-addon-platform-v2.md 9.6・docs/design-power-and-handover.md 2.2（2026-12-28 利用者「要るときだけ起こす」「頻繁な入り切りはしない」）。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_node_wake は起こし方、test_node_ops は眠らせ方、test_addon_health は異常の数え方）。
"""
from __future__ import annotations

import httpx
import pytest

from app.addons import wants
from app.models_mgmt import node_ops, node_status, node_wake, nodes
from app.placement import machines, store
from tests.test_addon_contract import addon_manifest
from tests.test_addon_health import _silence_background_health_loop
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.test_node_ops import AONEXIS, _contract_day, _idle_setup, _powers, agent, board, notified, run  # noqa: F401  (fixture)
from tests.test_placement import ASLEEP, machine

HOUR = 3600
CURRENT = {"id": "fake-addon", "name": "偽の Add-on", "enabled": True, "granted_capabilities": [wants.CAPABILITY]}


@pytest.fixture()
def world(agent, notified, board, monkeypatch, tmp_path):  # noqa: F811
    """時計と、機械 pc（偽の代理。初めは寝ている）。起こす頼みは記録だけする。"""
    class World:
        now = {"t": 2_000_000.0}
        rows = {"pc": machine("pc", **ASLEEP)}
        woke: list[str] = []
        told, posts, fake = notified, board, agent[0]

        def on(self, word="2027-01", **more):
            wants.hear({**CURRENT, **more}, f"compute {word}")

        def watch(self, seconds=0, word="2027-01", step=60):
            """印を出し続けたまま、見張りを回す。"""
            for _ in range(seconds // step or 1):
                self.now["t"] += step
                self.on(word)
                run(wants.tick())

    w = World()
    w.rows, w.woke, w.now = dict(World.rows), [], dict(World.now)
    for module, name in ((wants, "_clock"), (wants, "_tick_clock"), (node_ops, "_clock")):
        monkeypatch.setattr(module, name, lambda: w.now["t"])

    async def one(node):
        return w.rows[node["id"]]

    monkeypatch.setattr(machines, "one", one)
    monkeypatch.setattr(store, "_path", lambda name: tmp_path / name)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)                    # 偽の代理は loopback にいる
    monkeypatch.setattr(node_wake, "start", lambda node: w.woke.append(node["id"]))
    nodes.put_raw_setting(wants.KEPT, None)
    nodes.remember("pc", "games", False)
    wants.reset_for_tests()
    node_wake.reset()
    yield w
    wants.reset_for_tests()
    nodes.put_raw_setting(wants.KEPT, None)


# ---- 印を聞く
OK = {"status": "healthy", "contract_version": "2.0"}


@pytest.mark.parametrize(("grants", "header", "word"), [
    ([wants.CAPABILITY], "compute 2027-01", "2027-01"),
    (["theme.read"], "compute 2027-01", None),                       # 許していない
    ([wants.CAPABILITY], None, None),
    ([wants.CAPABILITY], "compute", None),                           # 語が無い
    ([wants.CAPABILITY], "compute a, compute b", None),              # 見出しが 2 つ（つながって届く）
    ([wants.CAPABILITY], "compute " + "a" * 41, None),
    ([wants.CAPABILITY], "sleep now", None),
])
def test_only_a_granted_addon_with_the_right_form_is_believed(monkeypatch, tmp_path, grants, header, word):
    """目的: 許していない Add-on・形の違う見出しを信じない。印を外す・無効にすると、すぐ忘れる。一時の失敗では忘れない。
    評価: 偽の Add-on の応答を、本物の健康確認（health.recheck・poll_once）で読ませ、覚えた印を見る。対象: file:backend/app/addons/health.py。根拠: ファイルの冒頭。"""
    from app.addons import health, registry
    from app.addons.schema import parse_manifest

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()
    _silence_background_health_loop(monkeypatch, health)
    registry.install(parse_manifest({**addon_manifest(), "host_capabilities": ["theme.read", wants.CAPABILITY]}))
    registry.set_enabled("fake-addon", True, grants)
    answers = [httpx.Response(200, json=OK, headers={wants.HEADER: header} if header else {}), httpx.Response(503), httpx.Response(200, json=OK)]

    async def scenario():
        seen = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: answers.pop(0))) as client:
            for _ in range(3):
                await health.recheck("fake-addon", client)
                seen.append(wants._marks["fake-addon"].word if wants._marks else None)
            wants.hear(CURRENT, "compute again")
            registry.set_enabled("fake-addon", False)
            await health.poll_once(client)
        return seen

    assert run(scenario()) == [word, word, None]
    assert not wants._marks
    health.reset_for_tests()


# ---- 起こす・上限
def test_one_mark_wakes_the_machine_once_in_six_hours_and_holds_it_for_two(world):
    """目的: 印が出続けても、起こすのは 6 時間に 1 回・眠らせないのは 2 時間まで。知らせは 1 回。AONEXIS が再起動しても数え続ける。
    評価: 印を出したまま 10 時間回し、起こした回数・眠らせない理由の有無・知らせの数を見る。対象: file:backend/app/addons/wants.py。根拠: 設計 9.6 の表。"""
    world.watch()
    assert world.woke == ["pc"] and "偽の Add-on" in wants.holding("pc")[0] and wants.holding("other") == []
    world.watch(2 * HOUR - 120)
    assert wants.holding("pc") and world.told == []
    world.watch(120)
    assert wants.holding("pc") == [] and [one["tag"] for one in world.told] == ["addon-fake-addon-wants-limit"]
    assert [post["body"]["event"] for post in world.posts] == ["node_wake_limited"]
    wants.reset_for_tests()                                                                # 再起動
    world.watch(3 * HOUR)
    assert world.woke == ["pc"]
    world.watch(5 * HOUR)
    assert world.woke == ["pc", "pc"] and len(world.told) == 1


def test_the_hold_ends_when_the_mark_goes_away(world):
    """目的: 計算が終わって印が消えたら、上限を待たずに眠れる。健康確認が途絶えても、5 分で眠れる。
    評価: 起こした後に、印を外す・何も聞かないまま時間を進める。対象: wants.holding。根拠: ファイルの冒頭。"""
    world.watch()
    world.now["t"] += 240
    assert wants.holding("pc")
    world.now["t"] += 120
    assert wants.holding("pc") == []
    world.on()
    assert wants.holding("pc")
    wants.hear(CURRENT, "")
    assert wants.holding("pc") == []


def test_changing_the_word_does_not_get_around_the_limits(world):
    """目的: 語を替え続ける Add-on でも、1 日に起こすのは 4 回まで。機械を 12 回眠らせた日は起こさない。
    評価: 1 時間ごとに語を替えて 20 回頼む。次の Add-on には、12 回眠った記録のある機械だけを見せる。対象: wants._answer。根拠: 設計 9.6 の表。"""
    for hour in range(20):
        world.watch(HOUR, word=f"w{hour}", step=600)
    assert len(world.woke) == wants.PER_DAY and [one["tag"] for one in world.told] == ["addon-fake-addon-wants-day"]
    nodes.remember("pc", "power_log", [{"at": world.now["t"] - n * 600, "what": "sleep", "by": "auto"} for n in range(12, 0, -1)])
    world.on(id="other-addon")
    run(wants.tick())
    assert len(world.woke) == wants.PER_DAY and world.told[-1]["tag"] == "addon-other-addon-wants-sleeps"


def test_an_awake_machine_is_only_kept_awake(world):
    """目的: 起きている機械には合図を送らず、眠らせないだけにする。空きメモリが少なくても「起こせない」と言わない。
    評価: 起きていて空きの無い機械で 1 回回す。対象: wants._choose。根拠: 設計 9.6 の表。"""
    world.rows["pc"] = machine("pc", memory_free_gb=0.1)
    world.watch()
    assert world.woke == [] and wants.holding("pc") and world.told == []


def test_a_failed_wake_is_told_by_the_machine_and_not_repeated(world):
    """目的: 起こせなかった知らせは node_wake の 1 回だけ。控えている間は起こさず、上限の知らせも重ねない。
    評価: 失敗の覚えのある機械に、印を出し続ける。対象: wants._answer・node_wake.backing_off。根拠: 「理由は 1 回だけ」。"""
    nodes.remember("pc", "wake_fails", 1)
    nodes.remember("pc", "wake_failed_at", node_wake.time.time())
    world.watch()
    assert world.woke == [] and world.told == []
    node_wake._failed_until["pc"] = 0.0                                                    # 控える時間が過ぎた
    world.watch(5 * HOUR)
    assert world.woke == ["pc"] and world.told == []


def test_nothing_happens_while_this_machine_is_the_standby(world, monkeypatch):
    """目的: 控えの間は、起こさず、眠らせない理由にもせず、知らせも出さない。
    評価: 役を控えにして回し、表に戻して回す。対象: wants.tick・holding。根拠: 2 台で同じ事をしない（standby/role.py）。"""
    from app.standby import role

    active = {"now": True}
    monkeypatch.setattr(role, "is_active", lambda: active["now"])
    world.watch()
    active["now"] = False
    assert wants.holding("pc") == []
    world.watch(7 * HOUR)
    assert world.woke == ["pc"] and world.told == []
    active["now"] = True
    world.watch(HOUR)
    assert world.woke == ["pc", "pc"]


# ---- どの機械か
FIXED = store.Setting(mode="fixed", machines=["local", "second", "pc"])


@pytest.mark.parametrize(("setting", "games", "pc", "second", "woke", "why"), [
    (store.Setting(), {"pc": True, "second": False}, ASLEEP, ASLEEP, ["second"], ""),
    (store.Setting(), {"pc": False, "second": False}, {**ASLEEP, "wake_s": 30}, {**ASLEEP, "wake_s": 90}, ["pc"], ""),
    (FIXED, {"pc": False, "second": False}, ASLEEP, ASLEEP, ["second"], ""),                         # 選んだ順
    (FIXED, {"pc": None, "second": True}, ASLEEP, ASLEEP, ["pc"], ""),                               # 申告しない版は、選んであれば使う
    (store.Setting(), {"pc": None, "second": True}, ASLEEP, ASLEEP, [], "まだ確かめていません"),
    (store.Setting(), {"pc": False, "second": True}, {"reason": "pc は使用中です（ゲーム中）"}, ASLEEP, [], "ゲーム中"),
    (store.Setting(), {"pc": False, "second": True}, {**ASLEEP, "allows": {"work": False}}, ASLEEP, [], "許可がありません"),
    (store.Setting(wake=False), {"pc": False, "second": True}, ASLEEP, ASLEEP, [], "起こさない設定"),
    (store.Setting(mode="fixed", machines=["local"]), {"pc": False, "second": False}, ASLEEP, ASLEEP, [], "頼まれたコマンド"),
])
def test_the_machine_follows_the_placement_and_is_never_a_gaming_one(world, setting, games, pc, second, woke, why):
    """目的: 起こす機械は配り方の「頼まれたコマンド」に従い、ゲームをする・ゲーム中の・許していない機械は選ばない。無ければ理由を 1 回だけ言う。
    評価: 2 台の姿と設定の表で、起こした機械と知らせの文を見る。対象: wants._choose・_tell。根拠: 設計 9.6 の表。"""
    nodes.create(name="second", base_url="http://127.0.0.1:9/v1", api_key="k", trust="home_lan", trust_ack=True, node_id="second")
    for node_id, value in games.items():
        nodes.remember(node_id, "games", value)
    store.put("run", setting)
    world.rows = {"pc": machine("pc", **pc), "second": machine("second", **second)}
    world.watch(HOUR)
    assert world.woke == woke
    assert [why in one["body"] for one in world.told] == ([True] if why else [])


# ---- 眠らせる見張りと合わせて
def test_the_idle_watch_waits_for_the_mark_and_then_sleeps_as_usual(world, monkeypatch):
    """目的: 印が出ている間は「使っていないので眠らせる」を止め、2 時間を過ぎたら、待ち直さずにふつうに眠らせる。
    評価: 使われていない偽の機械（待ち 30 分）で本物の見張り（node_ops.idle_tick）を回し、眠る頼みを送った時刻を見る。対象: node_ops._idle_one。根拠: 設計 2.2。"""
    from tests.conftest import only_in

    only_in(monkeypatch, node_ops, "time", monotonic=lambda: world.now["t"])
    _idle_setup(world.fake, action="suspend", minutes=30, **AONEXIS)
    nodes.remember("pc", "games", False)
    world.fake.node_body = {"in_use": []}
    world.rows["pc"] = machine("pc")

    def slept(limit):
        for minute in range(1, limit + 1):
            world.now["t"] += 60
            world.on()
            run(node_ops.idle_tick())
            if _powers(world.fake):
                return minute
        return None

    assert slept(118) is None and "計算に使う" in node_ops.idle_wait("pc")[0]
    assert slept(5) is not None and world.woke == []


@pytest.mark.parametrize(("info", "games"), [
    ({"agent_version": "1", "upstream": ""}, True),                  # 代理だけの機械（ゲーム用 PC の形）
    ({"agent_version": "1", "upstream": "controldeck", "games": False}, False),
    ({"games": True}, True), ({"games": False}, False), ({"version": "0.1"}, None),
])
def test_a_machine_tells_whether_it_is_for_games(info, games):
    """目的: ゲームをする機械かを、本人の申告と代理の形から決め、分からないときは決めつけない。評価: 自己紹介の形の表。対象: nodes._games。根拠: 設計 9.6。"""
    assert nodes._games(info) is games


def test_the_answer_of_the_machine_is_remembered_while_it_sleeps(agent, monkeypatch):  # noqa: F811
    """目的: 番人が入の機械が名乗り、司令塔がそれを覚える（寝ている間に選ぶため）。
    評価: 番人の設定を入れて自己紹介を作り、その答えを返す偽の機械を健康確認する。対象: node_status.build・nodes.probe。根拠: 設計 9.6。"""
    from app.config import get_config

    monkeypatch.setattr(get_config().guard, "enabled", True)
    a, node = agent
    a.status, a.node_body = {**a.status, **AONEXIS}, node_status.build()
    assert a.node_body["node"]["games"] is True
    run(nodes.probe(node))
    assert nodes.get("pc")["games"] is True
