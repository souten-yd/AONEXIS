"""借りている Add-on の画面を、手元のログインだけで、手元の /addon-frame/<Add-on>/… に出す（docs/one-desk.md「借りた Add-on の画面」）。

目的: 動かしている機械にログインしなくても、手元の枠に本物の画面が出て、選んだ手元のファイルが相手の Add-on に届き、書き出しが手元の選んだフォルダへ届くこと。
  手元の cookie・鍵が相手へ渡らず、相手の答え（Set-Cookie・CSP・転送）が手元の画面と API を動かせず、管理者でない人・貸していない Add-on・取り消した後には出ないこと。
評価: このアプリを本物の HTTP（127.0.0.1 の uvicorn）で立て、自分自身を「相手」に登録する（tests/test_desk.py と同じ土台）。Add-on の本体だけを差し替え、
  手元の口 → 通信（remote.Link）→ 相手の口（desk）→ 相手の画面の中継 → Add-on を、差し替えずに通す。1 つのプロセスが手元と相手を兼ねるので、
  「手元では借り物・相手では自分の物」の見分けだけを差し替える（その見分け自体は test_borrowed_screens_are_not_lent_again で見る）。2 台と本物の代理・ブラウザでの確かめは別に行う。
対象: feature:one-desk, feature:addons, file:backend/app/addons/screen.py, file:backend/app/addons/desk_grants.py, file:backend/app/addons/proxy.py, file:backend/app/addons/at.py,
  file:backend/app/addons/desk.py, file:backend/app/addons/borrow_api.py, api:POST /api/v1/addon-borrow/addons/{addon_id}/grants, api:GET /api/v1/addon-borrow/addons/{addon_id},
  api:POST /api/v1/llm/v1/lend/desk/grants, api:GET /api/v1/llm/v1/lend/desk/grants/{box}, api:GET /api/v1/llm/v1/lend/desk/grants/{box}/files/{file_id}, api:DELETE /api/v1/llm/v1/lend/desk/grants/{box}
根拠: 2027-01-01 利用者「推論 PC で実行するアドオンは、推論 PC にログイン操作をさせることなくシームレスに操作できるようにして」。
  同じ観点の試験は無い（test_addon_proxy はこの機械の Add-on の画面、test_desk は相手の画面の API、test_addon_borrowing は借りた Add-on の実行）。
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import re
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.addons.schema import AddonHealthReport
from tests.test_addon_contract import addon_manifest
from tests.test_addon_proxy import OneChunkStream
from tests.test_desk import code, served, two, until  # noqa: F401  （土台の fixture）

FRAME = "/addon-frame/fake-addon"
LEND = "/api/v1/llm/v1/lend/desk/grants"
SANDBOX = "sandbox allow-scripts allow-forms allow-popups allow-downloads"


def reply(request: httpx.Request, status: int = 200, *, body: bytes = b"", json_: object = None, **headers: str) -> httpx.Response:
    """Add-on の答え（中継が流して読むので、読み終えていない形で作る）。"""
    if json_ is not None:
        body, headers = json.dumps(json_, ensure_ascii=False).encode(), {"content-type": "application/json", **headers}
    return httpx.Response(status, headers=headers, stream=OneChunkStream(body), request=request)


@pytest.fixture()
def lent(two, monkeypatch):  # noqa: F811
    """fake-addon を貸して、手元では「pc で動いている借り物」に見える所から始まる。Add-on の本体は upstream.handler。"""
    from app.addons import health, proxy, registry, screen

    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()
    screen.reset_for_tests()

    async def healthy(addon_id: str, client=None):
        return registry.update_health(addon_id, AddonHealthReport.model_validate({"status": "healthy", "contract_version": "2.0"}))

    monkeypatch.setattr(health, "recheck", healthy)
    manifest = {**addon_manifest(), "host_capabilities": ["files.pick", "files.export", "jobs.read", "jobs.write"]}
    assert two.http.post("/api/v1/addons", json=manifest).status_code == 201
    assert two.http.post("/api/v1/addons/fake-addon/enable", json={"granted_capabilities": manifest["host_capabilities"]}).status_code == 200
    two.allow(addons=["fake-addon"], desk=True)
    upstream = SimpleNamespace(handler=lambda request: reply(request, body=b"ok"), seen=[])

    async def answer(request: httpx.Request) -> httpx.Response:
        await request.aread()
        upstream.seen.append(request)
        result = upstream.handler(request)
        return await result if asyncio.iscoroutine(result) else result

    monkeypatch.setattr(proxy, "_new_http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=False))
    real = proxy._authorized_runtime

    def split(addon_id: str, permissions: set[str], far: bool = False) -> tuple[str, str]:
        _machine, url = real(addon_id, permissions, far)
        return ("", url) if far else ("pc", "")

    monkeypatch.setattr(proxy, "_authorized_runtime", split)
    monkeypatch.setattr(screen, "registry", SimpleNamespace(machine_of=lambda _addon: "pc"))
    monkeypatch.setattr(screen, "POLL_S", 0.05)
    yield SimpleNamespace(**vars(two), upstream=upstream)
    screen.reset_for_tests()
    two.http.delete("/api/v1/addons/fake-addon")


def test_borrowed_screen_opens_with_the_hand_login_only(lent):
    """目的: 手元のログインだけで、借りた Add-on の本物の画面が手元の入口に出て、手元の資格情報が相手へ渡らず、相手の Set-Cookie が手元に付かないこと。
    評価: 手元の cookie だけを持つ要求で /addon-frame/fake-addon/… を読む・書く。Add-on に届いた見出しと、手元へ返った見出しを見る。
    対象: addons/proxy.py・screen.py・at.py・desk.py。根拠: 利用者「推論 PC にログイン操作をさせることなく」。"""
    from app.addons import tokens

    lent.upstream.handler = lambda request: reply(request, body="<h1>本物</h1>".encode(), **{"content-type": "text/html; charset=utf-8", "Set-Cookie": "addon=secret; Path=/", "Content-Security-Policy": "default-src 'self'"})
    page = lent.http.get(f"{FRAME}/", headers={"Authorization": "Bearer hand-secret", "X-Secret": "hand", "Accept-Language": "ja,en;q=0.5"})
    assert page.status_code == 200 and page.text == "<h1>本物</h1>"
    cookies = page.headers.get_list("set-cookie")
    assert len(cookies) == 1 and cookies[0].startswith("cd_addon_frame=") and "SameSite=None" in cookies[0]          # 手元の画面の cookie だけ
    policy = page.headers["content-security-policy"].split(", ")
    assert policy[0].startswith("default-src 'self'") and "desk.invalid" not in policy[0] and policy[1:] == [SANDBOX, SANDBOX]      # sandbox は、相手の中継と手元とで 1 回ずつ。どちらも外れない
    assert page.headers["cache-control"] == "no-store"
    seen = lent.upstream.seen[-1]
    assert "cookie" not in seen.headers and "x-secret" not in seen.headers and "hand-secret" not in str(seen.headers)
    assert seen.headers["accept-language"] == "ja,en;q=0.5"                                                          # 画面の言葉は、見ている人の物を渡す
    claim = tokens.verify(seen.headers["authorization"].removeprefix("Bearer "), addon_id="fake-addon", kind="service")
    assert claim["sub"].isdigit()                                                                                       # 相手では、許可した管理者として動く

    lent.upstream.handler = lambda request: reply(request, json_={"got": request.content.decode(), "query": request.url.query.decode()})
    sent = lent.http.post(f"{FRAME}/api/run?a=1&b=%E3%81%82", json={"x": 1})
    assert sent.status_code == 200 and sent.json() == {"got": '{"x":1}', "query": "a=1&b=%E3%81%82"}
    assert lent.upstream.seen[-1].method == "POST" and lent.upstream.seen[-1].url.path == "/api/run"

    # 枠の中（別の生まれ）からは、画面の cookie で読み、変更には bridge の印が要る（この機械の Add-on と同じ決まり）
    frame_cookie = cookies[0].split(";", 1)[0]
    with httpx.Client(base_url=lent.url, trust_env=False, headers={"Cookie": frame_cookie}) as framed:
        assert framed.get(f"{FRAME}/app.js", headers={"Sec-Fetch-Dest": "script"}).status_code == 200
        assert framed.post(f"{FRAME}/api/run", json={}, headers={"Origin": "null"}).status_code == 403
        nonce = lent.http.post("/api/v1/addons/fake-addon/bridge/handshake", json={"bridge_version": "1.0", "view_id": "workspace"}).json()["session_nonce"]
        allowed = framed.post(f"{FRAME}/api/run", json={}, headers={"Origin": "null", "x-control-deck-bridge-session": nonce})
        assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == "null"
        assert "x-control-deck-bridge-session" not in lent.upstream.seen[-1].headers and nonce not in str(lent.upstream.seen[-1].headers)
    with httpx.Client(base_url=lent.url, trust_env=False) as nobody:
        assert nobody.get(f"{FRAME}/").status_code == 401

    lent.upstream.handler = lambda request: reply(request, 302, Location=request.url.params["to"])
    assert lent.http.get(f"{FRAME}/go", params={"to": "/next?x=1"}).headers["location"] == f"{FRAME}/next?x=1"
    for away in ("https://example.com/x", "//example.com/x"):
        moved = lent.http.get(f"{FRAME}/go", params={"to": away})
        assert "location" not in moved.headers or moved.headers["location"].startswith(f"{FRAME}/"), away
    for unreadable in ("javascript:alert(1)", "data:text/html,x"):                                                  # 住所として読めない転送先も、同じ断り（500 にしない）
        moved = lent.http.get(f"{FRAME}/go", params={"to": unreadable})
        assert moved.status_code == 502 and "location" not in moved.headers, unreadable


def test_bodies_over_one_request_go_by_the_held_upload(lent, tmp_path):
    """目的: 相手へ 1 回で送れる大きさ（8 MiB）を超える本文も、画面の上限（16 MiB）までは届き、預かった物が残らないこと。
    評価: 9 MiB を POST して、Add-on に同じバイトが届くこと・預かりが消えること。17 MiB は 413。
    対象: addons/screen.py の _body・desk.py の _held。根拠: docs/one-desk.md「1 回の本文は 8 MiB」と Add-on の画面の 16 MiB。"""
    lent.upstream.handler = lambda request: reply(request, json_={"size": len(request.content), "sha256": hashlib.sha256(request.content).hexdigest(), "length": request.headers.get("content-length")})
    big = os.urandom(9 * 1024 * 1024)
    sent = lent.http.post(f"{FRAME}/upload", content=big, headers={"Content-Type": "application/octet-stream"})
    assert sent.status_code == 200 and sent.json() == {"size": len(big), "sha256": hashlib.sha256(big).hexdigest(), "length": str(len(big))}
    assert not [path for path in tmp_path.rglob("*") if path.is_file() and path.stat().st_size >= len(big)]           # 預かった本文は、渡したら捨てる
    refused = lent.http.post(f"{FRAME}/upload", content=os.urandom(17 * 1024 * 1024))
    assert refused.status_code == 413


def test_only_admins_and_only_lent_addons(lent, monkeypatch):
    """目的: 借りた画面を手元で開けるのは管理者だけで、相手が貸すのをやめた Add-on・desk を取り消した後には出ないこと。
    評価: 権限を外した人は 403（相手へは何も送らない）。貸すのをやめる・desk を切ると 403 になり、様子の口が理由を返す。
    対象: addons/screen.py・desk.py の need_lent・at._trouble。根拠: docs/one-desk.md「手元で使えるのは管理者だけ」。"""
    from app.addons import proxy

    assert lent.http.get(f"{FRAME}/").status_code == 200
    state = lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()
    assert state["screen"] == "ready" and state["message"] == "" and state["delivered"] == []

    before = len(lent.upstream.seen)
    with monkeypatch.context() as plain:
        plain.setattr(proxy, "user_permissions", lambda _user: {"apps.view", "files.view"})
        refused = lent.http.get(f"{FRAME}/")
        assert refused.status_code == 403 and code(refused) == "desk_not_allowed" and len(lent.upstream.seen) == before
        assert refused.headers.get_list("set-cookie")[0].startswith("cd_addon_frame=")

    lent.allow(addons=[], desk=True)
    gone = lent.http.get(f"{FRAME}/")
    assert gone.status_code == 403 and len(lent.upstream.seen) == before
    state = lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()
    assert state["screen"] == "not_allowed" and "この Add-on を貸す許可" in state["message"]
    lent.allow(addons=["fake-addon"], desk=False)
    cut = lent.http.get(f"{FRAME}/")
    assert cut.status_code == 403 and code(cut) == "desk_not_allowed" and len(lent.upstream.seen) == before
    assert lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()["screen"] == "not_allowed"


def test_borrowed_screens_are_not_lent_again(monkeypatch):
    """目的: 借りている Add-on の画面を、さらに別の機械へは出さないこと（又貸しをしない）。この機械で開くときは、動かしている機械の名前が返ること。
    評価: 借り物の登録で、ほかの機械からの頼み（far）は 409、この機械の頼みは (機械, "")。
    対象: addons/proxy.py の _authorized_runtime。根拠: docs/addon-lending.md（借りた物は貸せない）。"""
    from app.addons import proxy, registry, remote

    view = {"addon_id": "fake-addon", "id": "workspace"}
    monkeypatch.setattr(registry, "status", lambda _addon: {"enabled": True, "machine": "pc", "contributions": {"embedded_views": [view]}})
    monkeypatch.setattr(registry, "effective_for_permissions", lambda _permissions: {"contributions": {"embedded_views": [view]}})
    monkeypatch.setattr(remote, "screen_refusal", lambda _addon: "推論 PC の画面で開きます")
    assert proxy._authorized_runtime("fake-addon", {"apps.view"}) == ("pc", "")
    with pytest.raises(HTTPException) as refused:
        proxy._authorized_runtime("fake-addon", {"apps.view"}, far=True)
    assert refused.value.status_code == 409


@pytest.mark.parametrize("kind", ["text/html", "image/png", "application/json", "text/plain", ""])
def test_a_taken_over_lender_cannot_leave_the_sandbox(kind):
    """目的: 相手が乗っ取られても、借りた画面の答えが手元の生まれで動かず、手元の API・ほかの Add-on の画面・外へ飛ばせないこと。
    評価: 相手の答えに sandbox が無い・種類を偽る・Set-Cookie や勝手な見出しを付ける・転送で外や別の口を指す、を作り、手元へ返す見出しを見る。
    対象: addons/at.py の _shown・_policy・_moved。根拠: docs/one-desk.md「相手の答えは信じない」。"""
    from app.addons import at
    from app.addons.remote import RemoteError

    def shown(status=200, **headers):
        answer = httpx.Response(status, headers={**({"content-type": kind} if kind else {}), **headers})
        return at._shown(answer, "推論 PC", "https://hand.example", "/api/v1/at/pc/", "GET", "addon-frame/fake-addon/page")

    status, headers = shown(**{"set-cookie": "cd_session=x", "content-security-policy": "script-src *", "x-evil": "1", "access-control-allow-origin": "https://evil.example",
                               "access-control-allow-credentials": "true", "service-worker-allowed": "/"})
    assert status == 200 and SANDBOX in headers["content-security-policy"] and "allow-same-origin" not in headers["content-security-policy"]
    assert not {"set-cookie", "x-evil", "access-control-allow-origin", "access-control-allow-credentials", "service-worker-allowed"} & {key.lower() for key in headers}
    assert headers.get("x-content-type-options") == "nosniff"
    for location in ("https://evil.example/", "//evil.example/", "/api/v1/users", "/addon-frame/other-addon/", "/addon-frame/fake-addon/../../api/v1/users", "/addon-frame/fake-addon/%2e%2e/x", "javascript:alert(1)"):
        with pytest.raises(RemoteError) as refused:                     # 通さずに、断りにする
            shown(302, location=location)
        assert refused.value.code == "machine_redirect", location
    _status, moved = shown(302, location="/addon-frame/fake-addon/next")
    assert moved["location"] == "/addon-frame/fake-addon/next"

def one_process(monkeypatch) -> None:
    """1 つのプロセスが手元と相手を兼ねるので、確定した物の記録（同じ id）が同じ置き場でぶつかる。手元の側の記録だけ、別の id にする。"""
    from app.addon_runtime import grants

    publish = grants.publish
    monkeypatch.setattr(grants, "asset_record", lambda _asset: None)
    monkeypatch.setattr(grants, "publish", lambda part, destination, **kw: publish(part, destination, **{**kw, "asset_id": None}))


def writer(lent, name: str = "結果.txt"):
    """貸した Add-on の代わり。/write?grant=…&text=… で、相手の Host の口から 1 つ書き出す。"""
    async def addon(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(base_url=f"{lent.url}/api/v1/addon-runtime/fake-addon", trust_env=False, timeout=20, headers={
                "Authorization": request.headers["authorization"], "X-Requested-With": "ControlDeck", "X-Control-Deck-Addon-ID": "fake-addon"}) as host:
            made = request.url.params.get("text", "書き出した物").encode()
            started = await host.post("/jobs", json={"title": "書き出し"})
            assert started.status_code == 201, started.text
            job = started.json()["job"]["id"]
            output = await host.post("/files/outputs", json={"job_id": job, "grant_id": request.url.params["grant"].removeprefix("grant:"),
                                                             "filename": request.url.params.get("name", name), "size": len(made), "content_type": "text/plain"})
            if output.status_code >= 400:
                return reply(request, json_={"refused": output.status_code})
            await host.put(f"/files/outputs/{output.json()['output_id']}/content", content=made)
            done = await host.post(f"/files/outputs/{output.json()['output_id']}/commit")
            ended = await host.patch(f"/jobs/{job}", json={"phase": "done", "status": "succeeded"})       # 終わらせる（動いている仕事の数には上限がある）
            assert ended.status_code == 200, ended.text
            return reply(request, json_={"committed": done.status_code})
    return addon


def export_to(lent, folder) -> str:
    """手元のフォルダを書き出し先に選び、相手で通じる grant を返す。"""
    mine = lent.http.post("/api/v1/addons/fake-addon/file-grants", json={"path": str(folder), "kind": "export"}).json()
    passed = lent.http.post("/api/v1/addon-borrow/addons/fake-addon/grants", json={"grant_id": mine["grant_id"]})
    assert passed.status_code == 201, passed.text
    return passed.json()["grant_id"]


def delivered(lent) -> list[tuple[str, str]]:
    return [(note["name"], note["error"]) for note in lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()["delivered"]]


def parts() -> list[str]:
    from app.addon_runtime import grants

    return [path.name for path in grants.output_part("x").parent.glob("*.part")]


def test_picked_files_reach_the_addon_and_exports_come_home(lent, monkeypatch):
    """目的: 借りた画面で選んだ手元のファイルを相手の Add-on が読め、Add-on の書き出しが手元の選んだフォルダへ届き、同じ名前を上書きせず、相手に残らないこと。
    評価: 手元の grant を「相手で通じる grant」に替え、Add-on（差し替えた本体）が相手の Host の口で読む・書き出す。手元のフォルダ・知らせ・相手の箱を見る。
      他人の grant・この機械の物でない grant は替えない。
    対象: addons/screen.py の pass_grant・_deliver、addons/desk_grants.py。根拠: 利用者の指示「Mac のファイルを選んで渡せる」「書き出しが Mac に届く」。"""
    from app.addon_runtime import grants
    from app.addons import desk_grants, screen

    one_process(monkeypatch)
    monkeypatch.setattr(screen, "LINGER_S", 0.3, raising=False)                     # 今は無い値。1 つ届いた後に箱を閉じる形へ戻ったら、下の 2 つ目で落ちる
    source = lent.folder / "絵 1.bin"
    source.write_bytes(os.urandom(300_000))
    out = lent.folder / "受け取り"
    out.mkdir()
    (out / "結果.txt").write_text("前からある物")

    async def addon(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(base_url=f"{lent.url}/api/v1/addon-runtime/fake-addon", trust_env=False, timeout=20, headers={
                "Authorization": request.headers["authorization"], "X-Requested-With": "ControlDeck", "X-Control-Deck-Addon-ID": "fake-addon"}) as host:
            grant = request.url.params["grant"].removeprefix("grant:")
            if request.url.path == "/read":
                meta = await host.get(f"/grants/{grant}")
                data = await host.get(f"/grants/{grant}/content")
                return reply(request, json_={"status": [meta.status_code, data.status_code], "name": meta.json().get("name"), "sha256": hashlib.sha256(data.content).hexdigest()})
            made = "書き出した物".encode()
            job = (await host.post("/jobs", json={"title": "書き出し"})).json()["job"]["id"]
            output = await host.post("/files/outputs", json={"job_id": job, "grant_id": grant, "filename": "結果.txt", "size": len(made), "content_type": "text/plain"})
            if output.status_code >= 400:
                return reply(request, json_={"refused": output.status_code})
            await host.put(f"/files/outputs/{output.json()['output_id']}/content", content=made)
            done = await host.post(f"/files/outputs/{output.json()['output_id']}/commit")
            return reply(request, json_={"committed": done.status_code})

    lent.upstream.handler = addon
    mine = lent.http.post("/api/v1/addons/fake-addon/file-grants", json={"path": str(source), "kind": "read"}).json()
    passed = lent.http.post("/api/v1/addon-borrow/addons/fake-addon/grants", json={"grant_id": mine["grant_id"]})
    assert passed.status_code == 201, passed.text
    far = passed.json()
    assert far["grant_id"] != mine["grant_id"] and far["kind"] == "read" and far["name"] == "絵 1.bin"
    read = lent.http.post(f"{FRAME}/read", params={"grant": far["grant_id"]}).json()
    assert read == {"status": [200, 200], "name": "絵 1.bin", "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}

    folder = lent.http.post("/api/v1/addons/fake-addon/file-grants", json={"path": str(out), "kind": "export"}).json()
    box = lent.http.post("/api/v1/addon-borrow/addons/fake-addon/grants", json={"grant_id": folder["grant_id"]}).json()
    assert box["kind"] == "export" and box["grant_id"] not in (folder["grant_id"], far["grant_id"])
    assert lent.http.post(f"{FRAME}/write", params={"grant": box["grant_id"]}).json() == {"committed": 200}
    until(lambda: (out / "結果 (2).txt").exists(), 10)
    assert (out / "結果 (2).txt").read_text() == "書き出した物" and (out / "結果.txt").read_text() == "前からある物"      # 上書きしない
    until(lambda: [note["name"] for note in lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()["delivered"]] == ["結果 (2).txt"])
    note = lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()["delivered"][0]
    assert note["folder"] == "受け取り" and note["error"] == ""
    screens = grants.lending_root() / "screens"
    until(lambda: not [path for path in screens.rglob("結果*")])                   # 受け取った物は、相手に残さない
    # 箱は、選んだ許可の期限まで開けておく。1 つ届いた後、しばらくして書き出した 2 つ目も届く
    time.sleep(0.5)                                                                 # 前の形（1 つ届いて LINGER_S で閉じる）なら、ここで閉じている
    assert len(list(screens.glob("*/*"))) == 2 and lent.http.post(f"{FRAME}/write", params={"grant": box["grant_id"]}).json() == {"committed": 200}
    until(lambda: (out / "結果 (3).txt").exists(), 10)
    notes = lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()["delivered"]
    assert [note["name"] for note in notes] == ["結果 (2).txt", "結果 (3).txt"] and len({note["id"] for note in notes}) == 2      # 知らせには番号があり、画面は 1 回だけ出す
    # 期限が来たら、待つのをやめて箱を閉じる。閉じた箱へは書けず、Add-on に断りが返る（黙って消えない）
    entry = next(row for row in screen._waiting() if row["box"] == next(path.name for path in screens.glob("*/*") if not (path / desk_grants.READ).is_dir()))
    screen.reset_for_tests()
    asyncio.run(screen._deliver({**entry, "until": time.time() + 0.2}))
    assert [path for path in screens.glob("*/*") if not (path / desk_grants.READ).is_dir()] == [] and screen._waiting() == []
    assert lent.http.post(f"{FRAME}/write", params={"grant": box["grant_id"]}).json()["refused"] in (403, 404, 422)
    # 読む物の箱は、grant の期限（1 時間）が過ぎたら消す。書き出しの箱は、取りに来るのを 3 日待つ
    kept = lent.http.post(LEND, json={"addon": "fake-addon"}, headers=lent.lend()).json()["box"]
    for path in screens.glob("*/*"):
        os.utime(path, (time.time() - grants.GRANT_TTL_SECONDS - 120,) * 2)
    desk_grants.sweep()
    assert [path.name for path in screens.glob("*/*")] == [kept]

    wrong = lent.http.post("/api/v1/addon-borrow/addons/fake-addon/grants", json={"grant_id": "grant:00000000-0000-4000-8000-000000000000"})
    assert wrong.status_code in (403, 404) and not lent.http.post("/api/v1/addon-borrow/addons/fake-addon/grants", json={"grant_id": "../x"}).is_success
    actions = {row["action"] for row in lent.http.get("/api/v1/audit").json()}
    assert {"addon.borrow.grant", "desk.grant"} <= actions


def test_boxes_belong_to_one_borrower_and_go_with_the_permission(lent, tmp_path):
    """目的: 相手の側の箱（渡した資料・書き出し先）が、その借り手と貸した Add-on にだけ作られ、許可の取り消しで消え、取りに来ない物が残り続けないこと。
    評価: 相手の口を、借り手の鍵でじかに呼ぶ。貸していない Add-on・版の違い・desk 無し・知らない箱を断り、取り消しと掃除の後に箱が無いこと。
    対象: addons/desk_grants.py。根拠: docs/one-desk.md「許可を取り消すと、相手は預かった物を捨てる」。"""
    from app.addon_runtime import grants
    from app.addons import desk_grants, lending

    ask = lambda method, path="", **kw: lent.http.request(method, f"{LEND}{path}", headers=kw.pop("headers", None) or lent.lend(), **kw)      # noqa: E731
    made = ask("POST", json={"addon": "fake-addon"})
    assert made.status_code == 201 and set(made.json()) == {"grant_id", "box", "expires_at"}
    box = made.json()["box"]
    assert ask("GET", f"/{box}").json() == {"files": []}
    assert code(ask("POST", json={"addon": "other-addon"})) == "addon_not_lent"
    assert code(ask("POST", json={"addon": "fake-addon"}, headers=lent.lend("0.0.1"))) == "desk_version"
    assert ask("POST", json={"addon": "fake-addon", "path": "/etc"}).status_code == 422                       # 場所は、相手が決める
    assert code(ask("POST", json={"addon": "fake-addon", "upload_id": "0" * 32})) in ("upload_not_found", "upload_missing", "upload_incomplete")
    for unknown in ("0" * 32, "..%2F..", "x"):
        assert ask("GET", f"/{unknown}").status_code == 404
        assert ask("GET", f"/{unknown}/files/asset_x").status_code == 404
    assert ask("GET", f"/{box}/files/asset_x").status_code == 404
    assert lent.http.post(LEND, json={"addon": "fake-addon"}).status_code in (401, 403)                        # 鍵と秘密の値が無い

    screens = grants.lending_root() / "screens"
    old = next(screens.glob(f"*/{box}"))
    os.utime(old, (time.time() - lending.KEEP_SECONDS - 60,) * 2)
    fresh = ask("POST", json={"addon": "fake-addon"}).json()["box"]
    desk_grants.sweep()
    assert not old.exists() and next(screens.glob(f"*/{fresh}")).is_dir()
    assert ask("DELETE", f"/{fresh}").json() == {"ok": True} and ask("GET", f"/{fresh}").status_code == 404

    kept = ask("POST", json={"addon": "fake-addon"}).json()
    lent.allow(addons=["fake-addon"], desk=False)
    until(lambda: not list(screens.glob("*/*")))
    assert code(ask("POST", json={"addon": "fake-addon"})) == "lend_not_allowed" and code(ask("GET", f"/{kept['box']}")) == "lend_not_allowed"
    assert not [path for path in grants._root("grants").glob("*.json") if kept["grant_id"].removeprefix("grant:") in path.name]


def test_exports_with_the_same_name_at_once_all_arrive(lent, monkeypatch):
    """目的: 同じフォルダへ同じ名前の書き出しが重なっても、1 つも失わず、取りかけのファイルを残さないこと。
    評価: 4 つの書き出し先（同じフォルダ）へ同じ名前で書き出し、名前を選んでから置くまでの間にほかの 1 つが先に置いた形（古い名前を選ぶ）を作る。
      4 つとも別の名前で届き、失敗の知らせが無い。名前を取れないまま諦めたときは、知らせを出して取りかけを消す。
    対象: addons/screen.py の _take・_deliver。根拠: 2027-01-01 の評価（同時の 4 つが 1 つしか残らず、60 MiB の取りかけが 3 つ残った）。"""
    from app.addon_runtime import grants
    from app.addons import screen

    one_process(monkeypatch)
    lent.upstream.handler = writer(lent)
    out = lent.folder / "同名"
    out.mkdir()
    vacant, stale = screen._vacant, {"left": 0}

    def late(destination, name):                   # 名前を選んだ後に、ほかの 1 つが先に置いた（選んだ名前は、もう古い）
        if stale["left"] > 0 and (out / name).exists():
            stale["left"] -= 1
            return name
        return vacant(destination, name)

    monkeypatch.setattr(screen, "_vacant", late)
    monkeypatch.setattr(grants, "ensure_vacant", lambda *_a: None)      # 置く直前の確かめの後に取られた形。最後の置き方（publish）が断る
    publish, race = grants.publish, {"link": True}

    def racing(part, destination, **kw):                # 大きい物は、置く途中（確かめの後・上書きしない link の前）に取られる。そのときは FileExistsError
        if race["link"] and str(destination.get("path")) == str(out) and (out / kw["filename"]).exists():      # 手元の側で置くときだけ
            raise FileExistsError(errno.EEXIST, "File exists")
        return publish(part, destination, **kw)

    monkeypatch.setattr(grants, "publish", racing)
    far = [export_to(lent, out) for _ in range(4)]
    stale["left"] = 3
    for index, grant in enumerate(far):
        assert lent.http.post(f"{FRAME}/write", params={"grant": grant, "text": f"中身 {index}"}).json() == {"committed": 200}
    until(lambda: len(delivered(lent)) == 4, 15)
    assert sorted(path.name for path in out.iterdir()) == ["結果 (2).txt", "結果 (3).txt", "結果 (4).txt", "結果.txt"]
    assert sorted(path.read_text() for path in out.iterdir()) == [f"中身 {index}" for index in range(4)] and stale["left"] == 0
    assert all(error == "" for _name, error in delivered(lent)) and parts() == []

    race["link"] = False                              # 置く前の確かめで断られる形（GrantError）でも同じ
    stale["left"] = 10_000                            # いつまでも名前を取れない。諦めて知らせ、取りかけを残さない
    monkeypatch.setattr(screen, "RENAMES", 3)
    assert lent.http.post(f"{FRAME}/write", params={"grant": far[0], "text": "置けない物"}).json() == {"committed": 200}
    until(lambda: len(delivered(lent)) == 5, 15)
    assert delivered(lent)[-1][0] == "結果.txt" and "同じ名前" in delivered(lent)[-1][1]
    assert len(list(out.iterdir())) == 4 and parts() == []


def test_a_broken_export_is_given_up_and_the_next_one_arrives(lent, monkeypatch):
    """目的: 中身が壊れている 1 つ（SHA-256 が合わない）が、後ろの書き出しを止めず、いつまでも取り直さず、人に知らされること。
    評価: 箱の 1 つ目だけ、受け取った中身を壊す。2 つ目は届き、1 つ目は決まった回数で諦めて失敗の知らせになり、その後は取りに行かない。取りかけが残らない。
    対象: addons/screen.py の _deliver。根拠: 2027-01-01 の評価（壊れた 1 つを 2 秒おきに取り直し続け、後ろの物が届かなかった）。"""
    from app.addons import desk_copy, remote_run, screen

    one_process(monkeypatch)
    lent.upstream.handler = writer(lent)
    out = lent.folder / "壊れ"
    out.mkdir()
    download, fetched, bad = remote_run.download, [], {}

    async def broken(link, path, part, size):
        await download(link, path, part, size)
        fetched.append(path)
        if path == bad.setdefault("path", path):         # 最初に取りに行った 1 つを、いつも壊す
            part.write_bytes(b"x" * size)

    monkeypatch.setattr(remote_run, "download", broken)
    call, both = desk_copy.DeskLink.call, {"in": False}

    async def later(self, method, path, **request):       # 2 つとも箱に入るまで、箱は空に見える
        return {"files": []} if method == "GET" and not both["in"] and "/files/" not in path else await call(self, method, path, **request)

    monkeypatch.setattr(desk_copy.DeskLink, "call", later)
    grant = export_to(lent, out)
    for name in ("先.txt", "後.txt"):
        assert lent.http.post(f"{FRAME}/write", params={"grant": grant, "name": name}).json() == {"committed": 200}
    both["in"] = True
    until(lambda: len(delivered(lent)) == 2, 15)
    notes = dict(delivered(lent))
    failed = next(name for name, error in notes.items() if error)
    assert "SHA-256" in notes[failed] and [path.name for path in out.iterdir()] == [next(name for name in notes if name != failed)]
    assert fetched.count(bad["path"]) == screen.TRIES
    time.sleep(0.4)
    assert fetched.count(bad["path"]) == screen.TRIES and len(delivered(lent)) == 2 and parts() == []      # 諦めた後は、取りに行かない・知らせを重ねない


def test_a_lost_delete_does_not_deliver_twice(lent, monkeypatch):
    """目的: 置いた後に、相手の箱から消してもらう頼みが切れても、同じ物を二重に受け取らず、置いていないファイルを知らせないこと。
    評価: 消す頼みを切る。ファイルも知らせも 1 つだけで、頼みが通るようになると相手の箱から消える。覚えが無くても（起動し直した後・別の書き出し先）、
      前に置いた記録がある物は、置き直さず・知らせずに、消す頼みだけをやり直す。
    対象: addons/screen.py の _take・_deliver。根拠: 2027-01-01 の評価（1 つの書き出しに「x」と「x (2)」の 2 つの知らせが出た）。"""
    from app.addon_runtime import grants
    from app.addons import desk_copy, screen

    one_process(monkeypatch)
    lent.upstream.handler = writer(lent)
    out = lent.folder / "一度だけ"
    out.mkdir()
    call, cut = desk_copy.DeskLink.call, {"on": True, "tried": 0}

    async def flaky(self, method, path, **request):
        if method == "DELETE" and request.get("params") and cut["on"]:
            cut["tried"] += 1
            raise httpx.ConnectError("切れた")
        return await call(self, method, path, **request)

    monkeypatch.setattr(desk_copy.DeskLink, "call", flaky)
    grant = export_to(lent, out)
    assert lent.http.post(f"{FRAME}/write", params={"grant": grant}).json() == {"committed": 200}
    until(lambda: cut["tried"] >= 3, 15)
    assert [path.name for path in out.iterdir()] == ["結果.txt"] and delivered(lent) == [("結果.txt", "")]
    screens = grants.lending_root() / "screens"
    assert [path.name for path in screens.rglob("結果*")] == ["結果.txt"]
    cut["on"] = False
    until(lambda: not list(screens.rglob("結果*")), 10)

    # 覚えが無い（起動し直した後・別の書き出し先）: 置いた記録（asset）が手元にある物は、もう受け取っている
    owner = screen._waiting()[-1]["destination"]["owner_user_id"]
    monkeypatch.setattr(screen, "grants", SimpleNamespace(**{**vars(grants), "asset_record": lambda _asset: {"addon_id": "fake-addon", "owner_user_id": owner}}))
    again = export_to(lent, out)
    assert lent.http.post(f"{FRAME}/write", params={"grant": again, "name": "二つ目.txt"}).json() == {"committed": 200}
    until(lambda: not list(screens.rglob("二つ目*")), 10)
    assert [path.name for path in out.iterdir()] == ["結果.txt"] and delivered(lent) == [("結果.txt", "")]


def test_reading_a_borrowed_screen_does_not_keep_the_lender_awake(lent, monkeypatch):
    """目的: 借りた Add-on の画面の、読むだけの通信（GET・開いたままの流れ・WebSocket）が、貸す側を「使用中」にし続けないこと。
      見えている画面が送る HEAD と、変更（POST など）は数え、Add-on が始めた仕事が動いている間は、仕事として眠らせないこと。取り消しは、数えていない流れも切ること。
    評価: 貸す側の「眠らせない理由」（desk.in_use・node_status.in_use）を、頼みの途中と後に見る。
    対象: addons/desk.py の _using・_quiet・in_use。根拠: 2027-01-01 の評価（裏のタブの SSE と WebSocket が、貸す側を起こし続けた）。"""
    from app.addons import desk
    from app.maintenance.auto_update import busy_reasons

    during: list[tuple[str, list[str], int]] = []

    def look(request: httpx.Request) -> httpx.Response:
        during.append((request.method, desk.in_use(), len(desk._uses)))
        return reply(request, body=b"data: 1\n\n", **{"content-type": "text/event-stream"})

    lent.upstream.handler = look
    desk._last.clear()
    assert lent.http.get(f"{FRAME}/events").status_code == 200
    until(lambda: not desk._uses)
    assert during[-1] == ("GET", [], 1) and desk.in_use() == []                   # 流れは覚えている（取り消しで切る）が、数えない
    assert lent.http.head(f"{FRAME}/").status_code == 200
    until(lambda: not desk._uses)
    assert during[-1][0] == "HEAD" and during[-1][1] and desk.in_use()            # 見えている画面の合図
    desk._last.clear()
    assert lent.http.post(f"{FRAME}/api/run", json={}).status_code == 200
    until(lambda: not desk._uses)
    assert during[-1][0] == "POST" and during[-1][1] and desk.in_use()            # 変更
    desk._last.clear()
    assert lent.http.get("/api/v1/at/pc/files/roots").status_code == 200 and desk.in_use()          # 画面のほかの口は、今までどおり読むだけでも数える
    desk._last.clear()
    assert (desk._quiet("WS", "addon-frame/fake-addon/ws"), desk._quiet("WS", "terminals/x1/connect"), desk._quiet("OPTIONS", "addon-frame/fake-addon/x"),
            desk._quiet("HEAD", "addon-frame/fake-addon/"), desk._quiet("GET", "project-view/r/1/t/x")) == (True, False, True, False, False)

    seen: list[list[str]] = []

    async def working(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(base_url=f"{lent.url}/api/v1/addon-runtime/fake-addon", trust_env=False, timeout=20, headers={
                "Authorization": request.headers["authorization"], "X-Requested-With": "ControlDeck", "X-Control-Deck-Addon-ID": "fake-addon"}) as host:
            if ended := request.url.params.get("end"):
                return reply(request, json_={"ended": (await host.patch(f"/jobs/{ended}", json={"phase": "done", "status": "succeeded"})).status_code})
            made = await host.post("/jobs", json={"title": "長い仕事"})
        seen.append(busy_reasons(titles=False))
        return reply(request, json_={"job": made.json()["job"]["id"]})

    lent.upstream.handler = working
    running = lambda: sum(int(found.group(1)) for reason in busy_reasons(titles=False) if (found := re.search(r"Job (\d+) 件", reason)))          # noqa: E731
    before = running()
    started = lent.http.post(f"{FRAME}/start", json={})
    assert started.status_code == 200
    until(lambda: not desk._uses)               # 返事が届いた後、数えていた分が片付くまで（ほかの所と同じ）
    desk._last.clear()
    assert desk.in_use() == [] and any("Job" in reason for reason in seen[-1]) and running() == before + 1      # 画面を閉じても、仕事の間は眠らせない
    assert lent.http.post(f"{FRAME}/start", params={"end": started.json()["job"]}, json={}).json() == {"ended": 200}
    assert running() == before


def test_a_game_on_the_lender_is_not_called_unreachable(lent, monkeypatch):
    """目的: 貸す側がゲーム中・配信中で断っている間、借りた画面が「つながりません」ではなく、その理由を出せること。
    評価: 相手の断りを作り、画面の様子（GET /addon-borrow/addons/{id}）の screen を見る。ほかの使用中・応答なしは unreachable のまま。
    対象: addons/at.py の _said・told、addons/screen.py の state。根拠: 2027-01-01 の評価（ゲーム中に「つながりません」と出た）。"""
    from app.addons import at, remote

    said: dict[str, remote.RemoteError] = {}

    async def trouble(node, addon=""):
        return await at._said(node, said["now"])

    monkeypatch.setattr(at, "_trouble", trouble)
    shown = lambda: lent.http.get("/api/v1/addon-borrow/addons/fake-addon").json()          # noqa: E731
    for reason, screen_ in (("gaming", "gaming"), ("streaming", "streaming"), ("loading", "unreachable")):
        said["now"] = remote.busy_error("推論 PC", reason)
        assert shown()["screen"] == screen_, reason
    assert "ゲーム中" in str(remote.busy_error("推論 PC", "gaming"))
    said["now"] = remote.RemoteError("lender_lost", "切れました")
    assert shown()["screen"] == "unreachable"
    assert [at.told(error) for error in (None, remote.RemoteError("machine_asleep", ""), remote.RemoteError("desk_version", ""), remote.RemoteError("desk_not_allowed", ""))] == ["ready", "asleep", "old_version", "not_allowed"]
