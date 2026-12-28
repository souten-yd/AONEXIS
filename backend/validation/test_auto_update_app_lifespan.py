"""Registered FastAPI application: in-memory ASGI lifespan, inert callbacks.

This test executes app.main.app (including the actual registered lifespan),
not a copied startup expression. All services and process/worker callbacks
are explicit mocks. There is no HTTP request or live auto-update.
"""
import asyncio
import importlib
import os
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("isolated,opt_in,no_machine,expected", [
    ("0", "0", "0", True), ("0", "1", "0", True),
    ("1", "0", "0", False), ("1", "1", "0", True),
    ("0", "0", "1", False), ("0", "1", "1", False),
    ("1", "0", "1", False), ("1", "1", "1", False),
])
def test_registered_app_lifespan_update_gate(monkeypatch, tmp_path, isolated, opt_in, no_machine, expected):
    from app import config, main
    from app.maintenance import auto_update

    for name, value in (("CONTROL_DECK_ISOLATED", isolated),
                        ("CONTROL_DECK_ISOLATED_UPDATE", opt_in),
                        ("CONTROL_DECK_NO_MACHINE_TASKS", no_machine)):
        monkeypatch.setenv(name, value)

    started, cancelled, sync_calls = [], [], []

    def sync(name, value=None):
        def call(*args, **kwargs):
            sync_calls.append(name)
            return value
        return call

    def loop(name):
        async def call(*args, **kwargs):
            started.append(name)
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(name)
        return call

    def target(module_name, attribute, value):
        mod = importlib.import_module("app." + module_name)
        monkeypatch.setattr(mod, attribute, value)

    # Startup calls are intentionally mocked before the ASGI app sees startup.
    # This includes real DB/job recovery, notifications, host and disk services.
    monkeypatch.setattr(main, "os", SimpleNamespace(geteuid=lambda: 1000, environ=os.environ))
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "init_db", sync("init_db"))
    monkeypatch.setattr(main, "seed_roles", sync("seed_roles"))
    monkeypatch.setattr(main, "SessionLocal", sync("SessionLocal", SimpleNamespace(close=sync("close_db"))))
    monkeypatch.setattr(main, "collector", SimpleNamespace(run=loop("collector")))
    for module, attr in (
        ("commander.accounts", "scrub_recorded_emails"),
        ("knowledge.access_gate", "check_on_startup"),
        ("security.data_perms", "harden"),
        ("devdata", "auto_seed"),
        ("bootstrap", "remove_retired_repair_app"),
        ("jobs.service", "begin_startup"),
        ("jobs.service", "recover_on_startup"),
        ("jobs.service", "begin_shutdown"),
        ("addon_runtime.grants", "sweep_staged"),
        ("http_tls", "shared_ssl_context"),
        ("skills.watch", "rescan_in_background"),
        ("diagnostics.journal", "warm_in_background"),
        ("models_mgmt.content_guard", "_rebuild_bg"),
        ("maintenance.watchdog", "notify_ready"),
        ("maintenance.watchdog", "start_stall_watcher"),
        ("maintenance.watchdog", "sd_notify"),
        ("maintenance.shutdown", "start_exit_guard"),
        ("diagnostics.loadstore", "close"),
        ("features.registry", "restore_enabled_services"),
        ("server_mode.service", "reconcile"),
        ("monitoring.fan_control", "shutdown"),
    ):
        target(module, attr, sync(module + "." + attr))
    target("models_mgmt.thinking", "migrate_shared_reasoning", sync("migrate_shared_reasoning", {}))
    target("monitoring.electricity", "accumulator",
           SimpleNamespace(load=sync("electricity.load"), persist=sync("electricity.persist")))
    target("diagnostics.load", "recorder", SimpleNamespace(flush=sync("load.flush")))
    async def bounded(_name, awaitable, _timeout):
        return await awaitable
    target("maintenance.shutdown", "bounded", bounded)

    target("resources.broker", "broker",
           SimpleNamespace(providers=SimpleNamespace(register=sync("broker.register")),
                           devices=object(), reaper_loop=loop("broker.reaper_loop")))
    target("models_mgmt.resource_provider", "provider",
           lambda: SimpleNamespace(lending_loop=loop("provider.lending_loop")))
    target("resources.addon_provider", "provider", SimpleNamespace(refresh_loop=loop("addon_provider.refresh_loop")))
    target("diagnostics.recorder", "start",
           lambda: [asyncio.create_task(loop("diagnostics.recorder")())])
    for module, attr in (
        ("jobs.service", "resume_after_startup"),
        ("workflows.chat_resume", "resume_after_startup"),
        ("workflows.chat_resume", "orphan_watch_loop"),
        ("project_lab.cast_flow", "recover_all"),
        ("knowledge.translate_queue", "queue_loop"),
        ("knowledge.atlas_queue", "queue_loop"),
        ("workflows.engine", "scheduler_loop"),
        ("workflows.engine", "pause_recovery_loop"),
        ("workflows.engine", "system_event_loop"),
        ("workflows.business_events", "delivery_loop"),
        ("maintenance.watchdog", "watchdog_loop"),
        ("maintenance.watchdog", "_loop_ticker"),
        ("maintenance.memory_guard", "trim_loop"),
        ("applications.health", "health_check_loop"),
        ("addons.health", "health_loop"),
        ("models_mgmt.nodes", "health_loop"),
        ("models_mgmt.runpod", "guard_loop"),
        ("resources.devices", "refresh_loop"),
        ("maintenance.auto_update", "auto_update_loop"),
        ("monitoring.fan_control", "run"),
        ("maintenance.service", "maintenance_loop"),
        ("alerts.engine", "alert_loop"),
        ("models_mgmt.llama", "idle_unload_loop"),
        ("models_mgmt.large_model_lifecycle", "idle_unload_loop"),
        ("models_mgmt.large_model_lifecycle", "autostart"),
        ("features.auto_update", "feature_auto_update_loop"),
        ("speech.updates", "speech_auto_update_loop"),
        ("project_lab.runs", "watch_runs_loop"),
        ("terminals.automation_clock", "schedule_clock_loop"),
        ("integrations.opencode.chat_server", "idle_reap_loop"),
        ("news.service", "news_loop"),
        ("commander.resume", "resume_loop"),
        ("commander.team_watch", "watch_loop"),
        ("workflows.searxng", "idle_stop_loop"),
    ):
        target(module, attr, loop(module + "." + attr))
    async def no_op_stop():
        sync_calls.append("workflows.searxng.lifecycle_stop")
    target("workflows.searxng", "lifecycle_stop", no_op_stop)
    target("platforms", "host", SimpleNamespace(unit_timers=False))

    # Drive actual ASGI registration without TestClient sockets or HTTP routes.
    # Assert after shutdown so even a failing regression cancels fake tasks.
    async def exercise():
        inputs = asyncio.Queue()
        inputs.put_nowait({"type": "lifespan.startup"})
        messages, at_startup = [], []
        async def send(message):
            messages.append(message["type"])
            if message["type"] == "lifespan.startup.complete":
                await asyncio.sleep(0)
                at_startup.extend(started)
                inputs.put_nowait({"type": "lifespan.shutdown"})
        await asyncio.wait_for(main.app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}},
                                       inputs.get, send), timeout=10)
        assert messages == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
        assert at_startup.count("maintenance.auto_update.auto_update_loop") == int(expected)
        assert (auto_update.stopped() == "") == expected
        assert sorted(started) == sorted(cancelled)
    asyncio.run(exercise())

    machine = isolated != "1" and no_machine != "1"
    for name in ("monitoring.fan_control.run", "maintenance.service.maintenance_loop",
                 "models_mgmt.large_model_lifecycle.autostart", "features.auto_update.feature_auto_update_loop",
                 "speech.updates.speech_auto_update_loop", "news.service.news_loop",
                 "workflows.searxng.idle_stop_loop", "terminals.automation_clock.schedule_clock_loop"):
        assert started.count(name) == int(machine), name
    for name in ("features.registry.restore_enabled_services", "server_mode.service.reconcile",
                 "monitoring.fan_control.shutdown", "workflows.searxng.lifecycle_stop"):
        assert sync_calls.count(name) == int(machine), name
