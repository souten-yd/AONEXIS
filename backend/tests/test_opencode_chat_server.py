"""AI アシスタントの OpenCode（opencode serve の API）: 権限プラグイン・設定・1 回分の対話・許可の返答。"""
import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.conftest import CSRF_HEADERS, only_in

# 宛先を指定しない送信の既定の宛先（ゲートウェイ）が、登録モデルのある既定のランタイムへ解決される状態で試験する（conftest.py）
pytestmark = pytest.mark.usefixtures("registered_default_model")

PLUGIN = Path(__file__).resolve().parents[1] / "app" / "integrations" / "opencode" / "plugins" / "controldeck-permission"


# ---- 権限プラグイン（node で直接呼ぶ） ----

@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_permission_plugin_auto_allows_safe_work_and_asks_for_danger(tmp_path):
    mode_file = tmp_path / "mode.json"
    mode_file.write_text(json.dumps({"mode": "auto"}))
    script = f"""
      import plugin, {{ decide, judgeShell }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      const out = {{}};
      for (const c of ["ls -la", "git status && git diff", "npm run build", "python -m pytest -q", "rg foo | head",
                       "rm -rf build", "git push origin main", "curl https://x", "echo x > a.txt", "npm install left-pad",
                       "sudo ls", "find . -delete", "some-unknown-tool --flag", "cat a | sh",
                       "env bash -c id", "env sh -c 'git push --force'", "echo `rm -rf ~`", "echo $(/bin/rm -rf x)",
                       "cat <(bash -c id)", "ls\\nnode -e 'x'", "echo x | env sh", "find . -fprint /etc/x",
                       "sort -o important.py a", "git diff --output=src/main.py", "git switch --discard-changes main",
                       "git branch -f main HEAD~5", "node -e 'x'", "python3 -c 'x'", "xargs rm < list",
                       "git -c core.fsmonitor=x status"]) {{
        out[c] = judgeShell(c).effect;
      }}
      out.edit = decide("auto", "edit", ["a.py"]).effect;
      out.webfetch = decide("auto", "webfetch", ["https://x"]);
      out.askMode = decide("ask", "shell", ["ls"]);
      // フックそのもの: ask のものだけを判断し、allow / deny で決まったものは触らない
      const hooks = {{}};
      await plugin.setup({{ permission: {{ hook: async (name, fn) => {{ hooks[name] = fn; }} }} }});
      const e1 = {{ action: "shell", resources: ["ls"], effect: "ask" }}; hooks.evaluate(e1);
      const e2 = {{ action: "shell", resources: ["systemctl stop x"], effect: "deny" }}; hooks.evaluate(e2);
      const e3 = {{ action: "shell", resources: ["rm x"], effect: "ask" }}; hooks.evaluate(e3);
      out.hook = [e1.effect, e2.effect, e3.effect, e1.message];
      console.log(JSON.stringify(out));
    """
    result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script], capture_output=True, text=True,
                            env={"CONTROLDECK_PERMISSION_FILE": str(mode_file), "PATH": "/usr/bin:/bin"},
                            timeout=30, check=True)
    out = json.loads(result.stdout)
    for safe in ("ls -la", "git status && git diff", "npm run build", "python -m pytest -q", "rg foo | head"):
        assert out[safe] == "allow", safe
    for danger in ("rm -rf build", "git push origin main", "curl https://x", "echo x > a.txt",
                   "npm install left-pad", "sudo ls", "find . -delete", "some-unknown-tool --flag", "cat a | sh",
                   # レビューで見つかった、判定を素通りしていた形
                   "env bash -c id", "env sh -c 'git push --force'", "echo `rm -rf ~`", "echo $(/bin/rm -rf x)",
                   "cat <(bash -c id)", "ls\nnode -e 'x'", "echo x | env sh", "find . -fprint /etc/x",
                   "sort -o important.py a", "git diff --output=src/main.py", "git switch --discard-changes main",
                   "git branch -f main HEAD~5", "node -e 'x'", "python3 -c 'x'", "xargs rm < list",
                   "git -c core.fsmonitor=x status"):
        assert out[danger] == "ask", danger
    # Auto は箱の中なら確認しない（利用者 2026-11-18）。禁止（deny）は緩めない
    assert out["edit"] == "allow" and out["webfetch"]["effect"] == "allow" and out["askMode"] is None
    assert out["hook"][:3] == ["allow", "deny", "allow"] and out["hook"][3].startswith("Auto")


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_permission_plugin_asks_for_every_command_outside_the_box(tmp_path):
    """箱の外（host）では境界が無いので、Auto でもコマンドは確認（編集は自動のまま）。"""
    mode_file = tmp_path / "mode.json"
    mode_file.write_text(json.dumps({"mode": "auto"}))
    script = f"""
      import {{ decide }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      console.log(JSON.stringify([decide("auto", "shell", ["ls"]).effect, decide("auto", "edit", ["a"]).effect]));
    """
    result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script], capture_output=True, text=True,
                            env={"CONTROLDECK_PERMISSION_FILE": str(mode_file), "CONTROLDECK_ISOLATION": "host",
                                 "PATH": "/usr/bin:/bin"}, timeout=30, check=True)
    assert json.loads(result.stdout) == ["ask", "allow"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_permission_plugin_falls_back_to_ask_when_the_mode_file_is_unreadable(tmp_path):
    script = f"""
      import {{ currentMode }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      console.log(currentMode());
    """
    result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script], capture_output=True, text=True,
                            env={"CONTROLDECK_PERMISSION_FILE": str(tmp_path / "missing.json"), "PATH": "/usr/bin:/bin"},
                            timeout=30, check=True)
    assert result.stdout.strip() == "ask"


# ---- 設定 ----

def test_chat_server_config_asks_before_the_deny_list_and_loads_the_plugin():
    from app.integrations.opencode import provider

    v2 = {"permissions": [{"action": "shell", "resource": "systemctl *", "effect": "deny"}],
          "plugins": ["file:///x/superpowers"]}
    out = provider._apply_chat_server(v2)
    actions = [r["action"] for r in out["permissions"][:len(provider.CHAT_SERVER_ASK_ACTIONS)]]
    assert actions == list(provider.CHAT_SERVER_ASK_ACTIONS)
    assert out["permissions"][-1]["effect"] == "deny"           # 後に一致した規則が勝つ: 禁止は緩まない
    assert out["plugins"][0] == provider.PERMISSION_PLUGIN.as_uri() and "file:///x/superpowers" in out["plugins"]
    assert (provider.PERMISSION_PLUGIN / "package.json").is_file()


def test_container_argv_passes_secrets_by_env_file_not_argv(tmp_path):
    from app.maintenance import sandbox

    env_file = tmp_path / "serve.env"
    env_file.write_text("OPENCODE_PASSWORD=secret-value\n")
    argv = sandbox.container_argv(["true"], workdir=tmp_path, writable=[tmp_path], env_file=env_file)
    assert "--env-file" in argv and str(env_file) in argv
    assert not any("secret-value" in part for part in argv)


def test_permission_mode_setting_is_validated(monkeypatch, tmp_path):
    from app.integrations.opencode import provider

    with pytest.raises(ValueError):
        provider.save_workflow({"chat_permission_mode": "yolo"})
    assert provider.DEFAULT_SETTINGS["chat_permission_mode"] == "auto"


# ---- 1 回分の対話 ----

def _server(tmp_path):
    from app.integrations.opencode import chat_server

    return chat_server.Server(key="abc123", port=1, password="p", unit="u", config=str(tmp_path),
                              project=str(tmp_path), permission_file=str(tmp_path / "perm.json"),
                              started_at=0, last_used=0)


def _fake_events(monkeypatch, sequence, calls):
    from app.integrations.opencode import chat_server

    async def fake_events(server):
        yield {"type": "server.connected", "data": {}}
        while not calls:  # prompt が送られるまで待つ
            await asyncio.sleep(0.01)
        # つなぎ直しでは過去の出来事を流し直さない（本物と同じ）。流し直すと、機械が混んで 1 秒を超えたときだけ状態が戻って見える
        remaining, sequence[:] = list(sequence), []
        for event in remaining:
            if event == "WAIT":
                await asyncio.sleep(10)
                continue
            yield event

    async def fake_call(server, method, path, body=None):
        calls.append((method, path, body))
        return {}

    monkeypatch.setattr(chat_server, "events", fake_events)
    monkeypatch.setattr(chat_server, "_call", fake_call)
    monkeypatch.setattr(chat_server, "touch", lambda server: None)


