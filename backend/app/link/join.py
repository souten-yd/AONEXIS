"""ほかの AONEXIS へ、相手の画面に出た 6 桁でつなぐ側（docs/connect-machines.md）。

1 回の操作で、機械の登録（自分の機械＝home_lan）・貸し借りの許可・起こし方までを入れる。順は、
番号を送って鍵と許可をもらう → 相手に確定してもらう（仮の許可が本物になる）→ こちらに登録する → 新しい許可を使い始める。
こちらに書くのは確定の後だけなので、途中で失敗しても、この機械が落ちても、こちらは前のまま。相手にはやめると伝える。

番号と鍵が見える道（家の LAN の平文）へは送らない。相手も断るが、送ってからでは遅い。
設定（egress.lan_allowed_hosts）は要らない。管理者が選んだ 1 つの住所だけを、登録が持つ。
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import socket
from collections.abc import Collection, Iterable
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx

from app.addons import lending, remote
from app.link import offer
from app.link.offer import SCHEMA
from app.models_mgmt import node_pair, nodes
from app.models_mgmt.node_pair import PairError
from app.security.permits import digest
from app.web_collector import egress

logger = logging.getLogger("control_deck.link")
PORT = 8765
TIMEOUT = 30.0                 # 相手は、起こし方を調べてから答える
LEAVE_TIMEOUT = 10.0           # やめる知らせ（逆向きの頼みを、相手が待つ 60 秒の中で終える。back.py）
SETTLE_TRIES = 3
HEADERS = {"X-Requested-With": "ControlDeck"}
UNCHANGED = "この機械の登録は、前のままです。もう一度、新しい番号でつないでください"
_turns: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()          # 相手（instance）ごとの、登録の順番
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


def _known(base: str, addresses: list[str], instance: str, proven: Collection[str] = ()) -> dict | None:
    """もう登録してある、同じ AONEXIS。instance は名乗りなので、それだけでは同じ機械にしない（別の機械が、前の登録の名前のまま入れ替われる）。
    住所が前と重なるか、前の許可を知っていると確かめた機械（proven。住所を変えてつなぎ直したとき）だけ。"""
    here = {urlsplit(base).hostname, *addresses}

    def same(node: dict) -> bool:
        return node["id"] in proven and bool(remote.permission(node)) or bool(instance) and node.get("instance") == instance and not here.isdisjoint(
            {urlsplit(node["base_url"]).hostname, *(node.get("linked") or ())})

    return nodes.node_for_url(base) or next((node for node in nodes.list_nodes() if same(node)), None)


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
    known = _known(_base(root, addresses), addresses, instance)
    lent = next(iter(lending.lent_to(lambda one: offer.instance_of(one) == instance)), None)
    return {"via": "aonexis", "host": text, "label": label, "name": str(body.get("name") or label or text)[:60],
            "kind": str(body.get("os") or "linux")[:20], "profile": "", "version": str(body.get("version") or "")[:30],
            "pairing_open": body.get("open") is True, "registered": agent is not None, "registered_as": agent["name"] if agent else "",
            "relink": known is not None, "off": known is not None and not known.get("enabled", True), "instance": instance,
            "lent": lent and {key: lent[key] for key in ("addons", *lending.PERMITS)}}, ""          # いま、この機械を相手に使わせている物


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
    """自分の機械として登録する。同じ機械が登録してあれば、名前や使い方を残して入れ直す（「無効」にしてあっても、つなぎ直したので有効に戻す）。"""
    network = node_pair.sanitize_network(given.get("network"))
    power, summary, filled = node_pair.plan_power(network)
    kind = given.get("os") if given.get("os") in nodes.KINDS else "linux"
    ours = {"linked": addresses, "instance": offer.instance_of(given["instance_id"])}
    agent_power, pair_auto = network and network["power"], {**summary, "fields": ["name", "base_url", "kind", "trust", "lend", *filled]}
    if before is None:
        name = node_pair._unique_name(str(given.get("name") or urlsplit(base).hostname)[:60])  # noqa: SLF001
        taken = {n["id"] for n in nodes.list_nodes()}
        slug = node_pair._slug(name)  # noqa: SLF001
        made = nodes.create(name=name, base_url=base, api_key=given["api_key"], kind=kind, trust="home_lan", trust_ack=True, username=username,
                            power=power, agent_power=agent_power, pair_auto=pair_auto, **ours,
                            node_id=f"{slug}-{secrets.token_hex(2)}" if slug in {*taken, nodes.LOCAL_ID} else slug)
        node_pair.learn(made["id"], network)
        return nodes.get(made["id"]) or made
    patch: dict[str, Any] = {"base_url": base, **ours, "api_key": given["api_key"], "kind": kind, "trust": "home_lan", "trust_ack": True, "enabled": True}
    if power["wake"] == "wol":               # 前から決めてある起こし方（家のハブ・手で決めたポートなど）は変えず、相手が知らせてきた宛先だけを新しくする
        chosen = nodes.can_wake(before.get("power") or {}) or (before.get("wake_auto") is not None and "wake" in nodes.by_hand(before))       # 「起こさない」と決めた機械も
        patch["power"] = {key: power[key] for key in ("mac_address", "broadcast", *(() if chosen else ("wake",)))}
    old = [name for name in (before.get("pair_auto") or {}).get("fields") or [] if name.startswith("power.")]
    pair_auto["fields"] = list(dict.fromkeys([*pair_auto["fields"], *old]))          # 前に自動で入れた欄の記録は残す
    nodes.update(before["id"], patch, username=username)
    nodes.remember(before["id"], "agent_power", agent_power)
    nodes.remember(before["id"], "pair_auto", pair_auto)
    if power["wake"] == "wol":               # つなぎ直して、いま入れた値。これからも相手の知らせで直す
        nodes.remember(before["id"], "wake_auto", {key: power[key] for key in patch["power"]})
    node_pair.learn(before["id"], network)
    return nodes.get(before["id"]) or before


async def _tell(place: dict, given: dict[str, Any], method: str, timeout: float = TIMEOUT, **more: Any) -> httpx.Response:
    """相手に、これから登録する（PUT）・使い始めた（GET）・やめる（DELETE）と伝える。"""
    base = place["base_url"]
    async with nodes.http_client(place, base, timeout=timeout) as client:
        return await client.request(method, f"{base}/lend/borrowers/me",
                                    headers={"Authorization": f"Bearer {given['api_key']}", remote.SECRET_HEADER: given["secret"]}, **more)


async def _settle(place: dict, given: dict[str, Any], known: list[str]) -> dict[str, Any]:
    """相手の仮の許可を、本物にしてもらう。known は、持っている前の許可の印（lending.proof）。"""
    for left in reversed(range(SETTLE_TRIES)):
        try:
            response = await _tell(place, given, "PUT", json={"known": known})
            break
        except httpx.HTTPError as exc:
            if not left:
                raise PairError(502, "confirm_failed", f"つなぐ途中で、相手の機械と切れました。{UNCHANGED}") from exc
            await asyncio.sleep(1)
    if response.status_code in (401, 403):
        raise PairError(409, "confirm_failed", f"相手の機械で、つなぐのをやめました。{UNCHANGED}")
    if response.status_code != 200:
        raise PairError(502, "confirm_failed", f"相手の機械が、つなぐのを終えられませんでした（{response.status_code}）。{UNCHANGED}")
    return response.json()


async def _leave(place: dict, given: dict[str, Any]) -> None:
    try:
        await _tell(place, given, "DELETE", LEAVE_TIMEOUT)
    except (httpx.HTTPError, egress.EgressRejected, OSError) as exc:
        logger.warning("つなぐのをやめたことを、相手に伝えられません: %s", exc.__class__.__name__)


async def link(text: str, code: str, *, username: str = "", back: bool = False) -> tuple[dict, str]:
    """番号でつなぎ、(登録した機械, 相手の見分け) を返す。失敗したら、この機械は前のまま。"""
    root, addresses = await _place(text)
    if agent := await asyncio.to_thread(_through_agent, root, addresses):
        raise PairError(409, "already_registered", f"この機械は、もう代理でつながっています（{agent['name']}）")
    given = await _pair(root, addresses, code, back)
    return await enter(root, addresses, given, username), given["instance_id"]


async def enter(root: str, addresses: list[str], given: dict[str, Any], username: str, *, wait: float | None = None) -> dict:
    """もらった鍵と許可で、相手を自分の機械として登録する。wait は、相手の確定を待つ長さ。
    順は、相手に確定してもらう → こちらに書く → 新しい許可を 1 度使う（相手は、ここで前の許可を消す。lending._moved_in）。
    だから、途中で切れても、この機械が落ちても、こちらは前のままで、前からのつながりも使える。
    同じ相手への登録は 1 つずつ（両方の機械から同時につなぐと、ここが重なる）。"""
    place = {"base_url": _base(root, addresses), "linked": addresses}
    instance = offer.instance_of(given["instance_id"])
    turn = _turns.get(instance) or _turns.setdefault(instance, asyncio.Lock())
    async with turn:
        try:
            async with asyncio.timeout(wait):
                held = {name: digest(old) for name, old in (await asyncio.to_thread(remote.held)).items()}
                me = await _settle(place, given, [lending.proof(old, given["secret"], "borrower") for old in held.values()][-64:])
                answered = me.get("known") if isinstance(me.get("known"), list) else []
                proven = {name for name, old in held.items() if lending.proof(old, given["secret"], "lender") in answered}
        except BaseException:
            await asyncio.shield(_leave(place, given))
            raise
        saving = asyncio.create_task(asyncio.to_thread(_save, place, given, me, username, proven))
        try:
            node = await asyncio.shield(saving)
        except Exception as exc:
            await _leave(place, given)
            if isinstance(exc, (nodes.NodeError, remote.RemoteError)):
                raise PairError(422, "register_failed", str(exc)) from exc
            raise
        finally:
            await asyncio.wait({saving})                      # 書き始めたら、頼みが取り消されても、書き終えるまで次へ譲らない
        try:
            await _tell(place, given, "GET", node_pair.INFO_TIMEOUT)
        except (httpx.HTTPError, egress.EgressRejected, OSError):
            pass                                              # 次に使った時に片づく
    return node


def _save(place: dict, given: dict[str, Any], me: dict[str, Any], username: str, proven: Collection[str]) -> dict:
    """登録と許可を書く。片方だけ書けたら、元へ戻す。"""
    before = _known(place["base_url"], place["linked"], offer.instance_of(given["instance_id"]), proven)
    lent, node = remote.permission(before) if before else {}, None
    try:
        node = _register(place["base_url"], place["linked"], given, before, username)
        remote.adopt(node, given["borrower_id"], given["secret"])
        remote.note(node, me)
        return node
    except Exception:
        if before is not None:
            nodes.put_back(before)
            remote.put_back(before, lent)
        elif node is not None:
            nodes.delete(node["id"])
        raise
