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
import importlib.util
import ipaddress
import json
import os
import shlex
import socket
import stat
import subprocess
import sys
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

# どちらの機械でも同じ物を動かして、件数を比べる（読むだけ）
READ = r'''
import glob, hashlib, json, os, sqlite3, sys
root = sys.argv[1]
def opened(path):
    wal = path + "-wal"                        # 書きかけが無ければ、変わらない物として開く（横に -wal・-shm を作らない）
    still = not os.path.exists(wal) or not os.path.getsize(wal)
    return sqlite3.connect("file:%s?mode=ro%s" % (path.replace("%", "%25").replace("?", "%3f").replace("#", "%23"), "&immutable=1" if still else ""), uri=True, timeout=30)
'''
COUNT = READ + r'''
def ask(path, sql):
    path = os.path.join(root, path)
    if not os.path.exists(path): return None
    db = opened(path)
    try: return db.execute(sql).fetchone()[0]
    finally: db.close()
rows = {name: ask("control-deck.db", "SELECT count(*) FROM " + name) for name in ("users", "conversations", "chat_messages", "chat_references", "workflows", "companion_devices")}
for name in ("general", "patents", "standards", "news"):
    rows["knowledge/" + name] = ask("knowledge/%s.sqlite3" % name, "SELECT count(*) FROM documents")
print(json.dumps(rows))
'''
# 写す物の全部の印（件数・いちばん新しい番号と時刻・中身のハッシュ）。元と、届いた写しで見くらべる。中身は出さない。
# 大きい DB（ニュースの本文・検索の索引）と大きいファイルは、件数・番号・時刻・大きさだけを見る。全部を読むと、止めている時間が 1 分以上延びるため（実測）
PRINTS = READ + r'''
BIG_DB, BIG_FILE, FEW = 200 * 2 ** 20, 8 * 2 ** 20, 50000
rules, quiet, counted, quiet_files = json.loads(sys.argv[2])
def mark(data): return hashlib.blake2b(data, digest_size=8).hexdigest()
def tables(path):
    db, found, whole = opened(path), {}, os.path.getsize(path) <= BIG_DB
    try:
        virtual = [name for name, in db.execute("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL%'")]
        derived = {name + side for name in virtual for side in ("_data", "_idx", "_content", "_docsize", "_config")}      # 全文検索の内側の表。元の表から決まる
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%' AND name NOT LIKE 'sqlite_%'").fetchall():
            if name in quiet or name in derived: continue
            table = '"%s"' % name.replace('"', '""')
            try: seen = list(db.execute("SELECT max(rowid) FROM " + table).fetchone())
            except sqlite3.OperationalError: seen = [None]                                    # 番号の無い表
            if whole or (seen[0] or 0) < FEW or db.execute("PRAGMA index_list(%s)" % table).fetchone():      # 索引の無い大きな表は、数えるだけで全部を読む
                seen += db.execute("SELECT count(*) FROM " + table).fetchone()
            if name not in counted and (whole or (seen[0] or 0) < FEW):
                for row in db.execute("PRAGMA table_info(%s)" % table).fetchall():
                    if row[1].endswith("_at"): seen += db.execute('SELECT max("%s") FROM %s' % (row[1].replace('"', '""'), table)).fetchone()
            if whole and name not in counted:
                total = 0
                for row in db.execute("SELECT * FROM " + table): total ^= int(mark(repr(row).encode("utf-8", "surrogatepass")), 16)
                seen.append("%016x" % total)
            found[name] = seen
    finally: db.close()
    return found
def files(path):
    if os.path.isfile(path): yield path
    for folder, names, inside in os.walk(path):
        names[:] = [name for name in names if not os.path.islink(os.path.join(folder, name))]
        for name in inside: yield os.path.join(folder, name)
out = {}
for pattern, kind in rules:
    for top in glob.glob(os.path.join(root, pattern)):
        if os.path.islink(top): continue
        for path in [top] if kind == "db" else files(top):
            name = os.path.relpath(path, root)
            if name in quiet_files or os.path.islink(path) or name.endswith((".tmp", ".part", ".DS_Store", "-wal", "-shm")): continue
            if kind == "db": out.update({name + " の " + table: seen for table, seen in tables(path).items()})
            else:
                size = os.path.getsize(path)
                with open(path, "rb") as stream: out[name] = [size, mark(stream.read()) if size <= BIG_FILE else ""]
print(json.dumps(out))
'''
# 動いているだけで書かれる物（ログイン中の印・監査・測った値・Job の進み）。違っていても、写し直す理由にしない
QUIET = ("sessions", "audit_logs", "metrics_minute", "metrics_hour", "electricity_daily", "electricity_state", "alert_log_cursors", "passkey_challenges", "job_controls")
QUIET_FILES = ("news/hub.json",)                       # ニュースのつなぎ先と、毎分書く様子
COUNTED = ("jobs", "users", "companion_devices")      # 最後に見た時刻などが変わり続ける物は、件数と番号だけを見る
BUSY_WAIT = 30 * 60


