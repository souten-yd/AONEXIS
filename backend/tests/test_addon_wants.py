"""Add-on の「重い計算をする別の機械を起こしてほしい」（GET /health の見出し X-Control-Deck-Wants）。

目的: 許した Add-on の印だけで、選んだ機械を上限のうちで起こし、起こせない理由は 1 回だけ知らせること。眠らせない力は持たないこと。
  ゲームをする機械・使用中の機械・自動で起こす設定が切の機械・控えの間は、起こさないこと。
評価: 偽の Add-on（MockTransport の応答）と偽の機械（配り先の姿・偽の代理）に、作り物の時計で何時間も見張りを回し、起こした時刻・
  覚え（nodes.json）・知らせを見る。起こす口（node_wake.start）は、結果だけを本物の後始末（_finish）へ渡す偽物に差し替え、合図は送らない。
対象: feature:addons, route:llm-node-wake, route:notify-addon, file:backend/app/addons/wants.py, file:backend/app/addons/health.py, file:backend/app/models_mgmt/node_ops.py
根拠: docs/design-addon-platform-v2.md 9.6・docs/design-power-and-handover.md 2.2（2026-12-28 利用者「要るときだけ起こす」「頻繁な入り切りはしない」）。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_node_wake は起こし方、test_node_ops は眠らせ方、test_addon_health は異常の数え方）。
"""
from __future__ import annotations

import httpx
import pytest

from app.addons import wants
from app.models_mgmt import node_ops, node_status, node_wake, nodes
from app.placement import machines, store, wake
from app.power import policy
from tests.test_addon_contract import addon_manifest
from tests.test_addon_health import _silence_background_health_loop
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.conftest import only_in
from tests.test_node_ops import AONEXIS, _contract_day, _idle_setup, _powers, agent, board, notified, run  # noqa: F401  (fixture)
from tests.test_placement import ASLEEP, machine

HOUR = 3600
CURRENT = {"id": "fake-addon", "name": "偽の Add-on", "enabled": True, "granted_capabilities": [wants.CAPABILITY]}


WAKES = {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "auto_wake": True}


