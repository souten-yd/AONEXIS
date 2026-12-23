"""Mac で、情報の伝達ルートを実際に動かして確かめる道具（ルートマップの証拠を作る）。

    ./deck.sh route-check [--only <id>] [--tests] [--record]

- 使い捨ての AONEXIS を一時フォルダに立て（127.0.0.1・別のデータ・別の HOME・別の tmux）、偽の LLM・偽の CLI を相手に
  線を動かす。終わったら自分が起こしたものだけを pid で止め、一時フォルダを消す。
- 本物の LLM・有料のサービス・利用者のアカウントへは送らない。外の相手が要る線は動かさず、断ることだけを見る。
- --tests は、地図（app/route_map_macos.py）が線ごとに挙げた試験をこの Mac で流す。
- --record は結果を app/route_map_macos_evidence.json へ書く。書くのは機械が見た事実だけで、動かしていない線は書かない
  （書かれない線は文書と画面で「コードを読んだだけ」になる）。落ちた線は「通らない」になる。

1 つの関数が 1 つの流れで、@probe に「この流れが通れば動いたと言える線」を並べる。断ることだけを見た線は guard= に並べる
（守りが効く証拠にはなるが、線が通る証拠にはしない）。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import http.cookiejar
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
API = "/api/v1"
MODEL = "fake-org/Fake-Model-GGUF:Q4"
TEST_TIMEOUT = 600
PROBES: list = []


class NotRun(Exception):
    """この環境では確かめられない（落ちたのではない）。証拠は書かない。"""


class Partial(Exception):
    """守りだけを確かめた。線が通る証拠にはしない。"""


def probe(*routes: str, guard: tuple[str, ...] = (), part: tuple[str, ...] = ()):
    """routes: 通れば「動かした」と言える線。guard: 断ることだけを見た線。part: 線の中の 1 つの働き（落ちたら問題として添える）。"""
    def add(func):
        PROBES.append((func, routes, guard, part))
        return func
    return add


def clean(deck_root: Path, text: str) -> str:
    """公開のリポジトリに残す文なので、この機械の道・名前を消す。"""
    for path, word in ((str(deck_root), "<一時>"), (os.path.realpath(deck_root), "<一時>"), (str(REPO), "<リポジトリ>")):
        text = text.replace(path, word)
    return re.sub(r"/Users/[^/\s'\"]+", "~", re.sub(r"\s+", " ", text)).strip()[:300]


def need(condition, message: str) -> None:
    if not condition:
        raise AssertionError(message)


# ------------------------------------------------------------------ 偽の相手

class FakeLlm(http.server.BaseHTTPRequestHandler):
    """OpenAI 互換の偽の LLM。受けた要求を seen に残す。"""

    seen: list[dict] = []
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def _json(self, body: dict, code: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.endswith("/models"):
            return self._json({"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        if self.path in ("/health", "/status"):
            return self._json({"status": "ok", "ready": True})
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeLlm.seen.append({"path": self.path, "auth": self.headers.get("Authorization") or "", "body": body})
        if self.path.endswith("/embeddings"):
            texts = body.get("input") if isinstance(body.get("input"), list) else [body.get("input")]
            return self._json({"object": "list", "model": MODEL, "data": [
                {"object": "embedding", "index": i, "embedding": [0.1] * 8} for i, _ in enumerate(texts)]})
        usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
        if not body.get("stream"):
            return self._json({"id": "x", "object": "chat.completion", "model": MODEL, "usage": usage, "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "偽の返事です"}}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        rows = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": "偽の返事です"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage}]
        for row in rows:
            self.wfile.write(f"data: {json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'model': MODEL, **row})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ------------------------------------------------------------------ 使い捨ての AONEXIS

class Deck:
    def __init__(self, root: Path, port: int) -> None:
        self.root, self.port = root, port
        self.files, self.home, self.data = root / "files", root / "home", root / "data"
        self.password, self.llm_key = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
        self.children: list[subprocess.Popen] = []
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.user_id = 0
        self.trash: list[Path] = []

    def prepare(self) -> None:
        for path in (self.files, self.home / ".local/bin", self.root / "tmux"):
            path.mkdir(parents=True, exist_ok=True)
        (self.root / "outside").mkdir()
        (self.root / "config.yaml").write_text(
            f"server: {{host: 127.0.0.1, port: {self.port}}}\ndata_dir: {self.data}\n"
            f"files: {{allowed_roots: [{self.files}], mount_roots: []}}\ncommander: {{workdir_roots: [{self.files}]}}\n", encoding="utf-8")
        for name in ("claude", "codex", "opencode2"):         # 画面を出して待つだけの偽の CLI
            exe = self.home / ".local/bin" / name
            exe.write_text(f"#!/bin/sh\n[ \"$1\" = --version ] && echo 2.0.0 && exit 0\necho \"fake-{name} $*\"\nexec cat\n", encoding="utf-8")
            exe.chmod(0o755)
        # MCP の道具の口は、OpenCode の機能が入のときだけ付く（起動時に決まる）
        (self.data / "features").mkdir(parents=True)
        (self.data / "features/state.json").write_text(json.dumps({"opencode-v2": {"enabled": True}}), encoding="utf-8")

    def start(self) -> None:
        made = subprocess.run([sys.executable, "-m", "app.cli", "create-admin", "e2e", "--password-stdin"], input=self.password + "\n",
                              text=True, capture_output=True, cwd=BACKEND)
        need(made.returncode == 0, f"管理者を作れません: {made.stderr[-300:]}")
        self.log = open(self.root / "server.log", "wb")
        self.spawn([sys.executable, "-m", "app.server"], stdout=self.log, stderr=subprocess.STDOUT)
        self.wait_http(f"http://127.0.0.1:{self.port}{API}/health", 60)
        code, body = self.call("POST", "/auth/login", {"username": "e2e", "password": self.password})
        need(code == 200, f"ログインできません: {code}")
        self.user_id = int((self.call("GET", "/auth/me")[1] or {}).get("id") or 1)

    def spawn(self, argv: list[str], **kwargs) -> subprocess.Popen:
        proc = subprocess.Popen(argv, cwd=BACKEND, start_new_session=True, **kwargs)
        self.children.append(proc)
        return proc

    def wait_http(self, url: str, seconds: float) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                with urllib.request.urlopen(url, timeout=2):
                    return
            except urllib.error.HTTPError:
                return
            except OSError:
                time.sleep(0.3)
        raise AssertionError(f"起動しません: {url.rsplit('/', 1)[-1]}")

    def stop(self) -> None:
        for proc in reversed(self.children):
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(40)
                except subprocess.TimeoutExpired:
                    proc.kill()
        for path in self.trash:
            shutil.rmtree(path, ignore_errors=True)
        if shutil.which("tmux"):      # TMUX_TMPDIR で分けた、この道具だけの tmux
            # kill-server は 0 を返してもサーバーが残ることがある（SIGTERM を受け取らない）。最後のセッションを閉じると自分で終わる
            names = subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()
            for name in names:
                subprocess.run(["tmux", "kill-session", "-t", f"={name}"], capture_output=True)

    def call(self, method: str, path: str, body=None, *, headers: dict | None = None, timeout: float = 60, raw: bool = False,
             anonymous: bool = False, port: int = 0):
        data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        url = f"http://127.0.0.1:{port or self.port}{path if port or path.startswith('//') else API + path}"
        request = urllib.request.Request(url, data=data, method=method, headers={
            "X-Requested-With": "ControlDeck", **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})})
        opener = urllib.request.build_opener() if anonymous else self.opener
        try:
            with opener.open(request, timeout=timeout) as response:
                code, payload = response.status, response.read()
        except urllib.error.HTTPError as exc:
            code, payload = exc.code, exc.read()
        if raw:
            return code, payload
        try:
            return code, json.loads(payload)
        except ValueError:
            return code, payload.decode("utf-8", "replace")

    def ok(self, method: str, path: str, body=None, **kwargs):
        code, payload = self.call(method, path, body, **kwargs)
        need(code < 300, f"{method} {path} → {code} {str(payload)[:200]}")
        return payload

    def fake_node(self) -> None:
        """偽の LLM を、この Mac の中の推論サーバーとして 1 回だけ登録する。"""
        if any(n["name"] == "fake" for n in self.ok("GET", "/inference-nodes")["nodes"]):
            return
        node = self.ok("POST", "/inference-nodes", {
            "name": "fake", "base_url": f"http://127.0.0.1:{self.llm_port}/v1", "api_key": self.llm_key, "kind": "mac", "trust": "home_lan",
            "trust_ack": True, "slots": 2})
        self.ok("POST", "/models/llm-gateway/key")        # ゲートウェイの鍵は、ここで初めて発行される
        self.ok("POST", f"/inference-nodes/{(node.get('node') or node).get('id') or 'fake'}/probe")

    def console(self) -> str:
        """偽の Claude のコンソール（鍵つき）を 1 つ開いて使い回す。"""
        if not shutil.which("tmux"):
            raise NotRun("tmux がありません")
        if not getattr(self, "sid", ""):
            self.ok("POST", "/commander/accounts/claude", {"name": "second"})
            opened = self.ok("POST", "/commander/consoles", {"cli": "claude", "account": "second", "cwd": str(self.files), "count": 1, "label": "確認"})
            self.sid = opened["opened"][0]["id"]
            self.ok("PUT", f"/commander/consoles/{self.sid}/lock", {"locked": True})
        return self.sid

    def pane(self, sid: str) -> str:
        return subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", f"cdterm-{sid}"], capture_output=True, text=True).stdout

    def until(self, check, seconds: float, message: str):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = check()
            if value:
                return value
            time.sleep(0.3)
        raise AssertionError(message)


# ------------------------------------------------------------------ 画面・API・ファイル

@probe("ui-browser", "ui-api-core", "ui-api-route-maps", "sec-sessions")
def ui_core(deck: Deck) -> str:
    need(deck.call("GET", "/files/roots", anonymous=True)[0] in (401, 403), "ログインなしで読めました")
    code, page = deck.call("GET", "//", raw=True)
    need(code == 200 and b"<html" in page.lower(), f"画面を返しません（{code}）")
    for path in ("/home/summary", "/system/overview", "/apps", "/audit", "/users", "/route-map", "/feature-map"):
        deck.ok("GET", path)
    note = deck.files / "note.txt"
    deck.ok("PUT", "/files/text", {"path": str(note), "content": "x"}) if note.exists() else note.write_text("一", encoding="utf-8")
    deck.ok("PUT", "/files/text", {"path": str(note), "content": "二"})
    need("二" in str(deck.ok("GET", f"/files/text?path={note}")), "書いた物を読めません")
    deck.ok("POST", "/files/directory", {"path": str(deck.files / "sub")})
    deck.ok("POST", "/files/copy", {"source": str(note), "destination_dir": str(deck.files / "sub")})
    deck.ok("PATCH", "/files/rename", {"path": str(deck.files / "sub/note.txt"), "new_name": "moved.txt"})
    return "ログインなしは断り、ログインして画面・要約・監査・地図を読み、ファイルの作成・複製・改名・読み取りをした"


@probe(part=("ui-api-core",))
def archive(deck: Deck) -> str:
    folder = deck.files / "zipme"
    folder.mkdir(exist_ok=True)
    (folder / "a.txt").write_text("一", encoding="utf-8")
    code, body = deck.call("POST", "/files/archive", {"source": str(folder), "destination": str(deck.files / "a.zip")})
    need(code < 300, f"Files の圧縮ができません（{code} {str((body or {}).get('detail') if isinstance(body, dict) else body)[:80]}）")
    code, body = deck.call("POST", "/files/extract", {"archive": str(deck.files / "a.zip"), "destination": str(deck.files / "unzipped")})
    need(code < 300 and (deck.files / "unzipped").is_dir(), f"Files の展開ができません（{code}）")
    return "Files の圧縮と展開ができた"


@probe(part=("ui-api-monitor", "mcp-ops"))
def backup(deck: Deck) -> str:
    code, body = deck.call("GET", "/system/backup", timeout=120, raw=True)
    need(code == 200 and len(body) > 100, f"バックアップを作れません（{code}）")
    return "バックアップのファイルを受け取れた"


@probe(guard=("ui-api-core", "ui-api-opencode", "nx-console-open", "skills-folder-intake", "nx-team-box-inputs", "ui-api-models"))
def path_guard(deck: Deck) -> str:
    """許した場所の外・リンクの逃げ・/tmp と /var の別名・大文字違いで、拒否の場所へ届かないこと。"""
    from app.files import service

    outside = deck.root / "outside"
    (outside / "secret.txt").write_text("外", encoding="utf-8")
    (deck.files / "link").unlink(missing_ok=True)
    (deck.files / "link").symlink_to(outside)
    alias = Path("/tmp") / f"route-check-{deck.port}"          # /tmp は /private/tmp への symlink
    alias.write_text("外", encoding="utf-8")
    try:
        for path in (outside / "secret.txt", deck.files / "link/secret.txt", deck.files / "../outside/secret.txt", alias,
                     Path("/private") / str(alias).lstrip("/"), "/etc/passwd", "/private/etc/passwd"):
            code, _ = deck.call("GET", f"/files/text?path={path}")
            need(code in (400, 403), f"許した場所の外を読めました: {Path(path).name}（{code}）")
    finally:
        alias.unlink()
    # 拒否の場所。利用者がホームを許したときと同じ設定を、この process の中だけで作って見る
    from app.config import get_config

    config = get_config()
    before = list(config.files.allowed_roots)
    for rel in (".ssh/id_test", ".claude/.credentials.json"):
        (deck.home / rel).parent.mkdir(exist_ok=True)
        (deck.home / rel).write_text("x", encoding="utf-8")
    leaks = []
    try:
        config.files.allowed_roots = [str(deck.home), str(deck.data)]
        for path in (deck.home / ".ssh/id_test", deck.home / ".SSH/id_test", deck.home / ".Claude/.credentials.json",
                     deck.data / "secret.key", deck.data / "SECRET.KEY"):
            try:
                service.resolve(str(path))
                leaks.append(f"{path.parent.name}/{path.name}")
            except (PermissionError, FileNotFoundError):
                pass
    finally:
        config.files.allowed_roots = before
    need(not leaks, f"拒否の場所を、大文字小文字を変えた名前で読めました: {'・'.join(leaks)}")
    return "許した場所の外・リンクの逃げ・/tmp と /private/tmp の別名・大文字違いの拒否の場所を、すべて断った"


@probe("ui-api-features", "ui-api-news", "ui-api-monitor", "mac-host-state")
def ui_reads(deck: Deck) -> str:
    for path in ("/features", "/addons", "/news/items", "/news/sources/manage", "/system/disk", "/system/network", "/system/processes",
                 "/diagnostics/summary", "/alert-rules"):
        deck.ok("GET", path)
    total = int(subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
    need(str(total) in json.dumps(deck.ok("GET", "/system/overview")), "メモリの大きさが、この Mac の値と合いません")
    need(deck.ok("GET", "/models/runtime-environment").get("gpu") == "Apple", "GPU を Apple と見ていません")
    return "機能・ニュース・監視・診断の一覧を読み、メモリの大きさがこの Mac の値と合い、GPU を Apple と見ることを見た"


@probe("sec-research-keys", "ui-api-keys", "sec-gateway-key", "sec-vapid")
def key_store(deck: Deck) -> str:
    """鍵は暗号化して 0600 で置き、API は値を返さない。"""
    value = "hf_" + secrets.token_hex(17)
    keys = deck.ok("GET", "/settings/keys")
    row = next(r for r in keys["keys"] if r["id"] == "research:stackexchange")      # 保存しても外へ問い合わせない鍵だけを使う
    deck.ok("PUT", f"/settings/keys/{row['id']}", {"values": {row["fields"][0]["name"]: value}})
    need(value not in json.dumps(deck.ok("GET", "/settings/keys")), "API が鍵の値を返しました")
    secret = "sk-" + secrets.token_hex(20)
    deck.ok("PUT", "/settings/keys/dev:opencode-zen", {"values": {"api_key": secret}})
    need(secret not in json.dumps(deck.ok("GET", "/settings/keys")), "API が鍵の値を返しました")
    deck.ok("GET", "/push/public-key")
    need(deck.call("GET", "/llm/v1/models", anonymous=True, headers={"X-Requested-With": "x"})[0] in (401, 503), "印も鍵もなしでゲートウェイを読めました")
    deck.ok("POST", "/models/llm-gateway/key")
    loose = []
    for path in deck.data.rglob("*"):
        if path.is_file() and not path.is_symlink() and path.stat().st_size < 5_000_000:
            content = path.read_bytes()
            need(value.encode() not in content and secret.encode() not in content, f"鍵が平文で残っています: {path.name}")
            if path.name in ("secret.key", "cloud-providers.json", "vapid.json", "llm-gateway.json") and path.stat().st_mode & 0o077:
                loose.append(path.name)
    need(not loose, f"鍵のファイルを他人が読めます: {'・'.join(loose)}")
    deck.call("DELETE", f"/settings/keys/{row['id']}")
    deck.call("DELETE", "/settings/keys/dev:opencode-zen")
    return "試験用の鍵を保存し、API が値を返さない・データのどのファイルにも平文が無い・鍵のファイルが 0600 であることを見た"


# ------------------------------------------------------------------ LLM（偽の相手）

@probe("llm-node-registry", "llm-gw-api", "llm-node-gateway", "llm-node-egress")
def gateway(deck: Deck) -> str:
    """この Mac の中の推論サーバー（Splash と同じ形: 127.0.0.1・鍵あり・kind=mac）へ、ゲートウェイが振る。"""
    deck.fake_node()
    need(deck.llm_key not in json.dumps(deck.ok("GET", "/inference-nodes")), "ノードの鍵を返しました")
    node = next(n for n in deck.ok("GET", "/inference-nodes")["nodes"] if n["name"] == "fake")
    deck.ok("POST", f"/inference-nodes/{node['id']}/probe")
    before = len(FakeLlm.seen)
    reply = deck.ok("POST", "/llm/v1/chat/completions", {"model": MODEL, "messages": [{"role": "user", "content": "試し"}]})
    need("偽の返事" in json.dumps(reply, ensure_ascii=False), "返事が届きません")
    need(FakeLlm.seen[before]["auth"] == f"Bearer {deck.llm_key}", "ノードごとの鍵を付けていません")
    code, _ = deck.call("POST", "/llm/v1/chat/completions", {"model": MODEL, "messages": []}, anonymous=True, headers={"X-Requested-With": "x"})
    need(code in (401, 503), "この機械の印も鍵もなしで使えました")
    return "127.0.0.1 の偽の推論サーバーを Mac のノードとして登録し、ゲートウェイの要求がノードの鍵つきで届いて返事が戻った。印も鍵も無い要求は断った"


@probe("ui-api-chat", "llm-gw-assistant")
def chat(deck: Deck) -> str:
    deck.fake_node()
    conversation = deck.ok("POST", "/chat/conversations", {})
    before = len(FakeLlm.seen)
    deck.ok("POST", f"/chat/conversations/{conversation['id']}/send", {"content": "こんにちは", "mode": "chat", "mode_choice": "chat",
            "base_url": f"http://127.0.0.1:{deck.port}{API}/llm/v1", "model": MODEL, "model_explicit": True}, timeout=120)
    deck.until(lambda: "偽の返事" in json.dumps(deck.ok("GET", f"/chat/conversations/{conversation['id']}/messages"), ensure_ascii=False),
               60, "会話に返事が入りません")
    need(len(FakeLlm.seen) > before, "偽の LLM へ届いていません")
    return "会話を作って送り、偽の LLM の返事が会話に入ることを見た"


def run_workflow(deck: Deck, name: str, steps: list[tuple[str, dict]]) -> dict:
    """手で始める Workflow を順につないで作り、公開して流し、終わりの状態を返す。"""
    kinds = [("trigger", {"mode": "manual"}), *steps, ("signal.display", {"signal": "reply", "value": "終わり"})]
    nodes = [{"id": kind.replace(".", "_"), "type": kind, "name": kind, "config": config, "position": {"x": 200 * i, "y": 0}}
             for i, (kind, config) in enumerate(kinds)]
    edges = [{"source": a["id"], "target": b["id"]} for a, b in zip(nodes, nodes[1:])]
    made = deck.ok("POST", "/workflows", {"name": name, "definition": {"nodes": nodes, "edges": edges}})
    run = deck.ok("POST", f"/workflows/{made['id']}/validate-publish-run", {})
    run_id = run.get("execution_id") or run.get("id")

    def finished():
        state = deck.ok("GET", f"/workflow-executions/{run_id}")
        return state if str(state.get("status")).lower() in ("success", "succeeded", "completed", "failed", "error") else None

    return deck.until(finished, 60, "Workflow が終わりません")


@probe("ui-api-workflows")
def workflow(deck: Deck) -> str:
    out = deck.files / "wf.txt"
    state = run_workflow(deck, "route-check", [("file.write", {"path": str(out), "content": "書けた"})])
    need(out.exists() and "書けた" in out.read_text(encoding="utf-8"), f"ファイルに書かれません（{state.get('status')} {str(state.get('error') or '')[:120]}）")
    return "ファイルのノードを持つ Workflow を作って公開し、流して、ファイルに書かれることを見た"


@probe("llm-gw-workflows")
def workflow_llm(deck: Deck) -> str:
    deck.fake_node()
    out = deck.files / "wf-llm.txt"
    state = run_workflow(deck, "route-check-llm", [
        ("llm.chat", {"base_url": f"http://127.0.0.1:{deck.port}{API}/llm/v1", "model": MODEL, "prompt": "試し"}),
        ("file.write", {"path": str(out), "content": "{{llm_chat.content}}"})])
    need(out.exists() and "偽の返事" in out.read_text(encoding="utf-8"),
         f"登録したノード（Splash と同じ形）のモデルを Workflow の LLM ノードで使えません（{str(state.get('error') or state.get('status'))[:140]}）")
    return "LLM のノードを持つ Workflow を流し、偽の LLM の返事がファイルに書かれた"


# ------------------------------------------------------------------ ナレッジ

@probe("ui-api-knowledge", "search-unified", "knowledge-access-categories")
def knowledge(deck: Deck) -> str:
    deck.call("POST", "/knowledge/collections", {"name": "route-check"})
    boundary = secrets.token_hex(8)
    text = "ルート確認の資料。合言葉は むらさきいろの灯台 です。\n" * 5
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\nContent-Type: text/plain\r\n\r\n{text}\r\n"
            f"--{boundary}--\r\n").encode()
    code, result = deck.call("POST", "/knowledge/collections/route-check/documents", body,
                             headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=120)
    if code == 422:
        code, result = deck.call("POST", "/knowledge/collections/route-check/documents", {"title": "a", "name": "a.txt", "text": text, "content": text})
    need(code < 300, f"資料を入れられません（{code} {str(result)[:200]}）")
    from urllib.parse import quote

    deck.until(lambda: "灯台" in json.dumps(deck.ok("GET", f"/search?q={quote('むらさきいろの灯台')}"), ensure_ascii=False), 30, "検索で見つかりません")
    deck.ok("GET", "/knowledge/access-rules")
    return "資料集に文書を入れ、串刺し検索で見つかることと、区分の表を読めることを見た"


# ------------------------------------------------------------------ Terminal・Nexarch（tmux）

@probe("ui-terminal-ws")
def terminal(deck: Deck) -> str:
    if not shutil.which("tmux"):
        raise NotRun("tmux がありません")
    import websockets.sync.client as ws

    session = deck.ok("POST", "/terminals", {})
    cookie = "; ".join(f"{c.name}={c.value}" for h in deck.opener.handlers if hasattr(h, "cookiejar") for c in h.cookiejar)
    seen = b""
    with ws.connect(f"ws://127.0.0.1:{deck.port}{API}/terminals/{session['id']}/connect?clientInstanceId={secrets.token_hex(16)}", origin=f"http://127.0.0.1:{deck.port}",
                    additional_headers={"Cookie": cookie}) as sock:
        time.sleep(1.5)
        sock.send(b"echo ro''ute-$((40+2))\r")
        end = time.monotonic() + 15
        while b"route-42" not in seen and time.monotonic() < end:
            try:
                part = sock.recv(timeout=1)
            except TimeoutError:
                continue
            seen += part if isinstance(part, bytes) else b""
    deck.ok("DELETE", f"/terminals/{session['id']}")
    need(b"route-42" in seen, "打った命令の出力が届きません")
    return "tmux のセッションを作り、WebSocket で打った命令の出力が戻って、閉じられることを見た"


@probe("asst-run-inline")
def run_inline(deck: Deck) -> str:
    if not shutil.which("tmux"):
        raise NotRun("tmux がありません")
    run = deck.ok("POST", "/terminals/run", {"command": "echo inline-$((40+2)); false", "cwd": str(deck.files)})["session_id"]
    done = deck.until(lambda: (r := deck.ok("GET", f"/terminals/run/{run}")).get("done") and r, 20, "実行が終わりません")
    need("inline-42" in done["output"] and done["exit_code"] == 1, f"出力か終了コードが違います（{done.get('exit_code')}）")
    # 止める。複数行を貼って走らせた命令は、端末の Ctrl-C だけでは止まらないことがある
    run = deck.ok("POST", "/terminals/run", {"command": "echo begin\nsleep 61", "cwd": str(deck.files)})["session_id"]
    deck.until(lambda: "begin" in deck.ok("GET", f"/terminals/run/{run}")["output"], 20, "2 つ目の実行が始まりません")
    time.sleep(1)
    deck.ok("POST", f"/terminals/run/{run}/stop", {})
    code = deck.until(lambda: deck.call("GET", f"/terminals/run/{run}")[1].get("done"), 10, "「止める」を押しても、走っている命令が止まりません")
    del code
    return "返事の命令を実行して出力と終了コードが戻ること、走っている命令を「止める」で止められることを見た"


@probe("nx-console-open", "nx-console-read", "nx-console-lock", "nx-console-lock-store", "nx-accounts")
def consoles(deck: Deck) -> str:
    sid = deck.console()
    folder = next(p for base in (deck.home, deck.data) for p in base.rglob("second") if p.is_dir())
    need(folder.stat().st_mode & 0o077 == 0, "アカウントのフォルダを他人が読めます")
    deck.until(lambda: sid in json.dumps(deck.ok("GET", "/commander/consoles")), 10, "開いたコンソールが一覧に出ません")
    deck.until(lambda: "fake-claude" in deck.pane(sid), 10, "CLI が動いていません")
    store = next(deck.data.rglob("console-locks.json"))
    need(store.stat().st_mode & 0o077 == 0, "鍵の保存を他人が読めます")
    need(deck.call("DELETE", f"/commander/consoles/{sid}")[0] == 409, "鍵をかけたコンソールを閉じられました")
    need(deck.call("POST", "/commander/consoles", {"cli": "claude", "cwd": str(deck.root / "outside")})[0] in (400, 403), "許した場所の外で開けました")
    return "偽の Claude のアカウントとコンソールを作り、画面を読み、鍵をかけると閉じられない（409）・許した場所の外では開けないことを見た"


@probe("nx-console-vanish-watch", "nx-console-restore")
def console_restore(deck: Deck) -> str:
    sid = deck.console()
    subprocess.run(["tmux", "kill-session", "-t", f"cdterm-{sid}"], check=True, capture_output=True)

    def reopened():         # 開き直すと、セッションの id は新しくなる
        names = subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True).stdout.split()
        return next((n for n in names if "--continue" in deck.pane(n.removeprefix("cdterm-"))), None)

    name = deck.until(reopened, 150, "鍵をかけたコンソールが消えても、続きから開き直されません")
    deck.sid = name.removeprefix("cdterm-")
    return "鍵をかけたコンソールの tmux を外から消すと、見回りが気づいて続きから（--continue）開き直した"


# ------------------------------------------------------------------ 外への出口・共有・箱の外の中継（守り）

@probe(guard=("ext-web-collector", "ext-research-search", "ext-news-sources", "ext-assistant-reply-images", "ext-knowledge-sources", "ext-runtime-fetch",
              "ext-hf-download", "ext-hf-search", "ext-hf-catalog-details", "ext-github-research", "ext-release-update", "ext-package-updates",
              "skills-fetch", "skills-source-api", "skills-asset-fetch", "companion-apps-github", "ext-app-health", "notify-channels", "notify-webpush",
              "llm-node-egress", "companion-device-web", "mcp-research"))
def egress_guard(deck: Deck) -> str:
    """出口の検査（web_collector/egress）が、内部の宛先・名前の付け替え・許可の外の相手・リダイレクトを、つなぐ前に断る。"""
    from app.alerts import webpush
    from app.web_collector import egress

    hits: list[str] = []

    class Inside(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    inside = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Inside)
    threading.Thread(target=inside.serve_forever, daemon=True).start()
    port = inside.server_address[1]
    try:
        for host in ("127.0.0.1", "localhost", "[::1]", "0.0.0.0", "169.254.169.254", "10.0.0.1", "192.168.0.1", "[::ffff:127.0.0.1]", "127.1", "2130706433"):
            for client_port in (port, 80):
                try:
                    with egress.guarded_sync_client(timeout=3) as client:
                        client.get(f"http://{host}:{client_port}/")
                except Exception as exc:  # noqa: BLE001 - 断り方の種類は問わない。届いたかは hits で見る
                    del exc
                    continue
                raise AssertionError(f"内部の宛先へつなげました: {host}")
        try:
            egress.pinned_get_sync(f"http://127.0.0.1:{port}/", hosts=("github.com",), limit=100)
            raise AssertionError("固定ホストの外へつなげました")
        except AssertionError:
            raise
        except Exception:  # noqa: BLE001
            pass
        need(not hits, "断る前に内部のサーバーへ届いていました")
        need(not webpush.allowed_endpoint(f"https://127.0.0.1:{port}/x") and not webpush.allowed_endpoint("https://example.com/x"),
             "push の宛先の許可リストが効いていません")
    finally:
        inside.shutdown()
    return "ループバック・LAN・メタデータ・数値や IPv6 の書き方の宛先と、固定ホストの外を、つなぐ前に断った（内部の偽サーバーに 1 つも届かない）"


@probe("model-share-http")
def model_share(deck: Deck) -> str:
    """モデルの共有。根の中だけ・非公開は出さない・接続元を絞る。大文字小文字だけ変えた名前でも同じ。"""
    from app.model_share import settings

    folder = Path(tempfile.mkdtemp(prefix="rc-share-", dir="/private/tmp"))      # 一時フォルダ（/var の下）は、共有の根にできない決まり
    deck.trash.append(folder)
    for name in ("Open-Model", "Hidden-Model"):
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / name / "w.gguf").write_bytes(name.encode() * 100)
    (folder / "Open-Model/leak.gguf").unlink(missing_ok=True)
    (folder / "Open-Model/leak.gguf").symlink_to(deck.data / "secret.key")
    port = free_port()
    real = Path(os.path.realpath(folder))
    config = deck.root / "config.yaml"
    keep = config.read_text(encoding="utf-8")
    try:
        config.write_text(keep + f"model_share: {{enabled: true, host: 127.0.0.1, port: {port}, roots: ['{real}'], hidden: ['*/Hidden-Model'], "
                          "allowed_peers: ['127.0.0.0/8']}\n", encoding="utf-8")
        deck.spawn([sys.executable, "-m", "app.model_share", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deck.wait_http(f"http://127.0.0.1:{port}/models.json", 15)
    finally:
        config.write_text(keep, encoding="utf-8")
    del settings

    def get(path: str):
        return deck.call("GET", path, port=port, raw=True)

    listing = get("/models.json")[1].decode()
    need("Open-Model" in listing and "Hidden-Model" not in listing, "一覧が設定どおりではありません")
    code, body = get(f"/files/{real.name}/Open-Model/w.gguf")
    need(code == 200 and body.startswith(b"Open-Model"), f"公開したモデルを取れません（{code}）")
    for path in ("Hidden-Model/w.gguf", "Open-Model/leak.gguf", "../data/secret.key", "%2e%2e/data/secret.key"):
        need(get(f"/files/{real.name}/{path}")[0] in (400, 403, 404), f"出してはいけない物を出しました: {path}")
    deck.hidden = [f"/files/{real.name}/{name}/w.gguf" for name in ("hidden-model", "HIDDEN-MODEL")]
    deck.share_get = get
    return "共有のサーバーを 127.0.0.1 に立て、公開したモデルを取れて、正しい名前の非公開のモデル・根の外・リンクの逃げを断ることを見た"


@probe(guard=("model-share-http",))
def model_share_case(deck: Deck) -> str:
    if not getattr(deck, "hidden", None):
        model_share(deck)
    need(not [path for path in deck.hidden if deck.share_get(path)[0] == 200], "非公開にしたモデルを、大文字小文字を変えた名前で取れました")
    return "非公開にしたモデルを、大文字小文字を変えた名前でも断った"


@probe("box-egress")
def egress_proxy(deck: Deck) -> str:
    """箱の外向きの許可リスト proxy。Unix ソケットで待ち、許した名前だけを通す。"""
    folder = Path(tempfile.mkdtemp(prefix="rc-", dir="/tmp"))       # Unix ソケットの道の長さは Mac で 103 文字まで
    try:
        path = folder / "p.sock"
        deck.spawn([sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", "claude", "--uds", str(path), "--log", str(folder / "denied.jsonl")],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deck.until(path.exists, 15, "proxy が起動しません")
        for target in ("example.com:443", "127.0.0.1:443", "api.anthropic.com:80", "localhost:443"):
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(10)
                sock.connect(str(path))
                sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                need(b" 403 " in sock.recv(200), f"許していない宛先を通しました: {target}")
        need("example.com" in deck.until(lambda: (folder / "denied.jsonl").exists() and (folder / "denied.jsonl").read_text(), 5, "断った記録がありません"),
             "断った宛先を記録していません")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    raise Partial("proxy を Unix ソケットで起こし、許可リストの外・IP 直指定・443 以外を 403 で断って記録した。箱が無いので、箱の中からの道は動かしていない")


# ------------------------------------------------------------------ launchd・道具・チーム・通知

@probe("mac-launchd-units", guard=("ui-api-core",))
def launchd_app(deck: Deck) -> str:
    """アプリの常駐を launchd で起動・停止する。登録するのは、この一時フォルダの印が付いた com.controldeck.unit.* だけ。"""
    import hashlib

    from app.applications.systemd import user_unit_dir

    script = deck.files / "app.py"
    script.write_text("import time\nprint('route-app', flush=True)\ntime.sleep(600)\n", encoding="utf-8")
    made = deck.ok("POST", "/apps", {"name": "route-check", "application_type": "python_script", "script_path": str(script),
                                     "working_directory": str(deck.files), "python_path": sys.executable})
    mark = hashlib.sha256(str(user_unit_dir()).encode()).hexdigest()[:8]        # launchd_units.Units.mark と同じ

    def labels() -> list[str]:
        listed = subprocess.run(["/bin/launchctl", "list"], capture_output=True, text=True).stdout.split()
        return [name for name in listed if name.startswith(f"com.controldeck.unit.{mark}.")]

    try:
        deck.ok("POST", f"/apps/{made['id']}/start")
        deck.until(labels, 15, "launchd に登録されません")
        deck.until(lambda: deck.ok("GET", f"/apps/{made['id']}")["runtime"]["status"] == "RUNNING", 15, "動いている状態になりません")
    finally:
        deck.call("POST", f"/apps/{made['id']}/stop")
        gone = not labels()
        deck.call("DELETE", f"/apps/{made['id']}")
    need(gone, "停止しても launchd に残っています")
    return "アプリを登録して起動すると launchd に自分の印の常駐が増え、動いている状態になり、停止で消えることを見た"


@probe("mcp-transport", "sec-mcp-token", "mcp-diagnostics", "mcp-knowledge", guard=("mcp-ops",))
def mcp(deck: Deck) -> str:
    from app.addons import agent_mcp

    code, _ = deck.call("GET", "/addons/agent-mcp/tools", anonymous=True)
    need(code == 401, f"token なしの要求を断りません（{code}）")
    need(deck.call("GET", "/addons/agent-mcp/tools", anonymous=True, headers={"Authorization": "Bearer x.y"})[0] == 401, "壊れた token で通りました")
    bearer = {"Authorization": f"Bearer {agent_mcp.issue_opencode_token(deck.user_id, 'route-check')}"}
    listed = json.dumps(deck.ok("GET", "/addons/agent-mcp/tools", headers=bearer, anonymous=True))
    need(agent_mcp.KNOWLEDGE_TOOL in listed and "control_deck.ops_restart" not in listed, "見せる道具が権限と合っていません")

    def use(name: str, arguments: dict):
        return deck.call("POST", "/addons/agent-mcp/call", {"name": name, "arguments": arguments}, headers=bearer, anonymous=True)

    for name, arguments in ((agent_mcp.DIAGNOSTICS_TOOL, {}), (agent_mcp.KNOWLEDGE_TOOL, {"query": "灯台"})):
        code, body = use(name, arguments)
        need(code == 200, f"{name} が使えません（{code} {str(body)[:160]}）")
    code, body = use("control_deck.ops_restart", {"unit": "x"})
    need(code >= 400 or "error" in str(body).lower(), "本番の操作の道具を、許可なしで使えました")
    return "token なし・壊れた token を断り、利用者に結びついた token で道具の一覧・診断・知識の検索を使えた。本番の操作の道具は見せず、呼んでも断った"


@probe("skills-folder-intake")
def skills(deck: Deck) -> str:
    folder = deck.files / "route-skill"
    folder.mkdir(exist_ok=True)
    (folder / "SKILL.md").write_text("---\nname: route-skill\ndescription: 確認用の手順\n---\n\n# 手順\n\n文字を読むだけ。\n", encoding="utf-8")
    need(deck.call("POST", "/skills/sources/folder", {"path": str(deck.root / "outside")})[0] == 400, "許した場所の外のフォルダを見られました")
    deck.ok("POST", "/skills/sources/folder", {"path": str(folder)})
    made = deck.ok("POST", "/skills/custom", {"source": "folder", "folder": str(folder)})
    result = deck.ok("POST", f"/skills/{made['id']}/intake", {})
    need(result.get("verdict") and result.get("tree_sha256"), "静的な検査の結果がありません")
    return "許した場所のフォルダのスキルを隔離の置き場へ取り込み、静的な検査の判定が出た。外のフォルダは断った"


@probe("nx-team-board", "nx-team-inject", "nx-team-checks")
def team(deck: Deck) -> str:
    sid = deck.console()
    made = deck.ok("POST", "/commander/teams", {"name": "配る班", "workdir": str(deck.files)})
    made = made.get("team", made)
    deck.ok("PUT", f"/commander/teams/{made['id']}/members", {"members": [{"kind": "session", "session_id": sid, "id": sid, "role": "developer"}]})
    task = deck.ok("POST", f"/commander/teams/{made['id']}/tasks", {"title": "合言葉を書く", "goal": "むらさき", "checks": ["test -d ."], "assignee": sid})
    task = task.get("task", task)
    base = f"/commander/teams/{made['id']}/tasks/{task['id']}"
    deck.ok("POST", f"{base}/dispatch", {})
    deck.until(lambda: "合言葉を書く" in deck.pane(sid),
               15, "仕事の文が担当の画面に届きません")
    deck.ok("PUT", f"{base}/report", {"summary": "できました"})
    row = deck.until(lambda: next((t for team in deck.ok("GET", "/commander/teams")["teams"] if team["id"] == made["id"] for t in team["tasks"]
                                   if (t.get("check") or t.get("checks_result") or {}).get("status") in ("passed", "failed", "ok", "error")), None),
                     30, "確認の命令の結果が板に出ません")
    need("passed" in json.dumps(row) or '"ok"' in json.dumps(row), f"確認の命令が通りません: {json.dumps(row, ensure_ascii=False)[:200]}")
    board = next(deck.data.rglob("teams.json"))
    need(board.stat().st_mode & 0o077 == 0, "板を他人が読めます")
    return "チームの板に仕事を作り、担当のコンソールへ文が届き、報告の後に確認の命令が作業フォルダで走って合格が板に出た。板は 0600"


@probe("nx-automation-inject")
def automation(deck: Deck) -> str:
    if not shutil.which("tmux"):
        raise NotRun("tmux がありません")
    target = deck.ok("POST", "/terminals", {})["id"]
    snippet = deck.ok("POST", "/terminal-automation/snippets", {"name": "確認", "content": "echo auto-$((40+2))"})
    code, body = deck.call("POST", "/terminal-automation/runs", {"snippet_ids": [snippet["id"]], "target_session_id": target, "working_directory": str(deck.files)})
    need(code < 300, f"定型の命令を送れません（{code} {str(body.get('detail') if isinstance(body, dict) else body)[:120]}）")
    try:
        deck.until(lambda: "auto-42" in deck.pane(target), 15, "定型の命令を実行しても、対象の Terminal に届きません")
    finally:
        deck.call("DELETE", f"/terminals/{target}")
    return "定型の命令を登録して実行し、対象の Terminal に届くことを見た"


BOX = ("nx-team-box", "box-relay-cli", "nx-team-box-outputs", "skills-deliver-box", "skills-scan-box", "skills-deep-check", "sbx-lifecycle",
       "sbx-relay-llm", "sbx-relay-mcp", "sbx-assistant-pod", "asst-opencode-serve", "sbx-box-playwright", "sbx-android-sdk", "nx-team-run")


@probe(*BOX, "box-egress")
def boxes(deck: Deck) -> str:
    """箱（ネットワークの無い隔離）を作れるか。いまの作りは podman と systemd --user が前提。"""
    missing = [name for name in ("podman", "systemd-run") if not shutil.which(name)]
    need(not missing, f"箱を作れないので動かない（{'・'.join(missing)} が無い。Mac の箱は作業中）")
    raise NotRun("箱はあるが、この道具はまだ箱の中を確かめない")


@probe("nx-claude-usage")
def usage(deck: Deck) -> str:
    target = deck.root / "usage.json"
    done = subprocess.run([sys.executable, "-I", str(BACKEND / "app/commander/statusline.py"), str(target)], text=True, capture_output=True,
                          input=json.dumps({"rate_limits": {"five_hour": {"used_percentage": 12, "resets_at": 1}}, "secret": "x"}))
    need(done.returncode == 0 and json.loads(target.read_text())["five_hour"]["used_percent"] == 12 and "secret" not in target.read_text(), "使用率を書けません")
    need(target.stat().st_mode & 0o077 == 0, "使用率のファイルを他人が読めます")
    return "statusline へ使用率を渡すと、使用率と回復の時刻だけを 0600 のファイルに書いた"


@probe(guard=("notify-channels", "notify-webpush"))
def channels(deck: Deck) -> str:
    before = len(FakeLlm.seen)
    url = f"http://127.0.0.1:{deck.llm_port}/hook"
    code, made = deck.call("POST", "/alert-channels", {"name": "内部", "channel_type": "webhook", "url": url})
    if code < 300:
        deck.call("POST", f"/alert-channels/{made['id']}/test", {})
        deck.call("DELETE", f"/alert-channels/{made['id']}")
    need(len(FakeLlm.seen) == before, "通知の宛先に内部のアドレスを書くと、そこへ送れました")
    code, _ = deck.call("POST", "/push/subscriptions", {"endpoint": f"https://127.0.0.1:{deck.llm_port}/x", "keys": {"p256dh": "x", "auth": "y"}})
    need(code >= 400, "許していない push の宛先を登録できました")
    return "通知の宛先に内部のアドレスを書いても届かず、許していない push の宛先は登録できなかった"


# ------------------------------------------------------------------ 流す・記録する

def run_probes(deck: Deck, only: str) -> dict[str, dict]:
    """{線: {"level", "how", "problems": [文], "guards": [{"ok", "how"}]}}。level は ran・failed か、動かしていなければ空。"""
    found: dict[str, dict] = {}
    for func, ids, guard_ids, part_ids in PROBES:
        if only and only not in (*ids, *guard_ids, *part_ids, func.__name__):
            continue
        level = "ran"
        try:
            how = func(deck)
        except NotRun as exc:
            print(f"—   {func.__name__}: {exc}")
            continue
        except Partial as exc:
            level, how = "guard", str(exc)
        except Exception as exc:  # noqa: BLE001 - 落ちた理由を線の証拠として残す
            if os.environ.get("ROUTE_CHECK_TRACE"):
                traceback.print_exc()
            level, how = "failed", clean(deck.root, f"{exc}" if isinstance(exc, AssertionError) else f"{type(exc).__name__}: {exc}")
        print(f"{'NG ' if level == 'failed' else 'OK '} {func.__name__}: {how}", flush=True)

        def row(route: str) -> dict:
            return found.setdefault(route, {"level": "", "how": "", "problems": [], "guards": []})

        for route in ids if level != "guard" else ():
            if row(route)["level"] != "failed":
                row(route).update(level=level, how=how)
        for route in (*guard_ids, *(ids if level == "guard" else ())):
            row(route)["guards"].append({"ok": level != "failed", "how": how})
        for route in part_ids if level == "failed" else ():
            row(route)["problems"].append(how)
    return found


def run_tests(only: str) -> dict:
    """地図が線ごとに挙げた試験のファイルを流す。{ファイル: {"passed": 件数, "failed": [名前], "skipped": 件数}}。"""
    sys.path.insert(0, str(BACKEND))
    from app import route_map_macos

    names = sorted({t.split("::")[0] for route, line in route_map_macos.lines() if not only or only == route.id for t in line.tests})
    out: dict[str, dict] = {}

    def one(name: str) -> tuple[str, dict]:
        # 短く、symlink でない場所に置く（Mac の普段の一時フォルダは長すぎて Unix ソケットを作れず、/var の下はモデルの共有の根にできない）
        with tempfile.TemporaryDirectory(prefix="rt-", dir="/private/tmp", ignore_cleanup_errors=True) as home:
            report = Path(home) / "r.xml"
            (Path(home) / "h").mkdir()
            env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "ja_JP.UTF-8", "HOME": f"{home}/h", "TMPDIR": home,
                   "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=no", f"--junitxml={report}", f"tests/{name}.py"],
                                    cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                proc.wait(TEST_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            if not report.is_file():
                return name, {"passed": 0, "failed": ["(終わりませんでした)"], "skipped": 0}
            rows: dict[str, list[str]] = {"passed": [], "failed": [], "skipped": []}
            for case in ET.parse(report).iter("testcase"):
                kinds = {child.tag for child in case}
                rows["failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"].append(case.get("name", ""))
            return name, {"passed": len(rows["passed"]), "failed": sorted(rows["failed"]), "skipped": len(rows["skipped"])}

    with ThreadPoolExecutor(3) as pool:      # 同時に流すのは 3 本まで（ほかの作業の邪魔をしない）
        for name, rows in pool.map(one, names):
            out[name] = rows
            print(f"{'NG ' if rows['failed'] else 'OK '} {name}: 合格 {rows['passed']}・失敗 {len(rows['failed'])}・飛ばし {rows['skipped']}", flush=True)
    return out


def record(found: dict, tests: dict | None, only: str) -> None:
    from app import route_map_macos

    today = datetime.date.today().isoformat()
    route_map_macos.save_evidence(found, tests, today=today, partial=bool(only))
    print(f"記録しました: {route_map_macos.EVIDENCE.relative_to(REPO)}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="deck.sh route-check", description="Mac で情報の伝達ルートを実際に動かして確かめる")
    parser.add_argument("--only", default="", help="この線（id）か、この確認（関数の名前）だけ。記録は線の id のときだけ")
    parser.add_argument("--tests", action="store_true", help="地図が挙げた試験も流す（数分）")
    parser.add_argument("--record", action="store_true", help="結果を証拠として残す（docs と画面に出る）")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--inner", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "darwin":
        print("この道具は Mac だけで使います（Linux の線は backend/tests と route-verify で見ます）", file=sys.stderr)
        return 2
    if not args.inner:       # 利用者の環境（HOME・鍵・本物の tmux）を引き継がない環境で、自分を起こし直す
        with tempfile.TemporaryDirectory(prefix="route-check-", ignore_cleanup_errors=True) as folder:
            root = Path(folder)
            env = {"PATH": f"{root}/home/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "ja_JP.UTF-8",
                   "HOME": f"{root}/home", "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "TMUX_TMPDIR": f"{root}/tmux", "PYTHONDONTWRITEBYTECODE": "1",
                   "CONTROL_DECK_CONFIG": f"{root}/config.yaml", "CONTROL_DECK_TRANSLATE_LOOP": "0", "CONTROL_DECK_ATLAS_LOOP": "0",
                   "CONTROL_DECK_NEWS_AUTO": "0", "ROUTE_CHECK_TRACE": os.environ.get("ROUTE_CHECK_TRACE", "")}
            return subprocess.run([sys.executable, __file__, *sys.argv[1:], "--inner", folder], env=env).returncode
    sys.path.insert(0, str(BACKEND))
    deck = Deck(Path(args.inner), args.port or free_port())
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeLlm)
    deck.llm_port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        deck.prepare()
        deck.start()
        found = run_probes(deck, args.only)
    finally:
        deck.stop()
        server.shutdown()
    tests = run_tests(args.only) if args.tests else None
    if args.record and args.only:       # 1 本だけのときは、その線の分だけを書く（ほかの線は、全部の確認が揃っていない）
        found = {rid: row for rid, row in found.items() if rid == args.only}
    if args.record:
        record(found, tests, args.only)
    count = {name: sum(test(row) for row in found.values()) for name, test in (
        ("動かした線", lambda r: r["level"] == "ran"), ("通らない線", lambda r: r["level"] == "failed"),
        ("一部が動かない線", lambda r: bool(r["problems"])), ("守りが抜ける線", lambda r: any(not g["ok"] for g in r["guards"])))}
    print("・".join(f"{name} {n}" for name, n in count.items()))
    return 1 if any(n for name, n in count.items() if name != "動かした線") else 0


if __name__ == "__main__":
    raise SystemExit(main())
