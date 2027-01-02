"""サーバーモード（設定 → サーバーモード）と、試験の残りのプロセスの検出・片付け。

目的:
- 切り替えの API（settings.manage・監査）が入・切で期待どおりの順に動く／helper に渡す命令は `server-mode on|off|status` だけ。
- helper が許可の一覧に無い操作・unit を断る。止める常駐の表が helper と backend で一致する。sudoers は 3 行だけ。
- 使っていないモデルを 10 分で降ろす設定を入れ、切で（手で変えていなければ）戻す。再起動後も入のまま（状態の保存と reconcile）。
- 注意の文（端末と Chrome が閉じる・tmux/SSH から）が状態に入っている。
- 試験の残りのプロセスは、作業場（wt-*）の中・1 時間より古いものだけ検出・片付け、本番の Noesis-linux は対象外。
実機の systemd・デスクトップ・プロセスは触らない（subprocess・kill は差し替え）。
根拠: 利用者の依頼（2026-12-03）「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。
試験が起こした noesis.cli run が約 2.6GB 残っていた（12/03）。特権の操作（L2）なので強制の場所ごとに固定する。
対象: feature:remote, api:PUT /api/v1/settings/server-mode, file:helper/control-deck-hw-helper.py
"""
import importlib.util
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.display_power import service as display
from app.models_mgmt import runtime_policy
from app.server_mode import leftovers, service
from tests.conftest import CSRF_HEADERS, only_in
from tests.machine import linux_only

URL = "/api/v1/settings/server-mode"
REPO = Path(__file__).resolve().parents[2]


class Fake:
    def __init__(self, ready=True, linger=True, works=True):
        self.display_on, self.ready, self.linger, self.works = True, ready, linger, works
        self.calls: list[str] = []

    def install(self, monkeypatch, tmp_path):
        monkeypatch.setattr(service, "_state_path", lambda: tmp_path / "server-mode.json")
        monkeypatch.setattr(service, "unit_dir", lambda: tmp_path / "units")
        (tmp_path / "units").mkdir()
        (tmp_path / "units" / "control-deck-web.service").write_text("")
        monkeypatch.setattr(service, "_run", lambda argv, timeout=30: SimpleNamespace(returncode=0, stdout="inactive\n", stderr=""))
        monkeypatch.setattr(display, "manager_unit", lambda: "gdm.service")
        monkeypatch.setattr(display, "is_display_on", lambda unit: self.display_on)
        monkeypatch.setattr(display, "linger_enabled", lambda: self.linger)
        monkeypatch.setattr(service, "helper_ready", lambda: (self.ready, "" if self.ready else service.SETUP_MESSAGE))
        monkeypatch.setattr(service, "isolated", lambda: False)
        monkeypatch.setattr(service, "default_target", lambda: "graphical.target")
        monkeypatch.setattr(service, "_wait_display", lambda want_on, seconds=0: self.display_on == want_on)
        monkeypatch.setattr(service, "ram_snapshot", lambda top=8: {"at": 1, "total_mb": 96000, "available_mb": 50000, "top": []})
        only_in(monkeypatch, service, "time", sleep=lambda s: None)
        monkeypatch.setattr(service, "stop_user_units", lambda: self.calls.append("user-stop") or [])
        monkeypatch.setattr(leftovers, "summary", lambda: {"count": 0, "rss_mb": 0, "items": [], "age_minutes": 60})
        saved = {}
        self.pol = runtime_policy.RuntimePolicy(idle_unload_enabled=False, idle_unload_minutes=30)
        monkeypatch.setattr(runtime_policy, "get_policy", lambda: self.pol.model_copy())

        def save(p):
            saved.update(p.model_dump())
            self.pol = p
            return p
        monkeypatch.setattr(runtime_policy, "save_policy", save)
        self.saved = saved

        def call(action):
            self.calls.append(action)
            if action == "on" and self.works:
                self.display_on = False
            if action == "off":
                self.display_on = True
            return True, ""
        monkeypatch.setattr(service, "_call_helper", call)
        return self


