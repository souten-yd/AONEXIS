"""推論の機械の Wake-on-LAN（2026-12-04 利用者「寝ている場合も想定して WoL などの機能を」）。

- マジックパケット（FF×6 ＋ MAC×16 = 102 バイト）を UDP のブロードキャストで 1 本送る。標準ライブラリだけ（外部の道具は使わない）。
- 宛先（broadcast）は **家の LAN（プライベートの範囲）だけ**。公開 IP・loopback・multicast・未指定は断る（外のネットワークへは送らない）。
  既定は、ノードの宛先（IP）と同じ LAN につながる自分の口の broadcast。宛先が Tailscale の住所なら 255.255.255.255（LAN の中だけ）。
  宛先が名前（IP でない）のときは broadcast を明示してもらう。
- 送った後は、ノードの健康確認（nodes.probe = /v1/models と /health）が通るまで待つ。上限（power.wake_timeout_s）を過ぎたら理由つきで失敗。
  待つ間にパケットを一定間隔で送り直す（取りこぼし対策）。
- 同じノードを同時に何度も起こさない（実行中の 1 本へ合流）。失敗した直後は自動の起こしを一定時間やめる（要求のたびに待たせない）。手動は常に可。
- ここは起こすだけ。起こしてよいか（だれの頼みか・設定・1 日の回数・直前の失敗）は、placement/wake.py の表 1 つが決める。

## 家のハブ（wake=homehub。2026-12-19）
- QnapHomeHub の SwitchBot が電源ボタンを押して起こす（切った状態・眠った状態から。Wi-Fi だけの機械向け）。通信は homehub.py。
- **押す前に、機械が応答しないことを確かめる**（応答したら押さない。動いている機械の電源ボタンを押すと、眠ったり切れたりする）。
- **押すのは 1 回だけ**。起きなくても押し直さない（2 回押すと、起きかけた機械を切るおそれ）。失敗として出来事と通知に出す。
- 長押し・forceOff はどこからも使わない。眠らせる・切るは代理の機能（ハブは起こすときだけ）。
- mac_address もあるときは両方を試す。順は power.wake_order（既定 wol_first）。ハブが先なら、待ち時間の半分で見切って WoL へ進む。
  WoL が先なら、前に起きた秒数の 2 倍（下限 WOL_FIRST_MIN_S。初めては上限いっぱい）待ってからハブへ進む。起きかけの機械の電源ボタンを押さないため。

## 再起動をまたぐ印・回数（2026-12-28。docs/design-power-and-handover.md 3 節）
- **押した時刻を機械の覚え（nodes.remember）に残し、PRESS_LOCK_S の間は押さない**。この AONEXIS が再起動しても、起きかけの機械（BIOS の間は
  どの問いにも応答しない）の電源ボタンを、もう一度押さないため。
- 失敗が続くほど、自動の起こしを長く控える（FAIL_BACKOFF_S の段。1 回起きれば戻る）。回数と時刻も覚えに残す。
- 人への知らせ（通知・掲示板）は、続けて失敗している間は最初の 1 回だけ。頼んだ仕事には、毎回理由を返す。
- 眠るよう頼んだ直後（SLEEPING_S のうち）に頼まれたら、機械が応答しなくなってから SETTLE_S 待って起こす（眠る途中の合図は取りこぼす）。
  起こす締め切りは、その後から数える。
- この AONEXIS を止めたための中断は、起こせなかった回に数えない（控えも知らせもしない）。
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import psutil

from app.elapsed import since
from app.models_mgmt import node_ops, nodes
from app.power import policy

_audit_log = logging.getLogger("control_deck.audit")
logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 3.0          # 起きたかの確認の間隔
RESEND_INTERVAL_S = 20.0       # パケットを送り直す間隔
FAIL_BACKOFF_S = (300.0, 900.0, 3600.0)      # 失敗の後、自動の起こしを控える時間（続けて失敗した回数ごと。3 回目からは最後の値）
PRESS_LOCK_S = 180.0           # 電源ボタンを押した後、押し直さない時間（再起動をまたぐ）
WOL_FIRST_MIN_S = 45.0         # WoL の後、ハブへ進むまで待つ下限
SLEEPING_S = 90.0              # 眠らせた直後とみなす長さ
SLEEP_WAIT_S = 60.0            # 眠りきるのを待つ上限
SETTLE_S = 15.0                # 応答しなくなってから、起こすまでの間
LIMITED_BROADCAST = ipaddress.IPv4Address("255.255.255.255")
TAILNET = ipaddress.ip_network("100.64.0.0/10")      # Tailscale の住所。broadcast が無い
ALIVE_TIMEOUT_S = 2.0


class WakeError(ValueError):
    pass


def magic_packet(mac: str) -> bytes:
    """FF×6 ＋ MAC×16（102 バイト）。"""
    text = str(mac or "").strip().lower().replace("-", ":")
    parts = text.split(":")
    if len(parts) != 6 or not all(len(p) == 2 for p in parts):
        raise WakeError("MAC アドレスは aa:bb:cc:dd:ee:ff の形です")
    try:
        raw = bytes(int(p, 16) for p in parts)
    except ValueError as exc:
        raise WakeError("MAC アドレスは aa:bb:cc:dd:ee:ff の形です") from exc
    return b"\xff" * 6 + raw * 16


def allowed_endpoint(address: str) -> ipaddress.IPv4Address:
    """送り先として許す宛先か検査する。許すのは家の LAN（プライベート・リンクローカル）の IPv4 と、LAN 内限定の 255.255.255.255 だけ。"""
    try:
        ip = ipaddress.ip_address(str(address or "").strip())
    except ValueError as exc:
        raise WakeError("送り先は IP アドレスです") from exc
    if ip.version != 4:
        raise WakeError("送り先は IPv4 の broadcast です")
    if ip == LIMITED_BROADCAST:
        return ip                                   # ルーターを越えない（LAN の中だけ）
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_reserved or not ip.is_private:
        raise WakeError("送り先は家の LAN（プライベートの範囲）だけです。外のネットワークへは送りません")
    return ip


def _own_networks() -> list[ipaddress.IPv4Network]:
    """この機械の口がつながっている IPv4 のネットワーク（1 台だけの /31・/32 は除く）。"""
    out = []
    for rows in psutil.net_if_addrs().values():
        for row in rows:
            if row.family == socket.AF_INET and row.netmask:
                try:
                    net = ipaddress.ip_network(f"{row.address}/{row.netmask}", strict=False)
                except ValueError:
                    continue
                if net.prefixlen < 31:
                    out.append(net)
    return out


def default_broadcast(base_url: str) -> str:
    """ノードの宛先（IP）へ届く broadcast。同じ LAN につながる自分の口の値を使う（家の LAN が /24 とは限らない。/22 で /24 の値へ送ると 1 本も届かない）。
    Tailscale の住所なら 255.255.255.255。自分がつながっていない LAN は /24 とみなす。名前の宛先・loopback は決められない（空を返す）。"""
    host = urlsplit(str(base_url or "")).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return ""
    if ip.version != 4 or ip.is_loopback:
        return ""
    if ip in TAILNET:
        return str(LIMITED_BROADCAST)
    own = [net for net in _own_networks() if ip in net]
    if own:                                          # いくつも合うときは一番狭い網（VPN の広い範囲より、家の LAN を選ぶ）
        return str(max(own, key=lambda net: net.prefixlen).broadcast_address)
    return str(ipaddress.ip_network(f"{ip}/24", strict=False).broadcast_address)


def target_of(node: dict) -> tuple[str, bytes, str, int]:
    """(mac, パケット, 送り先, ポート)。検査に通らなければ WakeError。"""
    try:
        power = nodes.normalize_power(None, node.get("power"))
    except nodes.NodeError as exc:         # 保存された値が検査に通らない（改ざん・古い値）
        raise WakeError(str(exc)) from exc
    if power["wake"] not in ("wol", "homehub") or not power["mac_address"]:
        raise WakeError("このノードは Wake-on-LAN が有効ではありません")
    dest = power["broadcast"] or default_broadcast(str(node.get("base_url") or ""))
    if not dest:
        raise WakeError("送り先（broadcast）を決められません。エキスパートで指定してください")
    allowed_endpoint(dest)
    return power["mac_address"], magic_packet(power["mac_address"]), dest, int(power["wake_port"])


def methods_of(node: dict) -> list[str]:
    """このノードを起こす方法を、試す順に返す（"homehub"・"wol"）。起こせる設定が無ければ WakeError。"""
    try:
        power = nodes.normalize_power(None, node.get("power"))
    except nodes.NodeError as exc:
        raise WakeError(str(exc)) from exc
    if power["wake"] == "wol":
        target_of(node)                      # MAC・送り先の検査
        return ["wol"]
    if power["wake"] == "homehub":
        from app.models_mgmt import homehub

        if not homehub.configured():
            raise WakeError("家のハブ（QnapHomeHub）がつながっていません。設定の「別の機械」でハブをつないでください")
        order = ["homehub"]
        if power["mac_address"]:
            try:
                target_of(node)
                order = ["homehub", "wol"] if power["wake_order"] == "homehub_first" else ["wol", "homehub"]
            except WakeError:
                pass                         # 送り先を決められない WoL は付けない（ハブだけで起こす）
        return order
    raise WakeError("このノードは起こす設定（Wake-on-LAN・家のハブ）が有効ではありません")


def validate(node: dict) -> list[str]:
    """起こせるか事前に検査する（API・CLI 用）。通らなければ WakeError。試す順の方法を返す。"""
    return methods_of(node)


def _send_udp(packet: bytes, dest: str, port: int) -> None:
    """UDP のブロードキャストを 1 本送る（試験はここを差し替える。本物のパケットは試験から出さない）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(3.0)
        sock.sendto(packet, (dest, port))


