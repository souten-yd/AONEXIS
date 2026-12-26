from pathlib import Path
import asyncio
import json
import os
import signal
import subprocess
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app.terminals.manager import (
    HISTORY_BYTES,
    HISTORY_TRUNCATED,
    TerminalConnection,
    TerminalManager,
    _bounded_history,
    _display_path,
    _normalize_terminal_size,
    _session_metadata,
    _target,
    tmux_available,
)
from app.terminals.stream import OutputJournal, TerminalClientStream, TerminalStreamRegistry


def test_fallback_pty_lifecycle():
    """tmux 有無に関わらず、セッション作成→一覧→終了が動作すること。"""
    mgr = TerminalManager()
    session = mgr.create_session()
    try:
        sessions = mgr.list_sessions()
        assert any(s["id"] == session["id"] for s in sessions)
        if tmux_available():
            status = subprocess.run(
                ["tmux", "show-options", "-v", "-t", f"cdterm-{session['id']}", "status"],
                check=True, capture_output=True, text=True, timeout=10,
            )
            assert status.stdout.strip() == "off"
        else:
            # フォールバック時は PTY へ書き込み→読み出しできる
            conn = mgr.open_connection(session["id"], rows=24, cols=80)
            conn.write(b"echo cd-test-$((6*7))\n")
            deadline = time.time() + 5
            out = b""
            while time.time() < deadline and b"cd-test-42" not in out:
                try:
                    out += os.read(conn.master_fd, 65536)
                except BlockingIOError:
                    time.sleep(0.05)
            assert b"cd-test-42" in out
    finally:
        mgr.kill_session(session["id"])
    assert all(s["id"] != session["id"] for s in mgr.list_sessions())


@pytest.mark.skipif(not tmux_available(), reason="tmux が無い")
def test_tmux_mouse_is_off_whatever_the_tmux_default_is():
    """目的: ターミナルの文字を選んでコピーできること（tmux がマウスを取らないこと）。
    根拠: 2026-12-26 の実測で、tmux 3.8a は mouse の既定が on（3.4 は off）。Mac の画面で、文字を選べず、コピーできず、履歴も送れなかった。
    対象: feature:terminal, file:backend/app/terminals/manager.py。評価: 作ったセッションは off。on のまま残っていたセッションも、つなぐと off になる。"""
    def mouse(*value: str) -> str:
        command = ["set-option", "-t", target, "mouse", *value] if value else ["show-options", "-Av", "-t", target, "mouse"]
        return subprocess.run(["tmux", *command], check=True, capture_output=True, text=True, timeout=10).stdout.strip()

    mgr = TerminalManager()
    session = mgr.create_session()
    target = f"cdterm-{session['id']}"
    try:
        assert mouse() == "off"
        mouse("on")
        assert mouse() == "on"
        conn = mgr.open_connection(session["id"], rows=24, cols=80)
        try:
            assert mouse() == "off"
        finally:
            conn.close()
    finally:
        mgr.kill_session(session["id"])


def test_terminal_api_requires_permission(client):
    client.cookies.clear()
    assert client.get("/api/v1/terminals").status_code == 401


def test_terminal_api_admin(admin_client):
    from tests.conftest import CSRF_HEADERS

    r = admin_client.get("/api/v1/terminals")
    assert r.status_code == 200
    body = r.json()
    assert "tmux" in body and "sessions" in body

    r = admin_client.post("/api/v1/terminals", headers=CSRF_HEADERS)
    assert r.status_code == 201
    sid = r.json()["id"]
    listed = admin_client.get("/api/v1/terminals").json()["sessions"]
    created = next(item for item in listed if item["id"] == sid)
    assert created["program"]
    assert created["cwd"]
    assert created["workload"] in {"idle", "running"}
    assert created["alive"] is True
    assert isinstance(created["activity_at"], (int, float))
    r = admin_client.delete(f"/api/v1/terminals/{sid}", headers=CSRF_HEADERS)
    assert r.status_code == 200

    lab = admin_client.post("/api/v1/terminals?engine=v2-lab", headers=CSRF_HEADERS)
    assert lab.status_code == 201, lab.text
    lab_id = lab.json()["id"]
    assert lab.json()["engine"] == "v2-lab"
    listed = admin_client.get("/api/v1/terminals").json()["sessions"]
    assert next(item for item in listed if item["id"] == lab_id)["engine"] == "v2-lab"
    assert admin_client.delete(f"/api/v1/terminals/{lab_id}", headers=CSRF_HEADERS).status_code == 200

    invalid = admin_client.post("/api/v1/terminals?engine=unknown", headers=CSRF_HEADERS)
    assert invalid.status_code == 422


