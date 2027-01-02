"""画面表示（ディスプレイマネージャ＝gdm など）の入・切と、いまの RAM・VRAM の使用。

2026-11-30 利用者「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるようにして」。

方式（比較は docs/design-display-power.md）: ディスプレイマネージャの unit だけを止める・起こす（`systemctl stop|start gdm`）。
- 切: ログインしているデスクトップのセッションと gdm が終わり、gnome-shell などの RAM が戻る。
  ControlDeck・SSH・Tailscale・podman・GPU のランタイムは別の unit（利用者の systemd。linger 有効）なので止まらない。
- 入: gdm が起き、自動ログインが有効ならデスクトップが戻る（無効ならログイン画面が出る）。
- 再起動すれば既定のまま（graphical.target）表示が戻る。set-default は使わない（戻せなくなる）。
- root が要るので、特権補助（helper）の `display on|off` だけを sudoers で許す。unit は補助の中の許可リストで固定。
  補助が古い・sudoers が未設定のときは「一度だけの設定が要ります」を返し、入・切は押せない。
- 画面を操作する前に、ControlDeck が落ちない（linger が有効）ことを確かめる。切った後は状態を確かめ、
  切れなかったら（半端に止まったら）自動で戻す。
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from app.config import isolated
from app.platforms import host

HELPER_PATH = Path("/usr/local/libexec/control-deck-hw-helper")
SUDO_PATH = Path("/usr/bin/sudo")
SYSTEMCTL = "/usr/bin/systemctl"
LOGINCTL = "/usr/bin/loginctl"
DISPLAY_MANAGER_UNITS = ("gdm.service", "gdm3.service", "lightdm.service", "sddm.service")
SETUP_MESSAGE = "一度だけの設定が要ります（この PC のターミナルで ./deck.sh service を 1 回実行）"
# 表示まわりの常駐（comm の先頭）。RAM の概算に使う。ControlDeck 本体や runtime は含めない。
_DISPLAY_COMM_PREFIXES = (
    "gdm", "gnome-shell", "gnome-session", "gnome-keyring", "gnome-software", "mutter", "Xwayland", "ibus", "evolution",
    "tracker", "gvfs", "xdg-desktop", "xdg-document", "xdg-permission", "gsd-", "at-spi", "snapd-desktop", "thunar",
    "update-notifier", "gjs", "goa-", "ubuntu-", "nautilus", "gnome-",
)
_PROC = Path("/proc")
_DRM = Path("/sys/class/drm")


def _run(argv: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)


def manager_unit() -> str | None:
    """この機械のディスプレイマネージャ。OS が決めている 1 つ（display-manager.service の本名）が、許可リストにあるときだけ。
    1 つずつ探すと、別名（Ubuntu の gdm3）や、入っているだけで使っていない物（lightdm）まで数える。"""
    try:
        out = _run([SYSTEMCTL, "show", "-p", "LoadState", "-p", "Id", "--", "display-manager.service"], 10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    said = set(out.stdout.split()) if out.returncode == 0 else set()
    return next((unit for unit in DISPLAY_MANAGER_UNITS if {"LoadState=loaded", f"Id={unit}"} <= said), None)


def is_display_on(unit: str) -> bool:
    try:
        return _run([SYSTEMCTL, "is-active", "--", unit], 10).stdout.strip() in ("active", "activating")
    except (OSError, subprocess.TimeoutExpired):
        return False


def linger_enabled() -> bool:
    """利用者の systemd が、ログアウト後も残る設定か（切ったとき ControlDeck を巻き込まない前提）。"""
    try:
        out = _run([LOGINCTL, "show-user", str(os.getuid()), "-p", "Linger", "--value"], 10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and out.stdout.strip() == "yes"


def helper_ready() -> tuple[bool, str]:
    """補助と sudoers の「display on/off」が入っているか（パスワードなしで許されるか）。実行はしない。"""
    try:
        if HELPER_PATH.is_symlink() or not HELPER_PATH.is_file():
            return False, SETUP_MESSAGE
        if not SUDO_PATH.is_file() or SUDO_PATH.is_symlink():
            return False, "固定 sudo を利用できません"
        for action in ("on", "off"):
            out = _run([str(SUDO_PATH), "-n", "-l", str(HELPER_PATH), "display", action], 10)
            if out.returncode != 0:
                return False, SETUP_MESSAGE
    except (OSError, subprocess.TimeoutExpired):
        return False, SETUP_MESSAGE
    return True, ""


def display_memory() -> dict:
    """表示まわりのプロセスの RAM（MB）の概算。共有分を重ねないよう PSS、読めなければ RSS。"""
    total_kib, names = 0, set()
    try:
        entries = list(_PROC.iterdir())
    except OSError:
        return {"mb": None, "processes": 0}
    count = 0
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        if not comm.startswith(_DISPLAY_COMM_PREFIXES):
            continue
        kib = None
        for name, key in (("smaps_rollup", "Pss:"), ("status", "VmRSS:")):
            try:
                for line in (entry / name).read_text().splitlines():
                    if line.startswith(key):
                        kib = int(line.split()[1])
                        break
            except (OSError, ValueError):
                continue
            if kib is not None:
                break
        if kib is not None:
            total_kib += kib
            count += 1
            names.add(comm)
    return {"mb": round(total_kib / 1024), "processes": count}


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def vram() -> list[dict]:
    rows = []
    try:
        cards = sorted(p for p in _DRM.iterdir() if p.name.startswith("card") and p.name[4:].isdigit())
    except OSError:
        return rows
    for card in cards:
        device = card / "device"
        used, total = _read_int(device / "mem_info_vram_used"), _read_int(device / "mem_info_vram_total")
        if used is None or total is None:
            continue
        rows.append({
            "card": card.name, "used_mb": round(used / 2**20), "total_mb": round(total / 2**20),
            # boot_vga=1 は起動時の画面を出す GPU（内蔵 GPU のことが多い）。デスクトップの描画はここで行われる。
            "boot_display": _read_int(device / "boot_vga") == 1,
        })
    return rows


def ram() -> dict:
    mem = host.memory()
    return {"total_mb": round(mem.total / 1024 ** 2) if mem else 0,
            "available_mb": round(mem.available / 1024 ** 2) if mem else 0}


def _screen_status() -> dict:
    """デスクトップを終える仕組みが無い OS（Mac）。画面だけを消す・点ける（アプリは止めない。RAM は空かない）。"""
    on = host.screen_on() is not False
    return {"screen_only": True, "unit": None, "on": on, "ram": ram(), "display_ram": {"mb": None, "processes": 0}, "vram": [],
            "helper_ready": True, "setup_message": "", "linger": True, "can_turn_off": on, "can_turn_on": not on,
            "off_blocked_reason": "", "isolated": isolated()}


def _set_screen(enabled: bool, base: dict) -> dict:
    ok, reason = host.set_screen(enabled)
    deadline = time.monotonic() + 5
    while ok and host.screen_on() is (not enabled) and time.monotonic() < deadline:
        time.sleep(0.5)
    return {**base, "state": "ok" if ok else "error", "message": "" if ok else f"画面を切り替えられませんでした: {reason}"[:300],
            "status": _screen_status()}


def status() -> dict:
    unit = manager_unit()
    if unit is None and not host.has_systemd:
        return _screen_status()
    ready, reason = helper_ready() if unit else (False, "ディスプレイマネージャ（gdm など）が見つかりません")
    linger = linger_enabled()
    on = is_display_on(unit) if unit else False
    return {
        "unit": unit, "on": on, "ram": ram(), "display_ram": display_memory(), "vram": vram(),
        "helper_ready": ready, "setup_message": reason,
        "linger": linger,
        # 切るのは、補助が使え、ControlDeck が巻き込まれない（linger）ときだけ。入れるのは補助が使えれば常に。
        "can_turn_off": bool(unit and ready and linger and on),
        "can_turn_on": bool(unit and ready and not on),
        "off_blocked_reason": ("" if not unit or not on or linger else
                               "この利用者の systemd がログアウト後に残らない設定のため、切ると AONEXIS も止まります（loginctl enable-linger が要ります）"),
        "isolated": isolated(),
    }


def _call_helper(action: str) -> tuple[bool, str]:
    try:
        out = _run([str(SUDO_PATH), "-n", str(HELPER_PATH), "display", action], 90)
    except (OSError, subprocess.TimeoutExpired):
        return False, "特権補助を実行できません"
    if out.returncode == 0:
        return True, ""
    return False, (out.stderr.strip() or "画面表示の操作に失敗しました")[:300]


def _wait(unit: str, want_on: bool, seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if is_display_on(unit) == want_on:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def set_display(enabled: bool) -> dict:
    """画面表示を入・切し、結果の状態を確かめて返す。state: ok | needs_setup | blocked | error | skipped"""
    snap = status()
    base = {"enabled": enabled, "at": time.time()}
    if snap["isolated"]:
        return {**base, "state": "skipped", "message": "検証用インスタンスのため画面表示は操作しません", "status": snap}
    if snap.get("screen_only"):
        return _set_screen(enabled, base)
    if not snap["unit"]:
        return {**base, "state": "error", "message": snap["setup_message"], "status": snap}
    if not snap["helper_ready"]:
        return {**base, "state": "needs_setup", "message": snap["setup_message"], "status": snap}
    if not enabled and not snap["linger"]:
        return {**base, "state": "blocked", "message": snap["off_blocked_reason"], "status": snap}
    if snap["on"] == enabled:
        return {**base, "state": "ok", "message": "すでにその状態です", "status": snap}
    ok, message = _call_helper("on" if enabled else "off")
    reached = ok and _wait(snap["unit"], enabled)
    if not reached and not enabled:
        # 切りきれずに半端に止まったときは、戻す（画面が戻らない状態を残さない）。
        _call_helper("on")
        _wait(snap["unit"], True)
        message = message or "画面表示を切れませんでした。元の状態（入）へ戻しました"
    state = "ok" if reached else "error"
    return {**base, "state": state, "message": "" if reached else (message or "状態を確かめられませんでした"), "status": status()}
