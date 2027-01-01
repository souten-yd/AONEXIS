"""Splash（Apple シリコンの Mac の LLM サーバー）が、MLX などと同じ形のランタイムとして動くこと。

目的:
(1) 手元の本体・モデル・LoRA を見つけ、取得し直さず、1 回の操作で登録できること。手元に無い物・使えない値は断ること
(2) 要求で起動し、別名で答え、止まること。鍵が引数・常駐の指示書・ログ・画面の API に出ないこと
(3) 稼働中のモデル・一覧・既定のランタイム・「自動」・個別設定に、ほかのランタイムと同じ形で出ること
(4) 止まっている間は、状態を問い合わせず、失敗も記録しないこと
(5) 前の形（推論ノードとしての登録）は 1 度だけ移し、「別の機械」の一覧に残さないこと。よその機械の登録は触らず、前の名前の要求も受けること
(6) 別の機械のモデルと同じ名前にしないこと。使うメモリーは、いつも上限で見ること。起動に失敗し続けても、ほかのモデルを降ろし続けないこと
(7) Apple シリコンの Mac 以外では、何も増えないこと
根拠: 2027-01-01 利用者「MAC で Splash を登録して欲しい。他の LLM ランタイムと同様にして」。前の形では、一覧の「Mac mini Splash」を
別の機械だと思って消すと Models からも消え、止めてある間は健康確認の失敗が何百回も記録された。(6) は同じ日の別の組の評価で見つかった。
対象: feature:models, file:backend/app/models_mgmt/splash.py, file:backend/app/models_mgmt/splash_serve.py, file:backend/app/models_mgmt/container_runtime.py, file:backend/app/models_mgmt/capacity.py, file:backend/app/main.py
評価: 本物と同じ引数だけを受ける偽のサーバーを、本物と同じ入口（splash_serve.py）で実際に起動して見る。引数と /status の形は Splash 1.9.0 を読んだ結果。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import plistlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models_mgmt import (ai_gateway, capacity, gateway, large_model_lifecycle, local_llm, mlx, nodes, provider_adapters,
                             runtime_catalog, runtime_policy, runtime_settings, splash, vram_gate)
from app.platforms import host as machine
from app.platforms import macos
from app.platforms.base import Memory
from app.platforms.linux import LinuxPlatform
from app.resources.broker import broker
from app.resources import pressure
from app.resources.devices import ResourceDevice
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture

GIB = 1024 ** 3
MODEL, ALIAS, LORA = "maker/Some-Model-GGUF:UD-Q4", "some-model", "plain-words"
INSTANCES = "/api/v1/models/splash/instances"

# 本物の serve が受ける引数だけを受ける（知らない引数・足りない値なら起動しない）
FAKE_LAUNCHER = '''
import argparse, json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
parser = argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument("command", choices=["serve"])
for name in ("offline", "announce-served-name", "language-only"): parser.add_argument("--" + name, action="store_true")
for name in ("host", "model", "served-model-name", "max-memory", "idle-release", "ple-memory", "max-cache-disk"): parser.add_argument("--" + name, required=True)
for name in ("max-cache-disk-writes", "lora"): parser.add_argument("--" + name)
for name in ("port", "max-concurrent-requests"): parser.add_argument("--" + name, type=int, required=True)
args = parser.parse_args()
assert args.max_cache_disk != "0" or args.max_cache_disk_writes is None
KEY = os.environ["SPLASH_API_KEY"]
print("started", args.model, flush=True)
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def allowed(self):
        if self.headers.get("Authorization") == "Bearer " + KEY: return True
        self.reply(401, {"error": "key"}); return False
    def do_GET(self):
        if self.allowed():
            self.reply(200, {"ready": True, "maximum_context_tokens": 40960, "memory_actual": {"current_bytes": 7},
                             "memory_governor": {"limit_bytes": 9}, "weights": {"released": False}, "env": sorted(os.environ)})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.allowed(): return
        if body["model"] != args.served_model_name: return self.reply(404, {"error": {"message": "model"}})
        if body.get("stream"):
            chunk = {"model": body["model"], "choices": [{"index": 0, "delta": {"content": "hello"}, "finish_reason": None}]}
            return self.reply(200, ("data: " + json.dumps(chunk) + "\\n\\ndata: [DONE]\\n\\n").encode(), "text/event-stream")
        self.reply(200, {"model": body["model"], "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "from-fake"}}],
                         "usage": {"prompt_tokens": 3, "completion_tokens": 2}})
HTTPServer((args.host, args.port), Handler).serve_forever()
'''


def lay_parts(base: Path) -> None:
    """導入先の決まった場所に、本体・取得済みのモデルの記録・LoRA を置く（重みは中身の無い小さな GGUF）。"""
    for version in ("1.8.0", "1.9.0"):
        home = base / "runtimes" / f"splash-{version}"
        for part in ("install", "engine", "python/bin"):
            (home / part).mkdir(parents=True)
        (home / "release.json").write_text(json.dumps({"version": version}))
        (home / "install" / "launcher.py").write_text(FAKE_LAUNCHER)
        (home / "engine" / "splash").write_text("")
        python = home / "python" / "bin" / "python3"
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
    (base / "runtimes" / "splash-9.9.9").mkdir()                # 部品の欠けた物は選ばない
    weights = base / "models" / "hf" / "blobs"
    weights.mkdir(parents=True)
    import struct

    header = b"GGUF" + struct.pack("<IQQ", 3, 0, 0)
    for name in ("target", "draft"):
        (weights / name).write_bytes(header + b"\0" * 64)
    snapshot = base / "models" / "hf" / "snapshots" / "x"
    snapshot.mkdir(parents=True)
    for name in ("target", "draft"):
        (snapshot / f"{name}.gguf").symlink_to(weights / name)
    lora = base / "models" / "lora" / LORA
    lora.mkdir(parents=True)
    (lora / "adapter_config.json").write_text("{}")
    head = b'{"sample":{"dtype":"U8","shape":[1],"data_offsets":[0,1]}}'
    head += b" " * (-len(head) % 8)
    (lora / "adapter_model.safetensors").write_bytes(len(head).to_bytes(8, "little") + head + b"\0")
    resolved = base / "runtimes" / "splash-data" / "models" / ".resolved"
    files = {"target/a.gguf": snapshot / "target.gguf", "draft/a.gguf": snapshot / "draft.gguf"}
    for index, (name, extra) in enumerate((("plain", {}), ("with-lora", {"lora/adapter_model.safetensors": lora / "adapter_model.safetensors"}))):
        (resolved / name).mkdir(parents=True)
        path = resolved / name / "model.json"
        path.write_text(json.dumps({"model": MODEL, "vision_format": "none", "files": {k: {"path": str(v)} for k, v in {**files, **extra}.items()}}))
        os.utime(path, (1000 + index, 1000 + index))
    (resolved / "broken").mkdir()
    (resolved / "broken" / "model.json").write_text("{")


@pytest.fixture()
def host(monkeypatch, tmp_path):
    """本体とモデルが置いてある Apple シリコンの Mac（21 GiB まで載せられる）。まだ何も登録していない。"""
    base = tmp_path / "install"
    lay_parts(base)
    fake = SimpleNamespace(apple_silicon=True, gpu_memory_limit=lambda: 21 * GIB, memory=lambda: Memory(total=32 * GIB, available=24 * GIB),
                           login_service=lambda name: {"running": False, "unknown": False, "autostart": False})
    monkeypatch.setattr(pressure, "reserve", lambda: 4 * GIB)
    monkeypatch.setattr(runtime_catalog, "host", macos.MacPlatform())           # 画面の並びは、どの OS で流しても Mac の物で見る
    monkeypatch.setattr(splash, "host", fake)
    monkeypatch.setattr(splash, "install_root", lambda: base)
    monkeypatch.setattr(splash, "root", lambda: tmp_path / "splash")
    for name in ("_status", "_context"):
        monkeypatch.setattr(splash, name, {})
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (20 * GIB, 21 * GIB))
    monkeypatch.setattr(runtime_policy, "_path", lambda: tmp_path / "policy.json")
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: "")
    fake.base = base
    return fake


@pytest.fixture()
def engine(host, monkeypatch):
    """登録済みで、動いている Splash。`on` を変えると、動いている・止まっているが変わる。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    state = SimpleNamespace(on=True, error="", asked=0, status={"ready": True, "waiting": 1, "active": 0, "context": 4096, "released": False})

    def turn(on):
        def change(_alias):
            if state.error:
                return False, state.error
            state.on = on
            return True, ""
        return change

    async def status(alias, *, fresh=False):
        if not state.on:
            return {}
        state.asked += 1
        return dict(state.status)

    monkeypatch.setattr(splash, "_running", lambda alias: state.on)
    monkeypatch.setattr(splash, "start_instance", turn(True))
    monkeypatch.setattr(splash, "stop_instance", turn(False))
    monkeypatch.setattr(splash, "engine_status", status)
    return state


