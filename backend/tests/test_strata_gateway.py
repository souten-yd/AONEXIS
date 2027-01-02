"""Strata must not download a model or alter the active runtime by default.

加えて、目録（strata_catalog.py）の全系列・全量子化が登録でき、古い登録の設定が壊れないことを守る。
根拠: 2026-11-26 の指示書 M1（目録を 1 か所へ。0.2.22 の Inkling は思考あり）。
"""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from app.models_mgmt import strata, strata_gateway

pytestmark = pytest.mark.usefixtures("discrete_gpu")


def _managed(monkeypatch, tmp_path):
    from app.models_mgmt import large_model_lifecycle, runtime_policy
    monkeypatch.setattr(strata, "installed", lambda: True)
    monkeypatch.setattr(strata_gateway, "_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(strata_gateway, "_running", lambda: [])
    # A start makes Strata the selected runtime and records its use: keep both
    # out of the session-wide data dir so later tests see the default policy.
    monkeypatch.setattr(runtime_policy, "_path", lambda: tmp_path / "policy.json")
    monkeypatch.setattr(large_model_lifecycle, "_usage_path", lambda: tmp_path / "usage.json")


def test_status_parses_upstream_json_even_when_human_lines_follow(monkeypatch):
    monkeypatch.setattr(strata, "installed", lambda: True)
    def fake_run(args, *, timeout=30):
        assert args == ["launch", "--status", "--output", "json"]
        return subprocess.CompletedProcess(args, 0,
            stdout='{"schema_version":1,"ok":true,"running":[{"profile":"launch-cd-qwen","port":8095,"state":"ready"}]}\ncd-qwen: ready\n')
    monkeypatch.setattr(strata_gateway, "_run", fake_run)
    rows = strata_gateway._running()
    assert rows[0]["profile"] == "launch-cd-qwen"


def test_auto_load_refuses_first_download(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(strata_gateway, "_read", lambda: {
        "qwen": {"family": "qwen", "model": "iq2_xs", "port": 8095,
                 "context": "32k", "activated": False},
    })
    called = []
    monkeypatch.setattr(strata_gateway, "_run", lambda *a, **kw: called.append(a))
    assert strata_gateway._start("qwen", explicit=False)[0] is False
    assert called == []


def test_explicit_start_uses_fixed_cli_args_and_records_activation(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    models = tmp_path / "models.json"
    models.write_text(json.dumps({
        "qwen": {"family": "qwen", "model": "iq2_xs", "port": 8095,
                 "context": "32k", "activated": False},
    }))
    commands = []
    def fake_run(args, *, timeout=30):
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, stdout='{"ok":true}')
    monkeypatch.setattr(strata_gateway, "_run", fake_run)
    states = iter([False, True])
    monkeypatch.setattr(strata_gateway, "get_instance", lambda _a: {"loaded": next(states)})
    monkeypatch.setattr(strata_gateway, "_api_ready", lambda _p: True)
    ok, error = strata_gateway.start_instance("qwen")
    assert ok and not error
    assert commands[0][:5] == ["launch", "--family", "qwen", "--model", "iq2_xs"]
    assert "--no-tui" in commands[0] and "--yes" in commands[0]
    assert "vram-reserve-mib=3072" in commands[0]
    assert "--access" in commands[0] and "local" in commands[0]
    assert "--restart" not in commands[0]
    assert json.loads(models.read_text())["qwen"]["activated"] is True


def test_cannot_register_untrusted_family_or_injected_alias(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("bad;rm", family="qwen", model="iq2_xs", port=8095)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("qwen", family="evil", model="iq2_xs", port=8095)


def test_unsloth_flash_next_sizes_are_registrable(monkeypatch, tmp_path):
    """目的: 目録にある Unsloth の全量子化が登録でき、ほかの系列の量子化は混ぜられない。
    根拠: 2026-11-26 M1 で unsloth の quantum を 2 つから 11 個へ広げた（ud-iq4_xs の既存登録も残す）。
    """
    _managed(monkeypatch, tmp_path)
    saved = strata_gateway.save_instance("qwen-iq4", family="unsloth", model="ud-iq4_xs", port=8097)
    assert saved["alias"] == "qwen-iq4"
    # 0.2.22 の目録では q8_0 も ud-iq1_m も登録できる（大きさ未確認の行も含む）。
    assert strata_gateway.save_instance("qwen-q8", family="unsloth", model="q8_0", port=8098)["model"] == "q8_0"
    assert strata_gateway.save_instance("qwen-small", family="unsloth", model="ud-iq1_m", port=8099)["model"] == "ud-iq1_m"
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("qwen-mix", family="qwen", model="ud-iq4_xs", port=8100)
    # 手作業の変換が要る無検閲の行は、目録にはあるが登録できない。
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("orca", family="orca", model="iq3_xxs", port=8101)


def test_uninstall_never_deletes_models(monkeypatch, tmp_path):
    # Stop-check uses upstream 'running' array, not the unrelated launch 'serving' key.
    binary = tmp_path / "home" / ".local" / "bin" / "strata"
    binary.parent.mkdir(parents=True)
    binary.write_text("stub")
    marker = tmp_path / "managed.json"
    marker.write_text("{}")
    monkeypatch.setattr(strata, "_binary", lambda: binary)
    monkeypatch.setattr(strata, "_marker", lambda: marker)
    monkeypatch.setattr(strata, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(strata, "installed", lambda: True)
    monkeypatch.setattr(strata, "_run", lambda args, timeout=30: subprocess.CompletedProcess(
        args, 0, stdout='{"schema_version":1,"ok":true,"running":[]}'))
    monkeypatch.setattr(strata, "runtime_status", lambda: {"installed": False})
    models = tmp_path / "models"
    models.mkdir()
    (models / "important.gguf").write_bytes(b"original")
    assert strata.uninstall()["installed"] is False
    assert (models / "important.gguf").read_bytes() == b"original"


def test_download_only_exit_zero_does_not_activate(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    strata_gateway._write({"qwen": {"family": "qwen", "model": "iq2_xs",
        "port": 8095, "context": "32k", "activated": False}})
    monkeypatch.setattr(strata_gateway, "_run", lambda args, **kw:
        subprocess.CompletedProcess(args, 0, stdout='{"ok":true,"serving":false}'))
    ok, error = strata_gateway.start_instance("qwen")
    assert not ok and error
    assert strata_gateway._read()["qwen"]["activated"] is False


@pytest.mark.parametrize("loaded,models,expected", [
    (True, [{"id": "strata"}], True), (False, [{"id": "strata"}], False),
    (None, [{"id": "strata"}], False), (True, [], False),
])
def test_readiness_requires_loaded_health_and_models(monkeypatch, loaded, models, expected):
    import httpx
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=(
        {"loaded": loaded} if request.url.path == "/health" else {"data": models})))
    monkeypatch.setattr(strata_gateway.httpx, "Client", lambda **kw:
        original_client(transport=transport, **kw))
    assert strata_gateway._api_ready(8095) is expected


def test_local_model_requires_all_shards_and_allowed_realpath(monkeypatch, tmp_path):
    from app.files import service as files
    root = tmp_path / "allowed"
    root.mkdir()
    monkeypatch.setattr(files, "allowed_roots", lambda: [root])
    first = root / "model-00001-of-00002.gguf"
    first.write_bytes(b"GGUFmodel")
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway._validate_model_path(str(first))
    second = root / "model-00002-of-00002.gguf"
    second.write_bytes(b"GGUFmodel")
    assert strata_gateway._validate_model_path(str(first)) == str(first)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway._validate_model_path(str(second))
    outside = tmp_path / "outside.gguf"
    outside.write_bytes(b"GGUFmodel")
    first.unlink()
    first.symlink_to(outside)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway._validate_model_path(str(first))


def test_settings_update_requires_stopped_model_and_resets_activation(monkeypatch, tmp_path):
    from app.models_mgmt import local_llm
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: False)
    strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095)
    items = strata_gateway._read()
    items["qwen"]["activated"] = True
    strata_gateway._write(items)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{
        "profile": "launch-cd-qwen", "port": 8095, "state": "starting"}])
    with pytest.raises(strata_gateway.StrataGatewayError, match="停止"):
        strata_gateway.save_instance("qwen", family="qwen", model="iq3_s", port=8095, replace=True)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [])
    changed = strata_gateway.save_instance("qwen", family="qwen", model="iq3_s", port=8095,
        context="64k", kv="q4_0", vision="off", parallel=2, drafting="mtp", replace=True)
    assert changed["ctx_size"] == 65536
    assert changed["n_parallel"] == 2
    assert changed["activated"] is False
    assert changed["model"] == "iq3_s"
    # Same weights, only the context changes: stays prepared (auto and on-demand start keep it).
    items = strata_gateway._read()
    items["qwen"]["activated"] = True
    strata_gateway._write(items)
    widened = strata_gateway.save_instance("qwen", family="qwen", model="iq3_s", port=8095,
        context="128k", kv="q4_0", vision="off", parallel=2, drafting="mtp", replace=True)
    assert widened["activated"] is True and widened["ctx_size"] == 131072


