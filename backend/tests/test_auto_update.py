"""本体の自動適用（L1）: 更新があり、使われていない時間が続いたときだけ始める。"""
import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from app.maintenance import auto_update, self_update
from tests.conftest import only_in


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    state = {"status": {"update_available": True, "remote_sha": "a" * 40, "release_tag": "ControlDeck_v0.13",
                        "error": "", "job": {}},
             "busy": [], "started": [], "notified": []}
    monkeypatch.setattr(self_update, "_history_path", lambda: tmp_path / "updates" / "history.json")
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "updates" / "control-deck.json")
    monkeypatch.setattr(self_update, "status", lambda **_: dict(state["status"]))
    monkeypatch.setattr(self_update, "start", lambda sha, **kw: state["started"].append((sha, kw)) or {})
    monkeypatch.setattr(auto_update, "busy_reasons", lambda: list(state["busy"]))

    async def notify(title, message):
        state["notified"].append(title)

    monkeypatch.setattr(auto_update, "notify", notify)
    from collections import OrderedDict

    from app.jobs import service as jobs

    monkeypatch.setattr(jobs, "_jobs", OrderedDict())   # 他の試験の Job が残っていても判定に混ざらない
    auto_update.save_settings({"force": False})   # 以下の試験は「使われていない時間を待つ」形（強制は下の試験）
    return state


def run(coro):
    return asyncio.run(coro)


def test_waits_for_the_idle_period_then_starts(env):
    since = run(auto_update.tick(None, 1000.0))
    assert since == 1000.0 and env["started"] == []
    assert run(auto_update.tick(since, 1000.0 + 9 * 60)) == 1000.0
    assert env["started"] == []
    assert run(auto_update.tick(since, 1000.0 + 10 * 60)) is None
    assert env["started"] == [("a" * 40, {"automatic": True, "release_tag": "ControlDeck_v0.13"})]
    assert env["notified"] == ["AONEXIS を自動更新します"]


def test_activity_resets_the_idle_clock(env):
    since = run(auto_update.tick(None, 0.0))
    env["busy"] = ["LLM の推論中"]
    assert run(auto_update.tick(since, 11 * 60)) is None
    env["busy"] = []
    assert run(auto_update.tick(None, 12 * 60)) == 12 * 60
    assert env["started"] == []


@pytest.mark.parametrize("patch", [
    {"update_available": False}, {"error": "mainブランチでのみ更新できます"}, {"job": {"phase": "running"}},
])
def test_nothing_to_do(env, patch):
    env["status"].update(patch)
    assert run(auto_update.tick(0.0, 3600.0)) is None
    assert env["started"] == []


def test_can_be_turned_off(env):
    auto_update.save_settings({"enabled": False})
    assert run(auto_update.tick(0.0, 3600.0)) is None
    assert env["started"] == []
    assert auto_update.save_settings({"enabled": True, "idle_minutes": 0})["idle_minutes"] == 1


def test_result_is_reported_once(env, monkeypatch):
    saved = {"phase": "failed", "automatic": True, "error": "更新後の画面が配信されません"}
    monkeypatch.setattr(self_update, "_saved_state", lambda: dict(saved))
    monkeypatch.setattr(self_update, "_write_state", lambda value: saved.update(value))
    run(auto_update.report_result_once())
    run(auto_update.report_result_once())
    assert env["notified"] == ["AONEXIS の自動更新に失敗しました"]
    assert saved["reported"] is True


def test_manual_updates_are_not_reported_as_automatic(env, monkeypatch):
    monkeypatch.setattr(self_update, "_saved_state", lambda: {"phase": "succeeded"})
    run(auto_update.report_result_once())
    assert env["notified"] == []


def test_busy_reasons_cover_open_opencode_sessions(monkeypatch):
    from app.terminals import manager as terminal_manager

    monkeypatch.setattr(terminal_manager.manager, "list_sessions", lambda: [{"program": "opencode2"}])
    assert "OpenCode のセッションが開いている" in auto_update.busy_reasons()


def test_an_approved_release_skips_the_idle_wait(env):
    auto_update.request_prompt_apply("ControlDeck_v0.13")
    assert run(auto_update.tick(None, 1000.0)) is None
    assert env["started"] == [("a" * 40, {"automatic": True, "release_tag": "ControlDeck_v0.13"})]
    assert not auto_update._prompt_path().exists()


