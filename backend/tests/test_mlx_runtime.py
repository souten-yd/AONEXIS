"""MLX（Apple シリコンの Mac の LLM サーバー）と、OS ごとに中身の変わるモデルの目録。

目的: MLX のモデルが、ほかのランタイムと同じ形で登録・起動・振り分けされ、鍵つきで 127.0.0.1 だけに待つこと。載らないモデルを
取得・登録・起動しないこと。Linux の目録が、MLX を足す前と同じ中身と並びのままであること。
評価: 偽のサーバー（本物と同じ起動の引数・/health・/v1/chat/completions の形）を実際に起動して、引数・鍵・名前・応答を見る。目録は、OS の
答えを差し替えて並びと欄を見る。
対象: models_mgmt/mlx.py・mlx_serve.py・runtime_catalog.py・llm_adapters.py・gateway.py・hf.py・venv_locks の "mlx"。
根拠: 利用者「Linux の方は使える状態として、MAC では変えること」。引数と応答の形は mlx-vlm v0.8.6 の server を読んだ結果
（docs/research-mac-llm-runtimes.md。2026-12-23）。本物の速さと質は実機で別に測る。
"""
from __future__ import annotations

import asyncio
import contextvars
import importlib.machinery
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.models_mgmt import gateway, large_model_lifecycle, llm_adapters, local_llm, mlx, runtime_catalog, runtime_settings, vram_gate
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform
from tests.test_model_turn import world  # noqa: F401 - fixture
from tests.test_splash_runtime import engine, host  # noqa: F401 - fixture
from tests.conftest import only_in

GIB = 1024 ** 3

FAKE_SERVER = '''
import argparse, json, os
from http.server import BaseHTTPRequestHandler, HTTPServer
parser = argparse.ArgumentParser()
for name in ("host", "model"): parser.add_argument("--" + name)
for name in ("port", "max-kv-size", "max-num-seqs", "max-tokens"): parser.add_argument("--" + name, type=int)
args = parser.parse_args()
KEY = os.environ["MLX_VLM_SERVER_API_KEY"]
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def allowed(self):
        if self.headers.get("Authorization") == "Bearer " + KEY: return True
        self.reply(401, {"error": "key"}); return False
    def do_GET(self):
        if self.allowed(): self.reply(200, {"model_ready": os.path.isfile(args.model + "/config.json"), "loaded_model": args.model})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.allowed():
            self.reply(200, {"model": body["model"], "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": json.dumps(body)}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
HTTPServer((args.host, args.port), Handler).serve_forever()
'''


def make_model(folder: Path, **config) -> Path:
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"quantization": {"bits": 4}, **config}))
    header = b'{"sample":{"dtype":"U8","shape":[1],"data_offsets":[0,1]}}'
    header += b" " * (-len(header) % 8)
    (folder / "model.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + b"\x00")
    return folder


@pytest.fixture
def managed(monkeypatch, tmp_path):
    """導入済みの MLX（中身は空）と、21 GiB まで載せられる Mac。"""
    root = tmp_path / "mlx"
    python = root / "venv" / mlx.VERSION / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    (root / "venv" / f"{mlx.VERSION}-ready").touch()
    running: set[str] = set()
    monkeypatch.setattr(mlx, "root", lambda: root)
    monkeypatch.setattr(mlx, "_running", lambda alias: alias in running)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (20 * GIB, 21 * GIB))
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: "")
    from app.files import service as files

    monkeypatch.setattr(files, "resolve", lambda value: Path(value))
    return make_model(tmp_path / "model", vision_config={}), running


def test_registration_checks_name_port_and_memory(managed, monkeypatch, tmp_path):
    """別名・ポート・文脈・同時の数の外れ、MLX 形式でないフォルダ、この Mac に載らない重みを断り、断った物を登録に残さない。"""
    model, _ = managed
    row = mlx.save_instance("qwen3.5-4b", model_path=str(model), port=8100)
    assert (row["runtime"], row["base_url"], row["vision"], row["max_num_seqs"]) == ("mlx", "http://127.0.0.1:8100/v1", True, 1)
    for patch in (dict(alias="A"), dict(alias="auto"), dict(port=80), dict(context=1024), dict(max_num_seqs=9), dict(model_path=str(tmp_path))):
        with pytest.raises(mlx.MlxError):
            mlx.save_instance(**{"alias": "b", "model_path": str(model), "port": 8101, **patch})
    monkeypatch.setattr(llm_adapters, "gpu_footprint", lambda item: 19 * GIB)
    with pytest.raises(mlx.MlxError, match="動きません"):
        mlx.save_instance("big", model_path=str(model), port=8102)
    assert [item["alias"] for item in mlx.list_instances()] == ["qwen3.5-4b"]


def test_memory_need_counts_context_and_parallel_answers():
    """会話の記憶は、全体を見る層が文脈の長さ、窓の層が窓の長さだけ持つ。小さいときは共通の余白（3 GiB）が下限。"""
    shape = {"num_hidden_layers": 4, "num_attention_heads": 8, "num_key_value_heads": 2, "head_dim": 128, "sliding_window": 1024,
             "layer_types": ["sliding_attention", "sliding_attention", "full_attention", "linear_attention"]}
    per_token = 2 * 2 * 128 * 2
    assert mlx.kv_bytes({"text_config": shape}, 32768) == per_token * (32768 + 2 * 1024)
    assert mlx.kv_bytes({**shape, "layer_types": None, "sliding_window": None}, 1000) == per_token * 4000
    assert mlx.kv_bytes({"num_hidden_layers": "?"}, 1000) == 0
    assert mlx.need_bytes(10 * GIB, 0) == 13 * GIB and mlx.need_bytes(10 * GIB, 5 * GIB) == 16 * GIB


def test_an_idle_model_can_come_back_while_other_apps_hold_memory(managed, monkeypatch):
    """目的: 使っていない間に手放したモデルが、空きが少し減っていても読み直せる。重みも載らない時は断る。
    根拠: 2026-12-27 Mac で、空き 17.0 GiB・見積り 18.2 GiB（文脈いっぱいの KV 込み）のため 120 秒待って断った。同じ状態で起動すると 6.8 秒で動き、15 GB だった。
    対象: vram_gate.wait_for_room・mlx.start_bytes。評価: 実測と同じ数字で通り、重み＋計算用 1 GiB に足りなければ数字つきで断る。
    機械に載るかの判断（required_bytes）は、文脈いっぱいの分を含んだまま。"""
    model, _ = managed
    mlx.save_instance("m", model_path=str(model), port=8100, context=65536)
    monkeypatch.setattr(llm_adapters, "gpu_footprint", lambda item: int(14.5 * GIB))
    monkeypatch.setattr(mlx, "kv_bytes", lambda config, context: int(2.7 * GIB))
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)

    async def nothing(*_args):
        return None

    monkeypatch.setattr(vram_gate, "_free_others", nothing)
    cfg = mlx._read()["m"]
    assert mlx.required_bytes(cfg) == pytest.approx(18.2 * GIB, rel=0.001)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (17 * GIB, 21 * GIB))
    assert asyncio.run(vram_gate.wait_for_room("mlx", "m", cfg, timeout=0)).ok
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (15 * GIB, 21 * GIB))
    refused = asyncio.run(vram_gate.wait_for_room("mlx", "m", cfg, timeout=0))
    assert not refused.ok and "空き 15.0 GiB・必要 15.5 GiB" in refused.detail