@pytest.fixture()
def server(host, monkeypatch):
    """登録すると、偽のサーバーを本物と同じ入口・引数・環境で起動する Mac。units に常駐の指示書が残る。"""
    running: list[subprocess.Popen] = []
    made = SimpleNamespace(units={}, running=running)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        made.port = max(probe.getsockname()[1], 8081)

    def start(_unit):
        log = splash._log_path(ALIAS).open("ab")
        running.append(subprocess.Popen(splash.launch_args(ALIAS, splash._read()[ALIAS]), env=splash._environment(), stdout=log, stderr=log))
        return True, ""

    def stop(_unit):
        for process in running:
            process.terminate()
            process.wait(timeout=10)
        return True, ""

    async def nothing(*_a, **_k):
        return []

    monkeypatch.setattr(machine, "unified_memory", True, raising=False)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(splash, "_running", lambda _alias: bool(running) and running[-1].poll() is None)
    monkeypatch.setattr(splash.sd, "write_unit", made.units.__setitem__)
    monkeypatch.setattr(splash.sd, "reset_failed", lambda name: None)
    monkeypatch.setattr(splash.sd, "start", start)
    monkeypatch.setattr(splash.sd, "stop", stop)
    before = broker.devices.list()
    broker.devices.replace([ResourceDevice(id="gpu0", name="GPU", total_bytes=21 * GIB, observed_used_bytes=0),
                            ResourceDevice(id="host", name="RAM", total_bytes=32 * GIB, observed_used_bytes=0, kind="host")])
    yield made
    broker.devices.replace(before)
    stop("")


# ---- 見つける・登録する ------------------------------------------------------------------------

def test_the_parts_on_this_mac_are_found_and_registered_in_one_step(host, admin_client):
    """目的: 画面の「登録」1 回（一覧が返した値をそのまま送る）で登録でき、新しい版と、最後に使った LoRA を選ぶこと。"""
    body = admin_client.get(INSTANCES).json()
    row, = body["found"]["models"]
    assert (row["model"], row["name"], row["quantization"], row["alias"], row["lora"], row["registered"]) == (MODEL, "Some-Model", "UD-Q4", ALIAS, LORA, "")
    assert row["size_bytes"] > 0 and body["found"]["loras"] == [LORA] and splash.runtime_status()["version"] == "1.9.0"
    made = admin_client.post(INSTANCES, headers=CSRF_HEADERS, json={key: row[key] for key in ("alias", "model", "lora", "port", "max_memory")})
    assert made.status_code in (200, 201), made.text
    body = admin_client.get(INSTANCES).json()
    assert body["found"]["models"][0]["registered"] == ALIAS and len(body["instances"]) == 1
    item = body["instances"][0]
    assert (item["alias"], item["runtime"], item["loaded"], item["max_num_seqs"], item["max_memory"], item["language_only"]) == (ALIAS, "splash", False, 2, "12G", True)
    assert str(host.base) not in json.dumps(body["found"])                      # 置き場の道は、選ぶのに要らない


