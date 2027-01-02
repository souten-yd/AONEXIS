"""目的: ほかの機械との間のファイルとフォルダの写し（docs/one-desk.md「機械の間の写し」）が、許可した相手とだけ、置き場の決まりの中で動き、
  切れても続きから届き、やめたら・失敗したら途中の物を残さないこと。
評価: 手元の側と相手の側の、本物の両方を 1 つの本体で動かす。間に置いた中継（127.0.0.1 の HTTP）で、切る・壊す・止める・寝かせる。
  Job の結果・置かれた物・監査・下の名前の残り・預かりの残りを見る。
対象: feature:one-desk, feature:addons, feature:files, file:backend/app/addons/desk_copy.py, file:backend/app/addons/desk_tree.py, file:backend/app/addons/at.py,
  file:backend/app/addons/lending.py, api:POST /api/v1/at/transfers, api:GET /api/v1/llm/v1/lend/desk/tree, api:POST /api/v1/llm/v1/lend/desk/tree,
  api:DELETE /api/v1/llm/v1/lend/desk/tree, api:GET /api/v1/llm/v1/lend/desk/look,
  file:backend/app/workflows/chat_attachments.py, api:POST /api/v1/chat/conversations/{conv_id}/attachments/from-machine
根拠: 2026-12-28 利用者「推論PCで開発して、データを推論PCから読み出したり、推論PCのプロジェクトを読み出したり保存したり、シームレスに」。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_addon_lending の預かりは Add-on に渡す資料、test_files_tree は tar の部品だけ）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.conftest import CSRF_HEADERS, _sandbox
from tests.test_addon_lending import audits
from tests.test_inference_nodes import mocks  # noqa: F401  (fixture)

LEND = "/api/v1/llm/v1/lend"


class Relay:
    """2 台の間の線。頼みを本物の貸す口へ渡す。cut は (METHOD, 道の正規表現, 何バイト目) で、その長さで 1 回だけ切る。"""

    def __init__(self, client) -> None:
        self.client, self.down = client, False
        self.seen: list[tuple[str, str]] = []
        self.cut: list[tuple[str, str, int]] = []
        self.damage = False                                   # 答えの中身を 1 バイト変える
        self.version = ""                                     # 相手が名乗る版
        self.on = lambda method, path: None                   # 渡す前に呼ぶ
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _any(self):
                outer.pass_on(self)

            do_GET = do_POST = do_PUT = do_DELETE = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def count(self, method: str, pattern: str) -> int:
        return sum(1 for one, path in self.seen if one == method and re.search(pattern, path))

    def pass_on(self, request) -> None:
        body = request.rfile.read(int(request.headers.get("content-length") or 0))
        if self.down:
            return self._hang_up(request)
        self.seen.append((request.command, request.path))
        self.on(request.command, request.path)
        headers = {key: value for key, value in request.headers.items() if key.lower() not in ("host", "content-length", "connection")}
        answer = self.client.request(request.command, "/api/v1/llm" + request.path, content=body, headers=headers)
        content = bytearray(answer.content)
        if self.version and request.path.endswith("/borrowers/me"):
            content = bytearray(json.dumps({**answer.json(), "lender": {"name": "推論 PC", "version": self.version}}).encode())
        if self.damage and "/desk/tree?" in request.path:
            content[len(content) // 2] ^= 1
        when = next((one for one in self.cut if one[0] == request.command and re.search(one[1], request.path)), None)
        request.send_response(answer.status_code)
        for key in ("content-type", "etag", "content-range"):
            if key in answer.headers:
                request.send_header(key, answer.headers[key])
        request.send_header("content-length", str(len(content)))
        request.end_headers()
        if when is not None:
            self.cut.remove(when)
            request.wfile.write(content[:when[2]])
            request.wfile.flush()
            return self._hang_up(request)
        request.wfile.write(content)

    @staticmethod
    def _hang_up(request) -> None:
        request.close_connection = True
        request.connection.shutdown(socket.SHUT_RDWR)


class Two:
    """手元（here）と相手（there）。どちらも同じ本体なので、置き場のフォルダで分ける。"""

    def __init__(self, client, relay: Relay, base) -> None:
        self.client, self.relay = client, relay
        self.here, self.there = base / "here", base / "there"
        for folder in (self.here, self.there):
            folder.mkdir(parents=True)

    def allow(self, **permits) -> None:
        """相手の画面で許す（許した後なら、変える）。"""
        page = self.client.get("/api/v1/addon-lending").json()
        row = (page["pending"] or page["borrowers"])[0]
        method, path = ("POST", f"{row['id']}/approve") if page["pending"] else ("PUT", row["id"])
        answer = self.client.request(method, f"/api/v1/addon-lending/{path}", json=permits, headers=CSRF_HEADERS)
        assert answer.status_code == 200, answer.text
        self.client.get("/api/v1/addon-borrow/machines/pc")

    def ask(self, source: tuple, to: tuple, **more):
        return self.client.post("/api/v1/at/transfers", headers=CSRF_HEADERS, json={
            "from": {"machine": source[0], "path": str(source[1])}, "to": {"machine": to[0], "path": str(to[1])}, **more})

    def take(self, path, to=None, **more):
        return self.ask(("pc", path), ("local", to or self.here), **more)

    def give(self, path, to=None, **more):
        return self.ask(("local", path), ("pc", to or self.there), **more)

    def job(self, answer, *states: str, seconds: float = 30) -> dict:
        assert answer.status_code == 202, answer.text
        until = time.time() + seconds
        while time.time() < until:
            job = self.client.get(f"/api/v1/jobs/{answer.json()['id']}").json()
            if job["status"] in (states or ("succeeded", "failed", "canceled")):
                return job
            time.sleep(0.02)
        raise AssertionError(job)

    def done(self, answer) -> dict:
        job = self.job(answer)
        assert job["status"] == "succeeded", job
        return job["result"]

    def left(self) -> list[str]:
        """どちらの機械にも、残っていてはいけない物（広げかけのフォルダ・預かり・片付けの控え）。"""
        from app.addon_runtime import grants

        root = grants.lending_root()
        return [str(one) for one in [*self.here.rglob(".aonexis-copy-*"), *self.there.rglob(".aonexis-copy-*"), *root.glob("uploads/*/*"), *root.glob("desk/*")]]

    def quiet(self) -> None:
        """後始末は裏で終わることがある。終わるまで待ち、残っていないことを見る。"""
        from app.jobs import service as jobs

        until = time.time() + 10
        while time.time() < until and (self.left() or any(job.status in ("queued", "running") for job in jobs.list_jobs("files.machine_", 100))):
            time.sleep(0.02)
        assert self.left() == []


@pytest.fixture()
def two(admin_client, mocks, monkeypatch, tmp_path):  # noqa: F811
    from app.addon_runtime import grants
    from app.addons import desk_copy, lending, registry, remote, remote_run
    from app.models_mgmt import node_wake, nodes

    async def quiet(*_args, **_kwargs):
        return None

    (tmp_path / "data").mkdir()
    for module in (registry, remote, grants):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")
    for module in (lending, remote, remote_run):
        module.reset_for_tests()
    registry.reset_runtime_state_for_tests()
    monkeypatch.setattr(nodes, "probe_all", quiet)
    monkeypatch.setattr(node_wake, "wake", lambda *_args: pytest.fail("写しのために、寝ている機械を起こした"))
    monkeypatch.setattr(remote, "RETRY_S", 0.02)
    base = _sandbox / f"copy-{uuid.uuid4().hex[:8]}"
    relay = Relay(admin_client)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    nodes.create(name="推論 PC", base_url=relay.url, api_key=key, trust="home_lan", trust_ack=True, node_id="pc")
    pair = Two(admin_client, relay, base)
    assert admin_client.post("/api/v1/addon-borrow/machines/pc/request", headers=CSRF_HEADERS).status_code == 200
    pair.allow(desk=True)
    assert [node["id"] for node in desk_copy.usable()] == ["pc"]
    yield pair
    relay.on = lambda method, path: None
    relay.down = False
    pair.quiet()
    relay.close()
    shutil.rmtree(base, ignore_errors=True)
    lending.reset_for_tests()


def fill(folder, name="研究"):
    top = folder / name
    (top / "空").mkdir(parents=True)
    for number in range(30):
        (top / f"データ {number}.csv").write_text(f"{number}\n" * number)
    (top / "big.bin").write_bytes(os.urandom(9 * 1024 * 1024))
    return top


def same(one, other) -> bool:
    def view(top):
        return {str(path.relative_to(top)): path.read_bytes() if path.is_file() else None for path in top.rglob("*")}
    return view(one) == view(other)


# ---------------------------------------------------------------- 写す
def test_a_folder_goes_both_ways_and_the_source_stays(two):
    """相手 → 手元 → 相手。同じ名前には番号が付き、元は残り、だれが何を写したかが両方の監査に残る。"""
    top = fill(two.there)
    taken = two.done(two.take(top))
    assert taken["path"] == str(two.here / "研究") and taken["machine"] == "local" and (taken["files"], taken["folders"], taken["skipped_count"]) == (31, 2, 0)
    assert same(top, two.here / "研究")
    given = two.done(two.give(two.here / "研究"))
    assert given["path"] == str(two.there / "研究 (2)") and given["machine"] == "pc" and same(top, two.there / "研究 (2)")
    two.quiet()
    (_, _, read, who), (_, _, write, _) = audits("desk.tree.read")[-1], audits("desk.tree.write")[-1]
    assert read["path"] == str(top) and read["files"] == 31 and read["name"] and who.startswith("lend:")
    assert write["path"] == str(two.there / "研究 (2)")
    assert [row[2]["to"]["machine"] for row in audits("files.machine_copy")[-2:]] == ["local", "pc"]


def test_one_file_and_what_was_left_out(two):
    (two.there / "結果.csv").write_text("1,2\n")
    assert two.done(two.take(two.there / "結果.csv"))["path"] == str(two.here / "結果.csv") and (two.here / "結果.csv").read_text() == "1,2\n"
    top = two.here / "p"
    top.mkdir()
    (top / "a").write_text("a")
    (top / "link").symlink_to("/etc/passwd")
    job = two.job(two.give(top))
    assert job["result"]["skipped"] == [{"path": "link", "why": "リンクです"}] and any("link（リンクです）" in str(event.get("message")) for event in job["events"])
    assert [one.name for one in (two.there / "p").iterdir()] == ["a"]


# ---------------------------------------------------------------- 切れる・壊れる・変わる
@pytest.mark.parametrize("way", ["take", "give"])
def test_rebuildable_parts_stay_behind_when_asked(two, way):
    """目的: skip_rebuilt なら、どちら向きでも node_modules などを送らず、除いた物を結果と記録に出す。言わなければ全部を写す（Files の写し）。
    評価: 相手から取るときは途中で切り、続きからでも同じ物として取れることも見る（除き方が変わると、ETag が合わず失敗する）。"""
    top = fill(two.there if way == "take" else two.here)
    (top / "node_modules" / "pkg").mkdir(parents=True)
    (top / "node_modules" / "pkg" / "index.js").write_text("x")
    two.relay.cut = [("GET", "/desk/tree", 5 * 1024 * 1024)] if way == "take" else []
    job = two.job(getattr(two, way)(top, skip_rebuilt=True))
    assert job["status"] == "succeeded" and not two.relay.cut, job
    arrived = (two.here if way == "take" else two.there) / "研究"
    assert job["result"]["rebuilt"] == ["node_modules"] and job["result"]["skipped_count"] == 0 and not (arrived / "node_modules").exists()
    assert (arrived / "big.bin").read_bytes() == (top / "big.bin").read_bytes()
    assert any("node_modules は入れていません。写した先で作り直せます" in str(event.get("message")) for event in job["events"])
    whole = two.done(getattr(two, way)(top))
    assert whole["rebuilt"] == [] and same(top, arrived.with_name("研究 (2)"))


def test_a_cut_line_continues_from_where_it_was(two):
    """途中で切れても、届いた区切りから続け、終わりまで届く。送る側は、返事だけが失われても二重に広げない。"""
    from app.addons.desk_tree import BLOCK

    top = fill(two.there)
    two.relay.cut = [("GET", "/desk/tree", BLOCK + 2 * 1024 * 1024), ("GET", "/desk/tree", 100)]
    two.done(two.take(top))
    asked = [path for method, path in two.relay.seen if method == "GET" and "/desk/tree" in path]
    assert same(top, two.here / "研究") and [re.search(r"block=(\d+)", path)[1] for path in asked] == ["0", "1", "1"]
    two.relay.cut = [("PUT", "/uploads/", 0), ("POST", "/desk/tree", 0)]
    assert two.done(two.give(two.here / "研究"))["path"] == str(two.there / "研究 (2)")
    assert sorted(one.name for one in two.there.iterdir()) == ["研究", "研究 (2)"] and same(top, two.there / "研究 (2)")


def test_damaged_content_is_never_put_in_place(two):
    fill(two.there)
    two.relay.damage = True
    job = two.job(two.take(two.there / "研究"))
    assert job["status"] == "failed" and "壊れています" in job["error"] and list(two.here.iterdir()) == []


def test_a_line_that_stays_cut_fails_and_leaves_nothing(two, monkeypatch):
    from app.addons import remote

    monkeypatch.setattr(remote, "RECONNECT_S", 0.3)
    fill(two.there)
    two.relay.cut = [("GET", "/desk/tree", 5 * 1024 * 1024)]
    two.relay.on = lambda method, path: setattr(two.relay, "down", "/desk/tree" in path)          # はじめの答えの後は、もう通じない
    job = two.job(two.take(two.there / "研究"))
    assert job["status"] == "failed" and "切れたまま戻りません" in job["error"] and list(two.here.iterdir()) == []


def test_a_source_that_changes_after_a_cut_is_not_mixed(two):
    """切れた後に元が変わっていたら、前半と後半をつながずに、理由を出して失敗する。"""
    top = fill(two.there)
    two.relay.cut = [("GET", "/desk/tree", 5 * 1024 * 1024)]

    def change(method, path):
        if "block=1" in path:
            (top / "big.bin").write_bytes(b"other")
    two.relay.on = change
    job = two.job(two.take(top))
    assert job["status"] == "failed" and "元の中身が変わりました" in job["error"] and list(two.here.iterdir()) == []


# ---------------------------------------------------------------- 取り消し
@pytest.mark.parametrize("way,at", [("take", "/desk/tree"), ("give", "/uploads/"), ("give", "/desk/tree")])
def test_canceling_stops_both_sides_and_cleans_up(two, way, at):
    """受け取りの途中・送っている途中・相手が広げている途中のどこでやめても、どちらの機械にも途中の物が残らない。"""
    top = fill(two.there if way == "take" else two.here)
    reached, go = threading.Event(), threading.Event()

    def hold(method, path):
        if at in path and method != "DELETE" and (way == "give" or "block=1" in path):
            reached.set()
            go.wait(10)
    two.relay.on = hold
    if way == "take":
        two.relay.cut = [("GET", "/desk/tree", 5 * 1024 * 1024)]           # 1 つ目の区切りを広げてから、次を待っている所で止める
    answer = getattr(two, way)(top)
    assert reached.wait(10)
    assert two.client.post(f"/api/v1/jobs/{answer.json()['id']}/cancel", headers=CSRF_HEADERS).status_code == 200
    time.sleep(0.1)
    go.set()
    assert two.job(answer)["status"] == "canceled"
    two.quiet()
    assert list((two.here if way == "take" else two.there).iterdir()) == [] and top.is_dir()


def _asleep_then_cancel(two, monkeypatch):
    """送っている途中で相手を眠らせ、写しをやめる。伝えるのを諦めるまで待つ。"""
    from app.addons import remote
    from app.models_mgmt import node_ops, node_wake, nodes

    async def alive(*_):
        return not two.relay.down

    async def wake(*_args, **_more):
        woken.append(1)
        return {"ok": False, "error": "起きません", "waited_s": 0.0}

    woken: list[int] = []
    monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: two.relay.down)
    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(node_wake, "wake", wake)
    monkeypatch.setattr(remote, "RECONNECT_S", 0.3)
    reached = threading.Event()

    def sleep(method, path):
        if method == "PUT" and "/uploads/" in path:
            two.relay.down = True
            reached.set()
    two.relay.on = sleep
    answer = two.give(fill(two.here))
    assert reached.wait(10)
    two.client.post(f"/api/v1/jobs/{answer.json()['id']}/cancel", headers=CSRF_HEADERS)
    two.job(answer)
    woken.clear()                                                                # 送っている間の分は、ここでは見ない
    two.relay.on = lambda method, path: None
    time.sleep(0.6)
    [row] = remote.load()["stops"]
    assert woken == [] and row["what"] == "copy" and two.left()                                  # 相手に、送った分が残っている


def test_a_canceled_copy_is_cleaned_up_when_the_sleeping_machine_comes_back(two, monkeypatch):
    """目的: 相手が眠っている間にやめた写しの預かりも、起こさずに、次に起きた時に消してもらうこと。評価: 起こせば落ちる（two の wake）。起きた後の健康確認 1 回で、預かりと控えが消える。対象: desk_copy._give・stops。"""
    from app.addons import remote
    from app.models_mgmt import nodes

    _asleep_then_cancel(two, monkeypatch)
    two.relay.down = False
    two.client.portal.call(nodes.probe, nodes.get("pc"))
    two.quiet()
    until = time.time() + 5
    while remote.load()["stops"] and time.time() < until:
        time.sleep(0.02)
    assert remote.load()["stops"] == [] and two.relay.count("DELETE", "/desk/tree") == 1


def test_a_copy_started_again_is_not_cleaned_up_by_the_old_cancel(two, monkeypatch):
    """目的: やめた写しをもう一度始めたとき（預かりの名前は同じ）、前の取り消しが後から届いて、いま送っている物を消さないこと。
    評価: 眠っている間にやめ、起きた所で同じ名前の続きを始め、途中で健康確認を入れる。写し終わり、取り消しは 1 度も届かない。対象: stops.forget。"""
    from app.addons import desk_copy, remote
    from app.models_mgmt import nodes

    _asleep_then_cancel(two, monkeypatch)
    [row] = remote.load()["stops"]
    two.relay.down = False
    node = nodes.get("pc")

    async def again():
        said = []

        def say(text, *_more):
            said.append(text)

        task = asyncio.ensure_future(desk_copy._give(node, str(two.here / "研究"), str(two.there), row["key"], say, False, None))  # noqa: SLF001
        while not any("送って" in one for one in said) and not task.done():
            await asyncio.sleep(0.005)
        await nodes.probe(node)
        return await task

    two.client.portal.call(again)
    assert same(two.here / "研究", two.there / "研究") and two.relay.count("DELETE", "/desk/tree") == 0 and remote.load()["stops"] == []


@pytest.mark.parametrize("what", ["run", "work"])
def test_the_real_lender_only_answers_about_a_run_it_knows(two, what):
    """目的: 取り消すために印だけで聞く頼みを、本物の貸す側が「知っている物の id を返す・知らなければ断る」で受け、新しい仕事を 1 つも始めないこと。
    評価: 本物の貸す口へ、知らない印と、相手の記録にある印で伝え、控えと仕事の数を見る。対象: stops._ASK、lending.start、work/lent.start。根拠: 偽の貸す側の答えが、本物と食い違わないようにする。"""
    from app.addons import lending, remote, stops
    from app.jobs import service as jobs
    from app.models_mgmt import nodes
    from app.work import lent

    two.allow(desk=True, work=True)
    node, before = nodes.get("pc"), {job.id for job in jobs.list_jobs("", jobs.MAX_JOBS)}
    records = lending._records() if what == "run" else lent._records()  # noqa: SLF001
    count = len(records)
    two.client.portal.call(stops.stop, node, what, [("知らない印", "")])
    [row] = remote.load()["stops"]
    assert row["missed"] and len(records) == count and {job.id for job in jobs.list_jobs("", jobs.MAX_JOBS)} == before
    borrower = two.client.get("/api/v1/addon-lending").json()["borrowers"][0]["id"]
    seen = []
    answer = {"run": lambda *_a: {"run_id": "r1", "state": "running"}, "work": lambda *_a: {"run": "r1", "state": "running"}}[what]
    held = {"id": "r1", "borrower_id": borrower, "borrower": borrower, "key": "知っている印", "state": "running"}
    with pytest.MonkeyPatch.context() as patch:
        async def canceled(*args):
            seen.append(args[-1])
            return answer()

        async def status(*_args):
            return answer()

        patch.setattr(lending, "_by_key", lambda _who, key: held if key == held["key"] else None)
        patch.setattr(lent, "_by_key", lambda _who, key: held if key == held["key"] else None)
        patch.setattr(lending, "status", status)
        patch.setattr(lent, "_view", answer)
        patch.setattr(lending if what == "run" else lent, "cancel", canceled)
        two.client.portal.call(stops.stop, node, what, [(held["key"], "")])
    assert seen == ["r1"] and [one["key"] for one in remote.load()["stops"]] == ["知らない印"]


def test_a_copy_asks_the_person_who_started_it(two, monkeypatch, tmp_path):
    """目的: 写している途中で相手が眠り、起こしてよいか聞くとき、写しを始めた本人に聞く（管理者だけに見える、持ち主の分からない問いにしない）。取り消せば、問いも消える。
    評価: 送っている途中で相手を休ませ、台帳の持ち主と、本人の一覧を見る。対象: desk_copy._give・DeskLink。根拠: 2027-01-02 の v0.492 の点検。"""
    from app.models_mgmt import node_ops, nodes
    from app.placement import asks, store

    async def alive(*_):
        return not two.relay.down

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: two.relay.down)
    monkeypatch.setattr(nodes, "machine_alive", alive)
    store.put_raw("prefs", {"wake": "ask"})
    asks.reset_for_tests()
    nodes.remember("pc", "games", False)
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "192.0.2.255"}})
    me = two.client.get("/api/v1/auth/me").json()["id"]
    two.relay.on = lambda method, path: setattr(two.relay, "down", method == "PUT" and "/uploads/" in path or two.relay.down)
    answer = two.give(fill(two.here))
    until = time.time() + 20
    while not asks._asks and time.time() < until:  # noqa: SLF001
        time.sleep(0.02)
    [question] = asks.listing(me, manager=False)
    assert [one.owner for one in asks._asks.values()] == [me] and question["answerable"] and question["target"] == "pc"  # noqa: SLF001
    assert two.client.post(f"/api/v1/jobs/{answer.json()['id']}/cancel", headers=CSRF_HEADERS).status_code == 200
    two.relay.on, two.relay.down = lambda method, path: None, False
    assert two.job(answer)["status"] == "canceled"
    two.quiet()
    assert asks.listing(me, manager=True) == []


def test_dropping_waits_for_a_piece_that_is_being_written(two, monkeypatch):
    """書いている最中に捨てると、書き終わりの記録だけが後から戻った（2026-12-28、2 台の確かめで 800 MB の取り消しの後に見つけた）。"""
    from app.addons import lending

    [row] = lending._borrowers()
    session = lending._session(row)
    upload = lending.add_upload(session, "t.tar", 100, "0" * 64)["upload_id"]
    writing, go = threading.Event(), threading.Event()
    monkeypatch.setattr(lending.os, "fsync", lambda _fd: (writing.set(), go.wait(5)))
    put = threading.Thread(target=lending.put_upload, args=(session, upload, 0, b"x" * 10))
    drop = threading.Thread(target=lending.drop_uploads, args=(session.id, "t.tar"))
    put.start()
    assert writing.wait(5)
    drop.start()
    time.sleep(0.1)
    go.set()
    put.join(5)
    drop.join(5)
    assert two.left() == []


# ---------------------------------------------------------------- 許可
def test_without_the_permission_nothing_is_read_or_written(two):
    """ファイルを使う許可は、ほかの許可とは別。無ければ相手の口が断り、手元も始める前に理由を出す。"""
    fill(two.there)
    (two.here / "a").write_text("a")
    two.allow(teams=True, work=True, desk=False)
    for answer in (two.take(two.there / "研究"), two.give(two.here / "a")):
        assert answer.status_code == 403 and answer.json()["detail"]["code"] == "desk_not_allowed" and "許可をしてください" in answer.json()["detail"]["message"]
    from app.addons import at, desk, lending, remote
    from app.models_mgmt import nodes
    from app.security import keystore

    headers = {**nodes.auth_headers(nodes.get("pc")), remote.SECRET_HEADER: keystore.unseal(remote.load()["machines"]["pc"]["secret"]), **at._version()}
    calls = [("GET", f"/tree?path={two.there}", None), ("GET", f"/look?path={two.there}&text=a", None), ("GET", "/look", None), 
             ("POST", "/tree", {"upload_id": "0" * 32, "path": str(two.there)})]
    for method, path, body in calls:
        answer = two.client.request(method, f"{LEND}/desk{path}", headers=headers, json=body)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (403, "lend_not_allowed"), path
        assert two.client.request(method, f"{LEND}/desk{path}", headers={"Authorization": headers["Authorization"]}, json=body).status_code == 403
        assert two.client.request(method, f"{LEND}/desk{path}", json=body).status_code == 401
    large = {"name": "x", "size": 2 * 1024 ** 3, "sha256": "0" * 64}
    assert two.client.post(f"{LEND}/uploads", headers=headers, json=large).status_code == 413              # 大きい預かりは、この許可がある相手だけ
    two.allow(desk=True)
    assert two.client.post(f"{LEND}/uploads", headers=headers, json=large).status_code == 201
    old = {**headers, desk.VERSION: "0.0.1"}                                   # 版が違う手元には、渡さず、書かせない
    for method, path, body in calls:
        answer = two.client.request(method, f"{LEND}/desk{path}", headers=old, json=body)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "desk_version"), path
    # 片づけは、写しの預かりだけを、版が違っても受ける
    copy = f"aonexis-copy-{'0' * 32}.tar"
    assert two.client.post(f"{LEND}/uploads", headers=headers, json={**large, "name": copy, "sha256": "1" * 64}).status_code == 201
    assert len(two.left()) == 4 and two.client.delete(f"{LEND}/desk/tree?name={copy}", headers={"Authorization": headers["Authorization"]}).status_code == 403
    assert two.client.delete(f"{LEND}/desk/tree?name={copy}", headers=old).status_code == 200 and len(two.left()) == 2
    assert two.client.delete(f"{LEND}/desk/tree?name=x", headers=headers).status_code == 422
    lending.drop_uploads(lending._borrowers()[0]["id"], "x")


def test_revoking_cuts_a_copy_that_is_under_way(two):
    fill(two.there)
    two.relay.cut = [("GET", "/desk/tree", 5 * 1024 * 1024)]
    two.relay.on = lambda method, path: "block=1" in path and two.allow(work=True)
    job = two.job(two.take(two.there / "研究"))
    assert job["status"] == "failed" and "許可" in job["error"] and list(two.here.iterdir()) == []


def test_revoking_while_sending_stops_at_once_and_leaves_nothing(two):
    """送っている途中で許可が切れたら、終わりまで送り続けず（2 台の確かめで 800 MB を送り切っていた）、理由を出して止まり、相手に送りかけを残さない。"""
    fill(two.here)
    two.relay.on = lambda method, path: method == "PUT" and "offset=4194304" in path and two.allow(work=True)
    job = two.job(two.give(two.here / "研究"))
    assert job["status"] == "failed" and "許可をしてください" in job["error"], job["error"]
    assert 2 <= two.relay.count("PUT", "/uploads/") <= 4 and list(two.there.iterdir()) == []
    two.quiet()


def test_the_flow_keeps_the_other_machine_awake_and_is_cut_when_revoked(two, monkeypatch):
    """流している間は、相手を眠らせない理由に出る。許可を取り消すと、次の頼みを待たずに、いま開いている流れが切れる。"""
    from app.addons import desk, desk_tree
    from app.models_mgmt import node_status

    fill(two.there)
    monkeypatch.setattr(desk, "RECENT_S", 0.0)
    reached, go, real, during = threading.Event(), threading.Event(), desk_tree.tree.Pack.read, []

    def slow(pack, size, offset):
        if offset and not reached.is_set():
            during.extend(node_status._desk())
            reached.set()
            go.wait(10)
        return real(pack, size, offset)
    monkeypatch.setattr(desk_tree.tree.Pack, "read", slow)
    answer = two.take(two.there / "研究")
    assert reached.wait(10)
    two.allow(work=True)
    until = time.time() + 5
    while desk._uses and time.time() < until:                                  # 読む所は止めたまま。流れだけが先に切れる
        time.sleep(0.02)
    assert during == ["ほかの機械の画面から使われている 1 台"] and not desk._uses
    go.set()
    job = two.job(answer)
    assert job["status"] == "failed" and "許可" in job["error"] and list(two.here.iterdir()) == []


def test_only_an_administrator_can_start_a_copy(two, monkeypatch):
    from app.security import deps

    with monkeypatch.context() as patch:
        patch.setattr(deps, "user_permissions", lambda _user: {"files.view", "files.edit", "workflows.run", "project_lab.edit"})
        assert two.take(two.there).status_code == 403
    assert two.relay.count("GET", "/desk/tree") == 0


# ---------------------------------------------------------------- 始める前に分かること
def test_what_cannot_work_is_refused_before_it_starts(two, monkeypatch):
    """寝ている・版が違う・場所が違うは、Job を作らずに理由を返す。寝ている機械は起こさない（fixture が、起こせば失敗にする）。"""
    from app.addons import desk_copy
    from app.models_mgmt import nodes

    (two.here / "a").write_text("a")

    def code(answer, status):
        assert answer.status_code == status, answer.text
        assert answer.json()["detail"]["message"]
        return answer.json()["detail"]["code"]

    assert code(two.ask(("local", two.here / "a"), ("local", two.here)), 422) == "same_side"
    assert code(two.ask(("pc", two.there), ("pc", two.there)), 422) == "same_side"
    assert code(two.give(two.here / "nothing"), 404) == "path_not_found"
    assert code(two.give("/etc/passwd"), 403) == "path_refused"
    assert code(two.take(two.there, "/etc"), 403) == "path_refused"
    assert code(two.take(two.there, two.here / "a"), 409) == "path_refused"
    assert code(two.ask(("nobody", two.there), ("local", two.here)), 404) == "machine_missing"
    two.relay.version = "0.1.0"
    assert code(two.take(two.there), 409) == "desk_version"
    two.relay.version = ""
    two.relay.down = True
    assert code(two.take(two.there), 503) == "machine_unreachable"
    monkeypatch.setattr(nodes, "can_wake", lambda _power: True)
    asleep = two.take(two.there)
    assert code(asleep, 409) == "machine_asleep" and asleep.json()["detail"]["can_wake"] is True
    two.relay.down = False
    two.client.portal.call(nodes.probe, nodes.get("pc"))
    monkeypatch.setattr(nodes, "effective_trust", lambda _node: ("external", "手元として登録されていません"))
    assert code(two.give(two.here / "a"), 403) == "lender_not_hand"
    assert two.done(two.take(two.there))["files"] == 0                                    # 読むだけなら、手元と確かめられていない機械からでもよい
    assert desk_copy.jobs.list_jobs("files.machine_receive", 1) == [] or two.relay.count("POST", "/desk/tree") == 0


@pytest.mark.parametrize("path,code", [("/etc", "path_refused"), ("/etc/passwd", "path_refused"), ("../../..", "path_refused"), ("nothing", "path_not_found")])
def test_the_other_side_keeps_its_own_file_rules(two, path, code):
    """相手の置き場の外・見せない場所は、相手が断る。手元の Job は、その理由で失敗する。"""
    from app.config import data_dir

    where = path if path.startswith("/") else f"{two.there}/{path}"
    job = two.job(two.take(where))
    assert job["status"] == "failed" and list(two.here.iterdir()) == [], job
    (two.here / "a").write_text("a")
    assert two.job(two.give(two.here / "a", where))["status"] == "failed"
    for secret in (data_dir(), data_dir() / "secret.key"):
        assert two.job(two.take(secret, two.here))["status"] == "failed"
    assert sorted(one.name for one in two.here.iterdir()) == ["a"]


@pytest.mark.parametrize(("seen", "why"), [(False, "ディスクの空きが少ない"), (True, "空き容量")])
def test_no_room_on_the_receiving_side(two, monkeypatch, seen, why):
    """目的: 受ける側に空きが無ければ、どちら向きの写しも理由を出して失敗し、途中の物を残さない。空きは 30 秒覚えているので、もう分かっている時（始める前に断る）と、まだ前の値が残っている時（書く前に断る）の両方。
    評価: 覚えている空きをどちらかに決めて（前後の試験へ漏らさず、時間でも変わらない）、両向きに写す。対象: maintenance.service.require_room・archives。"""
    from app.files import archives
    from app.addons import lending
    from app.maintenance import service

    monkeypatch.setattr(service, "_disk_seen", {two.here.stat().st_dev: (time.monotonic() + 3600, "ok", 10**12)} if seen else {})
    top = fill(two.there)
    full = lambda _path: shutil._ntuple_diskusage(10**12, 10**12, 65 * 1024 * 1024)  # noqa: E731
    monkeypatch.setattr(archives.shutil, "disk_usage", full)
    job = two.job(two.take(top))
    assert job["status"] == "failed" and why in job["error"] and list(two.here.iterdir()) == []
    assert lending.shutil is archives.shutil
    job = two.job(two.give(top))
    assert job["status"] == "failed" and "空き容量" in job["error"]


# ---------------------------------------------------------------- 落ちたとき
def test_a_restart_resumes_the_copy_and_leftovers_are_swept(two):
    """手元が落ちた後は、同じ引数で始め直せる。相手が落ちて残った広げかけは、掃除が消す。"""
    from app.addons import desk_copy, desk_tree
    from app.files import tree
    from app.jsonfile import write_json

    top = fill(two.there)
    token = uuid.uuid4().hex
    params = {"to_here": True, "machine": "pc", "name": "推論 PC", "path": str(top), "folder": str(two.here), "token": token}
    left = tree.box_in(two.here, token)
    (left / "data" / "half").mkdir(parents=True)
    desk_copy._cleanup(params)
    assert not left.exists()
    (left / "data" / "half").mkdir(parents=True)                                         # 落ちた時の残りがあっても、続きから始まる
    job = two.client.portal.call(lambda: _made(desk_copy, params))
    until = time.time() + 20
    while job.status in ("queued", "running") and time.time() < until:
        time.sleep(0.02)
    assert job.status == "succeeded" and same(top, two.here / "研究") and not left.exists()

    other = uuid.uuid4().hex
    left = tree.box_in(two.there, other)
    (left / "data").mkdir(parents=True)
    write_json(desk_tree._notes() / f"{other}.json", {"folder": str(two.there)})
    desk_tree._sweep()
    assert not left.exists() and two.left() == []


def test_the_copy_is_known_to_the_app_when_it_starts():
    """起動しただけで、続きから始められる Job に登録されている（使うときまで読み込まないと、再起動の後に続かない。2026-12-28、2 台の確かめで見つけた）。"""
    code = "import app.main; from app.jobs import service; print('files.machine_copy' in service._resumable_kinds)"
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=120)
    assert done.stdout.split()[-1:] == ["True"], done.stderr[-2000:]


async def _made(desk_copy, params):
    return desk_copy.jobs.create(desk_copy.KIND, desk_copy._title(params), desk_copy._runner(params), owner_user_id=1, resume=params)


def test_a_file_on_the_other_machine_can_be_attached_to_a_chat(two, monkeypatch):
    """目的: 会話の添付に、相手のファイルを選べる。手元へ写してから、ふつうの添付と同じ決まり（種類・大きさ）で扱い、途中の物は残さない。"""
    import io
    import zipfile

    from app.config import data_dir
    from app.security import deps
    from app.workflows import chat_attachments, chat_persist

    kept = []

    async def register(conv_id, text, source, **_kwargs):
        kept.append((source, text))
        return {"added_chunks": 1}

    monkeypatch.setattr(chat_persist, "register_chat_document", register)
    conv = two.client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS, json={"title": "t"}).json()["id"]

    def attach(path, machine="pc", conv_id=conv):
        return two.client.post(f"/api/v1/chat/conversations/{conv_id}/attachments/from-machine", headers=CSRF_HEADERS, json={"machine": machine, "path": str(path)})

    (two.there / "メモ.md").write_text("研究のメモ")
    (two.there / "図.png").write_bytes(b"\x89PNG")
    with zipfile.ZipFile(two.there / "data.zip", "w") as packed:
        packed.writestr("a.txt", "a")
    text, image, archive = (attach(two.there / name) for name in ("メモ.md", "図.png", "data.zip"))
    assert [answer.status_code for answer in (text, image, archive)] == [201, 201, 201], text.text + image.text + archive.text
    assert text.json()["name"] == "メモ.md" and kept == [("メモ.md", "研究のメモ")]
    assert image.json()["kind"] == "image" and chat_attachments._attachment_root(conv).joinpath(image.json()["id"]).read_bytes() == b"\x89PNG"
    assert archive.json()["kind"] == "archive" and archive.json()["files"] == 1
    assert audits("machine_files")[-1][2] == {"action": "attach", "path": str(two.there / "data.zip"), "via": "chat"}

    monkeypatch.setattr(chat_attachments, "MAX_ATTACHMENT_BYTES", 1024)
    (two.there / "big.csv").write_text("1" * 1025)
    (two.there / "folder").mkdir()
    (two.there / "x.exe").write_bytes(b"\0")
    big, folder, kind = attach(two.there / "big.csv"), attach(two.there / "folder"), attach(two.there / "x.exe")
    assert (big.status_code, folder.status_code, kind.status_code) == (403, 403, 415) and "大きすぎます" in big.text and "フォルダは選べません" in folder.text
    assert attach(two.there / "nothing").status_code == 404 and attach("/etc/passwd").status_code == 403
    assert attach(two.there / "メモ.md", machine="nothing").status_code == 404
    asked = []
    two.relay.on = lambda method, path: asked.append(path)
    assert attach(two.there / "メモ.md", conv_id="nothing").status_code == 404 and not asked        # 会話が無ければ、取りにも行かない
    with monkeypatch.context() as patch:
        patch.setattr(deps, "user_permissions", lambda _user: {"workflows.run", "files.view"})
        assert attach(two.there / "メモ.md").status_code == 403
    assert not list((data_dir() / "tmp").glob("attach-*"))