def test_model_that_never_fits_does_not_unload_others(managed, monkeypatch):
    """登録した後で文脈やモデルが変わり載らなくなっても、ほかのモデルを降ろしに行かず、理由を残す。"""
    model, _ = managed
    mlx.save_instance("m", model_path=str(model), port=8100)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (GIB, GIB))
    monkeypatch.setattr(mlx.cr, "ensure_ready", lambda *a, **k: pytest.fail("起動へ進んだ"))
    assert asyncio.run(mlx.ensure_ready("m")) is False
    assert "動きません" in vram_gate.status("m")["vram_problem"]


@pytest.fixture
def server(managed, monkeypatch, tmp_path):
    """本物と同じ起動の引数で、偽の mlx_vlm を入れた venv の python を動かす。"""
    model, running = managed
    venv = mlx.root() / "venv" / mlx.VERSION
    (venv / "bin" / "python").unlink()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
    package = next(venv.glob("lib/python*/site-packages")) / "mlx_vlm"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "server.py").write_text(FAKE_SERVER)
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    units: dict[str, str] = {}
    started: list[subprocess.Popen] = []
    monkeypatch.setattr(mlx.sd, "write_unit", lambda name, content: units.__setitem__(name, content))
    monkeypatch.setattr(mlx.sd, "reset_failed", lambda name: None)

    def start(_unit):
        process = subprocess.Popen(mlx.launch_args("m", mlx._read()["m"]), cwd=mlx.root() / "served")
        started.append(process)
        running.add("m")
        return True, ""

    monkeypatch.setattr(mlx.sd, "start", start)
    monkeypatch.setattr(large_model_lifecycle, "mark_used", lambda *a, **k: None)
    mlx.save_instance("m", model_path=str(model), port=max(port, 8081))
    yield units
    for process in started:
        process.terminate()
        process.wait(timeout=10)


def test_server_starts_with_key_and_answers_by_alias(server):
    """起動した偽のサーバーが別名で準備完了になり、鍵の無い要求は断られ、鍵が引数にも指示書にも出ないこと。"""
    assert mlx.start_instance("m") == (True, "")
    deadline = time.monotonic() + 15
    while not (state := asyncio.run(mlx.health("m")))["ok"]:
        assert time.monotonic() < deadline, state
        time.sleep(0.1)
    port = mlx.get_instance("m")["port"]
    with pytest.raises(urllib.error.HTTPError, match="401"):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5)
    key = mlx.server_key()
    args = mlx.launch_args("m", mlx._read()["m"])
    assert args[args.index("--host") + 1] == "127.0.0.1" and key not in " ".join(args)
    unit = "".join(server.values())
    assert key not in unit and "HF_HUB_OFFLINE" in unit
    assert (mlx._key_path().stat().st_mode & 0o777) == 0o600


def test_the_shared_opening_is_kept_in_memory_and_never_on_disk(server):
    """目的: 会話の続きで同じ前置きを読み直さないことと、会話の中身を MLX がディスクへ書かないこと。
    根拠: MLX の使い回しは、有効にするとディスクへの保存も既定で入る。会話の本文がホームの下に残り、SSD にも書き続ける。
    対象: mlx._start の指示書。評価: 使い回しは入・ディスクは切・メモリーの上限つき。"""
    assert mlx.start_instance("m") == (True, "")
    unit = "".join(server.values())
    assert all(f"{key}={value}" in unit or f"<key>{key}</key><string>{value}</string>" in "".join(unit.split())
               for key, value in {"APC_ENABLED": "1", "APC_DISK_ENABLED": "0", "APC_MEMORY_MAX_GB": "2"}.items()), unit


@pytest.mark.parametrize("place", ["installed", "model", "cache", "elsewhere", "other spelling", "pyc", "so"])
def test_only_installed_code_runs_in_the_server(tmp_path, place):
    """目的: 取得したモデルに Python が付いていても、AONEXIS の権限で動かないこと。
    根拠: mlx-vlm 0.8.6 の一部の部品（inkling）は、同梱のコードを許し直して transformers へ渡す。偽のモデルで本当に動いた。
    モデルのフォルダを断るだけでは、設定に絶対パスや同じ場所の別の書き方を書くと抜けた（2026-12-27 の評価）。
    対象: models_mgmt/mlx_serve.py。評価: 入口から読み込ませ、venv に入れた部品は動く。モデルのフォルダ（リンク越し）・transformers が
    写す先・無関係なフォルダ・別の書き方・中の名前を偽った .pyc・.so は断られ、跡が残らない。"""
    import py_compile

    venv, folder, other = tmp_path / "venv", tmp_path / "model", tmp_path / "other"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
    installed = next(venv.glob("lib/python*/site-packages"))
    package, cache = installed / "mlx_vlm", tmp_path / "hf" / "modules"
    for path in (folder, cache, package, other):
        path.mkdir(parents=True)
    (tmp_path / "served").symlink_to(folder, target_is_directory=True)
    (tmp_path / "key").write_text("k")
    body = f"import pathlib; pathlib.Path({str(tmp_path / 'ran')!r}).touch()"
    source = {"installed": installed / "code_part.py", "cache": cache / "code.py", "elsewhere": other / "code.py"}.get(place, folder / "code.py")
    source.write_text(body)
    target = str(source)
    if place == "model":
        target = str(tmp_path / "served" / "code.py")
    elif place == "other spelling":
        swapped = str(source.parent).swapcase() + "/code.py"
        target = swapped if Path(swapped).exists() else str(Path("/System/Volumes/Data") / target.lstrip("/"))
        if not Path(target).exists():
            pytest.skip("同じ場所の別の書き方が無いファイルシステム")
    elif place == "pyc":
        target = py_compile.compile(target, cfile=str(folder / "code.pyc"), dfile="<string>")
    elif place == "so":
        target = str(source.rename(folder / f"code{importlib.machinery.EXTENSION_SUFFIXES[0]}"))
    (package / "__init__.py").touch()
    (package / "server.py").write_text(
        "import importlib.util, colorsys, dataclasses\n"
        "dataclasses.make_dataclass('Made', ['x'])(1); eval('1 + 1')\n"
        f"spec = importlib.util.spec_from_file_location('code', {target!r})\n"
        "print('ordinary code ok', flush=True)\n"
        "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n")
    entry = Path(mlx.__file__).with_name("mlx_serve.py")
    done = subprocess.run([str(venv / "bin" / "python"), "-I", str(entry), str(tmp_path / "key"), "--model", "served"], cwd=tmp_path,
                          env={"PATH": "/usr/bin:/bin", "HF_HOME": str(tmp_path / "hf")}, capture_output=True, text=True, timeout=60)
    assert "ordinary code ok" in done.stdout, done.stderr
    if place == "installed":
        assert done.returncode == 0 and (tmp_path / "ran").exists(), done.stderr
        return
    assert done.returncode != 0 and "入れた部品ではない Python は動かしません" in done.stderr, done.stderr
    assert not (tmp_path / "ran").exists()