@pytest.mark.parametrize("patch", [
    dict(alias="A"), dict(alias="auto"), dict(port=80), dict(max_num_seqs=9), dict(model="maker/Other-GGUF:Q4"), dict(lora="../x"), dict(lora="none"),
    dict(max_memory="16"), dict(max_memory="22G"), dict(max_memory="auto"), dict(max_memory="1G --host 0.0.0.0"), dict(idle_release="5s"), dict(max_cache_disk="-1"),
    dict(max_cache_disk_writes="auto"), dict(ple_memory="x"),
])
def test_values_splash_cannot_use_are_refused(host, patch):
    """目的: 手元に無い物・使えない形の値・この Mac の上限を超えるメモリーを断り、登録に残さないこと。"""
    with pytest.raises(splash.SplashError):
        splash.save_instance(**{"alias": ALIAS, "model": MODEL, "port": 18080, **patch})
    assert splash.list_instances() == []


def test_weights_are_inspected_by_their_real_format(host, monkeypatch):
    """目的: 登録の検査が、拡張子の無い実体（Hugging Face のキャッシュ）でも、GGUF・safetensors として中を見ること。危険な中身なら登録しないこと。"""
    from app.security import malware_scan

    kinds = []
    monkeypatch.setattr(malware_scan, "record_local_registration", lambda source, results: kinds.extend(r.kind for r in results))
    splash.save_instance(ALIAS, model=MODEL, port=18080, lora=LORA)
    assert kinds.count("gguf") == 2 and "safetensors" in kinds
    (host.base / "models" / "lora" / LORA / "adapter_model.safetensors").write_bytes(b"broken")
    with pytest.raises(splash.SplashError, match="登録できませんでした"):
        splash.save_instance("other", model=MODEL, port=18081, lora=LORA)


def test_nothing_is_offered_without_the_parts(host, monkeypatch):
    """目的: 本体が無い・モデルが無い・重みが消えたときに、登録を勧めず、理由つきで断ること。"""
    (host.base / "models" / "hf" / "blobs" / "target").unlink()
    assert splash.installed() and splash.registrable() == {"models": [], "loras": [LORA]}
    with pytest.raises(splash.SplashError, match="手元にありません"):
        splash.save_instance(ALIAS, model=MODEL, port=18080)
    monkeypatch.setattr(splash, "install_root", lambda: host.base / "nowhere")
    assert not splash.installed() and splash.registrable() == {"models": [], "loras": []}
    with pytest.raises(splash.SplashError, match="runtimes/splash-"):
        splash.save_instance(ALIAS, model=MODEL, port=18080)