@pytest.fixture()
def world(agent, notified, board, monkeypatch, tmp_path):  # noqa: F811
    """時計と、機械 pc（偽の代理。寝ている・自動で起こす設定は入）。"""
    class World:
        def __init__(self):
            self.t = self.t0 = 2_000_000.0
            self.rows = {"pc": machine("pc", **ASLEEP)}
            self.woke: list[str] = []                   # 起こした機械
            self.at: list[int] = []                     # 起こした時刻（始めからの分）
            self.looked = 0                             # 機械の様子を聞いた回数
            self.outcome: bool | None = True            # 起こした結果。None は、途中で AONEXIS が止まった
            self.reply = {"ok": False}                  # 起こす直前の確認の答え
            self.told, self.fake, self.probe = notified, agent[0], nodes.probe

        def on(self, word="2027-01", **more):
            wants.hear({**CURRENT, **more}, f"compute {word}")

        def watch(self, seconds=0, word="2027-01", step=60):
            """印を出し続けたまま、見張りを回す。"""
            for _ in range(int(seconds // step) or 1):
                self.t += step
                self.on(word)
                run(wants.tick())

        def tags(self):
            return [one["tag"] for one in self.told]

    w = World()
    for name in ("_clock", "_tick_clock"):
        monkeypatch.setattr(wants, name, lambda: w.t)
    monkeypatch.setattr(node_ops, "_clock", lambda: w.t)
    only_in(monkeypatch, node_wake, "time", time=lambda: w.t, monotonic=lambda: w.t)
    only_in(monkeypatch, wake, "time", time=lambda: w.t)

    async def one(node):
        w.looked += 1
        return w.rows[node["id"]]

    async def probe(node):
        return w.reply

    def start(node, *, by=""):
        node_wake._tried(node["id"], by)
        w.woke.append(node["id"])
        w.at.append(round((w.t - w.t0) / 60))
        if w.outcome is not None:
            node_wake._finish(node, {"ok": w.outcome, "error": "", "waited_s": 40.0, "method": "wol"})

    nodes.update("pc", {"power": WAKES})
    nodes.remember("pc", "games", False)
    monkeypatch.setattr(machines, "one", one)
    monkeypatch.setattr(nodes, "probe", probe)
    monkeypatch.setattr(store, "_path", lambda name: tmp_path / name)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)                    # 偽の代理は loopback にいる
    monkeypatch.setattr(node_wake, "start", start)
    nodes.put_raw_setting(wants.KEPT, None)
    wants.reset_for_tests()
    node_wake.reset()
    yield w
    wants.reset_for_tests()
    node_wake.reset()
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
def test_one_mark_wakes_the_machine_once_in_six_hours(world):
    """目的: 印が出続けても、起こすのは 6 時間に 1 回。AONEXIS が再起動しても数え続ける。知らせは出ない。
    評価: 印を出したまま、途中で覚え（メモリ）を捨てて 12 時間回し、起こした時刻を見る。対象: file:backend/app/addons/wants.py。根拠: 設計 9.6 の表。"""
    world.watch(3 * HOUR)
    wants.reset_for_tests()                                                                # 再起動
    world.watch(9 * HOUR)
    assert world.at[0] == 1 and len(world.at) == 2 and 360 <= world.at[1] - world.at[0] <= 366 and world.told == []


def test_changing_the_word_does_not_get_around_the_limits(world):
    """目的: 語を替え続ける Add-on でも、起こすのは 1 日 ADDON_LIMIT 回まで（人の頼みの分を使い切らない）。別の Add-on は頼めるが、機械の 1 日の回数は越えない。
    評価: 1 時間ごとに語を替えて 20 回頼み、続けて別の Add-on が頼む。最後に、機械の回数を使い切らせる。対象: wants._answer・wake.judge。根拠: 1 台の利用の設計の 3.1。"""
    for hour in range(20):
        world.watch(HOUR, word=f"w{hour}", step=600)
    assert len(world.woke) == wake.ADDON_LIMIT and world.tags() == ["addon-fake-addon-wants-addon"] and "4 回" in world.told[0]["body"]
    world.on(id="other-addon")
    run(wants.tick())
    assert len(world.woke) == wake.ADDON_LIMIT + 1 and len(world.told) == 1
    nodes.remember("pc", "wake_tries", [{"at": world.t, "by": ""}] * policy.DAILY_LIMIT)
    world.on(id="third-addon")
    run(wants.tick())
    assert len(world.woke) == wake.ADDON_LIMIT + 1 and world.tags()[-1] == "addon-third-addon-wants-limit"


def test_an_awake_machine_is_left_alone_and_not_counted(world):
    """目的: 起きている機械には何もせず、回数にも数えない。空きメモリが少なくても「起こせない」と言わない。眠ったら、そこで起こす。
    評価: 起きていて空きの無い機械で 2 時間回し、その後に眠らせる。対象: wants._answer・_choose。根拠: 設計 9.6 の表。"""
    world.rows["pc"] = machine("pc", memory_free_gb=0.1)
    world.watch(2 * HOUR)
    assert world.woke == [] and world.told == [] and wants._starts(wants._row("fake-addon")) == []
    world.rows["pc"] = machine("pc", **ASLEEP)
    world.watch(600)
    assert world.woke == ["pc"]


@pytest.mark.parametrize("reply", [{"ok": True}, {"ok": False, "busy": True, "reason": "gaming"}])
def test_a_machine_that_answers_just_before_is_not_woken(world, reply):
    """目的: 健康確認の後に起きてきた機械へ、合図も電源ボタンも送らない。
    評価: 様子は「寝ている」のまま、起こす直前の確認にだけ答える機械。対象: wants._answer。根拠: 2027-01-01 の別の組の評価（remote.rouse と同じ形にする）。"""
    world.reply = reply
    world.watch(HOUR)
    assert world.woke == [] and world.told == []


def test_a_failed_wake_does_not_use_up_the_six_hours(world):
    """目的: 起こせなかった回は 6 時間に数えず、機械の控え（5 分・15 分・1 時間）の後に試し直す。1 日の回数には数える。
    評価: 起こせない機械で 14 時間回し、起こした間隔と知らせを見る。次に、2 回目で起きる機械で同じ事をする。対象: wants._woke・_answer。根拠: 2027-01-01 の別の組の評価。"""
    world.outcome = False
    world.watch(14 * HOUR)
    gaps = [b - a for a, b in zip(world.at, world.at[1:])]
    assert len(world.at) == wake.ADDON_LIMIT and all(least <= gap <= least + 6 for gap, least in zip(gaps, (5, 15, 60)))
    assert world.tags()[-1] == "addon-fake-addon-wants-addon"
    assert [one["kind"] for one in world.told].count("addon_alert") == 1                   # 失敗そのものは、機械の側が 1 回だけ知らせる


def test_waking_on_the_second_try_starts_the_six_hours(world):
    """目的: 失敗の後に起こせたら、起こせた時から 6 時間を数える。評価: 1 回目だけ失敗する機械。対象: wants._woke。根拠: 上の試験と同じ。"""
    world.outcome = False
    world.watch()
    world.outcome = True
    world.watch(6 * HOUR)
    assert len(world.at) == 2 and world.at[1] <= 12
    world.watch(HOUR)
    assert len(world.at) == 3


@pytest.mark.parametrize(("came_up", "woken"), [(True, 1), (False, 2)])
def test_stopping_aonexis_while_waking_says_nothing_wrong(world, came_up, woken):
    """目的: 起こす途中で AONEXIS が再起動しても、「起こせません」と言わない。機械が起きていたと分かれば 6 時間に数え、分からなければもう 1 度だけ試す。
    評価: 結果の残らない回の後に覚え（メモリ）を捨て、起きていた記録の有る・無しで続ける。対象: wants._woke。根拠: 2027-01-01 の別の組の評価。"""
    world.outcome = None
    world.watch()
    if came_up:
        node_ops.log_power("pc", "up", "other", world.t + 30)
    wants.reset_for_tests()
    node_wake.reset()
    world.outcome = True
    world.watch(5 * HOUR)
    assert len(world.woke) == woken and world.told == []


# ---- 起こせない理由の知らせ
def test_no_machine_is_told_only_after_half_an_hour_and_again_after_it_worked(world):
    """目的: 使える機械が無い事は、30 分続いてから 1 回だけ知らせる。何日続いても重ねない。起こせた後にまた無くなったら、もう 1 度知らせる。
    評価: 使用中の機械を、20 分・3 日・起こせた後の 1 時間と続ける。対象: wants._tell・_found。根拠: 2027-01-01 の別の組の評価（使用中や再起動の数分で知らせていた）。"""
    busy = machine("pc", reason="使用中です")
    world.rows["pc"] = busy
    world.watch(20 * 60)
    world.rows["pc"] = machine("pc")
    world.watch(600)
    world.rows["pc"] = busy
    world.watch(20 * 60)
    assert world.told == []
    world.watch(72 * HOUR, step=300)
    assert world.tags() == ["addon-fake-addon-wants-nowhere"] and "使用中です" in world.told[0]["body"]
    world.rows["pc"] = machine("pc", **ASLEEP)
    world.watch(600)
    world.rows["pc"] = busy
    world.watch(8 * HOUR, step=300)
    assert world.woke == ["pc"] and world.tags() == ["addon-fake-addon-wants-nowhere"] * 2


def test_a_reason_told_days_ago_is_told_again(world):
    """目的: 印が 1 日より長く消えていたら、前に知らせた理由は忘れ、次の頼みではまた知らせる。
    評価: 起こせない頼みを 1 時間・印なしで 2 日・また 1 時間。対象: wants._rows。根拠: 2027-01-01 の別の組の評価（期限切れの行の「知らせた」を見ていた）。"""
    nodes.update("pc", {"power": {"auto_wake": False}})
    world.watch(HOUR)
    assert len(world.told) == 1
    wants.hear(CURRENT, "")
    world.t += 48 * HOUR
    world.watch(HOUR)
    assert world.tags() == ["addon-fake-addon-wants-nowhere"] * 2


def test_auto_wake_off_is_respected(world):
    """目的: 機械ごとの「寝ていたら自動で起こす」が切なら、手で選んだ機械でも起こさず、そう知らせる。起きている間は、何も言わない。
    評価: 設定を切にし、起きている・寝ているの順に回す。対象: wants._choose。根拠: 2027-01-01 の別の組の評価（人がいない時間にも電源が入るため）。"""
    nodes.update("pc", {"power": {"auto_wake": False}})
    store.put("run", store.Setting(mode="fixed", machines=["pc"]))
    world.rows["pc"] = machine("pc")
    world.watch(HOUR)
    assert world.told == []
    world.rows["pc"] = machine("pc", **ASLEEP)
    world.watch(HOUR)
    assert world.woke == [] and len(world.told) == 1 and "自動で起こす設定が切です" in world.told[0]["body"]


def test_flapping_the_mark_does_not_ask_the_machines_every_time(world):
    """目的: 印を出し入れする Add-on のために、見張りのたび（30 秒ごと）に機械へ問い合わせない。
    評価: 30 秒ごとに印を外して付け直し、1 時間に様子を聞いた回数を数える。対象: wants.forget。根拠: 2027-01-01 の別の組の評価。"""
    world.rows["pc"] = machine("pc", reason="使用中です")
    for _ in range(120):
        wants.hear(CURRENT, "")
        world.watch(step=30)
    assert world.looked <= 13


def test_nothing_happens_while_this_machine_is_the_standby(world, monkeypatch):
    """目的: 控えの間は、起こさず、知らせも出さない。
    評価: 役を控えにして回し、表に戻して回す。対象: wants.tick。根拠: 2 台で同じ事をしない（standby/role.py）。"""
    from app.standby import role

    active = {"now": True}
    monkeypatch.setattr(role, "is_active", lambda: active["now"])
    world.watch()
    active["now"] = False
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
    (store.Setting(), {"pc": None, "second": True}, ASLEEP, ASLEEP, [], "まだ確かめていない"),
    (store.Setting(), {"pc": False, "second": True}, {"reason": "pc は使用中です（ゲーム中）"}, ASLEEP, [], "ゲーム中"),
    (store.Setting(), {"pc": False, "second": True}, {**ASLEEP, "allows": {"work": False}}, ASLEEP, [], "許可がありません"),
    (store.Setting(wake=False), {"pc": False, "second": True}, ASLEEP, ASLEEP, [], "起こさない設定"),
    (store.Setting(mode="fixed", machines=["local"]), {"pc": False, "second": False}, ASLEEP, ASLEEP, [], "頼まれたコマンド"),
])
def test_the_machine_follows_the_placement_and_is_never_a_gaming_one(world, setting, games, pc, second, woke, why):
    """目的: 起こす機械は配り方の「頼まれたコマンド」に従い、ゲームをする・ゲーム中の・許していない機械は選ばない。無ければ理由を 1 回だけ言う。
    評価: 2 台の姿と設定の表で、起こした機械と知らせの文を見る。対象: wants._choose・_tell。根拠: 設計 9.6 の表。"""
    nodes.create(name="second", base_url="http://127.0.0.1:9/v1", api_key="k", trust="home_lan", trust_ack=True, node_id="second", power=WAKES)
    for node_id, value in games.items():
        nodes.remember(node_id, "games", value)
    store.put("run", setting)
    world.rows = {"pc": machine("pc", **pc), "second": machine("second", **second)}
    world.watch(HOUR)
    assert world.woke == woke
    assert [why in one["body"] for one in world.told] == ([True] if why else [])


# ---- 眠らせる見張りと合わせて
def test_the_mark_does_not_keep_a_machine_awake(world, monkeypatch):
    """目的: 印が出たままでも、使っていない機械はいつもの時間で眠る（眠らせない仕組みを、もう 1 つ作らない）。
    評価: 使われていない偽の機械（待ち 30 分）で本物の見張り（node_ops.idle_tick）を回し、眠る頼みを送った時刻を見る。対象: node_ops.idle_tick。根拠: 設計 2.2。"""
    only_in(monkeypatch, node_ops, "time", monotonic=lambda: world.t)
    monkeypatch.setattr(nodes, "probe", world.probe)                                     # この試験は、本物の確認で偽の代理を見る
    _idle_setup(world.fake, action="suspend", minutes=30, **AONEXIS)
    world.fake.node_body = {"in_use": []}
    world.rows["pc"] = machine("pc")
    for minute in range(1, 60):
        world.t += 60
        world.on()
        run(node_ops.idle_tick())
        if _powers(world.fake):
            break
    assert 30 <= minute <= 32 and world.woke == []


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