def test_an_approved_release_still_waits_while_busy(env):
    auto_update.request_prompt_apply("ControlDeck_v0.13")
    env["busy"] = ["LLM の推論中"]
    assert run(auto_update.tick(None, 1000.0)) is None
    assert env["started"] == [] and auto_update._prompt_path().exists()


def test_a_prompt_for_another_release_is_ignored(env):
    auto_update.request_prompt_apply("ControlDeck_v0.99")
    assert run(auto_update.tick(None, 1000.0)) == 1000.0
    assert env["started"] == []


def test_force_updates_even_while_busy(env):
    """強制（既定は入）: 使われていても、待たずにすぐ適用する。利用者 2026-11-28「使われている時でも更新する。既定 On」。"""
    auto_update.save_settings({"force": True})
    env["busy"] = ["LLM の推論中", "実行中の Job"]
    assert run(auto_update.tick(None, 0.0)) is None
    assert env["started"] == [("a" * 40, {"automatic": True, "release_tag": "ControlDeck_v0.13"})]


def test_force_still_skips_a_running_update(env):
    auto_update.save_settings({"force": True})
    env["status"]["job"] = {"phase": "running"}
    assert run(auto_update.tick(None, 0.0)) is None and env["started"] == []


def test_defaults_check_every_5_minutes_and_force(monkeypatch, tmp_path):
    """既定は 5 分ごと・強制は入。強制の項目が無い古い保存（30 分ごと）は 5 分ごとへ移す。"""
    import json

    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    assert auto_update.get_settings()["check_interval_minutes"] == 5 and auto_update.get_settings()["force"] is True
    (tmp_path / "updates").mkdir()
    (tmp_path / "updates" / "auto.json").write_text(json.dumps({"enabled": True, "idle_minutes": 5, "check_interval_minutes": 30}))
    got = auto_update.get_settings()
    assert got["check_interval_minutes"] == 5 and got["force"] is True and got["idle_minutes"] == 5
    auto_update.save_settings({"check_interval_minutes": 60, "force": False})
    assert auto_update.get_settings()["check_interval_minutes"] == 60   # 新しい形の保存は利用者の値のまま


# 目的: 強制（force。既定は入）の自動更新でも、Job が動いている間は更新を始めないこと。
# 根拠: 2026-12-04 14:00 に端末から送った本の PDF 取り込み（Job 391147791df2・running）が、14:06 の自動更新の再起動で中断された。
#   本番の auto.json に force の項目が無く、既定の force=True が効いて busy_reasons を見ずに更新していた（tick の force の枝）。
#   busy_reasons は tick の force の枝より後ろでしか呼ばれなかった。

def _job(status):
    from app.jobs import service as jobs

    job = jobs.Job(id="j" + status, kind="knowledge.pdf", title="PDF の取り込み", status=status)
    jobs._jobs[job.id] = job
    return job


@pytest.mark.parametrize("status", ["queued", "running"])
def test_force_waits_for_a_job_even_with_the_production_settings(env, status):
    """本番の auto.json（force の項目が無い＝既定の force=True）で、実際の Job が動いているとき。busy_reasons は差し替えない。"""
    import json

    path = auto_update._settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": True, "idle_minutes": 5, "check_interval_minutes": 30}))
    assert auto_update.get_settings()["force"] is True
    _job(status)
    assert run(auto_update.tick(None, 0.0)) is None
    assert env["started"] == []


def test_force_starts_once_the_job_has_finished(env):
    auto_update.save_settings({"force": True})
    job = _job("running")
    assert run(auto_update.tick(None, 0.0)) is None and env["started"] == []
    job.status = "succeeded"
    assert run(auto_update.tick(None, 60.0)) is None
    assert len(env["started"]) == 1


def test_stopped_job_does_not_block_a_forced_update(env):
    """止めた（interrupted）Job は動いていない。待たない。"""
    auto_update.save_settings({"force": True})
    _job("interrupted")
    run(auto_update.tick(None, 0.0))
    assert len(env["started"]) == 1


