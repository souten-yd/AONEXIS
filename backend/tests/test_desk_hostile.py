"""ほかの機械を手元の画面で使うとき、相手が敵意を持っていても・許可が途中で消えても、破れない（docs/one-desk.md）。

目的: 相手の答えが、手元の画面の生まれで動かず・手元の API を動かさず・メモリを使い切らないこと。取り消した後に、待たせておいた頼みも、始めておいた物も動かないこと。
評価: test_desk.py と同じ 2 役（本物の HTTP）。手元の側は、相手との通信だけを差し替えて、敵意のある答えを返す。貸す側は、本文を途中で止める・同時に頼む・中で失敗する頼みを、本物の口へ送る。
  ブラウザの読み違い（種類・304・転送）を本物の Chrome で開く確かめは別に行う（ここでは、ブラウザに渡る字を見る）。
対象: feature:one-desk, file:backend/app/addons/at.py, file:backend/app/addons/desk.py, file:backend/app/addons/desk_started.py, file:backend/app/addons/remote.py, file:backend/app/http_body.py, file:backend/app/addons/lending_router.py
根拠: 2026-12-28 の安全の確かめで、種類の細工・304・転送・終わらない答え・待たせた本文の 5 つが破れた。利用者「シームレスにつながっているように」（自分の機械でも、1 台が乗っ取られたときに、もう 1 台を守る）。
"""
from __future__ import annotations

import asyncio
import gzip
import json
import socket as sockets
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import httpx
import pytest

from tests.test_desk import AT, LEND, answer, audits, closing, code, echo, served, socket, two, until  # noqa: F401 - served・two は fixture

MIB = 1024 * 1024


