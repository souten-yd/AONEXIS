"""ほかの機械に許す物のうち、端末だけを別に選べる（docs/one-desk.md の「許可」）。

目的: 画面の許可（desk）だけの相手に、この機械の端末は 1 つも開かないこと。前から許してある相手は、人が選ぶまで前のまま（黙って広げない・黙って切らない）で、版を戻しても広がらないこと。
評価: 通す道の表の全部の行を、許しの 4 通り（無し・desk だけ・desk と端末・取り消した後）× OpenCode を箱で動かすか の 2 通りで、本物の HTTP の口から叩く。端末を作る関数を呼ぶ所の数を固定し、増えたら落ちる。
  記録は、前の版のコードそのもの（タグがある所では git show で取り出した物、無ければ同じ読み方の写し）にも読ませる。
対象: file:backend/app/addons/desk.py, file:backend/app/addons/lending.py, file:backend/app/addons/lending_router.py, file:backend/app/addons/desk_started.py, file:backend/app/addons/at.py, file:backend/app/cli.py, feature:one-desk
根拠: 2027-01-02 の改修の段 S1（ほかの機械に許す物から、端末を分ける）。利用者は、司令塔の画面から推論 PC の端末とプロジェクトを毎日使っている。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_desk import AT, LEND, Slow, audits, closing, code, echo, served, socket, two, until  # noqa: F401 - served・two は fixture
from tests.test_desk_hostile import Held, checked  # noqa: F401 - checked は fixture

OLD = "ControlDeck_v0.488"                  # 端末を分ける前の版
ROOT = Path(__file__).resolve().parents[2]
ADMIN = "/api/v1/addon-lending"


def kept(tmp_path) -> dict:
    """記録のファイルの、ただ 1 つの行。"""
    [row] = json.loads((tmp_path / "addon-lending/borrowers.json").read_text())["borrowers"]
    return row


def as_before(two, tmp_path, **changes) -> dict:          # noqa: F811
    """前の版が書いた記録にする（desk だけがあり、shell は無い）。"""
    row = {key: value for key, value in kept(tmp_path).items() if key != "shell"} | {"desk": True} | changes
    (tmp_path / "addon-lending/borrowers.json").write_text(json.dumps({"borrowers": [row]}))
    return row


def shown(two) -> dict:          # noqa: F811
    return two.http.get(ADMIN).json()["borrowers"][0]


# ---------------------------------------------------------------- 表
NEEDS = {"": set(), "desk": {"desk", "box"}, "both": {"desk", "box", "shell"}}


@pytest.mark.parametrize("isolation", ["box", "host"])
@pytest.mark.parametrize("given", ["", "desk", "both", "gone"])
def test_every_row_opens_only_with_its_permission(two, monkeypatch, given, isolation):          # noqa: F811
    """表の全部の行 × 許し × OpenCode を箱で動かすか。箱を使わない機械では、OpenCode の会話の行も端末の許可が要る。"""
    from app.addons import desk, lending
    from app.integrations.opencode import provider

    async def app(scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.accept"})
            return await send({"type": "websocket.close", "code": 1000})
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"[]" if scope["path"].endswith(("conversations", "jobs")) else b"{}"})

    monkeypatch.setattr(desk, "_app", app)
    monkeypatch.setattr(desk, "_guard", lambda *_a: None)
    monkeypatch.setattr(desk, "need_lent", lambda *_a: None)
    monkeypatch.setattr(provider, "isolation_mode", lambda: isolation)
    monkeypatch.setattr(lending, "_audit", lambda *_a, **_k: None)          # 数百行を、監査に残さない
    headers = two.lend()
    if given == "gone":
        two.http.delete(f"{ADMIN}/{two.id}")
    else:
        two.allow(work=True, desk=bool(given), shell=given == "both")
    open_ = set(NEEDS.get(given, ()))
    if isolation == "host" and given == "desk":
        open_.discard("box")
    wrong = []
    for kind, method, shape, _pattern in desk._TABLE:
        path = re.sub(r"\{[^}]+\}", "x1", shape)
        if method == "WS":
            r = two.http.post(f"{LEND}/sockets", json={"path": path}, headers=headers)
        else:
            r = two.http.request(method, f"{LEND}/api", headers={**headers, desk.PLACE: path}, **({} if method == "GET" else {"content": b"{}"}))
        why = "" if r.status_code == 200 else str(r.status_code) if method == "HEAD" else code(r)
        refusal = {"gone": "lend_not_approved", "": "lend_not_allowed"}.get(given, "desk_shell_not_allowed")
        if why != ("" if kind in open_ else "403" if method == "HEAD" else refusal):
            wrong.append((kind, method, shape, why))
    assert not wrong and {kind for kind, *_rest in desk._TABLE} == set(desk.KINDS)


def test_a_row_without_its_kind_stops_the_start():
    """要る許可を書き忘れた行は、黙って通さず、読み込みで落ちる。"""
    from app.addons import desk

    assert desk._table("desk GET a/b")[0][:3] == ("desk", "GET", "a/b")
    for line in ("GET a/b", "GET POST a/b", "open GET a/b", "desk a/b"):
        with pytest.raises(ValueError, match="許可の種類"):
            desk._table(line)


# 端末を作る関数を呼ぶ所の全部と、ほかの機械へ開いている、そこへ届く道。増やすときは、表の種類を shell にしてから、ここへ足す
MAKERS = {"gitrepos/router.py": ("gitrepos/login-terminal",), "commander/consoles.py": ("commander/consoles",), "terminals/run.py": ("terminals/run",),
          "terminals/router.py": ("terminals",), "integrations/opencode/router.py": ("opencode/sessions",)}


def test_every_way_to_make_a_terminal_needs_the_terminal_permission():
    from app.addons import desk, desk_started

    calls = [path.relative_to(ROOT / "backend/app").as_posix() for path in (ROOT / "backend/app").rglob("*.py")
             for _ in re.findall(r"\b(?:manager|terminals)\.create_session\(", path.read_text(encoding="utf-8"))]
    assert sorted(calls) == sorted(MAKERS)
    kinds = {(method, shape): kind for kind, method, shape, _pattern in desk._TABLE}
    assert {kinds["POST", shape] for shapes in MAKERS.values() for shape in shapes} == {"shell"}
    assert {kinds["POST", shape] for shape, (kind, _name) in desk_started._STARTS.items() if kind == "terminal"} == {"shell"}
    assert all(kind == "shell" for (_method, shape), kind in kinds.items() if shape.startswith("terminals"))          # 打つ・つなぐ・閉じる


# ---------------------------------------------------------------- 前からの許し
def test_an_earlier_permission_stays_as_it_was_until_someone_chooses(two, tmp_path):          # noqa: F811
    """更新しただけでは、記録も使える物も変わらない。画面が印を出し、更新の前から開いていた画面で保存しても、そのまま。"""
    from app.addons import lending

    as_before(two, tmp_path, last_used_at=time.time())
    before = (tmp_path / "addon-lending/borrowers.json").read_bytes()
    assert two.ask("GET", "terminals").status_code == 200 and two.ask("GET", "files/roots").status_code == 200
    assert (shown(two)["desk"], shown(two)["shell"], shown(two)["carried"]) == (True, True, True)
    assert (tmp_path / "addon-lending/borrowers.json").read_bytes() == before
    notices = lambda: [row for row in two.http.get("/api/v1/home-notices").json()["items"] if row["key"] == f"lend-shell:{two.id}"]          # noqa: E731
    [notice] = notices()
    assert notice["to"] == "/settings/nodes" and len(notice["key"]) <= 80
    two.allow(desk=True, work=True)                          # shell を知らない画面
    assert shown(two)["carried"] and two.ask("GET", "terminals").status_code == 200 and kept(tmp_path)["desk"] is True and not kept(tmp_path)["shell"]
    for choice in (True, False):
        two.allow(desk=True, shell=choice)
        lending.reset_for_tests()                            # 起動し直しても同じ
        assert (shown(two)["desk"], shown(two)["shell"], shown(two)["carried"]) == (True, choice, False) and not notices()
        assert two.ask("GET", "terminals").status_code == (200 if choice else 403) and two.ask("GET", "files/roots").status_code == 200
    two.allow(desk=True)                                     # 外した後に、知らない画面で保存しても、戻らない
    assert two.ask("GET", "terminals").status_code == 403


@pytest.mark.parametrize("read", ["code", "copy"])
def test_the_version_before_opens_nothing_it_was_not_given(two, tmp_path, read):          # noqa: F811
    """版を戻しても広がらない。前の版が書き直した後に、また新しい版へ上げても広がらない。"""
    from app.addons import lending

    def older() -> tuple[bool, object]:
        """前の版が読む desk と、desk を選び直す関数。"""
        if read == "copy":                                   # 前の版の _borrowers・change と同じ読み書き
            row = {**dict.fromkeys(("teams", "work", "desk", "power"), False), **kept(tmp_path)}

            def change(desk: bool) -> None:
                (tmp_path / "addon-lending/borrowers.json").write_text(json.dumps({"borrowers": [{**row, "addons": [], "teams": False, "work": True, "desk": desk, "power": False}]}))
            return bool(row["desk"]), change
        given = subprocess.run(["git", "show", f"{OLD}:backend/app/addons/lending.py"], cwd=ROOT, capture_output=True, text=True)
        if given.returncode:
            pytest.skip("前の版のタグが無い（浅い取り出し）")
        place = tmp_path / "lending_before.py"
        place.write_text(given.stdout, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("lending_before", place)
        module = sys.modules["lending_before"] = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        finally:
            del sys.modules["lending_before"]
        session = asyncio.run(module.open_session(two.lend()["X-Control-Deck-Lend"]))
        return bool(session.desk), lambda desk: asyncio.run(module.change(two.id, [], desk=desk, work=True))

    two.allow(desk=True, shell=True)
    assert older()[0] is True                                # 端末まで許した相手は、前の版でも同じに使える
    two.allow(desk=True, shell=False, work=True)
    allowed, change = older()
    assert allowed is False                                  # 前の版の desk は端末を含むので、開かない
    change(False)
    lending.reset_for_tests()
    assert (shown(two)["desk"], shown(two)["shell"]) == (False, False)
    two.allow(desk=True, shell=False, work=True)
    older()[1](False)
    assert two.ask("GET", "files/roots").status_code == 403          # 前の版で切った物が、上げ直しただけで生き返らない
    older()[1](True)                                         # 前の版で入れた desk は、端末を含む。新しい版は、そのまま使わせて、聞き直す
    assert (shown(two)["desk"], shown(two)["shell"], shown(two)["carried"]) == (True, True, True)


# ---------------------------------------------------------------- 端末だけを外す
def test_taking_the_terminal_away_leaves_everything_else(two, checked, monkeypatch):          # noqa: F811
    """相手が開いた端末と、開いている流れは止まる。持ち主の端末・流れているファイル・送っている途中の本文は止まらない。外す前に、止まる数を言う。"""
    from app.addons import desk
    from app.terminals.manager import manager

    own = two.http.post("/api/v1/terminals", json={}).json()["id"]
    theirs = two.ask("POST", "terminals", json={}).json()["id"]
    try:
        until(lambda: shown(two)["shell_open"] == {"端末": 1} == shown(two)["desk_open"])
        target = two.folder / "途中.txt"
        sending = Held(two, "PUT", f"{LEND}/api", json.dumps({"path": str(target), "content": "x"}).encode(), "files/text")
        refused = Held(two, "POST", f"{LEND}/api", b"{}", "terminals")
        count = len(checked)
        real, slow = desk._app, Slow(5004)

        async def app(scope, receive, send):
            await (echo if scope["type"] == "websocket" else slow if scope["path"].endswith("files/download") else real)(scope, receive, send)

        monkeypatch.setattr(desk, "_app", app)

        async def typing() -> tuple[int, str]:
            async with socket(two, f"terminals/{theirs}/connect") as ws:
                await ws.send("a")
                await ws.recv()
                await asyncio.to_thread(two.allow, desk=True, shell=False)
                return await closing(ws)

        with two.http.stream("GET", f"{AT}/files/download", headers={"Accept-Encoding": "identity"}) as r:
            chunks = r.iter_raw()
            next(chunks)
            assert len(checked) > count
            assert asyncio.run(typing()) == (4403, "desk_shell_not_allowed")
            slow.go.set()
            assert b"".join(chunks).endswith(b"last")
        sending.line.sendall(sending.rest)
        with sending.line, sending.line.makefile("rb") as stream:
            assert int(stream.read().split()[1]) < 300
        assert target.read_text() == "x" and refused.finish() == (403, "desk_shell_not_allowed")
        assert manager.session_exists(own) and not manager.session_exists(theirs) and shown(two)["desk_open"] == {}
        assert desk.in_use()                                 # まだ使っている相手がいる
        refusal = two.ask("POST", "terminals/run", json={"command": "true"})
        assert (refusal.status_code, code(refusal)) == (403, "desk_shell_not_allowed") and "推論 PC" in refusal.json()["detail"]["message"]
        [row] = two.http.get("/api/v1/at").json()
        assert row["state"] == "ready" and "推論 PC" in row["shell_refusal"] and "端末と CLI" in row["shell_refusal"]
        assert [meta["shell"] for _name, _result, meta in audits("addon.lend.change")][-1] is False
        two.allow(desk=True, shell=True)
        assert two.http.get("/api/v1/at").json()[0]["shell_refusal"] == ""
    finally:
        for one in (own, theirs):
            manager.kill_session(one)


@pytest.mark.parametrize("isolation", ["box", "host"])
def test_what_was_started_with_the_terminal_permission_ends_with_it(two, monkeypatch, isolation):          # noqa: F811
    """箱を使わない機械で相手が送った会話は、端末の許可で始まっているので、外すと止まる。箱の中の会話は続く。"""
    from app.addons import desk, desk_started
    from app.integrations.opencode import provider

    stopped = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 201, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"assistant_message_id": "m1"}'})

    async def stop(row):
        stopped.append(row["key"])

    monkeypatch.setattr(provider, "isolation_mode", lambda: isolation)
    monkeypatch.setattr(desk, "_app", app)
    monkeypatch.setitem(desk_started._KINDS, "talk", ("AI の返事", lambda _row: "job", stop))
    assert two.ask("POST", "chat/conversations/none/send", json={}).status_code == 201
    until(lambda: shown(two)["desk_open"] == {"AI の返事": 1})
    assert shown(two)["shell_open"] == ({"AI の返事": 1} if isolation == "host" else {})
    two.allow(desk=True, shell=False)
    assert stopped == (["m1"] if isolation == "host" else [])
    after = two.ask("POST", "chat/conversations/none/send", json={})
    assert after.status_code == (403 if isolation == "host" else 201)
    if isolation == "host":
        assert code(after) == "desk_shell_not_allowed" and "箱を使わない設定" in after.json()["detail"]["message"]


# ---------------------------------------------------------------- 既定
def test_the_terminal_is_off_unless_chosen(two):          # noqa: F811
    from app.addons.lending_router import LendBody

    assert LendBody.model_validate({"desk": True}).shell is False
    for method, place in (("PUT", f"{ADMIN}/{two.id}"), ("POST", "/api/v1/link/window")):          # 端末だけは選べない
        assert two.http.request(method, place, json={"addons": [], "shell": True}).status_code == 422
    assert shown(two)["shell"] is True


@pytest.mark.parametrize(("words", "given"), [
    ([], {"teams", "work", "desk", "power"}), (["--with", "shell"], {"teams", "work", "desk", "shell", "power"}), (["--without", "desk", "power"], {"teams", "work"}),
    (["--with", "shell", "--without", "power"], {"teams", "work", "desk", "shell"}), (["--without", "power", "--with", "shell"], {"teams", "work", "desk", "shell"}),
    (["--with", "shell", "--without", "desk"], None), (["--with", "shell", "--without", "shell"], None), (["--with"], None), (["--without", "x"], None), (["shell"], None)])
def test_the_command_that_shows_a_number_leaves_the_terminal_off(monkeypatch, capsys, words, given):
    """画面の無い機械の命令でも、端末は書いたときだけ許す。切のときは、何が使えないかを言う。"""
    import getpass

    import httpx

    from app import cli

    sent = []

    def request(_self, method, path, **body):
        if path == "/link/window":
            sent.append(body["json"])
        return httpx.Response(200, json={"addons": [], "code": "123456", "expires_in": 600})

    monkeypatch.setattr(getpass, "getpass", lambda *_a: "x")
    monkeypatch.setattr(httpx.Client, "request", request)
    if given is None:
        with pytest.raises(SystemExit):
            cli._link_code("admin", words)
        return
    cli._link_code("admin", words)
    assert {name for name, on in sent[0].items() if on is True} == given
    assert ("--with shell" in capsys.readouterr().out) is ("shell" not in given)