def test_every_setting_reaches_the_command_line(host):
    """目的: 個別設定で変えた値が、そのまま起動の引数になること。SSD を使わない指定では、書く量の上限を渡さない（本体が断るため）。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080, lora=LORA)
    args = splash.launch_args(ALIAS, splash._read()[ALIAS])
    pairs = dict(zip(args, args[1:]))
    assert (pairs["--host"], pairs["--port"], pairs["--model"], pairs["--served-model-name"]) == ("127.0.0.1", "18080", MODEL, ALIAS)
    assert (pairs["--max-memory"], pairs["--max-concurrent-requests"], pairs["--idle-release"], pairs["--max-cache-disk"],
            pairs["--max-cache-disk-writes"], pairs["--ple-memory"]) == ("12G", "2", "10m", "16G", "50G", "auto")
    assert pairs["--lora"].endswith(f"models/lora/{LORA}") and "--language-only" in args and "--offline" in args
    splash.save_instance(ALIAS, model=MODEL, port=18081, max_memory="20G", max_num_seqs=1, idle_release="off", max_cache_disk="0",
                         ple_memory="4G", replace=True)
    args = splash.launch_args(ALIAS, splash._read()[ALIAS])
    pairs = dict(zip(args, args[1:]))
    assert (pairs["--port"], pairs["--max-memory"], pairs["--max-concurrent-requests"], pairs["--idle-release"], pairs["--max-cache-disk"],
            pairs["--ple-memory"]) == ("18081", "20G", "1", "off", "0", "4G")
    assert "--max-cache-disk-writes" not in args and "--lora" not in args


def test_the_need_is_always_the_limit_even_while_the_weights_are_out(engine, monkeypatch, tmp_path):
    """目的: 予約・受け入れの見積り・下限が、いつも起動の引数の上限（既定の 12 GiB）で決まり、重みを降ろしている間の小さい使用量を覚えないこと。
    根拠: 1 GiB と覚えて 1.5 GiB の空きで起動を許し、次に 16 GiB まで使った（評価）。"""
    from app.models_mgmt import model_fit, resource_provider

    monkeypatch.setattr(model_fit, "_store_path", lambda: tmp_path / "measured.json")
    (tmp_path / "measured.json").write_text(json.dumps({f"splash:{ALIAS}": {"gpu_bytes": GIB}}))      # 前の版が覚えた値も使わない
    model_fit.reset_for_tests()
    engine.status = {**engine.status, "released": True}
    before, now = broker.devices.list(), [1000.0]
    broker.devices.replace([ResourceDevice(id="gpu0", name="GPU", total_bytes=21 * GIB, observed_used_bytes=GIB)])
    try:
        held = resource_provider.LocalLlmCapacityProvider(broker.devices, broker.telemetry, clock=lambda: now[0])
        for _ in range(3):
            assert [row.reserved_bytes for row in held.reservations()] == [12 * GIB]
            now[0] += 120
        engine.on = False
        asked = held.resource_request(ALIAS, "j").vram
        assert asked.resident_bytes == 12 * GIB and asked.minimum_bytes == 12 * GIB + GIB // 2
    finally:
        broker.devices.replace(before)
        model_fit.reset_for_tests()
    assert splash.start_bytes({"max_memory": "8G"}) == 8 * GIB


def test_only_limits_this_mac_can_hold_are_offered(host):
    """目的: 上限の選択肢に要る空きを添え、「自動」と、ほかを全部止めても載らない値を並べず、理由を出すこと。初めの値は 1 か所で決まること。"""
    from app.models_mgmt.router import SplashModelBody

    block = runtime_settings.api_payload()["runtimes"]["splash"]
    field = next(f for section in block["sections"] for f in section["fields"] if f["id"] == "max_memory")
    assert field["choices"] == ["8G", "12G", "16G", "18G", "20G"] and SplashModelBody(alias=ALIAS, model=MODEL).max_memory == splash.DEFAULT_MAX_MEMORY
    assert field["choice_labels"]["16G"] == "16 GB（空き 20 GB が必要）"
    assert "20 GB まで" in field["note"] and "自動" in field["note"]
    host.memory = lambda: Memory(total=16 * GIB, available=12 * GIB)              # GPU の上限より、機械の全メモリーの方が先に足りない
    assert splash.memory_choices()[0] == ["8G", "12G"]
    with pytest.raises(splash.SplashError, match="12.0 GB まで"):
        splash.save_instance(ALIAS, model=MODEL, port=18080, max_memory="16G")


# ---- 起動・会話・停止（偽のサーバー） ----------------------------------------------------------------

def test_a_request_starts_splash_and_is_answered_by_alias(server, admin_client):
    """目的: 登録 → 会話の要求（止まっている）→ 起動 → 別名で答える → 停止、がほかのランタイムと同じ口で通ること。"""
    assert admin_client.post(INSTANCES, headers=CSRF_HEADERS, json={"alias": ALIAS, "model": MODEL, "port": server.port, "lora": LORA}).status_code in (200, 201)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    for name, stream, text in ((ALIAS, False, "from-fake"), (ALIAS, True, "hello"), (MODEL, False, "from-fake")):      # 前のモデル名でも答える
        response = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                     json={"model": name, "stream": stream, "messages": [{"role": "user", "content": "x"}]})
        assert response.status_code == 200 and text in response.text, response.text
    assert len(server.running) == 1 and splash.running()["alias"] == ALIAS
    assert asyncio.run(splash.engine_status(ALIAS, fresh=True))["context"] == 40960
    assert splash.get_instance(ALIAS)["ctx_size"] == 40960                     # 文脈の長さは、動いているサーバーから聞く
    stopped = admin_client.post(f"{INSTANCES}/{ALIAS}/stop", headers=CSRF_HEADERS)
    assert stopped.status_code == 200 and splash.running() is None


def test_the_key_never_leaves_its_file(server, admin_client):
    """目的: 鍵が 0600 のファイルだけにあり、引数・指示書・ログ・画面の API に出ないこと。鍵の無い要求は断られること。"""
    splash.save_instance(ALIAS, model=MODEL, port=server.port)
    assert asyncio.run(splash.ensure_ready(ALIAS)) is True
    key = splash.server_key()
    assert (splash._key_path().stat().st_mode & 0o777) == 0o600 and len(key) >= 32
    unit = "".join(server.units.values())
    shown = admin_client.get(INSTANCES).text + admin_client.get("/api/v1/models/instances").text
    for place in (" ".join(splash.launch_args(ALIAS, splash._read()[ALIAS])), unit, splash.log_tail(ALIAS), shown, json.dumps(splash._environment())):
        assert key not in place
    assert "started" in splash.log_tail(ALIAS) and "HF_HUB_OFFLINE" in unit
    with pytest.raises(urllib.error.HTTPError, match="401"):
        urllib.request.urlopen(f"http://127.0.0.1:{server.port}/status", timeout=5)
    base = f"http://127.0.0.1:{server.port}/v1"
    assert gateway.internal_api_key(base, "caller-key") == key and gateway._runtime_headers({"runtime": "splash"}) == {"Authorization": f"Bearer {key}"}
    assert gateway.internal_api_key(f"http://192.0.2.1:{server.port}/v1", "caller-key") == "caller-key"
    assert key != mlx.server_key()


def test_a_splash_that_dies_while_starting_leaves_a_reason(server):
    """目的: 起動に失敗したら False で戻り、理由を読めるログが残ること。"""
    splash.save_instance(ALIAS, model=MODEL, port=server.port)
    (splash._release()[1] / "install" / "launcher.py").write_text("raise SystemExit('壊れています')")
    assert asyncio.run(splash.ensure_ready(ALIAS)) is False
    assert "壊れています" in splash.log_tail(ALIAS) and splash.running() is None
    assert "壊れています" in splash.get_instance(ALIAS)["vram_problem"]


def test_a_splash_that_keeps_failing_does_not_unload_the_others(server, monkeypatch):
    """目的: 起動に失敗したら、理由（鍵は伏せる）を残して既定の MLX を戻し、その後の要求では MLX を降ろさずに断ること。設定を直せば、また試すこと。
    根拠: 失敗し続ける Splash への要求のたびに、載っている Gemma が止まった（評価）。"""
    from app.models_mgmt import llama, model_turn
    from tests.conftest import only_in

    splash.save_instance(ALIAS, model=MODEL, port=server.port)
    launcher = splash._release()[1] / "install" / "launcher.py"
    works = launcher.read_text()
    launcher.write_text("import os; raise SystemExit('bad ' + os.environ['SPLASH_API_KEY'])")
    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="mlx"))
    gemma, moves = [True], []

    async def nothing(*_a, **_k):
        return None

    def turned(on):
        def change(_alias):
            moves.append(on)
            gemma[0] = on
            return True, ""
        return change

    async def health(_alias):
        return {"ok": gemma[0]}

    for name, fake in (("installed", lambda: True), ("_read", lambda: {"g": {"model_path": "/x", "port": 9100, "context": 4096}}),
                       ("_running", lambda _alias: gemma[0]), ("memory_problem", lambda _cfg: ""), ("start_bytes", lambda _cfg: 1),
                       ("start_instance", turned(True)), ("stop_instance", turned(False)), ("health", health)):
        monkeypatch.setattr(mlx, name, fake)
    monkeypatch.setattr(llama, "release_loaded_llms", nothing)

    async def ask():
        done = await splash.ensure_ready(ALIAS)
        while model_turn._tasks:
            await asyncio.sleep(0.02)
        return done

    assert asyncio.run(ask()) is False and moves == [False, True] and gemma == [True]
    reason = splash.get_instance(ALIAS)["vram_problem"]
    assert "bad ***" in reason and splash.server_key() not in reason
    assert asyncio.run(ask()) is False and moves == [False, True]                   # 2 回目は、降ろす前に断る
    assert "止めませんでした" in splash.get_instance(ALIAS)["vram_problem"] and len(server.running) == 1
    with pytest.raises(gateway.HTTPException) as refused:                           # ゲートウェイの載せ替えの入口でも
        asyncio.run(gateway._prepare_switch(ALIAS))
    assert refused.value.status_code == 503 and "bad ***" in refused.value.detail and moves == [False, True]
    real = time.monotonic
    only_in(monkeypatch, model_turn, "time", monotonic=lambda: real() + model_turn.FAILURE_SECONDS)
    assert asyncio.run(ask()) is False and moves == [False, True, False, True]      # 5 分たてば、また試す
    launcher.write_text(works)
    splash.save_instance(ALIAS, model=MODEL, port=server.port, max_memory="8G", replace=True)
    assert asyncio.run(ask()) is True and gemma == [False]                          # 設定を直したら、すぐ試す


def test_a_stopped_splash_is_never_asked(host, monkeypatch, caplog):
    """目的: 止まっている間は /status へ問い合わせず、失敗も記録しないこと。根拠: 前の形では、止めた後の健康確認の失敗が何百回も残った。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    monkeypatch.setattr(splash, "_running", lambda alias: False)
    monkeypatch.setattr(splash.httpx, "AsyncClient", lambda **k: pytest.fail("止まっている Splash へ問い合わせた"))
    caplog.set_level(logging.INFO)

    async def look():
        for _ in range(3):
            await capacity.snapshot()
            assert await splash.engine_status(ALIAS) == {} and await splash.occupancy() == ""
            assert (await splash.health(ALIAS))["ok"] is False

    asyncio.run(look())
    assert nodes.list_nodes() == [] and not [r for r in caplog.records if "plash" in r.getMessage()]


