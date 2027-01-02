"""仕事の配り方（どの機械で動かすかの選び方・設定・/api/v1/placement）。

目的: 自動なら、いちばん早く終わる見込みの機械（得があるときだけ並べる）が選ばれ、手で決めたら決めた機械だけで動くこと。外した機械には、必ず理由が出ること。
  Add-on・LLM・Nexarch のチームは、今の設定がそのまま正本であること（写しを持たない）。
評価: 選び方は、機械の姿・設定・前の秒の表を渡して答えを見くらべる（通信も時計も使わない）。口は、機械の姿だけを差し替えて HTTP で読み書きし、元の設定・監査・ファイルを見る。
対象: feature:distributed-work, file:backend/app/placement/choose.py, file:backend/app/placement/store.py, file:backend/app/placement/pick.py,
  file:backend/app/placement/teams.py, file:backend/app/placement/router.py, api:GET /api/v1/placement, api:PUT /api/v1/placement/{kind}, api:POST /api/v1/placement/preview
根拠: 2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。約束は docs/distributed-work.md の 1 節。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_usage_placement は LLM の用途の割り当てそのもの、test_team_machines はチームの札の側）。
"""
from __future__ import annotations

import stat

import pytest

from app.placement import choose, machines, store
from app.placement.choose import SEND, Task
from app.placement.store import Setting
from app.work.units import Needs
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

GB = {"memory_free_gb": 24.0, "memory_total_gb": 32.0}


def machine(id: str = "local", **more) -> dict:
    """起きていて、何でも許した 8 コアの機械。"""
    base = {"id": id, "name": {"local": "司令塔", "pc": "推論 PC"}.get(id, id), "here": id == "local", "os": "mac" if id == "local" else "linux", "awake": True,
            "wakeable": False, "wake_s": None, "cores": 8, "load": 0.5, **GB, "slots": {"total": 8, "busy": 0}, "tools": {"python": "3.12.3", "node": "26.1.0"},
            "allows": {"work": True, "teams": True, "addons": ["media-forge"]}, "hand": True, "reason": "", "reasons": {}}
    return {**base, **more}


LOCAL, PC = machine(), machine("pc")
ASLEEP = {"awake": False, "wakeable": True, "load": None, "memory_free_gb": None}
AUTO, MANY, ONE = Setting(), Setting(spread="many"), Setting(spread="one")


@pytest.mark.parametrize(("other", "options", "reason"), [
    ({"allows": {"work": False, "teams": True, "addons": []}}, {}, "コマンドを動かす許可がありません"),
    ({"reasons": {"work": "箱を作れません"}}, {}, "箱を作れません"),
    ({"reasons": {"teams": "Claude がありません"}}, {}, ""),
    ({"reasons": {"teams": "Claude がありません"}}, {"kind": "team"}, "Claude がありません"),
    ({"reason": "使用中です（ゲーム）"}, {}, "使用中です（ゲーム）"),
    ({"hand": False}, {}, ""),
    ({"hand": False}, {"local_only": True}, "手元の機械として扱われていないため、守る資料を渡せません"),
    ({}, {"unsendable": "鍵らしいファイルがあります"}, "鍵らしいファイルがあります"),
    ({"awake": False}, {}, "応答しません（この機械から起こす設定はありません）"),
    (ASLEEP, {}, ""),
    (ASLEEP, {"setting": Setting(wake=False)}, "応答がありません（休んでいるか、電源が切れています）。起こさない設定です"),
    ({**ASLEEP, "rest": "resting", "facts": {"games": True}}, {}, "休んでいます。ゲームをする機械なので、起こすのは、人の待つ仕事がほかの機械では足りないときだけです"),
    ({**ASLEEP, "facts": {"games": True}}, {"setting": Setting(mode="fixed", machines=["pc"])}, ""),                 # 人がこの機械を選んだときは起こす
    ({"facts": {"games": True}}, {}, ""),                                                                            # 起きていれば使う
    ({"tools": {"python": "3.12.3"}}, {"needs": Needs(tools=["node", "python"])}, "node がありません"),
    ({}, {"needs": Needs(os="mac")}, "Mac が要ります"),
    ({}, {"needs": Needs(cores=9)}, "CPU が足りません（9 個要ります）"),
    ({}, {"needs": Needs(memory_gb=30)}, "メモリが足りません（30 GB 要ります）"),
    ({"memory_free_gb": 4.0}, {"needs": Needs(memory_gb=6)}, "いま空いているメモリが足りません（空き 4.0 GB）"),
    ({}, {"kind": "addon:media-forge"}, ""),
    ({}, {"kind": "addon:sonic-forge"}, "この拡張機能を貸していません"),
])
def test_unusable_machines_say_why(other, options, reason):
    """外した理由が、画面に出せる文で返る（使えるなら、理由は無い）。"""
    options = {"setting": AUTO, "needs": Needs(), **options}
    found = choose.choose([LOCAL, machine("pc", **other)], [Task("a", options.pop("needs"))], options.pop("setting"), **options)
    assert found.refused.get("pc", "") == reason
    assert ("pc" in [*found.machines, *found.standby]) is not reason