def test_turn_on_then_off_sets_and_restores_everything(monkeypatch, tmp_path):
    fake = Fake().install(monkeypatch, tmp_path)
    on = service.set_server_mode(True)
    assert on["state"] == "ok" and on["status"]["enabled"] is True and fake.calls == ["on", "user-stop"]
    assert fake.saved["idle_unload_enabled"] is True and fake.saved["idle_unload_minutes"] == 10   # 使っていないモデルを 10 分で降ろす
    dropin = tmp_path / "units" / "control-deck-web.service.d" / service.DROPIN_NAME
    assert "MALLOC_ARENA_MAX=2" in dropin.read_text() and "MALLOC_TRIM_THRESHOLD_=262144" in dropin.read_text()
    assert not (tmp_path / "units" / "noesis.service.d").exists()     # unit が無ければ作らない
    assert on["status"]["last_switch"]["before"]["available_mb"] == 50000
    off = service.set_server_mode(False)
    assert off["state"] == "ok" and off["status"]["enabled"] is False and fake.calls[-1] == "off"
    assert fake.saved["idle_unload_enabled"] is False and fake.saved["idle_unload_minutes"] == 30   # 元へ戻る
    assert not dropin.exists()


def test_idle_minutes_keeps_a_shorter_user_value_and_respects_later_user_change(monkeypatch, tmp_path):
    fake = Fake().install(monkeypatch, tmp_path)
    fake.pol = runtime_policy.RuntimePolicy(idle_unload_enabled=True, idle_unload_minutes=5)
    state = service.apply_idle_policy({})
    assert state["set_policy"]["idle_unload_minutes"] == 5            # 短い値は延ばさない
    fake.pol.idle_unload_minutes = 20                                 # 入のあとに利用者が変えた
    service.restore_idle_policy(state)
    assert runtime_policy.get_policy().idle_unload_minutes == 20


def test_state_persists_across_restart_and_reconcile_reapplies(monkeypatch, tmp_path):
    fake = Fake().install(monkeypatch, tmp_path)
    service.set_server_mode(True)
    assert service.read_state()["enabled"] is True                    # 再起動後も入（保存される）
    assert service.status()["enabled"] is True
    fake.calls.clear()
    shutil_target = tmp_path / "units" / "control-deck-web.service.d" / service.DROPIN_NAME
    shutil_target.unlink()
    assert service.reconcile()["applied"] is True and shutil_target.exists()
    assert fake.calls == ["user-stop"]                                # デスクトップが止まっていれば常駐も揃える


def test_not_set_up_refuses_without_calling_helper(monkeypatch, tmp_path):
    fake = Fake(ready=False).install(monkeypatch, tmp_path)
    for want in (True, False):
        assert service.set_server_mode(want)["state"] == "needs_setup"
    assert fake.calls == [] and service.read_state() == {}


def test_enable_is_refused_without_linger(monkeypatch, tmp_path):
    fake = Fake(linger=False).install(monkeypatch, tmp_path)
    r = service.set_server_mode(True)
    assert r["state"] == "blocked" and fake.calls == []


def test_failed_enable_is_rolled_back(monkeypatch, tmp_path):
    fake = Fake(works=False).install(monkeypatch, tmp_path)
    r = service.set_server_mode(True)
    assert r["state"] == "error" and fake.calls == ["on", "off"] and fake.display_on is True
    assert fake.saved["idle_unload_enabled"] is False and service.read_state().get("enabled") is not True
    assert not (tmp_path / "units" / "control-deck-web.service.d" / service.DROPIN_NAME).exists()


def test_isolated_instance_touches_nothing(monkeypatch, tmp_path):
    fake = Fake().install(monkeypatch, tmp_path)
    monkeypatch.setattr(service, "isolated", lambda: True)
    assert service.set_server_mode(True)["state"] == "skipped" and fake.calls == []


def test_status_has_warning_units_and_never_lists_ssh_tailscale(monkeypatch, tmp_path):
    Fake().install(monkeypatch, tmp_path)
    s = service.status()
    assert "端末" in s["warning"] and "Chrome" in s["warning"] and "tmux" in s["warning"] and "SSH" in s["warning"]
    units = {u for row in s["units"] for u in row["units"]}
    assert "snapd.service" in units and "tracker-miner-fs-3.service" in units
    assert not any(k in u for u in units for k in ("ssh", "tailscale", "NetworkManager", "control-deck", "noesis", "gdm"))
    assert s["idle_minutes"] == 10


def test_helper_command_is_fixed(monkeypatch):
    seen = []
    monkeypatch.setattr(service, "_run", lambda argv, timeout=30: (seen.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr="")))
    service._call_helper("on")
    assert seen == [[str(service.SUDO_PATH), "-n", str(service.HELPER_PATH), "server-mode", "on"]]
    seen.clear()
    assert service._call_helper("rm -rf /")[0] is False and seen == []