def test_terminal_create_accepts_cwd_for_chat_command_runs(admin_client, tmp_path):
    """目的: チャットの返事のコマンドを「その会話の作業場所」で実行するため、セッション作成に cwd を
    指定できることを守る（2026-11-27 依頼の「▶ 実行」）。実在するディレクトリだけを受け、
    存在しない・ファイルのパスは断る（terminal automation の resolve_working_directory と同じ検証）。"""
    from tests.conftest import CSRF_HEADERS

    import uuid

    from app.config import get_config

    # 許可されたディレクトリ（files.allowed_roots）の中だけを受ける。外は 422
    root = Path(get_config().files.allowed_roots[0]).resolve()
    work = root / f"term-cwd-{uuid.uuid4().hex[:8]}"
    work.mkdir()
    outside = admin_client.post("/api/v1/terminals", json={"cwd": str(tmp_path)}, headers=CSRF_HEADERS)
    assert outside.status_code == 422, "許可されたディレクトリの外は断る"
    r = admin_client.post("/api/v1/terminals", json={"cwd": str(work)}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    try:
        # 作った直後の tmux は、シェルがまだ移る前の場所（tmux の親の場所）を返すことがある（2026-12-26 CI で発生）
        deadline = time.monotonic() + 5
        while True:
            listed = admin_client.get("/api/v1/terminals").json()["sessions"]
            created = next(item for item in listed if item["id"] == sid)
            if created["cwd"] == _display_path(str(work)) or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        assert created["cwd"] == _display_path(str(work)), "指定した作業場所でセッションが始まる"
    finally:
        admin_client.delete(f"/api/v1/terminals/{sid}", headers=CSRF_HEADERS)
    missing = admin_client.post("/api/v1/terminals", json={"cwd": str(root / "ない-dir")}, headers=CSRF_HEADERS)
    assert missing.status_code == 422
    afile = work / "f.txt"
    afile.write_text("x")
    assert admin_client.post("/api/v1/terminals", json={"cwd": str(afile)}, headers=CSRF_HEADERS).status_code == 422
    # 従来どおり cwd 無しでも作れる（ホーム）
    r = admin_client.post("/api/v1/terminals", headers=CSRF_HEADERS)
    assert r.status_code == 201
    admin_client.delete(f"/api/v1/terminals/{r.json()['id']}", headers=CSRF_HEADERS)


def test_terminal_v2_websocket_rejects_non_lab_session_before_attach(admin_client, monkeypatch):
    class RejectAttachRegistry:
        async def acquire_async(self, *args):
            return self.acquire(*args)

        def acquire(self, *_args):
            raise AssertionError("non-Lab session must be rejected before PTY attach")

    monkeypatch.setattr("app.terminals.router.streams", RejectAttachRegistry())
    monkeypatch.setattr("app.terminals.router.manager.session_engine", lambda _sid: "v1")
    url = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80&engine=v2"
           "&clientInstanceId=v2boundaryclient01&connectionGeneration=1&attachMode=initial&lastSequence=0")
    with pytest.raises(WebSocketDisconnect) as rejected:
        with admin_client.websocket_connect(url):
            pass
    assert rejected.value.code == 4403


def test_terminal_v1_websocket_rejects_v2_lab_session_before_attach(admin_client, monkeypatch):
    class RejectAttachRegistry:
        async def acquire_async(self, *args):
            return self.acquire(*args)

        def acquire(self, *_args):
            raise AssertionError("V1 must not attach a V2 Lab tmux session")

    monkeypatch.setattr("app.terminals.router.streams", RejectAttachRegistry())
    monkeypatch.setattr("app.terminals.router.manager.session_engine", lambda _sid: "v2-lab")
    url = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80&engine=v1"
           "&clientInstanceId=v1boundaryclient01&connectionGeneration=1&attachMode=initial&lastSequence=0")
    with pytest.raises(WebSocketDisconnect) as rejected:
        with admin_client.websocket_connect(url):
            pass
    assert rejected.value.code == 4403


