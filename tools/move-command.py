"""司令塔を、いまの機械（元）から別の機械（先）へ移す台本。手順と理由は docs/PLAN-mac-command-server.md。

    python tools/move-command.py <段> --config <設定の JSON>          既定は試し（読むだけ。何をするかを並べる）
    python tools/move-command.py <段> --config <設定の JSON> --run    本当に行う

段:
  status   2 台の版・役・写し・データの新しさを並べる（いつも読むだけ）
  pair     元が先へ「控えになってほしい」と頼み、同じ番号なら先で許可する（この後、先の予定・ニュース・通知は止まる）
  copy     元 → 先へ写す。元は止めない。何度でも流せる
  switch   最後の差分 → 元を止める → 写し漏れが無いか確かめる → 先が表になる → 件数を比べる → 元を控えとして起こす
  mirror   向きを逆にする（先 → 元）。ここから先は back では戻らない。数日使ってから行う
  back     いまの段から戻す。switch の前は元を起こして控えをやめる。switch の後は、先で書いた物も持って元へ戻す
  alone    先が壊れて back で戻せないとき。元を、いまのデータのまま表にする（先で書いた物は持ってこない）。
           先に届けば、先に控えにする。届かなければ、先が止まっているのを人が確かめるまで進まない

写し・入れ替え・戻しは、控えと交代の仕組み（backend/app/standby）の口を呼ぶだけで、この台本は中身を運ばない。
設定（0600 で、リポジトリの外に置く）:
  {"from_url": "https://…", "to_url": "http://127.0.0.1:…", "node": "<元の一覧にある、先の機械の番号>",
   "from_shell": ["ssh", "…"], "from_data": "/…/data", "to_data": "/…/data",
   "from_stop": "systemctl --user stop …", "from_start": "systemctl --user start …"}
  to_restart は、先が自分で起動し直せない（常駐していない）ときだけ書く命令。
ログインは、流すたびに端末で聞く。値はどこにも書かない。標準ライブラリだけで動く。
"""
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import shlex
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# どちらの機械でも同じ物を動かして、件数を比べる（読むだけ）。since より後に書かれた物の数も数える
COUNT = r'''
import json, os, sqlite3, sys
root, since = sys.argv[1], sys.argv[2]
def ask(path, sql, *values):
    path = os.path.join(root, path)
    if not os.path.exists(path): return None
    wal = path + "-wal"                        # 書きかけが無ければ、変わらない物として開く（横に -wal・-shm を作らない）
    still = not os.path.exists(wal) or not os.path.getsize(wal)
    db = sqlite3.connect("file:%s?mode=ro%s" % (path, "&immutable=1" if still else ""), uri=True, timeout=30)
    try: return db.execute(sql, values).fetchone()[0]
    finally: db.close()
main = "control-deck.db"
rows = {name: ask(main, "SELECT count(*) FROM " + name) for name in ("users", "conversations", "chat_messages", "chat_references", "workflows", "companion_devices")}
for name in ("general", "patents", "standards", "news"):
    rows["knowledge/" + name] = ask("knowledge/%s.sqlite3" % name, "SELECT count(*) FROM documents")
late = {name: ask(main, "SELECT count(*) FROM %s WHERE updated_at > ?" % name, since) for name in ("conversations", "chat_messages", "workflows")} if since else {}
print(json.dumps({"rows": rows, "late": late}))
'''
BUSY_WAIT = 30 * 60


class Stop(SystemExit):
    """先へ進めない理由。"""

    def __init__(self, reason: str, code: str = "") -> None:
        super().__init__(f"止めました: {reason}")
        self.reason, self.code = reason, code


