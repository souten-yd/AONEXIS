"""ホームの「機械」の区画（GET /api/v1/home/summary の machines・app/home/machines.py）。

目的: 3 台の役・様子・載っているモデル・いまの仕事が、覚えてある値だけから正しく出ること。相手へ聞きに行かないこと、宛先・MAC・鍵を出さないこと。
評価: 登録した機械と、健康確認が覚える値（nodes.State）を作り物で置き、区画の返す形を確かめる。通信の口は、呼んだら落ちる物に替える。
対象: feature:shell, api:GET /api/v1/home/summary, file:backend/app/home/machines.py, file:backend/app/models_mgmt/nodes.py
根拠: 2027-01-02 利用者「PC の状況がわかるようにして」（docs/design-home-three-machines.md 4）。寝ている機械を起こす・秘密が混ざる・毎回 ETag が変わると、
ホームを開いておくだけで害が出るので、そこを落とす。
"""
from __future__ import annotations

import json
import time

import pytest

from app.home import machines, summary
from app.models_mgmt import node_status, node_wake, nodes
from app.standby import role

MAC, KEY = "02:00:00:aa:bb:cc", "secret-key-value"
WAKE = {"wake": "wol", "mac_address": MAC, "broadcast": "192.0.2.255", "auto_wake": True}


def _node(ident: str, name: str, **extra):
    return {"id": ident, "name": name, "base_url": f"http://192.0.2.{len(ident)}:8000/v1", "kind": "linux", "trust": "home_lan", "key": KEY, "models": ["m-chat"], "enabled": True,
            "power": {"wake": "none"}, **extra}


@pytest.fixture()
def world(monkeypatch):
    """推論の機械（控え）・ゲームの機械・クラウドの GPU・この機械の中の実行環境の 4 つを登録した形。"""
    rows = [_node("infer", "推論機", power=WAKE), _node("game", "ゲーム機", games=True), _node("cloud-gpu", "借りた GPU", provider="runpod"),
            {**_node("inside", "中の実行環境"), "base_url": "http://127.0.0.1:9000/v1"}]
    monkeypatch.setattr(nodes, "list_nodes", lambda: rows)
    monkeypatch.setattr(nodes, "get", lambda ident: next((row for row in rows if row["id"] == ident), None))
    monkeypatch.setattr(nodes, "_states", {})
    monkeypatch.setattr(role, "load", lambda: {**role.DEFAULT, "peer": {"node": "infer", "name": "推論機", "state": "approved"}, "last_copy": {"at": time.time() - 600}})
    for name in ("http_client", "probe", "machine_alive"):
        monkeypatch.setattr(nodes, name, lambda *a, **k: pytest.fail("機械へ通信した"))
    for name in ("send", "wake", "start"):
        monkeypatch.setattr(node_wake, name, lambda *a, **k: pytest.fail("機械を起こした"))
    return rows


def _up(ident: str, **values):
    state = nodes.state(ident)
    state.healthy, state.answered_at = True, time.time()
    for name, value in values.items():
        setattr(state, name, value)
    return state


def _rows(uses=()):
    return {row["id"]: row for row in machines.collect(list(uses))["items"]}


def test_roles_and_states(world):
    """役は控え・ゲーム・司令塔、クラウドの GPU とこの機械の中の実行環境は機械に数えない。寝た・ゲーム中・切・つながらないを言い分ける。"""
    _up("infer")
    nodes.state("game").busy, nodes.state("game").busy_reason = True, "gaming"
    rows = _rows()
    assert {ident: row["role"] for ident, row in rows.items()} == {"local": "command", "infer": "standby", "game": "gaming"}
    assert (rows["infer"]["state"], rows["game"]["state"]) == ("ready", "gaming") and rows["game"]["reason"] == "ゲーム中です"
    nodes.state("infer").healthy, nodes.state("game").busy, nodes.state("game").healthy = False, False, False
    rows = _rows()
    assert (rows["infer"]["state"], rows["infer"]["can_wake"]) == ("asleep", True) and rows["infer"]["rest"] == "silent" and "使うと起こします" in rows["infer"]["reason"]
    assert (rows["game"]["state"], rows["game"]["can_wake"]) == ("unreachable", False)
    world[1]["enabled"] = False
    assert _rows()["game"]["state"] == "off"