def test_terminal_session_metadata_distinguishes_shell_and_program(monkeypatch):
    monkeypatch.setenv("HOME", "/home/operator")
    assert _display_path("/home/operator/project") == "~/project"
    idle = _session_metadata(command="/bin/bash", cwd="/home/operator", pid=42, activity_at=10)
    running = _session_metadata(command="/usr/bin/python3", cwd="/srv/app", pid=43, activity_at=11)
    assert idle == {
        "program": "bash", "cwd": "~", "pid": 42, "activity_at": 10,
        "alive": True, "workload": "idle",
    }
    assert running["program"] == "python3"
    assert running["cwd"] == "/srv/app"
    assert running["workload"] == "running"


def test_terminal_session_id_and_history_bounds():
    assert _target("0123abcd") == "cdterm-0123abcd"
    try:
        _target("../../server")
    except KeyError:
        pass
    else:
        raise AssertionError("invalid tmux target was accepted")

    raw = b"old\n" + b"x" * HISTORY_BYTES + b"\nlast\n"
    bounded, truncated = _bounded_history(raw)
    assert truncated is True
    assert bounded.startswith(HISTORY_TRUNCATED)
    assert bounded.endswith(b"last\n")
    assert len(bounded) <= HISTORY_BYTES + len(HISTORY_TRUNCATED)


def test_terminal_size_is_bounded_and_duplicate_resize_is_suppressed(monkeypatch):
    assert _normalize_terminal_size(1, 1) == (3, 10)
    assert _normalize_terminal_size(999, 9999) == (500, 1000)
    calls: list[tuple[int, int, int]] = []
    monkeypatch.setattr(
        "app.terminals.manager._set_winsize",
        lambda fd, rows, cols: calls.append((fd, rows, cols)),
    )
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr("app.terminals.manager.os.getpgid", lambda pid: pid + 1)
    monkeypatch.setattr(
        "app.terminals.manager.os.killpg",
        lambda pgid, sig: signals.append((pgid, sig)),
    )
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False, rows=24, cols=80)
    assert conn.resize(24, 80) == (24, 80)
    assert conn.resize(1, 1) == (3, 10)
    assert conn.resize(1, 1) == (3, 10)
    assert calls == [(123, 3, 10)]
    assert signals == []

    tmux_conn = TerminalConnection(master_fd=124, pid=500, owns_process=True, rows=24, cols=80)
    assert tmux_conn.resize(30, 100) == (30, 100)
    assert signals == [(501, signal.SIGWINCH)]


def test_terminal_write_retries_partial_and_interrupted_writes(monkeypatch):
    calls: list[bytes] = []
    results: list[object] = [InterruptedError(), 2, 1, 3]

    def fake_write(_fd: int, data: memoryview) -> int:
        calls.append(bytes(data))
        result = results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return int(result)

    monkeypatch.setattr("app.terminals.manager.os.write", fake_write)
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False)
    assert conn.write(b"abcdef") == 6
    assert calls == [b"abcdef", b"abcdef", b"cdef", b"def"]


def test_terminal_write_rejects_zero_progress(monkeypatch):
    monkeypatch.setattr("app.terminals.manager.os.write", lambda *_args: 0)
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False)
    try:
        conn.write(b"data")
    except OSError as exc:
        assert "no progress" in str(exc)
    else:
        raise AssertionError("zero-byte PTY write was accepted")


def test_tmux_history_scroll_uses_bounded_copy_mode_commands(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        stdout = "7|100000\n" if "display-message" in argv else ""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    monkeypatch.setattr("app.terminals.manager.subprocess.run", fake_run)
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False, tmux_target="cdterm-0123abcd")
    assert conn.scroll_history(-200000) is True
    assert calls == [
        ["tmux", "copy-mode", "-e", "-t", "cdterm-0123abcd"],
        ["tmux", "display-message", "-p", "-t", "cdterm-0123abcd", "#{scroll_position}|#{history_size}"],
        ["tmux", "send-keys", "-t", "cdterm-0123abcd", "-X", "goto-line", "100000"],
    ]