def test_addon_target_can_use_activated_local_strata(monkeypatch, tmp_path):
    from app.models_mgmt import ai_gateway, local_llm, runtime_policy
    _managed(monkeypatch, tmp_path)
    model = tmp_path / "local.gguf"
    model.write_bytes(b"GGUF")
    strata_gateway._write({"qwen": {"family": "qwen", "model": "iq2_xs",
        "port": 8095, "context": "32k", "activated": True, "model_path": str(model), "vision": "off"}})
    monkeypatch.setattr(runtime_policy, "get_policy", lambda: runtime_policy.RuntimePolicy(selected_runtime="strata"))
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: [])
    target = asyncio.run(ai_gateway.resolve_ai_target("text.generate"))
    assert target.model == "qwen" and target.gateway_managed
    ai_gateway.require_local_target(target)
    with pytest.raises(ai_gateway.AITargetUnavailable):
        asyncio.run(ai_gateway.resolve_ai_target("vision.analyze"))
    items = strata_gateway._read()
    items["qwen"]["activated"] = False
    strata_gateway._write(items)
    with pytest.raises(ai_gateway.AITargetUnavailable):
        asyncio.run(ai_gateway.resolve_ai_target("text.generate"))


def test_lifecycle_flags_change_while_running_and_keep_activation(monkeypatch, tmp_path):
    from app.models_mgmt import local_llm
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: False)
    strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095, context="256k")
    items = strata_gateway._read()
    items["qwen"]["activated"] = True
    strata_gateway._write(items)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{
        "profile": "launch-cd-qwen", "port": 8095, "state": "ready"}])
    changed = strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095,
        context="256k", idle_exclude=True, auto_start=True, replace=True)
    assert changed["idle_exclude"] is True and changed["auto_start"] is True
    assert changed["activated"] is True and changed["ctx_size"] == 262144
    with pytest.raises(strata_gateway.StrataGatewayError, match="停止"):
        strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095,
            context="128k", idle_exclude=True, auto_start=True, replace=True)


