"""オプション機能の自動更新（1 日 1 回、決めた時刻に）。

目的: 時刻を過ぎたらその日に 1 回だけ、使われていないときに更新すること。対象は ControlDeck が導入した
壊れていない機能だけで、1 つの失敗で残りを止めないこと。根拠: 2026-11-20 利用者の依頼
「オプション機能を 1 日 1 回、時間を決めて自動でバージョンアップ。ボタンと時間設定を付けて」。
"""
import asyncio
import contextlib
from datetime import datetime

import pytest

from app.features import auto_update
from tests.conftest import only_in


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    started: list[str] = []
    monkeypatch.setattr(auto_update, "start_job", lambda *a, trigger="manual", **k: started.append(trigger))
    monkeypatch.setattr(auto_update, "running", lambda: False)
    busy: list[str] = []
    from app.maintenance import auto_update as core, self_update

    monkeypatch.setattr(core, "busy_reasons", lambda: list(busy))
    from app.models_mgmt import node_status

    monkeypatch.setattr(node_status, "lent_out", lambda: [])
    monkeypatch.setattr(self_update, "_saved_state", lambda: {})
    monkeypatch.setattr(auto_update, "_awake_since", None)
    monkeypatch.setattr(auto_update, "_free_since", None)
    return {"started": started, "busy": busy}


def at(hhmm: str, day: int = 20) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 11, day, hour, minute)


def test_off_by_default_and_time_is_validated(env):
    assert auto_update.get_settings() == {"enabled": False, "time": "04:00"}
    assert not asyncio.run(auto_update.tick(at("12:00")))
    with pytest.raises(ValueError):
        auto_update.save_settings({"time": "24:00"})
    assert auto_update.save_settings({"enabled": True, "time": "03:30"}) == {"enabled": True, "time": "03:30"}


def test_runs_once_a_day_after_the_time(env):
    auto_update.save_settings({"enabled": True, "time": "03:30"})
    assert not asyncio.run(auto_update.tick(at("03:29")))
    assert asyncio.run(auto_update.tick(at("03:30")))
    assert not asyncio.run(auto_update.tick(at("10:00"))), "同じ日に 2 回走った"
    assert asyncio.run(auto_update.tick(at("03:31", day=21)))
    assert env["started"] == ["schedule", "schedule"]


def test_waits_while_in_use(env):
    auto_update.save_settings({"enabled": True, "time": "03:00"})
    env["busy"].append("LLM の推論中")
    assert not asyncio.run(auto_update.tick(at("03:05")))
    env["busy"].clear()
    assert asyncio.run(auto_update.tick(at("05:40"))), "空いたら同じ日のうちに走る"


class Night:
    """見張りの繰り返しを、試験の時計で回す。plan は 1 分ごとに呼ばれ、眠っていた秒を返せる。"""

    def __init__(self, monkeypatch, hhmm: str) -> None:
        self.now, self.mono, self.minute = at(hhmm).timestamp(), 1000.0, 0
        self.patch = monkeypatch
        only_in(monkeypatch, auto_update, "time", time=lambda: self.now, monotonic=lambda: self.mono)
        clock = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(clock.now, tz)

        monkeypatch.setattr(auto_update, "datetime", Clock)

    def said(self) -> str:
        return auto_update.awaited(datetime.fromtimestamp(self.now))

    def run(self, minutes: int, plan=lambda minute: 0) -> None:
        end = self.minute + minutes

        async def sleep(seconds):
            if self.minute >= end:
                raise asyncio.CancelledError
            self.minute += 1
            self.mono += seconds                                     # 眠っている間、monotonic は進まない
            self.now += seconds + (plan(self.minute) or 0)

        only_in(self.patch, auto_update, "asyncio", sleep=sleep)
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(auto_update.feature_auto_update_loop())


def test_a_machine_is_kept_awake_shortly_before_the_update(env, monkeypatch):
    """目的: 決めた時刻の直前に眠らせない。評価: 10 分前からだけ理由が出る。切・済んだ日・見張りの無い起動では出ない。日をまたぐ時刻でも同じ。
    対象: file:backend/app/features/auto_update.py（awaited）。根拠: 2027-01-02 の通しの試しで、10 分後に更新がある機械が自動で眠った。"""
    auto_update.save_settings({"enabled": True, "time": "18:00"})
    assert auto_update.awaited(at("17:55")) == ""
    monkeypatch.setattr(auto_update, "_awake_since", 0.0)
    assert auto_update.awaited(at("17:49")) == "" and "もうすぐ予約がある" in auto_update.awaited(at("17:50"))
    auto_update.save_settings({"time": "00:05"})
    auto_update._write(auto_update._state_path(), {"scheduled_date": "2026-11-20"})
    assert "7 分後" in auto_update.awaited(at("23:58")) and auto_update.awaited(at("00:01")) == ""
    auto_update.save_settings({"enabled": False})
    assert auto_update.awaited(at("23:58")) == ""