async def send(node: dict) -> dict:
    mac, packet, dest, port = target_of(node)
    await asyncio.to_thread(_send_udp, packet, dest, port)
    return {"dest": dest, "port": port, "mac": mac}


# ---- 実行中の起こし（ノードごとに 1 本） ----

_tasks: dict[str, asyncio.Task] = {}
_started: dict[str, float] = {}
_failed_until: dict[str, float] = {}
_last: dict[str, dict] = {}


def is_waking(node_id: str) -> bool:
    task = _tasks.get(node_id)
    return bool(task and not task.done())


def waking_since(node_id: str) -> float | None:
    """起こし始めた時刻（起こしている間だけ）。"""
    began = _started.get(node_id)
    return time.time() - (time.monotonic() - began) if began is not None and is_waking(node_id) else None


def last_result(node_id: str) -> dict:
    return dict(_last.get(node_id) or {})


def backing_off(node_id: str) -> bool:
    if node_id not in _failed_until:             # 再起動の後の 1 回目: 覚えから読む
        node = nodes.get(node_id) or {}
        left = _backoff(int(node.get("wake_fails") or 0)) - since(node.get("wake_failed_at"), time.time())
        _failed_until[node_id] = time.monotonic() + left if node.get("wake_fails") else 0.0
    return time.monotonic() < _failed_until[node_id]