def test_engine_settings_reach_launch_as_validated_set_flags(monkeypatch):
    monkeypatch.setattr(strata_gateway, "DEFAULT_ENGINE_SETTINGS", {"STRATA_ROUTE_TAIL_SKIP": "0"})
    cfg = {"engine_settings": {"STRATA_HC_Q8": "0", "draft-conf": "0.35",
                               "STRATA_X; rm -rf /": "1", "STRATA_OK": "a b"}}
    # The default applies, overrides add to it, and anything shaped like an injection is dropped.
    assert strata_gateway.engine_settings(cfg) == {
        "STRATA_ROUTE_TAIL_SKIP": "0", "STRATA_HC_Q8": "0", "draft-conf": "0.35", "ple-io": "mmap"}
    assert strata_gateway.engine_settings({"engine_settings": {"STRATA_ROUTE_TAIL_SKIP": "off"}}) == {
        "STRATA_ROUTE_TAIL_SKIP": "off", "ple-io": "mmap"}
    # n-gram 表は mmap で読む（direct はこの NVMe で遅く、長い質問の読み込みが 1.9 倍違った。2026-11-20 実測）。
    # 登録で direct を指定すればそれを使い、DeepSeek の家族（別のエンジン）には付けない
    assert strata_gateway.engine_settings({"engine_settings": {"ple-io": "direct"}})["ple-io"] == "direct"
    assert "ple-io" not in strata_gateway.engine_settings({"family": "deepseek41"})


def test_free_form_chat_leaves_sampling_to_the_model():
    """The main chat sends no temperature, so each model's own (card / per-model) sampling applies."""
    from app.models_mgmt.runtime_provider import OpenAICompatibleRuntimeProvider, RuntimeChatRequest

    provider = OpenAICompatibleRuntimeProvider()
    free = provider._payload(RuntimeChatRequest(base_url="http://x/v1", model="m", messages=[], temperature=None), stream=False)
    assert "temperature" not in free
    fixed = provider._payload(RuntimeChatRequest(base_url="http://x/v1", model="m", messages=[], temperature=0.2), stream=False)
    assert fixed["temperature"] == 0.2


def test_thinking_settings_are_strata_shared_defaults(monkeypatch, tmp_path):
    from app.models_mgmt import local_llm
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: False)
    row = strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095,
                                       reasoning_effort="xhigh", thinking_budget=4096)
    assert row["reasoning_effort"] == "xhigh" and row["thinking_budget"] == 4096
    # /settings names the deepest level "high"; nothing set clears the defaults.
    assert strata_gateway.thinking_defaults(strata_gateway._read()["qwen"]) == {
        "reasoning_effort": "high", "reasoning_budget_tokens": 4096}
    assert strata_gateway.thinking_defaults({"reasoning_effort": "", "thinking_budget": 0}) is None
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("qwen2", family="qwen", model="iq2_xs", port=8094, reasoning_effort="max")
    # Launch never passes them as engine arguments (the engine refuses the budget there).
    seen = []
    monkeypatch.setattr(strata_gateway, "_run", lambda args, timeout=0: (seen.append(args),
                        __import__("subprocess").CompletedProcess(args, 1, "", "stop here"))[1])
    strata_gateway._start_locked("qwen", explicit=True)
    joined = " ".join(seen[0])
    assert "--set reasoning-effort=off" in joined and "--set reasoning-budget-tokens=off" in joined
    # While running, a thinking change is applied live instead of refused.
    sent = []
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{"profile": "launch-cd-qwen", "port": 8095, "state": "ready"}])
    monkeypatch.setattr(strata_gateway, "apply_thinking", lambda alias: sent.append(alias) or True)
    strata_gateway.save_instance("qwen", family="qwen", model="iq2_xs", port=8095,
                                 reasoning_effort="low", thinking_budget=0, replace=True)
    assert sent == ["qwen"]


def test_memory_settings_preserve_omitted_clear_auto_and_forward(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    args = dict(family="unsloth", model="ud-iq4_xs", context="256k", port=8096, parallel=6)
    result = strata_gateway.save_instance("memory-test", **args, kv_resident=32768, ram_keep_gib=8)
    assert result["kv_resident"] == 32768
    strata_gateway.save_instance("memory-test", **args, replace=True)
    cfg = strata_gateway._read()["memory-test"]
    assert cfg["ram_keep_gib"] == 8
    settings = strata_gateway.engine_settings(cfg)
    assert settings["kv-resident"] == "32768"
    assert settings["STRATA_RAM_KEEP_GIB"] == "8"
    strata_gateway.save_instance("memory-test", **args, replace=True, kv_resident=None, ram_keep_gib=None)
    settings = strata_gateway.engine_settings(strata_gateway._read()["memory-test"])
    assert "kv-resident" not in settings
    assert "STRATA_RAM_KEEP_GIB" not in settings


@pytest.mark.parametrize("change", [{"kv_resident": 4097}, {"kv_resident": 1024}, {"ram_keep_gib": -1}, {"ram_keep_gib": float("nan")}, {"ram_keep_gib": 257}])
def test_invalid_memory_settings_are_rejected(monkeypatch, tmp_path, change):
    _managed(monkeypatch, tmp_path)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("memory-test", family="unsloth", model="ud-iq4_xs", port=8096, **change)


def test_legacy_memory_values_are_not_launch_changes_when_equal(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    args = dict(family="unsloth", model="ud-iq4_xs", context="256k", port=8096, parallel=6)
    strata_gateway.save_instance("legacy-memory", **args)
    items = strata_gateway._read()
    items["legacy-memory"]["engine_settings"] = {"kv-resident": "32768", "STRATA_RAM_KEEP_GIB": "8"}
    strata_gateway._write(items)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{"profile": "launch-cd-legacy-memory", "port": 8096, "state": "ready"}])
    # UI hydration of a legacy override must not block live lifecycle-only edits.
    result = strata_gateway.save_instance("legacy-memory", **args, replace=True, idle_exclude=True, kv_resident=32768, ram_keep_gib=8)
    assert result["idle_exclude"]
    with pytest.raises(strata_gateway.StrataGatewayError, match="停止"):
        strata_gateway.save_instance("legacy-memory", **args, replace=True, kv_resident=None, ram_keep_gib=None)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [])
    strata_gateway.save_instance("legacy-memory", **args, replace=True, kv_resident=None, ram_keep_gib=None)
    assert "kv-resident" not in strata_gateway.engine_settings(strata_gateway._read()["legacy-memory"])


