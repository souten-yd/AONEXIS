#!/usr/bin/env python3
"""AONEXIS の番人（docs/design-one-code.md 3 節）。ゲームをする PC で、いつも動く小さな部品。標準ライブラリだけで、AONEXIS のコードは読み込まない。

- 待ち受けの口を開いて、子の AONEXIS へ渡す（中継はしない）。AONEXIS が落ちている間だけ、同じ口で自分が断る（503・X-Node-Busy）。
- ゲーム・配信が始まったら、AONEXIS とモデルを 2 秒以内に落とす。終わって resume_delay_seconds たったら戻す。
- AONEXIS が落ちた・固まったら起こし直す。10 分に 3 回なら、最後に正常だった版へ 1 度だけ戻す。

  aonexis_guard.py run          常駐（deploy/systemd の ExecStart）
  aonexis_guard.py off | on     手で「使わない」・元に戻す
  aonexis_guard.py status       今の様子
設定は AONEXIS の config.yaml の guard と server を、起動のたびに `python -m app.guarded` に聞く。AONEXIS が壊れていて聞けないときは、前の答えを使う。
"""
from __future__ import annotations

import json
import os
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import detect  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROC = os.environ.get("AONEXIS_GUARD_PROC") or "/proc"                       # 試験だけが、作り物の木に替える
STATE = os.environ.get("AONEXIS_GUARD_STATE") or os.path.expanduser("~/.local/state/aonexis-guard")
POLL_S = 0.5                     # ゲームの見張り
TERM_S = 1.0                     # 明け渡しで、SIGTERM から SIGKILL まで
START_S = 120.0                  # 起動の知らせ（READY=1）を待つ上限
SILENT_S = 30.0                  # 生きている知らせ（WATCHDOG=1）が途切れてよい長さ（control-deck-web.service の WatchdogSec と同じ）
STOP_S = 70.0                    # 常駐を止められたとき、AONEXIS の片付けを待つ上限
GOOD_S = 600.0                   # これだけ続けて動いたら「正常だった版」と覚える
LOOP_S, LOOP_N = 600.0, 3        # この間にこの回数落ちたら、版を戻す
ANSWERS_MAX = 32                 # 同時に断る相手の上限
SAID = {"gaming": "ゲーム中のため使えません", "streaming": "配信中のため使えません", "manual": "手で「使わない」にしてあります", "server_down": "AONEXIS を起こし直しています"}
# 明け渡しで止める物。モデルのサーバーと Add-on の常駐。番人・更新・モデルの共有は止めない
UNITS = ("control-deck-*.service", "cdapp-*.service", "cd-*.service")
KEEP = ("control-deck-web", "control-deck-update-", "control-deck-rollback-", "control-deck-model-share", "control-deck-power-schedule", "control-deck-terminal-automation-")
CGROUP = "/sys/fs/cgroup"
BOXES = "cd-"                    # AONEXIS が起こす podman の箱の名前の始まり


def path(name: str) -> str:
    return os.path.join(STATE, name)


