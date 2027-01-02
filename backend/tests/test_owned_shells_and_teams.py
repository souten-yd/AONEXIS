"""端末・コンソール・自動実行・AI チームは、作った本人と管理者だけのもの。

目的: 端末を使える利用者が 2 人以上いるとき、ほかの人の端末とチームを見たり、つないだり、消したりできない。管理者は今までどおり全部を扱える。
評価: operator には、管理者の物と持ち主の記録が無い物が「無い」と見える（一覧に無い・404・WebSocket は 4404）。自分の物は作って・つないで・消せる。
      管理者は、自分の物・operator の物・記録の無い物を全部扱える。道に {team_id} のある口は、全部が同じ守りを通る。
対象: file:backend/app/security/deps.py, file:backend/app/terminals/router.py, file:backend/app/commander/router.py, file:backend/app/terminals/automation_router.py, feature:terminal
根拠: 2027-01-02 の守りの見直し
"""
from __future__ import annotations

import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.commander import teams
from app.database import SessionLocal
from app.models import Role, TerminalAutomationSchedule, TerminalCommandRun, User, utcnow
from app.security.deps import sight
from app.security.passwords import hash_password
from app.terminals.manager import manager
from tests.conftest import CSRF_HEADERS
from tests.routes_of import routes_of

API = "/api/v1"
PASSWORD = "second-pass-12345"


def _person(role: str) -> TestClient:
    """role の利用者を 1 人作り、ログインした client を返す（lifespan は起こさない）。"""
    from app.main import app

    name = f"u-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        found = db.execute(select(Role).where(Role.name == role)).scalar_one()
        db.add(User(username=name, password_hash=hash_password(PASSWORD), role_id=found.id, is_active=True))
        db.commit()
    person = TestClient(app, headers=CSRF_HEADERS)
    assert person.post(f"{API}/auth/login", json={"username": name, "password": PASSWORD}).status_code == 200
    person.user_id = person.get(f"{API}/auth/me").json()["id"]
    return person


@pytest.fixture()
def people(client, tmp_path, monkeypatch):
    """(管理者, operator, 別の operator)。チームの置き場はこの試験だけの物。作った端末は片づける。"""
    monkeypatch.setattr(teams, "data_dir", lambda: tmp_path / "data")
    before = {row["id"] for row in manager.list_sessions()}
    found = _person("administrator"), _person("operator"), _person("operator")
    yield found
    with SessionLocal() as db:                                   # 後の試験から見て、いない人にする
        db.query(User).filter(User.id.in_([person.user_id for person in found])).update({"is_active": False})
        db.commit()
    for row in manager.list_sessions():
        if row["id"] not in before:
            manager.kill_session(row["id"])


def _ids(person, path: str = "terminals", key: str = "sessions") -> set[str]:
    return {row["id"] for row in person.get(f"{API}/{path}").json()[key]}


def _connect(person, sid: str) -> str | int:
    """つながれば "open"、断られたら閉じた番号。"""
    try:
        with person.websocket_connect(f"{API}/terminals/{sid}/connect?clientInstanceId={uuid.uuid4()}", headers={"origin": "http://testserver"}):
            return "open"
    except WebSocketDisconnect as exc:
        return exc.code


def test_terminals_belong_to_the_one_who_opened_them(people):
    boss, one, two = people
    of_boss, of_one = (person.post(f"{API}/terminals").json()["id"] for person in (boss, one))
    unowned = manager.create_session()["id"]                     # 前の版で作った端末には、持ち主の記録が無い
    assert {of_boss, of_one, unowned} <= _ids(boss)
    assert _ids(one) & {of_boss, of_one, unowned} == {of_one} and not _ids(two) & {of_boss, of_one, unowned}

    assert _connect(one, of_one) == "open" and _connect(boss, of_one) == "open" and _connect(boss, unowned) == "open"
    for sid in (of_boss, unowned, "00000000"):
        assert _connect(one, sid) == 4404
        answer = one.delete(f"{API}/terminals/{sid}")
        assert (answer.status_code, answer.json()["detail"]) == (404, "セッションが見つかりません")
    assert _connect(two, of_one) == 4404
    assert {of_boss, unowned} <= _ids(boss)                      # 断った物は残っている

    assert one.delete(f"{API}/terminals/{of_one}").status_code == 200
    assert boss.delete(f"{API}/terminals/{unowned}").status_code == 200 and boss.delete(f"{API}/terminals/{of_boss}").status_code == 200