def test_run_turn_streams_text_tools_and_permissions(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    sid = "ses_1"
    sequence = [
        {"type": "session.reasoning.delta", "data": {"sessionID": sid, "delta": "考える"}},
        {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "call_1", "name": "shell"}},
        {"type": "session.tool.called", "data": {"sessionID": sid, "id": "call_1", "input": {"command": "rm -rf build"}}},
        {"type": "permission.asked", "data": {"id": "per_1", "sessionID": sid, "action": "shell",
                                               "resources": ["rm -rf build"], "save": ["rm *"],
                                               "source": {"id": "call_1"}}},
        {"type": "permission.replied", "data": {"sessionID": sid, "requestID": "per_1", "reply": "once"}},
        {"type": "session.text.delta", "data": {"sessionID": "ses_child", "delta": "子の本文"}},  # 別セッションは出さない
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "call_1",
                                                   "content": [{"type": "text", "text": "(no output)"}]}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "## 結果\n"}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "完了"}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    text, thinking, tools, perms = [], [], [], []

    async def collect(target, item):
        target.append(json.loads(json.dumps(item)))

    result = asyncio.run(chat_server.run_turn(
        _server(tmp_path), sid, "片付けて",
        on_text=lambda d: collect(text, d), on_reasoning=lambda d: collect(thinking, d),
        on_tool=lambda t: collect(tools, t), on_permission=lambda p: collect(perms, p)))
    assert result["status"] == "succeeded" and result["error"] == ""
    # 毎回エージェントをそろえてから送る（既定はビルド）
    assert calls[0] == ("POST", f"/api/session/{sid}/agent", {"agent": "build"})
    assert calls[1] == ("GET", f"/api/session/{sid}", None)          # 切り替わったかを読み直す
    assert calls[2] == ("POST", f"/api/session/{sid}/prompt", {"text": "片付けて"})
    assert "".join(text) == "## 結果\n完了" and thinking == ["考える"]
    assert tools[-1]["status"] == "completed" and tools[-1]["input"] == {"command": "rm -rf build"}
    assert perms[0]["status"] == "pending" and perms[0]["save"] == ["rm *"] and perms[1]["status"] == "once"


def test_run_turn_reports_failure_and_interrupts_when_cancelled(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    calls: list = []
    _fake_events(monkeypatch, [{"type": "session.execution.failed",
                                "data": {"sessionID": "ses_1", "error": {"message": "model error"}}}], calls)
    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    result = asyncio.run(chat_server.run_turn(_server(tmp_path), "ses_1", "x", on_text=noop, on_reasoning=noop,
                                              on_tool=noop, on_permission=noop))
    assert result["status"] == "failed" and result["error"] == "model error"

    calls.clear()
    _fake_events(monkeypatch, ["WAIT"], calls)

    async def cancel_midway():
        task = asyncio.create_task(chat_server.run_turn(_server(tmp_path), "ses_1", "x", on_text=noop,
                                                        on_reasoning=noop, on_tool=noop, on_permission=noop))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_midway())
    assert ("POST", "/api/session/ses_1/interrupt", {}) in calls


def test_mode_file_and_idle_reaping(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    monkeypatch.setattr(chat_server, "_state_dir", lambda: tmp_path)
    server = _server(tmp_path)
    chat_server.set_mode(server, "ask")
    assert chat_server.get_mode(server) == "ask"
    with pytest.raises(chat_server.ChatServerError):
        chat_server.set_mode(server, "everything")
    stopped_units = []
    monkeypatch.setattr(chat_server, "_stop_unit", lambda unit: stopped_units.append(unit))
    server.config = str(tmp_path / "config-old")
    server.last_used = time.time() - chat_server.IDLE_SECONDS - 5
    chat_server._save(server)
    fresh = _server(tmp_path)
    fresh.key, fresh.unit, fresh.last_used, fresh.config = "def456", "u2", time.time(), str(tmp_path / "c2")
    chat_server._save(fresh)
    assert chat_server.reap_idle() == ["abc123"] and stopped_units == ["u"]
    assert chat_server.load("def456") is not None and chat_server.load("abc123") is None


def test_idle_reap_loop_stops_idle_servers_without_a_new_chat(monkeypatch):
    """最後に使ったサーバーも止める。前は次の会話を始めたとき（ensure）にだけ止めていたので、
    17.5 時間使われていない箱が host network のまま 21 時間動いていた（2026-11-21 実機）。"""
    from app.integrations.opencode import chat_server

    calls = []
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 2:
            raise asyncio.CancelledError

    def fake_reap():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("1 回の失敗で見張りを止めない")
        return ["abc123"]

    only_in(monkeypatch, chat_server, "asyncio", sleep=fake_sleep)
    monkeypatch.setattr(chat_server, "reap_idle", fake_reap)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(chat_server.idle_reap_loop())
    assert sleeps[0] == chat_server.REAP_INTERVAL_SECONDS and len(calls) == 2


# ---- チャット API ----

def test_code_mode_records_tools_and_permissions_and_answers_them(admin_client, monkeypatch, tmp_path):
    import app.workflows.chat_persist as cp
    from app.integrations.opencode import chat_server
    from app.models_mgmt import local_llm

    server = _server(tmp_path)
    replies = []

    async def fake_resolve(name="", path=""):
        return tmp_path

    async def fake_ensure(project, owner, *, conversation):
        server.owner = owner
        return server

    async def fake_exists(srv, sid):
        return False

    async def fake_create(srv, title):
        return "ses_new"

    async def fake_ready(url, **_kw):
        return None

    hold = asyncio.Event()

    async def fake_turn(srv, sid, text, *, on_text, on_reasoning, on_tool, on_permission, agent="build", on_status=None, **_kw):
        await on_tool({"id": "call_1", "name": "shell", "status": "running", "input": {"command": "rm -rf build"}, "output": ""})
        await on_permission({"id": "per_1", "action": "shell", "resources": ["rm -rf build"], "save": [],
                             "tool": "call_1", "status": "pending"})
        for _ in range(100):
            if replies:
                break
            await asyncio.sleep(0.05)
        await on_permission({"id": "per_1", "status": replies[0] if replies else "expired"})
        await on_tool({"id": "call_1", "name": "shell", "status": "completed", "input": {}, "output": "(no output)"})
        await on_text("片付けました。")
        return {"status": "succeeded", "error": ""}

    async def fake_reply(srv, sid, req, decision):
        assert (sid, req) == ("ses_new", "per_1")
        replies.append(decision)

    monkeypatch.setattr(chat_server, "resolve_project", fake_resolve)
    monkeypatch.setattr(chat_server, "ensure", fake_ensure)
    monkeypatch.setattr(chat_server, "session_exists", fake_exists)
    monkeypatch.setattr(chat_server, "create_session", fake_create)
    monkeypatch.setattr(chat_server, "run_turn", fake_turn)
    monkeypatch.setattr(chat_server, "reply_permission", fake_reply)
    monkeypatch.setattr(chat_server, "load", lambda key: server)
    monkeypatch.setattr(local_llm, "ensure_ready_by_base_url", fake_ready)
    chat_server.set_mode(server, "auto")

    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send",
                          json={"content": "build を片付けて", "mode": "code", "model": "test", "code_project": "demo"},
                          headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    aid = r.json()["assistant_message_id"]

    def assistant():
        msgs = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
        return next(m for m in msgs if m["id"] == aid)

    for _ in range(100):
        if any(p.get("status") == "pending" for p in assistant()["meta"].get("permissions", [])):
            break
        time.sleep(0.05)
    meta = assistant()["meta"]
    assert meta["opencode_session"] == "ses_new" and meta["permission_mode"] == "auto"
    assert meta["permissions"][0]["status"] == "pending" and meta["tools"][0]["status"] == "running"

    # 答えられない許可・他人の形は断る
    bad = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/opencode/permission",
                            json={"message_id": aid, "request_id": "per_x", "decision": "once"}, headers=CSRF_HEADERS)
    assert bad.status_code == 409
    wrong = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/opencode/permission",
                              json={"message_id": aid, "request_id": "per_1", "decision": "yes"}, headers=CSRF_HEADERS)
    assert wrong.status_code == 422
    ok = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/opencode/permission",
                           json={"message_id": aid, "request_id": "per_1", "decision": "once"}, headers=CSRF_HEADERS)
    assert ok.status_code == 204, ok.text

    for _ in range(100):
        if assistant()["status"] == "completed":
            break
        time.sleep(0.05)
    final = assistant()
    assert final["status"] == "completed" and final["content"] == "片付けました。"
    assert final["meta"]["permissions"][0]["status"] == "once" and final["meta"]["tools"][0]["status"] == "completed"
    assert replies == ["once"]


