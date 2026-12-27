"""journal から再起動・異常終了・OOM を抜き出す（読むだけ）。

- ControlDeck 本体（control-deck-web.service）の起動・停止と、止まった理由
  （watchdog / oom-kill / exit-code / signal / 更新 / 手動）
- ControlDeck が管理する常駐（control-deck-* / cdapp-* / cd-*）の異常終了と OOM
- カーネルの OOM killer の記録（殺されたプロセス、使っていたメモリ、属していた unit）
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from app.diagnostics import store
from app.platforms import host

WEB_UNIT = "control-deck-web.service"
MANAGED = re.compile(r"^(control-deck-|cdapp-|cd-)[\w.@-]+\.(service|scope)$")
NO_CAUSE = "理由の記録なし"  # systemd が無い OS。異常には数えない
STOP_WINDOW = 180.0      # 止める指示からこの秒数の間の終了は、指示に伴う終了とみなす
_FAILED = re.compile(r"^(?P<unit>[\w.@\\-]+): Failed with result '(?P<result>[\w-]+)'")
_EXITED = re.compile(r"^(?P<unit>[\w.@\\-]+): Main process exited, code=(?P<code>\w+), status=(?P<status>[^ ]+)")
_OOM_UNIT = re.compile(r"^(?P<unit>[\w.@\\-]+): A process of this unit has been killed by the OOM killer")
_WATCHDOG = re.compile(r"^(?P<unit>[\w.@\\-]+): Watchdog timeout")
_KILLED = re.compile(r"Out of memory: Killed process (?P<pid>\d+) \((?P<name>[^)]+)\) total-vm:(?P<vm>\d+)kB, "
                     r"anon-rss:(?P<anon>\d+)kB, file-rss:(?P<file>\d+)kB, shmem-rss:(?P<shmem>\d+)kB")
_MEMCG = re.compile(r"oom-kill:.*task_memcg=(?P<memcg>[^,]+)")


def _journal(args: list[str], since: float, timeout: int = 30) -> list[dict]:
    started = datetime.fromtimestamp(since).strftime("%Y-%m-%d %H:%M:%S")
    try:
        result = subprocess.run(["journalctl", *args, "--since", started, "-o", "json",
                                 "--output-fields=MESSAGE,USER_UNIT,UNIT", "--no-pager"],
                                capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        message = row.get("MESSAGE")
        if isinstance(message, list):  # バイト列で来ることがある
            message = bytes(message).decode("utf-8", "replace")
        rows.append({"ts": int(row.get("__REALTIME_TIMESTAMP", 0)) / 1e6, "message": str(message or ""),
                     "unit": row.get("USER_UNIT") or row.get("UNIT") or ""})
    return rows


def _unit_from_memcg(memcg: str) -> str:
    parts = [part for part in memcg.split("/") if part.endswith((".service", ".scope"))]
    return parts[-1].replace("\\x2d", "-") if parts else memcg


def oom_kills(since: float) -> list[dict] | None:
    """メモリ不足で OS が止めたプロセス。journal の無い OS は窓口に聞く（読めなければ None）。"""
    if not host.has_systemd:
        return host.memory_kills(since)
    rows = _journal(["-k", "-g", "Out of memory: Killed process|oom-kill:"], since)
    out: list[dict] = []
    memcg = ""
    for row in rows:
        found = _MEMCG.search(row["message"])
        if found:
            memcg = found.group("memcg")
            continue
        found = _KILLED.search(row["message"])
        if found:
            out.append({"ts": row["ts"], "pid": int(found.group("pid")), "process": found.group("name"),
                        "anon_rss_gb": round(int(found.group("anon")) / 2**20, 2),
                        "shmem_rss_gb": round(int(found.group("shmem")) / 2**20, 2),
                        "unit": _unit_from_memcg(memcg)})
            memcg = ""
    return out


FORCED_EXIT_MARK = "強制終了する"   # maintenance/shutdown.py の記録の語尾（直った後も詰まったかを見分ける）


def forced_exits(since: float) -> list[float]:
    """終了処理が上限を超えて、終了の見張りが落とした時刻（本体の log から）。"""
    rows = _journal(["--user", "-u", WEB_UNIT, "-g", FORCED_EXIT_MARK], since)
    return [row["ts"] for row in rows if "終了処理が" in row["message"] and FORCED_EXIT_MARK in row["message"]]


def unit_events(since: float) -> dict:
    """systemd（利用者側）の記録から、本体の再起動と管理下の異常終了を抜き出す。"""
    if not host.has_systemd:       # 本体が残した起動の記録だけを出す（止まった理由は分からない）
        starts = store.read(since=since, kinds={"process_start"}, limit=None)
        return {"restarts": [{"ts": event["ts"], "stopped_at": None, "cause": NO_CAUSE, "details": []}
                             for event in reversed(starts)], "failures": host.unit_crashes(since)}
    rows = _journal(["--user", "SYSLOG_IDENTIFIER=systemd"], since)
    restarts: list[dict] = []
    failures: list[dict] = []
    pending: dict | None = None
    stopping: dict[str, float] = {}      # unit -> 止める指示（Stopping）の時刻。次の起動で消す
    for row in rows:
        message, unit = row["message"], row["unit"]
        head = message.split(" ", 2)
        if head[0] == "Stopping" and len(head) > 1 and MANAGED.match(head[1].replace("\\x2d", "-")):
            stopping[head[1]] = row["ts"]
        elif head[0] in ("Starting", "Started") and len(head) > 1:
            stopping.pop(head[1], None)
        if unit == WEB_UNIT or message.startswith(WEB_UNIT):
            if message.startswith("Stopping ") or "Watchdog timeout" in message or "Failed with result" in message \
                    or "Main process exited" in message or "killed by the OOM killer" in message:
                pending = pending or {"ts": row["ts"], "reasons": []}
                pending["reasons"].append(message[:200])
            elif message.startswith("Started "):
                reasons = pending["reasons"] if pending else []
                restarts.append({"ts": row["ts"], "stopped_at": pending["ts"] if pending else None,
                                 "cause": _cause(reasons), "details": reasons[-4:]})
                pending = None
            continue
        for pattern, kind in ((_FAILED, "failed"), (_EXITED, "exited"), (_OOM_UNIT, "oom"), (_WATCHDOG, "watchdog")):
            found = pattern.match(message)
            if found and MANAGED.match(found.group("unit").replace("\\x2d", "-")):
                event = {"ts": row["ts"], "unit": found.group("unit"), "kind": kind, "message": message[:200]}
                # 止める指示（利用者・載せ替え・片付け）の後の終了は異常ではない（podman run は SIGTERM で 143・1 を返し、
                # llama-server は読み込み中だと SIGTERM に応じず SIGKILL になる）。2026-11-29: 診断が正常な停止を failed と数えていた
                asked = stopping.get(found.group("unit"))
                if asked is not None and 0 <= row["ts"] - asked <= STOP_WINDOW and kind in ("failed", "exited"):
                    event["requested_stop"] = True
                    event["stop_timeout"] = "'timeout'" in message or "status=9/KILL" in message
                if kind == "exited" and found.group("code") == "exited" and found.group("status") in ("0/SUCCESS",):
                    break
                failures.append(event)
                break
    # 更新による再起動（control-deck-update-* が直前に動いた）を見分ける
    updates = [row["ts"] for row in rows if row["message"].startswith("Started control-deck-update-")]
    for restart in restarts:
        stopped = restart.get("stopped_at") or restart["ts"]
        if restart["cause"] == "手動・通常の再起動" and any(0 <= stopped - ts <= 600 for ts in updates):
            restart["cause"] = "更新"
    forced = forced_exits(since)
    for restart in restarts:
        stopped = restart.get("stopped_at") or restart["ts"]
        if any(0 <= ts - stopped <= 180 for ts in forced):
            restart["cause"] = "終了処理が上限で強制終了"   # watchdog の ABRT ではなく、こちらの見張りが落とした
    return {"restarts": restarts, "failures": failures}


def _cause(reasons: list[str]) -> str:
    text = " ".join(reasons)
    if "Watchdog timeout" in text or "'watchdog'" in text:
        # 止める指示（Stopping）の後の時間切れは、動作中の無応答ではなく終了処理が詰まったもの
        stopping_first = bool(reasons) and reasons[0].startswith("Stopping ")
        return "終了処理の詰まり（watchdog）" if stopping_first else "watchdog（応答なし）"
    if "OOM" in text or "oom-kill" in text:
        return "OOM"
    if "code=killed" in text or "code=dumped" in text:
        return "シグナルで終了"
    if "'exit-code'" in text or "status=1" in text:
        return "異常終了"
    return "手動・通常の再起動"


def _result(hours: float, units: dict, kills: list[dict] | None) -> dict:
    """oom_readable: false は「OOM が無い」のではなく、この機械では記録を読めない、の印。"""
    return {"hours": hours, "restarts": units["restarts"], "unit_failures": units["failures"], "oom_kills": kills or [],
            **({"oom_readable": False} if kills is None else {})}


def summary(hours: float = 72.0) -> dict:
    since = time.time() - hours * 3600
    return _result(hours, unit_events(since), oom_kills(since))


_cache: dict[float, tuple[float, dict]] = {}
_lock = threading.Lock()
_refreshing: dict[float, threading.Event] = {}
WAIT_SECONDS = 3.0   # 初回（記録が無いとき）に画面が待つ上限。journalctl は 3 回で 20 秒かかることがある


def _parallel_summary(hours: float) -> dict:
    """3 つの journalctl（再起動・OOM・強制終了）は互いに独立なので並べて読む（直列だと合計 20 秒）。"""
    since = time.time() - hours * 3600
    with ThreadPoolExecutor(max_workers=2) as pool:
        oom = pool.submit(oom_kills, since)
        units = unit_events(since)    # 中で forced_exits も読む
        kills = oom.result()
    return _result(hours, units, kills)


def _refresh(hours: float, done: threading.Event) -> None:
    try:
        result = _parallel_summary(hours)
        with _lock:
            _cache[hours] = (time.time(), result)
    except Exception:  # noqa: BLE001 - 診断の読み出しの不調で何も止めない
        pass
    finally:
        with _lock:
            _refreshing.pop(hours, None)
        done.set()


def _start_refresh(hours: float) -> threading.Event:
    with _lock:
        running = _refreshing.get(hours)
        if running is not None:
            return running
        done = _refreshing[hours] = threading.Event()
    threading.Thread(target=_refresh, args=(hours, done), name="journal-refresh", daemon=True).start()
    return done


def cached_summary(hours: float = 72.0, ttl: float = 60.0, wait: float = WAIT_SECONDS) -> dict:
    """画面を開くたびに journalctl を読み直さない。古い値があれば（ttl 超えでも）すぐ返し、裏で読み直す。
    まだ一度も読めていないときは wait 秒だけ待ち、間に合わなければ pending: true の空の結果を返す（裏では読み続ける）。"""
    with _lock:
        hit = _cache.get(hours)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    done = _start_refresh(hours)
    if hit:
        return hit[1]
    done.wait(wait)
    with _lock:
        hit = _cache.get(hours)
    if hit:
        return hit[1]
    return {"hours": hours, "restarts": [], "unit_failures": [], "oom_kills": [], "pending": True}


def warm_in_background(hours: float = 72.0) -> None:
    """起動時に裏で 1 回読んでおく（診断の概要を初めて開いたときに待たせない）。"""
    _start_refresh(hours)