def forget_failures(node_id: str) -> None:
    """起こせなかった覚え（続いた回数・次に試すまでの間・1 日の起きなかった回）を消す。"""
    _failed_until[node_id] = 0.0
    nodes.remember(node_id, "wake_fails", 0)
    rows = (nodes.get(node_id) or {}).get("wake_tries") or []
    if any(row.get("missed") for row in rows):              # 行は残す（Add-on ごとの回数は、起きなかった回も数える）
        nodes.remember(node_id, "wake_tries", [{**row, "missed": False} if row.get("missed") else row for row in rows])


def _backoff(fails: int) -> float:
    return FAIL_BACKOFF_S[min(max(fails, 1), len(FAIL_BACKOFF_S)) - 1]


def _pressed_ago(node_id: str) -> float:
    """最後に電源ボタンを押してからの秒（押していなければ inf）。"""
    return since((nodes.get(node_id) or {}).get("hub_pressed_at"), time.time())


async def _settle(node_id: str, node: dict) -> None:
    """眠るよう頼んだ直後なら、眠りきるのを待つ（応答しなくなってから SETTLE_S）。眠らなかった機械は、待たずに進む。"""
    if not await asyncio.to_thread(node_ops.going_down, node_id, SLEEPING_S):
        return
    deadline = time.monotonic() + SLEEP_WAIT_S
    while await _alive(node):
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(POLL_INTERVAL_S)
    await asyncio.to_thread(node_ops.went_down, node_id)
    await asyncio.sleep(SETTLE_S)