def test_tmux_history_scroll_down_exits_at_live_edge(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        stdout = "7|100000\n" if "display-message" in argv else ""
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    monkeypatch.setattr("app.terminals.manager.subprocess.run", fake_run)
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False, tmux_target="cdterm-0123abcd")
    assert conn.scroll_history(8) is True
    assert calls[-1] == ["tmux", "send-keys", "-t", "cdterm-0123abcd", "-X", "cancel"]


def test_tmux_automation_input_uses_stdin_and_exact_target(monkeypatch):
    calls: list[tuple[list[str], bytes | None]] = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr("app.terminals.manager.tmux_available", lambda: True)
    monkeypatch.setattr("app.terminals.manager.subprocess.run", fake_run)
    payload = "codex continue --task 'private prompt'"
    assert TerminalManager().inject_input("0123abcd", payload) == len(payload.encode())
    assert calls[0][0] == ["tmux", "has-session", "-t", "cdterm-0123abcd"]
    load = next(call for call in calls if call[0][1] == "load-buffer")
    paste = next(call for call in calls if call[0][1] == "paste-buffer")
    submit = next(call for call in calls if call[0][1] == "send-keys")
    assert load[1] == payload.encode()
    assert all(payload not in argument for call, _stdin in calls for argument in call)
    assert paste[0][-1] == "cdterm-0123abcd"
    assert submit[0] == ["tmux", "send-keys", "-t", "cdterm-0123abcd", "Enter"]


def test_terminal_websocket_resize_ack_tracks_generations(admin_client, monkeypatch):
    class FakeConnection:
        initial = b"INITIAL_FRAME"
        replay = b"REPLAY_FRAME"

        def __init__(self):
            self.resize_calls: list[tuple[int, int]] = []
            self.history_scroll_calls: list[int] = []
            self.history_exit_calls = 0
            self.writes: list[bytes] = []
            self.fail = False

        async def read_loop(self, _on_data):
            await asyncio.Future()

        def resize(self, rows: int, cols: int) -> tuple[int, int]:
            if self.fail:
                raise OSError("test resize failure")
            self.resize_calls.append((rows, cols))
            return _normalize_terminal_size(rows, cols)

        def write(self, data: bytes) -> int:
            self.writes.append(data)
            return len(data)

        def size_diagnostics(self) -> dict[str, object]:
            return {"ptyRows": 19, "ptyCols": 44}

        def scroll_history(self, lines: int) -> bool:
            self.history_scroll_calls.append(lines)
            return True

        def history_state(self) -> dict[str, int]:
            return {"position": 12, "total": 1200}

        def exit_history(self) -> bool:
            self.history_exit_calls += 1
            return True

        def close(self) -> None:
            pass

    conn = FakeConnection()
    monkeypatch.setattr("app.terminals.router.manager.open_connection", lambda *_args, **_kwargs: conn)
    url = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80"
           "&clientInstanceId=backendtestclient0001&connectionGeneration=3&attachMode=initial&lastSequence=0")
    with admin_client.websocket_connect(url) as websocket:
        assert websocket.receive_bytes() == b"INITIAL_FRAME"
        assert websocket.receive_json() == {"type": "history_reset", "connectionGeneration": 3}
        assert websocket.receive_bytes() == b"REPLAY_FRAME"
        assert websocket.receive_json() == {"type": "history_end", "connectionGeneration": 3, "sequence": 0}
        websocket.send_text(json.dumps({
            "type": "presentation_input_start", "presentationGeneration": 1,
            "inputChunks": 2, "inputBytes": 6, "afterSequence": 0,
            "connectionGeneration": 3,
        }))
        websocket.send_bytes(b"DA-")
        websocket.send_bytes(b"ACK")
        websocket.send_text(json.dumps({
            "type": "presentation_sync", "presentationGeneration": 1,
            "connectionGeneration": 3,
        }))
        assert websocket.receive_json() == {
            "type": "presentation_sync_ack", "presentationGeneration": 1,
            "connectionGeneration": 3, "throughSequence": 0, "observedOutput": False,
        }
        assert conn.writes == [b"DA-", b"ACK"]
        websocket.send_text(json.dumps({
            "type": "history_scroll", "lines": -12, "connectionGeneration": 3,
        }))
        assert websocket.receive_json() == {
            "type": "history_scroll_ack", "success": True, "connectionGeneration": 3,
            "position": 12, "total": 1200,
        }
        websocket.send_text(json.dumps({"type": "history_exit", "connectionGeneration": 3}))
        websocket.send_text(json.dumps({
            "type": "resize",
            "rows": 19,
            "cols": 44,
            "resizeGeneration": 12,
            "connectionGeneration": 3,
            "debug": True,
        }))
        ack = websocket.receive_json()
        assert ack["type"] == "resize_ack"
        assert ack["success"] is True
        assert ack["rows"] == 19 and ack["cols"] == 44
        assert ack["resizeGeneration"] == 12
        assert ack["connectionGeneration"] == 3
        assert conn.history_scroll_calls == [-12]
        assert conn.history_exit_calls == 1
        assert ack["diagnostics"]["ptyRows"] == 19
        assert conn.resize_calls == [(19, 44)]

        websocket.send_text(json.dumps({
            "type": "size_probe",
            "resizeGeneration": 12,
            "connectionGeneration": 3,
        }))
        probe = websocket.receive_json()
        assert probe["type"] == "size_probe_result"
        assert probe["resizeGeneration"] == 12
        assert probe["connectionGeneration"] == 3
        assert probe["diagnostics"] == {"ptyRows": 19, "ptyCols": 44}

        conn.fail = True
        websocket.send_text(json.dumps({
            "type": "resize",
            "rows": 20,
            "cols": 45,
            "resizeGeneration": 13,
            "connectionGeneration": 3,
        }))
        failed = websocket.receive_json()
        assert failed["type"] == "resize_ack"
        assert failed["success"] is False
        assert failed["resizeGeneration"] == 13