def test_hold_tells_when_waking_is_pointless(world):
    """電源の操作中・AONEXIS が動いていない時は hold に訳を入れる（ホームは「起こす」を出さない）。ほかの時は None。"""
    _up("infer")
    assert _rows()["infer"]["hold"] is None and _rows()["local"]["hold"] is None
    for why in ("power", "server_down"):
        nodes.state("infer").busy, nodes.state("infer").busy_reason = True, why
        row = _rows()["infer"]
        assert (row["state"], row["hold"]) == ("unreachable", why), row
    nodes.state("infer").busy, nodes.state("infer").busy_reason, nodes.state("infer").healthy = False, "", False
    assert (_rows()["infer"]["state"], _rows()["infer"]["hold"]) == ("asleep", None)


def test_ours_is_true_for_our_own_work_only(world):
    """ours（取り直しを速める印）: 空いていれば偽、並列を使っていれば真、モデルを読み込み中も真。AONEXIS の外の仕事だけなら、様子は「動いている」でも偽。"""
    from app.models_mgmt import node_status

    state = _up("infer")
    assert _rows()["infer"]["ours"] is False
    state.in_use = [f"{node_status.OUTSIDE}CPUを使う仕事が動いている"]
    row = _rows()["infer"]
    assert (row["state"], row["ours"]) == ("working", False) and row["uses"], row
    state.in_use, state.busy, state.busy_reason = [], True, "loading"
    row = _rows()["infer"]
    assert (row["state"], row["ours"]) == ("working", True), row
    state.busy, state.busy_reason = False, ""
    # この機械: 外の仕事だけ → 動いている・ours は偽
    here = _rows([f"{node_status.OUTSIDE}CPUを使う仕事が動いている"])["local"]
    assert (here["state"], here["ours"]) == ("working", False) and here["uses"], here


def test_working_models_and_uses(world):
    """働いている機械は、載っているモデルだけと、いまの仕事を出す。相手の言う「この機械」は名前に替える。いつもある理由は仕事に数えない。"""
    _up("infer", model_info=[{"id": "m-chat", "kind": "chat", "runtime": "llama.cpp", "loaded": True}, {"id": "m-off", "kind": "chat", "loaded": False}],
        gpu={"name": "GPU X", "busy_percent": 43, "vram_used_mb": 10_001, "vram_total_mb": 24_000, "temperature_c": 61.4},
        in_use=["常駐の Add-on: 何か", "実行中の Job 2 件", "この機械の画面で使っている人がいる（画面をロックすれば数えません）"])
    row = _rows()["infer"]
    assert row["state"] == "working" and row["models"] == [{"id": "m-chat", "kind": "chat", "runtime": "llama.cpp", "tps": None}]
    assert row["uses"] == ["実行中の Job 2 件", "推論機の画面で使っている人がいる"]
    assert row["gpu"] == {"name": "GPU X", "busy": 45, "vram_used_mb": 9984, "vram_total_mb": 24_000, "temp": 60}
    nodes.state("infer").in_use = ["常駐の Add-on: 何か", "OS が眠りを止められている: x", "使用中かを確かめられない物がある", "SSH で使っている人がいる"]
    row = _rows()["infer"]
    assert row["state"] == "ready" and row["uses"] == ["SSH で使っている人がいる"]


def test_stale_values_are_hidden_when_not_answering(world):
    """答えていない機械の GPU・モデル・仕事は、前に見た値が残っていても出さない。"""
    state = _up("infer", model_info=[{"id": "m-chat", "loaded": True}], gpu={"busy_percent": 90}, in_use=["実行中の Job 1 件"], slots_busy_remote=1)
    state.healthy = False
    row = _rows()["infer"]
    assert row["gpu"] is None and row["models"] == [] and row["uses"] == [] and row["slots"]["busy"] == 0 and row["seen_at"] % 60 == 0


