"""llama.cpp の GPU 見積りが、lazy（--lazy-mode auto）で GPU へ載らないテンソルを差し引くことを守る。

目的: Qwen4-35B-A3B（GGUF 36,007,915,136 バイト・N-gram の表 per_layer_token_embd が 14.1GB）を
  ファイルの大きさのまま 36GB と見ると、32GB の GPU では broker が即座に REJECTED にする（2026-12-04 本番・実測の VRAM は約 25.7GB）。
  (1) 架空の GGUF（ヘッダだけ本物・本体は疎ファイル）で、lazy のテンソルの大きさを正しく読む。
  (2) 見積りが 32GB の GPU の上限の内に収まり、broker の physically_possible を通る（直前は通らない）。
  (3) 登録の上書き（gpu_footprint_gb）が最優先、別 GGUF の MTP は足す。
  (4) 断ったときの文言に必要量・総量が入る。
根拠: 本番の実測（VRAM 25.7GB・MTP で +1.8GB）と、broker._physically_possible が floor_bytes と総量だけで断る実装。
"""
import struct
from types import SimpleNamespace

from app.models_mgmt import gguf_tensors, llm_adapters
from app.models_mgmt.resource_provider import LocalLlmCapacityProvider
from app.resources.devices import fake_devices
from app.resources.telemetry import ResourceTelemetry

GIB = 1024**3


def _s(text: str) -> bytes:
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def make_gguf(path, tensors: list[tuple[str, int]], total_size: int, alignment: int = 32):
    """tensors=(名前, バイト数)。ヘッダだけ書き、本体は疎ファイルにする。"""
    kv = _s("general.architecture") + struct.pack("<I", 8) + _s("qwen4exp")
    kv += _s("general.alignment") + struct.pack("<I", 4) + struct.pack("<I", alignment)
    kv += _s("some.list") + struct.pack("<I", 9) + struct.pack("<I", 8) + struct.pack("<Q", 2) + _s("a") + _s("bb")
    head = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", len(tensors), 3) + kv
    offset = 0
    for name, size in tensors:
        head += _s(name) + struct.pack("<I", 1) + struct.pack("<Q", size) + struct.pack("<I", 0) + struct.pack("<Q", offset)
        offset += size
    pad = (-len(head)) % alignment
    with path.open("wb") as f:
        f.write(head + b"\0" * pad)
        f.truncate(len(head) + pad + total_size)
    return path


def test_lazy_tensor_bytes_reads_only_the_header(tmp_path):
    model = make_gguf(tmp_path / "m.gguf", [("blk.0.attn.weight", 1000), ("per_layer_token_embd.weight", 4096), ("output.weight", 800)], 5896)
    assert gguf_tensors.lazy_tensor_bytes(str(model)) == 4096
    last = make_gguf(tmp_path / "n.gguf", [("a", 100), ("per_layer_token_embd.weight", 640)], 740)
    assert gguf_tensors.lazy_tensor_bytes(str(last)) == 640   # 最後のテンソルはファイル末尾までで数える
    assert gguf_tensors.lazy_tensor_bytes(str(tmp_path / "missing.gguf")) == 0
    junk = tmp_path / "junk.gguf"
    junk.write_bytes(b"notgguf")
    assert gguf_tensors.lazy_tensor_bytes(str(junk)) == 0     # 読めなければ差し引かない側に倒す


def _qwen4_like(tmp_path):
    total = 36_007_915_136
    lazy = int(14.1 * 1e9)
    return make_gguf(tmp_path / "q4.gguf", [("blk.0.ffn.weight", total - lazy - 1000), ("per_layer_token_embd.weight", lazy), ("tail", 1000)], total)


def test_qwen4_like_gguf_is_admitted_on_a_32gib_gpu(monkeypatch, tmp_path):
    from app.models_mgmt import llama
    model = _qwen4_like(tmp_path)
    instance = {"alias": "qwen4", "runtime": "llama.cpp", "model_path": str(model), "port": 8099}
    monkeypatch.setattr(llama, "get_instance", lambda alias: instance)
    monkeypatch.setattr(llama, "residency_key", lambda item: "llama:qwen4")
    monkeypatch.setattr(llama, "list_instances", lambda: [{**instance, "loaded": False}])
    total = 32 * GIB
    provider = LocalLlmCapacityProvider(fake_devices(total), ResourceTelemetry())
    footprint = llm_adapters.gpu_footprint(instance)
    assert footprint < 22 * 1e9 + 1e6 and footprint > 21 * 1e9
    request = provider.resource_request("qwen4", "gateway-1")
    assert request.vram.floor_bytes <= total          # 直前は 36GB > 32GiB で即 REJECTED
    assert model.stat().st_size + 512 * 1024**2 > total  # 以前の見積り（ファイルの大きさ）なら超えていた


def test_override_wins_and_separate_mtp_is_added(tmp_path):
    model = make_gguf(tmp_path / "m.gguf", [("a", 100), ("per_layer_token_embd.weight", 100)], 200)
    mtp = tmp_path / "mtp.gguf"
    mtp.write_bytes(b"x" * 50)
    base = {"runtime": "llama.cpp", "model_path": str(model)}
    header = model.stat().st_size - 200
    assert llm_adapters.gpu_footprint(base) == header + 100
    assert llm_adapters.gpu_footprint({**base, "spec_draft_model_path": str(mtp)}) == header + 100 + 50
    assert llm_adapters.gpu_footprint({**base, "gpu_footprint_gb": 25.7}) == int(25.7 * GIB)


