"""診断: 記録・詰まりの検出・journal の読み取り・レポートの秘密伏せ。"""
import time

from tests.conftest import CSRF_HEADERS


def test_redact_hides_secrets():
    import json

    from app.diagnostics.report import redact, redact_value

    secrets = ["abcdefghijklmnopqrstuvwxyz", "supersecret123", "0123456789abcdef", "xyz12345",
               "me@example.com", "sk-abcdefghijklmnop", "hunter2xx", "refreshvalue9", "hf_abcdefghijklmnop",
               "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "dXNlcjpwYXNzd29yZA==",
               "sessionvalue7", "clivalue123", "urlsig12345"]
    text = ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz token=supersecret123 cdk-0123456789abcdef "
            "api_key: \"xyz12345\" mail me@example.com sk-abcdefghijklmnop {'password': 'hunter2xx'} "
            "refresh_token=refreshvalue9 hf download --token hf_abcdefghijklmnop "
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl Authorization: Basic dXNlcjpwYXNzd29yZA== "
            "Cookie: session=sessionvalue7 --api-key clivalue123 https://x/y?sig=urlsig12345")
    out = redact(text)
    for secret in secrets:
        assert secret not in out, (secret, out)
    # 伏せすぎない: signal の語や普通の文はそのまま（以前は「SIGTERM received」の SIG を鍵と取り違えた）
    plain = "SIGTERM received from uid=1000 pid=2009 systemd; session started; key points: none"
    assert redact("SIGTERM received from uid=1000 pid=2009 systemd") == "SIGTERM received from uid=1000 pid=2009 systemd"
    assert "SIGTERM" in redact(plain) and "uid=1000" in redact(plain)
    # Job の種類名は秘密ではない（HF のトークンと取り違えて伏せない）
    assert "model.hf_download" in redact("model.hf_download")
    # JSON に通しても壊れない（以前は escape を消して JSONDecodeError になった）
    event = {"message": 'password=abcd"efg', "detail": {"token": "zzzz9999"}, "kind": "log"}
    cleaned = redact_value(json.loads(json.dumps(event)))
    assert "abcd" not in json.dumps(cleaned) and "zzzz9999" not in json.dumps(cleaned)
    assert cleaned["kind"] == "log"


def test_test_selection_refuses_pytest_options():
    import pytest

    from app.diagnostics import selftest

    assert selftest.check_selection("tests/test_a.py tests/test_b.py::test_x") == ["tests/test_a.py", "tests/test_b.py::test_x"]
    for bad in ("--basetemp /data1tb/ControlDeck/data", "-p evil", "tests/../app/main.py", "/etc/passwd", "tests/x.py;rm"):
        with pytest.raises(ValueError):
            selftest.check_selection(bad)


def test_store_round_trip(tmp_path, monkeypatch):
    from app.diagnostics import store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    store.record("log", level="ERROR", message="boom")
    store.record("loop_stall", seconds=2.5, stack=["a.py:1 in f"])
    assert [e["kind"] for e in store.read()] == ["loop_stall", "log"]
    assert [e["kind"] for e in store.read(kinds={"log"})] == ["log"]
    assert store.read(since=time.time() + 10) == []


def test_journal_parses_oom_and_restarts(monkeypatch):
    from app.diagnostics import journal
    from app.platforms.linux import LinuxPlatform

    t = 1_700_000_000.0
    kernel = [
        {"ts": t, "message": "oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,"
                             "task_memcg=/user.slice/user-1000.slice/user@1000.service/app.slice/control-deck-strata-x.service,task=strata-host", "unit": ""},
        {"ts": t + 1, "message": "Out of memory: Killed process 552286 (strata-host) total-vm:118903904kB, "
                                 "anon-rss:57179032kB, file-rss:224kB, shmem-rss:11499080kB, UID:1000", "unit": ""},
    ]
    user = [
        {"ts": t, "message": "control-deck-web.service: Watchdog timeout (limit 1min)!", "unit": "control-deck-web.service"},
        {"ts": t + 2, "message": "control-deck-web.service: Failed with result 'watchdog'.", "unit": "control-deck-web.service"},
        {"ts": t + 5, "message": "Started control-deck-web.service - Ubuntu Control Deck Web.", "unit": "control-deck-web.service"},
        {"ts": t + 9, "message": "cdapp-llama-rerank-x.service: Failed with result 'exit-code'.", "unit": "cdapp-llama-rerank-x.service"},
        {"ts": t + 9, "message": "unrelated.service: Failed with result 'exit-code'.", "unit": "unrelated.service"},
    ]
    monkeypatch.setattr(journal, "host", LinuxPlatform())
    monkeypatch.setattr(journal, "_journal", lambda args, since, timeout=30: kernel if "-k" in args else user)
    oom = journal.oom_kills(t - 1)
    assert oom == [{"ts": t + 1, "pid": 552286, "process": "strata-host", "anon_rss_gb": 54.53,
                    "shmem_rss_gb": 10.97, "unit": "control-deck-strata-x.service"}]
    events = journal.unit_events(t - 1)
    assert [r["cause"] for r in events["restarts"]] == ["watchdog（応答なし）"]
    # 停止の指示の後の時間切れは「終了処理の詰まり」（2026-11-17: watchdog 5 回はすべてこれだった）
    stopping = [{"ts": t - 50, "message": "Stopping control-deck-web.service - Ubuntu Control Deck Web...", "unit": "control-deck-web.service"}] + user
    monkeypatch.setattr(journal, "host", LinuxPlatform())
    monkeypatch.setattr(journal, "_journal", lambda args, since, timeout=30: kernel if "-k" in args else stopping)
    assert [r["cause"] for r in journal.unit_events(t - 60)["restarts"]] == ["終了処理の詰まり（watchdog）"]
    assert [f["unit"] for f in events["failures"]] == ["cdapp-llama-rerank-x.service"]