def test_nothing_private_in_the_answer(world):
    """宛先・IP・MAC・鍵は、どの様子でも出さない。"""
    _up("infer")
    nodes.state("game").last_error = "http://192.0.2.4:8000 へつながりません"
    for healthy in (True, False):
        nodes.state("infer").healthy = nodes.state("game").healthy = healthy
        text = json.dumps(machines.collect([]), ensure_ascii=False)
        assert "192.0.2" not in text and MAC not in text and KEY not in text and "http" not in text


def test_small_changes_keep_the_etag(world, monkeypatch):
    """使用率や温度の小さな揺れ・数秒の時間では、本文が変わらない（ETag が効く）。"""
    monkeypatch.setattr(node_status, "gpu_section", lambda: {"name": "G", "busy_percent": 41, "vram_used_mb": 5000, "vram_total_mb": 9000, "temperature_c": 50.2})
    _up("infer", answered_at=1_800_000_005.0)
    first = summary.etag_of(machines.collect([]))
    monkeypatch.setattr(node_status, "gpu_section", lambda: {"name": "G", "busy_percent": 42, "vram_used_mb": 5010, "vram_total_mb": 9000, "temperature_c": 51.9})
    nodes.state("infer").answered_at += 20
    assert summary.etag_of(machines.collect([])) == first


def test_cpu_and_memory_of_the_others(world):
    """ほかの機械の CPU・メモリは、相手の AONEXIS が言った物だけ。言わない古い版・欠けた値・答えていない間は null。"""
    _up("infer", system={"cpu_percent": 37, "memory_used_mb": 10_001, "memory_total_mb": 64_000})
    _up("game")
    rows = _rows()
    assert (rows["infer"]["cpu"], rows["infer"]["memory"]) == (35, {"used_mb": 9984, "total_mb": 64_000}) and (rows["game"]["cpu"], rows["game"]["memory"]) == (None, None)
    nodes.state("infer").system = {"cpu_percent": 0, "memory_total_mb": 64_000}
    assert (_rows()["infer"]["cpu"], _rows()["infer"]["memory"]) == (0, None)
    nodes.state("infer").healthy = False
    assert _rows()["infer"]["cpu"] is None


def test_the_game_and_its_start(world):
    """ゲーム中だけ、代理が言った名前と始まった時刻を出す。名前が分からなければ null。モデルの読み込み中は、ゲーム中と言わない。"""
    held = nodes.state("game")
    held.busy, held.busy_reason, held.game, held.busy_since = True, "gaming", "作り物の冒険", 1_790_000_000.5
    row = _rows()["game"]
    assert (row["state"], row["game"], row["since"]) == ("gaming", "作り物の冒険", 1_790_000_000)
    held.game = None
    assert _rows()["game"]["game"] is None
    held.busy_reason, held.game = "loading", "作り物の冒険"
    row = _rows()["game"]
    assert row["state"] != "gaming" and row["game"] is None


def test_order_is_here_standby_others_games(world):
    """並びは 手元 → 控え → ほか → ゲーム。登録の順や様子が変わっても動かない。"""
    world.insert(0, _node("extra", "足した機械"))
    world.reverse()
    assert [row["id"] for row in machines.collect([])["items"]] == ["local", "infer", "extra", "game"]
    _up("game")
    assert [row["id"] for row in machines.collect([])["items"]] == ["local", "infer", "extra", "game"]


def test_standby_copy_age(world, monkeypatch):
    """写しは、間隔の 2 倍を過ぎたら遅れ。控えが寝ている間は写せないので、1 日まで待つ。まだ写していなければ none、控えが無ければ null。"""
    def at(seconds, **extra):
        peer = {"node": "infer", "name": "推論機", "state": "approved"}
        monkeypatch.setattr(role, "load", lambda: {**role.DEFAULT, "peer": peer, "last_copy": {"at": time.time() - seconds} if seconds else None, **extra})
        return machines.collect([])["standby"]

    _up("infer")
    assert at(600)["state"] == "ok" and at(600)["active"] == "local" and at(600)["standby"] == "infer"
    assert at(3 * 3600)["state"] == "late" and at(0)["state"] == "none"
    nodes.state("infer").healthy = False
    assert at(3 * 3600)["state"] == "ok" and at(25 * 3600)["state"] == "late"
    assert at(600, peer=None) is None
    here = at(0, role="standby", peer={"permit_id": "p", "name": "推論機"}, shared_until=time.time())
    assert (here["active"], here["standby"], here["state"]) == ("infer", "local", "ok")
    assert _rows()["local"]["role"] == "standby"