def test_an_update_missed_in_sleep_waits_for_the_work_the_machine_was_woken_for(env, monkeypatch):
    """目的: 時刻を眠って過ぎた機械が仕事のために起こされても、すぐには更新しない。起きて 10 分たち、任された仕事も済んでから始め、始まるまで眠らせない。
    評価: 17:00 に起動し、17:03 から 19:00 まで眠る。起きた直後・仕事の間・仕事の後に、始めた回数と眠らせない理由を見る。
    対象: file:backend/app/features/auto_update.py, file:backend/app/models_mgmt/node_status.py（lent_out）。根拠: 2027-01-02 の通しの試し。起きて 1 分以内に更新の判断が走った。"""
    from app.models_mgmt import node_status

    work: list[str] = []
    monkeypatch.setattr(node_status, "lent_out", lambda: list(work))
    auto_update.save_settings({"enabled": True, "time": "18:00"})
    night = Night(monkeypatch, "17:00")
    seen = {}

    def plan(minute):
        seen[minute] = (len(env["started"]), bool(night.said()))
        if minute == 8:
            work.append("任された仕事 1 件")
        if minute == 40:
            work.clear()
        return 7000 if minute == 3 else 0

    night.run(45, plan)
    assert seen[3] == (0, False)
    assert seen[5] == (0, True) and seen[7] == (0, True)             # 起きた直後。始めず、眠らせない
    assert seen[39][0] == 0                                          # 仕事の間
    assert env["started"] == ["schedule"] and seen[42][0] == 1 and seen[44] == (1, False)


def test_an_update_that_cannot_start_does_not_keep_the_machine_awake(env, monkeypatch):
    """目的: 更新が始められないまま、機械がいつまでも眠れなくならない。始めて失敗した分は、その日はもう待たない。
    評価: 判断が毎回失敗する形と、本体の更新が「実行中」のままの形で、理由が 15 分で消えることを見る。対象: awaited・feature_auto_update_loop。根拠: 同上。"""
    from app.maintenance import self_update
    from app.models_mgmt import node_status

    def broken():
        raise RuntimeError("確かめられない")

    auto_update.save_settings({"enabled": True, "time": "18:00"})
    for name, module, value in (("lent_out", node_status, broken), ("_saved_state", self_update, lambda: {"phase": "running"})):
        with monkeypatch.context() as patch:
            patch.setattr(module, name, value)
            patch.setattr(auto_update, "_free_since", None)
            night = Night(patch, "18:30")
            night.run(5)
            assert night.said()
            night.minute = 0
            held = []
            night.run(25, lambda _minute: held.append(bool(night.said())))      # noqa: B023
            assert held[0] and not held[-1] and not env["started"]


def test_updates_only_managed_healthy_features_and_keeps_going(monkeypatch, env):
    from app.features import gpu_runtime, registry

    items = [
        {"id": "opencode-v2", "name": "OpenCode", "kind": "npm", "installed": True, "managed": True, "version": "1.0"},
        {"id": "broken", "name": "壊れ", "kind": "npm", "installed": True, "managed": True, "version": "1", "error": "x"},
        {"id": "external", "name": "外部", "kind": "npm", "installed": True, "managed": False, "version": "1"},
        {"id": "supertonic", "name": "音声", "kind": "speech-engine", "installed": True, "managed": True},
        {"id": "llama-cpp", "name": "llama.cpp", "kind": "gpu-runtime", "installed": True, "managed": True, "version": "b1"},
        {"id": "strata", "name": "Strata", "kind": "gpu-runtime", "installed": True, "managed": True, "version": "v1"},
        {"id": "plugin", "name": "拡張", "kind": "npm", "installed": True, "managed": True, "version": "2.0"},
        # 止まっては困る常駐（非公開の目録の印）は、更新で止まる時を人が選ぶ。自動では取りに行かない（2027-01-01）
        {"id": "resident", "name": "常駐", "kind": "release-bundle", "installed": True, "managed": True, "version": "1.0", "keep_running": True},
    ]
    monkeypatch.setattr(registry, "list_features", lambda: [dict(i) for i in items])
    called: list[str] = []

    def update(feature_id):
        called.append(feature_id)
        if feature_id == "opencode-v2":
            raise registry.FeatureError("npm に届きません")
        return {"version": "2.0"}

    async def release_status(feature_id):
        return {"update_available": feature_id == "llama-cpp", "error": ""}

    async def gpu_update(feature_id, job=None):
        called.append(feature_id)
        return {"version": "b2"}

    monkeypatch.setattr(registry, "update", update)
    monkeypatch.setattr(gpu_runtime, "release_status", release_status)
    monkeypatch.setattr(gpu_runtime, "update", gpu_update)
    sent: list[str] = []

    async def notify(title, message):
        sent.append(title)

    from app.maintenance import auto_update as core

    monkeypatch.setattr(core, "notify", notify)
    result = asyncio.run(auto_update.run_all(trigger="manual"))
    assert called == ["opencode-v2", "llama-cpp", "plugin"], "対象外を更新した / 新版の無い GPU ランタイムを更新した"
    status = {r["id"]: r["status"] for r in result["results"]}
    assert status == {"opencode-v2": "failed", "llama-cpp": "updated", "strata": "current", "plugin": "current"}
    assert auto_update.get_state()["finished_at"]
    assert sent == ["オプション機能の更新で失敗がありました"]


