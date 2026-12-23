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
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.models_mgmt import gateway, large_model_lifecycle, llm_adapters, local_llm, mlx, runtime_catalog, runtime_settings, vram_gate
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform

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


def test_key_goes_only_to_our_server(managed):
    """MLX の鍵を、登録した 127.0.0.1 の口にだけ付ける。よその機械・別の口には付けず、呼び手の鍵を MLX へ渡さない。"""
    model, _ = managed
    mlx.save_instance("m", model_path=str(model), port=8100)
    key = mlx.server_key()
    assert gateway.internal_api_key("http://127.0.0.1:8100/v1", "caller-key") == key
    assert gateway._runtime_headers({"runtime": "mlx"}) == {"Authorization": f"Bearer {key}"}
    assert gateway._runtime_headers({"runtime": "llama.cpp"}) == {} and mlx.key_for("http://192.0.2.1:8100/v1") == ""
    assert gateway.internal_api_key("http://127.0.0.1:8101/v1", "caller-key") == "caller-key"


def test_outside_media_is_refused():
    """サーバーが代わりに読みに行く URL・ファイルの場所を断り、要求の中の画像は通す。"""
    def ask(kind, value):
        return {"messages": [{"role": "user", "content": [{"type": "text", "text": "x"}, {"type": kind, kind: value}]}]}

    assert mlx.refuse_outside_media(ask("image_url", {"url": "data:image/png;base64,AA"})) == ""
    for kind, value in (("image_url", {"url": "http://192.0.2.1/a.png"}), ("image_url", "/etc/hosts"), ("input_audio", {"data": "file:///a"}),
                        ("video", "/tmp/a.mp4")):
        assert "data:" in mlx.refuse_outside_media(ask(kind, value))


@pytest.mark.parametrize(("template", "effort"), [("{{ reasoning_effort }}", "low"), ("{{ reasoning_effort }}{{ enable_thinking }}", None), ("", None)])
def test_thinking_off_reaches_models_that_only_take_an_effort(managed, template, effort):
    """思考を切る口の無いモデル（Muse Glimmer など）には、切の代わりにいちばん短い強さを渡す。入のときと、ほかのモデルでは何も足さない。"""
    from app.models_mgmt.runtime_provider import MlxRuntimeProvider, RuntimeChatRequest

    model, _ = managed
    (model / "chat_template.jinja").write_text(template)
    mlx.save_instance("m", model_path=str(model), port=8100)
    off, on_ = ({"chat_template_kwargs": {"enable_thinking": value}} for value in (False, True))
    for payload in (off, on_):
        mlx.quiet_thinking(payload, alias="m")
    assert off.get("reasoning_effort") == effort and "reasoning_effort" not in on_
    request = RuntimeChatRequest(base_url="http://127.0.0.1:8100/v1", model="m", messages=[], max_tokens=10, disable_thinking=True)
    assert MlxRuntimeProvider()._payload(request, stream=False).get("reasoning_effort") == effort


def test_start_goes_through_the_shared_switch_and_never_doubles_up(managed, monkeypatch):
    """起動は共通の載せ替え（release_for）を通る。ほかのモデル（Splash など）がメモリーを空けなければ、起動せずに理由を残す。"""
    from app.models_mgmt import large_model_lifecycle, vram_gate

    model, _ = managed
    asked, started = [], []

    async def release_for(runtime, keep=""):
        asked.append(runtime)

    async def nothing():
        return None

    monkeypatch.setattr(large_model_lifecycle, "release_for", release_for)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(vram_gate, "WAIT_SECONDS", 0)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (1024 ** 3, 21 * 1024 ** 3))
    monkeypatch.setattr(vram_gate, "holders", lambda: ["splash:Qwen4"])
    monkeypatch.setattr(mlx, "start_instance", lambda alias: started.append(alias) or (True, ""))
    mlx.save_instance("m", model_path=str(model), port=8100)
    assert asyncio.run(mlx.ensure_ready("m")) is False
    assert set(asked) == {"mlx"} and not started
    assert "splash:Qwen4" in vram_gate.status("m")["vram_problem"]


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
    monkeypatch.setattr(splash, "model", lambda: None)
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
    assert list(blocks) == ["splash", "strata", "mlx", "llama", "maya"]
    assert "128GB" in blocks["maya"]["unavailable"] and blocks["maya"]["entries"] == []
    assert "unavailable" not in blocks["mlx"] and blocks["mlx"]["summary"]
    assert "AMD" in runtime_catalog.refusal(linux_entry)


def test_mlx_rows_are_pinned_and_judged_by_unified_memory(quiet_catalog, monkeypatch):
    """MLX の行は版（commit）・大きさ・確認日が揃い、32GB の Mac で載る物だけが「載る」。載らない物は取得を断る。"""
    rows = {row["id"]: row for row in on(monkeypatch, MacPlatform())["mlx"]["entries"]}
    entries = {entry.id: entry for entry in runtime_catalog.entries_for("mlx")}
    assert 8 <= len(entries) <= 15 and not any(entry.uncensored for entry in entries.values())
    for entry in entries.values():
        assert len(entry.revision) == 40 and entry.size_gib < entry.memory_gib and entry.checked and mlx._ALIAS.fullmatch(entry.id.removeprefix("mlx-"))
    assert {row["fit"] for name, row in rows.items() if name != "mlx-qwen4-35b-a3b"} == {"fits"}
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