def test_force_waits_for_lent_inference_but_not_forever(env, monkeypatch):
    """目的: ほかの機械から頼まれた推論の途中では、強制の設定でも再起動しない。頼みが切れ目なく続いても、上限（1 時間）で更新する。終われば、すぐ更新する。
    評価: 数えの入口（gateway._usage_begin・_lend_mark）で頼みを 1 つ始め、時刻を進めて tick を回す。自分の機械の中の推論は数えない。対象: auto_update.lent_reasons。
    根拠: 1 台の利用の設計の 8 節（貸している推論が、更新の再起動で切れていた）。"""
    from types import SimpleNamespace

    from app.models_mgmt import gateway

    monkeypatch.setattr(auto_update, "_lent_since", None)
    monkeypatch.setattr(auto_update, "last_check", {})
    monkeypatch.setattr(gateway, "_lent", set())
    auto_update.save_settings({"force": True})
    relayed = SimpleNamespace(headers={"x-control-deck-relay": "1"})
    own, lent = gateway._usage_begin(True), gateway._usage_begin(True, gateway._lend_mark(relayed))
    assert gateway.lending() == 1
    for at in (0.0, auto_update.LENT_MAX_S - 1):
        run(auto_update.tick(None, at))
        assert env["started"] == [] and "ほかの機械から頼まれた推論 1 件" in auto_update.last_check["note"]
    run(auto_update.tick(None, auto_update.LENT_MAX_S))
    assert len(env["started"]) == 1                                  # 上限
    gateway._usage_end(lent)
    gateway._usage_end(own)
    with gateway._lend(relayed):
        run(auto_update.tick(None, 9000.0))
    assert len(env["started"]) == 2, "前の頼みで待った時間は、数え直さない（更新を始めた後の確認）"
    run(auto_update.tick(None, 9300.0))
    with gateway._lend(relayed):
        run(auto_update.tick(None, 9600.0))
    assert len(env["started"]) == 3 and gateway.lending() == 0       # 頼みの無い回で、数え直しになる


# 目的: 起動しない版を、自動の更新が確認のたび（5 分ごと）に試し続けないこと。1 回目の失敗の後は、これまでどおり試し直すこと。
# 根拠: 2026-12-23 の評価。失敗した同じ Release を試し続け、そのたびに本体が 2 回再起動していた。
A, B = "a" * 40, "b" * 40


def _ended(target=A, *, phase="failed", automatic=True, **extra):
    self_update._record_history({"phase": phase, "automatic": automatic, "target_sha": target, "finished_at": 1, **extra})


@pytest.mark.parametrize(("records", "tries"), [
    ([], True),
    ([{}], True),                                                      # 1 回目の失敗の後は試し直す
    ([{}, {}], False),
    ([{}, {}, {}], False),
    ([{"target": B}, {}], True),                                       # 別の Release の失敗は数えない
    ([{"target": B}, {"target": B}], True),                            # 新しい Release が出た
    ([{}, {}, {"automatic": False}], True),                            # 手動で試した（失敗でも、また自動で試す）
    ([{}, {}, {"phase": "succeeded"}], True),
    ([{}, {"automatic": False, "kind": "rollback", "phase": "succeeded"}, {}], True),
    ([{"postponed": True}, {"postponed": True}, {"postponed": True}], True),   # 使用中で見送っただけ
    ([{}, {"postponed": True}, {}], False),
])
@pytest.mark.parametrize("force", [True, False])
def test_a_release_that_keeps_failing_is_not_retried(env, records, tries, force):
    auto_update.save_settings({"force": force})
    for record in records:
        _ended(**record)
    run(auto_update.tick(1.0, 3600.0))
    assert [sha for sha, _ in env["started"]] == ([A] if tries else [])
    assert len(env["notified"]) == len(env["started"]), "試さない回に知らせている"


def test_an_approved_release_is_tried_even_after_failures(env):
    _ended()
    _ended()
    auto_update.request_prompt_apply("ControlDeck_v0.13")
    run(auto_update.tick(None, 0.0))
    assert len(env["started"]) == 1
    run(auto_update.tick(1.0, 3600.0))
    assert len(env["started"]) == 1, "承認は 1 回分"


def test_the_hold_is_kept_after_failures(env):
    """戻した版の保留は、失敗の回数と関わりなく残り、新しい Release で解ける。"""
    auto_update.set_hold(A)
    _ended()
    _ended()
    run(auto_update.tick(1.0, 3600.0))
    assert auto_update.get_hold()["sha"] == A and env["started"] == []
    env["status"]["remote_sha"] = B
    run(auto_update.tick(1.0, 3600.0))
    assert auto_update.get_hold() is None and [sha for sha, _ in env["started"]] == [B]


