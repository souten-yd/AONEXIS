"""目的: CLI の様子を掲示板へ 1 行で残す係（board/cli_events.py）が、要る変化だけを 1 回ずつ書き、画面の文字を載せないことを守る。
評価: ①始めて見たセッション・待ち→待ち・待ち→作業中は書かない。作業中→入力待ち／上限／エラー／終了だけ書く ②同じ変化を 2 度見ても 1 件。記録を読み直しても（再起動）uid が同じで増えない
③本文は機械・CLI・状態・プロジェクトの名前・変更の数だけで、最後の行（commander_last_line）と detail は入らない ④名前が秘密らしい値なら名前を省く ⑤作業中のまま消えたセッションは「終了」
⑨コンソールの CLI に AONEXIS の道具を付けるのは、入にしたときだけ（既定は今のコマンドのまま）。Claude は --mcp-config、Codex は -c mcp_servers… で、続きから（resume --last）より前に置く。
⑥切（cli_events）・Noesis なしでは何も書かず、記録のファイルも作らない ⑦変化が無い回はファイルを書かない ⑧見回り（commander/resume.tick）から呼ばれる ⑩変更の数は git の守り（security/git_guard）を通して数え、設定で別のプログラムを起こすリポジトリでも、そのプログラムは起きない。
対象: file:backend/app/board/cli_events.py, file:backend/app/board/settings.py, file:backend/app/commander/resume.py, file:backend/app/commander/consoles.py, route:mcp-board
⑪同じ端末で CLI を起こし直した後の変化も、前と別の uid で残る ⑫端末の一覧を読めなかった回は見せず、作業中の CLI を「終了」と書かない（tmux の失敗と「1 つも無い」を区別する）。
根拠: docs/design-board-and-cli.md 3.1（ほかの機械で動く CLI の様子を、Mac の画面と掲示板に集める最小の形）・利用者 2026-12-28「CLI はそれぞれの別のコンピューターで起動して、情報を Mac mini に集約する」。外へ通信しない。
"""
from __future__ import annotations

import inspect
import json
import subprocess

import pytest

from app.board import cli_events, guard, outbox, settings
from app.news import hub_link


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    outbox.forget()
    monkeypatch.setattr(outbox, "path", lambda: tmp_path / "board" / "outbox.sqlite3")
    monkeypatch.setattr(settings, "_path", lambda: tmp_path / "board" / "settings.json")
    monkeypatch.setattr(cli_events, "_path", lambda: tmp_path / "board" / "cli-events.json")
    monkeypatch.setattr(cli_events, "_machine", lambda: "推論 PC")
    monkeypatch.setattr(guard, "check_content_sync", lambda texts: None)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    monkeypatch.delenv("CONTROL_DECK_BOARD_CLI_EVENTS", raising=False)
    yield
    outbox.forget()


def row(state, sid="cdterm-a1", cli="codex", cwd="/x/proj", **more):
    return {"id": sid, "commander_cli": cli, "commander_state": state, "cwd": cwd, "commander_last_line": "秘密の本文 SECRET-LINE", "commander_detail": "detail SECRET-LINE", **more}


def posts():
    return [json.loads(r[0]) for r in outbox._db().execute("SELECT body FROM posts ORDER BY seq")]      # noqa: SLF001


def test_only_leaving_work_is_posted_once_without_screen_text(tmp_path):
    assert cli_events.observe([row("working")]) == 0      # 始めて見た
    assert cli_events.observe([row("working")]) == 0
    assert cli_events.observe([row("waiting")]) == 1
    assert cli_events.observe([row("waiting")]) == 0 and cli_events.observe([row("working")]) == 0      # 待ち→待ち・待ち→作業中
    assert cli_events.observe([row("limited")]) == 1 and cli_events.observe([row("limited")]) == 0
    got = posts()
    assert [p["body"]["state"] for p in got] == ["waiting", "limited"] and [p["uid"][-2:] for p in got] == ["-1", "-2"]
    one = got[0]
    assert one["kind"] == "message" and one["body"]["machine"] == "推論 PC" and one["body"]["cli"] == "codex" and one["body"]["project"] == "proj"
    assert one["body"]["text"] == "推論 PC の codex（proj）: 入力待ち" and one["body"]["work"].startswith("work:cli-") and one["author"] == {"cli": "codex", "role": "console"}
    assert "SECRET-LINE" not in json.dumps(got, ensure_ascii=False)      # 画面の文字は載せない


