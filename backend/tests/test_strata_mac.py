"""Apple Silicon の Mac で Strata を使うとき: 動く物・載る物だけを出し、launchd の常駐として起動・停止できること。

目的:
(1) 32GB の Mac の目録に、上流が Metal で動かし、GPU が使えるメモリに収まる量子化だけが出ること
(2) 入っている Strata が古いときは、登録の前に「どの版から使えるか」が出て、登録も起動も断ること
(3) Muse・NemoChonk の登録と起動の引数が、その系列が受け付ける物だけになること（--drafting でなく --mtp）
(4) 起動の命令が切り離したサーバーが、命令が終わっても生き続け、停止で残らず消えること
根拠: 2026-12-23 利用者「MAC及びLinuxでMuseのStrata版を目録として追加しておいて」。値は上流 v0.2.40 の mac_fit.py・glimmer_family.py。
対象: file:backend/app/models_mgmt/strata_catalog.py, file:backend/app/models_mgmt/strata_gateway.py, file:backend/app/platforms/launchd_units.py
評価: 機械の役（MacPlatform・LinuxPlatform）とメモリの量を差し替えて、どの OS でも確かめる。launchd は macOS でだけ、偽の strata で本当に動かす。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.models_mgmt import (hf_search, runtime_catalog, runtime_settings, strata, strata_catalog, strata_gateway, strata_live)
from app.platforms import launchd_units
from app.platforms.base import Memory
from app.platforms.launchd_units import Units
from app.platforms.macos import MacPlatform
from tests.machine import mac_only

GIB = 1024 ** 3


class Mac(MacPlatform):
    """32GB・macOS 27 の Mac（試験の機械の実際の値は使わない）。"""

    ram, major = 32 * GIB, 27

    def memory(self):
        return Memory(total=self.ram, available=self.ram // 2)

    def gpu_memory_limit(self):
        return int(self.ram * 2 / 3)

    def os_major(self):
        return self.major


@pytest.fixture
def mac(monkeypatch):
    machine = Mac()
    for module in (strata_catalog, strata_gateway, runtime_catalog):
        monkeypatch.setattr(module, "host", machine)
    monkeypatch.setattr(strata_catalog, "has_nvidia_gpu", lambda: False)
    monkeypatch.setattr(strata_catalog, "machine_gib", lambda: (32.0, None))
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 92))
    monkeypatch.setattr(strata_live, "rows", lambda **kw: None)
    return machine


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(strata, "installed", lambda: True)
    monkeypatch.setattr(strata_gateway, "_path", lambda: tmp_path / "models.json")
    monkeypatch.setattr(strata_gateway, "_running", lambda: [])


def shown(family: str) -> dict[str, str]:
    row = next(r for r in strata_catalog.api_payload()["families"] if r["id"] == family)
    return {q["id"]: q["fit"] for q in row["quantizations"]} if row["visible"] else {}


def test_a_32gb_mac_lists_only_what_metal_runs_and_what_fits(mac):
    muse = shown("glimmer")
    assert muse["gsq-rco-iq3_xxs"] == muse["ud-q4_k_xl"] == "fits" and muse["ud-q5_k_xl"] == "tight"
    assert not {"ud-q6_k_xl", "q8_0", "bf16"} & muse.keys()
    for family in ("qwen", "deepseek41", "nemochonk", "nvfp4", "hy4-flash"):
        assert shown(family) == {}, family
    entries = {e.id: e for e in runtime_catalog.entries_for("strata")}
    muse_row = entries["glimmer/gsq-rco-iq3_xxs"]
    assert muse_row.supported and muse_row.fit == "fits" and muse_row.need_ram_gib == 16.3 and muse_row.need_vram_gib is None
    assert "deepseek41/gsq-rco-iq1_s" not in entries


def test_a_larger_mac_gets_more_and_an_older_macos_gets_less(mac):
    mac.ram = 128 * GIB
    assert not shown("nemochonk-flash")  # Flash の HIP 版は大容量の Mac にも出さない
    assert shown("glimmer")["bf16"] == "fits" and set(shown("nemochonk")) == {"ultra", "compact", *(f"gsq-rco-{q}" for q in ("iq3_s", "iq3_xxs", "iq2_s", "iq2_xs", "iq2_xxs"))}
    mac.major = 25
    assert shown("nemochonk") == {} and shown("glimmer")          # NemoChonk の Metal は macOS 26 から


def test_a_mac_asks_for_the_strata_that_fixed_qwen4(mac, monkeypatch):
    """目的: Qwen4 の IQ2_S は、Linux では前の版でも動く。Mac では、起動時に落ちる不具合が直った版を求める。版の新しさは数で比べる。
    対象: models_mgmt/strata_catalog.needs_update・strata_live。根拠: 上流 0.2.45〜0.2.48 のリリースノート（2027-01-01）。"""
    assert shown("qwen4-35b-a3b")["gsq-rco-iq2_s"] == "fits" and shown("qwen4-35b-a3b")["ud-iq2_xs"] == "fits"
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 98))
    assert "v0.2.48" in strata_catalog.unusable("qwen4-35b-a3b", "gsq-rco-iq2_s") and not strata_catalog.unusable("qwen4-35b-a3b", "ud-iq2_xs")
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 100))
    assert not strata_catalog.unusable("qwen4-35b-a3b", "gsq-rco-iq2_s")
    assert max(("0.1.99", "0.1.100", "0.1.100.2"), key=strata_live._order) == "0.1.100.2"


def test_an_older_strata_says_which_version_is_needed(mac, store, monkeypatch):
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 84))
    reason = "Strata を v0.2.38 以降へ更新すると使えます"
    row = next(e for e in runtime_catalog.entries_for("strata") if e.id == "glimmer/gsq-rco-iq3_s")
    assert not row.supported and row.reason == reason
    with pytest.raises(strata_gateway.StrataGatewayError, match="v0.2.38"):
        strata_gateway.save_instance("muse", family="glimmer", model="gsq-rco-iq3_s", port=8130)
    strata_gateway._path().write_text(json.dumps({"muse": {"family": "glimmer", "model": "gsq-rco-iq3_s", "port": 8130,
                                                           "context": "32k", "activated": True}}))
    assert strata_gateway._start_locked("muse", explicit=True) == (False, reason)
    # 本体の目録が読めても、まだ無い系列は手の表から理由つきで足す
    live = {"family": "qwen4-35b-a3b", "model": "compact", "title": "Compact", "verdict": "fits", "mem_verdict": "", "offered": True}
    monkeypatch.setattr(strata_live, "rows", lambda **kw: [live])
    rows = {e.id: e for e in runtime_catalog.entries_for("strata")}
    assert rows["glimmer/gsq-rco-iq3_s"].reason == reason and rows["qwen4-35b-a3b/compact"].supported
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 90))
    assert not any(e.id.startswith("glimmer/") for e in runtime_catalog.entries_for("strata"))


def test_what_cannot_run_here_is_refused_at_registration(mac, store):
    with pytest.raises(strata_gateway.StrataGatewayError, match="Mac の GPU では動きません"):
        strata_gateway.save_instance("ink", family="inkling-2-mini", model="ud-q8_k_xl", port=8131)


def test_muse_is_started_with_only_the_arguments_it_takes(discrete_gpu, store, monkeypatch):
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 90))
    row = strata_gateway.save_instance("muse", family="glimmer", model="gsq-rco-iq3_xxs", port=8130, reasoning_effort="xhigh")
    assert row["kv"] == "auto"                                   # Muse の KV は形式の名前が違う。既定はエンジンに任せる
    with pytest.raises(strata_gateway.StrataGatewayError, match="KV"):
        strata_gateway.save_instance("muse", family="glimmer", model="gsq-rco-iq3_xxs", port=8130, kv="k8v4")
    with pytest.raises(strata_gateway.StrataGatewayError, match="投機デコード"):
        strata_gateway.save_instance("muse", family="glimmer", model="gsq-rco-iq3_xxs", port=8130, drafting="mtp")
    strata_gateway.save_instance("quiet", family="glimmer", model="ud-q4_k_xl", port=8132, drafting="off")
    seen = []
    monkeypatch.setattr(strata_gateway, "_run", lambda args, timeout=0: (seen.append(args), subprocess.CompletedProcess(args, 1, "", "x"))[1])
    for alias in ("muse", "quiet"):
        strata_gateway._start_locked(alias, explicit=True)
    first, second = seen
    assert first[:5] == ["launch", "--family", "glimmer", "--model", "gsq-rco-iq3_xxs"] and first[first.index("--kv") + 1] == "auto"
    assert "--drafting" not in first + second and "--mtp" not in first and second[second.index("--mtp") + 1] == "off"
    assert strata_gateway.thinking_defaults({"family": "glimmer", "reasoning_effort": "xhigh"}) == {"reasoning_effort": "xhigh"}
    assert strata_gateway.thinking_defaults({"family": "qwen", "reasoning_effort": "xhigh"}) == {"reasoning_effort": "high"}


def test_settings_screen_offers_each_family_its_own_choices(mac, monkeypatch):
    monkeypatch.setattr(strata, "installed", lambda: True)
    fields = {f["id"]: f for section in runtime_settings._strata()["sections"] for f in section["fields"]}
    assert "ud-q4_k_xl" in fields["model"]["choices_by"]["map"]["glimmer"]
    assert "auto" in fields["kv"]["choices_by"]["map"]["glimmer"] and "int8" not in fields["kv"]["choices_by"]["map"]["glimmer"]
    assert fields["drafting"]["choices_by"]["map"]["glimmer"] == ["auto", "dflash2", "off"]
    # 画像の部品を取りに行くことを、登録の画面に出す（部品の大きさが分かる系列だけ）
    assert list(fields["vision"]["note_by"]["map"]) == ["glimmer"] and "約 2.1GB" in fields["vision"]["note_by"]["map"]["glimmer"]
    assert "取得もメモリも約 2.1GB 減ります" in fields["vision"]["note_by"]["map"]["glimmer"]
    catalog = {f["id"]: f["picture_note"] for f in strata_catalog.api_payload()["families"]}
    assert catalog["glimmer"] == fields["vision"]["note_by"]["map"]["glimmer"] and catalog["qwen"] == ""


def test_the_memory_guide_uses_the_catalog_when_it_cannot_calculate(mac):
    """目的: 内訳を計算できない系列（Muse など）でも、必要なメモリの目安を出す。根拠: 登録の画面で全部「不明」だった。"""
    from app.models_mgmt import strata_memory

    cfg = {"family": "glimmer", "model": "gsq-rco-iq3_xxs", "context": "32k", "vision": "on"}
    seen = {vision: strata_memory.estimate({**cfg, "vision": vision}, {}, {})["needed_gb"] for vision in ("on", "off")}
    assert seen == {"on": 16.3, "off": 14.2}


def test_the_picture_note_agrees_with_the_memory_guide_on_a_separate_gpu(discrete_gpu):
    """目的: GPU が別の PC では、目安に画像の部品が入っていない（使わなくても減らない）ので、減るとは書かない。"""
    note = strata_catalog.picture_note(strata_catalog.get("glimmer"))
    assert "約 2.1GB" in note and "減ります" not in note and "入っていません" in note
    assert {strata_catalog.memory_need("glimmer", "gsq-rco-iq3_xxs", vision=v) for v in (True, False)} == {12.6}


def test_drafting_comes_back_after_it_was_switched_off(discrete_gpu, store, monkeypatch):
    """目的: 下書きを「使わない」から「自動」へ戻したら、次の起動で切を消す。1 度起動できたら、以後は任せる。
    根拠: Strata は --mtp off を導入済みモデルの設定へ書き、何も言わない起動（--mtp auto も同じ）ではそのまま使う。"""
    monkeypatch.setattr(strata_live, "control_version", lambda: (0, 1, 90))
    seen = []

    def run(args, timeout=0):
        seen.append(args[args.index("--mtp") + 1] if "--mtp" in args else "")
        return subprocess.CompletedProcess(args, 0, "", "")

    ready = {"on": False}
    monkeypatch.setattr(strata_gateway, "_run", run)
    monkeypatch.setattr(strata_gateway, "_running", lambda: [{"profile": "launch-cd-muse", "port": 8130, "state": "ready"}] if ready["on"] else [])
    monkeypatch.setattr(strata_gateway, "_api_ready", lambda _port: ready["on"])
    monkeypatch.setattr(strata_gateway, "apply_thinking", lambda _alias: True)
    monkeypatch.setattr("app.models_mgmt.large_model_lifecycle.follow_selection", lambda _runtime: None)

    def save(drafting, replace=True):
        ready["on"] = False
        strata_gateway.save_instance("muse", family="glimmer", model="gsq-rco-iq3_xxs", port=8130, drafting=drafting, replace=replace)

    def start(works=True):
        trace = strata_gateway.StartTrace("muse", None, explicit=True)
        real = strata_gateway._run
        monkeypatch.setattr(strata_gateway, "_run", lambda *a, **k: (ready.update(on=works), real(*a, **k))[1])
        ok, _ = strata_gateway._start_body("muse", True, trace)
        monkeypatch.setattr(strata_gateway, "_run", real)
        ready["on"] = False
        return ok

    save("auto", replace=False)
    assert start() and seen.pop() == ""
    save("off")
    assert start() and seen.pop() == "off"
    save("auto")
    assert not start(works=False) and seen.pop() == "on"          # 起動できるまでは言い続ける
    assert start() and seen.pop() == "on"
    assert start() and seen.pop() == ""
    # 切はモデルに残る。切った登録を消して入れ直しても、次の起動で戻す
    save("off")
    assert start() and seen.pop() == "off"
    strata_gateway.delete_instance("muse")
    save("auto", replace=False)
    assert start() and seen.pop() == "on"


def test_a_muse_repository_is_recognised_as_registerable():
    found = hf_search.classify_gguf("ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF", [
        {"name": "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf", "size": 1}, {"name": "Muse-Glimmer-1.5-30B-GSQ-RCO-IQ2_S.gguf", "size": 1}])
    assert found["strata_family"] == "glimmer" and set(found["strata_registerable"]) == {"IQ3_XXS", "IQ2_S"}


# ---------------------------------------------------------------- launchd（偽の strata で本当に動かす）

_FAKE = """
import subprocess, sys
name = sys.argv[1]
if name == "fail":
    print("no memory"); sys.exit(4)
