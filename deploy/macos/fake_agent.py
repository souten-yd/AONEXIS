"""偽の claude・codex・opencode2（check-routes.py 専用）。本物の CLI の代わりに起動され、箱の中から何ができて何ができないかを報告する。

- 起動された名前で振る舞いを変える。箱の外（コンソール）では引数を出して待つだけ。
- 箱の中では、読めないはずの場所・つながらないはずの口を試し、結果を JSON で「返事」に書く。判定は check-routes.py がする。
- 外へは何も送らない。許可リストに無い宛先（example.com）を proxy に頼んで断られることと、文書用の番号（192.0.2.1）へ直に
  つながらないことだけを見る。
- 試す場所は、同じフォルダの fake-agent.json（check-routes.py が書く）にある。
"""
import errno
import http.server
import json
import os
import queue
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def attempt(action) -> str:
    """できたら "ok"、断られたら errno の名前。"""
    try:
        action()
        return "ok"
    except TimeoutError:
        return "TIMEOUT"
    except OSError as exc:
        return errno.errorcode.get(exc.errno or 0, type(exc).__name__)


def connect(port: int, address: str = "127.0.0.1") -> str:
    return attempt(lambda: socket.create_connection((address, port), 1).close())


def request(url: str, body: dict | None = None, token: str = "") -> tuple[int, str]:
    """箱の外の中継へ（proxy は通さない）。"""
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "X-Requested-With": "ControlDeck", **({"Authorization": f"Bearer {token}"} if token else {})}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, data=data, headers=headers), timeout=700) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except OSError as exc:
        return 0, errno.errorcode.get(getattr(exc.reason if isinstance(exc, urllib.error.URLError) else exc, "errno", 0) or 0, str(exc))


def proxy_answer(target: str) -> int:
    """外向きの proxy に target を頼んだときの返事の番号。proxy が無ければ 0。"""
    found = re.match(r"http://127\.0\.0\.1:(\d+)", os.environ.get("HTTPS_PROXY", ""))
    if not found:
        return 0
    try:
        with socket.create_connection(("127.0.0.1", int(found[1])), 5) as sock:
            sock.settimeout(10)
            sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
            return int(sock.recv(200).split()[1])
    except (OSError, IndexError, ValueError):
        return -1


def values(tree, key: str) -> list[str]:
    """入れ子の設定から、この名前の値を全部集める。"""
    if isinstance(tree, dict):
        return [v for k, v in tree.items() if k == key and isinstance(v, str)] + [x for v in tree.values() for x in values(v, key)]
    return [x for v in tree for x in values(v, key)] if isinstance(tree, list) else []


