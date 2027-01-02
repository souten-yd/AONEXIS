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
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import get_config
from app.platforms import host
from app.power import outside

logger = logging.getLogger("control_deck.node_status")

SCHEMA = "controldeck-node/1"      # node-agent と同じ。形の違い（フルか代理か）は node.kind と roles で分ける
KIND_BY_ROLE = {"llm": "chat", "embedding": "embedding", "reranker": "rerank", "asr": "asr", "tts": "tts"}
MB = 1024 * 1024
ON_CALL_CAPABILITIES = {"resources.acquire", "files.export"}
HEAVY_LOAD_SHARE = 0.3          # AONEXIS の外の重い仕事とみなす、5 分の負荷がコア数に占める割合（聞かれた最初の 1 回から分かる。ほかは power/outside.py）
SOON_S = 30 * 60                # この時間のうちに予約があれば、眠らせない
_outside = outside.Meter()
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
    """この機械の中で動く、loopback に登録した実行環境のモデル。別の機械（ノード）の物は載せない。"""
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


def system_section() -> dict:
    """CPU とメモリ。監視が覚えている標本だけを読む（測り直さない。無ければ null）。cpu は 5 きざみ。"""
    from app.monitoring.collector import collector

    latest = collector.latest or {}
    memory = latest.get("memory") or {}
    cpu, used, total = _num((latest.get("cpu") or {}).get("percent")), _num(memory.get("used")), _num(memory.get("total"))
    return {"cpu_percent": round(cpu / 5) * 5 if cpu is not None else None, "memory_used_mb": int(used // MB) if used is not None else None, "memory_total_mb": int(total // MB) if total else None}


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
    更新の再起動を待つ理由（auto_update.busy_reasons: 推論・Job・Add-on の GPU。開いているだけの OpenCode は、眠っても残るので除く）に、電源を切ると消える物を足す: 端末の作業・Project Lab の実行・SSH・画面の前の人。
    頼まれて働く Add-on は数えない。ほかの Add-on は常駐して働く物とみなし、有効な間は止めない（_resident_addons）。確かめられない物も理由にする。
    ほかの機械へ渡るので、種類と件数だけにする（会話の書き出し・文書名・打ったコマンドは入れない）。止める Add-on を選べるよう、Add-on の名前だけは入れる。"""
    from app.maintenance.auto_update import busy_reasons

    reasons = busy_reasons(titles=False, sessions=False)
    for check in (_self_update, _terminal_work, _project_runs, _resident_addons, _lent_results, _lent_teams, _lent_work, _desk, _standby, _people, _remote_desktop,
                  _outside_clis, lambda: _outside_work(ours=bool(reasons)), _sleep_blockers, _soon):
        try:
            reasons += check()
        except Exception:  # noqa: BLE001 - 確かめられないときは止めない側へ倒す
            logger.warning("使用中かを確かめられません: %s", check.__name__, exc_info=True)
            reasons.append("使用中かを確かめられない物がある")
    return reasons


def _self_update() -> list[str]:
    """本体の更新。Job ではない別の仕事なので、busy_reasons には出ない。"""
    from app.maintenance import self_update

    return ["AONEXIS の更新が動いている"] if self_update.going() else []


def taken() -> list[str]:
    """止める直前に見る、すぐ調べられる理由だけ（推論・Job・ほかの機械から任された仕事）。"""
    from app.maintenance.auto_update import busy_reasons

    return busy_reasons(titles=False, sessions=False) + lent_out()


def lent_out() -> list[str]:
    """ほかの機械から任された仕事（コマンド・チーム・画面）だけの理由。"""
    return _lent_work() + _lent_teams() + _desk()


def _desk() -> list[str]:
    from app.addons import desk

    return desk.in_use()


def _standby() -> list[str]:
    from app.standby import peer

    return peer.in_use()


def _terminal_work() -> list[str]:
    """端末で動いている作業。返事を待っているだけの CLI と、開いたままのエディターは数えない（見分けは terminals/activity.py の 1 つ）。"""
    from app.terminals import activity

    states = list(activity.look().terminals.values())
    working, limited = states.count(activity.WORKING), states.count(activity.LIMITED)
    return ([f"端末で動いている作業 {working} 件"] if working else []) + ([f"上限が戻るのを待っている CLI {limited} 件"] if limited else [])


def left_open() -> list[str]:
    """眠らせても残るが、電源を切ると消える物（返事を待っているだけの端末と CLI）。電源を切る前にだけ、in_use に足して見る。"""
    from app.terminals import activity

    try:
        seen = activity.look()
    except Exception:  # noqa: BLE001 - 確かめられないときは止めない側へ倒す
        logger.warning("開いたままの端末を確かめられません", exc_info=True)
        return ["開いたままの端末を確かめられない"]
    count = list(seen.terminals.values()).count(activity.WAITING) + seen.outside[activity.WAITING]
    return [f"入力待ちで開いたままの端末 {count} 件"] if count else []


def _project_runs() -> list[str]:
    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.models import ProjectRun

    with SessionLocal() as db:
        count = db.scalar(select(func.count()).select_from(ProjectRun).where(ProjectRun.status.in_(ProjectRun.RUNNING)))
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


OUTSIDE = "AONEXIS の外で、"      # _outside_clis と _outside_work の理由の頭。理由はこの文のまま、ほかの機械へも渡る


def is_outside(reason: str) -> bool:
    """使用中の理由が、AONEXIS の知らない仕事（_outside_clis・_outside_work が作った物）か。"""
    return reason.startswith(OUTSIDE)


def _outside_clis() -> list[str]:
    """SSH の tmux や画面の前の端末で開いた AI の CLI のうち、動いている物。答えを待つ間は CPU も通信もわずかなので、下の機械全体の量では分からない。"""
    from app.terminals import activity

    count = activity.look().outside[activity.WORKING]
    return [f"{OUTSIDE}AI の CLI {count} 件が動いている"] if count else []


def _outside_work(*, ours: bool = False) -> list[str]:
    """AONEXIS の知らない仕事（学習・変換・rsync・取得）。5 分の平均の負荷と、直近 15 分に CPU・GPU・ディスク・通信を使っていた時間を見る（power/outside.py）。
    ours は、ほかの理由がもうあるか（AONEXIS 自身が使った分を、終わった後に外の仕事と数えない）。"""
    import psutil

    names = _outside.add(time.monotonic(), outside.read(), gpu_section()["busy_percent"], ours=ours)
    if psutil.getloadavg()[1] >= HEAVY_LOAD_SHARE * (psutil.cpu_count() or 1) and "CPU" not in names:
        names.append("CPU")
    return [f"{OUTSIDE}{'・'.join(names)}を使う仕事が動いている"] if names else []


def _sleep_blockers() -> list[str]:
    names = host.sleep_blockers()
    if names is None:
        return ["眠りを止めている物があるかを、OS に確かめられない"]
    return [f"OS が眠りを止められている: {'・'.join(names[:4])}"] if names else []


def _next_booking(now: datetime, apart: timedelta = timedelta(0)) -> datetime | None:
    """この機械の次の予約（ワークフロー・端末の自動操作）。控えの間と、予約を動かしていない形（部品を読み込んでいない）では None。
    apart を渡すと、それ以下の間隔でくり返す物は飛ばす。"""
    from app.standby import role

    if not role.is_active():
        return None
    times: list[datetime | None] = []
    if "app.workflows.engine" in sys.modules:
        times.append(sys.modules["app.workflows.engine"].next_schedule(now, apart))
    if "app.terminals.automation" in sys.modules:
        from sqlalchemy import select

        from app.database import SessionLocal
        from app.models import TerminalAutomationSchedule as Row

        with SessionLocal() as db:
            for at, last in db.execute(select(Row.next_run_at, Row.last_run_at).where(Row.enabled.is_(True))):
                at, last = (value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value for value in (at, last))
                if at is not None and not (apart and last is not None and at - last <= apart):
                    times.append(at)
    late = now - timedelta(seconds=SOON_S)                # とうに過ぎたのに動いていない予約（取りこぼし）を、いつまでも待たない
    return min((at for at in times if at is not None and at >= late), default=None)


def _due_soon(due: datetime | None, now: datetime, whose: str) -> list[str]:
    if due is None or due - now > timedelta(seconds=SOON_S):
        return []
    return [f"{whose}もうすぐ予約がある（{max(0, int((due - now).total_seconds() // 60))} 分後）"]


def _soon() -> list[str]:
    """この機械が、すぐ後に自分で動かす予約と、オプション機能の自動更新。"""
    from app.features import auto_update

    now, update = datetime.now(timezone.utc), auto_update.awaited(datetime.now())
    return _due_soon(_next_booking(now), now, "") + ([update] if update else [])


def booked_for(node_id: str) -> list[str]:
    """司令塔の側: この機械（司令塔）のすぐ後の予約。眠らせようとしている機械（node_id）を使うかもしれないので、直前には眠らせない。
    予約がその機械を使うかまでは分からない。くり返しの間隔が SOON_S 以下の物を数えると、機械がいつまでも眠れないので飛ばす
    （本当に使うなら、早すぎた眠りとして待ち時間が延びる。power/policy.py）。"""
    from app.standby import link

    now = datetime.now(timezone.utc)
    try:
        daily = link.next_daily(node_id, now.timestamp())
        times = [_next_booking(now, timedelta(seconds=SOON_S)), datetime.fromtimestamp(daily, timezone.utc) if daily else None]
    except Exception:  # noqa: BLE001 - 確かめられないときは止めない側へ倒す（in_use と同じ）
        logger.warning("この司令塔の予約を確かめられません", exc_info=True)
        return ["この司令塔の予約を確かめられない"]
    return _due_soon(min((at for at in times if at is not None), default=None), now, "この司令塔に、")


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


NETWORK_EVERY_S = 300.0
_network: dict[str, Any] = {"at": None, "value": {}}


def network_section() -> dict:
    """起こすのに要る値（MAC・送り先。power/lent.network）。聞いた機械が、起こし方の欄を自動で埋める（node_pair.learn）。
    健康確認は 30 秒ごとに来るので、OS の道具は 5 分に 1 回だけ呼ぶ。読めなければ空（状態は返す）。"""
    from app.power import lent

    now = time.monotonic()
    if _network["at"] is None or now - _network["at"] >= NETWORK_EVERY_S:
        try:
            value = {key: part for key, part in lent.network().items() if key != "power"}         # 電源の能力は power の欄が毎回答える
        except Exception:  # noqa: BLE001
            logger.warning("ネットワークの口を読めませんでした", exc_info=True)
            value = {}
        _network.update(at=now, value=value)
    return _network["value"]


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
                 "version": _app_version(), "roles": sorted(set(kinds) | {"chat"}),
                 "games": get_config().guard.enabled},        # ゲームをする機械（番人が入）。Add-on の頼みでは起こさない（addons/wants.py）
        "busy": False, "reason": None,        # フルの AONEXIS は代理のように使わせない状態（ゲーム中など）を持たない
        "gpu": gpu_section(), "system": system_section(),
        "server": {"state": "running", "loaded": loaded, "available": sorted(m["id"] for m in models), "slots": slots_section(models)},
        "models": models,
        "inflight": fg + bg,
        "jobs": {"foreground": fg, "background": bg, "last_foreground_at": usage.get("last_foreground_at")},
        "power": {**{name: answer == "yes" for name, answer in lent.abilities().items()}, "wake": "none"},
        "network": network_section(),
        "in_use": in_use(),
        "left_open": left_open(),             # 電源を切ると消える物（眠らせるのは妨げない）
        "stayed": lent.stayed(),              # 止める頼みを受けた後で、使い始めたのでやめた（その頼みの番号）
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