@pytest.mark.parametrize(("kind", "machines", "count", "setting", "past", "answer"), [
    ("1 つなら、送らなくて済むこの機械", [LOCAL, PC], 1, AUTO, {}, (["local"], "one")),
    ("前に 3 倍速かった機械へは、送っても行く", [LOCAL, PC], 1, AUTO, {("a0", "local"): 90, ("a0", "pc"): 30}, (["pc"], "one")),
    ("短い仕事は、送る手間の方が大きい", [LOCAL, PC], 2, AUTO, {("a0", "local"): 1, ("a1", "local"): 1}, (["local"], "one")),
    ("枠より多ければ並べる", [LOCAL, PC], 40, AUTO, {}, (["local", "pc"], "many")),
    ("1 台でと言われたら、多くても 1 台", [LOCAL, PC], 40, ONE, {}, (["local"], "one")),
    ("並べろと言われたら、少なくても並べる", [LOCAL, PC], 2, MANY, {}, (["local", "pc"], "many")),
    ("並べろと言われても、1 つは分けられない", [LOCAL, PC], 1, MANY, {}, (["local"], "one")),
    ("埋まっている機械より、空いている機械", [machine(slots={"total": 8, "busy": 8}), PC], 1, AUTO, {}, (["pc"], "one")),
    ("少しなら、起きている機械だけで足りる", [LOCAL, machine("pc", **ASLEEP, wake_s=40)], 8, AUTO, {}, (["local"], "one")),
    ("たくさんあれば、起こしてでも並べる", [LOCAL, machine("pc", **ASLEEP, wake_s=40)], 80, AUTO, {}, (["local", "pc"], "many")),
    ("決めた機械だけ（ほかが空いていても）", [LOCAL, PC], 40, Setting(mode="fixed", machines=["pc"]), {}, (["pc"], "one")),
    ("決めた順の頭から", [LOCAL, PC], 1, Setting(mode="fixed", machines=["pc", "local"]), {}, (["pc"], "one")),
    ("決めた頭が使えなければ、決めた中の次", [LOCAL, machine("pc", reason="使用中です")], 1, Setting(mode="fixed", machines=["pc", "local"]), {}, (["local"], "one")),
])
def test_the_answer_follows_the_setting_and_the_expected_time(kind, machines, count, setting, past, answer):
    """設定（自動・手で決める、1 台・並べる）と見込みの秒で、使う機械が決まる。"""
    found = choose.choose(machines, [Task(f"a{n}") for n in range(count)], setting, past=past)
    assert (found.machines, found.spread) == answer, kind
    assert found.why


def test_this_machine_says_not_installed_instead_of_not_lent():
    """この機械に入っていない拡張機能は、「貸していません」でなく「入っていません」と言う（2026-12-28 の使い勝手の評価）。"""
    found = choose.choose([LOCAL, PC], [Task()], AUTO, kind="addon:sonic-forge")
    assert found.refused == {"local": "この拡張機能は、この機械に入っていません", "pc": "この拡張機能を貸していません"}
    # 相手が言った「この機械」は相手の事なので、名前に替えて出す
    assert machines.theirs({"name": "推論 PC"}, "この機械では箱を起こせません: ") == "推論 PCでは箱を起こせません"


def test_a_chosen_machine_is_never_swapped_silently():
    """手で決めた機械が使えなければ、ほかへ回さずに理由を返す。消えた登録も理由になる。"""
    found = choose.choose([LOCAL, machine("pc", reason="使用中です（ゲーム）")], [Task()], Setting(mode="fixed", machines=["pc", "gone"]))
    assert found.machines == []
    assert found.refused == {"local": "選んだ機械だけで動かす設定です", "pc": "使用中です（ゲーム）", "gone": "登録が消えています"}
    assert found.why == "使える機械がありません（推論 PC: 使用中です（ゲーム）、gone: 登録が消えています）"