def test_same_change_after_restart_keeps_the_same_uid(tmp_path):
    cli_events.observe([row("working")])
    saved = (tmp_path / "board" / "cli-events.json").read_text()
    cli_events.observe([row("error")])
    (tmp_path / "board" / "cli-events.json").write_text(saved)      # 書いた直後に落ち、記録が前のまま起動し直した
    assert cli_events.observe([row("error")]) == 1 and len(posts()) == 1      # 送り箱は同じ uid を 2 度入れない


def test_vanished_working_session_is_exited_and_secret_name_is_dropped():
    cli_events.observe([row("working", sid="a"), row("working", sid="b", commander_workdir_name="sk-" + "a" * 30)])
    assert cli_events.observe([row("waiting", sid="b", commander_workdir_name="sk-" + "a" * 30)]) == 2
    by = {p["body"]["state"]: p["body"] for p in posts()}
    assert by["exited"]["project"] == "proj" and "project" not in by["waiting"] and "sk-" not in by["waiting"]["text"]
    assert cli_events.observe([]) == 0      # 待ちのまま消えた物は書かない


def test_restarted_cli_in_the_same_terminal_is_not_lost():
    """目的: 同じ端末で CLI を起こし直した後の変化を失わない。評価: 作業中のまま消える → 起こし直して作業中 → エラー で、uid の違う 2 件が送り箱に残る。
    対象: file:backend/app/board/cli_events.py。根拠: 2026-12-28 の評価。回が 0 へ戻り、前と同じ uid を送り箱が捨てていた（書いたと返すのに、出来事が無い）。"""
    cli_events.observe([row("working")])
    assert cli_events.observe([]) == 1
    cli_events.observe([row("working")])
    assert cli_events.observe([row("error")]) == 1
    got = posts()
    assert [p["body"]["state"] for p in got] == ["exited", "error"] and got[0]["uid"] != got[1]["uid"]