def test_output_journal_bounds_and_sequence_lookup():
    journal = OutputJournal(max_bytes=6, max_chunks=3)
    first = journal.append(b"aa")
    second = journal.append(b"bb")
    third = journal.append(b"cc")
    assert [entry.sequence for entry in journal.after(0) or []] == [first.sequence, second.sequence, third.sequence]
    fourth = journal.append(b"dd")
    assert journal.byte_count == 6
    assert journal.chunk_count == 3
    assert journal.oldest_sequence == second.sequence
    assert journal.after(0) is None
    assert [entry.data for entry in journal.after(second.sequence) or []] == [b"cc", b"dd"]
    assert journal.after(fourth.sequence + 1) is None


def test_terminal_stream_waits_for_complete_output_burst_boundary():
    class FakeConnection:
        initial = b""
        replay = b""

        def close(self) -> None:
            pass

    async def scenario() -> None:
        stream = TerminalClientStream(
            "0123abcd", "presentationtest01", FakeConnection(),  # type: ignore[arg-type]
        )
        waiter = asyncio.create_task(stream.wait_for_output_boundary(0, first_timeout=0.1, quiet_timeout=0.01))
        await asyncio.sleep(0)
        first = stream.journal.latest_sequence + 1
        await stream._on_data(b"redraw-1")
        await asyncio.sleep(0.002)
        await stream._on_data(b"redraw-2")
        through, observed = await waiter
        assert observed is True
        assert through == first + 1
        assert stream.journal.latest_sequence == through

    asyncio.run(scenario())