def _gguf(path, file_type: int, quantized_by: str | None):
    """最小の GGUF（メタデータだけ）。"""
    import struct

    def text(s: str) -> bytes:
        b = s.encode()
        return struct.pack("<Q", len(b)) + b

    kv = [(b"general.architecture", 8, text("qwen4exp")), (b"general.file_type", 4, struct.pack("<I", file_type))]
    if quantized_by is not None:
        kv.append((b"general.quantized_by", 8, text(quantized_by)))
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, len(kv))
    for key, kind, value in kv:
        body += struct.pack("<Q", len(key)) + key + struct.pack("<I", kind) + value
    path.write_bytes(body)
    return path


def test_strata_refuses_quantizations_it_cannot_run_at_registration(tmp_path):
    """Strata は Unsloth の UD-*・GSQ-RCO・Q8_0 だけを動かす。ほかの K 量子化（Q4_K_S など）は登録の時点で断り、llama.cpp を案内する。
    根拠: 2026-11-21 本番で Uncensored の Q4_K_S を Strata に登録し、ロードが「a GGUF Strata cannot run」で 4 回失敗した。"""
    import pytest

    from app.models_mgmt import strata_gateway

    q4ks = _gguf(tmp_path / "Uncensored-Q4_K_S.gguf", 14, None)
    with pytest.raises(strata_gateway.StrataGatewayError, match="Q4_K_S.*llama.cpp"):
        strata_gateway.check_runnable("unsloth", q4ks)
    strata_gateway.check_runnable("unsloth", _gguf(tmp_path / "ud.gguf", 30, "Unsloth"))        # UD-IQ4_XS
    strata_gateway.check_runnable("unsloth", _gguf(tmp_path / "q8.gguf", 7, None))              # Q8_0
    strata_gateway.check_runnable("qwen", q4ks)                                                  # 他の系列は Strata に任せる
    (tmp_path / "broken.gguf").write_bytes(b"GGUF")
    strata_gateway.check_runnable("unsloth", tmp_path / "broken.gguf")                           # 読めないものも任せる
    assert strata_gateway.gguf_header(q4ks)["general.file_type"] == 14


def test_inkling_2_mini_keeps_thinking_but_not_qwen_only_arguments(monkeypatch, tmp_path):
    """目的: Inkling 2 Mini を登録・起動するとき、Qwen 用の引数だけを渡さないことを守る。
    根拠: 2026-11-23 に追加したときは思考なし（0.2.19）だったが、0.2.22 の docs/MODELS.md では
    thinking levels（none〜max・0〜0.99）に対応する。2026-11-26 M1 で Qwen と同じ /settings の
    経路に合わせたため、思考の既定は渡す（実機での効きは未確認）。"""
    import httpx

    from app.models_mgmt import local_llm
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "port_taken_by_other_runtime", lambda *a: False)
    for port, size in enumerate(("sq-20", "sq-15", "sq-10", "ud-q4_k_xl"), start=8110):
        assert strata_gateway.save_instance(f"inkling-{size.replace('_', '-')}", family="inkling-2-mini",
                                            model=size, port=port)["model"] == size
    with pytest.raises(strata_gateway.StrataGatewayError):          # Qwen の量子化名は通さない
        strata_gateway.save_instance("ink-bad", family="inkling-2-mini", model="iq3_s", port=8119)
    # 0.2.22 では思考の既定を渡せる（Qwen と同じ経路）。
    row = strata_gateway.save_instance("ink-think", family="inkling-2-mini", model="sq-20", port=8119,
                                       reasoning_effort="low", thinking_budget=2048)
    assert row["reasoning_effort"] == "low" and row["thinking_budget"] == 2048
    with pytest.raises(strata_gateway.StrataGatewayError, match="Qwen系"):
        strata_gateway.save_instance("ink-kv", family="inkling-2-mini", model="sq-20", port=8120, kv_resident=32768)
    with pytest.raises(strata_gateway.StrataGatewayError, match="投機デコード"):
        strata_gateway.save_instance("ink-mtp", family="inkling-2-mini", model="sq-20", port=8120, drafting="mtp")

    settings = strata_gateway.launch_engine_settings({"family": "inkling-2-mini", "kv_resident": 32768})
    assert "ple-io" not in settings and "kv-resident" not in settings
    assert "vram-reserve-mib" in settings                     # strata-inkling が受け付ける（ep_dual_gpu.h）

    seen = []
    monkeypatch.setattr(strata_gateway, "_run", lambda args, timeout=0: (seen.append(args),
                        subprocess.CompletedProcess(args, 1, "", "stop here"))[1])
    strata_gateway._start_locked("inkling-sq-20", explicit=True)
    joined = " ".join(seen[0])
    assert seen[0][:5] == ["launch", "--family", "inkling-2-mini", "--model", "sq-20"]
    assert "ple-io" not in joined
    assert "reasoning-effort=off" in joined and "reasoning-budget-tokens=off" in joined

    # 思考の既定は Strata の共有設定へ POST する（Qwen と同じ経路）。
    sent: list[dict] = []
    original_client = httpx.Client

    def transport(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={})

    monkeypatch.setattr(strata_gateway.httpx, "Client",
                        lambda **kw: original_client(transport=httpx.MockTransport(transport), **kw))
    assert strata_gateway.apply_thinking("ink-think") is True
    assert sent == [{"defaults": {"reasoning_effort": "low", "reasoning_budget_tokens": 2048}}]


