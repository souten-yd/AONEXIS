"""ノードの自己紹介と状態（GET /api/v1/llm/v1/node の本文）を組み立てる。

形は node-agent の `/status`（schema=controldeck-node/1）と同じ語・同じ入れ物に合わせる（node / busy / reason / gpu / server{state・loaded・available・slots} / inflight）。
フルの ControlDeck だけが足す欄（models の詳細・gpu の名前・温度・空き・jobs・power・roles）は足すだけで、node-agent の欄の意味は変えない。
司令塔の読み手は nodes.parse_node_status 1 本（両方の形を同じ平らな形へ直す）。GPU の計測が無い機械では gpu の数値が null になるだけで落ちない。
"""
from __future__ import annotations

import logging
import platform
import re
import socket
import time
from typing import Any

from app.platforms import host

logger = logging.getLogger("control_deck.node_status")

SCHEMA = "controldeck-node/1"      # node-agent と同じ。形の違い（フルか代理か）は node.kind と roles で分ける
KIND_BY_ROLE = {"llm": "chat", "embedding": "embedding", "reranker": "rerank", "asr": "asr", "tts": "tts"}
MB = 1024 * 1024
ON_CALL_CAPABILITIES = {"resources.acquire", "files.export"}
HEAVY_GPU_PERCENT = 20          # AONEXIS の外の仕事（SSH を切った後も動く学習・変換など）とみなす GPU の使用率
HEAVY_LOAD_SHARE = 0.3          # 同じく、5 分の負荷がコア数に占める割合
HEAVY_GPU_S = 300.0             # GPU は、この長さ続いたら数える（一瞬の描画で止めない）
SOON_S = 30 * 60                # この時間のうちに予約があれば、眠らせない
_gpu_busy = {"since": 0.0, "seen": 0.0}
_SSH_SESSION = re.compile(r"sshd(-session)?: \S+@")        # つながっている間だけある、利用者ごとの sshd


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def gpu_section() -> dict:
    """既存の計測（monitoring.collector の GPU 標本）を node-agent の gpu（vendor・busy_percent・vram_*_mb）の形で返す。
    名前・温度・空きは足す欄。読めなければ全部 null（落ちない）。"""
    out: dict = {"vendor": None, "name": None, "busy_percent": None, "vram_used_mb": None, "vram_total_mb": None,
                 "vram_free_mb": None, "temperature_c": None}
    try:
        from app.monitoring.collector import collector

        gpu = (collector.latest or {}).get("gpu") or {}
        if not gpu and getattr(collector, "gpu", None) is not None:
            gpu = collector.gpu.sample() or {}
    except Exception:  # noqa: BLE001 - GPU が読めないだけで状態の口を落とさない
        logger.debug("GPU の標本が読めません", exc_info=True)
        return out
    name = gpu.get("name")
    used, total = _num(gpu.get("vram_used_bytes")), _num(gpu.get("vram_total_bytes"))
    busy = _num(gpu.get("utilization_percent"))
    out.update(vendor=(str(name).split()[0].lower() if name else None), name=str(name) if name else None,
               busy_percent=int(round(busy)) if busy is not None else None,
               vram_used_mb=int(used // MB) if used is not None else None,
               vram_total_mb=int(total // MB) if total else None,
               temperature_c=_num(gpu.get("temperature_c")))
    if used is not None and total:
        out["vram_free_mb"] = max(0, int(total // MB) - int(used // MB))
    return out


def _model_row(item: dict) -> dict:
    role = str(item.get("role") or "llm")
    from app.models_mgmt import compaction, gateway, runtime_provider

    sees = role == "llm" and gateway.instance_sees_images(item)
    kind = "vlm" if sees else KIND_BY_ROLE.get(role, role)
    ctx = compaction.window_of(item) or None         # 1 要求で使える窓（並列で分ける設定なら割った後）
    dim = item.get("embedding_dim") or item.get("dimensions")
    return {"id": str(item.get("alias") or ""), "kind": kind, "loaded": bool(item.get("loaded")),
            "context_length": ctx,
            "embedding_dim": int(dim) if kind == "embedding" and isinstance(dim, (int, float)) and not isinstance(dim, bool) else None,
            "runtime": str(item.get("runtime") or ""),
            **({"vision": sees, "tools": runtime_provider.tools_of(str(item.get("runtime") or ""))} if role == "llm" else {})}


def models_section() -> list[dict]:
    from app.models_mgmt import local_llm, weights

    try:
        # 重みのファイルが無い登録は、他の機械へ「使えるモデル」として知らせない
        rows = [_model_row(i) for i in local_llm.list_instances() if i.get("alias") and weights.usable(i)]
        return rows + _inside_nodes({r["id"] for r in rows})
    except Exception:  # noqa: BLE001 - 設定の破損で口を落とさない
        logger.warning("モデルの一覧が読めません", exc_info=True)
        return []


def _inside_nodes(known: set[str]) -> list[dict]:
    """この機械の中で動く、loopback に登録した実行環境（Splash など）のモデル。別の機械（ノード）の物は載せない。"""
    from app.models_mgmt import nodes

    out: dict[str, dict] = {}
    for node in nodes.list_nodes():
        if not (nodes.on_this_machine(node) and nodes.is_hand(node) and nodes.is_available(node)):
            continue
        for model in node.get("models") or []:
            fact = nodes.fact_of(node, model)
            if model not in known:
                out.setdefault(model, {"id": model, "kind": "vlm" if fact.get("vision") else "chat", "loaded": nodes.has_loaded(node, model),
                                       "context_length": fact.get("ctx"), "embedding_dim": None, "runtime": "node",
                                       "vision": bool(fact.get("vision")), "tools": bool(fact.get("tools"))})
    return list(out.values())


def slots_section(items: list[dict]) -> dict:
    """空き枠（total・in_use）。数え方は /models の枠の見積り（parallel_slots）とスケジューラの実行中の数を使い回す。"""
    from app.models_mgmt import local_llm, nodes, parallel_slots

    try:
        instances = [i for i in local_llm.list_instances() if str(i.get("role") or "llm") == "llm"]
        total = sum(parallel_slots.slots_of(i) for i in instances if i.get("loaded")) or max([parallel_slots.slots_of(i) for i in instances] or [1])
        return {"total": int(total), "in_use": int(nodes._local_busy(instances))}  # noqa: SLF001 - この機械の「使用中」の数え方は 1 つ
    except Exception:  # noqa: BLE001
        return {"total": 0, "in_use": 0}


def in_use() -> list[str]:
    """この機械を止めると困る理由（空なら眠らせても電源を切ってもよい）。司令塔が止める前に読む（node_ops.idle_tick）。
    更新の再起動を待つ理由（auto_update.busy_reasons: 推論・Job・Add-on の GPU）に、電源を切ると消える物を足す: 端末の作業・Project Lab の実行・SSH・画面の前の人。
    頼まれて働く Add-on は数えない。ほかの Add-on は常駐して働く物とみなし、有効な間は止めない（_resident_addons）。確かめられない物も理由にする。
    ほかの機械へ渡るので、種類と件数だけにする（会話の書き出し・文書名・打ったコマンドは入れない）。止める Add-on を選べるよう、Add-on の名前だけは入れる。"""
    from app.maintenance.auto_update import busy_reasons

    reasons = busy_reasons(titles=False)
    for check in (_terminal_work, _project_runs, _resident_addons, _lent_results, _lent_teams, _lent_work, _desk, _standby, _people, _remote_desktop, _outside_work, _sleep_blockers, _soon):
        try:
            reasons += check()
        except Exception:  # noqa: BLE001 - 確かめられないときは止めない側へ倒す
            logger.warning("使用中かを確かめられません: %s", check.__name__, exc_info=True)
            reasons.append("使用中かを確かめられない物がある")
    return reasons


def _desk() -> list[str]:
    from app.addons import desk

    return desk.in_use()


def _standby() -> list[str]:
    from app.standby import peer

    return peer.in_use()


def _terminal_work() -> list[str]:
    """端末で動いている作業。シェルのスクリプトは tmux の表示が「bash」のままなので、シェルに子のプロセスがいるかも見る。"""
    from app.terminals.manager import IDLE_COMMANDS, manager

    count = sum(1 for s in manager.list_sessions()
                if s.get("alive", True) and (str(s.get("program") or "") not in IDLE_COMMANDS or not host.shell_idle(int(s.get("pid") or 0))))
    return [f"端末で動いている作業 {count} 件"] if count else []


def _project_runs() -> list[str]:
    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.models import ProjectRun
    from app.project_lab.runs import RUNNING_STATES

    with SessionLocal() as db:
        count = db.scalar(select(func.count()).select_from(ProjectRun).where(ProjectRun.status.in_(RUNNING_STATES)))
    return [f"Project Lab の実行 {count} 件"] if count else []


def resident_addon_names() -> list[str]:
    """この機械で、呼ばれなくても自分で働き続ける Add-on。GPU を借りる・成果物を書き出す Add-on は、頼まれて働く間だけ Job か貸し出しとして見えるので、ここでは数えない。
    ほかの機械から借りている物（machine）は、ここでは動いていない。"""
    from app.addons import registry

    return [str(a["name"]) for a in registry.list_addons()
            if a["enabled"] and not a.get("machine") and a.get("state") != "incompatible" and not ON_CALL_CAPABILITIES & set(a.get("host_capabilities", []))]


def _resident_addons() -> list[str]:
    names = resident_addon_names()
    return [f"常駐の Add-on: {'・'.join(names[:4])}"] if names else []


def _lent_results() -> list[str]:
    """ほかの機械へ貸した Add-on の成果物で、まだ取りに来ていない物（終わってから 6 時間まで）。寝ると受け取れない。"""
    from app.addons import lending

    count = lending.awaiting()
    return [f"受け取り待ちの成果物 {count} 件"] if count else []


def _lent_teams() -> list[str]:
    """ほかの機械から任された Nexarch のチーム（動いている間と、質問を待つ 30 分）。"""
    from app.commander import lent_teams

    return lent_teams.in_use()


def _lent_work() -> list[str]:
    """ほかの機械から任された仕事（動いている間と、受け取りを待つ 10 分）。"""
    from app.work import lent

    return lent.in_use()


def _outside_work() -> list[str]:
    """AONEXIS の知らない重い仕事。CPU は 5 分の平均の負荷、GPU は使用率が HEAVY_GPU_S 続いたとき（聞かれるたびに見るので、間が空いたら数え直す）。"""
    import psutil

    reasons, cores, now = [], psutil.cpu_count() or 1, time.monotonic()
    load = psutil.getloadavg()[1]
    if load >= HEAVY_LOAD_SHARE * cores:
        reasons.append(f"CPU を使う仕事が動いている（5 分の負荷 {load:.1f}）")
    if (gpu_section()["busy_percent"] or 0) >= HEAVY_GPU_PERCENT:
        if now - _gpu_busy["seen"] > 120:
            _gpu_busy["since"] = now
        _gpu_busy["seen"] = now
        if now - _gpu_busy["since"] >= HEAVY_GPU_S:
            reasons.append("GPU を使う仕事が動いている")
    else:
        _gpu_busy["seen"] = 0.0
    return reasons


def _sleep_blockers() -> list[str]:
    names = host.sleep_blockers()
    return [f"OS が眠りを止められている: {'・'.join(names[:4])}"] if names else []


def _soon() -> list[str]:
    """すぐ後の予約（ワークフロー・端末の自動操作）。控えの間と、予約を動かしていない形（部品を読み込んでいない）では数えない。"""
    import sys
    from datetime import datetime, timedelta, timezone

    from app.standby import role

    if not role.is_active():
        return []
    now, times = datetime.now(timezone.utc), []
    if "app.workflows.engine" in sys.modules:
        times.append(sys.modules["app.workflows.engine"].next_schedule(now))
    if "app.terminals.automation" in sys.modules:
        from sqlalchemy import func, select

        from app.database import SessionLocal
        from app.models import TerminalAutomationSchedule

        with SessionLocal() as db:
            at = db.scalar(select(func.min(TerminalAutomationSchedule.next_run_at)).where(TerminalAutomationSchedule.enabled.is_(True)))
        times.append(at.replace(tzinfo=timezone.utc) if at is not None and at.tzinfo is None else at)
    due = min((at for at in times if at is not None), default=None)
    return [f"もうすぐ予約がある（{max(0, int((due - now).total_seconds() // 60))} 分後）"] if due is not None and due - now <= timedelta(seconds=SOON_S) else []


def _remote_desktop() -> list[str]:
    """AONEXIS の遠隔の画面を見ている人（接続の数だけ。中身は読まない）。"""
    from app.remote_desktop import activity

    count = activity.count()
    return [f"遠隔の画面を開いている接続 {count} 件"] if count else []


def _people() -> list[str]:
    """SSH（端末を持たない rsync・エディタの接続は、接続ごとの sshd の名前で分かる）と、この機械の画面の前の人。"""
    import psutil

    remote = any(u.host and not u.host.startswith((":", "localhost", "tmux")) for u in psutil.users()) or any(
        _SSH_SESSION.match(" ".join(p.info["cmdline"] or [])) for p in psutil.process_iter(["cmdline"]))
    return (["SSH で使っている人がいる"] if remote else []) + (
        ["この機械の画面で使っている人がいる（画面をロックすれば数えません）"] if host.desktop_in_use() else [])


def build(usage: dict | None = None) -> dict:
    """状態の本文。usage はゲートウェイの前景・背景の数（gateway._usage）。"""
    from app.power import lent

    models = models_section()
    loaded = [m["id"] for m in models if m["loaded"]]
    kinds = sorted({m["kind"] for m in models}) or ["chat"]
    usage = usage or {}
    fg, bg = int(usage.get("foreground") or 0), int(usage.get("background") or 0)
    return {
        "schema": SCHEMA,
        "node": {"id": socket.gethostname(), "name": socket.gethostname(), "kind": "controldeck", "os": f"{platform.system().lower()} {platform.release()}".strip(),
                 "version": _app_version(), "roles": sorted(set(kinds) | {"chat"})},
        "busy": False, "reason": None,        # フルの AONEXIS は代理のように使わせない状態（ゲーム中など）を持たない
        "gpu": gpu_section(),
        "server": {"state": "running", "loaded": loaded, "available": sorted(m["id"] for m in models), "slots": slots_section(models)},
        "models": models,
        "inflight": fg + bg,
        "jobs": {"foreground": fg, "background": bg, "last_foreground_at": usage.get("last_foreground_at")},
        "power": {**{name: answer == "yes" for name, answer in lent.abilities().items()}, "wake": "none"},
        "in_use": in_use(),
        "time": time.time(),
    }


def lender_name() -> dict:
    """Add-on を貸す側としての名乗り（addons/lending.py）。node の欄と同じ値。"""
    return {"name": socket.gethostname(), "version": _app_version()}


def _app_version() -> str:
    try:
        from app.integrations.opencode.chat_server import app_version

        return str(app_version())[:12]
    except Exception:  # noqa: BLE001
        return ""