def test_the_owner_is_written_on_the_session_itself(people):
    """本体を起動し直しても分かるように、tmux の側に残る（別の TerminalManager が読む）。"""
    from app.terminals.manager import TerminalManager, tmux_available

    _, one, _ = people
    sid = one.post(f"{API}/terminals").json()["id"]
    if tmux_available():
        assert TerminalManager().session_owner(sid) == one.user_id
    assert manager.session_owner(sid) == one.user_id


def test_consoles_belong_to_the_one_who_opened_them(people):
    boss, one, two = people
    made = {}
    for name, owner in (("boss", boss.user_id), ("one", one.user_id), ("old", 0)):
        made[name] = manager.create_session(owner=owner)["id"]
        manager.tag_session(made[name], {"cli": "claude", "account": "default", "created_by": "x"})
    seen = lambda person: _ids(person, "commander/consoles", "consoles") & set(made.values())      # noqa: E731
    assert seen(boss) == set(made.values()) and seen(one) == {made["one"]} and seen(two) == set()

    for sid in (made["boss"], made["old"]):
        path = f"{API}/commander/consoles/{sid}"
        assert one.put(f"{path}/autoresume", json={"enabled": False}).status_code == 404
        assert one.put(f"{path}/resume-message", json={"message": "x"}).status_code == 404
        assert one.put(f"{path}/lock", json={"locked": True}).status_code == 404
        assert one.put(f"{path}/lock", json={"locked": False}).status_code == 404
        assert one.delete(path).status_code == 404
    team = one.post(f"{API}/commander/teams", json={"name": "自分の"}).json()["id"]
    members = lambda sid: one.put(f"{API}/commander/teams/{team}/members", json={"members": [{"session_id": sid, "role": "developer"}]}).status_code      # noqa: E731
    assert members(made["boss"]) == 404 and members(made["one"]) == 200
    assert [members(sid) for sid in (["a"], {"a": 1}, 7)] == [400, 400, 400]        # 形の違う番号は、持ち主の確かめで落ちずに断る
    assert two.delete(f"{API}/commander/consoles").json()["closed"] == 0
    assert one.delete(f"{API}/commander/consoles").json()["closed"] == 1         # 一括で閉じるのも、自分の物だけ
    assert seen(boss) == {made["boss"], made["old"]}
    assert boss.delete(f"{API}/commander/consoles/{made['old']}").status_code == 200


def test_teams_belong_to_the_one_who_made_them(people):
    boss, one, two = people
    of_boss, of_one = (person.post(f"{API}/commander/teams", json={"name": name}).json()["id"] for person, name in ((boss, "管理者の"), (one, "自分の")))
    unowned = teams.create_team("前の版の")["id"]
    listed = lambda person, query="": {row["id"] for row in person.get(f"{API}/commander/teams{query}").json()["teams"]}      # noqa: E731
    for query in ("", "?summary=true"):
        assert listed(boss, query) == {of_boss, of_one, unowned} and listed(one, query) == {of_one} and listed(two, query) == set()
    assert one.put(f"{API}/commander/teams/{of_one}", json={"name": "直した"}).json()["name"] == "直した"
    assert boss.put(f"{API}/commander/teams/{of_one}", json={"name": "管理者が直した"}).status_code == 200
    assert one.delete(f"{API}/commander/teams/{of_boss}").status_code == 404 and one.delete(f"{API}/commander/teams/{unowned}").status_code == 404
    assert listed(boss) == {of_boss, of_one, unowned}
    assert boss.delete(f"{API}/commander/teams/{unowned}").status_code == 200 and one.delete(f"{API}/commander/teams/{of_one}").status_code == 200


def test_every_entry_with_a_team_in_its_path_is_guarded(people):
    """口を足した人が守りを忘れない: 道に {team_id} のある /commander の口を本体から数え、全部へ operator で当てる。"""
    from app.main import app

    boss, one, _ = people
    team, tried = boss.post(f"{API}/commander/teams", json={"name": "管理者の"}).json()["id"], 0
    for route in routes_of(app.routes):
        if not route.path.startswith(f"{API}/commander/") or "{team_id}" not in route.path:
            continue
        path = re.sub(r"\{[^}]*\}", "1", route.path.replace("{team_id}", team))
        for method in route.methods - {"HEAD", "OPTIONS"}:
            answer = one.request(method, path, json={})
            assert (answer.status_code, answer.json()["detail"]) == (404, "チームが見つかりません"), f"{method} {route.path}"
            tried += 1
    assert tried >= 25