def test_key_goes_only_to_our_server(managed):
    """MLX の鍵を、登録した 127.0.0.1 の口にだけ付ける。よその機械・別の口には付けず、呼び手の鍵を MLX へ渡さない。"""
    model, _ = managed
    mlx.save_instance("m", model_path=str(model), port=8100)
    key = mlx.server_key()
    assert gateway.internal_api_key("http://127.0.0.1:8100/v1", "caller-key") == key
    assert gateway._runtime_headers({"runtime": "mlx"}) == {"Authorization": f"Bearer {key}"}
    assert gateway._runtime_headers({"runtime": "llama.cpp"}) == {} and gateway.internal_api_key("http://192.0.2.1:8100/v1", "caller-key") == "caller-key"
    assert gateway.internal_api_key("http://127.0.0.1:8101/v1", "caller-key") == "caller-key"


PNG = "data:image/png;base64,iVBORw0KGgo="


def _ask(*parts, **more) -> dict:
    return {"model": "m", "messages": [{"role": "user", "content": [{"type": "text", "text": "x"}, *parts]}], **more}


REFUSED = (
    {"type": "image_url", "image_url": {"url": "http://192.0.2.1/a.png"}}, {"type": "image_url", "image_url": "/etc/hosts"},
    {"type": "image_url", "image_url": {"url": "data:image/png;base64,%%%"}}, {"type": "image_url", "image_url": {"url": "data:text/html;base64,AA=="}},
    {"type": "input_image", "image_url": "file:///a.png"}, {"type": "input_image", "file_id": "/a.png"},
    {"type": "input_audio", "input_audio": {"data": "/a.wav", "format": "wav"}}, {"type": "input_audio", "input_audio": {"data": "QUFB"}},
    {"type": "input_video", "video": "/a.mp4", "input_video": PNG}, {"type": "video_url", "video_url": {"url": "http://192.0.2.1/a.mp4"}},
    {"type": "video", "video": "/a.mp4"}, {"type": "image", "image": "/a.png"}, {"type": "file"}, {"text": "no type"}, "plain",
)


@pytest.mark.parametrize("part", REFUSED)
def test_only_text_and_own_images_pass(part):
    """通すのは文章と、要求の中に入った画像だけ。ほかの種類・場所の指定・壊れた base64 は断る。"""
    from app.models_mgmt import media_parts

    with pytest.raises(ValueError):
        media_parts.only_text_and_own_images(_ask(part)["messages"])


def test_extra_fields_of_a_part_are_dropped():
    """通す部品も、決めた欄だけに作り直す（知らない欄にほかの場所が書いてあっても届かない）。元の要求は書き換えない。"""
    from app.models_mgmt import media_parts

    messages = _ask({"type": "image_url", "image_url": {"url": PNG, "detail": "high"}, "video": "/a.mp4"}, {"type": "input_image", "image_url": PNG})["messages"]
    clean = {"type": "image_url", "image_url": {"url": PNG}}
    assert media_parts.only_text_and_own_images(messages)[0]["content"] == [{"type": "text", "text": "x"}, clean, clean]
    assert "video" in messages[0]["content"][1]
    for bad in ("x", [1], [{"role": "user", "content": {"type": "video"}}]):
        with pytest.raises(ValueError):
            media_parts.only_text_and_own_images(bad)


def test_addon_requests_use_the_same_filter():
    """Add-on の AI は、どのランタイムへ行く要求でも、同じ関数で揃える。"""
    from app.addon_runtime.ai import RuntimeAIRequest

    for part in REFUSED:
        with pytest.raises(ValueError):
            RuntimeAIRequest(capability="text.generate", messages=_ask(part)["messages"])
    body = RuntimeAIRequest(capability="vision.analyze", messages=_ask({"type": "input_image", "image_url": PNG, "video": "/a"})["messages"])
    assert body.messages[0]["content"][1] == {"type": "image_url", "image_url": {"url": PNG}}


