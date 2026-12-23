"""「載るか」の判断と GPU の受け入れの見積りを、ランタイムの判定 → 実測 → 目安の順に 1 か所（model_fit）で持つことを守る。

目的: 2026-12-19、空の GPU で Qwen4（Strata）が「GPU resource admission failed」で断られ続けた。見積り 31.8GiB が総量 31.9GiB と
  ほぼ同じで、CPU だけの埋め込みモデル bge-m3（1.08GiB）の重みの大きさが「GPU の予約」に数えられて 30.8GiB しか空かなかった。
  (1) CPU だけの llama.cpp モデルは GPU を使わない（見積り 0・予約 0）。
  (2) 大きなランタイムにも下限（minimum_bytes）が付き、見積りが総量と同じでも予約に阻まれず載る。
  (3) 見積りの順: ランタイムの判定 > 実測 > 目安。利用者の上書きは実測より強い。
  (4) 画面: Strata の verdict=disk はメモリの判定ではない（mem_verdict を使う）。判断の根拠と RAM・VRAM の別を出す。
  (5) 診断が「下限が総量を超える」「GPU を使わないモデルが GPU を塞ぐ」を見つける。
根拠: 本番のログ（見積り 31.8GiB・総量 31.9GiB）と、実測した bge-m3-FP16.gguf の大きさ（1,157,671,200 バイト）。
"""
import asyncio

import pytest

from app.models_mgmt import llm_adapters, local_llm, model_fit
from app.models_mgmt import runtime_catalog as rc
from app.models_mgmt.resource_provider import LocalLlmCapacityProvider
from app.platforms.linux import LinuxPlatform
from app.resources.broker import ResourceBroker
from app.resources.devices import fake_devices
from app.resources.probes import ProviderRegistry
from app.resources.schema import RequestState
from app.resources.telemetry import ResourceTelemetry

GIB = 1024**3
TOTAL = 34_208_743_424          # R9700 の VRAM の総量（本番の rocm-smi）
BGE = 1_157_671_200


@pytest.fixture(autouse=True)
def _fit_store(tmp_path, monkeypatch):
    monkeypatch.setattr(model_fit, "_store_path", lambda: tmp_path / "measured.json")
    model_fit.reset_for_tests()
    yield
    model_fit.reset_for_tests()


def _strata(loaded=False):
    return {"alias": "qwen4-strata-balanced", "runtime": "strata", "family": "qwen4-35b-a3b", "model": "balanced",
            "port": 8101, "loaded": loaded, "role": "llm"}


def _embed(tmp_path):
    path = tmp_path / "bge.gguf"
    path.write_bytes(b"x" * 1000)
    return {"alias": "embed-bge-m3", "runtime": "llama.cpp", "model_path": str(path), "n_gpu_layers": 0,
            "role": "embedding", "port": 8094, "loaded": True}


def _patch_instances(monkeypatch, items):
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [dict(i) for i in items])
    monkeypatch.setattr(local_llm, "get_instance", lambda alias: dict(next(i for i in items if i["alias"] == alias)))
    monkeypatch.setattr(local_llm, "find", lambda alias: dict(next(i for i in items if i["alias"] == alias)))
    monkeypatch.setattr(local_llm, "residency_key", lambda item: f"{item.get('runtime')}:{item.get('alias')}")


def test_cpu_only_llama_model_holds_no_gpu(tmp_path):
    """CPU だけ（n_gpu_layers=0）の llama.cpp モデルは GPU の見積り 0。登録の上書きがあれば従う。"""
    item = _embed(tmp_path)
    assert llm_adapters.gpu_footprint(item) == 0
    assert llm_adapters.gpu_footprint({**item, "gpu_footprint_gb": 2}) == 2 * GIB


def test_cpu_only_model_reservation_is_zero(monkeypatch, tmp_path):
    embed = _embed(tmp_path)
    _patch_instances(monkeypatch, [embed])
    devices = fake_devices(TOTAL)
    devices.update_observation("gpu0", observed_used_bytes=60_000_000)
    provider = LocalLlmCapacityProvider(devices, ResourceTelemetry())
    assert [r.reserved_bytes for r in provider.reservations()] == [0]