def test_health_answer_keeps_the_uses():
    """/node の in_use は、健康確認の答えから読む（新しく聞きに行かない）。形の違う物は捨て、長さを切る。"""
    assert nodes.parse_status({"busy": False, "in_use": ["実行中の Job 1 件", "x" * 500]})["in_use"] == ["実行中の Job 1 件", "x" * 200]
    assert "in_use" not in nodes.parse_status({"busy": False, "in_use": "文字"})


def test_standing_reasons_match_the_real_words(monkeypatch):
    """「仕事ではない」理由の見分けは、node_status が本当に言う文に当たる（文が変わったら、ここで気づく）。"""
    monkeypatch.setattr(node_status, "resident_addon_names", lambda: ["何か"])
    monkeypatch.setattr(node_status.host, "sleep_blockers", lambda: ["x"])
    monkeypatch.setattr(role, "load", lambda: {**role.DEFAULT, "peer": {"node": "n", "state": "approved"}})
    said = [*node_status._resident_addons(), *node_status._sleep_blockers(), *node_status._standby()]
    assert len(said) == 3 and machines.current(said) == []


def test_section_needs_system_view(admin_client, world):
    """API から読め、区画は system.view が要る。この機械の使用中の理由の元（machine_uses）は、応答に出さない。"""
    body = admin_client.get("/api/v1/home/summary").json()["sections"]
    assert {row["id"] for row in body["machines"]["items"]} == {"local", "infer", "game"} and "machine_uses" not in body
    assert summary.SECTIONS["machines"].perm == "system.view" and summary.SECTIONS["work"].perm == "workflows.run" and summary.SECTIONS["work"].per_user


def test_since_tells_when_the_state_began(world):
    """「いつから」は、見ていた変わり目の時刻。この AONEXIS が始まる前からの様子は、電源の記録があるときだけ分かる。頼みに失敗を返しただけの間は、起きた時刻を出さない。"""
    infer, game = world[0], world[1]
    nodes.report_success(infer, 10)
    nodes.report_busy(game)
    assert (_rows()["infer"]["since"], _rows()["game"]["since"]) == (None, None)
    infer["power_log"] = [{"at": 1000.0, "what": "wake", "by": "here"}]
    assert _rows()["infer"]["since"] == 1000
    nodes.report_failure(infer, "HTTP 503")
    assert (_rows()["infer"]["state"], _rows()["infer"]["since"]) == ("unreachable", None)
    nodes.report_failure(infer), nodes.report_failure(infer)
    nodes.state("game").busy, nodes.state("game").busy_reason = False, ""          # busy を戻すのは健康確認だけ
    nodes.report_success(game, 10)
    rows, now = _rows(), time.time()
    assert (rows["infer"]["state"], rows["game"]["state"]) == ("asleep", "ready") and all(now - 5 <= rows[ident]["since"] <= now for ident in ("infer", "game"))
    began = nodes.state("infer").turned_at
    nodes.report_failure(infer)
    assert nodes.state("infer").turned_at == began


def test_local_speed_is_the_models_own(world, monkeypatch):
    """tps は、そのモデルが直前に書いた速さ。同じ口で前に動いた別のモデルの値は出さない。"""
    from app.models_mgmt import live_stats, local_llm

    monkeypatch.setattr(live_stats, "_last", {})
    monkeypatch.setattr(local_llm, "list_instances", lambda: [{"alias": "m-a", "port": 9101}, {"alias": "m-b", "port": 9101}])
    monkeypatch.setattr(node_status, "models_section", lambda: [{"id": "m-a", "loaded": True}, {"id": "m-b", "loaded": True}])
    live_stats.end(live_stats.begin(9101, caller="t", kind="direct", model="m-a"), {"completion_tokens": 50}, {"predicted_per_second": 31.4})
    assert {row["id"]: row["tps"] for row in _rows()["local"]["models"]} == {"m-a": 31, "m-b": None}