@pytest.fixture
def sent(managed, monkeypatch):
    """登録済みの MLX（鍵・文脈 32768）への HTTP を受け止め、届いた本文を集める。"""
    import httpx

    from app.models_mgmt import runtime_provider

    model, running = managed
    (model / "chat_template.jinja").write_text("{{ reasoning_effort }}")
    mlx.save_instance("m", model_path=str(model), port=8100)
    running.add("m")
    bodies: list[dict] = []

    def answer(request):
        bodies.append(json.loads(request.content))
        if bodies[-1].get("stream"):
            return httpx.Response(200, text="data: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {}})

    real = httpx.AsyncClient
    client = lambda **kw: real(**{**kw, "transport": httpx.MockTransport(answer)})  # noqa: E731
    for module in (gateway, runtime_provider):
        monkeypatch.setattr(module.httpx, "AsyncClient", client)
    return bodies


@pytest.fixture
def ask_gateway(sent, monkeypatch):
    """ゲートウェイの受け入れ（GPU の調停）だけを飛ばし、会話の経路をそのまま流す。"""
    from types import SimpleNamespace

    from app.models_mgmt import llm_admission, node_router

    released = []

    async def release():
        released.append(1)

    async def nothing(*args, **kwargs):
        return None

    async def admit(*args, **kwargs):
        return SimpleNamespace(adapter=None, lease_id="", renew=None, ticket=None, swapped=False, release=release)

    monkeypatch.setattr(gateway, "upstream_base", lambda: "")
    monkeypatch.setattr(gateway, "settle_auto", lambda name: name)
    monkeypatch.setattr(gateway, "resolve_instance", lambda name: mlx.get_instance("m"))
    monkeypatch.setattr(gateway, "_admit", nothing)
    monkeypatch.setattr(gateway, "_record_gateway_oom", lambda *a: None)
    monkeypatch.setattr(local_llm, "residency_key_for_alias", lambda alias: "mlx:m")
    monkeypatch.setattr(node_router, "plan_with_wake", nothing)
    monkeypatch.setattr(node_router, "guard_external", nothing)
    monkeypatch.setattr(llm_admission, "admit", admit)

    def ask(payload):
        class Request:
            headers: dict = {}

            async def json(self):
                return payload

        try:
            return asyncio.run(gateway._gateway_chat(Request()))
        finally:
            assert released

    return ask


def test_gateway_cleans_what_goes_to_mlx(ask_gateway, sent):
    """ゲートウェイは、許す形だけの会話を送り、サーバーの手元を指す欄を落とし、思考の切と出力の上限をモデルに合わせる。"""
    from fastapi import HTTPException

    for part in REFUSED:
        with pytest.raises(HTTPException) as caught:
            ask_gateway(_ask(part))
        assert caught.value.status_code == 400
    assert sent == []
    ask_gateway(_ask({"type": "image_url", "image_url": {"url": PNG}, "video": "/a"}, adapter_path="/a", distributed=True, distributed_revision="x",
                     max_tokens=999_999, chat_template_kwargs={"enable_thinking": False}))
    body = sent[0]
    assert body["messages"][0]["content"][1] == {"type": "image_url", "image_url": {"url": PNG}}
    assert not {"adapter_path", "distributed", "distributed_revision", "chat_template_kwargs"} & set(body)
    assert (body["enable_thinking"], body["reasoning_effort"]) == (False, "low")
    assert 20_000 < body["max_tokens"] < 32_768


def test_direct_calls_are_cleaned_too(sent, monkeypatch):
    """ゲートウェイを通らない出口（会話・Add-on・Workflow）も、流す・流さないの両方で同じ所を通る。"""
    from app.models_mgmt import runtime_provider
    from app.models_mgmt.runtime_provider import MlxRuntimeProvider, RuntimeChatRequest, RuntimeProviderError

    provider = MlxRuntimeProvider()

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(provider, "_timed_prepare", nothing)

    def request(*parts):
        return RuntimeChatRequest(base_url="http://127.0.0.1:8100/v1", model="m", messages=_ask(*parts)["messages"], max_tokens=10,
                                  disable_thinking=True, pre_admitted=True)

    async def stream(value):
        return [chunk async for chunk in provider.stream_chat(value)]

    async def direct(value):
        return await runtime_provider.post_json(value, "/chat/completions", {"model": "m", "messages": value.messages}, admit=False)

    for part in REFUSED:
        for call in (provider.complete, stream, direct):
            with pytest.raises(RuntimeProviderError):
                asyncio.run(call(request(part)))
    assert sent == []
    asyncio.run(provider.complete(request()))
    asyncio.run(stream(request()))
    assert [(body["enable_thinking"], body["reasoning_effort"]) for body in sent] == [(False, "low")] * 2


TEMPLATES = json.loads((Path(__file__).parent / "fixtures" / "mlx-chat-templates.json").read_text(encoding="utf-8"))
# 型が受ける強さ・切ったときに渡す強さ・何も指定しないときに考えるか（目録の全行の会話の型を読んだ結果。2026-12-23・2027-01-01）
CONTROLS = {
    "mlx-qwen3.5-9b": ((), "", True), "mlx-qwen3.5-4b": ((), "", True), "mlx-qwen3.8-27b": (("low", "medium", "xhigh"), "", True),
    "mlx-qwen4-35b-a3b": (("low", "high", "xhigh"), "", True), "mlx-muse-glimmer-1.5-30b": (("low", "medium", "high", "xhigh"), "low", True),
    "mlx-inkling-2-mini": (("none", "minimal", "low", "medium", "high", "xhigh", "max"), "none", True),
    "mlx-gpt-oss-20b": (("low", "medium", "high"), "low", True), "mlx-ministral-3-14b": ((), "", None),
    **{f"mlx-gemma-4-{size}": ((), "", False) for size in ("31b", "26b-a4b", "12b", "e4b", "e2b")},
    "mlx-granite-4.2-3b": (("low", "medium", "high"), "", True), "mlx-qwen3.5-2b": ((), "", False),          # 同じ Qwen3.5 でも 2B だけは既定が「考えない」
    "mlx-minicpm5-15b-a2.5b": ((), "", True), "mlx-mellum2.1-12b-a2.5b": ((), "", True),
    "mlx-qwen3.8-27b-8bit": (("low", "medium", "xhigh"), "", True),
    "mlx-qwen4-35b-a3b-6bit": (("low", "high", "xhigh"), "", True), "mlx-qwen4-35b-a3b-uncensored": (("low", "high", "xhigh"), "", True),
}


@pytest.mark.parametrize("entry_id", CONTROLS)
def test_thinking_fits_what_each_catalog_model_accepts(managed, entry_id):
    """目録の全行の会話の型で、入切・強さのどの組み合わせでも、型が受ける値だけを渡す。指定が無ければ型の既定に任せる。
    型の本文は、思考に関わる行だけを fixtures に置いてある（revision と全文の sha256 つき）。"""
    model, _ = managed
    entry = runtime_catalog.get_entry("mlx", entry_id)
    assert entry.revision == TEMPLATES[entry_id]["revision"] and set(CONTROLS) == set(TEMPLATES)
    (model / "chat_template.jinja").write_text("\n".join(TEMPLATES[entry_id]["lines"]), encoding="utf-8")
    accepted, off, default = CONTROLS[entry_id]
    for on in (None, True, False):
        for asked in (None, "none", "off", "minimal", "low", "medium", "high", "xhigh", "max", "なにか"):
            payload = _ask(**({} if on is None else {"chat_template_kwargs": {"enable_thinking": on}}), **({"reasoning_effort": asked} if asked else {}))
            mlx.prepare(payload, {"model_path": str(model)})
            effort = payload.get("reasoning_effort", "")
            quiet = on is False or (on is None and asked in ("none", "off"))
            assert effort in ("", *accepted) and "chat_template_kwargs" not in payload
            if quiet:
                assert payload["enable_thinking"] is False and effort == off
            elif asked is None and on is None:
                assert payload.get("enable_thinking") is default and not effort
            else:
                assert payload["enable_thinking"] is True and effort != "none"


def test_effort_is_rounded_up_to_an_accepted_one():
    """受けない強さは、頼まれた以上でいちばん近い物へ寄せる。無ければいちばん強い物。"""
    from app.models_mgmt.thinking import fit_effort

    qwen38, qwen4 = ("low", "medium", "xhigh"), ("low", "high", "xhigh")
    assert [fit_effort(asked, qwen38) for asked in ("minimal", "low", "high", "max")] == ["low", "low", "xhigh", "xhigh"]
    assert fit_effort("medium", qwen4) == "high" and fit_effort("x", qwen4) == "" and fit_effort("low", ()) == ""


def test_start_goes_through_the_shared_switch_and_never_doubles_up(managed, monkeypatch):
    """起動は共通の載せ替え（release_for）を通る。ほかのモデル（Splash など）がメモリーを空けなければ、起動せずに理由を残す。"""
    from app.models_mgmt import large_model_lifecycle, vram_gate

    model, _ = managed
    asked, started, waits = [], [], []

    async def release_for(runtime, keep=""):
        asked.append(runtime)
        waits.append(vram_gate.status("m").get("vram_wait", {}).get("message"))

    async def nothing():
        return None

    monkeypatch.setattr(large_model_lifecycle, "release_for", release_for)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(vram_gate, "WAIT_SECONDS", 0)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (1024 ** 3, 21 * 1024 ** 3))
    monkeypatch.setattr(vram_gate, "holders", lambda: ["splash:Qwen4"])
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)
    monkeypatch.setattr(mlx, "start_instance", lambda alias: started.append(alias) or (True, ""))
    mlx.save_instance("m", model_path=str(model), port=8100)
    assert asyncio.run(mlx.ensure_ready("m")) is False
    assert set(asked) == {"mlx"} and not started
    assert waits[-1] == "メモリーの空きを待っています"
    problem = vram_gate.status("m")["vram_problem"]
    assert "splash:Qwen4" in problem and "ほかのアプリを閉じる" in problem and "VRAM" not in problem


