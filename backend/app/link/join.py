"""ほかの AONEXIS へ、相手の画面に出た 6 桁でつなぐ側（docs/connect-machines.md）。

1 回の操作で、機械の登録（自分の機械＝home_lan）・貸し借りの許可・起こし方までを入れる。順は、
番号を送って鍵と許可をもらう → こちらに登録する → 「登録を終えた」と知らせる（相手の仮の許可が本物になる）。
途中で失敗したら、こちらの登録を元へ戻し、相手にはやめると伝える。伝わらなくても、相手の仮の許可と鍵は 2 分で消える。

番号と鍵が見える道（家の LAN の平文）へは送らない。相手も断るが、送ってからでは遅い。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import socket
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.addons import remote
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


async def _root(text: str) -> tuple[str, bool]:
    """宛先の書き方（住所・名前・https の URL）から、(相手の AONEXIS の根の URL, 番号を送ってよい道か)。"""
    text = str(text or "").strip()
    if text.lower().startswith("https://"):
        return node_pair.check_url(text.rstrip("/")), True
    host, port = node_pair.parse_host(text, PORT)
    try:
        ipaddress.ip_address(host)
    except ValueError:                       # Tailscale の相手の名前なら、住所にして登録する（名前の向き先は、あとで変えられる）
        if host != "localhost":
            host = next((ip for ip in await asyncio.to_thread(_lookup, host) if nodes.in_tailnet(ip)), host)
    root = node_pair.check_url(f"http://{f'[{host}]' if ':' in host else host}:{port}")
    return root, nodes.secure_transport({"base_url": root})


def _base(root: str) -> str:
    return nodes.normalize_url(root + nodes.AONEXIS_LLM)


def _through_agent(root: str) -> dict | None:
    """同じ機械を、もう代理でつないであるか。"""
    host = urlsplit(root).hostname or ""
    return None if nodes._is_loopback(host) else next(  # noqa: SLF001
        (n for n in nodes.list_nodes() if urlsplit(n["base_url"]).hostname == host and (n.get("pair_client_id") or urlsplit(n["base_url"]).port == node_pair.PAIR_PORT)), None)


async def look(text: str, label: str = "") -> tuple[dict | None, str]:
    """1 台に、名前と窓の様子を聞く。(見つかった機械, 使えない理由)。AONEXIS が答えなければ、どちらも空。"""
    try:
        root, private = await _root(text)
        async with nodes.http_client({}, root, timeout=node_pair.INFO_TIMEOUT) as client:
            response = await client.get(f"{root}/api/v1/link/info", headers=HEADERS)
        body = response.json()
    except PairError as exc:
        return None, exc.message
    except (httpx.HTTPError, egress.EgressRejected, ValueError, OSError):
        return None, ""
    if isinstance(body, dict) and _refusal(body)[0] == "link_insecure":
        return None, f"AONEXIS は見つかりましたが、つなげません。{INSECURE}"
    if not private or response.status_code != 200 or not isinstance(body, dict) or body.get("schema") != SCHEMA:
        return None, ""
    agent = _through_agent(root)
    return {"via": "aonexis", "host": text, "label": label, "name": str(body.get("name") or label or text)[:60],
            "kind": str(body.get("os") or "linux")[:20], "profile": "", "version": str(body.get("version") or "")[:30],
            "pairing_open": body.get("open") is True, "registered": agent is not None,
            "registered_as": agent["name"] if agent else "", "relink": nodes.node_for_url(_base(root)) is not None}, ""


def _refusal(body: Any) -> tuple[str, str]:
    detail = body.get("detail") if isinstance(body, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    return str(detail.get("code") or "")[:64], str(detail.get("message") or "")[:300]


async def _pair(root: str, code: str) -> dict[str, Any]:
    """番号を送り、この機械だけの鍵と許可をもらう。"""
    body = {"code": code, "name": remote.own_name()[:60], "instance_id": await asyncio.to_thread(remote._instance_id)}  # noqa: SLF001
    try:
        async with nodes.http_client({}, root, timeout=TIMEOUT) as client:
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
            and all(isinstance(given.get(key), str) and 16 <= len(given[key]) <= 512 for key in ("api_key", "secret", "borrower_id"))):
        raise PairError(502, "bad_answer", "相手の機械の答えの形が正しくありません")
    return given


def _register(base: str, given: dict[str, Any], before: dict | None, username: str) -> dict:
    """自分の機械として登録する。同じ宛先を手で登録してあれば、名前や使い方を残して入れ直す。"""
    network = node_pair.sanitize_network(given.get("network"))
    power, summary, filled = node_pair.plan_power(network)
    kind = given.get("os") if given.get("os") in nodes.KINDS else "linux"
    agent_power, pair_auto = network and network["power"], {**summary, "fields": ["name", "base_url", "kind", "trust", "lend", *filled]}
    if before is None:
        name = node_pair._unique_name(str(given.get("name") or urlsplit(base).hostname)[:60])  # noqa: SLF001
        taken = {n["id"] for n in nodes.list_nodes()}
        slug = node_pair._slug(name)  # noqa: SLF001
        return nodes.create(name=name, base_url=base, api_key=given["api_key"], kind=kind, trust="home_lan", trust_ack=True, username=username,
                            power=power, agent_power=agent_power, pair_auto=pair_auto,
                            node_id=f"{slug}-{secrets.token_hex(2)}" if slug in {*taken, nodes.LOCAL_ID} else slug)
    patch: dict[str, Any] = {"api_key": given["api_key"], "kind": kind, "trust": "home_lan", "trust_ack": True, "enabled": True}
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


async def link(text: str, code: str, *, username: str = "") -> dict:
    """番号でつなぎ、登録した機械を返す。失敗したら、どちらの機械にも残さない。"""
    root, private = await _root(text)
    if not private:
        raise PairError(422, "link_insecure", INSECURE)
    if agent := await asyncio.to_thread(_through_agent, root):
        raise PairError(409, "already_registered", f"この機械は、もう代理でつながっています（{agent['name']}）")
    base = _base(root)
    before = await asyncio.to_thread(nodes.node_for_url, base)
    lent = await asyncio.to_thread(remote.permission, before) if before else {}
    given = await _pair(root, code)
    node: dict | None = None
    try:
        node = await asyncio.to_thread(_register, base, given, before, username)
        await asyncio.to_thread(remote.adopt, node, given["borrower_id"], given["secret"])
        await asyncio.to_thread(remote.note, node, await _settle(node, given))
    except BaseException as exc:
        await asyncio.shield(_undo(base, given, node, before, lent))
        if isinstance(exc, (nodes.NodeError, remote.RemoteError)):
            raise PairError(422, "register_failed", str(exc)) from exc
        raise
    return node


async def _undo(base: str, given: dict[str, Any], node: dict | None, before: dict | None, lent: dict[str, Any]) -> None:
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
            await _tell({"base_url": base}, given, "DELETE")
        except (httpx.HTTPError, egress.EgressRejected, OSError) as exc:
            logger.warning("つなぐのをやめたことを、相手に伝えられません（相手の仮の許可は 2 分で消えます）: %s", exc.__class__.__name__)