def test_permission_mode_api_saves_and_applies_to_running_servers(admin_client, monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    monkeypatch.setattr(chat_server, "_state_dir", lambda: tmp_path)
    mine = _server(tmp_path)
    mine.owner = 1
    chat_server._save(mine)
    other = _server(tmp_path)
    other.key, other.owner, other.permission_file = "zzz999", 999, str(tmp_path / "other.json")
    chat_server._save(other)
    chat_server.set_mode(mine, "auto")
    chat_server.set_mode(other, "auto")

    assert admin_client.get("/api/v1/chat/opencode/permission-mode").json()["mode"] in ("auto", "ask")
    bad = admin_client.put("/api/v1/chat/opencode/permission-mode", json={"mode": "yolo"}, headers=CSRF_HEADERS)
    assert bad.status_code == 422
    admin_id = admin_client.get("/api/v1/auth/me").json()["id"]
    mine.owner = admin_id
    chat_server._save(mine)
    r = admin_client.put("/api/v1/chat/opencode/permission-mode", json={"mode": "ask"}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["mode"] == "ask"
    assert admin_client.get("/api/v1/chat/opencode/permission-mode").json()["mode"] == "ask"
    # 設定は全体で 1 つ: 動いているすべてのサーバーに効く（他の利用者のものも。画面の表示と食い違わない）
    assert chat_server.get_mode(chat_server.load(mine.key)) == "ask"
    assert chat_server.get_mode(chat_server.load(other.key)) == "ask"
    admin_client.put("/api/v1/chat/opencode/permission-mode", json={"mode": "auto"}, headers=CSRF_HEADERS)


def test_run_turn_token_counts_follow_delta_text_length(monkeypatch, tmp_path):
    """目的: 進捗の gen_tokens・tok_per_sec が delta の「回数」ではなく文字数の見積もりに従うことを守る。
    根拠: 2026-11-27 利用者「7 秒・7.5 tok/s・599 tok と出る（599÷7≒85 のはず）」。1 回の delta に
    複数のトークンが入るのに回数を数えていた。見積もりは ASCII 4 文字で 1、それ以外（日本語）は 1 文字で 1。"""
    from app.integrations.opencode import chat_server

    sid = "ses_1"
    # 599 文字の日本語（599）+ 40 文字の ASCII（10）= 見積もり 609。回数を数えると 2 になっていた
    sequence = [
        {"type": "session.reasoning.delta", "data": {"sessionID": sid, "delta": "こ" * 599}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "x" * 40}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    statuses = []

    async def collect(item):
        statuses.append(dict(item))

    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop,
                                     on_tool=noop, on_permission=noop, on_status=collect))
    assert statuses, "進捗が 1 つも届きませんでした"
    last = statuses[-1]
    assert last["gen_tokens"] == 609, last                      # 回数 (2) ではなく文字数の見積もり
    assert abs(last["tok_per_sec"] - 609 / 4) < 0.1, last       # 直近 4 秒の合計 ÷ 4（全部同じ窓の中）


def test_run_turn_corrects_token_total_with_step_usage(monkeypatch, tmp_path):
    """目的: step の完了イベントに使用量（tokens.output・reasoning）があるとき、見積もりの合計を実測で
    正すことを守る（二重に数えない・step の後の分は見積もりを続ける）。
    根拠: 2026-11-27 利用者の依頼。使用量は OpenCode v2.4.2 本体で session.step.ended の schema を確認した。"""
    from app.integrations.opencode import chat_server

    sid = "ses_1"
    sequence = [
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "a" * 40}},   # 見積もり 10
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "あ" * 10}},   # 見積もり 10
        {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "t1", "name": "shell"}},
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": []}},
        # この step の実測: 123 + 4 = 127（それまでの見積もり 20 の代わり）
        {"type": "session.step.ended", "data": {"sessionID": sid, "tokens": {"output": 123, "reasoning": 4}}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "b" * 8}},     # +2（step の後の分）
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    statuses = []

    async def collect(item):
        statuses.append(dict(item))

    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop,
                                     on_tool=noop, on_permission=noop, on_status=collect))
    gens = [s["gen_tokens"] for s in statuses]
    # 使用量が届いた時点で見積もり (20) は捨てられ、実測 127 に置き換わる
    assert 127 in gens, gens
    # step の後に来た delta の分だけ足し、以降は 127 + 2
    assert gens[-1] == 129, gens
    assert 20 not in gens[gens.index(127):], gens               # 正された後は見積もりに戻らない
    last = statuses[-1]
    # tok/s は見積もりの窓のまま（この step の delta 10 + 10 + 2 = 22 ÷ 4）
    assert abs(last["tok_per_sec"] - 22 / 4) < 0.1, last


def test_run_turn_reports_context_usage_from_step_events(monkeypatch, tmp_path):
    """目的: OpenCode の会話でも進捗にコンテキストの使用量（prompt_tokens・context_max）が乗ることを守る。
    画面は統計の行の右端に「使っている量/全体」（5K/20K）を出す（2026-11-27 依頼）。
    prompt_tokens は step の完了の使用量（input＋cache の読み書き）の直近の値、context_max は provider が
    OpenCode へ渡す limit.context と同じ式（分からなければ None = 送らない）。"""
    from app.integrations.opencode import chat_server, provider

    (tmp_path / "opencode.json").write_text(json.dumps({"model": "controldeck/auto"}))
    monkeypatch.setitem(chat_server._session_models, (_server(tmp_path).key, "ses_1"), "controldeck/cloud:openrouter/org/m")
    monkeypatch.setattr(provider, "model_context_window", lambda model: 20000 if model == "cloud:openrouter/org/m" else None)
    sid = "ses_1"
    sequence = [
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "x" * 40}},
        # この step の使用量: 入力 4600 + cache 読み 300・書き 100、生成 99 + 1
        {"type": "session.step.ended", "data": {"sessionID": sid,
            "tokens": {"input": 4600, "output": 99, "reasoning": 1, "cache": {"read": 300, "write": 100}}}},
        {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "t1", "name": "shell"}},
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": []}},
        # 次の step（失敗の step でも使用量は届く）: 入力 5100
        {"type": "session.step.failed", "data": {"sessionID": sid, "error": {"message": "rate limit"},
                                                 "tokens": {"input": 5100, "output": 0}}},
        # その後の生成: 見積もり 2（used_tokens は直近 step の入力＋その後の分。累積 gen_tokens は足さない）
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "y" * 8}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    statuses = []

    async def collect(item):
        statuses.append(dict(item))

    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop,
                                     on_tool=noop, on_permission=noop, on_status=collect))
    assert statuses, "進捗が 1 つも届きませんでした"
    # 窓の大きさは最初から乗る。入力の分は step の完了から（それまでは None = 嘘の分子を出さない）
    assert all(s["context_max"] == 20000 for s in statuses), statuses
    first = next(s for s in statuses if s["phase"] == "answer")
    assert first["prompt_tokens"] is None
    stepped = next(s for s in statuses if s["gen_tokens"] == 100)      # 99 + 1 の実測に置き換わった所
    assert stepped["prompt_tokens"] == 5000                            # 4600 + 300 + 100
    assert stepped["used_tokens"] == 5100                              # 直近 step の入力 5000 と出力 100
    # 失敗の step でも使用量は届き、直近の値として出る
    assert any(s["prompt_tokens"] == 5100 for s in statuses), statuses
    last = statuses[-1]
    # used_tokens は直近 step の入力（5100）＋その後の見積もり（2）。全 step の累積 gen_tokens（102）を
    # 足すと前の step の出力が直近 step の入力に既に入っていて二重になるので、別の値として送る
    assert last["prompt_tokens"] == 5100 and last["context_max"] == 20000
    assert last["gen_tokens"] == 102 and last["used_tokens"] == 5102, last


def test_run_turn_uses_the_context_max_the_caller_passes(monkeypatch, tmp_path):
    """目的: チェーンでモデルを切り替えた後、呼び出し元（chat_persist）が渡した窓の大きさが使われること。
    根拠: 2026-11-28 のレビューで、run_turn の中で context_max を None に書き直していて、渡した値が
    捨てられ、切り替える前のモデルの窓（20000）が出ていた。"""
    from app.integrations.opencode import chat_server, provider

    (tmp_path / "opencode.json").write_text(json.dumps({"model": "controldeck/auto"}))
    monkeypatch.setattr(provider, "model_context_window", lambda model: 20000)
    sid = "ses_1"
    sequence = [
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "x" * 40}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    _fake_events(monkeypatch, sequence, [])
    statuses = []

    async def collect(item):
        statuses.append(dict(item))

    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop,
                                     on_tool=noop, on_permission=noop, on_status=collect, context_max=128000))
    assert statuses and all(s["context_max"] == 128000 for s in statuses), statuses