def test_a_round_that_could_not_read_the_terminals_says_nothing(monkeypatch):
    """目的: 端末を読めなかった回に、作業中の CLI を「終了」と書かない。評価: 本物の一覧（manager.list_sessions）に、tmux の失敗・時間切れを返させて
    見回りを回しても 0 件。次に読めた回の本当の変化だけが載る。サーバーが無い（1 つも無い）ときは、今まで通り「終了」。
    対象: file:backend/app/commander/resume.py, file:backend/app/terminals/manager.py。根拠: 2026-12-28 の評価。"""
    from types import SimpleNamespace

    from app.commander import consoles, locks, resume
    from app.terminals import manager as terminals

    tmux = {"code": 1, "err": "error connecting to /tmp/tmux-1/default (Permission denied)"}

    def run(argv, **_kw):
        if tmux["code"] is None:
            raise subprocess.TimeoutExpired(argv, 10)
        return subprocess.CompletedProcess(argv, tmux["code"], "", tmux["err"])

    monkeypatch.setattr(terminals, "tmux_available", lambda: True)
    monkeypatch.setattr(terminals, "subprocess", SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(locks, "check", lambda now=None: [])
    monkeypatch.setattr(consoles, "list_consoles", lambda: [])
    monkeypatch.setattr(resume, "plan", lambda r, now: {"action": "none"})
    real = resume._terminal_rows      # noqa: SLF001

    def tick(rows=None):
        monkeypatch.setattr(resume, "_terminal_rows", real if rows is None else lambda: rows)
        resume.tick()

    tick([row("working")])
    tick()
    tmux["code"] = None
    tick()
    assert posts() == []
    tick([row("waiting")])
    assert [p["body"]["state"] for p in posts()] == ["waiting"]
    tick([row("working")])
    tmux.update(code=1, err="no server running on /tmp/tmux-1/default")
    tick()
    assert [p["body"]["state"] for p in posts()] == ["waiting", "exited"]


def test_off_or_unlinked_writes_nothing_and_no_change_means_no_file_write(tmp_path, monkeypatch):
    state = tmp_path / "board" / "cli-events.json"
    monkeypatch.setenv("CONTROL_DECK_BOARD_CLI_EVENTS", "0")
    assert cli_events.observe([row("working")]) == 0 and not state.exists()
    monkeypatch.delenv("CONTROL_DECK_BOARD_CLI_EVENTS")
    monkeypatch.setattr(hub_link, "ready", lambda state=None: False)
    assert cli_events.observe([row("working")]) == 0 and not state.exists()
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    settings.update(cli_events=False)
    assert not settings.cli_events() and cli_events.observe([row("working")]) == 0
    settings.update(cli_events=True)
    cli_events.observe([row("working")])
    stamp = state.stat().st_mtime_ns
    cli_events.observe([row("working")])
    assert state.stat().st_mtime_ns == stamp and not posts()


def test_changed_file_count_comes_from_git_and_tick_calls_observe(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("x")
    (repo / "b.txt").write_text("y")
    cli_events.observe([row("working", cwd=str(repo))])
    cli_events.observe([row("exited", cwd=str(repo))])
    body = posts()[0]["body"]
    assert body["changed"] == 2 and body["text"].endswith("終了・変更 2 ファイル")
    (repo / ".git" / "config").write_text("[core]\n\tfsmonitor = /bin/sh -c 'touch " + str(tmp_path / "ran") + "'\n")      # 設定で別のプログラムを起こすリポジトリ
    assert cli_events._changed(str(repo)) in (2, None) and not (tmp_path / "ran").exists()      # noqa: SLF001 - 守りが設定を効かなくする（か、git を動かさない）。どちらでも、そのプログラムは起きない
    from app.commander import resume

    assert "cli_events.observe(rows)" in inspect.getsource(resume.tick)


def test_console_gets_aonexis_tools_only_when_switched_on(monkeypatch):
    import shlex

    from app.commander import consoles
    from app.commander.accounts import CLIS

    monkeypatch.delenv("CONTROL_DECK_BOARD_CONSOLE_TOOLS", raising=False)
    assert consoles._aonexis_tools("claude") == "" and consoles._aonexis_tools("codex") == ""      # noqa: SLF001 - 既定は今のまま
    plain, _ = consoles._command_for(CLIS["codex"], "/x/work", 1, resume=True)      # noqa: SLF001
    monkeypatch.setenv("CONTROL_DECK_BOARD_CONSOLE_TOOLS", "1")
    claude = shlex.split(consoles._aonexis_tools("claude"))      # noqa: SLF001
    spec = json.loads(claude[1])["mcpServers"]["aonexis"]
    assert claude[0] == "--mcp-config" and spec["command"].endswith("/deck.sh") and spec["args"] == ["addon", "mcp", "--with", "board,work"]
    codex, _ = consoles._command_for(CLIS["codex"], "/x/work", 1, resume=True)      # noqa: SLF001
    parts = shlex.split(codex.replace(plain.rsplit(" resume --last", 1)[0], "", 1))
    assert parts[:2] == ["-c", f"mcp_servers.aonexis.command={json.dumps(spec['command'])}"] and parts[3] == 'mcp_servers.aonexis.args=["addon", "mcp", "--with", "board,work"]'
    assert parts[-2:] == ["resume", "--last"] and "--strict-mcp-config" not in codex
    assert consoles._aonexis_tools("gemini") == ""      # noqa: SLF001