def test_stop_succeeds_when_stop_fails_but_the_process_is_gone(monkeypatch, tmp_path):
    """server_stop_failed が返っても、プロセス・unit が無ければ降ろせている（成功とみなす）。根拠: 2026-11-29 本番。"""
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(strata_gateway, "_read", lambda: {"qwen": {}})
    monkeypatch.setattr(strata_gateway, "_run", lambda args, **kw: subprocess.CompletedProcess(
        args, 1, stdout="server_stop_failed", stderr=""))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 3, stdout="inactive\n", stderr=""))
    assert strata_gateway.stop_instance("qwen") == (True, "")


def test_stop_still_fails_when_the_process_remains(monkeypatch, tmp_path):
    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(strata_gateway, "_read", lambda: {"qwen": {}})
    monkeypatch.setattr(strata_gateway, "_run", lambda args, **kw: subprocess.CompletedProcess(
        args, 1, stdout="server_stop_failed", stderr=""))
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{"profile": "launch-cd-qwen", "state": "ready"}])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout="active\n", stderr=""))
    ok, error = strata_gateway.stop_instance("qwen")
    assert not ok and "server_stop_failed" in error


def test_start_records_stage_timings_and_launch_log_lines(monkeypatch, tmp_path):
    """起動の段ごとの時間と launch ログの各行の時刻を残す（Strata のログが消えても原因を見分けられる）。"""
    from app.models_mgmt import strata_start_trace as trace

    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(trace, "_path", lambda: tmp_path / "timings.jsonl")
    monkeypatch.setattr(trace, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(strata, "_root", lambda: tmp_path)
    monkeypatch.setattr(strata_gateway, "_read", lambda: {"qwen": {
        "family": "qwen", "model": "m", "context": "32k", "port": 8095, "activated": True}})
    states = iter([False, True, True])
    monkeypatch.setattr(strata_gateway, "get_instance", lambda _a: {"loaded": next(states)})
    monkeypatch.setattr(strata_gateway, "_api_ready", lambda _p: True)
    monkeypatch.setattr(strata_gateway, "apply_thinking", lambda _a: True)

    def fake_run(args, *, timeout=30):
        import time as _t
        (tmp_path / "launch-x.log").write_text("memory guard: waiting\nloading weights\n")
        _t.sleep(0.15)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
    monkeypatch.setattr(strata_gateway, "_run", fake_run)
    assert strata_gateway.start_instance("qwen") == (True, "")
    rows = trace.recent()
    assert len(rows) == 1 and rows[0]["ok"] and rows[0]["alias"] == "qwen"
    assert {"prepare", "launch", "verify", "finish"} <= set(rows[0]["stages"])
    assert [line[1] for line in rows[0]["log_lines"]] == ["memory guard: waiting", "loading weights"]


def test_linux_start_and_stop_keep_the_same_systemd_unit(monkeypatch, tmp_path):
    """目的: 起動の仕組みを platforms へ移しても、Linux の unit の名前・設定・止め方が前と同じこと。根拠: 本番の推論 PC は Linux で動く。"""
    from app.platforms.linux import LinuxPlatform, subprocess as linux_subprocess

    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(strata, "_root", lambda: tmp_path)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "inactive\n", "")

    monkeypatch.setattr(linux_subprocess, "run", run)
    assert isinstance(strata_gateway.host, LinuxPlatform)
    done = strata_gateway._run(["launch", "--save-preset", "cd-qwen", "--no-tui"], timeout=420)
    stop, start = calls
    assert done.returncode == 0 and stop == ["systemctl", "--user", "stop", "control-deck-strata-qwen"]
    assert start[:5] == ["systemd-run", "--user", "--quiet", "--collect", "--unit=control-deck-strata-qwen"]
    assert {"--property=Type=oneshot", "--property=RemainAfterExit=yes", "--property=TimeoutStartSec=420", "--property=TimeoutStopSec=30",
            "--property=UMask=0077", "--setenv=PYTHONUNBUFFERED=1", f"--setenv=HOME={tmp_path / 'home'}"} <= set(start)
    assert start[-5:] == [str(strata.binary_path()), "launch", "--save-preset", "cd-qwen", "--no-tui"]
    assert strata_gateway._unit_active("qwen") is False and calls[-1] == ["systemctl", "--user", "is-active", "control-deck-strata-qwen"]