@pytest.mark.parametrize(("machine_", "needs", "total", "free"), [
    (LOCAL, Needs(), 8, 8),
    (machine(share=0.5), Needs(), 4, 4),                                        # 司令塔は半分まで
    (machine(memory_free_gb=8.2), Needs(memory_gb=2), 2, 2),                    # 予備（全体の 1 割）を残す
    (machine(slots={"total": 8, "busy": 6}), Needs(), 8, 2),
    (machine(load=9, slots={"total": 0, "busy": 0}), Needs(), 1, 1),            # ほかの仕事で混んでいても、1 つは動かす
    (machine(load=9, slots={"total": 3, "busy": 3}), Needs(), 3, 0),            # 動いている分だけを続ける
    (machine(load=9, slots={"total": 5, "busy": 3}), Needs(), 5, 2),            # いま終わった分は、入れ替えてよい（その機械の答えに従う）
    (machine("pc", **ASLEEP), Needs(), 8, 8),                                   # 寝ている間は、全体のメモリで見積もる
    (machine(cores=2), Needs(cores=4), 0, 0),
])
def test_slots_follow_cores_memory_and_load(machine_, needs, total, free):
    """枠 = min(cores / 仕事の cores, (空き − 予備) / 仕事のメモリ)。混んでいる間は増やさない。"""
    assert choose.slots(machine_, needs) == (total, free)


def test_long_jobs_go_first_and_unknown_ones_stay_in_order():
    """長い仕事を先に出す（終わりが揃う）。長さを知らない仕事は、頼まれた順のまま、知っている物の平均の所へ。"""
    tasks = [Task(name) for name in ("短い", "知らない1", "長い", "知らない2")]
    order = choose.in_order(tasks, {("短い", "local"): 1, ("長い", "pc"): 9})
    assert [task.name for task in order] == ["長い", "知らない1", "知らない2", "短い"]
    assert choose.in_order(tasks, {}) == tasks


def test_faster_machines_take_more():
    """空いた枠が次を取るので、3 倍速い機械が 3 倍近く取る。送る秒の記録も見込みに入る。"""
    seconds, counts = choose.makespan([{"local": 30, "pc": 10}] * 16, {"local": [0.0], "pc": [0.0]})
    assert counts == {"local": 4, "pc": 12} and seconds == 120
    past = {**{(f"a{n}", "local"): 10 for n in range(16)}, (SEND, "pc"): 500}
    assert choose.choose([LOCAL, PC], [Task(f"a{n}") for n in range(16)], AUTO, past=past).machines == ["local"]


def test_jobs_only_one_machine_can_run_do_not_stop_the_rest():
    """Mac でしか動かない仕事が混ざっていても、並べて全部を動かせる。1 台でと言われたら、できないと答える。"""
    tasks = [Task("画面", Needs(os="mac")), Task("計測", Needs(os="linux")), *(Task(f"a{n}") for n in range(20))]
    assert sorted(choose.choose([LOCAL, PC], tasks, AUTO).machines) == ["local", "pc"]
    assert choose.choose([LOCAL, PC], tasks, ONE).why.startswith("1 台で全部を動かせる機械がありません")


def test_awake_machines_keep_working_while_another_wakes():
    """目的: 寝ている機械でしか動かない仕事が混ざっていても、起きるのを待つ間、ほかの仕事は起きている機械で進むこと。1 台でと言われたら、その 1 台だけ。
    評価: Linux の仕事 1 つとどこでもよい 3 個を、Mac と寝ている Linux へ。対象: choose.choose。根拠: Mac だけなら 7 秒の仕事が、起きるまで 61 秒 1 つも進まなかった（2027-01-02 の通しの試し）。"""
    mac, asleep = machine(os="mac"), machine("pc", **ASLEEP, wake_s=40)
    mixed = [Task("計測", Needs(os="linux")), *(Task(f"a{n}") for n in range(3))]
    found = choose.choose([mac, asleep], mixed, AUTO)
    assert (found.machines, found.spread) == (["local", "pc"], "many") and "起きるのを待つ間も" in found.why
    assert choose.choose([mac, asleep], mixed[:1], AUTO).machines == ["pc"]
    assert choose.choose([mac, asleep], [mixed[0], mixed[0]], AUTO).machines == ["pc"]                # どれも寝ている機械の仕事
    assert choose.choose([mac, asleep], mixed, ONE).machines == ["pc"]


# ---- 設定と記録 ----

