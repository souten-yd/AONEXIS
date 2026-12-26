"""サーバーモード（推論 PC。デスクトップを止めて RAM を極限まで空ける）。

2026-12-03 利用者「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。
入にすると:
 (a) デスクトップを止める（特権 helper の `server-mode on`。既定の target も multi-user.target にして再起動後も入のまま）
 (b) デスクトップだけの常駐を止める（system: helper の表・user: 下の USER_UNITS）。止めてよいと表に載せたものだけ
 (c) ControlDeck 側: 使っていないモデルを一定時間（既定 10 分）で降ろす（呼ばれたらロードする動きは変えない）
 (d) ControlDeck と Noesis の systemd に glibc のメモリ設定（Noesis #169 と同じ値）を drop-in で足す（次の再起動から効く）
止めないもの: SSH・Tailscale・NetworkManager・ControlDeck の Web・ゲートウェイ・Noesis・Add-on（呼ばれたら起きる形が無いため）。
切にすると、helper が既定の target と止めた常駐を戻し、ControlDeck 側の設定も戻す（利用者が途中で変えた値は戻さない）。
画面表示の入・切は display_power と同じ関所（unit の判定・linger・helper の確認）を使い回す。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

from app.config import data_dir, isolated
from app.display_power import service as display
from app.platforms import host
from app.platforms.base import processes

HELPER_PATH = display.HELPER_PATH
SUDO_PATH = display.SUDO_PATH
SYSTEMCTL = display.SYSTEMCTL
SETUP_MESSAGE = ("一度だけの設定が要ります（本番の置き場でこの PC のターミナルから sudo ./deck.sh service を 1 回実行。"
                 "サーバーモードの 3 つの命令だけが許されます）")
IDLE_MINUTES = 10
MALLOC_ENV = (("MALLOC_ARENA_MAX", "2"), ("MALLOC_TRIM_THRESHOLD_", "262144"), ("MALLOC_MMAP_THRESHOLD_", "262144"))
DROPIN_NAME = "80-server-mode.conf"
DROPIN_UNITS = ("control-deck-web.service", "noesis.service")

# 止める常駐の表。system は helper の SERVER_MODE_UNITS と同じ（試験が食い違いを見る）。
SYSTEM_UNITS = (
    ("snapd", "snap の管理（snapd）", ("snapd.service", "snapd.socket")),
    ("modemmanager", "モデムの管理", ("ModemManager.service",)),
    ("bluetooth", "Bluetooth", ("bluetooth.service",)),
    ("cups", "印刷（CUPS）", ("cups.service", "cups.socket", "cups-browsed.service")),
    ("colord", "色の管理", ("colord.service",)),
    ("switcheroo", "GPU の切り替え（デスクトップ用）", ("switcheroo-control.service",)),
    ("fwupd", "ファームウェア更新の常駐", ("fwupd.service",)),
    ("kerneloops", "カーネルの異常の送信", ("kerneloops.service",)),
)
# 利用者の systemd にあるデスクトップだけの常駐。デスクトップを止めたあとに止める（ログインし直せば戻る）。
USER_UNITS = (
    ("tracker", "ファイルの索引（tracker）", ("tracker-miner-fs-3.service", "tracker-extract-3.service", "tracker-miner-fs-control-3.service")),
    ("evolution", "連絡先・予定の常駐（evolution）", ("evolution-addressbook-factory.service", "evolution-calendar-factory.service",
                                              "evolution-source-registry.service")),
    ("ibus", "日本語入力（ibus）", ("org.freedesktop.IBus.session.GNOME.service",)),
    ("snapd-desktop", "snap のデスクトップ連携", ("snap.snapd-desktop-integration.snapd-desktop-integration.service",)),
    ("gvfs", "ファイル管理の常駐（gvfs）", ("gvfs-daemon.service", "gvfs-metadata.service", "gvfs-afc-volume-monitor.service",
                                    "gvfs-goa-volume-monitor.service", "gvfs-gphoto2-volume-monitor.service",
                                    "gvfs-mtp-volume-monitor.service", "gvfs-udisks2-volume-monitor.service")),
)
WARNING = ("入にすると、この PC のデスクトップが閉じます。デスクトップの端末（その中の Claude Code など）と Chrome も閉じます。"
           "tmux・SSH・別の機械の画面からこの切り替えを行ってください。SSH・Tailscale・AONEXIS・ゲートウェイ・Noesis は止まらず、"
           "Mac・スマホから今までどおり使えます。")


def _state_path() -> Path:
    return data_dir() / "server-mode.json"


def read_state() -> dict:
    try:
        value = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(state: dict) -> None:
    path = _state_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run(argv: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)


def unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


# ---------------------------------------------------------------- RAM の見える化

def ram_snapshot(top: int = 8) -> dict:
    """MemAvailable とプロセスの上位（RSS）。同じ名前はまとめる。"""
    import psutil

    vm = psutil.virtual_memory()
    groups: dict[str, list[int]] = {}
    for proc in processes("name", "memory_info"):
        try:
            rss = proc.info["memory_info"].rss
        except (psutil.Error, AttributeError, TypeError):
            continue
        entry = groups.setdefault(str(proc.info["name"] or "?"), [0, 0])
        entry[0] += rss
        entry[1] += 1
    rows = sorted(groups.items(), key=lambda kv: -kv[1][0])[:top]
    return {"at": time.time(), "total_mb": round(vm.total / 2**20), "available_mb": round(vm.available / 2**20),
            "top": [{"name": n, "rss_mb": round(v[0] / 2**20), "processes": v[1]} for n, v in rows]}


# ---------------------------------------------------------------- ControlDeck 側（モデルの解放・drop-in）

def apply_idle_policy(state: dict) -> dict:
    """使っていないモデルを降ろす設定を入れる。元の値を state に覚える（切で、手で変えていなければ戻す）。"""
    from app.models_mgmt import runtime_policy

    policy = runtime_policy.get_policy()
    saved = state.get("saved_policy") or {"idle_unload_enabled": policy.idle_unload_enabled,
                                          "idle_unload_minutes": policy.idle_unload_minutes}
    minutes = min(policy.idle_unload_minutes, IDLE_MINUTES) if policy.idle_unload_enabled else IDLE_MINUTES
    policy.idle_unload_enabled = True
    policy.idle_unload_minutes = minutes
    runtime_policy.save_policy(policy)
    return {**state, "saved_policy": saved, "set_policy": {"idle_unload_enabled": True, "idle_unload_minutes": minutes}}


def restore_idle_policy(state: dict) -> None:
    from app.models_mgmt import runtime_policy

    saved, ours = state.get("saved_policy"), state.get("set_policy")
    if not saved or not ours:
        return
    policy = runtime_policy.get_policy()
    # 入のあとに利用者が変えていたら、その値を尊重して戻さない。
    if policy.idle_unload_enabled == ours["idle_unload_enabled"] and policy.idle_unload_minutes == ours["idle_unload_minutes"]:
        policy.idle_unload_enabled = bool(saved["idle_unload_enabled"])
        policy.idle_unload_minutes = int(saved["idle_unload_minutes"])
        runtime_policy.save_policy(policy)


def dropin_text() -> str:
    return "# サーバーモード（AONEXIS）。切にすると消える。Noesis #169 と同じ値。\n[Service]\n" + "".join(
        f"Environment={k}={v}\n" for k, v in MALLOC_ENV)


def write_dropins() -> list[str]:
    done = []
    for unit in DROPIN_UNITS:
        if not (unit_dir() / unit).exists():
            continue
        folder = unit_dir() / f"{unit}.d"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / DROPIN_NAME).write_text(dropin_text(), encoding="utf-8")
        done.append(unit)
    if done:
        _run([SYSTEMCTL, "--user", "daemon-reload"], 30)
    return done


def remove_dropins() -> None:
    removed = False
    for unit in DROPIN_UNITS:
        path = unit_dir() / f"{unit}.d" / DROPIN_NAME
        if path.exists():
            path.unlink()
            removed = True
    if removed:
        _run([SYSTEMCTL, "--user", "daemon-reload"], 30)


def dropins_installed() -> list[str]:
    return [u for u in DROPIN_UNITS if (unit_dir() / f"{u}.d" / DROPIN_NAME).exists()]


def stop_user_units() -> list[str]:
    """デスクトップだけの常駐（USER_UNITS の表にあるものだけ）を止める。デスクトップが止まった後に呼ぶ。"""
    stopped = []
    for _id, _label, units in USER_UNITS:
        for unit in units:
            out = _run([SYSTEMCTL, "--user", "is-active", "--", unit], 10)
            if out.stdout.strip() in ("active", "activating"):
                if _run([SYSTEMCTL, "--user", "stop", "--", unit], 30).returncode == 0:
                    stopped.append(unit)
    return stopped


# ---------------------------------------------------------------- helper

def helper_ready() -> tuple[bool, str]:
    try:
        if HELPER_PATH.is_symlink() or not HELPER_PATH.is_file():
            return False, SETUP_MESSAGE
        if not SUDO_PATH.is_file() or SUDO_PATH.is_symlink():
            return False, "固定 sudo を利用できません"
        for action in ("on", "off", "status"):
            if _run([str(SUDO_PATH), "-n", "-l", str(HELPER_PATH), "server-mode", action], 10).returncode != 0:
                return False, SETUP_MESSAGE
    except (OSError, subprocess.TimeoutExpired):
        return False, SETUP_MESSAGE
    return True, ""


def _call_helper(action: str) -> tuple[bool, str]:
    if action not in ("on", "off", "status"):
        return False, "不正な操作です"
    try:
        out = _run([str(SUDO_PATH), "-n", str(HELPER_PATH), "server-mode", action], 180)
    except (OSError, subprocess.TimeoutExpired):
        return False, "特権補助を実行できません"
    if out.returncode == 0:
        return True, ""
    return False, (out.stderr.strip() or "サーバーモードの操作に失敗しました")[:300]


def default_target() -> str:
    try:
        return _run([SYSTEMCTL, "get-default"], 10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _unit_active(unit: str, user: bool) -> bool:
    argv = [SYSTEMCTL] + (["--user"] if user else []) + ["is-active", "--", unit]
    try:
        return _run(argv, 10).stdout.strip() in ("active", "activating")
    except (OSError, subprocess.TimeoutExpired):
        return False


def unit_rows() -> list[dict]:
    rows = []
    for scope, table in (("system", SYSTEM_UNITS), ("user", USER_UNITS)):
        for ident, label, units in table:
            rows.append({"id": ident, "label": label, "scope": scope, "units": list(units),
                         "running": any(_unit_active(u, scope == "user") for u in units)})
    return rows


# ---------------------------------------------------------------- 状態・切り替え

def status() -> dict:
    from app.server_mode import leftovers

    state = read_state()
    unit = display.manager_unit()
    supported = unit is not None or host.has_systemd      # デスクトップだけを終える仕組みが無い OS（Mac）では、画面に出さない
    ready, reason = helper_ready() if unit else (False, "ディスプレイマネージャ（gdm など）が見つかりません" if supported else
                                                 "サーバーモードは Linux の推論 PC 用です")
    linger = display.linger_enabled()
    display_on = display.is_display_on(unit) if unit else False
    enabled = bool(state.get("enabled"))
    return {
        "supported": supported, "enabled": enabled, "since": state.get("since"), "display_on": display_on, "default_target": default_target(),
        "helper_ready": ready, "setup_message": reason, "linger": linger,
        "can_enable": bool(unit and ready and linger and not enabled),
        "can_disable": bool(unit and ready and enabled),
        "blocked_reason": ("" if linger or enabled else
                           "この利用者の systemd がログアウト後に残らない設定のため、デスクトップを止めると AONEXIS も止まります（loginctl enable-linger が要ります）"),
        "warning": WARNING, "idle_minutes": IDLE_MINUTES,
        "units": unit_rows() if supported else [], "dropins": dropins_installed(),
        "ram": ram_snapshot(), "last_switch": state.get("last_switch"),
        "leftovers": leftovers.summary(), "isolated": isolated(),
    }


def set_server_mode(enabled: bool) -> dict:
    """state: ok | skipped | needs_setup | blocked | error"""
    snap = status()
    base = {"enabled": enabled, "at": time.time()}
    if snap["isolated"]:
        return {**base, "state": "skipped", "message": "検証用インスタンスのためサーバーモードは操作しません", "status": snap}
    if not snap["helper_ready"]:
        return {**base, "state": "needs_setup", "message": snap["setup_message"], "status": snap}
    if enabled and not snap["linger"]:
        return {**base, "state": "blocked", "message": snap["blocked_reason"], "status": snap}
    if snap["enabled"] == enabled:
        return {**base, "state": "ok", "message": "すでにその状態です", "status": snap}
    before = ram_snapshot()
    state = read_state()
    if enabled:
        state = apply_idle_policy(state)
        write_dropins()
        ok, message = _call_helper("on")
        reached = ok and _wait_display(False)
        if not reached:
            # 半端に止まったときは戻す（デスクトップも ControlDeck 側も）。
            _call_helper("off")
            _wait_display(True)
            restore_idle_policy(state)
            remove_dropins()
            return {**base, "state": "error", "message": message or "デスクトップを止められませんでした。元の状態へ戻しました", "status": status()}
        state["enabled"], state["since"] = True, time.time()
        stop_user_units()
    else:
        ok, message = _call_helper("off")
        if not ok:
            return {**base, "state": "error", "message": message, "status": status()}
        restore_idle_policy(state)
        remove_dropins()
        state = {k: v for k, v in state.items() if k in ("last_switch",)}
        state["enabled"] = False
    time.sleep(3)           # RAM が戻るのを待ってから測る
    state["last_switch"] = {"enabled": enabled, "at": time.time(), "before": before, "after": ram_snapshot()}
    _write_state(state)
    return {**base, "state": "ok", "message": "", "status": status()}


def _wait_display(want_on: bool, seconds: float = 30.0) -> bool:
    unit = display.manager_unit()
    if not unit:
        return False
    deadline = time.monotonic() + seconds
    while True:
        if display.is_display_on(unit) == want_on:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def reconcile() -> dict:
    """起動のとき: 入が保存されていれば、ControlDeck 側の設定とデスクトップの常駐を入に揃える（冪等）。"""
    state = read_state()
    if not state.get("enabled") or isolated():
        return {"applied": False}
    write_dropins()
    state = apply_idle_policy(state)
    _write_state(state)
    stopped = [] if display.is_display_on(display.manager_unit() or "") else stop_user_units()
    return {"applied": True, "stopped": stopped}