def test_run_turn_passes_child_permissions_and_survives_a_reconnect(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    sid = "ses_1"
    sequence = [
        {"type": "session.created", "data": {"id": "ses_child", "parentID": sid}},
        {"type": "permission.asked", "data": {"id": "per_c", "sessionID": "ses_child", "action": "shell",
                                               "resources": ["rm x"], "save": [], "source": {}}},
        {"type": "permission.asked", "data": {"id": "per_other", "sessionID": "ses_unrelated", "action": "shell",
                                               "resources": ["rm y"], "save": [], "source": {}}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    perms = []

    async def on_permission(item):
        perms.append(dict(item))

    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    result = asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop,
                                              on_tool=noop, on_permission=on_permission))
    assert result["status"] == "succeeded"
    assert [p["id"] for p in perms] == ["per_c"]                      # 関係ないセッションの許可は出さない
    assert perms[0]["sessionID"] == "ses_child" and perms[0]["child"] is True


def test_running_servers_are_not_reaped(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    monkeypatch.setattr(chat_server, "_state_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_server, "_stop_unit", lambda unit: None)
    server = _server(tmp_path)
    server.last_used = time.time() - chat_server.IDLE_SECONDS - 5
    chat_server._save(server)
    chat_server._active[server.key] = 1
    try:
        assert chat_server.reap_idle() == []          # 発言を処理中のサーバーは止めない
    finally:
        chat_server._active.pop(server.key, None)
    assert chat_server.reap_idle() == [server.key]


def test_code_mode_rejects_a_second_message_while_working_and_never_stays_generating(admin_client, monkeypatch, tmp_path):
    import app.workflows.chat_persist as cp
    from app.integrations.opencode import chat_server
    from app.models_mgmt import local_llm

    async def boom(name="", path=""):
        raise KeyError("unexpected")

    async def fake_ready(url, **_kw):
        return None

    monkeypatch.setattr(chat_server, "resolve_project", boom)
    monkeypatch.setattr(local_llm, "ensure_ready_by_base_url", fake_ready)
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send",
                          json={"content": "x", "mode": "code", "model": "t", "code_project": "demo"}, headers=CSRF_HEADERS)
    aid = r.json()["assistant_message_id"]
    for _ in range(100):
        msgs = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
        status = next(m for m in msgs if m["id"] == aid)["status"]
        if status != "generating":
            break
        time.sleep(0.05)
    assert status == "failed"                         # 想定外の例外でも「生成中」のまま残らない

    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    with SessionLocal() as db:
        job_id = db.get(ChatMessage, aid).job_id
    for _ in range(200):                              # Job は最後に「生成中」の残りを締める。終わる前に書き戻すと、それが直してしまう
        if not chat_persist._job_alive(job_id):
            break
        time.sleep(0.05)
    assert job_id and not chat_persist._job_alive(job_id)
    with SessionLocal() as db:                        # 作業中の発言があれば、次は 409
        db.get(ChatMessage, aid).status = "generating"
        db.commit()

    monkeypatch.setattr(chat_persist, "_job_alive", lambda _job_id: True)   # 動いている Job がある発言は断る
    second = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send",
                               json={"content": "y", "mode": "code", "model": "t", "code_project": "demo"},
                               headers=CSRF_HEADERS)
    assert second.status_code == 409


def test_japanese_project_directory_is_sent_url_encoded(tmp_path):
    """日本語のプロジェクト名でも、ヘッダーを送れる（ASCII だけ）。OpenCode は decodeURIComponent で戻す。
    根拠: 2026-11-17 プロジェクト「コンバータシム」で OpenCode が UnicodeEncodeError になり、回答を作れなかった。"""
    from urllib.parse import unquote

    from app.integrations.opencode import chat_server

    project = "/data1tb/CodeDEV/コンバータシム"
    server = chat_server.Server(key="abc123", port=1, password="p", unit="u", config=str(tmp_path),
                                project=project, permission_file=str(tmp_path / "perm.json"),
                                started_at=0.0, last_used=0.0)
    value = server.headers()["x-opencode-directory"]
    value.encode("ascii")
    assert unquote(value) == project
    assert chat_server.Server(key="a", port=1, password="p", unit="u", config="c", project="/data1tb/CodeDEV/my-app",
                              permission_file="p", started_at=0.0, last_used=0.0).headers()["x-opencode-directory"] \
        == "/data1tb/CodeDEV/my-app"


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_plan_agent_changes_nothing_even_in_auto_mode(tmp_path):
    """プラン（plan エージェント）では何も変えない。2026-11-18 利用者「プランの際はビルドモードではないことが明確に」。
    レビュー指摘（同日）: 規則で allow に決まったもの（ビルドで「いつも許可」）・子のエージェント・書ける読むだけ風の
    コマンド（fd -x・uniq IN OUT・rg --pre）も止める。確認モード・箱の外では読むだけのコマンドも確認する。
    エージェント名が無くても、ControlDeck が書いたプランのセッション一覧で判断する。"""
    results = {}
    for mode in ("auto", "ask"):
        mode_file = tmp_path / f"{mode}.json"
        mode_file.write_text(json.dumps({"mode": mode, "plan_sessions": ["ses_plan"]}))
        script = f"""
          import plugin from {json.dumps((PLUGIN / "index.mjs").as_uri())};
          const hooks = {{}};
          await plugin.setup({{ permission: {{ hook: async (name, fn) => {{ hooks[name] = fn; }} }} }});
          const out = {{}};
          const cases = [["edit", ["a.py"], "ask"], ["write", ["b.py"], "allow"], ["shell", ["ls -la"], "ask"],
                         ["shell", ["ls -la x 2>/dev/null | head -5; echo done"], "ask"], ["shell", ["node --version 2>&1"], "ask"],
                         ["shell", ["git -C /p status --short 2>&1 | head"], "ask"], ["shell", ["ls > out.txt"], "ask"], ["shell", ["ls >&out.txt"], "ask"], ["shell", ["echo x 1<>f.txt"], "ask"],
                         ["shell", ["cat a & npm run build"], "ask"], ["shell", ["git remote -v add x http://e"], "ask"],
                         ["shell", ["cat a 2>/dev/nullx"], "ask"], ["shell", ["node x.js"], "ask"],
                         ["shell", ["git status && git diff"], "ask"], ["shell", ["rg foo | head"], "ask"], ["shell", ["grep -n -C 3 foo a.py"], "ask"],
                         ["shell", ["npm run build"], "ask"], ["shell", ["git commit -m x"], "ask"], ["shell", ["mkdir x"], "ask"],
                         ["shell", ["python -m pytest -q"], "ask"], ["shell", ["rm -rf build"], "allow"],
                         ["shell", ["fd . -x touch {{}}"], "ask"], ["shell", ["uniq a.txt src/app.py"], "ask"],
                         ["shell", ["rg --pre ./x.sh foo"], "ask"], ["subagent", ["developer"], "allow"],
                         ["execute", ["sculpt"], "allow"], ["webfetch", ["https://x"], "ask"], ["shell", ["systemctl stop x"], "deny"]];
          for (const [action, resources, effect] of cases) {{
            const event = {{ action, resources, effect, agent: "plan", sessionID: "ses_x" }};
            hooks.evaluate(event);
            out[action + ":" + resources[0]] = event.effect;
          }}
          // エージェント名が無くても、プランのセッション一覧で止める
          const bySession = {{ action: "edit", resources: ["a.py"], effect: "allow", sessionID: "ses_plan" }};
          hooks.evaluate(bySession);
          out.bySession = bySession.effect;
          const build = {{ action: "edit", resources: ["a.py"], effect: "ask", agent: "build", sessionID: "ses_b" }};
          hooks.evaluate(build);
          out.build = build.effect;
          console.log(JSON.stringify(out));
        """
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script], capture_output=True, text=True,
                                env={"CONTROLDECK_PERMISSION_FILE": str(mode_file), "PATH": "/usr/bin:/bin"},
                                timeout=30, check=True)
        results[mode] = json.loads(result.stdout)
    for mode, out in results.items():
        assert out["edit:a.py"] == "deny" and out["write:b.py"] == "deny", mode       # allow で決まった書き込みも止める
        for change in ("npm run build", "git commit -m x", "mkdir x", "python -m pytest -q", "rm -rf build",
                       "fd . -x touch {}", "uniq a.txt src/app.py", "rg --pre ./x.sh foo",
                       "ls > out.txt", "cat a 2>/dev/nullx", "node x.js", "ls >&out.txt", "echo x 1<>f.txt",
                       "cat a & npm run build", "git remote -v add x http://e"):
            assert out[f"shell:{change}"] == "deny", (mode, change)
        assert out["subagent:developer"] == "deny", mode
        assert out["execute:sculpt"] == "ask", mode
        assert out["shell:systemctl stop x"] == "deny", mode                            # 禁止は緩めない
        assert out["bySession"] == "deny", mode
    # 調べて計画するので、Auto の箱の中では Web を読める（確認モードは確認する）
    assert results["auto"]["webfetch:https://x"] == "allow" and results["ask"]["webfetch:https://x"] == "ask"
    # 2026-11-18 本番: 出力を捨てるだけの形が「変更」扱いで止まっていた
    for read in ("ls -la", "rg foo | head", "grep -n -C 3 foo a.py", "ls -la x 2>/dev/null | head -5; echo done",
                 "node --version 2>&1", "git -C /p status --short 2>&1 | head", "git status && git diff"):
        assert results["auto"][f"shell:{read}"] == "allow", read
        assert results["ask"][f"shell:{read}"] == "ask", read                          # 確認モードでは緩めない
    assert results["auto"]["build"] == "allow" and results["ask"]["build"] == "ask"