def read_json(name: str) -> dict:
    try:
        with open(path(name), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(name: str, data: dict) -> None:
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(path(name + ".new"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(path(name + ".new"), path(name))


def say(text: str) -> None:
    print(f"番人: {text}", file=sys.stderr, flush=True)


def stamp(at: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def notify(text: str) -> None:
    """自分を起こした systemd へ。"""
    where = os.environ.get("NOTIFY_SOCKET")
    if where:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.sendto(text.encode(), "\0" + where[1:] if where.startswith("@") else where)
        except OSError:
            pass


def tool(*argv: str, timeout: float = 5.0, cwd: str | None = None) -> str | None:
    """外の道具の答え。無い・失敗したら None。検証用（CONTROL_DECK_ISOLATED=1）では、機械全体に効く道具を呼ばない（隣の本番の物を止めない）。"""
    if not shutil.which(argv[0]) or argv[0] in ("systemctl", "podman") and os.environ.get("CONTROL_DECK_ISOLATED") == "1":
        return None
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, cwd=cwd, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


# ---------------------------------------------------------------- AONEXIS の外で動く物（モデル・Add-on・箱・端末）
def units() -> list[str]:
    out = tool("systemctl", "--user", "list-units", "--plain", "--no-legend", "--state=active,activating", *UNITS) or ""
    return [name for name in (line.split()[0] for line in out.splitlines() if line.strip()) if not name.startswith(KEEP)]


def free_the_machine() -> list[str]:
    """モデルと Add-on を止め、端末を凍らせる。1 秒で止まらない物は強く止める。止めた常駐の名前を返す。"""
    names = units()
    boxes = [n for n in (tool("podman", "ps", "--format", "{{.Names}}") or "").split() if n.startswith(BOXES)]
    if names:
        tool("systemctl", "--user", "stop", "--no-block", *names)          # 先に「止める」にするので、強く止めても起き直さない
    if boxes:
        tool("podman", "kill", *boxes)
    end = time.monotonic() + TERM_S
    while names and time.monotonic() < end and set(units()) & set(names):
        time.sleep(0.1)
    if left := [n for n in units() if n in names]:
        tool("systemctl", "--user", "kill", "--signal=KILL", *left)
    terminals("freeze")
    return names


def sweep() -> None:
    """自分の常駐（control-deck-web.service）の中に残ったプロセスを全部止める。AONEXIS が別の組で起こした物も、GPU とメモリを放す。"""
    try:
        with open("/proc/self/cgroup") as f:
            group = f.read().strip().rsplit("::", 1)[-1]
        if not group.endswith("/control-deck-web.service"):                   # 端末から手で起こした番人の周りには、ほかの物がいる
            return
        with open(f"{CGROUP}{group}/cgroup.procs") as f:
            left = [int(pid) for pid in f.read().split()]
    except (OSError, ValueError):
        return
    for pid in left:
        if pid != os.getpid():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def terminals(action: str) -> None:
    """AONEXIS の端末（tmux）を凍らせる・戻す。AONEXIS は端末を systemd-run の scope（run-….scope）で起こす。利用者が自分で開いた端末の scope には触らない。"""
    scopes = set()
    for pid in filter(str.isdigit, os.listdir(PROC) if os.path.isdir(PROC) else []):
        try:
            with open(f"{PROC}/{pid}/comm") as f:
                if not f.read().startswith("tmux: server"):
                    continue
            with open(f"{PROC}/{pid}/cgroup") as f:
                unit = f.read().strip().rsplit("/", 1)[-1]
        except OSError:
            continue
        if unit.startswith("run-") and unit.endswith(".scope"):
            scopes.add(unit)
    for unit in scopes:
        tool("systemctl", "--user", action, unit)


# ---------------------------------------------------------------- 落ちている間の返事
def busy_body(reason: str, since: float, last_yield: dict | None) -> dict:
    """司令塔が読む形（ControlDeckNode の /status・docs/design-power-and-handover.md 4.1 と同じ語）。"""
    return {"error": {"message": SAID[reason], "type": "node_busy", "code": reason, "reason": reason}, "detail": SAID[reason],
            "busy": True, "reason": reason, "since": stamp(since), "in_use": [SAID[reason]] if reason in ("gaming", "streaming") else [], "last_yield": last_yield}


def refuse(conn: socket.socket, body: dict) -> None:
    """1 つの要求を読み、断って閉じる。様子を聞く口（/status）だけは 200 で答える。"""
    try:
        with conn:
            conn.settimeout(2.0)
            got = b""
            while b"\r\n\r\n" not in got and len(got) < 65536:
                piece = conn.recv(16384)
                if not piece:
                    return
                got += piece
            where = got.split(b" ", 2)[1].split(b"?")[0] if got.count(b" ") >= 2 else b""
            ok = where.endswith(b"/status")
            raw = json.dumps(body, ensure_ascii=False).encode()
            conn.sendall((f"HTTP/1.1 {'200 OK' if ok else '503 Service Unavailable'}\r\nContent-Type: application/json\r\nContent-Length: {len(raw)}\r\n"
                          f"X-Node-Busy: {body['reason']}\r\nRetry-After: 30\r\nConnection: close\r\n\r\n").encode() + (b"" if got.startswith(b"HEAD ") else raw))
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(0.5)                     # 読み残した本文があるまま閉じると、相手は返事を読む前に切られる
            end = time.monotonic() + 2
            while time.monotonic() < end and conn.recv(65536):
                pass
    except (OSError, IndexError):
        pass


class Guard:
    def __init__(self, settings: dict, watch: detect.Watch | None = None) -> None:
        self.command, self.cwd = settings["command"], settings["cwd"]
        self.check = settings.get("check")                                   # 起こす前の検査（control-deck-web.service の ExecStartPre と同じ物）
        self.delay = float(settings.get("resume_delay_seconds", 120))
        self.watch = watch or detect.Watch(settings, PROC)
        family = socket.AF_INET6 if ":" in settings["host"] else socket.AF_INET
        self.door = socket.create_server((settings["host"], settings["port"]), family=family, backlog=128)
        self.door.setblocking(False)
        self.box = tempfile.mkdtemp(prefix="aonexis-guard-")                  # 子からの知らせ（READY・WATCHDOG）を受ける所。道の長さに上限があるので短い所
        self.ear = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.ear.bind(self.box + "/n")
        self.ear.setblocking(False)
        self.child: subprocess.Popen | None = None
        self.ready = False
        self.heard = self.born = 0.0
        self.good = False
        self.reason, self.since = "", time.time()                             # 落としている理由（空 = 動かす）
        self.seen_at = -1e9                                                   # 最後にゲームが見えた時刻
        self.crashes: list[float] = []
        self.retry_at = 0.0
        self.last_yield: dict | None = read_json("state.json").get("last_yield")
        self.stopped: list[str] = read_json("state.json").get("stopped") or []
        self.stopping = False
        self.answers = threading.BoundedSemaphore(ANSWERS_MAX)

    # ---- 子
    def start(self) -> None:
        if self.check and tool(*self.check, timeout=60, cwd=self.cwd) is None:
            say("起動の前の検査に失敗しました: " + " ".join(self.check[-3:]))
            return self.crashed()
        write_json("down.json", {"hold": read_json("bad.json").get("commit", "")})        # 戻した版は、自動の更新が入れ直さないようにする
        env = {**os.environ, "NOTIFY_SOCKET": self.box + "/n", "WATCHDOG_USEC": str(int(SILENT_S * 1e6)), "AONEXIS_GUARD_FD": str(self.door.fileno()), "AONEXIS_GUARD_DOWN": path("down.json")}
        env.pop("WATCHDOG_PID", None)
        self.child = subprocess.Popen(self.command, cwd=self.cwd, env=env, pass_fds=(self.door.fileno(),), start_new_session=True)
        self.ready, self.good, self.born = False, False, time.monotonic()
        self.heard = self.born
        self.save()

    def signal_child(self, number: int) -> None:
        if self.child is not None:
            try:
                os.killpg(self.child.pid, number)
            except OSError:
                pass

    def bury(self) -> None:
        """子と、子が起こして残した物を全部止める。"""
        self.signal_child(signal.SIGKILL)
        self.child.wait()
        self.child = None
        sweep()

    def crashed(self) -> None:
        now = time.monotonic()
        self.crashes = [t for t in self.crashes if now - t < LOOP_S] + [now]
        n = len(self.crashes)
        self.since = time.time()
        if n >= LOOP_N and self.meanwhile(go_back):
            self.crashes, n = [], 1
        self.retry_at = time.monotonic() + min(3.0 * 2 ** (n - 1), 60.0)

    def meanwhile(self, work):
        """時間のかかる仕事を別の thread でする。その間も、断りの返事と「生きている」の知らせを続ける。"""
        out: list = []
        helper = threading.Thread(target=lambda: out.append(work()), daemon=True)
        helper.start()
        while helper.is_alive() and not self.stopping:
            notify("WATCHDOG=1")
            self.answer(0.05)
        return out[0] if out else None

    # ---- 明け渡し
    def give_way(self, reason: str) -> None:
        """AONEXIS に理由を渡して落とし、同時にモデルなどを止める。AONEXIS は、走っている流れを「ゲーム中」と言って閉じる（app/guarded.py）。"""
        began, running = time.monotonic(), self.child is not None
        self.reason, self.since = reason, time.time()
        write_json("down.json", {"reason": reason})
        freed: list[str] = []
        helper = threading.Thread(target=lambda: freed.extend(free_the_machine()), daemon=True)
        helper.start()
        killed = False
        if self.child is not None:
            self.signal_child(signal.SIGTERM)
            try:
                self.child.wait(TERM_S)
            except subprocess.TimeoutExpired:
                killed = True
            self.bury()
        gone = time.monotonic() - began
        self.meanwhile(helper.join)                                           # モデルを待つ間も、頼みには答える
        took = time.monotonic() - began
        self.stopped = sorted({*self.stopped, *freed})
        if running or freed:
            self.last_yield = {"at": stamp(self.since), "seconds": round(took, 2), "killed": killed}
        say(f"{SAID[reason]}。AONEXIS を {gone:.2f} 秒、全部を {took:.2f} 秒で落としました{'（強く止めた）' if killed else ''}。止めた常駐: {'・'.join(freed) or 'なし'}")
        self.save()

    def come_back(self) -> None:
        say("AONEXIS を戻します")
        self.reason = ""
        terminals("thaw")
        # モデルは頼まれてから読む。止めた Add-on だけ起こす
        if apps := [n for n in self.stopped if n.startswith("cdapp-") and not n.startswith("cdapp-llama")]:
            tool("systemctl", "--user", "start", "--no-block", *apps)
        self.stopped, self.crashes, self.retry_at = [], [], 0.0
        self.start()

    def save(self) -> None:
        write_json("state.json", {"reason": self.reason, "since": stamp(self.since), "last_yield": self.last_yield, "stopped": self.stopped, "child": self.child.pid if self.child else 0})

    # ---- 1 回分
    def step(self) -> None:
        now = time.monotonic()
        seen = self.watch.look(now)
        if seen:
            self.seen_at = now
        playing = seen or (self.reason if self.reason in ("gaming", "streaming") and now - self.seen_at < self.delay else "")
        want = playing or ("manual" if os.path.exists(path("off")) else "")
        if want and not self.reason:
            self.give_way(want)
        elif self.reason and not want:
            self.come_back()
        elif want != self.reason:                                             # 手で止めた後にゲームを始めた、など。言うことだけ変える
            self.reason, self.since = want, time.time()
            self.save()
        if self.reason:
            return
        if self.child is None:
            if now >= self.retry_at:
                self.come_back() if self.stopped else self.start()            # 番人が落ちている間にゲームが終わっていたら、止めた Add-on も戻す
            return
        code = self.child.poll()
        if code is not None:
            say(f"AONEXIS が落ちました（{code}）。起こし直します")
            self.bury()
            self.crashed()
        elif now - self.heard > (SILENT_S if self.ready else START_S):
            say("AONEXIS が応えません。止めて起こし直します")
            self.signal_child(signal.SIGABRT)                                 # 固まった所の記録を残させる（systemd の WatchdogSec と同じ）
            try:
                self.child.wait(3)
            except subprocess.TimeoutExpired:
                pass
            self.bury()
            self.crashed()
        elif self.ready and not self.good and now - self.born >= GOOD_S:
            self.good = True
            if head := tool("git", "-C", REPO, "rev-parse", "HEAD"):
                write_json("good.json", {"commit": head.strip()})

    def listen(self) -> None:
        """子からの知らせ。"""
        while True:
            try:
                said = self.ear.recv(4096)
            except OSError:
                return
            self.heard = time.monotonic()
            if b"READY=1" in said and not self.ready:
                self.ready = True
                say(f"AONEXIS が動きました（{self.heard - self.born:.2f} 秒）")

    def answer(self, wait: float) -> None:
        """wait 秒のあいだ、AONEXIS が居なければ断りの返事をする。居る間は口に触らない（AONEXIS が受ける）。"""
        end = time.monotonic() + wait
        with selectors.DefaultSelector() as ready:
            ready.register(self.ear, selectors.EVENT_READ)
            if self.child is None:
                ready.register(self.door, selectors.EVENT_READ)
            while (left := end - time.monotonic()) > 0 and not self.stopping:
                for key, _ in ready.select(left):
                    if key.fileobj is self.ear:
                        self.listen()
                    else:
                        self.take()

    def take(self) -> None:
        try:
            conn, _ = self.door.accept()
        except OSError:
            return
        if not self.answers.acquire(blocking=False):
            conn.close()
            return
        body = busy_body(self.reason or "server_down", self.since, self.last_yield)

        def run() -> None:
            try:
                refuse(conn, body)
            finally:
                self.answers.release()

        threading.Thread(target=run, daemon=True).start()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "stopping", True))
        notify("READY=1")
        try:
            while not self.stopping:
                self.step()
                notify("WATCHDOG=1")
                self.answer(POLL_S)
        finally:
            notify("STOPPING=1")
            self.close()

    def close(self) -> None:
        """常駐が止められた。AONEXIS に、いつもどおり片付けてから終わらせる。"""
        if self.child is not None:
            self.signal_child(signal.SIGTERM)
            end = time.monotonic() + STOP_S
            while self.child.poll() is None and time.monotonic() < end:
                notify("WATCHDOG=1")
                time.sleep(0.05)
            self.signal_child(signal.SIGKILL)
            self.child.wait()
        if self.reason:                                                       # 凍った端末を残さない
            terminals("thaw")
        self.door.close()
        self.ear.close()
        shutil.rmtree(self.box, ignore_errors=True)


def go_back() -> bool:
    """最後に正常だった版へ戻す。手で変えた所がある・DB の形が違う版なら戻さない（人が決める）。戻した版は bad.json に書く。"""
    good, git = read_json("good.json").get("commit", ""), ("git", "-C", REPO)
    head = (tool(*git, "rev-parse", "HEAD") or "").strip()
    if not good or not head or good == head:
        return False
    if (tool("systemctl", "--user", "list-units", "--plain", "--no-legend", "--state=active,activating", "control-deck-update-*", "control-deck-rollback-*") or "").strip():
        return False                                                          # 更新の途中。壊れていれば、更新の側が元へ戻す
    if tool(*git, "diff", "--quiet", "HEAD") is None or tool(*git, "diff", "--quiet", good, head, "--", "backend/alembic/versions") is None:
        say("前の版へは自動で戻しません（手で変えた所があるか、DB の形が変わっています）")
        return False
    say(f"続けて落ちるので、正常だった版（{good[:12]}）へ戻します")
    write_json("bad.json", {"commit": head, "at": stamp()})
    if tool(*git, "reset", "--hard", good, timeout=60) is None:
        return False
    tool(os.path.join(REPO, "deck.sh"), "update-prepare", timeout=1800, cwd=REPO)
    return True


def settings() -> dict:
    python = os.path.join(REPO, ".venv", "bin", "python")
    python = python if os.path.exists(python) else sys.executable
    out = tool(python, "-m", "app.guarded", timeout=60, cwd=os.path.join(REPO, "backend"))
    if out:
        found = json.loads(out)
        write_json("settings.json", found)
        return found
    if found := read_json("settings.json"):
        say("AONEXIS から設定を読めません。前の設定で動きます")
        return found
    raise SystemExit("番人: AONEXIS から設定を読めません（前の設定もありません）")


def main(argv: list[str]) -> int:
    what = argv[0] if len(argv) == 1 else ""
    if what == "run":
        Guard(settings()).run()
    elif what == "off":
        write_json("off", {})
    elif what == "on":
        if os.path.exists(path("off")):
            os.unlink(path("off"))
    elif what == "status":
        now = read_json("state.json")
        print(json.dumps({"reason": now.get("reason", ""), "since": now.get("since"), "off": os.path.exists(path("off")), "last_yield": now.get("last_yield"),
                          "bad_version": read_json("bad.json") or None}, ensure_ascii=False, indent=2))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