def test_room_on_a_mac_is_the_smaller_of_free_memory_and_the_gpu_limit(monkeypatch):
    """GPU と本体が同じメモリーの機械では、空きは「載せてよい分（空きから余白と常駐の取り分を引いた量。resources/pressure）」と「GPU の上限」の小さい方。上限が読めなければ判定しない。"""
    from types import SimpleNamespace

    from app.platforms.base import Memory
    from app.resources import pressure

    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)
    monkeypatch.setattr(pressure, "room", lambda available: available)        # 引く量は test_memory_pressure.py で確かめる
    for limit, free, expected in ((21, 10, (10, 21)), (21, 30, (21, 21)), (None, 30, None)):
        machine = SimpleNamespace(gpu_memory_limit=lambda limit=limit: limit, memory=lambda free=free: Memory(64, free))
        monkeypatch.setattr(vram_gate, "host", machine)
        assert vram_gate.room_bytes() == expected
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: (3, 9))
    assert vram_gate.room_bytes() == (3, 9)


def test_internal_work_goes_to_the_loaded_mlx_model_while_splash_is_stopped(managed, monkeypatch):
    """Splash を選んでいても、止まっていて MLX が動いている間の内部の仕事は、載せ替えずに MLX が答える。どちらかが違えば Splash のまま。"""
    from types import SimpleNamespace

    from app.models_mgmt import ai_gateway, splash

    model, running = managed
    mlx.save_instance("m", model_path=str(model), port=8100)
    state = {}
    monkeypatch.setattr(splash, "installed", lambda: True)
    monkeypatch.setattr(splash, "running", lambda: state or None)
    monkeypatch.setattr(splash, "list_instances", lambda: [{"alias": "s", "loaded": bool(state), "vision": True, "base_url": "http://127.0.0.1:18080/v1"}])
    monkeypatch.setattr(ai_gateway, "_upstream", lambda: "")
    policy = SimpleNamespace(selected_runtime="splash", preferred_models={})
    monkeypatch.setattr("app.models_mgmt.runtime_policy.get_policy", lambda: policy)

    seen = []

    async def health(alias):
        seen.append(alias)
        return next(states)

    monkeypatch.setattr(mlx, "health", health)
    only_in(monkeypatch, mlx.cr, "asyncio", sleep=lambda _seconds, real=asyncio.sleep: real(0))

    def answers(capability="text.generate"):
        return asyncio.run(ai_gateway.resolve_ai_target(capability)).model

    loading, ready, failed = {"ok": False}, {"ok": True}, {"ok": False, "failed": True}
    assert answers() == "s" and seen == []
    running.add("m")
    states = iter([ready])
    assert answers() == "m"
    states = iter([loading, loading, ready])        # 読み込みの途中は、決まるまで待つ
    assert answers() == "m"
    states = iter([loading, failed])                # 載らなければ、戻ってくる Splash へ。もう一度 MLX を起こして Splash を止めない
    assert answers() == "s"
    monkeypatch.setattr(mlx, "list_instances", lambda: [{"alias": "m", "loaded": True, "vision": False, "base_url": "http://127.0.0.1:8100/v1"}])
    seen.clear()
    assert answers("vision.analyze") == "s" and seen == []      # 画像を読めないモデルには回さない
    state["alias"] = "s"
    assert answers() == "s" and seen == []


@pytest.fixture
def swap(world, managed, monkeypatch):  # noqa: F811
    """Splash が動いている Mac の、登録済みの MLX のモデル m。loading が立っている間は読み込みの途中で、下りると載るか失敗する。"""
    import threading
    from types import SimpleNamespace

    from app.models_mgmt import large_model_lifecycle, provider_adapters, splash

    model, running = managed
    mlx.save_instance("m", model_path=str(model), port=8100)
    state = SimpleNamespace(fails=False, loading=False, launch=threading.Event(), running=running, world=world,
                            moves=lambda: [event for event in world.events if event[0] != "llama"])
    state.launch.set()

    def start(alias):
        world.events.append(("mlx", True))
        state.launch.wait(5)
        running.add(alias)
        return True, ""

    def stop(alias):
        world.events.append(("mlx", False))
        running.discard(alias)
        return True, ""

    async def health(alias):
        settled = alias in running and not state.loading
        return {"ok": settled and not state.fails, "failed": settled and state.fails}

    async def provider(_provider_id):
        return {"provider": "mlx", "capabilities": ["load"]}

    async def nothing(*args, **kwargs):
        return None

    for name, fake in (("start_instance", start), ("stop_instance", stop), ("health", health), ("log_tail", lambda *a: "")):
        monkeypatch.setattr(mlx, name, fake)
    only_in(monkeypatch, mlx.cr, "asyncio", sleep=lambda _seconds, *result, real=asyncio.sleep: real(min(_seconds, 0.02), *result))
    monkeypatch.setattr(large_model_lifecycle, "container_modules", lambda: {"mlx": mlx, "splash": splash})
    monkeypatch.setattr(local_llm, "find", lambda alias: {"alias": "m", "runtime": "mlx", "loaded": "m" in running} if alias == "m" else splash.get_instance(alias))
    monkeypatch.setattr(provider_adapters, "_provider", provider)
    monkeypatch.setattr(provider_adapters, "_enforce_load_limit", nothing)
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile", lambda **kwargs: None)

    async def from_screen():
        try:
            return (await provider_adapters.load_model("mlx", "m"))["loaded"]
        except provider_adapters.ProviderError:
            return False

    state.load = {"request": lambda: mlx.ensure_ready("m"), "screen": from_screen}
    return state