def seconds_text(node: dict) -> str:
    """起きるまでの目安。前に起こした時の秒数があればそれ、無ければ待つ上限。"""
    seen = int(node.get("wake_seconds") or 0)
    if seen and is_waking(node["id"]):               # 起こしている最中は残り（10 秒きざみ。細かく変えると、画面の行が毎秒変わる）
        left = seen - (time.monotonic() - _started.get(node["id"], time.monotonic()))
        return f"あと約 {max(10, -(-int(left) // 10) * 10)} 秒"
    return f"約 {seen} 秒" if seen else f"最大 {nodes.normalize_power(None, node.get('power'))['wake_timeout_s']} 秒"


async def _alive(node: dict) -> bool:
    """機械そのものが動いているか（代理より先に OS のネットワークが上がる）。"""
    return await nodes.machine_alive(node, ALIVE_TIMEOUT_S)


async def _wait_up(result: dict[str, Any], node: dict, deadline: float, started: float, *, resend: bool = False) -> bool:
    """起きる（健康確認が通る）まで deadline まで待つ。起きたら result に待った秒を書いて True。resend が真なら WoL のパケットを送り直す。"""
    node_id, last_send, first = node["id"], time.monotonic(), True
    while True:
        await asyncio.sleep(POLL_INTERVAL_S)
        probed = await nodes.probe(nodes.get(node_id) or node)
        now = time.monotonic()
        if probed.get("ok"):
            result.update(ok=True, waited_s=round(now - started, 1), at_once=first)
            return True
        if now >= deadline:
            return False
        first = False
        if resend and now - last_send >= RESEND_INTERVAL_S:
            last_send = now
            try:
                await send(node)
            except OSError as exc:                   # 送り直しの失敗。前の合図で起きてくるかもしれないので待ち続ける
                logger.info("Wake-on-LAN を送り直せませんでした（%s）: %s", node_id, exc)


def _tried(node_id: str, by: str = "", why: str = "") -> None:
    """起こす回を 1 回数える。どの道で頼まれた回も、合図を送る・ボタンを押す直前に、ここで 1 回だけ（途中で AONEXIS が止まっても残る）。by は頼んだ Add-on、why はゲームをする機械が要った訳。"""
    nodes.remember(node_id, "wake_tries", [*policy.today((nodes.get(node_id) or {}).get("wake_tries"), time.time()), {"at": round(time.time(), 1), "by": by, **({"why": why} if why else {})}])
    if why:
        _audit_log.warning("audit action=inference_node.wake node=%s result=needed why=%s", node_id, why)