def say(message: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


class Deck:
    """1 台の AONEXIS の管理者の口。"""

    def __init__(self, label: str, url: str) -> None:
        self.label, self.url = label, url.rstrip("/") + "/api/v1"
        self._name, self._password = "", ""
        self._open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), urllib.request.ProxyHandler({}))

    def call(self, method: str, path: str, body: Any = None, *, timeout: float = 120) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, {"X-Requested-With": "ControlDeck", "Content-Type": "application/json"}, method=method)
        try:
            with self._open.open(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read()).get("detail")
            except ValueError:
                detail = None
            reason = detail.get("message") if isinstance(detail, dict) else detail if isinstance(detail, str) else f"HTTP {error.code}"
            raise Stop(f"{self.label}: {reason}", str(detail.get("code") or "") if isinstance(detail, dict) else reason) from None
        except (urllib.error.URLError, OSError) as error:
            raise Stop(f"{self.label} につながりません（{type(error).__name__}）") from None
        return json.loads(raw) if raw else None

    def login(self, name: str, password: str) -> None:
        self._name, self._password = name, password
        self._login()

    def like(self, other: "Deck") -> None:
        """入れ替えの後は、利用者も元の機械の物になる。前のログインが切れていたら、同じ名前とパスワードで入り直す。"""
        self._name, self._password = other._name, other._password
        try:
            self.standby()
        except Stop:
            self._login()

    def _login(self) -> None:
        body = {"username": self._name, "password": self._password}
        try:
            self.call("POST", "/auth/login", body)
        except Stop as stop:
            if stop.code != "two_factor_required":
                raise
            for left in (2, 1, 0):                          # 切り替えの途中でも聞く。打ち間違いで、元を止めたまま終わらせない
                try:
                    return self.call("POST", "/auth/login", {**body, "totp_code": getpass.getpass(f"{self.label} の 6 桁の番号: ").strip()})
                except Stop as wrong:
                    if not left or "認証コード" not in wrong.reason:
                        raise
                    say(f"番号が違います。あと {left} 回")

    def alive(self) -> bool:
        try:
            with self._open.open(self.url + "/health", timeout=3):
                return True
        except OSError:
            return False

    def standby(self) -> dict[str, Any]:
        return self.call("GET", "/standby")