def test_terminal_websocket_resume_sends_only_sequence_delta(admin_client, monkeypatch):
    class FakeConnection:
        initial = b""
        replay = b"FULL-HISTORY"

        def write(self, _data: bytes) -> None:
            pass

        def resize(self, rows: int, cols: int) -> tuple[int, int]:
            return rows, cols

        def close(self) -> None:
            pass

    class FakeStream:
        connection = FakeConnection()
        connection_generation = 2
        journal = OutputJournal()

    stream = FakeStream()
    stream.journal.append(b"already-drawn")
    delta = stream.journal.append(b"only-delta")

    class FakeRegistry:
        async def acquire_async(self, *args):
            return self.acquire(*args)

        def acquire(self, *_args):
            stream.connection_generation = 2
            return stream, False, asyncio.Queue()

        def release(self, *_args) -> None:
            pass

    monkeypatch.setattr("app.terminals.router.streams", FakeRegistry())
    url = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80"
           "&clientInstanceId=resumetestclient0001&connectionGeneration=2&attachMode=resume&lastSequence=1")
    with admin_client.websocket_connect(url) as websocket:
        ready = websocket.receive_json()
        assert ready["type"] == "resume_ready"
        assert ready["throughSequence"] == delta.sequence
        output = websocket.receive_json()
        assert output == {"type": "output", "sequence": delta.sequence, "connectionGeneration": 2}
        assert websocket.receive_bytes() == b"only-delta"
        assert websocket.receive_json() == {
            "type": "resume_end", "connectionGeneration": 2, "sequence": delta.sequence,
        }


def test_terminal_websocket_resume_outside_journal_falls_back_once(admin_client, monkeypatch):
    class FakeConnection:
        initial = b""
        replay = b""

        def capture_replay(self) -> bytes:
            return b"BOUNDED-SNAPSHOT"

        def write(self, _data: bytes) -> None:
            pass

        def resize(self, rows: int, cols: int) -> tuple[int, int]:
            return rows, cols

        def close(self) -> None:
            pass

    class FakeStream:
        connection = FakeConnection()
        connection_generation = 5
        journal = OutputJournal(max_bytes=4, max_chunks=2)

    stream = FakeStream()
    stream.journal.append(b"aa")
    stream.journal.append(b"bb")
    stream.journal.append(b"cc")

    class FakeRegistry:
        async def acquire_async(self, *args):
            return self.acquire(*args)

        def acquire(self, *_args):
            return stream, False, asyncio.Queue()

        def release(self, *_args) -> None:
            pass

    monkeypatch.setattr("app.terminals.router.streams", FakeRegistry())
    url = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80"
           "&clientInstanceId=fallbacktestclient01&connectionGeneration=5&attachMode=resume&lastSequence=0")
    with admin_client.websocket_connect(url) as websocket:
        assert websocket.receive_json()["type"] == "resume_reset_required"
        assert websocket.receive_json() == {"type": "history_reset", "connectionGeneration": 5}
        assert websocket.receive_bytes() == b"BOUNDED-SNAPSHOT"
        end = websocket.receive_json()
        assert end["type"] == "history_end"
        assert end["connectionGeneration"] == 5
        assert end["sequence"] == stream.journal.latest_sequence


def test_terminal_websocket_paste_ack_is_exact_and_deduplicated(admin_client, monkeypatch):
    class FakeConnection:
        initial = b""
        replay = b""

        def __init__(self):
            self.writes: list[bytes] = []

        def write(self, data: bytes) -> int:
            self.writes.append(data)
            return len(data)

        def close(self) -> None:
            pass

    conn = FakeConnection()
    stream = TerminalClientStream("0123abcd", "pastebackendclient01", conn)  # type: ignore[arg-type]

    class FakeRegistry:
        async def acquire_async(self, *args):
            return self.acquire(*args)

        def acquire(self, _sid, _client, generation, _rows, _cols):
            return stream, False, stream.attach(generation)

        def release(self, active, queue) -> None:
            active.detach(queue)

    monkeypatch.setattr("app.terminals.router.streams", FakeRegistry())
    base = ("/api/v1/terminals/0123abcd/connect?rows=24&cols=80"
            "&clientInstanceId=pastebackendclient01&attachMode=initial&lastSequence=0")
    payload = b"START-" + b"x" * (320 * 1024) + b"-END"
    chunks = [payload[offset:offset + 8192] for offset in range(0, len(payload), 8192)]
    with admin_client.websocket_connect(base + "&connectionGeneration=1") as websocket:
        assert websocket.receive_json()["type"] == "history_reset"
        assert websocket.receive_json()["type"] == "history_end"
        for index, chunk in enumerate(chunks):
            websocket.send_text(json.dumps({
                "type": "input", "inputSequence": index + 1, "pasteId": 1,
                "chunkIndex": index, "final": index == len(chunks) - 1,
                "byteLength": len(chunk), "connectionGeneration": 1,
            }))
            websocket.send_bytes(chunk)
            ack = websocket.receive_json()
            assert ack["type"] == "input_ack"
            assert ack["writtenBytes"] == len(chunk)
    assert b"".join(conn.writes) == payload

    with admin_client.websocket_connect(
        base.replace("attachMode=initial", "attachMode=resume") + "&connectionGeneration=2"
    ) as websocket:
        assert websocket.receive_json()["type"] == "resume_ready"
        assert websocket.receive_json()["type"] == "resume_end"
        index = len(chunks) - 1
        chunk = chunks[index]
        websocket.send_text(json.dumps({
            "type": "input", "inputSequence": index + 1, "pasteId": 1,
            "chunkIndex": index, "final": True, "byteLength": len(chunk),
            "connectionGeneration": 2,
        }))
        websocket.send_bytes(chunk)
        assert websocket.receive_json()["type"] == "input_ack"
    assert b"".join(conn.writes) == payload