def test_starts_and_catalog_reads_tell_strata_the_gpu_on_amd_only_machines(monkeypatch, tmp_path):
    """目的: AMD の GPU だけの PC では、起動・状態・本体の目録の読み取りに GPU の種類（hip）を渡し、
    ほかの作り手の GPU もある PC・GPU の分からない PC では渡さず、導入と更新には決して渡さないこと。

    根拠: 2026-12-26 本番で `strata launch --plan` が 100 秒でも終わらず、本体の目録の読み取りが 90 秒で時間切れになった。Strata が目録の
    行ごとに rocminfo を呼び直し、続けて呼ぶと 1 回約 1 秒かかるため（渡すと 2〜6 秒）。更新では「利用者が選んだ」と扱われ、
    GPU を替えたときの確認が飛ばされる（上流の updater.py の make_guard）。
    対象: file:backend/app/models_mgmt/strata.py, file:backend/app/models_mgmt/strata_gateway.py, file:backend/app/models_mgmt/strata_live.py
    """
    from app.diagnostics import selftest
    from app.models_mgmt import strata_catalog, strata_live

    vendors = {strata_catalog.AMD_VENDOR}
    monkeypatch.setattr(strata_catalog, "gpu_vendors", lambda: vendors)
    monkeypatch.delenv(strata.ENGINE_BACKEND, raising=False)
    monkeypatch.setattr(strata, "_root", lambda: tmp_path)
    monkeypatch.setattr(strata, "installed", lambda: True)
    seen = {}

    class Host:
        def launch_service(self, _name, _command, *, env, **_kw):
            seen["launch"] = env
            return 0, ""

    def run(command, *, env, **_kw):
        seen[command[1] if command[1] != "-I" else "catalog"] = env
        return subprocess.CompletedProcess(command, 0, "[]", "")

    monkeypatch.setattr(strata_gateway, "host", Host())
    monkeypatch.setattr(subprocess, "run", run)
    strata_gateway._run(["launch", "--no-tui", "--save-preset", "cd-nano"])
    assert seen["launch"][strata.ENGINE_BACKEND] == "hip" and "HOME" in seen["launch"]
    assert set(seen["launch"]) <= {"HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "STRATA_HOME", "PATH", strata.ENGINE_BACKEND, "PYTHONUNBUFFERED"}
    strata_gateway._run(["launch", "--status"])
    assert seen["launch"][strata.ENGINE_BACKEND] == "hip"

    control = tmp_path / "control" / "0.1.96"
    (control / "python" / "bin").mkdir(parents=True)
    (control / "python" / "bin" / "python3.12").write_text("")
    monkeypatch.setattr(strata_live, "_control_dir", lambda: control)
    strata_live.rows(refresh=True)
    assert seen["catalog"][strata.ENGINE_BACKEND] == "hip"

    # 目録を読めないときは、手の表へ戻ったことと理由が診断に出て、読めたら消える
    def slow(command, **_kw):
        raise subprocess.TimeoutExpired(command, 90)

    monkeypatch.setattr(strata_live, "_last_problem", "")
    monkeypatch.setattr(strata_live, "_last_failure", 0.0)
    monkeypatch.setattr(subprocess, "run", slow)
    assert strata_live.rows(refresh=True) is None
    state, text = selftest._strata_catalog()
    assert state == "warn" and "90 秒で読み終わりません" in text
    monkeypatch.setattr(strata_live, "_last_failure", 0.0)
    monkeypatch.setattr(subprocess, "run", run)
    strata_live.rows(refresh=True)
    assert selftest._strata_catalog()[0] is True

    strata._run(["update"], timeout=5)
    assert strata.ENGINE_BACKEND not in seen["update"]

    monkeypatch.setenv(strata.ENGINE_BACKEND, "sycl")                   # 自分で決めた値は上書きしない
    assert strata.launch_env()[strata.ENGINE_BACKEND] == "sycl"
    monkeypatch.delenv(strata.ENGINE_BACKEND)
    for others in (set(), {strata_catalog.NVIDIA_VENDOR, strata_catalog.AMD_VENDOR}, {"0x8086", strata_catalog.AMD_VENDOR}):
        vendors = others
        assert strata.ENGINE_BACKEND not in strata.launch_env()


@pytest.mark.parametrize("model", ["iq2_xxs", "iq2_xs", "mxfp4"])
def test_mistral_flash_registration_and_explicit_launch(monkeypatch, tmp_path, model):
    """目的: Nano だけの本体目録でも Flash を選べ、明示的な起動まで取得しない。
    評価: 配布元・分割数・起動引数と、起動後の有効化・停止を確認する。
    根拠: 2026-12-30 の依頼。Strata CLI の nemochonk 系列は Nano 専用。
    対象: file:backend/app/models_mgmt/strata_flash/__init__.py
    """
    from app.models_mgmt import libraries, runtime_catalog, strata_catalog, strata_flash as flash, strata_live

    _managed(monkeypatch, tmp_path)
    monkeypatch.setattr(strata, "_root", lambda: tmp_path)
    monkeypatch.setattr(libraries, "default_models_dir", lambda: tmp_path)
    monkeypatch.setattr(strata_catalog, "gpu_vendors", lambda: {strata_catalog.AMD_VENDOR})
    monkeypatch.setattr(strata_live, "rows", lambda **kw: [
        {"family": "nemochonk", "model": "Compact", "offered": True, "verdict": "fits"},
        {"family": flash.FAMILY, "model": "third-party", "offered": True, "verdict": "fits"}])
    assert strata_catalog.quant_ids(flash.FAMILY) == {"iq2_xxs", "iq2_xs", "mxfp4"}
    assert not strata_catalog.is_valid(flash.FAMILY, "q148")
    with pytest.raises(ValueError, match="確認済みの配布元"):
        flash.folder("third-party")
    entries = [e for e in runtime_catalog.entries_for("strata") if e.family == flash.FAMILY]
    assert len(entries) == 3
    entry, = [e for e in entries if e.quantization == model]
    assert entry.supported and entry.acquire == "runtime"
    repo, revision, files = flash.PACKS[model]
    assert entry.source_url == "https://huggingface.co/" + repo
    assert len(revision) == 40
    source = flash.folder(model)
    if model == "mxfp4":
        assert repo == "mistralai/NemoChonk-Flash-422B-A24B-Preview"
        assert len(set(files)) == 15
    else:
        assert repo == "Xylolabs/NemoChonk-Flash-422B-A24B-Preview-GGUF"
        count = 3 if model == "iq2_xxs" else 4
        assert len(set(files)) == count and all(f.startswith(model.upper() + "/") for f in files)
        source /= f"NemoChonk-Flash-422B-A24B-Preview-{model.upper()}-00001-of-{count:05}.gguf"
    assert not strata_catalog.is_valid("nemochonk", model)
    active = set()
    monkeypatch.setattr(strata_gateway, "_unit_active", lambda alias: alias in active)
    monkeypatch.setattr(strata_gateway, "_api_ready", lambda port, alias: alias in active and port == 18097)
    monkeypatch.setattr(strata_gateway.host, "end_service", lambda unit, left: active.remove("mf"))

    def launch(alias, cfg, explicit):
        assert explicit and not active
        args = flash.command(alias, cfg)
        assert args[args.index("--model") + 1] == str(source)
        assert args[args.index("--host") + 1] == "127.0.0.1"
        assert args[args.index("--ctx") + 1] == "32768"
        assert args[args.index("--kv") + 1] == "q8_0"
        if model == "iq2_xxs":
            assert args[args.index("--lookup") + 1] == "3"
        else:
            assert "--lookup" not in args
        assert args[args.index("--promote") + 1] == ("3" if model == "iq2_xxs" else "0")
        assert args[args.index("--mtp") + 1] == "0"
        assert args[args.index("--expert-profile") + 1] == "off"
        active.add(alias)
        return True, ""

    monkeypatch.setattr(flash, "start", launch)
    cfg = strata_gateway.save_instance("mf", family=flash.FAMILY, model=model, port=18097)
    assert cfg["vision"] == "off"
    assert "--mmproj" not in flash.command("mf", cfg)
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("mf2", family=flash.FAMILY, model=model, port=18098, vision="cpu")
    image = strata_gateway.save_instance("mf2", family=flash.FAMILY, model=model, port=18098, vision="gpu")
    assert image["vision"] == "gpu"
    args = flash.command("mf2", image)
    assert args[args.index("--mmproj") + 1] == str(flash.projector())
    assert args[args.index("--vram-reserve-gb") + 1] == "2"
    assert cfg["drafting"] == ("auto" if model == "iq2_xxs" else "off")
    assert "--lookup" not in flash.command("mf", dict(cfg, drafting="off"))
    assert "--lookup" not in flash.command("mf", {k: v for k, v in cfg.items() if k != "drafting"})
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.save_instance("mf2", family=flash.FAMILY, model=model, port=18098, drafting="mtp")
    assert not strata_gateway._start("mf", explicit=False)[0]
    assert not active
    assert strata_gateway.start_instance("mf") == (True, "")
    assert strata_gateway.get_instance("mf")["activated"]
    with pytest.raises(strata_gateway.StrataGatewayError):
        strata_gateway.delete_instance("mf")
    assert strata_gateway.stop_instance("mf") == (True, "")
    assert not strata_gateway.get_instance("mf")["loaded"]


def test_flash_download_and_identity_keep_gguf_variants_separate(monkeypatch, tmp_path):
    """目的: Flash は別の量子化が同居しても、選んだ版の分割だけを取得・照合する。
    評価: 取得先と固定版、全分割の照合、リンクの拒否を確かめる。
    根拠: 同じ配布元の IQ2_XXS と IQ2_XS は同じライブラリ内に置く。
    """
    from app.models_mgmt import libraries, strata_flash as flash
    from app.models_mgmt.strata_flash import __main__ as runner

    monkeypatch.setattr(strata, "_root", lambda: tmp_path)
    monkeypatch.setattr(libraries, "default_models_dir", lambda: tmp_path)
    flash.binary().parent.mkdir(parents=True)
    flash.binary().touch()
    folder = flash.folder("iq2_xxs")
    folder.mkdir()
    calls = []

    async def download(job, repo, files, *, revision, fetch_sizes):
        calls.append((repo, revision, files, fetch_sizes))
        for name in files:
            (folder / name.split("/")[-1]).touch()

    monkeypatch.setattr(runner.hf, "download", download)
    monkeypatch.setattr(runner.host, "cpu_flags", lambda: set())
    with pytest.raises(RuntimeError, match="AVX2"):
        runner.prepare("iq2_xxs", True)
    assert not calls
    monkeypatch.setattr(runner.host, "cpu_flags", lambda: {"avx2", "f16c", "fma"})
    for model in ("iq2_xxs", "iq2_xs"):
        runner.prepare(model, True)
        repo, revision, files = flash.PACKS[model]
        assert calls[-1] == (repo, revision, list(files), True)
    cfg = {"model": "iq2_xxs", "port": 8153, "context": "32k", "kv": "int8"}
    _, metadata = flash.identity("mf", cfg)
    assert len(metadata) == 4
    assert all("IQ2_XXS" in name or name == "--executable" for name, _ in metadata)
    assert "--mmproj" not in dict(metadata)
    flash.projector().parent.mkdir()
    flash.projector().touch()
    _, image_meta = flash.identity("mf", dict(cfg, vision="gpu"))
    assert "--mmproj" in dict(image_meta)
    last = folder / flash.PACKS["iq2_xxs"][2][-1].split("/")[-1]
    last.unlink()
    last.symlink_to(next(folder.glob("*-IQ2_XS-*.gguf")))
    with pytest.raises(ValueError, match="リンク"):
        flash.identity("mf", cfg)


def test_flash_vision_fetch_only_pinned_projector(monkeypatch, tmp_path):
    """目的: Flash の画像用ファイルは明示した場合だけ取得し、照合してから使う。
    評価: ローカル限定、配布元、再利用、破損、リンクを検査する。
    根拠: ggml-org の Flash 専用 Q8_0 と既存のテキスト用の重みを混ぜない。
    対象: file:backend/app/models_mgmt/strata_flash/__main__.py
    """
    import hashlib
    from app.models_mgmt import libraries, strata_flash as flash
    from app.models_mgmt.strata_flash import __main__ as runner

    monkeypatch.setattr(libraries, "default_models_dir", lambda: tmp_path)
    path = flash.projector()
    assert path.parent.name == "ggml-org--NemoChonk-Flash-422B-A24B-Preview-GGUF"
    assert len(flash.VISION_SHA256) == 64 and len(flash.VISION_REVISION) == 40
    monkeypatch.setattr(flash, "VISION_SHA256", hashlib.sha256(b"fixture").hexdigest())
    calls = []

    async def download(job, repo, files, *, revision, fetch_sizes):
        calls.append((repo, revision, files, fetch_sizes))
        path.parent.mkdir()
        path.write_bytes(b"fixture")

    monkeypatch.setattr(runner.hf, "download", download)
    with pytest.raises(RuntimeError, match="モデル画面"):
        runner.prepare_vision(False)
    assert not calls
    runner.prepare_vision(True)
    runner.prepare_vision(True)
    runner.prepare_vision(False)
    assert calls == [(flash.VISION_REPO, flash.VISION_REVISION, [flash.VISION_FILE], True)]
    path.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="SHA-256"):
        runner.prepare_vision(False)
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="リンク"):
        runner.prepare_vision(True)


