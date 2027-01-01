"""ローカル LLM ランタイムの Adapter（登録表）が、散らばっていた決め打ちと同じ値を返すことを守る。

目的: 統合の計画の段 2（docs/PLAN-llm-gateway-unification.md）は「既存を包むだけ・振る舞いを変えない」。
  (1) GPU の抱え量（28GiB の決め打ち 3 か所を Adapter へ寄せた）が以前の値と一致する。
  (2) 実エンドポイントの形（Strata だけ上流のモデル名が "strata"）が gateway の以前の規則と一致する。
  (3) ゲートウェイが出力を縮める（prompt_room）のは Maya-S と Sly-Radiance だけ、のまま。
  (4) 管理外の宛先の扱いの違い（local_llm は False、llama は True、runtime_lifecycle は素通し）を固定する。
根拠: 2026-11-29 の棚卸し（ランタイム 1 つを足すのに 14〜16 か所、28GiB が 3〜4 か所）と、段 1 の
  「管理外の扱いの違いを呼び出し側で揃える」注意。揃え方が黙って変わると、停止中の Strata・Maya を起こす道や
  管理外（クラウド）を素通しする道が壊れる。
"""
import asyncio

import pytest

from app.models_mgmt import llama, llm_adapters, local_llm, maya_s, radiance, runtime_lifecycle, sly_radiance
from app.models_mgmt.container_runtime import CONTAINER_RUNTIMES
from app.models_mgmt.resource_provider import LocalLlmCapacityProvider
from app.resources.devices import fake_devices
from app.resources.telemetry import ResourceTelemetry

GIB = 1024**3


def test_registry_covers_every_managed_runtime():
    managed = {a.runtime for a in llm_adapters.adapters(managed_only=True)}
    assert managed == set(local_llm.RUNTIMES)
    assert llm_adapters.get("ollama") is None  # 撤去済み（2026-12-19）
    assert local_llm.adapter_for("llama.cpp") is llm_adapters.get("llama.cpp")
    assert local_llm.adapter_for("nope") is None
    assert all(llm_adapters.is_large(r) for r in CONTAINER_RUNTIMES)


@pytest.mark.parametrize("runtime", ["strata", "maya-s", "radiance", "sly-radiance"])
def test_large_runtimes_keep_the_old_28gib_value(runtime, tmp_path):
    weights = tmp_path / "w.gguf"
    weights.write_bytes(b"x" * 10)
    instance = {"runtime": runtime, "model_path": str(weights)}
    assert llm_adapters.LARGE_RUNTIME_BYTES == 28 * GIB
    assert llm_adapters.gpu_footprint(instance) == 28 * GIB
    assert llm_adapters.gpu_footprint(instance, include_mmproj=False) == 28 * GIB


def test_llama_and_unknown_footprint_is_the_weight_file_size(tmp_path):
    model, proj = tmp_path / "m.gguf", tmp_path / "p.gguf"
    model.write_bytes(b"x" * 100)
    proj.write_bytes(b"x" * 7)
    base = {"model_path": str(model), "mmproj_path": str(proj)}
    for runtime in ("llama.cpp", "unregistered"):
        item = {**base, "runtime": runtime}
        assert llm_adapters.gpu_footprint(item) == 107           # resource_request の以前の数え方（mmproj 込み）
        assert llm_adapters.gpu_footprint(item, include_mmproj=False) == 100  # reservations の以前の数え方
    assert llm_adapters.gpu_footprint({"runtime": "llama.cpp", "model_path": "/no/such"}) == 0


def _provider(total=32 * GIB):
    return LocalLlmCapacityProvider(fake_devices(total), ResourceTelemetry())


def test_provider_resource_request_and_reservations_use_the_same_numbers_as_before(monkeypatch):
    items = {
        "s": {"alias": "s", "runtime": "strata", "loaded": False, "port": 1},
        "m": {"alias": "m", "runtime": "maya-s", "loaded": True, "port": 2},
    }
    monkeypatch.setattr(local_llm, "get_instance", lambda alias: items[alias])
    monkeypatch.setattr(local_llm, "find", lambda alias: items[alias])
    monkeypatch.setattr(local_llm, "residency_key", lambda item: "k:" + item["alias"])
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [items["m"]])
    provider = _provider()
    request = provider.resource_request("s", "job")
    assert request.vram.resident_bytes == 28 * GIB            # 未ロード: 28GiB を常駐の見積りに
    assert request.vram.execution_peak_bytes == 32 * GIB - 512 * 1024 * 1024  # 空きに合わせて縮む（以前と同じ式）
    reserved = provider.reservations()
    assert [r.reserved_bytes for r in reserved] == [28 * GIB]  # 実測 0 → 固定の目安（min(28GiB, 総量)）
    small = _provider(total=16 * GIB).reservations()
    assert [r.reserved_bytes for r in small] == [16 * GIB]



