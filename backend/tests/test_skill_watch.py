"""動いている間の守り（スキル段 7）。

目的と根拠: 設計書 docs/design-skill-system.md 9 章・11 章の段 7、利用者の要望「おかしな動きをするスキルはチェックできるようにして」（2026-12-02）。
- 外への通信の許可はスキルごと。そのスキルを渡した実行の箱の proxy にだけ宛先が足り、全体の PROFILES は変わらない。既定は何も足さない。
- 検知 4 種: 箱が断った宛先とスキルの結び付け・関所が断った実行のスキル・ハッシュの不一致・検査の決まりを変えたあとの再検査で悪化。
- 知らせ（要対応）は同じものを 1 行にまとめ、既読にでき、新しい宛先が出たときだけ開き直す。
- 止め方: 外から入れたスキルを全部止める（同梱は残す）。次の実行から渡らない。監査 skill.block・skill.kill_switch。
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from app.maintenance import egress_proxy
from app.skills import catalog, delivery, registry, scan, watch
from tests.test_skill_delivery import SKILL_ID, _install, real


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path)
    return _install(tmp_path)


def _external(monkeypatch):
    """同梱ではない（外から入れた）スキルとして扱う。"""
    entry = dataclasses.replace(catalog.BY_ID[SKILL_ID], source="git")
    monkeypatch.setattr(registry, "all_entries", lambda: [entry])


def _grant_egress(root: Path, hosts: list[str]) -> None:
    path = root / "skills" / "state.json"
    state = json.loads(path.read_text())
    state["installed"][SKILL_ID]["grants"]["egress"] = hosts
    path.write_text(json.dumps(state))


def test_egress_is_empty_by_default_and_only_the_granted_host_is_added(tmp_path, installed):
    assert delivery.resolve("cli_box")[0].egress == ()
    _grant_egress(tmp_path, ["cdn.jsdelivr.net"])
    assert delivery.resolve("cli_box")[0].egress == ("cdn.jsdelivr.net",)
    extra = frozenset({"cdn.jsdelivr.net"})
    assert egress_proxy.decide("claude", "cdn.jsdelivr.net:443", extra)[0] is True
    assert egress_proxy.decide("claude", "cdn.jsdelivr.net:443")[0] is False          # 渡していない実行の proxy では通らない
    assert "cdn.jsdelivr.net" not in egress_proxy.PROFILES["claude"]                  # 全体の許可は変わらない
    assert egress_proxy.decide("claude", "evil.example:443", extra)[1] == "host-not-allowed"
    assert egress_proxy.decide("claude", "cdn.jsdelivr.net:80", extra)[1] == "port-not-allowed"


def test_grant_hosts_are_validated(installed):
    assert watch.clean_hosts(["CDN.jsdelivr.net", "cdn.jsdelivr.net"]) == ["cdn.jsdelivr.net"]
    for bad in ("*.example.com", "10.0.0.1", "a.example:8080", "has space.example"):
        with pytest.raises(registry.SkillError):
            watch.clean_hosts([bad])
    with pytest.raises(ValueError):
        egress_proxy.parse_extra("1.2.3.4")
    result = registry.set_grants(SKILL_ID, egress=["cdn.jsdelivr.net"])
    assert result["grants"]["egress"] == ["cdn.jsdelivr.net"] and registry.set_grants(SKILL_ID, scripts=False)["grants"]["egress"] == ["cdn.jsdelivr.net"]


@real
def test_only_the_run_that_was_given_the_skill_gets_the_host(tmp_path, installed, monkeypatch):
    from app.maintenance import cli_box

    _grant_egress(tmp_path, ["cdn.jsdelivr.net"])
    given = cli_box.Run("claude", tmp_path, skills=None)
    other = cli_box.Run("claude", tmp_path, skills={"other-skill"})
    try:
        given.stage_skills()
        other.stage_skills()
        assert given.extra_hosts == ["cdn.jsdelivr.net"] and given.skill_ids == [SKILL_ID]
        assert other.extra_hosts == [] and other.skill_ids == []
    finally:
        shutil.rmtree(given.dir, ignore_errors=True)
        shutil.rmtree(other.dir, ignore_errors=True)


def test_denied_hosts_are_tied_to_the_skills_of_that_run(installed, monkeypatch):
    from app.maintenance import cli_box

    rows = [{"ts": 1000.0, "profile": "claude", "target": "evil.example:443", "run": "r1"},
            {"ts": 1001.0, "profile": "claude", "target": "other.example:443", "run": "r2"},
            {"ts": 1002.0, "profile": "claude", "target": "shared.example:443"}]
    monkeypatch.setattr(cli_box, "denied_recent", lambda limit=50: rows)
    assert watch.collect_egress([SKILL_ID], run="r1", profile="claude", started=999, agent="claude", dedicated=True) == 1
    assert watch.collect_egress([SKILL_ID], run="r9", profile="claude", started=999, agent="claude", dedicated=False) == 1
    (row,) = watch.signals()
    assert row["kind"] == "egress_denied" and set(row["details"]) == {"evil.example", "shared.example"}
    assert watch.collect_egress([], run="r1", profile="claude", started=0, agent="claude", dedicated=True) == 0


def test_hosts_of_the_cli_vendor_are_not_blamed_on_skills(installed, monkeypatch):
    """目的: CLI が自分の作り元（計測・画像置き場）へ出そうとした分を、スキルの警告にしない。似た名前の別の宛先は今までどおり警告する。
    根拠: 2026-12-23 利用者の報告（Codex の oaiusercontent.com が、渡していた全部のスキルの警告としてホームに 7 件並んだ）。"""
    from app.maintenance import cli_box

    def rows(*hosts):
        monkeypatch.setattr(cli_box, "denied_recent", lambda limit=50: [{"ts": 1000.0, "profile": "codex", "target": f"{h}:443", "run": "r1"} for h in hosts])
        return watch.collect_egress([SKILL_ID], run="r1", profile="codex", started=999, agent="codex", dedicated=True)

    assert rows("sdmntprwestus.oaiusercontent.com", "ab.chatgpt.com") == 0 and watch.signals() == []
    assert rows("eviloaiusercontent.com", "oaiusercontent.com.evil.example", "api.anthropic.com") == 3      # 末尾の区切りまで見る・ほかの CLI の作り元は許さない
    assert not egress_proxy.decide("codex", "x.oaiusercontent.com:443")[0]                                # 通すようにはしていない


def test_old_vendor_rows_are_dropped_and_same_signals_become_one_notice(installed, monkeypatch):
    """目的: 前の版がためた記録も作り元の分を外して見せ、同じ中身の検知は 1 行の要対応にまとめる（既読は今までどおりスキルごと）。"""
    monkeypatch.setattr(registry, "all_entries", lambda: [catalog.BY_ID[SKILL_ID]])
    watch.record_signal("egress_denied", SKILL_ID, "ab.chatgpt.com")
    assert watch.signals() == [] and watch.notices() == []
    watch.record_signal("egress_denied", SKILL_ID, "evil.example")
    (row,) = watch.signals()
    assert row["details"] == {"evil.example": 1} and row["count"] == 1
    one = {"kind": "gate_denied", "details": {"守る資料の指紋 gateway": 130}, "count": 130, "level": "attention", "first_at": 5.0, "last_at": 9.0}
    monkeypatch.setattr(watch, "signals", lambda include_acked=True: [{**one, "key": f"sk-{n}", "skill_name": n} for n in ("画像", "音楽", "効果音", "3D")])
    (notice,) = watch.notices()
    assert "画像・音楽・効果音 ほか 1 本" in notice["title"] and "外へは出ていません" in notice["message"]


def test_closing_a_grouped_notice_marks_every_member_as_read(installed, admin_client, monkeypatch, tmp_path):
    """目的: ホームで 1 行にまとめた検知を × で閉じると、その中身が全部既読になること。
    根拠: 2026-12-26 利用者「MAC で要対応が出ており、消せない」。4 本のスキルに付いた同じ検知を、診断で 1 本ずつ既読にするしかなかった。
    対象: feature:skills, file:backend/app/skills/watch.py, file:backend/app/alerts/home_notice.py。評価: まとめた 4 件だけが既読になり、別の検知は残る。"""
    from app.alerts import home_notice
    from tests.test_skill_scan import CSRF_HEADERS

    monkeypatch.setattr(home_notice, "_path", lambda: tmp_path / "dismissed.json")
    row = {"kind": "gate_denied", "details": {"守る資料の指紋 gateway": 130}, "count": 130, "first_at": 5.0, "last_at": 9.0, "acked_at": 0}
    keys = ["sk-a", "sk-b", "sk-c", "sk-d"]
    stored = {k: {**row, "key": k, "skill_id": k} for k in keys} | {"sk-z": {**row, "key": "sk-z", "skill_id": "sk-z", "count": 2}}
    watch._write("watch.json", {"signals": stored})
    monkeypatch.setattr(watch, "signals", lambda include_acked=True: [
        {**r, "skill_name": r["key"], "level": "attention"} for r in watch._read("watch.json")["signals"].values() if include_acked or not r["acked_at"]])
    group = next(n for n in watch.notices() if n["key"].startswith("skill:sg-"))
    assert admin_client.post("/api/v1/home-notices/dismiss", json={"key": group["key"]}, headers=CSRF_HEADERS).status_code == 200
    after = watch._read("watch.json")["signals"]
    assert all(after[k]["acked_at"] for k in keys) and not after["sk-z"]["acked_at"]
    assert [n["key"].split(":")[1] for n in watch.notices()] == ["sk-z"]


def test_gate_denial_marks_only_skills_of_running_runs(installed):
    assert watch.note_gate_denied("守る資料の指紋") == 0 and watch.signals() == []
    watch.begin_run("opencode", "run7", [SKILL_ID])
    assert watch.note_gate_denied("守る資料の指紋", "gateway") == 1
    (row,) = watch.signals()
    assert row["kind"] == "gate_denied" and row["skill_id"] == SKILL_ID
    watch.end_run("opencode", "run7")
    assert watch.note_gate_denied("守る資料の指紋") == 0


def test_hash_mismatch_is_disabled_and_shown_as_a_signal(installed):
    (installed / "references" / "guide.md").write_text("tampered\n")
    assert delivery.resolve("cli_box") == []
    (row,) = watch.signals()
    assert row["kind"] == "integrity" and row["level"] == "error"
    assert [n["to"] for n in watch.notices()] == ["/diagnostics#skills"]


def test_old_auto_disable_records_are_picked_up(tmp_path, installed):
    path = tmp_path / "skills" / "state.json"
    state = json.loads(path.read_text())
    state["installed"][SKILL_ID].update(enabled=False, disabled_reason="integrity", disabled_at="2026-12-01T00:00:00+00:00")
    path.write_text(json.dumps(state))
    assert [r["kind"] for r in watch.signals()] == ["integrity"]


def test_same_thing_is_one_row_and_can_be_acknowledged(installed):
    for host in ("a.example", "b.example", "a.example"):
        watch.record_signal("egress_denied", SKILL_ID, host)
    (row,) = watch.signals()
    assert row["count"] == 3 and row["details"] == {"a.example": 2, "b.example": 1}
    assert len(watch.notices()) == 1
    watch.acknowledge()
    assert watch.notices() == [] and len(watch.signals()) == 1
    watch.record_signal("egress_denied", SKILL_ID, "a.example")             # 同じ宛先は既読のまま
    assert watch.notices() == []
    watch.record_signal("egress_denied", SKILL_ID, "c.example")             # 新しい宛先は開き直す
    assert len(watch.notices()) == 1


def test_rescan_worse_disables_external_skills_only(tmp_path, installed, monkeypatch):
    _external(monkeypatch)
    monkeypatch.setattr(scan, "scan", lambda *a, **k: type("R", (), {"verdict": "不合格"})())
    first = watch.rescan(force=True)
    assert first["worse"] == [{"id": SKILL_ID, "before": "要確認", "after": "不合格"}]
    assert registry.status(SKILL_ID)["disabled_reason"] == "rescan" and registry.status(SKILL_ID)["enabled"] is False
    assert {r["kind"] for r in watch.signals()} == {"rescan_worse"}
    assert watch.rescan()["ran"] is False                                    # 決まりが同じなら 1 回だけ


def test_rescan_never_disables_bundled_skills(installed, monkeypatch):
    monkeypatch.setattr(scan, "scan", lambda *a, **k: type("R", (), {"verdict": "不合格"})())
    assert watch.rescan(force=True)["checked"] == 0 and registry.status(SKILL_ID)["enabled"] is True


def test_kill_switch_stops_external_skills_from_the_next_run(tmp_path, installed, monkeypatch):
    assert len(delivery.resolve("opencode")) == 1
    _external(monkeypatch)
    assert len(delivery.resolve("opencode")) == 1
    registry.set_kill_switch(True, "admin")
    assert delivery.resolve("opencode") == [] and delivery.resolve("cli_box") == []
    assert watch.summary()["kill_switch"]["on"] is True
    registry.set_kill_switch(False, "admin")
    assert len(delivery.resolve("opencode")) == 1


def test_kill_switch_keeps_bundled_skills(installed):
    registry.set_kill_switch(True, "admin")
    assert len(delivery.resolve("opencode")) == 1


def test_api_kill_switch_needs_confirmation_and_is_audited(installed, admin_client):
    client = admin_client
    from app.database import SessionLocal
    from app.models import AuditLog
    from tests.test_skill_scan import CSRF_HEADERS

    headers = CSRF_HEADERS
    assert client.post("/api/v1/skills/kill-switch", json={"on": True}, headers=headers).status_code == 400
    assert client.post("/api/v1/skills/kill-switch", json={"on": True, "confirm": True}, headers=headers).json()["on"] is True
    client.post("/api/v1/skills/kill-switch", json={"on": False}, headers=headers)
    watch.record_signal("egress_denied", SKILL_ID, "x.example")
    assert client.get("/api/v1/diagnostics/skills", headers=headers).json()["open"][0]["skill_id"] == SKILL_ID
    with SessionLocal() as db:
        actions = [r.action for r in db.query(AuditLog).all()]
    assert actions.count("skill.kill_switch") == 2 and "skill.block" in actions