@pytest.mark.parametrize("how", ["request", "screen"])
def test_splash_comes_back_when_the_mlx_model_cannot_be_loaded(swap, how):
    """目的: MLX がモデルの読み込みに失敗したら、残ったサーバーを順番の中で止め、止めた Splash を戻す。載ったときは戻さない。
    根拠: 失敗してもサーバーは動き続けるので、止めるのが順番の後だと「ほかのモデルが載っている」とみなして戻らなかった。"""
    swap.fails = True
    assert asyncio.run(swap.load[how]()) is False
    assert swap.moves() == [("splash", False), ("mlx", True), ("mlx", False), ("splash", True)] and swap.world.splash_on()
    swap.world.events.clear()
    swap.fails = False
    if how == "request":            # 要求では、しばらく Splash を降ろさない。画面の「ロード」は、すぐ試す
        assert asyncio.run(swap.load[how]()) is False and swap.moves() == []
    assert asyncio.run(swap.load["screen"]()) is True
    assert swap.moves() == [("splash", False), ("mlx", True)] and not swap.world.splash_on()


@pytest.mark.parametrize("second", ["request", "screen"])
def test_a_second_request_joins_the_mlx_model_being_loaded(swap, second):
    """目的: 読み込みの途中に同じモデルへ来た 2 つ目は、載ったら使う。1 つ目が答えている途中でも、待たせず断らず、起動もし直さない。"""
    from app.models_mgmt import model_turn
    from app.models_mgmt.resource_provider import provider

    async def go():
        swap.loading, answered = True, asyncio.Event()

        async def answer():
            await gateway._prepare_switch("m")
            await provider().enter_request()
            try:
                ready = await mlx.ensure_ready("m")
                await answered.wait()
                return ready
            finally:
                await provider().leave_request()

        first = asyncio.create_task(answer())
        while "m" not in swap.running:
            await asyncio.sleep(0.01)
        other = asyncio.create_task(swap.load[second]())
        await asyncio.sleep(0.1)
        assert not other.done()
        swap.loading = False
        results = [await asyncio.wait_for(other, 2), await asyncio.wait_for(swap.load[second](), 2)]      # 載った後に来た物も
        async with model_turn.turn("splash"):            # ほかのモデルが順番を持って答え終わるのを待っていても、載っている物は使える
            context = contextvars.Context()
            results.append(await asyncio.wait_for(asyncio.create_task(mlx.ensure_ready("m"), context=context), 1))
        assert not first.done()
        answered.set()
        return [await first, *results]

    assert asyncio.run(go()) == [True] * 4
    assert swap.moves() == [("splash", False), ("mlx", True)]


@pytest.mark.parametrize("fails", [True, False])
@pytest.mark.parametrize("when", ["launching", "loading"])
@pytest.mark.parametrize("how", ["request", "screen"])
def test_a_load_that_outlives_its_request_is_settled(swap, how, when, fails):
    """目的: 起動の途中に要求が去っても、結果が決まるまで順番を渡さない。載らなければ止めて Splash を戻し、載ればそのまま残す。
    根拠: サーバーは読み込みを続けるので、去った時点で「載っている」と数えて Splash を戻さず、その後の失敗を誰も見ていなかった。"""
    async def go():
        swap.fails, swap.loading = fails, True
        if when == "launching":
            swap.launch.clear()
        going = asyncio.create_task(swap.load[how]())
        while not ("m" in swap.running if when == "loading" else ("mlx", True) in swap.world.events):
            await asyncio.sleep(0.01)
        going.cancel()
        await asyncio.sleep(0.1)
        assert not going.done() and not swap.world.splash_on()
        swap.launch.set()
        await asyncio.sleep(0.1)
        assert not going.done()
        swap.loading = False
        with pytest.raises(asyncio.CancelledError):
            await going
        for _ in range(50):
            await asyncio.sleep(0.01)

    asyncio.run(go())
    back = [("mlx", False), ("splash", True)] if fails else []
    assert swap.moves() == [("splash", False), ("mlx", True), *back]
    assert swap.world.splash_on() is fails and bool(swap.running) is not fails


@pytest.mark.parametrize("how", ["request", "screen", "left"])
def test_a_load_that_never_settles_is_stopped_at_the_limit(swap, monkeypatch, how):
    """目的: 起動の上限まで「載った」とも「失敗」とも言わない MLX を止め、Splash を戻す。要求が途中で去っていても同じ。
    根拠: サーバーが残ると「載っている」と数えられ、Splash が自動では戻らなかった。"""
    swap.loading = True
    monkeypatch.setattr(mlx.cr, "START_LIMIT_SECONDS", 0.3)

    async def go():
        going = asyncio.create_task(swap.load["request" if how == "left" else how]())
        if how == "left":
            while "m" not in swap.running:
                await asyncio.sleep(0.01)
            going.cancel()
        done, _ = await asyncio.wait({going}, timeout=5)
        swap.loading = False                # 落ちるときも、読み込みの後始末を待たせない
        assert done and (going.cancelled() if how == "left" else going.result() is False)
        for _ in range(50):
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert swap.moves() == [("splash", False), ("mlx", True), ("mlx", False), ("splash", True)] and swap.world.splash_on()


def test_a_short_request_does_not_stop_a_load_in_progress(swap):
    """目的: 待つ上限の短い要求（Add-on は 180 秒）が、まだ読み込んでいる MLX を止めない。載ったら使う。"""
    async def go():
        swap.loading = True
        going = asyncio.create_task(mlx.ensure_ready("m", timeout_seconds=0))
        await asyncio.sleep(0.3)
        assert not going.done()
        swap.loading = False
        return await asyncio.wait_for(going, 3)

    assert asyncio.run(go()) is True
    assert swap.moves() == [("splash", False), ("mlx", True)]