def test_terminal_input_sequence_and_cleanup():
    class FakeConnection:
        initial = b""
        replay = b""
        def close(self) -> None:
            pass

    stream = TerminalClientStream("0123abcd", "inputsequencetest01", FakeConnection())  # type: ignore[arg-type]
    assert stream.validate_new_input_sequence(1) is True
    stream.record_input_ack(1, 7, 0, 8192)
    assert stream.validate_new_input_sequence(3) is False
    assert stream.input_ack(1) is not None
    stream.close()
    assert stream.input_ack(1) is None


def test_terminal_stream_rejects_stale_generation_and_cleans_session():
    class FakeConnection:
        initial = b""
        replay = b""

        def __init__(self):
            self.closed = 0

        async def read_loop(self, _on_data):
            await asyncio.Future()

        def close(self) -> None:
            self.closed += 1

    class FakeManager:
        def __init__(self):
            self.connection = FakeConnection()

        def open_connection(self, *_args):
            return self.connection

    async def scenario() -> None:
        fake_manager = FakeManager()
        registry = TerminalStreamRegistry(fake_manager)  # type: ignore[arg-type]
        stream, created, queue = registry.acquire("0123abcd", "streamtestclient0001", 1, 24, 80)
        assert created is True
        registry.release(stream, queue)
        try:
            registry.acquire("0123abcd", "streamtestclient0001", 1, 24, 80)
        except ValueError:
            pass
        else:
            raise AssertionError("stale connection generation was accepted")
        resumed, created_again, new_queue = registry.acquire("0123abcd", "streamtestclient0001", 2, 24, 80)
        assert resumed is stream and created_again is False
        registry.release(stream, queue)  # 旧世代finallyは新世代のcleanupを予約しない
        assert stream.subscriber is new_queue
        assert stream.cleanup_handle is None
        stream.journal.append(b"pending")
        registry.close_session("0123abcd")
        await asyncio.sleep(0)
        assert registry.stream_count() == 0
        assert stream.journal.byte_count == 0
        assert fake_manager.connection.closed == 1

    asyncio.run(scenario())


def test_terminal_stream_journals_disconnected_output_in_order():
    class FakeConnection:
        initial = b""
        replay = b""

        def __init__(self):
            self.output: asyncio.Queue[bytes | None] = asyncio.Queue()

        async def read_loop(self, on_data):
            while True:
                data = await self.output.get()
                if data is None:
                    return
                await on_data(data)

        def close(self) -> None:
            pass

    class FakeManager:
        def __init__(self):
            self.connection = FakeConnection()

        def open_connection(self, *_args):
            return self.connection

    async def scenario() -> None:
        fake_manager = FakeManager()
        registry = TerminalStreamRegistry(fake_manager)  # type: ignore[arg-type]
        stream, _, queue = registry.acquire("0123abcd", "journaltestclient001", 1, 24, 80)
        registry.release(stream, queue)
        await fake_manager.connection.output.put(b"during-1")
        await fake_manager.connection.output.put(b"during-2")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        entries = stream.journal.after(0)
        assert entries is not None
        assert [entry.data for entry in entries] == [b"during-1", b"during-2"]
        resumed, created, _ = registry.acquire("0123abcd", "journaltestclient001", 2, 24, 80)
        assert resumed is stream and created is False
        registry.close_session("0123abcd")

    asyncio.run(scenario())