child = [sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); time.sleep(300)"]
subprocess.Popen([*child, "strata_control.runtime", "--host", "launch-" + name], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("ready")
"""


@pytest.fixture
def held(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    script = tmp_path / "fake.py"
    script.write_text(_FAKE, encoding="utf-8")
    units, name, left = Units(tmp_path / "units", tmp_path / "agents"), f"cd-test-hold-{tmp_path.name}", f"launch-cd-{tmp_path.name}"
    log = tmp_path / "log"

    def run(arg=f"cd-{tmp_path.name}", timeout=30, **env):
        return units.hold(name, [sys.executable, str(script), arg], env={"PATH": "/usr/bin:/bin", **env}, log=log, timeout=timeout, left=left)

    yield units, name, left, log, run
    units.release(name, left)


@mac_only("launchd")
def test_the_detached_server_lives_on_and_ends_with_the_service(held):
    units, name, left, log, run = held
    assert run() == (0, "") and "ready" in log.read_text()
    server, = launchd_units._left_pids(left)
    child, = launchd_units.psutil.Process(server).children()
    assert units.held(name, left) and units.owns(left, child.pid) and not units.owns(left, 1)
    time.sleep(1)
    assert units._print(name) is not None                       # サーバーがいる間、常駐も残る
    units.release(name, left)
    assert not units.held(name, left) and units._print(name) is None
    assert not launchd_units.psutil.pid_exists(server) and not child.is_running()


@mac_only("launchd")
def test_a_failed_or_slow_start_leaves_nothing(held):
    units, name, left, log, run = held
    assert run("fail") == (4, "") and "no memory" in log.read_text()
    assert not launchd_units._left_pids(left)
    script = Path(log.parent / "fake.py")
    script.write_text("import time; time.sleep(300)", encoding="utf-8")
    assert run(timeout=1) == (1, "時間内に起動しませんでした")
    assert units._print(name) is None and not units.held(name, left)


@mac_only("launchd")
def test_the_marker_cannot_carry_a_pattern(held):
    units, name, *_ = held
    with pytest.raises(ValueError):
        units.hold(name, ["/bin/echo"], env={}, log=Path("/dev/null"), timeout=1, left="a.*")