def _finish(node: dict, result: dict[str, Any]) -> None:
    """起こした結果を機械の覚えに残し、人に知らせる。"""
    node_id, at_once = node["id"], result.pop("at_once", False)
    held = nodes.get(node_id) or {}
    fails = 0 if result["ok"] else int(held.get("wake_fails") or 0) + 1
    if fails:
        _failed_until[node_id] = time.monotonic() + _backoff(fails)
        nodes.remember(node_id, "wake_failed_at", round(time.time(), 1))
        nodes.remember(node_id, "wake_fails", fails)
        if result["method"] not in ("", "none") and (rows := held.get("wake_tries")):          # この回に _tried が足した行
            nodes.remember(node_id, "wake_tries", [*rows[:-1], {**rows[-1], "missed": True}])
    else:
        forget_failures(node_id)
        if result["method"] not in ("", "none"):
            if not at_once:                          # 最初の確認で起きていたなら、起きるのにかかった秒ではない（短い秒を覚えると、WoL を早く見切って起きかけの機械を押す）
                nodes.remember(node_id, "wake_seconds", round(result["waited_s"]))     # 画面の「約 N 秒」と、WoL の見切りに使う
            node_ops.log_power(node_id, "wake", "here")                            # この機械が起こした回（使い終わったら、この機械が眠らせる）
    _audit_log.warning("audit action=inference_node.wake node=%s method=%s result=%s", node_id, result.get("method") or "-", "ok" if result["ok"] else "failed")
    if fails <= 1:                                   # 続けて失敗している間、人への知らせは最初の 1 回だけ
        from app.models_mgmt import node_board

        node_board.emit(node, "woke" if result["ok"] else "wake_failed", {"waited_s": result.get("waited_s", 0), "method": result.get("method") or ""})
        if fails:
            node_ops._alert(node, "wake_failed", {"reason": str(result.get("error") or "")[:160]})  # noqa: SLF001 - 機械の異常の知らせは 1 か所