def test_a_failing_release_is_announced_at_most_twice(env, monkeypatch):
    """5 分ごとの確認を 1 日分くり返しても、始めるのも失敗を知らせるのも 2 回まで。2 回目に、もう自動では試さないと伝える。"""
    auto_update.save_settings({"force": True})
    messages = []

    async def notify(title, message):
        messages.append((title, message))

    monkeypatch.setattr(auto_update, "notify", notify)
    for turn in range(288):
        before = len(env["started"])
        run(auto_update.tick(None, turn * 300.0))
        if len(env["started"]) > before:
            state = {"phase": "failed", "automatic": True, "target_sha": A, "error": "起動しません", "finished_at": turn}
            self_update._write_state(state)
            self_update._record_history(state)
        run(auto_update.report_result_once())
    failures = [message for title, message in messages if "失敗" in title]
    assert len(env["started"]) == 2 and len(failures) == 2
    assert "自動では更新しません" not in failures[0] and "自動では更新しません" in failures[1]


def test_the_result_written_after_the_restart_is_still_reported(env, monkeypatch):
    """目的: 更新の結果の通知が、次の再起動まで届かないことを防ぐ。
    根拠: 新しい本体が起動した時点では、更新の仕事がまだ応答を確かめていて、状態は「更新中」。
    対象: file:backend/app/maintenance/auto_update.py
    評価: 起動時は更新中、次の巡回で成功になったとき、知らせがちょうど 1 回届く。"""
    saved = {"phase": "running", "automatic": True, "release_tag": "ControlDeck_v0.13", "new_sha": "a" * 40}
    monkeypatch.setattr(self_update, "_saved_state", lambda: dict(saved))
    monkeypatch.setattr(self_update, "_write_state", lambda value: saved.update(value))
    rounds = []

    async def tick(idle_since, _now):
        rounds.append(list(env["notified"]))
        saved["phase"] = "succeeded"
        if len(rounds) == 3:
            raise asyncio.CancelledError
        return None

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(auto_update, "tick", tick)
    only_in(monkeypatch, auto_update, "asyncio", sleep=no_wait)
    monkeypatch.setattr("app.config.isolated", lambda: False)
    monkeypatch.setenv("CONTROL_DECK_NO_MACHINE_TASKS", "0")  # 直接動かす loop は全更新先を mock
    with pytest.raises(asyncio.CancelledError):
        run(auto_update.auto_update_loop())
    assert rounds == [[], ["AONEXIS を更新しました"], ["AONEXIS を更新しました"]]


@pytest.mark.parametrize("no_machine", ("0", "1"))
@pytest.mark.parametrize(("isolated", "chosen", "runs"), [("", "", True), ("1", "", False), ("1", "0", False), ("1", "1", True)])
def test_an_isolated_copy_updates_itself_only_when_chosen(env, monkeypatch, isolated, chosen, runs, no_machine):
    """目的: 隔離したまま使い続ける写しでも、起動の設定で選んでいれば自動で更新する。検証用の起動では動かさない。
    根拠: 2026-12-26 Mac の本体が、設定は「入」のまま一度も自動で確かめていなかった（隔離の印だけを見て繰り返しを終えていた）。
    対象: auto_update_loop・stopped。評価: 選んだ起動だけが確かめ、動かない起動は理由を返す。"""
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", isolated)
    monkeypatch.setenv("CONTROL_DECK_ISOLATED_UPDATE", chosen)
    monkeypatch.setenv("CONTROL_DECK_NO_MACHINE_TASKS", no_machine)
    runs = runs and no_machine != "1"
    ticks = []

    async def tick(since, now):
        ticks.append(now)

    async def report():
        return None

    monkeypatch.setattr(auto_update, "tick", tick)
    monkeypatch.setattr(auto_update, "report_result_once", report)

    async def go():
        loop = asyncio.create_task(auto_update.auto_update_loop())
        await asyncio.wait([loop], timeout=0.2)
        loop.cancel()

    run(go())
    assert (len(ticks) == 1) is runs and (auto_update.stopped() == "") is runs