def test_flash_engine_is_rebuilt_after_an_update(monkeypatch, tmp_path):
    """目的: 本体の更新でエンジンの版が変わっても、会話からの自動の起動で使えること。
    評価: 前の版があれば作り直し、一度も準備していなければ画面からの操作を求める。
    対象: file:backend/app/models_mgmt/strata_flash/__main__.py
    根拠: 2027-01-01 更新の後、会話からの起動が「モデル画面から起動して」と失敗する穴が見つかった。"""
    from app.models_mgmt.strata_flash import __main__ as runner

    monkeypatch.setattr(runner.flash, "folder", lambda model: tmp_path)
    monkeypatch.setattr(runner.flash, "binary", lambda: tmp_path / "flash/new/strata-nemochonk")
    monkeypatch.setattr(runner.host, "cpu_flags", lambda: {"avx2", "f16c", "fma"})
    built = []
    monkeypatch.setattr(runner, "build", lambda: built.append(1))
    with pytest.raises(RuntimeError, match="モデル画面"):
        runner.prepare("iq2_xxs", False)
    (tmp_path / "flash/old").mkdir(parents=True)
    (tmp_path / "flash/old/strata-nemochonk").write_bytes(b"x")
    runner.prepare("iq2_xxs", False)
    assert built == [1]