def test_api_requires_permission_and_audits(admin_client, monkeypatch, tmp_path):
    Fake().install(monkeypatch, tmp_path)
    assert admin_client.get(URL).json()["helper_ready"] is True
    assert admin_client.put(URL, json={"enabled": True}, headers=CSRF_HEADERS).json()["state"] == "ok"
    assert admin_client.put(URL, json={"enabled": False}, headers=CSRF_HEADERS).json()["status"]["enabled"] is False
    assert admin_client.put(URL, json={"enabled": True, "x": 1}, headers=CSRF_HEADERS).status_code == 422
    text = str(admin_client.get("/api/v1/audit?limit=30").json())
    assert "server_mode.enable" in text and "server_mode.disable" in text


def test_home_summary_host_has_server_mode_flag(monkeypatch, tmp_path):
    Fake().install(monkeypatch, tmp_path)
    import asyncio

    from app.home import summary
    assert asyncio.run(summary._host(None))["server_mode"] is False
    service.set_server_mode(True)
    assert asyncio.run(summary._host(None))["server_mode"] is True


# ---- helper（実機の systemd は呼ばない） ----

def _helper():
    spec = importlib.util.spec_from_file_location("hw_helper_server_mode", REPO / "helper" / "control-deck-hw-helper.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSystemctl:
    def __init__(self, enabled=("snapd.service", "cups.service")):
        self.calls, self.enabled = [], set(enabled)

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        verb = argv[2]
        unit = argv[-1]
        if verb == "show":
            if unit == "display-manager.service":
                return SimpleNamespace(returncode=0, stdout="Id=gdm.service\nLoadState=loaded\n")
            return SimpleNamespace(returncode=0, stdout="loaded\n" if unit in self.enabled | {"gdm.service"} else "not-found\n")
        if verb == "is-enabled":
            return SimpleNamespace(returncode=0, stdout="enabled\n" if unit in self.enabled else "disabled\n")
        if verb == "is-active":
            return SimpleNamespace(returncode=0, stdout="active\n" if unit in self.enabled else "inactive\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@linux_only("systemd と sudo の補助プログラム")
def test_helper_on_off_uses_only_allowlisted_units_and_restores_only_what_it_disabled(monkeypatch, tmp_path, capsys):
    helper = _helper()
    fake = FakeSystemctl()
    monkeypatch.setattr(helper.subprocess, "run", fake)
    monkeypatch.setattr(helper, "SERVER_MODE_STATE", tmp_path / "state" / "server-mode.json")
    helper.control_server_mode("on")
    verbs = [(c[2], c[-1]) for c in fake.calls if c[2] in ("set-default", "disable", "stop", "enable", "start")]
    assert ("set-default", "multi-user.target") in verbs and ("stop", "gdm.service") in verbs
    assert {u for v, u in verbs if v == "disable"} == {"snapd.service", "cups.service"}
    assert not any(c[2] == "isolate" for c in fake.calls)
    allowed = {u for _i, us in helper.SERVER_MODE_UNITS for u in us} | {"gdm.service", "multi-user.target", "graphical.target"}
    assert all(c[-1] in allowed for c in fake.calls if c[2] in ("disable", "enable", "stop", "start", "set-default"))
    fake.calls.clear()
    fake.enabled = set()
    helper.control_server_mode("off")
    after = [(c[2], c[-1]) for c in fake.calls if c[2] in ("set-default", "enable", "start")]
    assert ("set-default", "graphical.target") in after and ("start", "gdm.service") in after
    assert {u for v, u in after if v == "enable"} == {"snapd.service", "cups.service"}   # 入で止めたものだけ戻す
    assert not (tmp_path / "state" / "server-mode.json").exists()


def test_helper_refuses_unknown_operations():
    helper = _helper()
    for bad in ("isolate", "restart", "on; reboot", "", "ON"):
        with pytest.raises(SystemExit):
            helper.control_server_mode(bad)


def test_unit_tables_match_between_helper_and_backend():
    helper = _helper()
    assert [(i, tuple(u)) for i, u in helper.SERVER_MODE_UNITS] == [(i, tuple(u)) for i, _l, u in service.SYSTEM_UNITS]


def test_sudoers_allows_exactly_three_server_mode_commands():
    text = (REPO / "deploy" / "sudoers" / "control-deck-hw-helper.in").read_text()
    lines = [ln.rsplit("helper ", 1)[1] for ln in text.splitlines() if " server-mode" in ln]
    assert lines == ["server-mode on", "server-mode off", "server-mode status"]


# ---- 試験の残りのプロセス ----

def _row(argv, started, uid=None):
    return {"pid": 0, "argv": argv, "started": started, "rss": 100 * 2**20}


def test_scan_finds_only_old_processes_in_workspaces_not_production(monkeypatch, tmp_path):
    root_wt, prod = tmp_path / "wt-a", tmp_path / "Noesis-linux"
    now = time.time()
    table = {
        101: _row([str(root_wt / ".venv/bin/python"), "-m", "noesis.cli", "run"], now - 7200),     # 検出
        102: _row([str(root_wt / ".venv/bin/python"), "-m", "noesis.cli", "run"], now - 600),      # 新しい（試験が動いているかも）
        103: _row([str(prod / ".venv/bin/python"), "-m", "noesis.cli", "run"], now - 99999),       # 本番
        104: _row([str(root_wt / ".venv/bin/python"), "-m", "pytest", "-q"], now - 5000),          # 検出
        105: _row([str(root_wt / ".venv/bin/python"), "-m", "http.server"], now - 99999),          # 表に無い
        106: _row(["python", "-m", "noesis.cli", "run"], now - 99999),                              # 相対パスは対象外
    }
    monkeypatch.setattr(leftovers, "_read", lambda pid: ({**table[pid], "pid": pid} if pid in table else None))
    monkeypatch.setattr(leftovers, "_PROC", SimpleNamespace(iterdir=lambda: [SimpleNamespace(name=str(p)) for p in table]))
    found = leftovers.scan(now=now, roots=[root_wt])
    assert sorted(r["pid"] for r in found) == [101, 104]
    assert {r["workspace"] for r in found} == {"wt-a"} and all(r["rss_mb"] == 100 for r in found)


def test_cleanup_kills_only_scanned_and_rechecks_before_signal(monkeypatch):
    now = time.time()
    state = {7: {"pid": 7, "argv": ["/x/wt-a/.venv/bin/python", "-m", "noesis.cli", "run"], "started": now - 9000, "rss": 2**20}}
    alive = {7}
    monkeypatch.setattr(leftovers, "scan", lambda *a, **k: [{"pid": 7, "started": now - 9000, "rss_mb": 1}])
    monkeypatch.setattr(leftovers, "_read", lambda pid: state[pid] if pid in alive else None)
    sent = []
    monkeypatch.setattr(leftovers.os, "kill", lambda pid, sig: (sent.append((pid, sig)), alive.discard(pid)))
    monkeypatch.setattr(leftovers, "_zombie", lambda pid: False)
    only_in(monkeypatch, leftovers, "time", sleep=lambda s: None)
    result = leftovers.cleanup(grace=1)
    assert result["killed"] == 1 and result["remaining"] == 0 and [p for p, _s in sent] == [7]
    # 起動時刻が変わった（pid の使い回し）なら送らない
    alive.add(7)
    state[7] = {**state[7], "started": now}
    sent.clear()
    leftovers.cleanup(grace=0)
    assert sent == []


def test_work_roots_exclude_production_checkout():
    names = {p.name for p in leftovers.work_roots()}
    assert all(n.startswith("wt-") for n in names)


def test_selftest_reports_leftovers(monkeypatch):
    from app.diagnostics import selftest
    monkeypatch.setattr(leftovers, "summary", lambda: {"count": 3, "rss_mb": 2600, "items": [], "age_minutes": 60})
    monkeypatch.setattr(selftest, "host", SimpleNamespace(has_systemd=True))
    status, detail = selftest._test_leftovers()
    assert status == "warn" and "3 個" in detail and "2600" in detail
    monkeypatch.setattr(leftovers, "summary", lambda: {"count": 0, "rss_mb": 0, "items": [], "age_minutes": 60})
    assert selftest._test_leftovers()[0] is True
    monkeypatch.setattr(selftest, "host", SimpleNamespace(has_systemd=False))
    monkeypatch.setattr(leftovers, "summary", lambda: pytest.fail("/proc を読む検査を Mac で呼んだ"))
    assert "この機械では調べません" in selftest._test_leftovers()[1], "見ていないのに「残りなし」と言わない"


def test_cleanup_api_audited(admin_client, monkeypatch):
    monkeypatch.setattr(leftovers, "cleanup", lambda: {"killed": 2, "remaining": 0, "rss_mb": 300})
    monkeypatch.setattr(leftovers, "summary", lambda: {"count": 0, "rss_mb": 0, "items": [], "age_minutes": 60})
    r = admin_client.post(URL + "/leftovers/cleanup", headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["killed"] == 2
    assert "server_mode.cleanup" in str(admin_client.get("/api/v1/audit?limit=20").json())