def test_run_turn_switches_to_the_plan_agent(monkeypatch, tmp_path):
    from app.integrations.opencode import chat_server

    sid = "ses_p"
    calls: list = []
    _fake_events(monkeypatch, [{"type": "session.execution.succeeded", "data": {"sessionID": sid}}], calls)

    async def noop(_):
        return None

    result = asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "計画して", on_text=noop, on_reasoning=noop,
                                              on_tool=noop, on_permission=noop, agent="plan"))
    assert result["status"] == "succeeded"
    assert calls[0] == ("POST", f"/api/session/{sid}/agent", {"agent": "plan"})
    # 権限プラグインへ、このセッションがプランだと知らせる（エージェント名が無くても止められるように）
    assert json.loads(Path(_server(tmp_path).permission_file).read_text())["plan_sessions"] == [sid]


def test_switch_agent_is_checked_by_reading_the_session_back(monkeypatch, tmp_path):
    """v2 は知らない名前でも 204 を返す（実測）。読み直して切り替わっていなければ止める（レビュー指摘）。"""
    from app.integrations.opencode import chat_server

    async def fake_call(server, method, path, body=None):
        return {"agent": "build"} if method == "GET" else {}

    monkeypatch.setattr(chat_server, "_call", fake_call)
    import pytest as _pytest
    with _pytest.raises(chat_server.ChatServerError):
        asyncio.run(chat_server.switch_agent(_server(tmp_path), "ses_1", "plan"))
    asyncio.run(chat_server.switch_agent(_server(tmp_path), "ses_1", "build"))
    with _pytest.raises(chat_server.ChatServerError):
        asyncio.run(chat_server.switch_agent(_server(tmp_path), "ses_1", "yolo"))


def test_run_turn_waits_for_a_background_subagent_and_keeps_the_follow_up(monkeypatch, tmp_path):
    """裏のレビュー: 親のターンが一度終わっても聞き続け、子が終わった後の親の続き（結果）を受け取る（2026-11-18 本番）。"""
    from app.integrations.opencode import chat_server

    sid, child = "ses_parent", "ses_child1"
    sequence = [
        {"type": "session.execution.started", "data": {"sessionID": sid}},
        {"type": "session.created", "data": {"id": child, "parentID": sid}},
        {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "c1", "name": "subagent"}},
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "c1", "content": [
            {"type": "text", "text": f"The subagent is working in the background (sessionID: {child}). You will receive"}]}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "レビューを依頼しました。"}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
        {"type": "session.execution.succeeded", "data": {"sessionID": child}},
        {"type": "session.execution.started", "data": {"sessionID": sid}},
        {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "レビュー結果: 問題なし"}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]
    calls: list = []
    _fake_events(monkeypatch, sequence, calls)
    text, tools, states = [], [], []

    async def keep(target, item):
        target.append(json.loads(json.dumps(item)) if isinstance(item, dict) else item)

    async def noop(_):
        return None

    result = asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "レビューして", on_text=lambda d: keep(text, d),
                                              on_reasoning=noop, on_tool=lambda t: keep(tools, t), on_permission=noop,
                                              on_status=lambda s: keep(states, s)))
    assert result["status"] == "succeeded"
    assert "".join(text) == "レビューを依頼しました。\n\nレビュー結果: 問題なし"
    assert tools[-1]["status"] == "completed" and tools[-1]["ended_at"] >= tools[-1]["started_at"]
    assert "background" in [s["phase"] for s in states] or any("裏のエージェント" in s["detail"] for s in states)


@pytest.mark.parametrize("error,shown", [
    ({"type": "api", "message": "モデル gemma を載せられませんでした: メモリーが足りません（空き 10.7 GiB・必要 15.5 GiB）\n詳細"},
     "メモリーが足りません（空き 10.7 GiB・必要 15.5 GiB）（再試行を待っています）"),
    ({"message": "Too Many Requests"}, "Too Many Requests（再試行を待っています）"),
    ({"message": "  "}, "再試行を待っています"), (None, "再試行を待っています"), ("壊れた形", "再試行を待っています")])
def test_a_retry_says_why(monkeypatch, tmp_path, error, shown):
    """目的: OpenCode がやり直しを待つ間、その理由を待ちの行に出す。
    根拠: 2026-12-28 Mac の予行で、メモリー不足のとき 5 分たっても「再試行待ち」としか分からなかった。"""
    from app.integrations.opencode import chat_server

    sid, states = "ses_parent", []
    _fake_events(monkeypatch, [
        {"type": "session.execution.started", "data": {"sessionID": sid}},
        {"type": "session.retry.scheduled", "data": {"sessionID": sid, "attempt": 1, "at": 0, "error": error}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}}], [])

    async def keep(state):
        states.append(state)

    async def noop(_):
        return None

    asyncio.run(chat_server.run_turn(_server(tmp_path), sid, "直して", on_text=noop, on_reasoning=noop, on_tool=noop,
                                     on_permission=noop, on_status=keep))
    assert [state["detail"] for state in states if state["phase"] == "retry"] == [shown]


def _background_case(sequence_tail, monkeypatch, tmp_path, active=None):
    from app.integrations.opencode import chat_server

    sid, child = "ses_parent", "ses_child1"
    head = [{"type": "session.execution.started", "data": {"sessionID": sid}},
            {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "c1", "name": "subagent"}},
            {"type": "session.tool.success", "data": {"sessionID": sid, "id": "c1", "content": [
                {"type": "text", "text": f"working in the background (sessionID: {child})."}]}}]
    calls: list = []
    _fake_events(monkeypatch, head + sequence_tail(sid, child), calls)
    monkeypatch.setattr(chat_server, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(chat_server, "BACKGROUND_CHECK_SECONDS", 0.0)
    text, tools = [], []

    async def keep(target, item):
        target.append(json.loads(json.dumps(item)) if isinstance(item, dict) else item)

    async def noop(_):
        return None

    result = asyncio.run(asyncio.wait_for(chat_server.run_turn(
        _server(tmp_path), sid, "x", on_text=lambda d: keep(text, d), on_reasoning=noop,
        on_tool=lambda t: keep(tools, t), on_permission=noop), 5))
    return result, "".join(text), tools, calls


def test_the_follow_up_window_starts_when_the_parent_turn_ends(monkeypatch, tmp_path):
    """子が先に終わり親がその後も動いていても、親の終わりから続きを待つ（レビュー指摘）。"""
    def tail(sid, child):
        return [{"type": "session.execution.succeeded", "data": {"sessionID": child}},
                {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "途中"}},
                {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
                {"type": "session.execution.started", "data": {"sessionID": sid}},
                {"type": "session.text.delta", "data": {"sessionID": sid, "delta": "結果"}},
                {"type": "session.execution.succeeded", "data": {"sessionID": sid}}]
    result, text, _, _ = _background_case(tail, monkeypatch, tmp_path)
    assert result["status"] == "succeeded" and text == "途中\n\n結果"


def test_a_failed_parent_stops_background_children(monkeypatch, tmp_path):
    def tail(sid, child):
        return [{"type": "session.execution.failed", "data": {"sessionID": sid, "error": {"message": "x"}}}]
    result, _, tools, calls = _background_case(tail, monkeypatch, tmp_path)
    assert result["status"] == "failed" and tools[-1]["status"] == "failed"
    assert ("POST", "/api/session/ses_child1/interrupt", {}) in calls


def test_switching_agent_also_switches_the_session_model_to_the_role(monkeypatch, tmp_path):
    """役割ごとのモデル: プランへ切り替えたら計画のモデル、ビルドへ戻したら開発のモデルへ、セッションのモデルも切り替える。

    根拠（2026-11-22 Opus の実測）: OpenCode v2 は主のエージェントを切り替えても、設定の agents.plan.model を使わず、
    セッションのモデルのまま答えた。子エージェント（reviewer）は設定のモデルが効いた。"""
    from app.integrations.opencode import chat_server

    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode" / "opencode.json").write_text(json.dumps({
        "model": "controldeck/qwen-flash-next",
        "agents": {"plan": {"model": "opencode-go/glm-5.3"}, "build": {}}}), encoding="utf-8")
    calls: list = []
    current = {"agent": "build"}

    async def fake_call2(server, method, path, body=None):
        calls.append((method, path, body))
        if method == "POST" and path.endswith("/agent"):
            current["agent"] = body["agent"]
        return dict(current) if method == "GET" else {}

    monkeypatch.setattr(chat_server, "_call", fake_call2)
    chat_server._session_agents.clear()
    asyncio.run(chat_server.switch_agent(_server(tmp_path), "ses_r", "plan"))
    asyncio.run(chat_server.switch_agent(_server(tmp_path), "ses_r", "build"))
    models = [body["model"] for method, path, body in calls if path.endswith("/model")]
    assert models == [{"providerID": "opencode-go", "id": "glm-5.3"},
                      {"providerID": "controldeck", "id": "qwen-flash-next"}]