def test_api_routes_are_not_taken_by_feature_actions(admin_client, monkeypatch, tmp_path):
    """/features/auto-update は /{feature_id}/{action} に取られない（固定のパスを先に置く）。"""
    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    headers = {"X-Requested-With": "ControlDeck"}
    r = admin_client.get("/api/v1/features/auto-update")
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = admin_client.put("/api/v1/features/auto-update", json={"enabled": True, "time": "05:15"}, headers=headers)
    assert r.status_code == 200 and r.json()["time"] == "05:15"
    assert admin_client.put("/api/v1/features/auto-update", json={"time": "5:15"}, headers=headers).status_code == 422
    # start_job は差し替えない（本物の jobs.create を通す。差し替えていて「no running event loop」の 500 を見逃した）
    ran: list[str] = []

    async def fake_run_all(job=None, *, trigger="manual"):
        ran.append(trigger)
        return {"results": []}

    monkeypatch.setattr(auto_update, "run_all", fake_run_all)
    monkeypatch.setattr(auto_update, "running", lambda: False)
    r = admin_client.post("/api/v1/features/auto-update/run-jobs", headers=headers)
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    import time as _time
    for _ in range(50):
        if admin_client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "succeeded":
            break
        _time.sleep(0.05)
    assert ran == ["manual"]


@pytest.mark.parametrize(("isolated", "chosen", "runs"), [("", "", True), ("1", "", False), ("1", "0", False), ("1", "1", True)])
def test_an_isolated_copy_updates_features_only_when_chosen(monkeypatch, isolated, chosen, runs):
    """目的: 隔離したまま使い続ける本体でも、更新を許した起動ならオプション機能の自動更新が動く。検証用の起動では動かない。
    根拠: 2026-12-27 Mac の本体で設定を「入」にしても、隔離の印だけを見て繰り返しを終えていた（本体の自動更新で前に直したのと同じ誤り）。
    対象: feature_auto_update_loop。評価: 更新を許した起動と本番だけが、時刻の判断まで進む。"""
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", isolated)
    monkeypatch.setenv("CONTROL_DECK_ISOLATED_UPDATE", chosen)
    ticks = []

    async def tick(now):
        ticks.append(now)
        raise asyncio.CancelledError

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(auto_update, "tick", tick)
    only_in(monkeypatch, auto_update, "asyncio", sleep=no_wait)
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(auto_update.feature_auto_update_loop())
    assert bool(ticks) is runs


@pytest.mark.parametrize("published,updated,status", [("0.1.8", [], "current"), ("0.1.9", ["resident"], "updated"), (None, [], "failed")])
def test_a_resident_addon_is_not_restarted_for_the_same_version(monkeypatch, env, published, updated, status):
    """常駐する拡張（release-bundle）は、公開されている版が変わった時だけ入れ直す。

    目的: 同じ版を毎日取り直して、動いているサービスを止めないこと。確かめられない時も触らないこと。
    根拠: 2026-12-27、Mac で最新の版の拡張が自動更新のたびに起動し直していた。Linux でも毎日、版の同じ3つが起動し直していた。
    """
    from app.features import registry, release_bundle

    def metadata(_spec):
        if published is None:
            raise release_bundle.ReleaseBundleError("release metadata could not be loaded")
        name = f"resident-{published}-linux-x86_64.tar.gz"
        return {"tag_name": f"v{published}", "assets": [{"name": name}, {"name": name + ".sha256"}]}

    monkeypatch.setitem(registry.FEATURES, "resident", {"kind": "release-bundle", "addon_id": "resident", "artifact_name": "resident-{version}-{platform}-{arch}.tar.gz"})
    monkeypatch.setattr(release_bundle, "host_platform", lambda: ("linux", "x86_64"))
    monkeypatch.setattr(release_bundle, "_metadata", metadata)
    called: list[str] = []
    monkeypatch.setattr(registry, "update", lambda feature_id: called.append(feature_id) or {"version": published})
    item = {"id": "resident", "name": "常駐", "kind": "release-bundle", "installed": True, "managed": True, "version": "0.1.8"}
    result = asyncio.run(auto_update._update_one(item))
    assert (called, result["status"], result["before"]) == (updated, status, "0.1.8")