def _missing_from_patch(patch: str, upstream) -> set[str]:
    """パッチが足した #include と CMake のソースのうち、パッチにも上流にも無い物。"""
    import re

    new = set(re.findall(r"^--- /dev/null\n\+\+\+ b/engine/src/nemochonk/(\S+)", patch, re.M))
    added = "\n".join(line for line in patch.splitlines() if line.startswith("+"))
    used = set(re.findall(r'#include "([^"]+)"', added)) | set(re.findall(r"\$\{_nc_dir\}/([^\s)]+)", added))
    return used - new - set(upstream)


def test_flash_patch_carries_every_file_it_refers_to():
    """目的: Flash のパッチが、新しく足したファイルを入れ忘れたまま公開されないこと。
    評価: 足した #include と CMake のソースが、パッチの新しいファイルか上流の一覧にあるか。抜けた形を見つけることも確かめる。
    対象: file:backend/app/models_mgmt/strata_flash/mmap.patch
    根拠: 2027-01-02 v0.477 のパッチに 3 つのファイルが入っておらず、どの機械でも組み立てられず起動しなかった。"""
    from app.models_mgmt import strata_flash as flash

    patch = flash.PATCH.read_text()
    assert _missing_from_patch(patch, flash.UPSTREAM_FILES) == set()
    assert _missing_from_patch(patch.replace("--- /dev/null", "--- a/x"), flash.UPSTREAM_FILES) == {
        "nc_expert_io.hpp", "nc_ram_tier.hpp", "nc_iq2xxs_avx512.cpp"}        # v0.477 で抜けていた 3 つ
    assert _missing_from_patch(patch + "\n+  target_sources(x PRIVATE ${_nc_dir}/nc_gone.cpp)\n", flash.UPSTREAM_FILES) == {"nc_gone.cpp"}