def test_strata_request_has_a_floor_that_fits_beside_a_cpu_model(monkeypatch, tmp_path):
    """空の GPU でも、見積り（総量そのもの）の隣で下限は総量 − 1.1GiB に収まる。以前は下限 = 見積り = 総量だった。"""
    strata = _strata()
    _patch_instances(monkeypatch, [strata, _embed(tmp_path)])
    provider = LocalLlmCapacityProvider(fake_devices(TOTAL), ResourceTelemetry())
    request = provider.resource_request("qwen4-strata-balanced", "t1")
    assert request.vram.required_bytes >= TOTAL - GIB            # 見積りは空の GPU では総量に近い（ここは変えない）
    assert request.vram.floor_bytes <= llm_adapters.LARGE_RUNTIME_BYTES + 512 * 1024**2
    assert request.vram.floor_bytes < TOTAL - BGE


def test_old_shape_was_blocked_by_cpu_model_reservation(monkeypatch, tmp_path):
    """回帰: 空の GPU・CPU だけの bge が居ても Qwen4（Strata）は broker に受け入れられる。"""
    strata, embed = _strata(), _embed(tmp_path)
    _patch_instances(monkeypatch, [strata, embed])
    devices = fake_devices(TOTAL)
    provider = LocalLlmCapacityProvider(devices, ResourceTelemetry())

    class _P(LocalLlmCapacityProvider):      # bge の重みを「GPU の予約」に数えた旧版と同じ予約を返す
        def reservations(self):
            from app.resources.providers import ProviderReservation
            return [ProviderReservation(provider_id="local-llm", device_id="gpu0", owner="llm:embed-bge-m3", reserved_bytes=BGE)]
    bad = _P(devices, ResourceTelemetry())
    request = provider.resource_request("qwen4-strata-balanced", "t2")

    async def run(prov):
        broker = ResourceBroker(devices, ProviderRegistry([prov]))
        return await broker.submit(request)

    # 新しい予約（CPU だけのモデルは 0）→ 受け入れられる
    status = asyncio.run(run(provider))
    assert status.state == RequestState.GRANTED, status
    # 旧版の予約（1.08GiB）でも下限が収まるので、見積りが総量と同じでも受け入れられる
    status = asyncio.run(run(bad))
    assert status.state == RequestState.GRANTED, status


def test_runtime_judgment_beats_measured_beats_estimate(monkeypatch, tmp_path):
    strata = _strata()
    heuristic = llm_adapters.LARGE_RUNTIME_BYTES
    # 目安だけ
    need = model_fit.admission_need(strata, TOTAL, heuristic=heuristic, large=True)
    assert need["basis"] == model_fit.BASIS_ESTIMATE and need["wanted"] == heuristic
    # 実測
    for t in range(5):
        model_fit.observe(strata, 20 * GIB + t, now=1000.0 + t * 100)
    need = model_fit.admission_need(strata, TOTAL, heuristic=heuristic, large=True)
    assert need["basis"] == model_fit.BASIS_MEASURED and need["wanted"] == 20 * GIB + 2
    assert need["floor"] == 20 * GIB + 2 and need["footprint"] == 20 * GIB + 2
    # ランタイムの判定（Strata 本体の目録の写し）が最優先。総量で頭打ち
    monkeypatch.setattr(model_fit, "strata_row", lambda inst: {"need_vram_gb": 31.9})
    need = model_fit.admission_need(strata, TOTAL, heuristic=heuristic, large=True)
    assert need["basis"] == model_fit.BASIS_RUNTIME and need["wanted"] == int(31.9e9)
    assert need["floor"] == 20 * GIB + 2                       # 下限は実測（無ければ目安）。判定の量までは要求しない
    # 利用者の上書き（gpu_footprint_gb）は実測より強い
    need = model_fit.admission_need({**strata, "gpu_footprint_gb": 10}, TOTAL, heuristic=10 * GIB, large=False)
    assert need["basis"] == model_fit.BASIS_ESTIMATE and need["wanted"] == 10 * GIB


def test_measured_is_recorded_only_with_spacing_and_persisted(tmp_path):
    item = _strata()
    assert model_fit.observe(item, 20 * GIB, now=100.0)
    assert not model_fit.observe(item, 30 * GIB, now=110.0)        # 60 秒以内は覚えない
    assert not model_fit.observe(item, 0, now=500.0)
    assert model_fit.measured_bytes(item) == 20 * GIB
    model_fit._flush()
    model_fit.reset_for_tests()
    assert model_fit.measured_bytes(item) == 20 * GIB