class Move:
    def __init__(self, config: dict[str, Any], run: bool) -> None:
        missing = [name for name in ("from_url", "to_url", "node", "from_shell", "from_data", "to_data", "from_stop", "from_start") if not config.get(name)]
        if missing:
            raise Stop(f"設定に足りない項目: {', '.join(missing)}")
        self.config, self.run = config, run
        self.old, self.new = Deck("元の機械", config["from_url"]), Deck("先の機械", config["to_url"])

    # ---- 道具
    def shell(self, command: str, stdin: str = "") -> str:
        done = subprocess.run([*self.config["from_shell"], command], input=stdin, capture_output=True, text=True, timeout=600)
        if done.returncode:
            raise Stop(f"元の機械の命令が失敗しました（{done.returncode}）: {done.stderr.strip()[-300:]}")
        return done.stdout

    def do(self, what: str) -> bool:
        """--run のときだけ True。試しでは、する事を並べるだけ。"""
        say(what if self.run else f"（試し）{what}")
        return self.run

    def login(self, *decks: Deck) -> None:
        for deck in decks:
            deck.login(input(f"{deck.label} の利用者名: "), getpass.getpass(f"{deck.label} のパスワード: "))

    def rows(self, old: bool, since: float | None = None) -> dict[str, Any]:
        mark = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if since else ""
        if old:
            return json.loads(self.shell(f"python3 - {shlex.quote(self.config['from_data'])} {shlex.quote(mark)}", COUNT))
        done = subprocess.run([sys.executable, "-I", "-", self.config["to_data"], mark], input=COUNT, capture_output=True, text=True, timeout=600)
        if done.returncode:
            raise Stop(f"先の機械のデータを数えられません: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout)

    def wait(self, what: str, probe: Any, limit: float) -> Any:
        until = time.monotonic() + limit
        while time.monotonic() < until:
            if (found := probe()) is not None:
                return found
            time.sleep(1)
        raise Stop(f"{what}（{limit:.0f} 秒待ちました）")

    def up(self, deck: Deck, limit: float = 180) -> None:
        self.wait(f"{deck.label} が起きません", lambda: True if deck.alive() else None, limit)

    # ---- 段
    def look(self) -> tuple[dict[str, Any], dict[str, Any]]:
        old, new = self.old.standby(), self.new.standby()
        for deck, state in ((self.old, old), (self.new, new)):
            say(f"{deck.label}: 版 {state['version']}・{'表' if state['role'] == 'active' else '控え'}（番号 {state['epoch']}）{'・' + state['problem'] if state['problem'] else ''}")
        if (last := old["commander"]["last_copy"]) and old["role"] == "active":
            say(f"最後の写し: {(time.time() - last['made_at']) / 60:.0f} 分前・{last['bytes'] / 1e9:.2f} GB")
        return old, new

    def status(self) -> None:
        self.look()
        for deck, old in ((self.old, True), (self.new, False)):
            say(f"{deck.label} の件数: {json.dumps(self.rows(old)['rows'], ensure_ascii=False)}")

    def pair(self) -> None:
        old, new = self.look()
        self._same(old, new)
        if new["standby"]["permit"]:
            return say("もう許可されています")
        if old["role"] != "active" or new["role"] != "active":
            raise Stop("2 台とも、まだ控えを決めていない状態で始めてください")
        if not self.do("元の機械から頼み、番号が同じなら先の機械で許可する。先の機械の予定・ニュース・通知は、ここから止まる"):
            return
        code = self.old.call("POST", "/standby/request", {"node": self.config["node"]})["commander"]["peer"]["code"]
        ask = next((row for row in self.new.standby()["standby"]["requests"] if row["code"] == code), None)
        if ask is None:
            raise Stop("先の機械に、同じ番号の頼みがありません。設定の node（先の機械の番号）を確かめてください")
        self.new.call("POST", f"/standby/requests/{ask['id']}/approve")
        self.old.call("POST", "/standby/look")
        say("先の機械が控えになりました。先の機械のデータは、まだ元のままです")

    def _same(self, old: dict[str, Any], new: dict[str, Any]) -> None:
        if (old["version"], old["schema"]) != (new["version"], new["schema"]):
            raise Stop("2 台の版が違います。同じ版に更新してから始めてください")
        for name, state in (("元の機械", old), ("先の機械", new)):
            if state["problem"]:
                raise Stop(f"{name}: {state['problem']}")

    def copy(self) -> None:
        old, new = self.look()
        self._same(old, new)
        if not self.do("元 → 先へ、変わった分だけ写す（元は動いたまま）"):
            return
        self._copy()

    def _copy(self) -> dict[str, Any]:
        before, started = (self.old.standby()["commander"]["last_copy"] or {}).get("at", 0), time.monotonic()
        self.old.call("POST", "/standby/copy")
        shown = ""

        def done() -> dict[str, Any] | None:
            nonlocal shown
            now = self.old.standby()["commander"]
            if (now["last_copy"] or {}).get("at", 0) > before:
                return now["last_copy"]
            if now["work"].get("state") == "failed":
                raise Stop(now["work"]["message"])
            if (message := now["work"].get("message", "").split("（")[0]) != shown:
                shown = message
                say(f"  {message}")
            return None

        last = self.wait("写しが終わりません", done, BUSY_WAIT)
        say(f"写しました: 全部 {last['bytes'] / 1e9:.2f} GB・送った分 {last['sent'] / 1e6:.0f} MB・{time.monotonic() - started:.0f} 秒")
        return last

    def switch(self) -> None:
        old, new = self.look()
        self._same(old, new)
        if old["role"] != "active" or new["role"] != "standby":
            raise Stop("先に pair と copy を済ませてください（元が表、先が控えのときだけ移せます）")
        if not self.run:
            for step in ("最後の差分を写す（元は動いたまま）", f"元を止める: {self.config['from_stop']}", "写した後に書かれた会話・Workflow が無いか数える。あれば元を起こして写し直す",
                         "先の機械を表にする（写しへ入れ替えて起動し直す。いまの先のデータは standby/kept に残る）", "件数を元と比べる", f"元を控えとして起こす: {self.config['from_start']}"):
                self.do(step)
            return
        for _ in range(3):
            last = self._copy()
            say("元の機械を止めます")
            began = time.monotonic()
            self.shell(self.config["from_stop"])
            late = {name: count for name, count in self.rows(True, last["made_at"])["late"].items() if count}
            if not late:
                break
            say(f"写した後に書かれた物があります: {late}。元を起こして写し直します")
            self._start_old()
        else:
            raise Stop("書き込みが続いています。元の機械は動いたままです。使うのをやめてから、もう一度流してください")
        want = self.rows(True)["rows"]
        try:
            self._take_over(last["id"])
            got = self.rows(False)["rows"]
            if wrong := {name: (count, got[name]) for name, count in want.items() if got[name] != count}:
                raise Stop(f"件数が合いません（元, 先）: {wrong}")
        except (Stop, KeyboardInterrupt):
            say("途中で止まりました。元の機械は止めたままです（2 台が同時に表にならないように）。元へ戻すには back を流してください")
            raise
        say(f"先の機械が表になりました。止まっていたのは {time.monotonic() - began:.0f} 秒です")
        self._start_old()
        try:
            self.wait("元の機械が控えになりません", lambda: True if self.old.standby()["role"] == "standby" else None, 120)
        except Stop:
            self.shell(self.config["from_stop"])
            say("2 台が同時に表にならないように、元の機械をまた止めました。元から先への道を確かめてから、起こしてください")
            raise
        say("元の機械は控えになりました。元のデータは、そのまま残っています")

    def _start_old(self) -> None:
        self.shell(self.config["from_start"])
        self.up(self.old)
        self.old.like(self.old)

    def _take_over(self, copy_id: str) -> None:
        epoch = self.new.standby()["epoch"]
        self.new.call("POST", "/standby/takeover", {"copy_id": copy_id})
        say("先の機械が、写しを確かめて入れ替えています")
        self._restarted(self.new, "standby", "to_restart", self.old)
        state = self.new.standby()
        if state["role"] != "active" or state["epoch"] <= epoch:
            raise Stop(f"先の機械は表になっていません（{state['last_swap'].get('reason') or state['role']}）")

    def _restarted(self, deck: Deck, side: str, restart: str, users: Deck) -> None:
        """支度が終わり、起動し直した後まで待つ。"""
        def ready() -> str | None:
            if not deck.alive():
                return "restarting"
            try:
                state = deck.standby()
            except Stop:                                    # 起動し直した後は、前のログインが使えない
                return "restarted"
            work = state["standby"]["work"] if side == "standby" else state["commander"]["back"]
            if work.get("state") == "failed":
                raise Stop(work["message"])
            return "restart" if work.get("state") == "restart" else None

        if self.wait("入れ替えの支度が終わりません", ready, BUSY_WAIT) == "restart":
            if not self.config.get(restart):
                raise Stop(f"{deck.label} は自分で起動し直せません。起動し直してから status で確かめてください")
            subprocess.run(shlex.split(self.config[restart]), check=True, timeout=300)
        time.sleep(3)
        self.up(deck)
        deck.like(users)

    def mirror(self) -> None:
        old, new = self.look()
        if new["role"] != "active" or old["role"] != "standby":
            raise Stop("先の機械が表、元の機械が控えになってから流してください")
        if not self.config.get("back_node"):
            raise Stop("設定に back_node（先の一覧にある、元の機械の番号）がありません。先の機械の「別の機械」に、元の機械を登録してください")
        if not self.do("先の機械で前の許可を消し、元の機械を控えにして、先 → 元へ写す。この後は back で戻せない"):
            return
        if permit := new["standby"]["permit"]:
            self.new.call("DELETE", f"/standby/requests/{permit['id']}")
        code = self.new.call("POST", "/standby/request", {"node": self.config["back_node"]})["commander"]["peer"]["code"]
        ask = next((row for row in self.old.standby()["standby"]["requests"] if row["code"] == code), None)
        if ask is None:
            raise Stop("元の機械に、同じ番号の頼みがありません")
        self.old.call("POST", f"/standby/requests/{ask['id']}/approve")
        self.new.call("POST", "/standby/look")
        self.new.call("POST", "/standby/copy")
        say("向きを逆にしました。写しは裏で続きます。様子は先の機械の「設定 › 別の機械」に出ます")

    def _wake_old(self) -> bool:
        if not self.old.alive():
            if not self.do(f"元の機械を起こす: {self.config['from_start']}"):
                return False
            self.shell(self.config["from_start"])
            self.up(self.old)
        self.login(self.old)
        return True

    def alone(self) -> None:
        if not self._wake_old():
            return
        if self.old.standby()["role"] == "active":
            return say("元の機械は、もう表です")
        if not self.do("先に届けば、先を控えにしてから、元をいまのデータのまま表にする。先で書いた物は、先に残る"):
            return
        try:
            self.old.call("POST", "/standby/resume", {})
        except Stop as stop:
            if stop.code != "peer_unreachable":
                raise
            say(stop.reason)
            say("先がまだ動いていると、予定や通知が二重に動き、書いた物が 2 つに分かれます。先の機械の電源か AONEXIS を、先に止めてください")
            if input("先の機械が止まっているのを自分で確かめたら「止めた」と入力: ").strip() != "止めた":
                raise Stop("何も変えていません") from None
            self.old.call("POST", "/standby/resume", {"force": True})
        say("元の機械が表になりました")

    def back(self) -> None:
        if not self._wake_old():
            return
        new = self.new.standby()
        if new["role"] == "active" and new["standby"]["permit"]:
            self.wait("元の機械が控えになりません", lambda: True if self.old.standby()["role"] == "standby" else None, 120)
            if not self.do("先の機械の書き込みを止め、先で書いた物も写して、元の機械を表に戻す"):
                return
            self.old.call("POST", "/standby/return", {})
            self._restarted(self.old, "commander", "from_restart", self.new)
            old, new = self.look()
            if old["role"] != "active" or new["role"] != "standby":
                raise Stop("元の機械は、まだ表ではありません。もう一度流してください")
            return say("元の機械が表に戻りました。先の機械は控えです。元の前のデータは standby/kept に残っています")
        if new["role"] == "standby" and self.old.standby()["role"] == "active":
            if not self.do("先の機械で控えをやめ、届いた写しと鍵を消す。先の機械は、自分のデータのまま表に戻る"):
                return
            for row in filter(None, (new["standby"]["permit"],)):
                self.new.call("DELETE", f"/standby/requests/{row['id']}")
            return say("始める前の形に戻りました")
        raise Stop("戻す物がありません（mirror の後は、先の機械の画面の「控えと交代」で交代してください）")


def load(path: Path) -> dict[str, Any]:
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise Stop(f"{path.name} は、自分だけが読める形（chmod 600）にしてください")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise Stop("設定の形が違います")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="司令塔を別の機械へ移す（既定は試し）")
    parser.add_argument("stage", choices=("status", "pair", "copy", "switch", "mirror", "back", "alone"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run", action="store_true", help="本当に行う（付けなければ、読むだけ）")
    args = parser.parse_args()
    os.umask(0o077)
    move = Move(load(args.config), args.run)
    if args.stage == "back":
        if not move.new.alive():
            raise Stop("先の機械につながりません。先が起きれば back で、壊れて起きないなら alone で戻せます")
        move.login(move.new)
    elif args.stage != "alone":                             # alone は、先が動いていなくても流せる
        move.login(move.old, move.new)
    getattr(move, args.stage)()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
