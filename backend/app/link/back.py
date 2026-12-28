"""6 桁で 1 回つないだとき、逆向き（相手から、この機械）も同じ 1 回で使えるようにする（docs/connect-machines.md「両方向」）。

- 手元（give）: 相手だけの許可と鍵を仮に作り、この機械の宛先の候補（Tailscale の住所だけ）と一緒に、できたばかりのつながりで渡す。
- 相手（accept）: 候補の `GET /link/info` を見て、つないだばかりの機械だと確かめられた 1 つだけを、自分の機械として登録する。
  受けるのは番号 1 つにつき 1 回・候補は 3 つまで・Tailscale の住所だけ。何が答えたかは返さない（好きな宛先を調べる口にしない）。

届かなくても、先にできた片道はそのまま。逆向きの許可と鍵は消える（消せなくても、仮の許可は 2 分で消える）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from app.addons import lending, remote
from app.addons.lending import LendError
from app.addons.remote import RemoteError
from app.config import get_config
from app.link import join, offer
from app.models_mgmt import node_pair, nodes
from app.models_mgmt.node_pair import PairError
from app.platforms import host
from app.power import lent

logger = logging.getLogger("control_deck.link")
MAX_HOSTS = 3
GIVE_S, REACH_S, SETTLE_S = 60.0, 10.0, 35.0          # 手元が待つ長さ・相手が宛先を確かめる長さ・確定を待つ長さ（仮の許可の 2 分より短く）
AGAIN = "もう一度「機械を追加」でつないでください"


# ---------------------------------------------------------------- 手元
async def own_hosts() -> tuple[list[dict[str, str]], str]:
    """相手から見える、この機械の宛先（[{url, address}]）。無ければ、その理由と直し方。`tailscale serve` の https があれば先に出す。"""
    status, state = await node_pair.tailscale("status")
    ips = [str(ip) for ip in (status.get("Self") or {}).get("TailscaleIPs") or [] if nodes.in_tailnet(str(ip))]
    if state != "ok" or status.get("BackendState", "Running") != "Running" or not ips:
        return [], f"この機械で Tailscale が動いていません。Tailscale を入れてつなぎ、{AGAIN}"
    server, address = get_config().server, next((ip for ip in ips if ":" not in ip), ips[0])
    hosts = []
    for place, web in ((await node_pair.tailscale("serve", "status"))[0].get("Web") or {}).items():
        inner = urlsplit(str(((web.get("Handlers") or {}).get("/") or {}).get("Proxy") or ""))
        if inner.port == server.port and nodes._is_loopback(inner.hostname or ""):  # noqa: SLF001
            hosts.append({"url": f"https://{place.removesuffix(':443')}", "address": address})
    if server.host in ("0.0.0.0", "::", *ips):
        hosts.append({"url": f"http://{f'[{address}]' if ':' in address else address}:{server.port}", "address": address})
    return hosts[:MAX_HOSTS], "" if hosts else (f"この機械の AONEXIS は、外からの通信を受けていません。この機械で「tailscale serve --bg {server.port}」を 1 回動かし、{AGAIN}")


async def give(node: dict, instance_id: str, addons: list[str], permits: dict[str, bool], user_id: int) -> dict[str, str]:
    """つないだばかりの相手に、この機械も使わせる。{state: linked | failed | kept, message}。kept は、失敗したが、前からの許しが残っている。"""
    hosts, why = await own_hosts()
    if not hosts:
        return await _not_given(instance_id, why)
    refused = False
    why = f"{node['name']} の側で登録できませんでした"
    row, secret, key = await asyncio.to_thread(lending.link, node["name"], instance_id, addons, permits, user_id)
    try:
        body = {"os": host.node_kind, "hosts": hosts, "api_key": key, "secret": secret, "borrower_id": row["id"], "network": await asyncio.to_thread(lent.network)}
        async with asyncio.timeout(GIVE_S), remote.Link(node) as line:
            await line.call("POST", "/back", json=body, timeout=GIVE_S)
    except (RemoteError, TimeoutError) as exc:
        code = exc.code if isinstance(exc, RemoteError) else "timeout"
        refused = code.startswith("back_")                    # 相手が、登録していないと言った
        logger.warning("つないだ相手から、この機械を使えるようにできません node=%s code=%s", node["id"], code)
        why = (f"{node['name']} から、この機械へ届きませんでした。両方の機械で Tailscale がつながっているかを確かめて、{AGAIN}" if code in ("back_unreachable", "timeout")
               else f"{node['name']} の AONEXIS が古いため、逆向きにはつなげません。更新してから、もう一度つないでください" if code == "lend_unsupported" else f"{why}（{exc}）")
    finally:
        held = await asyncio.shield(asyncio.to_thread(lending.held, row["id"]))          # 相手が確定していれば残し、まだなら消す
    if held and refused:                                      # 確定した後で登録に失敗し、やめる知らせだけが届かなかった
        await lending.revoke(row["id"])
    return {"state": "linked", "message": ""} if held and not refused else await _not_given(instance_id, why)


async def _not_given(instance_id: str, why: str) -> dict[str, str]:
    kept = await asyncio.to_thread(lending.lent_to, instance_id.__eq__)
    return {"state": "kept" if kept else "failed", "message": why}


async def take_back(instance_id: str) -> dict[str, str] | None:
    """逆向きを切にしてつないだ。前に許した物があれば取り消す。"""
    rows = await asyncio.to_thread(lending.lent_to, instance_id.__eq__)
    for row in rows:
        await lending.revoke(row["id"])
    return {"state": "revoked", "message": ""} if rows else None


# ---------------------------------------------------------------- 相手
async def _reach(hosts: list[dict[str, str]], instance: str) -> tuple[str, list[str]] | None:
    """候補のうち、つないだばかりの機械だと確かめられた物（先に書いてある物を優先）。"""
    async def one(url: str, address: str) -> tuple[str, list[str]] | None:
        try:
            parts = urlsplit(url)
            if not nodes.in_tailnet(address) or (parts.scheme != "https" and parts.hostname != address):
                return None
            addresses = nodes.link_addresses(url, address)               # 名前は引かない。知らされた Tailscale の住所だけへ出る
            root = nodes.validate_base_url(url, addresses)
        except ValueError:
            return None
        status, body = await join.ask(root, addresses)
        same = status == 200 and isinstance(body, dict) and body.get("schema") == offer.SCHEMA and body.get("instance") == instance
        return (root, addresses) if same else None

    return next((found for found in await asyncio.gather(*[one(**each) for each in hosts[:MAX_HOSTS]]) if found), None)


async def accept(borrower_id: str, given: dict[str, Any], username: str) -> dict:
    """つないだばかりの相手を、この機械からも使えるように、自分の機械として登録する。登録した機械を返す。"""
    given = {**given, **offer.take_back(borrower_id)}
    done = False
    try:
        async with asyncio.timeout(REACH_S):
            place = await _reach(given["hosts"], offer.instance_of(given["instance_id"]))
        if place is None:
            raise LendError(502, "back_unreachable", "この機械から、つないだ機械へ届きません")
        if await asyncio.to_thread(join._through_agent, *place):  # noqa: SLF001
            raise LendError(409, "back_failed", "この機械を、もう代理でつないであります")
        node = await join.enter(*place, given, username, wait=SETTLE_S)
        done = True
    except TimeoutError as exc:
        raise LendError(504, "back_unreachable", "この機械から、つないだ機械へ届きません") from exc
    except PairError as exc:
        raise LendError(502 if exc.status >= 500 else 409, "back_failed", exc.message) from exc
    finally:
        offer.back_done(borrower_id, done)
    await nodes.probe(node)               # すぐ使えるように、モデルの一覧を読む（https は、ここで証明書も確かめる）
    return node
