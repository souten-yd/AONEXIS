"""目的: 管理済みモデルと実際の待受サービスが一致した場合だけ保護資料を使う。
根拠: ループバックや登録先の名目だけでは、別サービスへの外送を防げない。
"""
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from app.models_mgmt import local_llm, runtime_provider
from app.models_mgmt import ai_gateway
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform
from app.security import chat_local


def test_wire_id_is_checked_against_the_actual_managed_instance(monkeypatch):
    base = "http://127.0.0.1:8151/v1"
    calls = []
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [
        {"alias": "qwen-strata", "runtime": "strata", "port": 8151, "base_url": base}])
    monkeypatch.setattr(ai_gateway, "require_local_target", lambda target: calls.append(target.model))
    monkeypatch.setattr(runtime_provider, "provider_for_base_url", lambda _: SimpleNamespace(kind="strata"))
    assert chat_local._unit_for(base, "strata") == "control-deck-strata-qwen-strata.service"
    assert calls == ["qwen-strata"]
    assert chat_local._unit_for(base, "cloud:qwen") is None
    assert chat_local._unit_for("http://127.0.0.1:8111/v1", "strata") is None
    assert chat_local._unit_for("https://outside.example", "strata") is None


def test_no_wildcard_port_or_other_unit_may_use_the_registered_listener(monkeypatch):
    monkeypatch.setattr(chat_local, "host", LinuxPlatform())
    monkeypatch.setattr(chat_local, "_binding_for", lambda *a: chat_local._Binding("control-deck-qwen.service", None))
    conn = SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="127.0.0.1", port=8151), pid=55)
    monkeypatch.setattr(psutil, "net_connections", lambda **_: [conn])
    monkeypatch.setattr(Path, "read_text", lambda *_: "0::/user.slice/control-deck-qwen.service")
    assert chat_local.serving("http://127.0.0.1:8151", "strata")
    monkeypatch.setattr(Path, "read_text", lambda *_: "0::/user.slice/control-deck-qwen.service-fake")
    assert not chat_local.serving("http://127.0.0.1:8151", "strata")
    conn.pid = None
    assert not chat_local.serving("http://127.0.0.1:8151", "strata")


def test_podman_listener_must_be_in_the_exact_running_container(monkeypatch):
    from app.models_mgmt import container_runtime

    unit = "control-deck-radiance-example.service"
    binding = chat_local._Binding(unit, "cd-radiance-example")
    cid = "a" * 64
    group = f"/user.slice/libpod-{cid}.scope/container"
    groups = {30: group, 40: f"/app.slice/{unit}", 55: group}
    reply = SimpleNamespace(stdout=f"{cid} 30 40 true\n")
    conn = SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="127.0.0.1", port=8151), pid=55)
    listeners = [conn]
    monkeypatch.setattr(chat_local, "host", LinuxPlatform())
    monkeypatch.setattr(chat_local, "_binding_for", lambda *_: binding)
    monkeypatch.setattr(chat_local, "_cgroup", groups.__getitem__)
    monkeypatch.setattr(container_runtime, "podman", lambda: "/usr/bin/podman")
    monkeypatch.setattr(psutil, "net_connections", lambda **_: listeners)

    def inspect(args, **kwargs):
        assert args[1:3] == ["--remote=false", "inspect"]
        assert args[-1] == binding.container and kwargs["check"] and kwargs["timeout"] == 3
        return reply

    monkeypatch.setattr(chat_local.subprocess, "run", inspect)
    base = "http://127.0.0.1:8151"
    assert chat_local.serving(base, "example")
    for forged in (group + "-other", "/app.slice/" + unit, f"/misc/libpod-{'b' * 64}.scope/container"):
        groups[55] = forged
        assert not chat_local.serving(base, "example")
    groups[55] = group
    groups[40] += "-wrong"
    assert not chat_local.serving(base, "example")
    groups[40] = f"/app.slice/{unit}"
    listeners.append(SimpleNamespace(status=psutil.CONN_LISTEN, laddr=conn.laddr, pid=None))
    assert not chat_local.serving(base, "example")
    listeners.pop()
    reply.stdout = f"{cid} 30 40 false\n"
    assert not chat_local.serving(base, "example")