@pytest.fixture()
def liar(two, monkeypatch):          # noqa: F811
    """相手の答えを、試験が決める（liar.reply）。頼みは liar.seen に残る。"""
    from app.models_mgmt import nodes

    said = SimpleNamespace(reply=None, seen=[])

    async def handle(request: httpx.Request) -> httpx.Response:
        said.seen.append(request)
        given = said.reply(request)
        if given.is_stream_consumed:                        # bytes で作った答えも、線から来る物と同じに、流れで渡す
            given = httpx.Response(given.status_code, headers=given.headers, stream=Pieces(given.content))
        return given

    async def quiet(_node: dict) -> None:
        return None

    monkeypatch.setattr(nodes, "http_client", lambda *_a, **_kw: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(nodes, "probe", quiet)              # 読めない断りの後の「寝たのか」の確かめ。次の頼みまで「応答なし」にしない
    return said


def marked(status: int = 200, content=b"", **headers) -> httpx.Response:
    from app.addons import desk

    return httpx.Response(status, headers={desk.MARK: "1", **{key.replace("_", "-"): value for key, value in headers.items()}}, content=content)


class Pieces(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self):
        yield self.body


class Endless:
    """終わらない答え（本当は 64 MiB で終わる）。どこまで読まれたかを数える。"""

    def __init__(self) -> None:
        self.read = 0

    async def __aiter__(self):
        while self.read < 64 * MIB:
            self.read += 65536
            yield b" " * 65536


# ---------------------------------------------------------------- 種類
@pytest.mark.parametrize("kind", ["application/json;,text/html", "text/plain;x=y, text/html", "image/png;,text/html;charset=utf-8", "application/pdf ;,image/svg+xml", "application/json, text/html",
                                  "text/html,", "json", "text/", "/html", "text/plain text/html", "te\xa0xt/plain"])
def test_a_kind_that_can_be_read_two_ways_becomes_plain_bytes(kind):
    """ブラウザは「,」の後ろを新しい種類として読む。1 つに読めない種類は、名前も中身も信じず、ただのバイト列として sandbox に入れる。"""
    from app.addons import at

    given = answer()
    given.headers = httpx.Headers([(b"content-type", kind.encode("latin-1"))])
    _status, headers = at._shown(given, "推論 PC", "http://192.168.1.2:8765", "/api/v1/at/pc/", "GET", "files/preview")
    assert headers["content-type"] == "application/octet-stream" and headers["content-security-policy"] == "sandbox"


def test_a_kind_is_rebuilt_from_what_was_read(two, liar):          # noqa: F811
    """判断に使った字だけで組み直す。知らない引数は落ち、XML として開かれる種類は画像の名前でも sandbox に入る。番号が 200 でなくても同じ。"""
    for given, shown, boxed in (("Text/Plain; Charset=\"UTF-8\"; x=text/html", "text/plain; charset=UTF-8", False), ("application/json;charset=utf-8", "application/json; charset=utf-8", False),
                                ("image/png; charset=a b", "image/png", False), ("image/x+xml", "image/x+xml", True), ("model/x3d+xml", "model/x3d+xml", True), ("application/rss+xml", "application/rss+xml", True)):
        for status in (200, 206, 404):
            liar.reply = lambda _request, status=status, given=given: marked(status, b"<script>", content_type=given)
            r = two.ask("GET", "files/preview")
            assert (r.status_code, r.headers["content-type"], "sandbox" in r.headers["content-security-policy"]) == (status, shown, boxed), given
    liar.reply = lambda _request: marked(200, b"<script>")               # 種類を言わない
    assert "content-type" not in (r := two.ask("GET", "files/preview")).headers and r.headers["content-security-policy"] == "sandbox"


def test_a_not_modified_answer_does_not_touch_what_the_browser_kept(two, liar):          # noqa: F811
    """304 の見出しは、ブラウザの控えの見出しを上書きする。種類も CSP も、手元の既定の CSP も付けず、200 のときに決めた sandbox を残す。"""
    liar.reply = lambda _request: marked(200, b"<script>", content_type="text/html", etag='"1"', cache_control="no-cache")
    assert two.ask("GET", "files/preview").headers["content-security-policy"] == "sandbox"
    liar.reply = lambda _request: marked(304, etag='"1"', content_type="text/html", content_security_policy="default-src *", cache_control="no-cache", content_disposition="inline")
    r = two.ask("GET", "files/preview", headers={"If-None-Match": '"1"'})
    assert liar.seen[-1].headers["if-none-match"] == '"1"' and r.status_code == 304 and r.headers["etag"] == '"1"'
    assert not {"content-type", "content-security-policy", "x-frame-options", "content-disposition"} & set(r.headers)
    assert "content-security-policy" in two.http.get("/api/v1/files/roots").headers          # ほかの答えには、今までどおり付く


# ---------------------------------------------------------------- 転送
AWAY = ["/api/v1/../../users", "/api/v1/../../../evil", "/api/v1/..//example.com", "http://desk.invalid/api/v1/%2e%2e/%2E%2e/users", "/api/v1/.%2e/x", "/api/v1/..\\..\\users", "/api/v1/a\\..\\..\\b",
        "/api/v1/\t../x", "\t//example.com/", " /api/v1/jobs", "/api/v1/files/%5c..%5cx", "//example.com/api/v1/x", "https://desk.invalid/api/v1/jobs", "http://desk.invalid:80/api/v1/jobs", "http://x@desk.invalid/api/v1/jobs",
        "/api/v1", "/api/v10/x", "../../../users", "http://[", "javascript:alert(1)", ""]


@pytest.mark.parametrize("place", AWAY)
def test_a_redirect_cannot_leave_the_machines_own_entries(place):
    """行き先は、解いた後の道で決める。字の上で /api/v1/ から始まっていても、手元の別の口へ出る物は断る。"""
    from app.addons import at
    from app.addons.remote import RemoteError

    given = answer(status=302)
    given.headers["location"] = place
    if place == "":                                         # 自分自身へ
        assert at._shown(given, "推論 PC", "", "/api/v1/at/pc/", "GET", "files/preview")[1]["location"] == "/api/v1/at/pc/files/preview"
        return
    with pytest.raises(RemoteError) as refused:
        at._shown(given, "推論 PC", "", "/api/v1/at/pc/", "GET", "files/preview")
    assert refused.value.code == "machine_redirect"


@pytest.mark.parametrize(("method", "status"), [(method, status) for method in ("POST", "PUT", "PATCH", "DELETE") for status in (301, 302, 303, 307, 308)])
def test_a_change_is_never_sent_on(two, liar, method, status):          # noqa: F811
    """307・308 は、方法も本文も手元の画面の印（X-Requested-With）も付けたまま送り直させる。変更の答えの転送は、行き先が正しくても通さない。"""
    liar.reply = lambda _request: marked(status, location="/api/v1/jobs")
    paths = {"POST": "files/copy", "PUT": "files/text", "PATCH": "files/rename", "DELETE": "files"}
    r = two.ask(method, paths[method], content=b"{}")
    assert (r.status_code, code(r), "location" in r.headers) == (502, "machine_redirect", False)


def test_redirects_of_a_running_app_stay_in_that_app():
    """動かしている Web アプリは、自分の鍵の道の中でだけ移れる。書き込んだ後に画面へ移る形は、GET で開き直す 303 にそろえる。"""
    from app.addons import at
    from app.addons.remote import RemoteError

    def go(method: str, status: int, place: str) -> tuple[int, str] | str:
        given = answer(status=status, location=place)
        try:
            shown, headers = at._shown(given, "推論 PC", "", "/api/v1/at/pc/", method, "project-view/r/7/key/a/b")
        except RemoteError as exc:
            return exc.code
        return shown, headers["location"]

    mine = "/project-view/r/7/key/c?x=1#y"
    assert go("GET", 307, mine) == (307, mine) and go("GET", 302, "../c") == (302, "/project-view/r/7/key/c")
    assert [go("POST", status, mine) for status in (301, 302, 303)] == [(303, mine)] * 3 and go("PUT", 303, mine) == (303, mine)
    for method, status, place in (("POST", 307, mine), ("POST", 308, mine), ("PUT", 302, mine), ("GET", 302, "/project-view/r/8/key/c"), ("GET", 302, "/project-view/r/7/other/"),
                                  ("GET", 302, "/project-view/r/7/key/../../../../api/v1/users"), ("GET", 302, "/project-view/r/7/key/%2e%2e/%2e%2e/8"), ("GET", 302, "/api/v1/at/pc/files/roots"), ("GET", 302, "/")):
        assert go(method, status, place) == "machine_redirect", (method, status, place)


# ---------------------------------------------------------------- 溜めて読む所
def test_an_endless_answer_is_dropped_at_the_limit(two, liar, monkeypatch):          # noqa: F811
    """溜めて読む所（鍵の入った答え・印の無い断り・JSON の口・取り寄せの断り）は、どれも 8 MiB で読むのをやめる。素通しの道は、溜めずに最後まで届く。"""
    from app.addons import remote
    from app.models_mgmt import nodes

    monkeypatch.setattr(nodes, "probe", lambda _node: pytest.fail("届いているのに、確かめに行った"))
    limit = remote.JSON_LIMIT + 65536
    for path, reply in (("project-lab/runs", lambda body: marked(200, body, content_type="application/json")), ("files/roots", lambda body: httpx.Response(500, content=body)),
                        ("files/roots", lambda body: httpx.Response(200, content=body))):
        endless = Endless()
        liar.reply = lambda _request, reply=reply, endless=endless: reply(endless)
        r = two.ask("GET", path)
        assert (r.status_code, code(r)) == (503, "machine_unreachable") and endless.read <= limit, path

    async def direct() -> None:
        for ask in (lambda link: link.call("GET", "/borrowers/me"), lambda link: link.check(httpx.Response(500, content=endless))):
            endless = Endless()
            liar.reply = lambda _request, endless=endless: httpx.Response(200, content=endless)
            async with remote.Link(nodes.get("pc")) as link:
                with pytest.raises(remote.RemoteError) as refused:
                    await ask(link)
            assert refused.value.code == "response_too_large" and endless.read <= limit

    asyncio.run(direct())
    endless = Endless()
    liar.reply = lambda _request: httpx.Response(200, content=endless)
    status, why, _ms = asyncio.run(nodes._get(nodes.http_client({}, ""), "http://192.168.1.2/health", {}, 5.0))          # 使えなくなったときに寝たのかを確かめる口
    assert status == 0 and "大きすぎ" in why and endless.read <= limit
    endless = Endless()
    liar.reply = lambda _request: marked(200, endless, content_type="application/octet-stream")
    assert len(two.ask("GET", "files/download").content) == endless.read == 64 * MIB


def test_a_packed_answer_is_opened_only_up_to_the_limit(two, liar):          # noqa: F811
    """圧縮は開いた後の大きさで数える。頼んでいない圧縮・壊れた圧縮・深すぎる入れ子も、500 にならず、読めない答えになる。"""
    from app.addons import desk

    bomb, small = gzip.compress(b"[" + b" " * (20 * MIB) + b"]"), gzip.compress(b'[{"a": "\xe5\xad\x97"}]')
    assert len(bomb) < 65536
    for body, packed in ((bomb, "gzip"), (b"x", "gzip"), (b"[]", "deflate"), (b"[]", "gzip, gzip")):
        for status, mark in ((200, {desk.MARK: "1"}), (500, {})):
            liar.reply = lambda _request, status=status, mark=mark, body=body, packed=packed: httpx.Response(status, headers={**mark, "content-type": "application/json", "content-encoding": packed}, stream=Pieces(body))
            r = two.ask("GET", "project-lab/runs")
            assert (r.status_code, code(r)) == (503, "machine_unreachable"), (packed, r.text[:200])
    liar.reply = lambda _request: httpx.Response(200, headers={desk.MARK: "1", "content-type": "application/json", "content-encoding": "gzip"}, stream=Pieces(small))
    assert two.ask("GET", "project-lab/runs").json() == [{"a": "字"}]
    liar.reply = lambda _request: httpx.Response(200, content=b"[" * 200000)
    assert two.http.get("/api/v1/at").json()[0]["state"] == "unreachable"


def test_a_long_line_that_arrives_slowly_is_searched_only_once():
    """相手が、改行の無い長い 1 行を少しずつ送る。届くたびに初めから改行を探し直さない（探し直すと、15 MB の後の 1 バイトずつ 10 万回で、手元の全体が 29 秒止まった）。
    切れ目がどこにあっても、行は同じに読める。生きている印（{}）は飛ばし、形の違う行と、上限を超えた行は断る。"""
    from app.addons import at

    class Told:
        def __init__(self, *chunks: bytes) -> None:
            self.chunks = chunks

        async def aiter_raw(self):
            for chunk in self.chunks:
                yield chunk

    async def read(*chunks: bytes) -> list[dict]:
        return [line async for line in at._lines(Told(*chunks))]

    whole = b'{"a": 1}\n{}\n{"b": "\xe5\xad\x97"}\n{"c": [1, 2]}\n'
    want = [{"a": 1}, {"b": "字"}, {"c": [1, 2]}]
    assert asyncio.run(read(whole)) == want and asyncio.run(read(*(whole[i:i + 1] for i in range(len(whole))))) == want
    for cut in range(1, len(whole)):                         # 改行の直前・直後・字の途中
        assert asyncio.run(read(whole[:cut], whole[cut:])) == want, cut
    assert asyncio.run(read(b'{"a": 1}\n{"b"', b': 2', b'}', b'\n{"c": 3}\n{"d"')) == [{"a": 1}, {"b": 2}, {"c": 3}]          # 終わっていない行は出さない

    head, drips = b'{"a": "' + b"x" * (at.LINE_LIMIT - 65536), 20000
    began = time.process_time()
    assert asyncio.run(read(head, *[b"x"] * drips, b'"}\n{"b": 1}\n'))[1:] == [{"b": 1}]
    assert time.process_time() - began < 1, "届くたびに、溜めた全部から探し直しています"          # 探し直さなければ 0.03 秒、探し直すと 5 秒を超える
    for bad in ((b"x" * (at.LINE_LIMIT + 1),), (b"[1]\n",), (b"{\n",)):
        with pytest.raises(ValueError):
            asyncio.run(read(*bad))


def test_the_keys_of_one_machine_are_limited(two, liar):          # noqa: F811
    """下見の鍵を際限なく渡されても、覚えるのは 1 台 1000 個まで。ほかの機械が渡した鍵は、押し出されも、取られもしない。"""
    from app.addons import at

    at._keys["theirs"] = ("other", time.monotonic() + 60)
    liar.reply = lambda _request: marked(200, json.dumps([f"/project-view/r/1/key{n}/" for n in range(3000)] + ["/project-view/r/1/theirs/"]).encode(), content_type="application/json")
    assert two.ask("GET", "project-lab/runs").status_code == 200
    mine = [key for key, (machine, _until) in at._keys.items() if machine == "pc"]
    assert len(mine) == at.KEYS_MAX and mine[-1] == "key2999" and at.whose("theirs") == "other"


@pytest.mark.parametrize("given", [b"[]", b"null", b"{}", b'{"token": ["a"], "expires_in": 60}', b'{"token": "abc", "expires_in": Infinity}', b'{"token": "abc", "expires_in": NaN}', b'{"token": "abc", "expires_in": 1e9}',
                                   b'{"token": "abc", "expires_in": -1}', b'{"token": "abc", "expires_in": "60"}', b"x"])
def test_a_preview_key_of_another_shape_is_not_kept(two, liar, given):          # noqa: F811
    from app.addons import at

    liar.reply = lambda _request: marked(200, given, content_type="application/json")
    r = two.ask("POST", "project-lab/projects/p/preview-token")
    assert (r.status_code, code(r)) == (503, "machine_unreachable") and not at._keys


# ---------------------------------------------------------------- WebSocket の行
def lines(*rows: object) -> bytes:
    return b"".join((row if isinstance(row, bytes) else json.dumps(row).encode()) + b"\n" for row in rows)


def talk(two, liar, *rows: object, **kw) -> tuple[list, int, str, str | None]:          # noqa: F811
    """相手が rows を流したときに、画面へ届いた物・閉じる番号・理由・決まった protocol。"""
    liar.reply = lambda request: marked(200, lines(*rows)) if request.url.path.endswith("/sockets") else httpx.Response(200, json={"ok": True})

    async def run():
        got = []
        async with asyncio.timeout(10), socket(two, "terminals/x1/connect", **kw) as ws:
            try:
                while True:
                    got.append(await ws.recv())
            except Exception:  # noqa: BLE001 - 閉じた
                return got, ws.close_code, ws.close_reason, ws.subprotocol

    return asyncio.run(run())


@pytest.mark.parametrize("rows", [([1, 2],), (b"null",), (b"x",), (b"[" * 200000,), ({"socket": "../../x"},), ({"socket": 5},), ({"socket": "abc"}, [1]), ({"socket": "abc"}, {"t": {"a": 1}}), ({"socket": "abc"}, {"b": "!!"}),
                                  ({"socket": "abc"}, {"b": 5}), ({"socket": "abc"}, {"other": 1})])
def test_a_line_of_another_shape_ends_the_socket_with_the_reason(two, liar, rows):          # noqa: F811
    """形の違う行は画面へ流さず、約束の番号（4503・machine_unreachable）で閉じる。"""
    assert talk(two, liar, *rows)[:3] == ([], 4503, "machine_unreachable")


def test_a_long_reason_and_a_strange_code_still_close(two, liar):          # noqa: F811
    """閉じる理由は 123 バイトまで。日本語の長い理由でも、番号は届く。"""
    got, number, reason, _protocol = talk(two, liar, {"socket": "abc"}, {"t": "a"}, {"close": 4321, "reason": "あ" * 120 + "\ud800"})
    assert (got, number, reason) == (["a"], 4321, "あ" * 40)
    assert talk(two, liar, {"socket": "abc"}, {"close": 1006})[1] == 1011 and talk(two, liar, {"close": 4403, "reason": "x"})[1:3] == (4403, "x")


@pytest.mark.parametrize("chosen", ["a\r\nSet-Cookie: x=1", "日本語", "other", 5, ["vite-hmr"], {"a": 1}])
def test_only_a_protocol_the_screen_asked_for_is_chosen(two, liar, chosen):          # noqa: F811
    assert talk(two, liar, {"socket": "abc", "protocol": chosen}, {"close": 1000}, subprotocols=["vite-hmr"])[1::2] == (1000, None)
    assert talk(two, liar, {"socket": "abc", "protocol": "vite-hmr"}, {"close": 1000}, subprotocols=["vite-hmr"])[3] == "vite-hmr"


# ---------------------------------------------------------------- 貸す側: 取り消し
class Held:
    """本文の最後の 1 バイトを残して送った頼み。"""

    def __init__(self, two, method: str, url: str, body: bytes, place: str = "") -> None:          # noqa: F811
        from app.addons import desk

        host = urlsplit(two.url)
        self.line, self.rest = sockets.create_connection((host.hostname, host.port), timeout=10), body[-1:]
        headers = {**two.lend(), desk.PLACE: quote(place), "Host": host.netloc, "Content-Type": "application/json", "Content-Length": len(body), "Connection": "close"}
        self.line.sendall(f"{method} {url} HTTP/1.1\r\n{''.join(f'{key}: {value}{chr(13)}{chr(10)}' for key, value in headers.items())}\r\n".encode() + body[:-1])

    def finish(self, rest: bool = True) -> tuple[int, str]:
        if rest:
            self.line.sendall(self.rest)
        with self.line, self.line.makefile("rb") as stream:
            said = stream.read()
        return int(said.split()[1]), json.loads(said.partition(b"\r\n\r\n")[2])["detail"]["code"]


@pytest.fixture()
def checked(monkeypatch):
    """許可を確かめた回数。待たせた頼みが、本文を待つ所まで進んだことを知るため。"""
    from app.addons import lending

    real, count = lending.open_session, []

    async def open_session(secret: str):
        session = await real(secret)
        count.append(session.id)
        return session

    monkeypatch.setattr(lending, "open_session", open_session)
    return count


def disable(two, tmp_path) -> None:          # noqa: F811
    kept = tmp_path / "addon-lending/borrowers.json"
    rows = json.loads(kept.read_text())
    rows["borrowers"][0]["approved_by"] = 10 ** 9
    kept.write_text(json.dumps(rows))


@pytest.mark.parametrize(("how", "why"), [("取り消し", "lend_not_approved"), ("desk だけ切る", "lend_not_allowed"), ("管理者が無効", "lend_owner_unavailable")])
def test_a_held_body_does_nothing_after_the_revocation(two, checked, tmp_path, how, why):          # noqa: F811
    """許可のあるうちに頼みを送り、本文の最後だけを、取り消した後に送る。書き込みも、コマンドも、WebSocket も始まらない。"""
    from app.terminals.manager import manager

    kept, before = two.folder / "後から.txt", {row["id"] for row in manager.list_sessions()}
    held = [Held(two, "PUT", f"{LEND}/api", json.dumps({"path": str(kept), "content": "x"}).encode(), "files/text"), Held(two, "POST", f"{LEND}/api", b"{}", "terminals"),
            Held(two, "POST", f"{LEND}/sockets", b'{"path": "terminals/x1/connect"}')]
    until(lambda: len(checked) >= 3)
    if how == "取り消し":
        two.http.delete(f"/api/v1/addon-lending/{two.id}")
    elif how == "desk だけ切る":
        two.allow(work=True)
    else:
        disable(two, tmp_path)
    assert [one.finish() for one in held] == [(403, why)] * 3
    assert not kept.exists() and {row["id"] for row in manager.list_sessions()} == before


def test_other_lent_things_are_checked_again_too(two, checked, monkeypatch):          # noqa: F811
    """同じ読み方をする、チームと電源の口も、待たせた本文では動かない。"""
    from app.commander import lent_teams
    from app.power import lent

    monkeypatch.setattr(lent_teams, "start", lambda *_a: pytest.fail("取り消した後に、チームを始めた"))
    monkeypatch.setattr(lent, "accept", lambda *_a: pytest.fail("取り消した後に、電源を切ろうとした"))
    two.allow(teams=True, power=True)
    team = {"key": "k" * 16}
    held = [Held(two, "POST", "/api/v1/llm/v1/lend/teams", json.dumps(team).encode()), Held(two, "POST", "/api/v1/llm/v1/lend/power", b'{"action": "suspend"}')]
    until(lambda: len(checked) >= 2)
    two.allow(desk=True)
    assert [one.finish() for one in held] == [(403, "lend_not_allowed")] * 2


def test_a_body_that_never_ends_is_given_up(two, monkeypatch):          # noqa: F811
    from app.addons import desk, lending_router

    monkeypatch.setattr(lending_router, "BODY_S", 0.2)
    monkeypatch.setattr(desk, "_app", lambda *_a: pytest.fail("届き終わる前に、中を呼んだ"))
    assert Held(two, "PUT", f"{LEND}/api", b"{}", "files/text").finish(rest=False) == (408, "body_too_slow")
    assert Held(two, "POST", f"{LEND}/sockets", b"{}").finish(rest=False) == (408, "body_too_slow")


def test_a_body_that_cannot_be_checked_does_not_go_in(two, monkeypatch):          # noqa: F811
    """鍵つきの会話を指していないかを確かめられない本文は、確かめたことにしない。"""
    from app.addons import desk

    monkeypatch.setattr(desk, "_app", lambda *_a: pytest.fail("確かめられない本文を渡した"))
    r = two.ask("POST", "chat/conversations", content=b'{"confidential": true, "x": ' + b"[" * 200000 + b"]" * 200000 + b"}")
    assert (r.status_code, code(r)) == (422, "invalid_request")


# ---------------------------------------------------------------- 貸す側: 始めておいた物
def opened(two) -> dict[str, int]:          # noqa: F811
    return two.http.get("/api/v1/addon-lending").json()["borrowers"][0]["desk_open"]


@pytest.mark.parametrize("cut", [True, False])
def test_what_the_borrower_opened_ends_with_the_permission(two, cut):          # noqa: F811
    """借り手が開いた端末は、取り消すと（desk だけ切っても）中のプログラムごと終わる。許可の画面が、押す前にその数を言う。持ち主の端末には触らない。"""
    from app.terminals.manager import manager

    own = two.http.post("/api/v1/terminals", json={}).json()["id"]
    theirs = [two.ask("POST", path, json=body) for path, body in (("terminals", {}), ("terminals/run", {"command": "sleep 60"}))]
    ids = [made.json().get("id") or made.json().get("session_id") for made in theirs]
    try:
        assert all(made.status_code < 300 for made in theirs) and all(map(manager.session_exists, ids))
        until(lambda: opened(two) == {"端末": 2})
        closed = two.ask("DELETE", f"terminals/{ids.pop()}")
        assert closed.status_code == 200 and opened(two) == {"端末": 1}                  # 借り手が自分で閉じた物は、もう数えない
        if cut:
            two.http.delete(f"/api/v1/addon-lending/{two.id}")
        else:
            two.allow(work=True)
            assert opened(two) == {}
        assert not manager.session_exists(ids[0]) and manager.session_exists(own)
        assert [(name, result, meta["kind"]) for name, result, meta in audits("desk.stop")][-1] == (f"lend:{two.id}", "success", "terminal")
    finally:
        for one in (own, *ids):
            manager.kill_session(one)


def _gone(manager, ids) -> bool:
    """どの端末も無くなったか。最後の端末が閉じて tmux が終わる瞬間は「確かめられない」なので、次に確かめる。"""
    from app.terminals.manager import SessionStateError

    try:
        return not any(map(manager.session_exists, ids))
    except SessionStateError:
        return False


def test_what_starts_while_the_permission_ends_is_stopped_too(two, monkeypatch):          # noqa: F811
    """中が端末を開いている間に取り消す。変更は終わりまで行うが、開いた端末は残さない。"""
    from app.addons import desk
    from app.terminals.manager import manager

    real = desk._app

    async def app(scope, receive, send):
        await asyncio.to_thread(two.allow, work=True)
        await real(scope, receive, send)

    monkeypatch.setattr(desk, "_app", app)
    made = two.ask("POST", "terminals", json={})
    assert made.status_code == 201
    until(lambda: _gone(manager, [made.json()["id"]]))


def test_the_flows_are_cut_before_the_started_things_are_stopped(two, monkeypatch):          # noqa: F811
    """端末を先に止めると、開いている画面へ「ふつうに終わった」（1000）が先に届き、許可が切れたと分からない。"""
    from app.addons import desk, desk_started

    sid = two.ask("POST", "terminals", json={}).json()["id"]
    until(lambda: opened(two) == {"端末": 1})
    seen, kill = [], desk_started._KINDS["terminal"]

    async def stop(row):
        seen.append([use.scope.cancel_called for use in desk._uses if use.borrower == two.id])
        await kill[2](row)

    monkeypatch.setitem(desk_started._KINDS, "terminal", (*kill[:2], stop))

    async def app(scope, receive, send):
        await send({"type": "websocket.accept"})
        await asyncio.sleep(30)

    monkeypatch.setattr(desk, "_app", app)
    with two.http.stream("POST", f"{LEND}/sockets", json={"path": f"terminals/{sid}/connect"}, headers=two.lend()) as r:
        lines = r.iter_lines()
        assert "socket" in json.loads(next(lines))
        two.allow(work=True)
        assert [json.loads(line) for line in lines if line != "{}"] == [{"close": 4403, "reason": "lend_not_allowed"}]
    assert len(seen) == 1 and all(seen[0])


def test_each_kind_of_started_thing_is_stopped_its_own_way(two, monkeypatch):          # noqa: F811
    """プログラム・作業場のアプリ・会話の返事・そのほかの仕事も、それぞれの止め方で止まる。終わった物・持ち主が動かし直した物は止めない。"""
    from app.addons import desk, desk_started
    from app.database import SessionLocal
    from app.jobs import router as jobs_router, service as jobs
    from app.maintenance import sandbox
    from app.models import ChatMessage, ChatQueuedRequest, ProjectRun
    from app.models import utcnow
    from app.project_lab import runs

    talk, other, mixed = (two.ask("POST", "chat/conversations", json={}).json()["id"] for _ in range(3))

    def says(conv: str, name: str, status: str = "completed", role: str = "assistant", job: str | None = None, **meta) -> ChatMessage:
        return ChatMessage(id=f"{name}-{two.id[:8]}", conversation_id=conv, role=role, content="", status=status, job_id=job, meta_json=json.dumps(meta), created_at=utcnow())

    def waits(conv: str, name: str, status: str, answered: str | None = None) -> ChatQueuedRequest:
        return ChatQueuedRequest(id=f"{name}-{two.id[:8]}", conversation_id=conv, content="a", status=status, message_id=answered and f"{answered}-{two.id[:8]}")

    mark = f"-{two.id[:8]}"
    with SessionLocal() as db:
        run = [ProjectRun(project_id="p", profile_id="x", profile_type="web", status=status, unit_name=f"desk-test-{status}-{two.id}") for status in ("RUNNING", "SUCCEEDED")]
        db.add_all([*run,
                    # 相手が頼んだ返事は、再起動で中断し、続きの返事になっている
                    says(talk, "cut", "interrupted", auto_resume={"to": f"again{mark}"}), says(talk, "again", "generating", job="talk-job"),
                    # 相手の前の返事は終わり、いまは持ち主の返事を作っている。相手が入れた発言は、その後ろで待っている
                    says(other, "past"), says(other, "own-ask", role="user"), says(other, "own", "generating", job="owner-job"), waits(other, "later", "queued"), waits(other, "sent-before", "sent", "gone"),
                    # 相手が入れた発言が送られ、返事を作っている
                    says(mixed, "asked", role="user"), says(mixed, "reply", "generating", job="queued-job"), waits(mixed, "sent", "sent", "asked")])
        db.commit()
        going, done = (row.id for row in run)
    replies = {"project-lab/projects/p/runs": {"id": going}, "project-lab/projects/p/file-runs": {"id": done}, "opencode/workspaces/a/lab/run": {"started_at": "1"}, "opencode/workspaces/b/lab/run": {"started_at": "1"},
               f"chat/conversations/{talk}/send": {"assistant_message_id": f"cut{mark}", "job_id": "first-job"}, f"chat/conversations/{other}/send": {"assistant_message_id": f"past{mark}"},
               f"chat/conversations/{other}/queue": {"item": {"id": f"later{mark}"}, "dispatched": None}, f"chat/conversations/{other}/queue/sent-before/restore": {"id": f"sent-before{mark}"},
               f"chat/conversations/{mixed}/queue": {"item": {"id": f"sent{mark}"}},
               "files/url-saves": {"job_id": "url-job"}, "opencode/workspaces/a/check": {"job_id": "old-job"}, "opencode/workspaces/b/check": {"job_id": "owner-check", "already_running": True}, "files/copy": {"ok": True}}
    stopped: list = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 201, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(replies[scope["path"].removeprefix(desk.API)]).encode()})

    async def cancel(job_id, _owner):
        stopped.append(job_id)

    monkeypatch.setattr(desk, "_app", app)
    monkeypatch.setattr(runs, "refresh_run", lambda _db, row: row)
    monkeypatch.setattr(runs, "cancel_run", lambda _db, row: stopped.append(row.id))
    monkeypatch.setattr(sandbox, "load", lambda name: name)
    monkeypatch.setattr(sandbox, "lab_state", lambda name: {"running": True, "started_at": {"a": "1", "b": "2"}[name]})
    monkeypatch.setattr(sandbox, "lab_stop", lambda name: stopped.append(name))
    monkeypatch.setattr(jobs, "get", lambda job_id: SimpleNamespace(status="succeeded" if job_id == "old-job" else "running"))
    monkeypatch.setattr(jobs_router, "cancel_visible_job", cancel)
    for path in replies:
        assert two.ask("POST", path, json={}).status_code == 201
    until(lambda: opened(two) == {"プログラム": 1, "作業場のアプリ": 1, "AI の返事": 1, "送信待ちの発言": 2, "そのほかの仕事": 1})
    two.allow(work=True)
    assert sorted(map(str, stopped)) == sorted(map(str, [going, "a", "talk-job", "queued-job", "url-job"])) and not desk_started._rows()
    with SessionLocal() as db:
        assert db.get(ChatQueuedRequest, f"later{mark}").status == "deleted"          # 待っていた発言は、取り消した後に送られない
    with SessionLocal() as db:                              # 動いている実行の行を、ほかの試験に残さない
        db.query(ProjectRun).filter(ProjectRun.id.in_([going, done])).delete()
        db.query(ChatQueuedRequest).filter(ChatQueuedRequest.id.endswith(mark)).delete()
        db.query(ChatMessage).filter(ChatMessage.id.endswith(mark)).delete()
        db.commit()
    offered = {shape for _kind, method, shape, _pattern in desk._TABLE if method == "POST"}
    assert set(desk_started._STARTS) <= offered