def test_journal_does_not_count_requested_stops_as_failures(monkeypatch):
    """目的: 止める指示（利用者・載せ替え）に伴う終了を、異常終了として数えないこと。指示なしの終了は数える。
    根拠: 2026-11-29 本番で「異常終了 cd-opencode-chat ×7・radiance ×4・bge-m3 ×6」と出たが、journal を読むと
    Stopping の直後の 143・1（podman run が SIGTERM で返す値）と、読み込み中の llama-server が SIGTERM に応じず SIGKILL になった
    'timeout' ばかりだった。本当の異常（起動時の VRAM 不足 status=1・209/STDOUT）には Stopping が先に無い。"""
    from app.diagnostics import journal
    from app.platforms.linux import LinuxPlatform

    t = 1_700_000_000.0
    rows = [
        {"ts": t, "message": "Stopping control-deck-radiance-a.service - podman run ...", "unit": ""},
        {"ts": t + 1, "message": "control-deck-radiance-a.service: Main process exited, code=exited, status=143/n/a", "unit": ""},
        {"ts": t + 1, "message": "control-deck-radiance-a.service: Failed with result 'exit-code'.", "unit": ""},
        {"ts": t + 10, "message": "Stopping cdapp-llama-embed-x.service - llama.cpp...", "unit": ""},
        {"ts": t + 30, "message": "cdapp-llama-embed-x.service: Main process exited, code=killed, status=9/KILL", "unit": ""},
        {"ts": t + 30, "message": "cdapp-llama-embed-x.service: Failed with result 'timeout'.", "unit": ""},
        {"ts": t + 100, "message": "Starting control-deck-sly-radiance-b.service - podman run ...", "unit": ""},
        {"ts": t + 130, "message": "control-deck-sly-radiance-b.service: Main process exited, code=exited, status=1/FAILURE", "unit": ""},
        {"ts": t + 130, "message": "control-deck-sly-radiance-b.service: Failed with result 'exit-code'.", "unit": ""},
    ]
    monkeypatch.setattr(journal, "host", LinuxPlatform())
    monkeypatch.setattr(journal, "_journal", lambda args, since, timeout=30: rows)
    failed = [f for f in journal.unit_events(t - 1)["failures"] if f["kind"] == "failed"]
    by_unit = {f["unit"]: f for f in failed}
    assert by_unit["control-deck-radiance-a.service"]["requested_stop"] is True
    assert by_unit["cdapp-llama-embed-x.service"]["requested_stop"] and by_unit["cdapp-llama-embed-x.service"]["stop_timeout"]
    assert "requested_stop" not in by_unit["control-deck-sly-radiance-b.service"]


def test_stall_watcher_records_the_blocking_function(tmp_path, monkeypatch):
    """loop を 1.6 秒塞ぐと、塞いだ関数の場所が記録に残る。"""
    import threading

    from app.diagnostics import recorder, store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    state = {"tick": time.monotonic(), "thread": threading.get_ident()}
    stop = threading.Event()

    def blocking_helper_for_test():
        time.sleep(1.6)

    watcher = threading.Thread(target=recorder._stall_watcher, daemon=True,
                               args=(lambda: state["tick"], lambda: state["thread"], stop))
    watcher.start()
    for _ in range(4):
        state["tick"] = time.monotonic()
        time.sleep(0.1)
    blocking_helper_for_test()
    for _ in range(6):
        state["tick"] = time.monotonic()
        time.sleep(0.1)
    stop.set()
    watcher.join(timeout=2)
    stalls = store.read(kinds={"loop_stall"})
    assert stalls and stalls[0]["seconds"] >= 1.0
    assert any("blocking_helper_for_test" in line for line in stalls[0]["stack"])