def test_waiting_teams_are_told_only_to_their_people(people, monkeypatch):
    """ナビの印・ホームの要対応・Project Lab も、同じ決まり。"""
    from app.home import summary
    from app.project_lab import team_view

    boss, one, two = people
    place = teams.data_dir() / "place"
    rows = [{"id": "t00000001", "name": "管理者の", "owner_user_id": boss.user_id, "workdir": str(place), "tasks": [], "created_at": 1,
             "questions": [{"id": "q1", "question": "どちら", "status": "pending", "asked_at": 1}]}]
    monkeypatch.setattr(teams, "load_all", lambda: rows)
    monkeypatch.setattr(teams, "list_teams", lambda: rows)
    waiting = boss.get(f"{API}/commander/teams/attention").json()
    assert sum(value for value in waiting.values() if isinstance(value, int)) > 0
    assert sum(value for value in one.get(f"{API}/commander/teams/attention").json().values() if isinstance(value, int)) == 0
    for path, rows_of in (("home-notices", lambda body: body["items"]), ("home/summary", lambda body: body["sections"]["attention"]["items"])):
        for person, told in ((boss, True), (one, False), (two, False)):
            summary.reset()
            answer = person.get(f"{API}/{path}")
            assert answer.status_code == 200, answer.text
            found = [row for row in rows_of(answer.json()) if row["key"].startswith("nexarch:t00000001")]
            assert bool(found) is told and all("owner" not in row for row in found), path
    summary.reset()
    assert team_view._team_of(place, lambda owner: owner == one.user_id) is None
    assert team_view._team_of(place, lambda owner: owner == boss.user_id)["id"] == "t00000001"


def test_automation_runs_and_schedules_belong_to_their_people(people):
    boss, one, _ = people
    with SessionLocal() as db:
        runs = [TerminalCommandRun(snippet_ids_json="[]", command_snapshot_encrypted="x", command_checksum="0" * 64, mode="detached", working_directory="/", status="SUCCEEDED",
                                   timeout_seconds=60, created_by=owner) for owner in (boss.user_id, one.user_id, None)]
        plan = TerminalAutomationSchedule(name=f"s-{uuid.uuid4().hex[:6]}", snippet_ids_json="[]", mode="detached", working_directory="/", timeout_seconds=60, recurrence="once",
                                          next_run_at=utcnow(), timezone="Asia/Tokyo", enabled=False, status="PAUSED", created_by=boss.user_id)
        db.add_all([*runs, plan])
        db.commit()
        of_boss, of_one, unowned, plan_id = *(row.id for row in runs), plan.id
    try:
        seen = lambda person: _ids(person, "terminal-automation/runs?limit=100", "runs") & {of_boss, of_one, unowned}      # noqa: E731
        assert seen(boss) == {of_boss, of_one, unowned} and seen(one) == {of_one}
        assert [one.get(f"{API}/terminal-automation/runs/{run}/output").status_code for run in (of_boss, unowned, of_one)] == [404, 404, 200]
        assert plan_id in _ids(boss, "terminal-automation/schedules", "schedules") and plan_id not in _ids(one, "terminal-automation/schedules", "schedules")
        assert one.post(f"{API}/terminal-automation/schedules/{plan_id}/run-now").status_code == 404
        sid = boss.post(f"{API}/terminals").json()["id"]
        aimed = {"snippet_ids": [1], "mode": "terminal", "target_session_id": sid, "condition_type": "shell_ready"}
        for path in ("preview", "runs"):
            answer = one.post(f"{API}/terminal-automation/{path}", json=aimed)
            assert (answer.status_code, answer.json()["detail"]) == (404, "対象のTerminalが見つかりません")
    finally:
        with SessionLocal() as db:
            for model, ids in ((TerminalCommandRun, (of_boss, of_one, unowned)), (TerminalAutomationSchedule, (plan_id,))):
                db.query(model).filter(model.id.in_(ids)).delete()
            db.commit()


def test_pasted_pictures_are_listed_only_to_the_one_who_sent_them(people):
    boss, one, two = people
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    sent = one.post(f"{API}/terminals/attachments", files={"file": ("a.png", png, "image/png")}).json()["id"]
    assert [sent in _ids(person, "terminals/attachments", "items") for person in (boss, one, two)] == [True, True, False]


def test_the_rule_itself():
    person = lambda ident, *names: SimpleNamespace(id=ident, role=SimpleNamespace(permissions_json=str(list(names)).replace("'", '"')))      # noqa: E731
    boss, one = sight(person(1, "settings.manage")), sight(person(2, "terminal.use"))
    assert all(boss(owner) for owner in (1, 2, 0, None, "")) and one(2) and one("2")
    assert not any(one(owner) for owner in (1, 0, None, "", "x"))