def test_everything_started_side_by_side_is_stopped(two, monkeypatch):          # noqa: F811
    """何本も同時に端末を開いている最中に取り消す。1 本の控えが、並んで開いた物の控えを消さない。"""
    from app.terminals.manager import manager

    real, made = manager.create_session, []

    def slow(*args, **kw):
        time.sleep(0.6)
        session = real(*args, **kw)
        made.append(session["id"])
        return session

    monkeypatch.setattr(manager, "create_session", slow)
    try:
        with ThreadPoolExecutor(6) as many:
            asked = [many.submit(two.ask, "POST", "terminals/run", json={"command": "sleep 60"}) for _ in range(6)]
            time.sleep(0.3)
            assert two.http.delete(f"/api/v1/addon-lending/{two.id}").status_code < 300
            assert all(one.result().status_code in (201, 403) for one in asked)
        assert made
        until(lambda: _gone(manager, made))
    finally:
        for one in made:
            manager.kill_session(one)


def test_what_cannot_be_stopped_is_written_and_does_not_stop_the_rest(two, monkeypatch):          # noqa: F811
    """持ち主が鍵をかけた端末は閉じられない。記録に失敗として残し、残りは止める。"""
    from app.terminals.manager import SessionLockedError, manager

    ids = [two.ask("POST", "terminals", json={}).json()["id"] for _n in range(2)]
    until(lambda: opened(two) == {"端末": 2})
    real = manager.kill_session

    def kill(sid: str) -> None:
        if sid == ids[0]:
            raise SessionLockedError("鍵がかかっています")
        real(sid)

    with monkeypatch.context() as patch:
        patch.setattr(manager, "kill_session", kill)
        two.allow(work=True)
    assert manager.session_exists(ids[0]) and not manager.session_exists(ids[1])
    assert [result for _name, result, _meta in audits("desk.stop")][-2:] == ["failure", "success"]
    real(ids[0])