def test_tmux_replays_ten_thousand_lines():
    if not tmux_available():
        return
    mgr = TerminalManager()
    session = mgr.create_session()
    target = "cdterm-" + session["id"]
    conn = None
    try:
        subprocess.run(
            ["tmux", "send-keys", "-t", target, "printf 'WRAP-%0120d-END\\n' 0", "Enter"],
            check=True, capture_output=True, timeout=10,
        )
        subprocess.run(
            ["tmux", "send-keys", "-t", target, "seq -f 'HIST-%05g' 1 10000", "Enter"],
            check=True, capture_output=True, timeout=10,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            captured = subprocess.run(
                ["tmux", "capture-pane", "-p", "-S", "-", "-t", target],
                capture_output=True, timeout=10,
            ).stdout
            if b"HIST-10000" in captured:
                break
            time.sleep(0.05)
        conn = mgr.open_connection(session["id"], rows=24, cols=80)
        assert b"HIST-00001" in conn.replay
        assert b"HIST-10000" in conn.replay
        assert conn.replay.count(b"HIST-00001") == 1
        assert b"WRAP-" + b"0" * 120 + b"-END" in conn.replay
    finally:
        if conn is not None:
            conn.close()
        mgr.kill_session(session["id"])


def test_full_replay_preserves_physical_rows_and_cursor(monkeypatch):
    """履歴不足時の再取得で折り返しとカーソルを戻し、次のシェル出力が消えないようにする。"""
    target = "cdterm-1234abcd"
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False, tmux_target=target)

    def capture(args, **kwargs):
        assert "display-message" in args and "capture-pane" in args and "-J" not in args
        assert args.count(target) == 2
        return subprocess.CompletedProcess(args, 0, b"4|1\nlong prompt\nend>\n\n\n")

    monkeypatch.setattr(subprocess, "run", capture)
    assert conn.capture_replay() == b"long prompt\r\nend>\r\n\r\n\x1b[2;5H"


@pytest.mark.parametrize("output", [b"", b"1|2\n", b"-1|3\ntext\n", b"1|\x1b[2J\ntext\n"])
def test_full_replay_rejects_invalid_cursor_or_missing_screen(monkeypatch, output):
    conn = TerminalConnection(master_fd=123, pid=456, owns_process=False, tmux_target="cdterm-1234abcd")
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(args, 0, output))
    with pytest.raises(OSError):
        conn.capture_replay()


@pytest.mark.parametrize("error", [OSError("capture failed"), subprocess.TimeoutExpired("tmux", 15)])
def test_failed_resume_releases_subscription_once(admin_client, monkeypatch, error):
    """初回送信中に履歴を取得できなかった場合も購読を一度だけ外す。"""
    class BrokenConnection:
        tmux_target = "cdterm-0123abcd"

        def capture_replay(self):
            raise error

    stream = TerminalClientStream("0123abcd", "failedresumeclient01", BrokenConnection())  # type: ignore[arg-type]
    released = []

    class Registry:
        async def acquire_async(self, sid, client, generation, rows, cols):
            return stream, False, stream.attach(generation)

        def release(self, active, queue):
            released.append(active)
            active.detach(queue)

    monkeypatch.setattr("app.terminals.router.streams", Registry())
    url = ("/api/v1/terminals/0123abcd/connect?clientInstanceId=failedresumeclient01"
           "&attachMode=resume&connectionGeneration=2&lastSequence=99")
    with admin_client.websocket_connect(url) as ws:
        assert ws.receive_json()["type"] == "resume_reset_required"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4500
    assert released == [stream]
    assert stream.subscriber is None
