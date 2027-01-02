"""寝ている機械を起こしてよいか（placement/wake.py の表 1 つ）と、「聞いてから」がどの道でも同じ形で返ること。

目的: 起こす道（会話・重い仕事の裏起こし・コマンドと試験・借りた Add-on・Add-on の頼み・予約・控えの写し）が同じ表に従い、次を守ること。
  (1) 設定を選ぶ前は、道ごとに前の版のとおり (2) 選んだ後は新しい設定だけに従う (3) 回数は機械ごとの 1 本で、人が「起こす」を押した回だけは止めない
  (4) 予約と控えの写しは「起こさない」でも止まらない (5) ゲームをする機械と、まだ分からない機械は最後に使い、起こすのは人が押したときか、
  人の待つ仕事に要る訳を 1 文で言えるときだけ（訳は様子と監査に残す）
  (6) 起こす前・家の外へ送る前に聞く決まりなら、起こさず・送らずに needs_ask を返す。人の待っていない仕事は聞かず、起こさず、送らない
評価: 表は judge に値を渡して全部の行を見る。道は、模擬の別の機械（本物の HTTP）と、起こす手段・外への通信の作り物で、起こした数・送った数・答えの形を見る。
対象: file:backend/app/placement/wake.py, file:backend/app/placement/asks.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/gateway.py,
  file:backend/app/addons/remote.py, file:backend/app/placement/choose.py, file:backend/app/jobs/service.py
根拠: docs/design-one-computer.md の 3 節・3.1（2027-01-02）。直す前は、起こしてよいかの判定が 18 か所にあり、回数の数えが 2 つあった。
  同じ観点の試験は無い（test_placement_prefs は設定と口、test_node_wake は起こし方、test_addon_wants は Add-on の印の間隔）。
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app.addons import remote
from app.models_mgmt import cloud, node_router, node_wake, nodes
from app.placement import asks, choose, machines, pick, prefs, store, wake
from app.placement.wake import ADDON, BACKGROUND, BOOKED, BORROW, HAND, HEAVY, LLM, PERSON, WANT, WORK, Facts
from app.power import policy
from tests.test_assistant_anywhere import CHAT, HERE, _reach, _stood, busy_mac, mac  # noqa: F401 - fixture
from tests.test_cloud_models import _configure, _gateway_headers, _Upstream
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture
from tests.test_pc_llm_from_mac import AUTO_WAKE, POWER, _join, _send, _sleep, _waker, no_local_models, peers  # noqa: F401 - fixture
from tests.test_placement import ASLEEP, machine

OFF = {**POWER, "auto_wake": False}


@pytest.fixture()
def want(monkeypatch, tmp_path):
    """設定「休んでいる機械」「家の外の AI」を、この試験だけのファイルに置く。"""
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    asks.reset_for_tests()
    yield lambda **chosen: store.put_raw("prefs", chosen)
    asks.reset_for_tests()


# ---- 表 ----
@pytest.mark.parametrize("way", [LLM, HEAVY, WORK, BORROW, WANT])
@pytest.mark.parametrize(("who", "one", "auto", "ask", "never"), [
    (PERSON, Facts(), "", "ask", "never"),
    (PERSON, Facts(auto=True), "", "ask", "never"),                          # 機械ごとの前の「自動で起こす」は、もう見ない
    (PERSON, Facts(kept=True), "kept", "kept", "kept"),                      # 例外として残す
    (PERSON, Facts(games=True, auto=True), "games", "games", "games"),
    (PERSON, Facts(games=None), "unsure", "unsure", "unsure"),
    (BOOKED, Facts(), "", "", ""),                                           # 予約と控えの写しは止めない
    (BOOKED, Facts(kept=True), "", "", ""),
    (BOOKED, Facts(games=True), "games", "games", "games"),
    (BOOKED, Facts(games=None), "unsure", "unsure", "unsure"),
    (ADDON, Facts(auto=True), "", "", ""),                                   # 機械ごとの許し
    (ADDON, Facts(), "off", "off", "off"),
    (ADDON, Facts(auto=True, kept=True), "kept", "kept", "kept"),
    (ADDON, Facts(auto=True, games=True), "games", "games", "games"),
    (BACKGROUND, Facts(auto=True), "background", "background", "background"),
    (BACKGROUND, Facts(auto=True, waking=True), "background", "background", "background"),
    (HAND, Facts(games=True, kept=True, failing=True, count=99), "", "", ""),
])
def test_after_choosing_every_road_follows_one_table(way, who, one, auto, ask, never):
    """目的: 設定を選んだ後は、どの道で頼んでも同じ答え。評価: 設計 3.1 の表の行 × ゲームをする機械 × 設定の 3 つを、道の全部で見る。聞けるのは人が待っているときだけ。"""
    for setting, code in (("auto", auto), ("ask", ask), ("never", never)):
        answer = wake.judge(one, who, setting, way, named=True, allowed=False)
        assert (answer.ok, answer.code) == (not code, code), setting
        assert answer.ask == (who == PERSON and setting != "never" and bool(code)), setting


@pytest.mark.parametrize(("way", "who", "one", "more", "code"), [
    (LLM, PERSON, Facts(auto=True), {}, ""), (LLM, PERSON, Facts(), {}, "off"),
    (LLM, PERSON, Facts(auto=True, games=True), {}, ""),                     # 人が「自動で起こす」を入れたゲームの機械は、会話では起こしていた
    (LLM, BACKGROUND, Facts(auto=True), {}, "background"), (LLM, ADDON, Facts(auto=True), {}, ""),
    (HEAVY, PERSON, Facts(auto=True), {}, ""), (HEAVY, PERSON, Facts(auto=True, games=True), {}, "games"), (HEAVY, PERSON, Facts(), {}, "off"),
    (WORK, PERSON, Facts(), {}, ""), (WORK, PERSON, Facts(), {"allowed": False}, "never"),
    (WORK, PERSON, Facts(games=True), {}, "games"), (WORK, PERSON, Facts(games=True, auto=True), {}, ""), (WORK, PERSON, Facts(games=True), {"named": True}, ""),
    (WORK, PERSON, Facts(games=None), {}, "unsure"),                         # ここだけは前と違う（前は起こしていた）
    (WORK, BOOKED, Facts(), {}, ""),
    (BORROW, PERSON, Facts(games=True), {}, ""), (BORROW, BOOKED, Facts(), {}, ""),
    (WANT, ADDON, Facts(auto=True), {}, ""), (WANT, ADDON, Facts(), {"named": True}, "off"), (WANT, ADDON, Facts(auto=True, games=True), {"named": True}, "games"),
    (WANT, ADDON, Facts(auto=True, games=None), {}, "unsure"), (WANT, ADDON, Facts(auto=True, games=None), {"named": True}, ""),
    (WANT, ADDON, Facts(auto=True), {"allowed": False}, "never"),
])
def test_before_choosing_each_road_stays_as_it_was(way, who, one, more, code):
    """目的: 設定を選んでいない利用者の動きを、黙って変えない。評価: 前の版の道ごとの決まりを表にして見る。起こさない設定（wake=False）は、どの道でも効く。"""
    answer = wake.judge(one, who, None, way, **more)
    assert (answer.ok, answer.code, answer.ask) == (not code, code, False)


@pytest.mark.parametrize("setting", [None, "auto"])
def test_the_count_is_one_per_machine_and_only_a_person_goes_past_it(setting):
    """目的: 1 日の回数は、だれの頼みでもどの道でも同じ所で止まり、人が「起こす」を押したときだけ通る。もう起こしている機械を待つのは止めない。さっき起こせなかった機械は控える。"""
    full = Facts(auto=True, count=policy.DAILY_LIMIT)
    for way, who in ((LLM, PERSON), (HEAVY, PERSON), (WORK, PERSON), (WORK, BOOKED), (BORROW, BOOKED), (WANT, ADDON)):
        answer = wake.judge(full, who, setting, way)
        assert (answer.code, answer.ask) == ("limit", who == PERSON) and str(policy.DAILY_LIMIT) in answer.text
        assert wake.judge(full._replace(count=policy.DAILY_LIMIT - 1), who, setting, way).ok and wake.judge(full._replace(waking=True), who, setting, way).ok
        assert wake.judge(Facts(auto=True, failing=True), who, setting, way).code == "failed"
    used = Facts(auto=True, asked=wake.ADDON_LIMIT)                          # Add-on 1 つの分だけが先に止まる。人と予約の頼みは通る
    assert wake.judge(used, ADDON, setting, WANT).code == wake.judge(used, ADDON, setting, LLM).code == "addon"
    assert wake.judge(used._replace(asked=wake.ADDON_LIMIT - 1), ADDON, setting, WANT).ok and wake.judge(used, PERSON, setting, LLM).ok and wake.judge(used, BOOKED, setting, WORK).ok
    assert wake.judge(full, HAND, setting).ok and wake.judge(Facts(wakeable=False), HAND, setting).code == "unwakeable"


def test_every_try_is_counted_once_at_the_one_place_that_wakes(mac, peers, monkeypatch):
    """目的: どの道で起こしても、起きなかった回も、1 か所（node_wake）で 1 回だけ、だれの Add-on の頼みかを付けて数える。1 日たった回は忘れる。
    評価: 起きない機械を、人の頼み（ゲートウェイの道）と Add-on の用途で 1 回ずつ起こす。"""
    peer = peers()
    node = _join(peer, power={**AUTO_WAKE, "wake_timeout_s": 10})
    _sleep(peer)
    sent, real = [], nodes.normalize_power
    monkeypatch.setattr(node_wake, "_send_udp", lambda *args: sent.append(args))
    monkeypatch.setattr(nodes, "normalize_power", lambda *args: {**real(*args), "wake_timeout_s": 0.2})
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.05)

    async def ask(usage):
        node_router.mark_background(None, usage)
        return await node_router.wake_asleep("pc-main", [nodes.get("pc")])

    for usage in ("assistant", "addon:fake-addon"):
        assert asyncio.run(ask(usage)) is False
        node_wake.reset()                                        # 起こせなかった後の控えを忘れる（覚えの分も）
        nodes.remember("pc", "wake_fails", 0)
    assert [one["by"] for one in nodes.get("pc")["wake_tries"]] == ["", "fake-addon"] and len(sent) == 2
    assert wake.facts(node).asked == 0 and wake.facts(nodes.get("pc"), "fake-addon")[-2:] == (2, 1) and wake.facts(nodes.get("pc"), "other").asked == 0
    nodes.remember("pc", "wake_tries", [{"at": time.time() - policy.DAY_S - 5, "by": ""}, {"at": time.time() - 5, "by": ""}])
    assert wake.facts(nodes.get("pc")).count == 1
    node_wake.reset()


# ---- ゲームをする機械（要る訳があるときだけ） ----
GAMING = {**ASLEEP, "facts": {"games": True}}
LINUX = choose.Needs(os="linux")
WHY = "ほかに起きていません"


@pytest.mark.parametrize("games", [True, None])
@pytest.mark.parametrize("way", [LLM, HEAVY, WORK, BORROW])
def test_a_gaming_machine_is_woken_only_for_a_reason(way, games):
    """目的: ゲームをする機械も、人の待つ仕事に要る訳があれば起こせる。設定・機械ごとの「起こさない」・回数は、ほかの機械と同じに効く。予約・Add-on・背景は、訳があっても起こさない。
    評価: 訳のある・なしを、設定の 3 つと、だれの頼みかで見る。根拠: 利用者「判断AIが必要だと判断したら起こして良い」（2027-01-02）。"""
    one = Facts(games=games, auto=True)
    for setting, code, ask in (("auto", "", False), ("ask", "ask", True), ("never", "never", False)):
        answer = wake.judge(one, PERSON, setting, way, need=WHY)
        assert (answer.ok, answer.code, answer.ask, answer.need) == (not code, code, ask, WHY) and answer.text.startswith(WHY if code else "")
        assert wake.judge(one, PERSON, setting, way).code == ("games" if games else "unsure")
        for who in (BOOKED, ADDON, BACKGROUND):
            refused = wake.judge(one, who, setting, way, need=WHY)
            assert not refused.ok and refused.need == ""
    assert wake.judge(one._replace(kept=True), PERSON, "auto", way, need=WHY).code == "kept"
    for setting in (None, "auto"):
        assert wake.judge(one._replace(count=policy.DAILY_LIMIT), PERSON, setting, way, need=WHY).code == "limit"
    assert wake.judge(Facts(games=games), PERSON, None, WORK, need=WHY).ok and not wake.judge(Facts(games=games), PERSON, None, WORK, need=WHY, allowed=False).ok


TIMES = {(f"t{n}", "local"): 100.0 for n in range(40)}


@pytest.mark.parametrize(("label", "rows", "tasks", "past", "woken", "why"), [
    ("起きている機械で足りる", [machine(), machine("game", **GAMING)], 4, TIMES, [], ""),
    ("起きている機械に無い物が要る", [machine(os="mac"), machine("game", **GAMING)], LINUX, {}, ["game"], "Linux が要ります"),
    ("先に推論の機械を起こす", [machine(os="mac"), machine("game", **GAMING), machine("pc", **ASLEEP)], LINUX, {}, [], ""),
    ("推論の機械では足りない大きさ", [machine(), machine("pc", **ASLEEP), machine("game", **{**GAMING, "memory_total_gb": 256})], choose.Needs(memory_gb=100), {}, ["game"], "メモリが足りません"),
    ("埋まっていて、起こしてもはっきり早い", [machine(), machine("game", **GAMING)], 40, TIMES, ["game"], "起こす時間を足しても早く終わります"),
    ("埋まっているが、長さが分からない", [machine(), machine("game", **GAMING)], 40, {}, [], ""),
    ("埋まっているが、起きるまでが長い", [machine(), machine("game", **GAMING, wake_s=3000)], 40, TIMES, [], ""),
    ("ゲーム中は使わない", [machine(os="mac"), machine("game", facts={"games": True}, reason="使用中です（ゲーム）")], LINUX, {}, [], ""),
    ("今日の回数を使い切った", [machine(os="mac"), machine("game", **{**GAMING, "facts": {"games": True, "count": policy.DAILY_LIMIT}})], LINUX, {}, [], ""),
], ids=lambda value: value if isinstance(value, str) else "")
def test_the_choice_uses_a_gaming_machine_last_and_says_why(label, rows, tasks, past, woken, why):
    """目的: 起きている機械 → 推論の機械 → ゲームをする機械の順に使い、ゲームをする機械は、ほかで出来ないか、はっきり早いときだけ。訳を残す。
    評価: 機械の姿と仕事を変えて選び、「聞いてから」では起こさずに聞き、「起こさない」では聞きもしないことも見る。対象: choose._need。"""
    jobs = [choose.Task(f"t{n}") for n in range(tasks)] if isinstance(tasks, int) else [choose.Task("t0", tasks)]
    for setting in (None, "auto", "ask", "never"):
        found = choose.choose(rows, jobs, store.Setting(), past=past, by=choose.By(PERSON, setting))
        used = [one for one in found.machines if one == "game"]
        assert used == (woken if setting in (None, "auto") else []), setting
        needed = bool(woken) or "回数" in label
        assert ("game" in found.need) == needed or setting == "never"            # 「起こさない」なら、先に起こす機械も使えない
        assert ("game" in found.ask) == (needed and setting != "never" and ("回数" in label or setting == "ask"))
        if woken:
            assert why in found.need["game"] and (why in found.why if used else why in found.refused["game"])
    for who in (BOOKED, ADDON, BACKGROUND):
        assert "game" not in choose.choose(rows, jobs, store.Setting(), past=past, by=choose.By(who, "auto")).machines


def test_a_model_only_a_gaming_machine_has_wakes_it_and_leaves_the_reason(mac, peers, monkeypatch, want, caplog):
    """目的: 名指しのモデルがゲームをする機械にしか無ければ、起こして訳を様子と監査に残す。起きている機械にもあれば起こさない。
    人が「寝ていたら自動で起こす」を切にした機械は起こさない（はじめから切の機械とは見分ける）。その切を、割り当てが勝手に入へ戻さない。
    評価: 眠っている機械へ頼み、起こす合図の数・覚え・監査の行を見る。"""
    from app.models_mgmt import usage_placement

    peer = peers()
    _join(peer, power=OFF)
    nodes.remember("pc", "games", True)
    _sleep(peer)
    sent, real = [], nodes.normalize_power
    monkeypatch.setattr(node_wake, "_send_udp", lambda *args: sent.append(args))
    monkeypatch.setattr(nodes, "normalize_power", lambda *args: {**real(*args), "wake_timeout_s": 0.2})
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.05)

    async def ask(model="pc-main"):
        node_router.mark_background(None, "assistant")
        return await node_router.wake_asleep(model, [nodes.get("pc")])

    def turn(**power):
        nodes.update("pc", {"power": power})
        return wake.facts(nodes.get("pc")).kept

    want(wake="auto")
    with caplog.at_level("WARNING"):
        asyncio.run(ask())
    assert len(sent) == 1 and "pc-main を動かせる機械が、ほかに起きていません" in nodes.view(nodes.get("pc"))["wake_why"]
    assert any("result=needed why=pc-main" in row.getMessage() for row in caplog.records)
    node_wake.reset()
    nodes.remember("pc", "wake_fails", 0)
    with monkeypatch.context() as patch:
        patch.setattr(node_router, "_local_candidate", lambda model: node_router.Candidate(nodes.LOCAL_ID, None, True, 1, 0.0, False, 0.0, True))
        asyncio.run(ask())
    assert len(sent) == 1
    assert not turn(wake_port=9, auto_wake=False)                # はじめから切のまま保存しても、人が決めた切とは数えない
    assert not turn(auto_wake=True) and turn(auto_wake=False)
    asyncio.run(ask())
    assert len(sent) == 1
    store.put_raw("prefs", None)
    usage_placement._wake_when_used([{"node": "pc", "model": "pc-main", "when": []}], set())  # noqa: SLF001
    assert wake.facts(nodes.get("pc")).kept and not turn(auto_wake=True)
    node_wake.reset()


@pytest.mark.parametrize(("text", "busy", "woken"), [("長" * 9000, False, ["pc"]), ("短い", False, []), ("長" * 9000, True, [])])
def test_heavy_work_wakes_a_gaming_machine_only_when_nothing_else_fits(busy_mac, want, text, busy, woken):  # noqa: F811
    """目的: 重い仕事の裏起こしで、ゲームをする機械は、依頼の収まるモデルがほかに無いときだけ。枠が埋まっているだけ・ゲーム中なら起こさない。評価: 依頼の長さとゲーム中かを変える。"""
    nodes.remember("pc", "games", True)
    want(wake="auto")
    if busy:
        nodes.report_busy(nodes.get("pc"))
    assert _reach("research", text=text) == ["local"] and busy_mac[1] == woken


# ---- 会話と割り当ての AI ----
def test_a_chat_asks_and_goes_on_here_and_yes_wakes_it(mac, peers, admin_client, monkeypatch, want):
    """目的: 「聞いてから」では、起こさずにこの機械で答え、問いを残す。代わりに答えない設定なら、止まって needs_ask を返す。「起こさない」なら聞きもしない。背景の仕事は聞かない。
    評価: 眠っている推論 PC のモデルを名指しした会話を、設定を変えて送り、起こした数・答えの形・台帳を見る。"""
    peer = peers()
    _join(peer, power=OFF)                                     # 前の版の「自動で起こす」は切
    nodes.remember("pc", "games", False)
    _sleep(peer)
    calls = _waker(monkeypatch, None)
    want(wake="ask")
    assert _send(admin_client, {**CHAT, "X-LLM-Priority": "background"}).status_code == 503 and asks.listing(0, everyone=True) == []
    assert _stood(_send(admin_client, CHAT)) == (HERE, "mac-main", "pc;down") and calls == []
    assert [(one["what"], one["target"]) for one in asks.listing(0, everyone=True)] == [("wake", "pc")]
    store.put("llm", store.Setting(unavailable="refuse"))
    refused = _send(admin_client, CHAT)
    detail = refused.json()["detail"]
    assert (refused.status_code, detail["code"], detail["ask"]["target"]) == (409, asks.CODE, "pc") and "起こす前に聞く設定です" in detail["message"] and calls == []
    assert asks.said(refused.text) == detail["message"]
    asks.reset_for_tests()
    want(wake="never")
    assert _send(admin_client, CHAT).status_code == 503 and asks.listing(0, everyone=True) == [] and calls == []
    want(wake="auto")
    _send(admin_client, CHAT)
    assert calls == ["pc"]                                       # 選んだ後は、機械ごとの前の設定（切）を見ない


@pytest.mark.parametrize(("setting", "woken", "asked"), [(None, 1, 0), ("auto", 1, 0), ("ask", 0, 1), ("never", 0, 0)])
def test_heavy_work_asks_instead_of_waking(busy_mac, want, setting, woken, asked):  # noqa: F811
    """目的: 重い仕事の裏起こしも同じ設定に従い、どの答えでも、この機械で続ける。"""
    _free, started, _revive = busy_mac
    nodes.remember("pc", "games", False)
    if setting:
        want(wake=setting)
    assert _reach("research") == ["local"] and (len(started), len(asks.listing(0, everyone=True))) == (woken, asked)


# ---- コマンド・試験・チーム ----
@pytest.mark.parametrize(("setting", "kind", "machines", "asked"), [
    ("auto", "auto", ["pc", "local"], []), ("ask", "auto", ["local"], ["pc"]), ("never", "auto", ["local"], []),
    ("auto", "fixed", ["pc"], []), ("ask", "fixed", [], ["pc"]), ("never", "fixed", [], []),
])
def test_work_goes_on_here_when_it_can_and_asks(setting, kind, machines, asked):
    """目的: コマンドと試験は、起こす前に聞く決まりなら起きている機械で続け、起こせば使う機械を ask に出す。動かせる機械が無ければ、ask だけが残る（断りは run.refused）。"""
    from app.work import run

    chosen = store.Setting(spread="many") if kind == "auto" else store.Setting(mode="fixed", machines=["pc"])
    found = choose.choose([machine(), machine("pc", **ASLEEP, cores=64)], [choose.Task(f"t{n}") for n in range(200)], chosen, by=choose.By(PERSON, setting))
    assert sorted(found.machines) == sorted(machines) and found.ask == asked
    if not machines:
        refusal = run.refused(found, [{"id": "q"}] if asked else [])
        assert refusal.ask == ({"id": "q"} if asked else None) and (asks.HOW in str(refusal)) == bool(asked)


def test_booked_work_wakes_even_when_the_setting_says_never():
    """目的: 予約で動くコマンドは、「起こさない」でも止めない。"""
    found = choose.choose([machine("pc", **ASLEEP)], [choose.Task()], store.Setting(mode="fixed", machines=["pc"]), by=choose.By(BOOKED, "never"))
    assert found.machines == ["pc"] and found.ask == []


def test_a_job_keeps_who_was_waiting_when_it_was_made():
    """目的: 順番を待った Job も、作った時の「人が待っているか」で起こしてよいかが決まる。前に終わった Job の印を引き継がない。
    評価: 予約の中と人の頼みから Job を交互に作り、中で見える印を並べる。対象: jobs._run_job。根拠: Job は、前の Job の終わりから始まることがある。"""
    from app.jobs import service as jobs

    seen = []

    async def go():
        made = []
        for quiet in (True, False, True, False, False, True):
            async def runner(_job, quiet=quiet):
                await asyncio.sleep(0)
                seen.append((quiet, node_router.work_for()))

            token = node_router.unattended() if quiet else None
            made.append(jobs.create("test.wake", "印を見る", runner))
            if token is not None:
                token.var.reset(token)
        await asyncio.gather(*(job.task for job in made if job.task is not None))
        while any(job.status in ("queued", "running") for job in made):
            await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(go(), 20))
    assert len(seen) == 6 and all(who == (BOOKED if quiet else PERSON) for quiet, who in seen)


# ---- 決まった相手に頼む（借りた Add-on・チーム・控えの写し）----
def test_asking_another_machine_follows_the_setting_but_the_copy_does_not_stop(mac, peers, monkeypatch, want):  # noqa: F811
    """目的: 借りた Add-on とチームは「聞いてから」なら起こさず needs_ask、「起こさない」なら理由を出す。予約と控えの写しは起こす。選ぶ前は、機械ごとの設定が切でも起こす。"""
    peer = peers()
    node = _join(peer, power=OFF)
    nodes.remember("pc", "games", False)
    _sleep(peer)
    woke, whys = [], []

    async def up(node, **more):
        woke.append(node["id"])
        whys.append(more.get("why", ""))
        return {"ok": True, "error": "", "waited_s": 1.0}

    monkeypatch.setattr(node_wake, "wake", up)

    def rouse(**more):
        woke.clear()
        try:
            asyncio.run(remote.rouse(node, "応答がありません", lambda _said: None, **more))
        except remote.RemoteError as exc:
            return exc.code, exc.data.get("ask", {}).get("target"), len(woke)
        return "", None, len(woke)

    assert rouse() == ("", None, 1)
    want(wake="ask")
    assert rouse(owner=7) == (asks.CODE, "pc", 0) and len(asks.listing(7, everyone=False)) == 1
    want(wake="never")
    assert rouse() == ("lender_unreachable", None, 0) and rouse(who=BOOKED) == ("", None, 1)
    token = node_router.unattended()
    assert rouse() == ("", None, 1)                              # 予約で始まったワークフローの中
    token.var.reset(token)
    # ゲームをする機械は、選ぶときと同じ見方で要る訳があるときだけ（同じ物を貸す機械がほかに起きていれば、要らない）
    nodes.remember("pc", "games", True)
    want(wake="auto")
    for here, need in (({"allows": {"work": True, "teams": True, "addons": []}}, True), ({}, False)):
        async def listing(here=here, **_):
            return [machine(**here), machine("pc", **GAMING)]

        monkeypatch.setattr(machines, "listing", listing)
        why = asyncio.run(pick.need_of("addon:media-forge", nodes.get("pc")))
        assert bool(why) == need
        assert rouse(need=why) == (("", None, 1) if need else (asks.CODE, "pc", 0)) and whys[-1] == (why or whys[-1])
    assert rouse(who=BOOKED, need="要る") == ("lender_unreachable", None, 0)


# ---- 家の外 ----
BODY = {"model": "cloud:openrouter/anthropic/claude-x", "messages": [{"role": "user", "content": "x"}]}


@pytest.mark.parametrize(("quiet", "ask", "status", "sent"), [(False, None, 200, 1), (False, True, 409, 0), (True, True, HERE, 0)])
def test_the_cloud_is_asked_first_and_quiet_work_stays_here(mac, client, want, monkeypatch, tmp_path, quiet, ask, status, sent):  # noqa: F811
    """目的: 「聞いてから」では、クラウドへ 1 バイトも送らずに needs_ask を返し、「はい」の後だけ送る。人の待っていない仕事は、手元のモデルで続ける。選ぶ前は、今までどおり送る。"""
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path)
    _configure()
    cloud.save_egress({"opencode": True})
    if ask:
        want(outside={"ask": True})
        assert prefs.outside_gate() == "ask"
    upstream = _Upstream(monkeypatch, httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {}}))
    headers = {**_gateway_headers("opencode"), **({"x-llm-priority": "background"} if quiet else {})}

    def post():
        return client.post("/api/v1/llm/v1/chat/completions", headers=headers, json=BODY)

    answer = post()
    assert answer.status_code == status and len(upstream.sent) == sent, answer.text
    if status != 409:
        return
    question = answer.json()["detail"]["ask"]
    assert question["what"] == "outside" and "x" not in json.dumps(question["text"]).split()
    asks.let(asks.take(question["id"], 0, everyone=True))
    assert post().status_code == 200 and len(upstream.sent) == 1


def test_a_rented_gpu_is_left_out_until_someone_says_yes(mac, peers, want, monkeypatch):  # noqa: F811
    """目的: 用途の割り当てに家の外の GPU があっても、「聞いてから」では送らず、ほかで続けられなければ needs_ask。「使わない」なら候補から外す。
    評価: 外の機械 1 台を RunPod の物と見なし、設定を変えて plan_sync の答えを見る。"""
    from app.models_mgmt import runpod
    from fastapi import HTTPException

    _join(peers(), trust="external")
    monkeypatch.setattr(runpod, "is_runpod_node", lambda node: node.get("id") == "pc")

    def plan():
        try:
            return [one.id for one in node_router.plan_sync("pc-main", "chat", False, "public") or []]
        except HTTPException as exc:
            return exc.status_code, exc.detail["code"] if isinstance(exc.detail, dict) else ""

    assert plan() == ["pc"]
    gate = ["ask"]
    monkeypatch.setattr(prefs, "outside_gate", lambda: gate[0])
    assert plan() == (409, asks.CODE)
    question = asks.listing(0, everyone=True)[0]
    asks.let(asks.take(question["id"], 0, everyone=True))
    assert plan() == ["pc"]
    gate[0] = "never"
    assert plan() == (403, "")