# ---- ほかのランタイムと同じ画面 -------------------------------------------------------------------

def _rows():
    return [e for e in asyncio.run(capacity.snapshot())["endpoints"] if e["runtime"] == "splash"]


def test_a_running_splash_is_shown_as_the_loaded_model(engine):
    """目的: Home の「稼働中のモデル」に、同時に答える数と文脈つきで出て、止めれば待機中になること。"""
    row, = _rows()
    assert (row["running_alias"], row["slots"], row["busy"], row["available"]) == (ALIAS, 2, 0, True)
    assert row["ctx_total"] == 4096
    engine.on = False
    assert all(not row["available"] and not row.get("running_alias") for row in _rows())


def test_models_list_load_and_unload(engine, admin_client):
    """目的: Models の一覧に出て、ロードとアンロードができ、失敗は理由つきで返ること。"""
    row, = admin_client.get("/api/v1/models/providers/splash/models").json()
    assert (row["id"], row["loaded"], row["details"]["quantization"]) == (ALIAS, True, "UD-Q4")
    engine.status = {**engine.status, "waiting": 0}
    path = f"/api/v1/models/providers/splash/models/{ALIAS}"
    assert admin_client.post(path + "/unload", json={}, headers=CSRF_HEADERS).status_code == 200 and not engine.on
    assert admin_client.post(path + "/load", json={}, headers=CSRF_HEADERS).status_code == 200 and engine.on
    engine.on, engine.error = False, "起動しませんでした"
    with pytest.raises(provider_adapters.ProviderError):
        asyncio.run(provider_adapters.load_model("splash", ALIAS))


def test_splash_is_a_selectable_default_runtime(engine, admin_client, monkeypatch):
    """目的: 既定のランタイムに選べ、「自動」と内部の仕事が Splash へ流れること。AMD の GPU の設定を触らないこと。登録しただけでは既定を変えないこと。"""
    from app.models_mgmt import amd_gpu

    monkeypatch.setattr(amd_gpu, "apply_profile", lambda *a, **k: pytest.fail("AMD の GPU の設定を触った"))
    assert runtime_policy.get_policy().selected_runtime != "splash"
    saved = admin_client.put("/api/v1/models/runtime-policy", json={"selected_runtime": "splash", "selected_backend": ""}, headers=CSRF_HEADERS)
    assert saved.status_code == 200, saved.text
    option = next(r for r in saved.json()["runtimes"] if r["id"] == "splash")
    assert option["selected"] and option["installed"] and option["running"]
    assert any(row["runtime"] == "splash" and row["alias"] == ALIAS for row in saved.json()["startup_models"])
    assert gateway.resolve_instance("auto")["alias"] == ALIAS
    assert asyncio.run(ai_gateway.resolve_ai_target("text.generate")).model == ALIAS
    with pytest.raises(ai_gateway.AITargetUnavailable):
        asyncio.run(ai_gateway.resolve_ai_target("vision.analyze"))


