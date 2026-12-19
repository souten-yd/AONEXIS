"""重い同期処理を event loop の上で走らせていないことの試験。

目的: 画面の応答（event loop）を止める重い同期処理が、loop の外で動くこと。

診断で、loop のスレッドが manifest の読み込み・DB・subprocess・SSL コンテキストの生成で
数秒止まっていた。重い関数をわざと遅くし、その間に loop の別のタスクが進むことを確かめる。

根拠: 2026-11-23 の本番の診断（直近 24 時間）で、Add-on の見張り 6.1 秒・Workflow の回復 2.9 秒・ランタイムの状態 3.0 秒・
SSL の生成 2〜3 秒など、画面の応答が数秒ずつ止まっていた。
2026-11-29 の本番の診断で、ローカル LLM の一覧（local_llm.list_instances・find）・端末の接続（tmux の subprocess）・
podman の image 確認・ライブラリの版（subprocess）・HF 取得の前処理（stat・unlink）・リソースの snapshot が
async の入口から直接呼ばれ、loop を最長 3.7 秒塞いでいた（docs/ISSUES.md）。頻繁には変わらない subprocess の結果
（image_exists・_python_lib_version）は短い時間だけ覚え、変更の操作で捨てることも確かめる。
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from tests.test_addon_contract import addon_manifest


async def _ticks_while(coro, *, seconds: float) -> tuple[object, int]:
    """coro が走っている間に、loop が何回 tick を刻めたかを返す。"""
    ticks = 0
    stop = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    try:
        result = await coro
    finally:
        stop.set()
        await task
    return result, ticks


def _slow(seconds: float, value=None):
    main = threading.get_ident()

    def run(*_a, **_k):
        assert threading.get_ident() != main, "event loop のスレッドで呼ばれた"
        time.sleep(seconds)
        return value

    return run


def test_manifest_load_is_cached_until_file_changes(monkeypatch, tmp_path):
    from app.addons import registry
    from app.addons.schema import parse_manifest

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    registry.reset_runtime_state_for_tests()
    registry.install(parse_manifest(addon_manifest()))
    path = registry._addon_dir("fake-addon") / registry.MANIFEST_NAME
    calls = []
    original = registry.parse_manifest
    monkeypatch.setattr(registry, "parse_manifest", lambda v: calls.append(1) or original(v))
    registry.reset_runtime_state_for_tests()
    first = registry._load_path(path)
    assert registry._load_path(path) is first
    assert len(calls) == 1
    # 書き換えたら読み直す
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n", encoding="utf-8")
    registry._load_path(path)
    assert len(calls) == 2


def test_addon_health_poll_does_not_block_loop(monkeypatch):
    from app.addons import health, registry

    monkeypatch.setattr(registry, "list_addons", _slow(0.3, []))
    _, ticks = asyncio.run(_ticks_while(health.poll_once(), seconds=0.3))
    assert ticks >= 10


def test_pause_recovery_does_not_block_loop(monkeypatch):
    from app.workflows import engine

    monkeypatch.setattr(engine, "_expire_and_collect_resumable", _slow(0.3, []))
    launched, ticks = asyncio.run(_ticks_while(engine.recover_paused_workflows_once(), seconds=0.3))
    assert launched == 0
    assert ticks >= 10


def test_runtime_environment_probes_run_off_loop(monkeypatch):
    from app.models_mgmt import runtime_policy

    main = threading.get_ident()
    seen = []

    def probe():
        seen.append(threading.get_ident())
        time.sleep(0.3)
        return {"rocm": False}, [], {"installed": False, "instances": []}, False

    monkeypatch.setattr(runtime_policy, "_probe_local_runtimes", probe)

    async def go():
        return await runtime_policy.environment()

    _, ticks = asyncio.run(_ticks_while(go(), seconds=0.3))
    assert seen and seen[0] != main
    assert ticks >= 10


def _async_value(value):
    async def run(*_a, **_k):
        return value

    return run


def test_shared_ssl_context_is_reused():
    from app.http_tls import shared_ssl_context

    assert shared_ssl_context() is shared_ssl_context()


# ---- 2026-11-29: ローカル LLM の一覧・端末・subprocess の結果の覚え書き -----------------------------


def test_local_llm_health_map_and_ensure_ready_run_lookup_off_loop(monkeypatch):
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "list_instances", _slow(0.3, []))
    result, ticks = asyncio.run(_ticks_while(local_llm.health_map(), seconds=0.3))
    assert result == {}
    assert ticks >= 10

    monkeypatch.setattr(local_llm, "instance_for_port", _slow(0.3, None))
    ok, ticks = asyncio.run(_ticks_while(
        local_llm.ensure_ready_by_base_url("http://127.0.0.1:8123/v1"), seconds=0.3))
    assert ok is False
    assert ticks >= 10


def test_terminal_acquire_async_opens_connection_off_loop():
    from app.terminals.stream import TerminalStreamRegistry

    main = threading.get_ident()
    opened = []

    class FakeConnection:
        initial = b""
        replay = b""
        closed = 0

        async def read_loop(self, _on_data):
            await asyncio.Future()

        def close(self) -> None:
            self.closed += 1

    # 同じ鍵の 2 要求（世代 1・2）の終わる順を決めておく。以前は両方が 0.3 秒眠って先着を OS に任せたので、負荷で世代 2 が先に
    # 付くと世代 1 の attach が "stale connection generation" で落ちた（台帳 #4）。1 本目の open が済むまで 2 本目の open は返さない。
    entered = threading.Event()
    gate = threading.Event()
    calls = []

    class FakeManager:
        def open_connection(self, *_args):
            assert threading.get_ident() != main, "open_connection が event loop で呼ばれた"
            calls.append(1)
            if len(calls) == 2:
                entered.set()
            if len(calls) >= 3:
                assert gate.wait(10)
            else:
                time.sleep(0.3)
            opened.append(FakeConnection())
            return opened[-1]

    async def scenario():
        registry = TerminalStreamRegistry(FakeManager())  # type: ignore[arg-type]
        (stream, created, queue), ticks_a = await _ticks_while(
            registry.acquire_async("0123abcd", "streamtestclient0001", 1, 24, 80), seconds=0.3)
        assert created is True and ticks_a >= 10
        registry.release(stream, queue)
        # 同じ鍵で同時に来ても、接続は 1 つだけ残る（負けた側の接続は閉じる）
        task_one = asyncio.create_task(registry.acquire_async("0123abcd", "streamtestclient0002", 1, 24, 80))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        task_two = asyncio.create_task(registry.acquire_async("0123abcd", "streamtestclient0002", 2, 24, 80))
        first = await task_one
        gate.set()      # 1 本目が登録された後に 2 本目の open を返す（負けた側の接続を閉じる経路を確かめる）
        second = await task_two
        assert first[0] is second[0]
        assert sum(1 for c in opened if c.closed) == 1
        for item in (first, second):
            item[0].close()

    asyncio.run(scenario())


def test_image_exists_is_remembered_and_dropped_on_change(monkeypatch):
    from app.models_mgmt import container_runtime as cr

    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(cr, "podman", lambda: "/usr/bin/podman")
    monkeypatch.setattr(cr.subprocess, "run", lambda *a, **k: calls.append(a) or Done())
    cr.forget_image_cache()
    assert cr.image_exists("img:1") and cr.image_exists("img:1")
    assert len(calls) == 1
    cr.remove_image("img:1")              # 変更の操作で捨てる（rmi の 1 回 + 次の確認 1 回）
    assert cr.image_exists("img:1")
    assert len(calls) == 3
    cr.forget_image_cache()


def test_python_lib_version_is_remembered_and_dropped_on_install(monkeypatch, tmp_path):
    from app.features import registry

    calls = []

    class Done:
        returncode = 0
        stdout = "1.2.3\n"

    monkeypatch.setattr(registry.subprocess, "run", lambda *a, **k: calls.append(a) or Done())
    registry.forget_lib_version_cache()
    spec = {"module": "m", "distribution": "d"}
    assert registry._python_lib_version(spec, tmp_path / "python") == "1.2.3"
    assert registry._python_lib_version(spec, tmp_path / "python") == "1.2.3"
    assert len(calls) == 1
    registry.forget_lib_version_cache()
    registry._python_lib_version(spec, tmp_path / "python")
    assert len(calls) == 2
    registry.forget_lib_version_cache()


def test_package_release_status_reads_status_off_loop(monkeypatch):
    from app.features import package_updates, registry

    monkeypatch.setattr(registry, "status", _slow(0.3, {"version": "1.0.0"}))
    monkeypatch.setitem(registry.FEATURES, "loop-test", {"kind": "npm", "package": ""})
    monkeypatch.setattr(package_updates, "_npm_name", lambda spec: "")
    package_updates.forget("loop-test")
    result, ticks = asyncio.run(_ticks_while(package_updates.release_status("loop-test"), seconds=0.3))
    assert result["installed_tag"] == "1.0.0"
    assert ticks >= 10
    package_updates.forget("loop-test")


def test_resource_snapshot_reads_provider_reservations_off_loop():
    from app.resources.broker import ResourceBroker
    from app.resources.devices import fake_devices
    from app.resources.probes import ProviderRegistry

    class Slow:
        id = "slow"

        def reservations(self):
            time.sleep(0.3)
            return []

    broker = ResourceBroker(fake_devices(100), ProviderRegistry([Slow()]))
    snapshot, ticks = asyncio.run(_ticks_while(broker.snapshot(), seconds=0.3))
    assert "devices" in snapshot
    assert ticks >= 10


def test_vram_gate_reads_the_card_off_the_loop(monkeypatch):
    """起動前の空きの確認（sysfs・ファイルの大きさ）が event loop を塞がない。"""
    from app.models_mgmt import container_runtime as cr, large_model_lifecycle, vram_gate

    monkeypatch.setattr(vram_gate, "card_bytes", _slow(0.2, (1, 100)))
    monkeypatch.setattr(vram_gate, "required_bytes", _slow(0.2, 50))
    monkeypatch.setattr(vram_gate, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(vram_gate, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr(vram_gate, "holders", _slow(0.2, []))

    async def nothing(*a, **k):
        return []

    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(large_model_lifecycle, "release_for", nothing)
    room, ticks = asyncio.run(_ticks_while(vram_gate.wait_for_room("radiance", "q", {}), seconds=0))
    assert room.ok is False and ticks >= 10
