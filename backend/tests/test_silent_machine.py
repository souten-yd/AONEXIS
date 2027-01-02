"""返事を待っている間に、相手の機械が眠った・電源が切れたとき。

目的: 寝た機械は接続を閉じないので、待つ側からは「長く考えている」と見分けが付かない。機械そのものが応答しないと確かめたら待つのをやめ、
  動いている限りは、どれだけ無音でも待つこと。
評価: 127.0.0.1 の偽の機械へ本物の nodes.http_client で頼み、つなぐ口（_tcp_backend）だけを「寝た機械」（新しい接続が終わらない）に替える。秒の決まりは短くする。
対象: file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/node_router.py, api:POST /api/v1/llm/v1/chat/completions
根拠: 2027-01-02 の通しの試し。答えの途中で推論 PC を眠らせると、110 秒たってもエラーも終わりも出なかった。使い回しの接続で頼んだ Add-on は、起こし始めるまで 65 秒かかった。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time

import httpcore
import httpx
import pytest

from app.models_mgmt import node_router, nodes
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture（登録と状態の片付け）

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"


def _piece(text: str) -> bytes:
    data = b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode() + b"\n\n"
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


class Machine:
    """偽の機械。script は 1 つの頼みへの答え方。asleep の間は、新しい接続が終わらない（つながっている接続は黙ったまま残る）。"""

    def __init__(self, monkeypatch, script) -> None:
        self.asleep, self.looks, self.asked = False, 0, 0
        outer = self

        class Line(httpcore.AnyIOBackend):
            async def connect_tcp(self, host, port, timeout=None, **kw):
                outer.looks += 1
                if outer.asleep:
                    await asyncio.sleep(timeout or 60)
                    raise httpcore.ConnectTimeout()
                return await super().connect_tcp(host, port, timeout=timeout, **kw)

        async def serve(reader, writer):
            with contextlib.suppress(asyncio.IncompleteReadError, OSError):
                while head := await reader.readuntil(b"\r\n\r\n"):
                    size = next((int(row.split(b":")[1]) for row in head.lower().split(b"\r\n") if row.startswith(b"content-length")), 0)
                    await reader.readexactly(size)
                    self.asked += 1
                    await script(self, writer)
                    await writer.drain()

        self.serve = serve
        monkeypatch.setattr(nodes, "_tcp_backend", lambda _node, _url: Line())
        for name, value in {"SILENT_S": 0.1, "LOOK_MAX_S": 0.2, "LOOK_TIMEOUT_S": 0.05, "LOOK_AGAIN_S": 0.02, "GONE_FIRST_S": 0.1, "GONE_S": 0.5}.items():
            monkeypatch.setattr(nodes, name, value, raising=False)

    @contextlib.asynccontextmanager
    async def up(self):
        server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        try:
            yield self.url
        finally:
            server.close()


async def _read(url: str, node: dict | None = None) -> list[bytes]:
    async with asyncio.timeout(5), nodes.http_client(node or {"id": "x"}, url, timeout=None) as client, client.stream("POST", url, json={}) as answer:
        return [chunk async for chunk in answer.aiter_bytes()]


def test_an_answer_from_a_machine_that_fell_asleep_ends(mocks, monkeypatch):  # noqa: F811
    """評価: 1 語流した後に眠ると、待つのをやめて MachineGone。その機械は、健康確認を待たずに外れる。"""
    async def script(machine, writer):
        writer.write(HEAD + _piece("あ"))
        machine.asleep = True

    machine = Machine(monkeypatch, script)
    node = {"id": "x", "name": "推論 PC"}

    async def go():
        async with machine.up() as url:
            with pytest.raises(httpx.ReadTimeout, match="推論 PC が応答しなくなりました"):
                await _read(url, node)
    asyncio.run(go())
    assert nodes.state("x").healthy is False


@pytest.mark.parametrize("before_head", [True, False])
def test_a_silent_machine_that_is_awake_is_waited_for(mocks, monkeypatch, before_head):  # noqa: F811
    """評価: 動いている機械が、外すまでの秒（0.5）の倍より長く黙っていても（長い読み込み・長く考えるモデル）、切らずに答えを受け取る。
    見に行くのは間を延ばしながら。黙っている間の接続は数回だけ。"""
    async def script(_machine, writer):
        writer.write(b"" if before_head else HEAD + _piece("あ"))
        await writer.drain()
        await asyncio.sleep(1.2)
        writer.write((HEAD if before_head else b"") + _piece("い") + b"0\r\n\r\n")

    machine = Machine(monkeypatch, script)

    async def go():
        async with machine.up() as url:
            return b"".join(await _read(url))
    assert json.dumps("い").encode() in asyncio.run(go())
    assert 2 <= machine.looks <= 9 and nodes.state("x").healthy is not False


def test_a_short_cut_does_not_throw_the_answer_away(mocks, monkeypatch):  # noqa: F811
    """評価: 途中で 0.25 秒だけつながらなくなっても（外すまでは 0.5 秒）、続きを受け取る。"""
    async def script(machine, writer):
        writer.write(HEAD + _piece("あ"))
        await writer.drain()
        machine.asleep = True
        await asyncio.sleep(0.35)
        machine.asleep = False
        await asyncio.sleep(0.5)
        writer.write(_piece("い") + b"0\r\n\r\n")

    machine = Machine(monkeypatch, script)

    async def go():
        async with machine.up() as url:
            return b"".join(await _read(url))
    assert json.dumps("い").encode() in asyncio.run(go())


def test_a_request_on_a_kept_connection_to_a_sleeping_machine_gives_up_soon(mocks, monkeypatch):  # noqa: F811
    """評価: 1 回目の接続が残っている間に眠り、同じ接続で頼むと、途中の無音より短い時間でやめる。起きている間の続けての頼みは、つなぎ直しも見に行くのも無い。"""
    async def script(machine, writer):
        if not machine.asleep:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    machine = Machine(monkeypatch, script)

    async def go():
        async with machine.up() as url:
            for _ in range(20):
                await _read(url)
            assert machine.looks == 1
            machine.asleep, began = True, time.monotonic()
            with pytest.raises(httpx.ReadTimeout):
                await _read(url)
            assert machine.asked == 21 and time.monotonic() - began < 0.45        # 途中で黙ったときの 0.5 秒を待っていない
    asyncio.run(go())


def test_a_cut_answer_says_why_and_an_unstarted_one_is_tried_again(mocks, monkeypatch):  # noqa: F811
    """目的: 1 文字でも流した後は、やり直さずに中断と理由を出すこと。まだ何も流していなければ、起こして送り直す道（_Retry）へ進むこと。
    評価: 同じ機械が、1 語流してから眠る・何も流さずに眠る、の 2 つ。どちらの後も、送っている数（inflight）が残らない。"""
    begun = True

    async def script(machine, writer):
        writer.write(HEAD + (_piece("あ") if begun else b""))
        machine.asleep = True

    machine = Machine(monkeypatch, script)

    async def go(url):
        node = nodes.create(name="推論 PC", base_url=url, api_key="k", trust="home_lan", trust_ack=True, node_id="pc")
        async with asyncio.timeout(5):
            answer = await node_router._relay(node, {"model": "m", "stream": True, "messages": []})      # noqa: SLF001
            return b"".join([chunk async for chunk in answer.body_iterator])

    async def both():
        nonlocal begun
        async with machine.up() as url:
            text = (await go(url)).decode()
            assert json.dumps("あ") in text and '"node_aborted"' in text and '"reason": "gone"' in text and "応答しなくなりました" in text and "[DONE]" in text
            assert nodes.state("pc").inflight == 0 and machine.asked == 1
            nodes.delete("pc")
            nodes.state("pc").healthy, machine.asleep, begun = None, False, False
            with pytest.raises(node_router._Retry):      # noqa: SLF001
                await go(url)
            assert nodes.state("pc").inflight == 0 and nodes.state("pc").healthy is False
    asyncio.run(both())