def test_settings_offer_every_value_and_the_saved_ones(engine, admin_client):
    """目的: 個別設定の欄が、起動の引数すべてを持ち、保存した値で起動の引数が変わること。形の違う値は入口で断ること。"""
    block = runtime_settings.api_payload()["runtimes"]["splash"]
    keys = json.dumps(block)
    for key in ("max_memory", "max_num_seqs", "idle_release", "max_cache_disk", "max_cache_disk_writes", "ple_memory", "language_only", "lora", "port"):
        assert f'"{key}"' in keys, key
    engine.on = False
    body = {"alias": ALIAS, "model": MODEL, "port": 18080, "max_memory": "12G", "idle_release": "2h"}
    saved = admin_client.put(f"{INSTANCES}/{ALIAS}", json=body, headers=CSRF_HEADERS)
    assert saved.status_code == 200, saved.text
    assert splash._read()[ALIAS]["max_memory"] == "12G" and splash._read()[ALIAS]["idle_release"] == "2h"
    assert admin_client.put(f"{INSTANCES}/{ALIAS}", json={**body, "max_memory": "x"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post(f"{INSTANCES}/{ALIAS}/delete", headers=CSRF_HEADERS).status_code == 200 and splash.list_instances() == []


@pytest.mark.parametrize(("status", "state"), [
    ({"waiting": 0, "active": 1}, splash.ANSWERING), ({"waiting": 1}, splash.ANSWERING), ({"ready": True}, splash.IDLE), ({}, splash.UNREADABLE)])
def test_occupancy_never_guesses(engine, status, state):
    """目的: 載せ替えのために止めてよいかを、読めないときに「空いている」としないこと。"""
    engine.status = status
    assert asyncio.run(splash.occupancy()) == state
    engine.on = False
    assert asyncio.run(splash.occupancy()) == ""


def test_status_reads_only_what_the_screen_needs():
    """目的: /status の形が欠けていても落ちず、要る値だけを取り出すこと。"""
    body = {"ready": True, "maximum_context_tokens": 8, "admission": {"waiting": 2}, "memory_actual": {"current_bytes": 3},
            "memory_governor": {"limit_bytes": 4}, "weights": {"idle_release_seconds": 600, "released": True},
            "scheduler": {"queued": 1, "prefilling": 1, "decoding": 2, "replans": 9}}
    assert splash.parse_status(body) == {"ready": True, "waiting": 2, "active": 4, "context": 8, "released": True}
    assert splash.parse_status({"weights": []})["ready"] is False and splash.parse_status("x") == {}


# ---- 前の形からの移行・ほかの OS -------------------------------------------------------------------

@pytest.fixture()
def old_node(host, monkeypatch):
    """前の形の登録（この Mac の中の口で、手元のモデルの名前を持つ「手元のノード」）。"""
    made = {"id": "n1", "name": "Mac mini Splash", "base_url": "http://127.0.0.1:18080/v1", "kind": "mac", "trust": "home_lan", "enabled": True,
            "slots": 2, "models": [MODEL]}
    rows, deleted = [made], []
    monkeypatch.setattr(nodes, "list_nodes", lambda: list(rows))
    monkeypatch.setattr(nodes, "is_hand", lambda node: node.get("trust") == "home_lan")
    monkeypatch.setattr(nodes, "delete", lambda node_id: (deleted.append(node_id), rows.clear()))
    return SimpleNamespace(row=made, rows=rows, deleted=deleted)


def test_the_old_registration_is_moved_once(old_node):
    """目的: 前の形の登録を、同じポート・同時の数・使っていた LoRA で新しい登録へ移し、「別の機械」の一覧から消すこと。2 回目は何もしないこと。"""
    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="mlx", preferred_models={"splash": MODEL, "mlx": "g"}))
    assert splash.adopt_node() == ALIAS and old_node.deleted == ["n1"]
    item, = splash.list_instances()
    assert (item["alias"], item["port"], item["max_num_seqs"], item["lora"]) == (ALIAS, 18080, 2, LORA)
    policy = runtime_policy.get_policy()
    assert (policy.selected_runtime, policy.preferred_models) == ("mlx", {"splash": ALIAS, "mlx": "g"})      # 選んだ既定は変えない
    assert splash.adopt_node() == "" and len(splash.list_instances()) == 1


def test_a_really_saved_node_is_moved_out_of_the_list(host, mocks):  # noqa: F811
    """目的: 本物の登録の形（nodes.json・健康確認で知ったモデル名）でも移り、ノードの一覧が空になること。偽の推論サーバーをノードとして登録して見る。"""
    from urllib.parse import urlsplit

    mock = mocks(models=(MODEL,))
    node = nodes.create(name="Mac mini Splash", base_url=mock.url, api_key="old-key", kind="mac", trust="home_lan", trust_ack=True, slots=2)
    asyncio.run(nodes.probe(node))
    assert nodes.get(node["id"])["models"] == [MODEL]
    assert splash.adopt_node() == ALIAS
    assert nodes.list_nodes() == [] and splash._read()[ALIAS]["port"] == urlsplit(mock.url).port and splash.server_key() != "old-key"


@pytest.mark.parametrize("state", ["running", "unknown", "autostart"])
def test_nothing_is_moved_while_the_old_job_is_alive(old_node, host, caplog, state):
    """目的: 前の形の常駐 com.controldeck.llm が動いている・状態を読めない・自動起動が入の間は移さず、理由を記録すること。
    根拠: 移すと、どの一覧にも出ない 16 GB が残り、同じポートの新しい Splash が起動できない（評価）。"""
    host.login_service = lambda name: {"running": False, "unknown": False, "autostart": False, state: name == "llm"}
    assert splash.adopt_node() == "" and old_node.deleted == [] and splash._read() == {}
    assert "com.controldeck.llm" in caplog.text


def _elsewhere(monkeypatch, *models, enabled=True):
    rows = [{"id": "pc", "name": "推論PC", "base_url": "http://192.0.2.9:8765/api/v1/llm/v1", "kind": "linux", "trust": "home_lan", "enabled": enabled,
             "slots": 0, "models": list(models)}]
    known = nodes.list_nodes()
    monkeypatch.setattr(nodes, "list_nodes", lambda: [*rows, *known])


@pytest.mark.parametrize("enabled", [True, False])
def test_a_name_used_on_another_machine_is_not_taken(host, monkeypatch, enabled):
    """目的: 別の機械（切の物も）が同じ名前のモデルを持つとき、この機械の Splash と分かる名前を勧め、同じ名前の手での登録は理由つきで断ること。
    根拠: 名前だけで振り分けるので、同じ名前だと、推論 PC のモデルへの要求が Splash を起こした（評価）。"""
    _elsewhere(monkeypatch, ALIAS, enabled=enabled)
    assert splash.registrable()["models"][0]["alias"] == f"splash-{ALIAS}"
    with pytest.raises(splash.SplashError, match="推論PC"):
        splash.save_instance(ALIAS, model=MODEL, port=18080)
    splash.save_instance(f"splash-{ALIAS}", model=MODEL, port=18080)
    assert splash.suggested_alias(MODEL) == f"splash-{ALIAS}-2"
    splash.save_instance(f"splash-{ALIAS}", model=MODEL, port=18081, replace=True)          # 登録済みの物の変更は断らない