def test_child_activity_is_stamped_on_the_running_task_row_at_most_every_ten_seconds():
    """目的: 裏の子エージェントが動いている印（最後に動いた時刻）を道具の行に載せ、送りすぎない。
    根拠: 2026-11-23 利用者の通し。子が 1 時間近く動いても画面から動いているか分からなかった（U5）。"""
    from app.integrations.opencode.chat_server import CHILD_TOUCH_SECONDS, child_activity

    tool = {"status": "running"}
    assert child_activity(tool, 100.0) and tool["last_active_at"] == 100.0
    assert not child_activity(tool, 100.0 + CHILD_TOUCH_SECONDS - 1) and tool["last_active_at"] == 100.0
    assert child_activity(tool, 100.0 + CHILD_TOUCH_SECONDS) and tool["last_active_at"] == 110.0
    assert not child_activity({"status": "completed"}, 1.0) and not child_activity(None, 1.0)


def test_a_subagent_row_gets_the_role_model_and_the_childs_last_activity(monkeypatch, tmp_path):
    """目的: task の道具の行に、係のモデル（設定の agents.<係>.model）と子の最後に動いた時刻が付く。
    根拠: U5。係・モデル・動きが見えず、遅いローカルの子を待ち続けた（2026-11-23）。"""
    from app.integrations.opencode import chat_server

    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode" / "opencode.json").write_text(json.dumps({
        "model": "controldeck/main", "agents": {"reviewer": {"model": "controldeck/slow-local"}}}), encoding="utf-8")

    def tail(sid, child):
        return [{"type": "session.text.delta", "data": {"sessionID": child, "delta": "子の出力"}},
                {"type": "session.execution.succeeded", "data": {"sessionID": child}},
                {"type": "session.execution.succeeded", "data": {"sessionID": sid}}]
    sid, child = "ses_parent", "ses_child1"
    head = [{"type": "session.execution.started", "data": {"sessionID": sid}},
            {"type": "session.created", "data": {"id": child, "parentID": sid}},
            {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "c1", "name": "subagent"}},
            {"type": "session.tool.called", "data": {"sessionID": sid, "id": "c1", "input": {"subagent_type": "reviewer"}}},
            {"type": "session.tool.success", "data": {"sessionID": sid, "id": "c1", "content": [
                {"type": "text", "text": f"working in the background (sessionID: {child})."}]}}]
    calls: list = []
    _fake_events(monkeypatch, head + tail(sid, child), calls)
    monkeypatch.setattr(chat_server, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(chat_server, "BACKGROUND_CHECK_SECONDS", 0.0)
    tools: list = []

    async def noop(_):
        return None

    async def keep(item):
        tools.append(json.loads(json.dumps(item)))

    asyncio.run(asyncio.wait_for(chat_server.run_turn(
        _server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop, on_tool=keep, on_permission=noop), 5))
    assert tools[-1]["model"] == "controldeck/slow-local"
    assert any(t.get("last_active_at") for t in tools)


@pytest.mark.parametrize("moves", [True, False])
def test_a_refused_child_loses_the_note_and_shows_where_it_ran(monkeypatch, tmp_path, moves):
    """目的: 断られている時に起こした子が動いたら、次の確かめ（15 秒おき・静かな時だけ）を待たず、カードを実際に動いた機械に直す。
    終わった子には、動きを見ていなくても「いまは動かせません」を残さない。根拠: 2027-01-02 の評価（完了した子のカードに文が残った）。"""
    from app.integrations.opencode import chat_server, child_models
    from app.models_mgmt import node_router, usage_placement

    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode" / "opencode.json").write_text(json.dumps({
        "model": "controldeck/main", "agents": {"reviewer": {"model": "controldeck/main"}}}), encoding="utf-8")
    monkeypatch.setattr(usage_placement, "wants_nodes", lambda usage: usage == "subagent")
    monkeypatch.setattr(node_router, "_answers", {})
    monkeypatch.setattr(chat_server, "child_card_info", lambda *_a, **_k: {"machine": "", "external": False, "note": child_models.REFUSED + "ゲーム中"})
    sid, child = "ses_parent", "ses_child1"
    events = [{"type": "session.execution.started", "data": {"sessionID": sid}},
              {"type": "session.created", "data": {"id": child, "parentID": sid}},
              {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "c1", "name": "subagent"}},
              {"type": "session.tool.called", "data": {"sessionID": sid, "id": "c1", "input": {"agent": "reviewer"}}},
              {"type": "session.tool.success", "data": {"sessionID": sid, "id": "c1", "content": [
                  {"type": "text", "text": f"working in the background (sessionID: {child})."}]}},
              *([{"type": "session.text.delta", "data": {"sessionID": child, "delta": "子の出力"}}] if moves else []),
              {"type": "session.execution.succeeded", "data": {"sessionID": child}},
              {"type": "session.execution.succeeded", "data": {"sessionID": sid}}]
    _fake_events(monkeypatch, events, [])
    monkeypatch.setattr(chat_server, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(chat_server, "BACKGROUND_CHECK_SECONDS", 0.0)
    rows: list = []
    saved: dict = {}          # 保存と画面は、届いた行を前の行へ上書きで混ぜる

    async def noop(_):
        return None

    async def keep(item):
        saved.update(json.loads(json.dumps(item)))
        rows.append(dict(saved))
        if moves and item.get("model") and not node_router._answers:  # noqa: SLF001
            node_router.note_answer("subagent", "main", "local", "main")

    asyncio.run(asyncio.wait_for(chat_server.run_turn(
        _server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop, on_tool=keep, on_permission=noop), 5))
    assert any(str(row.get("note") or "").startswith(child_models.REFUSED) for row in rows)
    if moves:
        assert any(row["status"] == "running" and row.get("machine") == "この PC" and not row["note"] for row in rows)
    assert saved["status"] == "completed" and not saved["note"] and bool(saved.get("machine")) == moves


def test_background_subagent_row_never_flips_to_completed_and_never_loses_last_active(monkeypatch, tmp_path):
    """目的: 裏で動く子の task の行は、親の部分が成功で返っても一度も completed を流さず（running のまま）、
    「最後に動いた」は裏で動き出した時点で入り、後から戻らない。子が終わって初めて completed。
    根拠: 2026-12-19 利用者のスマホで「N 分動きがありません［止める］」が出たり消えたりした。"""
    from app.integrations.opencode import chat_server

    sid, child = "ses_parent", "ses_child1"
    events = [{"type": "session.execution.started", "data": {"sessionID": sid}},
              {"type": "session.created", "data": {"id": child, "parentID": sid}},
              {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "c1", "name": "subagent"}},
              {"type": "session.tool.called", "data": {"sessionID": sid, "id": "c1", "input": {"subagent_type": "reviewer"}}},
              {"type": "session.tool.success", "data": {"sessionID": sid, "id": "c1", "content": [
                  {"type": "text", "text": f"working in the background (sessionID: {child})."}]}},
              {"type": "session.text.delta", "data": {"sessionID": child, "delta": "a"}},
              {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
              {"type": "session.execution.succeeded", "data": {"sessionID": child}}]
    _fake_events(monkeypatch, events, [])
    monkeypatch.setattr(chat_server, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(chat_server, "BACKGROUND_CHECK_SECONDS", 0.0)
    seen: list = []

    async def noop(_):
        return None

    async def keep(item):
        seen.append(json.loads(json.dumps(item)))

    asyncio.run(asyncio.wait_for(chat_server.run_turn(
        _server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop, on_tool=keep, on_permission=noop), 5))
    rows = [t for t in seen if t["id"] == "c1"]
    final = next(i for i, t in enumerate(rows) if t["status"] == "completed")
    assert all(t["status"] == "running" for t in rows[:final])      # 完了より前は一度も completed が出ない
    assert rows[final] is rows[-1] or all(t["status"] == "completed" for t in rows[final:])   # 戻らない
    with_active = [t["last_active_at"] for t in rows if t.get("last_active_at")]
    assert with_active and with_active == sorted(with_active)      # 入ったら単調増加
    background_start = next(t for t in rows if "background" in t.get("output", ""))
    assert background_start.get("last_active_at")                  # 裏で動き出した時点で入っている


def test_child_activity_never_moves_last_active_backwards():
    """目的: 古い時刻で last_active_at を戻さない。根拠: 同上（2026-12-19）。"""
    from app.integrations.opencode.chat_server import child_activity

    tool = {"status": "running", "last_active_at": 500.0}
    child_activity(tool, 100.0)
    assert tool["last_active_at"] == 500.0


def test_stale_server_is_rebuilt_only_when_idle(monkeypatch):
    """目的: 本体が更新された後の古い会話の OpenCode のサーバーは、生成中の回が無ければ次の回の始めに作り直す
    （道具の一覧が古い）。生成中の回があれば、その回を切らないよう使い回す。版が読めなければ判定しない。
    根拠: 2026-11-29 の本番の評価で、v0.208 で足した nexarch_team_control が前から常駐していたサーバーに見えず、
    アシスタントがチームを止められなかった。"""
    from app.integrations.opencode import chat_server

    server = chat_server.Server(key="abcdef012345", port=1, password="x", unit="u", config="c", project="p",
                                permission_file="f", started_at=0, last_used=0, app_version="old")
    monkeypatch.setattr(chat_server, "app_version", lambda: "new")
    assert chat_server.stale(server)
    server.app_version = "new"
    assert not chat_server.stale(server)
    monkeypatch.setattr(chat_server, "app_version", lambda: "")
    server.app_version = "old"
    assert not chat_server.stale(server)          # 版が読めなければ作り直さない


def test_stale_server_with_active_turn_or_recent_use_is_not_rebuilt(monkeypatch):
    """目的: 回の途中（_active）・使った直後の古い版のサーバーは、版の違いだけでは作り直さない。
    根拠: 2026-12-19〜20 本番。回の途中・始まる直前に作り直すと Job ごと消えて発言が generating のまま残った。"""
    import time
    from app.integrations.opencode import chat_server

    monkeypatch.setattr(chat_server, "_active", {"abcdef012345": 1})
    assert chat_server._busy("abcdef012345")  # noqa: SLF001
    monkeypatch.setattr(chat_server, "_active", {})
    assert chat_server.RECENT_USE_SECONDS > 0
    server = chat_server.Server(key="abcdef012345", port=1, password="x", unit="u", config="c", project="p",
                                permission_file="f", started_at=0, last_used=time.time(), app_version="old")
    assert time.time() - server.last_used <= chat_server.RECENT_USE_SECONDS


# ---- 子エージェントの動き（親の Task の行の child） ----

def _child_events(sid, child, extra):
    return ([{"type": "session.execution.started", "data": {"sessionID": sid}},
             {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "t1", "name": "subagent"}},
             {"type": "session.tool.called", "data": {"sessionID": sid, "id": "t1", "input": {"subagent_type": "reviewer"}}},
             {"type": "session.created", "data": {"id": child, "parentID": sid}}] + extra)


def _run_collect(monkeypatch, tmp_path, sid, events):
    from app.integrations.opencode import chat_server

    _fake_events(monkeypatch, events, [])
    monkeypatch.setattr(chat_server, "FOLLOW_UP_SECONDS", 0.2)
    monkeypatch.setattr(chat_server, "BACKGROUND_CHECK_SECONDS", 0.0)
    seen: list = []

    async def noop(_):
        return None

    async def keep(item):
        seen.append(json.loads(json.dumps(item)))

    asyncio.run(asyncio.wait_for(chat_server.run_turn(
        _server(tmp_path), sid, "x", on_text=noop, on_reasoning=noop, on_tool=keep, on_permission=noop), 5))
    return [t for t in seen if t["id"] == "t1"]


def test_sync_subagent_tools_text_and_todos_land_in_the_parent_task_child(monkeypatch, tmp_path):
    """目的: 親を待たせる子（同期の Task）の道具・文章・todo が、親の Task の行の child に入る。孫は 1 行。
    思考の本文は出さない（印だけ）。終わった子の動いたままの道具は閉じる。
    根拠: 2026-12-20 利用者「なんで AI アシスタントのレビュー状況が出ないの？」"""
    sid, child = "ses_p", "ses_c"
    events = _child_events(sid, child, [
        {"type": "session.reasoning.delta", "data": {"sessionID": child, "delta": "秘密の思考"}},
        {"type": "session.tool.input.started", "data": {"sessionID": child, "id": "c1", "name": "read"}},
        {"type": "session.tool.called", "data": {"sessionID": child, "id": "c1", "input": {"filePath": "/a/b.py"}}},
        {"type": "session.tool.success", "data": {"sessionID": child, "id": "c1", "content": [{"type": "text", "text": "本文は持たない"}]}},
        {"type": "session.tool.input.started", "data": {"sessionID": child, "id": "c2", "name": "todowrite"}},
        {"type": "session.tool.called", "data": {"sessionID": child, "id": "c2",
                                                  "input": {"todos": [{"content": "見る", "status": "in_progress"}]}}},
        {"type": "session.tool.input.started", "data": {"sessionID": child, "id": "c3", "name": "subagent"}},
        {"type": "session.tool.called", "data": {"sessionID": child, "id": "c3", "input": {"subagent_type": "explorer"}}},
        {"type": "session.created", "data": {"id": "ses_g", "parentID": child}},
        {"type": "session.text.delta", "data": {"sessionID": "ses_g", "delta": "孫の本文"}},
        {"type": "session.text.delta", "data": {"sessionID": child, "delta": "指摘は 2 件です"}},
        {"type": "session.execution.succeeded", "data": {"sessionID": child}},
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": [{"type": "text", "text": "ok"}]}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}}])
    rows = _run_collect(monkeypatch, tmp_path, sid, events)
    last = rows[-1]
    assert last["status"] == "completed"
    child_row = last["child"]
    assert [s["name"] for s in child_row["steps"]] == ["read", "subagent"]          # todowrite は行に出さない
    assert child_row["steps"][0]["title"] == "/a/b.py" and child_row["steps"][0]["status"] == "completed"
    assert child_row["steps"][1]["title"] == "explorer"
    assert all(s["status"] != "running" for s in child_row["steps"])               # 終わりで閉じる
    assert child_row["text"] == "指摘は 2 件です"                                      # 孫の本文は混ざらない
    assert child_row["todos"] == [{"content": "見る", "status": "in_progress"}]
    assert "秘密の思考" not in json.dumps(child_row, ensure_ascii=False) and "本文は持たない" not in json.dumps(child_row, ensure_ascii=False)
    assert last.get("last_active_at")


def test_background_subagent_child_is_bound_by_the_result_and_survives_to_the_end(monkeypatch, tmp_path):
    """目的: 裏で動く子の動きも同じ child に入り、子が終わるまで Task の行は running のまま、終わると steps も閉じる。
    根拠: 同上（2026-12-20）。"""
    sid, child = "ses_p", "ses_c"
    events = _child_events(sid, child, [
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": [
            {"type": "text", "text": f"working in the background (sessionID: {child})."}]}},
        {"type": "session.tool.input.started", "data": {"sessionID": child, "id": "c1", "name": "shell"}},
        {"type": "session.tool.called", "data": {"sessionID": child, "id": "c1", "input": {"command": "pytest -q\nsecond"}}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
        {"type": "session.execution.succeeded", "data": {"sessionID": child}}])
    rows = _run_collect(monkeypatch, tmp_path, sid, events)
    final = rows[-1]
    assert final["status"] == "completed"
    assert final["child"]["steps"][0]["title"] == "pytest -q"
    assert final["child"]["steps"][0]["status"] == "completed"                    # 子が終わって閉じた
    first_done = next(i for i, t in enumerate(rows) if t["status"] == "completed")
    assert all(t["status"] == "running" for t in rows[:first_done])             # 子が終わるまで running
    assert all(t["status"] == "completed" for t in rows[first_done:])


def test_background_child_without_session_created_still_shows_its_steps(monkeypatch, tmp_path):
    """目的: 裏で動く子の session.created を受けていなくても、結果に書かれた子の ID で行に結び、子の道具が child に入る。
    根拠: 2026-12-20 本番。レビュー係（裏で動く subagent）の last_active_at は動くのに、子の道具・文章が 1 件も出なかった
    （session.created を受けた子だけを受け付けていた）。"""
    sid, child = "ses_p", "ses_c"
    events = [{"type": "session.execution.started", "data": {"sessionID": sid}},
              {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "t1", "name": "subagent"}},
              {"type": "session.tool.called", "data": {"sessionID": sid, "id": "t1", "input": {"subagent_type": "reviewer"}}},
              {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": [
                  {"type": "text", "text": f"working in the background (sessionID: {child})."}]}},
              {"type": "session.tool.input.started", "data": {"sessionID": child, "id": "c1", "name": "read"}},
              {"type": "session.tool.called", "data": {"sessionID": child, "id": "c1", "input": {"filePath": "src/web.py"}}},
              {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
              {"type": "session.execution.succeeded", "data": {"sessionID": child}}]
    rows = _run_collect(monkeypatch, tmp_path, sid, events)
    with_steps = [t for t in rows if (t.get("child") or {}).get("steps")]
    assert with_steps, "子の道具が child に入っていない"
    assert with_steps[-1]["child"]["steps"][0]["name"] == "read"


