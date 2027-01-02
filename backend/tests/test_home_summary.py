"""ホームの要約（GET /api/v1/home/summary・app/home/summary.py）の使い回し・権限・ETag・計数・診断。

目的:
- 区画のキャッシュ: 同時の要求で計算は 1 回（single-flight）・期限（待機 / 動いている時）・権限の無い区画は応答から外す・
  利用者ごとの区画（jobs・news）が混ざらない（共有の区画は端末・利用者の間で 1 回だけ計算する）。
- ETag: 同じ本文なら 304（本文なし）・変わると 200。`Cache-Control: private, no-cache`。
- 要対応（attention）は `apps` 区画の結果を使い（アプリの状態を 2 巡読まない）、並び・閉じた印は今の `/home-notices` と同じ。
- 計数（計算・使い回し・所要時間）が負荷の記録へ渡り、遅い・使い回しが効いていないを診断が出す。
根拠: 2026-12-01 ホームの作り直し（docs/design-home-redesign.md 5 章・#815）。ホームは数秒ごとに複数の API を叩き、
端末の数だけ `list_instances` の subprocess・アプリの状態の読み取りが増えていた。区画の使い回しが壊れても気づけないので、
壊れ方（計算が増える・権限が漏れる・利用者が混ざる）ごとに確かめる。
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.alerts import home_notice
from app.database import SessionLocal
from app.home import summary
from app.maintenance import approvals, self_update
from app.models import AlertEvent, AlertRule, ManagedApplication, utcnow
from tests.conftest import CSRF_HEADERS

URL = "/api/v1/home/summary"
ALL = ["workflows.run", "apps.view", "settings.manage", "system.view"]


def _user(uid: int, perms=ALL):
    import json

    return SimpleNamespace(id=uid, role=SimpleNamespace(permissions_json=json.dumps(perms)))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    summary.reset()
    monkeypatch.setattr(home_notice, "_path", lambda: tmp_path / "dismissed.json")
    monkeypatch.setattr(approvals, "list_all", lambda **kw: [])
    monkeypatch.setattr(self_update, "_saved_state", lambda: {})
    # session の `client`（lifespan）の常駐が、1 分ごとに要約の回数も抜き取る。試験の最中に走ると、数えた分が消えて揺れた
    # （2026-12-26 Mac の全試験で 1 回）。試験は自分で作った LoadRecorder で取り出すので、常駐の flush だけを空にする（test_llm_trace と同じ）。
    from app.diagnostics import load as load_history

    monkeypatch.setattr(load_history.recorder, "flush", lambda *args, **kwargs: 0)
    yield
    summary.reset()


@pytest.fixture()
def fake(monkeypatch):
    """全区画の計算を数えられる偽物に差し替える。戻り値は呼び出し回数の辞書と、区画ごとの値の辞書。"""
    calls: dict[str, int] = {}
    values: dict[str, object] = {
        "runtimes": {"endpoints": [], "failed": []}, "apps": {"total": 0, "running": 0, "failed": 0, "items": []},
        "attention": [], "jobs": {"items": [], "running": 0}, "cloud": {"running": []},
        "cloud_balance": None, "news": {"digests": {}, "items": []}, "addons": {"revision": 1, "items": []},
        "host": {"boot_time": 1}, "machines": {"items": [], "standby": None}, "work": {"items": [], "running": 0, "waiting": 0},
    }
    patched = {}
    for name in values:
        async def _fn(user, _n=name):
            calls[_n] = calls.get(_n, 0) + 1
            await asyncio.sleep(0.02)
            v = values[_n]
            return v(user) if callable(v) else v

        patched[name] = _fn
    monkeypatch.setattr(summary, "_COMPUTE", patched)
    return SimpleNamespace(calls=calls, values=values)


def test_concurrent_requests_compute_once(fake):
    """同時に何台で開いても、同じ区画の計算は 1 回（single-flight）。"""
    async def go():
        return await asyncio.gather(*(summary.build(_user(1)) for _ in range(6)))

    bodies = asyncio.run(go())
    assert all(b == bodies[0] for b in bodies)
    assert fake.calls["runtimes"] == 1 and fake.calls["apps"] == 1 and fake.calls["attention"] == 1
    assert summary.stats_snapshot()["runtimes"]["reused"] == 5


def test_machines_busy_only_for_our_own_work():
    """機械の区画が間隔を縮めるのは、AONEXIS の仕事（使用中の並列・借りている仕事）と起こしている間だけ。AONEXIS の外の仕事で「動いている」だけでは縮めない。"""
    from app.home import machines
    from app.models_mgmt import node_status

    outside = f"{node_status.OUTSIDE}CPUを使う仕事が動いている"
    row = lambda state, ours: {"state": state, "ours": ours}  # noqa: E731
    assert machines._works([outside]) is True and machines._ours([outside], 0) is False          # 表示は「動いている」のまま、間隔は縮めない
    assert machines._ours([outside], 2) is True and machines._ours([outside, "ほかの機械から任された仕事 1 件"], 0) is True
    assert machines._ours(["SSH で使っている人がいる"], 0) is False
    assert summary._is_busy("machines", {"items": [row("working", False), row("ready", False)]}) is False
    assert summary._is_busy("machines", {"items": [row("working", True)]}) is True
    assert summary._is_busy("machines", {"items": [row("ready", False), row("waking", False)]}) is True


def test_outside_cpu_work_shows_working_but_does_not_speed_up(admin_client, monkeypatch):
    """本物の道筋（node_status.in_use → 機械の区画 → 要約）: AONEXIS の外の CPU の仕事が基準に届くと、この機械は「動いている」と理由を出すが、要約の busy は偽のまま。
    全部の試験を 1 つのプロセスで流すと、前の試験の Job の記録や机の覚えが残っている（Linux の検査で落ちた。2027-01-02）。それは AONEXIS の仕事に数えるのが正しいので、ここでは空にしておく。"""
    import psutil

    from app.maintenance import auto_update
    from app.models_mgmt import node_status

    summary.reset()
    monkeypatch.setattr(auto_update, "job_reasons", lambda *, titles=True: [])
    for other in ("_terminal_work", "_project_runs", "_resident_addons", "_lent_results", "_lent_teams", "_lent_work", "_desk", "_standby"):
        monkeypatch.setattr(node_status, other, lambda: [])
    cores = psutil.cpu_count() or 1
    monkeypatch.setattr(psutil, "getloadavg", lambda: (cores, cores, cores))          # 5 分の負荷が基準（コア数の 3 割）を大きく超える
    reasons = node_status.in_use()
    assert any(node_status.is_outside(one) for one in reasons), reasons
    assert "使用中かを確かめられない物がある" not in reasons          # 見分けの関数が power/outside を上書きして、ここが必ず出ていた（2027-01-02）
    body = admin_client.get(URL).json()
    here = next(item for item in body["sections"]["machines"]["items"] if item["here"])
    assert here["state"] == "working" and any(node_status.is_outside(one) for one in here["uses"]), here
    busy = {k: summary._is_busy(k, v) for k, v in body["sections"].items()}
    assert here["ours"] is False and busy["machines"] is False, here
    assert body["busy"] is any(busy.values()), busy          # ほかの区画（実行中のジョブなど）が忙しければ、前の試験の残りでも真
    summary.reset()


def test_ttl_idle_and_busy(fake, monkeypatch):
    """待機は 10 秒・動いている時（busy の並列がある）は 5 秒で作り直す。期限の内は使い回す。"""
    clock = Clock()
    monkeypatch.setattr(summary, "_now", clock)

    async def build():
        return await summary.build(_user(1))

    asyncio.run(build())
    clock.t += 9
    asyncio.run(build())
    assert fake.calls["runtimes"] == 1            # 待機: 9 秒後は使い回し
    clock.t += 2
    asyncio.run(build())
    assert fake.calls["runtimes"] == 2            # 待機: 11 秒後は作り直し
    fake.values["runtimes"] = {"endpoints": [{"busy": 2}], "failed": []}
    clock.t += 11
    body = asyncio.run(build())
    assert body["busy"] is True and fake.calls["runtimes"] == 3
    clock.t += 4
    asyncio.run(build())
    assert fake.calls["runtimes"] == 3            # 動いている時: 4 秒後はまだ使い回し
    clock.t += 2
    asyncio.run(build())
    assert fake.calls["runtimes"] == 4            # 動いている時: 6 秒後は作り直し


def test_sections_are_filtered_by_permission_but_cache_is_shared(fake):
    """権限の無い区画は応答から外す。計算の結果は端末・利用者の間で共有する（権限が違っても 1 回）。"""
    async def go():
        return await summary.build(_user(1)), await summary.build(_user(2, ["apps.view"]))

    admin, limited = asyncio.run(go())
    assert {"runtimes", "apps", "attention", "jobs", "cloud", "news", "addons", "host"} <= set(admin["sections"])
    assert set(limited["sections"]) == {"apps", "attention", "news", "addons"}
    assert "cloud_balance" not in admin["sections"]
    assert fake.calls["apps"] == 1 and "runtimes" in fake.calls
    # 権限の無い区画は計算もしない（別の利用者が権限を持って初めて計算された）
    summary.reset()
    fake.calls.clear()
    asyncio.run(summary.build(_user(2, ["apps.view"])))
    assert "runtimes" not in fake.calls and "cloud" not in fake.calls and "jobs" not in fake.calls


def test_per_user_sections_are_not_mixed(fake):
    """jobs・news は利用者ごと。別の利用者の中身が混ざらず、共有の区画は 1 回だけ計算する。"""
    fake.values["jobs"] = lambda user: {"items": [{"id": f"job-of-{user.id}", "status": "done"}], "running": 0}
    fake.values["news"] = lambda user: {"digests": {}, "items": [{"title": f"news-of-{user.id}"}]}

    async def go():
        a = await summary.build(_user(1))
        b = await summary.build(_user(2))
        a2 = await summary.build(_user(1))
        return a, b, a2

    a, b, a2 = asyncio.run(go())
    assert a["sections"]["jobs"]["items"][0]["id"] == "job-of-1"
    assert b["sections"]["jobs"]["items"][0]["id"] == "job-of-2"
    assert b["sections"]["news"]["items"][0]["title"] == "news-of-2"
    assert a2 == a
    assert fake.calls["jobs"] == 2 and fake.calls["news"] == 2    # 利用者ごとに 1 回（3 回目は使い回し）
    assert fake.calls["runtimes"] == 1 and fake.calls["apps"] == 1  # 共有の区画は利用者が替わっても 1 回


def test_one_failing_section_does_not_fail_the_summary(fake):
    async def boom(user):
        raise RuntimeError("secret-detail")

    summary._COMPUTE["cloud"] = boom
    body = asyncio.run(summary.build(_user(1)))
    assert "cloud" not in body["sections"] and body["errors"] == ["cloud"]
    assert "secret-detail" not in str(body)


def test_etag_304_and_change(admin_client, fake):
    """同じ本文なら 304（本文なし）・変わると 200 と新しい ETag。キャッシュは private, no-cache。"""
    first = admin_client.get(URL)
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, no-cache"
    again = admin_client.get(URL, headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    assert again.headers["etag"] == etag and again.headers["cache-control"] == "private, no-cache"
    assert admin_client.get(URL, headers={"If-None-Match": f"W/{etag}"}).status_code == 304
    assert admin_client.get(URL, headers={"If-None-Match": '"other"'}).status_code == 200
    # 本文が変われば 200（使い回しの期限を過ぎさせる）
    fake.values["host"] = {"boot_time": 2}
    changed = admin_client.get(URL, headers={"If-None-Match": etag})
    assert changed.status_code == 200 and changed.headers["etag"] != etag


def test_requires_login(client):
    assert client.post("/api/v1/auth/logout", headers=CSRF_HEADERS).status_code in (200, 204)
    assert client.get(URL).status_code == 401


def test_host_has_boot_time_not_uptime(admin_client, monkeypatch):
    """毎回変わる値（稼働時間）は本文に入れない（ETag が毎回変わり 304 が効かなくなる）。"""
    summary.reset()
    body = admin_client.get(URL).json()
    host = body["sections"]["host"]
    assert set(host) == {"boot_time", "server_mode"}    # server_mode は保存した設定の真偽（毎回は変わらない）


# ---- attention は今の /home-notices と同じ（アプリの状態は 1 巡） ----


def _add_app(name, status_tag):
    with SessionLocal() as db:
        row = ManagedApplication(name=name, application_type="systemd_service", description=status_tag)
        db.add(row)
        db.commit()
        return row.id


def test_attention_matches_home_notices_and_reads_apps_once(admin_client, monkeypatch):
    from app.applications import service as apps_service
    from app.schemas.apps import AppRuntime

    with SessionLocal() as db:
        db.query(ManagedApplication).delete()
        db.query(AlertEvent).delete()
        db.query(AlertRule).delete()
        db.commit()
    bad = _add_app("壊れたアプリ", "bad")
    _add_app("元気なアプリ", "ok")
    with SessionLocal() as db:
        rule = AlertRule(name="停止", metric="app_down")
        db.add(rule)
        db.commit()
        db.add(AlertEvent(rule_id=rule.id, rule_name="停止", message="止まった", status="active", triggered_at=utcnow()))
        db.commit()
    created = time.time()
    monkeypatch.setattr(approvals, "list_all", lambda **kw: [
        {"id": "a1", "status": "pending", "title": "PR を承認", "created_at": created}])
    # 拡張機能・スキルの行も、ホームの画面が読む要約まで届く（2026-12-23、一覧の載せ忘れで消えていた）
    row = {"level": "warning", "title": "異常", "message": "", "to": "/", "at": 1.0}
    monkeypatch.setattr("app.addons.health.notices", lambda: [{**row, "key": "addon:x:health_check_failed"}])
    monkeypatch.setattr("app.skills.watch.notices", lambda: [{**row, "key": "skill:sk-1:1"}])
    runtime_calls = []

    def runtime_info(app, include_health=True):
        runtime_calls.append(app.id)
        return AppRuntime(status="FAILED" if app.id == bad else "RUNNING")

    monkeypatch.setattr(apps_service, "runtime_info", runtime_info)
    try:
        old = admin_client.get("/api/v1/home-notices").json()
        runtime_calls.clear()
        summary.reset()
        new = admin_client.get(URL).json()["sections"]
        assert new["attention"] == old
        assert [i["level"] for i in old["items"]] == ["error", "error", "warning", "warning", "attention"]
        assert len(runtime_calls) == 2, "アプリの状態は 1 巡だけ（apps 区画の結果を attention が使う）"
        assert new["apps"]["failed"] == 1 and new["apps"]["running"] == 1
        # 閉じた印は本人ごとに後から当たる（キャッシュの使い回しの中でも）
        key = old["items"][0]["key"]
        assert admin_client.post("/api/v1/home-notices/dismiss", json={"key": key}, headers=CSRF_HEADERS).status_code == 200
        after = admin_client.get(URL).json()["sections"]["attention"]
        assert key not in [i["key"] for i in after["items"]]
        assert after == admin_client.get("/api/v1/home-notices").json()
    finally:
        with SessionLocal() as db:
            db.query(ManagedApplication).delete()
            db.query(AlertEvent).delete()
            db.query(AlertRule).delete()
            db.commit()


def test_attention_rows_are_limited_by_source_permission(fake):
    fake.values["attention"] = [
        {"key": "alert:1", "level": "warning", "title": "a", "message": "", "to": "/", "at": 1},
        {"key": "app:2", "level": "error", "title": "b", "message": "", "to": "/", "at": 2},
        {"key": "approval:x", "level": "attention", "title": "c", "message": "", "to": "/", "at": 3},
        {"key": "まだ無い種類:1", "level": "info", "title": "d", "message": "", "to": "/", "at": 4},
    ]
    body = asyncio.run(summary.build(_user(7, ["apps.view"])))
    assert [i["key"] for i in body["sections"]["attention"]["items"]] == ["app:2"]
    summary.reset()
    admin = asyncio.run(summary.build(_user(8, ["settings.manage"])))
    assert [i["key"] for i in admin["sections"]["attention"]["items"]] == ["approval:x", "まだ無い種類:1"], "知らない種類は管理者にだけ見せる"


# ---- 計数・診断 ----


def test_stats_and_load_metrics_and_diagnose(fake):
    asyncio.run(summary.build(_user(1)))
    asyncio.run(summary.build(_user(1)))
    snap = summary.stats_snapshot()
    assert snap["runtimes"]["computes"] == 1 and snap["runtimes"]["reused"] == 1
    status, detail = summary.diagnose()
    assert status is True, detail
    counts, millis = summary.drain_load_metrics()
    assert counts["home.runtimes.computes"] == 1 and counts["home.runtimes.reused"] == 1
    assert any(name == "home.runtimes.compute_ms" for name, _ in millis)
    assert summary.drain_load_metrics() == ({}, [])      # 渡した分は 1 回だけ

    from app.diagnostics.load import LoadRecorder

    asyncio.run(summary.build(_user(1)))
    _, data, _ = LoadRecorder(mounts=[])._take(time.time())
    assert data["home.runtimes.reused"][0] >= 1


def test_diagnose_flags_slow_section_and_broken_reuse():
    summary.reset()
    summary._stats.computed("apps", "apps:None", 1.5)
    status, detail = summary.diagnose()
    assert status == "warn" and "apps" in detail and "遅い" in detail
    summary.reset()
    for _ in range(40):          # apps は 15 秒使い回す = 1 分に 5 回まで。40 回は使い回しが効いていない
        summary._stats.computed("apps", "apps:None", 0.01)
    status, detail = summary.diagnose()
    assert status == "warn" and "使い回しが効いていない" in detail
    summary.reset()
    assert summary.diagnose() == (True, "要約はまだ使われていません")


def test_apps_section_keeps_degraded_from_health_check(admin_client, monkeypatch):
    """目的: 要約のアプリの区画でも、健康確認で不調（DEGRADED）のアプリを RUNNING と見せない。
    根拠: 段 2 のレビュー（2026-12-01）。健康確認なしで読んでいたため、今のホームに出ていた DEGRADED が消えた。
    健康確認は覚えた値（health.cached）を読むだけなので、入れても重くならない。"""
    from app.applications import service as apps_service
    from app.schemas.apps import AppRuntime

    with SessionLocal() as db:
        db.query(ManagedApplication).delete()
        db.commit()
    _add_app("不調のアプリ", "slow")
    monkeypatch.setattr(apps_service, "runtime_info",
                        lambda app, include_health=True: AppRuntime(status="DEGRADED" if include_health else "RUNNING"))
    try:
        summary.reset()
        apps = admin_client.get(URL).json()["sections"]["apps"]
        assert [i["status"] for i in apps["items"]] == ["DEGRADED"]
        assert apps["running"] == 1 and apps["degraded"] == 1
    finally:
        with SessionLocal() as db:
            db.query(ManagedApplication).delete()
            db.commit()


@pytest.mark.parametrize("name", ["addons", "apps", "work", "machines"])
def test_a_section_that_never_returns_does_not_stop_the_home(fake, monkeypatch, name):
    """固まったディスクなどで 1 つの区画が返らなくても、ほかの区画は出る。前の値が無ければ errors、あれば前の値と stale。同じ計算の 2 本目は始めず、2 回目からは待たない。
    返れば元に戻り、印は消える。診断には区画の名前が出る。"""
    import threading

    gate, runs = threading.Event(), []

    def stuck(_user=None):
        runs.append(1)
        gate.wait(20)
        return {"items": [], "late": True}

    async def compute(user):
        return await asyncio.to_thread(stuck, user)

    monkeypatch.setattr(summary, "SECTION_SECONDS", .3)
    monkeypatch.setitem(summary._COMPUTE, name, compute)

    async def go():
        user = _user(1)
        first = await summary.build(user)
        began = time.monotonic()
        second = await summary.build(user)
        quick = time.monotonic() - began
        told = summary.diagnose()
        gate.set()
        await asyncio.sleep(.2)
        return first, second, quick, told, await summary.build(user)

    first, second, quick, told, after = asyncio.run(go())
    assert name in first["errors"] and name not in first["sections"] and len(first["sections"]) >= 4
    assert name in second["errors"] and quick < .25 and len(runs) == 1
    assert told[0] is not True and name in told[1]
    assert after["sections"][name]["late"] is True and name not in after.get("errors", []) and "stale" not in after


def test_a_section_that_stops_later_shows_the_last_value(fake, monkeypatch):
    """前に読めた区画が返らなくなったら、前の値を出し、stale に名前を入れる（古い値を、いまの値と見せない）。"""
    import threading

    gate, hang = threading.Event(), [False]

    async def compute(user):
        if hang[0]:
            await asyncio.to_thread(gate.wait, 20)
        return {"items": [], "n": 1}

    clock = Clock()
    monkeypatch.setattr(summary, "_now", clock)
    monkeypatch.setattr(summary, "SECTION_SECONDS", .3)
    monkeypatch.setitem(summary._COMPUTE, "machines", compute)

    async def go():
        fresh = await summary.build(_user(1))
        hang[0], clock.t = True, clock.t + 3600
        old = await summary.build(_user(1))
        gate.set()
        await asyncio.sleep(.1)
        return fresh, old

    fresh, old = asyncio.run(go())
    assert "stale" not in fresh and old["stale"] == ["machines"] and old["sections"]["machines"] == fresh["sections"]["machines"] and "errors" not in old


def test_sections_made_from_an_old_section_are_marked_too(fake, monkeypatch):
    """前の値で出すアプリから作った要対応・返らない「使用中の理由」から作った機械の区画にも stale を付け、stale_at は元の値を取った時刻（秒）。使い回している間も印は残り、読めれば消える。
    使用中の理由を一度も読めていなければ、機械の区画は印だけで、時刻は入れない。"""
    import threading

    gate, hang, clock = threading.Event(), [True], Clock()
    monkeypatch.setattr(summary, "_now", clock)
    monkeypatch.setattr(summary, "SECTION_SECONDS", .3)

    def source(value):
        async def compute(user):
            if hang[0]:
                await asyncio.to_thread(gate.wait, 10)
            return value
        return compute

    async def attention(user):
        await summary._get("apps", None, wait=.1)
        return []

    async def machines(user):
        try:
            await summary._get("machine_uses", None, wait=.1)
        except summary.Unread:
            pass
        return {"items": [], "standby": None}

    for name, compute in {"apps": source({"items": [], "n": 1}), "machine_uses": source([]), "attention": attention, "machines": machines}.items():
        monkeypatch.setitem(summary._COMPUTE, name, compute)

    async def go():
        first = await summary.build(_user(1))          # 一度も読めていない
        gate.set()
        await asyncio.sleep(.1)
        hang[0], clock.t = False, clock.t + 3600
        fresh, taken = await summary.build(_user(1)), int(time.time())
        gate.clear()
        hang[0], clock.t = True, clock.t + 3600
        old, again = await summary.build(_user(1)), await summary.build(_user(1))
        gate.set()
        await asyncio.sleep(.1)
        hang[0], clock.t = False, clock.t + 3600
        return first, fresh, taken, old, again, await summary.build(_user(1))

    first, fresh, taken, old, again, after = asyncio.run(go())
    assert first["stale"] == ["machines"] and first["stale_at"] == {} and {"apps", "attention"} <= set(first["errors"])
    assert "stale" not in fresh and "stale_at" not in fresh and "stale" not in after
    assert old["stale"] == again["stale"] == ["apps", "attention", "machines"] and old["stale_at"] == again["stale_at"]
    assert set(old["stale_at"]) == {"apps", "attention", "machines"} and all(abs(at - taken) <= 1 for at in old["stale_at"].values())