def test_an_mlx_name_is_checked_before_the_download(host, monkeypatch, admin_client):
    """目的: MLX の登録も同じ所で断り、目録からの取得は、何 GB も取る前に断ること。"""
    _elsewhere(monkeypatch, "gemma")
    with pytest.raises(mlx.MlxError, match="推論PC"):
        mlx.cr.register("mlx", "gemma", {"port": 18090}, replace=False, read=dict, write=lambda items: None, running=lambda alias: False,
                        error=mlx.MlxError, label="MLX", lifecycle_keys=())
    entry = SimpleNamespace(supported=True, acquire="hf", repo="a/b", format="mlx", files=(), quantization="4bit", family="")
    monkeypatch.setattr(runtime_catalog, "get_entry", lambda *a: entry)
    monkeypatch.setattr(runtime_catalog, "refusal", lambda _entry: "")
    answer = admin_client.post("/api/v1/models/acquire-jobs", headers=CSRF_HEADERS, json={"runtime": "mlx", "entry_id": "x", "register": {"alias": "gemma"}})
    assert answer.status_code == 422 and "推論PC" in answer.text


def test_the_move_picks_a_free_name_and_port(old_node, monkeypatch):
    """目的: 名前かポートがふさがっていても、空いている物で移り、起動のたびに失敗し続けないこと。"""
    _elsewhere(monkeypatch, ALIAS)
    monkeypatch.setattr(mlx, "installed", lambda: True)
    monkeypatch.setattr(mlx, "list_instances", lambda: [{"alias": f"splash-{ALIAS}", "runtime": "mlx", "role": "llm", "port": 18080, "loaded": False}])
    monkeypatch.setattr(local_llm, "endpoint_ports", lambda: {18080, 8100})
    assert splash.adopt_node() == f"splash-{ALIAS}-2" and old_node.deleted == ["n1"]
    assert splash._read()[f"splash-{ALIAS}-2"]["port"] == 8101


def test_the_old_model_name_still_reaches_splash(old_node, monkeypatch):
    """目的: 会話などが覚えている前のモデル名への要求が、既定のモデルでなく、移した登録へつながること。知らない名前は今までどおり。"""
    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="mlx"))
    assert splash.adopt_node() == ALIAS
    real = splash.list_instances
    gemma = {"alias": "gemma", "runtime": "mlx", "role": "llm", "port": 8100, "loaded": True, "weights_ok": True}
    monkeypatch.setattr(local_llm, "list_instances", lambda **_k: [gemma, *({**item, "weights_ok": True} for item in real())])
    assert gateway.resolve_instance(MODEL)["alias"] == ALIAS and gateway.resolve_instance("auto")["alias"] == "gemma"
    assert gateway.resolve_instance("maker/Unknown:Q4")["alias"] == "gemma"


def test_uses_that_pointed_at_the_old_node_stay_on_this_machine(host, mocks):  # noqa: F811
    """目的: 前の形の Splash を指していた用途の割り当てが、移した後に行き先を失わず、この機械で答えること。ほかの機械の候補は残すこと。
    根拠: 登録を消すだけだと、「その機械だけ」の用途が、候補の無いまま 503 を返し続ける。"""
    from app.models_mgmt import node_router, usage_placement

    mock, other = mocks(models=(MODEL,)), mocks(models=("big",))
    node = nodes.create(name="Mac mini Splash", base_url=mock.url, api_key="k", kind="mac", trust="home_lan", trust_ack=True, slots=2)
    pc = nodes.create(name="PC", base_url=other.url, api_key="k", kind="linux", trust="home_lan", trust_ack=True, slots=2)
    for row in (node, pc):
        asyncio.run(nodes.probe(row))
    usage_placement.set_placement("assistant", "only", node["id"], MODEL)
    usage_placement.set_placement("nexarch", "prefer", node["id"], MODEL)
    usage_placement.set_chain("workflow", [{"node": pc["id"], "model": "big"}, {"node": node["id"], "model": MODEL}], "wait")
    assert splash.adopt_node() == ALIAS
    assert usage_placement.resolve("assistant")["mode"] == "local" and usage_placement.resolve("nexarch")["mode"] == "auto"
    kept = usage_placement.resolve("workflow")
    assert [item["node"] for item in kept["chain"]] == [pc["id"]] and kept["last"] == "local"
    assert node_router.plan_sync("auto", "chat", False, usage="assistant") is None                    # この機械へ


def test_a_splash_that_was_the_unsaved_default_stays_the_default(old_node):
    """目的: 既定を選んだことの無い環境では、前の形の既定（Splash）が移行の後も続くこと。"""
    assert splash.adopt_node() == ALIAS and runtime_policy.get_policy().selected_runtime == "splash"


@pytest.mark.parametrize("change", ["linux", "another-machine", "untrusted", "not-mac", "unknown-model", "no-parts"])
def test_other_registrations_are_left_alone(old_node, host, monkeypatch, change):
    """目的: よその機械・手元と認めていない物・知らないモデルの登録を消さないこと。本体が見つからない間も残すこと。"""
    patch = {"another-machine": {"base_url": "http://192.0.2.7:18080/v1"}, "untrusted": {"trust": "cloud"}, "not-mac": {"kind": "linux"},
             "unknown-model": {"models": ["other"]}}.get(change, {})
    old_node.rows[0] = {**old_node.row, **patch}
    if change == "linux":
        host.apple_silicon = False
    if change == "no-parts":
        monkeypatch.setattr(splash, "install_root", lambda: host.base / "nowhere")
    assert splash.adopt_node() == "" and old_node.deleted == [] and splash._read() == {}