def _live_row(**kw):
    base = {"family": "qwen", "family_title": "x", "model": "IQ3_S", "id": "iq3_s", "about": "", "download_gb": 83.6,
            "need_vram_gb": 31.9, "need_ram_gb": 23.4, "spill_gb": 0.0, "verdict": "disk", "mem_verdict": "fits",
            "experimental": False, "images": True, "installed": False, "recommended": True, "memory_gb": 51.3,
            "offered": True, "update": False, "custom": False}
    return {**base, **kw}


@pytest.mark.usefixtures("linux_catalog", "discrete_gpu")
def test_strata_disk_verdict_is_not_a_memory_verdict(monkeypatch):
    """verdict=disk（ディスクの空きが足りない）を「ぎりぎり」にせず、メモリの判定（mem_verdict）を使う。基準と RAM・VRAM の別も出す。"""
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_live, "rows", lambda **kw: [
        _live_row(), _live_row(model="Balanced", family="qwen4-35b-a3b", id="x", verdict="fits", mem_verdict="", update=True,
                                download_gb=0.0, installed=True, memory_gb=40.9, need_ram_gb=13.0)])
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(model_fit, "machine", lambda: {"ram_total": 90 * GIB, "ram_available": 80 * GIB,
                                                       "vram_total": 32 * GIB, "vram_available": 31 * GIB})
    rows = {r["id"]: r for r in rc.api_payload()["runtimes"][3]["entries"]}
    disk = rows["qwen/iq3_s"]
    assert disk["fit"] == "fits" and disk["disk_short"] is True and disk["fit_basis"] == "runtime"
    assert disk["need_vram_gib"] == 31.9 and disk["need_ram_gib"] == 23.4
    assert rows["qwen4-35b-a3b/balanced"]["update"] is True
    models = rc.api_payload()["runtimes"][3]["models"]
    variant = next(v for m in models for v in m["variants"] if v["id"] == "qwen/iq3_s")
    assert variant["fit_basis"] == "runtime" and variant["disk_short"] is True and variant["need_ram_gib"] == 23.4


def test_fallback_table_is_used_only_when_runtime_rows_are_unreadable(discrete_gpu, monkeypatch):
    from app.models_mgmt import strata_catalog, strata_live

    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(strata_live, "rows", lambda **kw: [_live_row(verdict="fits", mem_verdict="")])
    ids = {e.id for e in rc.entries_for("strata")}
    assert ids >= {"qwen/iq3_s"} and "qwen/q2_0" not in ids        # 本体の行だけ。手の表の行は混ぜない
    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    entries = {e.id: e for e in rc.entries_for("strata")}
    assert "qwen/q2_0" in entries and entries["qwen/q2_0"].fit_basis in ("estimate", "unknown")


def test_judgment_split_ram_and_vram(monkeypatch):
    monkeypatch.setattr(model_fit, "host", LinuxPlatform())       # GPU と RAM が別の機械での分け方（Mac は test_macos_ai）
    assert model_fit.judge_by_size(None, 90, 32)["basis"] == "unknown"
    split = model_fit.judge_by_size(30.8, 90, 31.9)           # 30.8 × 1.15 = 35.4 → VRAM 31.9 + RAM 3.5
    assert split["fit"] == "slow" and split["need_vram_gib"] == 31.9 and split["need_ram_gib"] == 3.5
    assert model_fit.judge_by_size(10, 90, 31.9)["fit"] == "fits"
    assert model_fit.judge_by_size(200, 90, 31.9)["fit"] == "no"
    total = model_fit.judge_by_total(116, 98.6, 34.2, headroom_gib=8)
    assert total["fit"] == "fits" and total["need_vram_gib"] == 34.2 and total["need_ram_gib"] == 81.8


def test_meminfo_reads_this_machine():
    info = model_fit.meminfo()
    assert info["total"] > 0 and 0 < info["available"] <= info["total"]


def test_admission_report_finds_impossible_floor(monkeypatch, tmp_path):
    from app.models_mgmt import resource_provider
    from app.resources import broker as broker_module

    big = {**_strata(), "alias": "huge", "runtime": "llama.cpp", "gpu_footprint_gb": 40, "n_gpu_layers": 999}
    _patch_instances(monkeypatch, [big, _strata(), _embed(tmp_path)])
    fake = ResourceBroker(fake_devices(TOTAL))
    monkeypatch.setattr(broker_module, "broker", fake)
    prov = LocalLlmCapacityProvider(fake.devices, ResourceTelemetry())
    monkeypatch.setattr(resource_provider, "provider", lambda: prov)
    report = resource_provider.admission_report()
    assert report["never_fits"] == ["huge"] and report["cpu_reserved"] == []