async def _run(node: dict, by: str = "", why: str = "") -> dict:
    node_id = node["id"]
    power = nodes.normalize_power(None, node.get("power"))
    timeout = float(power["wake_timeout_s"])
    started = time.monotonic()
    result: dict[str, Any] = {"ok": False, "error": "", "waited_s": 0.0, "method": ""}
    canceled = False
    try:
        order = methods_of(node)
        await _settle(node_id, node)
        started = time.monotonic()           # 起こす時間は、眠りきるのを待った後から数える（待ちが締め切りを食うと、押した直後に失敗になる）
        seen = float(node.get("wake_seconds") or 0)
        for index, method in enumerate(order):
            last = index == len(order) - 1
            share = timeout if len(order) == 1 or order[0] == "wol" else timeout / 2      # この方法だけで待つ長さ（ハブが先なら半分ずつ）
            deadline = time.monotonic() + share
            if last:
                deadline = max(deadline, started + timeout)
            if method == "wol" and not last and seen:        # 前に起きた秒数の 2 倍で見切って、ハブへ進む
                deadline = time.monotonic() + min(timeout, max(WOL_FIRST_MIN_S, 2 * seen))
            if method == "homehub":
                probed = await nodes.probe(nodes.get(node_id) or node)
                if probed.get("ok"):         # すでに応答している機械の電源ボタンは押さない（眠る・切れるため）
                    result.update(ok=True, waited_s=round(time.monotonic() - started, 1), method="none")
                    break
                if probed.get("busy"):
                    result.update(error=f"機械は動いていて、いまは使えません（{probed.get('reason') or '使用中'}）。電源ボタンは押していません")
                    break
                if await _alive(node):       # 起きかけている・代理だけが止まっている。押すと切れるので待つだけにする
                    if not await _wait_up(result, node, max(deadline, started + timeout), started):
                        result.update(error="機械は動いていますが、代理が応答しません。電源ボタンは押していません", waited_s=round(time.monotonic() - started, 1))
                    break
                from app.models_mgmt import homehub

                if _pressed_ago(node_id) < PRESS_LOCK_S:     # さっき押した（再起動の前でも）。起きかけの機械をもう一度押さない
                    if not await _wait_up(result, node, deadline, started):
                        result.update(error="さっき電源ボタンを押しましたが、まだ応答しません。押し直しません（起きかけた機械を切るおそれがあるため）",
                                      waited_s=round(time.monotonic() - started, 1))
                    break
                if not result["method"]:
                    await asyncio.to_thread(_tried, node_id, by, why)
                result["method"] = "homehub"
                await asyncio.to_thread(nodes.remember, node_id, "hub_pressed_at", round(time.time(), 1))      # 押す前に残す（押した直後に落ちても、押し直さない）
                try:
                    answered = await homehub.press_power(power["homehub_device"])        # 1 回だけ。押し直さない
                except homehub.HubError as exc:
                    if last:
                        raise
                    logger.warning("家のハブで起こせないので、次の方法を試します（%s）: %s", node_id, exc.message)
                    continue
                _audit_log.warning("audit action=inference_node.wake node=%s method=homehub device=%s result=%s", node_id, power["homehub_device"],
                                   "sent" if answered else "sent_no_reply")
                up = await _wait_up(result, node, max(deadline, time.monotonic() + share), started)      # 起きるまでの時間は、ハブの返事を待ち終えてから数える
            else:
                if not result["method"]:
                    await asyncio.to_thread(_tried, node_id, by, why)
                result["method"] = "wol"
                try:
                    info = await send(node)
                except OSError as exc:
                    if last:
                        raise
                    logger.warning("Wake-on-LAN を送れないので、次の方法を試します（%s）: %s", node_id, exc)
                    continue
                _audit_log.warning("audit action=inference_node.wake node=%s method=wol dest=%s port=%s result=sent", node_id, info["dest"], info["port"])
                up = await _wait_up(result, node, deadline, started, resend=True)
            if up:
                break
            if last:
                elapsed = round(time.monotonic() - started, 1)
                if method == "homehub":
                    hint = "SwitchBot が押せたか・機械の電源が入ったかを確かめてください。電源ボタンは押し直しません（2 回押すと起きかけた機械を切るおそれがあるため）"
                else:
                    hint = "BIOS・OS の Wake-on-LAN の設定と MAC・送り先を確かめてください"
                result.update(error=f"{int(elapsed)} 秒待ちましたが、応答しませんでした（{hint}）", waited_s=elapsed)
    except WakeError as exc:
        result["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001 - ハブの失敗（HubError）・パケットの失敗。鍵の値は含まれない
        from app.models_mgmt import homehub

        if isinstance(exc, homehub.HubError):
            result["error"] = exc.message
        elif isinstance(exc, OSError):
            result["error"] = f"パケットを送れませんでした: {exc}"
        else:
            raise
    except asyncio.CancelledError:           # AONEXIS を止めた。機械の失敗ではないので、回数にも知らせにも入れない（押した印は残っている）
        canceled, result["error"] = True, "中断されました"
        _audit_log.warning("audit action=inference_node.wake node=%s method=%s result=canceled", node_id, result.get("method") or "-")
        raise
    finally:
        _last[node_id] = {**result, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if not canceled:
            _finish(node, result)
    return result


def start(node: dict, *, by: str = "", why: str = "") -> asyncio.Task:
    """起こしを始める（実行中なら同じ 1 本を返す）。by は頼んだ Add-on（Add-on ごとの回数に数える）、why はゲームをする機械が要った訳。呼び出しは実行中のイベントループの中から。"""
    node_id = node["id"]
    task = _tasks.get(node_id)
    if task is not None and not task.done():
        return task
    task = asyncio.get_running_loop().create_task(_run(node, by, " ".join(why.split())[:200]))
    _tasks[node_id] = task
    _started[node_id] = time.monotonic()
    return task


async def wake(node: dict, *, by: str = "", why: str = "") -> dict:
    """起こして、起きるまで（または上限まで）待つ。同時に呼ばれても実行は 1 本。結果 {ok, error, waited_s}。"""
    return dict(await asyncio.shield(start(node, by=by, why=why)))


def reset() -> None:
    for task in _tasks.values():
        try:
            task.cancel()
        except RuntimeError:       # 持ち主のイベントループが閉じている（試験）
            pass
    _tasks.clear()
    _started.clear()
    _failed_until.clear()
    _last.clear()