def test_child_updates_are_throttled_to_about_once_a_second(monkeypatch, tmp_path):
    """目的: 子の文章は文字ごとに届くが、画面へ流すのは 1 秒に 1 回程度にまとめる（会話の meta・通信を膨らませない）。
    根拠: 同上（2026-12-20 依頼の量の抑え）。"""
    sid, child = "ses_p", "ses_c"
    deltas = [{"type": "session.text.delta", "data": {"sessionID": child, "delta": "あ"}} for _ in range(200)]
    events = _child_events(sid, child, deltas + [
        {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": [{"type": "text", "text": "ok"}]}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}}])
    rows = _run_collect(monkeypatch, tmp_path, sid, events)
    with_child = [t for t in rows if t.get("child")]
    assert 1 <= len(with_child) <= 4           # 200 文字でも数回
    assert len(with_child[-1]["child"]["text"]) == 200


def test_child_track_limits_redaction_and_dropped_count():
    """目的: steps は最後の 30 件（古い分は steps_dropped に数だけ）・文章は 400 字・todo は 20 件・題は 120 字・
    秘密らしい値は伏せる・出力の本文は持たない。根拠: 同上（2026-12-20）。"""
    from app.integrations.opencode.child_steps import ChildTrack

    tool = {"id": "t", "name": "task", "status": "running"}
    track = ChildTrack(tool)
    for i in range(35):
        track.on_event("session.tool.input.started", {"id": f"s{i}", "name": "read"}, 100.0 + i)
        track.on_event("session.tool.called", {"id": f"s{i}", "input": {"filePath": "x" * 300 if i == 34 else f"f{i}"}}, 100.0 + i)
    track.on_event("session.tool.input.started", {"id": "sh", "name": "shell"}, 200.0)
    track.on_event("session.tool.called", {"id": "sh", "input": {"command": "curl -H 'Authorization: Bearer abcdefghijklmnop' x"}}, 200.0)
    track.on_event("session.text.delta", {"delta": "あ" * 1000}, 201.0)
    track.on_event("session.tool.called", {"id": "td", "input": {}}, 201.0)
    track.on_event("session.tool.input.started", {"id": "td", "name": "todowrite"}, 201.0)
    track.on_event("session.tool.called", {"id": "td", "input": {"todos": [{"content": "t", "status": "pending"}] * 30}}, 201.0)
    out = track.export(202.0)
    assert len(out["steps"]) == 30 and out["steps_dropped"] == 6      # 36 件のうち古い 6 件
    assert out["steps"][-1]["title"] == "curl -H 'Authorization: Bearer ***" or "abcdefghijklmnop" not in out["steps"][-1]["title"]
    assert len(out["steps"][-2]["title"]) == 120
    assert len(out["text"]) == 400
    assert len(out["todos"]) == 20
    assert tool["child"] is out and tool["last_active_at"] == 201.0
    assert not track.dirty


def test_unmatched_child_session_is_ignored_and_grandchild_does_not_take_a_task_row(monkeypatch, tmp_path):
    """目的: 親の Task が無い子・孫のイベントで落ちず、別の Task の行を取り違えない。根拠: 同上。"""
    sid = "ses_p"
    events = [{"type": "session.execution.started", "data": {"sessionID": sid}},
              {"type": "session.created", "data": {"id": "ses_c", "parentID": sid}},
              {"type": "session.text.delta", "data": {"sessionID": "ses_c", "delta": "x"}},
              {"type": "session.tool.input.started", "data": {"sessionID": sid, "id": "t1", "name": "subagent"}},
              {"type": "session.created", "data": {"id": "ses_g", "parentID": "ses_c"}},
              {"type": "session.text.delta", "data": {"sessionID": "ses_g", "delta": "y"}},
              {"type": "session.tool.success", "data": {"sessionID": sid, "id": "t1", "content": []}},
              {"type": "session.execution.succeeded", "data": {"sessionID": sid}}]
    rows = _run_collect(monkeypatch, tmp_path, sid, events)
    assert rows and not any(t.get("child") for t in rows)


def test_the_wait_shows_how_far_the_model_has_read(monkeypatch, tmp_path):
    """目的: 長い入力を読む間も、止まって見えないよう進み具合を出すこと。
    根拠: 2026-12-31 利用者「起動しているようなのに、全然動かない」。読むのに数分かかり、画面は「待っています」のままだった。"""
    from app.integrations.opencode import chat_server

    sequence = ["WAIT", {"type": "session.execution.succeeded", "data": {"sessionID": "ses_1"}}]
    _fake_events(monkeypatch, sequence, calls := [])
    real_sleep = asyncio.sleep
    only_in(monkeypatch, chat_server, "asyncio", sleep=lambda s: real_sleep(min(s, 0.3)))
    monkeypatch.setattr(chat_server, "READING_SECONDS", 0.05)
    monkeypatch.setattr(chat_server, "_child_agent_models", lambda server: ("flash", {}))
    monkeypatch.setattr(chat_server.live_stats, "reading", lambda model: (12288, 34000) if model == "flash" else None)
    statuses = []

    async def collect(item):
        statuses.append(dict(item))

    noop = lambda *_: real_sleep(0)  # noqa: E731
    asyncio.run(chat_server.run_turn(_server(tmp_path), "ses_1", "x", on_text=noop, on_reasoning=noop,
                                     on_tool=noop, on_permission=noop, on_status=collect))
    assert calls
    assert any(s["phase"] == "prefill" and "12,288 / 34,000" in s["detail"] for s in statuses), statuses


def test_box_failure_reason_reaches_the_chat(monkeypatch, tmp_path):
    """目的: 作業の箱を起こせない時、利用者が理由を読めること。
    評価: 起動の失敗が理由つきの ChatServerError になり（会話はその文をそのまま出す）、箱と設定を残さない。
    対象: file:backend/app/integrations/opencode/chat_server.py
    根拠: 2027-01-01 会話に「OpenCode の処理に失敗しました（CodeAgentError）」とだけ出て、原因が分からなかった。"""
    from app.integrations.opencode import chat_server, provider

    config = tmp_path / "runtime"
    (config / "opencode").mkdir(parents=True)
    monkeypatch.setattr(chat_server.host, "tool", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(provider, "active_binary", lambda: ("v2", tmp_path / "opencode"))
    monkeypatch.setattr(provider, "_runtime_config", lambda *a, **kw: config)
    monkeypatch.setattr(provider, "isolation_mode", lambda: "box")
    released = []
    monkeypatch.setattr(provider, "release_box", released.append)

    def refuse(*args, **kwargs):
        raise provider.CodeAgentError("箱の中継を起こせません: 空きがありません")

    monkeypatch.setattr(provider, "_launch", refuse)
    with pytest.raises(chat_server.ChatServerError, match="箱の中継を起こせません: 空きがありません"):
        chat_server._start(tmp_path, None, "k1")
    assert released == [config] and not config.exists()