def test_nothing_is_added_on_other_machines(host, monkeypatch, admin_client):
    """目的: Apple シリコンの Mac 以外では、選択肢にも一覧にも出ず、登録も既定にもできないこと。"""
    host.apple_silicon = False
    assert not splash.installed() and splash.registrable() == {"models": [], "loras": []} and _rows() == []
    assert "splash" not in runtime_settings.api_payload()["runtimes"]
    monkeypatch.setattr(runtime_catalog, "host", LinuxPlatform())
    assert "splash" not in runtime_settings.api_payload()["runtimes"] and "splash" not in {row["id"] for row in runtime_catalog.host_runtimes()}
    assert all(r["id"] != "splash" for r in asyncio.run(runtime_policy.environment())["runtimes"])
    with pytest.raises(ValueError):
        asyncio.run(runtime_policy.apply_selection(runtime_policy.RuntimePolicy(selected_runtime="splash")))
    assert admin_client.post(INSTANCES, headers=CSRF_HEADERS, json={"alias": ALIAS, "model": MODEL, "port": 18080}).status_code == 422


# ---- 載せ替え -------------------------------------------------------------------------------

def test_starting_another_large_model_stops_splash_unless_it_is_answering(engine, monkeypatch):
    """目的: Strata などを載せる前に Splash を止め、2 つの大きなモデルを同時に載せないこと。答えている途中・「アイドルで止めない」なら断ること。
    根拠: 32GB の Mac では、Splash と Strata のモデルは同時に載らない。"""
    from app.models_mgmt import llama, model_turn

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(machine, "unified_memory", True, raising=False)
    monkeypatch.setattr(model_turn, "ANSWER_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(model_turn, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(llama, "release_loaded_llms", nothing)
    with pytest.raises(RuntimeError, match="答えている途中"):        # engine_status の waiting=1
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert engine.on
    engine.status = {"ready": True, "waiting": 0}
    real = splash._present
    monkeypatch.setattr(splash, "_present", lambda alias, cfg: {**real(alias, cfg), "idle_exclude": True})
    with pytest.raises(RuntimeError, match="アイドルで止めない"):
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert engine.on
    monkeypatch.setattr(splash, "_present", real)
    asyncio.run(large_model_lifecycle.release_for("strata"))
    assert not engine.on


@pytest.mark.parametrize(("available", "stops"), [(1 << 40, []), (1, ["llama.cpp"])])
def test_a_llama_model_stops_splash_only_when_memory_is_short(engine, monkeypatch, tmp_path, available, stops):
    """目的: 小さな llama.cpp のモデルは Splash と並べ、空きに収まらないときだけ Splash を降ろすこと。"""
    from app.platforms.base import Memory

    model = tmp_path / "m.gguf"
    model.write_bytes(b"x" * 100)
    freed = []

    async def release(runtime, **_k):
        freed.append(runtime)

    async def nothing(*_a, **_k):
        return True

    monkeypatch.setattr(large_model_lifecycle, "release_for", release)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(large_model_lifecycle, "_wait_idle_requests", nothing)
    monkeypatch.setattr(large_model_lifecycle, "_loaded_models", lambda: [("splash", splash.get_instance(ALIAS))])
    monkeypatch.setattr(machine, "memory", lambda: Memory(total=1 << 40, available=available), raising=False)
    monkeypatch.setattr(local_llm, "find", lambda _a: {"runtime": "llama.cpp", "loaded": False, "model_path": str(model)})
    asyncio.run(large_model_lifecycle.prepare_switch("m"))
    assert freed == stops


# ---- Mac の常駐の状態・GPU（読むだけ） ------------------------------------------------------------

def test_mac_service_state_only_reads_our_parts(monkeypatch, tmp_path):
    """目的: 常駐の状態の読み取りが AONEXIS の部品の名前だけを受け、隔離した環境では操作できない物として見せること。"""
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    (agents / "com.controldeck.web.plist").write_text("x")
    real = macos._agent

    def run(*argv, timeout=5.0):
        return (0, "\tpid = 42\n") if argv[1] == "print" else (0, '"com.controldeck.web" => disabled')

    monkeypatch.setattr(macos, "_agent", lambda name: (*real(name)[:2], agents / f"{real(name)[1]}.plist"))
    monkeypatch.setattr(macos, "_run", run)
    monkeypatch.setattr(macos, "_isolated", lambda: False)
    mac = macos.MacPlatform()
    assert mac.login_service("web") == {"installed": True, "operable": True, "running": True, "pid": 42, "autostart": False, "unknown": False}
    assert mac.login_service("other")["installed"] is False
    monkeypatch.setattr(macos, "_isolated", lambda: True)
    assert mac.login_service("web")["operable"] is False
    for bad in ("../x", "com.apple.x", "", "A"):
        with pytest.raises(ValueError):
            real(bad)


def test_the_gpu_of_a_mac_is_read_without_extra_tools(monkeypatch):
    """目的: Mac の GPU の使用率・メモリー・温度を、追加の道具なしで読めること。読めなければ None。"""
    stats = {"Device Utilization %": 33, "In use system memory": 1234}
    monkeypatch.setattr(macos.smc, "sensors", type("S", (), {"hottest": staticmethod(lambda places: {macos.smc.GPU: 47.5}[places])}))
    monkeypatch.setattr(macos, "_run", lambda *a, **k: (0, plistlib.dumps([{"model": "Apple GPU X", "PerformanceStatistics": stats}]).decode()))
    sample = macos.MacPlatform().gpu()
    assert (sample["name"], sample["utilization_percent"], sample["vram_used_bytes"]) == ("Apple GPU X", 33, 1234)
    assert sample["vram_total_bytes"] > 0 and sample["temperature_c"] == 47.5
    for broken in ((1, ""), (0, "junk"), (0, plistlib.dumps([]).decode())):
        monkeypatch.setattr(macos, "_run", lambda *a, _b=broken, **k: _b)
        assert macos.MacPlatform().gpu() is None