# ---------------------------------------------------------------- 貸す側: 記録と数
def test_a_change_that_breaks_half_way_is_written_as_a_failure(two, monkeypatch):          # noqa: F811
    """中が書いた後に失敗した変更も、だれの物かが残る。答えの途中で失敗したときも、成功とは書かない。"""
    from app.addons import desk

    async def app(scope, receive, send):
        (two.folder / "書いた.txt").write_text("x")
        if scope["path"].endswith("text"):
            await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("書いた後に失敗した")

    monkeypatch.setattr(desk, "_app", app)
    before = len(audits("desk.change"))
    for method, path in (("PUT", "files/text"), ("POST", "files/copy")):
        two.ask(method, path, json={})
    until(lambda: len(audits("desk.change")) >= before + 2)
    assert [(name, result, meta["path"]) for name, result, meta in audits("desk.change")[before:]] == [(f"lend:{two.id}", "failure", "files/text"), (f"lend:{two.id}", "failure", "files/copy")]


def test_sockets_asked_for_at_once_do_not_pass_the_limit(two, monkeypatch):          # noqa: F811
    """数えてから載せるまでの間に、ほかの頼みが入らない。断った物は、端末を開いた記録に残さない。"""
    from app.addons import desk

    real, before = desk._log, len(audits("desk.terminal"))

    def slow(*args, **what) -> None:
        time.sleep(0.2)
        real(*args, **what)

    monkeypatch.setattr(desk, "MAX_SOCKETS", 3)
    monkeypatch.setattr(desk, "_app", echo)
    monkeypatch.setattr(desk, "_log", slow)
    lend = two.lend()

    def ask(_n: int) -> int:
        with httpx.Client(base_url=two.url, trust_env=False, timeout=20) as http, http.stream("POST", f"{LEND}/sockets", json={"path": "terminals/x1/connect"}, headers=lend) as r:
            if r.status_code == 200:
                next(r.iter_lines())
                time.sleep(0.8)
            return r.status_code

    with ThreadPoolExecutor(12) as pool:
        said = list(pool.map(ask, range(12)))
    assert sorted(said) == [200] * 3 + [429] * 9
    until(lambda: not desk._sockets)
    assert len(audits("desk.terminal")) == before + 3
    assert ask(0) == 200                                      # 閉じれば、また開ける
