"""機械の姿（約束は docs/distributed-work.md の 1 節）。"""
from __future__ import annotations

import platform

from app.platforms import host
from app.work import container, slots


def own(*, share: float = 1.0) -> dict:
    """この機械の姿。貸す側の答え（/lend/work/machine）も、司令塔が自分を数えるときも、これを使う。

    share は、仕事に使ってよい cores の割合（司令塔は、画面の応答のために半分まで）。箱を 1 回起こして道具を調べるので、event loop の上では to_thread で呼ぶ。"""
    tools, reason = container.examine()
    free, total = slots.memory()
    return {"os": host.node_kind, "arch": platform.machine(), "cores": slots.cores(), "load": round(slots.load(), 2),
            "memory_free_gb": round(free, 1), "memory_total_gb": round(total, 1), "slots": slots.count(share=share), "tools": tools,
            "ready": not reason, "reason": reason}
