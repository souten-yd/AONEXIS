"""目的: 司令塔を別の機械へ移す台本（tools/move-command.py）が、試しでは何も変えず、本番でも 2 台を同時に表にせず、写し漏れたまま進まないこと。
評価: --run が無ければ、読む口（GET）とログインのほかは呼ばず、元の機械の停止・起動の命令も流さない。写した後に書かれた物（会話・知識・ニュース・記憶・設定）があれば、元を起こして写し直し、3 回続けば止まる。
答えが 1 回遅れただけで止まらない。元を止めた後のどこで止まっても、back で戻せることを出す。暗号化されていない道へは、パスワードを送らない。先の交代に失敗したら、元を起こさずに止まる。起こした元が控えにならなければ、また止める。先に届かないまま元だけを表にするには、人の確かめが要る。2 段階認証の利用者でも入れる。設定が他人に読める形なら断る。件数は、止まっている DB でも読むだけで数える。
対象: feature:standby, file:tools/move-command.py
根拠: 2026-12-31 の依頼「試しに流せる形を既定に」「どの段からでも戻せる」。docs/PLAN-mac-command-server.md。
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from tests.conftest import only_in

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
            "commander": {"peer": None, "last_copy": None, "work": {}, "back": {}}, "standby": {"permit": None, "requests": [], "work": {}}}


@pytest.fixture
def move(tool, monkeypatch):
    """元が表・先が控えの 2 台。呼んだ口と、元の機械で流した命令を calls に残す。"""
    calls: list[str] = []

    def make(run: bool, late: list[list[str]]) -> object:
        made = tool.Move(CONFIG, run)
        states = {made.old.label: _state("active"), made.new.label: _state("standby")}

        def call(deck, method, path, body=None, **_kw):
            calls.append(f"{method} {path}")
            return states[deck.label]

        monkeypatch.setattr(tool.Deck, "call", call)
        monkeypatch.setattr(tool.Deck, "alive", lambda deck: deck is made.new or next((call for call in reversed(calls) if call in ("STOP", "START")), "START") == "START")
        monkeypatch.setattr(tool.Deck, "like", lambda _deck, _other: None)
        monkeypatch.setattr(made, "shell", lambda command, stdin="": calls.append(command) or "")
        monkeypatch.setattr(made, "_copy", lambda: calls.append("COPY") or {"id": "c1", "made_at": 1.0})
        monkeypatch.setattr(made, "rows", lambda _old: {"conversations": 3})
        monkeypatch.setattr(made, "missed", lambda _copy: late.pop(0))
        made.states = states
        return made

    make.calls = calls
    return make


@pytest.mark.parametrize("stage", ["copy", "switch"])
def test_a_trial_changes_nothing(move, stage):
    getattr(move(False, []), stage)()
    assert set(move.calls) == {"GET /standby"}


def test_what_was_written_after_the_copy_is_copied_again(tool, move, monkeypatch):
    made = move(True, [["memory/memory.sqlite3 の memories"], []])
    monkeypatch.setattr(made, "_take_over", lambda _copy: move.calls.append("TAKE"))
    monkeypatch.setattr(made, "wait", lambda *_a: True)
    made.switch()
    assert [call for call in move.calls if call.isupper() and " " not in call] == ["COPY", "STOP", "START", "COPY", "STOP", "TAKE", "START"]


def test_endless_writing_stops_with_the_old_machine_running(tool, move, monkeypatch):
    made = move(True, [["news/settings.json"]] * 3)
    monkeypatch.setattr(made, "_take_over", lambda _copy: pytest.fail("写し漏れたまま進んだ"))
    with pytest.raises(tool.Stop):
        made.switch()
    assert move.calls[-1] == "START"


def test_a_failed_take_over_leaves_the_old_machine_stopped(tool, move, monkeypatch):
    made = move(True, [[]])

    def fail(_copy: str) -> None:
        raise tool.Stop("入れ替えに失敗")

    monkeypatch.setattr(made, "_take_over", fail)
    with pytest.raises(tool.Stop):
        made.switch()
    assert "STOP" in move.calls and "START" not in move.calls


def test_the_old_machine_is_stopped_again_when_both_would_lead(tool, move, monkeypatch):
    """起こした元が控えにならなければ、2 台が同時に表のままにせず、元をまた止める。"""
    made = move(True, [[]])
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
            raise tool.Stop(f"{deck.label}: {detail}", detail if isinstance(detail, str) else detail["code"], response.status_code)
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


def ask(program: str, *words: str) -> dict:
    done = subprocess.run([sys.executable, "-I", "-", *words], input=program, capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def write(path: Path, *lines: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        for line in lines:
            db.execute(line)
        db.commit()


def test_rows_are_counted_without_writing(tool, tmp_path):
    write(tmp_path / "control-deck.db", *(f"CREATE TABLE {name} (id)" for name in ("users", "conversations", "chat_messages", "chat_references", "workflows", "companion_devices")),
          "INSERT INTO conversations VALUES (1), (2)")
    before = sorted(path.name for path in tmp_path.iterdir())
    got = ask(tool.COUNT, str(tmp_path))
    assert got["conversations"] == 2 and got["knowledge/news"] is None and sorted(path.name for path in tmp_path.iterdir()) == before


@pytest.fixture
def halves(tool, tmp_path):
    """止めた元のデータと、先に届いた同じ中身の写し。元の命令は、この機械でそのまま流す。"""
    old, copy = tmp_path / "old", tmp_path / "new/standby/copies/c1"
    for root in (old, copy / "files"):
        write(root / "control-deck.db", "CREATE TABLE conversations (id, updated_at)", "CREATE TABLE settings (name, value)", "CREATE TABLE sessions (id)", "CREATE TABLE jobs (id, state)",
              "INSERT INTO conversations VALUES (1, 'a')", "INSERT INTO settings VALUES ('x', '1')", "INSERT INTO jobs VALUES (1, 'running')")
        write(root / "news/news.sqlite3", "CREATE TABLE articles (id, body)", "INSERT INTO articles VALUES (1, '本文')")
        write(root / "memory/memory.sqlite3", "CREATE TABLE memories (id, text)", "INSERT INTO memories VALUES (1, '好み')")
        write(root / "knowledge/general.sqlite3", "CREATE TABLE documents (id, title)")
        for name in ("news/settings.json", "chat-uploads/a/b.txt"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("1")
    (copy / "copy.json").write_text("{}")
    (old / "nodes.json").write_text("この機械の物。写さない")
    made = tool.Move({**CONFIG, "from_shell": ["/bin/sh", "-c"], "from_data": str(old), "to_data": str(tmp_path / "new")}, True)
    made.data = old
    return made


@pytest.mark.parametrize("change, name", [
    (lambda old: write(old / "control-deck.db", "UPDATE settings SET value = '2'"), "control-deck.db の settings"),
    (lambda old: write(old / "news/news.sqlite3", "INSERT INTO articles VALUES (2, '次')"), "news/news.sqlite3 の articles"),
    (lambda old: write(old / "memory/memory.sqlite3", "UPDATE memories SET text = '別'"), "memory/memory.sqlite3 の memories"),
    (lambda old: write(old / "knowledge/general.sqlite3", "INSERT INTO documents VALUES (1, 't')"), "knowledge/general.sqlite3 の documents"),
    (lambda old: (old / "news/settings.json").write_text("2"), "news/settings.json"),
    (lambda old: (old / "chat-uploads/a/b.txt").unlink(), "chat-uploads/a/b.txt"),
])
def test_everything_copied_is_compared(halves, change, name):
    """写した後に変わった物は、会話でなくても、件数が同じでも見つける。"""
    assert halves.missed("c1") == []
    change(halves.data)
    assert halves.missed("c1") == [name]


def test_what_changes_by_itself_is_not_a_reason_to_copy_again(tool, halves):
    """ログイン中の印・Job の進み・写さない物の違いでは、写し直さない。写しが見つからなければ止まる。"""
    write(halves.data / "control-deck.db", "INSERT INTO sessions VALUES (1)", "UPDATE jobs SET state = 'done'")
    (halves.data / "nodes.json").write_text("変わった")
    (halves.data / "news/hub.json").write_text("毎分書く様子")
    assert halves.missed("c1") == []
    with pytest.raises(tool.Stop, match="写しがありません"):
        halves.missed("c2")


def test_a_big_database_is_compared_without_reading_it_all(tool, halves, monkeypatch):
    """大きい DB も、足した行・消した行・新しい時刻で違いを見つける。全文検索の内側の表は見ない。"""
    monkeypatch.setattr(tool, "PRINTS", tool.PRINTS.replace("200 * 2 ** 20", "0"))
    for root in (halves.data, halves.data.parent / "new/standby/copies/c1/files"):
        write(root / "news/news.sqlite3", "CREATE TABLE marks (id INTEGER PRIMARY KEY, read_at)", "INSERT INTO marks VALUES (1, 'a'), (2, 'a')", "CREATE VIRTUAL TABLE words USING fts5(body)")
    assert halves.missed("c1") == []
    write(halves.data / "news/news.sqlite3", "INSERT INTO words VALUES ('索引')")
    assert halves.missed("c1") == []
    for change in ("UPDATE marks SET read_at = 'b' WHERE id = 1", "DELETE FROM marks WHERE id = 1", "INSERT INTO marks VALUES (3, 'a')"):
        write(halves.data / "news/news.sqlite3", change)
        assert halves.missed("c1") == ["news/news.sqlite3 の marks"]


def _press(tool, move, monkeypatch, answers: list) -> object:
    """先が交代を受け付けた後、/standby の答えを順に返す。最後の答えは繰り返す。"""
    made = move(True, [[]])
    waiting = {**_state("standby"), "standby": {"permit": {"id": "p"}, "requests": [], "work": {"state": "running", "message": "支度"}}}
    seen = iter([waiting, *[{**waiting, **answer} if isinstance(answer, dict) else answer for answer in answers]])
    first = tool.Deck.call
    taken: list[str] = []

    def call(deck, method, path, body=None, **kw):
        first(deck, method, path, body, **kw)
        if path == "/standby/takeover":
            taken.append("TAKE")
            assert body["force"]
        if deck is made.new and taken and method == "GET":
            answer = next(seen, None) or {**waiting, "role": "active", "epoch": 2}
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return made.states[deck.label]

    monkeypatch.setattr(tool.Deck, "call", call)
    only_in(monkeypatch, tool, "time", sleep=lambda _seconds: None)
    return made


def test_one_slow_answer_is_not_a_restart(tool, move, monkeypatch):
    """支度の間に答えが途切れても、起動し直したと決めつけない。番号が増えて表になるまで待つ。"""
    made = _press(tool, move, monkeypatch, [tool.Stop("つながりません"), {}, tool.Stop("つながりません"), {}, {"role": "active", "epoch": 2}])
    monkeypatch.setattr(made, "_start_old", lambda: move.calls.append("START") or made.states.update({made.old.label: _state("standby", 2)}))
    made.switch()
    assert [call for call in move.calls if call in ("STOP", "START")] == ["STOP", "START"]


@pytest.mark.parametrize("answer, reason", [
    ({"standby": {"permit": None, "requests": [], "work": {"state": "failed", "message": "写しが壊れている"}}}, "写しが壊れている"),
    ({"last_swap": {"result": "returned", "reason": "起動に失敗"}}, "元のデータへ戻りました"),
])
def test_a_failed_swap_is_told_apart(tool, move, monkeypatch, capsys, answer, reason):
    made = _press(tool, move, monkeypatch, [answer])
    with pytest.raises(tool.Stop, match=reason):
        made.switch()
    assert "back を流してください" in capsys.readouterr().out and "START" not in move.calls


def test_the_new_machine_is_asked_again_until_it_agrees(tool, move, monkeypatch):
    """止まる知らせが届かなかったときは、先が「少し前まで表だった」と断る。断られた間は待ち、ほかの理由なら止まる。"""
    made, answers = move(True, []), [tool.Stop("まだ", "peer_active", 409), tool.Stop("まだ", "peer_active", 409), {}]

    def call(_deck, _method, path, body=None, **_kw):
        if path != "/standby/takeover":
            return _state("standby")
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(tool.Deck, "call", call)
    only_in(monkeypatch, tool, "time", sleep=lambda _seconds: None)
    monkeypatch.setattr(made, "_restarted", lambda *_a: None)
    made._take_over("c1")
    assert answers == []
    answers.append(tool.Stop("版が違う", "version_mismatch", 409))
    with pytest.raises(tool.Stop, match="版が違う"):
        made._take_over("c1")


@pytest.mark.parametrize("breaks", ["shell", "missed", "rows"])
def test_any_stop_after_the_old_machine_went_down_says_how_to_return(tool, move, monkeypatch, capsys, breaks):
    """止める命令・見くらべ・数えのどれが失敗しても、元は止めたままで、back で戻せると出す。"""
    made = move(True, [[]])

    def fail(*_a) -> None:
        raise tool.Stop("元の DB を数えられません")

    monkeypatch.setattr(made, breaks, fail)
    with pytest.raises(tool.Stop, match="数えられません"):
        made.switch()
    assert "back を流してください" in capsys.readouterr().out and "START" not in move.calls


@pytest.mark.parametrize("url, safe", [
    ("https://deck.test", True), ("http://127.0.0.1:8765", True), ("http://localhost:8765", True), ("http://[::1]:1", True), ("http://100.64.0.1:8765", True),
    ("http://192.168.1.4:8765", False), ("http://10.0.0.4", False), ("http://203.0.113.5", False), ("ftp://deck.test", False), ("deck.test", False),
])
def test_passwords_do_not_go_over_plain_http(tool, url, safe):
    """https・この機械の中・VPN の番地のほかは、ログインの前に断る。元にも先にも効く。"""
    for name in ("from_url", "to_url"):
        if safe:
            tool.Move({**CONFIG, name: url}, True)
        else:
            with pytest.raises(tool.Stop, match="住所"):
                tool.Move({**CONFIG, name: url}, True)


def test_the_reason_is_shown_when_it_stops(tmp_path):
    """止まった理由が画面に出て、終わりの番号が 0 でない。"""
    path = tmp_path / "move.json"
    path.write_text("{}")
    path.chmod(0o600)
    done = subprocess.run([sys.executable, str(TOOL), "status", "--config", str(path)], capture_output=True, text=True)
    assert done.returncode == 1 and "設定に足りない項目" in done.stderr