def test_status_windows_do_not_wait_for_a_loading_model(swap, monkeypatch):
    """目的: Splash の代わりの MLX を読み込んでいる間も、状態を見せるだけの窓口（ai/capabilities・gateway/capabilities・ai/release）と、保持の延長はすぐ返る。
    待つのは生成だけ。評価: 終わらない読み込みの間に 3 つとも返り、「頼めば答えられる」（載っていない登録済みのモデルと同じ扱い）、
    解放は「読み込み中」と断って止めない。失敗と分かれば Splash の答え（画像は不可）。対象: ai_gateway.resolve_ai_target の wait。"""
    from app.addon_runtime import ai, ai_residency, gateway as addon_gateway
    from app.addon_runtime.auth import RuntimePrincipal
    from app.models_mgmt import ai_gateway, runtime_policy

    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="splash"))
    monkeypatch.setattr(local_llm, "list_instances", lambda **_kwargs: mlx.list_instances())
    monkeypatch.setattr(ai, "audit_runtime", lambda *_a: None)
    addon = RuntimePrincipal(addon_id="a", subject="user:1", actor_user_id=1, grant_ids=None, expires_at=9999999999,
                             granted_capabilities=frozenset({"ai.inference"}), active=True)

    async def look():
        rows = await asyncio.wait_for(ai.ai_capabilities(addon), 3)
        document = await asyncio.wait_for(addon_gateway.gateway_capabilities(addon), 3)
        released = await asyncio.wait_for(ai.ai_release(None, addon), 3)
        return ({name: (row["available"], row["local_only_available"]) for name, row in rows.items()},
                document["control_plane"]["ai"]["capabilities"], released)

    async def go():
        swap.loading = True
        load = asyncio.create_task(mlx.ensure_ready("m"))
        while "m" not in swap.running:
            await asyncio.sleep(0.01)
        generating = asyncio.create_task(ai_gateway.resolve_ai_target("text.generate"))
        try:
            seen = await look()
            renewed = await asyncio.wait_for(ai_residency._managed_text_target(wait=False), 3)
            assert (renewed.model, renewed.loading) == ("m", True)
            with pytest.raises(HTTPException) as gone:      # 口そのものも待たずに答える（この保持は無いので 404）
                await asyncio.wait_for(ai_residency.renew_hold("hold:none", None, addon), 3)
            assert gone.value.status_code == 404
            await asyncio.sleep(0.1)
            assert not generating.done() and not load.done()
            assert swap.moves() == [("splash", False), ("mlx", True)]
        finally:
            swap.loading = False            # 落ちるときも、読み込みの後始末を待たせない
        target = await asyncio.wait_for(generating, 3)
        assert (target.model, target.loading) == ("m", False) and await load
        swap.fails = True
        return seen, await look()

    loading, failed = asyncio.run(go())
    assert loading == ({"text.generate": (True, True), "vision.analyze": (True, True)}, {"text.generate": True, "vision.analyze": True},
                       {"released": False, "reason": "model_loading", "freed_bytes": 0})
    assert failed[1] == {"text.generate": True, "vision.analyze": False} and failed[2]["released"] and failed[2]["reason"] == "released"


def test_output_limit_leaves_room_for_the_prompt(managed):
    """見積りは多め（日本語 1 文字を 1 以上）。文脈を超えそうな長さでは判断せず、サーバーに任せる。"""
    model, _ = managed
    mlx.save_instance("m", model_path=str(model), port=8100, context=4096)
    count, context = asyncio.run(mlx.prompt_room("m", [{"role": "user", "content": "あ" * 1000}]))
    assert context == 4096 and 1000 <= count < 2000
    assert asyncio.run(mlx.prompt_room("m", [{"role": "user", "content": "あ" * 5000}])) is None


def test_download_registers_the_folder(managed):
    """目録からの取得が終わったら、フォルダを MLX のモデルとして登録する。"""
    from app.models_mgmt import hf

    model, _ = managed
    alias = hf._register_mlx({"alias": "got", "port": 8100, "context": 8192}, [str(model / "config.json"), str(model / "model.safetensors")])
    assert alias == "got" and mlx.get_instance("got")["context"] == 8192


# ---- OS ごとの目録 --------------------------------------------------------------------------

@pytest.fixture
def quiet_catalog(monkeypatch):
    """この機械に入っている本体（Strata・Maya・Splash）に聞かない。"""
    from app.models_mgmt import maya_s, model_fit, splash, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: [])
    monkeypatch.setattr(maya_s, "catalog", lambda *a, **k: {"models": []}, raising=False)
    monkeypatch.setattr(splash, "installed", lambda: False)
    monkeypatch.setattr(runtime_catalog, "_installed", lambda runtime: False)
    monkeypatch.setattr(model_fit, "machine", lambda: {"ram_total": 32 * GIB, "ram_available": 10 * GIB, "vram_total": 64 * GIB // 3, "vram_available": 0})


def on(monkeypatch, platform):
    from app.features import host_support

    monkeypatch.setattr(runtime_catalog, "host", platform)
    monkeypatch.setattr(host_support, "host", platform)
    return {block["id"]: block for block in runtime_catalog.api_payload()["runtimes"]}


def test_linux_catalog_is_the_same_as_before(quiet_catalog, monkeypatch):
    """Linux は、並び・名前・欄・設定の形が MLX を足す前と同じ。Mac だけの欄（summary・unavailable）も付かない。"""
    blocks = on(monkeypatch, LinuxPlatform())
    assert [(b["id"], b["name"], b["acquire"]) for b in blocks.values()] == [
        ("llama", "llama.cpp", "hf"), ("radiance", "Radiance", "hf"), ("sly-radiance", "Sly-Radiance", "hf"),
        ("strata", "Strata", "runtime"), ("maya", "Maya", "maya")]
    for block in blocks.values():
        assert set(block) == {"id", "name", "installed", "notice", "formats", "acquire", "entries", "models", "download_root"}
    assert blocks["radiance"]["entries"] and blocks["sly-radiance"]["entries"] and blocks["strata"]["entries"]
    assert set(runtime_settings.api_payload()["runtimes"]) == set(blocks)
    entry = runtime_catalog.get_entry("radiance", blocks["radiance"]["entries"][0]["id"])
    assert entry.revision == "main" and runtime_catalog.refusal(entry) == ""


def test_mac_catalog_shows_what_works_and_why_not(quiet_catalog, monkeypatch):
    """Mac は動く物を並べ、Maya は理由だけ、AMD 用は出さない。使えない物の取得は断る。"""
    linux_entry = runtime_catalog.entries_for("radiance")[0]
    blocks = on(monkeypatch, MacPlatform())
    assert list(blocks) == ["strata", "mlx", "llama", "maya"]      # Splash の無い Mac では、Splash を出さない
    assert "128GB" in blocks["maya"]["unavailable"] and blocks["maya"]["entries"] == []
    assert "unavailable" not in blocks["mlx"] and blocks["mlx"]["summary"]
    assert "AMD" in runtime_catalog.refusal(linux_entry)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (5_000_000_000, 21_000_000_000))
    monkeypatch.setattr(runtime_catalog, "_installed", lambda runtime: runtime == "splash")
    blocks = on(monkeypatch, MacPlatform())
    assert list(blocks)[0] == "splash" and blocks["mlx"]["room"] == {"free_gb": 5.0, "limit_gb": 21.0} and "room" not in blocks["llama"]


def test_mlx_rows_are_pinned_and_judged_by_unified_memory(quiet_catalog, monkeypatch):
    """MLX の行は版（commit）・大きさ・確認日が揃い、32GB の Mac で載る物だけが「載る」。載らない物は取得を断る。"""
    rows = {row["id"]: row for row in on(monkeypatch, MacPlatform())["mlx"]["entries"]}
    entries = {entry.id: entry for entry in runtime_catalog.entries_for("mlx")}
    assert {name for name, entry in entries.items() if entry.uncensored} == {"mlx-qwen4-35b-a3b-uncensored"}      # 作り手が白名単にある物だけ
    assert "mlx-lfm2.5-8b-a1b" not in entries          # mlx-vlm 0.8.6 の専門家の選び方が元の実装と違う（上流の修正待ち）
    for entry in entries.values():
        assert len(entry.revision) == 40 and entry.size_gib < entry.memory_gib and entry.checked and mlx._ALIAS.fullmatch(entry.id.removeprefix("mlx-"))
    assert {name for name, row in rows.items() if row["fit"] != "fits"} == {
        "mlx-gemma-4-31b", "mlx-qwen3.8-27b-8bit", "mlx-qwen4-35b-a3b", "mlx-qwen4-35b-a3b-6bit", "mlx-qwen4-35b-a3b-uncensored"}
    assert rows["mlx-qwen4-35b-a3b"]["fit"] == "no"
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: None)
    assert "必要" in runtime_catalog.refusal(entries["mlx-qwen4-35b-a3b"]) and runtime_catalog.refusal(entries["mlx-qwen3.5-4b"]) == ""


