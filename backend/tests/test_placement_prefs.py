"""「まかせ方」の設定 2 つ・自分で決めた物の一覧・「聞いてから」の台帳と口（/api/v1/placement/prefs・pins・asks）。

目的: 選ぶまでは前の設定を読み替えて見せるだけで、選んでも前の設定より広く家の外へ出ないこと。上限が無ければ「上限まで自動」を選べないこと。
  前に決めた指定が 1 行ずつ出て、書いてある戻し方がそのまま通ること。聞いた事は、頼んだ人だけが答えられ、1 回だけ通ること。
評価: RunPod とクラウドの設定のファイルを本物のまま書き、口を HTTP で呼んで、元の設定・監査・応答を見る。通信はしない。
対象: feature:distributed-work, file:backend/app/placement/prefs.py, file:backend/app/placement/pins.py, file:backend/app/placement/asks.py, file:backend/app/models_mgmt/node_words.py,
  api:GET /api/v1/placement/prefs, api:PUT /api/v1/placement/prefs, api:GET /api/v1/placement/pins, api:GET /api/v1/placement/asks, api:POST /api/v1/placement/asks/{ask_id}
根拠: docs/design-one-computer.md の 3 節・3.2・8.1。同じ観点の試験は無い（test_placement は種類ごとの配り方、test_runpod と test_cloud はそれぞれの設定そのもの）。
"""
from __future__ import annotations

import pytest

from app.models_mgmt import cloud, node_wake, node_words, nodes, runpod, usage_placement
from app.placement import asks, prefs, store, wake
from app.placement.store import Setting
from app.power import policy
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.test_placement import machine, put, rows  # noqa: F401  (fixture)

URL = "/api/v1/placement"


@pytest.fixture()
def ways(monkeypatch, tmp_path):
    """RunPod とクラウドの設定を、この試験だけのファイルに置く。"""
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(runpod, "_path", lambda: tmp_path / "runpod.json")
    asks.reset_for_tests()

    def given(*, pod=False, limit=None, providers=0, budget=0.0, egress=()):
        if pod:
            runpod.update_settings(api_key_value="test-key-000000", daily_limit_usd=limit)
        for provider in list(cloud.PROVIDERS)[:providers]:
            state = cloud._read()
            state["providers"][provider] = {"enabled": True, "key": "x", "models": ["m"], "monthly_budget_usd": budget}
            cloud._write(state)
        if egress:
            cloud.save_egress(dict.fromkeys(egress, True))
    return given


def choose(client, **body):
    return client.put(f"{URL}/prefs", json=body, headers=CSRF_HEADERS)


def test_before_choosing_the_old_settings_are_only_read(admin_client, ways):
    """鍵が無ければ、家の外の AI は出さない印。選ぶまでは chosen が偽で、どこにも書かない。"""
    shown = admin_client.get(f"{URL}/prefs").json()
    assert shown == {"wake": "auto", "outside": "never", "chosen": {"wake": False, "outside": False}, "wake_limit": policy.DAILY_LIMIT, "outside_available": False,
                     "outside_limit": {"set": False, "where": "/settings/cloud"}}
    assert not (store.data_dir() / "placement.json").exists() and prefs.wake() is None and prefs.outside_gate() == ""
    ways(pod=True, limit=5)
    shown = admin_client.get(f"{URL}/prefs").json()
    assert (shown["outside"], shown["outside_available"], shown["outside_limit"]) == ("auto", True, {"set": True, "where": "/settings/runpod"}) and not shown["chosen"]["outside"]
    assert prefs.outside_gate() == ""                                            # 選ぶ前は、前のとおり聞かずに送る


def test_choosing_needs_the_right_and_is_recorded(admin_client, ways):
    """見るのは誰でも（ログインした人）、変えるのは settings.manage。知らない値は 422、監査に残る。"""
    from app.database import SessionLocal
    from app.models import AuditLog

    def written() -> int:
        with SessionLocal() as db:
            return db.query(AuditLog).filter(AuditLog.action == "placement.prefs").count()

    before = written()
    assert choose(admin_client, wake="ask").json()["chosen"] == {"wake": True, "outside": False}
    assert prefs.wake() == "ask" and choose(admin_client, wake="sometimes").status_code == 422 and choose(admin_client, moon=1).status_code == 422
    assert written() == before + 1
    store.put("check", Setting(spread="one"))
    assert prefs.wake() == "ask"                                                 # 種類ごとの設定と、互いを消さない
    admin_client.cookies.clear()
    for path in ("prefs", "pins", "asks"):
        assert admin_client.get(f"{URL}/{path}").status_code == 401
    assert choose(admin_client, wake="auto").status_code == 401


