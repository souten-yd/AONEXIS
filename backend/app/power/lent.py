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
    ports, up, rows = host.lan_ports(), psutil.net_if_stats(), []
    for name, addresses in psutil.net_if_addrs().items():
        if name not in ports:
            continue
        mac = (ports[name][0] or next((a.address for a in addresses if a.family == psutil.AF_LINK), "")).lower()
        lan = next((a for a in addresses if a.family == socket.AF_INET), None)
        rows.append({"name": name, "mac": "" if mac == HIDDEN_MAC else mac, "ipv4": lan.address if lan else "", "broadcast": (lan.broadcast or "") if lan else "",
                     "wired": ports[name][1] != "wifi_only", "carrier": bool(lan and name in up and up[name].isup)})
    rows.sort(key=lambda row: not (row["wired"] and row["carrier"]))               # つながっている有線が先
    connected = [row for row in rows if row["carrier"]]
    best = next((row for row in connected if row["mac"] and not ports[row["name"]][1]), None)
    issue = ("" if best else (ports[connected[0]["name"]][1] or "unknown") if connected else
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
    if reasons := node_status.in_use():
        raise LendError(409, "in_use", f"使用中なので止めません（{'・'.join(reasons)[:200]}）", reasons=reasons[:8])


def run(session: Session, action: str) -> None:
    """答えを返し終えてから止める。"""
    time.sleep(1)
    ok, error = host.power("shutdown" if action == "poweroff" else action)
    _audit("power.lend", borrower=session.id, result="success" if ok else "failure", name=session.name, power=action)
    if not ok:
        logger.error("頼まれた電源の操作に失敗しました action=%s: %s", action, error)