def test_resource_request_uses_the_runtime_from_find_when_the_registration_lacks_it(monkeypatch):
    """目的: 登録（get_instance）に runtime が無くても、稼働の一覧（find）の runtime で llama.cpp の見積り（lazy の
    テンソルを差し引く・#934）を使う。根拠: 2026-12-05、補わずに一般の計算へ回り、Qwen4-35B-A3B（ファイル 36GB・
    lazy の PLE を除くと約 22GiB）を 34.4GiB と見積もって総量 31.9GiB の GPU で断り続けた。"""
    from app.models_mgmt import gguf_tensors
    registration = {"alias": "q", "model_path": "/m.gguf", "loaded": False, "port": 1}      # runtime なし
    running = {**registration, "runtime": "llama.cpp"}
    monkeypatch.setattr(local_llm, "get_instance", lambda alias: registration)
    monkeypatch.setattr(local_llm, "find", lambda alias: running)
    monkeypatch.setattr(local_llm, "residency_key", lambda item: "k:q")
    monkeypatch.setattr(llm_adapters, "file_bytes", lambda inst, keys: 36 * GIB if "model_path" in keys else 0)
    monkeypatch.setattr(gguf_tensors, "lazy_tensor_bytes", lambda path: 14 * GIB)
    request = _provider().resource_request("q", "job")
    assert request.vram.resident_bytes == 22 * GIB              # 36 − 14（llama.cpp の見積り）。補わないと 36


def test_chat_endpoint_matches_the_old_gateway_rule(monkeypatch):
    for runtime in local_llm.RUNTIMES:
        instance = {"alias": "a-" + runtime, "runtime": runtime, "port": 8123}
        old = ("http://127.0.0.1:8123/v1", "strata" if runtime == "strata" else "a-" + runtime)
        assert llm_adapters.get(runtime).chat_endpoint(instance) == old
        # gateway.resolve_internal_target は resolve_instance の結果をそのまま同じ形へ解く
        from app.models_mgmt import gateway
        monkeypatch.setattr(gateway, "resolve_instance", lambda model, i=instance: i)
        monkeypatch.setattr(gateway, "upstream_base", lambda: "")
        base = "http://127.0.0.1:1/api/v1/llm/v1"
        monkeypatch.setattr(gateway, "is_gateway_url", lambda b: True)
        assert gateway.resolve_internal_target(base, "x") == old


def test_only_maya_sly_mlx_and_splash_shrink_the_output(monkeypatch):
    shrinking = {a.runtime for a in llm_adapters.adapters() if a.fits_output}
    assert shrinking == {"maya-s", "sly-radiance", "mlx", "splash"}   # gateway_chat で出力を文脈に合わせて縮めるもの

    async def maya_room(messages, *, port):
        return (3, 100 + port)

    async def sly_room(alias, messages):
        return (4, len(alias))

    monkeypatch.setattr(maya_s, "prompt_room", maya_room)
    monkeypatch.setattr(sly_radiance, "prompt_room", sly_room)

    async def radiance_room(alias, messages):
        return (5, 6)

    monkeypatch.setattr(radiance, "prompt_room", radiance_room)

    def room(runtime):
        adapter = llm_adapters.get(runtime)
        return asyncio.run(adapter.prompt_room({"alias": "ab", "port": 7}, []))

    assert room("maya-s") == (3, 107)
    assert room("sly-radiance") == (4, 2)
    assert room("radiance") == (5, 6)       # 数えられるが、ゲートウェイは縮めに使わない（fits_output=False）
    assert room("llama.cpp") is None and room("strata") is None


def test_unmanaged_destinations_are_treated_differently_and_the_caller_aligns_them(monkeypatch):
    """local_llm は管理外 False、llama は True。runtime_lifecycle は管理外を（例外なしで）通す。"""
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [])
    monkeypatch.setattr(llama, "resolve_instance_by_port", lambda port: None)
    url = "http://127.0.0.1:59999/v1"
    assert asyncio.run(local_llm.ensure_ready_by_base_url(url)) is False
    assert asyncio.run(llama.ensure_ready_by_base_url(url)) is True
    assert asyncio.run(local_llm.ensure_ready_by_base_url("https://example.com/v1")) is False
    called = []

    async def must_not_run(*a, **k):
        called.append(1)
        return False

    monkeypatch.setattr(local_llm, "ensure_ready_by_base_url", must_not_run)
    assert asyncio.run(runtime_lifecycle.ensure_managed_runtime_ready(url)) is None
    assert called == []  # 管理外は呼ぶ前に通す（False を失敗と取らない）