def test_never_closes_the_old_switches_and_comes_back_to_the_same_width(admin_client, ways):
    """「使わない」は、お任せと外部への送信を切る。戻すと、前に許していた所だけが開く。写しは持たない（ほかの画面で変えれば、答えも変わる）。"""
    ways(pod=True, limit=5, providers=1, budget=10, egress=("opencode",))
    assert choose(admin_client, outside="never").json()["outside"] == "never"
    assert not runpod.settings()["auto_enabled"] and not any(cloud.status()["egress"].values()) and prefs.outside_gate() == "never"
    assert choose(admin_client, outside="never").status_code == 200                # 2 度選んでも、控えを失わない
    assert choose(admin_client, outside="ask").json()["outside"] == "ask" and prefs.outside_gate() == "ask"
    assert runpod.settings()["auto_enabled"] and [one for one, on in cloud.status()["egress"].items() if on] == ["opencode"]
    assert choose(admin_client, outside="auto").json()["outside"] == "auto" and prefs.outside_gate() == ""
    runpod.update_settings(auto_enabled=False)
    cloud.save_egress({"opencode": False})
    assert admin_client.get(f"{URL}/prefs").json()["outside"] == "never"


def test_auto_needs_a_limit_on_every_way_out(admin_client, ways):
    """上限の無い出口が 1 つでもあれば「上限まで自動」は断り、直す所を返す。選んだ後で上限が消えたら、聞いてからに戻る。"""
    assert choose(admin_client, outside="ask").json()["detail"]["code"] == "prefs_refused"          # 鍵が 1 つも無い
    ways(pod=True, limit=5, providers=2, budget=0, egress=("assistant",))
    refused = choose(admin_client, wake="never", outside="auto")
    assert refused.status_code == 422 and refused.json()["detail"]["where"] == "/settings/cloud" and prefs.wake() is None      # 片方だけ変わらない
    assert choose(admin_client, outside="ask").status_code == 200
    ways(providers=2, budget=3)
    assert choose(admin_client, outside="auto").json()["outside"] == "auto"
    runpod.update_settings(daily_limit_usd=None)
    shown = admin_client.get(f"{URL}/prefs").json()
    assert shown["outside"] == "ask" and shown["outside_limit"] == {"set": False, "where": "/settings/runpod"}


def test_a_closed_cloud_is_not_opened_wider_than_a_person_chose(admin_client, ways):
    """送ってよい機能を 1 つも選んでいない人の「聞いてから」は、機能を勝手に選ばず、選ぶ所を返す。"""
    ways(providers=1, budget=3)
    refused = choose(admin_client, outside="ask")
    assert refused.status_code == 422 and refused.json()["detail"]["where"] == "/settings/cloud" and not any(cloud.status()["egress"].values())
    ways(pod=True, limit=5)
    runpod.update_settings(auto_enabled=False)
    assert choose(admin_client, outside="ask").status_code == 200 and runpod.settings()["auto_enabled"] and not any(cloud.status()["egress"].values())


