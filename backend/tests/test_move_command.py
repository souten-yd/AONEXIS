"""目的: 司令塔を別の機械へ移す台本（tools/move-command.py）が、試しでは何も変えず、本番でも 2 台を同時に表にせず、写し漏れたまま進まないこと。
評価: --run が無ければ、読む口（GET）とログインのほかは呼ばず、元の機械の停止・起動の命令も流さない。写した後に書かれた会話があれば、元を起こして写し直し、3 回続けば止まる。
先の交代に失敗したら、元を起こさずに止まる。起こした元が控えにならなければ、また止める。先に届かないまま元だけを表にするには、人の確かめが要る。2 段階認証の利用者でも入れる。設定が他人に読める形なら断る。件数は、止まっている DB でも読むだけで数える。
対象: feature:standby, file:tools/move-command.py
根拠: 2026-12-31 の依頼「試しに流せる形を既定に」「どの段からでも戻せる」。docs/PLAN-mac-command-server.md。
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "move-command.py"
CONFIG = {"from_url": "https://old.test", "to_url": "http://127.0.0.1:1", "node": "new", "from_shell": ["false"], "from_data": "/old", "to_data": "/new", "from_stop": "STOP", "from_start": "START"}


@pytest.fixture
def tool():
    spec = importlib.util.spec_from_file_location("move_command", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _state(role: str, epoch: int = 1) -> dict:
    return {"version": "v1", "schema": "s1", "role": role, "epoch": epoch, "problem": "", "last_swap": {},
            "commander": {"last_copy": None, "work": {}, "back": {}}, "standby": {"permit": None, "requests": [], "work": {}}}


@pytest.fixture
def move(tool, monkeypatch):
    """元が表・先が控えの 2 台。呼んだ口と、元の機械で流した命令を calls に残す。"""
    calls: list[str] = []

    def make(run: bool, late: list[dict]) -> object:
        made = tool.Move(CONFIG, run)
        states = {made.old.label: _state("active"), made.new.label: _state("standby")}

        def call(deck, method, path, body=None, **_kw):
            calls.append(f"{method} {path}")
            return states[deck.label]

        monkeypatch.setattr(tool.Deck, "call", call)
        monkeypatch.setattr(tool.Deck, "alive", lambda _deck: True)
        monkeypatch.setattr(tool.Deck, "like", lambda _deck, _other: None)
        monkeypatch.setattr(made, "shell", lambda command, stdin="": calls.append(command) or "")
        monkeypatch.setattr(made, "_copy", lambda: calls.append("COPY") or {"id": "c1", "made_at": 1.0})
        monkeypatch.setattr(made, "rows", lambda _old, since=None: {"rows": {"conversations": 3}, "late": late.pop(0) if since else {}})
        return made

    make.calls = calls
    return make


@pytest.mark.parametrize("stage", ["copy", "switch"])
def test_a_trial_changes_nothing(move, stage):
    getattr(move(False, []), stage)()
    assert set(move.calls) == {"GET /standby"}


def test_what_was_written_after_the_copy_is_copied_again(tool, move, monkeypatch):
    made = move(True, [{"conversations": 1}, {"conversations": 0}])
    monkeypatch.setattr(made, "_take_over", lambda _copy: move.calls.append("TAKE"))
    monkeypatch.setattr(made, "wait", lambda *_a: True)
    made.switch()
    assert [call for call in move.calls if call.isupper() and " " not in call] == ["COPY", "STOP", "START", "COPY", "STOP", "TAKE", "START"]


def test_endless_writing_stops_with_the_old_machine_running(tool, move, monkeypatch):
    made = move(True, [{"chat_messages": 1}] * 3)
    monkeypatch.setattr(made, "_take_over", lambda _copy: pytest.fail("写し漏れたまま進んだ"))
    with pytest.raises(tool.Stop):
        made.switch()
    assert move.calls[-1] == "START"


def test_a_failed_take_over_leaves_the_old_machine_stopped(tool, move, monkeypatch):
    made = move(True, [{}])

    def fail(_copy: str) -> None:
        raise tool.Stop("入れ替えに失敗")

    monkeypatch.setattr(made, "_take_over", fail)
    with pytest.raises(tool.Stop):
        made.switch()
    assert "STOP" in move.calls and "START" not in move.calls


def test_the_old_machine_is_stopped_again_when_both_would_lead(tool, move, monkeypatch):
    """起こした元が控えにならなければ、2 台が同時に表のままにせず、元をまた止める。"""
    made = move(True, [{}])
    monkeypatch.setattr(made, "_take_over", lambda _copy: None)

    def wait(what: str, *_a) -> bool:
        raise tool.Stop(what)

    monkeypatch.setattr(made, "wait", wait)
    monkeypatch.setattr(made, "up", lambda _deck: None)
    with pytest.raises(tool.Stop, match="控えになりません"):
        made.switch()
    assert [call for call in move.calls if call in ("STOP", "START")] == ["STOP", "START", "STOP"]


@pytest.mark.parametrize("answer", ["", "止めた"])
def test_leading_alone_needs_the_other_side_to_be_stopped(tool, monkeypatch, answer):
    """先に届かないときは、人が「止めた」と入力するまで、元を表にしない。"""
    made, sent = tool.Move(CONFIG, True), []

    def call(_deck, method, path, body=None, **_kw):
        if path == "/standby/resume":
            sent.append(body)
            if not body.get("force"):
                raise tool.Stop("届かない", "peer_unreachable")
        return _state("standby")

    monkeypatch.setattr(tool.Deck, "call", call)
    monkeypatch.setattr(tool.Deck, "alive", lambda _deck: True)
    monkeypatch.setattr(made, "login", lambda *_decks: None)
    monkeypatch.setattr("builtins.input", lambda _ask: answer)
    if answer:
        made.alone()
        assert sent == [{}, {"force": True}]
    else:
        with pytest.raises(tool.Stop, match="何も変えていません"):
            made.alone()
        assert sent == [{}]


def test_login_asks_for_the_second_factor(tool, monkeypatch, client):
    """2 段階認証の利用者は 6 桁を聞く。打ち間違いは聞き直し、有効なログインがあれば聞かない。本物のログインの口へ、作り物の利用者で流す。"""
    import pyotp

    from app.auth import totp
    from app.bootstrap import create_admin
    from app.database import SessionLocal
    from app.models import User

    secret = totp.generate_secret()
    with SessionLocal() as db:
        name, password = "mover", "作り物の合言葉-0123456789"
        create_admin(db, name, password)
        user = db.query(User).filter_by(username=name).one()
        totp.store_secret(user, secret)
        user.totp_enabled = True
        db.commit()

    def call(deck, method, path, body=None, **_kw):
        response = client.request(method, "/api/v1" + path, json=body, headers={"X-Requested-With": "ControlDeck"})
        if response.status_code >= 400:
            detail = response.json()["detail"]
            raise tool.Stop(f"{deck.label}: {detail}", detail if isinstance(detail, str) else detail["code"])
        return response.json()

    monkeypatch.setattr(tool.Deck, "call", call)
    codes, asked = ["000000", pyotp.TOTP(secret).now()], []
    monkeypatch.setattr(tool.getpass, "getpass", lambda text: asked.append(text) or codes.pop(0))
    deck = tool.Deck("元の機械", "https://old.test")
    deck.login(name, password)
    assert len(asked) == 2 and deck.standby()["role"] == "active"
    deck.like(deck)
    assert len(asked) == 2


def test_a_config_others_can_read_is_refused(tool, tmp_path):
    path = tmp_path / "move.json"
    path.write_text(json.dumps(CONFIG))
    path.chmod(0o644)
    with pytest.raises(tool.Stop, match="600"):
        tool.load(path)
    path.chmod(0o600)
    assert tool.load(path) == CONFIG
    with pytest.raises(tool.Stop, match="from_stop"):
        tool.Move({**CONFIG, "from_stop": ""}, False)


def test_rows_are_counted_without_writing(tool, tmp_path):
    with sqlite3.connect(tmp_path / "control-deck.db") as db:
        db.execute("PRAGMA journal_mode=WAL")
        for name in ("users", "chat_references", "companion_devices"):
            db.execute(f"CREATE TABLE {name} (id)")
        for name in ("conversations", "chat_messages", "workflows"):
            db.execute(f"CREATE TABLE {name} (id, updated_at)")
        db.executemany("INSERT INTO conversations VALUES (?, ?)", [(1, "2026-12-31 10:00:00.000000"), (2, "2026-12-31 12:00:00.000000")])
    db.close()
    before = sorted(path.name for path in tmp_path.iterdir())
    done = subprocess.run([sys.executable, "-I", "-", str(tmp_path), "2026-12-31 11:00:00"], input=tool.COUNT, capture_output=True, text=True, check=True)
    got = json.loads(done.stdout)
    assert got["rows"]["conversations"] == 2 and got["late"] == {"conversations": 1, "chat_messages": 0, "workflows": 0}
    assert got["rows"]["knowledge/news"] is None and sorted(path.name for path in tmp_path.iterdir()) == before
