"""つないだ司令塔に、この機械の電源を任せる（許可は貸し借りの `power`。docs/connect-machines.md）。

できるのは、眠らせる・電源を切るだけ。この AONEXIS の権限のまま OS に頼み、OS が許していなければ理由を返す（権限は広げない）。
だれかが使っている間（node_status.in_use）は止めない。
"""
from __future__ import annotations

import logging
import socket
import time
from typing import Any

import psutil

from app.addons.lending import LendError, Session, _audit
from app.config import isolated
from app.platforms import host

logger = logging.getLogger("control_deck.power")
HIDDEN_MAC = "02:00:00:00:00:00"          # macOS が、本物の代わりに返す値
ACTIONS = {"suspend": ("can_suspend", "眠らせる"), "poweroff": ("can_poweroff", "電源を切る")}


def abilities() -> dict[str, str]:
    """この機械の電源の操作ができるか（yes・no・challenge・unknown）。検証用のインスタンスは、機械全体に効くことをしない。"""
    return dict.fromkeys(("can_suspend", "can_poweroff"), "no") if isolated() else host.power_abilities()


def network() -> dict[str, Any]:
    """起こすのに要る値と、電源の能力。形は代理の network（models_mgmt/node_pair.sanitize_network が読む形）。Wi-Fi の口も、起こせない理由と一緒に知らせる。"""
    ports, rows = host.lan_ports(), []
    for name, addresses in psutil.net_if_addrs().items():
        if name not in ports:
            continue
        mac = (ports[name].mac or next((a.address for a in addresses if a.family == psutil.AF_LINK), "")).lower()
        lan = next((a for a in addresses if a.family == socket.AF_INET), None)
        rows.append({"name": name, "mac": "" if mac == HIDDEN_MAC else mac, "ipv4": lan.address if lan else "", "broadcast": (lan.broadcast or "") if lan else "",
                     "wired": ports[name].issue != "wifi_only", "carrier": ports[name].linked})
    rows.sort(key=lambda row: (not (row["wired"] and row["carrier"]), row["name"]))      # つながっている有線が先。同じなら名前順（psutil の順は、住所の有無で変わる）
    connected = [row for row in rows if row["carrier"]]
    best = next((row for row in connected if row["mac"] and not ports[row["name"]].issue), None)
    issue = ("" if best else (ports[connected[0]["name"]].issue or "unknown") if connected else
             "no_carrier" if any(row["wired"] for row in rows) else "wifi_only" if rows else "no_interface")
    return {"interfaces": rows, "preferred_wake": best and {"interface": best["name"], "mac": best["mac"], "broadcast": best["broadcast"]},
            "wake_issue": issue, "power": abilities()}


def accept(session: Session, action: str) -> None:
    """頼みを受けてよいか。だめなら理由を上げる。"""
    from app.models_mgmt import node_status

    if not session.power:
        raise LendError(403, "power_not_lent", "この機械の電源は任されていません（この機械の設定の「貸す物を変える」で選べます）")
    ability, label = ACTIONS[action]
    if (answer := abilities()[ability]) != "yes":
        raise LendError(409, "power_not_allowed", f"この機械の OS が、AONEXIS に「{label}」を許していません（OS の答え: {answer}）。"
                                                  "許し方は docs/connect-machines.md にあります")
    if reasons := node_status.in_use() + _lost(action):
        raise LendError(409, "in_use", f"使用中なので止めません（{'・'.join(reasons)[:200]}）", reasons=reasons[:8])


def _lost(action: str) -> list[str]:
    """電源を切るときだけの、止めると困る理由（眠りでは残る）。"""
    from app.models_mgmt import node_status

    return node_status.left_open() if action == "poweroff" else []


_stayed = ""                              # 受けた後で、使い始めたのでやめた頼みの番号（いちばん新しい物）


def stayed() -> str:
    return _stayed


def run(session: Session, action: str, ask: str = "") -> None:
    """答えを返し終えてから止める。その間に使い始めていたら、やめる（番号 ask を状態の stayed で知らせる。node_status.build）。
    全部の理由を見るには時間がかかるので、止める直前に、よく来る物だけをもう一度見る。その後に届いた仕事は受けたまま眠る（司令塔が起こす。addons/remote.Link）。"""
    global _stayed
    from app.models_mgmt import node_status
    from app.terminals import activity

    time.sleep(1)
    try:
        activity.look(again=True)        # 受けた時の答えを使い回さない
    except Exception:  # noqa: BLE001 - 読めない事は、下の in_use が理由にする
        logger.warning("端末の様子を確かめ直せません", exc_info=True)
    if reasons := node_status.in_use() or node_status.taken() or _lost(action):
        _stayed = ask
        _audit("power.lend", borrower=session.id, result="canceled", name=session.name, power=action)
        logger.info("使い始めたので、頼まれた電源の操作をやめました action=%s: %s", action, "・".join(reasons)[:200])
        return
    ok, error = host.power("shutdown" if action == "poweroff" else action)
    _audit("power.lend", borrower=session.id, result="success" if ok else "failure", name=session.name, power=action)
    if not ok:
        logger.error("頼まれた電源の操作に失敗しました action=%s: %s", action, error)