_STARTUP = """
import asyncio, os
from app.maintenance import auto_update

async def loop():
    print("LOOP", flush=True)

auto_update.auto_update_loop = loop
from app.features import auto_update as features, registry

async def feature_loop():
    print("FEATURES", flush=True)

features.feature_auto_update_loop = feature_loop
registry.restore_feature_services = lambda: print("RESTORE", flush=True)
from app.models_mgmt import large_model_lifecycle, llama

async def idle_loop():
    print("IDLE", flush=True)

llama.idle_unload_loop = large_model_lifecycle.idle_unload_loop = idle_loop
from app.main import app

async def main():
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.2)
    print("DONE", flush=True)

asyncio.run(main())
os._exit(0)      # 起動の直後に終わるので、読み込み中の部品（C++ の糸）が Python の後片付けで中断することがある（2026-12-26 の CI）。見たいのは DONE まで
"""


def test_the_startup_runs_the_loop_only_where_updates_are_allowed(tmp_path):
    """目的: 更新を許した起動では、起動の処理が自動更新の繰り返しを実際に始める。検証用の起動では始めない。
    根拠: 2026-12-26 Mac を v0.457 へ上げた後、12 分たっても GitHub へ問い合わせが無かった。上の試験は繰り返しを直接呼ぶので通るが、
    起動の処理（main.lifespan）は、隔離した起動では繰り返しを始めていなかった。対象: app.main の lifespan。
    評価: 隔離・更新の許可・診断からの試験の印の組み合わせごとに、始めたかどうかを別プロセスの本物の起動で見る。"""
    cases = {("1", "1", ""): True, ("1", "", ""): False, ("1", "1", "1"): False, ("", "", "1"): False}
    started = {}
    for number, (isolated, chosen, beside) in enumerate(cases):
        home = tmp_path / str(number)
        home.mkdir()
        (home / "config.yaml").write_text(f"data_dir: {home}/data\nserver:\n  host: 127.0.0.1\n  port: 18765\n", encoding="utf-8")
        child_env = {**os.environ, "CONTROL_DECK_CONFIG": str(home / "config.yaml"), "CONTROL_DECK_DB_URL": f"sqlite:///{home}/test.db",
                     "CONTROL_DECK_ISOLATED": isolated, "CONTROL_DECK_ISOLATED_UPDATE": chosen, "CONTROL_DECK_NO_MACHINE_TASKS": beside}
        started[isolated, chosen, beside] = subprocess.Popen(
            [sys.executable, "-c", _STARTUP], cwd=Path(__file__).resolve().parents[1], env=child_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        for case, child in started.items():
            out, err = child.communicate(timeout=120)
            assert child.returncode == 0 and "DONE" in out, f"{case} {child.returncode} {out[-200:]!r} {err[-2000:]}"
            # 本体の更新・オプション機能の更新・導入済みの機能の起こし直し・使っていないモデルの解放は、同じ条件でそろって始まる
            assert [out.count(word) for word in ("LOOP", "FEATURES", "RESTORE", "IDLE")] == ([1, 1, 1, 2] if cases[case] else [0] * 4), (case, out)
    finally:
        for child in started.values():
            with contextlib.suppress(ProcessLookupError, PermissionError):      # 途中で止めたときも、起動の処理が始めた子を残さない
                os.killpg(child.pid, signal.SIGKILL)
            child.communicate()


def test_the_last_check_is_kept_for_the_screen(env, monkeypatch):
    """目的: 自動の更新が本当に確かめているかを、画面で分かるようにする。根拠: 2026-11-20 と 2026-12-26 の利用者
    「自動更新が動いていない気がする」「どうなっている」。対象: tick の last_check。評価: 最新・失敗・待ちのそれぞれで、時刻と理由が残る。"""
    monkeypatch.setattr(auto_update, "last_check", {})
    env["status"]["update_available"] = False
    run(auto_update.tick(None, 0.0))
    assert auto_update.last_check["note"] == "最新です" and auto_update.last_check["at"] > 0
    env["status"].update(update_available=True, error="公式の正式Releaseを確認できません")
    run(auto_update.tick(None, 0.0))
    assert "確認できません" in auto_update.last_check["note"]
    env["status"]["error"], env["busy"] = "", ["LLM の推論中"]
    run(auto_update.tick(None, 0.0))
    assert auto_update.last_check["note"] == "ControlDeck_v0.13 を待っています: LLM の推論中"