def test_settings_and_seconds_are_small_private_files(monkeypatch, tmp_path):
    """設定と前の秒は data の下の 0600 の JSON。秒は同じ組を置き換え、2000 件まで。知らない形の設定は自動として読む。"""
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    store.put("check", Setting(mode="fixed", machines=["pc", "local", "pc"], spread="many"))
    assert store.get("check").machines == ["pc", "local"] and store.get("run") == Setting()
    store.remember("p", [("a", "pc", 3.14159), ("a", "local", 5)])
    store.remember("p", [("a", "pc", 2)])
    assert store.past("p") == {("a", "local"): 5, ("a", "pc"): 2} and store.past("q") == {}
    store.remember("q", [(f"n{n}", "pc", n) for n in range(2100)])
    assert len(store.past("q")) == 2000 and store.past("p") == {}
    assert store.local_share() == 0.5
    for name in ("placement.json", "work-seconds.json"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
    (tmp_path / "placement.json").write_text('{"check": {"mode": "moon"}, "local_share": 7}')
    assert store.get("check") == Setting() and store.local_share() == 0.5


# ---- 口 ----

@pytest.fixture()
def rows(mocks, monkeypatch, tmp_path):  # noqa: F811
    """機械の姿だけを差し替える（ノードの登録は本物）。"""
    from app.models_mgmt import nodes
    from app.placement import machines

    nodes.create(name="推論 PC", base_url="http://127.0.0.1:9/v1", api_key="k", trust="home_lan", trust_ack=True, node_id="pc")
    held = [LOCAL, PC]

    async def listing(*, fresh=False):
        return held

    monkeypatch.setattr(machines, "listing", listing)
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    return held


def kinds(client) -> dict:
    return {row["kind"]: row for row in client.get("/api/v1/placement").json()["kinds"]}


def put(client, kind: str, **body):
    return client.put(f"/api/v1/placement/{kind}", json=body, headers=CSRF_HEADERS)


def test_overview_and_preview(admin_client, rows):
    """種類ごとの設定・いまの行き先・使えない理由が 1 回で分かり、preview は頼まずに行き先だけを返す。"""
    body = admin_client.get("/api/v1/placement").json()
    assert [row["id"] for row in body["machines"]] == ["local", "pc"]
    shown = kinds(admin_client)
    assert {"llm", "team", "check", "run"} <= set(shown)
    assert shown["check"]["setting"] == {"mode": "auto", "machines": [], "spread": "auto", "wake": True}
    assert shown["check"]["now"]["machines"] == ["local", "pc"] and "たくさんあれば" in shown["check"]["now"]["why"]
    rows[1] = machine("pc", reason="使用中です")
    assert kinds(admin_client)["check"]["choices"][1] == {"machine": "pc", "ok": False, "reason": "使用中です"}

    def preview(**more):
        return admin_client.post("/api/v1/placement/preview", json={"kind": "check", **more}, headers=CSRF_HEADERS)

    answer = preview(count=30, needs={"memory_gb": 2}).json()
    assert (answer["machines"], answer["spread"]) == (["local"], "one") and answer["seconds"] > 0
    assert answer["refused"] == [{"machine": "pc", "reason": "使用中です"}]
    none = preview(needs={"tools": ["cargo"]}).json()
    assert none["machines"] == [] and none["seconds"] is None and "cargo がありません" in none["why"]
    assert preview(kind="moon").status_code == 404 and preview(count=0).status_code == 422


def test_changing_the_setting_needs_the_right_and_is_recorded(admin_client, rows):
    """手で決めた設定が残って答えに出る。登録に無い機械・空の選びは断る。監査に残り、権限の無い人は変えられない。"""
    from app.database import SessionLocal
    from app.models import AuditLog

    def written() -> list[str]:
        with SessionLocal() as db:
            return [row.resource_id for row in db.query(AuditLog).filter(AuditLog.action == "placement.change")]

    before = len(written())                              # 同じ DB で、ほかの試験も配り方を変える
    changed = put(admin_client, "check", mode="fixed", machines=["pc"], spread="one", wake=False)
    assert changed.status_code == 200, changed.text
    assert store.get("check") == Setting(mode="fixed", machines=["pc"], spread="one", wake=False)
    assert next(row for row in changed.json()["kinds"] if row["kind"] == "check")["now"]["machines"] == ["pc"]
    assert put(admin_client, "check", mode="fixed", machines=["gone"]).status_code == 422
    assert put(admin_client, "check", mode="fixed").status_code == 422
    assert put(admin_client, "moon").status_code == 404
    assert written()[before:] == ["check"]
    admin_client.cookies.clear()
    assert put(admin_client, "check", mode="auto").status_code == 401 and admin_client.get("/api/v1/placement").status_code == 401


def test_llm_says_where_it_really_runs(admin_client, rows, monkeypatch):
    """この機械にモデルが 1 つも無ければ「今頼むと この機械」と言わず、モデルのある機械か、使えない理由を出す。前の設定「チャットの主の機械」は、値がある人にだけ見せる。"""
    from app.models_mgmt import local_llm, nodes

    monkeypatch.setattr(local_llm, "llm_instances", lambda **_more: [])
    monkeypatch.setattr(nodes, "on_this_machine", lambda _node: False)          # 試験のノードは 127.0.0.1 に居る
    monkeypatch.setattr(nodes, "hand_models", lambda **_more: [])
    rows.pop()
    shown = kinds(admin_client)["llm"]
    assert shown["now"]["machines"] == [] and "使える AI のモデルがありません" in shown["now"]["why"] and "old_main" not in shown
    assert shown["choices"][0] == {"machine": "local", "ok": False, "reason": "AI のモデルが入っていません"}

    node = nodes.get("pc")
    rows.append(machine("pc"))
    monkeypatch.setattr(nodes, "hand_models", lambda **_more: ["model-a"])
    monkeypatch.setattr(nodes, "view", lambda one: {"id": one["id"], "status": "up", "models": ["model-a"], "power": {"auto_wake": False}})
    nodes.set_chat_main(node["id"])
    shown = kinds(admin_client)["llm"]
    assert shown["now"]["machines"] == ["pc"] and "モデルのある機械" in shown["now"]["why"] and shown["old_main"] == "pc"
    monkeypatch.setattr(local_llm, "llm_instances", lambda **_more: [{"alias": "own"}])
    assert kinds(admin_client)["llm"]["now"]["machines"] == ["local"]


def test_llm_is_only_a_window_to_the_usage_placement(admin_client, rows, monkeypatch):
    """LLM の設定は、用途の割り当て（そのほか）がそのまま正本。並べ替えても、選んであるモデルは残る。"""
    from app.models_mgmt import local_llm, usage_placement

    monkeypatch.setattr(local_llm, "llm_instances", lambda **_more: [{"alias": "own"}])
    usage_placement.set_chain("other", [{"node": "pc", "model": "", "when": []}], "auto")
    assert kinds(admin_client)["llm"]["setting"] == {"mode": "fixed", "machines": ["pc", "local"], "unavailable": "here"}
    assert put(admin_client, "llm", mode="fixed", machines=["pc"]).status_code == 200
    held = usage_placement.resolve("other")
    assert [row["node"] for row in held["chain"]] == ["pc"] and held["last"] == "wait"
    assert put(admin_client, "llm", mode="fixed", machines=["local", "pc"]).status_code == 422
    assert put(admin_client, "llm", mode="auto").status_code == 200
    assert usage_placement.resolve("other")["chain"] == []
    assert not (store.data_dir() / "placement.json").exists()
    # 自動のときの「混んだら、ほかの機械も使うか」だけは、ここが持つ
    assert kinds(admin_client)["llm"]["setting"]["spread"] == "auto" and kinds(admin_client)["llm"]["spreads"] == ["auto", "one"]
    assert put(admin_client, "llm", mode="auto", spread="one").status_code == 200 and store.get("llm").spread == "one"
    assert "順番を待ちます" in kinds(admin_client)["llm"]["now"]["why"]


def test_team_follows_the_setting_of_nexarch(admin_client, rows, monkeypatch):
    """チームの機械は Nexarch の設定が正本。ここで選べばそちらも変わり、そちらで変えればここにも出る。使えない理由は、チームの側の理由。"""
    from app.commander import settings as commander_settings, team_machines

    found = {"here": {"reason": "", "closed_reason": ""}, "machines": [{"id": "pc", "reason": "", "closed_reason": "Claude は使えません"}]}

    async def overview():
        return found

    monkeypatch.setattr(team_machines, "overview", overview)
    monkeypatch.setattr(team_machines, "set_default", commander_settings.set_team_machine)
    assert put(admin_client, "team", mode="fixed", machines=["pc"]).status_code == 200
    assert commander_settings.team_machine() == "pc" and kinds(admin_client)["team"]["now"]["machines"] == ["pc"]
    commander_settings.set_team_machine("")
    assert kinds(admin_client)["team"]["setting"]["mode"] == "auto"
    assert put(admin_client, "team", mode="fixed", machines=["local"]).status_code == 200
    commander_settings.set_team_machine("pc")
    assert kinds(admin_client)["team"]["setting"]["machines"] == ["pc"]
    found["machines"][0]["reason"] = "チームのリーダーになれる CLI がありません"
    assert "CLI がありません" in kinds(admin_client)["team"]["now"]["why"]