class Stop(SystemExit):
    """先へ進めない理由。code と名付けると、SystemExit の終わりの文を上書きして、理由が画面に出なくなる。"""

    def __init__(self, reason: str, kind: str = "", status: int = 0) -> None:
        super().__init__(f"止めました: {reason}")
        self.reason, self.kind, self.status = reason, kind, status


def say(message: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


def _manifest() -> Any:
    """写す物の一覧（backend/app/standby/manifest.py）。台本に書き写すと食い違うので、同じ物を読む。設定（app.config）は要らないので、空の物を渡す。"""
    config = types.ModuleType("app.config")
    config.codedev_dir = config.data_dir = config.db_url = None      # type: ignore[attr-defined] - 一覧を読むだけなので呼ばれない
    spec = importlib.util.spec_from_file_location("move_manifest", Path(__file__).resolve().parents[1] / "backend/app/standby/manifest.py")
    module = importlib.util.module_from_spec(spec)      # type: ignore[arg-type]
    held = {name: sys.modules.get(name) for name in ("app", "app.config")}
    sys.modules.update({"app": types.ModuleType("app"), "app.config": config, "move_manifest": module})
    try:
        spec.loader.exec_module(module)      # type: ignore[union-attr]
    finally:
        for name, before in held.items():
            sys.modules.pop(name) if before is None else sys.modules.update({name: before})
    return module


HOME_NETS = [ipaddress.ip_network(net) for net in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]      # この機械の中と、Tailscale（VPN が暗号化する）


def need_safe_url(label: str, url: str) -> None:
    """パスワードを平文で流さない。https か、この機械の中か、VPN の番地だけ。家の LAN の http も断る。"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme != "http" or not parts.hostname:
        raise Stop(f"{label} の住所の形が違います（https://… か、VPN の http://…）")
    try:
        found = {ipaddress.ip_address(row[4][0].split("%")[0]) for row in socket.getaddrinfo(parts.hostname, parts.port or 80, type=socket.SOCK_STREAM)}
    except OSError:
        raise Stop(f"{label} の名前から番地が分かりません") from None
    if not all(any(address.version == net.version and address in net for net in HOME_NETS) for address in found):
        raise Stop(f"{label} の住所が、暗号化されていない http です。パスワードが平文で流れるので、ログインしません。https か VPN の番地にしてください")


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
            raise Stop(f"{self.label}: {reason}", str(detail.get("code") or "") if isinstance(detail, dict) else reason, error.code) from None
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
        except Stop as stop:
            if stop.status != 401:
                raise
            self._login()

    def _login(self) -> None:
        body = {"username": self._name, "password": self._password}
        try:
            self.call("POST", "/auth/login", body)
        except Stop as stop:
            if stop.kind != "two_factor_required":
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
        for label, name in (("元の機械", "from_url"), ("先の機械", "to_url")):
            need_safe_url(label, config[name])
        self.config, self.run = config, run
        self.old, self.new = Deck("元の機械", config["from_url"]), Deck("先の機械", config["to_url"])

    # ---- 道具
    def shell(self, command: str, stdin: str = "") -> str:
        try:
            done = subprocess.run([*self.config["from_shell"], command], input=stdin, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as error:
            raise Stop(f"元の機械の命令を流せません（{type(error).__name__}）") from None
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

    def _ask(self, program: str, *words: str, old: bool) -> dict[str, Any]:
        """数える物を、元の機械か、この機械（先）で動かす。"""
        if old:
            raw = self.shell(shlex.join(["python3", "-", *words]), program)
        else:
            done = subprocess.run([sys.executable, "-I", "-", *words], input=program, capture_output=True, text=True, timeout=600)
            if done.returncode:
                raise Stop(f"先の機械のデータを数えられません: {done.stderr.strip()[-300:]}")
            raw = done.stdout
        try:
            return json.loads(raw)
        except ValueError:
            raise Stop("数えた答えの形が違います") from None

    def rows(self, old: bool) -> dict[str, Any]:
        return self._ask(COUNT, self.config["from_data" if old else "to_data"], old=old)

    def missed(self, copy_id: str) -> list[str]:
        """止めた元にあって、届いた写しと違う物の名前（写した後に書かれた物）。写す物の全部を見る。"""
        manifest = _manifest()
        rules = [[rule.path, rule.kind] for rule in manifest.RULES if rule.copied and rule.path not in manifest.PROJECT_PATHS]
        words = json.dumps([rules, QUIET, COUNTED, QUIET_FILES])
        copy = Path(self.config["to_data"], "standby", "copies", copy_id)
        if not (copy / "copy.json").is_file():
            raise Stop("先の機械に、いま送った写しがありません。to_data を確かめてください")
        with ThreadPoolExecutor(2) as pool:
            ours = pool.submit(self._ask, PRINTS, self.config["from_data"], words, old=True)
            sent = pool.submit(self._ask, PRINTS, str(copy / "files"), words, old=False)
            before, after = ours.result(), sent.result()
        return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name) and (" の " in name or manifest.safe(name)))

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
            say(f"{deck.label} の件数: {json.dumps(self.rows(old), ensure_ascii=False)}")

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
            for step in ("最後の差分を写す（元は動いたまま）", f"元を止める: {self.config['from_stop']}", "写した後に書かれた物（会話・知識・ニュース・記憶・設定の全部）が無いか、写しと見くらべる。あれば元を起こして写し直す",
                         "先の機械を表にする（写しへ入れ替えて起動し直す。いまの先のデータは standby/kept に残る）", "件数を元と比べる", f"元を控えとして起こす: {self.config['from_start']}"):
                self.do(step)
            return
        stopped = False
        try:
            for _ in range(3):
                last = self._copy()
                say("元の機械を止めます")
                began, stopped = time.monotonic(), True
                self.shell(self.config["from_stop"])
                if self.old.alive():
                    stopped = False
                    raise Stop("止める命令を流しましたが、元の機械がまだ答えます。from_stop を確かめてください")
                if not (late := self.missed(last["id"])):
                    break
                say(f"写した後に書かれた物があります（{len(late)} か所）: {'・'.join(late[:8])}。元を起こして写し直します")
                self._start_old()
                stopped = False
            else:
                raise Stop("書き込みが続いています。元の機械は動いたままです。使うのをやめてから、もう一度流してください")
            want = self.rows(True)
            self._take_over(last["id"])
            got = self.rows(False)
            if wrong := {name: (count, got[name]) for name, count in want.items() if got[name] != count}:
                raise Stop(f"件数が合いません（元, 先）: {wrong}")
        except BaseException:
            if stopped:
                say("途中で止まりました。元の機械は、止めたままにしてあります（2 台が同時に表にならないように）。元へ戻すには back を流してください")
            raise
        say(f"先の機械が表になりました。止まっていたのは {time.monotonic() - began:.0f} 秒です")
        self._start_old()
        try:
            self.wait("元の機械が控えになりません", self._old_waits, 120)
        except Stop:
            self.shell(self.config["from_stop"])
            say("2 台が同時に表にならないように、元の機械をまた止めました。元から先への道を確かめてから、起こしてください")
            raise
        say("元の機械は控えになりました。元のデータは、そのまま残っています")

    def _old_waits(self) -> bool | None:
        try:
            return True if self.old.standby()["role"] == "standby" else None
        except Stop as stop:
            if stop.status and stop.status < 500:
                raise
            return None                                       # 1 回つながらないだけでは決めない

    def _start_old(self) -> None:
        self.shell(self.config["from_start"])
        self.up(self.old)
        self.old.like(self.old)

    def _take_over(self, copy_id: str) -> None:
        before = self.new.standby()

        def ask() -> bool | None:
            """元は、この台本が止めて、答えないことも確かめた。止まる知らせが先へ届いていなければ、最後の連絡から 3 分は断られるので待つ。"""
            try:
                self.new.call("POST", "/standby/takeover", {"copy_id": copy_id, "force": True})
            except Stop as stop:
                if stop.kind != "peer_active":
                    raise
                say("先の機械が、元の止まったのを確かめています（3 分まで）")
                time.sleep(10)
                return None
            return True

        self.wait("先の機械が交代を受け付けません", ask, 300)
        say("先の機械が、写しを確かめて入れ替えています")
        self._restarted(self.new, before, "to_restart", self.old)

    def _restarted(self, deck: Deck, before: dict[str, Any], restart: str, users: Deck) -> None:
        """番号が増えて表になるまで待つ。答えが遅い・途切れるだけでは、起動し直したと決めない（番号は、入れ替えが済んだときにだけ増える）。"""
        side, work_of = ("commander", "back") if before["commander"]["peer"] else ("standby", "work")
        restarted, idle = False, 0

        def ready() -> bool | None:
            nonlocal restarted, idle
            try:
                state = deck.standby()
            except Stop as stop:
                if stop.status == 401:                       # 入れ替わって、利用者もログインも変わった
                    try:
                        deck.like(users)
                    except Stop as wrong:
                        if wrong.status and wrong.status < 500:
                            raise
                elif stop.status and stop.status < 500:
                    raise
                return None
            if state["role"] == "active" and state["epoch"] > before["epoch"]:
                return True
            if state["last_swap"] != before["last_swap"] and state["last_swap"].get("result") == "returned":
                raise Stop(f"{deck.label} は入れ替えを取り消し、元のデータへ戻りました（{state['last_swap'].get('reason')}）")
            work = state[side][work_of]
            if work.get("state") == "failed":
                raise Stop(work["message"])
            if work.get("state") == "restart" and not restarted:
                if not self.config.get(restart):
                    raise Stop(f"{deck.label} は自分で起動し直せません。起動し直してから status で確かめてください")
                restarted = True
                subprocess.run(shlex.split(self.config[restart]), check=True, timeout=300)
            idle = 0 if work.get("state") else idle + 1      # 支度の様子が消えた = 支度の途中で落ちて、元のまま起きた
            if idle > 5:
                raise Stop(f"{deck.label} は、支度の途中で起動し直しました。元のデータのままです")
            return None

        self.wait(f"{deck.label} が表になりません", ready, BUSY_WAIT)

    def mirror(self) -> None:
        old, new = self.look()
        if new["role"] != "active" or old["role"] != "standby":
            raise Stop("先の機械が表、元の機械が控えになってから流してください")
        if not self.config.get("back_node"):
            raise Stop("設定に back_node（先の一覧にある、元の機械の番号）がありません。先の機械の「別の機械」に、元の機械を登録してください")
        if not self.do("先の機械で前の許可を消し、元の機械を控えにして、先 → 元へ写す。この後は back で戻せない"):
            return
        self.old.call("POST", "/standby/look")                  # 元が控えなのを先へ知らせる（表の間は、それを確かめないと許可を消せない）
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
            if stop.kind != "peer_unreachable":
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
            self.wait("元の機械が控えになりません", self._old_waits, 120)
            if not self.do("先の機械の書き込みを止め、先で書いた物も写して、元の機械を表に戻す"):
                return
            before = self.old.standby()
            self.old.call("POST", "/standby/return", {})
            self._restarted(self.old, before, "from_restart", self.new)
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