def test_admission_failure_message_names_need_and_total(monkeypatch):
    from app.models_mgmt.gateway import _admission_failure_detail
    from app.resources import broker as broker_module
    from app.resources.schema import RequestState, WaitReason

    monkeypatch.setattr(broker_module.broker, "devices", fake_devices(32 * GIB))
    req = SimpleNamespace(device="gpu0", vram=SimpleNamespace(floor_bytes=36 * GIB))
    status = SimpleNamespace(state=RequestState.REJECTED, reason=WaitReason.INSUFFICIENT_CAPACITY)
    text = _admission_failure_detail("qwen4-35b-a3b", req, status)
    assert "36.0 GiB" in text and "32.0 GiB" in text and "上書き" in text


def test_qwen4_cold_load_is_not_rejected_on_a_32gib_gpu_and_other_runtimes_keep_the_old_peak(monkeypatch, tmp_path):
    """目的: 36GB の GGUF（lazy 14GB・別 GGUF の MTP 1.3GB・ctx 128k）が、cold load のピーク 1.75 倍（34.9GiB 要求）で
    32GB の GPU から即座に断られない。根拠: 2026-12-04 本番の 503（見積り 34.9GiB・総量 31.9GiB）と、実測 25.7GB で収まること。
    llama.cpp 以外（Strata など）の式は変えない。"""
    from app.models_mgmt import llama
    model = _qwen4_like(tmp_path)
    mtp = tmp_path / "mtp.gguf"
    with mtp.open("wb") as f:
        f.truncate(int(1.3e9))
    total = int(31.9 * GIB)
    instance = {"alias": "qwen4", "runtime": "llama.cpp", "model_path": str(model), "port": 8099,
                "spec_draft_model_path": str(mtp), "ctx_size": 131072}
    monkeypatch.setattr(llama, "get_instance", lambda alias: instance)
    monkeypatch.setattr(llama, "residency_key", lambda item: "llama:qwen4")
    monkeypatch.setattr(llama, "list_instances", lambda: [{**instance, "loaded": False}])
    provider = LocalLlmCapacityProvider(fake_devices(total), ResourceTelemetry())
    request = provider.resource_request("qwen4", "gateway-1")
    footprint = llm_adapters.gpu_footprint(instance)
    assert request.vram.floor_bytes <= total
    assert request.vram.required_bytes <= total
    assert request.vram.cold_load_peak_bytes >= 25.7e9        # 実測を覆う
    # 総量を超える見積り（極端に大きい GGUF）でも、重みが載るなら下限は総量以内＝断らない
    big = make_gguf(tmp_path / "big.gguf", [("a", 20 * GIB), ("per_layer_token_embd.weight", 14 * GIB)], 34 * GIB)
    inst2 = {**instance, "model_path": str(big), "spec_draft_model_path": ""}
    monkeypatch.setattr(llama, "get_instance", lambda alias: inst2)
    monkeypatch.setattr(llama, "list_instances", lambda: [{**inst2, "loaded": False}])
    assert provider.resource_request("qwen4", "gateway-2").vram.floor_bytes <= total
    # 他ランタイムの式は従来どおり
    assert llm_adapters.cold_load_peak({"runtime": "strata"}, 28 * GIB) == int(28 * GIB * 1.75)
    assert llm_adapters.cold_load_peak({"runtime": "maya-s"}, 10 * GIB) == int(10 * GIB * 1.75)
    assert footprint > 21e9


def test_effort_only_template_is_found_in_the_header(tmp_path):
    """目的: 思考を切れず強さだけを受けるモデル（Muse Glimmer 1.5）を見分けること。
    根拠: このモデルの会話の型は enable_thinking を見ず、既定が最も長い思考（xhigh）になる。
    対象: file:backend/app/models_mgmt/gguf_tensors.py
    評価: 強さだけの型は True。切も持つ型・型なし・壊れたファイル・無いファイルは False。"""
    def model(name: str, template: str | None):
        kv = _s("some.list") + struct.pack("<IIQ", 9, 8, 2) + _s("a") + _s("bb") + _s("n") + struct.pack("<If", 6, 1.0)
        if template is not None:
            kv += _s("tokenizer.chat_template") + struct.pack("<I", 8) + _s(template)
        (tmp_path / name).write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 2 + (template is not None)) + kv)
        return str(tmp_path / name)

    assert gguf_tensors.effort_only_template(model("effort", "{{ reasoning_effort }} 思考"))
    assert not gguf_tensors.effort_only_template(model("both", "{% if enable_thinking %}{{ reasoning_effort }}{% endif %}"))
    assert not gguf_tensors.effort_only_template(model("none", None))
    (tmp_path / "cut").write_bytes((tmp_path / "effort").read_bytes()[:40])
    assert not gguf_tensors.effort_only_template(str(tmp_path / "cut"))
    assert not gguf_tensors.effort_only_template(str(tmp_path / "missing"))
