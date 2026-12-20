"""Mac の常駐（app/platforms/launchd_units）。

目的: Linux と同じ指示書・同じ語で、Mac でもアプリと llama.cpp を起動・停止できること。
根拠: 2026-12-21、Mac に llama.cpp を入れるため、systemd の指示書を launchd へ読み替える口を足した。
対象: 指示書の読み取り、launchd の設定、実際の起動・停止・入れ替え・失敗時の諦め、llama.cpp の引数と配布物の選び方。
評価: 読み替えはどの OS でも確かめる。実際の launchd は macOS でだけ、一時フォルダの名前で動かして片付ける。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.applications import systemd
from app.platforms import launchd_units
from app.platforms.launchd_units import Units, parse, plist

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="launchd は macOS だけ")


def _unit(argv: list[str], log: Path, **over) -> str:
    return systemd.build_unit_content(**{"name": "t", "exec_argv": argv, "working_directory": None, "environment": {}, "restart_policy": "on-failure",
                                         "stop_timeout_seconds": 5, "stdout_path": log, "stderr_path": log, **over})


def test_values_survive_the_round_trip(tmp_path):
    argv = ["/bin/echo", 'a "b" \\c', "100% $HOME", "日本 語"]
    unit = parse(_unit(argv, tmp_path / "log", environment={"K": 'v "1" $x 5%'}, working_directory="/tmp/a b"))
    assert unit["argv"] == argv and unit["env"] == {"K": 'v "1" $x 5%'} and unit["cwd"] == "/tmp/a b"
    assert (unit["stop"], unit["burst"], unit["interval"], unit["stdout"]) == (5, 5, 60, str(tmp_path / "log"))


def test_unknown_specifiers_are_refused():
    with pytest.raises(ValueError):
        parse("[Service]\nExecStart=/bin/echo %h\n")


@pytest.mark.parametrize(("policy", "keep"), [("no", False), ("on-failure", {"SuccessfulExit": False}), ("always", True), ("on-success", {"SuccessfulExit": True})])
def test_restart_policies(tmp_path, policy, keep):
    data = plist("x", parse(_unit(["/bin/echo"], tmp_path / "l", restart_policy=policy)), tmp_path)
    assert data["KeepAlive"] == keep and data["ProgramArguments"][-1] == "/bin/echo"


def test_the_guard_gives_up_after_repeated_starts(tmp_path):
    """2 回まで動かし、3 回目は本体を動かさずに正常終了して印を残す（launchd はそこで起動し直さなくなる）。"""
    run = ["/bin/sh", "-c", launchd_units._GUARD, "t", str(tmp_path), "60", "2", "echo before", "/bin/sh", "-c", "echo body; exit 7"]
    first, second, third = (subprocess.run(run, capture_output=True, text=True, check=False) for _ in range(3))
    assert first.returncode == second.returncode == 7 and second.stdout == "before\nbody\n"
    assert third.returncode == 0 and third.stdout == "" and (tmp_path / "failed").is_file()


def test_only_our_services_are_accepted(tmp_path):
    units = Units(tmp_path / "u", tmp_path / "a")
    for name in ("com.apple.Finder", "other.service", "cdapp-x.timer", "../cdapp-1.service"):
        assert units.command("start", name)[0] != 0
        assert "not-found" in units.command("show", name)[1]


@mac_only
def test_start_replace_and_stop_for_real(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name, log = "cdapp-test.service", tmp_path / "log"
    path = units.directory / name
    path.write_text(_unit(["/bin/sleep", "300"], log), encoding="utf-8")
    try:
        assert units.command("start", name)[0] == 0
        first = _until(units, name, "active")
        for _ in range(50):
            command = subprocess.run(["/bin/ps", "-o", "command=", "-p", first["MainPID"]], capture_output=True, text=True, check=True).stdout
            if command.strip() == "/bin/sleep 300":   # 起動の途中は xpcproxy や間に入る sh が見える
                break
            time.sleep(0.1)
        assert command.strip() == "/bin/sleep 300"       # 間に入る sh は残らず、同じ pid が本体になる
        path.write_text(_unit(["/bin/sleep", "301"], log), encoding="utf-8")
        assert units.command("restart", name)[0] == 0
        assert _until(units, name, "active")["MainPID"] != first["MainPID"]
        assert units.command("enable", name)[0] == 0 and units.show(name)["UnitFileState"] == "enabled"
        assert units.command("disable", name)[0] == 0 and not list(units.agents.iterdir())
        assert units.command("stop", name)[0] == 0 and units.show(name)["ActiveState"] == "inactive"
        path.unlink()
        units.command("daemon-reload")
        assert not list((units.directory / "state").iterdir()) and units.show(name)["LoadState"] == "not-found"
    finally:
        units.stop(name)


@mac_only
def test_a_crash_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name = "cdapp-crash.service"
    (units.directory / name).write_text(_unit(["/bin/sh", "-c", "exit 3"], tmp_path / "log"), encoding="utf-8")
    try:
        units.command("start", name)
        state = _until(units, name, "activating", sub="auto-restart")
        assert state["ExecMainStatus"] == "3"
    finally:
        units.stop(name)


def _until(units: Units, name: str, active: str, sub: str = "") -> dict[str, str]:
    for _ in range(50):
        state = units.show(name)
        if state["ActiveState"] == active and sub in state["SubState"]:
            return state
        time.sleep(0.1)
    raise AssertionError(state)


def test_the_mac_package_is_chosen_only_for_metal():
    from app.models_mgmt import llama

    names = ["llama-linux-rocm-r9700-b1.tar.gz", "llama-linux-amd-vulkan-b1.tar.gz", "llama-macos-metal-arm64-b1.tar.gz", "llama-windows-vulkan-x64.zip"]
    found = {item["backend"]: item["name"] for item in llama._classify_assets([{"name": n} for n in names])}
    assert found == {"rocm": names[0], "vulkan": names[1], "metal": names[2]}


def test_without_a_ram_folder_nothing_is_parked_on_disk(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "KV_SNAPSHOT_ROOT", None)
    monkeypatch.setattr(llama, "KV_SNAPSHOT_ENABLED", True)
    assert llama._kv_dir("x", create=True) is None and llama.save_prompt_state("x") == 0
    llama.discard_prompt_state("x")


def test_models_have_a_place_to_be_chosen_from(tmp_path, monkeypatch):
    """Mac には /data1tb が無く、どのモデルを選んでも「新しく選べるのは  の中だけ」と断られていた（2026-12-21）。"""
    from app.files import service as files
    from app.models_mgmt import libraries, model_paths
    from app.platforms import host

    folder = tmp_path / "models"
    monkeypatch.setattr(host, "model_dir", lambda data: folder, raising=False)
    monkeypatch.setattr(model_paths, "SELECTION_ROOTS", ())
    with pytest.raises(PermissionError, match="置き場所がありません"):
        model_paths.resolve_selection(str(tmp_path))
    folder.mkdir()
    model = folder / "a.gguf"
    model.write_bytes(b"GGUF")
    assert model_paths.resolve_selection(str(model)) == model.resolve() == files.resolve(str(model))
    assert libraries._builtin_library()["path"] == str(folder)
    with pytest.raises(PermissionError):
        model_paths.resolve_selection(str(tmp_path))