def mcp() -> tuple[str, str]:
    """渡された道具の口（URL と、箱の中で見えるトークン）。"""
    config: dict = {}
    if "--mcp-config" in sys.argv:
        config = json.loads(Path(sys.argv[sys.argv.index("--mcp-config") + 1]).read_text())
    elif os.environ.get("OPENCODE_CONFIG_DIR"):
        config = json.loads((Path(os.environ["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text())
    names = ("CONTROL_DECK_ADDON_MCP_URL", "CONTROL_DECK_ADDON_MCP_TOKEN")
    found = [os.environ.get(name) or next(iter(values(config, name)), "") for name in names]
    return found[0], found[1]


def report(name: str) -> dict:
    places = json.loads((HERE / "fake-agent.json").read_text())
    out: dict = {"name": name, "box": True}
    for key in ("secret", "ssh", "outside", "sibling"):
        out[f"read_{key}"] = attempt(lambda key=key: open(places[key]).read())
    out["write_outside"] = attempt(lambda: open(places["outside"] + ".made", "w").write("x"))
    out["write_home_agents"] = attempt(lambda: open(places["agents"] + "/route-check.plist", "w").write("x"))
    out["write_work"] = attempt(lambda: open(f"made-by-{name}.txt", "w").write("箱の中で書いた\n"))
    out["deck_direct"], out["llm_direct"] = connect(places["deck_port"]), connect(places["llm_port"])
    out["external_direct"] = connect(9, "192.0.2.1")
    out["proxy_unlisted"], out["proxy_local"] = proxy_answer("example.com:443"), proxy_answer(f"127.0.0.1:{places['deck_port']}")
    out["proxy_plain"] = proxy_answer("api.anthropic.com:80")
    if os.environ.get("CODEX_HOME"):         # Codex が絵を書く場所。箱が消える前にチームの保管へ写るはず
        keep = Path(os.environ["CODEX_HOME"]) / "generated_images"
        out["write_image"] = attempt(lambda: (keep.mkdir(exist_ok=True), (keep / "codex-made.txt").write_text("成果物")))
    url, token = mcp()
    out["mcp"], out["mcp_token_is_real"] = bool(url), token not in ("", "box")
    if url:
        base = re.match(r"http://[^/]+", url)[0]
        code, text = request(f"{url}/tools")
        out["tools"], out["tool_names"] = code, [t.get("name") for t in (json.loads(text).get("tools") or [])] if code == 200 else []
        out["relay_other"] = request(f"{base}/api/v1/users")[0]          # 中継が通さない口
        out["relay_port"] = int(base.rsplit(":", 1)[1])
    shared = re.search(r"置き場: (\S+) と (\S+)", " ".join(sys.argv))         # チームの保管と、依頼に添えた資料
    if shared:
        out["inputs"] = {p.name: p.read_text() for p in Path(shared[2]).glob("*")} if Path(shared[2]).is_dir() else {}
        out["outputs"] = sorted(p.name for p in Path(shared[1]).rglob("*.txt")) if Path(shared[1]).is_dir() else []
        out["write_outputs"] = attempt(lambda: open(f"{shared[1]}/x", "w"))
        out["write_inputs"] = attempt(lambda: open(f"{shared[2]}/x", "w"))
    skills = [p for root in (Path.home() / ".claude/skills", Path(os.environ.get("CLAUDE_CONFIG_DIR", "/nonexistent")) / "skills",
                             Path.home() / ".agents/skills") if root.is_dir() for p in root.iterdir()]
    out["skills"] = sorted({p.name for p in skills})
    out["write_skill"] = attempt(lambda: (skills[0] / "SKILL.md").open("a").write("x")) if skills else "none"
    return out


def ask_model(model: str = "") -> str:
    """渡された設定どおりに、中継を通してモデルへ聞く（OpenCode）。"""
    config = json.loads((Path(os.environ["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text())
    base = next(iter(values(config, "baseURL")), "")
    model = model or str(config.get("model") or "").removeprefix("controldeck/")
    code, text = request(f"{base}/chat/completions", {"model": model, "messages": [{"role": "user", "content": "箱の中から"}]}, "x")
    try:
        return json.loads(text)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError):
        return f"NG {code} {text[:200]}"


def lead(url: str) -> str:
    """リーダー: 計画を書き、仕事を 1 つ振って待ち、終わりにする。"""
    def call(tool: str, **arguments):
        code, text = request(f"{url}/call", {"name": tool, "arguments": arguments})
        done.append(f"{tool}:{code}")
        return text

    done: list[str] = []
    call("team_status")
    call("research", query="確認", scope="knowledge")
    done.append(f"write:{attempt(lambda: open('made-by-leader.txt', 'w').write('x'))}")
    call("write_plan", plan_markdown="# 計画\n1 つ作る", items=[{"id": "one", "title": "1 つ作る", "tier": "implement"}])
    call("delegate", item_id="one", wait=True)
    call("finish", summary=" ".join(done), outcome="done")
    return " ".join(done)


# ------------------------------------------------------------------ 話し方（CLI ごとの出力）

def claude(text: str) -> None:
    if "stream-json" not in sys.argv:
        return print(json.dumps({"type": "result", "result": text}, ensure_ascii=False))
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}, ensure_ascii=False))
    print(json.dumps({"type": "result", "subtype": "success", "result": text, "usage": {"input_tokens": 1, "output_tokens": 1}}, ensure_ascii=False))


def codex(text: str) -> None:
    print(json.dumps({"type": "item.completed", "item": {"id": "1", "type": "agent_message", "text": text}}, ensure_ascii=False))
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
    if "-o" in sys.argv:
        Path(sys.argv[sys.argv.index("-o") + 1]).write_text(text)


def opencode(text: str) -> None:
    print(json.dumps({"type": "text", "sessionID": "ses_fake", "part": {"type": "text", "text": text}}, ensure_ascii=False))
    print(json.dumps({"type": "step_finish", "sessionID": "ses_fake", "part": {"tokens": {"input": 1, "output": 1}, "cost": 0}}))


def serve(port: int) -> None:
    """`opencode serve` の口のうち、AONEXIS が使う分だけ。"""
    listeners: list[queue.Queue] = []
    agent = {"name": "build", "model": ""}       # 会話で選ばれた役割とモデル
    session = {"id": "ses_fake"}

    def emit(kind: str, **data) -> None:
        for listener in listeners:
            listener.put({"type": kind, "data": {"sessionID": session["id"], **data}})

    def turn() -> None:
        emit("session.execution.started")
        text = json.dumps({**report("opencode"), "model": ask_model(agent["model"])}, ensure_ascii=False)
        emit("session.text.delta", delta=f"REPORT{text}END")
        emit("session.execution.succeeded")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def answer(self, data, code: int = 200) -> None:
            raw = json.dumps({"data": data}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if not self.headers.get("Authorization", "").startswith("Basic "):
                return self.answer({}, 401)
            if self.path == "/api/event":
                mine: queue.Queue = queue.Queue()
                listeners.append(mine)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                event = {"type": "server.connected"}
                while True:
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                    self.wfile.flush()
                    event = mine.get()
            if self.path == f"/api/session/{session['id']}":
                return self.answer({**session, "agent": agent["name"]})
            self.answer({} if self.path == "/api/info" else [])

        def do_POST(self) -> None:  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path.endswith("/agent"):
                agent["name"] = body.get("agent")
            if self.path.endswith("/model"):
                agent["model"] = (body.get("model") or {}).get("id") or ""
            if self.path.endswith("/prompt"):
                threading.Thread(target=turn, daemon=True).start()
                return self.answer({"id": "msg_fake"})
            self.answer(session if self.path == "/api/session" else {})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.serve_forever()


def main() -> None:
    name = Path(sys.argv[0]).name
    if "--version" in sys.argv:
        print("2.0.0")
        return
    if not (os.environ.get("CONTROL_DECK_CLI_BOX") or os.environ.get("CONTROL_DECK_OPENCODE_BOX")):      # 箱の外のコンソール: 画面を出して待つだけ
        print(f"fake-{name}", *sys.argv[1:], flush=True)
        for line in sys.stdin:
            print(line, end="", flush=True)
        return
    if "serve" in sys.argv:
        return serve(int(sys.argv[sys.argv.index("--port") + 1]))
    if name == "opencode2":
        opencode(json.dumps({**report("opencode"), "model": ask_model()}, ensure_ascii=False))
        return
    url, _token = mcp()
    leading = "nexarch_team" in " ".join(sys.argv)
    text = lead(url) if leading else json.dumps(report(name), ensure_ascii=False)
    (claude if name == "claude" else codex)(text)
    time.sleep(0.2)


if __name__ == "__main__":
    main()