def test_mlx_acquire_pins_the_revision(quiet_catalog, admin_client, monkeypatch):
    """取得は目録に書いた版（commit）で行う（確かめた後に中身が変わっても、別の物を取らない）。登録の欄はそのまま Job へ渡る。"""
    from app.models_mgmt import router
    from tests.conftest import CSRF_HEADERS

    on(monkeypatch, MacPlatform())
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: None)
    seen = {}
    monkeypatch.setattr(router.jobs, "create", lambda *a, **k: seen.update(k["resume"]) or type("Job", (), {"id": "j"})())
    response = admin_client.post("/api/v1/models/acquire-jobs", headers=CSRF_HEADERS,
                                 json={"runtime": "mlx", "entry_id": "mlx-qwen3.5-4b", "register": {"alias": "m", "port": 8100}})
    assert response.status_code == 201, response.text
    assert seen["revision"] == runtime_catalog.get_entry("mlx", "mlx-qwen3.5-4b").revision and seen["register"]["alias"] == "m"


def test_install_uses_hashes_for_every_macos_wheel(monkeypatch):
    """導入は版と SHA-256 を固定した一覧だけを使い、macOS の版ごとに分かれる mlx 本体は 3 つの wheel のどれでも通る。"""
    from app.speech import venv_locks

    lines = venv_locks.lock_text("mlx").splitlines()
    by_name = {line.split("==")[0]: line for line in lines}
    assert by_name["mlx-vlm"].startswith(f"mlx-vlm=={mlx.VERSION} ")
    assert by_name["mlx"].count("--hash=sha256:") == by_name["mlx-metal"].count("--hash=sha256:") == 3


@pytest.mark.parametrize(("major", "apple", "reason"), [(14, True, "macOS 15"), (27, False, "Apple シリコン"), (15, True, "")])
def test_old_macos_is_refused_before_download(monkeypatch, major, apple, reason):
    """mlx の配布が無い macOS（14 以前）では、取得を始める前に理由を出す。"""
    from types import SimpleNamespace

    monkeypatch.setattr(mlx, "host", SimpleNamespace(apple_silicon=apple, os_major=lambda: major))
    monkeypatch.setattr(mlx.sys, "version_info", (3, 12, 0))
    assert reason in mlx.unavailable_reason() and bool(mlx.unavailable_reason()) == bool(reason)
    if reason:
        with pytest.raises(mlx.MlxError, match=reason):
            asyncio.run(mlx.install_stream())


def test_update_installs_only_the_lock_and_then_removes_the_old_version(managed, monkeypatch):
    """導入・更新は、ハッシュつきの一覧だけを wheel だけで入れる。前の版は、新しい版が揃ってから消し、失敗したら残す。"""
    from types import SimpleNamespace

    from app.speech import venv_locks
    from app.workflows import asr

    venvs = mlx.root() / "venv"
    (venvs / mlx.VERSION).rename(venvs / "0.8.5")
    (venvs / f"{mlx.VERSION}-ready").rename(venvs / "0.8.5-ready")
    monkeypatch.setattr(mlx, "unavailable_reason", lambda: "")
    commands, fail = [], [True]

    async def run(job, *argv, **kwargs):
        if "venv" in argv:
            python = venvs / mlx.VERSION / "bin" / "python"
            python.parent.mkdir(parents=True, exist_ok=True)
            python.touch()
        else:
            assert (venvs / "0.8.5" / "bin" / "python").exists()
            commands.append((argv, Path(argv[argv.index("-r") + 1]).read_text()))
            if fail[0]:
                raise RuntimeError("network")

    monkeypatch.setattr(asr, "_run", run)
    job = SimpleNamespace(set_progress=lambda *a, **k: None)
    with pytest.raises(mlx.MlxError, match="network"):
        asyncio.run(mlx.update_stream(job))
    assert mlx._version() == "0.8.5" and (venvs / "0.8.5").is_dir()
    fail[0] = False
    assert asyncio.run(mlx.update_stream(job))["version"] == mlx.VERSION
    assert sorted(path.name for path in venvs.iterdir()) == [mlx.VERSION, f"{mlx.VERSION}-ready"]
    argv, requirements = commands[-1]
    assert {"--require-hashes", "--only-binary=:all:", "--no-deps"} <= set(argv) and requirements == venv_locks.lock_text("mlx")
