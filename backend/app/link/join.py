"""ほかの AONEXIS へ、相手の画面に出た 6 桁でつなぐ側（docs/connect-machines.md）。

1 回の操作で、機械の登録（自分の機械＝home_lan）・貸し借りの許可・起こし方までを入れる。順は、
番号を送って鍵と許可をもらう → こちらに登録する → 「登録を終えた」と知らせる（相手の仮の許可が本物になる）。
途中で失敗したら、こちらの登録を元へ戻し、相手にはやめると伝える。伝わらなくても、相手の仮の許可と鍵は 2 分で消える。

番号と鍵が見える道（家の LAN の平文）へは送らない。相手も断るが、送ってからでは遅い。
設定（egress.lan_allowed_hosts）は要らない。管理者が選んだ 1 つの住所だけを、登録が持つ。
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.addons import remote
from app.link import offer
from app.link.offer import SCHEMA
from app.models_mgmt import node_pair, nodes
from app.models_mgmt.node_pair import PairError
from app.web_collector import egress

logger = logging.getLogger("control_deck.link")
PORT = 8765
TIMEOUT = 30.0                 # 相手は、起こし方を調べてから答える
SETTLE_TRIES = 3
HEADERS = {"X-Requested-With": "ControlDeck"}
INSECURE = "この道は暗号化されていないため、番号と鍵が見えてしまいます。相手の Tailscale の住所（100. で始まる）か、https:// で始まる住所を入れてください"


def _lookup(name: str) -> list[str]:
    try:
        return [str(row[4][0]) for row in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        return []


async def _place(text: str, address: str = "") -> tuple[str, list[str]]:
    """宛先の書き方（住所・名前・https の URL）から、(相手の AONEXIS の根の URL, つなぐ住所)。番号の見える道なら PairError。
    許すのは、ここで決めた住所だけで、登録が持つ（nodes.link_addresses）。設定は書き換えない。この機械の中（loopback）は、許しが要らないので空。"""
    text = str(text or "").strip().rstrip("/")
    try:
        if text.lower().startswith("https://"):
            root, host = text, (urlsplit(text).hostname or "").lower()
            if not address and host.endswith(".ts.net"):         # Tailscale の名前は、引けない機械でも、Tailscale が住所を知っている
                address = next((peer["ip"] for peer in (await node_pair.tailscale_peers())[0] if peer.get("dns") == host), "")
        else:
            host, port = node_pair.parse_host(text, PORT)
            if not (nodes._is_loopback(host) or nodes.in_tailnet(host)):  # noqa: SLF001 - Tailscale の相手の名前なら、住所にして登録する
                host = next((ip for ip in await asyncio.to_thread(_lookup, host) if nodes.in_tailnet(ip)), host)
            root = f"http://{f'[{host}]' if ':' in host else host}:{port}"
            if not nodes.secure_transport({"base_url": root}):
                raise PairError(422, "link_insecure", INSECURE)
        addresses = [] if nodes._is_loopback(host) else await asyncio.to_thread(nodes.link_addresses, root, address)  # noqa: SLF001
        return nodes.validate_base_url(root, addresses), addresses
    except ValueError as exc:
        raise PairError(422, "bad_address", f"この住所へはつなげません（{exc}）") from exc


def _base(root: str, addresses: list[str]) -> str:
    return nodes.normalize_url(root + nodes.AONEXIS_LLM, addresses)


def _known(base: str, instance: str) -> dict | None:
    """もう登録してある、同じ AONEXIS（住所を変えてつなぎ直したときも、2 台目にしない）。"""
    return nodes.node_for_url(base) or next((n for n in nodes.list_nodes() if instance and n.get("instance") == instance), None)


def _through_agent(root: str, addresses: list[str]) -> dict | None:
    """同じ機械を、もう代理でつないであるか。"""
    hosts = {urlsplit(root).hostname or "", *addresses}
    return None if not addresses else next(
        (n for n in nodes.list_nodes() if urlsplit(n["base_url"]).hostname in hosts and (n.get("pair_client_id") or urlsplit(n["base_url"]).port == node_pair.PAIR_PORT)), None)


async def ask(root: str, addresses: list[str]) -> tuple[int, Any]:
    """`GET /link/info`。(状態, 本文)。答えなければ (0, None)。"""
    try:
        async with nodes.http_client({"linked": addresses}, root, timeout=node_pair.INFO_TIMEOUT) as client:
            response = await client.get(f"{root}/api/v1/link/info", headers=HEADERS)
        return response.status_code, response.json()
    except (httpx.HTTPError, egress.EgressRejected, ValueError, OSError):
        return 0, None


async def look(text: str, label: str = "", address: str = "") -> tuple[dict | None, str]:
    """1 台に、名前と窓の様子を聞く。(見つかった機械, 使えない理由)。AONEXIS が答えなければ、どちらも空。"""
    try:
        root, addresses = await _place(text, address)
    except PairError as exc:
        return None, exc.message
    status, body = await ask(root, addresses)
    if _refusal(body)[0] == "link_insecure":
        return None, f"AONEXIS は見つかりましたが、つなげません。{INSECURE}"
    if status != 200 or not isinstance(body, dict) or body.get("schema") != SCHEMA:
        return None, ""
    agent, instance = _through_agent(root, addresses), str(body.get("instance") or "")[:64]
    return {"via": "aonexis", "host": text, "label": label, "name": str(body.get("name") or label or text)[:60],
            "kind": str(body.get("os") or "linux")[:20], "profile": "", "version": str(body.get("version") or "")[:30],
            "pairing_open": body.get("open") is True, "registered": agent is not None, "registered_as": agent["name"] if agent else "",
            "relink": _known(_base(root, addresses), instance) is not None, "instance": instance}, ""


def once(rows: Iterable[dict]) -> list[dict]:
    """同じ AONEXIS が、住所と https の名前の両方で答えたら、1 行にする。"""
    kept: dict[str, dict] = {}
    for row in rows:
        kept.setdefault(row["instance"] or row["host"], row)
    return list(kept.values())


def _refusal(body: Any) -> tuple[str, str]:
    detail = body.get("detail") if isinstance(body, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    return str(detail.get("code") or "")[:64], str(detail.get("message") or "")[:300]


async def _pair(root: str, addresses: list[str], code: str, back: bool) -> dict[str, Any]:
    """番号を送り、この機械だけの鍵と許可をもらう。back は、続けて、こちらの機械も相手から使えるようにするか（link/back.py）。"""
    body = {"code": code, "name": remote.own_name()[:60], "instance_id": await asyncio.to_thread(remote._instance_id), "back": back}  # noqa: SLF001
    try:
        async with nodes.http_client({"linked": addresses}, root, timeout=TIMEOUT) as client:
            response = await client.post(f"{root}/api/v1/link/pair", json=body, headers=HEADERS)
    except (httpx.HTTPError, egress.EgressRejected, OSError) as exc:
        raise PairError(502, "unreachable", f"相手の機械へ接続できませんでした（{exc.__class__.__name__}）") from exc
    try:
        given = response.json()
    except ValueError:
        given = None
    if response.status_code in (404, 405):
        raise PairError(409, "link_unsupported", "相手の AONEXIS が古いため、番号でつなげません。相手の機械で更新してください")
    if response.status_code != 200:
        why, message = _refusal(given)
        raise PairError(response.status_code if response.status_code in (403, 409, 429) else 502, why or "refused",
                        message or f"相手の機械が断りました（{response.status_code}）")
    if not (isinstance(given, dict) and given.get("schema") == SCHEMA
            and all(isinstance(given.get(key), str) and 16 <= len(given[key]) <= 512 for key in ("api_key", "secret", "borrower_id", "instance_id"))):
        raise PairError(502, "bad_answer", "相手の機械の答えの形が正しくありません")
    return given


def _register(base: str, addresses: list[str], given: dict[str, Any], before: dict | None, username: str) -> dict:
    """自分の機械として登録する。同じ機械が登録してあれば、名前や使い方を残して入れ直す。"""
    network = node_pair.sanitize_network(given.get("network"))
    power, summary, filled = node_pair.plan_power(network)
    kind = given.get("os") if given.get("os") in nodes.KINDS else "linux"
    ours = {"linked": addresses, "instance": offer.instance_of(given["instance_id"])}
    agent_power, pair_auto = network and network["power"], {**summary, "fields": ["name", "base_url", "kind", "trust", "lend", *filled]}
    if before is None:
        name = node_pair._unique_name(str(given.get("name") or urlsplit(base).hostname)[:60])  # noqa: SLF001
        taken = {n["id"] for n in nodes.list_nodes()}
        slug = node_pair._slug(name)  # noqa: SLF001
        return nodes.create(name=name, base_url=base, api_key=given["api_key"], kind=kind, trust="home_lan", trust_ack=True, username=username,
                            power=power, agent_power=agent_power, pair_auto=pair_auto, **ours,
                            node_id=f"{slug}-{secrets.token_hex(2)}" if slug in {*taken, nodes.LOCAL_ID} else slug)
    patch: dict[str, Any] = {"base_url": base, **ours, "api_key": given["api_key"], "kind": kind, "trust": "home_lan", "trust_ack": True, "enabled": True}
    if power["wake"] == "wol":               # 前から決めてある起こし方（家のハブなど）は変えず、宛先だけを新しくする
        chosen = nodes.can_wake(before.get("power") or {})
        patch["power"] = {key: power[key] for key in ("mac_address", "broadcast", "wake_port", *(() if chosen else ("wake",)))}
    nodes.update(before["id"], patch, username=username)
    nodes.remember(before["id"], "agent_power", agent_power)
    nodes.remember(before["id"], "pair_auto", pair_auto)
    return nodes.get(before["id"]) or before


async def _tell(node: dict, given: dict[str, Any], method: str) -> httpx.Response:
    """相手に、登録を終えた（PUT）・やめる（DELETE）と伝える。"""
    base = node["base_url"]
    async with nodes.http_client(node, base, timeout=TIMEOUT) as client:
        return await client.request(method, f"{base}/lend/borrowers/me",
                                    headers={"Authorization": f"Bearer {given['api_key']}", remote.SECRET_HEADER: given["secret"]})


async def _settle(node: dict, given: dict[str, Any]) -> dict[str, Any]:
    for left in reversed(range(SETTLE_TRIES)):
        try:
            response = await _tell(node, given, "PUT")
            break
        except httpx.HTTPError as exc:
            if not left:
                raise PairError(502, "confirm_failed", "つなぐ途中で、相手の機械と切れました。登録は取り消しました。もう一度、新しい番号でつないでください") from exc
            await asyncio.sleep(1)
    if response.status_code != 200:
        raise PairError(502, "confirm_failed", f"相手の機械が、つなぐのを終えられませんでした（{response.status_code}）。登録は取り消しました。もう一度、新しい番号でつないでください")
    return response.json()


async def link(text: str, code: str, *, username: str = "", back: bool = False) -> tuple[dict, str]:
    """番号でつなぎ、(登録した機械, 相手の見分け) を返す。失敗したら、どちらの機械にも残さない。"""
    root, addresses = await _place(text)
    if agent := await asyncio.to_thread(_through_agent, root, addresses):
        raise PairError(409, "already_registered", f"この機械は、もう代理でつながっています（{agent['name']}）")
    given = await _pair(root, addresses, code, back)
    return await enter(root, addresses, given, username), given["instance_id"]


async def enter(root: str, addresses: list[str], given: dict[str, Any], username: str) -> dict:
    """もらった鍵と許可で、相手を自分の機械として登録し、終えたと知らせる。途中で失敗したら、どちらの機械にも残さない。"""
    base = _base(root, addresses)
    before = await asyncio.to_thread(_known, base, offer.instance_of(given["instance_id"]))
    lent = await asyncio.to_thread(remote.permission, before) if before else {}
    node: dict | None = None
    try:
        node = await asyncio.to_thread(_register, base, addresses, given, before, username)
        await asyncio.to_thread(remote.adopt, node, given["borrower_id"], given["secret"])
        await asyncio.to_thread(remote.note, node, await _settle(node, given))
    except BaseException as exc:
        await asyncio.shield(_undo({"base_url": base, "linked": addresses}, given, node, before, lent))
        if isinstance(exc, (nodes.NodeError, remote.RemoteError)):
            raise PairError(422, "register_failed", str(exc)) from exc
        raise
    return node


async def _undo(place: dict, given: dict[str, Any], node: dict | None, before: dict | None, lent: dict[str, Any]) -> None:
    def ours() -> None:
        if before is not None:
            nodes.put_back(before)
            remote.put_back(before, lent)
        elif node is not None:
            nodes.delete(node["id"])

    try:
        await asyncio.to_thread(ours)
    finally:
        try:
            await _tell(place, given, "DELETE")
        except (httpx.HTTPError, egress.EgressRejected, OSError) as exc:
            logger.warning("つなぐのをやめたことを、相手に伝えられません（相手の仮の許可は 2 分で消えます）: %s", exc.__class__.__name__)