def test_api_requires_admin_and_returns_report(admin_client, monkeypatch):
    from app.diagnostics import journal, selftest

    monkeypatch.setattr(journal, "summary", lambda hours=72.0: {"hours": hours, "restarts": [], "unit_failures": [], "oom_kills": []})
    monkeypatch.setattr(selftest, "_failed_units", lambda: (True, "なし"))
    r = admin_client.get("/api/v1/diagnostics/report?format=md")
    assert r.status_code == 200, r.text
    assert "# AONEXIS 診断レポート" in r.text and "## 自己診断" in r.text
    assert admin_client.post("/api/v1/diagnostics/selftest", headers=CSRF_HEADERS).json()["overall"] in ("ok", "warn", "fail")
    assert admin_client.post("/api/v1/diagnostics/tests", json={"selection": "tests/x.py; rm -rf /"},
                             headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post("/api/v1/diagnostics/tests", json={"selection": "--basetemp /tmp/x"},
                             headers=CSRF_HEADERS).status_code == 422


def test_agent_mcp_offers_diagnostics_to_admins(monkeypatch):
    from app.addons import agent_mcp

    tool = agent_mcp._diagnostics_tool()
    assert tool["name"] == "control_deck.diagnostics"
    assert set(tool["inputSchema"]["properties"]) == {"hours"}


def test_client_timing_is_recorded_and_summarised(admin_client, tmp_path, monkeypatch):
    """画面側の時間（2026-11-17「会話の読み込みが遅い」: サーバー側は速く、通信か描画かを分けるため）。"""
    from app.diagnostics import report, store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    for ms in (800, 1200, 5000):
        r = admin_client.post("/api/v1/diagnostics/client", headers=CSRF_HEADERS, json={
            "page": "assistant_open", "marks": {"rendered_ms": ms, "messages_ms": ms - 100},
            "api": [{"path": "/api/v1/chat/conversations/{id}/messages", "ms": ms - 200, "wait_ms": 50, "kb": 3}],
            "standalone": True, "connection": "4g"})
        assert r.status_code == 204, r.text
    rows = report._client_timing(store.read(kinds={"client_timing"}))
    assert rows[0]["page"] == "assistant_open" and rows[0]["count"] == 3
    assert rows[0]["marks"]["rendered_ms"]["p95"] == 5000.0
    assert rows[0]["slow_api"][0]["path"] == "/api/v1/chat/conversations/{id}/messages"
    assert admin_client.post("/api/v1/diagnostics/client", headers=CSRF_HEADERS,
                             json={"page": "../x", "marks": {}}).status_code == 422


def test_opencode_todo_check_counts_a_copied_answer_once_and_ignores_old_ones():
    """目的: アクションリスト未更新の診断が、会話の複製で重なった同じ回答を 1 件と数え、3 日より前の回答を数えないこと。
    根拠: 2026-11-29 本番で「直近の回答 2 件」と出たが、11-26 の同じ回答（90 回の操作・未完 8 項目）が 2 つの会話に複製されていただけだった。
    判定そのもの（開いた項目があり、最後の更新の後に 20 回以上の操作）は本当の不具合を見ているので変えない。"""
    import json
    from datetime import datetime, timedelta, timezone

    from app.database import SessionLocal
    from app.diagnostics import selftest
    from app.models import ChatMessage, Conversation

    def meta(now):
        return json.dumps({"todos": [{"status": "in_progress", "updated_at": now - 100}],
                           "tools": [{"started_at": now + i} for i in range(25)]})

    recent = datetime.now(timezone.utc) + timedelta(minutes=1)      # 全体実行で他の試験の行より新しくする（直近 50 件に入れる）
    old = datetime.now(timezone.utc) - timedelta(days=5)
    db = SessionLocal()
    try:
        for cid in ("c1", "c2", "c3"):
            db.add(Conversation(id=cid, owner_user_id=None))
        db.flush()
        for cid, made in (("c1", recent), ("c2", recent), ("c3", old)):
            db.add(ChatMessage(id="todo-" + cid, conversation_id=cid, role="assistant", status="completed", content="x", created_at=made,
                               meta_json=meta(made.timestamp())))
        db.commit()
        status, detail = selftest._opencode_todos()
    finally:
        db.rollback()
        db.query(ChatMessage).filter(ChatMessage.conversation_id.in_(["c1", "c2", "c3"])).delete()
        db.query(Conversation).filter(Conversation.id.in_(["c1", "c2", "c3"])).delete()
        db.commit()
        db.close()
    assert status == "warn" and "1 件" in detail