def test_every_pin_can_be_put_back_the_way_it_says(admin_client, rows, monkeypatch, tmp_path):  # noqa: F811
    """既定のままなら空。変えた物は 1 行ずつ出て、書いてある口をそのまま呼ぶと、その行だけが消える。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.features import registry as features
    from app.integrations.opencode import provider
    from app.integrations.opencode.router import router as opencode

    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path)
    monkeypatch.setattr(features, "is_enabled", lambda _name: True)
    dev = FastAPI()                                          # 試験の本体は OpenCode を起動しないので、本物の口だけを載せる
    dev.include_router(opencode, prefix="/api/v1")
    dev = TestClient(dev, cookies=admin_client.cookies)

    had = [row["id"] for row in admin_client.get(f"{URL}/pins").json()["pins"]]          # 同じ DB の前の試験が残した物（チームの機械など）
    usage_placement.set_chain("other", [{"node": "pc", "model": "", "when": []}], "wait")
    usage_placement.set_chain("opencode", [], "local")
    store.put("run", Setting(mode="fixed", machines=["pc"], wake=False))
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "keep_asleep": True}})
    nodes.set_chat_main("pc")
    provider.save_workflow({"child_mode": "auto"})
    found = {row["id"]: row for row in admin_client.get(f"{URL}/pins").json()["pins"] if row["id"] not in had}
    assert set(found) == {"llm", "usage:opencode", "kind:run", "keep-asleep:pc", "chat-main", "child-model"}
    assert "推論 PC" in found["llm"]["text"] and "「そのほか（既定）」の指定に従います" in found["usage:opencode"]["text"] and "寝ている機械を起こしません" in found["kind:run"]["text"]
    for ident, row in found.items():
        assert set(row) == {"id", "title", "text", "where", "reset"} and "戻すと" in row["text"]
        answer = (dev if ident == "child-model" else admin_client).request(row["reset"]["method"], f"/api/v1{row['reset']['path']}", json=row["reset"]["body"], headers=CSRF_HEADERS)
        assert answer.status_code == 200, (ident, answer.text)
        assert ident not in [one["id"] for one in admin_client.get(f"{URL}/pins").json()["pins"]]
    assert [row["id"] for row in admin_client.get(f"{URL}/pins").json()["pins"]] == had


def test_a_question_is_answered_by_its_owner_and_lets_one_turn_through(admin_client, ways, monkeypatch):
    """持ち主の分かる問いは、その人だけが見て答える。送る方の「はい」は 1 回の返事だけを通し、いいえ・期限切れは何も通さない。"""
    me = admin_client.get("/api/v1/auth/me").json()
    me = me.get("user", me)["id"]
    asks.own("turn-1", me)
    asks.own("turn-9", me + 1)
    mine, other = asks.outside("cloud:x/m", "assistant", turn="turn-1"), asks.outside("cloud:x/m", "assistant", turn="turn-9")
    assert asks.outside("cloud:x/m", "assistant", turn="turn-1").id == mine.id                # 同じ事を 2 度聞かない
    nobody = asks.outside("cloud:x/m", "opencode")
    assert {row["id"] for row in admin_client.get(f"{URL}/asks").json()["asks"]} == {mine.id, nobody.id}

    def answer(ident, yes):
        return admin_client.post(f"{URL}/asks/{ident}", json={"yes": yes}, headers=CSRF_HEADERS)

    assert answer(other.id, True).status_code == 404 and not asks.passes("cloud:x/m", "assistant", "turn-1")
    assert answer(mine.id, True).json() == {"ok": True, "what": "outside", "target": "cloud:x/m"} and answer(mine.id, True).status_code == 404
    asks.own("turn-2", me)
    assert not asks.passes("cloud:x/m", "assistant", "turn-9") and not asks.passes("cloud:x/other", "assistant", "turn-2") and not asks.passes("cloud:x/m", "opencode", "turn-2")
    assert asks.passes("cloud:x/m", "assistant", "turn-2") and asks.passes("cloud:x/m", "assistant", "turn-2")      # 道具の往復
    asks.own("turn-3", me)
    assert not asks.passes("cloud:x/m", "assistant", "turn-3")
    assert answer(nobody.id, False).json()["ok"] is False and not asks.passes("cloud:x/m", "opencode")
    late = asks.outside("cloud:x/m", "opencode")
    now = asks._now()
    monkeypatch.setattr(asks, "_now", lambda: now + asks.EXPIRES_S + 1)
    assert answer(late.id, True).status_code == 404


def test_saying_yes_to_a_machine_is_the_same_as_pressing_wake(admin_client, rows, ways, monkeypatch):  # noqa: F811
    """起こす方の「はい」は、起こし始めるだけで待たない。登録の消えた機械は 404。"""
    began = []
    monkeypatch.setattr(node_wake, "start", lambda node, **_: began.append(node["id"]))
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "02:00:00:00:00:01", "broadcast": "192.168.1.255"}})
    why = wake.Answer(False, "ask", True)
    asked = asks.wake(nodes.get("pc"), why)
    assert "推論 PC を起こして使いますか" in asked.text
    assert admin_client.post(f"{URL}/asks/{asked.id}", json={"yes": True}, headers=CSRF_HEADERS).json()["ok"] and began == ["pc"]
    gone = asks.wake({"id": "gone", "name": "x"}, why)
    assert admin_client.post(f"{URL}/asks/{gone.id}", json={"yes": True}, headers=CSRF_HEADERS).status_code == 404 and began == ["pc"]


@pytest.mark.parametrize(("node", "answered", "state"), [
    ({}, 0, "silent"),
    ({"power_log": [{"at": 1000, "what": "sleep", "by": "auto"}]}, 1030, "resting"),                     # 頼んでから切れるまでの返事は、起きたと読まない
    ({"power_log": [{"at": 1000, "what": "sleep", "by": "hand"}], "seen_at": 5000}, 0, "silent"),        # その後に起きて、知らないうちに消えた
    ({"power_log": [{"at": 1000, "what": "sleep"}, {"at": 2000, "what": "up"}]}, 2000, "silent"),
    ({"power_log": [{"at": 1000, "what": "sleep"}], "wake_fails": 1, "wake_failed_at": 1500}, 1000, "unreachable"),
    ({"power_log": [{"at": 1000, "what": "sleep"}, {"at": 9000, "what": "sleep"}], "wake_fails": 1, "wake_failed_at": 1500}, 9000, "resting"),      # 失敗の後に起きて、また休ませた
])
def test_resting_is_said_only_when_we_put_it_to_rest(node, answered, state):
    """こちらが休ませた記録があり、その後に起きていなければ「休んでいます」。無ければ言い切らない。起こして失敗した後は「届きません」。"""
    assert node_words.rest(node, answered) == state and node_words.say(state, "訳").endswith("。訳")


def test_the_view_says_how_it_rests_and_when_it_was_seen(rows):  # noqa: F811
    """nodes.view は、今の status を変えずに rest・rest_text・seen_at を足す。起きている機械の rest は空。最後に見た時刻は再起動の後も残る。"""
    from app.models_mgmt import node_ops

    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"}})
    st = nodes.state("pc")
    st.healthy, st.answered_at = True, 5000.0
    seen = nodes.view(nodes.get("pc"))
    assert (seen["status"], seen["rest"], seen["rest_text"], seen["seen_at"]) == ("up", "", "", 5000.0)
    node_ops.log_power("pc", "sleep", "auto", 5010.0)
    st.healthy = False
    node_ops._note_up()
    seen = nodes.view(nodes.get("pc"))
    assert (seen["status"], seen["rest"], seen["rest_text"]) == ("asleep", "resting", "休んでいます")
    assert nodes.get("pc")["seen_at"] == 5000.0