@pytest.mark.parametrize("runtime", ["mlx", "llama.cpp"])
def test_a_mac_runtime_is_proved_by_its_launchd_job(monkeypatch, runtime):
    """目的: Mac の手元の LLM（MLX・llama.cpp）でも、登録した常駐そのものが 127.0.0.1 で待っている時だけ、鍵の会話に使うこと。
    根拠: 証明が Linux の cgroup だけだったので、Mac では Gemma が使えなかった。launchd の常駐とその子孫、自分のプロセスの待受で見る。
    対象: chat_local._binding_for / serving・platforms/macos.py。
    評価: 常駐の子が 127.0.0.1 で待てば通る。別のプロセス・* での待受・止まった常駐・待受なし・別の口は断る。"""
    from app.models_mgmt import llama, mlx

    base, mac = "http://127.0.0.1:8100/v1", MacPlatform()
    unit = mlx._unit("gemma") if runtime == "mlx" else llama.unit_name("gemma").removesuffix(".service") + ".service"
    monkeypatch.setattr(mlx, "available", lambda: True)
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [{"alias": "gemma", "runtime": runtime, "port": 8100, "base_url": base}])
    monkeypatch.setattr(ai_gateway, "require_local_target", lambda target: None)
    monkeypatch.setattr(runtime_provider, "provider_for_base_url", lambda _: SimpleNamespace(kind=runtime))
    monkeypatch.setattr(chat_local, "host", mac)
    assert chat_local._unit_for(base, "gemma") == unit
    link = SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="127.0.0.1", port=8100), raddr=())
    links, main = [(55, link)], {"MainPID": "50"}
    seen = []
    monkeypatch.setattr(mac, "_own_links", lambda: links)
    monkeypatch.setattr(mac, "_units", lambda: SimpleNamespace(show=lambda name: seen.append(name) or main))
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(children=lambda recursive: [SimpleNamespace(pid=55)] if pid == 50 else []))
    assert chat_local.serving(base, "gemma") and set(seen) == {unit}
    links[:] = [(55, link), (77, link)]                 # 同じ口に、常駐の外のプロセスもいる
    assert not chat_local.serving(base, "gemma")
    links[:] = [(77, link)]
    assert not chat_local.serving(base, "gemma")
    links[:] = [(55, link)]
    link.laddr = SimpleNamespace(ip="0.0.0.0", port=8100)
    assert not chat_local.serving(base, "gemma")
    link.laddr = SimpleNamespace(ip="127.0.0.1", port=8101)
    assert not chat_local.serving(base, "gemma")
    link.laddr = SimpleNamespace(ip="127.0.0.1", port=8100)
    main["MainPID"] = "0"
    assert not chat_local.serving(base, "gemma")
    links.clear()
    assert not chat_local.serving(base, "gemma")
    if runtime == "mlx":                                # Mac の登録を写しただけの、MLX の動かない機械では選ばない
        monkeypatch.setattr(mlx, "available", lambda: False)
        assert not chat_local.registered(base, "gemma")


def test_unverified_manual_model_falls_back_to_managed_auto(monkeypatch):
    from app.models_mgmt import gateway

    rad = "http://127.0.0.1:8100/v1"
    sly = "http://127.0.0.1:8102/v1"
    monkeypatch.setattr(runtime_provider, "resolve_target", lambda base, model:
                        (rad, "radiance") if model == gateway.AUTO_MODEL else (base, model))
    monkeypatch.setattr(chat_local, "_binding_for", lambda base, model:
                        chat_local._Binding("control-deck-radiance-example.service", "cd-radiance-example")
                        if (base, model) == (rad, "radiance") else None)
    assert chat_local.target(sly, "swift") == (rad, "radiance")


def test_auto_skips_ineligible_preferred_runtime(monkeypatch):
    from app.models_mgmt import gateway, runtime_policy

    rows = [
        {"alias": "swift", "runtime": "sly-radiance", "port": 8102, "loaded": True},
        {"alias": "never-activated", "runtime": "strata", "port": 8109, "activated": False},
        {"alias": "native", "runtime": "llama.cpp", "port": 8099, "loaded": True},
    ]
    monkeypatch.setattr(local_llm, "list_instances", lambda **_: rows)
    monkeypatch.setattr(gateway, "_selected_runtime", lambda: "sly-radiance")
    monkeypatch.setattr(runtime_policy, "prefer_models", lambda models, _: models)
    monkeypatch.setattr(chat_local, "_binding_for", lambda base, model:
                        chat_local._Binding("cdapp-llama-native.service", None)
                        if model == "native" and base == "http://127.0.0.1:8099/v1" else None)
    assert gateway.resolve_instance(gateway.AUTO_MODEL)["alias"] == "swift"
    expected = ("http://127.0.0.1:8099/v1", "native")
    assert chat_local.target(gateway.base_url(), gateway.AUTO_MODEL) == expected
    assert chat_local.target(gateway.base_url(), "swift") == expected
