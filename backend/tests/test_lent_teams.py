"""ほかの機械から任された Nexarch のチーム（貸す側）の試験。

目的: 許可した相手の頼みだけを、この機械の決めた場所で・1 度だけ・手元のチームと同じ守りで動かし、変更と成果物を欠けずに渡すこと。
評価: 偽の CLI のチームリーダーを本物の橋渡しで動かし、始める → 質問 → 答える → 束 → 閉じる → 片付くまでを HTTP の口で通す。同じ key の二重の頼み・
許可なし・別の借り手・取り消し・足りない束・リーダーの CLI が無い時の理由・守りを弱める設定・道とアカウントの名前が出ない事・14 日の片付け。
対象: file:backend/app/commander/lent_teams.py, file:backend/app/commander/lent_teams_router.py, file:backend/app/commander/team_copy.py
根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」と docs/remote-teams.md。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from pathlib import Path

import pytest

from app.commander import accounts, lent_teams, team_bundle, team_copy, team_leader, teams
from app.platforms import host
from tests.conftest import CSRF_HEADERS
from tests.test_addon_lending import ADMIN, Borrower, audits, lent_rows, refused
from tests.test_commander_team_t3a import _clean_store, env, get_team  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401 - fixture
from tests.test_commander_team_t3c import _default_fake, install_fake, real_threads, server, wait_until  # noqa: F401 - fixture
from tests.test_team_bundle import git, work  # noqa: F401 - fixture

KEY = "t0a1b2c3d"
# チームリーダー: 質問して待ち、答えを書いた仕事を担い手に頼み、統合して終える
ASKS = '''
q = call('ask_user', question='色は？', options=['青', '赤'], required=True)
a = {}
while not a.get('answered'):
    a = call('wait_answer', question_id=q['question_id'], timeout_s=5)
    if a.get('_error'): break
run = call('delegate', tier='implement', title='作る', instructions='作る ' + a.get('answer', ''), files=[], checks=[])
call('wait', run_ids=[run['run_id']], timeout_s=60)
call('integrate', run_ids=[run['run_id']])
call('finish', summary='できました ' + __import__('os').getcwd(), outcome='done')
claude_result('ok')
'''


class TeamBorrower(Borrower):
    def call(self, method: str, path: str, **kw):
        kw["headers"] = {"X-Control-Deck-Confidential": "1", **(kw.get("headers") or {})}      # 本物の代理は、中継する依頼の全部に付ける
        return super().call(method, path, **kw)

    def begin(self, work: Path, *, key: str = KEY, have: str = "", **more):
        snap = team_bundle.snapshot(work, key)
        self.snap = snap
        bundle = ""
        if snap.commit != have:
            out = work.parent / "send.bundle"
            team_bundle.pack(work, team_bundle.base_ref(key), out, have=have)
            bundle = self.send("work.bundle", out.read_bytes())
        body = {
            "key": key, "name": "色を付ける", "text": "## 目的\n色を付ける", "project": {"id": "ab" * 16, "name": "ひみつの企画"},
            "bundle": bundle, "base": snap.commit, "branch": snap.branch, "local_only": False, **more}
        return self.call("POST", "/teams", json={k: v for k, v in body.items() if v is not None})

    def tool(self, team: str, name: str, key: str = "", **arguments):
        return self.call("POST", f"/teams/{team}/tool", json={"name": f"control_deck.nexarch_team_{name}", "arguments": arguments, "key": key or str(time.time_ns())})

    def until(self, team: str, check) -> dict:  # type: ignore[override]
        now = self.call("GET", f"/teams/{team}").json()
        end = time.monotonic() + 25                            # 回数で数えない（混んでいると、途中の変化が細かく届く）
        while time.monotonic() < end:
            if check(now):
                return now
            now = self.call("GET", f"/teams/{team}?after={now['revision']}&wait=3").json()
        raise AssertionError(json.dumps(now, ensure_ascii=False)[-6000:])


@pytest.fixture()
def boxes(monkeypatch):
    """箱の道具がある事にする（箱そのものは conftest の身代わり。Mac では、隔離の中の試験から本物の道具が見えない）。"""
    real = host.tool
    monkeypatch.setattr(host, "tool", lambda name: "/usr/bin/podman" if name == "podman" else real(name), raising=False)


@pytest.fixture()
def lender(admin_client, monkeypatch, env, boxes, tmp_path):  # noqa: F811
    from app.addons import lending
    from app.alerts import events

    lending.reset_for_tests()
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: None)
    monkeypatch.setattr(accounts, "_default_logged_in", lambda cli: True)
    monkeypatch.setattr(lent_teams, "codedev_dir", lambda: env.tmp / "root")
    monkeypatch.setattr(lent_teams, "LOOK_SECONDS", 0.1)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]

    def borrower(teams_allowed: bool = True, name: str = "司令塔") -> TeamBorrower:
        mac = TeamBorrower(admin_client, key, name).approved((), teams=True)
        if not teams_allowed:                                  # Add-on だけを貸した相手
            lending._save_borrowers([{**row, "teams": False, "addons": ["fake-addon"]} if row["id"] == mac.id else row for row in lending._borrowers()])  # noqa: SLF001
        return mac

    yield borrower
    for row in admin_client.get(ADMIN).json()["borrowers"]:
        admin_client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    lending.reset_for_tests()


def test_whole_life_of_a_lent_team(lender, env, server, real_threads, work, tmp_path):  # noqa: F811
    install_fake(env, {"claude": ASKS})
    mac = lender()
    offered = mac.call("GET", "/teams/choices").json()
    assert offered["ready"] is True and offered["reason"] == "" and offered["closed_reason"] and offered["choices"]
    (work / "a.txt").write_text("not committed\n")
    chosen = next(c["endpoint"] for c in offered["choices"] if c["group"] == "claude")          # 担い手は、貸す側の選択肢から選ぶ
    asked = {"settings": {"autonomy": "ask"}, "roles": [{"name": tier, "count": 1, "primary": chosen} for tier in ("explore", "implement", "review", "hard")]}
    first = mac.begin(work, **asked)
    assert first.status_code == 201, first.text
    team = first.json()["team"]
    again = mac.begin(work, **asked)                 # 同じ key: 同じチーム。もう 1 度は走らない
    assert again.status_code == 200 and again.json()["team"] == team
    assert len([t for t in teams.load_all() if t.get("lent_to")]) == 1

    now = mac.until(team, lambda s: s["state"].get("questions"))
    assert now["state"]["leader_run"]["status"] == "running" and now["state"]["questions"][0]["question"] == "色は？"
    assert any(row.startswith("待っている質問") for row in lent_teams.in_use())
    assert lent_teams.in_use(time.time() + 3600) == []                      # 30 分過ぎたら、眠ってよい
    said = mac.tool(team, "message", key="k1", kind="answer", question_id="q1", text="青")
    assert said.status_code == 200, said.text
    assert mac.tool(team, "message", key="k1", kind="answer", question_id="q1", text="青").json() == said.json()       # 二重送信
    refused(mac.tool(team, "message", kind="answer", question_id="q1", text="赤"), 409, "team_refused")

    done = mac.until(team, lambda s: s["state"].get("result"))
    assert done["state"]["result"]["can_land"], json.dumps(done["state"], ensure_ascii=False)
    assert done["state"]["result"]["changes"]["count"] == 1, done["state"]["result"]
    assert done["state"]["tasks"][0]["status"] == "done" and len(env.calls("claude")) >= 2
    # 道・箱・アカウントの名前は出ない
    raw = json.dumps(done, ensure_ascii=False)
    assert str(env.tmp) not in raw and str(Path.home()) not in raw and "workdir" not in done["state"] and "outputs_dir" not in raw
    assert done["state"]["result"]["summary"].startswith("できました （作業場所）")
    # 成果物は、大きさと SHA-256 つきで一覧に出て、そのまま取れる
    (teams.outputs_dir(team) / "見本.svg").write_text("<svg/>")
    [row] = [r for r in mac.call("GET", f"/teams/{team}").json()["outputs"] if r["path"] == "見本.svg"]
    file = mac.call("GET", f"/teams/{team}/files/{row['file']}")
    assert file.text == "<svg/>" and row["size"] == 6 and row["sha256"] == file.headers["X-Content-SHA256"] == hashlib.sha256(b"<svg/>").hexdigest()
    # 束を受け取り、手元のブランチへ入れる
    made = mac.call("POST", f"/teams/{team}/bundle", json={"have": mac.snap.commit}).json()
    assert made["head"] == done["head"]
    got = mac.call("GET", f"/teams/{team}/files/{made['file']}", headers={"Range": "bytes=10-"})
    assert got.status_code == 206 and got.headers["X-Content-SHA256"] == made["sha256"] and len(got.content) == made["size"] - 10
    (tmp_path / "back").write_bytes(mac.call("GET", f"/teams/{team}/files/{made['file']}").content)
    team_bundle.receive(work, KEY, tmp_path / "back", ref=made["ref"], head=made["head"], base=mac.snap.commit, known="")
    files = git(work, "diff", "--name-only", f"{mac.snap.commit}...nexarch/{KEY}").split()
    assert files and (work / "a.txt").read_text() == "not committed\n" and git(work, "branch", "--show-current") == "main\n"
    refused(mac.call("POST", f"/teams/{team}/bundle", json={"have": made["head"]}), 409, "no_changes")

    # 閉じて片付く
    refused(mac.tool(team, "finish", action="land"), 422, "tool_not_allowed")
    assert mac.tool(team, "finish", action="close").json()["needs_confirmation"]
    assert mac.tool(team, "finish", action="close", summary="受け取りました", confirmed_by_user=True).json()["ok"]
    place = Path(get_team(team)["workdir"])
    assert place.is_dir() and ".lent" in place.parts
    assert mac.call("POST", f"/teams/{team}/received").json() == {"ok": True}
    assert mac.call("POST", f"/teams/{team}/received").json() == {"ok": True}
    assert not place.exists() and not teams.load_all()
    refused(mac.call("GET", f"/teams/{team}"), 404, "team_not_found")
    # 監査に、頼みの文も企画の名前も残らない
    rows = audits("team.lend.start") + audits("team.lend.close") + audits("team.lend.received")
    assert len(rows) == 3 and "色" not in json.dumps(rows, ensure_ascii=False) and "ひみつ" not in json.dumps(rows, ensure_ascii=False)


def test_next_team_of_the_same_project_needs_only_the_difference(lender, env, server, work):  # noqa: F811
    install_fake(env, {"claude": "call('finish', summary='ok', outcome='done')\nclaude_result('ok')\n"})
    mac = lender()
    assert mac.begin(work).status_code == 201
    before = mac.snap.commit
    assert mac.begin(work, key="t00000002", have=before).status_code == 201             # 同じ姿なら、束は要らない
    (work / "b.txt").write_text("later\n")
    third = mac.begin(work, key="t00000003", have=before)
    assert third.status_code == 201, third.text
    places = {t["lent"]["key"]: Path(t["workdir"]) for t in teams.load_all()}
    assert len(set(places.values())) == 3 and (places["t00000003"] / "b.txt").read_text() == "later\n" and (places[KEY] / "b.txt").read_text() == "b\n"
    # 控えが消えていたら、足りないと答える（借りる側が初めから送り直す）
    shutil.rmtree(next(lent_teams._root(mac.id).glob("*.git")))  # noqa: SLF001
    (work / "b.txt").write_text("even later\n")
    refused(mac.begin(work, key="t00000004", have=mac.snap.commit), 409, "bundle_incomplete")
    assert not (places[KEY].parent / "t00000004").exists() and len(teams.load_all()) == 3
    assert mac.begin(work, key="t00000004").status_code == 201


def test_only_allowed_borrowers_and_only_their_own_teams(lender, env, server, work):  # noqa: F811
    addons_only = lender(False)
    for response in (addons_only.call("GET", "/teams/choices"), addons_only.begin(work), addons_only.call("GET", "/teams/t00000001"),
                     addons_only.call("POST", "/teams/t00000001/received")):
        refused(response, 403, "lend_not_allowed")
    mac, other = lender(), lender(name="別の機械")
    team = mac.begin(work).json()["team"]
    for response in (other.call("GET", f"/teams/{team}"), other.tool(team, "control", action="stop"), other.call("POST", f"/teams/{team}/bundle", json={}),
                     other.call("GET", f"/teams/{team}/files/x")):
        refused(response, 404, "team_not_found")
    assert other.call("POST", f"/teams/{team}/received").status_code == 200 and teams.load_all()          # 何も消えない
    mine = teams.create_team("手元のチーム")["id"]
    refused(mac.call("GET", f"/teams/{mine}"), 404, "team_not_found")


def test_revoking_stops_the_teams_but_keeps_the_work(lender, env, server, real_threads, work, admin_client):  # noqa: F811
    install_fake(env, {"claude": "time.sleep(60)"})
    mac = lender()
    team = mac.begin(work).json()["team"]
    wait_until(lambda: env.calls("claude"))
    assert admin_client.get(ADMIN).json()["borrowers"][0]["active_runs"] == 1 and lent_rows(admin_client) == [(get_team(team)["name"], f"{mac.name} から · チーム")]
    assert admin_client.delete(f"{ADMIN}/{mac.id}", headers=CSRF_HEADERS).status_code == 200
    wait_until(lambda: get_team(team)["leader_run"]["status"] == "stopped")
    assert mac.call("GET", f"/teams/{team}").status_code in (401, 403)
    assert Path(get_team(team)["workdir"]).is_dir() and lent_teams.in_use() == []
    assert audits("team.lend.stop")[-1][2]["reason"] == "revoked"
    lent_teams.sweep()
    assert get_team(team)
    lent_teams.sweep(time.time() + 15 * 86400)                                       # 14 日過ぎたら片付く
    assert not teams.load_all() and not list(lent_teams._root().glob("*/*.git"))  # noqa: SLF001


def test_reasons_when_the_leader_cannot_run(lender, env, monkeypatch, work):  # noqa: F811
    mac = lender()
    closed = mac.begin(work, local_only=True)
    assert "ローカル LLM" in refused(closed, 409, "team_not_ready")["message"]
    monkeypatch.setattr(accounts, "_default_logged_in", lambda cli: False)
    monkeypatch.setattr(accounts.host, "keychain_logins", False, raising=False)
    said = mac.call("GET", "/teams/choices").json()
    assert not said["ready"] and "ログイン" in said["reason"]
    refused(mac.begin(work), 409, "team_not_ready")
    assert not teams.load_all() and not [p for p in (env.tmp / "root").rglob(KEY)]


def test_the_mark_of_the_relay_does_not_decide_protection(lender, env, server, work):  # noqa: F811
    """目的: 代理を通しても、守らないチームは Claude・Codex で動き、守るかどうかを言わない頼みは断ること。
    評価: 代理の機密の印つきで、local_only が偽なら始まって偽のまま・真なら真（ここではローカルのリーダーが無いので断る）・省くと 422。
    対象: backend/app/commander/lent_teams_router.py
    根拠: 2026-12-28 実機。代理は全部の依頼に印を付けるので、印で守ると 1 つも始まらなかった。"""
    mac = lender()
    refused(mac.begin(work, local_only=None), 422, "invalid_request")
    refused(mac.begin(work, local_only=True), 409, "team_not_ready")
    team = mac.begin(work).json()["team"]
    assert get_team(team).get("local_only") is not True


def test_protection_cannot_be_loosened_from_outside(lender, env, server, work):  # noqa: F811
    mac = lender()
    for more in ({"settings": {"opencode_egress": "off"}}, {"settings": {"local_only": False}}, {"leader": {"kind": "console", "cli": "claude"}},
                 {"roles": [{"name": "implement", "primary": {"session_id": "aa000001"}}]}, {"workdir": "/etc"}, {"project": {"id": "../../../x", "name": "x"}}):
        refused(mac.begin(work, **more), 422, "invalid_request")
    team = mac.begin(work).json()["team"]
    refused(mac.tool(team, "settings", settings={"local_only": False}, confirmed_by_user=True), 422, "tool_not_allowed")
    refused(mac.tool(team, "settings", members=[{"session_id": "aa000001", "role": "developer"}], confirmed_by_user=True), 422, "tool_not_allowed")
    refused(mac.tool(team, "request", goal="x"), 422, "tool_not_allowed")
    assert mac.tool(team, "settings", settings={"max_parallel": 2}, confirmed_by_user=True).json()["ok"] and get_team(team)["max_parallel"] == 2


def test_inputs_travel_and_restart_resumes(lender, env, server, work, monkeypatch):  # noqa: F811
    install_fake(env, {"claude": "call('finish', summary='ok', outcome='done')\nclaude_result('ok')\n"})
    mac = lender()
    upload = mac.send("x", b"note")
    refused(mac.begin(work, inputs=[{"upload_id": upload, "name": "../x"}]), 422, "invalid_request")
    team = mac.begin(work, inputs=[{"upload_id": upload, "name": "メモ.txt"}]).json()["team"]
    row = get_team(team)["attachments"][0]
    assert row["label"] == row["source"] == "メモ.txt" and "メモ.txt" in get_team(team)["leader_run"]["goal"]
    # 貸す側の再起動: 今の仕組みがそのまま続きから動かす
    from app.commander import leader_mcp

    leader_mcp._mutate(team, lambda t: t["leader_run"].update(status="running"))  # noqa: SLF001
    assert team_leader.recover_interrupted()["resumed"] == 1
    assert mac.call("GET", f"/teams/{team}").json()["state"]["leader_run"]["status"] == "done"


def test_account_names_are_hidden_and_come_back(env, monkeypatch):  # noqa: F811
    root = env.tmp / "accounts"
    (root / "codex" / "work-second").mkdir(parents=True)
    monkeypatch.setattr(accounts, "accounts_root", lambda: root)
    team = {"id": KEY, "name": "班", "workdir": str(env.tmp / "root"), "tasks": [], "roles": [{"name": "implement", "primary": {
        "kind": "headless", "cli": "codex", "account": "work-second", "model": "", "effort": ""}}], "limits": {"headless:codex:work-second::": {"until": 1}},
        "leader_run": {"status": "running", "endpoint": "Codex（work-second）・gpt", "pid": 3}, "secret": "x"}
    shown = team_copy.view(team)
    raw = json.dumps(shown, ensure_ascii=False)
    assert "work-second" not in raw and "pid" not in raw and "secret" not in shown
    assert team_copy.reveal(shown["roles"][0]["primary"])["account"] == "work-second"
    # 借りる側へ重ねる: 相手の番号は自分の番号へ、手元の通知・守りは変えない
    mine = {"id": "t11111111", "name": "前", "notify": True, "local_only": True, "git": {"origin_was_git": True, "team_branch": "nexarch/t11111111", "base_branch": "main"}}
    team_copy.adopt(mine, {**shown, "local_only": False, "notify": False, "timeline": [{"at": 1, "kind": "git", "text": f"nexarch/{KEY} を作った"}],
                           "tasks": "壊れた形", "result": {"summary": "ok", "outcome": "done", "finished_at": 5, "can_land": True}}, theirs=KEY)
    assert mine["timeline"][0]["text"] == "nexarch/t11111111 を作った" and mine["notify"] is True and mine["local_only"] is True and "tasks" not in mine
    assert mine["result"]["landable"] and not mine["result"]["can_land"] and mine["result"]["team_branch"] == "nexarch/t11111111"


def test_no_place_of_the_lender_is_named(env, monkeypatch):  # noqa: F811
    """目的: 担い手の出力に混ざった、貸す側のほかの場所の名前（隣のプロジェクト・導入先・データのディスク）が、借りる側へ出ないこと。
    評価: 設定にある場所の道は丸ごと伏せ、作業場所の中の道・どの機械にもある道・名前の似た別の場所は残す。
    対象: team_copy.hide。根拠: 2026-12-28 の独立した評価で、home と data の外の道が素通りしていた。"""
    from app import config

    work = env.tmp / "root"
    monkeypatch.setattr(config.get_config().files, "mount_roots", ["/data1tb", "/"])
    monkeypatch.setattr(config.get_config().files, "allowed_roots", [str(env.tmp)])
    shown = team_copy.hide([f"{work}/src/a.py:3", f"{env.tmp}/ひみつの隣/x", "/data1tb/other/.venv/bin/python -m x", f"{config.REPO_ROOT}/backend", "/usr/bin/git", "/data1tbx"],
                           {"id": KEY, "workdir": str(work)})
    assert shown == ["（作業場所）/src/a.py:3", "（貸す側の場所）", "（貸す側の場所） -m x", "（貸す側の場所）", "/usr/bin/git", "/data1tbx"]


def test_simultaneous_requests_make_one_team(lender, env, server, real_threads, work):  # noqa: F811
    install_fake(env, {"claude": "call('finish', summary='ok', outcome='done')\nclaude_result('ok')\n"})
    mac = lender()
    snap = team_bundle.snapshot(work, KEY)
    out = work.parent / "one.bundle"
    team_bundle.pack(work, team_bundle.base_ref(KEY), out)
    upload = mac.send("b", out.read_bytes())
    body = {"key": KEY, "name": "班", "text": "頼む", "project": {"id": "cd" * 16, "name": "p"}, "bundle": upload, "base": snap.commit, "branch": "main", "local_only": False}
    codes: list[int] = []
    threads = [threading.Thread(target=lambda: codes.append(mac.call("POST", "/teams", json=body).status_code)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(codes) == [200, 200, 200, 201] and len(teams.load_all()) == 1
